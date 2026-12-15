"""Render Mordred's ``setup.cfg`` from the template + env, and seed projects.json.

Run inside the ``prepare-grimoire-config`` container before Mordred starts.
The container mounts:

    /workspace/templates/setup.cfg.template   ← config/setup.cfg.template (ro)
    /workspace/input/projects.json            ← config/projects.json      (ro)
    /workspace/output                         ← shared projects-conf dir   (rw)

We perform two operations:

1. Substitute ``${VAR}`` placeholders in the template using the container's
   environment (which is loaded from the project's ``.env`` via the compose
   ``env_file`` directive). The result is written to
   ``/workspace/output/setup.cfg`` — Mordred mounts the same directory at
   ``/home/grimoire/conf`` (read-only) and reads ``setup.cfg`` from there.

   The file embeds credentials (OpenSearch admin, SortingHat, GitHub token),
   so it is written with mode ``0600`` and handed to the uid Mordred runs
   as (``SETUP_CFG_OWNER``, default ``1000:1000`` = the ``grimoire`` user of
   the grimoirelab image). This container runs as root, Mordred does not:
   without the chown a root-owned 0600 file would be unreadable to Mordred.
   If the chown is not possible (not running as root) and we are not that
   uid ourselves, we fall back to ``0644`` — readable beats secret-but-broken
   — and say so loudly.

2. Seed ``/workspace/output/projects.json`` from the committed
   ``projects.json`` — **only when the destination is absent or empty**.
   The live file is owned by the projects-applier (hub "apply" / SPARQL
   sync); the committed copy is just a first-boot seed and must never
   overwrite it. Set ``PROJECTS_JSON_FORCE_SEED=1`` to overwrite on purpose
   (the previous file is kept as ``projects.json.bak-<timestamp>``).

The substitution uses ``string.Template.safe_substitute`` so unknown
placeholders survive untouched (Mordred ignores empty values in many
sections, but a stray hard-stop on every typo would be more painful than
useful).
"""

from __future__ import annotations

import os
import shutil
import string
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import quote

_TRUTHY = {"1", "true", "yes", "on"}
_DEFAULT_SETUP_CFG_OWNER = "1000:1000"


def _log(msg: str) -> None:
    print(f"[render_setup_cfg] {msg}", file=sys.stderr)


# Composed values that aren't 1:1 env vars — built from the OpenSearch
# connection details. The template references ``${ES_COLLECTION_URL}`` and
# ``${ES_ENRICHMENT_URL}``; both point at the same OpenSearch instance with
# the admin credentials embedded so Mordred's elasticsearch-py client can
# connect without a separate auth config block.
def _build_es_url() -> str:
    base = os.environ.get("OPENSEARCH_URL", "https://opensearch-node1:9200")
    user = os.environ.get("OPENSEARCH_USERNAME", "")
    password = os.environ.get("OPENSEARCH_PASSWORD", "")
    if not user or not password:
        return base
    # https://user:pass@host:port — keep the scheme as-is. Percent-encode the
    # userinfo: a raw ``@``, ``:``, ``/``, ``#`` or ``?`` in the password
    # would otherwise change which host the URL points at.
    if "://" in base:
        scheme, rest = base.split("://", 1)
        return f"{scheme}://{quote(user, safe='')}:{quote(password, safe='')}@{rest}"
    return base


def _cfg_escape(value: str) -> str:
    """Escape ``%`` for sirmordred's ``configparser.ConfigParser``.

    sirmordred reads setup.cfg with the default (interpolating) parser, so
    a bare ``%`` — which every percent-encoded character has — raises
    ``InterpolationSyntaxError``. ``%%`` is read back as a literal ``%``.
    """
    return value.replace("%", "%%")


def _parse_owner(spec: str) -> tuple[int, int] | None:
    try:
        uid_s, _, gid_s = spec.partition(":")
        uid = int(uid_s)
        return uid, int(gid_s) if gid_s else uid
    except ValueError:
        return None


def _write_private(path: Path, text: str, owner: tuple[int, int] | None) -> int:
    """Atomically write ``text`` to ``path``, as private as still works.

    Returns the mode the file ended up with.
    """
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    mode = 0o600
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:  # mkstemp → 0600
            fh.write(text)
        if owner is not None and (os.geteuid(), os.getegid()) != owner:
            try:
                os.chown(tmp_name, owner[0], owner[1])
            except OSError as exc:
                if os.geteuid() != owner[0]:
                    mode = 0o644
                    _log(
                        f"WARNING: cannot chown setup.cfg to {owner[0]}:{owner[1]} "
                        f"({exc}); falling back to mode 0644 so Mordred can "
                        "still read it. Run this container as root or as the "
                        "Mordred uid to keep it 0600."
                    )
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            # Temp-file cleanup is best effort; the original error is
            # re-raised below and is the one that matters.
            pass
        raise
    return mode


def _seed_projects(projects_src: Path, projects_dst: Path, *, force: bool) -> bool:
    """Copy the seed projects.json unless a live one already exists.

    Returns ``True`` when the destination was (over)written.
    """
    has_live = projects_dst.is_file() and projects_dst.stat().st_size > 0
    if has_live and not force:
        _log(
            f"keeping existing {projects_dst} "
            f"({projects_dst.stat().st_size} bytes) — the seed is only copied "
            "when it is absent or empty (PROJECTS_JSON_FORCE_SEED=1 overrides)"
        )
        return False
    if has_live:
        backup = projects_dst.with_name(
            f"{projects_dst.name}.bak-{time.strftime('%Y%m%d-%H%M%S')}"
        )
        shutil.copyfile(projects_dst, backup)
        _log(f"PROJECTS_JSON_FORCE_SEED set — backed up live file to {backup}")
    # Copy next to the destination, then rename: Mordred / the applier never
    # see a half-written file.
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{projects_dst.name}.", dir=str(projects_dst.parent)
    )
    os.close(fd)
    try:
        shutil.copyfile(projects_src, tmp_name)
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, projects_dst)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            # Temp-file cleanup is best effort; the original error is
            # re-raised below and is the one that matters.
            pass
        raise
    _log(f"seeded projects.json → {projects_dst}")
    return True


def _render() -> int:
    template_path = Path(
        os.environ.get(
            "SETUP_CFG_TEMPLATE_PATH",
            "/workspace/templates/setup.cfg.template",
        )
    )
    projects_src = Path(
        os.environ.get(
            "PROJECTS_JSON_PATH",
            "/workspace/input/projects.json",
        )
    )
    out_dir = Path(os.environ.get("RENDERED_CONFIG_DIR", "/workspace/output"))

    if not template_path.is_file():
        _log(f"template not found: {template_path}")
        return 2
    if not projects_src.is_file():
        _log(f"projects.json not found: {projects_src}")
        return 2

    out_dir.mkdir(parents=True, exist_ok=True)

    # Build the substitution map: every env var the template might reference,
    # plus the composed ES URLs.
    es_url = _cfg_escape(_build_es_url())
    mapping: dict[str, str] = dict(os.environ)
    mapping.setdefault("ES_COLLECTION_URL", es_url)
    mapping.setdefault("ES_ENRICHMENT_URL", es_url)

    template_text = template_path.read_text(encoding="utf-8")
    rendered = string.Template(template_text).safe_substitute(mapping)

    owner_spec = os.environ.get("SETUP_CFG_OWNER", _DEFAULT_SETUP_CFG_OWNER)
    owner = _parse_owner(owner_spec)
    if owner is None:
        _log(f"ignoring malformed SETUP_CFG_OWNER={owner_spec!r} (want UID[:GID])")
    setup_cfg = out_dir / "setup.cfg"
    mode = _write_private(setup_cfg, rendered, owner)
    _log(f"wrote {setup_cfg} ({len(rendered)} bytes, mode {mode:04o})")

    force = os.environ.get("PROJECTS_JSON_FORCE_SEED", "").strip().lower() in _TRUTHY
    _seed_projects(projects_src, out_dir / "projects.json", force=force)

    return 0


if __name__ == "__main__":
    sys.exit(_render())
