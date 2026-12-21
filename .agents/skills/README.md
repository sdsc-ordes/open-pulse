# Open Pulse agent skills

Task playbooks for the Open Pulse data pipeline. Each skill is a directory with
a `SKILL.md` (frontmatter `name` + `description`, then the procedure).

The pipeline is orchestrated as **quests** — a YAML config that runs steps in
order: `crawler → frontier_extend → crawl_graph_upload → metadata_extractor →
sparql_upload → apply_grimoire_projects → archive_outputs`. Most tasks are
either authoring/running a quest or running one step of it.

| Skill | Use when you need to… |
|-------|------------------------|
| [authoring-quests](authoring-quests/SKILL.md) | Create or run a quest config (the orchestrator for everything below) |
| [crawling-repos](crawling-repos/SKILL.md) | Crawl GitHub repos/users/orgs into a `crawler-graph.json` |
| [uploading-crawl-graph](uploading-crawl-graph/SKILL.md) | Load a crawl graph into the SPARQL store (`urn:pulse:graph:crawl`), or migrate an old Neo4j |
| [extracting-metadata-gme](extracting-metadata-gme/SKILL.md) | Send repos/users/orgs to the git-metadata-extractor and stream JSON-LD to Oxigraph |
| [grimoirelab-projects](grimoirelab-projects/SKILL.md) | Create a GrimoireLab project and collect/enrich its git + issue + PR data |
| [deploying-the-stack](deploying-the-stack/SKILL.md) | Bring the compose stack up for development or production, harden it, back it up, or upgrade an image |

## Shared context (applies to all)

- **Where commands run:** inside the `open-pulse-cli` container, working dir
  `/open-pulse/open-pulse`. From the host use the wrapper `scripts/op …`
  (it `docker exec`s into the container) or `docker compose exec open-pulse-cli …`.
- **Services** (compose network hostnames, from `config/quest.example.yml`):
  crawler `http://crawler-loop:8000`, GME `http://git-metadata-extractor:1234`,
  Oxigraph `http://oxigraph-open-pulse:7878` (it also holds the crawl graph,
  `urn:pulse:graph:crawl`). Auth via env vars: `CRAWLER_API_TOKEN`,
  `SPARQL_AUTH` (`user/pass`). Secrets live in gitignored `infra/.env`.
- **Project map:** see `AGENTS.md` (repo root). GrimoireLab ops + troubleshooting:
  `infra/open-pulse-stack/grimoirelab/README.md`.
