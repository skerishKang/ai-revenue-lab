"""#9482 키 세션(AI 명예회원)에서 계정 탭의 비밀번호 변경·탈퇴 단추를 감춘다.

화면 처리는 안내일 뿐이다: 서버는 세 경로를 그대로 403 persona_key_session_forbidden
으로 막고, 낡은 화면이 그 답을 받으면 같은 한 줄을 보여 준다.
"""
import _r5_auth_module_harness as harness


def test_a_key_session_hides_the_three_entries_and_shows_one_notice_line():
    seen = harness.persona_key_observations()
    # 일반 로그인 세션은 그대로: 세 단추가 보이고 안내는 없다.
    assert seen["ordinary"] == {"passwordActionsHidden": False,
                               "deleteActionsHidden": False,
                               "noticeHidden": True,
                               "accountSectionHidden": False}
    # 키 세션이면 세 단추가 숨고 안내 한 줄만 남는다. 계정 구역 자체는 남는다.
    assert seen["key"] == {"passwordActionsHidden": True,
                          "deleteActionsHidden": True,
                          "noticeHidden": False,
                          "accountSectionHidden": False}
    # 판단은 불린 하나만 본다: 같은 응답에 키 id 가 있어도 화면은 같다.
    assert seen["keyWithId"] == seen["key"]
    # 로그인하지 않은 화면에는 낡은 표시가 붙어도 안내가 보이지 않는다.
    assert seen["guest"] == {"passwordActionsHidden": True,
                            "deleteActionsHidden": True,
                            "noticeHidden": True,
                            "accountSectionHidden": True}


def test_a_403_answer_shows_the_same_notice_instead_of_a_generic_failure():
    seen = harness.persona_key_observations()
    key = "account-persona-key-notice"          # 하네스의 uiT 는 키를 그대로 돌려준다
    assert seen["changeError"] == {"text": key, "hidden": False, "calls": 1}
    assert seen["deleteError"] == {"text": key, "hidden": False}
    assert seen["sharedError"] == {"text": key}
