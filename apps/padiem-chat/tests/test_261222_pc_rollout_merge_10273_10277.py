"""#10272 이 main 의 #10273(파일 직접 길)과 #10277(설치 파일이 새 도우미를 낮추지 않음)과 만나는 자리.

세 가지를 코드로 확인한다.

* 새 PC 설치 파일에는 기록된 행이 준 버전만 들어간다. 환경 설정의 후보가 바뀌어도,
  채택 전에는 설치 파일의 도우미가 움직이지 않는다.
* 설치 파일이 #10277 에게 주는 도우미 주소는 그 규칙이 읽을 수 있는 모양이어야 한다.
  주소 모양이 어긋나면 #10277 의 "더 새 버전은 그대로 둔다" 판정이 조용히 $null 이 되어
  PC 가 가진 더 새 도우미를 내리게 된다. 기록된 행이 주는 주소와 #10277 의 판정 문자열을
  한 자리에서 맞춰 본다.
* 채택을 기다리는 후보만 있고 기록된 안정 버전이 없을 때, 설치 파일은 도우미를 주지
  않는다. 그래도 PC 연결 파일 자체는 끝까지 만들어진다.
* #10273 의 새 스위치(MESH_QUEUE_PC_HELPER_FILES)는 도우미 버전 판정을 움직이지 않고,
  도우미 버전 판정(기록된 행 없음 포함)도 그 스위치가 여는 길을 막지 않는다.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from types import SimpleNamespace

import pytest

from app import pc_helper_jobs
from app import pc_helper_version_routes as routes
from app.pc_device_pairing_routes import (
    _install_helper_pair, connect_exe_trailer, render_install_script,
)
from app.pc_file_direct import files_switch_on
from app.pc_helper_rollout import _snapshot
from app.pc_helper_update_policy import version_parts

ROOT = "https://downloads.padiem.net/pc-helper/"
TAG = "pd-1234abcd"
AGENT_URL = "https://mesh.example.padiem.net/meshagents?id=4&meshid=c9yfFkUpi38"
FILES_ENV = "MESH_QUEUE_PC_HELPER_FILES"
#: #10277 의 더 새 도우미 판정이 주소에서 버전을 꺼낼 때 쓰는 그 모양.
KEEP_URL = re.compile(
    r"^https://downloads\.padiem\.net/pc-helper/"
    r"([0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}(?:-rc[0-9]{1,5})?)/padiem-user-helper\.exe$")


def release(rc):
    version = f"0.3.0-rc{rc}"
    digest = lambda part: hashlib.sha256(f"{part}{rc}".encode()).hexdigest()
    root = ROOT + version + "/"
    body = json.dumps({"schema": 1, "version": version, "artifacts": [
        {"filename": "padiem-user-helper.exe", "sha256": digest("helper"), "size_bytes": 10},
        {"filename": "padiem-document-parser.exe", "sha256": digest("parser"), "size_bytes": 20},
    ]}).encode()
    return {"version": version, "sha256": digest("helper"), "download_url": root + "padiem-user-helper.exe",
            "parser_sha256": digest("parser"), "parser_download_url": root + "padiem-document-parser.exe",
            "release_manifest_sha256": hashlib.sha256(body).hexdigest(),
            "release_manifest_url": root + "pc-helper-manifest.json"}


RC1, RC5, RC6, RC7 = (release(rc) for rc in (1, 5, 6, 7))


class Recorded:
    """제공 판정이 읽는 만큼의 저장소: 기록된 한 행, 아는 PC 없음."""

    def __init__(self, row=None):
        self.row = row

    async def load_helper_rollout(self):
        return self.row

    async def resolve_helper_rollout_device(self, **_kwargs):
        return None


def state_for(row, candidate):
    """운영 설정의 후보를 들고 있는 상태 하나. 환경 설정은 후보의 자리와 해시만 뜻한다."""
    state = SimpleNamespace(
        pc_device_pairing_store=Recorded(row),
        pc_pairing_user_helper_url=candidate["download_url"],
        pc_pairing_user_helper_sha256=candidate["sha256"],
        pc_pairing_user_parser_sha256=candidate["parser_sha256"],
        pc_pairing_user_manifest_sha256=candidate["release_manifest_sha256"],
    )
    return state


def row_for(target, *, stable=None, stage="all", revision=3):
    return {"revision": revision, "plan": {
        "stage": stage, "percent": 10, "stable": stable and _snapshot(stable),
        "target": _snapshot(target), "parser_previous_verified": stage == "all"}}


def install_script(helper):
    script = render_install_script(
        install_tag=TAG, agent_url=AGENT_URL,
        user_helper_url=helper[0] if helper else None,
        user_helper_sha256=helper[1] if helper else None)
    assert script is not None
    return script


# -- 1. 설치 파일과 기록된 버전, 그리고 #10277 의 판정 ---------------------

@pytest.mark.parametrize("stage,expected", [("all", RC5), ("internal", RC1)])
def test_only_the_recorded_row_decides_the_helper_in_a_fresh_install(stage, expected):
    """환경 설정 후보가 바뀌어도 설치 파일의 도우미는 기록된 행 그대로다."""
    row = row_for(RC5, stable=RC1, stage=stage)
    before = asyncio.run(_install_helper_pair(state_for(row, RC6)))
    assert before == (expected["download_url"], expected["sha256"])
    # 후보만 다른 파일로 바뀌었다: 행이 그대로이므로 설치 파일도 그대로다.
    assert asyncio.run(_install_helper_pair(state_for(row, RC7))) == before
    # 새 설치 파일 본문과 이어 붙는 꼬리 모두 그 버전 하나만 이름 댄다.
    script = install_script(before)
    assert f"$PadiemUserHelperUrl = '{expected['download_url']}'" in script
    assert f"$PadiemUserHelperSha256 = '{expected['sha256']}'" in script
    for other in (RC6, RC7):
        assert other["download_url"] not in script
        assert other["sha256"] not in script
    trailer = connect_exe_trailer(
        install_tag=TAG, agent_url=AGENT_URL,
        user_helper_url=before[0], user_helper_sha256=before[1]).decode("ascii")
    assert f"PADIEMHELPERURL:{expected['download_url']}" in trailer
    assert f"PADIEMHELPERSHA:{expected['sha256']}" in trailer
    assert trailer.splitlines()[-1].startswith("PADIEMURL:")


def test_the_recorded_offer_is_what_the_keep_newer_rule_reads():
    """#10277 의 판정이 읽는 주소 모양을 기록된 행이 주는 주소가 그대로 만족한다."""
    row = row_for(RC5, stable=RC1, stage="all")

    async def run():
        helper = await _install_helper_pair(state_for(row, RC6))
        assert helper is not None
        url = re.search(r"\$PadiemUserHelperUrl = '([^']+)'", install_script(helper))
        assert url is not None
        matched = KEEP_URL.match(url.group(1))
        assert matched is not None
        offered = matched.group(1)
        # 설치 파일에 적힌 버전과 기록된 행의 버전이 같은 하나다.
        assert offered == RC5["version"]
        assert version_parts(offered) == version_parts(RC5["version"])
        # 이 PC 는 이미 더 새 도우미(rc7)를 들고 있다: #10277 의 비교가 "그대로 둔다"를 고른다.
        assert version_parts(RC7["version"]) > version_parts(offered)
        # 그 비교를 하는 함수와 함수가 쓰는 규칙이 설치 본문 안에 있다.
        from app.pc_pairing_agent_install import render_user_helper_install_block

        block = render_user_helper_install_block()
        assert "function Get-PadiemInstalledHelperPair {" in block
        assert "if ((Compare-PadiemReleaseVersion -Left $installed -Right $offered) -ne 1) { return $null }" in block
        assert "Get-PadiemInstalledHelperPair -Url $Url" in block
        # 판정이 $null 을 내면 설치로 흐르고, $null 이 아니면 더 새 버전을 그대로 둔다.
        assert '$script:PadiemHelperKeptNewer = $true' in block

    asyncio.run(run())


# -- 2. 채택을 기다리는 후보만 있고 기록된 안정 버전이 없을 때 ---------------

def test_a_waiting_candidate_without_a_recorded_stable_gives_no_helper_yet():
    """첫 채택 직후처럼 안정 버전이 아직 없으면 설치 파일은 도우미를 주지 않는다."""
    row = row_for(RC5, stable=None, stage="internal")

    async def run():
        assert await _install_helper_pair(state_for(row, RC6)) is None

    asyncio.run(run())
    script = install_script(None)
    # 도우미를 부르는 자리가 통째로 빠진다. 환경 설정 값이 대신 들어가지 않는다.
    assert "$PadiemUserHelperUrl" not in script
    assert "Install-PadiemUserHelper -Url $PadiemUserHelperUrl" not in script
    for known in (RC1, RC5, RC6, RC7):
        assert known["download_url"] not in script
    # 그래도 PC 연결 파일은 끝까지 만들어진다: 태그와 에이전트 주소가 그대로 있다.
    assert f"$PairingTag = '{TAG}'" in script
    assert AGENT_URL.split("?")[0] in script
    trailer = connect_exe_trailer(install_tag=TAG, agent_url=AGENT_URL).decode("ascii")
    assert f"PADIEMTAG:{TAG}" in trailer
    assert "PADIEMHELPERURL:" not in trailer
    assert trailer.splitlines()[-1].startswith("PADIEMURL:")


def test_a_waiting_candidate_never_reaches_the_install_file_even_with_no_row():
    """기록된 행이 아예 없어도 환경 설정 후보가 설치 파일로 새지 않는다."""
    async def run():
        assert await _install_helper_pair(state_for(None, RC6)) is None

    asyncio.run(run())
    script = install_script(None)
    for known in (RC1, RC5, RC6, RC7):
        assert known["download_url"] not in script
        assert known["sha256"] not in script
    assert f"$PairingTag = '{TAG}'" in script


# -- 3. #10273 의 스위치와 도우미 버전 판정은 서로를 움직이지 않는다 ----------

@pytest.mark.parametrize("switch,expected", [("", False), ("off", False), ("on", True), ("ON", True)])
def test_the_file_switch_does_not_move_the_version_judgement(monkeypatch, switch, expected):
    monkeypatch.setenv(FILES_ENV, switch)
    row = row_for(RC5, stable=RC1, stage="internal")

    async def run():
        state = state_for(row, RC6)
        return await _install_helper_pair(state)

    helper = asyncio.run(run())
    assert helper == (RC1["download_url"], RC1["sha256"])
    assert files_switch_on() is expected


def test_the_file_switch_is_opened_without_any_recorded_row(monkeypatch):
    """기록된 행이 없어 503 이어도 #10273 의 문은 그 스위치만 보고 열린다."""
    monkeypatch.setenv(FILES_ENV, "on")
    app = SimpleNamespace(
        state=SimpleNamespace(pc_helper_door_enabled=True), router=SimpleNamespace(routes=[]))
    env = {FILES_ENV: "on", "MESH_QUEUE_PC_HELPER_JOBS": "on"}
    assert pc_helper_jobs.install_pc_helper_jobs(app, env) is True
    assert app.state.pc_helper_files_enabled is True
    assert files_switch_on() is True

    async def run():
        assert await _install_helper_pair(state_for(None, RC6)) is None

    asyncio.run(run())
    monkeypatch.setenv(FILES_ENV, "off")
    assert files_switch_on() is False


@pytest.mark.parametrize("switch", ["", "on"])
def test_the_version_route_answer_is_the_same_either_way(monkeypatch, switch):
    """같은 기록된 행에서 스위치를 켜고 끄면 제공 판정이 한 글자도 다르지 않다."""
    from _support.pc_rollout_row import rollout_row

    row = rollout_row(RC5, stable=RC1, stage="internal")
    seen = {}
    for value in ("", "on"):
        monkeypatch.setenv(FILES_ENV, value)
        state = state_for(row, RC6)

        async def run():
            from app.pc_helper_rollout import device_offer, updater_offer
            from app.pc_helper_version_routes import helper_manifest

            manifest = helper_manifest(state)
            assert manifest is not None
            return (await device_offer(state, manifest), await updater_offer(state, manifest),
                    await _install_helper_pair(state))

        seen[value] = asyncio.run(run())
    assert seen[""] == seen["on"]
    assert seen[switch] == seen[""]
