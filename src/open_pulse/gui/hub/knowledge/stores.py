"""Tiny SPARQL helpers used by every resolver.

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

from open_pulse.services.crawl_rdf import CRAWL_GRAPH

from ..auth import get_settings
from . import sparql

log = logging.getLogger(__name__)

# ── Backend-failure tracking ─────────────────────────────────────────────
#
# ``sparql_select`` / the OpenSearch ``_post`` deliberately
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
        """Short de-duplicated description, e.g. ``"sparql timeout; opensearch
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
    """Bind the caller's failure collectors and named-graph ceiling to ``fn``
    so both still apply when it runs on another thread::

        pool.submit(stores.carry_failures(work), arg)
        pool.map(stores.carry_failures(work), items)

    Pool workers do not inherit context variables, so without this a scoped
    reader token's graph restriction would be dropped inside the worker and
    the query would read the whole store. Call it in the submitting thread
    (that is when both values are read).
    """
    logs = _failure_logs.get()
    scope = _scope_graphs.get()

    @functools.wraps(fn)
    def _carried(*args: Any, **kwargs: Any) -> _T:
        token = _failure_logs.set(logs)
        scope_token = _scope_graphs.set(scope)
        try:
            return fn(*args, **kwargs)
        finally:
            _scope_graphs.reset(scope_token)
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
# ``urn:`` too: the crawl graph (``urn:pulse:graph:crawl``) and the
# extractor's ``urn:pulse:output:*`` graphs are named that way.
_GRAPH_IRI_RE = re.compile(r"^(?:https?://|urn:)[^\s<>{}\"'`|^\\]+$")

# Matches no graph: the ceiling for a scope whose entries are all invalid.
_NO_GRAPH = "urn:pulse:graph:none"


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
    (endpoint-enforced). Empty/None clears the ceiling (full access).

    Fails closed: a scope whose entries are all invalid restricts to a graph
    that does not exist, never to full access."""
    given = [g for g in (graphs or ()) if g]
    valid = tuple(g for g in given if _GRAPH_IRI_RE.match(g))
    if given and not valid:
        log.warning("graph scope has no valid graph IRI; denying all graphs")
        valid = (_NO_GRAPH,)
    _scope_graphs.set(valid)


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


_SPARQL_TIMEOUT = 6.0
_CRAWL_GRAPH_REF = f"<{CRAWL_GRAPH}>"


def sparql_select(query: str) -> list[dict[str, Any]]:
    """Run a SPARQL SELECT against the configured store.

    Returns the ``bindings`` list (each row is a ``{var: {"value": ...}}``
    map), or an empty list when the store is unreachable / returns
    a non-200. Errors are logged, never raised — a missing store
    must not block the hub from rendering the rest of the page. They are
    also reported to the active :func:`track_failures` scope, which is how a
    caller tells "store down" from "no rows".
    """
    scope = _scope_graphs.get()
    if scope and CRAWL_GRAPH not in scope and _CRAWL_GRAPH_REF in query:
        # The query reads the crawl graph, which this token may not: the store
        # would answer "no rows". Say so instead, so a metric reads
        # "unavailable" and no cache keeps the empty answer.
        record_failure("sparql", "crawl graph outside this token's scope")
        return []
    settings = get_settings()
    # The caller's named-graph ceiling restricts the queryable RDF dataset at
    # the endpoint: the query can only ever see these graphs (merged as the
    # default graph AND exposed as named graphs), regardless of its text.
    # Enforced by Oxigraph, so a scoped reader cannot reach data outside its
    # allow-list.
    req = sparql.build_request(
        settings.sparql_url,
        query,
        graphs=_scope_graphs.get(),
        auth=sparql.store_auth(settings, require_both=False),
        timeout=_SPARQL_TIMEOUT,
    )
    try:
        doc = sparql.run(req)
    except sparql.SparqlError as exc:
        if exc.kind == "http":
            log.warning("sparql HTTP %s: %s", exc.status, exc.body[:200])
            record_failure("sparql", f"HTTP {exc.status}")
        elif exc.kind == "invalid_response":
            log.warning("sparql returned a non-JSON body")
            record_failure("sparql", "invalid response")
        else:
            cause = exc.__cause__ or exc
            log.warning("sparql request failed: %s", cause)
            record_failure("sparql", failure_reason(cause))
        return []
    return list(sparql.bindings(doc))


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
