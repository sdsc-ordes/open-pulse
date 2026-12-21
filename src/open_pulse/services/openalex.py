"""OpenAlex client for counting the citations of a software's papers.

Used by the ``citation_counts`` quest step. Two calls do the work:

- :meth:`OpenAlexClient.resolve_dois` maps DOIs to OpenAlex works
  (``/works?filter=doi:a|b|…``, batched).
- :meth:`OpenAlexClient.count_citing` counts the works citing *any* of a set
  of works (``/works?filter=cites:W1|W2&group_by=publication_year``). One
  query over all of a software's papers (preprint, journal version, …)
  counts a work citing several of them once, which adding up each paper's
  ``cited_by_count`` would not. ``meta.count`` is the total and the groups
  are the yearly series, so one request gives both.

OpenAlex meters its API: without a key, requests share a small free daily
budget per IP address. Set ``OPENALEX_API_KEY`` (the env var name is
configurable under ``quest.services.openalex``) to use a key's own budget.
``OPENALEX_MAILTO`` is sent as ``mailto`` when set.
"""

from __future__ import annotations

import logging
import os
import time
import urllib.parse
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

import httpx

from open_pulse.services.config import (
    DEFAULT_OPENALEX_API_KEY_ENV,
    DEFAULT_OPENALEX_ENDPOINT,
    DEFAULT_OPENALEX_MAILTO_ENV,
)

logger = logging.getLogger(__name__)

OPENALEX_SOURCE_IRI = "https://openalex.org/"
"""``dct:source`` of a count made with OpenAlex."""

# OpenAlex accepts up to 100 OR-ed values in one filter; stay well below.
_MAX_OR_VALUES = 50
# Characters that split OpenAlex filter values: "," joins filters (AND),
# "|" joins values (OR). A DOI holding one is looked up on its own.
_FILTER_SEPARATORS = (",", "|")
_RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})


class OpenAlexError(RuntimeError):
    """OpenAlex did not answer usably, after retries."""


@dataclass(frozen=True, slots=True)
class Work:
    """One OpenAlex work: its short id (``W…``), DOI and title."""

    id: str
    doi: str | None = None
    title: str | None = None


@dataclass(frozen=True, slots=True)
class CitationTally:
    """Distinct works citing a set of works: in total and per publication year."""

    total: int
    by_year: dict[int, int] = field(default_factory=dict)


def doi_of(iri: str) -> str | None:
    """The bare, lower-case DOI an IRI names, or ``None``.

    ``https://doi.org/10.x/y`` gives ``10.x/y``. An arXiv abstract page
    (``https://arxiv.org/abs/2101.00001v2``) gives arXiv's DataCite DOI
    ``10.48550/arxiv.2101.00001``, without the version: OpenAlex indexes
    arXiv preprints under it.
    """
    value = (iri or "").strip()
    lowered = value.lower()
    for prefix in ("https://doi.org/", "http://doi.org/", "https://dx.doi.org/"):
        if lowered.startswith(prefix):
            doi = urllib.parse.unquote(value[len(prefix) :]).strip().lower()
            return doi if doi.startswith("10.") else None
    for prefix in ("https://arxiv.org/abs/", "http://arxiv.org/abs/"):
        if lowered.startswith(prefix):
            arxiv_id = value[len(prefix) :].strip().strip("/")
            base = arxiv_id.rsplit("v", 1)[0] if _has_version(arxiv_id) else arxiv_id
            return f"10.48550/arxiv.{base.lower()}" if base else None
    return None


def _has_version(arxiv_id: str) -> bool:
    head, sep, tail = arxiv_id.rpartition("v")
    return bool(sep and head and tail.isdigit())


def short_id(work_id: str) -> str:
    """``https://openalex.org/W123`` → ``W123``."""
    return work_id.rstrip("/").rsplit("/", 1)[-1]


class OpenAlexClient:
    """Small, retrying OpenAlex HTTP client."""

    def __init__(
        self,
        *,
        endpoint: str = DEFAULT_OPENALEX_ENDPOINT,
        api_key: str | None = None,
        mailto: str | None = None,
        timeout: float = 30.0,
        max_attempts: int = 4,
        backoff_seconds: float = 2.0,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.endpoint = endpoint.rstrip("/")
        self._auth_params: dict[str, str] = {}
        if api_key:
            self._auth_params["api_key"] = api_key
        if mailto:
            self._auth_params["mailto"] = mailto
        self._max_attempts = max(1, max_attempts)
        self._backoff = backoff_seconds
        self._sleep = sleep
        self._client = httpx.Client(timeout=timeout, transport=transport)
        self.requests_made = 0
        self.cost_usd = 0.0

    # -- HTTP -------------------------------------------------------------

    def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        url = f"{self.endpoint}/{path.lstrip('/')}"
        query = {**(params or {}), **self._auth_params}
        last_error = "no attempt made"
        for attempt in range(1, self._max_attempts + 1):
            try:
                resp = self._client.get(url, params=query)
            except httpx.TransportError as exc:
                last_error = f"{type(exc).__name__}: {exc}"
            else:
                self.requests_made += 1
                if resp.status_code == 200:
                    try:
                        payload = resp.json()
                    except ValueError as exc:
                        raise OpenAlexError(f"{path}: invalid JSON ({exc})") from exc
                    cost = (payload.get("meta") or {}).get("cost_usd")
                    if isinstance(cost, (int, float)):
                        self.cost_usd += float(cost)
                    return payload
                if resp.status_code == 404:
                    return {}
                last_error = f"HTTP {resp.status_code}: {resp.text[:200]}"
                if resp.status_code not in _RETRY_STATUSES:
                    break
                if attempt < self._max_attempts:
                    self._sleep(self._retry_delay(resp, attempt))
                    continue
                break
            if attempt < self._max_attempts:
                self._sleep(self._backoff * 2 ** (attempt - 1))
        raise OpenAlexError(f"{path}: {last_error}")

    def _retry_delay(self, resp: httpx.Response, attempt: int) -> float:
        retry_after = resp.headers.get("Retry-After", "")
        try:
            return min(max(float(retry_after), 0.0), 60.0)
        except ValueError:
            return self._backoff * 2 ** (attempt - 1)

    # -- Queries ------------------------------------------------------------

    def resolve_dois(self, dois: Iterable[str]) -> dict[str, Work]:
        """The OpenAlex work for each DOI OpenAlex knows, keyed by lower-case DOI.

        A DOI OpenAlex does not know is simply absent. Raises
        :class:`OpenAlexError` when a request fails after retries.
        """
        wanted = sorted({d.strip().lower() for d in dois if d and d.strip()})
        found: dict[str, Work] = {}
        batchable = [d for d in wanted if not any(s in d for s in _FILTER_SEPARATORS)]
        for start in range(0, len(batchable), _MAX_OR_VALUES):
            batch = batchable[start : start + _MAX_OR_VALUES]
            payload = self._get(
                "works",
                {
                    "filter": "doi:" + "|".join(batch),
                    "select": "id,doi,display_name",
                    "per_page": str(len(batch)),
                },
            )
            for row in payload.get("results") or []:
                work = _work(row)
                if work and work.doi in batch:
                    found[work.doi] = work
        for doi in (d for d in wanted if d not in batchable):
            row = self._get(
                "works/doi:" + urllib.parse.quote(doi, safe="/"),
                {"select": "id,doi,display_name"},
            )
            work = _work(row) if row else None
            if work:
                found[doi] = work
        return found

    def count_citing(self, work_ids: Sequence[str]) -> CitationTally:
        """Distinct works citing any of *work_ids*, in total and per year."""
        ids = sorted({short_id(w) for w in work_ids if w})
        if not ids:
            return CitationTally(total=0)
        if len(ids) > _MAX_OR_VALUES:
            raise OpenAlexError(
                f"count_citing: {len(ids)} works is more than one query allows"
            )
        payload = self._get(
            "works",
            {"filter": "cites:" + "|".join(ids), "group_by": "publication_year"},
        )
        meta = payload.get("meta") or {}
        total = meta.get("count")
        if not isinstance(total, int):
            raise OpenAlexError("count_citing: answer has no meta.count")
        by_year: dict[int, int] = {}
        for group in payload.get("group_by") or []:
            key = str(group.get("key", ""))
            count = group.get("count")
            if key.isdigit() and isinstance(count, int):
                by_year[int(key)] = count
        return CitationTally(total=total, by_year=by_year)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> OpenAlexClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


def _work(row: dict[str, Any]) -> Work | None:
    work_id = row.get("id")
    if not isinstance(work_id, str) or not work_id:
        return None
    doi = row.get("doi")
    doi = doi_of(doi) if isinstance(doi, str) else None
    title = row.get("display_name")
    return Work(
        id=short_id(work_id),
        doi=doi,
        title=title if isinstance(title, str) and title.strip() else None,
    )


class OpenAlexService:
    """Run-scoped OpenAlex settings; opens a client only when asked.

    Like the other services, it holds the *names* of the env vars, never
    their values: the key and the contact address are read when
    :meth:`client` is called.
    """

    def __init__(
        self,
        endpoint: str = DEFAULT_OPENALEX_ENDPOINT,
        api_key_env: str = DEFAULT_OPENALEX_API_KEY_ENV,
        mailto_env: str = DEFAULT_OPENALEX_MAILTO_ENV,
    ) -> None:
        self.endpoint = endpoint
        self.api_key_env = api_key_env
        self.mailto_env = mailto_env

    def client(self, *, timeout: float = 30.0) -> OpenAlexClient:
        return OpenAlexClient(
            endpoint=self.endpoint,
            api_key=os.environ.get(self.api_key_env, "") or None,
            mailto=os.environ.get(self.mailto_env, "") or None,
            timeout=timeout,
        )

    def close(self) -> None:
        """Nothing to close: each :meth:`client` is closed by its user."""
