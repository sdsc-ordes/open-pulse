# C4 model of Open Pulse

Architecture documentation for developers joining the project, generated from
the code at `develop` (`000a6f2`) with the
[c4-model-agentic-plugin](https://github.com/caviri/c4-model-agentic-plugin).
Every box, arrow and flow step cites the file it comes from.

| Page | Open | What it is |
| --- | --- | --- |
| Presentation | [`project-deck/index.html`](project-deck/index.html) | 27 slides: what Open Pulse is, the containers, the four key flows, roles, data and deployment, where things live |
| Architecture explorer | [`architecture-explorer/standalone.html`](architecture-explorer/standalone.html) | Interactive C4 map (context, containers, components, code), four step-through scenarios, the data model and the deployment view |
| User stories | [`user-stories/index.html`](user-stories/index.html) | Eight stories for the node operator, the researcher and the visitor, with their screens and acceptance criteria checked against the code |
| Project brief | [`project-brief.md`](project-brief.md) | The evidence the three pages are built from |

Each page is one self-contained HTML file: download it and open it in a
browser. `architecture-explorer/index.html` is the same explorer with its
images kept as files in `img/`.

## Captures

| | |
| --- | --- |
| ![Deck: containers](captures/deck-containers.png) | ![Deck: run a quest](captures/deck-quest-flow.png) |
| ![Explorer: containers](captures/explorer-containers.png) | ![Explorer: inside the Hub](captures/explorer-hub-components.png) |
| ![Explorer: run a quest as a sequence](captures/explorer-run-quest-sequence.png) | ![Explorer: data model](captures/explorer-data.png) |
| ![Explorer: deployment](captures/explorer-deployment.png) | ![User stories: overview](captures/stories-overview.png) |
| ![User stories: run a quest](captures/stories-run-quest.png) | ![User stories: reader token](captures/stories-reader-token.png) |

## Screens

The screens of the Hub shown in the explorer and the stories page are
illustrative wireframes drawn from the templates, marked as such, except the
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
