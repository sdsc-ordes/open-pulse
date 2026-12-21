"""Welcome-mat example queries for the Databases console.

Each entry is shown as a clickable chip under the editor; clicking swaps
the editor's content with ``body`` (which intentionally carries inline
``--``/``#``/``//`` comments documenting the query — read-as-you-explore
beats a separate help panel).

Adding a new example: append a dict to the right list. Keep ``name``
short enough to fit a chip (~24 chars). Use the engine's native comment
syntax inside ``body``.
"""

from __future__ import annotations

from typing import Any

# ── DuckDB ───────────────────────────────────────────────────────────────
DUCKDB: list[dict[str, str]] = [
    {
        "id": "duckdb-hello",
        "name": "Hello",
        "summary": "Smallest possible query — verifies the console is wired up.",
        "body": "-- Smallest possible query: returns one row, one column.\n"
        "SELECT 42 AS answer, 'hello' AS greeting;",
    },
    {
        "id": "duckdb-list-functions",
        "name": "List functions",
        "summary": "Browse DuckDB's built-in scalar / aggregate / table functions.",
        "body": "-- DuckDB ships hundreds of built-in functions. Filter by name to find\n"
        "-- e.g. JSON helpers (`*json*`), regex (`*regex*`), or list/string ops.\n"
        "SELECT function_name, function_type, description\n"
        "FROM duckdb_functions()\n"
        "WHERE function_name ILIKE '%json%'\n"
        "ORDER BY function_name\n"
        "LIMIT 50;",
    },
    {
        "id": "duckdb-attach-app-db",
        "name": "Attach hub app DB",
        "summary": "Read the hub's SQLite saved-queries / history table directly.",
        "body": "-- DuckDB can attach SQLite files in-place. The hub's app DB lives at\n"
        "-- /data/hub/app.db and is mounted read-only inside the hub container.\n"
        "ATTACH '/data/hub/app.db' AS hub (TYPE SQLITE);\n"
        "SELECT engine, COUNT(*) AS n\n"
        "FROM hub.query_history\n"
        "GROUP BY engine\n"
        "ORDER BY n DESC;",
    },
    {
        "id": "duckdb-read-csv",
        "name": "Read CSV",
        "summary": "Auto-infer schema from any CSV under /data/.",
        "body": "-- read_csv_auto sniffs the schema. Replace the path with anything under\n"
        "-- /data/ — the hub mounts the shared data dir read-only there.\n"
        "-- Example: SELECT * FROM read_csv_auto('/data/some-export.csv') LIMIT 100;\n"
        "SELECT * FROM read_csv_auto('/data/hub/example.csv') LIMIT 25;",
    },
    {
        "id": "duckdb-list-files",
        "name": "List /data files",
        "summary": "Walk the data dir to find loadable files (CSV/Parquet/JSON).",
        "body": "-- glob() lets you discover what's actually in /data/ without `ls`.\n"
        "SELECT file, size, last_modified\n"
        "FROM glob('/data/**/*')\n"
        "ORDER BY last_modified DESC\n"
        "LIMIT 50;",
    },
]


# ── SPARQL ───────────────────────────────────────────────────────────────
SPARQL: list[dict[str, str]] = [
    {
        "id": "sparql-epfl-repos",
        "name": "EPFL repositories",
        "summary": "Software owned by an EPFL-affiliated org (handle contains 'epfl').",
        "body": '# Repos linked to their owning Org via pulse:ownedBy; the org\'s GitHub\n# handle is pulse:githubOrganizationHandle. Filter to EPFL labs/orgs.\nPREFIX schema: <http://schema.org/>\nPREFIX pulse:  <https://open-pulse.epfl.ch/ontology#>\nSELECT ?org_handle ?repo WHERE {\n  ?repo a schema:SoftwareSourceCode ;\n        pulse:ownedBy ?org .\n  ?org pulse:githubOrganizationHandle ?org_handle .\n  FILTER(CONTAINS(LCASE(?org_handle), "epfl"))\n}\nORDER BY ?org_handle ?repo\nLIMIT 100',
    },
    {
        "id": "sparql-by-discipline",
        "name": "Top research disciplines",
        "summary": "Repos per Wikidata discipline (pulse:discipline) — the research areas covered.",
        "body": "# Disciplines are Wikidata Q-codes (e.g. Q428691 = computer engineering).\nPREFIX schema: <http://schema.org/>\nPREFIX pulse:  <https://open-pulse.epfl.ch/ontology#>\nSELECT ?discipline (COUNT(DISTINCT ?repo) AS ?repos) WHERE {\n  ?repo a schema:SoftwareSourceCode ;\n        pulse:discipline ?discipline .\n}\nGROUP BY ?discipline ORDER BY DESC(?repos)\nLIMIT 25",
    },
    {
        "id": "sparql-with-doi",
        "name": "Citable software (DOIs)",
        "summary": "Repos linked to a DOI via schema:citation — research output with a paper.",
        "body": '# DOIs appear either directly as a cited URL or via a ScholarlyArticle.\nPREFIX schema: <http://schema.org/>\nSELECT DISTINCT ?repo ?doi WHERE {\n  ?repo a schema:SoftwareSourceCode .\n  { ?repo schema:citation ?doi .\n    FILTER(REGEX(STR(?doi), "doi\\\\.org|10\\\\.\\\\d{4,}", "i")) }\n  UNION\n  { ?repo schema:citation ?article . ?article schema:identifier ?doi .\n    FILTER(REGEX(STR(?doi), "doi\\\\.org|10\\\\.\\\\d{4,}", "i")) }\n}\nORDER BY ?repo\nLIMIT 50',
    },
    {
        "id": "sparql-lang-discipline",
        "name": "Language × discipline",
        "summary": "Cross-tab programming language with research discipline.",
        "body": "# e.g. how much Rust shows up in the life sciences.\nPREFIX schema: <http://schema.org/>\nPREFIX pulse:  <https://open-pulse.epfl.ch/ontology#>\nSELECT ?discipline ?lang (COUNT(DISTINCT ?repo) AS ?n) WHERE {\n  ?repo a schema:SoftwareSourceCode ;\n        pulse:discipline ?discipline ;\n        schema:programmingLanguage ?lang .\n}\nGROUP BY ?discipline ?lang ORDER BY DESC(?n)\nLIMIT 100",
    },
    {
        "id": "sparql-by-language",
        "name": "Group by language",
        "summary": "schema:programmingLanguage histogram across the repo set.",
        "body": "PREFIX schema: <http://schema.org/>\nSELECT ?lang (COUNT(DISTINCT ?repo) AS ?repos) WHERE {\n  ?repo a schema:SoftwareSourceCode ;\n        schema:programmingLanguage ?lang .\n}\nGROUP BY ?lang ORDER BY DESC(?repos)",
    },
    {
        "id": "sparql-by-license",
        "name": "Group by license",
        "summary": "Repo counts per declared license.",
        "body": "PREFIX schema: <http://schema.org/>\nSELECT ?license (COUNT(DISTINCT ?repo) AS ?repos) WHERE {\n  ?repo a schema:SoftwareSourceCode ;\n        schema:license ?license .\n}\nGROUP BY ?license ORDER BY DESC(?repos)",
    },
    {
        "id": "sparql-recent",
        "name": "Recently active repos",
        "summary": "Repos pushed after a given date (gme-internal:pushed_at).",
        "body": '# Edit the SINCE date to slice by recency.\nPREFIX schema: <http://schema.org/>\nPREFIX gi:     <https://openpulse.science/git-metadata-extractor#>\nSELECT ?repo ?pushed WHERE {\n  ?repo a schema:SoftwareSourceCode ;\n        gi:pushed_at ?pushed .\n  FILTER(STR(?pushed) >= "2025-01-01")\n}\nORDER BY DESC(?pushed)\nLIMIT 50',
    },
]


# ── SPARQL · crawl graph ─────────────────────────────────────────────────
# The crawler's graph of accounts and repositories lives in the named graph
# ``urn:pulse:graph:crawl``, in the crawl vocabulary (see
# ``open_pulse.services.crawl_rdf``):
#   Classes: ``crawl:UserAccount``, ``crawl:OrganizationAccount``,
#            ``crawl:Resource``; values ``schema:name``, ``crawl:ownerHandle``,
#            ``crawl:exploredAt``.
#   Relations: ``crawl:contributesTo``, ``owns``, ``memberOf``, ``forkOf``,
#            ``dependsOn``, plus the opt-ins ``follows``, ``starred``,
#            ``watches``, ``openedIssueIn``, ``openedPullRequestIn``,
#            ``commentedIn``, ``reviewedPullRequestIn``.
# These chips used to be the Cypher (Neo4j) console's; they ask the same
# questions of the crawl graph.
SPARQL_CRAWL: list[dict[str, str]] = [
    {
        "id": "sparql-crawl-overview",
        "name": "Crawl graph at a glance",
        "summary": "Accounts and resources in the crawl graph, by class.",
        "body": "# The crawler's graph lives in one named graph. Classes:\n# crawl:UserAccount, crawl:OrganizationAccount, crawl:Resource.\nPREFIX crawl:  <https://open-pulse.epfl.ch/ontology/crawl#>\nPREFIX schema: <http://schema.org/>\nSELECT ?class (COUNT(DISTINCT ?node) AS ?n) WHERE {\n  GRAPH <urn:pulse:graph:crawl> { ?node a ?class }\n}\nGROUP BY ?class ORDER BY DESC(?n)",
    },
    {
        "id": "sparql-crawl-epfl-top-starred",
        "name": "Most successful EPFL repos",
        "summary": "EPFL-affiliated repositories ranked by in-graph stars.",
        "body": "# \"Most successful\" EPFL software, by how many crawled users starred it\n# (raw GitHub stars aren't in the crawl graph — this is a corpus proxy).\n# EPFL is matched by the owning organisation's URL containing 'epfl'.\nPREFIX crawl:  <https://open-pulse.epfl.ch/ontology/crawl#>\nPREFIX schema: <http://schema.org/>\nSELECT ?org (SAMPLE(?org_name) AS ?name) ?repo (COUNT(DISTINCT ?user) AS ?stars) WHERE {\n  GRAPH <urn:pulse:graph:crawl> {\n    ?org a crawl:OrganizationAccount ; crawl:owns ?repo .\n    FILTER(CONTAINS(LCASE(STR(?org)), \"epfl\"))\n    OPTIONAL { ?org schema:name ?org_name }\n    OPTIONAL { ?user crawl:starred ?repo }\n  }\n}\nGROUP BY ?org ?repo\nORDER BY DESC(?stars) ?repo\nLIMIT 25",
    },
    {
        "id": "sparql-crawl-org-starred",
        "name": "Top repos in one organization",
        "summary": "Most-starred repositories owned by a given GitHub org — swap the IRI.",
        "body": "# Change the IRI to any organisation. Its repos, ranked by in-graph\n# stars (crawl:starred edges from crawled users).\nPREFIX crawl:  <https://open-pulse.epfl.ch/ontology/crawl#>\nPREFIX schema: <http://schema.org/>\nSELECT ?repo (COUNT(DISTINCT ?user) AS ?stars) WHERE {\n  VALUES ?org { <https://github.com/epfLLM> }\n  GRAPH <urn:pulse:graph:crawl> {\n    ?org crawl:owns ?repo .\n    OPTIONAL { ?user crawl:starred ?repo }\n  }\n}\nGROUP BY ?repo\nORDER BY DESC(?stars) ?repo\nLIMIT 25",
    },
    {
        "id": "sparql-crawl-org-top-starred",
        "name": "Each org's flagship repo",
        "summary": "For every organization, its single most-starred repository.",
        "body": "# One row per organisation: its top repo by in-graph stars — a\n# leaderboard of flagship projects. The inner query counts stars per\n# (org, repo); the middle one keeps each org's maximum; joining the two\n# on ?org and ?stars picks the repo that reaches it.\nPREFIX crawl:  <https://open-pulse.epfl.ch/ontology/crawl#>\nPREFIX schema: <http://schema.org/>\nSELECT ?org (SAMPLE(?org_name) AS ?name) (SAMPLE(?repo) AS ?top_repo) ?stars WHERE {\n  {\n    SELECT ?org (MAX(?n) AS ?stars) WHERE {\n      SELECT ?org ?repo (COUNT(DISTINCT ?user) AS ?n) WHERE {\n        GRAPH <urn:pulse:graph:crawl> {\n          ?org a crawl:OrganizationAccount ; crawl:owns ?repo .\n          OPTIONAL { ?user crawl:starred ?repo }\n        }\n      } GROUP BY ?org ?repo\n    } GROUP BY ?org\n  }\n  {\n    SELECT ?org ?repo (COUNT(DISTINCT ?user) AS ?stars) WHERE {\n      GRAPH <urn:pulse:graph:crawl> {\n        ?org a crawl:OrganizationAccount ; crawl:owns ?repo .\n        OPTIONAL { ?user crawl:starred ?repo }\n      }\n    } GROUP BY ?org ?repo\n  }\n  OPTIONAL { GRAPH <urn:pulse:graph:crawl> { ?org schema:name ?org_name } }\n}\nGROUP BY ?org ?stars\nORDER BY DESC(?stars) ?org\nLIMIT 25",
    },
    {
        "id": "sparql-crawl-most-starred",
        "name": "Most-starred repos (overall)",
        "summary": "Repositories ranked by how many crawled users starred them.",
        "body": "# Community attention within the crawl, irrespective of owner.\nPREFIX crawl:  <https://open-pulse.epfl.ch/ontology/crawl#>\nPREFIX schema: <http://schema.org/>\nSELECT ?repo (COUNT(DISTINCT ?user) AS ?stars) WHERE {\n  GRAPH <urn:pulse:graph:crawl> { ?user crawl:starred ?repo }\n}\nGROUP BY ?repo\nORDER BY DESC(?stars) ?repo\nLIMIT 25",
    },
    {
        "id": "sparql-crawl-top-orgs",
        "name": "Top orgs by repos owned",
        "summary": "Most prolific GitHub organizations in the crawl graph.",
        "body": "# Organisation accounts ranked by the resources they own.\nPREFIX crawl:  <https://open-pulse.epfl.ch/ontology/crawl#>\nPREFIX schema: <http://schema.org/>\nSELECT ?org (SAMPLE(?org_name) AS ?name) (COUNT(DISTINCT ?repo) AS ?repos) WHERE {\n  GRAPH <urn:pulse:graph:crawl> {\n    ?org a crawl:OrganizationAccount ; crawl:owns ?repo .\n    OPTIONAL { ?org schema:name ?org_name }\n  }\n}\nGROUP BY ?org\nORDER BY DESC(?repos) ?org\nLIMIT 25",
    },
    {
        "id": "sparql-crawl-repos-by-community",
        "name": "Repos with most contributors",
        "summary": "Where the largest contributor communities have gathered.",
        "body": "# Distinct contributing accounts per repository.\nPREFIX crawl:  <https://open-pulse.epfl.ch/ontology/crawl#>\nPREFIX schema: <http://schema.org/>\nSELECT ?repo (COUNT(DISTINCT ?user) AS ?contributors) WHERE {\n  GRAPH <urn:pulse:graph:crawl> { ?user crawl:contributesTo ?repo }\n}\nGROUP BY ?repo\nORDER BY DESC(?contributors) ?repo\nLIMIT 25",
    },
    {
        "id": "sparql-crawl-top-contributors",
        "name": "Top contributors",
        "summary": "People who touch the most distinct repositories.",
        "body": '# Distinct repos per user account; bots excluded: [bot] in the login,\n# percent-encoded as %5Bbot%5D in the account IRI.\nPREFIX crawl:  <https://open-pulse.epfl.ch/ontology/crawl#>\nPREFIX schema: <http://schema.org/>\nSELECT ?user (SAMPLE(?user_name) AS ?name) (COUNT(DISTINCT ?repo) AS ?repos) WHERE {\n  GRAPH <urn:pulse:graph:crawl> {\n    ?user a crawl:UserAccount ; crawl:contributesTo ?repo .\n    FILTER(!REGEX(STR(?user), "(\\\\[|%5B)bot(\\\\]|%5D)", "i"))\n    OPTIONAL { ?user schema:name ?user_name }\n  }\n}\nGROUP BY ?user\nORDER BY DESC(?repos) ?user\nLIMIT 25',
    },
    {
        "id": "sparql-crawl-org-deps",
        "name": "Most-used dependencies in an org",
        "summary": "What an organization's code relies on most (crawl:dependsOn). EPFL by default.",
        "body": "# Across every repo the organisation owns, which dependencies recur most.\n# Swap the 'epfl' filter for any organisation.\nPREFIX crawl:  <https://open-pulse.epfl.ch/ontology/crawl#>\nPREFIX schema: <http://schema.org/>\nSELECT ?dependency (COUNT(DISTINCT ?repo) AS ?used_by_repos) WHERE {\n  GRAPH <urn:pulse:graph:crawl> {\n    ?org a crawl:OrganizationAccount ; crawl:owns ?repo .\n    ?repo crawl:dependsOn ?dependency .\n    FILTER(CONTAINS(LCASE(STR(?org)), \"epfl\"))\n  }\n}\nGROUP BY ?dependency\nORDER BY DESC(?used_by_repos) ?dependency\nLIMIT 25",
    },
    {
        "id": "sparql-crawl-user-deps",
        "name": "A contributor's dependencies",
        "summary": "The dependency footprint of one person across the repos they contribute to.",
        "body": "# Swap the account IRI. Across every repo this user contributes to, which\n# dependencies show up most often — their effective tech stack.\nPREFIX crawl:  <https://open-pulse.epfl.ch/ontology/crawl#>\nPREFIX schema: <http://schema.org/>\nSELECT ?dependency (COUNT(DISTINCT ?repo) AS ?in_repos) WHERE {\n  VALUES ?user { <https://github.com/hawkinsp> }\n  GRAPH <urn:pulse:graph:crawl> {\n    ?user crawl:contributesTo ?repo .\n    ?repo crawl:dependsOn ?dependency .\n  }\n}\nGROUP BY ?dependency\nORDER BY DESC(?in_repos) ?dependency\nLIMIT 25",
    },
    {
        "id": "sparql-crawl-dependency-hot",
        "name": "Most-depended-on repos",
        "summary": "Ecosystem hubs — repositories the most other repos depend on.",
        "body": "# Inbound crawl:dependsOn edges per repository.\nPREFIX crawl:  <https://open-pulse.epfl.ch/ontology/crawl#>\nPREFIX schema: <http://schema.org/>\nSELECT ?dependency (COUNT(DISTINCT ?dependent) AS ?dependents) WHERE {\n  GRAPH <urn:pulse:graph:crawl> { ?dependent crawl:dependsOn ?dependency }\n}\nGROUP BY ?dependency\nORDER BY DESC(?dependents) ?dependency\nLIMIT 25",
    },
    {
        "id": "sparql-crawl-people",
        "name": "Contributors as people",
        "summary": "Crawled contributors joined to the extractor's schema:Person records (name, ORCID).",
        "body": '# Joins the crawl graph to the extractor\'s people. A crawled GitHub\n# account matches a pulse:PlatformProfile by its username (case as\n# GitHub returns it); the profile points at the schema:Person.\nPREFIX crawl:  <https://open-pulse.epfl.ch/ontology/crawl#>\nPREFIX pulse:  <https://open-pulse.epfl.ch/ontology#>\nPREFIX schema: <http://schema.org/>\nSELECT ?account ?person (SAMPLE(?person_name) AS ?name) (SAMPLE(?orcid_id) AS ?orcid)\n       (COUNT(DISTINCT ?repo) AS ?repos) WHERE {\n  GRAPH <urn:pulse:graph:crawl> { ?account a crawl:UserAccount ; crawl:contributesTo ?repo . }\n  BIND(STRAFTER(STR(?account), "https://github.com/") AS ?login)\n  ?profile pulse:platform pulse:GitHub ;\n           pulse:platformUsername ?login ;\n           pulse:profileOf ?person .\n  OPTIONAL { ?person schema:name ?person_name }\n  OPTIONAL { ?person pulse:orcidIdentifier ?orcid_id }\n}\nGROUP BY ?account ?person\nORDER BY DESC(?repos) ?account\nLIMIT 25',
    },
]


# ── OpenSearch ───────────────────────────────────────────────────────────
# Two query languages share the OpenSearch tab: the SQL plugin (one-liner
# style) and the raw Search DSL (full power, JSON). The console picks
# which endpoint to hit based on the chip's `mode` field.
OPENSEARCH: list[dict[str, Any]] = [
    {
        "id": "os-sql-indices",
        "name": "List indices",
        "mode": "sql",
        "summary": "SQL-flavoured `SHOW TABLES` — every index visible to the user.",
        "body": "-- The OpenSearch SQL plugin treats indices as tables.\n"
        "-- SHOW lists everything visible to the current user.\n"
        "SHOW TABLES LIKE '%';",
    },
    {
        "id": "os-sql-git-count",
        "name": "Count git commits",
        "mode": "sql",
        "summary": "How many git commit docs landed in the GrimoireLab raw index.",
        "body": "-- Mordred writes raw git commits to git_demo_raw. Each doc = one commit.\n"
        "SELECT COUNT(*) AS commits FROM git_demo_raw;",
    },
    {
        "id": "os-sql-by-repo",
        "name": "Commits per repo",
        "mode": "sql",
        "summary": "Top repos in the index by commit volume.",
        "body": "-- The crawler's `origin` field stores the repo URL on every row.\n"
        "SELECT origin AS repo, COUNT(*) AS commits\n"
        "FROM git_demo_raw\n"
        "GROUP BY origin\n"
        "ORDER BY commits DESC\n"
        "LIMIT 25;",
    },
    {
        "id": "os-dsl-recent-commits",
        "name": "Recent commits (DSL)",
        "mode": "dsl",
        "summary": "Most recent N commits across every repo, raw _search DSL.",
        "body": "// Search-DSL form. Edit `index` to target a different one.\n"
        "// `_source` cherry-picks only the fields we display in the table.\n"
        "{\n"
        '  "index": "git_demo_raw",\n'
        '  "size": 25,\n'
        '  "_source": ["data.repository", "data.commit", "data.message", "data.AuthorDate"],\n'
        '  "sort": [{ "data.AuthorDate": { "order": "desc" } }]\n'
        "}",
    },
    {
        "id": "os-dsl-search-message",
        "name": "Search commit messages",
        "mode": "dsl",
        "summary": "Full-text search in the commit message field.",
        "body": "// Returns commits whose message matches a phrase. Edit `query` to adjust.\n"
        "{\n"
        '  "index": "git_demo_raw",\n'
        '  "size": 25,\n'
        '  "_source": ["data.repository", "data.commit", "data.message"],\n'
        '  "query": {\n'
        '    "match": { "data.message": "merge pull request" }\n'
        "  }\n"
        "}",
    },
    {
        "id": "os-sql-top-repos-enriched",
        "name": "Top repos · enriched",
        "mode": "sql",
        "summary": "Commit volume per repo in the enriched git index.",
        "body": "-- The enriched index uses ``origin`` for the repo URL — same as\n"
        "-- the activity panel on the hub.\n"
        "SELECT origin AS repo, COUNT(*) AS commits\n"
        "FROM git_demo_enriched\n"
        "GROUP BY origin\n"
        "ORDER BY commits DESC\n"
        "LIMIT 25;",
    },
    {
        "id": "os-dsl-activity-month",
        "name": "Activity timeline (one repo)",
        "mode": "dsl",
        "summary": "Monthly commits histogram for a single repo — drives the entity-page sparkline.",
        "body": "// Edit ``origin`` to point at any repo. ``grimoire_creation_date``\n"
        "// is the typed-date field used by GrimoireLab; ``date`` on raw\n"
        "// docs isn't always indexed as a date.\n"
        "{\n"
        '  "index": "git_*_enriched",\n'
        '  "size": 0,\n'
        '  "query": {\n'
        '    "term": { "origin": "https://github.com/EPFL-ENAC/enackubespray" }\n'
        "  },\n"
        '  "aggs": {\n'
        '    "by_month": {\n'
        '      "date_histogram": {\n'
        '        "field": "grimoire_creation_date",\n'
        '        "calendar_interval": "month",\n'
        '        "min_doc_count": 1\n'
        "      }\n"
        "    }\n"
        "  }\n"
        "}",
    },
    {
        "id": "os-dsl-top-contributors",
        "name": "Top contributors network-wide",
        "mode": "dsl",
        "summary": "Aggregate cardinality of distinct authors across every enriched git index.",
        "body": "// Top author_name values by commit count. The terms agg uses the\n"
        "// keyword sub-field so the analyzer doesn't tokenise names.\n"
        "{\n"
        '  "index": "git_*_enriched",\n'
        '  "size": 0,\n'
        '  "aggs": {\n'
        '    "by_author": {\n'
        '      "terms": { "field": "author_name", "size": 20 }\n'
        "    }\n"
        "  }\n"
        "}",
    },
    {
        "id": "os-dsl-most-active",
        "name": "Most active repos this year",
        "mode": "dsl",
        "summary": "Top origins by commit count restricted to a recent window.",
        "body": "// Adjust the ``gte`` value to shorten / extend the window.\n"
        "{\n"
        '  "index": "git_*_enriched",\n'
        '  "size": 0,\n'
        '  "query": {\n'
        '    "range": { "grimoire_creation_date": { "gte": "2024-01-01" } }\n'
        "  },\n"
        '  "aggs": {\n'
        '    "by_repo": {\n'
        '      "terms": { "field": "origin", "size": 20 }\n'
        "    }\n"
        "  }\n"
        "}",
    },
    {
        "id": "os-dsl-author-on-repo",
        "name": "Commits by author × repo",
        "mode": "dsl",
        "summary": "Top authors on a specific repo (a small co-occurrence query).",
        "body": "// Combine origin filter + author terms to see who drives a repo.\n"
        "{\n"
        '  "index": "git_*_enriched",\n'
        '  "size": 0,\n'
        '  "query": {\n'
        '    "term": { "origin": "https://github.com/EPFL-ENAC/enackubespray" }\n'
        "  },\n"
        '  "aggs": {\n'
        '    "by_author": {\n'
        '      "terms": { "field": "author_name", "size": 15 }\n'
        "    }\n"
        "  }\n"
        "}",
    },
    {
        "id": "os-sql-issues",
        "name": "GitHub issues count",
        "mode": "sql",
        "summary": "How many GitHub issue / PR docs landed in the github index.",
        "body": "-- Mordred writes one document per issue/PR action. Filter by\n"
        "-- pull_request_p to separate PRs from issues.\n"
        "SELECT COUNT(*) AS issues FROM github_demo_raw;",
    },
    {
        "id": "os-dsl-recent-issues",
        "name": "Recent issues (DSL)",
        "mode": "dsl",
        "summary": "Newest N issues / PRs across the github index.",
        "body": "// _source plucks just the fields useful for a status table.\n"
        "{\n"
        '  "index": "github_*_enriched",\n'
        '  "size": 25,\n'
        '  "_source": ["origin", "title", "state", "user_login", "created_at"],\n'
        '  "sort": [{ "created_at": { "order": "desc" } }]\n'
        "}",
    },
    {
        "id": "os-dsl-list-indices",
        "name": "List indices (DSL)",
        "mode": "dsl",
        "summary": "Raw _cat/indices via _search — handy when SQL plugin is disabled.",
        "body": "// _cat/indices doesn't return JSON; this DSL trick gives the same\n"
        "// data through _search, one bucket per index.\n"
        "{\n"
        '  "index": "_all",\n'
        '  "size": 0,\n'
        '  "aggs": {\n'
        '    "by_index": {\n'
        '      "terms": { "field": "_index", "size": 50 }\n'
        "    }\n"
        "  }\n"
        "}",
    },
    {
        "id": "os-dsl-activity-month-all",
        "name": "Monthly commits (all repos)",
        "mode": "dsl",
        "summary": "Network-wide date_histogram by month — pick 'Time series' on the result.",
        "body": "// size:0 → no hits; the agg buckets become tabular rows (key, doc_count).\n"
        "// Switch the result's 'View as' to Time series to plot it.\n"
        "{\n"
        '  "index": "git_*_enriched",\n'
        '  "size": 0,\n'
        '  "aggs": {\n'
        '    "by_month": {\n'
        '      "date_histogram": {\n'
        '        "field": "grimoire_creation_date",\n'
        '        "calendar_interval": "month",\n'
        '        "min_doc_count": 1\n'
        "      }\n"
        "    }\n"
        "  }\n"
        "}",
    },
    {
        "id": "os-dsl-commits-by-repo",
        "name": "Commits per repo (terms)",
        "mode": "dsl",
        "summary": "Top repos by commit count — clean terms agg; plots as a bar/scatter.",
        "body": "// Each bucket → one row [repo, doc_count].\n"
        "{\n"
        '  "index": "git_*_enriched",\n'
        '  "size": 0,\n'
        '  "aggs": {\n'
        '    "by_repo": { "terms": { "field": "origin", "size": 20 } }\n'
        "  }\n"
        "}",
    },
    {
        "id": "os-dsl-author-metrics",
        "name": "Author metrics (4-D scatter)",
        "mode": "dsl",
        "summary": "Per-author label + 4 numeric metrics — exercises the x/y/color/size scatter.",
        "body": "// Sub-aggs become extra numeric columns:\n"
        "//   [author, doc_count, commits, lines_added, lines_removed, files_touched].\n"
        "// Switch 'View as' to 2-D Scatter and map columns to x / y / color / size.\n"
        "{\n"
        '  "index": "git_*_enriched",\n'
        '  "size": 0,\n'
        '  "aggs": {\n'
        '    "by_author": {\n'
        '      "terms": { "field": "author_name", "size": 40 },\n'
        '      "aggs": {\n'
        '        "commits": { "value_count": { "field": "author_uuid" } },\n'
        '        "lines_added": { "sum": { "field": "lines_added" } },\n'
        '        "lines_removed": { "sum": { "field": "lines_removed" } },\n'
        '        "files_touched": { "sum": { "field": "files" } }\n'
        "      }\n"
        "    }\n"
        "  }\n"
        "}",
    },
    {
        "id": "os-dsl-author-by-repo-crosstab",
        "name": "Author × repo (cross-tab)",
        "mode": "dsl",
        "summary": "Nested terms-over-terms — flattens to [repo, author, doc_count] rows.",
        "body": "// Outer terms on origin, inner terms on author — one row per pair.\n"
        "{\n"
        '  "index": "git_*_enriched",\n'
        '  "size": 0,\n'
        '  "aggs": {\n'
        '    "by_repo": {\n'
        '      "terms": { "field": "origin", "size": 10 },\n'
        '      "aggs": {\n'
        '        "by_author": { "terms": { "field": "author_name", "size": 10 } }\n'
        "      }\n"
        "    }\n"
        "  }\n"
        "}",
    },
]


def by_engine() -> dict[str, list[dict[str, Any]]]:
    """Return chips per engine.

    DuckDB is intentionally excluded from the browser-facing list — the
    DuckDB backend route still exists (for advanced users hitting the API
    directly), but the Databases console focuses on the stores users
    actually run queries against day-to-day: SPARQL (the extractor's graphs
    and the crawl graph) and OpenSearch.
    """
    return {
        "sparql": SPARQL + SPARQL_CRAWL,
        "opensearch": OPENSEARCH,
    }
