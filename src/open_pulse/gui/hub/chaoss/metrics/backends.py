"""Query-side helpers shared by the metric bodies: safe Cypher execution,
window / date helpers, the git ``origin`` filter, exact per-author
pagination, the response-time aggregations and the ``github_repos`` index
/ README-card readers."""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from ...knowledge import opensearch as os_mod, stores
from ...knowledge.stores import _to_gh_url
from .model import is_valid_repo_full

log = logging.getLogger(__package__)


# ── Safe Cypher execution ────────────────────────────────────────────────


def _cypher_str(value: str) -> str:
    """``value`` as a single-quoted Cypher string literal — only used for
    the human-readable trace text; execution goes through ``$repo``."""
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _neo4j_repo_run(cypher: str, full: str) -> list[dict[str, Any]]:
    """Run a per-repo Cypher trace query with the repo bound as ``$repo``.

    ``cypher`` is the display text (repo URL inlined as a literal so the
    trace stays copy-pasteable); the literal is swapped for a parameter
    before execution so the value never reaches Neo4j as query text.
    """
    if not is_valid_repo_full(full):
        raise ValueError(f"invalid repository: {str(full)[:120]!r}")
    repo_url = _to_gh_url(full)
    literal = _cypher_str(repo_url)
    if literal not in cypher:
        raise ValueError("repo literal missing from Cypher text")
    return stores.neo4j_run(cypher.replace(literal, "$repo"), {"repo": repo_url})


# ── Window / date helpers ────────────────────────────────────────────────


def _now_minus_days(days: int) -> datetime:
    """The cutoff that bounds windowed metrics. ``days`` is the
    requested window length; we hand back an aware UTC datetime.
    """
    return datetime.now(timezone.utc) - timedelta(days=days)


def _iso(dt: datetime) -> str:
    """ISO-8601 cutoff string with explicit UTC offset — both Oxigraph
    and OpenSearch accept this form.
    """
    return dt.replace(microsecond=0).isoformat()


def window_label(days: int) -> str:
    """Human label for a window length: years once it's at least a year
    (``365 → "1 year"``, ``3650 → "10 years"``), otherwise days. Used for
    metric-card labels and the window selector so a 3650-day window reads
    "10 years" instead of a wall of days.
    """
    try:
        days = int(days)
    except (TypeError, ValueError):
        return f"{days} days"
    if days >= 365:
        years = days / 365
        whole = round(years)
        text = f"{whole}" if abs(years - whole) < 0.05 else f"{years:.1f}"
        return f"{text} year" + ("s" if text != "1" else "")
    return f"{days} days"


def _xsd_datetime(dt: datetime) -> str:
    """SPARQL literal for a date filter (``"..."^^xsd:dateTime``)."""
    return f'"{_iso(dt)}"^^xsd:dateTime'


# ── OpenSearch request / response shapes ─────────────────────────────────


def _since(field: str, cutoff_iso: str) -> dict[str, Any]:
    """Range clause keeping documents whose ``field`` is at or after the
    window start."""
    return {"range": {field: {"gte": cutoff_iso}}}


def _github_query(origin: str, *clauses: dict[str, Any]) -> dict[str, Any]:
    """Query selecting one repo's documents in the GitHub issue / pull-request
    indices (``origin`` is the plain repository URL there — no ``.git``
    variant, unlike the git index), narrowed by ``clauses``."""
    return {"bool": {"must": [{"term": {"origin": origin}}, *clauses]}}


def _monthly_histogram(
    field: str, aggs: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Calendar-month ``date_histogram`` on ``field`` (empty months kept, so
    a sparkline shows the gaps), with optional per-month sub-aggregations."""
    out: dict[str, Any] = {
        "date_histogram": {
            "field": field,
            "calendar_interval": "month",
            "min_doc_count": 0,
        }
    }
    if aggs is not None:
        out["aggs"] = aggs
    return out


def _hits_total(raw: dict[str, Any]) -> int:
    """``hits.total.value`` of a search response (0 when absent)."""
    return int(((raw.get("hits") or {}).get("total") or {}).get("value") or 0)


def _doc_count(aggs: dict[str, Any], name: str) -> int:
    """``doc_count`` of the single-bucket (``filter``) aggregation ``name``."""
    return int((aggs.get(name) or {}).get("doc_count") or 0)


def _agg_value(aggs: dict[str, Any], name: str) -> int:
    """Integer ``value`` of the single-value (``cardinality`` / ``sum``)
    aggregation ``name``; also reads a sub-aggregation off a bucket."""
    return int((aggs.get(name) or {}).get("value") or 0)


def _bucket_docs(bucket: dict[str, Any]) -> int:
    """``doc_count`` of one histogram / terms bucket."""
    return int(bucket.get("doc_count") or 0)


def _percentile(aggs: dict[str, Any], name: str, key: str) -> float | None:
    """One value of the ``percentiles`` aggregation ``name`` (``key`` as
    OpenSearch spells it, e.g. ``"50.0"``); ``None`` when there is none."""
    value = ((aggs.get(name) or {}).get("values") or {}).get(key)
    return float(value) if value is not None else None


def _percentiles_text(p50: float | None, p90: float | None, unit: str) -> str | None:
    """Trace-summary wording for a P50 / P90 pair: both values, or the one
    there is plus which one is missing. ``None`` only when neither exists —
    a summary must not say "no percentile" beside a P50 headline."""
    if p50 is None and p90 is None:
        return None
    return " · ".join(
        f"{name} {value:.1f} {unit}" if value is not None else f"no {name}"
        for name, value in (("P50", p50), ("P90", p90))
    )


def _month_label(ts_ms: int) -> str:
    """``YYYY-MM`` (UTC) for a histogram bucket key in epoch milliseconds."""
    return datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).date().isoformat()[:7]


def _monthly_series(
    aggs: dict[str, Any], value_of: Callable[[dict[str, Any]], int]
) -> list[dict[str, Any]]:
    """Sparkline points ``{"date": "YYYY-MM", "value": n}`` — one per bucket
    of the ``by_month`` histogram, ``value_of(bucket)`` giving the number."""
    return [
        {"date": _month_label(int(b.get("key") or 0)), "value": value_of(b)}
        for b in (aggs.get("by_month") or {}).get("buckets", [])
    ]


# ── OpenSearch helpers: git origin forms + exact per-author buckets ──────

_GIT_INDEX = "git_*_enriched"
_GIT_SEARCH_PATH = f"/{_GIT_INDEX}/_search"

# How long a resolved origin form is remembered. A repo page computes
# dozens of metrics in one go; they should share one probe.
_ORIGIN_FORMS_TTL_S = 300.0
_origin_forms_cache: dict[str, tuple[float, list[str]]] = {}


def _git_origin_forms(full: str) -> list[str]:
    """The ``origin`` value(s) the git index holds for ``owner/repo``.

    GrimoireLab's git backend indexes the clone URL verbatim, so a repo
    lives under ``https://github.com/owner/repo`` *or* the same URL with
    a ``.git`` suffix, depending on how it was written in projects.json
    (the UI strips the suffix). Both forms are returned so a query
    matches either.

    Some repos are indexed under **both** forms — the same commits
    twice. Matching both there would double every commit count, so a
    cheap probe picks the form with more documents (the fuller copy;
    the suffix-less one on a tie) and only that form is returned.
    """
    base = f"https://github.com/{full}"
    both = [base, base + ".git"]
    now = datetime.now(timezone.utc).timestamp()
    cached = _origin_forms_cache.get(full)
    if cached is not None and cached[0] > now:
        return list(cached[1])
    probe = {
        "size": 0,
        "query": {"terms": {"origin": both}},
        "aggs": {"forms": {"terms": {"field": "origin", "size": 2}}},
    }
    raw = os_mod._post(_GIT_SEARCH_PATH, probe)
    if raw is None:
        # Unreachable — don't cache; the metric's own query reports it.
        return both
    counts = {
        b.get("key"): int(b.get("doc_count") or 0)
        for b in (raw.get("aggregations") or {}).get("forms", {}).get("buckets", [])
    }
    forms = both
    if all(counts.get(f) for f in both):
        forms = [max(both, key=lambda f: counts[f])]
    if len(_origin_forms_cache) > 20_000:
        _origin_forms_cache.clear()
    _origin_forms_cache[full] = (now + _ORIGIN_FORMS_TTL_S, forms)
    return list(forms)


def _origin_filter(full: str) -> dict[str, Any]:
    """Query clause selecting one repo's commits in ``git_*_enriched``,
    whichever ``origin`` form (with / without ``.git``) it was indexed
    under. See :func:`_git_origin_forms`.
    """
    return {"terms": {"origin": _git_origin_forms(full)}}


def _git_window_query(full: str, cutoff_iso: str) -> dict[str, Any]:
    """Query selecting one repo's commits since the window start — the
    filter every windowed git metric shares."""
    return {
        "bool": {
            "must": [
                _origin_filter(full),
                _since("grimoire_creation_date", cutoff_iso),
            ]
        }
    }


# Per-author metrics page through a ``composite`` aggregation instead of
# a size-capped ``terms`` agg: the long tail of low-commit authors is
# exactly what "new" / "occasional" / "inactive" measure, and a terms
# agg drops that tail first.
_AUTHOR_PAGE_SIZE = 5000
_AUTHOR_BUCKET_CAP = 200_000


def _author_page_body(
    query: dict[str, Any], *, first: bool = False, last: bool = False
) -> dict[str, Any]:
    """First-page request for the per-author composite aggregation.

    One bucket per ``(author_uuid, author_name)`` pair. ``author_uuid``
    is the SortingHat identity the ``contributors`` metric counts, so
    alias rows are merged per uuid client-side; ``missing_bucket`` keeps
    commits without a uuid, which then fall back to ``author_name``.
    """
    composite: dict[str, Any] = {
        "composite": {
            "size": _AUTHOR_PAGE_SIZE,
            "sources": [
                {"uuid": {"terms": {"field": "author_uuid", "missing_bucket": True}}},
                {"name": {"terms": {"field": "author_name", "missing_bucket": True}}},
            ],
        }
    }
    sub: dict[str, Any] = {}
    if first:
        sub["first"] = {"min": {"field": "grimoire_creation_date"}}
    if last:
        sub["last"] = {"max": {"field": "grimoire_creation_date"}}
    if sub:
        composite["aggs"] = sub
    return {
        "size": 0,
        "track_total_hits": True,
        "query": query,
        "aggs": {"by_author": composite},
    }


def _collect_authors(body: dict[str, Any]) -> dict[str, Any] | None:
    """Run ``body`` (from :func:`_author_page_body`) and follow
    ``after_key`` until every page is read.

    Returns ``None`` when any page fails — a partial list would be a
    silent truncation. Otherwise a dict with:

    * ``authors`` — one entry per person, most commits first:
      ``{"key", "label", "doc_count", "first", "last"}`` (dates in epoch
      ms or ``None``);
    * ``total_commits`` — the true hit count of the query;
    * ``pages`` — number of requests made;
    * ``truncated`` — ``True`` only if :data:`_AUTHOR_BUCKET_CAP` buckets
      were read and more remained.
    """
    page_body = json.loads(json.dumps(body))  # private copy; ``after`` mutates
    rows: list[dict[str, Any]] = []
    total_commits: int | None = None
    pages = 0
    truncated = False
    while True:
        raw = os_mod._post(_GIT_SEARCH_PATH, page_body)
        if raw is None:
            return None
        pages += 1
        if total_commits is None:
            hits_total = (raw.get("hits") or {}).get("total")
            if isinstance(hits_total, dict) and hits_total.get("value") is not None:
                total_commits = int(hits_total["value"])
        agg = (raw.get("aggregations") or {}).get("by_author") or {}
        page = agg.get("buckets") or []
        rows.extend(page)
        after = agg.get("after_key")
        if len(page) < _AUTHOR_PAGE_SIZE or not after:
            break
        if len(rows) >= _AUTHOR_BUCKET_CAP:
            truncated = True
            break
        page_body["aggs"]["by_author"]["composite"]["after"] = after

    people: dict[str, dict[str, Any]] = {}
    for b in rows:
        key_obj = b.get("key") or {}
        name = key_obj.get("name") or ""
        key = key_obj.get("uuid") or f"name:{name}"
        cnt = int(b.get("doc_count") or 0)
        p = people.get(key)
        if p is None:
            p = people[key] = {
                "key": key,
                "label": name,
                "doc_count": 0,
                "first": None,
                "last": None,
                "_label_count": -1,
            }
        p["doc_count"] += cnt
        if name and cnt > p["_label_count"]:
            # Show the alias the person commits under most often.
            p["label"], p["_label_count"] = name, cnt
        first = (b.get("first") or {}).get("value")
        last = (b.get("last") or {}).get("value")
        if first is not None and (p["first"] is None or first < p["first"]):
            p["first"] = first
        if last is not None and (p["last"] is None or last > p["last"]):
            p["last"] = last
    authors = sorted(people.values(), key=lambda p: (-p["doc_count"], p["label"]))
    for p in authors:
        del p["_label_count"]
    if total_commits is None:
        # No hit total in the response → the bucket sum is the best we
        # have (and it is exact when the pagination ran to the end).
        total_commits = sum(p["doc_count"] for p in authors)
    return {
        "authors": authors,
        "total_commits": total_commits,
        "pages": pages,
        "truncated": truncated,
    }


def _author_truncation_note(stats: dict[str, Any]) -> str:
    """Explicit marker for results cut at :data:`_AUTHOR_BUCKET_CAP`."""
    if not stats.get("truncated"):
        return ""
    return f" · truncated at {_AUTHOR_BUCKET_CAP:,} author buckets"


# GrimoireLab's "hours to first response" enrichment field. Bot-aware
# enrichments write ``time_to_first_attention_without_bot``; deployments
# without the bot-marking study write the plain ``time_to_first_attention``.
# We query both names and prefer the bot-excluded value when it is present,
# so the metric works regardless of which the running GrimoireLab produced.
_TTFA_FIELDS = (
    "time_to_first_attention_without_bot",
    "time_to_first_attention",
)


def _ttfa_aggs() -> dict:
    """P50/P90 + exists-count aggs over every known response-time field name."""
    aggs: dict = {}
    for i, fld in enumerate(_TTFA_FIELDS):
        aggs[f"median_{i}"] = {"percentiles": {"field": fld, "percents": [50]}}
        aggs[f"p90_{i}"] = {"percentiles": {"field": fld, "percents": [90]}}
        aggs[f"count_{i}"] = {"filter": {"exists": {"field": fld}}}
    return aggs


def _ttfa_read(aggs: dict) -> tuple:
    """Return ``(n, p50, p90)`` from the first field name that has documents."""
    for i in range(len(_TTFA_FIELDS)):
        n = _doc_count(aggs, f"count_{i}")
        if not n:
            continue
        return (
            n,
            _percentile(aggs, f"median_{i}", "50.0"),
            _percentile(aggs, f"p90_{i}", "90.0"),
        )
    return 0, None, None


# ── ``github_repos`` DuckDB index + README cards ─────────────────────────


def _gh_repos_index_row(full: str) -> tuple[dict[str, Any] | None, str]:
    """One repo's metadata row from the ``github_repos`` DuckDB index.

    Returns ``(row_or_None, sql)`` — the SQL is echoed in the metric's
    QueryTrace for transparency. Reads the GME-published ``.ro.duckdb``
    snapshot read-only; never touches the graph stores.
    """
    owner, _, name = full.partition("/")
    sql = (
        "SELECT homepage, license_spdx, readme_path, primary_language, raw\n"
        "FROM repos\n"
        f"WHERE lower(owner) = lower('{owner}') "
        f"AND lower(name) = lower('{name}')\nLIMIT 1"
    )
    try:
        # Local import: keeps the heavy duckdb dependency out of module
        # import time and avoids a cycle with the knowledge package.
        from ...knowledge.duckdb_browser import _DATA_ROOT, _connect

        db_path = _DATA_ROOT / "index/github_repos/duckdb/github_repos.duckdb"
        with _connect(db_path) as con:
            r = con.execute(
                "SELECT homepage, license_spdx, readme_path, primary_language, raw "
                "FROM repos WHERE lower(owner)=lower(?) AND lower(name)=lower(?) LIMIT 1",
                [owner, name],
            ).fetchone()
        if not r:
            return None, sql
        raw = {}
        if r[4]:
            try:
                raw = json.loads(r[4])
            except (TypeError, ValueError):
                raw = {}
        return (
            {
                "homepage": r[0],
                "license_spdx": r[1],
                "readme_path": r[2],
                "primary_language": r[3],
                "has_wiki": bool(raw.get("has_wiki")),
                "has_pages": bool(raw.get("has_pages")),
                "has_discussions": bool(raw.get("has_discussions")),
            },
            sql,
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("github_repos index read failed for %s: %s", full, exc)
        return None, sql


# README card root — the GME writes each repo's README to
# ``<index>/github/cards/<owner>/<name>/README.md`` and stores that relative
# path in the ``github_repos`` index ``readme_path`` column. The hub mounts
# the same ``/data`` tree, so it can read the card directly.
_README_CARD_ROOT_REL = "index/github/cards"
# Cap how much of a README we scan — coverage / doc badges live in the
# header; this keeps a pathological multi-MB README from blowing the budget.
_README_SCAN_BYTES = 200_000

# Test-coverage regexes — ported verbatim from the GME develop's
# ``src/v2/agents/rule_based/_repo_signals.py`` so the hub agrees with what
# the extractor's ``_test_coverage`` field would report. (a) shields.io badge
# with an embedded number; (b) plain-text "coverage: 87%".
_COVERAGE_SHIELDS_RE = re.compile(r"coverage[-_](\d+)(?:%25|%)", re.IGNORECASE)
_COVERAGE_TEXT_RE = re.compile(r"(?:test\s+)?coverage\s*:\s*(\d+)\s*%", re.IGNORECASE)


def _read_readme_card(readme_path: str | None) -> str | None:
    """README text for a repo from the GME card tree, or None.

    ``readme_path`` is the index value (e.g. ``owner/name/README.md``),
    resolved under ``<data>/index/github/cards``. Read read-only and
    size-bounded; never escapes the card root.
    """
    if not readme_path:
        return None
    try:
        from ...knowledge.duckdb_browser import _DATA_ROOT

        root = (_DATA_ROOT / _README_CARD_ROOT_REL).resolve()
        target = (root / readme_path).resolve()
        # Path-traversal guard: the resolved file must stay under the root.
        if root not in target.parents:
            return None
        if not target.is_file():
            return None
        return target.read_text(encoding="utf-8", errors="ignore")[:_README_SCAN_BYTES]
    except Exception as exc:  # noqa: BLE001
        log.warning("README card read failed for %s: %s", readme_path, exc)
        return None


def _parse_test_coverage(readme: str | None) -> str | None:
    """Static test-coverage percentage from a README, or None.

    Mirror of the GME ``parse_test_coverage``: a shields.io badge with an
    embedded number, else a plain-text ``coverage: NN%``. Dynamic
    codecov/coveralls badges (no embedded number) deliberately return None.
    """
    if not readme:
        return None
    m = _COVERAGE_SHIELDS_RE.search(readme) or _COVERAGE_TEXT_RE.search(readme)
    return f"{m.group(1)}%" if m else None
