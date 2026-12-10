import base64
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from starlette.datastructures import State
from starlette.middleware.sessions import SessionMiddleware

import app_simple
import commercial_access
from session_manager import FileSessionStore, SessionEncryptionUnavailable, _build_cipher


class FakeCipher:
    def encrypt(self, value: bytes) -> bytes:
        return b"sealed:" + base64.urlsafe_b64encode(value)

    def decrypt(self, value: bytes) -> bytes:
        if not value.startswith(b"sealed:"):
            raise ValueError("not sealed")
        return base64.urlsafe_b64decode(value[len(b"sealed:"):])


class CommercialFoundationsTest(unittest.TestCase):
    def test_session_cookie_is_decoded_before_commercial_route_authorization(self):
        middleware = app_simple.app.user_middleware
        session_index = next(
            index for index, item in enumerate(middleware)
            if item.cls is SessionMiddleware
        )
        commercial_boundary_index = next(
            index for index, item in enumerate(middleware)
            if item.options.get("dispatch") is app_simple.enforce_commercial_route_boundary
        )

        self.assertLess(session_index, commercial_boundary_index)

    def test_session_store_encrypts_sensitive_values_on_disk_and_loads_plain_values(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "sessions.json"
            store = FileSessionStore(str(path), cipher=FakeCipher())
            store.set(
                "session_1",
                {
                    "access_token": "meta-secret",
                    "pages_cache": [{"id": "page_1", "access_token": "page-secret"}],
                    "account_id": "act_1",
                },
            )

            raw = json.loads(path.read_text())
            raw_text = json.dumps(raw)
            self.assertNotIn("meta-secret", raw_text)
            self.assertNotIn("page-secret", raw_text)
            self.assertIn("enc:v1:", raw_text)

            loaded = FileSessionStore(str(path), cipher=FakeCipher())
            data = loaded.get("session_1")
            self.assertEqual(data["access_token"], "meta-secret")
            self.assertEqual(data["pages_cache"][0]["access_token"], "page-secret")
            self.assertEqual(data["account_id"], "act_1")

    def test_production_session_encryption_requires_secret(self):
        with patch.dict(os.environ, {"RAILWAY_ENVIRONMENT": "production"}, clear=True):
            with self.assertRaises(SessionEncryptionUnavailable):
                _build_cipher()

    def test_public_trust_pages_are_available_without_authentication(self):
        client = TestClient(app_simple.app)

        pages = [
            ("/privacy", "does not sell user data"),
            ("/security", "Meta OAuth state is verified"),
        ]
        for path, expected in pages:
            with self.subTest(path=path):
                response = client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertIn(expected, response.text)

    def test_archived_job_status_restores_from_launch_history_repository(self):
        class FakeRepository:
            def get_launch(self, launch_id):
                if launch_id != "job_1":
                    return None
                return {
                    "id": "job_1",
                    "workspace_id": "default",
                    "created_by": "user_1",
                    "mode": "batch",
                    "status": "succeeded",
                    "counts": {"total": 1, "succeeded": 1},
                    "account": {"id": "act_1"},
                    "page": {"id": "page_1"},
                    "adset": {"id": "adset_1"},
                    "template": {"id": "template_1"},
                }

            def list_launch_items(self, launch_id):
                return [
                    {
                        "id": "item_1",
                        "launch_id": launch_id,
                        "row_index": 0,
                        "planned": {
                            "row_kind": "ad",
                            "planned_ad_name": "creative",
                            "source": {"filename": "creative.jpg"},
                        },
                        "result": {"ad_id": "ad_1"},
                        "runtime": {"status": "succeeded"},
                    }
                ]

        request = type("Request", (), {"app": type("App", (), {"state": State()})()})()
        request.app.state.launch_history_repository = FakeRepository()

        restored = app_simple._archived_job_status(request, "job_1")

        self.assertEqual(restored["status"], "completed")
        self.assertEqual(restored["total"], 1)
        self.assertEqual(restored["created_ads"][0]["ad_id"], "ad_1")
        self.assertTrue(restored["launch_history_restored"])

    def test_commercial_access_blocks_inactive_workspace_writes(self):
        request = object()
        env = {
            "ATLAS_WORKSPACE_STATUS": "past_due",
            "ATLAS_ACCESS_MODE": "open",
        }
        with self.assertRaises(Exception) as ctx:
            commercial_access.require_workspace_access(request, capability="write", env=env)

        self.assertEqual(ctx.exception.status_code, 402)
        self.assertIn("Workspace billing is not active", ctx.exception.detail)

    def test_invite_mode_requires_the_shared_identity_directory(self):
        request = object()
        env = {
            "ATLAS_ACCESS_MODE": "invite",
        }

        with patch.object(commercial_access, "get_session_data", side_effect=lambda _request, key, default=None: {
            "meta_user_id": "meta_1",
            "workspace_id": "workspace_1",
        }.get(key, default)):
            with self.assertRaises(Exception) as ctx:
                commercial_access.require_workspace_access(request, capability="read", env=env)

        self.assertEqual(ctx.exception.status_code, 503)
        self.assertIn("temporarily unavailable", ctx.exception.detail)

    def test_explicit_production_public_access_requires_meta_and_never_grants_billing(self):
        env = {
            "ENVIRONMENT": "production",
            "COMMERCIAL_PUBLIC_ACCESS_ENABLED": "true",
            "ATLAS_WORKSPACE_ID": "examplehq",
            "ATLAS_WORKSPACE_NAME": "Example Co",
            "ATLAS_WORKSPACE_STATUS": "active",
            "ATLAS_DEFAULT_ROLE": "operator",
        }

        with patch.object(
            commercial_access,
            "get_session_data",
            side_effect=lambda _request, key, default=None: default,
        ):
            anonymous = commercial_access.resolve_request_access(object(), env)

        self.assertFalse(anonymous.capabilities["identity"])
        self.assertFalse(anonymous.capabilities["product_read"])

        session = {
            "access_token": "meta-token",
            "meta_user_id": "meta-public-user",
        }
        with patch.object(
            commercial_access,
            "get_session_data",
            side_effect=lambda _request, key, default=None: session.get(key, default),
        ):
            authenticated = commercial_access.resolve_request_access(object(), env)

        self.assertEqual(authenticated.workspace_id, "examplehq")
        self.assertEqual(authenticated.access_mode, "open")
        self.assertEqual(authenticated.role, "operator")
        self.assertTrue(authenticated.capabilities["identity"])
        self.assertTrue(authenticated.capabilities["product_read"])
        self.assertTrue(authenticated.capabilities["launch_write"])
        self.assertFalse(authenticated.capabilities["billing_recovery"])
        self.assertFalse(authenticated.capabilities["commercial_owner"])

    def test_workspace_status_payload_is_sanitized(self):
        request = object()
        env = {
            "ATLAS_WORKSPACE_ID": "workspace_1",
            "ATLAS_WORKSPACE_NAME": "Client Workspace",
            "ATLAS_WORKSPACE_PLAN": "managed",
            "ATLAS_WORKSPACE_STATUS": "active",
            "ATLAS_ACCESS_MODE": "open",
            "ATLAS_VIEWER_META_USER_IDS": "meta_1",
        }
        with patch.object(commercial_access, "get_session_data", side_effect=lambda _request, key, default=None: {
            "access_token": "secret-token",
            "meta_user_id": "meta_1",
            "workspace_id": "workspace_1",
        }.get(key, default)):
            payload = commercial_access.workspace_status_payload(request, env)

        self.assertEqual(payload["workspace_id"], "workspace_1")
        self.assertEqual(payload["role"], "viewer")
        self.assertTrue(payload["access_allowed"])
        self.assertFalse(payload["can_launch"])
        self.assertNotIn("access_token", payload)

    def test_workspace_status_includes_seats_and_billing_permission(self):
        request = object()
        env = {
            "ATLAS_WORKSPACE_STATUS": "active",
            "ATLAS_ACCESS_MODE": "open",
            "ATLAS_OWNER_META_USER_IDS": "meta_1",
            "ATLAS_SEAT_COUNT": "3",
            "ATLAS_SEAT_LIMIT": "5",
        }
        with patch.object(commercial_access, "get_session_data", side_effect=lambda _request, key, default=None: {
            "access_token": "token",
            "meta_user_id": "meta_1",
            "workspace_id": "default",
        }.get(key, default)):
            payload = commercial_access.workspace_status_payload(request, env)

        self.assertEqual(payload["seat_count"], 3)
        self.assertEqual(payload["seat_limit"], 5)
        self.assertTrue(payload["can_manage_billing"])



if __name__ == "__main__":
    unittest.main(verbosity=2)
