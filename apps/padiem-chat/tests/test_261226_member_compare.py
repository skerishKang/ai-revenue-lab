"""회원의 같은 질문을 두 POST로 보내 고정값과 경로 간 차이를 함께 확인한다."""
import asyncio

import pytest
from _support import byok_product_e2e as keys
from _support.answer_lanes import ANSWER, prepare
from _support.member_compare import CUSTOM, PROJECT, observe
from _support.turn_save import OWNER, QUESTION, body
from app.history import ProjectProfile, build_project_context

PC_CONTEXT = """[PADIEM PC 작업 문맥 padiem-pc-work-context.v1]
이 문맥은 이번 요청에서 서버가 기존 Connector 기기 목록과 배포 실행 대상으로 확인한 값입니다. 문맥 자체는 실행 권한이 아니며, 실제 PC 작업의 권한·대상 확인은 도구 실행 시 서버가 다시 수행합니다.
등록 기기 목록 서비스가 설정되지 않아 연결 상태를 확인하지 못했습니다.
PC 실행 구성이 확인되지 않았습니다. 연결 표시와 실행 권한을 구분해 답하세요.
등록된 PC 작업 종류: 드라이브 목록, 승인된 폴더 목록, 파일 검색·읽기·저장·수정, 브라우저 작업. 실행 권한·대상은 확인되지 않았으므로 사용 가능하다고 안내하지 마세요.
Google Drive와 로컬 PC 드라이브는 서로 다른 대상입니다. 실제 도구 결과 없이 드라이브·파일·PC 상태를 확인했다고 주장하지 마세요."""
PROJECT_CONTEXT = build_project_context(ProjectProfile(PROJECT, "별빛", "보라색으로 표시", "", ""))
USER = {"role": "user", "content": QUESTION}
KEY_REQUEST = {"model": "beam-free", "messages": [
    {"role": "system", "content": keys.PADIEM_IDENTITY_INSTRUCTION}, USER,
]}


def managed(tier, context):
    return {"tier": tier, "verified": "plus", "messages": [USER], "skill": "auto",
            "additional_system_context": context}


def success(answer, access, *, project=None, model=None):
    return dict(status=200, error=None, answer=answer, project_id=project,
                model=[model] if model else [], custom=[] if model else [KEY_REQUEST],
                saved=[[("user", QUESTION, "complete"), ("assistant", answer, "complete")]],
                projects=[(OWNER, project, 1)], attachments=[], sources=[None, None],
                usage=1, pc=0, access=access)


def denied(status, error, access):
    return dict(status=status, error=error, answer=None, project_id=None, model=[], custom=[],
                saved=[], projects=[], attachments=[], sources=[], usage=0, pc=0, access=access)


CASES = {
    "member_key": (CUSTOM, success(keys.DEFAULT_ANSWER, 0)),
    "plus_allowed": ({"tier": "plus"}, success(ANSWER, 2, model=managed("plus", PC_CONTEXT))),
    "pro_denied": ({"tier": "pro"}, denied(403, "tier_not_available", 1)),
    "inside_project": ({"project_id": PROJECT}, success(
        ANSWER, 1, project=PROJECT, model=managed("free", PROJECT_CONTEXT + "\n\n" + PC_CONTEXT))),
    "missing_project": ({"project_id": "proj_" + "b" * 32}, denied(404, "project_not_found", 1)),
}
# 완성 답만 빈 첨부 인자를 명시한다. 이 차이가 사라져도 실패해야 한다.
COMPLETED_ONLY_EMPTY_ATTACHMENTS = {"plus_allowed", "inside_project"}


@pytest.mark.parametrize("case", CASES)
def test_member_compare(monkeypatch, case):
    prepare(monkeypatch)
    extra, expected = CASES[case]
    payload = body(**extra)
    completed, stream = [asyncio.run(asyncio.wait_for(observe(path, payload), timeout=15))
                         for path in ("/api/chat", "/api/chat/stream")]
    assert stream == expected
    if case in COMPLETED_ONLY_EMPTY_ATTACHMENTS:
        assert completed["model"][0].pop("attachments") == ()
    assert completed == stream
