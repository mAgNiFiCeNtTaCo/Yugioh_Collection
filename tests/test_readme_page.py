"""The GitHub page's top block (brief H5): the installer and the zip ship README.md without it, its pictures are
there and small, its links go to headings that exist, and its pictures load nothing from elsewhere.

Run:  .venv\\Scripts\\python.exe -m unittest tests.test_readme_page
No network, no ports, temp folders only.
"""
from __future__ import annotations

import re
import shutil
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import build_installer  # noqa: E402

README = (ROOT / "README.md").read_text(encoding="utf-8")
BLOCK = re.search(r"<!-- github-only.*?<!-- /github-only -->", README, re.S)


def github_anchor(heading):
    """The id GitHub gives a heading: lower case, punctuation dropped, spaces to dashes."""
    return re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")


class ReadmeForTheApp(unittest.TestCase):
    def test_the_block_is_at_the_very_top(self):
        self.assertIsNotNone(BLOCK)
        self.assertTrue(README.startswith("<!-- github-only"))

    def test_the_shipped_readme_has_no_github_block(self):
        out = build_installer.readme_for_app(README)
        self.assertTrue(out.startswith("# Yu-Gi-Oh! Collection\n"))
        for gone in ("github-only", "docs/readme/", "img.shields.io", "<table>"):
            self.assertNotIn(gone, out)
        self.assertIn("## What it cannot do", out)                    # the body is all still there
        self.assertEqual(out, build_installer.readme_for_app(README.replace("\n", "\r\n")))   # Windows line ends too

    def test_a_readme_without_the_block_is_left_alone(self):
        plain = "# Title\n\nText with <!-- a comment --> in it.\n"
        self.assertEqual(build_installer.readme_for_app(plain), plain)

    def test_copying_the_app_files_strips_it_and_copies_the_rest_as_they_are(self):
        tmp = Path(tempfile.mkdtemp(prefix="ygocol-readme-"))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        build_installer.copy_app_file(str(ROOT / "README.md"), str(tmp / "README.md"), "README.md")
        build_installer.copy_app_file(str(ROOT / "HOW_TO_USE.md"), str(tmp / "HOW_TO_USE.md"), "HOW_TO_USE.md")
        self.assertNotIn("github-only", (tmp / "README.md").read_text(encoding="utf-8"))
        self.assertEqual((tmp / "HOW_TO_USE.md").read_bytes(), (ROOT / "HOW_TO_USE.md").read_bytes())

    def test_the_readme_pictures_are_not_shipped(self):
        self.assertFalse([rel for _, rel in build_installer.app_files() if rel.startswith("docs/readme")])


class TheBlock(unittest.TestCase):
    def test_every_picture_is_there_small_and_described(self):
        imgs = re.findall(r"<img\b[^>]*>", BLOCK.group(0))
        local = 0
        for tag in imgs:
            src = re.search(r'src="([^"]+)"', tag).group(1)
            alt = re.search(r'alt="([^"]*)"', tag).group(1)
            self.assertTrue(alt.strip(), tag)
            if src.startswith("https://"):
                self.assertTrue(src.startswith("https://img.shields.io/"), src)   # badges only
                continue
            local += 1
            self.assertGreaterEqual(len(alt.split()), 8, "alt text should be a real sentence: " + alt)
            path = ROOT / src
            self.assertTrue(path.is_file(), src)
            self.assertLess(path.stat().st_size, 300 * 1024, src)
        self.assertGreaterEqual(local, 10)

    def test_the_svg_pictures_load_nothing_from_elsewhere(self):
        for name in ("banner.svg", "how-it-works.svg"):
            text = (ROOT / "docs" / "readme" / name).read_text(encoding="utf-8")
            ET.fromstring(text)                                           # well-formed
            self.assertNotRegex(text, r"(?i)(https?:)?//(?!www\.w3\.org/)", name)
            self.assertNotIn("<image", text)                              # no pictures inside, no card art
            self.assertNotIn("<script", text)

    def test_the_link_row_goes_to_headings_that_exist(self):
        anchors = {github_anchor(h) for h in re.findall(r"^#{1,4} (.+)$", README, re.M)}
        links = re.findall(r'href="#([^"]+)"', BLOCK.group(0))
        self.assertEqual(len(links), 5)
        for link in links:
            self.assertIn(link, anchors)


if __name__ == "__main__":
    unittest.main()
