import ast
import csv
import io
import unittest
from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from app_simple import app
from persistence.launch_history_service import CSV_COLUMNS


class FakeLaunchHistoryRepository:
    def __init__(self):
        self.launches = {}
        self.items = {}
        self.last_list_kwargs = None

    def add_launch(self, launch):
        self.launches[launch["id"]] = launch

    def add_item(self, launch_id, item):
        self.items.setdefault(launch_id, []).append(item)

    def list_launches(self, **kwargs):
        self.last_list_kwargs = kwargs
        workspace_id = kwargs["workspace_id"]
        status = kwargs.get("status")
        account_id = kwargs.get("account_id")
        mode = kwargs.get("mode")
        limit = kwargs["limit"]

        launches = [
            launch
            for launch in self.launches.values()
            if launch.get("workspace_id") == workspace_id
        ]
        if status:
            launches = [launch for launch in launches if launch.get("status") == status]
        if account_id:
            launches = [
                launch
                for launch in launches
                if launch.get("account", {}).get("id") == account_id
            ]
        if mode:
            launches = [launch for launch in launches if launch.get("mode") == mode]
        launches.sort(key=lambda launch: launch["created_at"], reverse=True)
        return launches[:limit]

    def get_launch(self, launch_id):
        return self.launches.get(launch_id)

    def list_launch_items(self, launch_id):
        return sorted(
            self.items.get(launch_id, []),
            key=lambda item: item["row_index"],
        )


def make_launch(launch_id="launch_1", status="planned"):
    return {
        "id": launch_id,
        "schema_version": 1,
        "workspace_id": "default",
        "created_by": "user_1",
        "user_id": "user_1",
        "mode": "batch",
        "status": status,
        "account": {"id": "act_1", "name": "Account"},
        "page": {"id": "page_1", "name": "Page"},
        "adset": {"id": "adset_1", "name": "Ad Set"},
        "template": {"id": "template_1", "name": "Template"},
        "counts": {"total": 1, "planned": 1, "succeeded": 0, "failed": 0},
        "warning_summary": None,
        "error_summary": None,
        "source_launch_id": None,
        "created_at": datetime(2026, 5, 20, 10, 0, tzinfo=timezone.utc),
        "updated_at": datetime(2026, 5, 20, 10, 5, tzinfo=timezone.utc),
        "started_at": None,
        "completed_at": None,
    }


def make_item(item_id="item_1", row_index=0):
    return {
        "id": item_id,
        "launch_id": "launch_1",
        "schema_version": 1,
        "row_index": row_index,
        "source_row_id": "row_1",
        "source_file_id": "drive_1",
        "source_launch_id": None,
        "source_item_id": None,
        "idempotency_key": f"launch_1:{row_index}",
        "planned": {
            "planned_ad_name": "Ad Row 1",
            "account": {"id": "act_1", "name": "Account"},
            "page": {"id": "page_1", "name": "Page"},
            "adset": {"id": "adset_1", "name": "Ad Set"},
            "template": {"id": "template_1", "name": "Template"},
            "source": {
                "source_type": "google_drive",
                "filename": "creative_916.mp4",
                "file_id": "drive_1",
            },
            "copy": {
                "primary_text": "Primary text",
                "headline": "Headline",
                "description": None,
            },
            "destination": {
                "web_link": "https://example.com",
                "cta_type": "LEARN_MORE",
                "url_tags": "utm_source=bulk",
            },
            "placement": {"positions": ["reels"], "aspect": "9:16"},
            "dynamic": {
                "assets": [
                    {"id": "asset_a", "type": "image"},
                    {"id": "asset_b", "type": "video"},
                ]
            },
            "launch_status": "paused",
        },
        "result": {
            "meta_asset_id": "asset_1",
            "image_hash": None,
            "video_id": "video_1",
            "creative_id": "creative_1",
            "ad_id": "ad_1",
            "post_id": None,
            "preview_url": "https://fb.example/preview",
            "preview_id": "preview_1",
        },
        "runtime": {
            "status": "succeeded",
            "attempt_count": 1,
            "last_attempt_at": datetime(2026, 5, 20, 10, 3, tzinfo=timezone.utc),
            "next_retry_at": None,
            "started_at": datetime(2026, 5, 20, 10, 1, tzinfo=timezone.utc),
            "completed_at": datetime(2026, 5, 20, 10, 4, tzinfo=timezone.utc),
            "error": None,
            "retryable": False,
            "attempts": [],
        },
        "created_at": datetime(2026, 5, 20, 10, 0, tzinfo=timezone.utc),
        "updated_at": datetime(2026, 5, 20, 10, 4, tzinfo=timezone.utc),
    }


class LaunchHistoryApiTest(unittest.TestCase):
    def setUp(self):
        self.previous_repository = getattr(app.state, "launch_history_repository", None)
        self.had_repository = hasattr(app.state, "launch_history_repository")
        self.repository = FakeLaunchHistoryRepository()
        app.state.launch_history_repository = self.repository
        self.client = TestClient(app)

    def tearDown(self):
        if self.had_repository:
            app.state.launch_history_repository = self.previous_repository
        else:
            if hasattr(app.state, "launch_history_repository"):
                delattr(app.state, "launch_history_repository")

    def test_unconfigured_repository_returns_503(self):
        delattr(app.state, "launch_history_repository")

        response = self.client.get("/api/launches")

        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.json()["detail"],
            "Launch history storage is not configured yet.",
        )

    def test_list_launches_returns_envelope_and_filters(self):
        self.repository.add_launch(make_launch("launch_old"))
        new_launch = make_launch("launch_new", status="succeeded")
        new_launch["created_at"] = datetime(2026, 5, 20, 11, 0, tzinfo=timezone.utc)
        self.repository.add_launch(new_launch)

        response = self.client.get(
            "/api/launches",
            params={
                "status": "succeeded",
                "account_id": "act_1",
                "mode": "batch",
                "limit": 10,
            },
        )

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["limit"], 10)
        self.assertEqual(body["workspace_id"], "default")
        self.assertEqual(body["filters"]["status"], "succeeded")
        self.assertEqual([launch["id"] for launch in body["launches"]], ["launch_new"])
        self.assertEqual(self.repository.last_list_kwargs["limit"], 10)

    def test_list_launches_rejects_invalid_status_and_limit(self):
        invalid_status = self.client.get("/api/launches", params={"status": "done"})
        self.assertEqual(invalid_status.status_code, 400)
        self.assertIn("status must be one of", invalid_status.json()["detail"])

        invalid_limit = self.client.get("/api/launches", params={"limit": 101})
        self.assertEqual(invalid_limit.status_code, 422)

    def test_detail_returns_launch_envelope(self):
        self.repository.add_launch(make_launch("launch_1"))

        response = self.client.get("/api/launches/launch_1")

        self.assertEqual(response.status_code, 200)
        launch = response.json()["launch"]
        self.assertEqual(launch["id"], "launch_1")
        self.assertEqual(launch["account"]["id"], "act_1")
        self.assertEqual(launch["created_at"], "2026-05-20T10:00:00+00:00")

    def test_missing_launch_returns_404_for_detail_items_and_export(self):
        for path in [
            "/api/launches/missing",
            "/api/launches/missing/items",
            "/api/launches/missing/export.csv",
        ]:
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 404)
                self.assertEqual(response.json()["detail"], "Launch not found")

    def test_items_return_stable_order_and_preserve_sections(self):
        self.repository.add_launch(make_launch("launch_1"))
        self.repository.add_item("launch_1", make_item("item_2", 2))
        self.repository.add_item("launch_1", make_item("item_1", 1))

        response = self.client.get("/api/launches/launch_1/items")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["launch_id"], "launch_1")
        self.assertEqual([item["id"] for item in body["items"]], ["item_1", "item_2"])
        first = body["items"][0]
        self.assertEqual(first["planned_ad_name"], "Ad Row 1")
        self.assertEqual(first["meta_ad_id"], "ad_1")
        self.assertIn("planned", first)
        self.assertIn("result", first)
        self.assertIn("runtime", first)
        self.assertEqual(first["planned"]["placement"]["aspect"], "9:16")

    def test_existing_launch_with_no_items_returns_empty_items_and_header_csv(self):
        self.repository.add_launch(make_launch("launch_1"))

        items_response = self.client.get("/api/launches/launch_1/items")
        export_response = self.client.get("/api/launches/launch_1/export.csv")

        self.assertEqual(items_response.status_code, 200)
        self.assertEqual(items_response.json(), {"launch_id": "launch_1", "items": []})
        self.assertEqual(export_response.status_code, 200)
        self.assertEqual(export_response.text, ",".join(CSV_COLUMNS) + "\r\n")

    def test_csv_export_uses_documented_order_and_deterministic_cells(self):
        self.repository.add_launch(make_launch("launch_1"))
        item = make_item("item_1", 0)
        self.repository.add_item("launch_1", item)

        response = self.client.get("/api/launches/launch_1/export.csv")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "text/csv; charset=utf-8")
        self.assertIn(
            'attachment; filename="launch-launch_1.csv"',
            response.headers["content-disposition"],
        )
        self.assertIn(
            "filename*=UTF-8''launch-launch_1.csv",
            response.headers["content-disposition"],
        )

        reader = csv.DictReader(io.StringIO(response.text))
        self.assertEqual(reader.fieldnames, CSV_COLUMNS)
        rows = list(reader)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["launch_id"], "launch_1")
        self.assertEqual(row["item_id"], "item_1")
        self.assertEqual(row["status"], "succeeded")
        self.assertEqual(row["description"], "")
        self.assertEqual(row["retryable"], "false")
        self.assertEqual(row["dynamic_asset_count"], "2")
        self.assertEqual(row["placement"], '{"aspect":"9:16","positions":["reels"]}')
        self.assertEqual(row["image_hash"], "")
        self.assertEqual(row["preview_url"], "https://fb.example/preview")
        self.assertEqual(row["preview_id"], "preview_1")
        self.assertEqual(reader.fieldnames[-1], "preview_id")
        self.assertEqual(row["completed_at"], "2026-05-20T10:04:00+00:00")

    def test_csv_export_preserves_literal_text_and_json(self):
        literals = {
            "primary_text": "=Seasonal copy",
            "headline": " \t+Spring",
            "description": "\ufeff@Attribution",
        }
        self.repository.add_launch(make_launch())
        item = make_item(row_index=-1)
        item["planned"]["copy"] = literals
        item["planned"]["planned_ad_name"] = "-Spring"
        item["planned"]["source"]["filename"] = 'First\rSecond\n"Third", fourth'
        self.repository.add_item("launch_1", item)

        csv_response = self.client.get("/api/launches/launch_1/export.csv")
        json_response = self.client.get("/api/launches/launch_1/items")

        self.assertEqual(csv_response.status_code, 200)
        rows = list(csv.DictReader(io.StringIO(csv_response.text, newline="")))
        self.assertEqual(len(rows), 1)
        for column, value in literals.items():
            self.assertEqual(rows[0][column], "'" + value)
        self.assertEqual(rows[0]["planned_ad_name"], "'-Spring")
        self.assertEqual(rows[0]["source_name"], item["planned"]["source"]["filename"])
        self.assertEqual(rows[0]["row_index"], "-1")
        self.assertEqual(json_response.status_code, 200)
        self.assertEqual(json_response.json()["items"][0]["planned"]["copy"], literals)

    def test_csv_export_leaves_preview_id_blank_without_recorded_id(self):
        self.repository.add_launch(make_launch("launch_1"))
        item = make_item("item_1", 0)
        item["result"].pop("preview_id")
        self.repository.add_item("launch_1", item)

        response = self.client.get("/api/launches/launch_1/export.csv")

        self.assertEqual(response.status_code, 200)
        row = next(csv.DictReader(io.StringIO(response.text)))
        self.assertEqual(row["preview_url"], "https://fb.example/preview")
        self.assertEqual(row["preview_id"], "")

    def test_launch_history_modules_have_no_firebase_sdk_import(self):
        for path in [
            Path("routes/launch_history.py"),
            Path("persistence/launch_history_service.py"),
        ]:
            with self.subTest(path=str(path)):
                tree = ast.parse(path.read_text())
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
