"""The hub's application database — one owner for ``<data_dir>/app.db``.

Several hub modules keep small tables in the same SQLite file (reader tokens
and their access log, console history + saved queries, the metrics history,
the capture-by-URL backlog, legacy-path hit counters). Each used to open the
file itself and re-run its ``CREATE TABLE IF NOT EXISTS`` / ``PRAGMA
table_info`` migrations on *every* call — including the per-request auth and
middleware paths.

This module is the single opener:

* :func:`register_schema` — a module registers an ``ensure_schema(conn)``
  callable under a stable name, at import time.
* :func:`connect` — returns a fresh :class:`sqlite3.Connection` for the
  ``app.db`` under the given data dir. The caller owns it and must close it.
  Before the first connection to a given database file in this process, every
  registered schema is applied, exactly once.

"Already migrated" is keyed on the database *file* (absolute path plus its
device/inode), not on a settings object: callers pass their data dir on each
call, so tests that swap a module-level ``_SETTINGS`` for one pointing at a
temp dir just work, and a file that is deleted or replaced under a running
hub is migrated again on its next use. A schema registered after a database
was first opened (a module imported late) is applied on the next connect.

Connections are deliberately plain: no pragmas are set here (the previous
per-module openers set none either), so journal mode and durability are
SQLite's defaults and the busy timeout is ``sqlite3.connect``'s default 5 s.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

DB_NAME = "app.db"

SchemaFn = Callable[[sqlite3.Connection], Any]

# name -> ensure_schema(conn), in registration order.
_SCHEMAS: dict[str, SchemaFn] = {}
# absolute db path -> ((st_dev, st_ino) of the migrated file, schema names
# applied to it). Values are immutable and replaced whole, so the lock-free
# fast path in ``_ensure_migrated`` always reads a consistent pair.
_STATE: dict[str, tuple[tuple[int, int] | None, frozenset[str]]] = {}
_LOCK = threading.Lock()


def register_schema(name: str, ensure_schema: SchemaFn) -> None:
    """Register ``ensure_schema(conn)`` to run once per database file.

    The callable must be idempotent (``CREATE TABLE IF NOT EXISTS``, guarded
    ``ALTER TABLE``) — another process may have migrated the file already.
    Registering the same ``name`` again replaces the callable."""
    with _LOCK:
        _SCHEMAS[name] = ensure_schema


def db_path(data_dir: str | os.PathLike[str]) -> Path:
    """Absolute path of the app database under ``data_dir``."""
    return Path(os.path.abspath(os.path.join(data_dir, DB_NAME)))


def _open(path: str) -> sqlite3.Connection:
    return sqlite3.connect(path)


def _identity(path: str) -> tuple[int, int] | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_dev, st.st_ino)


def _ensure_migrated(path: str) -> None:
    ident = _identity(path)
    state = _STATE.get(path)
    if (
        ident is not None
        and state is not None
        and state[0] == ident
        and _SCHEMAS.keys() <= state[1]
    ):
        return
    with _LOCK:
        ident = _identity(path)
        state = _STATE.get(path)
        applied: set[str] = set()
        if ident is not None and state is not None and state[0] == ident:
            applied = set(state[1])
        pending = [(n, fn) for n, fn in _SCHEMAS.items() if n not in applied]
        if ident is None:
            os.makedirs(os.path.dirname(path), exist_ok=True)
        if not pending:
            _STATE[path] = (ident, frozenset(applied))
            return
        conn = _open(path)
        try:
            for name, fn in pending:
                fn(conn)
                conn.commit()
                applied.add(name)
        finally:
            # On failure the schemas that did apply stay recorded; the failed
            # one (and any after it) are retried on the next connect.
            conn.close()
            _STATE[path] = (_identity(path), frozenset(applied))


def connect(
    data_dir: str | os.PathLike[str],
    *,
    row_factory: Callable[..., Any] | None = None,
) -> sqlite3.Connection:
    """Open a new connection to ``<data_dir>/app.db``; the caller closes it.

    Creates the data dir if needed and applies every registered schema the
    first time this process sees that database file. ``row_factory`` is set
    on the returned connection when given (e.g. ``sqlite3.Row``)."""
    path = str(db_path(data_dir))
    _ensure_migrated(path)
    conn = _open(path)
    if row_factory is not None:
        conn.row_factory = row_factory
    return conn
