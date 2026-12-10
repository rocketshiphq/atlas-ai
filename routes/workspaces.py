"""Workspace administration routes for Atlas."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from commercial_access import require_workspace_access
from csrf import require_csrf
from persistence.workspaces import (
    IdentityConflictError,
    LastOwnerError,
    MemberAuthorityError,
    MemberMutationError,
    SeatCapacityError,
    VALID_ROLES,
    WorkspacePersistenceError,
)


router = APIRouter(prefix="/api/workspace", tags=["workspace"])


class MemberPayload(BaseModel):
    meta_user_id: str = Field(min_length=3, max_length=80)
    role: str = Field(pattern="^(owner|admin|operator|viewer)$")
    name: Optional[str] = Field(default=None, max_length=120)


@router.get("/admin")
async def workspace_admin(request: Request):
    access = require_workspace_access(request, capability="member_admin")
    repository = _workspace_repository(request)
    workspace = _ensure_workspace(repository, access)
    return {
        "workspace": _public_workspace(workspace),
        "members": _public_members(repository.list_members(access["workspace_id"])),
        "current_user": {
            "meta_user_id": access.get("meta_user_id"),
            "role": access["role"],
            "can_manage_billing": access["can_manage_billing"],
        },
    }


@router.post("/admin/members")
async def upsert_workspace_member(payload: MemberPayload, request: Request):
    require_csrf(request)
    access = require_workspace_access(request, capability="member_admin")
    repository = _workspace_repository(request)
    _ensure_workspace(repository, access)
    member = _mutate_member(
        repository,
        access,
        target_meta_user_id=payload.meta_user_id.strip(),
        role=payload.role,
        name=payload.name,
    )
    return {"member": _public_member(member), "members": _public_members(repository.list_members(access["workspace_id"]))}


@router.delete("/admin/members/{meta_user_id}")
async def remove_workspace_member(meta_user_id: str, request: Request):
    require_csrf(request)
    access = require_workspace_access(request, capability="member_admin")
    repository = _workspace_repository(request)
    _ensure_workspace(repository, access)
    removed = _mutate_member(
        repository,
        access,
        target_meta_user_id=meta_user_id,
        remove=True,
    )
    return {"member": _public_member(removed), "members": _public_members(repository.list_members(access["workspace_id"]))}


def _workspace_repository(request: Request):
    repository = getattr(request.app.state, "workspace_repository", None)
    if repository is None:
        raise HTTPException(status_code=503, detail="Workspace persistence is not configured.")
    return repository


def _ensure_workspace(repository, access: dict) -> dict:
    workspace_id = access["workspace_id"]
    workspace = repository.get_workspace(workspace_id)
    if workspace:
        return workspace
    raise HTTPException(status_code=404, detail="Workspace not found")


def _mutate_member(
    repository,
    access: dict,
    *,
    target_meta_user_id: str,
    role: Optional[str] = None,
    name: Optional[str] = None,
    remove: bool = False,
) -> dict:
    try:
        return repository.mutate_member(
            access["workspace_id"],
            actor_meta_user_id=access["meta_user_id"],
            target_meta_user_id=target_meta_user_id,
            role=role,
            name=name,
            remove=remove,
        )
    except MemberAuthorityError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except SeatCapacityError as exc:
        raise HTTPException(
            status_code=409,
            detail="Seat limit reached. Increase paid capacity before inviting another user.",
        ) from exc
    except LastOwnerError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (IdentityConflictError, MemberMutationError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except WorkspacePersistenceError as exc:
        raise HTTPException(
            status_code=503, detail="Workspace membership is temporarily unavailable."
        ) from exc


def _public_workspace(workspace: dict) -> dict:
    return {
        "id": workspace["id"],
        "name": workspace["name"],
        "plan": workspace["plan"],
        "billing_status": workspace["billing_status"],
        "access_mode": workspace["access_mode"],
        "seat_count": workspace["seat_count"],
        "seat_limit": workspace["seat_limit"],
        "stripe_customer_configured": bool(workspace.get("stripe_customer_id")),
        "stripe_subscription_configured": bool(workspace.get("stripe_subscription_id")),
    }


def _public_members(members: list[dict]) -> list[dict]:
    return [_public_member(member) for member in members if member.get("role") in VALID_ROLES]


def _public_member(member: dict) -> dict:
    return {
        "meta_user_id": member["meta_user_id"],
        "name": member.get("name") or "",
        "role": member["role"],
        "status": member["status"],
        "created_by": member.get("created_by") or "",
        "created_at": member.get("created_at"),
        "updated_at": member.get("updated_at"),
    }
