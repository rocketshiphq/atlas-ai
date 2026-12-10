import socket
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

import preflight
from facebook_service import format_meta_error
from preflight import (
    MAX_HEADLINE_LEN,
    MAX_PRIMARY_TEXT_LEN,
    validate_ad_copy_batch_lengths,
    validate_ad_copy_batch_required,
    validate_ad_copy_single,
    validate_target_adset_for_upload,
    validate_template_page_match,
)
from routes.meta_ads import _fb_error_detail, _raise_fb_error
from tests.safety_guards import (
    BLOCKED_WRITE_ENDPOINTS,
    NETWORK_BLOCK_MESSAGE,
    assert_no_blocked_write_request,
    no_write_interception_script_path,
)


class TestNoNetworkGuard(unittest.TestCase):
    def test_raw_socket_connections_fail_fast(self):
        sock = socket.socket()
        self.addCleanup(sock.close)

        with self.assertRaisesRegex(AssertionError, NETWORK_BLOCK_MESSAGE):
            sock.connect(("127.0.0.1", 9))

    def test_socket_create_connection_fails_fast(self):
        with self.assertRaisesRegex(AssertionError, NETWORK_BLOCK_MESSAGE):
            socket.create_connection(("127.0.0.1", 9))

    def test_no_write_guard_blocks_protected_endpoints(self):
        for method, path in BLOCKED_WRITE_ENDPOINTS:
            with self.subTest(method=method, path=path):
                with self.assertRaisesRegex(AssertionError, "No-write QA blocked"):
                    assert_no_blocked_write_request(method, path)

    def test_no_write_guard_allows_safe_read_endpoint(self):
        assert_no_blocked_write_request("GET", "/api/meta/status")

    def test_browser_interception_artifact_covers_all_blocked_endpoints(self):
        script = Path(no_write_interception_script_path()).read_text()
        for method, path in BLOCKED_WRITE_ENDPOINTS:
            with self.subTest(method=method, path=path):
                self.assertIn(f"{method} {path}", script)
        self.assertIn("window.fetch", script)
        self.assertIn("XMLHttpRequest.prototype.open", script)


class TestAdCopyValidation(unittest.TestCase):
    def test_single_copy_accepts_boundary_lengths(self):
        validate_ad_copy_single(
            primary_text="x" * MAX_PRIMARY_TEXT_LEN,
            headline="h" * MAX_HEADLINE_LEN,
        )

    def test_single_copy_rejects_too_long_primary_text(self):
        with self.assertRaises(HTTPException) as ctx:
            validate_ad_copy_single("x" * (MAX_PRIMARY_TEXT_LEN + 1), "ok")

        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("primary_text exceeds", ctx.exception.detail)

    def test_single_copy_rejects_too_long_headline(self):
        with self.assertRaises(HTTPException) as ctx:
            validate_ad_copy_single("ok", "h" * (MAX_HEADLINE_LEN + 1))

        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("headline exceeds", ctx.exception.detail)

    def test_batch_lengths_reject_too_long_values(self):
        with self.assertRaises(HTTPException) as ctx:
            validate_ad_copy_batch_lengths(
                ["valid headline", "h" * (MAX_HEADLINE_LEN + 1)],
                ["valid body"],
            )

        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("headline exceeds", ctx.exception.detail)

        with self.assertRaises(HTTPException) as ctx:
            validate_ad_copy_batch_lengths(
                ["valid headline"],
                ["p" * (MAX_PRIMARY_TEXT_LEN + 1)],
            )

        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("primary_text exceeds", ctx.exception.detail)

    def test_batch_required_fields_allow_template_fallback(self):
        validate_ad_copy_batch_required([], [], "", template_ad_id="123")

    def test_batch_required_fields_reject_missing_without_template(self):
        with self.assertRaises(HTTPException) as ctx:
            validate_ad_copy_batch_required([], [], "", template_ad_id=None)

        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("Missing required fields", ctx.exception.detail)
        self.assertIn("headlines", ctx.exception.detail)
        self.assertIn("primary_texts", ctx.exception.detail)
        self.assertIn("web_link", ctx.exception.detail)


class TestTemplatePageValidation(unittest.TestCase):
    def test_template_page_match_allows_same_page(self):
        validate_template_page_match("page_1", "page_1", acknowledged=False)

    def test_template_page_unknown_allows_upload(self):
        validate_template_page_match(None, "page_1", acknowledged=False)

    def test_template_page_mismatch_requires_acknowledgement(self):
        with self.assertRaises(HTTPException) as ctx:
            validate_template_page_match("template_page", "selected_page", False)

        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("template was published under page", ctx.exception.detail)
        self.assertIn("Change Anyway", ctx.exception.detail)

    def test_template_page_mismatch_allows_acknowledgement(self):
        validate_template_page_match("template_page", "selected_page", True)


class FakeMetaResponse:
    def __init__(self, data):
        self.data = data

    def json(self):
        if isinstance(self.data, Exception):
            raise self.data
        return self.data


class FakeMetaClient:
    data = {}
    error = None
    captured = []

    def __init__(self, *args, **kwargs):
        self.timeout = kwargs.get("timeout")

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, url, params=None):
        self.__class__.captured.append({"url": url, "params": params})
        if self.__class__.error:
            raise self.__class__.error
        return FakeMetaResponse(self.__class__.data)


class TestTargetAdsetValidation(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        FakeMetaClient.data = {
            "id": "adset_1",
            "name": "Prospecting",
            "account_id": "act_123",
            "status": "ACTIVE",
            "effective_status": "ACTIVE",
            "configured_status": "ACTIVE",
            "end_time": "2026-05-22T10:00:00+0000",
            "campaign": {
                "id": "campaign_1",
                "name": "Campaign",
                "status": "ACTIVE",
                "effective_status": "ACTIVE",
            },
        }
        FakeMetaClient.error = None
        FakeMetaClient.captured = []
        self.patch = patch.object(preflight.httpx, "AsyncClient", FakeMetaClient)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.now = datetime(2026, 5, 21, 10, 0, tzinfo=timezone.utc)

    async def test_active_current_adset_allows_upload(self):
        await validate_target_adset_for_upload("token", "123", "adset_1", now=self.now)

        self.assertEqual(len(FakeMetaClient.captured), 1)
        fields = FakeMetaClient.captured[0]["params"]["fields"]
        self.assertIn("end_time", fields)
        self.assertIn("effective_status", fields)
        self.assertIn("campaign", fields)

    async def test_ended_adset_blocks_before_upload(self):
        FakeMetaClient.data["end_time"] = "2026-05-20T10:00:00+0000"

        with self.assertRaises(HTTPException) as ctx:
            await validate_target_adset_for_upload("token", "123", "adset_1", now=self.now)

        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("ended on 2026-05-20 10:00 UTC", ctx.exception.detail)
        self.assertIn("No assets were uploaded", ctx.exception.detail)
        self.assertIn("extend the end date", ctx.exception.detail)

    async def test_archived_adset_blocks_upload(self):
        FakeMetaClient.data["effective_status"] = "ARCHIVED"

        with self.assertRaises(HTTPException) as ctx:
            await validate_target_adset_for_upload("token", "123", "adset_1", now=self.now)

        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("is archived", ctx.exception.detail)

    async def test_deleted_campaign_blocks_upload(self):
        FakeMetaClient.data["campaign"]["effective_status"] = "DELETED"

        with self.assertRaises(HTTPException) as ctx:
            await validate_target_adset_for_upload("token", "123", "adset_1", now=self.now)

        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("Campaign", ctx.exception.detail)
        self.assertIn("deleted", ctx.exception.detail)

    async def test_paused_adset_is_allowed_for_prepared_launches(self):
        FakeMetaClient.data["status"] = "PAUSED"
        FakeMetaClient.data["effective_status"] = "PAUSED"

        await validate_target_adset_for_upload("token", "123", "adset_1", now=self.now)

    async def test_wrong_account_blocks_upload(self):
        FakeMetaClient.data["account_id"] = "act_999"

        with self.assertRaises(HTTPException) as ctx:
            await validate_target_adset_for_upload("token", "123", "adset_1", now=self.now)

        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("belongs to ad account act_999", ctx.exception.detail)

    async def test_meta_unreachable_fails_closed(self):
        FakeMetaClient.error = TimeoutError("slow")

        with self.assertRaises(HTTPException) as ctx:
            await validate_target_adset_for_upload("token", "123", "adset_1", now=self.now)

        self.assertEqual(ctx.exception.status_code, 503)
        self.assertIn("Could not verify the target ad set", ctx.exception.detail)
        self.assertIn("No assets were uploaded", ctx.exception.detail)

    async def test_unparseable_end_time_fails_closed(self):
        FakeMetaClient.data["end_time"] = "not-a-date"

        with self.assertRaises(HTTPException) as ctx:
            await validate_target_adset_for_upload("token", "123", "adset_1", now=self.now)

        self.assertEqual(ctx.exception.status_code, 503)
        self.assertIn("Could not verify the target ad set end date", ctx.exception.detail)


class TestMetaErrorFormatting(unittest.TestCase):
    def test_facebook_service_checkpoint_error_is_actionable(self):
        message = format_meta_error({"code": 31, "error_subcode": 3858385})

        self.assertIn("Meta account checkpoint required", message)
        self.assertIn("facebook.com/adsmanager", message)

    def test_facebook_service_prefers_user_message_and_codes(self):
        message = format_meta_error(
            {
                "code": 100,
                "error_subcode": 2061015,
                "message": "Generic message",
                "error_user_msg": "Website URL field is required.",
            }
        )

        self.assertIn("Website URL field is required.", message)
        self.assertIn("code 100", message)
        self.assertIn("subcode 2061015", message)

    def test_route_error_detail_includes_context_and_codes(self):
        detail = _fb_error_detail(
            {
                "message": "Rate limit",
                "code": 17,
                "error_subcode": 2446079,
            },
            "Failed to load ads",
        )

        self.assertIn("Failed to load ads", detail)
        self.assertIn("Rate limit", detail)
        self.assertIn("Facebook error 17/2446079", detail)

    def test_route_raise_fb_error_maps_token_expiry_to_401(self):
        with self.assertRaises(HTTPException) as ctx:
            _raise_fb_error({"code": 190, "message": "Expired"}, "Load failed")

        self.assertEqual(ctx.exception.status_code, 401)
        self.assertIn("session has expired", ctx.exception.detail)

    def test_route_raise_fb_error_maps_rate_limit_to_429(self):
        with self.assertRaises(HTTPException) as ctx:
            _raise_fb_error(
                {"code": 17, "error_subcode": 2446079, "message": "Rate limit"},
                "Load failed",
            )

        self.assertEqual(ctx.exception.status_code, 429)
        self.assertEqual(ctx.exception.headers["Retry-After"], "300")

    def test_route_raise_fb_error_maps_generic_to_400(self):
        with self.assertRaises(HTTPException) as ctx:
            _raise_fb_error({"code": 100, "message": "Bad request"}, "Load failed")

        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("Load failed", ctx.exception.detail)


if __name__ == "__main__":
    unittest.main(verbosity=2)
