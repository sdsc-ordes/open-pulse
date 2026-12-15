// Written by Claude from the project brief, the explorer's model.js and the code. Plain data, no code.
// The app was not run for this page. The three CHAOSS pictures are real screenshots that the repository
// already ships (src/open_pulse/gui/hub/static/img/docs/); every other screen is an illustrative wireframe
// drawn from the templates, with placeholder content.
// Each acceptance criterion ends with where it was checked ("Verified in code: path:line") or starts with
// "Not verified" when the code alone cannot confirm it.
window.STORIES = {
  project: 'Open Pulse',
  key: 'open-pulse-user-stories',
  summary: 'A node operator crawls open-source ecosystems into the stores and controls who may read them; researchers browse the catalog, read CHAOSS metrics, query the stores, ask the assistant and build dashboards on its data; visitors read the knowledge pages when the node opens them.',
  model: '../architecture-explorer/model.js',
  explorer: '../architecture-explorer/index.html',

  personas: [
    { id: 'operator', name: 'Node operator',
      desc: 'Signs in to the Hub with the admin credential and also runs the open-pulse CLI on the host.',
      goals: ['Run quests and follow their steps', 'Keep the source indices filled', 'Tell GrimoireLab which repositories to collect', 'Issue and revoke reader tokens, and see what each one calls'] },
    { id: 'researcher', name: 'Researcher',
      desc: 'Signs in as reader, with the shared reader password or a reader token issued by the operator.',
      goals: ['Find a repository and see what the node knows about it', 'Read community-health metrics and check how each value was computed', 'Query the stores without being able to change them', 'Ask the assistant, in the Hub or from an MCP client', 'Publish a dashboard built on the node\'s data'] },
    { id: 'visitor', name: 'Visitor',
      desc: 'Has no account. Exists only on a node that sets HUB_PUBLIC_KNOWLEDGE.',
      goals: ['Read the catalog, the entity pages and the CHAOSS pages without signing in'] }
  ],

  stories: [
    // ------------------------------------------------------------------ 1
    { id: 'run-quest', title: 'Run a quest and follow its steps', actor: 'operator',
      want: 'to start a quest from the Quests page, watch each pipeline step, and continue from the failed step when one breaks',
      soThat: 'an ecosystem is crawled and loaded into the stores without redoing the work that already succeeded',
      scenario: 'run-quest',
      acceptance: [
        'Given the operator is signed in as admin on a writable Hub and has picked a quest on the "Launch a quest" tab, when they tick "detach (don\'t wait)" and press "Run quest →", then the Hub starts "open-pulse quest start --config <path>" in the open-pulse-cli container and answers with a run id and the name of the run log. Verified in code: src/open_pulse/gui/hub/routes/pipeline.py:579, src/open_pulse/gui/hub/templates/pipeline.html:490.',
        'A reader, or anyone while HUB_READONLY is set, is refused (403). Verified in code: src/open_pulse/gui/hub/routes/pipeline.py:578, src/open_pulse/gui/hub/auth.py:372.',
        'A request without a path, or with a path that does not end in .yml or .yaml, is refused (400). Verified in code: src/open_pulse/gui/hub/routes/pipeline.py:583.',
        'When the open-pulse-cli container is not running the answer is 503 with "open-pulse-cli container is not running." Verified in code: src/open_pulse/gui/hub/routes/pipeline.py:44.',
        'The "Ongoing" tab lists detached runs under "Pipeline runs"; an opened run shows one pill per step with pending, running, done, skipped or failed, derived from the run log. Verified in code: src/open_pulse/gui/hub/templates/pipeline.html:76, src/open_pulse/gui/hub/routes/pipeline.py:268.',
        'A run whose log has no end marker and has been silent for more than 300 seconds is shown as failed, on the step that was running. Verified in code: src/open_pulse/gui/hub/routes/pipeline.py:351.',
        '"■ Stop" is enabled only while the run is running and sends SIGTERM to the runner. Verified in code: src/open_pulse/gui/hub/templates/pipeline.html:72, src/open_pulse/gui/hub/routes/pipeline.py:1075.',
        'A step fails when more than max_failure_ratio of its items fail (default 0.05). Verified in code: src/open_pulse/pipeline/_common.py:150, src/open_pulse/pipeline/config.py:12.',
        'When a step fails, the checkpoint is written with status failed and the failed step, and the CLI prints "Fix the cause, then re-run with --resume to continue from this step (completed steps are skipped)." and exits 1. Verified in code: src/open_pulse/orchestrator.py:224, src/open_pulse/commands/quest.py:98.',
        'With --resume, a completed step whose configuration is unchanged is skipped; it runs again when its configuration changed or when an earlier step ran again in this invocation. Verified in code: src/open_pulse/orchestrator.py:189.',
        '--resume on a quest whose steps are all complete prints "Nothing to resume" and runs nothing. Verified in code: src/open_pulse/commands/quest.py:105.',
        'A quest config that does not exist is an error (exit 1), not a silent default. Verified in code: src/open_pulse/pipeline/runner.py:67, src/open_pulse/commands/quest.py:90.',
        'The Quests page cannot resume a failed quest: its run route always starts the quest without --resume, so resuming is done from the CLI. Verified in code: src/open_pulse/gui/hub/routes/pipeline.py:589.',
        'Not verified (needs a running stack): that after a completed run Neo4j holds the crawl graph, Oxigraph the metadata, and projects.json the new project list.'
      ],
      screens: [
        { id: 'quests-launch', title: 'Quests page: choose and start a quest', src: '../architecture-explorer/img/wire-quests.svg', step: 1, kind: 'wireframe', illustrative: true,
          caption: 'Illustrative wireframe drawn from templates/pipeline.html, not a screenshot; placeholder content. Reused from the architecture explorer.',
          alt: 'The Quests page: ongoing and launch tabs, the Pipeline runs table, one card per pipeline step, the Archives list and the selected quest YAML with its run controls.' },
        { id: 'run-detail', title: 'Ongoing tab: one run opened', src: 'img/wire-run-detail.svg', step: 47, kind: 'wireframe', illustrative: true,
          caption: 'Illustrative wireframe drawn from templates/pipeline.html, not a screenshot; quest names, times and counters are placeholders. The step cards appear only once the run log carries their counters.',
          alt: 'The Pipeline runs table with a running and a completed quest; below it the opened run with a status pill, an auto-refresh 5s checkbox, a Stop button, one pill per step (crawler done, frontier_extend skipped, neo4j_upload done, metadata_extractor running, the rest pending), step cards with counters and the tail of the runner log.' }
      ],
      source: [
        { path: 'src/open_pulse/gui/hub/routes/pipeline.py', line: 579, label: 'run_quest(): exec in the CLI container, detached run log and pid file' },
        { path: 'src/open_pulse/gui/hub/routes/pipeline.py', line: 268, label: '_parse_run_log(): step and run status from the log' },
        { path: 'src/open_pulse/gui/hub/routes/pipeline.py', line: 1075, label: 'run_stop(): SIGTERM, SIGKILL with force' },
        { path: 'src/open_pulse/gui/hub/templates/pipeline.html', line: 490, label: '"Run quest →" button and the detach checkbox' },
        { path: 'src/open_pulse/gui/hub/auth.py', line: 354, label: 'require_writable(): 403 for readers and for HUB_READONLY' },
        { path: 'src/open_pulse/commands/quest.py', line: 68, label: 'quest start --config, --resume' },
        { path: 'src/open_pulse/orchestrator.py', line: 189, label: 'resume: skip, or run again when the config hash changed' },
        { path: 'src/open_pulse/orchestrator.py', line: 224, label: 'checkpoint status failed, failed_task' },
        { path: 'src/open_pulse/pipeline/_common.py', line: 132, label: 'enforce_failure_tolerance()' },
        { path: 'src/open_pulse/pipeline/runner.py', line: 67, label: 'missing quest config raises FileNotFoundError' }
      ],
      status: 'implemented',
      notes: 'The "▶ Resume" button on the run panel resumes a paused crawler job, not a failed quest. The run is started with "Run quest →" next to a "detach (don\'t wait)" checkbox (templates/pipeline.html:486-491).',
      tags: ['pipeline', 'admin'] },

    // ------------------------------------------------------------------ 2
    { id: 'browse-catalog', title: 'Browse the catalog and open a repository', actor: 'researcher',
      want: 'to filter the catalog by type, source and facets and open the page of one repository',
      soThat: 'I see on one page everything the node knows about it',
      scenario: 'browse-entity',
      acceptance: [
        'Given the researcher is signed in, when they open /hub and choose a type, a source or values in the "Filters" dialog, then the catalog loads a page of items from GET /api/hub/catalog with those filters. Verified in code: src/open_pulse/gui/hub/routes/hub.py:607, src/open_pulse/gui/hub/templates/hub/_catalog_section.html:191.',
        'Facet selections that are not a valid JSON object are ignored and the catalog is returned unfiltered by facets, not an error. Verified in code: src/open_pulse/gui/hub/routes/hub.py:622.',
        'Opening /hub/<host>/<path> returns a page skeleton at once and the body arrives over a server-sent event stream; an address without a known host is refused (400). Verified in code: src/open_pulse/gui/hub/routes/hub.py:807, src/open_pulse/gui/hub/routes/hub.py:810, src/open_pulse/gui/hub/templates/hub/entity.html:319.',
        'For a reader token scoped to named graphs, the facts on the page come only from those graphs. Verified in code: src/open_pulse/gui/hub/routes/hub.py:879, src/open_pulse/gui/hub/tokens.py:146.',
        'The named-graph selector is shown only when the store has named graphs, and the choice travels as a query parameter of the stream. Verified in code: src/open_pulse/gui/hub/templates/hub/entity.html:43, src/open_pulse/gui/hub/routes/hub.py:872.',
        'When no store knows the address, it is recorded in the backlog and the page says "Added to the enrichment backlog", or "Already on the backlog" on a later visit. Verified in code: src/open_pulse/gui/hub/routes/hub.py:943, src/open_pulse/gui/hub/templates/hub/_wanted_body.html:7.',
        'The "Enrich now" button on that page calls an admin-only route: a reader gets 403. Verified in code: src/open_pulse/gui/hub/routes/hub.py:1683.',
        'Without a session, on a node that is not public, a browser is sent to /login?next=<the page> and an API client gets 401. Verified in code: src/open_pulse/gui/hub/main.py:216.',
        'Not verified (behaviour of the RDF store, not of this repository): that the store honours the dataset restriction the Hub sends for a scoped token.'
      ],
      screens: [
        { id: 'catalog', title: 'Hub home: look up or filter', src: '../architecture-explorer/img/wire-catalog.svg', step: 1, kind: 'wireframe', illustrative: true,
          caption: 'Illustrative wireframe drawn from templates/hub/home.html, not a screenshot; placeholder content. Reused from the architecture explorer.',
          alt: 'The Hub home page: a "Look up an entity" card with a search box and an Open button, a band of counts per entity type, and a catalog grid with type, source and facet filters and paging.' },
        { id: 'entity', title: 'Entity page', src: '../architecture-explorer/img/wire-entity.svg', step: 9, kind: 'wireframe', illustrative: true,
          caption: 'Illustrative wireframe drawn from templates/hub/entity.html, not a screenshot. Reused from the architecture explorer. The body and the panels fill in as the stream and the lazy requests answer.',
          alt: 'An entity page: breadcrumb, entity name, named-graph selector, a streamed body and lazy panels for backlinks, related, community, connected, activity and CHAOSS.' }
      ],
      source: [
        { path: 'src/open_pulse/gui/hub/routes/hub.py', line: 607, label: 'api_catalog(): type, source, lang, graph facets, page' },
        { path: 'src/open_pulse/gui/hub/knowledge/catalog.py', line: 391, label: 'browse()' },
        { path: 'src/open_pulse/gui/hub/routes/hub.py', line: 807, label: 'hub_entity(): skeleton page, 400 without a known host' },
        { path: 'src/open_pulse/gui/hub/routes/hub.py', line: 848, label: 'resolve_stream(): SSE, token scope, backlog on a miss' },
        { path: 'src/open_pulse/gui/hub/tokens.py', line: 146, label: 'token_scope_graphs()' },
        { path: 'src/open_pulse/gui/hub/templates/hub/_wanted_body.html', line: 7, label: '"Added to the enrichment backlog"' },
        { path: 'src/open_pulse/gui/hub/routes/hub.py', line: 1685, label: 'hub_enrich(): admin only' }
      ],
      status: 'implemented',
      notes: 'The backlog page draws "Enrich now" for every role; the template has no role check, so a reader can press it and is refused by the API.',
      tags: ['catalog', 'reader'] },

    // ------------------------------------------------------------------ 3
    { id: 'read-chaoss', title: 'Read CHAOSS metrics and check how they were computed', actor: 'researcher',
      want: 'to read the community-health metrics of a repository and of a project, and open the queries behind any value',
      soThat: 'I can trust a number, reproduce it, and tell a real zero from a store that did not answer',
      scenario: 'chaoss-metrics',
      acceptance: [
        'Given the researcher is signed in, when they pick a repository on /chaoss and open its dashboard, then the page loads its cards empty and each card computes its metric for the chosen window; a window that is not one of the allowed lengths is snapped to the nearest one. Verified in code: src/open_pulse/gui/hub/chaoss/routes.py:336, src/open_pulse/gui/hub/chaoss/routes.py:408, src/open_pulse/gui/hub/chaoss/routes.py:241.',
        'A repository that is not a plain owner/repo answers 404 "unknown repository". Verified in code: src/open_pulse/gui/hub/chaoss/routes.py:230.',
        'Each card has "How we compute this" with the queries that ran, and "Reproduce end-to-end" with a script. Verified in code: src/open_pulse/gui/hub/templates/chaoss/_metric_card_body.html:281, src/open_pulse/gui/hub/templates/chaoss/_metric_card_body.html:412.',
        'The API returns traces, recipes and series only when asked with include=. Verified in code: src/open_pulse/gui/hub/chaoss/routes.py:482, src/open_pulse/gui/hub/chaoss/routes.py:552.',
        'When a store fails while a metric is computed, the metric is returned as unavailable, never as zero: the card shows "—", "⚠ data source unavailable" and "This is not a measured zero — the metric could not be computed.", and the failing query is marked in the trace. Verified in code: src/open_pulse/gui/hub/chaoss/metrics/model.py:190, src/open_pulse/gui/hub/chaoss/metrics/model.py:89, src/open_pulse/gui/hub/templates/chaoss/_metric_card_body.html:22.',
        'Through the API, a metric whose computation crashes is returned as unavailable with the label "compute failed"; the other metrics are still returned. Verified in code: src/open_pulse/gui/hub/chaoss/routes.py:667.',
        'A project that is not in projects.json, or has no GitHub repositories, answers 404. Verified in code: src/open_pulse/gui/hub/chaoss/routes.py:757.',
        'A project value is rolled up by the metric\'s own rule; repositories whose metric is unavailable or has no number are left out and counted, and the project page says how many could not be computed. Verified in code: src/open_pulse/gui/hub/chaoss/rollup.py:259, src/open_pulse/gui/hub/chaoss/rollup.py:345, src/open_pulse/gui/hub/templates/chaoss/project.html:243.',
        'A project result is cached; a result computed while a store was failing is kept only briefly and never written to disk, and the cache key includes the named graphs of the caller\'s token. Verified in code: src/open_pulse/gui/hub/chaoss/routes.py:935, src/open_pulse/gui/hub/chaoss/routes.py:951, src/open_pulse/gui/hub/chaoss/routes.py:979, src/open_pulse/gui/hub/chaoss/routes.py:993.',
        'The CHAOSS pages and API use the same gate as the knowledge pages: sign-in, or none when the node is public. Verified in code: src/open_pulse/gui/hub/chaoss/routes.py:288.',
        'Not verified: the values, names and counts visible on the three screenshots. They were captured on one node at one time and were not recomputed for this page.'
      ],
      screens: [
        { id: 'chaoss-landing', title: 'CHAOSS landing: pick a repository or a project', src: '../architecture-explorer/img/chaoss-landing.png', step: 1, kind: 'screenshot',
          caption: 'Real screenshot shipped in the repository (static/img/docs/chaoss-landing.png), signed in as admin. The numbers and names are those of the node it was captured on, at that time.',
          alt: 'The CHAOSS metrics landing page: a "Pick a repository" box with a window selector and an Open button, a list of GrimoireLab projects to pick instead, and a table of the most active repositories.' },
        { id: 'chaoss-dashboard', title: 'Repository dashboard', src: '../architecture-explorer/img/chaoss-dashboard.png', step: 15, kind: 'screenshot',
          caption: 'Real screenshot shipped in the repository (static/img/docs/chaoss-dashboard.png). The values are those of the node it was captured on.',
          alt: 'A repository dashboard with metric cards grouped as Community, Popularity and Quality, a window selector, and a "How we compute this" control on each card.' },
        { id: 'chaoss-trace', title: 'Metric cards with their queries', src: '../architecture-explorer/img/chaoss-trace.png', step: 15, kind: 'screenshot',
          caption: 'Real screenshot shipped in the repository (static/img/docs/chaoss-trace.png). Each card states its question, its value and the number of queries behind it. The values and contributor names are those of the public repository shown, on the node it was captured on.',
          alt: 'Metric cards for one repository, each with a question, a headline value, an explanation and a "How we compute this" bar that gives the number of queries.' }
      ],
      source: [
        { path: 'src/open_pulse/gui/hub/chaoss/routes.py', line: 632, label: 'chaoss_api_repo_metrics(): window, category, include' },
        { path: 'src/open_pulse/gui/hub/chaoss/routes.py', line: 241, label: '_clamp_window(): nearest allowed window' },
        { path: 'src/open_pulse/gui/hub/chaoss/metrics/model.py', line: 89, label: 'mark_unavailable(): "—", "data source unavailable"' },
        { path: 'src/open_pulse/gui/hub/chaoss/metrics/model.py', line: 190, label: 'MetricSpec.compute: track_failures around the metric' },
        { path: 'src/open_pulse/gui/hub/templates/chaoss/_metric_card_body.html', line: 22, label: 'the unavailable card: "This is not a measured zero"' },
        { path: 'src/open_pulse/gui/hub/templates/chaoss/_metric_card_body.html', line: 281, label: '"How we compute this"' },
        { path: 'src/open_pulse/gui/hub/chaoss/routes.py', line: 1055, label: 'chaoss_api_project_metrics()' },
        { path: 'src/open_pulse/gui/hub/chaoss/rollup.py', line: 259, label: 'aggregate(): unavailable repositories excluded and counted' },
        { path: 'src/open_pulse/gui/hub/chaoss/routes.py', line: 935, label: '_compute_project_cached()' }
      ],
      status: 'implemented',
      notes: 'A project is computed over at most 150 repositories; the answer says so with truncated: true (chaoss/routes.py:746, :1063).',
      tags: ['metrics', 'reader'] },

    // ------------------------------------------------------------------ 4
    { id: 'apply-projects', title: 'Select repositories and apply GrimoireLab projects', actor: 'operator',
      want: 'to select repositories by facets, group them into projects and apply the list to GrimoireLab',
      soThat: 'GrimoireLab collects commit, issue and pull-request activity for the repositories I care about',
      scenario: 'apply-projects',
      acceptance: [
        'Given the operator is signed in as admin on /projects and has chosen facet values, when they press "Build query", then the Hub composes a SPARQL query from the selection, runs it and returns the query and the matching repositories. Verified in code: src/open_pulse/gui/hub/routes/projects.py:383, src/open_pulse/gui/hub/templates/projects.html:79.',
        'A selection that is not an object is refused (400). Verified in code: src/open_pulse/gui/hub/routes/projects.py:401.',
        '"Apply →" stays disabled while the result has no repositories. Verified in code: src/open_pulse/gui/hub/templates/projects.html:211.',
        'Apply forwards the projects.json to the applier; it is refused when no applier token is available (400), when projects_json is empty or not an object (400), and an applier failure is reported as 502. Verified in code: src/open_pulse/gui/hub/routes/projects.py:134, src/open_pulse/gui/hub/routes/projects.py:154, src/open_pulse/gui/hub/routes/projects.py:162, src/open_pulse/gui/hub/routes/projects.py:173.',
        'Building from filters, building and applying are refused for a reader and while HUB_READONLY is set (403). Verified in code: src/open_pulse/gui/hub/routes/projects.py:133, src/open_pulse/gui/hub/routes/projects.py:381, src/open_pulse/gui/hub/auth.py:354.',
        'The applier derives the github:issue, github:pull and github:repo lists from each project\'s git list, replaces projects.json atomically and restarts mordred. Verified in code: infra/open-pulse-stack/grimoirelab/applier/main.py:68, infra/open-pulse-stack/grimoirelab/applier/main.py:167, infra/open-pulse-stack/grimoirelab/applier/main.py:173.',
        'When the file was written but the restart failed, the error says so: "projects.json written but `docker restart …` failed". Verified in code: infra/open-pulse-stack/grimoirelab/applier/main.py:192.',
        'The applier refuses a wrong bearer token (401). Verified in code: infra/open-pulse-stack/grimoirelab/applier/main.py:118.',
        '"Group by owner" builds one project per repository owner, with a "Preview" before applying. Verified in code: src/open_pulse/gui/hub/routes/projects.py:439, src/open_pulse/gui/hub/templates/projects.html:182.',
        'Not verified (GrimoireLab is a separate product): that mordred, once restarted, collects the new repositories and fills the activity indices.'
      ],
      screens: [
        { id: 'projects', title: 'GrimoireLab Projects page', src: '../architecture-explorer/img/wire-projects.svg', step: 1, kind: 'wireframe', illustrative: true,
          caption: 'Illustrative wireframe drawn from templates/projects.html, not a screenshot; placeholder content. Reused from the architecture explorer.',
          alt: 'The GrimoireLab Projects page: a Filters card with Build query and Clear, a Query card with Run query and Reset, a Results card, a Group by owner card with Preview, and an Apply to GrimoireLab card with an Apply button.' }
      ],
      source: [
        { path: 'src/open_pulse/gui/hub/routes/projects.py', line: 383, label: 'build_from_filters()' },
        { path: 'src/open_pulse/gui/hub/routes/projects.py', line: 126, label: 'build(): the projects.json envelope' },
        { path: 'src/open_pulse/gui/hub/routes/projects.py', line: 134, label: 'apply(): token, payload checks, post_to_applier' },
        { path: 'src/open_pulse/gui/hub/templates/projects.html', line: 198, label: 'the "Apply to GrimoireLab" card' },
        { path: 'infra/open-pulse-stack/grimoirelab/applier/main.py', line: 147, label: 'applier apply(): derive, replace, restart' },
        { path: 'infra/open-pulse-stack/grimoirelab/applier/main.py', line: 68, label: '_derive_github_backends()' }
      ],
      status: 'implemented',
      notes: 'The quest pipeline applies projects too, as its apply_grimoire_projects step (story "Run a quest and follow its steps"); this story is the manual path. Applying replaces the whole file: projects that are not in the new list are no longer collected.',
      tags: ['grimoirelab', 'admin'] },

    // ------------------------------------------------------------------ 5
    { id: 'reader-token', title: 'Issue a scoped reader token and revoke it', actor: 'operator',
      want: 'to give a person or a program a read-only token limited to chosen named graphs, see what it calls, and revoke it',
      soThat: 'each reader sees only the data meant for them and access ends the moment I revoke it',
      goal: 'Give out read access that can be limited to named graphs, watched and withdrawn.',
      trigger: 'The operator opens Users (/users), types a label, optionally picks named graphs, and presses "Create token"; later presses "Revoke" on its row.',
      preconditions: ['Signed in as admin: the page and its API depend on require_admin.', 'The Hub is not read-only: creating, scoping and revoking also depend on require_writable.'],
      outcome: 'The token is shown once and stored only as a hash. It signs in as reader, at the login form, as a Basic password or as a Bearer token on /mcp, and reads only its named graphs. After revoking, it matches nothing and its sessions are gone.',
      acceptance: [
        'Given the operator is signed in as admin on /users, when they type a label and press "Create token", then a token that starts with "rdr_" is shown once in the card "New token for “<label>” — copy it now", and only its SHA-256 hash is stored. Verified in code: src/open_pulse/gui/hub/routes/users.py:31, src/open_pulse/gui/hub/tokens.py:116, src/open_pulse/gui/hub/templates/users.html:44.',
        '"Create token" is disabled while the label is blank, and the API refuses a blank label (400 "label is required"). Verified in code: src/open_pulse/gui/hub/templates/users.html:23, src/open_pulse/gui/hub/routes/users.py:38.',
        'With "Scope to graphs…" the checked named graphs become the token\'s scope; none checked means a full reader. Verified in code: src/open_pulse/gui/hub/templates/users.html:22, src/open_pulse/gui/hub/tokens.py:117.',
        'The scope of an active token can be changed with "Scope" and "Save scope" (404 for an unknown token), and the change applies to its open sessions on their next request. Verified in code: src/open_pulse/gui/hub/routes/users.py:47, src/open_pulse/gui/hub/auth.py:263.',
        '"Revoke" asks "Revoke token “<label>” (#n)? It stops working immediately."; the token is then marked revoked, its live sessions are dropped and it no longer matches as a credential. Verified in code: src/open_pulse/gui/hub/templates/users.html:219, src/open_pulse/gui/hub/tokens.py:182, src/open_pulse/gui/hub/auth.py:229, src/open_pulse/gui/hub/tokens.py:202.',
        'Revoking an unknown or already revoked token answers 404. Verified in code: src/open_pulse/gui/hub/routes/users.py:63.',
        'A reader cannot open /users or call its API (403); creating, scoping and revoking are also refused while HUB_READONLY is set. Verified in code: src/open_pulse/gui/hub/main.py:385, src/open_pulse/gui/hub/routes/users.py:20.',
        'The table shows Label, Status, Scope, Last seen and Calls per token, and "Activity" lists what a token called and the console queries it ran. Verified in code: src/open_pulse/gui/hub/templates/users.html:60, src/open_pulse/gui/hub/tokens.py:321, src/open_pulse/gui/hub/tokens.py:344.',
        'The token is accepted in the login form, as the password of HTTP Basic, and as a Bearer token on /mcp. Verified in code: src/open_pulse/gui/hub/routes/login.py:122, src/open_pulse/gui/hub/auth.py:156, src/open_pulse/gui/hub/mcp_server.py:177.',
        'Not verified (behaviour of the RDF store, not of this repository): that the store limits a query to the named graphs the Hub passes for a scoped token.'
      ],
      screens: [
        { id: 'users', title: 'Users page: create, scope, revoke', src: 'img/wire-users.svg', kind: 'wireframe', illustrative: true,
          caption: 'Illustrative wireframe drawn from templates/users.html, not a screenshot. Labels, graph names and the token are placeholders, not real values. It shows the form, the one-time token card and the scope editor together; on the page the last two appear only after "Create token" and "Scope".',
          alt: 'The Users page: a "Create a reader token" form with a label field, a scope toggle and a disabled "Create token" button, a list of named graphs to allow, a one-time token card with Copy and Dismiss, a table of tokens with Scope, Activity and Revoke buttons, and a scope editor with "Save scope".' }
      ],
      source: [
        { path: 'src/open_pulse/gui/hub/routes/users.py', line: 31, label: 'create_user(): label required, optional graphs' },
        { path: 'src/open_pulse/gui/hub/tokens.py', line: 111, label: 'create_token(): "rdr_" + random, hash stored' },
        { path: 'src/open_pulse/gui/hub/routes/users.py', line: 47, label: 'set_scope()' },
        { path: 'src/open_pulse/gui/hub/routes/users.py', line: 61, label: 'revoke_user(): 404 when unknown or already revoked' },
        { path: 'src/open_pulse/gui/hub/tokens.py', line: 182, label: 'revoke_token(): revoked_at, revoke hooks' },
        { path: 'src/open_pulse/gui/hub/auth.py', line: 229, label: 'purge_token_sessions()' },
        { path: 'src/open_pulse/gui/hub/templates/users.html', line: 10, label: '"Create a reader token" form' }
      ],
      status: 'implemented',
      notes: 'The scope is a list of RDF named graphs. It is applied by the Hub\'s own routes only: the SPARQL endpoint behind the gateway (/sparql/query) accepts a scoped token and gives it the whole store (routes/system.py:66, "Full store access"). The Cypher and OpenSearch consoles do not read it (routes/databases.py: only the SPARQL route calls request_scope_graphs, line 287), so a scoped token still reads the whole Neo4j graph and the activity indices. The model has no scenario for this story, so it has no step-by-step journey.',
      tags: ['access', 'admin'] },

    // ------------------------------------------------------------------ 6
    { id: 'query-consoles', title: 'Run a read-only query and export the result', actor: 'researcher',
      want: 'to run my own Cypher, SPARQL or OpenSearch query from the Query page and download the rows',
      soThat: 'I can answer a question the ready-made pages do not, without any risk of changing the data',
      goal: 'Query the stores directly, read-only, and take the result away.',
      trigger: 'The researcher opens Query (/databases), picks an engine tab, writes or loads a query and presses "Run".',
      preconditions: ['Signed in as reader or admin: the page and its API depend on require_auth, also on a public node.'],
      outcome: 'The rows are shown and can be downloaded as CSV, Markdown or JSON. A write is refused. The query is recorded in the history, attributed to the reader token that ran it.',
      acceptance: [
        'Given a reader is signed in on /databases, when they pick an engine tab and press "Run", then the query is sent to that engine\'s route and the rows are shown. Verified in code: src/open_pulse/gui/hub/templates/databases.html:264, src/open_pulse/gui/hub/templates/databases.html:2710, src/open_pulse/gui/hub/routes/databases.py:272.',
        'An empty query is refused (400 "query is required"). Verified in code: src/open_pulse/gui/hub/routes/databases.py:284.',
        'A reader\'s Cypher runs in a read transaction; a write is refused with 403 "Read-only access: write Cypher (CREATE / MERGE / DELETE / SET) is not permitted for this account." The same applies to an admin while HUB_READONLY is set. Verified in code: src/open_pulse/gui/hub/routes/databases.py:349, src/open_pulse/gui/hub/routes/databases.py:373.',
        'For a token scoped to named graphs, a SPARQL query is limited to those graphs, and one that uses SERVICE or a \\u escape is refused (403). Verified in code: src/open_pulse/gui/hub/routes/databases.py:287, src/open_pulse/gui/hub/knowledge/sparql.py:148.',
        'The result can be downloaded as "CSV", "MD", "JSON rec" or "JSON col"; the file is made in the browser. Verified in code: src/open_pulse/gui/hub/templates/databases.html:591.',
        'Every signed-in role can list and load "Saved queries", but saving one is admin-only: a reader\'s save is refused (403) and the page shows no message, the list just does not change. Verified in code: src/open_pulse/gui/hub/routes/databases.py:220, src/open_pulse/gui/hub/routes/databases.py:243, src/open_pulse/gui/hub/templates/databases.html:1896.',
        'The reader\'s query tabs are kept in the browser, not on the server ("your tabs persist locally in your browser"). Verified in code: src/open_pulse/gui/hub/templates/databases.html:3.',
        'History: an admin sees every query, a reader token only its own, and the shared reader password gets 403 "Query history is admin-only for this account." Verified in code: src/open_pulse/gui/hub/routes/databases.py:439.',
        'An OpenSearch DSL query must be a JSON object with an "index" key that is a plain index expression (400 otherwise); it is sent to that index\'s _search only. Verified in code: src/open_pulse/gui/hub/routes/databases.py:759, src/open_pulse/gui/hub/routes/databases.py:763, src/open_pulse/gui/hub/routes/databases.py:767, src/open_pulse/gui/hub/routes/databases.py:773.',
        'The DuckDB route gives everyone but an admin on a writable Hub a sandboxed in-memory connection with the index stores attached read-only. Verified in code: src/open_pulse/gui/hub/routes/databases.py:177, src/open_pulse/gui/hub/routes/ai_tools.py:763.',
        'Not verified (behaviour of the stores, not of this repository): that a SPARQL update sent from the console is refused. The Hub sends console SPARQL to the store\'s query endpoint and has no write check of its own on this route.',
        'Not verified: what the OpenSearch SQL mode does with a statement that is not a SELECT; the route forwards the text to the SQL plugin unchanged.'
      ],
      screens: [
        { id: 'consoles', title: 'Query page', src: 'img/wire-consoles.svg', kind: 'wireframe', illustrative: true,
          caption: 'Illustrative wireframe drawn from templates/databases.html, not a screenshot; the query and rows are placeholders. The dashed box is not part of the page: it quotes the answer a reader gets for write Cypher.',
          alt: 'The Query page as a reader: three engine tabs (Community Graph · Neo4j, Repositories Properties · SPARQL, Grimoire Lab · OpenSearch), a code editor, a Run button, Examples and Saved queries buttons, a result table and download buttons CSV, MD, JSON rec and JSON col.' }
      ],
      source: [
        { path: 'src/open_pulse/gui/hub/routes/databases.py', line: 316, label: 'cypher_query(): read transaction unless admin on a writable Hub' },
        { path: 'src/open_pulse/gui/hub/routes/databases.py', line: 272, label: 'sparql_query(): token scope, guard_raw_query' },
        { path: 'src/open_pulse/gui/hub/routes/databases.py', line: 678, label: 'opensearch_query(): SQL or DSL' },
        { path: 'src/open_pulse/gui/hub/routes/databases.py', line: 147, label: 'duckdb_query(): sandbox for readers' },
        { path: 'src/open_pulse/gui/hub/routes/databases.py', line: 243, label: 'save_query(): require_writable' },
        { path: 'src/open_pulse/gui/hub/routes/databases.py', line: 439, label: 'history(): per token' },
        { path: 'src/open_pulse/gui/hub/knowledge/sparql.py', line: 148, label: 'guard_raw_query(): SERVICE and \\u refused for a scoped token' },
        { path: 'src/open_pulse/gui/hub/templates/databases.html', line: 591, label: 'download buttons' }
      ],
      status: 'implemented',
      notes: 'The request for this story said "save and export". In the code a reader can export but cannot save to the shared library: POST /api/databases/saved depends on require_writable, and the page ignores the refusal. The page has tabs for Cypher, SPARQL and OpenSearch only; the DuckDB route exists but has no tab (templates/databases.html:1691). The model has no scenario for this story, so it has no step-by-step journey.',
      tags: ['consoles', 'reader'] },

    // ------------------------------------------------------------------ 7
    { id: 'ask-assistant', title: 'Ask the assistant, in the Hub or from an MCP client', actor: 'researcher',
      want: 'to ask a question in plain words and have the assistant query the stores and show its work, from the Agent chat page or from my own MCP client with a reader token',
      soThat: 'I get an answer I can check without writing SPARQL or Cypher myself',
      goal: 'Get an answer built from the stores, with the queries that produced it.',
      trigger: 'The researcher types a question on Agent chat (/agent) and presses "Send"; or an MCP client calls POST /mcp with "Authorization: Bearer <token>".',
      preconditions: ['Signed in as reader or admin (chat), or a valid Hub credential as Bearer token (MCP).', 'A model is configured on the Hub or named in the request (503 otherwise).'],
      outcome: 'The answer is streamed with each tool call and its query. A reader gets the read tools only; the two tools that start jobs (extract_metadata, run_crawler) are offered to and run for an admin on a writable Hub only.',
      acceptance: [
        'Given a reader is signed in on /agent, when they send a question, then the Hub streams the answer from POST /api/ai/chat, and tools run only when the client asked for them. Verified in code: src/open_pulse/gui/hub/routes/ai.py:617, src/open_pulse/gui/hub/routes/ai.py:649.',
        'A request without messages is refused (400), and one without any configured model answers 503 "No model configured". Verified in code: src/open_pulse/gui/hub/routes/ai.py:635, src/open_pulse/gui/hub/routes/ai.py:638.',
        'For a reader, and for everyone while HUB_READONLY is set, the action tools are removed from what the model is offered, and a call to one is refused: "Tool … starts a job and is restricted to admin sessions on a writable hub". Verified in code: src/open_pulse/gui/hub/routes/ai.py:664, src/open_pulse/gui/hub/routes/ai_tools.py:1108, src/open_pulse/gui/hub/routes/ai_tools.py:381.',
        'In "Agent & tools" the two action tools are marked ⚡ and are off by default ("⚡ actions start jobs (off by default)"). Verified in code: src/open_pulse/gui/hub/templates/agent.html:158, src/open_pulse/gui/hub/static/js/agent-chat.js:46.',
        'The query tools refuse writes: SPARQL update keywords, Cypher write clauses and anything but read-only DuckDB statements are rejected before they reach a store, and Cypher runs in a read transaction. Verified in code: src/open_pulse/gui/hub/routes/ai_tools.py:429, src/open_pulse/gui/hub/routes/ai_tools.py:486, src/open_pulse/gui/hub/routes/ai_tools.py:798, src/open_pulse/gui/hub/routes/ai_tools.py:516.',
        'For a token scoped to named graphs, the assistant\'s SPARQL tool is limited to those graphs. Verified in code: src/open_pulse/gui/hub/routes/ai.py:677, src/open_pulse/gui/hub/routes/ai_tools.py:426.',
        'An MCP client must send a Hub credential as "Authorization: Bearer <token>": without one the answer is 401 "Send the hub token as \'Authorization: Bearer <token>\'.", with an invalid or revoked one 401 "Invalid or revoked token.", and after repeated failures 429. Verified in code: src/open_pulse/gui/hub/mcp_server.py:177.',
        'MCP lists the same tools as the chat except the two file tools, and lists and runs the action tools only for an admin on a writable Hub. Verified in code: src/open_pulse/gui/hub/mcp_server.py:55, src/open_pulse/gui/hub/mcp_server.py:71, src/open_pulse/gui/hub/routes/ai_tools.py:392.',
        'An MCP call to a tool the caller may not use answers with the error "Unknown or unavailable tool". Verified in code: src/open_pulse/gui/hub/mcp_server.py:122.',
        'Attaching a file to the chat is admin-only: the upload route refuses a reader (403). Verified in code: src/open_pulse/gui/hub/routes/ai.py:883.',
        'A conversation can be exported as "Markdown (.md)" or "JSON (.json)". Verified in code: src/open_pulse/gui/hub/templates/agent.html:290.',
        'Not verified (needs a running Hub and an LLM): that a real MCP client connects and that answers are correct. Neither was run for this page.'
      ],
      screens: [
        { id: 'agent', title: 'Agent chat and its tools panel', src: 'img/wire-agent.svg', kind: 'wireframe', illustrative: true,
          caption: 'Illustrative wireframe drawn from templates/agent.html and static/js/agent-chat.js, not a screenshot; the question, query and answer are placeholders. "Agent & tools" is a dialog opened with ⚙; it is drawn beside the chat here. The dashed box is not part of the page.',
          alt: 'The Agent chat page as a reader: a question, a line "calling run_cypher", a tool card with its query, an answer, the composer with settings, attach and export buttons and Send; beside it the "Agent & tools" panel with a model selector and tool checkboxes, where "Extract · gimie" and "Crawler" are marked as actions and unchecked.' }
      ],
      source: [
        { path: 'src/open_pulse/gui/hub/routes/ai.py', line: 617, label: 'chat(): tools per request, action tools dropped for readers' },
        { path: 'src/open_pulse/gui/hub/routes/ai_tools.py', line: 1080, label: 'run_tool(): allow-list, role and scope enforced here' },
        { path: 'src/open_pulse/gui/hub/routes/ai_tools.py', line: 381, label: 'ACTION_TOOLS: extract_metadata, run_crawler' },
        { path: 'src/open_pulse/gui/hub/routes/ai_tools.py', line: 392, label: 'can_run_actions(): admin and not read-only' },
        { path: 'src/open_pulse/gui/hub/mcp_server.py', line: 177, label: '_authenticate(): Bearer credential, 401, 429' },
        { path: 'src/open_pulse/gui/hub/mcp_server.py', line: 71, label: '_exposed_specs(): tools by role' },
        { path: 'src/open_pulse/gui/hub/mcp_server.py', line: 112, label: '_on_call_tool(): re-checked on every call' },
        { path: 'src/open_pulse/gui/hub/templates/agent.html', line: 125, label: '"Agent & tools" dialog' }
      ],
      status: 'implemented',
      notes: 'The tools panel lists the two action tools for every role; the page does not hide them from a reader, the server drops and refuses them. The paperclip button is drawn for readers too although the upload is admin-only. The model has no scenario for this story (the MCP client is an external system in it), so it has no step-by-step journey.',
      tags: ['assistant', 'mcp', 'reader'] },

    // ------------------------------------------------------------------ 8
    { id: 'visit-public', title: 'Read the knowledge pages without signing in', actor: 'visitor',
      want: 'to open the catalog, an entity page and the CHAOSS pages without an account when the node allows it',
      soThat: 'I can look at what the node publishes, and I am asked to sign in only for the rest',
      scenario: 'browse-entity', steps: [1, 10],
      goal: 'Read what the node publishes without an account.',
      trigger: 'A visitor opens /hub or an entity address on a node that sets HUB_PUBLIC_KNOWLEDGE.',
      preconditions: ['The node sets HUB_PUBLIC_KNOWLEDGE (off by default).'],
      outcome: 'The knowledge pages, the CHAOSS pages and their read APIs answer without credentials. Every other page sends the browser to the sign-in page and brings the person back after signing in.',
      acceptance: [
        'Given the node sets HUB_PUBLIC_KNOWLEDGE, when a visitor opens /hub, an entity page, the CHAOSS pages or their read APIs without credentials, then they are served, with no named-graph limit. Verified in code: src/open_pulse/gui/hub/auth.py:348, src/open_pulse/gui/hub/routes/hub.py:743, src/open_pulse/gui/hub/chaoss/routes.py:288.',
        'The setting is off by default; then the same pages require signing in. Verified in code: src/open_pulse/gui/hub/config.py:260, src/open_pulse/gui/hub/auth.py:351.',
        'The other pages (/, Query, Agent chat, Settings and the operator pages) always require signing in: a browser is redirected to /login?next=<the page it asked for>, and an API client gets 401 with a Basic challenge. Verified in code: src/open_pulse/gui/hub/main.py:216, src/open_pulse/gui/hub/main.py:325, src/open_pulse/gui/hub/main.py:343.',
        'Changing routes of the knowledge area ("Enrich now", resolving or deleting a backlog entry) stay admin-only on a public node. Verified in code: src/open_pulse/gui/hub/routes/hub.py:1683, tests/test_security_authz.py:221.',
        'The sign-in page has one "Password" field and the button "Enter the hub"; it accepts the admin password, the shared reader password or a reader token. A wrong one returns to the page with "Incorrect password. Try again.", keeping the page first asked for. Verified in code: src/open_pulse/gui/hub/templates/login.html:122, src/open_pulse/gui/hub/templates/login.html:129, src/open_pulse/gui/hub/routes/login.py:122.',
        'After signing in the person lands on the page first asked for; only an address on the same site is accepted, anything else becomes /hub/. Verified in code: src/open_pulse/gui/hub/routes/login.py:56, src/open_pulse/gui/hub/routes/login.py:136.',
        'After 10 wrong attempts within 300 seconds from one client, further attempts are turned away until the window passes, without checking the password. Verified in code: src/open_pulse/gui/hub/auth.py:62, src/open_pulse/gui/hub/routes/login.py:111.',
        'A session lasts 12 hours. Verified in code: src/open_pulse/gui/hub/auth.py:53.',
        'Not verified (the app was not run): what the sidebar shows to a visitor. The layout falls back to the admin role when a request carries no role (templates/base.html:138), and the public gate sets none (auth.py:348), so the Admin links and "Sign out" would be drawn for a visitor; the pages behind those links still require signing in.'
      ],
      screens: [
        { id: 'public-catalog', title: 'Hub home, the page a visitor lands on', src: '../architecture-explorer/img/wire-catalog.svg', step: 1, kind: 'wireframe', illustrative: true,
          caption: 'Illustrative wireframe drawn from templates/hub/home.html, not a screenshot; placeholder content. Reused from the architecture explorer; it was drawn for a signed-in person, the content area is the same for a visitor.',
          alt: 'The Hub home page: a "Look up an entity" card with a search box and an Open button, a band of counts per entity type, and a catalog grid with filters and paging.' },
        { id: 'login', title: 'Sign-in page, for everything else', src: 'img/wire-login.svg', kind: 'wireframe', illustrative: true,
          caption: 'Illustrative wireframe drawn from templates/login.html, not a screenshot. The organisation and contact address are placeholders. The banner "Incorrect password. Try again." shows only after a failed attempt. The dashed box and the notes on the right are not part of the page.',
          alt: 'The sign-in page: the Open Pulse name, a line that says whom to write to for access, the banner "Incorrect password. Try again.", one Password field and the button "Enter the hub".' }
      ],
      source: [
        { path: 'src/open_pulse/gui/hub/auth.py', line: 336, label: 'maybe_require_auth(): no sign-in when HUB_PUBLIC_KNOWLEDGE is set' },
        { path: 'src/open_pulse/gui/hub/config.py', line: 260, label: 'HUB_PUBLIC_KNOWLEDGE, default false' },
        { path: 'src/open_pulse/gui/hub/main.py', line: 216, label: '401 handler: browsers go to /login?next=…' },
        { path: 'src/open_pulse/gui/hub/routes/login.py', line: 102, label: 'login_submit(): throttle, credential, session, redirect' },
        { path: 'src/open_pulse/gui/hub/routes/login.py', line: 56, label: '_safe_next(): same-site paths only' },
        { path: 'src/open_pulse/gui/hub/templates/login.html', line: 126, label: 'the sign-in form' },
        { path: 'src/open_pulse/gui/hub/templates/base.html', line: 138, label: 'the sidebar role falls back to admin' }
      ],
      status: 'implemented',
      notes: 'The journey is the first ten steps of the model\'s browse scenario; its steps name the researcher, a visitor takes the same steps without a session. The sign-in page is outside that journey, so it is listed after it. On a public node a scoped reader token is not limited on these pages either: the public gate clears the named-graph limit before any credential is read (auth.py:348-350).',
      tags: ['access', 'public'] },

    // ------------------------------------------------------------------ 9
    { id: 'index-source', title: 'Index a source through the Sources service', actor: 'operator',
      want: 'to hand the Sources service a list of repositories and read back what was ingested, skipped and failed',
      soThat: 'they are in the source index, searchable by meaning and visible in the Hub catalog',
      scenario: 'index-source',
      acceptance: [
        'Given the service has an API token configured and the operator sends it as a bearer token, when they POST /v2/indices/github_repos/ingest with a list of owner/name handles, then the answer is 202 with a job id, the status "pending" and the address to poll. Verified in code: src/open-pulse-sources/open_pulse_sources/service/api.py:454, src/open-pulse-sources/open_pulse_sources/service/api.py:478, src/open-pulse-sources/open_pulse_sources/service/api.py:490.',
        'Authentication fails closed: with no API_TOKEN configured every request answers 503 "Auth not configured: API_TOKEN is unset"; without a bearer token 401 "Missing bearer token"; with a wrong one 401 "Invalid bearer token". Verified in code: src/open-pulse-sources/open_pulse_sources/service/auth.py:26, src/open-pulse-sources/open_pulse_sources/service/auth.py:32, src/open-pulse-sources/open_pulse_sources/service/auth.py:39.',
        'When the job store is not available (the service cache is disabled) the request answers 503 and no job is created. Verified in code: src/open-pulse-sources/open_pulse_sources/service/api.py:468.',
        'A request names between 1 and 1000 repositories and no other field. Verified in code: src/open-pulse-sources/open_pulse_sources/service/api_models.py:16, src/open-pulse-sources/open_pulse_sources/service/api_models.py:51.',
        'A job is pending, then running, then completed or failed. Verified in code: src/open-pulse-sources/open_pulse_sources/service/api_models.py:20, src/open-pulse-sources/open_pulse_sources/service/indices/github_repos.py:100, src/open-pulse-sources/open_pulse_sources/service/indices/github_repos.py:137, src/open-pulse-sources/open_pulse_sources/service/indices/github_repos.py:152.',
        'Single writer: jobs that write the same index run one after the other behind a per-index lock, a job stays pending while it waits, and the image starts the service with one worker. Verified in code: src/open-pulse-sources/open_pulse_sources/service/indices/_writer_lock.py:9, src/open-pulse-sources/open_pulse_sources/service/indices/github_repos.py:86, src/open-pulse-sources/tools/image/Dockerfile:36.',
        'One repository that fails does not stop the others: each gets its own outcome in the summary, with the counts requested, ingested, skipped_404 and failed. Verified in code: src/open-pulse-sources/open_pulse_sources/service/indices/github_repos.py:69, src/open-pulse-sources/open_pulse_sources/service/indices/github_repos.py:138.',
        'When the GitHub index module is not available on the deployment, the job fails at once with "github index module unavailable on this deployment". Verified in code: src/open-pulse-sources/open_pulse_sources/service/indices/github_repos.py:105.',
        'A failed embed step does not fail the job: it is recorded in the summary under "embed" with ok false and the error, and the job is completed. Verified in code: src/open-pulse-sources/open_pulse_sources/service/indices/_embed_step.py:156, src/open-pulse-sources/open_pulse_sources/service/indices/github_repos.py:137.',
        'Snapshot publication: after the embed step the service checkpoints the index file and publishes a read-only copy "<name>.ro.duckdb" beside it, written to a temporary file and moved into place, with every table except "chunks". Verified in code: src/open-pulse-sources/open_pulse_sources/service/indices/_embed_step.py:161, src/open-pulse-sources/open_pulse_sources/index/_snapshot.py:39, src/open-pulse-sources/open_pulse_sources/index/_snapshot.py:100, src/open-pulse-sources/open_pulse_sources/index/_snapshot.py:118.',
        'A snapshot that fails, or is skipped because one was published within the configured minimum interval, does not fail the job; the summary says "published": false with the reason or the error. Verified in code: src/open-pulse-sources/open_pulse_sources/index/_snapshot.py:93, src/open-pulse-sources/open_pulse_sources/index/_snapshot.py:128, src/open-pulse-sources/open_pulse_sources/service/indices/_embed_step.py:120.',
        'GET /v2/indices/jobs/{job_id} needs the same bearer token and returns the job record; an unknown id answers 404. Verified in code: src/open-pulse-sources/open_pulse_sources/service/api.py:1854, src/open-pulse-sources/open_pulse_sources/service/api.py:1871.',
        'Not verified (nothing was run): that the Hub catalog shows the new rows afterwards, and that the vectors are in the collection.',
        'Not verified as deployable on a node from this repository: infra/open-pulse-stack/docker-compose.yml declares no Sources service; the model draws it as the extractor\'s and the service\'s own compose files declare it.'
      ],
      screens: [
        { id: 'sources-ingest', title: 'The request, the 202 and the finished job', src: 'img/wire-sources-ingest.svg', step: 22, kind: 'wireframe', illustrative: true,
          caption: 'Illustrative terminal wireframe, not a capture: the service was not called. There is no page for this story, it is an API; the field names are those of the code and every value is a placeholder.',
          alt: 'A terminal: a POST to /v2/indices/github_repos/ingest with a bearer token and two repository handles, answered 202 with a job id and the status pending; a GET of the job answered 200 with the status completed and a summary of requested, ingested, skipped and failed items, the embed step, the checkpoint and the published snapshot; and the same POST without a token answered 401 "Missing bearer token".' }
      ],
      source: [
        { path: 'src/open-pulse-sources/open_pulse_sources/service/api.py', line: 460, label: 'github_ingest_post(): 202, job pending, background task' },
        { path: 'src/open-pulse-sources/open_pulse_sources/service/auth.py', line: 13, label: 'verify_token(): 503 when API_TOKEN is unset, 401 otherwise' },
        { path: 'src/open-pulse-sources/open_pulse_sources/service/api_models.py', line: 20, label: 'IndexIngestJobStatus: pending, running, completed, failed' },
        { path: 'src/open-pulse-sources/open_pulse_sources/service/indices/github_repos.py', line: 87, label: 'run_github_repos_ingest_job(): behind the writer lock' },
        { path: 'src/open-pulse-sources/open_pulse_sources/service/indices/_writer_lock.py', line: 19, label: 'serialized_writer(): one job per index at a time' },
        { path: 'src/open-pulse-sources/open_pulse_sources/service/indices/_embed_step.py', line: 125, label: 'run_embed_step(): embed, checkpoint, snapshot; never raises' },
        { path: 'src/open-pulse-sources/open_pulse_sources/index/_snapshot.py', line: 69, label: 'publish_snapshot(): temporary file, then os.replace' },
        { path: 'src/open-pulse-sources/open_pulse_sources/service/api.py', line: 1854, label: 'index_ingest_job_status(): 404 for an unknown job' }
      ],
      status: 'implemented',
      notes: 'The Hub has no page or route for this: the operator calls the Sources service directly, and the extractor triggers the same work for one item (ensure-indexed). The paths are in the open-pulse-sources submodule, so their links point at this repository only when the submodule is checked out. The lock is per index and lives in one process: with more than one worker it would not serialise writers.',
      tags: ['sources', 'admin', 'api'] },

    // ------------------------------------------------------------------ 10
    { id: 'webkit-dashboard', title: 'Build and publish a dashboard on a node\'s data', actor: 'researcher',
      want: 'to describe a dashboard to my coding agent and have it query a node with my reader token, bake the answers at build time and publish a static site',
      soThat: 'other researchers and visitors can read it without credentials, and every number on it says where it comes from',
      goal: 'A published dashboard on the node\'s data that holds no credential.',
      trigger: 'The author copies the open-pulse-webkit template (or installs its plugin), puts a reader token in .env and types /new-dashboard in a coding agent.',
      preconditions: ['The author holds a reader token issued by the node operator (story "Issue a scoped reader token and revoke it").', 'The node is reachable through its HTTPS gateway: the Hub, and the SPARQL endpoint under /sparql.', 'Node.js and a coding agent that reads the kit\'s skills.'],
      outcome: 'A static site in src/your-web/ whose data was queried at build time and shipped as JSON. Viewers open it without credentials and never call the node. Each page carries the attribution bar and each data card the "How is this computed?" disclosure.',
      acceptance: [
        'Given the author has put a reader token in .env, when they run "npm run check-connectivity", then five endpoints are checked through the gateway (Cypher, SPARQL, OpenSearch, the CHAOSS API and the Hub) and each prints ✔, ✖ or, for a value still a placeholder, a skip. Verified in code: src/open-pulse-webkit/tools/check-connectivity.mjs:122, src/open-pulse-webkit/tools/check-connectivity.mjs:138, src/open-pulse-webkit/tools/check-connectivity.mjs:156, src/open-pulse-webkit/tools/check-connectivity.mjs:172, src/open-pulse-webkit/tools/check-connectivity.mjs:183, src/open-pulse-webkit/tools/check-connectivity.mjs:65.',
        'One credential covers every read: it is sent as HTTP Basic, and the Hub checks only the password part. Verified in code: src/open-pulse-webkit/.env.example:19, src/open-pulse-webkit/tools/check-connectivity.mjs:69, src/open_pulse/gui/hub/auth.py:280.',
        'SPARQL goes to <gateway>/sparql/query: the edge proxy strips /sparql and forwards to the SPARQL proxy, which asks the Hub whether the credential is valid (allowed, 401, or 429 after repeated failures). Verified in code: src/open-pulse-webkit/tools/check-connectivity.mjs:141, infra/services/edge-proxy/Caddyfile:43, infra/services/sparql-proxy/Caddyfile:74, src/open_pulse/gui/hub/routes/system.py:61.',
        'On that SPARQL path a reader token\'s named-graph scope is not applied: a valid token reads the whole store. Verified in code: src/open_pulse/gui/hub/routes/system.py:66.',
        'Cypher goes to the Hub\'s console route, where a reader runs in a read transaction and a write is refused (403). Verified in code: src/open-pulse-webkit/.claude/skills/query-neo4j/SKILL.md:8, src/open_pulse/gui/hub/routes/databases.py:316, src/open_pulse/gui/hub/routes/databases.py:373.',
        'OpenSearch goes to the Hub\'s console route, as SQL or as a search body. Verified in code: src/open-pulse-webkit/.claude/skills/query-opensearch/SKILL.md:8, src/open_pulse/gui/hub/routes/databases.py:678.',
        'CHAOSS metrics are read from GET /api/v1/metrics/chaoss/…, and collections from /api/hub/c/…. Verified in code: src/open-pulse-webkit/.claude/skills/query-chaoss/SKILL.md:25, src/open_pulse/gui/hub/chaoss/routes.py:632, src/open-pulse-webkit/.claude/skills/op-collections/SKILL.md:62, src/open_pulse/gui/hub/routes/hub.py:723.',
        'Running or stopping a quest and controlling a crawl need an admin credential; with a reader token the Hub answers 403 "Reader sessions can\'t trigger mutating endpoints." Verified in code: src/open-pulse-webkit/.env.example:28, src/open_pulse/gui/hub/auth.py:385.',
        'The wizard is told never to ask for a credential in the chat, to add .env to .gitignore before the author creates it, and to scaffold nothing until the author has approved a one-page plan (DASHBOARD.md). Verified in code: src/open-pulse-webkit/.claude/skills/new-dashboard/SKILL.md:14, src/open-pulse-webkit/.claude/skills/new-dashboard/SKILL.md:27, src/open-pulse-webkit/.claude/skills/new-dashboard/SKILL.md:95.',
        'The default is a static site: a build-time script (scripts/fetch-data.mjs) queries the stores and writes JSON into src/data/, so the credential stays at build time; live data needs a server-side proxy that holds it, never client code. Verified in code: src/open-pulse-webkit/.claude/skills/new-dashboard/SKILL.md:91, src/open-pulse-webkit/.claude/skills/new-dashboard/SKILL.md:110, src/open-pulse-webkit/README.md:251.',
        'Every route must show the attribution bar "Built using openpulse.science at <build timestamp>", and every data card the same "How is this computed?" disclosure with the fields Source, Method, Refresh and Caveats. Verified in code: src/open-pulse-webkit/.claude/skills/frontend-dev/SKILL.md:87, src/open-pulse-webkit/.claude/skills/frontend-dev/SKILL.md:88, src/open-pulse-webkit/README.md:166.',
        'Not verified: that a generated dashboard follows these rules. The wizard, the snapshot script and the two required parts are instructions to a coding agent in the skill files; the kit ships no app and has no code or test that enforces them, and no dashboard was generated for this page.',
        'Not verified (nothing was run): the connectivity check against a node, and publishing to a static host.'
      ],
      screens: [
        { id: 'webkit-page', title: 'A page of a generated dashboard', src: 'img/wire-webkit-dashboard.svg', kind: 'wireframe', illustrative: true,
          caption: 'Illustrative wireframe, not a screenshot and not an existing page: the kit ships no app, each author\'s agent generates the pages. It shows the two parts the skills require, the attribution bar and a metric card with its "How is this computed?" disclosure open; everything else is placeholder. The dashed box is not part of the page.',
          alt: 'A dashboard page: at the very top a bar "Built using openpulse.science at <build timestamp>", a header with the dashboard title and theme links, three metric cards, the first with an open "How is this computed?" panel listing Source, Method, Refresh and Caveats, and a chart card with the same disclosure closed.' }
      ],
      source: [
        { path: 'src/open-pulse-webkit/README.md', line: 45, label: 'the /new-dashboard wizard' },
        { path: 'src/open-pulse-webkit/.env.example', line: 21, label: 'OPENPULSE_ENDPOINT and OPENPULSE_AUTH: one gateway, one reader token' },
        { path: 'src/open-pulse-webkit/tools/check-connectivity.mjs', line: 122, label: 'the five checks through the gateway' },
        { path: 'src/open-pulse-webkit/.claude/skills/new-dashboard/SKILL.md', line: 91, label: 'publishing: static with build-time snapshots, or a server-side proxy' },
        { path: 'src/open-pulse-webkit/.claude/skills/frontend-dev/SKILL.md', line: 87, label: 'required: attribution bar and provenance disclosure' },
        { path: 'infra/services/edge-proxy/Caddyfile', line: 43, label: '/sparql/* to the SPARQL proxy, the rest to the Hub' },
        { path: 'src/open_pulse/gui/hub/routes/system.py', line: 61, label: 'store_auth(): the check behind the SPARQL proxy' },
        { path: 'src/open_pulse/gui/hub/routes/databases.py', line: 316, label: 'cypher_query(): read transaction for a reader' },
        { path: 'src/open_pulse/gui/hub/chaoss/routes.py', line: 632, label: 'chaoss_api_repo_metrics()' }
      ],
      status: 'implemented',
      notes: 'Who is who: the author is a researcher who holds a reader token and works with a coding agent in their own repository; the model has no separate person for the author. The viewers are researchers and visitors, who open the published site and never reach the node. The model has no scenario for this story, so it has no step-by-step journey; in order, the author runs the wizard and the query skills, they call the gateway with the reader token (SPARQL, the Cypher and OpenSearch consoles, the CHAOSS API), the answers are baked into JSON at build time, and the static site is published. "Implemented" describes the kit and the Hub routes it calls; the dashboard itself is generated per author. The paths under src/open-pulse-webkit are in a submodule.',
      tags: ['webkit', 'dashboard', 'reader'] }
  ]
};
