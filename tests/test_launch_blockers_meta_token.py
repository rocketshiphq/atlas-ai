"""Regression tests for Phase 12 (#6): Meta long-lived token exchange.

A short-lived Meta user token (~1-2h) is exchanged for a long-lived one (~60d) at
login so a long batch does not outlive the token. The exchange fails safe: on any
error the caller keeps the short-lived token.
"""
import asyncio
import unittest
from unittest.mock import patch

import routes.meta_oauth as meta_oauth


def _run(coro):
    return asyncio.run(coro)


class _FakeResp:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class _FakeClient:
    def __init__(self, payload):
        self._payload = payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, *a, **k):
        return _FakeResp(self._payload)


class LongLivedTokenExchangeTest(unittest.TestCase):
    def _exchange(self, payload, *, app_id="app", app_secret="secret", token="short"):
        with patch.object(meta_oauth, "FACEBOOK_APP_ID", app_id), \
             patch.object(meta_oauth, "FACEBOOK_APP_SECRET", app_secret), \
             patch.object(meta_oauth.httpx, "AsyncClient", return_value=_FakeClient(payload)):
            return _run(meta_oauth._exchange_for_long_lived_token(token))

    def test_successful_exchange_returns_long_lived(self):
        result = self._exchange({"access_token": "long-lived-token", "expires_in": 5184000})
        self.assertEqual(result["access_token"], "long-lived-token")
        self.assertEqual(result["expires_in"], 5184000)

    def test_error_response_returns_none(self):
        self.assertIsNone(self._exchange({"error": {"message": "bad token"}}))

    def test_missing_access_token_returns_none(self):
        self.assertIsNone(self._exchange({"expires_in": 100}))

    def test_no_app_credentials_returns_none(self):
        # Without app id/secret the exchange cannot run -> None (caller keeps short-lived).
        self.assertIsNone(self._exchange({"access_token": "x"}, app_id="", app_secret=""))

    def test_no_token_returns_none(self):
        self.assertIsNone(self._exchange({"access_token": "x"}, token=""))

    def test_exchange_exception_returns_none(self):
        class _BoomClient(_FakeClient):
            async def get(self, *a, **k):
                raise RuntimeError("network down")

        with patch.object(meta_oauth, "FACEBOOK_APP_ID", "app"), \
             patch.object(meta_oauth, "FACEBOOK_APP_SECRET", "secret"), \
             patch.object(meta_oauth.httpx, "AsyncClient", return_value=_BoomClient({})):
            self.assertIsNone(_run(meta_oauth._exchange_for_long_lived_token("short")))

    def test_expiry_key_avoids_sensitive_substring(self):
        # The stored expiry key must not contain 'access_token' (would be encrypted).
        from session_manager import SENSITIVE_SESSION_KEY_PARTS
        key = "meta_token_expires_at"
        self.assertEqual([p for p in SENSITIVE_SESSION_KEY_PARTS if p in key], [])


if __name__ == "__main__":
    unittest.main()
