# Project brief: Open Pulse

Generated 2026-12-15 from `develop` at `000a6f2`. Audience: a new developer joining the project. Scope: the whole platform as one node runs it (this repository's package and compose stack, plus the ecosystem services the stack deploys); the legacy Streamlit UI, the placeholder `grimoirelab-db` / `grimoirelab-worker` pair and the standalone recipes under `infra/services/` are out.

## Summary

Open Pulse monitors open-source and open-science ecosystems. Starting from a list of seed repositories, a *quest* crawls the repositories, people and organisations around them, loads that network into a property graph (Neo4j), asks a metadata extractor for structured metadata about each repository, and loads the result as RDF into a SPARQL store (Oxigraph). The same repositories are handed to GrimoireLab, which collects their git, issue and pull-request activity into OpenSearch. On top of these stores the Hub, a FastAPI web application, serves a catalog, entity pages, CHAOSS community-health metrics, query consoles, an assistant and an MCP endpoint, and lets an operator run quests and control the stack. It exists so that research institutions can see and compare the software, data and people in their ecosystem from one self-hosted node.

## Assumptions and open questions

- Audience, flows, wireframes and public-safe output were chosen by the user; the summary and container list below were shown for correction before any page was generated.
- The crawler and the metadata extractor (GME) are separate repositories of the same ecosystem (`AGENTS.md` §1, §12). They are modelled as containers of Open Pulse, known from their API and the compose file only; their insides were not read.
- GrimoireLab (mordred, SortingHat and their MariaDB and Valkey) is third-party software the node runs itself: one external system, opaque. The OpenSearch indices it fills are modelled as a store of Open Pulse, because the stack creates, tunes and reads them.
- Inferred: the crawler has no in-stack dependency (no env var points at another service).
- Where code and `AGENTS.md` disagree, the code wins (see "Where the code differs" under Not covered).

## Vocabulary

| Term | Meaning |
| --- | --- |
| Quest | A YAML file describing one pipeline run: seeds, steps, services (`config/quest.example.yml`) |
| Step | One stage of a quest; seven exist, each can be disabled (`pipeline/runner.py` `STEP_REGISTRY`) |
| Checkpoint | `.quest-checkpoints/<quest>.json`: which steps finished, with a hash of each step's config |
| Hub | The FastAPI web application and API (`src/open_pulse/gui/hub/`) |
| GME | git-metadata-extractor: the service that returns JSON-LD metadata for a repository |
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
| `github` | GitHub | Source of everything crawled: repositories, people, organisations, push activity | out | GitHub | ownership | `commands/activity.py:39`; compose `CRAWLER_GITHUB_TOKEN`, `EXTRACTOR_GITHUB_TOKEN` |
| `llm` | LLM API | OpenAI-compatible chat completions for the assistant and entity narratives; also used by GME | out | provider chosen by the node | ownership | `gui/hub/routes/ai.py:702`; `gui/hub/config.py:271` |
| `grimoirelab` | GrimoireLab | Self-hosted: mordred reads `projects.json`, collects git and GitHub activity and writes the activity indices; SortingHat reconciles identities | it reads our file and writes our indices | CHAOSS / Bitergia | ownership | `docker-compose.grimoirelab.yml:198` (image `grimoirelab/grimoirelab`), `grimoirelab/config/setup.cfg.template` |
| `registries` | Scholarly registries and source platforms | Label and identifier look-ups for facets (Wikidata, Crossref, DataCite, ORCID); sources GME indexes (Hugging Face, Zenodo, OpenAlex, Infoscience, ROR, GitLab) | out | their operators | ownership | `gui/hub/knowledge/facets.py:151`, `:217`, `:224`, `:239`; `scripts/gme-reindex/gme-reindex.sh:59` |
| `mcp-client` | MCP client | An AI agent that calls the Hub's tools with a hub credential | in | the user of the agent | ownership | `gui/hub/mcp_server.py:205` `McpEndpoint` |

## Containers (C4 level 2)

Paths are under `src/open_pulse/` unless they start with `infra/`; compose files are under `infra/open-pulse-stack/`.

| id | Name | Kind | Runtime | Technology | Responsibility | Test | Evidence |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `hub` | Hub | app | process | Python 3.13, FastAPI, Jinja2, Alpine.js | Web UI and API: catalog, entity pages, CHAOSS metrics, consoles, assistant, MCP, quest and stack control | runs-separately | `docker-compose.yml:446`, `gui/hub/main.py:69` |
| `cli` | Open Pulse CLI | app | process | Python, Typer | Runs quests step by step with checkpoints; wraps `docker compose`; health checks; activity sync | runs-separately | `docker-compose.cli.yml:11`, `cli.py:11` |
| `crawler` | Crawler API | service | process | `open-pulse-crawler` image | Crawls from seeds over GitHub and returns the graph of repositories, users and organisations | runs-separately | `docker-compose.yml:104`, `services/crawler.py:81` |
| `gme` | Metadata extractor (GME) | service | process | `git-metadata-extractor` image | Extracts JSON-LD metadata per repository; builds and searches the source indices | runs-separately | `docker-compose.yml:165`, `services/metadata_extractor.py:144` |
| `applier` | Projects applier | service | process | Python 3.12, FastAPI | Writes `projects.json` atomically, derives the GitHub backends, restarts mordred | runs-separately | `docker-compose.grimoirelab.yml:338`, `infra/open-pulse-stack/grimoirelab/applier/main.py:146` |
| `neo4j` | Neo4j graph | db | schema | Neo4j (APOC) | Property graph of repositories, users, organisations and their relations | holds-data | `docker-compose.yml:11`, `services/neo4j.py:84` |
| `oxigraph` | Oxigraph RDF store | db | schema | Oxigraph (SPARQL 1.1) | Extracted metadata as RDF: one named graph per run, plus the published default graph | holds-data | `docker-compose.yml:382`, `services/sparql_store.py:141` |
| `opensearch` | Activity indices | db | index | OpenSearch 3 | GrimoireLab raw and enriched indices for git, issues, pull requests and repositories | holds-data | `docker-compose.grimoirelab.yml:66`, `setup.cfg.template:47` |
| `qdrant` | Vector index | db | index | Qdrant | One collection per source (GitHub repositories, Hugging Face, Zenodo, …) for look-up, related and backlinks | holds-data | `docker-compose.yml:330`, `gui/hub/knowledge/qdrant.py:177` |
| `index-files` | Source index files | storage | directory | DuckDB files under `data/index/` | Tabular source indices built by GME; the Hub browses read-only snapshots for the catalog | holds-data | `docker-compose.yml:268`, `gui/hub/knowledge/duckdb_browser.py:80` |
| `hub-db` | Hub database | db | schema | SQLite `app.db` | Reader tokens and their access log, saved queries and history, metrics history, wanted entities | holds-data | `gui/hub/appdb.py:53`, `gui/hub/tokens.py:50` |
| `quest-files` | Quest workspace | storage | directory | JSON, YAML, logs, zip | Quest configs, checkpoints, crawl graph, per-repository JSON-LD, run logs, archives | holds-data | `pipeline/runner.py:236`, `gui/hub/routes/pipeline.py:116` |
| `projects-conf` | GrimoireLab configuration | storage | directory | `projects.json`, `setup.cfg` | The project list mordred reads; also the Hub's definition of CHAOSS projects | holds-data | `docker-compose.grimoirelab.yml:354`, `gui/hub/chaoss/projects.py:35` |

Not containers (deployment or tooling): the edge proxy and the SPARQL proxy (Caddy, forwarding and auth delegation), Selenium and the `gimie-api` sidecar (helpers of GME), `mordred-maintenance`, the one-shot `prepare-grimoire-config` and `prepare-opensearch`, Portainer, and GrimoireLab's own MariaDB, Valkey, nginx and OpenSearch Dashboards (inside the external system).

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

## Relationships

| From | To | What is carried | Protocol | Evidence |
| --- | --- | --- | --- | --- |
| operator, researcher, visitor | hub | opens pages, calls the API | HTTPS | `infra/services/edge-proxy/Caddyfile:62` |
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
| hub (assistant, ops) | gme | searches indices, submits extractions | JSON/HTTP | `routes/extractor.py:53` |
| hub (assistant, ops) | crawler | submits and manages crawls | JSON/HTTP | `routes/crawler.py:133` |
| hub (knowledge) | registries | looks up labels and identifiers | JSON/HTTPS | `knowledge/facets.py:151` |
| cli (steps) | crawler | submits a crawl, polls it, fetches the graph | GraphQL/HTTP | `services/crawler.py:81` |
| cli (steps) | neo4j | merges nodes and relations | Bolt | `services/neo4j.py:84` |
| cli (steps) | gme | submits an extraction, polls the job | JSON/HTTP | `services/metadata_extractor.py:282` |
| cli (steps) | oxigraph | loads N-Triples, publishes to the default graph | Graph Store / SPARQL Update | `services/sparql_store.py:141`, `:198` |
| cli (steps) | applier | posts `projects.json` | JSON/HTTP, bearer | `pipeline/apply_grimoire_projects.py:120` |
| cli (steps, orchestrator) | quest-files | reads and writes artefacts and checkpoints | file | `orchestrator.py:115` |
| cli (commands) | github | polls push activity | JSON/HTTPS | `commands/activity.py:121` |
| crawler | github | reads repositories, users, organisations | HTTPS | `docker-compose.yml:129` |
| gme | github, llm, registries | reads repositories; calls a model; ingests sources | HTTPS | `docker-compose.yml:192`, `:214` |
| gme | qdrant, index-files | writes collections and DuckDB indices | HTTP, file | `docker-compose.yml:258`, `scripts/gme-reindex/gme-reindex.sh:40` |
| applier | projects-conf | writes `projects.json` | file | `grimoirelab/applier/main.py:162` |
| applier | grimoirelab | restarts mordred | Docker CLI over the socket | `grimoirelab/applier/main.py:170` |
| grimoirelab | projects-conf | reads `projects.json` and `setup.cfg` | file | `setup.cfg.template:12` |
| grimoirelab | github | clones repositories, reads issues and pull requests | git, HTTPS | `setup.cfg.template:54` |
| grimoirelab | opensearch | writes raw and enriched indices | HTTPS | `setup.cfg.template:14` |

## Data model

A crawl produces a graph of `Repo`, `User` and `Org` nodes with typed relations. The extractor produces one JSON-LD document per repository, loaded as RDF. GrimoireLab produces one document per commit, issue and pull request. The Hub keeps its own small relational state.

### Schemas

| id | Name | Kind | Lives in | Defined in | Evidence |
| --- | --- | --- | --- | --- | --- |
| `graph` | Crawl graph | document (property graph) | `neo4j` | `services/neo4j.py` | `:430`, `:449`, `:468`, relation types `:11` |
| `rdf` | Metadata graph | ontology | `oxigraph` | Open Pulse ontology and GME namespace, as queried by the Hub | `gui/hub/chaoss/metrics/graph_metrics.py:73`, `knowledge/facets.py:61` |
| `activity` | Activity indices | document | `opensearch` | `grimoirelab/config/setup.cfg.template` | `:47`, `:78`, `:92`, `:101` |
| `appdb` | Hub database | relational | `hub-db` | `tokens.py`, `routes/databases.py`, `routes/stats.py`, `deprecation.py`, `knowledge/wanted.py` | `tokens.py:50`, `routes/databases.py:114` |
| `quest` | Quest files | json-schema | `quest-files` | `pipeline/config.py`, `orchestrator.py`, `pipeline/_common.py` | `config.py:328`, `orchestrator.py:129` |
| `projects` | projects.json | document | `projects-conf` | `utils/grimoire/applier_client.py`, `grimoirelab/applier/main.py` | `applier_client.py:287`, `main.py:68` |
| `vectors` | Source collections | document | `qdrant` | GME; names as the Hub reads them | `knowledge/resolvers/github.py:22` |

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

### Identifiers across stores

- A repository is its canonical URL `https://github.com/owner/repo` in Neo4j (`Repo.full_name`, `services/neo4j.py:204`) and as an IRI in Oxigraph, the `origin` field in OpenSearch (with or without `.git`: `chaoss/metrics/backends.py:173`), `owner__repo.json` in the quest workspace, and a `git` URL in `projects.json`.
- A named graph IRI `{base}/{YYYY-MM}/{runtime}` is written by `sparql_upload`, listed by the Hub, and stored in a reader token's `scope_json`.
- `query_history.token_id` and `token_access.token_id` are `reader_tokens.id`.
- A quest's `name` names its checkpoint file; a run's `run_id` names its log and pid files under `data/hub/runs/`.

## State machines

- **Quest checkpoint** (`orchestrator.py:34`): `in_progress` → `in_progress` (after each step) → `complete`; `in_progress` → `failed` (a step raised; `failed_task` set); `failed` → `in_progress` on `--resume`.
- **Hub run status** (`routes/pipeline.py:298`), derived from the log, not stored: `pending` → `running` → `completed` | `failed` (a failed step, or a log silent for more than 300 s). Each step: `pending` → `running` → `done` | `skipped` | `failed`.
- **Crawl job** (crawler API, as polled by `services/crawler.py:128`): running → `completed` | `failed` | `cancelled`.
- **Metric result** (`chaoss/metrics/model.py:89`): computed, or *unavailable* when a backend failed.

## Key flows

### Run a quest

Trigger: the operator starts a quest, from the Hub's Quests page or with `open-pulse quest start --config <yaml>`.

1. Hub `run_quest` execs `open-pulse quest start` in the CLI container (`gui/hub/routes/pipeline.py:579`); a detached run gets a log and a pid file · writes run log, pid file
2. `run_pipeline` validates the YAML and builds the tasks (`pipeline/runner.py:212`) · reads quest config
3. `run_sequential` writes the checkpoint `in_progress` (`orchestrator.py:186`) · writes checkpoint
4. `crawler` step: `submit_crawl` → poll → `get_graph` (`services/crawler.py:81`) · writes `crawler-graph.json`
5. `neo4j_upload` step: `Neo4jService.upload` merges nodes and relations (`services/neo4j.py:84`) · reads `crawler-graph.json` · writes `Repo`, `User`, `Org`
6. `metadata_extractor` step: one extraction per repository, `POST /v2/extract` then poll (`services/metadata_extractor.py:282`) · writes `<owner__repo>.json`, failed-items file
7. `sparql_upload` step: JSON-LD → N-Triples → `POST /store?graph=` then, when publishing, `ADD <g> TO DEFAULT` (`services/sparql_store.py:141`, `:198`) · writes the named graph
8. `apply_grimoire_projects` step: `build_owner_grouped_projects` groups repositories by owner from Neo4j and posts to the applier (`pipeline/apply_grimoire_projects.py:120`, `utils/grimoire/applier_client.py:330`) · reads `Repo.owner`, `Repo.full_name`
9. `archive_outputs` step zips the JSON-LD directory (`pipeline/archive_outputs.py:83`) · writes archive
10. The Hub derives step and run status from the log (`routes/pipeline.py:268`) · reads run log

Result: the checkpoint is `complete`; the graph, the RDF and `projects.json` are updated. A step fails when more than `max_failure_ratio` of its items fail; `--resume` skips steps whose config hash is unchanged and retries failed items.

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

## Not covered

- The insides of the crawler, GME, gimie-api and the ontology (separate repositories, submodules not read).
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
