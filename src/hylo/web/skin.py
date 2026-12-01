"""An extension's look, written into a page as it is served.

``static/ext.js`` applies the extensions' name, stylesheet, CSS
variables and brand mark once the page has loaded and asked the hub
what they are; until then the page would show hylo's own look. ``apply``
puts the same things into the HTML itself, so the first paint is the
skin's: the stylesheet links after hylo's own, the variables and the
mark as the root element's inline style (what ext.js sets, and what the
page's Content-Security-Policy allows: no script is added), the dot's
classes, the name and the title. ext.js then finds everything in place
and changes nothing.

With no extension the page is returned as it is, byte for byte.
Everything that comes from a manifest is escaped.
"""

from __future__ import annotations

import html
import re
from typing import Any
from urllib.parse import quote

# What JavaScript's encodeURI leaves alone, so the value is the one ext.js would set.
_ENCODE_URI_SAFE = "/~!@#$&*()=:;,?+'-_."
_OWN_SHEET = re.compile(r'(<link rel="stylesheet" href="/static/(?:app|hub)\.css">\n)(?![\s\S]*<link rel="stylesheet" href="/static/(?:app|hub)\.css">)')
_HTML_TAG = '<html lang="en">'
_DOT = '<span class="dot pulse-green"></span>'
_NAME = "<span data-brand>hylo</span>"
_TITLE = "<title>hylo</title>"
_ICON = re.compile(r'<link rel="icon" href="[^"]*">')


def apply(page: str, extensions: list[Any], name: str) -> str:
    """``page`` (hub.html or index.html) with the extensions' look in it."""
    if not extensions:
        return page
    links: list[str] = []
    style: list[str] = []
    mark: dict[str, str] | None = None
    for ext in extensions:
        theme = ext.public().get("theme") or {}
        if theme.get("mark") and theme["mark"].get("url"):
            mark = theme["mark"]
        if theme.get("css"):
            links.append(f'<link rel="stylesheet" href="{html.escape(theme["css"], quote=True)}">\n')
        for key, value in (theme.get("variables") or {}).items():
            style.append(f"{key}: {value};")
    if mark is not None:
        style.insert(0, f'--brand-mark: url("{quote(mark["url"], safe=_ENCODE_URI_SAFE)}");')
        classes = "dot mark as-image" if mark.get("as") == "image" else "dot mark"
        page = page.replace(_DOT, f'<span class="{classes}"></span>')
        if mark.get("as") == "image":
            # A mark drawn in its own colours is the tab's icon too.
            page = _ICON.sub(lambda _m: f'<link rel="icon" href="{html.escape(mark["url"], quote=True)}">', page, count=1)
    if links:
        page = _OWN_SHEET.sub(lambda m: m.group(1) + "".join(links), page, count=1)
    if style:
        page = page.replace(_HTML_TAG, f'<html lang="en" style="{html.escape(" ".join(style), quote=True)}">', 1)
    if name and name != "hylo":
        safe = html.escape(name, quote=False)
        page = page.replace(_NAME, f"<span data-brand>{safe}</span>").replace(_TITLE, f"<title>{safe}</title>", 1)
    return page
