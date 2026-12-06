"""키 세션 계정 탭의 화면 계약 — 비활성 세 단추, 그 아래 한 줄 안내.

동작(비활성·클릭 무요청)은 `_r5_auth_module_harness` 로 실행해 관찰하고
(test_9482), 여기서는 실제 index.html 의 요소 순서와 두 언어 문구만 파싱해 본다.
원문 글자 단언이 아니라 파싱 결과를 비교한다(구조 수치 래칫).
"""
from html.parser import HTMLParser
from pathlib import Path

import locale_bundle

STATIC = Path(__file__).resolve().parents[1] / "static"
INDEX = STATIC / "index.html"

PASSWORD_ID = "accountPasswordActions"
DELETE_ID = "accountDeleteActions"
NOTICE_ID = "accountPersonaKeyNotice"
BUTTON_TAG = "button"
NOTE_ROLE = "note"
ROLE_ATTR = "role"
LOCALE_ATTR = "data-locale-key"
HIDDEN_ATTR = "hidden"
NOTICE_KEY = "account-persona-key-notice"
KO_LANG = "ko"
EN_LANG = "en"

KO_COPY = "AI 고객 키로 들어온 세션에서는 쓸 수 없어요."
EN_COPY = "Not available in an AI customer key session."


class _AccountActions(HTMLParser):
    """세 요소의 등장 순서와 그 사이 단추, 안내의 속성만 모은다."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.events: list[str] = []
        self.attrs: dict[str, dict[str, str]] = {}

    def handle_starttag(self, tag, attrs):
        values = {name: value or "" for name, value in attrs}
        element_id = values.get("id", "")
        if element_id:
            self.attrs.setdefault(element_id, values)
            self.events.append(element_id)
        if tag == BUTTON_TAG:
            self.events.append(BUTTON_TAG)


def _account_actions() -> _AccountActions:
    parser = _AccountActions()
    parser.feed(INDEX.read_text(encoding="utf-8"))
    return parser


def test_the_notice_sits_under_the_three_buttons_it_explains():
    page = _account_actions()
    password = page.events.index(PASSWORD_ID)
    delete = page.events.index(DELETE_ID)
    notice = page.events.index(NOTICE_ID)
    assert password < delete < notice
    # 두 단추 묶음(비밀번호 변경 1 + 탈퇴 2) 다음에 곧바로 안내가 온다.
    assert page.events[delete:notice].count(BUTTON_TAG) == 2
    notice_attrs = page.attrs[NOTICE_ID]
    assert notice_attrs[ROLE_ATTR] == NOTE_ROLE
    assert notice_attrs[LOCALE_ATTR] == NOTICE_KEY
    assert HIDDEN_ATTR in notice_attrs
    assert NOTICE_KEY in locale_bundle.keys(KO_LANG)


def test_both_locales_carry_the_exact_one_line_sentence():
    assert locale_bundle.keys(KO_LANG)[NOTICE_KEY] == KO_COPY
    assert locale_bundle.keys(EN_LANG)[NOTICE_KEY] == EN_COPY
