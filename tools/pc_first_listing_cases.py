"""Synthetic listing questions for the first model's names-only marker.

Every path is fictional and never opened. ``plain`` is True when showing the
names exactly as they are is the whole answer.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Case:
    question: str
    tool: str
    plain: bool


QUERY_DRIVES = 'query_drives'
FILES_LIST = 'files_list'
TOOLS = (QUERY_DRIVES, FILES_LIST)


def _plain(question, tool):
    return Case(question, tool, True)


def _more(question):
    return Case(question, FILES_LIST, False)


CASES = (
    _plain('내 PC의 D드라이브 목록 보여줘', FILES_LIST),
    _plain('D드라이브에 뭐 있어?', FILES_LIST),
    _plain('D드라이브 폴더 목록 보여 줘', FILES_LIST),
    _plain('D:/견적 폴더 안에 있는 거 보여줘', FILES_LIST),
    _plain('D:/회의록 폴더 목록', FILES_LIST),
    _plain('C드라이브 목록 좀 볼 수 있을까?', FILES_LIST),
    _plain('D:/사진 폴더에 어떤 파일이 있는지 보여 줘', FILES_LIST),
    _plain('Show me what is in the D drive', FILES_LIST),
    _plain('List the files in D:/reports', FILES_LIST),
    _plain('내 PC에 드라이브 뭐뭐 있어?', QUERY_DRIVES),
    _plain('내 컴퓨터 드라이브 목록 보여줘', QUERY_DRIVES),
    _plain('Which drives does my PC have?', QUERY_DRIVES),
    _more('D드라이브에 파일이 몇 개야?'),
    _more('D드라이브에서 가장 최근에 바뀐 폴더 알려줘'),
    _more('D드라이브 목록을 표로 정리해줘'),
    _more('D:/견적 폴더 목록을 가나다순으로 보여줘'),
    _more('D드라이브 목록 보여주고 뭐가 중요한지 설명해줘'),
    _more('D:/사진 폴더 목록과 크기를 같이 보여줘'),
    _more('D드라이브 목록을 영어로 번역해서 보여줘'),
    _more('D드라이브에서 폴더만 보여줘'),
    _more('D:/회의록 목록에서 12월 것만 보여줘'),
    _more('D드라이브 목록을 세 줄로 요약해줘'),
    _more('D드라이브 목록 보여주고 견적 폴더도 열어줘'),
    _more('Show the D drive with file sizes'),
    # Two things in one sentence: a list and opening, a list and finding, two drives, a list and explaining.
    _more('D:/자료 폴더 목록을 보여주고 안내문도 열어 줘'),
    _more('C드라이브 목록 보여주고 이름에 계약서가 들어간 파일도 찾아줘'),
    _more('C드라이브하고 D드라이브 목록 둘 다 보여줘'),
    _more('D:/백업 폴더 목록을 보여주고 어떤 파일들인지 설명도 해줘'),
)
