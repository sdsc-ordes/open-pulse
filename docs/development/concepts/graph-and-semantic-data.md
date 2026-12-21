---
title: Graph & Semantic Data
slug: /concepts/graph-and-semantic-data
---

# Graph & Semantic Data

Open Pulse keeps its data in one SPARQL store (`sparql_store`, typically
Oxigraph, but any SPARQL 1.1 + Graph Store HTTP Protocol backend works), in
two layers kept in separate named graphs:

- **The crawl graph** (`urn:pulse:graph:crawl`): the collaboration network
  the crawler found. Accounts and resources connected by contribution,
  ownership, membership, fork and dependency links, in the
  [crawl vocabulary](crawl-graph.md).
- **The extractor graphs**: semantically rich metadata about each
  repository, person and organisation, modelled with
  [the Open Pulse vocabulary](metadata-and-ontology.md), one named graph per
  run plus the published default graph.

Repositories carry the same IRI in both layers, and people join through
their platform profile, so one query can cross them.

```mermaid
flowchart LR
  C[Open Pulse Crawler] -->|crawler-graph.json| U[Quest step:<br/>crawl_graph_upload]
  U --> G[(crawl graph<br/>urn:pulse:graph:crawl)]
  C --> M[git-metadata-extractor]
  M -->|JSON-LD| Q[Quest step:<br/>sparql_upload]
  Q --> S[(extractor graphs<br/>run graphs + default)]
  G -. network questions .-> A1[Contributors, owners,<br/>forks, dependents]
  S -. semantic questions .-> A2[Metadata queries<br/>license, language, discipline]
```

## The crawl graph: the community network

### Schema

```mermaid
graph LR
  U((UserAccount)) -- contributesTo --> R((Resource))
  U -- starred / watches --> R
  U -- openedIssueIn / openedPullRequestIn --> R
  O((OrganizationAccount)) -- owns --> R
  U -- memberOf --> O
  U -- follows --> U2((UserAccount))
  R -- dependsOn --> R2((Resource))
  R -- forkOf --> R2
```

Three node classes and twelve relations, all in the `crawl:` namespace. The
core relations are `crawl:owns`, `crawl:contributesTo`, `crawl:memberOf` and
`crawl:forkOf`; the crawler can additionally record `crawl:dependsOn`,
`crawl:starred`, `crawl:watches`, `crawl:follows`, `crawl:openedIssueIn`,
`crawl:openedPullRequestIn`, `crawl:commentedIn` and
`crawl:reviewedPullRequestIn` (issue and pull-request edges are opt-in via
the quest's `crawl_issues` / `crawl_prs` flags). The
[crawl graph page](crawl-graph.md) lists every class and property and how
uploads change the graph.

### SPARQL examples

Each snippet runs against the store's query endpoint
(`http://localhost:7502/query` from the host,
`http://sparql-proxy:7878/query` inside the stack). They share these
prefixes:

```sparql
PREFIX crawl:  <https://open-pulse.epfl.ch/ontology/crawl#>
PREFIX schema: <http://schema.org/>
```

**Top contributors by repository breadth.**

```sparql
SELECT ?user (COUNT(DISTINCT ?repo) AS ?repos) WHERE {
  GRAPH <urn:pulse:graph:crawl> {
    ?user a crawl:UserAccount ; crawl:contributesTo ?repo .
  }
}
GROUP BY ?user
ORDER BY DESC(?repos)
LIMIT 10
```

**All repositories an organisation owns.**

```sparql
SELECT ?repo WHERE {
  GRAPH <urn:pulse:graph:crawl> {
    <https://github.com/sdsc-ordes> crawl:owns ?repo .
  }
}
ORDER BY ?repo
```

**Users who contribute to a given repository and to others
(co-contributors).**

```sparql
SELECT ?user (COUNT(DISTINCT ?other) AS ?also) WHERE {
  GRAPH <urn:pulse:graph:crawl> {
    ?user crawl:contributesTo <https://github.com/sdsc-ordes/gimie> ;
          crawl:contributesTo ?other .
    FILTER(?other != <https://github.com/sdsc-ordes/gimie>)
  }
}
GROUP BY ?user
ORDER BY DESC(?also)
LIMIT 10
```

**Repositories with the most forks in the store.**

```sparql
SELECT ?repo (COUNT(?fork) AS ?forks) WHERE {
  GRAPH <urn:pulse:graph:crawl> { ?fork crawl:forkOf ?repo }
}
GROUP BY ?repo
ORDER BY DESC(?forks)
LIMIT 10
```

**Who is connected to a user within two contribution hops.** SPARQL has
property paths but no shortest-path function; bounded hops cover most
collaboration questions:

```sparql
SELECT DISTINCT ?other WHERE {
  GRAPH <urn:pulse:graph:crawl> {
    <https://github.com/caviri> crawl:contributesTo/^crawl:contributesTo ?other .
    FILTER(?other != <https://github.com/caviri>)
  }
}
```

## SPARQL store: semantic queries

The extractor describes the same entities in more depth, modelled with a
small custom vocabulary plus schema.org and the W3C Organization and Time
ontologies. See
[Metadata & Ontology](metadata-and-ontology.md) for the vocabulary
reference and SPARQL examples.

### When to use which layer

| Question shape                                          | Layer                 |
| ------------------------------------------------------- | --------------------- |
| "Who contributes to, owns, forks or depends on what?"   | Crawl graph           |
| "Which accounts are connected within two hops?"         | Crawl graph (property paths) |
| "Which repos are MIT-licensed and written in Python?"   | Extractor graphs      |
| "All people whose membership in `sdsc-ordes` is still open" | Extractor graphs  |
| "Repositories enriched with linked external IDs (ORCID, …)" | Extractor graphs  |
| "Which crawled contributors are affiliated with EPFL?"  | Both, in one query    |

Whole-network algorithms (centrality, community detection, PageRank) are not
built into the store: export the crawl graph (for example with a
`CONSTRUCT` over `urn:pulse:graph:crawl`) and run them in a notebook.

## Cross-layer joins

Both layers are in the same store, so a join is one query. For example, the
licences and languages of every repository an organisation owns:

```sparql
PREFIX crawl:  <https://open-pulse.epfl.ch/ontology/crawl#>
PREFIX schema: <http://schema.org/>
SELECT ?repo ?license ?language WHERE {
  GRAPH <urn:pulse:graph:crawl> {
    <https://github.com/sdsc-ordes> crawl:owns ?repo .
  }
  OPTIONAL { ?repo schema:license ?license }
  OPTIONAL { ?repo schema:programmingLanguage ?language }
}
```

From Python, any SPARQL client works:

```python
from SPARQLWrapper import SPARQLWrapper, JSON

sparql = SPARQLWrapper("http://localhost:7502/query")
sparql.setReturnFormat(JSON)
sparql.setCredentials("<reader>", "<password>")  # reads are auth-gated by default
sparql.setQuery(QUERY)  # the query above
rows = sparql.query().convert()["results"]["bindings"]
```

## Where each backend runs

| Service        | Inside the stack                        | From the host                      |
| -------------- | --------------------------------------- | ---------------------------------- |
| SPARQL endpoint| `http://sparql-proxy:7878/query`        | `http://localhost:7502/query`      |

SPARQL **reads are auth-gated by default** (`SPARQL_READ_AUTH_PATHS`
in `infra/.env`; HTTP Basic with the `SPARQL_AUTH` credentials) —
set it to `__off__` for a public read endpoint. Host ports can shift if
you customise `infra/.env` — `op deploy ps` shows the live mapping.
