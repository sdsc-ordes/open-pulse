"""Intent tests for what a CHAOSS metric card *shows*: labels, summaries,
the "How values combine" footer, example pills and the reproduce recipes.

The golden snapshots (``test_chaoss_metrics_golden.py``) pin every byte of
every metric's output; they do not say which properties matter. Each test
here states one such property, against the same deterministic fake backends.
"""

from __future__ import annotations

import copy
import json
import sys
import types
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from test_chaoss_metrics_golden import (  # noqa: E402 — sets HUB_AUTH on import
    BASE,
    FULL,
    NOW,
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


def _run_python_recipe(
    script: str,
    replies: list[Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> str:
    """Execute a metric's python reproduce recipe with ``requests`` replaced
    by a stub that answers the script's POSTs with ``replies`` in order.
    Returns the headline the script prints (``"<label> = <headline>"``)."""
    pending = iter(replies)

    class _Reply:
        def __init__(self, body: Any) -> None:
            self._body = body

        def raise_for_status(self) -> None:
            return None

        def json(self) -> Any:
            return self._body

    requests = types.ModuleType("requests")
    requests.post = lambda url, json=None, auth=None, timeout=None: _Reply(  # type: ignore[attr-defined]
        next(pending)
    )
    requests_auth = types.ModuleType("requests.auth")
    requests_auth.HTTPBasicAuth = lambda user, password: (user, password)  # type: ignore[attr-defined]
    requests.auth = requests_auth  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "requests", requests)
    monkeypatch.setitem(sys.modules, "requests.auth", requests_auth)
    monkeypatch.setenv("OPENPULSE_TOKEN", "test-token")
    capsys.readouterr()
    exec(compile(script, "<recipe>", "exec"), {"__name__": "__recipe__"})  # noqa: S102
    return capsys.readouterr().out.strip().rsplit(" = ", 1)[1]


def _extract_line(script: str, var: str = "v1") -> str:
    """The line of a recipe that pulls ``var`` out of a response."""
    starts = (f"{var} = ", f"{var}=$(", f"  const {var} = ")
    (line,) = [ln for ln in script.splitlines() if ln.startswith(starts)]
    return line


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


# ── first_response: the recipe follows the metric's field fallback ───────


def _capture_search(fake: FakeBackends, seen: list[dict[str, Any]], edit: Any) -> None:
    """Wrap the fake OpenSearch: ``edit(aggregations)`` each answer in place
    and keep it in ``seen``."""
    answer = fake.os_post

    def os_post(path: str, body: dict[str, Any]) -> dict[str, Any] | None:
        raw = answer(path, body)
        if raw is not None and "aggregations" in raw:
            edit(raw["aggregations"])
            seen.append(raw)
        return raw

    fake.os_post = os_post  # type: ignore[method-assign]


def _only_plain_ttfa_field(aggs: dict[str, Any]) -> None:
    """A GrimoireLab without the bot study: ``…_without_bot`` (field 0) is on
    no document, the plain ``time_to_first_attention`` (field 1) is."""
    if "count_0" in aggs:
        aggs["count_0"]["doc_count"] = 0
        aggs["median_0"]["values"]["50.0"] = None
        aggs["p90_0"]["values"]["90.0"] = None


@pytest.mark.parametrize("edit", [lambda aggs: None, _only_plain_ttfa_field])
def test_first_response_recipe_reads_the_field_the_metric_read(
    edit: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The metric takes the first response-time field that has documents;
    the recipe always read ``median_0`` and printed "—" on the fallback."""
    seen: list[dict[str, Any]] = []
    result = _run(
        "first_response",
        "data",
        monkeypatch,
        tmp_path,
        lambda fake: _capture_search(fake, seen, edit),
    )
    aggs = seen[-1]["aggregations"]
    field = 1 if edit is _only_plain_ttfa_field else 0
    assert result.value == f"{aggs[f'median_{field}']['values']['50.0']:.1f} h"

    # What the console returns for an aggregation-only search.
    reply = {"raw": {"aggregations": aggs}}
    headline = _run_python_recipe(
        result.recipes["python"], [reply], monkeypatch, capsys
    )
    assert headline == result.value


def test_first_response_recipe_fallback_in_bash_and_js(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    recipes = _run("first_response", "data", monkeypatch, tmp_path).recipes
    n_fields = len(metrics_mod._TTFA_FIELDS)
    for lang, count_ref in (
        ("python", "f'count_{i}'"),
        ("bash", '"count_\\($i)"'),
        ("js", "`count_${i}`"),
    ):
        line = _extract_line(recipes[lang])
        assert "median_0" not in line, lang
        assert count_ref in line, lang
        assert f"range({n_fields})" in line or f"i < {n_fields}" in line, lang


# ── project_popularity / technical_fork: recipes apply the metric's ladder ─


def _lit(value: Any) -> dict[str, str]:
    return {"type": "literal", "value": str(value)}


def _graph_answers(
    fake: FakeBackends, *, sparql: Any = None, neo4j: Any = None
) -> None:
    """Replace what the fake SPARQL / Neo4j stores answer. Each callable
    takes the query text and returns rows, or ``None`` to keep the canned
    answer."""
    for name, override in (("sparql_select", sparql), ("neo4j_run", neo4j)):
        if override is None:
            continue
        canned = getattr(fake, name)

        def answer(query: str, *args: Any, _o: Any = override, _c: Any = canned) -> Any:
            rows = _o(query)
            return _c(query, *args) if rows is None else rows

        setattr(fake, name, answer)


@pytest.mark.parametrize(
    ("stars", "forks", "dependents", "headline", "label"),
    [
        (5, 2, 3, "5", "stars"),
        # Zero stars is still the stars headline (``is not None``).
        (0, 7, 3, "0", "stars"),
        (None, 7, 3, "3", "dependents"),
        # The examples query stops at 20 even when the count is higher.
        (None, 7, 37, "37", "dependents"),
        # No stars and no dependents → forks; js used ``stars ?? dependents``
        # and stopped at the number 0.
        (None, 7, 0, "7", "forks"),
        (None, 0, 0, "0", "forks"),
        (None, None, 0, "—", "no popularity signal"),
    ],
)
def test_project_popularity_recipe_selects_like_the_metric(
    stars: int | None,
    forks: int | None,
    dependents: int,
    headline: str,
    label: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    binding = {
        k: _lit(v) for k, v in (("stars", stars), ("forks", forks)) if v is not None
    }
    names = [f"https://github.com/dep/repo-{i}" for i in range(min(dependents, 20))]

    def neo4j(cypher: str) -> list[dict[str, Any]]:
        if "count(DISTINCT dep) AS n" in cypher:
            return [{"n": dependents}]
        return [{"dependent": n} for n in names]

    result = _run(
        "project_popularity",
        "data",
        monkeypatch,
        tmp_path,
        lambda fake: _graph_answers(fake, sparql=lambda q: [binding], neo4j=neo4j),
    )
    assert (result.value, result.label) == (headline, label)

    # The console answers SPARQL / Cypher with positional rows; an unbound
    # OPTIONAL variable is null.
    replies = [
        {"rows": [[binding.get(v, {}).get("value") for v in ("stars", "forks")]]},
        {"rows": [[n] for n in names]},
        {"rows": [[dependents]]},
    ]
    printed = _run_python_recipe(result.recipes["python"], replies, monkeypatch, capsys)
    assert printed == headline
    for script in result.recipes.values():
        assert "RETURN count(DISTINCT dep) AS n" in script


def test_project_popularity_bash_and_js_recipes_keep_unreported_apart_from_zero(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    recipes = _run("project_popularity", "data", monkeypatch, tmp_path).recipes
    # jq: ``// 0`` turned "not reported" into 0, which then read as a value.
    assert "// 0" not in _extract_line(recipes["bash"])
    assert "dependents=$v3" in recipes["bash"]
    assert 'if [ "$stars" != "null" ]; then headline=$stars' in recipes["bash"]
    assert 'elif [ "$dependents" != "0" ]; then headline=$dependents' in recipes["bash"]
    assert 'elif [ "$forks" != "null" ]; then headline=$forks' in recipes["bash"]
    assert "?? dependents" not in recipes["js"]
    assert "const dependents = v3;" in recipes["js"]
    assert "stars !== null ? stars" in recipes["js"]
    assert ": dependents ? dependents" in recipes["js"]
    assert ": forks !== null ? forks" in recipes["js"]


def test_project_popularity_keeps_its_recipes_when_the_stores_are_down(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Deliberate: an unavailable card keeps traces and recipes (see
    ``mark_unavailable``) — the script is how a reader checks the store
    themselves."""
    result = _run("project_popularity", "backend_down", monkeypatch, tmp_path)
    assert result.unavailable and result.value == metrics_mod.UNAVAILABLE_VALUE
    assert set(result.recipes) == {"python", "bash", "js"}


@pytest.mark.parametrize(
    ("github", "in_graph", "headline"),
    [
        (9, 4, "9"),
        # GitHub reporting 0 forks is the headline; the recipes tested
        # truthiness and fell through to the graph count.
        (0, 4, "0"),
        (None, 4, "4"),
    ],
)
def test_technical_fork_recipe_selects_like_the_metric(
    github: int | None,
    in_graph: int,
    headline: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    rows = [] if github is None else [{"forks": _lit(github)}]
    result = _run(
        "technical_fork",
        "data",
        monkeypatch,
        tmp_path,
        lambda fake: _graph_answers(
            fake,
            sparql=lambda q: rows,
            neo4j=lambda c: [{"observed_forks": in_graph}],
        ),
    )
    assert result.value == headline

    replies = [
        {"rows": [[in_graph]]},
        {"rows": [[r["forks"]["value"]] for r in rows]},
    ]
    printed = _run_python_recipe(result.recipes["python"], replies, monkeypatch, capsys)
    assert printed == headline
    assert 'if [ "$v2" != "null" ]; then headline=$v2' in result.recipes["bash"]
    assert "const headline = v2 ?? v1;" in result.recipes["js"]


def test_optional_sparql_int_fragment_is_shared() -> None:
    """The two metrics that tell a reported 0 from "not reported" extract
    it with one fragment, so the three languages cannot drift apart again."""
    from open_pulse.gui.hub.chaoss.metrics import recipes

    frag = recipes._sparql_optional_int(2)
    assert frag["python"].endswith("is not None else None")
    assert frag["bash"] == "(.rows[0][0] | if . == null then null else tonumber end)"
    assert frag["js"].endswith(": null")


# ── Recipes reproduce the card's window, not "now" at run time ───────────


def test_inactive_contributors_recipe_embeds_the_cutoff_the_metric_used(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The recipe computed ``now − window`` when the script ran, so the same
    script counted different people on a later day."""
    seen: list[dict[str, Any]] = []
    result = _run(
        "inactive_contributors",
        "data",
        monkeypatch,
        tmp_path,
        lambda fake: _capture_search(fake, seen, lambda aggs: None),
    )
    window_days = SCENARIOS["data"][1]
    cutoff_ms = int((NOW - timedelta(days=window_days)).timestamp() * 1000)
    assert f"cutoff_ms = {cutoff_ms}  #" in result.recipes["python"]
    assert f"cutoff_ms={cutoff_ms}  #" in result.recipes["bash"]
    assert f"const cutoffMs = {cutoff_ms}; //" in result.recipes["js"]

    # Run whenever: the script has no clock left to read.
    reply = {"raw": {"aggregations": seen[-1]["aggregations"]}}
    printed = _run_python_recipe(result.recipes["python"], [reply], monkeypatch, capsys)
    assert printed == result.value


@pytest.mark.parametrize("slug", SLUGS)
def test_no_recipe_reads_the_clock(
    slug: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    recipes = _run(slug, "data", monkeypatch, tmp_path).recipes or {}
    for lang, script in recipes.items():
        for clock in ("time.time(", "datetime.now(", "utcnow(", "Date.now(", "date +"):
            assert clock not in script, (slug, lang, clock)


# ── OpenSearch recipes send what the /databases console accepts ──────────
#
# The reproduce scripts POST to ``/api/databases/opensearch/query``. Its DSL
# mode wants the target index *inside* the query object and answers 400
# without it; a trace's ``query`` is only the search body. These tests feed
# the payload the recipe builder produces through the real console handler,
# with OpenSearch itself faked.


@pytest.fixture()
def console(monkeypatch: pytest.MonkeyPatch) -> Any:
    """The OpenSearch console handler with its outbound call recorded.
    ``console.send(payload)`` returns the handler's response;
    ``console.upstream`` lists ``(url, body)`` of what it would have sent."""
    from open_pulse.gui.hub.routes import databases

    upstream: list[tuple[str, Any]] = []

    class _Response:
        status_code = 200
        text = ""

        def json(self) -> dict[str, Any]:
            return {"hits": {"total": {"value": 0}, "hits": []}}

    def fake_post(url: str, *, json: Any = None, **kw: Any) -> _Response:
        upstream.append((url, json))
        return _Response()

    monkeypatch.setattr(databases.httpx, "post", fake_post)
    # Not under test: credentials and the query-history log (app.db).
    monkeypatch.setattr(databases, "_opensearch_auth", lambda *a, **kw: ("u", "p"))
    monkeypatch.setattr(databases, "_log_history", lambda *a, **kw: None)
    request = SimpleNamespace(state=SimpleNamespace(user_role="reader", token_id=None))
    base = databases.get_settings().opensearch_url.rstrip("/")

    def send(payload: dict[str, Any]) -> dict[str, Any]:
        return databases.opensearch_query(request, copy.deepcopy(payload))

    return SimpleNamespace(send=send, upstream=upstream, base=base)


def _os_traces(result: metrics_mod.MetricResult) -> list[tuple[int, Any]]:
    """``(trace number, trace)`` of a result's OpenSearch traces."""
    return [
        (i, t)
        for i, t in enumerate(result.queries, start=1)
        if t.engine == "opensearch"
    ]


@pytest.mark.parametrize("scenario", ["data", "sparse", "empty", "no_index"])
@pytest.mark.parametrize("slug", SLUGS)
def test_every_opensearch_trace_names_the_index_it_was_sent_to(
    slug: str, scenario: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``index`` on the trace is the request path the metric really used,
    whether or not the request was answered."""
    fakes: list[FakeBackends] = []
    result = _run(slug, scenario, monkeypatch, tmp_path, fakes.append)
    sent = [
        (r["path"], r["body"])
        for r in fakes[0].requests
        if r["backend"] == "opensearch"
    ]
    for _, trace in _os_traces(result):
        assert trace.index, (slug, trace.title)
        assert (f"/{trace.index}/_search", json.loads(trace.query)) in sent, trace.title


@pytest.mark.parametrize("scenario", ["data", "sparse"])
@pytest.mark.parametrize("slug", SLUGS)
def test_opensearch_recipe_requests_pass_the_console(
    slug: str,
    scenario: str,
    console: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from open_pulse.gui.hub.chaoss.metrics import recipes as recipes_mod

    result = _run(slug, scenario, monkeypatch, tmp_path)
    if not result.recipes:
        pytest.skip("metric has no reproduce recipe on this path")
    for i, trace in _os_traces(result):
        payload, parsed = recipes_mod._os_request(trace)
        assert parsed, trace.title

        # The console accepts it (no 400) and forwards exactly the request
        # the metric sent: same index, same body, ``index`` stripped again.
        console.upstream.clear()
        console.send(payload)
        assert console.upstream == [
            (f"{console.base}/{trace.index}/_search", json.loads(trace.query))
        ]

        # …and that payload is what all three scripts carry.
        scripts = result.recipes
        assert (
            f"body{i} = {recipes_mod._py_pretty_dict(payload)}\n" in scripts["python"]
        )
        assert f"\n{json.dumps(payload, indent=2)}\n__BODY__" in scripts["bash"]
        js_literal = "\n".join(
            "  " + ln for ln in json.dumps(payload, indent=2).splitlines()
        )
        assert f"const r{i} = await post(" in scripts["js"]
        assert f",\n{js_literal});" in scripts["js"]


@pytest.mark.parametrize(
    "slug",
    [
        "new_contributors",
        "absence_factor",
        "project_demographics",
        "inactive_contributors",
        "occasional_contributors",
    ],
)
def test_author_pagination_requests_pass_the_console(
    slug: str, console: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The per-author recipes re-POST for every further ``after_key`` page.
    python / bash reuse the first request's body; js builds its own."""
    result = _run(slug, "data", monkeypatch, tmp_path)
    ((_, trace),) = _os_traces(result)
    (line,) = [
        ln for ln in result.recipes["js"].splitlines() if "const pageBody = " in ln
    ]
    page_body = json.loads(line.split("const pageBody = ", 1)[1].rstrip(";"))
    page_body["query"]["aggs"]["by_author"]["composite"]["after"] = {"uuid": "u"}
    console.send(page_body)
    ((url, body),) = console.upstream
    assert url == f"{console.base}/{trace.index}/_search"
    assert body["aggs"]["by_author"]["composite"]["after"] == {"uuid": "u"}
    assert "index" not in body


def test_console_still_rejects_a_dsl_body_without_index(console: Any) -> None:
    """The fix is on the recipe side; the console's validation is unchanged.
    This is the request every OpenSearch recipe used to send."""
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as err:
        console.send({"mode": "dsl", "query": {"size": 0, "query": {"match_all": {}}}})
    assert err.value.status_code == 400
    assert "'index'" in err.value.detail
    assert console.upstream == []


# ── Labels keep their acronyms ───────────────────────────────────────────


@pytest.mark.parametrize(
    ("slug", "label"),
    [
        ("cr_accepted", "merged PRs (last 90 days)"),
        ("cr_declined", "declined PRs (last 90 days)"),
        ("cr_duration", "median days from PR open to merge (last 90 days)"),
        ("pr_time_to_close", "median days from PR open to close (last 90 days)"),
    ],
)
def test_pr_labels_do_not_lowercase_the_acronym(
    slug: str, label: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``label.lower()`` rendered "merged prs (last 90 days)"."""
    assert _run(slug, "data", monkeypatch, tmp_path).label == label


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Merged PRs", "merged PRs"),
        ("Days from PR open to merge", "days from PR open to merge"),
        ("PRs merged", "PRs merged"),
        ("GitHub stars", "GitHub stars"),
        ("already lower", "already lower"),
        ("", ""),
    ],
)
def test_lower_first_word(text: str, expected: str) -> None:
    from open_pulse.gui.hub.chaoss.metrics.model import _lower_first_word

    assert _lower_first_word(text) == expected


# ── Trace summaries say which percentile is missing ──────────────────────


@pytest.mark.parametrize(
    "slug",
    [
        "first_response",
        "issue_resolution",
        "cr_duration",
        "pr_time_to_close",
        "issue_response_time",
    ],
)
def test_summary_does_not_deny_the_percentile_in_the_headline(
    slug: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``sparse`` has a P50 but no P90. The trace summary read "no
    percentile" right under a P50 headline."""
    result = _run(slug, "sparse", monkeypatch, tmp_path)
    summary = result.queries[-1].result_summary
    assert "no percentile" not in summary
    assert summary.endswith(f"P50 {result.value} · no P90")

    full = _run(slug, "data", monkeypatch, tmp_path)
    assert f"· P50 {full.value} · P90 " in full.queries[-1].result_summary


def test_percentiles_text() -> None:
    from open_pulse.gui.hub.chaoss.metrics.backends import _percentiles_text

    assert _percentiles_text(1.25, 9.0, "h") == "P50 1.2 h · P90 9.0 h"
    assert _percentiles_text(1.25, None, "h") == "P50 1.2 h · no P90"
    assert _percentiles_text(None, 9.0, "d") == "no P50 · P90 9.0 d"
    assert _percentiles_text(None, None, "d") is None


@pytest.mark.parametrize("slug", ["first_response", "issue_resolution", "cr_duration"])
def test_summary_without_any_percentile_still_says_so(
    slug: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = _run(slug, "empty", monkeypatch, tmp_path)
    assert "no percentile" in result.queries[-1].result_summary


# ── Committers note names the field contributors really count ────────────


def test_committers_note_names_author_uuid(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The note said contributors count ``author_name``; the contributors
    metric takes the cardinality of ``author_uuid``."""
    contributors = _run("contributors", "data", monkeypatch, tmp_path)
    body = json.loads(contributors.queries[-1].query)
    counted = body["aggs"]["by_author"]["cardinality"]["field"]
    assert counted == "author_uuid"

    note = _run("committers", "data", monkeypatch, tmp_path).notes
    assert f"*contributors* (``{counted}``)" in note
    assert "author_name" not in note


# ── contributors: one trace title, answered or not ───────────────────────


def test_contributors_trace_title_is_the_same_on_success_and_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The unanswered trace dropped "(with monthly trend)" although it is
    the same request."""
    answered = _run("contributors", "data", monkeypatch, tmp_path).queries[-1]
    unanswered = _run("contributors", "no_index", monkeypatch, tmp_path).queries[-1]
    assert answered.error is None and unanswered.error is not None
    assert answered.query == unanswered.query
    assert answered.title == unanswered.title
    assert answered.title.endswith("(with monthly trend)")


# ── Counts agree with their nouns ────────────────────────────────────────


def test_plural_helper() -> None:
    from open_pulse.gui.hub.chaoss.metrics.model import _plural

    assert _plural(0, "commit") == "0 commits"
    assert _plural(1, "commit") == "1 commit"
    assert _plural(2, "commit") == "2 commits"
    assert _plural(1, "direct dependency", "direct dependencies") == (
        "1 direct dependency"
    )
    assert _plural(3, "direct dependency", "direct dependencies") == (
        "3 direct dependencies"
    )


@pytest.mark.parametrize(
    ("slug", "expected"),
    [
        ("contributors", "1 distinct author · 1 month"),
        ("committers", "1 committer · 1 month"),
        ("activity_dates", "60 commits in 1 month"),
        ("absence_factor", "1 contributor · top 1 = 100% of 3 commits"),
        ("project_demographics", "1 contributor · core 1 · recent 1 · dormant 0"),
        ("new_contributors", "1 new author out of 1 total"),
        ("issues_new", "5 issues · 1 month in series"),
        ("release_frequency", "1 release"),
    ],
)
def test_singular_counts_in_trace_summaries(
    slug: str, expected: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``sparse`` has one author, one month and one release: the summaries
    read "1 contributors", "1 months", "1 releases"."""
    result = _run(slug, "sparse", monkeypatch, tmp_path)
    assert result.queries[-1].result_summary == expected


def test_single_release_is_labelled_in_the_singular(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = _run("release_frequency", "sparse", monkeypatch, tmp_path)
    assert (result.value, result.label) == ("1", "release (no cadence yet)")


_ONE_OF_SOMETHING = (
    r"(?<![\d.,:/−+-])(?<!of )\b1 (?:new |distinct |active |bot |closed |answered |total "
    r"|direct |declared |merged |declined )*"
    r"(?:contributors|committers|authors|users|persons|months|days|releases"
    r"|commits|issues|PRs|responses|forks|stars|dependents|dependencies|files"
    r"|file-changes|licenses|languages|articles|organisations)\b"
)


@pytest.mark.parametrize("scenario", list(SCENARIOS))
@pytest.mark.parametrize("slug", SLUGS)
def test_no_summary_counts_one_of_a_plural(
    slug: str, scenario: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """No trace summary or example detail says "1 <plural noun>". Partitive
    "N of M things" is left as it is, there and in ``secondary`` (which the
    project roll-up parses)."""
    import re

    result = _run(slug, scenario, monkeypatch, tmp_path)
    texts = [q.result_summary for q in result.queries]
    texts += [ex.get("detail", "") for ex in result.examples]
    for text in texts:
        assert not re.search(_ONE_OF_SOMETHING, text), (slug, text)


# --- console support for the recipes -------------------------------------


def test_console_response_carries_the_hit_total() -> None:
    """Ratio recipes read ``raw.hits.total.value`` as their denominator."""
    from open_pulse.gui.hub.routes import databases

    body = {
        "hits": {"total": {"value": 20, "relation": "eq"}, "hits": []},
        "aggregations": {"self_merged": {"doc_count": 5}},
    }
    shaped = databases._shape_dsl_response(body)
    assert shaped["raw"]["hits"]["total"]["value"] == 20
    assert shaped["raw"]["aggregations"]["self_merged"]["doc_count"] == 5


def test_opensearch_deep_link_includes_the_index() -> None:
    """The console rejects a DSL body without ``index``; the "run query"
    link must therefore carry the index the trace was sent to."""
    import json
    import urllib.parse

    from open_pulse.gui.hub.chaoss import routes

    link = routes._deep_link(
        "opensearch", '{"size": 0, "query": {"match_all": {}}}', "dsl", "git_*_enriched"
    )
    assert link is not None
    params = urllib.parse.parse_qs(link.split("#", 1)[1])
    sent = json.loads(params["q"][0])
    assert sent["index"] == "git_*_enriched"
    assert sent["size"] == 0

    # No index on the trace, or a non-JSON query: passed through untouched.
    plain = routes._deep_link("sparql", "SELECT * WHERE { ?s ?p ?o }")
    assert plain is not None and "index" not in plain
