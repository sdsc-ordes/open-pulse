---
name: grimoirelab-projects
description: Use when creating a GrimoireLab project and collecting/enriching its data (git commits + GitHub issues + PR review/merge) so CHAOSS metrics light up. Covers projects.json backend keys (git/github/github:pull), restarting Mordred, the sparql upload path, and the known enrichment hangs.
---

# GrimoireLab projects + data collection

GrimoireLab (Mordred) reads `data/grimoirelab/projects-conf/projects.json`
(mounted into the Mordred container) and collects + enriches each project's
sources into OpenSearch. CHAOSS metrics in the hub read those enriched indices.

## projects.json shape — one entry per backend key

```jsonc
"my-project": {
  "meta":        { "title": "My Project" },
  "git":         [ "https://github.com/owner/repo.git", … ],   // commits  → git_demo_enriched
  "github":      [ "https://github.com/owner/repo",     … ],   // issues   → github_demo_enriched
  "github:pull": [ "https://github.com/owner/repo",     … ]    // PRs+reviews → github-pull_enriched
}
```

The key **must match a `[backend]` section** in `setup.cfg`. The repo list is
known up-front for fixed seed sets; for **org seeds**, pull the org-owned repos
from the crawl graph after crawling, then build the lists.

### `github:pull` is required for PR/merge CHAOSS metrics

The plain `[github]` backend collects PRs only **as issues** (default
`category = issue`) — no `merged` / review fields. The `cr_*` metrics
(`cr_accepted`, `cr_declined`, `cr_duration`, `pr_time_to_close`, `cr_reviews`,
`self_merge`, `closure_ratio`) need the `[github:pull]` backend
(`category = pull_request`, index `github-pull_enriched`), which **already
exists in `setup.cfg`** but is idle unless a project routes repos to a
`"github:pull"` key. Add it, restart Mordred, re-collect.

## Create / update a project

Option A — **edit `projects.json` directly** (Mordred reads it; the
`projects-applier` is on-demand, so direct edits persist). Back it up first.

Option B — **hub API** (admin auth = `HUB_AUTH`):

```bash
AUTH='x:<HUB_AUTH>'    # token is the BASIC-auth password; username is ignored
# build wraps a repo list into an envelope — NOTE: only creates the `git` key.
curl -s -u "$AUTH" -H 'content-type: application/json' \
  http://hub:8000/api/projects/build \
  -d '{"title":"My Project","repos":["https://github.com/owner/repo.git", …]}'
# apply forwards a full projects.json envelope to the applier sidecar:
curl -s -u "$AUTH" -H 'content-type: application/json' \
  http://hub:8000/api/projects/apply \
  -d '{"projects_json": <envelope>, "applier_token":"<APPLIER_AUTH>"}'
```

`build` only emits `git`. On apply, the applier derives the `github:issue`,
`github:pull` and `github:repo` lists from the `git` list, so issue and PR
metrics follow without editing the envelope. A hand-edited `projects.json`
gets no such help: add the keys yourself.
The quest step `apply_grimoire_projects` does **owner-grouping** (one project
per owner), not a single named project.

## Restart Mordred to pick up changes

```bash
docker restart open-pulse-mordred
```

**Gotcha:** restart it by container name. `mordred` is a service of the
GrimoireLab overlay, so `docker compose restart mordred` only finds it when
that overlay file is passed with `-f`; without it compose answers
`no such service: mordred`. The `mordred-maintenance` sidecar also restarts
it once a day and rotates its log.

## Sending the GME/SPARQL data (separate from GrimoireLab)

GrimoireLab (OpenSearch) and the GME→Oxigraph path are independent stores. The
hub's CHAOSS metrics read **both**: Oxigraph (SPARQL: the crawl graph and the
extractor graphs) + OpenSearch
(`git_*_enriched`, `github_*_enriched`, `github-pull_enriched`). To get a
project's SPARQL signals, run the GME + `sparql_upload`
([extracting-metadata-gme](../extracting-metadata-gme/SKILL.md)); to get its
commit/issue/PR activity, wire the GrimoireLab backends above. (Never use
RAG/Qdrant for CHAOSS metrics — only SPARQL / OpenSearch.)

## Verify

```bash
# OpenSearch enriched counts (raw should ≈ enriched once collection+enrichment finish)
source infra/.env
curl -sk -u "admin:$OPENSEARCH_INITIAL_ADMIN_PASSWORD" \
  "https://localhost:9200/github-pull_enriched/_count"
# CHAOSS metric via the hub (reader token = HUB_AUTH_READER as the basic-auth password)
curl -s -u "x:$HUB_AUTH_READER" \
  "http://localhost:8000/api/v1/metrics/chaoss/projects/my-project/metrics/cr_accepted?refresh=true"
```

## Troubleshooting enrichment (seen in practice)

- **Enrichment idle at 0% CPU, no logs, after `collection phase finished`** — the
  identities phase is blocked on a recurring SortingHat `unify`-by-name job that
  hogs the single worker (~11 min/pass, 0 merges). It ignores `[sortinghat]
  matching` and regenerates if you delete the RQ job. **Fix:** set
  `[phases] identities = false` in `setup.cfg` + `docker restart
  open-pulse-mordred`. Re-enable once fixed upstream. Identity unification isn't
  needed for `cr_*`.
- **`[github:pull] Exception in Task Manager: Missing config for study:`** — the
  backend's `studies = […]` list mis-resolves for the pull backend and aborts
  enrichment before any PR is written. **Fix:** `studies = []` on `[github:pull]`.
- **`cr_*` return 0 despite enriched PRs** — the hub metrics must query
  `github-pull_enriched` directly (not the `github_*_enriched` wildcard, where
  `merged` is unmapped → zero matches + double-count). Fixed in code; field names
  on pull docs are `merged`/`merged_at`/`closed_at`/`num_review_comments`/
  `merge_author_login` (not `merge_date`/`*_without_bot`).
- **Collection takes hours** — PR collection is rate-limited; large/first-time
  collections legitimately take a long time before enrichment runs.

Full operational notes: `infra/open-pulse-stack/grimoirelab/README.md`.
