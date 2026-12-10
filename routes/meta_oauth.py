"""
Meta (Facebook) OAuth routes for Atlas.

Contains:
- OAuth authentication flow (/auth, /callback, /status, /logout)
"""
import logging
import os
import time
import uuid
from typing import Optional
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse

from commercial_access import (
    commercial_public_access_enabled,
    require_workspace_access,
    workspace_status_payload,
)
from csrf import csrf_token_for_response, require_csrf
from config import (
    FACEBOOK_API_VERSION,
    FACEBOOK_APP_ID,
    FACEBOOK_APP_SECRET,
    FACEBOOK_OAUTH_BOOTSTRAP_BUSINESS_MANAGEMENT,
    FACEBOOK_REDIRECT_URI,
)
from session_manager import (
    get_session_id,
    get_session_data,
    set_session_data,
    set_oauth_start_session_data,
    clear_session,
    rotate_session,
)
from persistence.workspaces import WorkspacePersistenceError

# Create router
router = APIRouter(prefix="/api/meta", tags=["meta-oauth"])

# Logger
logger = logging.getLogger(__name__)

PENDING_OWNER_CLAIM_SESSION_KEY = "pending_owner_auth_token"
MAX_CLAIM_TOKEN_LENGTH = 512


def _workspace_repository(request: Request):
    return getattr(request.app.state, "workspace_repository", None)


def _is_production_runtime() -> bool:
    explicit = os.getenv("ENVIRONMENT", "").strip().lower()
    return bool(os.getenv("RAILWAY_ENVIRONMENT") or os.getenv("K_SERVICE")) or explicit in {
        "production",
        "prod",
        "staging",
    }


@router.post("/claim")
async def bind_owner_claim(request: Request):
    """Bind an owner claim to an existing browser session without echoing it."""
    session_id = get_session_id(request)
    if not session_id:
        raise HTTPException(status_code=401, detail="Pre-authentication session required")
    require_csrf(request)

    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Invalid claim request") from exc
    claim_token = payload.get("claim_token") if isinstance(payload, dict) else None
    if (
        not isinstance(claim_token, str)
        or len(claim_token) < 32
        or len(claim_token) > MAX_CLAIM_TOKEN_LENGTH
    ):
        raise HTTPException(status_code=400, detail="Claim unavailable")

    repository = _workspace_repository(request)
    if repository is None:
        raise HTTPException(status_code=503, detail="Onboarding is unavailable")
    try:
        repository.bind_claim_to_session(claim_token, session_id=session_id)
    except WorkspacePersistenceError as exc:
        # Deliberately collapse unknown, expired, used, and wrong-session claims.
        raise HTTPException(status_code=400, detail="Claim unavailable") from exc

    # The sensitive-key marker ensures the shared session backend encrypts this
    # short-lived bearer until the verified callback consumes it.
    set_session_data(request, PENDING_OWNER_CLAIM_SESSION_KEY, claim_token)
    return {"success": True, "next": "/api/meta/auth"}


async def _exchange_for_long_lived_token(short_lived_token: str) -> Optional[dict]:
    """Exchange a short-lived Meta user token (~1-2h) for a long-lived one (~60d).

    Meta has no refresh-token flow; the mitigation for a token expiring mid-batch
    is to obtain a long-lived token at login so it lasts ~60 days instead of an
    hour or two. Returns {"access_token", "expires_in"} on success, or None on any
    failure (the caller falls back to the short-lived token).
    """
    if not (FACEBOOK_APP_ID and FACEBOOK_APP_SECRET and short_lived_token):
        return None
    url = f"https://graph.facebook.com/{FACEBOOK_API_VERSION}/oauth/access_token"
    params = {
        "grant_type": "fb_exchange_token",
        "client_id": FACEBOOK_APP_ID,
        "client_secret": FACEBOOK_APP_SECRET,
        "fb_exchange_token": short_lived_token,
    }
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.get(url, params=params)
            data = resp.json()
        if "error" in data or not data.get("access_token"):
            logger.warning(f"Long-lived Meta token exchange failed: {data.get('error')}")
            return None
        logger.info("Exchanged short-lived Meta token for a long-lived token")
        return data
    except Exception as e:
        logger.error(f"Long-lived Meta token exchange error: {e}")
        return None


# ============ OAuth Endpoints ============

@router.get("/auth")
async def meta_auth(request: Request):
    """Redirect user to Facebook OAuth"""
    # ads_management covers both reading and managing ads. Requesting the
    # separate ads_read permission blocks non-role users when that redundant
    # permission does not have Live access in the Meta app.
    scopes = ["ads_management", "pages_read_engagement", "pages_show_list"]
    if FACEBOOK_OAUTH_BOOTSTRAP_BUSINESS_MANAGEMENT:
        scopes.append("business_management")
    state = str(uuid.uuid4())

    set_oauth_start_session_data(request, "oauth_state", state)

    oauth_params = {
        "client_id": FACEBOOK_APP_ID,
        "redirect_uri": FACEBOOK_REDIRECT_URI,
        "scope": ",".join(scopes),
        "state": state,
    }
    if FACEBOOK_OAUTH_BOOTSTRAP_BUSINESS_MANAGEMENT:
        # Installing a business app on a system user is blocked by Meta's
        # business-level 2FA policy unless the operator freshly authenticates.
        oauth_params["auth_type"] = "reauthenticate"
    oauth_url = (
        f"https://www.facebook.com/{FACEBOOK_API_VERSION}/dialog/oauth?"
        + urlencode(oauth_params)
    )

    logger.info(f"Redirecting to Facebook OAuth...")
    return RedirectResponse(url=oauth_url)


@router.get("/callback")
async def meta_callback(request: Request, code: str = None, error: str = None, state: str = None):
    """Handle Facebook OAuth callback"""
    stored_state = get_session_data(request, "oauth_state")
    if not stored_state or state != stored_state:
        logger.warning("Invalid Meta OAuth state")
        return RedirectResponse(url="/?error=invalid_state")

    # Consume before any exchange or other remote work. A failure later in this
    # callback requires a fresh authorization attempt rather than permitting replay.
    set_session_data(request, "oauth_state", None)

    if error:
        logger.error(f"OAuth error: {error}")
        return RedirectResponse(url="/?error=oauth_denied")

    if not code:
        logger.error("No authorization code received")
        return RedirectResponse(url="/?error=no_code")

    try:
        # Exchange code for access token
        token_url = f"https://graph.facebook.com/{FACEBOOK_API_VERSION}/oauth/access_token"
        params = {
            "client_id": FACEBOOK_APP_ID,
            "client_secret": FACEBOOK_APP_SECRET,
            "redirect_uri": FACEBOOK_REDIRECT_URI,
            "code": code
        }

        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.get(token_url, params=params)
            token_data = response.json()

        if "error" in token_data:
            logger.error(f"Token exchange error: {token_data['error']}")
            return RedirectResponse(url="/?error=token_exchange_failed")

        access_token = token_data.get("access_token")

        # Upgrade the short-lived token (~1-2h) to a long-lived one (~60d) so a
        # long batch does not outlive the token. Falls back to short-lived on any
        # exchange failure.
        long_lived = await _exchange_for_long_lived_token(access_token)
        token_expires_at = None
        if long_lived and long_lived.get("access_token"):
            access_token = long_lived["access_token"]
            expires_in = long_lived.get("expires_in")
            if isinstance(expires_in, int) and expires_in > 0:
                token_expires_at = time.time() + expires_in

        profile = await _fetch_meta_user_profile(access_token)

        meta_user_id = profile.get("id")
        if not isinstance(meta_user_id, str) or not meta_user_id.strip():
            logger.warning("Meta OAuth profile did not contain a verified user id")
            return RedirectResponse(url="/?error=profile_failed")
        meta_user_id = meta_user_id.strip()

        session_id = get_session_id(request)
        if not session_id:
            logger.warning("Meta OAuth callback has no active pre-authentication session")
            return RedirectResponse(url="/?error=session_expired")

        repository = _workspace_repository(request)
        pending_claim = get_session_data(request, PENDING_OWNER_CLAIM_SESSION_KEY)
        binding = None
        public_access = commercial_public_access_enabled()
        if not public_access:
            if pending_claim:
                if repository is None:
                    return RedirectResponse(url="/?error=onboarding_unavailable")
                try:
                    binding = repository.consume_owner_claim(
                        pending_claim,
                        session_id=session_id,
                        meta_user_id=meta_user_id,
                        meta_user_name=profile.get("name"),
                    )
                except WorkspacePersistenceError:
                    logger.warning("Owner onboarding claim could not be consumed")
                    return RedirectResponse(url="/?error=claim_unavailable")
            elif repository is not None:
                binding = repository.get_identity(meta_user_id)

        if not binding or binding.get("status") != "active":
            if _is_production_runtime() and not public_access:
                clear_session(request)
                logger.warning("Meta OAuth identity is not present in the workspace directory")
                return RedirectResponse(url="/login?error=access_not_granted")

            # Local/bootstrap compatibility plus the explicit temporary public
            # production bridge. The public bridge resolves only a verified Meta
            # identity and always returns a non-billing operator.
            set_session_data(request, "access_token", access_token)
            set_session_data(request, "meta_user_id", meta_user_id)
            if profile.get("name"):
                set_session_data(request, "meta_user_name", profile["name"])
            try:
                legacy_status = require_workspace_access(request, capability="read")
            except HTTPException:
                clear_session(request)
                return RedirectResponse(url="/login?error=access_not_granted")
            binding = {
                "workspace_id": legacy_status["workspace_id"],
                "role": legacy_status["role"],
                "status": "active",
            }

        # Establish the verified identity on the existing pre-auth session, then
        # atomically rotate it so a retained pre-auth cookie cannot fixate login.
        set_session_data(request, "access_token", access_token)
        if token_expires_at is not None:
            # Key deliberately avoids the substring "access_token" so the session
            # encryptor does not treat this plain timestamp as a secret.
            set_session_data(request, "meta_token_expires_at", token_expires_at)
        set_session_data(request, "meta_user_id", meta_user_id)
        if profile.get("name"):
            set_session_data(request, "meta_user_name", profile["name"])
        set_session_data(request, "workspace_id", binding["workspace_id"])
        set_session_data(request, "workspace_role", binding["role"])
        set_session_data(request, PENDING_OWNER_CLAIM_SESSION_KEY, None)
        rotate_session(request, reason="meta_authentication")

        logger.info("Meta OAuth authentication succeeded")

        # Redirect to account selection
        return RedirectResponse(url="/?authenticated=true")

    except Exception as e:
        logger.error(f"OAuth callback error: {e}")
        return RedirectResponse(url="/?error=callback_failed")


@router.get("/status")
async def get_auth_status(request: Request):
    """Check authentication status"""
    access_token = get_session_data(request, "access_token")
    account_id = get_session_data(request, "account_id")
    page_id = get_session_data(request, "page_id")
    meta_user_id = get_session_data(request, "meta_user_id")
    meta_user_name = get_session_data(request, "meta_user_name")

    return {
        "authenticated": bool(access_token),
        "account_selected": bool(account_id),
        "account_id": account_id,
        "page_id": page_id,
        "meta_user_id": meta_user_id,
        "meta_user_name": meta_user_name,
        "csrf_token": csrf_token_for_response(request) if access_token else None,
        "workspace": workspace_status_payload(request),
    }


@router.post("/logout")
async def logout(request: Request):
    """Clear session"""
    require_csrf(request)
    clear_session(request)
    return {"success": True}


async def _fetch_meta_user_profile(access_token: str) -> dict:
    if not access_token:
        return {}
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.get(
                f"https://graph.facebook.com/{FACEBOOK_API_VERSION}/me",
                params={"access_token": access_token, "fields": "id,name"},
            )
        data = response.json()
        if "error" in data:
            logger.warning("Could not fetch Meta profile: %s", data["error"])
            return {}
        return {"id": data.get("id"), "name": data.get("name")}
    except Exception as exc:
        logger.warning("Could not fetch Meta profile: %s", exc)
        return {}
