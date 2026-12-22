# #8060: shipped reads live in _support; assertions stay here.
from _support.locale_stream_library_source import (
    app_js, index_html, library_harness_js, library_js, locale_source as _source_locale, read as _source_read,
    streaming_module_js, strict_deps_js, util_tools_js,
)

from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[3]
STATIC = ROOT / "apps" / "padiem-chat" / "static"
KOREAN = re.compile(r"[\uac00-\ud7a3]")


def read(name: str) -> str:
    return _source_read(name)


def locale_keys(source: str, start: str, end: str) -> set[str]:
    left = source.index(start)
    right = source.index(end, left + len(start))
    block = source[left:right]
    return set(re.findall(r'"([^"]+)":', block))


def test_locale_dictionary_has_exact_ko_en_key_parity():
    source = _source_locale()
    ko = locale_keys(source, "ko: {", "en: {")
    en = locale_keys(source, "en: {", "\n    }")

    assert ko == en
    assert len(ko) >= 294


def test_static_locale_bindings_reference_declared_keys():
    locale_source = _source_locale()
    keys = locale_keys(locale_source, "ko: {", "en: {")
    html = read("index.html")

    attributes = (
        "data-locale-key",
        "data-locale-aria-label",
        "data-locale-placeholder",
        "data-locale-title",
        "data-locale-alt",
        "data-locale-content",
    )
    referenced: set[str] = set()
    for attribute in attributes:
        referenced.update(re.findall(rf'{re.escape(attribute)}="([^"]+)"', html))

    assert referenced
    assert referenced <= keys


def test_app_runtime_copy_does_not_hardcode_korean_user_text():
    app = read("app.js")
    app = "\\n".join(line for line in app.splitlines() if not line.lstrip().startswith("//"))
    offending = [
        (line_no, line.strip())
        for line_no, line in enumerate(app.splitlines(), start=1)
        if KOREAN.search(line)
    ]
    assert offending == []


def test_static_korean_copy_uses_declared_or_selector_locale_contract():
    html = read("index.html")
    locale = _source_locale()
    assert '["#attachmentButton span:last-child", "file"]' in locale
    assert '[".starter:nth-child(3) strong", "document-title"]' in locale
    assert '[".starter-grid", "aria-label", "starter-grid"]' in locale
    # The live bootstrap has no stale .claw-chips binding (the removed intake
    # form); the regenerated fixture must describe the real file.
    assert '[".claw-chips", "aria-label", "claw-actions-aria"]' not in locale
    assert "#webSearchButton" not in locale
    assert "#deepResearchButton" not in locale
    assert 'id="webSearchButton"' not in html
    assert 'id="deepResearchButton"' not in html
    assert '<div class="starter-grid" aria-label="추천 질문">' in html

def test_runtime_translation_calls_reference_declared_keys():
    locale_source = _source_locale()
    keys = locale_keys(locale_source, "ko: {", "en: {")
    app = read("app.js")

    runtime_keys = set(re.findall(r'\b(?:uiT|clawT)\("([^"]+)"', app))
    assert runtime_keys
    assert runtime_keys <= keys


def test_explicit_locale_preference_uses_url_and_remembers_only_a_pick():
    locale = _source_locale()

    assert 'url.searchParams.set("lang", lang)' in locale
    assert 'chosenLocale = preferredLocale();' in locale
    assert 'apply(chosenLocale || "ko", false);' in locale
    assert 'const LOCALE_STORAGE_KEY = "padiem.chat.locale";' in locale
    assert 'if (lang === "en") window.localStorage.setItem(LOCALE_STORAGE_KEY, "en");' in locale
    assert 'else window.localStorage.setItem(LOCALE_STORAGE_KEY, "ko");' in locale
    assert 'window.localStorage.setItem(LOCALE_STORAGE_KEY, lang);' not in locale
    writes = re.findall(
        r'window\.localStorage\.setItem\(LOCALE_STORAGE_KEY,\s*"([^"]*)"\)', locale)
    assert writes == ["en", "ko"]
    assert "sessionStorage" not in locale
    assert "document.cookie" not in locale
    # URL ?lang= is page-only: the storage write sits only in the picker's
    # persist branch after chosenLocale is set.
    persist = locale.split("if (persist) {", 1)[1].split("}", 1)[0]
    assert "writeStoredLocale(locale);" in persist
    assert locale.count("writeStoredLocale(locale);") == 1



def test_hwp_upload_guidance_has_korean_and_english_locale_entries():
    locale = _source_locale()
    ko = locale[locale.index("ko: {"):locale.index("en: {")]
    en = locale[locale.index("en: {"):]
    # #6126: the legacy-HWP answer is the save-as instruction plus the three
    # HWPX steps, in both languages.
    assert '"hwp-legacy-guidance": "한글에서 ‘다른 이름으로 저장 → HWPX’로 저장한 뒤 다시 올려 주세요."' in ko
    assert '"hwp-legacy-steps": "HWPX로 저장하기: ① 한글에서 문서를 열고 ② 파일 - 다른 이름으로 저장을 고른 뒤 ③ 파일 형식을 HWPX로 정해 저장하세요."' in ko
    assert '"hwp-legacy-guidance": "Save the file as HWPX in Hangul (‘Save As’), then upload it again."' in en
    assert '"hwp-legacy-steps": "How to save as HWPX: 1) open the document in Hangul 2) choose File - Save As 3) set the file type to HWPX and save."' in en
    # #7216 R5 A7: readDocumentFile/hwpLegacyGuidance live in chat-core-module.js.
    app_and_core = read("app.js") + read("chat-core-module.js")
    assert 'new Error(uiT("hwp-legacy-guidance"))' in app_and_core
    assert 'hwpLegacyGuidance()' in app_and_core
