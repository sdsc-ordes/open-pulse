"""Deterministic sequential orchestrator with checkpoint support.

Checkpoint file (version 2)::

    {
      "version": 2,
      "status": "in_progress" | "failed" | "complete",
      "completed_tasks": ["crawler", ...],
      "task_hashes": {"crawler": "<sha256 of the step's effective config>"},
      "failed_task": "sparql_upload" | null
    }

Version-1 files (``{"completed_tasks": [...]}`` only) are still read: their
tasks are *trusted* as complete, because that is exactly what the code that
wrote them would have done, and re-running them could repeat hours of work
a user is trying to resume past. They get hashes on the next write.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from open_pulse.tasks import AnalysisTask

logger = logging.getLogger(__name__)

CHECKPOINT_VERSION = 2

STATUS_IN_PROGRESS = "in_progress"
STATUS_FAILED = "failed"
STATUS_COMPLETE = "complete"


@dataclass(frozen=True, slots=True)
class OrchestrationError(Exception):
    """Error raised when a task fails during sequential execution."""

    failed_task: str
    completed_tasks: tuple[str, ...]

    def __str__(self) -> str:
        return (
            f"Task '{self.failed_task}' failed after completing "
            f"{len(self.completed_tasks)} task(s)."
        )


class CompletedTasks(tuple[str, ...]):
    """Names of the completed tasks, in order — plus how the run got there.

    A plain ``tuple`` for every existing caller; ``executed`` and
    ``skipped`` let the CLI tell "ran everything" from "nothing to resume".
    """

    executed: tuple[str, ...]
    skipped: tuple[str, ...]
    previous_status: str | None

    def __new__(
        cls,
        completed: tuple[str, ...] | list[str],
        *,
        executed: tuple[str, ...] | list[str] = (),
        skipped: tuple[str, ...] | list[str] = (),
        previous_status: str | None = None,
    ) -> CompletedTasks:
        self = super().__new__(cls, completed)
        self.executed = tuple(executed)
        self.skipped = tuple(skipped)
        self.previous_status = previous_status
        return self

    @property
    def nothing_to_resume(self) -> bool:
        """True when a resume found every task already complete."""
        return bool(self.skipped) and not self.executed


@dataclass(slots=True)
class _Checkpoint:
    completed: list[str] = field(default_factory=list)
    # ``None`` for a version-1 file: hashes unknown, tasks are trusted.
    hashes: dict[str, str] | None = field(default_factory=dict)
    status: str | None = None


def _read_checkpoint(checkpoint_path: Path) -> _Checkpoint:
    if not checkpoint_path.exists():
        return _Checkpoint()

    raw = json.loads(checkpoint_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("Invalid checkpoint format: expected a JSON object.")
    completed = raw.get("completed_tasks", [])
    if not isinstance(completed, list):
        raise ValueError("Invalid checkpoint format: completed_tasks must be a list.")
    hashes = raw.get("task_hashes")
    status = raw.get("status")
    return _Checkpoint(
        completed=[str(name) for name in completed],
        hashes=(
            {str(k): str(v) for k, v in hashes.items()}
            if isinstance(hashes, dict)
            else None
        ),
        status=str(status) if status else None,
    )


def _write_checkpoint(
    checkpoint_path: Path,
    completed_tasks: list[str],
    *,
    task_hashes: Mapping[str, str] | None = None,
    status: str = STATUS_IN_PROGRESS,
    failed_task: str | None = None,
) -> None:
    """Write the checkpoint atomically (temp file + ``os.replace``).

    A crash mid-write must not leave a truncated file behind: the next
    ``--resume`` would die on it instead of resuming.
    """
    checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": CHECKPOINT_VERSION,
        "status": status,
        "completed_tasks": completed_tasks,
        "task_hashes": {
            name: task_hashes[name]
            for name in completed_tasks
            if task_hashes and name in task_hashes
        },
        "failed_task": failed_task,
    }
    tmp = checkpoint_path.with_suffix(checkpoint_path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, checkpoint_path)


def run_sequential(
    tasks: tuple[AnalysisTask, ...],
    checkpoint_path: Path,
    *,
    resume: bool = False,
    initial_context: dict[str, object] | None = None,
    task_hashes: Mapping[str, str] | None = None,
) -> CompletedTasks:
    """Run tasks in order, writing checkpoint state after each success.

    ``task_hashes`` maps a task name to a fingerprint of its effective
    configuration. With ``resume``, a checkpointed task is skipped only
    when its recorded fingerprint still matches and no earlier task had to
    run in this invocation (its inputs may have changed otherwise).
    """
    hashes = dict(task_hashes or {})
    previous = _read_checkpoint(checkpoint_path) if resume else _Checkpoint()
    previously_completed = set(previous.completed)
    if resume and previous.completed and previous.hashes is None:
        logger.warning(
            "Checkpoint %s predates config hashes: trusting its %d completed "
            "step(s) as-is. Run without --resume if their config has changed.",
            checkpoint_path,
            len(previous.completed),
        )

    context: dict[str, object] = {
        "checkpoint_path": str(checkpoint_path),
        "resume": resume,
    }
    if initial_context:
        context.update(initial_context)

    completed: list[str] = []
    executed: list[str] = []
    skipped: list[str] = []

    if not resume:
        # A fresh run invalidates whatever an earlier run recorded — do it
        # up front, so a crash in the first task cannot leave a stale
        # "complete" checkpoint for --resume to act on.
        _write_checkpoint(checkpoint_path, completed, task_hashes=hashes)

    for task in tasks:
        if resume and task.name in previously_completed:
            recorded = (
                None if previous.hashes is None else previous.hashes.get(task.name)
            )
            current = hashes.get(task.name)
            if executed:
                logger.info(
                    "Re-running step %r: earlier step %r ran again in this "
                    "invocation, so its inputs may have changed.",
                    task.name,
                    executed[0],
                )
            elif (
                previous.hashes is not None
                and current is not None
                and recorded != current
            ):
                logger.info(
                    "Re-running step %r: its configuration changed since the "
                    "checkpoint was written.",
                    task.name,
                )
            else:
                logger.info("Skipping step %r: already completed.", task.name)
                completed.append(task.name)
                skipped.append(task.name)
                continue

        try:
            task.run(context)
        except Exception as exc:
            _write_checkpoint(
                checkpoint_path,
                completed,
                task_hashes=hashes,
                status=STATUS_FAILED,
                failed_task=task.name,
            )
            raise OrchestrationError(
                failed_task=task.name,
                completed_tasks=tuple(completed),
            ) from exc

        completed.append(task.name)
        executed.append(task.name)
        _write_checkpoint(checkpoint_path, completed, task_hashes=hashes)

    # Mark rather than delete: the file stays as a record of the last run,
    # and ``--resume`` can say "already complete" instead of silently
    # re-running (file gone) or silently doing nothing (file unchanged).
    _write_checkpoint(
        checkpoint_path, completed, task_hashes=hashes, status=STATUS_COMPLETE
    )
    if resume and not executed:
        logger.warning(
            "Nothing to resume: %s",
            "the checkpoint already records every step as complete."
            if skipped
            else "there are no steps to run.",
        )
    return CompletedTasks(
        completed,
        executed=executed,
        skipped=skipped,
        previous_status=previous.status,
    )
