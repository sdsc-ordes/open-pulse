"""Security regression tests for the hub's query consoles and agent tools.

Covers the reader/admin split on ``/api/databases/*`` and
``/api/projects/sparql/query`` plus the guards inside
``routes.ai_tools.run_tool``:

- readers get a sandboxed DuckDB connection (no filesystem, no ATTACH/COPY);
- store passwords never reach the ``/databases`` page;
- a custom ``endpoint`` is admin-only and never receives server credentials;
- the OpenSearch ``index`` can't be used to address another API path;
- the agent's Cypher tool runs in a READ transaction with a row cap;
- saved-query writes and the query history respect the caller's role;
- action tools and the tool allow-list are enforced in ``run_tool``;
- a graph-scoped reader token stays scoped on the raw SPARQL paths.

No store is contacted: upstream HTTP and the Neo4j driver are faked.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any, Self

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("docker")
pytest.importorskip("duckdb")

ADMIN_PW = "admin-pw-for-tests"
READER_PW = "reader-pw-for-tests"
SPARQL_PW = "sparql-secret-pw"
NEO4J_PW = "neo4j-secret-pw"
OPENSEARCH_PW = "opensearch-secret-pw"
SPARQL_URL = "http://sparql.test:7878"
OPENSEARCH_URL = "https://opensearch.test:9200"


@pytest.fixture(autouse=True)
def _hub_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    """``hub.auth`` refuses to import without ``HUB_AUTH`` (see
    test_routes_stats). The real values used below are patched onto the
    loaded settings object by the ``hub`` fixture."""
    monkeypatch.setenv("HUB_AUTH", "test-only-password")


@pytest.fixture()
def hub(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    """Patch hub settings to known throwaway values and return a namespace
    with the modules under test + a ``client(password)`` factory."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from open_pulse.gui.hub import auth, tokens
    from open_pulse.gui.hub.routes import ai_tools, databases, projects

    settings = dataclasses.replace(
        auth._SETTINGS,
        auth_token=ADMIN_PW,
        auth_token_reader=READER_PW,
        data_dir=tmp_path / "hub",
        read_only=False,
        public_knowledge=False,
        sparql_url=SPARQL_URL,
        sparql_user="sparql-user",
        sparql_password=SPARQL_PW,
        neo4j_user="neo4j",
        neo4j_password=NEO4J_PW,
        opensearch_url=OPENSEARCH_URL,
        opensearch_username="admin",
        opensearch_password=OPENSEARCH_PW,
    )
    monkeypatch.setattr(auth, "_SETTINGS", settings)
    monkeypatch.setattr(tokens, "_SETTINGS", settings)
    monkeypatch.setattr(auth, "_SESSIONS", {})
    monkeypatch.setattr(ai_tools, "_duckdb_stores", list)
    monkeypatch.setattr(ai_tools, "AGENT_FILES_DIR", tmp_path / "agent-files")

    app = FastAPI()
    app.include_router(databases.router)
    app.include_router(projects.router)

    class Hub:
        pass

    h = Hub()
    h.auth, h.tokens, h.settings = auth, tokens, settings
    h.ai_tools, h.databases, h.projects = ai_tools, databases, projects
    h.app = app

    def _client(password: str, target: Any = app) -> TestClient:
        c = TestClient(target)
        c.auth = ("user", password)
        return c

    h.client = _client
    h.set_settings = lambda **kw: monkeypatch.setattr(
        auth, "_SETTINGS", dataclasses.replace(auth._SETTINGS, **kw)
    )
    return h


class _FakeResponse:
    def __init__(self, body: dict[str, Any] | None = None, status: int = 200) -> None:
        self.status_code = status
        self._body = body if body is not None else {}
        self.text = "upstream-body"

    def json(self) -> dict[str, Any]:
        return self._body


_SPARQL_OK = {"head": {"vars": ["s"]}, "results": {"bindings": []}}


@pytest.fixture()
def upstream(monkeypatch: pytest.MonkeyPatch, hub: Any) -> list[dict[str, Any]]:
    """Replace outbound httpx in the route modules; returns the call log."""
    calls: list[dict[str, Any]] = []

    class FakeAsyncClient:
        def __init__(self, *a: Any, **kw: Any) -> None:
            pass

        async def __aenter__(self) -> Self:
            return self

        async def __aexit__(self, *exc: object) -> None:
            return None

        async def get(self, url: str, **kw: Any) -> _FakeResponse:
            calls.append({"url": url, **kw})
            return _FakeResponse(_SPARQL_OK)

    def fake_post(url: str, **kw: Any) -> _FakeResponse:
        calls.append({"url": url, **kw})
        return _FakeResponse({"schema": [], "datarows": [], "hits": {"hits": []}})

    def fake_get(url: str, **kw: Any) -> _FakeResponse:
        calls.append({"url": url, **kw})
        return _FakeResponse(_SPARQL_OK)

    # ``httpx`` is one shared module object, so patching it through any of the
    # route modules covers them all.
    monkeypatch.setattr(hub.databases.httpx, "AsyncClient", FakeAsyncClient)
    monkeypatch.setattr(hub.databases.httpx, "post", fake_post)
    monkeypatch.setattr(hub.databases.httpx, "get", fake_get)
    return calls


def _make_store(tmp_path: Path) -> str:
    import duckdb

    path = tmp_path / "store.duckdb"
    con = duckdb.connect(str(path))
    con.execute("CREATE TABLE repos AS SELECT 'sdsc-ordes/gimie' AS name")
    con.close()
    return str(path)


# ── 1. DuckDB sandbox ──────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM read_text('/proc/self/environ')",
        "SELECT * FROM read_csv('/etc/passwd')",
        "COPY (SELECT 1) TO '/tmp/op-sec-test-leak.csv'",
        "ATTACH '/tmp/op-sec-test.db' AS x",
        "SET enable_external_access=true",
        "INSTALL httpfs",
    ],
)
def test_duckdb_console_reader_is_sandboxed(hub: Any, sql: str) -> None:
    r = hub.client(READER_PW).post("/api/databases/duckdb/query", json={"query": sql})
    assert r.status_code == 400, r.text
    assert not Path("/tmp/op-sec-test-leak.csv").exists()


def test_duckdb_console_reader_reads_stores_but_cannot_write(
    hub: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = _make_store(tmp_path)
    monkeypatch.setattr(hub.ai_tools, "_duckdb_stores", lambda: [("st", store)])
    c = hub.client(READER_PW)
    r = c.post(
        "/api/databases/duckdb/query", json={"query": 'SELECT name FROM "st".repos'}
    )
    assert r.status_code == 200, r.text
    assert r.json()["rows"] == [["sdsc-ordes/gimie"]]
    r = c.post(
        "/api/databases/duckdb/query",
        json={"query": "INSERT INTO \"st\".repos VALUES ('x')"},
    )
    assert r.status_code == 400
    # The read-write scratch DB was never opened for the reader.
    assert not (hub.settings.data_dir / "scratch.duckdb").exists()


def test_duckdb_console_admin_keeps_scratch_db(hub: Any) -> None:
    c = hub.client(ADMIN_PW)
    r = c.post(
        "/api/databases/duckdb/query", json={"query": "CREATE TABLE t AS SELECT 1 AS a"}
    )
    assert r.status_code == 200, r.text
    r = c.post("/api/databases/duckdb/query", json={"query": "SELECT a FROM t"})
    assert r.json()["rows"] == [[1]]


def test_duckdb_console_admin_is_sandboxed_when_hub_readonly(hub: Any) -> None:
    hub.set_settings(read_only=True)
    r = hub.client(ADMIN_PW).post(
        "/api/databases/duckdb/query",
        json={"query": "SELECT * FROM read_text('/proc/self/environ')"},
    )
    assert r.status_code == 400
    assert not (hub.settings.data_dir / "scratch.duckdb").exists()


def test_agent_duckdb_tool_is_sandboxed(hub: Any, tmp_path: Path) -> None:
    t = hub.ai_tools
    # Neither statement trips the keyword regex — only the sandbox stops them.
    for sql in (
        "SELECT * FROM read_text('/proc/self/environ')",
        "SELECT * FROM glob('/etc/*')",
    ):
        with pytest.raises(t.ToolError, match="DuckDB error"):
            t.run_tool("run_duckdb", {"sql": sql})
    # Attached chat files stay readable, as the tool description promises.
    t.AGENT_FILES_DIR.mkdir(parents=True)
    (t.AGENT_FILES_DIR / "a.csv").write_text("a,b\n1,2\n")
    out = t.run_tool(
        "run_duckdb",
        {"sql": f"SELECT a, b FROM read_csv('{t.AGENT_FILES_DIR / 'a.csv'}')"},
    )
    assert out["rows"] == [[1, 2]]
    # …but not a sibling of that directory reached through it.
    (tmp_path / "secret.txt").write_text("s3cret")
    with pytest.raises(t.ToolError):
        t.run_tool(
            "run_duckdb",
            {"sql": f"SELECT * FROM read_text('{t.AGENT_FILES_DIR}/../secret.txt')"},
        )


# ── 2. No store passwords in the /databases page ───────────────────────────


def test_databases_page_does_not_embed_store_passwords(hub: Any) -> None:
    main = pytest.importorskip("open_pulse.gui.hub.main")
    r = hub.client(READER_PW, main.app).get("/databases")
    assert r.status_code == 200, r.text[:300]
    for secret in (SPARQL_PW, NEO4J_PW, OPENSEARCH_PW, ADMIN_PW):
        assert secret not in r.text
    assert "window.opDefaults" in r.text


def test_consoles_fall_back_to_server_credentials(
    hub: Any, upstream: list[dict[str, Any]]
) -> None:
    c = hub.client(READER_PW)
    r = c.post("/api/databases/sparql/query", json={"query": "SELECT ?s {}"})
    assert r.status_code == 200, r.text
    assert upstream[-1]["url"] == f"{SPARQL_URL}/query"
    assert upstream[-1]["auth"] == ("sparql-user", SPARQL_PW)
    r = c.post("/api/databases/opensearch/query", json={"query": "SELECT 1"})
    assert r.status_code == 200, r.text
    assert upstream[-1]["url"] == f"{OPENSEARCH_URL}/_plugins/_sql"
    assert upstream[-1]["auth"] == ("admin", OPENSEARCH_PW)


# ── 3. Custom endpoint: admin-only, never with server credentials ──────────


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/databases/sparql/query", {"query": "SELECT ?s {}"}),
        ("/api/databases/opensearch/query", {"query": "SELECT 1"}),
        ("/api/projects/sparql/query", {"query": "SELECT ?s {}"}),
    ],
)
def test_custom_endpoint_is_admin_only_and_gets_no_server_creds(
    hub: Any, upstream: list[dict[str, Any]], path: str, body: dict[str, Any]
) -> None:
    body = {**body, "endpoint": "http://attacker.test:9999"}
    r = hub.client(READER_PW).post(path, json=body)
    assert r.status_code == 403, r.text
    assert upstream == []

    r = hub.client(ADMIN_PW).post(path, json=body)
    assert r.status_code == 200, r.text
    assert upstream[-1]["url"].startswith("http://attacker.test:9999/")
    assert upstream[-1]["auth"] is None

    # Credentials the admin typed for that endpoint are still forwarded.
    r = hub.client(ADMIN_PW).post(
        path, json={**body, "auth_user": "me", "auth_password": "mine"}
    )
    assert r.status_code == 200, r.text
    assert upstream[-1]["auth"] == ("me", "mine")


def test_configured_endpoint_spelled_out_counts_as_default(
    hub: Any, upstream: list[dict[str, Any]]
) -> None:
    r = hub.client(READER_PW).post(
        "/api/databases/sparql/query",
        json={"query": "SELECT ?s {}", "endpoint": SPARQL_URL + "/query/"},
    )
    assert r.status_code == 200, r.text
    assert upstream[-1]["url"] == f"{SPARQL_URL}/query"
    assert upstream[-1]["auth"] == ("sparql-user", SPARQL_PW)


# ── 4. OpenSearch index validation ─────────────────────────────────────────


@pytest.mark.parametrize(
    "index",
    ["_plugins/_sql", "../_cat/indices", "_all", "-x", "a/b", "a?x=1", "ok,_cat", ".."],
)
def test_opensearch_console_rejects_bad_index(
    hub: Any, upstream: list[dict[str, Any]], index: str
) -> None:
    r = hub.client(ADMIN_PW).post(
        "/api/databases/opensearch/query",
        json={"mode": "dsl", "query": {"index": index, "size": 1}},
    )
    assert r.status_code == 400, r.text
    assert upstream == []


def test_opensearch_console_accepts_plain_index(
    hub: Any, upstream: list[dict[str, Any]]
) -> None:
    r = hub.client(READER_PW).post(
        "/api/databases/opensearch/query",
        json={"mode": "dsl", "query": {"index": "git_*,github-demo.v1", "size": 1}},
    )
    assert r.status_code == 200, r.text
    assert upstream[-1]["url"] == f"{OPENSEARCH_URL}/git_*,github-demo.v1/_search"


def test_agent_opensearch_tool_rejects_bad_index(
    hub: Any, upstream: list[dict[str, Any]]
) -> None:
    t = hub.ai_tools
    with pytest.raises(t.ToolError, match="Invalid ``index``"):
        t.run_tool(
            "run_opensearch",
            {"mode": "dsl", "query": '{"index": "_plugins/_sql", "size": 1}'},
        )
    assert upstream == []
    t.run_tool("run_opensearch", {"mode": "dsl", "query": '{"index": "git_*"}'})
    assert upstream[-1]["url"] == f"{OPENSEARCH_URL}/git_*/_search"


# ── 5. Agent Cypher tool: READ transaction, capped fetch ───────────────────


class _FakeNeo4j:
    """Stand-in for ``GraphDatabase``: records how the session was used."""

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.closed = 0
        self.auto_commit_runs = 0
        self.read_txs = 0
        self.fetched: list[int] = []
        self.timeout: float | None = None

    def driver(self, *_a: Any, **_kw: Any) -> _FakeNeo4j:
        return self

    def session(self) -> _FakeNeo4j:
        return self

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def close(self) -> None:
        self.closed += 1

    def run(self, _query: str) -> _FakeNeo4j:
        if self.fail:
            raise RuntimeError("boom")
        self.auto_commit_runs += 1
        return self

    def execute_read(self, fn: Any) -> Any:
        if self.fail:
            raise RuntimeError("boom")
        self.read_txs += 1
        self.timeout = getattr(fn, "timeout", None)
        outer = self

        class Tx:
            def run(self, _query: str) -> Any:
                return outer

        return fn(Tx())

    def keys(self) -> list[str]:
        return ["n"]

    def fetch(self, n: int) -> list[dict[str, int]]:
        self.fetched.append(n)
        return [{"n": i} for i in range(n)]

    def __iter__(self) -> Any:
        return iter([{"n": 1}])


def test_agent_cypher_uses_read_tx_with_row_cap(
    hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import neo4j

    fake = _FakeNeo4j()
    monkeypatch.setattr(neo4j, "GraphDatabase", fake)
    t = hub.ai_tools
    out = t.run_tool("run_cypher", {"query": "MATCH (n) RETURN n"})
    assert fake.read_txs == 1 and fake.auto_commit_runs == 0
    assert fake.fetched == [t.TOOL_ROW_CAP + 1]
    assert fake.timeout == t.TOOL_TIMEOUT_SECONDS
    assert out["row_count"] == t.TOOL_ROW_CAP and out["truncated"] is True
    assert fake.closed == 1


def test_cypher_console_closes_driver_on_error(
    hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import neo4j

    for password, counter in ((ADMIN_PW, "auto_commit_runs"), (READER_PW, "read_txs")):
        fake = _FakeNeo4j(fail=True)
        monkeypatch.setattr(neo4j, "GraphDatabase", fake)
        r = hub.client(password).post(
            "/api/databases/cypher/query", json={"query": "MATCH (n) RETURN n"}
        )
        assert r.status_code == 400
        assert fake.closed == 1

        ok = _FakeNeo4j()
        monkeypatch.setattr(neo4j, "GraphDatabase", ok)
        r = hub.client(password).post(
            "/api/databases/cypher/query", json={"query": "MATCH (n) RETURN n"}
        )
        assert r.status_code == 200, r.text
        assert getattr(ok, counter) == 1 and ok.closed == 1


# ── 6. Saved queries + history ─────────────────────────────────────────────


def test_saved_query_write_requires_writable(hub: Any) -> None:
    body = {"name": "q", "engine": "sparql", "query": "SELECT 1"}
    assert (
        hub.client(READER_PW).post("/api/databases/saved", json=body).status_code == 403
    )
    assert (
        hub.client(ADMIN_PW).post("/api/databases/saved", json=body).status_code == 200
    )
    # Reading the shared library stays open to readers.
    r = hub.client(READER_PW).get("/api/databases/saved")
    assert [s["name"] for s in r.json()["saved"]] == ["q"]
    hub.set_settings(read_only=True)
    assert (
        hub.client(ADMIN_PW).post("/api/databases/saved", json=body).status_code == 403
    )


def test_history_is_per_token_for_readers(hub: Any) -> None:
    tok_a = hub.tokens.create_token("a")
    tok_b = hub.tokens.create_token("b")
    run = "/api/databases/duckdb/query"
    hub.client(ADMIN_PW).post(run, json={"query": "SELECT 'admin-q'"})
    hub.client(tok_a["token"]).post(run, json={"query": "SELECT 'a-q'"})
    hub.client(tok_b["token"]).post(run, json={"query": "SELECT 'b-q'"})

    def queries(password: str) -> list[str]:
        r = hub.client(password).get("/api/databases/history")
        assert r.status_code == 200, r.text
        return [h["query"] for h in r.json()["history"]]

    assert queries(tok_a["token"]) == ["SELECT 'a-q'"]
    assert queries(tok_b["token"]) == ["SELECT 'b-q'"]
    assert len(queries(ADMIN_PW)) == 3
    # The shared reader password has no identity in the table → no history.
    assert hub.client(READER_PW).get("/api/databases/history").status_code == 403


# ── 7. run_tool authorisation ──────────────────────────────────────────────


def test_run_tool_denies_action_tools_unless_admin(
    hub: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    t = hub.ai_tools
    started: list[str] = []
    monkeypatch.setattr(
        t, "_run_extract", lambda url, runtime=None: started.append(url) or {"ok": 1}
    )
    monkeypatch.setattr(
        t, "_run_crawler", lambda seeds, *a: started.append("crawl") or {"ok": 1}
    )
    extract = ("extract_metadata", {"source_url": "https://github.com/a/b"})
    crawl = ("run_crawler", {"seeds": ["a"]})
    for name, args in (extract, crawl):
        # Default (legacy two-argument call) and reader → denied.
        for kwargs in ({}, {"role": "reader"}, {"role": None}):
            with pytest.raises(t.ToolError, match="restricted to admin"):
                t.run_tool(name, args, **kwargs)
    assert started == []

    assert t.run_tool(*extract, role="admin") == {"ok": 1}
    assert t.run_tool(*crawl, role="admin") == {"ok": 1}
    assert started == ["https://github.com/a/b", "crawl"]

    hub.set_settings(read_only=True)
    with pytest.raises(t.ToolError, match="restricted to admin"):
        t.run_tool(*extract, role="admin")
    assert len(started) == 2


def test_run_tool_enforces_allow_list(hub: Any) -> None:
    t = hub.ai_tools
    with pytest.raises(t.ToolError, match="not enabled"):
        t.run_tool("list_files", {}, allow={"run_sparql"})
    with pytest.raises(t.ToolError, match="not enabled"):
        t.run_tool("list_files", {}, allow=set())
    with pytest.raises(t.ToolError, match="not enabled"):
        t.run_tool(
            "extract_metadata", {"source_url": "x"}, allow={"run_sparql"}, role="admin"
        )
    with pytest.raises(t.ToolError, match="Unknown tool"):
        t.run_tool("no_such_tool", {})
    assert t.run_tool("list_files", {}, allow={"list_files"})["count"] == 0
    assert t.run_tool("list_files", {})["count"] == 0  # allow=None → unrestricted


def test_runtime_tools_spec_can_hide_action_tools(
    hub: Any, upstream: list[dict[str, Any]]
) -> None:
    t = hub.ai_tools
    names = {s["function"]["name"] for s in t.runtime_tools_spec(exclude_actions=True)}
    assert names and not (names & t.ACTION_TOOLS)
    assert t.ACTION_TOOLS <= {s["function"]["name"] for s in t.runtime_tools_spec()}
    assert t.can_run_actions("admin") and not t.can_run_actions("reader")
    assert not t.can_run_actions(None)


# ── 8. Per-token graph scope on raw SPARQL ─────────────────────────────────

_G1 = "https://example.org/graph/one"
_G2 = "https://example.org/graph/two"


@pytest.mark.parametrize(
    "path", ["/api/databases/sparql/query", "/api/projects/sparql/query"]
)
def test_scoped_token_is_pinned_to_its_graphs(
    hub: Any, upstream: list[dict[str, Any]], path: str
) -> None:
    scoped = hub.tokens.create_token("scoped", graphs=[_G1, _G2])["token"]
    full = hub.tokens.create_token("full")["token"]
    query = "SELECT ?s FROM <https://example.org/graph/other> { ?s ?p ?o }"

    r = hub.client(scoped).post(path, json={"query": query})
    assert r.status_code == 200, r.text
    params = upstream[-1]["params"]
    assert params["default-graph-uri"] == [_G1, _G2]
    assert params["named-graph-uri"] == [_G1, _G2]

    for password in (full, READER_PW, ADMIN_PW):
        r = hub.client(password).post(path, json={"query": query})
        assert r.status_code == 200, r.text
        assert upstream[-1]["params"] == {"query": query}

    # Federation would step outside the dataset restriction → refused.
    n = len(upstream)
    for escape in (
        "SELECT * { SERVICE <http://sparql.test:7878/query> { ?s ?p ?o } }",
        "SELECT * { service <http://x/> { ?s ?p ?o } }",
        "SELECT * { SERVIC\\u0045 <http://x/> { ?s ?p ?o } }",
    ):
        r = hub.client(scoped).post(path, json={"query": escape})
        assert r.status_code == 403, r.text
    assert len(upstream) == n


def test_agent_sparql_tool_applies_scope(
    hub: Any, upstream: list[dict[str, Any]]
) -> None:
    t = hub.ai_tools
    t.run_tool("run_sparql", {"query": "SELECT ?s { ?s ?p ?o }"}, scope_graphs=(_G1,))
    assert upstream[-1]["params"]["default-graph-uri"] == [_G1]
    assert upstream[-1]["params"]["named-graph-uri"] == [_G1]
    with pytest.raises(t.ToolError, match="SERVICE"):
        t.run_tool(
            "run_sparql",
            {"query": "SELECT * { SERVICE <http://x/> { ?s ?p ?o } }"},
            scope_graphs=(_G1,),
        )
    t.run_tool("run_sparql", {"query": "SELECT ?s { ?s ?p ?o }"})
    assert upstream[-1]["params"] == {"query": "SELECT ?s { ?s ?p ?o }"}
