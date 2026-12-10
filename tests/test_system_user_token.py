"""Tests for the optional Meta system-user token resolver."""
import asyncio
import importlib
import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import meta_token_resolver as r

ROOT = Path(__file__).resolve().parent.parent


def _session(data):
    return lambda request, key, default=None: data.get(key, default)


def _ctx(workspace_id="examplehq", error=None):
    return SimpleNamespace(workspace_id=workspace_id, resolution_error=error)


class ResolverTests(unittest.TestCase):
    def _resolve(self, session, ctx, env):
        with patch.object(r.session_manager, "get_session_data", _session(session)), \
             patch.object(r.commercial_access, "resolve_request_access", return_value=ctx):
            return r.resolve_upload_tokens(object(), env=env)

    def test_env_unset_uses_session(self):
        t = self._resolve({"access_token": "u", "meta_user_id": "1"}, _ctx(), {})
        self.assertEqual((t.access_token, t.page_access_token, t.source), ("u", "u", "session"))

    def test_session_page_token_kept(self):
        t = self._resolve({"access_token": "u", "page_access_token": "p"}, _ctx(), {})
        self.assertEqual((t.access_token, t.page_access_token), ("u", "p"))

    def test_system_user_when_allowlisted(self):
        t = self._resolve({"access_token": "u", "meta_user_id": "1"}, _ctx("ExampleHQ"),
                          {"META_SYSTEM_USER_TOKEN": " sys "})
        self.assertEqual((t.access_token, t.page_access_token, t.source), ("sys", "sys", "system_user"))

    def test_not_allowlisted_uses_session(self):
        t = self._resolve({"access_token": "u", "meta_user_id": "1"}, _ctx("other"),
                          {"META_SYSTEM_USER_TOKEN": "sys"})
        self.assertEqual((t.access_token, t.source), ("u", "session"))

    def test_closed_context_uses_session(self):
        t = self._resolve({"access_token": "u", "meta_user_id": "1"}, _ctx("examplehq", "identity_missing"),
                          {"META_SYSTEM_USER_TOKEN": "sys"})
        self.assertEqual(t.source, "session")

    def test_resolver_exception_uses_session(self):
        with patch.object(r.session_manager, "get_session_data", _session({"access_token": "u", "meta_user_id": "1"})), \
             patch.object(r.commercial_access, "resolve_request_access", side_effect=RuntimeError):
            t = r.resolve_upload_tokens(object(), env={"META_SYSTEM_USER_TOKEN": "sys"})
        self.assertEqual(t.source, "session")

    def test_no_meta_user_id(self):
        t = self._resolve({"access_token": "u"}, _ctx(), {"META_SYSTEM_USER_TOKEN": "sys"})
        self.assertEqual((t.access_token, t.source), ("u", "session"))
        t = self._resolve({}, _ctx(), {"META_SYSTEM_USER_TOKEN": "sys"})
        self.assertEqual((t.access_token, t.page_access_token, t.source), (None, None, "none"))

    def test_config_parsing(self):
        import config
        with patch.dict(os.environ, {"META_SYSTEM_USER_WORKSPACE_IDS": " ExampleHQ , Acme,, ",
                                     "META_SYSTEM_USER_TOKEN": "  "}):
            importlib.reload(config)
            self.assertEqual(config.META_SYSTEM_USER_WORKSPACE_IDS, frozenset({"examplehq", "acme"}))
            self.assertIsNone(config.META_SYSTEM_USER_TOKEN)
        importlib.reload(config)

    def test_app_uses_resolver(self):
        src = (ROOT / "app_simple.py").read_text()
        self.assertEqual(
            src.count("tokens = await resolve_upload_tokens_for_account(request, account_id, page_id)"), 2
        )
        self.assertNotIn("tokens = resolve_upload_tokens(request)", src)
        self.assertIn("token_source", src)


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class _FakeClient:
    """Stands in for httpx.AsyncClient; records calls, returns queued payloads."""

    calls = []
    payloads = []

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, url, params=None):
        _FakeClient.calls.append((url, dict(params or {})))
        item = _FakeClient.payloads.pop(0)
        if isinstance(item, Exception):
            raise item
        return _FakeResponse(item)


class AccountFallbackTests(unittest.TestCase):
    SESSION = {"access_token": "u", "page_access_token": "p", "meta_user_id": "1"}
    ENV = {"META_SYSTEM_USER_TOKEN": "sys"}

    def setUp(self):
        r._reset_system_access_cache_for_tests()
        _FakeClient.calls = []
        _FakeClient.payloads = []

    def _resolve_for_account(self, account_id, payloads, page_id="p1", session=None):
        _FakeClient.payloads = list(payloads)
        with patch.object(r.session_manager, "get_session_data", _session(session or self.SESSION)), \
             patch.object(r.commercial_access, "resolve_request_access", return_value=_ctx()), \
             patch.object(r.httpx, "AsyncClient", _FakeClient):
            return asyncio.run(
                r.resolve_upload_tokens_for_account(object(), account_id, page_id, env=self.ENV)
            )

    def test_system_user_kept_when_page_assigned(self):
        t = self._resolve_for_account("act_123", [{"data": [{"id": "p1"}, {"id": "p9"}]}])
        self.assertEqual((t.access_token, t.page_access_token, t.source), ("sys", "sys", "system_user"))
        url, params = _FakeClient.calls[0]
        self.assertTrue(url.endswith("/act_123/promote_pages"))
        self.assertEqual(params["access_token"], "sys")

    def test_falls_back_when_account_not_assigned(self):
        no_access = {"error": {"code": 200, "type": "OAuthException",
                               "message": "(#200) Ad account owner has NOT grant ads_management"}}
        t = self._resolve_for_account("act_100000000000002", [no_access])
        self.assertEqual((t.access_token, t.page_access_token, t.source), ("u", "p", "session"))

    def test_falls_back_when_page_not_assigned(self):
        """Account assigned but the selected Page is not (the MaxRewards Neo shape)."""
        t = self._resolve_for_account("123", [{"data": [{"id": "p9"}]}], page_id="p1")
        self.assertEqual(t.source, "session")
        t = self._resolve_for_account("123", [], page_id="p9")  # cached list, no new call
        self.assertEqual(t.source, "system_user")
        self.assertEqual(len(_FakeClient.calls), 1)

    def test_falls_back_when_account_has_no_pages(self):
        t = self._resolve_for_account("123", [{"data": []}])
        self.assertEqual(t.source, "session")

    def test_falls_back_without_selected_page(self):
        t = self._resolve_for_account("123", [{"data": [{"id": "p1"}]}], page_id=None)
        self.assertEqual(t.source, "session")

    def test_no_access_is_cached_per_account(self):
        no_access = {"error": {"code": 200, "message": "nope"}}
        self._resolve_for_account("123", [no_access])
        t = self._resolve_for_account("act_123", [])  # no payload queued: a 2nd call would fail
        self.assertEqual(t.source, "session")
        self.assertEqual(len(_FakeClient.calls), 1)
        t = self._resolve_for_account("456", [{"data": [{"id": "p1"}]}])
        self.assertEqual(t.source, "system_user")
        self.assertEqual(len(_FakeClient.calls), 2)

    def test_transient_error_falls_back_without_caching(self):
        t = self._resolve_for_account("123", [RuntimeError("boom")])
        self.assertEqual(t.source, "session")
        t = self._resolve_for_account("123", [{"error": {"code": 2, "message": "temporary"}}])
        self.assertEqual(t.source, "session")
        t = self._resolve_for_account("123", [{"data": [{"id": "p1"}]}])
        self.assertEqual(t.source, "system_user")
        self.assertEqual(len(_FakeClient.calls), 3)

    def test_no_session_token_keeps_system_user(self):
        no_access = {"error": {"code": 200, "message": "nope"}}
        t = self._resolve_for_account("123", [no_access], session={"meta_user_id": "1"})
        self.assertEqual((t.access_token, t.source), ("sys", "system_user"))

    def test_session_source_skips_probe(self):
        with patch.object(r.session_manager, "get_session_data", _session(self.SESSION)), \
             patch.object(r.commercial_access, "resolve_request_access", return_value=_ctx("other")), \
             patch.object(r.httpx, "AsyncClient", _FakeClient):
            t = asyncio.run(r.resolve_upload_tokens_for_account(object(), "123", "p1", env=self.ENV))
        self.assertEqual(t.source, "session")
        self.assertEqual(_FakeClient.calls, [])


class PublicBridgePoolTests(unittest.TestCase):
    ENV = {
        "ENVIRONMENT": "production",
        "COMMERCIAL_PUBLIC_ACCESS_ENABLED": "true",
        "META_SYSTEM_USER_TOKEN": "sys",
        "META_SYSTEM_USER_WORKSPACE_IDS": "examplehq",
    }

    def setUp(self):
        r._reset_system_access_cache_for_tests()
        _FakeClient.calls = []
        _FakeClient.payloads = []

    def _resolve(self, payloads, *, session=None, page_id="p1"):
        _FakeClient.payloads = list(payloads)
        if session is None:
            session = {"access_token": "human-a", "page_access_token": "claimed-page",
                       "meta_user_id": "verified-human"}
        with patch.object(r.session_manager, "get_session_data", _session(session)), \
             patch.object(r.commercial_access, "resolve_request_access", return_value=_ctx()), \
             patch.object(r.httpx, "AsyncClient", _FakeClient):
            return asyncio.run(r.resolve_upload_tokens_for_account(
                object(), "act_123", page_id, env=self.ENV
            ))

    def test_other_human_without_account_access_cannot_use_pool(self):
        t = self._resolve([{"data": [{"id": "p1"}]},
                           {"error": {"code": 200, "message": "account denied"}}])
        self.assertEqual((t.access_token, t.source), ("human-a", "session"))
        self.assertEqual([c[1]["access_token"] for c in _FakeClient.calls], ["sys", "human-a"])

    def test_human_missing_selected_page_cannot_use_pool(self):
        t = self._resolve([{"data": [{"id": "p1"}]}, {"data": [{"id": "p9"}]}])
        self.assertEqual(t.source, "session")

    def test_inconclusive_human_proof_cannot_use_pool(self):
        for failure in (RuntimeError("offline"), None,
                        {"error": {"code": 2, "message": "temporary"}}):
            with self.subTest(failure=failure):
                r._reset_system_access_cache_for_tests()
                t = self._resolve([{"data": [{"id": "p1"}]}, failure])
                self.assertEqual((t.access_token, t.source), ("human-a", "session"))

    def test_missing_personal_token_never_uses_pool(self):
        t = self._resolve([{"data": [{"id": "p1"}]}],
                          session={"meta_user_id": "verified-human", "page_access_token": "claimed-page"})
        self.assertEqual((t.access_token, t.source), (None, "none"))

    def test_authorized_human_and_page_can_use_pool(self):
        t = self._resolve([{"data": [{"id": "p1"}]}, {"data": [{"id": "p1"}]}])
        self.assertEqual((t.access_token, t.source), ("sys", "system_user"))

    def test_business_cache_cannot_satisfy_human_proof(self):
        t = self._resolve([{"data": [{"id": "p1"}]},
                           {"error": {"code": 200, "message": "account denied"}}])
        self.assertEqual(t.source, "session")
        self.assertEqual(len(_FakeClient.calls), 2)

    def test_one_human_cannot_borrow_another_humans_cache(self):
        self.assertEqual(self._resolve([{"data": [{"id": "p1"}]},
                                        {"data": [{"id": "p1"}]}]).source, "system_user")
        t = self._resolve([{"error": {"code": 200, "message": "account denied"}}],
                          session={"access_token": "human-b", "meta_user_id": "another-human"})
        self.assertEqual((t.access_token, t.source), ("human-b", "session"))
        self.assertEqual([c[1]["access_token"] for c in _FakeClient.calls],
                         ["sys", "human-a", "human-b"])

    def test_direct_resolver_cannot_hand_out_pool_in_public_bridge(self):
        with patch.object(r.session_manager, "get_session_data", _session({
                "access_token": "human-a", "meta_user_id": "verified-human"})), \
             patch.object(r.commercial_access, "resolve_request_access", return_value=_ctx()):
            t = r.resolve_upload_tokens(object(), env=self.ENV)
        self.assertEqual((t.access_token, t.source), ("human-a", "session"))

    def test_noncanonical_account_never_probes_or_uses_public_pool(self):
        for account_id in ("act_123/other", "123?fields=id", "123#fragment", "１２３"):
            with self.subTest(account_id=account_id):
                _FakeClient.calls = []
                _FakeClient.payloads = [{"data": [{"id": "p1"}]},
                                        {"data": [{"id": "p1"}]}]
                with patch.object(r.session_manager, "get_session_data", _session({
                        "access_token": "human-a", "meta_user_id": "verified-human"})), \
                     patch.object(r.commercial_access, "resolve_request_access", return_value=_ctx()), \
                     patch.object(r.httpx, "AsyncClient", _FakeClient):
                    t = asyncio.run(r.resolve_upload_tokens_for_account(
                        object(), account_id, "p1", env=self.ENV
                    ))
                self.assertEqual((t.access_token, t.source), ("human-a", "session"))
                self.assertEqual(_FakeClient.calls, [])

    def test_directory_backed_production_keeps_existing_pool_behavior(self):
        env = dict(self.ENV, COMMERCIAL_PUBLIC_ACCESS_ENABLED="false")
        with patch.object(r.session_manager, "get_session_data", _session({
                "meta_user_id": "directory-member"})), \
             patch.object(r.commercial_access, "resolve_request_access", return_value=_ctx()), \
             patch.object(r.httpx, "AsyncClient", _FakeClient):
            _FakeClient.payloads = [{"data": [{"id": "p1"}]}]
            t = asyncio.run(r.resolve_upload_tokens_for_account(
                object(), "act_123", "p1", env=env
            ))
        self.assertEqual((t.access_token, t.source), ("sys", "system_user"))
        self.assertEqual([c[1]["access_token"] for c in _FakeClient.calls], ["sys"])


class PreflightPromoteCacheIsPerTokenTest(unittest.IsolatedAsyncioTestCase):
    """The system user and an operator can see different Pages on one account."""

    async def test_cache_does_not_leak_between_tokens(self):
        import preflight
        from fastapi import HTTPException
        preflight._promote_pages_cache.clear()
        _FakeClient.calls = []
        _FakeClient.payloads = [{"data": [{"id": "p1"}]}, {"data": [{"id": "p1"}, {"id": "p2"}]}]
        with patch.object(preflight.httpx, "AsyncClient", _FakeClient):
            await preflight.validate_page_for_account("sys", "act_123", "p1")
            with self.assertRaises(HTTPException):
                await preflight.validate_page_for_account("sys", "act_123", "p2")  # cached sys view
            await preflight.validate_page_for_account("u", "act_123", "p2")  # fresh call for u
        self.assertEqual([c[1]["access_token"] for c in _FakeClient.calls], ["sys", "u"])
        preflight._promote_pages_cache.clear()
