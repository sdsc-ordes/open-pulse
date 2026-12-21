"""Pydantic configuration models for the quest pipeline."""

from __future__ import annotations

import logging
import warnings
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from open_pulse.services.config import ServicesConfig

logger = logging.getLogger(__name__)


DEFAULT_MAX_FAILURE_RATIO = 0.05
"""Default share of a step's items that may fail before the step fails.

Not ``0``: real crawls routinely contain a few entities that can never be
extracted (deleted / private / renamed repos), and a strict default would
fail every such quest forever — hiding the downstream steps' data too.
Not large either: above 5% the output is not "complete with a few known
gaps" any more. Set ``max_failure_ratio: 0`` on a step for strict runs.
"""


class RetryConfig(BaseModel):
    """Retry behaviour applied to each pipeline step."""

    max_attempts: int = 3
    backoff_seconds: float = 5.0


class LoggingConfig(BaseModel):
    """Logging settings for a quest run."""

    level: str = "INFO"
    file: str | None = None


class StepConfig(BaseModel):
    """Base config shared by all pipeline steps."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    params: dict[str, Any] = Field(default_factory=dict)


class CrawlerStepConfig(StepConfig):
    """Crawler step configuration.

    Mirrors the ``CrawlRequest`` body of the Open Pulse Crawler API. These
    fields are sent verbatim as the POST body to ``/api/v1/crawl`` (or
    ``/api/v1/crawl/graphql`` when ``use_graphql`` is true); only the
    trailing local-IO fields (``output_dir``, ``output_filename``) and the
    polling controls are read by the pipeline step itself.
    """

    seeds: list[str] = Field(default_factory=list)
    max_rounds: int = Field(default=2, ge=1, le=10)
    crawl_dependencies: bool = False
    crawl_dependents: bool = False
    min_stars: int = Field(default=0, ge=0)
    max_dependents: int | None = None
    max_contributors: int | None = None
    """Skip contributor expansion for repos with more than N contributors.
    The repo node stays in the graph; only its contributor users are not
    queued. Useful for avoiding mega-projects (Linux, k8s, …)."""
    # PR-8 opt-in flags — added to the crawler in
    # https://github.com/sdsc-ordes/open-pulse-crawler/pull/8. Default
    # False so existing quests don't trigger the (much heavier) issue
    # + PR scans by accident.
    crawl_issues: bool = False
    """Fetch issue authors and conversation commenters per repo (one
    GitHub API page per ``issue_max`` issues)."""
    crawl_prs: bool = False
    """Fetch PR authors, conversation commenters, and reviewers per repo
    (one GitHub API page per ``pr_max`` PRs)."""
    issue_max: int = Field(default=100, ge=1)
    pr_max: int = Field(default=100, ge=1)
    batch_size: int | None = None
    # GraphQL is the canonical endpoint per project convention — one
    # multi-resource query replaces N REST round-trips, so the GitHub
    # rate-limit cost is much lower for the same payload. Override to
    # False to fall back to the legacy REST endpoint at
    # ``/api/v1/crawl`` (e.g. to bisect a suspected GraphQL regression).
    use_graphql: bool = True
    output_dir: str = ".quest-artifacts/crawler-json"
    output_filename: str = "crawler-graph.json"
    poll_interval_seconds: float = 5.0
    timeout_seconds: float | None = 3600.0
    """Client-side polling deadline in seconds. Set to ``null`` or ``0`` to
    wait indefinitely — useful for heavy multi-hop crawls where the
    runtime can't be predicted. The crawler keeps running regardless of
    this value; only the open-pulse polling loop is affected."""


class FrontierExtendStepConfig(StepConfig):
    """Frontier-extend step configuration.

    Reads ``input_dir/input_filename`` (the canonical crawler graph),
    computes the set of repos referenced as dependents but never explored,
    re-seeds the crawler with those, and merges the result back over the
    same path. Off by default — enable only when extending an existing
    graph is the goal of the quest.
    """

    enabled: bool = False
    input_dir: str = ".quest-artifacts/crawler-json"
    input_filename: str = "crawler-graph.json"
    output_dir: str | None = None  # None → write back to input_dir
    output_filename: str | None = None  # None → write back to input_filename
    max_rounds: int = Field(default=1, ge=1, le=10)
    crawl_dependencies: bool = False
    crawl_dependents: bool = True
    min_stars: int = Field(default=0, ge=0)
    max_dependents: int | None = None
    max_contributors: int | None = None
    crawl_issues: bool = False
    crawl_prs: bool = False
    issue_max: int = Field(default=100, ge=1)
    pr_max: int = Field(default=100, ge=1)
    batch_size: int | None = None
    max_frontier_seeds: int | None = None
    """Hard cap on how many frontier nodes to send as seeds. ``None`` means
    no cap. Useful when the frontier is huge and a smaller probe is
    desired."""
    # Matches ``CrawlerStepConfig.use_graphql`` so a frontier extension
    # uses the same endpoint convention as the parent crawl.
    use_graphql: bool = True
    poll_interval_seconds: float = 5.0
    timeout_seconds: float | None = 3600.0
    """Client-side polling deadline. ``null`` / ``0`` waits indefinitely."""


class CrawlGraphUploadStepConfig(StepConfig):
    """Crawl graph upload step configuration.

    Loads the crawler graph into one accumulating named graph in the SPARQL
    store (see :mod:`open_pulse.services.crawl_rdf`).
    """

    input_dir: str = ".quest-artifacts/crawler-json"
    input_filename: str = "crawler-graph.json"
    graph: str = "urn:pulse:graph:crawl"
    """Target named graph. Keep the default: the Hub, the CHAOSS metrics and
    the GrimoireLab projects builder all read this graph."""


class MetadataExtractorStepConfig(StepConfig):
    """Metadata extractor step configuration.

    The step reads the crawler graph, iterates each repo, asks the
    git-metadata-extractor for a JSON-LD payload, and writes one file
    per repo into ``output_dir``.

    ``mode`` selects the GME endpoint:
    - ``"v2"`` (default): async ``POST /v2/extract`` + poll. Honors
      ``v2_agent_runtime`` (``"rule_based"`` skips the LLM/RCP_TOKEN).
    - ``"v1_gimie"``: legacy synchronous ``GET /v1/repository/gimie/json-ld``.
    """

    input_dir: str = ".quest-artifacts/crawler-json"
    input_filename: str = "crawler-graph.json"
    output_dir: str = ".quest-artifacts/metadata-json"
    force_refresh: bool = False
    skip_existing: bool = True
    max_repos: int | None = None
    mode: str = "v2"
    v2_agent_runtime: str = "rule_based"
    v2_poll_interval_seconds: float = 2.0
    v2_timeout_seconds: float | None = 600.0
    """Per-repo extraction deadline (client-side). ``null`` / ``0`` waits
    indefinitely — handy when the LLM-heavy runtimes (``hybrid``, ``llm``)
    can sit on a single repo for several minutes."""
    max_workers: int = 6
    """Concurrent ``v2_extract`` submits the step runs at once. Matches the
    GME's ``V2_MAX_CONCURRENT_AGENTS`` default; raise/lower in the quest
    YAML when you've tuned the server. Set to ``1`` to revert to the old
    fully-sequential behaviour."""
    include_internal_fields: bool = False
    """Keep GME-internal fields (now under ``gme-internal:`` namespace) in
    the response. When True, properties like ``gme-internal:bio``,
    ``gme-internal:location``, ``gme-internal:keywords`` survive into the
    JSON-LD output and therefore into the RDF triples uploaded to SPARQL.
    Default False for ontology compliance."""
    extract_users: bool = False
    """Also extract the crawler-discovered GitHub *users* (not just repos).
    The GME v2 ``/extract`` auto-detects entity type from the URL, so users
    get the same rich person profile (bio / affiliations / ``gme-internal:*``
    account fields) instead of only the lightweight contributor nodes that
    come along with a repo extraction. Default False."""
    extract_orgs: bool = False
    """Also extract the crawler-discovered GitHub *organizations* (not just
    repos). Same mechanism as ``extract_users`` — the GME auto-detects the
    org type and emits a full org profile. Default False."""
    stream_to_sparql: bool = False
    """Publish each successful extraction to the SPARQL store immediately,
    instead of waiting for a downstream ``sparql_upload`` step. Triples
    land in Oxigraph progressively so long runs become useful before they
    finish. SPARQL Graph Store semantics are idempotent — a later
    ``sparql_upload`` over the same files is a safe no-op or retry."""
    stream_named_graph: str | None = None
    """Target named graph URI for the streamed uploads. When ``None`` the
    triples land in the default graph (same shape as ``sparql_upload``)."""
    auto_named_graph: bool = False
    """Derive the target named-graph URI from the current month and
    ``v2_agent_runtime``: ``{base}/{YYYY-MM}/{runtime}`` (ISO 8601
    year-month). Multiple runs in the same month accumulate into one
    graph idempotently. Ignored when ``stream_named_graph`` is set
    explicitly (literal URI wins over derivation)."""
    publish_to_default: bool | None = None
    """At the end of the step, merge the named graph into the default
    graph with SPARQL ``ADD`` (additive — existing default-graph triples
    are kept). Skipped when any entity failed to extract or upload.
    ``None`` (default) means the step picks based on
    ``v2_agent_runtime`` — ``hybrid`` publishes, anything else doesn't.
    ``True`` / ``False`` is an explicit override."""
    max_failure_ratio: float = Field(default=DEFAULT_MAX_FAILURE_RATIO, ge=0.0, le=1.0)
    """Share of the in-scope entities that may be left failed (extraction
    error, or — with ``stream_to_sparql`` — a failed SPARQL push) before
    the step itself fails and is *not* checkpointed. ``0`` is strict (any
    failure fails the step), ``1`` never fails on item errors. The
    denominator is every entity in scope, including ones skipped because
    an earlier run already produced them. Failed items are always listed
    in ``<output_dir>.metadata_extractor.failed.json``."""


class SparqlUploadStepConfig(StepConfig):
    """SPARQL upload step configuration.

    Reads JSON-LD files written by the metadata_extractor step (one file
    per repo) and POSTs each to the SPARQL store's Graph Store endpoint.
    """

    input_dir: str = ".quest-artifacts/metadata-json"
    named_graph: str | None = None
    """Literal target named graph URI. Highest precedence — overrides
    ``auto_named_graph`` if both are set."""
    auto_named_graph: bool = False
    """Derive the target named-graph URI from the current month and
    ``runtime``: ``{base}/{YYYY-MM}/{runtime}``. Requires ``runtime``
    to be set (the step doesn't read JSON-LD payloads to guess what
    extractor produced them)."""
    runtime: str | None = None
    """Token used by ``auto_named_graph`` to build the URI (e.g.
    ``"hybrid"``, ``"rule_based"``, ``"llm-inference"``). Ignored when
    ``named_graph`` is set."""
    publish_to_default: bool | None = None
    """After upload, merge the named graph into the default graph with
    SPARQL ``ADD`` (additive — existing default-graph triples are kept).
    Skipped when any file failed to upload. ``None`` means "auto" —
    publishes when ``runtime`` is ``hybrid``; explicit ``True`` /
    ``False`` overrides."""
    max_failure_ratio: float = Field(default=DEFAULT_MAX_FAILURE_RATIO, ge=0.0, le=1.0)
    """Share of the files in ``input_dir`` that may fail to upload before
    the step itself fails and is *not* checkpointed. ``0`` is strict,
    ``1`` never fails on item errors. Failed files are always listed in
    ``<input_dir>.sparql_upload.failed.json``; a retry attempt or a
    ``--resume`` run re-uploads only those (plus files changed since)."""


class CitationCountsStepConfig(StepConfig):
    """``citation_counts`` step configuration.

    Counts, with OpenAlex, the works citing the papers that describe each
    repository (``pulse:describedBy``), and writes the counts to one graph
    per day under ``graph_base``. Off by default: it calls an external,
    metered API. ``quest run-step citation_counts`` runs it on its own,
    whatever ``enabled`` says, which is how to refresh the counts without
    re-extracting anything.
    """

    enabled: bool = False
    source_graph: str | None = "urn:pulse:graph:canonical"
    """Graph the ``pulse:describedBy`` links are read from. ``None`` reads
    the store's default graph."""
    graph_base: str = "https://open-pulse.epfl.ch/graph/citations"
    """Counts go to ``{graph_base}/{YYYY-MM-DD}`` (UTC). A second run on
    the same day replaces that day's graph; earlier days stay as history."""
    output_dir: str = ".quest-artifacts/citation-counts"
    """Where each day's counts are also kept as JSON, so a retry or a
    ``--resume`` only re-counts the repositories that failed."""
    timeout_seconds: float = Field(default=30.0, gt=0)
    """Per-request timeout. The OpenAlex endpoint, key and contact address
    are set under ``quest.services.openalex``."""
    max_failure_ratio: float = Field(default=DEFAULT_MAX_FAILURE_RATIO, ge=0.0, le=1.0)
    """Share of the repositories whose count may fail (OpenAlex errors)
    before the step fails. A paper OpenAlex does not know is not a
    failure: the repository just gets no count."""


class ApplyGrimoireProjectsStepConfig(StepConfig):
    """``apply_grimoire_projects`` step configuration.

    Builds an owner-grouped ``projects.json`` from the crawl graph and
    posts it to the GrimoireLab applier sidecar. Off by default so
    existing quests don't suddenly start writing to GrimoireLab.
    """

    enabled: bool = False
    include_unexplored: bool = False
    """Include resources the crawl discovered but didn't actually visit."""
    min_repos_per_owner: int = 1
    """Drop owners with fewer than this many repos. Default 1 keeps all."""
    title_prefix: str = ""
    """Prepended to each group's display title; useful for tagging the
    cohort (e.g. ``"c4dt: "``) when running multiple imports side-by-side."""
    applier_url: str = "http://projects-applier:8000"
    """Base URL of the projects-applier sidecar. The compose-network DNS
    is the right default; override for a remote GrimoireLab."""
    applier_auth_env: str = "APPLIER_AUTH"


class ArchiveOutputsStepConfig(StepConfig):
    """``archive_outputs`` step configuration.

    Zips a directory (by default ``metadata_extractor.output_dir``) into
    a single ``.zip`` under ``archive_dir``, verifies the zip's CRC and
    file count, then optionally deletes the source. Off by default so
    existing quests don't suddenly start consuming their own outputs.

    The default ``archive_dir`` lives under ``data/hub/archives/`` so
    the hub can list + serve the resulting zips directly from its
    ``/data/hub`` bind mount, without docker-exec.
    """

    enabled: bool = False
    input_dir: str = ".quest-artifacts/metadata-json"
    """Directory to archive. Match ``metadata_extractor.output_dir`` for
    the canonical "package up this quest's JSON-LD" flow."""
    archive_dir: str = "data/hub/archives"
    """Where the resulting ``.zip`` is written. Defaults under
    ``data/hub/`` because that path is mounted into the hub container at
    ``/data/hub/`` — the Quests page reads from there."""
    archive_name: str | None = None
    """Override the zip filename (without ``.zip``). When ``None``,
    derived from the input dir name plus a ``YYYYMMDDHHMMSS`` UTC
    timestamp, e.g. ``metadata-json-foo-20260523074200.zip``."""
    delete_source: bool = True
    """Drop the source directory once the zip is written and verified.
    The whole point of the step — set to ``False`` only for a "copy
    out" pattern where you also want the source kept."""


class StepsConfig(BaseModel):
    """Ordered collection of all pipeline step configs."""

    @model_validator(mode="before")
    @classmethod
    def _rename_neo4j_upload(cls, data: Any) -> Any:
        """Accept the old ``neo4j_upload`` block as ``crawl_graph_upload``.

        The crawl graph replaced Neo4j; quest files written before keep
        working, with a warning, as long as they do not set both blocks.
        """
        if isinstance(data, dict) and "neo4j_upload" in data:
            data = dict(data)
            old = data.pop("neo4j_upload")
            if "crawl_graph_upload" in data:
                raise ValueError(
                    "steps.neo4j_upload was renamed to steps.crawl_graph_upload; "
                    "set only crawl_graph_upload."
                )
            warnings.warn(
                "steps.neo4j_upload is deprecated: the crawler graph now loads "
                "into the SPARQL store. Rename the block to crawl_graph_upload.",
                DeprecationWarning,
                stacklevel=2,
            )
            logger.warning(
                "quest config: steps.neo4j_upload is deprecated; "
                "read as steps.crawl_graph_upload"
            )
            data["crawl_graph_upload"] = old
        return data

    crawler: CrawlerStepConfig = Field(default_factory=CrawlerStepConfig)
    frontier_extend: FrontierExtendStepConfig = Field(
        default_factory=FrontierExtendStepConfig,
    )
    crawl_graph_upload: CrawlGraphUploadStepConfig = Field(
        default_factory=CrawlGraphUploadStepConfig,
    )
    metadata_extractor: MetadataExtractorStepConfig = Field(
        default_factory=MetadataExtractorStepConfig,
    )
    sparql_upload: SparqlUploadStepConfig = Field(
        default_factory=SparqlUploadStepConfig,
    )
    citation_counts: CitationCountsStepConfig = Field(
        default_factory=CitationCountsStepConfig,
    )
    apply_grimoire_projects: ApplyGrimoireProjectsStepConfig = Field(
        default_factory=ApplyGrimoireProjectsStepConfig,
    )
    archive_outputs: ArchiveOutputsStepConfig = Field(
        default_factory=ArchiveOutputsStepConfig,
    )


class QuestConfig(BaseModel):
    """Top-level quest configuration."""

    name: str = "default-quest"
    description: str | None = None
    """Free-form human-readable summary. Optional; surfaced by the hub
    Pipeline page next to the quest's name."""
    retry: RetryConfig = Field(default_factory=RetryConfig)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)
    services: ServicesConfig = Field(default_factory=ServicesConfig)
    steps: StepsConfig = Field(default_factory=StepsConfig)


class QuestFileConfig(BaseModel):
    """Root model matching the on-disk YAML structure (``quest:`` key)."""

    quest: QuestConfig = Field(default_factory=QuestConfig)
