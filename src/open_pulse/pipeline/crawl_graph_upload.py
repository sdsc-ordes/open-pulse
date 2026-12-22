"""Crawl graph upload pipeline step.

Reads the crawler graph JSON written by the crawler step and loads it into
the crawl graph (``urn:pulse:graph:crawl``) in the SPARQL store, through
:func:`open_pulse.services.crawl_rdf.upload`. Safe to retry: the same input
leaves the graph as it was.

Config (from ``StepsConfig.crawl_graph_upload``):
- ``input_dir`` / ``input_filename``: where to read the crawler graph from.
- ``graph``: the target named graph (default ``urn:pulse:graph:crawl``).
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from open_pulse.services import crawl_rdf

from ._common import services_from_context

logger = logging.getLogger(__name__)


def run_crawl_graph_upload(context: dict[str, object]) -> None:
    """Read the crawler graph JSON and load it into the crawl graph."""
    services = services_from_context(context)
    step_cfg = context.get("step_config", {})
    if not isinstance(step_cfg, dict):
        raise RuntimeError("Pipeline context 'step_config' must be a dict.")

    input_dir = Path(str(step_cfg.get("input_dir", ".quest-artifacts/crawler-json")))
    input_filename = str(step_cfg.get("input_filename", "crawler-graph.json"))
    input_path = input_dir / input_filename
    graph_iri = str(step_cfg.get("graph") or crawl_rdf.CRAWL_GRAPH)

    if not input_path.is_file():
        raise FileNotFoundError(
            f"crawl_graph_upload: expected crawler graph at {input_path}; "
            "did the crawler step run successfully?"
        )

    graph = json.loads(input_path.read_text(encoding="utf-8"))
    if not isinstance(graph, dict):
        raise RuntimeError(
            f"crawl_graph_upload: {input_path} did not contain a JSON object."
        )

    seeds = context.get("crawl_seeds") or ()
    counts = crawl_rdf.upload(
        services.sparql_store,
        graph,
        quest=str(context.get("quest_name") or ""),
        seeds=[str(s) for s in seeds] if isinstance(seeds, (list, tuple)) else (),
        source=str(input_path),
        graph=graph_iri,
    )
    logger.info(
        "crawl_graph_upload: loaded users=%s orgs=%s repos=%s from %s into <%s>",
        counts.get("users", 0),
        counts.get("orgs", 0),
        counts.get("repos", 0),
        input_path,
        graph_iri,
    )
