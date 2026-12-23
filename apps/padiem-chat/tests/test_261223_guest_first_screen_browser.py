"""#10292: the guest first screen at six widths, two languages, both auth states.

Headless browser measurements only: the real static files are served from a
stubbed API, so nothing here reads the CSS or JS source as text. Every number
below is measured from the live layout.

Pinned contracts:
  * the guest login sentence stays on one line, starts at the greeting's left
    edge and keeps its login button on the same line at 1920 down to 390;
  * the supported-formats panel lists the formats the capability truth accepts
    (its rows are derived from that object) and is never pushed out of its
    window at 1040 or 390;
  * the computer card shows what the card does before its connection state;
  * the Claw menu entry reads "내 PC로 일하기" / "Work on my PC" and fits the
    narrow menu without clipping;
  * before sign-in the voice status text and the voice picker beside it use the
    same sign-in words; after sign-in the old "not connected yet" wording stays;
  * a guest sees no trash entry, a signed-in member keeps it;
  * hovering the composer icons and the login menu arrow shows the same words
    as their accessible names;
  * "Padiem Free" keeps its name and one line says it is a plan grade, without
    model or provider names.
"""
from __future__ import annotations

import json
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import sync_playwright  # noqa: E402

STATIC = Path(__file__).resolve().parents[1] / "static"
WIDTHS = (1920, 1440, 1366, 1280, 1040, 768, 390)
LANGS = ("ko", "en")
SCREEN_MODES = ("guest", "signed")
CLAW_HINT = {"ko": "내 PC로 일하기", "en": "Work on my PC"}
# The chip's visible text and its accessible name (#10292 follow-up).
FORMATS_LABEL = {"ko": ("지원 형식", "지원 형식"), "en": ("Formats", "Supported formats")}
CARD_STATES = ("guest", "checking", "check_failed", "none", "paused", "offline",
               "ready", "preparing")

GUEST = {"ok": True, "ready": True, "authenticated": False, "member_grade": "free",
         "history_ready": False, "project_files_ready": False,
         "shared_login_enabled": True, "shared_session_present": False,
         "session_state": "guest", "model_requires_session": True}
SIGNED = {"ok": True, "ready": True, "authenticated": True,
          "user": {"name": "홍대표", "email": "rep@example.com"},
          "member_grade": "free", "history_ready": True, "project_files_ready": True,
          "shared_login_enabled": True, "shared_session_present": True,
          "session_state": "signed_in", "model_requires_session": True}
DEPLOYMENT = {"ok": True, "projects": True, "history": True,
              "binary_document_attachment_ready": True}
EMPTY_OK = {"ok": True, "list": [], "items": [], "links": [], "projects": [],
            "conversations": [], "providers": [], "credentials": [], "runtime": {}}


def _routes(signed_in: bool) -> dict:
    return {
        "/api/auth/status": SIGNED if signed_in else GUEST,
        "/health": DEPLOYMENT,
        "/api/b66/admin/me": {"ok": True, "state": "not_admin"},
        "/api/admin/session": {"ok": True, "authenticated": True, "role": None,
                               "site_feedback_sites": [],
                               "capabilities": {"chat_admin": False,
                                                "site_feedback_admin": False}},
        "/api/account/model-selection": {"ok": True, "selection": {"tier": "free"},
                                         "restorable_tier": "free"},
        "/api/chat/custom/credential": {"ok": True, "providers": [], "credentials": []},
        "/api/b66/runtime-config": {"ok": True, "runtime": {}},
        "/api/pc/pairings": {"ok": True, "links": []},
    }


class _Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, *args):
        pass

    def _json(self, body):
        raw = json.dumps(body).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        routes = _routes(getattr(self.server, "signed_in", False))
        if path in routes:
            return self._json(routes[path])
        if path.startswith("/api/"):
            return self._json(EMPTY_OK)
        return super().do_GET()


MEASURE = r"""
() => {
  const round = (n) => Math.round(n * 100) / 100;
  const shown = (el) => {
    if (!el) return false;
    const s = getComputedStyle(el);
    if (s.display === "none" || s.visibility === "hidden") return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const box = (el) => {
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return {left: round(r.left), right: round(r.right), top: round(r.top),
            bottom: round(r.bottom), width: round(r.width), height: round(r.height)};
  };
  const lineTops = (el) => {
    const tops = new Set();
    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    const range = document.createRange();
    let node;
    while ((node = walker.nextNode())) {
      if (!node.nodeValue || !node.nodeValue.trim()) continue;
      range.selectNodeContents(node);
      for (const r of range.getClientRects()) {
        if (r.width <= 0 || r.height <= 0) continue;
        tops.add(Math.round(r.top));
      }
    }
    return Array.from(tops).sort((a, b) => a - b);
  };
  const clippedByAncestor = (el) => {
    const hits = [];
    const r = el.getBoundingClientRect();
    let p = el.parentElement;
    while (p) {
      const s = getComputedStyle(p);
      if (["hidden", "clip", "auto", "scroll"].includes(s.overflowX)) {
        const pr = p.getBoundingClientRect();
        if (r.left < pr.left - 1 || r.right > pr.right + 1) {
          hits.push({by: p.id || p.className || p.tagName,
                     left: round(pr.left - r.left), right: round(r.right - pr.right)});
        }
      }
      p = p.parentElement;
    }
    return hits;
  };

  const h1 = document.querySelector("#emptyState h1");
  const hint = document.getElementById("guestLoginHint");
  const hintText = hint ? hint.querySelector("span") : null;
  const hintButton = document.getElementById("guestLoginEntryButton");
  const hintLines = hint ? lineTops(hint) : [];
  const textLines = hintText ? lineTops(hintText) : [];
  const buttonLines = hintButton ? lineTops(hintButton) : [];
  const hintInfo = {
    visible: shown(hint),
    lineCount: hintLines.length,
    textLineCount: textLines.length,
    buttonOnLastTextLine: Boolean(textLines.length && buttonLines.length
      && buttonLines[0] === textLines[textLines.length - 1]),
    leftDeltaFromGreeting: hint && h1
      ? round(hint.getBoundingClientRect().left - h1.getBoundingClientRect().left) : null,
    clip: hint ? clippedByAncestor(hint) : [],
    box: box(hint),
    textBox: box(hintText),
    buttonBox: box(hintButton),
  };

  const toggle = document.getElementById("documentFormatsToggle");
  const panel = document.getElementById("documentFormatsPanel");
  if (toggle && panel && panel.hidden) toggle.click();
  const capabilities = window.PadiemAttachmentCapabilities;
  const language = document.documentElement.lang === "en" ? "en" : "ko";
  const capabilityCopy = capabilities ? capabilities.copy(language) : null;
  const localeText = (key) => window.__padiemLocale?.text?.(key) || "";
  const rows = panel ? Array.from(panel.querySelectorAll("p")) : [];
  const conversation = document.querySelector(".conversation");
  const formatsInfo = {
    open: shown(panel),
    rows: rows.map((row) => row.textContent.trim()),
    rowLines: rows.map((row) => lineTops(row).length),
    expectedRows: capabilityCopy ? [
      `${localeText("attachment-photo")} ${capabilityCopy.imageFormats}`,
      `${localeText("attachment-document")} ${capabilityCopy.documentFormats}`,
    ] : [],
    box: box(panel),
    rowBoxes: rows.map((row) => box(row)),
    clip: panel ? clippedByAncestor(panel) : [],
    insideViewport: panel ? (panel.getBoundingClientRect().left >= 0
      && panel.getBoundingClientRect().right <= document.documentElement.clientWidth) : null,
    insideConversation: panel && conversation
      ? (panel.getBoundingClientRect().left >= conversation.getBoundingClientRect().left - 1
         && panel.getBoundingClientRect().right <= conversation.getBoundingClientRect().right + 1)
      : null,
  };
  if (toggle && panel && !panel.hidden) toggle.click();

  const card = document.getElementById("pcConnectStarter");
  const cardParts = card
    ? Array.from(card.querySelectorAll("strong, small")).map((el) => ({
        text: el.textContent.trim(), localeKey: el.getAttribute("data-locale-key"),
        connects: el.hasAttribute("data-pc-connect-state"),
        box: box(el), clip: clippedByAncestor(el),
      }))
    : [];
  const cardBox = box(card);
  const pcInfo = {
    visible: shown(card),
    parts: cardParts,
    box: cardBox,
    scrollHeight: card ? card.scrollHeight : null,
    clientHeight: card ? card.clientHeight : null,
  };

  const claw = document.getElementById("clawNavButton");
  const clawInfo = {
    modeHint: claw ? (claw.dataset.modeHint || null) : null,
    afterContent: claw ? getComputedStyle(claw, "::after").content : null,
    scrollWidth: claw ? claw.scrollWidth : null,
    clientWidth: claw ? claw.clientWidth : null,
    box: box(claw),
    expectedHint: localeText("nav-claw-hint"),
  };

  const voiceStatus = document.getElementById("voiceStatus");
  const waveform = document.getElementById("voiceWaveformButton");
  const voiceInfo = {
    statusText: voiceStatus ? voiceStatus.textContent.trim() : null,
    waveformName: waveform ? waveform.getAttribute("aria-label") : null,
    signinCopy: localeText("voice-unavailable-signin"),
    wiringCopy: localeText("voice-unavailable-wiring"),
  };

  const trash = document.getElementById("historyTrashToggleButton");
  const trashInfo = {exists: Boolean(trash), visible: shown(trash)};

  const names = {};
  ["attachmentButton", "voiceMicButton", "voiceWaveformButton",
   "profileGuestMenuButton"].forEach((id) => {
    const el = document.getElementById(id);
    names[id] = el ? ({visible: shown(el),
      name: el.getAttribute("aria-label"),
      hover: el.getAttribute("data-padiem-tooltip")}) : null;
  });

  const chip = document.querySelector(".composer-tier-trigger");
  let banner = null;
  let panelText = null;
  if (chip) {
    chip.click();
    const tierPanel = document.getElementById("modePresentationPanel");
    const grade = tierPanel ? tierPanel.querySelector("[data-my-grade]") : null;
    banner = grade ? grade.textContent.trim() : null;
    panelText = tierPanel ? tierPanel.textContent : null;
    chip.click();
  }
  const tierInfo = {
    chipText: chip ? chip.textContent.replace(/\s+/g, " ").trim() : null,
    banner,
    panelText,
  };

  const input = document.getElementById("messageInput");
  const send = document.getElementById("sendButton");
  const composerInfo = {
    inputVisible: shown(input), inputDisabled: input ? input.disabled : null,
    sendVisible: shown(send),
  };

  return {hint: hintInfo, formats: formatsInfo, pc: pcInfo, claw: clawInfo,
          voice: voiceInfo, trash: trashInfo, names, tier: tierInfo,
          composer: composerInfo};
}
"""

HOVER_POINT = r"""
(id) => {
  const el = document.getElementById(id);
  if (!el) return null;
  const r = el.getBoundingClientRect();
  return {x: r.left + r.width / 2, y: r.top + r.height / 2};
}
"""
BUBBLE = r"""
() => {
  const b = document.getElementById("padiem-shared-tooltip");
  if (!b) return null;
  return {state: b.dataset.padiemTooltipState || null, text: b.textContent || ""};
}
"""

CARD_MEASURE = r"""
(states) => {
  const round = (n) => Math.round(n * 100) / 100;
  const box = (el) => {
    const r = el.getBoundingClientRect();
    return {left: round(r.left), right: round(r.right), top: round(r.top),
            bottom: round(r.bottom), width: round(r.width), height: round(r.height)};
  };
  const slots = [
    document.getElementById("pcConnectStarter"),
    document.querySelector('.starter[data-skill="plan"]'),
    document.querySelector(".document-starter-shell"),
    document.getElementById("writingStarterButton"),
  ].filter(Boolean);
  const stateLine = document.querySelector("#pcConnectStarter [data-pc-connect-state]");
  const display = window.PadiemPcConnectionDisplay;
  const toggle = document.getElementById("documentFormatsToggle");
  const shell = document.querySelector(".document-starter-shell");
  const documentCard = shell ? (shell.querySelector(".starter") || shell) : null;
  const measureCards = () => slots.map((slot) => {
    const isShell = slot.classList.contains("document-starter-shell");
    const card = isShell ? (slot.querySelector(".starter") || slot) : slot;
    const targets = [];
    card.querySelectorAll("strong, small").forEach((el) => {
      targets.push({name: "text:" + el.textContent.trim().slice(0, 32), box: box(el)});
    });
    const icon = card.querySelector(".starter-icon");
    if (icon) targets.push({name: "icon", box: box(icon)});
    if (isShell && toggle) targets.push({name: "formats-toggle", box: box(toggle)});
    return {cardBox: box(card), targets};
  });
  const chip = {
    text: toggle ? toggle.textContent.trim() : null,
    aria: toggle ? toggle.getAttribute("aria-label") : null,
    box: toggle ? box(toggle) : null,
    card: documentCard ? box(documentCard) : null,
    cardTargets: documentCard ? Array.from(documentCard.querySelectorAll("strong, small, .starter-icon"))
      .map((el) => ({name: (el.className || el.tagName).toString().slice(0, 24)
        + ":" + el.textContent.trim().slice(0, 24), box: box(el)})) : [],
  };
  const out = {chip, states: {}};
  states.forEach((state) => {
    if (stateLine && display && typeof display.label === "function") {
      stateLine.textContent = display.label(state);
    }
    out.states[state] = {
      label: stateLine ? stateLine.textContent : null,
      cards: measureCards(),
    };
  });
  return out;
}
"""


@pytest.fixture(scope="module")
def first_screen():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    cases = {}
    bubbles = {}
    menu = {}
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            plan = [(auth, lang, width) for auth in SCREEN_MODES for lang in LANGS
                    for width in WIDTHS]
            for auth, lang, width in plan:
                httpd.signed_in = auth == "signed"
                height = 844 if width <= 500 else 900
                ctx = browser.new_context(viewport={"width": width, "height": height},
                                          device_scale_factor=1)
                ctx.add_init_script(
                    "if (location.protocol === 'http:' || location.protocol === 'https:')"
                    " { window.localStorage.setItem('padiem.chat.locale', "
                    + ("'en'); }" if lang == "en" else "'ko'); }"))
                page = ctx.new_page()
                errors = []
                page.on("pageerror", lambda err: errors.append(str(err)))
                page.goto(f"http://127.0.0.1:{port}/index.html", wait_until="load",
                          timeout=45000)
                page.wait_for_timeout(2200)
                measured = page.evaluate(MEASURE)
                measured["cards"] = page.evaluate(CARD_MEASURE, list(CARD_STATES))
                measured["pageErrors"] = errors
                cases[(auth, lang, width)] = measured
                if auth == "guest" and width == 1440:
                    hovered = {}
                    for icon in ("attachmentButton", "voiceMicButton",
                                 "voiceWaveformButton", "profileGuestMenuButton"):
                        point = page.evaluate(HOVER_POINT, icon)
                        if not point:
                            continue
                        page.mouse.move(point["x"], point["y"])
                        page.wait_for_timeout(220)
                        hovered[icon] = page.evaluate(BUBBLE)
                        page.mouse.move(2, 2)
                        page.wait_for_timeout(120)
                    bubbles[lang] = hovered
                if auth == "guest" and width == 390 and lang == "ko":
                    button = page.locator("#mobileMenu")
                    if button.count():
                        button.click(timeout=3000)
                        page.wait_for_timeout(450)
                        menu[lang] = page.evaluate(
                            "() => { const b = document.getElementById('clawNavButton');"
                            " if (!b) return null; const r = b.getBoundingClientRect();"
                            " return {left: r.left, right: r.right, width: r.width,"
                            " scrollWidth: b.scrollWidth, clientWidth: b.clientWidth,"
                            " hint: b.dataset.modeHint || null}; }")
                ctx.close()
            browser.close()
    finally:
        httpd.shutdown()
    return {"cases": cases, "bubbles": bubbles, "menu": menu}


def test_guest_login_sentence_stays_one_line_and_starts_with_the_greeting(first_screen):
    cases = first_screen["cases"]
    for (auth, lang, width), data in cases.items():
        if auth != "guest":
            continue
        hint = data["hint"]
        where = f"{lang}-{width}"
        assert hint["visible"] is True, where
        assert hint["lineCount"] == 1, (where, hint)
        assert hint["textLineCount"] == 1, (where, hint)
        assert hint["buttonOnLastTextLine"] is True, (where, hint)
        assert abs(hint["leftDeltaFromGreeting"]) <= 1, (where, hint["leftDeltaFromGreeting"])
        assert hint["clip"] == [], (where, hint["clip"])
        assert hint["box"]["left"] >= 0 and hint["textBox"]["left"] >= hint["box"]["left"] - 1, where
        assert data["pageErrors"] == [], (where, data["pageErrors"])


def test_signed_first_screen_does_not_show_the_guest_hint(first_screen):
    for (auth, lang, width), data in first_screen["cases"].items():
        if auth == "signed":
            assert data["hint"]["visible"] is False, (lang, width)


def test_formats_panel_lists_the_accepted_formats_and_is_not_clipped(first_screen):
    for (auth, lang, width), data in first_screen["cases"].items():
        if auth != "guest":
            continue
        formats = data["formats"]
        where = f"{lang}-{width}"
        assert formats["open"] is True, where
        assert formats["rows"] == formats["expectedRows"], (where, formats["rows"],
                                                           formats["expectedRows"])
        assert len(formats["rows"]) == 2, where
        assert formats["clip"] == [], (where, formats["clip"])
        assert formats["insideViewport"] is True, (where, formats["box"])
        assert formats["insideConversation"] is True, (where, formats["box"])
        for row_box in formats["rowBoxes"]:
            assert row_box["left"] >= formats["box"]["left"], where
            assert row_box["right"] <= formats["box"]["right"] + 1, where


def test_computer_card_shows_its_purpose_before_the_connection_state(first_screen):
    for (auth, lang, width), data in first_screen["cases"].items():
        if auth != "guest" or width not in (1920, 1040, 390):
            continue
        pc = data["pc"]
        where = f"{lang}-{width}"
        assert pc["visible"] is True, where
        parts = pc["parts"]
        assert len(parts) == 3, (where, parts)
        purpose, state = parts[1], parts[2]
        assert purpose["localeKey"] == "pc-connect-purpose", (where, purpose)
        assert purpose["connects"] is False and state["connects"] is True, (where, parts)
        assert pc["scrollHeight"] <= pc["clientHeight"] + 1, (where, pc)
        for part in parts:
            assert part["clip"] == [], (where, part)
            assert part["box"]["left"] >= pc["box"]["left"] - 1, (where, part)
            assert part["box"]["right"] <= pc["box"]["right"] + 1, (where, part)


def test_claw_menu_entry_names_the_pc_and_fits_the_narrow_menu(first_screen):
    for (auth, lang, width), data in first_screen["cases"].items():
        if auth != "guest":
            continue
        claw = data["claw"]
        assert claw["modeHint"] == CLAW_HINT[lang], (lang, width, claw)
        assert claw["expectedHint"] == CLAW_HINT[lang], (lang, width, claw)
        assert claw["scrollWidth"] <= claw["clientWidth"], (lang, width, claw)
    narrow = first_screen["menu"].get("ko")
    assert narrow, "the phone menu did not open"
    assert narrow["hint"], narrow
    assert narrow["left"] >= 0 and narrow["right"] <= 390, narrow
    assert narrow["scrollWidth"] <= narrow["clientWidth"], narrow


def test_voice_guidance_matches_before_and_after_sign_in(first_screen):
    for (auth, lang, width), data in first_screen["cases"].items():
        if not (width == 1440 or width == 390 or (lang == "en" and width == 1040)):
            continue
        voice = data["voice"]
        if auth == "guest":
            assert voice["statusText"] == voice["signinCopy"], (lang, width, voice)
            assert voice["waveformName"] == voice["signinCopy"], (lang, width, voice)
        else:
            assert voice["statusText"] == voice["wiringCopy"], (lang, width, voice)
            assert voice["waveformName"] == voice["wiringCopy"], (lang, width, voice)


def test_guest_sees_no_trash_entry_and_member_keeps_it(first_screen):
    for (auth, lang, width), data in first_screen["cases"].items():
        trash = data["trash"]
        assert trash["exists"] is True, (auth, width)
        if auth == "guest":
            assert trash["visible"] is False, (lang, width)
        else:
            assert trash["visible"] is True, (lang, width)


def test_hover_names_repeat_the_accessible_names(first_screen):
    cases = first_screen["cases"]
    for lang in ("ko", "en"):
        data = cases[("guest", lang, 1440)]
        for icon, entry in data["names"].items():
            assert entry and entry["visible"] is True, (lang, icon)
            assert entry["name"], (lang, icon)
            assert entry["hover"] == entry["name"], (lang, icon, entry)
        bubble = first_screen["bubbles"][lang]
        for icon, entry in data["names"].items():
            assert bubble.get(icon) == {"state": "visible", "text": entry["name"]}, (lang, icon, bubble)


def test_tier_chip_keeps_its_name_and_says_it_is_a_plan_grade(first_screen):
    for lang in ("ko", "en"):
        tier = first_screen["cases"][("guest", lang, 1440)]["tier"]
        assert "Padiem Free" in tier["chipText"], (lang, tier)
        assert tier["banner"] and "Padiem Free" in tier["banner"], (lang, tier)
        if lang == "ko":
            assert "요금 등급" in tier["banner"], tier
        else:
            assert "plan grade" in tier["banner"], tier
        for banned in ("GPT", "Claude", "Gemini", "OpenAI", "Anthropic", "Llama"):
            assert banned not in tier["banner"], (lang, banned, tier)


def test_guest_composer_stays_usable_and_send_opens_the_login_window():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    httpd.signed_in = False
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto(f"http://127.0.0.1:{port}/index.html", wait_until="load",
                      timeout=45000)
            page.wait_for_timeout(2800)
            composer = page.evaluate(MEASURE)["composer"]
            assert composer["inputVisible"] is True and composer["inputDisabled"] is False
            assert composer["sendVisible"] is True
            page.fill("#messageInput", "안녕하세요")
            page.wait_for_timeout(150)
            page.click("#sendButton")
            page.wait_for_timeout(1200)
            assert page.evaluate(
                "() => { const d = document.getElementById('authDialog');"
                " return Boolean(d) && d.open === true; }") is True
            browser.close()
    finally:
        httpd.shutdown()


def _overlap(first, second):
    width = min(first["right"], second["right"]) - max(first["left"], second["left"])
    height = min(first["bottom"], second["bottom"]) - max(first["top"], second["top"])
    return width > 1 and height > 1


def test_starter_cards_keep_text_and_controls_inside_and_equal_heights(first_screen):
    problems = []
    checked = 0
    for (auth, lang, width), data in first_screen["cases"].items():
        measured = data["cards"]
        for state in CARD_STATES:
            entry = measured["states"][state]
            where = f"{auth}-{lang}-{width}-{state}"
            cards = entry["cards"]
            assert len(cards) == 4, (where, len(cards))
            checked += 1
            for index, card in enumerate(cards):
                frame = card["cardBox"]
                targets = card["targets"]
                assert targets, where
                for target in targets:
                    body = target["box"]
                    if (body["left"] < frame["left"] - 1
                            or body["right"] > frame["right"] + 1
                            or body["top"] < frame["top"] - 1
                            or body["bottom"] > frame["bottom"] + 1):
                        problems.append((where, index, target["name"], "outside",
                                         body, frame))
                for i in range(len(targets)):
                    for j in range(i + 1, len(targets)):
                        if _overlap(targets[i]["box"], targets[j]["box"]):
                            problems.append((where, index, targets[i]["name"],
                                             targets[j]["name"]))
            rows = {}
            for card in cards:
                rows.setdefault(round(card["cardBox"]["top"]), []).append(card["cardBox"])
            for row in rows.values():
                heights = [box["height"] for box in row]
                if max(heights) - min(heights) > 1:
                    problems.append((where, "row-heights", heights))
    assert problems == [], problems[:12]
    assert checked == len(SCREEN_MODES) * len(LANGS) * len(WIDTHS) * len(CARD_STATES)


def test_formats_chip_says_formats_and_clears_the_document_icon(first_screen):
    for (auth, lang, width), data in first_screen["cases"].items():
        chip = data["cards"]["chip"]
        visible, accessible = FORMATS_LABEL[lang]
        where = f"{auth}-{lang}-{width}"
        assert chip["text"] == visible, (where, chip)
        assert chip["aria"] == accessible, (where, chip)
        frame = chip["card"]
        box = chip["box"]
        assert box["left"] >= frame["left"] - 1 and box["right"] <= frame["right"] + 1, (where, chip)
        assert box["top"] >= frame["top"] - 1 and box["bottom"] <= frame["bottom"] + 1, (where, chip)
        for target in chip["cardTargets"]:
            assert not _overlap(box, target["box"]), (where, target, box)
