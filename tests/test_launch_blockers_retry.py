"""Regression tests for Phase 5 launch-blocker fix (#10): create_ad retries on
Meta rate-limit codes (17, 613), not just generic transient codes (1, 2).

Drives FacebookService.create_ad with a mocked httpx client that returns an
error then a success, asserting the retry occurs and the idempotency guard is
consulted. asyncio.sleep is patched out so the test does not actually wait.
"""
import asyncio
import unittest
from unittest.mock import patch

import facebook_service
from facebook_service import FacebookService


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class _FakeAsyncClient:
    """Async-context-manager httpx stand-in returning queued POST responses."""

    def __init__(self, responses):
        self._responses = list(responses)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, *args, **kwargs):
        if kwargs.get("json") == {"status": "ACTIVE"}:
            return _FakeResponse({"success": True})
        self._creative = kwargs.get("json", {}).get("creative", {})
        return _FakeResponse(self._responses.pop(0))

    async def get(self, *args, **kwargs):
        return _FakeResponse({"creative": self._creative})


def _run(coro):
    return asyncio.run(coro)


class CreateAdRetryTest(unittest.TestCase):
    def setUp(self):
        self.svc = FacebookService("test-token")
        # Minimal template so create_ad builds a creative without extra calls.
        self.template = {"creative": {"actor_id": "page_1"}}

    def _create(self, responses):
        client = _FakeAsyncClient(responses)
        with patch.object(facebook_service.httpx, "AsyncClient", return_value=client), \
             patch.object(facebook_service.asyncio, "sleep", new=self._nosleep), \
             patch.object(
                 self.svc, "_check_recently_created_ad",
                 new=self._no_existing_ad,
             ):
            return _run(self.svc.create_ad(
                template_ad=self.template,
                asset_id="hash_1",
                asset_type="image",
                ad_set_id="adset_1",
                ad_name="Ad One",
                account_id="123",
                page_id="page_1",
                adset_info={},
                ad_copy={"primary_text": "p", "headline": "h",
                         "web_link": "https://x.example", "cta_type": "LEARN_MORE"},
            ))

    async def _nosleep(self, _seconds):
        return None

    async def _no_existing_ad(self, *_args, **_kwargs):
        return None

    def test_rate_limit_code_17_is_retried_then_succeeds(self):
        ad_id, error = self._create([
            {"error": {"code": 17, "message": "User request limit reached"}},
            {"id": "ad_success"},
        ])
        self.assertEqual(ad_id, "ad_success")
        self.assertIsNone(error)

    def test_rate_limit_code_613_is_retried_then_succeeds(self):
        ad_id, error = self._create([
            {"error": {"code": 613, "message": "Calls to this api have exceeded the rate limit"}},
            {"id": "ad_success"},
        ])
        self.assertEqual(ad_id, "ad_success")
        self.assertIsNone(error)

    def test_generic_transient_still_retried(self):
        ad_id, error = self._create([
            {"error": {"code": 2, "message": "temporary"}},
            {"id": "ad_ok"},
        ])
        self.assertEqual(ad_id, "ad_ok")
        self.assertIsNone(error)

    # ---- Phase 8 (#9): dynamic + placement ads now retry via the shared helper ----

    def _post_helper(self, responses):
        client = _FakeAsyncClient(responses)
        with patch.object(facebook_service.httpx, "AsyncClient", return_value=client), \
             patch.object(facebook_service.asyncio, "sleep", new=self._nosleep), \
             patch.object(self.svc, "_check_recently_created_ad", new=self._no_existing_ad):
            return _run(self.svc._post_ad_with_retry(
                "https://graph.facebook.com/v23.0/act_123/ads",
                {"name": "Ad One", "status": "ACTIVE"},
                "123",
                "Ad One",
            ))

    def test_shared_helper_retries_rate_limit_then_succeeds(self):
        ad_id, error = self._post_helper([
            {"error": {"code": 613, "message": "rate limited"}},
            {"id": "ad_ok"},
        ])
        self.assertEqual(ad_id, "ad_ok")
        self.assertIsNone(error)

    def test_shared_helper_retries_transient_then_succeeds(self):
        ad_id, error = self._post_helper([
            {"error": {"code": 1, "message": "unknown"}},
            {"id": "ad_ok"},
        ])
        self.assertEqual(ad_id, "ad_ok")
        self.assertIsNone(error)

    def test_shared_helper_permanent_error_not_retried(self):
        client = _FakeAsyncClient([
            {"error": {"code": 100, "message": "Invalid parameter"}},
            {"id": "unused"},
        ])
        with patch.object(facebook_service.httpx, "AsyncClient", return_value=client), \
             patch.object(facebook_service.asyncio, "sleep", new=self._nosleep), \
             patch.object(self.svc, "_check_recently_created_ad", new=self._no_existing_ad):
            ad_id, error = _run(self.svc._post_ad_with_retry(
                "https://graph.facebook.com/v23.0/act_123/ads",
                {"name": "Ad One"}, "123", "Ad One",
            ))
        self.assertIsNone(ad_id)
        self.assertIsNotNone(error)
        self.assertEqual(len(client._responses), 1)  # second response unconsumed = no retry

    def test_dynamic_ad_uses_retry_helper_and_returns_id_shape(self):
        # create_dynamic_ad must return {"id": ...} on success and go through retry.
        client = _FakeAsyncClient([
            {"error": {"code": 2, "message": "temporary"}},
            {"id": "dyn_1"},
        ])
        with patch.object(facebook_service.httpx, "AsyncClient", return_value=client), \
             patch.object(facebook_service.asyncio, "sleep", new=self._nosleep), \
             patch.object(self.svc, "_check_recently_created_ad", new=self._no_existing_ad):
            result = _run(self.svc.create_dynamic_ad(
                assets=[{"id": "hash_1", "type": "image"}],
                ad_set_id="adset_1", ad_name="Dyn", account_id="123", page_id="page_1",
                titles=["h"], bodies=["b"], link_url="https://x.example",
            ))
        self.assertEqual(result, {"id": "dyn_1"})

    def test_idempotency_hit_prevents_duplicate_ad(self):
        # The duplicate-paid-ad guard: on a transient error, if a recently-created
        # ad with the same name already exists, return it WITHOUT re-POSTing. Proves
        # the retry does not create a second ad. The success response must stay
        # unconsumed (the retry never happens).
        client = _FakeAsyncClient([
            {"error": {"code": 2, "message": "temporary"}},
            {"id": "ad_should_not_be_created"},
        ])

        async def _found_existing(self_, *_a, **_k):
            return "ad_already_created"

        with patch.object(facebook_service.httpx, "AsyncClient", return_value=client), \
             patch.object(facebook_service.asyncio, "sleep", new=self._nosleep), \
             patch.object(self.svc, "_check_recently_created_ad", new=_found_existing.__get__(self.svc)):
            ad_id, error = _run(self.svc.create_ad(
                template_ad=self.template, asset_id="hash_1", asset_type="image",
                ad_set_id="adset_1", ad_name="Ad One", account_id="123", page_id="page_1",
                adset_info={}, ad_copy={"primary_text": "p", "headline": "h",
                                        "web_link": "https://x.example", "cta_type": "LEARN_MORE"},
            ))
        self.assertEqual(ad_id, "ad_already_created")
        self.assertIsNone(error)
        # The second (success) response was NOT consumed -> no duplicate POST happened.
        self.assertEqual(len(client._responses), 1)

    def test_permanent_error_not_retried(self):
        # A non-retryable code returns an error on the first response; the second
        # response must remain unconsumed (no retry).
        client = _FakeAsyncClient([
            {"error": {"code": 100, "message": "Invalid parameter"}},
            {"id": "should_not_be_used"},
        ])
        with patch.object(facebook_service.httpx, "AsyncClient", return_value=client), \
             patch.object(facebook_service.asyncio, "sleep", new=self._nosleep), \
             patch.object(self.svc, "_check_recently_created_ad", new=self._no_existing_ad):
            ad_id, error = _run(self.svc.create_ad(
                template_ad=self.template, asset_id="hash_1", asset_type="image",
                ad_set_id="adset_1", ad_name="Ad One", account_id="123", page_id="page_1",
                adset_info={}, ad_copy={"primary_text": "p", "headline": "h",
                                        "web_link": "https://x.example", "cta_type": "LEARN_MORE"},
            ))
        self.assertIsNone(ad_id)
        self.assertIsNotNone(error)
        # The success response was not consumed -> no retry happened.
        self.assertEqual(len(client._responses), 1)


if __name__ == "__main__":
    unittest.main()
