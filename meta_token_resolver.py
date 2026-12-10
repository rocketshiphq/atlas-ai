"""Resolve which Meta token the upload path uses for ad-account writes.

The operator's personal Facebook login stays required for identity, CSRF and
workspace membership. When a business-owned system-user token is configured
and the request's workspace is allow-listed, that token performs the writes
instead of the (expiring) personal session token. Token values are never logged.

The system user is only assigned to some ad accounts and Pages. Before an
upload uses it, ``resolve_upload_tokens_for_account`` asks Meta which Pages the
system user can advertise with on the selected ad account (one call to
``/act_X/promote_pages``, which fails when the account itself is not assigned)
and falls back to the operator's session token unless the selected Page is in
that list. Without this fallback every upload to an unassigned account or Page
fails preflight. See docs/META_SYSTEM_USER.md.
"""
import logging
import os
import time
from hashlib import sha256
from dataclasses import dataclass
from typing import Dict, List, Mapping, Optional, Tuple

import httpx

import commercial_access
import config
import organization
import session_manager

logger = logging.getLogger(__name__)

# Graph error codes that mean "this token cannot use this ad account" (as
# opposed to a transient Meta/network failure). Only these are cached.
_NO_ACCESS_ERROR_CODES = frozenset({10, 100, 200})
_ACCESS_CACHE_TTL_SECONDS = 600.0
_system_access_cache: Dict[Tuple[str, str], Tuple[List[str], float]] = {}


@dataclass(frozen=True)
class UploadTokens:
    access_token: Optional[str]
    page_access_token: Optional[str]
    source: str  # "system_user" | "session" | "none"


def _system_token_and_allowlist(env: Optional[Mapping[str, str]]):
    if env is None:
        return config.META_SYSTEM_USER_TOKEN, config.META_SYSTEM_USER_WORKSPACE_IDS
    token = (env.get("META_SYSTEM_USER_TOKEN") or "").strip() or None
    allow = frozenset(
        p.strip().lower()
        for p in (env.get("META_SYSTEM_USER_WORKSPACE_IDS", organization.text("metaSystemUserWorkspaceIds"))).split(",")
        if p.strip()
    )
    return token, allow


def _workspace_id(request) -> Optional[str]:
    try:
        ctx = commercial_access.resolve_request_access(request)
    except Exception:  # denial or resolver failure => not allow-listed
        return None
    if getattr(ctx, "resolution_error", None):
        return None
    ws = getattr(ctx, "workspace_id", None)
    return str(ws).strip().lower() if ws else None


def resolve_upload_tokens(request, *, env: Optional[Mapping[str, str]] = None) -> UploadTokens:
    return _resolve_upload_tokens(request, env=env, allow_public_pool=False)


def _resolve_upload_tokens(
    request, *, env: Optional[Mapping[str, str]], allow_public_pool: bool
) -> UploadTokens:
    session_token = session_manager.get_session_data(request, "access_token")
    session_page_token = session_manager.get_session_data(request, "page_access_token")
    meta_user_id = session_manager.get_session_data(request, "meta_user_id")
    system_token, allow = _system_token_and_allowlist(env)

    if system_token and meta_user_id and (
        allow_public_pool or not commercial_access.commercial_public_access_enabled(env)
    ):
        workspace_id = _workspace_id(request)
        if workspace_id and workspace_id in allow:
            if not commercial_access.commercial_public_access_enabled(env):
                logger.info("Meta upload token source=system_user workspace=%s", workspace_id)
            return UploadTokens(system_token, system_token, "system_user")

    if session_token:
        logger.info("Meta upload token source=session")
        return UploadTokens(session_token, session_page_token or session_token, "session")
    if commercial_access.commercial_public_access_enabled(env):
        return UploadTokens(None, None, "none")
    return UploadTokens(None, session_page_token or None, "none")


def _clean_account_id(account_id) -> str:
    raw = str(account_id or "").strip()
    return raw[4:] if raw.startswith("act_") else raw


def _reset_system_access_cache_for_tests() -> None:
    _system_access_cache.clear()


async def system_user_promotable_pages(token: str, account_id) -> Optional[List[str]]:
    """Return the Page ids this token can advertise with on ``account_id``.

    A list (possibly empty) means Meta gave a definitive answer and is cached
    for ``_ACCESS_CACHE_TTL_SECONDS``. An empty list also covers "the token
    cannot access this ad account at all". None means the probe could not be
    completed (network error, unexpected Meta error) and is never cached.
    """
    clean_id = _clean_account_id(account_id)
    if not clean_id or not token:
        return None

    now = time.monotonic()
    cache_key = (sha256(token.encode("utf-8")).hexdigest(), clean_id)
    cached = _system_access_cache.get(cache_key)
    if cached and now - cached[1] < _ACCESS_CACHE_TTL_SECONDS:
        return cached[0]

    url = f"https://graph.facebook.com/{config.FACEBOOK_API_VERSION}/act_{clean_id}/promote_pages"
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.get(url, params={"access_token": token, "fields": "id", "limit": 100})
            result = response.json()
    except Exception as exc:  # network / malformed response
        logger.warning("Meta access probe failed for act_%s: %s", clean_id, type(exc).__name__)
        return None

    if not isinstance(result, dict):
        return None
    error = result.get("error")
    if error is None:
        data = result.get("data")
        if not isinstance(data, list) or any(not isinstance(p, dict) for p in data):
            return None
        pages = [str(p.get("id")) for p in data if p.get("id")]
        if not pages:
            logger.warning("Meta token has no advertisable Pages on act_%s", clean_id)
        _system_access_cache[cache_key] = (pages, now)
        return pages

    code = error.get("code") if isinstance(error, dict) else None
    if code in _NO_ACCESS_ERROR_CODES:
        logger.warning(
            "Meta token cannot access act_%s (code=%s): %s", clean_id, code, error.get("message")
        )
        _system_access_cache[cache_key] = ([], now)
        return []

    logger.warning("Meta access probe for act_%s returned code=%s; not cached", clean_id, code)
    return None


async def resolve_upload_tokens_for_account(
    request, account_id, page_id=None, *, env: Optional[Mapping[str, str]] = None
) -> UploadTokens:
    """Like ``resolve_upload_tokens`` but only hands back the system-user token
    when it can advertise with ``page_id`` on ``account_id``; otherwise the
    operator's session token is used when one exists."""
    public_bridge = commercial_access.commercial_public_access_enabled(env)
    tokens = _resolve_upload_tokens(request, env=env, allow_public_pool=True)
    clean_id = _clean_account_id(account_id)
    if tokens.source != "system_user":
        return tokens

    session_token = session_manager.get_session_data(request, "access_token")
    session_page_token = session_manager.get_session_data(request, "page_access_token")
    if public_bridge and not session_token:
        return UploadTokens(None, None, "none")
    if public_bridge and (not clean_id.isascii() or not clean_id.isdecimal()):
        return UploadTokens(session_token, session_page_token or session_token, "session")
    if not clean_id:
        return tokens

    pages = await system_user_promotable_pages(tokens.access_token, clean_id)
    page = str(page_id or "").strip()
    if pages is not None and page and page in pages:
        if not public_bridge:
            return tokens
        try:
            personal_pages = await system_user_promotable_pages(session_token, clean_id)
        except Exception as exc:
            logger.warning("Personal Meta access probe failed for act_%s: %s", clean_id, type(exc).__name__)
            personal_pages = None
        if personal_pages is not None and page in personal_pages:
            logger.info("Meta upload token source=system_user (public bridge personal access verified on act_%s)", clean_id)
            return tokens
        logger.info("Meta upload token source=session (public bridge personal access unverified on act_%s)", clean_id)
        return UploadTokens(session_token, session_page_token or session_token, "session")

    if not session_token:
        # Nothing to fall back to; preflight will report the Meta error.
        return tokens

    if pages is None:
        reason = "could not be verified for"
    elif not pages:
        reason = "has no access to the account or any of its Pages on"
    elif not page:
        reason = "cannot be used without a selected Page on"
    else:
        reason = f"is not assigned Page {page} on"
    logger.info("Meta upload token source=session (system user %s act_%s)", reason, clean_id)
    return UploadTokens(session_token, session_page_token or session_token, "session")
