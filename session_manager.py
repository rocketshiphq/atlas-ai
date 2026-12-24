"""
Session Manager module for Atlas.

Provides file-based session storage that persists across server restarts.
"""
import json
import logging
import base64
import hashlib
import os
import tempfile
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Mapping, Optional

from fastapi import Request

from persistence.sessions import (
    FirestoreSessionRepository,
    SessionConfigurationError,
    SessionConflictError,
    SessionKeyring,
)

# Get logger
logger = logging.getLogger(__name__)

SENSITIVE_SESSION_KEY_PARTS = (
    "access_token",
    "refresh_token",
    "page_access_token",
    "auth_token",
    "authorization",
    "client_secret",
)

ENCRYPTED_VALUE_PREFIX = "enc:v1:"


class SessionEncryptionUnavailable(RuntimeError):
    """Raised when production token encryption is required but unavailable."""


class SessionStoreConfigurationError(RuntimeError):
    """Raised when a safe session backend cannot be built for this environment."""


def _is_production() -> bool:
    explicit = os.getenv("ENVIRONMENT", "").strip().lower()
    return (
        os.getenv("RAILWAY_ENVIRONMENT") is not None
        or os.getenv("K_SERVICE") is not None
        or explicit in {"production", "prod", "staging"}
    )


def _fernet_key_from_secret(secret: str) -> bytes:
    try:
        decoded = base64.urlsafe_b64decode(secret.encode())
        if len(decoded) == 32:
            return secret.encode()
    except Exception:
        pass
    digest = hashlib.sha256(secret.encode()).digest()
    return base64.urlsafe_b64encode(digest)


def _build_cipher():
    secret = os.getenv("TOKEN_ENCRYPTION_KEY") or os.getenv("SECRET_KEY")
    if not secret:
        if _is_production():
            raise SessionEncryptionUnavailable(
                "TOKEN_ENCRYPTION_KEY or SECRET_KEY is required for encrypted production sessions"
            )
        return None
    try:
        from cryptography.fernet import Fernet
    except ImportError as exc:
        if _is_production():
            raise SessionEncryptionUnavailable(
                "cryptography is required for encrypted production sessions"
            ) from exc
        logger.warning("Session token encryption disabled: cryptography is not installed")
        return None
    return Fernet(_fernet_key_from_secret(secret))


def _is_sensitive_key(key: str) -> bool:
    normalized = str(key).lower()
    return any(part in normalized for part in SENSITIVE_SESSION_KEY_PARTS)


def _encrypt_sensitive_values(value, cipher, *, key_path_sensitive: bool = False):
    if cipher is None:
        return value
    if isinstance(value, dict):
        return {
            key: _encrypt_sensitive_values(
                child,
                cipher,
                key_path_sensitive=key_path_sensitive or _is_sensitive_key(key),
            )
            for key, child in value.items()
        }
    if isinstance(value, list):
        return [
            _encrypt_sensitive_values(child, cipher, key_path_sensitive=key_path_sensitive)
            for child in value
        ]
    if key_path_sensitive and isinstance(value, str) and value and not value.startswith(ENCRYPTED_VALUE_PREFIX):
        encrypted = cipher.encrypt(value.encode()).decode()
        return f"{ENCRYPTED_VALUE_PREFIX}{encrypted}"
    return value


def _decrypt_sensitive_values(value, cipher):
    if isinstance(value, dict):
        return {key: _decrypt_sensitive_values(child, cipher) for key, child in value.items()}
    if isinstance(value, list):
        return [_decrypt_sensitive_values(child, cipher) for child in value]
    if isinstance(value, str) and value.startswith(ENCRYPTED_VALUE_PREFIX):
        if cipher is None:
            return value
        encrypted = value[len(ENCRYPTED_VALUE_PREFIX):]
        try:
            return cipher.decrypt(encrypted.encode()).decode()
        except Exception as exc:
            logger.warning("Could not decrypt session value: %s", exc)
            return None
    return value


class FileSessionStore:
    """Simple file-based session storage that persists across server restarts."""

    def __init__(self, filepath: str = "sessions.json", cipher=None):
        self.filepath = Path(filepath)
        self._cipher = _build_cipher() if cipher is None else cipher
        self._sessions = {}
        # Re-entrant so a public mutator can hold the lock while calling _save().
        # Guards the shared _sessions dict + the file write against concurrent
        # requests, which previously raced and silently lost updates.
        self._lock = threading.RLock()
        self._load()

    def _load(self):
        """Load sessions from file on startup."""
        if self.filepath.exists():
            try:
                with open(self.filepath, 'r') as f:
                    self._sessions = _decrypt_sensitive_values(json.load(f), self._cipher)
                logger.info(f"Loaded {len(self._sessions)} sessions from {self.filepath}")
            except (json.JSONDecodeError, IOError) as e:
                logger.warning(f"Could not load sessions file: {e}")
                self._sessions = {}
        else:
            logger.info(f"No existing sessions file at {self.filepath}")

    def _save(self):
        """Persist sessions atomically (temp file + os.replace).

        A direct open('w') truncates the file before the new bytes land, so a
        crash mid-write corrupts every session. Writing a sibling temp file and
        atomically renaming it means readers always see a complete file. Callers
        hold self._lock (re-entrant), so concurrent saves are serialized.
        """
        try:
            directory = self.filepath.parent or Path(".")
            payload = _encrypt_sensitive_values(self._sessions, self._cipher)
            fd, tmp_path = tempfile.mkstemp(
                dir=str(directory), prefix=".sessions-", suffix=".tmp"
            )
            try:
                with os.fdopen(fd, "w") as f:
                    json.dump(payload, f, indent=2, default=str)
                os.replace(tmp_path, self.filepath)
            except BaseException:
                # Never leave a stray temp file behind on failure.
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
                raise
        except IOError as e:
            logger.error(f"Could not save sessions: {e}")

    def get(self, session_id: str) -> dict:
        """Get session data by ID."""
        with self._lock:
            return dict(self._sessions.get(session_id, {}))

    def set(self, session_id: str, data: dict):
        """Set session data and persist to file."""
        with self._lock:
            self._sessions[session_id] = data
            self._save()

    def update(self, session_id: str, key, value=None, *, expected_fields=None):
        """Update related fields together under the session lock."""
        with self._lock:
            if expected_fields is not None:
                data = self._sessions.get(session_id)
                if data is None or any(data.get(k) != v for k, v in expected_fields.items()):
                    raise SessionConflictError("session fields changed")
            updates = {key: value} if isinstance(key, str) else key
            self._sessions.setdefault(session_id, {}).update(updates)
            self._save()

    def delete(self, session_id: str):
        """Delete a session and persist."""
        with self._lock:
            if session_id in self._sessions:
                del self._sessions[session_id]
                self._save()

    def rotate(self, old_session_id: str, new_session_id: str, data: Optional[dict] = None, *, reason: str):
        """Replace an old local session under the same write lock."""
        del reason  # Local fallback deletes rather than retaining revocation metadata.
        with self._lock:
            if old_session_id not in self._sessions:
                raise SessionConflictError("old session is missing")
            if new_session_id in self._sessions:
                raise SessionConflictError("new session ID already exists")
            payload = self._sessions[old_session_id] if data is None else data
            if data is None and not payload:
                raise SessionConflictError("cannot rotate an empty session")
            self._sessions[new_session_id] = payload
            del self._sessions[old_session_id]
            self._save()

    def exists(self, session_id: str) -> bool:
        """Check if session exists."""
        return session_id in self._sessions


def build_session_store_from_env(
    env: Optional[Mapping[str, str]] = None,
    *,
    firestore_client=None,
    local_filepath: str = "sessions.json",
):
    """Build the configured store, allowing a file fallback only in development."""
    env = env or os.environ
    explicit = (env.get("ENVIRONMENT") or "").strip().lower()
    production = (
        env.get("RAILWAY_ENVIRONMENT") is not None
        or env.get("K_SERVICE") is not None
        or explicit in {"production", "prod", "staging"}
    )
    backend = (env.get("SESSION_BACKEND") or "").strip().lower()
    if not backend:
        if production:
            raise SessionStoreConfigurationError(
                "SESSION_BACKEND=firestore is required outside local development"
            )
        return FileSessionStore(local_filepath)
    if backend == "file":
        if production:
            raise SessionStoreConfigurationError(
                "file sessions are not allowed outside local development"
            )
        return FileSessionStore(local_filepath)
    if backend != "firestore":
        raise SessionStoreConfigurationError(f"unsupported SESSION_BACKEND: {backend}")

    raw_keys = env.get("SESSION_ENCRYPTION_KEYS")
    active_key_id = (env.get("SESSION_ENCRYPTION_ACTIVE_KEY_ID") or "").strip()
    if not raw_keys or not active_key_id:
        raise SessionStoreConfigurationError(
            "SESSION_ENCRYPTION_KEYS and SESSION_ENCRYPTION_ACTIVE_KEY_ID are required"
        )
    try:
        encoded_keys = json.loads(raw_keys)
        keyring = SessionKeyring.from_mapping(encoded_keys, active_key_id=active_key_id)
    except (json.JSONDecodeError, SessionConfigurationError, TypeError) as exc:
        raise SessionStoreConfigurationError(f"invalid session encryption keyring: {exc}") from exc

    try:
        ttl_seconds = int(env.get("SESSION_TTL_SECONDS") or 86_400)
        if ttl_seconds <= 0:
            raise ValueError
    except ValueError as exc:
        raise SessionStoreConfigurationError(
            "SESSION_TTL_SECONDS must be a positive integer"
        ) from exc

    if firestore_client is None:
        project_id = (
            env.get("FIREBASE_PROJECT_ID")
            or env.get("GOOGLE_CLOUD_PROJECT")
            or env.get("GCLOUD_PROJECT")
        )
        if not project_id:
            raise SessionStoreConfigurationError(
                "FIREBASE_PROJECT_ID or GOOGLE_CLOUD_PROJECT is required for shared sessions"
            )
        try:
            import firebase_admin
            from firebase_admin import firestore

            try:
                firebase_admin.get_app()
            except ValueError:
                credential = None
                raw_credential = env.get("FIREBASE_SERVICE_ACCOUNT_JSON") or env.get(
                    "GOOGLE_APPLICATION_CREDENTIALS_JSON"
                )
                if raw_credential:
                    from firebase_admin import credentials

                    credential = credentials.Certificate(json.loads(raw_credential))
                firebase_admin.initialize_app(
                    credential=credential, options={"projectId": project_id}
                )
            firestore_client = firestore.client()
        except Exception as exc:
            raise SessionStoreConfigurationError(
                f"could not initialize Firestore sessions: {exc}"
            ) from exc

    return FirestoreSessionRepository(
        firestore_client,
        keyring,
        collection_name=(env.get("SESSION_COLLECTION") or "sessions").strip() or "sessions",
        default_ttl_seconds=ttl_seconds,
    )


# Production configuration is validated at import/startup; local development keeps
# the existing file-backed behavior and direct-call test compatibility.
session_store = build_session_store_from_env()


# ============ Session Helper Functions ============

def get_session_id(request: Request) -> Optional[str]:
    """Get or create a session ID from the cookie."""
    session_id = request.session.get("session_id")
    return session_id


def get_session_data(request: Request, key: str, default=None):
    """Get session data from file-based storage."""
    session_id = get_session_id(request)
    if not session_id:
        return default
    session_data = session_store.get(session_id)
    return session_data.get(key, default)


def set_session_data(request: Request, key: str, value):
    """Set session data in file-based storage."""
    session_id = get_session_id(request)
    if session_id:
        session_store.update(session_id, key, value)


def init_session(request: Request) -> str:
    """Initialize a new session and return the session ID."""
    session_id = str(uuid.uuid4())
    request.session["session_id"] = session_id
    session_store.set(session_id, {"created_at": datetime.now().isoformat()})
    return session_id


def set_oauth_start_session_data(request: Request, key: str, value) -> str:
    """Persist OAuth state, replacing only an inactive pre-auth session pointer.

    A signed browser cookie can outlive its server-side record after a backend
    migration, TTL cleanup, or logout. OAuth initiation is a safe boundary at
    which to replace that inactive pointer with a new pre-authentication session.
    Ordinary session writes deliberately remain strict so revoked authenticated
    sessions cannot be resurrected.
    """
    session_id = get_session_id(request)
    if session_id:
        try:
            if session_store.exists(session_id):
                session_store.update(session_id, key, value)
                return session_id
        except SessionConflictError:
            # The record can be revoked or removed between the active check and
            # update. Recover only at this pre-authentication boundary.
            pass
        logger.info("Replacing inactive browser session before OAuth")

    request.session.clear()
    session_id = init_session(request)
    session_store.update(session_id, key, value)
    return session_id


def clear_session(request: Request):
    """Clear session data from both cookie and file storage."""
    session_id = get_session_id(request)
    if session_id:
        session_store.delete(session_id)
    request.session.clear()


def rotate_session(request: Request, *, reason: str = "authentication") -> str:
    """Atomically rotate server-side state, then replace the signed-cookie pointer."""
    old_session_id = get_session_id(request)
    if not old_session_id:
        raise SessionConflictError("cannot rotate an uninitialized session")
    new_session_id = str(uuid.uuid4())
    session_store.rotate(old_session_id, new_session_id, reason=reason)
    request.session.clear()
    request.session["session_id"] = new_session_id
    return new_session_id
