"""Project-level roll-up of CHAOSS metrics (``chaoss/rollup.py``).

A project aggregates each metric across up to ~150 repositories. The rule
must match what the per-repo value means — summing ratios or medians
produces numbers like "self-merge = 37". These tests pin:

- every registered metric declares a roll-up rule (adding a metric without
  one fails here);
- each rule's arithmetic, table-driven, including the reported bugs;
- repos without a usable value are excluded and counted;
- the JSON shape the project page consumes stays backward compatible.
"""

from __future__ import annotations

import inspect
import os
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import pytest

# Importing the hub's CHAOSS modules pulls in ``hub.config.load_settings``,
# which refuses to start without ``HUB_AUTH``. The registry is needed at
# collection time (parametrize), so this cannot wait for a fixture.
os.environ.setdefault("HUB_AUTH", "test-only-password")

from open_pulse.gui.hub.chaoss import metrics as metrics_mod  # noqa: E402
from open_pulse.gui.hub.chaoss import rollup  # noqa: E402


def _res(value: str, **kw: Any) -> metrics_mod.MetricResult:
    return metrics_mod.MetricResult(
        slug=kw.pop("slug", "x"),
        value=value,
        label=kw.pop("label", ""),
        secondary=kw.pop("secondary", None),
        queries=[],
        notes="",
        **kw,
    )


def _spec(agg: str | None, **kw: Any) -> SimpleNamespace:
    base = {
        "slug": "x",
        "agg": agg,
        "agg_numeric": "value",
        "value_kind": "count",
        "agg_unit": "count",
        "agg_label": "",
    }
    return SimpleNamespace(**{**base, **kw})


def _real(slug: str) -> metrics_mod.MetricSpec:
    spec = metrics_mod.spec_for(slug)
    assert spec is not None, slug
    return spec


# ── Registry declarations ────────────────────────────────────────────────


@pytest.mark.parametrize("spec", metrics_mod.REGISTRY, ids=lambda s: s.slug)
def test_every_metric_declares_a_rollup(spec: metrics_mod.MetricSpec) -> None:
    assert spec.agg is not None, (
        f"metric {spec.slug!r} declares no project roll-up: set agg= (and "
        "agg_numeric / value_kind / agg_unit) on its MetricSpec"
    )
    assert spec.agg in rollup.AGG_RULES
    assert spec.agg_numeric in rollup.EXTRACTORS
    assert spec.value_kind in rollup.VALUE_KINDS
    assert spec.agg_unit in rollup.UNITS


def test_new_metric_without_declaration_is_caught() -> None:
    """The dataclass default is "undeclared", so the test above really does
    fail for a metric added without a rule — and at runtime such a metric
    rolls up to nothing instead of a sum."""
    spec = metrics_mod.MetricSpec(
        slug="brand_new",
        name="n",
        category="c",
        chaoss_level="l",
        chaoss_url="u",
        question="q",
        description="d",
        is_time_based=False,
        compute=lambda full, url, window: _res("1"),
    )
    assert spec.agg is None
    agg = rollup.aggregate(spec, [_res("5"), _res("7")])
    assert agg["value"] is None
    assert agg["aggregation"] == "none"


def test_registry_slugs_are_unique() -> None:
    slugs = [s.slug for s in metrics_mod.REGISTRY]
    assert len(slugs) == len(set(slugs))


# Rules follow from what the value is: never sum a ratio, a duration median,
# a score or a boolean.
_ALLOWED = {
    "count": {"sum", "mean", "median", "max", "distinct", "sum_distinct"},
    "distinct_count": {"sum", "mean", "median", "max", "distinct"},
    "ratio": {"weighted_ratio", "median"},
    "duration": {"median"},
    "score": {"mean", "median"},
    "boolean": {"share_true"},
    "text": {"none"},
}


@pytest.mark.parametrize("spec", metrics_mod.REGISTRY, ids=lambda s: s.slug)
def test_rule_is_consistent_with_value_kind(spec: metrics_mod.MetricSpec) -> None:
    assert spec.agg in _ALLOWED[spec.value_kind]


@pytest.mark.parametrize(
    ("slug", "rule"),
    [
        # The reported bugs.
        ("self_merge", "weighted_ratio"),
        ("bot_activity", "weighted_ratio"),
        ("closure_ratio", "weighted_ratio"),
        ("issue_resolution", "median"),
        ("cr_duration", "median"),
        ("pr_time_to_close", "median"),
        ("first_response", "median"),
        ("issue_response_time", "median"),
        ("burstiness", "median"),
        ("absence_factor", "median"),
        ("cr_reviews", "sum"),
        ("inactive_contributors", "sum"),
        ("licenses_declared", "share_true"),
        ("license_coverage", "share_true"),
        ("software_citations", "sum_distinct"),
    ],
)
def test_declared_rule(slug: str, rule: str) -> None:
    assert _real(slug).agg == rule


def test_extractors_match_the_strings_metrics_emit() -> None:
    """Some extractors key on display strings the metric functions emit.
    Guard against those drifting apart."""
    # ``metrics`` is a package: the metric bodies live in its submodules.
    src = "\n".join(
        inspect.getsource(mod)
        for mod in vars(metrics_mod).values()
        if inspect.ismodule(mod)
        and mod.__name__.startswith(metrics_mod.__name__ + ".")
    )
    for needle in (
        'label = "stars"',
        'label="releases / year"',
        '"no releases"',
        " closed of {total} PRs",
        " of {total_merged} merged PRs",
        " of {total} commits matched a bot pattern",
        '"kind": "pill_cloud", "pills": languages',
    ):
        assert needle in src, needle


# ── Number extraction ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("42", 42.0),
        ("1,234", 1234.0),
        ("62%", 0.62),
        ("3.5 d", 3.5),
        ("12.0 h", 12.0),
        ("+0.25", 0.25),
        ("-0.40", -0.40),
        ("−0.40", -0.40),
        ("0", 0.0),
        ("—", None),
        ("", None),
        (None, None),
        ("✓", None),
        ("MIT", None),
        ("n/a", None),
    ],
)
def test_parse_number(text: Any, expected: float | None) -> None:
    got = rollup.parse_number(text)
    assert got == (pytest.approx(expected) if expected is not None else None)


@dataclass
class _Case:
    slug: str
    result: Any
    value: float | None
    num: float | None = None
    den: float | None = None


_DONUT = {"kind": "donut", "fraction": 0.4, "tone": "info"}

_EXTRACT_CASES = [
    # Headline is a COUNT; the donut carries a ratio — the count must win.
    _Case(
        "cr_reviews",
        _res("12", secondary="12 of 30 PRs (40%) had a non-bot review", visual=_DONUT),
        12.0,
    ),
    _Case(
        "inactive_contributors",
        _res("8", secondary="8 of 20 all-time contributors · 40%", visual=_DONUT),
        8.0,
    ),
    # absence_factor emits rank_bars under "bars"; the number is the headline.
    _Case(
        "absence_factor",
        _res(
            "3",
            visual={
                "kind": "rank_bars",
                "bars": [{"label": "a", "value": 90, "share": 0.5, "bar": 1.0}],
                "tone": "warn",
            },
        ),
        3.0,
    ),
    _Case("absence_factor", _res("—", label="no commits in window"), None),
    # Ratios expose numerator / denominator through ``secondary``.
    _Case(
        "self_merge",
        _res("25%", secondary="5 of 20 merged PRs", visual=_DONUT),
        0.25,
        5.0,
        20.0,
    ),
    _Case(
        "closure_ratio",
        _res("63%", secondary="12 closed of 19 PRs · 10 merged · 7 still open"),
        12 / 19,
        12.0,
        19.0,
    ),
    _Case(
        "bot_activity",
        _res("3%", secondary="3 of 100 commits matched a bot pattern"),
        0.03,
        3.0,
        100.0,
    ),
    # Counts that contradict the headline are not trusted.
    _Case("self_merge", _res("25%", secondary="9 of 10 merged PRs"), 0.25),
    _Case("self_merge", _res("25%", secondary=None), 0.25),
    _Case("self_merge", _res("—", label="no merged PRs in window"), None),
    _Case("burstiness", _res("+0.31"), 0.31),
    _Case("burstiness", _res("-0.12"), -0.12),
    _Case("issue_resolution", _res("4.5 d"), 4.5),
    _Case("first_response", _res("7.0 h"), 7.0),
    _Case("code_lines", _res("12,345"), 12345.0),
    _Case("test_coverage", _res("85%"), 0.85),
    _Case("docs_discoverability", _res("3/4"), 0.75, 3.0, 4.0),
    _Case("docs_discoverability", _res("—"), None),
    _Case("licenses_declared", _res("✓", label="MIT"), 1.0),
    _Case("licenses_declared", _res("✗", label="no license declared"), 0.0),
    _Case("license_coverage", _res("Apache-2.0"), 1.0),
    _Case("license_coverage", _res("✗"), 0.0),
    _Case("license_coverage", _res("—", label="repo not in index"), None),
    # Popularity: only a stars headline is comparable across repos.
    _Case("project_popularity", _res("120", label="stars"), 120.0),
    _Case("project_popularity", _res("7", label="dependents"), None),
    _Case("project_popularity", _res("—", label="no popularity signal"), None),
    # Release frequency: a rate, or a bare count when no cadence exists.
    _Case("release_frequency", _res("4.2", label="releases / year"), 4.2),
    _Case("release_frequency", _res("0", label="no releases"), 0.0),
    _Case("release_frequency", _res("3", label="releases (no cadence yet)"), None),
    _Case("release_frequency", _res("—", label="query error"), None),
]


@pytest.mark.parametrize(
    "case", _EXTRACT_CASES, ids=lambda c: f"{c.slug}:{c.result.value}"
)
def test_per_repo_number(case: _Case) -> None:
    rn = rollup.repo_number(_real(case.slug), case.result)
    if case.value is None:
        assert rn.value is None
    else:
        assert rn.value == pytest.approx(case.value)
    assert rn.num == case.num
    assert rn.den == case.den


# ── Aggregation rules ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("rule", "values", "expected"),
    [
        ("sum", ["1", "2", "3", "10"], 16.0),
        ("mean", ["1", "2", "3", "10"], 4.0),
        ("median", ["1", "2", "3", "10"], 2.5),
        ("median", ["1", "2", "100"], 2.0),
        ("max", ["1", "2", "3", "10"], 10.0),
        ("none", ["1", "2", "3", "10"], None),
        ("sum", [], None),
        ("median", ["—", "—"], None),
    ],
)
def test_basic_rules(rule: str, values: list[str], expected: float | None) -> None:
    agg = rollup.aggregate(_spec(rule), [_res(v) for v in values])
    assert agg["rule"] == rule
    assert agg["aggregation"] == rule
    assert agg["value"] == (pytest.approx(expected) if expected is not None else None)


def test_self_merge_150_repos_is_a_ratio_not_a_sum() -> None:
    results = [_res("25%", secondary="5 of 20 merged PRs") for _ in range(150)]
    agg = rollup.aggregate(_real("self_merge"), results)
    assert agg["value"] == pytest.approx(0.25)  # was 37.5 when summed
    assert agg["display"] == "25%"
    assert agg["aggregation"] == "weighted_ratio"
    assert agg["numerator"] == 750
    assert agg["denominator"] == 3000
    assert agg["repos_counted"] == 150
    assert agg["sum"] is None
    assert "pooled" in agg["label"]


def test_weighted_ratio_weights_by_denominator() -> None:
    results = [
        _res("100%", secondary="1 of 1 merged PRs"),
        _res("0%", secondary="0 of 99 merged PRs"),
    ]
    agg = rollup.aggregate(_real("self_merge"), results)
    assert agg["value"] == pytest.approx(0.01)  # an unweighted mean says 0.5


def test_weighted_ratio_without_counts_falls_back_to_median() -> None:
    results = [
        _res("10%", secondary="1 of 10 merged PRs"),
        _res("20%"),
        _res("90%", secondary="9 of 10 merged PRs"),
    ]
    agg = rollup.aggregate(_real("self_merge"), results)
    assert agg["rule"] == "weighted_ratio"
    assert agg["aggregation"] == "median"
    assert agg["value"] == pytest.approx(0.20)
    assert "median of repository ratios" in agg["label"]
    assert "numerator" not in agg


def test_bot_activity_is_pooled() -> None:
    results = [
        _res("50%", secondary="5 of 10 commits matched a bot pattern"),
        _res("0%", secondary="0 of 990 commits matched a bot pattern"),
    ]
    agg = rollup.aggregate(_real("bot_activity"), results)
    assert agg["value"] == pytest.approx(0.005)
    assert agg["display"] == "0.5%"


@pytest.mark.parametrize(
    ("slug", "values", "expected", "display"),
    [
        ("issue_resolution", ["2.0 d", "4.0 d", "30.0 d"], 4.0, "4.0 d"),
        ("cr_duration", ["1.0 d", "3.0 d"], 2.0, "2.0 d"),
        ("pr_time_to_close", ["1.0 d", "2.0 d", "9.0 d"], 2.0, "2.0 d"),
        ("first_response", ["1.0 h", "5.0 h", "48.0 h"], 5.0, "5.0 h"),
        ("issue_response_time", ["2.0 h", "6.0 h"], 4.0, "4.0 h"),
        ("burstiness", ["+0.50", "-0.10", "+0.20"], 0.20, "+0.20"),
    ],
)
def test_medians_and_scores_are_not_summed(
    slug: str, values: list[str], expected: float, display: str
) -> None:
    agg = rollup.aggregate(_real(slug), [_res(v) for v in values])
    assert agg["aggregation"] == "median"
    assert agg["value"] == pytest.approx(expected)
    assert agg["display"] == display
    assert agg["sum"] is None
    assert agg["label"].startswith("median of repository")


def test_duration_label_says_median_of_medians() -> None:
    agg = rollup.aggregate(_real("issue_resolution"), [_res("2.0 d")])
    assert agg["label"] == "median of repository medians"


def test_absence_factor_yields_a_number() -> None:
    def bars(n: int) -> dict[str, Any]:
        return {
            "kind": "rank_bars",
            "bars": [{"label": f"p{i}", "value": 10, "share": 0.1} for i in range(n)],
            "tone": "warn",
        }

    results = [
        _res("1", visual=bars(3)),
        _res("2", visual=bars(5)),
        _res("7", visual=bars(8)),
        _res("—", label="no commits in window"),
    ]
    agg = rollup.aggregate(_real("absence_factor"), results)
    assert agg["value"] == pytest.approx(2.0)  # was always None
    assert agg["display"] == "2"
    assert agg["repos_counted"] == 3
    assert agg["repos_total"] == 4
    assert agg["min"] == 1.0


def test_cr_reviews_sums_the_count_not_the_donut_fraction() -> None:
    results = [
        _res(
            "12",
            secondary="12 of 30 PRs (40%) had a non-bot review",
            visual={"kind": "donut", "fraction": 0.4, "tone": "warn"},
        ),
        _res(
            "3",
            secondary="3 of 4 PRs (75%) had a non-bot review",
            visual={"kind": "donut", "fraction": 0.75, "tone": "good"},
        ),
    ]
    agg = rollup.aggregate(_real("cr_reviews"), results)
    assert agg["value"] == pytest.approx(15.0)  # was 1.15
    assert agg["display"] == "15"


def test_inactive_contributors_sums_the_count_and_is_flagged() -> None:
    donut = {"kind": "donut", "fraction": 0.5, "tone": "warn"}
    agg = rollup.aggregate(
        _real("inactive_contributors"),
        [_res("8", visual=donut), _res("2", visual=donut)],
    )
    assert agg["value"] == pytest.approx(10.0)
    assert agg["approx"] is True
    assert "counted more than once" in agg["approx_note"]
    assert "counted more than once" in agg["label"]


def test_share_true_counts_repos() -> None:
    results = (
        [_res("✓", label="MIT")] * 42
        + [_res("✗", label="no license declared")] * 100
        + [None] * 8
    )
    agg = rollup.aggregate(_real("licenses_declared"), results)
    assert agg["aggregation"] == "share_true"
    assert agg["true_count"] == 42
    assert agg["display"] == "42 of 142 repos"
    assert agg["value"] == pytest.approx(42 / 142)
    assert agg["repos_counted"] == 142
    assert agg["repos_total"] == 150
    assert agg["repos_unavailable"] == 8


def test_distinct_unions_languages() -> None:
    def langs(*names: str) -> metrics_mod.MetricResult:
        return _res(
            str(len(names)), visual={"kind": "pill_cloud", "pills": list(names)}
        )

    results = [
        langs("Python", "C"),
        langs("python", "Rust"),
        _res("—", label="no language declared"),
    ]
    agg = rollup.aggregate(_real("programming_languages"), results)
    assert agg["value"] == pytest.approx(3.0)  # a sum would say 4
    assert agg["repos_counted"] == 2


def test_sum_distinct_counts_a_shared_paper_once() -> None:
    """Two repositories declaring the same paper add its citations once."""

    def cited(*papers: tuple[str, int]) -> metrics_mod.MetricResult:
        return _res(
            str(sum(n for _, n in papers)),
            examples=[
                {"label": iri, "detail": iri, "source": "OpenAlex", "count": str(n)}
                for iri, n in papers
            ],
        )

    shared = "https://doi.org/10.1/shared"
    results = [
        cited((shared, 40), ("https://doi.org/10.1/own", 5)),
        cited((shared.upper().replace("HTTPS://DOI.ORG", "https://doi.org"), 40)),
        _res("—", label="no describing paper counted"),
    ]
    agg = rollup.aggregate(_real("software_citations"), results)
    assert agg["value"] == pytest.approx(45.0)  # a sum would say 85
    assert agg["distinct_items"] == 2
    assert agg["repos_counted"] == 2
    assert agg["display"] == "45"


def test_sum_distinct_skips_a_result_without_per_paper_counts() -> None:
    """A result listing no per-paper count (cached before the counts were
    exposed) is left out, not summed blindly."""
    agg = rollup.aggregate(_real("software_citations"), [_res("12")])
    assert agg["value"] is None
    assert agg["repos_counted"] == 0


def test_text_only_metric_has_no_project_number() -> None:
    spec = _spec("none", value_kind="text", agg_numeric="none")
    agg = rollup.aggregate(spec, [_res("MIT"), _res("GPL-3.0")])
    assert agg["value"] is None
    assert agg["display"] == "—"
    assert agg["repos_counted"] == 0
    assert "see per-repository values" in agg["label"]


# ── Exclusion of repos without a usable value ────────────────────────────


def test_unavailable_and_valueless_repos_are_excluded_and_counted() -> None:
    failed = _res("0", label="backend down")
    failed.unavailable = True  # marker added by the availability fix
    errored = _res("0", label="backend down")
    errored.error = "opensearch timeout"
    results = [
        _res("10"),
        _res("30"),
        _res("—", label="no data"),  # computed, nothing to report
        _res("not a number"),
        None,  # compute crashed
        failed,
        errored,
    ]
    agg = rollup.aggregate(_spec("mean"), results)
    assert agg["value"] == pytest.approx(20.0)  # the fake zeros would say 10
    assert agg["repos_counted"] == 2
    assert agg["n_with_value"] == 2
    assert agg["repos_total"] == 7
    assert agg["n_repos"] == 7
    assert agg["repos_unavailable"] == 3


def test_results_without_the_marker_attributes_still_work() -> None:
    """Cache entries pickled before the marker existed lack the attribute."""
    legacy = SimpleNamespace(value="4", label="", secondary=None, visual=None)
    assert not rollup.is_unavailable(legacy)
    assert rollup.aggregate(_spec("sum"), [legacy, legacy])["value"] == 8.0


def test_all_repos_unavailable_gives_no_value() -> None:
    agg = rollup.aggregate(_real("self_merge"), [None, None])
    assert agg["value"] is None
    assert agg["display"] == "—"
    assert agg["repos_counted"] == 0
    assert agg["repos_total"] == 2


# ── Display + API shape ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("value", "unit", "exact", "expected"),
    [
        (None, "count", True, "—"),
        (1234.0, "count", True, "1,234"),
        (2.5, "count", True, "2.5"),
        (4.0, "count", False, "4.0"),
        (0.25, "ratio", True, "25%"),
        (0.005, "ratio", True, "0.5%"),
        (0.0, "ratio", True, "0%"),
        (3.25, "d", True, "3.2 d"),
        (-0.4, "score", True, "-0.40"),
        (2.0, "per_year", True, "2.0 / yr"),
    ],
)
def test_format_value(
    value: float | None, unit: str, exact: bool, expected: str
) -> None:
    assert rollup.format_value(value, unit, exact=exact) == expected


_LEGACY_KEYS = {"rule", "n_repos", "n_with_value", "sum", "mean", "min", "max", "value"}
_NEW_KEYS = {"aggregation", "label", "display", "repos_counted", "repos_total"}


@pytest.mark.parametrize("spec", metrics_mod.REGISTRY, ids=lambda s: s.slug)
def test_aggregate_shape_is_backward_compatible(spec: metrics_mod.MetricSpec) -> None:
    agg = rollup.aggregate(spec, [None])
    assert _LEGACY_KEYS <= set(agg)
    assert _NEW_KEYS <= set(agg)
    assert agg["label"]


def test_project_endpoint_reports_the_aggregation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    monkeypatch.setenv("CHAOSS_PROJECT_CACHE_DIR", str(tmp_path))
    from open_pulse.gui.hub.chaoss import routes

    repos = [f"org/repo{i}" for i in range(150)]
    computed = [
        (full, {"self_merge": _res("25%", secondary="5 of 20 merged PRs")})
        for full in repos[:149]
    ] + [(repos[149], {"self_merge": None})]
    monkeypatch.setattr(routes, "_project_or_404", lambda project: repos)
    monkeypatch.setattr(
        routes, "_compute_project_cached", lambda *a, **k: (computed, None)
    )

    out = routes.chaoss_api_project_metric_one(
        "demo", "self_merge", window=180, refresh=False
    )
    assert out["aggregate"]["value"] == pytest.approx(0.25)
    assert out["aggregation"] == "weighted_ratio"
    assert out["repos_counted"] == 149
    assert out["repo_count"] == 150
    assert len(out["repositories"]) == 150
    assert out["repositories"][0]["numeric"] == pytest.approx(0.25)
    assert out["repositories"][-1] == {
        "repo": "org/repo149",
        "value": "—",
        "numeric": None,
    }

    spec = _real("self_merge")
    monkeypatch.setattr(routes.metrics_mod, "REGISTRY", [spec])
    allm = routes.chaoss_api_project_metrics(
        "demo", window=180, category=None, refresh=False
    )
    (entry,) = allm["metrics"]
    assert entry["slug"] == "self_merge"
    assert entry["aggregation"] == "weighted_ratio"
    assert entry["repos_counted"] == 149
    assert entry["aggregate"]["display"] == "25%"
