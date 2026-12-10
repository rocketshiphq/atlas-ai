"""Behavioral HTML safety checks for the real static/queue.js renderer."""
import json
import subprocess
import unittest
from html.parser import HTMLParser
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
QUEUE_JS = ROOT / "static" / "queue.js"
NODE_HARNESS = r"""
const fs = require('fs');
const vm = require('vm');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const elements = {
  'queue-items': { innerHTML: '', classList: { add() {}, remove() {} } },
  'results-empty-state': { classList: { add() {}, remove() {} } },
};
const context = {
  window: { addEventListener() {} },
  document: { getElementById(id) { return elements[id]; } },
  uploadQueue: input.items,
  activeQueueTab: input.tab,
  queueSelectedIndices: new Set(),
  console,
};
vm.createContext(context);
vm.runInContext(fs.readFileSync(input.source, 'utf8'), context, { filename: 'queue.js' });
vm.runInContext('renderQueueItems()', context);
process.stdout.write(elements['queue-items'].innerHTML);
"""


class RenderedHtml(HTMLParser):
    def __init__(self, markup):
        super().__init__(convert_charrefs=True)
        self.elements = []
        self.text = []
        self.feed(markup)

    def handle_starttag(self, tag, attrs):
        self.elements.append((tag, dict(attrs)))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_data(self, data):
        self.text.append(data)


def render(items, tab):
    completed = subprocess.run(
        ["node", "-e", NODE_HARNESS],
        input=json.dumps({"source": str(QUEUE_JS), "items": items, "tab": tab}),
        text=True,
        capture_output=True,
        check=True,
    )
    return RenderedHtml(completed.stdout)


def attrs_for(parsed, tag):
    return [attrs for found_tag, attrs in parsed.elements if found_tag == tag]


class QueueHtmlRenderingTests(unittest.TestCase):
    def assert_no_injected_markup(self, parsed):
        for tag, attrs in parsed.elements:
            self.assertNotIn(tag, {"i", "script", "iframe", "object"})
            self.assertFalse(any(
                name.lower().startswith("on") and name.lower() not in {"onclick", "onchange"}
                for name in attrs
            ))
            self.assertNotIn("data-injected", attrs)

    def test_queued_image_keeps_name_path_thumbnail_and_type_as_values(self):
        name = 'Náme "quoted" & <marker>'
        full_path = 'Drive & Shared/<folder>/' + name
        thumbnail = 'https://synthetic.invalid/thumb.png" data-injected="thumb-marker'
        item = {
            "name": name,
            "fullPath": full_path,
            "thumbnailUrl": thumbnail,
            "type": 'image "kind" & <marker>',
            "source": "google_drive",
            "status": "queued",
        }

        parsed = render([item], "queue")

        self.assert_no_injected_markup(parsed)
        self.assertIn(name, "".join(parsed.text))
        self.assertIn('Drive & Shared/<folder>', "".join(parsed.text))
        self.assertIn(item["type"], "".join(parsed.text))
        self.assertEqual(attrs_for(parsed, "img"), [{
            "src": thumbnail,
            "class": "w-16 h-16 object-cover rounded-md shadow-sm",
            "alt": name,
        }])
        item_titles = [attrs["title"] for tag, attrs in parsed.elements if tag == "p" and "title" in attrs]
        self.assertEqual(item_titles, [full_path, full_path])

    def test_results_video_keeps_unicode_quotes_and_status_values(self):
        name = 'Résumé “quoted” & notes'
        thumbnail = 'https://synthetic.invalid/clip.mp4" onerror="video-marker'
        item = {
            "name": name,
            "fullPath": "Archive/" + name,
            "thumbnailUrl": thumbnail,
            "type": 'video "type" & <marker>',
            "source": "local",
            "status": "success",
        }

        parsed = render([item], "results")

        self.assert_no_injected_markup(parsed)
        self.assertIn(name, "".join(parsed.text))
        self.assertIn(item["type"], "".join(parsed.text))
        self.assertEqual(attrs_for(parsed, "video"), [{
            "src": thumbnail,
            "class": "w-16 h-16 object-cover rounded-md shadow-sm",
        }])
        titles = [attrs["title"] for _, attrs in parsed.elements if "title" in attrs]
        self.assertIn(item["fullPath"], titles)
        self.assertIn("Uploaded", "".join(parsed.text))


    def test_failed_result_keeps_error_title_as_one_attribute(self):
        error = 'Provider said "missing" & <marker>\" onerror=\"error-marker'
        item = {"name": "normal_file.mp4", "type": "video", "status": "failed", "error": error}
        parsed = render([item], "results")
        self.assert_no_injected_markup(parsed)
        titles = [attrs["title"] for _, attrs in parsed.elements if "title" in attrs]
        self.assertEqual(titles.count(error), 2)
        self.assertIn(error, "".join(parsed.text))
        self.assertIn("normal_file.mp4", "".join(parsed.text))


if __name__ == "__main__":
    unittest.main()
