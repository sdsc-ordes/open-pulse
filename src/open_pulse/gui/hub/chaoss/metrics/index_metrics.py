"""Snapshot metrics computed from the GME ``github_repos`` DuckDB index
and the README cards (test coverage prefers its SPARQL triple)."""

from __future__ import annotations


from ...knowledge import stores
from .backends import (
    _README_CARD_ROOT_REL,
    _gh_repos_index_row,
    _parse_test_coverage,
    _read_readme_card,
)
from .model import MetricResult, QueryTrace


def _metric_test_coverage(
    full: str, canonical_url: str, window_days: int
) -> MetricResult:
    """Snapshot: does the project advertise a test-coverage number?

    Preferred source is the GME-extracted ``gme-internal:test_coverage``
    triple in Oxigraph (auto-published when a repo is extracted with the
    develop GME). Until a repo is re-extracted, the hub re-parses the
    GME README card with the extractor's own ``parse_test_coverage``
    rule, so the metric works today and upgrades transparently. CHAOSS
    "Test Coverage". Dynamic codecov/coveralls badges carry no number,
    so they read as "no number" rather than a false zero.
    """
    traces: list[QueryTrace] = []
    pct: str | None = None
    source: str | None = None

    # 1) Authoritative — the GME-extracted gme-internal:test_coverage triple.
    sparql = (
        "# Coverage % the GME parsed from the README, promoted to the graph\n"
        "# as a gme-internal triple (auto-published with include_internal_fields).\n"
        "PREFIX pulse: <https://open-pulse.epfl.ch/ontology#>\n"
        "PREFIX gme:   <https://openpulse.science/git-metadata-extractor#>\n"
        "SELECT ?coverage WHERE {\n"
        f"  ?repo pulse:githubRepositoryHandle {stores.sparql_str(full)} ;\n"
        "        gme:test_coverage ?coverage .\n"
        "} LIMIT 1"
    )
    try:
        rows = stores.sparql_select(sparql)
        if rows:
            pct = str(rows[0]["coverage"]["value"]).strip()
            source = "graph"
        traces.append(
            QueryTrace(
                store="SPARQL",
                engine="sparql",
                title=f"GME test-coverage triple for {full}",
                query=sparql,
                result_summary=(
                    pct
                    if pct
                    else "no triple yet (repo not re-extracted with develop GME)"
                ),
            )
        )
    except Exception as exc:  # noqa: BLE001
        traces.append(
            QueryTrace(
                store="SPARQL",
                engine="sparql",
                title=f"GME test-coverage triple for {full}",
                query=sparql,
                result_summary="error",
                error=str(exc),
            )
        )

    # 2) Fallback — re-parse the README card with the GME's own rule.
    if pct is None:
        row, _ = _gh_repos_index_row(full)
        readme_path = (row or {}).get("readme_path") or f"{full}/README.md"
        readme = _read_readme_card(readme_path)
        card_sql = (
            f"-- README card: <data>/{_README_CARD_ROOT_REL}/{readme_path}\n"
            "-- parse_test_coverage(readme): shields.io 'coverage-NN%' badge "
            "or text 'coverage: NN%'"
        )
        traces.append(
            QueryTrace(
                store="Index · README card",
                engine="readme",
                title=f"README-card coverage parse for {full}",
                query=card_sql,
                result_summary="card read" if readme is not None else "no README card",
            )
        )
        if readme is not None:
            pct = _parse_test_coverage(readme)
            if pct:
                source = "readme"

    if pct is None:
        return MetricResult(
            slug="test_coverage",
            value="—",
            label="no coverage number",
            secondary=None,
            queries=traces,
            notes=(
                "No static coverage percentage in the GME graph or the "
                "README. Dynamic codecov/coveralls badges carry no number "
                "in the markup — those read as no-number (matching the "
                "GME's deterministic parser), not 0%."
            ),
            unification=(
                "Prefer ``gme-internal:test_coverage`` from the graph; fall "
                "back to the GME ``parse_test_coverage`` rule over the "
                "README card."
            ),
        )

    try:
        frac: float | None = int(pct.rstrip("%")) / 100.0
    except ValueError:
        frac = None
    tone = (
        "good"
        if frac is not None and frac >= 0.8
        else ("warn" if frac is not None and frac >= 0.5 else "danger")
    )
    src_label = "GME graph" if source == "graph" else "README parse (pre-re-extract)"
    return MetricResult(
        slug="test_coverage",
        value=pct,
        label="declared test coverage",
        secondary=f"source: {src_label}",
        queries=traces,
        visual=(
            {"kind": "donut", "fraction": min(frac, 1.0), "tone": tone}
            if frac is not None
            else None
        ),
        notes=(
            "Static test-coverage percentage. Preferred source is the "
            "GME-extracted ``gme-internal:test_coverage`` triple; until a "
            "repo is re-extracted with the develop GME, the hub re-parses "
            "the README card with the GME's own rule. Dynamic badges with "
            "no embedded number read as no-number, not 0%."
        ),
        unification=(
            "Prefer ``gme-internal:test_coverage`` (SPARQL); fall back to "
            "the GME ``parse_test_coverage`` rule over the README card."
        ),
        headline_tone=tone,
    )


def _metric_docs_discoverability(
    full: str, canonical_url: str, window_days: int
) -> MetricResult:
    """Snapshot: can a newcomer actually find the docs?

    Scores four discoverability signals extracted by the GME into the
    ``github_repos`` index — a README, a homepage / docs link, a wiki,
    and a GitHub Pages site. CHAOSS "Documentation Discoverability".
    """
    row, sql = _gh_repos_index_row(full)
    trace = QueryTrace(
        store="Index · github_repos",
        engine="duckdb",
        title=f"Documentation signals for {full}",
        query=sql,
        result_summary="1 row" if row else "no row",
    )
    if row is None:
        return MetricResult(
            slug="docs_discoverability",
            value="—",
            label="repo not in index",
            secondary=None,
            queries=[trace],
            notes="No row in the github_repos index for this repository.",
        )

    homepage = (row.get("homepage") or "").strip()
    signals = [
        ("README", bool(row.get("readme_path"))),
        ("Homepage / docs link", bool(homepage)),
        ("Wiki", row.get("has_wiki", False)),
        ("Pages site", row.get("has_pages", False)),
    ]
    present = [name for name, ok in signals if ok]
    total = len(signals)
    n = len(present)
    fraction = n / total
    tone = "good" if n >= 3 else "warn" if n >= 1 else "danger"
    return MetricResult(
        slug="docs_discoverability",
        value=f"{n}/{total}",
        label="documentation signals present",
        secondary=(", ".join(present) or "none"),
        queries=[trace],
        examples=[
            {"signal": name, "present": "yes" if ok else "no"} for name, ok in signals
        ],
        visual={"kind": "donut", "fraction": fraction, "tone": tone},
        notes=(
            "Four discoverability signals from the GME-extracted "
            "metadata: a README file, a homepage / documentation link, "
            "a project wiki, and a GitHub Pages site. A high score means "
            "a newcomer can find the docs without reading the source."
        ),
        unification=(
            "Fraction of four boolean signals present "
            "(README · homepage · wiki · pages)."
        ),
        headline_tone=tone,
    )


# ── Metric · License Coverage ─────────────────────────────────────────────


def _metric_license_coverage(
    full: str, canonical_url: str, window_days: int
) -> MetricResult:
    """Snapshot: does the repo carry a declared license?

    Repo-level this is a 0/1 — a declared SPDX license or none. The
    value comes into its own at *project* scope, where the mean across
    member repos reads as "share of repositories with a declared
    license". CHAOSS "License Coverage".
    """
    row, sql = _gh_repos_index_row(full)
    trace = QueryTrace(
        store="Index · github_repos",
        engine="duckdb",
        title=f"Declared license for {full}",
        query=sql,
        result_summary="1 row" if row else "no row",
    )
    if row is None:
        return MetricResult(
            slug="license_coverage",
            value="—",
            label="repo not in index",
            secondary=None,
            queries=[trace],
            notes="No row in the github_repos index for this repository.",
        )

    spdx = (row.get("license_spdx") or "").strip()
    has = bool(spdx)
    return MetricResult(
        slug="license_coverage",
        value=spdx if has else "✗",
        label="declared license" if has else "no declared license",
        secondary=None,
        queries=[trace],
        visual={
            "kind": "donut",
            "fraction": 1.0 if has else 0.0,
            "tone": "good" if has else "danger",
        },
        notes=(
            "Whether the repository declares a license (SPDX id from the "
            "GME ``license_spdx`` field). Per-repo it's yes/no; across a "
            "project the mean is the share of repositories that declare "
            "a license. Per-*file* coverage needs file-level scanning, "
            "which isn't collected — this is the repo-level signal."
        ),
        unification="1 if ``license_spdx`` is set, else 0; project mean = coverage.",
        headline_tone="good" if has else "warn",
    )
