"""Figures for the Open Pulse project deck.

    python -B figures.py figs.json

One function per FIG marker in deck.src.html. Names and ids follow
docs/development/c4-model/project-brief.md so the deck and the architecture
explorer agree. Category colours: c1 = application or service, c2 = database
or index, c3 = directory of files.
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
    """C4 level 1: three people, Open Pulse, five external systems."""
    g = Dg("c1", 1200, 450, "System context: a node operator, a researcher and a visitor use Open Pulse; "
                           "an MCP client calls its tools; Open Pulse depends on GitHub, an LLM API, a "
                           "self-hosted GrimoireLab and scholarly registries.")
    g.node("operator", 0, 0, 250, 76, "Node operator", ["runs quests, controls the stack"], tag="PERSON", kind="person")
    g.node("researcher", 0, 88, 250, 76, "Researcher", ["browses, queries, reads metrics"], tag="PERSON", kind="person")
    g.node("visitor", 0, 176, 250, 76, "Visitor", ["public knowledge pages only"], tag="PERSON", kind="person")
    g.node("sys", 440, 70, 360, 140, "Open Pulse",
           ["one self-hosted node", "seeds in → graph, RDF, metrics out"], tag="SOFTWARE SYSTEM", kind="system")
    g.node("mcp", 960, 96, 240, 88, "MCP client", ["an AI agent calling Hub tools"], tag="EXTERNAL", kind="ext")
    ext = [("github", "GitHub", "repositories, people, activity"),
           ("llm", "LLM API", "OpenAI-compatible chat"),
           ("grimoirelab", "GrimoireLab", "mordred + SortingHat, self-hosted"),
           ("registries", "Registries and platforms", "Wikidata, Crossref, ORCID, Zenodo, …")]
    for (id, title, sub), x in zip(ext, row(4, 270)):
        g.node(id, x, 356, 270, 88, title, sub, tag="EXTERNAL", kind="ext")
    g.edge([(250, 38), (500, 38), (500, 70)], kind="accent", label="admin · web + CLI", lp=(375, 38))
    g.edge([(250, 126), (440, 126)], kind="accent", label="reader", lp=(345, 126))
    g.edge([(250, 214), (345, 214), (345, 180), (440, 180)], kind="accent", label="no sign-in", lp=(345, 197))
    g.edge([(960, 140), (800, 140)], label="MCP over HTTP", lp=(880, 140))
    labels = ["crawls", "chat completions", "file in · indices out", "look-ups"]
    sxs = [540, 600, 680, 740]
    lvl = [276, 304, 304, 276]
    for i, (id, *_rest) in enumerate(ext):
        tx = g.p(id, "t")[0]
        g.edge([(sxs[i], 210), (sxs[i], lvl[i]), (tx, lvl[i]), (tx, 356)], label=labels[i], lp=(tx, 332),
               both=id == "grimoirelab")
    g.frame("zoom-1", 440, 70, 360, 140, "depart")
    return g.render(maxh=540)


def containers():
    """C4 level 2: the thirteen containers of the brief, grouped by kind."""
    g = Dg("c2", 1200, 480, "Containers of Open Pulse: five applications (Hub, CLI, crawler API, metadata "
                           "extractor, projects applier), five databases or indices, and three directories of files.")
    g.boundary(0, 0, 1200, 472, "OPEN PULSE · ONE NODE · 13 CONTAINERS")
    g.node("hub", 60, 40, 300, 78, "Hub", ["FastAPI web UI and API"], tag="hub · APP", kind="c1")
    g.node("cli", 620, 40, 520, 78, "Open Pulse CLI", ["Typer · runs quests step by step"], tag="cli · APP", kind="c1")
    g.node("applier", 60, 176, 300, 78, "Projects applier", ["writes projects.json, restarts mordred"],
           tag="applier · SERVICE", kind="c1")
    g.node("crawler", 620, 176, 230, 78, "Crawler API", ["crawls GitHub from seeds"], tag="crawler · SERVICE", kind="c1")
    g.node("gme", 890, 176, 250, 78, "Metadata extractor (GME)", ["JSON-LD per repository"], tag="gme · SERVICE", kind="c1")
    stores = [("neo4j", "Neo4j graph", "repos · users · orgs"),
              ("oxigraph", "Oxigraph RDF store", "named graphs + default"),
              ("opensearch", "Activity indices", "OpenSearch · GrimoireLab"),
              ("qdrant", "Vector index", "Qdrant · one per source"),
              ("hub-db", "Hub database", "SQLite app.db")]
    for (id, title, sub), x in zip(stores, row(5, 204, x0=30, W=1170)):
        g.node(id, x, 300, 204, 70, title, sub, kind="c2", shape="cyl")
    dirs = [("index-files", "Source index files", "DuckDB files built by GME"),
            ("quest-files", "Quest workspace", "configs · checkpoints · JSON-LD · logs"),
            ("projects-conf", "GrimoireLab configuration", "projects.json · setup.cfg")]
    for (id, title, sub), x in zip(dirs, row(3, 350, x0=30, W=1170)):
        g.node(id, x, 394, 350, 62, title, sub, kind="c3")
    g.link("hub", "cli", "docker exec: quest start")
    g.link("hub", "applier", "POST /apply", lp=(210, 147))
    g.edge([(735, 118), (735, 176)], label="crawl (GraphQL)", lp=(735, 147))
    g.edge([(1015, 118), (1015, 176)], label="extract, poll", lp=(1015, 147))
    g.text(490, 208, "the stores:", "lab", anchor="middle")
    g.text(490, 226, "who reads and writes", "lab", anchor="middle")
    g.text(490, 244, "is two slides down", "lab", anchor="middle")
    g.frame("zoom-1", 0, 0, 1200, 480, "arrive", pad=0)
    g.frame("zoom-2", 60, 40, 300, 78, "depart")
    return g.render(maxh=540)


def hubcomp():
    """C4 level 3: the ten components of the Hub and what they reach."""
    g = Dg("c3", 1200, 450, "Components of the Hub: every request passes auth; the knowledge layer, CHAOSS "
                           "metrics, the consoles and the assistant read the stores through the store clients; "
                           "quest control, the projects builder and the stack component act on other containers.")
    g.boundary(0, 0, 920, 318, "HUB · src/open_pulse/gui/hub/")
    g.node("hub-auth", 30, 34, 520, 58, "Auth and tokens", "roles · sessions · reader tokens · named-graph scope",
           kind="system")
    g.node("hub-pages", 570, 34, 320, 58, "Pages", "server-rendered Jinja2 templates")
    xs = [30, 188, 346, 504]
    comps = [("knowledge", "Knowledge layer", "catalog · entities"),
             ("chaoss", "CHAOSS metrics", "registry · rollup"),
             ("consoles", "Query consoles", "read-only guards"),
             ("assistant", "Assistant and MCP", "LLM chat · tools")]
    for (id, title, sub), x in zip(comps, xs):
        g.node(id, x, 122, 146, 66, title, sub)
    g.node("store-clients", 30, 226, 620, 64, "Store clients",
           "the one SPARQL client (applies graph scope) · failure tracking · TTL cache")
    side = [("quest-control", "Quest control", "launch · status · stop"),
            ("projects-builder", "Projects builder", "select · preview · apply"),
            ("ops", "Stack and services", "containers · logs · proxies")]
    for (id, title, sub), y in zip(side, [122, 180, 238]):
        g.node(id, 680, y, 210, 52, title, sub)
    for id, *_ in comps:
        x = g.p(id, "b")[0]
        g.edge([(x, 188), (x, 226)])
    g.node("stores", 30, 372, 620, 70, "Neo4j · Oxigraph · OpenSearch · Qdrant · DuckDB snapshots",
           "the Hub only reads these", tag="DATABASES AND INDICES", kind="c2")
    g.node("hubdb", 680, 372, 210, 70, "Hub database", "SQLite app.db", kind="c2", shape="cyl")
    g.edge([(340, 290), (340, 372)], label="queries", lp=(340, 340))
    g.edge([(785, 290), (785, 372)], label="history", lp=(785, 340))
    g.node("t-cli", 1000, 122, 200, 52, "Open Pulse CLI", "container", kind="c1")
    g.node("t-app", 1000, 180, 200, 52, "Projects applier", "container", kind="c1")
    g.node("t-dock", 1000, 238, 200, 52, "Docker socket", "compose · containers", kind="ext")
    g.link("quest-control", "t-cli", "exec")
    g.link("projects-builder", "t-app", "POST")
    g.link("ops", "t-dock", "SDK")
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
    """Deployment: the two proxies, the Hub and CLI, and the profile groups."""
    g = Dg("dp", 1200, 460, "Deployment on one Docker host: an edge proxy terminates TLS and forwards to the "
                           "Hub, or to the SPARQL proxy for /sparql; the SPARQL proxy asks the Hub to authorise "
                           "reads and forwards to Oxigraph; the Hub executes quests in the CLI container. Other "
                           "services are grouped by compose profile and overlay.")
    g.node("who", 0, 130, 150, 80, "Browser", ["or an agent"], tag="PERSON", kind="person")
    g.node("edge", 210, 130, 190, 80, "Edge proxy", ["Caddy · TLS"], tag="PROFILE edge", kind="code")
    g.node("hub", 570, 24, 220, 84, "Hub", ["container port 8000"], tag="PROFILE hub", kind="c1")
    g.node("sp", 570, 232, 220, 84, "SPARQL proxy", ["Caddy · port 7878"], tag="PROFILE sparql", kind="code")
    g.node("cli", 930, 24, 270, 84, "open-pulse-cli", ["same image as the Hub"], tag="CLI OVERLAY", kind="c1")
    g.node("oxi", 930, 232, 270, 84, "Oxigraph", ["/query · /update · /store"], tag="PROFILE sparql", kind="c2",
           shape="cyl")
    g.link("who", "edge", "HTTPS", kind="accent")
    g.edge([(400, 152), (485, 152), (485, 66), (570, 66)], label="everything else", lp=(485, 108))
    g.edge([(400, 188), (485, 188), (485, 274), (570, 274)], label="/sparql/*", lp=(485, 232))
    g.edge([(680, 232), (680, 108)], dash=True, label="forward_auth: may this read?", lp=(680, 170))
    g.link("hub", "cli", "docker exec")
    g.link("sp", "oxi", "forwards")
    groups = [("g1", "always on", ["neo4j"]),
              ("g2", "profile crawler", ["crawler"]),
              ("g3", "profile extractor", ["git-metadata-extractor · gme-qdrant", "gme-gimie-api · selenium"]),
              ("g4", "GrimoireLab overlay", ["mordred · sortinghat · opensearch-node1", "projects-applier · mariadb · valkey …"])]
    xs = [0, 200, 400, 800]
    ws = [180, 180, 380, 400]
    for (id, title, sub), x, w in zip(groups, xs, ws):
        g.node(id, x, 370, w, 84, title, sub, kind="code", dash=True)
    g.text(0, 356, "THE OTHER SERVICES, BY COMPOSE PROFILE OR OVERLAY", "tg", anchor="start")
    return g.render(maxh=540)


FIGURES = {
    "legend": legend, "context": context, "containers": containers, "hubcomp": hubcomp,
    "clicomp": clicomp, "questflow": questflow, "questseq": questseq, "ckstates": ckstates,
    "browseseq": browseseq, "chaoss": chaoss, "applyseq": applyseq, "model": model, "deploy": deploy,
}

if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "figs.json"
    save_figs({name: fn() for name, fn in FIGURES.items()}, out)
