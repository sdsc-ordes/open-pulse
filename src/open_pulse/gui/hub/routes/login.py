"""Custom login surface for the Open Pulse hub.

Replaces the bare browser-native Basic Auth dialog with a styled HTML
form (``templates/login.html``) that explains the project, then issues
the same session cookie the rest of the hub already trusts. The
existing ``auth.require_auth`` dependency is unchanged — it still
accepts the session cookie or a Basic credential, so curl / Postman /
the test suite all keep working untouched.

Routes:
    GET  /login          → render the form (optionally pre-fills ``next``
                           from the query string so a redirect from
                           require_auth-via-exception-handler bounces back
                           to the original URL after sign-in).
    POST /login          → validate the password against ``HUB_AUTH``
                           and, on success, issue the session cookie
                           and redirect to ``next`` (or ``/hub/``).
    POST /logout         → drop the session cookie. Redirects to /login
                           so the user lands somewhere meaningful.

A global 401-to-redirect exception handler lives in ``main.py`` —
that's the piece that turns the existing ``raise HTTPException(401)``
calls into a redirect to ``/login`` *only when* the incoming request
looks like a browser (HTML accept) rather than an API client.
"""

from __future__ import annotations

import os
from urllib.parse import quote, urlsplit

from fastapi import APIRouter, Cookie, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from ..auth import (
    _match_credential,
    clear_session,
    forwarded_client_ip,
    issue_session,
    throttle_record_failure,
    throttle_retry_after,
)

# Templates live next to the routes package; same directory as base.html.
_TEMPLATES = Jinja2Templates(
    directory=os.path.join(
        os.path.dirname(os.path.dirname(__file__)),
        "templates",
    ),
)

router = APIRouter(tags=["auth"])


def _safe_next(raw: str | None) -> str:
    """Sanitize the ``next`` redirect target.

    Only allow same-origin relative paths starting with ``/`` and
    explicitly forbid protocol-relative URLs (``//evil.example.com``)
    so an attacker can't craft a phishing redirect via the login flow.
    Falls back to ``/hub/`` on anything fishy.
    """
    if not raw:
        return "/hub/"
    # Browsers treat ``\`` as ``/`` and strip tabs / newlines before parsing,
    # so ``/\evil.example.com`` or ``/<TAB>/evil.example.com`` would leave
    # the origin. No legitimate hub path contains either — refuse them.
    if "\\" in raw or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw):
        return "/hub/"
    # Reject anything that looks like an off-site URL.
    if raw.startswith("//") or "://" in raw:
        return "/hub/"
    if not raw.startswith("/"):
        return "/hub/"
    # Sanity check: make sure urlsplit agrees it's a path-only URL.
    parts = urlsplit(raw)
    if parts.scheme or parts.netloc:
        return "/hub/"
    return raw


@router.get("/login", include_in_schema=False)
def login_form(
    request: Request,
    next: str | None = None,
    error: int | None = None,
) -> HTMLResponse:
    # Starlette 1.x signature: request is the first positional argument
    # and the context dict no longer needs to embed `request` itself.
    return _TEMPLATES.TemplateResponse(
        request,
        "login.html",
        {
            "next": _safe_next(next),
            "error": bool(error),
        },
    )


@router.post("/login", include_in_schema=False)
def login_submit(
    request: Request,
    password: str = Form(...),
    next: str = Form("/hub/"),
) -> RedirectResponse:
    target = _safe_next(next)
    # Per-client-IP lockout after repeated wrong passwords (shared with the
    # Basic-auth path). Checked before the credential so a locked-out client
    # learns nothing from further guesses.
    key = forwarded_client_ip(request)
    retry_after = throttle_retry_after(key)
    if retry_after:
        return RedirectResponse(
            f"/login?error=1&next={quote(target, safe='/')}",
            status_code=303,
            headers={"Retry-After": str(retry_after)},
        )
    # Accept admin, the env reader, AND admin-managed DB reader tokens (Gilles,
    # Aruni, …) — same resolver the API Basic-auth path uses, so a token pasted
    # into the login form behaves identically to `-u x:<token>`.
    matched = _match_credential(password)
    if matched is None:
        throttle_record_failure(key)
        # Bounce back to the form with ?error=1 and the original ?next=
        # preserved so a second attempt still lands where the user wanted.
        return RedirectResponse(
            f"/login?error=1&next={quote(target, safe='/')}",
            status_code=303,
        )
    role, token_id = matched
    # Issue the cookie + stamp the role (and token id, so this session's calls
    # log against the right token). 303 converts the POST into a GET so the
    # browser re-renders the destination page cleanly. Readers who try to land
    # on an expert-only page hit the template's role check, not a redirect.
    resp = RedirectResponse(target, status_code=303)
    issue_session(resp, role, token_id)
    return resp


@router.post("/logout", include_in_schema=False)
def logout(
    op_hub_session: str | None = Cookie(default=None),
) -> RedirectResponse:
    resp = RedirectResponse("/login", status_code=303)
    clear_session(resp, op_hub_session)
    return resp
