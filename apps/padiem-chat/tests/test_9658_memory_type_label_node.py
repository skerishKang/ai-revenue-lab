"""#9658: the saved-memory card names its type from the locale and shows the stored code otherwise.

The card meta line used to tell "the locale has no label" by comparing the answer with one
English sentence, which could not catch another language's fallback text. It now reads the label
through the core module's uiT, which answers with the key itself when the locale has no text
for it. These tests run the shipped core and memory modules in Node with the shipped Claw
locale (no browser) and read the meta line of the rendered card:

* each type the locale knows is shown with its label, in Korean and in English;
* a type the locale does not know is shown as the stored code, never as a fallback sentence;
* a card without a type shows an empty label, as before;
* a page without the locale module shows the stored code;
* a fallback sentence in another language, from a lookup that does not know the key, never reaches
  the card (the old check compared with one English sentence only);
* the shipped sources keep the contract behind that: no fallback-sentence comparison in the
  memory module, the locale lookup echoes the key, and uiT answers with the key once (asked
  through _support so this file does not assert on raw static text).

The Node process has a timeout.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from _support.memory_type_label_source import (
    core_ui_t_return_key_count,
    locale_lookup_present,
    memory_module_has_fallback_sentence,
)

STATIC = Path(__file__).resolve().parents[1] / "static"
NODE = shutil.which("node")
CREATED = "2026-01-01T00:00:00Z"
TYPES = ["customer_contact_candidate", "preference", "response_style", "work", "unknown_kind", None]
OTHER_FALLBACK = "상태를 바꾸지 못했습니다. 다시 시도해 주세요."

SCRIPT = r'''
const fs = require("fs");
const vm = require("vm");
const [staticDir, lang, typesJson, variant] = process.argv.slice(1);
function makeElement(tag) {
  return {
    tagName: String(tag).toUpperCase(), className: "", textContent: "", dataset: {}, children: [],
    append(...nodes) { this.children.push(...nodes); },
    addEventListener() {},
  };
}
const sandbox = { console, JSON, Object, Array, Set, Map, String, Promise, Error };
sandbox.window = sandbox;
sandbox.document = { createElement: makeElement, getElementById: () => null };
vm.createContext(sandbox);
const load = (name) => vm.runInContext(fs.readFileSync(staticDir + "/" + name, "utf8"), sandbox, { filename: name });
load("locale-claw.js");
if (lang !== "none") {
  const groups = sandbox.window.PadiemLocaleGroups;
  const labels = { ko: Object.assign({}, groups.claw.ko), en: Object.assign({}, groups.claw.en) };
  // The same lookup locale.js does: the language, then Korean, then the key itself.
  sandbox.window.__padiemLocale = { text: (key) => labels[lang][key] || labels.ko[key] || key };
}
load("chat-core-module.js");
load("chat-memory-render-module.js");
load("chat-memory-module.js");
const core = sandbox.window.PadiemChatCoreModule.create({ clawFallbackCopy: {} });
// "other": a clawT whose fallback for an unknown key is a sentence in another language.
const clawT = variant === "other" ? () => "상태를 바꾸지 못했습니다. 다시 시도해 주세요." : core.clawT;
const memory = sandbox.window.PadiemChatMemoryModule.create({ uiT: core.uiT, clawT });
const metas = JSON.parse(typesJson).map((type) => {
  const card = memory.renderApprovedMemoryCard({
    memory_id: "m1", memory_type: type, name: "name", note: "", status: "approved", created_at: "2026-01-01T00:00:00Z" });
  return card.children.find((child) => child.className === "claw-approved-card-meta").textContent;
});
process.stdout.write(JSON.stringify(metas));
'''


def _metas(lang: str, variant: str = "") -> list[str]:
    result = subprocess.run(
        [NODE, "-e", SCRIPT, str(STATIC), lang, json.dumps(TYPES), variant],
        capture_output=True, text=True, encoding="utf-8", timeout=60, check=False)  # tier-limit-keep: 4 시험 한 번이 끝나는 조건(제한 시간)
    assert result.returncode == 0, result.stderr[-600:]
    return json.loads(result.stdout)


pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")


def test_each_known_type_is_shown_with_its_korean_label():
    assert _metas("ko") == [
        f"거래처 후보 · {CREATED}", f"직접 말한 선호 · {CREATED}", f"원하는 답변 방식 · {CREATED}",
        f"직접 말한 업무 · {CREATED}", f"unknown_kind · {CREATED}", f" · {CREATED}"]


def test_each_known_type_is_shown_with_its_english_label():
    assert _metas("en") == [
        f"Counterparty candidate · {CREATED}", f"Stated preference · {CREATED}",
        f"Requested response style · {CREATED}", f"Stated work · {CREATED}",
        f"unknown_kind · {CREATED}", f" · {CREATED}"]


def test_a_page_without_the_locale_module_shows_the_stored_codes():
    assert _metas("none") == [
        f"customer_contact_candidate · {CREATED}", f"preference · {CREATED}",
        f"response_style · {CREATED}", f"work · {CREATED}", f"unknown_kind · {CREATED}", f" · {CREATED}"]


def test_no_shown_line_carries_the_fallback_sentence():
    for lang in ("ko", "en", "none"):
        assert not [line for line in _metas(lang) if "Unable to update" in line], lang


def test_a_fallback_sentence_in_another_language_never_reaches_the_card():
    for lang in ("ko", "en", "none"):
        assert _metas(lang, "other") == _metas(lang), lang
        assert not [line for line in _metas(lang, "other") if OTHER_FALLBACK in line], lang


def test_the_module_no_longer_compares_with_a_fallback_sentence_and_the_lookup_still_echoes_the_key():
    # Source reads live in _support (#9743 ratchet): same three answers, asked there.
    assert memory_module_has_fallback_sentence() is False
    # The card relies on this contract of the shipped lookup: a missing label answers with the key.
    assert locale_lookup_present() is True
    assert core_ui_t_return_key_count() == 1
