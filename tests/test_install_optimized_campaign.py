"""Install-optimized campaign creation.

Regression cover for bugs found reviewing a2b1335, which shipped with no tests:

1. The caller's daily budget was applied BEFORE the template copy block, so a
   template ad set carrying its own daily_budget silently overwrote it. A user
   asking for $20/day could launch at the template's $500/day, with no error.
2. A lifetime-budget template produced a payload with both daily_budget and
   lifetime_budget, which Meta rejects outright.
3. The UI offered "automatic bidding" while the template's bid_strategy and
   bid_amount were copied across, producing a bid-capped ad set.
4. Budgets were converted with a hardcoded *100. On a zero-decimal currency
   (JPY, KRW) that is a 100x overspend.
5. The campaign objective was forced to app promotion while a web-conversion
   template's pixel promoted_object was copied unchanged.
6. An app-install campaign copied the template's CAMPAIGN-level budget, which
   collides with the ad-set budget the user just entered.
"""
import asyncio
import unittest
from unittest.mock import patch

from fastapi import HTTPException

from routes import meta_ads

APP_PROMOTED_OBJECT = {"application_id": "app1", "object_store_url": "https://play.google.com/x"}


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class _FakeAsyncClient:
    """Serves the template read, the currency read, and captures the create POST."""

    def __init__(self, template, currency="USD", apps=None, parent=None):
        self.template = template
        self.currency = currency
        self.apps = apps
        self.parent = parent
        self.payload = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, url, **kwargs):
        if kwargs.get("params", {}).get("fields") == "currency":
            return _FakeResponse({"currency": self.currency})
        if url.endswith("/advertisable_applications"):
            return _FakeResponse({"data": self.apps or []})
        if url.endswith("/parent1"):
            return _FakeResponse(self.parent)
        return _FakeResponse(self.template)

    async def post(self, url, **kwargs):
        self.payload = kwargs.get("json")
        return _FakeResponse({"id": "created_1"})


class _FakeRequest:
    def __init__(self, body):
        self._body = body

    async def json(self):
        return self._body


def _session(_request, key):
    return {"access_token": "token", "account_id": "act_123"}.get(key)


class _RouteHarness(unittest.IsolatedAsyncioTestCase):
    async def _run(self, fn, body, template, currency="USD", **kwargs):
        client = self.client = _FakeAsyncClient(template, currency, **kwargs)
        with patch.object(meta_ads, "get_session_data", side_effect=_session), patch.object(
            meta_ads, "get_session_id", return_value="session_1"
        ), patch.object(meta_ads, "require_workspace_access", lambda *a, **k: None), patch.object(
            meta_ads, "validate_account_for_upload", lambda *a, **k: asyncio.sleep(0)
        ), patch.object(
            meta_ads, "_meta_data_cache_invalidate", lambda *a, **k: None
        ), patch.object(
            meta_ads.httpx, "AsyncClient", lambda **kw: client
        ):
            await fn(_FakeRequest(body))
        return client.payload


class CurrencyConversionTest(unittest.TestCase):
    def test_two_decimal_currencies_use_cents(self):
        self.assertEqual(meta_ads.budget_to_minor_units("20", "USD"), 2000)
        self.assertEqual(meta_ads.budget_to_minor_units("20", "EUR"), 2000)

    def test_zero_decimal_currencies_are_not_multiplied(self):
        for code in ("JPY", "KRW", "VND", "CLP"):
            self.assertEqual(meta_ads.budget_to_minor_units("20", code), 20, code)

    def test_three_decimal_currencies(self):
        self.assertEqual(meta_ads.budget_to_minor_units("20", "KWD"), 20000)

    def test_unknown_currency_falls_back_to_two_decimals(self):
        self.assertEqual(meta_ads.budget_to_minor_units("20", None), 2000)
        self.assertEqual(meta_ads.budget_to_minor_units("20", "ZZZ"), 2000)

    def test_lowercase_and_padded_codes_are_handled(self):
        self.assertEqual(meta_ads.budget_to_minor_units("20", " jpy "), 20)

    def test_invalid_amounts_are_rejected_not_sent_to_meta(self):
        for bad in ("abc", None, "0", "-5"):
            with self.assertRaises(HTTPException) as ctx:
                meta_ads.budget_to_minor_units(bad, "USD")
            self.assertEqual(ctx.exception.status_code, 400)


class AdSetBudgetTest(_RouteHarness):
    async def test_copy_preserves_creation_only_attribution_window_and_app_destination(self):
        attribution = [{"event_type": "CLICK_THROUGH", "window_days": 7}]
        await self._run(meta_ads.create_adset,
            {"template_adset_id": "source1", "campaign_id": "parent1", "name": "Copy"},
            {"optimization_goal": "OFFSITE_CONVERSIONS", "billing_event": "IMPRESSIONS",
             "attribution_spec": attribution, "destination_type": "APP"})
        self.assertEqual(self.client.payload["attribution_spec"], attribution)
        self.assertEqual(self.client.payload["destination_type"], "APP")

    BODY = {
        "template_adset_id": "t1",
        "campaign_id": "c1",
        "name": "New",
        "optimization_goal": "APP_INSTALLS",
        "daily_budget": "20",
        "automatic_bidding": True,
    }
    BASE_TEMPLATE = {
        "billing_event": "IMPRESSIONS",
        "optimization_goal": "REACH",
        "promoted_object": APP_PROMOTED_OBJECT,
    }

    async def test_explicit_budget_beats_template_budget(self):
        """The bug: template's $500/day silently replaced the user's $20/day."""
        payload = await self._run(
            meta_ads.create_adset, self.BODY, {**self.BASE_TEMPLATE, "daily_budget": "50000"}
        )
        self.assertEqual(payload["daily_budget"], 2000)

    async def test_explicit_budget_clears_template_lifetime_budget(self):
        """Meta rejects daily_budget and lifetime_budget together."""
        payload = await self._run(
            meta_ads.create_adset, self.BODY, {**self.BASE_TEMPLATE, "lifetime_budget": "100000"}
        )
        self.assertEqual(payload["daily_budget"], 2000)
        self.assertNotIn("lifetime_budget", payload)

    async def test_budget_uses_account_currency_not_assumed_usd(self):
        payload = await self._run(
            meta_ads.create_adset,
            self.BODY,
            {**self.BASE_TEMPLATE, "daily_budget": "50000"},
            currency="JPY",
        )
        self.assertEqual(payload["daily_budget"], 20)

    async def test_without_override_template_budget_is_preserved(self):
        """The COPY path must be untouched by the override fix."""
        body = {k: v for k, v in self.BODY.items() if k != "daily_budget"}
        body["optimization_goal"] = None
        payload = await self._run(
            meta_ads.create_adset, body, {**self.BASE_TEMPLATE, "daily_budget": "50000"}
        )
        self.assertEqual(payload["daily_budget"], "50000")


class AutomaticBiddingTest(_RouteHarness):
    TEMPLATE = {
        "billing_event": "IMPRESSIONS",
        "optimization_goal": "REACH",
        "promoted_object": APP_PROMOTED_OBJECT,
        "bid_strategy": "LOWEST_COST_WITH_BID_CAP",
        "bid_amount": "500",
    }

    async def test_automatic_bidding_drops_template_bid_cap(self):
        payload = await self._run(
            meta_ads.create_adset,
            {
                "template_adset_id": "t1", "campaign_id": "c1", "name": "N",
                "optimization_goal": "APP_INSTALLS", "daily_budget": "20",
                "automatic_bidding": True,
            },
            self.TEMPLATE,
        )
        self.assertNotIn("bid_amount", payload)
        self.assertNotIn("bid_strategy", payload)

    async def test_normal_copy_still_inherits_the_bid_strategy(self):
        payload = await self._run(
            meta_ads.create_adset,
            {"template_adset_id": "t1", "campaign_id": "c1", "name": "N"},
            self.TEMPLATE,
        )
        self.assertEqual(payload["bid_strategy"], "LOWEST_COST_WITH_BID_CAP")
        self.assertEqual(payload["bid_amount"], "500")


class PromotedObjectGuardTest(_RouteHarness):
    BODY = {
        "template_adset_id": "t1", "campaign_id": "c1", "name": "N",
        "optimization_goal": "APP_INSTALLS", "daily_budget": "20", "automatic_bidding": True,
    }

    async def test_web_pixel_template_is_rejected_with_a_clear_message(self):
        with self.assertRaises(HTTPException) as ctx:
            await self._run(
                meta_ads.create_adset,
                self.BODY,
                {"billing_event": "IMPRESSIONS", "optimization_goal": "REACH",
                 "promoted_object": {"pixel_id": "px1"}},
            )
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("promote an app", ctx.exception.detail)

    async def test_missing_promoted_object_is_rejected(self):
        with self.assertRaises(HTTPException) as ctx:
            await self._run(
                meta_ads.create_adset,
                self.BODY,
                {"billing_event": "IMPRESSIONS", "optimization_goal": "REACH"},
            )
        self.assertEqual(ctx.exception.status_code, 400)

    async def test_app_template_is_accepted(self):
        payload = await self._run(
            meta_ads.create_adset,
            self.BODY,
            {"billing_event": "IMPRESSIONS", "optimization_goal": "REACH",
             "promoted_object": APP_PROMOTED_OBJECT},
        )
        self.assertEqual(payload["optimization_goal"], "APP_INSTALLS")
        self.assertEqual(payload["promoted_object"], APP_PROMOTED_OBJECT)


class CampaignBudgetTest(_RouteHarness):
    async def test_app_install_campaign_drops_template_campaign_budget(self):
        """A campaign budget collides with the ad set budget the user entered."""
        payload = await self._run(
            meta_ads.create_campaign,
            {"template_campaign_id": "tc1", "name": "N", "optimization": "APP_INSTALLS"},
            {"objective": "OUTCOME_SALES", "daily_budget": "100000",
             "bid_strategy": "LOWEST_COST_WITH_BID_CAP"},
        )
        self.assertNotIn("daily_budget", payload)
        self.assertNotIn("lifetime_budget", payload)
        self.assertNotIn("bid_strategy", payload)
        self.assertEqual(payload["objective"], "OUTCOME_APP_PROMOTION")
        self.assertEqual(payload["status"], "PAUSED")
        # Budgets now live on the ad set, so Meta requires this flag.
        self.assertIn("is_adset_budget_sharing_enabled", payload)

    async def test_copy_path_still_carries_the_campaign_budget(self):
        payload = await self._run(
            meta_ads.create_campaign,
            {"template_campaign_id": "tc1", "name": "N"},
            {"objective": "OUTCOME_SALES", "daily_budget": "100000"},
        )
        self.assertEqual(payload["daily_budget"], "100000")
        self.assertEqual(payload["objective"], "OUTCOME_SALES")
        self.assertEqual(payload["status"], "ACTIVE")
        # Campaign budget present, so the flag must NOT be sent (PR #29 rule).
        self.assertNotIn("is_adset_budget_sharing_enabled", payload)

    async def test_adset_budget_campaign_keeps_the_sharing_flag(self):
        """PR #29 behaviour must survive the payload-keyed rewrite."""
        payload = await self._run(
            meta_ads.create_campaign,
            {"template_campaign_id": "tc1", "name": "N"},
            {"objective": "OUTCOME_SALES", "is_adset_budget_sharing_enabled": True},
        )
        self.assertIs(payload["is_adset_budget_sharing_enabled"], True)

    async def test_older_template_defaults_the_sharing_flag_to_false(self):
        payload = await self._run(
            meta_ads.create_campaign,
            {"template_campaign_id": "tc1", "name": "N"},
            {"objective": "OUTCOME_SALES"},
        )
        self.assertIs(payload["is_adset_budget_sharing_enabled"], False)


class ExplicitPurchaseAppTest(_RouteHarness):
    IDENTITY = {
        "application_id": "222222",
        "object_store_url": "https://apps.apple.com/us/app/example-app/id333333",
    }
    APPS = [{"id": "222222", "object_store_urls": {"ios": "https://apps.apple.com/app/id333333"}}]
    CAMPAIGN = {
        "account_id": "123", "objective": "OUTCOME_APP_PROMOTION",
        "status": "PAUSED", "promoted_object": IDENTITY,
    }
    ADSET = {
        "account_id": "123", "optimization_goal": "OFFSITE_CONVERSIONS",
        "promoted_object": {"application_id": "111111", "custom_event_type": "PURCHASE", "pixel_id": "old"},
        "daily_budget": "50000", "lifetime_budget": "100000",
        "bid_strategy": "LOWEST_COST_WITH_BID_CAP", "bid_amount": "10000",
        "targeting": {"geo_locations": {"countries": ["US"]}},
        "campaign_attribution": "AEM",
        "attribution_spec": [{"event_type": "CLICK_THROUGH", "window_days": 7}],
        "destination_type": "APP",
    }
    CAMPAIGN_BODY = {"template_campaign_id": "tc1", "name": "Example App", **IDENTITY}
    ADSET_BODY = {"template_adset_id": "t1", "campaign_id": "parent1", "name": "Example App", "daily_budget": "75", **IDENTITY}

    async def test_campaign_replaces_app_and_stays_paused_without_template_budget(self):
        payload = await self._run(meta_ads.create_campaign, self.CAMPAIGN_BODY,
            {**self.CAMPAIGN, "promoted_object": {"application_id": "old"},
             "daily_budget": "50000", "spend_cap": "100000", "bid_strategy": "LOWEST_COST_WITH_BID_CAP"}, apps=self.APPS)
        self.assertEqual(payload["promoted_object"], self.IDENTITY)
        self.assertEqual(payload["status"], "PAUSED")
        for key in ("daily_budget", "lifetime_budget", "spend_cap", "bid_strategy"):
            self.assertNotIn(key, payload)
        self.assertIn("is_adset_budget_sharing_enabled", payload)

    async def test_adset_uses_target_purchase_and_exact_daily_budget(self):
        payload = await self._run(meta_ads.create_adset, self.ADSET_BODY, self.ADSET, apps=self.APPS, parent=self.CAMPAIGN)
        self.assertEqual(payload["promoted_object"], {**self.IDENTITY, "custom_event_type": "PURCHASE"})
        self.assertEqual(payload["optimization_goal"], "OFFSITE_CONVERSIONS")
        self.assertEqual(payload["daily_budget"], 7500)
        self.assertEqual(payload["targeting"], self.ADSET["targeting"])
        self.assertEqual(payload["bid_strategy"], "LOWEST_COST_WITHOUT_CAP")
        for field in ("campaign_attribution", "attribution_spec", "destination_type"):
            self.assertEqual(payload[field], self.ADSET[field])
        for key in ("lifetime_budget", "bid_amount"):
            self.assertNotIn(key, payload)

    async def test_override_does_not_invent_attribution_or_destination(self):
        template = {key: value for key, value in self.ADSET.items()
                    if key not in {"attribution_spec", "destination_type"}}
        payload = await self._run(meta_ads.create_adset, self.ADSET_BODY, template, apps=self.APPS, parent=self.CAMPAIGN)
        self.assertNotIn("attribution_spec", payload)
        self.assertNotIn("destination_type", payload)

    async def test_meta_legacy_itunes_url_matches_https_store_url(self):
        apps = [{"id": "222222", "object_store_urls": {
            "google_play": "http://play.google.com/store/apps/details?id=com.example.sleep",
            "itunes": "http://itunes.apple.com/app/id333333",
        }}]
        payload = await self._run(meta_ads.create_campaign, self.CAMPAIGN_BODY, self.CAMPAIGN, apps=apps)
        self.assertEqual(payload["promoted_object"], self.IDENTITY)

    async def test_parent_mismatch_or_active_or_campaign_budget_fails_before_write(self):
        for change in (
            {"promoted_object": {**self.IDENTITY, "application_id": "111111"}},
            {"promoted_object": {**self.IDENTITY, "object_store_url": "https://apps.apple.com/app/id444444"}},
            {"account_id": "999"}, {"status": "ACTIVE"},
            {"daily_budget": "7500"}, {"objective": "OUTCOME_SALES"},
        ):
            with self.subTest(change=change), self.assertRaises(HTTPException) as ctx:
                await self._run(meta_ads.create_adset, self.ADSET_BODY, self.ADSET, apps=self.APPS, parent={**self.CAMPAIGN, **change})
            self.assertEqual(ctx.exception.status_code, 400)
            self.assertIsNone(self.client.payload)

    async def test_unadvertisable_app_or_wrong_store_fails_before_write(self):
        for apps in ([], [{"id": "222222", "object_store_urls": ["https://apps.apple.com/app/id444444"]}]):
            with self.subTest(apps=apps), self.assertRaises(HTTPException) as ctx:
                await self._run(meta_ads.create_campaign, self.CAMPAIGN_BODY, self.CAMPAIGN, apps=apps)
            self.assertEqual(ctx.exception.status_code, 400)
            self.assertIsNone(self.client.payload)

    async def test_wrong_account_template_fails_before_write(self):
        with self.assertRaises(HTTPException):
            await self._run(meta_ads.create_campaign, self.CAMPAIGN_BODY, {**self.CAMPAIGN, "account_id": "999"}, apps=self.APPS)
        self.assertIsNone(self.client.payload)

    async def test_non_app_campaign_template_fails_before_write(self):
        with self.assertRaises(HTTPException):
            await self._run(meta_ads.create_campaign, self.CAMPAIGN_BODY, {**self.CAMPAIGN, "objective": "OUTCOME_SALES"}, apps=self.APPS)
        self.assertIsNone(self.client.payload)

    async def test_non_conversion_template_fails_before_write(self):
        with self.assertRaises(HTTPException):
            await self._run(meta_ads.create_adset, self.ADSET_BODY, {**self.ADSET, "optimization_goal": "APP_INSTALLS"}, apps=self.APPS, parent=self.CAMPAIGN)
        self.assertIsNone(self.client.payload)

    async def test_partial_override_and_wrong_event_fail_before_network(self):
        for identity in ({"application_id": "222222"}, {"object_store_url": self.IDENTITY["object_store_url"]}, {**self.IDENTITY, "custom_event_type": "INSTALL"}):
            with self.subTest(identity=identity), self.assertRaises(HTTPException) as ctx:
                await self._run(meta_ads.create_campaign, {"template_campaign_id": "t1", "name": "N", **identity}, self.CAMPAIGN)
            self.assertEqual(ctx.exception.status_code, 400)
            self.assertIsNone(self.client.payload)


if __name__ == "__main__":
    unittest.main()
