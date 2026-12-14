"""Tiny SPARQL + Neo4j helpers used by every resolver.

We don't reach for a heavy abstraction here — each resolver builds its
own query strings — but the network plumbing (timeouts, error
handling, auth) lives once in this module so the resolvers stay
readable.
"""

from __future__ import annotations

import contextlib
import contextvars
import functools
import logging
import re
import threading
from collections.abc import Callable, Iterator
from typing import Any, TypeVar

import httpx

from ..auth import get_settings

log = logging.getLogger(__name__)

# ── Backend-failure tracking ─────────────────────────────────────────────
#
# ``sparql_select`` / ``neo4j_run`` / the OpenSearch ``_post`` deliberately
# never raise: a store that is down must not take the page with it, and dozens
# of call sites rely on getting a plain list back. The price was that a 6 s
# timeout looked exactly like "no data" — and got rendered (and cached) as a
# real zero. So the helpers keep their return type but *also* report every
# swallowed error to the collector(s) active in the calling context; callers
# that care (metric compute, caches) open one with :func:`track_failures` and
# check it afterwards.


class BackendFailure:
    """One swallowed backend error: which store, and a short public reason
    (``"timeout"``, ``"unreachable"``, ``"HTTP 503"``, …). The reason is safe
    to show to users — never the raw exception text, which can carry URLs."""

    __slots__ = ("backend", "reason")

    def __init__(self, backend: str, reason: str) -> None:
        self.backend = backend
        self.reason = reason

    def __str__(self) -> str:
        return f"{self.backend} {self.reason}"

    def __repr__(self) -> str:
        return f"BackendFailure({self.backend!r}, {self.reason!r})"

    def __eq__(self, other: object) -> bool:
        return isinstance(other, BackendFailure) and (self.backend, self.reason) == (
            other.backend,
            other.reason,
        )

    def __hash__(self) -> int:
        return hash((self.backend, self.reason))


class FailureLog:
    """Thread-safe collector of :class:`BackendFailure` for one tracked scope.

    The *object* is shared by reference: every thread that has it in its
    context (the opening thread, ``asyncio.to_thread`` children, pool workers
    wrapped with :func:`carry_failures`) appends to the same list. Falsy while
    nothing failed, so ``if failures:`` reads naturally.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: list[BackendFailure] = []

    def add(self, failure: BackendFailure) -> None:
        with self._lock:
            self._items.append(failure)

    def snapshot(self) -> list[BackendFailure]:
        with self._lock:
            return list(self._items)

    def __bool__(self) -> bool:
        with self._lock:
            return bool(self._items)

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)

    def __iter__(self) -> Iterator[BackendFailure]:
        return iter(self.snapshot())

    @property
    def backends(self) -> list[str]:
        """Distinct failing backends, in first-seen order."""
        return list(dict.fromkeys(f.backend for f in self.snapshot()))

    def summary(self) -> str:
        """Short de-duplicated description, e.g. ``"sparql timeout; neo4j
        unreachable"``. Empty string when nothing failed."""
        return "; ".join(dict.fromkeys(str(f) for f in self.snapshot()))


# Every collector open in the current context, outermost first. A failure is
# appended to *all* of them, so an outer scope (a cache deciding whether to
# store a panel) still sees what an inner one (one metric's compute) recorded.
_failure_logs: contextvars.ContextVar[tuple[FailureLog, ...]] = contextvars.ContextVar(
    "op_failure_logs", default=()
)


@contextlib.contextmanager
def track_failures() -> Iterator[FailureLog]:
    """Collect the backend failures swallowed while the block runs::

        with stores.track_failures() as failures:
            rows = stores.sparql_select(q)
        if failures:  # rows == [] means "store down", not "no data"
            ...

    Scopes nest (each sees its own failures plus those of scopes opened inside
    it). The collector follows the context into ``asyncio.to_thread`` on its
    own; ``ThreadPoolExecutor`` workers do **not** inherit contextvars, so wrap
    what you submit with :func:`carry_failures`.
    """
    log_ = FailureLog()
    token = _failure_logs.set((*_failure_logs.get(), log_))
    try:
        yield log_
    finally:
        _failure_logs.reset(token)


def record_failure(backend: str, reason: str) -> None:
    """Report a swallowed backend error to every active :func:`track_failures`
    scope. A no-op when nobody is tracking."""
    logs = _failure_logs.get()
    if not logs:
        return
    failure = BackendFailure(backend, reason)
    for log_ in logs:
        log_.add(failure)


_T = TypeVar("_T")


def carry_failures(fn: Callable[..., _T]) -> Callable[..., _T]:
    """Bind the caller's active failure collectors to ``fn`` so it still
    reports to them when run on another thread::

        pool.submit(stores.carry_failures(work), arg)
        pool.map(stores.carry_failures(work), items)

    Only the failure collectors are carried — deliberately *not* the whole
    context, so this never changes which named graphs a worker queries.
    Call it in the submitting thread (that is when the collectors are read).
    """
    logs = _failure_logs.get()

    @functools.wraps(fn)
    def _carried(*args: Any, **kwargs: Any) -> _T:
        token = _failure_logs.set(logs)
        try:
            return fn(*args, **kwargs)
        finally:
            _failure_logs.reset(token)

    return _carried


def failure_reason(exc: BaseException) -> str:
    """Short, user-safe reason for a swallowed exception."""
    if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
        return "timeout"
    if isinstance(exc, (httpx.TransportError, ConnectionError)):
        return "unreachable"
    name = type(exc).__name__
    lowered = name.lower()
    if "timeout" in lowered or "timedout" in lowered:
        return "timeout"
    if "unavailable" in lowered or "connection" in lowered:
        return "unreachable"
    if "auth" in lowered:
        return "authentication failed"
    return f"error ({name})"


# Per-request RDF named graph the hub should scope its SPARQL probes to.
# Empty → query the store's default graph (today's behaviour). Set per
# request from the ``graph`` query param on the resolve stream; propagates
# into the worker thread because ``asyncio.to_thread`` copies the context.
_active_graphs: contextvars.ContextVar[tuple[str, ...]] = contextvars.ContextVar(
    "op_active_graphs", default=()
)
# An RDF graph IRI we'll splice into ``GRAPH <...>`` — keep it to safe IRI
# characters so the value (which originates in the browser) can't break out
# of the angle brackets and inject SPARQL.
_GRAPH_IRI_RE = re.compile(r"^https?://[^\s<>{}\"'`|^\\]+$")


# Characters that may never appear inside a SPARQL ``<IRI>`` reference
# (SPARQL 1.1 IRIREF grammar): whitespace / control chars and ``<>"{}|^`\``.
_IRI_FORBIDDEN_RE = re.compile(r'[\x00-\x20\x7f-\x9f\s<>"{}|^`\\]')
_SPARQL_STR_ESCAPES = {
    "\\": "\\\\",
    '"': '\\"',
    "\n": "\\n",
    "\r": "\\r",
    "\t": "\\t",
    "\b": "\\b",
    "\f": "\\f",
}


def is_safe_iri(value: Any) -> bool:
    """True when ``value`` can be spliced between ``<`` and ``>`` in SPARQL
    without being able to break out of the IRI reference."""
    return (
        isinstance(value, str) and bool(value) and not _IRI_FORBIDDEN_RE.search(value)
    )


def sparql_iri(value: Any) -> str:
    """``value`` as a SPARQL IRI reference (``<value>``).

    Raises :class:`ValueError` for anything carrying whitespace, control
    characters, a backslash, a backtick or one of ``<>"{}|^`` — values
    reaching the query builders originate in URLs / crawled data, so they
    must never be able to close the angle brackets and inject SPARQL."""
    if not is_safe_iri(value):
        raise ValueError(f"unsafe IRI for SPARQL: {str(value)[:120]!r}")
    return f"<{value}>"


def sparql_str(value: Any) -> str:
    """``value`` as a double-quoted SPARQL string literal, with backslashes,
    ``"`` and line breaks escaped (other control characters are dropped) so the
    value cannot terminate the literal."""
    out: list[str] = []
    for ch in str(value if value is not None else ""):
        if ch in _SPARQL_STR_ESCAPES:
            out.append(_SPARQL_STR_ESCAPES[ch])
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            continue
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


def set_active_graph(value: str) -> None:
    """Pin one or more named graphs for SPARQL probes in this context.

    Accepts a single IRI or a comma/space-separated list (the inline picker
    lets the visitor select one *or another* — or several — graphs). Each is
    validated against :data:`_GRAPH_IRI_RE`; invalid entries are dropped, an
    empty result clears the scoping (query the default/union graph)."""
    parts = re.split(r"[,\s]+", (value or "").strip())
    _active_graphs.set(tuple(p for p in parts if p and _GRAPH_IRI_RE.match(p)))


def get_active_graphs() -> tuple[str, ...]:
    """The pinned named graphs for this context (empty → default/union)."""
    return _active_graphs.get()


def get_active_graph() -> str:
    """First pinned graph (or ``""``) — back-compat for single-graph callers."""
    graphs = _active_graphs.get()
    return graphs[0] if graphs else ""


# Per-token graph *ceiling* — a hard allow-list of named graphs a scoped reader
# may read. Unlike the picker pin above (a UX narrowing that only scopes
# descriptive facts), this is a security limit enforced at the Oxigraph
# endpoint via the SPARQL-protocol ``default-graph-uri`` / ``named-graph-uri``
# params: the query can only ever touch these graphs, no matter its text
# (facts, relationships, ``GRAPH ?g``, or unscoped). Empty = no ceiling.
_scope_graphs: contextvars.ContextVar[tuple[str, ...]] = contextvars.ContextVar(
    "op_scope_graphs", default=()
)


def set_scope_graphs(graphs: tuple[str, ...] | list[str] | None) -> None:
    """Restrict every SPARQL read in this context to these named graphs
    (endpoint-enforced). Empty/None clears the ceiling (full access)."""
    _scope_graphs.set(tuple(g for g in (graphs or ()) if g and _GRAPH_IRI_RE.match(g)))


def get_scope_graphs() -> tuple[str, ...]:
    return _scope_graphs.get()


def _graph_scoped(inner: str) -> str:
    """Wrap a triple pattern in ``GRAPH`` scoping for the active graph(s):
    one graph → ``GRAPH <g> { … }``; several → ``GRAPH ?g { … } FILTER(?g IN …)``;
    none → the pattern unscoped (default/union graph)."""
    graphs = get_active_graphs()
    if not graphs:
        return inner
    if len(graphs) == 1:
        return f"GRAPH <{graphs[0]}> {{ {inner} }}"
    vals = ", ".join(f"<{g}>" for g in graphs)
    return f"GRAPH ?g {{ {inner} }} FILTER(?g IN ({vals}))"


# Neo4j 5.x emits a notification for every property name in a WHERE
# clause that no node in the database carries. Our defensive OR-filter
# hits five of those per query, so the log fills up fast. The
# notifications are informational only (the query still runs), so we
# silence them at the logger level.
logging.getLogger("neo4j.notifications").setLevel(logging.ERROR)
logging.getLogger("neo4j").setLevel(logging.ERROR)

_SPARQL_TIMEOUT = 6.0
_NEO4J_TIMEOUT = 6.0
# Server-side cap on a single read transaction (seconds).
_NEO4J_QUERY_TIMEOUT = 30.0

# Neo4j now stores GitHub identifiers as full URLs (``Repo.full_name`` /
# ``User.login`` / ``Org.login`` all carry ``https://github.com/...``).
# Callers of this module still hand around bare slugs (``"owner/repo"``,
# ``"caviri"``) — that's the contract every resolver upstream expects —
# so we normalise at the boundary: prefix on the way in (Cypher
# parameters), strip on the way out (returned dicts). The pair below is
# idempotent so calling it twice is safe.
_GH_URL_PREFIX = "https://github.com/"


def _to_gh_url(value: str | None) -> str:
    """Prefix a bare GitHub slug/login with ``https://github.com/``.

    Idempotent: a value that's already a URL passes through unchanged.
    Empty / ``None`` returns the empty string.
    """
    if not value:
        return ""
    return value if value.startswith("https://") else _GH_URL_PREFIX + value


def _from_gh_url(value: str | None) -> str:
    """Strip the ``https://github.com/`` prefix to recover the bare slug.

    Idempotent: a value that's already bare (or some other URL) passes
    through unchanged. Empty / ``None`` returns the empty string.
    """
    if not value:
        return ""
    if value.startswith(_GH_URL_PREFIX):
        return value[len(_GH_URL_PREFIX) :]
    return value


def sparql_select(query: str) -> list[dict[str, Any]]:
    """Run a SPARQL SELECT against the configured store.

    Returns the ``bindings`` list (each row is a ``{var: {"value": ...}}``
    map), or an empty list when the store is unreachable / returns
    a non-200. Errors are logged, never raised — a missing store
    must not block the hub from rendering the rest of the page. They are
    also reported to the active :func:`track_failures` scope, which is how a
    caller tells "store down" from "no rows".
    """
    settings = get_settings()
    url = settings.sparql_url.rstrip("/")
    if not url.endswith("/query"):
        url += "/query"

    auth = None
    if settings.sparql_user or settings.sparql_password:
        auth = (settings.sparql_user, settings.sparql_password)

    params: dict[str, Any] = {"query": query}
    ceiling = _scope_graphs.get()
    if ceiling:
        # Restrict the queryable RDF dataset at the endpoint: the query can only
        # ever see these graphs (merged as the default graph AND exposed as
        # named graphs), regardless of its text. Enforced by Oxigraph, so a
        # scoped reader cannot reach data outside its allow-list.
        params["default-graph-uri"] = list(ceiling)
        params["named-graph-uri"] = list(ceiling)

    try:
        r = httpx.get(
            url,
            params=params,
            headers={"Accept": "application/sparql-results+json"},
            auth=auth,
            timeout=_SPARQL_TIMEOUT,
        )
    except httpx.HTTPError as exc:
        log.warning("sparql request failed: %s", exc)
        record_failure("sparql", failure_reason(exc))
        return []
    if r.status_code != 200:
        log.warning("sparql HTTP %s: %s", r.status_code, r.text[:200])
        record_failure("sparql", f"HTTP {r.status_code}")
        return []
    try:
        body = r.json()
    except ValueError:
        log.warning("sparql returned a non-JSON body")
        record_failure("sparql", "invalid response")
        return []
    return list((body.get("results") or {}).get("bindings") or [])


def list_named_graphs() -> list[dict[str, Any]]:
    """Named graphs in the SPARQL store.

    Powers the hub's graph picker. Returns ``[{"iri", "count"}, ...]`` or an
    empty list when the store is unreachable. ``count`` is always 0: the
    empty group pattern ``GRAPH ?g {}`` enumerates each graph once *without*
    scanning its triples, so it returns in milliseconds. An exact per-graph
    ``COUNT(*)`` is O(all triples) and reliably times out on a large store —
    which previously left the picker empty and stalled page load while the
    client waited on it."""
    rows = sparql_select("SELECT ?g WHERE { GRAPH ?g {} }")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for r in rows:
        iri = r.get("g", {}).get("value", "")
        if not iri or iri in seen:
            continue
        seen.add(iri)
        out.append({"iri": iri, "count": 0})
    return out


def neo4j_run(
    cypher: str, params: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    """Run a Cypher query and return rows as dicts.

    Importing the neo4j driver is deferred so the hub can boot without
    the extra dep (mostly relevant in unit tests where the driver
    isn't installed). Failures degrade to an empty result and are reported
    to the active :func:`track_failures` scope; an unconfigured store
    (no ``neo4j_url``) is not a failure.

    Values must be passed through ``params`` (``$name`` placeholders), never
    spliced into ``cypher``. The query runs in a read-only transaction with
    a server-side timeout — this helper cannot write to the graph.
    """
    settings = get_settings()
    if not settings.neo4j_url:
        return []

    try:
        from neo4j import (  # type: ignore[import-untyped]
            READ_ACCESS,
            GraphDatabase,
            unit_of_work,
        )
    except ImportError:
        # A store is configured but we cannot talk to it: that is a failure,
        # not an empty graph.
        log.warning("neo4j driver not installed; skipping Cypher lookup")
        record_failure("neo4j", "driver not installed")
        return []

    try:
        driver = GraphDatabase.driver(
            settings.neo4j_url,
            auth=(
                (settings.neo4j_user, settings.neo4j_password)
                if settings.neo4j_user
                else None
            ),
            connection_timeout=_NEO4J_TIMEOUT,
            # ``execute_read`` retries transient failures; don't let that
            # stretch a dead store into the driver's 30 s default.
            max_transaction_retry_time=_NEO4J_TIMEOUT,
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("neo4j driver init failed: %s", exc)
        record_failure("neo4j", failure_reason(exc))
        return []

    # Managed *read* transaction: every hub lookup through this helper is
    # read-only, so run it in READ access mode — Neo4j refuses writes there,
    # which keeps a query built from request input from ever mutating the
    # graph. The transaction timeout bounds runaway queries server-side.
    @unit_of_work(timeout=_NEO4J_QUERY_TIMEOUT)
    def _read_tx(tx: Any) -> list[dict[str, Any]]:
        return [dict(record) for record in tx.run(cypher, params or {})]

    try:
        with driver.session(default_access_mode=READ_ACCESS) as session:
            return session.execute_read(_read_tx)
    except Exception as exc:  # noqa: BLE001
        log.warning("neo4j query failed: %s", exc)
        record_failure("neo4j", failure_reason(exc))
        return []
    finally:
        try:
            driver.close()
        except Exception:  # noqa: BLE001
            pass


def sparql_describe(
    subject_iri: str, limit: int = 200, *, scoped: bool = True
) -> list[dict[str, Any]]:
    """Convenience: every ``?p ?o`` for a subject, capped at ``limit``.

    Used by every resolver as the first probe — if the store has any
    statements about the canonical URL, the entity counts as known.

    Scoped to the pinned named graph when one is active. Pass ``scoped=False``
    to always query the union across all graphs — used for relationship edges
    (contributors / owners) so they don't vanish when a graph that lacks them
    is pinned, even though the descriptive facts stay graph-scoped.
    """
    if not is_safe_iri(subject_iri):
        log.warning("sparql_describe: refusing unsafe IRI %r", str(subject_iri)[:120])
        return []
    inner = f"<{subject_iri}> ?p ?o"
    body = _graph_scoped(inner) if scoped else inner
    query = f"SELECT ?p ?o WHERE {{ {body} }} LIMIT {int(limit)}"
    return sparql_select(query)


# ── Neo4j graph helpers ──────────────────────────────────────────────────

# Pretty-print the relationship names from the crawler's schema.
# Kept in sync with the upload-side edge types in
# ``open_pulse/services/neo4j.py`` so the canvas expand modal renders
# friendly group titles instead of raw uppercase Cypher edge names.
_REL_LABELS: dict[str, str] = {
    # Original crawler edges
    "CONTRIBUTES_TO": "contributor",
    "OWNS": "owner",
    "FORK_OF": "fork of",
    "MEMBER_OF": "member of",
    "DEPENDS_ON": "depends on",
    # PR-8 extra-edges crawler payload
    "FOLLOWS": "follows",
    "STARRED": "starred",
    "WATCHES": "watches",
    "OPENED_ISSUE": "opened issue in",
    "OPENED_PR": "opened PR in",
    "COMMENTED_ON": "commented on",
    "REVIEWED_PR": "reviewed PR in",
}


def neo4j_repo_neighbours(slug: str, *, limit: int = 25) -> list[dict[str, Any]]:
    """1-hop neighbours of a GitHub Repo node, identified by full_name.

    Uses the actual crawler schema: nodes are ``Repo`` / ``User`` /
    ``Org`` with identifiers ``full_name`` / ``login`` / ``login``
    respectively. Returns the neighbour's label, login, relationship
    type, and direction so the renderer can build a clean per-edge
    link to another hub page.
    """
    if not slug or "/" not in slug:
        return []
    cypher = (
        "MATCH (n:Repo {full_name: $slug}) "
        "OPTIONAL MATCH (n)-[r]-(m) "
        "WHERE m IS NOT NULL "
        "RETURN type(r) AS rel, "
        "       startNode(r) = n AS outgoing, "
        "       labels(m)[0] AS kind, "
        "       m.full_name AS full_name, "
        "       m.login AS login, "
        "       m.name AS name "
        "LIMIT $limit"
    )
    rows = neo4j_run(cypher, {"slug": _to_gh_url(slug), "limit": limit})
    # Strip the URL prefix so callers keep seeing bare slugs/logins —
    # the prefix is internal to Neo4j storage, not part of this API.
    for row in rows:
        if row.get("full_name"):
            row["full_name"] = _from_gh_url(row["full_name"])
        if row.get("login"):
            row["login"] = _from_gh_url(row["login"])
    return rows


def neo4j_user_or_org_neighbours(
    login: str, *, limit: int = 25
) -> list[dict[str, Any]]:
    """1-hop neighbours of a User or Org node, identified by login.

    GitHub logins are unique per account *type*, but the crawl graph can
    hold a login as **both** an ``Org`` and a (spurious) ``User`` node — so
    we pick a single node, preferring ``Org``, and return only that node's
    edges (otherwise an org's repos/members get mixed with the stray user).
    """
    if not login:
        return []
    cypher = (
        "MATCH (n) "
        "WHERE (n:User OR n:Org) AND n.login = $login "
        "WITH n ORDER BY (CASE WHEN n:Org THEN 0 ELSE 1 END) LIMIT 1 "
        "OPTIONAL MATCH (n)-[r]-(m) "
        "WHERE m IS NOT NULL "
        "RETURN type(r) AS rel, "
        "       startNode(r) = n AS outgoing, "
        "       labels(m)[0] AS kind, "
        "       m.full_name AS full_name, "
        "       m.login AS login, "
        "       m.name AS name "
        "LIMIT $limit"
    )
    rows = neo4j_run(cypher, {"login": _to_gh_url(login), "limit": limit})
    for row in rows:
        if row.get("full_name"):
            row["full_name"] = _from_gh_url(row["full_name"])
        if row.get("login"):
            row["login"] = _from_gh_url(row["login"])
    return rows


def neo4j_rel_label(rel: str) -> str:
    return _REL_LABELS.get(rel, rel.lower().replace("_", " "))


def neo4j_user_org_profile(login: str) -> dict[str, Any] | None:
    """Aggregate stats for a Neo4j User or Org node.

    Returns ``None`` when the login isn't indexed in the graph; that
    lets the github resolver fall back to its bare slug fallback when
    Neo4j has nothing on the visitor's target.
    """
    if not login:
        return None
    # Prefer the Org node when a login exists as both Org + User (see
    # neo4j_user_or_org_neighbours) so an org page reports org stats, not
    # the stray user node's.
    cypher = (
        "MATCH (n) WHERE (n:User OR n:Org) AND n.login = $login "
        "WITH n ORDER BY (CASE WHEN n:Org THEN 0 ELSE 1 END) LIMIT 1 "
        "OPTIONAL MATCH (n)-[:OWNS]->(r:Repo) "
        "OPTIONAL MATCH (n)-[:MEMBER_OF]->(parent_org:Org) "
        "OPTIONAL MATCH (n)<-[:MEMBER_OF]-(member:User) "
        "OPTIONAL MATCH (n)-[:CONTRIBUTES_TO]->(cr:Repo) "
        "RETURN labels(n)[0] AS kind, "
        "       n.name AS name, "
        "       n.login AS login, "
        "       count(DISTINCT r) AS owned_repos, "
        "       count(DISTINCT parent_org) AS org_memberships, "
        "       count(DISTINCT member) AS members, "
        "       count(DISTINCT cr) AS contributed_to "
        "LIMIT 1"
    )
    rows = neo4j_run(cypher, {"login": _to_gh_url(login)})
    if not rows:
        return None
    row = rows[0]
    return {
        "kind": row.get("kind") or "",
        "name": (row.get("name") or "").strip(),
        "login": _from_gh_url(row.get("login")) or login,
        "owned_repos": int(row.get("owned_repos") or 0),
        "org_memberships": int(row.get("org_memberships") or 0),
        "members": int(row.get("members") or 0),
        "contributed_to": int(row.get("contributed_to") or 0),
    }


def neo4j_repo_community(slugs: list[str], *, limit: int = 25) -> dict[str, Any]:
    """Aggregate contributors + owning orgs across many Repo nodes.

    Used by the Community panel on non-github entity pages: for a
    publication that cites N github repos, this returns the union of
    their contributors (ranked by how many of the cited repos they
    touch) and the set of orgs/users that own any of them.

    Two Cypher queries to keep each shape tight; total round-trip is
    a few hundred ms even on the local Neo4j.
    """
    if not slugs:
        return {"contributors": [], "owners": []}

    contributors_cypher = (
        "MATCH (r:Repo) WHERE r.full_name IN $slugs "
        "MATCH (r)<-[:CONTRIBUTES_TO]-(u:User) "
        "WITH u, count(DISTINCT r) AS n_repos, collect(DISTINCT r.full_name) AS repos "
        "RETURN u.login AS login, u.name AS name, n_repos, repos "
        "ORDER BY n_repos DESC, login "
        "LIMIT $limit"
    )
    owner_cypher = (
        "MATCH (r:Repo) WHERE r.full_name IN $slugs "
        "MATCH (r)<-[:OWNS]-(o) "
        "WITH o, count(DISTINCT r) AS n_repos, "
        "     collect(DISTINCT r.full_name) AS repos, labels(o)[0] AS kind "
        "RETURN o.login AS login, o.name AS name, n_repos, repos, kind "
        "ORDER BY n_repos DESC, login "
        "LIMIT $limit"
    )
    url_slugs = [_to_gh_url(s) for s in slugs]
    c_rows = neo4j_run(contributors_cypher, {"slugs": url_slugs, "limit": limit})
    o_rows = neo4j_run(owner_cypher, {"slugs": url_slugs, "limit": limit})
    return {
        "contributors": [
            {
                "login": _from_gh_url(r.get("login")),
                "name": (r.get("name") or "").strip(),
                "n_repos": int(r.get("n_repos") or 0),
                "repos": [_from_gh_url(s) for s in (r.get("repos") or [])],
            }
            for r in c_rows
            if r.get("login")
        ],
        "owners": [
            {
                "login": _from_gh_url(r.get("login")),
                "name": (r.get("name") or "").strip(),
                "kind": r.get("kind") or "",
                "n_repos": int(r.get("n_repos") or 0),
                "repos": [_from_gh_url(s) for s in (r.get("repos") or [])],
            }
            for r in o_rows
            if r.get("login")
        ],
    }


def neo4j_repo_stats(slugs: list[str]) -> dict[str, dict[str, Any]]:
    """Batch lookup: for each ``owner/repo`` slug, return its community
    stats (contributor count + owning org name).

    Issued as one Cypher query with ``UNWIND $slugs`` so a list of 10
    repos is a single round-trip to Neo4j instead of 10. Used by the
    Connected-on-GitHub panel to decorate non-github entity pages
    with "→ N contributors · org X" sublines per cited repo.
    """
    if not slugs:
        return {}
    cypher = (
        "UNWIND $slugs AS slug "
        "OPTIONAL MATCH (r:Repo {full_name: slug}) "
        "OPTIONAL MATCH (r)<-[:CONTRIBUTES_TO]-(u:User) "
        "WITH slug, r, count(DISTINCT u) AS contributors "
        "OPTIONAL MATCH (r)<-[:OWNS]-(o) "
        "RETURN slug, "
        "       contributors, "
        "       coalesce(o.login, '') AS owner_login, "
        "       coalesce(o.name, '')  AS owner_name, "
        "       CASE WHEN o:Org THEN 'Org' WHEN o:User THEN 'User' ELSE '' END AS owner_kind, "
        "       r IS NOT NULL AS indexed"
    )
    # Neo4j stores ``full_name`` as a URL; preserve the caller's bare-slug
    # keys in the output dict by passing URLs in and inverting back out.
    url_slugs = [_to_gh_url(s) for s in slugs]
    rows = neo4j_run(cypher, {"slugs": url_slugs})
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        bare_slug = _from_gh_url(row["slug"])
        out[bare_slug] = {
            "indexed": bool(row.get("indexed")),
            "contributors": int(row.get("contributors") or 0),
            "owner_login": _from_gh_url(row.get("owner_login")),
            "owner_name": row.get("owner_name") or "",
            "owner_kind": row.get("owner_kind") or "",
        }
    return out
