#!/usr/bin/env python3
"""Copy a legacy Neo4j crawler graph into the RDF crawl graph.

One-off, for nodes that ran Neo4j before the crawler graph moved to the
SPARQL store. Reads every ``:User``, ``:Org`` and ``:Repo`` node and every
relation between them over Bolt, builds the triples the
``crawl_graph_upload`` step would write (``open_pulse.services.crawl_rdf``),
and loads them into ``urn:pulse:graph:crawl``.

The ``neo4j`` driver is no longer a dependency of the package, so add it for
the run, from the repository root:

    NEO4J_AUTH=neo4j/... SPARQL_AUTH=admin/... \\
    uv run --with neo4j scripts/migrate_neo4j_to_crawl_graph.py \\
        --neo4j bolt://localhost:7687 --sparql http://localhost:7878

Credentials come from the environment (``user/password``), never from the
command line. ``--sparql`` is the store's base URL with write access (the
SPARQL proxy, or Oxigraph itself), as the quest's ``sparql_upload`` uses.

The target graph must be empty: Neo4j's values are older than anything a
crawl wrote since, and loading them replaces a node's name, owner and
explored time. ``--force`` loads anyway. ``--dry-run`` reads Neo4j and
reports what it would write, without touching the store.

What does not carry over: Neo4j cleared a node's explored flag whenever a
later crawl only mentioned it, so such nodes arrive without
``crawl:exploredAt``. Relations the crawl vocabulary does not know are
counted and skipped.
"""

from __future__ import annotations

import argparse
import datetime as dt
import logging
import os
import sys
from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from open_pulse.services import crawl_rdf
from open_pulse.services.sparql_store import SparqlStoreService

log = logging.getLogger("migrate_neo4j_to_crawl_graph")

NODES_QUERY = """
MATCH (n) WHERE n:User OR n:Org OR n:Repo
RETURN labels(n) AS labels, properties(n) AS props
"""

EDGES_QUERY = """
MATCH (a)-[r]->(b)
WHERE (a:User OR a:Org OR a:Repo) AND (b:User OR b:Org OR b:Repo)
RETURN type(r) AS rel, labels(a) AS a_labels,
       coalesce(a.login, a.full_name) AS a, coalesce(b.login, b.full_name) AS b
"""

# Organisations first: a login that is both a :User and an :Org node keeps
# the organisation's values, as the Hub reads such a login as an organisation.
_ORDER = ("Org", "User", "Repo")
_COUNT_KEY = {"User": "users", "Org": "orgs", "Repo": "repos"}


def _key(kind: str, props: Mapping[str, Any]) -> str:
    raw = props.get("full_name") if kind == "Repo" else props.get("login")
    return crawl_rdf.gh_url(raw) if isinstance(raw, str) else ""


def _node(props: Mapping[str, Any]) -> dict[str, Any]:
    """A Neo4j node's properties under the crawler's names (they share
    them), with a driver temporal value turned back into ISO text."""
    node = dict(props)
    stamp = node.get("exploration_timestamp")
    if stamp is not None and not isinstance(stamp, str):
        iso = getattr(stamp, "iso_format", None)
        node["exploration_timestamp"] = iso() if callable(iso) else str(stamp)
    return node


def build_from_records(
    nodes: Iterable[Mapping[str, Any]],
    edges: Iterable[Mapping[str, Any]],
    *,
    now: dt.datetime | None = None,
) -> tuple[crawl_rdf.CrawlTriples, Counter[str]]:
    """Crawl-graph triples for Neo4j node and relation records.

    ``nodes`` carry ``labels`` and ``props``; ``edges`` carry ``rel``,
    ``a_labels``, ``a`` and ``b``. A node the old upload described (it has
    an ``is_explored`` property, true or false) gets its single values; a
    node that was only ever the end of a relation gets just its type, as a
    fresh upload would give it. Returns the triples and what was skipped.
    """
    stamp = (now or dt.datetime.now(dt.timezone.utc)).replace(microsecond=0).isoformat()
    out = crawl_rdf.CrawlTriples()
    skipped: Counter[str] = Counter()

    entries: list[tuple[str, str, Mapping[str, Any]]] = []
    for record in nodes:
        labels = set(record.get("labels") or ())
        props = record.get("props") or {}
        for kind in _ORDER:
            if kind not in labels:
                continue
            url = _key(kind, props)
            if url:
                entries.append((kind, url, props))
            else:
                skipped["node without login or full_name"] += 1
    entries.sort(key=lambda entry: _ORDER.index(entry[0]))

    described: set[str] = set()
    counts: Counter[str] = Counter()
    for kind, url, props in entries:
        if "is_explored" in props and url not in described:
            described.add(url)
            crawl_rdf.describe_node(out, url, kind, _node(props), now=stamp)
            counts[_COUNT_KEY[kind]] += 1
            continue
        if "is_explored" in props:
            skipped[f"second description of one login (kept as {kind} type only)"] += 1
        out.add(url, crawl_rdf.RDF_TYPE, crawl_rdf.iri(crawl_rdf.CLASS_FOR_KIND[kind]))
    out.counts.update({key: counts[key] for key in ("users", "orgs", "repos")})

    for record in edges:
        rel = record.get("rel")
        a, b = record.get("a"), record.get("b")
        if rel not in crawl_rdf.EDGE_PROPERTY:
            skipped[f"relation {rel}"] += 1
            continue
        if not isinstance(a, str) or not isinstance(b, str) or not a or not b:
            skipped["relation with an unnamed end"] += 1
            continue
        src_kind = ""
        if rel == "OWNS":
            src_kind = "Org" if "Org" in (record.get("a_labels") or ()) else "User"
        crawl_rdf.add_edge(
            out, rel, crawl_rdf.gh_url(a), crawl_rdf.gh_url(b), src_kind=src_kind
        )
    return out, skipped


def read_neo4j(url: str, auth_env: str) -> tuple[list[dict], list[dict]]:
    """Every crawler node and relation, as plain records."""
    try:
        from neo4j import READ_ACCESS, GraphDatabase  # type: ignore[import-not-found]
    except ImportError:
        sys.exit(
            "The neo4j driver is not installed. Run with "
            "`uv run --with neo4j scripts/migrate_neo4j_to_crawl_graph.py`."
        )
    # The server warns once per query for each label a database lacks (a
    # store with no :Org node); the warnings change nothing here.
    logging.getLogger("neo4j").setLevel(logging.ERROR)
    raw = os.environ.get(auth_env, "")
    auth = tuple(raw.split("/", 1)) if "/" in raw else None
    with GraphDatabase.driver(url, auth=auth) as driver:
        with driver.session(default_access_mode=READ_ACCESS) as session:
            nodes = [record.data() for record in session.run(NODES_QUERY)]
            edges = [record.data() for record in session.run(EDGES_QUERY)]
    return nodes, edges


def graph_has_triples(endpoint: str, graph: str, auth_env: str) -> bool:
    raw = os.environ.get(auth_env, "")
    auth = httpx.BasicAuth(*raw.split("/", 1)) if "/" in raw else None
    resp = httpx.post(
        f"{endpoint.rstrip('/')}/query",
        data={"query": f"ASK {{ GRAPH {crawl_rdf.iri(graph)} {{ ?s ?p ?o }} }}"},
        headers={"Accept": "application/sparql-results+json"},
        auth=auth,
        timeout=60,
    )
    resp.raise_for_status()
    return bool(resp.json().get("boolean"))


def _without_credentials(url: str) -> str:
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.port:
        host = f"{host}:{parts.port}"
    return urlunsplit((parts.scheme, host, parts.path, "", ""))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(__doc__ or "").split("\n\n")[0],
        epilog="Credentials: NEO4J_AUTH and SPARQL_AUTH as user/password.",
    )
    parser.add_argument("--neo4j", default="bolt://localhost:7687", help="Bolt URL")
    parser.add_argument("--neo4j-auth-env", default="NEO4J_AUTH", metavar="VAR")
    parser.add_argument(
        "--sparql", help="SPARQL store base URL with write access (not for --dry-run)"
    )
    parser.add_argument("--sparql-auth-env", default="SPARQL_AUTH", metavar="VAR")
    parser.add_argument("--graph", default=crawl_rdf.CRAWL_GRAPH, help="target graph")
    parser.add_argument("--out", type=Path, help="also write the triples to this file")
    parser.add_argument(
        "--dry-run", action="store_true", help="read and report, write nothing"
    )
    parser.add_argument(
        "--force", action="store_true", help="load even if the graph has triples"
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    if not args.dry_run and not args.sparql:
        parser.error("--sparql is required unless --dry-run is given")

    nodes, edges = read_neo4j(args.neo4j, args.neo4j_auth_env)
    triples, skipped = build_from_records(nodes, edges)
    log.info("read %d nodes and %d relations from Neo4j", len(nodes), len(edges))
    log.info(
        "described users=%d orgs=%d repos=%d; relations %s",
        triples.counts.get("users", 0),
        triples.counts.get("orgs", 0),
        triples.counts.get("repos", 0),
        {rel: n for rel, n in triples.counts.items() if rel in crawl_rdf.EDGE_PROPERTY},
    )
    for reason, n in sorted(skipped.items()):
        log.warning("skipped %d: %s", n, reason)
    if args.out:
        args.out.write_bytes(triples.ntriples())
        log.info("wrote the triples to %s", args.out)
    if args.dry_run:
        return 0

    if not args.force and graph_has_triples(
        args.sparql, args.graph, args.sparql_auth_env
    ):
        log.error(
            "<%s> already holds triples; Neo4j's older values would replace "
            "them. Use --force to load anyway.",
            args.graph,
        )
        return 2
    store = SparqlStoreService(args.sparql, auth_env=args.sparql_auth_env)
    try:
        counts = crawl_rdf.load_triples(
            store,
            triples,
            quest="neo4j-migration",
            source=_without_credentials(args.neo4j),
            graph=args.graph,
        )
    finally:
        store.close()
    log.info("loaded %d triples into <%s>", counts["triples"], args.graph)
    return 0


if __name__ == "__main__":
    sys.exit(main())
