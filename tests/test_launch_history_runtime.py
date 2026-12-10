import ast
import importlib
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI

from persistence.firestore_launches import FirestoreLaunchRepository
from persistence.launch_history_runtime import (
    LaunchHistoryConfigurationError,
    build_launch_history_repository_from_env,
    configure_launch_history_repository,
)


class FakeFirestoreModule(types.ModuleType):
    def __init__(self, *, client_error=None):
        super().__init__("firebase_admin.firestore")
        self.client_calls = 0
        self.client_instance = object()
        self.client_error = client_error

    def client(self):
        self.client_calls += 1
        if self.client_error:
            raise self.client_error
        return self.client_instance


class FakeFirebaseAdminModule(types.ModuleType):
    def __init__(self, *, already_initialized=False, initialize_error=None):
        super().__init__("firebase_admin")
        self.already_initialized = already_initialized
        self.initialize_calls = []
        self.initialize_error = initialize_error

    def get_app(self):
        if self.already_initialized:
            return object()
        raise ValueError("no app")

    def initialize_app(self, credential=None, options=None):
        self.initialize_calls.append({"credential": credential, "options": options})
        if self.initialize_error:
            raise self.initialize_error
        self.already_initialized = True
        return object()


class FakeCredentialsModule(types.ModuleType):
    def __init__(self, *, certificate_error=None):
        super().__init__("firebase_admin.credentials")
        self.certificate_calls = []
        self.certificate_error = certificate_error

    def Certificate(self, service_account):
        self.certificate_calls.append(service_account)
        if self.certificate_error:
            raise self.certificate_error
        return {"certificate": service_account.get("client_email")}


class LaunchHistoryRuntimeTest(unittest.TestCase):
    def test_default_backend_is_disabled(self):
        result = build_launch_history_repository_from_env({})

        self.assertFalse(result.enabled)
        self.assertIsNone(result.repository)
        self.assertIn("LAUNCH_HISTORY_BACKEND", result.reason)

    def test_backend_name_is_case_normalized(self):
        firebase_admin, firestore_module = self._install_fake_firebase_modules()

        result = build_launch_history_repository_from_env(
            {
                "LAUNCH_HISTORY_BACKEND": " FireStore ",
                "FIREBASE_PROJECT_ID": "demo-atlas",
            }
        )

        self.assertTrue(result.enabled)
        self.assertIsInstance(result.repository, FirestoreLaunchRepository)
        self.assertEqual(
            firebase_admin.initialize_calls,
            [{"credential": None, "options": {"projectId": "demo-atlas"}}],
        )
        self.assertEqual(firestore_module.client_calls, 1)

    def test_firestore_backend_supports_service_account_json_env(self):
        firebase_admin, firestore_module, credentials_module = self._install_fake_firebase_modules(
            include_credentials=True
        )

        result = build_launch_history_repository_from_env(
            {
                "LAUNCH_HISTORY_BACKEND": "firestore",
                "FIREBASE_PROJECT_ID": "demo-atlas",
                "FIREBASE_SERVICE_ACCOUNT_JSON": (
                    '{"client_email":"launch-history@demo-atlas.iam.gserviceaccount.com"}'
                ),
            }
        )

        self.assertTrue(result.enabled)
        self.assertEqual(
            credentials_module.certificate_calls,
            [{"client_email": "launch-history@demo-atlas.iam.gserviceaccount.com"}],
        )
        self.assertEqual(
            firebase_admin.initialize_calls,
            [
                {
                    "credential": {
                        "certificate": "launch-history@demo-atlas.iam.gserviceaccount.com"
                    },
                    "options": {"projectId": "demo-atlas"},
                }
            ],
        )
        self.assertEqual(firestore_module.client_calls, 1)

    def test_bad_service_account_json_is_controlled_configuration_error(self):
        self._install_fake_firebase_modules(include_credentials=True)

        with self.assertRaisesRegex(LaunchHistoryConfigurationError, "not valid JSON"):
            build_launch_history_repository_from_env(
                {
                    "LAUNCH_HISTORY_BACKEND": "firestore",
                    "FIREBASE_PROJECT_ID": "demo-atlas",
                    "FIREBASE_SERVICE_ACCOUNT_JSON": "not-json",
                }
            )

    def test_unsupported_backend_is_disabled_without_importing_sdk(self):
        with patch("importlib.import_module") as import_module:
            result = build_launch_history_repository_from_env(
                {"LAUNCH_HISTORY_BACKEND": "sqlite"}
            )

        self.assertFalse(result.enabled)
        self.assertIn("unsupported", result.reason)
        import_module.assert_not_called()

    def test_firestore_backend_requires_project_id(self):
        with self.assertRaisesRegex(LaunchHistoryConfigurationError, "PROJECT_ID"):
            build_launch_history_repository_from_env(
                {"LAUNCH_HISTORY_BACKEND": "firestore"}
            )

    def test_missing_sdk_is_controlled_configuration_error(self):
        with patch(
            "importlib.import_module",
            side_effect=ImportError("missing firebase"),
        ):
            with self.assertRaisesRegex(LaunchHistoryConfigurationError, "firebase-admin"):
                build_launch_history_repository_from_env(
                    {
                        "LAUNCH_HISTORY_BACKEND": "firestore",
                        "FIREBASE_PROJECT_ID": "demo-atlas",
                    }
                )

    def test_admin_initialize_failure_is_controlled_configuration_error(self):
        self._install_fake_firebase_modules(
            initialize_error=RuntimeError("bad credentials")
        )

        with self.assertRaisesRegex(
            LaunchHistoryConfigurationError,
            "could not initialize Firestore launch history",
        ):
            build_launch_history_repository_from_env(
                {
                    "LAUNCH_HISTORY_BACKEND": "firestore",
                    "FIREBASE_PROJECT_ID": "demo-atlas",
                }
            )

    def test_firestore_client_failure_is_controlled_configuration_error(self):
        self._install_fake_firebase_modules(client_error=RuntimeError("client failed"))

        with self.assertRaisesRegex(
            LaunchHistoryConfigurationError,
            "could not initialize Firestore launch history",
        ):
            build_launch_history_repository_from_env(
                {
                    "LAUNCH_HISTORY_BACKEND": "firestore",
                    "FIREBASE_PROJECT_ID": "demo-atlas",
                }
            )

    def test_configure_leaves_app_unset_when_disabled(self):
        app = FastAPI()
        app.state.launch_history_repository = object()

        result = configure_launch_history_repository(app, {})

        self.assertFalse(result.enabled)
        self.assertFalse(hasattr(app.state, "launch_history_repository"))

    def test_configure_fails_closed_on_bad_config(self):
        app = FastAPI()

        result = configure_launch_history_repository(
            app,
            {"LAUNCH_HISTORY_BACKEND": "firestore"},
        )

        self.assertFalse(result.enabled)
        self.assertFalse(hasattr(app.state, "launch_history_repository"))
        self.assertIn("PROJECT_ID", result.reason)

    def test_configure_fails_closed_on_sdk_runtime_error(self):
        self._install_fake_firebase_modules(client_error=RuntimeError("client failed"))
        app = FastAPI()

        result = configure_launch_history_repository(
            app,
            {
                "LAUNCH_HISTORY_BACKEND": "firestore",
                "FIREBASE_PROJECT_ID": "demo-atlas",
            },
        )

        self.assertFalse(result.enabled)
        self.assertFalse(hasattr(app.state, "launch_history_repository"))
        self.assertIn("could not initialize Firestore", result.reason)

    def test_configure_attaches_repository_with_fake_sdk(self):
        self._install_fake_firebase_modules()
        app = FastAPI()

        result = configure_launch_history_repository(
            app,
            {
                "LAUNCH_HISTORY_BACKEND": "firestore",
                "GOOGLE_CLOUD_PROJECT": "demo-atlas",
                "FIRESTORE_EMULATOR_HOST": "127.0.0.1:8080",
            },
        )

        self.assertTrue(result.enabled)
        self.assertIs(app.state.launch_history_repository, result.repository)
        self.assertIsInstance(result.repository, FirestoreLaunchRepository)

    def test_runtime_module_has_no_hard_firebase_sdk_import(self):
        tree = ast.parse(Path("persistence/launch_history_runtime.py").read_text())
        imported_modules = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported_modules.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported_modules.add(node.module)

        self.assertNotIn("firebase_admin", imported_modules)
        self.assertNotIn("firebase_admin.firestore", imported_modules)

    def test_app_import_does_not_require_firebase_sdk(self):
        for module_name in [
            "firebase_admin",
            "firebase_admin.firestore",
            "app_simple",
        ]:
            sys.modules.pop(module_name, None)

        real_import_module = importlib.import_module

        def fake_import_module(name, package=None):
            if name.startswith("firebase_admin"):
                raise ImportError("firebase should not be imported by app import")
            return real_import_module(name, package)

        with patch.dict("os.environ", {"LAUNCH_HISTORY_BACKEND": ""}, clear=False):
            with patch("importlib.import_module", side_effect=fake_import_module):
                module = importlib.import_module("app_simple")

        self.assertTrue(hasattr(module, "app"))

    def _install_fake_firebase_modules(
        self,
        *,
        initialize_error=None,
        client_error=None,
        include_credentials=False,
        certificate_error=None,
    ):
        firebase_admin = FakeFirebaseAdminModule(initialize_error=initialize_error)
        firestore_module = FakeFirestoreModule(client_error=client_error)
        package = types.ModuleType("firebase_admin")
        package.__path__ = []
        sys.modules["firebase_admin"] = firebase_admin
        sys.modules["firebase_admin.firestore"] = firestore_module
        if include_credentials:
            credentials_module = FakeCredentialsModule(certificate_error=certificate_error)
            sys.modules["firebase_admin.credentials"] = credentials_module
            return firebase_admin, firestore_module, credentials_module
        sys.modules.pop("firebase_admin.credentials", None)
        return firebase_admin, firestore_module


if __name__ == "__main__":
    unittest.main(verbosity=2)
