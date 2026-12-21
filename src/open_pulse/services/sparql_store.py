"""SPARQL-store service client (technology-agnostic).

Speaks the SPARQL 1.1 Protocol + Graph Store HTTP Protocol — works against
any compliant store. The store-specific decision belongs to deploy/compose,
not this code.

- ``upload(jsonld_payload)``  →  ``POST  <endpoint>/store?default``
- ``replace_graph(nt, graph)`` →  ``PUT   <endpoint>/store?graph=<graph>``
- ``check_sparql()``          →  ``GET   <endpoint>/``  (public, no auth)

Auth: Basic Auth credentials are resolved at call time from the env var
named in ``SparqlStoreServiceConfig.auth_env`` (default ``SPARQL_AUTH``),
formatted as ``username/password``. Reads don't need auth.

Format conversion: not all SPARQL stores accept ``application/ld+json``
directly via the Graph Store endpoint. We parse JSON-LD client-side with
rdflib and serialize to N-Triples, which is universally supported.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
from typing import Any
from urllib.error import URLError
from urllib.request import Request, urlopen

import httpx

logger = logging.getLogger(__name__)

_CONNECT_TIMEOUT = 5
_UPLOAD_TIMEOUT = 120.0
_DEFAULT_AUTH_ENV = "SPARQL_AUTH"
# Canonical base URI for auto-derived monthly snapshot graphs. Anything
# under this stem is owned by open-pulse; user-provided ``named_graph``
# overrides are otherwise unconstrained.
DEFAULT_GRAPH_BASE_URI = "https://open-pulse.epfl.ch/graph"


# Characters SPARQL 1.1 forbids inside an ``<IRIREF>`` (grammar rule 139):
# ``<>"{}|^`\`` plus anything <= U+0020. We also refuse all other
# whitespace / control characters. Rejecting them keeps a graph name from
# closing the ``<...>`` early and smuggling extra update operations.
_IRI_FORBIDDEN_CHARS = frozenset('<>"{}|^`\\')


def _validate_graph_iri(graph: str, caller: str) -> str:
    """Return ``graph`` if it is safe to embed as ``<graph>`` in an update."""
    if not graph or not isinstance(graph, str):
        raise ValueError(f"{caller}: source_graph is required")
    bad = sorted(
        {
            ch
            for ch in graph
            if ch in _IRI_FORBIDDEN_CHARS or ch.isspace() or ord(ch) <= 0x20
        }
    )
    if bad:
        raise ValueError(
            f"{caller}: graph IRI {graph!r} contains characters that are not "
            f"allowed in a SPARQL IRI reference: {bad!r}"
        )
    return graph


def derive_monthly_graph_uri(
    runtime: str,
    *,
    base_uri: str = DEFAULT_GRAPH_BASE_URI,
    now: dt.datetime | None = None,
) -> str:
    """Build the canonical named-graph URI for a monthly snapshot.

    The URI shape is ``{base_uri}/{YYYY-MM}/{runtime}`` — the date segment
    is an ISO 8601 year-month so snapshots sort lexically and are stable
    across centuries. Same month + same runtime → same URI, so multiple
    runs accumulate idempotently into one graph (entity URIs are global,
    so re-running over the same data is a set-merge no-op).

    Examples:
        derive_monthly_graph_uri("hybrid") →
            "https://open-pulse.epfl.ch/graph/2026-05/hybrid"
        derive_monthly_graph_uri("llm-inference") →
            "https://open-pulse.epfl.ch/graph/2026-05/llm-inference"

    ``now`` is injectable so tests can pin the month deterministically.
    """
    runtime_slug = (runtime or "").strip()
    if not runtime_slug:
        raise ValueError(
            "derive_monthly_graph_uri: runtime is required (e.g. 'hybrid')."
        )
    base = base_uri.rstrip("/")
    now = now or dt.datetime.now(dt.timezone.utc)
    return f"{base}/{now.strftime('%Y-%m')}/{runtime_slug}"


# Runtimes whose monthly snapshot we treat as the canonical "current
# view" — auto-publishing them to the default graph after a run. Anything
# else (rule_based, llm, llm-inference, …) stays in its named graph
# unless the quest explicitly opts in via ``publish_to_default: true``.
DEFAULT_RUNTIME_PUBLISHES_TO_DEFAULT = {"hybrid"}


class SparqlStoreService:
    """SPARQL-store HTTP client (technology-agnostic)."""

    def __init__(
        self,
        endpoint: str,
        auth_env: str = _DEFAULT_AUTH_ENV,
    ) -> None:
        self.endpoint = endpoint.rstrip("/")
        self.auth_env = auth_env
        self._client: httpx.Client | None = None
        self._closed = False

    # -- Auth --------------------------------------------------------------

    def _resolved_auth(self) -> tuple[str, str] | None:
        """Return ``(user, password)`` if env is set; ``None`` otherwise.

        Reads are public on the proxy, so unset auth is non-fatal — only
        :meth:`upload` raises when credentials are missing.
        """
        raw = os.environ.get(self.auth_env, "")
        if not raw or "/" not in raw:
            return None
        user, password = raw.split("/", 1)
        return user, password

    def _get_client(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(timeout=_UPLOAD_TIMEOUT)
        return self._client

    # -- Upload ------------------------------------------------------------

    def upload(
        self,
        jsonld_payload: dict[str, Any],
        *,
        named_graph: str | None = None,
    ) -> int:
        """Upload a JSON-LD payload to the SPARQL store.

        ``jsonld_payload`` may be either a top-level JSON-LD object/list or
        the wrapped gimie response (``{"output": [...], ...}``); we pull
        ``output`` out automatically when present.

        ``named_graph`` selects the target graph URI. When ``None`` the
        triples land in the default graph (``?default``).

        Returns the number of triples uploaded.
        """
        triples_payload = _normalize_jsonld(jsonld_payload)
        return self.post_ntriples(
            _jsonld_to_ntriples(triples_payload), named_graph=named_graph
        )

    def post_ntriples(self, nt_bytes: bytes, *, named_graph: str | None = None) -> int:
        """POST an N-Triples document to the Graph Store endpoint.

        Additive: the triples are merged into ``named_graph`` (or the
        default graph when ``None``). Returns the number of triples sent.
        """
        triple_count = nt_bytes.count(b"\n")
        if triple_count == 0:
            logger.info("sparql_store upload: 0 triples to upload, skipping")
            return 0

        auth = self._write_auth("writes")
        url = f"{self.endpoint}/store"
        params = {"graph": named_graph} if named_graph else {"default": ""}
        headers = {"Content-Type": "application/n-triples"}

        resp = self._get_client().post(
            url,
            params=params,
            content=nt_bytes,
            headers=headers,
            auth=httpx.BasicAuth(*auth),
        )
        if resp.status_code not in (200, 201, 204):
            raise RuntimeError(
                f"sparql_store upload: HTTP {resp.status_code} on {url} — "
                f"{resp.text[:200]}"
            )
        logger.info(
            "sparql_store upload: posted %d triples to %s%s",
            triple_count,
            url,
            f" (graph={named_graph})" if named_graph else " (default)",
        )
        return triple_count

    def update(self, update: str) -> None:
        """Run a SPARQL 1.1 Update request against ``<endpoint>/update``.

        The caller builds ``update`` from trusted parts only (IRIs passed
        through :func:`open_pulse.services.crawl_rdf.iri`); this method
        does not inspect it.
        """
        if not update.strip():
            return
        auth = self._write_auth("updates")
        url = f"{self.endpoint}/update"
        resp = self._get_client().post(
            url,
            content=update.encode("utf-8"),
            headers={"Content-Type": "application/sparql-update"},
            auth=httpx.BasicAuth(*auth),
        )
        if resp.status_code not in (200, 201, 204):
            raise RuntimeError(
                f"sparql_store update: HTTP {resp.status_code} on {url} — "
                f"{resp.text[:200]}"
            )

    def replace_graph(self, ntriples: bytes, graph: str) -> int:
        """Replace the whole of ``graph`` with ``ntriples``.

        Graph Store HTTP ``PUT <endpoint>/store?graph=<graph>``: whatever
        the graph held before is dropped, so writing the same graph twice
        leaves the second write only. :meth:`upload` ``POST``s, which adds.

        Returns the number of triples written.
        """
        target = _validate_graph_iri(graph, "replace_graph")
        auth = self._write_auth("writes")
        url = f"{self.endpoint}/store"
        resp = self._get_client().put(
            url,
            params={"graph": target},
            content=ntriples,
            headers={"Content-Type": "application/n-triples"},
            auth=httpx.BasicAuth(*auth),
        )
        if resp.status_code not in (200, 201, 204):
            raise RuntimeError(
                f"sparql_store replace_graph: HTTP {resp.status_code} on {url} — "
                f"{resp.text[:200]}"
            )
        count = ntriples.count(b"\n")
        logger.info(
            "sparql_store replace_graph: wrote %d triples to <%s>", count, target
        )
        return count

    def _write_auth(self, what: str) -> tuple[str, str]:
        auth = self._resolved_auth()
        if auth is None:
            raise RuntimeError(
                f"{self.auth_env} is not set or malformed; expected "
                f"'username/password' for SPARQL {what}."
            )
        return auth

    # -- Snapshot publishing ----------------------------------------------

    def add_to_default(self, source_graph: str) -> None:
        """Additively merge ``source_graph`` into the default graph.

        Uses SPARQL 1.1 Update's ``ADD <iri> TO DEFAULT``: every triple in
        ``source_graph`` is inserted into the default graph and **nothing
        already there is removed**. ``source_graph`` itself is left
        untouched. The operation is idempotent (re-adding the same triples
        is a no-op).

        This deliberately is *not* ``COPY``: ``COPY <iri> TO DEFAULT``
        first drops the whole default graph, so publishing one run's
        (possibly partial) monthly graph would wipe everything any other
        run, runtime or month had ever put there.

        Trade-off: triples that disappeared upstream are not retracted
        from the default graph by a later publish. The per-month named
        graphs remain the exact snapshots; the default graph is the
        accumulated union.

        Raises ``ValueError`` if ``source_graph`` is empty or is not safe
        to embed in an ``<...>`` IRI reference.
        """
        graph = _validate_graph_iri(source_graph, "add_to_default")
        auth = self._resolved_auth()
        if auth is None:
            raise RuntimeError(
                f"{self.auth_env} is not set or malformed; expected "
                "'username/password' for SPARQL updates."
            )

        url = f"{self.endpoint}/update"
        update = f"ADD <{graph}> TO DEFAULT"
        resp = self._get_client().post(
            url,
            content=update.encode("utf-8"),
            headers={"Content-Type": "application/sparql-update"},
            auth=httpx.BasicAuth(*auth),
        )
        if resp.status_code not in (200, 201, 204):
            raise RuntimeError(
                f"sparql_store add_to_default: HTTP {resp.status_code} on {url} — "
                f"{resp.text[:200]}"
            )
        logger.info("sparql_store add_to_default: <%s> added to DEFAULT", graph)

    def copy_to_default(self, source_graph: str) -> None:
        """Deprecated alias of :meth:`add_to_default`.

        Kept so external callers don't break. Despite the name it no
        longer issues a destructive SPARQL ``COPY`` — it is additive.
        """
        self.add_to_default(source_graph)

    # -- Health probe ------------------------------------------------------

    def check_sparql(self) -> tuple[bool, str]:
        """Probe ``GET <endpoint>/`` (public). Returns ``(reachable, detail)``."""
        try:
            req = Request(self.endpoint + "/", method="GET")
            with urlopen(req, timeout=_CONNECT_TIMEOUT) as resp:  # noqa: S310
                return True, f"HTTP {resp.status}"
        except URLError as exc:
            return False, str(getattr(exc, "reason", exc))
        except Exception as exc:  # noqa: BLE001
            return False, str(exc)

    # -- Lifecycle ---------------------------------------------------------

    def close(self) -> None:
        """Release the httpx client."""
        if self._client is not None:
            try:
                self._client.close()
            except Exception:  # noqa: BLE001
                pass
            self._client = None
        self._closed = True


# -- JSON-LD helpers ----------------------------------------------------------


def _normalize_jsonld(payload: Any) -> Any:
    """Unwrap a metadata_extractor envelope into something rdflib can parse.

    Handles three input shapes (in priority order):

    1. **v2 framed** — ``{"output": {"@context": ..., "@graph": [...]}, ...}``:
       return the inner ``output`` object directly.
    2. **v1 expanded** — ``{"output": [<entity>, ...], ...}``: wrap the list
       under ``@graph`` so rdflib treats it as a single graph.
    3. **already-JSON-LD** — anything else: pass through unchanged.
    """
    if isinstance(payload, dict):
        output = payload.get("output")
        if isinstance(output, dict) and ("@graph" in output or "@context" in output):
            return output
        if isinstance(output, list):
            return {"@graph": output}
    return payload


def _jsonld_to_ntriples(payload: Any) -> bytes:
    """Parse a JSON-LD object with rdflib and serialize as N-Triples bytes."""
    from rdflib import Graph  # local import — keeps test imports fast

    g = Graph()
    g.parse(format="json-ld", data=json.dumps(payload))
    return g.serialize(format="nt", encoding="utf-8")
