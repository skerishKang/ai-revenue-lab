# -*- coding: utf-8 -*-
"""#10201 처음 써 보기 회차 수리 (1~3): 활동집 저장 단추, SNS 플랫폼 복원, 내려받기 이름."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
import shutil
import subprocess
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[1]
COUNCIL_JS = APP_ROOT / "static" / "council-app.js"
HARNESS_JS = APP_ROOT / "tests" / "_council_harness.js"
KST = timezone(timedelta(hours=9))
TODAY = datetime.now(KST).date().isoformat()


def _run(scenario: str) -> dict:
    node = shutil.which("node")
    assert node, "node runtime is required"
    env = os.environ.copy()
    env["TZ"] = "Asia/Seoul"
    completed = subprocess.run(
        [node, str(HARNESS_JS), str(COUNCIL_JS), scenario],
        capture_output=True, text=True, encoding="utf-8",
        cwd=str(APP_ROOT), env=env, timeout=60, check=False,
    )
    assert completed.stdout.strip(), completed.stdout + completed.stderr
    result = json.loads(completed.stdout)
    assert result["ok"] is True, result
    assert result["scenario"] == scenario, result
    return result["observation"]


def _names(grab: dict, key: str) -> list[str]:
    entry = grab[key]
    if entry["detailNames"]:
        return entry["detailNames"]
    return entry["downloads"]


def test_book_save_keeps_result_and_enables_save_again_with_same_name_choice():
    obs = _run("firstuse_book_sns_1221")
    after = obs["bookAfter"]
    draft = "청년 창업 간담회 활동 기록을 바탕으로 구성한 책 및 활동집 내용입니다.\n\n본문 첫 줄"
    assert after["output"] == draft, after
    assert after["resultHidden"] is False, after
    assert after["saveDisabled"] is False, after
    assert after["saveLabel"] == "저장됨", after
    assert after["storedNames"] == ["활동집 - 청년 창업 간담회 활동 기록.txt"], after
    assert after["posts"] == 1, after
    second = obs["bookSecond"]
    assert second["choiceShown"] is True, second
    assert "활동집 - 청년 창업 간담회 활동 기록.txt" in second["choiceText"], second
    assert "새 이름으로 저장 (활동집 - 청년 창업 간담회 활동 기록 (2).txt)" in second["choiceText"], second
    assert second["choiceGone"] is True and second["storedBookCount"] == 1, second
    assert obs["alerts"] == [] and obs["pageErrors"] == [], obs


def test_sns_reopen_restores_platform_from_saved_filename_tab_and_preview():
    obs = _run("firstuse_book_sns_1221")
    insta = obs["instagram"]
    assert insta["title"] == "인스타그램 게시글", insta
    assert insta["platform"] == "instagram", insta
    assert insta["previewHidden"] is False and insta["outputHidden"] is True, insta
    assert insta["output"] == "인스타 저장 본문", insta
    assert insta["notice"].startswith("SNS_인스타그램_원래행사_2026-12-21.txt를 열었습니다."), insta
    saved = obs["instagramSave"]
    assert saved["choiceShown"] is True, saved
    assert "SNS_인스타그램_원래행사_2026-12-21.txt" in saved["choiceText"], saved
    assert "SNS_인스타그램_원래행사_2026-12-21 (2).txt" in saved["choiceText"], saved

    facebook = obs["facebook"]
    assert facebook["title"] == "페이스북 게시글", facebook
    assert facebook["platform"] == "facebook", facebook
    assert facebook["previewHidden"] is False and facebook["outputHidden"] is True, facebook
    assert facebook["output"] == "페이스북 저장 본문", facebook

    # 이름에서 플랫폼을 못 찾으면 지금처럼(직전 플랫폼 유지) 본문만 연다.
    legacy = obs["legacy"]
    assert legacy["title"] == "페이스북 게시글", legacy
    assert legacy["platform"] == "facebook", legacy
    assert legacy["output"] == "옛날 SNS 본문", legacy
    assert obs["alerts"] == [] and obs["pageErrors"] == [], obs


def test_download_names_match_saved_names_for_speech_sns_meeting_book():
    obs = _run("firstuse_downloads_1221")

    def names(key: str) -> list[str]:
        grab = obs[key]
        return [entry["downloads"][0] if entry["downloads"] else "" for entry in grab.values()]

    assert names("speechNew") == [
        "축사_주민 감사의 밤_2026-11-01.hwpx",
        "축사_주민 감사의 밤_2026-11-01.docx",
        "축사_주민 감사의 밤_2026-11-01.txt",
    ], names("speechNew")
    assert names("speechReopened") == [
        "축사_원래행사_2026-12-01.hwpx",
        "축사_원래행사_2026-12-01.docx",
        "축사_원래행사_2026-12-01.txt",
    ], names("speechReopened")

    assert names("snsNew") == [
        f"SNS_인스타그램_청년 창업 간담회_{TODAY}.hwpx",
        f"SNS_인스타그램_청년 창업 간담회_{TODAY}.docx",
        f"SNS_인스타그램_청년 창업 간담회_{TODAY}.txt",
    ], names("snsNew")
    assert names("snsNoEvent") == [
        f"SNS_블로그_게시글_{TODAY}.hwpx",
        f"SNS_블로그_게시글_{TODAY}.docx",
        f"SNS_블로그_게시글_{TODAY}.txt",
    ], names("snsNoEvent")
    assert names("snsReopened") == [
        "SNS_인스타그램_원래행사_2026-12-21.hwpx",
        "SNS_인스타그램_원래행사_2026-12-21.docx",
        "SNS_인스타그램_원래행사_2026-12-21.txt",
    ], names("snsReopened")
    for key in ("snsNew", "snsNoEvent", "snsReopened"):
        for name in names(key):
            assert name.count("인스타그램") <= 1 and name.count("블로그") <= 1, (key, name)
            assert "게시글" not in name or "게시글_" in name, (key, name)

    assert names("meetingNew") == [
        "청년 창업 간담회 준비 회의.hwpx",
        "청년 창업 간담회 준비 회의.docx",
        "청년 창업 간담회 준비 회의.txt",
    ], names("meetingNew")
    assert names("meetingReopened") == [
        "원래 회의.hwpx",
        "원래 회의.docx",
        "원래 회의.txt",
    ], names("meetingReopened")

    assert names("bookLong") == [
        "활동집 - 청년 창업 간담회 활동 기록.hwpx",
        "활동집 - 청년 창업 간담회 활동 기록.docx",
        "활동집 - 청년 창업 간담회 활동 기록.txt",
    ], names("bookLong")
    assert names("bookShort") == [
        "활동집 - 10월 활동집.hwpx",
        "활동집 - 10월 활동집.docx",
        "활동집 - 10월 활동집.txt",
    ], names("bookShort")
    # HWPX/DOCX actually carry package bytes.
    for key in ("speechNew", "snsNew", "meetingNew", "bookLong"):
        for entry_key in ("councilSpeechDownloadHwpx",):
            pass
    for key, grab in obs.items():
        if not isinstance(grab, dict):
            continue
        for entry in grab.values():
            if isinstance(entry, dict) and entry.get("detailNames"):
                assert entry["detailBytes"] and entry["detailBytes"][0] > 100, (key, entry)
    assert obs["alerts"] == [] and obs["pageErrors"] == [], obs
