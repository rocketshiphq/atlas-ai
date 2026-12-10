import ast
import unittest
from pathlib import Path

from persistence.launch_history_recorder import LaunchHistoryRecorder


class FakeLaunchRepository:
    def __init__(self, fail_on=None):
        self.fail_on = fail_on
        self.launches = []
        self.items = []
        self.status_updates = []

    def create_launch(self, *args, **kwargs):
        if self.fail_on == "create_launch":
            raise RuntimeError("repository down")
        launch = {"id": args[0], **kwargs}
        self.launches.append(launch)
        return launch

    def add_launch_item(self, launch_id, item_id, **kwargs):
        if self.fail_on == "add_launch_item":
            raise RuntimeError("write failed")
        self.items.append({"launch_id": launch_id, "item_id": item_id, **kwargs})

    def update_launch_status(self, launch_id, **kwargs):
        if self.fail_on == "update_launch_status":
            raise RuntimeError("status failed")
        self.status_updates.append({"launch_id": launch_id, **kwargs})


def context(**overrides):
    base = {
        "workspace_id": "workspace_1",
        "created_by": "user_1",
        "user_id": "user_1",
        "account": {"id": "act_1", "name": "Account", "access_token": "nope"},
        "page": {"id": "page_1", "name": "Page", "page_access_token": "nope"},
        "adset": {"id": "adset_1", "name": "Ad Set"},
        "template": {"id": "template_1", "name": "Template"},
        "ad_copy": {
            "primary_text": "Primary",
            "headline": "Headline",
            "description": "Description",
            "access_token": "nope",
        },
        "destination": {
            "web_link": "https://example.com",
            "cta_type": "LEARN_MORE",
            "url_tags": "utm_source=bulk",
        },
        "source": {
            "filename": "creative.mp4",
            "source_type": "local",
            "source_file_id": "file_1",
            "media_type": "video",
            "mime_type": "video/mp4",
            "file_data": b"nope",
        },
        "metadata": {"source": "unit-test", "access_token": "nope"},
    }
    base.update(overrides)
    return base


class LaunchHistoryRecorderTest(unittest.TestCase):
    def test_single_success_records_one_succeeded_item(self):
        repo = FakeLaunchRepository()
        recorder = LaunchHistoryRecorder(repo)

        result = recorder.record_single_upload(
            "launch_1",
            context(mode="single"),
            {
                "success": True,
                "asset_id": "asset_1",
                "ad_id": "ad_1",
                "preview_id": "preview_1",
                "preview_url": "https://example.com/preview",
                "ad_name": "Ad 1",
            },
        )

        self.assertTrue(result["recorded"])
        self.assertEqual(len(repo.launches), 1)
        self.assertEqual(len(repo.items), 1)
        item = repo.items[0]
        self.assertEqual(item["planned"]["row_kind"], "ad")
        self.assertEqual(item["planned"]["planned_ad_name"], "Ad 1")
        self.assertEqual(item["result"]["meta_asset_id"], "asset_1")
        self.assertEqual(item["result"]["ad_id"], "ad_1")
        self.assertEqual(item["result"]["preview_id"], "preview_1")
        self.assertEqual(item["result"]["preview_url"], "https://example.com/preview")
        self.assertEqual(item["runtime"]["status"], "succeeded")
        self.assertFalse(item["runtime"]["retryable"])
        self.assertEqual(repo.status_updates[0]["status"], "succeeded")
        self.assertEqual(repo.status_updates[0]["counts"]["succeeded"], 1)

    def test_single_warning_records_failed_item_with_warning_summary(self):
        repo = FakeLaunchRepository()
        recorder = LaunchHistoryRecorder(repo)

        recorder.record_single_upload(
            "launch_1",
            context(mode="single"),
            {
                "success": True,
                "asset_id": "video_1",
                "ad_id": None,
                "warning": "Video uploaded but processing timed out. Please try creating the ad manually later.",
            },
        )

        item = repo.items[0]
        self.assertEqual(item["runtime"]["status"], "failed")
        self.assertTrue(item["runtime"]["retryable"])
        self.assertIn("timed out", item["runtime"]["error"]["message"])
        self.assertEqual(repo.status_updates[0]["status"], "failed")
        self.assertIn("timed out", repo.status_updates[0]["warning_summary"])

    def test_preview_url_does_not_create_preview_id(self):
        repo = FakeLaunchRepository()
        recorder = LaunchHistoryRecorder(repo)

        recorder.record_single_upload(
            "launch_1",
            context(mode="single"),
            {
                "success": True,
                "asset_id": "asset_1",
                "ad_id": "ad_1",
                "preview_url": "https://example.com/preview",
            },
        )

        self.assertEqual(repo.items[0]["result"]["preview_url"], "https://example.com/preview")
        self.assertNotIn("preview_id", repo.items[0]["result"])

    def test_batch_records_canonical_row_order_and_kinds(self):
        repo = FakeLaunchRepository()
        recorder = LaunchHistoryRecorder(repo)
        job = {
            "id": "job_1",
            "status": "completed",
            "placement_ads": [
                {
                    "ad_id": "placement_ad_1",
                    "type": "placement_customized",
                    "base_name": "Placement Group",
                    "asset_count": 2,
                    "placements": ["9:16", "1:1"],
                }
            ],
            "created_ads": [
                {
                    "ad_id": "placement_ad_1",
                    "type": "placement_customized",
                    "base_name": "Placement Group",
                },
                {"ad_id": "dynamic_ad_1", "type": "dynamic", "asset_count": 4},
                {"ad_id": "ad_2", "type": "individual", "asset": "creative_2.jpg"},
            ],
            "skipped_assets": ["overflow_11.jpg"],
            "errors": ["Unsupported file type: bad.txt"],
        }

        result = recorder.record_batch_upload(job, context())

        self.assertTrue(result["recorded"])
        self.assertEqual(result["items"], 5)
        self.assertEqual([item["row_index"] for item in repo.items], [0, 1, 2, 3, 4])
        self.assertEqual(
            [item["planned"]["row_kind"] for item in repo.items],
            ["placement_customized_ad", "dynamic_ad", "ad", "skipped_asset", "error"],
        )
        self.assertEqual(repo.items[0]["planned"]["placement"]["placements"], ["9:16", "1:1"])
        self.assertEqual(repo.items[1]["planned"]["dynamic"]["asset_count"], 4)
        self.assertEqual(repo.items[3]["runtime"]["status"], "skipped")
        # Phase 7 (#15): recorded launch_status now reflects the status actually
        # posted to Meta, not a fixed 'paused'. Placement ads post PAUSED; standard
        # and dynamic ads post ACTIVE.
        self.assertEqual(
            [item["planned"]["launch_status"] for item in repo.items],
            ["paused", "active", "active", "paused", "paused"],
        )
        self.assertEqual(repo.items[4]["runtime"]["status"], "failed")
        self.assertFalse(repo.items[4]["runtime"]["retryable"])
        self.assertEqual(repo.status_updates[0]["status"], "partial_success")
        self.assertEqual(repo.status_updates[0]["counts"]["succeeded"], 3)
        self.assertEqual(repo.status_updates[0]["counts"]["skipped"], 1)
        self.assertEqual(repo.status_updates[0]["counts"]["failed"], 1)

    def test_batch_error_only_job_records_failed_error_row(self):
        repo = FakeLaunchRepository()
        recorder = LaunchHistoryRecorder(repo)

        recorder.record_batch_upload(
            {"id": "job_1", "status": "failed", "error": "No ads were created"},
            context(),
        )

        self.assertEqual(len(repo.items), 1)
        self.assertEqual(repo.items[0]["planned"]["row_kind"], "error")
        self.assertEqual(repo.items[0]["runtime"]["status"], "failed")
        self.assertEqual(repo.items[0]["runtime"]["error"]["message"], "No ads were created")
        self.assertEqual(repo.status_updates[0]["status"], "failed")

    def test_structured_error_preserves_codes_and_retryable(self):
        repo = FakeLaunchRepository()
        recorder = LaunchHistoryRecorder(repo)
        job = {
            "id": "job_1",
            "errors": [
                {
                    "message": "Rate limit",
                    "code": 17,
                    "error_subcode": 2446079,
                    "retryable": True,
                }
            ],
        }

        recorder.record_batch_upload(job, context())

        error = repo.items[0]["runtime"]["error"]
        self.assertEqual(error["message"], "Rate limit")
        self.assertEqual(error["code"], 17)
        self.assertEqual(error["subcode"], 2446079)
        self.assertTrue(repo.items[0]["runtime"]["retryable"])

    def test_context_is_whitelisted_and_does_not_copy_tokens_or_raw_bytes(self):
        repo = FakeLaunchRepository()
        recorder = LaunchHistoryRecorder(repo)

        recorder.record_single_upload(
            "launch_1",
            context(),
            {"success": True, "asset_id": "asset_1", "ad_id": "ad_1"},
        )

        launch = repo.launches[0]
        item = repo.items[0]
        self.assertNotIn("access_token", str(launch))
        self.assertNotIn("page_access_token", str(item))
        self.assertNotIn("file_data", str(item))
        self.assertNotIn("nope", str(item))
        self.assertEqual(item["planned"]["account"], {"id": "act_1", "name": "Account"})
        self.assertEqual(item["planned"]["source"]["source_file_id"], "file_1")

    def test_idempotency_keys_are_deterministic(self):
        repo = FakeLaunchRepository()
        recorder = LaunchHistoryRecorder(repo)

        recorder.record_batch_upload(
            {
                "id": "job_1",
                "created_ads": [{"ad_id": "ad_1", "type": "individual", "asset": "Creative One.jpg"}],
            },
            context(),
        )

        item = repo.items[0]
        self.assertEqual(item["item_id"], "item-0000-ad-creative-one-jpg")
        self.assertEqual(item["idempotency_key"], "job_1:0:ad:creative-one-jpg")

    def test_repository_failures_are_best_effort(self):
        repo = FakeLaunchRepository(fail_on="add_launch_item")
        recorder = LaunchHistoryRecorder(repo)

        result = recorder.record_single_upload(
            "launch_1",
            context(),
            {"success": True, "asset_id": "asset_1", "ad_id": "ad_1"},
        )

        self.assertFalse(result["recorded"])
        self.assertIn("write failed", result["error"])

    def test_recorder_has_no_firebase_sdk_import(self):
        tree = ast.parse(Path("persistence/launch_history_recorder.py").read_text())
        imported_modules = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported_modules.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported_modules.add(node.module)

        self.assertNotIn("firebase_admin", imported_modules)
        self.assertNotIn("google.cloud.firestore", imported_modules)


if __name__ == "__main__":
    unittest.main(verbosity=2)
