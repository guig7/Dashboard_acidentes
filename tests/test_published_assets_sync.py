import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class PublishedAssetsSyncTests(unittest.TestCase):
    def test_javascript_and_css_sources_match_published_assets(self):
        for source, published in (
            (ROOT / "static" / "script.js", ROOT / "public" / "static" / "script.js"),
            (ROOT / "static" / "style.css", ROOT / "public" / "static" / "style.css"),
        ):
            with self.subTest(asset=source.name):
                self.assertEqual(source.read_bytes(), published.read_bytes())

    def test_template_matches_published_html_except_static_url_syntax(self):
        template = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
        published = (ROOT / "public" / "index.html").read_text(encoding="utf-8")
        template = re.sub(
            r"\{\{\s*url_for\('static',\s*filename='([^']+)'\)\s*\}\}",
            r"/static/\1",
            template,
        )
        self.assertEqual(template, published)


if __name__ == "__main__":
    unittest.main()
