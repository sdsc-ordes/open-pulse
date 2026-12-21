"""The ``citation_counts`` step and its OpenAlex client, against fakes.

OpenAlex is an ``httpx.MockTransport`` that knows a few works and who cites
them; the SPARQL store is a mock transport for the write and a stubbed
``sparql_select`` for the read. Nothing leaves the process.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from rdflib import Graph, URIRef

from open_pulse.pipeline import citation_counts as step
from open_pulse.pipeline._common import StepFailedError
from open_pulse.pipeline.config import CitationCountsStepConfig
from open_pulse.services.config import ServicesConfig
from open_pulse.services.container import ServiceContainer
from open_pulse.services.crawler import CrawlerService
from open_pulse.services.metadata_extractor import MetadataExtractorService
from open_pulse.services.openalex import OpenAlexClient, OpenAlexError, doi_of
from open_pulse.services.sparql_store import SparqlStoreService

PULSE = "https://open-pulse.epfl.ch/ontology#"
NOW = datetime(2026, 12, 21, 3, 0, 0, tzinfo=timezone.utc)
GRAPH = "https://open-pulse.epfl.ch/graph/citations/2026-12-21"

TOOL = "https://github.com/example/tool"
OTHER = "https://github.com/example/other"
UNKNOWN = "https://github.com/example/unknown"

JOURNAL = "https://doi.org/10.1000/Tool-Paper"
PREPRINT = "https://arxiv.org/abs/2401.01234v2"
OTHER_PAPER = "https://doi.org/10.1000/other"
UNKNOWN_PAPER = "https://doi.org/10.1000/not-in-openalex"

# DOI (lower case) → OpenAlex work.
WORKS = {
    "10.1000/tool-paper": ("W1", "Tool: a paper"),
    "10.48550/arxiv.2401.01234": ("W2", "Tool (preprint)"),
    "10.1000/other": ("W3", "Other tool"),
}
# Citing work → (publication year, works it cites).
CITING = {
    "C1": (2024, {"W1", "W2"}),  # cites both versions: counted once
    "C2": (2024, {"W1"}),
    "C3": (2025, {"W2"}),
    "C4": (2025, {"W3"}),
}


class FakeOpenAlex:
    """Answers the two queries the client makes; records every request."""

    def __init__(self) -> None:
        self.requests: list[dict[str, str]] = []
        self.fail_cites: set[str] = set()
        self.statuses: list[int] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        params = {k: v[0] for k, v in parse_qs(urlparse(str(request.url)).query).items()}
        self.requests.append(params)
        if self.statuses:
            return httpx.Response(self.statuses.pop(0), headers={"Retry-After": "0"})
        flt = params.get("filter", "")
        meta = {"cost_usd": 0.0001}
        if flt.startswith("doi:"):
            results = [
                {"id": f"https://openalex.org/{WORKS[d][0]}", "doi": f"https://doi.org/{d}", "display_name": WORKS[d][1]}
                for d in flt[4:].split("|")
                if d in WORKS
            ]
            return httpx.Response(200, json={"meta": {**meta, "count": len(results)}, "results": results})
        if flt.startswith("cites:"):
            cited = set(flt[6:].split("|"))
            if cited & self.fail_cites:
                return httpx.Response(503, text="busy", headers={"Retry-After": "0"})
            citing = {c: year for c, (year, refs) in CITING.items() if refs & cited}
            years: dict[int, int] = {}
            for year in citing.values():
                years[year] = years.get(year, 0) + 1
            groups = [{"key": str(y), "count": n} for y, n in sorted(years.items())]
            return httpx.Response(200, json={"meta": {**meta, "count": len(citing)}, "group_by": groups})
        return httpx.Response(400, text=f"unexpected filter {flt!r}")


class FakeStore:
    def __init__(self) -> None:
        self.puts: list[tuple[str, bytes]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.method == "PUT", request.method
        graph = parse_qs(urlparse(str(request.url)).query)["graph"][0]
        self.puts.append((graph, request.content))
        return httpx.Response(204)


@pytest.fixture
def fakes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    openalex = FakeOpenAlex()
    store = FakeStore()
    pairs = {TOOL: [JOURNAL, PREPRINT], OTHER: [OTHER_PAPER], UNKNOWN: [UNKNOWN_PAPER]}
    queries: list[str] = []

    def fake_select(endpoint: str, query: str, **_: Any) -> dict[str, Any]:
        queries.append(query)
        rows = [
            {"repo": {"type": "uri", "value": r}, "work": {"type": "uri", "value": w}}
            for r, ws in pairs.items()
            for w in ws
        ]
        return {"results": {"bindings": rows}}

    monkeypatch.setattr(step, "sparql_select", fake_select)
    monkeypatch.setattr(step, "_now", lambda: NOW)
    monkeypatch.setattr(
        step,
        "_make_client",
        lambda services, cfg: OpenAlexClient(
            transport=httpx.MockTransport(openalex), max_attempts=2, sleep=lambda _s: None
        ),
    )
    monkeypatch.setenv("TEST_SPARQL_AUTH", "admin/secret")
    sparql = SparqlStoreService(endpoint="http://sparql:7878", auth_env="TEST_SPARQL_AUTH")
    sparql._client = httpx.Client(transport=httpx.MockTransport(store), timeout=5.0)
    services = ServiceContainer(
        sparql_store=sparql,
        crawler=CrawlerService(endpoint="http://localhost:8000", api_token_env="CRAWLER_API_TOKEN"),
        metadata_extractor=MetadataExtractorService(endpoint="http://localhost:1234"),
    )
    cfg = CitationCountsStepConfig(output_dir=str(tmp_path / "citation-counts")).model_dump()
    return {
        "openalex": openalex,
        "store": store,
        "pairs": pairs,
        "queries": queries,
        "context": {"services": services, "step_config": cfg},
        "out": tmp_path / "citation-counts",
    }


def _written(fakes: dict[str, Any]) -> Graph:
    [(graph, body)] = fakes["store"].puts
    assert graph == GRAPH
    g = Graph()
    g.parse(data=body.decode("utf-8"), format="nt")
    return g


def _count(g: Graph, obs: str) -> int:
    return int(g.value(URIRef(obs), URIRef(f"{PULSE}citationCount")))


# -- the client ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("iri", "doi"),
    [
        ("https://doi.org/10.1000/Tool-Paper", "10.1000/tool-paper"),
        ("https://doi.org/10.1234/example%282020%29", "10.1234/example(2020)"),
        ("https://arxiv.org/abs/2401.01234v2", "10.48550/arxiv.2401.01234"),
        ("https://arxiv.org/abs/2401.01234", "10.48550/arxiv.2401.01234"),
        ("https://arxiv.org/abs/hep-th/9901001v1", "10.48550/arxiv.hep-th/9901001"),
        ("https://example.org/paper", None),
        ("https://doi.org/not-a-doi", None),
    ],
)
def test_a_describing_work_maps_to_the_doi_openalex_indexes(iri: str, doi: str | None) -> None:
    assert doi_of(iri) == doi


def test_the_client_waits_out_a_rate_limit_and_gives_up_after_its_attempts() -> None:
    fake = FakeOpenAlex()
    waits: list[float] = []
    client = OpenAlexClient(transport=httpx.MockTransport(fake), max_attempts=3, sleep=waits.append)

    fake.statuses = [429, 503]
    assert client.count_citing(["W1"]).total == 2
    assert waits == [0.0, 0.0]  # Retry-After: 0

    fake.statuses = [429, 429, 429]
    with pytest.raises(OpenAlexError, match="HTTP 429"):
        client.count_citing(["W1"])


def test_a_doi_holding_a_filter_separator_is_looked_up_on_its_own() -> None:
    seen: list[httpx.URL] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url)
        return httpx.Response(404)

    client = OpenAlexClient(transport=httpx.MockTransport(handler), sleep=lambda _s: None)
    assert client.resolve_dois(["10.1000/a,b"]) == {}  # unknown, not an error
    [url] = seen
    assert url.path == "/works/doi:10.1000/a,b"
    assert "filter" not in url.params


def test_the_openalex_settings_come_from_the_services_block(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    services = ServicesConfig.model_validate(
        {
            "openalex": {
                "endpoint": "http://openalex.test/",
                "api_key_env": "TEST_OA_KEY",
                "mailto_env": "TEST_OA_MAILTO",
            }
        }
    )
    container = ServiceContainer.from_services_config(services)
    monkeypatch.delenv("TEST_OA_MAILTO", raising=False)
    monkeypatch.setenv("TEST_OA_KEY", "k-123")  # read when the client is made
    with container.openalex.client(timeout=5) as client:
        assert client.endpoint == "http://openalex.test"
        assert client._auth_params == {"api_key": "k-123"}
    container.close_all()


# -- the step -------------------------------------------------------------------


def test_a_work_citing_both_versions_of_the_paper_counts_once(fakes: dict[str, Any]) -> None:
    step.run_citation_counts(fakes["context"])

    g = _written(fakes)
    tool = step.observation_iri(GRAPH, TOOL)
    # C1 cites journal and preprint, C2 the journal, C3 the preprint: 3, not 4.
    assert _count(g, tool) == 3
    assert _count(g, f"{tool}/2024") == 2
    assert _count(g, f"{tool}/2025") == 1
    assert set(g.objects(URIRef(tool), URIRef(f"{PULSE}countedWork"))) == {
        URIRef(JOURNAL),
        URIRef(PREPRINT),
    }
    assert str(g.value(URIRef(JOURNAL), URIRef("http://schema.org/name"))) == "Tool: a paper"
    assert _count(g, step.observation_iri(GRAPH, OTHER)) == 1
    # The software's papers are counted in one query, which deduplicates.
    cites = [r["filter"] for r in fakes["openalex"].requests if r["filter"].startswith("cites:")]
    assert sorted(cites) == ["cites:W1|W2", "cites:W3"]


def test_the_counts_carry_their_date_and_source(fakes: dict[str, Any]) -> None:
    step.run_citation_counts(fakes["context"])

    g = _written(fakes)
    obs = URIRef(step.observation_iri(GRAPH, TOOL))
    assert g.value(obs, URIRef("http://www.w3.org/ns/prov#generatedAtTime")).toPython() == NOW
    assert g.value(obs, URIRef("http://purl.org/dc/terms/source")) == URIRef("https://openalex.org/")
    assert g.value(obs, URIRef(f"{PULSE}citationsOf")) == URIRef(TOOL)
    assert g.value(obs, URIRef(f"{PULSE}citationYear")) is None


def test_a_paper_openalex_does_not_know_is_no_count_and_no_failure(fakes: dict[str, Any]) -> None:
    step.run_citation_counts(fakes["context"])

    g = _written(fakes)
    assert g.value(URIRef(step.observation_iri(GRAPH, UNKNOWN)), URIRef(f"{PULSE}citationCount")) is None
    artifact = json.loads((fakes["out"] / "2026-12-21.json").read_text())
    assert artifact["unresolved"] == [UNKNOWN]
    failed = json.loads((fakes["out"].parent / "citation-counts.citation_counts.failed.json").read_text())
    assert failed["failed"] == []


def test_the_links_are_read_from_the_configured_graph(fakes: dict[str, Any]) -> None:
    step.run_citation_counts(fakes["context"])
    assert "GRAPH <urn:pulse:graph:canonical>" in fakes["queries"][0]
    assert "GRAPH" not in step.describing_works_query(None)
    with pytest.raises(ValueError):
        step.describing_works_query("urn:x> } DROP ALL ; {")


def test_too_many_failures_write_nothing_and_the_retry_counts_only_those(
    fakes: dict[str, Any],
) -> None:
    fakes["openalex"].fail_cites = {"W3"}
    context = {**fakes["context"], "step_config": {**fakes["context"]["step_config"], "max_failure_ratio": 0}}

    with pytest.raises(StepFailedError):
        step.run_citation_counts(context)
    assert fakes["store"].puts == []  # the day's graph keeps what it had

    fakes["openalex"].fail_cites = set()
    fakes["openalex"].requests.clear()
    step.run_citation_counts({**context, "retry_attempt": 2})

    cites = [r["filter"] for r in fakes["openalex"].requests if r["filter"].startswith("cites:")]
    assert cites == ["cites:W3"]  # the tool's count was kept from the first attempt
    g = _written(fakes)
    assert _count(g, step.observation_iri(GRAPH, TOOL)) == 3
    assert _count(g, step.observation_iri(GRAPH, OTHER)) == 1


def test_a_first_attempt_today_counts_everything_again(fakes: dict[str, Any]) -> None:
    step.run_citation_counts(fakes["context"])
    fakes["openalex"].requests.clear()
    fakes["store"].puts.clear()

    step.run_citation_counts(fakes["context"])  # a new run, not a retry

    cites = [r["filter"] for r in fakes["openalex"].requests if r["filter"].startswith("cites:")]
    assert sorted(cites) == ["cites:W1|W2", "cites:W3"]
    assert len(fakes["store"].puts) == 1  # PUT: replaces the day's graph


def test_nothing_to_count_writes_nothing(fakes: dict[str, Any]) -> None:
    fakes["pairs"].clear()
    step.run_citation_counts(fakes["context"])
    assert fakes["store"].puts == []
    assert fakes["openalex"].requests == []
