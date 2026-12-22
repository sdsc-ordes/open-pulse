"""The crawl graph: crawler JSON → crawl-vocabulary triples → the store.

Covers the converter (identifiers, node values, every edge type, typing of
edge-only nodes), the values an upload replaces, the upload sequence against
a recording store, and the ``crawl_graph_upload`` pipeline step.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest
from rdflib import Graph, Literal, URIRef
from rdflib.namespace import RDF, XSD

from open_pulse.pipeline.config import QuestFileConfig, StepsConfig
from open_pulse.pipeline.crawl_graph_upload import run_crawl_graph_upload
from open_pulse.pipeline.runner import STEP_NAMES
from open_pulse.services import crawl_rdf
from open_pulse.services.config import ServicesConfig
from open_pulse.services.container import ServiceContainer

CRAWL = crawl_rdf.CRAWL
GH = "https://github.com/"
NOW = dt.datetime(2026, 12, 21, 12, 0, tzinfo=dt.timezone.utc)


def _graph() -> dict[str, Any]:
    return {
        "schema_version": "3",
        "users": {
            GH + "alice": {
                "url": GH + "alice",
                "name": "Alice",
                "id": 11,
                "platform": "github",
                "subkind": "GitHubUser",
                "is_explored": True,
                "exploration_timestamp": "2026-12-15T13:27:08.124648",
                "following": ["bob", "alice"],
                "starred_repositories": ["org1/r2"],
                "watched_repositories": ["org1/r1"],
                "authored_repositories": ["alice/solo"],
                "forked_repositories": ["alice/fork"],
            }
        },
        "orgs": {
            GH + "org1": {
                "url": GH + "org1",
                "name": "Org One",
                "is_explored": True,
                "members": ["alice", "bob"],
                "authored_repositories": ["org1/r1", "org1/r2"],
            }
        },
        "repos": {
            GH + "org1/r1": {
                "url": GH + "org1/r1",
                "name": "r1",
                "owner": "org1",
                "is_explored": True,
                "contributors": ["alice", "bob"],
                "dependencies": ["lib/core"],
                "dependents": ["user/app"],
                "issue_authors": ["carol"],
                "pr_authors": ["dave"],
                "commenters": ["erin"],
                "pr_reviewers": ["frank"],
                "contributor_count": 2,
            },
            GH + "org1/r2": {
                "url": GH + "org1/r2",
                "name": "r2",
                "is_explored": False,
                "forked_from": "up/r2",
            },
            "https://zenodo.org/records/42": {
                "url": "https://zenodo.org/records/42",
                "name": 'A "quoted"\nrecord',
                "platform": "zenodo",
                "subkind": "ZenodoRecord",
                "is_explored": True,
                "exploration_timestamp": "2026-12-01T00:00:00",
            },
            "https://gitlab.epfl.ch/lab/tool": {
                "url": "https://gitlab.epfl.ch/lab/tool",
                "name": "tool",
                "owner": "lab",
            },
        },
    }


def _parsed(triples: crawl_rdf.CrawlTriples) -> Graph:
    g = Graph()
    g.parse(data=triples.ntriples().decode("utf-8"), format="nt")
    return g


def _edge(rel: str) -> URIRef:
    return URIRef(crawl_rdf.EDGE_PROPERTY[rel])


def _u(path: str) -> URIRef:
    return URIRef(GH + path)


# -- converter ----------------------------------------------------------------


def test_triples_parse_as_ntriples_and_count_each_kind() -> None:
    triples = crawl_rdf.build_triples(_graph(), now=NOW)
    g = _parsed(triples)
    assert len(g) == len(set(triples.lines))
    assert triples.counts["users"] == 1
    assert triples.counts["orgs"] == 1
    assert triples.counts["repos"] == 4


def test_every_relation_becomes_its_crawl_property() -> None:
    g = _parsed(crawl_rdf.build_triples(_graph(), now=NOW))
    expected = {
        ("OWNS", _u("org1"), _u("org1/r1")),
        ("OWNS", _u("alice"), _u("alice/solo")),
        ("OWNS", _u("alice"), _u("alice/fork")),
        ("MEMBER_OF", _u("bob"), _u("org1")),
        ("CONTRIBUTES_TO", _u("alice"), _u("org1/r1")),
        ("FORK_OF", _u("org1/r2"), _u("up/r2")),
        ("DEPENDS_ON", _u("org1/r1"), _u("lib/core")),
        ("DEPENDS_ON", _u("user/app"), _u("org1/r1")),
        ("FOLLOWS", _u("alice"), _u("bob")),
        ("STARRED", _u("alice"), _u("org1/r2")),
        ("WATCHES", _u("alice"), _u("org1/r1")),
        ("OPENED_ISSUE", _u("carol"), _u("org1/r1")),
        ("OPENED_PR", _u("dave"), _u("org1/r1")),
        ("COMMENTED_ON", _u("erin"), _u("org1/r1")),
        ("REVIEWED_PR", _u("frank"), _u("org1/r1")),
    }
    for rel, s, o in expected:
        assert (s, _edge(rel), o) in g, rel
    # Following yourself is dropped, as the Neo4j loader did.
    assert (_u("alice"), _edge("FOLLOWS"), _u("alice")) not in g


def test_edge_only_nodes_are_typed_by_their_end_of_the_edge() -> None:
    g = _parsed(crawl_rdf.build_triples(_graph(), now=NOW))
    user = URIRef(crawl_rdf.USER_ACCOUNT)
    org = URIRef(crawl_rdf.ORG_ACCOUNT)
    resource = URIRef(crawl_rdf.RESOURCE)
    assert (_u("carol"), RDF.type, user) in g
    assert (_u("lib/core"), RDF.type, resource) in g
    assert (_u("up/r2"), RDF.type, resource) in g
    assert (_u("org1"), RDF.type, org) in g
    assert (_u("org1"), RDF.type, user) not in g
    # An edge-only node gets a type and nothing else.
    assert set(g.predicates(_u("carol"))) <= {
        RDF.type,
        *map(_edge, crawl_rdf.EDGE_PROPERTY),
    }


def test_node_values_and_platforms() -> None:
    g = _parsed(crawl_rdf.build_triples(_graph(), now=NOW))
    alice = _u("alice")
    assert g.value(alice, URIRef(crawl_rdf.NAME)) == Literal("Alice")
    assert g.value(alice, URIRef(crawl_rdf.PLATFORM_ID)) == Literal("11")
    assert g.value(alice, URIRef(crawl_rdf.SUBKIND)) == Literal("GitHubUser")
    assert g.value(alice, URIRef(crawl_rdf.PLATFORM)) == URIRef(
        crawl_rdf.PULSE + "GitHub"
    )
    zenodo = URIRef("https://zenodo.org/records/42")
    assert g.value(zenodo, URIRef(crawl_rdf.NAME)) == Literal('A "quoted"\nrecord')
    assert g.value(zenodo, URIRef(crawl_rdf.PLATFORM)) == URIRef(
        crawl_rdf.PULSE + "Zenodo"
    )
    # No owner handle is made up for a non-GitHub URL without one.
    assert g.value(zenodo, URIRef(crawl_rdf.OWNER_HANDLE)) is None
    # A platform the enumeration does not know stays a literal.
    tool = URIRef("https://gitlab.epfl.ch/lab/tool")
    assert g.value(tool, URIRef(crawl_rdf.PLATFORM)) is None
    assert g.value(tool, URIRef(crawl_rdf.PLATFORM_NAME)) == Literal("gitlab.epfl.ch")
    assert g.value(tool, URIRef(crawl_rdf.OWNER_HANDLE)) == Literal("lab")
    # The owner handle falls back to the owner segment of a GitHub key.
    r2 = _u("org1/r2")
    assert g.value(r2, URIRef(crawl_rdf.OWNER_HANDLE)) == Literal("org1")
    r1 = _u("org1/r1")
    assert g.value(r1, URIRef(crawl_rdf.CONTRIBUTOR_COUNT)) == Literal(
        2, datatype=XSD.integer
    )


def test_explored_time_only_for_explored_nodes() -> None:
    triples = crawl_rdf.build_triples(_graph(), now=NOW)
    g = _parsed(triples)
    explored = URIRef(crawl_rdf.EXPLORED_AT)
    assert g.value(_u("alice"), explored) == Literal(
        "2026-12-15T13:27:08.124648", datatype=XSD.dateTime
    )
    # Explored without a timestamp: the upload time stands in.
    assert g.value(_u("org1/r1"), explored) == Literal(
        "2026-12-21T12:00:00+00:00", datatype=XSD.dateTime
    )
    assert g.value(_u("org1/r2"), explored) is None
    assert GH + "org1/r2" not in triples.explored
    assert GH + "org1/r2" in triples.described


def test_bare_shorthand_keys_from_older_crawler_output() -> None:
    triples = crawl_rdf.build_triples(
        {"repos": {"a/b": {"name": "b", "contributors": ["x"]}}}, now=NOW
    )
    g = _parsed(triples)
    assert (_u("x"), _edge("CONTRIBUTES_TO"), _u("a/b")) in g
    assert g.value(_u("a/b"), URIRef(crawl_rdf.OWNER_HANDLE)) == Literal("a")


def test_unsafe_characters_cannot_break_out_of_an_iri() -> None:
    triples = crawl_rdf.build_triples(
        {"repos": {"a/b> <x": {"contributors": ['evil" .\n<s> <p> <o']}}}, now=NOW
    )
    g = _parsed(triples)  # parses: nothing escaped the IRI
    assert all(isinstance(s, URIRef) for s in g.subjects())
    for update in crawl_rdf.reset_updates(triples):
        assert "> <x" not in update


def test_bot_logins_become_valid_iris() -> None:
    # Oxigraph rejects ``[`` / ``]`` outside an IPv6 host ("Invalid IRI code
    # point"), and real crawls carry ``dependabot[bot]`` as a contributor.
    triples = crawl_rdf.build_triples(
        {"repos": {"a/b": {"contributors": ["dependabot[bot]"]}}}, now=NOW
    )
    nt = triples.ntriples().decode()
    assert "<https://github.com/dependabot%5Bbot%5D>" in nt
    assert "[" not in nt.replace('"dependabot[bot]"', "")
    assert crawl_rdf.from_gh_url("https://github.com/dependabot%5Bbot%5D") == (
        "dependabot[bot]"
    )


def test_iri_text_keeps_hosts_and_valid_escapes() -> None:
    assert crawl_rdf.iri_text("http://[::1]/x[1]") == "http://[::1]/x%5B1%5D"
    assert crawl_rdf.iri_text("https://example.org/a%20b") == "https://example.org/a%20b"
    assert crawl_rdf.iri_text("https://example.org/100%") == "https://example.org/100%25"
    assert crawl_rdf.iri("https://github.com/x") == "<https://github.com/x>"


def test_empty_graph_has_no_triples() -> None:
    triples = crawl_rdf.build_triples({}, now=NOW)
    assert triples.ntriples() == b""
    assert list(crawl_rdf.reset_updates(triples)) == []


def test_cypher_names_round_trip() -> None:
    for rel, prop in crawl_rdf.EDGE_PROPERTY.items():
        assert crawl_rdf.CYPHER_REL_FOR[prop] == rel
    assert len(crawl_rdf.EDGE_PROPERTY) == 12


# -- what an upload replaces -------------------------------------------------


def test_reset_updates_replace_single_values_and_explored_time_only() -> None:
    triples = crawl_rdf.build_triples(_graph(), now=NOW)
    (update,) = list(crawl_rdf.reset_updates(triples))
    described, explored = update.split(" ;\n")
    assert f"<{GH}org1/r2>" in described
    for prop in crawl_rdf.SINGLE_VALUED:
        assert f"<{prop}>" in described
    assert f"<{crawl_rdf.EXPLORED_AT}>" not in described
    assert f"<{GH}org1/r2>" not in explored
    assert f"<{GH}org1/r1>" in explored
    # Edges are never deleted.
    for prop in crawl_rdf.EDGE_PROPERTY.values():
        assert prop not in update


def test_reset_updates_are_batched(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(crawl_rdf, "_RESET_BATCH", 2)
    triples = crawl_rdf.build_triples(_graph(), now=NOW)
    updates = list(crawl_rdf.reset_updates(triples))
    assert len(updates) == 3  # six described nodes, two per update


class _RecordingStore:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []

    def update(self, text: str) -> None:
        self.calls.append(("update", text))

    def post_ntriples(self, nt: bytes, *, named_graph: str | None = None) -> int:
        self.calls.append(("post", (named_graph, nt)))
        return nt.count(b"\n")


def test_upload_resets_then_posts_triples_and_the_run_record() -> None:
    store = _RecordingStore()
    counts = crawl_rdf.upload(
        store, _graph(), quest="q", seeds=["org1"], source="f.json"
    )
    kinds = [kind for kind, _ in store.calls]
    assert kinds == ["update", "post", "post"]
    graphs = {payload[0] for kind, payload in store.calls if kind == "post"}
    assert graphs == {crawl_rdf.CRAWL_GRAPH}
    record = store.calls[2][1][1].decode()
    assert f"<{CRAWL}CrawlRun>" in record
    assert '"org1"' in record and '"q"' in record and '"f.json"' in record
    assert counts["repos"] == 4
    assert counts["triples"] == store.calls[1][1][1].count(b"\n")


# -- the pipeline step -------------------------------------------------------


def _context(tmp_path: Path, store: _RecordingStore, **step: Any) -> dict[str, object]:
    services = ServiceContainer.from_services_config(ServicesConfig())
    services.sparql_store = store  # type: ignore[assignment]
    return {
        "services": services,
        "quest_name": "unit",
        "crawl_seeds": ["org1"],
        "step_config": {"input_dir": str(tmp_path), **step},
    }


def test_step_reads_the_crawler_graph_and_uploads_it(tmp_path: Path) -> None:
    (tmp_path / "crawler-graph.json").write_text(json.dumps(_graph()))
    store = _RecordingStore()
    run_crawl_graph_upload(_context(tmp_path, store))
    assert [kind for kind, _ in store.calls] == ["update", "post", "post"]
    assert b'"unit"' in store.calls[2][1][1]


def test_step_honours_a_custom_graph(tmp_path: Path) -> None:
    (tmp_path / "crawler-graph.json").write_text(json.dumps(_graph()))
    store = _RecordingStore()
    run_crawl_graph_upload(_context(tmp_path, store, graph="urn:test:crawl"))
    assert {p[0] for k, p in store.calls if k == "post"} == {"urn:test:crawl"}
    assert "<urn:test:crawl>" in store.calls[0][1]


def test_step_fails_without_the_crawler_graph(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="crawl_graph_upload"):
        run_crawl_graph_upload(_context(tmp_path, _RecordingStore()))


def test_step_rejects_a_non_object(tmp_path: Path) -> None:
    (tmp_path / "crawler-graph.json").write_text("[]")
    with pytest.raises(RuntimeError, match="JSON object"):
        run_crawl_graph_upload(_context(tmp_path, _RecordingStore()))


def test_step_requires_the_services_context(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="ServiceContainer"):
        run_crawl_graph_upload({"step_config": {"input_dir": str(tmp_path)}})


# -- config: the old step name -----------------------------------------------


def test_neo4j_upload_block_is_read_as_crawl_graph_upload() -> None:
    with pytest.warns(DeprecationWarning, match="neo4j_upload"):
        steps = StepsConfig.model_validate(
            {"neo4j_upload": {"enabled": False, "input_filename": "g.json"}}
        )
    assert steps.crawl_graph_upload.enabled is False
    assert steps.crawl_graph_upload.input_filename == "g.json"


def test_setting_both_step_names_is_an_error() -> None:
    with pytest.raises(ValueError, match="renamed"):
        StepsConfig.model_validate({"neo4j_upload": {}, "crawl_graph_upload": {}})


def test_old_services_neo4j_block_is_ignored() -> None:
    cfg = QuestFileConfig.model_validate(
        {"quest": {"services": {"neo4j": {"endpoint": "bolt://x:7687"}}}}
    )
    assert not hasattr(cfg.quest.services, "neo4j")


def test_step_order_puts_the_crawl_graph_after_the_crawl() -> None:
    assert (
        STEP_NAMES.index("crawl_graph_upload")
        == STEP_NAMES.index("frontier_extend") + 1
    )
    assert "neo4j_upload" not in STEP_NAMES
