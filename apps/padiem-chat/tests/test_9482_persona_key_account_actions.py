"""#9482 키 세션(AI 명예회원)에서 계정 탭의 비밀번호 변경·탈퇴 단추를 감춘다.

화면 처리는 안내일 뿐이다: 서버는 세 경로를 그대로 403 persona_key_session_forbidden
으로 막고, 낡은 화면이 그 답을 받으면 같은 한 줄을 보여 준다.
"""
import json

import _r5_auth_module_harness as harness
import test_9377_persona_key_login as base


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


@base.scenario
async def test_status_carries_the_boolean_for_both_kinds_of_session(world):
    from app.auth_routes import auth_status
    from app.history_types import UserProfile

    async def get_user(uid):
        row = world.db.execute('SELECT id,email,display_name,picture_url FROM users WHERE id=?',
                               (uid,)).fetchone()
        return UserProfile(id=row[0], email=row[1], display_name=row[2], picture_url=row[3])
    world.history.get_user = get_user

    async def status(token):
        return json.loads((await auth_status(world.request(
            path='/api/auth/status', method='GET', cookie=token))).body)

    _, issued = await base._issue(world)
    key_session, _ = base._session_cookie(await base._login(world, issued['key']))
    data = await status(key_session)
    assert data['authenticated'] is True and data['persona_key_session'] is True
    assert set(data['user']) == {'email', 'name', 'picture'}
    # 화면에 필요한 최소: 불린. 키 이름·라벨·접두는 어디에도 없다.
    assert not {k for k in data if k.startswith('persona')} - {'persona_key_session',
                                                              'persona_key_id'}
    text = json.dumps(data, ensure_ascii=False)
    assert issued['persona_key']['label'] not in text
    assert issued['persona_key']['key_prefix'] not in text

    ordinary = base.create_session_token(base.SETTINGS, base.AI, canonical_session_id=None)
    data = await status(ordinary)
    assert data['authenticated'] is True and data['persona_key_session'] is False
    assert {k for k in data if k.startswith('persona')} == {'persona_key_session'}
    assert data['user'] is not None and 'persona_key_id' not in data


@base.scenario
async def test_the_three_routes_keep_refusing_a_key_session(world):
    """화면이 감추는 것과 무관하게 서버는 그대로 막는다(안내는 권한이 아니다)."""
    from app.account_deletion import account_delete, shared_account_delete
    from app.auth_routes import password_change
    _, issued = await base._issue(world)
    session, _ = base._session_cookie(await base._login(world, issued['key']))
    targets = (
        (password_change, '/api/auth/password/change',
         {'current_password': 'a', 'new_password': 'b'}),
        (account_delete, '/api/account/delete', {'confirm': 'fixture@example.test'}),
        (shared_account_delete, '/api/account/shared-delete',
         {'confirm': 'fixture@example.test'}),
    )
    for handler, path, body in targets:
        refused = await handler(world.request(path=path, cookie=session, body=body))
        assert refused.status_code == 403
        answer = base.payload(refused)
        assert answer['error']['code'] == base.FORBIDDEN_IN_KEY_SESSION
        # 같은 계정의 보통 세션은 이 이유로 막히지 않는다.
        ordinary = await handler(world.request(path=path, user=base.AI, body=body))
        assert base.payload(ordinary)['error']['code'] != base.FORBIDDEN_IN_KEY_SESSION
    assert world.db.execute('SELECT COUNT(*) FROM users WHERE id=?',
                            (base.AI,)).fetchone()[0] == 1
