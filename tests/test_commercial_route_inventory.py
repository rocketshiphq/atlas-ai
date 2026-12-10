import re
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

import app_simple
from commercial_route_policy import ROUTE_POLICIES, route_inventory


def _request_path(path):
    return re.sub(r"\{[^}]+\}", "resource_1", path)


def _method(route):
    methods = set(getattr(route, "methods", set()) or set())
    return sorted(methods - {"HEAD", "OPTIONS"})[0] if methods else "GET"


def _workspace_routes():
    routes = []
    for route in app_simple.app.routes:
        policy = ROUTE_POLICIES.get(str(getattr(route, "name", "")))
        if policy is not None and policy.capability is not None:
            routes.append(route)
    return routes


def test_every_registered_route_has_an_explicit_reviewed_principal_class():
    inventory = route_inventory(app_simple.app.routes)

    assert len(inventory) == len(app_simple.app.routes)
    assert all(policy is not None for _path, _name, policy in inventory)
    expected = {"browser_session", "meta_oauth", "owner_claim", "public", "safe_status", "workspace"}
    assert {policy.principal for _path, _name, policy in inventory} == expected


def test_every_workspace_route_is_denied_by_its_named_capability_before_handler():
    client = TestClient(app_simple.app)
    seen = []

    def deny(_request, *, capability, **_kwargs):
        seen.append(capability)
        raise HTTPException(status_code=418, detail=f"denied:{capability}")

    with patch("app_simple.require_workspace_access", side_effect=deny):
        for route in _workspace_routes():
            policy = ROUTE_POLICIES[route.name]
            response = client.request(_method(route), _request_path(route.path))
            assert response.status_code == 418, (route.name, response.text)
            assert response.json()["detail"] == f"denied:{policy.capability}"

    assert len(seen) == len(_workspace_routes())


def test_every_browser_mutation_policy_requires_csrf_before_handler():
    client = TestClient(app_simple.app)
    csrf_routes = [
        route
        for route in _workspace_routes()
        if ROUTE_POLICIES[route.name].csrf
    ]

    with patch("app_simple.require_workspace_access", return_value={}), patch(
        "app_simple.require_csrf",
        side_effect=HTTPException(status_code=419, detail="csrf required"),
    ):
        for route in csrf_routes:
            response = client.request(_method(route), _request_path(route.path))
            assert response.status_code == 419, (route.name, response.text)


def test_stale_production_browser_mutation_requires_controlled_reload():
    client = TestClient(app_simple.app)
    with patch("app_simple.is_production_env", return_value=True):
        response = client.post("/api/meta/logout")

    assert response.status_code == 409
    assert response.json()["code"] == "client_upgrade_required"
    assert response.headers["x-atlas-client-upgrade"] == "required"


def test_unclassified_registered_route_fails_closed():
    client = TestClient(app_simple.app)
    removed = ROUTE_POLICIES.pop("get_campaigns")
    try:
        response = client.get("/api/meta/campaigns")
    finally:
        ROUTE_POLICIES["get_campaigns"] = removed

    assert response.status_code == 503
    assert "access policy" in response.json()["detail"]


def test_active_in_memory_job_from_another_workspace_is_not_disclosed():
    client = TestClient(app_simple.app)
    app_simple.jobs["job_cross"] = {
        "id": "job_cross",
        "workspace_id": "workspace_other",
        "status": "processing",
        "created_at": 1,
    }
    access = {"workspace_id": "workspace_current"}
    try:
        with patch("app_simple.require_workspace_access", return_value=access):
            response = client.get("/api/jobs/job_cross")
    finally:
        app_simple.jobs.pop("job_cross", None)

    assert response.status_code == 404
