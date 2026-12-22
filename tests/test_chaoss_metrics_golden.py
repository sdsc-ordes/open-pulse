"""Characterization ("golden") tests for every CHAOSS metric body.

``chaoss/metrics`` computes 36 metrics, each a hand-written pipeline: build a
query, run it, turn the answer into a ``MetricResult`` with query traces and
copy-pasteable reproduce recipes. These tests pin the *complete observable
output* of every metric so the module can be restructured without changing a
query, a number, a label or a recipe.

For each metric in ``REGISTRY`` and each scenario below, the metric is
computed against deterministic fake backends at a frozen "now", and the
snapshot is compared with ``tests/golden/chaoss/<slug>.json``:

* ``result`` — every ``MetricResult`` field (value, label, secondary, tone,
  visual, series, examples, notes, unification, the query traces with their
  exact query text, and the python / bash / js recipe texts);
* ``requests`` — every request sent to a backend, in order (the metric bodies
  are sequential, so order is part of the contract).

Scenarios
---------
``data``              all stores answer with realistic content, 90-day window
``data_long_window``  same content, 730-day window (year-style labels)
``sparse``            thin / partial content: one author, missing percentiles,
                      absent OPTIONAL bindings, a repo indexed under both
                      origin forms, coverage only in the README card
``empty``             every store answers, with nothing in it
``no_index``          OpenSearch has no answer (index missing — *not* a
                      failure); the graph stores answer normally
``backend_down``      every store fails the way the real ones do: swallow the
                      error, return empty, record a failure → "unavailable"
``even``              like ``data``, but twelve equally active authors and a
                      perfectly regular commit cadence (other regimes)
``stores_raise``      SPARQL raises (pins the ``except`` branches)
``nothing_answers``   SPARQL raises *and* OpenSearch has no answer

Regenerating
------------
After an *intended* output change::

    UPDATE_GOLDEN=1 python -m pytest tests/test_chaoss_metrics_golden.py

then review the JSON diff like any other code change. Without the variable
the files are never written.
"""

from __future__ import annotations

import copy
import dataclasses
import json
import os
import re
import sys
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

# The hub's CHAOSS modules load settings at import and refuse to start
# without ``HUB_AUTH``; the registry is needed at collection time.
os.environ.setdefault("HUB_AUTH", "test-only-password")

from open_pulse.gui.hub.chaoss import metrics as metrics_mod  # noqa: E402
from open_pulse.gui.hub.knowledge import duckdb_browser  # noqa: E402
from open_pulse.gui.hub.knowledge import opensearch as os_mod  # noqa: E402
from open_pulse.gui.hub.knowledge import stores  # noqa: E402

GOLDEN_DIR = Path(__file__).parent / "golden" / "chaoss"
UPDATE = os.environ.get("UPDATE_GOLDEN") == "1"

FULL = "acme-labs/widget.py"
BASE = f"https://github.com/{FULL}"
NOW = datetime(2026, 6, 15, 12, 0, 0, tzinfo=timezone.utc)
NOW_MS = int(NOW.timestamp() * 1000)
DAY_MS = 86_400_000

# scenario → (fake-backend mode, window in days)
SCENARIOS: dict[str, tuple[str, int]] = {
    "data": ("data", 90),
    "data_long_window": ("data", 730),
    "sparse": ("sparse", 90),
    "empty": ("empty", 90),
    "no_index": ("no_index", 90),
    "backend_down": ("down", 90),
    "even": ("even", 90),
    "stores_raise": ("raise", 90),
    "nothing_answers": ("silent", 90),
}

SLUGS = [spec.slug for spec in metrics_mod.REGISTRY]


# ── Frozen clock ──────────────────────────────────────────────────────────


class _FrozenDatetime(datetime):
    """``datetime`` whose ``now()`` is pinned to :data:`NOW`."""

    @classmethod
    def now(cls, tz=None):  # type: ignore[override]
        return NOW.astimezone(tz) if tz is not None else NOW.replace(tzinfo=None)


def _freeze_time(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin ``datetime.now`` in the metrics module (or, if it is a package,
    in every module of it). The module reaches the clock only through the
    ``datetime`` class it imported, so swapping that name is enough."""
    root = metrics_mod.__name__
    for name, mod in list(sys.modules.items()):
        if mod is None or not (name == root or name.startswith(root + ".")):
            continue
        if getattr(mod, "datetime", None) is datetime:
            monkeypatch.setattr(mod, "datetime", _FrozenDatetime)


# ── Fake backends ─────────────────────────────────────────────────────────


def _n(name: str, i: int, lo: int, hi: int) -> int:
    """A stable pseudo-random integer in ``[lo, hi]`` for ``(name, i)``."""
    return lo + zlib.crc32(f"{name}:{i}".encode()) % (hi - lo + 1)


def _lit(value: str) -> dict[str, str]:
    return {"type": "literal", "value": value}


def _uri(value: str) -> dict[str, str]:
    return {"type": "uri", "value": value}


def _author(uuid, name, count, first_days_ago, last_days_ago) -> dict[str, Any]:
    return {
        "key": {"uuid": uuid, "name": name},
        "doc_count": count,
        "first": {"value": float(NOW_MS - first_days_ago * DAY_MS)},
        "last": {"value": float(NOW_MS - last_days_ago * DAY_MS)},
    }


# Composite (uuid, name) buckets. Includes an alias row (same uuid, second
# name), a bot, and a commit author with no SortingHat uuid.
_AUTHORS = {
    "data": [
        _author("u-alice", "Alice Liddell", 420, 900, 2),
        _author("u-alice", "alice", 15, 880, 40),
        _author("u-bob", "Bob Stone", 310, 700, 10),
        _author("u-carol", "Carol Danvers", 120, 400, 200),
        _author("u-dave", "Dave Null", 40, 60, 5),
        _author("u-bot", "dependabot[bot]", 25, 500, 1),
        _author("u-erin", "Erin Gray", 4, 30, 30),
        _author("u-frank", "Frank Ocean", 2, 300, 250),
        _author(None, "anon committer", 1, 1000, 1000),
    ],
    "sparse": [_author(None, "Solo Dev", 3, 20, 4)],
    "empty": [],
}

_EVEN_AUTHORS = [
    _author(f"u-{i:02d}", f"Author {i:02d}", 10, 400 - i, 3 + i) for i in range(12)
]

_HITS = {
    "data": {"git": 937, "pull": 64, "github": 150},
    "sparse": {"git": 3, "pull": 2, "github": 5},
    "empty": {"git": 0, "pull": 0, "github": 0},
}

_FILTER_COUNTS = {
    "data": {
        "merged": 41,
        "self_merged": 12,
        "reviewed": 38,
        "bots": 96,
        "count_0": 57,
        "count_1": 57,
    },
    # ``count_0`` empty → the response-time metrics fall back to field #2.
    "sparse": {"self_merged": 2, "count_1": 4},
}

_PERCENTILES = {
    "median_0": 5.25,
    "p90_0": 71.5,
    "median_1": 6.75,
    "p90_1": 80.0,
    "median_days": 3.4,
    "p90_days": 28.75,
    "p50": 2.125,
    "p90": 15.6,
}

_SUMS = {
    "data": {"lines_added": 48213.0, "lines_removed": 20977.0, "files": 3120.0},
    "sparse": {"lines_added": 12.0, "lines_removed": 0.0, "files": 2.0},
}

_CARDINALITY = {
    "data": {"by_author": 14, "by_committer": 9},
    "sparse": {"by_author": 1, "by_committer": 1},
}

_TERMS = {
    "data": {
        "state": [("closed", 52), ("open", 12)],
        "author_name": [
            ("dependabot[bot]", 61),
            ("github-actions[bot]", 30),
            ("", 5),
        ],
    },
    "sparse": {"state": [("open", 2)], "author_name": []},
}

# Keys of the software_citations queries (the text between SELECT and WHERE).
_CITES_TOTAL = (
    "(SUM(?count) AS ?total) (COUNT(?paper) AS ?papers)\n"
    "       (MIN(?date) AS ?earliest) (MAX(?date) AS ?latest)"
)
_CITES_PAPERS = "DISTINCT ?paper ?title ?count ?date"
_CITES_YEARS = "?year (SUM(?count) AS ?citing)"

# Days (after the window start) that had commits — irregular on purpose.
_ACTIVE_DAY_OFFSETS = [0, 1, 2, 5, 6, 13, 14, 15, 29, 30, 45, 60, 61, 75, 200, 410]

_SPARQL_ROWS: dict[str, dict[str, list[dict[str, Any]]]] = {
    "data": {
        "(COUNT(DISTINCT ?person) AS ?n)": [{"n": _lit("17")}],
        "?login ?first": [
            {"login": _lit("newbie-one"), "first": _lit("2026-04-02T09:15:00+00:00")},
            {"login": _lit("newbie-two"), "first": _lit("2026-05-20T08:30:00+00:00")},
            {"login": _lit("newbie-three"), "first": _lit("2026-06-01T17:45:10+00:00")},
        ],
        "?forks": [{"forks": _lit("42")}],
        "DISTINCT ?license": [
            {"license": _uri("https://spdx.org/licenses/Apache-2.0.html")},
            {"license": _lit("MIT")},
            {"license": _uri("https://spdx.org/licenses/BSD-3-Clause/")},
            {"license": _uri("https://spdx.org/licenses/CC-BY-4.0.json")},
        ],
        "?stars ?forks": [{"stars": _lit("1234"), "forks": _lit("42")}],
        "DISTINCT ?lang": [
            {"lang": _lit("Python")},
            {"lang": _lit("Rust")},
            {"lang": _lit("Shell")},
        ],
        "?orgName (COUNT(DISTINCT ?person) AS ?n)": [
            {"orgName": _lit(name), "n": _lit(str(n))}
            for name, n in [
                ("Acme Labs", 9),
                ("EPFL", 6),
                ("SDSC", 5),
                ("ETH Zurich", 3),
                ("CERN", 2),
                ("Open Widgets", 1),
                ("Zeta Org", 1),
            ]
        ],
        "DISTINCT ?article ?title ?datePublished": [
            {
                "article": _uri("https://example.org/paper/4"),
                "title": _lit("Widgets at scale: a reproducible pipeline"),
                "datePublished": _lit("2023-11-02"),
            },
            {
                "article": _uri("https://example.org/paper/3"),
                "title": _lit("A" * 120),
                "datePublished": _lit("2023-01-15T00:00:00Z"),
            },
            {
                "article": _uri("https://example.org/paper/2"),
                "datePublished": _lit("2020-06-30"),
            },
            {
                "article": _uri("https://example.org/paper/1"),
                "title": _lit("Undated preprint"),
            },
        ],
        "?coverage": [{"coverage": _lit(" 87% ")}],
        "?count ?first ?latest": [
            {
                "count": _lit("24"),
                "first": _lit("2021-03-01T00:00:00Z"),
                "latest": _lit("2026-04-10T00:00:00Z"),
            }
        ],
        # Two papers, counted on different days.
        _CITES_TOTAL: [
            {
                "total": _lit("412"),
                "papers": _lit("2"),
                "earliest": _lit("2026-03-02"),
                "latest": _lit("2026-06-14"),
            }
        ],
        _CITES_PAPERS: [
            {
                "paper": _uri("https://doi.org/10.1000/widget.2019"),
                "title": _lit("Widget: a toolkit for reproducible widgets"),
                "count": _lit("400"),
                "date": _lit("2026-06-14"),
            },
            {
                "paper": _uri("https://doi.org/10.48550/arxiv.1901.00001"),
                "count": _lit("12"),
                "date": _lit("2026-03-02"),
            },
        ],
        # 2021 is missing (no citing work that year); one row is malformed.
        _CITES_YEARS: [
            {"year": _lit("2019"), "citing": _lit("12")},
            {"year": _lit("2020"), "citing": _lit("40")},
            {"year": _lit("2022"), "citing": _lit("150")},
            {"year": _lit("2023"), "citing": _lit("120")},
            {"year": _lit("2024"), "citing": _lit("90")},
            {"year": _lit("n/a"), "citing": _lit("1")},
        ],
    },
    "sparse": {
        "(COUNT(DISTINCT ?person) AS ?n)": [{"n": _lit("0")}],
        "?login ?first": [],
        "?forks": [],
        "DISTINCT ?license": [{"license": _lit("MIT")}],
        "?stars ?forks": [{"forks": _lit("3")}],
        "DISTINCT ?lang": [{"lang": _lit("Python")}],
        "?orgName (COUNT(DISTINCT ?person) AS ?n)": [
            {"orgName": _lit("Acme Labs"), "n": _lit("1")}
        ],
        "DISTINCT ?article ?title ?datePublished": [
            {
                "article": _uri("https://example.org/paper/1"),
                "title": _lit("Undated preprint"),
            }
        ],
        "?coverage": [],
        "?count ?first ?latest": [
            {
                "count": _lit("1"),
                "first": _lit("2025-01-10T00:00:00Z"),
                "latest": _lit("2025-01-10T00:00:00Z"),
            }
        ],
        # A paper OpenAlex knows that nothing cites yet: 0 is a count.
        _CITES_TOTAL: [
            {
                "total": _lit("0"),
                "papers": _lit("1"),
                "earliest": _lit("2026-06-14"),
                "latest": _lit("2026-06-14"),
            }
        ],
        _CITES_PAPERS: [
            {
                "paper": _uri("https://doi.org/10.1000/widget"),
                "count": _lit("0"),
                "date": _lit("2026-06-14"),
            }
        ],
        _CITES_YEARS: [],
    },
}

_GH = "https://github.com/"
# The crawl graph's answers (the metrics query it through SPARQL too).
_CRAWL_ROWS: dict[str, dict[str, list[dict[str, Any]]]] = {
    "data": {
        "(COUNT(DISTINCT ?user) AS ?contributors)": [{"contributors": _lit("58")}],
        "(COUNT(DISTINCT ?fork) AS ?observed_forks)": [{"observed_forks": _lit("9")}],
        "DISTINCT ?dependent": [
            {"dependent": _uri(_GH + "acme-labs/app")},
            {"dependent": _uri(_GH + "other-org/consumer")},
            {},
            {"dependent": _uri(_GH + "zeta/plugin")},
        ],
        "(COUNT(DISTINCT ?dependent) AS ?n)": [{"n": _lit("3")}],
        "(COUNT(DISTINCT ?dep) AS ?direct_dependencies)": [
            {"direct_dependencies": _lit("7")}
        ],
        "DISTINCT ?dep": [{"dep": _uri(_GH + f"upstream/lib-{c}")} for c in "abcdefg"],
    },
    "sparse": {
        "(COUNT(DISTINCT ?user) AS ?contributors)": [{"contributors": _lit("0")}],
        "(COUNT(DISTINCT ?fork) AS ?observed_forks)": [{"observed_forks": _lit("2")}],
        "DISTINCT ?dependent": [],
        "(COUNT(DISTINCT ?dependent) AS ?n)": [{"n": _lit("0")}],
        "(COUNT(DISTINCT ?dep) AS ?direct_dependencies)": [
            {"direct_dependencies": _lit("0")}
        ],
        "DISTINCT ?dep": [],
    },
}
for _mode, _rows in _CRAWL_ROWS.items():
    assert not set(_rows) & set(_SPARQL_ROWS[_mode]), "SELECT keys must not collide"
    _SPARQL_ROWS[_mode].update(_rows)

# (homepage, license_spdx, readme_path, primary_language, raw)
_INDEX_ROW = {
    "data": (
        " https://widget.example.org/docs ",
        "Apache-2.0",
        f"{FULL}/README.md",
        "Python",
        json.dumps({"has_wiki": True, "has_pages": False, "has_discussions": True}),
    ),
    "sparse": ("", None, None, None, "not json"),
}

_README_CARD = (
    "# widget\n\n![coverage](https://img.shields.io/badge/coverage-73%25-yellow)\n"
)


class FakeBackends:
    """Stands in for OpenSearch, SPARQL (metadata and crawl graph) and the
    DuckDB repo index.

    Every request is recorded in :attr:`requests`. ``mode`` selects the
    canned behaviour — see the module docstring. A query shape the fake does
    not know is a test bug, never a silent empty: OpenSearch aggregations
    raise, SPARQL lands in :attr:`unmatched` (asserted empty).
    """

    def __init__(self, mode: str, data_root: Path) -> None:
        self.mode = mode
        self.data_root = data_root
        self.requests: list[dict[str, Any]] = []
        self.unmatched: list[str] = []
        # What the graph stores / the index answer with in this mode.
        self.graph = {"no_index": "data", "raise": "data", "even": "data"}.get(
            mode, mode
        )
        self.search = {"raise": "data", "even": "data", "silent": "no_index"}.get(
            mode, mode
        )
        self.raises = mode in ("raise", "silent")

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(os_mod, "_post", self.os_post)
        monkeypatch.setattr(stores, "sparql_select", self.sparql_select)
        monkeypatch.setattr(duckdb_browser, "_connect", self.duckdb_connect)
        monkeypatch.setattr(duckdb_browser, "_DATA_ROOT", self.data_root)
        if self.mode in ("sparse", "raise"):
            card = self.data_root / "index/github/cards" / FULL / "README.md"
            card.parent.mkdir(parents=True, exist_ok=True)
            card.write_text(_README_CARD, encoding="utf-8")

    # ── OpenSearch ────────────────────────────────────────────────────

    def os_post(self, path: str, body: dict[str, Any]) -> dict[str, Any] | None:
        self.requests.append(
            {"backend": "opensearch", "path": path, "body": copy.deepcopy(body)}
        )
        if self.search == "down":
            stores.record_failure("opensearch", "connection refused")
            return None
        if self.search == "no_index":
            return None
        mode = self.search
        aggs = body.get("aggs") or {}
        if "forms" in aggs:
            forms = {
                "data": [(BASE + ".git", 1180)],
                # Indexed under both forms → the fuller one is picked.
                "sparse": [(BASE, 40), (BASE + ".git", 35)],
                "empty": [],
            }[mode]
            buckets = [{"key": k, "doc_count": v} for k, v in forms]
            return {"aggregations": {"forms": {"buckets": buckets}}}
        since = self._window_start(body.get("query"))
        index = (
            "git"
            if path.startswith("/git_")
            else "pull"
            if path.startswith("/github-pull")
            else "github"
        )
        total = _HITS[mode][index]
        composite = (aggs.get("by_author") or {}).get("composite")
        if composite is not None:
            total = sum(a["doc_count"] for a in self._authors())
        return {
            "took": 3,
            "timed_out": False,
            "hits": {"total": {"value": total, "relation": "eq"}, "hits": []},
            "aggregations": {
                name: self._agg(name, spec, since, 0) for name, spec in aggs.items()
            },
        }

    @staticmethod
    def _window_start(query: Any) -> datetime:
        """The ``gte`` bound of the request's date range (12 months back
        when the query is all-time)."""
        found: list[str] = []

        def walk(obj: Any) -> None:
            if isinstance(obj, dict):
                for k, v in obj.items():
                    if k == "gte" and isinstance(v, str):
                        found.append(v)
                    walk(v)
            elif isinstance(obj, list):
                for v in obj:
                    walk(v)

        walk(query)
        if found:
            return datetime.fromisoformat(found[0])
        return NOW - timedelta(days=365)

    def _agg(self, name: str, spec: dict[str, Any], since: datetime, i: int) -> Any:
        mode = self.search
        empty = mode == "empty"
        sub = spec.get("aggs") or {}

        def subs(j: int) -> dict[str, Any]:
            return {s: self._agg(s, sp, since, j) for s, sp in sub.items()}

        if "composite" in spec:
            rows = []
            for a in self._authors():
                row = {"key": dict(a["key"]), "doc_count": a["doc_count"]}
                for extra in ("first", "last"):
                    if extra in sub:
                        row[extra] = dict(a[extra])
                rows.append(row)
            out: dict[str, Any] = {"buckets": rows}
            if rows:
                out["after_key"] = dict(rows[-1]["key"])
            return out
        if "date_histogram" in spec:
            keys = self._histogram_keys(spec["date_histogram"], since)
            return {
                "buckets": [
                    {
                        "key_as_string": k.isoformat(),
                        "key": int(k.timestamp() * 1000),
                        "doc_count": _n(name, j, 1, 60),
                        **subs(j),
                    }
                    for j, k in enumerate(keys)
                ]
            }
        if "terms" in spec:
            rows_ = [] if empty else _TERMS[mode][spec["terms"]["field"]]
            return {"buckets": [{"key": k, "doc_count": v} for k, v in rows_]}
        if "cardinality" in spec:
            if empty:
                return {"value": 0}
            table = _CARDINALITY[mode]
            return {"value": table[name] if name in table else _n(name, i, 1, 9)}
        if "percentiles" in spec:
            values: dict[str, float | None] = {}
            for p in spec["percentiles"]["percents"]:
                if empty or (mode == "sparse" and p >= 90):
                    values[f"{float(p)}"] = None
                else:
                    values[f"{float(p)}"] = _PERCENTILES[name]
            return {"values": values}
        if "sum" in spec:
            if empty:
                return {"value": 0.0}
            table_ = _SUMS[mode]
            return {
                "value": table_[name]
                if name in table_
                else float(_n(name, i, 50, 9000))
            }
        if "filter" in spec:
            if empty:
                return {"doc_count": 0, **subs(i)}
            counts = _FILTER_COUNTS[mode]
            if name in counts:
                return {"doc_count": counts[name], **subs(i)}
            if mode == "sparse":
                return {"doc_count": 0, **subs(i)}
            return {"doc_count": _n(name, i, 0, 12), **subs(i)}
        raise AssertionError(f"fake OpenSearch: unhandled aggregation {name!r}: {spec}")

    def _authors(self) -> list[dict[str, Any]]:
        if self.mode == "even":
            return _EVEN_AUTHORS
        return _AUTHORS[self.search]

    def _histogram_keys(self, hist: dict[str, Any], since: datetime) -> list[datetime]:
        mode = self.search
        if mode == "empty":
            return []
        if hist["calendar_interval"] == "day":
            start = since.replace(hour=0, minute=0, second=0, microsecond=0)
            offsets = range(0, 90, 7) if self.mode == "even" else _ACTIVE_DAY_OFFSETS
            days = [start + timedelta(days=d) for d in offsets]
            days = [d for d in days if d <= NOW]
            return days[:2] if mode == "sparse" else days
        assert hist["calendar_interval"] == "month", hist
        keys = []
        y, m = since.year, since.month
        while (y, m) <= (NOW.year, NOW.month):
            keys.append(datetime(y, m, 1, tzinfo=timezone.utc))
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)
        return keys[-1:] if mode == "sparse" else keys

    # ── SPARQL ────────────────────────────────────────────────────────

    def sparql_select(self, query: str) -> list[dict[str, Any]]:
        self.requests.append({"backend": "sparql", "query": query})
        if self.mode == "down":
            stores.record_failure("sparql", "timeout")
            return []
        if self.raises:
            raise RuntimeError("sparql exploded")
        if self.graph == "empty":
            return []
        m = re.search(r"SELECT\s+(.*?)\s+WHERE", query, re.S)
        key = m.group(1) if m else ""
        rows = _SPARQL_ROWS[self.graph].get(key)
        if rows is None:
            self.unmatched.append(f"sparql: {key!r}")
            return []
        return copy.deepcopy(rows)

    # ── DuckDB ``github_repos`` index ─────────────────────────────────

    def duckdb_connect(self, db_path: Path) -> Any:
        rel = str(Path(db_path).relative_to(self.data_root))
        self.requests.append({"backend": "duckdb", "connect": rel})
        if self.mode in ("down", "no_index", "silent"):
            raise FileNotFoundError(f"DuckDB file missing: {rel}")
        backends = self

        class _Con:
            def __enter__(self) -> "_Con":
                return self

            def __exit__(self, *exc: Any) -> bool:
                return False

            def execute(self, sql: str, params: list[Any]) -> "_Con":
                backends.requests.append(
                    {"backend": "duckdb", "sql": sql, "params": list(params)}
                )
                return self

            def fetchone(self) -> tuple[Any, ...] | None:
                return _INDEX_ROW.get(backends.graph)

        return _Con()


# ── Snapshot plumbing ─────────────────────────────────────────────────────


def _compute(
    slug: str, scenario: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> dict[str, Any]:
    """Run one metric in one scenario → its JSON-ready snapshot."""
    mode, window_days = SCENARIOS[scenario]
    data_root = tmp_path / f"{slug}-{scenario}"
    data_root.mkdir(parents=True)
    fake = FakeBackends(mode, data_root)
    with monkeypatch.context() as mp:
        fake.install(mp)
        _freeze_time(mp)
        # The origin-form probe is cached per repo; every run must send it.
        metrics_mod._origin_forms_cache.clear()
        try:
            spec = metrics_mod.spec_for(slug)
            assert spec is not None
            result = spec.compute(FULL, BASE, window_days)
        finally:
            metrics_mod._origin_forms_cache.clear()
    assert fake.unmatched == [], f"fake backends lack a canned answer: {fake.unmatched}"
    assert isinstance(result, metrics_mod.MetricResult)
    snapshot = {"result": dataclasses.asdict(result), "requests": fake.requests}
    # Round-trip so the comparison sees exactly what the file can hold.
    return json.loads(json.dumps(snapshot, ensure_ascii=False))


def _dump(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=True) + "\n"


def _load(name: str) -> dict[str, Any]:
    path = GOLDEN_DIR / f"{name}.json"
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _store(name: str, key: str, value: Any) -> None:
    GOLDEN_DIR.mkdir(parents=True, exist_ok=True)
    data = _load(name)
    data[key] = value
    (GOLDEN_DIR / f"{name}.json").write_text(_dump(data), encoding="utf-8")


_HINT = "run with UPDATE_GOLDEN=1 to regenerate (then review the diff)"


# ── Tests ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("scenario", list(SCENARIOS))
@pytest.mark.parametrize("slug", SLUGS)
def test_metric_matches_golden(
    slug: str, scenario: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    actual = _compute(slug, scenario, monkeypatch, tmp_path)
    if UPDATE:
        _store(slug, scenario, actual)
        return
    expected = _load(slug).get(scenario)
    assert expected is not None, f"no golden for {slug}/{scenario} — {_HINT}"
    assert actual["requests"] == expected["requests"], f"{slug}/{scenario} — {_HINT}"
    assert actual["result"] == expected["result"], f"{slug}/{scenario} — {_HINT}"


@pytest.mark.parametrize("slug", SLUGS)
def test_metric_is_deterministic(
    slug: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Two runs in one process agree — no hidden state, clock or ordering."""
    first = _compute(slug, "data", monkeypatch, tmp_path / "a")
    second = _compute(slug, "data", monkeypatch, tmp_path / "b")
    assert first == second


def _registry_snapshot() -> dict[str, Any]:
    specs = {}
    for spec in metrics_mod.REGISTRY:
        fields = dataclasses.asdict(spec)
        # ``compute`` is the guarded wrapper; pin which function it wraps.
        fields["compute"] = spec.compute.__name__
        specs[spec.slug] = fields
    return {
        "order": SLUGS,
        "specs": specs,
        "metric_sources": metrics_mod.metric_sources(),
        "source_columns": list(metrics_mod.METRIC_SOURCE_COLUMNS),
        "source_blurb": metrics_mod.METRIC_SOURCE_BLURB,
        "window_labels": {
            str(d): metrics_mod.window_label(d)
            for d in (1, 30, 90, 365, 540, 730, 3650)
        },
    }


def test_registry_matches_golden(monkeypatch: pytest.MonkeyPatch) -> None:
    """The static side: every spec's declaration, the registry order and the
    per-metric data-source matrix (derived by source introspection)."""
    monkeypatch.setattr(metrics_mod, "_metric_sources_cache", None)
    actual = json.loads(json.dumps(_registry_snapshot(), ensure_ascii=False))
    if UPDATE:
        GOLDEN_DIR.mkdir(parents=True, exist_ok=True)
        (GOLDEN_DIR / "_registry.json").write_text(_dump(actual), encoding="utf-8")
        return
    expected = _load("_registry")
    assert expected, f"no registry golden — {_HINT}"
    assert actual == expected, _HINT


def test_golden_files_cover_the_registry() -> None:
    """One file per registered metric, each holding every scenario — and no
    stale file for a metric that no longer exists."""
    if UPDATE:
        for path in GOLDEN_DIR.glob("*.json"):
            if path.stem != "_registry" and path.stem not in SLUGS:
                path.unlink()
        return
    on_disk = {p.stem for p in GOLDEN_DIR.glob("*.json")}
    assert on_disk == set(SLUGS) | {"_registry"}
    for slug in SLUGS:
        assert set(_load(slug)) == set(SCENARIOS), slug


def test_scenarios_exercise_the_intended_paths(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Guard the fakes themselves: the scenarios must keep meaning what
    their names say, or the goldens would pin the wrong thing."""
    data = _compute("contributors", "data", monkeypatch, tmp_path / "data")
    assert data["result"]["value"] == "14"
    assert data["result"]["recipes"]
    backends = {r["backend"] for r in data["requests"]}
    assert backends == {"opensearch", "sparql"}

    down = _compute("contributors", "backend_down", monkeypatch, tmp_path / "down")
    assert down["result"]["unavailable"] is True
    assert down["result"]["value"] == metrics_mod.UNAVAILABLE_VALUE

    empty = _compute("activity_dates", "empty", monkeypatch, tmp_path / "empty")
    assert empty["result"]["unavailable"] is False
    assert empty["result"]["value"] == "0"

    raised = _compute("technical_fork", "stores_raise", monkeypatch, tmp_path / "r")
    assert [q["error"] for q in raised["result"]["queries"]] == [
        "sparql exploded",
        "sparql exploded",
    ]
