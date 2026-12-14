"""Snapshot metrics computed from the graph stores alone (SPARQL /
Neo4j)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from ...knowledge import stores
from ...knowledge.stores import _from_gh_url, _to_gh_url
from .backends import (
    _cypher_str,
    _neo4j_repo_run,
)
from .model import MetricResult, QueryTrace
from .recipes import _build_recipes


# ── Metric 3 · Technical Fork ─────────────────────────────────────────────


def _metric_technical_fork(
    full: str, canonical_url: str, window_days: int
) -> MetricResult:
    """Snapshot: how many forks exist? Two views — the *observed* fork
    count from inbound FORK_OF edges in Neo4j, and the GitHub-reported
    count materialised as ``pulse:githubRepoForks`` in the RDF graph.
    """
    traces: list[QueryTrace] = []
    tf_recipes = None
    values: dict[str, int | None] = {"neo4j": None, "sparql": None}

    # ── Neo4j — inbound FORK_OF edges actually observed ──────────────
    cypher = (
        "// Inbound FORK_OF edges into the repo. Counts the forks the\n"
        "// crawler has actually visited — typically smaller than the\n"
        "// GitHub-reported total because not every fork is interesting\n"
        "// enough to enqueue.\n"
        f"MATCH (fork:Repo)-[:FORK_OF]->(r:Repo {{full_name: {_cypher_str(_to_gh_url(full))}}})\n"
        "RETURN count(DISTINCT fork) AS observed_forks"
    )
    try:
        rows = _neo4j_repo_run(cypher, full)
        n = int(rows[0].get("observed_forks") or 0) if rows else 0
        values["neo4j"] = n
        traces.append(
            QueryTrace(
                store="Neo4j",
                engine="cypher",
                title=f"Forks observed in graph for {full}",
                query=cypher,
                result_summary=f"{n} forks in graph",
            )
        )
    except Exception as exc:  # noqa: BLE001
        traces.append(
            QueryTrace(
                store="Neo4j",
                engine="cypher",
                title=f"Forks observed in graph for {full}",
                query=cypher,
                result_summary="error",
                error=str(exc),
            )
        )

    # ── SPARQL — what GitHub said the fork count was at crawl time ──
    sparql = (
        "# pulse:githubRepoForks is the value GitHub reported when the\n"
        "# metadata extractor last ran — it can be higher than the\n"
        "# observed-fork count if the crawler hasn't enqueued every\n"
        "# fork.\n"
        "PREFIX pulse: <https://open-pulse.epfl.ch/ontology#>\n"
        "SELECT ?forks WHERE {\n"
        f"  ?repo pulse:githubRepositoryHandle {stores.sparql_str(full)} ;\n"
        "        pulse:githubRepoForks ?forks .\n"
        "}"
    )
    try:
        rows = stores.sparql_select(sparql)
        if rows:
            n = int(rows[0]["forks"]["value"])
            values["sparql"] = n
            traces.append(
                QueryTrace(
                    store="SPARQL",
                    engine="sparql",
                    title=f"GitHub-reported fork count for {full}",
                    query=sparql,
                    result_summary=f"{n} forks (GitHub)",
                )
            )
        else:
            traces.append(
                QueryTrace(
                    store="SPARQL",
                    engine="sparql",
                    title=f"GitHub-reported fork count for {full}",
                    query=sparql,
                    result_summary="no triple matched",
                )
            )
    except Exception as exc:  # noqa: BLE001
        traces.append(
            QueryTrace(
                store="SPARQL",
                engine="sparql",
                title=f"GitHub-reported fork count for {full}",
                query=sparql,
                result_summary="error",
                error=str(exc),
            )
        )

    headline = next(
        (values[k] for k in ("sparql", "neo4j") if values[k] is not None), None
    )
    if headline is None:
        return MetricResult(
            recipes=tf_recipes,
            slug="technical_fork",
            value="—",
            label="no fork data",
            secondary=None,
            queries=traces,
            notes="No fork count available from either store.",
            unification=(
                "**SPARQL** GitHub-reported takes precedence; **Neo4j** in-graph observed-fork count is shown as a secondary signal."
            ),
        )
    bits = []
    if values["sparql"] is not None:
        bits.append(f"GitHub-reported: {values['sparql']}")
    if values["neo4j"] is not None:
        bits.append(f"in graph: {values['neo4j']}")

    tf_recipes = _build_recipes(
        label="technical_fork",
        traces=traces,
        extracts=[
            {
                "python": "r1['rows'][0][0] if r1.get('rows') else 0",
                "bash": ".rows[0][0] // 0",
                "js": "(r1.rows && r1.rows[0]) ? r1.rows[0][0] : 0",
            },
            {
                "python": "int(r2['rows'][0][0]) if r2.get('rows') and r2['rows'] else 0",
                "bash": ".rows[0][0] | tonumber? // 0",
                "js": "(r2.rows && r2.rows[0]) ? Number(r2.rows[0][0]) : 0",
            },
        ],
        combine={
            "python": "headline = v2 if v2 else v1",
            "bash": 'if [ "$v2" != "0" ]; then headline=$v2; else headline=$v1; fi',
            "js": "const headline = v2 || v1;",
        },
    )
    return MetricResult(
        recipes=tf_recipes,
        slug="technical_fork",
        value=str(headline),
        label="forks (GitHub-reported)",
        secondary=" · ".join(bits),
        queries=traces,
        notes=(
            "A snapshot, not a time-series. The GitHub-reported count "
            "(SPARQL) is authoritative; the Neo4j count is the subset "
            "the crawler has actually enqueued and walked."
        ),
    )


# ── Metric 4 · Licenses Declared ──────────────────────────────────────────


def _metric_licenses(full: str, canonical_url: str, window_days: int) -> MetricResult:
    """FAIR/quality snapshot: does the repo declare a license, and
    which one(s)?
    """
    traces: list[QueryTrace] = []
    lic_recipes = None

    sparql = (
        "# Pulls every schema:license object attached to the repo. The\n"
        "# value is an IRI (e.g. https://spdx.org/licenses/MIT.html) or\n"
        "# a string from the GitHub API when the gimie extractor\n"
        "# couldn't normalise it.\n"
        "PREFIX schema: <http://schema.org/>\n"
        "PREFIX pulse:  <https://open-pulse.epfl.ch/ontology#>\n"
        "SELECT DISTINCT ?license WHERE {\n"
        f"  ?repo pulse:githubRepositoryHandle {stores.sparql_str(full)} ;\n"
        "        schema:license ?license .\n"
        "}"
    )
    licenses: list[str] = []
    try:
        rows = stores.sparql_select(sparql)
        licenses = [r["license"]["value"] for r in rows]
        traces.append(
            QueryTrace(
                store="SPARQL",
                engine="sparql",
                title=f"License IRIs / strings declared for {full}",
                query=sparql,
                result_summary=(
                    f"{len(licenses)} declared license"
                    + ("s" if len(licenses) != 1 else "")
                ),
            )
        )
    except Exception as exc:  # noqa: BLE001
        traces.append(
            QueryTrace(
                store="SPARQL",
                engine="sparql",
                title=f"License IRIs / strings declared for {full}",
                query=sparql,
                result_summary="error",
                error=str(exc),
            )
        )

    if not licenses:
        return MetricResult(
            recipes=lic_recipes,
            slug="licenses_declared",
            value="✗",
            label="no license declared",
            secondary=None,
            queries=traces,
            notes=(
                "An undeclared license isn't the same as 'no license' — "
                "it just means the metadata extractor didn't find one. "
                "Triggering enrichment may surface it."
            ),
            unification=(
                "Presence flag: ✓ if **SPARQL** returns ≥ 1 `schema:license` triple, ✗ otherwise."
            ),
        )

    display = ", ".join(_short_license(lic) for lic in licenses[:3])
    if len(licenses) > 3:
        display += f", +{len(licenses) - 3}"

    lic_recipes = _build_recipes(
        label="licenses_declared",
        traces=traces,
        extracts=[
            {
                "python": "[row[0] for row in r1.get('rows', [])]",
                "bash": "[.rows[][0]]",
                "js": "(r1.rows || []).map(row => row[0])",
            },
        ],
        combine={
            "python": "headline = '✓' if v1 else '✗'",
            "bash": 'if [ "$(echo "$v1" | jq length)" -gt 0 ]; then headline="✓"; else headline="✗"; fi',
            "js": "const headline = v1.length ? '✓' : '✗';",
        },
    )
    return MetricResult(
        recipes=lic_recipes,
        slug="licenses_declared",
        value="✓",
        label=display,
        secondary=f"{len(licenses)} declared",
        queries=traces,
        examples=[
            {"label": _short_license(lic), "detail": lic, "source": "SPARQL"}
            for lic in licenses
        ],
        notes=(
            "Snapshot — the SPARQL store keeps the latest crawl's "
            "license triple. Re-enriching this repo will update it. "
            "A ✓ here doesn't guarantee the license is OSI-approved "
            "(that's a separate CHAOSS metric)."
        ),
    )


# ── Metric 6 · Project Popularity (stars + forks + dependents) ──────────


def _metric_project_popularity(
    full: str, canonical_url: str, window_days: int
) -> MetricResult:
    """Composite popularity snapshot: stars, forks, and — importantly
    for the academic context — the *dependents* count from the
    DEPENDS_ON edges Neo4j keeps. CHAOSS doesn't single out dependents
    as a metric of its own, but they're the closest signal we have to
    "how much software is built on top of this".
    """
    traces: list[QueryTrace] = []
    stars: int | None = None
    forks: int | None = None
    dependents: int = 0
    dependent_names: list[str] = []

    # ── SPARQL — stars + forks in one shot ───────────────────────────
    sparql = (
        "# githubRepoStars + githubRepoForks come from the metadata\n"
        "# extractor and reflect the most recent crawl. They are\n"
        "# snapshots, not series.\n"
        "PREFIX pulse: <https://open-pulse.epfl.ch/ontology#>\n"
        "SELECT ?stars ?forks WHERE {\n"
        f"  ?repo pulse:githubRepositoryHandle {stores.sparql_str(full)} .\n"
        "  OPTIONAL { ?repo pulse:githubRepoStars ?stars }\n"
        "  OPTIONAL { ?repo pulse:githubRepoForks ?forks }\n"
        "}"
    )
    try:
        rows = stores.sparql_select(sparql)
        if rows:
            stars = int(rows[0]["stars"]["value"]) if rows[0].get("stars") else None
            forks = int(rows[0]["forks"]["value"]) if rows[0].get("forks") else None
            traces.append(
                QueryTrace(
                    store="SPARQL",
                    engine="sparql",
                    title=f"Stars + fork count for {full}",
                    query=sparql,
                    result_summary=f"{stars or 0} stars · {forks or 0} forks",
                )
            )
        else:
            traces.append(
                QueryTrace(
                    store="SPARQL",
                    engine="sparql",
                    title=f"Stars + fork count for {full}",
                    query=sparql,
                    result_summary="repo not in graph",
                )
            )
    except Exception as exc:  # noqa: BLE001
        traces.append(
            QueryTrace(
                store="SPARQL",
                engine="sparql",
                title=f"Stars + fork count for {full}",
                query=sparql,
                result_summary="error",
                error=str(exc),
            )
        )

    # ── Neo4j — DEPENDS_ON dependents ────────────────────────────────
    cypher = (
        "// Inbound DEPENDS_ON edges into the target repo. Each edge is\n"
        "// a separate repository that lists this one in its manifest.\n"
        "// The crawler resolves manifests opportunistically, so this\n"
        "// is a lower bound — the *observed* dependent count.\n"
        f"MATCH (dep:Repo)-[:DEPENDS_ON]->(r:Repo {{full_name: {_cypher_str(_to_gh_url(full))}}})\n"
        "RETURN dep.full_name AS dependent\n"
        "ORDER BY dependent\n"
        "LIMIT 20"
    )
    try:
        rows = _neo4j_repo_run(cypher, full)
        # ``dep.full_name`` arrives URL-prefixed; strip back to the bare
        # ``owner/repo`` form for human-readable display in the examples
        # list below.
        dependent_names = [
            _from_gh_url(r["dependent"]) for r in rows if r.get("dependent")
        ]
        # Count again without the LIMIT for an accurate total.
        count_cypher = (
            "// Total inbound DEPENDS_ON count (no limit).\n"
            f"MATCH (dep:Repo)-[:DEPENDS_ON]->(r:Repo {{full_name: {_cypher_str(_to_gh_url(full))}}})\n"
            "RETURN count(DISTINCT dep) AS n"
        )
        count_rows = _neo4j_repo_run(count_cypher, full)
        dependents = int(count_rows[0].get("n") or 0) if count_rows else 0
        traces.append(
            QueryTrace(
                store="Neo4j",
                engine="cypher",
                title=f"Top-20 dependents of {full}",
                query=cypher,
                result_summary=f"{dependents} total dependents in graph",
            )
        )
    except Exception as exc:  # noqa: BLE001
        traces.append(
            QueryTrace(
                store="Neo4j",
                engine="cypher",
                title=f"Top-20 dependents of {full}",
                query=cypher,
                result_summary="error",
                error=str(exc),
            )
        )

    # Headline: stars when known (universally recognised), else the
    # dependent count, else forks.
    if stars is not None:
        headline = str(stars)
        label = "stars"
    elif dependents:
        headline = str(dependents)
        label = "dependents"
    elif forks is not None:
        headline = str(forks)
        label = "forks"
    else:
        headline = "—"
        label = "no popularity signal"

    bits: list[str] = []
    if stars is not None:
        bits.append(f"⭐ {stars} stars")
    if forks is not None:
        bits.append(f"⑂ {forks} forks")
    if dependents:
        bits.append(f"↘ {dependents} dependents")

    # Three-tile mini stat row so each component is glanceable.
    tiles = []
    if stars is not None:
        tiles.append({"label": "stars", "value": stars, "icon": "★", "tone": "warn"})
    if forks is not None:
        tiles.append({"label": "forks", "value": forks, "icon": "⑂", "tone": "info"})
    if dependents:
        tiles.append(
            {"label": "dependents", "value": dependents, "icon": "↘", "tone": "good"}
        )

    popularity_recipes = _build_recipes(
        label="project_popularity",
        traces=traces,
        extracts=[
            # trace 1 — SPARQL stars + forks (two columns, ?stars + ?forks)
            {
                "python": "(int(r1['rows'][0][0]) if r1.get('rows') and r1['rows'][0][0] is not None else None,"
                " int(r1['rows'][0][1]) if r1.get('rows') and r1['rows'][0][1] is not None else None)",
                "bash": "[(.rows[0][0] // 0), (.rows[0][1] // 0)]",
                "js": "[r1.rows?.[0]?.[0] != null ? Number(r1.rows[0][0]) : null,"
                "  r1.rows?.[0]?.[1] != null ? Number(r1.rows[0][1]) : null]",
            },
            # trace 2 — Neo4j list of dependents (top 20)
            {
                "python": "[row[0] for row in r2.get('rows', [])]",
                "bash": "[.rows[][0]]",
                "js": "(r2.rows ?? []).map(row => row[0])",
            },
        ],
        combine={
            "python": (
                "stars, forks = v1\n"
                "dependents = len(v2)\n"
                "headline = stars if stars is not None else (dependents or forks or 0)"
            ),
            "bash": (
                "stars=$(echo \"$v1\" | jq '.[0]'); forks=$(echo \"$v1\" | jq '.[1]')\n"
                "dependents=$(echo \"$v2\" | jq 'length')\n"
                'if [ "$stars" != "0" ] && [ "$stars" != "null" ]; then headline=$stars;\n'
                'elif [ "$dependents" != "0" ];                  then headline=$dependents;\n'
                "else                                                  headline=$forks; fi"
            ),
            "js": (
                "const [stars, forks] = v1;\n"
                "const dependents = v2.length;\n"
                "const headline = stars ?? dependents ?? forks ?? 0;"
            ),
        },
    )
    return MetricResult(
        slug="project_popularity",
        value=headline,
        label=label,
        recipes=popularity_recipes,
        secondary=" · ".join(bits) if bits else None,
        queries=traces,
        examples=[
            {"label": name, "detail": "depends on this repo", "source": "Neo4j"}
            for name in dependent_names[:8]
        ],
        visual={"kind": "stat_tiles", "tiles": tiles},
        notes=(
            "Snapshot. Stars and forks come from the latest metadata "
            "crawl; the dependents count comes from inbound DEPENDS_ON "
            "edges resolved from package manifests (npm, pypi, cargo, "
            "go.mod, …) — only as complete as the crawl pipeline that "
            "extracted them."
        ),
    )


# ── Metric 7 · Programming Language Distribution ────────────────────────


def _metric_languages(full: str, canonical_url: str, window_days: int) -> MetricResult:
    """Which programming languages does the repo declare? The metadata
    extractor stores one ``schema:programmingLanguage`` triple per
    detected language, so this is a simple set query.
    """
    traces: list[QueryTrace] = []
    pl_recipes = None
    languages: list[str] = []

    sparql = (
        "# Every detected language for the repo. The metadata extractor\n"
        "# emits one triple per language (no relative-weight data yet),\n"
        "# so this is a presence-set, not a distribution.\n"
        "PREFIX schema: <http://schema.org/>\n"
        "PREFIX pulse:  <https://open-pulse.epfl.ch/ontology#>\n"
        "SELECT DISTINCT ?lang WHERE {\n"
        f"  ?repo pulse:githubRepositoryHandle {stores.sparql_str(full)} ;\n"
        "        schema:programmingLanguage ?lang .\n"
        "}\n"
        "ORDER BY ?lang"
    )
    try:
        rows = stores.sparql_select(sparql)
        languages = [r["lang"]["value"] for r in rows]
        traces.append(
            QueryTrace(
                store="SPARQL",
                engine="sparql",
                title=f"Programming languages declared for {full}",
                query=sparql,
                result_summary=f"{len(languages)} language"
                + ("s" if len(languages) != 1 else ""),
            )
        )
    except Exception as exc:  # noqa: BLE001
        traces.append(
            QueryTrace(
                store="SPARQL",
                engine="sparql",
                title=f"Programming languages declared for {full}",
                query=sparql,
                result_summary="error",
                error=str(exc),
            )
        )

    if not languages:
        return MetricResult(
            recipes=pl_recipes,
            slug="programming_languages",
            value="—",
            label="no language declared",
            secondary=None,
            queries=traces,
            notes=(
                "The metadata extractor didn't surface any language "
                "for this repo. Re-running enrichment will refresh "
                "the triples."
            ),
            unification=(
                "Distinct `schema:programmingLanguage` triples in **SPARQL** (presence, not byte share — that's a Phase-3 ontology upgrade)."
            ),
        )

    pl_recipes = _build_recipes(
        label="programming_languages",
        traces=traces,
        extracts=[
            {
                "python": "[row[0] for row in r1.get('rows', [])]",
                "bash": "[.rows[][0]]",
                "js": "(r1.rows || []).map(row => row[0])",
            },
        ],
        combine={
            "python": "headline = len(v1)",
            "bash": 'headline=$(echo "$v1" | jq length)',
            "js": "const headline = v1.length;",
        },
    )
    return MetricResult(
        recipes=pl_recipes,
        slug="programming_languages",
        value=str(len(languages)),
        label="languages",
        secondary=None,
        queries=traces,
        examples=[
            {"label": lang, "detail": "", "source": "SPARQL"} for lang in languages
        ],
        visual={"kind": "pill_cloud", "pills": languages},
        notes=(
            "Snapshot. The current ontology stores languages as a flat "
            "set — no per-language size weighting. The CHAOSS "
            "'Programming Language Distribution' spec wants byte-level "
            "shares; that's Phase 3 once the extractor emits them."
        ),
    )


# ── Metric 10 · Organizational Diversity ────────────────────────────────


def _metric_org_diversity(
    full: str, canonical_url: str, window_days: int
) -> MetricResult:
    """How many distinct organisations does the contributor pool span?

    We use Path 1 — the ``pulse:ownedBy`` ownership chain — exclusively.
    Path 2 (Person → ``org:hasMembership`` → Org → ``schema:name``)
    pulls in self-declared affiliation strings whose canonicalisation
    is still upstream of SortingHat; "Swiss Data Science Center" vs
    "Swiss Data Science Centre" and SDSC-acronym collisions made the
    headline overcount. Ownership handles are GitHub-issued
    identifiers, no duplicates by construction.

    Concretely: count the distinct organisations that own *any*
    repository a contributor of this repo also touches. That's a
    "where do these people work, GitHub-wise" view, derived purely
    from clean ownership edges.
    """
    traces: list[QueryTrace] = []
    od_recipes = None
    org_names: list[str] = []
    org_count = 0

    sparql = (
        "# Path 1 — pure ``pulse:ownedBy`` ownership chain.\n"
        "# Each contributor of THIS repo contributes to other repos\n"
        "# too; each of those other repos has an org:Organization\n"
        "# owner (clean GitHub handle, no duplicates). Count distinct.\n"
        "PREFIX schema: <http://schema.org/>\n"
        "PREFIX pulse:  <https://open-pulse.epfl.ch/ontology#>\n"
        "PREFIX org:    <http://www.w3.org/ns/org#>\n"
        "SELECT ?orgName (COUNT(DISTINCT ?person) AS ?n) WHERE {\n"
        f"  ?repo pulse:githubRepositoryHandle {stores.sparql_str(full)} .\n"
        "  ?person pulse:hasContribution ?c1 .\n"
        "  ?c1 pulse:contributionTo ?repo .\n"
        "  ?person pulse:hasContribution ?c2 .\n"
        "  ?c2 pulse:contributionTo ?otherRepo .\n"
        "  ?otherRepo pulse:ownedBy ?org .\n"
        "  ?org a org:Organization ;\n"
        "       schema:name ?orgName .\n"
        "}\n"
        "GROUP BY ?orgName\n"
        "ORDER BY DESC(?n) ?orgName"
    )
    try:
        rows = stores.sparql_select(sparql)
        # rows look like [{"orgName": {"value": "..."}, "n": {"value": "..."}}, …]
        org_names = [r["orgName"]["value"] for r in rows]
        org_count = len(org_names)
        traces.append(
            QueryTrace(
                store="SPARQL",
                engine="sparql",
                title=f"Distinct ownership orgs reachable from {full} contributors",
                query=sparql,
                result_summary=f"{org_count} distinct organisation"
                + ("s" if org_count != 1 else ""),
            )
        )
    except Exception as exc:  # noqa: BLE001
        traces.append(
            QueryTrace(
                store="SPARQL",
                engine="sparql",
                title=f"Distinct ownership orgs reachable from {full} contributors",
                query=sparql,
                result_summary="error",
                error=str(exc),
            )
        )

    if org_count == 0:
        return MetricResult(
            recipes=od_recipes,
            slug="org_diversity",
            value="—",
            label="no organisations reachable",
            secondary=None,
            queries=traces,
            notes=(
                "No contributor of this repo owns or contributes to "
                "any other repo whose owner is an ``org:Organization``. "
                "For a personal-account repo with no cross-org "
                "contribution, this is the expected zero."
            ),
            unification=(
                "Distinct organisations reachable from the repo's "
                "contributors via the **Path-1** ownership chain: "
                "`Contributor → other repos they touch → pulse:ownedBy → Org`."
            ),
        )

    od_recipes = _build_recipes(
        label="org_diversity",
        traces=traces,
        extracts=[
            {
                "python": "[row[0] for row in r1.get('rows', [])]",
                "bash": "[.rows[][0]]",
                "js": "(r1.rows || []).map(row => row[0])",
            },
        ],
        combine={
            "python": "headline = len(v1)",
            "bash": 'headline=$(echo "$v1" | jq length)',
            "js": "const headline = v1.length;",
        },
    )
    return MetricResult(
        recipes=od_recipes,
        slug="org_diversity",
        value=str(org_count),
        label="ownership orgs reachable",
        secondary=", ".join(org_names[:5])
        + (f", +{org_count - 5}" if org_count > 5 else ""),
        queries=traces,
        examples=[{"label": n, "detail": "", "source": "SPARQL"} for n in org_names],
        notes=(
            "Snapshot. Counts distinct ``org:Organization`` entities "
            "that own any repository the contributors of *this* repo "
            "also work on. CHAOSS reads this as a sustainability "
            "signal: a high number = the project's contributor base "
            "spans many GitHub organisations.\n\n"
            "Uses **Path 1** (ownership) only — the affiliation chain "
            "via ``org:hasMembership`` produced noisier counts because "
            "self-declared institutional names are not yet "
            "canonicalised upstream."
        ),
        unification=(
            "Distinct organisations reachable from the repo's "
            "contributors via the **Path-1** ownership chain: "
            "`Contributor → other repos they touch → pulse:ownedBy → Org`. "
            "Ignores self-declared affiliations (Path 2) until upstream "
            "name-canonicalisation lands."
        ),
    )


def _short_license(iri: str) -> str:
    """Squeeze an SPDX IRI down to its short id where possible."""
    if "/" not in iri:
        return iri
    tail = iri.rstrip("/").rsplit("/", 1)[-1]
    return tail.replace(".html", "").replace(".json", "")


# ── Metric 5 · Academic OS Project Impact ────────────────────────────────


def _metric_academic_impact(
    full: str, canonical_url: str, window_days: int
) -> MetricResult:
    """Academic-impact proxy via the SPARQL graph.

    The current ontology has no direct article→repo predicate (e.g.
    schema:isBasedOn / schema:codeRepository / schema:citation are
    not emitted), so we lean on the strongest indirect link the data
    plane gives us: a *shared author*. We list ScholarlyArticles
    whose schema:author also has a pulse:hasContribution to the
    target repo. That answers the question "what academic work has
    the contributor community published?" — a weaker but transparent
    stand-in for "what cites the software".

    No vector store / RAG. Everything is reproducible by pasting the
    query into the ``/databases`` console.
    """
    traces: list[QueryTrace] = []
    ai_recipes = None

    sparql = (
        "# Shared-author chain: scholarly articles whose author has\n"
        "# contributed to the target repo. The OPTIONAL clauses pull\n"
        "# title and publication date so the examples row stays\n"
        "# readable and the secondary line can show the year span.\n"
        "PREFIX schema: <http://schema.org/>\n"
        "PREFIX pulse:  <https://open-pulse.epfl.ch/ontology#>\n"
        "SELECT DISTINCT ?article ?title ?datePublished WHERE {\n"
        f"  ?repo pulse:githubRepositoryHandle {stores.sparql_str(full)} .\n"
        "  ?person pulse:hasContribution ?contrib .\n"
        "  ?contrib pulse:contributionTo ?repo .\n"
        "  ?article a schema:ScholarlyArticle ;\n"
        "           schema:author ?person .\n"
        "  OPTIONAL { ?article schema:name ?title }\n"
        "  OPTIONAL { ?article schema:datePublished ?datePublished }\n"
        "}\n"
        "ORDER BY DESC(?datePublished)"
    )
    rows: list[dict[str, Any]] = []
    try:
        rows = stores.sparql_select(sparql) or []
        traces.append(
            QueryTrace(
                store="SPARQL",
                engine="sparql",
                title=f"Scholarly articles authored by contributors of {full}",
                query=sparql,
                result_summary=f"{len(rows)} article" + ("s" if len(rows) != 1 else ""),
            )
        )
    except Exception as exc:  # noqa: BLE001
        traces.append(
            QueryTrace(
                store="SPARQL",
                engine="sparql",
                title=f"Scholarly articles authored by contributors of {full}",
                query=sparql,
                result_summary="error",
                error=str(exc),
            )
        )

    if not rows:
        return MetricResult(
            recipes=ai_recipes,
            slug="academic_impact",
            value="0",
            label="no linked academic articles",
            secondary=None,
            queries=traces,
            notes=(
                "The current ontology has no direct article ↔ repo "
                "predicate, so this metric uses a shared-author chain: "
                "papers whose author also has a pulse:hasContribution "
                "to this repo. A zero can mean the contributors haven't "
                "linked publications in Infoscience, the publications "
                "are crawled but with un-matched author IDs, or simply "
                "that there are none. It does NOT mean no paper cites "
                "the software."
            ),
            unification=(
                "Count of **SPARQL** shared-author chain results: `Article → schema:author → Person → pulse:hasContribution → Repo` (no direct article↔repo predicate exists yet)."
            ),
        )

    examples: list[dict[str, str]] = []
    for r in rows[:8]:
        title = (r.get("title") or {}).get("value") or "(no title)"
        date = ((r.get("datePublished") or {}).get("value") or "")[:10]
        examples.append(
            {
                "label": title[:90],
                "detail": date,
                "source": "SPARQL",
            }
        )

    years: list[str] = []
    for r in rows:
        v = (r.get("datePublished") or {}).get("value") or ""
        if len(v) >= 4 and v[:4].isdigit():
            years.append(v[:4])
    span = ""
    yearly_series: list[dict[str, Any]] = []
    if years:
        yrs = sorted(years)
        span = f"{yrs[0]} → {yrs[-1]}" if yrs[0] != yrs[-1] else yrs[0]
        # Build a contiguous year-by-year series so the sparkline
        # reflects gaps (no-publication years) instead of compressing
        # them out.
        from collections import Counter

        counts = Counter(yrs)
        first_y, last_y = int(yrs[0]), int(yrs[-1])
        for y in range(first_y, last_y + 1):
            yearly_series.append({"date": str(y), "value": counts.get(str(y), 0)})

    ai_recipes = _build_recipes(
        label="academic_impact",
        traces=traces,
        extracts=[
            {
                "python": "len(r1.get('rows', []))",
                "bash": "[.rows[]] | length",
                "js": "(r1.rows || []).length",
            },
        ],
        combine={
            "python": "headline = v1",
            "bash": "headline=$v1",
            "js": "const headline = v1;",
        },
    )
    return MetricResult(
        recipes=ai_recipes,
        slug="academic_impact",
        value=str(len(rows)),
        label="papers by contributors",
        secondary=(f"publication span: {span}" if span else None),
        series=yearly_series,
        series_unit="papers",
        queries=traces,
        examples=examples,
        notes=(
            "Proxy metric: scholarly articles whose authors have a "
            "pulse:hasContribution to this repo. Computed entirely in "
            "SPARQL — no vector search, no RAG. Once the ontology "
            "emits a direct article↔repo predicate (schema:isBasedOn / "
            "schema:codeRepository / schema:citation), this metric "
            "will switch to it and become exact."
        ),
    )


# ── Metric · Upstream Code Dependencies ───────────────────────────────────


def _metric_upstream_dependencies(
    full: str, canonical_url: str, window_days: int
) -> MetricResult:
    """Snapshot: how many other repositories does this one depend on?

    Counts outbound ``DEPENDS_ON`` edges in Neo4j — the dependency graph
    the crawler resolved from manifests (``requirements.txt``,
    ``pyproject.toml``, ``package.json``, …) onto concrete upstream
    repositories. CHAOSS "Upstream Code Dependencies".
    """
    traces: list[QueryTrace] = []
    repo_url = _to_gh_url(full)
    cypher = (
        "// Outbound DEPENDS_ON edges — the upstream repositories this\n"
        "// project resolves to from its dependency manifests. DISTINCT\n"
        "// so a package pinned twice isn't double-counted.\n"
        f"MATCH (r:Repo {{full_name: {_cypher_str(repo_url)}}})-[:DEPENDS_ON]->(dep:Repo)\n"
        "RETURN count(DISTINCT dep) AS direct_dependencies"
    )
    top_cypher = (
        f"MATCH (r:Repo {{full_name: {_cypher_str(repo_url)}}})-[:DEPENDS_ON]->(dep:Repo)\n"
        "RETURN DISTINCT dep.full_name AS dep ORDER BY dep LIMIT 12"
    )
    n = 0
    tops: list[str] = []
    try:
        rows = _neo4j_repo_run(cypher, full)
        n = int(rows[0].get("direct_dependencies") or 0) if rows else 0
        traces.append(
            QueryTrace(
                store="Neo4j",
                engine="cypher",
                title=f"Direct upstream dependencies of {full}",
                query=cypher,
                result_summary=f"{n} direct dependencies",
            )
        )
        if n:
            rows2 = _neo4j_repo_run(top_cypher, full)
            tops = [_from_gh_url(r.get("dep")) for r in rows2 if r.get("dep")]
            traces.append(
                QueryTrace(
                    store="Neo4j",
                    engine="cypher",
                    title=f"Sample upstream dependencies of {full}",
                    query=top_cypher,
                    result_summary=f"{len(tops)} shown",
                )
            )
    except Exception as exc:  # noqa: BLE001
        traces.append(
            QueryTrace(
                store="Neo4j",
                engine="cypher",
                title=f"Direct upstream dependencies of {full}",
                query=cypher,
                result_summary="error",
                error=str(exc),
            )
        )
        return MetricResult(
            slug="upstream_dependencies",
            value="—",
            label="no dependency data",
            secondary=None,
            queries=traces,
            notes="No resolved upstream dependencies in the graph for this repo.",
        )

    return MetricResult(
        slug="upstream_dependencies",
        value=f"{n:,}",
        label="direct upstream dependencies",
        secondary=(", ".join(tops[:5]) + ("…" if len(tops) > 5 else "")) or None,
        queries=traces,
        examples=[{"dependency": d} for d in tops],
        notes=(
            "Counts distinct outbound ``DEPENDS_ON`` edges resolved to "
            "concrete upstream repositories. Reflects what the crawler "
            "resolved from dependency manifests — unresolved / private "
            "packages aren't edges, so this is a floor, not the full "
            "lock-file count. Edge data carries no version, so an "
            "'outdated' breakdown isn't available."
        ),
        unification=(
            "Single Cypher ``count(DISTINCT dep)`` over outbound "
            "``DEPENDS_ON`` edges from the repo node."
        ),
        headline_tone="info",
    )


def _metric_release_frequency(
    full: str, canonical_url: str, window_days: int
) -> MetricResult:
    """How often does the project cut releases?

    Reads the GME ``gme-internal:release_count`` / ``first_release_date`` /
    ``latest_release_date`` triples (flat scalars the extractor derives from
    the GitHub releases list). The headline is the lifetime cadence —
    releases per year across the span from first to latest release. CHAOSS
    "Release Frequency".
    """
    sparql = (
        "# Flat release scalars the GME derives from the GitHub releases\n"
        "# list (the raw list-of-objects can't be queried as triples).\n"
        "PREFIX pulse: <https://open-pulse.epfl.ch/ontology#>\n"
        "PREFIX gme:   <https://openpulse.science/git-metadata-extractor#>\n"
        "SELECT ?count ?first ?latest WHERE {\n"
        f"  ?repo pulse:githubRepositoryHandle {stores.sparql_str(full)} .\n"
        "  OPTIONAL { ?repo gme:release_count ?count }\n"
        "  OPTIONAL { ?repo gme:first_release_date ?first }\n"
        "  OPTIONAL { ?repo gme:latest_release_date ?latest }\n"
        "} LIMIT 1"
    )
    count: int | None = None
    first = latest = None
    traces: list[QueryTrace] = []
    try:
        rows = stores.sparql_select(sparql)
        if rows:
            r = rows[0]
            if r.get("count", {}).get("value") not in (None, ""):
                count = int(float(r["count"]["value"]))
            first = (r.get("first") or {}).get("value") or None
            latest = (r.get("latest") or {}).get("value") or None
        traces.append(
            QueryTrace(
                store="SPARQL",
                engine="sparql",
                title=f"GME release scalars for {full}",
                query=sparql,
                result_summary=(
                    f"{count} releases"
                    if count is not None
                    else "no release triple yet (repo not re-extracted with develop GME)"
                ),
            )
        )
    except Exception as exc:  # noqa: BLE001
        traces.append(
            QueryTrace(
                store="SPARQL",
                engine="sparql",
                title=f"GME release scalars for {full}",
                query=sparql,
                result_summary="error",
                error=str(exc),
            )
        )
        return MetricResult(
            slug="release_frequency",
            value="—",
            label="query error",
            secondary=None,
            queries=traces,
            notes="SPARQL error reading release scalars.",
        )

    if count is None:
        return MetricResult(
            slug="release_frequency",
            value="—",
            label="no release data",
            secondary=None,
            queries=traces,
            notes=(
                "No ``gme-internal:release_count`` triple for this repo yet. "
                "It populates once the repo is extracted with the develop "
                "GME (which derives flat release scalars from the GitHub "
                "releases list)."
            ),
            unification=(
                "``gme-internal:release_count`` / ``first_release_date`` / "
                "``latest_release_date`` → releases per year over the span."
            ),
        )

    date_range = None
    if first and latest:
        date_range = f"{first[:10]} → {latest[:10]}"
    # Lifetime cadence: releases per year over [first, latest].
    per_year = None
    if count >= 1 and first and latest:
        try:
            d0 = datetime.fromisoformat(first[:10])
            d1 = datetime.fromisoformat(latest[:10])
            span_years = (d1 - d0).days / 365.25
            if span_years >= 0.08:  # ~1 month — avoid dividing by ~0
                per_year = count / span_years
        except ValueError:
            per_year = None

    secondary_bits = [f"{count} release{'s' if count != 1 else ''} total"]
    if date_range:
        secondary_bits.append(date_range)

    if per_year is not None:
        return MetricResult(
            slug="release_frequency",
            value=f"{per_year:.1f}",
            label="releases / year",
            secondary=" · ".join(secondary_bits),
            queries=traces,
            notes=(
                "Lifetime release cadence: total releases divided by the "
                "years between the first and latest release "
                "(``gme-internal`` release scalars). A windowed "
                "releases-in-last-12-months view needs per-release dates, "
                "which the flat scalars don't carry."
            ),
            unification=(
                "``release_count`` ÷ years(``first_release_date`` → "
                "``latest_release_date``)."
            ),
            headline_tone="good" if per_year >= 4 else "info",
        )
    # Have a count but no usable span (0/1 release, or same-day).
    return MetricResult(
        slug="release_frequency",
        value=str(count),
        label="releases (no cadence yet)" if count else "no releases",
        secondary=date_range,
        queries=traces,
        notes=(
            "Fewer than two dated releases (or all on one day), so a "
            "per-year cadence isn't defined yet — the total count is shown."
        ),
        unification=(
            "``release_count`` ÷ years(``first_release_date`` → "
            "``latest_release_date``); count shown when the span is ~0."
        ),
        headline_tone="info",
    )
