"""The hub's one SPARQL-protocol client.

Every hub read of the RDF store (Oxigraph behind the authenticating
``sparql-proxy``) goes through this module: the knowledge resolvers
(``stores.sparql_select``), the SPARQL consoles, the agent tool, the AI
schema probe, the projects builder and the stats sampler. It owns the five
things those callers used to each do by hand:

* **endpoint + credentials** — :func:`query_url`, :func:`store_auth`;
* **named-graph scope** — :func:`scope_params` (the endpoint-enforced
  dataset restriction behind a reader token's graph ceiling) and
  :func:`guard_raw_query` (the ``SERVICE`` guard for query text the hub
  did not write);
* **request building** — :func:`build_request` → :class:`SparqlRequest`;
* **result parsing** — :func:`bindings`, :func:`head_vars`,
  :func:`cell_value`, :func:`rows`, :func:`records`;
* **error classification** — :class:`SparqlError`.

:func:`run` (sync) and :func:`arun` (async) share all of it and differ only
in the transport call.

``graphs`` is a *required* argument of :func:`build_request` on purpose: a
caller has to say which named graphs the request may read (``()`` = the
whole store), so a new call site cannot forget a scoped reader's ceiling by
omission. This module never reads the request context itself — the ceiling
contextvar lives in :mod:`.stores` (``get_scope_graphs``).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

import httpx

from open_pulse.utils.grimoire.applier_client import (
    SPARQL_RESULTS_JSON,
    sparql_query_url,
)

ErrorKind = Literal["timeout", "connection", "request", "http", "invalid_response"]

# Numeric XSD datatypes Oxigraph returns; :func:`cell_value` casts these back
# to int / float when asked for typed values.
XSD_INT_TYPES = frozenset(
    {
        "http://www.w3.org/2001/XMLSchema#integer",
        "http://www.w3.org/2001/XMLSchema#int",
        "http://www.w3.org/2001/XMLSchema#long",
        "http://www.w3.org/2001/XMLSchema#nonNegativeInteger",
    }
)
XSD_FLOAT_TYPES = frozenset(
    {
        "http://www.w3.org/2001/XMLSchema#decimal",
        "http://www.w3.org/2001/XMLSchema#double",
        "http://www.w3.org/2001/XMLSchema#float",
    }
)

# Query text that could step outside an endpoint-side dataset restriction:
# federation (``SERVICE``), or a ``\u`` escape that could spell it.
_SCOPE_ESCAPE_RE = re.compile(r"\bSERVICE\b|\\u", re.IGNORECASE)


class SparqlError(Exception):
    """A SPARQL request that did not produce a results document.

    ``kind`` says why:

    * ``"timeout"`` — the store did not answer in time;
    * ``"connection"`` — it could not be reached (refused, DNS, reset, …);
    * ``"request"`` — any other transport-level ``httpx`` error;
    * ``"http"`` — it answered with a non-200 status (``status`` / ``body``);
    * ``"invalid_response"`` — a 200 whose body is not a JSON object.

    ``__cause__`` is the underlying ``httpx`` / JSON exception when there is
    one — callers that used to let that exception escape re-raise it via
    :meth:`reraise_cause` to keep their old behaviour.
    """

    def __init__(
        self,
        kind: ErrorKind,
        message: str,
        *,
        status: int | None = None,
        body: str = "",
    ) -> None:
        super().__init__(message)
        self.kind: ErrorKind = kind
        self.status = status
        self.body = body

    @property
    def reason(self) -> str:
        """Short, user-safe label (the vocabulary ``stores.record_failure``
        uses): ``timeout`` / ``unreachable`` / ``HTTP 503`` / ``invalid
        response`` / ``error (<ExceptionName>)``."""
        if self.kind == "timeout":
            return "timeout"
        if self.kind == "connection":
            return "unreachable"
        if self.kind == "http":
            return f"HTTP {self.status}"
        if self.kind == "invalid_response":
            return "invalid response"
        return f"error ({type(self.__cause__ or self).__name__})"

    def reraise_cause(self) -> None:
        """Raise the original transport / JSON exception, if there was one."""
        if self.__cause__ is not None:
            raise self.__cause__


# ── endpoint / credentials / scope ───────────────────────────────────────


def query_url(endpoint: str) -> str:
    """The ``/query`` URL for a store base URL (or an already-full path)."""
    return sparql_query_url(endpoint)


def store_auth(settings: Any, *, require_both: bool = True) -> tuple[str, str] | None:
    """Basic credentials for the configured store, from the hub settings
    (``sparql_user`` / ``sparql_password``), or ``None`` to go anonymous.

    ``require_both=False`` sends credentials when *either* half is set —
    what ``stores.sparql_select`` has always done."""
    user, password = settings.sparql_user, settings.sparql_password
    usable = (user and password) if require_both else (user or password)
    return (user, password) if usable else None


def scope_params(graphs: Iterable[str] | None) -> dict[str, list[str]]:
    """SPARQL-protocol params restricting the queryable dataset to
    ``graphs`` — merged as the default graph *and* exposed as named graphs,
    so the query can only ever see them whatever its text says. Enforced by
    the endpoint. ``{}`` when ``graphs`` is empty (no restriction)."""
    scoped = [g for g in (graphs or ()) if g]
    if not scoped:
        return {}
    return {"default-graph-uri": scoped, "named-graph-uri": list(scoped)}


def guard_raw_query(query: str, graphs: Iterable[str] | None) -> tuple[str, ...]:
    """The graph ceiling to enforce on query text the hub did not write
    (consoles, the agent tool) — ``graphs`` minus empty entries.

    Raises ``ValueError`` for a scoped query that uses ``SERVICE`` or a
    ``\\u`` escape: federation would step outside the dataset restriction.
    Unscoped callers (``()``) are never refused."""
    scoped = tuple(g for g in (graphs or ()) if g)
    if scoped and _SCOPE_ESCAPE_RE.search(query or ""):
        raise ValueError(
            "This token is restricted to specific named graphs: SERVICE clauses "
            "and \\u escapes are not allowed in its SPARQL queries."
        )
    return scoped


def raw_query_scope_params(
    query: str, graphs: Iterable[str] | None
) -> dict[str, list[str]]:
    """:func:`scope_params` behind :func:`guard_raw_query`."""
    return scope_params(guard_raw_query(query, graphs))


# ── request ──────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class SparqlRequest:
    """One SPARQL-protocol query request (``GET <url>?query=…``)."""

    url: str
    query: str
    graphs: tuple[str, ...]
    auth: tuple[str, str] | None
    timeout: float

    @property
    def params(self) -> dict[str, Any]:
        return {"query": self.query, **scope_params(self.graphs)}

    @property
    def headers(self) -> dict[str, str]:
        return {"Accept": SPARQL_RESULTS_JSON}


def build_request(
    endpoint: str,
    query: str,
    *,
    graphs: Iterable[str] | None,
    auth: tuple[str, str] | None,
    timeout: float,
) -> SparqlRequest:
    """Describe a query against ``endpoint`` (base URL or ``/query`` path).

    ``graphs`` is the named-graph ceiling to enforce (``()`` / ``None`` =
    unrestricted) — required, see the module docstring. ``timeout`` is
    required too: every caller has its own budget."""
    return SparqlRequest(
        url=query_url(endpoint),
        query=query,
        graphs=tuple(g for g in (graphs or ()) if g),
        auth=auth,
        timeout=timeout,
    )


# ── transport (the only part sync and async do not share) ────────────────


def _transport_error(exc: httpx.HTTPError) -> SparqlError:
    kind: ErrorKind = "request"
    if isinstance(exc, httpx.TimeoutException):
        kind = "timeout"
    elif isinstance(exc, httpx.TransportError):
        kind = "connection"
    return SparqlError(kind, str(exc))


def _decode(resp: Any) -> dict[str, Any]:
    """Response → SPARQL JSON results document, or :class:`SparqlError`."""
    if resp.status_code != 200:
        body = resp.text
        raise SparqlError(
            "http",
            f"HTTP {resp.status_code}: {body[:200]}",
            status=resp.status_code,
            body=body,
        )
    try:
        doc = resp.json()
    except ValueError as exc:
        raise SparqlError("invalid_response", str(exc)) from exc
    if not isinstance(doc, dict):
        raise SparqlError("invalid_response", "response is not a JSON object")
    return doc


def run(req: SparqlRequest) -> dict[str, Any]:
    """Send ``req`` synchronously and return the results document.

    Raises :class:`SparqlError`."""
    try:
        resp = httpx.get(
            req.url,
            params=req.params,
            headers=req.headers,
            auth=req.auth,
            timeout=req.timeout,
        )
    except httpx.HTTPError as exc:
        raise _transport_error(exc) from exc
    return _decode(resp)


async def arun(
    req: SparqlRequest, *, client: httpx.AsyncClient | None = None
) -> dict[str, Any]:
    """Async twin of :func:`run`. Reuses ``client`` when given (the request
    timeout is then applied per call), else opens one for this request.

    Raises :class:`SparqlError`."""
    try:
        if client is None:
            async with httpx.AsyncClient(timeout=req.timeout) as fresh:
                resp = await fresh.get(
                    req.url, params=req.params, headers=req.headers, auth=req.auth
                )
        else:
            resp = await client.get(
                req.url,
                params=req.params,
                headers=req.headers,
                auth=req.auth,
                timeout=req.timeout,
            )
    except httpx.HTTPError as exc:
        raise _transport_error(exc) from exc
    return _decode(resp)


# ── results ──────────────────────────────────────────────────────────────


def head_vars(doc: Mapping[str, Any]) -> list[str]:
    """The SELECT variables, in projection order."""
    return (doc.get("head") or {}).get("vars") or []


def bindings(doc: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The raw solution rows: ``[{var: {"type", "value", …}}, …]``. A
    variable that is unbound in a solution is simply absent from its row."""
    return (doc.get("results") or {}).get("bindings") or []


def cell_value(cell: Mapping[str, Any] | None, *, typed: bool = False) -> Any:
    """The value of one RDF term (IRI, literal or blank node label) as a
    string; ``None`` for an unbound variable. With ``typed``, numeric XSD
    literals are cast to int / float (left as strings when malformed)."""
    if not cell:
        return None
    value = cell.get("value")
    if not typed:
        return value
    datatype = cell.get("datatype") or ""
    try:
        if datatype in XSD_INT_TYPES:
            return int(value)
        if datatype in XSD_FLOAT_TYPES:
            return float(value)
    except (TypeError, ValueError):
        pass
    return value


def rows(doc: Mapping[str, Any], *, typed: bool = False) -> list[list[Any]]:
    """Solutions as value lists aligned with :func:`head_vars`."""
    variables = head_vars(doc)
    return [
        [cell_value(b.get(v), typed=typed) for v in variables] for b in bindings(doc)
    ]


def records(doc: Mapping[str, Any], *, typed: bool = False) -> list[dict[str, Any]]:
    """Solutions as ``{var: value}`` dicts over :func:`head_vars`."""
    variables = head_vars(doc)
    return [
        {v: cell_value(b.get(v), typed=typed) for v in variables} for b in bindings(doc)
    ]
