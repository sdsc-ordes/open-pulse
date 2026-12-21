# AGENTS.md

Working guide for AI agents and contributors. Read this before changing
anything: it says what the project is, where things live, how the running
stack is wired, and the rules and pitfalls that are not visible from the code.

- **Installing or operating a node?** Follow [`INSTALL.md`](INSTALL.md) and
  `docs/development/operations/deployment.md`. This file is about *working on*
  the repository.
- **Keep this file current.** If you change the layout, the CLI, the compose
  services, the pipeline steps or the release flow, update the matching section
  in the same pull request.

## 1. What Open Pulse is

Open Pulse monitors open-source ecosystems. It crawls repositories and related
research artefacts, extracts structured metadata, stores the result as RDF,
and serves metrics and search on top.

```text
 seeds ──► crawler ──► crawl graph ───────────────┐  (urn:pulse:graph:crawl)
              │                                    ▼
              └──► metadata extractor (GME) ──► Oxigraph (RDF, named graphs)
                                                    │
                       GrimoireLab (mordred) ◄──────┘  projects.json built from SPARQL
                              │
                              ▼
                         OpenSearch (git / issues / pulls activity)

 Hub (FastAPI) ── reads Oxigraph + OpenSearch ──► catalog, entity pages,
                                                   CHAOSS metrics, consoles, API
```

This repository holds the orchestration layer: one Python package
(`open-pulse-science`, imported as `open_pulse`) providing the CLI, the quest
pipeline and the Hub, plus the Docker Compose stack that runs every service.
The crawler, the extractor, the ontology and the web kit are separate
repositories, vendored as optional submodules (section 12).

## 2. Ground rules

1. **Never commit to `main` or `develop` directly.** Branch, open a pull
   request against `develop`, and let CI pass. `main` only receives
   `develop` through a release pull request.
2. **Check a pull request's base before merging it**
   (`gh pr view <n> --json baseRefName`). `gh pr edit --base` fails on this
   repository; retarget with
   `gh api -X PATCH repos/sdsc-ordes/open-pulse/pulls/<n> -f base=develop`.
3. **Semantic commits** (`feat:`, `fix:`, `chore:`, `docs:`, `ci:`,
   `refactor:`, optional scope). release-please derives the version and the
   changelog from them. No AI attribution trailers.
4. **Run the checks before pushing** (section 9). CI is green; keep it green.
5. **The stack on a node is live.** Recreating a container, editing a
   bind-mounted config or running a quest has real effects. Touch only the
   service you mean to (`up -d --no-deps <service>`), and never run
   `docker compose down` or `--remove-orphans` casually.
6. **Never print or commit secrets.** They live in `infra/.env` and in rendered
   configs under `data/`. Redact when showing config.
7. **Documentation carries no node-specific numbers.** Describe the stores and
   give the query that counts; do not paste counts from one deployment.
8. **Other agents may be working in parallel** (separate git worktrees, other
   branches). Do not stash, reset or clean files you did not create.

## 3. Repository map

```text
open-pulse/
  AGENTS.md  INSTALL.md  README.md  CONTRIBUTING.md  SECURITY.md  CHANGELOG.md
  pyproject.toml  uv.lock          # package metadata (hatchling) + locked deps
  justfile                          # pre-commit helpers, regen-grimoire-config
  release-please-config.json  .release-please-manifest.json
  .pre-commit-config.yaml  .markdownlint.jsonc  .yamllint  .gitleaks.toml
  .agents/skills/                   # task playbooks for agents (quests, crawling,
                                    #   GME, crawl graph upload, GrimoireLab, deploying)

  src/
    open_pulse/                     # THE package (the only thing that ships)
      cli.py                        # Typer entry point
      orchestrator.py  tasks.py     # sequential runner, checkpoints
      commands/                     # CLI groups: deploy, quest, services,
                                    #   gui, activity, health
      pipeline/                     # quest steps + runner + pydantic config
                                    #   (_common.py: helpers shared by steps)
      services/                     # clients: crawler, extractor, sparql_store,
                                    #   crawl_rdf (crawl graph), health probes, container
      utils/grimoire/               # sparql_config.py (SPARQL → projects.json),
                                    #   applier_client.py (shared by CLI + hub)
      gui/
        grimoire_streamlit.py       # legacy Streamlit UI
        hub/                        # FastAPI Hub (section 7)
          main.py auth.py tokens.py config.py docker_client.py queries.py
          appdb.py                  # the one opener for the hub's SQLite app.db
          mcp_server.py             # MCP endpoint (/mcp), reuses routes/ai_tools
          routes/                   # JSON APIs + page handlers
          chaoss/                   # CHAOSS: metrics/ (package), rollup.py,
                                    #   projects.py, routes.py
          knowledge/                # catalog, entities, facets, resolvers/
          templates/  static/       # Jinja2 + Alpine.js, no build step
    open-pulse-crawler/ …           # git submodules (section 12), optional

  tests/                            # pytest suite
  config/                           # quest YAMLs (quest.example.yml, …)
  nodes/                            # hosted-node definitions → docs/landing/data/nodes.json
  scripts/
    op                              # host wrapper: docker exec into open-pulse-cli
    build-nodes.mjs  chaoss_warm.sh  fix-data-perms.sh  extractor-test.sh
    migrate_neo4j_to_crawl_graph.py  refresh_duckdb_ro_snapshots.sh
    backup.sh                       # encrypted online backup of Oxigraph, hub DB, configs

  infra/
    .env.example                    # deployment env template → infra/.env
    open-pulse-stack/               # the compose stack (section 5)
      docker-compose.yml            # main stack
      docker-compose.cli.yml        # open-pulse-cli overlay
      docker-compose.grimoirelab.yml# GrimoireLab overlay
      grimoirelab/                  # applier/, config/, scripts/, python-scripts/
                                    #   scripts/tune_opensearch.sh: replicas, audit
                                    #   config and audit-index retention
      scripts/gme-reindex/          # rebuild the extractor's RAG indices
    services/                       # configs mounted by the stack + standalone recipes
      edge-proxy/Caddyfile          # TLS edge for the node's public hostname
      sparql-proxy/                 # Caddy in front of Oxigraph (+ projects-ui)
      neo4j/ oxigraph/ portainer/   # standalone compose recipes (neo4j/: legacy
                                    #   baseline only, not part of the stack)

  tools/images/Dockerfile-open-pulse  # the single image: CLI + Hub
  .devcontainer/                    # devcontainer (Python 3.13 + uv)
  docs/                             # the website, see docs/README.md
    landing/                        # static landing page + env-wizard, node-builder → /
    general/                        # general documentation (Markdown) → /docs/general/
    development/                    # development documentation (Markdown) → /docs/development/
    site/                           # Docusaurus setup: config, sidebars, theme
    internal/                       # design notes, not published
  .github/workflows/                # CI, publishing, releases (section 10)
  data/                             # runtime data, bind-mounted, gitignored
  dev/                              # local planning notes, gitignored
```

## 4. The package

- **Name:** `open-pulse-science` on PyPI, `open_pulse` in Python, `open-pulse`
  as console script (`open_pulse.cli:main`).
- **Python:** `>=3.11`; CI tests 3.11, 3.12 and 3.13; the image runs 3.13.
- **Extras:** `hub` (FastAPI, uvicorn, Jinja2, docker, duckdb) and
  `grimoire-ui` (Streamlit). The test suite imports the Hub, so tests need
  `--extra hub`.
- **Dependency groups:** `dev` (pre-commit, ruff), `test` (pytest).
- **Only `src/open_pulse` is packaged** (wheel target) and copied into the
  image. Anything else under `src/` is a submodule and is excluded from the
  sdist.

### CLI

| Command | What it does |
| --- | --- |
| `open-pulse deploy up` / `down` / `ps` | Docker Compose orchestration. Profiles via `--profile` (interactive picker if none). `--with-cli` and `--with-grimoire` add the overlays; `down --volumes` also removes volumes. |
| `open-pulse quest start --config <yaml> [--resume]` | Run the quest pipeline with checkpoints in `.quest-checkpoints/`. |
| `open-pulse quest run-step <step> --config <yaml>` | Run one step, no checkpoint. |
| `open-pulse quest list-steps` | List the steps. |
| `open-pulse services grimoire apply` | SPARQL → `projects.json` → POST to the applier sidecar, which writes it and restarts mordred. |
| `open-pulse gui hub serve` | Run the Hub (`--host`, `--port`, `--reload`). |
| `open-pulse gui grimoire` | Legacy Streamlit UI. |
| `open-pulse activity sync` | Poll GitHub push activity into weekly JSONL. |
| `open-pulse health` | Docker reachability, container status, endpoint probes. |

`scripts/op <args>` runs the same CLI inside the `open-pulse-cli` container
from the host (and survives git-bash path mangling on Windows).

**Compose identity** (`commands/deploy.py`, `_compose_base_cmd`):
`--project-directory` is `infra/open-pulse-stack/`, the same as raw
`docker compose -f …`, so relative bind mounts resolve identically. The project
name is `$OPEN_PULSE_COMPOSE_PROJECT` if set, else whichever of
`open-pulse-stack` / `open-pulse` already owns containers, else `open-pulse`.
A relative or unset `OPEN_PULSE_DATA_DIR` / `GRIMOIRE_DATA_DIR` is anchored to
the repo root. Project root resolution: `$OPEN_PULSE_PROJECT_ROOT`, then
`$OPEN_PULSE_HOST_PATH`, then `cwd` and ancestors, then `__file__` ancestors.

## 5. The stack

Three compose files under `infra/open-pulse-stack/`, all image-only (nothing is
built by compose). Compose reads **only** `infra/.env` (seeded from
`infra/.env.example`). The repo-root `.env` is for running the CLI against
external infrastructure and is not a compose input.

```bash
C="docker compose -f infra/open-pulse-stack/docker-compose.yml \
   -f infra/open-pulse-stack/docker-compose.cli.yml \
   -f infra/open-pulse-stack/docker-compose.grimoirelab.yml \
   --env-file infra/.env -p open-pulse-stack"
$C ps
$C up -d --no-deps <service>     # recreate exactly one service
```

Use the project name the node already runs under (`docker inspect` a container
and read the `com.docker.compose.project` label).

### Main stack (`docker-compose.yml`)

| Service | Profile | Container | Role |
| --- | --- | --- | --- |
| `crawler` | `crawler` | `open-pulse-crawler` | Crawler API. |
| `git-metadata-extractor` | `extractor` | `git-metadata-extractor` | GME: metadata extraction API. |
| `gme-gimie-api` | `extractor` | `gme-gimie-api` | gimie sidecar used by GME. |
| `gme-qdrant` | `extractor` | `gme-qdrant` | Vector store for GME's indices. |
| `selenium` | `extractor` | `open-pulse-selenium` | Headless browser for GME. |
| `oxigraph` | `sparql` | `oxigraph-open-pulse` | RDF store. |
| `sparql-proxy` | `sparql` | `sparql-proxy-open-pulse` | Caddy in front of Oxigraph; auth. |
| `hub` | `hub` | `open-pulse-hub` | The Hub. |
| `edge-proxy` | `edge` | `openpulse-edge-proxy` | Public TLS edge (Caddy, Let's Encrypt). |
| `portainer` | `orchestration` | `portainer` | Optional container UI. |
| `grimoirelab-db`, `grimoirelab-worker` | `grimoirelab` | same | Lightweight placeholder pair, not the real GrimoireLab. |

### CLI overlay (`docker-compose.cli.yml`)

`open-pulse-cli` is the same image as the Hub, idling with `sleep infinity`.
The repo is bind-mounted at the **same absolute path** as on the host
(`OPEN_PULSE_HOST_PATH`) and the Docker socket is mounted, so nested
`docker compose` calls resolve binds identically. It sets
`OPEN_PULSE_RUNNING_IN_CLI_CONTAINER=1`, which makes `deploy` include this
overlay automatically.

### GrimoireLab overlay (`docker-compose.grimoirelab.yml`)

`mariadb`, `valkey` (SortingHat's database and job queue), `opensearch-node1`,
`opensearch-dashboards`, `sortinghat`, `sortinghat_worker`, `nginx`,
`mordred` (`open-pulse-mordred`), `mordred-maintenance`, `projects-applier`,
and two one-shot helpers (`prepare-grimoire-config`, `prepare-opensearch`).

- **mordred** loops forever and its memory grows; it is expected to be
  OOM-killed and restarted (`restart: unless-stopped`).
  **mordred-maintenance** stops it daily at `MORDRED_RESTART_AT` (UTC), rotates
  `all.log`, and starts it again.
- **projects-applier** is a small FastAPI sidecar that writes `projects.json`
  and runs `docker restart open-pulse-mordred`. The container name is pinned
  for that reason.
- **`setup.cfg`** is rendered from `grimoirelab/config/setup.cfg.template` into
  `data/grimoirelab/projects-conf/`. Recreating with `--no-deps` skips the
  render; running `prepare-grimoire-config` overwrites the live file.
  sirmordred list values must stay on **one line** (it splits on commas and
  keeps newlines in the names).

### Runtime identity and data

- **Rootless.** `hub`, `open-pulse-cli` and `mordred-maintenance` run as
  `${HOST_UID}:${HOST_GID}` with `${DOCKER_GID}` added for the socket. Files
  they write stay host-owned. Database containers keep their own uids, so
  copying or chowning their data needs a throwaway container, not `sudo`.
- **All state is under `data/`** (`OPEN_PULSE_DATA_DIR`), one folder per
  service; GrimoireLab under `data/grimoirelab/` (`GRIMOIRE_DATA_DIR`).
- **Memory limits** are set per service through `*_MEM_LIMIT` variables in
  `infra/.env`.
- **Single-file bind mounts** (the Caddyfiles) are bound by inode. A
  `git checkout`/`pull` that rewrites the file leaves the container on the old
  inode: `caddy reload` reads stale content, so restart the container.

### Access and URLs

- The **edge proxy** terminates TLS for the node's hostname and forwards to the
  Hub. `/sparql/*` goes to the SPARQL proxy; `/docs/*` redirects to the public
  documentation site.
- The **SPARQL proxy** delegates read authorisation to the Hub
  (`forward_auth`), so one reader credential works for both. Writes
  (`/update`, `/store`) use the proxy's own admin user.
  `SPARQL_READ_AUTH_PATHS=__off__` opens reads. The gated paths must include
  `/store`: an unauthenticated `GET /store` returns the whole dataset.
- The Hub reaches the crawler and the extractor through its own path proxies
  (`/api/crawler/*`, `/api/extractor/*`).

## 6. The quest pipeline

A quest is a YAML file (`config/quest.example.yml`) validated by the pydantic
models in `pipeline/config.py` and run by `pipeline/runner.py`. Steps run in
this order; each can be disabled, and each has its own retry policy:

| Step | Module | Purpose |
| --- | --- | --- |
| `crawler` | `pipeline/crawler.py` | Crawl from the seeds. |
| `frontier_extend` | `pipeline/frontier_extend.py` | Extra crawl rounds from the frontier. |
| `crawl_graph_upload` | `pipeline/crawl_graph_upload.py` | Load the crawl output into the crawl graph in Oxigraph. |
| `metadata_extractor` | `pipeline/metadata_extractor.py` | Call GME per repository. |
| `sparql_upload` | `pipeline/sparql_upload.py` | Load the JSON-LD into the SPARQL store. |
| `citation_counts` | `pipeline/citation_counts.py` | Count, with OpenAlex, the works citing each repository's own paper (`pulse:describedBy`); one dated graph per day. Off by default. |
| `apply_grimoire_projects` | `pipeline/apply_grimoire_projects.py` | Push `projects.json` to the applier. |
| `archive_outputs` | `pipeline/archive_outputs.py` | Archive run artefacts. |

Things that are easy to get wrong:

- **Crawler endpoint:** use the GraphQL route (`POST /api/v1/crawl/graphql`),
  not the REST one.
- **Extractor concurrency:** keep `metadata_extractor.max_workers` at 1.
- **Named graphs:** uploads go to `{base}/{YYYY-MM}/{runtime}` (for example
  `…/2026-06/hybrid`). The config has `named_graph` / `auto_named_graph`;
  publishing copies a run graph to the default graph.
- **The crawl graph** is one named graph, `urn:pulse:graph:crawl`, that
  accumulates across runs; it is not copied into the default graph. A quest
  file that still says `neo4j_upload` is read as `crawl_graph_upload`, with a
  deprecation warning.
- **Dependents** only become nodes with at least two crawl rounds.
- **Artefacts** land in `.quest-artifacts/`, checkpoints in
  `.quest-checkpoints/`, logs in `logs/`.
- A missing quest config is an error, not a silent default.
- **Partial failures fail the step.** `metadata_extractor`, `sparql_upload`
  and `citation_counts` fail when more than `max_failure_ratio` of their items
  fail (default 0.05; `0` is strict), and `--resume` retries the failed items.
- **OpenAlex is metered.** `citation_counts` spends a daily budget per IP
  address (or per key, with `OPENALEX_API_KEY`). It writes to
  `{graph_base}/{YYYY-MM-DD}`, outside the default and canonical graphs, and
  counts only `pulse:describedBy`, never `schema:citation` (related work).

## 7. The Hub

FastAPI app in `src/open_pulse/gui/hub/`, served by the `hub` compose service
(container port 8000). Templates use Tailwind and Alpine.js from a CDN; there
is no front-end build.

**Auth** (`auth.py`, `tokens.py`): two roles.

- `admin` authenticates with `HUB_AUTH`; `reader` with `HUB_AUTH_READER` or
  with an admin-issued **reader token** (stored hashed in SQLite, optionally
  scoped to a list of named graphs).
- HTTP Basic on first request, then a cookie session.
- Mutating routes require `admin` (`require_writable`). `HUB_READONLY` disables
  writes for everyone; `HUB_PUBLIC_KNOWLEDGE` opens the knowledge pages and the
  read APIs without login.
- The Hub holds the Docker socket: `HUB_AUTH` is effectively a root credential
  on the host.

**Pages** (`main.py`): `/` and `/hub/…` (catalog, entity pages, sources,
collections), `/status`, `/services`, `/stack`, `/pipeline`, `/projects`,
`/databases`, `/agent`, `/logs`, `/users`, `/settings`, `/admin`, plus
`/healthz` and `/version`.

**MCP** (`mcp_server.py`): `/mcp` exposes the assistant tools to MCP clients.
It takes a hub credential as `Authorization: Bearer <token>`; readers get the
read tools, admins also get `extract_metadata` and `run_crawler`. Reference:
`docs/development/reference/mcp.md`.

**APIs:**

| Prefix | Module | Purpose |
| --- | --- | --- |
| `/api/hub/*` | `routes/hub.py` | Catalog, facets, entities, graphs. |
| `/api/v1/metrics/chaoss*` | `chaoss/routes.py` | CHAOSS metrics (section 8). |
| `/api/v1/system/*` | `routes/system.py` | Versioned system endpoints. |
| `/api/databases/*` | `routes/databases.py` | DuckDB / SPARQL / OpenSearch consoles, saved queries. |
| `/api/pipeline/*` | `routes/pipeline.py` | Run quests in the CLI container. |
| `/api/stack/*`, `/api/services/*` | `routes/stack.py`, `routes/services.py` | Compose and per-container control. |
| `/api/projects/*` | `routes/projects.py` | SPARQL → `projects.json` → applier. |
| `/api/crawler/*`, `/api/extractor/*` | `routes/crawler.py`, `routes/extractor.py` | Authenticated proxies to those services. |
| `/api/users/*`, `/api/admin/*` | `routes/users.py`, `routes/admin.py` | Reader tokens, activity log, admin tasks. |
| `/api/ai/*` | `routes/ai.py`, `routes/ai_tools.py` | Assistant endpoints and tools. |
| `/api/stats/*` | `routes/stats.py` | Aggregated counts and history. |

Unversioned routes that have a `/api/v1` successor are flagged by
`deprecation.py`; the mapping is in `docs/internal/reference/api-v1.md`.

**Knowledge layer** (`knowledge/`): `stores.py` holds the store clients,
`sparql.py` is the single SPARQL client (it applies a reader token's
named-graph scope; do not query the store around it), `crawl_graph.py` reads
the crawl graph (neighbours, profiles, community, top lists), `ttl_cache.py` is the
shared cache, `catalog.py`/`facets.py`/`entity.py` build the browsing views,
`identity.py` and `normalize.py` reconcile identifiers, and `resolvers/` has
one module per source (GitHub, GitLab, Hugging Face, Zenodo, Infoscience, ROR,
generic).

**State:** `data/hub/` (SQLite `app.db` for saved queries, tokens and history;
a DuckDB scratch file). The shared `data/` is mounted read-only at `/data`.

**Configuration:** every setting is an environment variable read in
`config.py` (`HUB_SPARQL_URL`, `HUB_OPENSEARCH_*`,
`HUB_QDRANT_*`, `HUB_APPLIER_URL`, `HUB_LLM_*`, `HUB_PUBLIC_HOST`,
`HUB_*_BROWSER_URL`, …). Importing the Hub without `HUB_AUTH` raises; tests set
it with a fixture.

## 8. Data model and metrics

- **Crawl graph:** the crawler's accounts, resources and their relations, in
  the named graph `urn:pulse:graph:crawl` and the crawl vocabulary
  (`https://open-pulse.epfl.ch/ontology/crawl#`, prefix `crawl:`), loaded by
  `services/crawl_rdf.py`. Classes `crawl:UserAccount`,
  `crawl:OrganizationAccount`, `crawl:Resource`, `crawl:CrawlRun`; edges such
  as `crawl:owns`, `crawl:contributesTo`, `crawl:forkOf`, `crawl:dependsOn`.
  Edges only accumulate; single values (name, owner handle, …) are replaced by
  each upload; `crawl:exploredAt` is never cleared by a later crawl. A scoped
  reader token sees it only when the graph is in its list. Count it with
  `SELECT ?t (COUNT(?s) AS ?n) WHERE { GRAPH <urn:pulse:graph:crawl> { ?s a ?t } } GROUP BY ?t`.
- **Oxigraph:** JSON-LD from GME converted to N-Triples client-side and loaded
  through `/store`. Endpoints used by the code: `/query`, `/update`, `/store`.
  The GME namespace is `https://openpulse.science/git-metadata-extractor#`
  (`gme:`); GME's underscore-prefixed internal fields surface as
  `gme-internal:<field>` triples.
- **OpenSearch:** GrimoireLab raw and enriched indices for `git`,
  `github:issue`, `github:pull` and `github:repo`. Pull-request and issue
  metrics need those backends in `projects.json`; the applier derives them
  from the `git` list.
- **CHAOSS metrics** (package `gui/hub/chaoss/metrics/`: `model`, `backends`,
  `traces`, `recipes`, and one module per source: `git_metrics`,
  `github_metrics`, `graph_metrics`, `index_metrics`): computed only from
  SPARQL (crawl graph and extractor graphs) and OpenSearch (no vector store). A backend failure is reported as
  *unavailable*, never as zero. Project roll-ups (`chaoss/rollup.py`) aggregate
  each metric by its declared rule. Every metric has a golden test; regenerate
  with `UPDATE_GOLDEN=1 python -m pytest tests/test_chaoss_metrics_golden.py`. Grouped as Community, Popularity
  and Quality. API: `GET /api/v1/metrics/chaoss` with `window` (days),
  `category`, `include=traces,recipes,series`, `refresh`; plus `/topics` and
  `/repos`. Reference: `docs/development/reference/chaoss-api.md`.
- **Citation counts:** `software_citations` reads the latest
  `pulse:CitationCount` from the dated citation graphs that `citation_counts`
  writes; it never calls OpenAlex. `academic_impact` is a different thing:
  papers written by the contributors.

## 9. Development workflow

### Branches

- `develop` is the integration branch and the default pull-request target.
  Dependabot targets it too.
- `main` is the released state. It receives `develop` through a release pull
  request merged with a **merge commit**; afterwards `develop` is
  fast-forwarded to `main` so the two do not drift.
- Feature branches are squash-merged into `develop` and deleted.

### Checks

```bash
uv sync --group dev --group test --extra hub
uv run pytest -q
uv run pre-commit run --all-files
```

Pre-commit runs trailing-whitespace, end-of-file, YAML/JSON checks, ruff and
ruff-format (scoped to `src/open_pulse/`), yamllint (line length 140),
markdownlint (not on the generated `CHANGELOG.md`) and gitleaks. CI adds
shellcheck over every tracked `*.sh`.

If the host has no `uv` or `pre-commit`, run them in a container:

```bash
docker run --rm -u "$(id -u):$(id -g)" -e HOME=/tmp -v "$PWD":"$PWD" -w "$PWD" \
  python:3.12 bash -c 'pip install -q --user pre-commit && ~/.local/bin/pre-commit run --all-files'
```

For tests, copy the tracked tree somewhere writable and
`pip install -e ".[hub]" pytest` there. Docs: `cd docs/site && pnpm install &&
pnpm build` (Node 24, pnpm 9); the build fails on broken links.

### Changing dependencies

- Python: edit `pyproject.toml`, then `uv lock` (or
  `uv lock --upgrade-package <name>`). The image build scans for CRITICAL
  vulnerabilities and fails on them.
- Image base and devcontainer: stay within the Python versions CI tests.
- Compose image pins for the data stores are **major upgrades of live data**;
  see section 11.

## 10. CI, images, documentation and releases

| Workflow | Trigger | Purpose |
| --- | --- | --- |
| `ci.yml` | PR, push | Pre-commit, shellcheck, pytest on 3.11–3.13 (path-scoped). |
| `docker-validate.yml` | PR, push | `docker compose config` for the stack files. |
| `docs-build.yml` | PR, push on docs paths | Docusaurus build and link check. |
| `docker-publish.yml` | PR, push to `main`/`develop` | Build the `open-pulse` image. |
| `applier-publish.yml` | PR, push to `main`/`develop` | Build the `open-pulse-applier` image. |
| `ghcr-prune.yml` | weekly, manual | Remove stale registry versions. |
| `docs-pages-deploy.yml` | push to `main` | Landing + docs to this repo's GitHub Pages. |
| `org-site-publish.yml` | push to `main` | Landing + docs to the organisation Pages repo (`openpulse.science`). |
| `release-please.yml` | push to `main` | Maintain the release pull request. |
| `release.yml` | tag `vX.Y.Z` | Build artefacts, draft release, publish to PyPI. |

**Images.** Pull requests only *verify* the build: one amd64 image is built
and scanned on the runner and never pushed. Pushes to `develop` and `main`
publish multi-arch images tagged with the branch name (`latest` on `main`).
The prune keeps every digest referenced by a kept tag (the per-platform parts
of a multi-arch image are untagged versions) and removes `sha256-…`
attestation tags once their image is gone.

**Documentation.** `docs/landing/` is the static landing page; `docs/general/`
and `docs/development/` are the Markdown docs, built by the Docusaurus setup in
`docs/site/`. New development pages must also be listed in
`docs/site/sidebars-development.js`. The docs are built with `DOCS_BASE_URL`
(`/open-pulse/docs/` for this repo's Pages, `/docs/` for the organisation
site) and `DOCS_SITE_URL`. `docs/site/build/` is the build output and is
gitignored. Preview landing and docs together with `node scripts/dev-site.mjs`.

**Releases.**

1. Merging `develop` into `main` makes release-please open or update the
   release pull request (version bump in `pyproject.toml`,
   `src/open_pulse/__init__.py`, the manifest and `CHANGELOG.md`).
2. Merging that pull request does **not** create a tag
   (`skip-github-release` is set). Push `vX.Y.Z` on the merge commit by hand.
3. The tag triggers `release.yml`: image archives, wheel and sdist,
   `INSTALL.md` stamped with the tag, the `open-pulse-stack.tar.gz` bundle and
   a draft GitHub release.
4. The PyPI job runs in the `pypi` environment, which **waits for a manual
   approval**. Without it nothing is published. A PyPI version cannot be
   reused or withdrawn.

Only plain `vX.Y.Z` tags are accepted; pre-release tags fail validation by
design.

## 11. Operating a live node

- **Find the truth first.** `docker ps`, the compose project label, and the
  image each container runs tell you what is deployed. The working tree may
  be ahead of the containers.
- **Code changes reach the Hub and the CLI only through a new image.**
  Rebuild (`docker build -f tools/images/Dockerfile-open-pulse -t
  open-pulse:local .`, with `OPEN_PULSE_IMAGE=open-pulse:local`) and recreate
  `hub` and `open-pulse-cli` with `--no-deps`. Check that no quest is running
  in the CLI container first.
- **Data-store upgrades are one-way.** Oxigraph and Valkey rewrite
  their on-disk format on first start; the previous version cannot open it
  afterwards. Procedure: rehearse on a copy, then stop the service, take a
  cold copy of its data directory, recreate it, and compare counts. MariaDB
  needs `MARIADB_AUTO_UPGRADE=1` (set in the compose file) to upgrade its
  system tables.
- **Nodes that ran Neo4j** keep their crawl history only after a one-off
  migration: `uv run --with neo4j scripts/migrate_neo4j_to_crawl_graph.py`
  reads every node and edge over Bolt and writes them into
  `urn:pulse:graph:crawl`. Run it before the first release without Neo4j,
  while the old Neo4j container still runs (standalone recipe in
  `infra/services/neo4j/`, as its own compose project).
- **Take consistent copies cold.** Stop the container, copy with a throwaway
  container (`docker run --rm -v … alpine cp -a`), start it again.
- **mordred** is restarted by name (`docker restart open-pulse-mordred`). It
  resumes incrementally; a full pass over every backend takes a long time.
- **GHCR logins on a host go stale.** For anonymous pulls, point
  `DOCKER_CONFIG` at an empty directory.
- **Secrets on disk:** `infra/.env` and
  `data/grimoirelab/projects-conf/setup.cfg` contain credentials in plain
  text. Never echo them; rotate if they leak into a log.

## 12. Submodules

`src/` also holds the ecosystem repositories as git submodules, each tracking
`main` and pinned to a commit: `open-pulse-crawler`, `open-pulse-sources`,
`git-metadata-extractor`, `open-pulse-ontology`, `open-pulse-webkit`.

They are optional. Nothing in the package build, the image, the tests or CI
reads them, and the stack runs the published service images. A plain clone
leaves them empty.

```bash
git submodule update --init                  # fetch them
git submodule update --remote src/<name>     # move one pin to its branch tip
```

Work inside a submodule is committed and pushed to its own repository; this
repository only records the new pin. See `src/README.md`.

## 13. Where to read more

| Topic | Location |
| --- | --- |
| Task playbooks for agents | `.agents/skills/README.md` |
| Installing a node | `INSTALL.md` |
| Deployment and operations | `docs/development/operations/deployment.md` |
| Architecture | `docs/development/architecture/index.md` |
| Pipeline | `docs/development/pipeline/index.md` |
| Hub | `docs/development/hub/index.md` |
| Access control | `docs/development/reference/access-control.md` |
| CHAOSS API | `docs/development/reference/chaoss-api.md` |
| API v1 mapping | `docs/internal/reference/api-v1.md` |
| GrimoireLab assets | `infra/open-pulse-stack/grimoirelab/README.md` |
| Image | `tools/images/README.md` |
| Registering a node | `docs/development/operations/register-a-node.md`, `nodes/README.md` |
| Release checklist | `docs/development/operations/release-checklist.md` |
