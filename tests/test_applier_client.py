"""Tests for the shared projects/applier client and the quest step on top of it.

Covers the three bugs fixed when the pipeline step and the CLI client were
consolidated into ``open_pulse.utils.grimoire.applier_client``:

1. one slug rule (the step and the CLI used to disagree);
2. no doubled ``https://github.com/https://github.com/…`` URLs, GitHub only;
3. SPARQL reads send the configured (reader) credentials.
"""

from __future__ import annotations

import base64
import json
from typing import Any

import httpx
import pytest

from open_pulse.pipeline import apply_grimoire_projects as step
from open_pulse.services.config import ServicesConfig
from open_pulse.services.container import ServiceContainer
from open_pulse.utils.grimoire import applier_client as ac


def _mock_client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler), timeout=5.0)


def _basic(user: str, password: str) -> str:
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


# -- 1. one slug rule --------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Open Pulse SPARQL", "open_pulse_sparql"),
        ("Open-Pulse", "open-pulse"),
        ("EPFL", "epfl"),
        ("EPFL (inferred)", "epfl_inferred"),
        ("ENAC Labs", "enac_labs"),
        ("  Spaced   out  ", "spaced_out"),
    ],
)
def test_slugify(text: str, expected: str) -> None:
    assert ac.slugify(text) == expected


@pytest.mark.parametrize(
    "key",
    # Key shapes present in a live projects.json: re-applying a group under
    # its existing key must hit the same key, not create a sibling group.
    ["epfl-enac", "sdsc-sdsc-ordes", "info-eng", "epfl_inferred", "enac_labs", "bio"],
)
def test_slugify_keeps_existing_keys(key: str) -> None:
    assert ac.slugify(key) == key


def test_slugify_falls_back_to_default() -> None:
    assert ac.slugify("!!!") == "open_pulse_sparql"
    assert ac.slugify("", default="group") == "group"
    assert ac.slugify(None, default="group") == "group"


def test_flat_and_owner_grouped_builders_share_the_slug_rule() -> None:
    flat = ac.build_projects_json([], group_title="Open-Pulse")
    grouped, _ = ac.group_repos_by_owner([("Open-Pulse", ["Open-Pulse/x"])])
    assert list(flat) == list(grouped) == ["open-pulse"]


def test_build_projects_json_explicit_slug() -> None:
    out = ac.build_projects_json(["u"], group_title="EPFL ENAC", slug="epfl-enac")
    assert out == {"epfl-enac": {"meta": {"title": "EPFL ENAC"}, "git": ["u"]}}


# -- 2. GitHub URL normalisation --------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("sdsc-ordes/open-pulse", "https://github.com/sdsc-ordes/open-pulse"),
        (
            "https://github.com/sdsc-ordes/open-pulse",
            "https://github.com/sdsc-ordes/open-pulse",
        ),
        (
            "https://github.com/sdsc-ordes/open-pulse.git",
            "https://github.com/sdsc-ordes/open-pulse",
        ),
        ("http://www.github.com/a/b/", "https://github.com/a/b"),
        ("github.com/a/b", "https://github.com/a/b"),
        ("https://github.com/org/.github", "https://github.com/org/.github"),
        ("https://zenodo.org/records/123", None),
        ("https://gitlab.com/a/b", None),
        ("https://huggingface.co/a/b", None),
        ("https://github.com/just-an-owner", None),
        ("https://github.com/a/b/tree/main", None),
        ("", None),
        (None, None),
    ],
)
def test_normalize_github_url(value: object, expected: str | None) -> None:
    assert ac.normalize_github_url(value) == expected


def test_owner_grouping_accepts_urls_and_bare_names_without_doubling() -> None:
    rows = [
        (
            "sdsc-ordes",
            [
                # Repo.full_name is a full URL since crawler >= 2.0 ...
                "https://github.com/sdsc-ordes/open-pulse",
                # ... and used to be the bare shorthand.
                "sdsc-ordes/gimie",
                "sdsc-ordes/gimie",
            ],
        ),
        ("zenodo", ["https://zenodo.org/records/42"]),  # not a git source
        (None, ["x/y"]),
    ]
    projects, total = ac.group_repos_by_owner(rows, title_prefix="c4dt: ")

    assert projects == {
        "sdsc-ordes": {
            "meta": {"title": "c4dt: sdsc-ordes"},
            "git": [
                "https://github.com/sdsc-ordes/gimie",
                "https://github.com/sdsc-ordes/open-pulse",
            ],
        }
    }
    assert total == 2
    assert "github.com/https://" not in json.dumps(projects)


def test_owner_grouping_min_repos_and_case_merge() -> None:
    rows = [("EPFL", ["EPFL/a"]), ("epfl", ["epfl/b"]), ("solo", ["solo/one"])]
    projects, total = ac.group_repos_by_owner(rows, min_repos_per_owner=2)
    assert list(projects) == ["epfl"]
    assert projects["epfl"]["git"] == [
        "https://github.com/EPFL/a",
        "https://github.com/epfl/b",
    ]
    assert total == 2


def test_build_owner_grouped_projects_reads_the_crawl_graph() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["query"] = request.url.params["query"]
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(
            200,
            json={
                "head": {"vars": ["owner", "repo"]},
                "results": {
                    "bindings": [
                        {
                            "owner": {"type": "literal", "value": "a"},
                            "repo": {"type": "uri", "value": "https://github.com/a/b"},
                        },
                        {
                            "owner": {"type": "literal", "value": "hf"},
                            "repo": {
                                "type": "uri",
                                "value": "https://huggingface.co/hf/model",
                            },
                        },
                    ]
                },
            },
        )

    with _mock_client(handler) as client:
        projects, total = ac.build_owner_grouped_projects(
            sparql_endpoint="http://store:7878", auth=("r", "pw"), client=client
        )
    assert projects == {
        "a": {"meta": {"title": "a"}, "git": ["https://github.com/a/b"]}
    }
    assert total == 1
    assert "GRAPH <urn:pulse:graph:crawl>" in seen["query"]
    assert "crawl:exploredAt" in seen["query"]
    assert seen["auth"] == _basic("r", "pw")


def test_owner_grouped_query_can_include_unexplored_resources() -> None:
    assert "exploredAt" not in ac.owner_grouped_query(include_unexplored=True)
    assert "exploredAt" in ac.owner_grouped_query(include_unexplored=False)


# -- repos_from_bindings -----------------------------------------------------


def test_repos_from_bindings_github_only_and_column_detection() -> None:
    body = {
        "head": {"vars": ["name", "repository"]},
        "results": {
            "bindings": [
                {
                    "name": {"value": "x"},
                    "repository": {"value": "https://github.com/a/b.git"},
                },
                {
                    "name": {"value": "y"},
                    "repository": {"value": "https://gitlab.com/a/b"},
                },
            ]
        },
    }
    assert ac.repos_from_bindings(body) == [
        "https://github.com/a/b.git",
        "https://gitlab.com/a/b",
    ]
    assert ac.repos_from_bindings(body, github_only=True) == ["https://github.com/a/b"]


def test_repos_from_bindings_single_unnamed_column_and_ambiguous() -> None:
    one = {
        "head": {"vars": ["s"]},
        "results": {"bindings": [{"s": {"value": "https://github.com/a/b"}}]},
    }
    assert ac.repos_from_bindings(one) == ["https://github.com/a/b"]
    two = {
        "head": {"vars": ["s", "o"]},
        "results": {"bindings": one["results"]["bindings"]},
    }
    assert ac.repos_from_bindings(two) == []


# -- 3. SPARQL read credentials ----------------------------------------------


def test_resolve_sparql_auth_prefers_reader_then_admin() -> None:
    env = {"SPARQL_AUTH": "admin/a/b", "SPARQL_READER_AUTH": "reader/r"}
    assert ac.resolve_sparql_auth(environ=env) == ("reader", "r")
    # password may itself contain '/': split on the first one only
    assert ac.resolve_sparql_auth(environ={"SPARQL_AUTH": "admin/a/b"}) == (
        "admin",
        "a/b",
    )
    assert ac.resolve_sparql_auth(environ={}) is None
    assert ac.resolve_sparql_auth(environ={"SPARQL_AUTH": "malformed"}) is None


def test_resolve_sparql_auth_explicit_env_wins() -> None:
    env = {"MY_AUTH": "me/x", "SPARQL_READER_AUTH": "reader/r"}
    assert ac.resolve_sparql_auth("MY_AUTH", environ=env) == ("me", "x")
    # ... but an explicitly named var that is unset still falls back.
    assert ac.resolve_sparql_auth(
        "MY_AUTH", environ={"SPARQL_READER_AUTH": "reader/r"}
    ) == ("reader", "r")


# -- applier: fetch / replace / merge ----------------------------------------


def test_fetch_current_projects() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert str(request.url) == "http://applier:8000/current"
        assert request.headers["authorization"] == "Bearer TOK"
        return httpx.Response(200, json={"g": {"git": []}})

    with _mock_client(handler) as c:
        assert ac.fetch_current_projects("http://applier:8000/", "TOK", client=c) == {
            "g": {"git": []}
        }


def test_fetch_current_projects_raises_on_non_200() -> None:
    with (
        _mock_client(lambda _r: httpx.Response(404, text="nope")) as c,
        pytest.raises(RuntimeError, match="HTTP 404"),
    ):
        ac.fetch_current_projects("http://applier:8000", "TOK", client=c)


def test_merge_group_preserves_other_groups() -> None:
    posted: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/current":
            return httpx.Response(
                200, json={"epfl-enac": {"git": ["old"]}, "bio": {"git": ["keep"]}}
            )
        posted.update(json.loads(request.content))
        return httpx.Response(200, json={"status": "applied"})

    new_group = ac.build_group(["https://github.com/a/b"], "EPFL ENAC")
    with _mock_client(handler) as c:
        payload, response = ac.merge_group_into_applier(
            "http://applier:8000", "TOK", "epfl-enac", new_group, client=c
        )

    assert response == {"status": "applied"}
    assert payload == posted
    assert posted == {"epfl-enac": new_group, "bio": {"git": ["keep"]}}


# -- quest step --------------------------------------------------------------


def _context(step_config: dict[str, Any]) -> dict[str, object]:
    services = ServiceContainer.from_services_config(ServicesConfig())
    return {"services": services, "step_config": step_config}


def _route_httpx(monkeypatch: pytest.MonkeyPatch, handler) -> None:
    """Make every ``httpx.Client(...)`` the client module opens use ``handler``."""
    real_client = httpx.Client

    def factory(**kwargs: Any) -> httpx.Client:
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(ac.httpx, "Client", factory)


def test_step_single_group_merges_and_sends_reader_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APPLIER_AUTH", "TOK")
    monkeypatch.setenv("SPARQL_AUTH", "admin/secret")
    monkeypatch.setenv("SPARQL_READER_AUTH", "reader/readonly")
    calls: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/query":
            calls["sparql_auth"] = request.headers.get("authorization")
            calls["query"] = request.url.params["query"]
            return httpx.Response(
                200,
                json={
                    "head": {"vars": ["repo"]},
                    "results": {
                        "bindings": [
                            {"repo": {"value": "https://github.com/epfl/a"}},
                            {"repo": {"value": "https://zenodo.org/records/1"}},
                        ]
                    },
                },
            )
        assert request.headers["authorization"] == "Bearer TOK"
        if path == "/current":
            return httpx.Response(200, json={"bio": {"git": ["keep"]}})
        assert path == "/apply"
        calls["applied"] = json.loads(request.content)
        return httpx.Response(200, json={"status": "applied"})

    _route_httpx(monkeypatch, handler)

    step.run_apply_grimoire_projects(
        _context(
            {
                "applier_url": "http://applier:8000",
                "applier_auth_env": "APPLIER_AUTH",
                "params": {
                    "mode": "single_group",
                    "group_slug": "EPFL-ENAC",
                    "group_title": "EPFL ENAC",
                    "sparql_query": "SELECT ?repo WHERE { ?repo ?p ?o }",
                    "repo_urls": ["epfl/b", "https://github.com/epfl/a"],
                },
            }
        )
    )

    assert calls["sparql_auth"] == _basic("reader", "readonly")
    assert calls["query"] == "SELECT ?repo WHERE { ?repo ?p ?o }"
    assert calls["applied"] == {
        "bio": {"git": ["keep"]},
        "epfl-enac": {
            "meta": {"title": "EPFL ENAC"},
            "git": ["https://github.com/epfl/a", "https://github.com/epfl/b"],
        },
    }


def test_step_single_group_replace_mode_and_anonymous_sparql(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APPLIER_AUTH", "TOK")
    monkeypatch.delenv("SPARQL_AUTH", raising=False)
    monkeypatch.delenv("SPARQL_READER_AUTH", raising=False)
    calls: dict[str, Any] = {"paths": []}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["paths"].append(request.url.path)
        if request.url.path == "/query":
            calls["sparql_auth"] = request.headers.get("authorization")
            return httpx.Response(200, json={"results": {"bindings": []}})
        calls["applied"] = json.loads(request.content)
        return httpx.Response(200, json={"status": "applied"})

    _route_httpx(monkeypatch, handler)

    step.run_apply_grimoire_projects(
        _context(
            {
                "applier_url": "http://applier:8000",
                "params": {
                    "mode": "single_group",
                    "group_slug": "solo",
                    "sparql_query": "SELECT ?repo WHERE {}",
                    "repo_urls": ["https://github.com/a/b"],
                    "merge": False,
                },
            }
        )
    )

    assert calls["sparql_auth"] is None
    assert calls["paths"] == ["/query", "/apply"]  # no /current in replace mode
    assert calls["applied"] == {
        "solo": {"meta": {"title": "solo"}, "git": ["https://github.com/a/b"]}
    }


def test_step_single_group_requires_a_source(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(RuntimeError, match="sparql_query"):
        step.run_apply_grimoire_projects(
            _context({"params": {"mode": "single_group", "group_slug": "x"}})
        )


def test_step_owner_grouped_replaces_projects(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SPARQL_READER_AUTH", "reader/pw")
    monkeypatch.setenv("APPLIER_AUTH", "TOK")
    built: dict[str, Any] = {}
    posted: dict[str, Any] = {}

    def fake_build(**kwargs: Any) -> tuple[dict[str, Any], int]:
        built.update(kwargs)
        return {"a": {"meta": {"title": "a"}, "git": ["https://github.com/a/b"]}}, 1

    def fake_post(url: str, token: str, payload: dict[str, Any]) -> dict[str, Any]:
        posted.update(url=url, token=token, payload=payload)
        return {"status": "applied", "groups": ["a"]}

    monkeypatch.setattr(step, "build_owner_grouped_projects", fake_build)
    monkeypatch.setattr(step, "post_to_applier", fake_post)

    step.run_apply_grimoire_projects(
        _context(
            {
                "include_unexplored": True,
                "min_repos_per_owner": 3,
                "title_prefix": "c4dt: ",
                "applier_url": "http://applier:8000",
                "applier_auth_env": "APPLIER_AUTH",
            }
        )
    )

    assert built["auth"] == ("reader", "pw")
    assert built["sparql_endpoint"] == ServicesConfig().sparql_store.endpoint
    assert built["include_unexplored"] is True
    assert built["min_repos_per_owner"] == 3
    assert built["title_prefix"] == "c4dt: "
    assert posted["url"] == "http://applier:8000"
    assert posted["token"] == "TOK"
    assert list(posted["payload"]) == ["a"]


def test_step_owner_grouped_needs_applier_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("APPLIER_AUTH", raising=False)
    monkeypatch.setattr(
        step,
        "build_owner_grouped_projects",
        lambda **_kw: ({"a": {"git": ["https://github.com/a/b"]}}, 1),
    )
    with pytest.raises(RuntimeError, match="APPLIER_AUTH"):
        step.run_apply_grimoire_projects(_context({}))


def test_pipeline_module_still_reexports_for_the_hub() -> None:
    assert step.build_owner_grouped_projects is ac.build_owner_grouped_projects
    assert step.post_to_applier is ac.post_to_applier
    # The hub calls it with keyword arguments.
    with _mock_client(lambda _r: httpx.Response(200, json={"ok": True})) as c:
        assert step.post_to_applier(
            applier_url="http://a", bearer_token="t", payload={}, client=c
        ) == {"ok": True}
