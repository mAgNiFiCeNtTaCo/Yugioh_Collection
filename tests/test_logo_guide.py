"""The Blue-Eyes logo made from the data folder's art (ygocol/logo.py) and the How to use page (guidepage.py,
api_guide.py). Temp data folders and a drawn stand-in picture only: no card art in the tests."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from PIL import Image  # noqa: E402

from ygocol import api_guide, guidepage, logo  # noqa: E402
from ygocol.server import ApiError, Raw  # noqa: E402


def drawn_art(data_dir):
    """A made-up picture standing in for the artwork (never real card art in tests)."""
    path = logo.art_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    im = Image.new("RGB", (620, 600), (40, 60, 120))
    for x in range(0, 620, 40):
        im.paste((200, 180, 60), (x, 280, x + 20, 320))
    im.save(path, "JPEG")
    return path


class Logo(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_made_from_the_art_in_the_data_folder(self):
        drawn_art(self.data)
        ico = logo.ensure(self.data)
        self.assertEqual(Path(ico).parent, self.data / "logo")
        self.assertTrue(Path(ico).name.startswith(logo.NAME))
        with Image.open(ico) as im:
            self.assertIn((256, 256), im.info["sizes"])
            self.assertIn((16, 16), im.info["sizes"])
        with Image.open(Path(ico).with_suffix(".png")) as im:
            self.assertEqual(im.size, (512, 512))

    def test_made_once(self):
        drawn_art(self.data)
        ico = Path(logo.ensure(self.data))
        first = ico.stat().st_mtime_ns
        self.assertEqual(Path(logo.ensure(self.data)), ico)
        self.assertEqual(ico.stat().st_mtime_ns, first)

    def test_no_art_means_no_logo(self):
        self.assertIsNone(logo.ensure(self.data))
        self.assertFalse((self.data / "logo").exists())

    def test_a_broken_picture_means_no_logo_not_a_crash(self):
        path = logo.art_path(self.data)
        path.parent.mkdir(parents=True)
        path.write_bytes(b"not a picture")
        self.assertIsNone(logo.ensure(self.data))

    def test_it_is_blue_eyes_white_dragon(self):
        self.assertEqual(logo.IMAGE_ID, 89631144)

    def test_the_web_page_and_launcher_use_the_same_art(self):
        app = (ROOT / "web" / "js" / "app.js").read_text(encoding="utf-8")
        self.assertIn("/img/cropped/%d.jpg" % logo.IMAGE_ID, app)
        launcher = (ROOT / "launch.pyw").read_text(encoding="utf-8")
        self.assertIn("logo.ensure(DATA)", launcher)

    def test_shortcut_takes_the_logo_only_for_the_real_shortcuts(self):
        import make_shortcut
        spec = make_shortcut.what(ROOT, icon=r"C:\somewhere\logo.ico")
        self.assertEqual(spec["icon"], r"C:\somewhere\logo.ico")
        self.assertEqual(Path(make_shortcut.what(ROOT)["icon"]), ROOT / "assets" / "app.ico")
        with mock.patch.object(make_shortcut, "make", return_value=[]) as made, \
                mock.patch.object(make_shortcut, "logo_icon", side_effect=AssertionError("the data folder was used")):
            make_shortcut.main(["--desktop", self.tmp.name, "--start-menu", self.tmp.name])
        self.assertIsNone(made.call_args.kwargs["icon"])


class GuidePage(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"YGOCOL_DATA": self.tmp.name})
        self.env.start()
        self.real = guidepage.real_dir()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_real_dir_is_in_the_data_folder(self):
        self.assertEqual(self.real, Path(self.tmp.name) / "guide" / "img")

    def test_markdown_parts(self):
        out = guidepage.to_html("# Title\n\nSome **bold** and `code`.\nNext line.\n\n- one\n  more\n- two\n\n"
                                "1. first\n   still first\n2. second\n\n| A | B |\n|---|---|\n| x | y |\n\n"
                                "See [README.md](README.md) and [site](https://example.com/a).\n")
        self.assertIn("<h1>Title</h1>", out)
        self.assertIn("<p>Some <strong>bold</strong> and <code>code</code>. Next line.</p>", out)
        self.assertIn("<ul><li>one more</li><li>two</li></ul>", out)
        self.assertIn("<ol><li>first still first</li><li>second</li></ol>", out)
        self.assertIn("<th>A</th>", out)
        self.assertIn("<td>y</td>", out)
        self.assertIn("See README.md and", out)                        # project files are not served
        self.assertIn('href="https://example.com/a"', out)

    def test_text_is_escaped(self):
        out = guidepage.to_html("A <script>x</script> & [bad](javascript:alert(1))\n")
        self.assertNotIn("<script>", out)
        self.assertIn("&lt;script&gt;", out)
        self.assertNotIn("href=", out)                                  # only https links become links

    def test_whole_guide_converts(self):
        out = guidepage.page()
        self.assertIn("How to use Yu-Gi-Oh! Collection", out)
        self.assertGreaterEqual(out.count("<figure"), 10)
        self.assertIn("made-up", out)

    def test_real_picture_wins_and_is_marked(self):
        self.real.mkdir(parents=True)
        (self.real / "value.png").write_bytes(b"\x89PNG real")
        self.assertEqual(guidepage.picture_file("value.png"), self.real / "value.png")
        self.assertEqual(guidepage.picture_file("settings.png"), ROOT / "docs" / "img" / "settings.png")
        out = guidepage.to_html("![The Value tab](docs/img/value.png)\n\n![Settings](docs/img/settings.png)\n")
        self.assertIn('<figure class="real"><img src="/api/guide/img/value.png"', out)
        self.assertIn('<figure class="made-up"><img src="/api/guide/img/settings.png"', out)
        self.assertIn("1 of the pictures show your own app", guidepage.page())

    def test_names_cannot_leave_the_folders(self):
        for bad in ("../secrets.json", "..\\x.png", "x.jpg", "", None, "a/b.png", "A.PNG", "%2e%2e.png"):
            self.assertIsNone(guidepage.picture_file(bad), bad)


class GuideRoutes(unittest.TestCase):
    class Ctx:
        def __init__(self, via="pc", name=None):
            self.via, self.params = via, {"name": name}

    def test_page_on_the_pc(self):
        out = api_guide.page(self.Ctx())
        self.assertIsInstance(out, Raw)
        self.assertTrue(out.content_type.startswith("text/html"))
        self.assertIn(b"How to use", out.body)

    def test_picture_on_the_pc(self):
        out = api_guide.picture(self.Ctx(name="value.png"))
        self.assertEqual(out.content_type, "image/png")
        self.assertTrue(out.body.startswith(b"\x89PNG"))

    def test_missing_or_odd_picture_is_404(self):
        for name in ("nope.png", "../x.png"):
            with self.assertRaises(ApiError) as e:
                api_guide.picture(self.Ctx(name=name))
            self.assertEqual(e.exception.status, 404)

    def test_phone_gets_nothing(self):
        for fn, ctx in ((api_guide.page, self.Ctx("phone")), (api_guide.picture, self.Ctx("phone", "value.png"))):
            with self.assertRaises(ApiError) as e:
                fn(ctx)
            self.assertEqual(e.exception.status, 404)


if __name__ == "__main__":
    unittest.main()
