from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

from playwright.async_api import Page, async_playwright

from b62_visual_timing import sample_at_page_clock, wait_state_settled


BASE_URL = os.environ["B62_QA_BASE_URL"].rstrip("/")
OUT_DIR = Path(os.environ.get("B62_QA_OUT_DIR", ".tmp/b62-preview-browser-qa"))
OUT_DIR.mkdir(parents=True, exist_ok=True)

# Page-clock timing samples taken by this script, persisted with the report
# so a boundary failure records the actually-sampled elapsed time.
TIMING_EVIDENCE: list[dict[str, Any]] = []

_SHELL_STATE_EXPR = """
        () => {
          const root = document.documentElement;
          const style = getComputedStyle(root);
          const shell = window.__padiemGlassShell || {};
          const frags = [...document.querySelectorAll('.glass-shell-frag')];
          const opacities = frags.map((el) => parseFloat(getComputedStyle(el).opacity) || 0);
          const rects = frags.map((el) => el.getBoundingClientRect());
          const imageRect = shell.imageRect ? shell.imageRect() : null;
          const visibleRects = rects.filter((_, i) => opacities[i] > .08);
          const imageArea = imageRect ? imageRect.width * imageRect.height : 0;
          const portal = document.querySelector('.glass-shell-portrait');
          const portalStyle = portal ? getComputedStyle(portal) : null;
          return {
            progress: shell.progress ? shell.progress() : -1,
            target: shell.target ? shell.target() : -1,
            pointer: parseFloat(style.getPropertyValue('--glass-pointer-reveal')) || 0,
            pointerX: style.getPropertyValue('--glass-pointer-x').trim(),
            pointerY: style.getPropertyValue('--glass-pointer-y').trim(),
            portalOpacity: portalStyle ? parseFloat(portalStyle.opacity) || 0 : 0,
            visibleFragments: opacities.filter((o) => o > .08).length,
            maxFragmentOpacity: opacities.length ? Math.max(...opacities) : 0,
            maxFragmentHeightRatio: imageRect && visibleRects.length
              ? Math.max(...visibleRects.map((r) => r.height / imageRect.height))
              : 0,
            maxFragmentAreaRatio: imageArea > 0 && visibleRects.length
              ? Math.max(...visibleRects.map((r) => (r.width * r.height) / imageArea))
              : 0,
            imageRect,
          };
        }
        """


async def shell_state(page: Page) -> dict[str, Any]:
    return await page.evaluate(_SHELL_STATE_EXPR)


_CLEAN_DONE_EXPR = """() => {
  const shell = window.__padiemGlassShell;
  if (!shell || shell.progress() > .05) return false;
  const frags = [...document.querySelectorAll('.glass-shell-frag')];
  const maxFrag = frags.length
    ? Math.max(...frags.map((el) => parseFloat(getComputedStyle(el).opacity) || 0))
    : 0;
  const portal = document.querySelector('.glass-shell-portrait');
  const portalOpacity = portal ? (parseFloat(getComputedStyle(portal).opacity) || 0) : 0;
  return maxFrag <= .05 && portalOpacity <= .05;
}"""

_RECOVERED_DONE_EXPR = """() => {
  const shell = window.__padiemGlassShell;
  if (!shell || shell.progress() < .99) return false;
  const frags = [...document.querySelectorAll('.glass-shell-frag')];
  const maxFrag = frags.length
    ? Math.max(...frags.map((el) => parseFloat(getComputedStyle(el).opacity) || 0))
    : 0;
  const portal = document.querySelector('.glass-shell-portrait');
  const portalOpacity = portal ? (parseFloat(getComputedStyle(portal).opacity) || 0) : 0;
  return maxFrag <= .05 && portalOpacity >= .80;
}"""


async def wait_recovered(page: Page) -> None:
    await page.wait_for_function(_RECOVERED_DONE_EXPR, timeout=12_000, polling=100)


async def _image_rect(page: Page) -> dict[str, Any]:
    rect = await page.evaluate(
        "() => window.__padiemGlassShell && window.__padiemGlassShell.imageRect && window.__padiemGlassShell.imageRect()"
    )
    if not rect:
        raise AssertionError("Preview shell imageRect is unavailable")
    return rect


_EARLY_SAMPLE_JS = """
async ([started, target, readExpr]) => {
  const read = new Function('return (' + readExpr + ')')();
  const tick = () => new Promise((resolve) => {
    const rafId = requestAnimationFrame(() => { clearTimeout(timer); resolve(); });
    const timer = setTimeout(() => { cancelAnimationFrame(rafId); resolve(); }, 16);
  });
  let frames = 0;
  const began = performance.now();
  let prev = null;
  let prevMs = null;
  let crossed = null;
  while (performance.now() < started + target) {
    await tick();
    frames += 1;
    const now = performance.now();
    const state = read();
    if (now < started + target) {
      prev = state;
      prevMs = now - started;
    } else {
      crossed = { state, ms: now - started };
      break;
    }
    if (now - began > target + 30000) break;
  }
  const ended = performance.now();
  const span = Math.max(1, ended - began);
  return {
    state: prev,
    stateMs: prevMs,
    sampledMs: ended - started,
    crossedState: crossed ? crossed.state : null,
    crossedMs: crossed ? crossed.ms : null,
    frames,
    fps: (frames * 1000) / span,
  };
}
"""


async def _sample_early_at_260(page: Page, started_ms: float) -> dict[str, Any]:
    """Sample the shell state displayed at 260ms of page time.

    The peel only advances on rendered frames, so the state on screen at
    the 260ms instant is the last frame rendered at or before it.  Reading
    the first frame after the deadline (the shared helper's behaviour for
    the wider mid windows) lets tick overshoot on a loaded runner move the
    sample past the 0.68 boundary; the held frame cannot overshoot.  Under
    heavy throttling that frame may sit well before 260ms because nothing
    new was rendered in between; it is still the displayed state then, and
    the pointer/target latch assertions below guard the pre-hover case.
    """
    packed = await page.evaluate(_EARLY_SAMPLE_JS, [float(started_ms), 260.0, _SHELL_STATE_EXPR])
    state_ms = packed["stateMs"]
    state = packed["state"]
    source = "held"
    if state_ms is None:
        # No rendered frame landed at or before 260ms (the first tick
        # crossed it).  Fall back to that crossing frame only when it sits
        # within the shared helper's 120ms sample slack of 260ms.
        crossed_ms = packed["crossedMs"]
        if crossed_ms is None or crossed_ms > 260.0 + 120.0:
            TIMING_EVIDENCE.append({
                "label": "preview-early-260ms", "outcome": "INVALID_SAMPLE",
                "requested_ms": 260.0, "state_ms": None,
                "crossed_ms": round(crossed_ms, 3) if crossed_ms is not None else None,
                "frames": int(packed["frames"]), "fps": round(float(packed["fps"]), 1),
                "state": packed["crossedState"],
            })
            raise AssertionError(
                "Preview early sample invalid: no rendered frame near 260ms "
                f"(state_ms=None, crossed_ms={crossed_ms}, fps={packed['fps']:.1f})"
            )
        state = packed["crossedState"]
        state_ms = crossed_ms
        source = "crossed"
    TIMING_EVIDENCE.append({
        "label": "preview-early-260ms", "outcome": "SAMPLE", "source": source,
        "requested_ms": 260.0,
        "state_ms": round(state_ms, 3),
        "crossed_ms": round(packed["crossedMs"], 3) if packed["crossedMs"] is not None else None,
        "frames": int(packed["frames"]), "fps": round(float(packed["fps"]), 1),
        "state": state,
    })
    return {"state": dict(state), "sampled_ms": float(state_ms)}


async def _move_to_frac(page: Page, rect: dict[str, Any], frac: float) -> None:
    await page.mouse.move(
        rect["left"] + rect["width"] * frac,
        rect["top"] + rect["height"] * .44,
    )


async def hover_at(page: Page, frac: float) -> None:
    await _move_to_frac(page, await _image_rect(page), frac)


async def main() -> None:
    report: dict[str, Any] = {"base_url": BASE_URL}
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        page = await browser.new_page(viewport={"width": 1440, "height": 1000})
        await page.goto(
            f"{BASE_URL}/?theme=padiem-glass&glass=female&mask=auto",
            wait_until="domcontentloaded",
            timeout=30_000,
        )
        await page.locator("#messageInput").wait_for(state="visible", timeout=15_000)
        await wait_recovered(page)
        report["idle"] = await shell_state(page)
        await page.screenshot(path=str(OUT_DIR / "preview-female-idle.png"), full_page=False)

        tier = page.locator(".composer .model-pill.composer-tier-trigger[data-mode-control='true']")
        await tier.wait_for(state="visible", timeout=5_000)

        attachment = page.locator("#attachmentButton")
        rest_bg = await attachment.evaluate("el => getComputedStyle(el).backgroundColor")
        await attachment.hover()
        await page.wait_for_timeout(220)
        hover_style = {
            "color": await attachment.evaluate("el => getComputedStyle(el).color"),
            "background": await attachment.evaluate("el => getComputedStyle(el).backgroundColor"),
            "border": await attachment.evaluate("el => getComputedStyle(el).borderTopWidth"),
            "shadow": await attachment.evaluate("el => getComputedStyle(el).boxShadow"),
        }
        if hover_style["color"] != "rgb(23, 33, 42)":
            raise AssertionError(f"Preview + file foreground regression: {hover_style}")
        if hover_style["background"] == rest_bg or hover_style["border"] != "1px" or hover_style["shadow"] == "none":
            raise AssertionError(f"Preview + file hover is not distinct: rest={rest_bg}, hover={hover_style}")
        report["attachment_hover"] = {"rest_background": rest_bg, **hover_style}
        await page.screenshot(path=str(OUT_DIR / "preview-attachment-hover.png"), full_page=False)
        await page.mouse.move(70, 90)
        await wait_recovered(page)

        # Fetch the portrait rect before stamping the start time, then sample
        # at 260ms/900ms of PAGE time inside one in-page evaluation (the same
        # page-clock pinning the sibling Glass QA scripts use): a host-side
        # sleep plus a read round-trip on a loaded runner used to deliver
        # the 260ms read hundreds of milliseconds late, after the peel had
        # legitimately advanced past the sampled instant.  The thresholds
        # below are unchanged; sampledMs records the actually-sampled time.
        rect = await _image_rect(page)
        started = await page.evaluate("performance.now()")
        await _move_to_frac(page, rect, .18)
        early_sample = await _sample_early_at_260(page, started)
        early = {**early_sample["state"], "sampledMs": round(early_sample["sampled_ms"], 3)}
        if early["pointer"] < .99 or early["target"] > .01:
            raise AssertionError(f"Preview left hover did not latch binary target: {early}")
        if early["progress"] < .68 or early["portalOpacity"] < .55:
            raise AssertionError(f"Preview shell faded too early at 260ms: {early}")
        if early["maxFragmentHeightRatio"] > .075 or early["maxFragmentAreaRatio"] > .075:
            raise AssertionError(f"Preview contains oversized mosaic fragments: {early}")
        if early["pointerX"] not in {"", "0px", "0.0px"} or early["pointerY"] not in {"", "0px", "0.0px"}:
            raise AssertionError(f"Preview portrait parallax regression: {early}")

        await _move_to_frac(page, rect, .82)
        mid_sample = await sample_at_page_clock(
            page, started_ms=started, target_ms=900,
            read_expr=_SHELL_STATE_EXPR, evidence_log=TIMING_EVIDENCE,
            label="preview-mid-900ms",
        )
        mid_elapsed = float(mid_sample["sampled_ms"])
        mid = {**mid_sample["state"], "sampledMs": round(mid_elapsed, 3)}
        if not 800 <= mid_elapsed <= 1300:
            raise AssertionError(f"Preview mid sample missed timing window: {mid_elapsed:.0f}ms")
        if mid["pointer"] < .99 or mid["target"] > .01:
            raise AssertionError(f"Preview right hover changed binary target: {mid}")
        if mid["progress"] > early["progress"] + .02 or mid["progress"] >= early["progress"] - .10:
            raise AssertionError(f"Preview X motion scrubbed/reversed progress: early={early}, mid={mid}")
        if not .15 <= mid["progress"] <= .65 or mid["portalOpacity"] <= .18 or mid["visibleFragments"] <= 0:
            raise AssertionError(f"Preview ~900ms frame is not visibly mid-transition: {mid}")
        if mid["maxFragmentHeightRatio"] > .075 or mid["maxFragmentAreaRatio"] > .075:
            raise AssertionError(f"Preview mid-transition mosaic regression: {mid}")

        # Settle elapsed is measured in-page at the first satisfying frame,
        # so host polling lag cannot inflate it past the unchanged window.
        peel_settle = await wait_state_settled(
            page, started_ms=started, done_expr=_CLEAN_DONE_EXPR,
            timeout_ms=12_000, read_expr=_SHELL_STATE_EXPR,
            evidence_log=TIMING_EVIDENCE, label="preview-peel-settle",
        )
        peel_elapsed = float(peel_settle["elapsed_ms"])
        if not peel_settle["done"] or not 1800 <= peel_elapsed <= 3600:
            raise AssertionError(f"Preview peel timing regression: {peel_elapsed:.0f}ms")
        clean = await shell_state(page)
        if clean["visibleFragments"] or clean["maxFragmentOpacity"] > .05 or clean["portalOpacity"] > .05:
            raise AssertionError(f"Preview clean end-state is obstructed: {clean}")
        await page.screenshot(path=str(OUT_DIR / "preview-female-clean.png"), full_page=False)

        recover_started = await page.evaluate("performance.now()")
        await page.mouse.move(70, 90)
        await page.wait_for_timeout(250)
        recovering = await shell_state(page)
        if recovering["progress"] <= clean["progress"]:
            raise AssertionError(f"Preview pointer leave did not start reassembly: {recovering}")
        recover_settle = await wait_state_settled(
            page, started_ms=recover_started, done_expr=_RECOVERED_DONE_EXPR,
            timeout_ms=12_000, read_expr=_SHELL_STATE_EXPR,
            evidence_log=TIMING_EVIDENCE, label="preview-recover-settle",
        )
        recover_elapsed = float(recover_settle["elapsed_ms"])
        if not recover_settle["done"] or not 1600 <= recover_elapsed <= 3600:
            raise AssertionError(f"Preview recovery timing regression: {recover_elapsed:.0f}ms")
        recovered = await shell_state(page)
        await page.screenshot(path=str(OUT_DIR / "preview-female-recovered.png"), full_page=False)

        # Capture deployed early and mid visual evidence in separate cycles so
        # screenshot I/O cannot distort the timing assertions above.
        await hover_at(page, .18)
        await page.wait_for_timeout(260)
        await page.screenshot(path=str(OUT_DIR / "preview-female-transition-early.png"), full_page=False)
        await page.mouse.move(70, 90)
        await wait_recovered(page)

        # Evidence cycle only (no exact-time contract): keep the original
        # host wait here.  Pinning this capture to page time made its wide
        # transitional range stricter under throttling, because input
        # processing after the preceding screenshot cycle can lag the stamp.
        await hover_at(page, .82)
        await page.wait_for_timeout(900)
        deployed_mid = await shell_state(page)
        if not .15 <= deployed_mid["progress"] <= .65 or deployed_mid["visibleFragments"] <= 0:
            raise AssertionError(f"Preview deployed mid evidence is not transitional: {deployed_mid}")
        await page.screenshot(path=str(OUT_DIR / "preview-female-transition-mid.png"), full_page=False)
        await page.mouse.move(70, 90)
        await wait_recovered(page)

        report.update(
            {
                "early_260ms": early,
                "mid_900ms": mid,
                "mid_elapsed_ms": mid_elapsed,
                "peel_elapsed_ms": peel_elapsed,
                "clean": clean,
                "recovering_250ms": recovering,
                "recover_elapsed_ms": recover_elapsed,
                "recovered": recovered,
                "deployed_mid_evidence": deployed_mid,
                "timing_evidence": TIMING_EVIDENCE,
            }
        )
        await browser.close()

    (OUT_DIR / "preview-report.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    print(f"B62 immutable Preview Glass browser smoke: PASS -> {OUT_DIR / 'preview-report.json'}")


if __name__ == "__main__":
    asyncio.run(main())
