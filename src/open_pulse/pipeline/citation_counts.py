"""Quest step ``citation_counts``: how many works cite each software's paper.

Reads every ``pulse:describedBy`` link (repository → the paper that
describes it) from the SPARQL store, asks OpenAlex how many distinct works
cite those papers, and writes one ``pulse:CitationCount`` per repository,
plus one per publication year of the citing works, to
``{graph_base}/{YYYY-MM-DD}``.

Why a step of its own, after ``sparql_upload``, rather than part of the
extractor: counts change every day while a repository's description does
not, so the step can be re-run alone (``quest run-step citation_counts``)
without re-extracting anything, and it never slows the extractor down. Each
day's graph is kept, which gives the history.

Why ``describedBy`` and not ``schema:citation``: ``schema:citation`` holds
every paper linked to a repository, related work included. Counting those
would credit a tool with the citations of every famous paper its README
mentions.

A software's papers (preprint, journal version) are counted together in one
OpenAlex query, so a work citing both counts once. A paper OpenAlex does not
know leaves its repository without a count; that is not a failure. Failures
are OpenAlex errors, listed in ``<output_dir>.citation_counts.failed.json``.
"""

from __future__ import annotations

import json
import logging
import urllib.parse
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from open_pulse.services.container import ServiceContainer
from open_pulse.services.openalex import (
    OPENALEX_SOURCE_IRI,
    OpenAlexClient,
    OpenAlexError,
    Work,
    doi_of,
)
from open_pulse.services.sparql_store import _validate_graph_iri
from open_pulse.utils.grimoire.applier_client import (
    resolve_sparql_auth,
    sparql_select,
)

from ._common import (
    atomic_write_json,
    enforce_failure_tolerance,
    failed_items_path,
    resolve_max_failure_ratio,
    services_from_context,
    write_failed_items,
)

logger = logging.getLogger(__name__)

STEP_NAME = "citation_counts"
PULSE = "https://open-pulse.epfl.ch/ontology#"
SCHEMA = "http://schema.org/"
PROV = "http://www.w3.org/ns/prov#"
DCT = "http://purl.org/dc/terms/"
XSD = "http://www.w3.org/2001/XMLSchema#"
RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"


@dataclass(slots=True)
class RepoCount:
    """One repository's count, as the JSON artifact keeps it."""

    repo: str
    counted: list[str]
    """The describing works OpenAlex knows, as the store names them."""
    total: int
    by_year: dict[int, int] = field(default_factory=dict)
    titles: dict[str, str] = field(default_factory=dict)
    generated_at: str = ""

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> RepoCount:
        return cls(
            repo=str(raw["repo"]),
            counted=[str(w) for w in raw.get("counted") or []],
            total=int(raw["total"]),
            by_year={int(k): int(v) for k, v in (raw.get("by_year") or {}).items()},
            titles={str(k): str(v) for k, v in (raw.get("titles") or {}).items()},
            generated_at=str(raw.get("generated_at") or ""),
        )


def _now() -> datetime:
    """Seam for tests: the step's clock."""
    return datetime.now(timezone.utc)


def _make_client(
    services: ServiceContainer, step_cfg: dict[str, Any]
) -> OpenAlexClient:
    """Seam for tests: the OpenAlex client the step uses."""
    return services.openalex.client(
        timeout=float(step_cfg.get("timeout_seconds") or 30.0)
    )


def _is_retry(context: dict[str, object]) -> bool:
    """True on a runner retry attempt (>1) or a ``--resume`` run."""
    attempt = context.get("retry_attempt", 1)
    return bool(context.get("resume")) or (isinstance(attempt, int) and attempt > 1)


# -- Reading the store -------------------------------------------------------


def describing_works_query(source_graph: str | None) -> str:
    """SELECT every (repository, describing work) pair in *source_graph*."""
    pattern = "?repo pulse:describedBy ?work ."
    if source_graph:
        graph = _validate_graph_iri(source_graph, STEP_NAME)
        pattern = f"GRAPH <{graph}> {{ {pattern} }}"
    return (
        f"PREFIX pulse: <{PULSE}>\n"
        "SELECT DISTINCT ?repo ?work WHERE {\n"
        f"  {pattern}\n"
        "  FILTER(isIRI(?repo) && isIRI(?work))\n"
        "}"
    )


def _describing_works(
    context: dict[str, object], source_graph: str | None
) -> dict[str, list[str]]:
    services = services_from_context(context)
    store = services.sparql_store
    doc = sparql_select(
        store.endpoint,
        describing_works_query(source_graph),
        auth=resolve_sparql_auth(store.auth_env),
    )
    works: dict[str, set[str]] = {}
    for row in (doc.get("results") or {}).get("bindings") or []:
        repo = (row.get("repo") or {}).get("value")
        work = (row.get("work") or {}).get("value")
        if repo and work:
            works.setdefault(repo, set()).add(work)
    return {repo: sorted(ws) for repo, ws in sorted(works.items())}


# -- Writing the graph -------------------------------------------------------


def day_graph(graph_base: str, day: str) -> str:
    return _validate_graph_iri(f"{graph_base.rstrip('/')}/{day}", STEP_NAME)


def observation_iri(graph: str, repo: str) -> str:
    """``{graph}/github.com/owner/repo``: readable, and unique per repository."""
    path = repo.split("://", 1)[-1]
    return f"{graph}/{urllib.parse.quote(path, safe='/-._~')}"


def build_ntriples(graph: str, counts: list[RepoCount]) -> bytes:
    """The day's graph: one total and one per-year count per repository."""
    from rdflib import Graph, Literal, URIRef  # local import — keeps imports fast

    g = Graph()
    integer = URIRef(f"{XSD}integer")
    source = URIRef(OPENALEX_SOURCE_IRI)

    def observation(iri: str, count: RepoCount, value: int, year: int | None) -> None:
        node = URIRef(iri)
        g.add((node, URIRef(RDF_TYPE), URIRef(f"{PULSE}CitationCount")))
        g.add((node, URIRef(f"{PULSE}citationsOf"), URIRef(count.repo)))
        for work in count.counted:
            g.add((node, URIRef(f"{PULSE}countedWork"), URIRef(work)))
        g.add((node, URIRef(f"{PULSE}citationCount"), Literal(value, datatype=integer)))
        if year is not None:
            g.add(
                (node, URIRef(f"{PULSE}citationYear"), Literal(year, datatype=integer))
            )
        g.add(
            (
                node,
                URIRef(f"{PROV}generatedAtTime"),
                Literal(count.generated_at, datatype=URIRef(f"{XSD}dateTime")),
            )
        )
        g.add((node, URIRef(f"{DCT}source"), source))

    for count in counts:
        base = observation_iri(graph, count.repo)
        observation(base, count, count.total, None)
        for year, value in sorted(count.by_year.items()):
            observation(f"{base}/{year}", count, value, year)
        for work, title in sorted(count.titles.items()):
            g.add((URIRef(work), URIRef(f"{SCHEMA}name"), Literal(title)))
    return g.serialize(format="nt", encoding="utf-8")


# -- The step ------------------------------------------------------------------


def _previous_counts(
    artifact: Path, graph: str, source_graph: str | None
) -> dict[str, RepoCount]:
    """Counts an earlier attempt today already made, for a retry to keep."""
    try:
        raw = json.loads(artifact.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if raw.get("graph") != graph or raw.get("source_graph") != source_graph:
        return {}
    kept: dict[str, RepoCount] = {}
    for item in raw.get("counts") or []:
        try:
            count = RepoCount.from_json(item)
        except (KeyError, TypeError, ValueError):
            continue
        kept[count.repo] = count
    return kept


def _count(
    client: OpenAlexClient,
    repo: str,
    works: list[str],
    resolved: dict[str, Work],
    generated_at: str,
) -> RepoCount | None:
    """One repository's count, or ``None`` when OpenAlex knows none of its papers."""
    counted: list[str] = []
    ids: list[str] = []
    titles: dict[str, str] = {}
    for work in works:
        found = resolved.get(doi_of(work) or "")
        if found is None:
            continue
        counted.append(work)
        ids.append(found.id)
        if found.title:
            titles[work] = found.title
    if not ids:
        return None
    tally = client.count_citing(ids)
    return RepoCount(
        repo=repo,
        counted=counted,
        total=tally.total,
        by_year=dict(tally.by_year),
        titles=titles,
        generated_at=generated_at,
    )


def run_citation_counts(context: dict[str, object]) -> None:
    """Count the citations of every repository's describing papers."""
    step_cfg = context.get("step_config", {})
    if not isinstance(step_cfg, dict):
        raise RuntimeError("Pipeline context 'step_config' must be a dict.")
    services = services_from_context(context)

    source_graph = step_cfg.get("source_graph") or None
    now = _now()
    day = now.strftime("%Y-%m-%d")
    generated_at = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    graph = day_graph(str(step_cfg.get("graph_base") or ""), day)
    output_dir = Path(
        str(step_cfg.get("output_dir") or ".quest-artifacts/citation-counts")
    )
    artifact = output_dir / f"{day}.json"
    failures_path = failed_items_path(output_dir, STEP_NAME)
    max_failure_ratio = resolve_max_failure_ratio(step_cfg, STEP_NAME)

    works_by_repo = _describing_works(context, source_graph)
    if not works_by_repo:
        logger.warning(
            "citation_counts: no repository has pulse:describedBy in %s; nothing to count",
            f"<{source_graph}>" if source_graph else "the default graph",
        )
        return

    previous = (
        _previous_counts(artifact, graph, source_graph) if _is_retry(context) else {}
    )
    counts = {repo: c for repo, c in previous.items() if repo in works_by_repo}
    todo = [repo for repo in works_by_repo if repo not in counts]
    if counts:
        logger.info(
            "citation_counts: keeping %d counts made earlier today, counting %d",
            len(counts),
            len(todo),
        )

    unresolved: list[str] = []
    failures: list[dict[str, str]] = []
    unsupported = sorted(
        {w for r in todo for w in works_by_repo[r] if doi_of(w) is None}
    )
    with _make_client(services, step_cfg) as client:
        dois = {doi for r in todo for w in works_by_repo[r] if (doi := doi_of(w))}
        try:
            resolved = client.resolve_dois(dois)
        except OpenAlexError as exc:
            logger.warning(
                "citation_counts: resolving %d DOIs failed (%s)", len(dois), exc
            )
            resolved = None
            failures = [
                {"item": r, "stage": "resolve", "error": str(exc)} for r in todo
            ]
        if resolved is not None:
            for repo in todo:
                try:
                    count = _count(
                        client, repo, works_by_repo[repo], resolved, generated_at
                    )
                except OpenAlexError as exc:
                    logger.warning("citation_counts: %s failed (%s)", repo, exc)
                    failures.append({"item": repo, "stage": "count", "error": str(exc)})
                    continue
                if count is None:
                    unresolved.append(repo)
                else:
                    counts[repo] = count
        requests, cost = client.requests_made, client.cost_usd

    ordered = [counts[r] for r in sorted(counts)]
    atomic_write_json(
        artifact,
        {
            "date": day,
            "graph": graph,
            "source_graph": source_graph,
            "source": OPENALEX_SOURCE_IRI,
            "counts": [asdict(c) for c in ordered],
            "unresolved": sorted(unresolved),
            "unsupported_works": unsupported,
        },
    )
    write_failed_items(
        failures_path,
        STEP_NAME,
        total=len(works_by_repo),
        failed=failures,
        max_failure_ratio=max_failure_ratio,
        extra={"graph": graph, "source_graph": source_graph},
    )
    logger.info(
        "citation_counts: counted=%d unresolved=%d failed=%d repositories=%d "
        "requests=%d cost_usd=%.4f graph=<%s>",
        len(ordered),
        len(unresolved),
        len(failures),
        len(works_by_repo),
        requests,
        cost,
        graph,
    )
    if unsupported:
        logger.info(
            "citation_counts: %d describing works are neither a DOI nor an arXiv "
            "page and were not counted (first: %s)",
            len(unsupported),
            unsupported[0],
        )
    # Over the tolerance, stop before writing: the day's graph keeps what an
    # earlier complete run put there, and the retry re-counts only the
    # failures (the artifact above keeps the rest).
    enforce_failure_tolerance(
        STEP_NAME,
        failed=len(failures),
        total=len(works_by_repo),
        max_failure_ratio=max_failure_ratio,
        failed_items_path=failures_path,
        first_failure=failures[0]["item"] if failures else None,
    )
    if not ordered:
        logger.warning("citation_counts: no count to write; <%s> left as it was", graph)
        return
    triples = services.sparql_store.replace_graph(build_ntriples(graph, ordered), graph)
    logger.info("citation_counts: wrote %d triples to <%s>", triples, graph)
