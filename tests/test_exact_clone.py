import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException

import exact_clone


TOKEN = "fixture-token"
ACCOUNT = "999"
PAGE = "300"
SOURCE_AD = "501"
TARGET_ADSET = "601"
NAME = "SleepSounds_exact_copy"
POST_ID = "300_7001"
INSTAGRAM = "400"
URL_TAGS = "utm_source=meta&utm_campaign=sleep"
APP = "123456789"
STORE = "https://apps.apple.com/app/id987654321"


def response(data, status=200):
    return httpx.Response(status, json=data)


class Graph:
    def __init__(self, *, pages=None, duplicates=None, saved=None, post_error=False,
                 target_app=APP, target_business="200", source_link=STORE,
                 source_cta_link=STORE, asset_feed=None, malformed_post=False,
                 readback_unavailable=False):
        self.posts = []
        self.pages = pages if pages is not None else [{"id": PAGE, "tasks": ["ADVERTISE"]}]
        self.duplicates = duplicates if duplicates is not None else []
        self.saved = saved
        self.post_error = post_error
        self.target_app = target_app
        self.target_business = target_business
        self.source_link = source_link
        self.source_cta_link = source_cta_link
        self.asset_feed = asset_feed
        self.malformed_post = malformed_post
        self.readback_unavailable = readback_unavailable

    async def __call__(self, request):
        path = request.url.path.split("/v23.0/")[-1]
        if request.method == "POST":
            self.posts.append((path, request))
            if self.post_error:
                raise httpx.ConnectError("connection lost after send", request=request)
            if self.malformed_post:
                return httpx.Response(200, content=b"not-json")
            return response({"id": "801"})
        if path == SOURCE_AD:
            return response({
                "id": SOURCE_AD, "name": "source", "account_id": "111", "adset_id": "222",
                "status": "ACTIVE",
                "creative": {
                    "id": "701", "actor_id": PAGE, "effective_object_story_id": POST_ID,
                    "instagram_user_id": INSTAGRAM, "url_tags": URL_TAGS,
                    "object_story_spec": {"page_id": PAGE, "instagram_user_id": INSTAGRAM,
                        "link_data": {"image_hash": "source-hash", "link": self.source_link,
                            "call_to_action": {"value": {"link": self.source_cta_link}}}},
                    **({"asset_feed_spec": self.asset_feed} if self.asset_feed is not None else {}),
                },
            })
        if path in {"222", TARGET_ADSET}:
            is_source = path == "222"
            return response({
                "id": path, "account_id": "111" if is_source else ACCOUNT,
                "promoted_object": {"application_id": APP if is_source else self.target_app, "custom_event_type": "PURCHASE",
                    "object_store_url": STORE},
            })
        if path in {"act_111", "act_999"}:
            business = "200" if path == "act_111" else self.target_business
            return response({"business": {"id": business}})
        if path == PAGE:
            return response({"id": PAGE, "business": {"id": "200"}, "is_published": True})
        if path == "me/accounts":
            return response({"data": self.pages})
        if path == TARGET_ADSET + "/ads":
            return response({"data": self.duplicates})
        if path == "801":
            if self.readback_unavailable:
                return response({"error": {"message": "readback unavailable"}}, status=503)
            if self.saved is not None:
                return response(self.saved)
            return response({
                "id": "801", "name": NAME, "account_id": ACCOUNT, "adset_id": TARGET_ADSET,
                "status": "PAUSED", "creative": {
                    "actor_id": PAGE, "effective_object_story_id": POST_ID,
                    "instagram_user_id": INSTAGRAM, "url_tags": URL_TAGS,
                },
            })
        raise AssertionError(f"Unexpected Graph request: {request.method} {path}")


def setup(monkeypatch, graph):
    account_check = AsyncMock()
    adset_check = AsyncMock()
    monkeypatch.setattr(exact_clone, "validate_account_for_upload", account_check)
    monkeypatch.setattr(exact_clone, "validate_target_adset_for_upload", adset_check)
    client = httpx.AsyncClient(transport=httpx.MockTransport(graph))
    return client, account_check, adset_check


def run(coro):
    return asyncio.run(coro)


def clone(client, *, page=PAGE, source=SOURCE_AD, adset=TARGET_ADSET):
    return exact_clone.clone_existing_app_ad(TOKEN, ACCOUNT, page, source, adset, NAME, client=client)


def test_success_creates_paused_with_exact_existing_post_identity(monkeypatch):
    graph = Graph()
    async def scenario():
        client, account_check, adset_check = setup(monkeypatch, graph)
        try:
            result = await clone(client)
        finally:
            await client.aclose()
        return result, account_check, adset_check
    result, account_check, adset_check = run(scenario())
    assert result["success"] and result["status"] == "PAUSED"
    assert graph.posts and len(graph.posts) == 1
    payload = __import__("json").loads(graph.posts[0][1].content)
    assert payload == {"name": NAME, "adset_id": TARGET_ADSET, "creative": {
        "object_story_id": POST_ID, "instagram_user_id": INSTAGRAM, "url_tags": URL_TAGS,
    }, "status": "PAUSED"}
    account_check.assert_awaited_once_with(TOKEN, ACCOUNT)
    adset_check.assert_awaited_once_with(TOKEN, ACCOUNT, TARGET_ADSET)


@pytest.mark.parametrize("case", ["page", "app", "source_link", "source_cta", "asset_feed", "business", "advertise"])
def test_preflight_identity_mismatches_reject_before_post(monkeypatch, case):
    graph = Graph(pages=[] if case == "advertise" else None,
                  target_app="different" if case == "app" else APP,
                  target_business="201" if case == "business" else "200",
                  source_link="https://apps.apple.com/app/id123123123" if case == "source_link" else STORE,
                  source_cta_link="https://apps.apple.com/app/id123123123" if case == "source_cta" else STORE,
                  asset_feed={"bodies": [{"text": "variant"}]} if case == "asset_feed" else None)
    async def scenario():
        client, *_ = setup(monkeypatch, graph)
        try:
            with pytest.raises(HTTPException) as exc:
                await clone(client, page="301" if case == "page" else PAGE)
            assert exc.value.status_code in ({403} if case == "advertise" else {400})
            assert graph.posts == []
        finally:
            await client.aclose()
    run(scenario())


def test_same_name_matching_paused_ad_is_reused_without_post(monkeypatch):
    duplicate = {"id": "802", "name": NAME, "status": "PAUSED", "creative": {
        "actor_id": PAGE, "effective_object_story_id": POST_ID,
        "instagram_user_id": INSTAGRAM, "url_tags": URL_TAGS}}
    graph = Graph(duplicates=[duplicate])
    async def scenario():
        client, *_ = setup(monkeypatch, graph)
        try:
            result = await clone(client)
        finally:
            await client.aclose()
        return result
    assert run(scenario())["reused"] is True
    assert graph.posts == []


def test_same_name_different_post_conflicts_without_post(monkeypatch):
    duplicate = {"id": "802", "name": NAME, "status": "PAUSED", "creative": {
        "actor_id": PAGE, "effective_object_story_id": "300_7002",
        "instagram_user_id": INSTAGRAM, "url_tags": URL_TAGS}}
    graph = Graph(duplicates=[duplicate])
    async def scenario():
        client, *_ = setup(monkeypatch, graph)
        try:
            with pytest.raises(HTTPException) as exc:
                await clone(client)
            assert exc.value.status_code == 409
            assert graph.posts == []
        finally:
            await client.aclose()
    run(scenario())


def test_bad_readback_returns_created_id_and_does_not_retry(monkeypatch):
    graph = Graph(saved={"id": "801", "name": NAME, "account_id": ACCOUNT,
        "adset_id": TARGET_ADSET, "status": "ACTIVE", "creative": {
            "actor_id": PAGE, "effective_object_story_id": POST_ID,
            "instagram_user_id": INSTAGRAM, "url_tags": URL_TAGS}})
    async def scenario():
        client, *_ = setup(monkeypatch, graph)
        try:
            result = await clone(client)
        finally:
            await client.aclose()
        return result
    result = run(scenario())
    assert result["success"] is False and result["ad_id"] == "801"
    assert result["warning"] and len(graph.posts) == 1


def test_uncertain_post_returns_502_without_retry(monkeypatch):
    graph = Graph(post_error=True)
    async def scenario():
        client, *_ = setup(monkeypatch, graph)
        try:
            with pytest.raises(HTTPException) as exc:
                await clone(client)
            assert exc.value.status_code == 502
            assert len(graph.posts) == 1
        finally:
            await client.aclose()
    run(scenario())


def test_malformed_post_json_returns_502_without_retry(monkeypatch):
    graph = Graph(malformed_post=True)
    async def scenario():
        client, *_ = setup(monkeypatch, graph)
        try:
            with pytest.raises(HTTPException) as exc:
                await clone(client)
            assert exc.value.status_code == 502
            assert len(graph.posts) == 1
        finally:
            await client.aclose()
    run(scenario())


def test_unavailable_created_ad_readback_returns_id_without_retry(monkeypatch):
    graph = Graph(readback_unavailable=True)
    async def scenario():
        client, *_ = setup(monkeypatch, graph)
        try:
            result = await clone(client)
        finally:
            await client.aclose()
        return result
    result = run(scenario())
    assert result["success"] is False and result["ad_id"] == "801"
    assert "readback is unavailable" in result["warning"]
    assert len(graph.posts) == 1
