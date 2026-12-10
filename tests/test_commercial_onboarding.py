import threading
import unittest
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from starlette.requests import Request

from persistence.workspaces import (
    ClaimConflictError,
    ClaimExpiredError,
    FirestoreWorkspaceRepository,
    IdentityConflictError,
    hash_claim_token,
)
from scripts.provision_workspace import provision_owner_claim
from routes import meta_oauth


class FakeSnapshot:
    def __init__(self, data=None):
        self.exists = data is not None
        self._data = deepcopy(data)

    def to_dict(self):
        return deepcopy(self._data)


class FakeDocument:
    def __init__(self, client, path):
        self.client = client
        self.path = tuple(path)

    def get(self):
        return FakeSnapshot(self.client.documents.get(self.path))

    def set(self, data):
        self.client.documents[self.path] = deepcopy(data)

    def collection(self, name):
        return FakeCollection(self.client, self.path + (name,))


class FakeCollection:
    def __init__(self, client, path):
        self.client = client
        self.path = tuple(path)

    def document(self, document_id):
        return FakeDocument(self.client, self.path + (document_id,))

    def stream(self):
        prefix_length = len(self.path)
        return [
            FakeSnapshot(data)
            for path, data in self.client.documents.items()
            if len(path) == prefix_length + 1 and path[:prefix_length] == self.path
        ]


class FakeTransaction:
    def __init__(self, client):
        self.client = client
        self.pending = {}

    def get(self, document):
        data = self.pending.get(document.path, self.client.documents.get(document.path))
        # google-cloud-firestore Transaction.get returns a snapshot generator.
        return iter([FakeSnapshot(data)])

    def set(self, document, data):
        self.pending[document.path] = deepcopy(data)

    def commit(self):
        self.client.documents.update(deepcopy(self.pending))


class TransactionalFakeFirestoreClient:
    def __init__(self):
        self.documents = {}
        self._lock = threading.Lock()

    def collection(self, name):
        return FakeCollection(self, (name,))

    def run_transaction(self, callback):
        with self._lock:
            transaction = FakeTransaction(self)
            result = callback(transaction)
            transaction.commit()
            return result


class CommercialOnboardingRepositoryTest(unittest.TestCase):
    def setUp(self):
        self.client = TransactionalFakeFirestoreClient()
        self.repository = FirestoreWorkspaceRepository(self.client)
        self.now = datetime(2026, 7, 15, 12, 0, tzinfo=timezone.utc)
        self.token = "owner-invite-token-with-at-least-32-bytes"

    def provision(self, workspace_id="workspace_1", token=None):
        token = token or self.token
        return self.repository.provision_workspace(
            workspace_id,
            name="Client Co",
            claim_token_hash=hash_claim_token(token),
            expires_at=self.now + timedelta(hours=1),
            now=self.now,
            created_by="operator@example.com",
            billing_country="EE",
        )

    def test_provision_stores_only_hashed_owner_claim_and_pending_workspace(self):
        result = self.provision()

        self.assertEqual(result["workspace"]["billing_status"], "pending_payment")
        self.assertEqual(result["workspace"]["seat_count"], 0)
        self.assertEqual(result["claim"]["purpose"], "workspace_owner")
        self.assertEqual(result["claim"]["token_hash"], hash_claim_token(self.token))
        self.assertNotIn(self.token, repr(self.client.documents))

    def test_operator_provisioning_returns_https_claim_once_without_storing_bearer(self):
        result = provision_owner_claim(
            self.repository,
            workspace_id="workspace_1",
            name="Client Co",
            claim_base_url="https://atlas.example/claim",
            claim_ttl_seconds=900,
            created_by="operator@example.com",
            now=self.now,
            claim_token=self.token,
            billing_country="EE",
        )

        self.assertEqual(
            result.claim_url,
            f"https://atlas.example/claim#token={self.token}",
        )
        self.assertEqual(result.expires_at, self.now + timedelta(minutes=15))
        self.assertNotIn(self.token, repr(self.client.documents))

    def test_operator_can_provision_complimentary_workspace_without_payment(self):
        result = provision_owner_claim(
            self.repository,
            workspace_id="lingo_legend",
            name="Example Workspace",
            claim_base_url="https://atlas.example/claim",
            claim_ttl_seconds=900,
            created_by="operator@example.com",
            now=self.now,
            claim_token=self.token,
            complimentary=True,
        )

        workspace = self.repository.get_workspace("lingo_legend")
        self.assertEqual(workspace["billing_status"], "internal")
        self.assertEqual(workspace["seat_limit"], 1)
        self.assertEqual(result.billing_status, "internal")

    def test_paid_workspace_requires_operator_approved_billing_country(self):
        with self.assertRaisesRegex(ValueError, "country"):
            provision_owner_claim(
                self.repository,
                workspace_id="workspace_1",
                name="Client Co",
                claim_base_url="https://atlas.example/claim",
                now=self.now,
                claim_token=self.token,
            )

        self.assertIsNone(self.repository.get_workspace("workspace_1"))

    def test_operator_provisioning_rejects_other_billing_statuses(self):
        with self.assertRaisesRegex(ValueError, "pending_payment or internal"):
            self.repository.provision_workspace(
                "workspace_1",
                name="Client Co",
                claim_token_hash=hash_claim_token(self.token),
                expires_at=self.now + timedelta(hours=1),
                billing_status="active",
                billing_country="EE",
                now=self.now,
            )

        self.assertIsNone(self.repository.get_workspace("workspace_1"))

    def test_claim_must_bind_to_the_same_session_before_it_can_be_consumed(self):
        self.provision()
        bound = self.repository.bind_claim_to_session(
            self.token,
            session_id="preauth-session-1",
            now=self.now,
        )

        self.assertIsNotNone(bound["bound_session_hash"])
        with self.assertRaises(ClaimConflictError):
            self.repository.bind_claim_to_session(
                self.token,
                session_id="preauth-session-2",
                now=self.now,
            )
        with self.assertRaises(ClaimConflictError):
            self.repository.consume_owner_claim(
                self.token,
                session_id="wrong-session",
                meta_user_id="meta_owner",
                meta_user_name="Owner",
                now=self.now,
            )

        self.assertIsNone(self.repository.get_identity("meta_owner"))

    def test_consumption_atomically_creates_identity_owner_and_consumes_claim(self):
        self.provision()
        self.repository.bind_claim_to_session(
            self.token,
            session_id="preauth-session-1",
            now=self.now,
        )

        binding = self.repository.consume_owner_claim(
            self.token,
            session_id="preauth-session-1",
            meta_user_id="meta_owner",
            meta_user_name="Owner",
            now=self.now,
        )

        self.assertEqual(binding["workspace_id"], "workspace_1")
        self.assertEqual(binding["role"], "owner")
        self.assertEqual(self.repository.get_identity("meta_owner"), binding)
        self.assertEqual(self.repository.get_member("workspace_1", "meta_owner")["role"], "owner")
        self.assertEqual(self.repository.get_workspace("workspace_1")["seat_count"], 1)
        with self.assertRaises(ClaimConflictError):
            self.repository.consume_owner_claim(
                self.token,
                session_id="preauth-session-1",
                meta_user_id="meta_owner",
                meta_user_name="Owner",
                now=self.now,
            )

    def test_claim_cannot_create_identity_after_tenant_deletion_starts(self):
        self.provision()
        self.repository.bind_claim_to_session(
            self.token, session_id="preauth-session-1", now=self.now
        )
        workspace = self.repository.get_workspace("workspace_1")
        workspace["deletion_status"] = "running"
        self.client.collection("workspaces").document("workspace_1").set(workspace)

        with self.assertRaisesRegex(ClaimConflictError, "being deleted"):
            self.repository.consume_owner_claim(
                self.token,
                session_id="preauth-session-1",
                meta_user_id="meta_owner",
                meta_user_name="Owner",
                now=self.now,
            )

        self.assertIsNone(self.repository.get_identity("meta_owner"))

    def test_expired_claim_does_not_bind_or_consume(self):
        self.repository.provision_workspace(
            "workspace_1",
            name="Client Co",
            claim_token_hash=hash_claim_token(self.token),
            expires_at=self.now - timedelta(seconds=1),
            now=self.now - timedelta(hours=1),
            billing_country="EE",
        )

        with self.assertRaises(ClaimExpiredError):
            self.repository.bind_claim_to_session(
                self.token,
                session_id="preauth-session-1",
                now=self.now,
            )

    def test_one_meta_identity_cannot_bind_to_two_workspaces(self):
        self.provision()
        other_token = "second-owner-invite-token-with-at-least-32-bytes"
        self.provision("workspace_2", token=other_token)
        self.repository.bind_claim_to_session(self.token, session_id="session-1", now=self.now)
        self.repository.bind_claim_to_session(other_token, session_id="session-2", now=self.now)
        self.repository.consume_owner_claim(
            self.token,
            session_id="session-1",
            meta_user_id="meta_owner",
            meta_user_name="Owner",
            now=self.now,
        )

        with self.assertRaises(IdentityConflictError):
            self.repository.consume_owner_claim(
                other_token,
                session_id="session-2",
                meta_user_id="meta_owner",
                meta_user_name="Owner",
                now=self.now,
            )

        self.assertIsNone(self.repository.get_member("workspace_2", "meta_owner"))
        self.assertEqual(self.repository.get_workspace("workspace_2")["seat_count"], 0)

    def test_concurrent_consumers_create_exactly_one_owner_binding(self):
        self.provision()
        self.repository.bind_claim_to_session(self.token, session_id="session-1", now=self.now)
        successes = []
        errors = []

        def consume():
            try:
                successes.append(
                    self.repository.consume_owner_claim(
                        self.token,
                        session_id="session-1",
                        meta_user_id="meta_owner",
                        meta_user_name="Owner",
                        now=self.now,
                    )
                )
            except ClaimConflictError as exc:
                errors.append(exc)

        threads = [threading.Thread(target=consume) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(len(successes), 1)
        self.assertEqual(len(errors), 1)
        self.assertEqual(self.repository.active_owner_count("workspace_1"), 1)


def oauth_request(repository, *, session_id="preauth-session-1"):
    app = SimpleNamespace(state=SimpleNamespace(workspace_repository=repository))
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/api/meta/callback",
            "query_string": b"",
            "headers": [],
            "scheme": "https",
            "server": ("atlas.example", 443),
            "client": ("127.0.0.1", 1234),
            "app": app,
            "session": {"session_id": session_id},
        }
    )


class _TokenClient:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def get(self, *_args, **_kwargs):
        return SimpleNamespace(json=lambda: {"access_token": "short-lived-token"})


class CommercialOnboardingRouteTest(unittest.IsolatedAsyncioTestCase):
    async def test_claim_post_requires_existing_session_and_csrf_then_binds_without_echo(self):
        repository = SimpleNamespace(bind_claim_to_session=unittest.mock.Mock(return_value={}))
        request = oauth_request(repository)
        request._body = b'{"claim_token":"owner-invite-token-with-at-least-32-bytes"}'

        with patch.object(meta_oauth, "require_csrf") as require_csrf:
            response = await meta_oauth.bind_owner_claim(request)

        require_csrf.assert_called_once_with(request)
        repository.bind_claim_to_session.assert_called_once_with(
            "owner-invite-token-with-at-least-32-bytes",
            session_id="preauth-session-1",
        )
        self.assertEqual(response, {"success": True, "next": "/api/meta/auth"})
        self.assertNotIn("owner-invite-token", repr(response))

    async def test_claim_post_rejects_uninitialized_session_before_repository_mutation(self):
        repository = SimpleNamespace(bind_claim_to_session=unittest.mock.Mock())
        request = oauth_request(repository, session_id=None)
        request.scope["session"] = {}
        request._body = b'{"claim_token":"owner-invite-token-with-at-least-32-bytes"}'

        with patch.object(meta_oauth, "require_csrf"):
            with self.assertRaises(HTTPException) as raised:
                await meta_oauth.bind_owner_claim(request)

        self.assertEqual(raised.exception.status_code, 401)
        repository.bind_claim_to_session.assert_not_called()

    async def test_callback_consumes_bound_owner_and_rotates_into_billing_recovery_session(self):
        repository = SimpleNamespace(
            consume_owner_claim=unittest.mock.Mock(
                return_value={
                    "meta_user_id": "meta-owner",
                    "workspace_id": "workspace-1",
                    "role": "owner",
                    "status": "active",
                }
            ),
            get_identity=unittest.mock.Mock(),
        )
        request = oauth_request(repository)
        values = {
            "oauth_state": "expected-state",
            "pending_owner_auth_token": "owner-invite-token-with-at-least-32-bytes",
        }

        def set_value(_request, key, value):
            values[key] = value

        with (
            patch.object(meta_oauth, "get_session_data", side_effect=lambda _r, key, default=None: values.get(key, default)),
            patch.object(meta_oauth, "set_session_data", side_effect=set_value),
            patch.object(meta_oauth, "rotate_session", return_value="rotated-session") as rotate,
            patch.object(meta_oauth, "_fetch_meta_user_profile", new=AsyncMock(return_value={"id": "meta-owner", "name": "Owner"})),
            patch.object(meta_oauth, "_exchange_for_long_lived_token", new=AsyncMock(return_value=None)),
            patch.object(meta_oauth.httpx, "AsyncClient", return_value=_TokenClient()),
        ):
            response = await meta_oauth.meta_callback(
                request, code="oauth-code", state="expected-state"
            )

        repository.consume_owner_claim.assert_called_once_with(
            "owner-invite-token-with-at-least-32-bytes",
            session_id="preauth-session-1",
            meta_user_id="meta-owner",
            meta_user_name="Owner",
        )
        repository.get_identity.assert_not_called()
        rotate.assert_called_once_with(request, reason="meta_authentication")
        self.assertIsNone(values["oauth_state"])
        self.assertIsNone(values["pending_owner_auth_token"])
        self.assertEqual(values["workspace_id"], "workspace-1")
        self.assertEqual(values["workspace_role"], "owner")
        self.assertEqual(values["access_token"], "short-lived-token")
        self.assertEqual(response.headers["location"], "/?authenticated=true")

    async def test_existing_identity_login_uses_directory_without_owner_claim(self):
        identity = {
            "meta_user_id": "known-user",
            "workspace_id": "workspace-1",
            "role": "operator",
            "status": "active",
        }
        repository = SimpleNamespace(
            consume_owner_claim=unittest.mock.Mock(),
            get_identity=unittest.mock.Mock(return_value=identity),
        )
        request = oauth_request(repository)
        values = {"oauth_state": "expected-state"}

        with (
            patch.object(meta_oauth, "get_session_data", side_effect=lambda _r, key, default=None: values.get(key, default)),
            patch.object(meta_oauth, "set_session_data", side_effect=lambda _r, key, value: values.__setitem__(key, value)),
            patch.object(meta_oauth, "rotate_session", return_value="rotated-session"),
            patch.object(meta_oauth, "_fetch_meta_user_profile", new=AsyncMock(return_value={"id": "known-user", "name": "Known"})),
            patch.object(meta_oauth, "_exchange_for_long_lived_token", new=AsyncMock(return_value=None)),
            patch.object(meta_oauth.httpx, "AsyncClient", return_value=_TokenClient()),
        ):
            response = await meta_oauth.meta_callback(
                request, code="oauth-code", state="expected-state"
            )

        repository.consume_owner_claim.assert_not_called()
        repository.get_identity.assert_called_once_with("known-user")
        self.assertEqual(values["workspace_id"], "workspace-1")
        self.assertEqual(response.headers["location"], "/?authenticated=true")

    async def test_production_uninvited_identity_fails_without_environment_fallback(self):
        repository = SimpleNamespace(
            consume_owner_claim=unittest.mock.Mock(),
            get_identity=unittest.mock.Mock(return_value=None),
        )
        request = oauth_request(repository)
        values = {"oauth_state": "expected-state"}

        with (
            patch.dict("os.environ", {"K_SERVICE": "atlas"}, clear=True),
            patch.object(meta_oauth, "get_session_data", side_effect=lambda _r, key, default=None: values.get(key, default)),
            patch.object(meta_oauth, "set_session_data", side_effect=lambda _r, key, value: values.__setitem__(key, value)),
            patch.object(meta_oauth, "clear_session") as clear,
            patch.object(meta_oauth, "require_workspace_access") as legacy_fallback,
            patch.object(meta_oauth, "_fetch_meta_user_profile", new=AsyncMock(return_value={"id": "stranger", "name": "Stranger"})),
            patch.object(meta_oauth, "_exchange_for_long_lived_token", new=AsyncMock(return_value=None)),
            patch.object(meta_oauth.httpx, "AsyncClient", return_value=_TokenClient()),
        ):
            response = await meta_oauth.meta_callback(
                request, code="oauth-code", state="expected-state"
            )

        legacy_fallback.assert_not_called()
        clear.assert_called_once_with(request)
        self.assertEqual(response.headers["location"], "/login?error=access_not_granted")

    async def test_production_public_access_logs_in_unbound_meta_identity_without_claim(self):
        repository = SimpleNamespace(
            consume_owner_claim=unittest.mock.Mock(),
            get_identity=unittest.mock.Mock(return_value=None),
        )
        request = oauth_request(repository)
        values = {"oauth_state": "expected-state"}
        public_access = {
            "workspace_id": "examplehq",
            "role": "operator",
        }

        with (
            patch.dict(
                "os.environ",
                {
                    "K_SERVICE": "atlas",
                    "COMMERCIAL_PUBLIC_ACCESS_ENABLED": "true",
                    "ATLAS_WORKSPACE_ID": "examplehq",
                    "ATLAS_DEFAULT_ROLE": "operator",
                },
                clear=True,
            ),
            patch.object(meta_oauth, "get_session_data", side_effect=lambda _r, key, default=None: values.get(key, default)),
            patch.object(meta_oauth, "set_session_data", side_effect=lambda _r, key, value: values.__setitem__(key, value)),
            patch.object(meta_oauth, "clear_session") as clear,
            patch.object(meta_oauth, "rotate_session", return_value="rotated-session") as rotate,
            patch.object(meta_oauth, "require_workspace_access", return_value=public_access) as public_fallback,
            patch.object(meta_oauth, "_fetch_meta_user_profile", new=AsyncMock(return_value={"id": "public-user", "name": "Public User"})),
            patch.object(meta_oauth, "_exchange_for_long_lived_token", new=AsyncMock(return_value=None)),
            patch.object(meta_oauth.httpx, "AsyncClient", return_value=_TokenClient()),
        ):
            response = await meta_oauth.meta_callback(
                request, code="oauth-code", state="expected-state"
            )

        clear.assert_not_called()
        repository.consume_owner_claim.assert_not_called()
        repository.get_identity.assert_not_called()
        public_fallback.assert_called_once_with(request, capability="read")
        rotate.assert_called_once_with(request, reason="meta_authentication")
        self.assertEqual(values["workspace_id"], "examplehq")
        self.assertEqual(values["workspace_role"], "operator")
        self.assertEqual(values["access_token"], "short-lived-token")
        self.assertEqual(response.headers["location"], "/?authenticated=true")

    async def test_owner_claim_failure_returns_safe_onboarding_error(self):
        repository = SimpleNamespace(
            consume_owner_claim=unittest.mock.Mock(
                side_effect=ClaimConflictError("owner claim is bound to another session")
            ),
            get_identity=unittest.mock.Mock(),
        )
        request = oauth_request(repository)
        values = {
            "oauth_state": "expected-state",
            "pending_owner_auth_token": "owner-invite-token-with-at-least-32-bytes",
        }

        with (
            patch.object(meta_oauth, "get_session_data", side_effect=lambda _r, key, default=None: values.get(key, default)),
            patch.object(meta_oauth, "set_session_data", side_effect=lambda _r, key, value: values.__setitem__(key, value)),
            patch.object(meta_oauth, "_fetch_meta_user_profile", new=AsyncMock(return_value={"id": "meta-owner", "name": "Owner"})),
            patch.object(meta_oauth, "_exchange_for_long_lived_token", new=AsyncMock(return_value=None)),
            patch.object(meta_oauth.httpx, "AsyncClient", return_value=_TokenClient()),
        ):
            response = await meta_oauth.meta_callback(
                request, code="oauth-code", state="expected-state"
            )

        self.assertEqual(response.headers["location"], "/?error=claim_unavailable")
        self.assertNotIn("another session", response.headers["location"])

    async def test_logout_requires_csrf_before_clearing_session(self):
        request = oauth_request(SimpleNamespace())

        with (
            patch.object(meta_oauth, "require_csrf") as require_csrf,
            patch.object(meta_oauth, "clear_session") as clear_session,
        ):
            response = await meta_oauth.logout(request)

        require_csrf.assert_called_once_with(request)
        clear_session.assert_called_once_with(request)
        self.assertEqual(response, {"success": True})

    async def test_logout_with_missing_csrf_does_not_clear_session(self):
        request = oauth_request(SimpleNamespace())

        with (
            patch.object(
                meta_oauth,
                "require_csrf",
                side_effect=HTTPException(status_code=403, detail="Invalid CSRF token"),
            ),
            patch.object(meta_oauth, "clear_session") as clear_session,
        ):
            with self.assertRaises(HTTPException) as raised:
                await meta_oauth.logout(request)

        self.assertEqual(raised.exception.status_code, 403)
        clear_session.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
