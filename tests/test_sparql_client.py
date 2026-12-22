"""The hub's single SPARQL client (``knowledge/sparql.py``) and its callers.

Covers the client itself — request building, result parsing, error
classification, sync/async parity — and, for every code path that used to
carry its own copy of that logic, that it still puts an equivalent request on
the wire (URL, ``Accept``, Basic credentials, named-graph scope, timeout) and
still reports results and failures the way it did.

Nothing here talks to a real store: ``httpx`` is given a ``MockTransport``,
so the assertions are made on the actual outgoing ``httpx.Request``.
"""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

httpx = pytest.importorskip("httpx")
pytest.importorskip("fastapi")

ADMIN_PW = "admin-pw-for-tests"
READER_PW = "reader-pw-for-tests"
SPARQL_USER = "sparql-user"
SPARQL_PW = "sparql-pw-for-tests"
SPARQL_URL = "http://sparql.test:7878"
QUERY_URL = SPARQL_URL + "/query"
ACCEPT = "application/sparql-results+json"
G1 = "https://example.org/graph/one"
G2 = "https://example.org/graph/two"
Q = "SELECT ?s WHERE { ?s ?p ?o }"

XSD = "http://www.w3.org/2001/XMLSchema#"
DOC = {
    "head": {"vars": ["s", "n", "x", "label", "b", "missing"]},
    "results": {
        "bindings": [
            {
                "s": {"type": "uri", "value": "https://example.org/a"},
                "n": {"type": "literal", "value": "42", "datatype": XSD + "integer"},
                "x": {"type": "literal", "value": "1.5", "datatype": XSD + "decimal"},
                "label": {"type": "literal", "value": "chat", "xml:lang": "fr"},
                "b": {"type": "bnode", "value": "b0"},
            },
            {
                "s": {"type": "uri", "value": "https://example.org/b"},
                "n": {"type": "literal", "value": "n/a", "datatype": XSD + "integer"},
                "x": {"type": "literal", "value": "2", "datatype": XSD + "string"},
            },
        ]
    },
}
EMPTY = {"head": {"vars": ["s"]}, "results": {"bindings": []}}


@pytest.fixture(autouse=True)
def _hub_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    # The hub modules read settings at import time and refuse to load
    # without HUB_AUTH — set it before the lazy imports below.
    monkeypatch.setenv("HUB_AUTH", "test-only-password")


@pytest.fixture()
def sparql() -> Any:
    from open_pulse.gui.hub.knowledge import sparql as mod

    return mod


# ── fake transport ────────────────────────────────────────────────────────


class Wire:
    """Records every outgoing request and answers with ``reply``."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.reply: Any = lambda request: httpx.Response(200, json=EMPTY)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.reply(request)

    # What the next request should meet.
    def answer(self, status: int = 200, *, json: Any = None, text: str = "") -> None:
        if json is not None:
            self.reply = lambda request: httpx.Response(status, json=json)
        else:
            self.reply = lambda request: httpx.Response(status, text=text)

    def fail(self, exc: Exception) -> None:
        def _raise(request: httpx.Request) -> httpx.Response:
            raise exc

        self.reply = _raise

    # The last request, as the things a SPARQL endpoint would look at.
    @property
    def last(self) -> dict[str, Any]:
        return self.describe(self.requests[-1])

    @staticmethod
    def describe(request: httpx.Request) -> dict[str, Any]:
        params: dict[str, list[str]] = {}
        for key, value in request.url.params.multi_items():
            params.setdefault(key, []).append(value)
        authz = request.headers.get("authorization")
        auth = None
        if authz:
            user, _, password = (
                base64.b64decode(authz.split(" ", 1)[1]).decode().partition(":")
            )
            auth = (user, password)
        return {
            "method": request.method,
            "url": str(request.url.copy_with(query=None)),
            "params": params,
            "accept": request.headers.get("accept"),
            "auth": auth,
            "timeout": request.extensions["timeout"]["read"],
        }


@pytest.fixture()
def wire(monkeypatch: pytest.MonkeyPatch) -> Wire:
    """Route ``httpx.get`` and every ``httpx.AsyncClient`` into a :class:`Wire`.

    ``httpx`` is one shared module object, so this covers the client module
    and every route module at once."""
    w = Wire()
    real_client, real_async = httpx.Client, httpx.AsyncClient

    def fake_get(url: str, *, timeout: Any = 5.0, **kw: Any) -> httpx.Response:
        transport = httpx.MockTransport(w.handler)
        with real_client(transport=transport, timeout=timeout) as c:
            return c.get(url, **kw)

    class FakeAsyncClient(real_async):
        def __init__(self, *a: Any, **kw: Any) -> None:
            kw.pop("verify", None)
            kw["transport"] = httpx.MockTransport(w.handler)
            super().__init__(*a, **kw)

    monkeypatch.setattr(httpx, "get", fake_get)
    monkeypatch.setattr(httpx, "AsyncClient", FakeAsyncClient)
    return w


def _request(sparql: Any, **over: Any) -> Any:
    kw: dict[str, Any] = {"graphs": (), "auth": None, "timeout": 7.0}
    kw.update(over)
    return sparql.build_request(SPARQL_URL, Q, **kw)


def _run(sparql: Any, mode: str, req: Any) -> dict[str, Any]:
    """Send ``req`` through the sync entry point, the async one with its own
    client, or the async one on a caller-supplied client."""
    if mode == "sync":
        return sparql.run(req)
    if mode == "async":
        return asyncio.run(sparql.arun(req))

    async def _shared() -> dict[str, Any]:
        async with httpx.AsyncClient() as client:
            return await sparql.arun(req, client=client)

    return asyncio.run(_shared())


MODES = ["sync", "async", "async-shared-client"]


# ── 1. request building ───────────────────────────────────────────────────


@pytest.mark.parametrize(
    "endpoint",
    [SPARQL_URL, SPARQL_URL + "/", QUERY_URL, QUERY_URL + "/"],
)
def test_query_url_accepts_base_or_full_path(sparql: Any, endpoint: str) -> None:
    assert sparql.query_url(endpoint) == QUERY_URL
    req = sparql.build_request(endpoint, Q, graphs=(), auth=None, timeout=1.0)
    assert req.url == QUERY_URL


def test_unscoped_request_carries_only_the_query(sparql: Any) -> None:
    req = _request(sparql)
    assert req.params == {"query": Q}
    assert req.headers == {"Accept": ACCEPT}
    assert req.auth is None and req.timeout == 7.0 and req.graphs == ()
    assert _request(sparql, graphs=None).params == {"query": Q}
    assert _request(sparql, graphs=["", ""]).params == {"query": Q}


def test_scoped_request_restricts_default_and_named_graphs(sparql: Any) -> None:
    req = _request(sparql, graphs=[G1, "", G2])
    assert req.graphs == (G1, G2)
    assert req.params == {
        "query": Q,
        "default-graph-uri": [G1, G2],
        "named-graph-uri": [G1, G2],
    }
    assert sparql.scope_params(()) == {} and sparql.scope_params(None) == {}
    assert sparql.scope_params((G1,)) == {
        "default-graph-uri": [G1],
        "named-graph-uri": [G1],
    }


def test_graphs_and_timeout_must_be_stated(sparql: Any) -> None:
    """No default for the graph ceiling: a call site cannot drop a scoped
    reader's restriction by forgetting an argument."""
    with pytest.raises(TypeError):
        sparql.build_request(SPARQL_URL, Q, auth=None, timeout=1.0)
    with pytest.raises(TypeError):
        sparql.build_request(SPARQL_URL, Q, graphs=(), auth=None)


def test_store_auth_from_settings(sparql: Any) -> None:
    def s(user: str, pw: str) -> SimpleNamespace:
        return SimpleNamespace(sparql_user=user, sparql_password=pw)

    assert sparql.store_auth(s("u", "p")) == ("u", "p")
    assert sparql.store_auth(s("u", "")) is None
    assert sparql.store_auth(s("", "p")) is None
    assert sparql.store_auth(s("", "")) is None
    # ``stores.sparql_select`` sends credentials when either half is set.
    assert sparql.store_auth(s("u", ""), require_both=False) == ("u", "")
    assert sparql.store_auth(s("", "p"), require_both=False) == ("", "p")
    assert sparql.store_auth(s("", ""), require_both=False) is None


def test_guard_raw_query_refuses_federation_only_when_scoped(sparql: Any) -> None:
    escapes = [
        "SELECT * { SERVICE <http://x/> { ?s ?p ?o } }",
        "SELECT * { service <http://x/> { ?s ?p ?o } }",
        "SELECT * { SERVIC\\u0045 <http://x/> { ?s ?p ?o } }",
    ]
    for query in escapes:
        assert sparql.guard_raw_query(query, ()) == ()
        assert sparql.guard_raw_query(query, None) == ()
        with pytest.raises(ValueError, match="SERVICE"):
            sparql.guard_raw_query(query, (G1,))
        with pytest.raises(ValueError, match="SERVICE"):
            sparql.raw_query_scope_params(query, [G1])
    assert sparql.guard_raw_query(Q, [G1, "", G2]) == (G1, G2)
    assert sparql.raw_query_scope_params(Q, [G1]) == sparql.scope_params([G1])
    assert sparql.raw_query_scope_params(Q, ()) == {}


@pytest.mark.parametrize("mode", MODES)
def test_request_on_the_wire(sparql: Any, wire: Wire, mode: str) -> None:
    req = _request(sparql, graphs=(G1, G2), auth=("u", "p w"), timeout=3.5)
    assert _run(sparql, mode, req) == EMPTY
    assert wire.last == {
        "method": "GET",
        "url": QUERY_URL,
        "params": {
            "query": [Q],
            "default-graph-uri": [G1, G2],
            "named-graph-uri": [G1, G2],
        },
        "accept": ACCEPT,
        "auth": ("u", "p w"),
        "timeout": 3.5,
    }
    _run(sparql, mode, _request(sparql))
    assert wire.last["params"] == {"query": [Q]}
    assert wire.last["auth"] is None and wire.last["timeout"] == 7.0


# ── 2. result parsing ─────────────────────────────────────────────────────


def test_head_vars_and_bindings(sparql: Any) -> None:
    assert sparql.head_vars(DOC) == ["s", "n", "x", "label", "b", "missing"]
    assert sparql.bindings(DOC) == DOC["results"]["bindings"]
    # ASK / empty / degenerate documents.
    for doc in ({}, {"head": {}, "boolean": True}, {"head": None, "results": None}):
        assert sparql.head_vars(doc) == [] and sparql.bindings(doc) == []
        assert sparql.rows(doc) == [] and sparql.records(doc) == []


def test_cell_value(sparql: Any) -> None:
    cv = sparql.cell_value
    assert cv(None) is None and cv({}) is None  # unbound variable
    assert cv({"type": "uri", "value": "https://e/x"}) == "https://e/x"
    assert cv({"type": "bnode", "value": "b0"}, typed=True) == "b0"
    assert cv({"type": "literal", "value": "chat", "xml:lang": "fr"}) == "chat"
    integer = {"type": "literal", "value": "42", "datatype": XSD + "integer"}
    assert cv(integer) == "42" and cv(integer, typed=True) == 42
    for name in ("int", "long", "nonNegativeInteger"):
        assert cv({"value": "7", "datatype": XSD + name}, typed=True) == 7
    for name in ("decimal", "double", "float"):
        assert cv({"value": "1.5", "datatype": XSD + name}, typed=True) == 1.5
    # Malformed numerics and other datatypes stay strings.
    assert cv({"value": "n/a", "datatype": XSD + "integer"}, typed=True) == "n/a"
    assert cv({"value": "x", "datatype": XSD + "double"}, typed=True) == "x"
    assert cv({"value": "2024-01-01", "datatype": XSD + "date"}, typed=True) == (
        "2024-01-01"
    )
    assert cv({"value": "true", "datatype": XSD + "boolean"}, typed=True) == "true"


def test_rows_and_records(sparql: Any) -> None:
    assert sparql.rows(DOC) == [
        ["https://example.org/a", "42", "1.5", "chat", "b0", None],
        ["https://example.org/b", "n/a", "2", None, None, None],
    ]
    assert sparql.rows(DOC, typed=True) == [
        ["https://example.org/a", 42, 1.5, "chat", "b0", None],
        ["https://example.org/b", "n/a", "2", None, None, None],
    ]
    assert sparql.records(DOC)[0] == {
        "s": "https://example.org/a",
        "n": "42",
        "x": "1.5",
        "label": "chat",
        "b": "b0",
        "missing": None,
    }
    assert sparql.records(DOC, typed=True)[1] == {
        "s": "https://example.org/b",
        "n": "n/a",
        "x": "2",
        "label": None,
        "b": None,
        "missing": None,
    }


# ── 3. error classification, 4. sync / async parity ───────────────────────

FAILURES: list[tuple[str, Any, str, int | None, str]] = [
    # (id, how the upstream fails, kind, status, reason)
    ("timeout", httpx.ReadTimeout("timed out"), "timeout", None, "timeout"),
    ("connect-timeout", httpx.ConnectTimeout("slow"), "timeout", None, "timeout"),
    ("refused", httpx.ConnectError("refused"), "connection", None, "unreachable"),
    ("reset", httpx.ReadError("reset"), "connection", None, "unreachable"),
    (
        "redirects",
        httpx.TooManyRedirects("loop"),
        "request",
        None,
        "error (TooManyRedirects)",
    ),
    ("http-400", (400, "bad query " + "x" * 400), "http", 400, "HTTP 400"),
    ("http-401", (401, "auth required"), "http", 401, "HTTP 401"),
    ("http-404", (404, ""), "http", 404, "HTTP 404"),
    ("http-500", (500, "boom"), "http", 500, "HTTP 500"),
    ("http-503", (503, "unavailable"), "http", 503, "HTTP 503"),
    (
        "not-json",
        (200, "<html>nope</html>"),
        "invalid_response",
        None,
        "invalid response",
    ),
    ("empty-body", (200, ""), "invalid_response", None, "invalid response"),
    ("json-array", (200, "[1, 2]"), "invalid_response", None, "invalid response"),
]


def _arrange(wire: Wire, how: Any) -> None:
    if isinstance(how, Exception):
        wire.fail(how)
    else:
        wire.answer(how[0], text=how[1])


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    ("how", "kind", "status", "reason"),
    [f[1:] for f in FAILURES],
    ids=[f[0] for f in FAILURES],
)
def test_error_classification(
    sparql: Any,
    wire: Wire,
    mode: str,
    how: Any,
    kind: str,
    status: int | None,
    reason: str,
) -> None:
    _arrange(wire, how)
    with pytest.raises(sparql.SparqlError) as err:
        _run(sparql, mode, _request(sparql))
    exc = err.value
    assert (exc.kind, exc.status, exc.reason) == (kind, status, reason)
    if isinstance(how, Exception):
        # The transport exception is kept, for callers that re-raise it.
        assert exc.__cause__ is how and str(exc) == str(how)
        with pytest.raises(type(how)):
            exc.reraise_cause()
    elif kind == "http":
        assert exc.body == how[1]  # untruncated: each caller picks its own cap
        assert str(exc) == f"HTTP {status}: {how[1][:200]}"
        exc.reraise_cause()  # nothing to re-raise
    elif how[1] != "[1, 2]":
        assert isinstance(exc.__cause__, ValueError)


@pytest.mark.parametrize(
    "how",
    [(200, None), *[f[1] for f in FAILURES]],
    ids=["ok", *[f[0] for f in FAILURES]],
)
def test_sync_and_async_agree(sparql: Any, wire: Wire, how: Any) -> None:
    """Same request on the wire and same outcome, whichever entry point."""
    outcomes = []
    for mode in MODES:
        if how == (200, None):
            wire.answer(json=DOC)
        else:
            _arrange(wire, how)
        req = _request(sparql, graphs=(G1,), auth=("u", "p"), timeout=4.0)
        try:
            outcome: Any = ("ok", _run(sparql, mode, req))
        except sparql.SparqlError as exc:
            outcome = ("error", exc.kind, exc.status, exc.body, exc.reason, str(exc))
        outcomes.append((wire.last, outcome))
    assert outcomes[0] == outcomes[1] == outcomes[2]
    assert len(wire.requests) == 3


# ── 5. callers: knowledge.stores ──────────────────────────────────────────


@pytest.fixture()
def stores(monkeypatch: pytest.MonkeyPatch) -> Any:
    from open_pulse.gui.hub.knowledge import stores as mod

    settings = SimpleNamespace(
        sparql_url=SPARQL_URL, sparql_user=SPARQL_USER, sparql_password=SPARQL_PW
    )
    monkeypatch.setattr(mod, "get_settings", lambda: settings)
    mod.settings_for_test = settings
    token = mod._scope_graphs.set(())
    active = mod._active_graphs.set(())
    yield mod
    mod._scope_graphs.reset(token)
    mod._active_graphs.reset(active)
    del mod.settings_for_test


def test_stores_select_request_and_rows(stores: Any, wire: Wire) -> None:
    wire.answer(json=DOC)
    assert stores.sparql_select(Q) == DOC["results"]["bindings"]
    assert wire.last == {
        "method": "GET",
        "url": QUERY_URL,
        "params": {"query": [Q]},
        "accept": ACCEPT,
        "auth": (SPARQL_USER, SPARQL_PW),
        "timeout": 6.0,
    }
    # Credentials go out when either half is configured; none when neither.
    stores.settings_for_test.sparql_password = ""
    stores.sparql_select(Q)
    assert wire.last["auth"] == (SPARQL_USER, "")
    stores.settings_for_test.sparql_user = ""
    stores.sparql_select(Q)
    assert wire.last["auth"] is None
    stores.settings_for_test.sparql_url = QUERY_URL + "/"
    stores.sparql_select(Q)
    assert wire.last["url"] == QUERY_URL


def test_stores_select_applies_the_scope_contextvar(stores: Any, wire: Wire) -> None:
    stores.set_scope_graphs([G1, G2, "https://bad/a>b"])
    stores.sparql_select(Q)
    assert wire.last["params"] == {
        "query": [Q],
        "default-graph-uri": [G1, G2],
        "named-graph-uri": [G1, G2],
    }
    # …on the describe path too, and independently of the picker pin.
    stores.sparql_describe("https://example.org/a", scoped=False)
    assert wire.last["params"]["default-graph-uri"] == [G1, G2]
    assert wire.last["params"]["named-graph-uri"] == [G1, G2]
    stores.set_active_graph(G2)
    stores.sparql_describe("https://example.org/a", limit=5)
    assert wire.last["params"]["query"] == [
        f"SELECT ?p ?o WHERE {{ GRAPH <{G2}> {{ <https://example.org/a> ?p ?o }} }} "
        "LIMIT 5"
    ]
    assert wire.last["params"]["named-graph-uri"] == [G1, G2]
    # Threads started with a copy of the context (asyncio.to_thread) keep it.
    asyncio.run(asyncio.to_thread(stores.sparql_select, Q))
    assert wire.last["params"]["default-graph-uri"] == [G1, G2]
    stores.set_scope_graphs(None)
    stores.sparql_select(Q)
    assert wire.last["params"] == {"query": [Q]}
    n = len(wire.requests)
    assert stores.sparql_describe("https://example.org/a> ?p ?o } #") == []
    assert len(wire.requests) == n


@pytest.mark.parametrize(
    ("how", "reason"),
    [
        (httpx.ReadTimeout("timed out"), "timeout"),
        (httpx.ConnectError("refused"), "unreachable"),
        (httpx.TooManyRedirects("loop"), "error (TooManyRedirects)"),
        ((503, "unavailable"), "HTTP 503"),
        ((401, "nope"), "HTTP 401"),
        ((200, "<html>"), "invalid response"),
    ],
)
def test_stores_select_records_failures(
    stores: Any, wire: Wire, how: Any, reason: str
) -> None:
    _arrange(wire, how)
    with stores.track_failures() as failures:
        assert stores.sparql_select(Q) == []
    assert [(f.backend, f.reason) for f in failures] == [("sparql", reason)]
    # No collector open: still swallowed, still an empty result.
    assert stores.sparql_select(Q) == []
    wire.answer(json=EMPTY)
    with stores.track_failures() as failures:
        assert stores.sparql_select(Q) == []
    assert not failures


# ── 6. callers: route modules ─────────────────────────────────────────────


@pytest.fixture()
def hub(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from open_pulse.gui.hub import auth, tokens
    from open_pulse.gui.hub.knowledge import stores
    from open_pulse.gui.hub.routes import ai, ai_tools, databases, projects, stats

    settings = dataclasses.replace(
        auth._SETTINGS,
        auth_token=ADMIN_PW,
        auth_token_reader=READER_PW,
        data_dir=tmp_path / "hub",
        read_only=False,
        public_knowledge=False,
        sparql_url=SPARQL_URL,
        sparql_user=SPARQL_USER,
        sparql_password=SPARQL_PW,
    )
    monkeypatch.setattr(auth, "_SETTINGS", settings)
    monkeypatch.setattr(tokens, "_SETTINGS", settings)
    monkeypatch.setattr(auth, "_SESSIONS", {})
    monkeypatch.setattr(auth, "_FAILURES", {})
    # Only the extractor-graph half of the schema probe is under test here
    # (the crawl-graph half has its own test).
    monkeypatch.setattr(ai, "_SCHEMA_CACHE", {})
    monkeypatch.setattr(ai, "_real_crawl_schema", ai._crawl_schema, raising=False)
    monkeypatch.setattr(ai, "_crawl_schema", lambda scope=(): {})
    monkeypatch.setattr(
        projects,
        "_FACETS_CACHE",
        {"at": 0.0, "data": None, "endpoint": "", "graphs": ()},
    )
    monkeypatch.setattr(stats, "_CACHE", {"at": 0.0, "data": None})
    monkeypatch.setattr(stats, "_SCOPED_CACHE", {})
    monkeypatch.setattr(stats, "list_services", list)
    monkeypatch.setattr(stats, "_duckdb_counts", dict)

    async def _no_counts(*a: Any, **kw: Any) -> dict[str, Any]:
        return {}

    monkeypatch.setattr(stats, "_crawl_counts", _no_counts)
    monkeypatch.setattr(stats, "_opensearch_counts", _no_counts)

    app = FastAPI()
    for module in (databases, projects, ai, stats):
        app.include_router(module.router)

    def _client(password: str) -> TestClient:
        c = TestClient(app)
        c.auth = ("user", password)
        return c

    token = stores._scope_graphs.set(())
    yield SimpleNamespace(
        ai=ai,
        ai_tools=ai_tools,
        databases=databases,
        projects=projects,
        stats=stats,
        stores=stores,
        tokens=tokens,
        client=_client,
        data_dir=settings.data_dir,
        set_settings=lambda **kw: monkeypatch.setattr(
            auth, "_SETTINGS", dataclasses.replace(auth._SETTINGS, **kw)
        ),
    )
    stores._scope_graphs.reset(token)


STORE_AUTH = (SPARQL_USER, SPARQL_PW)
CONSOLES = ["/api/databases/sparql/query", "/api/projects/sparql/query"]


def _console_request(**over: Any) -> dict[str, Any]:
    expected: dict[str, Any] = {
        "method": "GET",
        "url": QUERY_URL,
        "params": {"query": [Q]},
        "accept": ACCEPT,
        "auth": STORE_AUTH,
        "timeout": 30.0,
    }
    expected.update(over)
    return expected


@pytest.mark.parametrize("path", CONSOLES)
def test_console_request(hub: Any, wire: Wire, path: str) -> None:
    for password in (ADMIN_PW, READER_PW, hub.tokens.create_token("full")["token"]):
        r = hub.client(password).post(path, json={"query": Q})
        assert r.status_code == 200, r.text
        assert wire.last == _console_request()

    # A graph-scoped reader token is pinned to its graphs at the endpoint.
    scoped = hub.tokens.create_token("scoped", graphs=[G1, G2])["token"]
    r = hub.client(scoped).post(path, json={"query": Q})
    assert r.status_code == 200, r.text
    assert wire.last == _console_request(
        params={
            "query": [Q],
            "default-graph-uri": [G1, G2],
            "named-graph-uri": [G1, G2],
        }
    )
    n = len(wire.requests)
    r = hub.client(scoped).post(
        path, json={"query": "SELECT * { SERVICE <http://x/> { ?s ?p ?o } }"}
    )
    assert r.status_code == 403 and "SERVICE" in r.json()["detail"]
    assert len(wire.requests) == n

    # Body credentials win over the store's.
    r = hub.client(ADMIN_PW).post(
        path, json={"query": Q, "auth_user": " me ", "auth_password": "mine"}
    )
    assert wire.last == _console_request(auth=("me", "mine"))
    # Both spellings of the configured store are the default endpoint…
    for endpoint in (SPARQL_URL + "/", QUERY_URL):
        hub.client(ADMIN_PW).post(path, json={"query": Q, "endpoint": endpoint})
        assert wire.last == _console_request()
    # …and any other endpoint (admin-only) never receives the store credentials.
    hub.client(ADMIN_PW).post(
        path, json={"query": Q, "endpoint": "http://elsewhere.test/sparql"}
    )
    assert wire.last == _console_request(
        url="http://elsewhere.test/sparql/query", auth=None
    )
    n = len(wire.requests)
    r = hub.client(READER_PW).post(
        path, json={"query": Q, "endpoint": "http://elsewhere.test/sparql"}
    )
    assert r.status_code == 403 and len(wire.requests) == n


def test_databases_console_result_and_errors(hub: Any, wire: Wire) -> None:
    client = hub.client(ADMIN_PW)
    path = CONSOLES[0]
    wire.answer(json=DOC)
    r = client.post(path, json={"query": f"  {Q}  "})
    assert wire.last["params"] == {"query": [Q]}  # stripped
    assert r.json() == {
        "columns": DOC["head"]["vars"],
        "rows": [
            ["https://example.org/a", "42", "1.5", "chat", "b0", None],
            ["https://example.org/b", "n/a", "2", None, None, None],
        ],
        "row_count": 2,
    }
    n = len(wire.requests)
    assert client.post(path, json={"query": "  "}).status_code == 400
    assert len(wire.requests) == n

    wire.answer(503, text="E" * 300)
    r = client.post(path, json={"query": Q})
    assert r.status_code == 502
    assert r.json() == {
        "detail": "SPARQL endpoint returned HTTP 503: " + "E" * 200,
    }
    with sqlite3.connect(hub.data_dir / "app.db") as conn:
        logged = conn.execute(
            "SELECT engine, query, row_count, error FROM query_history ORDER BY id"
        ).fetchall()
    assert logged == [
        ("sparql", Q, 2, None),
        ("sparql", Q, None, "HTTP 503: " + "E" * 200),
    ]

    # Transport failures and non-JSON bodies are not translated (unchanged).
    wire.fail(httpx.ReadTimeout("timed out"))
    with pytest.raises(httpx.ReadTimeout):
        client.post(path, json={"query": Q})
    wire.answer(200, text="<html>")
    with pytest.raises(ValueError):
        client.post(path, json={"query": Q})


def test_projects_console_result_and_errors(hub: Any, wire: Wire) -> None:
    client = hub.client(ADMIN_PW)
    path = CONSOLES[1]
    doc = {
        "head": {"vars": ["repo", "stars"]},
        "results": {
            "bindings": [
                {
                    "repo": {"type": "uri", "value": "https://github.com/b/b"},
                    "stars": {"value": "12", "datatype": XSD + "integer"},
                },
                {"repo": {"type": "uri", "value": "https://github.com/a/a"}},
                {"repo": {"type": "literal", "value": "not-a-url"}},
            ]
        },
    }
    wire.answer(json=doc)
    r = client.post(path, json={})
    from open_pulse.utils.grimoire import applier_client as ac

    assert wire.last["params"] == {"query": [ac.DEFAULT_QUERY]}
    assert r.json() == {
        "count": 2,
        "columns": ["repo", "stars"],
        "rows": [
            ["https://github.com/b/b", 12],
            ["https://github.com/a/a", None],
            ["not-a-url", None],
        ],
        "repos": ["https://github.com/a/a", "https://github.com/b/b"],
        "repo_column": "repo",
        "row_count": 3,
    }
    wire.answer(500, text="E" * 300)
    r = client.post(path, json={"query": Q})
    assert r.status_code == 502
    assert r.json() == {"detail": "SPARQL endpoint returned HTTP 500: " + "E" * 200}
    wire.fail(httpx.ConnectError("refused"))
    with pytest.raises(httpx.ConnectError):
        client.post(path, json={"query": Q})


def test_projects_filter_builder(hub: Any, wire: Wire) -> None:
    client = hub.client(ADMIN_PW)
    path = "/api/projects/build-from-filters"
    wire.answer(json=EMPTY)
    r = client.post(
        path, json={"selections": {"license": ['MIT "x"\\', "https://l/x"]}}
    )
    assert r.status_code == 200, r.text
    assert wire.last == _console_request(params={"query": [r.json()["query"]]})
    assert 'VALUES ?_license_v { "MIT \\"x\\"\\\\" <https://l/x> }' in r.json()["query"]
    hub.client(ADMIN_PW).post(
        path, json={"selections": {}, "endpoint": "http://elsewhere.test/sparql"}
    )
    assert wire.last["url"] == "http://elsewhere.test/sparql/query"
    assert wire.last["auth"] is None

    wire.answer(503, text="E" * 300)
    r = client.post(path, json={"selections": {}})
    assert r.status_code == 502 and r.json() == {"detail": "HTTP 503: " + "E" * 200}
    wire.fail(httpx.ConnectError("connection refused"))
    r = client.post(path, json={"selections": {}})
    assert r.status_code == 502 and r.json() == {"detail": "connection refused"}
    assert hub.client(READER_PW).post(path, json={}).status_code == 403


def test_projects_facets(hub: Any, wire: Wire) -> None:
    from open_pulse.gui.hub.queries import FACETS

    wire.answer(
        json={
            "head": {"vars": ["value", "count"]},
            "results": {
                "bindings": [
                    {
                        "value": {"type": "literal", "value": "Python"},
                        "count": {"value": "3", "datatype": XSD + "integer"},
                    },
                    {"value": {"type": "uri", "value": "https://e/x"}, "count": {}},
                ]
            },
        }
    )
    r = hub.client(READER_PW).get("/api/projects/facets")
    assert r.status_code == 200, r.text
    sent = [Wire.describe(q) for q in wire.requests]
    assert sorted(q["params"]["query"][0] for q in sent) == sorted(
        f.values_query for f in FACETS
    )
    for q in sent:
        assert q == _console_request(params=q["params"])
    facet = r.json()["facets"][0]
    assert facet["values"] == [
        {"value": "Python", "type": "literal", "count": 3},
        {"value": "https://e/x", "type": "uri", "count": 0},
    ]
    # Per-facet failures are reported in place, with the same text as before.
    wire.answer(401, text="auth required")
    r = hub.client(READER_PW).get("/api/projects/facets?refresh=true")
    assert {f["error"] for f in r.json()["facets"]} == {"HTTP 401: auth required"}
    wire.fail(httpx.ReadTimeout("timed out"))
    r = hub.client(READER_PW).get("/api/projects/facets?refresh=true")
    assert {f["error"] for f in r.json()["facets"]} == {"timed out"}


def test_agent_tool(hub: Any, wire: Wire) -> None:
    t = hub.ai_tools
    wire.answer(json=DOC)
    out = t.run_tool("run_sparql", {"query": Q})
    assert wire.last == _console_request(timeout=t.TOOL_TIMEOUT_SECONDS)
    assert t.TOOL_TIMEOUT_SECONDS == 20.0
    assert isinstance(out.pop("elapsed_ms"), int)
    assert out == {
        "engine": "sparql",
        "columns": DOC["head"]["vars"],
        "rows": [
            {
                "s": "https://example.org/a",
                "n": "42",
                "x": "1.5",
                "label": "chat",
                "b": "b0",
                "missing": None,
            },
            {
                "s": "https://example.org/b",
                "n": "n/a",
                "x": "2",
                "label": None,
                "b": None,
                "missing": None,
            },
        ],
        "row_count": 2,
        "truncated": False,
    }

    t.run_tool("run_sparql", {"query": Q}, scope_graphs=(G1, G2))
    assert wire.last["params"] == {
        "query": [Q],
        "default-graph-uri": [G1, G2],
        "named-graph-uri": [G1, G2],
    }

    # Row cap + flag.
    many = [
        {"s": {"type": "uri", "value": f"https://e/{i}"}}
        for i in range(t.TOOL_ROW_CAP + 5)
    ]
    wire.answer(json={"head": {"vars": ["s"]}, "results": {"bindings": many}})
    out = t.run_tool("run_sparql", {"query": Q})
    assert out["row_count"] == len(out["rows"]) == t.TOOL_ROW_CAP and out["truncated"]

    # Empty SELECT keeps its columns; ASK and other documents pass through.
    wire.answer(json=EMPTY)
    out = t.run_tool("run_sparql", {"query": Q})
    assert (out["columns"], out["rows"], out["truncated"]) == (["s"], [], False)
    wire.answer(json={"head": {}, "boolean": True})
    out = t.run_tool("run_sparql", {"query": "ASK { ?s ?p ?o }"})
    assert out["ask"] is True and "rows" not in out
    wire.answer(json={"something": "else"})
    out = t.run_tool("run_sparql", {"query": Q})
    assert out["raw"] == str({"something": "else"})

    # Errors the model sees, and the ones that still escape as httpx errors.
    wire.answer(400, text="E" * 400)
    with pytest.raises(t.ToolError) as err:
        t.run_tool("run_sparql", {"query": Q})
    assert str(err.value) == "SPARQL HTTP 400: " + "E" * 300
    wire.answer(200, text="<html>")
    with pytest.raises(t.ToolError, match="^SPARQL endpoint returned non-JSON: "):
        t.run_tool("run_sparql", {"query": Q})
    wire.fail(httpx.ReadTimeout("timed out"))
    with pytest.raises(httpx.ReadTimeout):
        t.run_tool("run_sparql", {"query": Q})
    n = len(wire.requests)
    with pytest.raises(t.ToolError, match="write keywords"):
        t.run_tool("run_sparql", {"query": "DROP GRAPH <https://e/g>"})
    assert len(wire.requests) == n

    hub.set_settings(sparql_password="")
    wire.answer(json=EMPTY)
    t.run_tool("run_sparql", {"query": Q})
    assert wire.last["auth"] is None  # both halves required on this path


def test_ai_schema_probe(hub: Any, wire: Wire) -> None:
    wire.answer(json=DOC)
    assert hub.ai._sparql_run_query(Q, graphs=()) == DOC["results"]["bindings"]
    assert wire.last == _console_request(timeout=8.0)
    hub.ai._sparql_run_query(Q, graphs=(), timeout=2.0)
    assert wire.last["timeout"] == 2.0
    wire.answer(json={"head": {}})
    assert hub.ai._sparql_run_query(Q, graphs=()) == []
    for how in (
        httpx.ReadTimeout("timed out"),
        httpx.ConnectError("refused"),
        (500, "boom"),
        (200, "<html>"),
    ):
        _arrange(wire, how)
        assert hub.ai._sparql_run_query(Q, graphs=()) is None

    def reply(request: httpx.Request) -> httpx.Response:
        query = request.url.params["query"]
        if "GRAPH ?g" in query:
            row = {"g": {"type": "uri", "value": G1}, "n": {"value": "7"}}
        elif "?s ?p ?o" in query:
            row = {"p": {"type": "uri", "value": "https://e/p"}, "n": {"value": "5"}}
        else:
            row = {"t": {"type": "uri", "value": "https://e/T"}, "n": {"value": "2"}}
        return httpx.Response(200, json={"results": {"bindings": [row, {}]}})

    wire.reply = reply
    assert hub.ai._sparql_schema() == {
        "named_graphs": [{"uri": G1, "triples": 7}],
        "top_predicates": [{"predicate": "https://e/p", "count": 5}],
        "top_types": [{"type": "https://e/T", "count": 2}],
    }
    wire.answer(503, text="down")
    assert hub.ai._sparql_schema() == {}


def test_ai_crawl_schema_probe(hub: Any, wire: Wire) -> None:
    from open_pulse.services.crawl_rdf import CRAWL, CRAWL_GRAPH, USER_ACCOUNT

    def reply(request: httpx.Request) -> httpx.Response:
        query = request.url.params["query"]
        assert f"GRAPH <{CRAWL_GRAPH}>" in query
        if "?s a ?t" in query:
            row = {"t": {"type": "uri", "value": USER_ACCOUNT}, "n": {"value": "4"}}
        else:
            row = {
                "p": {"type": "uri", "value": CRAWL + "contributesTo"},
                "n": {"value": "6"},
            }
        return httpx.Response(200, json={"results": {"bindings": [row, {}]}})

    wire.reply = reply
    assert hub.ai._real_crawl_schema((G1,)) == {
        "class_counts": [{"class": USER_ACCOUNT, "count": 4}],
        "edge_counts": [{"property": CRAWL + "contributesTo", "count": 6}],
    }
    # The caller's ceiling restricts both probes at the endpoint.
    assert all(
        q.url.params.get_list("default-graph-uri") == [G1] for q in wire.requests[-2:]
    )
    wire.answer(503, text="down")
    assert hub.ai._real_crawl_schema() == {}


def test_stats_probes(hub: Any, wire: Wire) -> None:
    stats = hub.stats

    async def call(fn: Any, *args: Any, **kw: Any) -> Any:
        async with httpx.AsyncClient() as client:
            return await fn(client, *args, graphs=(), **kw)

    def count(n: str) -> dict[str, Any]:
        return {"results": {"bindings": [{"c": {"value": n}}]}}

    where = "?s a <http://schema.org/Person>"
    wire.answer(json=count("12"))
    assert asyncio.run(call(stats._sparql_query_count, SPARQL_URL, where)) == 12
    assert wire.last == _console_request(
        timeout=8.0,
        params={
            "query": [
                "SELECT (COUNT(DISTINCT ?s) AS ?c) WHERE { "
                f"{{ {where} }} UNION {{ GRAPH ?g {{ {where} }} }} "
                "}"
            ]
        },
    )
    asyncio.run(call(stats._sparql_query_count, QUERY_URL, where, timeout=3.0))
    assert wire.last["url"] == QUERY_URL and wire.last["timeout"] == 3.0
    wire.answer(json=EMPTY)
    assert asyncio.run(call(stats._sparql_query_count, SPARQL_URL, where)) == 0
    for how in (
        httpx.ReadTimeout("timed out"),
        httpx.ConnectError("refused"),
        (503, "down"),
        (200, "<html>"),
    ):
        _arrange(wire, how)
        assert asyncio.run(call(stats._sparql_query_count, SPARQL_URL, where)) is None
        assert asyncio.run(call(stats._sparql_named_graphs)) is None
    for malformed in (count("many"), {"results": {"bindings": [{"x": {}}]}}):
        wire.answer(json=malformed)
        assert asyncio.run(call(stats._sparql_query_count, SPARQL_URL, where)) is None

    wire.answer(
        json={
            "results": {
                "bindings": [
                    {"g": {"value": G1}, "n": {"value": "10"}},
                    {"g": {"value": G2}, "n": {"value": "oops"}},
                    {"n": {"value": "3"}},
                ]
            }
        }
    )
    assert asyncio.run(call(stats._sparql_named_graphs)) == [{"uri": G1, "triples": 10}]
    assert wire.last == _console_request(timeout=8.0, params=wire.last["params"])
    assert "GRAPH ?g { ?s ?p ?o }" in wire.last["params"]["query"][0]

    wire.answer(json=count("4"))
    assert asyncio.run(call(stats._sparql_counts)) == {
        "repos": 4,
        "users": 4,
        "orgs": 4,
    }


# ── 7. a reader token's graph ceiling on the hub-built SPARQL paths ───────
#
# These endpoints build their own queries (facet values, schema snapshot,
# overview counts). They are open to readers, so a token restricted to named
# graphs must get figures for those graphs only — from the store (dataset
# restriction on every request) and from the hub's caches alike.

SCOPE = {"default-graph-uri": [G1, G2], "named-graph-uri": [G1, G2]}


def _scoped_store(wire: Wire, rows: Any) -> None:
    """Answer like a store honouring the dataset restriction: ``rows(True)``
    for a request restricted to named graphs, ``rows(False)`` otherwise."""

    def reply(request: httpx.Request) -> httpx.Response:
        scoped = "default-graph-uri" in request.url.params
        return httpx.Response(200, json={"results": {"bindings": rows(scoped)}})

    wire.reply = reply


def _assert_split(wire: Wire, start: int, *, scoped: bool) -> None:
    """Every request since ``start`` is (un)restricted, and there was one."""
    sent = [Wire.describe(q) for q in wire.requests[start:]]
    assert sent
    for q in sent:
        restriction = {k: v for k, v in q["params"].items() if k != "query"}
        assert restriction == (SCOPE if scoped else {}), q


def _callers(hub: Any) -> list[tuple[str, bool]]:
    """(password, is graph-scoped) — interleaved so that each caller follows
    one with a different ceiling and would be handed its cached payload."""
    scoped = hub.tokens.create_token("scoped", graphs=[G1, G2])["token"]
    full = hub.tokens.create_token("full")["token"]
    return [
        (ADMIN_PW, False),
        (scoped, True),
        (READER_PW, False),
        (scoped, True),
        (full, False),
    ]


def test_scoped_reader_facets_stay_in_scope(hub: Any, wire: Wire) -> None:
    def rows(scoped: bool) -> list[dict[str, Any]]:
        name = "in-scope" if scoped else "whole-store"
        return [{"value": {"type": "literal", "value": name}, "count": {"value": "1"}}]

    _scoped_store(wire, rows)
    for password, scoped in _callers(hub):
        start = len(wire.requests)
        r = hub.client(password).get("/api/projects/facets")
        assert r.status_code == 200, r.text
        seen = {v["value"] for f in r.json()["facets"] for v in f["values"]}
        assert seen == {"in-scope" if scoped else "whole-store"}
        _assert_split(wire, start, scoped=scoped)
    # Same ceiling again → served from the cache.
    start = len(wire.requests)
    hub.client(ADMIN_PW).get("/api/projects/facets")
    assert len(wire.requests) == start


def test_scoped_reader_schema_context_stays_in_scope(hub: Any, wire: Wire) -> None:
    def rows(scoped: bool) -> list[dict[str, Any]]:
        graphs = [G1] if scoped else [G1, "https://example.org/graph/private"]
        return [
            {
                "g": {"type": "uri", "value": g},
                "p": {"type": "uri", "value": g + "#p"},
                "t": {"type": "uri", "value": g + "#T"},
                "n": {"value": "9"},
            }
            for g in graphs
        ]

    _scoped_store(wire, rows)
    for password, scoped in _callers(hub):
        start = len(wire.requests)
        r = hub.client(password).get("/api/ai/schema-context")
        assert r.status_code == 200, r.text
        schema = r.json()["sparql"]
        uris = [g["uri"] for g in schema["named_graphs"]]
        if scoped:
            assert uris == [G1]
            assert "private" not in r.text
        else:
            assert uris == [G1, "https://example.org/graph/private"]
        if len(wire.requests) > start:  # not a cache hit
            _assert_split(wire, start, scoped=scoped)
    # First unrestricted and first scoped call hit the store; the rest were
    # served from the cache entry of their own ceiling.
    assert len(wire.requests) == 6
    assert ["default-graph-uri" in q.url.params for q in wire.requests] == [
        False
    ] * 3 + [True] * 3


def test_scoped_reader_stats_stay_in_scope(hub: Any, wire: Wire) -> None:
    def rows(scoped: bool) -> list[dict[str, Any]]:
        graphs = [G1] if scoped else [G1, "https://example.org/graph/private"]
        return [
            {
                "c": {"value": "3" if scoped else "1000"},
                "g": {"type": "uri", "value": g},
                "n": {"value": "9"},
            }
            for g in graphs
        ]

    _scoped_store(wire, rows)
    for password, scoped in _callers(hub):
        start = len(wire.requests)
        r = hub.client(password).get("/api/stats/")
        assert r.status_code == 200, r.text
        got = r.json()["sparql"]
        if scoped:
            assert got == {
                "repos": 3,
                "users": 3,
                "orgs": 3,
                "named_graphs": [{"uri": G1, "triples": 9}],
            }
            assert "private" not in r.text
        else:
            assert (got["repos"], got["users"], got["orgs"]) == (1000, 1000, 1000)
            assert len(got["named_graphs"]) == 2
        if len(wire.requests) > start:  # not a cache hit
            _assert_split(wire, start, scoped=scoped)
    assert ["default-graph-uri" in q.url.params for q in wire.requests] == [
        False
    ] * 4 + [True] * 4

    # The history sampler has no caller: it keeps recording the whole store.
    start = len(wire.requests)
    sample = asyncio.run(hub.stats._gather())
    assert sample["sparql"]["repos"] == 1000
    _assert_split(wire, start, scoped=False)


def test_identity_lookups_are_cached_per_scope(hub: Any) -> None:
    """The identity memo reads the RDF store: an entry computed for an
    unrestricted caller must not be served to a graph-scoped reader."""
    from open_pulse.gui.hub.knowledge import identity

    cache = identity._lookup_cache()
    calls: list[tuple[str, ...]] = []

    def lookup() -> tuple[str, bool]:
        calls.append(hub.stores.get_scope_graphs())
        return ("scoped name" if calls[-1] else "full name"), True

    assert identity._memo(cache, "https://e/x", lookup) == "full name"
    hub.stores.set_scope_graphs([G1])
    assert identity._memo(cache, "https://e/x", lookup) == "scoped name"
    hub.stores.set_scope_graphs([G2])
    assert identity._memo(cache, "https://e/x", lookup) == "scoped name"
    hub.stores.set_scope_graphs(None)
    assert identity._memo(cache, "https://e/x", lookup) == "full name"
    hub.stores.set_scope_graphs([G1])
    assert identity._memo(cache, "https://e/x", lookup) == "scoped name"
    assert calls == [(), (G1,), (G2,)]
