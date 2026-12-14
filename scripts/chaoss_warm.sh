#!/usr/bin/env bash
# Warm the hub's CHAOSS per-project metric cache so UI clicks are instant.
#
# Lists every GrimoireLab project and recomputes its full metric set with
# ?refresh=true (at the hub's default/all-time window), populating the
# in-process _PROJECT_CACHE. Intended to run weekly from cron — the cache TTL
# (CHAOSS_PROJECT_CACHE_TTL_S, default 8 days) outlasts the week so users always
# hit a warm cache. Heavy compute happens here, off-peak, not on the click.
#
# Credentials (required — there is deliberately NO built-in default, a stale
# baked-in password made this job fail silently for months):
#   CHAOSS_WARM_AUTH       HTTP Basic <user>:<pass>. The hub only checks the
#                          password; use the read-only one (HUB_AUTH_READER).
#   CHAOSS_WARM_AUTH_FILE  alternative: a file whose first line is
#                          <user>:<pass>. Must be mode 600 (or 400) — keeps
#                          the secret out of the crontab. Ignored when
#                          CHAOSS_WARM_AUTH is set.
# Other env overrides:
#   CHAOSS_WARM_BASE     base URL of the hub        (default http://localhost:7507)
#   CHAOSS_WARM_TIMEOUT  per-project curl timeout in seconds (default 600)
#
# Example crontab (Sundays 02:00):
#   0 2 * * 0 CHAOSS_WARM_AUTH_FILE=$HOME/.config/open-pulse/chaoss-warm.auth /path/to/repo/scripts/chaoss_warm.sh >> /var/log/chaoss-warm.log 2>&1
#
# Exit status: 0 ok · 1 hub unreachable / listing failed / nothing warmed ·
#              2 credential missing or unusable · 3 hub rejected the credential.
set -uo pipefail

BASE="${CHAOSS_WARM_BASE:-http://localhost:7507}"
TIMEOUT="${CHAOSS_WARM_TIMEOUT:-600}"
stamp() { date -u +%Y-%m-%dT%H:%M:%SZ; }
die() { # exit_code message
  echo "$(stamp) [chaoss-warm] ERROR: $2" >&2
  exit "$1"
}

AUTH="${CHAOSS_WARM_AUTH:-}"
if [ -z "$AUTH" ] && [ -n "${CHAOSS_WARM_AUTH_FILE:-}" ]; then
  [ -r "$CHAOSS_WARM_AUTH_FILE" ] ||
    die 2 "CHAOSS_WARM_AUTH_FILE=$CHAOSS_WARM_AUTH_FILE does not exist or is not readable"
  mode=$(stat -c '%a' "$CHAOSS_WARM_AUTH_FILE" 2>/dev/null || stat -f '%Lp' "$CHAOSS_WARM_AUTH_FILE")
  case "$mode" in
    600 | 400) ;;
    *) die 2 "$CHAOSS_WARM_AUTH_FILE has mode $mode; it holds a password — run: chmod 600 $CHAOSS_WARM_AUTH_FILE" ;;
  esac
  IFS= read -r AUTH <"$CHAOSS_WARM_AUTH_FILE" || true
  AUTH="${AUTH%$'\r'}"
  [ -n "$AUTH" ] || die 2 "$CHAOSS_WARM_AUTH_FILE is empty (expected <user>:<pass> on the first line)"
fi
[ -n "$AUTH" ] ||
  die 2 "no credential: set CHAOSS_WARM_AUTH='<user>:<pass>' or CHAOSS_WARM_AUTH_FILE=<file, mode 600> (the hub's read-only password, HUB_AUTH_READER, is enough)"
case "$AUTH" in
  *:*) ;;
  *) die 2 "credential must look like <user>:<pass> (the user name is free-form, e.g. warm:<password>)" ;;
esac

# Hand the credential to curl through a config file on stdin instead of
# `-u`, so the password never shows up in the process list.
curl_auth() {
  local escaped="${AUTH//\\/\\\\}"
  escaped="${escaped//\"/\\\"}"
  printf 'user = "%s"\n' "$escaped" | curl --config - "$@"
}

echo "$(stamp) [chaoss-warm] start — $BASE"

body_file="$(mktemp)"
trap 'rm -f "$body_file"' EXIT

# No -f here: we want the status code to tell "auth" from "down".
code=$(curl_auth -sSL -o "$body_file" -w '%{http_code}' --max-time 60 \
  "$BASE/api/v1/metrics/chaoss/projects")
curl_rc=$?
if [ "$curl_rc" -ne 0 ] || [ "$code" = "000" ]; then
  die 1 "could not reach the hub at $BASE (curl exit $curl_rc, HTTP ${code:-none}) — is it up, and is CHAOSS_WARM_BASE right?"
fi
case "$code" in
  200) ;;
  401 | 403)
    die 3 "hub answered HTTP $code listing projects — the credential was rejected (did HUB_AUTH / HUB_AUTH_READER change?)"
    ;;
  *)
    die 1 "hub answered HTTP $code listing projects: $(head -c 200 "$body_file" | tr '\n' ' ')"
    ;;
esac

projects=$(python3 -c 'import sys,json; [print(p["project"]) for p in json.load(open(sys.argv[1])).get("projects",[])]' "$body_file") ||
  die 1 "hub answered HTTP 200 but the project list was not the expected JSON"

ok=0
fail=0
for p in $projects; do
  code=$(curl_auth -sSL -o /dev/null -w '%{http_code}' --max-time "$TIMEOUT" \
    "$BASE/api/v1/metrics/chaoss/projects/$p/metrics?refresh=true" 2>/dev/null) || code="ERR(${code:-000})"
  if [ "$code" = "200" ]; then ok=$((ok + 1)); else fail=$((fail + 1)); fi
  echo "$(stamp) [chaoss-warm] $p -> $code"
done

echo "$(stamp) [chaoss-warm] done — warmed=$ok failed=$fail of $(echo "$projects" | wc -w)"
if [ "$ok" -eq 0 ] && [ "$fail" -gt 0 ]; then
  exit 1
fi
