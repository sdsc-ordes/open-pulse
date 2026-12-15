#!/usr/bin/env bash
#
# Operational tuning for the single-node OpenSearch of this stack.
# Idempotent — safe to re-run at any time (prepare-opensearch.sh runs it on
# every stack start; it can also be run on its own, e.g. from cron, for the
# audit-log retention step).
#
#   1. Replicas. A single node can never allocate a replica, so with the
#      default `number_of_replicas: 1` every index stays yellow forever.
#      - new indices:      persistent cluster setting
#                          `cluster.default_number_of_replicas: 0`
#      - existing indices: `index.number_of_replicas: 0` on every index that
#                          still asks for replicas.
#      Skipped unless the cluster really has exactly one data node (or
#      OPENSEARCH_FORCE_ZERO_REPLICAS=true). Disable: OPENSEARCH_ZERO_REPLICAS=false.
#
#   2. Audit log noise. The security plugin audits the transport layer by
#      default; here that produced ~1M `INDEX_EVENT` documents a day (23 GB).
#      We read the live audit config (GET _plugins/_security/api/audit),
#      change ONLY `audit.enable_transport` and
#      `audit.disabled_transport_categories`, and PUT the result back
#      (PUT _plugins/_security/api/audit/config). REST-layer auditing —
#      including FAILED_LOGIN — is not touched.
#      Knobs: AUDIT_ENABLE_TRANSPORT (default false),
#             AUDIT_DISABLED_TRANSPORT_CATEGORIES (space/comma separated, added
#             to whatever is already disabled; default
#             "AUTHENTICATED GRANTED_PRIVILEGES INDEX_EVENT"),
#             AUDIT_TUNING=false to leave the audit config alone.
#
#   3. Audit log retention. Deletes daily `security-auditlog-YYYY.MM.DD`
#      indices older than AUDITLOG_RETENTION_DAYS (default 14; 0 disables).
#      Only names matching exactly that pattern are ever deleted.
#
# Each step is best-effort: a failure is reported and the next step still
# runs. Exit status is 1 if any step failed, 0 otherwise.

set -euo pipefail

OPENSEARCH_URL="${OPENSEARCH_URL:?OPENSEARCH_URL is required}"
OPENSEARCH_USERNAME="${OPENSEARCH_USERNAME:?OPENSEARCH_USERNAME is required}"
OPENSEARCH_PASSWORD="${OPENSEARCH_PASSWORD:?OPENSEARCH_PASSWORD is required}"

OPENSEARCH_ZERO_REPLICAS="${OPENSEARCH_ZERO_REPLICAS:-true}"
OPENSEARCH_FORCE_ZERO_REPLICAS="${OPENSEARCH_FORCE_ZERO_REPLICAS:-false}"
AUDIT_TUNING="${AUDIT_TUNING:-true}"
AUDIT_ENABLE_TRANSPORT="${AUDIT_ENABLE_TRANSPORT:-false}"
AUDIT_DISABLED_TRANSPORT_CATEGORIES="${AUDIT_DISABLED_TRANSPORT_CATEGORIES:-AUTHENTICATED GRANTED_PRIVILEGES INDEX_EVENT}"
AUDITLOG_RETENTION_DAYS="${AUDITLOG_RETENTION_DAYS:-14}"
AUDITLOG_INDEX_PREFIX="${AUDITLOG_INDEX_PREFIX:-security-auditlog-}"

failures=0

log() { echo "tune_opensearch: $*"; }
warn() {
  echo "tune_opensearch: WARNING: $*" >&2
  failures=$((failures + 1))
}

# os_api METHOD PATH [JSON_BODY] — prints the response body, fails on HTTP >= 400.
os_api() {
  local method="$1" path="$2" body="${3:-}"
  local args=(--fail-with-body --silent --show-error --insecure
    -u "${OPENSEARCH_USERNAME}:${OPENSEARCH_PASSWORD}"
    -X "${method}" "${OPENSEARCH_URL}${path}")
  if [[ -n "${body}" ]]; then
    args+=(-H "Content-Type: application/json" -d "${body}")
  fi
  curl "${args[@]}"
}

is_true() {
  case "${1,,}" in
    1 | true | yes | on) return 0 ;;
    *) return 1 ;;
  esac
}

# ── 1. replicas ────────────────────────────────────────────────────────────
zero_replicas() {
  local data_nodes current index rep changed=0

  data_nodes="$(os_api GET "/_cluster/health" | jq -r '.number_of_data_nodes')" || {
    warn "could not read cluster health; leaving replica settings alone"
    return 0
  }
  if [[ "${data_nodes}" != "1" ]] && ! is_true "${OPENSEARCH_FORCE_ZERO_REPLICAS}"; then
    log "cluster has ${data_nodes} data nodes — not forcing replicas to 0"
    return 0
  fi

  current="$(os_api GET "/_cluster/settings?flat_settings=true" |
    jq -r '.persistent["cluster.default_number_of_replicas"] // ""')" || current=""
  if [[ "${current}" == "0" ]]; then
    log "cluster.default_number_of_replicas already 0"
  elif os_api PUT "/_cluster/settings" \
    '{"persistent":{"cluster.default_number_of_replicas":0}}' >/dev/null; then
    log "set persistent cluster.default_number_of_replicas=0 (new indices)"
  else
    warn "could not set cluster.default_number_of_replicas"
  fi

  # Existing indices that still ask for replicas. One request per index so a
  # protected index cannot fail the whole batch.
  while read -r index rep; do
    [[ -n "${index}" ]] || continue
    [[ "${rep}" =~ ^[0-9]+$ ]] || continue
    ((rep > 0)) || continue
    if os_api PUT "/${index}/_settings" '{"index":{"number_of_replicas":0}}' >/dev/null; then
      changed=$((changed + 1))
    else
      warn "could not set number_of_replicas=0 on ${index}"
    fi
  done < <(os_api GET "/_cat/indices?h=index,rep&expand_wildcards=all&format=json" |
    jq -r '.[] | "\(.index) \(.rep)"' || true)
  log "set number_of_replicas=0 on ${changed} existing indices"
}

# ── 2. audit config ────────────────────────────────────────────────────────
tune_audit() {
  local response current desired categories_json enable_json

  response="$(os_api GET "/_plugins/_security/api/audit")" || {
    warn "could not read the audit config (is the security plugin enabled, and is ${OPENSEARCH_USERNAME} a security admin?)"
    return 0
  }
  # The GET wraps the settings: {"_readonly": [...], "config": {...}}.
  # The PUT takes the bare contents of "config".
  current="$(jq -ceS '.config | select(type == "object" and (.audit | type) == "object")' <<<"${response}")" || {
    warn "unexpected audit config shape; not touching it"
    return 0
  }

  if is_true "${AUDIT_ENABLE_TRANSPORT}"; then enable_json=true; else enable_json=false; fi
  categories_json="$(tr ', ' '\n' <<<"${AUDIT_DISABLED_TRANSPORT_CATEGORIES}" |
    jq -Rnc '[inputs | select(length > 0) | ascii_upcase]')"

  desired="$(jq -cS --argjson enable "${enable_json}" --argjson add "${categories_json}" '
      .audit.enable_transport = $enable
      | .audit.disabled_transport_categories =
          (((.audit.disabled_transport_categories // []) + $add) | unique)
    ' <<<"${current}")"

  # Compare ignoring the order of the category list (already `unique`-sorted
  # in `desired`).
  if [[ "$(jq -cS '.audit.disabled_transport_categories |= ((. // []) | unique)' <<<"${current}")" == "${desired}" ]]; then
    log "audit config already tuned (enable_transport=${enable_json})"
    return 0
  fi

  if os_api PUT "/_plugins/_security/api/audit/config" "${desired}" >/dev/null; then
    log "audit config updated: enable_transport=${enable_json}, disabled_transport_categories=$(jq -c '.audit.disabled_transport_categories' <<<"${desired}")"
  else
    warn "could not update the audit config"
  fi
}

# ── 3. audit log retention ─────────────────────────────────────────────────
prune_auditlog() {
  local cutoff index day deleted=0

  if ! [[ "${AUDITLOG_RETENTION_DAYS}" =~ ^[0-9]+$ ]]; then
    warn "AUDITLOG_RETENTION_DAYS='${AUDITLOG_RETENTION_DAYS}' is not a number; skipping retention"
    return 0
  fi
  if ((AUDITLOG_RETENTION_DAYS == 0)); then
    log "AUDITLOG_RETENTION_DAYS=0 — audit log retention disabled"
    return 0
  fi
  if ! [[ "${AUDITLOG_INDEX_PREFIX}" =~ ^[a-z0-9][a-z0-9_.-]*-$ ]]; then
    warn "AUDITLOG_INDEX_PREFIX='${AUDITLOG_INDEX_PREFIX}' looks unsafe; skipping retention"
    return 0
  fi

  # `date -d @epoch` works with both GNU date and busybox (alpine).
  cutoff="$(date -u -d "@$(($(date -u +%s) - AUDITLOG_RETENTION_DAYS * 86400))" +%Y.%m.%d)"

  while read -r index; do
    # Only daily indices named exactly <prefix>YYYY.MM.DD are candidates.
    [[ "${index}" == "${AUDITLOG_INDEX_PREFIX}"[0-9][0-9][0-9][0-9].[0-9][0-9].[0-9][0-9] ]] || continue
    day="${index#"${AUDITLOG_INDEX_PREFIX}"}"
    # YYYY.MM.DD sorts lexicographically.
    [[ "${day}" < "${cutoff}" ]] || continue
    if os_api DELETE "/${index}" >/dev/null; then
      log "deleted ${index} (older than ${AUDITLOG_RETENTION_DAYS} days)"
      deleted=$((deleted + 1))
    else
      warn "could not delete ${index}"
    fi
  done < <(os_api GET "/_cat/indices/${AUDITLOG_INDEX_PREFIX}*?h=index&format=json" |
    jq -r '.[].index' || true)
  log "audit log retention: deleted ${deleted} indices older than ${cutoff}"
}

# Stop the noise first, drop what is expired, then fix replicas on what is left.
if is_true "${AUDIT_TUNING}"; then tune_audit; else log "AUDIT_TUNING=false — skipping audit config"; fi
prune_auditlog
if is_true "${OPENSEARCH_ZERO_REPLICAS}"; then zero_replicas; else log "OPENSEARCH_ZERO_REPLICAS=false — skipping replica tuning"; fi

if ((failures > 0)); then
  echo "tune_opensearch: finished with ${failures} warning(s)" >&2
  exit 1
fi
log "done"
