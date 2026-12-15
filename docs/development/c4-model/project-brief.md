# Project brief: Open Pulse

Generated 2026-12-15 from `develop` at `000a6f2`. Audience: a new developer joining the project. Scope: the whole platform as one node runs it (this repository's package and compose stack, plus the ecosystem services the stack deploys); the legacy Streamlit UI, the placeholder `grimoirelab-db` / `grimoirelab-worker` pair and the standalone recipes under `infra/services/` are out.

## Summary

Open Pulse monitors open-source and open-science ecosystems. Starting from a list of seed repositories, a *quest* crawls the repositories, people and organisations around them, loads that network into a property graph (Neo4j), asks a metadata extractor for structured metadata about each repository, and loads the result as RDF into a SPARQL store (Oxigraph). The same repositories are handed to GrimoireLab, which collects their git, issue and pull-request activity into OpenSearch. On top of these stores the Hub, a FastAPI web application, serves a catalog, entity pages, CHAOSS community-health metrics, query consoles, an assistant and an MCP endpoint, and lets an operator run quests and control the stack. It exists so that research institutions can see and compare the software, data and people in their ecosystem from one self-hosted node. The source indices the Hub browses and the extractor consults (GitHub, GitLab, Hugging Face, Zenodo, OpenAlex and ten more platforms) are built by a separate microservice, the Sources service (`open-pulse-sources`): it ingests each platform into DuckDB files and Qdrant collections, and the extractor asks it over HTTP. Dashboards generated with the WebKit read a node through its HTTPS gateway.

## Assumptions and open questions

- Audience, flows, wireframes and public-safe output were chosen by the user; the summary and container list below were shown for correction before any page was generated.
- The crawler, the metadata extractor (GME) and the Sources service are separate repositories of the same ecosystem (`AGENTS.md` §1, §12), vendored as submodules and read at their pinned commits. They are modelled as containers of Open Pulse, with their components. `P/` = `src/open-pulse-crawler/src/open_pulse_crawler/`, `G/` = `src/git-metadata-extractor/git_metadata_extractor/`, `S/` = `src/open-pulse-sources/open_pulse_sources/`.
- GrimoireLab (mordred, SortingHat and their MariaDB and Valkey) is third-party software the node runs itself: one external system, opaque. The OpenSearch indices it fills are modelled as a store of Open Pulse, because the stack creates, tunes and reads them.
- The WebKit dashboard is modelled as one container, although each dashboard is a separate site in its author's repository: the kit ships no app of its own (`src/open-pulse-webkit/README.md`).
- Where code and `AGENTS.md` disagree, the code wins (see "Where the code differs" under Not covered).

## Vocabulary

| Term | Meaning |
| --- | --- |
| Quest | A YAML file describing one pipeline run: seeds, steps, services (`config/quest.example.yml`) |
| Step | One stage of a quest; seven exist, each can be disabled (`pipeline/runner.py` `STEP_REGISTRY`) |
| Checkpoint | `.quest-checkpoints/<quest>.json`: which steps finished, with a hash of each step's config |
| Hub | The FastAPI web application and API (`src/open_pulse/gui/hub/`) |
| GME | git-metadata-extractor: the service that returns JSON-LD metadata for a repository |
| Sources service | open-pulse-sources: ingests the source platforms into indices and serves retrieval and facts to GME |
| Named graph | The RDF graph a run is loaded into: `{base}/{YYYY-MM}/{runtime}`; publishing adds it to the default graph |
| Reader token | An admin-issued credential (`rdr_…`), stored hashed, optionally scoped to a list of named graphs |
| projects.json | GrimoireLab's list of projects and their repositories per backend (`git`, `github:issue`, `github:pull`, `github:repo`) |
| Applier | The sidecar that writes `projects.json` and restarts mordred |
| mordred | GrimoireLab's collector loop (sirmordred) |
| CHAOSS metric | A community-health metric declared as a `MetricSpec`; *unavailable* is never reported as zero |
| Project (CHAOSS) | A `projects.json` entry; its metrics are roll-ups over its repositories |
| Node | One hosted Open Pulse instance |

## The system (C4 level 1)

`open-pulse` · Open Pulse · owner: SDSC ORDES (the `sdsc-ordes` organisation). One team, one orchestration repository (`sdsc-ordes/open-pulse`) plus the ecosystem repositories it vendors as submodules (`AGENTS.md` §1, §12), deployed together by one compose stack.

## Actors (C4 level 1)

| id | Name | What they do with the system | Test | Evidence |
| --- | --- | --- | --- | --- |
| `operator` | Node operator | Signs in as `admin`: runs quests, applies GrimoireLab projects, controls the stack, issues reader tokens; also uses the CLI | human-role | `gui/hub/auth.py:354` `require_writable`, `:396` `require_admin`; `commands/quest.py:68` |
| `researcher` | Researcher | Signs in as `reader` (shared reader password or a reader token): browses the catalog and entity pages, reads metrics, runs read-only queries, asks the assistant | human-role | `gui/hub/auth.py:141` `_match_role`, `:156` `_match_credential` |
| `visitor` | Visitor | Opens the knowledge pages without signing in, when the node sets `HUB_PUBLIC_KNOWLEDGE` | human-role | `gui/hub/auth.py:336` `maybe_require_auth` |

## External systems (C4 level 1)

| id | Name | Why the system talks to it | Direction | Owner | Test | Evidence |
| --- | --- | --- | --- | --- | --- | --- |
| `github` | GitHub | Repositories, people, organisations, dependencies, push activity: read by the crawler, GME, the Sources service, GrimoireLab and the CLI | out | GitHub | ownership | `commands/activity.py:39`; `P/platforms/github/graphql.py:270`; `S/index/github_repos/config.py:45` |
| `gitlab` | GitLab instances | Projects, groups, users of the EPFL, ETHZ and SDSC instances (Sources; optional crawler adapter) | out | EPFL, ETH Zurich, SDSC | ownership | `src/open-pulse-sources/config/index/gitlab_epfl_projects.yaml:2` |
| `huggingface` | Hugging Face | Models, datasets, spaces, papers, organisations, users (Sources; optional crawler adapter) | out | Hugging Face | ownership | `S/index/_huggingface_base/config_base.py:53` |
| `zenodo` | Zenodo | Records and communities; also hosts the ROR dump (Sources; optional crawler adapter) | out | CERN | ownership | `S/index/zenodo_records/config.py:46` |
| `openalex` | OpenAlex | Works, authors, institutions (Sources; GME when refining) | out | OurResearch | ownership | `S/index/openalex/config.py:43`; `G/pipeline/stages/refine_with_llm.py:466` |
| `orcid` | ORCID | Public researcher records (Sources, GME, Hub facet names) | out | ORCID, Inc. | ownership | `S/index/orcid/config.py:38`; `G/providers/orcid_provider.py:167`; `gui/hub/knowledge/facets.py:239` |
| `ror` | ROR | Organisation registry: the dump (Sources), the API (GME) | out | ROR consortium | ownership | `S/index/ror/download.py:31`; `G/providers/ror_provider.py:182` |
| `infoscience` | Infoscience | EPFL publications, people, units (Sources, GME; optional crawler adapter) | out | EPFL | ownership | `src/open-pulse-sources/config/index/infoscience.yaml:22`; `G/providers/infoscience.py:31` |
| `ethz-rc` | ETH Research Collection | ETH Zurich publications (Sources) | out | ETH Zurich | ownership | `src/open-pulse-sources/config/index/ethz_research_collection.yaml:28` |
| `snsf` | SNSF data portal | Grants (Sources) | out | SNSF | ownership | `S/index/snsf/config.py:24` |
| `swissubase` | SWISSUbase | Research studies and datasets, read through a headless browser (Sources) | out | SWISSUbase consortium | ownership | `S/index/swissubase/config.py:50` |
| `renkulab` | RenkuLab | Projects and data (Sources) | out | SDSC | ownership | `S/index/renkulab/config.py:44` |
| `dockerhub` | Docker Hub | Image repositories (Sources) | out | Docker, Inc. | ownership | `S/index/dockerhub/config.py:41` |
| `oamonitor` | Swiss OA Monitor | Open-access publication data (Sources) | out | Swiss Open Access Monitor | ownership | `S/index/oamonitor/config.py:45` |
| `epfl-graph` | EPFL Graph | Concepts and categories (Sources) | out | EPFL | ownership | `S/index/epfl_graph/config.py:47` |
| `datacite` | DataCite | DOI metadata (Hub facet titles; optional crawler adapter) | out | DataCite | ownership | `gui/hub/knowledge/facets.py:224`; `P/platforms/datacite_adapter/adapter.py:33` |
| `label-registries` | Wikidata and Crossref | Labels for facet values (Hub) | out | Wikimedia; Crossref | ownership | `gui/hub/knowledge/facets.py:151`, `:217` |
| `package-registries` | Package registries | npm, PyPI, conda, crates.io, RubyGems, Go proxy (GME); PyPI name resolution (crawler) | out | their operators | ownership | `G/providers/package_registry_provider.py:45`; `P/dependency_utils.py:38` |
| `llm` | LLM and embedding API | Chat completions (Hub assistant, GME), embeddings and rerank (Sources) | out | provider chosen by the node | ownership | `gui/hub/routes/ai.py:715`; `S/index/_rcp/embed_client.py:70` |
| `grimoirelab` | GrimoireLab | Self-hosted: mordred reads `projects.json`, collects git and GitHub activity and writes the activity indices; SortingHat reconciles identities | it reads our file and writes our indices | CHAOSS / Bitergia | ownership | `docker-compose.grimoirelab.yml:198` |
| `mcp-client` | MCP client | An AI agent that calls the Hub's tools with a hub credential | in | the user of the agent | ownership | `gui/hub/mcp_server.py:205` `McpEndpoint` |

## Containers (C4 level 2)

Paths are under `src/open_pulse/` unless they start with `infra/`; compose files are under `infra/open-pulse-stack/`.

| id | Name | Kind | Runtime | Technology | Responsibility | Test | Evidence |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `hub` | Hub | app | process | Python 3.13, FastAPI, Jinja2, Alpine.js | Web UI and API: catalog, entity pages, CHAOSS metrics, consoles, assistant, MCP, quest and stack control | runs-separately | `docker-compose.yml:446`, `gui/hub/main.py:69` |
| `cli` | Open Pulse CLI | app | process | Python, Typer | Runs quests step by step with checkpoints; wraps `docker compose`; health checks; activity sync | runs-separately | `docker-compose.cli.yml:11`, `cli.py:11` |
| `crawler` | Crawler API | service | process | Python, FastAPI, uvicorn, PyGithub | Crawls from seeds in rounds, one background task per job; returns the URL-keyed graph of repositories, users, organisations, teams | runs-separately | `docker-compose.yml:104`, `P/api/__init__.py:88` |
| `gme` | Metadata extractor (GME) | service | process | Python, FastAPI, gunicorn, pydantic-ai | Extracts JSON-LD metadata for one repository, user or organisation, as a job; holds no index: retrieval and source facts come from the Sources service | runs-separately | `docker-compose.yml:165`, `G/app.py:119` |
| `sources` | Sources service | service | process | Python, FastAPI, uvicorn (port 8080), DuckDB, Qdrant client | Ingests each source platform, writes the DuckDB indices and the vector collections, publishes the read-only snapshots, serves retrieval, extractor facts and index search to GME, and a read-only MCP endpoint | runs-separately | `S/service/app.py:56`; `src/git-metadata-extractor/tools/deploy/docker-compose.yml:61` |
| `webkit-dashboard` | WebKit dashboard | app | browser | any web framework, static JSON snapshots | A dashboard generated with the open-pulse-webkit kit and published as a static site; reads a node through the HTTPS gateway with a reader token, at build time by default | runs-separately | `src/open-pulse-webkit/README.md`, `src/open-pulse-webkit/.env.example` |
| `applier` | Projects applier | service | process | Python 3.12, FastAPI | Writes `projects.json` atomically, derives the GitHub backends, restarts mordred | runs-separately | `docker-compose.grimoirelab.yml:338`, `infra/open-pulse-stack/grimoirelab/applier/main.py:146` |
| `neo4j` | Neo4j graph | db | schema | Neo4j (APOC) | Property graph of repositories, users, organisations and their relations | holds-data | `docker-compose.yml:11`, `services/neo4j.py:84` |
| `oxigraph` | Oxigraph RDF store | db | schema | Oxigraph (SPARQL 1.1) | Extracted metadata as RDF: one named graph per run, plus the published default graph | holds-data | `docker-compose.yml:382`, `services/sparql_store.py:141` |
| `opensearch` | Activity indices | db | index | OpenSearch 3 | GrimoireLab raw and enriched indices for git, issues, pull requests and repositories | holds-data | `docker-compose.grimoirelab.yml:66`, `setup.cfg.template:47` |
| `qdrant` | Vector index | db | index | Qdrant | One collection per source index, written by the Sources service; read by the Hub for look-up, related and backlinks | holds-data | `docker-compose.yml:330`, `S/index/github_repos/embed/pipeline.py:45`, `gui/hub/knowledge/qdrant.py:177` |
| `index-files` | Source index files | storage | directory | DuckDB files, one per index | Record tables and a `chunks` ledger per index, built by the Sources service; the Hub browses the published read-only snapshots (`*.ro.duckdb`) | holds-data | `S/index/_snapshot.py:69`, `gui/hub/knowledge/duckdb_browser.py:1192` |
| `crawl-files` | Crawl job files | storage | directory | JSON under `OPC_DATA_DIR` | Per job `request.json`, `state.json`, `graph.snapshot.json`; a response cache per host | holds-data | `P/api/deps.py:328`, `:341` |
| `gme-cache` | GME cache and jobs | db | schema | SQLite `providers.db` | Provider responses, pipeline results and job records in one key-value table | holds-data | `G/providers/cache.py:46`, `G/jobs.py:13` |
| `hub-db` | Hub database | db | schema | SQLite `app.db` | Reader tokens and their access log, saved queries and history, metrics history, wanted entities | holds-data | `gui/hub/appdb.py:53`, `gui/hub/tokens.py:50` |
| `quest-files` | Quest workspace | storage | directory | JSON, YAML, logs, zip | Quest configs, checkpoints, crawl graph, per-repository JSON-LD, run logs, archives | holds-data | `pipeline/runner.py:236`, `gui/hub/routes/pipeline.py:116` |
| `projects-conf` | GrimoireLab configuration | storage | directory | `projects.json`, `setup.cfg` | The project list mordred reads; also the Hub's definition of CHAOSS projects | holds-data | `docker-compose.grimoirelab.yml:354`, `gui/hub/chaoss/projects.py:35` |

Not containers (deployment or tooling): the edge proxy and the SPARQL proxy (Caddy, forwarding and auth delegation), Selenium and the `gimie-api` sidecar (helpers of GME and of the Sources service), `mordred-maintenance`, the one-shot `prepare-grimoire-config` and `prepare-opensearch`, Portainer, and GrimoireLab's own MariaDB, Valkey, nginx and OpenSearch Dashboards (inside the external system).

## Components (C4 level 3)

### hub

| id | Name | Responsibility | Interface | Evidence |
| --- | --- | --- | --- | --- |
| `hub-auth` | Auth and tokens | Roles, sessions, reader tokens, named-graph scope, login throttle, proxy auth endpoint | `require_auth`, `require_writable`, `GET /api/v1/system/store-auth` | `gui/hub/auth.py`, `tokens.py`, `routes/system.py:60` |
| `hub-pages` | Pages | Server-rendered operator and reader pages | `GET /`, `/status`, `/pipeline`, `/projects`, `/databases`, `/users`, … | `gui/hub/main.py:268`, `templates/` |
| `knowledge` | Knowledge layer | Catalog, facets, entity resolution, identity reconciliation, panels | `/hub/*`, `/api/hub/*` | `gui/hub/routes/hub.py`, `knowledge/` |
| `store-clients` | Store clients | The one SPARQL client (applies graph scope), Neo4j, OpenSearch, Qdrant and DuckDB readers, failure tracking, TTL cache | `sparql.build_request`, `stores.neo4j_run`, `qdrant.cached_panel` | `gui/hub/knowledge/sparql.py:193`, `stores.py:425` |
| `chaoss` | CHAOSS metrics | Metric registry, per-source computes, traces, recipes, project roll-ups and their cache | `/api/v1/metrics/chaoss/*`, `/chaoss/*` | `gui/hub/chaoss/` |
| `consoles` | Query consoles | SPARQL, Cypher, OpenSearch and DuckDB queries with read-only guards; saved queries and history | `/api/databases/*` | `gui/hub/routes/databases.py` |
| `assistant` | Assistant and MCP | LLM chat with tools; the same tools over MCP, filtered by role | `/api/ai/*`, `POST /mcp` | `gui/hub/routes/ai.py`, `ai_tools.py`, `mcp_server.py` |
| `quest-control` | Quest control | Launches quests in the CLI container, derives run status from the log, stops runs, lists archives | `/api/pipeline/*` | `gui/hub/routes/pipeline.py` |
| `projects-builder` | Projects builder | SPARQL or Neo4j selection of repositories, `projects.json` preview, apply | `/api/projects/*` | `gui/hub/routes/projects.py` |
| `ops` | Stack and services | Container list, start/stop/restart, logs, compose up/down, resources, service proxies, stats history | `/api/services/*`, `/api/stack/*`, `/api/stats/*`, `/api/crawler/*`, `/api/extractor/*` | `gui/hub/docker_client.py`, `routes/stack.py`, `routes/stats.py` |

### cli

| id | Name | Responsibility | Interface | Evidence |
| --- | --- | --- | --- | --- |
| `commands` | Commands | Typer groups: deploy, quest, services, gui, activity, health | `open-pulse <group> <command>` | `cli.py:13`, `commands/` |
| `runner` | Quest runner | Builds the tasks from the config, wraps each with retry and step context | `run_pipeline`, `run_single_step` | `pipeline/runner.py:212`, `:267` |
| `orchestrator` | Orchestrator | Runs tasks in order, writes the checkpoint, decides what resume may skip | `run_sequential` | `orchestrator.py:145` |
| `steps` | Pipeline steps | The seven steps and their shared failure-tolerance helpers | one function per step in `STEP_REGISTRY` | `pipeline/*.py`, `pipeline/_common.py:132` |
| `clients` | Service clients | Crawler, GME, Neo4j and SPARQL-store clients held by one run-scoped container | `ServiceContainer` | `services/container.py:22` |
| `quest-config` | Quest config | Pydantic models that validate the quest YAML | `QuestConfig` | `pipeline/config.py:328` |
| `applier-client` | Applier client | SPARQL or Cypher selection, `projects.json` building, calls to the applier; shared with the Hub | `build_projects_json`, `post_to_applier` | `utils/grimoire/applier_client.py:287`, `:394` |

### crawler (`P/` paths; `G/` and `S/` below)

| id | Name | Responsibility | Interface | Evidence |
| --- | --- | --- | --- | --- |
| `crawler-api` | API routers and auth | Start, status, graph, pause, resume, cancel; bearer check | `POST /api/v1/crawl/graphql`, `GET /api/v1/graph/{id}` | `P/api/v1.py:239`, `:432`, `P/auth.py:25` |
| `crawler-jobs` | Job manager | In-memory job registry, background runners, request and snapshot persistence, resume | `_run_crawl_graphql`, `_write_snapshot` | `P/api/deps.py:295`, `:577`, `:355` |
| `crawler-engine` | Crawl engine | Rounds over a frontier, visited set, thread pool, state file | `GitHubCrawler.crawl()` | `P/crawler.py:79`, `:1362`, `:276` |
| `crawler-registry` | Platform registry | Adapter by URL host; the adapter contract | `PlatformRegistry`, `PlatformAdapter` | `P/platforms/__init__.py:13`, `base.py:52` |
| `crawler-github` | GitHub clients | GraphQL and REST clients, token pool, rate limits, response cache | `GitHubGraphQLClient`, `GitHubClient` | `P/platforms/github/graphql.py:270`, `client.py:185` |
| `crawler-adapters` | Other platform adapters | GitLab, Zenodo, Infoscience, DataCite, Hugging Face, when enabled by `CRAWLER_PLATFORMS` | `fetch`, `expand` | `P/platforms/gitlab/adapter.py:55` and siblings |
| `crawler-enrich` | Enrichment | SBOM dependencies (PyPI names resolved), dependents | `fetch_dependencies_sbom`, `fetch_dependents` | `P/dependency_utils.py:67`, `:166` |
| `crawler-graph` | Graph model and node ids | Pydantic nodes, `GraphData`, URL canonicalisation | `GraphData`, `parse_seed` | `P/models.py:669`, `P/node_id.py:181` |
| `crawler-config` | Config and tokens | Enabled hosts, token pools | `enabled_instances`, `resolve_github_tokens` | `P/config.py:63`, `P/token_env.py:83` |

### gme

| id | Name | Responsibility | Interface | Evidence |
| --- | --- | --- | --- | --- |
| `gme-api` | API layer | Extract, job status and cancel, cache clear, health; schedules auto-ingest after a fresh result | `POST /v2/extract`, `GET /v2/jobs/{id}` | `G/api/extract.py:309`, `G/api/jobs.py:121`, `G/api/auto_ingest.py:102` |
| `gme-jobs` | Job store and runner | Job records; a job as an asyncio task with heartbeat and staleness check | `JobStore`, `_run_extract_job` | `G/jobs.py:16`, `G/api/extract.py:61`, `G/api/jobs.py:42` |
| `gme-service` | Extraction service | Pipeline-cache look-up, orchestrator, then the stage chains, response | `execute_extraction` | `G/services/extraction.py:97` |
| `gme-orchestrator` | Agent orchestrator | Context first, then the plan of the entity type | `PipelineOrchestrator.execute` | `G/pipeline/orchestrator.py:342`, `:130`, `G/pipeline/stages/context_gather.py:723` |
| `gme-agents` | Agents | One agent per entity kind, rule-based and LLM variants | `AgentRuntimeRegistry` | `G/agents/registry.py:28`, `G/agents/rule_based/repository_agent.py:312` |
| `gme-stages` | Stage chains | Reconcile, ROR resolvers, refine with a model, assemble, disciplines, concepts | `run_pipeline` | `G/pipeline/runner.py:62`, `G/pipeline/stages/reconciliation.py:1982`, `refine_with_llm.py:2217` |
| `gme-providers` | Provider layer | GitHub, ORCID, ROR, Infoscience, package registries, gimie sidecar | `build_provider_resources` | `G/providers/runtime.py:387`, `github_provider.py:491` |
| `gme-sources-client` | Sources client | Authenticated HTTP client of the Sources service | `SourcesClient.operation`, `retrieve` | `G/providers/sources_service.py:219`, `:400`, `:445` |
| `gme-models` | LLM model registry | Model profiles, key rotation, model factory | `create_pydantic_ai_model` | `G/agents/llm/model_config.py:49`, `:556` |
| `gme-jsonld` | JSON-LD and validation | JSON-LD build, canonical projection, schema and SHACL checks, run descriptor | `build_jsonld_output` | `G/pipeline/stages/jsonld_build.py:244`, `canonical_projection.py:461` |
| `gme-provider-cache` | Provider cache | Key-value cache with expiry behind providers, pipeline results and jobs | `ProviderCache` | `G/providers/cache.py:55` |

### sources

| id | Name | Responsibility | Interface | Evidence |
| --- | --- | --- | --- | --- |
| `src-api` | HTTP API and auth | Ingest, search, job, freshness, stats, compact and reset routes; bearer check | `POST /v2/indices/{name}/ingest`, `GET /v2/indices/jobs/{id}` | `S/service/app.py:56`, `api.py:460`, `:1854`, `auth.py:13` |
| `src-indices` | Index jobs | Background ingest jobs, one writer per index, embed step, job records | `run_<index>_ingest_job` | `S/service/indices/github_repos.py:87`, `jobs.py:16`, `_writer_lock.py:9`, `_embed_step.py:125` |
| `src-pipelines` | Per-index pipelines | Upstream client, DuckDB store, chunk-and-embed, retrieval, per index | `ingest_*`, `embed_*` | `S/index/github_repos/ingest/repos.py:93`, `storage/duckdb_store.py:32`, `embed/pipeline.py:225` |
| `src-retrieval` | Retrieval and facts | Retrieval methods, snapshot look-ups, concept tagging, ensure-indexed | `POST /v2/retrieval/…`, `POST /v2/extractor/…` | `S/service/retrieval.py:197`, `extractor.py:159`, `extractor_ingest.py:45` |
| `src-federated` | Federated layer | Adapter per index, federated search, manifest | `federated_search`, `build_manifest` | `S/index/_federated/search.py:20`, `registry.py:97`, `manifest.py:56` |
| `src-snapshots` | Snapshot publication | Atomic read-only copy of an index, without `chunks` | `publish_snapshot` | `S/index/_snapshot.py:69` |
| `src-rete` | Rete snapshot runtime | Snapshots as queryable datasets | `/v2/rete/*` | `S/service/snapshot_runtime.py:66` |
| `src-rcp` | Inference clients | Embeddings and rerank | `RCPEmbeddingClient`, `RCPRerankerClient` | `S/index/_rcp/embed_client.py:70`, `reranker_client.py:42` |
| `src-mcp` | MCP server | Read-only tools at `/mcp` | `create_mcp` | `S/mcp_server/server.py:80` |

## Relationships

| From | To | What is carried | Protocol | Evidence |
| --- | --- | --- | --- | --- |
| operator, researcher, visitor | hub | opens pages, calls the API | HTTPS | `infra/services/edge-proxy/Caddyfile:62` |
| researcher, visitor → webkit-dashboard → | hub (consoles, chaoss, knowledge) | people view the static site; it runs Cypher and OpenSearch queries, reads CHAOSS metrics and collections | JSON/HTTPS through the gateway, reader token; at build time by default | `src/open-pulse-webkit/README.md:213`, `.env.example` |
| webkit-dashboard | oxigraph | SPARQL queries (`POST /sparql/query`) | SPARQL/HTTPS through the edge and SPARQL proxies | `src/open-pulse-webkit/.env.example` |
| operator | cli | runs `open-pulse quest start`, `deploy up`, `health` | shell (`scripts/op`) | `scripts/op:16` |
| mcp-client | hub (assistant) | calls tools with a bearer credential | MCP over HTTP | `mcp_server.py:159` |
| hub (store-clients) | oxigraph | runs scoped SPARQL queries | SPARQL/HTTP via the proxy | `knowledge/sparql.py:246` |
| hub (store-clients) | neo4j | runs read transactions | Bolt | `knowledge/stores.py:425` |
| hub (store-clients) | opensearch | searches the enriched indices | HTTPS, SQL or DSL | `knowledge/opensearch.py:48` |
| hub (store-clients) | qdrant | scrolls and searches collections | HTTP | `knowledge/qdrant.py:177` |
| hub (store-clients) | index-files | reads read-only DuckDB snapshots | file | `knowledge/duckdb_browser.py:1192` |
| hub (auth, consoles, ops) | hub-db | reads and writes tokens, queries, history | SQLite | `appdb.py:115` |
| hub (quest-control) | cli | starts `open-pulse quest start` | `docker exec` over the socket | `routes/pipeline.py:578` |
| hub (quest-control) | quest-files | reads run logs, archives; writes quest YAML | file | `routes/pipeline.py:268`, `:980` |
| hub (projects-builder) | applier | posts `projects.json` | JSON/HTTP, bearer | `utils/grimoire/applier_client.py:394` |
| hub (chaoss) | projects-conf | reads project definitions | file | `chaoss/projects.py:35` |
| hub (assistant) | llm | streams chat completions | JSON/HTTPS, SSE | `routes/ai.py:702` |
| hub (assistant, ops) | gme (gme-api) | searches, submits extractions | JSON/HTTP | `routes/extractor.py:53` |
| hub (assistant, ops) | crawler (crawler-api) | submits and manages crawls | JSON/HTTP | `routes/crawler.py:133` |
| hub (knowledge) | label-registries, datacite, orcid | labels, DOI titles, names for facets | JSON/HTTPS | `knowledge/facets.py:151`, `:217`, `:224`, `:239` |
| cli (steps) | crawler | submits a crawl, polls it, fetches the graph | GraphQL/HTTP | `services/crawler.py:81` |
| cli (steps) | neo4j | merges nodes and relations | Bolt | `services/neo4j.py:84` |
| cli (steps) | gme | submits an extraction, polls the job | JSON/HTTP | `services/metadata_extractor.py:282` |
| cli (steps) | oxigraph | loads N-Triples, publishes to the default graph | Graph Store / SPARQL Update | `services/sparql_store.py:141`, `:198` |
| cli (steps) | applier | posts `projects.json` | JSON/HTTP, bearer | `pipeline/apply_grimoire_projects.py:120` |
| cli (steps, orchestrator) | quest-files | reads and writes artefacts and checkpoints | file | `orchestrator.py:115` |
| cli (commands) | github | polls push activity | JSON/HTTPS | `commands/activity.py:121` |
| crawler (crawler-github, crawler-enrich) | github, package-registries | entities by GraphQL, the REST route, SBOM, dependents; PyPI names resolved to repositories | GraphQL and REST over HTTPS, token pool | `P/platforms/github/graphql.py:481`, `P/dependency_utils.py:67`, `:38` |
| crawler (crawler-adapters) | gitlab, zenodo, infoscience, datacite, huggingface | crawls those hosts when listed in `CRAWLER_PLATFORMS` | HTTPS APIs | `P/config.py:63`, `P/platforms/` |
| crawler (jobs, engine, GitHub clients); gme (gme-provider-cache) | crawl-files; gme-cache | request, state, graph snapshot, response cache; provider responses, pipeline results, job records | file; SQLite | `P/api/deps.py:429`, `:355`, `P/crawler.py:276`; `G/providers/cache.py:46` |
| gme (gme-providers, gme-stages, gme-models) | github, orcid, ror, infoscience, package-registries; openalex; llm | repository context, people, organisations, packages; works when refining; a model in the llm and hybrid runtimes | HTTPS | `G/providers/github_provider.py:491`, `orcid_provider.py:167`, `ror_provider.py:182`, `G/pipeline/stages/refine_with_llm.py:466`, `G/agents/llm/model_config.py:556` |
| gme (gme-sources-client) | sources (src-api) | retrieval, extractor facts, ensure-indexed | JSON/HTTP, bearer | `G/providers/sources_service.py:400`, `:445`; `S/service/extractor.py:211` |
| sources (src-pipelines) | github, gitlab, huggingface, zenodo, openalex, orcid, ror, infoscience, ethz-rc, snsf, swissubase, renkulab, dockerhub, oamonitor, epfl-graph | ingests records | HTTPS APIs (ROR: the dump; SWISSUbase: through Selenium) | the `S/index/<name>/config.py` lines of the externals table |
| sources (src-pipelines, src-snapshots, src-retrieval, src-rete) | index-files, qdrant | writes records and chunks, publishes and reads snapshots; upserts points, vector search | DuckDB files; HTTP | `S/index/github_repos/storage/duckdb_store.py:71`, `S/index/_snapshot.py:69`, `S/service/extractor_lookups.py:11`, `S/index/github_repos/embed/pipeline.py:225` |
| sources (src-rcp) | llm | embeddings, rerank | JSON/HTTPS | `S/index/_rcp/embed_client.py:70`, `reranker_client.py:42` |
| operator | sources (src-api) | starts and follows ingests | JSON/HTTP, bearer API token | `S/service/api.py:460`, `:1854` |
| applier | projects-conf | writes `projects.json` | file | `grimoirelab/applier/main.py:162` |
| applier | grimoirelab | restarts mordred | Docker CLI over the socket | `grimoirelab/applier/main.py:170` |
| grimoirelab | projects-conf | reads `projects.json` and `setup.cfg` | file | `setup.cfg.template:12` |
| grimoirelab | github | clones repositories, reads issues and pull requests | git, HTTPS | `setup.cfg.template:54` |
| grimoirelab | opensearch | writes raw and enriched indices | HTTPS | `setup.cfg.template:14` |

## Data model

A crawl produces a graph of `Repo`, `User` and `Org` nodes with typed relations. The extractor produces one JSON-LD document per repository, loaded as RDF. GrimoireLab produces one document per commit, issue and pull request. The Sources service produces one DuckDB file and one vector collection per index; the crawler and GME each keep their own job files and cache. The Hub keeps its own small relational state.

### Schemas

| id | Name | Kind | Lives in | Defined in | Evidence |
| --- | --- | --- | --- | --- | --- |
| `graph` | Crawl graph | document (property graph) | `neo4j` | `services/neo4j.py` | `:430`, `:449`, `:468`, relation types `:11` |
| `rdf` | Metadata graph | ontology | `oxigraph` | Open Pulse ontology and GME namespace, as queried by the Hub | `gui/hub/chaoss/metrics/graph_metrics.py:73`, `knowledge/facets.py:61` |
| `activity` | Activity indices | document | `opensearch` | `grimoirelab/config/setup.cfg.template` | `:47`, `:78`, `:92`, `:101` |
| `appdb` | Hub database | relational | `hub-db` | `tokens.py`, `routes/databases.py`, `routes/stats.py`, `deprecation.py`, `knowledge/wanted.py` | `tokens.py:50`, `routes/databases.py:114` |
| `quest` | Quest files | json-schema | `quest-files` | `pipeline/config.py`, `orchestrator.py`, `pipeline/_common.py` | `config.py:328`, `orchestrator.py:129` |
| `projects` | projects.json | document | `projects-conf` | `utils/grimoire/applier_client.py`, `grimoirelab/applier/main.py` | `applier_client.py:287`, `main.py:68` |
| `vectors` | Source collections | document | `qdrant` | the Sources service; one collection per index | `S/index/github_repos/embed/pipeline.py:45`, `knowledge/resolvers/github.py:22` |
| `crawlfiles` | Crawl job files | json-schema | `crawl-files` | `P/api/deps.py`, `P/crawler.py`, `P/models.py` | `deps.py:341`, `crawler.py:281`, `models.py:669` |
| `gmecache` | GME cache and jobs | relational | `gme-cache` | `G/providers/cache.py`, `G/api_models/contracts.py` | `cache.py:46`, `contracts.py:72`, `:137`, `:198` |
| `sourcesdb` | Source index (DuckDB) | relational | `index-files` | `S/index/<name>/storage/schema.sql` | `S/index/github_repos/storage/schema.sql:4`, `:33` |
| `sourcesjobs` | Ingest job record | json-schema | `sources` (src-indices; persisted in the service's own SQLite cache) | `S/service/api_models.py` | `:398` |

### Entities

| Schema | Entity | Identifier | References | Defined / mapped by | Evidence |
| --- | --- | --- | --- | --- | --- |
| graph | `Repo` | `full_name` (the canonical URL) | relations to `User`, `Org`; `owner` is a bare display property | `Neo4jService.upload` | `services/neo4j.py:468` |
| graph | `User` | `login` (the canonical URL) | relations to `Repo`, `Org` | same | `:430` |
| graph | `Org` | `login` (the canonical URL) | relations to `Repo` | same | `:449` |
| rdf | `schema:SoftwareSourceCode` | IRI `https://github.com/{owner}/{repo}` | `schema:author`, `pulse:hasContribution` | GME output, `_jsonld_to_ntriples` | `services/sparql_store.py:300` |
| rdf | `schema:Person` | IRI | `pulse:githubUsername` | same | `knowledge/identity.py:469` |
| rdf | `org:Organization` | IRI | `pulse:unitOf` | same | `knowledge/identity.py:386` |
| rdf | `pulse:Contribution` | blank or IRI | `pulse:contributionTo` → repository | same | `chaoss/metrics/git_metrics.py:98` |
| activity | git commit (`git_*_enriched`) | document id | `origin` = repository URL, `author_uuid` → SortingHat identity | mordred | `chaoss/metrics/backends.py:165` |
| activity | issue (`github_enriched`), pull request (`github-pull_enriched`), repository (`github-repo_enriched`) | document id | `origin` | mordred | `setup.cfg.template:78`, `:101`, `:92` |
| appdb | `reader_tokens` | `id` | none | `tokens.py` | `:50` |
| appdb | `token_access`, `token_rollup` | `id`, `token_id` | `token_id` → `reader_tokens.id` | `tokens.py` | `:57`, `:65` |
| appdb | `saved_queries`, `query_history` | `id` | `query_history.token_id` → `reader_tokens.id` | `routes/databases.py` | `:114`, `:121` |
| appdb | `metrics_history` | `id` | none | `routes/stats.py` | `:500` |
| appdb | `hub_wanted`, `api_deprecation_hits` | `id`, `path` | none | `knowledge/wanted.py`, `deprecation.py` | `wanted.py:26`, `deprecation.py:55` |
| quest | Quest config | `quest.name` | names the checkpoint file | `QuestConfig` | `pipeline/config.py:328` |
| quest | Checkpoint | `<quest.name>.json` | `completed_tasks` → step names | `run_sequential` | `orchestrator.py:129` |
| quest | Crawl graph file, JSON-LD file, failed-items file, run log | file name | `<owner__repo>.json` ← `Repo.full_name` | steps | `pipeline/crawler.py:104`, `metadata_extractor.py:298`, `_common.py:73` |
| projects | Project group | slug | `git[]` → repository URL | `build_projects_json` | `applier_client.py:287` |
| crawlfiles | `request.json`, `state.json`, `graph.snapshot.json` | job directory | graph `{schema_version: 3, users, orgs, repos, teams}`, each keyed by canonical URL; the CLI saves it as `crawler-graph.json` | `GraphData`, `save_state` | `P/models.py:675`, `P/crawler.py:281` |
| gmecache | table `responses` (`key`, `value`, `expires_at`) holding, among others, `V2ExtractJob` (`job_id`, `status`, `request`, `submitted_at`, `started_at`, `completed_at`, `last_heartbeat_at`, `result`, `error`) | `key`; `job_id` | `request` → `V2ExtractRequest`, `result` → `V2ExtractResponse` | `ProviderCache`, `JobStore` | `G/providers/cache.py:46`, `G/api_models/contracts.py:198` |
| gmecache | `V2ExtractRequest` (`source_url`, `source_mode`, `output_format`, `agent_runtime`, `include_internal_fields`, `model_override`, `refresh`), `V2ExtractResponse` (`detected_type`, `output`, `warnings`, `stats`, `extraction_run`, `provenance`) | `source_url` | `output` is the JSON-LD the CLI saves | pydantic | `contracts.py:72`, `:137` |
| sourcesdb | `repos` (GitHub index; other indices have their own record tables) and the `chunks` ledger | `repo_id` (canonical URL); `chunk_id` | `chunks.entity_id` → record, `chunks.vector_id` → Qdrant point | `GitHubReposStore` | `S/index/github_repos/storage/schema.sql:4`, `:33` |
| sourcesjobs | `IndexIngestJob` | `job_id` | `index_name` | `IndexIngestJobStore` | `S/service/api_models.py:398` |
| vectors | `github_repos` and one collection per index (cosine) | point id | `chunks.vector_id` | `embed_repos` | `S/index/github_repos/embed/pipeline.py:45` |

### Identifiers across stores

- A repository is its canonical URL `https://github.com/owner/repo` in Neo4j (`Repo.full_name`, `services/neo4j.py:204`) and as an IRI in Oxigraph, the `origin` field in OpenSearch (with or without `.git`: `chaoss/metrics/backends.py:173`), `owner__repo.json` in the quest workspace, and a `git` URL in `projects.json`.
- A named graph IRI `{base}/{YYYY-MM}/{runtime}` is written by `sparql_upload`, listed by the Hub, and stored in a reader token's `scope_json`.
- `query_history.token_id` and `token_access.token_id` are `reader_tokens.id`.
- A quest's `name` names its checkpoint file; a run's `run_id` names its log and pid files under `data/hub/runs/`.

## State machines

- **Quest checkpoint** (`orchestrator.py:34`): `in_progress` → `in_progress` (after each step) → `complete`; `in_progress` → `failed` (a step raised; `failed_task` set); `failed` → `in_progress` on `--resume`.
- **Hub run status** (`routes/pipeline.py:298`), derived from the log, not stored: `pending` → `running` → `completed` | `failed` (a failed step, or a log silent for more than 300 s). Each step: `pending` → `running` → `done` | `skipped` | `failed`.
- **Crawl job** (`P/api/deps.py:32`, in the in-memory job record): `pending` → `running` (`deps.py:600`) → `completed` (`:647`) | `failed` (`:610`, `:652`) | `cancelled` (`:644`); `running` ⇄ `paused` (`P/api/v1.py:587`, `:621`); `failed` or `cancelled` → `pending` on resume.
- **GME extraction job** (`G/api_models/contracts.py:190`): `pending` (`G/api/extract.py:366`) → `running` (`:86`) → `completed` (`:125`) | `failed` (`:128`, `:155`, or no heartbeat for 600 s: `G/api/jobs.py:70`) | `cancelled` (`G/api/jobs.py:167`).
- **Sources ingest job** (`S/service/api_models.py:20`): `pending` (`S/service/api.py:478`) → `running` (`S/service/indices/github_repos.py:100`) → `completed` (`:137`) | `failed` (`:106`, `:152`).
- **Metric result** (`chaoss/metrics/model.py:89`): computed, or *unavailable* when a backend failed.

## Key flows

### Run a quest

Trigger: the operator starts a quest, from the Hub's Quests page or with `open-pulse quest start --config <yaml>`.

1. Hub `run_quest` execs `open-pulse quest start` in the CLI container (`gui/hub/routes/pipeline.py:579`); a detached run gets a log and a pid file · writes run log, pid file
2. `run_pipeline` validates the YAML and builds the tasks (`pipeline/runner.py:212`) · reads quest config
3. `run_sequential` writes the checkpoint `in_progress` (`orchestrator.py:186`) · writes checkpoint
4. `crawler` step: `submit_crawl` → poll → `get_graph` (`services/crawler.py:81`); inside the crawler: `start_crawl_graphql` → `_run_crawl_graphql` → `GitHubCrawler.crawl()` → `GitHubGraphQLClient` → GitHub, a snapshot after each round (`P/api/v1.py:239`, `P/api/deps.py:577`, `P/crawler.py:1362`) · writes `graph.snapshot.json`, then `crawler-graph.json`
5. `neo4j_upload` step: `Neo4jService.upload` merges nodes and relations (`services/neo4j.py:84`) · reads `crawler-graph.json` · writes `Repo`, `User`, `Org`
6. `metadata_extractor` step: one extraction per repository, `POST /v2/extract` then poll (`services/metadata_extractor.py:282`); see "Extract one repository" · writes `<owner__repo>.json`, failed-items file
7. `sparql_upload` step: JSON-LD → N-Triples → `POST /store?graph=` then, when publishing, `ADD <g> TO DEFAULT` (`services/sparql_store.py:141`, `:198`) · writes the named graph
8. `apply_grimoire_projects` step: `build_owner_grouped_projects` groups repositories by owner from Neo4j and posts to the applier (`pipeline/apply_grimoire_projects.py:120`, `utils/grimoire/applier_client.py:330`) · reads `Repo.owner`, `Repo.full_name`
9. `archive_outputs` step zips the JSON-LD directory (`pipeline/archive_outputs.py:83`) · writes archive
10. The Hub derives step and run status from the log (`routes/pipeline.py:268`) · reads run log

Result: the checkpoint is `complete`; the graph, the RDF and `projects.json` are updated. A step fails when more than `max_failure_ratio` of its items fail; `--resume` skips steps whose config hash is unchanged and retries failed items.

### Extract one repository

Trigger: the `metadata_extractor` step posts one repository URL to `POST /v2/extract` (hybrid runtime followed here).

1. `extract_post` classifies the URL, stores a pending job and starts the task (`G/api/extract.py:309`) · writes the job record in `providers.db`
2. `_run_extract_job` sets `running` with a heartbeat and calls `execute_extraction` (`G/api/extract.py:61`, `G/services/extraction.py:97`) · reads the pipeline cache
3. `PipelineOrchestrator.execute`: `gather_context` reads GitHub and the package registries; the rule-based agents run per entity kind (`G/pipeline/orchestrator.py:342`, `:693`)
4. Stage chains (`run_pipeline`): reconcile; ROR resolvers → ROR; `refine_with_llm` → the model and, through `SourcesClient.operation`, the Sources service (Infoscience acronyms, Zenodo communities); then output and payload chains: `assemble_output`, disciplines and concepts (Sources `category-ancestors`, `epfl-concepts`), `build_jsonld_output`, canonical projection, SHACL gate, extraction run · the Sources service reads its snapshots
5. The pipeline result is cached, the job is `completed`; a fresh result schedules `ensure-indexed` on the Sources service (`G/api/extract.py:290`) · writes `providers.db`
6. The CLI polls `GET /v2/jobs/{id}` and writes the JSON-LD · writes `<owner__repo>.json`

Result: a `V2ExtractResponse` whose `output` is a JSON-LD document; the same request is served from the cache next time.

### Index a source

Trigger: `POST /v2/indices/github_repos/ingest` with a list of `owner/name` (bearer API token); GME's `ensure-indexed` does the same for one item.

1. `github_ingest_post` stores a pending job and schedules the runner (`S/service/api.py:460`) · writes the job record
2. `run_github_repos_ingest_job` takes the index's writer lock and sets `running` (`S/service/indices/github_repos.py:87`)
3. Per repository: `ingest_single_repo` → `GitHubClient` → GitHub REST → `upsert_repo` (`S/index/github_repos/ingest/repos.py:93`) · writes `repos`
4. `run_embed_step` → `embed_repos`: chunks → `RCPEmbeddingClient` → Qdrant upsert first, then `upsert_chunk` (`S/service/indices/_embed_step.py:125`, `S/index/github_repos/embed/pipeline.py:225`) · writes the collection, then `chunks`
5. Checkpoint, then `publish_snapshot` writes `github_repos.ro.duckdb` atomically (`S/index/_snapshot.py:69`) · writes the snapshot the Hub browses; then the job is `completed` with a summary; `GET /v2/indices/jobs/{id}` returns it (`S/service/api.py:1854`)

Result: the repositories are rows, points and a fresh snapshot. A failed embed is recorded in the summary and does not fail the job.

### Browse the catalog and open an entity

Trigger: a researcher opens `/hub`, filters, and clicks a repository.

1. `api_catalog` → `catalog.browse` (`routes/hub.py:606`, `knowledge/catalog.py:391`) · reads DuckDB snapshots; with a graph facet, a paged SPARQL query first (`knowledge/facets.py:416`)
2. `hub_entity` returns the page skeleton (`routes/hub.py:807`)
3. The page opens the SSE stream; `resolve_stream` pins the graph scope and calls `registry.resolve` (`routes/hub.py:848`, `knowledge/registry.py:73`)
4. `build_entity`: SPARQL facts about the IRI, Neo4j neighbours, identity reconciliation, vector look-up (`knowledge/resolvers/base.py:1259`) · reads `oxigraph`, `neo4j`, `qdrant`
5. Lazy panels load: activity from OpenSearch, CHAOSS, backlinks and related from Qdrant, presence
6. A miss is recorded in `hub_wanted` (`knowledge/wanted.py`) · writes `hub_wanted`

Result: an entity page assembled from every store, limited to the graphs the reader's token allows.

### Compute CHAOSS metrics

Trigger: `GET /api/v1/metrics/chaoss/repositories/github.com/{owner}/{repo}/metrics?window=90`, or a project's metrics.

1. `_clamp_window` snaps the window; the slug is validated (`chaoss/routes.py:241`, `:628`)
2. Each `MetricSpec` in `REGISTRY` runs its compute; `MetricSpec.__post_init__` wraps every compute in `track_failures` (`chaoss/metrics/__init__.py:172`, `model.py:177`)
3. A compute queries its sources, for example contributors: Neo4j `CONTRIBUTES_TO`, SPARQL `pulse:hasContribution`, OpenSearch `author_uuid` cardinality (`chaoss/metrics/git_metrics.py:59`)
4. A failed backend marks the result unavailable (`model.py:89`); traces record every query sent (`traces.py`)
5. For a project: `_compute_project_cached` runs every repository and `rollup.aggregate` applies each metric's rule (`chaoss/routes.py:935`, `rollup.py:259`) · reads `projects.json` · writes the snapshot cache (pickle files under the Hub data directory)

Result: a list of metric results with values, traces and recipes; unavailable repositories are excluded from roll-ups and counted.

### Apply GrimoireLab projects

Trigger: the operator builds a selection on the Projects page and presses Apply.

1. `POST /api/projects/build-from-filters` builds SPARQL from facets and runs it (`routes/projects.py:379`) · reads `schema:SoftwareSourceCode`
2. `build_projects_json` wraps the repository list (`utils/grimoire/applier_client.py:287`)
3. `post_to_applier` sends `POST /apply` with the bearer token (`applier_client.py:394`)
4. The applier derives `github:issue`, `github:pull`, `github:repo` from `git` and writes `projects.json` atomically (`grimoirelab/applier/main.py:68`, `:162`) · writes `projects.json`
5. The applier restarts mordred (`main.py:170`)
6. mordred collects, reconciles identities and enriches into OpenSearch (`setup.cfg.template:41`) · writes the raw and enriched indices

Result: activity for the new repositories appears in OpenSearch, and with it the issue and pull-request metrics.

## Deployment

One environment is described by the files: a single Docker host running the compose project (`docker-compose.yml`, `docker-compose.cli.yml`, `docker-compose.grimoirelab.yml`), configured by `infra/.env`. Profiles select services (`crawler`, `extractor`, `sparql`, `hub`, `edge`, `orchestration`). An edge proxy (Caddy) terminates TLS and forwards to the Hub, with `/sparql/*` going to the SPARQL proxy, which delegates read authorisation to the Hub and fronts Oxigraph. The Hub and the CLI share one image (`tools/images/Dockerfile-open-pulse`); both mount the Docker socket. All state is under `data/`, one directory per service. Host scripts (`backup.sh`, `chaoss_warm.sh`, `refresh_duckdb_ro_snapshots.sh`) are meant for cron. Images are published to GHCR by CI.

**The Sources service is not yet in this repository's stack file.** `infra/open-pulse-stack/docker-compose.yml` declares no sources service: its `git-metadata-extractor` service still mounts the index directory (`:268`) and depends on `gme-qdrant` (`:175`), and `scripts/gme-reindex/gme-reindex.sh:85` runs an index module inside the GME container that the pinned GME no longer has. The service is declared by GME's compose file (`src/git-metadata-extractor/tools/deploy/docker-compose.yml:61`, `gme-sources`, with `SOURCES_API_URL` at `:37`) and by its own (`src/open-pulse-sources/tools/deploy/docker-compose.yml:24`, `ops-sources`). The deployment view draws it as those files declare it and says so. The stack file also mounts no volume for the crawler's `OPC_DATA_DIR`, so crawl job files live in the container. WebKit dashboards are hosted outside the node, on a static site host (`src/open-pulse-webkit/README.md:213`).

## Not covered

- The gimie-api sidecar and the ontology repository; the WebKit's skills and wizard beyond the client they generate; the crawler's REST and v2 crawl paths and the extractor's `llm` runtime beyond a mention.
- The legacy Streamlit UI (`gui/grimoire_streamlit.py`) and `utils/grimoire/sparql_config.py`, a placeholder that queries nothing.
- The placeholder `grimoirelab-db` / `grimoirelab-worker` services, Portainer, the standalone recipes under `infra/services/`, and the legacy intake cron job.
- The landing page (`docs/`), the documentation site (`docs-site/`), the node registry (`nodes/`) and the release workflows.
- The canvas page and the top-N leaderboards (`knowledge/stats.py`) beyond a mention.

### Where the code differs from `AGENTS.md`

- One quest-wide `retry` applies to every step (`pipeline/runner.py:181`); steps have no retry policy of their own.
- `metadata_extractor.max_workers` defaults to 6 (`pipeline/config.py:166`), while the guide says to keep it at 1.
- `GET /api/v1/metrics/chaoss` returns the metric catalogue; values come from the `repositories/…/metrics` and `projects/…/metrics` endpoints (`chaoss/routes.py:602`, `:628`).
- `/` shows the operator overview to admins and redirects readers to `/hub` (`gui/hub/main.py:268`).
- CHAOSS metrics also read the `github_repos` DuckDB index and README cards (`chaoss/metrics/backends.py:404`, `:459`), not only Neo4j, SPARQL and OpenSearch.
- The CLI keeps a `v1_gimie` extraction mode calling a v1 route (`services/metadata_extractor.py:91`) that the pinned GME no longer serves; the default mode is v2.
