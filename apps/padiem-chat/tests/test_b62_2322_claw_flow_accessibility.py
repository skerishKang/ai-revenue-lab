"""#2323 — Claw primary-flow accessibility source contracts (static, bounded).

Guards the KILO4 #2322 audit fixes:
- A1: the post-result programmatic focus target is actually focusable
  (tabindex="-1" on #clawResultPreview) and visibly outlined;
- A2: the outer result container is no longer a live region — #clawStatus is
  the single canonical polite status region (no nested aria-live);
- A3: the Claw request input (#messageInput via #2532) is programmatically
  associated with #clawStatus via aria-describedby, and aria-invalid is set on
  error / cleared otherwise.

Also re-asserts the preserved mobile contracts (44/48px touch targets, 16px
iOS zoom safety, shared 920px shell breakpoint) and the execute/result/artifact frontend
contract so this slice cannot regress them.
"""

from __future__ import annotations

import re

from _r5_function_source import function_body
from _support.claw_flow_accessibility_source import (
    index_html, app_js, claw_run_js, claw_status_js, workspace_css,
)

INDEX = index_html()
APP = app_js()
# #7216 R5 A5a: Claw 실행·결과 본문은 chat-claw-run-module.js에 있다(핀은 정의 본문 기준).
CLAW_RUN = claw_run_js()
CLAW_STATUS = claw_status_js()
WORKSPACE_CSS = workspace_css()


def _line(text: str, needle: str) -> str:
    matches = [ln for ln in text.splitlines() if needle in ln]
    assert matches, f"no line containing {needle!r}"
    return matches[0]


# ── A1 — result focus target ──────────────────────────────────────────────


def test_result_focus_target_is_programmatically_focusable() -> None:
    line = _line(INDEX, 'id="clawResultPreview"')
    assert 'class="claw-result-body"' in line
    assert 'tabindex="-1"' in line


def test_post_result_focus_calls_are_preserved() -> None:
    assert re.search(r"clawResultPreview\.focus\?\.\(\)", CLAW_RUN)
    assert re.search(r"clawResultDocx\.focus\?\.\(\)", CLAW_RUN)


def test_focusable_result_region_has_visible_outline() -> None:
    assert ".claw-result-body:focus-visible" in WORKSPACE_CSS
    block = WORKSPACE_CSS.split(".claw-result-body:focus-visible", 1)[1].split("}", 1)[0]
    assert "outline" in block


# ── A2 — nested live regions removed ──────────────────────────────────────


def test_outer_result_container_is_not_a_live_region() -> None:
    line = _line(INDEX, 'id="clawResultArea"')
    assert "aria-live" not in line
    assert 'data-claw-state="idle"' in line


def test_aria_invalid_set_on_error_and_cleared_otherwise() -> None:
    status_fn = function_body("setClawStatus", end="\n      }")
    assert 'input.setAttribute("aria-invalid", "true")' in status_fn
    assert 'if (state === "error")' in status_fn
    assert status_fn.count('input.removeAttribute("aria-invalid")') == 2


# ── preserved mobile contracts ────────────────────────────────────────────


def test_touch_target_floor_preserved() -> None:
    assert "min-height: 44px;" in WORKSPACE_CSS
    assert "min-height: 48px;" in WORKSPACE_CSS


def test_mobile_zoom_safety_preserved() -> None:
    # #2532: the Claw request input is the composer textarea itself.
    hero = WORKSPACE_CSS.split('.app-shell[data-state="claw"] .composer textarea', 1)[1].split("}", 1)[0]
    assert "font-size: 16px" in hero


def test_mobile_breakpoint_preserved() -> None:
    assert "@media (max-width: 920px)" in WORKSPACE_CSS


# ── preserved execute/result/artifact frontend contract ──────────────────


def test_execute_and_artifact_flow_contract_unchanged() -> None:
    assert '"/api/claw/manual-intake/execute"' in CLAW_RUN
    assert re.search(r"/\^doc_\[A-Za-z0-9\]\{32\}\$/", CLAW_RUN)
    # B7: renderClawArtifactMeta 본문은 claw-run 모듈에 살고 app.js는
    # 등록부(app.provide("clawRun")) 경유로 연결된다(이중 소유 금지).
    assert "renderClawArtifactMeta" in CLAW_RUN
    assert 'app.provide("clawRun",' in APP
    # #9663 stage 4: the result-card download wiring lives in the run module.
    assert "downloadClawArtifact(docId, fname)" in CLAW_RUN
