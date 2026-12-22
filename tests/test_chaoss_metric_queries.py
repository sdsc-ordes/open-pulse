"""Query-shape tests for the CHAOSS git metrics.

Two correctness properties, both checked with OpenSearch monkeypatched:

- every git metric selects a repo by **both** ``origin`` forms (with and
  without ``.git``) — the git backend indexes the clone URL verbatim, so
  a plain ``term`` on the suffix-less URL silently matches nothing for
  repos configured with ``.git``;
- per-author metrics read **every** author (paginated ``composite`` agg,
  aliases merged per ``author_uuid``) and use the true commit total as
  denominator, instead of a size-capped ``terms`` agg whose dropped tail
  is exactly what "new" / "occasional" / "inactive" measure.
"""

from __future__ import annotations

import contextlib
import copy
import io
import json
import sys
import types
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("docker")

FULL = "acme/widget"
BASE = f"https://github.com/{FULL}"
BOTH = [BASE, BASE + ".git"]
GIT_PATH = "/git_*_enriched/_search"
DAY_MS = 86_400_000

GIT_METRICS = [
    "_metric_contributors",
    "_metric_new_contributors",
    "_metric_activity_dates",
    "_metric_burstiness",
    "_metric_absence_factor",
    "_metric_demographics",
    "_metric_bot_activity",
    "_metric_code_lines",
    "_metric_inactive_contributors",
    "_metric_occasional_contributors",
    "_metric_committers",
]


@pytest.fixture()
def metrics(monkeypatch: pytest.MonkeyPatch):
    """The metrics module with every non-OpenSearch store stubbed out."""
    # ``open_pulse.gui.hub.auth`` refuses to load settings without HUB_AUTH.
    monkeypatch.setenv("HUB_AUTH", "test-only-password")
    from open_pulse.gui.hub.chaoss import metrics as m

    # Covers the crawl graph too: it is queried through ``sparql_select``.
    monkeypatch.setattr(m.stores, "sparql_select", lambda *a, **k: [])
    m._origin_forms_cache.clear()
    yield m
    m._origin_forms_cache.clear()


def _bucket(uuid, name, count, first=None, last=None) -> dict[str, Any]:
    b: dict[str, Any] = {"key": {"uuid": uuid, "name": name}, "doc_count": count}
    if first is not None:
        b["first"] = {"value": float(first)}
    if last is not None:
        b["last"] = {"value": float(last)}
    return b


class FakeOpenSearch:
    """Stands in for ``os_mod._post``; records every request.

    ``forms`` — ``{origin: doc_count}`` answered to the origin-form probe.
    ``rows`` — composite buckets (key order), served page by page
    following ``after``. ``total`` — the ``hits.total`` to report.
    """

    def __init__(self, forms=None, rows=None, total=None, fail_on_page=None):
        self.forms = {BASE + ".git": 10} if forms is None else forms
        self.rows = rows or []
        self.total = total
        self.fail_on_page = fail_on_page
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.pages_served = 0

    def __call__(self, path: str, body: dict[str, Any]):
        self.calls.append((path, copy.deepcopy(body)))
        aggs = body.get("aggs") or {}
        if "forms" in aggs:
            if self.forms == "down":
                return None
            return {
                "aggregations": {
                    "forms": {
                        "buckets": [
                            {"key": k, "doc_count": v} for k, v in self.forms.items()
                        ]
                    }
                }
            }
        total = self.total
        if total is None:
            total = sum(b["doc_count"] for b in self.rows)
        resp: dict[str, Any] = {
            "hits": {"total": {"value": total, "relation": "eq"}},
            "aggregations": {},
        }
        comp = (aggs.get("by_author") or {}).get("composite")
        if comp is not None:
            self.pages_served += 1
            if self.fail_on_page == self.pages_served:
                return None
            resp["aggregations"]["by_author"] = self._page(comp)
        return resp

    def _page(self, comp: dict[str, Any]) -> dict[str, Any]:
        start = 0
        after = comp.get("after")
        if after is not None:
            keys = [b["key"] for b in self.rows]
            start = keys.index(after) + 1
        page = self.rows[start : start + comp["size"]]
        out: dict[str, Any] = {"buckets": copy.deepcopy(page)}
        if page:
            out["after_key"] = page[-1]["key"]
        return out

    @property
    def git_bodies(self) -> list[dict[str, Any]]:
        return [b for p, b in self.calls if p == GIT_PATH]

    @property
    def author_bodies(self) -> list[dict[str, Any]]:
        return [b for b in self.git_bodies if "by_author" in (b.get("aggs") or {})]


def _install(monkeypatch, metrics, **kwargs) -> FakeOpenSearch:
    fake = FakeOpenSearch(**kwargs)
    monkeypatch.setattr(metrics.os_mod, "_post", fake)
    return fake


def _find_all(obj: Any, key: str) -> list[Any]:
    """Every value stored under ``key`` anywhere in a JSON-ish object."""
    found: list[Any] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == key:
                found.append(v)
            found.extend(_find_all(v, key))
    elif isinstance(obj, list):
        for v in obj:
            found.extend(_find_all(v, key))
    return found


def _origin_clauses(body: dict[str, Any]) -> tuple[list[Any], list[Any]]:
    """(``terms`` clauses on origin, ``term`` clauses on origin)."""
    terms = [t["origin"] for t in _find_all(body, "terms") if "origin" in t]
    term = [t["origin"] for t in _find_all(body, "term") if "origin" in t]
    return terms, term


# ── Bug 1 · origin forms ──────────────────────────────────────────────────


def test_origin_filter_covers_both_forms(metrics, monkeypatch):
    _install(monkeypatch, metrics, forms={BASE + ".git": 42})
    assert metrics._origin_filter(FULL) == {"terms": {"origin": BOTH}}


def test_origin_filter_covers_both_forms_when_repo_not_indexed(metrics, monkeypatch):
    _install(monkeypatch, metrics, forms={})
    assert metrics._origin_filter(FULL) == {"terms": {"origin": BOTH}}


@pytest.mark.parametrize(
    ("forms", "expected"),
    [
        # Same commits indexed under both URLs → one form, or every
        # commit count would double. The fuller copy wins …
        ({BASE: 100, BASE + ".git": 120}, [BASE + ".git"]),
        ({BASE: 120, BASE + ".git": 100}, [BASE]),
        # … and the suffix-less URL on a tie.
        ({BASE: 100, BASE + ".git": 100}, [BASE]),
    ],
)
def test_origin_filter_picks_one_form_when_indexed_twice(
    metrics, monkeypatch, forms, expected
):
    _install(monkeypatch, metrics, forms=forms)
    assert metrics._origin_filter(FULL) == {"terms": {"origin": expected}}


def test_origin_probe_is_cached_but_not_when_unreachable(metrics, monkeypatch):
    fake = _install(monkeypatch, metrics, forms="down")
    assert metrics._git_origin_forms(FULL) == BOTH
    assert metrics._git_origin_forms(FULL) == BOTH
    assert len(fake.calls) == 2  # an outage is never remembered

    fake.forms = {BASE: 5, BASE + ".git": 9}
    assert metrics._git_origin_forms(FULL) == [BASE + ".git"]
    assert metrics._git_origin_forms(FULL) == [BASE + ".git"]
    assert len(fake.calls) == 3  # second call served from cache
    # The probe itself must look at both forms.
    assert fake.calls[-1][1]["query"] == {"terms": {"origin": BOTH}}


@pytest.mark.parametrize("fn_name", GIT_METRICS)
def test_every_git_metric_matches_both_origin_forms(metrics, monkeypatch, fn_name):
    fake = _install(monkeypatch, metrics)
    result = getattr(metrics, fn_name)(FULL, BASE, 90)

    metric_bodies = [b for b in fake.git_bodies if "forms" not in b.get("aggs", {})]
    assert metric_bodies, f"{fn_name} sent no git query"
    for body in metric_bodies:
        terms, term = _origin_clauses(body)
        assert terms == [BOTH], f"{fn_name}: origin filter is {terms or term}"
        assert term == [], f"{fn_name}: still uses an exact-match origin term"

    # Transparency: the OpenSearch query shown to the user (and embedded
    # in the reproduce recipes) is a request that was really sent.
    shown = [json.loads(t.query) for t in result.queries if t.engine == "opensearch"]
    assert shown, f"{fn_name} shows no OpenSearch trace"
    for q in shown:
        assert q in metric_bodies, f"{fn_name}: displayed query was never run"


def test_git_metrics_list_is_complete(metrics):
    """Every metric that queries the git index is covered above."""
    import inspect

    using_git = {
        name
        for name, fn in vars(metrics).items()
        if name.startswith("_metric_")
        and callable(fn)
        and any(
            marker in inspect.getsource(fn)
            for marker in ("git_*_enriched/_search", "_collect_authors(")
        )
    }
    assert using_git == set(GIT_METRICS)


# ── Bug 2 · exact per-author buckets ──────────────────────────────────────


def test_author_body_is_a_composite_on_uuid_with_true_totals(metrics):
    body = metrics._author_page_body({"match_all": {}}, first=True, last=True)
    assert body["size"] == 0
    assert body["track_total_hits"] is True
    comp = body["aggs"]["by_author"]["composite"]
    assert [next(iter(s.values()))["terms"]["field"] for s in comp["sources"]] == [
        "author_uuid",
        "author_name",
    ]
    # Commits without a uuid (or a name) must not vanish from the buckets.
    assert all(
        next(iter(s.values()))["terms"]["missing_bucket"] for s in comp["sources"]
    )
    assert set(body["aggs"]["by_author"]["aggs"]) == {"first", "last"}
    assert "terms" not in body["aggs"]["by_author"]


def test_collect_authors_follows_after_key_across_pages(metrics, monkeypatch):
    monkeypatch.setattr(metrics, "_AUTHOR_PAGE_SIZE", 2)
    rows = [_bucket(f"u{i}", f"Author {i}", i + 1) for i in range(5)]
    fake = _install(monkeypatch, metrics, rows=rows)

    stats = metrics._collect_authors(metrics._author_page_body({"match_all": {}}))

    afters = [
        b["aggs"]["by_author"]["composite"].get("after") for b in fake.author_bodies
    ]
    assert afters == [
        None,
        {"uuid": "u1", "name": "Author 1"},
        {"uuid": "u3", "name": "Author 3"},
    ]
    assert stats["pages"] == 3
    assert stats["truncated"] is False
    assert [a["key"] for a in stats["authors"]] == ["u4", "u3", "u2", "u1", "u0"]
    assert stats["total_commits"] == 15


def test_collect_authors_stops_after_an_exactly_full_last_page(metrics, monkeypatch):
    monkeypatch.setattr(metrics, "_AUTHOR_PAGE_SIZE", 2)
    rows = [_bucket(f"u{i}", f"A{i}", 1) for i in range(4)]
    _install(monkeypatch, metrics, rows=rows)
    stats = metrics._collect_authors(metrics._author_page_body({"match_all": {}}))
    assert len(stats["authors"]) == 4
    assert stats["pages"] == 3  # two full pages + the empty one that ends it
    assert stats["truncated"] is False


def test_collect_authors_does_not_mutate_the_displayed_body(metrics, monkeypatch):
    monkeypatch.setattr(metrics, "_AUTHOR_PAGE_SIZE", 1)
    _install(monkeypatch, metrics, rows=[_bucket("a", "A", 1), _bucket("b", "B", 1)])
    body = metrics._author_page_body({"match_all": {}})
    metrics._collect_authors(body)
    assert "after" not in body["aggs"]["by_author"]["composite"]


def test_collect_authors_merges_aliases_and_falls_back_to_name(metrics, monkeypatch):
    rows = [
        # one person, two git names → one author
        _bucket("u1", "Ada L.", 3, first=1000, last=5000),
        _bucket("u1", "Ada Lovelace", 7, first=2000, last=9000),
        # no uuid → keyed by author_name
        _bucket(None, "Grace", 2, first=4000, last=4000),
        _bucket(None, "Linus", 1, first=3000, last=3000),
        # neither uuid nor name
        _bucket(None, None, 1),
    ]
    _install(monkeypatch, metrics, rows=rows)
    stats = metrics._collect_authors(
        metrics._author_page_body({"match_all": {}}, first=True, last=True)
    )
    by_key = {a["key"]: a for a in stats["authors"]}
    assert set(by_key) == {"u1", "name:Grace", "name:Linus", "name:"}
    ada = by_key["u1"]
    assert ada["doc_count"] == 10
    assert ada["label"] == "Ada Lovelace"  # the alias used most
    assert (ada["first"], ada["last"]) == (1000, 9000)
    assert by_key["name:"]["first"] is None
    assert stats["authors"][0] is ada  # most commits first
    assert stats["total_commits"] == 14


def test_collect_authors_returns_none_when_a_later_page_fails(metrics, monkeypatch):
    """A partial author list is a silent truncation — refuse it."""
    monkeypatch.setattr(metrics, "_AUTHOR_PAGE_SIZE", 2)
    rows = [_bucket(f"u{i}", f"A{i}", 1) for i in range(5)]
    _install(monkeypatch, metrics, rows=rows, fail_on_page=2)
    assert (
        metrics._collect_authors(metrics._author_page_body({"match_all": {}})) is None
    )


def test_collect_authors_flags_truncation_at_the_hard_cap(metrics, monkeypatch):
    monkeypatch.setattr(metrics, "_AUTHOR_PAGE_SIZE", 2)
    monkeypatch.setattr(metrics, "_AUTHOR_BUCKET_CAP", 4)
    rows = [_bucket(f"u{i}", f"A{i}", 1) for i in range(9)]
    fake = _install(monkeypatch, metrics, rows=rows)
    stats = metrics._collect_authors(metrics._author_page_body({"match_all": {}}))
    assert stats["truncated"] is True
    assert len(stats["authors"]) == 4
    assert fake.pages_served == 2
    # The denominator stays the true hit count, not the truncated sum.
    assert stats["total_commits"] == 9
    assert "truncated at 4 author buckets" in metrics._author_truncation_note(stats)


def _now_ms() -> int:
    from datetime import datetime, timezone

    return int(datetime.now(timezone.utc).timestamp() * 1000)


def _big_repo_rows(now: int) -> list[dict[str, Any]]:
    """1,300 authors: 1,000 veterans with many commits, then 300
    newcomers with one recent commit each — the tail a ``terms`` agg of
    size 1000 would have dropped."""
    old = now - 900 * DAY_MS
    rows = [
        _bucket(f"v{i:04d}", f"Veteran {i}", 50, first=old, last=old + DAY_MS)
        for i in range(1000)
    ]
    recent = now - 5 * DAY_MS
    rows += [
        _bucket(f"n{i:04d}", f"Newcomer {i}", 1, first=recent, last=recent)
        for i in range(300)
    ]
    return rows


def test_new_contributors_counts_the_low_commit_tail(metrics, monkeypatch):
    monkeypatch.setattr(metrics, "_AUTHOR_PAGE_SIZE", 500)
    fake = _install(monkeypatch, metrics, rows=_big_repo_rows(_now_ms()))
    result = metrics._metric_new_contributors(FULL, BASE, 90)
    assert result.value == "300"
    assert len(fake.author_bodies) == 3  # 500 + 500 + 300
    os_trace = next(t for t in result.queries if t.engine == "opensearch")
    assert os_trace.result_summary == "300 new authors out of 1300 total"
    assert all(e["label"].startswith("Newcomer") for e in result.examples)


def test_occasional_and_inactive_count_every_author(metrics, monkeypatch):
    monkeypatch.setattr(metrics, "_AUTHOR_PAGE_SIZE", 500)
    _install(monkeypatch, metrics, rows=_big_repo_rows(_now_ms()))

    occasional = metrics._metric_occasional_contributors(FULL, BASE, 90)
    assert occasional.value == "300"
    assert occasional.secondary == "300 of 1300 active contributors · 23%"

    inactive = metrics._metric_inactive_contributors(FULL, BASE, 90)
    assert inactive.value == "1000"
    assert inactive.secondary == "1000 of 1300 all-time contributors · 77%"
    assert inactive.visual["fraction"] == pytest.approx(1000 / 1300)


def test_demographics_total_is_not_capped(metrics, monkeypatch):
    monkeypatch.setattr(metrics, "_AUTHOR_PAGE_SIZE", 500)
    _install(monkeypatch, metrics, rows=_big_repo_rows(_now_ms()))
    result = metrics._metric_demographics(FULL, BASE, 90)
    assert result.value == "1300"
    assert result.label == "total contributors (all-time, OpenSearch)"
    assert "50300 commits" in result.secondary
    assert "recent arrivals 300" in result.secondary
    assert "dormant 1000" in result.secondary
    assert sum(s["value"] for s in result.visual["segments"]) == 1300


def test_demographics_label_says_so_when_truncated(metrics, monkeypatch):
    monkeypatch.setattr(metrics, "_AUTHOR_PAGE_SIZE", 2)
    monkeypatch.setattr(metrics, "_AUTHOR_BUCKET_CAP", 4)
    now = _now_ms()
    rows = [_bucket(f"u{i}", f"A{i}", 1, first=now, last=now) for i in range(9)]
    _install(monkeypatch, metrics, rows=rows)
    result = metrics._metric_demographics(FULL, BASE, 90)
    assert result.value == "4"
    assert "truncated" in result.label
    assert "truncated at 4 author buckets" in result.secondary


def test_absence_factor_denominator_is_the_true_commit_total(metrics, monkeypatch):
    # 4 authors read (cap), 40 commits between them — but the window
    # holds 100 commits. Half of *100* needs 3 authors (15+15+20 ≥ 50);
    # half of the bucket sum (old behaviour) would have needed only 2.
    monkeypatch.setattr(metrics, "_AUTHOR_PAGE_SIZE", 2)
    monkeypatch.setattr(metrics, "_AUTHOR_BUCKET_CAP", 4)
    rows = [
        _bucket("a", "A", 20),
        _bucket("b", "B", 15),
        _bucket("c", "C", 15),
        _bucket("d", "D", 5),
        _bucket("e", "E", 45),  # beyond the cap, never read
    ]
    fake = _install(monkeypatch, metrics, rows=rows, total=100)
    result = metrics._metric_absence_factor(FULL, BASE, 90)
    assert all(b["track_total_hits"] is True for b in fake.author_bodies)
    assert result.value == "3"
    assert "of 100 commits" in result.secondary
    assert "truncated at 4 author buckets" in result.secondary
    assert result.visual["bars"][0] == {
        "label": "A",
        "value": 20,
        "share": pytest.approx(0.20),
        "bar": pytest.approx(1.0),
    }


def test_absence_factor_merges_aliases_like_contributors(metrics, monkeypatch):
    # Split over two git names, "u1" looks like two 30 % authors; merged
    # it is one person carrying 60 % → bus factor 1.
    rows = [
        _bucket("u1", "Ada L.", 30),
        _bucket("u1", "Ada Lovelace", 30),
        _bucket("u2", "Grace", 40),
    ]
    _install(monkeypatch, metrics, rows=rows)
    result = metrics._metric_absence_factor(FULL, BASE, 90)
    assert result.value == "1"
    assert result.secondary.startswith("top 1 of 2 contributors carry 60% of 100")


@pytest.mark.parametrize(
    ("fn_name", "expected"),
    [
        ("_metric_occasional_contributors", "300"),
        ("_metric_inactive_contributors", "1000"),
        ("_metric_demographics", "1300"),
        ("_metric_absence_factor", "503"),
        ("_metric_new_contributors", "300"),
    ],
)
def test_python_recipe_reproduces_the_paginated_number(
    metrics, monkeypatch, fn_name, expected
):
    """The "reproduce" script must page and merge exactly like the hub."""
    monkeypatch.setattr(metrics, "_AUTHOR_PAGE_SIZE", 500)
    fake = _install(monkeypatch, metrics, rows=_big_repo_rows(_now_ms()))
    result = getattr(metrics, fn_name)(FULL, BASE, 90)
    assert result.value == expected

    # Stand-in for the hub's console API: same envelope, same pagination.
    console_calls: list[dict[str, Any]] = []

    class _Resp:
        def __init__(self, payload):
            self._payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self._payload

    def _console_post(url, json=None, auth=None, timeout=None):  # noqa: A002
        console_calls.append(copy.deepcopy(json))
        if "opensearch" not in url:
            return _Resp({"rows": []})
        raw = fake(GIT_PATH, json["query"])
        return _Resp({"raw": {"aggregations": raw["aggregations"]}})

    requests_stub = types.ModuleType("requests")
    requests_stub.post = _console_post
    auth_stub = types.ModuleType("requests.auth")
    auth_stub.HTTPBasicAuth = lambda *a: None
    monkeypatch.setitem(sys.modules, "requests", requests_stub)
    monkeypatch.setitem(sys.modules, "requests.auth", auth_stub)
    monkeypatch.setenv("OPENPULSE_TOKEN", "x")

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        exec(compile(result.recipes["python"], "<recipe>", "exec"), {})  # noqa: S102
    assert out.getvalue().strip().endswith(f"= {expected}")
    os_calls = [c for c in console_calls if isinstance(c.get("query"), dict)]
    assert len(os_calls) == 3  # first page + two follow-ups
