"""Intent tests for what a CHAOSS metric card *shows*: labels, summaries,
the "How values combine" footer, example pills and the reproduce recipes.

The golden snapshots (``test_chaoss_metrics_golden.py``) pin every byte of
every metric's output; they do not say which properties matter. Each test
here states one such property, against the same deterministic fake backends.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from test_chaoss_metrics_golden import (  # noqa: E402 — sets HUB_AUTH on import
    BASE,
    FULL,
    SCENARIOS,
    SLUGS,
    FakeBackends,
    _freeze_time,
)

from open_pulse.gui.hub.chaoss import metrics as metrics_mod  # noqa: E402


def _run(
    slug: str,
    scenario: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    tweak: Any = None,
) -> metrics_mod.MetricResult:
    """Compute one metric against the golden fakes. ``tweak(fake)`` may
    adjust the fake before it is installed (e.g. wrap one backend)."""
    mode, window_days = SCENARIOS[scenario]
    data_root = tmp_path / f"{slug}-{scenario}"
    data_root.mkdir(parents=True)
    fake = FakeBackends(mode, data_root)
    if tweak is not None:
        tweak(fake)
    with monkeypatch.context() as mp:
        fake.install(mp)
        _freeze_time(mp)
        metrics_mod._origin_forms_cache.clear()
        try:
            spec = metrics_mod.spec_for(slug)
            assert spec is not None
            return spec.compute(FULL, BASE, window_days)
        finally:
            metrics_mod._origin_forms_cache.clear()


# ── "How values combine" footer ──────────────────────────────────────────


@pytest.mark.parametrize("slug", SLUGS)
def test_unification_is_on_every_return_path(
    slug: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A metric that explains how its values combine must do so on every
    path. The footer used to be set on the empty / no-data returns only, so
    it vanished exactly when the card had a number to explain."""
    shown = {
        scenario: bool(_run(slug, scenario, monkeypatch, tmp_path).unification)
        for scenario in SCENARIOS
    }
    if any(shown.values()):
        missing = sorted(s for s, has in shown.items() if not has)
        assert not missing, f"{slug}: no unification text in {missing}"


@pytest.mark.parametrize("slug", SLUGS)
def test_unification_on_empty_path_implies_data_path(
    slug: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    empty = _run(slug, "empty", monkeypatch, tmp_path)
    data = _run(slug, "data", monkeypatch, tmp_path)
    if empty.unification:
        assert data.unification, slug


# ── technical_fork: the label names the store the number came from ───────


def test_technical_fork_label_names_github_when_sparql_answers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = _run("technical_fork", "data", monkeypatch, tmp_path)
    assert result.label == "forks (GitHub-reported)"
    assert result.secondary.startswith(f"GitHub-reported: {result.value}")


def test_technical_fork_label_names_the_graph_on_neo4j_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """No ``pulse:githubRepoForks`` triple → the headline is the Neo4j
    observed-fork count and must not be labelled GitHub-reported."""

    def no_fork_triple(fake: FakeBackends) -> None:
        answer = fake.sparql_select
        fake.sparql_select = lambda q: (  # type: ignore[method-assign]
            [] if "githubRepoForks" in q else answer(q)
        )

    result = _run("technical_fork", "data", monkeypatch, tmp_path, no_fork_triple)
    assert result.value.isdigit()
    assert result.secondary == f"in graph: {result.value}"
    assert "GitHub" not in result.label
    assert result.label == "forks (observed in graph)"


# ── Example pills: every metric emits the shape the card template reads ──

_CARD_TEMPLATE = (
    Path(metrics_mod.__file__).resolve().parents[2]
    / "templates/chaoss/_metric_card_body.html"
)


def test_card_template_reads_label_detail_source() -> None:
    """The contract the next test relies on, read off the template itself."""
    html = _CARD_TEMPLATE.read_text(encoding="utf-8")
    for field in ("ex.source", "ex.label", "ex.detail"):
        assert field in html, field


@pytest.mark.parametrize("scenario", ["data", "sparse"])
@pytest.mark.parametrize("slug", SLUGS)
def test_examples_have_the_shape_the_card_renders(
    slug: str, scenario: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``upstream_dependencies`` and ``docs_discoverability`` used to emit
    ``{"dependency": …}`` / ``{"signal": …, "present": …}`` — the card
    rendered one empty pill per row."""
    for ex in _run(slug, scenario, monkeypatch, tmp_path).examples:
        assert ex.get("label"), (slug, ex)
        assert ex.get("source"), (slug, ex)
        assert isinstance(ex.get("detail"), str), (slug, ex)


def test_reshaped_examples_keep_their_original_keys(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    deps = _run("upstream_dependencies", "data", monkeypatch, tmp_path).examples
    assert deps and all(ex["dependency"] == ex["label"] for ex in deps)

    docs = _run("docs_discoverability", "data", monkeypatch, tmp_path).examples
    assert [ex["signal"] for ex in docs] == [ex["label"] for ex in docs]
    assert {ex["present"] for ex in docs} <= {"yes", "no"}
    assert all(
        ex["detail"] == ("present" if ex["present"] == "yes" else "missing")
        for ex in docs
    )
