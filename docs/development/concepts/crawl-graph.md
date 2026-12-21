---
title: Crawl graph
slug: /concepts/crawl-graph
---

# Crawl graph

The crawler's output, accounts and resources and how they connect, lives in
the SPARQL store as one named graph:

```text
urn:pulse:graph:crawl
```

It is described in its own small vocabulary, the **crawl vocabulary**
(`https://open-pulse.epfl.ch/ontology/crawl#`, prefix `crawl:`), kept apart
from the extractor's person-level metadata. The quest step
`crawl_graph_upload` loads it from the crawler's `crawler-graph.json`. Earlier
releases kept the same data in a Neo4j service; see
[Moving data from Neo4j](#moving-data-from-neo4j).

## Classes

| Class | What it is |
| --- | --- |
| `crawl:UserAccount` | A personal account on a platform (a GitHub user, a Hugging Face user, an ORCID iD the crawler met as a contributor). |
| `crawl:OrganizationAccount` | An organisation account (a GitHub organisation, a Hugging Face organisation). |
| `crawl:Resource` | Something the crawler visited or saw mentioned: a GitHub repository, a Zenodo record, a Hugging Face repository, an Infoscience item. |
| `crawl:CrawlRun` | One upload of a crawler graph, with its start time, quest name, seeds and source file. |

A node's IRI is the crawler's URL for it: `https://github.com/{login}`,
`https://github.com/{owner}/{repo}`, `https://zenodo.org/records/{id}`, and so
on. Repositories therefore share their IRI with the extractor's graph. An
account can carry both account classes when the crawler saw the same login in
both roles.

## Properties

Relations between nodes:

| Property | From → to |
| --- | --- |
| `crawl:owns` | account → resource |
| `crawl:memberOf` | user account → organisation account |
| `crawl:contributesTo` | user account → resource |
| `crawl:forkOf` | resource → resource |
| `crawl:dependsOn` | resource → resource |
| `crawl:follows` | user account → user account |
| `crawl:starred`, `crawl:watches` | user account → resource |
| `crawl:openedIssueIn`, `crawl:openedPullRequestIn`, `crawl:reviewedPullRequestIn`, `crawl:commentedIn` | user account → resource (only when the quest crawls issues and pull requests) |

Values on a node:

| Property | Value |
| --- | --- |
| `schema:name` | Display name. |
| `pulse:platformInternalId` | The platform's own id for the node. |
| `pulse:platform` | The platform, as a `pulse:PlatformEnumeration` member (`pulse:GitHub`, `pulse:Zenodo`, …). |
| `crawl:platformName` | The platform as a string, when no enumeration member fits (a self-hosted GitLab, …). |
| `crawl:subkind` | The crawler's concrete node type (`GitHubRepository`, `ZenodoRecord`, …). |
| `crawl:ownerHandle` | A resource's owner handle (`sdsc-ordes`), used to group repositories per owner for GrimoireLab. |
| `crawl:contributorCount` | A resource's contributor count, when the crawler reported one. |
| `crawl:exploredAt` | When the crawler explored the node (`xsd:dateTime`). Present means explored. |

## How uploads change the graph

The graph **accumulates** across runs:

- nodes and relations are only ever added; nothing a later crawl stops seeing
  is removed;
- each upload replaces the single values (`schema:name`,
  `pulse:platformInternalId`, `pulse:platform`, `crawl:platformName`,
  `crawl:subkind`, `crawl:ownerHandle`, `crawl:contributorCount`) of every node
  it describes;
- `crawl:exploredAt` is written only when the crawler explored the node. A
  later crawl that merely mentions an explored node never clears it.
- each upload also records a `crawl:CrawlRun`. Nodes do not point at the run
  that last saw them.

Repeating an upload with the same input leaves the nodes and relations as
they were; only one more `crawl:CrawlRun` is recorded.

The crawl graph is **not** copied into the default graph, so queries over the
extractor's published data are unaffected. Name it explicitly with
`GRAPH <urn:pulse:graph:crawl>`. A reader token scoped to a list of graphs
sees the crawl graph only when it is in that list.

## Example queries

Nodes by class:

```sparql
SELECT ?class (COUNT(DISTINCT ?node) AS ?n) WHERE {
  GRAPH <urn:pulse:graph:crawl> { ?node a ?class }
}
GROUP BY ?class
```

Relations by property:

```sparql
PREFIX crawl: <https://open-pulse.epfl.ch/ontology/crawl#>
SELECT ?p (COUNT(*) AS ?n) WHERE {
  GRAPH <urn:pulse:graph:crawl> { ?s ?p ?o . FILTER(isIRI(?o)) }
  FILTER(STRSTARTS(STR(?p), STR(crawl:)))
}
GROUP BY ?p
ORDER BY DESC(?n)
```

Accounts ranked by how many resources they contribute to:

```sparql
PREFIX crawl: <https://open-pulse.epfl.ch/ontology/crawl#>
SELECT ?account (COUNT(DISTINCT ?resource) AS ?n) WHERE {
  GRAPH <urn:pulse:graph:crawl> {
    ?account a crawl:UserAccount ; crawl:contributesTo ?resource .
  }
}
GROUP BY ?account
ORDER BY DESC(?n)
LIMIT 10
```

Crawled contributors joined with the extractor's people, through their
platform profile:

```sparql
PREFIX crawl:  <https://open-pulse.epfl.ch/ontology/crawl#>
PREFIX pulse:  <https://open-pulse.epfl.ch/ontology#>
PREFIX schema: <http://schema.org/>
SELECT ?account ?person ?name WHERE {
  GRAPH <urn:pulse:graph:crawl> {
    ?account crawl:contributesTo <https://github.com/sdsc-ordes/gimie> .
  }
  ?profile schema:url ?account ; pulse:profileOf ?person .
  OPTIONAL { ?person schema:name ?name }
}
```

## Where it is read

- **Pipeline:** `apply_grimoire_projects` groups explored resources by
  `crawl:ownerHandle` to build GrimoireLab's `projects.json`.
- **Hub:** entity-page neighbours and community panels, catalog top lists,
  overview counts and the "Present in" panel (`knowledge/crawl_graph.py`).
- **CHAOSS metrics:** contributors (all time), technical forks, dependents and
  upstream dependencies.

## Moving data from Neo4j

A node that ran an earlier release has its crawl history in Neo4j. Copy it
into the crawl graph once, while the old Neo4j container still runs:

```bash
uv run --with neo4j scripts/migrate_neo4j_to_crawl_graph.py --help
```

The script reads every node and relation over Bolt and writes them with the
same builders the upload step uses, so explored nodes keep their
`crawl:exploredAt`.

The standalone recipe in `infra/services/neo4j/` still runs the old store on
its own, as a separate compose project, for example to compare the two.
