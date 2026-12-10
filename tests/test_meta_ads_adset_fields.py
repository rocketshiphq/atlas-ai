import unittest
from unittest.mock import patch

from routes import meta_ads


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class _FakeAsyncClient:
    def __init__(self, template):
        self.template = template
        self.get_calls = []
        self.post_calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, url, **kwargs):
        self.get_calls.append((url, kwargs))
        return _FakeResponse(self.template)

    async def post(self, url, **kwargs):
        self.post_calls.append((url, kwargs))
        return _FakeResponse({"id": "campaign_1"})


class _FakeRequest:
    async def json(self):
        return {
            "template_campaign_id": "template_campaign_1",
            "name": "Copied campaign",
        }


class MetaAdsAdsetFieldsTest(unittest.IsolatedAsyncioTestCase):
    async def test_adsets_fetches_launch_readiness_metadata(self):
        captured = {}

        async def fake_fetch(_client, url, params):
            captured["url"] = url
            captured["params"] = params
            return {"data": [{"id": "adset_1", "name": "Ready Ad Set"}]}

        def fake_session_data(_request, key):
            return {
                "access_token": "token_1",
                "account_id": "act_123",
            }.get(key)

        with patch.object(meta_ads, "get_session_id", return_value="session_1"), patch.object(
            meta_ads, "get_session_data", side_effect=fake_session_data
        ), patch.object(meta_ads, "_fetch_with_retry", side_effect=fake_fetch):
            response = await meta_ads.get_ad_sets(object(), limit=1)

        self.assertEqual(response["adsets"], [{"id": "adset_1", "name": "Ready Ad Set"}])
        fields = captured["params"]["fields"]
        self.assertIn("status", fields)
        self.assertIn("configured_status", fields)
        self.assertIn("effective_status", fields)
        self.assertIn("end_time", fields)
        self.assertIn("campaign{name,objective,status,configured_status,effective_status}", fields)

    async def _create_campaign(self, template):
        client = _FakeAsyncClient(template)

        def fake_session_data(_request, key):
            return {
                "access_token": "token_1",
                "account_id": "act_123",
            }.get(key)

        with patch.object(
            meta_ads, "get_session_data", side_effect=fake_session_data
        ), patch.object(
            meta_ads, "require_workspace_access"
        ), patch.object(
            meta_ads, "validate_account_for_upload"
        ), patch.object(
            meta_ads.httpx, "AsyncClient", return_value=client
        ):
            response = await meta_ads.create_campaign(_FakeRequest())

        self.assertTrue(response["success"])
        self.assertEqual(len(client.get_calls), 1)
        self.assertEqual(len(client.post_calls), 1)
        return client

    async def test_campaign_without_campaign_budget_defaults_budget_sharing_to_false(self):
        client = await self._create_campaign(
            {
                "objective": "OUTCOME_SALES",
                "special_ad_categories": [],
            }
        )

        fields = client.get_calls[0][1]["params"]["fields"]
        payload = client.post_calls[0][1]["json"]
        self.assertIn("is_adset_budget_sharing_enabled", fields)
        self.assertIs(payload["is_adset_budget_sharing_enabled"], False)

    async def test_campaign_preserves_template_budget_sharing_setting(self):
        client = await self._create_campaign(
            {
                "objective": "OUTCOME_SALES",
                "special_ad_categories": [],
                "is_adset_budget_sharing_enabled": True,
            }
        )

        payload = client.post_calls[0][1]["json"]
        self.assertIs(payload["is_adset_budget_sharing_enabled"], True)

    async def test_campaign_preserves_ios14_attribution_flag(self):
        client = await self._create_campaign(
            {
                "objective": "OUTCOME_APP_PROMOTION",
                "special_ad_categories": [],
                "is_skadnetwork_attribution": True,
            }
        )

        fields = client.get_calls[0][1]["params"]["fields"]
        payload = client.post_calls[0][1]["json"]
        self.assertIn("is_skadnetwork_attribution", fields)
        self.assertIs(payload["is_skadnetwork_attribution"], True)

    async def test_campaign_does_not_invent_ios14_attribution_flag(self):
        client = await self._create_campaign(
            {
                "objective": "OUTCOME_APP_PROMOTION",
                "special_ad_categories": [],
            }
        )

        payload = client.post_calls[0][1]["json"]
        self.assertNotIn("is_skadnetwork_attribution", payload)

    async def test_campaign_preserves_ios_app_promoted_object(self):
        promoted_object = {
            "application_id": "123456789",
            "object_store_url": "https://apps.apple.com/app/id123456789",
        }
        client = await self._create_campaign(
            {
                "objective": "OUTCOME_APP_PROMOTION",
                "special_ad_categories": [],
                "is_skadnetwork_attribution": True,
                "promoted_object": promoted_object,
            }
        )

        fields = client.get_calls[0][1]["params"]["fields"]
        payload = client.post_calls[0][1]["json"]
        self.assertIn("promoted_object", fields)
        self.assertEqual(payload["promoted_object"], promoted_object)

    async def test_campaign_does_not_invent_promoted_object(self):
        client = await self._create_campaign(
            {
                "objective": "OUTCOME_APP_PROMOTION",
                "special_ad_categories": [],
            }
        )

        payload = client.post_calls[0][1]["json"]
        self.assertNotIn("promoted_object", payload)

    async def test_campaign_budget_does_not_send_adset_budget_sharing_setting(self):
        client = await self._create_campaign(
            {
                "objective": "OUTCOME_SALES",
                "special_ad_categories": [],
                "daily_budget": "10000",
                "is_adset_budget_sharing_enabled": False,
            }
        )

        payload = client.post_calls[0][1]["json"]
        self.assertNotIn("is_adset_budget_sharing_enabled", payload)

    async def test_lifetime_campaign_budget_does_not_send_budget_sharing_setting(self):
        client = await self._create_campaign(
            {
                "objective": "OUTCOME_SALES",
                "special_ad_categories": [],
                "lifetime_budget": "50000",
                "is_adset_budget_sharing_enabled": True,
            }
        )

        payload = client.post_calls[0][1]["json"]
        self.assertEqual(payload["lifetime_budget"], "50000")
        self.assertNotIn("is_adset_budget_sharing_enabled", payload)


if __name__ == "__main__":
    unittest.main()
