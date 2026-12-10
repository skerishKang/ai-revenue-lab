"""#9565: the first screen must not wait for a third-party stylesheet or hide text behind a font.

SUIT, SUITE and Manrope used to be @import rules inside padiem-foundation.css (#9725 first moved
them to <link> elements in the <head>). The owner then decided that text is shown in the fallback
font until the web font arrives (font-display: swap). The jsDelivr stylesheets cannot be changed
and declare their faces without font-display, so the two faces are declared in padiem-foundation.css
instead and no third-party stylesheet is linked or imported by the page itself any more; the Manrope
stylesheet is added by theme-init.js (a script-added stylesheet does not hold the first paint).
The two variable fonts are no longer preloaded (#9725 preloaded them): the browser holds the first
paint until a preloaded font has arrived, so a slow font host would again hide the whole screen.
What stays from #9725: no @import chain behind padiem-foundation.css, the font origins are
preconnected, and everything the page asks for stays inside the policy the front Worker sends.

The behaviour of font-display and of the first paint is pinned in test_9565_font_swap_behavior.py
with a real browser. These tests read shipped files and one Worker source file; there is no
browser, network or sleep, so they end as soon as the files are parsed.
"""
from __future__ import annotations

import re
from html.parser import HTMLParser

from _support import font_critical_path_9565_source as shipped
from css_rules import strip_comments

FONT_FAMILIES = ("SUIT Variable", "SUITE Variable")


class _HeadLinks(HTMLParser):
    """The <link> elements of <head>, in document order, with their attributes."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.in_head = False
        self.links: list[dict[str, str | None]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "head":
            self.in_head = True
        elif tag == "link" and self.in_head:
            self.links.append(dict(attrs))

    def handle_endtag(self, tag: str) -> None:
        if tag == "head":
            self.in_head = False


def _head_links() -> list[dict[str, str | None]]:
    parser = _HeadLinks()
    parser.feed(shipped.index_html())
    return parser.links


def _declared_font_files() -> dict[str, str]:
    """family -> the font file its @font-face in padiem-foundation.css loads."""
    css = strip_comments(shipped.foundation_css())
    files: dict[str, str] = {}
    for body in re.findall(r"@font-face\s*\{([^}]*)\}", css):
        family = re.search(r"font-family:\s*['\"]?([^;'\"]+)['\"]?\s*;", body)
        source = re.search(r"url\(\s*['\"]?([^'\")\s]+)['\"]?\s*\)", body)
        if family and source:
            files[family.group(1).strip()] = source.group(1)
    return files


def test_foundation_sheet_imports_no_third_party_stylesheet() -> None:
    """A third-party @import puts a stylesheet behind this sheet again.

    The sheet -> imported sheet -> font file chain is what made the cold-cache first screen slow
    (#9725), and a Google Fonts @import also held the first paint back until it had arrived.
    """
    css = strip_comments(shipped.foundation_css())
    imports = re.findall(r"@import\s+(?:url\(\s*)?['\"]?([^'\")\s;]+)", css)
    assert [url for url in imports if re.match(r"(?:https?:)?//", url)] == []


def test_no_third_party_stylesheet_is_linked_from_the_head() -> None:
    """A linked jsDelivr stylesheet would bring back the faces without font-display (text hidden
    until the font file arrives), and any third-party stylesheet linked here holds the first paint."""
    hrefs = [link.get("href") or "" for link in _head_links() if link.get("rel") == "stylesheet"]
    third_party = [href for href in hrefs if re.match(r"(?:https?:)?//", href)]
    assert third_party == []


def test_font_files_are_not_preloaded() -> None:
    """The browser holds the first paint until a preloaded font has arrived.

    With the font files held back, the screen then stays blank instead of showing the fallback font
    (measured in test_9565_font_swap_behavior.py). The declared files stay the only way the fonts load.
    """
    declared = _declared_font_files()
    for family in FONT_FAMILIES:
        assert family in declared, f"{family} is not declared in padiem-foundation.css"
    preloaded = {link.get("href") for link in _head_links() if link.get("rel") == "preload"}
    assert preloaded.isdisjoint(declared.values())


def test_font_origins_are_preconnected() -> None:
    preconnects = {
        link["href"]: link for link in _head_links() if link.get("rel") == "preconnect"
    }
    assert "https://cdn.jsdelivr.net" in preconnects
    assert "crossorigin" in preconnects["https://cdn.jsdelivr.net"]
    assert "https://fonts.googleapis.com" in preconnects


def test_the_front_content_security_policy_allows_the_font_origins() -> None:
    """The font files (jsDelivr) and the Manrope stylesheet (Google Fonts) stay inside the policy."""
    styles = shipped.front_csp_sources("style-src")
    fonts = shipped.front_csp_sources("font-src")
    assert "https://fonts.googleapis.com" in styles
    assert "https://cdn.jsdelivr.net" in fonts
