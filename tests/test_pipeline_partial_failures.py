"""Partial-failure handling: tolerance, failed-items artifact, resume.

Covers the contract that a run with too many failed items is *not* recorded
as successful: the step raises, the orchestrator leaves it out of the
checkpoint, and the next run retries exactly the items that failed.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import yaml
from typer.testing import CliRunner

from open_pulse.cli import app
from open_pulse.orchestrator import OrchestrationError, run_sequential
from open_pulse.pipeline._common import StepFailedError, failed_items_path
from open_pulse.pipeline.config import (
    DEFAULT_MAX_FAILURE_RATIO,
    MetadataExtractorStepConfig,
    SparqlUploadStepConfig,
)
from open_pulse.pipeline.frontier_extend import run_frontier_extend
from open_pulse.pipeline.metadata_extractor import run_metadata_extractor
from open_pulse.pipeline.runner import run_pipeline, step_config_hash
from open_pulse.pipeline.sparql_upload import run_sparql_upload
from open_pulse.services.container import ServiceContainer
from open_pulse.services.crawler import CrawlerService
from open_pulse.services.metadata_extractor import MetadataExtractorService
from open_pulse.services.neo4j import Neo4jService
from open_pulse.services.sparql_store import SparqlStoreService
from open_pulse.tasks import FunctionTask

cli = CliRunner()


# -- helpers ------------------------------------------------------------------


def _container(
    *, extractor: Any = None, sparql_store: Any = None, crawler: Any = None
) -> ServiceContainer:
    return ServiceContainer(
        neo4j=Neo4jService(endpoint="bolt://localhost:7687"),
        sparql_store=sparql_store or MagicMock(spec=SparqlStoreService),
        crawler=crawler
        or CrawlerService(
            endpoint="http://localhost:8000", api_token_env="CRAWLER_API_TOKEN"
        ),
        metadata_extractor=extractor or MagicMock(spec=MetadataExtractorService),
    )


def _seed_graph(tmp_path: Path, repos: list[str]) -> Path:
    crawler_dir = tmp_path / "crawler-json"
    crawler_dir.mkdir(parents=True, exist_ok=True)
    (crawler_dir / "crawler-graph.json").write_text(
        json.dumps({"users": {}, "orgs": {}, "repos": {r: {} for r in repos}}),
        encoding="utf-8",
    )
    return crawler_dir


def _extractor(bad: set[str]) -> MagicMock:
    extractor = MagicMock(spec=MetadataExtractorService)

    def extract(full: str, **_: Any) -> dict[str, Any]:
        if full in bad:
            raise RuntimeError(f"HTTP 500 for {full}")
        return {"output": {"@id": f"https://github.com/{full}"}}

    extractor.extract_repo_jsonld_v2.side_effect = extract
    return extractor


def _extract_ctx(
    tmp_path: Path, repos: list[str], services: ServiceContainer, **cfg: Any
) -> dict[str, Any]:
    return {
        "services": services,
        "step_config": {
            "input_dir": str(_seed_graph(tmp_path, repos)),
            "output_dir": str(tmp_path / "metadata-json"),
            "max_workers": 1,
            **cfg,
        },
    }


def _extract_artifact(tmp_path: Path) -> Path:
    return failed_items_path(tmp_path / "metadata-json", "metadata_extractor")


def _seed_metadata(tmp_path: Path, names: list[str]) -> Path:
    d = tmp_path / "metadata-json"
    d.mkdir(parents=True, exist_ok=True)
    for name in names:
        (d / f"{name}.json").write_text(json.dumps({"name": name}), encoding="utf-8")
    return d


def _failing_store(bad: set[str]) -> MagicMock:
    """SPARQL store whose ``upload`` fails for payloads named in *bad*."""
    store = MagicMock(spec=SparqlStoreService)

    def upload(payload: dict[str, Any], named_graph: str | None = None) -> int:
        if payload["name"] in bad:
            raise RuntimeError("HTTP 503")
        return 1

    store.upload.side_effect = upload
    return store


def _uploaded(store: MagicMock) -> list[str]:
    return [c.args[0]["name"] for c in store.upload.call_args_list]


# -- config -------------------------------------------------------------------


def test_default_tolerance_is_small_but_not_strict() -> None:
    assert DEFAULT_MAX_FAILURE_RATIO == 0.05
    assert MetadataExtractorStepConfig().max_failure_ratio == 0.05
    assert SparqlUploadStepConfig().max_failure_ratio == 0.05


@pytest.mark.parametrize("bad", [-0.1, 1.5])
def test_tolerance_out_of_range_is_rejected(bad: float) -> None:
    with pytest.raises(ValueError):
        MetadataExtractorStepConfig(max_failure_ratio=bad)
    with pytest.raises(ValueError):
        SparqlUploadStepConfig(max_failure_ratio=bad)


# -- metadata_extractor: threshold --------------------------------------------


def test_extractor_raises_when_threshold_exceeded(tmp_path: Path) -> None:
    """40% failures used to return normally; now the step fails."""
    repos = [f"o/r{i}" for i in range(10)]
    bad = set(repos[:4])
    ctx = _extract_ctx(tmp_path, repos, _container(extractor=_extractor(bad)))

    with pytest.raises(StepFailedError) as excinfo:
        run_metadata_extractor(ctx)

    err = excinfo.value
    assert (err.step, err.failed, err.total) == ("metadata_extractor", 4, 10)
    assert err.failed_items_path == _extract_artifact(tmp_path)
    # The artifact is on disk even though the step raised.
    artifact = json.loads(err.failed_items_path.read_text(encoding="utf-8"))
    assert [e["item"] for e in artifact["failed"]] == sorted(bad)
    assert {e["stage"] for e in artifact["failed"]} == {"extract"}
    assert "HTTP 500" in artifact["failed"][0]["error"]


def test_extractor_under_threshold_completes_and_writes_artifact(
    tmp_path: Path,
) -> None:
    repos = [f"o/r{i:02d}" for i in range(20)]
    ctx = _extract_ctx(tmp_path, repos, _container(extractor=_extractor({"o/r03"})))

    run_metadata_extractor(ctx)  # 1 of 20 == 5%, not *over* the default 5%

    artifact = json.loads(_extract_artifact(tmp_path).read_text(encoding="utf-8"))
    assert artifact["step"] == "metadata_extractor"
    assert artifact["total"] == 20
    assert artifact["failed_count"] == 1
    assert [e["item"] for e in artifact["failed"]] == ["o/r03"]
    # Sibling of the output dir: never uploaded by sparql_upload, never archived.
    assert _extract_artifact(tmp_path).parent == tmp_path
    assert len(list((tmp_path / "metadata-json").glob("*.json"))) == 19


def test_extractor_strict_mode_fails_on_a_single_failure(tmp_path: Path) -> None:
    repos = [f"o/r{i:02d}" for i in range(50)]
    ctx = _extract_ctx(
        tmp_path,
        repos,
        _container(extractor=_extractor({"o/r07"})),
        max_failure_ratio=0,
    )
    with pytest.raises(StepFailedError, match="1 of 50 items failed"):
        run_metadata_extractor(ctx)


def test_extractor_clean_run_writes_empty_artifact(tmp_path: Path) -> None:
    ctx = _extract_ctx(tmp_path, ["a/b"], _container(extractor=_extractor(set())))
    run_metadata_extractor(ctx)
    artifact = json.loads(_extract_artifact(tmp_path).read_text(encoding="utf-8"))
    assert artifact["failed"] == []


def test_extractor_skipped_files_do_not_mask_failures(tmp_path: Path) -> None:
    """100% of the attempted repos failing + one skipped file used to pass."""
    repos = ["done/already", "bad/one", "bad/two"]
    out = tmp_path / "metadata-json"
    out.mkdir()
    (out / "done_already.json").write_text("{}", encoding="utf-8")
    extractor = _extractor({"bad/one", "bad/two"})
    ctx = _extract_ctx(tmp_path, repos, _container(extractor=extractor))

    with pytest.raises(StepFailedError, match="2 of 3 items failed"):
        run_metadata_extractor(ctx)
    assert extractor.extract_repo_jsonld_v2.call_count == 2


def test_extractor_second_run_retries_only_failed(tmp_path: Path) -> None:
    repos = [f"o/r{i:02d}" for i in range(20)]
    extractor = _extractor({"o/r03"})
    ctx = _extract_ctx(tmp_path, repos, _container(extractor=extractor))
    run_metadata_extractor(ctx)
    assert extractor.extract_repo_jsonld_v2.call_count == 20

    healed = _extractor(set())
    run_metadata_extractor(
        _extract_ctx(tmp_path, repos, _container(extractor=healed))
    )

    assert [c.args[0] for c in healed.extract_repo_jsonld_v2.call_args_list] == [
        "o/r03"
    ]
    artifact = json.loads(_extract_artifact(tmp_path).read_text(encoding="utf-8"))
    assert artifact["failed"] == []


# -- metadata_extractor: extracted-but-not-uploaded ---------------------------


def test_stream_upload_failure_counts_and_is_retried_without_reextracting(
    tmp_path: Path,
) -> None:
    repos = ["a/one", "a/two"]
    store = MagicMock(spec=SparqlStoreService)
    store.upload.side_effect = [1, RuntimeError("HTTP 503")]
    cfg = {"stream_to_sparql": True, "stream_named_graph": "https://example.org/g"}

    # Run 1: both extract, the second push fails -> 50% unfinished -> raises.
    with pytest.raises(StepFailedError, match="1 of 2 items failed"):
        run_metadata_extractor(
            _extract_ctx(
                tmp_path,
                repos,
                _container(extractor=_extractor(set()), sparql_store=store),
                **cfg,
            )
        )
    assert (tmp_path / "metadata-json" / "a_two.json").is_file()
    artifact = json.loads(_extract_artifact(tmp_path).read_text(encoding="utf-8"))
    assert artifact["failed"] == [
        {"item": "a/two", "stage": "upload", "error": "HTTP 503"}
    ]

    # Run 2: skip_existing sees both files, yet the owed push is retried —
    # from the file on disk, with no second extraction.
    extractor2 = _extractor(set())
    store2 = MagicMock(spec=SparqlStoreService)
    store2.upload.return_value = 1
    run_metadata_extractor(
        _extract_ctx(
            tmp_path,
            repos,
            _container(extractor=extractor2, sparql_store=store2),
            **cfg,
        )
    )

    extractor2.extract_repo_jsonld_v2.assert_not_called()
    assert store2.upload.call_count == 1
    (payload,), kwargs = store2.upload.call_args
    assert payload == {"output": {"@id": "https://github.com/a/two"}}
    assert kwargs == {"named_graph": "https://example.org/g"}
    artifact = json.loads(_extract_artifact(tmp_path).read_text(encoding="utf-8"))
    assert artifact["failed"] == []


def test_stream_upload_still_failing_stays_in_the_artifact(tmp_path: Path) -> None:
    repos = ["a/one", "a/two"]
    cfg = {"stream_to_sparql": True, "max_failure_ratio": 1.0}
    store = MagicMock(spec=SparqlStoreService)
    store.upload.side_effect = RuntimeError("HTTP 503")
    services = _container(extractor=_extractor(set()), sparql_store=store)

    run_metadata_extractor(_extract_ctx(tmp_path, repos, services, **cfg))
    run_metadata_extractor(_extract_ctx(tmp_path, repos, services, **cfg))

    artifact = json.loads(_extract_artifact(tmp_path).read_text(encoding="utf-8"))
    assert [(e["item"], e["stage"]) for e in artifact["failed"]] == [
        ("a/one", "upload"),
        ("a/two", "upload"),
    ]
    assert store.upload.call_count == 4  # 2 first pushes + 2 retries


# -- sparql_upload ------------------------------------------------------------


def test_sparql_raises_when_threshold_exceeded(tmp_path: Path) -> None:
    d = _seed_metadata(tmp_path, [f"f{i}" for i in range(10)])
    store = _failing_store({"f0", "f1", "f2", "f3"})
    ctx = {"services": _container(sparql_store=store), "step_config": {"input_dir": str(d)}}

    with pytest.raises(StepFailedError) as excinfo:
        run_sparql_upload(ctx)

    err = excinfo.value
    assert (err.step, err.failed, err.total) == ("sparql_upload", 4, 10)
    artifact = json.loads(err.failed_items_path.read_text(encoding="utf-8"))
    assert [e["item"] for e in artifact["failed"]] == [
        "f0.json",
        "f1.json",
        "f2.json",
        "f3.json",
    ]
    # Sibling of input_dir, so the next upload does not pick it up as data.
    assert err.failed_items_path.parent == tmp_path


def test_sparql_under_threshold_completes_and_writes_artifact(tmp_path: Path) -> None:
    d = _seed_metadata(tmp_path, [f"f{i:02d}" for i in range(20)])
    store = _failing_store({"f05"})
    ctx = {"services": _container(sparql_store=store), "step_config": {"input_dir": str(d)}}

    run_sparql_upload(ctx)

    artifact = json.loads(
        failed_items_path(d, "sparql_upload").read_text(encoding="utf-8")
    )
    assert artifact["total"] == 20
    assert [e["item"] for e in artifact["failed"]] == ["f05.json"]


def test_sparql_fresh_run_uploads_everything_despite_artifact(tmp_path: Path) -> None:
    d = _seed_metadata(tmp_path, ["a", "b", "c"])
    services = _container(sparql_store=_failing_store({"b"}))
    cfg = {"input_dir": str(d), "max_failure_ratio": 0.5}
    run_sparql_upload({"services": services, "step_config": cfg})

    store = _failing_store(set())
    run_sparql_upload({"services": _container(sparql_store=store), "step_config": cfg})

    assert _uploaded(store) == ["a", "b", "c"]


@pytest.mark.parametrize("retry_ctx", [{"resume": True}, {"retry_attempt": 2}])
def test_sparql_retry_uploads_only_failed_files(
    tmp_path: Path, retry_ctx: dict[str, Any]
) -> None:
    d = _seed_metadata(tmp_path, ["a", "b", "c", "d"])
    cfg = {"input_dir": str(d)}
    with pytest.raises(StepFailedError):
        run_sparql_upload(
            {
                "services": _container(sparql_store=_failing_store({"b", "d"})),
                "step_config": cfg,
            }
        )
    # Keep the artifact strictly newer than the data files.
    artifact_path = failed_items_path(d, "sparql_upload")
    future = artifact_path.stat().st_mtime + 10
    os.utime(artifact_path, (future, future))

    store = _failing_store(set())
    run_sparql_upload(
        {"services": _container(sparql_store=store), "step_config": cfg, **retry_ctx}
    )

    assert _uploaded(store) == ["b", "d"]
    artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
    assert artifact["failed"] == []
    assert artifact["total"] == 4


def test_sparql_retry_also_uploads_files_changed_since(tmp_path: Path) -> None:
    d = _seed_metadata(tmp_path, ["a", "b", "c", "d"])
    cfg = {"input_dir": str(d), "max_failure_ratio": 0.5}
    run_sparql_upload(
        {"services": _container(sparql_store=_failing_store({"b"})), "step_config": cfg}
    )
    artifact_path = failed_items_path(d, "sparql_upload")
    cutoff = artifact_path.stat().st_mtime
    for name in ("a", "c", "d"):
        os.utime(d / f"{name}.json", (cutoff - 10, cutoff - 10))
    (d / "new.json").write_text(json.dumps({"name": "new"}), encoding="utf-8")
    os.utime(d / "new.json", (cutoff + 10, cutoff + 10))

    store = _failing_store(set())
    run_sparql_upload(
        {"services": _container(sparql_store=store), "step_config": cfg, "resume": True}
    )

    assert _uploaded(store) == ["b", "new"]


def test_sparql_retry_against_another_graph_uploads_everything(tmp_path: Path) -> None:
    d = _seed_metadata(tmp_path, ["a", "b"])
    run_sparql_upload(
        {
            "services": _container(sparql_store=_failing_store({"b"})),
            "step_config": {"input_dir": str(d), "max_failure_ratio": 0.5},
        }
    )

    store = _failing_store(set())
    run_sparql_upload(
        {
            "services": _container(sparql_store=store),
            "step_config": {"input_dir": str(d), "named_graph": "https://example.org/g"},
            "resume": True,
        }
    )

    assert _uploaded(store) == ["a", "b"]


# -- orchestrator: checkpoint -------------------------------------------------


def _recording_tasks(names: list[str], executed: list[str]) -> tuple[FunctionTask, ...]:
    return tuple(
        FunctionTask(name=n, func=lambda _ctx, n=n: executed.append(n)) for n in names
    )


def test_failed_step_is_not_checkpointed(tmp_path: Path) -> None:
    checkpoint = tmp_path / "cp.json"
    d = _seed_metadata(tmp_path, ["a", "b"])
    services = _container(sparql_store=_failing_store({"a"}))

    def sparql_step(ctx: dict[str, object]) -> None:
        ctx["step_config"] = {"input_dir": str(d)}
        run_sparql_upload(ctx)

    tasks = (
        FunctionTask(name="first", func=lambda _ctx: None),
        FunctionTask(name="sparql_upload", func=sparql_step),
    )
    with pytest.raises(OrchestrationError) as excinfo:
        run_sequential(tasks, checkpoint, initial_context={"services": services})

    assert isinstance(excinfo.value.__cause__, StepFailedError)
    data = json.loads(checkpoint.read_text(encoding="utf-8"))
    assert data["completed_tasks"] == ["first"]
    assert data["status"] == "failed"
    assert data["failed_task"] == "sparql_upload"


def test_checkpoint_records_hashes_and_marks_success(tmp_path: Path) -> None:
    checkpoint = tmp_path / "cp.json"
    run_sequential(
        _recording_tasks(["a", "b"], []),
        checkpoint,
        task_hashes={"a": "h-a", "b": "h-b"},
    )

    data = json.loads(checkpoint.read_text(encoding="utf-8"))
    assert data == {
        "version": 2,
        "status": "complete",
        "completed_tasks": ["a", "b"],
        "task_hashes": {"a": "h-a", "b": "h-b"},
        "failed_task": None,
    }
    assert not checkpoint.with_suffix(".json.tmp").exists()


def test_resume_reruns_step_whose_config_hash_changed(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    checkpoint = tmp_path / "cp.json"
    run_sequential(
        _recording_tasks(["a", "b", "c"], []),
        checkpoint,
        task_hashes={"a": "1", "b": "1", "c": "1"},
    )

    executed: list[str] = []
    with caplog.at_level("INFO", logger="open_pulse.orchestrator"):
        result = run_sequential(
            _recording_tasks(["a", "b", "c"], executed),
            checkpoint,
            resume=True,
            task_hashes={"a": "1", "b": "2", "c": "1"},
        )

    # ``b`` changed; ``c`` consumes what ``b`` produces, so it re-runs too.
    assert executed == ["b", "c"]
    assert result == ("a", "b", "c")
    assert result.skipped == ("a",)
    messages = [r.getMessage() for r in caplog.records]
    assert any("'b'" in m and "configuration changed" in m for m in messages)
    assert any("'c'" in m and "earlier step 'b'" in m for m in messages)
    data = json.loads(checkpoint.read_text(encoding="utf-8"))
    assert data["task_hashes"]["b"] == "2"


def test_resume_after_full_success_reports_nothing_to_do(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    checkpoint = tmp_path / "cp.json"
    hashes = {"a": "1", "b": "1"}
    run_sequential(_recording_tasks(["a", "b"], []), checkpoint, task_hashes=hashes)

    executed: list[str] = []
    with caplog.at_level("WARNING", logger="open_pulse.orchestrator"):
        result = run_sequential(
            _recording_tasks(["a", "b"], executed),
            checkpoint,
            resume=True,
            task_hashes=hashes,
        )

    assert executed == []
    assert result == ("a", "b")
    assert result.nothing_to_resume
    assert result.previous_status == "complete"
    assert any("Nothing to resume" in r.getMessage() for r in caplog.records)


def test_fresh_run_ignores_a_completed_checkpoint(tmp_path: Path) -> None:
    checkpoint = tmp_path / "cp.json"
    run_sequential(_recording_tasks(["a"], []), checkpoint, task_hashes={"a": "1"})

    executed: list[str] = []
    result = run_sequential(
        _recording_tasks(["a"], executed), checkpoint, task_hashes={"a": "1"}
    )

    assert executed == ["a"]
    assert not result.nothing_to_resume


def test_fresh_run_invalidates_old_checkpoint_before_first_step(
    tmp_path: Path,
) -> None:
    checkpoint = tmp_path / "cp.json"
    run_sequential(_recording_tasks(["a"], []), checkpoint, task_hashes={"a": "1"})
    seen: dict[str, Any] = {}

    def peek(_ctx: dict[str, object]) -> None:
        seen.update(json.loads(checkpoint.read_text(encoding="utf-8")))

    run_sequential((FunctionTask(name="a", func=peek),), checkpoint)

    assert seen["status"] == "in_progress"
    assert seen["completed_tasks"] == []


def test_legacy_checkpoint_without_hashes_is_trusted(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    checkpoint = tmp_path / "cp.json"
    checkpoint.write_text(json.dumps({"completed_tasks": ["a"]}), encoding="utf-8")

    executed: list[str] = []
    with caplog.at_level("WARNING", logger="open_pulse.orchestrator"):
        result = run_sequential(
            _recording_tasks(["a", "b"], executed),
            checkpoint,
            resume=True,
            task_hashes={"a": "1", "b": "1"},
        )

    assert executed == ["b"]
    assert result == ("a", "b")
    assert any("predates config hashes" in r.getMessage() for r in caplog.records)
    # Upgraded in place: the trusted step now carries the current hash.
    data = json.loads(checkpoint.read_text(encoding="utf-8"))
    assert data["version"] == 2
    assert data["task_hashes"] == {"a": "1", "b": "1"}


def test_step_config_hash_tracks_effective_config() -> None:
    base = step_config_hash(SparqlUploadStepConfig())
    assert base == step_config_hash(
        SparqlUploadStepConfig(max_failure_ratio=DEFAULT_MAX_FAILURE_RATIO)
    )
    assert base != step_config_hash(SparqlUploadStepConfig(named_graph="urn:g"))


# -- runner end to end --------------------------------------------------------


def _quest_file(tmp_path: Path, steps: dict[str, Any]) -> Path:
    disabled = {
        name: {"enabled": False}
        for name in ("crawler", "neo4j_upload", "metadata_extractor", "sparql_upload")
    }
    path = tmp_path / "quest.yml"
    path.write_text(
        yaml.dump(
            {
                "quest": {
                    "name": "pf",
                    "retry": {"max_attempts": 1, "backoff_seconds": 0},
                    "steps": {**disabled, **steps},
                }
            }
        ),
        encoding="utf-8",
    )
    return path


def test_pipeline_resume_retries_partial_step_then_reports_nothing_to_do(
    tmp_path: Path,
) -> None:
    d = _seed_metadata(tmp_path, ["a", "b", "c", "d"])
    config = _quest_file(tmp_path, {"sparql_upload": {"input_dir": str(d)}})
    cp_dir = tmp_path / "cp"

    def _run(store: MagicMock, **kwargs: Any) -> Any:
        with patch(
            "open_pulse.pipeline.runner.ServiceContainer.from_quest_config",
            return_value=_container(sparql_store=store),
        ):
            return run_pipeline(config, checkpoint_dir=cp_dir, **kwargs)

    with pytest.raises(OrchestrationError):
        _run(_failing_store({"c"}))
    data = json.loads((cp_dir / "pf.json").read_text(encoding="utf-8"))
    assert data["completed_tasks"] == []
    artifact_path = failed_items_path(d, "sparql_upload")
    future = artifact_path.stat().st_mtime + 10
    os.utime(artifact_path, (future, future))

    store = _failing_store(set())
    result = _run(store, resume=True)
    assert _uploaded(store) == ["c"]
    assert result.executed == ("sparql_upload",)

    store = _failing_store(set())
    result = _run(store, resume=True)
    assert store.upload.call_count == 0
    assert result.nothing_to_resume

    # Editing the step's YAML invalidates its checkpoint entry.
    config.write_text(
        config.read_text(encoding="utf-8").replace(
            f"input_dir: {d}", f"input_dir: {d}\n      named_graph: urn:g"
        ),
        encoding="utf-8",
    )
    assert "named_graph" in config.read_text(encoding="utf-8")
    store = _failing_store(set())
    result = _run(store, resume=True)
    assert result.executed == ("sparql_upload",)
    assert _uploaded(store) == ["a", "b", "c", "d"]


def test_runner_retry_attempt_only_resends_failed_files(tmp_path: Path) -> None:
    """Within one run, attempt 2 of the retry loop re-sends just the failures."""
    d = _seed_metadata(tmp_path, ["a", "b"])
    config = _quest_file(tmp_path, {"sparql_upload": {"input_dir": str(d)}})
    config.write_text(
        config.read_text(encoding="utf-8").replace("max_attempts: 1", "max_attempts: 2"),
        encoding="utf-8",
    )
    store = MagicMock(spec=SparqlStoreService)
    calls: list[str] = []

    def upload(payload: dict[str, Any], named_graph: str | None = None) -> int:
        calls.append(payload["name"])
        if payload["name"] == "b" and calls.count("b") == 1:
            # Make sure the artifact written next is newer than the files.
            for f in d.glob("*.json"):
                os.utime(f, (1, 1))
            raise RuntimeError("HTTP 503")
        return 1

    store.upload.side_effect = upload
    with patch(
        "open_pulse.pipeline.runner.ServiceContainer.from_quest_config",
        return_value=_container(sparql_store=store),
    ):
        result = run_pipeline(config, checkpoint_dir=tmp_path / "cp")

    assert calls == ["a", "b", "b"]
    assert result == ("sparql_upload",)


# -- CLI ----------------------------------------------------------------------


def _flat(output: str) -> str:
    return " ".join(output.split())


def test_cli_reports_step_failure_cleanly(tmp_path: Path) -> None:
    artifact = tmp_path / "metadata-json.sparql_upload.failed.json"
    cause = StepFailedError(
        "sparql_upload",
        failed=4,
        total=10,
        max_failure_ratio=0.05,
        failed_items_path=artifact,
        first_failure="a.json",
    )

    def boom(*_a: Any, **_k: Any) -> None:
        raise OrchestrationError(
            failed_task="sparql_upload", completed_tasks=("crawler",)
        ) from cause

    with patch("open_pulse.commands.quest.run_pipeline", side_effect=boom):
        result = cli.invoke(app, ["quest", "start"])

    out = _flat(result.output)
    assert result.exit_code == 1
    assert "Traceback" not in result.output
    assert "step 'sparql_upload' failed" in out
    assert "4 of 10 items failed (40.0%)" in out
    assert str(artifact) in result.output.replace("\n", "")
    assert "--resume" in out
    assert "crawler" in out


def test_cli_reports_other_step_errors_without_traceback() -> None:
    def boom(*_a: Any, **_k: Any) -> None:
        raise OrchestrationError(
            failed_task="crawler", completed_tasks=()
        ) from RuntimeError("crawler job exploded")

    with patch("open_pulse.commands.quest.run_pipeline", side_effect=boom):
        result = cli.invoke(app, ["quest", "start"])

    out = _flat(result.output)
    assert result.exit_code == 1
    assert "Traceback" not in result.output
    assert "step 'crawler' failed" in out
    assert "RuntimeError: crawler job exploded" in out
    assert "--resume" in out


def test_cli_end_to_end_partial_failure_then_nothing_to_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    d = _seed_metadata(tmp_path, ["a", "b"])
    config = _quest_file(tmp_path, {"sparql_upload": {"input_dir": str(d)}})

    with patch(
        "open_pulse.pipeline.runner.ServiceContainer.from_quest_config",
        return_value=_container(sparql_store=_failing_store({"a"})),
    ):
        failed = cli.invoke(app, ["quest", "start", "--config", str(config)])
    assert failed.exit_code == 1
    assert "1 of 2 items failed (50.0%)" in _flat(failed.output)
    assert "sparql_upload.failed.json" in failed.output.replace("\n", "")

    with patch(
        "open_pulse.pipeline.runner.ServiceContainer.from_quest_config",
        return_value=_container(sparql_store=_failing_store(set())),
    ):
        resumed = cli.invoke(app, ["quest", "start", "--config", str(config), "-r"])
        again = cli.invoke(app, ["quest", "start", "--config", str(config), "-r"])
    assert resumed.exit_code == 0
    assert "Pipeline finished" in resumed.output
    assert again.exit_code == 0
    assert "Nothing to resume" in again.output
    assert "Pipeline finished" not in again.output


def test_cli_run_step_reports_step_failure_cleanly(tmp_path: Path) -> None:
    cause = StepFailedError(
        "metadata_extractor",
        failed=3,
        total=4,
        max_failure_ratio=0.05,
        failed_items_path=tmp_path / "x.failed.json",
    )
    with patch("open_pulse.commands.quest.run_single_step", side_effect=cause):
        result = cli.invoke(app, ["quest", "run-step", "metadata_extractor"])

    assert result.exit_code == 1
    assert "Traceback" not in result.output
    assert "3 of 4 items failed (75.0%)" in _flat(result.output)


# -- frontier_extend timeout --------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"), [(None, None), (0, None), (-1, None), (120, 120.0)]
)
def test_frontier_extend_timeout_none_and_zero_wait_indefinitely(
    tmp_path: Path, raw: float | None, expected: float | None
) -> None:
    graph_dir = tmp_path / "crawler-json"
    graph_dir.mkdir()
    (graph_dir / "crawler-graph.json").write_text(
        json.dumps({"repos": {"a/b": {"is_explored": True, "dependents": ["c/d"]}}}),
        encoding="utf-8",
    )
    crawler = MagicMock(spec=CrawlerService)
    crawler.submit_crawl.return_value = "job-1"
    crawler.wait_for_completion.return_value = {}
    crawler.get_graph.return_value = {"repos": {"c/d": {"is_explored": True}}}

    run_frontier_extend(
        {
            "services": _container(crawler=crawler),
            "step_config": {"input_dir": str(graph_dir), "timeout_seconds": raw},
        }
    )

    assert crawler.wait_for_completion.call_args.kwargs["timeout"] == expected
