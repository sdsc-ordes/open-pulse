---
name: deploying-the-stack
description: Use when bringing the Open Pulse compose stack up, down, or to a new version — on a dev machine or a production host, driven by plain docker compose, the op CLI, or Portainer. Covers infra/.env, profiles, the local image build, exposed ports and credentials, hardening for non-local deployments, sizing, backups, and safe image upgrades (Neo4j, Oxigraph, base Python).
---

# Deploying the Open Pulse stack (dev + production)

One compose project (`open-pulse-stack`), image-only, driven by `infra/.env`.
The same files serve dev and production; what changes is `infra/.env`, which
ports are reachable, and how carefully you upgrade.

Files:

- `infra/open-pulse-stack/docker-compose.yml` — main stack
- `infra/open-pulse-stack/docker-compose.cli.yml` — `open-pulse-cli` orchestrator overlay
- `infra/open-pulse-stack/docker-compose.grimoirelab.yml` — GrimoireLab overlay (`--with-grimoire`)
- `infra/.env.example` → `infra/.env` (gitignored; **the only env file compose reads**)
- `tools/images/Dockerfile-open-pulse` — the single CLI / orchestrator / hub image

`<repo>/.env` is for the Python CLI used as a client against someone else's
infrastructure. Compose never loads it — do not put stack secrets there.

The long-form operator guide is `docs/development/operations/deployment.md`
(host prerequisites, swap, the reference port layout, permission fixes). This
skill is the short procedure plus the things that go wrong.

## 0. Pick one way to drive the stack — and stay on it

The stack can be driven three ways. They are **not interchangeable on a running
deployment**, because they produce different compose project names:

| Driver | Project name | Relative paths resolve against |
|---|---|---|
| Raw `docker compose -f infra/open-pulse-stack/…` | `open-pulse-stack` | `infra/open-pulse-stack/` |
| `scripts/op deploy …` (the CLI) | `open-pulse` | the repo root |
| Portainer-managed stack | whatever you name the stack | Portainer's own data dir |

Every service has a fixed `container_name`, so a second driver cannot create
its own copies — it fails with "container name already in use", or `down`
from one driver leaves the other's containers behind. Check which one a host
uses before touching it:

```bash
docker inspect neo4j-open-pulse -f \
  '{{index .Config.Labels "com.docker.compose.project"}}  {{index .Config.Labels "com.docker.compose.project.working_dir"}}'
```

Then match it. To act on a stack created by raw compose from another tool, pass
the same identity explicitly:

```bash
docker compose -p open-pulse-stack --project-directory infra/open-pulse-stack \
  -f infra/open-pulse-stack/docker-compose.yml \
  -f infra/open-pulse-stack/docker-compose.cli.yml \
  --env-file infra/.env --profile <…> ps
```

**How `op deploy` behaves** (`src/open_pulse/commands/deploy.py`):

- It uses the compose files' own directory as `--project-directory`, the same
  as raw compose, so the relative binds (`../services/sparql-proxy/Caddyfile`,
  `../.env`, `./grimoirelab/config/…`) resolve identically.
- It adopts an existing deployment: if containers already exist under exactly
  one of `open-pulse-stack` / `open-pulse`, it uses that project name; with
  none (or both) it uses `open-pulse`. `OPEN_PULSE_COMPOSE_PROJECT` overrides.
- It anchors a relative or unset `OPEN_PULSE_DATA_DIR` / `GRIMOIRE_DATA_DIR` to
  the repo root. Raw compose does not — there a relative value lands under
  `infra/open-pulse-stack/`, which is why `infra/.env` must hold absolute paths.

**Images built before this fix** passed the repo root as project directory, so
`op deploy up` resolved those relative binds one level above the repo and gave
`sparql`, `edge` and the grimoire services wrong mounts. The `open-pulse-cli`
container runs the code baked into its image, not the checkout: after pulling
the fix, rebuild `OPEN_PULSE_IMAGE` and recreate `open-pulse-cli` and `hub`
before trusting `op deploy up` / the hub's Stack page. An image with the fix
lists the same containers from `./scripts/op deploy ps` as raw compose `ps`
does; an old one lists none on a stack that raw compose created.

### Plain Docker (no wrapper, no cli container)

Everything works with Docker Engine + the compose plugin alone; the
`open-pulse-cli` container and `scripts/op` are conveniences. Drop the
`docker-compose.cli.yml` overlay if you do not want a container holding the
docker socket, and run pipeline commands from a host install instead
(`uv run open-pulse quest …` with `<repo>/.env` pointing at the published
ports). A shell alias keeps the invocation consistent:

```bash
opc() { docker compose -f infra/open-pulse-stack/docker-compose.yml \
          -f infra/open-pulse-stack/docker-compose.cli.yml \
          --env-file infra/.env "$@"; }      # run from the repo root
opc --profile sparql --profile hub up -d
opc --profile sparql --profile hub ps
```

Profiles must be repeated on `ps` / `down` / `pull`, or set once with
`COMPOSE_PROFILES=crawler,extractor,sparql,hub` in the shell.

### Portainer

Two ways to use it; the first works today, the second needs care.

**A. Observe and operate (recommended).** Deploy with raw compose as above and
add `--profile orchestration`. Portainer lists the project as an external
("limited") stack: you can inspect, restart, view logs and exec, but not edit
the stack definition. The compose files on disk stay the source of truth.

- Set `PORTAINER_HASHED_PASSWORD` (bcrypt, e.g. `htpasswd -nbBC 10 admin '<pw>'`).
  In `infra/.env` every `$` in the hash must be doubled (`$$`).
- Move `PORTAINER_PORT` off 7508 when GrimoireLab is enabled (the reference
  layout uses 7509).
- Do not edit or "recreate" containers from the Portainer UI — it drops the
  compose labels' intent and the next `up -d` will fight it.

**B. Portainer-managed stack (Stacks → Add stack).** Possible, with these
constraints — treat it as unverified on this repo until rehearsed on a
non-production host:

- *Relative binds.* The compose files bind-mount repo files by relative path.
  A stack deployed from Portainer's web editor or Git integration resolves
  those inside Portainer's own data volume, where the files do not exist on
  the host. Either deploy from a checkout on the host and keep using raw
  compose (mode A), or replace the relative binds with absolute host paths in
  a small override file added as an extra compose path.
- *Env.* Portainer does not read `infra/.env`. Load it through "Load variables
  from .env file" in the stack form; the values are then stored in Portainer's
  database, so the Portainer admin login protects every secret in the stack.
  The services' `env_file: ../.env` entries are `required: false` and will be
  skipped, so any knob that is only passed through `env_file` (extractor
  `V2_*`, tokens not mapped under `environment:`) must be added as a stack
  variable too.
- *Profiles.* The stack form has no `--profile` flag. Add
  `COMPOSE_PROFILES=crawler,extractor,sparql,hub` as a stack variable.
- *Overlays.* Add `docker-compose.cli.yml` / `docker-compose.grimoirelab.yml`
  as additional compose paths (Git-based stacks), in that order.
- *Absolute paths.* `OPEN_PULSE_DATA_DIR` and `OPEN_PULSE_HOST_PATH` must be
  absolute host paths; nothing auto-substitutes them here.
- *Stack name.* Name it `open-pulse-stack` if you may ever fall back to raw
  compose, and never run both drivers against the same host.
- *Bootstrapping.* Portainer cannot manage the stack that contains itself
  cleanly. Run Portainer from the standalone recipe in
  `infra/services/portainer/` and leave the `orchestration` profile off.

## 1. Configure `infra/.env`

`op deploy up` seeds `infra/.env` from the template if it is missing and fills
in the absolute paths. Check these before the first `up`:

| Variable | Why it matters |
|---|---|
| `OPEN_PULSE_DATA_DIR`, `OPEN_PULSE_HOST_PATH` | Must be **absolute**. The cli container mounts the repo at the same path inside and out, so nested `docker compose` resolves bind mounts identically. |
| `HOST_UID`, `HOST_GID` | `id -u` / `id -g`. The cli and hub run as this user so files on the bind mounts stay host-owned. |
| `DOCKER_GID` | `getent group docker \| cut -d: -f3`. Lets the non-root containers use the docker socket. |
| `OPEN_PULSE_IMAGE` | Defaults to `ghcr.io/sdsc-ordes/open-pulse:latest`. Set `open-pulse:local` after a local build. |
| `HUB_AUTH` | Required for `--profile hub` (compose refuses to start without it). |
| `NEO4J_AUTH` | `neo4j/<password>`. The template default is `replace-me`. |
| `SPARQL_AUTH` | `user/pass` for the Caddy proxy in front of Oxigraph. |
| `CRAWLER_API_TOKEN`, `CRAWLER_GITHUB_TOKEN` | Required for `--profile crawler`. |
| `EXTRACTOR_API_TOKEN`, `EXTRACTOR_GITHUB_TOKEN`, one LLM key | Required for `--profile extractor`. |
| `APPLIER_AUTH`, `OPENSEARCH_INITIAL_ADMIN_PASSWORD` | Required for `--with-grimoire`. |

Generate secrets with:

```bash
openssl rand -base64 32 | tr '+/' '-_' | tr -d '='
```

## 2. Development deployment

```bash
# Build the image from the working tree (otherwise GHCR :latest is pulled)
docker build -f tools/images/Dockerfile-open-pulse -t open-pulse:local .
# then set OPEN_PULSE_IMAGE=open-pulse:local in infra/.env

# First bring-up, from the host (the cli container does not exist yet)
docker compose -f infra/open-pulse-stack/docker-compose.yml \
               -f infra/open-pulse-stack/docker-compose.cli.yml \
               --env-file infra/.env \
               --profile crawler --profile extractor --profile sparql --profile hub up -d

# From then on, drive it through the orchestrator
./scripts/op deploy ps
./scripts/op deploy up --profile sparql --profile hub
./scripts/op deploy up --with-grimoire
./scripts/op health
```

Read section 0 first on a host that already runs the stack. A step-by-step
install for a fresh host (clone or release bundle, secrets, deploy, verify) is
in `INSTALL.md` at the repo root, which also ships as a release asset.

Profiles: `default` (Neo4j only), `crawler`, `extractor`, `sparql`, `hub`,
`edge` (public TLS proxy), `grimoirelab`, `orchestration` (Portainer). `op deploy up` with no `--profile`
opens an interactive picker — pass flags explicitly in scripts and agents.

The `extractor` profile also needs the gimie sidecar image, which is not
published in a usable form. Build it from the extractor submodule and point
the stack at it before running a quest:

```bash
git submodule update --init src/git-metadata-extractor
just build-gimie-api          # docker build -t gme-gimie-api:0.7.2 src/git-metadata-extractor/tools/gimie-api
# in infra/.env: GIMIE_API_IMAGE=gme-gimie-api:0.7.2
#                GIMIE_API_URL=http://gme-gimie-api:15400
docker compose … up -d --no-deps gme-gimie-api git-metadata-extractor
```

After changing code under `src/`, rebuild the image and recreate `hub` and
`open-pulse-cli`; both run a wheel install, not the bind-mounted source.

If the host's docker login for ghcr.io is stale, public pulls fail with an auth
error. Pull with an empty config dir: `DOCKER_CONFIG=$(mktemp -d) docker pull …`.

## 3. Production deployment

Same commands; the differences are below. Treat every item as a checklist.

### Secrets

- No `replace-me` anywhere in `infra/.env`. `chmod 600 infra/.env`.
- Never print `infra/.env`, `docker inspect` env blocks, or `docker compose config`
  output into logs, tickets or chat — they contain the resolved secrets.
- Use separate GitHub PATs per service (crawler, extractor, gimie, grimoire),
  each with the minimum scope (public read is enough for public repos), so one
  can be rotated without stopping the rest.
- Set `HUB_AUTH_READER` and give that to dashboards and cron jobs
  (e.g. `scripts/chaoss_warm.sh`); keep `HUB_AUTH` for operators.
- Rotating `NEO4J_AUTH`: the env var only sets the password on first start of an
  empty data dir. On an existing database change it with
  `ALTER CURRENT USER SET PASSWORD` and then update `infra/.env` to match —
  the healthcheck and every client read it from there.

### Network exposure

Compose publishes these on **all host interfaces** by default:

| Service | Host port | Protection |
|---|---|---|
| Neo4j HTTP / Bolt | `NEO4J_HTTP_PORT` 7474 / `NEO4J_BOLT_PORT` 7687 | `NEO4J_AUTH`, no TLS |
| Hub | `HUB_PORT` 9090 | `HUB_AUTH` (HTTP Basic → 12 h cookie), no TLS |
| sparql-proxy | `SPARQL_PROXY_PORT` 7878 | `SPARQL_AUTH`, reads gated by default |
| Crawler API | `CRAWLER_PORT` 8000 | bearer `CRAWLER_API_TOKEN` |
| Extractor API | `EXTRACTOR_PORT` 1234 | `EXTRACTOR_API_TOKEN` |
| Portainer | `PORTAINER_PORT` 7508 | its own login; mounts the docker socket |
| Applier (grimoire) | `APPLIER_PORT` 1235 | `APPLIER_AUTH` |
| OpenSearch (grimoire) | 9200, 9600 (fixed) | admin password, self-signed TLS |
| OpenSearch Dashboards (grimoire) | 5601 (fixed) | OpenSearch login |
| GrimoireLab nginx (grimoire) | 7508 (fixed) | SortingHat / Kibiter logins |

Portainer's default port and the GrimoireLab nginx port are both 7508 — set
`PORTAINER_PORT` to something else if both are enabled.

Oxigraph, Qdrant, Selenium, gimie-api, MariaDB and Valkey use `expose:` only and
are reachable on the compose network alone. Keep it that way.

- Docker-published ports bypass `ufw`. Do not rely on a host firewall rule to
  hide them; restrict at the network edge or do not publish.
- None of the ports above speak TLS. For public access use `--profile edge`:
  the `edge-proxy` (Caddy) publishes 80/443, obtains a Let's Encrypt
  certificate and forwards to the hub, which already proxies the crawler and
  extractor APIs under `/api/crawler/*` and `/api/extractor/*`. The site
  address and contact email are **hard-coded** in
  `infra/services/edge-proxy/Caddyfile` (the reference deployment's values) —
  edit them for any other host, and set `HUB_PUBLIC_HOST` to the same name.
  The name must resolve to the host and port 80 must be reachable for the
  HTTP-01 challenge.
- SPARQL reads through the proxy are authorised by the hub (`forward_auth` to
  `hub:8000`), so the `sparql` profile needs `hub` running; writes use the
  Caddy user file generated from `SPARQL_AUTH`.
- Keep every other published port reachable only from the host, a VPN or an
  operator network.
- The `HUB_*_BROWSER_URL` values do not follow `*_PORT` changes — set them by
  hand when ports are remapped, or the hub's quick links point at localhost.
- `HUB_READONLY=true` makes every mutating hub endpoint return 403, even for
  admin sessions. Use it for public read-only deployments and change freezes.
- Raise `HUB_MEM_LIMIT` to `2g` when the hub loads the full DuckDB inventory;
  the 512m default gets OOM-killed mid-request.
- Keep `SPARQL_READ_AUTH_PATHS` at its default. `__off__` makes the whole
  SPARQL read surface anonymous, and a custom value that leaves out
  `/store /store/*` lets anyone download the whole dataset (`GET /store`).
- Neo4j ≥ 2026 logs `X-Forward headers accepted from any source` at startup.
  If its HTTP port is proxied, configure the allowed proxies/hosts; if it is
  not proxied, do not expose 7474 beyond the host.
- Neo4j ≥ 2026 also enables Fleet Manager discovery broadcasts and, like
  earlier versions, anonymous usage reporting (`dbms.usage_report.enabled`).
  Turn these off via `NEO4J_…` env vars if the site policy requires it.

### The docker socket

`open-pulse-cli`, `hub` and `portainer` mount `/var/run/docker.sock`. Access to
the socket is root on the host. Consequences:

- Anyone holding `HUB_AUTH` can start, stop and exec in every container.
  Treat it as a root credential; hand out `HUB_AUTH_READER` instead wherever
  read access is enough.
- Do not enable `--profile orchestration` (Portainer) in production unless it
  is actually used, and never leave `PORTAINER_HASHED_PASSWORD` at the
  placeholder bcrypt hash from the compose file.
- Do not expose the hub directly to the internet.

### Image pinning

- Pin `OPEN_PULSE_IMAGE`, `CRAWLER_IMAGE`, `EXTRACTOR_IMAGE`,
  `GIMIE_API_IMAGE` to a version tag or digest. Their defaults are `:latest`;
  the third-party images (stores, `qdrant`, `selenium`, nginx, GrimoireLab)
  are pinned in the compose files.
- `restart: unless-stopped` plus `:latest` means a `pull` followed by any
  recreate changes versions silently.

### Sizing

Every service has `mem_limit` / `cpus`, overridable in `infra/.env`
(`<SERVICE>_MEM_LIMIT`, `<SERVICE>_CPUS`).

- Neo4j: `NEO4J_HEAP` ≤ 50 % of `NEO4J_MEM_LIMIT`; heap + `NEO4J_PAGECACHE`
  must leave ~1 g headroom under the limit. Defaults (1g / 512m / 2g) suit a
  small graph only.
- Extractor: default `EXTRACTOR_MEM_LIMIT=4g`; use 6g for large repos, and run
  the metadata step with `max_workers: 1` — workers use
  2–5 GB each and get cgroup-OOM-killed otherwise.
- OpenSearch (grimoire) needs `vm.max_map_count ≥ 262144` on the host.

### Backups

All state is under `OPEN_PULSE_DATA_DIR` (`data/<service>/`, grimoire under
`data/grimoirelab/<service>/`). Several directories are owned by container
uids (Neo4j is 7474), so copy with a throwaway container rather than `sudo`:

```bash
docker stop neo4j-open-pulse
docker run --rm -v "$DATA/neo4j:/s:ro" -v "$BACKUP/neo4j:/d" alpine sh -c 'cp -a /s/. /d/ && sync'
docker start neo4j-open-pulse
```

- Stop the service first: Neo4j community has no online backup, and a copy of
  a running store is not consistent. The copy itself is quick; the service is
  back within a minute or so.
- Same pattern for `oxigraph`, `grimoirelab/mariadb` and
  `grimoirelab/opensearch-data`.
- Check free disk before copying (`df -h`), and store backups off the data disk.
- `scripts/backup.sh` takes an encrypted online backup of Oxigraph, the hub
  database and the configs without stopping anything; use the cold copy above
  for Neo4j and before upgrades.

## 4. Upgrading images safely

Dependency PRs bump image pins in the compose files. Data-bearing services
(Neo4j, Oxigraph, MariaDB, OpenSearch, Valkey) need a rehearsal; the procedure
is the same for each.

1. Record a baseline from the live service (counts, schema, indexes).
2. Stop the service, copy its data dir (see Backups), start it again and wait
   for `healthy`. Keep this copy untouched — it is the rollback.
3. Make a **second** copy and start the new image on it as a throwaway
   container: no published ports, not on the compose network, memory-limited,
   same env as the live service.
4. Read the logs for migration messages, rejected or renamed settings and
   plugin errors. Compare the baseline. Run a write.
5. Remove the throwaway container. Only then merge the pin and recreate the
   live service (`op deploy up` recreates services whose image changed).

Things that bite:

- **Store upgrades are one-way.** Neo4j rewrites the `system` database's kernel
  version at first start on the new image and each user database on its first
  write. The old image then refuses to open the store
  (`UnsupportedLogVersionException`). The pre-upgrade copy is the only way back,
  and a copy that the new image has already opened is no longer a backup.
- **Neo4j plugins** are reinstalled by the entrypoint from the image on every
  start (`NEO4J_PLUGINS`), overwriting `data/neo4j/plugins/*.jar`, so APOC and
  GDS follow the server version automatically. GDS procedures only load if
  `NEO4J_ALLOWLIST` / `NEO4J_UNRESTRICTED` include `gds.*`; the default is
  `apoc.*` only.
- **Calendar-versioned Neo4j** (2025.x → 2026.x) needs no `allow_upgrade`
  setting and no config changes with the stack's current env, but check the
  log for new security warnings (see Network exposure).
- **Major-version jumps** of Oxigraph, MariaDB and OpenSearch may need an
  explicit dump/reload or an upgrade step — read the upstream release notes
  and rehearse; do not assume in-place works.
- **Valkey** (SortingHat's RQ job store, RDB-only): no stop is needed for the
  backup — run `BGSAVE`, wait for `LASTSAVE` to change, copy `dump.rdb`.
  Valkey 9 loads a Valkey 8 dump directly, but its first save rewrites the
  file in a newer RDB format that Valkey 8 refuses (`Can't handle RDB format
  version 81`), so keep the copy. Check its memory use against `VALKEY_MEM_LIMIT` before an upgrade
  rather than after an OOM kill.
- **Base Python of the open-pulse image**: only bump to a version the CI test
  matrix covers. A too-new CPython has no prebuilt wheels for the compiled
  dependencies (`pydantic-core`, `uvloop`, `httptools`, `watchfiles`, …) and
  the slim base has no compiler, so `uv sync` fails at build time. Build the
  image locally before merging such a bump.
- The image build runs in CI as the "Build, scan and push" job
  (`.github/workflows/docker-publish.yml`); a red result on a dependency PR
  is a real build failure, not flakiness.

## 5. Verifying a deployment

```bash
./scripts/op deploy ps                       # every container Up / healthy
./scripts/op health                          # docker + endpoints + smoke tests
docker inspect -f '{{.State.Health.Status}}' neo4j-open-pulse
docker logs --since 10m <container> 2>&1 | grep -iE 'warn|error'
```

A recurring `The client is unauthorized due to authentication failure` in the
Neo4j log means some client still holds an old password — find and fix it
rather than ignoring it; it also hides real intrusion attempts.

## Common failures

| Symptom | Cause |
|---|---|
| `HUB_AUTH must be set in infra/.env` | Hub profile enabled without the secret. |
| Bind mounts empty or created under the wrong path | Relative `OPEN_PULSE_DATA_DIR`, or `OPEN_PULSE_HOST_PATH` not matching the real host path. |
| `permission denied … docker.sock` in hub or cli | `DOCKER_GID` does not match the host's docker group. |
| Root-owned files under `data/` | `HOST_UID` / `HOST_GID` unset. |
| "orphan containers" warnings | Compose invoked without the same `-f` overlays the stack was started with (`--with-cli`, `--with-grimoire`). |
| `container name "/…" is already in use` | A second driver (raw compose vs `op deploy` vs Portainer) is acting on the host under a different project name — see section 0. |
| sparql-proxy or edge-proxy starts with an empty Caddyfile directory | Brought up through `op deploy` from an image that predates the project-directory fix — see section 0. |
| Hub Projects page cannot reach the applier | `projects-applier` only exists with `--with-grimoire`. |
| Pull fails with ghcr.io `denied` / `unauthorized` | Stale docker login; pull with an empty `DOCKER_CONFIG`. |
| Extractor worker dies mid-run | cgroup OOM — raise `EXTRACTOR_MEM_LIMIT`, lower workers. |
| Every repository extraction fails with `in-process gimie extraction requires the gimie package` | `GIMIE_API_URL` is unset and the extractor image has no gimie — build the sidecar and set `GIMIE_API_IMAGE` / `GIMIE_API_URL` (section 2). |
