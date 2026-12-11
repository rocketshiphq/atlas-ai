"""Regression tests for Phase 2 launch-blocker fixes (auth & OAuth hardening).

Covers:
- IDOR: GET /api/jobs/{job_id} must require an authenticated workspace session.
- Google OAuth login CSRF: an empty/missing stored state must be rejected.
- Session secret: a non-development environment must refuse the dev fallback.
"""
import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import app_simple
import commercial_access


class ProductionDetectionTest(unittest.TestCase):
    # Phase 13: is_production_env now honors ENVIRONMENT, not just Railway, so a
    # non-Railway production deploy enforces identity/invite instead of running open.
    def test_railway_is_production(self):
        self.assertTrue(commercial_access.is_production_env({"RAILWAY_ENVIRONMENT": "1"}))

    def test_cloud_run_is_production(self):
        self.assertTrue(commercial_access.is_production_env({"K_SERVICE": "atlas"}))

    def test_environment_production_is_production(self):
        self.assertTrue(commercial_access.is_production_env({"ENVIRONMENT": "production"}))
        self.assertTrue(commercial_access.is_production_env({"ENVIRONMENT": "prod"}))
        self.assertTrue(commercial_access.is_production_env({"ENVIRONMENT": "staging"}))

    def test_development_is_not_production(self):
        self.assertFalse(commercial_access.is_production_env({"ENVIRONMENT": "development"}))
        self.assertFalse(commercial_access.is_production_env({}))

    def test_production_defaults_to_invite_mode(self):
        self.assertEqual(
            commercial_access.commercial_access_mode({"ENVIRONMENT": "production"}), "invite"
        )

    def test_job_status_enforces_identity_in_production_env(self):
        # The IDOR guard is no longer a no-op on a non-Railway production deploy:
        # ENVIRONMENT=production -> identity enforced -> anonymous poll is 401.
        env = {"ENVIRONMENT": "production", "SECRET_KEY": "x"}
        with patch.dict(os.environ, env, clear=False):
            os.environ.pop("RAILWAY_ENVIRONMENT", None)
            os.environ.pop("ATLAS_ACCESS_MODE", None)
            resp = TestClient(app_simple.app).get("/api/jobs/some-uuid")
        self.assertEqual(resp.status_code, 401)


class JobStatusAuthTest(unittest.TestCase):
    def test_job_status_requires_auth_in_invite_mode(self):
        # Invite mode with no session token -> require_workspace_access raises 401
        # before the archived-launch fallback can leak cross-tenant data.
        with patch.dict(os.environ, {"ATLAS_ACCESS_MODE": "invite"}, clear=False):
            response = TestClient(app_simple.app).get(
                "/api/jobs/some-other-tenants-launch-uuid"
            )
        self.assertEqual(response.status_code, 401)

    def test_job_status_open_mode_still_reachable(self):
        # Open (dev) mode must remain usable: unknown job -> 404, not an auth error.
        with patch.dict(os.environ, {"ATLAS_ACCESS_MODE": "open"}, clear=False):
            response = TestClient(app_simple.app).get("/api/jobs/definitely-missing")
        self.assertEqual(response.status_code, 404)


class GoogleOAuthStateTest(unittest.TestCase):
    def test_callback_logs_presence_and_validation_without_values(self):
        for extra in ("", "&error=private_error&error_description=private_description"):
            with self.subTest(extra=extra), patch("routes.google.get_session_data", return_value="stored"), self.assertLogs("routes.google", "INFO") as logs:
                TestClient(app_simple.app).get(
                    "/api/google/callback?code=private_code&state=private_state" + extra,
                    follow_redirects=False,
                )
            output = "\n".join(logs.output)
            self.assertIn("state_present=True", output)
            if not extra:
                self.assertIn("valid=False", output)
            for value in ("private_code", "private_state", "private_error", "private_description"):
                self.assertNotIn(value, output)

    def test_callback_rejects_empty_stored_state(self):
        # Session never initiated a Google flow: stored_state is None. A forged
        # callback carrying its own code must be rejected, not accepted.
        with patch("routes.google.get_session_data", return_value=None):
            response = TestClient(app_simple.app).get(
                "/api/google/callback?code=attacker_code&state=attacker_state",
                follow_redirects=False,
            )
        self.assertEqual(response.status_code, 307)
        self.assertIn("google_error=invalid_state", response.headers["location"])

    def test_callback_rejects_mismatched_state(self):
        with patch("routes.google.get_session_data", return_value="real_state"):
            response = TestClient(app_simple.app).get(
                "/api/google/callback?code=c&state=wrong_state",
                follow_redirects=False,
            )
        self.assertEqual(response.status_code, 307)
        self.assertIn("google_error=invalid_state", response.headers["location"])


class SessionSecretTest(unittest.TestCase):
    # _required_session_secret reads ENVIRONMENT and SECRET_KEY live, so these
    # exercise it directly without reloading the module (a reload would re-run
    # the module-level SessionMiddleware call and raise before we could assert).
    def test_production_env_requires_secret_key(self):
        with patch.dict(os.environ, {"ENVIRONMENT": "production"}, clear=False):
            os.environ.pop("SECRET_KEY", None)
            with self.assertRaises(RuntimeError):
                app_simple._required_session_secret()

    def test_staging_env_requires_secret_key(self):
        with patch.dict(os.environ, {"ENVIRONMENT": "staging"}, clear=False):
            os.environ.pop("SECRET_KEY", None)
            with self.assertRaises(RuntimeError):
                app_simple._required_session_secret()

    def test_development_allows_fallback(self):
        with patch.dict(os.environ, {"ENVIRONMENT": "development"}, clear=False):
            os.environ.pop("SECRET_KEY", None)
            self.assertEqual(
                app_simple._required_session_secret(), "atlas-dev-secret-key"
            )

    def test_explicit_secret_is_used(self):
        with patch.dict(os.environ, {"SECRET_KEY": "real-secret-value"}, clear=False):
            self.assertEqual(
                app_simple._required_session_secret(), "real-secret-value"
            )


if __name__ == "__main__":
    unittest.main()
