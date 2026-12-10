import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import app_simple


class LoginInitialRenderTest(unittest.TestCase):
    def test_login_route_renders_landing_without_loading_flash(self):
        with patch.object(app_simple, "get_session_data", return_value=None):
            response = TestClient(app_simple.app).get("/login")

        self.assertEqual(response.status_code, 200)
        self.assertIn('id="loading-section" class="py-8 hidden"', response.text)
        self.assertIn('id="login-section"', response.text)
        self.assertNotIn('id="login-section" class="hidden"', response.text)
        self.assertIn("Launch Meta Ads From", response.text)

    def test_authenticated_app_route_keeps_loading_gate(self):
        with patch.object(app_simple, "get_session_data", return_value="access-token"):
            response = TestClient(app_simple.app).get("/")

        self.assertEqual(response.status_code, 200)
        self.assertIn('id="loading-section" class="py-8"', response.text)
        self.assertIn('id="login-section" class="hidden"', response.text)

    def test_authenticated_login_still_redirects_home(self):
        with patch.object(app_simple, "get_session_data", return_value="access-token"):
            response = TestClient(app_simple.app).get("/login", follow_redirects=False)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["location"], "/")


if __name__ == "__main__":
    unittest.main()
