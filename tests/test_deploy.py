"""Tests for the ``deploy`` command group."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

from typer.testing import CliRunner

from open_pulse.cli import app
from open_pulse.commands import deploy as deploy_mod

runner = CliRunner()


def test_deploy_up_no_docker_exits_1() -> None:
    with patch.object(deploy_mod, "_docker_available", return_value=False):
        result = runner.invoke(app, ["deploy", "up", "--profile", "default"])
    assert result.exit_code == 1
    assert "Docker" in result.output


def test_deploy_up_with_profile_flag(tmp_path: Path) -> None:
    compose_file = tmp_path / "infra" / "open-pulse-stack" / "docker-compose.yml"
    compose_file.parent.mkdir(parents=True, exist_ok=True)
    compose_file.write_text("services: {}", encoding="utf-8")
    env_file = tmp_path / ".env"
    env_file.write_text("FOO=bar", encoding="utf-8")

    with (
        patch.object(deploy_mod, "_docker_available", return_value=True),
        patch.object(deploy_mod, "_find_project_root", return_value=tmp_path),
        patch("subprocess.run", return_value=MagicMock(returncode=0)) as mock_run,
    ):
        result = runner.invoke(app, ["deploy", "up", "--profile", "sparql"])

    assert result.exit_code == 0
    cmd = mock_run.call_args[0][0]
    assert "--profile" in cmd
    assert "sparql" in cmd
    assert "up" in cmd
    assert "-d" in cmd


def test_deploy_up_creates_env_from_template(tmp_path: Path) -> None:
    compose_file = tmp_path / "infra" / "open-pulse-stack" / "docker-compose.yml"
    compose_file.parent.mkdir(parents=True, exist_ok=True)
    compose_file.write_text("services: {}", encoding="utf-8")
    (tmp_path / "infra" / ".env.example").write_text("A=1\nB=2\n", encoding="utf-8")

    with (
        patch.object(deploy_mod, "_docker_available", return_value=True),
        patch.object(deploy_mod, "_find_project_root", return_value=tmp_path),
        patch("subprocess.run", return_value=MagicMock(returncode=0)),
    ):
        result = runner.invoke(app, ["deploy", "up", "--profile", "default"])

    assert result.exit_code == 0
    created = tmp_path / "infra" / ".env"
    assert created.is_file()
    assert created.read_text(encoding="utf-8") == "A=1\nB=2\n"


def test_deploy_up_with_compose_override_files(tmp_path: Path) -> None:
    compose_file = tmp_path / "infra" / "open-pulse-stack" / "docker-compose.yml"
    compose_file.parent.mkdir(parents=True, exist_ok=True)
    compose_file.write_text("services: {}", encoding="utf-8")
    override = tmp_path / "docker-compose.override.yml"
    override.write_text("services: {}", encoding="utf-8")
    env_file = tmp_path / ".env"
    env_file.write_text("FOO=bar", encoding="utf-8")

    with (
        patch.object(deploy_mod, "_docker_available", return_value=True),
        patch.object(deploy_mod, "_find_project_root", return_value=tmp_path),
        patch("subprocess.run", return_value=MagicMock(returncode=0)) as mock_run,
    ):
        result = runner.invoke(
            app,
            ["deploy", "up", "--profile", "default", "--file", str(override)],
        )

    assert result.exit_code == 0
    cmd = mock_run.call_args[0][0]
    assert "-f" in cmd
    assert str(override) in cmd


def test_deploy_up_with_cli_includes_cli_compose_file(tmp_path: Path) -> None:
    compose_file = tmp_path / "infra" / "open-pulse-stack" / "docker-compose.yml"
    compose_file.parent.mkdir(parents=True, exist_ok=True)
    compose_file.write_text("services: {}", encoding="utf-8")
    env_file = tmp_path / ".env"
    env_file.write_text("FOO=bar", encoding="utf-8")

    with (
        patch.object(deploy_mod, "_docker_available", return_value=True),
        patch.object(deploy_mod, "_find_project_root", return_value=tmp_path),
        patch("subprocess.run", return_value=MagicMock(returncode=0)) as mock_run,
    ):
        result = runner.invoke(
            app,
            ["deploy", "up", "--profile", "default", "--with-cli"],
        )

    assert result.exit_code == 0
    cmd = mock_run.call_args[0][0]
    assert "-f" in cmd
    assert str(tmp_path / "infra" / "open-pulse-stack" / "docker-compose.cli.yml") in cmd


def test_deploy_down_runs_compose_down(tmp_path: Path) -> None:
    compose_file = tmp_path / "infra" / "open-pulse-stack" / "docker-compose.yml"
    compose_file.parent.mkdir(parents=True, exist_ok=True)
    compose_file.write_text("services: {}", encoding="utf-8")

    with (
        patch.object(deploy_mod, "_docker_available", return_value=True),
        patch.object(deploy_mod, "_find_project_root", return_value=tmp_path),
        patch("subprocess.run", return_value=MagicMock(returncode=0)) as mock_run,
    ):
        result = runner.invoke(app, ["deploy", "down"])

    assert result.exit_code == 0
    cmd = mock_run.call_args[0][0]
    assert "down" in cmd


def test_deploy_down_with_volumes_flag(tmp_path: Path) -> None:
    compose_file = tmp_path / "infra" / "open-pulse-stack" / "docker-compose.yml"
    compose_file.parent.mkdir(parents=True, exist_ok=True)
    compose_file.write_text("services: {}", encoding="utf-8")

    with (
        patch.object(deploy_mod, "_docker_available", return_value=True),
        patch.object(deploy_mod, "_find_project_root", return_value=tmp_path),
        patch("subprocess.run", return_value=MagicMock(returncode=0)) as mock_run,
    ):
        result = runner.invoke(app, ["deploy", "down", "--volumes"])

    assert result.exit_code == 0
    cmd = mock_run.call_args[0][0]
    assert "down" in cmd
    assert "--volumes" in cmd


def test_deploy_down_with_cli_includes_cli_compose_file(tmp_path: Path) -> None:
    compose_file = tmp_path / "infra" / "open-pulse-stack" / "docker-compose.yml"
    compose_file.parent.mkdir(parents=True, exist_ok=True)
    compose_file.write_text("services: {}", encoding="utf-8")

    with (
        patch.object(deploy_mod, "_docker_available", return_value=True),
        patch.object(deploy_mod, "_find_project_root", return_value=tmp_path),
        patch("subprocess.run", return_value=MagicMock(returncode=0)) as mock_run,
    ):
        result = runner.invoke(app, ["deploy", "down", "--with-cli"])

    assert result.exit_code == 0
    cmd = mock_run.call_args[0][0]
    assert str(tmp_path / "infra" / "open-pulse-stack" / "docker-compose.cli.yml") in cmd


def test_deploy_down_no_docker_exits_1() -> None:
    with patch.object(deploy_mod, "_docker_available", return_value=False):
        result = runner.invoke(app, ["deploy", "down"])
    assert result.exit_code == 1
    assert "Docker" in result.output


def test_deploy_ps_runs_compose_ps(tmp_path: Path) -> None:
    compose_file = tmp_path / "infra" / "open-pulse-stack" / "docker-compose.yml"
    compose_file.parent.mkdir(parents=True, exist_ok=True)
    compose_file.write_text("services: {}", encoding="utf-8")

    with (
        patch.object(deploy_mod, "_docker_available", return_value=True),
        patch.object(deploy_mod, "_find_project_root", return_value=tmp_path),
        patch("subprocess.run", return_value=MagicMock(returncode=0)) as mock_run,
    ):
        result = runner.invoke(app, ["deploy", "ps"])

    assert result.exit_code == 0
    cmd = mock_run.call_args[0][0]
    assert "ps" in cmd


def test_deploy_ps_with_cli_includes_cli_compose_file(tmp_path: Path) -> None:
    compose_file = tmp_path / "infra" / "open-pulse-stack" / "docker-compose.yml"
    compose_file.parent.mkdir(parents=True, exist_ok=True)
    compose_file.write_text("services: {}", encoding="utf-8")

    with (
        patch.object(deploy_mod, "_docker_available", return_value=True),
        patch.object(deploy_mod, "_find_project_root", return_value=tmp_path),
        patch("subprocess.run", return_value=MagicMock(returncode=0)) as mock_run,
    ):
        result = runner.invoke(app, ["deploy", "ps", "--with-cli"])

    assert result.exit_code == 0
    cmd = mock_run.call_args[0][0]
    assert str(tmp_path / "infra" / "open-pulse-stack" / "docker-compose.cli.yml") in cmd


def test_deploy_ps_no_docker_exits_1() -> None:
    with patch.object(deploy_mod, "_docker_available", return_value=False):
        result = runner.invoke(app, ["deploy", "ps"])
    assert result.exit_code == 1
    assert "Docker" in result.output


# ── compose identity: project directory, project name, data paths ──────────


def _ps_result(stdout: str) -> MagicMock:
    return MagicMock(returncode=0, stdout=stdout)


def test_compose_base_cmd_uses_compose_dir_as_project_directory(
    tmp_path: Path,
) -> None:
    """Relative paths in the compose files are relative to their own dir."""
    with patch.object(deploy_mod, "_compose_project_name", return_value="open-pulse"):
        cmd = deploy_mod._compose_base_cmd(tmp_path, [], [])

    assert cmd[cmd.index("--project-directory") + 1] == str(
        tmp_path / "infra" / "open-pulse-stack"
    )


def test_compose_project_name_env_override(monkeypatch) -> None:
    monkeypatch.setenv("OPEN_PULSE_COMPOSE_PROJECT", "custom")
    with patch("subprocess.run") as mock_run:
        assert deploy_mod._compose_project_name() == "custom"
    mock_run.assert_not_called()


def test_compose_project_name_adopts_existing_raw_compose_stack(monkeypatch) -> None:
    monkeypatch.delenv("OPEN_PULSE_COMPOSE_PROJECT", raising=False)

    def fake_run(cmd, **_kwargs):
        owns = cmd[-1].endswith("=open-pulse-stack")
        return _ps_result("abc123\n" if owns else "")

    with patch("subprocess.run", side_effect=fake_run):
        assert deploy_mod._compose_project_name() == "open-pulse-stack"


def test_compose_project_name_defaults_when_none_or_ambiguous(monkeypatch) -> None:
    monkeypatch.delenv("OPEN_PULSE_COMPOSE_PROJECT", raising=False)
    with patch("subprocess.run", return_value=_ps_result("")):
        assert deploy_mod._compose_project_name() == "open-pulse"
    with patch("subprocess.run", return_value=_ps_result("abc123\n")):
        assert deploy_mod._compose_project_name() == "open-pulse"
    with patch("subprocess.run", side_effect=FileNotFoundError):
        assert deploy_mod._compose_project_name() == "open-pulse"


def test_compose_env_anchors_data_dir_to_repo_root(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("OPEN_PULSE_DATA_DIR", raising=False)
    monkeypatch.delenv("GRIMOIRE_DATA_DIR", raising=False)
    env_file = tmp_path / ".env"

    # Unset anywhere → the compose files' ``./data`` fallback must not land
    # under infra/open-pulse-stack/.
    env_file.write_text("FOO=bar\n", encoding="utf-8")
    env = deploy_mod._compose_env(tmp_path, [env_file])
    assert env["OPEN_PULSE_DATA_DIR"] == (tmp_path / "data").as_posix()
    assert "GRIMOIRE_DATA_DIR" not in env

    # Relative in the env file → absolutized against the repo root.
    env_file.write_text(
        "OPEN_PULSE_DATA_DIR=./data\nGRIMOIRE_DATA_DIR=data/g\n", encoding="utf-8"
    )
    env = deploy_mod._compose_env(tmp_path, [env_file])
    assert env["OPEN_PULSE_DATA_DIR"] == (tmp_path / "data").resolve().as_posix()
    assert env["GRIMOIRE_DATA_DIR"] == (tmp_path / "data" / "g").resolve().as_posix()

    # Absolute (POSIX or Windows drive) → left for compose to read as-is.
    for value in ("/mnt/big/data", "D:/open-pulse/data"):
        env_file.write_text(f"OPEN_PULSE_DATA_DIR={value}\n", encoding="utf-8")
        assert "OPEN_PULSE_DATA_DIR" not in deploy_mod._compose_env(
            tmp_path, [env_file]
        )


def test_deploy_up_passes_compose_env(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("OPEN_PULSE_DATA_DIR", raising=False)
    compose_file = tmp_path / "infra" / "open-pulse-stack" / "docker-compose.yml"
    compose_file.parent.mkdir(parents=True, exist_ok=True)
    compose_file.write_text("services: {}", encoding="utf-8")
    (tmp_path / "infra" / ".env").write_text("FOO=bar\n", encoding="utf-8")

    with (
        patch.object(deploy_mod, "_docker_available", return_value=True),
        patch.object(deploy_mod, "_find_project_root", return_value=tmp_path),
        patch("subprocess.run", return_value=MagicMock(returncode=0)) as mock_run,
    ):
        result = runner.invoke(app, ["deploy", "up", "--profile", "sparql"])

    assert result.exit_code == 0
    env = mock_run.call_args.kwargs["env"]
    assert env["OPEN_PULSE_DATA_DIR"] == (tmp_path / "data").as_posix()
