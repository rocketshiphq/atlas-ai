"""
Pre-flight validation for Meta API write operations.

Provides:
- get_ad_account_status: fetch account_status and disable_reason from Meta
- validate_account_for_upload: halt if account is not ACTIVE
- validate_ad_copy_single, validate_ad_copy_batch_*: input length + required-field checks
"""
import hashlib
import logging
import time
from datetime import datetime, timezone
from typing import List, Optional, Dict, Any

import httpx
from fastapi import HTTPException

from config import FACEBOOK_API_VERSION

logger = logging.getLogger(__name__)

MAX_HEADLINE_LEN = 255
MAX_PRIMARY_TEXT_LEN = 2200
UNUSABLE_TARGET_STATUSES = {"ARCHIVED", "DELETED"}

# Account status is a property of the ad account itself, not of the user/session,
# so a module-level cache is correct (any user querying act_X gets the same status).
# 30s TTL bounds the staleness window for the disabled-mid-session edge case.
ACCOUNT_STATUS_CACHE_TTL_SECONDS = 30
_account_status_cache: Dict[str, Dict[str, Any]] = {}

# promote_pages is a property of the ad account: which Facebook Pages are formally
# connected to it for advertising. A user trying to upload an ad to act_X with a
# page_id that isn't in act_X's promote_pages is most likely making a mistake
# (e.g. wrong client's page selected). 60s TTL because BM admins occasionally add
# pages mid-session; this cap keeps the wrong-upload prevention strong while
# allowing fresh BM connections to take effect within a minute.
PROMOTE_PAGES_CACHE_TTL_SECONDS = 60
# Keyed by (account, token fingerprint): the list depends on WHICH token asks.
# The system user and an operator's login can see different Pages on the same
# account, and the upload path may use either (see meta_token_resolver).
_promote_pages_cache: Dict[str, Dict[str, Any]] = {}


def _promote_pages_cache_key(account_id: str, access_token: str) -> str:
    fingerprint = hashlib.sha256((access_token or "").encode("utf-8")).hexdigest()[:12]
    return f"{account_id}:{fingerprint}"


def _cache_get(account_id: str) -> Optional[Dict[str, Any]]:
    clean_id = _strip_act_prefix(account_id)
    entry = _account_status_cache.get(clean_id)
    if not entry:
        return None
    if time.time() - entry["fetched_at"] > ACCOUNT_STATUS_CACHE_TTL_SECONDS:
        return None
    return entry["status_data"]


def _cache_set(account_id: str, status_data: Dict[str, Any]) -> None:
    clean_id = _strip_act_prefix(account_id)
    _account_status_cache[clean_id] = {
        "status_data": status_data,
        "fetched_at": time.time(),
    }


def _cache_clear(account_id: Optional[str] = None) -> None:
    """Clear cache for one account (None = clear all). For tests/debug."""
    if account_id is None:
        _account_status_cache.clear()
        return
    clean_id = _strip_act_prefix(account_id)
    _account_status_cache.pop(clean_id, None)

AD_ACCOUNT_STATUS_NAMES = {
    1: "ACTIVE",
    2: "DISABLED",
    3: "UNSETTLED",
    7: "PENDING_RISK_REVIEW",
    8: "PENDING_SETTLEMENT",
    9: "IN_GRACE_PERIOD",
    100: "PENDING_CLOSURE",
    101: "CLOSED",
    201: "ANY_ACTIVE",
    202: "ANY_CLOSED",
}


def _strip_act_prefix(account_id: str) -> str:
    return (account_id or "").strip().replace("act_", "")


def _normalize_status(value: Optional[str]) -> str:
    return str(value or "").strip().upper()


def _parse_meta_datetime(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None

    raw = str(value).strip()
    candidates = [raw]
    if raw.endswith("Z"):
        candidates.append(raw[:-1] + "+00:00")
    if len(raw) >= 5 and raw[-5] in {"+", "-"} and raw[-3] != ":":
        candidates.append(raw[:-2] + ":" + raw[-2:])

    for candidate in candidates:
        try:
            parsed = datetime.fromisoformat(candidate)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc)
        except ValueError:
            continue

    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%d %H:%M:%S%z"):
        try:
            return datetime.strptime(raw, fmt).astimezone(timezone.utc)
        except ValueError:
            continue

    raise ValueError(f"Could not parse Meta datetime: {raw}")


async def get_ad_account_status(access_token: str, account_id: str) -> Optional[Dict[str, Any]]:
    """Fetch account_status and disable_reason for an ad account.

    Returns {'account_status': int, 'disable_reason': int|None} on success,
    None on any fetch failure (network, Meta error, malformed JSON).
    """
    clean_id = _strip_act_prefix(account_id)
    if not clean_id:
        return None

    url = f"https://graph.facebook.com/{FACEBOOK_API_VERSION}/act_{clean_id}"
    params = {
        "access_token": access_token,
        "fields": "account_status,disable_reason",
    }
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.get(url, params=params)
            result = response.json()
        if "error" in result:
            logger.error(f"Account status fetch error for {clean_id}: {result['error']}")
            return None
        return {
            "account_status": result.get("account_status"),
            "disable_reason": result.get("disable_reason"),
        }
    except Exception as e:
        logger.error(f"Failed to fetch account status for {clean_id}: {type(e).__name__}: {e}")
        return None


async def validate_account_for_upload(access_token: str, account_id: str) -> None:
    """Halt the request if the ad account is not ACTIVE.

    Cached per-account for 30s. Bounded-staleness tradeoff: if the account is
    disabled within that window, up to 30s of writes can still get through
    before we re-check. Acceptable because (a) account disablement is rare,
    (b) Meta's own ad creation API will reject writes to disabled accounts
    anyway (this preflight is about avoiding ban-cascade volume, not preventing
    every single write).

    Raises:
        HTTPException(503): could not verify status (network/Meta error)
        HTTPException(400): account is not ACTIVE
    """
    status_data = _cache_get(account_id)
    if status_data is None:
        status_data = await get_ad_account_status(access_token, account_id)
        if status_data is None:
            logger.warning(f"VALIDATION_REJECT: Could not verify status for {_strip_act_prefix(account_id)} (Meta unreachable)")
            raise HTTPException(
                status_code=503,
                detail="Could not verify ad account status with Meta. Try again in a moment.",
            )
        _cache_set(account_id, status_data)
        logger.info(f"Account status fetched and cached for {_strip_act_prefix(account_id)}")
    else:
        logger.info(f"Account status cache hit for {_strip_act_prefix(account_id)}")
    account_status = status_data.get("account_status")
    if account_status == 1:
        return

    status_name = AD_ACCOUNT_STATUS_NAMES.get(account_status, f"status={account_status}")
    clean_id = _strip_act_prefix(account_id)
    msg_parts = [f"Ad account {clean_id} is not active ({status_name})."]
    disable_reason = status_data.get("disable_reason")
    if disable_reason is not None:
        msg_parts.append(f"disable_reason={disable_reason}.")
    if account_status == 9:
        msg_parts.append("This usually means a billing issue. Check Ads Manager > Billing.")
    else:
        msg_parts.append("Resolve in Ads Manager before uploading.")
    detail = " ".join(msg_parts)
    logger.warning(f"VALIDATION_REJECT: {detail}")
    raise HTTPException(status_code=400, detail=detail)


async def validate_target_adset_for_upload(
    access_token: str,
    account_id: str,
    ad_set_id: str,
    now: Optional[datetime] = None,
) -> None:
    """Halt upload when the selected target ad set is clearly unusable.

    This catches the common upload-then-fail cascade where an ad set has already
    ended, was archived/deleted, or belongs to a different account. Paused ad
    sets are intentionally allowed: media buyers often prepare ads inside paused
    ad sets and activate them later.

    Raises:
        HTTPException(400): missing ad set, wrong account, ended, archived, deleted
        HTTPException(503): could not verify target ad set with Meta
    """
    if not ad_set_id:
        detail = "Target ad set is required for upload."
        logger.warning(f"VALIDATION_REJECT: {detail}")
        raise HTTPException(status_code=400, detail=detail)

    clean_account = _strip_act_prefix(account_id)
    if not clean_account:
        detail = "Ad account is required for target ad set verification."
        logger.warning(f"VALIDATION_REJECT: {detail}")
        raise HTTPException(status_code=400, detail=detail)

    url = f"https://graph.facebook.com/{FACEBOOK_API_VERSION}/{ad_set_id}"
    params = {
        "access_token": access_token,
        "fields": (
            "id,name,account_id,status,effective_status,configured_status,end_time,"
            "campaign{id,name,status,effective_status,configured_status}"
        ),
    }

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(url, params=params)
            data = resp.json()
    except Exception as e:
        logger.error(f"Target ad set fetch failed for {ad_set_id}: {type(e).__name__}: {e}")
        raise HTTPException(
            status_code=503,
            detail="Could not verify the target ad set with Meta. No assets were uploaded. Try again in a moment.",
        )

    if "error" in data:
        err = data["error"]
        logger.error(f"Target ad set fetch error for {ad_set_id}: {err}")
        raise HTTPException(
            status_code=503,
            detail=(
                "Could not verify the target ad set with Meta. No assets were uploaded. "
                f"Meta error {err.get('code')}: {err.get('message', 'unknown')}."
            ),
        )

    returned_account = _strip_act_prefix(data.get("account_id", ""))
    if returned_account and returned_account != clean_account:
        detail = (
            f"Target ad set '{data.get('name') or ad_set_id}' belongs to ad account "
            f"act_{returned_account}, but the selected account is act_{clean_account}. "
            "Choose an ad set from the selected account before uploading."
        )
        logger.warning(f"VALIDATION_REJECT: {detail}")
        raise HTTPException(status_code=400, detail=detail)

    label = data.get("name") or ad_set_id
    current_time = now or datetime.now(timezone.utc)
    if current_time.tzinfo is None:
        current_time = current_time.replace(tzinfo=timezone.utc)
    current_time = current_time.astimezone(timezone.utc)

    if data.get("end_time"):
        try:
            end_time = _parse_meta_datetime(data.get("end_time"))
        except ValueError as e:
            logger.error(f"Target ad set end_time parse failed for {ad_set_id}: {e}")
            raise HTTPException(
                status_code=503,
                detail="Could not verify the target ad set end date with Meta. No assets were uploaded. Try again in a moment.",
            )
        if end_time and end_time <= current_time:
            ended_on = end_time.strftime("%Y-%m-%d %H:%M UTC")
            detail = (
                f"Target ad set '{label}' ended on {ended_on}. No assets were uploaded. "
                "Choose an active ad set or extend the end date in Ads Manager before retrying."
            )
            logger.warning(f"VALIDATION_REJECT: {detail}")
            raise HTTPException(status_code=400, detail=detail)

    adset_statuses = [
        _normalize_status(data.get("status")),
        _normalize_status(data.get("configured_status")),
        _normalize_status(data.get("effective_status")),
    ]
    unusable = next((status for status in adset_statuses if status in UNUSABLE_TARGET_STATUSES), "")
    if unusable:
        detail = (
            f"Target ad set '{label}' is {unusable.lower()}. No assets were uploaded. "
            "Choose a different target ad set in Ads Manager before retrying."
        )
        logger.warning(f"VALIDATION_REJECT: {detail}")
        raise HTTPException(status_code=400, detail=detail)

    campaign = data.get("campaign") or {}
    campaign_label = campaign.get("name") or campaign.get("id") or "the parent campaign"
    campaign_statuses = [
        _normalize_status(campaign.get("status")),
        _normalize_status(campaign.get("configured_status")),
        _normalize_status(campaign.get("effective_status")),
    ]
    campaign_unusable = next((status for status in campaign_statuses if status in UNUSABLE_TARGET_STATUSES), "")
    if campaign_unusable:
        detail = (
            f"Target ad set '{label}' is inside campaign '{campaign_label}', which is "
            f"{campaign_unusable.lower()}. No assets were uploaded. Choose an ad set "
            "inside an active or paused campaign before retrying."
        )
        logger.warning(f"VALIDATION_REJECT: {detail}")
        raise HTTPException(status_code=400, detail=detail)


def validate_template_page_match(
    template_actor_id: Optional[str],
    page_id: str,
    acknowledged: bool,
) -> None:
    """Halt upload if the template ad's page doesn't match the user's selected page.

    A template's creative.actor_id is the page the original ad was published under.
    Publishing a template's ad copy under a different page is sometimes intentional
    (e.g. reusing winning creative on a new page) but more often a mistake (wrong
    client's page accidentally selected). The frontend's 'Change Anyway' modal lets
    the user explicitly opt into the mismatch; this check enforces that the opt-in
    actually happened, server-side.

    No-ops when template_actor_id is None (template has no page) or when there's
    a match. Allows mismatch only when acknowledged=True.

    Raises:
        HTTPException(400): mismatch without acknowledgement
    """
    if not template_actor_id:
        return  # nothing to check
    if template_actor_id == page_id:
        return  # match, all good
    if acknowledged:
        logger.info(
            f"Template-page mismatch acknowledged by user: "
            f"template_actor={template_actor_id}, selected_page={page_id}"
        )
        return
    detail = (
        f"This template was published under page {template_actor_id} but you've "
        f"selected page {page_id}. Publishing a template's creative under a different "
        f"page can publish under the wrong client's page by mistake. To proceed anyway, "
        f"click the 'Change' button on the page selector and confirm 'Change Anyway' "
        f"in the warning, or select a template that matches your chosen page."
    )
    logger.warning(f"VALIDATION_REJECT: {detail}")
    raise HTTPException(status_code=400, detail=detail)


async def validate_page_for_account(access_token: str, account_id: str, page_id: str) -> None:
    """Halt the upload if page_id is not in account_id's promote_pages list.

    This prevents the most expensive ban-cascade footgun in Atlas: a user
    selecting an ad account belonging to client A and a page belonging to client B,
    then publishing ads under the wrong page. Meta will likely reject those creates,
    but a few may slip through, and the wrong-page activity itself can flag the
    account.

    Fail-closed: if Meta is unreachable or returns an error, raise 503 to block
    the upload rather than letting an unverified (account, page) combination through.

    Raises:
        HTTPException(400): page_id missing, or page is not connected to the account
        HTTPException(503): Meta unreachable or returned an error
    """
    if not page_id:
        detail = "Page is required for upload."
        logger.warning(f"VALIDATION_REJECT: {detail}")
        raise HTTPException(status_code=400, detail=detail)

    clean_account = _strip_act_prefix(account_id)
    if not clean_account:
        detail = "Ad account is required for upload."
        logger.warning(f"VALIDATION_REJECT: {detail}")
        raise HTTPException(status_code=400, detail=detail)

    # Check cache
    cache_key = _promote_pages_cache_key(clean_account, access_token)
    entry = _promote_pages_cache.get(cache_key)
    if entry and time.time() - entry["fetched_at"] < PROMOTE_PAGES_CACHE_TTL_SECONDS:
        page_ids = entry["pages"]
        logger.info(f"promote_pages cache hit for act_{clean_account} ({len(page_ids)} pages)")
    else:
        url = f"https://graph.facebook.com/{FACEBOOK_API_VERSION}/act_{clean_account}/promote_pages"
        params = {"access_token": access_token, "fields": "id,name", "limit": 100}
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.get(url, params=params)
                data = resp.json()
        except Exception as e:
            logger.error(f"promote_pages fetch failed for act_{clean_account}: {type(e).__name__}: {e}")
            raise HTTPException(
                status_code=503,
                detail="Could not verify page is connected to ad account (Meta unreachable). Try again in a moment.",
            )

        if "error" in data:
            err = data["error"]
            logger.error(f"promote_pages error for act_{clean_account}: {err}")
            raise HTTPException(
                status_code=503,
                detail=(
                    f"Could not verify page is connected to ad account "
                    f"(Meta error {err.get('code')}: {err.get('message', 'unknown')})."
                ),
            )

        page_ids = [p.get("id") for p in data.get("data", []) if p.get("id")]
        _promote_pages_cache[cache_key] = {
            "pages": page_ids,
            "fetched_at": time.time(),
        }
        logger.info(f"promote_pages fetched for act_{clean_account}: {len(page_ids)} pages cached")

    if page_id not in page_ids:
        # Zero pages and "this one page is missing" have different causes and
        # different fixes. Telling a user with no Page access at all to go check
        # the ad account's Connected Pages sends them to the wrong screen.
        if not page_ids:
            detail = (
                f"You don't have access to any Facebook Page on ad account act_{clean_account}, "
                f"so this upload can't publish under page {page_id}. Meta returned zero promotable "
                f"pages for this account. This is a Page-permission gap, not a login problem. "
                f"Fix: in Meta Business Settings go to Accounts → Pages → [the Page] → Assign "
                f"People → add your user and tick the 'Advertise' task. If the Page lives in the "
                f"client's Business Manager, ask them to share it with your Business as a partner "
                f"with the Advertise task. Then retry the upload."
            )
        else:
            detail = (
                f"Page {page_id} is not connected to ad account act_{clean_account}. "
                f"This safety check prevents ads from being published under the wrong page by mistake. "
                f"You do have access to {len(page_ids)} other page(s) on this account, so your login "
                f"is fine — this specific page just isn't connected. "
                f"To connect them: in Meta Business Manager go to Business Settings → Ad Accounts → "
                f"[your ad account] → Connected Pages → Add this page. Then retry the upload."
            )
        logger.warning(f"VALIDATION_REJECT: {detail}")
        raise HTTPException(status_code=400, detail=detail)


async def validate_adset_for_dynamic_creative(
    access_token: str,
    ad_set_id: str,
    create_dynamic_ad: bool,
    file_count: int,
) -> None:
    """Halt the upload if a Dynamic Creative ad is being created in a
    non-Dynamic-Creative ad set.

    Why this exists: when the user picks 'Dynamic Ad' for a multi-asset upload,
    Atlas packages the assets into a single asset_feed_spec ad. Meta
    rejects this with code 100 / subcode 1885998 ('Cannot Create Dynamic
    Creative ad In Non-Dynamic Creative Ad Set') if the destination ad set
    is not flagged is_dynamic_creative=True. The rejection only fires AFTER
    every asset is uploaded, wasting minutes of API calls and burning the
    BUC rate-limit budget. An operator hit this on 2026-05-08: 7 videos uploaded,
    0 ads created, then a 429 cascade on retry.

    Fail-closed on Meta unreachable so we don't quietly drop the safety net.

    Raises:
        HTTPException(400): mismatch (dynamic-ad intent vs non-dynamic ad set)
        HTTPException(503): could not verify ad set type
    """
    if not create_dynamic_ad or file_count <= 1:
        return  # only matters for multi-asset dynamic uploads

    if not ad_set_id:
        return  # no ad set to check; other validation will catch this

    url = f"https://graph.facebook.com/{FACEBOOK_API_VERSION}/{ad_set_id}"
    params = {"access_token": access_token, "fields": "is_dynamic_creative,name"}
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(url, params=params)
            data = resp.json()
    except Exception as e:
        logger.error(f"Ad set fetch failed for {ad_set_id}: {type(e).__name__}: {e}")
        raise HTTPException(
            status_code=503,
            detail="Could not verify ad set is Dynamic Creative (Meta unreachable). Try again in a moment.",
        )

    if "error" in data:
        err = data["error"]
        logger.error(f"Ad set fetch error for {ad_set_id}: {err}")
        raise HTTPException(
            status_code=503,
            detail=(
                f"Could not verify ad set is Dynamic Creative "
                f"(Meta error {err.get('code')}: {err.get('message', 'unknown')})."
            ),
        )

    if not data.get("is_dynamic_creative"):
        adset_name = data.get("name", ad_set_id)
        detail = (
            f"Ad set '{adset_name}' is not a Dynamic Creative ad set, but you've "
            f"chosen Dynamic Ad with {file_count} assets. Meta only allows Dynamic "
            f"Creative ads inside Dynamic Creative ad sets. Either pick (or create) "
            f"a Dynamic Creative ad set, or uncheck 'Dynamic Ad' to upload the assets "
            f"as separate individual ads instead."
        )
        logger.warning(f"VALIDATION_REJECT: {detail}")
        raise HTTPException(status_code=400, detail=detail)


async def validate_adset_campaign_attribution(
    access_token: str,
    ad_set_id: str,
) -> None:
    """Halt the upload if an iOS-targeted ad set is missing campaign_attribution.

    Why this exists: Meta returns error 3955011 ('Aggregated Event Measurement
    setup required') when ads are created in an iOS 14+ ad set without
    campaign_attribution set to AEM or SKAN. Like the dynamic-creative
    mismatch, the rejection fires AFTER all assets are uploaded, wasting
    upload time and BUC rate-limit budget. Atlas's ad-set creation
    flow propagates campaign_attribution from templates correctly, but
    users frequently pick existing ad sets created outside Atlas
    (manual setup in Ads Manager, legacy ad sets) that may lack the field.

    Heuristic: only block when the ad set actually targets iOS, since
    Android/desktop-only ad sets don't need campaign_attribution and would
    be false positives. iOS targeting is detected via:
      - user_os explicitly contains 'iOS' / 'iOS_ver_X' OR
      - user_os is unset and device_platforms isn't desktop-only (Meta
        defaults to all platforms, which includes iOS)

    Fail-open on Meta unreachable: this is an opportunistic check; the
    other preflights already enforce the ban-cascade safety net, so
    blocking on transient Meta errors here would create more noise than
    it prevents.

    Raises:
        HTTPException(400): iOS-targeted ad set without campaign_attribution
    """
    if not ad_set_id:
        return

    url = f"https://graph.facebook.com/{FACEBOOK_API_VERSION}/{ad_set_id}"
    params = {
        "access_token": access_token,
        "fields": "campaign_attribution,targeting,name",
    }
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(url, params=params)
            data = resp.json()
    except Exception as e:
        logger.warning(
            f"campaign_attribution check skipped (Meta unreachable) for {ad_set_id}: "
            f"{type(e).__name__}: {e}"
        )
        return

    if "error" in data:
        logger.warning(
            f"campaign_attribution check skipped for {ad_set_id}: {data['error']}"
        )
        return

    if data.get("campaign_attribution"):
        return

    targeting = data.get("targeting") or {}
    user_os = targeting.get("user_os") or []
    device_platforms = targeting.get("device_platforms") or []

    explicit_ios = any(os and os.lower().startswith("ios") for os in user_os)
    desktop_only = bool(device_platforms) and all(
        dp and dp.lower() == "desktop" for dp in device_platforms
    )
    no_os_filter = not user_os

    targets_ios = explicit_ios or (no_os_filter and not desktop_only)
    if not targets_ios:
        return

    adset_name = data.get("name", ad_set_id)
    detail = (
        f"Ad set '{adset_name}' targets iOS but has no campaign_attribution set. "
        f"Meta rejects ad creation in this case with error 3955011, after every "
        f"asset is uploaded. Open this ad set in Ads Manager and set Attribution "
        f"to 'AEM' (Aggregated Event Measurement) or 'SKAN' (SKAdNetwork), then "
        f"retry. If this ad set should not target iOS, narrow the OS targeting "
        f"and retry."
    )
    logger.warning(f"VALIDATION_REJECT: {detail}")
    raise HTTPException(status_code=400, detail=detail)


def validate_ad_copy_single(
    primary_text: Optional[str],
    headline: Optional[str],
) -> None:
    """Length validation for /api/upload/file. Single-file route always has a
    template_ad_id so required-field checks are unnecessary (template fills gaps)."""
    if primary_text and len(primary_text) > MAX_PRIMARY_TEXT_LEN:
        detail = f"primary_text exceeds {MAX_PRIMARY_TEXT_LEN} characters (got {len(primary_text)})"
        logger.warning(f"VALIDATION_REJECT: {detail}")
        raise HTTPException(status_code=400, detail=detail)
    if headline and len(headline) > MAX_HEADLINE_LEN:
        detail = f"headline exceeds {MAX_HEADLINE_LEN} characters (got {len(headline)})"
        logger.warning(f"VALIDATION_REJECT: {detail}")
        raise HTTPException(status_code=400, detail=detail)


def validate_ad_copy_batch_lengths(
    headlines_list: List[str],
    primary_texts_list: List[str],
) -> None:
    """Length-only validation. Run BEFORE template fallback so we don't waste
    a Meta API fetch on copy that's too long anyway."""
    for h in headlines_list:
        if len(h) > MAX_HEADLINE_LEN:
            preview = h[:50] + ("..." if len(h) > 50 else "")
            detail = f"headline exceeds {MAX_HEADLINE_LEN} chars (got {len(h)}): {preview}"
            logger.warning(f"VALIDATION_REJECT: {detail}")
            raise HTTPException(status_code=400, detail=detail)
    for t in primary_texts_list:
        if len(t) > MAX_PRIMARY_TEXT_LEN:
            detail = f"primary_text exceeds {MAX_PRIMARY_TEXT_LEN} chars (got {len(t)})"
            logger.warning(f"VALIDATION_REJECT: {detail}")
            raise HTTPException(status_code=400, detail=detail)


def validate_ad_copy_batch_required(
    headlines_list: List[str],
    primary_texts_list: List[str],
    web_link: str,
    template_ad_id: Optional[str],
) -> None:
    """Required-field validation. Run AFTER template fallback so template-only
    uploads don't get false-positive rejected."""
    if template_ad_id:
        return
    missing = []
    if not headlines_list:
        missing.append("headlines")
    if not primary_texts_list:
        missing.append("primary_texts")
    if not web_link:
        missing.append("web_link")
    if missing:
        detail = f"Missing required fields with no template_ad_id: {', '.join(missing)}"
        logger.warning(f"VALIDATION_REJECT: {detail}")
        raise HTTPException(status_code=400, detail=detail)
