"""Regression tests for Phase 10 launch-blocker fixes (external-call reliability).

- #18 every httpx client has a timeout (no bare AsyncClient()).
- #19 Google Drive 429 retry loops are bounded (no unbounded sleep-retry).
- #20 get_valid_google_token refreshes / returns None on validation failure
      instead of handing back a token it could not validate.
"""
import asyncio
import unittest
from pathlib import Path
from unittest.mock import patch

import routes.google as google

ROOT = Path(__file__).resolve().parents[1]
API_FILES = [
    ROOT / "routes" / "google.py",
    ROOT / "routes" / "meta_oauth.py",
    ROOT / "routes" / "meta_ads.py",
    ROOT / "facebook_service.py",
]


def _run(coro):
    return asyncio.run(coro)


class _FakeResp:
    def __init__(self, status_code):
        self.status_code = status_code


class _FakeClient:
    def __init__(self, status_code):
        self._status = status_code

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, *a, **k):
        return _FakeResp(self._status)


class TimeoutSourceScanTest(unittest.TestCase):
    def test_no_bare_httpx_client(self):
        for f in API_FILES:
            self.assertNotIn(
                "httpx.AsyncClient()", f.read_text(),
                f"{f.name} has a bare httpx.AsyncClient() with no timeout",
            )


class Google429BoundTest(unittest.TestCase):
    def test_rate_limit_loops_are_bounded(self):
        src = (ROOT / "routes" / "google.py").read_text()
        self.assertIn("MAX_GOOGLE_429_RETRIES", src)
        # The old unbounded pattern (sleep(1) then continue with no cap) must be gone.
        # Every 429 handler increments a bounded counter and applies capped backoff
        # (whitespace-insensitive: check structural tokens, not exact indentation).
        import re
        n_429 = len(re.findall(r"status_code == 429", src))
        self.assertGreaterEqual(n_429, 3)
        self.assertEqual(len(re.findall(r"retries_429 \+= 1", src)), n_429)
        self.assertEqual(len(re.findall(r"retries_429 > MAX_GOOGLE_429_RETRIES", src)), n_429)
        self.assertIn("min(2 ** retries_429, 30)", src)


class GetValidGoogleTokenTest(unittest.TestCase):
    def _call(self, status_code, *, refresh_return="refreshed", refresh_raises=False):
        async def _fake_refresh(_request):
            if refresh_raises:
                raise RuntimeError("refresh failed")
            return refresh_return

        with patch.object(google, "get_session_data", return_value="current-token"), \
             patch.object(google.httpx, "AsyncClient", return_value=_FakeClient(status_code)), \
             patch.object(google, "refresh_google_token", new=_fake_refresh):
            return _run(google.get_valid_google_token(request=object()))

    def test_valid_token_returned(self):
        self.assertEqual(self._call(200), "current-token")

    def test_expired_token_refreshed(self):
        self.assertEqual(self._call(401), "refreshed")

    def test_unexpected_status_triggers_refresh(self):
        self.assertEqual(self._call(500), "refreshed")

    def test_no_token_returns_none(self):
        with patch.object(google, "get_session_data", return_value=None):
            self.assertIsNone(_run(google.get_valid_google_token(request=object())))

    def test_refresh_failure_returns_none_not_stale_token(self):
        # The key fix: a validation exception must NOT return the unvalidated token.
        class _BoomClient(_FakeClient):
            async def get(self, *a, **k):
                raise RuntimeError("network down")

        async def _boom_refresh(_request):
            raise RuntimeError("refresh failed")

        with patch.object(google, "get_session_data", return_value="current-token"), \
             patch.object(google.httpx, "AsyncClient", return_value=_BoomClient(200)), \
             patch.object(google, "refresh_google_token", new=_boom_refresh):
            self.assertIsNone(_run(google.get_valid_google_token(request=object())))


if __name__ == "__main__":
    unittest.main()
