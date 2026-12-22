"""Snapshot metrics computed from the graph stores alone (the SPARQL
store's metadata graphs and its crawl graph)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from open_pulse.services.crawl_rdf import from_gh_url as _from_gh_url
from open_pulse.services.crawl_rdf import gh_url as _to_gh_url

from ...knowledge import stores
from .backends import (
    _CRAWL_GRAPH,
    _CRAWL_PREFIX,
    _crawl_repo_iri,
)
from .model import (
    MetricResult,
    QueryTrace,
    _no_data,
    _plural,
)
from .recipes import (
    _HEADLINE_IS_LEN_V1,
    _HEADLINE_IS_V1,
    _build_recipes,
    _first_column,
    _row_count,
    _sparql_int,
    _sparql_optional_int,
)
from .traces import (
    _sparql_error,
    _sparql_trace,
)


# ── Metric 3 · Technical Fork ─────────────────────────────────────────────


def _metric_technical_fork(
    full: str, canonical_url: str, window_days: int
) -> MetricResult:
    """Snapshot: how many forks exist? Two views — the *observed* fork
    count from inbound ``crawl:forkOf`` edges in the crawl graph, and the
    GitHub-reported count materialised as ``pulse:githubRepoForks`` in the
    RDF graph.
    """
    unification = "**SPARQL** GitHub-reported takes precedence; the **crawl graph** in-graph observed-fork count is shown as a secondary signal."
    traces: list[QueryTrace] = []
    values: dict[str, int | None] = {"crawl": None, "sparql": None}

    # ── Crawl graph — inbound crawl:forkOf edges actually observed ───
    crawl_q = (
        "# Inbound crawl:forkOf edges into the repo. Counts the forks the\n"
        "# crawler has actually visited — typically smaller than the\n"
        "# GitHub-reported total because not every fork is interesting\n"
        "# enough to enqueue.\n"
        f"{_CRAWL_PREFIX}"
        "SELECT (COUNT(DISTINCT ?fork) AS ?observed_forks) WHERE {\n"
        f"  GRAPH {_CRAWL_GRAPH} {{\n"
        f"    ?fork crawl:forkOf {_crawl_repo_iri(full)} .\n"
        "  }\n"
        "}"
    )
    title = f"Forks observed in graph for {full}"
    try:
        rows = stores.sparql_select(crawl_q)
        n = int(rows[0]["observed_forks"]["value"]) if rows else 0
        values["crawl"] = n
        traces.append(_sparql_trace(title, crawl_q, f"{_plural(n, 'fork')} in graph"))
    except Exception as exc:  # noqa: BLE001
        traces.append(_sparql_error(title, crawl_q, exc))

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
    title = f"GitHub-reported fork count for {full}"
    try:
        rows = stores.sparql_select(sparql)
        if rows:
            n = int(rows[0]["forks"]["value"])
            values["sparql"] = n
            traces.append(
                _sparql_trace(title, sparql, f"{_plural(n, 'fork')} (GitHub)")
            )
        else:
            traces.append(_sparql_trace(title, sparql, "no triple matched"))
    except Exception as exc:  # noqa: BLE001
        traces.append(_sparql_error(title, sparql, exc))

    headline = next(
        (values[k] for k in ("sparql", "crawl") if values[k] is not None), None
    )
    if headline is None:
        return _no_data(
            "technical_fork",
            "no fork data",
            traces,
            notes="No fork count available from either store.",
            unification=unification,
        )
    bits = []
    if values["sparql"] is not None:
        bits.append(f"GitHub-reported: {values['sparql']}")
    if values["crawl"] is not None:
        bits.append(f"in graph: {values['crawl']}")

    tf_recipes = _build_recipes(
        label="technical_fork",
        traces=traces,
        extracts=[
            _sparql_int(1),
            # ``None`` when GitHub reported nothing: a reported 0 is still the
            # headline (the metric tests ``is not None``, not truthiness).
            _sparql_optional_int(2),
        ],
        combine={
            "python": "headline = v2 if v2 is not None else v1",
            "bash": 'if [ "$v2" != "null" ]; then headline=$v2; else headline=$v1; fi',
            "js": "const headline = v2 ?? v1;",
        },
    )
    return MetricResult(
        recipes=tf_recipes,
        slug="technical_fork",
        value=str(headline),
        # Name the store the headline actually came from: the crawl-graph
        # count is the fallback when no GitHub-reported figure is known.
        label=(
            "forks (GitHub-reported)"
            if values["sparql"] is not None
            else "forks (observed in graph)"
        ),
        secondary=" · ".join(bits),
        queries=traces,
        notes=(
            "A snapshot, not a time-series. The GitHub-reported count "
            "(SPARQL) is authoritative; the crawl-graph count is the "
            "subset the crawler has actually enqueued and walked."
        ),
        unification=unification,
    )


# ── Metric 4 · Licenses Declared ──────────────────────────────────────────


def _metric_licenses(full: str, canonical_url: str, window_days: int) -> MetricResult:
    """FAIR/quality snapshot: does the repo declare a license, and
    which one(s)?
    """
    unification = "Presence flag: ✓ if **SPARQL** returns ≥ 1 `schema:license` triple, ✗ otherwise."
    traces: list[QueryTrace] = []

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
    title = f"License IRIs / strings declared for {full}"
    try:
        rows = stores.sparql_select(sparql)
        licenses = [r["license"]["value"] for r in rows]
        traces.append(
            _sparql_trace(
                title,
                sparql,
                _plural(len(licenses), "declared license"),
            )
        )
    except Exception as exc:  # noqa: BLE001
        traces.append(_sparql_error(title, sparql, exc))

    if not licenses:
        return _no_data(
            "licenses_declared",
            "no license declared",
            traces,
            notes="An undeclared license isn't the same as 'no license' — "
            "it just means the metadata extractor didn't find one. "
            "Triggering enrichment may surface it.",
            unification=unification,
            value="✗",
        )

    display = ", ".join(_short_license(lic) for lic in licenses[:3])
    if len(licenses) > 3:
        display += f", +{len(licenses) - 3}"

    lic_recipes = _build_recipes(
        label="licenses_declared",
        traces=traces,
        extracts=[
            _first_column(),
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
        unification=unification,
    )


# ── Metric 6 · Project Popularity (stars + forks + dependents) ──────────


def _metric_project_popularity(
    full: str, canonical_url: str, window_days: int
) -> MetricResult:
    """Composite popularity snapshot: stars, forks, and — importantly
    for the academic context — the *dependents* count from the
    ``crawl:dependsOn`` edges of the crawl graph. CHAOSS doesn't single out dependents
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
    title = f"Stars + fork count for {full}"
    try:
        rows = stores.sparql_select(sparql)
        if rows:
            stars = int(rows[0]["stars"]["value"]) if rows[0].get("stars") else None
            forks = int(rows[0]["forks"]["value"]) if rows[0].get("forks") else None
            traces.append(
                _sparql_trace(
                    title,
                    sparql,
                    f"{_plural(stars or 0, 'star')} · {_plural(forks or 0, 'fork')}",
                )
            )
        else:
            traces.append(_sparql_trace(title, sparql, "repo not in graph"))
    except Exception as exc:  # noqa: BLE001
        traces.append(_sparql_error(title, sparql, exc))

    # ── Crawl graph — crawl:dependsOn dependents ─────────────────────
    repo = _crawl_repo_iri(full)
    crawl_q = (
        "# Inbound crawl:dependsOn edges into the target repo. Each edge\n"
        "# is a separate repository that lists this one in its manifest.\n"
        "# The crawler resolves manifests opportunistically, so this\n"
        "# is a lower bound — the *observed* dependent count.\n"
        f"{_CRAWL_PREFIX}"
        "SELECT DISTINCT ?dependent WHERE {\n"
        f"  GRAPH {_CRAWL_GRAPH} {{ ?dependent crawl:dependsOn {repo} . }}\n"
        "}\n"
        "ORDER BY ?dependent\n"
        "LIMIT 20"
    )
    title = f"Top-20 dependents of {full}"
    try:
        rows = stores.sparql_select(crawl_q)
        # Dependents arrive as URLs; strip GitHub ones back to the bare
        # ``owner/repo`` form for human-readable display in the examples
        # list below.
        dependent_names = [
            _from_gh_url(r["dependent"]["value"])
            for r in rows
            if (r.get("dependent") or {}).get("value")
        ]
        # Count again without the LIMIT for an accurate total.
        count_q = (
            "# Total inbound crawl:dependsOn count (no limit).\n"
            f"{_CRAWL_PREFIX}"
            "SELECT (COUNT(DISTINCT ?dependent) AS ?n) WHERE {\n"
            f"  GRAPH {_CRAWL_GRAPH} {{ ?dependent crawl:dependsOn {repo} . }}\n"
            "}"
        )
        count_rows = stores.sparql_select(count_q)
        dependents = int(count_rows[0]["n"]["value"]) if count_rows else 0
        traces.append(
            _sparql_trace(
                title, crawl_q, f"{_plural(dependents, 'total dependent')} in graph"
            )
        )
    except Exception as exc:  # noqa: BLE001
        traces.append(_sparql_error(title, crawl_q, exc))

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
        bits.append(f"⭐ {_plural(stars, 'star')}")
    if forks is not None:
        bits.append(f"⑂ {_plural(forks, 'fork')}")
    if dependents:
        bits.append(f"↘ {_plural(dependents, 'dependent')}")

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

    # Recipe: the same ladder as above — stars when reported (0 included),
    # else a non-zero dependent count, else forks when reported, else "—".
    _stars, _forks = _sparql_optional_int(1, 0), _sparql_optional_int(1, 1)
    popularity_recipes = _build_recipes(
        label="project_popularity",
        traces=traces,
        extracts=[
            # trace 1 — SPARQL stars + forks (two columns, ?stars + ?forks)
            {
                "python": f"({_stars['python']}, {_forks['python']})",
                "bash": f"[{_stars['bash']}, {_forks['bash']}]",
                "js": f"[{_stars['js']}, {_forks['js']}]",
            },
            # trace 2 — crawl-graph list of dependents (top 20)
            _first_column(2),
        ],
        combine={
            "python": (
                "stars, forks = v1\n"
                "dependents = len(v2)\n"
                "if stars is not None:\n"
                "    headline = stars\n"
                "elif dependents:\n"
                "    headline = dependents\n"
                "elif forks is not None:\n"
                "    headline = forks\n"
                "else:\n"
                "    headline = '—'"
            ),
            "bash": (
                "stars=$(echo \"$v1\" | jq '.[0]'); forks=$(echo \"$v1\" | jq '.[1]')\n"
                "dependents=$(echo \"$v2\" | jq 'length')\n"
                'if [ "$stars" != "null" ]; then headline=$stars\n'
                'elif [ "$dependents" != "0" ]; then headline=$dependents\n'
                'elif [ "$forks" != "null" ]; then headline=$forks\n'
                'else headline="—"; fi'
            ),
            "js": (
                "const [stars, forks] = v1;\n"
                "const dependents = v2.length;\n"
                "const headline = stars !== null ? stars\n"
                "  : dependents ? dependents\n"
                "  : forks !== null ? forks\n"
                "  : '—';"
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
            {"label": name, "detail": "depends on this repo", "source": "Crawl graph"}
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
    unification = "Distinct `schema:programmingLanguage` triples in **SPARQL** (presence, not byte share — that's a Phase-3 ontology upgrade)."
    traces: list[QueryTrace] = []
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
    title = f"Programming languages declared for {full}"
    try:
        rows = stores.sparql_select(sparql)
        languages = [r["lang"]["value"] for r in rows]
        traces.append(
            _sparql_trace(
                title,
                sparql,
                _plural(len(languages), "language"),
            )
        )
    except Exception as exc:  # noqa: BLE001
        traces.append(_sparql_error(title, sparql, exc))

    if not languages:
        return _no_data(
            "programming_languages",
            "no language declared",
            traces,
            notes="The metadata extractor didn't surface any language "
            "for this repo. Re-running enrichment will refresh "
            "the triples.",
            unification=unification,
        )

    pl_recipes = _build_recipes(
        label="programming_languages",
        traces=traces,
        extracts=[
            _first_column(),
        ],
        combine=_HEADLINE_IS_LEN_V1,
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
        unification=unification,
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
    unification = (
        "Distinct organisations reachable from the repo's "
        "contributors via the **Path-1** ownership chain: "
        "`Contributor → other repos they touch → pulse:ownedBy → Org`. "
        "Ignores self-declared affiliations (Path 2) until upstream "
        "name-canonicalisation lands."
    )
    traces: list[QueryTrace] = []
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
    title = f"Distinct ownership orgs reachable from {full} contributors"
    try:
        rows = stores.sparql_select(sparql)
        # rows look like [{"orgName": {"value": "..."}, "n": {"value": "..."}}, …]
        org_names = [r["orgName"]["value"] for r in rows]
        org_count = len(org_names)
        traces.append(
            _sparql_trace(
                title,
                sparql,
                _plural(org_count, "distinct organisation"),
            )
        )
    except Exception as exc:  # noqa: BLE001
        traces.append(_sparql_error(title, sparql, exc))

    if org_count == 0:
        return _no_data(
            "org_diversity",
            "no organisations reachable",
            traces,
            notes="No contributor of this repo owns or contributes to "
            "any other repo whose owner is an ``org:Organization``. "
            "For a personal-account repo with no cross-org "
            "contribution, this is the expected zero.",
            unification=unification,
        )

    od_recipes = _build_recipes(
        label="org_diversity",
        traces=traces,
        extracts=[
            _first_column(),
        ],
        combine=_HEADLINE_IS_LEN_V1,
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
        unification=unification,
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
    """Academic-impact proxy via the SPARQL graph: a *shared author*.

    We list ScholarlyArticles whose schema:author also has a
    pulse:hasContribution to the target repo. That answers the question
    "what academic work has the contributor community published?".
    How often the paper describing the software is cited is a separate
    metric, ``software_citations``, read from the citation count GME
    records on the article a repository declares (``pulse:describedBy``).

    No vector store / RAG. Everything is reproducible by pasting the
    query into the ``/databases`` console.
    """
    unification = "Count of **SPARQL** shared-author chain results: `Article → schema:author → Person → pulse:hasContribution → Repo`. Citations of the software's own paper are the separate *Software Paper Citations* metric."
    traces: list[QueryTrace] = []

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
    title = f"Scholarly articles authored by contributors of {full}"
    try:
        rows = stores.sparql_select(sparql) or []
        traces.append(_sparql_trace(title, sparql, _plural(len(rows), "article")))
    except Exception as exc:  # noqa: BLE001
        traces.append(_sparql_error(title, sparql, exc))

    if not rows:
        return _no_data(
            "academic_impact",
            "no linked academic articles",
            traces,
            notes="This metric uses a shared-author chain: papers "
            "whose author also has a pulse:hasContribution to this "
            "repo. A zero can mean the contributors haven't linked "
            "publications in Infoscience, the publications are "
            "crawled but with un-matched author IDs, or simply that "
            "there are none. It does NOT mean no paper cites the "
            "software: that is the Software Paper Citations metric.",
            unification=unification,
            value="0",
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
            _row_count(),
        ],
        combine=_HEADLINE_IS_V1,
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
            "SPARQL — no vector search, no RAG. It shows what the "
            "contributor community published. How often the paper that "
            "describes the software is cited is the separate Software "
            "Paper Citations metric (`software_citations`)."
        ),
        unification=unification,
    )


# ── Metric · Citations of the software's paper ───────────────────────────

#: Where the store-side unifier writes the canonical graph. GME records a
#: paper's citation count on its article when it extracts the repository
#: that declares it; the unifier keeps the latest.
CANONICAL_GRAPH = "urn:pulse:graph:canonical"

_CITATIONS_PREFIXES = (
    "PREFIX pulse:  <https://open-pulse.epfl.ch/ontology#>\n"
    "PREFIX schema: <http://schema.org/>\n"
)

_CITATIONS_NOTES = (
    "Counts the works that cite the paper describing the software "
    "(`pulse:describedBy`: the paper its CITATION.cff, CITATION.bib or "
    "README asks to be cited), as OpenAlex reported them. GME reads the "
    "count when it extracts the repository and records it on the paper "
    "with its date, like the stars on a repository; it reuses an OpenAlex "
    "record for up to 90 days. The count shown is the latest the canonical "
    "graph holds, so it is as old as the last unification.\n\n"
    "Limits:\n\n"
    "- It counts citations of the paper, not use of the software: a paper "
    "can be cited for its method by people who never ran the code.\n"
    "- A repository with several papers shows their sum. A preprint and "
    "its journal version that OpenAlex keeps apart are two papers, so a "
    "work citing both counts twice; when OpenAlex has merged them, they "
    "are one.\n"
    "- Software DOIs (Zenodo) are not counted yet. Even once they are, "
    "they are rarely cited formally, and OpenAlex covers them thinly.\n"
    "- Mentions without a formal reference, such as a GitHub URL in a "
    "footnote or a methods section, are missed.\n"
    "- Papers linked from the README as related work never count: only "
    "the paper the repository asks to be cited for."
)


def _citations_scope(repo: str) -> str:
    """The graph pattern every query starts from: this repository's papers."""
    return (
        f"    ?repo pulse:describedBy ?paper .\n"
        f"    FILTER(LCASE(STR(?repo)) = {repo})\n"
    )


def _metric_software_citations(
    full: str, canonical_url: str, window_days: int
) -> MetricResult:
    """Works citing the paper that describes the software, from OpenAlex.

    GME stores the count on the article (`pulse:hasCitationCount`: a
    `pulse:CitationCount` with its `pulse:citationCount` and
    `pulse:citationCountDate`) when it extracts the repository; this reads
    the canonical graph and never calls OpenAlex. Three queries: the total
    over the repository's distinct papers, the papers themselves, and the
    citing works per publication year.
    """
    unification = (
        f"Sum of `pulse:citationCount` over the distinct papers this "
        f"repository declares (`pulse:describedBy`) in `<{CANONICAL_GRAPH}>`, "
        "each read from the paper's `pulse:hasCitationCount` as OpenAlex "
        "reported it on its `pulse:citationCountDate`. The yearly series sums "
        "the counts' `pulse:hasYearlyCitationCount`."
    )
    traces: list[QueryTrace] = []
    repo = stores.sparql_str(_to_gh_url(full).lower())
    graph = stores.sparql_iri(CANONICAL_GRAPH)
    scope = _citations_scope(repo)

    total_sparql = (
        "# The latest citation counts of the papers this repository\n"
        "# declares as its own, summed. Each paper counts once.\n"
        f"{_CITATIONS_PREFIXES}"
        "SELECT (SUM(?count) AS ?total) (COUNT(?paper) AS ?papers)\n"
        "       (MIN(?date) AS ?earliest) (MAX(?date) AS ?latest) WHERE {\n"
        "  SELECT DISTINCT ?paper ?count ?date WHERE {\n"
        f"    GRAPH {graph} {{\n"
        f"{scope}"
        "    ?paper pulse:hasCitationCount ?counted .\n"
        "    ?counted pulse:citationCount ?count ;\n"
        "             pulse:citationCountDate ?date .\n"
        "    }\n"
        "  }\n"
        "}"
    )
    title = f"Citations of {full}'s papers"
    rows: list[dict[str, Any]] = []
    try:
        rows = stores.sparql_select(total_sparql) or []
        traces.append(_sparql_trace(title, total_sparql, _plural(len(rows), "row")))
    except Exception as exc:  # noqa: BLE001
        traces.append(_sparql_error(title, total_sparql, exc))

    row = rows[0] if rows else {}

    def _int(cell: str) -> int | None:
        try:
            return int((row.get(cell) or {}).get("value"))
        except (TypeError, ValueError):
            return None

    total, counted = _int("total"), _int("papers")
    if total is None or not counted:
        return _no_data(
            "software_citations",
            "no describing paper counted",
            traces,
            notes="No citation count is stored for this repository. Either "
            "it names no paper of its own (no CITATION.cff "
            "preferred-citation, CITATION.bib or 'How to cite' section), "
            "OpenAlex does not know that paper, or the repository has not "
            "been extracted and unified since GME began recording counts.\n\n"
            + _CITATIONS_NOTES,
            unification=unification,
        )
    earliest = ((row.get("earliest") or {}).get("value") or "")[:10]
    latest = ((row.get("latest") or {}).get("value") or "")[:10]

    papers_sparql = (
        "# The papers this repository declares, with their counts.\n"
        f"{_CITATIONS_PREFIXES}"
        "SELECT DISTINCT ?paper ?title ?count ?date WHERE {\n"
        f"  GRAPH {graph} {{\n"
        f"{scope}"
        "    OPTIONAL { ?paper schema:name ?title }\n"
        "    OPTIONAL { ?paper pulse:hasCitationCount ?counted .\n"
        "               ?counted pulse:citationCount ?count ;\n"
        "                        pulse:citationCountDate ?date }\n"
        "  }\n"
        "}\n"
        "ORDER BY DESC(?count) ?paper"
    )
    title = f"Papers describing {full}"
    paper_rows: list[dict[str, Any]] = []
    try:
        paper_rows = stores.sparql_select(papers_sparql) or []
        traces.append(
            _sparql_trace(title, papers_sparql, _plural(len(paper_rows), "paper"))
        )
    except Exception as exc:  # noqa: BLE001
        traces.append(_sparql_error(title, papers_sparql, exc))

    years_sparql = (
        "# Citing works per publication year, summed over the papers.\n"
        f"{_CITATIONS_PREFIXES}"
        "SELECT ?year (SUM(?count) AS ?citing) WHERE {\n"
        "  SELECT DISTINCT ?paper ?year ?count WHERE {\n"
        f"    GRAPH {graph} {{\n"
        f"{scope}"
        "    ?paper pulse:hasCitationCount ?counted .\n"
        "    ?counted pulse:hasYearlyCitationCount ?yearly .\n"
        "    ?yearly pulse:citationYear ?year ;\n"
        "            pulse:citationCount ?count .\n"
        "    }\n"
        "  }\n"
        "}\n"
        "GROUP BY ?year\n"
        "ORDER BY ?year"
    )
    title = f"Citing works per year, {full}"
    year_rows: list[dict[str, Any]] = []
    try:
        year_rows = stores.sparql_select(years_sparql) or []
        traces.append(
            _sparql_trace(title, years_sparql, _plural(len(year_rows), "year"))
        )
    except Exception as exc:  # noqa: BLE001
        traces.append(_sparql_error(title, years_sparql, exc))

    by_year: dict[int, int] = {}
    for r in year_rows:
        try:
            by_year[int((r.get("year") or {}).get("value"))] = int(
                (r.get("citing") or {}).get("value")
            )
        except (TypeError, ValueError):
            continue
    series: list[dict[str, Any]] = []
    if by_year:
        # Contiguous, so a year without citations shows as a gap.
        for y in range(min(by_year), max(by_year) + 1):
            series.append({"date": str(y), "value": by_year.get(y, 0)})

    examples: list[dict[str, str]] = []
    for r in paper_rows:
        paper = (r.get("paper") or {}).get("value") or ""
        name = (r.get("title") or {}).get("value") or paper
        count = (r.get("count") or {}).get("value")
        example = {"label": name[:90], "detail": paper, "source": "OpenAlex"}
        if count is not None:
            # Read by the project roll-up, which counts a paper once.
            example["count"] = str(count)
        examples.append(example)

    recipes = _build_recipes(
        label="software_citations",
        traces=traces,
        extracts=[_sparql_optional_int(1)]
        + [_first_column(n) for n in range(2, len(traces) + 1)],
        combine=_HEADLINE_IS_V1,
    )
    when = latest if earliest == latest else f"{earliest} to {latest}"
    return MetricResult(
        recipes=recipes,
        slug="software_citations",
        value=str(total),
        label="works citing its paper" if counted == 1 else "works citing its papers",
        secondary=f"counted {when} by OpenAlex, over {_plural(counted, 'paper')}",
        series=series,
        series_unit="citing works",
        queries=traces,
        examples=examples,
        notes=_CITATIONS_NOTES,
        unification=unification,
    )


# ── Metric · Upstream Code Dependencies ───────────────────────────────────


def _metric_upstream_dependencies(
    full: str, canonical_url: str, window_days: int
) -> MetricResult:
    """Snapshot: how many other repositories does this one depend on?

    Counts outbound ``crawl:dependsOn`` edges in the crawl graph — the
    dependency graph the crawler resolved from manifests (``requirements.txt``,
    ``pyproject.toml``, ``package.json``, …) onto concrete upstream
    repositories. CHAOSS "Upstream Code Dependencies".
    """
    unification = (
        "Single SPARQL ``COUNT(DISTINCT ?dep)`` over outbound "
        "``crawl:dependsOn`` edges from the repo node in the crawl graph."
    )
    traces: list[QueryTrace] = []
    repo = _crawl_repo_iri(full)
    crawl_q = (
        "# Outbound crawl:dependsOn edges — the upstream repositories this\n"
        "# project resolves to from its dependency manifests. DISTINCT\n"
        "# so a package pinned twice isn't double-counted.\n"
        f"{_CRAWL_PREFIX}"
        "SELECT (COUNT(DISTINCT ?dep) AS ?direct_dependencies) WHERE {\n"
        f"  GRAPH {_CRAWL_GRAPH} {{ {repo} crawl:dependsOn ?dep . }}\n"
        "}"
    )
    top_q = (
        f"{_CRAWL_PREFIX}"
        "SELECT DISTINCT ?dep WHERE {\n"
        f"  GRAPH {_CRAWL_GRAPH} {{ {repo} crawl:dependsOn ?dep . }}\n"
        "}\n"
        "ORDER BY ?dep\n"
        "LIMIT 12"
    )
    n = 0
    tops: list[str] = []
    title = f"Direct upstream dependencies of {full}"
    try:
        rows = stores.sparql_select(crawl_q)
        n = int(rows[0]["direct_dependencies"]["value"]) if rows else 0
        traces.append(
            _sparql_trace(
                title, crawl_q, _plural(n, "direct dependency", "direct dependencies")
            )
        )
        if n:
            rows2 = stores.sparql_select(top_q)
            tops = [
                _from_gh_url(r["dep"]["value"])
                for r in rows2
                if (r.get("dep") or {}).get("value")
            ]
            traces.append(
                _sparql_trace(
                    f"Sample upstream dependencies of {full}",
                    top_q,
                    f"{len(tops)} shown",
                )
            )
    except Exception as exc:  # noqa: BLE001
        traces.append(_sparql_error(title, crawl_q, exc))
        return _no_data(
            "upstream_dependencies",
            "no dependency data",
            traces,
            notes="No resolved upstream dependencies in the graph for this repo.",
            unification=unification,
        )

    return MetricResult(
        slug="upstream_dependencies",
        value=f"{n:,}",
        label="direct upstream dependencies",
        secondary=(", ".join(tops[:5]) + ("…" if len(tops) > 5 else "")) or None,
        queries=traces,
        # ``label`` / ``detail`` / ``source`` is the shape the card renders;
        # ``dependency`` is the key this metric used to emit on its own and
        # stays for API consumers.
        examples=[
            {"label": d, "detail": "", "source": "Crawl graph", "dependency": d}
            for d in tops
        ],
        notes=(
            "Counts distinct outbound ``DEPENDS_ON`` edges resolved to "
            "concrete upstream repositories. Reflects what the crawler "
            "resolved from dependency manifests — unresolved / private "
            "packages aren't edges, so this is a floor, not the full "
            "lock-file count. Edge data carries no version, so an "
            "'outdated' breakdown isn't available."
        ),
        unification=unification,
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
    title = f"GME release scalars for {full}"
    try:
        rows = stores.sparql_select(sparql)
        if rows:
            r = rows[0]
            if r.get("count", {}).get("value") not in (None, ""):
                count = int(float(r["count"]["value"]))
            first = (r.get("first") or {}).get("value") or None
            latest = (r.get("latest") or {}).get("value") or None
        traces.append(
            _sparql_trace(
                title,
                sparql,
                _plural(count, "release")
                if count is not None
                else "no release triple yet (repo not re-extracted with develop GME)",
            )
        )
    except Exception as exc:  # noqa: BLE001
        traces.append(_sparql_error(title, sparql, exc))
        return _no_data(
            "release_frequency",
            "query error",
            traces,
            notes="SPARQL error reading release scalars.",
            unification="``gme-internal:release_count`` / ``first_release_date`` / "
            "``latest_release_date`` → releases per year over the span.",
        )

    if count is None:
        return _no_data(
            "release_frequency",
            "no release data",
            traces,
            notes="No ``gme-internal:release_count`` triple for this repo yet. "
            "It populates once the repo is extracted with the develop "
            "GME (which derives flat release scalars from the GitHub "
            "releases list).",
            unification="``gme-internal:release_count`` / ``first_release_date`` / "
            "``latest_release_date`` → releases per year over the span.",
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

    secondary_bits = [f"{_plural(count, 'release')} total"]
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
        label=(
            ("release" if count == 1 else "releases") + " (no cadence yet)"
            if count
            else "no releases"
        ),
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
