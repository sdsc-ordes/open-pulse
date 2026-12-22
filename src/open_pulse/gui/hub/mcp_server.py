"""Model Context Protocol endpoint for the hub — ``POST /mcp``.

Lets an MCP client (Claude Code, Claude Desktop, any agent framework) connect
to the hub and query the knowledge stores with the same read tools the built-in
agent chat uses (:mod:`.routes.ai_tools`): SPARQL (the extractor's graphs and
the crawl graph), OpenSearch, DuckDB, semantic search and CHAOSS metrics.

Transport: MCP *Streamable HTTP*, stateless, JSON responses — every request is
self-contained, so there is no per-client session to keep alive and it works
unchanged behind the edge proxy and with a single uvicorn worker.

Auth: the hub's own credentials, presented as ``Authorization: Bearer <token>``
(a reader token from the Users page, the shared reader password, or the admin
password). HTTP Basic is accepted too, with the secret as the password. The
same rules as the HTTP API apply:

* failed attempts are throttled per client;
* a reader token's named-graph ceiling restricts what it can query;
* the job-launching tools (``extract_metadata``, ``run_crawler``) are offered
  and executed only for an admin on a writable hub.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from fastapi.concurrency import run_in_threadpool
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import Receive, Scope, Send

from . import auth, tokens
from .knowledge import stores
from .routes import ai_tools

log = logging.getLogger(__name__)

MCP_PATH = "/mcp"

# Chat-attachment helpers from the agent UI; they read files a browser user
# uploaded for one conversation, which has no meaning for a remote MCP client.
_NOT_EXPOSED = frozenset({"list_files", "read_file"})

# ASGI scope key carrying the authenticated caller into the MCP handlers.
_SCOPE_KEY = "open_pulse.mcp_caller"

_INSTRUCTIONS = (
    "OpenPulse is a knowledge graph of research software and its ecosystem: "
    "repositories, people, organisations, publications and datasets, plus "
    "community-health (CHAOSS) metrics. Use run_sparql for the RDF graph, "
    "including the crawler's collaboration graph in the named graph "
    "<urn:pulse:graph:crawl>, run_opensearch for "
    "GrimoireLab activity indices, run_duckdb for the tabular source indexes, "
    "gme_search for semantic search, and chaoss_metrics for per-repository "
    "metrics. All query tools are read-only."
)


def _exposed_specs(role: str | None) -> list[dict[str, Any]]:
    """The agent tool specs this caller may see and call."""
    specs = ai_tools.runtime_tools_spec(
        None, exclude_actions=not ai_tools.can_run_actions(role)
    )
    return [s for s in specs if s["function"]["name"] not in _NOT_EXPOSED]


def _caller(ctx: Any) -> dict[str, Any]:
    request = getattr(ctx, "request", None)
    scope = getattr(request, "scope", None) or {}
    return scope.get(_SCOPE_KEY) or {"role": None, "scope_graphs": ()}


async def _on_list_tools(ctx: Any, params: Any) -> types.ListToolsResult:
    caller = _caller(ctx)
    specs = await asyncio.to_thread(_exposed_specs, caller["role"])
    out = []
    for spec in specs:
        fn = spec["function"]
        action = fn["name"] in ai_tools.ACTION_TOOLS
        out.append(
            types.Tool(
                name=fn["name"],
                description=fn.get("description", ""),
                input_schema=fn.get("parameters")
                or {"type": "object", "properties": {}},
                annotations=types.ToolAnnotations(
                    read_only_hint=not action, open_world_hint=action
                ),
            )
        )
    return types.ListToolsResult(tools=out)


def _error(message: str) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=message)], is_error=True
    )


async def _on_call_tool(
    ctx: Any, params: types.CallToolRequestParams
) -> types.CallToolResult:
    caller = _caller(ctx)
    role, scope_graphs = caller["role"], tuple(caller["scope_graphs"])
    # Recomputed per call: the tool name comes from the client, so it is
    # checked against what this caller is allowed, not what was listed.
    allowed = {
        s["function"]["name"] for s in await asyncio.to_thread(_exposed_specs, role)
    }
    if params.name not in allowed:
        return _error(f"Unknown or unavailable tool: {params.name!r}")
    # The knowledge-layer helpers read the caller's named-graph ceiling from
    # a contextvar; ``to_thread`` copies this context into the worker.
    stores.set_scope_graphs(scope_graphs)
    try:
        result = await asyncio.to_thread(
            ai_tools.run_tool,
            params.name,
            dict(params.arguments or {}),
            allow=allowed,
            role=role,
            scope_graphs=scope_graphs,
        )
    except ai_tools.ToolError as exc:
        return _error(str(exc))
    except Exception as exc:  # noqa: BLE001 — never leak a traceback to a client
        log.exception("mcp tool %s crashed", params.name)
        return _error(f"Tool crashed: {type(exc).__name__}")
    text = json.dumps(result, default=str, ensure_ascii=False)
    structured = result if isinstance(result, dict) else None
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=text)],
        structured_content=structured,
    )


def build_server() -> Server[Any]:
    return Server(
        "open-pulse",
        title="OpenPulse",
        instructions=_INSTRUCTIONS,
        on_list_tools=_on_list_tools,
        on_call_tool=_on_call_tool,
    )


def _presented_secret(request: Request) -> str | None:
    """The credential from ``Authorization: Bearer <secret>`` or Basic."""
    header = request.headers.get("authorization", "")
    scheme, _, value = header.partition(" ")
    value = value.strip()
    if not value:
        return None
    if scheme.lower() == "bearer":
        return value
    if scheme.lower() == "basic":
        try:
            decoded = base64.b64decode(value, validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError):
            return None
        return decoded.partition(":")[2] or None
    return None


def _authenticate(request: Request) -> tuple[int, dict[str, Any]]:
    """Blocking credential check. Returns ``(status, payload)`` — status 200
    with the caller record, or an error status with a JSON body."""
    secret = _presented_secret(request)
    challenge = {"WWW-Authenticate": 'Bearer realm="open-pulse"'}
    if secret is None:
        return 401, {
            "detail": "Send the hub token as 'Authorization: Bearer <token>'.",
            "headers": challenge,
        }
    key = "mcp|" + auth.forwarded_client_ip(request)
    retry_after = auth.throttle_retry_after(key)
    if retry_after:
        return 429, {
            "detail": "Too many failed sign-in attempts. Try again later.",
            "headers": {"Retry-After": str(retry_after)},
        }
    matched = auth._match_credential(secret)
    scope_graphs = tokens.active_scope_graphs(matched[1]) if matched else None
    if matched is None or scope_graphs is None:
        auth.throttle_record_failure(key)
        return 401, {"detail": "Invalid or revoked token.", "headers": challenge}
    role, token_id = matched
    if token_id is not None:
        tokens.log_access(token_id, request.method, MCP_PATH)
    return 200, {"role": role, "token_id": token_id, "scope_graphs": scope_graphs}


class McpEndpoint:
    """ASGI app: authenticate, then hand the request to the MCP transport."""

    def __init__(self, app: FastAPI) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        request = Request(scope, receive)
        status, payload = await run_in_threadpool(_authenticate, request)
        if status != 200:
            response = JSONResponse(
                {"detail": payload["detail"]},
                status_code=status,
                headers=payload.get("headers"),
            )
            await response(scope, receive, send)
            return
        manager: StreamableHTTPSessionManager | None = getattr(
            self._app.state, "mcp_session_manager", None
        )
        if manager is None:
            response = JSONResponse(
                {"detail": "MCP endpoint is not running."}, status_code=503
            )
            await response(scope, receive, send)
            return
        scope[_SCOPE_KEY] = payload
        await manager.handle_request(scope, receive, send)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Run the MCP session manager for the app's lifetime. A manager can only
    be started once, so a fresh one is built per application start."""
    manager = StreamableHTTPSessionManager(
        app=build_server(),
        json_response=True,
        stateless=True,
        # Host/Origin allow-listing guards unauthenticated localhost servers
        # against DNS rebinding. Every request here carries a bearer token and
        # the public hostname is deployment-specific, so it is not applied.
        security_settings=TransportSecuritySettings(
            enable_dns_rebinding_protection=False
        ),
    )
    async with manager.run():
        app.state.mcp_session_manager = manager
        try:
            yield
        finally:
            app.state.mcp_session_manager = None


def install(app: FastAPI) -> None:
    """Register ``/mcp`` on ``app``. The app's lifespan must also enter
    :func:`lifespan`."""
    app.router.routes.append(
        Route(MCP_PATH, endpoint=McpEndpoint(app), include_in_schema=False)
    )
