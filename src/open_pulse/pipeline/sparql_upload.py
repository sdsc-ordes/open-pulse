"""SPARQL-store upload pipeline step.

Reads the per-repo JSON-LD files produced by the ``metadata_extractor`` step
and uploads each via :meth:`SparqlStoreService.upload`. Failures on individual
files are logged, counted and recorded in the failed-items artifact
``<input_dir>.sparql_upload.failed.json`` (a sibling of ``input_dir``). The
step tolerates them up to ``max_failure_ratio`` of the files; past that it
raises :class:`StepFailedError`, so the runner retries it and the
orchestrator does not checkpoint it as complete.

A fresh run uploads every file. A *retry* — a later attempt of the runner's
retry loop, or ``quest start --resume`` — uploads only the files the
artifact lists as failed plus any file written since, provided the artifact
was produced for the same target graph.

Named-graph selection (highest precedence first):
    1. ``named_graph`` — explicit literal URI from the quest YAML
    2. ``auto_named_graph: true`` + ``runtime`` — derives a monthly URI
       of the form ``{base}/{YYYY-MM}/{runtime}``
    3. Neither set — triples land in the default graph

When ``publish_to_default`` is true (or auto for the hybrid runtime),
the named graph is then merged into the default graph with SPARQL
``ADD <g> TO DEFAULT`` so clients that don't pick a specific GRAPH see
the data. The merge is additive (never ``COPY``, which would replace the
whole default graph) and only happens when *every* file uploaded — a run
with any failed file leaves the default graph untouched.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from open_pulse.services.sparql_store import (
    DEFAULT_RUNTIME_PUBLISHES_TO_DEFAULT,
    derive_monthly_graph_uri,
)

from ._common import (
    enforce_failure_tolerance,
    failed_items_path,
    read_failed_items,
    resolve_max_failure_ratio,
    services_from_context,
    write_failed_items,
)

logger = logging.getLogger(__name__)

STEP_NAME = "sparql_upload"


def _resolve_named_graph(
    step_cfg: dict[str, object], *, runtime_fallback: str | None = None
) -> tuple[str | None, str | None]:
    """Return ``(named_graph_uri, runtime)`` from the step config.

    Resolution order: explicit ``named_graph`` literal wins; otherwise
    if ``auto_named_graph`` is true, derive from ``runtime`` (or the
    caller-supplied fallback for steps where runtime is implicit, like
    ``metadata_extractor``'s ``v2_agent_runtime``). When neither
    triggers, returns ``(None, runtime)``.
    """
    explicit = step_cfg.get("named_graph") or step_cfg.get("stream_named_graph")
    runtime = step_cfg.get("runtime") or runtime_fallback
    if explicit:
        return str(explicit), str(runtime) if runtime else None
    if bool(step_cfg.get("auto_named_graph", False)):
        if not runtime:
            raise ValueError(
                "auto_named_graph requires a runtime (set ``runtime`` on the step "
                "config, or rely on the step's runtime field)."
            )
        return derive_monthly_graph_uri(str(runtime)), str(runtime)
    return None, str(runtime) if runtime else None


def _should_publish_to_default(
    step_cfg: dict[str, object], runtime: str | None
) -> bool:
    """Resolve the tri-state ``publish_to_default`` flag.

    ``True`` / ``False`` is honored verbatim; ``None`` (the default)
    auto-publishes only for runtimes in
    ``DEFAULT_RUNTIME_PUBLISHES_TO_DEFAULT`` — currently just
    ``hybrid``.
    """
    explicit = step_cfg.get("publish_to_default")
    if isinstance(explicit, bool):
        return explicit
    return bool(runtime) and runtime in DEFAULT_RUNTIME_PUBLISHES_TO_DEFAULT


def _is_retry(context: dict[str, object]) -> bool:
    """True on a runner retry attempt (>1) or a ``--resume`` run."""
    attempt = context.get("retry_attempt", 1)
    return bool(context.get("resume")) or (isinstance(attempt, int) and attempt > 1)


def _select_retry_targets(
    files: list[Path], artifact_path: Path, named_graph: str | None
) -> list[Path] | None:
    """Files a retry has to upload, or ``None`` when everything must go.

    Only narrows the work when the artifact records a partial run against
    the same target graph. Files modified at or after the artifact was
    written are included too — they are new or re-extracted since.
    """
    previous = read_failed_items(artifact_path)
    if not previous or not previous["failed"]:
        return None
    if previous.get("named_graph") != named_graph:
        return None
    try:
        cutoff = artifact_path.stat().st_mtime
    except OSError:
        return None
    failed_names = {str(e["item"]) for e in previous["failed"]}
    return [p for p in files if p.name in failed_names or p.stat().st_mtime >= cutoff]


def run_sparql_upload(context: dict[str, object]) -> None:
    """Upload all metadata-json files into the SPARQL store."""
    services = services_from_context(context)
    step_cfg = context.get("step_config", {})
    if not isinstance(step_cfg, dict):
        raise RuntimeError("Pipeline context 'step_config' must be a dict.")

    input_dir = Path(str(step_cfg.get("input_dir", ".quest-artifacts/metadata-json")))
    named_graph, runtime = _resolve_named_graph(step_cfg)
    max_failure_ratio = resolve_max_failure_ratio(step_cfg, STEP_NAME)
    artifact_path = failed_items_path(input_dir, STEP_NAME)

    if not input_dir.is_dir():
        raise FileNotFoundError(
            f"sparql_upload: expected metadata-json directory at {input_dir} — "
            "did the metadata_extractor step run successfully?"
        )

    files = sorted(input_dir.glob("*.json"))
    if not files:
        logger.warning("sparql_upload: %s has no JSON files to upload", input_dir)
        return

    targets = files
    if _is_retry(context):
        narrowed = _select_retry_targets(files, artifact_path, named_graph)
        if narrowed is not None:
            targets = narrowed
            logger.info(
                "sparql_upload: retrying %d of %d files (failed last time, per %s, "
                "or changed since)",
                len(targets),
                len(files),
                artifact_path,
            )

    success = 0
    triples_total = 0
    failed: list[str] = []
    failures: list[dict[str, str]] = []
    for path in targets:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            triples = services.sparql_store.upload(payload, named_graph=named_graph)
            success += 1
            triples_total += triples
        except Exception as exc:  # noqa: BLE001
            logger.warning("sparql_upload: %s failed (%s)", path.name, exc)
            failed.append(path.name)
            failures.append({"item": path.name, "stage": "upload", "error": str(exc)})

    # Record what is still owed *before* anything below can raise, so both
    # the runner's retry and a later ``--resume`` know what to redo.
    write_failed_items(
        artifact_path,
        STEP_NAME,
        total=len(files),
        failed=failures,
        max_failure_ratio=max_failure_ratio,
        extra={"named_graph": named_graph, "attempted": len(targets)},
    )

    logger.info(
        "sparql_upload: success=%d failed=%d triples=%d (input_dir=%s graph=%s)",
        success,
        len(failed),
        triples_total,
        input_dir,
        named_graph or "default",
    )
    if named_graph and _should_publish_to_default(step_cfg, runtime):
        if failed:
            # A partial upload must never be promoted: the named graph is
            # incomplete for this run. Fix the failures and re-run.
            logger.warning(
                "sparql_upload: NOT publishing <%s> to the default graph — "
                "%d of %d files failed (first: %s). The default graph is "
                "left untouched; re-run the step once the failures are fixed.",
                named_graph,
                len(failed),
                len(files),
                failed[0],
            )
        elif success:
            # ADD is additive: it merges this graph into the default graph
            # and never removes what other runs published there.
            try:
                services.sparql_store.add_to_default(named_graph)
                logger.info(
                    "sparql_upload: added <%s> to the default graph", named_graph
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "sparql_upload: publish_to_default failed (%s); the named "
                    "graph is still up to date, only the default-graph mirror "
                    "lags behind.",
                    exc,
                )
    if failed:
        logger.warning(
            "sparql_upload: %d of %d files not uploaded; listed in %s",
            len(failed),
            len(files),
            artifact_path,
        )
    # Fail the step — so the runner retries it and it is never checkpointed
    # as complete — once the failed share is over the tolerance.
    enforce_failure_tolerance(
        STEP_NAME,
        failed=len(failed),
        total=len(files),
        max_failure_ratio=max_failure_ratio,
        failed_items_path=artifact_path,
        first_failure=failed[0] if failed else None,
    )
