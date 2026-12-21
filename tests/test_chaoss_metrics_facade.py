"""``chaoss.metrics`` became a package; this pins what callers rely on.

* every module-level name the single-file module had is still reachable as
  ``chaoss.metrics.<name>`` (routes, the hub panel, the AI tool and several
  tests reach in, private helpers included);
* rebinding a name on the package reaches the metric bodies, which now live
  in submodules with their own globals — that is how tests stub
  ``_crawl_repo_iri`` or shrink ``_AUTHOR_PAGE_SIZE``.

``_cypher_str`` and ``_neo4j_repo_run`` are gone on purpose: the crawler's
graph moved from Neo4j into the SPARQL store, and the metrics that read it
build SPARQL through ``_crawl_repo_iri`` instead.
"""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("HUB_AUTH", "test-only-password")

from open_pulse.gui.hub.chaoss import metrics  # noqa: E402

# Top-level names of the former ``chaoss/metrics.py`` (less the two Neo4j
# helpers, see the module docstring).
FORMER_NAMES = """
    METRIC_SOURCE_BLURB METRIC_SOURCE_COLUMNS MetricResult MetricSpec QueryTrace
    REGISTRY UNAVAILABLE_LABEL UNAVAILABLE_VALUE _API_PATH_BY_ENGINE
    _AUTHOR_BUCKET_CAP _AUTHOR_PAGE_SIZE _BOT_PATTERNS _COVERAGE_SHIELDS_RE
    _COVERAGE_TEXT_RE _ENGINE_SOURCE _GIT_SEARCH_PATH _OCCASIONAL_THRESHOLD
    _ORIGIN_FORMS_TTL_S _README_CARD_ROOT_REL _README_SCAN_BYTES _REPO_PART_RE
    _TTFA_FIELDS _author_page_body _author_recipe_prelude _author_truncation_note
    _build_recipes _collect_authors _from_gh_url _gh_repos_index_row
    _git_origin_forms _iso _issues_count _js_pretty_object _metric_absence_factor
    _metric_academic_impact _metric_activity_dates _metric_bot_activity
    _metric_burstiness _metric_closure_ratio _metric_code_lines _metric_committers
    _metric_contributors _metric_cr_accepted _metric_cr_declined _metric_cr_duration
    _metric_cr_reviews _metric_demographics _metric_docs_discoverability
    _metric_first_response _metric_inactive_contributors _metric_issue_resolution
    _metric_issue_response_time _metric_issues_active _metric_issues_closed
    _metric_issues_new _metric_languages _metric_license_coverage _metric_licenses
    _metric_new_contributors _metric_occasional_contributors _metric_org_diversity
    _metric_pr_time_to_close _metric_project_popularity _metric_release_frequency
    _metric_self_merge _metric_sources_cache _metric_technical_fork
    _metric_test_coverage _metric_upstream_dependencies
    _now_minus_days _origin_filter _origin_forms_cache _parse_test_coverage
    _pr_count_metric _pr_percentile_metric _py_pretty_dict _read_readme_card
    _short_license _to_gh_url _ttfa_aggs _ttfa_read _xsd_datetime is_valid_repo_full
    is_valid_repo_part log mark_unavailable metric_sources os_mod spec_for stores
    window_label
""".split()


@pytest.mark.parametrize("name", FORMER_NAMES)
def test_former_module_level_name_is_still_exported(name: str) -> None:
    assert hasattr(metrics, name), name


def test_every_registered_compute_is_exported() -> None:
    exported = {n for n in vars(metrics) if n.startswith("_metric_")}
    for spec in metrics.REGISTRY:
        assert spec.compute.__name__ in exported, spec.slug


def test_rebinding_on_the_package_reaches_the_submodules(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = metrics.backends._AUTHOR_PAGE_SIZE
    monkeypatch.setattr(metrics, "_AUTHOR_PAGE_SIZE", 7)
    assert metrics.backends._AUTHOR_PAGE_SIZE == 7
    assert metrics.recipes._AUTHOR_PAGE_SIZE == 7
    assert metrics._author_page_body({})["aggs"]["by_author"]["composite"]["size"] == 7

    calls: list[str] = []
    monkeypatch.setattr(
        metrics,
        "_crawl_repo_iri",
        lambda full: calls.append(full) or "<https://github.com/acme/widget>",
    )
    monkeypatch.setattr(metrics.stores, "sparql_select", lambda q: [])
    metrics._metric_technical_fork("acme/widget", "https://github.com/acme/widget", 90)
    assert calls == ["acme/widget"]

    monkeypatch.undo()
    assert metrics._AUTHOR_PAGE_SIZE == original
    assert metrics.backends._AUTHOR_PAGE_SIZE == original
    assert metrics.graph_metrics._crawl_repo_iri is metrics.backends._crawl_repo_iri
