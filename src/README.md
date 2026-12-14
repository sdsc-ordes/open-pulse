# src/

`open_pulse/` is the Python package this repository ships (CLI,
orchestrator, hub). The other folders are the ecosystem repositories,
vendored as **git submodules** so the whole platform can be browsed and
developed from one checkout:

| Path | Repository | What it is |
| --- | --- | --- |
| `open-pulse-crawler/` | [sdsc-ordes/open-pulse-crawler](https://github.com/sdsc-ordes/open-pulse-crawler) | Crawler API (the `crawler` service image) |
| `open-pulse-sources/` | [sdsc-ordes/open-pulse-sources](https://github.com/sdsc-ordes/open-pulse-sources) | Source connectors |
| `git-metadata-extractor/` | [Imaging-Plaza/git-metadata-extractor](https://github.com/Imaging-Plaza/git-metadata-extractor) | GME (the `extractor` service image) |
| `open-pulse-ontology/` | [sdsc-ordes/open-pulse-ontology](https://github.com/sdsc-ordes/open-pulse-ontology) | Ontology files |
| `open-pulse-webkit/` | [sdsc-ordes/open-pulse-webkit](https://github.com/sdsc-ordes/open-pulse-webkit) | Shared web UI kit |

The submodules are optional: nothing in the package build, the Docker
image, the tests or CI reads them, and the stack keeps running the
published service images. A plain `git clone` leaves them empty.

```bash
# Fetch them (once, or after pulling a commit that moves a pin)
git submodule update --init --recursive

# Clone with everything in one go
git clone --recurse-submodules https://github.com/sdsc-ordes/open-pulse.git

# Move one pin to the tip of its tracked branch (main), then commit it
git submodule update --remote src/open-pulse-crawler
git add src/open-pulse-crawler && git commit -m "chore(submodules): bump open-pulse-crawler"
```

Each submodule is pinned to an exact commit; work inside one is committed
and pushed to its own repository, then the pin is bumped here.
