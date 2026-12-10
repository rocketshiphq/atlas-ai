import base64
import json
import os
import tempfile
import threading
import unittest
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from persistence.sessions import (
    FirestoreSessionRepository,
    SessionConflictError,
    SessionDecryptionError,
    SessionKeyring,
)
from session_manager import (
    FileSessionStore,
    SessionStoreConfigurationError,
    build_session_store_from_env,
    rotate_session,
    set_oauth_start_session_data,
)


def _key(byte):
    return base64.urlsafe_b64encode(bytes([byte]) * 32).decode()


class _Snapshot:
    def __init__(self, value, document_id=None):
        self.exists = value is not None
        self._value = deepcopy(value)
        self.id = document_id

    def to_dict(self):
        return deepcopy(self._value)


class _Document:
    def __init__(self, client, collection, document_id):
        self.client = client
        self.key = (collection, document_id)

    def get(self, transaction=None):
        return _Snapshot(self.client.documents.get(self.key))

    def set(self, value):
        with self.client.lock:
            self.client.documents[self.key] = deepcopy(value)


class _Collection:
    def __init__(self, client, name):
        self.client = client
        self.name = name

    def document(self, document_id):
        return _Document(self.client, self.name, document_id)

    def where(self, field, operator, value):
        if operator != "==":
            raise NotImplementedError(operator)
        return _Query(self.client, self.name, field, value)

    def limit(self, maximum):
        return _AllQuery(self.client, self.name, maximum)


class _AllQuery:
    def __init__(self, client, collection, maximum):
        self.client = client
        self.collection = collection
        self.maximum = maximum

    def stream(self):
        return [
            _Snapshot(value, document_id=path[1])
            for path, value in self.client.documents.items()
            if path[0] == self.collection
        ][: self.maximum]


class _Query:
    def __init__(self, client, collection, field, value, maximum=None):
        self.client = client
        self.collection = collection
        self.field = field
        self.value = value
        self.maximum = maximum

    def limit(self, maximum):
        return _Query(
            self.client, self.collection, self.field, self.value, maximum
        )

    def stream(self):
        matches = [
            _Snapshot(value, document_id=path[1])
            for path, value in self.client.documents.items()
            if path[0] == self.collection and value.get(self.field) == self.value
        ]
        return matches[: self.maximum]


class _Transaction:
    def __init__(self, client):
        self.client = client

    def set(self, document, value):
        self.client.documents[document.key] = deepcopy(value)


class _Firestore:
    def __init__(self):
        self.documents = {}
        self.lock = threading.RLock()

    def collection(self, name):
        return _Collection(self, name)

    def run_transaction(self, callback):
        with self.lock:
            return callback(_Transaction(self))


class FirestoreSessionRepositoryTest(unittest.TestCase):
    def setUp(self):
        self.client = _Firestore()
        self.now = datetime(2026, 7, 15, 12, 0, tzinfo=timezone.utc)
        self.keys = SessionKeyring.from_mapping(
            {"current": _key(1), "previous": _key(2)}, active_key_id="current"
        )
        self.repo = FirestoreSessionRepository(self.client, self.keys)

    def test_session_survives_repository_reinstantiation_without_plaintext_tokens(self):
        self.repo.create(
            "session_1",
            {"access_token": "meta-secret", "workspace_id": "workspace_1"},
            expires_at=self.now + timedelta(hours=1),
            now=self.now,
        )

        raw = self.client.documents[("sessions", "session_1")]
        self.assertNotIn("meta-secret", json.dumps(raw, default=str))
        self.assertNotIn("workspace_1", json.dumps(raw, default=str))
        self.assertEqual(len(raw["workspace_digest"]), 64)
        self.assertEqual(raw["key_id"], "current")
        self.assertEqual(raw["version"], 1)

        second_instance = FirestoreSessionRepository(self.client, self.keys)
        self.assertEqual(
            second_instance.get_active("session_1", now=self.now),
            {"access_token": "meta-secret", "workspace_id": "workspace_1"},
        )

    def test_expired_and_revoked_sessions_are_inactive_before_ttl_cleanup(self):
        self.repo.create(
            "expired",
            {"a": 1},
            expires_at=self.now - timedelta(seconds=1),
            now=self.now - timedelta(hours=1),
        )
        self.repo.create(
            "revoked", {"a": 2}, expires_at=self.now + timedelta(hours=1), now=self.now
        )
        self.assertTrue(self.repo.revoke("revoked", reason="logout", now=self.now))

        self.assertIsNone(self.repo.get_active("expired", now=self.now))
        self.assertIsNone(self.repo.get_active("revoked", now=self.now))
        self.assertIn(("sessions", "expired"), self.client.documents)
        self.assertEqual(
            self.client.documents[("sessions", "revoked")]["revocation_reason"], "logout"
        )

    def test_workspace_revocation_uses_pseudonymous_index_and_is_tenant_scoped(self):
        for session_id, workspace_id in (
            ("one", "workspace_1"),
            ("two", "workspace_1"),
            ("other", "workspace_2"),
        ):
            self.repo.create(
                session_id,
                {"workspace_id": workspace_id, "access_token": "secret"},
                expires_at=self.now + timedelta(hours=1),
                now=self.now,
            )

        revoked = self.repo.revoke_workspace_sessions(
            "workspace_1", now=self.now
        )

        self.assertEqual(revoked, 2)
        self.assertIsNone(self.repo.get_active("one", now=self.now))
        self.assertIsNone(self.repo.get_active("two", now=self.now))
        self.assertIsNotNone(self.repo.get_active("other", now=self.now))

    def test_workspace_revocation_migrates_legacy_unindexed_sessions(self):
        self.repo.create(
            "legacy",
            {"workspace_id": "workspace_1", "access_token": "secret"},
            expires_at=self.now + timedelta(hours=1),
            now=self.now,
        )
        del self.client.documents[("sessions", "legacy")]["workspace_digest"]

        self.assertEqual(
            self.repo.count_workspace_sessions("workspace_1", maximum=10), 1
        )
        self.assertEqual(
            self.repo.revoke_workspace_sessions("workspace_1", now=self.now), 1
        )
        self.assertIsNone(self.repo.get_active("legacy", now=self.now))

    def test_unknown_key_and_ciphertext_swapping_fail_closed(self):
        self.repo.create(
            "one", {"a": 1}, expires_at=self.now + timedelta(hours=1), now=self.now
        )
        self.repo.create(
            "two", {"a": 2}, expires_at=self.now + timedelta(hours=1), now=self.now
        )
        self.client.documents[("sessions", "one")]["key_id"] = "retired"
        with self.assertRaises(SessionDecryptionError):
            self.repo.get_active("one", now=self.now)

        self.client.documents[("sessions", "one")]["key_id"] = "current"
        self.client.documents[("sessions", "one")]["ciphertext"] = self.client.documents[
            ("sessions", "two")
        ]["ciphertext"]
        self.client.documents[("sessions", "one")]["nonce"] = self.client.documents[
            ("sessions", "two")
        ]["nonce"]
        with self.assertRaises(SessionDecryptionError):
            self.repo.get_active("one", now=self.now)

    def test_key_id_is_authenticated_even_when_aliases_share_key_material(self):
        aliased_keys = SessionKeyring.from_mapping(
            {"active": _key(1), "alias": _key(1)}, active_key_id="active"
        )
        repo = FirestoreSessionRepository(self.client, aliased_keys)
        repo.create(
            "session_1", {"a": 1}, expires_at=self.now + timedelta(hours=1), now=self.now
        )
        self.client.documents[("sessions", "session_1")]["key_id"] = "alias"
        with self.assertRaises(SessionDecryptionError):
            repo.get_active("session_1", now=self.now)

    def test_old_key_remains_readable_during_key_rotation(self):
        old_keys = SessionKeyring.from_mapping({"previous": _key(2)}, active_key_id="previous")
        FirestoreSessionRepository(self.client, old_keys).create(
            "old", {"token": "value"}, expires_at=self.now + timedelta(hours=1), now=self.now
        )
        self.assertEqual(self.repo.get_active("old", now=self.now), {"token": "value"})

    def test_update_enforces_optimistic_version(self):
        created = self.repo.create(
            "session_1", {"a": 1}, expires_at=self.now + timedelta(hours=1), now=self.now
        )
        updated = self.repo.update(
            "session_1", {"b": 2}, expected_version=created.version, now=self.now
        )
        self.assertEqual(updated.version, 2)
        self.assertEqual(self.repo.get_active("session_1", now=self.now), {"a": 1, "b": 2})
        with self.assertRaises(SessionConflictError):
            self.repo.update("session_1", {"c": 3}, expected_version=1, now=self.now)

    def test_rotate_creates_new_session_and_revokes_old_atomically(self):
        self.repo.create(
            "old", {"access_token": "token"},
            expires_at=self.now + timedelta(hours=1), now=self.now,
        )
        rotated = self.repo.rotate(
            "old", "new", {"access_token": "token", "authenticated": True},
            expires_at=self.now + timedelta(hours=2), reason="authentication", now=self.now,
        )
        self.assertEqual(rotated.session_id, "new")
        self.assertIsNone(self.repo.get_active("old", now=self.now))
        self.assertEqual(
            self.repo.get_active("new", now=self.now),
            {"access_token": "token", "authenticated": True},
        )

    def test_concurrent_rotation_has_exactly_one_winner(self):
        self.repo.create(
            "old", {"a": 1}, expires_at=self.now + timedelta(hours=1), now=self.now
        )
        outcomes = []

        def rotate(suffix):
            try:
                self.repo.rotate(
                    "old", f"new_{suffix}", {"a": 1},
                    expires_at=self.now + timedelta(hours=1), reason="auth", now=self.now,
                )
                outcomes.append("ok")
            except SessionConflictError:
                outcomes.append("conflict")

        threads = [threading.Thread(target=rotate, args=(index,)) for index in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(outcomes), ["conflict", "ok"])


class SessionRuntimeTest(unittest.TestCase):
    def test_request_rotation_preserves_update_before_transaction(self):
        class Request:
            session = {"session_id": "old"}

        repo = FirestoreSessionRepository(
            _Firestore(), SessionKeyring.from_mapping({"current": _key(1)}, active_key_id="current")
        )
        repo.set("old", {"access_token": "meta-token"})
        real_rotate = repo.rotate

        def concurrent_update_then_rotate(*args, **kwargs):
            repo.update("old", "google_refresh_token", "google-token")
            return real_rotate(*args, **kwargs)

        with patch("session_manager.session_store", repo), patch.object(
            repo, "rotate", side_effect=concurrent_update_then_rotate
        ):
            new_id = rotate_session(Request())
        self.assertEqual(repo.get(new_id)["google_refresh_token"], "google-token")
        self.assertEqual(repo.get(new_id)["access_token"], "meta-token")

    def test_file_rotation_preserves_update_before_lock(self):
        class Request:
            session = {"session_id": "old"}

        with tempfile.TemporaryDirectory() as directory:
            store = FileSessionStore(os.path.join(directory, "sessions.json"))
            store.set("old", {"access_token": "meta-token"})
            real_rotate = store.rotate

            def concurrent_update_then_rotate(*args, **kwargs):
                store.set("old", {"access_token": "meta-token", "google_refresh_token": "google-token"})
                return real_rotate(*args, **kwargs)

            with patch("session_manager.session_store", store), patch.object(
                store, "rotate", side_effect=concurrent_update_then_rotate
            ):
                new_id = rotate_session(Request())
            self.assertEqual(store.get(new_id)["google_refresh_token"], "google-token")
            self.assertEqual(store.get(new_id)["access_token"], "meta-token")

    def test_production_requires_firestore_backend(self):
        with self.assertRaises(SessionStoreConfigurationError):
            build_session_store_from_env({"ENVIRONMENT": "production"})

    def test_cloud_run_is_production_and_requires_keyring(self):
        with self.assertRaises(SessionStoreConfigurationError):
            build_session_store_from_env(
                {"K_SERVICE": "atlas", "SESSION_BACKEND": "firestore"},
                firestore_client=_Firestore(),
            )

    def test_local_development_uses_file_fallback(self):
        with patch.dict(os.environ, {}, clear=True):
            store = build_session_store_from_env({"ENVIRONMENT": "development"})
        self.assertIsInstance(store, FileSessionStore)

    def test_firestore_runtime_parses_key_ids_and_ttl(self):
        env = {
            "ENVIRONMENT": "production",
            "SESSION_BACKEND": "firestore",
            "SESSION_ENCRYPTION_KEYS": json.dumps({"2026-07": _key(1)}),
            "SESSION_ENCRYPTION_ACTIVE_KEY_ID": "2026-07",
            "SESSION_TTL_SECONDS": "7200",
        }
        store = build_session_store_from_env(env, firestore_client=_Firestore())
        self.assertIsInstance(store, FirestoreSessionRepository)
        self.assertEqual(store.default_ttl_seconds, 7200)

    def test_request_rotation_changes_cookie_and_invalidates_old_session(self):
        class Request:
            session = {"session_id": "old", "signed_cookie_value": "discard-me"}

        class Store:
            def __init__(self):
                self.values = {"old": {"access_token": "token"}}

            def get(self, session_id):
                return deepcopy(self.values.get(session_id, {}))

            def rotate(self, old_id, new_id, *, reason):
                if old_id not in self.values:
                    raise SessionConflictError("inactive")
                self.values[new_id] = deepcopy(self.values[old_id])
                del self.values[old_id]

        store = Store()
        with patch("session_manager.session_store", store), patch(
            "session_manager.uuid.uuid4", return_value="new"
        ):
            new_id = rotate_session(Request(), reason="authentication")
        self.assertEqual(new_id, "new")
        self.assertEqual(Request.session, {"session_id": "new"})
        self.assertNotIn("old", store.values)

    def test_oauth_start_recovers_when_session_is_revoked_after_active_check(self):
        class Request:
            session = {"session_id": "old", "signed_cookie_value": "discard-me"}

        class Store:
            def __init__(self):
                self.values = {"old": {"created_at": "earlier"}}

            def exists(self, session_id):
                return session_id in self.values

            def set(self, session_id, data):
                self.values[session_id] = deepcopy(data)

            def update(self, session_id, key, value):
                if session_id == "old":
                    del self.values[session_id]
                    raise SessionConflictError("session is revoked")
                self.values[session_id][key] = value

        store = Store()
        with patch("session_manager.session_store", store), patch(
            "session_manager.uuid.uuid4", return_value="new"
        ):
            session_id = set_oauth_start_session_data(
                Request(), "oauth_state", "state"
            )

        self.assertEqual(session_id, "new")
        self.assertEqual(Request.session, {"session_id": "new"})
        self.assertNotIn("old", store.values)
        self.assertEqual(store.values["new"]["oauth_state"], "state")


if __name__ == "__main__":
    unittest.main(verbosity=2)
