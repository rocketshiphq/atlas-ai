"""Firestore-backed launch history repository.

The repository is intentionally written against a small Firestore-like client
surface so Phase 2A can be tested without Firebase credentials, SDK imports, or
real writes. A future wiring phase can pass `firebase_admin.firestore.client()`.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional


DEFAULT_WORKSPACE_ID = "default"
SCHEMA_VERSION = 1

LAUNCH_STATUSES = frozenset(
    {
        "draft",
        "planned",
        "running",
        "partial_success",
        "succeeded",
        "failed",
        "canceled",
    }
)

ITEM_STATUSES = frozenset(
    {
        "planned",
        "uploading",
        "creating_ad",
        "succeeded",
        "failed",
        "skipped",
        "canceled",
        "retrying",
    }
)

SECRET_KEY_FRAGMENTS = (
    "access_token",
    "refresh_token",
    "page_access_token",
    "auth_token",
    "authorization",
    "app_secret",
    "client_secret",
    "password",
    "cookie",
    "session_secret",
)

RAW_PAYLOAD_KEYS = frozenset(
    {
        "file_data",
        "raw_file",
        "raw_bytes",
        "binary",
        "blob",
        "content_bytes",
        "media_bytes",
    }
)


class FirestoreLaunchRepository:
    """Persist launch summaries and per-ad launch item rows in Firestore."""

    def __init__(self, client: Any, collection_name: str = "launches") -> None:
        if client is None:
            raise ValueError("client is required")
        self.client = client
        self.collection_name = collection_name

    def create_launch(
        self,
        launch_id: str,
        *,
        workspace_id: str = DEFAULT_WORKSPACE_ID,
        created_by: str = "system",
        user_id: Optional[str] = None,
        mode: str = "single",
        status: str = "planned",
        account: Optional[Mapping[str, Any]] = None,
        page: Optional[Mapping[str, Any]] = None,
        adset: Optional[Mapping[str, Any]] = None,
        template: Optional[Mapping[str, Any]] = None,
        counts: Optional[Mapping[str, int]] = None,
        source_launch_id: Optional[str] = None,
        metadata: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Create or replace a launch summary document."""
        _require_id("launch_id", launch_id)
        _require_id("workspace_id", workspace_id)
        _require_id("created_by", created_by)
        _validate_choice("status", status, LAUNCH_STATUSES)

        now = _utc_now()
        document = {
            "id": launch_id,
            "schema_version": SCHEMA_VERSION,
            "workspace_id": workspace_id,
            "created_by": created_by,
            "user_id": user_id,
            "mode": mode,
            "status": status,
            "account": _clean_mapping(account),
            "page": _clean_mapping(page),
            "adset": _clean_mapping(adset),
            "template": _clean_mapping(template),
            "counts": _default_counts(counts),
            "warning_summary": None,
            "error_summary": None,
            "source_launch_id": source_launch_id,
            "created_at": now,
            "updated_at": now,
            "started_at": None,
            "completed_at": None,
            "metadata": _clean_mapping(metadata),
        }
        _assert_safe_payload(document)

        self._launch_doc(launch_id).set(document)
        return deepcopy(document)

    def get_launch(self, launch_id: str) -> Optional[Dict[str, Any]]:
        """Return a launch document or None when it does not exist."""
        _require_id("launch_id", launch_id)
        snapshot = self._launch_doc(launch_id).get()
        if not getattr(snapshot, "exists", False):
            return None
        return deepcopy(snapshot.to_dict())

    def list_launches(
        self,
        *,
        workspace_id: str = DEFAULT_WORKSPACE_ID,
        status: Optional[str] = None,
        account_id: Optional[str] = None,
        mode: Optional[str] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        """List launch summaries using the documented launch-history queries."""
        _require_id("workspace_id", workspace_id)
        if status is not None:
            _validate_choice("status", status, LAUNCH_STATUSES)
        if limit <= 0:
            raise ValueError("limit must be greater than zero")

        query = self.client.collection(self.collection_name).where(
            "workspace_id", "==", workspace_id
        )
        if status:
            query = query.where("status", "==", status)
        if account_id:
            query = query.where("account.id", "==", account_id)
        if mode:
            query = query.where("mode", "==", mode)

        query = query.order_by("created_at", direction="DESCENDING").limit(limit)
        return [deepcopy(snapshot.to_dict()) for snapshot in query.stream()]

    def update_launch_status(
        self,
        launch_id: str,
        *,
        status: str,
        counts: Optional[Mapping[str, int]] = None,
        warning_summary: Optional[str] = None,
        error_summary: Optional[str] = None,
        started_at: Optional[datetime] = None,
        completed_at: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Update launch-level status and counters."""
        _require_id("launch_id", launch_id)
        _validate_choice("status", status, LAUNCH_STATUSES)

        updates: Dict[str, Any] = {
            "status": status,
            "updated_at": _utc_now(),
        }
        if counts is not None:
            updates["counts"] = _default_counts(counts)
        if warning_summary is not None:
            updates["warning_summary"] = warning_summary
        if error_summary is not None:
            updates["error_summary"] = error_summary
        if started_at is not None:
            updates["started_at"] = started_at
        if completed_at is not None:
            updates["completed_at"] = completed_at

        _assert_safe_payload(updates)
        self._launch_doc(launch_id).update(updates)
        launch = self.get_launch(launch_id)
        if launch is None:
            raise KeyError(f"launch not found: {launch_id}")
        return launch

    def add_launch_item(
        self,
        launch_id: str,
        item_id: str,
        *,
        row_index: int,
        planned: Mapping[str, Any],
        result: Optional[Mapping[str, Any]] = None,
        runtime: Optional[Mapping[str, Any]] = None,
        source_row_id: Optional[str] = None,
        source_file_id: Optional[str] = None,
        source_launch_id: Optional[str] = None,
        source_item_id: Optional[str] = None,
        idempotency_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Create or replace one future launch-table row."""
        _require_id("launch_id", launch_id)
        _require_id("item_id", item_id)
        if row_index < 0:
            raise ValueError("row_index must be zero or greater")
        if not planned:
            raise ValueError("planned payload is required")

        runtime_document = {
            "status": "planned",
            "attempt_count": 0,
            "last_attempt_at": None,
            "next_retry_at": None,
            "started_at": None,
            "completed_at": None,
            "error": None,
            "retryable": None,
            "attempts": [],
        }
        runtime_document.update(_clean_mapping(runtime))
        _validate_choice("runtime.status", runtime_document["status"], ITEM_STATUSES)

        now = _utc_now()
        document = {
            "id": item_id,
            "launch_id": launch_id,
            "schema_version": SCHEMA_VERSION,
            "row_index": row_index,
            "source_row_id": source_row_id,
            "source_file_id": source_file_id,
            "source_launch_id": source_launch_id,
            "source_item_id": source_item_id,
            "idempotency_key": idempotency_key or item_id,
            "planned": _clean_mapping(planned),
            "result": _clean_mapping(result),
            "runtime": runtime_document,
            "created_at": now,
            "updated_at": now,
        }
        _assert_safe_payload(document)

        self._item_doc(launch_id, item_id).set(document)
        return deepcopy(document)

    def get_launch_item(
        self, launch_id: str, item_id: str
    ) -> Optional[Dict[str, Any]]:
        """Return a launch item document or None when it does not exist."""
        _require_id("launch_id", launch_id)
        _require_id("item_id", item_id)
        snapshot = self._item_doc(launch_id, item_id).get()
        if not getattr(snapshot, "exists", False):
            return None
        return deepcopy(snapshot.to_dict())

    def list_launch_items(self, launch_id: str) -> List[Dict[str, Any]]:
        """Return launch item rows in their stable UI/CSV order."""
        _require_id("launch_id", launch_id)
        query = self._launch_doc(launch_id).collection("items").order_by("row_index")
        return [deepcopy(snapshot.to_dict()) for snapshot in query.stream()]

    def update_launch_item_runtime(
        self,
        launch_id: str,
        item_id: str,
        *,
        status: Optional[str] = None,
        result: Optional[Mapping[str, Any]] = None,
        error: Optional[Mapping[str, Any]] = None,
        retryable: Optional[bool] = None,
        attempt_count: Optional[int] = None,
        last_attempt_at: Optional[datetime] = None,
        next_retry_at: Optional[datetime] = None,
        completed_at: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Update item runtime/result fields without changing planned intent."""
        _require_id("launch_id", launch_id)
        _require_id("item_id", item_id)

        updates: Dict[str, Any] = {"updated_at": _utc_now()}
        if status is not None:
            _validate_choice("status", status, ITEM_STATUSES)
            updates["runtime.status"] = status
        if result is not None:
            _assert_safe_payload(result)
            for key, value in result.items():
                updates[f"result.{key}"] = value
        if error is not None:
            updates["runtime.error"] = _clean_mapping(error)
        if retryable is not None:
            updates["runtime.retryable"] = retryable
        if attempt_count is not None:
            if attempt_count < 0:
                raise ValueError("attempt_count must be zero or greater")
            updates["runtime.attempt_count"] = attempt_count
        if last_attempt_at is not None:
            updates["runtime.last_attempt_at"] = last_attempt_at
        if next_retry_at is not None:
            updates["runtime.next_retry_at"] = next_retry_at
        if completed_at is not None:
            updates["runtime.completed_at"] = completed_at

        _assert_safe_payload(updates)
        self._item_doc(launch_id, item_id).update(updates)
        item = self.get_launch_item(launch_id, item_id)
        if item is None:
            raise KeyError(f"launch item not found: {launch_id}/{item_id}")
        return item

    def _launch_doc(self, launch_id: str) -> Any:
        return self.client.collection(self.collection_name).document(launch_id)

    def _item_doc(self, launch_id: str, item_id: str) -> Any:
        return self._launch_doc(launch_id).collection("items").document(item_id)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _require_id(field: str, value: Optional[str]) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} is required")


def _validate_choice(field: str, value: str, choices: Iterable[str]) -> None:
    if value not in choices:
        allowed = ", ".join(sorted(choices))
        raise ValueError(f"{field} must be one of: {allowed}")


def _default_counts(counts: Optional[Mapping[str, int]]) -> Dict[str, int]:
    result = {
        "total": 0,
        "planned": 0,
        "running": 0,
        "succeeded": 0,
        "failed": 0,
        "skipped": 0,
        "canceled": 0,
    }
    if counts:
        for key, value in counts.items():
            if key not in result:
                raise ValueError(f"unknown count field: {key}")
            if not isinstance(value, int) or value < 0:
                raise ValueError(f"count {key} must be a non-negative integer")
            result[key] = value
    return result


def _clean_mapping(payload: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    if payload is None:
        return {}
    if not isinstance(payload, Mapping):
        raise ValueError("payload must be a mapping")
    cleaned = deepcopy(dict(payload))
    _assert_safe_payload(cleaned)
    return cleaned


def _assert_safe_payload(value: Any, path: str = "payload") -> None:
    if isinstance(value, (bytes, bytearray, memoryview)):
        raise ValueError(f"{path} cannot contain raw file bytes")

    if isinstance(value, Mapping):
        for key, child in value.items():
            normalized = str(key).lower()
            if normalized in RAW_PAYLOAD_KEYS:
                raise ValueError(f"{path}.{key} cannot contain raw file payloads")
            if any(fragment in normalized for fragment in SECRET_KEY_FRAGMENTS):
                raise ValueError(f"{path}.{key} cannot contain secrets or tokens")
            _assert_safe_payload(child, f"{path}.{key}")
        return

    if isinstance(value, (list, tuple, set)):
        for index, child in enumerate(value):
            _assert_safe_payload(child, f"{path}[{index}]")
