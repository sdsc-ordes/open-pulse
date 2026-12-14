#!/usr/bin/env bash
# Back up the stateful stores of the Open Pulse stack — safe to run against
# a RUNNING stack (cron-able). Nothing is stopped unless you ask for it.
#
# Archives land in BACKUP_DIR as <store>-YYYY-MM-DD.<ext>[.gpg]:
#
#   oxigraph        oxigraph-DATE.nq.zst       online logical dump over HTTP:
#                                              GET <sparql>/store → N-Quads
#                                              (all graphs). Streamed, never
#                                              staged on disk — hence .nq.zst
#                                              rather than a tar. Restore:
#                                              POST it back to /store, or
#                                              `oxigraph load`.
#   hub             hub-DATE.tar.zst           hub app.db, taken with SQLite's
#                                              online backup API (`sqlite3
#                                              .backup`, or python3's sqlite3
#                                              module when the CLI is missing).
#   quest-configs   quest-configs-DATE.tar.zst the run-quest YAMLs.
#   grimoirelab-conf grimoirelab-conf-DATE.tar.zst  projects-conf/ (live
#                                              projects.json + rendered
#                                              setup.cfg — contains secrets).
#   neo4j           neo4j-DATE.tar.zst         ONLY with --stop-neo4j, see below.
#
# Neo4j: a tar of the live data directory is NOT a backup — the store files
# are written concurrently and the copy is usually unrecoverable. Community
# edition has no online backup; a consistent one needs
# `neo4j-admin database dump` with the database STOPPED. So Neo4j is skipped
# (with a warning) unless you pass --stop-neo4j, which stops the container,
# dumps the `neo4j` and `system` databases with a throw-away container of
# the same image, and starts the container again (also on failure).
# Expect a few minutes of graph downtime.
#
# Not covered: OpenSearch / MariaDB (GrimoireLab can re-collect them),
# the extractor caches and Qdrant (rebuildable caches).
#
# Encryption is mandatory unless --no-encrypt is given:
#   BACKUP_PASSPHRASE_FILE=<file>   gpg symmetric (AES256); file mode 600/400
#   BACKUP_GPG_RECIPIENT=<key> or --recipient <key>   gpg public-key
#
# Usage: scripts/backup.sh [--dry-run] [--stop-neo4j] [--no-encrypt]
#                          [--recipient KEY] [--stores a,b,...] [--help]
#
# Environment (all optional; unset values are looked up — by name, the file
# is never sourced — in BACKUP_ENV_FILE, default <repo>/infra/.env):
#   BACKUP_DIR             default <repo>/../backups
#   BACKUP_RETENTION_DAYS  default 30; 0 keeps everything. For each store
#                          that was backed up successfully in this run, its
#                          older archives (this script's naming only) are
#                          deleted. A store that was skipped or failed is
#                          never pruned.
#   BACKUP_SPARQL_URL      default http://localhost:${SPARQL_PROXY_PORT:-7878}
#   SPARQL_AUTH            `user/password` (repo convention) for the dump
#   OPEN_PULSE_DATA_DIR    default <repo>/data
#   GRIMOIRE_DATA_DIR      default $OPEN_PULSE_DATA_DIR/grimoirelab
#   OPEN_PULSE_QUEST_DIR   default $OPEN_PULSE_DATA_DIR/quests
#   NEO4J_CONTAINER        default neo4j-open-pulse
#
# Crontab example (daily 01:30, symmetric encryption):
#   30 1 * * * BACKUP_PASSPHRASE_FILE=$HOME/.config/open-pulse/backup.pass /path/to/repo/scripts/backup.sh >> /var/log/open-pulse-backup.log 2>&1
#
# Exit status: 0 all requested stores done (skips are not failures) ·
#              1 at least one store failed · 2 usage / configuration error.
set -euo pipefail
umask 077

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ALL_STORES="oxigraph hub quest-configs grimoirelab-conf neo4j"

DRY_RUN=0
STOP_NEO4J=0
ENCRYPT=1
STORES="$ALL_STORES"
RECIPIENT="${BACKUP_GPG_RECIPIENT:-}"

log() { echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) [backup] $*"; }
warn() { echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) [backup] WARNING: $*" >&2; }
die() {
  echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) [backup] ERROR: $*" >&2
  exit 2
}
usage() { sed -n '2,/^set -euo pipefail$/p' "${BASH_SOURCE[0]}" | sed '$d; s/^# \{0,1\}//'; }

while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=1 ;;
    --stop-neo4j) STOP_NEO4J=1 ;;
    --no-encrypt) ENCRYPT=0 ;;
    --recipient)
      [ $# -ge 2 ] || die "--recipient needs a key id / e-mail"
      RECIPIENT="$2"
      shift
      ;;
    --recipient=*) RECIPIENT="${1#*=}" ;;
    --stores)
      [ $# -ge 2 ] || die "--stores needs a comma-separated list"
      STORES="${2//,/ }"
      shift
      ;;
    --stores=*)
      STORES="${1#*=}"
      STORES="${STORES//,/ }"
      ;;
    -h | --help)
      usage
      exit 0
      ;;
    *) die "unknown argument: $1 (see --help)" ;;
  esac
  shift
done

for s in $STORES; do
  case " $ALL_STORES " in
    *" $s "*) ;;
    *) die "unknown store '$s' (known: $ALL_STORES)" ;;
  esac
done

# ── configuration ──────────────────────────────────────────────────────────
ENV_FILE="${BACKUP_ENV_FILE:-$REPO_ROOT/infra/.env}"

# env_lookup NAME — value of NAME from ENV_FILE (last assignment wins,
# surrounding quotes stripped). The file is parsed, never sourced.
env_lookup() {
  local name="$1" line value=""
  [ -r "$ENV_FILE" ] || return 0
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in
      "$name="*) value="${line#*=}" ;;
    esac
  done <"$ENV_FILE"
  value="${value%$'\r'}"
  case "$value" in
    \"*\") value="${value#\"}" value="${value%\"}" ;;
    \'*\') value="${value#\'}" value="${value%\'}" ;;
  esac
  printf '%s' "$value"
}

# setting NAME DEFAULT — environment, else ENV_FILE, else DEFAULT.
setting() {
  local name="$1" default="$2" value="${!1:-}"
  [ -n "$value" ] || value="$(env_lookup "$name")"
  printf '%s' "${value:-$default}"
}

abs_path() { # relative paths are taken relative to the repo root
  case "$1" in
    /*) printf '%s' "$1" ;;
    *) printf '%s' "$REPO_ROOT/$1" ;;
  esac
}

BACKUP_DIR="${BACKUP_DIR:-$REPO_ROOT/../backups}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-30}"
[[ "$RETENTION_DAYS" =~ ^[0-9]+$ ]] || die "BACKUP_RETENTION_DAYS must be a whole number, got '$RETENTION_DAYS'"

DATA_DIR="$(abs_path "$(setting OPEN_PULSE_DATA_DIR "$REPO_ROOT/data")")"
GRIMOIRE_DIR="$(abs_path "$(setting GRIMOIRE_DATA_DIR "$DATA_DIR/grimoirelab")")"
QUEST_DIR="$(abs_path "$(setting OPEN_PULSE_QUEST_DIR "$DATA_DIR/quests")")"
SPARQL_URL="${BACKUP_SPARQL_URL:-http://localhost:$(setting SPARQL_PROXY_PORT 7878)}"
SPARQL_URL="${SPARQL_URL%/}"
SPARQL_AUTH_VALUE="$(setting SPARQL_AUTH "")"
NEO4J_CONTAINER="${NEO4J_CONTAINER:-neo4j-open-pulse}"
HUB_DB="$DATA_DIR/hub/app.db"

DATE="$(date +%Y-%m-%d)"
SUFFIX=""
PASSPHRASE_FILE="${BACKUP_PASSPHRASE_FILE:-}"
if [ "$ENCRYPT" -eq 1 ]; then
  SUFFIX=".gpg"
  if [ -n "$RECIPIENT" ]; then
    ENC_MODE="recipient"
  elif [ -n "$PASSPHRASE_FILE" ]; then
    ENC_MODE="symmetric"
    [ -r "$PASSPHRASE_FILE" ] || die "BACKUP_PASSPHRASE_FILE=$PASSPHRASE_FILE is not readable"
    [ -s "$PASSPHRASE_FILE" ] || die "BACKUP_PASSPHRASE_FILE=$PASSPHRASE_FILE is empty"
    pass_mode="$(stat -c '%a' "$PASSPHRASE_FILE")"
    case "$pass_mode" in
      600 | 400) ;;
      *) die "$PASSPHRASE_FILE has mode $pass_mode — run: chmod 600 $PASSPHRASE_FILE" ;;
    esac
  else
    die "refusing to write unencrypted archives: set BACKUP_PASSPHRASE_FILE, or BACKUP_GPG_RECIPIENT / --recipient, or pass --no-encrypt explicitly"
  fi
  command -v gpg >/dev/null || die "gpg is required for encryption (or pass --no-encrypt)"
else
  ENC_MODE="none"
  warn "--no-encrypt: archives will be written in CLEAR TEXT (they contain credentials)"
fi
command -v zstd >/dev/null || die "zstd is required"

# ── plumbing ───────────────────────────────────────────────────────────────
STAGING=""
NEO4J_NEEDS_START=0
cleanup() {
  if [ "$NEO4J_NEEDS_START" -eq 1 ]; then
    warn "starting $NEO4J_CONTAINER again after an interrupted backup"
    docker start "$NEO4J_CONTAINER" >/dev/null || warn "could not start $NEO4J_CONTAINER — START IT BY HAND"
  fi
  if [ -n "$STAGING" ] && [ -d "$STAGING" ]; then
    rm -rf -- "$STAGING"
  fi
  if [ -d "$BACKUP_DIR" ]; then
    find "$BACKUP_DIR" -maxdepth 1 -type f -name "*.partial.$$" -delete 2>/dev/null || true
  fi
}
trap cleanup EXIT
trap 'exit 130' INT TERM

# seal OUT — read a stream on stdin, compress + (maybe) encrypt it into OUT.
# Written to a .partial file first so an interrupted run never leaves
# something that looks like a finished archive.
seal() {
  local out="$1" tmp="$1.partial.$$"
  case "$ENC_MODE" in
    symmetric)
      zstd -q -T0 -c | gpg --batch --yes --quiet --pinentry-mode loopback \
        --passphrase-file "$PASSPHRASE_FILE" --symmetric --cipher-algo AES256 -o "$tmp"
      ;;
    recipient)
      zstd -q -T0 -c | gpg --batch --yes --quiet --trust-model always \
        --encrypt --recipient "$RECIPIENT" -o "$tmp"
      ;;
    none) zstd -q -T0 -c >"$tmp" ;;
  esac
  [ -s "$tmp" ] || {
    rm -f -- "$tmp"
    return 1
  }
  mv -f -- "$tmp" "$out"
}

archive_path() { printf '%s/%s-%s.%s%s' "$BACKUP_DIR" "$1" "$DATE" "$2" "$SUFFIX"; }

done_stores=""
failed_stores=""
skipped_stores=""
mark_done() {
  done_stores="$done_stores $1"
  log "$1: wrote $2 ($(du -h "$2" | cut -f1))"
}
mark_failed() {
  failed_stores="$failed_stores $1"
  warn "$1: FAILED — $2"
}
mark_skipped() {
  skipped_stores="$skipped_stores $1"
  warn "$1: skipped — $2"
}

# tar_store STORE DIR MEMBER... — tar MEMBERs (relative to DIR) into the archive.
tar_store() {
  local store="$1" dir="$2" out
  shift 2
  out="$(archive_path "$store" tar.zst)"
  if [ "$DRY_RUN" -eq 1 ]; then
    log "[dry-run] $store: tar -C $dir $* | zstd | ${ENC_MODE} → $out"
    return 0
  fi
  if tar -C "$dir" -cf - -- "$@" | seal "$out"; then
    mark_done "$store" "$out"
  else
    mark_failed "$store" "tar/compress/encrypt pipeline failed"
  fi
}

# ── stores ─────────────────────────────────────────────────────────────────
backup_oxigraph() {
  local out curl_args
  out="$(archive_path oxigraph nq.zst)"
  # Graph Store Protocol without ?graph / ?default = the whole dataset;
  # N-Quads keeps the named graphs.
  curl_args=(--fail --silent --show-error --location --max-time 14400
    -H "Accept: application/n-quads" "$SPARQL_URL/store")
  if [ "$DRY_RUN" -eq 1 ]; then
    log "[dry-run] oxigraph: GET $SPARQL_URL/store (Accept: application/n-quads, auth: $([ -n "$SPARQL_AUTH_VALUE" ] && echo yes || echo none)) | zstd | ${ENC_MODE} → $out"
    return 0
  fi
  command -v curl >/dev/null || {
    mark_skipped oxigraph "curl is not installed"
    return 0
  }
  local user pass escaped
  if [ -n "$SPARQL_AUTH_VALUE" ]; then
    # Repo convention: SPARQL_AUTH=user/password. Passed through a curl
    # config on fd 3 so the password is not visible in the process list.
    user="${SPARQL_AUTH_VALUE%%/*}"
    pass="${SPARQL_AUTH_VALUE#*/}"
    escaped="$user:$pass"
    escaped="${escaped//\\/\\\\}"
    escaped="${escaped//\"/\\\"}"
    if curl --config /dev/fd/3 "${curl_args[@]}" 3<<<"user = \"$escaped\"" | seal "$out"; then
      mark_done oxigraph "$out"
    else
      rm -f -- "$out.partial.$$"
      mark_failed oxigraph "HTTP dump from $SPARQL_URL/store failed"
    fi
  elif curl "${curl_args[@]}" | seal "$out"; then
    mark_done oxigraph "$out"
  else
    rm -f -- "$out.partial.$$"
    mark_failed oxigraph "HTTP dump from $SPARQL_URL/store failed"
  fi
}

backup_hub() {
  local out snapshot
  out="$(archive_path hub tar.zst)"
  if [ ! -f "$HUB_DB" ]; then
    mark_skipped hub "$HUB_DB does not exist"
    return 0
  fi
  local tool=""
  if command -v sqlite3 >/dev/null; then
    tool="sqlite3"
  elif command -v python3 >/dev/null && python3 -c 'import sqlite3' 2>/dev/null; then
    tool="python3"
  else
    mark_skipped hub "neither the sqlite3 CLI nor python3 is available for an online backup (a plain copy of a live SQLite file is not safe)"
    return 0
  fi
  if [ "$DRY_RUN" -eq 1 ]; then
    log "[dry-run] hub: $tool online backup of $HUB_DB → tar | zstd | ${ENC_MODE} → $out"
    return 0
  fi
  mkdir -p "$STAGING/hub"
  snapshot="$STAGING/hub/app.db"
  if [ "$tool" = "sqlite3" ]; then
    sqlite3 "file:$HUB_DB?mode=ro" ".timeout 30000" ".backup '$snapshot'" || {
      mark_failed hub "sqlite3 .backup failed"
      return 0
    }
  else
    python3 - "$HUB_DB" "$snapshot" <<'PY' || {
import sqlite3
import sys

src = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True, timeout=30)
dst = sqlite3.connect(sys.argv[2])
with dst:
    src.backup(dst)
dst.close()
src.close()
PY
      mark_failed hub "python3 sqlite3 backup failed"
      return 0
    }
  fi
  if tar -C "$STAGING/hub" -cf - app.db | seal "$out"; then
    mark_done hub "$out"
  else
    mark_failed hub "tar/compress/encrypt pipeline failed"
  fi
  rm -rf -- "$STAGING/hub"
}

backup_quest_configs() {
  if [ ! -d "$QUEST_DIR" ]; then
    mark_skipped quest-configs "$QUEST_DIR does not exist"
    return 0
  fi
  tar_store quest-configs "$(dirname "$QUEST_DIR")" "$(basename "$QUEST_DIR")"
}

backup_grimoirelab_conf() {
  if [ ! -d "$GRIMOIRE_DIR/projects-conf" ]; then
    mark_skipped grimoirelab-conf "$GRIMOIRE_DIR/projects-conf does not exist"
    return 0
  fi
  # Everything, secrets included (setup.cfg) — that is why encryption is on
  # by default.
  tar_store grimoirelab-conf "$GRIMOIRE_DIR" projects-conf
}

backup_neo4j() {
  local out image owner dump_dir db
  out="$(archive_path neo4j tar.zst)"
  if [ "$STOP_NEO4J" -ne 1 ]; then
    mark_skipped neo4j "a consistent Neo4j (community) backup needs the database stopped; re-run with --stop-neo4j in a maintenance window. The live data dir is deliberately NOT tarred"
    return 0
  fi
  if [ ! -d "$DATA_DIR/neo4j/data" ]; then
    mark_skipped neo4j "$DATA_DIR/neo4j/data does not exist"
    return 0
  fi
  if [ "$DRY_RUN" -eq 1 ]; then
    log "[dry-run] neo4j: docker stop $NEO4J_CONTAINER → neo4j-admin database dump (neo4j, system) in a throw-away container of the same image, data dir $DATA_DIR/neo4j/data → docker start $NEO4J_CONTAINER → tar | zstd | ${ENC_MODE} → $out"
    return 0
  fi
  command -v docker >/dev/null || {
    mark_skipped neo4j "docker is not installed"
    return 0
  }
  image="$(docker inspect --format '{{.Config.Image}}' "$NEO4J_CONTAINER" 2>/dev/null)" || {
    mark_skipped neo4j "container $NEO4J_CONTAINER not found"
    return 0
  }
  # Run the dump as whoever owns the store files, so nothing in the data
  # dir changes owner. The dump target is a scratch dir only that container
  # can reach (its parent, $STAGING, is 0700).
  owner="$(stat -c '%u:%g' "$DATA_DIR/neo4j/data/databases" 2>/dev/null || stat -c '%u:%g' "$DATA_DIR/neo4j/data")"
  dump_dir="$STAGING/neo4j"
  mkdir -p "$dump_dir"
  chmod 0777 "$dump_dir"

  log "neo4j: stopping $NEO4J_CONTAINER"
  NEO4J_NEEDS_START=1
  docker stop --time 120 "$NEO4J_CONTAINER" >/dev/null || {
    mark_failed neo4j "could not stop $NEO4J_CONTAINER"
    return 0
  }
  local ok=1
  for db in neo4j system; do
    docker run --rm --network none --user "$owner" --entrypoint neo4j-admin \
      -v "$DATA_DIR/neo4j/data:/data" -v "$dump_dir:/dumps" \
      "$image" database dump "$db" --to-path=/dumps --overwrite-destination=true || ok=0
  done
  log "neo4j: starting $NEO4J_CONTAINER"
  if docker start "$NEO4J_CONTAINER" >/dev/null; then
    NEO4J_NEEDS_START=0
  else
    warn "could not start $NEO4J_CONTAINER — START IT BY HAND"
  fi
  if [ "$ok" -ne 1 ] || [ ! -s "$dump_dir/neo4j.dump" ]; then
    mark_failed neo4j "neo4j-admin database dump failed"
    return 0
  fi
  if tar -C "$dump_dir" -cf - . | seal "$out"; then
    mark_done neo4j "$out"
  else
    mark_failed neo4j "tar/compress/encrypt pipeline failed"
  fi
  rm -rf -- "$dump_dir"
}

# prune STORE — delete this script's archives of STORE older than the
# retention. Strict name match: <store>-YYYY-MM-DD.(tar|nq).zst[.gpg].
prune() {
  local store="$1" file base
  [ "$RETENTION_DAYS" -gt 0 ] || return 0
  while IFS= read -r -d '' file; do
    base="$(basename "$file")"
    [[ "$base" =~ ^${store}-[0-9]{4}-[0-9]{2}-[0-9]{2}\.(tar|nq)\.zst(\.gpg)?$ ]] || continue
    if [ "$DRY_RUN" -eq 1 ]; then
      log "[dry-run] retention: would delete $file"
    else
      rm -f -- "$file"
      log "retention: deleted $file"
    fi
  done < <(find "$BACKUP_DIR" -maxdepth 1 -type f -name "${store}-*" -mtime "+$RETENTION_DAYS" -print0 2>/dev/null)
}

# ── run ────────────────────────────────────────────────────────────────────
log "start — stores: $STORES · dir: $BACKUP_DIR · encryption: $ENC_MODE · retention: ${RETENTION_DAYS}d$([ "$DRY_RUN" -eq 1 ] && echo ' · DRY RUN')"

if [ "$DRY_RUN" -eq 0 ]; then
  mkdir -p "$BACKUP_DIR"
  STAGING="$(mktemp -d "$BACKUP_DIR/.staging.XXXXXX")"
fi

for s in $STORES; do
  case "$s" in
    oxigraph) backup_oxigraph ;;
    hub) backup_hub ;;
    quest-configs) backup_quest_configs ;;
    grimoirelab-conf) backup_grimoirelab_conf ;;
    neo4j) backup_neo4j ;;
  esac
done

if [ "$DRY_RUN" -eq 1 ]; then
  # Show what retention would remove if every non-skipped store succeeded.
  for s in $STORES; do
    case " $skipped_stores " in
      *" $s "*) ;;
      *) [ -d "$BACKUP_DIR" ] && prune "$s" ;;
    esac
  done
else
  for s in $done_stores; do prune "$s"; done
fi

log "done — ok:${done_stores:- none} · skipped:${skipped_stores:- none} · failed:${failed_stores:- none}"
[ -z "$failed_stores" ] || exit 1
