"""Hub reads of the crawl graph (``urn:pulse:graph:crawl``).

The crawler's graph of accounts and resources lives in the SPARQL store, in
the crawl vocabulary (:mod:`open_pulse.services.crawl_rdf`). These helpers
answer the questions the Hub used to ask Neo4j, and return the same row
shapes, so callers did not change:

* a neighbour row is ``{rel, outgoing, kind, full_name, login, name}``, with
  ``rel`` the old relation name (``CONTRIBUTES_TO``, ``OWNS``, …) and
  ``kind`` one of ``Repo`` / ``User`` / ``Org``;
* GitHub identifiers come back as bare slugs (``owner/repo``, ``login``);
  other platforms keep their URL.

Every query goes through :func:`stores.sparql_select`, so a scoped reader
token only sees the crawl graph when the graph is in its list, and a store
that is down is reported to :func:`stores.track_failures` instead of
looking like an empty graph.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from open_pulse.services import crawl_rdf
from open_pulse.services.crawl_rdf import (
    CRAWL_GRAPH,
    CYPHER_REL_FOR,
    EDGE_ENDS,
    KIND_FOR_CLASS,
    ORG_ACCOUNT,
    PREFIXES,
    USER_ACCOUNT,
    from_gh_url,
    gh_url,
)

from . import stores

GRAPH = f"<{CRAWL_GRAPH}>"
EDGE_VALUES = " ".join(f"<{p}>" for p in CYPHER_REL_FOR)
"""Every crawl edge property, for a ``VALUES ?p { … }`` clause."""

# Friendly names for the relations, shown as group titles on entity pages.
_REL_LABELS: dict[str, str] = {
    "CONTRIBUTES_TO": "contributor",
    "OWNS": "owner",
    "FORK_OF": "fork of",
    "MEMBER_OF": "member of",
    "DEPENDS_ON": "depends on",
    "FOLLOWS": "follows",
    "STARRED": "starred",
    "WATCHES": "watches",
    "OPENED_ISSUE": "opened issue in",
    "OPENED_PR": "opened PR in",
    "COMMENTED_ON": "commented on",
    "REVIEWED_PR": "reviewed PR in",
}


def rel_label(rel: str) -> str:
    """Display label for a relation name (``OWNS`` → ``owner``)."""
    return _REL_LABELS.get(rel, rel.lower().replace("_", " "))


def select(query: str) -> list[dict[str, str]]:
    """Run a SELECT (prefixes added) and flatten each binding to its value."""
    return [
        {var: (cell or {}).get("value", "") for var, cell in row.items()}
        for row in stores.sparql_select(PREFIXES + query)
    ]


def ref(value: str) -> str:
    """A crawler identifier (bare GitHub slug or URL) as a SPARQL IRI."""
    return crawl_rdf.iri(gh_url(value))


def _values(identifiers: Iterable[str]) -> str:
    return " ".join(dict.fromkeys(ref(v) for v in identifiers if v))


def _account_kind(types: str) -> str:
    """``Org`` when the account is typed as an organisation, else ``User``.
    A login can carry both types (the crawl saw it in both roles); the
    organisation wins, as the Neo4j reader preferred the ``Org`` node."""
    names = types.split()
    if ORG_ACCOUNT in names:
        return "Org"
    if USER_ACCOUNT in names:
        return "User"
    return ""


def _kind(types: str) -> str:
    names = types.split()
    for cls in (crawl_rdf.RESOURCE, ORG_ACCOUNT, USER_ACCOUNT):
        if cls in names:
            return KIND_FOR_CLASS[cls]
    return ""


def _neighbour_row(row: dict[str, str]) -> dict[str, Any] | None:
    prop = row.get("p", "")
    rel = CYPHER_REL_FOR.get(prop)
    if rel is None:
        return None
    outgoing = row.get("out") == "true"
    src, dst = EDGE_ENDS[prop]
    kind = dst if outgoing else src
    if not kind:
        kind = _account_kind(row.get("types", "")) or "User"
    other = from_gh_url(row.get("m", ""))
    return {
        "rel": rel,
        "outgoing": outgoing,
        "kind": kind,
        "full_name": other if kind == "Repo" else None,
        "login": other if kind != "Repo" else None,
        "name": row.get("name") or None,
    }


def _neighbours(node: str, limit: int) -> list[dict[str, Any]]:
    query = f"""
SELECT ?p ?out ?m (SAMPLE(?nm) AS ?name)
       (GROUP_CONCAT(DISTINCT STR(?t); separator=" ") AS ?types)
WHERE {{
  VALUES ?p {{ {EDGE_VALUES} }}
  GRAPH {GRAPH} {{
    {{ {node} ?p ?m . BIND(true AS ?out) }}
    UNION
    {{ ?m ?p {node} . BIND(false AS ?out) }}
    OPTIONAL {{ ?m a ?t }}
    OPTIONAL {{ ?m schema:name ?nm }}
  }}
}}
GROUP BY ?p ?out ?m
ORDER BY ?p ?m
LIMIT {int(limit)}"""
    return [r for r in (_neighbour_row(row) for row in select(query)) if r]


def repo_neighbours(slug: str, *, limit: int = 25) -> list[dict[str, Any]]:
    """1-hop neighbours of a resource (``owner/repo`` or URL)."""
    if not slug or ("/" not in slug):
        return []
    return _neighbours(ref(slug), limit)


def user_or_org_neighbours(login: str, *, limit: int = 25) -> list[dict[str, Any]]:
    """1-hop neighbours of an account (bare login or URL)."""
    if not login:
        return []
    return _neighbours(ref(login), limit)


def user_org_profile(login: str) -> dict[str, Any] | None:
    """Counts for an account, or ``None`` when the crawl graph has no such
    account (the GitHub resolver then falls back to its bare page)."""
    if not login:
        return None
    node = ref(login)
    count = (
        "SELECT (COUNT(DISTINCT ?x) AS ?{var}) WHERE {{ GRAPH {g} {{ {pattern} }} }}"
    )
    query = f"""
SELECT ?types ?name ?owned ?orgs ?members ?contributed WHERE {{
  {{ SELECT (GROUP_CONCAT(DISTINCT STR(?t); separator=" ") AS ?types) (SAMPLE(?nm) AS ?name)
     WHERE {{ GRAPH {GRAPH} {{ {node} a ?t . OPTIONAL {{ {node} schema:name ?nm }} }} }} }}
  {{ {count.format(var="owned", g=GRAPH, pattern=f"{node} crawl:owns ?x")} }}
  {{ {count.format(var="orgs", g=GRAPH, pattern=f"{node} crawl:memberOf ?x")} }}
  {{ {count.format(var="members", g=GRAPH, pattern=f"?x crawl:memberOf {node}")} }}
  {{ {count.format(var="contributed", g=GRAPH, pattern=f"{node} crawl:contributesTo ?x")} }}
}}"""
    rows = select(query)
    if not rows:
        return None
    row = rows[0]
    kind = _account_kind(row.get("types", ""))
    if not kind:
        return None
    return {
        "kind": kind,
        "name": (row.get("name") or "").strip(),
        "login": from_gh_url(gh_url(login)) or login,
        "owned_repos": int(row.get("owned") or 0),
        "org_memberships": int(row.get("orgs") or 0),
        "members": int(row.get("members") or 0),
        "contributed_to": int(row.get("contributed") or 0),
    }


def repo_community(slugs: list[str], *, limit: int = 25) -> dict[str, Any]:
    """Contributors and owners across several resources, ranked by how many
    of them each person or account touches."""
    if not slugs:
        return {"contributors": [], "owners": []}
    values = _values(slugs)

    def ranked(prop: str) -> list[dict[str, str]]:
        return select(f"""
SELECT ?a (SAMPLE(?nm) AS ?name) (COUNT(DISTINCT ?r) AS ?n)
       (GROUP_CONCAT(DISTINCT STR(?r); separator=" ") AS ?repos)
       (GROUP_CONCAT(DISTINCT STR(?t); separator=" ") AS ?types)
WHERE {{
  VALUES ?r {{ {values} }}
  GRAPH {GRAPH} {{
    ?a {prop} ?r .
    OPTIONAL {{ ?a a ?t }}
    OPTIONAL {{ ?a schema:name ?nm }}
  }}
}}
GROUP BY ?a
ORDER BY DESC(?n) ?a
LIMIT {int(limit)}""")

    def person(row: dict[str, str]) -> dict[str, Any]:
        return {
            "login": from_gh_url(row.get("a")),
            "name": (row.get("name") or "").strip(),
            "n_repos": int(row.get("n") or 0),
            "repos": [from_gh_url(r) for r in (row.get("repos") or "").split()],
        }

    return {
        "contributors": [
            person(r) for r in ranked("crawl:contributesTo") if r.get("a")
        ],
        "owners": [
            {**person(r), "kind": _account_kind(r.get("types", ""))}
            for r in ranked("crawl:owns")
            if r.get("a")
        ],
    }


def repo_stats(slugs: list[str]) -> dict[str, dict[str, Any]]:
    """Per resource: whether the crawl graph has it, its contributor count
    and its owner. Keys are the slugs as given."""
    if not slugs:
        return {}
    values = _values(slugs)
    counts = {
        row["r"]: int(row.get("n") or 0)
        for row in select(f"""
SELECT ?r (COUNT(DISTINCT ?u) AS ?n) WHERE {{
  VALUES ?r {{ {values} }}
  GRAPH {GRAPH} {{ ?r a crawl:Resource . OPTIONAL {{ ?u crawl:contributesTo ?r }} }}
}}
GROUP BY ?r""")
        if row.get("r")
    }
    owners: dict[str, dict[str, str]] = {}
    for row in select(f"""
SELECT ?r ?o (SAMPLE(?nm) AS ?name)
       (GROUP_CONCAT(DISTINCT STR(?t); separator=" ") AS ?types)
WHERE {{
  VALUES ?r {{ {values} }}
  GRAPH {GRAPH} {{ ?o crawl:owns ?r . OPTIONAL {{ ?o a ?t }} OPTIONAL {{ ?o schema:name ?nm }} }}
}}
GROUP BY ?r ?o
ORDER BY ?r ?o"""):
        owners.setdefault(row.get("r", ""), row)
    out: dict[str, dict[str, Any]] = {}
    for slug in slugs:
        url = gh_url(slug)
        key = crawl_rdf.iri_text(url)  # the form the query returns
        owner = owners.get(key, {})
        out[from_gh_url(url)] = {
            "indexed": key in counts,
            "contributors": counts.get(key, 0),
            "owner_login": from_gh_url(owner.get("o")),
            "owner_name": owner.get("name") or "",
            "owner_kind": _account_kind(owner.get("types", "")) if owner else "",
        }
    return out


def presence(url: str) -> dict[str, Any] | None:
    """``{kind, degree}`` for a node of the crawl graph, or ``None``."""
    if not url:
        return None
    node = crawl_rdf.iri(url)
    rows = select(f"""
SELECT ?types ?degree WHERE {{
  {{ SELECT (GROUP_CONCAT(DISTINCT STR(?t); separator=" ") AS ?types)
     WHERE {{ GRAPH {GRAPH} {{ {node} a ?t }} }} }}
  {{ SELECT (COUNT(*) AS ?degree) WHERE {{
       VALUES ?p {{ {EDGE_VALUES} }}
       GRAPH {GRAPH} {{ {{ {node} ?p ?x }} UNION {{ ?x ?p {node} }} }} }} }}
}}""")
    if not rows or not rows[0].get("types"):
        return None
    return {"kind": _kind(rows[0]["types"]), "degree": int(rows[0].get("degree") or 0)}


def top_orgs(limit: int = 10) -> list[dict[str, Any]]:
    """Organisation accounts ranked by how many resources they own."""
    return select(f"""
SELECT ?a (SAMPLE(?nm) AS ?name) (COUNT(DISTINCT ?r) AS ?n) WHERE {{
  GRAPH {GRAPH} {{
    ?a a crawl:OrganizationAccount ; crawl:owns ?r .
    OPTIONAL {{ ?a schema:name ?nm }}
  }}
}}
GROUP BY ?a ORDER BY DESC(?n) ?a LIMIT {int(limit)}""")


def top_contributors(limit: int = 10) -> list[dict[str, Any]]:
    """User accounts ranked by how many resources they contribute to."""
    return select(f"""
SELECT ?a (SAMPLE(?nm) AS ?name) (COUNT(DISTINCT ?r) AS ?n) WHERE {{
  GRAPH {GRAPH} {{
    ?a a crawl:UserAccount ; crawl:contributesTo ?r .
    OPTIONAL {{ ?a schema:name ?nm }}
  }}
}}
GROUP BY ?a ORDER BY DESC(?n) ?a LIMIT {int(limit)}""")


def top_repos_by_contributors(limit: int = 10) -> list[dict[str, Any]]:
    """Resources with the most distinct contributors (more than one)."""
    return select(f"""
SELECT ?r (COUNT(DISTINCT ?u) AS ?n) WHERE {{
  GRAPH {GRAPH} {{ ?u crawl:contributesTo ?r }}
}}
GROUP BY ?r HAVING (COUNT(DISTINCT ?u) > 1)
ORDER BY DESC(?n) ?r LIMIT {int(limit)}""")


COUNTS_QUERY = (
    PREFIXES
    + f"""
SELECT ?kind (COUNT(DISTINCT ?s) AS ?n) WHERE {{
  VALUES (?t ?kind) {{
    (crawl:Resource "repos") (crawl:UserAccount "users") (crawl:OrganizationAccount "orgs")
  }}
  GRAPH {GRAPH} {{ ?s a ?t }}
}}
GROUP BY ?kind"""
)
"""Accounts and resources in the crawl graph, by kind."""

EDGE_COUNT_QUERY = (
    PREFIXES
    + f"""
SELECT (COUNT(*) AS ?n) WHERE {{
  VALUES ?p {{ {EDGE_VALUES} }}
  GRAPH {GRAPH} {{ ?s ?p ?o }}
}}"""
)
"""Edges in the crawl graph."""


__all__ = [
    "COUNTS_QUERY",
    "EDGE_COUNT_QUERY",
    "GRAPH",
    "presence",
    "rel_label",
    "repo_community",
    "repo_neighbours",
    "repo_stats",
    "select",
    "top_contributors",
    "top_orgs",
    "top_repos_by_contributors",
    "user_or_org_neighbours",
    "user_org_profile",
]
