"""AEAD-encrypted shared session persistence backed by Firestore.

Only lifecycle metadata is stored in plaintext. The complete application session
payload is encrypted so new token-shaped fields cannot accidentally bypass the
at-rest encryption boundary.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Mapping, Optional

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


SESSION_COLLECTION = "sessions"
SESSION_SCHEMA_VERSION = 1
DEFAULT_SESSION_TTL_SECONDS = 86_400


class SessionPersistenceError(RuntimeError):
    """Base class for controlled shared-session failures."""


class SessionConfigurationError(SessionPersistenceError):
    """Raised when encryption keys or repository settings are invalid."""


class SessionConflictError(SessionPersistenceError):
    """Raised when a write loses a version/rotation race."""


class SessionDecryptionError(SessionPersistenceError):
    """Raised when a session cannot be authenticated and decrypted safely."""


@dataclass(frozen=True)
class SessionRecord:
    session_id: str
    data: Dict[str, Any]
    version: int
    created_at: datetime
    updated_at: datetime
    expires_at: datetime
    key_id: str


class SessionKeyring:
    """Validated AES-256-GCM keys indexed by stable rotation identifiers."""

    def __init__(self, keys: Mapping[str, bytes], *, active_key_id: str) -> None:
        normalized = {str(key_id).strip(): bytes(key) for key_id, key in keys.items()}
        if not active_key_id or active_key_id not in normalized:
            raise SessionConfigurationError("active session encryption key is not present")
        if any(not key_id for key_id in normalized):
            raise SessionConfigurationError("session encryption key IDs cannot be empty")
        if any(len(key) != 32 for key in normalized.values()):
            raise SessionConfigurationError("session encryption keys must be 32 bytes")
        self._keys = normalized
        self.active_key_id = active_key_id

    @classmethod
    def from_mapping(
        cls, encoded_keys: Mapping[str, str], *, active_key_id: str
    ) -> "SessionKeyring":
        if not isinstance(encoded_keys, Mapping) or not encoded_keys:
            raise SessionConfigurationError("at least one session encryption key is required")
        decoded: Dict[str, bytes] = {}
        for key_id, encoded in encoded_keys.items():
            if not isinstance(encoded, str):
                raise SessionConfigurationError("session encryption keys must be base64 strings")
            try:
                padded = encoded + "=" * (-len(encoded) % 4)
                decoded[str(key_id)] = base64.urlsafe_b64decode(padded.encode())
            except Exception as exc:
                raise SessionConfigurationError(
                    f"session encryption key {key_id!r} is not valid base64"
                ) from exc
        return cls(decoded, active_key_id=active_key_id)

    def active(self) -> tuple[str, bytes]:
        return self.active_key_id, self._keys[self.active_key_id]

    def get(self, key_id: str) -> bytes:
        try:
            return self._keys[key_id]
        except KeyError as exc:
            raise SessionDecryptionError(
                f"session references unknown encryption key ID: {key_id}"
            ) from exc


class FirestoreSessionRepository:
    """Shared session repository with authenticated encryption and atomic writes."""

    def __init__(
        self,
        client: Any,
        keyring: SessionKeyring,
        collection_name: str = SESSION_COLLECTION,
        *,
        default_ttl_seconds: int = DEFAULT_SESSION_TTL_SECONDS,
    ) -> None:
        if client is None:
            raise ValueError("client is required")
        if default_ttl_seconds <= 0:
            raise ValueError("default_ttl_seconds must be greater than zero")
        self.client = client
        self.keyring = keyring
        self.collection_name = collection_name
        self.default_ttl_seconds = int(default_ttl_seconds)

    def create(
        self,
        session_id: str,
        data: Mapping[str, Any],
        *,
        expires_at: datetime,
        now: Optional[datetime] = None,
    ) -> SessionRecord:
        session_id = _require_session_id(session_id)
        now = _as_utc(now or _utc_now())
        expires_at = _as_utc(expires_at)
        if expires_at <= now:
            raise ValueError("expires_at must be in the future")
        document_ref = self._document(session_id)

        def operation(transaction: Any) -> SessionRecord:
            if getattr(document_ref.get(transaction=transaction), "exists", False):
                raise SessionConflictError("session ID already exists")
            document = self._encrypted_document(
                session_id, data, version=1, created_at=now,
                updated_at=now, expires_at=expires_at,
            )
            transaction.set(document_ref, document)
            return self._record(session_id, data, document)

        return self._run_transaction(operation)

    def get_active(
        self, session_id: str, *, now: Optional[datetime] = None
    ) -> Optional[Dict[str, Any]]:
        session_id = _require_session_id(session_id)
        snapshot = self._document(session_id).get()
        if not getattr(snapshot, "exists", False):
            return None
        document = snapshot.to_dict()
        if not self._is_active(document, _as_utc(now or _utc_now())):
            return None
        return self._decrypt(session_id, document)

    def update(
        self,
        session_id: str,
        updates: Mapping[str, Any] | str,
        value: Any = None,
        *,
        expected_version: Optional[int] = None,
        expected_fields: Optional[Mapping[str, Any]] = None,
        now: Optional[datetime] = None,
    ) -> SessionRecord:
        session_id = _require_session_id(session_id)
        if isinstance(updates, str):
            updates = {updates: value}
        updates = _require_mapping(updates)
        now = _as_utc(now or _utc_now())
        document_ref = self._document(session_id)

        def operation(transaction: Any) -> SessionRecord:
            snapshot = document_ref.get(transaction=transaction)
            if not getattr(snapshot, "exists", False):
                raise SessionConflictError("session is missing")
            existing = snapshot.to_dict()
            if not self._is_active(existing, now):
                raise SessionConflictError("session is expired or revoked")
            version = int(existing.get("version", 0))
            if expected_version is not None and version != expected_version:
                raise SessionConflictError("session version changed")
            payload = self._decrypt(session_id, existing)
            if expected_fields is not None and any(payload.get(k) != v for k, v in expected_fields.items()):
                raise SessionConflictError("session fields changed")
            payload.update(deepcopy(dict(updates)))
            document = self._encrypted_document(
                session_id,
                payload,
                version=version + 1,
                created_at=_as_utc(existing["created_at"]),
                updated_at=now,
                expires_at=_as_utc(existing["expires_at"]),
            )
            transaction.set(document_ref, document)
            return self._record(session_id, payload, document)

        return self._run_transaction(operation)

    def rotate(
        self,
        old_session_id: str,
        new_session_id: str,
        data: Optional[Mapping[str, Any]] = None,
        *,
        expires_at: Optional[datetime] = None,
        reason: str,
        now: Optional[datetime] = None,
    ) -> SessionRecord:
        old_session_id = _require_session_id(old_session_id)
        new_session_id = _require_session_id(new_session_id)
        if old_session_id == new_session_id:
            raise ValueError("new session ID must differ from old session ID")
        now = _as_utc(now or _utc_now())
        expires_at = _as_utc(
            expires_at or (now + timedelta(seconds=self.default_ttl_seconds))
        )
        if expires_at <= now:
            raise ValueError("expires_at must be in the future")
        old_ref = self._document(old_session_id)
        new_ref = self._document(new_session_id)

        def operation(transaction: Any) -> SessionRecord:
            old_snapshot = old_ref.get(transaction=transaction)
            new_snapshot = new_ref.get(transaction=transaction)
            if not getattr(old_snapshot, "exists", False):
                raise SessionConflictError("old session is missing")
            old_document = old_snapshot.to_dict()
            if not self._is_active(old_document, now):
                raise SessionConflictError("old session is expired or revoked")
            if getattr(new_snapshot, "exists", False):
                raise SessionConflictError("new session ID already exists")

            payload = self._decrypt(old_session_id, old_document) if data is None else data
            if data is None and not payload:
                raise SessionConflictError("cannot rotate an empty session")
            revoked = deepcopy(old_document)
            revoked.update(
                {
                    "revoked_at": now,
                    "revocation_reason": str(reason or "rotation"),
                    "rotated_to": new_session_id,
                    "updated_at": now,
                    "version": int(old_document.get("version", 0)) + 1,
                }
            )
            new_document = self._encrypted_document(
                new_session_id, payload, version=1, created_at=now,
                updated_at=now, expires_at=expires_at,
            )
            transaction.set(old_ref, revoked)
            transaction.set(new_ref, new_document)
            return self._record(new_session_id, payload, new_document)

        return self._run_transaction(operation)

    def revoke(
        self,
        session_id: str,
        *,
        reason: str,
        now: Optional[datetime] = None,
    ) -> bool:
        session_id = _require_session_id(session_id)
        now = _as_utc(now or _utc_now())
        document_ref = self._document(session_id)

        def operation(transaction: Any) -> bool:
            snapshot = document_ref.get(transaction=transaction)
            if not getattr(snapshot, "exists", False):
                return False
            document = snapshot.to_dict()
            if document.get("revoked_at") is not None:
                return False
            document.update(
                {
                    "revoked_at": now,
                    "revocation_reason": str(reason or "revoked"),
                    "updated_at": now,
                    "version": int(document.get("version", 0)) + 1,
                }
            )
            transaction.set(document_ref, document)
            return True

        return self._run_transaction(operation)

    # Compatibility API consumed by the existing synchronous route helpers.
    def get(self, session_id: str) -> Dict[str, Any]:
        return self.get_active(session_id) or {}

    def set(self, session_id: str, data: Mapping[str, Any]) -> None:
        now = _utc_now()
        session_id = _require_session_id(session_id)
        document_ref = self._document(session_id)

        def operation(transaction: Any) -> None:
            snapshot = document_ref.get(transaction=transaction)
            if getattr(snapshot, "exists", False):
                existing = snapshot.to_dict()
                if not self._is_active(existing, now):
                    raise SessionConflictError("session is expired or revoked")
                version = int(existing.get("version", 0)) + 1
                created_at = _as_utc(existing["created_at"])
                expires_at = _as_utc(existing["expires_at"])
            else:
                version = 1
                created_at = now
                expires_at = now + timedelta(seconds=self.default_ttl_seconds)
            transaction.set(
                document_ref,
                self._encrypted_document(
                    session_id,
                    data,
                    version=version,
                    created_at=created_at,
                    updated_at=now,
                    expires_at=expires_at,
                ),
            )

        self._run_transaction(operation)

    def delete(self, session_id: str) -> None:
        self.revoke(session_id, reason="logout")

    def exists(self, session_id: str) -> bool:
        return self.get_active(session_id) is not None

    def revoke_workspace_sessions(
        self,
        workspace_id: str,
        *,
        reason: str = "tenant_deletion",
        now: Optional[datetime] = None,
        maximum: int = 10_000,
    ) -> int:
        """Revoke every indexed session for a tenant, failing on an unsafe bound."""
        snapshots = self._workspace_session_snapshots(workspace_id, maximum=maximum)
        revoked = 0
        for snapshot in snapshots:
            session_id = str(getattr(snapshot, "id", "") or "").strip()
            if not session_id:
                reference = getattr(snapshot, "reference", None)
                session_id = str(getattr(reference, "id", "") or "").strip()
            if not session_id:
                raise SessionPersistenceError("session query returned no document ID")
            if self.revoke(session_id, reason=reason, now=now):
                revoked += 1
        return revoked

    def count_workspace_sessions(
        self, workspace_id: str, *, maximum: int = 10_000
    ) -> int:
        """Return a bounded tenant session count without decrypting payloads."""
        return len(self._workspace_session_snapshots(workspace_id, maximum=maximum))

    def _workspace_session_snapshots(
        self, workspace_id: str, *, maximum: int
    ) -> list[Any]:
        workspace_digest = _workspace_digest(workspace_id)
        if not isinstance(maximum, int) or not 1 <= maximum <= 100_000:
            raise ValueError("maximum must be from 1 to 100000")
        query = self.client.collection(self.collection_name).where(
            "workspace_digest", "==", workspace_digest
        ).limit(maximum + 1)
        indexed = list(query.stream())
        if len(indexed) > maximum:
            raise SessionPersistenceError(
                "workspace session operation exceeded the configured bound"
            )
        snapshots = list(indexed)
        indexed_ids = {
            str(getattr(snapshot, "id", "") or "").strip()
            for snapshot in indexed
        }
        # Backward-compatible migration path for sessions written before the
        # pseudonymous index existed. The scan is bounded and any unreadable
        # candidate fails the deletion instead of silently leaving access alive.
        legacy_candidates = list(
            self.client.collection(self.collection_name).limit(maximum + 1).stream()
        )
        if len(legacy_candidates) > maximum:
            raise SessionPersistenceError(
                "legacy session migration scan exceeded the configured bound"
            )
        for snapshot in legacy_candidates:
            session_id = str(getattr(snapshot, "id", "") or "").strip()
            if not session_id or session_id in indexed_ids:
                continue
            document = snapshot.to_dict()
            if document.get("workspace_digest") is not None:
                continue
            payload = self._decrypt(session_id, document)
            if payload.get("workspace_id") == workspace_id:
                snapshots.append(snapshot)
                if len(snapshots) > maximum:
                    raise SessionPersistenceError(
                        "workspace session operation exceeded the configured bound"
                    )
        return snapshots

    def _document(self, session_id: str) -> Any:
        return self.client.collection(self.collection_name).document(session_id)

    def _run_transaction(self, operation: Callable[[Any], Any]) -> Any:
        # Test adapters and emulator wrappers can expose this small protocol.
        if hasattr(self.client, "run_transaction"):
            return self.client.run_transaction(operation)
        try:
            from google.cloud import firestore
        except ImportError as exc:  # pragma: no cover - guarded by runtime startup
            raise SessionPersistenceError("google-cloud-firestore is unavailable") from exc
        return firestore.transactional(operation)(self.client.transaction())

    def _encrypted_document(
        self,
        session_id: str,
        data: Mapping[str, Any],
        *,
        version: int,
        created_at: datetime,
        updated_at: datetime,
        expires_at: datetime,
    ) -> Dict[str, Any]:
        payload = json.dumps(
            _require_mapping(data), sort_keys=True, separators=(",", ":"), default=_json_default
        ).encode()
        key_id, key = self.keyring.active()
        nonce = os.urandom(12)
        ciphertext = AESGCM(key).encrypt(nonce, payload, _aad(session_id, key_id))
        return {
            "schema_version": SESSION_SCHEMA_VERSION,
            "key_id": key_id,
            "nonce": base64.urlsafe_b64encode(nonce).decode(),
            "ciphertext": base64.urlsafe_b64encode(ciphertext).decode(),
            "version": int(version),
            "created_at": _as_utc(created_at),
            "updated_at": _as_utc(updated_at),
            "expires_at": _as_utc(expires_at),
            "revoked_at": None,
            "revocation_reason": None,
            "workspace_digest": _optional_workspace_digest(data),
        }

    def _decrypt(self, session_id: str, document: Mapping[str, Any]) -> Dict[str, Any]:
        if document.get("schema_version") != SESSION_SCHEMA_VERSION:
            raise SessionDecryptionError("unsupported session schema version")
        key = self.keyring.get(str(document.get("key_id") or ""))
        try:
            nonce = base64.urlsafe_b64decode(str(document["nonce"]).encode())
            ciphertext = base64.urlsafe_b64decode(str(document["ciphertext"]).encode())
            plaintext = AESGCM(key).decrypt(
                nonce, ciphertext, _aad(session_id, str(document["key_id"]))
            )
            decoded = json.loads(plaintext.decode())
        except (InvalidTag, KeyError, ValueError, TypeError, json.JSONDecodeError) as exc:
            raise SessionDecryptionError("session payload authentication failed") from exc
        if not isinstance(decoded, dict):
            raise SessionDecryptionError("session payload must be an object")
        return decoded

    @staticmethod
    def _is_active(document: Mapping[str, Any], now: datetime) -> bool:
        if document.get("revoked_at") is not None:
            return False
        try:
            return _as_utc(document["expires_at"]) > now
        except (KeyError, TypeError, ValueError):
            return False

    @staticmethod
    def _record(
        session_id: str, data: Mapping[str, Any], document: Mapping[str, Any]
    ) -> SessionRecord:
        return SessionRecord(
            session_id=session_id,
            data=deepcopy(dict(data)),
            version=int(document["version"]),
            created_at=_as_utc(document["created_at"]),
            updated_at=_as_utc(document["updated_at"]),
            expires_at=_as_utc(document["expires_at"]),
            key_id=str(document["key_id"]),
        )


def _aad(session_id: str, key_id: str) -> bytes:
    return f"atlas-session:v{SESSION_SCHEMA_VERSION}:{session_id}:{key_id}".encode()


def _optional_workspace_digest(data: Mapping[str, Any]) -> Optional[str]:
    workspace_id = data.get("workspace_id")
    if workspace_id is None:
        return None
    return _workspace_digest(workspace_id)


def _workspace_digest(value: Any) -> str:
    workspace_id = str(value or "").strip()
    if not workspace_id:
        raise ValueError("workspace_id is required")
    return hashlib.sha256(f"atlas-session-workspace:{workspace_id}".encode()).hexdigest()


def _require_session_id(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("session_id is required")
    return value.strip()


def _require_mapping(value: Mapping[str, Any]) -> Dict[str, Any]:
    if not isinstance(value, Mapping):
        raise TypeError("session data must be a mapping")
    return deepcopy(dict(value))


def _as_utc(value: datetime) -> datetime:
    if not isinstance(value, datetime):
        raise TypeError("session timestamps must be datetime values")
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _json_default(value: Any) -> Any:
    if isinstance(value, datetime):
        return _as_utc(value).isoformat()
    raise TypeError(f"session value is not JSON serializable: {type(value).__name__}")
