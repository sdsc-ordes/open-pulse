"""Injection / SSRF hardening tests for the hub's query builders.

Pure-function tests for the validators and escapers that sit between
request input (URL path params, crawled URLs) and the Cypher / SPARQL text
or the server-side page fetch, plus a route-level check that a malicious
``owner`` / ``repo`` never reaches a metric.
"""

from __future__ import annotations

import socket
from typing import Any, Self

import pytest

# The hub lives under the optional ``hub`` extra — skip cleanly without it.
pytest.importorskip("fastapi")
pytest.importorskip("httpx")


@pytest.fixture(autouse=True)
def _hub_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    """``open_pulse.gui.hub.auth`` refuses to load settings without
    ``HUB_AUTH``; the hub modules are imported lazily inside each test."""
    monkeypatch.setenv("HUB_AUTH", "test-only-password")


# ── SPARQL helpers ───────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "iri",
    [
        "https://github.com/sdsc-ordes/gimie",
        "https://doi.org/10.1000/xyz(1)",
        "urn:uuid:1234",
        "https://example.org/a?b=c&d=%20e#frag",
    ],
)
def test_sparql_iri_accepts_plain_iris(iri: str) -> None:
    from open_pulse.gui.hub.knowledge import stores

    assert stores.is_safe_iri(iri)
    assert stores.sparql_iri(iri) == f"<{iri}>"


@pytest.mark.parametrize(
    "iri",
    [
        "",
        None,
        "https://x/> ?p ?o } ; DROP ALL ; SELECT * { <https://y",
        "https://x/a b",
        "https://x/a\tb",
        "https://x/a\nb",
        "https://x/a\x00b",
        "https://x/a\x7fb",
        "https://x/a b",
        "https://x/<a",
        "https://x/a>",
        'https://x/"a',
        "https://x/{a",
        "https://x/a}",
        "https://x/a|b",
        "https://x/a^b",
        "https://x/a`b",
        "https://x/a\\b",
    ],
)
def test_sparql_iri_rejects_breakout_characters(iri: Any) -> None:
    from open_pulse.gui.hub.knowledge import stores

    assert not stores.is_safe_iri(iri)
    with pytest.raises(ValueError):
        stores.sparql_iri(iri)


def test_sparql_str_escapes_quotes_backslashes_and_newlines() -> None:
    from open_pulse.gui.hub.knowledge import stores

    assert stores.sparql_str("owner/repo") == '"owner/repo"'
    assert stores.sparql_str('a"b') == '"a\\"b"'
    assert stores.sparql_str("a\\") == '"a\\\\"'
    assert stores.sparql_str("a\nb\rc\td") == '"a\\nb\\rc\\td"'
    assert stores.sparql_str("a\x00b\x1fc") == '"abc"'
    assert stores.sparql_str(None) == '""'


def test_sparql_str_payload_cannot_close_the_literal() -> None:
    from open_pulse.gui.hub.knowledge import stores

    payload = 'x" . ?s ?p ?o } # \\'
    out = stores.sparql_str(payload)
    body = out[1:-1]
    # Every quote inside the body is preceded by an odd run of backslashes.
    i = 0
    while i < len(body):
        if body[i] == "\\":
            i += 2
            continue
        assert body[i] != '"'
        i += 1
    assert i == len(body)


def test_sparql_describe_refuses_unsafe_subject(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from open_pulse.gui.hub.knowledge import stores

    calls: list[str] = []
    monkeypatch.setattr(stores, "sparql_select", lambda q: calls.append(q) or [])

    assert stores.sparql_describe("https://x/> ?p ?o } #") == []
    assert calls == []
    stores.sparql_describe("https://github.com/a/b")
    assert len(calls) == 1 and "<https://github.com/a/b> ?p ?o" in calls[0]


def test_scope_graphs_drop_unsafe_iris() -> None:
    from open_pulse.gui.hub.knowledge import stores

    token = stores._scope_graphs.set(())
    try:
        stores.set_scope_graphs(["https://g/ok", "https://g/a>b", "https://g/a\\b"])
        assert stores.get_scope_graphs() == ("https://g/ok",)
    finally:
        stores._scope_graphs.reset(token)


def test_facets_in_clause_drops_unsafe_iris_and_escapes_literals() -> None:
    from open_pulse.gui.hub.knowledge import facets

    clause = facets._in_clause(["https://ok/a", "https://bad/> } #"], True)
    assert clause == "<https://ok/a>"
    assert facets._in_clause(['MIT" ) } #'], False) == '"MIT\\" ) } #"'


def test_label_query_drops_unsafe_aliases() -> None:
    from open_pulse.gui.hub.knowledge.resolvers import base

    q = base.sparql_label_query("https://x/a> ?p ?o } #")
    assert "?p ?o } #" not in q
    assert "<https://github.com/a/b>" in base.sparql_label_query(
        "https://github.com/a/b"
    )


def test_repo_contributions_skips_unsafe_repo_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from open_pulse.gui.hub.knowledge import identity, stores

    calls: list[str] = []
    monkeypatch.setattr(stores, "sparql_select", lambda q: calls.append(q) or [])
    assert identity._repo_contributions("https://x/a> } #") == {}
    assert calls == []


# ── parse_ref ────────────────────────────────────────────────────────────


def test_parse_ref_still_parses_plain_refs() -> None:
    from open_pulse.gui.hub.knowledge.normalize import parse_ref

    ref = parse_ref("https://www.github.com/sdsc-ordes/gimie/")
    assert ref.canonical_url == "https://github.com/sdsc-ordes/gimie"
    assert parse_ref("doi.org/10.1000%2Fxyz").canonical_url == (
        "https://doi.org/10.1000/xyz"
    )


@pytest.mark.parametrize(
    "raw",
    [
        "github.com/a/b> ?p ?o } #",
        "github.com/a/b%3E%20%3Fp",
        "github.com/a/%22b",
        "github.com/a/b%0Ac",
        "github.com/a/b c",
        "github.com/a/{b}",
        "github.com/a/b%5Cc",
        "github.com/a/b|c",
        "github.com/a/b^c",
        "github.com/a/b`c",
        "github.com/a/b%00",
    ],
)
def test_parse_ref_rejects_unsafe_refs(raw: str) -> None:
    from open_pulse.gui.hub.knowledge.normalize import parse_ref

    ref = parse_ref(raw)
    assert (ref.host, ref.path, ref.canonical_url) == ("", "", "")


# ── Server-side fetch guard ──────────────────────────────────────────────


@pytest.mark.parametrize(
    "addr",
    [
        "127.0.0.1",
        "10.0.0.5",
        "172.17.0.1",
        "192.168.1.1",
        "169.254.169.254",
        "100.64.0.1",
        "0.0.0.0",
        "224.0.0.1",
        "240.0.0.1",
        "::1",
        "::",
        "fe80::1",
        "fe80::1%eth0",
        "fc00::1",
        "::ffff:127.0.0.1",
        "::ffff:10.0.0.1",
        "not-an-ip",
        "",
    ],
)
def test_is_public_ip_refuses_internal_addresses(addr: str) -> None:
    from open_pulse.gui.hub.knowledge.resolvers import base

    assert base._is_public_ip(addr) is False


@pytest.mark.parametrize("addr", ["93.184.216.34", "8.8.8.8", "2606:4700::1111"])
def test_is_public_ip_accepts_global_addresses(addr: str) -> None:
    from open_pulse.gui.hub.knowledge.resolvers import base

    assert base._is_public_ip(addr) is True


def _fake_dns(monkeypatch: pytest.MonkeyPatch, table: dict[str, list[str]]) -> None:
    def _getaddrinfo(host: str, port: Any, *a: Any, **kw: Any) -> list[tuple]:
        if host not in table:
            raise socket.gaierror("unknown host")
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port or 0))
            for ip in table[host]
        ]

    monkeypatch.setattr(socket, "getaddrinfo", _getaddrinfo)


def test_is_public_http_url(monkeypatch: pytest.MonkeyPatch) -> None:
    from open_pulse.gui.hub.knowledge.resolvers import base

    _fake_dns(
        monkeypatch,
        {
            "example.org": ["93.184.216.34"],
            "internal.example": ["10.1.2.3"],
            "mixed.example": ["93.184.216.34", "127.0.0.1"],
            "127.0.0.1": ["127.0.0.1"],
            "neo4j": ["172.18.0.4"],
        },
    )
    assert base._is_public_http_url("https://example.org/page")
    assert not base._is_public_http_url("http://internal.example/")
    # One private address among several is enough to refuse.
    assert not base._is_public_http_url("http://mixed.example/")
    assert not base._is_public_http_url("http://127.0.0.1:7474/")
    assert not base._is_public_http_url("http://neo4j:7474/")
    assert not base._is_public_http_url("http://does-not-resolve.example/")
    # Only http(s).
    assert not base._is_public_http_url("file:///etc/passwd")
    assert not base._is_public_http_url("ftp://example.org/x")
    assert not base._is_public_http_url("gopher://example.org/")
    assert not base._is_public_http_url("https:///nohost")
    assert not base._is_public_http_url("http://example.org:notaport/")


def test_page_title_never_opens_private_urls(monkeypatch: pytest.MonkeyPatch) -> None:
    from open_pulse.gui.hub.knowledge.resolvers import base

    _fake_dns(monkeypatch, {"internal.example": ["10.1.2.3"]})

    def _boom() -> Any:
        raise AssertionError("opener must not be built for a private URL")

    monkeypatch.setattr(base, "_page_title_opener", _boom)
    monkeypatch.setattr(base, "_PAGE_TITLES", type(base._PAGE_TITLES)())
    assert base._page_title("http://internal.example/admin") == ""
    assert base._page_title("file:///etc/passwd") == ""


def test_redirect_to_private_address_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import urllib.error
    import urllib.request

    from open_pulse.gui.hub.knowledge.resolvers import base

    _fake_dns(monkeypatch, {"example.org": ["93.184.216.34"]})
    handler = base._PublicRedirectHandler()
    req = urllib.request.Request("https://example.org/")
    with pytest.raises(urllib.error.URLError):
        handler.redirect_request(
            req, None, 302, "Found", {}, "http://169.254.169.254/latest/meta-data/"
        )
    with pytest.raises(urllib.error.URLError):
        handler.redirect_request(req, None, 302, "Found", {}, "file:///etc/passwd")
    assert (
        handler.redirect_request(
            req, None, 302, "Found", {}, "https://example.org/next"
        )
        is not None
    )


def test_page_title_cache_is_bounded_and_failures_expire(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from open_pulse.gui.hub.knowledge.resolvers import base

    monkeypatch.setattr(base, "_PAGE_TITLES", type(base._PAGE_TITLES)())
    monkeypatch.setattr(base, "_PAGE_TITLES_MAX", 8)
    monkeypatch.setattr(base, "_is_public_http_url", lambda url: False)
    clock = [1000.0]
    monkeypatch.setattr(base.time, "monotonic", lambda: clock[0])

    for i in range(50):
        base._page_title(f"http://h{i}.example/")
    assert len(base._PAGE_TITLES) == 8

    # A failure is retried once its short TTL has passed.
    checks: list[str] = []

    def _check(url: str) -> bool:
        checks.append(url)
        return False

    monkeypatch.setattr(base, "_is_public_http_url", _check)
    base._page_title("http://h49.example/")
    assert checks == []  # still cached
    clock[0] += base._PAGE_TITLE_FAIL_TTL + 1
    base._page_title("http://h49.example/")
    assert checks == ["http://h49.example/"]


# ── Panel cache scope ────────────────────────────────────────────────────


def test_cached_panel_is_keyed_by_token_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    from open_pulse.gui.hub.knowledge import qdrant, stores
    from open_pulse.gui.hub.knowledge.ttl_cache import TTLCache

    monkeypatch.setattr(qdrant, "_PANEL_CACHE", TTLCache(ttl=300.0))
    url = "https://github.com/a/b"
    token = stores._scope_graphs.set(())
    try:
        assert qdrant.cached_panel("p", url, lambda: "admin-view") == "admin-view"
        # Same scope → cache hit.
        assert qdrant.cached_panel("p", url, lambda: "recomputed") == "admin-view"

        stores.set_scope_graphs(["https://g/one"])
        assert qdrant.cached_panel("p", url, lambda: "scoped-one") == "scoped-one"
        stores.set_scope_graphs(["https://g/two"])
        assert qdrant.cached_panel("p", url, lambda: "scoped-two") == "scoped-two"
        stores.set_scope_graphs(["https://g/one"])
        assert qdrant.cached_panel("p", url, lambda: "again") == "scoped-one"

        stores.set_scope_graphs(None)
        assert qdrant.cached_panel("p", url, lambda: "again") == "admin-view"
    finally:
        stores._scope_graphs.reset(token)


# ── owner/repo validation + Cypher parameterisation ──────────────────────

_BAD_FULLS = [
    "own'er/repo",
    "owner/re'po",
    "owner/repo'}) DETACH DELETE r //",
    'owner/re"po',
    "owner/re po",
    "owner/re\npo",
    "owner/re\\po",
    "owner/re{po}",
    "owner/repo/extra",
    "owner/..",
    "../repo",
    "owner/",
    "/repo",
    "owner",
    "",
]


@pytest.mark.parametrize("full", _BAD_FULLS)
def test_is_valid_repo_full_rejects(full: str) -> None:
    from open_pulse.gui.hub.chaoss import metrics

    assert not metrics.is_valid_repo_full(full)


@pytest.mark.parametrize(
    "full", ["sdsc-ordes/gimie", "EPFL_ENAC/a.b-c_d", "0x/1", "o/.github"]
)
def test_is_valid_repo_full_accepts(full: str) -> None:
    from open_pulse.gui.hub.chaoss import metrics

    assert metrics.is_valid_repo_full(full)


def test_every_metric_refuses_a_malicious_repo(monkeypatch: pytest.MonkeyPatch) -> None:
    """The guard wraps ``MetricSpec.compute`` itself, so callers outside the
    CHAOSS routes (hub panel, AI tool) are covered too — and no store is
    touched."""
    from open_pulse.gui.hub.chaoss import metrics
    from open_pulse.gui.hub.knowledge import stores

    def _boom(*a: Any, **kw: Any) -> Any:
        raise AssertionError("store reached with an invalid repo")

    monkeypatch.setattr(stores, "neo4j_run", _boom)
    monkeypatch.setattr(stores, "sparql_select", _boom)
    bad = "owner/repo'}) DETACH DELETE r //"
    assert metrics.REGISTRY
    for spec in metrics.REGISTRY:
        with pytest.raises(ValueError, match="invalid repository"):
            spec.compute(bad, f"https://github.com/{bad}", 365)


def test_metric_sources_introspection_survives_the_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from open_pulse.gui.hub.chaoss import metrics

    monkeypatch.setattr(metrics, "_metric_sources_cache", None)
    sources = metrics.metric_sources()
    assert "Neo4j" in sources["contributors"]
    assert "SPARQL" in sources["contributors"]


def test_neo4j_repo_run_binds_repo_as_parameter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from open_pulse.gui.hub.chaoss import metrics
    from open_pulse.gui.hub.knowledge import stores

    seen: list[tuple[str, dict[str, Any] | None]] = []

    def _run(cypher: str, params: dict[str, Any] | None = None) -> list[dict]:
        seen.append((cypher, params))
        return [{"n": 1}]

    monkeypatch.setattr(stores, "neo4j_run", _run)
    url = "https://github.com/sdsc-ordes/gimie"
    display = f"MATCH (r:Repo {{full_name: {metrics._cypher_str(url)}}}) RETURN r"
    # The trace text stays a readable, copy-pasteable query …
    assert display == f"MATCH (r:Repo {{full_name: '{url}'}}) RETURN r"

    assert metrics._neo4j_repo_run(display, "sdsc-ordes/gimie") == [{"n": 1}]
    # … but what reaches Neo4j carries the value only as a parameter.
    assert seen == [("MATCH (r:Repo {full_name: $repo}) RETURN r", {"repo": url})]

    with pytest.raises(ValueError):
        metrics._neo4j_repo_run(display, "x'/y")
    with pytest.raises(ValueError):
        metrics._neo4j_repo_run("MATCH (n) DETACH DELETE n", "sdsc-ordes/gimie")
    assert len(seen) == 1


def test_metric_queries_are_parameterised_and_traces_readable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """End-to-end over a Neo4j + SPARQL metric: the executed Cypher uses
    ``$repo``, the SPARQL carries an escaped literal, and the user-facing
    trace keeps the literal query text."""
    from open_pulse.gui.hub.chaoss import metrics
    from open_pulse.gui.hub.knowledge import stores

    cyphers: list[tuple[str, dict[str, Any] | None]] = []
    sparqls: list[str] = []
    monkeypatch.setattr(
        stores, "neo4j_run", lambda c, p=None: cyphers.append((c, p)) or []
    )
    monkeypatch.setattr(stores, "sparql_select", lambda q: sparqls.append(q) or [])

    full = "sdsc-ordes/gimie"
    url = f"https://github.com/{full}"
    result = metrics.spec_for("technical_fork").compute(full, url, 365)

    assert cyphers and all(url not in c and "$repo" in c for c, _ in cyphers)
    assert all(p == {"repo": url} for _, p in cyphers)
    assert sparqls and all(
        f'pulse:githubRepositoryHandle "{full}"' in q for q in sparqls
    )
    cypher_traces = [t for t in result.queries if t.engine == "cypher"]
    assert cypher_traces and all(
        f"{{full_name: '{url}'}}" in t.query for t in cypher_traces
    )


def test_projects_to_full_rejects_unsafe_handles() -> None:
    from open_pulse.gui.hub.chaoss import projects

    assert projects._to_full("https://github.com/a/b.git") == "a/b"
    assert projects._to_full("git@github.com:a/b") == "a/b"
    assert projects._to_full("https://github.com/a/b'}) DETACH DELETE r //") is None
    assert projects._to_full("https://github.com/a/b/tree/main") is None
    assert projects._to_full('https://github.com/a/b" . ?s ?p ?o') is None


# ── neo4j_run runs read-only ─────────────────────────────────────────────


def test_neo4j_run_uses_a_read_transaction(monkeypatch: pytest.MonkeyPatch) -> None:
    neo4j = pytest.importorskip("neo4j")
    from types import SimpleNamespace

    from open_pulse.gui.hub.knowledge import stores

    events: list[Any] = []

    class _Tx:
        def run(self, cypher: str, params: dict[str, Any]) -> list[dict]:
            events.append(("tx.run", cypher, params))
            return [{"n": 1}]

    class _Session:
        def __enter__(self) -> Self:
            return self

        def __exit__(self, *a: object) -> None:
            return None

        def run(self, *a: Any, **kw: Any) -> Any:
            raise AssertionError("auto-commit session.run must not be used")

        def execute_write(self, *a: Any, **kw: Any) -> Any:
            raise AssertionError("neo4j_run must never open a write transaction")

        def execute_read(self, fn: Any) -> Any:
            events.append(("timeout", getattr(fn, "timeout", None)))
            return fn(_Tx())

    class _Driver:
        def session(self, **kw: Any) -> _Session:
            events.append(("session", kw))
            return _Session()

        def close(self) -> None:
            events.append(("close",))

    monkeypatch.setattr(
        neo4j.GraphDatabase, "driver", staticmethod(lambda *a, **kw: _Driver())
    )
    monkeypatch.setattr(
        stores,
        "get_settings",
        lambda: SimpleNamespace(
            neo4j_url="bolt://unused:7687", neo4j_user="", neo4j_password=""
        ),
    )

    rows = stores.neo4j_run("MATCH (n {x: $x}) RETURN 1 AS n", {"x": "v"})
    assert rows == [{"n": 1}]
    assert ("session", {"default_access_mode": neo4j.READ_ACCESS}) in events
    assert ("timeout", stores._NEO4J_QUERY_TIMEOUT) in events
    assert ("tx.run", "MATCH (n {x: $x}) RETURN 1 AS n", {"x": "v"}) in events
    assert events[-1] == ("close",)


# ── Route boundary ───────────────────────────────────────────────────────


@pytest.fixture()
def chaoss_client(monkeypatch: pytest.MonkeyPatch) -> Any:
    pytest.importorskip("jinja2")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from open_pulse.gui.hub.auth import maybe_require_auth
    from open_pulse.gui.hub.chaoss import metrics, routes
    from open_pulse.gui.hub.knowledge import stores

    def _boom(*a: Any, **kw: Any) -> Any:
        raise AssertionError("store reached from a request with a bad repo")

    monkeypatch.setattr(stores, "neo4j_run", _boom)
    monkeypatch.setattr(stores, "sparql_select", _boom)
    for spec in metrics.REGISTRY:
        monkeypatch.setattr(spec, "compute", _boom)

    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[maybe_require_auth] = lambda: None
    return TestClient(app, raise_server_exceptions=True)


@pytest.mark.parametrize(
    ("owner", "repo"),
    [
        ("own%27er", "repo"),
        ("owner", "repo%27%7D)%20DETACH%20DELETE%20r%20%2F%2F"),
        ("owner", "re%22po"),
        ("owner", "re%20po"),
        ("owner", "re%5Cpo"),
        ("owner", "re%0Apo"),
        ("ow%7Bn%7Der", "repo"),
    ],
)
def test_routes_reject_malicious_owner_repo(
    chaoss_client: Any, owner: str, repo: str
) -> None:
    api = f"/api/v1/metrics/chaoss/repositories/github.com/{owner}/{repo}/metrics"
    paths = [
        f"/chaoss/github.com/{owner}/{repo}",
        f"/api/chaoss/github.com/{owner}/{repo}/contributors",
        api,
        f"{api}/contributors",
    ]
    for path in paths:
        resp = chaoss_client.get(path)
        assert resp.status_code == 404, (path, resp.status_code)
