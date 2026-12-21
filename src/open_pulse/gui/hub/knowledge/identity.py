"""Cross-store person identity harmonization.

The two graphs identify people differently: the **crawl graph** keys contributors by
their GitHub login (``caviri`` → "Carlos Vivar Rios"), while the **RDF** store's
``schema:author`` edges key them by **ORCID** (``orcid.org/0000-…``). So the
same person can show up twice — a crawl-graph "contributed by" row and a disconnected
RDF "authored by" row — and the contributor never gets an RDF chip.

This module bridges them **using only local data, no external API**. The ORCID
author node in the RDF usually carries its own ``schema:name`` and, crucially,
``pulse:githubUsername`` — so we resolve the person's **name** (used as the
display label) and bridge ORCID ↔ GitHub **authoritatively** via that handle.
On a match the RDF author is rewritten onto the GitHub identity so the
downstream merge collapses the rows into one (crawl + RDF) carrying the ORCID
for a logo-link. Fallbacks, in order: githubUsername → exact normalised-name
match against a crawl-graph contributor → the local ``authors`` index for the name.
Name matching is exact-after-normalisation only, so a common name can't wrongly
fuse two people; unmatched ORCID authors keep their own row but are labelled by
name (the ORCID itself shows only as the logo-link).
"""

from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import replace

from collections.abc import Callable
from typing import Any

from . import duckdb_browser as ddb
from . import stores
from .entity import Neighbour
from .ttl_cache import TTLCache

log = logging.getLogger(__name__)


def _norm_name(s: str) -> str:
    """Lower-case, strip accents + punctuation, collapse spaces — so
    "Oksana Riba‐Grognuz" and "Oksana Riba Grognuz" compare equal while two
    genuinely different names don't."""
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


# ── Lookup memoisation ───────────────────────────────────────────────────
#
# Every lookup below is memoised. These used to be plain module dicts: never
# evicted, never expired, and they stored the empty answer a store outage
# produces — so one SPARQL timeout left a person nameless / a repo without
# commit counts until the hub restarted. Now: bounded LRU, one-hour TTL (a
# name added by a later ingest shows up without a restart), and a lookup that
# hit a failing store is returned but not remembered.
_LOOKUP_TTL = 3600.0
_LOOKUP_MAX = 4096


def _lookup_cache() -> TTLCache:
    return TTLCache(ttl=_LOOKUP_TTL, maxsize=_LOOKUP_MAX)


def _memo(cache: TTLCache, key: str, fn: Callable[[], tuple[Any, bool]]) -> Any:
    """Memoise ``fn`` under ``key``. ``fn`` returns ``(value, ok)``; the value
    is cached only when ``ok`` *and* no backend failure was swallowed by the
    stores while it ran (``stores.track_failures``). Concurrent callers for
    one key share a single computation.

    Entries are held per named-graph ceiling of the caller
    (``stores.get_scope_graphs``): the lookups read the RDF store, so a value
    computed for an unrestricted caller must not be served to a graph-scoped
    reader token (same rule as ``qdrant.cached_panel``)."""

    def _run() -> tuple[Any, bool]:
        with stores.track_failures() as failures:
            value, ok = fn()
        return value, ok and not failures

    scoped_key = (key, tuple(sorted(stores.get_scope_graphs())))
    return cache.get_or_compute(scoped_key, _run, cache_if=lambda r: r[1])[0]


_ORCID_INFO_CACHE = _lookup_cache()


def _orcid_rdf_info(orcid_url: str) -> tuple[str, str]:
    """``(name, github_url)`` for an ORCID node from the RDF — unscoped so it
    works regardless of the pinned graph. Either may be ``""``. Cached."""

    def _lookup() -> tuple[tuple[str, str], bool]:
        name = gh = ""
        try:
            for r in stores.sparql_describe(orcid_url, limit=80, scoped=False):
                p = r.get("p", {}).get("value", "").lower()
                o = r.get("o", {}).get("value", "")
                if not o:
                    continue
                if "githubusername" in p and not gh:
                    gh = o
                elif (
                    p.endswith("#name")
                    or p.endswith("/name")
                    or p.endswith("label")
                    or p.endswith("fullname")
                ) and not name:
                    name = o
        except Exception as exc:  # noqa: BLE001
            log.warning("orcid rdf info failed (%s): %s", orcid_url, exc)
            return (name, gh), False
        return (name, gh), True

    return _memo(_ORCID_INFO_CACHE, orcid_url, _lookup)


# DuckDB person stores that map an ORCID → display name, tried in order.
# ``(collection, orcid_column, name_sql)`` — name_sql is a hardcoded expression
# (no user input) that builds the display name, coalescing the parts a given
# store carries. Reconciling across all of them — not just OpenAlex ``authors``
# — is the point: a person absent from one store is often named in another
# (e.g. an EPFL contributor only in ``orcid_epfl_persons``).
_PERSON_STORES: tuple[tuple[str, str, str], ...] = (
    ("authors", "orcid", "display_name"),
    (
        "infoscience_persons",
        "orcid",
        "COALESCE(display_name, NULLIF(concat_ws(' ', given_name, family_name), ''))",
    ),
    (
        "orcid_epfl_persons",
        "orcid_id",
        "COALESCE(display_name, NULLIF(concat_ws(' ', given_name, family_name), ''))",
    ),
    (
        "orcid_switzerland_persons",
        "orcid_id",
        "COALESCE(display_name, NULLIF(concat_ws(' ', given_name, family_name), ''))",
    ),
    (
        "ethz_research_collection_persons",
        "orcid",
        "COALESCE(display_name, NULLIF(concat_ws(' ', given_name, family_name), ''))",
    ),
    ("snsf_persons", "orcid", "NULLIF(concat_ws(' ', first_name, last_name), '')"),
)
_ORCID_NAME_DUCKDB_CACHE = _lookup_cache()


def _orcid_name_local(orcid_url: str) -> str:
    """Display name for an ORCID, reconciled across every DuckDB person store
    (OpenAlex / Infoscience / ORCID-EPFL / ORCID-CH / ETHZ / SNSF). The ORCID is
    matched on its bare id so a store keying by full URL or by bare id both hit.
    No network; cached; ``""`` if not found anywhere."""

    def _lookup() -> tuple[str, bool]:
        bare = orcid_url.rstrip("/").rsplit("/", 1)[-1]
        errored = False
        for coll, col, name_sql in _PERSON_STORES:
            b = ddb._BACKING.get(coll)
            if b is None:
                continue
            try:
                with ddb._connect(b.db_path) as con:
                    rows = con.execute(
                        f"SELECT {name_sql} FROM {ddb._source_expr(b)} "
                        f'WHERE CAST("{col}" AS VARCHAR) ILIKE ? LIMIT 1',
                        [f"%{bare}%"],
                    ).fetchall()
                if rows and rows[0][0] and str(rows[0][0]).strip():
                    return str(rows[0][0]).strip(), True
            except Exception as exc:  # noqa: BLE001
                errored = True
                log.warning(
                    "orcid name lookup failed (%s on %s): %s", orcid_url, coll, exc
                )
        # "Not found" is only a cacheable answer if every store was readable.
        return "", not errored

    return _memo(_ORCID_NAME_DUCKDB_CACHE, orcid_url, _lookup)


def _hub_url_for_github(github_url: str) -> str:
    """``https://github.com/marftn`` → ``/hub/github.com/marftn`` (the in-hub
    identity a crawl-graph contributor neighbour carries)."""
    stripped = re.sub(r"^https?://(www\.)?", "", (github_url or "").strip()).rstrip("/")
    return "/hub/" + stripped if stripped else ""


def _is_orcid(url: str) -> bool:
    return "orcid.org/" in (url or "").lower()


def harmonize_people(neighbours: list[Neighbour]) -> list[Neighbour]:
    """Bridge RDF ORCID authors onto matching crawl-graph github contributors.

    A matched ORCID author is rewritten onto the github contributor's identity
    (so the downstream merge corroborates it) carrying its ORCID; unmatched
    ORCID authors keep their own row, labelled by name. Non-people edges pass
    through untouched."""
    by_hub: dict[str, Neighbour] = {}
    by_name: dict[str, Neighbour] = {}
    for n in neighbours:
        if n.category == "people" and "github.com" in (n.hub_url or ""):
            by_hub.setdefault(n.hub_url, n)
            if n.label:
                by_name.setdefault(_norm_name(n.label), n)

    out: list[Neighbour] = []
    for n in neighbours:
        if n.category != "people" or not _is_orcid(n.external_url):
            out.append(n)
            continue
        rdf_name, github_url = _orcid_rdf_info(n.external_url)
        name = rdf_name or _orcid_name_local(n.external_url)
        # Bridge: authoritative githubUsername first, then exact name.
        match = by_hub.get(_hub_url_for_github(github_url)) if github_url else None
        if match is None and name:
            match = by_name.get(_norm_name(name))
        if match is not None:
            out.append(
                replace(
                    n,
                    hub_url=match.hub_url,
                    label=match.label or name,
                    orcid_url=n.external_url,
                )
            )
        elif name:
            out.append(replace(n, label=name, orcid_url=n.external_url))
        else:
            out.append(replace(n, orcid_url=n.external_url))
    return out


_NODE_NAME_CACHE = _lookup_cache()


def _rdf_node_name(iri: str) -> str:
    """The ``schema:name`` / ``dc:title`` of an RDF node (a cited publication's
    DOI carries its title there) — unscoped + cached. ``""`` if none."""

    def _lookup() -> tuple[str, bool]:
        name = ""
        ok = True
        try:
            for r in stores.sparql_describe(iri, limit=60, scoped=False):
                p = r.get("p", {}).get("value", "").lower()
                o = r.get("o", {}).get("value", "")
                if o and (
                    p.endswith("#name")
                    or p.endswith("/name")
                    or p.endswith("title")
                    or p.endswith("label")
                    or p.endswith("headline")
                ):
                    name = o
                    break
        except Exception as exc:  # noqa: BLE001
            ok = False
            log.warning("rdf node name failed (%s): %s", iri, exc)
        return re.sub(r"<[^>]+>", "", name).strip()[:120], ok

    return _memo(_NODE_NAME_CACHE, iri, _lookup)


# DuckDB publication stores that map a DOI → title, tried in order. Reconciling
# across all of them means a cited work indexed in Infoscience / Zenodo / ETHZ /
# HF-papers but not OpenAlex still gets a title.
_WORK_STORES: tuple[tuple[str, str, str], ...] = (
    ("works", "doi", "title"),
    ("infoscience_articles", "doi", "title"),
    ("zenodo_records", "doi", "title"),
    ("ethz_research_collection_articles", "doi", "title"),
    ("huggingface_papers", "doi", "title"),
)
_DOI_TITLE_DUCKDB_CACHE = _lookup_cache()


def _doi_title_duckdb(doi_url: str) -> str:
    """Title for a DOI, reconciled across every DuckDB publication store. The
    DOI is matched on its bare id (``10.x/…``) so full-URL or bare columns both
    hit. No network; cached; ``""`` if not found anywhere."""

    def _lookup() -> tuple[str, bool]:
        bare = re.sub(r"^https?://(dx\.)?doi\.org/", "", doi_url, flags=re.I).strip("/")
        if not bare:
            return "", True
        errored = False
        for coll, col, title_col in _WORK_STORES:
            b = ddb._BACKING.get(coll)
            if b is None:
                continue
            try:
                with ddb._connect(b.db_path) as con:
                    rows = con.execute(
                        f'SELECT "{title_col}" FROM {ddb._source_expr(b)} '
                        f'WHERE CAST("{col}" AS VARCHAR) ILIKE ? LIMIT 1',
                        [f"%{bare}%"],
                    ).fetchall()
                if rows and rows[0][0] and str(rows[0][0]).strip():
                    return re.sub(r"<[^>]+>", "", str(rows[0][0])).strip()[:120], True
            except Exception as exc:  # noqa: BLE001
                errored = True
                log.warning(
                    "doi title lookup failed (%s on %s): %s", doi_url, coll, exc
                )
        return "", not errored

    return _memo(_DOI_TITLE_DUCKDB_CACHE, doi_url, _lookup)


def harmonize_works(neighbours: list[Neighbour]) -> list[Neighbour]:
    """Label cited-work (publication) edges by their title.

    A ``cites`` / ``references`` edge points at a DOI whose RDF node carries the
    publication's ``schema:name`` (title); use it as the label so the row reads
    as a paper title rather than a bare DOI. The DOI stays as the edge's link +
    source logo (the reference) — mirroring the name-as-label / ORCID-as-logo
    treatment for people."""
    out: list[Neighbour] = []
    for n in neighbours:
        if n.category == "works" and n.external_url:
            title = _rdf_node_name(n.external_url) or _doi_title_duckdb(n.external_url)
            if title and _norm_name(title) != _norm_name(n.label):
                out.append(replace(n, label=title))
                continue
        out.append(n)
    return out


# DuckDB org stores that map a ROR id → institution name, tried in order.
_ROR_STORES: tuple[tuple[str, str, str], ...] = (
    ("institutions", "ror", "display_name"),
    ("ror_worldwide", "ror_id", "name"),
    ("ror_epfl_ethz", "ror_id", "name"),
    ("ror_switzerland", "ror_id", "name"),
)
_ROR_NAME_CACHE = _lookup_cache()
_ORG_ROR_CACHE = _lookup_cache()


def _ror_name(ror_url: str) -> str:
    """Institution name for a ROR iD — the RDF node's name first, then the
    DuckDB ROR / institutions stores. Cached; matched on the bare ROR id."""

    def _lookup() -> tuple[str, bool]:
        # A SPARQL failure inside ``_rdf_node_name`` is seen by ``_memo``'s
        # tracker, so a DuckDB fallback name is used but not pinned over the
        # RDF one.
        name = _rdf_node_name(ror_url)
        if name:
            return name, True
        bare = ror_url.rstrip("/").rsplit("/", 1)[-1]
        errored = False
        for coll, col, name_col in _ROR_STORES:
            b = ddb._BACKING.get(coll)
            if b is None:
                continue
            try:
                with ddb._connect(b.db_path) as con:
                    rows = con.execute(
                        f'SELECT "{name_col}" FROM {ddb._source_expr(b)} '
                        f'WHERE CAST("{col}" AS VARCHAR) ILIKE ? LIMIT 1',
                        [f"%{bare}%"],
                    ).fetchall()
                if rows and rows[0][0] and str(rows[0][0]).strip():
                    return str(rows[0][0]).strip(), True
            except Exception as exc:  # noqa: BLE001
                errored = True
                log.warning("ror name lookup failed (%s on %s): %s", ror_url, coll, exc)
        return "", not errored

    return _memo(_ROR_NAME_CACHE, ror_url, _lookup)


def _github_org_ror(github_url: str) -> str:
    """The ``unitOf`` ROR iD of a github org (the institution it's a unit of),
    from the unscoped RDF. Cached; ``""`` if none."""

    def _lookup() -> tuple[str, bool]:
        try:
            for r in stores.sparql_describe(github_url, limit=120, scoped=False):
                p = r.get("p", {}).get("value", "").lower()
                o = r.get("o", {}).get("value", "")
                if p.endswith("unitof") and "ror.org/" in o.lower():
                    return o, True
        except Exception as exc:  # noqa: BLE001
            log.warning("github org ror lookup failed (%s): %s", github_url, exc)
            return "", False
        return "", True

    return _memo(_ORG_ROR_CACHE, github_url, _lookup)


def harmonize_orgs(neighbours: list[Neighbour]) -> list[Neighbour]:
    """Identity across organisations — the same name-as-label / id-as-reference
    treatment as people and publications.

    * A **github org** carries its ``unitOf`` ROR as an extra reference logo.
    * An org edge pointing straight at a **ROR** is labelled by the institution
      **name** (the ROR stays as the link + logo) instead of a bare ROR id; and
      when that ROR is the parent of a github org also present, it's rewritten
      onto the github identity so the two collapse into one corroborated row
      (the same org, two identifiers) on the downstream re-merge."""
    # Index github orgs by their unitOf ROR (lower-cased) → in-hub identity.
    ror_to_github: dict[str, str] = {}
    for n in neighbours:
        if n.category == "orgs" and "github.com/" in (n.external_url or "").lower():
            ror = _github_org_ror(n.external_url)
            if ror:
                ror_to_github.setdefault(
                    ror.rstrip("/").lower(), n.hub_url or n.external_url
                )

    out: list[Neighbour] = []
    for n in neighbours:
        if n.category != "orgs" or not n.external_url:
            out.append(n)
            continue
        ext = n.external_url.lower()
        if "ror.org/" in ext:
            name = _ror_name(n.external_url)
            gh_identity = ror_to_github.get(ext.rstrip("/"))
            if gh_identity:
                # Same org as a present github org → adopt its identity so the
                # merge corroborates them; carry the ROR as the reference.
                out.append(
                    replace(
                        n,
                        hub_url=gh_identity,
                        label=name or n.label,
                        ror_url=n.external_url,
                    )
                )
                continue
            if name and _norm_name(name) != _norm_name(n.label):
                out.append(replace(n, label=name, ror_url=n.external_url))
                continue
        elif "github.com/" in ext:
            ror = _github_org_ror(n.external_url)
            if ror:
                out.append(replace(n, ror_url=ror))
                continue
        out.append(n)
    return out


def _contrib_key(url: str) -> str:
    return re.sub(r"^https?://(www\.)?", "", (url or "").lower()).rstrip("/")


_REPO_CONTRIB_CACHE = _lookup_cache()


def _repo_contributions(repo_url: str) -> dict[str, tuple[int, str, str]]:
    """``{author_key: (commit_count, first_date, last_date)}`` for a repo, from
    the RDF Contribution nodes (``contributionTo`` → repo, ``schema:author`` →
    person). Queried across all named graphs (the data is graph-specific) +
    cached. ``author_key`` is the scheme-stripped author IRI."""
    if not stores.is_safe_iri(repo_url):
        # Never splice a URL that could close the ``<…>`` into the query.
        return {}

    def _lookup() -> tuple[dict[str, tuple[int, str, str]], bool]:
        stats: dict[str, tuple[int, str, str]] = {}
        try:
            rows = stores.sparql_select(
                "PREFIX pulse: <https://open-pulse.epfl.ch/ontology#> "
                "PREFIX schema: <http://schema.org/> "
                "SELECT ?author "
                "(MAX(<http://www.w3.org/2001/XMLSchema#integer>(?n)) AS ?count) "
                "(MIN(?first) AS ?f) (MAX(?last) AS ?l) WHERE { GRAPH ?g { "
                f"?c pulse:contributionTo <{repo_url}> ; schema:author ?author ; "
                "pulse:contributionCount ?n . "
                "OPTIONAL { ?c pulse:firstContributionDate ?first } "
                "OPTIONAL { ?c pulse:lastContributionDate ?last } } } "
                "GROUP BY ?author LIMIT 500"
            )
            for r in rows:
                author = r.get("author", {}).get("value", "")
                if not author:
                    continue
                try:
                    cnt = int(r.get("count", {}).get("value") or 0)
                except (TypeError, ValueError):
                    cnt = 0
                first = (r.get("f", {}).get("value") or "")[:10]
                last = (r.get("l", {}).get("value") or "")[:10]
                stats[_contrib_key(author)] = (cnt, first, last)
        except Exception as exc:  # noqa: BLE001
            log.warning("repo contributions failed (%s): %s", repo_url, exc)
            return stats, False
        return stats, True

    return _memo(_REPO_CONTRIB_CACHE, repo_url, _lookup)


def attach_contributions(neighbours: list[Neighbour], repo_url: str) -> list[Neighbour]:
    """Decorate each contributor edge with their commit count + first/last date
    for this repo (from the RDF Contribution nodes). Matches a contributor to a
    Contribution by any of their identities (github hub_url / external / ORCID)."""
    stats = _repo_contributions(repo_url)
    if not stats:
        return neighbours
    out: list[Neighbour] = []
    for n in neighbours:
        if n.category == "people":
            cands = (
                _contrib_key((n.hub_url or "").replace("/hub/", "")),
                _contrib_key(n.external_url),
                _contrib_key(n.orcid_url),
            )
            hit = next((stats[c] for c in cands if c and c in stats), None)
            if hit:
                out.append(
                    replace(
                        n,
                        contribution_count=hit[0],
                        first_contribution=hit[1],
                        last_contribution=hit[2],
                    )
                )
                continue
        out.append(n)
    return out
