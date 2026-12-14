#!/usr/bin/env bash

set -euo pipefail

OPENSEARCH_URL="${OPENSEARCH_URL:?OPENSEARCH_URL is required}"
OPENSEARCH_DASHBOARDS_URL="${OPENSEARCH_DASHBOARDS_URL:?OPENSEARCH_DASHBOARDS_URL is required}"
OPENSEARCH_USERNAME="${OPENSEARCH_USERNAME:?OPENSEARCH_USERNAME is required}"
OPENSEARCH_PASSWORD="${OPENSEARCH_PASSWORD:?OPENSEARCH_PASSWORD is required}"
SCRIPTS_DIR="${SCRIPTS_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
SIGILS_DIR="${SIGILS_DIR:-$(cd "${SCRIPTS_DIR}/../config/sigils" && pwd)}"
WAIT_INTERVAL_SECONDS="${WAIT_INTERVAL_SECONDS:-5}"
MAX_WAIT_ATTEMPTS="${MAX_WAIT_ATTEMPTS:-120}"
# Explicit allow-list, in run order. This used to be "every *.sh in this
# directory except a skip list", which silently picked up any script added
# later — including mordred-maintenance.sh, an infinite loop that would hang
# this one-shot before the sigils were uploaded. New one-shot steps must be
# added here on purpose.
#   tune_opensearch.sh             best-effort (replicas, audit log); a
#                                  failure is reported but does not abort
#   create_opensearch_reader.sh    read-only role + user for the hub
#   create_opensearch_aliases.sh   github_issues alias (skips if no index yet)
#   make_index_patterns.sh         Dashboards index patterns
#   upload_sigils_to_opensearch.sh Dashboards saved objects
BEST_EFFORT_SCRIPTS="${BEST_EFFORT_SCRIPTS-tune_opensearch.sh}"
RUN_SCRIPTS="${RUN_SCRIPTS-create_opensearch_aliases.sh create_opensearch_reader.sh make_index_patterns.sh upload_sigils_to_opensearch.sh}"

export OPENSEARCH_DASHBOARDS_URL OPENSEARCH_USERNAME OPENSEARCH_PASSWORD SIGILS_DIR

wait_for_service() {
  local service_name="$1"
  shift
  local attempt=1

  until "$@" >/dev/null 2>&1; do
    if (( attempt >= MAX_WAIT_ATTEMPTS )); then
      echo "Timed out waiting for ${service_name}" >&2
      exit 1
    fi

    echo "Waiting for ${service_name} (${attempt}/${MAX_WAIT_ATTEMPTS})..."
    sleep "${WAIT_INTERVAL_SECONDS}"
    attempt=$((attempt + 1))
  done
}

run_script() {
  local script_name="$1"
  local script_path="${SCRIPTS_DIR}/${script_name}"

  # Bare file names only — never a path out of SCRIPTS_DIR.
  if [[ "${script_name}" == */* || ! -f "${script_path}" ]]; then
    echo "Allow-listed script not found: ${script_path}" >&2
    return 1
  fi

  echo "Running ${script_name}"
  bash "${script_path}"
}

echo "Waiting for OpenSearch API at ${OPENSEARCH_URL}"
wait_for_service \
  "OpenSearch API" \
  curl --fail --silent --show-error --insecure \
  -u "${OPENSEARCH_USERNAME}:${OPENSEARCH_PASSWORD}" \
  "${OPENSEARCH_URL}/_cluster/health"

echo "Waiting for OpenSearch Dashboards API at ${OPENSEARCH_DASHBOARDS_URL}"
wait_for_service \
  "OpenSearch Dashboards API" \
  curl --fail --silent --show-error \
  -u "${OPENSEARCH_USERNAME}:${OPENSEARCH_PASSWORD}" \
  "${OPENSEARCH_DASHBOARDS_URL}/api/status"

export OPENSEARCH_URL

for script_name in ${BEST_EFFORT_SCRIPTS}; do
  if ! run_script "${script_name}"; then
    echo "WARNING: ${script_name} failed — continuing with the remaining steps" >&2
  fi
done

for script_name in ${RUN_SCRIPTS}; do
  run_script "${script_name}"
done

echo "prepare-opensearch: done"
