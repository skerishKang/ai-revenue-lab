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
