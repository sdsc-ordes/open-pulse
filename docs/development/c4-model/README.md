# C4 model of Open Pulse

Architecture documentation for developers joining the project, generated from
the code at `develop` with the
[c4-model-agentic-plugin](https://github.com/caviri/c4-model-agentic-plugin).
Every box, arrow and flow step cites the file it comes from.

| Page | Open | What it is |
| --- | --- | --- |
| Presentation | [`project-deck/index.html`](https://github.com/sdsc-ordes/open-pulse/blob/develop/docs/development/c4-model/project-deck/index.html) | 31 slides: what Open Pulse is, the source platforms and the containers, the three acquisition services, the key flows, roles, data and deployment, where things live |
| Architecture explorer | [`architecture-explorer/standalone.html`](https://github.com/sdsc-ordes/open-pulse/blob/develop/docs/development/c4-model/architecture-explorer/standalone.html) | Interactive C4 map (context, containers, components, code) with the crawler, the metadata extractor and the Sources service opened down to their code, six step-through scenarios, the data model and the deployment view |
| User stories | [`user-stories/index.html`](https://github.com/sdsc-ordes/open-pulse/blob/develop/docs/development/c4-model/user-stories/index.html) | Ten stories for the node operator, the researcher and the visitor, with their screens and acceptance criteria checked against the code |
| Project brief | [`project-brief.md`](project-brief.md) | The evidence the three pages are built from |

Each page is one self-contained HTML file: download it (the links go to the
file on GitHub; use its download button) and open it in a browser. `architecture-explorer/index.html` is the same explorer with its
images kept as files in `img/`.

## Reading the diagrams

The maps read left to right, following the data: the source platforms, the
services that acquire from them (the crawler, the Sources service, the
metadata extractor), the quest pipeline, the knowledge stores, the Hub and the
dashboards people read, and the operations side on the right.

The crawler, the metadata extractor, the Sources service and the WebKit are
described from the submodules under `src/` at their pinned commits (run
`git submodule update --init` before rebuilding, so the cited paths resolve).
The Sources service is drawn as part of a node because the extractor depends
on it; this repository's stack file does not declare it yet.

## Captures

One per page.

![Deck: containers](captures/deck-containers.png)

![Explorer: containers](captures/explorer-containers.png)

![User stories: overview](captures/stories-overview.png)

## Screens

The screens of the Hub shown in the explorer and the stories page are
illustrative wireframes drawn from the code, marked as such, except the
three CHAOSS screenshots reused from
`src/open_pulse/gui/hub/static/img/docs/`.

## Updating

The sources are `architecture-explorer/model.js`, `user-stories/stories.js`
and `project-deck/src/`. Edit them and rebuild with the plugin's scripts:

```bash
# explorer (add --embed-images for standalone.html)
node <plugin>/skills/architecture-explorer/scripts/build-explorer.mjs \
  docs/development/c4-model/architecture-explorer/model.js \
  docs/development/c4-model/architecture-explorer/index.html --root .

# user stories
node <plugin>/skills/user-stories/scripts/build-stories.mjs \
  docs/development/c4-model/user-stories/stories.js --root .

# deck (--inline-js DIR embeds reveal.js from local copies)
cd docs/development/c4-model/project-deck/src
python3 figures.py figs.json
python3 build.py deck.src.html --figs figs.json --no-artifact --inline-js <dir>
```

`architecture-explorer/architecture.ttl`, `.jsonld` and `.rete` are the same
model as an RDF graph, in the terms of the plugin's C4 ontology.
