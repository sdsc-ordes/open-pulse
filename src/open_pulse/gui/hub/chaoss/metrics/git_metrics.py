"""Metrics computed from GrimoireLab's git commit index
(``git_*_enriched``), some cross-checked against SPARQL and the crawl graph."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from ...knowledge import opensearch as os_mod, stores
from .backends import (
    _CRAWL_GRAPH,
    _CRAWL_PREFIX,
    _agg_value,
    _author_page_body,
    _author_truncation_note,
    _bucket_docs,
    _collect_authors,
    _crawl_repo_iri,
    _doc_count,
    _GIT_INDEX,
    _git_window_query,
    _hits_total,
    _iso,
    _monthly_histogram,
    _monthly_series,
    _now_minus_days,
    _origin_filter,
    _xsd_datetime,
    window_label,
)
from .model import (
    MetricResult,
    QueryTrace,
    _no_data,
    _plural,
)
from .recipes import (
    _HEADLINE_IS_V1,
    _author_recipe_prelude,
    _build_recipes,
    _os_field,
    _row_count,
    _sparql_int,
    _whole_response,
)
from .traces import (
    _os_no_response,
    _os_trace,
    _sparql_error,
    _sparql_trace,
)


# ── Metric 1 · Contributors ───────────────────────────────────────────────


def _metric_contributors(
    full: str, canonical_url: str, window_days: int
) -> MetricResult:
    """How many distinct people contributed to this repo? Counted both
    over the configured time window (OpenSearch / SPARQL) and as an
    all-time community total (the crawl graph).
    """
    unification = "Largest non-zero of three stores: **OpenSearch** (windowed git-cardinality) · **SPARQL** (windowed contribution graph) · **crawl graph** (all-time edges). Fallback ladder skips zeros so an empty index can't hide a real signal."
    cutoff = _now_minus_days(window_days)
    cutoff_iso = _iso(cutoff)
    traces: list[QueryTrace] = []
    values: dict[str, int | None] = {"crawl": None, "sparql": None, "opensearch": None}

    # ── Crawl graph — distinct contributors all-time ──────────────────
    crawl_q = (
        "# Distinct accounts with a crawl:contributesTo edge into the\n"
        "# repository. The crawler aggregates contribution per account,\n"
        "# so this is an all-time count, not windowed.\n"
        f"{_CRAWL_PREFIX}"
        "SELECT (COUNT(DISTINCT ?user) AS ?contributors) WHERE {\n"
        f"  GRAPH {_CRAWL_GRAPH} {{\n"
        f"    ?user a crawl:UserAccount ; crawl:contributesTo {_crawl_repo_iri(full)} .\n"
        "  }\n"
        "}"
    )
    title = "All-time distinct contributors in the crawl graph"
    try:
        rows = stores.sparql_select(crawl_q)
        n = int(rows[0]["contributors"]["value"]) if rows else 0
        values["crawl"] = n
        traces.append(_sparql_trace(title, crawl_q, _plural(n, "distinct user")))
    except Exception as exc:  # noqa: BLE001
        traces.append(_sparql_error(title, crawl_q, exc))

    # ── SPARQL — distinct contributors active in the window ──────────
    sparql = (
        "# Counts Person nodes whose Contribution to this repo had its\n"
        "# last activity inside the configured window — i.e. people who\n"
        "# touched the project recently.\n"
        "PREFIX schema: <http://schema.org/>\n"
        "PREFIX pulse:  <https://open-pulse.epfl.ch/ontology#>\n"
        "PREFIX xsd:    <http://www.w3.org/2001/XMLSchema#>\n"
        "SELECT (COUNT(DISTINCT ?person) AS ?n) WHERE {\n"
        f"  ?repo pulse:githubRepositoryHandle {stores.sparql_str(full)} .\n"
        "  ?person pulse:hasContribution ?contrib .\n"
        "  ?contrib pulse:contributionTo ?repo ;\n"
        "           pulse:lastContributionDate ?last .\n"
        f"  FILTER(?last >= {_xsd_datetime(cutoff)})\n"
        "}"
    )
    title = f"Contributors with activity since {cutoff_iso[:10]}"
    try:
        rows = stores.sparql_select(sparql)
        n = int(rows[0]["n"]["value"]) if rows else 0
        values["sparql"] = n
        traces.append(_sparql_trace(title, sparql, _plural(n, "distinct person")))
    except Exception as exc:  # noqa: BLE001
        traces.append(_sparql_error(title, sparql, exc))

    # ── OpenSearch — distinct git authors in the window + monthly
    # trend so the card can render a sparkline. One round-trip; the
    # date_histogram has a cardinality sub-agg per bucket plus the
    # outer cardinality stays for the headline number.
    origin = f"https://github.com/{full}"
    body = {
        "size": 0,
        "query": _git_window_query(full, cutoff_iso),
        "aggs": {
            "by_author": {"cardinality": {"field": "author_uuid"}},
            "by_month": _monthly_histogram(
                "grimoire_creation_date",
                {"unique_authors": {"cardinality": {"field": "author_uuid"}}},
            ),
        },
    }
    body_text = json.dumps(body, indent=2)
    raw = os_mod._post("/git_*_enriched/_search", body)
    contrib_series: list[dict[str, Any]] = []
    # One title for the request, answered or not — it names the query.
    title = (
        f"Cardinality of git authors on {origin} since {cutoff_iso[:10]} "
        "(with monthly trend)"
    )
    if raw is not None:
        aggs = raw.get("aggregations") or {}
        n = _agg_value(aggs, "by_author")
        values["opensearch"] = n
        contrib_series = _monthly_series(
            aggs, lambda b: _agg_value(b, "unique_authors")
        )
        traces.append(
            _os_trace(
                title,
                body_text,
                f"{_plural(n, 'distinct author')} · {_plural(len(contrib_series), 'month')}",
                index=_GIT_INDEX,
            )
        )
    else:
        traces.append(_os_no_response(title, body_text, "empty", index=_GIT_INDEX))

    # Headline: prefer the largest observed non-zero value among the
    # windowed stores (OpenSearch / SPARQL), falling back to the crawl
    # graph's all-time count. We avoid picking a 0 when another store has a
    # signal — a zero from GrimoireLab usually means "this repo isn't
    # indexed yet", not "this repo has no contributors".
    candidates = [
        ("opensearch", values["opensearch"], f"last {window_days} days · OpenSearch"),
        ("sparql", values["sparql"], f"last {window_days} days · SPARQL"),
        ("crawl", values["crawl"], "all-time · crawl graph"),
    ]
    winner = next(((v, lbl) for _, v, lbl in candidates if v), None)
    if winner is None:
        # Every store either errored or returned None. Fall back to
        # whatever we *did* get, even if zero.
        observed = [(v, lbl) for _, v, lbl in candidates if v is not None]
        if not observed:
            return _no_data(
                "contributors",
                "no contributor data",
                traces,
                notes="None of the three stores returned a value for this repo.",
                unification=unification,
            )
        winner = observed[0]
    headline, label = winner

    bits = []
    if values["crawl"] is not None:
        bits.append(f"crawl graph (all-time): {values['crawl']}")
    if values["sparql"] is not None:
        bits.append(f"SPARQL (windowed): {values['sparql']}")
    if values["opensearch"] is not None:
        bits.append(f"OpenSearch (windowed): {values['opensearch']}")

    # Recipe: three extracts (crawl-graph count, SPARQL count, OS
    # cardinality) combined by "largest non-zero" with a fallback to the
    # crawl graph's all-time count.
    contributors_recipes = _build_recipes(
        label="contributors",
        traces=traces,
        extracts=[
            # trace 1 — crawl graph ``COUNT(DISTINCT ?user)``
            _sparql_int(1),
            # trace 2 — SPARQL ``COUNT(DISTINCT ?person)``
            _sparql_int(2),
            # trace 3 — OpenSearch ``cardinality(author_uuid)`` (deduplicated)
            _os_field(3, "aggregations", "by_author", "value"),
        ],
        combine={
            "python": "headline = next((v for v in (v3, v2, v1) if v), 0)",
            "bash": (
                'if [ "$v3" != "0" ]; then headline=$v3;'
                ' elif [ "$v2" != "0" ]; then headline=$v2;'
                " else headline=$v1; fi"
            ),
            "js": "const headline = [v3, v2, v1].find(v => v) ?? 0;",
        },
    )
    return MetricResult(
        slug="contributors",
        value=str(headline),
        label=label,
        recipes=contributors_recipes,
        series=contrib_series,
        series_unit="contributors",
        secondary=" · ".join(bits),
        queries=traces,
        notes=(
            "OpenSearch counts distinct ``author_uuid`` values (SortingHat-merged identities, so a person's aliases count once) on commits "
            "indexed by GrimoireLab in the window. SPARQL uses the typed "
            "``pulse:lastContributionDate`` on the Contribution node. "
            "The crawl graph count is all-time — it ignores the window."
        ),
        unification=(unification),
    )


# ── Metric 2 · New Contributors ───────────────────────────────────────────


def _metric_new_contributors(
    full: str, canonical_url: str, window_days: int
) -> MetricResult:
    """Contributors whose *first* contribution to this repo happened
    inside the window.
    """
    unification = "Largest non-zero of windowed **SPARQL** (`pulse:firstContributionDate` filter) and **OpenSearch** (paginated composite agg + min commit date per author, filtered client-side)."
    cutoff = _now_minus_days(window_days)
    cutoff_iso = _iso(cutoff)
    traces: list[QueryTrace] = []
    values: dict[str, int | None] = {"sparql": None, "opensearch": None}
    examples: list[dict[str, str]] = []

    # ── SPARQL — first-contribution-date filter ──────────────────────
    sparql = (
        "# Persons whose Contribution to this repo has its FIRST activity\n"
        "# inside the window. The crawler stamps every Contribution node\n"
        "# with both first- and last- dates, so this is exact.\n"
        "PREFIX schema: <http://schema.org/>\n"
        "PREFIX pulse:  <https://open-pulse.epfl.ch/ontology#>\n"
        "PREFIX xsd:    <http://www.w3.org/2001/XMLSchema#>\n"
        "SELECT ?login ?first WHERE {\n"
        f"  ?repo pulse:githubRepositoryHandle {stores.sparql_str(full)} .\n"
        "  ?person pulse:hasContribution ?contrib ;\n"
        "          pulse:githubUsername ?login .\n"
        "  ?contrib pulse:contributionTo ?repo ;\n"
        "           pulse:firstContributionDate ?first .\n"
        f"  FILTER(?first >= {_xsd_datetime(cutoff)})\n"
        "}\n"
        "ORDER BY ?first"
    )
    title = f"Persons whose first contribution is after {cutoff_iso[:10]}"
    try:
        rows = stores.sparql_select(sparql)
        values["sparql"] = len(rows)
        examples.extend(
            {
                "label": (r.get("login") or {}).get("value", ""),
                "detail": (r.get("first") or {}).get("value", "")[:10],
                "source": "SPARQL",
            }
            for r in rows[:8]
        )
        traces.append(
            _sparql_trace(title, sparql, _plural(len(rows), "new contributor"))
        )
    except Exception as exc:  # noqa: BLE001
        traces.append(_sparql_error(title, sparql, exc))

    # ── OpenSearch — per-author min(date), filter in Python ──────────
    # Paginated composite agg (every author, not a top-N): new authors
    # are low-commit, so a size-capped terms agg drops them first.
    origin = f"https://github.com/{full}"
    body = _author_page_body(_origin_filter(full), first=True)
    body_text = json.dumps(body, indent=2)
    stats = _collect_authors(body)
    if stats is not None:
        buckets = stats["authors"]
        cutoff_ms = int(cutoff.timestamp() * 1000)
        new = [b for b in buckets if (b["first"] or 0) >= cutoff_ms]
        values["opensearch"] = len(new)
        for b in new[:8]:
            ts = int(b["first"] or 0) // 1000
            examples.append(
                {
                    "label": b["label"],
                    "detail": datetime.fromtimestamp(ts, tz=timezone.utc)
                    .date()
                    .isoformat(),
                    "source": "OpenSearch",
                }
            )
        traces.append(
            _os_trace(
                f"First commit per author on {origin}; filter buckets "
                f"with first ≥ {cutoff_iso[:10]} client-side",
                body_text,
                f"{_plural(len(new), 'new author')} out of {len(buckets)} total"
                + _author_truncation_note(stats),
                index=_GIT_INDEX,
            )
        )
    else:
        traces.append(
            _os_no_response(
                f"First commit per author on {origin}",
                body_text,
                "empty",
                index=_GIT_INDEX,
            )
        )

    # Same "skip zeros if another store has a signal" rule as
    # ``_metric_contributors`` — protects against GrimoireLab simply
    # not having ingested this repo's commits.
    candidates = [
        ("sparql", values["sparql"], f"last {window_days} days · SPARQL"),
        ("opensearch", values["opensearch"], f"last {window_days} days · OpenSearch"),
    ]
    winner = next(((v, lbl) for _, v, lbl in candidates if v), None)
    if winner is None:
        observed = [(v, lbl) for _, v, lbl in candidates if v is not None]
        if not observed:
            return _no_data(
                "new_contributors",
                "no data",
                traces,
                notes="Couldn't reach either store with first-contribution data.",
                unification=unification,
            )
        winner = observed[0]
    headline, label = winner

    bits = []
    if values["sparql"] is not None:
        bits.append(f"SPARQL: {values['sparql']}")
    if values["opensearch"] is not None:
        bits.append(
            f"OpenSearch: {values['opensearch']}"
            + (_author_truncation_note(stats) if stats else "")
        )

    _pre = _author_recipe_prelude(2, traces[1])
    nc_recipes = _build_recipes(
        label="new_contributors",
        traces=traces,
        extracts=[
            _row_count(),
            _whole_response(2),
        ],
        combine={
            "python": _pre["python"]
            + "cutoff_ms = int(__import__('datetime').datetime.fromisoformat('{cutoff_iso}').timestamp() * 1000)\nv2_count = sum(1 for a in authors if (a['first'] or 0) >= cutoff_ms)\nheadline = next((v for v in (v1, v2_count) if v), 0)".replace(
                "{cutoff_iso}", cutoff_iso
            ),
            "bash": _pre["bash"]
            + 'cutoff_ms=$(python3 -c \'import datetime as d; print(int(d.datetime.fromisoformat("{cutoff_iso}").timestamp()*1000))\')\nv2_count=$(echo "$authors" | jq --argjson c "$cutoff_ms" \'[.[] | select((.first // 0) >= $c)] | length\')\nif [ "$v1" -gt 0 ]; then headline=$v1; elif [ "$v2_count" -gt 0 ]; then headline=$v2_count; else headline=0; fi'.replace(
                "{cutoff_iso}", cutoff_iso
            ),
            "js": _pre["js"]
            + "const cutoffMs = new Date('{cutoff_iso}').getTime();\nconst v2Count = authors.filter(a => (a.first || 0) >= cutoffMs).length;\nconst headline = [v1, v2Count].find(v => v) || 0;".replace(
                "{cutoff_iso}", cutoff_iso
            ),
        },
    )
    return MetricResult(
        recipes=nc_recipes,
        slug="new_contributors",
        value=str(headline),
        label=label,
        secondary=" · ".join(bits),
        queries=traces,
        notes=(
            "A *new* contributor is one whose first contribution to "
            "this repo falls inside the window — not necessarily their "
            "first ever contribution to anything. Counts can differ "
            "between SPARQL and OpenSearch because the crawler "
            "deduplicates by GitHub login while GrimoireLab buckets by "
            "``author_uuid`` (the SortingHat identity the *contributors* "
            "metric counts; ``author_name`` only where a commit has no "
            "uuid). Every author is read (paginated), not a top-N."
        ),
        unification=unification,
        examples=examples,
    )


# ── Metric 8 · Activity Dates and Times ─────────────────────────────────


def _metric_activity_dates(
    full: str, canonical_url: str, window_days: int
) -> MetricResult:
    """Monthly commit activity from GrimoireLab's git index. Returns a
    series so the card can render a sparkline.
    """
    unification = "Sum of monthly bucket counts from one **OpenSearch** `date_histogram` on `grimoire_creation_date`."
    cutoff = _now_minus_days(window_days)
    cutoff_iso = _iso(cutoff)
    traces: list[QueryTrace] = []
    series: list[dict[str, Any]] = []
    total = 0

    origin = f"https://github.com/{full}"
    body = {
        "size": 0,
        "query": _git_window_query(full, cutoff_iso),
        "aggs": {"by_month": _monthly_histogram("grimoire_creation_date")},
    }
    body_text = json.dumps(body, indent=2)
    raw = os_mod._post("/git_*_enriched/_search", body)
    if raw is not None:
        series = _monthly_series(raw.get("aggregations") or {}, _bucket_docs)
        total = sum(point["value"] for point in series)
        traces.append(
            _os_trace(
                f"Monthly commit histogram on {origin} since {cutoff_iso[:10]}",
                body_text,
                f"{_plural(total, 'commit')} in {_plural(len(series), 'month')}",
                index=_GIT_INDEX,
            )
        )
    else:
        traces.append(
            _os_no_response(
                f"Monthly commit histogram on {origin} since {cutoff_iso[:10]}",
                body_text,
                "empty",
                index=_GIT_INDEX,
            )
        )

    if total == 0:
        return _no_data(
            "activity_dates",
            "no commits in window",
            traces,
            notes="Either this repo isn't indexed by GrimoireLab or it "
            "had no commits in the selected window. The /hub entity "
            "page's sparkline runs the same agg over all time.",
            unification=unification,
            value="0",
        )

    busiest = max(series, key=lambda r: r["value"])

    ad_recipes = _build_recipes(
        label="activity_dates",
        traces=traces,
        extracts=[
            {
                "python": "sum(b['doc_count'] for b in r1.get('raw', {}).get('aggregations', {}).get('by_month', {}).get('buckets', []))",
                "bash": "[.raw.aggregations.by_month.buckets[].doc_count] | add // 0",
                "js": "(r1.raw?.aggregations?.by_month?.buckets || []).reduce((s, b) => s + b.doc_count, 0)",
            },
        ],
        combine=_HEADLINE_IS_V1,
    )
    return MetricResult(
        recipes=ad_recipes,
        slug="activity_dates",
        value=str(total),
        label=f"commits (last {window_label(window_days)})",
        secondary=f"busiest month: {busiest['date']} ({_plural(busiest['value'], 'commit')})",
        series=series,
        series_unit="commits",
        queries=traces,
        notes=(
            "Date histogram on GrimoireLab's ``grimoire_creation_date`` "
            "field. Each bar = one calendar month. Bursty patterns "
            "(release-tag spikes) tell a different story from steady "
            "monthly contributions."
        ),
        unification=unification,
    )


# ── Metric 14 · Burstiness ──────────────────────────────────────────────


def _metric_burstiness(full: str, canonical_url: str, window_days: int) -> MetricResult:
    """CHAOSS Burstiness B = (σ - μ) / (σ + μ) of the inter-arrival
    times between commits. B ranges from -1 (perfectly periodic)
    through 0 (Poisson-distributed) to +1 (very bursty).

    Computed from a daily date_histogram on git_*_enriched. We only
    keep days that *had* commits and compute the gaps between those.
    """
    unification = "B = (σ − μ) / (σ + μ) on inter-arrival days between commit-days. Daily histogram from **OpenSearch**, post-processed in Python (`statistics.pstdev` + mean)."
    import statistics

    cutoff = _now_minus_days(window_days)
    cutoff_iso = _iso(cutoff)
    traces: list[QueryTrace] = []

    origin = f"https://github.com/{full}"
    body = {
        "size": 0,
        "query": _git_window_query(full, cutoff_iso),
        "aggs": {
            "by_day": {
                "date_histogram": {
                    "field": "grimoire_creation_date",
                    "calendar_interval": "day",
                    "min_doc_count": 1,
                }
            }
        },
    }
    body_text = json.dumps(body, indent=2)
    raw = os_mod._post("/git_*_enriched/_search", body)
    if raw is None:
        traces.append(
            _os_no_response(
                f"Daily commit histogram on {origin} for burstiness",
                body_text,
                "git index empty",
                index=_GIT_INDEX,
            )
        )
        return _no_data(
            "burstiness",
            "no data",
            traces,
            notes="No git activity indexed for this repo.",
            unification=unification,
        )

    buckets = (raw.get("aggregations") or {}).get("by_day", {}).get("buckets", [])
    active_days = len(buckets)
    if active_days < 3:
        traces.append(
            _os_trace(
                f"Daily commit histogram on {origin} for burstiness",
                body_text,
                f"{_plural(active_days, 'active day')} — too few for burstiness",
                index=_GIT_INDEX,
            )
        )
        return _no_data(
            "burstiness",
            f"only {_plural(active_days, 'active day')}",
            traces,
            notes="Burstiness needs at least three active days in the "
            "window to compute inter-arrival gaps. Widen the "
            "window or pick a more active repo.",
            unification=unification,
        )

    # Compute inter-arrival times in days. ``key`` on the bucket is
    # ms-since-epoch; we convert and difference consecutive entries.
    timestamps = [int(b.get("key") or 0) for b in buckets]
    gaps_days = [
        (timestamps[i + 1] - timestamps[i]) / 1000 / 86400.0
        for i in range(len(timestamps) - 1)
    ]
    mu = statistics.fmean(gaps_days)
    sigma = statistics.pstdev(gaps_days) if len(gaps_days) > 1 else 0.0

    if mu + sigma == 0:
        burstiness = 0.0
    else:
        burstiness = (sigma - mu) / (sigma + mu)

    # Friendly label for the score's regime + a tone the gauge picks
    # up. Tone is purely cosmetic — no value judgement on bursty vs
    # periodic, just a different colour per regime.
    if burstiness > 0.3:
        regime = "bursty (irregular bursts)"
        tone = "warn"
    elif burstiness < -0.3:
        regime = "periodic (steady cadence)"
        tone = "good"
    else:
        regime = "Poisson-like (random)"
        tone = "info"

    traces.append(
        _os_trace(
            f"Daily commit histogram on {origin} for burstiness",
            body_text,
            f"{active_days} active days · mean gap {mu:.2f} d · "
            f"σ {sigma:.2f} d → B={burstiness:.3f}",
            index=_GIT_INDEX,
        )
    )

    # Gauge visual: mark where on the [-1, +1] spectrum we sit. The
    # marker position (in %) is (B + 1) / 2 — so −1 = 0 % (far left),
    # 0 = 50 % (middle), +1 = 100 % (far right).
    marker_pct = round((burstiness + 1) / 2 * 100, 1)

    burst_recipes = _build_recipes(
        label="burstiness",
        traces=traces,
        extracts=[
            _whole_response(),
        ],
        combine={
            "python": "import statistics\nbuckets = v1.get('raw', {}).get('aggregations', {}).get('by_day', {}).get('buckets', [])\nif len(buckets) < 3:\n    headline = '—'\nelse:\n    ts = [b['key'] for b in buckets]\n    gaps = [(ts[i+1]-ts[i])/1000/86400 for i in range(len(ts)-1)]\n    mu = statistics.fmean(gaps)\n    sigma = statistics.pstdev(gaps) if len(gaps) > 1 else 0\n    B = (sigma - mu) / (sigma + mu) if (sigma + mu) else 0\n    headline = f'{B:+.2f}'",
            "bash": 'buckets=$(echo "$v1" | jq -c \'.raw.aggregations.by_day.buckets // []\')\nn=$(echo "$buckets" | jq length)\nif [ "$n" -lt 3 ]; then headline="—"; else\n  headline=$(echo "$buckets" | python3 -c \'import sys, json, statistics; bs=json.load(sys.stdin); ts=[b["key"] for b in bs]; gaps=[(ts[i+1]-ts[i])/1000/86400 for i in range(len(ts)-1)]; mu=statistics.fmean(gaps); sigma=statistics.pstdev(gaps) if len(gaps)>1 else 0; B=(sigma-mu)/(sigma+mu) if (sigma+mu) else 0; print(f"{B:+.2f}")\')\nfi',
            "js": "const buckets = v1.raw?.aggregations?.by_day?.buckets || [];\nlet headline;\nif (buckets.length < 3) { headline = '—'; }\nelse {\n  const ts = buckets.map(b => b.key);\n  const gaps = ts.slice(1).map((t, i) => (t - ts[i]) / 1000 / 86400);\n  const mu = gaps.reduce((a, b) => a + b, 0) / gaps.length;\n  const variance = gaps.reduce((s, g) => s + (g - mu) ** 2, 0) / gaps.length;\n  const sigma = Math.sqrt(variance);\n  const B = (sigma + mu) ? (sigma - mu) / (sigma + mu) : 0;\n  headline = (B >= 0 ? '+' : '') + B.toFixed(2);\n}",
        },
    )
    return MetricResult(
        recipes=burst_recipes,
        slug="burstiness",
        value=f"{burstiness:+.2f}",
        label=regime,
        secondary=(
            f"{active_days} active days · mean gap {mu:.1f} d · σ {sigma:.1f} d"
        ),
        queries=traces,
        visual={
            "kind": "gauge",
            "tone": tone,
            "marker_pct": marker_pct,
            "left_label": "−1 periodic",
            "right_label": "+1 bursty",
        },
        notes=(
            "B = (σ − μ) / (σ + μ) on inter-arrival days between "
            "commits, per Goh & Barabási (2008). Range: −1 (strictly "
            "periodic) through 0 (random Poisson) to +1 (heavy bursts "
            "with long silences). Computed client-side from a daily "
            "histogram — multiple commits in a single calendar day "
            "collapse to one event, so the score is a day-granularity "
            "approximation of the per-commit measure CHAOSS defines. "
            "The query shown above is exactly what ran."
        ),
        unification=unification,
    )


# ── Metric 15 · Contributor Absence Factor (a.k.a. bus factor) ──────────


def _metric_absence_factor(
    full: str, canonical_url: str, window_days: int
) -> MetricResult:
    """CHAOSS-defined Contributor Absence Factor: the smallest number
    of distinct authors whose *combined* commit count is at least 50 %
    of the total. Low values mean the project depends on a tiny
    handful of people; high values mean the work is distributed.
    """
    unification = "Walk **OpenSearch** per-author commit counts (paginated composite agg, sorted descending) until cumulative commits ≥ 50 % of all commits in the window. Headline = N at threshold; example list shows each top contributor's share."
    cutoff = _now_minus_days(window_days)
    cutoff_iso = _iso(cutoff)
    traces: list[QueryTrace] = []

    origin = f"https://github.com/{full}"
    # Every author in the window (paginated composite agg) and the
    # true commit total as the denominator — a top-N terms agg would
    # leave the long tail out of "half of all commits".
    body = _author_page_body(_git_window_query(full, cutoff_iso))
    body_text = json.dumps(body, indent=2)
    stats = _collect_authors(body)
    if stats is None:
        traces.append(
            _os_no_response(
                f"Per-author commit counts on {origin} for bus-factor",
                body_text,
                "git index empty",
                index=_GIT_INDEX,
            )
        )
        return _no_data(
            "absence_factor",
            "no data",
            traces,
            notes="No git activity indexed for this repo.",
            unification=unification,
        )

    buckets = stats["authors"]
    total = stats["total_commits"]
    if total == 0 or not buckets:
        traces.append(
            _os_trace(
                f"Per-author commit counts on {origin}",
                body_text,
                "0 commits in window",
                index=_GIT_INDEX,
            )
        )
        return _no_data(
            "absence_factor",
            "no commits in window",
            traces,
            notes="Widen the window — the bus factor needs at least one commit.",
            unification=unification,
        )

    # Walk the (already-sorted-desc) bucket list and accumulate.
    factor = 0
    cumul = 0
    top_share: list[dict[str, str]] = []
    half = 0.5 * total
    for i, b in enumerate(buckets):
        cnt = b["doc_count"]
        cumul += cnt
        factor = i + 1
        top_share.append(
            {
                "label": b["label"] or "(anonymous)",
                "detail": f"{_plural(cnt, 'commit')} · {cnt / total:.0%}",
                "source": "OpenSearch",
            }
        )
        if cumul >= half:
            break

    # Friendly regime label — CHAOSS guidance suggests 1-2 is fragile.
    if factor <= 2:
        regime = "fragile · one or two key people"
        tone = "danger"
    elif factor <= 5:
        regime = "concentrated · few key contributors"
        tone = "warn"
    else:
        regime = "distributed"
        tone = "good"

    traces.append(
        _os_trace(
            f"Per-author commit counts on {origin} since {cutoff_iso[:10]}",
            body_text,
            f"{_plural(len(buckets), 'contributor')} · top {factor} = "
            f"{cumul / total:.0%} of {_plural(total, 'commit')}"
            + _author_truncation_note(stats),
            index=_GIT_INDEX,
        )
    )

    # Rank-bar data — top-N contributors with their per-author share.
    # Use the full bucket list (truncated to 8) so the bars span the
    # whole contributor pool, not just the ones in the 50 % cut.
    top = buckets[0]["doc_count"] or 1
    rank_items: list[dict[str, Any]] = [
        {
            "label": b["label"] or "(anonymous)",
            "value": b["doc_count"],
            "share": b["doc_count"] / total,
            "bar": b["doc_count"] / top,  # 0..1 for the bar width
        }
        for b in buckets[:8]
    ]

    _pre = _author_recipe_prelude(1, traces[0])
    abs_recipes = _build_recipes(
        label="absence_factor",
        traces=traces,
        extracts=[
            _whole_response(),
        ],
        combine={
            "python": _pre["python"]
            + "total = sum(a['doc_count'] for a in authors)\nhalf = 0.5 * total\nheadline = 0\ncumul = 0\nfor i, a in enumerate(authors):\n    cumul += a['doc_count']\n    headline = i + 1\n    if cumul >= half:\n        break",
            "bash": _pre["bash"]
            + 'headline=$(echo "$authors" | python3 -c \'import sys, json; bs=json.load(sys.stdin); t=sum(b["doc_count"] for b in bs); half=t*0.5; c=0; f=0\nfor i,b in enumerate(bs):\n    c+=b["doc_count"]; f=i+1\n    if c>=half: break\nprint(f)\')',
            "js": _pre["js"]
            + "const total = authors.reduce((s, a) => s + a.doc_count, 0);\nconst half = total * 0.5;\nlet headline = 0, cumul = 0;\nfor (let i = 0; i < authors.length; i++) {\n  cumul += authors[i].doc_count;\n  headline = i + 1;\n  if (cumul >= half) break;\n}",
        },
    )
    return MetricResult(
        recipes=abs_recipes,
        slug="absence_factor",
        value=str(factor),
        label=regime,
        secondary=(
            f"top {factor} of {len(buckets)} contributors carry "
            f"{cumul / total:.0%} of {_plural(total, 'commit')}"
            + _author_truncation_note(stats)
        ),
        queries=traces,
        examples=top_share[:8],
        visual={"kind": "rank_bars", "bars": rank_items, "tone": tone},
        headline_tone=tone,
        notes=(
            "Also known as the 'bus factor'. CHAOSS defines it as the "
            "smallest N for which the top-N contributors' commits sum "
            "to at least half of the project's total. A factor of 1 "
            "means a single person could disappear and the project "
            "loses half its bandwidth overnight."
        ),
        unification=unification,
    )


# ── Metric 16 · Project Demographics ────────────────────────────────────


def _metric_demographics(
    full: str, canonical_url: str, window_days: int
) -> MetricResult:
    """A simple population breakdown of the contributor pool: total,
    'core' (top contributors covering 80 % of commits), 'recent
    arrivals' (first commit in last 90 days), and 'dormant' (had
    activity earlier but none in the last 180 days).
    """
    unification = "**OpenSearch** paginated composite agg with `min`/`max` sub-aggs per author. Buckets (`core`/`active`/`recent`/`dormant`) partitioned client-side."
    traces: list[QueryTrace] = []

    origin = f"https://github.com/{full}"
    # Single query that gives us per-author first + last commit dates
    # AND commit counts — enough to compute every demographic bucket
    # we need.
    # Paginated composite agg, so "total contributors" really is every
    # author rather than the first N buckets.
    body = _author_page_body(_origin_filter(full), first=True, last=True)
    body_text = json.dumps(body, indent=2)
    stats = _collect_authors(body)
    if stats is None:
        traces.append(
            _os_no_response(
                f"Per-author first/last commit + count on {origin}",
                body_text,
                "git index empty",
                index=_GIT_INDEX,
            )
        )
        return _no_data(
            "project_demographics",
            "no data",
            traces,
            notes="No git activity indexed for this repo.",
            unification=unification,
        )

    buckets = stats["authors"]
    total_contribs = len(buckets)
    if total_contribs == 0:
        traces.append(
            _os_trace(
                f"Per-author first/last commit + count on {origin}",
                body_text,
                "0 contributors",
                index=_GIT_INDEX,
            )
        )
        return _no_data(
            "project_demographics",
            "no contributors",
            traces,
            notes="No commits indexed for this repo.",
            unification=unification,
            value="0",
        )

    total_commits = stats["total_commits"]

    # "Core" = smallest set covering 80 % of commits (authors come
    # sorted desc by commit count). The bus factor uses 50 %; this is
    # the wider "who carries the work" view.
    core = 0
    cumul = 0
    for i, b in enumerate(buckets):
        cumul += b["doc_count"]
        if cumul >= 0.8 * total_commits:
            core = i + 1
            break

    # Recent arrivals — first commit in last 90 days.
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    ninety_days_ms = 90 * 86400 * 1000
    one_eighty_days_ms = 180 * 86400 * 1000
    recent = sum(1 for b in buckets if int(b["first"] or 0) >= now_ms - ninety_days_ms)
    dormant = sum(
        1 for b in buckets if int(b["last"] or 0) < now_ms - one_eighty_days_ms
    )

    traces.append(
        _os_trace(
            f"Per-author first/last commit + count on {origin}",
            body_text,
            f"{_plural(total_contribs, 'contributor')} · core {core} · "
            f"recent {recent} · dormant {dormant}" + _author_truncation_note(stats),
            index=_GIT_INDEX,
        )
    )

    # Compose a 4-segment stacked bar covering the whole pool. The
    # buckets overlap conceptually (a "recent arrival" can also be
    # "active"), so we partition cleanly into:
    #   core    — top N by commit count
    #   recent  — first commit in last 90 d AND not already core
    #   dormant — last commit predates 180 d AND not core
    #   other   — middle of the pack
    core_set = {b["key"] for b in buckets[:core]}
    recent_set: set[str] = set()
    dormant_set: set[str] = set()
    for b in buckets:
        key = b["key"]
        if key in core_set:
            continue
        first_val = int(b["first"] or 0)
        last_val = int(b["last"] or 0)
        if first_val >= now_ms - ninety_days_ms:
            recent_set.add(key)
        elif last_val < now_ms - one_eighty_days_ms:
            dormant_set.add(key)
    # The three sets are disjoint subsets of the pool, so this is never < 0.
    other = total_contribs - len(core_set) - len(recent_set) - len(dormant_set)
    segments = [
        {"label": "core", "value": len(core_set), "tone": "good"},
        {"label": "active", "value": other, "tone": "info"},
        {"label": "recent", "value": len(recent_set), "tone": "warn"},
        {"label": "dormant", "value": len(dormant_set), "tone": "danger"},
    ]

    _pre = _author_recipe_prelude(1, traces[0])
    dem_recipes = _build_recipes(
        label="project_demographics",
        traces=traces,
        extracts=[_whole_response()],
        combine={
            "python": _pre["python"] + "headline = len(authors)",
            "bash": _pre["bash"] + "headline=$(echo \"$authors\" | jq 'length')",
            "js": _pre["js"] + "const headline = authors.length;",
        },
    )
    return MetricResult(
        recipes=dem_recipes,
        slug="project_demographics",
        value=str(total_contribs),
        label=(
            "contributors (all-time, OpenSearch — truncated)"
            if stats["truncated"]
            else "total contributors (all-time, OpenSearch)"
        ),
        secondary=(
            f"core {core} (80 % of {_plural(total_commits, 'commit')}) · "
            f"recent arrivals {recent} (last 90 d) · "
            f"dormant {dormant} (no commit in 180 d)" + _author_truncation_note(stats)
        ),
        queries=traces,
        visual={"kind": "stacked_bar", "segments": segments},
        notes=(
            "Demographics rolled up from the same git_*_enriched index "
            "that powers the activity sparkline. 'Core' uses CHAOSS's "
            "80 % threshold (vs the bus-factor's 50 %); 'recent' marks "
            "first-time contributors in the last 90 days; 'dormant' "
            "marks people whose last commit on this repo predates the "
            "last 180 days."
        ),
        unification=unification,
    )


# ── Metric 17 · Bot Activity ─────────────────────────────────────────────

# Author-name substrings that almost certainly indicate a bot. The
# match is case-insensitive via the wildcard-on-keyword pattern below.
_BOT_PATTERNS: tuple[str, ...] = (
    "*[bot]*",
    "*-bot",
    "bot-*",
    "*github-actions*",
    "*dependabot*",
    "*renovate*",
    "*pre-commit-ci*",
    "*release-please*",
    "*stale*",
    "*mergify*",
)


def _metric_bot_activity(
    full: str, canonical_url: str, window_days: int
) -> MetricResult:
    """Fraction of commits authored by recognised bots — high values
    are not inherently bad (security bots, lockfile bots, CI signers
    are all useful) but they distort raw commit counts."""
    unification = "bot-matching commits / total. Detection = **OpenSearch** `author_bot:true` OR any of 10 wildcard author-name patterns (`*[bot]*`, `*dependabot*`, …)."
    cutoff = _now_minus_days(window_days)
    cutoff_iso = _iso(cutoff)
    traces: list[QueryTrace] = []

    origin = f"https://github.com/{full}"
    # Bot signal = GrimoireLab's typed enrichment (author_bot: true)
    # OR an author_name that matches one of our well-known wildcards.
    # Using both is belt-and-braces: GrimoireLab catches bots that
    # don't match our patterns (e.g. a custom CI signing identity),
    # and the wildcards catch bots GrimoireLab hasn't yet flagged.
    bot_should = [{"term": {"author_bot": True}}] + [
        {"wildcard": {"author_name": p}} for p in _BOT_PATTERNS
    ]
    body = {
        "size": 0,
        "track_total_hits": True,
        "query": _git_window_query(full, cutoff_iso),
        "aggs": {
            "bots": {
                "filter": {"bool": {"should": bot_should, "minimum_should_match": 1}},
                "aggs": {"by_bot": {"terms": {"field": "author_name", "size": 10}}},
            },
            "by_month": _monthly_histogram(
                "grimoire_creation_date",
                {
                    "bot_count": {
                        "filter": {
                            "bool": {"should": bot_should, "minimum_should_match": 1}
                        }
                    }
                },
            ),
        },
    }
    body_text = json.dumps(body, indent=2)
    raw = os_mod._post("/git_*_enriched/_search", body)
    if raw is None:
        traces.append(
            _os_no_response(
                f"Commits matching known bot patterns on {origin}",
                body_text,
                "git index empty",
                index=_GIT_INDEX,
            )
        )
        return _no_data(
            "bot_activity",
            "no data",
            traces,
            notes="No git activity indexed for this repo.",
            unification=unification,
        )

    total = _hits_total(raw)
    bot_doc_count = _doc_count(raw.get("aggregations") or {}, "bots")
    bot_buckets = (
        ((raw.get("aggregations") or {}).get("bots") or {})
        .get("by_bot", {})
        .get("buckets", [])
    )

    traces.append(
        _os_trace(
            f"Bot vs human commits on {origin} since {cutoff_iso[:10]}",
            body_text,
            f"{_plural(bot_doc_count, 'bot commit')} of {total} total",
            index=_GIT_INDEX,
        )
    )

    if not total:
        return _no_data(
            "bot_activity",
            "no commits in window",
            traces,
            notes="Widen the window to compute bot share.",
            unification=unification,
        )

    ratio = bot_doc_count / total
    bot_series = _monthly_series(
        raw.get("aggregations") or {}, lambda b: _doc_count(b, "bot_count")
    )

    bot_recipes = _build_recipes(
        label="bot_activity",
        traces=traces,
        extracts=[
            _whole_response(),
        ],
        combine={
            "python": "total = v1.get('raw', {}).get('hits', {}).get('total', {}).get('value', 0)\nbots = v1.get('raw', {}).get('aggregations', {}).get('bots', {}).get('doc_count', 0)\nheadline = f'{(bots/total):.0%}' if total else '—'",
            "bash": 'total=$(echo "$v1" | jq \'.raw.hits.total.value // 0\')\nbots=$(echo "$v1" | jq \'.raw.aggregations.bots.doc_count // 0\')\nif [ "$total" -gt 0 ]; then headline=$(awk -v b="$bots" -v t="$total" \'BEGIN { printf("%.0f%%", b/t*100) }\'); else headline="—"; fi',
            "js": "const total = v1.raw?.hits?.total?.value ?? 0;\nconst bots = v1.raw?.aggregations?.bots?.doc_count ?? 0;\nconst headline = total ? `${Math.round(bots/total*100)}%` : '—';",
        },
    )
    return MetricResult(
        recipes=bot_recipes,
        slug="bot_activity",
        value=f"{ratio:.0%}",
        label=f"bot share (last {window_label(window_days)})",
        secondary=f"{bot_doc_count} of {total} commits matched a bot pattern",
        series=bot_series,
        series_unit="bot commits",
        visual={"kind": "donut", "fraction": ratio, "tone": "info"},
        examples=[
            {
                "label": b.get("key") or "(unnamed)",
                "detail": _plural(int(b.get("doc_count") or 0), "commit"),
                "source": "OpenSearch",
            }
            for b in bot_buckets[:8]
        ],
        queries=traces,
        notes=(
            "Primary signal is GrimoireLab's ``author_bot: true`` "
            "enrichment flag — set by the SortingHat / Perceval "
            "pipeline based on its own heuristics. We also OR-match "
            "well-known wildcard patterns ("
            + ", ".join(repr(p) for p in _BOT_PATTERNS)
            + ") so a custom CI identity that GrimoireLab hasn't "
            "seen is still picked up. A high share is not bad in "
            "itself — it usually means Dependabot is active or "
            "release-please is signing tags."
        ),
        unification=unification,
    )


# ── Metric 22 · Code Changes Lines ──────────────────────────────────────


def _metric_code_lines(full: str, canonical_url: str, window_days: int) -> MetricResult:
    """Sum of lines added + removed across commits in the window."""
    unification = "`sum(lines_added) + sum(lines_removed)` across commits in window from **OpenSearch**. Monthly churn histogram drives the sparkline."
    cutoff = _now_minus_days(window_days)
    cutoff_iso = _iso(cutoff)
    traces: list[QueryTrace] = []

    origin = f"https://github.com/{full}"
    body = {
        "size": 0,
        "track_total_hits": True,
        "query": _git_window_query(full, cutoff_iso),
        "aggs": {
            "lines_added": {"sum": {"field": "lines_added"}},
            "lines_removed": {"sum": {"field": "lines_removed"}},
            "files": {"sum": {"field": "files"}},
            "by_month": _monthly_histogram(
                "grimoire_creation_date",
                {
                    "added": {"sum": {"field": "lines_added"}},
                    "removed": {"sum": {"field": "lines_removed"}},
                },
            ),
        },
    }
    body_text = json.dumps(body, indent=2)
    raw = os_mod._post("/git_*_enriched/_search", body)
    if raw is None:
        traces.append(
            _os_no_response(
                f"Lines added + removed on {origin}",
                body_text,
                "git index empty",
                index=_GIT_INDEX,
            )
        )
        return _no_data(
            "code_lines",
            "no data",
            traces,
            notes="No git activity indexed for this repo.",
            unification=unification,
        )
    commits = _hits_total(raw)
    aggs = raw.get("aggregations") or {}
    added = _agg_value(aggs, "lines_added")
    removed = _agg_value(aggs, "lines_removed")
    files = _agg_value(aggs, "files")
    delta = added + removed
    # Median lines-per-commit — gives the user a sense of commit size
    # (a few giant commits vs many small ones produce the same total).
    avg_per_commit = (delta // commits) if commits else 0
    monthly_churn = _monthly_series(
        aggs, lambda b: _agg_value(b, "added") + _agg_value(b, "removed")
    )
    traces.append(
        _os_trace(
            f"Lines changed on {origin} since {cutoff_iso[:10]}",
            body_text,
            f"+{added} −{removed} across {_plural(commits, 'commit')} / {_plural(files, 'file')}",
            index=_GIT_INDEX,
        )
    )
    if not commits:
        return _no_data(
            "code_lines",
            "no commits in window",
            traces,
            notes="Widen the window to compute line churn.",
            unification=unification,
        )

    cl_recipes = _build_recipes(
        label="code_lines",
        traces=traces,
        extracts=[
            {
                "python": "(int(r1.get('raw', {}).get('aggregations', {}).get('lines_added', {}).get('value', 0)), int(r1.get('raw', {}).get('aggregations', {}).get('lines_removed', {}).get('value', 0)))",
                "bash": "{added: (.raw.aggregations.lines_added.value // 0), removed: (.raw.aggregations.lines_removed.value // 0)}",
                "js": "({added: r1.raw?.aggregations?.lines_added?.value ?? 0, removed: r1.raw?.aggregations?.lines_removed?.value ?? 0})",
            },
        ],
        combine={
            "python": "added, removed = v1\nheadline = f'{added + removed:,}'",
            "bash": 'added=$(echo "$v1" | jq \'.added\'); removed=$(echo "$v1" | jq \'.removed\')\nheadline=$(awk -v a="$added" -v r="$removed" \'BEGIN { printf("%\\047d", a + r) }\')',
            "js": "const headline = (v1.added + v1.removed).toLocaleString();",
        },
    )
    return MetricResult(
        recipes=cl_recipes,
        slug="code_lines",
        value=f"{delta:,}",
        label=f"lines changed (last {window_label(window_days)})",
        secondary=(
            f"+{added:,} added · −{removed:,} removed · "
            f"{_plural(commits, 'commit')} · {_plural(files, 'file-change')} · "
            f"~{avg_per_commit:,} lines / commit"
        ),
        series=monthly_churn,
        series_unit="lines",
        queries=traces,
        notes=(
            "Sums GrimoireLab's per-commit ``lines_added`` and "
            "``lines_removed``. Vendored or generated files inflate "
            "this — a one-line refactor can still touch thousands of "
            "lines if a lockfile lives in the repo."
        ),
        unification=(unification),
    )


# ─────────────────────────────────────────────────────────────────────────
#  Phase 6 — six more CHAOSS Level-0 metrics: contributor-cadence
#  partitions (inactive / occasional) and PR-lifecycle counts
#  (accepted / declined / duration / time-to-close).
# ─────────────────────────────────────────────────────────────────────────


# ── Metric 23 · Inactive Contributors ────────────────────────────────────


def _metric_inactive_contributors(
    full: str, canonical_url: str, window_days: int
) -> MetricResult:
    """Distinct authors who *have* contributed to this repo but whose
    most recent commit predates the window. Mirrors the "dormant"
    bucket in ``project_demographics`` as a standalone metric.
    """
    cutoff = _now_minus_days(window_days)
    cutoff_iso = _iso(cutoff)
    cutoff_ms = int(cutoff.timestamp() * 1000)
    unification = (
        "**OpenSearch** composite agg over every author "
        "(``author_uuid``, paginated via ``after_key``) with a "
        "``max(grimoire_creation_date)`` sub-agg. Bucket is "
        "inactive if its max-date predates the cutoff (now − "
        f"{window_days}d), counted client-side."
    )
    traces: list[QueryTrace] = []

    origin = f"https://github.com/{full}"
    body = _author_page_body(_origin_filter(full), last=True)
    body_text = json.dumps(body, indent=2)
    stats = _collect_authors(body)
    if stats is None:
        traces.append(
            _os_no_response(
                f"Last-commit per author on {origin}",
                body_text,
                "git index empty",
                index=_GIT_INDEX,
            )
        )
        return _no_data(
            "inactive_contributors",
            "no data",
            traces,
            notes="No git activity indexed for this repo.",
            unification=unification,
        )

    buckets = stats["authors"]
    inactive = [b for b in buckets if int(b["last"] or 0) < cutoff_ms]
    n_total = len(buckets)
    n_inactive = len(inactive)
    ratio = (n_inactive / n_total) if n_total else 0.0

    traces.append(
        _os_trace(
            f"Authors whose last commit predates {cutoff_iso[:10]}",
            body_text,
            f"{n_inactive} inactive of {n_total} all-time contributors"
            + _author_truncation_note(stats),
            index=_GIT_INDEX,
        )
    )

    examples: list[dict[str, str]] = []
    for b in inactive[:8]:
        ts_s = int(b["last"] or 0) // 1000
        examples.append(
            {
                "label": b["label"] or "(anonymous)",
                "detail": datetime.fromtimestamp(ts_s, tz=timezone.utc)
                .date()
                .isoformat()
                if ts_s
                else "",
                "source": "OpenSearch",
            }
        )

    # Inverse tone — high inactive share is a red flag.
    tone = "good" if ratio < 0.3 else ("warn" if ratio < 0.7 else "danger")
    _pre = _author_recipe_prelude(1, traces[0])
    # The cutoff this card used, as a literal: computing "now − window" when
    # the script runs would count a different set of people on a later day.
    cutoff_note = f"{cutoff_iso}, the window start this card was computed with"
    ic_recipes = _build_recipes(
        label="inactive_contributors",
        traces=traces,
        extracts=[_whole_response()],
        combine={
            "python": (
                _pre["python"] + f"cutoff_ms = {cutoff_ms}  # {cutoff_note}\n"
                "inactive = [a for a in authors if int(a['last'] or 0) < cutoff_ms]\n"
                "headline = len(inactive)"
            ),
            "bash": (
                _pre["bash"] + f"cutoff_ms={cutoff_ms}  # {cutoff_note}\n"
                'headline=$(echo "$authors" | jq --argjson c "$cutoff_ms" '
                "'[.[] | select((.last // 0) < $c)] | length')"
            ),
            "js": (
                _pre["js"] + f"const cutoffMs = {cutoff_ms}; // {cutoff_note}\n"
                "const headline = authors.filter(a => (a.last || 0) < cutoffMs).length;"
            ),
        },
    )

    return MetricResult(
        slug="inactive_contributors",
        value=str(n_inactive),
        label=f"no commit in last {window_label(window_days)}",
        secondary=(
            f"{n_inactive} of {n_total} all-time contributors · {ratio:.0%}"
            + _author_truncation_note(stats)
        ),
        queries=traces,
        examples=examples,
        recipes=ic_recipes,
        visual={"kind": "donut", "fraction": ratio, "tone": tone},
        headline_tone=tone,
        unification=unification,
        notes=(
            "Counts authors who **have** contributed at some point but "
            "whose most recent commit is older than the window. Pair "
            "with ``contributors`` for the live-side balance. A rising "
            "inactive share is a sustainability warning signal."
        ),
    )


# ── Metric 24 · Occasional Contributors ──────────────────────────────────

_OCCASIONAL_THRESHOLD = 4


def _metric_occasional_contributors(
    full: str, canonical_url: str, window_days: int
) -> MetricResult:
    """Authors with ≤ N commits in window — the "drive-by" segment.

    Threshold (4) matches CHAOSS's stock Occasional-Contributors
    definition. Counts distinct authors; a single author with 3
    commits counts once.
    """
    cutoff = _now_minus_days(window_days)
    cutoff_iso = _iso(cutoff)
    traces: list[QueryTrace] = []
    threshold = _OCCASIONAL_THRESHOLD
    unification = (
        f"Composite agg over every author (``author_uuid``, paginated "
        f"via ``after_key``) filtered to the window, then "
        f"a client-side count of authors whose commit count is at "
        f"most {threshold}."
    )

    origin = f"https://github.com/{full}"
    body = _author_page_body(_git_window_query(full, cutoff_iso))
    body_text = json.dumps(body, indent=2)
    stats = _collect_authors(body)
    if stats is None:
        traces.append(
            _os_no_response(
                f"Per-author commit counts on {origin}",
                body_text,
                "git index empty",
                index=_GIT_INDEX,
            )
        )
        return _no_data(
            "occasional_contributors",
            "no data",
            traces,
            notes="No git activity indexed for this repo.",
            unification=unification,
        )

    buckets = stats["authors"]
    occasional = [b for b in buckets if b["doc_count"] <= threshold]
    n_total = len(buckets)
    n_occasional = len(occasional)
    ratio = (n_occasional / n_total) if n_total else 0.0

    traces.append(
        _os_trace(
            f"Authors with ≤ {threshold} commits in last {window_days} d",
            body_text,
            f"{n_occasional} occasional of {n_total} active contributors"
            + _author_truncation_note(stats),
            index=_GIT_INDEX,
        )
    )

    examples: list[dict[str, str]] = []
    for b in occasional[:8]:
        cnt = b["doc_count"]
        examples.append(
            {
                "label": b["label"] or "(anonymous)",
                "detail": _plural(cnt, "commit"),
                "source": "OpenSearch",
            }
        )

    _pre = _author_recipe_prelude(1, traces[0])
    oc_recipes = _build_recipes(
        label="occasional_contributors",
        traces=traces,
        extracts=[_whole_response()],
        combine={
            "python": (
                _pre["python"]
                + f"headline = sum(1 for a in authors if a['doc_count'] <= {threshold})"
            ),
            "bash": (
                _pre["bash"] + 'headline=$(echo "$authors" | jq '
                f"'[.[] | select(.doc_count <= {threshold})] | length')"
            ),
            "js": (
                _pre["js"]
                + f"const headline = authors.filter(a => a.doc_count <= {threshold}).length;"
            ),
        },
    )

    return MetricResult(
        slug="occasional_contributors",
        value=str(n_occasional),
        label=f"≤ {threshold} commits in window",
        secondary=(
            f"{n_occasional} of {n_total} active contributors · {ratio:.0%}"
            + _author_truncation_note(stats)
        ),
        queries=traces,
        examples=examples,
        recipes=oc_recipes,
        unification=unification,
        notes=(
            f"Threshold {threshold} mirrors the CHAOSS catalogue's "
            "**Occasional Contributors** definition (drive-by "
            "contributors). A high occasional-vs-core ratio means "
            "outreach is working but retention isn't."
        ),
    )


# ── Metric · Committers ───────────────────────────────────────────────────


def _metric_committers(full: str, canonical_url: str, window_days: int) -> MetricResult:
    """How many distinct people *committed* code in the window?

    CHAOSS "Committers" — distinct committer identities (``Commit_uuid``) on commits
    GrimoireLab indexed. This is the commit-landing view, deliberately
    narrower than ``contributors`` (which counts ``author_uuid`` and so
    includes people whose patches someone else committed).
    """
    unification = "Distinct committer identities (``Commit_uuid``) on windowed commits via an **OpenSearch** cardinality agg."
    cutoff = _now_minus_days(window_days)
    cutoff_iso = _iso(cutoff)
    traces: list[QueryTrace] = []
    origin = f"https://github.com/{full}"
    # The git backend indexes the clone URL, which usually carries a
    # ``.git`` suffix (``…/dataverse.git``) — ``_origin_filter`` matches
    # both forms so we don't silently miss a repo on the suffix alone.
    body = {
        "size": 0,
        "query": _git_window_query(full, cutoff_iso),
        "aggs": {
            "by_committer": {"cardinality": {"field": "Commit_uuid"}},
            "by_month": _monthly_histogram(
                "grimoire_creation_date",
                {"unique_committers": {"cardinality": {"field": "Commit_uuid"}}},
            ),
        },
    }
    body_text = json.dumps(body, indent=2)
    raw = os_mod._post("/git_*_enriched/_search", body)
    series: list[dict[str, Any]] = []
    if raw is None:
        traces.append(
            _os_no_response(
                f"Distinct committers on {origin}",
                body_text,
                "git index empty",
                index=_GIT_INDEX,
            )
        )
        return _no_data(
            "committers",
            "no data",
            traces,
            notes="No git commits indexed for this repo in the window.",
            unification=unification,
        )

    aggs = raw.get("aggregations") or {}
    n = _agg_value(aggs, "by_committer")
    series = _monthly_series(aggs, lambda b: _agg_value(b, "unique_committers"))
    traces.append(
        _os_trace(
            f"Distinct committers on {origin} since {cutoff_iso[:10]}",
            body_text,
            f"{_plural(n, 'committer')} · {_plural(len(series), 'month')}",
            index=_GIT_INDEX,
        )
    )
    return MetricResult(
        slug="committers",
        value=str(n),
        label=f"committers · last {window_days} days",
        secondary=None,
        queries=traces,
        series=series,
        series_unit="committers",
        notes=(
            "Distinct committer identities (``Commit_uuid``) on commits GrimoireLab "
            "indexed in the window. Committers are whoever landed the "
            "commit — narrower than *contributors* (``author_uuid``), "
            "which also counts authors whose patch someone else committed."
        ),
        unification=(unification),
        headline_tone="info",
    )
