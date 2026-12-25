"""#261225: 스킬 참고 미리 읽기 — 보내기 전 요청 수/순서와 서버가 싣는 칸.

화면 런타임은 실제 ``static/claw-skill-reference.js``를 Node에서 돌리고, 서버 칸은
실제 SQLite·라우트로 확인한다. 목표는 스킬 없는 계정과 설정이 꺼진 계정의 보내기 전
요청 0개, 스킬 있는 계정의 찾기 한 번, 미리 읽기 실패·계정 변경·방금 스킬 생성 뒤의
다시 읽기다.
"""
from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from pathlib import Path
from urllib.parse import quote

import httpx
import pytest

from _support.account_skill_fixture_8981 import (
    BASE, OWNER, OTHER, approve, propose, world,
)
from app.auth import SESSION_COOKIE
from sid_session_helper import sid_session_token

ROOT = Path(__file__).resolve().parents[3]
HARNESS = ROOT / "apps/padiem-chat/tests/skill_pre_read_runtime_261225.mjs"
QUERY = "?query=" + quote("보고서 점검해 줘")
SERVER_QUERY = "?query=Check%20files"


def test_skill_pre_read_request_order_and_counts():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js unavailable in this environment")
    result = subprocess.run(
        [node, str(HARNESS)], cwd=ROOT, capture_output=True, text=True,
        timeout=40, check=False,
    )
    assert result.returncode == 0, result.stderr or result.stdout
    seen = json.loads(result.stdout)
    stream = "POST /api/chat/stream"
    pref = "GET /api/claw/skills?view=preferences"
    query = "GET /api/claw/skills" + QUERY
    assert seen["boot"] == {"calls": 0, "enabled": True}
    assert seen["no_skills_boot"] == [stream]
    assert seen["no_skills_10min"] == [stream]
    assert seen["setting_off_boot"] == [stream]
    assert seen["setting_off_10min"] == [stream]
    assert seen["has_skills_boot"] == [query, stream]
    assert seen["has_skills_10min"] == [query, stream]
    assert seen["pre_read_failed"] == [pref, query, stream]
    assert seen["pre_read_failed_10min"] == [query, stream]
    assert seen["account_changed"] == [query, stream]
    assert seen["just_created"] == [pref, query, stream]
    assert seen["visibility_once_and_no_wait"] == {
        "started": [pref], "during": [query, stream], "after": [stream],
    }
    assert seen["visibility_failure"] == [query, stream]
    assert seen["late_pref_discarded"] == [query, stream]
    assert seen["late_query_discarded"] == [query, stream]


def _auth_status(world, uid=OWNER):
    settings = world.app.state.settings

    async def inner():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=world.app), base_url=BASE, timeout=10,
        ) as client:
            client.cookies.set(
                SESSION_COOKIE,
                sid_session_token(settings, uid, session_id="session_test_" + uid),
            )
            return await client.get("/api/auth/status", headers={"Accept": "application/json"})

    return asyncio.run(inner())


def test_server_reads_expose_reference_state_in_existing_skill_answers(world):
    empty = _auth_status(world)
    assert empty.status_code == 200, empty.text
    assert empty.json()["account_skill_reference"] == {
        "auto_reference_enabled": True, "has_saved_skills": False,
    }
    prefs = world.request("GET", "?view=preferences").json()
    assert (prefs["auto_reference_enabled"], prefs["has_saved_skills"]) == (True, False)
    found = world.request("GET", SERVER_QUERY).json()
    assert (found["auto_reference_enabled"], found["has_saved_skills"]) == (True, False)

    skill = approve(world, propose(world, name="Check files"))
    assert _auth_status(world).json()["account_skill_reference"] == {
        "auto_reference_enabled": True, "has_saved_skills": True,
    }
    found = world.request("GET", SERVER_QUERY).json()
    assert found["selected"]["skill_id"] == skill["skill_id"]
    assert (found["auto_reference_enabled"], found["has_saved_skills"]) == (True, True)
    assert world.request("GET", "?view=preferences").json()["has_saved_skills"] is True
    assert _auth_status(world, OTHER).json()["account_skill_reference"] == {
        "auto_reference_enabled": True, "has_saved_skills": False,
    }

    off = world.request("PATCH", "", {"auto_reference_enabled": False})
    assert off.status_code == 200, off.text
    assert _auth_status(world).json()["account_skill_reference"] == {
        "auto_reference_enabled": False, "has_saved_skills": True,
    }
    found = world.request("GET", SERVER_QUERY).json()
    assert (found["mode"], found["matches"]) == ("none", [])
    assert (found["auto_reference_enabled"], found["has_saved_skills"]) == (False, True)
    prefs = world.request("GET", "?view=preferences").json()
    assert (prefs["auto_reference_enabled"], prefs["has_saved_skills"]) == (False, True)
