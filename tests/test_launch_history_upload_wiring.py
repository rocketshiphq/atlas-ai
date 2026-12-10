import asyncio
import io
import os
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from starlette.datastructures import State

import app_simple
from tests.safety_guards import assert_no_blocked_write_request


from meta_token_resolver import UploadTokens


class FakeRequest:
    def __init__(self, repository_marker=None):
        self.app = type("FakeApp", (), {"state": State()})()
        if repository_marker is not None:
            self.app.state.launch_history_repository = repository_marker


class FakeUploadFile:
    def __init__(self, filename, data=b"file-bytes", content_type="image/jpeg"):
        self.filename = filename
        self.content_type = content_type
        self.size = len(data)
        self._buffer = io.BytesIO(data)

    async def read(self, size=-1):
        return self._buffer.read(size)


class FakeRecorder:
    calls = []
    fail = False

    def __init__(self, repository):
        self.repository = repository

    def record_single_upload(self, launch_id, context, result):
        if self.fail:
            return {"recorded": False, "error": "recorder failed"}
        self.calls.append(
            {
                "type": "single",
                "repository": self.repository,
                "launch_id": launch_id,
                "context": context,
                "result": result,
            }
        )
        return {"recorded": True}

    def record_batch_upload(self, job, context):
        if self.fail:
            return {"recorded": False, "error": "recorder failed"}
        self.calls.append(
            {
                "type": "batch",
                "repository": self.repository,
                "job": job,
                "context": context,
            }
        )
        return {"recorded": True}


class FakeFacebookService:
    upload_image_result = "asset_1"
    upload_video_result = {"id": "video_1", "thumbnail_url": None}
    video_ready = (True, "ready")
    template_data = {"creative": {"actor_id": "page_1"}}
    adset_info = {}
    create_ad_result = ("ad_1", None)
    dynamic_ad_result = {"id": "dynamic_ad_1"}
    placement_ad_result = {"id": "placement_ad_1"}
    upload_calls = 0
    create_calls = 0

    def __init__(self, access_token, page_access_token=None):
        self.access_token = access_token
        self.page_access_token = page_access_token

    async def upload_image_from_file(self, file_data, filename, account_id):
        self.__class__.upload_calls += 1
        return self.upload_image_result

    async def upload_video_from_file(self, file_data, filename, account_id):
        self.__class__.upload_calls += 1
        return self.upload_video_result

    async def wait_for_video_ready(self, video_id):
        return self.video_ready

    async def get_video_thumbnail(self, video_id):
        return "https://thumb.example"

    async def get_template_actor_id(self, template_ad_id):
        return "page_1"

    async def get_template_ad_data(self, template_ad_id):
        return self.template_data

    async def get_adset_promoted_object(self, ad_set_id):
        return self.adset_info

    async def create_ad(
        self,
        template_ad,
        asset_id,
        asset_type,
        ad_set_id,
        ad_name,
        account_id,
        page_id,
        adset_info=None,
        ad_copy=None,
        thumbnail_url=None,
    ):
        self.__class__.create_calls += 1
        return self.create_ad_result

    async def create_dynamic_ad(self, **kwargs):
        return self.dynamic_ad_result

    async def create_placement_customized_ad(self, **kwargs):
        return self.placement_ad_result


def run(coro):
    return asyncio.run(coro)


def response_body(response):
    if isinstance(response, JSONResponse):
        return response.body.decode()
    return response


class LaunchHistoryUploadWiringTest(unittest.TestCase):
    def setUp(self):
        FakeRecorder.calls = []
        FakeRecorder.fail = False
        FakeFacebookService.upload_image_result = "asset_1"
        FakeFacebookService.upload_video_result = {"id": "video_1", "thumbnail_url": None}
        FakeFacebookService.video_ready = (True, "ready")
        FakeFacebookService.template_data = {
            "creative": {"actor_id": "page_1", "url_tags": "utm_source=template"}
        }
        FakeFacebookService.adset_info = {}
        FakeFacebookService.create_ad_result = ("ad_1", None)
        FakeFacebookService.dynamic_ad_result = {"id": "dynamic_ad_1"}
        FakeFacebookService.placement_ad_result = {"id": "placement_ad_1"}
        FakeFacebookService.upload_calls = 0
        FakeFacebookService.create_calls = 0
        app_simple._reset_launch_history_recorded_jobs_for_tests()
        app_simple.jobs.clear()

    def test_single_upload_repo_absent_response_unchanged_and_no_recording(self):
        request = FakeRequest()

        response = run(self._single_upload(request))

        self.assertEqual(
            response,
            {
                "success": True,
                "asset_id": "asset_1",
                "ad_id": "ad_1",
                "ad_name": "creative",
            },
        )
        self.assertEqual(FakeRecorder.calls, [])

    def test_single_upload_repo_present_records_success_without_unsafe_data(self):
        request = FakeRequest(repository_marker="repo")

        response = run(self._single_upload(request))

        self.assertEqual(response["ad_id"], "ad_1")
        self.assertEqual(len(FakeRecorder.calls), 1)
        call = FakeRecorder.calls[0]
        self.assertEqual(call["type"], "single")
        self.assertEqual(call["repository"], "repo")
        self.assertEqual(call["result"]["asset_id"], "asset_1")
        self.assertEqual(call["context"]["account"], {"id": "123"})
        self.assertEqual(call["context"]["page"], {"id": "page_1"})
        self.assertNotIn("token", str(call))
        self.assertNotIn("file-bytes", str(call))

    def test_single_upload_warning_records_after_response_build(self):
        request = FakeRequest(repository_marker="repo")
        FakeFacebookService.video_ready = (False, "timeout")

        response = run(
            self._single_upload(
                request,
                file=FakeUploadFile("creative.mp4", content_type="video/mp4"),
            )
        )

        self.assertIsInstance(response, JSONResponse)
        self.assertIn("processing timed out", response_body(response))
        self.assertEqual(FakeRecorder.calls[0]["result"]["ad_id"], None)
        self.assertIn("warning", FakeRecorder.calls[0]["result"])

    def test_single_upload_recorder_failure_keeps_response_unchanged(self):
        request = FakeRequest(repository_marker="repo")
        FakeRecorder.fail = True

        response = run(self._single_upload(request))

        self.assertEqual(response["success"], True)
        self.assertEqual(response["ad_id"], "ad_1")

    def test_batch_records_terminal_job_once_without_public_marker(self):
        request = FakeRequest(repository_marker="repo")

        response = run(
            self._batch_upload(
                request,
                files=[FakeUploadFile("one.jpg"), FakeUploadFile("two.jpg")],
            )
        )
        app_simple._record_batch_launch_history(request, response, {"workspace_id": "default"})

        self.assertEqual(response["status"], "completed")
        self.assertNotIn("launch_history_recorded", response)
        self.assertEqual(len(FakeRecorder.calls), 1)
        call = FakeRecorder.calls[0]
        self.assertEqual(call["type"], "batch")
        self.assertEqual(call["job"]["created_ads"][0]["ad_id"], "ad_1")
        self.assertEqual(call["context"]["ad_copy"]["headline"], "Headline")
        self.assertEqual(call["context"]["ad_copy"]["primary_text"], "Primary")
        self.assertEqual(call["context"]["destination"]["web_link"], "https://example.com")
        self.assertEqual(call["context"]["destination"]["url_tags"], "utm_source=template")
        self.assertNotIn("token", str(call))

    def test_batch_uses_asset_feed_template_primary_text_when_copy_is_blank(self):
        texts = [f"Template copy {i}" for i in range(8)]
        FakeFacebookService.template_data = {
            "creative": {
                "actor_id": "page_1",
                "body": texts[0],
                "asset_feed_spec": {"bodies": [{"text": t} for t in texts]},
            }
        }
        captured = []

        async def capture_create_ad(_service, *args, **kwargs):
            captured.append(kwargs["ad_copy"].get("primary_texts"))
            return "ad_1", None

        with patch.object(FakeFacebookService, "create_ad", capture_create_ad), self._patch_app():
            response = run(app_simple.upload_batch(
                FakeRequest(),
                files=[FakeUploadFile("one.jpg")],
                ad_set_id="adset_1",
                ad_name=None,
                headlines='["Headline"]',
                primary_texts="[]",
                web_link="https://example.com",
                cta_type="LEARN_MORE",
                create_dynamic_ad=False,
                template_ad_id="template_1",
                acknowledge_page_change=False,
            ))

        self.assertEqual(response["status"], "completed")
        self.assertEqual(captured, [texts])

    def test_explicit_eight_texts_still_rejected_before_upload(self):
        import json
        with self._patch_app(), self.assertRaises(HTTPException) as caught:
            run(app_simple.upload_batch(
                FakeRequest(), files=[FakeUploadFile("one.jpg")], ad_set_id="adset_1",
                ad_name=None, headlines='["Headline"]', primary_texts=json.dumps([str(i) for i in range(8)]),
                web_link="https://example.com", cta_type="LEARN_MORE", create_dynamic_ad=False,
                template_ad_id="template_1", acknowledge_page_change=False,
            ))
        self.assertEqual(caught.exception.status_code, 400)
        self.assertEqual(FakeFacebookService.upload_calls, 0)

    def test_dynamic_batch_rejects_expanded_template_without_truncating(self):
        FakeFacebookService.template_data = {"creative": {
            "actor_id": "page_1", "asset_feed_spec": {"bodies": [{"text": str(i)} for i in range(8)]}}}
        with self._patch_app(), self.assertRaises(HTTPException) as caught:
            run(app_simple.upload_batch(
                FakeRequest(), files=[FakeUploadFile("one.jpg"), FakeUploadFile("two.jpg")],
                ad_set_id="adset_1", ad_name=None, headlines='["Headline"]', primary_texts="[]",
                web_link="https://example.com", cta_type="LEARN_MORE", create_dynamic_ad=True,
                template_ad_id="template_1", acknowledge_page_change=False,
            ))
        self.assertIn("Dynamic Ad mode", caught.exception.detail)
        self.assertEqual(FakeFacebookService.upload_calls, 0)

    def test_dynamic_batch_uses_all_template_primary_text_options(self):
        texts = ["Template copy", "Second copy", "Third copy"]
        FakeFacebookService.template_data = {"creative": {
            "actor_id": "page_1", "body": texts[0],
            "asset_feed_spec": {"bodies": [{"text": t} for t in texts]}}}
        captured = []

        async def capture_dynamic(_service, **kwargs):
            captured.append(kwargs["bodies"])
            return {"id": "dynamic_ad_1"}

        with patch.object(FakeFacebookService, "create_dynamic_ad", capture_dynamic), self._patch_app():
            response = run(app_simple.upload_batch(
                FakeRequest(), files=[FakeUploadFile("one.jpg"), FakeUploadFile("two.jpg")],
                ad_set_id="adset_1", ad_name=None, headlines='["Headline"]', primary_texts="[]",
                web_link="https://example.com", cta_type="LEARN_MORE", create_dynamic_ad=True,
                template_ad_id="template_1", acknowledge_page_change=False,
            ))
        self.assertEqual(response["status"], "completed")
        self.assertEqual(captured, [texts])

    def test_batch_no_assets_failure_records_once(self):
        request = FakeRequest(repository_marker="repo")
        FakeFacebookService.upload_image_result = None

        response = run(
            self._batch_upload(
                request,
                files=[FakeUploadFile("one.jpg")],
            )
        )

        self.assertEqual(response["status"], "failed")
        self.assertEqual(response["error"], "No assets were successfully uploaded")
        self.assertEqual(len(FakeRecorder.calls), 1)
        self.assertEqual(FakeRecorder.calls[0]["job"]["error"], "No assets were successfully uploaded")

    def test_batch_failed_uploads_not_counted_completed(self):
        # Phase 5 (#5a): a failed asset upload must not inflate 'completed', and
        # must record an error. Before the fix, completed was incremented
        # unconditionally, so two failed uploads reported completed == 2.
        request = FakeRequest(repository_marker="repo")
        FakeFacebookService.upload_image_result = None

        response = run(
            self._batch_upload(
                request,
                files=[FakeUploadFile("one.jpg"), FakeUploadFile("two.jpg")],
            )
        )

        self.assertEqual(response["completed"], 0)
        self.assertEqual(response["status"], "failed")
        self.assertGreaterEqual(len(response["errors"]), 2)
        self.assertTrue(
            any("did not return an image asset id" in e for e in response["errors"])
        )

    def test_batch_rejects_too_many_files(self):
        # Phase 6 (#7): file-count cap enforced before any bytes are read.
        request = FakeRequest(repository_marker="repo")
        with patch.dict(os.environ, {"MAX_BATCH_FILES": "2"}, clear=False):
            with self.assertRaises(HTTPException) as ctx:
                run(self._batch_upload(
                    request,
                    files=[FakeUploadFile(f"{i}.jpg") for i in range(3)],
                ))
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("Too many files", ctx.exception.detail)

    def test_batch_rejects_oversized_file(self):
        # Phase 6 (#7): per-file size cap enforced when Content-Length is known.
        request = FakeRequest(repository_marker="repo")
        big = FakeUploadFile("big.mp4", content_type="video/mp4")
        big.size = 2 * 1024 * 1024  # 2 MB
        with patch.dict(os.environ, {"MAX_UPLOAD_FILE_MB": "1"}, clear=False):
            with self.assertRaises(HTTPException) as ctx:
                run(self._batch_upload(request, files=[big]))
        self.assertEqual(ctx.exception.status_code, 413)
        self.assertIn("exceeds", ctx.exception.detail)

    def test_concurrent_uploads_preserve_original_order(self):
        # Phase 16 (#13): uploads run concurrently, but the assets list must stay in
        # original file order regardless of which upload finishes first. Later files
        # are made to finish FIRST; the result order must still be a, b, c.
        request = FakeRequest(repository_marker="repo")

        async def _staggered(self_, file_data, filename, account_id):
            delays = {"a.jpg": 0.03, "b.jpg": 0.02, "c.jpg": 0.01}
            await asyncio.sleep(delays.get(filename, 0.0))
            return f"asset-{filename}"

        with patch.object(FakeFacebookService, "upload_image_from_file", _staggered):
            response = run(self._batch_upload(
                request,
                files=[FakeUploadFile("a.jpg"), FakeUploadFile("b.jpg"), FakeUploadFile("c.jpg")],
            ))

        # Assets are in submission order (a, b, c), not completion order (c, b, a).
        self.assertEqual([a["filename"] for a in response["assets"]], ["a.jpg", "b.jpg", "c.jpg"])
        self.assertEqual([a["id"] for a in response["assets"]],
                         ["asset-a.jpg", "asset-b.jpg", "asset-c.jpg"])
        self.assertEqual(response["completed"], 3)

    def test_concurrent_mixed_success_failure_ordered(self):
        # Mixed success/failure across concurrent uploads: successes counted, the
        # failure recorded as an error, order preserved.
        request = FakeRequest(repository_marker="repo")

        async def _mixed(self_, file_data, filename, account_id):
            return None if filename == "bad.jpg" else f"asset-{filename}"

        with patch.object(FakeFacebookService, "upload_image_from_file", _mixed):
            response = run(self._batch_upload(
                request,
                files=[FakeUploadFile("good1.jpg"), FakeUploadFile("bad.jpg"), FakeUploadFile("good2.jpg")],
            ))

        self.assertEqual([a["filename"] for a in response["assets"]], ["good1.jpg", "good2.jpg"])
        self.assertEqual(response["completed"], 2)
        self.assertTrue(any("bad.jpg" in e for e in response["errors"]))

    def test_size_none_file_rejected_by_actual_byte_cap(self):
        # A file with no declared Content-Length (size=None) bypasses the
        # pre-loop declared-size cap; the actual-bytes check inside the upload task
        # now catches it. 2 MB of data under a 1 MB per-file cap -> rejected.
        request = FakeRequest(repository_marker="repo")
        big = FakeUploadFile("big.jpg", data=b"x" * (2 * 1024 * 1024))
        big.size = None
        self.assertIsNone(big.size)  # no declared Content-Length
        with patch.dict(os.environ, {"MAX_UPLOAD_FILE_MB": "1"}, clear=False):
            response = run(self._batch_upload(request, files=[big]))
        self.assertEqual(response["completed"], 0)
        self.assertTrue(any("exceeds the 1 MB per-file limit" in e for e in response["errors"]))

    def test_one_task_raising_does_not_abort_batch(self):
        # Isolation: if one file's upload raises, the others still succeed and the
        # batch completes (not aborted). gather return_exceptions + per-task guard.
        request = FakeRequest(repository_marker="repo")

        async def _raises_for_bad(self_, file_data, filename, account_id):
            if filename == "boom.jpg":
                raise RuntimeError("upload blew up")
            return f"asset-{filename}"

        with patch.object(FakeFacebookService, "upload_image_from_file", _raises_for_bad):
            response = run(self._batch_upload(
                request,
                files=[FakeUploadFile("ok1.jpg"), FakeUploadFile("boom.jpg"), FakeUploadFile("ok2.jpg")],
            ))
        self.assertEqual([a["filename"] for a in response["assets"]], ["ok1.jpg", "ok2.jpg"])
        self.assertEqual(response["completed"], 2)
        self.assertTrue(any("boom.jpg" in e for e in response["errors"]))

    def test_uploads_actually_overlap_concurrently(self):
        # Prove concurrency (not just gather ordering): track in-flight count and
        # assert at least two uploads were simultaneously in flight.
        request = FakeRequest(repository_marker="repo")
        state = {"in_flight": 0, "max_in_flight": 0}

        async def _tracked(self_, file_data, filename, account_id):
            state["in_flight"] += 1
            state["max_in_flight"] = max(state["max_in_flight"], state["in_flight"])
            await asyncio.sleep(0.02)
            state["in_flight"] -= 1
            return f"asset-{filename}"

        with patch.object(FakeFacebookService, "upload_image_from_file", _tracked):
            response = run(self._batch_upload(
                request,
                files=[FakeUploadFile(f"{i}.jpg") for i in range(3)],
            ))
        self.assertEqual(response["completed"], 3)
        self.assertGreaterEqual(state["max_in_flight"], 2,
                                "uploads did not overlap — concurrency regressed to sequential")

    def test_batch_rejects_oversized_aggregate(self):
        # Phase 14 (#7): many files each under the per-file cap must still be
        # rejected when their declared total exceeds the aggregate cap.
        request = FakeRequest(repository_marker="repo")
        files = []
        for i in range(3):
            f = FakeUploadFile(f"{i}.mp4", content_type="video/mp4")
            f.size = 40 * 1024 * 1024  # 40 MB each (under a 50 MB per-file cap)
            files.append(f)
        with patch.dict(os.environ, {"MAX_UPLOAD_FILE_MB": "50", "MAX_BATCH_TOTAL_MB": "100"}, clear=False):
            with self.assertRaises(HTTPException) as ctx:
                run(self._batch_upload(request, files=files))
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("Batch total exceeds", ctx.exception.detail)

    def test_batch_recorder_failure_keeps_response_unchanged(self):
        request = FakeRequest(repository_marker="repo")
        FakeRecorder.fail = True

        response = run(
            self._batch_upload(
                request,
                files=[FakeUploadFile("one.jpg")],
            )
        )

        self.assertEqual(response["status"], "completed")
        self.assertEqual(response["created_ads"][0]["ad_id"], "ad_1")

    def test_blocked_write_guard_still_covers_upload_endpoints(self):
        with self.assertRaisesRegex(AssertionError, "No-write QA blocked"):
            assert_no_blocked_write_request("POST", "/api/upload/file")
        with self.assertRaisesRegex(AssertionError, "No-write QA blocked"):
            assert_no_blocked_write_request("POST", "/api/upload/batch")

    def test_single_upload_target_adset_preflight_blocks_before_asset_upload(self):
        request = FakeRequest(repository_marker="repo")

        async def block_target_adset(*args, **kwargs):
            raise HTTPException(
                status_code=400,
                detail="Target ad set 'Ended' ended on 2026-05-20 10:00 UTC. No assets were uploaded.",
            )

        with self._patch_app(validate_target_adset_for_upload=block_target_adset):
            with self.assertRaises(HTTPException) as ctx:
                run(app_simple.upload_file(
                    request,
                    FakeUploadFile("creative.jpg"),
                    template_ad_id="template_1",
                    ad_set_id="adset_ended",
                    ad_name=None,
                    primary_text="Primary",
                    headline="Headline",
                    web_link="https://example.com",
                    cta_type="LEARN_MORE",
                    acknowledge_page_change=False,
                ))

        self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(FakeFacebookService.upload_calls, 0)
        self.assertEqual(FakeRecorder.calls, [])

    def test_batch_target_adset_preflight_blocks_before_job_and_asset_upload(self):
        request = FakeRequest(repository_marker="repo")

        async def block_target_adset(*args, **kwargs):
            raise HTTPException(
                status_code=400,
                detail="Target ad set 'Ended' ended on 2026-05-20 10:00 UTC. No assets were uploaded.",
            )

        with self._patch_app(validate_target_adset_for_upload=block_target_adset):
            with self.assertRaises(HTTPException) as ctx:
                run(app_simple.upload_batch(
                    request,
                    files=[FakeUploadFile("one.jpg"), FakeUploadFile("two.jpg")],
                    ad_set_id="adset_ended",
                    ad_name=None,
                    headlines='["Headline"]',
                    primary_texts='["Primary"]',
                    web_link="https://example.com",
                    cta_type="LEARN_MORE",
                    create_dynamic_ad=False,
                    template_ad_id="template_1",
                    acknowledge_page_change=False,
                ))

        self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(FakeFacebookService.upload_calls, 0)
        self.assertEqual(app_simple.jobs, {})
        self.assertEqual(FakeRecorder.calls, [])

    async def _single_upload(self, request, file=None):
        with self._patch_app():
            return await app_simple.upload_file(
                request,
                file or FakeUploadFile("creative.jpg"),
                template_ad_id="template_1",
                ad_set_id="adset_1",
                ad_name=None,
                primary_text="Primary",
                headline="Headline",
                web_link="https://example.com",
                cta_type="LEARN_MORE",
                acknowledge_page_change=False,
            )

    async def _batch_upload(self, request, files):
        with self._patch_app():
            return await app_simple.upload_batch(
                request,
                files=files,
                ad_set_id="adset_1",
                ad_name=None,
                headlines='["Headline"]',
                primary_texts='["Primary"]',
                web_link="https://example.com",
                cta_type="LEARN_MORE",
                create_dynamic_ad=False,
                template_ad_id="template_1",
                acknowledge_page_change=False,
            )

    def _patch_app(self, **overrides):
        patches = dict(
            get_session_data=self._fake_session_data,
            resolve_upload_tokens_for_account=self._fake_resolve_tokens,
            FacebookService=FakeFacebookService,
            LaunchHistoryRecorder=FakeRecorder,
            validate_ad_copy_single=lambda *args, **kwargs: None,
            validate_ad_copy_batch_lengths=lambda *args, **kwargs: None,
            validate_ad_copy_batch_required=lambda *args, **kwargs: None,
            validate_account_for_upload=self._noop_async,
            validate_page_for_account=self._noop_async,
            validate_target_adset_for_upload=self._noop_async,
            validate_template_page_match=lambda *args, **kwargs: None,
            validate_adset_for_dynamic_creative=self._noop_async,
            validate_adset_campaign_attribution=self._noop_async,
            _throttle_between_creates=self._noop_async,
        )
        patches.update(overrides)
        return patch.multiple(
            app_simple,
            **patches,
        )

    async def _fake_resolve_tokens(self, request, account_id, page_id=None):
        return UploadTokens("access-token-secret", "page-token-secret", "session")

    def _fake_session_data(self, request, key, default=None):
        return {
            "access_token": "access-token-secret",
            "account_id": "act_123",
            "page_id": "page_1",
            "page_access_token": "page-token-secret",
        }.get(key, default)

    async def _noop_async(self, *args, **kwargs):
        return None


if __name__ == "__main__":
    unittest.main(verbosity=2)
