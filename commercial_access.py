"""Commercial workspace access controls for Atlas.

This module is intentionally env-backed for the first commercial phase: it lets
the operator onboard managed company workspaces with Firestore-backed members
when available and env-backed bootstrap controls as a fallback.
"""

from __future__ import annotations

import logging
import os

import organization
from dataclasses import dataclass
from typing import Any, Literal, Mapping, Optional, cast

from fastapi import HTTPException, Request

from session_manager import get_session_data


ACTIVE_WORKSPACE_STATUSES = frozenset({"active", "trialing", "internal"})
READ_ROLES = frozenset({"owner", "admin", "operator", "viewer"})
WRITE_ROLES = frozenset({"owner", "admin", "operator"})
BILLING_ROLES = frozenset({"owner", "admin"})
ROLE_ORDER = ("owner", "admin", "operator", "viewer")
logger = logging.getLogger(__name__)

Capability = Literal[
    "identity",
    "billing_recovery",
    "product_read",
    "launch_write",
    "member_admin",
    "commercial_owner",
]
CAPABILITIES: tuple[Capability, ...] = (
    "identity",
    "billing_recovery",
    "product_read",
    "launch_write",
    "member_admin",
    "commercial_owner",
)
LEGACY_CAPABILITIES: Mapping[str, Capability] = {
    "read": "product_read",
    "write": "launch_write",
    "billing": "commercial_owner",
}
TRUE_VALUES = frozenset({"1", "true", "yes", "on"})


@dataclass(frozen=True)
class AccessContext:
    """Trusted, sanitized result of resolving one request's tenant authority."""

    workspace_id: Optional[str]
    workspace_name: Optional[str]
    plan: Optional[str]
    billing_status: Optional[str]
    access_mode: Optional[str]
    role: Optional[str]
    seat_count: int
    seat_limit: int
    meta_user_id: Optional[str]
    commercial_state: str
    capabilities: Mapping[str, bool]
    resolution_error: Optional[str] = None


def is_production_env(env: Optional[Mapping[str, str]] = None) -> bool:
    env = env or os.environ
    # Treat an explicit ENVIRONMENT=production/prod as production too, not just
    # Railway — otherwise a production deploy on any other host silently runs in
    # open mode (identity/invite enforcement becomes a no-op), leaving the
    # workspace-scoped read guards effectively unauthenticated. Mirrors the
    # SECRET_KEY requirement in app_simple._required_session_secret.
    if env.get("RAILWAY_ENVIRONMENT") is not None or env.get("K_SERVICE") is not None:
        return True
    return (env.get("ENVIRONMENT") or "").strip().lower() in (
        "production",
        "prod",
        "staging",
    )


def commercial_public_access_enabled(
    env: Optional[Mapping[str, str]] = None,
) -> bool:
    """Return true only for the explicit temporary production access override.

    This is deliberately separate from ``ATLAS_ACCESS_MODE``. The commercial
    runtime otherwise fails closed in production, while this owner-approved
    bridge admits any *verified Meta identity* as a non-billing operator until
    Stripe launch readiness is complete.
    """
    source = os.environ if env is None else env
    return is_production_env(source) and str(
        source.get("COMMERCIAL_PUBLIC_ACCESS_ENABLED") or ""
    ).strip().lower() in TRUE_VALUES


def commercial_access_mode(env: Optional[Mapping[str, str]] = None) -> str:
    """Return open or invite.

    Production defaults to invite so an app-review-approved Meta app does not
    become public self-serve just because the site is reachable.
    """
    env = env or os.environ
    if commercial_public_access_enabled(env):
        return "open"
    configured = (env.get("ATLAS_ACCESS_MODE") or "").strip().lower()
    if configured in {"open", "invite"}:
        return configured
    return "invite" if is_production_env(env) else "open"


def workspace_id(env: Optional[Mapping[str, str]] = None) -> str:
    env = env or os.environ
    return (env.get("ATLAS_WORKSPACE_ID") or "default").strip() or "default"


def workspace_billing_status(env: Optional[Mapping[str, str]] = None) -> str:
    env = env or os.environ
    return (env.get("ATLAS_WORKSPACE_STATUS") or "active").strip().lower() or "active"


def workspace_name(env: Optional[Mapping[str, str]] = None) -> str:
    env = env or os.environ
    default = organization.organization_name() or "Atlas"
    return (env.get("ATLAS_WORKSPACE_NAME") or default).strip() or default


def workspace_plan(env: Optional[Mapping[str, str]] = None) -> str:
    env = env or os.environ
    return (env.get("ATLAS_WORKSPACE_PLAN") or "managed").strip().lower() or "managed"


def workspace_seat_count(env: Optional[Mapping[str, str]] = None) -> int:
    env = env or os.environ
    return _positive_int(env.get("ATLAS_SEAT_COUNT"), default=1)


def workspace_seat_limit(env: Optional[Mapping[str, str]] = None) -> int:
    env = env or os.environ
    return _positive_int(env.get("ATLAS_SEAT_LIMIT"), default=workspace_seat_count(env))


def user_role(meta_user_id: Optional[str], env: Optional[Mapping[str, str]] = None) -> str:
    env = env or os.environ
    meta_user_id = str(meta_user_id or "")
    for role in ROLE_ORDER:
        if meta_user_id and meta_user_id in _ids_for_role(role, env):
            return role
    default_role = (env.get("ATLAS_DEFAULT_ROLE") or "operator").strip().lower()
    return default_role if default_role in READ_ROLES else "operator"


def resolve_request_access(
    request: Optional[Request], env: Optional[Mapping[str, str]] = None
) -> AccessContext:
    """Resolve session -> identity directory -> workspace/member, or deny.

    The environment-backed workspace is available when a developer selects
    local open mode, or through the explicit temporary production public-access
    bridge. The production bridge still requires a verified Meta identity and
    always returns a non-billing operator; it never trusts environment role lists.
    """
    if request is not None and env is None:
        cached = getattr(request.state, "commercial_access_context", None)
        if isinstance(cached, AccessContext):
            return cached
    env = env or os.environ
    meta_user_id = _clean_id(_session_value(request, "meta_user_id"))
    session_workspace_id = _clean_id(_session_value(request, "workspace_id"))
    local_open = not is_production_env(env) and commercial_access_mode(env) == "open"
    production_public = commercial_public_access_enabled(env)
    repository = _workspace_repository(request)

    if production_public:
        if not meta_user_id:
            return _closed_context(
                meta_user_id=None,
                workspace_id=None,
                error="identity_missing",
            )
        return _production_public_context(meta_user_id, env)

    # Anonymous local open mode remains usable for smoke tests and development;
    # every deployed or invite-mode request must carry both trusted pointers.
    if not meta_user_id or not session_workspace_id:
        if local_open:
            return _local_open_context(meta_user_id, session_workspace_id, env)
        return _closed_context(
            meta_user_id=meta_user_id,
            workspace_id=session_workspace_id,
            error="identity_missing",
        )

    if repository is None:
        if local_open:
            return _local_open_context(meta_user_id, session_workspace_id, env)
        return _closed_context(
            meta_user_id=meta_user_id,
            workspace_id=session_workspace_id,
            error="directory_unavailable",
        )

    try:
        identity = repository.get_identity(meta_user_id)
        workspace = repository.get_workspace(session_workspace_id)
        member = repository.get_member(session_workspace_id, meta_user_id)
    except Exception as exc:
        logger.warning("Commercial access directory read failed: %s", type(exc).__name__)
        if local_open:
            return _local_open_context(meta_user_id, session_workspace_id, env)
        return _closed_context(
            meta_user_id=meta_user_id,
            workspace_id=session_workspace_id,
            error="directory_error",
        )

    if not _directory_records_agree(
        meta_user_id, session_workspace_id, identity, workspace, member
    ):
        if local_open:
            return _local_open_context(meta_user_id, session_workspace_id, env)
        return _closed_context(
            meta_user_id=meta_user_id,
            workspace_id=session_workspace_id,
            error="identity_mismatch",
        )

    role = cast(str, _member_role(member))
    billing_status = str(workspace.get("billing_status") or "").strip().lower()
    commercial_state = _commercial_state(billing_status)
    capabilities = _capability_map(role, billing_status)
    return AccessContext(
        workspace_id=session_workspace_id,
        workspace_name=_optional_text(workspace.get("name")),
        plan=_optional_text(workspace.get("plan")),
        billing_status=billing_status or None,
        access_mode=_optional_text(workspace.get("access_mode")),
        role=role,
        seat_count=_safe_nonnegative_int(workspace.get("seat_count")),
        seat_limit=_safe_nonnegative_int(workspace.get("seat_limit")),
        meta_user_id=meta_user_id,
        commercial_state=commercial_state,
        capabilities=capabilities,
    )


def capability_allowed(context: AccessContext, capability: str) -> bool:
    """Return false for every unrecognized capability (never default to read)."""
    return capability in CAPABILITIES and context.capabilities.get(capability) is True


def workspace_status_payload_from_context(context: AccessContext) -> dict:
    """Return the browser-safe capability contract plus transitional keys."""
    return {
        "workspace_id": context.workspace_id,
        "workspace_name": context.workspace_name,
        "plan": context.plan,
        "billing_status": context.billing_status,
        "access_mode": context.access_mode,
        "commercial_state": context.commercial_state,
        "capabilities": {
            capability: capability_allowed(context, capability)
            for capability in CAPABILITIES
        },
        # Compatibility keys for current routes and browser code. They are
        # derived from the named policy and are not independent authorities.
        "access_allowed": capability_allowed(context, "product_read"),
        "role": context.role,
        "can_launch": capability_allowed(context, "launch_write"),
        "can_manage_billing": capability_allowed(context, "commercial_owner"),
        "seat_count": context.seat_count,
        "seat_limit": context.seat_limit,
        "meta_user_id": context.meta_user_id,
    }


def workspace_status_payload(
    request: Optional[Request] = None, env: Optional[Mapping[str, str]] = None
) -> dict:
    return workspace_status_payload_from_context(resolve_request_access(request, env))


def require_workspace_access(
    request: Request,
    *,
    capability: str = "read",
    env: Optional[Mapping[str, str]] = None,
) -> dict:
    """Require a valid workspace, billing status, invite, and role.

    Local development remains open by default so tests and one-off smoke runs do
    not need fake users. Production and invite mode enforce authentication.
    """
    env = env or os.environ
    context = resolve_request_access(request, env)
    resolved_capability = LEGACY_CAPABILITIES.get(capability, capability)

    if context.resolution_error in {"directory_unavailable", "directory_error"}:
        raise HTTPException(status_code=503, detail="Workspace access is temporarily unavailable.")
    if not capability_allowed(context, "identity"):
        raise HTTPException(status_code=401, detail="Not authenticated")
    if resolved_capability not in CAPABILITIES:
        raise HTTPException(status_code=403, detail="Unknown workspace capability.")
    if capability_allowed(context, resolved_capability):
        return workspace_status_payload_from_context(context)

    if (
        resolved_capability in {"product_read", "launch_write", "member_admin"}
        and context.billing_status not in ACTIVE_WORKSPACE_STATUSES
    ):
        raise HTTPException(
            status_code=402,
            detail=(
                "Workspace billing is not active. Contact "
                f"{organization.organization_name() or 'your Atlas administrator'} to restore Atlas access."
            ),
        )
    raise HTTPException(
        status_code=403,
        detail=f"Your Atlas role does not allow {resolved_capability} access.",
    )


def require_launch_workspace_access(
    request: Request,
    launch: Mapping[str, Any],
    *,
    env: Optional[Mapping[str, str]] = None,
) -> dict:
    status = require_workspace_access(request, capability="read", env=env)
    launch_workspace = str((launch or {}).get("workspace_id") or "")
    if launch_workspace and launch_workspace != status["workspace_id"]:
        raise HTTPException(status_code=404, detail="Launch not found")
    return status


def _closed_context(
    *, meta_user_id: Optional[str], workspace_id: Optional[str], error: str
) -> AccessContext:
    return AccessContext(
        workspace_id=workspace_id,
        workspace_name=None,
        plan=None,
        billing_status=None,
        access_mode=None,
        role=None,
        seat_count=0,
        seat_limit=0,
        meta_user_id=meta_user_id,
        commercial_state="unavailable",
        capabilities={capability: False for capability in CAPABILITIES},
        resolution_error=error,
    )


def _local_open_context(
    meta_user_id: Optional[str],
    session_workspace_id: Optional[str],
    env: Mapping[str, str],
) -> AccessContext:
    local_workspace_id = session_workspace_id or workspace_id(env)
    role = user_role(meta_user_id, env)
    billing_status = workspace_billing_status(env)
    return AccessContext(
        workspace_id=local_workspace_id,
        workspace_name=workspace_name(env),
        plan=workspace_plan(env),
        billing_status=billing_status,
        access_mode="open",
        role=role,
        seat_count=workspace_seat_count(env),
        seat_limit=workspace_seat_limit(env),
        meta_user_id=meta_user_id,
        commercial_state=_commercial_state(billing_status),
        capabilities=_capability_map(role, billing_status, identity=True),
    )


def _production_public_context(
    meta_user_id: str,
    env: Mapping[str, str],
) -> AccessContext:
    """Grant product access to one verified Meta identity, never billing power."""
    billing_status = "internal"
    role = "operator"
    return AccessContext(
        workspace_id=workspace_id(env),
        workspace_name=workspace_name(env),
        plan=workspace_plan(env),
        billing_status=billing_status,
        access_mode="open",
        role=role,
        seat_count=1,
        seat_limit=1,
        meta_user_id=meta_user_id,
        commercial_state=_commercial_state(billing_status),
        capabilities=_capability_map(role, billing_status, identity=True),
    )


def _directory_records_agree(
    meta_user_id: str,
    session_workspace_id: str,
    identity: Optional[Mapping[str, Any]],
    workspace: Optional[Mapping[str, Any]],
    member: Optional[Mapping[str, Any]],
) -> bool:
    if not identity or not workspace or not member:
        return False
    identity_meta_user_id = _clean_id(identity.get("meta_user_id"))
    identity_workspace_id = _clean_id(identity.get("workspace_id"))
    workspace_document_id = _clean_id(workspace.get("id"))
    member_meta_user_id = _clean_id(member.get("meta_user_id"))
    identity_role = str(identity.get("role") or "").strip().lower()
    member_role = _member_role(member)
    return bool(
        identity.get("status") == "active"
        and identity_meta_user_id == meta_user_id
        and identity_workspace_id == session_workspace_id
        and workspace_document_id == session_workspace_id
        and not workspace.get("deletion_status")
        and member_meta_user_id == meta_user_id
        and member_role
        and identity_role == member_role
    )


def _capability_map(
    role: str, billing_status: str, *, identity: bool = True
) -> dict[str, bool]:
    paid = billing_status in ACTIVE_WORKSPACE_STATUSES
    owner = role == "owner"
    return {
        "identity": identity,
        "billing_recovery": identity and owner,
        "product_read": identity and paid and role in READ_ROLES,
        "launch_write": identity and paid and role in WRITE_ROLES,
        "member_admin": identity and paid and role in {"owner", "admin"},
        "commercial_owner": identity and owner,
    }


def _commercial_state(billing_status: str) -> str:
    if billing_status in ACTIVE_WORKSPACE_STATUSES:
        return "active"
    if billing_status == "pending_payment":
        return "pending"
    if billing_status in {"past_due", "suspended"}:
        return "recovery"
    if billing_status == "canceled":
        return "canceled"
    return "unavailable"


def _clean_id(value: Any) -> Optional[str]:
    cleaned = str(value or "").strip()
    return cleaned or None


def _optional_text(value: Any) -> Optional[str]:
    cleaned = str(value or "").strip()
    return cleaned or None


def _safe_nonnegative_int(value: Any) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, parsed)


def _is_invited(
    request: Optional[Request],
    meta_user_id: Optional[str],
    env: Mapping[str, str],
    *,
    workspace_member: Optional[Mapping[str, Any]] = None,
) -> bool:
    meta_user_id = str(meta_user_id or "")
    member = workspace_member if workspace_member is not None else _workspace_member(request, meta_user_id, env)
    if _member_role(member) in READ_ROLES:
        return True
    invited = _csv_set(env.get("ATLAS_ALLOWED_META_USER_IDS"))
    for role in ROLE_ORDER:
        invited.update(_ids_for_role(role, env))
    return bool(meta_user_id) and meta_user_id in invited


def _any_invite_ids_configured(env: Mapping[str, str]) -> bool:
    """True if any invite/role allow-list is configured (so invite mode can admit
    someone). When false, invite mode denies everyone — used to warn the operator."""
    if _csv_set(env.get("ATLAS_ALLOWED_META_USER_IDS")):
        return True
    return any(_ids_for_role(role, env) for role in ROLE_ORDER)


def _ids_for_role(role: str, env: Mapping[str, str]) -> set[str]:
    key = f"ATLAS_{role.upper()}_META_USER_IDS"
    return _csv_set(env.get(key))


def _csv_set(value: Optional[str]) -> set[str]:
    if not value:
        return set()
    return {item.strip() for item in value.split(",") if item.strip()}


def _positive_int(value: Optional[str], *, default: int) -> int:
    try:
        parsed = int(str(value or "").strip())
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default


def _workspace_repository(request: Optional[Request]):
    if request is None:
        return None
    try:
        return getattr(request.app.state, "workspace_repository", None)
    except Exception:
        return None


def _workspace_document(request: Optional[Request], env: Mapping[str, str]) -> Optional[Mapping[str, Any]]:
    repository = _workspace_repository(request)
    if repository is None:
        return None
    try:
        return repository.get_workspace(workspace_id(env))
    except Exception as exc:
        logger.warning("Workspace repository read failed: %s", exc)
        return None


def _workspace_member(
    request: Optional[Request],
    meta_user_id: Optional[str],
    env: Mapping[str, str],
) -> Optional[Mapping[str, Any]]:
    if not meta_user_id:
        return None
    repository = _workspace_repository(request)
    if repository is None:
        return None
    try:
        return repository.get_member(workspace_id(env), str(meta_user_id))
    except Exception as exc:
        logger.warning("Workspace member read failed: %s", exc)
        return None


def _member_role(member: Optional[Mapping[str, Any]]) -> Optional[str]:
    if not member or member.get("status") != "active":
        return None
    role = str(member.get("role") or "").lower()
    return role if role in READ_ROLES else None


def _workspace_field(workspace: Optional[Mapping[str, Any]], key: str, default):
    if not workspace:
        return default
    value = workspace.get(key)
    if value is None or value == "":
        return default
    return value


def _workspace_int(workspace: Optional[Mapping[str, Any]], key: str, default: int) -> int:
    if not workspace:
        return default
    value = workspace.get(key)
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default


def _session_value(request: Optional[Request], key: str):
    if request is None:
        return None
    try:
        return get_session_data(request, key)
    except Exception:
        return None
