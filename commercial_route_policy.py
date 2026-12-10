"""Reviewed, deny-by-default principal policy for every Atlas HTTP route."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Optional

from starlette.routing import Match


@dataclass(frozen=True, slots=True)
class RoutePolicy:
    principal: str
    capability: Optional[str] = None
    csrf: bool = False


def _policy(
    principal: str, capability: Optional[str] = None, *, csrf: bool = False
) -> RoutePolicy:
    return RoutePolicy(principal=principal, capability=capability, csrf=csrf)


PUBLIC = _policy("public")
SELF_GUARDED = _policy("self_guarded")
UNCLASSIFIED = _policy("unclassified")
IDENTITY = _policy("workspace", "identity")
PRODUCT_READ = _policy("workspace", "product_read")
LAUNCH_WRITE = _policy("workspace", "launch_write")
MEMBER_ADMIN = _policy("workspace", "member_admin")


ROUTE_POLICIES: dict[str, RoutePolicy] = {
    # Framework/static and deliberately public shell/trust routes.
    "openapi": PUBLIC,
    "swagger_ui_html": PUBLIC,
    "swagger_ui_redirect": PUBLIC,
    "redoc_html": PUBLIC,
    "static": PUBLIC,
    "healthz": PUBLIC,
    "readyz": PUBLIC,
    "login_page": PUBLIC,
    "owner_claim_page": PUBLIC,
    "privacy_page": PUBLIC,
    "terms_page": PUBLIC,
    "security_page": PUBLIC,
    "pricing_page": PUBLIC,
    "serve_frontend": PUBLIC,
    # These routes implement a distinct bearer/OAuth/webhook/OIDC/billing policy.
    "bind_owner_claim": _policy("owner_claim"),
    "meta_auth": _policy("meta_oauth"),
    "meta_callback": _policy("meta_oauth"),
    "get_auth_status": _policy("safe_status"),
    "logout": _policy("browser_session", csrf=True),
    "get_workspace_status": _policy("safe_status"),
    "billing_status": _policy("safe_status"),
    "create_checkout_session": _policy("commercial_owner", csrf=True),
    "create_customer_portal": _policy("commercial_owner", csrf=True),
    "update_workspace_seats": _policy("commercial_owner", csrf=True),
    "stripe_webhook": _policy("stripe_signature"),
    "process_billing_task": _policy("oidc_task"),
    "process_commercial_sweep": _policy("oidc_sweeper"),
    # Google OAuth is attached only to a valid commercial identity; Drive data is
    # paid product data. Logout remains available during billing recovery.
    "google_auth": IDENTITY,
    "google_callback": IDENTITY,
    "get_google_auth_status": PRODUCT_READ,
    "google_logout": _policy("workspace", "identity", csrf=True),
    "get_folder_files": PRODUCT_READ,
    "get_folder_contents": PRODUCT_READ,
    "search_google_drive": PRODUCT_READ,
    "get_folder_path": PRODUCT_READ,
    "get_file_content": PRODUCT_READ,
    # Workspace-scoped history and asynchronous job state are product data.
    "list_launches": PRODUCT_READ,
    "get_launch": PRODUCT_READ,
    "list_launch_items": PRODUCT_READ,
    "export_launch_csv": PRODUCT_READ,
    "get_job_status": PRODUCT_READ,
    # Membership reads/writes require the paid member-admin policy. Browser
    # mutation routes additionally require the session-bound CSRF proof.
    "workspace_admin": MEMBER_ADMIN,
    "upsert_workspace_member": _policy("workspace", "member_admin", csrf=True),
    "remove_workspace_member": _policy("workspace", "member_admin", csrf=True),
    # Meta browse/selection is product data; creation/upload is a paid write.
    "get_meta_accounts": PRODUCT_READ,
    "get_meta_pages": PRODUCT_READ,
    "debug_page_access": PRODUCT_READ,
    "get_page_by_id": PRODUCT_READ,
    "select_account": _policy("workspace", "product_read", csrf=True),
    "get_template_ads": PRODUCT_READ,
    "get_ad_creative_details": PRODUCT_READ,
    "get_ad_sets": PRODUCT_READ,
    "get_adset_details": PRODUCT_READ,
    "create_adset": _policy("workspace", "launch_write", csrf=True),
    "get_campaigns": PRODUCT_READ,
    "get_campaign_details": PRODUCT_READ,
    "create_campaign": _policy("workspace", "launch_write", csrf=True),
    "upload_file": _policy("workspace", "launch_write", csrf=True),
    "upload_batch": _policy("workspace", "launch_write", csrf=True),
    "clone_app_ad": _policy("workspace", "launch_write", csrf=True),
}


def matching_route_policy(routes: Iterable[object], scope: dict) -> RoutePolicy | None:
    """Return the reviewed policy for the route that fully matches this request."""
    for route in routes:
        matches = getattr(route, "matches", None)
        if not callable(matches):
            continue
        match, _child_scope = matches(scope)
        if match is Match.FULL:
            return ROUTE_POLICIES.get(
                str(getattr(route, "name", "")), UNCLASSIFIED
            )
    return None


def route_inventory(routes: Iterable[object]) -> list[tuple[str, str, RoutePolicy | None]]:
    """Expose a deterministic inventory used by readiness and regression tests."""
    inventory = []
    for route in routes:
        path = str(getattr(route, "path", ""))
        name = str(getattr(route, "name", ""))
        if path:
            inventory.append((path, name, ROUTE_POLICIES.get(name)))
    return sorted(inventory)
