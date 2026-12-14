"""Metrics computed from GrimoireLab's GitHub issue / pull-request
indices (``github_*_enriched`` / ``github-pull_enriched``)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from ...knowledge import opensearch as os_mod
from .backends import (
    _iso,
    _now_minus_days,
    _ttfa_aggs,
    _ttfa_read,
    window_label,
)
from .model import MetricResult, QueryTrace
from .recipes import _build_recipes


# ── Metric 9 · Change Request Closure Ratio ─────────────────────────────


def _metric_closure_ratio(
    full: str, canonical_url: str, window_days: int
) -> MetricResult:
    """Of every pull request created on this repo in the window, what
    fraction was closed (merged or rejected)?
    """
    cutoff = _now_minus_days(window_days)
    cutoff_iso = _iso(cutoff)
    traces: list[QueryTrace] = []

    origin = f"https://github.com/{full}"
    # GrimoireLab's enriched github_issues index stamps every doc with
    # ``pull_request: bool`` (true for PRs) and ``state: keyword``
    # ("open" / "closed"). ``merged: bool`` differentiates accepted
    # from rejected closes. track_total_hits gives an exact total even
    # past 10 000 PRs (the default trade-off in OpenSearch is to cap
    # the count there for speed).
    body = {
        "size": 0,
        "track_total_hits": True,
        "query": {
            "bool": {
                "must": [
                    {"term": {"origin": origin}},
                    {"term": {"pull_request": True}},
                    {"range": {"created_at": {"gte": cutoff_iso}}},
                ]
            }
        },
        "aggs": {
            "by_state": {"terms": {"field": "state", "size": 5}},
            "merged": {"filter": {"term": {"merged": True}}},
        },
    }
    body_text = json.dumps(body, indent=2)
    # github-pull_enriched only: the issue-category index has no ``merged``
    # mapping (zeroes the agg on the wildcard) and would double-count each PR.
    raw = os_mod._post("/github-pull_enriched/_search", body)
    total = closed = merged = open_ = 0
    if raw is not None:
        total = int(((raw.get("hits") or {}).get("total") or {}).get("value") or 0)
        for b in (raw.get("aggregations") or {}).get("by_state", {}).get("buckets", []):
            key = (b.get("key") or "").lower()
            if key == "closed":
                closed = int(b.get("doc_count") or 0)
            elif key == "open":
                open_ = int(b.get("doc_count") or 0)
        merged = int(
            ((raw.get("aggregations") or {}).get("merged") or {}).get("doc_count") or 0
        )
        traces.append(
            QueryTrace(
                store="OpenSearch",
                engine="opensearch",
                mode="dsl",
                title=f"PR state breakdown on {origin} since {cutoff_iso[:10]}",
                query=body_text,
                result_summary=f"{total} PRs · {closed} closed · {merged} merged · {open_} open",
            )
        )
    else:
        traces.append(
            QueryTrace(
                store="OpenSearch",
                engine="opensearch",
                mode="dsl",
                title=f"PR state breakdown on {origin} since {cutoff_iso[:10]}",
                query=body_text,
                result_summary="no response",
                error="OpenSearch unreachable or github index empty",
            )
        )

    if total == 0:
        return MetricResult(
            slug="closure_ratio",
            value="—",
            label="no PRs in window",
            secondary=None,
            queries=traces,
            notes=(
                "Either no pull requests were opened in this window, "
                "or GrimoireLab hasn't ingested this repo's github "
                "stream yet."
            ),
            unification=(
                "`closed / total` from one **OpenSearch** PR aggregation (`state.terms` + `merged` filter on PRs created in window)."
            ),
        )

    ratio = closed / total
    closure_recipes = _build_recipes(
        label="closure_ratio",
        traces=traces,
        extracts=[
            # trace 1 — OpenSearch PR aggregation (one trace, multiple values)
            # We pull the whole response and let combine() destructure it.
            {"python": "r1", "bash": ".", "js": "r1"},
        ],
        combine={
            "python": (
                "total = v1.get('raw', {}).get('hits', {}).get('total', {}).get('value', 0)\n"
                "closed = 0\n"
                "for b in v1.get('raw', {}).get('aggregations', {}).get('by_state', {}).get('buckets', []):\n"
                "    if (b.get('key') or '').lower() == 'closed':\n"
                "        closed = b.get('doc_count', 0)\n"
                "headline = f'{(closed/total):.0%}' if total else '—'"
            ),
            "bash": (
                "total=$(echo \"$v1\" | jq '.raw.hits.total.value // 0')\n"
                'closed=$(echo "$v1" | jq \'[.raw.aggregations.by_state.buckets[] | select(.key == "closed") | .doc_count][0] // 0\')\n'
                'if [ "$total" -gt 0 ]; then\n'
                '  headline=$(awk -v c="$closed" -v t="$total" \'BEGIN { printf("%.0f%%", c/t*100) }\')\n'
                'else headline="—"; fi'
            ),
            "js": (
                "const total = v1.raw?.hits?.total?.value ?? 0;\n"
                "const closed = (v1.raw?.aggregations?.by_state?.buckets ?? [])\n"
                "  .find(b => (b.key || '').toLowerCase() === 'closed')?.doc_count ?? 0;\n"
                "const headline = total ? `${Math.round(closed/total*100)}%` : '—';"
            ),
        },
    )
    return MetricResult(
        slug="closure_ratio",
        value=f"{ratio:.0%}",
        label=f"closed (last {window_label(window_days)})",
        recipes=closure_recipes,
        secondary=(
            f"{closed} closed of {total} PRs · {merged} merged · {open_} still open"
        ),
        queries=traces,
        visual={"kind": "donut", "fraction": ratio, "tone": "info"},
        notes=(
            "Closure ratio = closed / total. CHAOSS distinguishes "
            "*acceptance* (merged) from *closure* (closed without "
            "merge); the secondary line shows both so you can tell "
            "an active-reviewers project from a graveyard."
        ),
    )


# ── Metric 11 · Time to First Response ──────────────────────────────────


def _metric_first_response(
    full: str, canonical_url: str, window_days: int
) -> MetricResult:
    """Median hours from PR/issue creation to the first response by
    someone other than the author. GrimoireLab enriches every github
    document with ``time_to_first_attention_without_bot`` (or
    ``time_to_first_attention_hours``) precomputed.
    """
    cutoff = _now_minus_days(window_days)
    cutoff_iso = _iso(cutoff)
    traces: list[QueryTrace] = []
    fr_recipes = None

    origin = f"https://github.com/{full}"
    body = {
        "size": 0,
        "query": {
            "bool": {
                "must": [
                    {"term": {"origin": origin}},
                    {"range": {"created_at": {"gte": cutoff_iso}}},
                ]
            }
        },
        "aggs": _ttfa_aggs(),
    }
    body_text = json.dumps(body, indent=2)
    raw = os_mod._post("/github_*_enriched/_search", body)
    if raw is None:
        traces.append(
            QueryTrace(
                store="OpenSearch",
                engine="opensearch",
                mode="dsl",
                title=f"P50/P90 time to first response on {origin}",
                query=body_text,
                result_summary="no response",
                error="OpenSearch unreachable or github index empty",
            )
        )
        return MetricResult(
            recipes=fr_recipes,
            slug="first_response",
            value="—",
            label="no data",
            secondary=None,
            queries=traces,
            notes=(
                "GrimoireLab hasn't indexed pull-request/issue traffic "
                "for this repo. The query above is what we'd run once "
                "github_*_enriched starts receiving documents."
            ),
            unification=(
                "P50 of GrimoireLab's pre-computed `time_to_first_attention_without_bot` enrichment via an **OpenSearch** percentiles agg."
            ),
        )

    aggs = raw.get("aggregations") or {}
    n, p50, p90 = _ttfa_read(aggs)

    traces.append(
        QueryTrace(
            store="OpenSearch",
            engine="opensearch",
            mode="dsl",
            title=f"P50/P90 time to first response on {origin} since {cutoff_iso[:10]}",
            query=body_text,
            result_summary=(
                f"{n} responses · P50 {p50:.1f} h · P90 {p90:.1f} h"
                if p50 is not None and p90 is not None
                else f"{n} responses, no percentile available"
            ),
        )
    )

    if not n or p50 is None:
        return MetricResult(
            recipes=fr_recipes,
            slug="first_response",
            value="—",
            label="no responses in window",
            secondary=None,
            queries=traces,
            notes=(
                "No github documents in the window carried a "
                "time_to_first_attention_without_bot value — either "
                "no PRs/issues opened, or none have been responded "
                "to yet."
            ),
            unification=(
                "P50 of GrimoireLab's pre-computed `time_to_first_attention_without_bot` enrichment via an **OpenSearch** percentiles agg."
            ),
        )

    fr_recipes = _build_recipes(
        label="first_response",
        traces=traces,
        extracts=[
            {
                "python": "r1.get('raw', {}).get('aggregations', {}).get('median_0', {}).get('values', {}).get('50.0')",
                "bash": '.raw.aggregations.median_0.values."50.0" // 0',
                "js": "r1.raw?.aggregations?.median_0?.values?.['50.0'] ?? 0",
            },
        ],
        combine={
            "python": "headline = f'{v1:.1f} h' if v1 else '—'",
            "bash": 'if [ "$v1" != "null" ] && [ "$v1" != "0" ]; then headline=$(awk -v v="$v1" \'BEGIN { printf("%.1f h", v) }\'); else headline="—"; fi',
            "js": "const headline = v1 ? `${v1.toFixed(1)} h` : '—';",
        },
    )
    return MetricResult(
        recipes=fr_recipes,
        slug="first_response",
        value=f"{p50:.1f} h",
        label=f"median response (last {window_label(window_days)})",
        secondary=f"{n} responses · P90 {p90:.1f} h"
        if p90 is not None
        else f"{n} responses",
        queries=traces,
        notes=(
            "Median hours from PR/issue creation to the first comment "
            "by someone other than the author (bot comments excluded). "
            "GrimoireLab precomputes the per-document value; we just "
            "ask for the percentile."
        ),
    )


# ── Metric 12 · Issue Resolution Duration ───────────────────────────────


def _metric_issue_resolution(
    full: str, canonical_url: str, window_days: int
) -> MetricResult:
    """Median days to close an issue (excludes PRs)."""
    cutoff = _now_minus_days(window_days)
    cutoff_iso = _iso(cutoff)
    traces: list[QueryTrace] = []
    ir_recipes = None

    origin = f"https://github.com/{full}"
    body = {
        "size": 0,
        "query": {
            "bool": {
                "must": [
                    {"term": {"origin": origin}},
                    {"term": {"pull_request": False}},
                    {"term": {"state": "closed"}},
                    {"range": {"closed_at": {"gte": cutoff_iso}}},
                ]
            }
        },
        "track_total_hits": True,
        "aggs": {
            "median_days": {
                "percentiles": {"field": "time_open_days", "percents": [50]}
            },
            "p90_days": {"percentiles": {"field": "time_open_days", "percents": [90]}},
        },
    }
    body_text = json.dumps(body, indent=2)
    raw = os_mod._post("/github_*_enriched/_search", body)
    if raw is None:
        traces.append(
            QueryTrace(
                store="OpenSearch",
                engine="opensearch",
                mode="dsl",
                title=f"P50/P90 issue close duration on {origin}",
                query=body_text,
                result_summary="no response",
                error="OpenSearch unreachable or github index empty",
            )
        )
        return MetricResult(
            recipes=ir_recipes,
            slug="issue_resolution",
            value="—",
            label="no data",
            secondary=None,
            queries=traces,
            notes="github_*_enriched has no documents for this repo yet.",
            unification=(
                "P50 of GrimoireLab's `time_open_days` for issues (`pull_request:false`) that closed in the window — via **OpenSearch** percentiles agg."
            ),
        )

    total = int(((raw.get("hits") or {}).get("total") or {}).get("value") or 0)
    aggs = raw.get("aggregations") or {}
    p50_raw = ((aggs.get("median_days") or {}).get("values") or {}).get("50.0")
    p90_raw = ((aggs.get("p90_days") or {}).get("values") or {}).get("90.0")
    p50 = float(p50_raw) if p50_raw is not None else None
    p90 = float(p90_raw) if p90_raw is not None else None

    traces.append(
        QueryTrace(
            store="OpenSearch",
            engine="opensearch",
            mode="dsl",
            title=f"Issue close duration on {origin} since {cutoff_iso[:10]}",
            query=body_text,
            result_summary=(
                f"{total} closed issues · P50 {p50:.1f} d · P90 {p90:.1f} d"
                if p50 is not None and p90 is not None
                else f"{total} closed issues, no percentile"
            ),
        )
    )

    if not total or p50 is None:
        return MetricResult(
            recipes=ir_recipes,
            slug="issue_resolution",
            value="—",
            label="no closed issues in window",
            secondary=None,
            queries=traces,
            notes="No issues closed in the window for this repo.",
            unification=(
                "P50 of GrimoireLab's `time_open_days` for issues (`pull_request:false`) that closed in the window — via **OpenSearch** percentiles agg."
            ),
        )

    ir_recipes = _build_recipes(
        label="issue_resolution",
        traces=traces,
        extracts=[
            {
                "python": "r1.get('raw', {}).get('aggregations', {}).get('median_days', {}).get('values', {}).get('50.0')",
                "bash": '.raw.aggregations.median_days.values."50.0" // 0',
                "js": "r1.raw?.aggregations?.median_days?.values?.['50.0'] ?? 0",
            },
        ],
        combine={
            "python": "headline = f'{v1:.1f} d' if v1 else '—'",
            "bash": 'if [ "$v1" != "null" ] && [ "$v1" != "0" ]; then headline=$(awk -v v="$v1" \'BEGIN { printf("%.1f d", v) }\'); else headline="—"; fi',
            "js": "const headline = v1 ? `${v1.toFixed(1)} d` : '—';",
        },
    )
    return MetricResult(
        recipes=ir_recipes,
        slug="issue_resolution",
        value=f"{p50:.1f} d",
        label=f"median time to close (last {window_label(window_days)})",
        secondary=(
            f"{total} closed · P90 {p90:.1f} d"
            if p90 is not None
            else f"{total} closed"
        ),
        queries=traces,
        notes=(
            "Excludes pull requests (``pull_request: false``). Uses "
            "GrimoireLab's ``time_open_days`` enrichment so the metric "
            "stays consistent across multiple GitHub backends."
        ),
    )


# ── Metric 13 · Self Merge Rate ─────────────────────────────────────────


def _metric_self_merge(full: str, canonical_url: str, window_days: int) -> MetricResult:
    """Fraction of merged PRs where the author also performed the merge."""
    cutoff = _now_minus_days(window_days)
    cutoff_iso = _iso(cutoff)
    traces: list[QueryTrace] = []
    sm_recipes = None

    origin = f"https://github.com/{full}"
    body = {
        "size": 0,
        "query": {
            "bool": {
                "must": [
                    {"term": {"origin": origin}},
                    {"term": {"pull_request": True}},
                    {"term": {"merged": True}},
                    {"range": {"merged_at": {"gte": cutoff_iso}}},
                ]
            }
        },
        "aggs": {
            "self_merged": {
                "filter": {
                    # Painless script: comparison of ``user_login`` vs
                    # ``merge_author_login``. Wrapped in try/catch so a
                    # missing-field doc doesn't blow up the aggregation.
                    # NB: a script *query* needs the inner ``script`` key —
                    # ``{"script": {"source": ...}}`` is rejected with
                    # "[script] query does not support [source]".
                    "script": {
                        "script": {
                            "source": (
                                "try { return doc['user_login'].value == "
                                "doc['merge_author_login'].value; } catch "
                                "(Exception e) { return false; }"
                            )
                        }
                    }
                }
            }
        },
        "track_total_hits": True,
    }
    body_text = json.dumps(body, indent=2)
    # github-pull_enriched only: ``merged`` is unmapped in the issue index.
    raw = os_mod._post("/github-pull_enriched/_search", body)
    if raw is None:
        traces.append(
            QueryTrace(
                store="OpenSearch",
                engine="opensearch",
                mode="dsl",
                title=f"Self-merged vs merged PRs on {origin}",
                query=body_text,
                result_summary="no response",
                error="OpenSearch unreachable or github index empty",
            )
        )
        return MetricResult(
            recipes=sm_recipes,
            slug="self_merge",
            value="—",
            label="no data",
            secondary=None,
            queries=traces,
            notes="github_*_enriched has no documents for this repo yet.",
            unification=(
                "`self-merged / total-merged` — Painless script compares `user_login` vs `merge_author_login` inside an **OpenSearch** filter agg."
            ),
        )

    total_merged = int(((raw.get("hits") or {}).get("total") or {}).get("value") or 0)
    self_merged = int(
        ((raw.get("aggregations") or {}).get("self_merged") or {}).get("doc_count") or 0
    )

    traces.append(
        QueryTrace(
            store="OpenSearch",
            engine="opensearch",
            mode="dsl",
            title=f"Self-merged vs merged PRs on {origin} since {cutoff_iso[:10]}",
            query=body_text,
            result_summary=f"{self_merged} self / {total_merged} merged",
        )
    )

    if not total_merged:
        return MetricResult(
            recipes=sm_recipes,
            slug="self_merge",
            value="—",
            label="no merged PRs in window",
            secondary=None,
            queries=traces,
            notes="No PRs merged on this repo in the window.",
            unification=(
                "`self-merged / total-merged` — Painless script compares `user_login` vs `merge_author_login` inside an **OpenSearch** filter agg."
            ),
        )
    ratio = self_merged / total_merged
    # Self-merge is a signal we read inversely: high → weak review
    # gate, low → strong. Tone the donut accordingly.
    tone = "danger" if ratio >= 0.5 else "warn" if ratio >= 0.2 else "good"

    sm_recipes = _build_recipes(
        label="self_merge",
        traces=traces,
        extracts=[
            {
                "python": "r1",
                "bash": ".",
                "js": "r1",
            },
        ],
        combine={
            "python": "total = v1.get('raw', {}).get('hits', {}).get('total', {}).get('value', 0)\nself_merged = v1.get('raw', {}).get('aggregations', {}).get('self_merged', {}).get('doc_count', 0)\nheadline = f'{(self_merged/total):.0%}' if total else '—'",
            "bash": 'total=$(echo "$v1" | jq \'.raw.hits.total.value // 0\')\nself_merged=$(echo "$v1" | jq \'.raw.aggregations.self_merged.doc_count // 0\')\nif [ "$total" -gt 0 ]; then headline=$(awk -v s="$self_merged" -v t="$total" \'BEGIN { printf("%.0f%%", s/t*100) }\'); else headline="—"; fi',
            "js": "const total = v1.raw?.hits?.total?.value ?? 0;\nconst selfMerged = v1.raw?.aggregations?.self_merged?.doc_count ?? 0;\nconst headline = total ? `${Math.round(selfMerged/total*100)}%` : '—';",
        },
    )
    return MetricResult(
        recipes=sm_recipes,
        slug="self_merge",
        value=f"{ratio:.0%}",
        label=f"self-merged (last {window_label(window_days)})",
        secondary=f"{self_merged} of {total_merged} merged PRs",
        queries=traces,
        visual={"kind": "donut", "fraction": ratio, "tone": tone},
        headline_tone=tone,
        notes=(
            "CHAOSS treats self-merge rate as a code-review-culture "
            "signal: a high number suggests there is no reviewer "
            "gate. Some projects intentionally allow it (trusted "
            "maintainers, automation merges, single-author repos) so "
            "interpret in context."
        ),
    )


# ── Metric 18-20 · Issues lifecycle (New / Active / Closed) ─────────────


def _issues_count(
    full: str,
    window_days: int,
    *,
    slug: str,
    title: str,
    extra_must: list[dict[str, Any]],
    date_field: str,
    label: str,
    notes: str,
) -> MetricResult:
    """Shared helper for the three issues-lifecycle metrics. They all
    look the same shape — a filtered count of github documents in the
    window — so we keep one implementation and parameterise the bits
    that differ (which date field to range on, what extra clauses to
    add, what to tell the user).
    """
    cutoff = _now_minus_days(window_days)
    cutoff_iso = _iso(cutoff)
    traces: list[QueryTrace] = []

    origin = f"https://github.com/{full}"
    body = {
        "size": 0,
        "track_total_hits": True,
        "query": {
            "bool": {
                "must": [
                    {"term": {"origin": origin}},
                    {"term": {"pull_request": False}},
                    {"range": {date_field: {"gte": cutoff_iso}}},
                    *extra_must,
                ]
            }
        },
        "aggs": {
            # Monthly histogram drives the sparkline. The same date
            # field used for the range filter is the bucketing field
            # so the bars line up with the headline count.
            "by_month": {
                "date_histogram": {
                    "field": date_field,
                    "calendar_interval": "month",
                    "min_doc_count": 0,
                }
            }
        },
    }
    body_text = json.dumps(body, indent=2)
    raw = os_mod._post("/github_*_enriched/_search", body)
    if raw is None:
        traces.append(
            QueryTrace(
                store="OpenSearch",
                engine="opensearch",
                mode="dsl",
                title=f"{title} on {origin}",
                query=body_text,
                result_summary="no response",
                error="OpenSearch unreachable or github index empty",
            )
        )
        return MetricResult(
            slug=slug,
            value="—",
            label="no data",
            secondary=None,
            queries=traces,
            notes="github_*_enriched has no documents for this repo yet.",
        )
    total = int(((raw.get("hits") or {}).get("total") or {}).get("value") or 0)
    monthly: list[dict[str, Any]] = []
    for b in ((raw.get("aggregations") or {}).get("by_month") or {}).get("buckets", []):
        ts_ms = int(b.get("key") or 0)
        cnt = int(b.get("doc_count") or 0)
        monthly.append(
            {
                "date": datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc)
                .date()
                .isoformat()[:7],
                "value": cnt,
            }
        )
    traces.append(
        QueryTrace(
            store="OpenSearch",
            engine="opensearch",
            mode="dsl",
            title=f"{title} on {origin} since {cutoff_iso[:10]}",
            query=body_text,
            result_summary=f"{total} issues · {len(monthly)} months in series",
        )
    )
    if not total:
        return MetricResult(
            slug=slug,
            value="0",
            label=label,
            secondary=None,
            queries=traces,
            notes=notes,
        )
    return MetricResult(
        slug=slug,
        value=str(total),
        label=label,
        secondary=None,
        queries=traces,
        notes=notes,
        series=monthly,
        series_unit="issues",
    )


def _metric_issues_new(full: str, canonical_url: str, window_days: int) -> MetricResult:
    return _issues_count(
        full,
        window_days,
        slug="issues_new",
        title="Issues newly opened",
        extra_must=[],
        date_field="created_at",
        label=f"opened (last {window_label(window_days)})",
        notes=(
            "All issues created on this repo in the window, excluding "
            "pull requests. A spike here without a matching spike in "
            "issues_closed indicates growing backlog."
        ),
    )


def _metric_issues_active(
    full: str, canonical_url: str, window_days: int
) -> MetricResult:
    return _issues_count(
        full,
        window_days,
        slug="issues_active",
        title="Issues with any activity",
        extra_must=[],
        date_field="updated_at",
        label=f"touched (last {window_label(window_days)})",
        notes=(
            "Issues that received any update (new comment, label, "
            "state change) in the window. Excludes PRs."
        ),
    )


def _metric_issues_closed(
    full: str, canonical_url: str, window_days: int
) -> MetricResult:
    return _issues_count(
        full,
        window_days,
        slug="issues_closed",
        title="Issues closed",
        extra_must=[{"term": {"state": "closed"}}],
        date_field="closed_at",
        label=f"closed (last {window_label(window_days)})",
        notes=(
            "Issues whose ``state`` flipped to closed inside the "
            "window. Pair with issues_new for an inflow vs outflow "
            "view of the backlog."
        ),
    )


# ── Metric 21 · Change Request Reviews ──────────────────────────────────


def _metric_cr_reviews(full: str, canonical_url: str, window_days: int) -> MetricResult:
    """How many pull requests received any review in the window?
    GrimoireLab enriches every PR doc with ``num_review_comments``
    and ``num_review_comments``; we ask how many PRs
    have at least one review comment from a non-bot.
    """
    cutoff = _now_minus_days(window_days)
    cutoff_iso = _iso(cutoff)
    traces: list[QueryTrace] = []
    cr_recipes = None

    origin = f"https://github.com/{full}"
    body = {
        "size": 0,
        "track_total_hits": True,
        "query": {
            "bool": {
                "must": [
                    {"term": {"origin": origin}},
                    {"term": {"pull_request": True}},
                    {"range": {"created_at": {"gte": cutoff_iso}}},
                ]
            }
        },
        "aggs": {"reviewed": {"filter": {"range": {"num_review_comments": {"gt": 0}}}}},
    }
    body_text = json.dumps(body, indent=2)
    raw = os_mod._post("/github-pull_enriched/_search", body)
    if raw is None:
        traces.append(
            QueryTrace(
                store="OpenSearch",
                engine="opensearch",
                mode="dsl",
                title=f"Reviewed PR count on {origin}",
                query=body_text,
                result_summary="no response",
                error="OpenSearch unreachable or github index empty",
            )
        )
        return MetricResult(
            recipes=cr_recipes,
            slug="cr_reviews",
            value="—",
            label="no data",
            secondary=None,
            queries=traces,
            notes="github_*_enriched has no documents for this repo yet.",
            unification=(
                "PRs where **OpenSearch** `github-pull_enriched.num_review_comments > 0` — filter agg inside a windowed PR query."
            ),
        )
    total = int(((raw.get("hits") or {}).get("total") or {}).get("value") or 0)
    reviewed = int(
        ((raw.get("aggregations") or {}).get("reviewed") or {}).get("doc_count") or 0
    )
    traces.append(
        QueryTrace(
            store="OpenSearch",
            engine="opensearch",
            mode="dsl",
            title=f"PRs with at least one non-bot review on {origin} since {cutoff_iso[:10]}",
            query=body_text,
            result_summary=f"{reviewed} reviewed of {total} PRs",
        )
    )
    if not total:
        return MetricResult(
            recipes=cr_recipes,
            slug="cr_reviews",
            value="—",
            label="no PRs in window",
            secondary=None,
            queries=traces,
            notes="No pull requests opened on this repo in the window.",
            unification=(
                "PRs where **OpenSearch** `github-pull_enriched.num_review_comments > 0` — filter agg inside a windowed PR query."
            ),
        )
    ratio = reviewed / total
    # High review-rate = healthy review culture; low = concerning.
    tone = "good" if ratio >= 0.6 else "warn" if ratio >= 0.3 else "danger"

    cr_recipes = _build_recipes(
        label="cr_reviews",
        traces=traces,
        extracts=[
            {
                "python": "r1.get('raw', {}).get('aggregations', {}).get('reviewed', {}).get('doc_count', 0)",
                "bash": ".raw.aggregations.reviewed.doc_count // 0",
                "js": "r1.raw?.aggregations?.reviewed?.doc_count ?? 0",
            },
        ],
        combine={
            "python": "headline = v1",
            "bash": "headline=$v1",
            "js": "const headline = v1;",
        },
    )
    return MetricResult(
        recipes=cr_recipes,
        slug="cr_reviews",
        value=str(reviewed),
        label=f"reviewed PRs (last {window_label(window_days)})",
        secondary=f"{reviewed} of {total} PRs ({ratio:.0%}) had a non-bot review",
        queries=traces,
        visual={"kind": "donut", "fraction": ratio, "tone": tone},
        notes=(
            "Counts PRs whose ``num_review_comments`` is "
            "positive — i.e. at least one review comment from a human. "
            "Pair with self_merge to read code-review culture."
        ),
        unification=(
            "PRs where **OpenSearch** `github-pull_enriched.num_review_comments > 0` — filter agg inside a windowed PR query."
        ),
    )


# ── Helpers for PR-lifecycle metrics ─────────────────────────────────────


def _pr_count_metric(
    full: str,
    window_days: int,
    *,
    slug: str,
    label: str,
    extra_must: list[dict[str, Any]],
    date_field: str,
    series_unit: str,
    notes: str,
    unification: str,
    index: str = "github_*_enriched",
) -> MetricResult:
    """Shared shape for the two PR-count metrics (accepted / declined).
    Both filter on ``pull_request:true`` plus an extra clause and a
    date range; both expose a monthly histogram sparkline.

    ``index`` defaults to the ``github_*_enriched`` wildcard, but PR
    metrics that filter on ``merged`` must pass ``github-pull_enriched``
    explicitly: the issue-category index has no ``merged`` mapping, and a
    ``merged`` term across the wildcard silently matches zero documents.
    """
    cutoff = _now_minus_days(window_days)
    cutoff_iso = _iso(cutoff)
    traces: list[QueryTrace] = []

    origin = f"https://github.com/{full}"
    body = {
        "size": 0,
        "track_total_hits": True,
        "query": {
            "bool": {
                "must": [
                    {"term": {"origin": origin}},
                    {"term": {"pull_request": True}},
                    *extra_must,
                    {"range": {date_field: {"gte": cutoff_iso}}},
                ]
            }
        },
        "aggs": {
            "by_month": {
                "date_histogram": {
                    "field": date_field,
                    "calendar_interval": "month",
                    "min_doc_count": 0,
                }
            }
        },
    }
    body_text = json.dumps(body, indent=2)
    raw = os_mod._post(f"/{index}/_search", body)
    if raw is None:
        traces.append(
            QueryTrace(
                store="OpenSearch",
                engine="opensearch",
                mode="dsl",
                title=f"{label} on {origin}",
                query=body_text,
                result_summary="no response",
                error="OpenSearch unreachable or github index empty",
            )
        )
        return MetricResult(
            slug=slug,
            value="—",
            label="no data",
            secondary=None,
            queries=traces,
            notes=f"{index} has no documents for this repo yet.",
            unification=unification,
        )
    total = int(((raw.get("hits") or {}).get("total") or {}).get("value") or 0)
    monthly: list[dict[str, Any]] = []
    for b in ((raw.get("aggregations") or {}).get("by_month") or {}).get("buckets", []):
        ts_ms = int(b.get("key") or 0)
        cnt = int(b.get("doc_count") or 0)
        monthly.append(
            {
                "date": datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc)
                .date()
                .isoformat()[:7],
                "value": cnt,
            }
        )
    traces.append(
        QueryTrace(
            store="OpenSearch",
            engine="opensearch",
            mode="dsl",
            title=f"{label} on {origin} since {cutoff_iso[:10]}",
            query=body_text,
            result_summary=f"{total} {series_unit}",
        )
    )
    recipes = _build_recipes(
        label=slug,
        traces=traces,
        extracts=[
            {
                "python": "r1.get('raw', {}).get('hits', {}).get('total', {}).get('value', 0)",
                "bash": ".raw.hits.total.value // 0",
                "js": "r1.raw?.hits?.total?.value ?? 0",
            }
        ],
        combine={
            "python": "headline = v1",
            "bash": "headline=$v1",
            "js": "const headline = v1;",
        },
    )
    return MetricResult(
        slug=slug,
        value=str(total),
        label=f"{label.lower()} (last {window_label(window_days)})",
        secondary=None,
        queries=traces,
        series=monthly,
        series_unit=series_unit,
        recipes=recipes,
        unification=unification,
        notes=notes,
    )


# ── Metric 25 · Change Request Accepted ──────────────────────────────────


def _metric_cr_accepted(
    full: str, canonical_url: str, window_days: int
) -> MetricResult:
    return _pr_count_metric(
        full,
        window_days,
        slug="cr_accepted",
        label="Merged PRs",
        extra_must=[{"term": {"merged": True}}],
        date_field="merged_at",
        index="github-pull_enriched",
        series_unit="merged PRs",
        unification=(
            "Count of **OpenSearch** ``github-pull_enriched`` docs with "
            "``pull_request:true`` + ``merged:true`` + ``merged_at`` in the window."
        ),
        notes=(
            "The acceptance half of ``closure_ratio`` — PRs that "
            "actually shipped. Pair with ``cr_declined`` to read the "
            "accept/reject split."
        ),
    )


# ── Metric 26 · Change Request Declined ──────────────────────────────────


def _metric_cr_declined(
    full: str, canonical_url: str, window_days: int
) -> MetricResult:
    return _pr_count_metric(
        full,
        window_days,
        slug="cr_declined",
        label="Declined PRs",
        extra_must=[{"term": {"state": "closed"}}, {"term": {"merged": False}}],
        date_field="closed_at",
        index="github-pull_enriched",
        series_unit="declined PRs",
        unification=(
            "Count of **OpenSearch** ``github-pull_enriched`` docs with "
            "``pull_request:true`` + ``state:closed`` + ``merged:false`` "
            "+ ``closed_at`` in window."
        ),
        notes=(
            "Closed-without-merge PRs — explicit rejections or stale "
            "work the maintainers closed without shipping. The other "
            "half of ``cr_accepted``."
        ),
    )


# ── Shared PR percentile metric (cr_duration, pr_time_to_close) ──────────


def _pr_percentile_metric(
    full: str,
    window_days: int,
    *,
    slug: str,
    label: str,
    extra_must: list[dict[str, Any]],
    field: str,
    unit: str,
    notes: str,
    unification: str,
    index: str = "github_*_enriched",
) -> MetricResult:
    """Shared P50/P90 over a GrimoireLab-precomputed duration field
    (``time_open_days`` or similar) for a filtered PR set.

    ``index`` defaults to the wildcard; PR metrics filtering on ``merged``
    must pass ``github-pull_enriched`` (see ``_pr_count_metric``)."""
    cutoff = _now_minus_days(window_days)
    cutoff_iso = _iso(cutoff)
    traces: list[QueryTrace] = []

    origin = f"https://github.com/{full}"
    body = {
        "size": 0,
        "track_total_hits": True,
        "query": {
            "bool": {
                "must": [
                    {"term": {"origin": origin}},
                    {"term": {"pull_request": True}},
                    *extra_must,
                ]
            }
        },
        "aggs": {
            "p50": {"percentiles": {"field": field, "percents": [50]}},
            "p90": {"percentiles": {"field": field, "percents": [90]}},
        },
    }
    body_text = json.dumps(body, indent=2)
    raw = os_mod._post(f"/{index}/_search", body)
    if raw is None:
        traces.append(
            QueryTrace(
                store="OpenSearch",
                engine="opensearch",
                mode="dsl",
                title=f"{label} percentiles on {origin}",
                query=body_text,
                result_summary="no response",
                error="OpenSearch unreachable or github index empty",
            )
        )
        return MetricResult(
            slug=slug,
            value="—",
            label="no data",
            secondary=None,
            queries=traces,
            notes=f"{index} has no documents for this repo yet.",
            unification=unification,
        )
    total = int(((raw.get("hits") or {}).get("total") or {}).get("value") or 0)
    aggs = raw.get("aggregations") or {}
    p50_raw = ((aggs.get("p50") or {}).get("values") or {}).get("50.0")
    p90_raw = ((aggs.get("p90") or {}).get("values") or {}).get("90.0")
    p50 = float(p50_raw) if p50_raw is not None else None
    p90 = float(p90_raw) if p90_raw is not None else None

    traces.append(
        QueryTrace(
            store="OpenSearch",
            engine="opensearch",
            mode="dsl",
            title=f"P50/P90 {label} on {origin} since {cutoff_iso[:10]}",
            query=body_text,
            result_summary=(
                f"{total} PRs · P50 {p50:.1f} {unit} · P90 {p90:.1f} {unit}"
                if p50 is not None and p90 is not None
                else f"{total} PRs · no percentile"
            ),
        )
    )
    if not total or p50 is None:
        return MetricResult(
            slug=slug,
            value="—",
            label="no PRs in window",
            secondary=None,
            queries=traces,
            notes=notes,
            unification=unification,
        )

    recipes = _build_recipes(
        label=slug,
        traces=traces,
        extracts=[
            {
                "python": "r1.get('raw', {}).get('aggregations', {}).get('p50', {}).get('values', {}).get('50.0')",
                "bash": '.raw.aggregations.p50.values."50.0" // 0',
                "js": "r1.raw?.aggregations?.p50?.values?.['50.0'] ?? 0",
            }
        ],
        combine={
            "python": f"headline = f'{{v1:.1f}} {unit}' if v1 else '—'",
            "bash": f'if [ "$v1" != "null" ] && [ "$v1" != "0" ]; then headline=$(awk -v v="$v1" \'BEGIN {{ printf("%.1f {unit}", v) }}\'); else headline="—"; fi',
            "js": f"const headline = v1 ? `${{v1.toFixed(1)}} {unit}` : '—';",
        },
    )
    return MetricResult(
        slug=slug,
        value=f"{p50:.1f} {unit}",
        label=f"median {label.lower()} (last {window_label(window_days)})",
        secondary=(
            f"{total} PRs · P90 {p90:.1f} {unit}" if p90 is not None else f"{total} PRs"
        ),
        queries=traces,
        recipes=recipes,
        notes=notes,
        unification=unification,
    )


# ── Metric 27 · Change Request Duration ──────────────────────────────────


def _metric_cr_duration(
    full: str, canonical_url: str, window_days: int
) -> MetricResult:
    return _pr_percentile_metric(
        full,
        window_days,
        slug="cr_duration",
        label="Days from PR open to merge",
        extra_must=[
            {"term": {"merged": True}},
            {"range": {"merged_at": {"gte": _iso(_now_minus_days(window_days))}}},
        ],
        field="time_open_days",
        unit="d",
        index="github-pull_enriched",
        unification=(
            "P50 of GrimoireLab's ``time_open_days`` on ``github-pull_enriched`` "
            "PRs where ``merged:true`` and ``merged_at`` falls inside the window."
        ),
        notes=(
            "Acceptance speed — the time from PR open to merge for "
            "PRs that actually shipped. A rising number can signal a "
            "review-capacity squeeze."
        ),
    )


# ── Metric 28 · Time to Close (PRs) ──────────────────────────────────────


def _metric_pr_time_to_close(
    full: str, canonical_url: str, window_days: int
) -> MetricResult:
    return _pr_percentile_metric(
        full,
        window_days,
        slug="pr_time_to_close",
        label="Days from PR open to close",
        extra_must=[
            {"term": {"state": "closed"}},
            {"range": {"closed_at": {"gte": _iso(_now_minus_days(window_days))}}},
        ],
        field="time_open_days",
        unit="d",
        index="github-pull_enriched",
        unification=(
            "P50 of GrimoireLab's ``time_open_days`` on ``github-pull_enriched`` "
            "PRs where ``state:closed`` (merged or declined) and ``closed_at`` "
            "is in the window."
        ),
        notes=(
            "Time-to-close considers *all* closed PRs — merged + "
            "declined. Differs from ``cr_duration`` which is "
            "acceptance-speed only. A wide gap between the two means "
            "the project closes-without-merging slowly."
        ),
    )


# ── Metric · Issue Response Time ──────────────────────────────────────────


def _metric_issue_response_time(
    full: str, canonical_url: str, window_days: int
) -> MetricResult:
    """Median hours to the first response on *issues* (PRs excluded).

    The issue-scoped sibling of ``first_response`` — same
    ``time_to_first_attention_without_bot`` enrichment, filtered to
    ``pull_request:false``. CHAOSS "Issue Response Time".
    """
    cutoff = _now_minus_days(window_days)
    cutoff_iso = _iso(cutoff)
    traces: list[QueryTrace] = []
    origin = f"https://github.com/{full}"
    body = {
        "size": 0,
        "query": {
            "bool": {
                "must": [
                    {"term": {"origin": origin}},
                    {"term": {"pull_request": False}},
                    {"range": {"created_at": {"gte": cutoff_iso}}},
                ]
            }
        },
        "aggs": _ttfa_aggs(),
    }
    body_text = json.dumps(body, indent=2)
    raw = os_mod._post("/github_*_enriched/_search", body)
    if raw is None:
        traces.append(
            QueryTrace(
                store="OpenSearch",
                engine="opensearch",
                mode="dsl",
                title=f"P50/P90 issue response time on {origin}",
                query=body_text,
                result_summary="no response",
                error="OpenSearch unreachable or github index empty",
            )
        )
        return MetricResult(
            slug="issue_response_time",
            value="—",
            label="no data",
            secondary=None,
            queries=traces,
            notes=(
                "GrimoireLab hasn't indexed issue traffic for this repo. "
                "The query above is what we'd run once github_*_enriched "
                "starts receiving documents."
            ),
            unification=(
                "P50 of GrimoireLab's `time_to_first_attention_without_bot` "
                "on issues (`pull_request:false`) via an **OpenSearch** "
                "percentiles agg."
            ),
        )

    aggs = raw.get("aggregations") or {}
    n, p50, p90 = _ttfa_read(aggs)
    traces.append(
        QueryTrace(
            store="OpenSearch",
            engine="opensearch",
            mode="dsl",
            title=f"P50/P90 issue response time on {origin} since {cutoff_iso[:10]}",
            query=body_text,
            result_summary=(
                f"{n} answered issues · P50 {p50:.1f} h · P90 {p90:.1f} h"
                if p50 is not None and p90 is not None
                else f"{n} answered issues, no percentile available"
            ),
        )
    )
    if not n or p50 is None:
        return MetricResult(
            slug="issue_response_time",
            value="—",
            label="no answered issues in window",
            secondary=None,
            queries=traces,
            notes=(
                "No issues in the window carried a "
                "time_to_first_attention_without_bot value — either no "
                "issues opened, or none answered yet."
            ),
            unification=(
                "P50 of GrimoireLab's `time_to_first_attention_without_bot` "
                "on issues (`pull_request:false`) via an **OpenSearch** "
                "percentiles agg."
            ),
        )
    return MetricResult(
        slug="issue_response_time",
        value=f"{p50:.1f} h",
        label="median first response · issues",
        secondary=f"P90 {p90:.1f} h · {n} answered issues" if p90 is not None else None,
        queries=traces,
        notes=(
            "Median hours from issue creation to the first non-author, "
            "non-bot response. Pull requests are excluded "
            "(``pull_request:false``) — the PR-and-issue blend is the "
            "separate ``first_response`` metric."
        ),
        unification=(
            "P50 of GrimoireLab's `time_to_first_attention_without_bot` "
            "on issues (`pull_request:false`) via an **OpenSearch** "
            "percentiles agg."
        ),
        headline_tone="info",
    )
