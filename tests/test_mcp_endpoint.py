"""The hub's /mcp endpoint: auth, tool listing by role, tool calls."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest

pytest.importorskip("mcp")

ADMIN_PW = "admin-secret-for-tests"
READER_PW = "reader-secret-for-tests"
HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}


def _rpc(method: str, params: dict | None = None, rid: int = 1) -> dict:
    body: dict = {"jsonrpc": "2.0", "id": rid, "method": method}
    if params is not None:
        body["params"] = params
    return body


@pytest.fixture()
def mcp(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    # The hub modules read settings at import time and refuse to load
    # without HUB_AUTH — set it before the lazy imports below.
    monkeypatch.setenv("HUB_AUTH", ADMIN_PW)

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from open_pulse.gui.hub import auth, mcp_server, tokens
    from open_pulse.gui.hub.routes import ai_tools

    settings = dataclasses.replace(
        auth._SETTINGS,
        auth_token=ADMIN_PW,
        auth_token_reader=READER_PW,
        read_only=False,
        data_dir=tmp_path / "hub",
    )
    monkeypatch.setattr(auth, "_SETTINGS", settings)
    monkeypatch.setattr(tokens, "_SETTINGS", settings)
    monkeypatch.setattr(auth, "_FAILURES", {})
    # No live OpenSearch in tests: keep the static tool descriptions.
    monkeypatch.setattr(
        mcp_server.ai_tools,
        "runtime_tools_spec",
        lambda allow=None, *, exclude_actions=False: [
            s
            for s in ai_tools.TOOLS_SPEC
            if not (exclude_actions and s["function"]["name"] in ai_tools.ACTION_TOOLS)
        ],
    )

    app = FastAPI(lifespan=mcp_server.lifespan)
    mcp_server.install(app)

    with TestClient(app) as client:

        def call(method, params=None, *, token=READER_PW, scheme="Bearer"):
            headers = dict(HEADERS)
            if token is not None:
                headers["Authorization"] = f"{scheme} {token}"
            return client.post("/mcp", json=_rpc(method, params), headers=headers)

        yield call


def test_requires_a_token(mcp) -> None:
    resp = mcp("tools/list", token=None)
    assert resp.status_code == 401
    assert resp.headers["www-authenticate"].startswith("Bearer")


def test_rejects_a_wrong_token_and_throttles(mcp) -> None:
    for _ in range(10):
        assert mcp("tools/list", token="nope").status_code == 401
    resp = mcp("tools/list", token="nope")
    assert resp.status_code == 429
    assert "retry-after" in resp.headers


def test_initialize_reports_the_server(mcp) -> None:
    resp = mcp(
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "0"},
        },
    )
    assert resp.status_code == 200, resp.text
    result = resp.json()["result"]
    assert result["serverInfo"]["name"] == "open-pulse"
    assert "tools" in result["capabilities"]


def _tool_names(resp) -> set[str]:
    assert resp.status_code == 200, resp.text
    return {t["name"] for t in resp.json()["result"]["tools"]}


def test_reader_sees_read_tools_only(mcp) -> None:
    names = _tool_names(mcp("tools/list"))
    assert {"run_sparql", "chaoss_metrics"} <= names
    assert "run_cypher" not in names
    assert not names & {"extract_metadata", "run_crawler", "list_files", "read_file"}


def test_admin_also_sees_action_tools(mcp) -> None:
    names = _tool_names(mcp("tools/list", token=ADMIN_PW))
    assert {"extract_metadata", "run_crawler"} <= names


def test_basic_auth_is_accepted(mcp) -> None:
    import base64

    token = base64.b64encode(f"agent:{READER_PW}".encode()).decode()
    assert "run_sparql" in _tool_names(mcp("tools/list", token=token, scheme="Basic"))


def test_call_tool_passes_role_and_returns_json(mcp, monkeypatch) -> None:
    from open_pulse.gui.hub import mcp_server

    seen: dict = {}

    def fake(name, arguments, *, allow=None, role=None, scope_graphs=None):
        seen.update(name=name, arguments=arguments, role=role, allow=allow)
        return {"rows": [{"n": 1}], "count": 1}

    monkeypatch.setattr(mcp_server.ai_tools, "run_tool", fake)
    resp = mcp(
        "tools/call",
        {"name": "run_sparql", "arguments": {"query": "SELECT * WHERE {?s ?p ?o}"}},
    )
    assert resp.status_code == 200, resp.text
    result = resp.json()["result"]
    assert not result.get("isError")
    assert json.loads(result["content"][0]["text"]) == {"rows": [{"n": 1}], "count": 1}
    assert seen["role"] == "reader"
    assert seen["arguments"] == {"query": "SELECT * WHERE {?s ?p ?o}"}
    assert "run_crawler" not in seen["allow"]


def test_reader_cannot_call_an_action_tool(mcp, monkeypatch) -> None:
    from open_pulse.gui.hub import mcp_server

    ran: list[str] = []
    monkeypatch.setattr(
        mcp_server.ai_tools, "run_tool", lambda name, *a, **k: ran.append(name) or {}
    )
    resp = mcp("tools/call", {"name": "run_crawler", "arguments": {"seeds": ["x"]}})
    assert resp.status_code == 200, resp.text
    assert resp.json()["result"]["isError"] is True
    assert ran == []


def test_tool_errors_are_reported_not_raised(mcp, monkeypatch) -> None:
    from open_pulse.gui.hub import mcp_server

    def boom(name, arguments, **_kw):
        raise mcp_server.ai_tools.ToolError("Only read queries are allowed.")

    monkeypatch.setattr(mcp_server.ai_tools, "run_tool", boom)
    resp = mcp("tools/call", {"name": "run_sparql", "arguments": {"query": "x"}})
    result = resp.json()["result"]
    assert result["isError"] is True
    assert "read queries" in result["content"][0]["text"]
