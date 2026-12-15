---
name: uploading-to-neo4j
description: Use when loading a crawler-graph.json into Neo4j (the neo4j_upload pipeline step) — config, running it standalone, verifying node counts, and the crawler-v3 schema caveat.
---

# Uploading a crawl graph to Neo4j

The `neo4j_upload` step reads a `crawler-graph.json` and ingests its
`users` / `orgs` / `repos` as nodes + relationships into Neo4j.

## Quest step config

```yaml
neo4j_upload:
  enabled: true
  input_dir: .quest-artifacts/<name>     # where the crawler wrote the graph
  input_filename: crawler-graph.json
```

Connection comes from `services.neo4j` (`bolt://neo4j-open-pulse:7687`,
auth `NEO4J_AUTH` as `user/pass`).

## Run standalone

```bash
op quest run-step neo4j_upload -c quest.<name>
```

The step logs a line of the form
`neo4j_upload: ingested users=<n> orgs=<n> repos=<n> from …`.

## Verify

```bash
# NEO4J_AUTH is user/pass in infra/.env
docker exec -i neo4j-open-pulse cypher-shell -u <user> -p <pass> --format plain \
  "MATCH (r) RETURN labels(r)[0] AS label, count(*) ORDER BY count(*) DESC;"
```

## Caveat — crawler v3 vs uploader

The crawler emits schema v3 (22 subkinds, URL-keyed nodes). The Neo4j uploader
has historically lagged the crawler schema (a 1.x-era uploader), so some v3
subkinds may not map cleanly. If counts look off after an upload, check the
uploader against the crawler version before assuming a data problem. See
`AGENTS.md` / project notes for the current state of this gap.

To reuse an existing Neo4j load and skip re-ingesting, set
`neo4j_upload.enabled: false` in the quest.
