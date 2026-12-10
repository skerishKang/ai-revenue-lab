"""#9565: the first screen must not wait for font stylesheets behind another stylesheet.

SUIT, SUITE and Manrope used to be @import rules inside padiem-foundation.css.
An @import is found only after the importing sheet has been downloaded, so the
cold-cache load ran sheet -> imported sheet -> font file one step after the
other, with 1.1MB of font files at the end of that chain (measured on the live
first screen: external fonts were 42% of the transferred bytes). The same URLs
are now linked from the <head> of index.html so they start with the document and
the two variable fonts the first screen draws with are preloaded.

The tests read two shipped files and one Worker source file; there is no browser,
network or sleep, so they end as soon as the files are parsed.
"""
from __future__ import annotations

import re
from html.parser import HTMLParser

from _support import font_critical_path_9565_source as shipped
from css_rules import strip_comments

SUIT_SHEET = "https://cdn.jsdelivr.net/gh/sun-typeface/SUIT@2/fonts/variable/woff2/SUIT-Variable.css"
SUITE_SHEET = "https://cdn.jsdelivr.net/gh/sun-typeface/SUITE@2/fonts/variable/woff2/SUITE-Variable.css"
MANROPE_SHEET_PREFIX = "https://fonts.googleapis.com/css2?family=Manrope"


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


def _stylesheet_hrefs() -> list[str]:
    return [link["href"] or "" for link in _head_links() if link.get("rel") == "stylesheet"]


def test_foundation_sheet_imports_no_third_party_stylesheet() -> None:
    """A third-party @import puts the font stylesheets behind this sheet again.

    The font stylesheets are loaded from index.html <head> now; a sheet that
    imports them as well would bring the sheet -> imported sheet -> font file
    chain back, and the load would be slow again with every test still green.
    """
    css = strip_comments(shipped.foundation_css())
    imports = re.findall(r"@import\s+(?:url\(\s*)?['\"]?([^'\")\s;]+)", css)
    assert [url for url in imports if re.match(r"(?:https?:)?//", url)] == []


def test_font_stylesheets_are_linked_from_the_head() -> None:
    hrefs = _stylesheet_hrefs()
    assert SUIT_SHEET in hrefs
    assert SUITE_SHEET in hrefs
    assert any(href.startswith(MANROPE_SHEET_PREFIX) for href in hrefs)


def test_variable_fonts_are_preloaded_as_the_files_the_stylesheets_name() -> None:
    """A preload for a different URL would download the font twice."""
    preloads = {
        link["href"]: link
        for link in _head_links()
        if link.get("rel") == "preload"
    }
    for sheet in (SUIT_SHEET, SUITE_SHEET):
        font = sheet.removesuffix(".css") + ".woff2"
        assert font in preloads, f"{font} is not preloaded"
        link = preloads[font]
        assert link.get("as") == "font"
        assert link.get("type") == "font/woff2"
        # A font fetch is a CORS request; a preload without crossorigin is
        # not reused by it and the file is fetched a second time.
        assert "crossorigin" in link


def test_font_origins_are_preconnected() -> None:
    preconnects = {
        link["href"]: link for link in _head_links() if link.get("rel") == "preconnect"
    }
    assert "https://cdn.jsdelivr.net" in preconnects
    assert "crossorigin" in preconnects["https://cdn.jsdelivr.net"]
    assert "https://fonts.googleapis.com" in preconnects


def test_the_front_content_security_policy_allows_the_linked_font_origins() -> None:
    """Everything linked from <head> must stay inside the policy the front sends."""
    styles = shipped.front_csp_sources("style-src")
    fonts = shipped.front_csp_sources("font-src")
    assert {"https://cdn.jsdelivr.net", "https://fonts.googleapis.com"} <= styles
    assert "https://cdn.jsdelivr.net" in fonts
