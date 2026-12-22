"""Hub reads of the crawl graph, run for real against an in-memory dataset.

The converter's triples go into an rdflib dataset under the crawl graph IRI
and ``stores.sparql_select`` is pointed at it, so every query in
``knowledge.crawl_graph`` (and the readers built on it) executes as SPARQL
and returns the row shapes its callers expect.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import pytest
from rdflib import Dataset, URIRef
from rdflib.term import BNode, Literal

from open_pulse.services import crawl_rdf

GH = "https://github.com/"


def _crawl() -> dict[str, Any]:
    return {
        "users": {
            GH + "alice": {"url": GH + "alice", "name": "Alice", "is_explored": True},
            # ``bob`` also appears as an organisation below.
            GH + "bob": {"url": GH + "bob", "name": "Bob the user"},
        },
        "orgs": {
            GH + "org1": {
                "url": GH + "org1",
                "name": "Org One",
                "members": ["alice", "bob"],
                "authored_repositories": ["org1/r1", "org1/r2"],
            },
            GH + "bob": {"url": GH + "bob", "authored_repositories": ["bob/tool"]},
        },
        "repos": {
            GH + "org1/r1": {
                "url": GH + "org1/r1",
                "name": "r1",
                "owner": "org1",
                "is_explored": True,
                "contributors": ["alice", "bob", "carol"],
                "dependents": ["x/app"],
            },
            GH + "org1/r2": {
                "url": GH + "org1/r2",
                "name": "r2",
                "owner": "org1",
                "contributors": ["alice"],
                "forked_from": "up/r2",
            },
            GH + "bob/tool": {
                "url": GH + "bob/tool",
                "owner": "bob",
                "contributors": ["bob"],
            },
        },
    }


def _cell(term: Any) -> dict[str, str]:
    if isinstance(term, URIRef):
        return {"type": "uri", "value": str(term)}
    if isinstance(term, BNode):
        return {"type": "bnode", "value": str(term)}
    cell = {"type": "literal", "value": str(term)}
    if isinstance(term, Literal) and term.datatype:
        cell["datatype"] = str(term.datatype)
    return cell


@pytest.fixture
def crawl_store(monkeypatch: pytest.MonkeyPatch, hub_settings: Any) -> Dataset:
    from open_pulse.gui.hub.knowledge import stores

    ds = Dataset()
    graph = ds.graph(URIRef(crawl_rdf.CRAWL_GRAPH))
    triples = crawl_rdf.build_triples(
        _crawl(), now=dt.datetime(2026, 12, 21, tzinfo=dt.timezone.utc)
    )
    graph.parse(data=triples.ntriples().decode(), format="nt")
    # Something outside the crawl graph that must not leak into its reads.
    ds.graph(URIRef("urn:other")).add(
        (
            URIRef(GH + "org1/r1"),
            URIRef(crawl_rdf.EDGE_PROPERTY["OWNS"]),
            URIRef(GH + "z"),
        )
    )

    def select(query: str) -> list[dict[str, Any]]:
        result = ds.query(query)
        return [
            {str(var): _cell(row[var]) for var in result.vars if row[var] is not None}
            for row in result
        ]

    monkeypatch.setattr(stores, "sparql_select", select)
    return ds


@pytest.fixture
def hub_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HUB_AUTH", "admin:secret")


def test_repo_neighbours_rows(crawl_store: Dataset) -> None:
    from open_pulse.gui.hub.knowledge import crawl_graph

    rows = crawl_graph.repo_neighbours("org1/r1")
    by = {(r["rel"], r["login"] or r["full_name"]): r for r in rows}
    assert by[("CONTRIBUTES_TO", "alice")] == {
        "rel": "CONTRIBUTES_TO",
        "outgoing": False,
        "kind": "User",
        "full_name": None,
        "login": "alice",
        "name": "Alice",
    }
    assert by[("OWNS", "org1")]["kind"] == "Org"
    assert by[("DEPENDS_ON", "x/app")]["kind"] == "Repo"
    assert by[("DEPENDS_ON", "x/app")]["outgoing"] is False
    # The edge in another named graph is not read.
    assert ("OWNS", "z") not in by
    assert len(rows) == 5
    assert len(crawl_graph.repo_neighbours("org1/r1", limit=2)) == 2
    assert crawl_graph.repo_neighbours("not-a-slug") == []


def test_account_neighbours_and_dual_typed_login(crawl_store: Dataset) -> None:
    from open_pulse.gui.hub.knowledge import crawl_graph

    rows = crawl_graph.user_or_org_neighbours("org1")
    assert {(r["rel"], r["outgoing"], r["login"] or r["full_name"]) for r in rows} == {
        ("MEMBER_OF", False, "alice"),
        ("MEMBER_OF", False, "bob"),
        ("OWNS", True, "org1/r1"),
        ("OWNS", True, "org1/r2"),
    }
    # ``bob`` owns a repo as an organisation and is a member as a user:
    # the owner row is an Org, the member row a User.
    owner = [r for r in crawl_graph.repo_neighbours("bob/tool") if r["rel"] == "OWNS"]
    assert owner[0]["kind"] == "Org"
    members = [r for r in rows if r["login"] == "bob"]
    assert members[0]["kind"] == "User"


def test_user_org_profile(crawl_store: Dataset) -> None:
    from open_pulse.gui.hub.knowledge import crawl_graph

    assert crawl_graph.user_org_profile("org1") == {
        "kind": "Org",
        "name": "Org One",
        "login": "org1",
        "owned_repos": 2,
        "org_memberships": 0,
        "members": 2,
        "contributed_to": 0,
    }
    alice = crawl_graph.user_org_profile("alice")
    assert alice is not None
    assert (alice["kind"], alice["org_memberships"], alice["contributed_to"]) == (
        "User",
        1,
        2,
    )
    # Seen as both: the organisation wins, as the Neo4j reader preferred.
    assert crawl_graph.user_org_profile("bob")["kind"] == "Org"  # type: ignore[index]
    assert crawl_graph.user_org_profile("nobody") is None
    assert crawl_graph.user_org_profile("") is None


def test_repo_community(crawl_store: Dataset) -> None:
    from open_pulse.gui.hub.knowledge import crawl_graph

    out = crawl_graph.repo_community(["org1/r1", "org1/r2"])
    assert out["contributors"][0] == {
        "login": "alice",
        "name": "Alice",
        "n_repos": 2,
        "repos": ["org1/r1", "org1/r2"],
    }
    assert [c["login"] for c in out["contributors"]] == ["alice", "bob", "carol"]
    assert out["owners"] == [
        {
            "login": "org1",
            "name": "Org One",
            "n_repos": 2,
            "repos": ["org1/r1", "org1/r2"],
            "kind": "Org",
        }
    ]
    assert crawl_graph.repo_community([]) == {"contributors": [], "owners": []}


def test_repo_stats(crawl_store: Dataset) -> None:
    from open_pulse.gui.hub.knowledge import crawl_graph

    stats = crawl_graph.repo_stats(["org1/r1", "nope/nope"])
    assert stats["org1/r1"] == {
        "indexed": True,
        "contributors": 3,
        "owner_login": "org1",
        "owner_name": "Org One",
        "owner_kind": "Org",
    }
    assert stats["nope/nope"]["indexed"] is False
    assert stats["nope/nope"]["contributors"] == 0


def test_presence(crawl_store: Dataset) -> None:
    from open_pulse.gui.hub.knowledge import crawl_graph

    assert crawl_graph.presence(GH + "org1/r1") == {"kind": "Repo", "degree": 5}
    assert crawl_graph.presence(GH + "carol") == {"kind": "User", "degree": 1}
    assert crawl_graph.presence(GH + "nobody") is None


def test_top_lists(crawl_store: Dataset) -> None:
    from open_pulse.gui.hub.knowledge import stats

    orgs = stats.compute_top_github_orgs()
    assert orgs[0] == {
        "login": "org1",
        "name": "Org One",
        "count": 2,
        "hub_url": "/hub/github.com/org1",
    }
    people = stats.compute_top_contributors()
    assert people[0]["login"] == "alice" and people[0]["count"] == 2
    repos = stats.compute_top_repos_by_contributors()
    # Only resources with more than one contributor.
    assert repos == [
        {"slug": "org1/r1", "count": 3, "hub_url": "/hub/github.com/org1/r1"}
    ]


def test_counts_queries(crawl_store: Dataset) -> None:
    from open_pulse.gui.hub.knowledge import crawl_graph

    kinds = {
        r["kind"]: int(r["n"])
        for r in crawl_graph.select(crawl_graph.COUNTS_QUERY[len(crawl_rdf.PREFIXES) :])
    }
    # alice, bob, carol + the user end of the ``bob`` login; org1, bob.
    assert kinds == {"repos": 5, "users": 3, "orgs": 2}
    (edges,) = crawl_graph.select(
        crawl_graph.EDGE_COUNT_QUERY[len(crawl_rdf.PREFIXES) :]
    )
    assert int(edges["n"]) == 12


def test_relations_groups_and_presence_row(crawl_store: Dataset) -> None:
    from open_pulse.gui.hub.knowledge import normalize, presence, relations

    ref = normalize.parse_ref("github.com/org1/r1")
    groups = {
        g.title: [i.label for i in g.items] for g in relations.from_crawl_graph(ref)
    }
    assert sorted(groups["contributor"]) == ["Alice", "Bob the user", "carol"]
    assert groups["owner"] == ["Org One"]
    row = presence._crawl(ref)
    assert row["present"] is True
    assert row["summary"] == "Repo node · 5 edges"
    assert row["label"] == "Crawl graph"


def test_entity_neighbours_carry_the_crawl_relation(crawl_store: Dataset) -> None:
    from open_pulse.gui.hub.knowledge.resolvers import base

    out = base.neighbours_from_crawl_graph(GH + "org1/r1", slug="org1/r1")
    contributors = [n for n in out if n.crawl_rel == "CONTRIBUTES_TO"]
    assert {n.relation for n in contributors} == {"contributed by"}
    assert all(n.sources == ("Crawl",) for n in out)
