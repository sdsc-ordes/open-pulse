"""A backend failure must never be reported — or cached — as a real zero.

The hub's store helpers (``sparql_select`` / ``neo4j_run`` / OpenSearch
``_post``) swallow every error and return an empty result so one dead store
can't take a page down. These tests pin the other half of that contract:

* the swallowed error is *recorded* (also from pool worker threads);
* a metric computed while a store was failing comes back ``unavailable``,
  not ``"0"``;
* unavailable / failed results are not cached, so the next call retries;
* a genuinely empty answer is still a real zero, and is cached;
* the shared cache computes once under concurrent calls (single-flight);
* expired project-cache pickles are skipped at load.
"""

from __future__ import annotations

import contextvars
import os
import pickle
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("docker")
httpx = pytest.importorskip("httpx")


@pytest.fixture(autouse=True)
def _hub_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    """``hub.auth`` loads settings at import and refuses to start without
    ``HUB_AUTH`` — set a throwaway one (see test_routes_stats)."""
    monkeypatch.setenv("HUB_AUTH", "test-only-password")


# ── Simulated backends ───────────────────────────────────────────────────


class _Resp:
    def __init__(self, status: int = 200, body: Any = None, text: str = "") -> None:
        self.status_code = status
        self._body = body
        self.text = text

    def json(self) -> Any:
        if self._body is None:
            raise ValueError("no json")
        return self._body


_EMPTY_SPARQL = {"results": {"bindings": []}}
_EMPTY_OS = {"hits": {"total": {"value": 0}}, "aggregations": {}}


class Backends:
    """Stand-ins for the three stores. Each is ``"empty"`` (answers, with no
    rows), ``"down"`` (times out / refuses) or, for HTTP ones, a status code.
    Counts calls so tests can prove a recompute happened."""

    def __init__(self) -> None:
        self.sparql: Any = "empty"
        self.neo4j: Any = "empty"
        self.opensearch: Any = "empty"
        self.calls = {"sparql": 0, "neo4j": 0, "opensearch": 0}
        self._lock = threading.Lock()

    def _hit(self, name: str) -> None:
        with self._lock:
            self.calls[name] += 1

    def sparql_get(self, url: str, **kw: Any) -> _Resp:
        self._hit("sparql")
        if self.sparql == "down":
            raise httpx.ReadTimeout("timed out")
        if isinstance(self.sparql, int):
            return _Resp(self.sparql, text="upstream error")
        return _Resp(200, _EMPTY_SPARQL)

    def os_post(self, _client: Any, url: str, **kw: Any) -> _Resp:
        self._hit("opensearch")
        if self.opensearch == "down":
            raise httpx.ConnectError("connection refused")
        if self.opensearch == "no-index":
            return _Resp(404, text='{"error":{"type":"index_not_found_exception"}}')
        if isinstance(self.opensearch, int):
            return _Resp(self.opensearch, text="boom")
        return _Resp(200, _EMPTY_OS)

    def neo4j_module(self) -> ModuleType:
        backends = self

        class ServiceUnavailable(Exception):
            pass

        class _Session:
            def __enter__(self) -> "_Session":
                return self

            def __exit__(self, *a: object) -> None:
                return None

            def execute_read(self, fn: Any) -> list[dict[str, Any]]:
                backends._hit("neo4j")
                if backends.neo4j == "down":
                    raise ServiceUnavailable("could not connect")
                return []

        class _Driver:
            def session(self, **kw: Any) -> _Session:
                return _Session()

            def close(self) -> None:
                return None

        mod = ModuleType("neo4j")
        mod.READ_ACCESS = "READ"  # type: ignore[attr-defined]
        mod.GraphDatabase = SimpleNamespace(  # type: ignore[attr-defined]
            driver=lambda *a, **kw: _Driver()
        )
        mod.unit_of_work = lambda **kw: lambda fn: fn  # type: ignore[attr-defined]
        return mod


@pytest.fixture()
def backends(monkeypatch: pytest.MonkeyPatch) -> Backends:
    from open_pulse.gui.hub.knowledge import opensearch as os_mod
    from open_pulse.gui.hub.knowledge import stores

    b = Backends()
    settings = SimpleNamespace(
        sparql_url="http://sparql.test:7878",
        sparql_user="",
        sparql_password="",
        neo4j_url="bolt://neo4j.test:7687",
        neo4j_user="",
        neo4j_password="",
        opensearch_url="http://opensearch.test:9200",
        opensearch_username="u",
        opensearch_password="p",
        opensearch_verify_tls=False,
    )
    monkeypatch.setattr(stores, "get_settings", lambda: settings)
    monkeypatch.setattr(os_mod, "get_settings", lambda: settings)
    monkeypatch.setattr(stores.httpx, "get", b.sparql_get)
    monkeypatch.setattr(
        httpx.Client, "post", lambda self, url, **kw: b.os_post(self, url, **kw)
    )
    monkeypatch.setitem(sys.modules, "neo4j", b.neo4j_module())
    return b


REPO = "sdsc-ordes/gimie"
URL = f"https://github.com/{REPO}"


def _compute(slug: str) -> Any:
    from open_pulse.gui.hub.chaoss import metrics

    spec = metrics.spec_for(slug)
    assert spec is not None, slug
    return spec.compute(REPO, URL, 365)


# ── 1. The store layer records what it swallows ──────────────────────────


def test_sparql_failure_is_recorded_and_still_returns_a_list(
    backends: Backends,
) -> None:
    from open_pulse.gui.hub.knowledge import stores

    backends.sparql = "down"
    with stores.track_failures() as failures:
        assert stores.sparql_select("SELECT * WHERE { ?s ?p ?o }") == []
    assert failures
    assert [(f.backend, f.reason) for f in failures] == [("sparql", "timeout")]
    assert failures.summary() == "sparql timeout"

    backends.sparql = 503
    with stores.track_failures() as failures:
        assert stores.sparql_select("SELECT * WHERE { ?s ?p ?o }") == []
    assert failures.summary() == "sparql HTTP 503"


def test_neo4j_failure_is_recorded(backends: Backends) -> None:
    from open_pulse.gui.hub.knowledge import stores

    backends.neo4j = "down"
    with stores.track_failures() as failures:
        assert stores.neo4j_run("MATCH (n) RETURN n LIMIT 1") == []
    assert failures.backends == ["neo4j"]
    assert failures.summary() == "neo4j unreachable"


def test_opensearch_failure_is_recorded(backends: Backends) -> None:
    from open_pulse.gui.hub.knowledge import opensearch as os_mod
    from open_pulse.gui.hub.knowledge import stores

    backends.opensearch = "down"
    with stores.track_failures() as failures:
        assert os_mod._post("/git_*_enriched/_search", {}) is None
    assert failures.summary() == "opensearch unreachable"

    backends.opensearch = 502
    with stores.track_failures() as failures:
        assert os_mod._post("/git_*_enriched/_search", {}) is None
    assert failures.summary() == "opensearch HTTP 502"


def test_empty_answers_and_absent_stores_are_not_failures(
    backends: Backends, monkeypatch: pytest.MonkeyPatch
) -> None:
    from open_pulse.gui.hub.knowledge import opensearch as os_mod
    from open_pulse.gui.hub.knowledge import stores

    with stores.track_failures() as failures:
        assert stores.sparql_select("SELECT * WHERE { ?s ?p ?o }") == []
        assert stores.neo4j_run("MATCH (n) RETURN n") == []
        assert os_mod._post("/git_*_enriched/_search", {}) == _EMPTY_OS
        # An index this deployment never ingested is "no data", not an outage.
        backends.opensearch = "no-index"
        assert os_mod._post("/github-pull_enriched/_search", {}) is None
    assert not failures
    assert backends.calls == {"sparql": 1, "neo4j": 1, "opensearch": 2}

    # Not configured at all → nothing to fail.
    monkeypatch.setattr(stores, "get_settings", lambda: SimpleNamespace(neo4j_url=""))
    monkeypatch.setattr(
        os_mod, "get_settings", lambda: SimpleNamespace(opensearch_url="")
    )
    with stores.track_failures() as failures:
        assert stores.neo4j_run("MATCH (n) RETURN n") == []
        assert os_mod._post("/x/_search", {}) is None
    assert not failures


def test_recording_without_a_tracker_is_a_noop(backends: Backends) -> None:
    from open_pulse.gui.hub.knowledge import stores

    backends.sparql = "down"
    assert stores.sparql_select("SELECT * WHERE { ?s ?p ?o }") == []


def test_nested_scopes_both_see_the_failure(backends: Backends) -> None:
    from open_pulse.gui.hub.knowledge import stores

    backends.sparql = "down"
    with stores.track_failures() as outer:
        with stores.track_failures() as inner:
            stores.sparql_select("SELECT 1")
        assert len(inner) == 1
        stores.sparql_select("SELECT 2")
    assert len(inner) == 1  # closed scopes stop collecting
    assert len(outer) == 2


def test_failure_from_a_threadpool_worker_is_recorded(backends: Backends) -> None:
    """``ThreadPoolExecutor`` workers don't inherit contextvars. Unwrapped,
    the failure is lost; wrapped with ``carry_failures`` it lands in the
    submitting thread's collector."""
    from open_pulse.gui.hub.knowledge import stores

    backends.sparql = "down"

    def work(i: int) -> list:
        return stores.sparql_select(f"SELECT {i}")

    with stores.track_failures() as lost, ThreadPoolExecutor(max_workers=3) as pool:
        assert list(pool.map(work, range(3))) == [[], [], []]
    assert not lost  # documents *why* the wrapper is needed

    with stores.track_failures() as failures, ThreadPoolExecutor(3) as pool:
        futures = [pool.submit(stores.carry_failures(work), i) for i in range(3)]
        assert [f.result() for f in futures] == [[], [], []]
        assert list(pool.map(stores.carry_failures(work), range(2))) == [[], []]
    assert len(failures) == 5
    assert failures.backends == ["sparql"]

    # The worker thread's own context is left clean for its next task.
    with ThreadPoolExecutor(max_workers=1) as pool:
        with stores.track_failures() as first:
            pool.submit(stores.carry_failures(work), 0).result()
        with stores.track_failures() as second:
            pool.submit(work, 1).result()
    assert len(first) == 1 and not second


def test_failure_propagates_through_asyncio_to_thread(backends: Backends) -> None:
    """The hub panel computes metrics via ``asyncio.to_thread``, which copies
    the context — the shared collector must be visible there unaided."""
    import asyncio

    from open_pulse.gui.hub.knowledge import stores

    backends.sparql = "down"

    async def main() -> int:
        with stores.track_failures() as failures:
            await asyncio.gather(
                *(asyncio.to_thread(stores.sparql_select, f"SELECT {i}") for i in "ab")
            )
        return len(failures)

    assert asyncio.run(main()) == 2


# ── 2. Metrics: unavailable, not "0" ─────────────────────────────────────


def test_empty_stores_give_a_real_zero(backends: Backends) -> None:
    r = _compute("academic_impact")
    assert backends.calls["sparql"] >= 1
    assert r.unavailable is False and r.error is None
    assert r.value == "0"


@pytest.mark.parametrize(
    ("slug", "backend"),
    [
        ("academic_impact", "sparql"),
        ("licenses_declared", "sparql"),
        ("technical_fork", "neo4j"),
        ("activity_dates", "opensearch"),
        ("contributors", "sparql"),
        ("contributors", "neo4j"),
        ("contributors", "opensearch"),
    ],
)
def test_metric_is_unavailable_when_its_store_fails(
    backends: Backends, slug: str, backend: str
) -> None:
    from open_pulse.gui.hub.chaoss import metrics

    healthy = _compute(slug)
    assert not healthy.unavailable, "baseline must be a real (empty) answer"
    assert backends.calls[backend] >= 1, f"{slug} does not query {backend}"

    setattr(backends, backend, "down")
    r = _compute(slug)
    assert isinstance(r, metrics.MetricResult)
    assert r.unavailable is True
    assert r.value == "—" and r.value != healthy.value
    assert r.label == "data source unavailable"
    assert r.error is not None
    assert r.error.startswith(f"data source unavailable: {backend} ")
    # Nothing that reads as a measurement survives.
    assert r.visual is None and r.series == [] and r.headline_tone is None
    # The failing trace says so; the slug and traces are otherwise intact.
    assert r.slug == healthy.slug and len(r.queries) == len(healthy.queries)
    assert any(q.error for q in r.queries if q.store.lower() == backend)


def test_unavailable_metric_is_not_numeric_for_rollups(backends: Backends) -> None:
    """The project roll-up reads ``_metric_numeric`` — an unavailable metric
    must contribute ``None`` there, never 0."""
    from open_pulse.gui.hub.chaoss import routes

    from open_pulse.gui.hub.chaoss import metrics

    spec = metrics.spec_for("academic_impact")
    assert spec is not None
    assert routes._metric_numeric(spec, _compute("academic_impact")) == 0.0
    backends.sparql = "down"
    bad = _compute("academic_impact")
    assert routes._metric_numeric(spec, bad) is None
    agg = routes._aggregate(spec, [bad])
    assert agg["repos_counted"] == 0 and agg["repos_unavailable"] == 1


def test_json_api_payload_exposes_unavailable(backends: Backends) -> None:
    from open_pulse.gui.hub.chaoss import metrics, routes

    spec = metrics.spec_for("academic_impact")
    assert spec is not None
    ok = routes._result_to_dict(spec, _compute("academic_impact"), set())
    assert ok["unavailable"] is False and ok["error"] is None and ok["value"] == "0"

    backends.sparql = "down"
    bad = routes._result_to_dict(spec, _compute("academic_impact"), {"traces"})
    assert bad["unavailable"] is True
    assert bad["value"] == "—"
    assert bad["error"] == "data source unavailable: sparql timeout"
    assert bad["traces"][0]["error"] == "SPARQL timeout"


def test_metric_card_renders_unavailable_not_zero(backends: Backends) -> None:
    from open_pulse.gui.hub.chaoss import metrics, routes

    spec = metrics.spec_for("academic_impact")
    template = routes.templates.get_template("chaoss/_metric_card_body.html")

    def render() -> str:
        return template.render(
            spec=spec, result=_compute("academic_impact"), traces=[], window=365
        )

    assert "data source unavailable" not in render()
    backends.sparql = "down"
    html = render()
    assert "data source unavailable: sparql timeout" in html
    assert "not a measured zero" in html
    assert "Reload to retry" in html


# ── 3. Caches never keep a failure ───────────────────────────────────────


def test_ttl_cache_basics() -> None:
    from open_pulse.gui.hub.knowledge.ttl_cache import TTLCache

    now = [0.0]
    cache = TTLCache(ttl=10, maxsize=2, clock=lambda: now[0])
    calls: list[str] = []

    def fn(tag: str = "v") -> Any:
        return lambda: calls.append(tag) or tag

    assert cache.get_or_compute("k", fn()) == "v"
    assert cache.get_or_compute("k", fn("other")) == "v"  # hit
    assert calls == ["v"]
    assert cache.get_or_compute("k", fn("forced"), force=True) == "forced"
    now[0] = 10.0  # expired exactly at ttl
    assert "k" not in cache
    assert cache.get_or_compute("k", fn("fresh")) == "fresh"

    # cache_if=False: returned, not stored, previous entry kept.
    assert cache.get_or_compute("k", fn("bad"), cache_if=lambda v: False, force=True)
    assert cache.get("k") == "fresh"
    assert cache.get_or_compute("new", fn("bad"), cache_if=lambda v: False) == "bad"
    assert "new" not in cache

    # Per-entry ttl from the value; LRU bound.
    cache.get_or_compute("short", fn("s"), ttl=lambda v: 1.0)
    now[0] += 1.0
    assert "short" not in cache
    cache.set("a", 1)
    cache.set("b", 2)
    assert cache.get("k") is None and len(cache) == 2  # "k" evicted (LRU)
    assert cache.get("a") == 1
    cache.set("c", 3)
    assert "b" not in cache and "a" in cache

    # Exceptions propagate and are not cached.
    with pytest.raises(RuntimeError):
        cache.get_or_compute("boom", lambda: (_ for _ in ()).throw(RuntimeError("x")))
    assert cache.get_or_compute("boom", lambda: "ok") == "ok"


def test_ttl_cache_single_flight_computes_once() -> None:
    from open_pulse.gui.hub.knowledge.ttl_cache import TTLCache

    cache = TTLCache(ttl=60)
    started = threading.Event()
    release = threading.Event()
    calls = []

    def slow() -> str:
        calls.append(1)
        started.set()
        assert release.wait(5)
        return "value"

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(cache.get_or_compute, "k", slow) for _ in range(8)]
        assert started.wait(5)
        time.sleep(0.05)  # let the followers reach the wait
        release.set()
        assert [f.result(timeout=5) for f in futures] == ["value"] * 8
    assert len(calls) == 1

    # Waiters also share a result that is *not* cached (no serial stampede
    # against a store that is already down) — but the next call recomputes.
    started.clear()
    release.clear()
    calls.clear()
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [
            pool.submit(cache.get_or_compute, "bad", slow, cache_if=lambda v: False)
            for _ in range(4)
        ]
        assert started.wait(5)
        time.sleep(0.05)
        release.set()
        assert [f.result(timeout=5) for f in futures] == ["value"] * 4
    assert len(calls) == 1
    assert "bad" not in cache
    cache.get_or_compute("bad", slow)
    assert len(calls) == 2


def test_cached_panel_does_not_cache_a_failed_compute(
    backends: Backends, monkeypatch: pytest.MonkeyPatch
) -> None:
    from open_pulse.gui.hub.knowledge import qdrant, stores
    from open_pulse.gui.hub.knowledge.ttl_cache import TTLCache

    monkeypatch.setattr(qdrant, "_PANEL_CACHE", TTLCache(ttl=300.0))
    runs = []

    def panel() -> list:
        runs.append(1)
        return stores.sparql_select("SELECT * WHERE { ?s ?p ?o }")

    backends.sparql = "down"
    assert qdrant.cached_panel("p", URL, panel) == []
    assert qdrant.cached_panel("p", URL, panel) == []
    assert len(runs) == 2, "a failed compute must be retried, not served from cache"

    backends.sparql = "empty"
    assert qdrant.cached_panel("p", URL, panel) == []
    assert qdrant.cached_panel("p", URL, panel) == []
    assert len(runs) == 3, "a genuinely empty result is a real answer and is cached"


def test_cached_panel_sees_failures_from_pool_workers(
    backends: Backends, monkeypatch: pytest.MonkeyPatch
) -> None:
    from open_pulse.gui.hub.knowledge import qdrant, stores
    from open_pulse.gui.hub.knowledge.ttl_cache import TTLCache

    monkeypatch.setattr(qdrant, "_PANEL_CACHE", TTLCache(ttl=300.0))
    backends.sparql = "down"
    runs = []

    def panel() -> list:
        runs.append(1)
        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(
                pool.map(stores.carry_failures(stores.sparql_select), ["A", "B"])
            )

    qdrant.cached_panel("pooled", URL, panel)
    qdrant.cached_panel("pooled", URL, panel)
    assert len(runs) == 2


def test_identity_lookup_does_not_cache_a_failure(
    backends: Backends, monkeypatch: pytest.MonkeyPatch
) -> None:
    from open_pulse.gui.hub.knowledge import identity

    monkeypatch.setattr(identity, "_REPO_CONTRIB_CACHE", identity._lookup_cache())
    monkeypatch.setattr(identity, "_NODE_NAME_CACHE", identity._lookup_cache())

    backends.sparql = "down"
    assert identity._repo_contributions(URL) == {}
    assert identity._repo_contributions(URL) == {}
    assert identity._rdf_node_name("https://doi.org/10.1/x") == ""
    assert backends.calls["sparql"] == 3
    assert len(identity._REPO_CONTRIB_CACHE) == 0
    assert len(identity._NODE_NAME_CACHE) == 0

    backends.sparql = "empty"
    assert identity._repo_contributions(URL) == {}
    assert identity._repo_contributions(URL) == {}
    assert backends.calls["sparql"] == 4, "an empty-but-healthy answer is cached"
    assert identity._REPO_CONTRIB_CACHE.maxsize == identity._LOOKUP_MAX  # bounded


# ── Project cache ────────────────────────────────────────────────────────


@pytest.fixture()
def project_cache(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    """Isolated project cache: fresh in-memory cache + temp pickle dir."""
    from open_pulse.gui.hub.chaoss import routes
    from open_pulse.gui.hub.knowledge.ttl_cache import TTLCache

    monkeypatch.setattr(routes, "_PROJECT_CACHE_TTL", 691200.0)
    monkeypatch.setattr(routes, "_PROJECT_CACHE_DIR", tmp_path / "chaoss-cache")
    monkeypatch.setattr(
        routes, "_PROJECT_CACHE", TTLCache(ttl=691200.0, clock=time.time)
    )
    return routes


def _specs(*slugs: str) -> list:
    from open_pulse.gui.hub.chaoss import metrics

    return [metrics.spec_for(s) for s in slugs]


def test_project_cache_keeps_a_real_zero(
    backends: Backends, project_cache: Any
) -> None:
    routes = project_cache
    specs = _specs("academic_impact")
    computed, cached_at = routes._compute_project_cached("p", 365, [REPO], specs)
    assert cached_at is None
    assert computed[0][1]["academic_impact"].value == "0"
    n = backends.calls["sparql"]

    again, cached_at = routes._compute_project_cached("p", 365, [REPO], specs)
    assert cached_at is not None, "second call is a cache hit"
    assert again is computed
    assert backends.calls["sparql"] == n


def test_project_cache_does_not_pin_an_unavailable_result(
    backends: Backends, project_cache: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    routes = project_cache
    specs = _specs("academic_impact")
    # "Short TTL" for a degraded entry; 0 here = not kept at all, so the very
    # next call must recompute.
    monkeypatch.setattr(routes, "_PROJECT_CACHE_DEGRADED_TTL", 0.0)

    backends.sparql = "down"
    computed, _ = routes._compute_project_cached("p", 365, [REPO], specs)
    assert computed[0][1]["academic_impact"].unavailable is True
    assert routes._project_degraded(computed)
    n = backends.calls["sparql"]

    backends.sparql = "empty"
    healed, cached_at = routes._compute_project_cached("p", 365, [REPO], specs)
    assert cached_at is None and backends.calls["sparql"] > n
    assert healed[0][1]["academic_impact"].unavailable is False
    assert healed[0][1]["academic_impact"].value == "0"


def test_degraded_project_entry_is_short_lived_and_never_persisted(
    backends: Backends, project_cache: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from open_pulse.gui.hub.chaoss import metrics

    routes = project_cache
    specs = _specs("academic_impact")
    # Make this one-metric request count as "the full dashboard set" so the
    # persistence branch is exercised.
    monkeypatch.setattr(metrics, "REGISTRY", specs)
    key = (routes._PROJECT_CACHE_GENERATION, "p", 365, ("academic_impact",), ())

    backends.sparql = "down"
    routes._compute_project_cached("p", 365, [REPO], specs)
    assert not routes._cache_file(key).exists(), "degraded results stay off disk"
    entry = routes._PROJECT_CACHE.get(key)
    assert entry is not None and entry.degraded
    # Held for the short degraded TTL (5 min), not the 8-day one.
    expires_at = routes._PROJECT_CACHE._data[key][0]
    assert expires_at - time.time() <= routes._PROJECT_CACHE_DEGRADED_TTL + 1
    assert routes._PROJECT_CACHE_DEGRADED_TTL <= 600

    backends.sparql = "empty"
    routes._compute_project_cached("p", 365, [REPO], specs, refresh=True)
    assert routes._cache_file(key).exists(), "a healthy result is persisted"
    assert not routes._PROJECT_CACHE.get(key).degraded


def test_degraded_refresh_does_not_replace_a_healthy_entry(
    backends: Backends, project_cache: Any
) -> None:
    routes = project_cache
    specs = _specs("academic_impact")
    good, _ = routes._compute_project_cached("p", 365, [REPO], specs)

    backends.sparql = "down"
    fresh, cached_at = routes._compute_project_cached(
        "p", 365, [REPO], specs, refresh=True
    )
    assert cached_at is None
    assert fresh[0][1]["academic_impact"].unavailable is True  # caller sees truth

    served, cached_at = routes._compute_project_cached("p", 365, [REPO], specs)
    assert served is good and cached_at is not None


def test_project_cache_single_flight(
    backends: Backends, project_cache: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    routes = project_cache
    specs = _specs("academic_impact")
    release = threading.Event()
    started = threading.Event()
    calls = []
    real = routes._compute_project

    def slow(window: int, repos: list[str], specs_: list) -> Any:
        calls.append(1)
        started.set()
        assert release.wait(5)
        return real(window, repos, specs_)

    monkeypatch.setattr(routes, "_compute_project", slow)
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [
            pool.submit(routes._compute_project_cached, "p", 365, [REPO], specs)
            for _ in range(6)
        ]
        assert started.wait(5)
        time.sleep(0.05)
        release.set()
        results = [f.result(timeout=10) for f in futures]
    assert len(calls) == 1, "concurrent cold requests must compute once"
    assert all(r[0] is results[0][0] for r in results)


def test_project_compute_carries_failures_out_of_the_pool(
    backends: Backends, project_cache: Any
) -> None:
    """``_compute_project`` fans out over a ThreadPoolExecutor; a tracker
    opened around it must still see the workers' failures."""
    from open_pulse.gui.hub.knowledge import stores

    routes = project_cache
    backends.sparql = "down"
    with stores.track_failures() as failures:
        computed = routes._compute_project(
            365, [REPO, "sdsc-ordes/other"], _specs("academic_impact")
        )
    assert all(by["academic_impact"].unavailable for _, by in computed)
    assert len(failures) == 2 and failures.backends == ["sparql"]


def test_expired_and_degraded_pickles_are_skipped_at_load(
    backends: Backends, project_cache: Any
) -> None:
    from open_pulse.gui.hub.chaoss import metrics

    routes = project_cache
    ttl = routes._PROJECT_CACHE_TTL
    now = time.time()
    cache_dir: Path = routes._PROJECT_CACHE_DIR
    cache_dir.mkdir(parents=True)

    def result(**kw: Any) -> metrics.MetricResult:
        return metrics.MetricResult(
            slug="academic_impact",
            value="3",
            label="articles",
            secondary=None,
            queries=[],
            notes="",
            **kw,
        )

    gen = routes._PROJECT_CACHE_GENERATION

    def write(
        name: str,
        ts: float,
        res: Any,
        mtime: float | None = None,
        *,
        legacy: bool = False,
    ) -> tuple:
        key = (name, 365, ("academic_impact",))
        if not legacy:
            key = (gen, *key, ())
        path = routes._cache_file(key)
        with open(path, "wb") as fh:
            pickle.dump({"key": key, "ts": ts, "computed": [(REPO, {"a": res})]}, fh)
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return key

    fresh = write("fresh", now - 60, result())
    # Old file: skipped on mtime alone, without being unpickled.
    old_file = write("old-file", now - ttl - 10, result(), mtime=now - ttl - 10)
    # Recently touched file whose recorded timestamp is nonetheless expired.
    old_ts = write("old-ts", now - ttl - 10, result())
    # Written by a pre-fix hub: a failure pinned to disk.
    degraded = write("degraded", now - 60, result(unavailable=True, error="x"))
    # Snapshot from before the cache generation existed: computed by code
    # with different metric queries, so it must not be served.
    outdated = write("outdated", now - 60, result(), legacy=True)
    (cache_dir / "corrupt.pkl").write_bytes(b"not a pickle")

    routes._load_persisted_cache()

    # Files that can never be served again are removed; the rest stay.
    assert not routes._cache_file(old_file).exists()
    assert not routes._cache_file(outdated).exists()
    assert routes._cache_file(fresh).exists()

    assert len(routes._PROJECT_CACHE) == 1
    entry = routes._PROJECT_CACHE.get(fresh)
    assert entry is not None and entry.ts == pytest.approx(now - 60)
    for key in (old_file, old_ts, degraded, outdated):
        assert routes._PROJECT_CACHE.get(key) is None
    # The loaded entry keeps its *remaining* lifetime, not a fresh 8 days.
    assert routes._PROJECT_CACHE._data[fresh][0] == pytest.approx(now - 60 + ttl, abs=5)

    # And a loaded entry is served as a cache hit.
    computed, cached_at = routes._compute_project_cached(
        "fresh", 365, [REPO], _specs("academic_impact")
    )
    assert cached_at is not None and computed[0][0] == REPO
    assert backends.calls["sparql"] == 0


def test_carry_failures_also_carries_the_graph_ceiling() -> None:
    """A pool worker must query under the submitting caller's named-graph
    ceiling — otherwise a scoped reader token reads the whole store."""
    from open_pulse.gui.hub.knowledge import stores

    def run() -> list[tuple[str, ...]]:
        stores.set_scope_graphs(["https://example.org/g/one"])
        with ThreadPoolExecutor(max_workers=2) as pool:
            bare = pool.submit(stores.get_scope_graphs).result()
            carried = pool.submit(
                stores.carry_failures(stores.get_scope_graphs)
            ).result()
            after = pool.submit(stores.get_scope_graphs).result()
        return [bare, carried, after]

    bare, carried, after = contextvars.copy_context().run(run)
    assert bare == ()
    assert carried == ("https://example.org/g/one",)
    assert after == ()  # the worker's context is clean again


def test_project_cache_is_keyed_by_graph_ceiling(
    backends: Backends, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A scoped caller is not served the unrestricted snapshot (or vice
    versa), and its snapshot is not written to disk."""
    from open_pulse.gui.hub.chaoss import routes
    from open_pulse.gui.hub.knowledge import stores

    seen: list[tuple[str, ...]] = []
    persisted: list[tuple] = []

    def fake_compute(window: int, repos: list[str], specs: list) -> list:
        seen.append(stores.get_scope_graphs())
        return [(REPO, {})]

    monkeypatch.setattr(routes, "_compute_project", fake_compute)
    monkeypatch.setattr(
        routes, "_persist_cache_entry", lambda key, ts, computed: persisted.append(key)
    )
    monkeypatch.setattr(routes.metrics_mod, "REGISTRY", [])
    routes._PROJECT_CACHE.clear()

    def call(scope: list[str]) -> None:
        stores.set_scope_graphs(scope)
        routes._compute_project_cached("p", 365, [REPO], [])

    ctx = contextvars.copy_context()
    ctx.run(call, [])
    ctx.run(call, ["https://example.org/g/one"])
    ctx.run(call, ["https://example.org/g/one"])
    ctx.run(call, [])

    assert seen == [(), ("https://example.org/g/one",)]
    assert len(persisted) == 1 and persisted[0][-1] == ()
