import unittest

from fastapi.testclient import TestClient

import app_simple


class ClaimPageTest(unittest.TestCase):
    def test_claim_page_is_no_store_no_referrer_and_never_receives_fragment(self):
        response = TestClient(app_simple.app).get("/claim#token=raw-owner-secret")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.headers["referrer-policy"], "no-referrer")
        self.assertIn("default-src 'none'", response.headers["content-security-policy"])
        self.assertNotIn("raw-owner-secret", response.text)
        self.assertIn("location.hash", response.text)
        self.assertIn("/api/meta/claim", response.text)
        self.assertIn("x-csrf-token", response.text.lower())
        self.assertIn("session=", response.headers.get("set-cookie", ""))

    def test_claim_page_can_load_its_same_origin_favicon(self):
        client = TestClient(app_simple.app)
        response = client.get("/claim")
        favicon = client.get("/static/favicon.svg?v=biceps")

        self.assertIn('rel="icon" type="image/svg+xml" href="/static/favicon.svg?v=biceps"', response.text)
        directives = response.headers["content-security-policy"].split("; ")
        self.assertIn("img-src 'self'", directives)
        self.assertEqual(favicon.status_code, 200)
        self.assertEqual(favicon.headers["content-type"], "image/svg+xml")


if __name__ == "__main__":
    unittest.main()
