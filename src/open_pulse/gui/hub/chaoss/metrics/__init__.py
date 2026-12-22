"""CHAOSS metrics computed live against the four open-pulse stores.

Each metric in this module is a tiny pipeline:

1. Build the query text for each store it touches (SPARQL — the
   metadata graphs and the crawl graph — / OpenSearch). The query text is kept around verbatim so it
   can be displayed on the page — the *transparency* property is the
   whole point of this section: a visitor must be able to see the
   exact statement that produced the number, copy it, and run it
   themselves in the ``/databases`` console.
2. Execute it.
3. Collapse the raw responses into a single ``MetricResult`` carrying
   the headline value, a secondary breakdown, an optional time
   series, and the trace of every query that ran (text + summary +
   error).

The compute functions are intentionally written in long form rather
than via a clever DSL — the verbosity is the point. Future authors
will read these to learn what a CHAOSS metric *means* and what the
open-pulse data plane looks like.

The metrics implemented here are the first five from the SDSC
"Level 0" list (see Open_Pulse_CHAOSS_Metrics.pdf, page 5):

* ``contributors`` – Community / windowed
* ``new_contributors`` – Community / windowed
* ``technical_fork`` – Popularity / snapshot
* ``licenses_declared`` – FAIR-quality / snapshot
* ``academic_impact`` – Popularity / hybrid (publications by the
  contributors; the list is a snapshot but publication dates form a
  series)
* ``software_citations`` – Popularity / snapshot with a yearly series
  (works citing the software's own paper, from the OpenAlex counts GME
  records on the paper)

Layout
------
``model``            result / spec types, repo-slug validation
``backends``         query-side helpers (crawl-graph IRI, windows, origin
                     filter, author pagination, index readers)
``recipes``          reproduce-recipe builders
``git_metrics``      metrics on the git commit index
``github_metrics``   metrics on the GitHub issue / PR indices
``graph_metrics``    SPARQL snapshot metrics (metadata + crawl graph)
``index_metrics``    ``github_repos`` index / README-card metrics

This ``__init__`` holds the registry and re-exports every name the old
single-file module had, so ``chaoss.metrics.<name>`` keeps working for
callers and tests alike.
"""

# ruff: noqa: F401 — this module is the public facade; the imports are re-exports.
from __future__ import annotations

import inspect
import logging
import re
import sys
import types
from typing import Any

from open_pulse.services.crawl_rdf import from_gh_url as _from_gh_url
from open_pulse.services.crawl_rdf import gh_url as _to_gh_url

from ...knowledge import opensearch as os_mod, stores
from . import (
    backends,
    git_metrics,
    github_metrics,
    graph_metrics,
    index_metrics,
    model,
    recipes,
    traces,
)
from .backends import (
    _CRAWL_GRAPH,
    _CRAWL_PREFIX,
    _AUTHOR_BUCKET_CAP,
    _AUTHOR_PAGE_SIZE,
    _COVERAGE_SHIELDS_RE,
    _COVERAGE_TEXT_RE,
    _GIT_SEARCH_PATH,
    _ORIGIN_FORMS_TTL_S,
    _README_CARD_ROOT_REL,
    _README_SCAN_BYTES,
    _TTFA_FIELDS,
    _author_page_body,
    _author_truncation_note,
    _collect_authors,
    _crawl_repo_iri,
    _gh_repos_index_row,
    _git_origin_forms,
    _iso,
    _now_minus_days,
    _origin_filter,
    _origin_forms_cache,
    _parse_test_coverage,
    _read_readme_card,
    _ttfa_aggs,
    _ttfa_read,
    _xsd_datetime,
    window_label,
)
from .git_metrics import (
    _BOT_PATTERNS,
    _OCCASIONAL_THRESHOLD,
    _metric_absence_factor,
    _metric_activity_dates,
    _metric_bot_activity,
    _metric_burstiness,
    _metric_code_lines,
    _metric_committers,
    _metric_contributors,
    _metric_demographics,
    _metric_inactive_contributors,
    _metric_new_contributors,
    _metric_occasional_contributors,
)
from .github_metrics import (
    _issues_count,
    _metric_closure_ratio,
    _metric_cr_accepted,
    _metric_cr_declined,
    _metric_cr_duration,
    _metric_cr_reviews,
    _metric_first_response,
    _metric_issue_resolution,
    _metric_issue_response_time,
    _metric_issues_active,
    _metric_issues_closed,
    _metric_issues_new,
    _metric_pr_time_to_close,
    _metric_self_merge,
    _pr_count_metric,
    _pr_percentile_metric,
)
from .graph_metrics import (
    _metric_academic_impact,
    _metric_languages,
    _metric_licenses,
    _metric_org_diversity,
    _metric_project_popularity,
    _metric_release_frequency,
    _metric_software_citations,
    _metric_technical_fork,
    _metric_upstream_dependencies,
    _short_license,
)
from .index_metrics import (
    _metric_docs_discoverability,
    _metric_license_coverage,
    _metric_test_coverage,
)
from .model import (
    MetricResult,
    MetricSpec,
    QueryTrace,
    UNAVAILABLE_LABEL,
    UNAVAILABLE_VALUE,
    _REPO_PART_RE,
    is_valid_repo_full,
    is_valid_repo_part,
    mark_unavailable,
)
from .recipes import (
    _API_PATH_BY_ENGINE,
    _author_recipe_prelude,
    _build_recipes,
    _js_pretty_object,
    _py_pretty_dict,
)

log = logging.getLogger(__name__)


# ── Registry ─────────────────────────────────────────────────────────────

REGISTRY: list[MetricSpec] = [
    MetricSpec(
        slug="contributors",
        name="Contributors",
        category="Contributor",
        chaoss_level="Level 0 · Must-have",
        chaoss_url="https://chaoss.community/kb/metric-contributors/",
        question="Is there a community at all?",
        description=(
            "Distinct people who contributed to the repository. Computed "
            "against all three stores so the page exposes both the "
            "windowed view (OpenSearch / SPARQL) and the all-time view "
            "of the crawl graph."
        ),
        is_time_based=True,
        compute=_metric_contributors,
        agg="sum",
        value_kind="distinct_count",
    ),
    MetricSpec(
        slug="new_contributors",
        name="New Contributors",
        category="Contributor",
        chaoss_level="Level 0 · Must-have",
        chaoss_url="https://chaoss.community/kb/metric-new-contributors/",
        question="Is the community growing?",
        description=(
            "People whose *first* contribution to this repository falls "
            "inside the chosen window. SPARQL uses the typed first-date "
            "on the Contribution node; OpenSearch computes the min commit "
            "date per author client-side."
        ),
        is_time_based=True,
        compute=_metric_new_contributors,
        agg="sum",
        value_kind="distinct_count",
    ),
    MetricSpec(
        slug="technical_fork",
        name="Technical Fork",
        category="Software",
        chaoss_level="Level 0 · Must-have",
        chaoss_url="https://chaoss.community/kb/metric-technical-fork/",
        question="How often is the project being reused / developed from?",
        description=(
            "Total fork count. The GitHub-reported number comes from "
            "SPARQL (latest crawl). The crawl graph gives the in-graph "
            "count — the subset of those forks the crawler has actually "
            "walked."
        ),
        is_time_based=False,
        compute=_metric_technical_fork,
        agg="sum",
        value_kind="count",
    ),
    MetricSpec(
        slug="licenses_declared",
        name="Licenses Declared",
        category="Software",
        chaoss_level="Level 0 · Must-have",
        chaoss_url="https://chaoss.community/kb/metric-licenses-declared/",
        question="Is the software legally usable and reusable?",
        description=(
            "Whether the repository declares one or more licenses "
            "(schema:license triple). Doesn't yet check the LICENSE "
            "file directly — that's the *License Coverage* metric "
            "(Phase 2 / would-like-to-have)."
        ),
        is_time_based=False,
        compute=_metric_licenses,
        agg="share_true",
        agg_numeric="flag",
        value_kind="boolean",
        agg_label="repositories declaring a license",
    ),
    MetricSpec(
        slug="academic_impact",
        name="Academic OS Project Impact",
        category="Software",
        chaoss_level="Level 0 · Must-have",
        chaoss_url=(
            "https://chaoss.community/kb/metric-academic-open-source-project-impact/"
        ),
        question="How much does the software influence academic outputs?",
        description=(
            "Proxy via the SPARQL graph: scholarly articles whose "
            "authors also have a pulse:hasContribution to this repo. "
            "No RAG / vector search — fully reproducible by hand from "
            "the /databases console. How often the software's own "
            "paper is cited is *Software Paper Citations*."
        ),
        is_time_based=False,
        compute=_metric_academic_impact,
        agg="sum",
        value_kind="distinct_count",
        agg_label="sum across repositories (papers by people active in several repositories are counted more than once)",
    ),
    MetricSpec(
        slug="software_citations",
        name="Software Paper Citations",
        category="Software",
        chaoss_level="Level 0 · Implemented",
        chaoss_url=(
            "https://chaoss.community/kb/metric-academic-open-source-project-impact/"
        ),
        question="How often is the paper that describes the software cited?",
        description=(
            "Works citing the paper the repository asks to be cited for "
            "(pulse:describedBy, from its CITATION.cff, CITATION.bib or "
            "README), as OpenAlex reported them on the date shown. GME "
            "records the count on the paper when it extracts the "
            "repository; this reads the canonical graph. A preprint and a "
            "journal version OpenAlex keeps apart count separately. "
            "Citations of the paper, not proof the code was used."
        ),
        is_time_based=False,
        compute=_metric_software_citations,
        agg="sum_distinct",
        agg_numeric="paper_counts",
        value_kind="count",
        agg_label="sum over distinct papers (a paper several repositories declare counts once)",
    ),
    # ── Phase 2 additions ────────────────────────────────────────────
    MetricSpec(
        slug="project_popularity",
        name="Project Popularity",
        category="Software",
        chaoss_level="Level 0 · Implemented",
        chaoss_url="https://chaoss.community/kb/metric-project-popularity/",
        question="How visible is the project?",
        description=(
            "Composite snapshot: stars + forks from the SPARQL store, "
            "and *dependents* from inbound dependsOn edges in the crawl graph — "
            "i.e. other repositories that list this one in their "
            "package manifest."
        ),
        is_time_based=False,
        compute=_metric_project_popularity,
        agg="sum",
        agg_numeric="stars",
        value_kind="count",
        agg_label="GitHub stars, sum across repositories (repositories without a star count are left out)",
    ),
    MetricSpec(
        slug="programming_languages",
        name="Programming Language Distribution",
        category="Software",
        chaoss_level="Phase 2 · Would-like-to-have",
        chaoss_url=(
            "https://chaoss.community/kb/metric-programming-language-distribution/"
        ),
        question="Which languages does the codebase use?",
        description=(
            "Distinct schema:programmingLanguage values declared for "
            "this repo. Per-language byte shares aren't in the "
            "ontology yet, so this is a presence-set."
        ),
        is_time_based=False,
        compute=_metric_languages,
        agg="distinct",
        agg_numeric="pills",
        value_kind="count",
        agg_label="distinct languages across repositories",
    ),
    MetricSpec(
        slug="activity_dates",
        name="Activity Dates and Times",
        category="Lifecycle",
        chaoss_level="Level 0 · Must-have",
        chaoss_url="https://chaoss.community/kb/metric-activity-dates-and-times/",
        question="What is the engagement pattern?",
        description=(
            "Monthly commit histogram from GrimoireLab. The card "
            "renders it as an inline sparkline so you can see steady "
            "vs bursty activity at a glance."
        ),
        is_time_based=True,
        compute=_metric_activity_dates,
        agg="sum",
        value_kind="count",
    ),
    MetricSpec(
        slug="closure_ratio",
        name="Change Request Closure Ratio",
        category="Lifecycle",
        chaoss_level="Level 0 · Must-have",
        chaoss_url=("https://chaoss.community/kb/metric-change-request-closure-ratio/"),
        question="Are pull requests being acted on?",
        description=(
            "Closed / total pull requests in the window, with merged "
            "vs simply-closed broken out in the secondary line — "
            "tells an active-reviewers project from a stalled one."
        ),
        is_time_based=True,
        compute=_metric_closure_ratio,
        agg="weighted_ratio",
        agg_numeric="ratio_of",
        value_kind="ratio",
        agg_unit="ratio",
        agg_label="closed PRs ÷ all PRs, pooled across repositories",
    ),
    MetricSpec(
        slug="org_diversity",
        name="Organizational Diversity",
        category="Organization",
        chaoss_level="Level 0 · Must-have",
        chaoss_url="https://chaoss.community/kb/metric-organizational-diversity/",
        question="Is the contributor base single-vendor or distributed?",
        description=(
            "Distinct organisations whose members appear in the "
            "repo's contributor pool, walked through the "
            "Person → Membership → Org chain in SPARQL."
        ),
        is_time_based=False,
        compute=_metric_org_diversity,
        agg="sum",
        value_kind="distinct_count",
        agg_label="sum across repositories (organisations reachable from several repositories are counted more than once)",
    ),
    # ── Phase 3 additions ────────────────────────────────────────────
    MetricSpec(
        slug="first_response",
        name="Time to First Response",
        category="Lifecycle",
        chaoss_level="Phase 2 · Would-like-to-have",
        chaoss_url="https://chaoss.community/kb/metric-time-to-first-response/",
        question="How quickly does the project respond?",
        description=(
            "Median hours from PR / issue creation to the first "
            "non-bot, non-author comment. Uses GrimoireLab's "
            "precomputed ``time_to_first_attention_without_bot``."
        ),
        is_time_based=True,
        compute=_metric_first_response,
        agg="median",
        value_kind="duration",
        agg_unit="h",
    ),
    MetricSpec(
        slug="issue_resolution",
        name="Issue Resolution Duration",
        category="Lifecycle",
        chaoss_level="Phase 2 · Would-like-to-have",
        chaoss_url=("https://chaoss.community/kb/metric-issue-resolution-duration/"),
        question="How long do issues stay open?",
        description=(
            "Median days from issue creation to close (PRs excluded). "
            "Uses GrimoireLab's ``time_open_days`` enrichment so the "
            "answer stays consistent across GitHub backends."
        ),
        is_time_based=True,
        compute=_metric_issue_resolution,
        agg="median",
        value_kind="duration",
        agg_unit="d",
    ),
    MetricSpec(
        slug="self_merge",
        name="Self Merge Rate",
        category="Lifecycle",
        chaoss_level="Phase 2 · Would-like-to-have",
        chaoss_url="https://chaoss.community/kb/metric-self-merge-rate/",
        question="How strong is the code-review culture?",
        description=(
            "Fraction of merged PRs in the window where the author "
            "also performed the merge. High = no reviewer gate; low "
            "= reviewed by someone else before landing."
        ),
        is_time_based=True,
        compute=_metric_self_merge,
        agg="weighted_ratio",
        agg_numeric="ratio_of",
        value_kind="ratio",
        agg_unit="ratio",
        agg_label="self-merged PRs ÷ merged PRs, pooled across repositories",
    ),
    MetricSpec(
        slug="burstiness",
        name="Burstiness",
        category="Lifecycle",
        chaoss_level="Phase 2 · Would-like-to-have",
        chaoss_url="https://chaoss.community/kb/metric-burstiness/",
        question="Is contribution steady or in bursts?",
        description=(
            "B = (σ − μ) / (σ + μ) on inter-arrival days between "
            "commits — Goh & Barabási's burstiness measure. −1 = "
            "strictly periodic; 0 = Poisson-like random; +1 = heavy "
            "bursts with long silences between them."
        ),
        is_time_based=True,
        compute=_metric_burstiness,
        agg="median",
        value_kind="score",
        agg_unit="score",
    ),
    # ── Phase 4 additions ────────────────────────────────────────────
    MetricSpec(
        slug="absence_factor",
        name="Contributor Absence Factor",
        category="Contributor",
        chaoss_level="Level 0 · Must-have",
        chaoss_url=("https://chaoss.community/kb/metric-contributor-absence-factor/"),
        question="Does the project depend on a few people?",
        description=(
            "The 'bus factor' — smallest N contributors whose combined "
            "commits make up at least 50 % of the project's total. "
            "Low values flag a sustainability risk."
        ),
        is_time_based=True,
        compute=_metric_absence_factor,
        agg="median",
        value_kind="score",
        agg_label="median of repository absence factors (not a project-wide absence factor)",
    ),
    MetricSpec(
        slug="project_demographics",
        name="Project Demographics",
        category="Contributor",
        chaoss_level="Level 0 · Implemented",
        chaoss_url="https://chaoss.community/kb/metric-project-demographics/",
        question="Who are the contributors and how active are they?",
        description=(
            "Population breakdown of the all-time contributor pool: "
            "total / 'core' (top N covering 80 % of commits) / "
            "recent arrivals (first commit in last 90 d) / dormant "
            "(no commit in 180 d)."
        ),
        is_time_based=False,
        compute=_metric_demographics,
        agg="sum",
        value_kind="distinct_count",
    ),
    MetricSpec(
        slug="bot_activity",
        name="Bot Activity",
        category="Software",
        chaoss_level="Level 0 · Implemented",
        chaoss_url="https://chaoss.community/kb/metric-bot-activity/",
        question="How much of the activity is automated?",
        description=(
            "Share of commits authored by recognised bots "
            "(dependabot, renovate, github-actions, *[bot]*, …). "
            "High is not bad — it usually means active automation — "
            "but it distorts raw commit counts."
        ),
        is_time_based=True,
        compute=_metric_bot_activity,
        agg="weighted_ratio",
        agg_numeric="ratio_of",
        value_kind="ratio",
        agg_unit="ratio",
        agg_label="bot commits ÷ all commits, pooled across repositories",
    ),
    # ── Phase 5 additions ────────────────────────────────────────────
    MetricSpec(
        slug="issues_new",
        name="Issues New",
        category="Lifecycle",
        chaoss_level="Phase 2 · Would-like-to-have",
        chaoss_url="https://chaoss.community/kb/metric-issues-new/",
        question="How fast is the backlog growing?",
        description=(
            "Issues opened on the repo in the window (excludes PRs). "
            "Compare with Issues Closed to see whether inflow is "
            "outpacing the team's outflow."
        ),
        is_time_based=True,
        compute=_metric_issues_new,
        agg="sum",
        value_kind="count",
    ),
    MetricSpec(
        slug="issues_active",
        name="Issues Active",
        category="Lifecycle",
        chaoss_level="Phase 2 · Would-like-to-have",
        chaoss_url="https://chaoss.community/kb/metric-issues-active/",
        question="How alive is the issue tracker?",
        description=(
            "Issues with any kind of update (comment, label, state "
            "change) inside the window — a liveness signal stronger "
            "than just 'were issues opened'."
        ),
        is_time_based=True,
        compute=_metric_issues_active,
        agg="sum",
        value_kind="count",
    ),
    MetricSpec(
        slug="issues_closed",
        name="Issues Closed",
        category="Lifecycle",
        chaoss_level="Phase 2 · Would-like-to-have",
        chaoss_url="https://chaoss.community/kb/metric-issues-closed/",
        question="How much backlog is the team clearing?",
        description=("Issues whose state flipped to closed inside the window."),
        is_time_based=True,
        compute=_metric_issues_closed,
        agg="sum",
        value_kind="count",
    ),
    MetricSpec(
        slug="cr_reviews",
        name="Change Request Reviews",
        category="Lifecycle",
        chaoss_level="Level 0 · Must-have",
        chaoss_url=("https://chaoss.community/kb/metric-change-request-reviews/"),
        question="Is work being reviewed before it lands?",
        description=(
            "Pull requests that received at least one non-bot review "
            "comment in the window. Pair with self_merge to read "
            "the code-review culture."
        ),
        is_time_based=True,
        compute=_metric_cr_reviews,
        agg="sum",
        value_kind="count",
    ),
    MetricSpec(
        slug="code_lines",
        name="Code Changes Lines",
        category="Software",
        chaoss_level="Phase 2 · Would-like-to-have",
        chaoss_url="https://chaoss.community/kb/metric-code-changes-lines/",
        question="How much code is being touched?",
        description=(
            "Sum of lines added and removed across commits in the "
            "window, with the file-change count surfaced as secondary."
        ),
        is_time_based=True,
        compute=_metric_code_lines,
        agg="sum",
        value_kind="count",
    ),
    # ── Phase 6 — Level-0 quick wins ────────────────────────────────
    MetricSpec(
        slug="inactive_contributors",
        name="Inactive Contributors",
        category="Contributor",
        chaoss_level="Level 0 · Implemented",
        chaoss_url="https://chaoss.community/kb/metric-inactive-contributors/",
        question="Who has stopped contributing?",
        description=(
            "Distinct people who *have* contributed to the repo at "
            "some point but whose most recent commit predates the "
            "selected window. Pair with `contributors` for the active "
            "side of the same ledger."
        ),
        is_time_based=True,
        compute=_metric_inactive_contributors,
        agg="sum",
        value_kind="distinct_count",
    ),
    MetricSpec(
        slug="occasional_contributors",
        name="Occasional Contributors",
        category="Contributor",
        chaoss_level="Level 0 · Implemented",
        chaoss_url="https://chaoss.community/kb/metric-occasional-contributors/",
        question="How many drive-by contributors does the project attract?",
        description=(
            "Distinct authors with at most 4 commits in the window — "
            "the CHAOSS catalogue's drive-by threshold. A community-"
            "health signal: high outreach vs low retention."
        ),
        is_time_based=True,
        compute=_metric_occasional_contributors,
        agg="sum",
        value_kind="distinct_count",
    ),
    MetricSpec(
        slug="cr_accepted",
        name="Change Request Accepted",
        category="Lifecycle",
        chaoss_level="Level 0 · Implemented",
        chaoss_url="https://chaoss.community/kb/metric-change-request-accepted/",
        question="How many PRs shipped?",
        description=(
            "Merged pull requests in the window. The acceptance half "
            "of `closure_ratio`; pair with `cr_declined` to read the "
            "merge-vs-reject split."
        ),
        is_time_based=True,
        compute=_metric_cr_accepted,
        agg="sum",
        value_kind="count",
    ),
    MetricSpec(
        slug="cr_declined",
        name="Change Request Declined",
        category="Lifecycle",
        chaoss_level="Level 0 · Implemented",
        chaoss_url="https://chaoss.community/kb/metric-change-request-declined/",
        question="How many PRs were rejected?",
        description=(
            "Pull requests closed without merging — explicit "
            "rejections or stale work cleaned up by maintainers."
        ),
        is_time_based=True,
        compute=_metric_cr_declined,
        agg="sum",
        value_kind="count",
    ),
    MetricSpec(
        slug="cr_duration",
        name="Change Request Duration",
        category="Lifecycle",
        chaoss_level="Level 0 · Implemented",
        chaoss_url="https://chaoss.community/kb/metric-change-request-duration/",
        question="How fast do PRs that ship actually ship?",
        description=(
            "Median days from PR creation to merge for PRs that "
            "merged in the window. Acceptance-speed view."
        ),
        is_time_based=True,
        compute=_metric_cr_duration,
        agg="median",
        value_kind="duration",
        agg_unit="d",
    ),
    MetricSpec(
        slug="pr_time_to_close",
        name="Time to Close (PRs)",
        category="Lifecycle",
        chaoss_level="Level 0 · Implemented",
        chaoss_url="https://chaoss.community/kb/metric-time-to-close/",
        question="How long do PRs stay open?",
        description=(
            "Median days from PR creation to close — counts ALL "
            "closed PRs (merged + declined). Differs from "
            "`cr_duration` which is merge-only."
        ),
        is_time_based=True,
        compute=_metric_pr_time_to_close,
        agg="median",
        value_kind="duration",
        agg_unit="d",
    ),
    MetricSpec(
        slug="upstream_dependencies",
        name="Upstream Code Dependencies",
        category="Software",
        chaoss_level="Level 0 · Implemented",
        chaoss_url="https://chaoss.community/kb/metric-upstream-code-dependencies/",
        question="What does this project build on?",
        description=(
            "Count of distinct upstream repositories this project "
            "depends on, resolved from its dependency manifests into the "
            "crawl graph's `crawl:dependsOn` edges."
        ),
        is_time_based=False,
        compute=_metric_upstream_dependencies,
        agg="mean",
        value_kind="count",
        agg_label="mean direct dependencies per repository (a sum would count shared dependencies repeatedly)",
    ),
    MetricSpec(
        slug="docs_discoverability",
        name="Documentation Discoverability",
        category="Software",
        chaoss_level="Level 0 · Implemented",
        chaoss_url="https://chaoss.community/kb/metric-documentation-discoverability/",
        question="Can a newcomer find the docs?",
        description=(
            "Scores four discoverability signals from the GME-extracted "
            "metadata — a README, a homepage / docs link, a wiki, and a "
            "GitHub Pages site."
        ),
        is_time_based=False,
        compute=_metric_docs_discoverability,
        agg="mean",
        agg_numeric="fraction",
        value_kind="score",
        agg_unit="ratio",
        agg_label="mean share of documentation signals present per repository",
    ),
    MetricSpec(
        slug="license_coverage",
        name="License Coverage",
        category="Software",
        chaoss_level="Level 0 · Implemented",
        chaoss_url="https://chaoss.community/kb/metric-license-coverage/",
        question="Does the project declare a license?",
        description=(
            "Whether the repo declares an SPDX license. Per-repo it's "
            "yes/no; the project mean reads as the share of repositories "
            "with a declared license."
        ),
        is_time_based=False,
        compute=_metric_license_coverage,
        agg="share_true",
        agg_numeric="flag",
        value_kind="boolean",
        agg_label="repositories with a declared license",
    ),
    MetricSpec(
        slug="release_frequency",
        name="Release Frequency",
        category="Software",
        chaoss_level="Level 0 · Implemented",
        chaoss_url="https://chaoss.community/kb/metric-release-frequency/",
        question="How often does it ship releases?",
        description=(
            "Lifetime release cadence — releases per year across the span "
            "from first to latest release, from the GME "
            "`gme-internal:release_count` / `first_release_date` / "
            "`latest_release_date` scalars."
        ),
        is_time_based=False,
        compute=_metric_release_frequency,
        agg="median",
        agg_numeric="release_rate",
        value_kind="score",
        agg_unit="per_year",
        agg_label="median of repository release rates (repositories without a computable cadence are left out)",
    ),
    MetricSpec(
        slug="test_coverage",
        name="Test Coverage",
        category="Software",
        chaoss_level="Level 0 · Implemented",
        chaoss_url="https://chaoss.community/kb/metric-test-coverage/",
        question="Is the test suite measured?",
        description=(
            "Static test-coverage percentage advertised in the README, "
            "parsed with the GME's deterministic rule (shields.io badge "
            "or `coverage: NN%`). Dynamic codecov/coveralls badges carry "
            "no number, so they read as no-number, not 0%."
        ),
        is_time_based=False,
        compute=_metric_test_coverage,
        agg="median",
        value_kind="ratio",
        agg_unit="ratio",
        agg_label="median of repository percentages (unweighted — line counts are not available)",
    ),
    MetricSpec(
        slug="committers",
        name="Committers",
        category="Contributor",
        chaoss_level="Level 0 · Implemented",
        chaoss_url="https://chaoss.community/kb/metric-committers/",
        question="Who landed code recently?",
        description=(
            "Distinct people who committed code in the window "
            "(deduplicated committer identities). Narrower than Contributors — counts who "
            "landed the commit, not every patch author."
        ),
        is_time_based=True,
        compute=_metric_committers,
        agg="sum",
        value_kind="distinct_count",
    ),
    MetricSpec(
        slug="issue_response_time",
        name="Issue Response Time",
        category="Lifecycle",
        chaoss_level="Level 0 · Implemented",
        chaoss_url="https://chaoss.community/kb/metric-issue-response-time/",
        question="How fast do issues get a first reply?",
        description=(
            "Median hours from issue creation to the first non-author, "
            "non-bot response. Issues only (`pull_request:false`) — the "
            "issue-scoped sibling of Time to First Response."
        ),
        is_time_based=True,
        compute=_metric_issue_response_time,
        agg="median",
        value_kind="duration",
        agg_unit="h",
    ),
]


def spec_for(slug: str) -> MetricSpec | None:
    """Look up a registered metric by its URL slug."""
    return next((m for m in REGISTRY if m.slug == slug), None)


# ── Per-metric data-source matrix (for the documentation page) ─────────────
# Which back-ends each metric can draw from. Engine literals map: sparql →
# SPARQL (the metadata graphs and the crawl graph alike), opensearch →
# GrimoireLab; metrics that read the crawler's github_repos DuckDB index are
# tagged "GitHub index".
_ENGINE_SOURCE = {"sparql": "SPARQL", "opensearch": "GrimoireLab"}
METRIC_SOURCE_COLUMNS: tuple[str, ...] = (
    "SPARQL",
    "GrimoireLab",
    "GitHub index",
)
METRIC_SOURCE_BLURB: dict[str, str] = {
    "SPARQL": "RDF queries against the Oxigraph triple store: the extractor's metadata (schema.org + the OpenPulse ontology) and the crawler's graph of repositories, users and organisations (the crawl graph).",
    "GrimoireLab": "Aggregations over the GrimoireLab git / GitHub enriched indices in OpenSearch.",
    "GitHub index": "Repository metadata from the crawler's GitHub index (DuckDB).",
}
_metric_sources_cache: dict[str, list[str]] | None = None


def metric_sources() -> dict[str, list[str]]:
    """``{slug: [sources]}`` — derived by introspecting each metric's
    ``compute`` (and the helpers it calls, transitively) for the ``engine=``
    literals it emits, plus a tag for metrics that read the GitHub DuckDB index. Computed
    once and cached; powers the documentation availability table."""
    global _metric_sources_cache
    if _metric_sources_cache is not None:
        return _metric_sources_cache

    def _reachable(fn: Any) -> dict[str, str]:
        # ``{function name: source}`` for ``fn`` and every helper of this
        # package it calls by name, transitively (each looked up in the
        # globals of the function that calls it).
        seen: dict[Any, str] = {}
        todo = [fn]
        while todo:
            f = todo.pop()
            if f in seen:
                continue
            try:
                seen[f] = inspect.getsource(f)
            except Exception:  # noqa: BLE001
                seen[f] = ""
            for name in re.findall(r"(\b_[a-z_][a-z0-9_]*)\(", seen[f]):
                helper = getattr(f, "__globals__", {}).get(name)
                if inspect.isfunction(helper) and (helper.__module__ or "").startswith(
                    __name__ + "."
                ):
                    todo.append(helper)
        return {f.__name__: src for f, src in seen.items()}

    out: dict[str, list[str]] = {}
    for spec in REGISTRY:
        sources = _reachable(inspect.unwrap(spec.compute))
        full = "\n".join(sources.values())
        found = {
            _ENGINE_SOURCE[e]
            for e in re.findall(r'engine=["\'](\w+)["\']', full)
            if e in _ENGINE_SOURCE
        }
        if "_gh_repos_index_row" in sources or "github_repos" in full:
            found.add("GitHub index")
        out[spec.slug] = [c for c in METRIC_SOURCE_COLUMNS if c in found]

    _metric_sources_cache = out
    return out


# ── Facade: keep ``metrics.<name> = …`` patches effective ─────────────────
# The helpers and metric bodies live in the submodules above, each with its
# own globals. Callers (tests above all) rebind names on *this* module —
# ``monkeypatch.setattr(metrics, "_AUTHOR_PAGE_SIZE", 2)``,
# ``setattr(metrics, "_crawl_repo_iri", fake)`` — and expect the metric
# bodies to see it, as they did when everything was one file. So an
# assignment here is mirrored into every submodule that holds the same name.

_PARTS = (
    model,
    backends,
    recipes,
    git_metrics,
    github_metrics,
    graph_metrics,
    index_metrics,
    traces,
)


class _Facade(types.ModuleType):
    def __setattr__(self, name: str, value: Any) -> None:
        super().__setattr__(name, value)
        for part in _PARTS:
            if name in vars(part):
                setattr(part, name, value)


sys.modules[__name__].__class__ = _Facade
