"""CSRF protection for cookie-authenticated browser mutations.

Stripe webhooks, OAuth callbacks, and Cloud Tasks use their own purpose-bound
credentials and must not use this browser principal.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from urllib.parse import urlsplit

from fastapi import HTTPException, Request

from session_manager import get_session_data, set_session_data


CSRF_DIGEST_SESSION_KEY = "csrf_token_digest"
CSRF_HEADER_NAME = "X-CSRF-Token"
MAX_CSRF_TOKEN_LENGTH = 512


def _normalized_origin(value: str) -> str:
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""
    if parsed.username or parsed.password:
        return ""
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"


def _expected_origin(request: Request, public_origin: str | None) -> str:
    configured = public_origin or os.getenv("PUBLIC_APP_ORIGIN")
    if configured:
        origin = _normalized_origin(configured)
    else:
        origin = _normalized_origin(f"{request.url.scheme}://{request.url.netloc}")
    if not origin:
        raise HTTPException(status_code=403, detail="Invalid request origin")
    return origin


def issue_csrf_token(request: Request) -> str:
    """Issue a new token and persist only its digest in the active session."""
    token = secrets.token_urlsafe(32)
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    set_session_data(request, CSRF_DIGEST_SESSION_KEY, digest)
    return token


def csrf_token_for_response(request: Request) -> str:
    """Rotate and return a plaintext token for a same-origin UI response."""
    return issue_csrf_token(request)


def require_same_origin(
    request: Request,
    *,
    public_origin: str | None = None,
) -> None:
    expected = _expected_origin(request, public_origin)
    origin = request.headers.get("origin")
    if origin:
        supplied = _normalized_origin(origin)
    else:
        referer = request.headers.get("referer")
        supplied = _normalized_origin(referer) if referer else ""
    if not supplied or not hmac.compare_digest(supplied, expected):
        raise HTTPException(status_code=403, detail="Cross-origin request rejected")


def require_csrf(
    request: Request,
    *,
    header_name: str = CSRF_HEADER_NAME,
    public_origin: str | None = None,
) -> None:
    """Require exact same-origin provenance and a session-bound token digest."""
    require_same_origin(request, public_origin=public_origin)

    getlist = getattr(request.headers, "getlist", None)
    supplied_values = getlist(header_name) if callable(getlist) else []
    if not supplied_values:
        supplied = request.headers.get(header_name)
        supplied_values = [supplied] if supplied is not None else []
    if len(supplied_values) != 1:
        raise HTTPException(status_code=403, detail="Invalid CSRF token")
    token = supplied_values[0]
    if not isinstance(token, str) or not token or len(token) > MAX_CSRF_TOKEN_LENGTH:
        raise HTTPException(status_code=403, detail="Invalid CSRF token")

    expected_digest = get_session_data(request, CSRF_DIGEST_SESSION_KEY)
    if not isinstance(expected_digest, str) or len(expected_digest) != 64:
        raise HTTPException(status_code=403, detail="Invalid CSRF token")
    supplied_digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    if not hmac.compare_digest(supplied_digest, expected_digest):
        raise HTTPException(status_code=403, detail="Invalid CSRF token")


async def require_browser_mutation(request: Request) -> None:
    require_csrf(request)
