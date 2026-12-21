"""A reader token scoped without the crawl graph.

Neo4j had no graph scoping; the crawl graph does. A scoped token that may
not read it gets a reported failure (so metrics say "unavailable", not 0),
and the shared top-list cache never mixes one scope's answer with another's.
"""

from __future__ import annotations

import contextvars
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

CRAWL_QUERY = "SELECT * WHERE { GRAPH <urn:pulse:graph:crawl> { ?s ?p ?o } }"


@pytest.fixture(autouse=True)
def _hub_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HUB_AUTH", "test-only-password")


def _run_scoped(scope: list[str], fn: Any) -> Any:
    from open_pulse.gui.hub.knowledge import stores

    def inner() -> Any:
        stores.set_scope_graphs(scope)
        return fn()

    return contextvars.copy_context().run(inner)


def _fake_store(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    from open_pulse.gui.hub.knowledge import stores

    calls: list[Any] = []

    def run(req: Any) -> dict[str, Any]:
        calls.append(req)
        return {"head": {"vars": ["s"]}, "results": {"bindings": [{"s": {"value": "x"}}]}}

    monkeypatch.setattr(stores.sparql, "run", run)
    return calls


def test_crawl_query_outside_the_scope_is_a_reported_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from open_pulse.gui.hub.knowledge import stores

    calls = _fake_store(monkeypatch)

    def query() -> tuple[list, list[str]]:
        with stores.track_failures() as failures:
            rows = stores.sparql_select(CRAWL_QUERY)
        return rows, [str(f) for f in failures.snapshot()]

    rows, failures = _run_scoped(["urn:pulse:output:one"], query)
    assert rows == []
    assert calls == []  # never asked the store
    assert failures and "crawl graph outside" in failures[0]


@pytest.mark.parametrize(
    "scope", [[], ["urn:pulse:graph:crawl"], ["urn:pulse:output:one", "urn:pulse:graph:crawl"]]
)
def test_crawl_query_inside_the_scope_reaches_the_store(
    monkeypatch: pytest.MonkeyPatch, scope: list[str]
) -> None:
    from open_pulse.gui.hub.knowledge import stores

    calls = _fake_store(monkeypatch)
    rows = _run_scoped(scope, lambda: stores.sparql_select(CRAWL_QUERY))
    assert rows == [{"s": {"value": "x"}}]
    assert len(calls) == 1


def test_other_queries_are_untouched_by_the_crawl_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from open_pulse.gui.hub.knowledge import stores

    calls = _fake_store(monkeypatch)
    rows = _run_scoped(
        ["urn:pulse:output:one"], lambda: stores.sparql_select("SELECT * WHERE { ?s ?p ?o }")
    )
    assert rows and len(calls) == 1


def test_top_lists_are_cached_per_scope_and_never_when_incomplete(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from open_pulse.gui.hub.knowledge import stats, stores

    computed: list[tuple[str, ...]] = []

    def compute(limit: int) -> list[dict[str, Any]]:
        scope = stores.get_scope_graphs()
        computed.append(scope)
        if scope and "urn:pulse:graph:crawl" not in scope:
            stores.record_failure("sparql", "crawl graph outside this token's scope")
            return []
        return [{"name": "org1", "n": 3}]

    monkeypatch.setitem(stats._TOP_REGISTRY, "test_crawl", ("Test", "", compute))

    def fetch(scope: list[str]) -> Any:
        return _run_scoped(scope, lambda: stats.fetch_top(tmp_path, "test_crawl"))

    full = fetch([])
    assert full["rows"] == [{"name": "org1", "n": 3}]
    assert fetch([])["rows"] == full["rows"]
    assert computed == [()]  # the second full read came from the cache

    # A scoped token is not served the full reader's cached list...
    assert fetch(["urn:pulse:output:one"])["rows"] == []
    # ...and its incomplete answer is not cached: it is computed again.
    assert fetch(["urn:pulse:output:one"])["rows"] == []
    assert computed[1:] == [("urn:pulse:output:one",)] * 2
    # The full reader still gets the full list.
    assert fetch([])["rows"] == full["rows"]
    assert len(computed) == 3


def test_urn_graphs_are_kept_in_a_token_scope() -> None:
    from open_pulse.gui.hub.knowledge import stores

    scope = _run_scoped(
        ["urn:pulse:graph:crawl", "https://example.org/g/one"], stores.get_scope_graphs
    )
    assert scope == ("urn:pulse:graph:crawl", "https://example.org/g/one")


@pytest.mark.parametrize("bad", [["urn:x> } ?s ?p ?o { <a"], ["javascript:alert(1)"], ["not an iri"]])
def test_a_scope_of_only_invalid_graphs_fails_closed(bad: list[str]) -> None:
    """Dropping every entry must not turn a scoped token into a full reader."""
    from open_pulse.gui.hub.knowledge import stores

    scope = _run_scoped(bad, stores.get_scope_graphs)
    assert scope == (stores._NO_GRAPH,)


def test_no_scope_is_still_full_access() -> None:
    from open_pulse.gui.hub.knowledge import stores

    assert _run_scoped([], stores.get_scope_graphs) == ()
    assert _run_scoped([""], stores.get_scope_graphs) == ()
