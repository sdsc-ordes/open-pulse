---
title: Quest Pipeline
slug: /pipeline
---

# Quest Pipeline

A **quest** is a YAML-configured run of the analysis pipeline: crawl a
software ecosystem, load the graph into the SPARQL store as the crawl
graph, extract semantic metadata,
upload it to the SPARQL store, and optionally sync the result into
GrimoireLab. Quests are executed by `open-pulse quest` — from the CLI,
or from the [Hub's](../hub/index.md) Quests page (which runs the same
command inside the `open-pulse-cli` container).

## Commands

```bash
open-pulse quest start <quest>        # run the full pipeline (--resume to continue)
open-pulse quest run-step <step>      # run a single step
open-pulse quest list-steps           # list registered steps
```

Bare quest names resolve against `$OPEN_PULSE_QUEST_DIR`
(default `data/quests/`); paths are used as-is. The canonical annotated
config lives at
[`config/quest.example.yml`](https://github.com/sdsc-ordes/open-pulse/blob/main/config/quest.example.yml);
[`config/quest.protein-ai-ecosystem.yml`](https://github.com/sdsc-ordes/open-pulse/blob/main/config/quest.protein-ai-ecosystem.yml)
is a real production example.

## Steps

Steps run sequentially in this order. Each is enabled/disabled via
`quest.steps.<name>.enabled`; the optional ones are off by default.

| # | Step | What it does |
| - | ---- | ------------ |
| 1 | `crawler` | Submits a crawl to the Open Pulse Crawler API (GraphQL endpoint by default), polls the job, writes `crawler-graph.json`. Key options: `seeds`, `max_rounds` (1–10; ≥ 2 materialises linked entities such as dependents and contributors as nodes), `crawl_dependencies` / `crawl_dependents`, `crawl_issues` / `crawl_prs`, `min_stars`, `timeout_seconds` (`null` = no timeout). |
| 2 | `frontier_extend` *(optional)* | Computes the unexplored frontier of an existing crawler graph, re-seeds the crawler with it, and merges the result back idempotently. |
| 3 | `crawl_graph_upload` | Loads the crawler graph into the named graph `urn:pulse:graph:crawl` in the [crawl vocabulary](../concepts/crawl-graph.md): accounts, resources and their relations (`crawl:owns`, `crawl:contributesTo`, `crawl:dependsOn`, `crawl:starred`, `crawl:forkOf`, …). The graph accumulates across runs; repeating an upload changes nothing. Quest files that still say `neo4j_upload` are read as this step, with a deprecation warning. |
| 4 | `metadata_extractor` | Sends each repo to the git-metadata-extractor (v2 async API; `v2_agent_runtime`: `rule_based` or `hybrid`), writes per-repo JSON-LD. Supports `extract_users` / `extract_orgs`, `include_internal_fields` (keeps `gme:`-namespaced signals), `max_workers`, and progressive `stream_to_sparql` uploads. |
| 5 | `sparql_upload` | Loads the JSON-LD files into the SPARQL store via the Graph Store HTTP Protocol. With `auto_named_graph`, data lands in a monthly named graph `{base}/{YYYY-MM}/{runtime}`; `publish_to_default` merges it into the default graph with an additive SPARQL `ADD` (auto-on for `hybrid` runs; skipped when any file failed, so a partial run never reaches the default graph). |
| 6 | `citation_counts` *(optional)* | Reads every `pulse:describedBy` link (repository → the paper it names as its own) from `source_graph` (default `urn:pulse:graph:canonical`), asks [OpenAlex](https://openalex.org) how many distinct works cite those papers, and writes one `pulse:CitationCount` per repository, plus one per publication year of the citing works, with its date (`prov:generatedAtTime`) and source (`dct:source`), to `{graph_base}/{YYYY-MM-DD}`. A rerun on the same day replaces that day's graph; earlier days stay as history. See [Citation counts](#citation-counts). |
| 7 | `apply_grimoire_projects` *(optional)* | Builds an owner-grouped `projects.json` from the crawl graph's explored resources (grouped by `crawl:ownerHandle`) and POSTs it to the GrimoireLab projects-applier sidecar. |
| 8 | `archive_outputs` *(optional)* | Zips the extractor output (CRC-verified, atomic write) into `data/hub/archives/`. |

## Execution model

- **Validation.** Quest YAML is parsed into Pydantic models
  (`pipeline/config.py`); unknown keys are rejected.
- **Retry.** Every step is wrapped with `quest.retry`
  (`max_attempts`, default 3; `backoff_seconds`, default 5).
- **Checkpoint / resume.** Progress persists (atomically) to
  `.quest-checkpoints/<quest-name>.json`, together with a hash of each
  completed step's effective config. `quest start --resume` skips a
  step only when it completed *and* its YAML block is unchanged; an
  edited step re-runs, and so does every step after it. Changes under
  `quest.services` do not invalidate a step. A run that finishes marks
  the checkpoint `complete`, so a later `--resume` reports
  "Nothing to resume" instead of silently doing nothing; a run without
  `--resume` always starts over. Checkpoints written before the hashes
  existed are still read, and their steps are trusted as complete.
- **Partial failures.** `metadata_extractor`, `sparql_upload` and
  `citation_counts` keep going past individual item errors, but only up to
  `max_failure_ratio` (default `0.05`; `0` = any failure fails the
  step). The ratio is failed items over *all* items in the step's
  scope, including those an earlier run already finished. Over the
  limit, the step fails: it is retried, it is not checkpointed, and
  `quest start` exits with code 1 and a summary naming the step.
- **Failed-items file.** Each run of those steps writes
  `<dir>.<step>.failed.json` next to the step's data directory (for
  example `.quest-artifacts/metadata-json.sparql_upload.failed.json`),
  listing every item left failed, the stage (`extract` or `upload`)
  and the error. The next run retries from it: the extractor
  re-extracts entities with no output file and, with
  `stream_to_sparql`, re-pushes entities that were extracted but not
  uploaded; on a retry attempt or `--resume`, `sparql_upload` re-sends
  only the listed files plus any file changed since, and
  `citation_counts` keeps the counts it already made that day
  (`<output_dir>/<YYYY-MM-DD>.json`) and asks OpenAlex only for the
  repositories that failed.
- **Services.** A run-scoped `ServiceContainer` is built from
  `quest.services` at start, injected into each step as
  `context["services"]`, and closed on exit (success or failure).

## The services block

A quest declares the endpoints it talks to and the **names of the env
vars** holding their credentials (never the credentials themselves).
Endpoints live only under `quest.services.*` — step-level `endpoint`
fields are not supported.

```yaml
quest:
  name: "my-quest-run"
  services:
    crawler:
      endpoint: "http://crawler:8000"
      api_token_env: CRAWLER_API_TOKEN     # mandatory when bearer auth is on
    metadata_extractor:
      endpoint: "http://git-metadata-extractor:1234"
      api_token_env: EXTRACTOR_API_TOKEN   # mandatory when bearer auth is on
    sparql_store:
      endpoint: "http://sparql-proxy:7878"
      auth_env: SPARQL_AUTH                # Basic Auth: 'username/password'
    openalex:                              # citation_counts only
      endpoint: "https://api.openalex.org"
      api_key_env: OPENALEX_API_KEY        # optional
      mailto_env: OPENALEX_MAILTO          # optional
  steps:
    crawler:
      seeds: ["sdsc-ordes"]
      max_rounds: 2
    crawl_graph_upload: { enabled: true }
    metadata_extractor:
      enabled: true
      max_repos: 8
    sparql_upload: { enabled: true }
```

Endpoint defaults adapt to where the CLI runs (compose-network names
inside the stack, `localhost` from the host), so quests written for
in-stack execution can omit the whole `services:` block.

## Service clients

The `open_pulse.services` package centralizes all integration logic;
pipeline steps never construct their own connections.

- `services.config` — typed `ServicesConfig` + endpoint defaults
  (host vs. in-stack auto-detection).
- `services.sparql_store` — technology-agnostic SPARQL client:
  JSON-LD → N-Triples → Graph Store HTTP Protocol, SPARQL Update,
  optional Basic Auth. Works with Oxigraph, Tentris, or any SPARQL 1.1
  store.
- `services.crawl_rdf` — the crawler graph as crawl-vocabulary triples,
  and the upload into `urn:pulse:graph:crawl`.
- `services.crawler` — crawler client (`submit_crawl`, `get_status`,
  `wait_for_completion`, `get_graph`); tolerates transient poll
  failures.
- `services.metadata_extractor` — git-metadata-extractor client
  (async v2 path; a synchronous v1 path is kept for older extractor
  deployments).
- `services.openalex` — OpenAlex client for `citation_counts`
  (`resolve_dois`, `count_citing`); retries on 429 and 5xx, honours
  `Retry-After`, and logs the requests made and their metered cost.
- `services.health` — endpoint probes shared with `open-pulse health`.
- `services.container` — the run-scoped `ServiceContainer`
  (`from_quest_config()`, context-manager support, `close_all()`).

## Citation counts

`citation_counts` answers "how often is the paper that describes this
software cited?". It is off by default because OpenAlex is metered;
`open-pulse quest run-step citation_counts -c <quest>` runs it on its
own, whatever `enabled` says, which refreshes the counts without
re-extracting anything.

- **Which paper.** Only papers the repository names as its own:
  the extractor writes them to `pulse:describedBy` from a
  `CITATION.cff` `preferred-citation`, a `CITATION.bib` or a README
  "How to cite" section. `schema:citation` also holds related work, so
  it is never counted.
- **Deduplication.** All of a repository's papers (preprint and
  journal version, for example) go into one OpenAlex query,
  `filter=cites:W1|W2`, so a work citing both counts once. The same
  query, grouped by `publication_year`, gives the yearly counts.
- **Identifiers.** DOIs, and arXiv abstract URLs (looked up as arXiv's
  DOI `10.48550/arxiv.<id>`). A paper OpenAlex does not know leaves the
  repository without a count; that is not a failure.
- **Cost.** Without an API key, requests share OpenAlex's small free
  daily budget per IP address. Set `OPENALEX_API_KEY` (in `infra/.env`
  for the CLI container) to use a key's own budget. The step logs how
  many requests it made and their metered cost.
- **Access.** The counts live in their own named graphs, outside the
  default graph. A reader token scoped to named graphs sees them only
  if its scope includes them.

The Hub shows the latest count as the *Software Paper Citations* CHAOSS
metric (`software_citations`). It counts citations of the paper, not
use of the software: software DOIs (Zenodo) are not counted yet, and
mentions without a formal reference, such as a GitHub URL in a
footnote, are missed.

See [Architecture](../architecture/index.md) for how the pipeline fits
into the wider system, and
[Metadata & Ontology](../concepts/metadata-and-ontology.md) for what
the extractor + SPARQL upload actually produce.
