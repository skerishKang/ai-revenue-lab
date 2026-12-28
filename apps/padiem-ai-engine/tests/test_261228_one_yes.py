"""가·나·다·마: 회원의 한 번의 부탁과 '네'로 PC 파일 일이 끝나는지."""
from __future__ import annotations

from app.pc_action_delegation import PcActionDelegation, confirmed_delegation_action
from app.pc_action_harness import PcActionHarness

WORK = "C:/demo/one-yes-work"
YES_CHECK = "C:/demo/yes-check"
DEVICE = "paired-pc"
ALLOW = {"version": 1, "rules": [{
    "id": "r1", "device_id": DEVICE, "folder": WORK, "mode": "allow",
    "enabled": True, "actions": ["write", "delete", "move", "mkdir"]}]}


def user(text):
    return {"role": "user", "content": text}


def assistant(text):
    return {"role": "assistant", "content": text}


def asked(policy, tool, arguments, records):
    return PcActionDelegation(policy).question(
        tool, arguments, records=records, device_id=DEVICE, context={"device": {"device_id": DEVICE}})


def test_ga_save_draft_to_same_folder():
    """가: 같은 폴더만 말하면 정확한 경로를 한 번 묻고 '네'에 끝낸다."""
    records = [
        user(f"{WORK}\\작은메모.txt 읽고 거래처에 보낼 안내문 써 줘"),
        assistant("안내문 초안입니다.\n\n안녕하세요, 담당자님."),
        user("그 안내문을 같은 폴더에 안내문.txt로 저장해 줘"),
    ]
    args = {"path": f"{WORK}/안내문.txt", "content": "안내문 초안"}
    question = PcActionHarness(records).question("claw.pc.write_file", args)
    assert question == f"`{args['path']}` 파일을 저장할까요?"
    assert confirmed_delegation_action("claw.pc.write_file", args, records + [assistant(question), user("네")])
    assert PcActionHarness(records + [assistant(question), user("네")]).question("claw.pc.write_file", args) is None
    assert asked(ALLOW, "claw.pc.write_file", args, records + [assistant(question), user("네")]) is None


def test_na_delete_named_file_in_named_folder():
    """나: 폴더 경로와 파일 이름이 나뉘어 합쳐지면 바로 지움."""
    records = [user(r"C:\demo\yes-check 폴더의 delete-me-1346.txt 지워 줘")]
    args = {"path": f"{YES_CHECK}/delete-me-1346.txt"}
    assert PcActionHarness(records).question("claw.pc.delete_file", args) is None


def test_da_move_shows_exact_source_and_destination_without_code_fragments():
    """다: 옮길 파일을 묻지 않고 모델이 고른 출발·도착 경로를 보여 준다."""
    records = [
        user(f"{WORK}에 1월자료 폴더 만들어 줘"),
        assistant(f"항상 확인하도록 정한 작업입니다. {WORK}\\1월자료 폴더를 만들까요?"),
        user("네"),
        assistant(f"{WORK}/1월자료 폴더를 만들었고, 생성 결과를 확인했습니다."),
        user("견적서를 그 폴더로 옮겨 줘"),
        assistant("어떤 파일을 옮길까요?\n"
                  f"① {WORK}\\1월자료\n② $entry.Extension.ToLowerInvar\n③ $config.query\n④ $entry.Length"),
        user("견적서 파일이요, 방금 만든 1월자료 폴더로요."),
    ]
    args = {"path": f"{WORK}/견적서_2026-12-22.txt", "destination": f"{WORK}/1월자료"}
    question = PcActionHarness(records).question("claw.pc.move_file", args)
    assert question == f"`{args['path']}` 파일을 `{args['destination']}`로 옮길까요?"
    assert "$" not in question
    assert args["path"] in question and args["destination"] in question
    assert confirmed_delegation_action("claw.pc.move_file", args, records + [assistant(question), user("네")])
    assert PcActionHarness(records + [assistant(question), user("네")]).question("claw.pc.move_file", args) is None
    assert asked(None, "claw.pc.move_file", args, records + [assistant(question), user("네")]) is None


def test_ma_folder_question_confirms_across_slash_spelling():
    """마: '네'는 바로 앞에서 보여 준 폴더 경로를 슬래시 모양과 무관하게 확인한다."""
    args = {"path": f"{WORK}\\1월자료"}
    shown = assistant(f"항상 확인하도록 정한 작업입니다. `{WORK}/1월자료` 폴더를 만들까요?")
    records = [shown, user("네")]
    assert confirmed_delegation_action("claw.pc.mkdir", args, records)
    assert PcActionHarness(records).question("claw.pc.mkdir", args) is None
    assert asked(None, "claw.pc.mkdir", args, records) is None
