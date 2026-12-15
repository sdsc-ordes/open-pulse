# Open Pulse website

The Open Pulse website, published at <https://sdsc-ordes.github.io/open-pulse/>
(and mirrored to <https://openpulse.science>), lives in this folder:

```text
docs/
  landing/        the homepage (static, no build step)       → /
    index.html  assets/  statics/  data/
    env-wizard/  node-builder/  env-builder.html
  general/        General documentation, Markdown (new guides here) → /docs/general/
  development/    Development documentation, Markdown         → /docs/development/
  site/           Docusaurus setup only: no content of its own
    docusaurus.config.js  sidebars.js  sidebars-development.js
    src/  static/   theme CSS, root redirect, images
  internal/       internal design notes (not published)
```

Both parts follow the SDSC UI kit (current guidelines:
<https://docs.datascience.ch/design-guidelines/>, agent skill in the
SDSC documentation repo): Primary blue `#26235c`, Secondary blue
`#5561a6` and the blue scale, Space Grotesk + Switzer, 4px radius, no
green accent. The docs theme is in `site/src/css/custom.css`; the
landing styles are in `landing/assets/css/landing.css`.

## Local preview

One command, from the repo root, serves everything like the deployed site:

```bash
(cd docs/site && pnpm install)   # once
node scripts/dev-site.mjs         # http://localhost:8080/  (docs at /docs/)
```

Docs edits hot-reload; landing edits show on refresh. Production build
(fails on broken links): `cd docs/site && pnpm build`.

## Documentation (Docusaurus)

- `general/`: add a page by dropping in a Markdown file; the sidebar is
  generated from the folder structure.
- `development/`: add the Markdown file, then list it in
  `site/sidebars-development.js`.

`/docs/` redirects to `/docs/general/`. The development docs used to sit at
the docs root, so their old URLs (e.g. `/docs/getting-started`) redirect to
`/docs/development/…`.

`DOCS_BASE_URL` sets where the docs are served: `/docs/` by default
(local, openpulse.science) and
`/open-pulse/docs/` on GitHub Pages.

## Landing page

No build step; `scripts/dev-site.mjs` serves it at `/`.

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
assembled (see below), or through `scripts/dev-site.mjs`.

## How the site is assembled

`.github/workflows/docs-pages-deploy.yml` (and `org-site-publish.yml` for
openpulse.science) build the docs and combine:

```text
_site/          ← docs/landing/
_site/docs/     ← docs/site/build/
```

Self-hosted nodes don't serve their own copy: the edge proxy redirects
`/docs` to <https://openpulse.science/docs/>.
