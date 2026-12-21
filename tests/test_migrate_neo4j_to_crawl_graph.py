"""The one-off Neo4j → crawl graph migration (scripts/migrate_neo4j_to_crawl_graph.py).

Fed with records shaped like the Bolt results, so no Neo4j is needed.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
from pathlib import Path

import pytest
from rdflib import Graph, Literal, URIRef
from rdflib.namespace import RDF

from open_pulse.services import crawl_rdf

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "migrate_neo4j_to_crawl_graph.py"
_spec = importlib.util.spec_from_file_location("migrate_neo4j_to_crawl_graph", _SCRIPT)
assert _spec and _spec.loader
migrate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(migrate)

NOW = dt.datetime(2026, 12, 21, 12, 0, tzinfo=dt.timezone.utc)
GH = "https://github.com/"
CRAWL = crawl_rdf.CRAWL


class _Neo4jDateTime:
    """Stands in for ``neo4j.time.DateTime``, which ``record.data()`` keeps."""

    def iso_format(self) -> str:
        return "2026-12-01T10:00:00"


NODES = [
    {
        "labels": ["Repo"],
        "props": {
            "full_name": GH + "org1/r1",
            "name": "r1",
            "id": 7,
            "owner": "org1",
            "platform": "github",
            "subkind": "GitHubRepository",
            "is_explored": True,
            "exploration_timestamp": _Neo4jDateTime(),
        },
    },
    # Described, but a later crawl only mentioned it: Neo4j cleared the flag.
    {"labels": ["Repo"], "props": {"full_name": GH + "org1/r2", "name": "r2", "is_explored": False}},
    # The same login as a :User and an :Org node.
    {"labels": ["User"], "props": {"login": GH + "dual", "name": "As user", "is_explored": False}},
    {"labels": ["Org"], "props": {"login": GH + "dual", "name": "As org", "is_explored": True,
                                  "exploration_timestamp": "2026-11-30T09:00:00"}},
    # Edge-only: MERGE gave it a label and its key, nothing else.
    {"labels": ["User"], "props": {"login": GH + "dependabot[bot]"}},
    {"labels": ["Repo"], "props": {}},
]

EDGES = [
    {"rel": "OWNS", "a_labels": ["Org"], "a": GH + "dual", "b": GH + "org1/r1"},
    {"rel": "OWNS", "a_labels": ["User"], "a": GH + "solo", "b": GH + "solo/x"},
    {"rel": "CONTRIBUTES_TO", "a_labels": ["User"], "a": GH + "dependabot[bot]", "b": GH + "org1/r1"},
    {"rel": "FORK_OF", "a_labels": ["Repo"], "a": GH + "org1/r2", "b": GH + "up/r2"},
    {"rel": "LIKES", "a_labels": ["User"], "a": GH + "x", "b": GH + "org1/r1"},
    {"rel": "MEMBER_OF", "a_labels": ["User"], "a": None, "b": GH + "dual"},
]


def _graph() -> tuple[Graph, object]:
    triples, skipped = migrate.build_from_records(NODES, EDGES, now=NOW)
    g = Graph()
    g.parse(data=triples.ntriples().decode(), format="nt")
    return g, (triples, skipped)


def test_described_nodes_keep_their_values_and_explored_time() -> None:
    g, _ = _graph()
    r1 = URIRef(GH + "org1/r1")
    assert g.value(r1, URIRef(crawl_rdf.NAME)) == Literal("r1")
    assert g.value(r1, URIRef(crawl_rdf.OWNER_HANDLE)) == Literal("org1")
    assert str(g.value(r1, URIRef(crawl_rdf.EXPLORED_AT))) == "2026-12-01T10:00:00"
    assert (r1, URIRef(crawl_rdf.PLATFORM), URIRef(crawl_rdf.PULSE + "GitHub")) in g
    r2 = URIRef(GH + "org1/r2")
    assert g.value(r2, URIRef(crawl_rdf.NAME)) == Literal("r2")
    assert g.value(r2, URIRef(crawl_rdf.EXPLORED_AT)) is None


def test_a_dual_login_keeps_the_organisation_values_and_both_types() -> None:
    g, (_, skipped) = _graph()
    dual = URIRef(GH + "dual")
    assert set(g.objects(dual, URIRef(crawl_rdf.NAME))) == {Literal("As org")}
    assert {URIRef(crawl_rdf.ORG_ACCOUNT), URIRef(crawl_rdf.USER_ACCOUNT)} <= set(
        g.objects(dual, RDF.type)
    )
    assert any("second description" in reason for reason in skipped)


def test_edge_only_nodes_get_a_type_and_nothing_else() -> None:
    g, _ = _graph()
    bot = URIRef(GH + "dependabot%5Bbot%5D")
    assert set(g.predicate_objects(bot)) == {
        (RDF.type, URIRef(crawl_rdf.USER_ACCOUNT)),
        (URIRef(CRAWL + "contributesTo"), URIRef(GH + "org1/r1")),
    }


def test_relations_map_to_crawl_properties_and_unknown_ones_are_skipped() -> None:
    g, (triples, skipped) = _graph()
    assert (URIRef(GH + "dual"), URIRef(CRAWL + "owns"), URIRef(GH + "org1/r1")) in g
    assert (URIRef(GH + "solo"), RDF.type, URIRef(crawl_rdf.USER_ACCOUNT)) in g
    assert (URIRef(GH + "org1/r2"), URIRef(CRAWL + "forkOf"), URIRef(GH + "up/r2")) in g
    assert (URIRef(GH + "up/r2"), RDF.type, URIRef(crawl_rdf.RESOURCE)) in g
    assert skipped["relation LIKES"] == 1
    assert skipped["relation with an unnamed end"] == 1
    assert skipped["node without login or full_name"] == 1
    assert triples.counts["repos"] == 2 and triples.counts["orgs"] == 1
    assert triples.counts["users"] == 0


def test_only_described_nodes_have_their_values_reset() -> None:
    _, (triples, _) = _graph()
    assert set(triples.described) == {GH + "org1/r1", GH + "org1/r2", GH + "dual"}
    assert set(triples.explored) == {GH + "org1/r1", GH + "dual"}


def test_dry_run_writes_the_triples_and_never_touches_the_store(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(migrate, "read_neo4j", lambda url, env: (NODES, EDGES))

    def _no_store(*args: object, **kwargs: object) -> None:
        raise AssertionError("dry run reached the store")

    monkeypatch.setattr(migrate, "graph_has_triples", _no_store)
    monkeypatch.setattr(migrate.crawl_rdf, "load_triples", _no_store)
    out = tmp_path / "crawl.nt"
    assert migrate.main(["--dry-run", "--out", str(out)]) == 0
    assert b"contributesTo" in out.read_bytes()


def test_a_non_empty_graph_is_refused_without_force(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(migrate, "read_neo4j", lambda url, env: (NODES, EDGES))
    monkeypatch.setattr(migrate, "graph_has_triples", lambda *a: True)

    def _no_load(*args: object, **kwargs: object) -> None:
        raise AssertionError("loaded into a non-empty graph")

    monkeypatch.setattr(migrate.crawl_rdf, "load_triples", _no_load)
    assert migrate.main(["--sparql", "http://store.invalid"]) == 2


def test_the_run_record_names_neo4j_without_credentials() -> None:
    assert (
        migrate._without_credentials("bolt://neo4j:secret@db.example:7687")
        == "bolt://db.example:7687"
    )
