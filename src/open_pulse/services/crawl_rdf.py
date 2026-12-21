"""The crawl graph: the crawler's output as RDF in one named graph.

The crawler writes ``crawler-graph.json`` (``{"users": {...}, "orgs": {...},
"repos": {...}}``). This module turns it into N-Triples in the crawl
vocabulary (``https://open-pulse.epfl.ch/ontology/crawl#``, prefix
``crawl:``) and loads them into the named graph :data:`CRAWL_GRAPH`.

The graph **accumulates**:

* nodes and edges are only ever added, as Neo4j's ``MERGE`` did;
* a node's single values (name, platform id, platform, subkind, owner
  handle, contributor count) are replaced by each upload that describes
  the node;
* ``crawl:exploredAt`` is written only when the crawler explored the
  node, so a later crawl that merely *mentions* an explored node never
  clears it.

Identifiers are the crawler's URLs (``https://github.com/{login}``,
``https://github.com/{owner}/{repo}``, ``https://zenodo.org/…``), the same
IRIs the extractor's graph uses for repositories.

This module has no Hub imports: the pipeline step, the migration script
and the Hub all use the vocabulary constants defined here.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
import uuid
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, unquote, urlparse

if TYPE_CHECKING:
    from open_pulse.services.sparql_store import SparqlStoreService

logger = logging.getLogger(__name__)

# -- Vocabulary ---------------------------------------------------------------

CRAWL_GRAPH = "urn:pulse:graph:crawl"
"""The one named graph that holds the crawl graph."""

CRAWL = "https://open-pulse.epfl.ch/ontology/crawl#"
PULSE = "https://open-pulse.epfl.ch/ontology#"
SCHEMA = "http://schema.org/"
PROV = "http://www.w3.org/ns/prov#"
RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
XSD = "http://www.w3.org/2001/XMLSchema#"

USER_ACCOUNT = CRAWL + "UserAccount"
ORG_ACCOUNT = CRAWL + "OrganizationAccount"
RESOURCE = CRAWL + "Resource"
CRAWL_RUN = CRAWL + "CrawlRun"

NAME = SCHEMA + "name"
PLATFORM_ID = PULSE + "platformInternalId"
PLATFORM = PULSE + "platform"
PLATFORM_NAME = CRAWL + "platformName"
SUBKIND = CRAWL + "subkind"
OWNER_HANDLE = CRAWL + "ownerHandle"
CONTRIBUTOR_COUNT = CRAWL + "contributorCount"
EXPLORED_AT = CRAWL + "exploredAt"

SINGLE_VALUED: tuple[str, ...] = (
    NAME,
    PLATFORM_ID,
    PLATFORM,
    PLATFORM_NAME,
    SUBKIND,
    OWNER_HANDLE,
    CONTRIBUTOR_COUNT,
)
"""Values an upload replaces on every node it describes."""

PREFIXES = (
    f"PREFIX crawl: <{CRAWL}>\n"
    f"PREFIX pulse: <{PULSE}>\n"
    f"PREFIX schema: <{SCHEMA}>\n"
    f"PREFIX prov: <{PROV}>\n"
    f"PREFIX xsd: <{XSD}>\n"
)

# The node kinds the old Neo4j graph used, per class. The Hub keeps these
# names in its row shapes ("Repo" / "User" / "Org"), so callers did not change.
KIND_FOR_CLASS: dict[str, str] = {
    USER_ACCOUNT: "User",
    ORG_ACCOUNT: "Org",
    RESOURCE: "Repo",
}
CLASS_FOR_KIND: dict[str, str] = {kind: cls for cls, kind in KIND_FOR_CLASS.items()}

# One entry per crawl relation: the old Neo4j relation name, the crawl
# property's local name, and the node kinds at each end ("" = either account
# kind, decided by the node's own type).
_EDGES: tuple[tuple[str, str, str, str], ...] = (
    ("OWNS", "owns", "", "Repo"),
    ("MEMBER_OF", "memberOf", "User", "Org"),
    ("CONTRIBUTES_TO", "contributesTo", "User", "Repo"),
    ("FORK_OF", "forkOf", "Repo", "Repo"),
    ("DEPENDS_ON", "dependsOn", "Repo", "Repo"),
    ("FOLLOWS", "follows", "User", "User"),
    ("STARRED", "starred", "User", "Repo"),
    ("WATCHES", "watches", "User", "Repo"),
    ("OPENED_ISSUE", "openedIssueIn", "User", "Repo"),
    ("OPENED_PR", "openedPullRequestIn", "User", "Repo"),
    ("COMMENTED_ON", "commentedIn", "User", "Repo"),
    ("REVIEWED_PR", "reviewedPullRequestIn", "User", "Repo"),
)

EDGE_PROPERTY: dict[str, str] = {rel: CRAWL + local for rel, local, _, _ in _EDGES}
"""Crawl property IRI per old Neo4j relation name (``"OWNS"`` → ``crawl:owns``)."""

CYPHER_REL_FOR: dict[str, str] = {CRAWL + local: rel for rel, local, _, _ in _EDGES}
"""Old Neo4j relation name per crawl property IRI. The Hub fills its ``rel``
field from it, and the benchmark against the legacy store pairs on it."""

EDGE_ENDS: dict[str, tuple[str, str]] = {
    CRAWL + local: (src, dst) for _, local, src, dst in _EDGES
}
"""Node kind at the (subject, object) end of each crawl property."""

# pulse:PlatformEnumeration member per crawler platform name. A platform not
# listed here (a self-hosted GitLab host, DataCite, …) is kept as the literal
# ``crawl:platformName`` instead.
_PLATFORM_IRI: dict[str, str] = {
    "github": PULSE + "GitHub",
    "gitlab": PULSE + "GitLab",
    "bitbucket": PULSE + "Bitbucket",
    "huggingface": PULSE + "HuggingFace",
    "zenodo": PULSE + "Zenodo",
    "infoscience": PULSE + "Infoscience",
    "orcid": PULSE + "ORCID",
    "ror": PULSE + "ROR",
}
PLATFORM_NAME_FOR_IRI: dict[str, str] = {iri: n for n, iri in _PLATFORM_IRI.items()}

# Canonical platform name per known host, for nodes the crawler did not
# stamp with a ``platform`` (older payloads, edge-only stubs).
_HOST_PLATFORM = {
    "github.com": "github",
    "gitlab.com": "gitlab",
    "huggingface.co": "huggingface",
    "zenodo.org": "zenodo",
    "infoscience.epfl.ch": "infoscience",
    "orcid.org": "orcid",
    "ror.org": "ror",
}

GH_URL_PREFIX = "https://github.com/"


# -- Identifier normalisation -------------------------------------------------


def gh_url(value: str | None) -> str:
    """Normalise a crawler identifier to its URL.

    The crawler keys its node dicts by URL but keeps edge lists as bare
    GitHub shorthand (``login`` / ``owner/repo``). Idempotent: a value that
    is already an ``https://`` URL passes through unchanged.
    """
    if not value:
        return ""
    return value if value.startswith(("https://", "http://")) else GH_URL_PREFIX + value


def from_gh_url(value: str | None) -> str:
    """Strip the ``https://github.com/`` prefix (idempotent) and undo the
    percent-encoding :func:`iri_text` adds."""
    if not value:
        return ""
    if not value.startswith(GH_URL_PREFIX):
        return value
    # Logins and repository names hold no ``%``; an escape comes from
    # :func:`iri_text` (``dependabot%5Bbot%5D``), so undo it for display.
    return unquote(value[len(GH_URL_PREFIX) :])


def platform_of(url: str) -> str:
    """Platform name for a URL host (``github.com`` → ``github``), the bare
    host for an unknown one, or ``""``."""
    if not url:
        return ""
    host = urlparse(url).netloc.lower()
    if not host:
        return ""
    return _HOST_PLATFORM.get(host, host)


# -- N-Triples terms ----------------------------------------------------------

# Characters an N-Triples IRIREF may not contain; percent-encoded on the way
# out so a stray space or quote in a crawler key cannot break the document
# (or, in a SPARQL update, close the IRI early).
_IRI_UNSAFE = frozenset('<>"{}|^`\\')
# Allowed only in an IPv6 host. GitHub bot logins carry them in the path
# (``dependabot[bot]``), and Oxigraph rejects them there.
_PATH_UNSAFE = frozenset("[]")
# A ``%`` that does not start a ``%XX`` escape.
_STRAY_PERCENT = re.compile(r"%(?![0-9A-Fa-f]{2})")


def _authority_end(value: str) -> int:
    """Index where the path starts (after ``scheme://host``), or 0."""
    scheme = value.find("://")
    if scheme < 0:
        return 0
    slash = value.find("/", scheme + 3)
    return len(value) if slash < 0 else slash


def iri_text(value: str) -> str:
    """``value`` with every character an IRI may not hold percent-encoded.

    This is the form the crawl graph stores, so readers that compare IRIs
    from query results against a crawler URL compare against this.
    """
    value = _STRAY_PERCENT.sub("%25", value)
    start = _authority_end(value)
    if not any(
        ch in _IRI_UNSAFE or ord(ch) <= 0x20 or (i >= start and ch in _PATH_UNSAFE)
        for i, ch in enumerate(value)
    ):
        return value
    return "".join(
        quote(ch, safe="")
        if ch in _IRI_UNSAFE or ord(ch) <= 0x20 or (i >= start and ch in _PATH_UNSAFE)
        else ch
        for i, ch in enumerate(value)
    )


def iri(value: str) -> str:
    """``value`` as an N-Triples / SPARQL IRI reference."""
    return f"<{iri_text(value)}>"


def literal(value: Any, datatype: str | None = None) -> str:
    """``value`` as an N-Triples literal (escaped), typed when asked."""
    text = str(value)
    escaped = (
        text.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
    )
    return f'"{escaped}"' + (f"^^<{datatype}>" if datatype else "")


# -- Building the triples -----------------------------------------------------


@dataclass
class CrawlTriples:
    """The triples for one crawler graph, plus what the upload must reset."""

    lines: list[str] = field(default_factory=list)
    described: list[str] = field(default_factory=list)
    """Node IRIs whose single values this upload replaces."""
    explored: list[str] = field(default_factory=list)
    """Node IRIs whose ``crawl:exploredAt`` this upload replaces."""
    counts: dict[str, int] = field(default_factory=dict)

    def add(self, subject: str, predicate: str, obj: str) -> None:
        self.lines.append(f"{iri(subject)} {iri(predicate)} {obj} .")

    def ntriples(self) -> bytes:
        """The triples as an N-Triples document, without duplicates."""
        return (
            ("\n".join(dict.fromkeys(self.lines)) + "\n").encode("utf-8")
            if self.lines
            else b""
        )


def _explored_at(node: Mapping[str, Any], fallback: str) -> str | None:
    if not node.get("is_explored"):
        return None
    stamp = node.get("exploration_timestamp")
    if isinstance(stamp, str) and stamp:
        try:
            dt.datetime.fromisoformat(stamp)
            return stamp
        except ValueError:
            pass
    return fallback


def _describe(
    out: CrawlTriples,
    url: str,
    kind: str,
    node: Mapping[str, Any],
    *,
    now: str,
    owner: str = "",
) -> None:
    out.add(url, RDF_TYPE, iri(CLASS_FOR_KIND[kind]))
    out.described.append(url)
    name = node.get("name")
    if isinstance(name, str) and name.strip():
        out.add(url, NAME, literal(name))
    platform_id = node.get("id")
    if platform_id not in (None, "", 0):
        out.add(url, PLATFORM_ID, literal(platform_id))
    platform = (node.get("platform") or platform_of(url) or "").strip()
    if platform:
        if platform.lower() in _PLATFORM_IRI:
            out.add(url, PLATFORM, iri(_PLATFORM_IRI[platform.lower()]))
        else:
            out.add(url, PLATFORM_NAME, literal(platform))
    subkind = node.get("subkind")
    if isinstance(subkind, str) and subkind:
        out.add(url, SUBKIND, literal(subkind))
    if owner:
        out.add(url, OWNER_HANDLE, literal(owner))
    count = node.get("contributor_count")
    if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
        out.add(url, CONTRIBUTOR_COUNT, literal(count, XSD + "integer"))
    explored = _explored_at(node, now)
    if explored:
        out.add(url, EXPLORED_AT, literal(explored, XSD + "dateTime"))
        out.explored.append(url)


def _repo_owner(url: str, node: Mapping[str, Any]) -> str:
    """The repository's owner handle: the crawler's ``owner``, else the
    owner segment of a GitHub ``owner/repo`` key."""
    owner = node.get("owner") or ""
    if owner:
        return str(owner)
    bare = from_gh_url(url)
    return bare.split("/", 1)[0] if "/" in bare and not bare.startswith("http") else ""


def _edge(out: CrawlTriples, rel: str, src: str, dst: str, src_kind: str = "") -> None:
    prop = EDGE_PROPERTY[rel]
    default_src, dst_kind = EDGE_ENDS[prop]
    out.add(src, prop, iri(dst))
    # Type both ends, as Neo4j's MERGE gave an edge-only node its label.
    out.add(src, RDF_TYPE, iri(CLASS_FOR_KIND[src_kind or default_src]))
    out.add(dst, RDF_TYPE, iri(CLASS_FOR_KIND[dst_kind]))
    out.counts[rel] = out.counts.get(rel, 0) + 1


def _strings(values: Any) -> Iterator[str]:
    for value in values or ():
        if isinstance(value, str) and value:
            yield value


def describe_node(
    out: CrawlTriples, url: str, kind: str, node: Mapping[str, Any], *, now: str
) -> None:
    """Describe one node (``kind`` is ``User``, ``Org`` or ``Repo``) from the
    crawler's property names, which the legacy Neo4j nodes share.

    ``now`` is the explored time for an explored node without a timestamp.
    """
    owner = _repo_owner(url, node) if kind == "Repo" else ""
    _describe(out, url, kind, node, now=now, owner=owner)


def add_edge(
    out: CrawlTriples, rel: str, src: str, dst: str, src_kind: str = ""
) -> None:
    """Add one relation by its old Neo4j name (``"OWNS"``) and type both
    ends. ``src_kind`` picks the account kind where the relation allows
    either (an ``OWNS`` from a user or an organisation)."""
    _edge(out, rel, src, dst, src_kind=src_kind)


def build_triples(
    graph: Mapping[str, Any], *, now: dt.datetime | None = None
) -> CrawlTriples:
    """Turn a crawler graph dict into crawl-vocabulary triples.

    ``now`` is the explored time given to an explored node that carries no
    ``exploration_timestamp`` (injectable for tests).
    """
    stamp = (now or dt.datetime.now(dt.timezone.utc)).replace(microsecond=0).isoformat()
    users: Mapping[str, Mapping[str, Any]] = graph.get("users") or {}
    orgs: Mapping[str, Mapping[str, Any]] = graph.get("orgs") or {}
    repos: Mapping[str, Mapping[str, Any]] = graph.get("repos") or {}
    out = CrawlTriples()

    for key, node in users.items():
        _describe(out, gh_url(node.get("url") or key), "User", node, now=stamp)
    for key, node in orgs.items():
        _describe(out, gh_url(node.get("url") or key), "Org", node, now=stamp)
    for key, node in repos.items():
        url = gh_url(node.get("url") or key)
        _describe(out, url, "Repo", node, now=stamp, owner=_repo_owner(url, node))
    out.counts.update(users=len(users), orgs=len(orgs), repos=len(repos))

    for kind, accounts in (("User", users), ("Org", orgs)):
        for key, node in accounts.items():
            account = gh_url(node.get("url") or key)
            for repo in (
                *_strings(node.get("authored_repositories")),
                *_strings(node.get("forked_repositories")),
            ):
                _edge(out, "OWNS", account, gh_url(repo), src_kind=kind)
    for key, node in orgs.items():
        org = gh_url(node.get("url") or key)
        for member in _strings(node.get("members")):
            _edge(out, "MEMBER_OF", gh_url(member), org)
    for key, node in users.items():
        user = gh_url(node.get("url") or key)
        for target in _strings(node.get("following")):
            followed = gh_url(target)
            if followed != user:
                _edge(out, "FOLLOWS", user, followed)
        for repo in _strings(node.get("starred_repositories")):
            _edge(out, "STARRED", user, gh_url(repo))
        for repo in _strings(node.get("watched_repositories")):
            _edge(out, "WATCHES", user, gh_url(repo))
    for key, node in repos.items():
        repo = gh_url(node.get("url") or key)
        for person in _strings(node.get("contributors")):
            _edge(out, "CONTRIBUTES_TO", gh_url(person), repo)
        parent = (
            node.get("parent_full_name")
            or node.get("source_full_name")
            or node.get("forked_from")
        )
        if isinstance(parent, str) and parent and gh_url(parent) != repo:
            _edge(out, "FORK_OF", repo, gh_url(parent))
        for dep in _strings(node.get("dependencies")):
            _edge(out, "DEPENDS_ON", repo, gh_url(dep))
        for dependent in _strings(node.get("dependents")):
            _edge(out, "DEPENDS_ON", gh_url(dependent), repo)
        for rel, field_name in (
            ("OPENED_ISSUE", "issue_authors"),
            ("OPENED_PR", "pr_authors"),
            ("COMMENTED_ON", "commenters"),
            ("REVIEWED_PR", "pr_reviewers"),
        ):
            for person in _strings(node.get(field_name)):
                _edge(out, rel, gh_url(person), repo)
    return out


def run_record(
    *,
    started: dt.datetime | None = None,
    quest: str = "",
    seeds: Iterable[str] = (),
    source: str = "",
    counts: Mapping[str, int] | None = None,
) -> tuple[str, bytes]:
    """A ``crawl:CrawlRun`` description: ``(run IRI, N-Triples)``.

    Provenance only: the crawl graph keeps accumulating, nodes do not point
    at the run that last saw them.
    """
    started = started or dt.datetime.now(dt.timezone.utc)
    run = f"urn:pulse:crawl-run:{uuid.uuid4()}"
    out = CrawlTriples()
    out.add(run, RDF_TYPE, iri(CRAWL_RUN))
    out.add(
        run,
        PROV + "startedAtTime",
        literal(started.replace(microsecond=0).isoformat(), XSD + "dateTime"),
    )
    if quest:
        out.add(run, CRAWL + "quest", literal(quest))
    for seed in seeds:
        if seed:
            out.add(run, CRAWL + "seed", literal(seed))
    if source:
        out.add(run, CRAWL + "sourceFile", literal(source))
    for key in ("users", "orgs", "repos"):
        if counts and key in counts:
            out.add(
                run,
                CRAWL + f"{key}Described",
                literal(int(counts[key]), XSD + "integer"),
            )
    return run, out.ntriples()


# -- Uploading ----------------------------------------------------------------

_RESET_BATCH = 500


def reset_updates(triples: CrawlTriples, graph: str = CRAWL_GRAPH) -> Iterator[str]:
    """SPARQL updates that remove the values ``triples`` is about to replace:
    the single values of every described node, and the explored time of
    every explored one. Batched so no request grows without bound."""
    single = " ".join(iri(p) for p in SINGLE_VALUED)
    described = list(dict.fromkeys(triples.described))
    explored = list(dict.fromkeys(triples.explored))
    for start in range(0, max(len(described), len(explored)), _RESET_BATCH):
        parts = []
        chunk = described[start : start + _RESET_BATCH]
        if chunk:
            subjects = " ".join(iri(s) for s in chunk)
            parts.append(
                f"DELETE {{ GRAPH {iri(graph)} {{ ?s ?p ?o }} }} WHERE {{ "
                f"VALUES ?p {{ {single} }} VALUES ?s {{ {subjects} }} "
                f"GRAPH {iri(graph)} {{ ?s ?p ?o }} }}"
            )
        chunk = explored[start : start + _RESET_BATCH]
        if chunk:
            subjects = " ".join(iri(s) for s in chunk)
            parts.append(
                f"DELETE {{ GRAPH {iri(graph)} {{ ?s {iri(EXPLORED_AT)} ?o }} }} WHERE {{ "
                f"VALUES ?s {{ {subjects} }} GRAPH {iri(graph)} {{ ?s {iri(EXPLORED_AT)} ?o }} }}"
            )
        yield " ;\n".join(parts)


_POST_CHUNK = 200_000
"""Triples per Graph Store POST, so a large crawl (or a migration) is not
one unbounded request."""


def load_triples(
    store: SparqlStoreService,
    triples: CrawlTriples,
    *,
    started: dt.datetime | None = None,
    quest: str = "",
    seeds: Iterable[str] = (),
    source: str = "",
    graph: str = CRAWL_GRAPH,
) -> dict[str, int]:
    """Load built triples: remove the values they replace, post them, and
    record a ``crawl:CrawlRun``. Returns the counts plus ``"triples"``."""
    for update in reset_updates(triples, graph):
        store.update(update)
    lines = list(dict.fromkeys(triples.lines))
    posted = 0
    for start in range(0, len(lines), _POST_CHUNK):
        chunk = lines[start : start + _POST_CHUNK]
        posted += store.post_ntriples(
            ("\n".join(chunk) + "\n").encode("utf-8"), named_graph=graph
        )
    _, record = run_record(
        started=started, quest=quest, seeds=seeds, source=source, counts=triples.counts
    )
    store.post_ntriples(record, named_graph=graph)
    return {**triples.counts, "triples": posted}


def upload(
    store: SparqlStoreService,
    graph_json: Mapping[str, Any],
    *,
    quest: str = "",
    seeds: Iterable[str] = (),
    source: str = "",
    graph: str = CRAWL_GRAPH,
) -> dict[str, int]:
    """Load a crawler graph into the crawl graph and record the run.

    Removes the values this crawl replaces, then posts the triples and a
    ``crawl:CrawlRun`` through the Graph Store protocol. Safe to repeat:
    the same input leaves the graph as it was.
    """
    started = dt.datetime.now(dt.timezone.utc)
    triples = build_triples(graph_json, now=started)
    counts = load_triples(
        store,
        triples,
        started=started,
        quest=quest,
        seeds=seeds,
        source=source,
        graph=graph,
    )
    logger.info(
        "crawl graph: loaded users=%d orgs=%d repos=%d (%d triples) into <%s>",
        counts.get("users", 0),
        counts.get("orgs", 0),
        counts.get("repos", 0),
        counts["triples"],
        graph,
    )
    return counts


__all__ = [
    "CLASS_FOR_KIND",
    "CRAWL",
    "CRAWL_GRAPH",
    "CYPHER_REL_FOR",
    "EDGE_ENDS",
    "EDGE_PROPERTY",
    "KIND_FOR_CLASS",
    "PREFIXES",
    "CrawlTriples",
    "add_edge",
    "build_triples",
    "describe_node",
    "from_gh_url",
    "gh_url",
    "iri",
    "iri_text",
    "load_triples",
    "reset_updates",
    "run_record",
    "upload",
]
