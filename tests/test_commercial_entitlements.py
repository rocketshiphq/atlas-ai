import unittest
from unittest.mock import patch

from fastapi import HTTPException

import commercial_access


class FakeWorkspaceRepository:
    def __init__(self, *, identity=None, workspace=None, member=None, error=None):
        self.identity = identity
        self.workspace = workspace
        self.member = member
        self.error = error

    def get_identity(self, _meta_user_id):
        if self.error:
            raise self.error
        return self.identity

    def get_workspace(self, _workspace_id):
        if self.error:
            raise self.error
        return self.workspace

    def get_member(self, _workspace_id, _meta_user_id):
        if self.error:
            raise self.error
        return self.member


def request_with(repository):
    state = type("State", (), {"workspace_repository": repository})()
    app = type("App", (), {"state": state})()
    return type("Request", (), {"app": app})()


def directory(role="owner", billing_status="active"):
    return FakeWorkspaceRepository(
        identity={
            "meta_user_id": "meta_1",
            "workspace_id": "workspace_1",
            "role": role,
            "status": "active",
        },
        workspace={
            "id": "workspace_1",
            "name": "Client Co",
            "plan": "managed",
            "billing_status": billing_status,
            "access_mode": "invite",
            "seat_count": 1,
            "seat_limit": 3,
        },
        member={"meta_user_id": "meta_1", "role": role, "status": "active"},
    )


class CommercialEntitlementTest(unittest.TestCase):
    production = {"ENVIRONMENT": "production"}

    def resolve(self, repository, *, session=None, env=None):
        session = session or {"meta_user_id": "meta_1", "workspace_id": "workspace_1"}
        with patch.object(
            commercial_access,
            "get_session_data",
            side_effect=lambda _request, key, default=None: session.get(key, default),
        ):
            return commercial_access.resolve_request_access(
                request_with(repository), env=env or self.production
            )

    def test_named_capability_matrix_is_exhaustive_and_role_appropriate(self):
        expected = {
            "owner": (True, True, True, True),
            "admin": (True, True, True, False),
            "operator": (True, True, False, False),
            "viewer": (True, False, False, False),
        }
        for role, (product, launch, members, commercial) in expected.items():
            with self.subTest(role=role):
                context = self.resolve(directory(role))
                self.assertEqual(
                    set(context.capabilities), set(commercial_access.CAPABILITIES)
                )
                self.assertTrue(context.capabilities["identity"])
                self.assertEqual(context.capabilities["product_read"], product)
                self.assertEqual(context.capabilities["launch_write"], launch)
                self.assertEqual(context.capabilities["member_admin"], members)
                self.assertEqual(context.capabilities["commercial_owner"], commercial)
                self.assertEqual(context.capabilities["billing_recovery"], commercial)

    def test_restricted_owner_keeps_identity_and_billing_recovery_but_not_product(self):
        for status, state in [
            ("pending_payment", "pending"),
            ("past_due", "recovery"),
            ("suspended", "recovery"),
            ("canceled", "canceled"),
        ]:
            with self.subTest(status=status):
                context = self.resolve(directory("owner", status))
                self.assertEqual(context.commercial_state, state)
                self.assertTrue(context.capabilities["identity"])
                self.assertTrue(context.capabilities["billing_recovery"])
                self.assertTrue(context.capabilities["commercial_owner"])
                self.assertFalse(context.capabilities["product_read"])
                self.assertFalse(context.capabilities["launch_write"])
                self.assertFalse(context.capabilities["member_admin"])

    def test_complimentary_owner_has_product_access_without_paid_status(self):
        context = self.resolve(directory("owner", "internal"))

        self.assertEqual(context.commercial_state, "active")
        self.assertTrue(context.capabilities["product_read"])
        self.assertTrue(context.capabilities["launch_write"])
        self.assertTrue(context.capabilities["member_admin"])
        self.assertTrue(context.capabilities["commercial_owner"])

    def test_tenant_deletion_marker_revokes_every_capability_immediately(self):
        repository = directory("owner", "canceled")
        repository.workspace["deletion_status"] = "running"

        context = self.resolve(repository)

        self.assertFalse(any(context.capabilities.values()))
        self.assertEqual(context.commercial_state, "unavailable")

    def test_production_fails_closed_on_missing_or_mismatched_directory_records(self):
        repositories = [
            None,
            FakeWorkspaceRepository(),
            directory(),
            directory(),
            directory(),
            directory(),
        ]
        sessions = [
            None,
            None,
            {"meta_user_id": "meta_1"},
            {"meta_user_id": "meta_1", "workspace_id": "wrong"},
            {"meta_user_id": "wrong", "workspace_id": "workspace_1"},
            {"meta_user_id": "meta_1", "workspace_id": "workspace_1"},
        ]
        repositories[2] = directory()
        repositories[3].identity["workspace_id"] = "workspace_1"
        repositories[4].identity["meta_user_id"] = "meta_1"
        repositories[5].member["role"] = "viewer"

        for index, (repository, session) in enumerate(zip(repositories, sessions)):
            with self.subTest(case=index):
                context = self.resolve(repository, session=session or {})
                self.assertFalse(any(context.capabilities.values()))
                self.assertEqual(context.commercial_state, "unavailable")

    def test_production_repository_error_is_closed_and_sanitized(self):
        context = self.resolve(
            FakeWorkspaceRepository(error=RuntimeError("database secret detail"))
        )
        payload = commercial_access.workspace_status_payload_from_context(context)

        self.assertFalse(any(payload["capabilities"].values()))
        self.assertEqual(payload["commercial_state"], "unavailable")
        self.assertNotIn("database secret detail", repr(payload))

    def test_local_fallback_requires_explicit_open_mode(self):
        session = {"meta_user_id": "local_user", "workspace_id": "local_workspace"}
        closed = self.resolve(
            None,
            session=session,
            env={"ENVIRONMENT": "development", "ATLAS_ACCESS_MODE": "invite"},
        )
        opened = self.resolve(
            None,
            session=session,
            env={
                "ENVIRONMENT": "development",
                "ATLAS_ACCESS_MODE": "open",
                "ATLAS_WORKSPACE_ID": "local_workspace",
                "ATLAS_WORKSPACE_STATUS": "active",
                "ATLAS_DEFAULT_ROLE": "operator",
            },
        )

        self.assertFalse(any(closed.capabilities.values()))
        self.assertTrue(opened.capabilities["identity"])
        self.assertTrue(opened.capabilities["product_read"])
        self.assertTrue(opened.capabilities["launch_write"])
        self.assertFalse(opened.capabilities["commercial_owner"])

    def test_status_payload_is_sanitized_and_preserves_legacy_keys(self):
        context = self.resolve(directory("owner"))
        payload = commercial_access.workspace_status_payload_from_context(context)

        self.assertEqual(payload["workspace_id"], "workspace_1")
        self.assertEqual(payload["commercial_state"], "active")
        self.assertTrue(payload["access_allowed"])
        self.assertTrue(payload["can_launch"])
        self.assertTrue(payload["can_manage_billing"])
        self.assertNotIn("identity", payload)
        self.assertNotIn("member", payload)

    def test_unknown_capability_never_defaults_to_read(self):
        context = self.resolve(directory("owner"))
        self.assertFalse(commercial_access.capability_allowed(context, "typo"))
        with patch.object(commercial_access, "resolve_request_access", return_value=context):
            with self.assertRaises(HTTPException) as raised:
                commercial_access.require_workspace_access(
                    request_with(directory()), capability="typo", env=self.production
                )
        self.assertEqual(raised.exception.status_code, 403)


if __name__ == "__main__":
    unittest.main(verbosity=2)
