"""Tests for ``open_pulse.gui.hub.appdb`` — the single owner of ``app.db``.

Covers the contract the five client modules rely on: every registered schema
is applied exactly once per database file per process (not on every call),
different files are migrated independently, concurrent first use is safe, and
the modules that moved onto it (tokens, console history + saved queries,
metrics history, the wanted backlog, deprecation hits) behave as before.
"""

from __future__ import annotations

import dataclasses
import sqlite3
import threading
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("docker")


@pytest.fixture(autouse=True)
def _hub_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    """The hub modules call ``load_settings()`` at import time, which refuses
    to start without ``HUB_AUTH`` — set it before the lazy imports below."""
    monkeypatch.setenv("HUB_AUTH", "test-only-password")


@pytest.fixture()
def appdb(monkeypatch: pytest.MonkeyPatch):
    """The module with a clean "already migrated" state, restored afterwards.

    The client modules are imported *before* the registry is swapped for a
    copy: they register at import time, and a registration made into the
    per-test copy would be thrown away with it at teardown."""
    from open_pulse.gui.hub import appdb as mod
    from open_pulse.gui.hub import deprecation, tokens  # noqa: F401
    from open_pulse.gui.hub.knowledge import wanted  # noqa: F401
    from open_pulse.gui.hub.routes import databases, stats  # noqa: F401

    monkeypatch.setattr(mod, "_STATE", {})
    monkeypatch.setattr(mod, "_SCHEMAS", dict(mod._SCHEMAS))
    return mod


@pytest.fixture()
def bare(appdb, monkeypatch: pytest.MonkeyPatch):
    """``appdb`` with an empty schema registry, for the registry unit tests."""
    monkeypatch.setattr(appdb, "_SCHEMAS", {})
    return appdb


@pytest.fixture()
def statements(appdb, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every SQL statement run on any connection ``appdb`` opens."""
    seen: list[str] = []
    lock = threading.Lock()
    real_open = appdb._open

    def traced(path: str) -> sqlite3.Connection:
        conn = real_open(path)

        def _trace(stmt: str) -> None:
            with lock:
                seen.append(stmt)

        conn.set_trace_callback(_trace)
        return conn

    monkeypatch.setattr(appdb, "_open", traced)
    return seen


def _ddl(stmts: list[str]) -> list[str]:
    return [
        s
        for s in stmts
        if s.lstrip().upper().startswith(("CREATE", "ALTER", "PRAGMA TABLE_INFO"))
    ]


@pytest.fixture()
def hub(appdb, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """The five client modules, all pointed at a temp data dir."""
    from open_pulse.gui.hub import auth, deprecation, tokens
    from open_pulse.gui.hub.knowledge import wanted
    from open_pulse.gui.hub.routes import databases, stats

    settings = dataclasses.replace(auth._SETTINGS, data_dir=tmp_path / "hub")
    monkeypatch.setattr(auth, "_SETTINGS", settings)
    monkeypatch.setattr(tokens, "_SETTINGS", settings)
    monkeypatch.setattr(deprecation, "_SETTINGS", settings)
    monkeypatch.setattr(tokens, "_last_prune", None)

    class _Hub:
        pass

    h = _Hub()
    h.appdb, h.settings, h.data_dir = appdb, settings, settings.data_dir
    h.tokens, h.deprecation, h.wanted = tokens, deprecation, wanted
    h.databases, h.stats = databases, stats
    return h


# ── the registry ───────────────────────────────────────────────────────────
def test_schema_runs_once_per_path(bare, tmp_path: Path) -> None:
    calls: list[str] = []

    def ensure(conn: sqlite3.Connection) -> None:
        calls.append("x")
        conn.execute("CREATE TABLE IF NOT EXISTS t (v INTEGER)")

    bare.register_schema("t", ensure)
    for i in range(5):
        conn = bare.connect(tmp_path)
        try:
            conn.execute("INSERT INTO t VALUES (?)", (i,))
            conn.commit()
        finally:
            conn.close()
    assert calls == ["x"]
    conn = bare.connect(tmp_path)
    try:
        assert conn.execute("SELECT count(*) FROM t").fetchone() == (5,)
    finally:
        conn.close()


def test_each_path_is_migrated(bare, tmp_path: Path) -> None:
    seen: list[str] = []

    def ensure(conn: sqlite3.Connection) -> None:
        seen.append(conn.execute("PRAGMA database_list").fetchone()[2])
        conn.execute("CREATE TABLE IF NOT EXISTS t (v INTEGER)")

    bare.register_schema("t", ensure)
    a, b = tmp_path / "a", tmp_path / "nested" / "b"
    for d in (a, b, a, b):
        conn = bare.connect(d)
        conn.execute("SELECT * FROM t").fetchall()
        conn.close()
    assert seen == [str(a / "app.db"), str(b / "app.db")]
    assert bare.db_path(a) == a / "app.db"


def test_connections_are_independent_and_configurable(bare, tmp_path: Path) -> None:
    c1 = bare.connect(tmp_path)
    c2 = bare.connect(tmp_path, row_factory=sqlite3.Row)
    try:
        assert c1 is not c2
        assert c1.row_factory is None
        assert c1.execute("SELECT 1 AS one").fetchone() == (1,)
        assert c2.execute("SELECT 1 AS one").fetchone()["one"] == 1
        # No pragmas are imposed: SQLite's default rollback journal.
        assert c1.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    finally:
        c1.close()
        c2.close()


def test_schema_registered_late_is_applied_on_next_connect(
    bare, tmp_path: Path
) -> None:
    calls: list[str] = []
    bare.register_schema("a", lambda c: calls.append("a"))
    bare.connect(tmp_path).close()
    bare.register_schema("b", lambda c: calls.append("b"))
    bare.connect(tmp_path).close()
    bare.connect(tmp_path).close()
    assert calls == ["a", "b"]


def test_failed_schema_is_retried_and_others_are_kept(bare, tmp_path: Path) -> None:
    calls: list[str] = []
    fail = [True]

    def flaky(conn: sqlite3.Connection) -> None:
        calls.append("flaky")
        if fail[0]:
            raise sqlite3.OperationalError("boom")
        conn.execute("CREATE TABLE IF NOT EXISTS f (v INTEGER)")

    bare.register_schema("ok", lambda c: calls.append("ok"))
    bare.register_schema("flaky", flaky)
    with pytest.raises(sqlite3.OperationalError):
        bare.connect(tmp_path)
    fail[0] = False
    bare.connect(tmp_path).close()
    bare.connect(tmp_path).close()
    assert calls == ["ok", "flaky", "flaky"]


def test_replaced_database_file_is_migrated_again(bare, tmp_path: Path) -> None:
    """Deleting (or restoring over) ``app.db`` under a running hub must not
    leave it without tables until the next restart."""
    calls: list[str] = []

    def ensure(conn: sqlite3.Connection) -> None:
        calls.append("x")
        conn.execute("CREATE TABLE IF NOT EXISTS t (v INTEGER)")

    bare.register_schema("t", ensure)
    bare.connect(tmp_path).close()
    # Keep the old inode alive so the new file cannot reuse its number.
    (tmp_path / "app.db").rename(tmp_path / "app.db.old")
    conn = bare.connect(tmp_path)
    try:
        assert conn.execute("SELECT count(*) FROM t").fetchone() == (0,)
    finally:
        conn.close()
    assert calls == ["x", "x"]


def test_concurrent_first_use_migrates_once(bare, tmp_path: Path) -> None:
    calls: list[int] = []
    n = 16
    barrier = threading.Barrier(n)
    errors: list[BaseException] = []

    def ensure(conn: sqlite3.Connection) -> None:
        calls.append(threading.get_ident())
        conn.execute("CREATE TABLE t (v INTEGER)")  # not IF NOT EXISTS: a
        conn.execute("ALTER TABLE t ADD COLUMN w INTEGER")  # 2nd run would raise

    bare.register_schema("t", ensure)

    def worker(i: int) -> None:
        try:
            barrier.wait(timeout=10)
            conn = bare.connect(tmp_path, row_factory=sqlite3.Row)
            try:
                conn.execute("INSERT INTO t(v, w) VALUES (?, ?)", (i, i))
                conn.commit()
            finally:
                conn.close()
        except BaseException as e:  # noqa: BLE001 — surfaced via the assert below
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert errors == []
    assert len(calls) == 1
    conn = bare.connect(tmp_path)
    try:
        assert conn.execute("SELECT count(*) FROM t").fetchone() == (n,)
    finally:
        conn.close()


# ── the client modules, through appdb ──────────────────────────────────────
def test_all_five_modules_register_a_schema(hub) -> None:
    assert {"tokens", "deprecation", "databases", "stats", "wanted"} <= set(
        hub.appdb._SCHEMAS
    )


def test_hot_paths_run_no_ddl_after_first_use(hub, statements: list[str]) -> None:
    """``log_access`` (every reader-token request) and ``record_hit`` (ASGI
    middleware) used to re-run CREATE TABLE + PRAGMA table_info per call."""
    tok = hub.tokens.create_token("alice")
    first = len(_ddl(statements))
    assert first > 0, "first use should have created the schema"

    for _ in range(5):
        hub.tokens.log_access(tok["id"], "GET", "/api/hub/search?q=x")
        hub.deprecation.record_hit("/api/chaoss/v1/x", "/api/v1/metrics/chaoss/x")
        assert hub.tokens.match_token(tok["token"]) == tok["id"]
        hub.tokens.active_scope_graphs(tok["id"])
    hub.databases._log_history("duckdb", "select 1", row_count=1, error=None)
    hub.stats._persist_sample({})
    hub.wanted.list_wanted(hub.data_dir)

    assert len(_ddl(statements)) == first
    assert hub.tokens.list_tokens()[0]["calls"] == 5
    assert hub.deprecation.hits()[0]["count"] == 5


def test_real_schemas_are_idempotent_on_a_second_database(
    hub, tmp_path: Path, statements: list[str]
) -> None:
    """Two data dirs in one process each get the full schema."""
    expected = {
        "reader_tokens",
        "token_access",
        "token_rollup",
        "api_deprecation_hits",
        "saved_queries",
        "query_history",
        "metrics_history",
        "hub_wanted",
    }
    for d in (tmp_path / "one", tmp_path / "two"):
        conn = hub.appdb.connect(d)
        try:
            tables = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
        finally:
            conn.close()
        assert expected <= tables
    creates = [s for s in statements if "CREATE TABLE IF NOT EXISTS hub_wanted" in s]
    assert len(creates) == 2


def test_tokens_follow_a_swapped_settings_object(
    hub, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Tests (and nothing else) swap ``tokens._SETTINGS``; the database is
    resolved per call, so the swap takes effect and the new file is migrated."""
    a = hub.tokens.create_token("in-a")
    other = dataclasses.replace(hub.settings, data_dir=tmp_path / "elsewhere")
    monkeypatch.setattr(hub.tokens, "_SETTINGS", other)
    assert hub.tokens.list_tokens() == []
    assert hub.tokens.match_token(a["token"]) is None
    b = hub.tokens.create_token("in-b")
    assert (tmp_path / "elsewhere" / "app.db").exists()
    monkeypatch.setattr(hub.tokens, "_SETTINGS", hub.settings)
    assert [t["label"] for t in hub.tokens.list_tokens()] == ["in-a"]
    assert hub.tokens.match_token(b["token"]) is None


def test_tokens_lifecycle(hub) -> None:
    tok = hub.tokens.create_token("alice", graphs=["urn:g:1"])
    assert tok["token"].startswith("rdr_")
    assert hub.tokens.match_token(tok["token"]) == tok["id"]
    assert hub.tokens.token_scope_graphs(tok["id"]) == ("urn:g:1",)
    assert hub.tokens.set_scope(tok["id"], None) is True
    assert hub.tokens.active_scope_graphs(tok["id"]) == ()

    hub.tokens.log_access(tok["id"], "POST", "/api/databases/sparql/query")
    hub.databases._LOG_TOKEN_ID.set(tok["id"])
    try:
        hub.databases._log_history("sparql", "ASK {}", row_count=1, error=None)
    finally:
        hub.databases._LOG_TOKEN_ID.set(None)
    act = hub.tokens.token_activity(tok["id"])
    assert [(r["method"], r["kind"]) for r in act["recent"]] == [("POST", "sparql")]
    assert [q["query"] for q in act["queries"]] == ["ASK {}"]
    assert act["archived"] == {"calls": 0, "queries": 0}

    # Rows returned by the tokens connection are still name-addressable.
    conn = hub.tokens._conn()
    try:
        assert conn.execute("SELECT label FROM reader_tokens").fetchone()["label"] == (
            "alice"
        )
        conn.execute("UPDATE token_access SET ts = datetime('now', '-200 days')")
        conn.execute("UPDATE query_history SET ran_at = datetime('now', '-200 days')")
        conn.commit()
    finally:
        conn.close()
    assert hub.tokens.prune_old(90) == {"token_access": 1, "query_history": 1}
    assert hub.tokens.token_activity(tok["id"])["archived"] == {
        "calls": 1,
        "queries": 1,
    }

    assert hub.tokens.revoke_token(tok["id"]) is True
    assert hub.tokens.revoke_token(tok["id"]) is False
    assert hub.tokens.match_token(tok["token"]) is None
    assert hub.tokens.active_scope_graphs(tok["id"]) is None


def test_tokens_migrate_a_legacy_database(hub) -> None:
    """A pre-scope / pre-path ``app.db`` gains the columns, keeping its rows."""
    hub.data_dir.mkdir(parents=True)
    conn = sqlite3.connect(hub.data_dir / "app.db")
    conn.executescript(
        """
        CREATE TABLE reader_tokens (
            id INTEGER PRIMARY KEY AUTOINCREMENT, label TEXT NOT NULL,
            token_sha256 TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL DEFAULT (datetime('now')), revoked_at TEXT);
        CREATE TABLE token_access (
            id INTEGER PRIMARY KEY AUTOINCREMENT, token_id INTEGER NOT NULL,
            ts TEXT NOT NULL DEFAULT (datetime('now')),
            method TEXT NOT NULL, kind TEXT NOT NULL);
        CREATE TABLE query_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT, engine TEXT NOT NULL,
            query TEXT NOT NULL, ran_at TEXT NOT NULL DEFAULT (datetime('now')),
            row_count INTEGER, error TEXT);
        INSERT INTO reader_tokens(label, token_sha256) VALUES ('old', 'abc');
        INSERT INTO token_access(token_id, method, kind) VALUES (1, 'GET', 'hub');
        INSERT INTO query_history(engine, query) VALUES ('duckdb', 'select 1');
        """
    )
    conn.close()

    listed = hub.tokens.list_tokens()
    assert [(t["label"], t["calls"], t["scoped_graphs"]) for t in listed] == [
        ("old", 1, [])
    ]
    hub.tokens.log_access(1, "GET", "/hub/x")
    assert hub.tokens.token_activity(1)["recent"][0]["path"] == "/hub/x"
    hub.databases._log_history("duckdb", "select 2", row_count=1, error=None)
    conn = hub.databases._sqlite()
    try:
        assert conn.execute(
            "SELECT query, token_id FROM query_history ORDER BY id"
        ).fetchall() == [("select 1", None), ("select 2", None)]
    finally:
        conn.close()


def test_saved_queries_and_history(hub) -> None:
    assert hub.databases.list_saved() == {"saved": []}
    out = hub.databases.save_query({"name": "q", "engine": "duckdb", "query": "x"})
    assert out == {"ok": True, "name": "q", "engine": "duckdb"}
    hub.databases.save_query({"name": "q", "engine": "sparql", "query": "y"})
    saved = hub.databases.list_saved()["saved"]
    assert [(s["name"], s["engine"], s["query"]) for s in saved] == [
        ("q", "sparql", "y")
    ]

    hub.databases._log_history("duckdb", "select 1", row_count=3, error=None)
    hub.databases._log_history("cypher", "MATCH (n)", row_count=None, error="nope")
    conn = hub.databases._sqlite()
    try:
        rows = conn.execute(
            "SELECT engine, query, row_count, error, token_id "
            "FROM query_history ORDER BY id"
        ).fetchall()
    finally:
        conn.close()
    assert rows == [
        ("duckdb", "select 1", 3, None, None),
        ("cypher", "MATCH (n)", None, "nope", None),
    ]


def test_wanted_backlog(hub) -> None:
    w = hub.wanted
    row = w.record_miss(hub.data_dir, url="https://x.org/a", host="x.org", path="/a")
    assert (row.url, row.hits, row.resolved_at) == ("https://x.org/a", 1, None)
    again = w.record_miss(hub.data_dir, url="https://x.org/a", host="x.org", path="/a")
    assert (again.id, again.hits) == (row.id, 2)
    assert [r.id for r in w.list_wanted(hub.data_dir)] == [row.id]
    w.mark_resolved(hub.data_dir, row.id)
    assert w.list_wanted(hub.data_dir) == []
    assert len(w.list_wanted(hub.data_dir, include_resolved=True)) == 1
    w.delete_wanted(hub.data_dir, row.id)
    assert w.list_wanted(hub.data_dir, include_resolved=True) == []


def test_deprecation_hits(hub) -> None:
    d = hub.deprecation
    assert d.hits() == []
    d.record_hit("/api/chaoss/v1/a", "/api/v1/metrics/chaoss/a")
    d.record_hit("/api/chaoss/v1/a", "/api/v1/metrics/chaoss/a")
    d.record_hit("/api/chaoss/v1/b", "/api/v1/metrics/chaoss/b")
    got = d.hits()
    assert [(h["path"], h["count"]) for h in got] == [
        ("/api/chaoss/v1/a", 2),
        ("/api/chaoss/v1/b", 1),
    ]
    assert got[0]["canonical"] == "/api/v1/metrics/chaoss/a"


def test_deprecation_never_raises_when_the_database_is_unusable(
    hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(path: str) -> Any:
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(hub.appdb, "_open", broken)
    hub.deprecation.record_hit("/api/chaoss/v1/a", "/api/v1/metrics/chaoss/a")
    assert hub.deprecation.hits() == []
    hub.tokens.log_access(1, "GET", "/hub")


def test_metrics_history_roundtrip(hub) -> None:
    hub.stats._persist_sample({"services": {"total": 3}, "sparql": {"repos": 7}})
    out = hub.stats.history(range_="6h", bucket_seconds=0, start=None, end=None)
    assert out["count"] == 1
    assert out["samples"][0]["services_total"] == 3
    assert out["samples"][0]["sparql_repos"] == 7
    assert out["samples"][0]["ts"].endswith("Z")


# ── metrics history: range + retention cutoffs ─────────────────────────────
def _iso(dt: Any) -> str:
    """The format ``metrics_history.ts`` is stored in (``%Y-%m-%dT%H:%M:%fZ``)."""
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def _seed_history(hub, stamps: dict[str, Any]) -> None:
    conn = hub.stats._history_db()
    try:
        # ``services_total`` doubles as a label for the row.
        for i, ts in enumerate(stamps.values()):
            conn.execute(
                "INSERT INTO metrics_history(ts, services_total) VALUES (?, ?)",
                (_iso(ts), i),
            )
        conn.commit()
    finally:
        conn.close()


def test_history_range_cutoff_uses_the_stored_timestamp_format(hub) -> None:
    """Rows are stored as ``…T…Z``; the cutoff used to be ``datetime('now', ?)``
    (space separator), so the text comparison let through every row since
    00:00 UTC of the cutoff's date — ``range=1h`` could return a whole day."""
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    midnight = (now - timedelta(hours=1)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    stamps = {
        "start of the 1h cutoff's day": midnight,
        "10h ago": now - timedelta(hours=10),
        "3h ago": now - timedelta(hours=3),
        "61m ago": now - timedelta(minutes=61),
        "59m ago": now - timedelta(minutes=59),
        "1m ago": now - timedelta(minutes=1),
    }
    _seed_history(hub, stamps)
    # The stored default has the same shape as the seeded rows.
    hub.stats._persist_sample({})
    conn = hub.stats._history_db()
    try:
        default_ts = conn.execute(
            "SELECT ts FROM metrics_history ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
    finally:
        conn.close()
    assert len(default_ts) == len(_iso(now)) and default_ts[10] == "T"
    assert default_ts.endswith("Z")

    def ts_in(range_: str) -> list[str]:
        out = hub.stats.history(range_=range_, bucket_seconds=0, start=None, end=None)
        return [s["ts"] for s in out["samples"]]

    recent = [_iso(stamps["59m ago"]), _iso(stamps["1m ago"]), default_ts]
    assert ts_in("1h") == recent

    # The midnight row's age depends on the time of day the test runs, so it
    # is only asserted for 1h (where it is always out of range).
    def others(range_: str) -> list[str]:
        return [t for t in ts_in(range_) if t != _iso(midnight)]

    six = [_iso(stamps["3h ago"]), _iso(stamps["61m ago"]), *recent]
    assert others("6h") == six
    assert others("24h") == [_iso(stamps["10h ago"]), *six]
    assert others("30d") == [_iso(stamps["10h ago"]), *six]
    assert _iso(midnight) in ts_in("30d")


def test_history_retention_cutoff_uses_the_stored_timestamp_format(hub) -> None:
    """Same mismatch in the prune: rows from the cutoff's UTC date survived,
    so retention kept up to an extra day."""
    from datetime import datetime, timedelta, timezone

    days = hub.stats._HISTORY_RETENTION_DAYS
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=days)
    stamps = {
        "start of the cutoff's day": (cutoff - timedelta(minutes=1)).replace(
            hour=0, minute=0, second=0, microsecond=0
        ),
        "1m past retention": cutoff - timedelta(minutes=1),
        "1m inside retention": cutoff + timedelta(minutes=1),
    }
    _seed_history(hub, stamps)
    hub.stats._persist_sample({})
    conn = hub.stats._history_db()
    try:
        kept = [r[0] for r in conn.execute("SELECT ts FROM metrics_history")]
    finally:
        conn.close()
    assert len(kept) == 2
    assert kept[0] == _iso(stamps["1m inside retention"])
