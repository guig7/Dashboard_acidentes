import re
import unittest
from html.parser import HTMLParser
from pathlib import Path

PUBLIC = Path(__file__).resolve().parents[1] / "public"
PAGE = (PUBLIC / "index.html").read_text(encoding="utf-8")
STYLE = (PUBLIC / "static" / "style.css").read_text(encoding="utf-8")
SCRIPT = (PUBLIC / "static" / "script.js").read_text(encoding="utf-8")


class PageParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.elements = []
        self.label_targets = set()
        self.open_labels = 0
        self.feed(PAGE)

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "label":
            self.open_labels += 1
            self.label_targets.add(attributes.get("for"))
        self.elements.append((tag, attributes, self.open_labels > 0))

    def handle_endtag(self, tag):
        if tag == "label":
            self.open_labels -= 1


def luminance(color):
    channels = [
        value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4
        for value in (channel / 255 for channel in color)
    ]
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def contrast(first, second):
    lighter, darker = sorted((luminance(first), luminance(second)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def hex_color(value):
    return [int(value[index:index + 2], 16) for index in (1, 3, 5)]


class PageAccessibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.page = PageParser()

    def select(self, condition):
        found = [item for item in self.page.elements if condition(item[0], item[1])]
        self.assertTrue(found)
        return found

    def test_every_form_field_has_a_name(self):
        for tag, attributes, inside_label in self.select(lambda tag, _: tag in {"select", "textarea", "input"}):
            with self.subTest(field=attributes.get("id")):
                self.assertTrue(
                    inside_label
                    or attributes.get("aria-label")
                    or attributes.get("id") in self.page.label_targets
                )

    def test_charts_map_and_table_headers_are_described(self):
        for tag, attributes, _ in self.select(lambda tag, attributes: tag == "canvas" or attributes.get("id") == "mapContainer"):
            with self.subTest(element=attributes["id"]):
                self.assertTrue(attributes.get("role"))
                self.assertTrue(attributes.get("aria-label"))
        for tag, attributes, _ in self.select(lambda tag, _: tag == "th"):
            self.assertEqual(attributes.get("scope"), "col")

    def test_scrollable_tables_are_reachable_by_keyboard(self):
        wrappers = self.select(
            lambda _, attributes: attributes.get("class") in {"data-table-scroll", "comparison-table-wrapper"}
        )
        self.assertEqual(len(wrappers), 3)
        for _, attributes, _ in wrappers:
            with self.subTest(region=attributes.get("aria-label")):
                self.assertEqual(attributes.get("tabindex"), "0")
                self.assertEqual(attributes.get("role"), "region")
                self.assertTrue(attributes.get("aria-label"))

    def test_muted_text_keeps_the_minimum_contrast(self):
        backgrounds = [
            hex_color(re.search(pattern, STYLE).group(1))
            for pattern in (r"--bg-main:\s*(#\w{6})", r"\.data-table th \{[^}]*background:\s*(#\w{6})")
        ]
        colors = {
            "style.css": re.search(r"--text-muted:\s*(#\w{6})", STYLE).group(1),
            "Chart.defaults": re.search(r"Chart\.defaults\.color = '(#\w{6})'", SCRIPT).group(1),
            "colors.muted": re.search(r"muted:\s*'(#\w{6})'", SCRIPT).group(1),
        }
        for origin, color in colors.items():
            for background in backgrounds:
                with self.subTest(origin=origin, background=background):
                    self.assertGreaterEqual(contrast(hex_color(color), background), 4.5)


if __name__ == "__main__":
    unittest.main()
