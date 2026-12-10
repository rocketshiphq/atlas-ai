import unittest
from unittest.mock import AsyncMock, patch

import facebook_service
from facebook_service import FacebookService, extract_template_primary_text


class _TemplateResponse:
    def json(self):
        return {"creative": {"asset_feed_spec": {"bodies": [{"text": "Template copy"}]}}}


class _TemplateClient:
    def __init__(self):
        self.params = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def get(self, _url, params):
        self.params = params
        return _TemplateResponse()


class TemplatePrimaryTextTest(unittest.IsolatedAsyncioTestCase):
    async def test_ignt_template_without_copy_cannot_create_a_textless_ad(self):
        # The shape Meta returned in production for an app-install template.
        template = {"creative": {"title": "Example Puzzles: Puzzles Made Fun",
                    "object_story_spec": {"video_data": {
                        "title": "Example Puzzles: Puzzles Made Fun",
                        "call_to_action": {"type": "INSTALL_MOBILE_APP", "value": {
                            "link": "http://play.google.com/store/apps/details?id=com.example.puzzles"}}}}}}
        service = FacebookService("test-token")
        with patch.object(service, "_post_ad_with_retry", AsyncMock(return_value=("textless_ad", None))) as post:
            ad_id, error = await service.create_ad(
                template, "video_1", "video", "adset_1", "Puzzle", "123", "page_1"
            )
        self.assertIsNone(ad_id)
        self.assertIn("primary text", error.lower())
        post.assert_not_awaited()

    def test_standard_primary_text_takes_precedence_over_asset_feed(self):
        creative = {
            "body": "Top-level copy",
            "object_story_spec": {"link_data": {"message": "Link copy"}},
            "asset_feed_spec": {"bodies": [{"text": "Feed copy"}]},
        }
        self.assertEqual(extract_template_primary_text(creative), "Link copy")

    async def test_template_fetch_requests_asset_feed_bodies(self):
        client = _TemplateClient()
        service = FacebookService("test-token")
        with patch.object(facebook_service.httpx, "AsyncClient", return_value=client):
            template = await service.get_template_ad_data("template_1")

        self.assertEqual(template["creative"]["asset_feed_spec"]["bodies"][0]["text"], "Template copy")
        self.assertIn("asset_feed_spec{bodies}", client.params["fields"])

    async def test_new_ads_copy_primary_text_from_asset_feed_template(self):
        service = FacebookService("test-token")
        template = {
            "creative": {
                "asset_feed_spec": {"bodies": [{"text": "Template copy"}]},
                "object_story_spec": {"link_data": {"link": "https://example.com"}},
            }
        }

        for asset_type, field in (("image", "link_data"), ("video", "video_data")):
            with self.subTest(asset_type=asset_type):
                post = AsyncMock(return_value=("ad_1", None))
                with patch.object(service, "_post_ad_with_retry", post):
                    await service.create_ad(
                        template, "asset_1", asset_type, "adset_1", "New ad", "123", "page_1"
                    )
                payload = post.await_args.args[1]
                self.assertEqual(
                    payload["creative"]["object_story_spec"][field].get("message"),
                    "Template copy",
                )

    async def test_explicit_primary_text_overrides_template_copy(self):
        service = FacebookService("test-token")
        template = {"creative": {"body": "Template copy"}}
        with patch.object(service, "_create_verified_ad", AsyncMock(return_value=("ad_1", None))) as create:
            result = await service.create_ad(
                template, "hash_1", "image", "adset_1", "Puzzle", "123", "page_1",
                ad_copy={"primary_text": "Explicit copy"},
            )
        self.assertEqual(result, ("ad_1", None))
        self.assertEqual(create.await_args.args[1]["creative"]["object_story_spec"]["link_data"]["message"], "Explicit copy")

    async def test_template_three_primary_texts_survive_image_and_video_creation(self):
        service = FacebookService("test-token")
        texts = ["First approved copy", "Second approved copy", "Third approved copy"]
        template = {"creative": {"body": texts[0], "title": "Puzzle",
                    "asset_feed_spec": {"bodies": [{"text": t} for t in texts]}}}
        for asset_type in ("image", "video"):
            with self.subTest(asset_type=asset_type):
                with patch.object(service, "_create_verified_ad", AsyncMock(return_value=("ad_1", None))) as create:
                    await service.create_ad(template, "asset_1", asset_type, "adset_1", "Puzzle", "123", "page_1")
                creative = create.await_args.args[1]["creative"]
                self.assertEqual([b["text"] for b in creative.get("asset_feed_spec", {}).get("bodies", [])], texts)
                self.assertEqual(creative["asset_feed_spec"]["optimization_type"], "DEGREES_OF_FREEDOM")

    async def test_explicit_single_primary_text_replaces_all_template_variants(self):
        service = FacebookService("test-token")
        template = {"creative": {"asset_feed_spec": {"bodies": [{"text": t} for t in ["First", "Second", "Third"]]}}}
        with patch.object(service, "_create_verified_ad", AsyncMock(return_value=("ad_1", None))) as create:
            await service.create_ad(template, "asset_1", "image", "adset_1", "Puzzle", "123", "page_1",
                                    ad_copy={"primary_text": "My explicit copy"})
        creative = create.await_args.args[1]["creative"]
        self.assertEqual(facebook_service.creative_copy_fields(creative)["primary text"], {"My explicit copy"})

    async def test_batch_primary_text_list_survives_alongside_scalar_preview(self):
        service = FacebookService("test-token")
        texts = ["First", "Second", "Third"]
        with patch.object(service, "_create_verified_ad", AsyncMock(return_value=("ad_1", None))) as create:
            await service.create_ad({"creative": {}}, "hash_1", "image", "adset_1", "Puzzle", "123", "page_1",
                                    ad_copy={"primary_text": texts[0], "primary_texts": texts})
        self.assertEqual(facebook_service.creative_copy_fields(create.await_args.args[1]["creative"])["primary text"], set(texts))

    async def test_expanded_template_pool_is_preserved_without_a_five_option_cap(self):
        service = FacebookService("test-token")
        texts = [f"Existing template text {i}" for i in range(8)]
        template = {"creative": {"asset_feed_spec": {"bodies": [{"text": t} for t in texts]}}}
        with patch.object(service, "_create_verified_ad", AsyncMock(return_value=("ad_1", None))) as create:
            ad_id, error = await service.create_ad(template, "hash_1", "image", "adset_1", "Puzzle", "123", "page_1")
        self.assertEqual(ad_id, "ad_1")
        self.assertIsNone(error)
        self.assertEqual([b["text"] for b in create.await_args.args[1]["creative"]["asset_feed_spec"]["bodies"]], texts)

    async def test_placement_customization_never_silently_discards_text_options(self):
        service = FacebookService("test-token")
        with patch.object(service, "_create_verified_ad", new_callable=AsyncMock) as create:
            result = await service.create_placement_customized_ad(
                {"base_name": "Puzzle", "assets": []}, "adset_1", "Puzzle", "123", "page_1",
                "First", "Puzzle", "https://example.com", primary_texts=["First", "Second", "Third"]
            )
        self.assertIn("individually", result["error"])
        create.assert_not_awaited()

    async def test_dynamic_ad_never_silently_truncates_an_expanded_text_pool(self):
        service = FacebookService("test-token")
        with patch.object(service, "_create_verified_ad", new_callable=AsyncMock) as create:
            result = await service.create_dynamic_ad(
                [{"id": "hash_1", "type": "image"}], "adset_1", "Ad", "123", "page_1",
                ["Headline"], [str(i) for i in range(8)], "https://example.com"
            )
        self.assertIn("at most 5", result["error"])
        create.assert_not_awaited()


class SavedAdValidationTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.service = FacebookService("test-token")
        self.creative = {"object_story_spec": {"page_id": "page_1", "link_data": {
            "message": "Selected copy", "name": "Puzzle", "link": "https://example.com",
            "call_to_action": {"type": "PLAY_GAME", "value": {"link": "https://example.com"}}
        }}}
        self.payload = {"creative": self.creative, "status": "ACTIVE"}

    async def _create(self, saved, activation=None):
        client = AsyncMock()
        client.__aenter__.return_value = client
        response = unittest.mock.Mock()
        if isinstance(saved, list):
            response.json.side_effect = saved
        else:
            response.json.return_value = saved
        client.get.return_value = response
        activated = unittest.mock.Mock()
        activated.json.return_value = activation or {"success": True}
        client.post.return_value = activated
        with patch.object(self.service, "_post_ad_with_retry", AsyncMock(return_value=("ad_1", None))) as create, \
             patch.object(facebook_service.httpx, "AsyncClient", return_value=client), \
             patch.object(facebook_service.asyncio, "sleep", new_callable=AsyncMock):
            result = await self.service._create_verified_ad("url", self.payload, "123", "Puzzle")
        return result, create, client

    async def test_saved_copy_is_checked_before_activation(self):
        result, create, client = await self._create({"creative": self.creative})
        self.assertEqual(result, ("ad_1", None))
        self.assertEqual(create.await_args.args[1]["status"], "PAUSED")
        self.assertEqual(client.post.await_args.kwargs["json"], {"status": "ACTIVE"})
        self.assertEqual(self.payload["status"], "ACTIVE")

    async def test_meta_dropping_each_required_field_keeps_ad_paused(self):
        import copy
        for field in ("message", "name", "link", "call_to_action"):
            with self.subTest(field=field):
                saved = copy.deepcopy(self.creative)
                del saved["object_story_spec"]["link_data"][field]
                # Link has two representations, so remove both to simulate loss.
                if field == "link":
                    saved["object_story_spec"]["link_data"]["call_to_action"]["value"] = {}
                result, create, client = await self._create({"creative": saved})
                self.assertIsNone(result[0])
                self.assertIn("ad_1", result[1])
                self.assertIn("paused", result[1].lower())
                client.post.assert_not_awaited()
                create.assert_awaited_once()

    async def test_readback_error_does_not_recreate_or_activate_ad(self):
        result, create, client = await self._create({"error": {"code": 2}})
        self.assertIsNone(result[0])
        self.assertIn("ad_1", result[1])
        client.post.assert_not_awaited()
        create.assert_awaited_once()

    async def test_eventual_readback_retries_read_without_creating_another_ad(self):
        result, create, client = await self._create([
            {"creative": {}}, {"creative": self.creative}
        ])
        self.assertEqual(result, ("ad_1", None))
        self.assertEqual(client.get.await_count, 2)
        create.assert_awaited_once()
        client.post.assert_awaited_once()

    async def test_saved_asset_feed_requires_every_text_variation(self):
        self.payload["creative"] = {"asset_feed_spec": {
            "bodies": [{"text": "First"}, {"text": "Second"}],
            "titles": [{"text": "Puzzle"}],
            "link_urls": [{"website_url": "https://example.com"}],
            "call_to_action_types": ["PLAY_GAME"]}}
        result, _, client = await self._create({"creative": {"asset_feed_spec": {
            **self.payload["creative"]["asset_feed_spec"], "bodies": [{"text": "First"}]}}})
        self.assertIsNone(result[0])
        client.post.assert_not_awaited()

    async def test_scalar_body_cannot_hide_a_missing_text_pool_option(self):
        self.payload["creative"] = {"asset_feed_spec": {
            "bodies": [{"text": "First"}, {"text": "Second"}, {"text": "Third"}]}}
        result, _, client = await self._create({"creative": {
            "body": "First", "asset_feed_spec": {"bodies": [{"text": "Second"}, {"text": "Third"}]}
        }})
        self.assertIsNone(result[0])
        client.post.assert_not_awaited()

    async def test_placement_ad_stays_paused_after_verification(self):
        self.payload["status"] = "PAUSED"
        result, _, client = await self._create({"creative": self.creative})
        self.assertEqual(result, ("ad_1", None))
        client.post.assert_not_awaited()

    async def test_activation_failure_reports_existing_ad_without_recreating(self):
        result, create, _ = await self._create({"creative": self.creative}, {"error": {"code": 200}})
        self.assertIsNone(result[0])
        self.assertIn("ad_1", result[1])
        create.assert_awaited_once()

    async def test_retry_recovery_requires_same_paused_adset_media_page_and_copy(self):
        import copy
        from datetime import datetime, timezone
        self.creative["object_story_spec"]["link_data"]["image_hash"] = "hash_1"
        expected = {**self.payload, "status": "PAUSED", "adset_id": "adset_1"}
        matching = {**expected, "id": "matching", "name": "Puzzle",
                    "created_time": datetime.now(timezone.utc).isoformat()}
        others = []
        for field, value in (("status", "ACTIVE"), ("adset_id", "other_adset")):
            others.append({**matching, "id": field, field: value})
        for field, value in (("message", "Wrong copy"), ("image_hash", "other_image")):
            wrong = copy.deepcopy(matching)
            wrong["id"] = field
            wrong["creative"]["object_story_spec"]["link_data"][field] = value
            others.append(wrong)
        wrong_page = copy.deepcopy(matching)
        wrong_page["creative"]["object_story_spec"]["page_id"] = "other_page"
        others.append(wrong_page)
        client = AsyncMock()
        client.__aenter__.return_value = client
        response = unittest.mock.Mock()
        response.json.return_value = {"data": others + [matching]}
        client.get.return_value = response
        with patch.object(facebook_service.httpx, "AsyncClient", return_value=client):
            recovered = await self.service._check_recently_created_ad("123", "Puzzle", expected)
        self.assertEqual(recovered, "matching")
