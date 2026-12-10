"""Optional runtime wiring for launch-history storage."""

from __future__ import annotations

import importlib
import json
import logging
import os
from dataclasses import dataclass
from typing import Any, Mapping, Optional

from persistence.firestore_launches import FirestoreLaunchRepository
from persistence.workspaces import FirestoreWorkspaceRepository


logger = logging.getLogger(__name__)

SUPPORTED_BACKENDS = frozenset({"firestore"})


@dataclass(frozen=True)
class LaunchHistoryRuntimeResult:
    enabled: bool
    repository: Optional[FirestoreLaunchRepository] = None
    workspace_repository: Optional[FirestoreWorkspaceRepository] = None
    reason: str = ""


class LaunchHistoryConfigurationError(RuntimeError):
    """Controlled launch-history configuration failure."""


def configure_launch_history_repository(app: Any, env: Optional[Mapping[str, str]] = None) -> LaunchHistoryRuntimeResult:
    """Attach launch-history repository to app.state only when explicitly enabled."""
    env = env or os.environ
    try:
        result = build_launch_history_repository_from_env(env)
    except LaunchHistoryConfigurationError as exc:
        _clear_repository(app)
        logger.warning("Launch history storage disabled: %s", exc)
        return LaunchHistoryRuntimeResult(enabled=False, reason=str(exc))

    if result.repository is None:
        _clear_repository(app)
        logger.info("Launch history storage disabled: %s", result.reason)
        return result

    app.state.launch_history_repository = result.repository
    if (
        result.workspace_repository is not None
        and getattr(app.state, "workspace_repository", None) is None
    ):
        app.state.workspace_repository = result.workspace_repository
    logger.info("Launch history storage enabled with Firestore backend")
    return result


def build_launch_history_repository_from_env(
    env: Optional[Mapping[str, str]] = None,
) -> LaunchHistoryRuntimeResult:
    """Build an optional repository without doing startup reads or writes."""
    env = env or os.environ
    backend = (env.get("LAUNCH_HISTORY_BACKEND") or "").strip().lower()
    if not backend:
        return LaunchHistoryRuntimeResult(
            enabled=False,
            reason="LAUNCH_HISTORY_BACKEND is not set",
        )
    if backend not in SUPPORTED_BACKENDS:
        return LaunchHistoryRuntimeResult(
            enabled=False,
            reason=f"unsupported LAUNCH_HISTORY_BACKEND: {backend}",
        )

    project_id = _project_id(env)
    if not project_id:
        raise LaunchHistoryConfigurationError(
            "FIREBASE_PROJECT_ID or GOOGLE_CLOUD_PROJECT is required"
        )

    try:
        firebase_admin = importlib.import_module("firebase_admin")
        firestore_module = importlib.import_module("firebase_admin.firestore")
    except ImportError as exc:
        raise LaunchHistoryConfigurationError(
            "firebase-admin is not installed"
        ) from exc

    try:
        credential = _firebase_credential(firebase_admin, env)
        _initialize_firebase_app(firebase_admin, project_id, credential=credential)
        firestore_client = firestore_module.client()
    except Exception as exc:
        raise LaunchHistoryConfigurationError(
            f"could not initialize Firestore launch history: {exc}"
        ) from exc

    return LaunchHistoryRuntimeResult(
        enabled=True,
        repository=FirestoreLaunchRepository(firestore_client),
        workspace_repository=FirestoreWorkspaceRepository(firestore_client),
        reason="firestore",
    )


def _firebase_credential(firebase_admin: Any, env: Mapping[str, str]) -> Optional[Any]:
    """Build a Firebase credential from JSON env when Railway is not on GCP."""
    raw_json = (
        env.get("FIREBASE_SERVICE_ACCOUNT_JSON")
        or env.get("GOOGLE_APPLICATION_CREDENTIALS_JSON")
    )
    if not raw_json:
        return None

    try:
        service_account = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        raise LaunchHistoryConfigurationError(
            "FIREBASE_SERVICE_ACCOUNT_JSON is not valid JSON"
        ) from exc

    try:
        credentials_module = importlib.import_module("firebase_admin.credentials")
        return credentials_module.Certificate(service_account)
    except Exception as exc:
        raise LaunchHistoryConfigurationError(
            f"could not load Firebase service account credentials: {exc}"
        ) from exc


def _initialize_firebase_app(
    firebase_admin: Any,
    project_id: str,
    *,
    credential: Optional[Any] = None,
) -> None:
    """Initialize Admin SDK once; no Firestore read/write is performed."""
    try:
        firebase_admin.get_app()
        return
    except ValueError:
        pass

    options = {"projectId": project_id}
    firebase_admin.initialize_app(credential=credential, options=options)


def _project_id(env: Mapping[str, str]) -> Optional[str]:
    return (
        env.get("FIREBASE_PROJECT_ID")
        or env.get("GOOGLE_CLOUD_PROJECT")
        or env.get("GCLOUD_PROJECT")
    )


def _clear_repository(app: Any) -> None:
    if hasattr(app.state, "launch_history_repository"):
        delattr(app.state, "launch_history_repository")
