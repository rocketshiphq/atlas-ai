"""Regression tests for Phase 11 launch-blocker fixes (memory + ops).

- #21 the in-memory jobs dict is bounded by TTL eviction (no unbounded growth).
- #29 /healthz and /readyz probes.
"""
import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import app_simple


class JobsEvictionTest(unittest.TestCase):
    def setUp(self):
        self._saved = dict(app_simple.jobs)
        app_simple.jobs.clear()
        app_simple._launch_history_recorded_job_ids.clear()

    def tearDown(self):
        app_simple.jobs.clear()
        app_simple.jobs.update(self._saved)
        app_simple._launch_history_recorded_job_ids.clear()

    def test_stale_jobs_evicted(self):
        now = 1_000_000.0
        ttl = app_simple._JOBS_TTL_SECONDS
        # One fresh job, one older than the TTL.
        app_simple.jobs["fresh"] = {"id": "fresh", "created_at": now - 10}
        app_simple.jobs["stale"] = {"id": "stale", "created_at": now - ttl - 10}
        app_simple._launch_history_recorded_job_ids.update({"fresh", "stale"})

        evicted = app_simple._evict_stale_jobs(now=now)

        self.assertEqual(evicted, 1)
        self.assertIn("fresh", app_simple.jobs)
        self.assertNotIn("stale", app_simple.jobs)
        # Recorded-id set is pruned for the evicted job, kept for the live one.
        self.assertIn("fresh", app_simple._launch_history_recorded_job_ids)
        self.assertNotIn("stale", app_simple._launch_history_recorded_job_ids)

    def test_job_without_created_at_is_not_evicted(self):
        # Defensive: a job missing created_at (legacy) is treated as just-created.
        app_simple.jobs["legacy"] = {"id": "legacy"}
        app_simple._evict_stale_jobs(now=2_000_000.0)
        self.assertIn("legacy", app_simple.jobs)

    def test_ttl_boundary_and_clock_skew(self):
        now = 1_000_000.0
        ttl = app_simple._JOBS_TTL_SECONDS
        # Exactly at the TTL boundary: strict '>' means age==TTL is kept.
        app_simple.jobs["edge"] = {"id": "edge", "created_at": now - ttl}
        # Future-dated created_at (clock skew): negative age, must be kept.
        app_simple.jobs["future"] = {"id": "future", "created_at": now + 3600}
        app_simple._evict_stale_jobs(now=now)
        self.assertIn("edge", app_simple.jobs)
        self.assertIn("future", app_simple.jobs)


class IntEnvTest(unittest.TestCase):
    def test_default_when_unset(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SOME_UNSET_VAR", None)
            self.assertEqual(app_simple._int_env("SOME_UNSET_VAR", 7), 7)

    def test_default_on_malformed_value(self):
        with patch.dict(os.environ, {"BAD_INT_VAR": "not-a-number"}, clear=False):
            self.assertEqual(app_simple._int_env("BAD_INT_VAR", 42), 42)

    def test_reads_valid_value(self):
        with patch.dict(os.environ, {"GOOD_INT_VAR": "13"}, clear=False):
            self.assertEqual(app_simple._int_env("GOOD_INT_VAR", 1), 13)


class HealthProbeTest(unittest.TestCase):
    def test_healthz_ok(self):
        resp = TestClient(app_simple.app).get("/healthz")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"status": "ok"})

    def test_readyz_ok_without_backend(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("LAUNCH_HISTORY_BACKEND", None)
            resp = TestClient(app_simple.app).get("/readyz")
        self.assertEqual(resp.status_code, 200)

    def test_readyz_503_when_backend_requested_but_unconfigured(self):
        saved = getattr(app_simple.app.state, "launch_history_repository", None)
        app_simple.app.state.launch_history_repository = None
        try:
            with patch.dict(os.environ, {"LAUNCH_HISTORY_BACKEND": "firestore"}, clear=False):
                resp = TestClient(app_simple.app).get("/readyz")
            self.assertEqual(resp.status_code, 503)
        finally:
            app_simple.app.state.launch_history_repository = saved


    def test_production_checkout_kill_switch_keeps_recovery_revision_ready(self):
        with patch.dict(
            os.environ,
            {
                "ENVIRONMENT": "production",
                "COMMERCIAL_CHECKOUT_ENABLED": "false",
            },
            clear=False,
        ):
            os.environ.pop("LAUNCH_HISTORY_BACKEND", None)
            response = TestClient(app_simple.app).get("/readyz")

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["commercial_checkout"])


if __name__ == "__main__":
    unittest.main()
