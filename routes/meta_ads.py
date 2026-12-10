"""
Meta (Facebook) Ads routes for Atlas.

Contains:
- Ads listing (/ads)
- Ad sets listing and management (/adsets, /adset/*)
- Campaigns listing and management (/campaigns, /campaign/*)
- Ad creative details (/ads/{ad_id}/creative)
"""
import asyncio
import logging
import re
import time
from urllib.parse import urlsplit
from typing import Any, Dict, List, Optional

import httpx
from fastapi import APIRouter, HTTPException, Request

from commercial_access import require_workspace_access
from config import FACEBOOK_API_VERSION
from session_manager import get_session_data, get_session_id
from preflight import validate_account_for_upload

# Module-level cache for the expensive unlimited fetches of /ads and /adsets.
# In-memory only (lost on process restart, which is fine for a single Railway
# instance) so we don't bloat sessions.json with 60KB+ ad lists per write.
META_DATA_CACHE_TTL_SECONDS = 60
_meta_data_cache: Dict[str, Dict[str, Any]] = {}

# Cap unlimited sweeps so accounts with thousands of ads/adsets do not burn
# the per-account BUC budget on a single page load. 1000 items = 10 paginated
# Graph calls. Anna hit a 429 on a 7202-ad account (73 paginated calls per
# sweep) on 2026-05-06.
META_UNLIMITED_FETCH_CAP = 1000

# Meta expects budget amounts in the account currency's SMALLEST unit, and the
# number of decimal places varies by currency. Blindly multiplying by 100 is a
# 100x overspend on a zero-decimal currency: ¥20 entered becomes ¥2000 charged.
# Lists per ISO 4217, matching Meta's currency handling.
ZERO_DECIMAL_CURRENCIES = frozenset({
    "BIF", "CLP", "DJF", "GNF", "ISK", "JPY", "KMF", "KRW", "MGA",
    "PYG", "RWF", "UGX", "VND", "VUV", "XAF", "XOF", "XPF",
})
THREE_DECIMAL_CURRENCIES = frozenset({
    "BHD", "IQD", "JOD", "KWD", "LYD", "OMR", "TND",
})


def currency_minor_unit_multiplier(currency: Optional[str]) -> int:
    """How many minor units make up 1 major unit of `currency`.

    Unknown/missing currency falls back to 100 (two decimals), which covers the
    large majority of currencies and matches the previous hardcoded behaviour.
    """
    code = (currency or "").strip().upper()
    if code in ZERO_DECIMAL_CURRENCIES:
        return 1
    if code in THREE_DECIMAL_CURRENCIES:
        return 1000
    return 100


def budget_to_minor_units(amount, currency: Optional[str]) -> int:
    """Convert a user-entered budget in major units to Meta's minor units.

    Raises HTTPException(400) on a non-numeric or non-positive amount rather
    than letting a bad value reach Meta as a budget.
    """
    try:
        value = float(amount)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail=f"Invalid daily budget: {amount!r}")
    if value <= 0:
        raise HTTPException(status_code=400, detail="Daily budget must be greater than zero.")
    return int(round(value * currency_minor_unit_multiplier(currency)))


def _app_identity_from_body(body: dict) -> Optional[dict]:
    """Validate an optional explicit iOS app identity override.

    Omitted fields retain the legacy template-copy behavior. Supplying any
    identity field opts into a strict app-promotion path so a partial override
    can never silently inherit another app's identity from the template.
    """
    keys = ("application_id", "object_store_url", "custom_event_type")
    if not any(key in body for key in keys):
        return None
    application_id = str(body.get("application_id") or "").strip()
    store_url = str(body.get("object_store_url") or "").strip()
    event = str(body.get("custom_event_type", "PURCHASE") or "").strip().upper()
    parsed = urlsplit(store_url)
    if not application_id or not application_id.isdigit():
        raise HTTPException(status_code=400, detail="application_id must be a numeric Meta app ID.")
    if parsed.scheme != "https" or parsed.netloc.lower() != "apps.apple.com" or not re.search(r"/id\d+/?$", parsed.path):
        raise HTTPException(status_code=400, detail="object_store_url must be an HTTPS Apple App Store URL ending in /id followed by its numeric store ID.")
    if event != "PURCHASE":
        raise HTTPException(status_code=400, detail="Explicit app promotion currently requires custom_event_type=PURCHASE.")
    return {
        "application_id": application_id,
        "object_store_url": store_url,
        "custom_event_type": "PURCHASE",
    }


def _normalize_store_url(value: str) -> str:
    parsed = urlsplit(value.strip())
    store_id = re.search(r"/id(\d+)/?$", parsed.path)
    if (parsed.hostname or "").lower() in {"apps.apple.com", "itunes.apple.com"} and store_id:
        return f"apps.apple.com/id{store_id.group(1)}"
    return f"{(parsed.hostname or '').lower()}{parsed.path.rstrip('/')}".lower()


def _store_urls(value: Any) -> List[str]:
    """Flatten Meta's app store URL field, which may be nested by platform."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [url for nested in value.values() for url in _store_urls(nested)]
    if isinstance(value, list):
        return [url for nested in value for url in _store_urls(nested)]
    return []


async def _validate_advertisable_app(
    client: httpx.AsyncClient, access_token: str, account_id: str, identity: dict
) -> None:
    """Require the exact app and store URL to be promotable by this account."""
    requested_id = identity["application_id"]
    requested_url = _normalize_store_url(identity["object_store_url"])
    url = f"https://graph.facebook.com/{FACEBOOK_API_VERSION}/{account_id}/advertisable_applications"
    params = {"access_token": access_token, "fields": "id,object_store_urls,iphone_app_store_id,ipad_app_store_id", "limit": 100}
    matching_app = None
    while url:
        response = await _fetch_with_retry(client, url, params)
        if "error" in response:
            _raise_fb_error(response["error"], "Failed to verify app access for this ad account")
        apps = response.get("data")
        if not isinstance(apps, list):
            raise HTTPException(status_code=400, detail="Could not verify that the app is advertisable by this ad account.")
        matching_app = next((app for app in apps if str(app.get("id", "")) == requested_id), None)
        if matching_app:
            break
        url = response.get("paging", {}).get("next")
        params = None
    if not matching_app:
        raise HTTPException(status_code=400, detail="The requested app is not advertisable by the selected ad account.")
    allowed_urls = _store_urls(matching_app.get("object_store_urls"))
    allowed_urls.extend(
        f"https://apps.apple.com/app/id{matching_app[key]}"
        for key in ("iphone_app_store_id", "ipad_app_store_id")
        if matching_app.get(key)
    )
    if requested_url not in {_normalize_store_url(url) for url in allowed_urls if url}:
        raise HTTPException(status_code=400, detail="The requested store URL does not match the app's account-approved store URL.")


def _require_selected_account(data: dict, account_id: str) -> None:
    if str(data.get("account_id", "")).removeprefix("act_") != str(account_id).removeprefix("act_"):
        raise HTTPException(status_code=400, detail="The template or parent campaign does not belong to the selected ad account.")


async def _get_account_currency(client: httpx.AsyncClient, access_token: str, account_id: str) -> Optional[str]:
    """Read the ad account's currency. Returns None if it can't be determined.

    Callers must treat None as "unknown" and fall back to the 2-decimal default
    rather than assuming USD.
    """
    try:
        resp = await client.get(
            f"https://graph.facebook.com/{FACEBOOK_API_VERSION}/{account_id}",
            params={"access_token": access_token, "fields": "currency"},
        )
        data = resp.json()
    except Exception as e:
        logger.warning(f"Could not read currency for {account_id}: {type(e).__name__}: {e}")
        return None
    if "error" in data:
        logger.warning(f"Could not read currency for {account_id}: {data['error']}")
        return None
    return data.get("currency")

# In-flight registry so concurrent callers requesting the same unlimited
# sweep share one Graph fetch instead of each spawning their own. Without
# this, two requests landing in the same millisecond both miss the cache
# and both start independent N-page sweeps.
_meta_data_inflight: Dict[str, "asyncio.Future[List]"] = {}


def _meta_data_cache_key(kind: str, session_id: str, account_id: str) -> str:
    return f"{kind}:{session_id}:{account_id}"


def _meta_data_cache_get(kind: str, session_id: str, account_id: str) -> Optional[List]:
    if not session_id or not account_id:
        return None
    entry = _meta_data_cache.get(_meta_data_cache_key(kind, session_id, account_id))
    if not entry:
        return None
    if time.time() - entry["fetched_at"] > META_DATA_CACHE_TTL_SECONDS:
        return None
    return entry["data"]


def _meta_data_cache_set(kind: str, session_id: str, account_id: str, data: List) -> None:
    if not session_id or not account_id:
        return
    # Lazy cleanup: drop entries past 5x TTL to bound memory growth across
    # many sessions/accounts over time.
    now = time.time()
    cutoff = META_DATA_CACHE_TTL_SECONDS * 5
    expired = [k for k, v in _meta_data_cache.items() if now - v["fetched_at"] > cutoff]
    for k in expired:
        _meta_data_cache.pop(k, None)
    _meta_data_cache[_meta_data_cache_key(kind, session_id, account_id)] = {
        "data": data,
        "fetched_at": now,
    }


def _meta_data_cache_invalidate(kind: str, session_id: str, account_id: str) -> None:
    if not session_id or not account_id:
        return
    _meta_data_cache.pop(_meta_data_cache_key(kind, session_id, account_id), None)

# Create router
router = APIRouter(prefix="/api/meta", tags=["meta-ads"])

# Logger
logger = logging.getLogger(__name__)


def _fb_error_detail(error: dict, context: str = "") -> str:
    """Build a clear error message from a Facebook API error response.

    Surfaces all available info so the user sees exactly what went wrong,
    rather than a generic or misleading message.
    """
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


# Meta error codes that mean the user's OAuth token is no longer valid.
# 190 = invalid OAuth access token; 102 = session key invalid;
# 463 = token expired; 458/459/460 = user changed password / not authorized.
TOKEN_EXPIRED_CODES = {190, 102, 463, 458, 459, 460, 467}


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


# Codes 1, 2 = transient FB API errors. Code 17 = rate limit (worth retrying
# briefly in case Meta's per-account counter has just rolled over).
TRANSIENT_FB_ERROR_CODES = {1, 2, 17}
READ_RETRY_DELAYS = [1, 3, 9]  # exponential-ish; total max wait ~13s


async def _fetch_with_retry(client: httpx.AsyncClient, url: str, params: Optional[dict]) -> dict:
    """GET url, retry on transient FB errors with backoff. Returns parsed JSON dict.

    Non-transient errors return immediately so callers' existing error handling
    (which raises 400/429 via _raise_fb_error) still fires on the first response.
    """
    last_data: dict = {}
    attempts = 1 + len(READ_RETRY_DELAYS)
    for attempt in range(attempts):
        if attempt > 0:
            delay = READ_RETRY_DELAYS[attempt - 1]
            logger.warning(f"Retrying {url} in {delay}s (attempt {attempt + 1}/{attempts})")
            await asyncio.sleep(delay)
        response = await client.get(url, params=params)
        last_data = response.json()
        if "error" not in last_data:
            return last_data
        code = last_data["error"].get("code")
        if code not in TRANSIENT_FB_ERROR_CODES:
            return last_data  # non-transient: surface immediately
    return last_data  # exhausted retries; caller will surface the error


# ============ Ads Endpoints ============

@router.get("/ads")
async def get_template_ads(request: Request, limit: int = None):
    """Get ads from the account (to use as templates) with pagination.

    Args:
        limit: Optional max number of ads to return. If not specified, returns all.
    """
    session_id = get_session_id(request)

    access_token = get_session_data(request, "access_token")
    account_id = get_session_data(request, "account_id")

    logger.info(f"GET /api/meta/ads - session_id: {session_id}, account_id: {account_id}, has_access_token: {bool(access_token)}, limit: {limit}")

    if not access_token:
        raise HTTPException(status_code=401, detail="Not authenticated")
    if not account_id:
        raise HTTPException(status_code=400, detail="Please select an ad account first")

    # Cache only the unlimited fetch (3-4 Graph calls on accounts with >100 ads).
    # The ?limit=100 quick-load is 1 call, not the rate-limit risk.
    if limit is None:
        cached = _meta_data_cache_get("ads", session_id, account_id)
        if cached is not None:
            logger.info(f"Returning {len(cached)} ads from cache for {account_id}")
            return {"ads": cached, "has_more": False, "total_fetched": len(cached), "cached": True}

        cache_key = _meta_data_cache_key("ads", session_id, account_id)
        existing = _meta_data_inflight.get(cache_key)
        if existing is not None:
            logger.info(f"Awaiting in-flight ads fetch for {account_id}")
            try:
                shared = await existing
            except HTTPException:
                raise
            return {"ads": shared, "has_more": False, "total_fetched": len(shared), "cached": True}

        loop = asyncio.get_event_loop()
        future: "asyncio.Future[List]" = loop.create_future()
        _meta_data_inflight[cache_key] = future
    else:
        future = None
        cache_key = None

    try:
        effective_cap = limit if limit else META_UNLIMITED_FETCH_CAP
        all_ads = []
        url = f"https://graph.facebook.com/{FACEBOOK_API_VERSION}/{account_id}/ads"
        params = {
            "access_token": access_token,
            "fields": "id,name,status,created_time,creative{title,body,actor_id}",
            "limit": 100
        }
        logger.info(f"Fetching ads from: {url} (cap={effective_cap})")

        async with httpx.AsyncClient(timeout=300.0) as client:
            page = 0
            while url:
                data = await _fetch_with_retry(client, url, params if page == 0 else None)

                if "error" in data:
                    logger.error(f"Error fetching ads: {data['error']}")
                    _raise_fb_error(data["error"], "Failed to load ads")

                all_ads.extend(data.get("data", []))

                if len(all_ads) >= effective_cap:
                    all_ads = all_ads[:effective_cap]
                    break

                paging = data.get("paging", {})
                url = paging.get("next")
                page += 1

        has_more = url is not None
        logger.info(f"Fetched {len(all_ads)} ads across {page} page(s), has_more={has_more}")
        if limit is None:
            _meta_data_cache_set("ads", session_id, account_id, all_ads)
            if future is not None and not future.done():
                future.set_result(all_ads)
        return {"ads": all_ads, "has_more": has_more, "total_fetched": len(all_ads)}

    except HTTPException as he:
        if future is not None and not future.done():
            future.set_exception(he)
        raise
    except Exception as e:
        logger.error(f"Error fetching ads: {e}")
        if future is not None and not future.done():
            future.set_exception(e)
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if cache_key is not None:
            _meta_data_inflight.pop(cache_key, None)


@router.get("/ads/{ad_id}/creative")
async def get_ad_creative_details(ad_id: str, request: Request):
    """Get full creative details for an ad (for auto-populating ad copy fields)"""
    access_token = get_session_data(request, "access_token")

    if not access_token:
        raise HTTPException(status_code=401, detail="Not authenticated")

    try:
        url = f"https://graph.facebook.com/{FACEBOOK_API_VERSION}/{ad_id}"
        params = {
            "access_token": access_token,
            "fields": "id,name,creative{id,title,body,object_story_spec,call_to_action_type,link_url,effective_object_story_id}"
        }

        async with httpx.AsyncClient(timeout=30.0) as client:
            data = await _fetch_with_retry(client, url, params)

        if "error" in data:
            logger.error(f"Error fetching ad creative: {data['error']}")
            _raise_fb_error(data["error"], "Failed to load ad creative")

        # Extract ad copy fields from creative
        creative = data.get("creative", {})
        object_story_spec = creative.get("object_story_spec", {})

        # Handle both video_data and link_data formats
        video_data = object_story_spec.get("video_data", {})
        link_data = object_story_spec.get("link_data", {})

        # Extract ad copy values
        ad_copy = {
            "primary_text": video_data.get("message") or link_data.get("message") or creative.get("body"),
            "headline": video_data.get("title") or link_data.get("name") or creative.get("title"),
            "web_link": link_data.get("link") or video_data.get("call_to_action", {}).get("value", {}).get("link"),
            "cta_type": creative.get("call_to_action_type") or
                       video_data.get("call_to_action", {}).get("type") or
                       link_data.get("call_to_action", {}).get("type")
        }

        logger.info(f"Fetched creative details for ad {ad_id}: {ad_copy}")
        return {"ad_id": ad_id, "ad_copy": ad_copy, "raw_creative": creative}

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error fetching ad creative details: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# ============ Ad Sets Endpoints ============

@router.get("/adsets")
async def get_ad_sets(request: Request, limit: int = None):
    """Get ad sets from the account with pagination.

    Args:
        limit: Optional max number of ad sets to return. If not specified, returns all.
    """
    session_id = get_session_id(request)
    access_token = get_session_data(request, "access_token")
    account_id = get_session_data(request, "account_id")

    logger.info(f"GET /api/meta/adsets - account_id: {account_id}, has_access_token: {bool(access_token)}, limit: {limit}")

    if not access_token:
        raise HTTPException(status_code=401, detail="Not authenticated")
    if not account_id:
        raise HTTPException(status_code=400, detail="Please select an ad account first")

    if limit is None:
        cached = _meta_data_cache_get("adsets", session_id, account_id)
        if cached is not None:
            logger.info(f"Returning {len(cached)} ad sets from cache for {account_id}")
            return {"adsets": cached, "has_more": False, "total_fetched": len(cached), "cached": True}

        cache_key = _meta_data_cache_key("adsets", session_id, account_id)
        existing = _meta_data_inflight.get(cache_key)
        if existing is not None:
            logger.info(f"Awaiting in-flight adsets fetch for {account_id}")
            try:
                shared = await existing
            except HTTPException:
                raise
            return {"adsets": shared, "has_more": False, "total_fetched": len(shared), "cached": True}

        loop = asyncio.get_event_loop()
        future: "asyncio.Future[List]" = loop.create_future()
        _meta_data_inflight[cache_key] = future
    else:
        future = None
        cache_key = None

    try:
        effective_cap = limit if limit else META_UNLIMITED_FETCH_CAP
        all_adsets = []
        url = f"https://graph.facebook.com/{FACEBOOK_API_VERSION}/{account_id}/adsets"
        params = {
            "access_token": access_token,
            "fields": (
                "id,name,status,configured_status,effective_status,end_time,"
                "daily_budget,lifetime_budget,optimization_goal,"
                "campaign{name,objective,status,configured_status,effective_status}"
            ),
            "limit": 100
        }

        async with httpx.AsyncClient(timeout=300.0) as client:
            page = 0
            while url:
                data = await _fetch_with_retry(client, url, params if page == 0 else None)

                if "error" in data:
                    logger.error(f"Error fetching ad sets: {data['error']}")
                    _raise_fb_error(data["error"], "Failed to load ad sets")

                all_adsets.extend(data.get("data", []))

                if len(all_adsets) >= effective_cap:
                    all_adsets = all_adsets[:effective_cap]
                    break

                paging = data.get("paging", {})
                url = paging.get("next")
                page += 1

        has_more = url is not None
        logger.info(f"Fetched {len(all_adsets)} ad sets across {page} page(s), has_more={has_more}")
        if limit is None:
            _meta_data_cache_set("adsets", session_id, account_id, all_adsets)
            if future is not None and not future.done():
                future.set_result(all_adsets)
        return {"adsets": all_adsets, "has_more": has_more, "total_fetched": len(all_adsets)}

    except HTTPException as he:
        if future is not None and not future.done():
            future.set_exception(he)
        raise
    except Exception as e:
        logger.error(f"Error fetching ad sets: {e}")
        if future is not None and not future.done():
            future.set_exception(e)
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if cache_key is not None:
            _meta_data_inflight.pop(cache_key, None)


@router.get("/adset/{adset_id}/details")
async def get_adset_details(adset_id: str, request: Request):
    """Get full ad set details for copying to a new ad set"""
    access_token = get_session_data(request, "access_token")

    if not access_token:
        raise HTTPException(status_code=401, detail="Not authenticated")

    try:
        url = f"https://graph.facebook.com/{FACEBOOK_API_VERSION}/{adset_id}"
        params = {
            "access_token": access_token,
            "fields": "name,targeting,optimization_goal,billing_event,bid_strategy,bid_amount,daily_budget,lifetime_budget,promoted_object,attribution_spec,destination_type,campaign{id,name}"
        }

        async with httpx.AsyncClient(timeout=30.0) as client:
            data = await _fetch_with_retry(client, url, params)

        if "error" in data:
            logger.error(f"Error fetching ad set details: {data['error']}")
            _raise_fb_error(data["error"], "Failed to load ad set details")

        return {"adset": data}

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error fetching ad set details: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/adset/create")
async def create_adset(request: Request):
    """Create a new ad set by copying settings from a template"""
    access_token = get_session_data(request, "access_token")
    account_id = get_session_data(request, "account_id")

    if not access_token:
        raise HTTPException(status_code=401, detail="Not authenticated")
    if not account_id:
        raise HTTPException(status_code=400, detail="Please select an ad account first")
    require_workspace_access(request, capability="write")

    body = await request.json()
    template_adset_id = body.get("template_adset_id")
    campaign_id = body.get("campaign_id")
    name = body.get("name")
    is_dynamic_creative = body.get("is_dynamic_creative", False)
    optimization_goal = body.get("optimization_goal")
    daily_budget_override = body.get("daily_budget")
    automatic_bidding = body.get("automatic_bidding", False)
    app_identity = _app_identity_from_body(body)

    if not template_adset_id or not campaign_id or not name:
        raise HTTPException(status_code=400, detail="Missing required fields: template_adset_id, campaign_id, name")
    if app_identity and not daily_budget_override:
        raise HTTPException(status_code=400, detail="An explicit daily ad set budget is required when changing the promoted app.")

    # Phase 1 safeguard: halt if ad account is not ACTIVE
    await validate_account_for_upload(access_token, account_id)

    try:
        # 1. Get template ad set details
        template_url = f"https://graph.facebook.com/{FACEBOOK_API_VERSION}/{template_adset_id}"
        template_params = {
            "access_token": access_token,
            "fields": "targeting,optimization_goal,billing_event,bid_strategy,bid_amount,daily_budget,lifetime_budget,promoted_object,attribution_spec,destination_type,campaign_attribution"
        }
        if app_identity:
            template_params["fields"] += ",account_id"

        async with httpx.AsyncClient(timeout=60.0) as client:
            template_response = await client.get(template_url, params=template_params)
            template_data = template_response.json()

            if "error" in template_data:
                _raise_fb_error(template_data["error"], "Failed to load template ad set")

            if app_identity:
                _require_selected_account(template_data, account_id)
                await _validate_advertisable_app(client, access_token, account_id, app_identity)
                parent = await _fetch_with_retry(client, f"https://graph.facebook.com/{FACEBOOK_API_VERSION}/{campaign_id}", {
                    "access_token": access_token,
                    "fields": "account_id,objective,status,promoted_object,daily_budget,lifetime_budget",
                })
                if "error" in parent:
                    _raise_fb_error(parent["error"], "Failed to verify parent campaign")
                _require_selected_account(parent, account_id)
                promoted = parent.get("promoted_object") or {}
                if (parent.get("objective") != "OUTCOME_APP_PROMOTION"
                    or parent.get("status") != "PAUSED"
                    or parent.get("daily_budget") or parent.get("lifetime_budget")
                    or str(promoted.get("application_id", "")) != app_identity["application_id"]
                    or _normalize_store_url(promoted.get("object_store_url", "")) != _normalize_store_url(app_identity["object_store_url"])):
                    raise HTTPException(status_code=400, detail="Parent campaign must be paused, use ad set budgets, and promote the exact requested app and store URL.")
                goal = optimization_goal or template_data.get("optimization_goal")
                if goal not in {"OFFSITE_CONVERSIONS", "VALUE"}:
                    raise HTTPException(status_code=400, detail="Purchase app promotion requires a conversion or value optimization template.")

            # 2. Build payload for new ad set
            payload = {
                "name": name,
                "campaign_id": campaign_id,
                "status": "ACTIVE",
                "billing_event": template_data.get("billing_event", "IMPRESSIONS"),
                "optimization_goal": template_data.get("optimization_goal", "REACH")
            }

            if optimization_goal:
                payload["optimization_goal"] = optimization_goal

            # Copy optional fields if they exist
            if "targeting" in template_data:
                payload["targeting"] = template_data["targeting"]
            # Automatic bidding means letting Meta bid without a cap, so the
            # template's bid_strategy/bid_amount must NOT come along — copying a
            # bid-capped template produced a capped ad set while the UI promised
            # automatic bidding.
            if not automatic_bidding and not app_identity:
                if "bid_strategy" in template_data:
                    payload["bid_strategy"] = template_data["bid_strategy"]
                if "bid_amount" in template_data:
                    payload["bid_amount"] = template_data["bid_amount"]
            if "daily_budget" in template_data:
                payload["daily_budget"] = template_data["daily_budget"]
            if "lifetime_budget" in template_data:
                payload["lifetime_budget"] = template_data["lifetime_budget"]
            if "promoted_object" in template_data:
                payload["promoted_object"] = template_data["promoted_object"]
            for field in ("attribution_spec", "destination_type"):
                if field in template_data:
                    payload[field] = template_data[field]
            if app_identity:
                # Replace the complete object: never retain the source app,
                # pixel, or event identity alongside the explicit target.
                payload["promoted_object"] = dict(app_identity)
                # Omitting the strategy can default to a capped strategy on
                # Meta and require bid constraints. Declare automatic bidding.
                payload["bid_strategy"] = "LOWEST_COST_WITHOUT_CAP"
                for field in ("attribution_spec", "destination_type"):
                    if field in template_data:
                        payload[field] = template_data[field]
            if "campaign_attribution" in template_data:
                payload["campaign_attribution"] = template_data["campaign_attribution"]
                logger.info(f"Using campaign_attribution from template: {template_data['campaign_attribution']}")

            # An explicit budget from the caller is authoritative and MUST be
            # applied after the copy block. Setting it before meant the
            # template's own daily_budget silently overwrote what the user typed,
            # so a $20/day request could launch at the template's $500/day.
            # It also clears lifetime_budget: Meta rejects a payload carrying
            # both, which made lifetime-budget templates fail outright.
            if daily_budget_override:
                currency = await _get_account_currency(client, access_token, account_id)
                payload["daily_budget"] = budget_to_minor_units(daily_budget_override, currency)
                removed_lifetime = payload.pop("lifetime_budget", None)
                logger.info(
                    f"Applying explicit daily budget {daily_budget_override} "
                    f"{currency or 'unknown currency'} -> {payload['daily_budget']} minor units"
                    + (f" (dropped template lifetime_budget {removed_lifetime})" if removed_lifetime else "")
                )

            # An app-install ad set needs an app promoted_object. Copying a
            # web-conversion template's pixel promoted_object produces a payload
            # Meta rejects with an opaque error, so fail fast and say why.
            if optimization_goal == "APP_INSTALLS":
                promoted = payload.get("promoted_object") or {}
                if not promoted.get("application_id"):
                    raise HTTPException(
                        status_code=400,
                        detail=(
                            "This template ad set isn't set up to promote an app, so it can't be "
                            "used for an app-installs campaign. Pick a template ad set from an "
                            "existing app-promotion campaign (one whose ad set targets your app), "
                            "then try again."
                        ),
                    )

            # Enable Dynamic Creative if requested (required for multi-asset ads)
            if is_dynamic_creative:
                payload["is_dynamic_creative"] = True
                logger.info(f"Creating ad set with Dynamic Creative enabled: {name}")

            # 3. Create new ad set
            logger.info(f"Ad set creation payload: {payload}")
            create_url = f"https://graph.facebook.com/{FACEBOOK_API_VERSION}/{account_id}/adsets"
            create_response = await client.post(
                create_url,
                params={"access_token": access_token},
                json=payload
            )
            result = create_response.json()

            if "error" in result:
                error = result["error"]
                logger.error(f"Error creating ad set: {error}")
                _raise_fb_error(error, "Failed to create ad set")

            logger.info(f"Created new ad set: {result.get('id')}")
            # Invalidate cached adsets list so the new one shows up immediately
            _meta_data_cache_invalidate("adsets", get_session_id(request), account_id)
            return {"success": True, "adset_id": result.get("id"), "name": name}

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error creating ad set: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# ============ Campaign Endpoints ============

@router.get("/campaigns")
async def get_campaigns(request: Request):
    """Get campaigns from the account"""
    access_token = get_session_data(request, "access_token")
    account_id = get_session_data(request, "account_id")

    if not access_token:
        raise HTTPException(status_code=401, detail="Not authenticated")
    if not account_id:
        raise HTTPException(status_code=400, detail="Please select an ad account first")

    try:
        url = f"https://graph.facebook.com/{FACEBOOK_API_VERSION}/{account_id}/campaigns"
        params = {
            "access_token": access_token,
            "fields": "id,name,status,objective,daily_budget,lifetime_budget",
            "limit": 100
        }

        async with httpx.AsyncClient(timeout=30.0) as client:
            data = await _fetch_with_retry(client, url, params)

        if "error" in data:
            logger.error(f"Error fetching campaigns: {data['error']}")
            _raise_fb_error(data["error"], "Failed to load campaigns")

        return {"campaigns": data.get("data", [])}

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error fetching campaigns: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/campaign/{campaign_id}/details")
async def get_campaign_details(campaign_id: str, request: Request):
    """Get full campaign details for copying to a new campaign"""
    access_token = get_session_data(request, "access_token")

    if not access_token:
        raise HTTPException(status_code=401, detail="Not authenticated")

    try:
        url = f"https://graph.facebook.com/{FACEBOOK_API_VERSION}/{campaign_id}"
        params = {
            "access_token": access_token,
            "fields": (
                "name,objective,special_ad_categories,buying_type,bid_strategy,"
                "daily_budget,lifetime_budget,spend_cap,"
                "is_skadnetwork_attribution,promoted_object"
            )
        }

        async with httpx.AsyncClient(timeout=30.0) as client:
            data = await _fetch_with_retry(client, url, params)

        if "error" in data:
            logger.error(f"Error fetching campaign details: {data['error']}")
            _raise_fb_error(data["error"], "Failed to load campaign details")

        return {"campaign": data}

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error fetching campaign details: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/campaign/create")
async def create_campaign(request: Request):
    """Create a new campaign by copying settings from a template"""
    access_token = get_session_data(request, "access_token")
    account_id = get_session_data(request, "account_id")

    if not access_token:
        raise HTTPException(status_code=401, detail="Not authenticated")
    if not account_id:
        raise HTTPException(status_code=400, detail="Please select an ad account first")
    require_workspace_access(request, capability="write")

    body = await request.json()
    template_campaign_id = body.get("template_campaign_id")
    name = body.get("name")
    optimization = body.get("optimization", "COPY")
    app_identity = _app_identity_from_body(body)

    if not template_campaign_id or not name:
        raise HTTPException(status_code=400, detail="Missing required fields: template_campaign_id, name")
    if app_identity and optimization != "COPY":
        raise HTTPException(status_code=400, detail="Explicit purchase app promotion requires copying template optimization.")

    # Phase 1 safeguard: halt if ad account is not ACTIVE
    await validate_account_for_upload(access_token, account_id)

    try:
        # 1. Get template campaign details
        template_url = f"https://graph.facebook.com/{FACEBOOK_API_VERSION}/{template_campaign_id}"
        template_params = {
            "access_token": access_token,
            "fields": (
                "objective,special_ad_categories,buying_type,bid_strategy,"
                "daily_budget,lifetime_budget,spend_cap,"
                "is_adset_budget_sharing_enabled,is_skadnetwork_attribution,"
                "promoted_object"
            )
        }
        if app_identity:
            template_params["fields"] += ",account_id"

        async with httpx.AsyncClient(timeout=60.0) as client:
            template_response = await client.get(template_url, params=template_params)
            template_data = template_response.json()

            if "error" in template_data:
                _raise_fb_error(template_data["error"], "Failed to load template campaign")
            if app_identity:
                _require_selected_account(template_data, account_id)
                if template_data.get("objective") != "OUTCOME_APP_PROMOTION":
                    raise HTTPException(status_code=400, detail="Changing the promoted app requires an app-promotion campaign template.")
                await _validate_advertisable_app(client, access_token, account_id, app_identity)

            # 2. Build payload for new campaign
            payload = {
                "name": name,
                "status": "ACTIVE",
                "objective": template_data.get("objective", "OUTCOME_AWARENESS"),
                "special_ad_categories": template_data.get("special_ad_categories", [])
            }

            if optimization == "APP_INSTALLS":
                payload["objective"] = "OUTCOME_APP_PROMOTION"
                payload["status"] = "PAUSED"

            # An app-install campaign takes its budget at the AD SET level (the
            # user enters it in the create form). Copying the template's
            # campaign-level budget would collide with that — Meta rejects a
            # campaign budget plus an ad set budget — so a CBO template could
            # never produce a working app-install campaign.
            is_app_install = optimization == "APP_INSTALLS"

            # Copy optional fields if they exist
            if "buying_type" in template_data:
                payload["buying_type"] = template_data["buying_type"]
            # Automatic bidding: leave bid_strategy unset so Meta applies its
            # default (lowest cost without cap) rather than the template's cap.
            if "bid_strategy" in template_data and not is_app_install:
                payload["bid_strategy"] = template_data["bid_strategy"]
            if not is_app_install:
                if "daily_budget" in template_data:
                    payload["daily_budget"] = template_data["daily_budget"]
                if "lifetime_budget" in template_data:
                    payload["lifetime_budget"] = template_data["lifetime_budget"]
            if "spend_cap" in template_data:
                payload["spend_cap"] = template_data["spend_cap"]
            # AEM/SKAN ad sets can only belong to an iOS 14+ campaign. Meta
            # represents that campaign-level constraint with this flag. If it
            # is omitted while cloning an iOS campaign, campaign creation
            # succeeds but every copied AEM/SKAN ad set is then rejected with
            # error 100/3955009. Preserve the source value exactly; do not infer
            # it from the objective because non-iOS app-promotion campaigns use
            # the same objective.
            if "is_skadnetwork_attribution" in template_data:
                payload["is_skadnetwork_attribution"] = template_data[
                    "is_skadnetwork_attribution"
                ]
            # Meta requires the iTunes application ID and App Store URL on an
            # iOS 14+ campaign. They are represented by the campaign-level
            # promoted_object, separate from the ad set's promoted_object.
            # Omitting this lets a normal app-promotion clone succeed but makes
            # an iOS 14+ clone fail with error 100/2490250.
            if "promoted_object" in template_data:
                payload["promoted_object"] = template_data["promoted_object"]
            if app_identity:
                payload["promoted_object"] = {key: app_identity[key] for key in ("application_id", "object_store_url")}
                payload["status"] = "PAUSED"
                # The new app has one explicitly budgeted ad set. A copied
                # campaign budget would conflict with that amount.
                for key in ("daily_budget", "lifetime_budget", "bid_strategy", "spend_cap"):
                    payload.pop(key, None)
            # Keyed off the PAYLOAD, not the template: an app-install campaign
            # deliberately carries no campaign budget even when its template had
            # one, and Meta requires this flag whenever budgets live on ad sets.
            if "daily_budget" not in payload and "lifetime_budget" not in payload:
                # Meta requires an explicit choice for ad-set-budget campaigns.
                # Preserve the template setting when available; older campaigns
                # may omit it, in which case disabled matches the legacy behavior.
                payload["is_adset_budget_sharing_enabled"] = template_data.get(
                    "is_adset_budget_sharing_enabled", False
                )

            # 3. Create new campaign
            create_url = f"https://graph.facebook.com/{FACEBOOK_API_VERSION}/{account_id}/campaigns"
            create_response = await client.post(
                create_url,
                params={"access_token": access_token},
                json=payload
            )
            result = create_response.json()

            if "error" in result:
                error = result["error"]
                logger.error(f"Error creating campaign: {error}")
                _raise_fb_error(error, "Failed to create campaign")

            logger.info(f"Created new campaign: {result.get('id')}")
            return {"success": True, "campaign_id": result.get("id"), "name": name}

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error creating campaign: {e}")
        raise HTTPException(status_code=500, detail=str(e))
