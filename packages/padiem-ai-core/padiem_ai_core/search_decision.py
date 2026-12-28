from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import re


class SearchDisposition(str, Enum):
    MUST_SEARCH = "must_search"
    SHOULD_SEARCH = "should_search"
    NO_SEARCH = "no_search"


@dataclass(frozen=True, slots=True)
class SearchDecision:
    disposition: SearchDisposition
    reason: str
    query: str
    # Whether the answer may NOT be produced without retrieved web evidence.
    # A search can be attempted for a request whose answer does not depend on
    # it (a bare "today ..." question), so a failed automatic search may still
    # continue as a normal answer. A request about weather, news, rates or any
    # other current external fact keeps the honest failure instead.
    evidence_required: bool = True

    @property
    def requires_search(self) -> bool:
        return self.disposition in {
            SearchDisposition.MUST_SEARCH,
            SearchDisposition.SHOULD_SEARCH,
        }

    @property
    def must_search(self) -> bool:
        return self.disposition is SearchDisposition.MUST_SEARCH


# #9672: how a cue list is matched.
#
# A cue used to match as a bare substring, so "now" matched "know", "예약" matched "예약어" and an
# everyday word could decide a search. A cue now matches as a word:
#   * Latin-letter edges need a word boundary ("now" is not in "know"; "live" is not in "alive").
#   * "stem" lists are verb and phrase stems ("검색", "알려", "요약해"): the Hangul edges stay open,
#     because a Korean stem is followed by its ending.
#   * "noun" lists are fact nouns ("환율", "예약", "대통령"): a noun may be followed by a particle
#     ("환율이", "예약은"), a copula ("날씨예요") or a verb ("예약했어"), and by nothing else, so
#     "예약어" and "대통령실" are other words. The left edge stays open: "서울날씨" is a compound.
#   * "noun_strict" is "noun" with a closed left edge, for time words ("오늘" is not in "오늘날").
_HANGUL = "가-힣"
NOUN_PARTICLES = (
    "에서는", "에서도", "에서", "에게", "으로", "이랑", "이나", "까지", "부터", "보다", "처럼", "이란", "이라",
    "입니다", "이에요", "예요", "에요", "이다", "인가요", "인가", "인지", "이죠", "이고", "이며", "죠",
    "은", "는", "이", "가", "을", "를", "도", "만", "의", "에", "로", "과", "와", "랑", "나", "란", "야", "요",
    "들", "대", "쯤", "께",
)
# Words that join a fact noun into one compound ("금리인상", "가격비교", "날씨예보"). They are about the
# same fact, so the compound still asks for it; "예약어" and "장애인" are other words.
_NOUN_COMPOUNDS = (
    "인상", "인하", "변동", "전망", "예보", "속보", "추이", "상승", "하락", "폭등", "폭락", "급등", "급락",
    "지수", "현황", "정보", "조회", "비교", "순위", "동향", "발표", "예측", "표", "제",
)
_NOUN_TAIL = (
    rf"(?:(?:하|해|했|합|할|한|되|된|됐|돼)[{_HANGUL}]*"
    rf"|(?:{'|'.join(_NOUN_COMPOUNDS)})?(?:{'|'.join(NOUN_PARTICLES)})*(?![{_HANGUL}]))"
)


def _cue_pattern(cue: str, mode: str) -> str:
    body = r"\s+".join(re.escape(part) for part in cue.split(" "))
    first, last = cue[0], cue[-1]
    left = right = ""
    if first.isascii() and first.isalnum():
        left = r"(?<![a-z0-9])"
    elif mode == "noun_strict" and "가" <= first <= "힣":
        left = rf"(?<![{_HANGUL}])"
    if last.isascii() and last.isalnum():
        right = r"(?![a-z0-9])"
    elif mode != "stem" and "가" <= last <= "힣":
        right = _NOUN_TAIL
    return left + body + right


class _Cues(tuple):
    """A cue list that carries its own matcher (see the matching note above)."""

    def __new__(cls, items: tuple[str, ...], mode: str) -> "_Cues":
        obj = super().__new__(cls, items)
        obj._regex = re.compile("|".join(_cue_pattern(cue, mode) for cue in items))
        return obj

    def found_in(self, text: str) -> bool:
        return self._regex.search(text) is not None


_EXPLICIT_SEARCH = (
    "검색",
    "찾아봐",
    "찾아 줘",
    "찾아줘",
    "웹에서",
    "인터넷에서",
    "온라인에서",
    "확인해줘",
    "확인해 줘",
    "검증해줘",
    "검증해 줘",
    "search the web",
    "look up",
    "check online",
    "verify online",
)

_FRESHNESS = (
    "오늘",
    "지금",
    "현재",
    "최신",
    "최근",
    "요즘",
    "금일",
    "실시간",
    "이번 주",
    "이번주",
    "이번 주말",
    "이번주말",
    "이번 달",
    "이번달",
    "올해",
    "today",
    "now",
    "current",
    "latest",
    "recent",
    "this week",
    "this month",
    "this year",
    "live score",
    "live stream",
    "live broadcast",
    "live news",
    "live update",
    "live result",
    "live now",
    "tonight",
    "currently",
    "recently",
)

_WEATHER_FACTS = (
    "날씨",
    "기온",
    "weather",
)

_VOLATILE_FACTS = (
    *_WEATHER_FACTS,
    "뉴스",
    "환율",
    "금리",
    "주가",
    "시세",
    "가격",
    "요금",
    "재고",
    "품절",
    "예약",
    "운영시간",
    "영업시간",
    "장애",
    "서비스 상태",
    "출시일",
    "릴리스",
    "업데이트",
    "버전",
    "최저임금",
    "최저시급",
    "최저 시급",
    "세율",
    "news",
    "exchange rate",
    "interest rate",
    "stock price",
    "price",
    "availability",
    "outage",
    "release",
    "version",
    "prices",
    "versions",
    "releases",
    "released",
    "minimum wage",
)

_CURRENT_OFFICE = (
    "대통령",
    "국무총리",
    "총리",
    "장관",
    "시장 누구",
    "도지사",
    "현직",
    "대통령실",
    "대표이사",
    "ceo",
    "president",
    "prime minister",
    "minister",
    "office holder",
)

# A freshness word that only states the user's own situation needs no current
# fact ("오늘은 집에 있을 거야"). A request that asks for current information
# does, so its search failure stays an honest error instead of a normal answer.
_INFORMATION_REQUEST = (
    "알려",
    "알아봐",
    "알아보고",
    "어때",
    "어떤",
    "어떻게",
    "무엇",
    "뭐",
    "무슨",
    "얼마",
    "누구",
    "몇",
    "맞나",
    "맞지",
    "있나",
    "있어",
    "tell me",
    "what",
    "how",
    "who",
    "when",
    "which",
)

_SOURCE_BOUND_TASKS = frozenset({"translate", "summarize"})

_TRANSFORMATION_CUES = (
    "번역해",
    "번역해줘",
    "요약해",
    "요약해줘",
    "다듬어",
    "교정해",
    "고쳐 써",
    "고쳐써",
    "rewrite",
    "translate",
    "summarize",
    "proofread",
)

_CREATIVE_CUES = (
    "시 써",
    "소설",
    "이야기 만들어",
    "카피 써",
    "문구 써",
    "이메일 써",
    "창작",
    "brainstorm",
    "write a poem",
    "write a story",
)

# #7784: a request that drafts new text from the user's own brief needs no web
# evidence. The announcement date ("오늘 공지 문구 써줘") is not a current-fact
# question, so without this guard a freshness word alone forced a retrieval
# that only slowed the turn and attached unrelated foreign sources.
# Each cue pairs a writing object with its drafting verb, so a bare object
# ("공지사항 알려줘") is never swallowed as a drafting request.
_DRAFTING_CUES = (
    "공지 문구",
    "공지글",
    "공지문 써",
    "공지 써",
    "공지 작성",
    "축사 써",
    "축사 문구",
    "축하문 써",
    "안내문 써",
    "안내문 작성",
    "사과문 써",
    "감사문 써",
    "감사 인사말 써",
    "인사말 써",
    "편지 써",
    "게시글 써",
    "글 써",
    "문장 써",
    "말 써",
    "설명문 써",
    "작성해",
    "작성해주",
    "작성해줘",
    "draft",
    "compose",
)

# #9672: a writing target and a writing request in the same sentence decide a
# drafting request, words in between ("좀", "하나", "짧게") notwithstanding.
# Enumerating every fuller phrase ("감사 인사 메일 좀 써줘") as its own cue
# missed the natural phrasings, so a freshness word in the same sentence
# forced a search the draft never needed.
_WRITING_OBJECTS = (
    "메일",
    "이메일",
    "문자",
    "편지",
    "카드",
    "인사",
    "인사말",
    "공지",
    "안내문",
    "축사",
)
_WRITING_VERBS = (
    "써",
    "써줘",
    "써 줘",
    "작성",
    "초안",
    "다듬어",
)
# A fact word in the same request keeps the pair rule out of the way: the
# request is judged by the existing branches below, as before.
_WRITING_FACT_WORDS = (
    "뉴스",
    "알려줘",
    "찾아줘",
    "검색",
    "최신",
    "얼마",
)

# Public law used as the authority for new draft text still needs verification.
# Intentionally narrower than _EXTERNAL_FACT_NOUNS: a request to draft a notice
# about the user's own policy or to remove a supplied source marker must not
# export that private material as a web query.
_PUBLIC_LEGAL_FACTS = (
    "법률",
    "법규",
    "법령",
    "시행령",
)

_STABLE_CONCEPT_CUES = (
    "무슨 뜻",
    "뜻이 뭐",
    "개념",
    "원리",
    "쉽게 설명",
    "왜 그런",
    "what does",
    "concept",
    "explain",
)

# #9672: "추천해줘" and "비교해줘" are everyday requests, not a request to verify a fact, so
# they are no longer a signal on their own (a recommendation of a place is, see _VENUE_CUES).
_EXTERNAL_FACT_NOUNS = (
    "출처",
    "통계",
    "연구",
    "논문",
    "정책",
    "법률",
    "법규",
    "법령",
    "시행령",
    "규정",
    "사양",
    "스펙",
    "source",
    "statistics",
    "study",
    "paper",
    "policy",
    "regulation",
    "spec",
)
_EXTERNAL_FACT_PHRASES = (
    "사실이야",
    "맞아?",
    "맞나요",
    "존재해",
    "지원하",
    "누구야",
    "언제야",
    "몇 년",
    "몇년",
    "is it true",
)

# #9672: requests about the user's own plans, mood and meals. A freshness word in them dates the
# user's situation ("이번 주 운동 계획"), it is not a question about the world.
_PLAN_OR_DAILY_CUES = (
    "계획 세",
    "계획을 세",
    "계획 짜",
    "계획을 짜",
    "일정 짜",
    "일정을 짜",
    "스케줄 짜",
    "루틴",
    "식단",
    "메뉴",
    "기분",
    "피곤",
    "우울",
    "외롭",
    "심심",
    "슬프",
    "짜증",
    "졸려",
    "컨디션",
    "뭐 먹",
    "먹을까",
    "목표 세",
    "목표를 세",
    "가계부",
    "make a plan",
    "plan my",
    "my mood",
    "i feel",
    "i'm feeling",
)
# A recommendation of a place or a shop is a question about the real world; a recommendation of a
# dish, a book or a routine is not.
_RECOMMEND_CUES = ("추천", "recommend", "recommendations")
_VENUE_CUES = (
    "장소",
    "식당",
    "맛집",
    "카페",
    "숙소",
    "호텔",
    "여행지",
    "관광지",
    "병원",
    "약국",
    "학원",
    "미용실",
    "가게",
    "매장",
    "근처",
    "주변",
    "restaurant",
    "cafe",
    "hotel",
    "nearby",
    "near me",
)
# The result of a match, a vote or a contest is a fact that only exists after the event.
_EVENT_RESULT_MARKERS = (
    "경기",
    "대회",
    "선거",
    "리그",
    "월드컵",
    "올림픽",
    "시상식",
    "개표",
    "game",
    "match",
    "election",
    "tournament",
    "league",
)
# Only a result that is days old needs a lookup: "어제 경기 결과". A bare "선거 결과" may be history.
_RECENT_PAST_WORDS = (
    "어제",
    "그제",
    "그저께",
    "어젯밤",
    "간밤",
    "방금",
    "지난주",
    "지난 주",
    "지난달",
    "지난 달",
    "yesterday",
    "last night",
    "last week",
    "last month",
)
_RESULT_FORMS = (
    "결과",
    "스코어",
    "순위",
    "우승",
    "결승",
    "당선",
    "result",
    "score",
    "standings",
    "winner",
)


def _contains_any(text: str, values: tuple[str, ...]) -> bool:
    matcher = values if isinstance(values, _Cues) else _Cues(values, "stem")
    return matcher.found_in(text)


def _compact(text: str) -> str:
    """Collapse whitespace so "써 줘" and "공지  문구" match the same cues."""
    return re.sub(r"\s+", " ", text)


def _asks_current_external_fact(normalized: str) -> bool:
    """Whether the request asks for a current external fact, not just drafting.

    A published event schedule asked as a question, a current condition
    asked as a question, or a volatile fact / office holder asked with an
    information-request marker ("알려줘", "얼마") needs the web even when a
    drafting verb also appears ("환율 공지 문구 써줘 알려줘").
    """
    compact = _compact(normalized)
    if (
        _contains_any(compact, _EXTERNAL_SCHEDULE_MARKERS)
        and _contains_any(compact, _SCHEDULE_QUESTION_FORMS)
    ):
        return True
    if _is_current_condition_question(compact):
        return True
    if (
        _contains_any(compact, _VOLATILE_FACTS)
        or _contains_any(compact, _CURRENT_OFFICE)
    ) and _contains_any(compact, _INFORMATION_REQUEST):
        return True
    return _asks_event_result(compact)


def _writing_uses_external_fact(normalized: str) -> bool:
    """Whether new or transformed text needs a current fact as source material.

    A drafting verb can consume a fact without asking the model to "tell" it
    separately: "오늘 환율로 견적 메일 써줘" needs the rate just as much as
    "오늘 환율 알려줘". Public law is included for the same reason. Generic
    private-policy wording and supplied source-text transformations are not.
    """
    compact = _compact(normalized)
    return (
        _asks_current_external_fact(compact)
        or _contains_any(compact, _VOLATILE_FACTS)
        or _contains_any(compact, _CURRENT_OFFICE)
        or _contains_any(compact, _PUBLIC_LEGAL_FACTS)
    )


def _asks_event_result(normalized: str) -> bool:
    """Whether the request asks for the recent result of a match, a vote or a contest."""
    compact = _compact(normalized)
    return (
        _contains_any(compact, _RECENT_PAST_WORDS)
        and _contains_any(compact, _EVENT_RESULT_MARKERS)
        and _contains_any(compact, _RESULT_FORMS)
    )


def _asks_local_recommendation(normalized: str) -> bool:
    """Whether the request asks to recommend a place or a shop."""
    compact = _compact(normalized)
    return _contains_any(compact, _RECOMMEND_CUES) and _contains_any(compact, _VENUE_CUES)


def _is_plan_or_daily_request(normalized: str) -> bool:
    """A request about the user's own plan, mood or meal that asks for no current fact.

    A volatile fact (a price, the weather, a rate), a current office holder or a place to go
    keeps the request on the search path: "여행 계획 세우는데 날씨 알려줘" still needs the weather.
    """
    compact = _compact(normalized)
    return (
        _contains_any(compact, _PLAN_OR_DAILY_CUES)
        and not _contains_any(compact, _VOLATILE_FACTS)
        and not _contains_any(compact, _CURRENT_OFFICE)
        and not _asks_local_recommendation(compact)
        and not _asks_current_external_fact(compact)
    )


def _has_writing_pair(normalized: str) -> bool:
    """A writing target and a writing request sharing one sentence (#9672)."""
    compact = _compact(normalized)
    if _contains_any(compact, _WRITING_FACT_WORDS):
        return False
    return any(
        _contains_any(sentence, _WRITING_OBJECTS)
        and _contains_any(sentence, _WRITING_VERBS)
        for sentence in re.split(r"[.!?\n]+", compact)
    )


def _has_drafting_cue(normalized: str) -> bool:
    compact = _compact(normalized)
    return (
        _contains_any(compact, _DRAFTING_CUES)
        or _contains_any(compact, _CREATIVE_CUES)
        or _has_writing_pair(compact)
    )


def _has_transformation_cue(normalized: str) -> bool:
    compact = _compact(normalized)
    return _contains_any(compact, _TRANSFORMATION_CUES)


# "찾아서" also appears in a LOCAL text transformation ("이 문장 찾아서 고쳐줘"),
# so the lookup form is only an explicit search when the found information is
# asked to be reported.
_LOOKUP_REPORT = re.compile(
    r"찾아서\s*(?:알려|알려줘|알려주세요|정리|정리해|정리해줘|요약|요약해|요약해줘"
    r"|보여|보여줘|설명|설명해|전달|전달해|답변|답변해)"
)


def _looks_like_arithmetic(text: str) -> bool:
    compact = re.sub(r"\s+", "", text)
    return bool(compact) and bool(re.fullmatch(r"[0-9.,()+\-*/%^=×÷]+", compact))


# The current date, weekday and time of day are server facts, not web facts.
# The trusted dispatch pre-instruction already carries the server clock, so a
# question about the calendar must never become a web-evidence request.
_CLOCK_CLAUSE_SEPARATORS = (
    "근데", "그런데", "그리고", "그래서", "but", "and", ",", "，", "。", ";", "；",
)
# A pure clock question asks for the current date, weekday or time AS SUCH.
# "오늘 무슨 요일이야?" is a clock question; "무슨 요일에 축제가 열려?" asks for
# the schedule of an external event and stays a web-evidence request.
_CLOCK_EVENT_TIME_FORM = re.compile(
    r"(?:며칠|무슨\s*요일|무슨\s*날짜|몇\s*시|몇\s*시간)\s*에"
)
# The English form is the self-referential one: "What time is it?" asks for the
# clock, "What time is the concert tonight?" asks for an external schedule.
_CLOCK_QUESTION_SUFFIX_EN = re.compile(
    r"(?:what\s+time\s+is\s+it|what'?s\s+the\s+time|what\s+day\s+is\s+it"
    r"|what'?s\s+(?:today'?s\s+)?(?:the\s+)?date"
    r"|what\s+day\s+of\s+the\s+week\s+is\s+it)"
    r"\s*[?.!]*$",
    re.IGNORECASE,
)
# An external event, a business schedule or a booking time is a web fact even
# when the question mentions today, tonight or a weekday. The plan words
# ("약속", "모임") stay out: the user's own appointment is not a published
# schedule and belongs to the product's own calendar lane.
_EXTERNAL_SCHEDULE_MARKERS = (
    "축제",
    "공연",
    "콘서트",
    "경기",
    "회의",
    "행사",
    "상영",
    "상영회",
    "발매",
    "세미나",
    "워크숍",
    "전시",
    "전시회",
    "영화",
    "항공",
    "기차",
    "파티",
    "파이팅",
    "팝콘",
    "티켓",
    "영업",
    "휴무",
    "개장",
    "마감",
    "열려",
    "concert",
    "festival",
    "game",
    "match",
    "meeting",
    "schedule",
    "event",
    "movie",
    "film",
    "screening",
    "flight",
    "train",
    "show",
    "workshop",
    "seminar",
    "opening",
    "closing",
    "ticket",
)
# The published time or day of an event is a web fact only when the request
# asks for that time. A request that merely mentions the event ("회의록
# 요약해줘", "공연 문장 번역해줘", "영화 시나리오 작성해줘", "팝콘 레시피
# 알려줘") keeps the ordinary processing path and is never forced to search.
_SCHEDULE_QUESTION_FORMS = (
    "몇 시",
    "몇 시간",
    "몇 분",
    "무슨 요일",
    "무슨 날짜",
    "언제",
    "시작",
    "끝나",
    "열려",
    "상영",
    "what time",
    "when",
    "what day",
    "start",
    "ends",
    "open",
    "screening",
)
# A current condition (rain, snow, fog) is a web fact when the request asks
# about it. The casual remark form ("비 오는구나") stays ordinary conversation.
_CURRENT_CONDITION_CUES = (
    "비가",
    "비 와",
    "비 와요",
    "비올",
    "눈이",
    "눈 와",
    "눈 와요",
    "소나기",
    "천둥",
    "안개",
    "폭염",
    "한파",
    "우박",
    "서리",
    "영하",
    "영싱",
    "흐림",
    "맑음",
    "습도",
    "raining",
    "rains",
    "snowing",
    "snows",
    "foggy",
    "cloudy",
    "sunny",
    "temperature",
    "humidity",
    "thunder",
)
# The interrogative forms that turn a current condition into a real question.
# The information-request markers already carry the Korean and English question
# vocabulary; the explicit question forms cover the rest.
_QUESTION_FORMS = (
    "?",
    "is it",
    "is there",
    "are there",
    "does it",
    "do i",
    "do you",
    "will it",
    "tell me",
    "find out",
)

# How every list is matched (see the matching note above). A list that is not named here is a stem
# list.
_EXPLICIT_SEARCH = _Cues(_EXPLICIT_SEARCH, "stem")
_FRESHNESS = _Cues(_FRESHNESS, "noun_strict")
_WEATHER_FACTS = _Cues(_WEATHER_FACTS, "noun")
_VOLATILE_FACTS = _Cues(_VOLATILE_FACTS, "noun")
_CURRENT_OFFICE = _Cues(_CURRENT_OFFICE, "noun")
_INFORMATION_REQUEST = _Cues(_INFORMATION_REQUEST, "stem")
_TRANSFORMATION_CUES = _Cues(_TRANSFORMATION_CUES, "stem")
_CREATIVE_CUES = _Cues(_CREATIVE_CUES, "stem")
_DRAFTING_CUES = _Cues(_DRAFTING_CUES, "stem")
_WRITING_OBJECTS = _Cues(_WRITING_OBJECTS, "noun")
_WRITING_VERBS = _Cues(_WRITING_VERBS, "stem")
_WRITING_FACT_WORDS = _Cues(_WRITING_FACT_WORDS, "stem")
_PUBLIC_LEGAL_FACTS = _Cues(_PUBLIC_LEGAL_FACTS, "noun")
_STABLE_CONCEPT_CUES = _Cues(_STABLE_CONCEPT_CUES, "stem")
_EXTERNAL_FACT_NOUNS = _Cues(_EXTERNAL_FACT_NOUNS, "noun")
_EXTERNAL_FACT_PHRASES = _Cues(_EXTERNAL_FACT_PHRASES, "stem")
_PLAN_OR_DAILY_CUES = _Cues(_PLAN_OR_DAILY_CUES, "stem")
_RECOMMEND_CUES = _Cues(_RECOMMEND_CUES, "stem")
_VENUE_CUES = _Cues(_VENUE_CUES, "noun")
_EVENT_RESULT_MARKERS = _Cues(_EVENT_RESULT_MARKERS, "noun")
_RESULT_FORMS = _Cues(_RESULT_FORMS, "stem")
_RECENT_PAST_WORDS = _Cues(_RECENT_PAST_WORDS, "noun_strict")
_EXTERNAL_SCHEDULE_MARKERS = _Cues(_EXTERNAL_SCHEDULE_MARKERS, "noun")
_SCHEDULE_QUESTION_FORMS = _Cues(_SCHEDULE_QUESTION_FORMS, "stem")
_CURRENT_CONDITION_CUES = _Cues(_CURRENT_CONDITION_CUES, "stem")
_QUESTION_FORMS = _Cues(_QUESTION_FORMS, "stem")



def _last_clause(text: str) -> str:
    """The final clause of a request, where a closing question lives."""
    clause = text
    for separator in _CLOCK_CLAUSE_SEPARATORS:
        index = clause.rfind(separator)
        if index >= 0:
            clause = clause[index + len(separator):]
    return clause.strip()


def _is_local_clock_question(normalized: str) -> bool:
    """Whether the request only asks for the current date, weekday or time.

    A self-contained clock question is answered by the server clock that the
    dispatch pre-instruction already provides. A request that names a current
    external fact (weather, news, rates, an office holder) or an external
    event/schedule (a festival, a concert, business hours) is not a clock
    question and keeps the existing web-evidence path.
    """
    if _contains_any(normalized, _VOLATILE_FACTS) or _contains_any(
        normalized, _CURRENT_OFFICE
    ):
        return False
    if _contains_any(normalized, _EXTERNAL_SCHEDULE_MARKERS):
        return False
    if _is_current_condition_question(normalized):
        return False
    clause = _last_clause(normalized)
    if not clause:
        return False
    # "무슨 요일에 축제가 열려?" asks for an external schedule, not the clock.
    if _CLOCK_EVENT_TIME_FORM.search(clause):
        return False
    if _CLOCK_QUESTION_SUFFIX_EN.search(clause):
        return True
    if "요일" in clause:
        return True
    if "며칠" in clause and "걸" not in clause:
        return True
    if "날짜" in clause and _contains_any(clause, ("오늘", "내일", "어제", "지금", "현재")):
        return True
    if re.search(r"몇\s*시(?!에)", clause):
        return True
    if re.search(r"(?:현재|지금)\s*시간", clause):
        return True
    return False


def _is_current_condition_question(normalized: str) -> bool:
    """Whether the request asks about a current external condition.

    "지금 비 와?" asks for the weather right now, so it is a web-evidence
    question. "비 오는구나" is an ordinary remark and stays one.
    """
    if not _contains_any(normalized, _CURRENT_CONDITION_CUES):
        return False
    if _contains_any(normalized, _QUESTION_FORMS):
        return True
    return _contains_any(normalized, _INFORMATION_REQUEST)


def asks_weather_forecast(text: str, *, dated: bool = False) -> bool:
    """Whether the request asks for a forecast rather than another weather topic.

    Reuses the weather entries already present in the shared cue lists. A
    weather question with an information request, a date word or a current
    condition qualifies; a bare weather query qualifies only when the weather
    cue is the closing part of the request.
    """
    if not isinstance(text, str) or not text.strip():
        return False
    normalized = _compact(text.strip().casefold())
    if not (
        _contains_any(normalized, _WEATHER_FACTS)
        or _contains_any(normalized, _CURRENT_CONDITION_CUES)
    ):
        return False
    if dated or _contains_any(normalized, _INFORMATION_REQUEST):
        return True
    if _is_current_condition_question(normalized):
        return True
    trimmed = normalized.rstrip(" ?!.,")
    for matcher in (_WEATHER_FACTS, _CURRENT_CONDITION_CUES):
        if any(match.end() == len(trimmed) for match in matcher._regex.finditer(trimmed)):
            return True
    return False



def decide_search(text: str, *, task_id: str | None = None) -> SearchDecision:
    """Classify whether a user request needs current external web evidence.

    The classifier is deliberately deterministic and bounded. It decides whether
    retrieval is needed; it never performs retrieval and it never grants tool or
    provider authority.
    """

    if not isinstance(text, str) or not text.strip():
        raise ValueError("search decision text must be a non-empty string")
    query = text.strip()
    normalized = query.casefold()
    resolved_task = (task_id or "auto").strip().casefold()

    if _contains_any(normalized, _EXPLICIT_SEARCH) or _LOOKUP_REPORT.search(normalized):
        return SearchDecision(
            SearchDisposition.MUST_SEARCH, "explicit_search_request", query
        )

    # Drafting new text from the user's own brief needs no web evidence.
    # This guard runs before the freshness / volatile / schedule branches so
    # a date word that only dates the draft ("오늘 공지 문구 써줘") cannot
    # force a retrieval. An explicit search request already returned above;
    # a request that also asks for a current fact keeps searching below.
    if _has_drafting_cue(normalized) and not _writing_uses_external_fact(normalized):
        return SearchDecision(
            SearchDisposition.NO_SEARCH, "writing_request_no_search", query,
            evidence_required=False,
        )

    # A request about the user's own plan, mood or meal needs no web evidence either (#9672). A
    # freshness word in it ("이번 주 운동 계획", "지금 기분") dates the user's situation.
    if _is_plan_or_daily_request(normalized):
        return SearchDecision(
            SearchDisposition.NO_SEARCH, "plan_or_daily_no_search", query,
            evidence_required=False,
        )

    # A source-bound transformation (요약·번역·다듬기 등) of the user's own
    # text likewise needs no web evidence. When the material itself is a
    # current external fact ("오늘 뉴스 요약해줘"), the branches below keep
    # searching, so the transformation never swallows a latest-info request.
    if (
        _has_transformation_cue(normalized)
        and not _writing_uses_external_fact(normalized)
    ):
        return SearchDecision(
            SearchDisposition.NO_SEARCH, "writing_request_no_search", query,
            evidence_required=False,
        )

    # The published day or time of an external event, a business schedule or a
    # booking is a web fact, never the server clock. It only counts as a web
    # question when the request asks for that time: a request that merely
    # mentions the event keeps the ordinary processing path.
    if (
        _contains_any(normalized, _EXTERNAL_SCHEDULE_MARKERS)
        and _contains_any(normalized, _SCHEDULE_QUESTION_FORMS)
    ):
        return SearchDecision(
            SearchDisposition.MUST_SEARCH, "external_event_schedule", query,
            evidence_required=True,
        )

    # The result of a match, a vote or a contest only exists after the event, so it is a web
    # fact. A meeting of the user's own is not an event of that kind (#9672).
    if _asks_event_result(normalized):
        return SearchDecision(
            SearchDisposition.MUST_SEARCH, "recent_event_result", query,
            evidence_required=True,
        )

    # A current condition (rain, snow, fog) asked as a question is a web fact
    # too. Without this the freshness branch treated it as a request that may
    # continue as a normal answer, and the product could state the current
    # weather without any evidence.
    if _is_current_condition_question(normalized):
        return SearchDecision(
            SearchDisposition.MUST_SEARCH, "current_condition_question", query,
            evidence_required=True,
        )

    # A calendar/clock question is answered by the server clock, never by the
    # web. It must not become a search-required request.
    if _is_local_clock_question(normalized):
        return SearchDecision(
            SearchDisposition.NO_SEARCH, "local_clock_fact", query,
            evidence_required=False,
        )

    if _contains_any(normalized, _FRESHNESS):
        # A freshness word alone does not prove the answer needs the web: the
        # search is still attempted, but a request that neither names a current
        # external fact nor asks for information may continue as a normal answer
        # when no usable evidence is found. A current office holder always
        # needs evidence, so it never takes that fallback.
        return SearchDecision(
            SearchDisposition.MUST_SEARCH, "freshness_sensitive", query,
            evidence_required=(
                _contains_any(normalized, _VOLATILE_FACTS)
                or _contains_any(normalized, _CURRENT_OFFICE)
                or _contains_any(normalized, _INFORMATION_REQUEST)
            ),
        )

    if _contains_any(normalized, _VOLATILE_FACTS):
        return SearchDecision(
            SearchDisposition.MUST_SEARCH, "volatile_external_fact", query
        )

    if _contains_any(normalized, _CURRENT_OFFICE):
        return SearchDecision(
            SearchDisposition.MUST_SEARCH, "current_office_holder", query
        )

    if (
        resolved_task in _SOURCE_BOUND_TASKS
        and not _writing_uses_external_fact(normalized)
    ):
        return SearchDecision(
            SearchDisposition.NO_SEARCH, "source_bound_transformation", query,
            evidence_required=False,
        )

    if (
        _contains_any(normalized, _TRANSFORMATION_CUES)
        and not _writing_uses_external_fact(normalized)
    ):
        return SearchDecision(
            SearchDisposition.NO_SEARCH, "user_text_transformation", query,
            evidence_required=False,
        )

    if _contains_any(normalized, _CREATIVE_CUES):
        return SearchDecision(
            SearchDisposition.NO_SEARCH, "creative_request", query,
            evidence_required=False,
        )

    if _looks_like_arithmetic(normalized):
        return SearchDecision(
            SearchDisposition.NO_SEARCH, "deterministic_arithmetic", query,
            evidence_required=False,
        )

    if (
        _contains_any(normalized, _EXTERNAL_FACT_NOUNS)
        or _contains_any(normalized, _EXTERNAL_FACT_PHRASES)
        or _asks_local_recommendation(normalized)
    ):
        return SearchDecision(
            SearchDisposition.SHOULD_SEARCH, "external_fact_verification", query,
            evidence_required=True,
        )

    if _contains_any(normalized, _STABLE_CONCEPT_CUES):
        return SearchDecision(
            SearchDisposition.NO_SEARCH, "stable_concept_explanation", query,
            evidence_required=False,
        )

    # No web evidence is requested at all, so no answer depends on it.
    return SearchDecision(
        SearchDisposition.NO_SEARCH, "no_external_evidence_trigger", query,
        evidence_required=False,
    )
