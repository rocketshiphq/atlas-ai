import ast
import unittest
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path

from persistence.firestore_launches import (
    DEFAULT_WORKSPACE_ID,
    FirestoreLaunchRepository,
)


class FakeSnapshot:
    def __init__(self, exists, data=None):
        self.exists = exists
        self._data = deepcopy(data) if data is not None else None

    def to_dict(self):
        return deepcopy(self._data)


class FakeDocumentReference:
    def __init__(self, db, path):
        self.db = db
        self.path = tuple(path)

    def set(self, data):
        self.db.documents[self.path] = deepcopy(data)

    def update(self, updates):
        if self.path not in self.db.documents:
            raise KeyError(f"document not found: {self.path}")

        current = self.db.documents[self.path]
        for field_path, value in updates.items():
            _set_path(current, field_path, value)
        self.db.documents[self.path] = current

    def get(self):
        if self.path not in self.db.documents:
            return FakeSnapshot(False)
        return FakeSnapshot(True, self.db.documents[self.path])

    def collection(self, name):
        return FakeCollectionReference(self.db, self.path + (name,))


class FakeCollectionReference:
    def __init__(self, db, path):
        self.db = db
        self.path = tuple(path)

    def document(self, document_id):
        return FakeDocumentReference(self.db, self.path + (document_id,))

    def where(self, field_path, operator, expected):
        return FakeQuery(
            self.db,
            self.path,
            filters=[(field_path, operator, expected)],
        )

    def order_by(self, field_path, direction="ASCENDING"):
        return FakeQuery(self.db, self.path).order_by(field_path, direction=direction)

    def stream(self):
        return FakeQuery(self.db, self.path).stream()


class FakeQuery:
    def __init__(self, db, collection_path, filters=None, ordering=None, max_items=None):
        self.db = db
        self.collection_path = tuple(collection_path)
        self.filters = filters or []
        self.ordering = ordering
        self.max_items = max_items

    def where(self, field_path, operator, expected):
        return FakeQuery(
            self.db,
            self.collection_path,
            filters=self.filters + [(field_path, operator, expected)],
            ordering=self.ordering,
            max_items=self.max_items,
        )

    def order_by(self, field_path, direction="ASCENDING"):
        return FakeQuery(
            self.db,
            self.collection_path,
            filters=self.filters,
            ordering=(field_path, direction),
            max_items=self.max_items,
        )

    def limit(self, max_items):
        return FakeQuery(
            self.db,
            self.collection_path,
            filters=self.filters,
            ordering=self.ordering,
            max_items=max_items,
        )

    def stream(self):
        documents = []
        for path, data in self.db.documents.items():
            if len(path) != len(self.collection_path) + 1:
                continue
            if path[: len(self.collection_path)] != self.collection_path:
                continue
            if self._matches(data):
                documents.append((path[-1], deepcopy(data)))

        if self.ordering:
            field_path, direction = self.ordering
            reverse = str(direction).upper() == "DESCENDING"
            documents.sort(
                key=lambda item: _get_path(item[1], field_path),
                reverse=reverse,
            )

        if self.max_items is not None:
            documents = documents[: self.max_items]

        return [FakeSnapshot(True, data) for _, data in documents]

    def _matches(self, data):
        for field_path, operator, expected in self.filters:
            if operator != "==":
                raise NotImplementedError(operator)
            if _get_path(data, field_path) != expected:
                return False
        return True


class FakeFirestoreClient:
    def __init__(self):
        self.documents = {}

    def collection(self, name):
        return FakeCollectionReference(self, (name,))


def _set_path(document, field_path, value):
    parts = field_path.split(".")
    target = document
    for part in parts[:-1]:
        target = target.setdefault(part, {})
    target[parts[-1]] = deepcopy(value)


def _get_path(document, field_path):
    target = document
    for part in field_path.split("."):
        if not isinstance(target, dict):
            return None
        target = target.get(part)
    return target


def planned_payload(name="Launch Row 1"):
    return {
        "planned_ad_name": name,
        "account": {"id": "act_1", "name": "Account"},
        "page": {"id": "page_1", "name": "Page"},
        "adset": {"id": "adset_1", "name": "Ad Set"},
        "template": {"id": "template_1", "name": "Template"},
        "source": {
            "source_type": "local",
            "filename": "creative_916.mp4",
            "media_type": "video",
            "mime_type": "video/mp4",
        },
        "copy": {
            "primary_text": "Primary",
            "headline": "Headline",
            "description": "",
        },
        "destination": {
            "web_link": "https://example.com",
            "cta_type": "LEARN_MORE",
            "url_tags": "utm_source=bulk",
        },
        "placement": {"aspect": "9:16", "positions": ["reels"]},
        "dynamic": {},
        "launch_status": "paused",
    }


class FirestoreLaunchRepositoryTest(unittest.TestCase):
    def setUp(self):
        self.client = FakeFirestoreClient()
        self.repo = FirestoreLaunchRepository(self.client)

    def test_create_and_read_launch_summary(self):
        launch = self.repo.create_launch(
            "launch_1",
            workspace_id="workspace_1",
            created_by="user_1",
            mode="batch",
            account={"id": "act_1", "name": "Account"},
            page={"id": "page_1", "name": "Page"},
            adset={"id": "adset_1", "name": "Ad Set"},
            template={"id": "template_1", "name": "Template"},
            counts={"total": 2, "planned": 2},
        )

        self.assertEqual(launch["workspace_id"], "workspace_1")
        self.assertEqual(launch["created_by"], "user_1")
        self.assertEqual(launch["status"], "planned")
        self.assertEqual(launch["counts"]["total"], 2)
        self.assertEqual(launch["account"]["id"], "act_1")
        self.assertIsInstance(launch["created_at"], datetime)
        self.assertEqual(self.repo.get_launch("launch_1")["id"], "launch_1")

    def test_repository_has_no_hard_firebase_sdk_import(self):
        source = Path("persistence/firestore_launches.py").read_text()
        tree = ast.parse(source)
        imported_modules = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported_modules.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported_modules.add(node.module)

        self.assertNotIn("firebase_admin", imported_modules)
        self.assertNotIn("google.cloud.firestore", imported_modules)

    def test_list_launches_uses_workspace_filters_and_created_desc(self):
        old = self.repo.create_launch(
            "launch_old",
            workspace_id="workspace_1",
            created_by="user_1",
            mode="batch",
            account={"id": "act_1"},
        )
        new = self.repo.create_launch(
            "launch_new",
            workspace_id="workspace_1",
            created_by="user_1",
            mode="dynamic",
            account={"id": "act_1"},
        )
        self.repo.create_launch(
            "launch_other",
            workspace_id="workspace_2",
            created_by="user_2",
            mode="batch",
            account={"id": "act_1"},
        )
        self.assertLessEqual(old["created_at"], new["created_at"])

        launches = self.repo.list_launches(
            workspace_id="workspace_1",
            account_id="act_1",
            limit=10,
        )

        self.assertEqual([launch["id"] for launch in launches], ["launch_new", "launch_old"])
        self.assertTrue(all(launch["workspace_id"] == "workspace_1" for launch in launches))

    def test_add_items_lists_by_stable_row_index(self):
        self.repo.create_launch("launch_1", created_by="user_1")

        self.repo.add_launch_item(
            "launch_1",
            "item_2",
            row_index=2,
            source_row_id="sheet-row-2",
            idempotency_key="launch_1:2",
            planned=planned_payload("Second"),
        )
        self.repo.add_launch_item(
            "launch_1",
            "item_1",
            row_index=1,
            source_file_id="drive-file-1",
            planned=planned_payload("First"),
        )

        rows = self.repo.list_launch_items("launch_1")

        self.assertEqual([row["id"] for row in rows], ["item_1", "item_2"])
        self.assertEqual(rows[0]["planned"]["planned_ad_name"], "First")
        self.assertEqual(rows[0]["runtime"]["status"], "planned")
        self.assertEqual(rows[0]["idempotency_key"], "item_1")
        self.assertEqual(rows[1]["idempotency_key"], "launch_1:2")

    def test_update_item_runtime_preserves_planned_intent(self):
        self.repo.create_launch("launch_1", created_by="user_1")
        self.repo.add_launch_item(
            "launch_1",
            "item_1",
            row_index=0,
            planned=planned_payload("Original name"),
        )

        completed_at = datetime(2026, 5, 20, tzinfo=timezone.utc)
        updated = self.repo.update_launch_item_runtime(
            "launch_1",
            "item_1",
            status="succeeded",
            result={
                "meta_asset_id": "asset_1",
                "video_id": "video_1",
                "creative_id": "creative_1",
                "ad_id": "ad_1",
                "preview_url": "https://fb.example/preview",
            },
            attempt_count=1,
            last_attempt_at=completed_at,
            completed_at=completed_at,
        )

        self.assertEqual(updated["planned"]["planned_ad_name"], "Original name")
        self.assertEqual(updated["runtime"]["status"], "succeeded")
        self.assertEqual(updated["runtime"]["attempt_count"], 1)
        self.assertEqual(updated["result"]["ad_id"], "ad_1")
        self.assertEqual(updated["result"]["preview_url"], "https://fb.example/preview")

    def test_update_item_runtime_records_retryable_error(self):
        self.repo.create_launch("launch_1", created_by="user_1")
        self.repo.add_launch_item(
            "launch_1",
            "item_1",
            row_index=0,
            planned=planned_payload(),
        )

        updated = self.repo.update_launch_item_runtime(
            "launch_1",
            "item_1",
            status="failed",
            error={
                "message": "Rate limit",
                "code": 17,
                "subcode": 2446079,
            },
            retryable=True,
            attempt_count=2,
        )

        self.assertEqual(updated["runtime"]["status"], "failed")
        self.assertTrue(updated["runtime"]["retryable"])
        self.assertEqual(updated["runtime"]["error"]["code"], 17)

    def test_repeated_explicit_item_id_is_idempotent_replace(self):
        self.repo.create_launch("launch_1", created_by="user_1")

        self.repo.add_launch_item(
            "launch_1",
            "item_1",
            row_index=0,
            planned=planned_payload("Before"),
        )
        self.repo.add_launch_item(
            "launch_1",
            "item_1",
            row_index=0,
            planned=planned_payload("After"),
        )

        rows = self.repo.list_launch_items("launch_1")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["planned"]["planned_ad_name"], "After")

    def test_relaunch_lineage_fields_are_stored(self):
        self.repo.create_launch(
            "launch_retry",
            created_by="user_1",
            source_launch_id="launch_original",
        )
        item = self.repo.add_launch_item(
            "launch_retry",
            "item_retry",
            row_index=0,
            source_launch_id="launch_original",
            source_item_id="item_original",
            planned=planned_payload(),
            runtime={"attempt_count": 1, "status": "retrying"},
        )

        self.assertEqual(item["source_launch_id"], "launch_original")
        self.assertEqual(item["source_item_id"], "item_original")
        self.assertEqual(item["runtime"]["status"], "retrying")
        self.assertIn("attempts", item["runtime"])

    def test_bad_required_ids_and_statuses_raise(self):
        with self.assertRaisesRegex(ValueError, "launch_id is required"):
            self.repo.create_launch("", created_by="user_1")

        with self.assertRaisesRegex(ValueError, "created_by is required"):
            self.repo.create_launch("launch_1", created_by="")

        with self.assertRaisesRegex(ValueError, "status must be one of"):
            self.repo.create_launch("launch_1", created_by="user_1", status="done")

        self.repo.create_launch("launch_1", created_by="user_1")
        with self.assertRaisesRegex(ValueError, "row_index"):
            self.repo.add_launch_item(
                "launch_1",
                "item_1",
                row_index=-1,
                planned=planned_payload(),
            )

    def test_secret_fields_are_rejected_anywhere_nested(self):
        with self.assertRaisesRegex(ValueError, "secrets or tokens"):
            self.repo.create_launch(
                "launch_1",
                created_by="user_1",
                metadata={"nested": {"access_token": "secret"}},
            )

        self.repo.create_launch("launch_1", created_by="user_1")
        unsafe_plan = planned_payload()
        unsafe_plan["source"]["page_access_token"] = "secret"

        with self.assertRaisesRegex(ValueError, "secrets or tokens"):
            self.repo.add_launch_item(
                "launch_1",
                "item_1",
                row_index=0,
                planned=unsafe_plan,
            )

    def test_raw_file_payloads_are_rejected(self):
        self.repo.create_launch("launch_1", created_by="user_1")
        unsafe_plan = planned_payload()
        unsafe_plan["source"]["file_data"] = b"not for firestore"

        with self.assertRaisesRegex(ValueError, "raw file"):
            self.repo.add_launch_item(
                "launch_1",
                "item_1",
                row_index=0,
                planned=unsafe_plan,
            )

    def test_default_workspace_is_explicit(self):
        launch = self.repo.create_launch("launch_1", created_by="system")

        self.assertEqual(launch["workspace_id"], DEFAULT_WORKSPACE_ID)


if __name__ == "__main__":
    unittest.main(verbosity=2)
