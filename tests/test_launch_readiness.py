import base64
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient
from itsdangerous import TimestampSigner

import app_simple
from persistence.sessions import SessionConflictError


ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "templates" / "index.html"


class _StrictSessionStore:
    """Match Firestore's refusal to update a cookie-only session pointer."""

    def __init__(self):
        self.values = {}

    def get(self, session_id):
        return dict(self.values.get(session_id, {}))

    def set(self, session_id, data):
        self.values[session_id] = dict(data)

    def update(self, session_id, key, value):
        if session_id not in self.values:
            raise SessionConflictError("session is missing")
        self.values[session_id][key] = value

    def exists(self, session_id):
        return session_id in self.values


def _signed_session_cookie(session_id):
    payload = base64.b64encode(json.dumps({"session_id": session_id}).encode("utf-8"))
    return TimestampSigner(app_simple._required_session_secret()).sign(payload).decode("utf-8")


def _client_with_session_cookie(session_id):
    client = TestClient(app_simple.app, raise_server_exceptions=False)
    client.cookies.set("session", _signed_session_cookie(session_id))
    return client


class LaunchReadinessFrontendTest(unittest.TestCase):
    def test_landing_page_uses_atlas_beta_positioning(self):
        html = app_simple.get_frontend_html()

        for expected in [
            "Atlas by Example Co",
            "Launch Meta Ads From",
            "Meta app reviewed",
            "Requires Meta ads permissions",
            "Ads are created only when you launch",
        ]:
            self.assertIn(expected, html)

        for forbidden in [
            "Bulk upload Meta Ads",
            "Free forever",
            "Read-only access",
            "Auto-optimize",
            "Get Started Free",
            "It's Free",
        ]:
            self.assertNotIn(forbidden, html)


class LaunchReadinessSecurityTest(unittest.TestCase):
    def test_cloud_run_and_explicit_environment_are_production(self):
        self.assertTrue(app_simple._is_production_runtime({"K_SERVICE": "atlas"}))
        self.assertTrue(app_simple._is_production_runtime({"ENVIRONMENT": "production"}))
        self.assertTrue(app_simple._is_production_runtime({"ENVIRONMENT": "staging"}))
        self.assertFalse(app_simple._is_production_runtime({"ENVIRONMENT": "development"}))

    def test_meta_callback_rejects_invalid_oauth_state_before_token_exchange(self):
        with patch("routes.meta_oauth.get_session_data", return_value="expected-state"):
            response = TestClient(app_simple.app).get(
                "/api/meta/callback?code=fake-code&state=wrong-state",
                follow_redirects=False,
            )

        self.assertEqual(response.status_code, 307)
        self.assertEqual(response.headers["location"], "/?error=invalid_state")

    def test_meta_callback_consumes_valid_oauth_state_before_token_exchange(self):
        with (
            patch("routes.meta_oauth.get_session_data", return_value="expected-state"),
            patch("routes.meta_oauth.set_session_data") as set_session_data,
            patch("routes.meta_oauth.httpx.AsyncClient", side_effect=RuntimeError("exchange stopped")),
        ):
            response = TestClient(app_simple.app).get(
                "/api/meta/callback?code=fake-code&state=expected-state",
                follow_redirects=False,
            )

        self.assertEqual(response.status_code, 307)
        self.assertEqual(response.headers["location"], "/?error=callback_failed")
        set_session_data.assert_any_call(unittest.mock.ANY, "oauth_state", None)

    def test_meta_auth_replaces_signed_cookie_whose_server_session_is_missing(self):
        store = _StrictSessionStore()
        client = _client_with_session_cookie("legacy-missing-session")

        with (
            patch("session_manager.session_store", store),
            patch(
                "routes.meta_oauth.FACEBOOK_OAUTH_BOOTSTRAP_BUSINESS_MANAGEMENT",
                False,
            ),
        ):
            response = client.get("/api/meta/auth", follow_redirects=False)

        self.assertEqual(response.status_code, 307)
        self.assertTrue(response.headers["location"].startswith("https://www.facebook.com/"))
        self.assertIn("session=", response.headers["set-cookie"])
        self.assertNotIn("legacy-missing-session", store.values)
        self.assertEqual(len(store.values), 1)
        recovered = next(iter(store.values.values()))
        self.assertTrue(recovered["oauth_state"])

    def test_meta_auth_preserves_an_active_server_session(self):
        store = _StrictSessionStore()
        store.values["active-session"] = {"created_at": "now", "sentinel": "keep"}
        client = _client_with_session_cookie("active-session")

        with patch("session_manager.session_store", store):
            response = client.get("/api/meta/auth", follow_redirects=False)

        self.assertEqual(response.status_code, 307)
        self.assertEqual(list(store.values), ["active-session"])
        self.assertEqual(store.values["active-session"]["sentinel"], "keep")
        self.assertTrue(store.values["active-session"]["oauth_state"])

    def test_meta_auth_requests_only_live_permissions(self):
        store = _StrictSessionStore()
        client = TestClient(app_simple.app)

        with patch("session_manager.session_store", store):
            response = client.get("/api/meta/auth", follow_redirects=False)

        query = parse_qs(urlparse(response.headers["location"]).query)
        self.assertEqual(
            set(query["scope"][0].split(",")),
            {"ads_management", "pages_read_engagement", "pages_show_list"},
        )
        self.assertNotIn("ads_read", query["scope"][0].split(","))

    def test_meta_auth_can_request_business_management_for_local_bootstrap(self):
        store = _StrictSessionStore()
        client = TestClient(app_simple.app)

        with (
            patch("session_manager.session_store", store),
            patch(
                "routes.meta_oauth.FACEBOOK_OAUTH_BOOTSTRAP_BUSINESS_MANAGEMENT",
                True,
            ),
        ):
            response = client.get("/api/meta/auth", follow_redirects=False)

        query = parse_qs(urlparse(response.headers["location"]).query)
        self.assertEqual(
            set(query["scope"][0].split(",")),
            {
                "ads_management",
                "business_management",
                "pages_read_engagement",
                "pages_show_list",
            },
        )
        self.assertEqual(query["auth_type"], ["reauthenticate"])

    def test_google_auth_replaces_signed_cookie_whose_server_session_is_missing(self):
        store = _StrictSessionStore()
        client = _client_with_session_cookie("legacy-missing-session")

        with (
            patch("session_manager.session_store", store),
            patch("routes.google.GOOGLE_CLIENT_ID", "test-client"),
            patch("routes.google.GOOGLE_CLIENT_SECRET", "test-secret"),
        ):
            response = client.get("/api/google/auth", follow_redirects=False)

        self.assertEqual(response.status_code, 307)
        self.assertTrue(response.headers["location"].startswith("https://accounts.google.com/"))
        self.assertIn("session=", response.headers["set-cookie"])
        self.assertNotIn("legacy-missing-session", store.values)
        self.assertEqual(len(store.values), 1)
        recovered = next(iter(store.values.values()))
        self.assertTrue(recovered["google_oauth_state"])

    def test_google_status_does_not_return_access_token(self):
        with patch("routes.google.get_session_data", return_value="secret-google-token"):
            response = TestClient(app_simple.app).get("/api/google/status")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["authenticated"])
        self.assertNotIn("access_token", body)

    def test_secret_key_is_required_in_production(self):
        with patch.object(app_simple, "is_production", True):
            with patch.dict("os.environ", {"SECRET_KEY": ""}, clear=False):
                with self.assertRaisesRegex(RuntimeError, "SECRET_KEY is required"):
                    app_simple._required_session_secret()

    def test_production_cors_defaults_to_public_app_origin(self):
        with patch.object(app_simple, "is_production", True):
            organization_file = {"ATLAS_ORGANIZATION_FILE": os.environ["ATLAS_ORGANIZATION_FILE"]}
            with patch.dict("os.environ", organization_file, clear=True):
                self.assertEqual(
                    app_simple._allowed_cors_origins(),
                    ["https://atlas.example.com"],
                )

        with patch.object(app_simple, "is_production", True):
            with patch.dict(
                "os.environ",
                {"CORS_ALLOWED_ORIGINS": "https://atlas.example, https://app.example"},
                clear=True,
            ):
                self.assertEqual(
                    app_simple._allowed_cors_origins(),
                    ["https://atlas.example", "https://app.example"],
                )


if __name__ == "__main__":
    unittest.main(verbosity=2)
