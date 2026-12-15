"""Figures for the Open Pulse project deck.

    python -B figures.py figs.json

One function per FIG marker in deck.src.html. Names and ids follow
docs/development/c4-model/project-brief.md so the deck and the architecture
explorer agree. Category colours: c1 = application or service, c2 = database
or index, c3 = directory of files. Layout rule for architecture figures:
left = crawling and parsing, right = operations.
"""
import sys

sys.dont_write_bytecode = True   # importing diagrams.py must not leave a __pycache__ folder behind

from diagrams import Dg, Seq, centred, flow, row, save_figs


def legend():
    """Notation key: element types, the three category colours, line styles."""
    g = Dg("lg", 1200, 240, "Notation key: element types on the first row, the three category "
                           "colours and the line styles on the second.")
    items = [
        ("PERSON", "Person", "person", "rect"),
        ("SOFTWARE SYSTEM", "System in scope", "system", "rect"),
        ("EXTERNAL", "External system", "ext", "rect"),
        ("COMPONENT", "Module or function", "code", "rect"),
    ]
    for (tag, title, kind, shape), x in zip(items, row(4, 270)):
        g.node(f"i-{kind}", x, 10, 270, 84, title, tag=tag, kind=kind, shape=shape)
    g.text(0, 140, "CATEGORY COLOURS · THE THREE KINDS OF CONTAINER", "tg", anchor="start")
    g.node("k-c1", 0, 150, 220, 70, "Application", "an app or a service", kind="c1")
    g.node("k-c2", 250, 150, 220, 70, "Database or index", "holds queryable data", kind="c2", shape="cyl")
    g.node("k-c3", 500, 150, 220, 70, "Directory of files", "JSON · YAML · DuckDB", kind="c3")
    x0 = 800
    g.text(x0, 140, "LINES", "tg", anchor="start")
    for i, (kind, dash, lab) in enumerate([("ink", False, "call or dependency"),
                                           ("ink", True, "reply, or happens later"),
                                           ("accent", False, "the request of a person")]):
        y = 166 + i * 24
        g.edge([(x0, y), (x0 + 90, y)], kind=kind, dash=dash)
        g.text(x0 + 104, y + 4, lab, "lab", anchor="start")
    return g.render()


def context():
    """C4 level 1. Left: source platforms. Right: readers, then operations."""
    g = Dg("c1", 1200, 506, "System context: on the left the source platforms Open Pulse crawls, ingests or looks "
                           "up; in the middle Open Pulse; on the right a researcher, a visitor and an MCP client "
                           "who read, then GrimoireLab and the node operator; below, the LLM and embedding API.")
    CW, CG, CH, PITCH = 142, 8, 30, 36
    cx = [8, 8 + CW + CG, 8 + 2 * (CW + CG)]
    wide = 2 * CW + CG

    def chips(y0, names):
        col, y = 0, y0
        for name in names:
            w = wide if name.startswith("=") else CW
            name = name.lstrip("=")
            if col + (2 if w == wide else 1) > 3:
                col, y = 0, y + PITCH
            g.node("x-" + name, cx[col], y, w, CH, name, kind="ext")
            col += 2 if w == wide else 1
        return y + CH

    g.boundary(0, 0, 458, 110, "CRAWLED AND INGESTED")
    chips(30, ["GitHub", "Hugging Face", "Zenodo", "Infoscience", "=GitLab (EPFL, ETHZ, SDSC)"])
    g.boundary(0, 124, 458, 182, "INGESTED BY THE SOURCES SERVICE ONLY")
    chips(154, ["OpenAlex", "ORCID", "ROR", "SNSF", "SWISSUbase", "RenkuLab", "Docker Hub", "OA Monitor",
                "EPFL Graph", "=ETH Research Collection"])
    g.boundary(0, 320, 458, 110, "LOOK-UPS: CRAWLER, GME, HUB FACETS")
    chips(350, ["DataCite", "Wikidata", "Crossref", "=Package registries"])
    g.node("sys", 590, 14, 250, 384, "Open Pulse",
           ["one self-hosted node", "", "sources in →", "graph, RDF, indices,", "metrics out"],
           tag="SOFTWARE SYSTEM", kind="system")
    right = [("researcher", "Researcher", "browses, queries, reads metrics", "PERSON", "person"),
             ("visitor", "Visitor", "public knowledge pages only", "PERSON", "person"),
             ("mcp", "MCP client", "an AI agent calling Hub tools", "EXTERNAL", "ext"),
             ("grimoirelab", "GrimoireLab", "reads projects.json, writes indices", "EXTERNAL · SELF-HOSTED", "ext"),
             ("operator", "Node operator", "runs quests, controls the stack", "PERSON", "person")]
    ys = [14, 92, 170, 248, 326]
    for (id, title, sub, tag, kind), y in zip(right, ys):
        g.node(id, 930, y, 270, 72, title, [sub], tag=tag, kind=kind)
    g.node("llm", 590, 430, 250, 70, "LLM and embedding API", ["OpenAI-compatible"], tag="EXTERNAL", kind="ext")
    g.edge([(590, 55), (458, 55)], label="crawl, ingest", lp=(524, 55))
    g.edge([(590, 215), (458, 215)], label="ingest", lp=(524, 215))
    g.edge([(590, 375), (458, 375)], label="look-ups", lp=(524, 375))
    g.edge([(930, 50), (840, 50)], kind="accent", label="reader", lp=(885, 50))
    g.edge([(930, 128), (840, 128)], kind="accent", label="no sign-in", lp=(885, 128))
    g.edge([(930, 206), (840, 206)], label="MCP", lp=(885, 206))
    g.edge([(840, 284), (930, 284)], both=True)
    g.edge([(930, 362), (840, 362)], kind="accent", label="admin", lp=(885, 362))
    g.edge([(715, 398), (715, 430)])
    g.text(1065, 420, "READERS ABOVE · OPERATIONS BELOW", "tg")
    g.frame("zoom-1", 590, 14, 250, 384, "depart")
    return g.render(maxh=540)


def containers():
    """C4 level 2: seventeen containers, acquisition on the left, operations on the right."""
    g = Dg("c2", 1200, 470, "Containers of Open Pulse from left to right: the crawler, the Sources service and the "
                           "metadata extractor with their stores; the CLI and the quest workspace; Neo4j, Oxigraph "
                           "and the activity indices; the Hub, its database and the WebKit dashboard; the projects "
                           "applier and the GrimoireLab configuration.")
    g.boundary(0, 0, 1200, 462, "OPEN PULSE · ONE NODE · 7 APPLICATIONS · 10 STORES")
    for x, lab in [(8, "ACQUISITION"), (382, "PIPELINE"), (555, "KNOWLEDGE STORES"), (750, "HUB AND READERS"),
                   (980, "OPERATIONS")]:
        g.text(x, 40, lab, "tg", anchor="start")
    # acquisition: stores on the far left, the services next to the pipeline
    g.node("crawl-files", 8, 50, 156, 62, "Crawl job files", "state · snapshots", kind="c3")
    g.node("index-files", 8, 132, 156, 56, "Source index files", "DuckDB per index", kind="c3")
    g.node("qdrant", 8, 198, 156, 56, "Vector index", "Qdrant", kind="c2", shape="cyl")
    g.node("gme-cache", 8, 284, 156, 62, "GME cache and jobs", "SQLite", kind="c2", shape="cyl")
    g.node("crawler", 190, 50, 156, 62, "Crawler API", "BFS from seeds", kind="c1")
    g.node("sources", 190, 132, 156, 122, "Sources service", ["ingests platforms", "embeds · snapshots"], kind="c1")
    g.node("gme", 190, 284, 156, 62, "Metadata extractor", "GME · JSON-LD", kind="c1")
    # pipeline
    g.node("cli", 382, 50, 148, 296, "Open Pulse CLI", ["Typer", "runs quests", "step by step"], kind="c1")
    g.node("quest-files", 382, 384, 148, 62, "Quest workspace", "checkpoints · logs", kind="c3")
    # knowledge stores
    g.node("neo4j", 563, 50, 160, 62, "Neo4j graph", "repos · users · orgs", kind="c2", shape="cyl")
    g.node("oxigraph", 563, 167, 160, 62, "Oxigraph RDF store", "named graphs", kind="c2", shape="cyl")
    g.node("opensearch", 563, 284, 160, 62, "Activity indices", "OpenSearch", kind="c2", shape="cyl")
    # hub and readers
    g.node("hub", 758, 50, 190, 296, "Hub", ["FastAPI", "web UI and API"], kind="c1")
    g.node("hub-db", 758, 384, 190, 62, "Hub database", "SQLite app.db", kind="c2", shape="cyl")
    # operations
    g.node("webkit-dashboard", 985, 50, 207, 70, "WebKit dashboard", "static site · reader token", kind="c1")
    g.node("applier", 985, 176, 207, 70, "Projects applier", "restarts mordred", kind="c1")
    g.node("projects-conf", 985, 284, 207, 62, "GrimoireLab configuration", "projects.json · setup.cfg", kind="c3")
    for a, b, y in [("crawler", "crawl-files", 81), ("sources", "index-files", 160), ("sources", "qdrant", 226),
                    ("gme", "gme-cache", 315)]:
        g.edge([(190, y), (164, y)])
    g.edge([(268, 284), (268, 254)])
    g.edge([(382, 81), (346, 81)])
    g.edge([(382, 315), (346, 315)])
    g.edge([(530, 81), (563, 81)])
    g.edge([(530, 198), (563, 198)])
    g.edge([(456, 346), (456, 384)])
    for y in (81, 198, 315):
        g.edge([(758, y), (723, y)])
    g.edge([(853, 346), (853, 384)])
    g.edge([(985, 85), (948, 85)], kind="accent")
    g.edge([(948, 211), (985, 211)])
    g.edge([(1088, 246), (1088, 284)])
    g.edge([(853, 50), (853, 22), (456, 22), (456, 50)], label="docker exec: quest start", lp=(653, 22))
    g.frame("zoom-1", 0, 0, 1200, 470, "arrive", pad=0)
    g.frame("zoom-2", 758, 50, 190, 296, "depart")
    return g.render(maxh=540)


def hubcomp():
    """C4 level 3: the ten components of the Hub; data on the left, operations on the right."""
    g = Dg("c3", 1200, 450, "Components of the Hub: every request passes auth; the knowledge layer, CHAOSS "
                           "metrics, the consoles and the assistant read the stores on the left through the store "
                           "clients; quest control starts quests in the CLI; on the right the projects builder "
                           "posts to the applier and the stack component uses the Docker socket.")
    g.boundary(230, 0, 740, 442, "HUB · src/open_pulse/gui/hub/")
    g.node("hub-auth", 260, 34, 420, 56, "Auth and tokens", "roles · sessions · reader tokens · graph scope",
           kind="system")
    g.node("hub-pages", 700, 34, 240, 56, "Pages", "server-rendered templates")
    g.node("store-clients", 260, 112, 150, 228, "Store clients",
           ["one SPARQL client", "applies graph scope", "", "failure tracking", "TTL cache"])
    comps = [("knowledge", "Knowledge layer", "catalog · entities"),
             ("chaoss", "CHAOSS metrics", "registry · roll-ups"),
             ("consoles", "Query consoles", "read-only guards"),
             ("assistant", "Assistant and MCP", "LLM chat · tools")]
    for (id, title, sub), y in zip(comps, [112, 172, 232, 292]):
        g.node(id, 450, y, 200, 48, title, sub)
        g.edge([(450, y + 24), (410, y + 24)])
    g.node("quest-control", 260, 366, 190, 56, "Quest control", "launch · status · stop")
    g.node("projects-builder", 720, 172, 220, 48, "Projects builder", "select · preview · apply")
    g.node("ops", 720, 232, 220, 48, "Stack and services", "containers · logs · proxies")
    g.node("stores", 0, 136, 190, 180, "Stores it reads",
           ["Neo4j · Oxigraph", "Activity indices", "Vector index", "DuckDB snapshots"], tag="DATABASES · INDICES",
           kind="c2")
    g.node("t-cli", 0, 362, 190, 64, "Open Pulse CLI", "container", kind="c1")
    g.edge([(260, 226), (190, 226)], label="queries", lp=(225, 208))
    g.edge([(260, 394), (190, 394)], label="exec", lp=(225, 376))
    g.node("t-app", 1010, 164, 190, 64, "Projects applier", "container", kind="c1")
    g.node("t-dock", 1010, 244, 190, 64, "Docker socket", "compose · containers", kind="ext")
    g.node("hubdb", 1010, 340, 190, 64, "Hub database", "SQLite app.db", kind="c2", shape="cyl")
    g.edge([(940, 196), (1010, 196)], label="POST", lp=(975, 178))
    g.edge([(940, 262), (1010, 262)], label="SDK", lp=(975, 244))
    g.edge([(830, 280), (830, 372), (1010, 372)], label="history", lp=(900, 372))
    g.frame("zoom-2", 0, 0, 1200, 450, "arrive", pad=0)
    return g.render(maxh=540)


def clicomp():
    """The seven components of the CLI, in call order."""
    g = Dg("cc", 1200, 290, "Components of the CLI: commands call the quest runner, which validates the quest "
                           "config and hands tasks to the orchestrator; the orchestrator runs the pipeline steps "
                           "and writes the checkpoint; steps use the service clients and the applier client.")
    xs = row(5, 196)
    top = [("commands", "Commands", "Typer groups", "code"),
           ("runner", "Quest runner", "run_pipeline · retry", "code"),
           ("orchestrator", "Orchestrator", "run_sequential", "system"),
           ("steps", "Pipeline steps", "STEP_REGISTRY", "code"),
           ("clients", "Service clients", "ServiceContainer", "code")]
    for (id, title, sub, kind), x in zip(top, xs):
        g.node(id, x, 20, 196, 76, title, sub, kind=kind)
    for (a, *_a), (b, *_b) in zip(top, top[1:]):
        g.link(a, b)
    g.node("quest-config", xs[1], 196, 196, 76, "Quest config", "QuestConfig · pydantic")
    g.node("quest-files", xs[2], 196, 196, 76, "Quest workspace", "checkpoints · artefacts", kind="c3")
    g.node("applier-client", xs[3], 196, 196, 76, "Applier client", "shared with the Hub")
    g.link("runner", "quest-config", "validates YAML")
    g.link("orchestrator", "quest-files", "writes checkpoint")
    g.link("steps", "applier-client", "projects.json")
    g.text(xs[4] + 98, 150, "clients for: crawler, GME,", "lab")
    g.text(xs[4] + 98, 168, "Neo4j, SPARQL store", "lab")
    return g.render()


def questflow():
    """The seven steps of a quest in registry order."""
    steps = [
        ("crawler", "crawler", "seeds → crawler-graph.json", "c1"),
        ("frontier_extend", "frontier_extend", "extra crawl rounds from the frontier", "c1"),
        ("neo4j_upload", "neo4j_upload", "graph file → Repo, User, Org", "c2"),
        ("metadata_extractor", "metadata_extractor", "one JSON-LD file per repository", "c1"),
        ("sparql_upload", "sparql_upload", "N-Triples → a named graph", "c2"),
        ("apply_grimoire_projects", "apply_grimoire_projects", "projects.json → the applier", "c1"),
        ("archive_outputs", "archive_outputs", "zips the JSON-LD directory", "c3"),
    ]
    g = flow("qf", steps, "Seven steps in order: crawler, frontier_extend, neo4j_upload, metadata_extractor, "
                          "sparql_upload, apply_grimoire_projects, archive_outputs.", per_row=4, box_h=70,
             row_gap=56, H=250)
    return g.render()


def questseq():
    """Key flow 1: run a quest, from the Hub button to the finished checkpoint."""
    s = Seq("qs", [("hub", "Hub", "quest control"), ("cli", "Open Pulse CLI", "runner · steps"),
                   ("crawler", "Crawler API"), ("gme", "GME", "extractor"),
                   ("stores", "Neo4j · Oxigraph", "the two graphs"), ("applier", "Projects applier")],
            "Sequence: the Hub starts a quest in the CLI container; the CLI crawls, loads Neo4j, extracts "
            "metadata, loads Oxigraph, posts projects.json to the applier, archives and marks the checkpoint "
            "complete; the Hub reads the run log.")
    s.m("hub", "cli", ["docker exec:", "quest start"], kind="accent")
    s.self_("cli", "validate quest YAML")
    s.self_("cli", "checkpoint: in_progress")
    s.m("cli", "crawler", ["…/crawl/graphql", "poll · fetch graph"])
    s.m("crawler", "cli", "crawler-graph.json", ret=True)
    s.m("cli", "stores", "neo4j_upload: MERGE Repo, User, Org and their relations")
    s.m("cli", "gme", "POST /v2/extract · poll the job, per repo")
    s.m("gme", "cli", "JSON-LD → <owner__repo>.json", ret=True)
    s.m("cli", "stores", ["sparql_upload: N-Triples → POST /store?graph=<g>", "when publishing: ADD <g> TO DEFAULT"])
    s.m("cli", "applier", "apply_grimoire_projects: POST /apply with projects.json")
    s.self_("cli", "archive_outputs: zip")
    s.self_("cli", "checkpoint: complete")
    s.m("cli", "hub", "run log → status", ret=True, kind="accent")
    return s.render()


def ckstates():
    """State machine of the quest checkpoint."""
    g = Dg("ck", 600, 330, "Checkpoint states: in_progress, then complete when the last step is done, or "
                           "failed when a step raised; resume moves failed back to in_progress.")
    g.node("p", 20, 40, 190, 56, "in_progress", kind="c1", shape="pill")
    g.node("c", 400, 40, 180, 56, "complete", kind="c3", shape="pill")
    g.node("f", 20, 236, 190, 56, "failed", kind="c2", shape="pill")
    g.link("p", "c", "last step done", kind="c3")
    g.edge([(150, 96), (150, 236)], kind="c2", label="a step raised", lp=(205, 150))
    g.edge([(70, 236), (70, 96)], dash=True, label="--resume", lp=(46, 190))
    g.text(400, 150, "rewritten after each", "lab", anchor="start")
    g.text(400, 168, "finished step, still", "lab", anchor="start")
    g.text(400, 186, "in_progress", "lab", anchor="start")
    g.text(400, 250, "failed keeps failed_task", "lab", anchor="start")
    g.text(400, 268, "and completed_tasks", "lab", anchor="start")
    return g.render()


def browseseq():
    """Key flow 2: browse the catalog, then open one entity."""
    s = Seq("bs", [("b", "Researcher", "browser"), ("r", "Hub routes", "routes/hub.py"),
                   ("k", "Knowledge layer", "catalog · registry"), ("d", "Index files", "DuckDB snapshots"),
                   ("s", "Graph stores", "RDF · graph · vectors")],
            "Sequence: the catalog page is served from DuckDB snapshots; opening an entity returns a skeleton, "
            "then an event stream resolves the entity from Oxigraph, Neo4j and Qdrant; panels load lazily.")
    s.band("box", ["CATALOG"])
    s.m("b", "r", "GET /api/hub/catalog", kind="accent")
    s.m("r", "k", "catalog.browse")
    s.m("k", "d", "read-only SQL")
    s.m("r", "b", "one page of entries", ret=True, kind="accent")
    s.end()
    s.band("box", ["ENTITY"])
    s.m("b", "r", ["GET /hub/{ref}", "→ page skeleton"], kind="accent")
    s.m("b", "r", ["EventSource:", "resolve-stream/{ref}"], kind="accent")
    s.self_("r", "pin the graph scope")
    s.m("r", "k", "registry.resolve")
    s.m("k", "s", "build_entity: SPARQL facts, neighbours, vectors")
    s.m("r", "b", "SSE: status, entity", ret=True, kind="accent")
    s.m("b", "r", "lazy panels", kind="accent")
    s.end()
    s.note("r", "s", "a reference nobody can resolve is recorded in hub_wanted")
    return s.render()


def chaoss():
    """Key flow 3: one metric, three stores, and what happens when one fails."""
    g = Dg("ch", 1200, 296, "A metric request runs the guarded compute of a MetricSpec, which queries Neo4j, "
                           "Oxigraph and OpenSearch; a failed store is recorded, the result is marked unavailable "
                           "and the project roll-up leaves it out.")
    g.node("req", 0, 44, 210, 76, "API request", "window snapped to a choice")
    g.node("spec", 270, 44, 240, 76, "MetricSpec.compute", "guarded wrapper", kind="system")
    g.node("fn", 570, 44, 240, 76, "_metric_contributors", "one function per metric")
    g.node("s1", 900, 0, 300, 52, "Neo4j", "CONTRIBUTES_TO edges", kind="c2")
    g.node("s2", 900, 62, 300, 52, "Oxigraph", "pulse:hasContribution", kind="c2")
    g.node("s3", 900, 124, 300, 52, "OpenSearch", "author_uuid cardinality", kind="c2")
    g.link("req", "spec")
    g.link("spec", "fn")
    g.edge([(810, 62), (855, 62), (855, 26), (900, 26)])
    g.edge([(810, 88), (900, 88)])
    g.edge([(810, 104), (855, 104), (855, 150), (900, 150)])
    with g.step():
        g.node("log", 570, 214, 240, 70, "FailureLog", "track_failures scope", kind="code")
        g.edge([(1050, 176), (1050, 249), (810, 249)], dash=True, label="record_failure", lp=(940, 249))
    with g.step():
        g.node("un", 270, 214, 240, 70, "mark_unavailable", "value “—” · unavailable=True", kind="system")
        g.link("log", "un")
    with g.step():
        g.node("roll", 0, 214, 210, 70, "rollup.aggregate", "left out, and counted")
        g.link("un", "roll")
    return g.render()


def applyseq():
    """Key flow 4: apply GrimoireLab projects through the applier and mordred."""
    s = Seq("as", [("op", "Node operator", "Projects page"), ("hub", "Hub", "projects builder"),
                   ("oxi", "Oxigraph", "RDF store"), ("app", "Projects applier", "FastAPI sidecar"),
                   ("mor", "mordred", "GrimoireLab"), ("os", "Activity indices", "OpenSearch")],
            "Sequence: the operator builds a selection from SPARQL, the Hub posts projects.json to the applier, "
            "the applier derives the GitHub backends, writes the file and restarts mordred, which later fills "
            "the activity indices.")
    s.m("op", "hub", "build-from-filters", kind="accent")
    s.m("hub", "oxi", "SPARQL selection")
    s.m("oxi", "hub", "repository URLs", ret=True)
    s.self_("hub", "build_projects_json")
    s.m("op", "hub", "Apply", kind="accent")
    s.m("hub", "app", "POST /apply · bearer · projects.json")
    s.self_("app", "derive github:*")
    s.self_("app", "write projects.json")
    s.m("app", "mor", "docker restart")
    s.m("app", "hub", "status: applied", ret=True)
    s.band("box", ["LATER"])
    s.self_("mor", "read projects.json")
    s.m("mor", "os", "raw + enriched")
    s.end()
    return s.render()


def model():
    """The records in four stores and the identifiers that connect them."""
    g = Dg("dm", 1200, 470, "Data model across four stores: Repo, User and Org nodes in Neo4j; software, "
                           "contribution and person resources in Oxigraph; commit and pull request documents in "
                           "OpenSearch; reader tokens and their access log in the Hub database. A repository URL "
                           "connects the first three.")
    cols = [(0, "NEO4J · crawl graph"), (310, "OXIGRAPH · metadata graph"),
            (620, "OPENSEARCH · activity"), (930, "HUB DATABASE · app.db")]
    for x, label in cols:
        g.boundary(x, 0, 270, 462, label)
    W = 240
    g.entity("repo", 15, 34, W, "Repo", ["full_name  (key, a URL)", "owner · platform", "subkind · is_explored"],
             kind="system")
    g.entity("user", 15, 196, W, "User", ["login  (key, a URL)", "name · platform"])
    g.entity("org", 15, 340, W, "Org", ["login  (key, a URL)", "name · platform"])
    g.entity("ssc", 325, 34, W, "schema:SoftwareSourceCode",
             ["IRI = the repository URL", "pulse:githubRepositoryHandle", "gme:license_name, …"], kind="system")
    g.entity("contrib", 325, 196, W, "pulse:Contribution",
             ["pulse:contributionTo", "pulse:lastContributionDate"])
    g.entity("person", 325, 340, W, "schema:Person", ["pulse:hasContribution", "pulse:githubUsername"])
    g.entity("commit", 635, 34, W, "git commit", ["origin = the repository URL", "author_uuid", "grimoire_creation_date"],
             caption="git_*_enriched", kind="system")
    g.entity("pull", 635, 196, W, "pull request", ["origin", "merged"], caption="github-pull_enriched")
    g.entity("tok", 945, 34, W, "reader_tokens", ["id", "label · token_sha256", "scope_json · revoked_at"])
    g.entity("acc", 945, 196, W, "token_access", ["token_id → reader_tokens", "ts · method · kind · path"])
    g.link("user", "repo", "CONTRIBUTES_TO")
    g.link("user", "org", "MEMBER_OF")
    g.link("contrib", "ssc", "contributionTo")
    g.link("person", "contrib", "hasContribution")
    g.link("acc", "tok", "token_id")
    g.edge([(255, 70), (325, 70)], dash=True, kind="accent", both=True)
    g.edge([(565, 70), (635, 70)], dash=True, kind="accent", both=True)
    g.text(775, 360, "dashed: the same", "lab lab-accent")
    g.text(775, 378, "repository URL in", "lab lab-accent")
    g.text(775, 396, "three stores", "lab lab-accent")
    g.text(1065, 330, "named-graph IRIs", "lab")
    g.text(1065, 348, "of Oxigraph are kept", "lab")
    g.text(1065, 366, "in scope_json", "lab")
    return g.render(maxh=540)


def deploy():
    """Deployment: acquisition on the left, the gateway on the right."""
    g = Dg("dp", 1200, 470, "Deployment on one Docker host, left to right: the crawler and extractor profiles, and "
                           "the Sources service that this stack file does not declare yet; the CLI container; the "
                           "stores; the Hub and the SPARQL proxy; the edge proxy that browsers and dashboards "
                           "reach; the GrimoireLab overlay.")
    g.node("g-crawler", 0, 44, 250, 70, "crawler", ["open-pulse-crawler"], tag="PROFILE crawler", kind="c1")
    g.node("g-extractor", 0, 134, 250, 96, "git-metadata-extractor",
           ["gme-qdrant · gme-gimie-api", "selenium"], tag="PROFILE extractor", kind="c1")
    g.node("g-sources", 0, 256, 250, 104, "Sources service",
           ["gme-sources: declared only in the", "GME and sources compose files"],
           tag="NOT IN THIS STACK FILE YET", kind="c1", dash=True)
    g.node("cli", 290, 44, 160, 80, "open-pulse-cli", ["Hub's image"], tag="CLI OVERLAY", kind="c1")
    g.node("oxi", 480, 180, 180, 80, "Oxigraph", ["oxigraph"], tag="PROFILE sparql", kind="c2", shape="cyl")
    g.node("neo", 480, 300, 180, 80, "Neo4j", ["neo4j"], tag="ALWAYS ON", kind="c2", shape="cyl")
    g.node("hub", 730, 44, 180, 80, "Hub", ["container port 8000"], tag="PROFILE hub", kind="c1")
    g.node("sp", 730, 180, 180, 80, "SPARQL proxy", ["Caddy · port 7878"], tag="PROFILE sparql", kind="code")
    g.node("edge", 1020, 112, 180, 80, "Edge proxy", ["Caddy · TLS"], tag="PROFILE edge", kind="code")
    g.node("who", 1020, 262, 180, 76, "Browser", ["dashboard · agent"], tag="PERSON OR CLIENT", kind="person")
    g.node("g-grim", 730, 380, 470, 84, "GrimoireLab overlay",
           ["mordred · sortinghat · opensearch-node1", "projects-applier · mariadb · valkey …"],
           kind="code", dash=True)
    g.edge([(730, 84), (450, 84)], label="docker exec", lp=(590, 84))
    g.edge([(730, 220), (660, 220)])
    g.text(695, 206, "forwards", "lab")
    g.edge([(820, 180), (820, 124)], dash=True, label="forward_auth", lp=(820, 152))
    g.edge([(1020, 135), (965, 135), (965, 84), (910, 84)], label="other paths", lp=(965, 108))
    g.edge([(1020, 170), (965, 170), (965, 220), (910, 220)], label="/sparql/*", lp=(965, 196))
    g.edge([(1110, 262), (1110, 192)], kind="accent", label="HTTPS", lp=(1110, 228))
    return g.render(maxh=540)


def crawlerfig():
    """Inside the Crawler API: one process."""
    g = Dg("cf", 1200, 290, "Inside the crawler: the API routers create a job; the job manager runs the breadth-"
                           "first crawl engine in the background and writes job files; the engine uses the GitHub "
                           "clients, the platform adapters and the enrichment helpers to reach the platforms.")
    xs = row(5, 196)
    g.node("crawler-api", xs[0], 20, 196, 76, "API routers", "endpoints · bearer check")
    g.node("crawler-jobs", xs[1], 20, 196, 76, "Job manager", "background runners")
    g.node("crawler-engine", xs[2], 20, 196, 76, "BFS crawl engine", "rounds · frontier", kind="system")
    g.node("crawler-github", xs[3], 20, 196, 76, "GitHub clients", "REST · GraphQL · cache")
    g.node("plat", xs[4], 20, 196, 162, "Source platforms",
           ["GitHub", "GitLab · Zenodo", "Infoscience · DataCite", "Hugging Face"], tag="EXTERNAL", kind="ext")
    g.node("crawl-files", xs[1], 196, 196, 76, "Crawl job files", "request · state · snapshot", kind="c3")
    g.node("crawler-enrich", xs[2], 196, 196, 76, "Enrichment", "SBOM · dependents")
    g.node("crawler-adapters", xs[3], 196, 196, 76, "Platform adapters", "picked by URL host")
    g.link("crawler-api", "crawler-jobs")
    g.link("crawler-jobs", "crawler-engine")
    g.link("crawler-engine", "crawler-github")
    g.edge([(xs[3] + 196, 58), (xs[4], 58)])
    g.link("crawler-jobs", "crawl-files", "writes")
    g.link("crawler-engine", "crawler-enrich")
    g.edge([(xs[2] + 196, 80), (xs[2] + 223, 80), (xs[2] + 223, 234), (xs[3], 234)])
    g.edge([(xs[3] + 196, 234), (xs[4] + 98, 234), (xs[4] + 98, 182)])
    return g.render()


def gmefig():
    """Inside GME: from the API to JSON-LD."""
    g = Dg("gf", 1200, 290, "Inside the metadata extractor: the API stores a job; the job runner calls the "
                           "extraction service, which runs the orchestrator, its agents and then the stage chains "
                           "that produce JSON-LD; the SQLite cache holds jobs and results; agents and stages call "
                           "the Sources service through the sources client.")
    xs = row(6, 172)
    top = [("gme-api", "API layer", "POST /v2/extract", "code"),
           ("gme-jobs", "Job runner", "asyncio · heartbeat", "code"),
           ("gme-service", "Extraction service", "pipeline cache", "code"),
           ("gme-orchestrator", "Orchestrator", "plan per entity type", "system"),
           ("gme-agents", "Agents", "rule-based or LLM", "code"),
           ("gme-stages", "Stage chains", "→ JSON-LD", "code")]
    for (id, title, sub, kind), x in zip(top, xs):
        g.node(id, x, 20, 172, 76, title, sub, kind=kind)
    for (a, *_a), (b, *_b) in zip(top, top[1:]):
        g.link(a, b)
    wide = xs[2] + 172 - xs[1]
    g.node("gme-cache", xs[1], 196, wide, 76, "GME cache and jobs", "SQLite providers.db", kind="c2", shape="cyl")
    g.node("gme-providers", xs[3], 196, 172, 76, "Providers", "GitHub · ORCID · ROR")
    g.node("gme-sources-client", xs[4], 196, wide, 76, "Sources client", "HTTP → the Sources service")
    for id in ("gme-jobs", "gme-service", "gme-orchestrator", "gme-agents", "gme-stages"):
        x = g.p(id, "b")[0]
        g.edge([(x, 96), (x, 196)])
    return g.render()


def sourcesfig():
    """Inside the Sources service: the per-index pipeline and what the service answers."""
    steps = [("s1", "fetch upstream", "the platform's API or dump", "code"),
             ("s2", "write DuckDB", "records + chunks ledger", "c3"),
             ("s3", "embed", "embedding API", "code"),
             ("s4", "upsert Qdrant", "one or more collections", "c2"),
             ("s5", "publish snapshot", "<name>.ro.duckdb", "c3")]
    g = flow("sf", steps, "Per-index pipeline of the Sources service: fetch from the upstream platform, write "
                          "DuckDB, embed, upsert into Qdrant, publish a read-only snapshot. The service also "
                          "offers a management API, retrieval and extractor routes, federated search and a "
                          "read-only MCP endpoint.", box_h=72, gap=48, y0=34, H=290)
    g.text(0, 20, "THE PIPELINE OF ONE INDEX, RUN AS AN INGEST JOB", "tg", anchor="start")
    g.text(0, 176, "WHAT THE SERVICE ANSWERS", "tg", anchor="start")
    serve = [("m1", "Management API", "ingest · search · stats"),
             ("m2", "Retrieval and extractor", "routes called by GME"),
             ("m3", "Federated search", "manifest · adapters"),
             ("m4", "Read-only MCP", "tools at /mcp/")]
    for (id, title, sub), x in zip(serve, row(4, 270)):
        g.node(id, x, 190, 270, 76, title, sub)
    return g.render()


FIGURES = {
    "legend": legend, "context": context, "containers": containers, "hubcomp": hubcomp,
    "clicomp": clicomp, "questflow": questflow, "questseq": questseq, "ckstates": ckstates,
    "browseseq": browseseq, "chaoss": chaoss, "applyseq": applyseq, "model": model, "deploy": deploy,
    "crawlerfig": crawlerfig, "gmefig": gmefig, "sourcesfig": sourcesfig,
}

if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "figs.json"
    save_figs({name: fn() for name, fn in FIGURES.items()}, out)
