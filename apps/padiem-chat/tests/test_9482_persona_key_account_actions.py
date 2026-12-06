"""#9482 키 세션(AI 명예회원)의 계정 탭: 세 단추는 숨기지 않고 비활성으로 둔다.

화면 처리는 안내일 뿐이다: 서버는 비밀번호 변경·탈퇴 경로를 그대로 403
persona_key_session_forbidden 으로 막고, 낡은 화면이 그 답을 받으면 같은 한 줄을
보여 준다.
"""
import _r5_auth_module_harness as harness

ENABLED = {"passwordDisabled": False, "passwordAriaDisabled": "false",
           "deleteDisabled": False, "deleteAriaDisabled": "false",
           "sharedDeleteDisabled": False, "sharedDeleteAriaDisabled": "false"}


def test_a_key_session_keeps_the_entries_visible_but_disabled():
    seen = harness.persona_key_observations()
    # 일반 로그인 세션은 그대로: 세 단추가 보이고 활성이며 안내는 없다.
    assert seen["ordinary"] == {"passwordActionsHidden": False,
                               "deleteActionsHidden": False,
                               "noticeHidden": True,
                               "accountSectionHidden": False, **ENABLED}
    # 키 세션이어도 세 단추는 남는다. 비활성이고 안내 한 줄이 붙는다.
    assert seen["key"] == {"passwordActionsHidden": False,
                          "deleteActionsHidden": False,
                          "noticeHidden": False,
                          "accountSectionHidden": False,
                          "passwordDisabled": True, "passwordAriaDisabled": "true",
                          "deleteDisabled": True, "deleteAriaDisabled": "true",
                          "sharedDeleteDisabled": True, "sharedDeleteAriaDisabled": "true"}
    # 판단은 불린 하나만 본다: 같은 응답에 키 id 가 있어도 화면은 같다.
    assert seen["keyWithId"] == seen["key"]
    # 로그인하지 않은 화면에는 낡은 표시가 붙어도 단추·안내가 보이지 않는다.
    assert seen["guest"] == {"passwordActionsHidden": True,
                            "deleteActionsHidden": True,
                            "noticeHidden": True,
                            "accountSectionHidden": True, **ENABLED}


def test_a_key_session_click_opens_nothing_and_sends_no_request():
    seen = harness.persona_key_observations()
    quiet = {"passwordDialogShown": 0, "deleteConfirmShown": False,
             "sharedConfirmShown": False, "calls": 0}
    assert seen["keyClicks"] == quiet
    # 일반 회원의 같은 클릭은 지금처럼 확인 단계를 연다.
    assert seen["ordinaryClicks"] == {"passwordDialogShown": 1,
                                      "deleteConfirmShown": True,
                                      "sharedConfirmShown": True, "calls": 0}


def test_a_403_answer_shows_the_same_notice_instead_of_a_generic_failure():
    seen = harness.persona_key_observations()
    key = "account-persona-key-notice"          # 하네스의 uiT 는 키를 그대로 돌려준다
    assert seen["changeError"] == {"text": key, "hidden": False, "calls": 1}
    assert seen["deleteError"] == {"text": key, "hidden": False}
    assert seen["sharedError"] == {"text": key}
