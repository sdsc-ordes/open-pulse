"""AI assistant endpoint — chat proxy + model listing.

Forwards to whatever OpenAI-compatible base URL the hub is configured to
talk to (settings.llm_base_url, default EPFL RCP). Keeps the API key on
the server so it never reaches the browser. Two routes:

- ``GET  /api/ai/models``   — list available models (proxy ``/models``).
- ``POST /api/ai/chat``     — chat completions with SSE streaming.

The chat body accepts an optional ``context`` dict that the route folds
into a system message before forwarding. Today's keys are the
Databases-console-specific ones — ``engine``, ``query``,
``named_graphs``, ``preview_rows`` (head/tail of the last result table).
Future surfaces can add their own keys without changing the wire format.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from pathlib import Path
from typing import Annotated, Any

import httpx
from fastapi import (
    APIRouter,
    Body,
    Depends,
    File,
    Header,
    HTTPException,
    Request,
    UploadFile,
)
from fastapi.responses import StreamingResponse

from open_pulse.services.crawl_rdf import CRAWL, CRAWL_GRAPH, CYPHER_REL_FOR

from .. import tokens
from ..auth import get_settings, require_auth, require_writable
from ..knowledge import sparql, stores
from .ai_tools import (
    AGENT_FILES_DIR,
    MAX_TOOL_TURNS,
    MAX_TOOL_TURNS_CEILING,
    ToolError,
    ACTION_TOOLS,
    run_tool,
    runtime_tools_spec,
)

router = APIRouter(prefix="/api/ai", tags=["ai"])
log = logging.getLogger(__name__)

_MODELS_TIMEOUT = 10.0
_CHAT_TIMEOUT = 600.0

# Curated chat-model shortlist. The upstream endpoint lists 260+ entries
# (embeddings, rerankers, OCR, dtype variants) — far too many for a picker.
# We surface only these, in this order, and only those the endpoint actually
# offers right now (intersected with the live ``/models`` list). The field
# still accepts any id the user types, so power users aren't boxed in.
#
# These are the **always-resident (24/7)** models — most of the catalogue is
# spun up on demand and cold-starts for minutes on first use, which makes for
# a poor default. The set was determined by probing /chat/completions (the
# 24/7 ones answer in ~0.1s; on-demand ones time out). Re-probe and update if
# RCP changes its always-on roster. Spread: the hub default, a big flagship
# (Kimi-K2.6, ~1T MoE — warm and strong at tool use), two Swiss/EPFL models
# (a 70B and a fast 8B), a Mistral and a Qwen.
_CHAT_MODELS: tuple[str, ...] = (
    "openai/gpt-oss-120b",
    "moonshotai/Kimi-K2.6",
    "swiss-ai/Apertus-70B-Instruct-2509",
    "swiss-ai/Apertus-8B-Instruct-2509",
    "mistralai/Mistral-Small-3.2-24B-Instruct-2506",
    "Qwen/Qwen3-30B-A3B-Instruct-2507",
)
# Cadence of SSE keepalive comments emitted while a tool runs, so a long
# (e.g. ~20s gme_search) round-trip never leaves the connection idle long
# enough for an intermediary proxy to drop it with a 502.
_HEARTBEAT_SECONDS = 10.0
_SCHEMA_CACHE_TTL = 600.0  # 10 min — store schema changes on quest runs, not minutes
_SCHEMA_CACHE: dict[Any, tuple[float, dict[str, Any]]] = {}


def _resolve_key(override: str | None = None) -> str:
    """The API key to send upstream, in precedence order:

    1. ``override`` — a per-request "bring your own key" supplied by the
       browser (never logged, never persisted server-side).
    2. ``agent_llm_api_key`` — an env key dedicated to the agent / hub
       assistants (``HUB_AGENT_LLM_API_KEY``), so the interactive agent can
       run on a separate / rate-limited key from the rest of the hub.
    3. ``llm_api_key`` — the hub's shared key (HUB_LLM_API_KEY / RCP_TOKEN).
    """
    settings = get_settings()
    return (
        (override or "").strip() or settings.agent_llm_api_key or settings.llm_api_key
    )


def _headers(override_key: str | None = None) -> dict[str, str]:
    h = {"Content-Type": "application/json"}
    key = _resolve_key(override_key)
    if key:
        h["Authorization"] = f"Bearer {key}"
    return h


def _base_url() -> str:
    settings = get_settings()
    base = (settings.llm_base_url or "").rstrip("/")
    if not base:
        raise HTTPException(
            status_code=503,
            detail=(
                "LLM endpoint is not configured. Set HUB_LLM_BASE_URL or "
                "rely on the RCP_TOKEN fallback."
            ),
        )
    return base


@router.get("/models", dependencies=[Depends(require_auth)])
def list_models(
    x_op_llm_key: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    """Return the curated chat-model shortlist for the picker.

    The configured endpoint (EPFL RCP) lists 260+ models — embeddings,
    rerankers, OCR, dtype variants — which overwhelm the picker. We fetch
    the live catalog, then narrow it to :data:`_CHAT_MODELS` (intersected
    with what's actually offered), so the UI shows only a handful of strong,
    available chat models. The chat field still accepts any id typed by hand.

    Some endpoints (RCP, OpenAI) gate the model list behind auth; others
    (Ollama, vLLM unauthenticated) don't. We pass the resolved key (a
    browser-supplied ``X-OP-LLM-Key`` wins, so the picker reflects that
    key's allowlist) and fall through to ``{"data": []}`` on any failure
    so the UI can still render a "no models" hint.
    """
    base = _base_url()
    url = f"{base}/models"
    try:
        resp = httpx.get(url, headers=_headers(x_op_llm_key), timeout=_MODELS_TIMEOUT)
    except httpx.HTTPError as exc:
        log.info("models proxy: %s", exc)
        return {"data": [], "error": str(exc)}
    if resp.status_code != 200:
        return {
            "data": [],
            "error": f"HTTP {resp.status_code}: {resp.text[:200]}",
        }
    try:
        body = resp.json()
    except ValueError:
        return {"data": [], "error": "non-JSON response from upstream"}
    # The UI handles both ``{"data":[…]}`` (OpenAI-style) and bare lists
    # (some self-hosted servers); normalise to a list of model dicts.
    raw = body.get("data") if isinstance(body, dict) else body
    raw = raw if isinstance(raw, list) else []
    available = {(m.get("id") if isinstance(m, dict) else m): m for m in raw}
    # Narrow to the curated shortlist, keeping only those the endpoint
    # currently offers, in our preferred order. Fall back to the full list
    # if none of the shortlist is available (mis-set endpoint / renamed
    # models) so the picker is never mysteriously empty.
    picked = [available[mid] for mid in _CHAT_MODELS if mid in available]
    data = picked or raw
    return {"data": [m if isinstance(m, dict) else {"id": m} for m in data]}


# ── Schema introspection ──────────────────────────────────────────────
# The static system prompt describes the v3 schema in prose. That's
# the right baseline (it doesn't change with the data) but it can drift
# from reality when the extractor adds predicates, a new month creates
# a snapshot graph, etc. This block introspects the live SPARQL store
# (the extractor's graphs and the crawl graph) so the assistant's first
# turn always sees today's actual shape — predicates that exist, type
# counts, named graphs, crawl classes and relations.


def _sparql_run_query(
    query: str, *, graphs: tuple[str, ...], timeout: float = 8.0
) -> list[dict[str, Any]] | None:
    """Run a SPARQL SELECT and return the binding list, or None on failure.

    Used only for read-only introspection probes; intentionally
    fail-soft so a slow / unreachable store skips that section of
    the schema dump rather than 500-ing the endpoint.
    """
    settings = get_settings()
    req = sparql.build_request(
        settings.sparql_url,
        query,
        graphs=graphs,
        auth=sparql.store_auth(settings),
        timeout=timeout,
    )
    try:
        return sparql.bindings(sparql.run(req))
    except sparql.SparqlError as exc:
        if exc.kind in ("timeout", "connection", "request"):
            log.info("schema sparql probe: %s", exc)
        return None


def _sparql_schema(scope: tuple[str, ...] = ()) -> dict[str, Any]:
    """Snapshot the SPARQL store's shape: named graphs + top predicates + types.

    All probes are independent + fail-soft. We cap result sizes so the
    payload stays small (each section ≲ 1 KB) — the system message has
    a token budget too. ``scope`` is the caller's named-graph ceiling: every
    probe is restricted to it at the endpoint (``()`` = the whole store).
    """
    out: dict[str, Any] = {}

    graphs = _sparql_run_query(
        "SELECT ?g (COUNT(*) AS ?n) "
        "WHERE { GRAPH ?g { ?s ?p ?o } } "
        "GROUP BY ?g ORDER BY DESC(?n)",
        graphs=scope,
    )
    if graphs is not None:
        out["named_graphs"] = [
            {
                "uri": (g.get("g") or {}).get("value"),
                "triples": int((g.get("n") or {}).get("value", 0) or 0),
            }
            for g in graphs[:20]
            if (g.get("g") or {}).get("value")
        ]

    preds = _sparql_run_query(
        "SELECT ?p (COUNT(*) AS ?n) WHERE { ?s ?p ?o } "
        "GROUP BY ?p ORDER BY DESC(?n) LIMIT 40",
        graphs=scope,
    )
    if preds is not None:
        out["top_predicates"] = [
            {
                "predicate": (p.get("p") or {}).get("value"),
                "count": int((p.get("n") or {}).get("value", 0) or 0),
            }
            for p in preds
            if (p.get("p") or {}).get("value")
        ]

    types = _sparql_run_query(
        "SELECT ?t (COUNT(DISTINCT ?s) AS ?n) WHERE { ?s a ?t } "
        "GROUP BY ?t ORDER BY DESC(?n) LIMIT 20",
        graphs=scope,
    )
    if types is not None:
        out["top_types"] = [
            {
                "type": (t.get("t") or {}).get("value"),
                "count": int((t.get("n") or {}).get("value", 0) or 0),
            }
            for t in types
            if (t.get("t") or {}).get("value")
        ]

    return out


def _crawl_schema(scope: tuple[str, ...] = ()) -> dict[str, Any]:
    """Snapshot the crawl graph: accounts / resources per class and edges
    per relation. Same fail-soft contract as :func:`_sparql_schema`; a
    scoped caller whose ceiling leaves out the crawl graph gets empty
    sections."""
    out: dict[str, Any] = {}
    classes = _sparql_run_query(
        "SELECT ?t (COUNT(DISTINCT ?s) AS ?n) "
        f"WHERE {{ GRAPH <{CRAWL_GRAPH}> {{ ?s a ?t }} }} "
        "GROUP BY ?t ORDER BY DESC(?n)",
        graphs=scope,
    )
    if classes is not None:
        out["class_counts"] = [
            {
                "class": (t.get("t") or {}).get("value"),
                "count": int((t.get("n") or {}).get("value", 0) or 0),
            }
            for t in classes
            if (t.get("t") or {}).get("value")
        ]
    edge_values = " ".join(f"<{p}>" for p in CYPHER_REL_FOR)
    edges = _sparql_run_query(
        "SELECT ?p (COUNT(*) AS ?n) "
        f"WHERE {{ VALUES ?p {{ {edge_values} }} "
        f"GRAPH <{CRAWL_GRAPH}> {{ ?s ?p ?o }} }} "
        "GROUP BY ?p ORDER BY DESC(?n)",
        graphs=scope,
    )
    if edges is not None:
        out["edge_counts"] = [
            {
                "property": (e.get("p") or {}).get("value"),
                "count": int((e.get("n") or {}).get("value", 0) or 0),
            }
            for e in edges
            if (e.get("p") or {}).get("value")
        ]
    return out


@router.get("/schema-context", dependencies=[Depends(require_auth)])
def schema_context() -> dict[str, Any]:
    """Return live introspection of the SPARQL store and its crawl graph.

    Cached for ``_SCHEMA_CACHE_TTL`` seconds so opening the chat panel
    isn't gated on a fresh round-trip every time. The cache is keyed by the
    caller's named-graph ceiling (``"all"`` for unrestricted callers).
    """
    # A graph-scoped reader token only ever sees its allowed named graphs —
    # and never a snapshot cached for a caller with a different ceiling.
    graphs = stores.get_scope_graphs()
    key = ("scoped", *sorted(graphs)) if graphs else "all"
    now = time.monotonic()
    cached = _SCHEMA_CACHE.get(key)
    if cached and now - cached[0] < _SCHEMA_CACHE_TTL:
        return cached[1]
    payload: dict[str, Any] = {
        "sparql": _sparql_schema(graphs),
        "crawl": _crawl_schema(graphs),
        "generated_at": time.time(),
    }
    for stale in [
        k for k, v in _SCHEMA_CACHE.items() if now - v[0] >= _SCHEMA_CACHE_TTL
    ]:
        _SCHEMA_CACHE.pop(stale, None)
    _SCHEMA_CACHE[key] = (now, payload)
    return payload


_SYSTEM_PROMPT = (
    "You are the open-pulse Databases assistant. The user is composing "
    "queries against two back-ends: SPARQL (Oxigraph, default graph "
    "mirrors the latest hybrid extraction at "
    "``https://open-pulse.epfl.ch/graph/{YYYY-MM}/hybrid``) and OpenSearch "
    "(GrimoireLab git_*_enriched / github_*_enriched indices). "
    "The crawler's graph of accounts and repositories lives in the SPARQL "
    f"store too, in the named graph ``<{CRAWL_GRAPH}>`` (query it with "
    f"``GRAPH <{CRAWL_GRAPH}> {{ … }}``, no FROM clause), prefix "
    f"``crawl: <{CRAWL}>``: classes ``crawl:UserAccount`` / "
    "``crawl:OrganizationAccount`` / ``crawl:Resource``; relations "
    "``crawl:contributesTo``, ``crawl:owns``, ``crawl:memberOf``, "
    "``crawl:forkOf``, ``crawl:dependsOn``, ``crawl:follows``, "
    "``crawl:starred``, ``crawl:watches``, ``crawl:openedIssueIn``, "
    "``crawl:openedPullRequestIn``, ``crawl:commentedIn``, "
    "``crawl:reviewedPullRequestIn``; values ``schema:name``, "
    "``crawl:ownerHandle``, ``crawl:exploredAt`` (present = the crawl "
    "visited the node). Node IRIs are platform URLs "
    "(``https://github.com/<login>``, ``https://github.com/<owner>/<repo>``), "
    "the same IRIs the extractor uses for repositories; a crawled account "
    "joins the extractor's people through "
    "``?profile schema:url <https://github.com/<login>> ; pulse:profileOf ?person``. "
    "Key SPARQL predicates: ``schema:SoftwareSourceCode`` for repos; "
    "``schema:Person`` for users; ``org:Organization`` for orgs; "
    "``pulse:ownedBy`` (Repo → Org @id ``https://github.com/<handle>``); "
    "``pulse:githubOrganizationHandle`` (Org → GitHub login literal); "
    "``pulse:discipline`` (Repo → Wikidata Q-code); ``schema:citation`` "
    "(Repo → DOI URL or ScholarlyArticle); ``pulse:Contribution`` nodes "
    "carry ``pulse:contributionCount`` + first/last dates. GitHub repo "
    "internals live under ``gme-internal:`` (``bio``, ``location``, "
    "``company``, ``pushed_at``, ``keywords``, ``license_name``, ``archived``, "
    "etc.). When the user asks for a query, return a single fenced code "
    "block tagged with the engine (``sparql`` / ``opensearch``) "
    "and put a 1-2 sentence rationale outside the block. Prefer the "
    "canonical predicates above over guessing schema.org variants — they "
    "matter, the v3 extractor doesn't emit many older shorthand fields.\n\n"
    "Formatting requirements (strict — the UI relies on these):\n"
    "* ALWAYS open a code fence with the language tag matching the engine: "
    "```sparql``` for SPARQL, ```json``` for "
    "OpenSearch DSL, ```sql``` for OpenSearch SQL. Untagged ``` blocks "
    "won't get syntax highlighting in the chat panel.\n"
    "* Use GitHub-flavoured Markdown for prose: tables with ``|`` for "
    "tabular data, ``**bold**`` for emphasis, ``- `` for lists. The "
    "chat renderer supports tables, lists, headings, blockquotes, "
    "task lists, and inline ``code``.\n"
    "* To VISUALISE data, emit a ```vega-lite fenced block containing a "
    "JSON Vega-Lite spec (or ```vega for full Vega) — the agent chat "
    "renders it as a live chart. You may also emit a ```html block "
    "(shown in a sandboxed iframe on demand) and Markdown images. When "
    "the user asks to plot / chart / visualise, prefer a vega-lite chart "
    "(embed the actual rows as inline ``data.values``) over an ASCII table. "
    "For a network / relationship graph use a full ```vega force-directed "
    "spec (not vega-lite); Vega's many-body (repulsion) force is named "
    "``nbody`` and the edge force is ``link`` — D3 names like ``charge`` are "
    "rejected.\n"
    "* Keep responses tight: 1-2 sentence preamble, the code block, "
    "then a 1-2 sentence follow-up if useful. The chat panel is "
    "420px wide so very long paragraphs hurt readability.\n\n"
    "Agentic mode: when tools (``run_sparql`` / "
    "``run_opensearch`` / ``run_duckdb``) are "
    "exposed in this turn, prefer calling them to verify your answer "
    "before quoting numbers. Use the result rows to refine the query "
    "if needed — you can chain up to a handful of tool calls before "
    "writing the final reply. Always summarise the findings in prose "
    "after the last tool call, citing the actual counts you observed. "
    "Stay read-only: any attempt at a write keyword (INSERT / DELETE / "
    "CREATE / …) is rejected by the guardrail before "
    "reaching the store, so don't try."
)


def _build_messages(
    user_messages: list[dict[str, Any]],
    context: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Compose the conversation: system prompt + context envelope + history.

    ``context`` is folded into a single ``role: system`` message right
    after the static system prompt. Keeping it as a separate message
    (rather than spliced into the user's last turn) means the model
    sees the page state evolve across turns without the user having
    to repaste it.
    """
    out: list[dict[str, Any]] = [{"role": "system", "content": _SYSTEM_PROMPT}]
    if context:
        parts: list[str] = ["# Page context (auto-attached by the hub)"]
        engine = context.get("engine")
        if engine:
            parts.append(f"Active engine: **{engine}**")
        query = context.get("query")
        if query:
            parts.append("Current query in the editor:")
            parts.append(f"```{engine or 'text'}\n{query}\n```")
        named = context.get("named_graphs") or []
        if named:
            parts.append("SPARQL named graphs available:")
            for g in named[:12]:
                if isinstance(g, dict):
                    uri = g.get("uri", "")
                    n = g.get("triples")
                    parts.append(f"- `{uri}` ({n} triples)")
        schema = context.get("schema") or {}
        if schema:
            parts.append(_format_schema_block(schema))
        rows = context.get("preview_rows") or []
        if rows:
            parts.append("Sample rows from the current result table (truncated):")
            parts.append("```json")
            parts.append(json.dumps(rows, indent=2, default=str)[:4000])
            parts.append("```")
        note = context.get("note")
        if note:
            parts.append("User-provided context note:")
            parts.append(str(note)[:4000])
        files = context.get("files") or []
        if files:
            parts.append(
                "Files the user attached (read them with the ``read_file`` / "
                "``list_files`` tools, or query tabular ones with run_duckdb's "
                "``read_csv`` / ``read_parquet`` on the path):"
            )
            for f in files[:20]:
                if isinstance(f, dict):
                    parts.append(
                        f"- `{f.get('name', '')}` "
                        f"({f.get('size', '?')} bytes) → `{f.get('path', '')}`"
                    )
        out.append({"role": "system", "content": "\n\n".join(parts)})
    out.extend(user_messages)
    return out


def _merge_tool_call_delta(acc: list[dict[str, Any]], delta: dict[str, Any]) -> None:
    """Fold a streamed tool-call delta into the accumulator.

    OpenAI sends tool calls in pieces — first frame has ``id`` + name,
    later frames append to ``function.arguments`` as the JSON arrives
    token-by-token. We key by ``index`` (each parallel tool call has
    its own slot) so the merge is order-independent within a call.
    """
    idx = delta.get("index", 0)
    while len(acc) <= idx:
        acc.append(
            {"id": "", "type": "function", "function": {"name": "", "arguments": ""}}
        )
    slot = acc[idx]
    if delta.get("id"):
        slot["id"] = delta["id"]
    if delta.get("type"):
        slot["type"] = delta["type"]
    func = delta.get("function") or {}
    if func.get("name"):
        slot["function"]["name"] = func["name"]
    if func.get("arguments"):
        slot["function"]["arguments"] += func["arguments"]


def _finalize_tool_call(tc: dict[str, Any]) -> dict[str, Any]:
    """Strip the working state and return the OpenAI-shape tool_call."""
    return {
        "id": tc.get("id") or "",
        "type": tc.get("type") or "function",
        "function": {
            "name": (tc.get("function") or {}).get("name", ""),
            "arguments": (tc.get("function") or {}).get("arguments", ""),
        },
    }


def _caller_is_writable(request: Request) -> bool:
    try:
        require_writable(request)
    except HTTPException:
        return False
    return True


def _execute_tool_safely(
    tc: dict[str, Any],
    allowed: frozenset[str] | set[str] = frozenset(),
    *,
    role: str | None = None,
    scope_graphs: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Run the tool, capturing every failure shape into the same envelope
    so the model always sees JSON (never a Python traceback).

    ``allowed`` is the set of tool names this request may execute — the
    names actually offered to the model, minus anything the caller's role
    forbids. The model's choice is untrusted (prompt injection, or a client
    that replays a forged ``tool_calls`` history), so a name outside the set
    is refused here, before dispatch; the default is deny-all."""
    name = (tc.get("function") or {}).get("name", "")
    if name not in allowed:
        return {"error": f"Tool {name!r} is not enabled for this request."}
    raw_args = (tc.get("function") or {}).get("arguments", "")
    try:
        args = json.loads(raw_args) if raw_args else {}
    except (TypeError, ValueError) as exc:
        return {"error": f"Could not parse tool arguments: {exc}"}
    try:
        return run_tool(
            name, args, allow=set(allowed), role=role, scope_graphs=scope_graphs
        )
    except ToolError as exc:
        return {"error": str(exc)}
    except Exception as exc:  # noqa: BLE001 — never propagate to the SSE stream
        log.exception("tool %s crashed", name)
        return {"error": f"Tool crashed: {exc}"}


def _synthetic_tool_frame(tc: dict[str, Any], result: dict[str, Any]) -> str:
    """Emit an SSE frame the chat widget renders as a tool-result card.

    The shape is intentionally distinct from a regular OpenAI delta so
    the client's frame parser can branch on ``op_tool``. We keep the
    payload small — the model already saw the full result via the
    ``role: tool`` message; this is purely for UI display.
    """
    preview = result
    rows = result.get("rows") if isinstance(result, dict) else None
    if isinstance(rows, list) and len(rows) > 25:
        preview = {**result, "rows": rows[:25], "_preview": True}
    body = {
        "op_tool": True,
        "tool_call_id": tc.get("id") or "",
        "name": (tc.get("function") or {}).get("name", ""),
        "arguments": (tc.get("function") or {}).get("arguments", ""),
        "result": preview,
    }
    return f"data: {json.dumps(body, default=str)}\n\n"


def _format_schema_block(schema: dict[str, Any]) -> str:
    """Render the schema dict as a compact Markdown block.

    Kept terse — every line ends up in the LLM's context window so
    we trade verbosity for hit-rate on actual decisions. Predicate /
    type / label lists are bounded by the introspection probe; we just
    layout them here.
    """
    out: list[str] = ["## Live schema (probed at chat-open, cached 10 min)"]
    sparql = schema.get("sparql") or {}
    if sparql:
        out.append("### SPARQL store")
        preds = sparql.get("top_predicates") or []
        if preds:
            out.append("Top predicates (by triple count):")
            for p in preds[:25]:
                out.append(f"- `{p['predicate']}` ({p['count']})")
        types = sparql.get("top_types") or []
        if types:
            out.append("Top RDF types (by distinct subject count):")
            for t in types[:15]:
                out.append(f"- `{t['type']}` ({t['count']})")
    crawl = schema.get("crawl") or {}
    if crawl:
        out.append(f"### Crawl graph (`<{CRAWL_GRAPH}>`)")
        classes = crawl.get("class_counts") or []
        if classes:
            out.append(
                "Classes: "
                + ", ".join(f"`{c['class']}` ({c['count']})" for c in classes[:12])
            )
        edges = crawl.get("edge_counts") or []
        if edges:
            out.append(
                "Relations: "
                + ", ".join(f"`{e['property']}` ({e['count']})" for e in edges[:20])
            )
    return "\n".join(out)


@router.post("/chat", dependencies=[Depends(require_auth)])
async def chat(
    request: Request,
    payload: dict[str, Any] = Body(default_factory=dict),
    x_op_llm_key: Annotated[str | None, Header()] = None,
) -> StreamingResponse:
    """Stream a chat completion via SSE.

    Body shape: ``{"messages": […], "model": "…", "context": {…},
    "temperature": 0.2}``.  ``messages`` is the OpenAI-format
    conversation history (no system prompt — we add ours). ``context``
    is optional and folded into the system messages by ``_build_messages``.
    The response is a text/event-stream where each event's data is one
    raw OpenAI-style SSE frame from the upstream.
    """
    settings = get_settings()
    base = _base_url()
    user_messages = payload.get("messages") or []
    if not isinstance(user_messages, list) or not user_messages:
        raise HTTPException(status_code=400, detail="messages[] is required")
    model = (payload.get("model") or settings.llm_model or "").strip()
    if not model:
        raise HTTPException(
            status_code=503,
            detail="No model configured — set HUB_LLM_MODEL or pass `model` in the body.",
        )
    context = (
        payload.get("context") if isinstance(payload.get("context"), dict) else None
    )
    temperature = float(payload.get("temperature", 0.3))
    # ``tools_enabled`` defaults False so the existing chat UI (the one
    # that just renders text) keeps working unchanged. The agent path
    # only kicks in when the client opts in.
    tools_enabled = bool(payload.get("tools_enabled", False))
    # Optional per-tool selection — the "tools checkpoints" in the agent UI.
    # A list exposes only those tools; absent → all of TOOLS_SPEC; an empty
    # list disables tools for this turn.
    tool_names = payload.get("tool_names")
    if isinstance(tool_names, list):
        allow = {str(n) for n in tool_names}
    else:
        allow = None
    # Build the spec per-request so descriptions carry live context (e.g. the
    # real OpenSearch index names) — keeps the model from inventing indices.
    active_tools = runtime_tools_spec(allow)
    # Readers (and everyone under HUB_READONLY) never get the action tools:
    # drop them from the spec so the model doesn't try, and from the set the
    # executor honours so a call for one is refused regardless.
    if not _caller_is_writable(request):
        active_tools = [
            t for t in active_tools if t["function"]["name"] not in ACTION_TOOLS
        ]
    allowed_tools = (
        frozenset(t["function"]["name"] for t in active_tools)
        if tools_enabled
        else frozenset()
    )
    # Passed down to run_tool, which re-checks the role for action tools and
    # applies the token's named-graph ceiling to the SPARQL tool.
    caller_role = getattr(request.state, "user_role", None)
    caller_scope = tuple(
        tokens.token_scope_graphs(getattr(request.state, "token_id", None)) or ()
    )
    # How many chained tool rounds the agent may take this reply. Client
    # can raise/lower it in the UI; clamped to a hard ceiling so a runaway
    # loop can't melt the LLM budget.
    try:
        max_turns = int(payload.get("max_tool_turns") or MAX_TOOL_TURNS)
    except (TypeError, ValueError):
        max_turns = MAX_TOOL_TURNS
    max_turns = max(1, min(max_turns, MAX_TOOL_TURNS_CEILING))
    messages = _build_messages(user_messages, context)

    async def event_source():
        # When ``tools_enabled`` is on we run an agentic loop: stream
        # the LLM's reply to the client live, but also parse it
        # server-side. If the model finishes a turn with
        # ``finish_reason == "tool_calls"``, we execute each call,
        # synthesise SSE frames carrying the tool results (so the UI
        # can render them), append the assistant + tool messages, and
        # re-call the LLM. Bounded by ``MAX_TOOL_TURNS`` to keep a
        # runaway loop from melting the LLM budget.
        # Flush an initial comment so the proxy commits the 200 and starts
        # streaming immediately, before the first model token arrives.
        yield ": connected\n\n"
        try:
            async with httpx.AsyncClient(timeout=_CHAT_TIMEOUT) as client:
                for turn in range(max_turns + 1):
                    body = {
                        "model": model,
                        "messages": messages,
                        "temperature": temperature,
                        "stream": True,
                    }
                    if tools_enabled and active_tools:
                        body["tools"] = active_tools
                        body["tool_choice"] = "auto"
                    async with client.stream(
                        "POST",
                        f"{base}/chat/completions",
                        headers=_headers(x_op_llm_key),
                        json=body,
                    ) as resp:
                        if resp.status_code != 200:
                            err = await resp.aread()
                            yield (
                                'data: {"error":'
                                + json.dumps(
                                    f"HTTP {resp.status_code}: "
                                    + err.decode("utf-8", errors="replace")[:400]
                                )
                                + "}\n\n"
                            )
                            return
                        # Accumulate the assistant's content + tool calls
                        # as we forward chunks. ``buf`` carries SSE-frame
                        # fragments across ``aiter_text`` chunks (the
                        # network boundary isn't aligned with ``\n\n``).
                        accumulated_content = ""
                        accumulated_tool_calls: list[dict[str, Any]] = []
                        finish_reason: str | None = None
                        buf = ""
                        async for chunk in resp.aiter_text():
                            yield chunk  # pass through to client first
                            buf += chunk
                            while "\n\n" in buf:
                                frame, buf = buf.split("\n\n", 1)
                                # Frame is a series of ``data: …`` /
                                # ``event: …`` lines; we only care about
                                # ``data:`` to read delta state.
                                payload_text = "".join(
                                    line[5:].strip()
                                    for line in frame.splitlines()
                                    if line.startswith("data:")
                                )
                                if not payload_text or payload_text == "[DONE]":
                                    continue
                                try:
                                    obj = json.loads(payload_text)
                                except ValueError:
                                    continue
                                choice = (obj.get("choices") or [{}])[0]
                                delta = choice.get("delta") or {}
                                if delta.get("content"):
                                    accumulated_content += delta["content"]
                                for tc in delta.get("tool_calls") or []:
                                    _merge_tool_call_delta(accumulated_tool_calls, tc)
                                if choice.get("finish_reason"):
                                    finish_reason = choice["finish_reason"]

                    if (
                        not tools_enabled
                        or finish_reason != "tool_calls"
                        or not accumulated_tool_calls
                    ):
                        return  # plain text reply (or final turn) — done
                    if turn >= max_turns:
                        yield (
                            'data: {"error":'
                            + json.dumps(
                                f"Tool-step budget exhausted after {max_turns} "
                                "rounds. The model is still asking to call tools — "
                                "raise 'Max tool steps' in ⚙ Agent & tools if you "
                                "need a longer chain."
                            )
                            + "}\n\n"
                        )
                        return
                    # Append the assistant turn (with its tool_calls) +
                    # one ``role: tool`` message per call result. The
                    # client also gets a synthetic SSE frame for each
                    # result so the chat panel can render it inline.
                    messages.append(
                        {
                            "role": "assistant",
                            "content": accumulated_content or None,
                            "tool_calls": [
                                _finalize_tool_call(tc) for tc in accumulated_tool_calls
                            ],
                        }
                    )
                    for tc in accumulated_tool_calls:
                        # Tools make blocking DB/HTTP calls (SPARQL,
                        # OpenSearch, DuckDB, GME). Run them off the event
                        # loop so a single-worker hub stays responsive — a
                        # synchronous call here freezes every other request
                        # (and the reverse proxy 502s) for the tool's whole
                        # duration. While it runs (gme_search can take ~20s),
                        # emit SSE keepalive comments so the connection never
                        # goes idle long enough for an intermediary proxy to
                        # drop it with a 502.
                        task = asyncio.ensure_future(
                            asyncio.to_thread(
                                _execute_tool_safely,
                                tc,
                                allowed_tools,
                                role=caller_role,
                                scope_graphs=caller_scope,
                            )
                        )
                        while not task.done():
                            done, _ = await asyncio.wait(
                                {task}, timeout=_HEARTBEAT_SECONDS
                            )
                            if not done:
                                yield ": keepalive\n\n"
                        result = task.result()
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": tc.get("id") or "",
                                "content": json.dumps(result, default=str)[:32000],
                            }
                        )
                        yield _synthetic_tool_frame(tc, result)
        except httpx.HTTPError as exc:
            yield 'data: {"error":' + json.dumps(str(exc)) + "}\n\n"

    return StreamingResponse(
        event_source(),
        media_type="text/event-stream",
        headers={
            # Disable response buffering on intermediaries (nginx/caddy)
            # so tokens reach the client immediately.
            "X-Accel-Buffering": "no",
            "Cache-Control": "no-cache",
        },
    )


# ── Attached files (Agent chat) ─────────────────────────────────────────────
# Uploads land in AGENT_FILES_DIR (under /tmp — ephemeral). The agent reads
# them back through the read_file / list_files tools, or queries tabular ones
# with run_duckdb's read_csv / read_parquet on the returned path.

_MAX_FILE_BYTES = 25 * 1024 * 1024  # 25 MB / file
_MAX_FILES = 50  # files kept in the scratch dir at once
_MAX_TOTAL_BYTES = 200 * 1024 * 1024  # 200 MB across all of them


def _sanitize_filename(name: str) -> str:
    base = re.sub(r"[^A-Za-z0-9._-]", "_", Path(name or "").name).strip("._")
    return (base or "file")[:120]


def _scratch_usage() -> tuple[int, int]:
    """(file count, total bytes) currently in the agent scratch dir."""
    count = total = 0
    if AGENT_FILES_DIR.is_dir():
        for p in AGENT_FILES_DIR.iterdir():
            if p.is_file() and not p.is_symlink():
                count += 1
                total += p.stat().st_size
    return count, total


@router.get("/files", dependencies=[Depends(require_auth)])
def list_agent_files() -> dict[str, Any]:
    """List the files attached to the agent chat (scratch dir under /tmp)."""
    files: list[dict[str, Any]] = []
    if AGENT_FILES_DIR.is_dir():
        for p in sorted(AGENT_FILES_DIR.iterdir()):
            if p.is_file():
                files.append({"name": p.name, "size": p.stat().st_size, "path": str(p)})
    return {"files": files, "dir": str(AGENT_FILES_DIR)}


@router.post("/files", dependencies=[Depends(require_auth), Depends(require_writable)])
async def upload_agent_file(file: UploadFile = File(...)) -> dict[str, Any]:
    """Save an uploaded file to the agent scratch dir, streaming to disk.

    Admin-only (the scratch dir is shared by every user and lives on the
    hub's own disk) and bounded: 25 MB per file, ``_MAX_FILES`` files and
    ``_MAX_TOTAL_BYTES`` in total — delete old attachments to make room."""
    AGENT_FILES_DIR.mkdir(parents=True, exist_ok=True)
    count, used = _scratch_usage()
    if count >= _MAX_FILES:
        raise HTTPException(
            status_code=413,
            detail=f"Too many attached files (max {_MAX_FILES}) — delete some first.",
        )
    budget = min(_MAX_FILE_BYTES, _MAX_TOTAL_BYTES - used)
    # ``_sanitize_filename`` keeps only the basename and maps everything
    # outside [A-Za-z0-9._-] to "_", so the name can't carry a path separator
    # or be "."/".."; the resolve() check below is belt and braces.
    name = _sanitize_filename(file.filename or "file")
    base = AGENT_FILES_DIR.resolve()
    target = AGENT_FILES_DIR / name
    # Don't clobber a different existing upload — suffix the stem.
    if target.exists() or target.is_symlink():
        stem = target.stem
        suffix = target.suffix
        i = 1
        while target.exists() or target.is_symlink():
            name = f"{stem}-{i}{suffix}"
            target = AGENT_FILES_DIR / name
            i += 1
    if target.resolve().parent != base:
        raise HTTPException(status_code=400, detail="Invalid file name.")
    size = 0
    try:
        with target.open("wb") as out:
            while chunk := await file.read(1 << 20):
                size += len(chunk)
                if size > budget:
                    raise HTTPException(
                        status_code=413,
                        detail=(
                            "File too large (max 25 MB)."
                            if budget == _MAX_FILE_BYTES
                            else "Attached-files quota exceeded — delete some first."
                        ),
                    )
                out.write(chunk)
    except HTTPException:
        target.unlink(missing_ok=True)
        raise
    return {"name": name, "size": size, "path": str(target)}


@router.delete(
    "/files/{name}", dependencies=[Depends(require_auth), Depends(require_writable)]
)
def delete_agent_file(name: str) -> dict[str, str]:
    """Remove one attached file (name is confined to the scratch dir)."""
    base = AGENT_FILES_DIR.resolve()
    # Not resolve()d: a symlink planted in the dir must be removed itself,
    # never followed to whatever it points at.
    target = base / Path(name).name
    if target.parent != base or target.name in ("", ".", ".."):
        raise HTTPException(status_code=400, detail="Invalid file name.")
    target.unlink(missing_ok=True)
    return {"status": "deleted", "name": target.name}
