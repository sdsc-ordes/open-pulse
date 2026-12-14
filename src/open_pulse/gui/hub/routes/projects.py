"""Projects builder: query SPARQL, post to applier — both proxied through the hub."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx
from fastapi import APIRouter, Body, Depends, HTTPException, Request

from ..auth import get_settings, require_auth, require_writable
from ..queries import (
    FACETS,
    build_filtered_query,
    builtin_query_dicts,
)

# One shared client for the SPARQL → projects.json → applier flow, so the hub
# buttons, the CLI and the quest step build the same shape under the same keys.
from open_pulse.utils.grimoire import applier_client as ac

from .ai_tools import sparql_scope_params
from .databases import request_scope_graphs, resolve_endpoint

router = APIRouter(prefix="/api/projects", tags=["projects"])

# Numeric XSD datatypes the SPARQL store returns. Cast cells with these
# datatypes back to int/float so the tree-table renderer can sort them
# numerically and the column-type 'auto' detection picks the right
# shape. Everything else stays as a string (URIs, dates, plain literals).
_XSD_INT_TYPES = frozenset(
    {
        "http://www.w3.org/2001/XMLSchema#integer",
        "http://www.w3.org/2001/XMLSchema#int",
        "http://www.w3.org/2001/XMLSchema#long",
        "http://www.w3.org/2001/XMLSchema#nonNegativeInteger",
    }
)
_XSD_FLOAT_TYPES = frozenset(
    {
        "http://www.w3.org/2001/XMLSchema#decimal",
        "http://www.w3.org/2001/XMLSchema#double",
        "http://www.w3.org/2001/XMLSchema#float",
    }
)


def _parse_bindings_to_table(
    head_vars: list[str], bindings: list[dict[str, Any]]
) -> dict[str, Any]:
    """Turn a SPARQL SELECT response into the tree-table contract.

    Returns ``{columns, rows, repos, repo_column, row_count}``:

      columns      list of var names, in select order
      rows         list of value lists (one per binding); numeric XSD
                   types cast to int/float, everything else as string
      repos        flat list of repo URLs, derived from whichever
                   ac.REPO_COLUMN_CANDIDATES var is present (back-compat
                   with the Apply → workflow)
      repo_column  which var supplied the repos list (or None if no
                   recognisable column exists in this query)
      row_count    len(rows) — the table size, distinct from
                   len(repos) which is the post-dedup URL count
    """
    rows: list[list[Any]] = []
    for b in bindings:
        row: list[Any] = []
        for v in head_vars:
            cell = b.get(v)
            if cell is None:
                row.append(None)
                continue
            val = cell.get("value")
            t = cell.get("datatype") or ""
            if t in _XSD_INT_TYPES:
                try:
                    val = int(val)
                except (TypeError, ValueError):
                    pass
            elif t in _XSD_FLOAT_TYPES:
                try:
                    val = float(val)
                except (TypeError, ValueError):
                    pass
            row.append(val)
        rows.append(row)

    repo_col: str | None = None
    for candidate in ac.REPO_COLUMN_CANDIDATES:
        if candidate in head_vars:
            repo_col = candidate
            break
    repos: list[str] = []
    if repo_col is not None:
        col_idx = head_vars.index(repo_col)
        repos = sorted(
            {
                r[col_idx]
                for r in rows
                if isinstance(r[col_idx], str)
                and r[col_idx].startswith(("http://", "https://"))
            }
        )
    return {
        "columns": head_vars,
        "rows": rows,
        "repos": repos,
        "repo_column": repo_col,
        "row_count": len(rows),
    }


@router.post("/sparql/query", dependencies=[Depends(require_auth)])
async def run_sparql(
    request: Request,
    payload: dict[str, Any] = Body(default_factory=dict),
) -> dict[str, Any]:
    """Run a SELECT against the SPARQL endpoint and return the bindings.

    Body (all optional):
      endpoint: SPARQL base URL or full /query path (defaults to settings.sparql_url)
      query: SPARQL string (defaults to the schema:SoftwareSourceCode select)
      auth_user / auth_password: optional Basic credentials
    """
    settings = get_settings()
    # A non-default endpoint is admin-only and never gets the server creds.
    base, is_default = resolve_endpoint(
        request, payload.get("endpoint"), settings.sparql_url, suffix="/query"
    )
    endpoint = base + "/query"
    query = payload.get("query") or ac.DEFAULT_QUERY
    # A graph-scoped reader token only ever sees its allowed named graphs.
    try:
        scope_params = sparql_scope_params(query, request_scope_graphs(request))
    except ValueError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    # Per-request auth wins; otherwise fall back to the server-side
    # SPARQL_AUTH (parsed into user / password by the settings loader) —
    # only when querying the configured store.
    user = (payload.get("auth_user") or "").strip()
    pw = payload.get("auth_password") or ""
    if is_default:
        user = user or settings.sparql_user
        pw = pw or settings.sparql_password
    auth = (user, pw) if user and pw else None

    headers = {"Accept": "application/sparql-results+json"}
    async with httpx.AsyncClient(timeout=30.0) as c:
        resp = await c.get(
            endpoint,
            params={"query": query, **scope_params},
            headers=headers,
            auth=auth,
        )
    if resp.status_code != 200:
        raise HTTPException(
            status_code=502,
            detail=f"SPARQL endpoint returned HTTP {resp.status_code}: {resp.text[:200]}",
        )
    body = resp.json()
    table = _parse_bindings_to_table(
        (body.get("head") or {}).get("vars") or [],
        (body.get("results") or {}).get("bindings") or [],
    )
    # ``count`` retained for back-compat with the marquee/status line —
    # it's the number of repo URLs the Apply → workflow would push, not
    # the row count of the result set.
    return {"count": len(table["repos"]), **table}


@router.post("/build", dependencies=[Depends(require_auth), Depends(require_writable)])
def build(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """Wrap a repo list in the GrimoireLab projects.json envelope (no I/O)."""
    repos = list(payload.get("repos") or [])
    title = payload.get("title") or ac.DEFAULT_GROUP_TITLE
    return ac.build_projects_json(repos, title)


@router.post("/apply", dependencies=[Depends(require_auth), Depends(require_writable)])
async def apply(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """Forward a projects.json payload to the applier sidecar.

    Body:
      projects_json: dict — the full projects.json envelope to write
      applier_token: str — the APPLIER_AUTH bearer the sidecar expects
      applier_url: str — optional override (defaults to settings.applier_url)
    """
    settings = get_settings()
    # Per-request token (from the Settings page → localStorage) wins;
    # otherwise we fall back to the server-side APPLIER_AUTH the hub
    # container was started with. Only fail if neither is set.
    # The server-side token is only ever sent to the configured applier — a
    # caller-supplied ``applier_url`` must bring its own token.
    custom_url = (payload.get("applier_url") or "").strip().rstrip("/")
    is_default = not custom_url or custom_url == settings.applier_url.rstrip("/")
    token = (payload.get("applier_token") or "").strip()
    if not token and is_default:
        token = settings.applier_auth
    if not token:
        raise HTTPException(
            status_code=400,
            detail="No applier credentials available. Set APPLIER_AUTH in your "
            ".env (server-side default) or paste a token under Settings "
            "→ GrimoireLab projects key for a remote deployment.",
        )
    projects_json = payload.get("projects_json")
    if not isinstance(projects_json, dict) or not projects_json:
        raise HTTPException(
            status_code=400, detail="projects_json must be a non-empty object"
        )
    try:
        return await asyncio.to_thread(
            ac.post_to_applier,
            custom_url or settings.applier_url,
            token,
            projects_json,
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


# ── Templates + facets ──────────────────────────────────────────────────────


@router.get("/templates", dependencies=[Depends(require_auth)])
def list_templates() -> dict[str, Any]:
    """Return the built-in SPARQL query library (parameterised templates)."""
    return {"templates": builtin_query_dicts()}


_FACETS_CACHE: dict[str, Any] = {"at": 0.0, "data": None, "endpoint": ""}
_FACETS_TTL = (
    30.0  # seconds — cheap enough to refresh, expensive enough to skip on every nav
)


async def _run_sparql(
    client: httpx.AsyncClient,
    endpoint: str,
    query: str,
    auth: tuple[str, str] | None = None,
) -> dict[str, Any]:
    url = endpoint.rstrip("/")
    if not url.endswith("/query"):
        url += "/query"
    resp = await client.get(
        url,
        params={"query": query},
        headers={"Accept": "application/sparql-results+json"},
        auth=auth,
        timeout=30.0,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:200]}")
    return resp.json()


@router.get("/facets", dependencies=[Depends(require_auth)])
async def facets(refresh: bool = False) -> dict[str, Any]:
    """Enumerate every facet's distinct values + counts.

    Runs one SPARQL ``SELECT … GROUP BY ?value`` per facet against the
    configured store (in parallel) and shapes the result for the UI. Cached
    for ``_FACETS_TTL`` seconds; pass ``?refresh=true`` to bypass.
    """
    settings = get_settings()
    endpoint = settings.sparql_url
    # The sparql-proxy in front of Oxigraph requires Basic Auth. Resolve
    # the credentials the hub container was booted with (SPARQL_AUTH,
    # parsed in the settings loader) and thread them into every per-facet
    # query — without this the proxy returns 401 and every facet card
    # shows "⚠ HTTP 401".
    auth: tuple[str, str] | None = None
    if settings.sparql_user and settings.sparql_password:
        auth = (settings.sparql_user, settings.sparql_password)
    now = time.time()
    if (
        not refresh
        and _FACETS_CACHE["data"] is not None
        and _FACETS_CACHE["endpoint"] == endpoint
        and now - _FACETS_CACHE["at"] < _FACETS_TTL
    ):
        return _FACETS_CACHE["data"]

    async def _facet_values(client: httpx.AsyncClient, facet) -> dict[str, Any]:
        try:
            body = await _run_sparql(client, endpoint, facet.values_query, auth=auth)
        except Exception as exc:  # noqa: BLE001 — surface the error per facet
            return {
                "key": facet.key,
                "label": facet.label,
                "description": facet.description,
                "predicate_path": facet.predicate_path,
                "error": str(exc),
                "values": [],
            }
        bindings = (body.get("results") or {}).get("bindings") or []
        values: list[dict[str, Any]] = []
        for b in bindings:
            cell = b.get("value") or {}
            cnt = b.get("count") or {}
            try:
                count = int(cnt.get("value") or 0)
            except (TypeError, ValueError):
                count = 0
            values.append(
                {
                    "value": cell.get("value", ""),
                    "type": cell.get("type", "literal"),
                    "count": count,
                }
            )
        return {
            "key": facet.key,
            "label": facet.label,
            "description": facet.description,
            "predicate_path": facet.predicate_path,
            "values": values,
        }

    async with httpx.AsyncClient() as client:
        results = await asyncio.gather(
            *(_facet_values(client, f) for f in FACETS),
            return_exceptions=False,
        )
        # Decorate Wikidata IRIs (e.g. ``http://www.wikidata.org/entity/Q428691``)
        # with their human-readable label. We batch every Q-id we
        # found across all facets into one ``wbgetentities`` call and
        # cache the result in process memory — 15 disciplines + a
        # handful of others means one HTTP round-trip on the first
        # uncached load, then nothing.
        await _decorate_wikidata_labels(client, results)

    payload = {"endpoint": endpoint, "facets": list(results)}
    _FACETS_CACHE["data"] = payload
    _FACETS_CACHE["at"] = now
    _FACETS_CACHE["endpoint"] = endpoint
    return payload


# In-process cache of Wikidata Q-id → English label. Discipline
# values in our SPARQL store are stored as opaque Wikidata IRIs;
# resolving them to a label here keeps the data clean (we don't
# duplicate Wikidata into our triples) without making the UI render
# raw Q-numbers.
_WIKIDATA_LABEL_CACHE: dict[str, str] = {}
_WIKIDATA_IRI_PREFIX = "http://www.wikidata.org/entity/"


async def _decorate_wikidata_labels(
    client: httpx.AsyncClient,
    facets_payload: list[dict[str, Any]],
) -> None:
    """For every facet value whose ``value`` is a Wikidata entity IRI,
    add a ``label`` field with its English label. Cached.
    """
    # Collect every Q-id that needs resolving, minus what we already
    # have in the cache.
    needed: set[str] = set()
    for facet in facets_payload:
        for v in facet.get("values") or []:
            iri = v.get("value") or ""
            if iri.startswith(_WIKIDATA_IRI_PREFIX):
                qid = iri[len(_WIKIDATA_IRI_PREFIX) :]
                if qid and qid not in _WIKIDATA_LABEL_CACHE:
                    needed.add(qid)
    if needed:
        # The MediaWiki API allows up to 50 IDs per call. Batch.
        chunks = [list(needed)[i : i + 50] for i in range(0, len(needed), 50)]
        for chunk in chunks:
            try:
                # Wikidata's API rejects requests whose User-Agent
                # doesn't identify the tool + contact (per their bot
                # policy at meta.wikimedia.org/wiki/User-Agent_policy).
                # httpx's default ``python-httpx/X.Y`` returns 403
                # against the action API — give it a proper UA.
                r = await client.get(
                    "https://www.wikidata.org/w/api.php",
                    params={
                        "action": "wbgetentities",
                        "ids": "|".join(chunk),
                        "props": "labels",
                        "languages": "en",
                        "format": "json",
                    },
                    timeout=8.0,
                    headers={
                        "User-Agent": (
                            "open-pulse-hub/1.0 "
                            "(+https://github.com/sdsc-ordes/open-pulse; "
                            "open-pulse@epfl.ch) httpx"
                        ),
                        "Accept": "application/json",
                    },
                )
                if r.status_code != 200:
                    continue
                payload = r.json()
            except Exception:  # noqa: BLE001 — never fatal
                continue
            for qid, ent in (payload.get("entities") or {}).items():
                label = (
                    ((ent.get("labels") or {}).get("en") or {}).get("value")
                ) or qid
                _WIKIDATA_LABEL_CACHE[qid] = label

    # Now annotate every facet value in place.
    for facet in facets_payload:
        for v in facet.get("values") or []:
            iri = v.get("value") or ""
            if iri.startswith(_WIKIDATA_IRI_PREFIX):
                qid = iri[len(_WIKIDATA_IRI_PREFIX) :]
                lbl = _WIKIDATA_LABEL_CACHE.get(qid)
                if lbl:
                    v["label"] = lbl


@router.post(
    "/build-from-filters",
    dependencies=[Depends(require_auth), Depends(require_writable)],
)
async def build_from_filters(
    request: Request,
    payload: dict[str, Any] = Body(default_factory=dict),
) -> dict[str, Any]:
    """Compose a SPARQL query from a facet-selection map and run it.

    Body shape::

        {
          "selections": {"organization": ["sdsc-ordes"], "license": ["..."]},
          "endpoint": "http://sparql-proxy:7878"   # optional
        }

    Returns the generated query, the matching repos, and the count.
    """
    settings = get_settings()
    selections = payload.get("selections") or {}
    if not isinstance(selections, dict):
        raise HTTPException(status_code=400, detail="selections must be an object")

    cleaned: dict[str, list[str]] = {}
    for key, values in selections.items():
        if not isinstance(values, list):
            continue
        cleaned[str(key)] = [str(v) for v in values if isinstance(v, (str, int, float))]

    query = build_filtered_query(cleaned)
    endpoint, is_default = resolve_endpoint(
        request, payload.get("endpoint"), settings.sparql_url, suffix="/query"
    )
    # Same fallback rule as /sparql/query — body wins, otherwise pull
    # the credentials the hub container was started with (SPARQL_AUTH),
    # only when querying the configured store.
    user = (payload.get("auth_user") or "").strip()
    pw = payload.get("auth_password") or ""
    if is_default:
        user = user or settings.sparql_user
        pw = pw or settings.sparql_password
    auth = (user, pw) if user and pw else None

    try:
        async with httpx.AsyncClient() as client:
            body = await _run_sparql(client, endpoint, query, auth=auth)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    table = _parse_bindings_to_table(
        (body.get("head") or {}).get("vars") or [],
        (body.get("results") or {}).get("bindings") or [],
    )
    return {
        "query": query,
        "selections": cleaned,
        "count": len(table["repos"]),
        **table,
    }


@router.post(
    "/build-by-owner", dependencies=[Depends(require_auth), Depends(require_writable)]
)
def build_by_owner(
    payload: dict[str, Any] = Body(default_factory=dict),
) -> dict[str, Any]:
    """Build (and optionally apply) an owner-grouped projects.json.

    Body (all optional):
      include_unexplored: bool          — include unvisited Repo nodes too
      min_repos_per_owner: int          — drop owners with < N repos
      title_prefix: str                 — prepend to each group's display title
      apply: bool                       — also POST to the applier
      neo4j_password: str               — override server-side NEO4J_AUTH

    Returns ``{owners, repos, projects_json, applied, applier_response?}``.
    """
    import os

    settings = get_settings()

    pw = (payload.get("neo4j_password") or "").strip()
    if not pw:
        # Match the runner's parsing — NEO4J_AUTH is "user/password".
        raw = os.environ.get("NEO4J_AUTH", "")
        if "/" in raw:
            pw = raw.split("/", 1)[1]
    if not pw:
        raise HTTPException(
            status_code=400,
            detail="No Neo4j password available. Set NEO4J_AUTH in .env or "
            "include neo4j_password in the request body.",
        )

    include_unexplored = bool(payload.get("include_unexplored", False))
    min_repos = int(payload.get("min_repos_per_owner", 1) or 1)
    title_prefix = str(payload.get("title_prefix", "") or "")
    do_apply = bool(payload.get("apply", False))

    try:
        projects, total = ac.build_owner_grouped_projects(
            neo4j_endpoint=settings.neo4j_url,
            neo4j_auth=("neo4j", pw),
            include_unexplored=include_unexplored,
            min_repos_per_owner=min_repos,
            title_prefix=title_prefix,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=502, detail=f"Neo4j query failed: {exc}"
        ) from exc

    response: dict[str, Any] = {
        "owners": len(projects),
        "repos": total,
        "projects_json": projects,
        "applied": False,
    }

    if do_apply and projects:
        token = settings.applier_auth
        if not token:
            raise HTTPException(
                status_code=400,
                detail="apply=true but APPLIER_AUTH is not set on the server "
                "and no override was provided.",
            )
        try:
            applier_resp = ac.post_to_applier(
                applier_url=settings.applier_url,
                bearer_token=token,
                payload=projects,
            )
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        response["applied"] = True
        response["applier_response"] = applier_resp
    return response
