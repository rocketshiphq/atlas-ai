"""
Facebook Service module for Atlas.

Contains the FacebookService class for interacting with the Facebook Marketing API.
"""
import asyncio
import httpx
import json
import logging
from datetime import datetime, timezone
from typing import Dict, List, Optional, Any, Tuple


def format_meta_error(error: Any) -> str:
    """Build a single-line, operator-friendly string from a Meta Graph API error.

    Surface Meta's `error_user_msg` when present (it's what Ads Manager shows
    end-users) and tack on the numeric code so the next person debugging can
    grep without re-pulling logs.
    """
    if not isinstance(error, dict):
        return f"Meta error: {error}"

    code = error.get("code")
    subcode = error.get("error_subcode")
    user_title = error.get("error_user_title") or ""
    user_msg = error.get("error_user_msg") or ""
    message = error.get("message") or ""

    # Account-level security checkpoint. The generic user_msg points the
    # operator at Ads Manager but is vague; emit explicit next steps.
    if code == 31 and subcode == 3858385:
        return (
            "Meta account checkpoint required. Open facebook.com/adsmanager "
            "in the FB account connected to Atlas, complete the "
            "'Please authenticate your account' prompt, then retry."
        )

    base = user_msg or user_title or message or "Unknown Meta error"
    bits = []
    if code is not None:
        bits.append(f"code {code}")
    if subcode is not None:
        bits.append(f"subcode {subcode}")
    suffix = f" ({', '.join(bits)})" if bits else ""
    return f"Meta: {base}{suffix}"

from config import FACEBOOK_API_VERSION

# Get logger
logger = logging.getLogger(__name__)


def extract_template_primary_text(creative: Dict[str, Any]) -> Optional[str]:
    """Read primary text from either a standard or asset-feed template creative."""
    story = creative.get("object_story_spec") or {}
    link_data = story.get("link_data") or {}
    video_data = story.get("video_data") or {}
    standard_text = link_data.get("message") or video_data.get("message") or creative.get("body")
    if standard_text:
        return standard_text
    bodies = (creative.get("asset_feed_spec") or {}).get("bodies") or []
    return next(
        (body.get("text") for body in bodies if isinstance(body, dict) and body.get("text")),
        None,
    )


def extract_template_primary_texts(creative: Dict[str, Any]) -> List[str]:
    """The body field is only one option when the template has a text pool."""
    bodies = (creative.get("asset_feed_spec") or {}).get("bodies") or []
    texts = list(dict.fromkeys(
        b["text"] for b in bodies
        if isinstance(b, dict) and isinstance(b.get("text"), str) and b["text"].strip()
    ))
    if len(texts) > 1:
        return texts
    single = extract_template_primary_text(creative)
    return [single] if single and single.strip() else []


def creative_copy_fields(creative: Dict[str, Any]) -> Dict[str, set]:
    """Comparable saved copy across standard and asset-feed creative shapes."""
    story = creative.get("object_story_spec") or {}
    link = story.get("link_data") or {}
    video = story.get("video_data") or {}
    feed = creative.get("asset_feed_spec") or {}
    cta = video.get("call_to_action") or link.get("call_to_action") or {}

    def values(items):
        return {str(value).replace("\r\n", "\n").strip() for value in items
                if value is not None and str(value).strip()}

    return {
        "primary text": values([link.get("message"), video.get("message"), creative.get("body")]
                               + [b.get("text") for b in feed.get("bodies", [])]),
        "headline": values([link.get("name"), video.get("title"), creative.get("title")]
                           + [t.get("text") for t in feed.get("titles", [])]),
        "destination URL": values([link.get("link"), (cta.get("value") or {}).get("link")]
                                  + [u.get("website_url") for u in feed.get("link_urls", [])]),
        "CTA": values([cta.get("type")] + feed.get("call_to_action_types", [])),
    }


class FacebookService:
    def __init__(self, access_token: str, page_access_token: str = None):
        self.access_token = access_token
        self.page_access_token = page_access_token or access_token
        self.base_url = f"https://graph.facebook.com/{FACEBOOK_API_VERSION}"

    async def upload_image_from_file(self, file_data: bytes, filename: str, account_id: str) -> Optional[str]:
        """Upload image file to Ad Account's image library (returns hash for ad creation)"""
        url = f"{self.base_url}/act_{account_id}/adimages"

        async with httpx.AsyncClient(timeout=60.0) as client:
            try:
                files = {"filename": (filename, file_data, "image/png")}
                data = {"access_token": self.access_token}

                response = await client.post(url, files=files, data=data)
                result = response.json()

                # Response format: {"images": {"filename": {"hash": "abc123", ...}}}
                if result.get("images"):
                    images = result["images"]
                    # Get the first image's hash
                    for key, img_data in images.items():
                        if img_data.get("hash"):
                            logger.info(f"Image uploaded with hash: {img_data['hash']}")
                            return img_data["hash"]

                logger.error(f"Image upload failed: {result}")
                return None

            except Exception as e:
                logger.error(f"Image upload error: {e}")
                return None

    async def upload_video_from_file(self, file_data: bytes, filename: str, account_id: str) -> Optional[Dict[str, str]]:
        """Upload video using Facebook's chunked upload protocol (start/transfer/finish).
        Returns dict with id and thumbnail_url, or None on failure."""
        url = f"https://graph-video.facebook.com/{FACEBOOK_API_VERSION}/act_{account_id}/advideos"
        file_size = len(file_data)

        async with httpx.AsyncClient(timeout=300.0) as client:
            try:
                # Phase 1: START - initialize upload session
                start_resp = await client.post(url, data={
                    "access_token": self.access_token,
                    "upload_phase": "start",
                    "file_size": str(file_size),
                })
                start_result = start_resp.json()

                if "upload_session_id" not in start_result:
                    logger.error(f"Chunked upload start failed: {start_result}")
                    return None

                session_id = start_result["upload_session_id"]
                video_id = start_result.get("video_id")
                start_offset = int(start_result["start_offset"])
                end_offset = int(start_result["end_offset"])
                logger.info(f"Chunked upload started: session={session_id}, video_id={video_id}, file_size={file_size}")

                # Phase 2: TRANSFER - send chunks until start_offset == end_offset
                chunk_num = 0
                max_retries = 3
                while start_offset != end_offset:
                    chunk = file_data[start_offset:end_offset]
                    chunk_num += 1
                    logger.info(f"Sending chunk {chunk_num}: bytes {start_offset}-{end_offset} ({len(chunk)} bytes)")

                    for retry in range(max_retries):
                        transfer_resp = await client.post(url, data={
                            "access_token": self.access_token,
                            "upload_phase": "transfer",
                            "upload_session_id": session_id,
                            "start_offset": str(start_offset),
                        }, files={
                            "video_file_chunk": (filename, chunk, "application/octet-stream"),
                        })
                        transfer_result = transfer_resp.json()

                        if "start_offset" in transfer_result:
                            break  # success

                        # Check if transient error - retry
                        error = transfer_result.get("error", {})
                        if error.get("is_transient") and retry < max_retries - 1:
                            logger.warning(f"Transient error on chunk {chunk_num}, retry {retry + 1}/{max_retries}: {error.get('message')}")
                            await asyncio.sleep(1)
                            continue

                        logger.error(f"Chunked upload transfer failed at chunk {chunk_num}: {transfer_result}")
                        return None

                    start_offset = int(transfer_result["start_offset"])
                    end_offset = int(transfer_result["end_offset"])

                logger.info(f"All {chunk_num} chunks transferred")

                # Phase 3: FINISH - finalize the upload
                finish_resp = await client.post(url, data={
                    "access_token": self.access_token,
                    "upload_phase": "finish",
                    "upload_session_id": session_id,
                    "title": filename,
                })
                finish_result = finish_resp.json()

                if not finish_result.get("success"):
                    logger.error(f"Chunked upload finish failed: {finish_result}")
                    return None

                logger.info(f"Chunked upload complete: video_id={video_id}")

                # Get video thumbnail
                thumbnail_url = await self.get_video_thumbnail(video_id)
                return {"id": video_id, "thumbnail_url": thumbnail_url}

            except Exception as e:
                logger.error(f"Video upload error: {e}")
                return None

    async def get_video_thumbnail(self, video_id: str) -> Optional[str]:
        """Get the thumbnail URL for an uploaded video with retries"""
        url = f"{self.base_url}/{video_id}"
        params = {
            "access_token": self.access_token,
            "fields": "thumbnails"
        }

        async with httpx.AsyncClient(timeout=30.0) as client:
            # Retry up to 10 times with increasing delays (total ~90s)
            for attempt in range(10):
                try:
                    # Wait before checking (longer each attempt, cap at 15s)
                    wait_time = min(3 + (attempt * 2), 15)  # 3, 5, 7, 9, 11, 13, 15, 15, 15, 15
                    await asyncio.sleep(wait_time)

                    response = await client.get(url, params=params)
                    result = response.json()

                    thumbnails = result.get("thumbnails", {}).get("data", [])
                    if thumbnails:
                        thumbnail_url = thumbnails[0].get("uri")
                        logger.info(f"Got video thumbnail on attempt {attempt + 1}: {thumbnail_url}")
                        return thumbnail_url

                    logger.info(f"No thumbnails yet for video {video_id}, attempt {attempt + 1}/10")

                except Exception as e:
                    logger.error(f"Error getting video thumbnail (attempt {attempt + 1}): {e}")

            logger.warning(f"No thumbnails found for video {video_id} after 10 attempts")
            return None

    async def wait_for_video_ready(
        self, video_id: str, max_attempts: int = 60, poll_interval: float = 5.0
    ) -> Tuple[bool, str]:
        """Wait for video to be fully processed and ready for ad creation.

        Facebook videos go through multiple processing stages:
        1. Upload complete (we have video ID)
        2. Thumbnail generation (quick)
        3. Encoding/transcoding for ad delivery (can take longer for large videos)

        This method polls the video status until it's 'ready' or we timeout.
        Total wait: up to 60 * 5s = 5 minutes.

        Returns (success, reason). reason is one of:
          'ready'   = Meta finished processing successfully
          'error'   = Meta rejected the video (codec/format/audio issue, permanent)
          'timeout' = poll budget exhausted, Meta still processing (transient)
          'unknown' = Meta returned an unexpected status_code

        Callers should distinguish 'error' from 'timeout' in user-facing messages:
        timeouts are worth retrying, errors require re-encoding the source file.
        """
        url = f"{self.base_url}/{video_id}"
        params = {
            "access_token": self.access_token,
            "fields": "status"
        }

        async with httpx.AsyncClient(timeout=30.0) as client:
            for attempt in range(max_attempts):
                try:
                    await asyncio.sleep(poll_interval)

                    response = await client.get(url, params=params)
                    result = response.json()

                    if "error" in result:
                        logger.error(f"Error checking video status: {result['error']}")
                        continue

                    status = result.get("status", {})
                    video_status = status.get("video_status", "unknown")

                    logger.info(f"Video {video_id} status: {video_status} (attempt {attempt + 1}/{max_attempts})")

                    if video_status == "ready":
                        logger.info(f"Video {video_id} is ready for ad creation after {attempt + 1} attempts")
                        return True, "ready"
                    elif video_status == "error":
                        logger.error(f"Video {video_id} processing failed (Meta rejected)")
                        return False, "error"
                    # Continue polling if status is "processing" or other

                except Exception as e:
                    logger.error(f"Error checking video status (attempt {attempt + 1}): {e}")

            logger.warning(f"Video {video_id} not ready after {max_attempts} attempts (timeout)")
            return False, "timeout"

    async def get_template_actor_id(self, ad_id: str) -> Optional[str]:
        """Lightweight fetch of just the template's actor_id (the page it was for).

        Used by the template-page consistency safety check in preflight; we want
        a small, cheap call rather than the full template fetch (which is heavier
        and used elsewhere for fallback ad-copy values).

        Returns the actor_id string, or None on any failure (network, Meta error,
        missing field). Callers should treat None as 'unknown' and skip the check
        rather than fail-closed; the broader account-page preflight still catches
        wrong-account mistakes.
        """
        url = f"{self.base_url}/{ad_id}"
        params = {"access_token": self.access_token, "fields": "creative{actor_id}"}
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.get(url, params=params)
                data = resp.json()
            if "error" in data:
                logger.warning(f"Template actor_id fetch error for {ad_id}: {data['error']}")
                return None
            return data.get("creative", {}).get("actor_id")
        except Exception as e:
            logger.warning(f"Template actor_id fetch failed for {ad_id}: {type(e).__name__}: {e}")
            return None

    async def get_template_ad_data(self, ad_id: str) -> Optional[Dict[str, Any]]:
        """Get template ad data"""
        url = f"{self.base_url}/{ad_id}"
        # Note: video_data does NOT have a direct 'link' field - link is inside call_to_action.value.link
        # link_data DOES have a direct 'link' field
        params = {
            "access_token": self.access_token,
            "fields": "tracking_specs,creative{title,body,url_tags,object_story_spec{video_data{message,title,call_to_action},link_data{message,name,link,call_to_action}},asset_feed_spec{bodies},actor_id,instagram_actor_id}"
        }

        async with httpx.AsyncClient(timeout=30.0) as client:
            try:
                response = await client.get(url, params=params)
                result = response.json()
                if "error" in result:
                    logger.error(f"Template fetch error: {result['error']}")
                    return None
                # Debug: log what we got from the template
                logger.info(f"Template data fetched: {result}")
                creative = result.get("creative", {})
                oss = creative.get("object_story_spec", {})
                logger.info(f"Template object_story_spec: {oss}")
                return result
            except Exception as e:
                logger.error(f"Failed to get template: {e}")
                return None

    async def get_adset_promoted_object(self, adset_id: str) -> Optional[Dict[str, Any]]:
        """Get ad set's promoted object (for app install campaigns)"""
        url = f"{self.base_url}/{adset_id}"
        params = {
            "access_token": self.access_token,
            "fields": "promoted_object,optimization_goal"
        }

        async with httpx.AsyncClient(timeout=30.0) as client:
            try:
                response = await client.get(url, params=params)
                result = response.json()
                if "error" in result:
                    logger.error(f"Ad set fetch error: {result['error']}")
                    return None
                logger.info(f"Ad set data: {result}")
                return result
            except Exception as e:
                logger.error(f"Failed to get ad set: {e}")
                return None

    async def create_ad(self, template_ad: Dict, asset_id: str, asset_type: str,
                       ad_set_id: str, ad_name: str, account_id: str, page_id: str,
                       adset_info: Dict = None, ad_copy: Dict = None, thumbnail_url: str = None) -> Tuple[Optional[str], Optional[str]]:
        """Create ad from template with optional custom ad copy.

        Returns (ad_id, error_message). On success: (id, None). On failure:
        (None, human-readable message) so the caller can surface Meta's
        guidance to the UI instead of a generic 'check server logs'.
        """
        url = f"{self.base_url}/act_{account_id}/ads"

        creative = template_ad.get("creative", {})
        object_story_spec = creative.get("object_story_spec", {})

        # Get call_to_action from template (could be in video_data or link_data)
        video_data = object_story_spec.get("video_data", {})
        link_data = object_story_spec.get("link_data", {})

        # Extract ad copy values (use custom if provided, else from template)
        ad_copy = ad_copy or {}
        logger.info(f"create_ad - creative: {creative}")
        logger.info(f"create_ad - video_data: {video_data}")
        logger.info(f"create_ad - link_data: {link_data}")
        logger.info(f"create_ad - ad_copy input: {ad_copy}")
        # Fallback chain: custom copy -> standard creative fields -> asset-feed bodies
        primary_texts = ad_copy.get("primary_texts") or (
            [ad_copy["primary_text"]] if ad_copy.get("primary_text")
            else extract_template_primary_texts(creative)
        )
        primary_text = primary_texts[0] if primary_texts else None
        headline_text = ad_copy.get("headline") or link_data.get("name") or video_data.get("title") or creative.get("title")
        logger.info(f"create_ad - extracted primary_text: {primary_text}, headline_text: {headline_text}")
        custom_link = ad_copy.get("web_link")
        custom_cta_type = ad_copy.get("cta_type")

        # Check if this is an app install campaign
        promoted_object = adset_info.get("promoted_object", {}) if adset_info else {}
        app_id = promoted_object.get("application_id")
        object_store_url = promoted_object.get("object_store_url")

        if app_id and object_store_url:
            # App Install campaign - use the promoted object's app store URL
            logger.info(f"App Install campaign detected. App ID: {app_id}, Store URL: {object_store_url}")
            link_url = object_store_url
            cta = {"type": custom_cta_type or "INSTALL_MOBILE_APP", "value": {"link": object_store_url}}
        else:
            # Regular campaign - use custom link/CTA if provided, else from template
            template_cta = video_data.get("call_to_action") or link_data.get("call_to_action") or {"type": "LEARN_MORE"}
            link_url = custom_link or link_data.get("link") or video_data.get("call_to_action", {}).get("value", {}).get("link")
            if not link_url:
                link_url = "https://example.com"  # Fallback

            # Build CTA. Meta requires call_to_action.value.link for most CTA
            # types (DOWNLOAD, LEARN_MORE, etc.); without it the create returns
            # subcode 2061015 ("website URL field is required"). Some templates
            # come back from /me/ads with type but no value.link, so always
            # inject the resolved link_url rather than trusting the template.
            if custom_cta_type:
                cta = {"type": custom_cta_type, "value": {"link": link_url}}
            else:
                cta = dict(template_cta)
                cta_value = dict(cta.get("value") or {})
                if custom_link or not cta_value.get("link"):
                    cta_value["link"] = link_url
                cta["value"] = cta_value

        # Build creative based on asset type
        if asset_type == "image":
            # For images from ad account library, use link_data with image_hash
            new_link_data = {
                "image_hash": asset_id,
                "link": link_url,
                "call_to_action": cta
            }
            # Add ad copy if provided
            if primary_text:
                new_link_data["message"] = primary_text
            if headline_text:
                new_link_data["name"] = headline_text

            new_object_story_spec = {
                "page_id": page_id,
                "link_data": new_link_data
            }
        else:
            # For videos, use video_data with video_id
            new_video_data = {
                "video_id": asset_id,
                "call_to_action": cta
            }
            # Add thumbnail (required by Facebook)
            if thumbnail_url:
                new_video_data["image_url"] = thumbnail_url
            # Add ad copy if provided
            if primary_text:
                new_video_data["message"] = primary_text
            if headline_text:
                new_video_data["title"] = headline_text

            new_object_story_spec = {
                "page_id": page_id,
                "video_data": new_video_data
            }

        new_creative = {
            "object_story_spec": new_object_story_spec
        }

        if len(primary_texts) > 1:
            # Text-only asset feeds preserve normal single-media ads; this is
            # separate from Dynamic Creative, which requires an enabled ad set.
            media = new_object_story_spec["link_data" if asset_type == "image" else "video_data"]
            media.pop("message", None)
            media.pop("name" if asset_type == "image" else "title", None)
            new_creative["asset_feed_spec"] = {
                "optimization_type": "DEGREES_OF_FREEDOM",
                "bodies": [{"text": text} for text in primary_texts],
            }
            if headline_text:
                new_creative["asset_feed_spec"]["titles"] = [{"text": headline_text}]

        # Carry the template's UTM tags onto the new creative. Meta stores them
        # at the creative level as a single querystring (e.g. "utm_source=facebook&
        # utm_campaign={{campaign.name}}"); without this, new ads inherit the
        # creative shape but lose attribution.
        template_url_tags = creative.get("url_tags")
        if template_url_tags:
            new_creative["url_tags"] = template_url_tags
            logger.info(f"Propagating template url_tags: {template_url_tags}")

        payload = {
            "adset_id": ad_set_id,
            "creative": new_creative,
            "status": "ACTIVE",
            "name": ad_name
        }

        logger.info(f"Creating ad with payload: {payload}")

        # One retry+idempotency implementation serves all three creation paths.
        return await self._create_verified_ad(url, payload, account_id, ad_name)

    async def verify_created_ad(self, ad_id: str, expected_creative: Dict) -> Optional[str]:
        """Read Meta's saved fields, never treating an accepted POST as proof of copy."""
        expected = creative_copy_fields(expected_creative)
        expected_pool = creative_copy_fields({
            "asset_feed_spec": expected_creative.get("asset_feed_spec") or {}
        })["primary text"]
        failure = "could not read saved creative"
        for attempt in range(3):
            try:
                async with httpx.AsyncClient(timeout=20.0) as client:
                    response = await client.get(
                        f"{self.base_url}/{ad_id}",
                        params={"access_token": self.access_token,
                                "fields": "creative{body,title,object_story_spec,asset_feed_spec}"},
                    )
                result = response.json()
                if isinstance(result, dict) and isinstance(result.get("creative"), dict) and "error" not in result:
                    actual = creative_copy_fields(result["creative"])
                    missing = [field for field, values in expected.items() if not values.issubset(actual[field])]
                    if len(expected_pool) > 1:
                        saved_pool = creative_copy_fields({
                            "asset_feed_spec": result["creative"].get("asset_feed_spec") or {}
                        })["primary text"]
                        if not expected_pool.issubset(saved_pool) and "primary text" not in missing:
                            missing.append("primary text")
                    if not missing:
                        logger.info("Ad copy verified from Meta: ad_id=%s", ad_id)
                        return None
                    failure = "missing or changed " + ", ".join(missing)
            except Exception as exc:
                logger.warning("Saved-ad verification failed: ad_id=%s error=%s", ad_id, type(exc).__name__)
            if attempt < 2:
                await asyncio.sleep(attempt + 1)
        return failure

    async def _create_verified_ad(self, url, payload, account_id, ad_name):
        creative = payload["creative"]
        if not creative_copy_fields(creative)["primary text"]:
            return None, (
                "Primary text is missing from both your input and the template returned by Meta. "
                "Enter primary text explicitly or choose a template with copy, then retry. No ad was created."
            )

        # An incomplete ad must never start spending while we verify it.
        ad_id, error = await self._post_ad_with_retry(
            url, {**payload, "status": "PAUSED"}, account_id, ad_name
        )
        if error or not ad_id:
            return None, error or "Meta did not return an ad ID."

        failure = await self.verify_created_ad(ad_id, creative)
        if failure:
            return None, (
                f"Ad {ad_id} was created PAUSED but failed saved-ad validation: {failure}. "
                "Review and correct this ad in Ads Manager before activating it. Do not re-upload it."
            )

        if payload.get("status") == "ACTIVE":
            # Kept outside the creation retry loop: a read/activation failure must
            # never retry the ad-create POST and produce another ad.
            try:
                async with httpx.AsyncClient(timeout=20.0) as client:
                    response = await client.post(
                        f"{self.base_url}/{ad_id}", params={"access_token": self.access_token},
                        json={"status": "ACTIVE"},
                    )
                if response.json().get("success") is True:
                    return ad_id, None
            except Exception as exc:
                logger.warning("Ad activation unconfirmed: ad_id=%s error=%s", ad_id, type(exc).__name__)
            return None, f"Ad {ad_id} copy was verified, but activation could not be confirmed. Check its status in Ads Manager; do not re-upload it."
        return ad_id, None

    async def _check_recently_created_ad(self, account_id: str, ad_name: str,
                                       expected_payload: Optional[Dict] = None) -> Optional[str]:
        """If an ad with this exact name was created in the last 60s, return its ID.

        Used in the create_ad retry path to avoid creating duplicate ads when a
        transient error occurs after Meta has actually accepted the request but
        the response was lost.
        """
        url = f"{self.base_url}/act_{account_id}/ads"
        params = {
            "access_token": self.access_token,
            "fields": "id,name,created_time,status,adset_id,creative{body,title,actor_id,object_story_spec,asset_feed_spec}",
            "limit": 25,
        }
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.get(url, params=params)
                data = resp.json()
            ads = data.get("data", [])
            cutoff = datetime.now(timezone.utc).timestamp() - 60
            for ad in ads:
                if ad.get("name") != ad_name:
                    continue
                if expected_payload:
                    # A repeated name alone cannot identify the ad whose create
                    # response was lost, especially across ad sets and assets.
                    if ad.get("status") != expected_payload.get("status"):
                        continue
                    if str(ad.get("adset_id")) != str(expected_payload.get("adset_id")):
                        continue
                    expected = expected_payload.get("creative") or {}
                    actual = ad.get("creative") or {}
                    if creative_copy_fields(expected) != creative_copy_fields(actual):
                        continue
                    if self._creative_asset_identity(expected) != self._creative_asset_identity(actual):
                        continue
                created = ad.get("created_time", "")
                try:
                    ts = datetime.fromisoformat(created.replace("Z", "+00:00")).timestamp()
                    if ts >= cutoff:
                        return ad["id"]
                except (ValueError, AttributeError):
                    continue
        except Exception as e:
            logger.warning(f"Idempotency check failed (proceeding with retry): {e}")
        return None

    @staticmethod
    def _creative_asset_identity(creative):
        story = creative.get("object_story_spec") or {}
        feed = creative.get("asset_feed_spec") or {}
        return (
            str(story.get("page_id") or creative.get("actor_id") or ""),
            frozenset(str(v) for v in [(story.get("video_data") or {}).get("video_id")]
                      + [v.get("video_id") for v in feed.get("videos", [])] if v),
            frozenset(str(v) for v in [(story.get("link_data") or {}).get("image_hash")]
                      + [v.get("hash") for v in feed.get("images", [])] if v),
        )

    async def _post_ad_with_retry(self, url, payload, account_id, ad_name):
        """POST an ad-create with the same bounded retry + name-based idempotency
        that create_ad uses, so dynamic and placement ads get equal resilience.

        Returns (ad_id, error_message): exactly one is non-None. Retries transient
        codes (1, 2) and rate-limit codes (17, 613) up to 3 times, checking for a
        recently-created ad with the same name before each retry so a lost response
        after a successful create does not produce a duplicate.
        """
        max_retries = 3
        async with httpx.AsyncClient(timeout=60.0) as client:
            for retry in range(max_retries):
                try:
                    response = await client.post(
                        url,
                        params={"access_token": self.access_token},
                        json=payload,
                    )
                    result = response.json()
                    logger.info(f"Ad creation response (attempt {retry + 1}): {result}")
                    if "error" in result:
                        error = result["error"]
                        error_code = error.get("code")
                        if error_code in (1, 2, 17, 613) and retry < max_retries - 1:
                            existing = await self._check_recently_created_ad(account_id, ad_name, payload)
                            if existing:
                                logger.info(f"Idempotency hit: ad already created as {existing}, skipping retry")
                                return existing, None
                            backoff = (10 if error_code in (17, 613) else 3) * (retry + 1)
                            logger.warning(f"Transient ad creation error (code {error_code}), retry {retry + 1}/{max_retries}")
                            await asyncio.sleep(backoff)
                            continue
                        logger.error(f"Ad creation error: {error}")
                        return None, format_meta_error(error)
                    return result.get("id"), None
                except Exception as e:
                    logger.error(f"Failed to create ad: {type(e).__name__}: {e}")
                    import traceback
                    logger.error(traceback.format_exc())
                    if retry < max_retries - 1:
                        existing = await self._check_recently_created_ad(account_id, ad_name, payload)
                        if existing:
                            logger.info(f"Idempotency hit after exception: ad already created as {existing}")
                            return existing, None
                        await asyncio.sleep(3 * (retry + 1))
                        continue
                    return None, f"Network error reaching Meta: {type(e).__name__}"

    async def create_dynamic_ad(
        self,
        assets: List[Dict],  # [{"id": "hash_or_id", "type": "image"|"video"}, ...]
        ad_set_id: str,
        ad_name: str,
        account_id: str,
        page_id: str,
        titles: List[str],  # Headlines (up to 5)
        bodies: List[str],  # Primary texts (up to 5)
        link_url: str,
        cta_type: str = "LEARN_MORE",
        url_tags: Optional[str] = None,
    ) -> Optional[str]:
        """
        Create a Dynamic Creative ad with multiple assets and text variations.
        Facebook will automatically test different combinations.

        Limits:
        - Up to 10 images/videos combined
        - Up to 5 titles (headlines)
        - Up to 5 bodies (primary texts)
        """
        if len(bodies) > 5:
            return {"error": "Dynamic Ad mode accepts at most 5 primary-text options. Use individual ads to preserve the full template pool."}
        url = f"{self.base_url}/act_{account_id}/ads"

        # Separate images and videos (they use different key names)
        images = [{"hash": a["id"]} for a in assets if a["type"] == "image"]
        videos = [{"video_id": a["id"]} for a in assets if a["type"] == "video"]

        # Build asset_feed_spec
        asset_feed_spec = {
            "titles": [{"text": t} for t in titles[:5]],  # Max 5
            "bodies": [{"text": b} for b in bodies],
            # Guard against an empty website_url (matches the placement path); an
            # empty link_urls entry makes Meta reject the whole asset_feed_spec.
            "link_urls": [{"website_url": link_url}] if link_url else [],
            "call_to_action_types": [cta_type],
            "ad_formats": ["SINGLE_IMAGE"]  # Required field - Facebook will optimize
        }

        # Add images if present
        if images:
            asset_feed_spec["images"] = images

        # Add videos if present - use SINGLE_VIDEO format
        if videos:
            asset_feed_spec["videos"] = videos
            if not images:
                # If only videos, use video format
                asset_feed_spec["ad_formats"] = ["SINGLE_VIDEO"]

        creative_block = {
            "object_story_spec": {
                "page_id": page_id
            },
            "asset_feed_spec": asset_feed_spec
        }
        if url_tags:
            creative_block["url_tags"] = url_tags
            logger.info(f"Propagating template url_tags to dynamic ad: {url_tags}")

        payload = {
            "adset_id": ad_set_id,
            "name": ad_name,
            "status": "ACTIVE",
            "creative": creative_block
        }

        logger.info(f"Creating dynamic ad with payload: {payload}")

        ad_id, error_msg = await self._create_verified_ad(url, payload, account_id, ad_name)
        if error_msg:
            return {"error": error_msg}
        return {"id": ad_id}

    async def create_placement_customized_ad(
        self,
        grouped_assets: Dict[str, Any],  # {"base_name": str, "assets": [...]}
        ad_set_id: str,
        ad_name: str,
        account_id: str,
        page_id: str,
        primary_text: str,
        headline: str,
        link_url: str,
        cta_type: str = "LEARN_MORE",
        url_tags: Optional[str] = None,
        primary_texts: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """
        Create an ad with placement-specific assets using asset_customization_rules.

        This allows different creatives for different placements (e.g., 9:16 for Reels,
        1:1 for Feed) within a single ad.

        Facebook API Structure:
        - asset_feed_spec.videos/images: Assets with adlabels
        - asset_feed_spec.asset_customization_rules: Maps labels to placements

        Args:
            grouped_assets: Dict with 'base_name' and 'assets' list
            ad_set_id: Target ad set
            ad_name: Name for the ad
            account_id: Ad account ID (without 'act_' prefix)
            page_id: Facebook page ID
            primary_text: Ad body text
            headline: Ad headline/title
            link_url: Destination URL
            cta_type: Call to action type

        Returns:
            {"id": "ad_id"} on success
            {"error": "message"} on failure
        """
        if primary_texts and len(primary_texts) > 1:
            return {"error": (
                "Multiple primary-text options cannot be safely combined with placement customization. "
                "Upload the placement files individually to preserve every text option, "
                "or select a template with one primary text. No placement ad was created."
            )}
        url = f"{self.base_url}/act_{account_id}/ads"

        assets = grouped_assets["assets"]
        base_name = grouped_assets["base_name"]

        # Separate videos and images, build customization rules
        # IMPORTANT: Mixed media types are handled by having separate rules for each
        videos = []
        images = []
        customization_rules = []

        for i, asset in enumerate(assets):
            placement_info = asset.get("placement_info")
            if not placement_info:
                # Asset without placement suffix - skip for customization
                # (could optionally add as default asset)
                logger.warning(f"Skipping asset without placement info: {asset.get('filename')}")
                continue

            # Create unique label for this asset
            # Format: baseName_aspect_index (e.g., "product_9x16_0")
            label_name = f"{base_name}_{placement_info['aspect'].replace(':', 'x')}_{i}"

            if asset["type"] == "video":
                video_entry = {
                    "video_id": asset["id"],
                    "adlabels": [{"name": label_name}]
                }
                # Add thumbnail if available (required by Facebook for videos)
                if asset.get("thumbnail_url"):
                    video_entry["thumbnail_url"] = asset["thumbnail_url"]
                videos.append(video_entry)

                # Create customization rule for this video
                customization_rules.append({
                    "customization_spec": {
                        "publisher_platforms": ["facebook", "instagram"],
                        "facebook_positions": placement_info["fb_positions"],
                        "instagram_positions": placement_info["ig_positions"]
                    },
                    "video_label": {"name": label_name}
                })
                logger.info(f"Added video {asset.get('filename')} for placements: FB={placement_info['fb_positions']}, IG={placement_info['ig_positions']}")

            else:  # image
                images.append({
                    "hash": asset["id"],
                    "adlabels": [{"name": label_name}]
                })

                # Create customization rule for this image
                customization_rules.append({
                    "customization_spec": {
                        "publisher_platforms": ["facebook", "instagram"],
                        "facebook_positions": placement_info["fb_positions"],
                        "instagram_positions": placement_info["ig_positions"]
                    },
                    "image_label": {"name": label_name}
                })
                logger.info(f"Added image {asset.get('filename')} for placements: FB={placement_info['fb_positions']}, IG={placement_info['ig_positions']}")

        # Validate we have assets to create
        if not videos and not images:
            return {"error": "No assets with placement suffixes found in group"}

        if not customization_rules:
            return {"error": "No customization rules could be created"}

        # Determine ad format based on what we have
        # Note: Mixed media (videos + images) is supported - each has its own rule
        if videos and not images:
            ad_formats = ["SINGLE_VIDEO"]
        elif images and not videos:
            ad_formats = ["SINGLE_IMAGE"]
        else:
            # Mixed media - Facebook will use appropriate format per placement
            # Use SINGLE_VIDEO as primary since video placements are usually prioritized
            ad_formats = ["SINGLE_VIDEO"]
            logger.info(f"Mixed media group: {len(videos)} videos, {len(images)} images")

        # Build asset_feed_spec
        asset_feed_spec = {
            "ad_formats": ad_formats,
            "link_urls": [{"website_url": link_url}] if link_url else [],
            "call_to_action_types": [cta_type],
            "asset_customization_rules": customization_rules
        }

        # Add text fields (required)
        if primary_text:
            asset_feed_spec["bodies"] = [{"text": primary_text}]
        if headline:
            asset_feed_spec["titles"] = [{"text": headline}]

        # Add media assets
        if videos:
            asset_feed_spec["videos"] = videos
        if images:
            asset_feed_spec["images"] = images

        # Build full payload
        creative_block = {
            "object_story_spec": {
                "page_id": page_id
            },
            "asset_feed_spec": asset_feed_spec
        }
        if url_tags:
            creative_block["url_tags"] = url_tags
            logger.info(f"Propagating template url_tags to placement-customized ad: {url_tags}")

        payload = {
            "adset_id": ad_set_id,
            "name": ad_name or f"{base_name} - Placement Customized",
            "status": "PAUSED",  # Start paused for safety - user can activate
            "creative": creative_block
        }

        logger.info(f"Creating placement-customized ad with {len(videos)} videos, {len(images)} images, {len(customization_rules)} rules")
        logger.debug(f"Placement ad payload: {json.dumps(payload, indent=2)}")

        placement_ad_name = ad_name or f"{base_name} - Placement Customized"
        ad_id, error_msg = await self._create_verified_ad(url, payload, account_id, placement_ad_name)
        if error_msg:
            return {"error": error_msg}
        logger.info(f"Placement-customized ad created successfully: {ad_id}")
        return {"id": ad_id}
