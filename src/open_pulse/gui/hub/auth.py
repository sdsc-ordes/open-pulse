"""Role-aware password gate for the hub.

Two passwords, two roles:

  * ``HUB_AUTH``         — admin. Full UI, every mutating endpoint
                           allowed (subject to HUB_READONLY).
  * ``HUB_AUTH_READER``  — reader. Same read endpoints as admin, but
                           ``require_writable`` rejects with 403 and
                           the sidebar drops the operator-only tabs
                           (Stack, Settings, Quests, GrimoireLab
                           Projects). Optional — leave empty to keep
                           admin-only behaviour.

A successful form login issues a session cookie whose server-side
entry stamps the role (Basic-auth clients are re-checked per request). ``require_writable`` checks the
role on every protected route; the template context exposes it as
``request.state.user_role`` so the sidebar / per-page UI can hide
controls a reader can't use.
"""

from __future__ import annotations

import hmac
import ipaddress
import secrets
import threading
import time
from typing import Annotated, Literal

from fastapi import Cookie, Depends, HTTPException, Request, Response, status
from fastapi.concurrency import run_in_threadpool
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from . import tokens
from .config import Settings, load_settings

_SETTINGS = load_settings()
_basic = HTTPBasic(auto_error=False)

Role = Literal["admin", "reader"]

# In-memory session store: cookie value -> (role, reader_token_id, expires_at).
# The hub is single-process and short-lived; no need for Redis here. token_id
# is set only for sessions authenticated by a DB-managed reader token, so a
# cookie-based follow-up request still logs against the right token.
# ``expires_at`` (epoch seconds) is enforced server-side on every lookup — the
# cookie's own max-age is only a hint to the browser. Sessions are minted by
# the login form only (Basic-auth API clients re-present their credential on
# every request and never get one), and the store is capped so it can't grow
# without bound.
_SESSIONS: dict[str, tuple[Role, int | None, float]] = {}
_SESSIONS_LOCK = threading.Lock()
_SESSION_TTL_SECONDS = 60 * 60 * 12  # 12h
_MAX_SESSIONS = 5000
_COOKIE_NAME = "op_hub_session"

# Failed-credential throttle: key (normally the client IP) -> timestamps of
# recent failures. More than ``_THROTTLE_MAX_FAILURES`` inside the window locks
# the key out (429) until the oldest failures age out. Successes never count
# and never reset the counter (a valid reader must not be able to wipe the
# slate between guesses at the admin password).
_THROTTLE_WINDOW_SECONDS = 300.0
_THROTTLE_MAX_FAILURES = 10
_THROTTLE_MAX_KEYS = 4096
_FAILURES: dict[str, list[float]] = {}
_FAILURES_LOCK = threading.Lock()


def client_ip(request: Request) -> str:
    """The TCP peer address. Ignores ``X-Forwarded-For``; throttling uses
    :func:`forwarded_client_ip`, which trusts the header only from in-network
    proxies."""
    return request.client.host if request.client else "unknown"


def forwarded_client_ip(request: Request) -> str:
    """Throttle key for the login surfaces: ``<peer>|<original client>`` when
    the request was relayed by an in-network reverse proxy (the edge proxy,
    or the SPARQL proxy's ``forward_auth``), else the peer address.

    ``X-Forwarded-For`` is honoured only when the peer is a private /
    loopback address (i.e. a sibling container), so every real client behind
    the proxy gets its own bucket instead of all of them sharing — and
    locking out — the proxy's IP, while a direct caller on a public address
    can't mint fresh buckets by spoofing the header."""
    peer = client_ip(request)
    try:
        trusted = not ipaddress.ip_address(peer).is_global
    except ValueError:
        trusted = False
    if trusted:
        fwd = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        if fwd:
            return f"{peer}|{fwd[:64]}"
    return peer


def throttle_retry_after(key: str) -> int:
    """Seconds until ``key`` may try again, or ``0`` when it isn't locked."""
    now = time.time()
    with _FAILURES_LOCK:
        hits = [t for t in _FAILURES.get(key, ()) if now - t < _THROTTLE_WINDOW_SECONDS]
        if hits:
            _FAILURES[key] = hits
        else:
            _FAILURES.pop(key, None)
        if len(hits) < _THROTTLE_MAX_FAILURES:
            return 0
        return max(1, int(hits[0] + _THROTTLE_WINDOW_SECONDS - now) + 1)


def throttle_record_failure(key: str) -> None:
    now = time.time()
    with _FAILURES_LOCK:
        hits = _FAILURES.setdefault(key, [])
        hits.append(now)
        del hits[:-_THROTTLE_MAX_FAILURES]
        if len(_FAILURES) > _THROTTLE_MAX_KEYS:
            for k in [
                k
                for k, v in _FAILURES.items()
                if not v or now - v[-1] >= _THROTTLE_WINDOW_SECONDS
            ]:
                del _FAILURES[k]
            while len(_FAILURES) > _THROTTLE_MAX_KEYS:
                del _FAILURES[next(iter(_FAILURES))]


def _too_many_attempts(retry_after: int) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail="Too many failed sign-in attempts. Try again later.",
        headers={"Retry-After": str(retry_after)},
    )


def _const_eq(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def _match_role(password: str) -> Role | None:
    """Return the role the password authenticates as, or None on mismatch.

    Admin wins ties — if somebody set HUB_AUTH and HUB_AUTH_READER to the
    same value (don't), we honour the higher-privilege match. The reader
    arm is skipped when ``auth_token_reader`` is empty so the legacy
    single-password deploy stays untouched.
    """
    if _const_eq(password, _SETTINGS.auth_token):
        return "admin"
    if _SETTINGS.auth_token_reader and _const_eq(password, _SETTINGS.auth_token_reader):
        return "reader"
    return None


def _match_credential(password: str) -> tuple[Role, int | None] | None:
    """Resolve a presented secret to ``(role, reader_token_id)``.

    Admin password → ``("admin", None)``; the env ``HUB_AUTH_READER`` →
    ``("reader", None)``; otherwise a DB-managed reader token →
    ``("reader", <id>)``. ``None`` on mismatch. The token id lets us attribute
    per-token activity for the Users panel."""
    role = _match_role(password)
    if role is not None:
        return (role, None)
    tid = tokens.match_token(password)
    if tid is not None:
        return ("reader", tid)
    return None


def get_settings() -> Settings:
    return _SETTINGS


def session_info(token: str | None) -> tuple[Role | None, int | None]:
    """(role, reader_token_id) for a session cookie value, or (None, None).
    Expired sessions are dropped here, so every caller enforces the TTL."""
    if not token:
        return (None, None)
    with _SESSIONS_LOCK:
        entry = _SESSIONS.get(token)
        if entry is None:
            return (None, None)
        role, token_id, expires_at = entry
        if expires_at <= time.time():
            del _SESSIONS[token]
            return (None, None)
    return (role, token_id)


def session_role(token: str | None) -> Role | None:
    """Look up the role attached to a session cookie value, or None if
    the cookie is missing / expired / forged."""
    return session_info(token)[0]


def issue_session(
    response: Response, role: Role = "admin", token_id: int | None = None
) -> str:
    token = secrets.token_urlsafe(32)
    now = time.time()
    with _SESSIONS_LOCK:
        if len(_SESSIONS) >= _MAX_SESSIONS:
            for k in [k for k, v in _SESSIONS.items() if v[2] <= now]:
                del _SESSIONS[k]
            # Still full of live sessions → evict the oldest (dicts keep
            # insertion order, and the TTL is uniform).
            while len(_SESSIONS) >= _MAX_SESSIONS:
                del _SESSIONS[next(iter(_SESSIONS))]
        _SESSIONS[token] = (role, token_id, now + _SESSION_TTL_SECONDS)
    response.set_cookie(
        _COOKIE_NAME,
        token,
        httponly=True,
        samesite="lax",
        max_age=_SESSION_TTL_SECONDS,
    )
    return token


def clear_session(response: Response, token: str | None) -> None:
    if token:
        with _SESSIONS_LOCK:
            _SESSIONS.pop(token, None)
    response.delete_cookie(_COOKIE_NAME)


def purge_token_sessions(token_id: int) -> int:
    """Drop every live session minted from reader token ``token_id`` (called
    when the token is revoked). Returns how many were removed."""
    with _SESSIONS_LOCK:
        doomed = [k for k, v in _SESSIONS.items() if v[1] == token_id]
        for k in doomed:
            del _SESSIONS[k]
    return len(doomed)


tokens.on_revoke(purge_token_sessions)


def _log_token_call(request: Request, token_id: int | None) -> None:
    if token_id is not None:
        tokens.log_access(
            token_id,
            request.method,
            request.url.path + (f"?{request.url.query}" if request.url.query else ""),
        )


def _authenticate(
    request: Request,
    creds: HTTPBasicCredentials | None,
    op_hub_session: str | None,
) -> tuple[str, ...]:
    """Blocking half of :func:`require_auth` (SQLite lookups) — runs in the
    threadpool. Stamps ``request.state`` and returns the caller's named-graph
    ceiling (``()`` = unrestricted)."""
    role, token_id = session_info(op_hub_session)
    if role is not None:
        # Re-check the backing token on every request: a revoked token's
        # session dies immediately, and scope edits apply without re-login.
        scope = tokens.active_scope_graphs(token_id)
        if scope is None:
            with _SESSIONS_LOCK:
                _SESSIONS.pop(op_hub_session or "", None)
        else:
            request.state.user_role = role
            request.state.token_id = token_id
            _log_token_call(request, token_id)
            return scope

    if creds is not None:
        # Keyed per real client: public traffic arrives via the edge proxy,
        # so the bare peer address would put every visitor in one bucket.
        key = forwarded_client_ip(request)
        retry_after = throttle_retry_after(key)
        if retry_after:
            raise _too_many_attempts(retry_after)
        matched = _match_credential(creds.password)
        if matched is not None:
            role, token_id = matched
            # No session is minted here: an API client re-sends its Basic
            # credential on every request, so a cookie per call would only
            # grow the session store. Browsers get theirs from POST /login.
            request.state.user_role = role
            request.state.token_id = token_id
            _log_token_call(request, token_id)
            return tokens.active_scope_graphs(token_id) or ()
        throttle_record_failure(key)

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required",
        headers={"WWW-Authenticate": 'Basic realm="open-pulse-hub"'},
    )


def _apply_scope(graphs: tuple[str, ...]) -> None:
    """Pin the caller's per-token named-graph ceiling for this request.

    Must run in the request's own task (i.e. from an ``async def``
    dependency): a contextvar set inside a sync dependency is lost, because
    the threadpool runs it in a *copy* of the context. Set here, it is
    inherited by the endpoint — directly for ``async def`` handlers, and via
    the context copy the threadpool takes for sync ``def`` handlers and
    ``asyncio.to_thread``. Always set (even to ``()``) so a value can never
    carry over from anything else that ran in this context."""
    # Imported lazily: ``knowledge.stores`` imports this module.
    from .knowledge import stores

    stores.set_scope_graphs(graphs)


async def require_auth(
    request: Request,
    response: Response,
    creds: Annotated[HTTPBasicCredentials | None, Depends(_basic)] = None,
    op_hub_session: Annotated[str | None, Cookie()] = None,
) -> None:
    """Accept either a valid session cookie or correct Basic credentials.

    Sets ``request.state.user_role`` (``"admin"`` or ``"reader"``) so
    downstream routes + templates can branch on it, and pins the caller's
    per-token named-graph ceiling (``stores.set_scope_graphs``) for the rest
    of the request. Basic credentials are checked on every request (no
    session is issued for them) and wrong ones are throttled per client.

    ``async`` on purpose — see :func:`_apply_scope`; the blocking credential /
    token lookups are pushed to the threadpool.
    """
    scope = await run_in_threadpool(_authenticate, request, creds, op_hub_session)
    _apply_scope(scope)


async def maybe_require_auth(
    request: Request,
    response: Response,
    creds: Annotated[HTTPBasicCredentials | None, Depends(_basic)] = None,
    op_hub_session: Annotated[str | None, Cookie()] = None,
) -> None:
    """Auth bypass for /hub/** when HUB_PUBLIC_KNOWLEDGE=true.

    Same accept-rules as :func:`require_auth`, but a flip of the env flag
    turns the knowledge surface into a fully public catalog. Mounted on
    the hub routes only; the rest of the dashboard stays gated.
    """
    if _SETTINGS.public_knowledge:
        _apply_scope(())
        return
    await require_auth(request, response, creds, op_hub_session)


def require_writable(
    request: Request,
    op_hub_session: Annotated[str | None, Cookie()] = None,
) -> None:
    """Block every mutating endpoint when either:

      - ``HUB_READONLY=true`` is set on the hub (global kill-switch),
      - the calling session is a reader (logged in with HUB_AUTH_READER).

    Composed with ``require_auth`` on routes that change server-side
    state — stack up/down, container start/stop/restart, projects
    apply, pipeline run/stop, crawler job control. Read-only queries
    (databases/duckdb/query, ai/chat, dashboards) skip this dependency
    so the hub stays usable in observer mode.

    Returns 403 with a stable JSON shape so a UI button click and a
    direct curl both get the same readable error.
    """
    if _SETTINGS.read_only:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Hub is running in read-only mode (HUB_READONLY=true). "
                "Mutating endpoints are disabled — run the change from "
                "the operator CLI instead."
            ),
        )
    # `request.state.user_role` is populated by require_auth running
    # earlier in the dependency chain on every protected route. Fall
    # back to a cookie lookup so this dep also works when wired alone.
    role = getattr(request.state, "user_role", None) or session_role(op_hub_session)
    if role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Reader sessions can't trigger mutating endpoints. "
                "Sign out and log in with the admin password to make "
                "this change."
            ),
        )


def require_admin(
    request: Request,
    op_hub_session: Annotated[str | None, Cookie()] = None,
) -> None:
    """Admin-only gate for operator *pages* (Status, Services, Logs,
    Resources, Stack, Quests, GrimoireLab Projects).

    Unlike :func:`require_writable` this ignores ``HUB_READONLY`` — those
    pages are read-only views an admin still needs on a locked-down deploy;
    the distinction here is purely role (admin vs reader). Readers get a 403
    so the operator surface is invisible to a viewer even by direct URL, not
    just hidden in the nav.

    Compose AFTER ``require_auth`` (which stamps ``request.state.user_role``);
    falls back to the session cookie so it also works mounted alone.
    """
    role = getattr(request.state, "user_role", None) or session_role(op_hub_session)
    if role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "This page is operator-only. Sign in with the admin password "
                "to view it."
            ),
        )
