---
title: Use Cases
slug: /use-cases
---

# Use Cases

Concrete examples of what you can answer with an Open Pulse deployment.
Each scenario picks the right backing layer for the question and gives
runnable queries.

The three layers are
[the crawl graph](../concepts/crawl-graph.md) for the collaboration network,
[the extractor's graphs](../concepts/metadata-and-ontology.md) for semantic /
metadata queries (both in the SPARQL store), and
[GrimoireLab on OpenSearch](../concepts/metrics-and-chaoss.md) for
time-series activity metrics. Many real questions touch two of them.

## 1. Community health: who keeps which repo alive?

**Goal.** Identify the contributors who carry a project, and how
exposure to a single person's activity has evolved.

**Layer.** GrimoireLab (commit-level history).

```python
# Top contributors over the last 6 months for one repo
from opensearchpy import OpenSearch
import os

os_client = OpenSearch(
    hosts=[{"host": "localhost", "port": 9200, "scheme": "https"}],
    http_auth=("admin", os.environ["OPENSEARCH_INITIAL_ADMIN_PASSWORD"]),
    verify_certs=False,
)

body = {
    "size": 0,
    "query": {
        "bool": {
            "filter": [
                {"term":  {"repo_name": "https://github.com/sdsc-ordes/gimie"}},
                {"range": {"author_date": {"gte": "now-6M/M"}}},
            ]
        }
    },
    "aggs": {"authors": {"terms": {"field": "Author_user_name", "size": 10}}},
}
print(os_client.search(index="git_demo_enriched", body=body)["aggregations"])
```

Pair the resulting list with the
`git-onion_demo_enriched_*` index — GrimoireLab's "onion model"
classifies authors into **core**, **regular** and **casual** tiers based
on commit share. A shrinking core tier is the bus-factor signal CHAOSS
calls out.

## 2. Cross-institutional collaboration patterns

**Goal.** Find users who contribute across multiple organisations, and
the org pairs they connect.

**Layer.** The crawl graph (SPARQL store).

```sparql
# Users who contribute to repos owned by more than one organisation
PREFIX crawl: <https://open-pulse.epfl.ch/ontology/crawl#>
SELECT ?user (COUNT(DISTINCT ?org) AS ?orgs)
       (GROUP_CONCAT(DISTINCT STR(?org); separator=" ") AS ?which) WHERE {
  GRAPH <urn:pulse:graph:crawl> {
    ?user a crawl:UserAccount ; crawl:contributesTo ?repo .
    ?org a crawl:OrganizationAccount ; crawl:owns ?repo .
  }
}
GROUP BY ?user
HAVING (COUNT(DISTINCT ?org) >= 2)
ORDER BY DESC(?orgs) ?user
LIMIT 20
```

```sparql
# Org-to-org collaboration weight (number of shared contributors)
PREFIX crawl: <https://open-pulse.epfl.ch/ontology/crawl#>
SELECT ?a ?b (COUNT(DISTINCT ?user) AS ?shared) WHERE {
  GRAPH <urn:pulse:graph:crawl> {
    ?a a crawl:OrganizationAccount ; crawl:owns ?r1 .
    ?b a crawl:OrganizationAccount ; crawl:owns ?r2 .
    ?user crawl:contributesTo ?r1 , ?r2 .
  }
  FILTER(STR(?a) < STR(?b))
}
GROUP BY ?a ?b
ORDER BY DESC(?shared)
LIMIT 20
```

The second query gives an undirected weighted graph; load the rows into a
notebook (networkx, Gephi) to draw the inter-org edges.

## 3. License and language landscape

**Goal.** Summarise the licenses and programming languages used by
repositories owned by a given organisation.

**Layer.** SPARQL store.

```sparql
PREFIX op:     <https://open-pulse.epfl.ch/ontology#>
PREFIX schema: <http://schema.org/>

SELECT ?license (COUNT(?repo) AS ?repos) WHERE {
  ?org op:githubOrganizationHandle "sdsc-ordes" ;
       op:owns ?repo .
  OPTIONAL { ?repo schema:license ?license }
}
GROUP BY ?license
ORDER BY DESC(?repos)
```

```sparql
PREFIX op:     <https://open-pulse.epfl.ch/ontology#>
PREFIX schema: <http://schema.org/>

SELECT ?language (COUNT(?repo) AS ?repos) WHERE {
  ?org op:githubOrganizationHandle "sdsc-ordes" ;
       op:owns ?repo .
  OPTIONAL { ?repo schema:programmingLanguage ?language }
}
GROUP BY ?language
ORDER BY DESC(?repos)
```

Swap the handle (`sdsc-ordes`, `EPFL-Open-Science`,
`SwissDataScienceCenter`, …) to compare orgs.

## 4. Walkthrough: from "who owns what" to "how active is it"

A typical evaluation question chains all three layers:

> *"For a given organisation, list its repositories, enrich them with
> license and language, then add commit activity over the last year."*

**Step 1 — crawl graph.** Find the repositories.

```sparql
PREFIX crawl: <https://open-pulse.epfl.ch/ontology/crawl#>
SELECT ?repo WHERE {
  GRAPH <urn:pulse:graph:crawl> {
    <https://github.com/EPFL-Open-Science> crawl:owns ?repo .
  }
}
ORDER BY ?repo
```

**Step 2 — extractor graphs.** Enrich each handle (the repository IRI from
step 1 without `https://github.com/`) with semantic metadata.

```sparql
PREFIX op:     <https://open-pulse.epfl.ch/ontology#>
PREFIX schema: <http://schema.org/>

SELECT ?handle ?license ?language ?stars WHERE {
  VALUES ?handle { "EPFL-Open-Science/EPFL_OS_Analysis" }  # ← from step 1
  ?repo op:githubRepositoryHandle ?handle ;
        op:githubRepoStars ?stars .
  OPTIONAL { ?repo schema:license ?license }
  OPTIONAL { ?repo schema:programmingLanguage ?language }
}
```

**Step 3 — GrimoireLab.** For each repo from step 1, ask OpenSearch
how many commits land per month over the last year.

```python
body = {
    "size": 0,
    "query": {
        "bool": {
            "filter": [
                {"terms": {"repo_name": ["https://github.com/EPFL-Open-Science/EPFL_OS_Analysis"]}},
                {"range": {"author_date": {"gte": "now-12M/M"}}},
            ]
        }
    },
    "aggs": {
        "monthly": {"date_histogram": {"field": "author_date", "calendar_interval": "month"}}
    },
}
```

The chain above is the same pattern the
[Quest pipeline](../architecture/index.md) automates inside the cluster
— the only difference is that here you compose it from a notebook.

## Scope and limitations

A few things the data model does not currently include, so do not
write queries around them:

- **No FAIR scores.** The store does not carry FAIR maturity indicators.
- **No `isEPFL` or similar institutional flags.** Membership is
  inferred via the graph's `:Org` nodes and `:OWNS` / `:MEMBER_OF`
  edges (and `AFFILIATED_WITH` links to ROR-registered institutions).
- **Discipline is coarse.** `op:discipline` holds Wikidata Q-codes and
  now spans many disciplines, but the majority of repositories still
  carry the generic `Q428691` ("open-source software") — treat
  discipline aggregates as indicative, not exhaustive.

For ready-made community-health numbers, you do not have to query the
stores yourself: the [CHAOSS Metrics API](../reference/chaoss-api.md)
serves 35 computed metrics per repository or project as JSON.

## Where to go next

- **Want to add your own organisation?** See
  [Register a node](../operations/register-a-node.md) for the hosted
  side, and [Architecture](../architecture/index.md) for the pipeline
  shape.
- **Want richer dashboards?** Edit them in OpenSearch Dashboards at
  [http://localhost:5601](http://localhost:5601) and save them to the
  same OpenSearch backend the production deployment uses.
- **Want to contribute analyses?** Open a PR with a notebook
  (Jupyter or Marimo); the community will help shape it into a use case
  here.
