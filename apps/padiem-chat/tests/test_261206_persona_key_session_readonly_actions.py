"""키 세션 계정 탭의 화면 계약 — 비활성 세 단추, 한 줄 안내, 서버가 그대로 권위.

서버 응답의 `persona_key_session` 불린 하나만 읽는다. 키 원본·접두·라벨은 화면에
오지 않는다(test_9377 이 서버 쪽을 지킨다).
"""
from pathlib import Path

import locale_bundle

STATIC = Path(__file__).resolve().parents[1] / "static"
INDEX = (STATIC / "index.html").read_text(encoding="utf-8")
AUTH = (STATIC / "chat-auth-module.js").read_text(encoding="utf-8")
ACCOUNT = (STATIC / "chat-account-module.js").read_text(encoding="utf-8")

KO = "AI 고객 키로 들어온 세션에서는 쓸 수 없어요."
EN = "Not available in an AI customer key session."


def test_the_notice_sits_under_the_three_buttons_it_explains():
    password = INDEX.index('id="accountPasswordActions"')
    delete = INDEX.index('id="accountDeleteActions"')
    notice = INDEX.index('id="accountPersonaKeyNotice"')
    assert password < delete < notice
    # 안내와 세 단추 사이에 다른 단추가 끼지 않는다: 바로 아래 한 줄이다.
    between = INDEX[delete:notice]
    assert between.count("<button") == 2
    notice_tag = INDEX[notice - len('<p class="settings-label" '):notice + 120]
    assert "hidden" in notice_tag and 'role="note"' in notice_tag
    assert 'data-locale-key="account-persona-key-notice"' in notice_tag


def test_both_locales_carry_the_exact_one_line_sentence():
    ko = locale_bundle.keys("ko")
    en = locale_bundle.keys("en")
    assert ko["account-persona-key-notice"] == KO
    assert en["account-persona-key-notice"] == EN
    # 하네스가 읽는 병합 스냅샷도 같은 문장이어야 한다.
    fixture = (Path(__file__).resolve().parent / "fixtures" / "locale_merged.js").read_text(encoding="utf-8")
    assert KO in fixture and EN in fixture


def test_the_gate_reads_the_boolean_and_disables_the_same_three_buttons():
    assert 'const ACCOUNT_ACTION_BUTTON_IDS = ["passwordChangeOpen", "accountDeleteOpen", "accountSharedDeleteOpen"];' in AUTH
    assert 'deps.authState.persona_key_session === true' in AUTH
    assert "button.disabled = disabled;" in AUTH
    assert 'button.setAttribute("aria-disabled", disabled ? "true" : "false");' in AUTH
    # 키 식별자·접두·라벨은 화면 판정에 쓰지 않는다.
    assert "persona_key_id" not in AUTH and "persona_key_id" not in ACCOUNT
    # 단추가 눌려도 확인 단계를 열지 않는다(요청은 더 나아가지 않는다).
    assert "function personaKeySession()" in ACCOUNT
    assert "if (!passwordChangeDialog || personaKeySession()) return;" in ACCOUNT
    assert "if (!deps.accountDeleteConfirm || personaKeySession()) return;" in ACCOUNT
    assert "if (!accountSharedDeleteConfirm || personaKeySession()) return;" in ACCOUNT
