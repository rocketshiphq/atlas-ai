"""Read-only launch history shaping for API and CSV responses."""

from __future__ import annotations

import csv
import io
import json
from datetime import date, datetime
from typing import Any, Dict, Iterable, List, Mapping, Optional
from unicodedata import category


CSV_COLUMNS = [
    "launch_id",
    "row_index",
    "item_id",
    "status",
    "planned_ad_name",
    "mode",
    "workspace_id",
    "account_id",
    "account_name",
    "page_id",
    "page_name",
    "adset_id",
    "adset_name",
    "template_id",
    "template_name",
    "source_name",
    "source_type",
    "source_file_id",
    "placement",
    "dynamic_asset_count",
    "primary_text",
    "headline",
    "description",
    "web_link",
    "cta_type",
    "url_tags",
    "meta_asset_id",
    "image_hash",
    "video_id",
    "creative_id",
    "ad_id",
    "post_id",
    "preview_url",
    "retryable",
    "error_code",
    "error_subcode",
    "error_message",
    "created_at",
    "updated_at",
    "completed_at",
    "preview_id",
]


class LaunchHistoryService:
    """Convert launch repository documents into stable API/CSV contracts."""

    def __init__(self, repository: Any) -> None:
        if repository is None:
            raise ValueError("repository is required")
        self.repository = repository

    def list_launches(
        self,
        *,
        workspace_id: str,
        status: Optional[str],
        account_id: Optional[str],
        mode: Optional[str],
        limit: int,
    ) -> Dict[str, Any]:
        launches = self.repository.list_launches(
            workspace_id=workspace_id,
            status=status,
            account_id=account_id,
            mode=mode,
            limit=limit,
        )
        return {
            "launches": [launch_summary(launch) for launch in launches],
            "limit": limit,
            "workspace_id": workspace_id,
            "filters": {
                "status": status,
                "account_id": account_id,
                "mode": mode,
            },
        }

    def get_launch(self, launch_id: str) -> Optional[Dict[str, Any]]:
        launch = self.repository.get_launch(launch_id)
        if launch is None:
            return None
        return {"launch": launch_summary(launch)}

    def list_launch_items(self, launch_id: str) -> Optional[Dict[str, Any]]:
        if self.repository.get_launch(launch_id) is None:
            return None
        items = self.repository.list_launch_items(launch_id)
        return {
            "launch_id": launch_id,
            "items": [launch_item_detail(item) for item in items],
        }

    def export_launch_csv(self, launch_id: str) -> Optional[str]:
        launch = self.repository.get_launch(launch_id)
        if launch is None:
            return None

        rows = [
            csv_row(launch, item)
            for item in self.repository.list_launch_items(launch_id)
        ]
        return render_csv(rows)


def launch_summary(launch: Mapping[str, Any]) -> Dict[str, Any]:
    """Return a stable launch summary projection."""
    return {
        "id": _string(launch.get("id")),
        "schema_version": launch.get("schema_version"),
        "workspace_id": _string(launch.get("workspace_id")),
        "created_by": _string(launch.get("created_by")),
        "user_id": launch.get("user_id"),
        "mode": _string(launch.get("mode")),
        "status": _string(launch.get("status")),
        "account": _map(launch.get("account")),
        "page": _map(launch.get("page")),
        "adset": _map(launch.get("adset")),
        "template": _map(launch.get("template")),
        "counts": _map(launch.get("counts")),
        "warning_summary": launch.get("warning_summary"),
        "error_summary": launch.get("error_summary"),
        "source_launch_id": launch.get("source_launch_id"),
        "created_at": _api_value(launch.get("created_at")),
        "updated_at": _api_value(launch.get("updated_at")),
        "started_at": _api_value(launch.get("started_at")),
        "completed_at": _api_value(launch.get("completed_at")),
    }


def launch_item_detail(item: Mapping[str, Any]) -> Dict[str, Any]:
    """Return row fields for tables while preserving raw planned/result/runtime."""
    planned = _map(item.get("planned"))
    result = _map(item.get("result"))
    runtime = _map(item.get("runtime"))

    return {
        "id": _string(item.get("id")),
        "launch_id": _string(item.get("launch_id")),
        "schema_version": item.get("schema_version"),
        "row_index": item.get("row_index"),
        "source_row_id": item.get("source_row_id"),
        "source_file_id": item.get("source_file_id"),
        "source_launch_id": item.get("source_launch_id"),
        "source_item_id": item.get("source_item_id"),
        "idempotency_key": item.get("idempotency_key"),
        "status": _string(runtime.get("status")),
        "planned_ad_name": _string(planned.get("planned_ad_name")),
        "meta_ad_id": result.get("ad_id"),
        "preview_url": result.get("preview_url"),
        "retryable": runtime.get("retryable"),
        "error_message": _nested(runtime, "error", "message"),
        "planned": _api_value(planned),
        "result": _api_value(result),
        "runtime": _api_value(runtime),
        "created_at": _api_value(item.get("created_at")),
        "updated_at": _api_value(item.get("updated_at")),
    }


def csv_row(launch: Mapping[str, Any], item: Mapping[str, Any]) -> Dict[str, str]:
    planned = _map(item.get("planned"))
    result = _map(item.get("result"))
    runtime = _map(item.get("runtime"))
    source = _map(planned.get("source"))
    copy = _map(planned.get("copy"))
    destination = _map(planned.get("destination"))
    error = _map(runtime.get("error"))
    placement = planned.get("placement")
    dynamic = planned.get("dynamic")

    row = {
        "launch_id": item.get("launch_id") or launch.get("id"),
        "row_index": item.get("row_index"),
        "item_id": item.get("id"),
        "status": runtime.get("status"),
        "planned_ad_name": planned.get("planned_ad_name"),
        "mode": launch.get("mode"),
        "workspace_id": launch.get("workspace_id"),
        "account_id": _nested(planned, "account", "id") or _nested(launch, "account", "id"),
        "account_name": _nested(planned, "account", "name") or _nested(launch, "account", "name"),
        "page_id": _nested(planned, "page", "id") or _nested(launch, "page", "id"),
        "page_name": _nested(planned, "page", "name") or _nested(launch, "page", "name"),
        "adset_id": _nested(planned, "adset", "id") or _nested(launch, "adset", "id"),
        "adset_name": _nested(planned, "adset", "name") or _nested(launch, "adset", "name"),
        "template_id": _nested(planned, "template", "id") or _nested(launch, "template", "id"),
        "template_name": _nested(planned, "template", "name") or _nested(launch, "template", "name"),
        "source_name": source.get("filename") or source.get("name"),
        "source_type": source.get("source_type"),
        "source_file_id": item.get("source_file_id") or source.get("file_id"),
        "placement": _json_cell(placement),
        "dynamic_asset_count": _dynamic_asset_count(dynamic),
        "primary_text": copy.get("primary_text"),
        "headline": copy.get("headline"),
        "description": copy.get("description"),
        "web_link": destination.get("web_link"),
        "cta_type": destination.get("cta_type"),
        "url_tags": destination.get("url_tags"),
        "meta_asset_id": result.get("meta_asset_id"),
        "image_hash": result.get("image_hash"),
        "video_id": result.get("video_id"),
        "creative_id": result.get("creative_id"),
        "ad_id": result.get("ad_id"),
        "post_id": result.get("post_id"),
        "preview_url": result.get("preview_url"),
        "retryable": runtime.get("retryable"),
        "error_code": error.get("code"),
        "error_subcode": error.get("subcode") or error.get("error_subcode"),
        "error_message": error.get("message"),
        "created_at": item.get("created_at"),
        "updated_at": item.get("updated_at"),
        "completed_at": runtime.get("completed_at") or item.get("completed_at"),
        "preview_id": result.get("preview_id"),
    }
    return {column: _csv_cell(row.get(column)) for column in CSV_COLUMNS}


def render_csv(rows: Iterable[Mapping[str, str]]) -> str:
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=CSV_COLUMNS)
    writer.writeheader()
    for row in rows:
        writer.writerow({column: row.get(column, "") for column in CSV_COLUMNS})
    return output.getvalue()


def _dynamic_asset_count(dynamic: Any) -> Any:
    if not isinstance(dynamic, Mapping):
        return ""
    assets = dynamic.get("assets")
    if isinstance(assets, list):
        return len(assets)
    return dynamic.get("asset_count", "")


def _json_cell(value: Any) -> str:
    if value in (None, "", {}, []):
        return ""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=_json_default)


def _csv_cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (Mapping, list, tuple)):
        return _json_cell(value)
    if isinstance(value, str):
        for char in value:
            if char.isspace() or category(char) in {"Cc", "Cf"}:
                continue
            if char in "=+-@":
                return "'" + value
            break
    return str(value)


def _api_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _api_value(child) for key, child in value.items()}
    if isinstance(value, list):
        return [_api_value(child) for child in value]
    if isinstance(value, tuple):
        return [_api_value(child) for child in value]
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return value


def _json_default(value: Any) -> str:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return str(value)


def _map(value: Any) -> Dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    return {}


def _nested(value: Mapping[str, Any], *keys: str) -> Any:
    current: Any = value
    for key in keys:
        if not isinstance(current, Mapping):
            return None
        current = current.get(key)
    return current


def _string(value: Any) -> str:
    if value is None:
        return ""
    return str(value)
