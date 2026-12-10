import hashlib
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException

import csrf


class FakeHeaders:
    def __init__(self, values=None):
        self._values = {key.lower(): value for key, value in (values or {}).items()}

    def get(self, key, default=None):
        return self._values.get(key.lower(), default)

    def getlist(self, key):
        value = self.get(key)
        if value is None:
            return []
        return value if isinstance(value, list) else [value]


def request(headers=None, *, url="https://app.example/settings"):
    return SimpleNamespace(
        headers=FakeHeaders(headers),
        url=SimpleNamespace(scheme=url.split(":", 1)[0], netloc=url.split("//", 1)[1].split("/", 1)[0]),
    )


class CsrfTest(unittest.TestCase):
    def test_issue_stores_only_digest_and_valid_same_origin_succeeds(self):
        stored = {}
        req = request({"Origin": "https://app.example"})
        with patch.object(csrf, "set_session_data", side_effect=lambda _r, key, value: stored.__setitem__(key, value)):
            token = csrf.issue_csrf_token(req)

        self.assertGreaterEqual(len(token), 40)
        self.assertEqual(stored[csrf.CSRF_DIGEST_SESSION_KEY], hashlib.sha256(token.encode()).hexdigest())
        self.assertNotIn(token, stored.values())

        req.headers = FakeHeaders({"Origin": "https://app.example", "X-CSRF-Token": token})
        with patch.object(csrf, "get_session_data", return_value=stored[csrf.CSRF_DIGEST_SESSION_KEY]):
            csrf.require_csrf(req, public_origin="https://app.example")

    def test_wrong_origin_rejected_even_with_valid_token(self):
        token = "a" * 48
        digest = hashlib.sha256(token.encode()).hexdigest()
        req = request({"Origin": "https://evil.example", "X-CSRF-Token": token})
        with patch.object(csrf, "get_session_data", return_value=digest):
            with self.assertRaises(HTTPException) as raised:
                csrf.require_csrf(req, public_origin="https://app.example")
        self.assertEqual(raised.exception.status_code, 403)

    def test_strict_referer_fallback(self):
        token = "b" * 48
        digest = hashlib.sha256(token.encode()).hexdigest()
        req = request({"Referer": "https://app.example/settings", "X-CSRF-Token": token})
        with patch.object(csrf, "get_session_data", return_value=digest):
            csrf.require_csrf(req, public_origin="https://app.example")

    def test_missing_duplicate_oversized_or_stale_token_rejected(self):
        valid = "c" * 48
        cases = [
            None,
            [valid, valid],
            "x" * (csrf.MAX_CSRF_TOKEN_LENGTH + 1),
            "stale-token",
        ]
        for supplied in cases:
            headers = {"Origin": "https://app.example"}
            if supplied is not None:
                headers["X-CSRF-Token"] = supplied
            req = request(headers)
            with self.subTest(supplied=supplied), patch.object(
                csrf, "get_session_data", return_value=hashlib.sha256(valid.encode()).hexdigest()
            ):
                with self.assertRaises(HTTPException) as raised:
                    csrf.require_csrf(req, public_origin="https://app.example")
                self.assertEqual(raised.exception.status_code, 403)


if __name__ == "__main__":
    unittest.main()
