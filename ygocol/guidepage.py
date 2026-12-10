"""HOW_TO_USE.md as a page in the app ("How to use" at the top), with the owner's own screenshots where they exist.

The guide in the project uses made-up cards (the project is meant to go public, and Konami's art must not be in
it). tools/private_guide.py takes the same pictures of the owner's real app and keeps them in the data folder's
guide/img/; this page shows each of those instead of the made-up one when it is there.

Only the small part of Markdown the guide uses: headings, paragraphs, lists (with indented follow-on lines),
tables, pictures, links, **bold** and `code`.
"""
from __future__ import annotations

import html
import re
from pathlib import Path

from . import paths

ROOT = Path(__file__).resolve().parents[1]
GUIDE = ROOT / "HOW_TO_USE.md"
DOCS_IMG = ROOT / "docs" / "img"
PICTURE = re.compile(r"[a-z0-9][a-z0-9-]{0,60}\.png")


def real_dir() -> Path:
    return paths.data_dir() / "guide" / "img"


def picture_file(name: str):
    """The owner's real picture of that name, else the project's made-up one, else None."""
    if not PICTURE.fullmatch(name or ""):
        return None
    for folder in (real_dir(), DOCS_IMG):
        full = folder / name
        if full.is_file():
            return full
    return None


def _inline(text: str) -> str:
    out = html.escape(text, quote=False)
    out = re.sub(r"`([^`]+)`", lambda m: "<code>%s</code>" % m.group(1), out)
    out = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", out)

    def link(m):
        label, target = m.group(1), html.unescape(m.group(2))
        if re.match(r"https://[^\s\"'<>]+$", target):
            return '<a href="%s" target="_blank" rel="noopener">%s</a>' % (html.escape(target), label)
        return label                                   # project files (README.md, specs/...) are not served here
    return re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", link, out)


def _picture(line: str):
    m = re.fullmatch(r"!\[([^\]]*)\]\(docs/img/([a-z0-9-]+\.png)\)", line.strip())
    if not m:
        return None
    alt, name = m.group(1), m.group(2)
    real = (real_dir() / name).is_file()
    return ('<figure class="%s"><img src="/api/guide/img/%s" alt="%s" loading="lazy"><figcaption>%s</figcaption></figure>'
            % ("real" if real else "made-up", name, html.escape(alt), html.escape(alt)))


def to_html(markdown: str) -> str:
    lines = markdown.splitlines()
    out, para, i = [], [], 0

    def flush():
        if para:
            out.append("<p>%s</p>" % _inline(" ".join(para)))
            para.clear()

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            flush(); i += 1; continue
        head = re.match(r"(#{1,4}) (.*)", line)
        if head:
            flush()
            level = len(head.group(1))
            out.append("<h%d>%s</h%d>" % (level, _inline(head.group(2)), level))
            i += 1; continue
        pic = _picture(line)
        if pic:
            flush(); out.append(pic); i += 1; continue
        if stripped.startswith("|"):
            flush()
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                if not all(re.fullmatch(r":?-{2,}:?", c) for c in cells):
                    rows.append(cells)
                i += 1
            if rows:
                body = "".join("<tr>%s</tr>" % "".join("<td>%s</td>" % _inline(c) for c in r) for r in rows[1:])
                out.append("<table><thead><tr>%s</tr></thead><tbody>%s</tbody></table>"
                           % ("".join("<th>%s</th>" % _inline(c) for c in rows[0]), body))
            continue
        item = re.match(r"(\s*)(- |\d+\. )(.*)", line)
        if item and not line.startswith("    "):
            flush()
            tag = "ol" if item.group(2)[0].isdigit() else "ul"
            items = []
            while i < len(lines):
                m = re.match(r"(\s*)(- |\d+\. )(.*)", lines[i])
                if m and (("ol" if m.group(2)[0].isdigit() else "ul") == tag) and len(m.group(1)) == len(item.group(1)):
                    items.append([m.group(3)])
                elif lines[i].startswith(" ") and lines[i].strip() and items:
                    items[-1].append(lines[i].strip())     # a follow-on line of the same point
                else:
                    break
                i += 1
            out.append("<%s>%s</%s>" % (tag, "".join("<li>%s</li>" % _inline(" ".join(p)) for p in items), tag))
            continue
        para.append(stripped)
        i += 1
    flush()
    return "\n".join(out)


STYLE = """
body { margin: 0; background: #0f1222; color: #e6e7f2; font: 16px/1.6 "Segoe UI", system-ui, sans-serif; }
main { max-width: 1000px; margin: 0 auto; padding: 24px 28px 60px; }
h1 { color: #e2b04a; margin-top: 0; } h2 { color: #e2b04a; border-bottom: 1px solid #2a2f4f; padding-bottom: 6px; margin-top: 40px; }
h3 { color: #f0d9a0; margin-top: 28px; } a { color: #9fb6ff; }
code { background: #1d2140; padding: 1px 5px; border-radius: 4px; }
figure { margin: 18px 0; } figure img { max-width: 100%; border: 1px solid #2a2f4f; border-radius: 8px; }
figcaption { color: #9da0bd; font-size: 14px; }
figure.made-up figcaption::after { content: " (made-up cards)"; }
table { border-collapse: collapse; margin: 14px 0; } td, th { border: 1px solid #2a2f4f; padding: 6px 10px; text-align: left; }
th { background: #1a1e38; } li { margin: 4px 0; }
.note { background: #1a1e38; border: 1px solid #2a2f4f; border-radius: 8px; padding: 10px 14px; color: #c9cbe0; }
"""


def page() -> str:
    try:
        text = GUIDE.read_text(encoding="utf-8")
    except OSError:
        text = "# How to use Yu-Gi-Oh! Collection\n\nThe guide file HOW_TO_USE.md was not found in the app's folder."
    reals = len(list(real_dir().glob("*.png"))) if real_dir().is_dir() else 0
    note = ("The pictures marked made-up show invented cards. Pictures of your own app are taken with "
            "<code>tools\\private_guide.py</code> and stay on this PC." if reals == 0 else
            "%d of the pictures show your own app. They stay on this PC; the rest show made-up cards." % reals)
    return ("<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport content='width=device-width'>"
            "<title>How to use - Yu-Gi-Oh! Collection</title><link rel=icon href='/img/cropped/89631144.jpg'>"
            "<style>%s</style></head><body><main><p class=note>%s</p>%s</main></body></html>"
            % (STYLE, note, to_html(text)))
