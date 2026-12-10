import subprocess
import textwrap
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import app_simple


ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "templates" / "index.html"
QUEUE_JS = ROOT / "static" / "queue.js"
LAUNCH_HISTORY_JS = ROOT / "static" / "launch-history-ui.js"


class LaunchHistoryFrontendTest(unittest.TestCase):
    def test_authenticated_launches_route_serves_app_shell(self):
        route_paths = {route.path for route in app_simple.app.routes}
        self.assertIn("/launches", route_paths)

        with patch.object(app_simple, "get_session_data", return_value="access-token"):
            response = TestClient(app_simple.app).get("/launches")

        self.assertEqual(response.status_code, 200)
        self.assertIn('id="launch-history-view"', response.text)
        self.assertIn('/static/launch-history-ui.js', response.text)

    def test_template_has_visible_nav_view_and_script(self):
        html = TEMPLATE.read_text()

        self.assertIn('id="launch-history-nav-btn"', html)
        self.assertIn("Launch History", html)
        self.assertIn("navigateTo('/launches')", html)
        self.assertIn('id="launch-history-view"', html)
        self.assertIn('id="launch-history-list"', html)
        self.assertIn('id="launch-history-detail"', html)
        self.assertIn('id="launch-history-export-link"', html)
        self.assertIn('id="launch-history-title"', html)
        self.assertIn('aria-live="polite"', html)
        self.assertIn('aria-busy="false"', html)
        self.assertIn('Back to launch history', html)

        scripts = [
            line.strip()
            for line in html.splitlines()
            if line.strip().startswith('<script src="/static/')
        ]
        self.assertTrue(any("/static/launch-history-ui.js" in line for line in scripts))
        self.assertLess(
            next(i for i, line in enumerate(scripts) if "/static/queue.js" in line),
            next(i for i, line in enumerate(scripts) if "/static/launch-history-ui.js" in line),
        )
        self.assertLess(
            next(i for i, line in enumerate(scripts) if "/static/launch-history-ui.js" in line),
            next(i for i, line in enumerate(scripts) if "/static/app.js" in line),
        )

    def test_client_router_supports_launches_without_filter_files(self):
        queue_js = QUEUE_JS.read_text()

        self.assertIn("case '/launches':", queue_js)
        self.assertIn("showLaunchHistoryView(false)", queue_js)
        self.assertIn("launch-history-view", queue_js)
        self.assertIn("setLaunchHistoryNavActive(false)", queue_js)

        touched_static_files = {
            path.name
            for path in (ROOT / "static").glob("*.js")
            if path.name in {"launch-history-ui.js", "queue.js"}
        }
        self.assertEqual(touched_static_files, {"launch-history-ui.js", "queue.js"})

    def test_launch_history_ui_is_read_only_and_handles_required_states(self):
        js = LAUNCH_HISTORY_JS.read_text()

        self.assertIn("fetch(`/api/launches?limit=${LAUNCH_HISTORY_LIMIT}`)", js)
        self.assertIn("limit=${LAUNCH_HISTORY_LIMIT}", js)
        self.assertIn("const LAUNCH_HISTORY_LIMIT = 30", js)
        self.assertIn("/api/launches/${encodeURIComponent(launchId)}/items", js)
        self.assertIn("/api/launches/${encodeURIComponent(launchId)}/export.csv", js)

        for forbidden in ["method: 'POST'", 'method: "POST"', "method: 'PUT'", "method: 'PATCH'", "method: 'DELETE'"]:
            self.assertNotIn(forbidden, js)

        for required_copy in [
            "No launches recorded yet",
            "Launch history storage is not configured yet.",
            "Launch not found. The list may be out of date.",
            "Unknown account",
            "Not recorded",
            "unknown",
            "Retry",
            "Meta IDs recorded",
            "Needs review",
            "Needs manual review",
            "Retry safety",
            "View details",
            "Recorded Meta IDs are available below and in CSV export.",
            "Ad ID",
            "Creative ID",
            "Post ID",
            "Preview ID",
            "setLaunchHistoryLayout",
            "aria-current",
        ]:
            self.assertIn(required_copy, js)

        self.assertNotIn("preview_url", js)
        for forbidden in ["Copy", "Duplicate", "Relaunch", "validated by Meta", "Social proof"]:
            self.assertNotIn(forbidden, js)

    def test_launch_history_javascript_syntax_and_helpers(self):
        syntax = subprocess.run(
            ["node", "--check", str(LAUNCH_HISTORY_JS)],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(syntax.returncode, 0, syntax.stderr)

        helper_script = textwrap.dedent(
            """
            const ui = require('./static/launch-history-ui.js');
            const counts = ui.normalizeLaunchCounts({ total: '3', succeeded: 2, failed: null, skipped: -1 });
            if (JSON.stringify(counts) !== JSON.stringify({ total: 3, succeeded: 2, failed: 0, skipped: 0 })) {
              throw new Error('counts fallback failed');
            }
            if (ui.identityLabel({ id: 'act_1' }, 'Unknown account') !== 'act_1') {
              throw new Error('identity fallback failed');
            }
            if (ui.identityLabel({}, 'Unknown account') !== 'Unknown account') {
              throw new Error('identity unknown fallback failed');
            }
            if (ui.formatModeLabel('partial_success') !== 'Partial Success') {
              throw new Error('mode label failed');
            }
            if (ui.statusText(null) !== 'unknown') {
              throw new Error('status fallback failed');
            }
            if (ui.formatLaunchStatusLabel('partial_success') !== 'Partial success') {
              throw new Error('status label failed');
            }
            const ids = ui.getLaunchItemResultIds({
              meta_ad_id: 'ad_1',
              result: {
                ad_id: 'ad_1',
                creative_id: 'creative_1',
                post_id: 'post_1',
                preview_id: 'preview_1',
                preview_url: 'https://example.com/preview'
              }
            });
            const idLabels = ids.map(item => item.label).join('|');
            const idValues = ids.map(item => item.value).join('|');
            if (ids.length !== 4) throw new Error('result id de-dupe failed');
            if (idLabels !== 'Ad ID|Creative ID|Post ID|Preview ID') {
              throw new Error('result id labels failed');
            }
            if (idValues.includes('https://example.com/preview')) {
              throw new Error('preview url must not become preview id');
            }
            const idCount = ui.countItemsWithResultIds([
              { result: { ad_id: 'ad_1' } },
              { result: { preview_url: 'https://example.com/preview' } },
              { result: { creative_id: 'creative_1' } }
            ]);
            if (idCount !== 2) throw new Error('result id item count failed');
            const failedRecovery = ui.getLaunchItemRecoveryModel({
              status: 'failed',
              runtime: {
                retryable: true,
                attempt_count: 2,
                last_attempt_at: '2026-05-20T10:05:00Z',
                next_retry_at: '2026-05-20T10:20:00Z',
                error: { message: 'Video timed out', code: 2, error_subcode: 99 }
              },
              planned: { source: { filename: 'bad.mp4', source_type: 'google_drive' } },
              idempotency_key: 'launch_1:1'
            });
            if (!failedRecovery.needsAttention || failedRecovery.headline !== 'Needs manual review') {
              throw new Error('failed recovery attention failed');
            }
            if (!failedRecovery.reason.includes('Video timed out') || !failedRecovery.reason.includes('Meta error 2/99')) {
              throw new Error('failed recovery reason failed');
            }
            if (!failedRecovery.retrySignal.includes('recorded as retryable')) {
              throw new Error('retryable recovery signal failed');
            }
            const missingIdRecovery = ui.getLaunchItemRecoveryModel({
              status: 'succeeded',
              runtime: { retryable: false },
              result: {}
            });
            if (!missingIdRecovery.needsAttention || !missingIdRecovery.reason.includes('no Meta IDs')) {
              throw new Error('missing id recovery failed');
            }
            const succeededRecovery = ui.getLaunchItemRecoveryModel({
              status: 'succeeded',
              runtime: { retryable: false },
              result: { ad_id: 'ad_2' }
            });
            if (succeededRecovery.needsAttention || succeededRecovery.headline !== 'Created') {
              throw new Error('created recovery failed');
            }
            const recoverySummary = ui.getLaunchRecoverySummary([
              { status: 'succeeded', result: { ad_id: 'ad_2' } },
              { status: 'failed', runtime: { error: { message: 'bad' } } },
              { status: 'skipped' }
            ]);
            if (JSON.stringify(recoverySummary) !== JSON.stringify({
              total: 3,
              needsAttention: 2,
              succeeded: 1,
              failed: 1,
              skipped: 1,
              withResultIds: 1
            })) {
              throw new Error('recovery summary failed');
            }
            if (ui.escapeHtml('<x>') !== '&lt;x&gt;') {
              throw new Error('escape failed');
            }
            """
        )
        helpers = subprocess.run(
            ["node", "-e", helper_script],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(helpers.returncode, 0, helpers.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
