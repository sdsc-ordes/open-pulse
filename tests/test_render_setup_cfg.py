"""Tests for the ``prepare-grimoire-config`` init script.

The script is not part of the package (it is bind-mounted into a plain
``python:alpine`` container), so it is loaded from its path.
"""

from __future__ import annotations

import configparser
import importlib.util
import os
import stat
from pathlib import Path
from types import ModuleType

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[1]
_GRIMOIRE_DIR = _REPO_ROOT / "infra" / "open-pulse-stack" / "grimoirelab"
_SCRIPT = _GRIMOIRE_DIR / "python-scripts" / "render_setup_cfg.py"
_TEMPLATE = _GRIMOIRE_DIR / "config" / "setup.cfg.template"


@pytest.fixture(scope="module")
def script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("render_setup_cfg", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the script at a temp template / seed / output dir."""
    template = tmp_path / "setup.cfg.template"
    template.write_text(
        "[es_collection]\nurl = ${ES_COLLECTION_URL}\n"
        "[es_enrichment]\nurl = ${ES_ENRICHMENT_URL}\n",
        encoding="utf-8",
    )
    seed = tmp_path / "seed-projects.json"
    seed.write_text('{"seed": {}}', encoding="utf-8")
    out = tmp_path / "out"
    monkeypatch.setenv("SETUP_CFG_TEMPLATE_PATH", str(template))
    monkeypatch.setenv("PROJECTS_JSON_PATH", str(seed))
    monkeypatch.setenv("RENDERED_CONFIG_DIR", str(out))
    # Own the file as ourselves so no chown is attempted in the test.
    monkeypatch.setenv("SETUP_CFG_OWNER", f"{os.geteuid()}:{os.getegid()}")
    for var in (
        "ES_COLLECTION_URL",
        "ES_ENRICHMENT_URL",
        "OPENSEARCH_URL",
        "OPENSEARCH_USERNAME",
        "OPENSEARCH_PASSWORD",
        "PROJECTS_JSON_FORCE_SEED",
    ):
        monkeypatch.delenv(var, raising=False)
    return out


# -- projects.json: seed only -------------------------------------------------


def test_seeds_projects_json_when_absent(script: ModuleType, env: Path) -> None:
    assert script._render() == 0
    assert (env / "projects.json").read_text(encoding="utf-8") == '{"seed": {}}'


def test_seeds_projects_json_when_empty(script: ModuleType, env: Path) -> None:
    env.mkdir()
    (env / "projects.json").write_text("", encoding="utf-8")
    assert script._render() == 0
    assert (env / "projects.json").read_text(encoding="utf-8") == '{"seed": {}}'


def test_keeps_live_projects_json(script: ModuleType, env: Path) -> None:
    """The applier-managed live file must survive a re-render."""
    env.mkdir()
    live = '{"live": {"git": ["https://example.org/r.git"]}}'
    (env / "projects.json").write_text(live, encoding="utf-8")

    assert script._render() == 0
    assert script._render() == 0  # and stays put on every later start

    assert (env / "projects.json").read_text(encoding="utf-8") == live
    assert list(env.glob("projects.json.bak-*")) == []
    # setup.cfg is still re-rendered alongside it.
    assert (env / "setup.cfg").is_file()


def test_force_seed_overwrites_and_keeps_a_backup(
    script: ModuleType, env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env.mkdir()
    live = '{"live": {}}'
    (env / "projects.json").write_text(live, encoding="utf-8")
    monkeypatch.setenv("PROJECTS_JSON_FORCE_SEED", "1")

    assert script._render() == 0

    assert (env / "projects.json").read_text(encoding="utf-8") == '{"seed": {}}'
    backups = list(env.glob("projects.json.bak-*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == live


# -- setup.cfg: permissions + URL encoding ------------------------------------


def test_setup_cfg_is_written_0600(script: ModuleType, env: Path) -> None:
    assert script._render() == 0
    assert stat.S_IMODE((env / "setup.cfg").stat().st_mode) == 0o600
    # Re-rendering over an existing world-readable file tightens it too.
    (env / "setup.cfg").chmod(0o644)
    assert script._render() == 0
    assert stat.S_IMODE((env / "setup.cfg").stat().st_mode) == 0o600
    assert [p.name for p in env.iterdir() if p.name.startswith(".")] == []


def test_setup_cfg_falls_back_to_0644_when_chown_impossible(
    script: ModuleType, env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not root and not the Mordred uid: readable beats unreadable."""
    monkeypatch.setenv("SETUP_CFG_OWNER", "54321:54321")

    def deny(*_a: object, **_k: object) -> None:
        raise PermissionError("chown not permitted")

    monkeypatch.setattr(script.os, "chown", deny)
    monkeypatch.setattr(script.os, "geteuid", lambda: 4242)

    assert script._render() == 0
    assert stat.S_IMODE((env / "setup.cfg").stat().st_mode) == 0o644


def test_setup_cfg_chowned_to_mordred_uid_when_root(
    script: ModuleType, env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SETUP_CFG_OWNER", "1000:1000")
    calls: list[tuple[int, int]] = []
    monkeypatch.setattr(script.os, "geteuid", lambda: 0)
    monkeypatch.setattr(script.os, "getegid", lambda: 0)
    monkeypatch.setattr(
        script.os, "chown", lambda _p, uid, gid: calls.append((uid, gid))
    )

    assert script._render() == 0

    assert calls == [(1000, 1000)]
    assert stat.S_IMODE((env / "setup.cfg").stat().st_mode) == 0o600


def test_opensearch_credentials_are_url_encoded(
    script: ModuleType, env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENSEARCH_URL", "https://opensearch-node1:9200")
    monkeypatch.setenv("OPENSEARCH_USERNAME", "ad min")
    monkeypatch.setenv("OPENSEARCH_PASSWORD", "p@ss:w/rd#1?%")

    assert script._build_es_url() == (
        "https://ad%20min:p%40ss%3Aw%2Frd%231%3F%25@opensearch-node1:9200"
    )

    assert script._render() == 0
    # sirmordred reads the file with an interpolating ConfigParser: the
    # value it gets back must be the percent-encoded URL, verbatim.
    parser = configparser.ConfigParser()
    parser.read(env / "setup.cfg")
    expected = "https://ad%20min:p%40ss%3Aw%2Frd%231%3F%25@opensearch-node1:9200"
    assert dict(parser.items("es_collection"))["url"] == expected
    assert dict(parser.items("es_enrichment"))["url"] == expected


def test_es_url_without_credentials_is_untouched(
    script: ModuleType, env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENSEARCH_URL", "https://opensearch-node1:9200")
    assert script._build_es_url() == "https://opensearch-node1:9200"


# -- the committed template ---------------------------------------------------


def test_template_studies_lists_are_single_line() -> None:
    """sirmordred splits ``[a, b]`` on commas only — a wrapped list leaves a
    newline in the study name and aborts the enrichment."""
    lines = _TEMPLATE.read_text(encoding="utf-8").splitlines()
    for i, line in enumerate(lines, start=1):
        if line.startswith("studies"):
            value = line.split("=", 1)[1].strip()
            assert value.startswith("[") and value.endswith("]"), (
                f"setup.cfg.template:{i}: studies list must open and close "
                f"on one line: {line!r}"
            )


def test_template_studies_reference_defined_sections() -> None:
    parser = configparser.ConfigParser()
    parser.read(_TEMPLATE)
    for section in parser.sections():
        if not parser.has_option(section, "studies"):
            continue
        raw = parser.get(section, "studies", raw=True).strip("[]")
        for study in filter(None, (s.strip() for s in raw.split(","))):
            assert parser.has_section(study), f"[{section}] → missing [{study}]"
