"""Best-effort mapping from current upload results to launch history rows."""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, Iterable, List, Mapping, Optional

from persistence.firestore_launches import DEFAULT_WORKSPACE_ID


logger = logging.getLogger(__name__)

ROW_KIND_AD = "ad"
ROW_KIND_DYNAMIC_AD = "dynamic_ad"
ROW_KIND_PLACEMENT_AD = "placement_customized_ad"
ROW_KIND_SKIPPED_ASSET = "skipped_asset"
ROW_KIND_ERROR = "error"

LAUNCH_MODES = {
    ROW_KIND_AD: "batch",
    ROW_KIND_DYNAMIC_AD: "dynamic",
    ROW_KIND_PLACEMENT_AD: "placement_customized",
    ROW_KIND_SKIPPED_ASSET: "batch",
    ROW_KIND_ERROR: "batch",
}


class LaunchHistoryRecorder:
    """Record upload outcomes without allowing persistence failures to leak."""

    def __init__(self, repository: Any) -> None:
        if repository is None:
            raise ValueError("repository is required")
        self.repository = repository

    def record_single_upload(
        self,
        launch_id: str,
        context: Mapping[str, Any],
        result: Mapping[str, Any],
    ) -> Dict[str, Any]:
        return self._best_effort(
            self._record_single_upload,
            launch_id,
            context,
            result,
        )

    def record_batch_upload(
        self,
        job: Mapping[str, Any],
        context: Mapping[str, Any],
    ) -> Dict[str, Any]:
        return self._best_effort(self._record_batch_upload, job, context)

    def _record_single_upload(
        self,
        launch_id: str,
        context: Mapping[str, Any],
        result: Mapping[str, Any],
    ) -> Dict[str, Any]:
        safe_context = _safe_context(context)
        status = "succeeded" if result.get("success") and result.get("ad_id") else "failed"
        if result.get("success") and result.get("warning"):
            status = "failed"

        launch = self._create_launch(
            launch_id,
            safe_context,
            mode=safe_context.get("mode") or "single",
            total=1,
        )
        row = _single_item_row(launch_id, 0, safe_context, result, status)
        self.repository.add_launch_item(launch_id, row["item_id"], **row["kwargs"])

        counts = _counts([row])
        final_status = _launch_status(counts)
        self.repository.update_launch_status(
            launch_id,
            status=final_status,
            counts=counts,
            warning_summary=result.get("warning"),
            error_summary=result.get("error") or result.get("warning"),
        )
        return {"recorded": True, "launch_id": launch["id"], "items": 1}

    def _record_batch_upload(
        self,
        job: Mapping[str, Any],
        context: Mapping[str, Any],
    ) -> Dict[str, Any]:
        launch_id = _require_string(job.get("id"), "job.id")
        safe_context = _safe_context(context)
        rows = _batch_item_rows(launch_id, safe_context, job)

        mode = safe_context.get("mode") or _infer_batch_mode(rows)
        launch = self._create_launch(
            launch_id,
            safe_context,
            mode=mode,
            total=len(rows),
        )
        for row in rows:
            self.repository.add_launch_item(launch_id, row["item_id"], **row["kwargs"])

        counts = _counts(rows)
        final_status = _launch_status(counts)
        self.repository.update_launch_status(
            launch_id,
            status=final_status,
            counts=counts,
            warning_summary=_warning_summary(job),
            error_summary=_error_summary(job),
        )
        return {"recorded": True, "launch_id": launch["id"], "items": len(rows)}

    def _create_launch(
        self,
        launch_id: str,
        context: Mapping[str, Any],
        *,
        mode: str,
        total: int,
    ) -> Dict[str, Any]:
        return self.repository.create_launch(
            launch_id,
            workspace_id=context["workspace_id"],
            created_by=context["created_by"],
            user_id=context.get("user_id"),
            mode=mode,
            status="planned",
            account=context["account"],
            page=context["page"],
            adset=context["adset"],
            template=context["template"],
            counts={"total": total, "planned": total},
            source_launch_id=context.get("source_launch_id"),
            metadata=context.get("metadata"),
        )

    def _best_effort(self, func: Any, *args: Any) -> Dict[str, Any]:
        try:
            return func(*args)
        except Exception as exc:
            logger.warning("Launch history recording skipped: %s", exc)
            return {"recorded": False, "error": str(exc)}


def _safe_context(context: Mapping[str, Any]) -> Dict[str, Any]:
    context = context or {}
    return {
        "workspace_id": _string(context.get("workspace_id")) or DEFAULT_WORKSPACE_ID,
        "created_by": _string(context.get("created_by")) or "system",
        "user_id": context.get("user_id"),
        "mode": context.get("mode"),
        "source_launch_id": context.get("source_launch_id"),
        "source_item_id": context.get("source_item_id"),
        "account": _safe_identity(context.get("account")),
        "page": _safe_identity(context.get("page")),
        "adset": _safe_identity(context.get("adset")),
        "template": _safe_identity(context.get("template")),
        "ad_copy": _safe_copy(context.get("ad_copy")),
        "destination": _safe_destination(context.get("destination")),
        "source": _safe_source(context.get("source")),
        "metadata": _safe_metadata(context.get("metadata")),
    }


def _single_item_row(
    launch_id: str,
    row_index: int,
    context: Mapping[str, Any],
    result: Mapping[str, Any],
    status: str,
) -> Dict[str, Any]:
    row_kind = ROW_KIND_AD
    label = result.get("ad_name") or context["source"].get("filename") or "single"
    error = _error_from_result(result)
    planned = _planned_payload(
        context,
        row_kind=row_kind,
        planned_ad_name=label,
        source=context["source"],
    )
    runtime = _runtime_payload(
        status=status,
        error=error,
        retryable=_retryable(error, status=status, row_kind=row_kind),
    )
    item_id = _item_id(row_index, row_kind, label)
    return _row(
        launch_id,
        item_id,
        row_index,
        row_kind,
        label,
        planned,
        _result_payload(result),
        runtime,
        context,
    )


def _batch_item_rows(
    launch_id: str,
    context: Mapping[str, Any],
    job: Mapping[str, Any],
) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    row_index = 0

    for placement in _as_list(job.get("placement_ads")):
        row = _success_row(
            launch_id,
            row_index,
            context,
            placement,
            row_kind=ROW_KIND_PLACEMENT_AD,
        )
        rows.append(row)
        row_index += 1

    for created in _as_list(job.get("created_ads")):
        if _is_placement_duplicate(created, job.get("placement_ads")):
            continue
        row_kind = ROW_KIND_DYNAMIC_AD if created.get("type") == "dynamic" else ROW_KIND_AD
        row = _success_row(launch_id, row_index, context, created, row_kind=row_kind)
        rows.append(row)
        row_index += 1

    for skipped in _as_list(job.get("skipped_assets")):
        row = _diagnostic_row(
            launch_id,
            row_index,
            context,
            skipped,
            row_kind=ROW_KIND_SKIPPED_ASSET,
            status="skipped",
        )
        rows.append(row)
        row_index += 1

    for error in _as_list(job.get("errors")):
        row = _diagnostic_row(
            launch_id,
            row_index,
            context,
            error,
            row_kind=ROW_KIND_ERROR,
            status="failed",
        )
        rows.append(row)
        row_index += 1

    if not rows and job.get("error"):
        rows.append(
            _diagnostic_row(
                launch_id,
                0,
                context,
                job["error"],
                row_kind=ROW_KIND_ERROR,
                status="failed",
            )
        )

    return rows


def _success_row(
    launch_id: str,
    row_index: int,
    context: Mapping[str, Any],
    created: Mapping[str, Any],
    *,
    row_kind: str,
) -> Dict[str, Any]:
    label = (
        created.get("base_name")
        or created.get("asset")
        or created.get("ad_name")
        or created.get("ad_id")
        or row_kind
    )
    source = dict(context["source"])
    if created.get("asset"):
        source["filename"] = created.get("asset")
    if created.get("asset_count") is not None:
        source["asset_count"] = created.get("asset_count")

    planned = _planned_payload(
        context,
        row_kind=row_kind,
        planned_ad_name=str(label),
        source=source,
        placement=_placement_from_created(created, context),
        dynamic=_dynamic_from_created(created, context, row_kind),
    )
    runtime = _runtime_payload(status="succeeded", error=None, retryable=False)
    item_id = _item_id(row_index, row_kind, str(label))
    return _row(
        launch_id,
        item_id,
        row_index,
        row_kind,
        str(label),
        planned,
        _result_payload(created),
        runtime,
        context,
    )


def _diagnostic_row(
    launch_id: str,
    row_index: int,
    context: Mapping[str, Any],
    diagnostic: Any,
    *,
    row_kind: str,
    status: str,
) -> Dict[str, Any]:
    label = _diagnostic_label(diagnostic)
    error = _error_from_diagnostic(diagnostic)
    source = dict(context["source"])
    if row_kind == ROW_KIND_SKIPPED_ASSET:
        source["filename"] = label

    planned = _planned_payload(
        context,
        row_kind=row_kind,
        planned_ad_name=label,
        source=source,
    )
    runtime = _runtime_payload(
        status=status,
        error=error,
        retryable=_retryable(error, status=status, row_kind=row_kind),
    )
    item_id = _item_id(row_index, row_kind, label)
    return _row(
        launch_id,
        item_id,
        row_index,
        row_kind,
        label,
        planned,
        {},
        runtime,
        context,
    )


def _row(
    launch_id: str,
    item_id: str,
    row_index: int,
    row_kind: str,
    label: str,
    planned: Mapping[str, Any],
    result: Mapping[str, Any],
    runtime: Mapping[str, Any],
    context: Mapping[str, Any],
) -> Dict[str, Any]:
    return {
        "item_id": item_id,
        "row_kind": row_kind,
        "status": runtime["status"],
        "kwargs": {
            "row_index": row_index,
            "source_row_id": None,
            "source_file_id": planned.get("source", {}).get("source_file_id"),
            "source_launch_id": context.get("source_launch_id"),
            "source_item_id": context.get("source_item_id"),
            "idempotency_key": _idempotency_key(launch_id, row_index, row_kind, label),
            "planned": planned,
            "result": result,
            "runtime": runtime,
        },
    }


def _planned_payload(
    context: Mapping[str, Any],
    *,
    row_kind: str,
    planned_ad_name: str,
    source: Mapping[str, Any],
    placement: Optional[Mapping[str, Any]] = None,
    dynamic: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    return {
        "row_kind": row_kind,
        "planned_ad_name": planned_ad_name,
        "account": context["account"],
        "page": context["page"],
        "adset": context["adset"],
        "template": context["template"],
        "source": _safe_source(source),
        "copy": context["ad_copy"],
        "destination": context["destination"],
        "placement": _safe_mapping(placement),
        "dynamic": _safe_mapping(dynamic),
        "launch_status": _posted_launch_status(row_kind),
    }


def _posted_launch_status(row_kind: str) -> str:
    """Report the status the ad was actually posted with, not a fixed 'paused'.

    Mirrors facebook_service: standard (create_ad) and dynamic (create_dynamic_ad)
    ads are posted ACTIVE; placement-customized ads are posted PAUSED. Diagnostic
    rows (skipped/error) have no live ad, so they report 'paused' (no spend). Keep
    this in sync with the status literals in facebook_service.create_* .
    """
    if row_kind in (ROW_KIND_AD, ROW_KIND_DYNAMIC_AD):
        return "active"
    return "paused"


def _result_payload(result: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        key: value
        for key, value in {
            "meta_asset_id": result.get("meta_asset_id") or result.get("asset_id"),
            "image_hash": result.get("image_hash"),
            "video_id": result.get("video_id"),
            "creative_id": result.get("creative_id"),
            "ad_id": result.get("ad_id") or result.get("id"),
            "post_id": result.get("post_id"),
            "preview_url": result.get("preview_url"),
            "preview_id": result.get("preview_id"),
            "created_name": result.get("ad_name") or result.get("base_name") or result.get("asset"),
        }.items()
        if value is not None
    }


def _runtime_payload(
    *,
    status: str,
    error: Optional[Mapping[str, Any]],
    retryable: bool,
) -> Dict[str, Any]:
    return {
        "status": status,
        "attempt_count": 1 if status in {"succeeded", "failed", "skipped"} else 0,
        "last_attempt_at": None,
        "next_retry_at": None,
        "started_at": None,
        "completed_at": None,
        "error": dict(error) if error else None,
        "retryable": retryable,
        "attempts": [],
    }


def _counts(rows: Iterable[Mapping[str, Any]]) -> Dict[str, int]:
    result = {
        "total": 0,
        "planned": 0,
        "running": 0,
        "succeeded": 0,
        "failed": 0,
        "skipped": 0,
        "canceled": 0,
    }
    for row in rows:
        result["total"] += 1
        status = row.get("status")
        if status in result:
            result[status] += 1
    return result


def _launch_status(counts: Mapping[str, int]) -> str:
    if counts["total"] == 0:
        return "failed"
    if counts["failed"] == 0 and counts["skipped"] == 0 and counts["succeeded"] > 0:
        return "succeeded"
    if counts["succeeded"] > 0:
        return "partial_success"
    return "failed"


def _warning_summary(job: Mapping[str, Any]) -> Optional[str]:
    skipped = _as_list(job.get("skipped_assets"))
    if skipped:
        return f"{len(skipped)} asset(s) skipped"
    return job.get("warning")


def _error_summary(job: Mapping[str, Any]) -> Optional[str]:
    errors = _as_list(job.get("errors"))
    if errors:
        return "; ".join(_diagnostic_label(error) for error in errors[:3])
    return job.get("error")


def _error_from_result(result: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    if result.get("error"):
        return _error_from_diagnostic(result.get("error"))
    if result.get("warning"):
        return {"message": str(result.get("warning"))}
    if result.get("success") is False:
        return {"message": "Upload did not create an ad"}
    return None


def _is_placement_duplicate(
    created: Mapping[str, Any],
    placement_ads: Any,
) -> bool:
    if created.get("type") != "placement_customized":
        return False
    created_ad_id = created.get("ad_id") or created.get("id")
    created_name = created.get("base_name")
    for placement in _as_list(placement_ads):
        if created_ad_id and created_ad_id == (placement.get("ad_id") or placement.get("id")):
            return True
        if created_name and created_name == placement.get("base_name"):
            return True
    return False


def _error_from_diagnostic(diagnostic: Any) -> Dict[str, Any]:
    if isinstance(diagnostic, Mapping):
        error = {
            "message": str(diagnostic.get("message") or diagnostic.get("error") or "Unknown error")
        }
        if diagnostic.get("code") is not None:
            error["code"] = diagnostic.get("code")
        if diagnostic.get("subcode") is not None:
            error["subcode"] = diagnostic.get("subcode")
        if diagnostic.get("error_subcode") is not None:
            error["subcode"] = diagnostic.get("error_subcode")
        if diagnostic.get("retryable") is not None:
            error["retryable"] = bool(diagnostic.get("retryable"))
        return error
    return {"message": str(diagnostic)}


def _retryable(error: Optional[Mapping[str, Any]], *, status: str, row_kind: str) -> bool:
    if status == "succeeded" or row_kind == ROW_KIND_SKIPPED_ASSET:
        return False
    if not error:
        return False
    if error.get("retryable") is True:
        return True
    message = str(error.get("message", "")).lower()
    if "unsupported file type" in message:
        return False
    return (
        "timeout" in message
        or "timed out" in message
        or "retry in a few minutes" in message
    )


def _placement_from_created(
    created: Mapping[str, Any],
    context: Mapping[str, Any],
) -> Dict[str, Any]:
    if created.get("placements"):
        return {"placements": created.get("placements")}
    return _safe_mapping(context["source"].get("placement"))


def _dynamic_from_created(
    created: Mapping[str, Any],
    context: Mapping[str, Any],
    row_kind: str,
) -> Dict[str, Any]:
    dynamic = _safe_mapping(context["source"].get("dynamic"))
    if row_kind == ROW_KIND_DYNAMIC_AD and created.get("asset_count") is not None:
        dynamic["asset_count"] = created.get("asset_count")
    return dynamic


def _infer_batch_mode(rows: Iterable[Mapping[str, Any]]) -> str:
    kinds = [row.get("row_kind") for row in rows]
    if ROW_KIND_DYNAMIC_AD in kinds:
        return "dynamic"
    if ROW_KIND_PLACEMENT_AD in kinds:
        return "placement_customized"
    return "batch"


def _safe_identity(value: Any) -> Dict[str, Any]:
    value = value if isinstance(value, Mapping) else {}
    return {key: _string(value.get(key)) for key in ("id", "name") if value.get(key) is not None}


def _safe_copy(value: Any) -> Dict[str, Any]:
    value = value if isinstance(value, Mapping) else {}
    return {
        key: _string(value.get(key))
        for key in ("primary_text", "headline", "description")
        if value.get(key) is not None
    }


def _safe_destination(value: Any) -> Dict[str, Any]:
    value = value if isinstance(value, Mapping) else {}
    return {
        key: _string(value.get(key))
        for key in ("web_link", "cta_type", "url_tags")
        if value.get(key) is not None
    }


def _safe_source(value: Any) -> Dict[str, Any]:
    value = value if isinstance(value, Mapping) else {}
    allowed = {
        "filename",
        "source_type",
        "source_file_id",
        "file_id",
        "media_type",
        "mime_type",
        "asset_count",
    }
    result = {key: value.get(key) for key in allowed if value.get(key) is not None}
    if "file_id" in result and "source_file_id" not in result:
        result["source_file_id"] = result["file_id"]
    if isinstance(value.get("placement"), Mapping):
        result["placement"] = _safe_mapping(value.get("placement"))
    if isinstance(value.get("dynamic"), Mapping):
        result["dynamic"] = _safe_mapping(value.get("dynamic"))
    return result


def _safe_metadata(value: Any) -> Dict[str, Any]:
    value = value if isinstance(value, Mapping) else {}
    return {
        key: _string(value.get(key))
        for key in ("source", "import_id")
        if value.get(key) is not None
    }


def _safe_mapping(value: Any) -> Dict[str, Any]:
    if not isinstance(value, Mapping):
        return {}
    result = {}
    for key, child in value.items():
        if isinstance(child, Mapping):
            result[str(key)] = _safe_mapping(child)
        elif isinstance(child, list):
            result[str(key)] = [_safe_list_value(item) for item in child]
        elif child is not None:
            result[str(key)] = child
    return result


def _safe_list_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return _safe_mapping(value)
    return value


def _as_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def _diagnostic_label(value: Any) -> str:
    if isinstance(value, Mapping):
        return str(value.get("filename") or value.get("asset") or value.get("message") or value.get("error") or "error")
    return str(value)


def _item_id(row_index: int, row_kind: str, label: str) -> str:
    return f"item-{row_index:04d}-{row_kind}-{_slug(label)}"


def _idempotency_key(launch_id: str, row_index: int, row_kind: str, label: str) -> str:
    return f"{launch_id}:{row_index}:{row_kind}:{_slug(label)}"


def _slug(value: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", value).strip("-").lower()
    return slug[:80] or "row"


def _require_string(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{field} is required")
    return value


def _string(value: Any) -> str:
    if value is None:
        return ""
    return str(value)
