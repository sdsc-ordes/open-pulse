---
name: authoring-quests
description: Use when creating, editing, or running an Open Pulse quest — the YAML pipeline config that orchestrates crawler → crawl_graph_upload → metadata_extractor → sparql_upload → apply_grimoire_projects. Covers config location/naming, the CLI, running detached, and the per-step skills.
---

# Authoring & running quests

A **quest** is a YAML config that runs pipeline steps in order. Each step can be
turned off with `enabled: false`.

Steps (registry order): `crawler` → `frontier_extend` → `crawl_graph_upload` →
`metadata_extractor` → `sparql_upload` → `apply_grimoire_projects` →
`archive_outputs`.

## Where quest files live (important)

- `config/` holds **committed example templates** (e.g. `config/quest.example.yml` —
  the canonical reference with every field + default).
- **Run configs are gitignored**, under `data/quests/` by default (override with
  `OPEN_PULSE_QUEST_DIR`). `data/` is the exchange folder.
- Filenames are conventionally `quest.<name>.yml`.

**Name resolution gotcha:** `-c <bare-name>` resolves to
`$OPEN_PULSE_QUEST_DIR/<bare-name>.yml`. So a file named `quest.epfl-enac.yml`
is run with `-c quest.epfl-enac` (the `quest.` prefix is part of the filename),
**not** `-c epfl-enac`. A path with a `/` or an existing path is used verbatim.
A name that doesn't resolve to a real file is now a **hard error** (exits 1) —
it used to silently run an empty `default-quest`.

## Create one

```bash
cp config/quest.example.yml data/quests/quest.<name>.yml
# edit: quest.name, steps.*.enabled, seeds, runtimes, named_graph, …
```

Per-step details: see [crawling-repos](../crawling-repos/SKILL.md),
[uploading-crawl-graph](../uploading-crawl-graph/SKILL.md),
[extracting-metadata-gme](../extracting-metadata-gme/SKILL.md),
[grimoirelab-projects](../grimoirelab-projects/SKILL.md).

## Run

```bash
op quest list-steps                       # show step names
op quest start   -c quest.<name>          # full pipeline
op quest start   -c quest.<name> --resume # resume from last checkpoint
op quest run-step <step> -c quest.<name>  # single step (e.g. sparql_upload backfill)
```

(`op` = `scripts/op`, or `docker compose exec open-pulse-cli open-pulse …`.)

### Long, no-timeout runs — launch detached

Hybrid GME runs take hours. Detach so the run survives the shell, and tail logs:

```bash
docker compose exec -d open-pulse-cli sh -c \
  'cd /open-pulse/open-pulse && open-pulse quest start -c quest.<name> \
   > logs/quest-<name>.console.log 2>&1'
docker compose exec -T open-pulse-cli tail -f /open-pulse/open-pulse/logs/quest-<name>.console.log
```

Set `timeout_seconds: 0` (crawler) and `v2_timeout_seconds: 0` (extractor) to
wait indefinitely; `retry.max_attempts: 1` so a long step isn't auto-retried
whole.

## Partial failures

`metadata_extractor` and `sparql_upload` fail the step when more than
`max_failure_ratio` of their items fail (default `0.05`; `0` is strict). A failed
step is not checkpointed as done, and `--resume` retries the items that failed.

## Reuse vs re-run

Steps read/write artifacts under `output_dir` (default
`.quest-artifacts/<name>/`). To reuse an existing crawl/upload, set
`crawler.enabled: false` / `crawl_graph_upload.enabled: false` and point
`input_dir`/`input_filename` at the existing `crawler-graph.json`.

## Named graph (consolidation policy)

`sparql_upload.named_graph` and `metadata_extractor.stream_named_graph` should
point at the **current month's shared hybrid graph**
`<graph-base>/<YYYY-MM>/hybrid` (for example `…/graph/2026-06/hybrid`; not a per-quest graph) so the
hub's named-graph selector stays small. Set `publish_to_default: true` on the
extractor so the hub's CHAOSS SPARQL queries (which hit the default graph) see
the data. Use an isolated graph only for a deliberate throwaway study.
