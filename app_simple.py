from fastapi import FastAPI, HTTPException, UploadFile, File, Form, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from starlette.middleware.sessions import SessionMiddleware
from starlette.concurrency import run_in_threadpool
from typing import List, Mapping, Optional
import uuid
import asyncio
import logging
import os
import secrets
import time
from datetime import datetime, timezone
from typing import Dict
from dotenv import load_dotenv

# Pacing for bulk ad creation. DOCUMENTATION.md flags 2-3s minimum between
# Meta write calls as best practice. We pace WITHIN a batch only (single-file
# uploads have no compounding pattern). Skipped after the last create so the
# batch doesn't end with a wasted sleep.
BULK_CREATE_DELAY_SECONDS = 2


async def _throttle_between_creates(is_last: bool) -> None:
    if not is_last:
        await asyncio.sleep(BULK_CREATE_DELAY_SECONDS)


# In-memory per-account daily counter. UTC date boundary, resets on process
# restart. Pure observability: emit the running total in BATCH_DONE so we can
# spot anomalous volumes per account per day in logs without setting any
# threshold (threshold/UX is for Jack to advise on later).
_daily_ad_counts: Dict[str, Dict] = {}


def _bump_daily_count(account_id: str, n: int) -> int:
    """Increment today's count for account_id by n and return the new total.

    Auto-resets on UTC date change (the entry just gets overwritten).
    """
    if not account_id or n <= 0:
        return _daily_ad_counts.get(account_id, {}).get("count", 0)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    entry = _daily_ad_counts.get(account_id)
    if not entry or entry.get("date") != today:
        entry = {"date": today, "count": 0}
        _daily_ad_counts[account_id] = entry
    entry["count"] += n
    return entry["count"]


# Soft thresholds. Never block. Meta's documented per-account soft limits
# vary by account age (~50/day for new accounts to ~250/day for established).
# 100/200 are conservative middle-ground defaults that won't false-alarm on
# typical agency volumes. Adjust once we have a week of BATCH_DONE data.
VOLUME_ADVISORY_THRESHOLD = 100
VOLUME_PROMINENT_THRESHOLD = 200


def _volume_warning(daily_count: int):
    """Best-judgment soft warning. Returns dict with level + message, or None."""
    if daily_count >= VOLUME_PROMINENT_THRESHOLD:
        return {
            "level": "prominent",
            "message": (
                f"You've created {daily_count} ads on this account today, "
                "approaching Meta's typical soft limits. Consider continuing "
                "tomorrow if not urgent."
            ),
        }
    if daily_count >= VOLUME_ADVISORY_THRESHOLD:
        return {
            "level": "advisory",
            "message": (
                f"You've created {daily_count} ads on this account today. "
                "Meta sometimes flags accounts at high volumes; consider "
                "spacing out remaining uploads."
            ),
        }
    return None

# Load environment variables
load_dotenv()

# No config imports needed - routes import directly from config

# Import Facebook service
from facebook_service import FacebookService, extract_template_primary_texts

# Import session management
from session_manager import get_session_data, get_session_id, init_session
from csrf import csrf_token_for_response, require_csrf
from http_headers import StartupStaticFiles, public_shell_response
from meta_token_resolver import resolve_upload_tokens_for_account
from commercial_route_policy import matching_route_policy
from commercial_access import (
    is_production_env,
    resolve_request_access,
    require_workspace_access,
    require_launch_workspace_access,
    workspace_id as configured_workspace_id,
    workspace_status_payload,
)

ATLAS_BROWSER_API_VERSION = "2026-07-15-commercial-v1"

# Import asset management
from asset_management import group_assets_for_placement_customization

# Import optional launch history runtime wiring
from persistence.launch_history_recorder import LaunchHistoryRecorder
from persistence.launch_history_runtime import configure_launch_history_repository
from commercial_runtime import configure_commercial_runtime
import organization


def commercial_checkout_enabled() -> bool:
    """The open-source edition has no paid checkout."""
    return False


from persistence.launch_history_service import LaunchHistoryService

# Import pre-flight safeguards
from preflight import (
    validate_account_for_upload,
    validate_ad_copy_single,
    validate_ad_copy_batch_lengths,
    validate_ad_copy_batch_required,
    validate_adset_campaign_attribution,
    validate_adset_for_dynamic_creative,
    validate_page_for_account,
    validate_target_adset_for_upload,
    validate_template_page_match,
)

# Import routes
from routes.google import router as google_router
from routes.launch_history import router as launch_history_router
from routes.workspaces import router as workspace_router
from routes.meta_oauth import router as meta_oauth_router
from routes.meta_accounts import router as meta_accounts_router
from routes.meta_ads import router as meta_ads_router


# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

app = FastAPI(title="Atlas")

# Session middleware for OAuth. Cloud Run exposes K_SERVICE; explicit
# ENVIRONMENT is also authoritative so secure-cookie/CORS behavior cannot be
# accidentally disabled merely by moving away from Railway.
def _is_production_runtime(env: Optional[Mapping[str, str]] = None) -> bool:
    source = os.environ if env is None else env
    explicit = str(source.get("ENVIRONMENT", "")).strip().lower()
    return bool(source.get("RAILWAY_ENVIRONMENT") or source.get("K_SERVICE")) or explicit in {
        "production",
        "prod",
        "staging",
    }


is_production = _is_production_runtime()


def _required_session_secret() -> str:
    secret_key = os.getenv("SECRET_KEY")
    # Require a real secret in any non-development environment, not just Railway.
    # A production deploy that sets ENVIRONMENT=production but not RAILWAY_ENVIRONMENT
    # must NOT silently fall back to the public constant below (forgeable cookies).
    explicit_env = os.getenv("ENVIRONMENT", "").strip().lower()
    require_secret = is_production or explicit_env in ("production", "prod", "staging")
    if require_secret and not secret_key:
        raise RuntimeError("SECRET_KEY is required outside local development")
    if not secret_key:
        logger.warning(
            "SECRET_KEY not set — using an insecure development session secret. "
            "Never run this configuration in production."
        )
    return secret_key or "atlas-dev-secret-key"


def _allowed_cors_origins() -> list[str]:
    configured = os.getenv("CORS_ALLOWED_ORIGINS")
    if configured:
        return [origin.strip() for origin in configured.split(",") if origin.strip()]
    if is_production:
        origin = os.getenv("PUBLIC_APP_ORIGIN", organization.text("publicAppOrigin"))
        return [origin] if origin else []
    return ["*"]


# Mount static files directory
app.mount("/static", StartupStaticFiles(directory="static"), name="static")

# Include routers
app.include_router(google_router)
app.include_router(launch_history_router)
app.include_router(workspace_router)
app.include_router(meta_oauth_router)
app.include_router(meta_accounts_router)
app.include_router(meta_ads_router)

configure_commercial_runtime(app)
configure_launch_history_repository(app)


@app.get("/healthz")
async def healthz():
    """Liveness probe: returns 200 with no external calls (safe for load balancers)."""
    return {"status": "ok"}


@app.get("/readyz")
async def readyz():
    """Readiness probe: 200 when the app is serving, 503 if launch-history storage
    was requested but failed to configure."""
    backend = os.getenv("LAUNCH_HISTORY_BACKEND")
    repo = getattr(app.state, "launch_history_repository", None)
    if backend and repo is None:
        raise HTTPException(status_code=503, detail="Launch history storage not ready")
    checkout_enabled = commercial_checkout_enabled()
    return {"status": "ready", "commercial_checkout": checkout_enabled}

# In-memory storage (replace with database later)
jobs = {}
_launch_history_recorded_job_ids = set()


def _int_env(name: str, default: int) -> int:
    """Read an int env var, falling back to the default on a missing/malformed
    value rather than crashing (a bad env value must not take the app down)."""
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        logger.warning(f"Invalid {name} env value; using default {default}")
        return default


_UPLOAD_READ_CHUNK_BYTES = 1024 * 1024


async def _read_upload_file_limited(file: UploadFile, max_bytes: int) -> bytes:
    """Read an upload in bounded chunks, retaining at most max_bytes + 1 bytes."""
    max_bytes = max(0, max_bytes)
    filename = file.filename or "upload"
    size = getattr(file, "size", None)
    if size is not None and size > max_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"File '{filename}' exceeds the {_int_env('MAX_UPLOAD_FILE_MB', 500)} MB per-file limit.",
        )

    data = bytearray()
    while len(data) <= max_bytes:
        remaining_with_probe = max_bytes - len(data) + 1
        chunk = await file.read(min(_UPLOAD_READ_CHUNK_BYTES, remaining_with_probe))
        if not chunk:
            break
        data.extend(chunk)
        if len(data) > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"File '{filename}' exceeds the {_int_env('MAX_UPLOAD_FILE_MB', 500)} MB per-file limit.",
            )
    return bytes(data)


# Evict finished jobs older than this so the in-memory dict does not grow without
# bound over the life of the process (each batch upload adds one entry forever).
_JOBS_TTL_SECONDS = _int_env("JOBS_TTL_SECONDS", 6 * 3600)  # 6 hours


def _evict_stale_jobs(now: float = None) -> int:
    """Remove jobs older than the TTL and prune their recorded-id entries.

    Lazy eviction: called when a new job is created, so no background task is
    needed. Returns the number of jobs evicted (for logging/tests).
    """
    now = time.time() if now is None else now
    stale = [
        jid for jid, job in jobs.items()
        if now - job.get("created_at", now) > _JOBS_TTL_SECONDS
    ]
    for jid in stale:
        jobs.pop(jid, None)
        _launch_history_recorded_job_ids.discard(jid)
    if stale:
        logger.info(f"Evicted {len(stale)} stale job(s) from in-memory store")
    return len(stale)


SENSITIVE_HISTORY_KEY_PARTS = (
    "token",
    "secret",
    "password",
    "cookie",
    "session",
    "auth",
)


def _launch_history_repository(request: Request):
    return getattr(request.app.state, "launch_history_repository", None)


def _launch_history_context(
    *,
    request: Request = None,
    account_id=None,
    page_id=None,
    ad_set_id=None,
    template_ad_id=None,
    mode=None,
    ad_name=None,
    primary_text=None,
    headline=None,
    web_link=None,
    cta_type=None,
    url_tags=None,
    filename=None,
    media_type=None,
    mime_type=None,
):
    workspace_id = _workspace_id(request)
    created_by = _created_by(request)
    return {
        "workspace_id": workspace_id,
        "created_by": created_by,
        "user_id": created_by,
        "mode": mode,
        "account": _safe_history_identity(account_id),
        "page": _safe_history_identity(page_id),
        "adset": _safe_history_identity(ad_set_id),
        "template": _safe_history_identity(template_ad_id),
        "ad_copy": _scrub_history_payload(
            {
                "primary_text": primary_text,
                "headline": headline,
                "description": None,
            }
        ),
        "destination": _scrub_history_payload(
            {
                "web_link": web_link,
                "cta_type": cta_type,
                "url_tags": url_tags,
            }
        ),
        "source": _scrub_history_payload(
            {
                "filename": filename or ad_name,
                "source_type": "local" if filename else None,
                "media_type": media_type,
                "mime_type": mime_type,
            }
        ),
    }


def _workspace_id(request: Request = None) -> str:
    if request is not None:
        session_workspace = get_session_data(request, "workspace_id")
        if session_workspace:
            return str(session_workspace)
    if _is_production_runtime():
        raise HTTPException(
            status_code=503,
            detail="Trusted workspace context is unavailable.",
        )
    return configured_workspace_id()


def _created_by(request: Request = None) -> str:
    if request is None:
        return "system"
    session_user_id = get_session_data(request, "user_id")
    if session_user_id:
        return str(session_user_id)
    try:
        session_id = get_session_id(request)
    except Exception:
        session_id = None
    if session_id:
        return f"session_{str(session_id).replace('-', '')[:12]}"
    return "system"


def _safe_history_identity(value):
    if not value:
        return {}
    return {"id": str(value)}


def _scrub_history_payload(value):
    if isinstance(value, (bytes, bytearray, memoryview)):
        return None
    if isinstance(value, dict):
        safe = {}
        for key, child in value.items():
            key_text = str(key)
            lowered = key_text.lower()
            if any(part in lowered for part in SENSITIVE_HISTORY_KEY_PARTS):
                continue
            if child is None:
                safe[key_text] = None
                continue
            cleaned = _scrub_history_payload(child)
            if cleaned is not None:
                safe[key_text] = cleaned
        return safe
    if isinstance(value, (list, tuple)):
        return [
            cleaned
            for cleaned in (_scrub_history_payload(item) for item in value)
            if cleaned is not None
        ]
    if hasattr(value, "headers") or hasattr(value, "session"):
        return None
    return value


def _record_single_launch_history(request: Request, launch_id: str, context: dict, response_content: dict):
    repository = _launch_history_repository(request)
    if repository is None:
        return
    safe_response = _scrub_history_payload(response_content)
    LaunchHistoryRecorder(repository).record_single_upload(launch_id, context, safe_response)


def _record_batch_launch_history(request: Request, job: dict, context: dict):
    repository = _launch_history_repository(request)
    if repository is None:
        return
    job_id = job.get("id")
    if not job_id or job_id in _launch_history_recorded_job_ids:
        return
    safe_job = _safe_history_job(job)
    LaunchHistoryRecorder(repository).record_batch_upload(safe_job, context)
    _launch_history_recorded_job_ids.add(job_id)


def _safe_history_job(job: dict):
    allowed = {
        "id",
        "status",
        "total",
        "completed",
        "errors",
        "error",
        "created_ads",
        "placement_ads",
        "skipped_assets",
        "ad_id",
        "create_dynamic_ad",
        "placement_groups",
        "combinations",
        "assets_used",
    }
    return {
        key: _scrub_history_payload(job.get(key))
        for key in allowed
        if key in job
    }


def _reset_launch_history_recorded_jobs_for_tests():
    _launch_history_recorded_job_ids.clear()


# ============ File Upload Endpoint ============

@app.post("/api/upload/clone")
async def clone_app_ad(request: Request):
    """Copy an existing app-ad post exactly, always paused, into the selected account."""
    from exact_clone import clone_existing_app_ad
    token = get_session_data(request, "access_token")
    if not token:
        raise HTTPException(401, "Not authenticated")
    require_workspace_access(request, capability="write")
    body = await request.json()
    if not isinstance(body, dict) or set(body) - {"source_ad_id", "ad_set_id", "ad_name"}:
        raise HTTPException(400, "Clone accepts source_ad_id, ad_set_id and ad_name only; copies are always paused.")
    account_id = get_session_data(request, "account_id")
    page_id = get_session_data(request, "page_id")
    context = _launch_history_context(request=request, account_id=str(account_id or "").removeprefix("act_"),
        page_id=page_id, ad_set_id=body.get("ad_set_id"), template_ad_id=body.get("source_ad_id"),
        mode="clone", ad_name=body.get("ad_name"), media_type="existing_post")
    context["source"] = {"source_type":"meta_existing_post", "source_ad_id":body.get("source_ad_id")}
    launch_id = str(uuid.uuid4())
    try:
        result = await clone_existing_app_ad(token, account_id, page_id,
            body.get("source_ad_id"), body.get("ad_set_id"), body.get("ad_name"))
    except HTTPException as exc:
        _record_single_launch_history(request, launch_id, context, {"success":False, "error":str(exc.detail)})
        raise
    _record_single_launch_history(request, launch_id, context, result)
    return {**result, "launch_id":launch_id}

@app.post("/api/upload/file")
async def upload_file(
    request: Request,
    file: UploadFile = File(...),
    template_ad_id: str = Form(...),
    ad_set_id: str = Form(...),
    ad_name: str = Form(None),
    primary_text: str = Form(None),
    headline: str = Form(None),
    web_link: str = Form(None),
    cta_type: str = Form(None),
    acknowledge_page_change: bool = Form(False)
):
    """Upload a single file and create an ad"""
    account_id = get_session_data(request, "account_id")
    page_id = get_session_data(request, "page_id")
    tokens = await resolve_upload_tokens_for_account(request, account_id, page_id)
    access_token = tokens.access_token
    page_access_token = tokens.page_access_token

    # Debug logging for upload issues
    logger.info(f"Upload attempt - account_id: {account_id}, page_id: {page_id}, has_access_token: {bool(access_token)}, has_page_token: {page_access_token != access_token}, token_source: {tokens.source}")
    logger.info(f"Upload file: {file.filename}, template_ad_id: {template_ad_id}, ad_set_id: {ad_set_id}")

    if not access_token:
        logger.error("Upload failed: Not authenticated")
        raise HTTPException(status_code=401, detail="Not authenticated")
    require_workspace_access(request, capability="write")

    if not account_id or not page_id:
        logger.error(f"Upload failed: Missing account_id ({account_id}) or page_id ({page_id})")
        raise HTTPException(status_code=400, detail="Please select an ad account and page first")

    # Clean account_id (remove 'act_' prefix if present)
    clean_account_id = account_id.replace("act_", "")

    # Determine file type
    filename = file.filename or "upload"
    extension = filename.lower().split(".")[-1] if "." in filename else ""
    content_type = file.content_type or ""

    image_extensions = {"jpg", "jpeg", "png", "gif", "webp"}
    video_extensions = {"mp4", "mov", "avi", "mkv", "webm"}
    image_mimetypes = {"image/jpeg", "image/png", "image/gif", "image/webp"}
    video_mimetypes = {"video/mp4", "video/quicktime", "video/x-msvideo", "video/webm", "video/x-matroska"}

    logger.info(f"File extension: '{extension}', content_type: '{content_type}'")

    # Determine asset type from extension first, then fall back to content type
    if extension in image_extensions:
        asset_type = "image"
    elif extension in video_extensions:
        asset_type = "video"
    elif content_type in image_mimetypes:
        asset_type = "image"
        # Add extension to filename if missing
        if not extension or extension == filename.lower():
            ext_map = {"image/jpeg": "jpg", "image/png": "png", "image/gif": "gif", "image/webp": "webp"}
            extension = ext_map.get(content_type, "jpg")
            filename = f"{filename}.{extension}"
            logger.info(f"Added extension from content type: {filename}")
    elif content_type in video_mimetypes:
        asset_type = "video"
        # Add extension to filename if missing
        if not extension or extension == filename.lower():
            ext_map = {"video/mp4": "mp4", "video/quicktime": "mov", "video/x-msvideo": "avi", "video/webm": "webm", "video/x-matroska": "mkv"}
            extension = ext_map.get(content_type, "mp4")
            filename = f"{filename}.{extension}"
            logger.info(f"Added extension from content type: {filename}")
    else:
        logger.error(f"Unsupported file type: extension='{extension}', content_type='{content_type}'")
        raise HTTPException(status_code=400, detail=f"Unsupported file type: {extension or content_type}")

    # Use filename as ad name if not provided
    if not ad_name:
        ad_name = filename.rsplit(".", 1)[0] if "." in filename else filename

    launch_history_context = _launch_history_context(
        request=request,
        account_id=clean_account_id,
        page_id=page_id,
        ad_set_id=ad_set_id,
        template_ad_id=template_ad_id,
        mode="single",
        ad_name=ad_name,
        primary_text=primary_text,
        headline=headline,
        web_link=web_link,
        cta_type=cta_type,
        filename=filename,
        media_type=asset_type,
        mime_type=content_type,
    )
    launch_history_id = str(uuid.uuid4())

    # Phase 1 safeguards (before try block so HTTPException flows through cleanly)
    validate_ad_copy_single(primary_text, headline)
    await validate_account_for_upload(access_token, clean_account_id)
    # Page-account compatibility: prevents publishing under the wrong client's page
    await validate_page_for_account(access_token, clean_account_id, page_id)
    # Target ad set readiness: catches ended/archived/deleted or wrong-account
    # ad sets before any asset upload write.
    await validate_target_adset_for_upload(access_token, clean_account_id, ad_set_id)
    # Template-page consistency: if the template was for a different page than the
    # one the user has selected, require explicit acknowledgement (the frontend
    # 'Change Anyway' modal sets the flag).
    if template_ad_id:
        fb_for_template_check = FacebookService(access_token, page_access_token)
        template_actor = await fb_for_template_check.get_template_actor_id(template_ad_id)
        validate_template_page_match(template_actor, page_id, acknowledge_page_change)
    # iOS 14+ AEM/SKAN check: prevents the same upload-then-fail cascade as the
    # dynamic-creative mismatch (error 3955011 instead of 1885998).
    await validate_adset_campaign_attribution(access_token, ad_set_id)

    try:
        # Read file data before any Facebook upload or ad-creation write.
        max_upload_mb = _int_env("MAX_UPLOAD_FILE_MB", 500)
        file_data = await _read_upload_file_limited(file, max_upload_mb * 1024 * 1024)

        # Initialize Facebook service
        fb = FacebookService(access_token, page_access_token)

        # Upload asset
        logger.info(f"Uploading {asset_type}: {filename}")

        thumbnail_url = None
        if asset_type == "image":
            asset_id = await fb.upload_image_from_file(file_data, filename, clean_account_id)
        else:
            # Video upload returns dict with id and thumbnail_url
            video_result = await fb.upload_video_from_file(file_data, filename, clean_account_id)
            if video_result:
                asset_id = video_result.get("id")
                thumbnail_url = video_result.get("thumbnail_url")
            else:
                asset_id = None

        if not asset_id:
            response_content = {"success": False, "error": "Failed to upload asset to Facebook"}
            _record_single_launch_history(
                request,
                launch_history_id,
                launch_history_context,
                response_content,
            )
            return JSONResponse(
                status_code=400,
                content=response_content
            )

        logger.info(f"Asset uploaded: {asset_id}")

        # For videos, wait for full processing before creating ad
        if asset_type == "video":
            logger.info(f"Waiting for video {asset_id} to be fully processed...")
            video_ready, reason = await fb.wait_for_video_ready(asset_id)
            if not video_ready:
                if reason == "error":
                    warning = (
                        "Meta rejected this video during processing (codec, audio, or "
                        "format issue). Re-encode the source file (H.264 + AAC in MP4 "
                        "is safest) and retry."
                    )
                else:
                    warning = (
                        "Video uploaded but processing timed out. Please try creating "
                        "the ad manually later."
                    )
                response_content = {
                    "success": True,
                    "asset_id": asset_id,
                    "ad_id": None,
                    "warning": warning,
                }
                _record_single_launch_history(
                    request,
                    launch_history_id,
                    launch_history_context,
                    response_content,
                )
                return JSONResponse(
                    status_code=200,
                    content=response_content
                )

            # Re-fetch thumbnail after video is ready (initial fetch during upload
            # often fails because thumbnails aren't generated until processing completes)
            if not thumbnail_url:
                logger.info(f"Thumbnail missing after upload, re-fetching now that video {asset_id} is ready...")
                thumbnail_url = await fb.get_video_thumbnail(asset_id)
                if not thumbnail_url:
                    logger.warning(f"Still no thumbnail for video {asset_id} after processing complete")

        # Get template ad data and ad set info in parallel
        template, adset_info = await asyncio.gather(
            fb.get_template_ad_data(template_ad_id),
            fb.get_adset_promoted_object(ad_set_id)
        )

        if not template:
            response_content = {
                "success": True,
                "asset_id": asset_id,
                "ad_id": None,
                "warning": "Asset uploaded but could not fetch template. Ad not created."
            }
            _record_single_launch_history(
                request,
                launch_history_id,
                launch_history_context,
                response_content,
            )
            return JSONResponse(
                status_code=200,
                content=response_content
            )

        # Create ad with optional custom ad copy
        ad_copy = {
            "primary_text": primary_text,
            "headline": headline,
            "web_link": web_link,
            "cta_type": cta_type
        }

        ad_id, ad_error = await fb.create_ad(
            template, asset_id, asset_type,
            ad_set_id, ad_name, clean_account_id, page_id,
            adset_info, ad_copy, thumbnail_url
        )

        if ad_id:
            logger.info(f"Ad created: {ad_id}")
            response_content = {
                "success": True,
                "asset_id": asset_id,
                "ad_id": ad_id,
                "ad_name": ad_name
            }
            _record_single_launch_history(
                request,
                launch_history_id,
                launch_history_context,
                response_content,
            )
            return response_content
        else:
            response_content = {
                "success": False,
                "asset_id": asset_id,
                "ad_id": None,
                "error": ad_error or "Asset uploaded but ad creation failed. Check server logs for details."
            }
            _record_single_launch_history(
                request,
                launch_history_id,
                launch_history_context,
                response_content,
            )
            return response_content

    except HTTPException:
        raise  # Don't wrap intentional HTTPExceptions
    except Exception as e:
        logger.error(f"Upload error: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# ============ Batch Upload Endpoint (for Dynamic Ads) ============

@app.post("/api/upload/batch")
async def upload_batch(
    request: Request,
    files: List[UploadFile] = File(...),
    ad_set_id: str = Form(...),
    ad_name: str = Form(None),
    headlines: str = Form("[]"),  # JSON array of headlines (optional, defaults to empty)
    primary_texts: str = Form("[]"),  # JSON array of primary texts (optional, defaults to empty)
    web_link: str = Form(""),  # Optional, falls back to template
    cta_type: str = Form("LEARN_MORE"),
    create_dynamic_ad: bool = Form(False),
    template_ad_id: str = Form(None),  # Template ad ID for fallback values
    acknowledge_page_change: bool = Form(False)
):
    """
    Upload multiple files and create either:
    - One Dynamic Ad (if create_dynamic_ad=True): All assets combined with text variations
    - Multiple Individual Ads (if create_dynamic_ad=False): One ad per file

    If headlines, primary_texts, or web_link are empty/not provided, values from the
    template_ad will be used as fallback.
    """
    import json as json_lib

    batch_start = time.time()
    account_id = get_session_data(request, "account_id")
    page_id = get_session_data(request, "page_id")
    tokens = await resolve_upload_tokens_for_account(request, account_id, page_id)
    access_token = tokens.access_token
    page_access_token = tokens.page_access_token

    if not access_token:
        logger.warning("BATCH_REJECT: Not authenticated")
        raise HTTPException(status_code=401, detail="Not authenticated")
    require_workspace_access(request, capability="write")

    if not account_id or not page_id:
        logger.warning(f"BATCH_REJECT: Missing account_id ({account_id}) or page_id ({page_id})")
        raise HTTPException(status_code=400, detail="Please select an ad account and page first")

    # Parse JSON arrays
    try:
        headlines_list = json_lib.loads(headlines) if headlines else []
        primary_texts_list = json_lib.loads(primary_texts) if primary_texts else []
    except json_lib.JSONDecodeError as e:
        logger.warning(f"BATCH_REJECT: Invalid JSON in headlines/primary_texts: {e}")
        raise HTTPException(status_code=400, detail="Invalid JSON format for headlines or primary_texts")

    # Length validation runs BEFORE template fallback (avoid wasting a Meta fetch on too-long copy)
    validate_ad_copy_batch_lengths(headlines_list, primary_texts_list)

    clean_account_id = account_id.replace("act_", "")
    fb = FacebookService(access_token, page_access_token)

    # Fetch template once when present: gives us copy fallback values, actor_id for the
    # page-consistency check, AND url_tags (UTMs) to propagate to dynamic / placement-
    # customized creatives. One call replaces what used to be two (full + actor_id-only).
    template_url_tags = None
    template_actor_id = None
    primary_texts_from_template = False
    if template_ad_id:
        logger.info(f"Fetching template ad {template_ad_id}")
        template_data = await fb.get_template_ad_data(template_ad_id)

        if template_data:
            creative = template_data.get("creative", {})
            object_story_spec = creative.get("object_story_spec", {})
            link_data = object_story_spec.get("link_data", {})
            video_data = object_story_spec.get("video_data", {})

            template_url_tags = creative.get("url_tags")
            template_actor_id = creative.get("actor_id")

            template_headline = (
                link_data.get("name") or
                video_data.get("title") or
                creative.get("title") or
                ""
            )
            template_primary_texts = extract_template_primary_texts(creative)
            template_link = (
                link_data.get("link") or
                video_data.get("link") or
                ""
            )

            if not headlines_list and template_headline:
                headlines_list = [template_headline]
                logger.info(f"Using template headline: {template_headline[:50]}...")

            if not primary_texts_list and template_primary_texts:
                primary_texts_list = template_primary_texts
                primary_texts_from_template = True
                logger.info("Using %s template primary-text options", len(primary_texts_list))

            if not web_link and template_link:
                web_link = template_link
                logger.info(f"Using template link: {web_link}")

            if template_url_tags:
                logger.info(f"Captured template url_tags for propagation: {template_url_tags}")

    # Required-field validation runs AFTER template fallback (so template-only uploads pass)
    validate_ad_copy_batch_required(headlines_list, primary_texts_list, web_link, template_ad_id)

    # Account pre-flight before we create a job and start uploading
    await validate_account_for_upload(access_token, clean_account_id)
    # Page-account compatibility: prevents publishing under the wrong client's page
    await validate_page_for_account(access_token, clean_account_id, page_id)
    # Target ad set readiness: catches ended/archived/deleted or wrong-account
    # ad sets before the batch job is created and before any asset upload write.
    await validate_target_adset_for_upload(access_token, clean_account_id, ad_set_id)
    # Template-page consistency: 'Change Anyway' must have been confirmed if mismatch.
    # We use actor_id captured from the full template fetch above; if that fetch failed,
    # fall back to the lightweight call so the safety check still runs.
    if template_ad_id:
        if template_actor_id is None:
            template_actor_id = await fb.get_template_actor_id(template_ad_id)
        validate_template_page_match(template_actor_id, page_id, acknowledge_page_change)
    # Dynamic-Creative ad set check: fail fast before uploading N videos into an
    # ad set that Meta will then reject with subcode 1885998.
    await validate_adset_for_dynamic_creative(
        access_token, ad_set_id, create_dynamic_ad, len(files)
    )
    # iOS 14+ AEM/SKAN check: same upload-then-fail cascade shape as the
    # dynamic-creative mismatch (error 3955011 instead of 1885998).
    await validate_adset_campaign_attribution(access_token, ad_set_id)

    # Validate limits
    if len(headlines_list) > 5:
        logger.warning(f"BATCH_REJECT: Too many headlines (got {len(headlines_list)}, max 5)")
        raise HTTPException(status_code=400, detail="Maximum 5 headlines allowed")
    if len(primary_texts_list) > 5 and (
        not primary_texts_from_template or (create_dynamic_ad and len(files) > 1)
    ):
        logger.warning(f"BATCH_REJECT: Too many primary_texts (got {len(primary_texts_list)}, max 5)")
        if primary_texts_from_template:
            raise HTTPException(status_code=400, detail=(
                f"Meta returned {len(primary_texts_list)} primary-text options for this template. "
                "Dynamic Ad mode accepts at most 5. Enter up to 5 explicit texts, "
                "or upload individual ads to preserve the full template pool."
            ))
        raise HTTPException(status_code=400, detail="Maximum 5 primary texts allowed")

    # Enforce upload limits before reading any bytes into memory. Without these an
    # authenticated user can exhaust server memory/disk with one oversized request.
    # Both are env-overridable for larger accounts; a malformed override falls back
    # to the default (via module-level _int_env) rather than 500-ing every upload.
    max_batch_files = _int_env("MAX_BATCH_FILES", 50)
    max_upload_mb = _int_env("MAX_UPLOAD_FILE_MB", 500)
    if len(files) > max_batch_files:
        logger.warning(f"BATCH_REJECT: Too many files (got {len(files)}, max {max_batch_files})")
        raise HTTPException(
            status_code=400,
            detail=f"Too many files ({len(files)}). Maximum {max_batch_files} per batch.",
        )
    max_upload_bytes = max_upload_mb * 1024 * 1024
    max_batch_total_mb = _int_env("MAX_BATCH_TOTAL_MB", 2048)  # 2 GB aggregate
    max_batch_total_bytes = max_batch_total_mb * 1024 * 1024
    declared_total = 0
    for f in files:
        size = getattr(f, "size", None)
        if size is not None:
            if size > max_upload_bytes:
                fname = getattr(f, "filename", None) or "upload"
                logger.warning(f"BATCH_REJECT: '{fname}' exceeds {max_upload_mb} MB (size={size})")
                raise HTTPException(
                    status_code=413,
                    detail=f"File '{fname}' exceeds the {max_upload_mb} MB per-file limit.",
                )
            declared_total += size
    # Aggregate cap: bounds the summed declared size so many files just under the
    # per-file limit cannot combine into an oversized batch. Files without a
    # declared Content-Length are still bounded by the file-count cap above.
    if declared_total > max_batch_total_bytes:
        logger.warning(f"BATCH_REJECT: total {declared_total} bytes exceeds {max_batch_total_mb} MB")
        raise HTTPException(
            status_code=400,
            detail=f"Batch total exceeds the {max_batch_total_mb} MB limit.",
        )

    launch_history_context = _launch_history_context(
        request=request,
        account_id=clean_account_id,
        page_id=page_id,
        ad_set_id=ad_set_id,
        template_ad_id=template_ad_id,
        mode="dynamic" if create_dynamic_ad else "batch",
        ad_name=ad_name,
        primary_text=primary_texts_list[0] if primary_texts_list else None,
        headline=headlines_list[0] if headlines_list else None,
        web_link=web_link,
        cta_type=cta_type,
        url_tags=template_url_tags,
    )

    # Create a job to track progress. Evict stale jobs first so the in-memory
    # store is bounded over the process lifetime.
    _evict_stale_jobs()
    job_id = str(uuid.uuid4())
    jobs[job_id] = {
        "id": job_id,
        "workspace_id": _workspace_id(request),
        "status": "processing",
        "total": len(files),
        "completed": 0,
        "assets": [],
        "errors": [],
        "ad_id": None,
        "create_dynamic_ad": create_dynamic_ad,
        "created_at": time.time(),
    }

    logger.info(f"Batch upload started: job_id={job_id}, files={len(files)}, dynamic={create_dynamic_ad}")

    try:
        # Upload all assets concurrently (bounded) so multi-minute video-processing
        # waits overlap instead of summing. asyncio.gather preserves submission
        # order, and results are applied in original file order below, so placement
        # grouping and dynamic-asset selection stay deterministic. The semaphore
        # bounds how many files are READ + UPLOADED at once (peak memory); the idle
        # video-ready poll runs OUTSIDE it so slow videos do not block new uploads.
        # Default 3 keeps Meta upload rate-limit pressure modest.
        max_concurrent = _int_env("MAX_CONCURRENT_UPLOADS", 3)
        upload_semaphore = asyncio.Semaphore(max_concurrent)
        read_bytes_total = 0  # actual bytes read; enforces caps even when size is unknown

        async def _process_upload_file(file):
            """Upload one file. Returns ("asset", <dict>) or ("error", <message>)."""
            nonlocal read_bytes_total
            filename = file.filename or "upload"
            extension = filename.lower().split(".")[-1] if "." in filename else ""

            image_extensions = {"jpg", "jpeg", "png", "gif", "webp"}
            video_extensions = {"mp4", "mov", "avi", "mkv", "webm"}
            if extension in image_extensions:
                asset_type = "image"
            elif extension in video_extensions:
                asset_type = "video"
            else:
                return ("error", f"Unsupported file type: {filename}")

            try:
                # Read + upload under the semaphore (bounds concurrent memory use).
                async with upload_semaphore:
                    file_data = await _read_upload_file_limited(file, max_upload_bytes)
                    # Enforce the byte caps on the ACTUAL read size, not just the
                    # declared Content-Length — closes the size=None bypass. No await
                    # between the increment and the check, so the running total is
                    # consistent under asyncio's single-threaded scheduling.
                    read_bytes_total += len(file_data)
                    if read_bytes_total > max_batch_total_bytes:
                        return ("error", f"Batch total exceeds the {max_batch_total_mb} MB limit.")

                    if asset_type == "image":
                        asset_id = await fb.upload_image_from_file(file_data, filename, clean_account_id)
                        if asset_id:
                            return ("asset", {"id": asset_id, "type": "image", "filename": filename})
                        return ("error", f"Upload failed for '{filename}': Meta did not return an image asset id.")

                    video_result = await fb.upload_video_from_file(file_data, filename, clean_account_id)
                # Semaphore released: the bytes are uploaded and the video-ready poll
                # below only idle-waits, so it must not hold an upload slot.
                del file_data
                if not video_result:
                    return ("error", f"Upload failed for '{filename}': Meta did not return a video id.")
                asset_id = video_result.get("id")
                thumbnail_url = video_result.get("thumbnail_url")
                logger.info(f"Waiting for video {asset_id} to be ready...")
                video_ready, reason = await fb.wait_for_video_ready(asset_id)
                if video_ready:
                    if not thumbnail_url:
                        logger.info(f"Thumbnail missing, re-fetching for video {asset_id}...")
                        thumbnail_url = await fb.get_video_thumbnail(asset_id)
                    return ("asset", {
                        "id": asset_id,
                        "type": "video",
                        "filename": filename,
                        "thumbnail_url": thumbnail_url,
                    })
                if reason == "error":
                    return ("error", (
                        f"Meta rejected '{filename}' during processing (codec, "
                        f"audio, or format issue). Re-encode the source file "
                        f"(H.264 + AAC in MP4 is safest) and retry."
                    ))
                return ("error", (
                    f"Video processing timeout: {filename}. Meta is still "
                    f"processing this file; retry in a few minutes."
                ))
            except Exception as e:
                logger.error(f"Failed to upload {filename}: {e}")
                if isinstance(e, HTTPException) and e.status_code == 413:
                    return ("error", e.detail)
                return ("error", f"Upload failed: {filename} - {str(e)}")

        # return_exceptions=True so an unexpected raise in one file's task becomes an
        # error result instead of aborting the whole batch; order is preserved so
        # results apply in original file order.
        raw_results = await asyncio.gather(
            *[_process_upload_file(f) for f in files], return_exceptions=True
        )
        upload_results = []
        for f, res in zip(files, raw_results):
            if isinstance(res, Exception):
                logger.error(f"Unexpected upload task error for {getattr(f, 'filename', 'upload')}: {res}")
                upload_results.append(("error", f"Upload failed: {getattr(f, 'filename', None) or 'upload'} - {res}"))
            else:
                upload_results.append(res)
        for kind, payload in upload_results:
            if kind == "asset":
                jobs[job_id]["assets"].append(payload)
                jobs[job_id]["completed"] += 1
                logger.info(f"Asset uploaded: {payload['filename']} ({jobs[job_id]['completed']}/{jobs[job_id]['total']})")
            else:
                jobs[job_id]["errors"].append(payload)

        # Check if we have any assets
        if not jobs[job_id]["assets"]:
            jobs[job_id]["status"] = "failed"
            jobs[job_id]["error"] = "No assets were successfully uploaded"
            _record_batch_launch_history(request, jobs[job_id], launch_history_context)
            return jobs[job_id]

        # ============ Placement Customization Check ============
        # Check if any assets have placement suffixes (e.g., _916, _reel, _feed)
        # If so, group them and create placement-customized ads
        placement_groups, standalone_assets = group_assets_for_placement_customization(
            jobs[job_id]["assets"]
        )

        created_ads = []
        placement_ads_created = []

        # Handle placement-customized groups first
        if placement_groups:
            logger.info(f"Found {len(placement_groups)} placement-customizable groups")
            jobs[job_id]["placement_groups"] = len(placement_groups)

            for group_idx, group in enumerate(placement_groups):
                group_name = group["base_name"]
                group_assets = group["assets"]
                assets_with_placement = [a for a in group_assets if a.get("placement_info")]

                logger.info(f"Creating placement-customized ad for '{group_name}' with {len(assets_with_placement)} placement variants")

                # Log details about mixed media if present
                video_count = sum(1 for a in assets_with_placement if a["type"] == "video")
                image_count = sum(1 for a in assets_with_placement if a["type"] == "image")
                if video_count > 0 and image_count > 0:
                    logger.info(f"  Mixed media group: {video_count} videos, {image_count} images")

                result = await fb.create_placement_customized_ad(
                    grouped_assets=group,
                    ad_set_id=ad_set_id,
                    ad_name=ad_name or group_name,
                    account_id=clean_account_id,
                    page_id=page_id,
                    primary_text=primary_texts_list[0] if primary_texts_list else "",
                    primary_texts=primary_texts_list,
                    headline=headlines_list[0] if headlines_list else "",
                    link_url=web_link,
                    cta_type=cta_type,
                    url_tags=template_url_tags,
                )

                if result.get("id"):
                    placement_ads_created.append({
                        "ad_id": result["id"],
                        "type": "placement_customized",
                        "base_name": group_name,
                        "asset_count": len(assets_with_placement),
                        "placements": [a.get("placement_info", {}).get("aspect", "unknown") for a in assets_with_placement]
                    })
                    logger.info(f"Placement-customized ad created: {result['id']} for '{group_name}'")
                else:
                    error_msg = result.get("error", "Unknown error")
                    jobs[job_id]["errors"].append(
                        f"Failed to create placement ad for '{group_name}': {error_msg}"
                    )
                    logger.error(f"Failed to create placement ad for '{group_name}': {error_msg}")

                await _throttle_between_creates(is_last=(group_idx == len(placement_groups) - 1))

        # Handle standalone assets (no placement suffix or single assets)
        if standalone_assets:
            logger.info(f"Processing {len(standalone_assets)} standalone assets")

            if create_dynamic_ad and len(standalone_assets) > 1:
                # Dynamic Ad mode for standalone assets
                MAX_DYNAMIC_ASSETS = 10
                if len(standalone_assets) > MAX_DYNAMIC_ASSETS:
                    assets_to_use = standalone_assets[:MAX_DYNAMIC_ASSETS]
                    skipped = standalone_assets[MAX_DYNAMIC_ASSETS:]
                    jobs[job_id]["skipped_assets"] = [a["filename"] for a in skipped]
                    logger.info(f"Dynamic ad: using first {MAX_DYNAMIC_ASSETS}, skipping {len(skipped)}")
                else:
                    assets_to_use = standalone_assets

                dynamic_ad_name = ad_name or f"Dynamic Ad - {len(assets_to_use)} assets"

                result = await fb.create_dynamic_ad(
                    assets=assets_to_use,
                    ad_set_id=ad_set_id,
                    ad_name=dynamic_ad_name,
                    account_id=clean_account_id,
                    page_id=page_id,
                    titles=headlines_list,
                    bodies=primary_texts_list,
                    link_url=web_link,
                    cta_type=cta_type,
                    url_tags=template_url_tags,
                )

                if result and result.get("id"):
                    jobs[job_id]["ad_id"] = result["id"]
                    num_assets = len(assets_to_use)
                    num_headlines = len(headlines_list) or 1
                    num_texts = len(primary_texts_list) or 1
                    jobs[job_id]["combinations"] = num_assets * num_headlines * num_texts
                    jobs[job_id]["assets_used"] = num_assets
                    created_ads.append({
                        "ad_id": result["id"],
                        "type": "dynamic",
                        "asset_count": num_assets
                    })
                    logger.info(f"Dynamic ad created: {result['id']}")
                else:
                    error_msg = result.get("error") if result else "Failed to create dynamic ad"
                    jobs[job_id]["errors"].append(f"Dynamic ad creation failed: {error_msg}")

            else:
                # Individual ads for each standalone asset
                headline = headlines_list[0] if headlines_list else ""
                primary_text = primary_texts_list[0] if primary_texts_list else ""

                for asset_idx, asset in enumerate(standalone_assets):
                    individual_ad_name = ad_name or asset["filename"].rsplit(".", 1)[0]
                    # Synthetic template: copy fields are already in ad_copy, but we
                    # still want url_tags from the real template to flow through.
                    synthetic_creative = {}
                    if template_url_tags:
                        synthetic_creative["url_tags"] = template_url_tags
                    template = {"creative": synthetic_creative}

                    ad_copy = {
                        "primary_text": primary_text,
                        "primary_texts": primary_texts_list,
                        "headline": headline,
                        "web_link": web_link,
                        "cta_type": cta_type
                    }

                    ad_id, ad_error = await fb.create_ad(
                        template_ad=template,
                        asset_id=asset["id"],
                        asset_type=asset["type"],
                        ad_set_id=ad_set_id,
                        ad_name=individual_ad_name,
                        account_id=clean_account_id,
                        page_id=page_id,
                        adset_info={},
                        ad_copy=ad_copy,
                        thumbnail_url=asset.get("thumbnail_url")
                    )

                    if ad_id:
                        created_ads.append({
                            "ad_id": ad_id,
                            "type": "individual",
                            "asset": asset["filename"]
                        })
                    else:
                        msg = ad_error or "ad creation failed"
                        jobs[job_id]["errors"].append(f"{asset['filename']}: {msg}")

                    await _throttle_between_creates(is_last=(asset_idx == len(standalone_assets) - 1))

        # Combine results
        all_created_ads = placement_ads_created + created_ads
        jobs[job_id]["created_ads"] = all_created_ads
        jobs[job_id]["placement_ads"] = placement_ads_created

        # Determine final status
        if all_created_ads:
            jobs[job_id]["status"] = "completed"
            logger.info(f"Batch upload completed: {len(placement_ads_created)} placement ads, {len(created_ads)} other ads")
        elif jobs[job_id]["errors"]:
            jobs[job_id]["status"] = "failed"
            jobs[job_id]["error"] = "; ".join(jobs[job_id]["errors"][:3])  # First 3 errors
        else:
            jobs[job_id]["status"] = "failed"
            jobs[job_id]["error"] = "No ads were created"

        # Per-batch volume summary for observability (catch anomalies before Meta does)
        duration = time.time() - batch_start
        n_ok = len(all_created_ads)
        n_fail = len(jobs[job_id].get("errors", []))
        avg = duration / max(n_ok, 1)
        daily_count = _bump_daily_count(clean_account_id, n_ok)
        logger.info(
            f"BATCH_DONE account={clean_account_id} ads_created={n_ok} failed={n_fail} "
            f"duration_s={duration:.1f} avg_per_ad={avg:.1f} daily_count={daily_count}"
        )

        jobs[job_id]["daily_count"] = daily_count
        warning = _volume_warning(daily_count)
        if warning:
            jobs[job_id]["volume_warning"] = warning

        _record_batch_launch_history(request, jobs[job_id], launch_history_context)
        return jobs[job_id]

    except HTTPException:
        raise  # Don't wrap intentional HTTPExceptions
    except Exception as e:
        logger.error(f"Batch upload error: {e}")
        jobs[job_id]["status"] = "failed"
        jobs[job_id]["error"] = str(e)
        _record_batch_launch_history(request, jobs[job_id], launch_history_context)
        return jobs[job_id]


# ============ Job Status (for batch uploads) ============

@app.get("/api/jobs/{job_id}")
async def get_job_status(job_id: str, request: Request):
    """Get job status"""
    # Require an authenticated, workspace-scoped session. Without this guard the
    # archived fallback below returns another tenant's launch metadata to anyone
    # who guesses a launch UUID (the launch-history routes already gate on this).
    access = require_workspace_access(request, capability="product_read")
    job = jobs.get(job_id)
    if not job:
        archived_job = _archived_job_status(request, job_id)
        if archived_job is not None:
            return archived_job
        raise HTTPException(status_code=404, detail="Job not found")
    if job.get("workspace_id") != access["workspace_id"]:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


def _archived_job_status(request: Request, job_id: str):
    repository = _launch_history_repository(request)
    if repository is None:
        return None
    service = LaunchHistoryService(repository)
    launch_response = service.get_launch(job_id)
    if launch_response is None:
        return None
    launch = launch_response["launch"]
    # Enforce workspace ownership before returning a restored launch — mirrors
    # require_launch_workspace_access in routes/launch_history.py. Cross-workspace
    # access raises 404 (not found), never leaks another tenant's data.
    require_launch_workspace_access(request, launch)
    items_response = service.list_launch_items(job_id) or {"items": []}
    counts = launch.get("counts") or {}
    return {
        "id": job_id,
        "status": _job_status_from_launch_status(launch.get("status")),
        "total": counts.get("total", 0),
        "completed": counts.get("succeeded", 0),
        "errors": [
            item.get("error_message")
            for item in items_response.get("items", [])
            if item.get("error_message")
        ],
        "created_ads": [
            {
                "ad_id": item.get("meta_ad_id"),
                "type": item.get("planned", {}).get("row_kind") or "ad",
                "asset": item.get("planned", {}).get("source", {}).get("filename"),
            }
            for item in items_response.get("items", [])
            if item.get("meta_ad_id")
        ],
        "launch_history_restored": True,
    }


def _job_status_from_launch_status(status: str) -> str:
    if status == "succeeded":
        return "completed"
    if status in {"failed", "partial_success", "skipped"}:
        return status
    return "processing"


# ============ Serve Frontend ============

def _apply_branding(html: str) -> str:
    """Fill the template's organization placeholders from the organization configuration."""
    name = organization.organization_name()
    email = organization.support_email()
    support = (
        f'Need help? <a class="text-blue-700 hover:underline" href="mailto:{email}">{email}</a>'
        if email
        else "Need help? Contact your Atlas administrator."
    )
    return (
        html.replace("{{ATLAS_BRAND}}", organization.brand())
        .replace("{{ATLAS_THROUGH_ORGANIZATION}}", f" through {name}" if name else "")
        .replace("{{ATLAS_SUPPORT_LINE}}", support)
        .replace("{{ATLAS_META_APP_REVIEWED}}", "Meta app reviewed • " if organization.lookup("metaAppReviewed") is True else "")
    )


def get_frontend_html(initial_view: str = "loading"):
    """Get the frontend HTML content"""
    template_path = os.path.join(os.path.dirname(__file__), "templates", "index.html")
    if os.path.exists(template_path):
        with open(template_path, "r") as f:
            # Edition markers are build-time comments for the open-source export; never serve them.
            html = "".join(line for line in f if "PRIVATE-EDITION-" not in line)
        html = _apply_branding(html)
        if initial_view == "login":
            html = html.replace(
                'id="loading-section" class="py-8"',
                'id="loading-section" class="py-8 hidden"',
                1,
            )
            html = html.replace(
                'id="login-section" class="hidden"',
                'id="login-section"',
                1,
            )
        return html
    return None

@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    """Serve the login page - redirect to / if already authenticated"""
    # Check if already authenticated with Meta
    if get_session_data(request, "access_token"):
        return RedirectResponse(url="/", status_code=302)

    html = get_frontend_html(initial_view="login")
    if html:
        return public_shell_response(html, request.headers)
    return HTMLResponse(content="<h1>Login page not found</h1>")


@app.get("/claim", response_class=HTMLResponse)
async def owner_claim_page(request: Request):
    """Serve the non-consuming owner-claim handoff.

    The bearer lives in the URL fragment, which browsers do not send in HTTP
    requests or Referer headers. Only an explicit same-origin button click POSTs
    it to the purpose-bound claim endpoint.
    """
    if not get_session_id(request):
        init_session(request)
    csrf_token = csrf_token_for_response(request)
    nonce = secrets.token_urlsafe(18)
    content = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Join Atlas</title><link rel="icon" type="image/svg+xml" href="/static/favicon.svg?v=biceps"></head><body>
<main><h1>Join your Atlas workspace</h1>
<p id="claim-status">Review the invitation, then continue with Meta.</p>
<button id="claim-continue" type="button">Continue with Meta</button></main>
<script nonce="{nonce}">
(() => {{
  const token = new URLSearchParams(location.hash.slice(1)).get('token');
  history.replaceState(null, '', '/claim');
  const button = document.getElementById('claim-continue');
  const status = document.getElementById('claim-status');
  if (!token) {{ button.disabled = true; status.textContent = 'This invitation link is incomplete.'; return; }}
  button.addEventListener('click', async () => {{
    button.disabled = true;
    const response = await fetch('/api/meta/claim', {{
      method: 'POST', credentials: 'same-origin',
      headers: {{'content-type': 'application/json', 'x-csrf-token': '{csrf_token}'}},
      body: JSON.stringify({{claim_token: token}})
    }});
    const data = await response.json().catch(() => ({{}}));
    if (!response.ok) {{ status.textContent = data.detail || 'This invitation is unavailable.'; button.disabled = false; return; }}
    location.assign(data.next);
  }});
}})();
</script></body></html>"""
    return HTMLResponse(
        content=content,
        headers={
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": (
                "default-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
                f"script-src 'nonce-{nonce}'; connect-src 'self'; "
                "img-src 'self'; style-src 'none'; form-action 'self'"
            ),
            "X-Content-Type-Options": "nosniff",
        },
    )


def _support_contact() -> str:
    email = organization.support_email()
    return f"email {email}" if email else "contact the administrator of this Atlas deployment"


LEGAL_PAGES = {
    "privacy": {
        "title": "Privacy",
        "body": [
            "Atlas uses Meta and Google access only to operate the launch workflow you initiate.",
            "Atlas stores session, account, page, launch, and diagnostic metadata needed to prepare ads, create ads, and recover launch history.",
            "Access tokens are treated as sensitive credentials and encrypted at rest when encryption keys are configured.",
            "Atlas does not sell user data. Uploaded creative is used only for the selected launch workflow.",
            "Pre-auth sessions and invite claims expire automatically. Operational data is retained only for service delivery, security, and support.",
            f"To request access, correction, export, or deletion, {_support_contact()}.",
        ],
    },
    "security": {
        "title": "Security",
        "body": [
            "Atlas requires a production session secret and restricts production CORS origins.",
            "Meta OAuth state is verified before token exchange.",
            "Google Drive browsing and Meta launch operations are performed through server routes rather than exposing write operations as public unauthenticated endpoints.",
            "Launch history is stored without raw tokens, cookies, passwords, or uploaded file bytes.",
            "Workspace and role controls are scoped to the workspaces configured by the operator of this deployment.",
        ],
    },
}
FOOTER_LINKS = [("/privacy", "Privacy"), ("/security", "Security")]


@app.get("/privacy", response_class=HTMLResponse)
async def privacy_page():
    return _public_info_page("privacy")




@app.get("/security", response_class=HTMLResponse)
async def security_page():
    return _public_info_page("security")




@app.get("/api/workspace/status")
async def get_workspace_status(request: Request):
    """Return sanitized commercial workspace state for UI and smoke checks."""
    return workspace_status_payload(request)


def _public_info_page(page_name: str):
    page = LEGAL_PAGES.get(page_name)
    if page is None:
        raise HTTPException(status_code=404, detail="Page not found")
    body = "\n".join(f"<p>{paragraph}</p>" for paragraph in page["body"])
    links = [f'<a class="text-blue-700 hover:text-blue-900" href="{href}">{label}</a>' for href, label in FOOTER_LINKS]
    if organization.support_email():
        links.append(
            f'<a class="text-blue-700 hover:text-blue-900" href="mailto:{organization.support_email()}">Support</a>'
        )
    footer = "\n                        ".join(links)
    return HTMLResponse(
        content=f"""
        <!DOCTYPE html>
        <html lang="en">
            <head>
                <meta charset="UTF-8">
                <meta name="viewport" content="width=device-width, initial-scale=1.0">
                <title>Atlas {page['title']}</title>
                <link rel="icon" type="image/svg+xml" href="/static/favicon.svg?v=biceps">
                <link rel="stylesheet" href="/static/tailwind.css?v=3.4.17-1">
            </head>
            <body class="bg-gray-50 text-gray-900">
                <main class="mx-auto max-w-3xl px-6 py-12">
                    <a class="text-sm text-blue-700 hover:text-blue-900" href="/login">Atlas</a>
                    <h1 class="mt-6 text-3xl font-bold">{page['title']}</h1>
                    <div class="mt-6 space-y-4 text-gray-700 leading-7">{body}</div>
                    <div class="mt-10 flex flex-wrap gap-4 text-sm">
                        {footer}
                    </div>
                </main>
            </body>
        </html>
        """
    )

@app.get("/", response_class=HTMLResponse)
@app.get("/queue", response_class=HTMLResponse)
@app.get("/launches", response_class=HTMLResponse)
@app.get("/settings", response_class=HTMLResponse)
@app.get("/upload", response_class=HTMLResponse)
async def serve_frontend(request: Request):
    """Serve the main app - redirect to /login if not authenticated"""
    # Check if not authenticated with Meta
    if not get_session_data(request, "access_token"):
        return RedirectResponse(url="/login", status_code=302)

    html = get_frontend_html()
    if html:
        return public_shell_response(html, request.headers)
    return HTMLResponse(content="""
        <html>
            <body>
                <h1>Atlas</h1>
                <p>Template not found. Please create templates/index.html</p>
                <p><a href="/docs">API Documentation</a></p>
            </body>
        </html>
    """)


@app.middleware("http")
async def enforce_commercial_route_boundary(request: Request, call_next):
    """Apply the reviewed route principal map before endpoint code can run."""
    if request.method == "OPTIONS":
        return await call_next(request)
    policy = matching_route_policy(request.app.routes, request.scope)
    if policy is None:
        return await call_next(request)
    if policy.principal == "unclassified":
        return JSONResponse(
            status_code=503,
            content={"detail": "Route is unavailable until its access policy is reviewed."},
        )
    if (
        policy.csrf
        and is_production_env()
        and request.headers.get("x-atlas-client-version")
        != ATLAS_BROWSER_API_VERSION
    ):
        return JSONResponse(
            status_code=409,
            content={
                "detail": "Atlas was updated. Reload this page before trying again.",
                "code": "client_upgrade_required",
            },
            headers={"X-Atlas-Client-Upgrade": "required"},
        )
    if policy.capability is not None:
        try:
            # Firestore's Python client is synchronous. Resolve once outside
            # the event loop and cache the immutable context for the endpoint
            # guard, avoiding both event-loop blocking and duplicate reads.
            request.state.commercial_access_context = await run_in_threadpool(
                resolve_request_access, request
            )
            require_workspace_access(request, capability=policy.capability)
            if policy.csrf:
                require_csrf(request)
        except HTTPException as exc:
            return JSONResponse(
                status_code=exc.status_code,
                content={"detail": exc.detail},
                headers=exc.headers,
            )
    return await call_next(request)


# Starlette executes user middleware in list order, while add_middleware inserts
# each new entry at the front. Register these after the commercial boundary so
# SessionMiddleware decodes the signed cookie before authorization reads it.
app.add_middleware(
    SessionMiddleware,
    secret_key=_required_session_secret(),
    max_age=86400,  # 24 hours
    same_site="none" if is_production else "lax",
    https_only=is_production,
)

# Keep CORS outermost so even authorization failures receive the reviewed CORS
# headers; session decoding still precedes the commercial authorization boundary.
app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_cors_origins(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


if __name__ == "__main__":
    import uvicorn

    # SSL certificates for HTTPS (created with mkcert)
    ssl_certfile = os.path.join(os.path.dirname(__file__), "127.0.0.1+localhost.pem")
    ssl_keyfile = os.path.join(os.path.dirname(__file__), "127.0.0.1+localhost-key.pem")

    if os.path.exists(ssl_certfile) and os.path.exists(ssl_keyfile):
        print("🔒 Starting with HTTPS (SSL enabled)")
        uvicorn.run(app, host="0.0.0.0", port=5003, ssl_certfile=ssl_certfile, ssl_keyfile=ssl_keyfile)
    else:
        print("⚠️  SSL certificates not found, starting with HTTP")
        uvicorn.run(app, host="0.0.0.0", port=5003)
