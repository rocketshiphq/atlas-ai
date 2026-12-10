"""Regression tests for Phase 3 launch-blocker fixes (frontend XSS).

Drive file/folder names, paths, and server error strings are attacker-
influenceable and were interpolated into innerHTML unescaped. These tests
assert every such sink is wrapped in an escape helper, so a future edit that
reintroduces a raw sink fails CI.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GOOGLE_DRIVE_JS = ROOT / "static" / "google-drive.js"
APP_JS = ROOT / "static" / "app.js"
PREVIEW_MODAL_JS = ROOT / "static" / "preview-modal.js"
UI_COMPONENTS_JS = ROOT / "static" / "ui-components.js"
UPLOAD_HISTORY_JS = ROOT / "static" / "upload-history.js"


class GoogleDriveXssTest(unittest.TestCase):
    def setUp(self):
        self.src = GOOGLE_DRIVE_JS.read_text()

    def test_escape_helpers_defined_locally(self):
        # Self-contained helpers — must not depend on another script's load order.
        self.assertIn("function driveEscapeHtml(", self.src)
        self.assertIn("function driveEscapeAttrJs(", self.src)

    def test_text_sinks_use_html_escape(self):
        # innerHTML text/attribute sinks must go through driveEscapeHtml.
        for escaped in ("driveEscapeHtml(item.name)", "driveEscapeHtml(item.path)",
                        "driveEscapeHtml(data.error)", "driveEscapeHtml(currentFolderName)",
                        "driveEscapeHtml(query)"):
            self.assertIn(escaped, self.src)

    def test_onclick_args_use_combined_escape(self):
        # Inline onclick handlers pass Drive strings into a JS-in-HTML-attribute
        # context and must use the combined escaper.
        for escaped in ("driveEscapeAttrJs(item.name)", "driveEscapeAttrJs(fullPath)",
                        "driveEscapeAttrJs(item.thumbnailLink)"):
            self.assertIn(escaped, self.src)

    def test_no_fragile_single_quote_only_escape_in_handlers(self):
        # The old `.replace(/'/g, "\\'")` pattern (single-quote only) must survive
        # ONLY inside the driveEscapeAttrJs helper itself, nowhere in a handler.
        # Count: exactly one occurrence (the helper's own line).
        self.assertEqual(
            self.src.count('.replace(/\'/g, "\\\\\'")'), 1,
            "a raw single-quote-only escape remains in an onclick handler",
        )

    def test_no_unescaped_name_in_p_tag(self):
        # The specific reviewer-flagged text sink must not regress.
        self.assertNotIn(
            '<p class="font-medium text-gray-800 truncate">${item.name}</p>', self.src
        )

    def test_breadcrumb_folder_name_escaped(self):
        # updateBreadcrumb renders Drive folder names (folderPath[].name) into
        # innerHTML on every navigation — must be escaped.
        self.assertNotIn('navigateToFolder(${i})">${f.name}</span>', self.src)
        self.assertIn("driveEscapeHtml(f.name)", self.src)

    def test_recent_folder_names_and_ids_use_dom_safe_sinks(self):
        src = APP_JS.read_text()
        render_recent = src.split("function renderRecentFolders()", 1)[1].split(
            "function jumpToRecentFolder", 1
        )[0]

        self.assertNotIn("innerHTML", render_recent)
        self.assertNotIn("onclick=", render_recent)
        self.assertIn("name.textContent = String(folder.name ?? '')", render_recent)
        self.assertIn("row.title = String(folder.name ?? '')", render_recent)
        self.assertIn("row.addEventListener('click'", render_recent)


class PreviewModalXssTest(unittest.TestCase):
    def setUp(self):
        self.src = PREVIEW_MODAL_JS.read_text()

    def test_escape_helper_defined_locally(self):
        self.assertIn("function previewEscapeHtml(", self.src)

    def test_thumbnail_and_name_escaped_in_media_html(self):
        # Raw item.thumbnailUrl / item.name must not sit directly in a src/alt attr.
        self.assertNotIn('src="${item.thumbnailUrl}"', self.src)
        self.assertNotIn('alt="${item.name}"', self.src)
        self.assertIn("previewEscapeHtml(item.thumbnailUrl)", self.src)
        self.assertIn("previewEscapeHtml(item.name)", self.src)

    def test_filename_still_uses_textcontent(self):
        # textContent is inherently safe; keep it (no regression to innerHTML).
        self.assertIn("filename.textContent = item.name", self.src)


class CommercialFrontendXssTest(unittest.TestCase):
    def test_toast_message_is_assigned_as_text(self):
        src = UI_COMPONENTS_JS.read_text()
        self.assertIn("content.textContent = String(message ?? '')", src)
        self.assertNotIn('<div class="toast-content">${message}</div>', src)

    def test_search_select_escapes_meta_labels_and_values(self):
        src = UI_COMPONENTS_JS.read_text()
        for expression in (
            "uiEscapeHtml(opt.value)",
            "uiEscapeHtml(opt.label)",
            "uiEscapeHtml(opt.status)",
            "uiEscapeHtml(opt.subtitle)",
        ):
            self.assertIn(expression, src)

    def test_upload_history_untrusted_names_are_escaped(self):
        src = UPLOAD_HISTORY_JS.read_text()
        self.assertIn("function uploadHistoryEscapeHtml(", src)
        self.assertIn("uploadHistoryEscapeHtml(session.accountName)", src)
        self.assertIn("uploadHistoryEscapeHtml(session.adSetName)", src)


if __name__ == "__main__":
    unittest.main()
