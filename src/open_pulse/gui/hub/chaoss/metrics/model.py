"""Result / spec types shared by every CHAOSS metric, plus the repo-slug
validation that guards each ``compute``."""

from __future__ import annotations

import functools
import logging
import re
from dataclasses import dataclass, field, replace
from typing import Any, Callable

from ...knowledge import stores

log = logging.getLogger(__package__)


# ── Data structures ──────────────────────────────────────────────────────


@dataclass
class QueryTrace:
    """One transparent record of how a metric reached its number.

    ``query`` carries the literal text. ``engine`` is the value the
    ``/databases`` console understands (``cypher`` / ``sparql`` /
    ``opensearch``) so the page can ship users straight there with a
    pre-filled editor. ``mode`` only applies to OpenSearch (``sql`` or
    ``dsl``), and so does ``index``: the index expression the request was
    sent to (``git_*_enriched``). ``query`` is the request *body*, which does
    not say where it went — the reproduce recipes need both.
    """

    store: str
    engine: str
    title: str
    query: str
    result_summary: str
    mode: str | None = None
    error: str | None = None
    index: str | None = None


@dataclass
class MetricResult:
    slug: str
    value: str
    label: str
    secondary: str | None
    queries: list[QueryTrace]
    notes: str
    series: list[dict[str, Any]] = field(default_factory=list)
    # Human-readable unit for the series — shown in the sparkline
    # hover chip after the count. Defaults to "events" but every
    # series-emitting metric overrides it.
    series_unit: str = "events"
    examples: list[dict[str, str]] = field(default_factory=list)
    # One-line explanation of how the queries combine into the
    # headline number — rendered at the bottom of the trace expander
    # under "How values combine". Markdown-flavour (backticks +
    # **bold** + *italic*) gets parsed by the ``md`` Jinja filter.
    unification: str = ""
    # Optional typed visualisation hint. Shape is one of:
    #   {"kind": "donut",       "fraction": 0.0..1.0, "tone": "good|warn|info|danger"}
    #   {"kind": "stacked_bar", "segments": [{"label": str, "value": int, "tone": str}, …]}
    #   {"kind": "rank_bars",   "items": [{"label": str, "value": int, "share": 0..1}, …]}
    # ``tone`` maps to a CSS variable in app.css so light/dark themes stay consistent.
    visual: dict[str, Any] | None = None
    # Severity hint for the headline value (good / warn / info / danger).
    # When set, the template colours the big number accordingly.
    headline_tone: str | None = None
    # Optional language-keyed reproducibility scripts (``python`` /
    # ``bash`` / ``js``). When present, the unification footer
    # renders them as tabs so a visitor can copy a runnable script
    # that fetches every trace and applies the unification end-to-end.
    recipes: dict[str, str] | None = None
    # Set (by the ``MetricSpec.compute`` wrapper, never by a metric itself)
    # when a backend the metric queried failed while it was computing. The
    # stores swallow such errors and hand back an empty result, so without
    # this the metric would report a confident "0" / "none declared" for what
    # is really "we couldn't ask". An unavailable result carries ``value="—"``
    # and no ``visual`` / ``series``; ``error`` is a short user-safe reason
    # ("data source unavailable: sparql timeout"). Consumers must not treat it
    # as a measurement — and must not cache it.
    unavailable: bool = False
    error: str | None = None


UNAVAILABLE_VALUE = "—"
UNAVAILABLE_LABEL = "data source unavailable"


def mark_unavailable(result: MetricResult, failures: stores.FailureLog) -> MetricResult:
    """``result`` with its headline replaced by a neutral "unavailable" state.

    The query traces, notes and recipes are kept (they explain what was being
    asked); everything that would read as a measurement — value, tone, donut,
    sparkline, examples — is dropped. Each trace against a failing backend
    that didn't already carry an error gets one, so the trace list shows which
    step broke.
    """
    reason = failures.summary()
    # Trace ``store`` is the display name ("SPARQL"); backends are lowercase.
    by_backend = {f.backend: f.reason for f in reversed(failures.snapshot())}
    queries = [
        replace(q, error=f"{q.store} {by_backend[q.store.lower()]}")
        if q.store.lower() in by_backend and not q.error
        else q
        for q in result.queries
    ]
    return replace(
        result,
        value=UNAVAILABLE_VALUE,
        label=UNAVAILABLE_LABEL,
        secondary=f"{reason} — not a measured zero; retry shortly",
        queries=queries,
        series=[],
        examples=[],
        visual=None,
        headline_tone=None,
        unavailable=True,
        error=f"{UNAVAILABLE_LABEL}: {reason}",
    )


def _no_data(
    slug: str,
    label: str,
    queries: list[QueryTrace],
    *,
    notes: str,
    unification: str = "",
    value: str = "—",
) -> MetricResult:
    """The result for "nothing to measure": a bare headline (``—`` unless the
    metric has a meaningful zero), the traces of what was asked, and no
    secondary line, series, visual or recipes."""
    return MetricResult(
        slug=slug,
        value=value,
        label=label,
        secondary=None,
        queries=queries,
        notes=notes,
        unification=unification,
    )


# ── Display wording ──────────────────────────────────────────────────────


def _plural(n: int, singular: str, plural: str | None = None) -> str:
    """``n`` with its noun in the right number: ``"1 commit"``, ``"0
    commits"``, ``"3 commits"``. ``plural`` only for nouns that do not just
    take an ``s`` (``"dependency"``, ``"dependencies"``)."""
    return f"{n} {singular if n == 1 else (plural or singular + 's')}"


def _lower_first_word(text: str) -> str:
    """``text`` ready to continue a sentence: a capitalised first word is
    lowercased, everything else is left alone. ``str.lower()`` on the whole
    label would also flatten acronyms ("Merged PRs" → "merged prs")."""
    head, sep, rest = text.partition(" ")
    return (head.lower() if head.istitle() else head) + sep + rest


@dataclass
class MetricSpec:
    """Static description of a CHAOSS metric this hub implements."""

    slug: str
    name: str
    category: str  # "Popularity" / "Community" / "FAIR-quality"
    chaoss_level: str  # "Level 0 – Must-have" / etc.
    chaoss_url: str
    question: str
    description: str
    is_time_based: bool
    compute: Callable[[str, str, int], MetricResult]
    # ── Project roll-up declaration (see ``chaoss/rollup.py``) ──────────
    # How per-repo results combine into the project-level number. Every
    # registered metric must set ``agg`` explicitly (enforced by
    # tests/test_chaoss_rollup.py); an undeclared metric rolls up to
    # nothing rather than to a wrong sum.
    #   agg         one of rollup.AGG_RULES: sum | mean | median |
    #               weighted_ratio | share_true | max | distinct | none
    #   agg_numeric named extractor (rollup.EXTRACTORS) giving the per-repo
    #               number from a MetricResult
    #   value_kind  what the per-repo value is (rollup.VALUE_KINDS)
    #   agg_unit    display unit of the aggregate (rollup.UNITS)
    #   agg_label   wording shown beside the project value; empty = the
    #               rule's default wording
    agg: str | None = None
    agg_numeric: str = "value"
    value_kind: str = "count"
    agg_unit: str = "count"
    agg_label: str = ""

    def __post_init__(self) -> None:
        # Single choke point for every caller (HTML card, JSON API, hub
        # panel, AI tool): refuse a repo slug that isn't a plain
        # ``owner/repo`` before any metric builds a query from it.
        inner = self.compute

        @functools.wraps(inner)
        def _guarded(full: str, canonical_url: str, window_days: int) -> MetricResult:
            if not is_valid_repo_full(full):
                raise ValueError(f"invalid repository: {str(full)[:120]!r}")
            # The stores never raise — they return an empty result and report
            # the swallowed error here. Any failure during this compute means
            # the number below was built on missing data.
            with stores.track_failures() as failures:
                result = inner(full, canonical_url, window_days)
            if failures and isinstance(result, MetricResult):
                log.warning(
                    "metric %s for %s unavailable: %s",
                    self.slug,
                    full,
                    failures.summary(),
                )
                return mark_unavailable(result, failures)
            return result

        self.compute = _guarded


# ── Input validation / safe query building ───────────────────────────────

# One GitHub owner or repository name. Everything a metric interpolates
# into Cypher / SPARQL / SQL trace text derives from two of these.
_REPO_PART_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


def is_valid_repo_part(value: Any) -> bool:
    """True for a plain GitHub owner / repo name (``[A-Za-z0-9_.-]+``)."""
    return (
        isinstance(value, str)
        and value not in (".", "..")
        and bool(_REPO_PART_RE.match(value))
    )


def is_valid_repo_full(full: Any) -> bool:
    """True for exactly ``owner/repo`` with both halves valid."""
    if not isinstance(full, str) or full.count("/") != 1:
        return False
    owner, _, repo = full.partition("/")
    return is_valid_repo_part(owner) and is_valid_repo_part(repo)
