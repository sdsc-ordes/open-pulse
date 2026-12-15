"""One constructor per kind of query trace.

A metric shows every query it ran as a :class:`~.model.QueryTrace`. The
store / engine / mode triple is fixed per backend, and so is the shape of a
failed step — they are spelled once here rather than at each call site.

``metric_sources()`` (the documentation matrix) finds a metric's back-ends
by looking for the ``engine=`` literals reachable from its ``compute``, so
each back-end keeps its own constructor: do not merge them behind one
function that takes the engine as an argument.
"""

from __future__ import annotations

from .model import QueryTrace


def _os_trace(
    title: str, body_text: str, result_summary: str, *, index: str
) -> QueryTrace:
    """An OpenSearch DSL request to ``/<index>/_search`` that was answered."""
    return QueryTrace(
        store="OpenSearch",
        engine="opensearch",
        mode="dsl",
        index=index,
        title=title,
        query=body_text,
        result_summary=result_summary,
    )


def _os_no_response(
    title: str, body_text: str, or_what: str, *, index: str
) -> QueryTrace:
    """An OpenSearch DSL request to ``/<index>/_search`` that got no answer.
    ``or_what`` names the benign alternative (``"git index empty"``,
    ``"github index empty"``, ``"empty"``) — from here "down" and "nothing
    indexed" look the same."""
    return QueryTrace(
        store="OpenSearch",
        engine="opensearch",
        mode="dsl",
        index=index,
        title=title,
        query=body_text,
        result_summary="no response",
        error=f"OpenSearch unreachable or {or_what}",
    )


def _sparql_trace(title: str, query: str, result_summary: str) -> QueryTrace:
    return QueryTrace(
        store="SPARQL",
        engine="sparql",
        title=title,
        query=query,
        result_summary=result_summary,
    )


def _sparql_error(title: str, query: str, exc: BaseException) -> QueryTrace:
    """A SPARQL step that raised (running the query or reading its rows)."""
    return QueryTrace(
        store="SPARQL",
        engine="sparql",
        title=title,
        query=query,
        result_summary="error",
        error=str(exc),
    )


def _cypher_trace(title: str, query: str, result_summary: str) -> QueryTrace:
    return QueryTrace(
        store="Neo4j",
        engine="cypher",
        title=title,
        query=query,
        result_summary=result_summary,
    )


def _cypher_error(title: str, query: str, exc: BaseException) -> QueryTrace:
    """A Neo4j step that raised (running the query or reading its rows)."""
    return QueryTrace(
        store="Neo4j",
        engine="cypher",
        title=title,
        query=query,
        result_summary="error",
        error=str(exc),
    )
