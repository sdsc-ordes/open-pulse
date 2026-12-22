"""Shared GrimoireLab projects client: SPARQL → projects.json → applier.

This is the single implementation of the "select repos → build a GrimoireLab
``projects.json`` → hand it to the projects-applier sidecar" flow. Callers:

* ``open-pulse services grimoire apply`` (``commands/services.py``)
* the ``apply_grimoire_projects`` quest step (``pipeline/apply_grimoire_projects.py``)
* the hub's ``/api/projects/*`` routes

The module is layered so each caller can pick what it needs:

* **pure helpers** — :func:`slugify`, :func:`normalize_github_url`,
  :func:`github_repo_urls`, :func:`sparql_query_url`,
  :func:`repos_from_bindings`, :func:`build_group`,
  :func:`build_projects_json`, :func:`group_repos_by_owner`. No I/O, so async
  callers (the hub) can reuse them around their own HTTP client.
* **credentials** — :func:`split_user_pass`, :func:`resolve_sparql_auth`.
* **I/O (sync, httpx)** — :func:`sparql_select`,
  :func:`query_sparql_for_repos`, :func:`build_owner_grouped_projects`,
  :func:`fetch_current_projects`, :func:`post_to_applier` (full replace) and
  :func:`merge_group_into_applier` (single-group merge). Every HTTP function
  accepts an optional ``client`` so tests can inject a ``MockTransport``.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping
from typing import Any

import httpx

from open_pulse.services import crawl_rdf
from open_pulse.services.config import (
    DEFAULT_SPARQL_AUTH_ENV,
    DEFAULT_SPARQL_READER_AUTH_ENV,
)

DEFAULT_QUERY = """\
PREFIX schema: <http://schema.org/>
SELECT ?repo WHERE {
  ?repo a schema:SoftwareSourceCode .
}
ORDER BY ?repo
"""

DEFAULT_GROUP_TITLE = "Open Pulse SPARQL"
DEFAULT_GROUP_SLUG = "open_pulse_sparql"
DEFAULT_APPLIER_URL = "http://projects-applier:8000"

SPARQL_RESULTS_JSON = "application/sparql-results+json"

# SELECT variables treated as "the repo URL" column. First match wins.
REPO_COLUMN_CANDIDATES: tuple[str, ...] = ("repo", "repository", "project", "url")

GITHUB_URL_PREFIX = "https://github.com/"


# ── Slug ────────────────────────────────────────────────────────────────────


def slugify(text: str | None, default: str = DEFAULT_GROUP_SLUG) -> str:
    """Turn a group title (or an explicit key) into a ``projects.json`` key.

    The one slug rule for every writer: lower-case, whitespace runs become
    ``_``, and anything outside ``[a-z0-9_-]`` is dropped. This is the rule
    the hub and the projects UI have always applied to titles
    (``"Open Pulse SPARQL"`` → ``open_pulse_sparql``), with hyphens kept so
    that keys already present in a live ``projects.json`` (``epfl-enac``,
    ``sdsc-sdsc-ordes``, ``epfl_inferred``) map to themselves — re-applying a
    group under its existing key must replace it, not create a sibling.

    ``default`` is returned when nothing survives (empty or all-punctuation
    input).
    """
    s = (text or "").strip().lower()
    s = re.sub(r"\s+", "_", s)
    s = re.sub(r"[^a-z0-9_-]", "", s)
    return s or default


# ── GitHub URL normalisation ────────────────────────────────────────────────

_GITHUB_REPO_RE = re.compile(
    r"""^
    (?:(?:https?://)?(?:www\.)?github\.com/)?   # optional host prefix
    (?P<owner>[A-Za-z0-9][A-Za-z0-9-]*)
    /
    (?P<repo>[A-Za-z0-9._-]+?)
    (?:\.git)?
    /?
    $""",
    re.IGNORECASE | re.VERBOSE,
)


def normalize_github_url(value: object) -> str | None:
    """Return the canonical ``https://github.com/<owner>/<repo>`` URL.

    Accepts both shapes that circulate in the stack: the bare ``owner/repo``
    shorthand and a full URL (``https://github.com/owner/repo``, optionally
    with ``http://``, ``www.``, a ``.git`` suffix or a trailing slash).
    Returns ``None`` for anything that is not a GitHub repository — other
    hosts (Zenodo, GitLab, Hugging Face, …), profile URLs, deep links.
    """
    if not isinstance(value, str):
        return None
    m = _GITHUB_REPO_RE.match(value.strip())
    if m is None or m["repo"] in {".", ".."}:
        return None
    return f"{GITHUB_URL_PREFIX}{m['owner']}/{m['repo']}"


def github_repo_urls(values: Iterable[object]) -> list[str]:
    """Normalise ``values`` to canonical GitHub repo URLs — sorted, unique.

    Non-GitHub and unparseable entries are dropped (see
    :func:`normalize_github_url`).
    """
    return sorted({u for u in map(normalize_github_url, values) if u})


# ── Credentials ─────────────────────────────────────────────────────────────


def split_user_pass(raw: str | None) -> tuple[str, str] | None:
    """Parse a ``user/password`` env value; ``None`` when unset/malformed."""
    if not raw or "/" not in raw:
        return None
    user, password = raw.split("/", 1)
    if not user or not password:
        return None
    return user, password


def resolve_sparql_auth(
    auth_env: str = DEFAULT_SPARQL_AUTH_ENV,
    *,
    environ: Mapping[str, str] | None = None,
) -> tuple[str, str] | None:
    """Resolve Basic credentials for SPARQL *reads*.

    The sparql-proxy can gate ``/query`` behind Basic auth
    (``SPARQL_READ_AUTH_PATHS``), accepting either the reader credential
    (``SPARQL_READER_AUTH``) or the admin one (``SPARQL_AUTH``). Resolution
    order, mirroring the hub's settings loader (least privilege first):

    1. ``auth_env`` when the caller named a non-default env var explicitly;
    2. ``SPARQL_READER_AUTH``;
    3. ``auth_env`` (``SPARQL_AUTH`` by default).

    Returns ``None`` when nothing usable is configured — the request is then
    sent anonymously, which is right for an ungated proxy.
    """
    env = os.environ if environ is None else environ
    names: list[str] = []
    if auth_env and auth_env != DEFAULT_SPARQL_AUTH_ENV:
        names.append(auth_env)
    names.append(DEFAULT_SPARQL_READER_AUTH_ENV)
    if auth_env:
        names.append(auth_env)
    for name in names:
        auth = split_user_pass(env.get(name, ""))
        if auth is not None:
            return auth
    return None


# ── SPARQL select ───────────────────────────────────────────────────────────


def sparql_query_url(endpoint: str) -> str:
    """Accept either the store base URL or the full ``/query`` path."""
    url = endpoint.rstrip("/")
    return url if url.endswith("/query") else url + "/query"


def sparql_select(
    sparql_endpoint: str,
    query: str = DEFAULT_QUERY,
    *,
    auth: tuple[str, str] | None = None,
    timeout: float = 30.0,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Run a SELECT and return the SPARQL JSON results document.

    Raises ``RuntimeError`` on any non-200 response.
    """
    url = sparql_query_url(sparql_endpoint)
    request_kwargs: dict[str, Any] = {
        "params": {"query": query},
        "headers": {"Accept": SPARQL_RESULTS_JSON},
    }
    if auth is not None:
        request_kwargs["auth"] = httpx.BasicAuth(*auth)

    if client is None:
        with httpx.Client(timeout=timeout) as fresh:
            resp = fresh.get(url, **request_kwargs)
    else:
        resp = client.get(url, **request_kwargs)

    if resp.status_code != 200:
        raise RuntimeError(
            f"SPARQL query failed: HTTP {resp.status_code} on {url} — {resp.text[:200]}"
        )
    return resp.json()


def repo_column(head_vars: list[str]) -> str | None:
    """Pick which SELECT variable holds the repo URLs.

    A :data:`REPO_COLUMN_CANDIDATES` name wins; a single-column result is
    taken as-is whatever its name; otherwise ``None``.
    """
    for candidate in REPO_COLUMN_CANDIDATES:
        if candidate in head_vars:
            return candidate
    if len(head_vars) == 1:
        return head_vars[0]
    return None


def repos_from_bindings(
    body: Mapping[str, Any],
    *,
    column: str | None = None,
    github_only: bool = False,
) -> list[str]:
    """Extract the repo URL list from a SPARQL JSON results document.

    ``column`` defaults to :func:`repo_column` over the result's variables.
    With ``github_only`` the values go through :func:`github_repo_urls`
    (canonical GitHub URLs only); otherwise every ``http(s)://`` value is
    kept verbatim. Sorted, de-duplicated.
    """
    bindings = (body.get("results") or {}).get("bindings") or []
    if column is None:
        head_vars = list((body.get("head") or {}).get("vars") or [])
        if not head_vars:
            head_vars = list(dict.fromkeys(k for row in bindings for k in row))
        column = repo_column(head_vars)
    if column is None:
        return []
    values = [(row.get(column) or {}).get("value") for row in bindings]
    if github_only:
        return github_repo_urls(values)
    return sorted(
        {
            v
            for v in values
            if isinstance(v, str) and v.startswith(("http://", "https://"))
        }
    )


def query_sparql_for_repos(
    sparql_endpoint: str,
    *,
    auth: tuple[str, str] | None = None,
    query: str = DEFAULT_QUERY,
    timeout: float = 30.0,
    client: httpx.Client | None = None,
    github_only: bool = False,
) -> list[str]:
    """Run ``query`` against ``sparql_endpoint`` and return the repo URLs.

    The query should bind ``?repo`` (see :func:`repo_column` for the accepted
    synonyms). Duplicates are removed; results are sorted lexically.
    """
    body = sparql_select(
        sparql_endpoint, query, auth=auth, timeout=timeout, client=client
    )
    return repos_from_bindings(body, github_only=github_only)


# ── projects.json builders ──────────────────────────────────────────────────


def build_group(repos: Iterable[str], title: str) -> dict[str, Any]:
    """One ``projects.json`` group. The applier derives the ``github:*``
    backends from ``git`` on write, so ``git`` is all a writer has to emit."""
    return {"meta": {"title": title}, "git": list(repos)}


def build_projects_json(
    repos: Iterable[str],
    group_title: str = DEFAULT_GROUP_TITLE,
    *,
    slug: str | None = None,
) -> dict[str, Any]:
    """Flat envelope: every repo in a single group keyed by the title's slug
    (or by ``slug`` when given — it is slugified too)."""
    key = slugify(slug) if slug else slugify(group_title)
    return {key: build_group(repos, group_title)}


def group_repos_by_owner(
    rows: Iterable[tuple[str | None, Iterable[object]]],
    *,
    min_repos_per_owner: int = 1,
    title_prefix: str = "",
) -> tuple[dict[str, Any], int]:
    """Owner-grouped envelope from ``(owner, repo identifiers)`` rows.

    Repo identifiers may be bare ``owner/repo`` or full URLs; only GitHub
    repositories are emitted (see :func:`normalize_github_url`). Owners whose
    slugs coincide (GitHub logins are case-insensitive) are merged into one
    group. Returns ``(projects_json, repo_count)``.
    """
    merged: dict[str, tuple[str, set[str]]] = {}
    for owner, names in rows:
        if not owner:
            continue
        key = slugify(owner, default="group")
        _, urls = merged.setdefault(key, (owner, set()))
        urls.update(github_repo_urls(names or []))

    projects: dict[str, Any] = {}
    total = 0
    for key, (owner, urls) in merged.items():
        if not urls or len(urls) < min_repos_per_owner:
            continue
        projects[key] = build_group(sorted(urls), f"{title_prefix}{owner}")
        total += len(urls)
    return projects, total


def owner_grouped_query(*, include_unexplored: bool = False) -> str:
    """SPARQL over the crawl graph: ``(owner, repo)`` per resource.

    ``include_unexplored=False`` keeps resources the crawl actually visited
    (those with a ``crawl:exploredAt``).
    """
    explored = "" if include_unexplored else " ?repo crawl:exploredAt ?explored ."
    return (
        f"PREFIX crawl: <{crawl_rdf.CRAWL}>\n"
        "SELECT ?owner ?repo WHERE {\n"
        f"  GRAPH <{crawl_rdf.CRAWL_GRAPH}> {{\n"
        "    ?repo a crawl:Resource ; crawl:ownerHandle ?owner ."
        f"{explored}\n"
        "  }\n"
        "}"
    )


def owner_rows_from_bindings(
    body: Mapping[str, Any],
) -> list[tuple[str | None, list[str]]]:
    """``(owner, [repo, …])`` rows from :func:`owner_grouped_query` results,
    in the shape :func:`group_repos_by_owner` takes."""
    by_owner: dict[str, list[str]] = {}
    for row in (body.get("results") or {}).get("bindings") or []:
        owner = (row.get("owner") or {}).get("value")
        repo = (row.get("repo") or {}).get("value")
        if owner and repo:
            by_owner.setdefault(owner, []).append(repo)
    return list(by_owner.items())


def build_owner_grouped_projects(
    *,
    sparql_endpoint: str,
    auth: tuple[str, str] | None = None,
    include_unexplored: bool = False,
    min_repos_per_owner: int = 1,
    title_prefix: str = "",
    timeout: float = 60.0,
    client: httpx.Client | None = None,
) -> tuple[dict[str, Any], int]:
    """Read the crawl graph's resources and group them by owner handle.

    ``include_unexplored=False`` keeps resources the crawl actually visited.
    ``min_repos_per_owner`` drops owners too small to be interesting; the
    default 1 keeps everyone. Returns ``(projects_json, repo_count)``.
    """
    body = sparql_select(
        sparql_endpoint,
        owner_grouped_query(include_unexplored=include_unexplored),
        auth=auth,
        timeout=timeout,
        client=client,
    )
    return group_repos_by_owner(
        owner_rows_from_bindings(body),
        min_repos_per_owner=min_repos_per_owner,
        title_prefix=title_prefix,
    )


# ── Applier sidecar ─────────────────────────────────────────────────────────


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def fetch_current_projects(
    applier_url: str,
    bearer_token: str,
    *,
    timeout: float = 60.0,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """GET the applier's current ``projects.json`` (so we can merge, not clobber)."""
    url = applier_url.rstrip("/") + "/current"
    if client is None:
        with httpx.Client(timeout=timeout) as fresh:
            resp = fresh.get(url, headers=_bearer(bearer_token))
    else:
        resp = client.get(url, headers=_bearer(bearer_token))
    if resp.status_code != 200:
        raise RuntimeError(
            f"applier GET failed: HTTP {resp.status_code} on {url} — {resp.text[:200]}"
        )
    return resp.json()


def post_to_applier(
    applier_url: str,
    bearer_token: str,
    payload: dict[str, Any],
    *,
    timeout: float = 60.0,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """POST a full ``projects.json`` to the applier — **replaces** the file."""
    url = applier_url.rstrip("/") + "/apply"
    headers = {**_bearer(bearer_token), "Content-Type": "application/json"}
    if client is None:
        with httpx.Client(timeout=timeout) as fresh:
            resp = fresh.post(url, json=payload, headers=headers)
    else:
        resp = client.post(url, json=payload, headers=headers)
    if resp.status_code != 200:
        raise RuntimeError(
            f"applier POST failed: HTTP {resp.status_code} on {url} — {resp.text[:200]}"
        )
    return resp.json()


def merge_group_into_applier(
    applier_url: str,
    bearer_token: str,
    slug: str,
    group: dict[str, Any],
    *,
    timeout: float = 60.0,
    client: httpx.Client | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Add or replace ONE group, preserving every other group.

    Reads the live ``projects.json`` from the applier, sets ``slug`` (passed
    through :func:`slugify`) to ``group`` and posts the result back. Returns
    ``(payload_sent, applier_response)``.
    """
    payload = fetch_current_projects(
        applier_url, bearer_token, timeout=timeout, client=client
    )
    payload[slugify(slug, default="group")] = group
    response = post_to_applier(
        applier_url, bearer_token, payload, timeout=timeout, client=client
    )
    return payload, response
