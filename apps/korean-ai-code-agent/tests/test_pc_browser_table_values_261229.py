"""PC browser table reading keeps repeated values, empty cells and header rows."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

_LOCAL_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_LOCAL_SRC) not in sys.path:
    sys.path.insert(0, str(_LOCAL_SRC))

from kagent.pc_browser_tools import PcBrowserSession

URL = "https://example.com/table"


@pytest.fixture(autouse=True)
def owned_output(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))


class Browser:
    def __init__(self, body: str, *, title: str = "과일 재고", url: str = URL):
        self.snapshot = (
            f"### Page\n- Page URL: {url}\n- Page Title: {title}\n"
            f"### Snapshot\n```yaml\n{body}\n```"
        )

    def call_tool(self, name, arguments=None):
        return {"content": [{"type": "text", "text": self.snapshot}]}

    def close(self):
        pass


def read_body(body: str, *, title: str = "과일 재고") -> dict:
    session = PcBrowserSession(Browser(body, title=title))
    session.open(URL)
    return session.read()


def test_worktree_kagent_source_is_loaded():
    from kagent import pc_browser_tools
    assert Path(pc_browser_tools.__file__).resolve() == (
        Path(__file__).resolve().parents[1] / "src" / "kagent" / "pc_browser_tools.py"
    )


FRUIT_TABLE = """\
- generic [active] [ref=e1]:
  - heading "과일 재고" [level=1] [ref=e2]
  - table [ref=e3]:
    - rowgroup [ref=e4]:
      - row [ref=e5]:
        - columnheader "품목" [ref=e6]
        - columnheader "수량" [ref=e7]
      - row [ref=e8]:
        - cell "사과" [ref=e9]
        - cell "5" [ref=e10]
      - row [ref=e11]:
        - cell "배" [ref=e12]
        - cell "5" [ref=e13]
      - row [ref=e14]:
        - cell "감" [ref=e15]
        - cell "3" [ref=e16]
      - row [ref=e17]:
        - cell "귤" [ref=e18]
        - cell "5" [ref=e19]
"""


def test_fruit_table_keeps_each_repeated_quantity_in_its_row():
    result = read_body(FRUIT_TABLE)
    assert result["text"].splitlines() == [
        "과일 재고",
        "품목 | 수량",
        "사과 | 5",
        "배 | 5",
        "감 | 3",
        "귤 | 5",
    ]


COMPLEX_TABLE = """\
- heading "재고" [level=1] [ref=e1]
- table [ref=e2]:
  - rowgroup [ref=e3]:
    - row [ref=e4]:
      - columnheader "품목" [ref=e5]
      - columnheader "수량" [ref=e6]
      - columnheader "비고" [ref=e7]
    - row [ref=e8]:
      - cell "사과" [ref=e9]
      - cell "5" [ref=e10]
      - cell [ref=e11]
    - row [ref=e12]:
      - cell "배" [ref=e13]
      - cell [ref=e14]:
        - link "5" [ref=e15] [cursor=pointer]:
          - /url: https://example.com/pear
      - cell [ref=e16]:
        - button "담기" [ref=e17]
    - row [ref=e18]:
      - cell "감" [ref=e19]
      - cell "3" [ref=e20]
      - cell [ref=e21]
- table [ref=e22]:
  - rowgroup [ref=e23]:
    - row [ref=e24]:
      - cell "귤" [ref=e25]
      - cell "5" [ref=e26]
    - row [ref=e27]:
      - cell "귤" [ref=e28]
      - cell "5" [ref=e29]
"""


def test_table_keeps_empty_cells_headers_links_buttons_and_two_tables():
    result = read_body(COMPLEX_TABLE, title="재고")
    assert result["text"].splitlines() == [
        "재고",
        "품목 | 수량 | 비고",
        "사과 | 5 | ",
        "배 | 5 | 담기",
        "감 | 3 | ",
        "귤 | 5",
        "귤 | 5",
    ]
    assert result["links"] == [
        {"name": "5", "url": "https://example.com/pear"},
    ]


def test_non_table_same_sentence_at_two_places_is_kept_twice():
    result = read_body(
        '- paragraph [ref=e1]: 같은 문장\n- paragraph [ref=e2]: 같은 문장\n',
        title="글",
    )
    assert result["text"].splitlines() == ["같은 문장", "같은 문장"]


def test_parent_and_child_with_same_text_appear_once():
    result = read_body(
        '- article "기사" [ref=e1]:\n'
        '  - heading "기사" [level=2] [ref=e2]\n'
        '  - paragraph [ref=e3]: 내용\n',
        title="글",
    )
    assert result["text"].splitlines() == ["기사", "내용"]


def test_same_element_name_and_text_overlap_appears_once():
    result = read_body(
        '- group "라벨" [ref=e1]: 라벨\n',
        title="글",
    )
    assert result["text"].splitlines() == ["라벨"]


def test_form_values_and_password_are_not_exported_from_text_or_table():
    result = read_body(
        '- heading "로그인" [level=1] [ref=e1]\n'
        '- textbox "검색" [ref=e2]: 비밀검색값\n'
        '- textbox "비밀번호" [ref=e3]: secret-pw\n'
        '- table [ref=e4]:\n'
        '  - rowgroup [ref=e5]:\n'
        '    - row [ref=e6]:\n'
        '      - cell "사과" [ref=e7]\n'
        '      - cell "5" [ref=e8]\n'
        '      - cell [ref=e9]:\n'
        '        - textbox "수량입력" [ref=e10]: 숨은값\n',
        title="로그인",
    )
    assert result["text"].splitlines() == ["로그인", "사과 | 5 | "]
    encoded = json.dumps(result, ensure_ascii=False)
    for secret in ("비밀검색값", "secret-pw", "숨은값"):
        assert secret not in encoded


def test_table_input_value_and_containing_names_are_not_exported():
    result = read_body(
        '- table [ref=e1]:\n'
        '  - rowgroup [ref=e2]:\n'
        '    - row [ref=e3]:\n'
        '      - cell "비번" [ref=e4]\n'
        '      - cell [ref=e5]:\n'
        '        - textbox "비밀번호" [ref=e6]:\n'
        '          - /placeholder: 입력\n'
        '          - text: SECRETVAL\n'
        '    - row "비번 SECRET" [ref=e7]:\n'
        '      - cell "비번" [ref=e8]\n'
        '      - cell "SECRET" [ref=e9]:\n'
        '        - textbox "비밀번호" [ref=e10]: SECRET\n',
        title="표",
    )
    assert result["text"].splitlines() == ["비번 | ", "비번 | "]
    encoded = json.dumps(result, ensure_ascii=False)
    assert "SECRETVAL" not in encoded
    assert "SECRET" not in encoded


def test_searchbox_and_spinbutton_keep_names_without_values():
    result = read_body(
        '- searchbox "검색" [ref=e1]: SECRETVAL\n'
        '- spinbutton "수량" [ref=e2]: "777"\n'
        '- generic "검색" [ref=e3]:\n'
        '  - searchbox "검색" [ref=e4]: SECRETVAL\n'
        '- searchbox [ref=e5]: UNLABELEDSECRET\n',
        title="입력",
    )
    assert result["text"].splitlines() == ["검색", "수량", "검색"]
    encoded = json.dumps(result, ensure_ascii=False)
    assert "SECRETVAL" not in encoded
    assert "777" not in encoded
    assert "UNLABELEDSECRET" not in encoded


def test_link_keeps_inner_heading_and_paragraph_but_not_own_name():
    result = read_body(
        '- link "큰 제목 짧은 설명" [ref=e1]:\n'
        '  - /url: https://a.b/\n'
        '  - heading "큰 제목" [level=3] [ref=e2]\n'
        '  - paragraph [ref=e3]: 짧은 설명\n',
        title="링크",
    )
    assert result["text"].splitlines() == ["큰 제목", "짧은 설명"]


def test_button_and_tab_keep_inner_text_but_not_own_name():
    result = read_body(
        '- button "단추 제목 단추 설명" [ref=e1]:\n'
        '  - heading "단추 제목" [level=3] [ref=e2]\n'
        '  - paragraph [ref=e3]: 단추 설명\n'
        '- tab "재고 3건" [ref=e4]:\n'
        '  - generic [ref=e5]: 재고\n'
        '  - generic [ref=e6]: 3건\n',
        title="탭",
    )
    assert result["text"].splitlines() == [
        "단추 제목", "단추 설명", "재고", "3건",
    ]


def test_nested_table_rows_are_separate_lines_and_outer_cell_text_kept():
    result = read_body(
        '- table [ref=e1]:\n'
        '  - rowgroup [ref=e2]:\n'
        '    - row [ref=e3]:\n'
        '      - cell "바깥 글" [ref=e4]\n'
        '      - cell [ref=e5]:\n'
        '        - table [ref=e6]:\n'
        '          - rowgroup [ref=e7]:\n'
        '            - row [ref=e8]:\n'
        '              - cell "사과" [ref=e9]\n'
        '              - cell "5" [ref=e10]\n'
        '            - row [ref=e11]:\n'
        '              - cell "배" [ref=e12]\n'
        '              - cell "5" [ref=e13]\n'
        '        - text: 안쪽 뒤 글\n',
        title="표",
    )
    assert result["text"].splitlines() == [
        "바깥 글 | 안쪽 뒤 글",
        "사과 | 5",
        "배 | 5",
    ]


def test_deeper_nested_tables_emit_every_level_rows():
    result = read_body(
        '- table [ref=e1]:\n'
        '  - rowgroup [ref=e2]:\n'
        '    - row [ref=e3]:\n'
        '      - cell "바깥" [ref=e4]\n'
        '      - cell [ref=e5]:\n'
        '        - table [ref=e6]:\n'
        '          - rowgroup [ref=e7]:\n'
        '            - row [ref=e8]:\n'
        '              - cell "사과" [ref=e9]\n'
        '              - cell [ref=e10]:\n'
        '                - table [ref=e11]:\n'
        '                  - rowgroup [ref=e12]:\n'
        '                    - row [ref=e13]:\n'
        '                      - cell "귤" [ref=e14]\n'
        '                      - cell "5" [ref=e15]\n'
        '                - text: 안쪽 글\n'
        '        - text: 바깥 뒤 글\n',
        title="표",
    )
    assert result["text"].splitlines() == [
        "바깥 | 바깥 뒤 글",
        "사과 | 안쪽 글",
        "귤 | 5",
    ]


def test_quoted_values_lose_yaml_quotes():
    result = read_body(
        '- table [ref=e1]:\n'
        '  - rowgroup [ref=e2]:\n'
        '    - row [ref=e3]:\n'
        '      - cell [ref=e4]: "777"\n'
        '- listitem [ref=e5]: "토요일: 맑음"\n',
        title="표",
    )
    assert result["text"].splitlines() == ["777", "토요일: 맑음"]


def test_table_combobox_exports_only_selected_option():
    result = read_body(
        '- table [ref=e1]:\n'
        '  - row "주문1 배송중" [ref=e2]:\n'
        '    - cell "주문1" [ref=e3]\n'
        '    - cell "배송중" [ref=e4]:\n'
        '      - combobox [ref=e5]:\n'
        '        - option "준비중"\n'
        '        - option "배송중" [selected]\n'
        '        - option "완료"\n',
        title="주문",
    )
    assert result["text"].splitlines() == ["주문1 | 배송중"]
    encoded = json.dumps(result, ensure_ascii=False)
    assert "준비중" not in encoded
    assert "완료" not in encoded


def test_table_combobox_without_selected_option_is_blank():
    result = read_body(
        '- table [ref=e1]:\n'
        '  - row "주문2" [ref=e2]:\n'
        '    - cell "주문2" [ref=e3]\n'
        '    - cell "상태" [ref=e4]:\n'
        '      - combobox [ref=e5]:\n'
        '        - option "준비중"\n'
        '        - option "완료"\n',
        title="주문",
    )
    assert result["text"].splitlines() == ["주문2 | "]
    encoded = json.dumps(result, ensure_ascii=False)
    assert "준비중" not in encoded
    assert "완료" not in encoded


def test_table_combobox_without_options_hides_typed_value():
    result = read_body(
        '- table [ref=e1]:\n'
        '  - row "검색" [ref=e2]:\n'
        '    - cell "검색" [ref=e3]\n'
        '    - cell "검색" [ref=e4]:\n'
        '      - combobox "검색" [ref=e5]: SECRETVAL\n',
        title="검색",
    )
    assert result["text"].splitlines() == ["검색 | "]
    assert "SECRETVAL" not in json.dumps(result, ensure_ascii=False)


def test_table_cell_with_combobox_and_input_hides_text_value():
    result = read_body(
        '- table [ref=e1]:\n'
        '  - row [ref=e2]:\n'
        '    - cell "주문" [ref=e3]\n'
        '    - cell [ref=e4]:\n'
        '      - combobox [ref=e5]:\n'
        '        - option "준비중"\n'
        '        - option "배송중" [selected]\n'
        '        - option "완료"\n'
        '      - textbox "메모" [ref=e6]: SECRETVAL\n',
        title="주문",
    )
    assert result["text"].splitlines() == ["주문 | 배송중"]
    encoded = json.dumps(result, ensure_ascii=False)
    assert "SECRETVAL" not in encoded
    assert "준비중" not in encoded
    assert "완료" not in encoded


def test_named_containers_with_inputs_keep_their_names():
    result = read_body(
        '- dialog "배송지 바꾸기" [ref=e1]:\n'
        '  - heading "주소" [level=2] [ref=e2]\n'
        '  - textbox "받는 분" [ref=e3]: SECRETVAL\n'
        '- group "배송 묶음" [ref=e4]:\n'
        '  - textbox "전화" [ref=e5]: SECRETVAL\n'
        '- form "주문 폼" [ref=e6]:\n'
        '  - textbox "메모" [ref=e7]: SECRETVAL\n'
        '- region "결제 영역" [ref=e8]:\n'
        '  - textbox "이름" [ref=e9]: SECRETVAL\n',
        title="배송",
    )
    assert result["text"].splitlines() == [
        "배송지 바꾸기", "주소", "배송 묶음", "주문 폼", "결제 영역",
    ]
    assert "SECRETVAL" not in json.dumps(result, ensure_ascii=False)


def test_named_table_with_input_keeps_table_name():
    result = read_body(
        '- table "재고 표" [ref=e1]:\n'
        '  - rowgroup [ref=e2]:\n'
        '    - row [ref=e3]:\n'
        '      - columnheader "항목" [ref=e4]\n'
        '      - columnheader "값" [ref=e5]\n'
        '    - row [ref=e6]:\n'
        '      - cell "비번" [ref=e7]\n'
        '      - cell [ref=e8]:\n'
        '        - textbox "비밀번호" [ref=e9]: SECRETVAL\n',
        title="표",
    )
    assert result["text"].splitlines() == ["재고 표", "항목 | 값", "비번 | "]
    assert "SECRETVAL" not in json.dumps(result, ensure_ascii=False)


SCREEN_BODY = """\
- generic [active] [ref=e1]:
  - heading "시험 화면" [level=1] [ref=e2]
  - paragraph [ref=e3]: 첫 문단입니다.
  - list [ref=e4]:
    - listitem [ref=e5]: 첫 항목
    - listitem [ref=e6]: 둘째 항목
  - link [ref=e7] [cursor=pointer]:
    - /url: https://example.com/link
    - heading "링크 제목" [level=3] [ref=e8]
    - paragraph [ref=e9]: 링크 설명
  - tablist [ref=e10]:
    - tab "탭" [ref=e11]:
      - generic [ref=e12]: 재고
      - generic [ref=e13]: 3건
  - table "입력 표" [ref=e14]:
    - caption [ref=e15]: 입력 표
    - rowgroup [ref=e16]:
      - row [ref=e17]:
        - columnheader "항목" [ref=e18]
        - columnheader "값" [ref=e19]
      - row [ref=e20]:
        - cell "비번" [ref=e21]
        - cell [ref=e22]:
          - textbox "비밀번호" [ref=e23]:
            - /placeholder: 입력
            - text: SECRETVAL
      - row [ref=e24]:
        - cell "수량" [ref=e25]
        - cell [ref=e26]:
          - spinbutton "수량" [ref=e27]: "777"
      - row [ref=e28]:
        - cell "이름" [ref=e29]
        - cell [ref=e30]:
          - textbox "이름" [ref=e31]: TEXTVAL
      - row [ref=e32]:
        - cell "메모" [ref=e33]
        - cell [ref=e34]:
          - textbox "메모" [ref=e35]: TEXTAREAVAL
      - row [ref=e36]:
        - cell "색" [ref=e37]
        - cell "빨강" [ref=e38]:
          - combobox "색" [ref=e39]:
            - option "빨강" [selected]
            - option "파랑"
  - table [ref=e40]:
    - rowgroup [ref=e41]:
      - row [ref=e42]:
        - columnheader "바깥" [ref=e43]
        - columnheader "안쪽" [ref=e44]
      - row [ref=e45]:
        - cell "바깥 글" [ref=e46]
        - cell [ref=e47]:
          - table [ref=e48]:
            - rowgroup [ref=e49]:
              - row [ref=e50]:
                - cell "사과" [ref=e51]
                - cell "5" [ref=e52]
              - row [ref=e53]:
                - cell "배" [ref=e54]
                - cell "5" [ref=e55]
          - text: 안쪽 뒤 글
  - table [ref=e56]:
    - rowgroup [ref=e57]:
      - row [ref=e58]:
        - columnheader "합친 머리" [ref=e59]
      - row [ref=e60]:
        - cell "세로" [ref=e61]
        - cell "첫째" [ref=e62]
      - row [ref=e63]:
        - cell "둘째" [ref=e64]
  - paragraph [ref=e65]:
    - searchbox "검색" [ref=e66]: SEARCHVAL
  - paragraph [ref=e67]:
    - textbox "메모 입력" [ref=e68]:
      - /placeholder: 여기에 입력
      - text: PLACEVAL
"""


def test_real_screen_hides_all_input_values_across_the_whole_read_result():
    result = read_body(SCREEN_BODY, title="시험 화면")
    encoded = json.dumps(result, ensure_ascii=False)
    for secret in ("SECRETVAL", "777", "TEXTVAL", "TEXTAREAVAL",
                   "SEARCHVAL", "PLACEVAL"):
        assert secret not in encoded
    lines = result["text"].splitlines()
    for expected in ("시험 화면", "링크 제목", "링크 설명", "재고", "3건",
                     "색 | 빨강", "사과 | 5", "배 | 5", "바깥 글 | 안쪽 뒤 글",
                     "합친 머리", "세로 | 첫째", "둘째", "검색"):
        assert expected in lines
    assert not any("사과 5 배 5" in line for line in lines)


def _main_body_lines(snapshot: str) -> list[str]:
    from kagent.pc_browser_tools import _SKIP_ROLES, parse_snapshot
    seen: set[str] = set()
    lines: list[str] = []
    for node in parse_snapshot(snapshot):
        name = node["name"]
        if not name or name in seen or node["role"] in _SKIP_ROLES:
            continue
        seen.add(name)
        lines.append(name)
    return lines


ORDINARY_BODY = """\
- heading "제목" [level=1] [ref=e1]
- paragraph [ref=e2]: 문단 글
- list [ref=e3]:
  - listitem [ref=e4]: 항목 하나
  - listitem [ref=e5]: 항목 둘
- link "링크 제목 링크 설명" [ref=e6]:
  - /url: https://example.com/
  - heading "링크 제목" [level=3] [ref=e7]
  - paragraph [ref=e8]: 링크 설명
- button "단추 제목 단추 설명" [ref=e9]:
  - heading "단추 제목" [level=3] [ref=e10]
  - paragraph [ref=e11]: 단추 설명
- tab "재고 3건" [ref=e12]:
  - generic [ref=e13]: 재고
  - generic [ref=e14]: 3건
"""


def test_main_ordinary_text_has_zero_missing_items():
    body = read_body(ORDINARY_BODY, title="글")["text"]
    main_lines = _main_body_lines(ORDINARY_BODY)
    assert main_lines
    missing = [item for item in main_lines if item not in body.splitlines()]
    assert missing == []
