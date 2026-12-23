"""
Meta (Facebook) Account and Page routes for Atlas.

Contains:
- Account listing (/accounts)
- Page listing and management (/pages, /page/{page_id})
- Account/page selection (/select-account)
- Debug utilities (/debug/page/{page_id})
"""
import asyncio
import logging
import time
import traceback
from typing import Optional

import httpx
from fastapi import APIRouter, HTTPException, Request

from config import FACEBOOK_API_VERSION
from routes.meta_ads import _fetch_with_retry
from session_manager import get_session_data, set_session_data

# Create router
router = APIRouter(prefix="/api/meta", tags=["meta-accounts"])

# Logger
logger = logging.getLogger(__name__)

PAGES_CACHE_TTL_SECONDS = 300


def _public_page(page: dict) -> dict:
    """Only identifiers and display names belong in the page picker."""
    return {"id": page["id"], "name": page.get("name", "")}


def _pages_cache_get(request: Request, account_id: str) -> Optional[list]:
    """Read the per-account pages cache. Keying by account_id is what makes the
    no-fanout design safe: switching accounts only invalidates that account's
    entry, not every account's. The legacy unkeyed shape (a single dict with
    'pages'+'fetched_at' at the top level) is treated as a miss so old sessions
    upgrade transparently on next fetch.
    """
    cache = get_session_data(request, "pages_cache")
    if not isinstance(cache, dict):
        return None
    entry = cache.get(account_id)
    if not entry or "fetched_at" not in entry or "pages" not in entry:
        return None
    if time.time() - entry["fetched_at"] > PAGES_CACHE_TTL_SECONDS:
        return None
    return entry["pages"]


def _pages_cache_set(request: Request, account_id: str, pages: list) -> None:
    cache = get_session_data(request, "pages_cache")
    if not isinstance(cache, dict):
        cache = {}
    cache[account_id] = {"pages": pages, "fetched_at": time.time()}
    set_session_data(request, "pages_cache", cache)


TOKEN_EXPIRED_CODES = {190, 102, 463, 458, 459, 460, 467}


# How to grant Page access, spelled out once so every page-permission error
# tells the user the same concrete steps instead of a vague "check Business Manager".
_GRANT_STEPS = (
    "Fix: in Meta Business Settings go to Accounts → Pages → [the Page] → Assign People "
    "→ add your user and tick the 'Advertise' task. If the Page lives in the client's "
    "Business Manager, ask them to share it with your Business as a partner with the "
    "Advertise task."
)


def _page_access_denied_detail(
    page_id: str,
    clean_account: str,
    promote_pages_count: int,
    meta_code,
    meta_message: str,
) -> str:
    """Explain WHY a page can't be used, branching on how many pages the account returned.

    The distinction matters because the two cases have different fixes and we
    got it wrong before: a user with zero promotable pages on an account was
    told to check whether "the page is connected to an ad account you own",
    which sent them looking at the ad-account link (which was fine) instead of
    at their own missing Page role.

    0 pages  -> the user has no Page access on this ad account at all.
    N pages  -> the user has Page access here, just not to THIS page.
    """
    if promote_pages_count == 0:
        return (
            f"You don't have access to any Facebook Page on ad account act_{clean_account}, "
            f"so Atlas can't publish under page {page_id}. Meta returned zero promotable pages "
            f"for this account, and reading the page directly failed with Meta error {meta_code}: "
            f"{meta_message}. This is a Page-permission gap, not a login problem — your Atlas "
            f"login is working and can already read this account's ads. {_GRANT_STEPS}"
        )
    return (
        f"Page {page_id} exists but your Facebook session can't access it "
        f"(Meta error {meta_code}: {meta_message}). Your login is fine — you have access to "
        f"{promote_pages_count} other page(s) on ad account act_{clean_account}, so this "
        f"specific page just isn't shared with you, or isn't connected to this ad account. "
        f"{_GRANT_STEPS}"
    )


def _raise_fb_error(error: dict, context: str = "") -> None:
    """Raise an HTTPException matching the FB error type.

    Token-expiry codes -> 401 with re-auth prompt.
    Code 17 / subcode 2446079 / 1487742 = rate limit -> 429 with Retry-After.
    Everything else -> 400.
    """
    code = error.get("code")
    subcode = error.get("error_subcode")
    detail = _fb_error_detail(error, context)
    if code in TOKEN_EXPIRED_CODES:
        raise HTTPException(
            status_code=401,
            detail="Your Facebook session has expired. Please log out and sign in again.",
        )
    if code == 17 or subcode in (2446079, 1487742):
        raise HTTPException(status_code=429, detail=detail, headers={"Retry-After": "300"})
    raise HTTPException(status_code=400, detail=detail)


def _fb_error_detail(error: dict, context: str = "") -> str:
    title = error.get("error_user_title", "")
    user_msg = error.get("error_user_msg", "")
    message = error.get("message", "Unknown error")
    code = error.get("code")
    subcode = error.get("error_subcode")

    parts = []
    if context:
        parts.append(context)
    if title:
        parts.append(title)
    if user_msg:
        parts.append(user_msg)
    elif message:
        parts.append(message)
    if code or subcode:
        parts.append(f"(Facebook error {code}/{subcode})")

    return " | ".join(parts) if parts else "Unknown Facebook API error"


# ============ Account Endpoints ============

@router.get("/accounts")
async def get_meta_accounts(request: Request):
    """Get user's ad accounts with pagination"""
    access_token = get_session_data(request, "access_token")

    if not access_token:
        raise HTTPException(status_code=401, detail="Not authenticated")

    try:
        all_accounts = []
        url = f"https://graph.facebook.com/{FACEBOOK_API_VERSION}/me/adaccounts"
        params = {
            "access_token": access_token,
            "fields": "id,name,account_status,currency",
            "limit": 100
        }

        async with httpx.AsyncClient(timeout=60.0) as client:
            while url:
                data = await _fetch_with_retry(client, url, params)

                if "error" in data:
                    logger.error(f"Error fetching accounts: {data['error']}")
                    _raise_fb_error(data["error"], "Failed to load ad accounts")

                all_accounts.extend(data.get("data", []))

                # Check for next page
                paging = data.get("paging", {})
                if paging.get("next"):
                    # Extract cursor from pagination and rebuild request with access_token
                    # Facebook's pagination URLs don't always include access_token
                    cursors = paging.get("cursors", {})
                    after_cursor = cursors.get("after")
                    if after_cursor:
                        params = {
                            "access_token": access_token,
                            "fields": "id,name,account_status,currency",
                            "limit": 100,
                            "after": after_cursor
                        }
                        # Keep the same base URL
                        url = f"https://graph.facebook.com/{FACEBOOK_API_VERSION}/me/adaccounts"
                    else:
                        url = None  # No valid cursor, stop pagination
                else:
                    url = None

        logger.info(f"Found {len(all_accounts)} ad accounts")
        return {"accounts": all_accounts}

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error fetching accounts: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# ============ Page Endpoints ============

@router.get("/pages")
async def get_meta_pages(request: Request, account_id: str = "", refresh: bool = False):
    """Return pages the user can advertise under for the SELECTED ad account.

    One Graph call (/act_X/promote_pages) instead of fanning out across every
    ad account the user has access to. The fanout shape used to fire 30+
    parallel Graph calls per page-selector load and could exhaust the app's
    BUC rate-limit budget for the whole team in a single user's session.

    Without account_id, returns an empty list (not 400) so a stale frontend
    during deploy doesn't break the app. Frontend always passes account_id
    in the new code path.
    """
    access_token = get_session_data(request, "access_token")

    if not access_token:
        raise HTTPException(status_code=401, detail="Not authenticated")

    if not account_id:
        return {"pages": [], "cached": False}

    if not refresh:
        cached = _pages_cache_get(request, account_id)
        if cached is not None:
            logger.info(f"Returning {len(cached)} pages from cache for {account_id}")
            return {"pages": [_public_page(p) for p in cached], "cached": True}

    clean = account_id.replace("act_", "")
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            res = await client.get(
                f"https://graph.facebook.com/{FACEBOOK_API_VERSION}/act_{clean}/promote_pages",
                params={
                    "access_token": access_token,
                    "fields": "id,name,access_token",
                    "limit": 100,
                },
            )
            data = res.json()

        if "error" in data:
            logger.error(f"Error fetching pages for {account_id}: {data['error']}")
            _raise_fb_error(data["error"], "Failed to load pages")

        pages = data.get("data", [])
        pages.sort(key=lambda p: p.get("name", "").lower())
        logger.info(f"Found {len(pages)} pages for {account_id}")
        if not pages:
            # An empty list here is a successful Meta response, not an API failure,
            # so it is easy to mistake for "nothing to show". It almost always means
            # the user has no Page-level role on this account's pages — log it loudly
            # so the cause is one query away next time.
            logger.warning(
                f"PAGE_LIST_EMPTY act_{clean}: Meta returned zero promotable pages. "
                f"User likely has no Page-level access on this ad account "
                f"(ad-account access can still be fine)."
            )
        _pages_cache_set(request, account_id, pages)
        return {"pages": [_public_page(p) for p in pages], "cached": False}

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error fetching pages: {type(e).__name__}: {e}")
        logger.error(traceback.format_exc())
        raise HTTPException(status_code=500, detail=str(e) or "Unknown error")


@router.get("/debug/page/{page_id}")
async def debug_page_access(page_id: str, request: Request):
    """Debug why a page isn't showing up in the pages list"""
    access_token = get_session_data(request, "access_token")

    if not access_token:
        raise HTTPException(status_code=401, detail="Not authenticated")

    results = {
        "page_id": page_id,
        "direct_access": None,
        "in_personal_accounts": False,
        "in_business_owned": [],
        "in_business_client": [],
        "businesses_checked": [],
        "errors": []
    }

    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            # 1. Check direct access
            try:
                direct_res = await client.get(
                    f"https://graph.facebook.com/{FACEBOOK_API_VERSION}/{page_id}",
                    params={"access_token": access_token, "fields": "id,name,access_token,category"}
                )
                direct_data = direct_res.json()
                if "error" in direct_data:
                    results["direct_access"] = {"error": direct_data["error"]["message"]}
                else:
                    results["direct_access"] = {
                        "success": True,
                        "name": direct_data.get("name"),
                        "has_access_token": "access_token" in direct_data
                    }
            except Exception as e:
                results["errors"].append(f"Direct access check: {e}")

            # 2. Check /me/accounts
            try:
                personal_res = await client.get(
                    f"https://graph.facebook.com/{FACEBOOK_API_VERSION}/me/accounts",
                    params={"access_token": access_token, "fields": "id,name", "limit": 200}
                )
                personal_data = personal_res.json()
                personal_pages = personal_data.get("data", [])
                results["personal_pages_count"] = len(personal_pages)
                for p in personal_pages:
                    if p["id"] == page_id:
                        results["in_personal_accounts"] = True
                        break
            except Exception as e:
                results["errors"].append(f"Personal accounts check: {e}")

            # 3. Check businesses
            try:
                biz_res = await client.get(
                    f"https://graph.facebook.com/{FACEBOOK_API_VERSION}/me/businesses",
                    params={"access_token": access_token, "fields": "id,name", "limit": 100}
                )
                biz_data = biz_res.json()
                businesses = biz_data.get("data", [])

                for biz in businesses:
                    biz_info = {"id": biz["id"], "name": biz["name"]}
                    results["businesses_checked"].append(biz_info)

                    # Check owned pages
                    try:
                        owned_res = await client.get(
                            f"https://graph.facebook.com/{FACEBOOK_API_VERSION}/{biz['id']}/owned_pages",
                            params={"access_token": access_token, "fields": "id,name", "limit": 200}
                        )
                        owned_data = owned_res.json()
                        for p in owned_data.get("data", []):
                            if p["id"] == page_id:
                                results["in_business_owned"].append(biz["name"])
                    except Exception as e:
                        results["errors"].append(f"Owned pages for {biz['name']}: {e}")

                    # Check client pages
                    try:
                        client_res = await client.get(
                            f"https://graph.facebook.com/{FACEBOOK_API_VERSION}/{biz['id']}/client_pages",
                            params={"access_token": access_token, "fields": "id,name", "limit": 200}
                        )
                        client_data = client_res.json()
                        for p in client_data.get("data", []):
                            if p["id"] == page_id:
                                results["in_business_client"].append(biz["name"])
                    except Exception as e:
                        results["errors"].append(f"Client pages for {biz['name']}: {e}")

            except Exception as e:
                results["errors"].append(f"Business check: {e}")

        return results

    except Exception as e:
        logger.error(f"Debug page error: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/page/{page_id}")
async def get_page_by_id(page_id: str, request: Request, account_id: str = ""):
    """Look up a page by ID, scoped to the user's selected ad account.

    Used by template-actor-id auto-detect, saved-page restore, and the
    manual Add-by-ID flow. The previous implementation fanned out across
    every ad account the user had — that fanout exhausted the BUC budget
    and locked the team out. We now check only the selected account; if
    the page isn't there, we still probe the page node directly so we can
    return the differentiated error (exists-but-not-connected vs. doesn't
    exist vs. permission denied).
    """
    access_token = get_session_data(request, "access_token")

    if not access_token:
        raise HTTPException(status_code=401, detail="Not authenticated")

    if not account_id:
        raise HTTPException(
            status_code=400,
            detail="account_id query parameter required. Select an ad account first.",
        )

    clean = account_id.replace("act_", "")

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            # Single check against the SELECTED account's promote_pages.
            res = await client.get(
                f"https://graph.facebook.com/{FACEBOOK_API_VERSION}/act_{clean}/promote_pages",
                params={
                    "access_token": access_token,
                    "fields": "id,name,access_token",
                    "limit": 100,
                },
            )
            data = res.json()
            if "error" in data:
                _raise_fb_error(data["error"], "Page lookup failed")

            promote_pages = data.get("data", [])
            for page in promote_pages:
                if page.get("id") == page_id:
                    logger.info(f"Found page {page_id} in act_{clean} promote_pages: {page.get('name')}")
                    _pages_cache_set(request, account_id, promote_pages)
                    return {"page": _public_page(page)}

            # Page not in this account's promote_pages. Every branch below is a
            # user-visible failure, so each one logs before it raises: these 404s
            # previously left no application log at all, and diagnosing them meant
            # reconstructing the path from Cloud Run request logs alone.
            page_count = len(promote_pages)
            logger.warning(
                f"PAGE_LOOKUP: page {page_id} not in act_{clean} promote_pages "
                f"(account returned {page_count} promotable page(s))"
            )

            # Probe the page directly to differentiate "page exists but not
            # connected to THIS account", "page exists but token can't access
            # it", and "page doesn't exist".
            try:
                probe = await client.get(
                    f"https://graph.facebook.com/{FACEBOOK_API_VERSION}/{page_id}",
                    params={"access_token": access_token, "fields": "id,name"},
                )
                probe_data = probe.json()
            except Exception as e:
                logger.warning(f"Probe call for page {page_id} failed: {e}")
                probe_data = {}

            if "error" in probe_data:
                err = probe_data["error"]
                err_code = err.get("code")
                err_message = err.get("message", "permission denied")
                if err_code == 100:
                    logger.warning(
                        f"PAGE_LOOKUP_FAIL page={page_id} act={clean} reason=page_not_found "
                        f"meta_code=100 promote_pages_count={page_count}"
                    )
                    raise HTTPException(
                        status_code=404,
                        detail=(
                            f"Page {page_id} not found on Facebook. Double-check the ID "
                            f"in your Facebook Page settings, then try again."
                        ),
                    )
                reason = "no_page_access_on_account" if page_count == 0 else "page_not_shared_with_user"
                logger.warning(
                    f"PAGE_LOOKUP_FAIL page={page_id} act={clean} reason={reason} "
                    f"meta_code={err_code} meta_message={err_message!r} "
                    f"promote_pages_count={page_count}"
                )
                raise HTTPException(
                    status_code=404,
                    detail=_page_access_denied_detail(
                        page_id, clean, page_count, err_code, err_message
                    ),
                )

            if probe_data.get("id") == page_id:
                page_name = probe_data.get("name", "this page")
                logger.warning(
                    f"PAGE_LOOKUP_FAIL page={page_id} act={clean} reason=page_not_connected_to_account "
                    f"page_name={page_name!r} promote_pages_count={page_count}"
                )
                raise HTTPException(
                    status_code=404,
                    detail=(
                        f"Page '{page_name}' ({page_id}) is readable by your login but is not "
                        f"connected to ad account act_{clean}. In Meta Business Manager: Business "
                        f"Settings → Ad Accounts → [act_{clean}] → Connected Pages → Add this page. "
                        f"Then refresh and try again."
                    ),
                )

            logger.warning(
                f"PAGE_LOOKUP_FAIL page={page_id} act={clean} reason=probe_inconclusive "
                f"promote_pages_count={page_count} probe_keys={sorted(probe_data.keys())}"
            )
            raise HTTPException(
                status_code=404,
                detail=(
                    f"Page {page_id} is not connected to ad account act_{clean} and "
                    f"could not be looked up directly. Add the page to the ad account "
                    f"in Meta Business Manager and try again."
                ),
            )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error fetching page {page_id}: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# ============ Selection Endpoint ============

@router.post("/select-account")
async def select_account(request: Request):
    """Store selected ad account and page"""
    data = await request.json()
    account_id = data.get("account_id")
    page_id = data.get("page_id")
    if not isinstance(account_id, str) or not account_id:
        raise HTTPException(status_code=400, detail="Missing account_id")
    if page_id is not None and not isinstance(page_id, str):
        raise HTTPException(status_code=400, detail="Invalid page_id")

    # A different account cannot inherit the previous account's Page or token.
    if account_id != get_session_data(request, "account_id") and page_id is None:
        page_id = ""
    page_token = None
    if page_id:
        # Resolve the ID from the authenticated account's server-side cache.
        # A restored selection can arrive before the browser loads the picker.
        pages = _pages_cache_get(request, account_id)
        if pages is None:
            # A newer account or Page can be selected while Meta is responding.
            # Never apply a stale lookup over a selection that already changed.
            def selection():
                return (get_session_data(request, "account_id"), get_session_data(request, "page_id"))

            previous = selection()
            await get_meta_pages(request, account_id)
            if selection() != previous:
                raise HTTPException(status_code=409, detail="Account or Page changed during lookup")
            pages = _pages_cache_get(request, account_id)
        page = next((p for p in pages or [] if p.get("id") == page_id), None)
        if page is None:
            raise HTTPException(status_code=400, detail="Page unavailable for selected account")
        page_token = page.get("access_token")

    if page_id is not None:
        set_session_data(request, "page_access_token", None)
        set_session_data(request, "page_id", page_id or None)
    set_session_data(request, "account_id", account_id)
    if page_token:
        set_session_data(request, "page_access_token", page_token)
    return {"success": True}
