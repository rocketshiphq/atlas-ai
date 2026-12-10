"""Regression tests for Phase 9 (#5): the upload UI surfaces partial failures.

Static assertions over static/upload-handler.js (matching the existing frontend
test style) plus a node --check syntax gate, so a future edit that drops the
error-surfacing logic fails CI.
"""
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UPLOAD_HANDLER_JS = ROOT / "static" / "upload-handler.js"


class PartialFailureReportingTest(unittest.TestCase):
    def setUp(self):
        self.src = UPLOAD_HANDLER_JS.read_text()

    def test_batch_success_path_reads_data_errors(self):
        # The dynamic/batch success branch must inspect data.errors, not ignore it.
        self.assertIn("data.errors", self.src)
        self.assertIn("failed to upload", self.src)

    def test_batch_marks_matching_items_failed(self):
        # Items whose filename appears in an error are flipped from success to failed.
        self.assertIn("item.status = 'failed'", self.src)
        self.assertIn("errorMentionsFile", self.src)

    def test_filename_match_is_whole_token_not_substring(self):
        # Guards the substring false-positive fix: 'ad.mp4' must not match
        # an error about 'my_ad.mp4'. Matching is on the quoted or prefixed form.
        self.assertNotIn("e.includes(item.name)", self.src)
        self.assertIn("err.includes(`'${name}'`)", self.src)
        self.assertIn("err.startsWith(`${name}:`)", self.src)

    def test_single_upload_no_ad_is_not_reported_success(self):
        # success:true with no ad_id must become 'skipped', not 'success'.
        self.assertIn("data.success && data.ad_id", self.src)
        self.assertIn("item.status = 'skipped'", self.src)

    def test_upload_handler_parses(self):
        result = subprocess.run(
            ["node", "--check", str(UPLOAD_HANDLER_JS)],
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
