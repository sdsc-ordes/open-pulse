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
