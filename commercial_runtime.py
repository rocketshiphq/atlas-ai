"""Independent Firestore wiring for the commercial identity/workspace directory."""

from __future__ import annotations

from dataclasses import dataclass
import importlib
import json
import logging
import os
from typing import Any, Mapping, Optional

from persistence.workspaces import FirestoreWorkspaceRepository


logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class CommercialRuntimeResult:
    enabled: bool
    reason: str


def configure_commercial_runtime(
    app: Any, env: Optional[Mapping[str, str]] = None
) -> CommercialRuntimeResult:
    source = os.environ if env is None else env
    if hasattr(app.state, "workspace_repository"):
        delattr(app.state, "workspace_repository")
    backend = str(source.get("COMMERCIAL_BACKEND") or "").strip().lower()
    if not backend:
        return CommercialRuntimeResult(False, "COMMERCIAL_BACKEND is not set")
    if backend != "firestore":
        return CommercialRuntimeResult(False, "COMMERCIAL_BACKEND must be firestore")
    project_id = next(
        (
            str(source.get(key) or "").strip()
            for key in ("FIREBASE_PROJECT_ID", "GOOGLE_CLOUD_PROJECT", "GCLOUD_PROJECT")
            if str(source.get(key) or "").strip()
        ),
        "",
    )
    if not project_id:
        return CommercialRuntimeResult(False, "Firestore project is missing")
    try:
        firebase_admin = importlib.import_module("firebase_admin")
        firestore_module = importlib.import_module("firebase_admin.firestore")
        try:
            firebase_admin.get_app()
        except ValueError:
            credential = None
            raw_credential = source.get("FIREBASE_SERVICE_ACCOUNT_JSON") or source.get(
                "GOOGLE_APPLICATION_CREDENTIALS_JSON"
            )
            if raw_credential:
                credentials = importlib.import_module("firebase_admin.credentials")
                credential = credentials.Certificate(json.loads(raw_credential))
            firebase_admin.initialize_app(
                credential=credential, options={"projectId": project_id}
            )
        client = firestore_module.client()
    except Exception as exc:
        logger.warning("Commercial Firestore runtime unavailable: %s", type(exc).__name__)
        return CommercialRuntimeResult(False, "commercial Firestore is unavailable")
    app.state.workspace_repository = FirestoreWorkspaceRepository(client)
    return CommercialRuntimeResult(True, "firestore")


__all__ = ["CommercialRuntimeResult", "configure_commercial_runtime"]
