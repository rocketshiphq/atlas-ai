"""Page-permission diagnostics.

Regression cover for a Page-access incident (2026-08-20): a user with ad-account
access but no Page role saw "make sure your user has page access AND the page is
connected to an ad account you own", which pointed at the ad-account link (which
was fine) instead of at their own missing Page role. The 404s also produced no
application log at all, so diagnosing it meant reconstructing the request path
from Cloud Run request logs.

These tests pin both fixes: the message must name the right cause, and every
user-visible failure must leave a log line behind.
"""
import logging
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

import preflight
from routes import meta_accounts


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class _FakeAsyncClient:
    """Returns promote_pages payload first, then the direct page probe."""

    def __init__(self, promote_payload, probe_payload):
        self._responses = [promote_payload, probe_payload]

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, url, **kwargs):
        payload = self._responses.pop(0) if self._responses else {}
        return _FakeResponse(payload)


# Meta error 10 = "your token has no role on this Page".
_ERROR_10 = {
    "error": {
        "code": 10,
        "message": "This endpoint requires the 'pages_read_engagement' permission",
    }
}


class PageAccessDetailTest(unittest.TestCase):
    def test_zero_pages_blames_page_access_not_the_ad_account_link(self):
        detail = meta_accounts._page_access_denied_detail(
            "200000000000001", "100000000000001", 0, 10, "permission denied"
        )
        self.assertIn("don't have access to any Facebook Page", detail)
        self.assertIn("not a login problem", detail)
        self.assertIn("Advertise", detail)
        # The old message sent users to the ad-account Connected Pages screen,
        # which was already correct in this case. It must not reappear here.
        self.assertNotIn("Connected Pages", detail)

    def test_some_pages_blames_this_specific_page(self):
        detail = meta_accounts._page_access_denied_detail(
            "999", "123", 4, 10, "permission denied"
        )
        self.assertIn("4 other page(s)", detail)
        self.assertIn("Your login is fine", detail)
        self.assertIn("Advertise", detail)

    def test_detail_always_surfaces_the_meta_error_code(self):
        for count in (0, 3):
            detail = meta_accounts._page_access_denied_detail(
                "999", "123", count, 10, "permission denied"
            )
            self.assertIn("Meta error 10", detail)


class GetPageByIdTest(unittest.IsolatedAsyncioTestCase):
    async def _call(self, promote_payload, probe_payload=_ERROR_10):
        client = _FakeAsyncClient(promote_payload, probe_payload)
        with patch.object(
            meta_accounts, "get_session_data", side_effect=lambda _r, k: {"access_token": "t"}.get(k)
        ), patch.object(meta_accounts.httpx, "AsyncClient", return_value=client):
            with self.assertRaises(HTTPException) as ctx:
                with self.assertLogs(meta_accounts.logger, level="WARNING") as logs:
                    await meta_accounts.get_page_by_id(
                        "200000000000001", object(), account_id="act_100000000000001"
                    )
            return ctx.exception, logs.output

    async def test_zero_promotable_pages_reports_no_page_access(self):
        exc, logs = await self._call({"data": []})
        self.assertEqual(exc.status_code, 404)
        self.assertIn("don't have access to any Facebook Page", exc.detail)
        joined = "\n".join(logs)
        self.assertIn("reason=no_page_access_on_account", joined)
        self.assertIn("promote_pages_count=0", joined)
        self.assertIn("200000000000001", joined)

    async def test_other_pages_present_reports_page_not_shared(self):
        exc, logs = await self._call({"data": [{"id": "111", "name": "Other"}]})
        self.assertEqual(exc.status_code, 404)
        self.assertIn("1 other page(s)", exc.detail)
        self.assertIn("reason=page_not_shared_with_user", "\n".join(logs))

    async def test_missing_page_reports_not_found(self):
        exc, logs = await self._call({"data": []}, {"error": {"code": 100, "message": "nope"}})
        self.assertEqual(exc.status_code, 404)
        self.assertIn("not found on Facebook", exc.detail)
        self.assertIn("reason=page_not_found", "\n".join(logs))

    async def test_readable_page_not_connected_to_account_is_logged(self):
        exc, logs = await self._call(
            {"data": []}, {"id": "200000000000001", "name": "Example Page"}
        )
        self.assertEqual(exc.status_code, 404)
        self.assertIn("not\nconnected", exc.detail.replace(" ", "\n"))
        self.assertIn("reason=page_not_connected_to_account", "\n".join(logs))

    async def test_inconclusive_probe_is_logged(self):
        exc, logs = await self._call({"data": []}, {})
        self.assertEqual(exc.status_code, 404)
        self.assertIn("reason=probe_inconclusive", "\n".join(logs))

    async def test_page_found_returns_it_without_probing(self):
        page = {"id": "555", "name": "Mine", "access_token": "server-only"}
        client = _FakeAsyncClient({"data": [page]}, _ERROR_10)
        with patch.object(meta_accounts, "get_session_data", return_value="t"), patch.object(
            meta_accounts, "_pages_cache_set"
        ) as cache, patch.object(meta_accounts.httpx, "AsyncClient", return_value=client):
            result = await meta_accounts.get_page_by_id("555", object(), account_id="act_123")
        self.assertEqual(result["page"], {"id": "555", "name": "Mine"})
        self.assertEqual(cache.call_args.args[-1], [page])

    async def test_pending_page_refresh_cannot_replace_newer_selection(self):
        session = {"account_id": "act_123", "page_id": "old"}
        earlier, newer = AsyncMock(), AsyncMock()
        earlier.json.return_value = {"account_id": "act_123", "page_id": "555"}
        newer.json.return_value = {"account_id": "act_456", "page_id": ""}

        async def refresh(request, account_id):
            await meta_accounts.select_account(newer)
            meta_accounts._pages_cache_set(request, account_id, [{"id": "555", "access_token": "fixture"}])

        with patch.object(meta_accounts, "get_session_data", side_effect=lambda _, k: session.get(k)), patch.object(
            meta_accounts, "set_session_data", side_effect=lambda _, k, v: session.update({k: v})
        ), patch.object(meta_accounts, "get_meta_pages", side_effect=refresh):
            with self.assertRaises(HTTPException) as error:
                await meta_accounts.select_account(earlier)
        self.assertEqual(error.exception.status_code, 409)
        self.assertEqual(session["account_id"], "act_456")
        self.assertIsNone(session["page_id"])
        self.assertIsNone(session["page_access_token"])

    async def test_picker_and_selection_keep_page_token_in_server_session(self):
        session = {"access_token": "test"}
        page = {"id": "555", "name": "Mine", "access_token": "server-only"}
        client = _FakeAsyncClient({"data": [page]}, _ERROR_10)
        request = AsyncMock()
        with patch.object(meta_accounts, "get_session_data", side_effect=lambda _, k: session.get(k)), patch.object(
            meta_accounts, "set_session_data", side_effect=lambda _, k, v: session.update({k: v})
        ), patch.object(meta_accounts.httpx, "AsyncClient", return_value=client):
            for cached in (False, True):
                result = await meta_accounts.get_meta_pages(request, "act_123")
                self.assertEqual(result, {"pages": [{"id": "555", "name": "Mine"}], "cached": cached})
            request.json.return_value = {"account_id": "act_123", "page_id": "555", "page_access_token": "ignored"}
            await meta_accounts.select_account(request)
            self.assertEqual(session["page_access_token"], "server-only")
            request.json.return_value = {"account_id": "act_123", "page_id": "unknown"}
            with self.assertRaises(HTTPException):
                await meta_accounts.select_account(request)
            self.assertEqual(session["page_id"], "555")
            request.json.return_value = {"account_id": "act_456"}
            await meta_accounts.select_account(request)
            self.assertIsNone(session["page_access_token"])
            self.assertIsNone(session["page_id"])


class PreflightPageGateTest(unittest.IsolatedAsyncioTestCase):
    async def _validate(self, pages):
        preflight._promote_pages_cache.clear()
        client = _FakeAsyncClient({"data": pages}, {})
        with patch.object(preflight.httpx, "AsyncClient", return_value=client):
            with self.assertRaises(HTTPException) as ctx:
                await preflight.validate_page_for_account("t", "act_123", "999")
        return ctx.exception

    async def test_zero_pages_gives_page_permission_guidance(self):
        exc = await self._validate([])
        self.assertEqual(exc.status_code, 400)
        self.assertIn("don't have access to any Facebook Page", exc.detail)
        self.assertIn("Advertise", exc.detail)
        self.assertNotIn("Connected Pages", exc.detail)

    async def test_other_pages_keeps_the_connected_pages_guidance(self):
        exc = await self._validate([{"id": "111"}, {"id": "222"}])
        self.assertEqual(exc.status_code, 400)
        self.assertIn("Connected Pages", exc.detail)
        self.assertIn("2 other page(s)", exc.detail)

    async def test_gate_still_blocks_a_mismatched_page(self):
        """The wrong-client-page footgun this gate exists to stop must still fire."""
        exc = await self._validate([{"id": "111"}])
        self.assertEqual(exc.status_code, 400)

    async def test_gate_allows_a_connected_page(self):
        preflight._promote_pages_cache.clear()
        client = _FakeAsyncClient({"data": [{"id": "999"}]}, {})
        with patch.object(preflight.httpx, "AsyncClient", return_value=client):
            await preflight.validate_page_for_account("t", "act_123", "999")


class EmptyPageListLoggingTest(unittest.IsolatedAsyncioTestCase):
    async def test_empty_page_list_logs_a_warning(self):
        client = _FakeAsyncClient({"data": []}, {})
        with patch.object(
            meta_accounts, "get_session_data", side_effect=lambda _r, k: {"access_token": "t"}.get(k)
        ), patch.object(meta_accounts, "_pages_cache_get", return_value=None), patch.object(
            meta_accounts, "_pages_cache_set"
        ), patch.object(meta_accounts.httpx, "AsyncClient", return_value=client):
            with self.assertLogs(meta_accounts.logger, level="WARNING") as logs:
                result = await meta_accounts.get_meta_pages(
                    object(), account_id="act_100000000000001"
                )
        self.assertEqual(result["pages"], [])
        self.assertIn("PAGE_LIST_EMPTY", "\n".join(logs.output))


if __name__ == "__main__":
    unittest.main()
