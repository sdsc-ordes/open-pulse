---
name: crawling-repos
description: Use when crawling GitHub repos/users/orgs with the Open Pulse crawler — seeds, BFS depth, dependencies/dependents/issues/PRs, and the issue_max/pr_max cap. Produces a crawler-graph.json for crawl_graph_upload and the GME.
---

# Crawling repos

The `crawler` step BFS-walks GitHub from seed repos/orgs and writes a
`crawler-graph.json` (schema v3: URL-keyed `repos` / `users` / `orgs` / `teams`).

Always use the **GraphQL** endpoint (`use_graphql: true` → `POST
/api/v1/crawl/graphql`), not the REST `/api/v1/crawl`.

## Quest step config

```yaml
crawler:
  enabled: true
  use_graphql: true
  seeds:
    - https://github.com/EPFL-ENAC        # org → all its repos
    - dauparas/ProteinMPNN                # owner/repo also accepted
  max_rounds: 3            # BFS depth 1–10. Dependents only materialise at >= 2.
  crawl_dependencies: true # software-reuse edges (what a repo depends on)
  crawl_dependents: true   # downstream adoption (who depends on a repo)
  crawl_issues: true       # issue authors/commenters → community graph
  crawl_prs: true          # PR authors/commenters/reviewers
  issue_max: 100           # HARD MAX — see note
  pr_max: 100              # HARD MAX
  min_stars: 0             # drop deps/dependents below this
  max_dependents: 200      # cap per repo; null = uncapped (can explode for popular repos)
  max_contributors: 40     # cap per-repo contributor fan-out (bounds the next hop)
  output_dir: .quest-artifacts/<name>
  output_filename: crawler-graph.json
  poll_interval_seconds: 5.0
  timeout_seconds: 0       # 0 = wait indefinitely (no client-side timeout)
```

## Hard limits & gotchas

- **`issue_max` / `pr_max` cap at 100.** GitHub GraphQL caps connections at
  `first: 100` and the crawler fetches a single page (no pagination), so 100/repo
  is the ceiling — values above 100 (e.g. `1000000`) make every seed error and
  the crawl returns 0 repos. `null` is rejected (schema wants `int >= 1`).
- **`max_rounds`** drives blast radius. 1 = seeds only; 2 = + deps/dependents/
  contributors; 3 = + their repos/contributors. Orgs expand to many repos fast;
  bound the fan-out with `max_dependents` and `max_contributors`.
- **Run it standalone** to (re)produce the graph:
  `op quest run-step crawler -c quest.<name>`.

## Verify

```bash
docker compose exec -T open-pulse-cli python - <<'PY'
import json
d=json.load(open("/open-pulse/open-pulse/.quest-artifacts/<name>/crawler-graph.json"))
print({k: len(d.get(k, {})) for k in ("repos","users","orgs","teams")})
PY
```

Next: [uploading-crawl-graph](../uploading-crawl-graph/SKILL.md) and
[extracting-metadata-gme](../extracting-metadata-gme/SKILL.md) both consume this file.
