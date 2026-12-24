"""Drive OAuth rollover exercises both session stores without contacting Google."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlparse

import httpx

import session_manager
from persistence.sessions import FirestoreSessionRepository, SessionKeyring
from routes import google
from tests.test_shared_sessions import _Firestore, _key


class DriveRolloverCases:
    def setUp(self):
        self.request = SimpleNamespace(session={})
        self.store = self.make_store()
        self.enterContext(patch.object(session_manager, "session_store", self.store))
        self.enterContext(patch.multiple(
            google, session_store=self.store, GOOGLE_NEW_CONNECTION_CLIENT="team",
            GOOGLE_TEAM_CLIENT_ID="new", GOOGLE_TEAM_CLIENT_SECRET="new-secret",
            GOOGLE_CLIENT_ID="old", GOOGLE_CLIENT_SECRET="old-secret",
        ))
        mock_client = self.enterContext(patch.object(google.httpx, "AsyncClient"))
        self.post = AsyncMock(return_value=self.response())
        mock_client.return_value.__aenter__.return_value.post = self.post

    def response(self, code=200, **tokens):
        return httpx.Response(
            code, json=tokens or {"access_token": "a", "refresh_token": "r"},
            request=httpx.Request("POST", "https://example.test/token"),
        )

    def fields(self):
        return self.store.get(self.request.session["session_id"])

    async def start(self, expected_id):
        redirect = await google.google_auth(self.request)
        params = parse_qs(urlparse(redirect.headers["location"]).query)
        self.assertEqual(params["client_id"], [expected_id])
        self.assertEqual(params["scope"], [google.GOOGLE_SCOPES])
        return params["state"][0]

    async def callback(self, nonce):
        response = await google.google_callback(self.request, code="code", state=nonce)
        return response.headers["location"]

    def assert_pair(self, client_id):
        body = self.post.await_args.kwargs["data"]
        self.assertEqual((body["client_id"], body["client_secret"]),
                         (client_id, client_id + "-secret"))

    async def test_team_state_and_session_survive_selector_rollback(self):
        nonce = await self.start("new")
        with patch.object(google, "GOOGLE_NEW_CONNECTION_CLIENT", "legacy"):
            self.assertIn("authenticated=true", await self.callback(nonce))
            self.assert_pair("new")
            self.assertIn("invalid_state", await self.callback(nonce))
            self.assertEqual(self.post.await_count, 1)
            self.assertEqual(await google.refresh_google_token(self.request), "a")
            self.assert_pair("new")
            self.assertEqual((await google.get_google_auth_status(self.request))["client_id"], "new")
            await self.start("old")
        self.assertEqual(self.fields()["google_client_id"], "new")

    async def test_pre_migration_callback_and_unmarked_refresh_use_legacy(self):
        session_manager.set_oauth_start_session_data(self.request, "google_oauth_state", "old-nonce")
        session_manager.set_session_data(self.request, "google_refresh_token", "old-grant")
        self.assertEqual(await google.refresh_google_token(self.request), "a")
        self.assert_pair("old")
        self.assertEqual(self.fields()["google_client_id"], "old")
        self.assertIn("authenticated=true", await self.callback("old-nonce"))
        self.assert_pair("old")

    async def test_incomplete_unknown_or_duplicate_selection_fails_before_redirect(self):
        for config in ({"GOOGLE_TEAM_CLIENT_SECRET": None}, {"GOOGLE_TEAM_CLIENT_ID": None},
                       {"GOOGLE_NEW_CONNECTION_CLIENT": "other"}, {"GOOGLE_TEAM_CLIENT_ID": "old"}):
            with patch.multiple(google, **config), self.assertRaises(google.HTTPException) as caught:
                await google.google_auth(self.request)
            self.assertEqual(caught.exception.status_code, 503)
        self.assertFalse(self.request.session)
        with patch.multiple(google, GOOGLE_TEAM_CLIENT_ID=None, GOOGLE_TEAM_CLIENT_SECRET=None,
                            GOOGLE_NEW_CONNECTION_CLIENT="legacy"):
            await self.start("old")

    async def test_changed_client_id_cannot_exchange_or_refresh(self):
        nonce = await self.start("new")
        with patch.object(google, "GOOGLE_TEAM_CLIENT_ID", "replacement"):
            self.assertIn("client_unavailable", await self.callback(nonce))
        self.assertIn("invalid_state", await self.callback(nonce))
        for client_id in ("unconfigured", None, ""):
            self.store.update(self.request.session["session_id"], {
                "google_refresh_token": "r", "google_client_id": client_id,
            })
            self.assertIsNone(await google.refresh_google_token(self.request))
        self.post.assert_not_awaited()

    async def test_failed_exchange_keeps_existing_grant_and_never_tries_other_client(self):
        nonce = await self.start("new")
        self.store.update(self.request.session["session_id"], {
            "google_access_token": "prior", "google_refresh_token": "previous",
        })
        self.post.return_value = self.response(400, error="private-error")
        self.assertIn("token_exchange_failed", await self.callback(nonce))
        self.assert_pair("new")
        self.assertEqual(self.fields()["google_access_token"], "prior")
        with self.assertLogs("routes.google") as logs:
            self.assertIsNone(await google.refresh_google_token(self.request))
        self.assert_pair("old")
        self.assertEqual(self.post.await_count, 2)
        self.assertNotIn("private-error", str(logs.output))

    async def test_access_only_consent_preserves_previous_grant(self):
        for selector, client_id in (("team", "new"), ("legacy", "old")):
            with self.subTest(client=selector), patch.object(google, "GOOGLE_NEW_CONNECTION_CLIENT", selector):
                nonce = await self.start(client_id)
                prior = {
                    "google_client_id": "old",
                    "google_access_token": "prior-access",
                    "google_refresh_token": "prior-refresh",
                }
                self.store.update(self.request.session["session_id"], prior)
                self.post.return_value = self.response(access_token="different-account-access")
                self.assertIn("google_error=retry_consent", await self.callback(nonce))
                self.assert_pair(client_id)
                self.assertIn("invalid_state", await self.callback(nonce))
                for key, value in prior.items():
                    self.assertEqual(self.fields()[key], value)

                self.post.return_value = self.response(access_token="renewed-prior-access")
                self.assertEqual(await google.refresh_google_token(self.request), "renewed-prior-access")
                self.assert_pair("old")
                self.assertEqual(self.post.await_args.kwargs["data"]["refresh_token"], "prior-refresh")

    async def test_concurrent_first_refreshes_return_winner_for_same_legacy_grant(self):
        session_manager.set_oauth_start_session_data(self.request, "google_refresh_token", "legacy-grant")

        async def finish_second_request_first(*args, **kwargs):
            self.post.side_effect = None
            self.post.return_value = self.response(access_token="winning-access")
            self.assertEqual(await google.refresh_google_token(self.request), "winning-access")
            return self.response(access_token="late-access")

        self.post.side_effect = finish_second_request_first
        self.assertEqual(await google.refresh_google_token(self.request), "winning-access")
        self.assertEqual(self.post.await_count, 2)
        self.assertEqual(self.fields()["google_access_token"], "winning-access")
        self.assertEqual(self.fields()["google_client_id"], "old")

    async def test_inflight_refresh_cannot_use_replacement_account_or_client(self):
        session_id = session_manager.init_session(self.request)
        for client_id, refresh in (("old", "changed-account-grant"), ("new", "original-grant")):
            with self.subTest(client=client_id):
                self.store.set(session_id, {"google_refresh_token": "original-grant"})

                async def reconnect(*args, **kwargs):
                    self.store.update(session_id, {
                        "google_refresh_token": refresh, "google_client_id": client_id,
                        "google_access_token": "replacement-access",
                    })
                    return self.response(access_token="stale-access")

                self.post.side_effect = reconnect
                self.assertIsNone(await google.refresh_google_token(self.request))
                self.assertEqual(self.fields()["google_access_token"], "replacement-access")

    async def test_inflight_exchange_or_refresh_cannot_restore_logged_out_grant(self):
        nonce = await self.start("new")
        session_manager.set_session_data(self.request, "access_token", "meta")
        async def logout_before_response(*args, **kwargs):
            await google.google_logout(self.request)
            return self.response()
        self.post.side_effect = logout_before_response
        self.assertIn("google_error=", await self.callback(nonce))
        self.store.update(self.request.session["session_id"], {
            "google_client_id": "old", "google_refresh_token": "refresh",
        })
        self.assertIsNone(await google.refresh_google_token(self.request))
        self.assertFalse(self.fields()["google_access_token"])
        self.assertFalse(self.fields()["google_refresh_token"])
        self.assertEqual(self.fields()["access_token"], "meta")


class LocalDriveRolloverTest(DriveRolloverCases, unittest.IsolatedAsyncioTestCase):
    def make_store(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        return session_manager.FileSessionStore(Path(directory) / "sessions.json")


class SharedDriveRolloverTest(DriveRolloverCases, unittest.IsolatedAsyncioTestCase):
    def make_store(self):
        keys = SessionKeyring.from_mapping({"test": _key(1)}, active_key_id="test")
        return FirestoreSessionRepository(_Firestore(), keys)
