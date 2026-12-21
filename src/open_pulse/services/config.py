"""Shared service configuration defaults and models.

The default endpoints adapt to where the CLI is running:

* When the marker env var ``OPEN_PULSE_RUNNING_IN_CLI_CONTAINER=1`` is set
  (the case inside the ``open-pulse-cli`` container), defaults point at the
  compose-network service names (``crawler``, ``sparql-proxy``,
  ``extractor``). Quests written for in-container execution can therefore
  omit the ``services:`` block entirely.

* Otherwise, defaults point at ``localhost`` with the host-published ports.
  This is the right value for ``open-pulse health`` invoked directly on
  the host.

A quest YAML always wins: any explicit ``services.<svc>.endpoint`` value in
the file overrides these defaults.
"""

from __future__ import annotations

import os

from pydantic import BaseModel, Field

_IN_CLI_CONTAINER = os.environ.get("OPEN_PULSE_RUNNING_IN_CLI_CONTAINER") == "1"


def _default(in_cli: str, host: str) -> str:
    return in_cli if _IN_CLI_CONTAINER else host


DEFAULT_SPARQL_ENDPOINT = _default("http://sparql-proxy:7878", "http://localhost:7878")
DEFAULT_SPARQL_AUTH_ENV = "SPARQL_AUTH"
# Optional read-only credential the sparql-proxy accepts on gated read paths
# (see ``SPARQL_READ_AUTH_PATHS`` in infra/.env.example). Read-side clients
# prefer it over the admin ``SPARQL_AUTH`` when it is set.
DEFAULT_SPARQL_READER_AUTH_ENV = "SPARQL_READER_AUTH"
DEFAULT_GRIMOIRELAB_DB = _default("mariadb:3306", "localhost:5432")
DEFAULT_CRAWLER_ENDPOINT = _default("http://crawler:8000", "http://localhost:8000")
DEFAULT_CRAWLER_API_TOKEN_ENV = "CRAWLER_API_TOKEN"
DEFAULT_METADATA_EXTRACTOR_ENDPOINT = _default(
    "http://git-metadata-extractor:1234", "http://localhost:1234"
)
DEFAULT_METADATA_EXTRACTOR_API_TOKEN_ENV = "EXTRACTOR_API_TOKEN"
# OpenAlex is a public API, not a stack service: same endpoint everywhere.
DEFAULT_OPENALEX_ENDPOINT = "https://api.openalex.org"
DEFAULT_OPENALEX_API_KEY_ENV = "OPENALEX_API_KEY"
DEFAULT_OPENALEX_MAILTO_ENV = "OPENALEX_MAILTO"


class SparqlStoreServiceConfig(BaseModel):
    """Connection settings for the SPARQL store (technology-agnostic).

    ``endpoint`` is the **base URL** of the store, not a path-suffixed query
    URL: the service appends ``/store?default`` for uploads and ``/query``
    for reads itself. Auth (Basic Auth credentials for write endpoints) is
    resolved at call time from the env var named in ``auth_env``, formatted
    as ``username/password``.
    """

    endpoint: str = DEFAULT_SPARQL_ENDPOINT
    auth_env: str = DEFAULT_SPARQL_AUTH_ENV


class CrawlerServiceConfig(BaseModel):
    """Connection settings for the Open Pulse Crawler API.

    The Bearer token itself is never serialized — only the *name* of the env
    var that holds it. Resolution happens at call time inside ``CrawlerService``.
    """

    endpoint: str = DEFAULT_CRAWLER_ENDPOINT
    api_token_env: str = DEFAULT_CRAWLER_API_TOKEN_ENV


class MetadataExtractorServiceConfig(BaseModel):
    """Connection settings for the git-metadata-extractor (gimie) service.

    The GME server reads its own credentials (``GITHUB_TOKEN``, optional
    ``RCP_TOKEN`` for LLM mode) from its environment. Newer versions of the
    server also gate every endpoint behind a Bearer token (``API_TOKEN`` on
    the server, sent as ``Authorization: Bearer …`` by clients). Set
    ``api_token_env`` to the env var holding the bearer; leave as the
    default to use ``EXTRACTOR_API_TOKEN``. If the env var is empty at call
    time the client omits the header (auth-free deploys keep working).
    """

    endpoint: str = DEFAULT_METADATA_EXTRACTOR_ENDPOINT
    api_token_env: str = DEFAULT_METADATA_EXTRACTOR_API_TOKEN_ENV


class OpenAlexServiceConfig(BaseModel):
    """Connection settings for OpenAlex (``citation_counts`` step).

    Both env vars are optional. Without a key, requests share OpenAlex's
    small free daily budget per IP address; a key gets its own budget. The
    contact address is sent as ``mailto``. Values are read at call time.
    """

    endpoint: str = DEFAULT_OPENALEX_ENDPOINT
    api_key_env: str = DEFAULT_OPENALEX_API_KEY_ENV
    mailto_env: str = DEFAULT_OPENALEX_MAILTO_ENV


class ServicesConfig(BaseModel):
    """Top-level service config block for quest runs."""

    sparql_store: SparqlStoreServiceConfig = Field(
        default_factory=SparqlStoreServiceConfig
    )
    crawler: CrawlerServiceConfig = Field(default_factory=CrawlerServiceConfig)
    metadata_extractor: MetadataExtractorServiceConfig = Field(
        default_factory=MetadataExtractorServiceConfig
    )
    openalex: OpenAlexServiceConfig = Field(default_factory=OpenAlexServiceConfig)
