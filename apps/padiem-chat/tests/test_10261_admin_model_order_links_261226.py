"""#10261: links to the admin-models screen point at ids that exist there.

Every admin screen surface (static/admin*.html, static/admin/*.html and
static/admin*.js) may link to admin-models with a fragment. Each fragment must
name an id that static/admin-models.html really carries, so a renamed section
can never leave a dead anchor behind.
"""
from __future__ import annotations

import re
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "static"
LINK = re.compile(r"admin-models(?:\.html)?#([A-Za-z0-9_-]+)")
ELEMENT_ID = re.compile(r"""\bid=(["'])([^"']+)\1""")


def _admin_surfaces() -> list[Path]:
    files = sorted(STATIC.glob("admin*.html"))
    files += sorted(STATIC.glob("admin*.js"))
    files += sorted((STATIC / "admin").glob("*.html"))
    return [path for path in files if path.is_file()]


def test_admin_models_links_target_ids_that_exist():
    markup = (STATIC / "admin-models.html").read_text(encoding="utf-8")
    ids = {match.group(2) for match in ELEMENT_ID.finditer(markup)}
    links: dict[str, list[str]] = {}
    for path in _admin_surfaces():
        text = path.read_text(encoding="utf-8")
        for fragment in LINK.findall(text):
            links.setdefault(fragment, []).append(path.relative_to(STATIC).as_posix())
    assert links, "no admin-models # link found"
    missing = {fragment: sources for fragment, sources in links.items()
               if fragment not in ids}
    assert missing == {}, missing
