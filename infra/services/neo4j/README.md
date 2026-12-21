# Neo4j (legacy, not part of the stack)

Open Pulse no longer runs Neo4j: the crawler graph now lives in the SPARQL
store, as the named graph `urn:pulse:graph:crawl` in the crawl vocabulary
(see `docs/development/concepts/crawl-graph.md`). This standalone recipe is
kept only to run the old Neo4j store on its own, as a baseline to benchmark
the crawl graph against, and to read an existing Neo4j database during the
migration (`scripts/migrate_neo4j_to_crawl_graph.py`).

Run it as its own compose project so the main stack never adopts or
removes it:

```bash
docker compose -p open-pulse-legacy --env-file .env up -d
```

To keep using an existing data directory from the old stack, point
`NEO4J_DIR` at it (for example `<repo>/data/neo4j`).

## How to configure your .env file?

Please create a folder where your data will be stored, and add it to `NEO4J_DIR`.

```
NEO4J_HTTP_PORT=7474
NEO4J_BOLT_PORT=7687

# initial DB user/password  (format:  user/Password)
NEO4J_AUTH=USER/PASSWORD

# JSON-encoded list of plugins
NEO4J_PLUGINS=["graph-data-science","apoc"]

# APOC security flags
NEO4J_UNRESTRICTED=apoc.*
NEO4J_ALLOWLIST=apoc.*

NEO4J_DIR=./neo4j

NEO4J_ACCEPT_LICENSE_AGREEMENT=yes
```

## How to deploy this service?

```
docker compose config
docker compose up -d
```

```
docker compose down
```
