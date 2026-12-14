# Open Pulse website

Everything published at <https://sdsc-ordes.github.io/open-pulse/> (and
mirrored to <https://openpulse.science>) lives in this folder:

```text
docs/
  landing/              static landing page + browser tools   → site root
    index.html  assets/  statics/  data/
    env-wizard/  node-builder/  env-builder.html
  docusaurus/           Docusaurus documentation project      → /docs/
    content/            docs overview (new guides go here)    → /docs/
    epfl-docs/          EPFL deployment docs                  → /docs/epfl-docs/
    src/  static/       theme CSS, components, images
    docusaurus.config.js  sidebars.js  sidebars-epfl.js
  reference/  superpowers/   internal design notes (not published)
```

Both parts follow the SDSC UI kit (current guidelines:
<https://docs.datascience.ch/design-guidelines/>, agent skill in the
SDSC documentation repo): Primary blue `#26235c`, Secondary blue
`#5561a6` and the blue scale, Space Grotesk + Switzer, 4px radius, no
green accent. The docs theme is in `docusaurus/src/css/custom.css`; the
landing styles are in `landing/assets/css/landing.css`.

## Documentation (Docusaurus)

```bash
cd docs/docusaurus
pnpm install
pnpm start        # http://localhost:3000/docs/ with hot reload
pnpm build        # production build into build/, fails on broken links
```

`DOCS_BASE_URL` sets where the docs are served: `/docs/` by default
(local, openpulse.science, the self-hosted edge proxy) and
`/open-pulse/docs/` on GitHub Pages.

Add a page by dropping a Markdown file into `content/`; its sidebar is
generated from the folder structure. The EPFL deployment docs have their
own sidebar in `sidebars-epfl.js`. They used to be served at the docs root
(for example `/docs/getting-started/`); those URLs redirect to
`/docs/epfl-docs/…`.

## Landing page

No build step. Preview it with any static server:

```bash
python3 -m http.server 8765 --directory docs/landing
```

- `landing/index.html` — content (hero, get started, repositories, news,
  people, partners).
- `landing/assets/css/landing.css` — SDSC tokens and layout.
- `landing/assets/js/animation.js` — the interactive constellation in the
  hero; tuning constants (`CURSOR_RADIUS`, `PULL_STRENGTH`, `HOVER_REACH`,
  …) are at the top.
- `landing/assets/js/nodes.js` — renders `landing/data/nodes.json`, which
  `scripts/build-nodes.mjs` generates from `nodes/*.yaml`.
- `landing/assets/js/main.js` — the "Run your own" install tabs.
- `landing/assets/js/theme.js` — light/dark toggle (follows the system
  setting until the visitor picks one).

The landing links to the docs with `./docs/`, so the two only line up once
assembled (see below).

## How the site is assembled

`.github/workflows/docs-pages-deploy.yml` (and `org-site-publish.yml` for
openpulse.science) build the docs and combine:

```text
_site/          ← docs/landing/
_site/docs/     ← docs/docusaurus/build/
```

`scripts/build-edge-docs.sh` builds only the docs for the self-hosted edge
proxy, where the hub owns `/` and Caddy serves the docs at `/docs/`.
