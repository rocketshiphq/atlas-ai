"""Read-only launch history API routes."""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response

from commercial_access import require_launch_workspace_access, require_workspace_access
from http_headers import content_disposition_attachment
from persistence.firestore_launches import DEFAULT_WORKSPACE_ID, LAUNCH_STATUSES
from persistence.launch_history_service import LaunchHistoryService


router = APIRouter(prefix="/api/launches", tags=["launch-history"])

UNCONFIGURED_DETAIL = "Launch history storage is not configured yet."


def get_launch_history_repository(request: Request) -> Any:
    """Return the configured repository or 503 until Firestore is wired."""
    repository = getattr(request.app.state, "launch_history_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail=UNCONFIGURED_DETAIL)
    return repository


def get_launch_history_service(
    repository: Any = Depends(get_launch_history_repository),
) -> LaunchHistoryService:
    return LaunchHistoryService(repository)


@router.get("")
async def list_launches(
    request: Request,
    service: LaunchHistoryService = Depends(get_launch_history_service),
    workspace_id: Optional[str] = Query(None, min_length=1),
    status: Optional[str] = None,
    account_id: Optional[str] = None,
    mode: Optional[str] = None,
    limit: int = Query(50, ge=1, le=100),
):
    if status is not None and status not in LAUNCH_STATUSES:
        allowed = ", ".join(sorted(LAUNCH_STATUSES))
        raise HTTPException(
            status_code=400,
            detail=f"status must be one of: {allowed}",
        )

    access = require_workspace_access(request, capability="read")
    effective_workspace_id = access["workspace_id"]
    if workspace_id and workspace_id != effective_workspace_id:
        raise HTTPException(status_code=403, detail="Cannot access another Atlas workspace.")

    return service.list_launches(
        workspace_id=effective_workspace_id,
        status=status,
        account_id=account_id,
        mode=mode,
        limit=limit,
    )


@router.get("/{launch_id}")
async def get_launch(
    launch_id: str,
    request: Request,
    service: LaunchHistoryService = Depends(get_launch_history_service),
):
    response = service.get_launch(launch_id)
    if response is None:
        raise HTTPException(status_code=404, detail="Launch not found")
    require_launch_workspace_access(request, response["launch"])
    return response


@router.get("/{launch_id}/items")
async def list_launch_items(
    launch_id: str,
    request: Request,
    service: LaunchHistoryService = Depends(get_launch_history_service),
):
    launch_response = service.get_launch(launch_id)
    if launch_response is None:
        raise HTTPException(status_code=404, detail="Launch not found")
    require_launch_workspace_access(request, launch_response["launch"])
    response = service.list_launch_items(launch_id)
    if response is None:
        raise HTTPException(status_code=404, detail="Launch not found")
    return response


@router.get("/{launch_id}/export.csv")
async def export_launch_csv(
    launch_id: str,
    request: Request,
    service: LaunchHistoryService = Depends(get_launch_history_service),
):
    launch_response = service.get_launch(launch_id)
    if launch_response is None:
        raise HTTPException(status_code=404, detail="Launch not found")
    require_launch_workspace_access(request, launch_response["launch"])
    csv_text = service.export_launch_csv(launch_id)
    if csv_text is None:
        raise HTTPException(status_code=404, detail="Launch not found")

    return Response(
        content=csv_text,
        media_type="text/csv",
        headers={
            "Content-Disposition": content_disposition_attachment(f"launch-{launch_id}.csv")
        },
    )
