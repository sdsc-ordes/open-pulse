# Installing Open Pulse

Instructions for an operator **or an AI agent** to take a host from nothing to a
running Open Pulse stack: get the files, configure secrets and variables, deploy,
verify. Written to be followed top to bottom without other documentation.

This file ships with every GitHub release:

```
https://github.com/sdsc-ordes/open-pulse/releases/latest/download/INSTALL.md
```

```bash
# Version these instructions belong to.
export OPEN_PULSE_VERSION="__OPEN_PULSE_VERSION__"
```

If the value above is the literal placeholder (underscores on both sides), you
are reading the copy in the git repository rather than a release asset: set
`OPEN_PULSE_VERSION` to the release tag you want, e.g. `v2.2.0`. The release
bundle used in path B exists from the first release that ships this file
onwards; for older tags use path A.

## Rules for agents

1. **Never print secrets.** Do not `cat infra/.env`, do not echo generated
   values, do not paste `docker inspect` env blocks or `docker compose config`
   output into your replies. Refer to variables by name.
2. **Generate what can be generated, ask for what cannot.** Passwords and
   bearer tokens for the stack's own services are generated locally (step 3).
   GitHub tokens, LLM provider keys and the registry login belong to the
   operator: ask for them once, in one message, listing exactly which are
   needed for the chosen profiles.
3. **Ask before choosing for the operator**: which profiles, which host ports,
   whether the host is reachable from the internet, where the data lives.
4. **Do not expose anything publicly by default.** See step 7.
5. **One driver per host.** If the host already runs Open Pulse containers,
   stop and read "Existing deployments" at the end before running `up`.

## 0. Prerequisites

| Requirement | Check |
|---|---|
| Linux host (or Docker Desktop), x86_64 | `uname -m` |
| Docker Engine with the compose plugin v2.24+ | `docker compose version` |
| User in the `docker` group | `docker info >/dev/null && echo ok` |
| Free RAM: 4 GB for the core, 8 GB with the extractor, 16 GB with GrimoireLab | `free -g` |
| Free disk: 20 GB to start | `df -h .` |
| `openssl`, `curl`, `tar`, `sed` | `command -v openssl curl tar sed` |

With GrimoireLab (OpenSearch) the host also needs
`sysctl -w vm.max_map_count=262144` (requires root; persist it in
`/etc/sysctl.d/`).

## 1. Get the files — pick A or B

Both paths end with the same directory layout; everything after this step is
identical. `$OP_ROOT` is the absolute path of that directory.

### A. Clone the repository

```bash
git clone --branch "$OPEN_PULSE_VERSION" --depth 1 \
  https://github.com/sdsc-ordes/open-pulse.git open-pulse
cd open-pulse && export OP_ROOT="$PWD"
```

Use this path if you will build images locally or develop on the code.

### B. No clone — release bundle only

The release ships a small bundle with only what a deployment needs: the compose
files, the env template, the proxy configs, the GrimoireLab assets, the helper
scripts and the example quest.

```bash
base="https://github.com/sdsc-ordes/open-pulse/releases/download/$OPEN_PULSE_VERSION"
curl -fsSLO "$base/open-pulse-stack.tar.gz"
curl -fsSLO "$base/SHA256SUMS.txt"
sha256sum --check --ignore-missing SHA256SUMS.txt
tar -xzf open-pulse-stack.tar.gz          # creates ./open-pulse/
cd open-pulse && export OP_ROOT="$PWD"
```

Layout either way:

```
$OP_ROOT/
  infra/.env.example                       env template
  infra/open-pulse-stack/docker-compose.yml           main stack
  infra/open-pulse-stack/docker-compose.cli.yml       orchestrator overlay
  infra/open-pulse-stack/docker-compose.grimoirelab.yml   GrimoireLab overlay
  infra/services/{sparql-proxy,edge-proxy}/           proxy configs
  scripts/op  scripts/fix-data-perms.sh
  config/quest.example.yml
```

Do not move or rename files inside `infra/`: the compose files reference each
other by relative path.

## 2. Choose what to run

Ask the operator; default to the smallest set that covers the goal.

| Profile | Services | Needs from the operator |
|---|---|---|
| *(always)* | Neo4j | — |
| `sparql` | Oxigraph + authenticating proxy (run it with `hub`) | — |
| `hub` | Dashboard / control plane | — |
| `crawler` | Crawler API | GitHub token; registry login |
| `extractor` | Metadata extractor, Qdrant, Selenium | GitHub token; one LLM key; registry login |
| `edge` | Public TLS proxy on 80/443 | A DNS name pointing at the host (step 7) |
| `orchestration` | Portainer | — |
| GrimoireLab overlay | MariaDB, Valkey, OpenSearch, Mordred, SortingHat, nginx, applier | GitHub token |

A sensible first deployment is `sparql` + `hub`; add `crawler` and `extractor`
once the tokens are available.

## 3. Configure `infra/.env`

`infra/.env` is the only file compose reads. Create it from the template and
lock it down:

```bash
cd "$OP_ROOT"
cp -n infra/.env.example infra/.env
chmod 600 infra/.env

# set_env KEY VALUE — replace or append one assignment without printing it.
set_env() {
  local key="$1" value="$2" file="$OP_ROOT/infra/.env" tmp
  tmp="$(mktemp)"
  grep -v -E "^#? ?${key}=" "$file" > "$tmp" || true
  printf '%s=%s\n' "$key" "$value" >> "$tmp"
  cat "$tmp" > "$file" && rm -f "$tmp"
}
gen() { openssl rand -base64 32 | tr '+/' '-_' | tr -d '='; }
```

### 3.1 Paths and identity (always)

```bash
set_env OPEN_PULSE_HOST_PATH "$OP_ROOT"
set_env OPEN_PULSE_DATA_DIR  "$OP_ROOT/data"      # or another ABSOLUTE path
set_env HOST_UID   "$(id -u)"
set_env HOST_GID   "$(id -g)"
set_env DOCKER_GID "$(getent group docker | cut -d: -f3)"
mkdir -p "$OP_ROOT/data"
```

Both paths must be absolute. Put `OPEN_PULSE_DATA_DIR` on the disk with the
space; all persistent state lives there.

### 3.2 Generated secrets

Run only the lines for the profiles chosen in step 2.

```bash
# always
set_env NEO4J_AUTH "neo4j/$(gen)"
# hub
set_env HUB_AUTH        "$(gen)"
set_env HUB_AUTH_READER "$(gen)"          # read-only password for dashboards / cron
# sparql
set_env SPARQL_AUTH "admin/$(gen)"
# crawler
set_env CRAWLER_API_TOKEN "$(gen)"
# extractor
set_env EXTRACTOR_API_TOKEN "$(gen)"
# GrimoireLab overlay
set_env APPLIER_AUTH "$(gen)"
os_pw="Op$(openssl rand -hex 12)!9"      # OpenSearch demands upper+lower+digit+special
set_env OPENSEARCH_PASSWORD "$os_pw"
set_env OPENSEARCH_INITIAL_ADMIN_PASSWORD "$os_pw"
unset os_pw
set_env MYSQL_ROOT_PASSWORD "$(gen)"
set_env SORTINGHAT_SECRET_KEY "$(gen)"
set_env SORTINGHAT_SUPERUSER_PASSWORD "$(gen)"
# orchestration (Portainer): bcrypt hash, every `$` doubled for compose
# set_env PORTAINER_HASHED_PASSWORD "$(docker run --rm httpd:2.4-alpine htpasswd -nbBC 10 admin '<password>' | cut -d: -f2 | sed 's/\$/$$/g')"
```

For GrimoireLab also set `SORTINGHAT_DB_PASSWORD` to the **same value** as
`MYSQL_ROOT_PASSWORD` (SortingHat connects to MariaDB as root), and give
`SORTINGHAT_REDIS_PASSWORD` its own generated value (it becomes the Valkey
password):

```bash
set_env SORTINGHAT_DB_PASSWORD "$(grep '^MYSQL_ROOT_PASSWORD=' infra/.env | cut -d= -f2-)"
set_env SORTINGHAT_REDIS_PASSWORD "$(gen)"
```

The operator reads a credential when they need it with
`grep '^HUB_AUTH=' infra/.env` in their own terminal. The hub login is user
`openpulse` (any username works) with the `HUB_AUTH` value as password.

### 3.3 Secrets the operator must supply

Ask for these; do not invent them.

| Variable | Profile | What it is |
|---|---|---|
| `CRAWLER_GITHUB_TOKEN` | crawler | GitHub PAT, public read. Comma-separate several to rotate. |
| `EXTRACTOR_GITHUB_TOKEN` | extractor | GitHub PAT, public read. Comma-separated pool allowed. |
| `EXTRACTOR_OPENAI_API_KEY` or `EXTRACTOR_OPENROUTER_API_KEY` | extractor | One LLM provider key. |
| `GIMIE_GITHUB_TOKEN` | extractor (gimie sidecar) | A **single** GitHub PAT, not a list. |
| `GITHUB_API_TOKEN` | GrimoireLab | GitHub PAT used by Mordred. |
| `EXTRACTOR_GITLAB_TOKEN`, `GITLAB_API_TOKEN` | optional | Only for GitLab sources. |

Use a separate PAT per service so one can be rotated alone. Have the operator
write them into `infra/.env` themselves, or pass them to you through a file you
read with `set_env NAME "$(cat /path/to/file)"` — not through chat.

### 3.4 Ports

Defaults: Neo4j 7474/7687, hub 9090, SPARQL proxy 7878, crawler 8000, extractor
1234, Portainer 7508, applier 1235. GrimoireLab fixes 7508 (nginx), 5601
(Dashboards), 9200/9600 (OpenSearch). Change the configurable ones if they
collide with something on the host:

```bash
set_env NEO4J_HTTP_PORT 7503;  set_env NEO4J_BOLT_PORT 7504
set_env SPARQL_PROXY_PORT 7502; set_env HUB_PORT 7507
set_env PORTAINER_PORT 7509      # required if GrimoireLab is enabled (7508 clash)
```

If users reach the host by name or IP rather than `localhost`, set
`HUB_PUBLIC_HOST` to it; set `HUB_NEO4J_BROWSER_URL` / `HUB_SPARQL_BROWSER_URL`
by hand when the ports were remapped.

### 3.5 Sizing (optional)

Every service has `<SERVICE>_MEM_LIMIT` and `<SERVICE>_CPUS`. The ones that
matter: `NEO4J_HEAP` (≤ half of `NEO4J_MEM_LIMIT`), `NEO4J_PAGECACHE`,
`EXTRACTOR_MEM_LIMIT` (4g default, 6g for large repositories),
`HUB_MEM_LIMIT` (512m default, 2g for production).

## 4. Images

| Image | Anonymous pull | How to get it |
|---|---|---|
| `neo4j`, `oxigraph`, `caddy`, `qdrant`, `selenium`, `postgres`, `mariadb`, `valkey`, `opensearch*`, `grimoirelab/*`, `portainer` | yes | pulled automatically |
| `ghcr.io/sdsc-ordes/open-pulse-applier` | yes | pulled automatically |
| `ghcr.io/sdsc-ordes/gimie-api` | yes | pulled automatically, but unusable with current extractor images: build the sidecar (below) |
| `ghcr.io/sdsc-ordes/open-pulse` (hub + orchestrator) | **no** | registry login, **or** load the release archive, **or** build (path A) |
| `ghcr.io/sdsc-ordes/open-pulse-crawler` | **no** | registry login |
| `ghcr.io/imaging-plaza/git-metadata-extractor` | **no** | registry login |

**Open Pulse image without a registry login** — load the archive attached to
the release and point the stack at it:

```bash
curl -fsSLO "https://github.com/sdsc-ordes/open-pulse/releases/download/$OPEN_PULSE_VERSION/open-pulse-$OPEN_PULSE_VERSION.tar"
docker load -i "open-pulse-$OPEN_PULSE_VERSION.tar"
set_env OPEN_PULSE_IMAGE "open-pulse/open-pulse:$OPEN_PULSE_VERSION"
```

**Or build it** (path A only):

```bash
docker build -f tools/images/Dockerfile-open-pulse -t open-pulse:local .
set_env OPEN_PULSE_IMAGE open-pulse:local
```

**Registry login** (needed for the `crawler` and `extractor` profiles): the
operator runs this themselves with a GitHub PAT that has `read:packages` and
access to those packages.

```bash
docker login ghcr.io -u <github-username>      # paste the PAT at the prompt
```

Pin the crawler and extractor to explicit tags — the compose defaults are
`:latest`, which may not exist for these images:

```bash
set_env CRAWLER_IMAGE   ghcr.io/sdsc-ordes/open-pulse-crawler:<tag>
set_env EXTRACTOR_IMAGE ghcr.io/imaging-plaza/git-metadata-extractor:<tag>
```

Ask the operator which tags they have access to if you cannot list them.

**gimie sidecar** (needed for the `extractor` profile): current extractor
images no longer bundle gimie and call the `gme-gimie-api` sidecar instead. The
published `ghcr.io/sdsc-ordes/gimie-api` image does not serve the route they
call, so build the sidecar from the extractor's source and point the stack at
it. Without this every repository extraction fails with `in-process gimie
extraction requires the gimie package`.

```bash
git submodule update --init src/git-metadata-extractor
docker build -t gme-gimie-api:0.7.2 src/git-metadata-extractor/tools/gimie-api
set_env GIMIE_API_IMAGE gme-gimie-api:0.7.2
set_env GIMIE_API_URL   http://gme-gimie-api:15400
```

A release bundle has no submodules; clone
`https://github.com/Imaging-Plaza/git-metadata-extractor` and build its
`tools/gimie-api` directory instead.

## 5. One-time host preparation

With root (the helper refuses to run without it):

```bash
cd "$OP_ROOT"
# Generate the SPARQL proxy's user file from SPARQL_AUTH (sparql profile).
sudo bash scripts/fix-data-perms.sh --sparql-users
# Give each service's data directory to the uid its container runs as.
sudo bash scripts/fix-data-perms.sh --dry-run     # review
sudo bash scripts/fix-data-perms.sh
```

Without root, write the SPARQL user file by hand and skip the ownership fix;
come back to it only if a service loops with `Permission denied` in its logs.

```bash
cd "$OP_ROOT"
sp="$(grep '^SPARQL_AUTH=' infra/.env | cut -d= -f2-)"
mkdir -p infra/services/sparql-proxy/users/admin
printf '%s %s\n' "${sp%%/*}" \
  "$(docker run --rm caddy:2-alpine caddy hash-password --plaintext "${sp#*/}")" \
  > infra/services/sparql-proxy/users/admin/sparql_users.caddy
unset sp
```

SPARQL writes authenticate against that file. SPARQL reads are checked by the
hub, so run the `sparql` profile together with `hub`, or reads return an error.

## 6. Deploy

Define the invocation once and reuse it; the same files and profiles must be
passed to every later `ps`, `pull`, `down`.

```bash
cd "$OP_ROOT"
export COMPOSE_PROFILES="sparql,hub"              # the profiles from step 2
opc() {
  docker compose \
    -f infra/open-pulse-stack/docker-compose.yml \
    -f infra/open-pulse-stack/docker-compose.cli.yml \
    --env-file infra/.env "$@"
}
# With GrimoireLab, add:  -f infra/open-pulse-stack/docker-compose.grimoirelab.yml

opc config --quiet && echo "config ok"            # validates without printing secrets
opc pull
opc up -d
opc ps
```

`docker-compose.cli.yml` adds the `open-pulse-cli` orchestrator container, which
holds the Docker socket so pipelines can be run with `scripts/op`. Leave that
`-f` line out if you do not want a container with socket access; the stack
itself does not need it.

After the first `up`, the wrapper also works, and adopts the project the raw
command created:

```bash
./scripts/op deploy ps
./scripts/op health
```

## 7. Exposure and hardening

By default every published port listens on all interfaces, over plain HTTP,
protected only by the credentials from step 3.

- **Private host (laptop, VPN, internal network):** nothing more is required.
- **Host reachable from the internet:** do not rely on a host firewall such as
  `ufw` — Docker's published ports bypass it. Restrict the ports at the network
  edge (cloud security group, upstream firewall) so that only 80/443 are public,
  then enable the TLS proxy:
  1. Point a DNS name at the host.
  2. Edit `infra/services/edge-proxy/Caddyfile`: replace the site address and
     the `email` with the operator's own. The file ships with the reference
     deployment's values.
  3. `set_env HUB_PUBLIC_HOST <dns-name>`, add `edge` to `COMPOSE_PROFILES`,
     `opc up -d`. Caddy obtains a Let's Encrypt certificate over port 80.
- `HUB_AUTH` can start, stop and exec into every container through the Docker
  socket: treat it as root on the host. Give dashboards and scripts
  `HUB_AUTH_READER`. For a public read-only instance set `HUB_READONLY=true`.
- Keep `SPARQL_READ_AUTH_PATHS` at its default; `__off__` makes SPARQL reads
  anonymous.
- Do not enable `orchestration` (Portainer) on a public host unless it is used.
- Pin every image to a tag or digest for production (`OPEN_PULSE_IMAGE`,
  `CRAWLER_IMAGE`, `EXTRACTOR_IMAGE`, `GIMIE_API_IMAGE`).

## 8. Verify

```bash
opc ps                                              # every service Up / healthy
docker inspect -f '{{.State.Health.Status}}' neo4j-open-pulse
curl -fsS -o /dev/null -w '%{http_code}\n' "http://localhost:${HUB_PORT:-9090}/healthz"
curl -fsS -o /dev/null -w '%{http_code}\n' "http://localhost:${SPARQL_PROXY_PORT:-7878}/healthz"
docker logs --since 10m neo4j-open-pulse 2>&1 | grep -iE 'error|warn' | tail
```

Expected: `healthy`, `200`, `200`. Then open the hub at
`http://<host>:<HUB_PORT>` and log in.

Report to the operator: which profiles are running, the URLs, **where** the
credentials are (`infra/.env`, by variable name — not their values), the data
directory, and anything from this file you skipped.

## 9. Running a pipeline (optional)

```bash
mkdir -p data/quests
cp config/quest.example.yml data/quests/quest.first.yml     # then edit seeds
./scripts/op quest start -c quest.first
```

## 10. Day-2

| Task | Command |
|---|---|
| Status | `opc ps` |
| Logs | `docker logs -f --tail 100 <container>` |
| Apply an `infra/.env` change | `opc up -d` (recreates only what changed) |
| Update images | `opc pull && opc up -d` |
| Stop, keep data | `opc down` |
| Back up a service | stop it, copy `data/<service>` with a throwaway container, start it |

```bash
# Backup that works without sudo (data dirs are owned by container uids)
docker stop neo4j-open-pulse
docker run --rm -v "$OP_ROOT/data/neo4j:/s:ro" -v "/backups/neo4j-$(date +%F):/d" \
  alpine sh -c 'cp -a /s/. /d/ && sync'
docker start neo4j-open-pulse
```

**Before a database image upgrade** (Neo4j, Oxigraph, MariaDB, OpenSearch) take
that backup first and keep it untouched. Store upgrades are one-way: once the
new version has opened the data, the old version cannot.

**Rotating a password:** change it in the service first where the service
stores it (Neo4j: `ALTER CURRENT USER SET PASSWORD`; SPARQL: rerun
`scripts/fix-data-perms.sh --sparql-users` after editing `SPARQL_AUTH`), then
update `infra/.env`, then `opc up -d`.

## Portainer instead of the command line

- **Recommended:** deploy as above and add the `orchestration` profile.
  Portainer then shows the stack and lets you inspect, restart and read logs;
  the files on disk remain the source of truth.
- **Portainer-managed stack** (Stacks → Add stack): the compose files bind-mount
  files by relative path, which Portainer resolves inside its own data volume.
  Keep the files on the host at `$OP_ROOT`, replace the relative binds with
  absolute paths in an override file, load `infra/.env` through "Load variables
  from .env file", set `COMPOSE_PROFILES` as a stack variable, and name the
  stack `open-pulse-stack`. Rehearse this on a non-production host first.

## Existing deployments

Every container has a fixed name, so a host can be driven under one compose
project only. Before running `up` on a host that already has Open Pulse
containers:

```bash
docker inspect neo4j-open-pulse -f \
  '{{index .Config.Labels "com.docker.compose.project"}} {{index .Config.Labels "com.docker.compose.project.working_dir"}}'
```

- `open-pulse-stack` → created by the raw `docker compose` command in step 6.
  Keep using it from the same directory.
- `open-pulse` → created by `scripts/op deploy up`. Keep using the wrapper, or
  add `-p open-pulse` to the `opc` function.
- `scripts/op deploy` picks up whichever of the two exists. Force a name with
  `OPEN_PULSE_COMPOSE_PROJECT`.

Never run `down -v`, delete `data/`, or re-seed `infra/.env` on a host with
existing data without the operator's explicit confirmation.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `HUB_AUTH must be set in infra/.env` | Step 3.2 skipped for the hub profile. |
| `denied` / `unauthorized` on pull | Private image: step 4. A stale `docker login` also causes this for public images — `docker logout ghcr.io`. |
| `manifest unknown` for crawler / extractor | No `:latest` tag: pin `CRAWLER_IMAGE` / `EXTRACTOR_IMAGE`. |
| SPARQL proxy: `reading import file /etc/caddy/users: is a directory` | Step 5, `--sparql-users`. |
| A service restarts with `Permission denied` | Step 5, `fix-data-perms.sh`. |
| `permission denied … docker.sock` in hub / cli | `DOCKER_GID` wrong (step 3.1). |
| `container name … is already in use` | Second compose project on the same host: "Existing deployments". |
| Data appears under `infra/open-pulse-stack/data` | `OPEN_PULSE_DATA_DIR` is relative; make it absolute and move the data. |
| OpenSearch exits at start | `vm.max_map_count` too low, or the admin password does not meet the complexity rule. |
| Extractor worker killed mid-run | Out of memory: raise `EXTRACTOR_MEM_LIMIT`, run the metadata step with one worker. |
| Hub quick links point at `localhost` | Set `HUB_PUBLIC_HOST` and the `HUB_*_BROWSER_URL` values (step 3.4). |

More detail: `docs/development/operations/deployment.md` in the repository, and
<https://openpulse.science>.
