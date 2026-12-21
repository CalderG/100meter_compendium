"""The Model Results page's "Placement Prediction Report" tab: updated_report/calder_sprint_report_dec2026.md,
rendered as VS Code's built-in Markdown preview renders it.

VS Code's preview is markdown-it (CommonMark + GFM tables and strikethrough) with raw HTML allowed, bare
URLs linked (linkify), no typographer and no soft-break-to-<br>, GitHub-style heading ids (so links such
as [here](#references) jump to the heading), and $...$ / $$...$$ math typeset with KaTeX. markdown-it-py
is the Python port of the same parser, configured the same way; the math is left as TeX here and typeset
by KaTeX in the browser (static/katex, fetched when the image is built). The look (static/report.css) is
VS Code's preview stylesheet with its Light/Dark Modern theme colours.

The file is read from the project folder (mounted read-only at DATA_DIR) on every request, so edits to
the report show on the next page load, and its relative image paths (report_images/...) are pointed at
report_file() below.
"""
import re
from pathlib import Path

from flask import current_app, url_for
from markdown_it import MarkdownIt
from markdown_it.common.utils import escapeHtml
from markupsafe import Markup
from mdit_py_plugins.dollarmath import dollarmath_plugin

REPORT_DIR = "updated_report"
REPORT_FILE = "calder_sprint_report_dec2026.md"
# What report_file() will serve from REPORT_DIR: the report's images.
IMAGE_TYPES = {".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp"}


def _slug(text):
    """VS Code's heading id (its GitHub-style slugifier): lower case, whitespace to "-", punctuation dropped."""
    text = re.sub(r"\s+", "-", text.strip().lower())
    text = re.sub(r"[\]\[!/'\"#$%&()*+,.:;<=>?@\\^{|}~`。，、；：？！…—·ˉ¨‘’“”々～‖∶＂＇｀｜〃〔〕〈〉《》「」『』．〖〗【】（）［］｛｝]", "", text)
    return text.strip("-")


def _heading_ids(state):
    """Give each heading an id from its text (raw HTML inside it left out), "-1", "-2"... on repeats."""
    seen = {}
    tokens = state.tokens
    for i, token in enumerate(tokens):
        if token.type != "heading_open":
            continue
        inline = tokens[i + 1]
        text = "".join(c.content for c in inline.children or () if c.type in ("text", "code_inline", "math_inline"))
        slug = _slug(text)
        n = seen.get(slug, 0)
        seen[slug] = n + 1
        token.attrSet("id", slug if n == 0 else f"{slug}-{n}")


def _math(display):
    def render(self, tokens, idx, options, env):
        tex = escapeHtml(tokens[idx].content.strip())
        if display and tokens[idx].type == "math_block":
            return f'<p class="katex-block math" data-display="true">{tex}</p>\n'
        # $$...$$ inside a paragraph: typeset as display math, kept in a span so the paragraph stays whole.
        return f'<span class="math" data-display="{"true" if display else "false"}">{tex}</span>'
    return render


def _parser():
    md = (MarkdownIt("commonmark", {"html": True, "linkify": True, "typographer": False, "breaks": False})
          .enable(["table", "strikethrough", "linkify"])
          .use(dollarmath_plugin, double_inline=True))
    md.core.ruler.push("heading_ids", _heading_ids)
    md.add_render_rule("math_inline", _math(False))
    md.add_render_rule("math_inline_double", _math(True))
    md.add_render_rule("math_block", _math(True))
    return md


MD = _parser()
# src="..." on <img> (Markdown images and raw HTML alike) that isn't absolute, a data: URI or an anchor.
_RELATIVE_SRC = re.compile(r'(<img\b[^>]*?\bsrc\s*=\s*)(["\'])(?![a-zA-Z][a-zA-Z0-9+.-]*:|/|#)', re.IGNORECASE)


def report_folder():
    return Path(current_app.config["DATA_DIR"]) / REPORT_DIR


def report_view():
    """{"html": the rendered report (Markup), "path": where it was read from}, or {"missing": path}."""
    path = report_folder() / REPORT_FILE
    if not path.is_file():
        return {"missing": f"{REPORT_DIR}/{REPORT_FILE}"}
    html = MD.render(path.read_text(encoding="utf-8-sig"))
    base = url_for("views.report_file", filename="")
    html = _RELATIVE_SRC.sub(lambda m: f"{m.group(1)}{m.group(2)}{base}", html)
    return {"html": Markup(html), "path": f"{REPORT_DIR}/{REPORT_FILE}",
            "modified": path.stat().st_mtime}
