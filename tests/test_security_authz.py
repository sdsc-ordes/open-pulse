"""Authorization / hardening regression tests for the hub.

Covers the role gates (admin vs reader vs ``HUB_READONLY`` vs anonymous with
``HUB_PUBLIC_KNOWLEDGE``), the docker-socket-backed routes' input confinement,
session lifetime + revocation, the failed-credential throttle, the login
redirect sanitiser and the per-token named-graph scope.

Docker, the crawler and the LLM are always mocked — nothing here talks to a
real container or network service.
"""

from __future__ import annotations

import base64
import dataclasses
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

fastapi = pytest.importorskip("fastapi")
pytest.importorskip("docker")

# Module-level so FastAPI can resolve the (stringified) ``request: Request``
# annotation on the probe endpoints defined inside the fixture.
Request = fastapi.Request

ADMIN_PW = "test-only-password"  # same value tests/test_routes_stats.py uses
READER_PW = "test-only-reader"


@pytest.fixture(autouse=True)
def _hub_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    """``auth`` calls ``load_settings()`` at import time and refuses to start
    without ``HUB_AUTH`` — set it before the lazy imports below."""
    monkeypatch.setenv("HUB_AUTH", ADMIN_PW)


@pytest.fixture()
def hub(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """A minimal app with the routers under test + helpers to tweak settings.

    Settings are frozen at import, so tests swap the module-level objects
    instead of relying on env vars (another test module may have imported
    ``auth`` first)."""
    from fastapi import Depends, FastAPI
    from fastapi.testclient import TestClient

    from open_pulse.gui.hub import auth, tokens
    from open_pulse.gui.hub.knowledge import stores
    from open_pulse.gui.hub.routes import (
        admin,
        ai,
        crawler,
        login,
        pipeline,
        services,
        stack,
        system,
    )
    from open_pulse.gui.hub.routes import hub as hub_routes

    base = dataclasses.replace(
        auth._SETTINGS,
        auth_token=ADMIN_PW,
        auth_token_reader=READER_PW,
        data_dir=tmp_path / "hub",
        read_only=False,
        public_knowledge=False,
    )
    monkeypatch.setattr(auth, "_SETTINGS", base)
    monkeypatch.setattr(tokens, "_SETTINGS", base)
    monkeypatch.setattr(auth, "_SESSIONS", {})
    monkeypatch.setattr(auth, "_FAILURES", {})

    app = FastAPI()
    for mod in (admin, ai, crawler, login, pipeline, services, stack, system):
        app.include_router(mod.router)
    app.include_router(hub_routes.api)

    # Sync ``def`` handler (runs in the threadpool) that reports the graph
    # ceiling it can see — proves the scope set by the auth dependency
    # reaches a threadpool endpoint.
    @app.get("/_scope", dependencies=[Depends(auth.require_auth)])
    def _scope(request: Request) -> dict[str, Any]:
        return {
            "graphs": list(stores.get_scope_graphs()),
            "role": request.state.user_role,
        }

    @app.get("/_scope_public", dependencies=[Depends(auth.maybe_require_auth)])
    def _scope_public() -> dict[str, Any]:
        return {"graphs": list(stores.get_scope_graphs())}

    class Hub:
        def __init__(self) -> None:
            self.app = app
            self.auth = auth
            self.tokens = tokens
            self.client = TestClient(app, follow_redirects=False)

        def set(self, **changes: Any) -> None:
            new = dataclasses.replace(auth._SETTINGS, **changes)
            monkeypatch.setattr(auth, "_SETTINGS", new)
            monkeypatch.setattr(tokens, "_SETTINGS", new)

        def new_client(self, **kw: Any) -> TestClient:
            return TestClient(app, follow_redirects=False, **kw)

    return Hub()


def _basic(password: str, user: str = "x") -> dict[str, str]:
    raw = base64.b64encode(f"{user}:{password}".encode()).decode()
    return {"Authorization": f"Basic {raw}"}


ADMIN = _basic(ADMIN_PW)
READER = _basic(READER_PW)


class FakeCli:
    """Stand-in for the ``open-pulse-cli`` container."""

    def __init__(self, rc: int = 0, out: bytes = b"") -> None:
        self.attrs = {"Config": {"WorkingDir": "/workspace"}}
        self.calls: list[list[str]] = []
        self.rc = rc
        self.out = out

    def exec_run(self, cmd: list[str], **_: Any) -> tuple[int, bytes]:
        self.calls.append(list(cmd))
        return self.rc, self.out


# ── 1. mutating endpoints need a writable caller ───────────────────────────


class _FakeUpstream:
    def __init__(self) -> None:
        self.status_code = 200
        self.content = b'{"ok": true}'
        self.headers = {"content-type": "application/json"}


def _fake_async_client(calls: list[tuple[str, str]]):
    class _Client:
        def __init__(self, *a: Any, **kw: Any) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc: object) -> None:
            return None

        async def request(self, method: str, url: str, **kw: Any) -> _FakeUpstream:
            calls.append((method, url))
            return _FakeUpstream()

    return _Client


@pytest.fixture()
def crawler_upstream(hub, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    from open_pulse.gui.hub.routes import crawler

    calls: list[tuple[str, str]] = []
    monkeypatch.setenv("CRAWLER_API_TOKEN", "test-bearer")
    monkeypatch.setattr(crawler.httpx, "AsyncClient", _fake_async_client(calls))
    return calls


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_crawler_proxy_refuses_reader_writes(hub, crawler_upstream, method) -> None:
    r = hub.client.request(method, "/api/crawler/api/v1/crawl", headers=READER)
    assert r.status_code == 403
    assert crawler_upstream == []


def test_crawler_proxy_reader_can_read_admin_can_write(hub, crawler_upstream) -> None:
    assert hub.client.get("/api/crawler/api/v1/jobs", headers=READER).status_code == 200
    assert (
        hub.client.post("/api/crawler/api/v1/crawl", headers=ADMIN).status_code == 200
    )
    assert [m for m, _ in crawler_upstream] == ["GET", "POST"]


def test_crawler_proxy_honours_readonly_mode(hub, crawler_upstream) -> None:
    hub.set(read_only=True)
    r = hub.client.post("/api/crawler/api/v1/crawl", headers=ADMIN)
    assert r.status_code == 403
    assert crawler_upstream == []


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/api/crawler/jobs/abc/pause"),
        ("POST", "/api/crawler/jobs/abc/resume"),
        ("POST", "/api/crawler/jobs/abc/cancel"),
        ("DELETE", "/api/crawler/jobs/abc"),
    ],
)
def test_crawler_job_controls_refuse_reader(hub, method, path) -> None:
    assert hub.client.request(method, path, headers=READER).status_code == 403


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/api/hub/enrich/github.com/org/repo"),
        ("POST", "/api/hub/wanted/1/resolve"),
        ("DELETE", "/api/hub/wanted/1"),
    ],
)
def test_hub_mutations_not_opened_by_public_knowledge(
    hub, monkeypatch: pytest.MonkeyPatch, method, path
) -> None:
    from open_pulse.gui.hub.routes import hub as hub_routes

    fired: list[str] = []
    monkeypatch.setattr(
        hub_routes.enrich_mod, "enrich", lambda url: fired.append(url) or None
    )
    monkeypatch.setattr(
        hub_routes.wanted, "mark_resolved", lambda *a: fired.append("resolve")
    )
    monkeypatch.setattr(
        hub_routes.wanted, "delete_wanted", lambda *a: fired.append("delete")
    )
    hub.set(public_knowledge=True)
    assert hub.client.request(method, path).status_code == 401
    assert hub.client.request(method, path, headers=READER).status_code == 403
    assert fired == []


def test_hub_wanted_mutation_allowed_for_admin(
    hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    from open_pulse.gui.hub.routes import hub as hub_routes

    fired: list[int] = []
    monkeypatch.setattr(
        hub_routes.wanted, "delete_wanted", lambda _dir, wid: fired.append(wid)
    )
    r = hub.client.delete("/api/hub/wanted/7", headers=ADMIN)
    assert r.status_code == 200
    assert fired == [7]


def _tool_call(name: str, args: str = "{}") -> dict[str, Any]:
    return {
        "id": "call_1",
        "type": "function",
        "function": {"name": name, "arguments": args},
    }


def test_tool_executor_refuses_tools_outside_the_allowed_set(
    hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    from open_pulse.gui.hub.routes import ai

    ran: list[str] = []
    monkeypatch.setattr(
        ai, "run_tool", lambda name, args, **_kw: ran.append(name) or {"ok": 1}
    )

    refused = ai._execute_tool_safely(_tool_call("run_crawler"), {"run_sparql"})
    assert "not enabled" in refused["error"]
    # Deny-all default: forgetting to pass the set must not open everything.
    assert "error" in ai._execute_tool_safely(_tool_call("run_sparql"))
    assert ran == []

    assert ai._execute_tool_safely(_tool_call("run_sparql"), {"run_sparql"}) == {
        "ok": 1
    }
    assert ran == ["run_sparql"]


def _fake_llm(tool_name: str, bodies: list[dict[str, Any]]):
    """An OpenAI-compatible stream: first turn asks for ``tool_name``, the
    second answers in plain text."""
    turns = [
        [
            {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {"name": tool_name, "arguments": "{}"},
                                }
                            ]
                        }
                    }
                ]
            },
            {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
        ],
        [{"choices": [{"delta": {"content": "done"}, "finish_reason": "stop"}]}],
    ]

    class _Resp:
        status_code = 200

        def __init__(self, frames: list[dict[str, Any]]) -> None:
            self._frames = frames

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc: object) -> None:
            return None

        async def aiter_text(self):
            for f in self._frames:
                yield f"data: {json.dumps(f)}\n\n"

    class _Client:
        def __init__(self, *a: Any, **kw: Any) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc: object) -> None:
            return None

        def stream(self, method: str, url: str, **kw: Any) -> _Resp:
            bodies.append(kw["json"])
            return _Resp(turns[min(len(bodies) - 1, len(turns) - 1)])

    return _Client


def _chat(hub, monkeypatch, headers, tool_name, **payload) -> tuple[list, list, str]:
    from open_pulse.gui.hub.routes import ai

    bodies: list[dict[str, Any]] = []
    ran: list[str] = []
    monkeypatch.setattr(ai.httpx, "AsyncClient", _fake_llm(tool_name, bodies))
    monkeypatch.setattr(
        ai, "run_tool", lambda name, args, **_kw: ran.append(name) or {"ok": 1}
    )
    monkeypatch.setattr(ai, "_base_url", lambda: "http://llm.invalid/v1")
    monkeypatch.setattr(ai, "_headers", lambda key=None: {})
    monkeypatch.setattr(
        ai,
        "runtime_tools_spec",
        lambda allow=None: [
            {"type": "function", "function": {"name": n}}
            for n in ("run_sparql", "extract_metadata", "run_crawler")
            if allow is None or n in allow
        ],
    )
    body = {
        "messages": [{"role": "user", "content": "hi"}],
        "model": "m",
        "tools_enabled": True,
        **payload,
    }
    r = hub.client.post("/api/ai/chat", json=body, headers=headers)
    assert r.status_code == 200
    return bodies, ran, r.text


def test_chat_reader_cannot_run_action_tools(hub, monkeypatch) -> None:
    bodies, ran, text = _chat(hub, monkeypatch, READER, "run_crawler")
    offered = [t["function"]["name"] for t in bodies[0]["tools"]]
    assert offered == ["run_sparql"]
    assert ran == []
    assert "not enabled" in text


def test_chat_admin_can_run_action_tools_unless_readonly(hub, monkeypatch) -> None:
    _, ran, _ = _chat(hub, monkeypatch, ADMIN, "run_crawler")
    assert ran == ["run_crawler"]
    hub.set(read_only=True)
    _, ran, text = _chat(hub, monkeypatch, ADMIN, "run_crawler")
    assert ran == []
    assert "not enabled" in text


def test_chat_enforces_tool_names_allow_list_on_execution(hub, monkeypatch) -> None:
    # The model asks for a tool the client did not tick — must not run.
    _, ran, text = _chat(
        hub, monkeypatch, ADMIN, "run_crawler", tool_names=["run_sparql"]
    )
    assert ran == []
    assert "not enabled" in text


@pytest.fixture()
def agent_dir(hub, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    from open_pulse.gui.hub.routes import ai

    d = tmp_path / "agent-files"
    monkeypatch.setattr(ai, "AGENT_FILES_DIR", d)
    return d


def test_agent_files_reader_cannot_upload_or_delete(hub, agent_dir: Path) -> None:
    agent_dir.mkdir()
    (agent_dir / "keep.txt").write_text("x")
    r = hub.client.post(
        "/api/ai/files", files={"file": ("a.txt", b"hello")}, headers=READER
    )
    assert r.status_code == 403
    r = hub.client.delete("/api/ai/files/keep.txt", headers=READER)
    assert r.status_code == 403
    assert (agent_dir / "keep.txt").exists()
    # Listing stays available to readers.
    assert hub.client.get("/api/ai/files", headers=READER).status_code == 200


def test_agent_files_upload_is_confined_and_capped(
    hub, agent_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from open_pulse.gui.hub.routes import ai

    r = hub.client.post(
        "/api/ai/files",
        files={"file": ("../../../etc/evil.txt", b"hello")},
        headers=ADMIN,
    )
    assert r.status_code == 200
    assert Path(r.json()["path"]).parent == agent_dir
    assert [p.name for p in agent_dir.iterdir()] == ["evil.txt"]

    # Total-size quota: 5 bytes used, 3 left.
    monkeypatch.setattr(ai, "_MAX_TOTAL_BYTES", 8)
    r = hub.client.post(
        "/api/ai/files", files={"file": ("big.txt", b"123456")}, headers=ADMIN
    )
    assert r.status_code == 413
    assert not (agent_dir / "big.txt").exists()

    # File-count cap.
    monkeypatch.setattr(ai, "_MAX_FILES", 1)
    r = hub.client.post("/api/ai/files", files={"file": ("b.txt", b"1")}, headers=ADMIN)
    assert r.status_code == 413

    r = hub.client.delete("/api/ai/files/evil.txt", headers=ADMIN)
    assert r.status_code == 200
    assert list(agent_dir.iterdir()) == []


def test_agent_file_delete_does_not_follow_symlinks(
    hub, agent_dir: Path, tmp_path: Path
) -> None:
    agent_dir.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("precious")
    (agent_dir / "link").symlink_to(outside)
    r = hub.client.delete("/api/ai/files/link", headers=ADMIN)
    assert r.status_code == 200
    assert outside.exists()
    assert not (agent_dir / "link").is_symlink()


# ── 2. docker-socket-backed routes ─────────────────────────────────────────


@pytest.fixture()
def cli(hub, monkeypatch: pytest.MonkeyPatch) -> FakeCli:
    from open_pulse.gui.hub.routes import pipeline, stack

    fake = FakeCli(out=b"name: demo\n")
    monkeypatch.setattr(pipeline, "_cli_container", lambda: fake)
    monkeypatch.setattr(stack, "_cli_container", lambda: fake)
    return fake


@pytest.mark.parametrize(
    "path",
    [
        "/etc/secrets.yml",
        "/workspace/data/quests/../../.env.yml",
        "/workspace/data/quests/../other/x.yaml",
        "../../etc/x.yml",
        "/workspace/data/quests-evil/x.yml",
        "//workspace/data/x.yml",
    ],
)
def test_read_quest_confined_to_quests_dir(hub, cli: FakeCli, path: str) -> None:
    r = hub.client.get("/api/pipeline/quest", params={"path": path}, headers=ADMIN)
    assert r.status_code == 400
    assert cli.calls == []


def test_read_quest_reads_normalised_path_inside_quests_dir(hub, cli: FakeCli) -> None:
    r = hub.client.get(
        "/api/pipeline/quest",
        params={"path": "/workspace/data/quests/sub/../demo.yml"},
        headers=ADMIN,
    )
    assert r.status_code == 200
    assert r.json()["path"] == "/workspace/data/quests/demo.yml"
    assert cli.calls == [["cat", "/workspace/data/quests/demo.yml"]]
    # A bare name resolves against the quests dir.
    r = hub.client.get(
        "/api/pipeline/quest", params={"path": "demo.yml"}, headers=ADMIN
    )
    assert r.json()["path"] == "/workspace/data/quests/demo.yml"


@pytest.mark.parametrize(
    "params",
    [
        {"input_dir": "/dev", "input_filename": "zero"},
        {"input_dir": "/etc", "input_filename": "passwd"},
        {"input_dir": ".quest-artifacts/../..", "input_filename": "x.json"},
        {"input_dir": "/data/../etc", "input_filename": "shadow"},
        {"input_filename": "../../etc/passwd"},
        {"input_filename": "a/b.json"},
        {"input_filename": "a\\b.json"},
        {"input_filename": ".."},
    ],
)
def test_frontier_preview_rejects_paths_outside_roots(
    hub, cli: FakeCli, params: dict[str, str]
) -> None:
    r = hub.client.get("/api/pipeline/frontier-preview", params=params, headers=ADMIN)
    assert r.status_code == 400
    assert cli.calls == []


def test_frontier_preview_read_is_bounded(hub, cli: FakeCli) -> None:
    cli.out = json.dumps(
        {
            "repos": {
                "a/a": {"is_explored": True, "dependents": ["b/b", "c/c"]},
                "b/b": {"is_explored": False},
            }
        }
    ).encode()
    r = hub.client.get("/api/pipeline/frontier-preview", headers=ADMIN)
    assert r.status_code == 200
    body = r.json()
    assert body["path"] == "/workspace/.quest-artifacts/crawler-json/crawler-graph.json"
    assert body["frontier_size"] == 2
    (cmd,) = cli.calls
    # Time-bounded, regular files only, byte-capped — never a bare ``cat``.
    assert cmd[0] == "timeout"
    assert "test -f" in cmd[4] and "head -c" in cmd[4]
    assert cmd[-2] == body["path"]
    # /data is an accepted root too.
    r = hub.client.get(
        "/api/pipeline/frontier-preview",
        params={"input_dir": "/data/hub/graphs"},
        headers=ADMIN,
    )
    assert r.status_code == 200


def test_frontier_preview_oversized_file_is_refused(
    hub, cli: FakeCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    from open_pulse.gui.hub.routes import pipeline

    monkeypatch.setattr(pipeline, "_CLI_READ_MAX_BYTES", 4)
    monkeypatch.setitem(
        pipeline._read_file_in_cli_bounded.__kwdefaults__, "max_bytes", 4
    )
    cli.out = b"0" * 5
    r = hub.client.get("/api/pipeline/frontier-preview", headers=ADMIN)
    assert r.status_code == 413


@pytest.mark.parametrize("run_id", ["../../x", "a*", "a/b", ""])
def test_run_endpoints_reject_malformed_run_id(hub, cli: FakeCli, run_id: str) -> None:
    r = hub.client.post(
        "/api/pipeline/run-stop", params={"run_id": run_id}, headers=ADMIN
    )
    assert r.status_code == 400
    r = hub.client.get(
        "/api/pipeline/run-status", params={"run_id": run_id}, headers=ADMIN
    )
    assert r.status_code == 400
    assert cli.calls == []


@pytest.mark.parametrize(
    ("rc", "signalled", "removed"),
    [(0, True, True), (3, False, True), (4, False, True), (5, True, False)],
)
def test_run_stop_verifies_process_and_cleans_pid_file(
    hub, cli: FakeCli, rc: int, signalled: bool, removed: bool
) -> None:
    from open_pulse.gui.hub.routes import pipeline

    pid_file = pipeline._runs_dir() / "demo__abc123def456.pid"
    pid_file.write_text("4242\n")
    cli.rc = rc
    r = hub.client.post(
        "/api/pipeline/run-stop", params={"run_id": "abc123def456"}, headers=ADMIN
    )
    assert r.status_code == 200
    body = r.json()
    assert body["signalled"] is signalled
    assert body["pid_file_removed"] is removed
    assert pid_file.exists() is (not removed)
    script = cli.calls[0][-1]
    # The check and the kill happen in one exec, check first.
    assert script.index("/proc/$pid/cmdline") < script.index("kill -TERM")
    assert "/data/hub/runs/demo__abc123def456.log" in script


@pytest.mark.skipif(
    shutil.which("bash") is None or not Path("/proc/self/cmdline").exists(),
    reason="needs bash + procfs",
)
def test_stop_script_only_signals_the_matching_quest_run(tmp_path: Path) -> None:
    """Run the real bash against real processes: an unrelated process that
    inherited the PID survives; the quest runner writing to this run's log is
    stopped; a look-alike writing to another log is left alone."""
    from open_pulse.gui.hub.routes import pipeline

    log = tmp_path / "demo__abc.log"
    other_log = tmp_path / "demo__zzz.log"

    def run(pid: int, log_path: Path) -> int:
        script = pipeline._stop_script(str(pid), "TERM", str(log_path))
        return subprocess.run(
            ["bash", "-c", script], capture_output=True, check=False
        ).returncode

    def spawn(argv0: str, stdout: Any) -> subprocess.Popen:
        # A Python sleeper under a fake argv[0], not `sleep`: a multicall
        # coreutils (Nix) picks the program from argv[0] and exits at once.
        # Popen returns once the exec has happened, so cmdline is in place.
        return subprocess.Popen(
            [argv0, "-c", "import time; time.sleep(30)"],
            executable=sys.executable,
            stdout=stdout,
        )

    unrelated = spawn("unrelated-daemon", subprocess.DEVNULL)
    with log.open("wb") as fh, other_log.open("wb") as other_fh:
        quest = spawn("open-pulse quest start --config q.yml", fh)
        lookalike = spawn("open-pulse quest start --config q.yml", other_fh)
    procs = [unrelated, quest, lookalike]
    try:
        assert run(unrelated.pid, log) == 4
        assert unrelated.poll() is None
        assert run(lookalike.pid, log) == 4
        assert lookalike.poll() is None
        assert run(quest.pid, log) == 0
        assert quest.wait(timeout=5) != 0
        assert run(quest.pid, log) == 3  # already gone
    finally:
        for p in procs:
            if p.poll() is None:
                p.kill()
            p.wait()


class _FakeContainer:
    def __init__(self, name: str) -> None:
        self.name = name
        self.status = "running"
        self.actions: list[str] = []

    def logs(self, **_: Any) -> bytes:
        return b"log line"

    def restart(self) -> None:
        self.actions.append("restart")

    def reload(self) -> None:
        return None


class _FakeDocker:
    def __init__(self, by_ref: dict[str, _FakeContainer]) -> None:
        self.by_ref = by_ref
        self.lookups: list[str] = []
        self.containers = self

    def get(self, ref: str) -> _FakeContainer:
        from docker.errors import NotFound

        self.lookups.append(ref)
        if ref not in self.by_ref:
            raise NotFound(ref)
        return self.by_ref[ref]


def test_docker_client_only_touches_stack_containers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from open_pulse.gui.hub import docker_client

    foreign = _FakeContainer("portainer")
    ours = _FakeContainer("open-pulse-hub")
    # An id-like ref that passes the name filter but resolves to a foreign
    # container must still be refused.
    fake = _FakeDocker(
        {"portainer": foreign, "open-pulse-hub": ours, "nginx-deadbeef": foreign}
    )
    monkeypatch.setattr(docker_client, "_client", lambda: fake)

    assert "not found" in docker_client.tail_logs("portainer")
    assert docker_client.container_action("portainer", "restart")["ok"] is False
    assert fake.lookups == []  # refused before asking the daemon
    assert "not found" in docker_client.tail_logs("nginx-deadbeef")
    assert docker_client.container_action("nginx-deadbeef", "restart")["ok"] is False
    assert foreign.actions == []

    assert docker_client.tail_logs("open-pulse-hub") == "log line"
    assert docker_client.container_action("open-pulse-hub", "restart")["ok"] is True
    assert ours.actions == ["restart"]


READER_FORBIDDEN_GETS = [
    "/api/services/open-pulse-hub/logs",
    "/api/stack/ps",
    "/api/admin/resources",
    "/api/pipeline/quests",
    "/api/pipeline/quest?path=/workspace/data/quests/demo.yml",
    "/api/pipeline/run-status?run_id=abc123",
    "/api/pipeline/runs",
    "/api/pipeline/run-by-job?job_id=12345678",
    "/api/pipeline/frontier-preview",
    "/api/pipeline/archives",
    "/api/pipeline/archives/x.zip/download",
]


@pytest.mark.parametrize("path", READER_FORBIDDEN_GETS)
def test_operator_reads_are_admin_only(hub, cli: FakeCli, path: str) -> None:
    assert hub.client.get(path).status_code == 401
    assert hub.client.get(path, headers=READER).status_code == 403
    assert cli.calls == []


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/api/services/open-pulse-hub/action"),
        ("POST", "/api/stack/up"),
        ("POST", "/api/stack/down"),
        ("POST", "/api/pipeline/run"),
        ("POST", "/api/pipeline/create"),
        ("POST", "/api/pipeline/run-stop?run_id=abc123"),
        ("DELETE", "/api/pipeline/quest?path=/workspace/data/quests/demo.yml"),
        ("DELETE", "/api/pipeline/archives/x.zip"),
    ],
)
def test_operator_actions_are_admin_only(hub, cli: FakeCli, method, path) -> None:
    r = hub.client.request(method, path, headers=READER, json={"action": "restart"})
    assert r.status_code == 403
    assert cli.calls == []


def test_admin_keeps_operator_reads(hub, cli: FakeCli, monkeypatch) -> None:
    from open_pulse.gui.hub.routes import admin

    monkeypatch.setattr(admin, "_gather", lambda: {"ok": True})
    monkeypatch.setattr(admin, "_CACHE", {"at": 0.0, "data": None})
    assert hub.client.get("/api/admin/resources", headers=ADMIN).json() == {"ok": True}
    assert hub.client.get("/api/stack/ps", headers=ADMIN).status_code == 200
    assert hub.client.get("/api/pipeline/runs", headers=ADMIN).status_code == 200
    # Admin-only *views* ignore HUB_READONLY (they change nothing).
    hub.set(read_only=True)
    assert hub.client.get("/api/stack/ps", headers=ADMIN).status_code == 200


# ── 3. sessions + throttle ─────────────────────────────────────────────────


def _login(hub, password: str, client=None):
    client = client or hub.client
    return client.post("/login", data={"password": password, "next": "/hub/"})


def test_basic_auth_does_not_mint_sessions(hub) -> None:
    for _ in range(5):
        r = hub.client.get("/_scope", headers=ADMIN)
        assert r.status_code == 200
        assert "set-cookie" not in r.headers
    assert hub.auth._SESSIONS == {}


def test_session_expires_server_side(hub) -> None:
    assert _login(hub, ADMIN_PW).status_code == 303
    assert hub.client.get("/_scope").json()["role"] == "admin"
    (cookie,) = hub.auth._SESSIONS
    role, token_id, expires_at = hub.auth._SESSIONS[cookie]
    assert expires_at == pytest.approx(time.time() + 12 * 3600, abs=60)

    # The browser still holds (and sends) the cookie; only the server-side
    # entry has run out.
    hub.auth._SESSIONS[cookie] = (role, token_id, time.time() - 1)
    assert hub.client.get("/_scope").status_code == 401
    assert hub.auth._SESSIONS == {}
    assert hub.auth.session_role(cookie) is None


def test_session_store_is_capped(hub, monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import Response

    monkeypatch.setattr(hub.auth, "_MAX_SESSIONS", 3)
    issued = [hub.auth.issue_session(Response(), "reader") for _ in range(5)]
    assert len(hub.auth._SESSIONS) == 3
    assert hub.auth.session_role(issued[0]) is None  # oldest evicted
    assert hub.auth.session_role(issued[-1]) == "reader"


def test_revoking_a_token_kills_its_sessions(hub) -> None:
    tok = hub.tokens.create_token("alice")
    other = hub.tokens.create_token("bob")
    alice, bob = hub.new_client(), hub.new_client()
    assert _login(hub, tok["token"], alice).status_code == 303
    assert _login(hub, other["token"], bob).status_code == 303
    assert alice.get("/_scope").json()["role"] == "reader"

    assert hub.tokens.revoke_token(tok["id"]) is True
    assert alice.get("/_scope").status_code == 401
    assert alice.get("/_scope", headers=_basic(tok["token"])).status_code == 401
    assert bob.get("/_scope").status_code == 200


def test_revocation_is_rechecked_on_lookup(hub) -> None:
    """Even if the purge hook were bypassed (e.g. the row is revoked straight
    in the DB), a session whose token is no longer active is refused."""
    tok = hub.tokens.create_token("carol")
    assert _login(hub, tok["token"]).status_code == 303
    conn = hub.tokens._conn()
    conn.execute(
        "UPDATE reader_tokens SET revoked_at = datetime('now') WHERE id = ?",
        (tok["id"],),
    )
    conn.commit()
    conn.close()
    assert len(hub.auth._SESSIONS) == 1
    assert hub.client.get("/_scope").status_code == 401
    assert hub.auth._SESSIONS == {}


def test_basic_auth_failures_are_throttled(
    hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    limit = hub.auth._THROTTLE_MAX_FAILURES
    for _ in range(limit):
        assert hub.client.get("/_scope", headers=_basic("nope")).status_code == 401
    r = hub.client.get("/_scope", headers=_basic("nope"))
    assert r.status_code == 429
    assert int(r.headers["retry-after"]) > 0
    # Locked out means locked out — a correct guess is not evaluated either.
    assert hub.client.get("/_scope", headers=ADMIN).status_code == 429
    # …and the login form shares the same counter.
    r = _login(hub, ADMIN_PW)
    assert r.status_code == 303 and "error=1" in r.headers["location"]
    assert hub.auth._SESSIONS == {}

    # A different client address is unaffected.
    elsewhere = hub.new_client(client=("203.0.113.9", 4000))
    assert elsewhere.get("/_scope", headers=ADMIN).status_code == 200

    # The lock lifts once the window has passed.
    real = time.time
    monkeypatch.setattr(
        hub.auth.time, "time", lambda: real() + hub.auth._THROTTLE_WINDOW_SECONDS + 1
    )
    assert hub.client.get("/_scope", headers=ADMIN).status_code == 200


def test_login_failures_are_throttled_and_sessions_survive(hub) -> None:
    signed_in = hub.new_client()
    assert _login(hub, ADMIN_PW, signed_in).status_code == 303
    for _ in range(hub.auth._THROTTLE_MAX_FAILURES):
        assert "error=1" in _login(hub, "nope").headers["location"]
    r = _login(hub, ADMIN_PW)
    assert "error=1" in r.headers["location"]
    assert "retry-after" in r.headers
    # An existing session from the same address keeps working; requests with
    # no credential at all are never counted.
    assert signed_in.get("/_scope").status_code == 200
    assert hub.new_client().get("/_scope").status_code == 401


def test_throttle_table_is_bounded(hub, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hub.auth, "_THROTTLE_MAX_KEYS", 50)
    for i in range(500):
        hub.auth.throttle_record_failure(f"198.51.100.{i}")
    assert len(hub.auth._FAILURES) <= 50


def _store_auth(client, password: str | None, forwarded: str | None = None):
    headers = _basic(password, "reader") if password is not None else {}
    if forwarded:
        headers["X-Forwarded-For"] = forwarded
    return client.get("/api/v1/system/store-auth", headers=headers)


def test_store_auth_throttle_is_per_forwarded_client(hub, monkeypatch) -> None:
    monkeypatch.setenv("SPARQL_READER_AUTH", "reader/store-pw")
    tok = hub.tokens.create_token("sparql-user")
    # All calls arrive from ONE peer — the SPARQL proxy container.
    proxy = hub.new_client(client=("172.18.0.7", 5555))
    limit = hub.auth._THROTTLE_MAX_FAILURES

    # The browser's credential-less first hit is a 401, never a strike.
    for _ in range(limit * 2):
        assert _store_auth(proxy, None, "198.51.100.1").status_code == 401

    for _ in range(limit):
        assert _store_auth(proxy, "wrong", "198.51.100.1").status_code == 401
    assert _store_auth(proxy, "wrong", "198.51.100.1").status_code == 429
    # While locked, guessable secrets are not evaluated for that client…
    assert _store_auth(proxy, ADMIN_PW, "198.51.100.1").status_code == 429
    # …but an unguessable DB reader token still is (shared-NAT bystander).
    assert _store_auth(proxy, tok["token"], "198.51.100.1").status_code == 204

    # Every other client behind the same proxy IP is untouched, as is the
    # hub's own internal connection (store password, no/other forwarded IP).
    assert _store_auth(proxy, "wrong", "198.51.100.2").status_code == 401
    assert _store_auth(proxy, READER_PW, "198.51.100.2").status_code == 204
    assert _store_auth(proxy, ADMIN_PW, "198.51.100.3").status_code == 204
    assert _store_auth(proxy, "store-pw", "172.18.0.4").status_code == 204
    assert _store_auth(proxy, "store-pw").status_code == 204
    # Correct credentials never accumulate strikes, however many requests.
    for _ in range(limit * 3):
        assert _store_auth(proxy, tok["token"], "198.51.100.4").status_code == 204
    # store-auth strikes don't lock the hub's own login for the proxy's IP.
    assert proxy.get("/_scope", headers=ADMIN).status_code == 200


def test_store_auth_ignores_forwarded_header_from_public_peers(hub) -> None:
    """A direct caller on a public address can't dodge the throttle by
    rotating ``X-Forwarded-For``."""
    direct = hub.new_client(client=("8.8.8.8", 5555))
    limit = hub.auth._THROTTLE_MAX_FAILURES
    for i in range(limit):
        assert _store_auth(direct, "wrong", f"198.51.100.{i}").status_code == 401
    assert _store_auth(direct, "wrong", "198.51.100.200").status_code == 429


# ── 4. open redirect ───────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "raw",
    [
        "/\\evil.example.com",
        "\\\\evil.example.com",
        "/\\/evil.example.com",
        "//evil.example.com",
        "///evil.example.com",
        "/\t/evil.example.com",
        "/\n/evil.example.com",
        "/hub/\r\nSet-Cookie: x=1",
        "https://evil.example.com/",
        "javascript:alert(1)",
        "evil.example.com",
        "/x\x00y",
        "",
        None,
    ],
)
def test_safe_next_rejects_offsite_targets(hub, raw) -> None:
    from open_pulse.gui.hub.routes.login import _safe_next

    assert _safe_next(raw) == "/hub/"


@pytest.mark.parametrize(
    "raw",
    ["/hub/", "/hub/github.com/org/repo?graph=https://g.example/x&tab=1", "/agent"],
)
def test_safe_next_keeps_local_paths(hub, raw: str) -> None:
    from open_pulse.gui.hub.routes.login import _safe_next

    # ``://`` in a query string is still refused by the conservative filter.
    expected = "/hub/" if "://" in raw else raw
    assert _safe_next(raw) == expected


def test_login_redirects_are_safe_and_encoded(hub) -> None:
    r = hub.client.post(
        "/login", data={"password": "nope", "next": "/hub/x?a=1&error=0#frag"}
    )
    assert (
        r.headers["location"] == "/login?error=1&next=/hub/x%3Fa%3D1%26error%3D0%23frag"
    )
    r = hub.client.post(
        "/login", data={"password": ADMIN_PW, "next": "/\\evil.example.com"}
    )
    assert r.headers["location"] == "/hub/"


# ── 5. per-token graph scope on every authenticated request ────────────────

G1 = "https://graphs.example/one"
G2 = "https://graphs.example/two"


def test_token_scope_applies_to_threadpool_handlers(hub) -> None:
    scoped = hub.tokens.create_token("scoped", graphs=[G1, G2])
    full = hub.tokens.create_token("full")

    # Basic auth, sync ``def`` endpoint.
    r = hub.client.get("/_scope", headers=_basic(scoped["token"]))
    assert r.json() == {"graphs": [G1, G2], "role": "reader"}
    # Reset per request: the next callers on the same app/threadpool see
    # their own (empty) ceiling, not the previous one.
    for _ in range(20):
        assert hub.client.get("/_scope", headers=ADMIN).json()["graphs"] == []
        assert (
            hub.client.get("/_scope", headers=_basic(full["token"])).json()["graphs"]
            == []
        )
        assert hub.client.get("/_scope", headers=_basic(scoped["token"])).json()[
            "graphs"
        ] == [G1, G2]

    # Cookie session carries the same ceiling, and scope edits apply live.
    browser = hub.new_client()
    assert _login(hub, scoped["token"], browser).status_code == 303
    assert browser.get("/_scope").json()["graphs"] == [G1, G2]
    hub.tokens.set_scope(scoped["id"], [G2])
    assert browser.get("/_scope").json()["graphs"] == [G2]


def test_scope_via_maybe_require_auth(hub) -> None:
    scoped = hub.tokens.create_token("scoped", graphs=[G1])
    r = hub.client.get("/_scope_public", headers=_basic(scoped["token"]))
    assert r.json() == {"graphs": [G1]}
    assert hub.client.get("/_scope_public").status_code == 401
    hub.set(public_knowledge=True)
    assert hub.client.get("/_scope_public").json() == {"graphs": []}


# ── 6. host badge ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("url", "host"),
    [
        ("https://www.example.org/x", "example.org"),
        ("https://w3.org/TR", "w3.org"),
        ("https://www.w3.org/TR", "w3.org"),
        ("https://wiki.example.org", "wiki.example.org"),
        ("not a url", ""),
    ],
)
def test_url_host_strips_only_the_www_prefix(hub, url: str, host: str) -> None:
    from open_pulse.gui.hub.routes.hub import _url_host

    assert _url_host(url) == host
