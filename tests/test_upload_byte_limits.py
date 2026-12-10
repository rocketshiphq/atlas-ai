import asyncio
import os
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from starlette.datastructures import State

import app_simple
from meta_token_resolver import UploadTokens
from tests.test_launch_history_upload_wiring import (
    FakeFacebookService,
    FakeRequest,
    FakeUploadFile,
    LaunchHistoryUploadWiringTest,
)


class RecordingUpload:
    def __init__(self, filename="sample.jpg", size=None, total_bytes=0):
        self.filename = filename
        self.content_type = "image/jpeg"
        self.size = size
        self.total_bytes = total_bytes
        self.offset = 0
        self.read_sizes = []

    async def read(self, size=-1):
        self.read_sizes.append(size)
        count = self.total_bytes - self.offset if size < 0 else min(size, self.total_bytes - self.offset)
        self.offset += count
        return b"x" * count


class UploadByteLimitTest(unittest.TestCase):
    def test_exact_limit_is_accepted_and_reads_are_bounded(self):
        upload = RecordingUpload(size=None, total_bytes=9)
        result = asyncio.run(app_simple._read_upload_file_limited(upload, 9))
        self.assertEqual(len(result), 9)
        self.assertTrue(upload.read_sizes)
        self.assertTrue(all(0 < size <= app_simple._UPLOAD_READ_CHUNK_BYTES for size in upload.read_sizes))

    def test_unknown_size_stops_after_one_probe_byte_over_limit(self):
        upload = RecordingUpload(size=None, total_bytes=10_000)
        with self.assertRaises(HTTPException) as caught:
            asyncio.run(app_simple._read_upload_file_limited(upload, 9))
        self.assertEqual(caught.exception.status_code, 413)
        self.assertIn("per-file limit", caught.exception.detail)
        self.assertEqual(upload.offset, 10)
        self.assertTrue(all(0 < size <= app_simple._UPLOAD_READ_CHUNK_BYTES for size in upload.read_sizes))

    def test_declared_oversize_rejects_without_reading(self):
        upload = RecordingUpload(size=10, total_bytes=10_000)
        with self.assertRaises(HTTPException) as caught:
            asyncio.run(app_simple._read_upload_file_limited(upload, 9))
        self.assertEqual(caught.exception.status_code, 413)
        self.assertEqual(upload.read_sizes, [])

    def test_batch_uses_bounded_reader_before_provider_upload(self):
        upload = RecordingUpload(size=None, total_bytes=1_048_577)
        request = type("Request", (), {"app": type("App", (), {"state": State()})()})()
        provider_uploads = []

        async def resolve_tokens(*args, **kwargs):
            return UploadTokens("token", "token", "test")

        class FakeFacebook:
            def __init__(self, *args, **kwargs):
                pass

            async def upload_image_from_file(self, *args, **kwargs):
                provider_uploads.append(True)
                return "asset"

        async def noop(*args, **kwargs):
            return None

        patches = {
            "get_session_data": lambda _request, key, default=None: {
                "account_id": "act_123", "page_id": "page_1"
            }.get(key, default),
            "resolve_upload_tokens_for_account": resolve_tokens,
            "FacebookService": FakeFacebook,
            "validate_ad_copy_batch_lengths": lambda *args, **kwargs: None,
            "validate_ad_copy_batch_required": lambda *args, **kwargs: None,
            "validate_account_for_upload": noop,
            "validate_page_for_account": noop,
            "validate_target_adset_for_upload": noop,
            "validate_adset_for_dynamic_creative": noop,
            "validate_adset_campaign_attribution": noop,
        }
        with patch.multiple(app_simple, **patches), patch.dict(os.environ, {"MAX_UPLOAD_FILE_MB": "1"}, clear=False):
            result = asyncio.run(app_simple.upload_batch(
                request,
                files=[upload],
                ad_set_id="adset_1",
                ad_name=None,
                headlines='["Headline"]',
                primary_texts='["Copy"]',
                web_link="https://example.com",
                cta_type="LEARN_MORE",
                create_dynamic_ad=False,
                template_ad_id=None,
                acknowledge_page_change=False,
            ))

        self.assertEqual(result["status"], "failed")
        self.assertIn("File 'sample.jpg' exceeds the 1 MB per-file limit.", result["errors"])
        self.assertEqual(provider_uploads, [])
        self.assertEqual(upload.offset, 1_048_577)
        self.assertTrue(all(0 < size <= app_simple._UPLOAD_READ_CHUNK_BYTES for size in upload.read_sizes))

    def test_single_endpoint_rejects_declared_and_actual_oversize_before_writes(self):
        harness = LaunchHistoryUploadWiringTest()
        harness.setUp()
        limit = 1024 * 1024
        oversized_files = [
            RecordingUpload(size=limit + 1, total_bytes=limit + 1),
            RecordingUpload(size=None, total_bytes=limit + 1),
        ]
        for upload in oversized_files:
            with self.subTest(declared_size=upload.size), patch.dict(
                os.environ, {"MAX_UPLOAD_FILE_MB": "1"}, clear=False
            ), harness._patch_app():
                with self.assertRaises(HTTPException) as caught:
                    asyncio.run(harness._single_upload(FakeRequest(), file=upload))
            self.assertEqual(caught.exception.status_code, 413)
            self.assertIn("per-file limit", caught.exception.detail)
            self.assertEqual(FakeFacebookService.upload_calls, 0)
            self.assertEqual(FakeFacebookService.create_calls, 0)
            self.assertEqual(getattr(upload, "offset", 0), limit + 1 if upload.size is None else 0)

    def test_single_endpoint_accepts_exact_limit_and_creates_ad(self):
        harness = LaunchHistoryUploadWiringTest()
        harness.setUp()
        upload = FakeUploadFile("creative.jpg", data=b"x" * (1024 * 1024))
        with patch.dict(os.environ, {"MAX_UPLOAD_FILE_MB": "1"}, clear=False):
            response = asyncio.run(harness._single_upload(FakeRequest(), file=upload))
        self.assertEqual(response["ad_id"], "ad_1")
        self.assertEqual(FakeFacebookService.upload_calls, 1)


if __name__ == "__main__":
    unittest.main()
