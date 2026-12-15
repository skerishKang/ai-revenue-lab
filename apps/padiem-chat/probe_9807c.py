import functools
import http.server
import json
import sys
import threading
from pathlib import Path

sys.path.insert(0, "tests")
import test_9555_pr6_overview_grid as grid_test  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

STATIC = Path("static").resolve()
OUT = Path(sys.argv[1]).resolve()
OUT.mkdir(parents=True, exist_ok=True)
TAG = sys.argv[2] if len(sys.argv) > 2 else "before"


def main():
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(STATIC))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            # brand, light 1440
            ctx = browser.new_context(viewport={"width": 1440, "height": 844}, reduced_motion="reduce")
            page = ctx.new_page()
            errs = []
            page.on("pageerror", lambda e: errs.append(str(e)))
            page.goto(f"{base}/index.html?theme=light", wait_until="domcontentloaded")
            page.wait_for_selector(".brand-row .brand", timeout=8000)
            page.wait_for_timeout(700)
            brand = page.evaluate("""() => {
              const text = document.querySelector('.brand-row .brand span:last-child');
              const range = document.createRange(); range.selectNodeContents(text);
              const b = text.getBoundingClientRect();
              return {lines: [...range.getClientRects()].length, w: Math.round(b.width),
                      x: Math.round(b.x), y: Math.round(b.y)};
            }""")
            el = page.query_selector(".sidebar")
            el.screenshot(path=str(OUT / f"brand-light-1440-{TAG}.png"))
            page.screenshot(path=str(OUT / f"chat-light-1440-{TAG}.png"))
            print("BRAND", json.dumps(brand), "errors:", errs[:2])
            ctx.close()
            # overview grid 1440
            page = grid_test._open_hub(browser, int(base.rsplit(":", 1)[1]), 1440)
            seen = page.evaluate(grid_test.MEASURE_JS)
            heights = sorted({round(r["h"]) for r in seen["rows"]})
            print("ROWS", heights, [(r["key"], round(r["h"], 1)) for r in seen["rows"]])
            print("CARDS", [(c["x"], c["y"], round(c["w"]), round(c["h"], 1)) for c in seen["cards"]])
            el = page.query_selector(".capability-panel")
            el.screenshot(path=str(OUT / f"overview-capability-1440-{TAG}.png"))
            page.screenshot(path=str(OUT / f"overview-1440-{TAG}.png"))
            ctx.close()
            browser.close()
    finally:
        server.shutdown()


if __name__ == "__main__":
    main()
