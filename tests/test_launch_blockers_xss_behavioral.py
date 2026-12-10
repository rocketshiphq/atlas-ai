"""Behavioral tests for the XSS escapers (Phase 3 + self-review).

The other XSS test asserts the escapers are *called*; this one extracts the real
escaper function bodies from the JS source and executes them in node against
attack payloads, asserting the output cannot break out of its context. A
defective escaper body fails here even if it is still called everywhere.
"""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GOOGLE_DRIVE_JS = ROOT / "static" / "google-drive.js"
PREVIEW_MODAL_JS = ROOT / "static" / "preview-modal.js"


def _extract_function(src: str, name: str) -> str:
    """Extract `function name(...) { ... }` by brace-matching from the source."""
    start = src.index(f"function {name}(")
    i = src.index("{", start)
    depth = 0
    for j in range(i, len(src)):
        if src[j] == "{":
            depth += 1
        elif src[j] == "}":
            depth -= 1
            if depth == 0:
                return src[start:j + 1]
    raise AssertionError(f"unbalanced braces extracting {name}")


def _run_escaper(fn_source: str, fn_name: str, payload: str) -> str:
    node_script = (
        fn_source
        + f"\nprocess.stdout.write({fn_name}(process.argv[1]));\n"
    )
    result = subprocess.run(
        ["node", "-e", node_script, "--", payload],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise AssertionError(f"node failed: {result.stderr}")
    return result.stdout


@unittest.skipUnless(shutil.which("node"), "node not available")
class XssEscaperBehaviorTest(unittest.TestCase):
    PAYLOADS = [
        "<img src=x onerror=alert(1)>",
        '"><script>alert(1)</script>',
        "');alert(document.cookie);//",
        "a\\'; alert(1); //",
        "normal_file.mp4",
    ]

    def setUp(self):
        self.gd = GOOGLE_DRIVE_JS.read_text()
        self.pm = PREVIEW_MODAL_JS.read_text()

    def test_driveEscapeHtml_neutralizes_html(self):
        fn = _extract_function(self.gd, "driveEscapeHtml")
        for p in self.PAYLOADS:
            out = _run_escaper(fn, "driveEscapeHtml", p)
            # No raw angle brackets or quotes survive -> cannot open a tag/attr.
            self.assertNotIn("<", out, f"'<' survived for {p!r}")
            self.assertNotIn(">", out, f"'>' survived for {p!r}")
            self.assertNotIn('"', out, f'unescaped quote survived for {p!r}')

    def test_driveEscapeAttrJs_prevents_attr_and_js_breakout(self):
        fn = _extract_function(self.gd, "driveEscapeAttrJs")
        for p in self.PAYLOADS:
            out = _run_escaper(fn, "driveEscapeAttrJs", p)
            # Sits in a JS single-quoted string inside a double-quoted attribute:
            # no bare double-quote (would end the attribute), no bare `<`/`>`
            # (would open a tag), and every single-quote is backslash-escaped
            # (would otherwise end the JS string).
            self.assertNotIn('"', out, f'attribute breakout via " for {p!r}')
            self.assertNotIn("<", out, f'tag open via < for {p!r}')
            self.assertNotIn(">", out, f'tag open via > for {p!r}')
            self.assertNotIn("'", out.replace("\\'", ""),
                             f'unescaped single-quote (JS breakout) for {p!r}')

    def test_previewEscapeHtml_neutralizes_html(self):
        fn = _extract_function(self.pm, "previewEscapeHtml")
        for p in self.PAYLOADS:
            out = _run_escaper(fn, "previewEscapeHtml", p)
            self.assertNotIn("<", out)
            self.assertNotIn(">", out)
            self.assertNotIn('"', out)

    def test_normal_filename_is_readable(self):
        # Escaping must be a no-op for ordinary names (no over-escaping breakage).
        fn = _extract_function(self.gd, "driveEscapeHtml")
        self.assertEqual(_run_escaper(fn, "driveEscapeHtml", "normal_file.mp4"),
                         "normal_file.mp4")


if __name__ == "__main__":
    unittest.main()
