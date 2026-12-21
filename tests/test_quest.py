"""Tests for the ``quest`` command group, pipeline config, and runner."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import yaml
from typer.testing import CliRunner

from open_pulse.cli import app
from open_pulse.pipeline.config import QuestFileConfig
from open_pulse.pipeline.crawl_graph_upload import run_crawl_graph_upload
from open_pulse.pipeline.runner import (
    STEP_NAMES,
    build_tasks,
    load_config,
    run_pipeline,
    run_single_step,
)
from open_pulse.pipeline.sparql_upload import run_sparql_upload
from open_pulse.services.container import ServiceContainer
from open_pulse.services.crawler import CrawlerService
from open_pulse.services.sparql_store import SparqlStoreService

runner = CliRunner()


# -- Quest config tests ------------------------------------------------------


def test_quest_config_defaults() -> None:
    cfg = QuestFileConfig()
    assert cfg.quest.name == "default-quest"
    assert cfg.quest.retry.max_attempts == 3
    assert cfg.quest.retry.backoff_seconds == 5.0
    assert cfg.quest.logging.level == "INFO"
    assert cfg.quest.logging.file is None
    assert not hasattr(cfg.quest.services, "neo4j")
    assert cfg.quest.services.sparql_store.endpoint == "http://localhost:7878"
    assert cfg.quest.services.sparql_store.auth_env == "SPARQL_AUTH"
    assert cfg.quest.services.crawler.endpoint == "http://localhost:8000"
    assert cfg.quest.services.crawler.api_token_env == "CRAWLER_API_TOKEN"
    assert cfg.quest.steps.crawler.enabled is True
    assert cfg.quest.steps.crawler.output_dir == ".quest-artifacts/crawler-json"
    assert cfg.quest.steps.crawl_graph_upload.input_dir == ".quest-artifacts/crawler-json"
    assert cfg.quest.steps.crawl_graph_upload.graph == "urn:pulse:graph:crawl"
    assert cfg.quest.steps.metadata_extractor.input_dir == ".quest-artifacts/crawler-json"
    assert cfg.quest.steps.metadata_extractor.output_dir == ".quest-artifacts/metadata-json"
    assert cfg.quest.steps.sparql_upload.input_dir == ".quest-artifacts/metadata-json"


def test_quest_config_from_yaml(tmp_path: Path) -> None:
    data = {
        "quest": {
            "name": "test-run",
            "retry": {"max_attempts": 2, "backoff_seconds": 1},
            "services": {
                "neo4j": {"endpoint": "bolt://db:7687"},
                "sparql_store": {"endpoint": "http://sparql:9000/sparql"},
            },
            "steps": {
                "crawler": {"enabled": False, "output_dir": "data/raw-crawler"},
                "metadata_extractor": {
                    "input_dir": "data/raw-crawler",
                    "output_dir": "data/extracted-metadata",
                },
            },
        }
    }
    config_file = tmp_path / "quest.yml"
    config_file.write_text(yaml.dump(data), encoding="utf-8")

    cfg = load_config(config_file)
    assert cfg.quest.name == "test-run"
    assert cfg.quest.retry.max_attempts == 2
    assert cfg.quest.steps.crawler.enabled is False
    assert cfg.quest.steps.crawler.output_dir == "data/raw-crawler"
    assert cfg.quest.steps.metadata_extractor.input_dir == "data/raw-crawler"
    assert cfg.quest.steps.metadata_extractor.output_dir == "data/extracted-metadata"
    # A leftover services.neo4j block from before Neo4j left the stack is
    # ignored, so old quest files still load.
    assert not hasattr(cfg.quest.services, "neo4j")
    assert cfg.quest.services.sparql_store.endpoint == "http://sparql:9000/sparql"
    assert cfg.quest.steps.metadata_extractor.enabled is True


def test_quest_config_missing_file_raises(tmp_path: Path) -> None:
    missing = tmp_path / "nonexistent.yml"
    with pytest.raises(FileNotFoundError, match="quest config not found"):
        load_config(missing)


def test_quest_config_reads_neo4j_upload_as_crawl_graph_upload(tmp_path: Path) -> None:
    data = {
        "quest": {
            "steps": {
                "neo4j_upload": {"input_dir": "data/crawl", "enabled": False},
            },
        }
    }
    config_file = tmp_path / "quest.yml"
    config_file.write_text(yaml.dump(data), encoding="utf-8")

    with pytest.warns(DeprecationWarning, match="crawl_graph_upload"):
        cfg = load_config(config_file)
    assert cfg.quest.steps.crawl_graph_upload.input_dir == "data/crawl"
    assert cfg.quest.steps.crawl_graph_upload.enabled is False


def test_quest_config_refuses_both_upload_blocks(tmp_path: Path) -> None:
    data = {
        "quest": {
            "steps": {
                "neo4j_upload": {"enabled": False},
                "crawl_graph_upload": {"enabled": True},
            },
        }
    }
    config_file = tmp_path / "quest.yml"
    config_file.write_text(yaml.dump(data), encoding="utf-8")

    with pytest.raises(Exception, match="renamed"):
        load_config(config_file)


def test_quest_config_rejects_removed_step_endpoints(tmp_path: Path) -> None:
    data = {
        "quest": {
            "steps": {
                "neo4j_upload": {"endpoint": "bolt://legacy:7687"},
            },
        }
    }
    config_file = tmp_path / "quest.yml"
    config_file.write_text(yaml.dump(data), encoding="utf-8")

    with pytest.warns(DeprecationWarning), pytest.raises(Exception):
        load_config(config_file)


# -- Quest pipeline unit tests -----------------------------------------------


def test_build_tasks_all_enabled() -> None:
    cfg = QuestFileConfig()
    # Several steps default to disabled — flip them on so the assertion
    # below exercises every step in STEP_NAMES (the "all enabled" contract).
    cfg.quest.steps.frontier_extend.enabled = True
    cfg.quest.steps.citation_counts.enabled = True
    cfg.quest.steps.apply_grimoire_projects.enabled = True
    cfg.quest.steps.archive_outputs.enabled = True
    tasks = build_tasks(cfg)
    assert [t.name for t in tasks] == list(STEP_NAMES)


def test_every_registered_step_has_a_config_block() -> None:
    """The runner looks step configs up by name on ``quest.steps``."""
    from open_pulse.pipeline.config import StepConfig, StepsConfig

    steps = StepsConfig()
    assert set(STEP_NAMES) == set(StepsConfig.model_fields)
    for name in STEP_NAMES:
        assert isinstance(getattr(steps, name), StepConfig)


def test_build_tasks_skips_disabled() -> None:
    cfg = QuestFileConfig()
    cfg.quest.steps.crawler.enabled = False
    cfg.quest.steps.sparql_upload.enabled = False

    tasks = build_tasks(cfg)
    names = [t.name for t in tasks]
    assert "crawler" not in names
    assert "sparql_upload" not in names
    assert "crawl_graph_upload" in names
    assert "metadata_extractor" in names


def _noop_step(_ctx: dict[str, object]) -> None:
    """No-op stand-in for steps whose real impl needs network/state in tests."""


def _default_config(tmp_path: Path) -> Path:
    """Write a quest YAML that takes every default.

    ``load_config`` raises on a missing file (it no longer falls back to an
    empty default pipeline), so tests wanting the defaults need a real file.
    """
    config_file = tmp_path / "quest.yml"
    config_file.write_text(yaml.dump({"quest": {}}), encoding="utf-8")
    return config_file


def test_pipeline_runs_all_steps(tmp_path: Path) -> None:
    with patch.dict(
        "open_pulse.pipeline.runner.STEP_REGISTRY",
        {
            "crawler": _noop_step,
            "crawl_graph_upload": _noop_step,
            "metadata_extractor": _noop_step,
            "sparql_upload": _noop_step,
        },
    ):
        completed = run_pipeline(
            _default_config(tmp_path),
            checkpoint_dir=tmp_path,
        )
    assert completed == ("crawler", "crawl_graph_upload", "metadata_extractor", "sparql_upload")


def test_pipeline_resumes_from_checkpoint(tmp_path: Path) -> None:
    checkpoint = tmp_path / "default-quest.json"
    checkpoint.write_text(
        json.dumps({"completed_tasks": ["crawler", "crawl_graph_upload"]}),
        encoding="utf-8",
    )

    with patch.dict(
        "open_pulse.pipeline.runner.STEP_REGISTRY",
        {
            "crawler": _noop_step,
            "crawl_graph_upload": _noop_step,
            "metadata_extractor": _noop_step,
            "sparql_upload": _noop_step,
        },
    ):
        completed = run_pipeline(
            _default_config(tmp_path),
            resume=True,
            checkpoint_dir=tmp_path,
        )
    assert completed == (
        "crawler",
        "crawl_graph_upload",
        "metadata_extractor",
        "sparql_upload",
    )


def test_pipeline_retry_on_transient_failure(tmp_path: Path) -> None:
    call_count = 0

    def flaky(_ctx: dict[str, object]) -> None:
        nonlocal call_count
        call_count += 1
        if call_count < 2:
            raise RuntimeError("transient")

    data = {
        "quest": {
            "name": "retry-test",
            "retry": {"max_attempts": 3, "backoff_seconds": 0},
            "steps": {
                "crawler": {"enabled": False},
                "crawl_graph_upload": {"enabled": False},
                "metadata_extractor": {"enabled": False},
            },
        }
    }
    config_file = tmp_path / "quest.yml"
    config_file.write_text(yaml.dump(data), encoding="utf-8")

    with patch(
        "open_pulse.pipeline.runner.STEP_REGISTRY",
        {"crawler": flaky, "crawl_graph_upload": flaky, "metadata_extractor": flaky, "sparql_upload": flaky},
    ):
        completed = run_pipeline(config_file, checkpoint_dir=tmp_path)

    assert "sparql_upload" in completed
    assert call_count == 2


def test_single_step_runs_successfully(tmp_path: Path) -> None:
    with patch.dict(
        "open_pulse.pipeline.runner.STEP_REGISTRY",
        {"crawler": _noop_step},
    ):
        run_single_step(_default_config(tmp_path), "crawler")


def test_single_step_accepts_the_old_neo4j_upload_name(tmp_path: Path) -> None:
    ran: list[str] = []
    with patch.dict(
        "open_pulse.pipeline.runner.STEP_REGISTRY",
        {"crawl_graph_upload": lambda ctx: ran.append(str(ctx["step_name"]))},
    ):
        run_single_step(_default_config(tmp_path), "neo4j_upload")
    assert ran == ["crawl_graph_upload"]


def test_single_step_unknown_raises() -> None:
    with pytest.raises(ValueError, match="Unknown step"):
        run_single_step(Path("quest.yml"), "nonexistent")


def test_pipeline_closes_services_on_success(tmp_path: Path) -> None:
    data = {
        "quest": {
            "steps": {
                "crawler": {"enabled": False},
                "crawl_graph_upload": {"enabled": False},
                "metadata_extractor": {"enabled": False},
                "sparql_upload": {"enabled": False},
            }
        }
    }
    config_file = tmp_path / "quest.yml"
    config_file.write_text(yaml.dump(data), encoding="utf-8")

    services = MagicMock()
    with patch(
        "open_pulse.pipeline.runner.ServiceContainer.from_quest_config",
        return_value=services,
    ):
        run_pipeline(config_file, checkpoint_dir=tmp_path)

    services.close_all.assert_called_once()


def test_pipeline_closes_services_on_failure(tmp_path: Path) -> None:
    data = {
        "quest": {
            "steps": {
                "crawler": {"enabled": True},
                "crawl_graph_upload": {"enabled": False},
                "metadata_extractor": {"enabled": False},
                "sparql_upload": {"enabled": False},
            }
        }
    }
    config_file = tmp_path / "quest.yml"
    config_file.write_text(yaml.dump(data), encoding="utf-8")

    services = MagicMock()

    def fail(_ctx: dict[str, object]) -> None:
        raise RuntimeError("boom")

    with (
        patch(
            "open_pulse.pipeline.runner.ServiceContainer.from_quest_config",
            return_value=services,
        ),
        patch(
            "open_pulse.pipeline.runner.STEP_REGISTRY",
            {
                "crawler": fail,
                "crawl_graph_upload": fail,
                "metadata_extractor": fail,
                "sparql_upload": fail,
            },
        ),
        pytest.raises(Exception),
    ):
        run_pipeline(config_file, checkpoint_dir=tmp_path)

    services.close_all.assert_called_once()


def test_single_step_closes_services(tmp_path: Path) -> None:
    services = MagicMock()
    with (
        patch(
            "open_pulse.pipeline.runner.ServiceContainer.from_quest_config",
            return_value=services,
        ),
        patch(
            "open_pulse.pipeline.runner.STEP_REGISTRY",
            {"crawler": lambda _ctx: None},
        ),
    ):
        run_single_step(_default_config(tmp_path), "crawler")

    services.close_all.assert_called_once()


def test_runner_injects_step_config_into_context(tmp_path: Path) -> None:
    captured: dict[str, object] = {}

    def capture(ctx: dict[str, object]) -> None:
        captured.update(ctx)

    data = {
        "quest": {
            "steps": {
                "crawler": {
                    "enabled": True,
                    "output_dir": "data/crawler-json",
                },
                "crawl_graph_upload": {"enabled": False},
                "metadata_extractor": {"enabled": False},
                "sparql_upload": {"enabled": False},
            }
        }
    }
    config_file = tmp_path / "quest.yml"
    config_file.write_text(yaml.dump(data), encoding="utf-8")

    with patch("open_pulse.pipeline.runner.STEP_REGISTRY", {"crawler": capture}):
        run_single_step(config_file, "crawler")

    assert captured["step_name"] == "crawler"
    step_cfg = captured["step_config"]
    assert isinstance(step_cfg, dict)
    assert step_cfg["output_dir"] == "data/crawler-json"


def test_crawl_graph_upload_step_requires_services_context() -> None:
    with pytest.raises(RuntimeError, match="ServiceContainer"):
        run_crawl_graph_upload({})


def test_sparql_upload_step_requires_services_context() -> None:
    with pytest.raises(RuntimeError, match="ServiceContainer"):
        run_sparql_upload({})


def test_service_container_close_all_is_safe() -> None:
    """ServiceContainer.close_all() shouldn't raise on a fresh container."""
    from open_pulse.services.metadata_extractor import MetadataExtractorService

    services = ServiceContainer(
        sparql_store=SparqlStoreService(endpoint="http://localhost:7878"),
        crawler=CrawlerService(
            endpoint="http://localhost:8000",
            api_token_env="CRAWLER_API_TOKEN",
        ),
        metadata_extractor=MetadataExtractorService(endpoint="http://localhost:1234"),
    )
    services.close_all()


# -- Quest CLI command tests -------------------------------------------------


def test_quest_start_runs_pipeline() -> None:
    with patch(
        "open_pulse.commands.quest.run_pipeline",
        return_value=("crawler", "crawl_graph_upload", "metadata_extractor", "sparql_upload"),
    ):
        result = runner.invoke(app, ["quest", "start"])
    assert result.exit_code == 0
    assert "Pipeline finished" in result.output
    assert "4 step(s)" in result.output


def test_quest_start_with_resume_flag() -> None:
    with patch(
        "open_pulse.commands.quest.run_pipeline",
        return_value=("crawler", "crawl_graph_upload", "metadata_extractor", "sparql_upload"),
    ) as mock_run:
        result = runner.invoke(app, ["quest", "start", "--resume"])

    assert result.exit_code == 0
    mock_run.assert_called_once()
    _, kwargs = mock_run.call_args
    assert kwargs.get("resume") is True


def test_quest_start_with_custom_config(tmp_path: Path) -> None:
    cfg = tmp_path / "custom.yml"
    cfg.write_text("quest:\n  name: custom\n", encoding="utf-8")

    with patch(
        "open_pulse.commands.quest.run_pipeline",
        return_value=("crawler",),
    ) as mock_run:
        result = runner.invoke(app, ["quest", "start", "--config", str(cfg)])

    assert result.exit_code == 0
    call_args = mock_run.call_args
    assert str(call_args[0][0]) == str(cfg)


def test_quest_start_pipeline_failure_propagates() -> None:
    with patch(
        "open_pulse.commands.quest.run_pipeline",
        side_effect=RuntimeError("pipeline exploded"),
    ):
        result = runner.invoke(app, ["quest", "start"])
    assert result.exit_code != 0


def test_quest_run_step_executes() -> None:
    with patch("open_pulse.commands.quest.run_single_step"):
        result = runner.invoke(app, ["quest", "run-step", "crawler"])
    assert result.exit_code == 0
    assert "completed successfully" in result.output


def test_quest_run_step_unknown_errors() -> None:
    with patch(
        "open_pulse.commands.quest.run_single_step",
        side_effect=ValueError("Unknown step: 'foo'"),
    ):
        result = runner.invoke(app, ["quest", "run-step", "foo"])
    assert result.exit_code == 1
    assert "Unknown step" in result.output


def test_quest_list_steps() -> None:
    result = runner.invoke(app, ["quest", "list-steps"])
    assert result.exit_code == 0
    for name in STEP_NAMES:
        assert name in result.output
