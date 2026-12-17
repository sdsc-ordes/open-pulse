---
name: extracting-metadata-gme
description: Use when sending repos/users/orgs to the git-metadata-extractor (GME) — the metadata_extractor step. Covers v2 rule_based vs hybrid runtime, gme-internal fields, extracting users/orgs, force_refresh, streaming JSON-LD to Oxigraph, and the sparql_upload safety net.
---

# Extracting metadata with the GME

The `metadata_extractor` step submits each entity to the git-metadata-extractor
(`http://git-metadata-extractor:1234`, async `POST /v2/extract` + poll
`/v2/jobs/<id>`), gets JSON-LD back, and (optionally) streams it into Oxigraph.
It auto-detects entity type (repository / user / organization) from the URL.

## Quest step config

```yaml
metadata_extractor:
  enabled: true
  mode: v2                       # "v2" (default) or "v1_gimie"
  v2_agent_runtime: hybrid       # "rule_based" (no LLM, fast) or "hybrid" (LLM refiners
                                 #  + gme-internal signals; slow, hours for big sets)
  include_internal_fields: true  # emit gme-internal:* triples (releases, packages,
                                 #  test_coverage, size_kb, badges, language, …)
  extract_users: true            # also extract crawled users (rich person profiles)
  extract_orgs: true             # also extract crawled orgs
  force_refresh: true            # bypass the GME cache; re-fetch + re-extract fresh
  skip_existing: false           # write fresh even if an output file exists
  max_workers: 1                 # keep at 1: each GME worker runs up to
                                 #  V2_MAX_CONCURRENT_AGENTS agents at 2-5 GB each, and
                                 #  more than one in flight gets the extractor OOM-killed
  v2_poll_interval_seconds: 3.0
  v2_timeout_seconds: 0          # 0 = wait indefinitely (hybrid is slow)
  # stream each entity's JSON-LD into Oxigraph as it finishes:
  stream_to_sparql: true
  stream_named_graph: "<graph-base>/<YYYY-MM>/hybrid"
  publish_to_default: true       # ALSO write the default graph so the hub CHAOSS
                                 #  API (queries default) surfaces these entities
  input_dir: .quest-artifacts/<name>
  input_filename: crawler-graph.json
  output_dir: .quest-artifacts/<name>/metadata-json
```

## Key behaviours

- **`include_internal_fields: true`** promotes GME `_`-prefixed fields to
  `gme-internal:<field>` triples (namespace
  `https://openpulse.science/git-metadata-extractor#`). The hub's CHAOSS repo
  signals read these via SPARQL — no schema change, just re-extract.
- **`force_refresh`** must be wired through or the GME returns cached graphs with
  no fresh `gme-internal` triples. To re-extract everything fresh, set
  `force_refresh: true` + `skip_existing: false`.
- **OOM:** a single GME worker uses 2–5 GB, which is why `max_workers` stays
  at 1. If it still dies, raise `EXTRACTOR_MEM_LIMIT` in `infra/.env`. Symptom:
  "worker died / no heartbeat" mid-extraction.
- **Failure threshold:** the step fails when more than `max_failure_ratio` of
  the entities fail (default `0.05`); `--resume` retries only those.
- **gimie sidecar (develop):** the develop GME has no in-process gimie and
  calls a `gimie-api` sidecar (`GIMIE_API_URL`). With `GIMIE_API_URL` unset
  every repository fails at once with `Required provider 'github' failed …
  in-process gimie extraction requires the gimie package`. The published
  `ghcr.io/sdsc-ordes/gimie-api:latest` lacks `/gimie/jsonld`; build the
  sidecar with `just build-gimie-api`, set `GIMIE_API_IMAGE` and
  `GIMIE_API_URL=http://gme-gimie-api:15400` in `infra/.env`, and recreate
  `gme-gimie-api` and `git-metadata-extractor` (see
  [deploying-the-stack](../deploying-the-stack/SKILL.md)).
- Output files are `<sanitised-url>.json` (note: `.json`, not `.jsonld`).

## Streaming vs the sparql_upload safety net

`stream_to_sparql: true` loads each entity into Oxigraph as it finishes. Keep
`sparql_upload.enabled: true` as a **safety net** — it re-uploads all
`output_dir` files at the end (triple-set idempotent, so duplicates dedupe). If
Oxigraph restarts mid-run, just re-run the step:
`op quest run-step sparql_upload -c quest.<name>`.

Then surface the data in GrimoireLab/CHAOSS: see
[grimoirelab-projects](../grimoirelab-projects/SKILL.md).
