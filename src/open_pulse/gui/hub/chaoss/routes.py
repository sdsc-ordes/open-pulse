r"""HTTP wiring for the CHAOSS metrics surface.

The module also registers a tiny ``md`` Jinja filter that turns
markdown-flavoured inline syntax (``\`code\``, ``**bold**``,
``*italic*``) into HTML inside metric notes / methodology
paragraphs. That keeps the metrics module free to write notes with
natural backticks around field names like ``author_bot`` without the
template having to remember to wrap them in ``<code>`` tags by hand.

Three handlers live here:

* ``GET /chaoss`` – landing page with a repo selector + the metric
  catalogue. Anonymous-friendly when ``HUB_PUBLIC_KNOWLEDGE`` is on.
* ``GET /chaoss/github.com/{owner}/{repo}`` – per-repository
  dashboard. Renders the metric cards as skeletons; each card lazy-
  loads its value via the API below so a slow store (e.g. SPARQL on
  a cold start) doesn't block the rest of the page.
* ``GET /api/chaoss/github.com/{owner}/{repo}/{slug}`` – HTML
  fragment that renders one metric card with the live value, the
  queries that produced it, and any examples.

The route prefixes match the existing ``/hub/...`` hub URL pattern so
the chain breadcrumb keeps working across surfaces — when a visitor
clicks a repository in /hub and then jumps to its CHAOSS page, the
trail stays continuous.
"""

from __future__ import annotations

import hashlib
import logging
import os
import pickle
import threading
import time
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from typing import Any

import html as _html
import re as _re

from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from markupsafe import Markup

from concurrent.futures import ThreadPoolExecutor

from ..auth import maybe_require_auth
from ..knowledge import stores
from ..knowledge.ttl_cache import TTLCache
from . import metrics as metrics_mod
from . import projects as projects_mod


def _md_inline(text: str | None) -> Markup:
    """Tiny inline-markdown → HTML filter.

    Handles only what notes / methodology paragraphs need:
    backtick-delimited inline code, ``**bold**`` and ``*italic*``.
    HTML in the source string is escaped first so the filter is safe
    to apply to anything that came out of a SPARQL / OpenSearch
    result without worrying about injection. Returns ``Markup`` so
    Jinja doesn't double-escape it.
    """
    if not text:
        return Markup("")
    s = _html.escape(str(text), quote=False)
    # Order matters: bold first (two stars) before italic (one star)
    # so ``**x**`` doesn't get mis-tokenised as italic-italic.
    s = _re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s, flags=_re.DOTALL)
    s = _re.sub(r"(?<![*_])\*([^*\n]+?)\*(?![*])", r"<em>\1</em>", s)
    # Double-backticks first (reST-style, used in our metrics module
    # for field names) so the single-backtick rule doesn't eat just
    # one side and break the pair.
    s = _re.sub(r"``([^`\n]+?)``", r"<code>\1</code>", s)
    s = _re.sub(r"`([^`\n]+?)`", r"<code>\1</code>", s)
    return Markup(s)


log = logging.getLogger(__name__)

_HERE = Path(__file__).parent
templates = Jinja2Templates(directory=str(_HERE.parent / "templates"))
# Render window lengths as years/months/days (e.g. 3650 → "10 years").
templates.env.filters["window_label"] = metrics_mod.window_label
templates.env.filters["md"] = _md_inline

router = APIRouter(tags=["chaoss"])

# Default time window for the time-based metrics. The page lets the
# user override it via ?window=<days>.
DEFAULT_WINDOW_DAYS = 3650  # max offered window (≈10y) — effectively all-time
# 30 day / 90 day / 6 month / 1 year / 2 year / 5 year / 10 year — the
# longer choices matter for older repos whose only contributors were
# before the standard "last year" window.
ALLOWED_WINDOWS = (30, 90, 180, 365, 730, 1825, 3650)

# Presentation axis: three plain-language buckets that answer the
# question a visitor actually has when they land on a repo. Each maps
# onto several CHAOSS topics under the hood — the original CHAOSS topic
# of a metric still lives on ``MetricSpec.category`` and links out to the
# catalogue per-card. The ``css`` field maps to the existing pill classes
# in app.css.
CATEGORIES: tuple[dict[str, str], ...] = (
    {
        "name": "Community",
        "css": "pill-info",
        "blurb": "Is the project alive & kicking?",
        "url": "https://chaoss.community/kbtopic/contributor/",
        # Two-person silhouette — keeps the icon readable at 18px.
        "icon": (
            "M9 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8z "
            "M2 21v-1a6 6 0 0 1 6-6h2a6 6 0 0 1 6 6v1 "
            "M16 11a3 3 0 1 0 0-6 3 3 0 0 0 0 6z "
            "M22 21v-1a5 5 0 0 0-4-4.9"
        ),
    },
    {
        "name": "Popularity",
        "css": "pill-accent",
        "blurb": "Who sees, uses & reuses it?",
        "url": "https://chaoss.community/kbtopic/software/",
        # Upward star / spark.
        "icon": (
            "M12 2l2.9 6.3 6.9.8-5.1 4.7 1.4 6.8L12 17.8 "
            "5.9 21.4l1.4-6.8L2.2 9.9l6.9-.8L12 2z"
        ),
    },
    {
        "name": "Quality",
        "css": "pill-warn",
        "blurb": "Can others understand & reuse it?",
        "url": "https://chaoss.community/kbtopic/common/",
        # Shield-check.
        "icon": ("M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6l8-3z M9 12l2 2 4-4"),
    },
)

# Per-slug presentation bucket. The MetricSpec keeps its original CHAOSS
# topic (Contributor / Software / Lifecycle / Organization) for the
# per-card catalogue link; this maps each metric onto one of the three
# visitor-facing buckets above. Anything not listed falls back to
# "Community" via ``_category``.
_SLUG_CATEGORY: dict[str, str] = {
    # Popularity — who sees / uses / reuses the work.
    "technical_fork": "Popularity",
    "academic_impact": "Popularity",
    "project_popularity": "Popularity",
    # Quality — can others understand, review and legally reuse it.
    "licenses_declared": "Quality",
    "programming_languages": "Quality",
    "code_lines": "Quality",
    "self_merge": "Quality",
    "bot_activity": "Quality",
    "cr_reviews": "Quality",
    "cr_accepted": "Quality",
    "cr_declined": "Quality",
    "upstream_dependencies": "Quality",
    "docs_discoverability": "Quality",
    "license_coverage": "Quality",
    "test_coverage": "Quality",
    "release_frequency": "Quality",
    # Everything else (contributors, activity, responsiveness, issues,
    # bus-factor, review duration) is Community — handled by the default.
}


def _category(spec) -> str:
    """Visitor-facing bucket for a metric (Community / Popularity / Quality)."""
    return _SLUG_CATEGORY.get(spec.slug, "Community")


def _grouped(specs: list) -> list[dict[str, Any]]:
    """Re-shape the flat metrics registry into the order CATEGORIES
    declares so templates can render one section per bucket.
    """
    out = []
    for cat in CATEGORIES:
        bucket = [m for m in specs if _category(m) == cat["name"]]
        if bucket:
            out.append({**cat, "metrics": bucket})
    return out


# The curated headline set surfaced first on the catalogue + repo dashboard.
# Everything else in the registry falls into the collapsed "Advanced" section.
# Slugs the product wanted but that aren't implemented yet (clones, downloads,
# recommendability, skill-demand, a generic "change requests", contribution-type
# split) are simply absent here — they join the featured set once they exist.
_FEATURED_SLUGS = {
    # Community
    "activity_dates",
    "contributors",
    "new_contributors",
    "committers",
    "org_diversity",
    "absence_factor",
    "first_response",
    "issue_response_time",
    "closure_ratio",
    # Popularity
    "academic_impact",
    "project_popularity",
    "technical_fork",
    # Quality
    "cr_reviews",
    "docs_discoverability",
    "license_coverage",
    "licenses_declared",
    "programming_languages",
    "release_frequency",
    "test_coverage",
    "upstream_dependencies",
}


def _featured_split(specs: list) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """``(featured_groups, advanced_groups)`` — each grouped by category."""
    featured = [m for m in specs if m.slug in _FEATURED_SLUGS]
    advanced = [m for m in specs if m.slug not in _FEATURED_SLUGS]
    return _grouped(featured), _grouped(advanced)


def _repo_full_or_404(owner: str, repo: str) -> str:
    """``owner/repo`` from the path params, or 404 when either half isn't a
    plain GitHub name. The slug is spliced into store queries downstream, so
    anything outside ``[A-Za-z0-9_.-]`` is refused at the boundary."""
    if not (
        metrics_mod.is_valid_repo_part(owner) and metrics_mod.is_valid_repo_part(repo)
    ):
        raise HTTPException(status_code=404, detail="unknown repository")
    return f"{owner}/{repo}"


def _clamp_window(value: int) -> int:
    """Snap an arbitrary number of days to one of the offered choices."""
    if value in ALLOWED_WINDOWS:
        return value
    return min(ALLOWED_WINDOWS, key=lambda w: abs(w - value))


def _engine_to_databases_tab(engine: str) -> str:
    """Map a metric's engine id onto the URL the /databases page wants
    so we can build a 'Run query' deep link into the /databases page.
    """
    return {
        "cypher": "cypher",
        "sparql": "sparql",
        "opensearch": "opensearch",
    }.get(engine, "cypher")


def _open_in_databases(engine: str, query: str, mode: str | None = None) -> str:
    """Build a `/databases#…` deep link that pre-fills the editor.

    The /databases page reads ``engine`` / ``q`` / ``os_mode`` from the
    hash fragment; storing them in the fragment (not the query string)
    keeps long bodies out of the URL bar's history while still being
    shareable.
    """
    parts = {"engine": _engine_to_databases_tab(engine), "q": query}
    if mode:
        parts["os_mode"] = mode
    return "/databases#" + urllib.parse.urlencode(parts)


# Engines the /databases console can actually run. Index reads (DuckDB)
# are transparent in the trace but have no console tab, so they get no
# "Run query" deep link.
_CONSOLE_ENGINES = {"cypher", "sparql", "opensearch"}


def _deep_link(engine: str, query: str, mode: str | None = None) -> str | None:
    """Console deep link for a trace, or None when the engine isn't one
    the /databases page can execute (e.g. ``duckdb`` index reads)."""
    if engine not in _CONSOLE_ENGINES:
        return None
    return _open_in_databases(engine, query, mode)


@router.get(
    "/chaoss", response_class=HTMLResponse, dependencies=[Depends(maybe_require_auth)]
)
def chaoss_landing(request: Request) -> HTMLResponse:
    """Catalogue + repo entry point."""
    return templates.TemplateResponse(
        request,
        "chaoss/landing.html",
        {
            "page": "chaoss",
            "metrics": metrics_mod.REGISTRY,
            "groups": _grouped(metrics_mod.REGISTRY),
            "featured_groups": _featured_split(metrics_mod.REGISTRY)[0],
            "advanced_groups": _featured_split(metrics_mod.REGISTRY)[1],
            "categories": CATEGORIES,
            "window_choices": ALLOWED_WINDOWS,
            "default_window": DEFAULT_WINDOW_DAYS,
            "projects": projects_mod.list_projects(),
        },
    )


@router.get(
    "/chaoss/docs",
    response_class=HTMLResponse,
    dependencies=[Depends(maybe_require_auth)],
)
def chaoss_docs(request: Request) -> HTMLResponse:
    """Documentation — what each metric measures and which data sources
    (Neo4j / SPARQL / GrimoireLab / GitHub index) it can be computed from."""
    return templates.TemplateResponse(
        request,
        "chaoss/docs.html",
        {
            "page": "chaoss",
            "groups": _grouped(metrics_mod.REGISTRY),
            "sources": metrics_mod.metric_sources(),
            "source_columns": metrics_mod.METRIC_SOURCE_COLUMNS,
            "source_blurb": metrics_mod.METRIC_SOURCE_BLURB,
            "default_window": DEFAULT_WINDOW_DAYS,
        },
    )


@router.get(
    "/chaoss/github.com/{owner}/{repo}",
    response_class=HTMLResponse,
    dependencies=[Depends(maybe_require_auth)],
)
def chaoss_repo(
    request: Request,
    owner: str,
    repo: str,
    window: int = Query(DEFAULT_WINDOW_DAYS, ge=7, le=3650),
) -> HTMLResponse:
    """Per-repo dashboard. The five metric cards are skeleton-rendered
    and fill in via the API endpoint below — keeps cold-start latency
    bounded by the slowest store.
    """
    window = _clamp_window(window)
    full = _repo_full_or_404(owner, repo)
    return templates.TemplateResponse(
        request,
        "chaoss/repo.html",
        {
            "page": "chaoss",
            "owner": owner,
            "repo": repo,
            "full": full,
            "canonical_url": f"https://github.com/{full}",
            "metrics": metrics_mod.REGISTRY,
            "groups": _grouped(metrics_mod.REGISTRY),
            "featured_groups": _featured_split(metrics_mod.REGISTRY)[0],
            "advanced_groups": _featured_split(metrics_mod.REGISTRY)[1],
            "categories": CATEGORIES,
            "window": window,
            "window_choices": ALLOWED_WINDOWS,
        },
    )


@router.get(
    "/chaoss/projects/{project}",
    response_class=HTMLResponse,
    dependencies=[Depends(maybe_require_auth)],
)
def chaoss_project_dashboard(
    request: Request,
    project: str,
    window: int = Query(DEFAULT_WINDOW_DAYS, ge=7, le=3650),
) -> HTMLResponse:
    """Project dashboard — CHAOSS metrics aggregated across a GrimoireLab
    project's repos. Cards fill in from the JSON API (cached per project)."""
    repos = projects_mod.resolve_project_repos(project)
    if repos is None:
        raise HTTPException(status_code=404, detail=f"unknown project: {project}")
    window = _clamp_window(window)
    title = next(
        (p["title"] for p in projects_mod.list_projects() if p["project"] == project),
        project,
    )
    return templates.TemplateResponse(
        request,
        "chaoss/project.html",
        {
            "page": "chaoss",
            "project": project,
            "title": title,
            "repo_count": len(repos),
            "categories": CATEGORIES,
            "window": window,
            "window_choices": ALLOWED_WINDOWS,
        },
    )


@router.get(
    "/api/chaoss/github.com/{owner}/{repo}/{slug}",
    response_class=HTMLResponse,
    dependencies=[Depends(maybe_require_auth)],
)
def chaoss_metric_card(
    request: Request,
    owner: str,
    repo: str,
    slug: str,
    window: int = Query(DEFAULT_WINDOW_DAYS, ge=7, le=3650),
) -> HTMLResponse:
    """One metric, fully rendered. Called by the skeleton on the repo
    page; returns the inner HTML of the card so Alpine can swap it in.
    """
    spec = metrics_mod.spec_for(slug)
    if spec is None:
        raise HTTPException(status_code=404, detail=f"unknown metric: {slug}")
    window = _clamp_window(window)
    full = _repo_full_or_404(owner, repo)
    canonical = f"https://github.com/{full}"
    try:
        result = spec.compute(full, canonical, window)
    except Exception as exc:  # noqa: BLE001
        log.exception("metric %s failed for %s", slug, full)
        return templates.TemplateResponse(
            request,
            "chaoss/_metric_error.html",
            {
                "spec": spec,
                "error": str(exc),
            },
            status_code=200,
        )
    # Attach a /databases deep-link to every trace.
    traces = []
    for t in result.queries:
        traces.append(
            {
                "store": t.store,
                "engine": t.engine,
                "mode": t.mode,
                "title": t.title,
                "query": t.query,
                "result_summary": t.result_summary,
                "error": t.error,
                "deep_link": _deep_link(t.engine, t.query, t.mode),
            }
        )
    return templates.TemplateResponse(
        request,
        "chaoss/_metric_card_body.html",
        {
            "spec": spec,
            "result": result,
            "traces": traces,
            "window": window,
        },
    )


# ═════════════════════════════════════════════════════════════════════════
#                        JSON API · /api/chaoss/v1/*
# ═════════════════════════════════════════════════════════════════════════
#
# Path layout:
#     GET  /api/chaoss/v1/topics
#     GET  /api/chaoss/v1/metrics
#     GET  /api/chaoss/v1/metrics/{slug}
#     GET  /api/chaoss/v1/repositories/github.com/{owner}/{repo}/metrics
#     GET  /api/chaoss/v1/repositories/github.com/{owner}/{repo}/metrics/{slug}
#
# All routes return JSON. The repositories paths keep ``github.com`` as
# an explicit path segment so the URL pattern stays host-agnostic — a
# future ``gitlab.com/...`` resolver can slot in without breaking
# existing clients.

# Fields requested via ``?include=`` that aren't returned by default
# because they bulk up the payload.
_OPTIONAL_FIELDS = {"recipes", "traces", "series"}


def _parse_include(include: str | None) -> set[str]:
    """Parse ``?include=recipes,traces,series`` into a set, ignoring
    unknown tokens. Empty string / missing param → empty set."""
    if not include:
        return set()
    return {
        tok.strip().lower()
        for tok in include.split(",")
        if tok.strip().lower() in _OPTIONAL_FIELDS
    }


def _spec_to_dict(spec: metrics_mod.MetricSpec) -> dict[str, Any]:
    """Stable JSON shape for one MetricSpec entry. Used by /topics, /metrics
    and as the static-spec header on every per-repo result."""
    return {
        "slug": spec.slug,
        "name": spec.name,
        "category": _category(spec),
        # ``chaoss_topic`` keeps the underlying CHAOSS taxonomy term for
        # anyone who wants it; the visitor-facing bucket is ``category``.
        "chaoss_topic": spec.category,
        "question": spec.question,
        "description": spec.description,
        "chaoss_url": spec.chaoss_url,
        "is_time_based": spec.is_time_based,
    }


def _trace_to_dict(t: metrics_mod.QueryTrace) -> dict[str, Any]:
    return {
        "store": t.store,
        "engine": t.engine,
        "mode": t.mode,
        "title": t.title,
        "query": t.query,
        "result_summary": t.result_summary,
        "error": t.error,
        "deep_link": _deep_link(t.engine, t.query, t.mode),
    }


def _result_to_dict(
    spec: metrics_mod.MetricSpec,
    result: metrics_mod.MetricResult,
    include: set[str],
) -> dict[str, Any]:
    """Serialise a computed MetricResult. ``traces`` / ``recipes`` /
    ``series`` are omitted unless explicitly requested in ``include``."""
    payload: dict[str, Any] = {
        **_spec_to_dict(spec),
        "value": result.value,
        "label": result.label,
        "secondary": result.secondary,
        "headline_tone": result.headline_tone,
        "unification": result.unification or None,
        "notes": result.notes or None,
        "series_unit": result.series_unit,
        "visual": result.visual,
        "examples": result.examples or [],
        # True when a backing store failed during compute: ``value`` is then
        # "—" and must not be read as a measurement. ``error`` says why.
        "unavailable": bool(result.unavailable),
        "error": result.error,
    }
    if "series" in include and result.series:
        payload["series"] = result.series
    if "traces" in include and result.queries:
        payload["traces"] = [_trace_to_dict(t) for t in result.queries]
    if "recipes" in include and result.recipes:
        payload["recipes"] = result.recipes
    return payload


def _compute_one(
    slug: str, full: str, window: int
) -> tuple[metrics_mod.MetricSpec, metrics_mod.MetricResult]:
    """Look up the spec, compute the metric. Raises 404 for an unknown
    slug. Per-metric upstream failures are caught inside ``compute()``
    and surface as ``queries[*].error`` rather than as HTTP errors."""
    spec = metrics_mod.spec_for(slug)
    if spec is None:
        raise HTTPException(status_code=404, detail=f"unknown metric: {slug}")
    canonical = f"https://github.com/{full}"
    try:
        result = spec.compute(full, canonical, window)
    except Exception as exc:  # noqa: BLE001
        # Hard failure during compute (rather than per-trace) bubbles
        # up as a 500 with the error message attached.
        log.exception("metric %s failed for %s", slug, full)
        raise HTTPException(
            status_code=500,
            detail=f"compute failed for {slug} on {full}: {exc}",
        ) from exc
    return spec, result


@router.get("/api/v1/metrics/chaoss/topics", dependencies=[Depends(maybe_require_auth)])
def chaoss_api_topics() -> dict[str, Any]:
    """List the 3 metric buckets (Community / Popularity / Quality)
    with metric counts."""
    grouped = _grouped(metrics_mod.REGISTRY)
    by_name = {g["name"]: len(g["metrics"]) for g in grouped}
    return {
        "topics": [
            {
                "name": cat["name"],
                "blurb": cat["blurb"],
                "css": cat["css"],
                "url": cat["url"],
                "metric_count": by_name.get(cat["name"], 0),
            }
            for cat in CATEGORIES
        ],
    }


@router.get("/api/v1/metrics/chaoss", dependencies=[Depends(maybe_require_auth)])
def chaoss_api_metrics(
    category: str | None = Query(
        None,
        description="Filter to one bucket — Community / Popularity / Quality.",
    ),
) -> dict[str, Any]:
    """List every metric spec (catalogue). Pure static data — no
    upstream stores are touched. Optionally filtered by ``category``."""
    specs = metrics_mod.REGISTRY
    if category:
        specs = [m for m in specs if _category(m).lower() == category.lower()]
    return {"metrics": [_spec_to_dict(m) for m in specs]}


@router.get(
    "/api/v1/metrics/chaoss/metrics/{slug}", dependencies=[Depends(maybe_require_auth)]
)
def chaoss_api_metric_spec(slug: str) -> dict[str, Any]:
    """One metric spec by slug. 404 if unknown."""
    spec = metrics_mod.spec_for(slug)
    if spec is None:
        raise HTTPException(status_code=404, detail=f"unknown metric: {slug}")
    return _spec_to_dict(spec)


@router.get(
    "/api/v1/metrics/chaoss/repositories/github.com/{owner}/{repo}/metrics",
    dependencies=[Depends(maybe_require_auth)],
)
def chaoss_api_repo_metrics(
    owner: str,
    repo: str,
    window: int = Query(DEFAULT_WINDOW_DAYS, ge=7, le=3650),
    category: str | None = Query(
        None, description="Compute only metrics in this topic."
    ),
    include: str | None = Query(
        None,
        description=(
            "Comma-separated optional fields to include: "
            "``traces``, ``recipes``, ``series``. Default omits all "
            "three to keep payloads small (recipes alone are ~130 KB "
            "for the full 22-metric set)."
        ),
    ),
) -> dict[str, Any]:
    """Compute every metric for a repository and return them as JSON.

    Per-metric upstream-store errors don't fail the request — the metric
    comes back with ``unavailable: true``, a value of ``"—"`` and the reason
    in ``error`` (plus ``traces[i].error`` when ``include=traces``). It is
    never reported as a zero.
    """
    window = _clamp_window(window)
    full = _repo_full_or_404(owner, repo)
    fields = _parse_include(include)
    specs = metrics_mod.REGISTRY
    if category:
        specs = [m for m in specs if _category(m).lower() == category.lower()]

    metrics_out: list[dict[str, Any]] = []
    for spec in specs:
        canonical = f"https://github.com/{full}"
        try:
            result = spec.compute(full, canonical, window)
        except Exception:  # noqa: BLE001
            # One blown-up metric mustn't take out the others.
            log.exception("metric %s failed for %s", spec.slug, full)
            metrics_out.append(
                {
                    **_spec_to_dict(spec),
                    "value": "—",
                    "label": "compute failed",
                    "secondary": None,
                    "headline_tone": "danger",
                    "unification": None,
                    "notes": None,
                    "series_unit": "events",
                    "visual": None,
                    "examples": [],
                    "unavailable": True,
                    "error": "internal compute error",
                }
            )
            continue
        metrics_out.append(_result_to_dict(spec, result, fields))

    return {
        "repo": full,
        "canonical_url": f"https://github.com/{full}",
        "window_days": window,
        "computed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "metric_count": len(metrics_out),
        "metrics": metrics_out,
    }


@router.get(
    "/api/v1/metrics/chaoss/repositories/github.com/{owner}/{repo}/metrics/{slug}",
    dependencies=[Depends(maybe_require_auth)],
)
def chaoss_api_repo_metric_one(
    owner: str,
    repo: str,
    slug: str,
    window: int = Query(DEFAULT_WINDOW_DAYS, ge=7, le=3650),
    include: str | None = Query(
        None,
        description="``traces``, ``recipes``, ``series`` (comma-separated).",
    ),
) -> dict[str, Any]:
    """Compute a single metric for a repository. Same payload shape as
    one element of the ``metrics`` array in the all-metrics endpoint."""
    window = _clamp_window(window)
    full = _repo_full_or_404(owner, repo)
    fields = _parse_include(include)
    spec, result = _compute_one(slug, full, window)
    return {
        "repo": full,
        "canonical_url": f"https://github.com/{full}",
        "window_days": window,
        "computed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        **_result_to_dict(spec, result, fields),
    }


# ═════════════════════════════════════════════════════════════════════════
#         Project-scoped metrics · /api/v1/metrics/chaoss/projects/*
# ═════════════════════════════════════════════════════════════════════════
#
# A GrimoireLab "project" (projects.json) is a named set of repos. We compute
# the per-repo metric across every repo in the project (in parallel) and return
# both the exact per-repo breakdown and a labelled roll-up.

# Headline roll-up rule per metric. Default "sum" (additive counts); ratios
# average. Distinct-people counts are summed but flagged ``approx`` — a
# contributor active in N repos is counted N times (true dedup needs a
# project-native query, a follow-up).
_AGG_RULE: dict[str, str] = {
    "closure_ratio": "mean",
    "technical_fork": "mean",
    # Avg direct deps per repo; donut-fraction metrics average to a share.
    "upstream_dependencies": "mean",
    "docs_discoverability": "mean",
    "license_coverage": "mean",
    "test_coverage": "mean",
    "release_frequency": "mean",
    # Median response time averages across repos; committers is a distinct
    # head-count (summed, flagged approx below).
    "issue_response_time": "mean",
    "first_response": "mean",
}
_AGG_APPROX = {"contributors", "new_contributors", "org_diversity", "committers"}
# Bound on fan-out per request; larger projects are truncated (reported)
# until snapshot caching lands.
_PROJECT_REPO_CAP = 150
_PROJECT_WORKERS = 4


def _metric_numeric(r: metrics_mod.MetricResult) -> float | None:
    """Best-effort headline number from a MetricResult, for aggregation.
    Prefers the structured ``visual`` payload; falls back to parsing the
    display ``value``. None for non-numeric metrics (e.g. a license name)."""
    v = r.visual or {}
    kind = v.get("kind")
    if kind == "stacked_bar":
        nums = [
            s.get("value")
            for s in (v.get("segments") or [])
            if isinstance(s.get("value"), (int, float))
        ]
        return float(sum(nums)) if nums else None
    if kind == "rank_bars":
        nums = [
            i.get("value")
            for i in (v.get("items") or [])
            if isinstance(i.get("value"), (int, float))
        ]
        return float(sum(nums)) if nums else None
    if kind == "donut" and isinstance(v.get("fraction"), (int, float)):
        return float(v["fraction"])
    s = (r.value or "").strip().replace(",", "")
    if not s or s in {"—", "-", "n/a", "N/A"}:
        return None
    if s.endswith("%"):
        try:
            return float(s[:-1]) / 100.0
        except ValueError:
            return None
    m = _re.match(r"-?\d+(?:\.\d+)?", s)
    return float(m.group(0)) if m else None


def _project_or_404(project: str) -> list[str]:
    repos = projects_mod.resolve_project_repos(project)
    if repos is None:
        raise HTTPException(status_code=404, detail=f"unknown project: {project}")
    if not repos:
        raise HTTPException(
            status_code=404, detail=f"project {project!r} has no github repositories"
        )
    return repos


def _compute_repo_specs(full: str, window: int, specs: list) -> dict:
    """Compute ``specs`` for one repo; per-metric failures become ``None``."""
    out: dict[str, Any] = {}
    canonical = f"https://github.com/{full}"
    for spec in specs:
        try:
            out[spec.slug] = spec.compute(full, canonical, window)
        except Exception:  # noqa: BLE001
            log.exception("metric %s failed for %s", spec.slug, full)
            out[spec.slug] = None
    return out


def _aggregate(slug: str, per_repo: list[tuple[str, float | None]]) -> dict[str, Any]:
    """Roll up one metric's per-repo numbers into a labelled aggregate."""
    nums = [n for _, n in per_repo if n is not None]
    rule = _AGG_RULE.get(slug, "sum")
    agg: dict[str, Any] = {
        "rule": rule,
        "n_repos": len(per_repo),
        "n_with_value": len(nums),
        "sum": sum(nums) if nums else None,
        "mean": (sum(nums) / len(nums)) if nums else None,
        "min": min(nums) if nums else None,
        "max": max(nums) if nums else None,
    }
    agg["value"] = agg.get(rule)
    if slug in _AGG_APPROX:
        agg["approx"] = True
        agg["approx_note"] = (
            "summed per-repo distinct counts; someone active in N repos is "
            "counted N times (true dedup needs a project-native query)"
        )
    return agg


def _compute_project(
    window: int, repos: list[str], specs: list
) -> list[tuple[str, dict]]:
    """Compute ``specs`` for every repo in parallel. Returns ``[(full, {slug: result})]``."""

    def _one(full: str) -> tuple[str, dict]:
        return full, _compute_repo_specs(full, window, specs)

    with ThreadPoolExecutor(max_workers=_PROJECT_WORKERS) as ex:
        # Pool workers don't inherit contextvars: carry the caller's failure
        # collectors across so a ``stores.track_failures()`` scope around this
        # call still sees what the workers' store calls swallowed. (Each
        # metric additionally tracks its own compute — see MetricSpec.)
        return list(ex.map(stores.carry_failures(_one), repos))


# In-process TTL cache for the (expensive) per-project compute, keyed by
# (project, window, slugs). The lazy-loading UI re-hits the same project and
# the all-metrics view re-runs on each visit, so repeats return instantly
# within the TTL. A weekly warm job (scripts/chaoss_warm.sh) recomputes every
# project with ?refresh=true, so the default TTL is 8 days — long enough that
# the cache never lapses between weekly refreshes and UI clicks always hit it.
# Tune/disable via ``CHAOSS_PROJECT_CACHE_TTL_S`` (0 = off).
#
# A compute during which any backend failed ("degraded" — some metric came
# back ``unavailable``) must not be pinned for 8 days. It is kept only for
# ``_PROJECT_CACHE_DEGRADED_TTL`` (5 min, memory only, never written to disk):
# long enough that a 150-repo fan-out isn't re-run by every page view while a
# store is down, short enough that the dashboard heals on its own. And it
# never replaces a still-valid healthy entry — a ``?refresh=true`` (the weekly
# warm job) that lands in an outage returns what it computed but leaves the
# good snapshot in place for everyone else.
_PROJECT_CACHE_TTL = float(os.environ.get("CHAOSS_PROJECT_CACHE_TTL_S", "691200"))
_PROJECT_CACHE_DEGRADED_TTL = float(
    os.environ.get("CHAOSS_PROJECT_CACHE_DEGRADED_TTL_S", "300")
)


@dataclass(frozen=True)
class _ProjectEntry:
    ts: float  # wall-clock time the compute started
    computed: Any  # [(full, {slug: MetricResult | None})]
    degraded: bool  # a backend failed during compute


# Wall-clock (not monotonic) so persisted entries keep their age across a
# restart. Bounded LRU; concurrent cold requests for one key compute once.
_PROJECT_CACHE = TTLCache(
    ttl=max(_PROJECT_CACHE_TTL, 0.0), maxsize=256, clock=time.time
)

# Tier 2 — persist each cache entry under the host-mounted /data/hub so the
# cache survives a hub container recreate/redeploy (the in-process dict alone is
# lost on restart). One pickle per key: load the unexpired ones on import,
# write-one on each healthy compute. Best-effort — any pickle error (e.g. after
# a MetricResult schema change) is swallowed and that entry is simply
# recomputed. Override the dir with CHAOSS_PROJECT_CACHE_DIR.
_PROJECT_CACHE_DIR = Path(
    os.environ.get("CHAOSS_PROJECT_CACHE_DIR", "/data/hub/chaoss-cache")
)
_PROJECT_CACHE_LOCK = threading.Lock()


def _project_degraded(computed: list[tuple[str, dict]]) -> bool:
    """True when any metric of any repo came back ``unavailable``."""
    return any(
        getattr(result, "unavailable", False)
        for _, by_slug in computed
        for result in by_slug.values()
    )


def _cache_file(key: tuple) -> Path:
    digest = hashlib.sha1(repr(key).encode("utf-8")).hexdigest()[:16]
    return _PROJECT_CACHE_DIR / f"{digest}.pkl"


def _persist_cache_entry(key: tuple, ts: float, computed: Any) -> None:
    """Write one cache entry to disk atomically (best-effort)."""
    try:
        with _PROJECT_CACHE_LOCK:
            _PROJECT_CACHE_DIR.mkdir(parents=True, exist_ok=True)
            dest = _cache_file(key)
            tmp = dest.with_suffix(".tmp")
            with open(tmp, "wb") as fh:
                pickle.dump({"key": key, "ts": ts, "computed": computed}, fh)
            os.replace(tmp, dest)
    except Exception:  # noqa: BLE001 — persistence must never break a request
        log.exception("chaoss project cache: persist failed for %r", key)


def _load_persisted_cache() -> None:
    """Repopulate the in-memory cache from disk on startup (best-effort).

    Expired entries are skipped — by file mtime first, so a stale snapshot is
    never even unpickled, let alone held in RAM — as are degraded ones (older
    hub versions persisted whatever they computed).
    """
    if _PROJECT_CACHE_TTL <= 0 or not _PROJECT_CACHE_DIR.exists():
        return
    now = time.time()
    loaded = skipped = 0
    for path in _PROJECT_CACHE_DIR.glob("*.pkl"):
        try:
            if path.stat().st_mtime + _PROJECT_CACHE_TTL <= now:
                skipped += 1
                continue
            with open(path, "rb") as fh:
                blob = pickle.load(fh)
            ts = float(blob["ts"])
            remaining = ts + _PROJECT_CACHE_TTL - now
            if remaining <= 0 or _project_degraded(blob["computed"]):
                skipped += 1
                continue
            _PROJECT_CACHE.set(
                tuple(blob["key"]),
                _ProjectEntry(ts, blob["computed"], False),
                ttl=remaining,
            )
            loaded += 1
        except Exception:  # noqa: BLE001 — skip a stale/corrupt entry
            continue
    if loaded or skipped:
        log.info(
            "chaoss project cache: loaded %d persisted entr(ies), skipped %d "
            "expired/degraded",
            loaded,
            skipped,
        )


_load_persisted_cache()


def _compute_project_cached(
    project: str, window: int, repos: list[str], specs: list, *, refresh: bool = False
) -> tuple[list[tuple[str, dict]], str | None]:
    """``_compute_project`` behind a TTL cache (persisted to disk). Returns
    ``(computed, cached_at)`` — ``cached_at`` is the cache timestamp on a hit,
    else ``None``.

    Concurrent cold requests for the same key compute once (single-flight).
    A degraded compute is cached only briefly and never persisted — see
    ``_PROJECT_CACHE_DEGRADED_TTL``.
    """
    if _PROJECT_CACHE_TTL <= 0:
        return _compute_project(window, repos, specs), None
    key = (project, window, tuple(s.slug for s in specs))
    started = time.time()

    def _fill() -> _ProjectEntry:
        ts = time.time()
        computed = _compute_project(window, repos, specs)
        degraded = _project_degraded(computed)
        if degraded:
            log.warning(
                "chaoss project cache: %s (window=%s) computed with unavailable "
                "metrics — keeping it for %.0fs only",
                project,
                window,
                _PROJECT_CACHE_DEGRADED_TTL,
            )
        # Only persist the full dashboard set (the slow, all-metrics request
        # the UI loads). Single-metric drill-downs are cheap to recompute and
        # would otherwise spawn thousands of tiny pkl files (one per
        # project×window×slug).
        elif len(specs) >= len(metrics_mod.REGISTRY):
            _persist_cache_entry(key, ts, computed)
        return _ProjectEntry(ts, computed, degraded)

    def _may_store(entry: _ProjectEntry) -> bool:
        if not entry.degraded:
            return True
        # Never let a degraded result displace a live healthy one.
        current = _PROJECT_CACHE.get(key)
        return current is None or current.degraded

    entry = _PROJECT_CACHE.get_or_compute(
        key,
        _fill,
        cache_if=_may_store,
        ttl=lambda e: _PROJECT_CACHE_DEGRADED_TTL if e.degraded else _PROJECT_CACHE_TTL,
        force=refresh,
    )
    if entry.ts < started:  # served from cache (computed before this call)
        return entry.computed, datetime.fromtimestamp(entry.ts, timezone.utc).isoformat(
            timespec="seconds"
        )
    return entry.computed, None


@router.get(
    "/api/v1/metrics/chaoss/projects", dependencies=[Depends(maybe_require_auth)]
)
def chaoss_api_projects() -> dict[str, Any]:
    """List GrimoireLab projects (projects.json) with their github repo counts."""
    return {"projects": projects_mod.list_projects()}


@router.get("/api/v1/metrics/chaoss/repos", dependencies=[Depends(maybe_require_auth)])
def chaoss_api_repos() -> dict[str, list[str]]:
    """Repos the landing picker should suggest — those in the GrimoireLab git
    index or any project (so the dashboard always has data)."""
    return {"repos": projects_mod.available_repos()}


@router.get(
    "/api/v1/metrics/chaoss/overview", dependencies=[Depends(maybe_require_auth)]
)
def chaoss_api_overview(
    limit: int = Query(25, ge=1, le=100),
    scope: str = Query("all", pattern="^(all|epfl)$"),
) -> dict[str, Any]:
    """Top repos for the landing comparison. ``scope=all`` (default) ranks
    the GrimoireLab-indexed repos by commits; ``scope=epfl`` ranks
    EPFL-owned repos by GitHub stars. Returns a self-describing
    ``{scope, columns, repos}`` so the table renders generically."""
    if scope == "epfl":
        return {
            "scope": "epfl",
            "columns": [
                {"key": "stars", "label": "Stars", "bar": True},
                {"key": "forks", "label": "Forks"},
                {"key": "language", "label": "Language", "text": True},
            ],
            "repos": projects_mod.epfl_top_repos(limit),
        }
    return {
        "scope": "all",
        "columns": [
            {"key": "commits", "label": "Commits", "bar": True},
            {"key": "contributors", "label": "Contributors"},
            {"key": "last_activity", "label": "Last activity", "text": True},
        ],
        "repos": projects_mod.repo_overview(limit),
    }


@router.get(
    "/api/v1/metrics/chaoss/projects/{project}/metrics",
    dependencies=[Depends(maybe_require_auth)],
)
def chaoss_api_project_metrics(
    project: str,
    window: int = Query(DEFAULT_WINDOW_DAYS, ge=7, le=3650),
    category: str | None = Query(None, description="Compute only this topic."),
    refresh: bool = Query(False, description="Bypass the project metric cache."),
) -> dict[str, Any]:
    """Every CHAOSS metric aggregated across a GrimoireLab project's repos."""
    repos = _project_or_404(project)
    truncated = len(repos) > _PROJECT_REPO_CAP
    repos = repos[:_PROJECT_REPO_CAP]
    window = _clamp_window(window)
    specs = metrics_mod.REGISTRY
    if category:
        specs = [m for m in specs if _category(m).lower() == category.lower()]
    computed, cached_at = _compute_project_cached(
        project, window, repos, specs, refresh=refresh
    )
    metrics_out: list[dict[str, Any]] = []
    for spec in specs:
        per_repo = [
            (full, _metric_numeric(by[spec.slug]) if by.get(spec.slug) else None)
            for full, by in computed
        ]
        metrics_out.append(
            {**_spec_to_dict(spec), "aggregate": _aggregate(spec.slug, per_repo)}
        )
    return {
        "project": project,
        "repo_count": len(repos),
        "truncated": truncated,
        "window_days": window,
        "computed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "cached_at": cached_at,
        "metric_count": len(metrics_out),
        "metrics": metrics_out,
    }


@router.get(
    "/api/v1/metrics/chaoss/projects/{project}/metrics/{slug}",
    dependencies=[Depends(maybe_require_auth)],
)
def chaoss_api_project_metric_one(
    project: str,
    slug: str,
    window: int = Query(DEFAULT_WINDOW_DAYS, ge=7, le=3650),
    refresh: bool = Query(False, description="Bypass the project metric cache."),
) -> dict[str, Any]:
    """One CHAOSS metric across a project: aggregate + per-repo breakdown."""
    spec = metrics_mod.spec_for(slug)
    if spec is None:
        raise HTTPException(status_code=404, detail=f"unknown metric: {slug}")
    repos = _project_or_404(project)
    truncated = len(repos) > _PROJECT_REPO_CAP
    repos = repos[:_PROJECT_REPO_CAP]
    window = _clamp_window(window)
    computed, cached_at = _compute_project_cached(
        project, window, repos, [spec], refresh=refresh
    )
    per_repo: list[tuple[str, float | None]] = []
    rows: list[dict[str, Any]] = []
    for full, by in computed:
        res = by.get(slug)
        num = _metric_numeric(res) if res else None
        per_repo.append((full, num))
        rows.append({"repo": full, "value": res.value if res else "—", "numeric": num})
    rows.sort(key=lambda r: (r["numeric"] is None, -(r["numeric"] or 0)))
    return {
        "project": project,
        **_spec_to_dict(spec),
        "window_days": window,
        "repo_count": len(repos),
        "truncated": truncated,
        "computed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "cached_at": cached_at,
        "aggregate": _aggregate(slug, per_repo),
        "repositories": rows,
    }


@router.get(
    "/api/v1/metrics/chaoss/projects/{project}/repositories",
    dependencies=[Depends(maybe_require_auth)],
)
def chaoss_api_project_repositories(
    project: str,
    slug: str | None = Query(None, description="One metric (default: all)."),
    window: int = Query(DEFAULT_WINDOW_DAYS, ge=7, le=3650),
    category: str | None = Query(None),
    refresh: bool = Query(False, description="Bypass the project metric cache."),
) -> dict[str, Any]:
    """Per-repo metric matrix for a project — for ranking / comparison."""
    repos = _project_or_404(project)
    truncated = len(repos) > _PROJECT_REPO_CAP
    repos = repos[:_PROJECT_REPO_CAP]
    window = _clamp_window(window)
    if slug:
        spec = metrics_mod.spec_for(slug)
        if spec is None:
            raise HTTPException(status_code=404, detail=f"unknown metric: {slug}")
        specs = [spec]
    else:
        specs = metrics_mod.REGISTRY
        if category:
            specs = [m for m in specs if _category(m).lower() == category.lower()]
    computed, cached_at = _compute_project_cached(
        project, window, repos, specs, refresh=refresh
    )
    rows = [
        {
            "repo": full,
            "metrics": [
                {
                    "slug": spec.slug,
                    "value": by[spec.slug].value if by.get(spec.slug) else "—",
                    "numeric": _metric_numeric(by[spec.slug])
                    if by.get(spec.slug)
                    else None,
                }
                for spec in specs
            ],
        }
        for full, by in computed
    ]
    return {
        "project": project,
        "repo_count": len(repos),
        "truncated": truncated,
        "window_days": window,
        "computed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "cached_at": cached_at,
        "metrics": [_spec_to_dict(s) for s in specs],
        "repositories": rows,
    }
