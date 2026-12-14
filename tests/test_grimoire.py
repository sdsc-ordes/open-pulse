"""Tests for grimoire-related commands and supporting modules."""

from __future__ import annotations

import builtins
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

from typer.testing import CliRunner

from open_pulse.cli import app

runner = CliRunner()

_original_import = builtins.__import__


# -- CLI command tests -------------------------------------------------------


def _import_without_streamlit(name: str, *args: object, **kwargs: object) -> object:
    """Helper to simulate missing streamlit."""
    if name == "streamlit":
        raise ImportError("No module named 'streamlit'")
    return _original_import(name, *args, **kwargs)


def test_grimoire_ui_missing_streamlit_exits_1() -> None:
    with patch.dict("sys.modules", {"streamlit": None}):
        with patch("builtins.__import__", side_effect=_import_without_streamlit):
            result = runner.invoke(app, ["gui", "grimoire"])
    assert result.exit_code == 1
    assert "Streamlit" in result.output


def test_grimoire_ui_launches_streamlit() -> None:
    mock_streamlit = MagicMock()
    with (
        patch.dict("sys.modules", {"streamlit": mock_streamlit}),
        patch(
            "open_pulse.gui.grimoire_streamlit.launch_streamlit",
        ) as mock_launch,
    ):
        result = runner.invoke(app, ["gui", "grimoire"])
    assert result.exit_code == 0
    mock_launch.assert_called_once()


def test_placeholder_grimoire_commands_are_gone() -> None:
    """``prepare-config`` (wrote ``{}``) and ``install-watcher`` (cron script
    ending in a placeholder) were removed; ``apply`` is the real command."""
    result = runner.invoke(app, ["services", "grimoire", "--help"])
    assert result.exit_code == 0
    assert "apply" in result.output
    assert "prepare-config" not in result.output
    assert "install-watcher" not in result.output


# -- Utility unit tests ------------------------------------------------------


def test_sparql_generate_config_empty_repos(tmp_path: Path) -> None:
    from open_pulse.utils.grimoire.sparql_config import generate_config

    out = generate_config(output=tmp_path / "projects.json")
    assert out.is_file()
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data == {}


def test_sparql_build_projects_json() -> None:
    from open_pulse.utils.grimoire.sparql_config import _build_projects_json

    repos = [
        {"name": "alpha", "repo": "https://github.com/org/alpha"},
        {"name": "beta", "repo": "https://github.com/org/beta"},
    ]
    result = _build_projects_json(repos)
    assert result == {
        "alpha": {"git": ["https://github.com/org/alpha"]},
        "beta": {"git": ["https://github.com/org/beta"]},
    }
