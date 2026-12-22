---
name: uploading-crawl-graph
description: Use when loading a crawler-graph.json into the crawl graph in the SPARQL store (the crawl_graph_upload pipeline step): config, running it standalone, verifying counts, and moving data over from an old Neo4j.
---

# Uploading a crawl graph

The `crawl_graph_upload` step reads a `crawler-graph.json` and loads its
`users` / `orgs` / `repos` into the SPARQL store as the named graph
`urn:pulse:graph:crawl`, in the crawl vocabulary
(`https://open-pulse.epfl.ch/ontology/crawl#`). Reference:
`docs/development/concepts/crawl-graph.md`; code: `src/open_pulse/services/crawl_rdf.py`.

## Quest step config

```yaml
crawl_graph_upload:
  enabled: true
  input_dir: .quest-artifacts/<name>     # where the crawler wrote the graph
  input_filename: crawler-graph.json
  # graph: urn:pulse:graph:crawl         # keep the default; the Hub reads it
```

The connection comes from `services.sparql_store` (`endpoint`, write auth
from `SPARQL_AUTH` as `user/pass`). A quest that still says `neo4j_upload`
is read as `crawl_graph_upload`, with a deprecation warning; setting both
blocks is an error.

## What an upload does

- Adds nodes and relations; never removes any (the graph accumulates).
- Replaces the single values (name, platform id, platform, subkind, owner
  handle, contributor count) of every node the file describes.
- Writes `crawl:exploredAt` only for nodes the crawler explored, so a later
  crawl that only mentions a node never clears it.
- Records a `crawl:CrawlRun` (start time, quest, seeds, source file).

Repeating an upload with the same file leaves the nodes and relations as they
were (only another `crawl:CrawlRun` record is added), so the step is safe to
retry.

## Run standalone

```bash
op quest run-step crawl_graph_upload -c quest.<name>
```

The step logs a line of the form
`crawl_graph_upload: loaded users=<n> orgs=<n> repos=<n> from … into <urn:pulse:graph:crawl>`.

## Verify

Count nodes by class (reads may need the reader or admin credential):

```bash
curl -s -u "<user>:<pass>" -H 'Accept: text/csv' \
  --data-urlencode 'query=SELECT ?class (COUNT(?s) AS ?n) WHERE { GRAPH <urn:pulse:graph:crawl> { ?s a ?class } } GROUP BY ?class' \
  http://sparql-proxy:7878/query
```

The SPARQL console in the Hub (`/databases`) runs the same query.

## Moving data from an old Neo4j

A node that ran a release with Neo4j keeps its crawl history there. Copy it
once, while the old container still runs:

```bash
uv run --with neo4j scripts/migrate_neo4j_to_crawl_graph.py --help
```

The legacy store can run on its own from `infra/services/neo4j/` (as a
separate compose project), for comparisons against the crawl graph.

To reuse an existing load and skip re-ingesting, set
`crawl_graph_upload.enabled: false` in the quest.
