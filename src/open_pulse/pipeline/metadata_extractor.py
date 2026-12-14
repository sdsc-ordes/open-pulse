"""Metadata extractor pipeline step.

For each repo in the crawler-emitted graph, calls the gimie JSON-LD endpoint
on the git-metadata-extractor service and writes the response to a per-repo
file under ``output_dir`` (one ``<owner>__<repo>.json`` per repo).

Failures on individual entities are logged, counted and recorded in the
failed-items artifact ``<output_dir>.metadata_extractor.failed.json`` (a
sibling of ``output_dir``, so it is neither uploaded nor archived). The
step tolerates them up to ``max_failure_ratio`` of the entities in scope;
past that it raises :class:`StepFailedError`, so the runner retries it and
the orchestrator does not checkpoint it as complete.

An entity has two ways to fail: its extraction (no file is written, so the
next run re-extracts it) and — with ``stream_to_sparql`` — the SPARQL push
of an extraction that did succeed. The second kind leaves a file on disk
that ``skip_existing`` would otherwise treat as done, so the next run reads
the artifact and re-pushes exactly those files without re-extracting them.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from open_pulse.services.sparql_store import (
    DEFAULT_RUNTIME_PUBLISHES_TO_DEFAULT,
    derive_monthly_graph_uri,
)

from ._common import (
    atomic_write_json,
    enforce_failure_tolerance,
    failed_items_path,
    read_failed_items,
    resolve_max_failure_ratio,
    services_from_context,
    write_failed_items,
)

logger = logging.getLogger(__name__)

STEP_NAME = "metadata_extractor"


def _safe_filename(full_name: str) -> str:
    """Convert ``owner/repo`` to a filesystem-safe ``owner__repo.json``."""
    safe = re.sub(r"[^a-zA-Z0-9._-]+", "_", full_name).strip("_")
    return f"{safe}.json"


def run_metadata_extractor(context: dict[str, object]) -> None:
    """Fetch JSON-LD from the metadata extractor for each repo in the crawler graph."""
    services = services_from_context(context)
    step_cfg = context.get("step_config", {})
    if not isinstance(step_cfg, dict):
        raise RuntimeError("Pipeline context 'step_config' must be a dict.")

    input_dir = Path(str(step_cfg.get("input_dir", ".quest-artifacts/crawler-json")))
    input_filename = str(step_cfg.get("input_filename", "crawler-graph.json"))
    input_path = input_dir / input_filename
    output_dir = Path(str(step_cfg.get("output_dir", ".quest-artifacts/metadata-json")))
    force_refresh = bool(step_cfg.get("force_refresh", False))
    skip_existing = bool(step_cfg.get("skip_existing", True))
    max_repos = step_cfg.get("max_repos")
    mode = str(step_cfg.get("mode", "v2"))
    v2_agent_runtime = str(step_cfg.get("v2_agent_runtime", "rule_based"))
    v2_poll = float(step_cfg.get("v2_poll_interval_seconds", 2.0))
    v2_timeout_raw = step_cfg.get("v2_timeout_seconds", 600.0)
    # ``None`` or ``<= 0`` waits indefinitely. Useful for long LLM runs
    # where a single hybrid extraction can sit on the GME for minutes.
    v2_timeout: float | None = (
        None
        if v2_timeout_raw is None or float(v2_timeout_raw) <= 0
        else float(v2_timeout_raw)
    )
    include_internal_fields = bool(step_cfg.get("include_internal_fields", False))
    # Opt-in: also run the GME over the crawler-discovered users and orgs,
    # not just repos. The GME v2 /extract auto-detects entity type from the
    # URL, so the same submit path produces rich person / org profiles.
    extract_users = bool(step_cfg.get("extract_users", False))
    extract_orgs = bool(step_cfg.get("extract_orgs", False))
    # How many v2 submits run in flight at once. Mirrors the GME's
    # V2_MAX_CONCURRENT_AGENTS default of 6 — going higher than that
    # just makes requests queue server-side. ``1`` reverts to fully
    # sequential, useful for debugging single-repo failures.
    max_workers = int(step_cfg.get("max_workers", 6))
    if max_workers < 1:
        max_workers = 1
    # When True, each successful extraction is pushed to the SPARQL store
    # right after the local file is written, instead of waiting for a
    # separate ``sparql_upload`` step at the end. Reads land in Oxigraph
    # progressively, so long runs become useful before they finish. SPARQL
    # Graph Store semantics are idempotent (POST same triples = no-op),
    # so a downstream ``sparql_upload`` still works as a safety net.
    stream_to_sparql = bool(step_cfg.get("stream_to_sparql", False))
    stream_named_graph_raw = step_cfg.get("stream_named_graph")
    stream_named_graph = str(stream_named_graph_raw) if stream_named_graph_raw else None
    # Auto-derive a monthly URI from ``v2_agent_runtime`` unless the user
    # supplied an explicit ``stream_named_graph`` literal (explicit wins).
    if (
        stream_to_sparql
        and stream_named_graph is None
        and bool(step_cfg.get("auto_named_graph", False))
    ):
        stream_named_graph = derive_monthly_graph_uri(v2_agent_runtime)
    # ``publish_to_default`` tri-state: True / False is honored verbatim;
    # None means "auto" — publish to default only for canonical runtimes.
    publish_to_default_raw = step_cfg.get("publish_to_default")
    if isinstance(publish_to_default_raw, bool):
        publish_to_default = publish_to_default_raw
    else:
        publish_to_default = v2_agent_runtime in DEFAULT_RUNTIME_PUBLISHES_TO_DEFAULT
    max_failure_ratio = resolve_max_failure_ratio(step_cfg, STEP_NAME)
    if mode not in ("v1_gimie", "v2"):
        raise ValueError(
            f"metadata_extractor: unknown mode {mode!r}; expected 'v1_gimie' or 'v2'."
        )

    if not input_path.is_file():
        raise FileNotFoundError(
            f"metadata_extractor: expected crawler graph at {input_path} — "
            "did the crawler step run successfully?"
        )

    graph = json.loads(input_path.read_text(encoding="utf-8"))
    if not isinstance(graph, dict):
        raise RuntimeError(
            f"metadata_extractor: {input_path} did not contain a JSON object."
        )

    # Entities to extract. Repos always; users / orgs are opt-in. The GME
    # v2 /extract auto-detects type from the URL (the crawler graph keys are
    # full GitHub URLs: repos are owner/repo, users/orgs single-segment), so
    # ``_process`` handles all three through the same submit path.
    repos: dict[str, Any] = graph.get("repos") or {}
    users: dict[str, Any] = (graph.get("users") or {}) if extract_users else {}
    orgs: dict[str, Any] = (graph.get("orgs") or {}) if extract_orgs else {}
    # Order: repos, then users, then orgs. De-dupe preserving order (a login
    # can show up as both an org and a repo owner).
    _seen: set[str] = set()
    entities: list[str] = [
        e
        for e in (*repos.keys(), *users.keys(), *orgs.keys())
        if not (e in _seen or _seen.add(e))
    ]
    if not entities:
        logger.warning(
            "metadata_extractor: crawler graph at %s has nothing to process "
            "(repos=%d, extract_users=%s, extract_orgs=%s)",
            input_path,
            len(repos),
            extract_users,
            extract_orgs,
        )
        return
    logger.info(
        "metadata_extractor: %d entities to extract (repos=%d, users=%s, orgs=%s)",
        len(entities),
        len(repos),
        len(users) if extract_users else "off",
        len(orgs) if extract_orgs else "off",
    )

    output_dir.mkdir(parents=True, exist_ok=True)

    success = 0
    skipped = 0
    failed: list[str] = []
    # Every entity this run leaves unfinished, with the stage it failed at
    # (``extract`` or ``upload``) — the content of the failed-items artifact.
    failures: list[dict[str, str]] = []
    artifact_path = failed_items_path(output_dir, STEP_NAME)
    # Entities a previous run extracted but could not push to SPARQL. Their
    # file exists, so ``skip_existing`` alone would never retry the push.
    pending_upload: set[str] = set()
    if stream_to_sparql:
        previous = read_failed_items(artifact_path)
        if previous:
            pending_upload = {
                str(e["item"]) for e in previous["failed"] if e.get("stage") == "upload"
            }
    # ``streamed`` / ``stream_failed`` track the SPARQL side of the
    # streaming upload separately from the file write — a SPARQL outage
    # shouldn't make a repo look "lost" when its JSON is on disk and a
    # later ``sparql_upload`` can re-publish it idempotently.
    streamed = 0
    stream_failed = 0
    upload_retried = 0
    # Worker threads update ``success`` / ``failed`` so the writes need to
    # be serialised. ``atomic_write_json`` already targets a unique
    # per-repo path so concurrent writes don't clash on disk.
    counters_lock = threading.Lock()
    # `max_repos = 0` is an explicit "no limit" sentinel: it would be silly
    # for the runner to extract zero repos. Anything > 0 is a hard cap.
    cap: int | None = int(max_repos) if max_repos is not None else None
    if cap is not None and cap <= 0:
        cap = None

    # Build the work list up front so the cap + skip_existing filter
    # applies before we fan out to workers. Doing it inline-inside the
    # pool would let ``skipped`` rows still consume a worker slot.
    candidates: list[str] = []
    upload_only: list[str] = []
    in_scope = 0
    for i, full_name in enumerate(entities):
        if cap is not None and i >= cap:
            logger.info("metadata_extractor: hit max_repos=%s, stopping early", cap)
            break
        in_scope += 1
        out_path = output_dir / _safe_filename(full_name)
        if skip_existing and out_path.is_file():
            # Extraction is done either way; the entity is only *finished*
            # if its SPARQL push is not still owed from an earlier run.
            skipped += 1
            if full_name in pending_upload:
                upload_only.append(full_name)
            continue
        candidates.append(full_name)
    if upload_only:
        logger.info(
            "metadata_extractor: retrying the SPARQL upload of %d already-extracted "
            "entities listed in %s",
            len(upload_only),
            artifact_path,
        )

    def _record_failure(full_name: str, stage: str, exc: Exception) -> None:
        with counters_lock:
            failures.append({"item": full_name, "stage": stage, "error": str(exc)})

    def _stream(full_name: str, payload: Any) -> None:
        # Push to the SPARQL store. A failure is logged and recorded, not
        # propagated: the file is on disk, and the failed-items artifact
        # makes the next run (or attempt) re-push it.
        nonlocal streamed, stream_failed
        try:
            n = services.sparql_store.upload(payload, named_graph=stream_named_graph)
            with counters_lock:
                streamed += 1
            logger.info(
                "metadata_extractor stream: %s -> %d triples (graph=%s)",
                full_name,
                n,
                stream_named_graph or "default",
            )
        except Exception as exc:  # noqa: BLE001
            with counters_lock:
                stream_failed += 1
            _record_failure(full_name, "upload", exc)
            logger.warning(
                "metadata_extractor stream: %s SPARQL upload failed (%s)",
                full_name,
                exc,
            )

    def _upload_existing(full_name: str) -> None:
        nonlocal upload_retried, stream_failed
        out_path = output_dir / _safe_filename(full_name)
        with counters_lock:
            upload_retried += 1
        try:
            payload = json.loads(out_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            # Keep it in the upload stage: the file is still there, so only
            # the artifact can bring this entity back on the next run.
            with counters_lock:
                stream_failed += 1
            _record_failure(full_name, "upload", exc)
            logger.warning(
                "metadata_extractor stream: cannot re-read %s (%s)", out_path, exc
            )
            return
        _stream(full_name, payload)

    def _process(full_name: str) -> None:
        nonlocal success
        out_path = output_dir / _safe_filename(full_name)
        try:
            if mode == "v2":
                payload = services.metadata_extractor.extract_repo_jsonld_v2(
                    full_name,
                    agent_runtime=v2_agent_runtime,
                    include_internal_fields=include_internal_fields,
                    refresh=force_refresh,
                    poll_interval=v2_poll,
                    timeout=v2_timeout,
                )
            else:  # v1_gimie
                payload = services.metadata_extractor.fetch_repo_jsonld(
                    full_name, force_refresh=force_refresh
                )
            atomic_write_json(out_path, payload)
            with counters_lock:
                success += 1
            logger.info(
                "metadata_extractor [%s]: %s -> %s",
                mode,
                full_name,
                out_path.name,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("metadata_extractor: %s failed (%s)", full_name, exc)
            with counters_lock:
                failed.append(full_name)
            _record_failure(full_name, "extract", exc)
            return

        if stream_to_sparql:
            _stream(full_name, payload)

    if candidates or upload_only:
        # ``as_completed`` drains the futures eagerly so any per-worker
        # exception (a runaway thread, a deadlock in the service client)
        # surfaces immediately instead of waiting for pool teardown. The
        # final ``list(...)`` is just to consume the generator — return
        # values are None, so we don't keep them.
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = [pool.submit(_upload_existing, fn) for fn in upload_only]
            futures += [pool.submit(_process, fn) for fn in candidates]
            list(as_completed(futures))

    # Record what is still owed *before* anything below can raise, so both
    # the runner's retry and a later ``--resume`` know what to redo.
    write_failed_items(
        artifact_path,
        STEP_NAME,
        total=in_scope,
        failed=failures,
        max_failure_ratio=max_failure_ratio,
        extra={"succeeded": success, "skipped": skipped},
    )

    if stream_to_sparql and stream_named_graph and publish_to_default:
        if failed or stream_failed:
            # Never promote a partial run: the named graph is missing
            # entities whose extraction or upload failed.
            logger.warning(
                "metadata_extractor: NOT publishing <%s> to the default graph — "
                "extraction failed for %d entities and SPARQL upload failed "
                "for %d. The default graph is left untouched; re-run once "
                "the failures are fixed.",
                stream_named_graph,
                len(failed),
                stream_failed,
            )
        elif streamed > 0:
            # Promotion at the end of the run, once, after the pool drains.
            # ADD is additive: it merges this run's graph into the default
            # graph and never removes what other runs published there.
            try:
                services.sparql_store.add_to_default(stream_named_graph)
                logger.info(
                    "metadata_extractor: added <%s> to the default graph",
                    stream_named_graph,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "metadata_extractor: publish_to_default failed (%s); the "
                    "named graph is up to date, only the default-graph mirror "
                    "lags behind.",
                    exc,
                )

    if stream_to_sparql:
        logger.info(
            "metadata_extractor: success=%d skipped=%d failed=%d "
            "streamed=%d stream_failed=%d upload_retried=%d "
            "(output_dir=%s graph=%s)",
            success,
            skipped,
            len(failed),
            streamed,
            stream_failed,
            upload_retried,
            output_dir,
            stream_named_graph or "default",
        )
    else:
        logger.info(
            "metadata_extractor: success=%d skipped=%d failed=%d (output_dir=%s)",
            success,
            skipped,
            len(failed),
            output_dir,
        )
    if failures:
        logger.warning(
            "metadata_extractor: %d of %d entities left unfinished "
            "(extraction failed=%d, SPARQL upload failed=%d); listed in %s",
            len(failures),
            in_scope,
            len(failed),
            stream_failed,
            artifact_path,
        )
    # Fail the step — so the runner retries it and it is never checkpointed
    # as complete — once the unfinished share is over the tolerance. Skipped
    # entities are part of the denominator but never excuse the check.
    enforce_failure_tolerance(
        STEP_NAME,
        failed=len(failures),
        total=in_scope,
        max_failure_ratio=max_failure_ratio,
        failed_items_path=artifact_path,
        first_failure=min(e["item"] for e in failures) if failures else None,
    )
