"""``apply_grimoire_projects`` quest step.

A thin wrapper over the shared projects client
(:mod:`open_pulse.utils.grimoire.applier_client`): this module only reads
the step config + environment and decides which of the two modes to run.

* **owner-grouped** (default) — every ``Repo`` node in Neo4j, one group per
  owner, **replaces** the live ``projects.json``.
* **single group** (``params: {mode: single_group, ...}``) — one named group
  built from a SPARQL repo filter and/or a literal URL list, **merged** into
  the live ``projects.json`` (every other group is preserved).
"""

from __future__ import annotations

import logging
import os
from typing import Any

from open_pulse.services.container import ServiceContainer
from open_pulse.utils.grimoire.applier_client import (
    DEFAULT_APPLIER_URL,
    build_group,
    build_owner_grouped_projects,
    fetch_current_projects,
    github_repo_urls,
    merge_group_into_applier,
    post_to_applier,
    query_sparql_for_repos,
    resolve_sparql_auth,
    slugify,
)

from ._common import services_from_context

logger = logging.getLogger(__name__)

# Re-exported for existing importers (the hub's ``routes/projects.py``).
__all__ = [
    "build_owner_grouped_projects",
    "fetch_current_projects",
    "post_to_applier",
    "run_apply_grimoire_projects",
]

_SPARQL_TIMEOUT = 600.0


def _applier_target(step_cfg: dict[str, Any], label: str) -> tuple[str, str]:
    """Resolve ``(applier_url, bearer_token)`` from step config + env."""
    applier_url = str(
        step_cfg.get("applier_url")
        or os.environ.get("APPLIER_URL")
        or DEFAULT_APPLIER_URL
    )
    auth_env = str(step_cfg.get("applier_auth_env") or "APPLIER_AUTH")
    bearer = os.environ.get(auth_env, "").strip()
    if not bearer:
        raise RuntimeError(
            f"{label}: env var {auth_env!r} is empty; set it to the "
            "projects-applier sidecar's bearer token (APPLIER_AUTH)."
        )
    return applier_url, bearer


def _apply_single_group(
    services: ServiceContainer, step_cfg: dict[str, Any], params: dict[str, Any]
) -> None:
    """Build ONE named group and MERGE it into the live projects.json.

    Config under ``params``:

    * ``group_slug``   — projects.json key (slugified). e.g. ``EPFL`` -> ``epfl``.
    * ``group_title``  — display title (default = group_slug).
    * ``sparql_query`` — SELECT binding ``?repo`` to GitHub repo URLs.
    * ``repo_urls``    — optional literal list, union'd with the query result.
    * ``merge``        — merge into /current (default true) vs replace-all (false).
    """
    label = "apply_grimoire_projects[single_group]"
    slug = slugify(
        str(params.get("group_slug") or params.get("group_name") or ""),
        default="group",
    )
    title = str(params.get("group_title") or params.get("group_slug") or slug)
    query = params.get("sparql_query")
    literal = params.get("repo_urls")
    if not query and not literal:
        raise RuntimeError(f"{label}: need 'sparql_query' and/or 'repo_urls'.")
    merge = bool(params.get("merge", True))

    candidates: list[object] = list(literal or [])
    if query:
        candidates += query_sparql_for_repos(
            services.sparql_store.endpoint,
            auth=resolve_sparql_auth(services.sparql_store.auth_env),
            query=str(query),
            timeout=_SPARQL_TIMEOUT,
            github_only=True,
        )
    repos = github_repo_urls(candidates)
    group = build_group(repos, title)

    applier_url, bearer = _applier_target(step_cfg, label)
    if merge:
        payload, result = merge_group_into_applier(applier_url, bearer, slug, group)
    else:
        payload = {slug: group}
        result = post_to_applier(applier_url, bearer, payload)

    logger.info(
        "apply_grimoire_projects[single_group]: group=%s repos=%d merge=%s -> %d total groups (%s)",
        slug,
        len(repos),
        merge,
        len(payload),
        result.get("status", ""),
    )


def run_apply_grimoire_projects(context: dict[str, object]) -> None:
    """Pipeline step: build a projects.json and hand it to the applier.

    Step config keys (all optional):

    * ``include_unexplored`` (bool, default false)
    * ``min_repos_per_owner`` (int, default 1)
    * ``title_prefix`` (str, default "")
    * ``applier_url`` (str, default ``http://projects-applier:8000``)
    * ``applier_auth_env`` (str, default ``APPLIER_AUTH``)
    * ``params`` — ``{mode: single_group, group_slug, group_title,
      sparql_query, repo_urls, merge}`` switches to the single-group merge.

    Endpoints and credentials come from the run-scoped ``ServiceContainer``
    so the step inherits whatever the rest of the quest is using.
    """
    services = services_from_context(context)
    step_cfg = context.get("step_config") or {}
    if not isinstance(step_cfg, dict):
        raise RuntimeError("Pipeline context 'step_config' must be a dict.")

    params = step_cfg.get("params") or {}
    if params.get("mode") == "single_group":
        _apply_single_group(services, step_cfg, params)
        return

    auth_env = services.neo4j.auth_env or "NEO4J_AUTH"
    raw = os.environ.get(auth_env, "")
    if "/" not in raw:
        raise RuntimeError(
            f"apply_grimoire_projects: {auth_env!r} is unset or malformed "
            "(expected 'username/password')."
        )
    user, password = raw.split("/", 1)

    include_unexplored = bool(step_cfg.get("include_unexplored", False))
    min_repos_per_owner = int(step_cfg.get("min_repos_per_owner", 1) or 1)
    title_prefix = str(step_cfg.get("title_prefix", "") or "")

    projects, total = build_owner_grouped_projects(
        neo4j_endpoint=services.neo4j.endpoint,
        neo4j_auth=(user, password),
        include_unexplored=include_unexplored,
        min_repos_per_owner=min_repos_per_owner,
        title_prefix=title_prefix,
    )

    if not projects:
        logger.warning(
            "apply_grimoire_projects: no owners matched (include_unexplored=%s, "
            "min_repos_per_owner=%d) — skipping applier POST",
            include_unexplored,
            min_repos_per_owner,
        )
        return

    applier_url, bearer = _applier_target(step_cfg, "apply_grimoire_projects")
    result = post_to_applier(applier_url, bearer, projects)
    logger.info(
        "apply_grimoire_projects: applied %d owners · %d repos · groups=%s",
        len(projects),
        total,
        result.get("groups", []),
    )
