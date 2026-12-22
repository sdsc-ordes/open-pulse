"""Project-level roll-up of per-repository CHAOSS metric results.

A project is a set of repositories; the project page shows one number per
metric. How that number is derived depends on what the per-repo value *is*:
counts add up, ratios must be pooled over their denominators, medians cannot
be summed, booleans become a share of repositories. Every ``MetricSpec``
therefore declares it explicitly:

* ``agg`` — the roll-up rule (one of :data:`AGG_RULES`);
* ``agg_numeric`` — which named extractor (:data:`EXTRACTORS`) turns a
  ``MetricResult`` into the per-repo number;
* ``value_kind`` / ``agg_unit`` / ``agg_label`` — what the number means, how
  to print it, and the wording shown next to the project value.

Nothing here guesses from ``MetricResult.visual``: the chart payload is a
rendering hint and is not always the same quantity as the headline (a count
can sit next to a ratio donut).

This module is deliberately free of FastAPI / store imports and duck-types
the result objects, so it is unit-testable on its own.
"""

from __future__ import annotations

import math
import re
import statistics
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

AGG_RULES: tuple[str, ...] = (
    "sum",
    "mean",
    "median",
    "weighted_ratio",
    "share_true",
    "max",
    "distinct",
    "sum_distinct",
    "none",
)
VALUE_KINDS: tuple[str, ...] = (
    "count",
    "distinct_count",
    "ratio",
    "duration",
    "score",
    "boolean",
    "text",
)
# Display units understood by :func:`format_value`.
UNITS: tuple[str, ...] = ("count", "ratio", "h", "d", "score", "per_year")

_DOUBLE_COUNT_NOTE = "people active in several repositories are counted more than once"
_NO_VALUE = {"", "—", "-", "–", "n/a", "N/A"}
_NUM_RE = re.compile(r"[+-]?\d+(?:\.\d+)?")
_N_OF_M_RE = re.compile(r"(\d[\d,]*)\s+(?:[a-z-]+\s+)?of\s+(\d[\d,]*)")
_FRACTION_RE = re.compile(r"\s*(\d+)\s*/\s*(\d+)\s*$")


@dataclass(frozen=True)
class RepoNumber:
    """The per-repository number a metric contributes to the roll-up.

    ``value`` is the scalar (a ratio is 0..1, a boolean is 1.0 / 0.0).
    ``num`` / ``den`` carry a ratio's numerator and denominator when the
    result exposes them, so ratios can be pooled instead of averaged.
    ``items`` carries the member set for ``distinct`` roll-ups.
    ``weights`` carries ``(member, number)`` pairs for ``sum_distinct``
    roll-ups, which add each member's number once however many
    repositories list it.
    """

    value: float | None
    num: float | None = None
    den: float | None = None
    items: frozenset[str] | None = None
    weights: tuple[tuple[str, float], ...] | None = None


_EMPTY = RepoNumber(None)


def is_unavailable(result: Any) -> bool:
    """True when a repo's result must not contribute: the compute crashed
    (``None``) or the result is flagged as a backend failure.

    Written with ``getattr`` so it works on results (including pickled cache
    entries) that predate the ``unavailable`` / ``error`` marker.
    """
    if result is None:
        return True
    return bool(getattr(result, "unavailable", False) or getattr(result, "error", None))


def parse_number(text: Any) -> float | None:
    """Leading number of a display string: ``"1,234"`` → 1234, ``"+0.25"`` →
    0.25, ``"3.5 d"`` → 3.5, ``"62%"`` → 0.62. ``None`` when there is none."""
    if isinstance(text, bool):
        return None
    if isinstance(text, (int, float)):
        return float(text) if math.isfinite(text) else None
    s = str(text or "").strip().replace(",", "").replace("−", "-")
    if s in _NO_VALUE:
        return None
    m = _NUM_RE.match(s)
    if not m:
        return None
    n = float(m.group(0))
    return n / 100.0 if s[m.end() :].lstrip().startswith("%") else n


def _x_value(r: Any) -> RepoNumber:
    """The headline ``value`` as a number (percentages become 0..1)."""
    return RepoNumber(parse_number(r.value))


def _x_ratio_of(r: Any) -> RepoNumber:
    """A percentage headline whose ``secondary`` reads "N … of M …".

    The counts are only trusted when they reproduce the headline percentage
    (which is rounded to a whole percent); otherwise the repo contributes its
    ratio without counts and the roll-up falls back to an unweighted median.
    """
    ratio = parse_number(r.value)
    if ratio is None:
        return _EMPTY
    m = _N_OF_M_RE.search(str(r.secondary or ""))
    if m:
        num = float(m.group(1).replace(",", ""))
        den = float(m.group(2).replace(",", ""))
        if den > 0 and num <= den and abs(num / den - ratio) <= 0.0051:
            return RepoNumber(num / den, num, den)
    return RepoNumber(ratio)


def _x_fraction(r: Any) -> RepoNumber:
    """An ``"n/total"`` headline (e.g. ``"3/4"`` signals present)."""
    m = _FRACTION_RE.match(str(r.value or ""))
    if not m or int(m.group(2)) == 0:
        return _EMPTY
    num, den = float(m.group(1)), float(m.group(2))
    return RepoNumber(num / den, num, den)


def _x_flag(r: Any) -> RepoNumber:
    """A yes/no headline: ``"✗"`` is no, ``"—"`` is unknown, anything else
    (``"✓"``, an SPDX id) is yes."""
    s = str(r.value or "").strip()
    if s in _NO_VALUE:
        return _EMPTY
    return RepoNumber(0.0 if s in {"✗", "✘", "no", "false"} else 1.0)


def _x_stars(r: Any) -> RepoNumber:
    """Project Popularity headlines stars, falling back to dependents or
    forks. Only the stars headline is comparable across repositories."""
    if str(r.label or "").strip() != "stars":
        return _EMPTY
    return RepoNumber(parse_number(r.value))


def _x_release_rate(r: Any) -> RepoNumber:
    """Release Frequency headlines releases/year, or a bare release count
    when the cadence is not computable yet. Only the rate is comparable."""
    label = str(r.label or "").strip()
    if label == "releases / year":
        return RepoNumber(parse_number(r.value))
    if label == "no releases":
        return RepoNumber(0.0)
    return _EMPTY


def _x_pills(r: Any) -> RepoNumber:
    """A count of named things listed in ``visual.pills`` (languages)."""
    n = parse_number(r.value)
    if n is None:
        return _EMPTY
    pills = (r.visual or {}).get("pills") if isinstance(r.visual, dict) else None
    items = (
        frozenset(str(p).strip().lower() for p in pills if str(p).strip())
        if isinstance(pills, (list, tuple))
        else None
    )
    return RepoNumber(n, items=items)


def _x_paper_counts(r: Any) -> RepoNumber:
    """Per-paper counts listed as examples (``detail`` is the paper IRI,
    ``count`` its count), so a paper two repositories share counts once."""
    n = parse_number(r.value)
    if n is None:
        return _EMPTY
    weights: list[tuple[str, float]] = []
    for ex in getattr(r, "examples", None) or []:
        if not isinstance(ex, dict):
            continue
        key = str(ex.get("detail") or "").strip().lower()
        count = parse_number(ex.get("count"))
        if key and count is not None:
            weights.append((key, count))
    return RepoNumber(n, weights=tuple(weights) if weights else None)


def _x_none(r: Any) -> RepoNumber:
    return _EMPTY


EXTRACTORS: dict[str, Callable[[Any], RepoNumber]] = {
    "value": _x_value,
    "ratio_of": _x_ratio_of,
    "fraction": _x_fraction,
    "flag": _x_flag,
    "stars": _x_stars,
    "release_rate": _x_release_rate,
    "pills": _x_pills,
    "paper_counts": _x_paper_counts,
    "none": _x_none,
}


def repo_number(spec: Any, result: Any) -> RepoNumber:
    """Per-repo number for ``spec`` from one ``MetricResult``. Unavailable
    results, undeclared metrics and non-finite numbers yield an empty one."""
    if is_unavailable(result) or not getattr(spec, "agg", None):
        return _EMPTY
    extractor = EXTRACTORS.get(getattr(spec, "agg_numeric", "value") or "value")
    if extractor is None:
        return _EMPTY
    try:
        rn = extractor(result)
    except Exception:  # noqa: BLE001 — a malformed result is "no value"
        return _EMPTY
    if rn.value is None or not math.isfinite(rn.value):
        return _EMPTY
    return rn


def format_value(value: float | None, unit: str, *, exact: bool = True) -> str:
    """Human display of an aggregate. ``exact`` is False for means of counts,
    which keep one decimal."""
    if value is None:
        return "—"
    if unit == "ratio":
        return f"{value * 100:.1f}".rstrip("0").rstrip(".") + "%"
    if unit in ("h", "d"):
        return f"{value:.1f} {unit}"
    if unit == "score":
        return f"{value:+.2f}"
    if unit == "per_year":
        return f"{value:.1f} / yr"
    if exact and float(value).is_integer():
        return f"{int(value):,}"
    return f"{value:,.1f}"


def _default_label(rule: str, kind: str) -> str:
    if rule == "sum":
        if kind == "distinct_count":
            return f"sum across repositories ({_DOUBLE_COUNT_NOTE})"
        return "sum across repositories"
    if rule == "mean":
        return "mean of repository values"
    if rule == "median":
        return {
            "duration": "median of repository medians",
            "score": "median of repository scores",
            "ratio": "median of repository percentages",
        }.get(kind, "median of repository values")
    if rule == "weighted_ratio":
        return "pooled across repositories (Σ numerator ÷ Σ denominator)"
    if rule == "share_true":
        return "share of repositories"
    if rule == "max":
        return "maximum across repositories"
    if rule == "distinct":
        return "distinct values across repositories"
    if rule == "sum_distinct":
        return "sum over distinct items (an item several repositories list counts once)"
    return "no project-level number — see per-repository values"


def aggregate(spec: Any, results: Iterable[Any]) -> dict[str, Any]:
    """Roll up one metric's per-repo ``MetricResult``s (``None`` = compute
    crashed) into a labelled project-level aggregate.

    Repos whose result is unavailable or carries no number are excluded from
    the aggregate and reported through ``repos_counted`` / ``repos_total``.
    A metric that declares no rule gets ``none`` — no number is better than
    a wrong one.
    """
    results = list(results)
    declared = getattr(spec, "agg", None)
    rule = declared if declared in AGG_RULES else "none"
    kind = getattr(spec, "value_kind", "") or "count"
    unit = getattr(spec, "agg_unit", "") or "count"
    label = getattr(spec, "agg_label", "") or _default_label(rule, kind)

    numbers = [repo_number(spec, r) for r in results]
    counted = [n for n in numbers if n.value is not None]
    if rule == "distinct":
        counted = [n for n in counted if n.items is not None]
    if rule == "sum_distinct":
        counted = [n for n in counted if n.weights is not None]
    if rule == "none":
        counted = []
    vals = [n.value for n in counted]

    applied = rule
    value: float | None = None
    display: str | None = None
    extra: dict[str, Any] = {}
    if not vals:
        value = None
    elif rule == "sum":
        value = sum(vals)
    elif rule == "mean":
        value = sum(vals) / len(vals)
    elif rule == "median":
        value = statistics.median(vals)
    elif rule == "max":
        value = max(vals)
    elif rule == "weighted_ratio":
        if all(n.num is not None and n.den for n in counted):
            num = sum(n.num for n in counted)
            den = sum(n.den for n in counted)
            value = num / den
            extra = {"numerator": num, "denominator": den}
        else:
            # A sum (or a plain mean dominated by tiny repos) would mislead;
            # without counts the honest statistic is the median repo ratio.
            applied = "median"
            value = statistics.median(vals)
            label = (
                "median of repository ratios (unweighted — counts not "
                "available for every repository)"
            )
    elif rule == "share_true":
        true_count = sum(1 for v in vals if v)
        value = true_count / len(vals)
        display = f"{true_count} of {len(vals)} repos"
        extra = {"true_count": true_count}
    elif rule == "distinct":
        union: set[str] = set()
        for n in counted:
            union |= n.items or frozenset()
        value = float(len(union))
    elif rule == "sum_distinct":
        # Canonical holds one count per paper, so repositories sharing it
        # report the same number; the max only guards against results
        # cached on either side of a re-unification.
        per_item: dict[str, float] = {}
        for n in counted:
            for key, number in n.weights or ():
                per_item[key] = max(number, per_item.get(key, number))
        value = sum(per_item.values())
        extra = {"distinct_items": len(per_item)}

    if display is None:
        display = format_value(value, unit, exact=applied != "mean")

    agg: dict[str, Any] = {
        # Existing keys (kept for API compatibility).
        "rule": rule,
        "n_repos": len(results),
        "n_with_value": len(vals),
        "sum": sum(vals) if vals and applied == "sum" else None,
        "mean": (sum(vals) / len(vals)) if vals else None,
        "min": min(vals) if vals else None,
        "max": max(vals) if vals else None,
        "value": value,
        # Added: what was actually applied and how to read it.
        "aggregation": applied,
        "label": label,
        "display": display,
        "unit": unit,
        "value_kind": kind,
        "median": statistics.median(vals) if vals else None,
        "repos_counted": len(vals),
        "repos_total": len(results),
        "repos_unavailable": sum(1 for r in results if is_unavailable(r)),
        **extra,
    }
    if rule == "sum" and kind == "distinct_count":
        agg["approx"] = True
        agg["approx_note"] = label
    return agg
