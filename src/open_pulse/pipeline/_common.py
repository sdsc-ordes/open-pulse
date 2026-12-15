"""Helpers shared by the quest pipeline steps."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from open_pulse.services.container import ServiceContainer

from .config import DEFAULT_MAX_FAILURE_RATIO


def services_from_context(context: dict[str, object]) -> ServiceContainer:
    """Return the run-scoped :class:`ServiceContainer` the runner injected."""
    services = context.get("services")
    if not isinstance(services, ServiceContainer):
        raise RuntimeError(
            "Pipeline context missing ServiceContainer under 'services'."
        )
    return services


def atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    """Write ``payload`` as indented JSON via a temp file + ``os.replace``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.replace(tmp, path)


# -- Partial-failure handling -------------------------------------------------


class StepFailedError(RuntimeError):
    """A step left more items failed than its ``max_failure_ratio`` allows.

    Raising (instead of returning) is what keeps the orchestrator from
    checkpointing the step as complete, so ``quest start --resume`` picks
    it up again. The attributes feed the CLI's error report.
    """

    def __init__(
        self,
        step: str,
        *,
        failed: int,
        total: int,
        max_failure_ratio: float,
        failed_items_path: Path,
        first_failure: str | None = None,
    ) -> None:
        self.step = step
        self.failed = failed
        self.total = total
        self.max_failure_ratio = max_failure_ratio
        self.failed_items_path = failed_items_path
        self.first_failure = first_failure
        ratio = failed / total if total else 0.0
        message = (
            f"{step}: {failed} of {total} items failed ({ratio:.1%}), more than "
            f"max_failure_ratio={max_failure_ratio:g} allows"
        )
        if first_failure:
            message += f"; first failure: {first_failure}"
        message += f". Failed items: {failed_items_path}"
        super().__init__(message)


def failed_items_path(items_dir: Path, step: str) -> Path:
    """Path of *step*'s failed-items artifact: a sibling of *items_dir*.

    It deliberately lives *next to* the directory rather than inside it:
    ``sparql_upload`` uploads every ``*.json`` in that directory and
    ``archive_outputs`` zips (then deletes) it.
    """
    return items_dir.parent / f"{items_dir.name}.{step}.failed.json"


def read_failed_items(path: Path) -> dict[str, Any] | None:
    """Load a failed-items artifact; ``None`` when absent or unreadable."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict) or not isinstance(raw.get("failed"), list):
        return None
    raw["failed"] = [e for e in raw["failed"] if isinstance(e, dict) and e.get("item")]
    return raw


def write_failed_items(
    path: Path,
    step: str,
    *,
    total: int,
    failed: list[dict[str, str]],
    max_failure_ratio: float,
    extra: Mapping[str, Any] | None = None,
) -> None:
    """Atomically record the items *step* left failed (possibly none).

    Written on every run, so an empty ``failed`` list means "the last run
    was clean" rather than "no run recorded".
    """
    payload: dict[str, Any] = {
        "step": step,
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "total": total,
        "failed_count": len(failed),
        "max_failure_ratio": max_failure_ratio,
        **(extra or {}),
        "failed": sorted(failed, key=lambda e: e["item"]),
    }
    atomic_write_json(path, payload)


def resolve_max_failure_ratio(step_cfg: Mapping[str, Any], step: str) -> float:
    """Read ``max_failure_ratio`` from a step config dict (validated 0..1)."""
    raw = step_cfg.get("max_failure_ratio", DEFAULT_MAX_FAILURE_RATIO)
    ratio = DEFAULT_MAX_FAILURE_RATIO if raw is None else float(raw)
    if not 0.0 <= ratio <= 1.0:
        raise ValueError(
            f"{step}: max_failure_ratio must be between 0 and 1, got {ratio!r}."
        )
    return ratio


def enforce_failure_tolerance(
    step: str,
    *,
    failed: int,
    total: int,
    max_failure_ratio: float,
    failed_items_path: Path,
    first_failure: str | None = None,
) -> None:
    """Raise :class:`StepFailedError` when ``failed / total`` is over the limit.

    *total* is every item in the step's scope — including the ones skipped
    because an earlier run already finished them. That keeps the verdict a
    statement about the dataset ("at most N% of it is missing") which does
    not flip when a re-run only has the few leftover items to attempt.
    """
    if failed <= 0 or total <= 0:
        return
    if failed / total > max_failure_ratio:
        raise StepFailedError(
            step,
            failed=failed,
            total=total,
            max_failure_ratio=max_failure_ratio,
            failed_items_path=failed_items_path,
            first_failure=first_failure,
        )
