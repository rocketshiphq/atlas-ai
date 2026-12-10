import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import app_simple
import commercial_access
from persistence.workspaces import FirestoreWorkspaceRepository, LastOwnerError
from tests.fake_firestore import TransactionalFakeFirestore
from tests.test_firestore_launch_repository import FakeFirestoreClient


class WorkspacePersistenceTest(unittest.TestCase):
    def setUp(self):
        self.client = FakeFirestoreClient()
        self.repository = FirestoreWorkspaceRepository(self.client)
        self.previous_repository = getattr(app_simple.app.state, "workspace_repository", None)
        app_simple.app.state.workspace_repository = self.repository

    def tearDown(self):
        if self.previous_repository is None:
            if hasattr(app_simple.app.state, "workspace_repository"):
                delattr(app_simple.app.state, "workspace_repository")
        else:
            app_simple.app.state.workspace_repository = self.previous_repository

    def test_repository_persists_workspace_members_and_validates_roles(self):
        workspace = self.repository.upsert_workspace(
            "workspace_1",
            name="Client Co",
            access_mode="invite",
            seat_limit=2,
            seat_count=1,
        )
        member = self.repository.upsert_member(
            "workspace_1",
            "meta_1",
            role="owner",
            name="Owner",
            created_by="system",
        )

        self.assertEqual(workspace["name"], "Client Co")
        self.assertEqual(member["role"], "owner")
        self.assertEqual(self.repository.active_member_count("workspace_1"), 1)
        self.assertEqual(self.repository.get_member("workspace_1", "meta_1")["name"], "Owner")
        self.assertEqual(self.repository.get_workspace("workspace_1")["seat_count"], 1)

        with self.assertRaises(ValueError):
            self.repository.upsert_member(
                "workspace_1",
                "meta_2",
                role="superuser",
                name="Bad",
                created_by="system",
            )

    def test_commercial_access_uses_persisted_member_role_in_invite_mode(self):
        self.repository.upsert_workspace(
            "workspace_1",
            name="Client Co",
            access_mode="invite",
            seat_limit=2,
            seat_count=2,
        )
        self.repository.upsert_member("workspace_1", "meta_2", role="operator", name="Operator")
        self.client.collection("identities").document("meta_2").set({
            "meta_user_id": "meta_2",
            "workspace_id": "workspace_1",
            "role": "operator",
            "status": "active",
        })

        request = type(
            "Request",
            (),
            {"app": app_simple.app},
        )()
        env = {
            "ATLAS_WORKSPACE_ID": "workspace_1",
            "ATLAS_ACCESS_MODE": "invite",
            "ATLAS_WORKSPACE_STATUS": "active",
        }
        with patch.object(commercial_access, "get_session_data", side_effect=lambda _request, key, default=None: {
            "access_token": "token",
            "meta_user_id": "meta_2",
            "workspace_id": "workspace_1",
        }.get(key, default)):
            payload = commercial_access.workspace_status_payload(request, env)

        self.assertTrue(payload["access_allowed"])
        self.assertEqual(payload["role"], "operator")
        self.assertTrue(payload["can_launch"])

    def test_workspace_admin_get_never_bootstraps_environment_workspace(self):
        client = TestClient(app_simple.app)
        env = {
            "ATLAS_WORKSPACE_ID": "workspace_1",
            "ATLAS_WORKSPACE_NAME": "Client Co",
            "ATLAS_ACCESS_MODE": "open",
            "ATLAS_OWNER_META_USER_IDS": "meta_owner",
            "ATLAS_SEAT_LIMIT": "2",
            "ATLAS_SEAT_COUNT": "1",
        }
        with patch.dict(os.environ, env, clear=False), patch.object(
            commercial_access,
            "get_session_data",
            side_effect=lambda _request, key, default=None: {
                "access_token": "token",
                "meta_user_id": "meta_owner",
                "workspace_id": "workspace_1",
            }.get(key, default),
        ):
            response = client.get("/api/workspace/admin")
            self.assertEqual(response.status_code, 404)
            self.assertIsNone(self.repository.get_workspace("workspace_1"))

    def test_workspace_admin_keeps_at_least_one_owner(self):
        self.repository = FirestoreWorkspaceRepository(TransactionalFakeFirestore())
        app_simple.app.state.workspace_repository = self.repository
        self.repository.upsert_workspace("workspace_1", name="Client Co", access_mode="invite")
        self.repository.upsert_member("workspace_1", "meta_owner", role="owner")

        with self.assertRaises(LastOwnerError):
            self.repository.mutate_member(
                "workspace_1",
                actor_meta_user_id="meta_owner",
                target_meta_user_id="meta_owner",
                remove=True,
            )

if __name__ == "__main__":
    unittest.main(verbosity=2)
