"""Exercise the operations table with the actual static page and no live server."""
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

import pytest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

STATIC = Path(__file__).resolve().parents[1] / "static"
ORIGIN = "http://ops-pc-versions.invalid"


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
def test_admin_table_displays_versions_and_guest_does_not_request_it():
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            for admin in (False, True):
                page = browser.new_page()
                calls = []
                changes = []
                refreshes = []
                rollout = {"initialized": True, "revision": 7, "stage": "internal", "percent": 25,
                           "stable": {"version": "0.3.0-rc1"}, "target": {"version": "0.3.0-rc2", "sha256": "b" * 64},
                           "groups": {name: {"total": 1, "updated": int(name == "internal"),
                                             "failed": 0, "rollback": 0}
                                      for name in ("internal", "percentage", "remaining")}}

                def route(intercept):
                    path = urlsplit(intercept.request.url).path
                    if path == "/api/admin/session":
                        data = {"ok": True, "authenticated": admin,
                                "role": "ADMIN" if admin else None,
                                "capabilities": {"admin_hub": True, "chat_admin": True} if admin else {}}
                    elif path == "/api/admin/ops-pc-versions/rollout":
                        changes.append(intercept.request.post_data_json)
                        rollout["revision"] += 1
                        rollout["stage"] = "paused"
                        data = {"ok": True}
                    elif path == "/api/admin/ops-pc-versions/refresh-updaters":
                        refreshes.append(intercept.request.post_data_json)
                        data = {"ok": True, "source_sha256": "c" * 64, "devices": [
                            {"device_id": "node//pc-example", "action": "refresh", "reason": "source_changed"}]}
                    elif path == "/api/admin/ops-pc-versions":
                        calls.append(path)
                        data = {"ok": True, "rollout": rollout, "devices": [
                            {"device_id": "node//pc-example", "helper_version": "0.3.0-rc1",
                             "helper_build": "a" * 12, "mesh_agent_version": "2026-02-16T00:43:44.000Z",
                             "last_healthy_at": None, "received_at": "2026-11-21T01:02:03Z",
                             "update_result": "success",
                             "updater_registration": {"action": "reinstall_required", "reason": "system_denied"}},
                            {"device_id": "node//bad-version", "helper_version": "0.3.0-rc2",
                             "mesh_agent_version": "C:\\Private\\MeshAgent.exe 1.2.3",
                             "received_at": "2026-11-21T01:02:03Z"},
                            {"device_id": "node//unknown", "helper_build": None}]}
                    elif path.startswith("/api/"):
                        data = {"ok": True, "members": [], "feedback": [], "audit": []}
                    else:
                        file = STATIC / path.lstrip("/")
                        if file.is_file():
                            intercept.fulfill(path=str(file))
                        else:
                            intercept.fulfill(status=404, body="")
                        return
                    intercept.fulfill(content_type="application/json", body=json.dumps(data))

                page.route(ORIGIN + "/**", route)
                page.goto(ORIGIN + "/admin.html#pc", wait_until="domcontentloaded")
                if admin:
                    page.wait_for_selector("#opsPcVersionsBody tr")
                    rows = page.locator("#opsPcVersionsBody tr")
                    assert rows.count() == 3
                    assert rows.first.locator("td").all_inner_texts() == [
                        "…xample", "0.3.0-rc1 (aaaaaaaaaaaa) · 업데이트 완료",
                        "2026-02-16T00:43:44.000Z", "2026. 11. 21. 10:02", "자동 갱신 제외 · SYSTEM 권한 없음"]
                    assert rows.nth(1).locator("td").all_inner_texts() == [
                        "…ersion", "0.3.0-rc2", "확인 안 됨", "2026. 11. 21. 10:02", "미확인"]
                    assert "C:\\Private" not in page.locator("#opsPcVersionsBody").inner_text()
                    assert rows.last.locator("td").all_inner_texts() == [
                        "…nknown", "정보 없음", "정보 없음", "정보 없음", "미확인"]
                    assert page.locator("#opsPcVersionsHeading").inner_text() == "PC 버전 현황"
                    assert "도우미 버전 / 빌드" in page.locator("table[aria-labelledby='opsPcVersionsHeading'] thead").inner_text()
                    page.click("#opsPcVersionsReload")
                    page.wait_for_function("() => !document.getElementById('opsPcVersionsReload').disabled")
                    assert len(calls) == 2
                    assert page.locator("#opsPcRolloutBody tr").count() == 3
                    assert page.locator("#opsPcRolloutBody tr").first.locator("td").all_inner_texts()[1:] == ["1", "1", "0", "0"]
                    page.locator("#opsPcRolloutPercent").fill("30")
                    page.click("#opsPcRolloutPause")
                    page.wait_for_function("() => document.getElementById('opsPcRolloutPause').disabled && !document.getElementById('opsPcRolloutPercent').disabled")
                    assert changes == [{"action": "pause", "percent": 30, "revision": 7, "target_sha256": "b" * 64}]
                    assert page.locator("#opsPcRefreshApply").is_disabled()
                    page.click("#opsPcRefreshPreview")
                    page.wait_for_function("() => !document.getElementById('opsPcRefreshApply').disabled")
                    assert refreshes == [{"dry_run": True}]
                    page.click("#opsPcRefreshApply")
                    page.wait_for_function("() => !document.getElementById('opsPcRefreshPreview').disabled")
                    assert refreshes[-1] == {"dry_run": False, "source_sha256": "c" * 64}
                else:
                    page.wait_for_selector("#gatePanel:not([hidden])")
                    page.wait_for_load_state("networkidle")
                    assert not calls and not changes and not refreshes and not page.locator("#opsPcVersionsBody").is_visible()
                page.close()
        finally:
            browser.close()


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
def test_refresh_failure_surfaces_server_reason_and_base_version():
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            page = browser.new_page()
            rollout = {"initialized": False, "revision": 0, "stage": None, "percent": 25,
                       "stable": None, "target": None,
                       "candidate": {"version": "0.3.0-rc2", "sha256": "b" * 64,
                                     "release_manifest_sha256": "c" * 64, "refusal": None},
                       "groups": {name: {"total": 0, "updated": 0, "failed": 0, "rollback": 0}
                                  for name in ("internal", "percentage", "remaining")}}

            def route(intercept):
                path = urlsplit(intercept.request.url).path
                if path == "/api/admin/session":
                    data = {"ok": True, "authenticated": True, "role": "ADMIN",
                            "capabilities": {"admin_hub": True, "chat_admin": True}}
                    status = 200
                elif path == "/api/admin/ops-pc-versions":
                    data = {"ok": True, "devices": [], "rollout": rollout}
                    status = 200
                elif path == "/api/admin/ops-pc-versions/refresh-updaters":
                    data = {"ok": False, "error": {"code": "canonical_session_required"}}
                    status = 401
                elif path.startswith("/api/"):
                    data = {"ok": True, "members": [], "feedback": [], "audit": []}
                    status = 200
                else:
                    file = STATIC / path.lstrip("/")
                    intercept.fulfill(path=str(file)) if file.is_file() else intercept.fulfill(status=404, body="")
                    return
                intercept.fulfill(status=status, content_type="application/json", body=json.dumps(data))

            page.route(ORIGIN + "/**", route)
            page.goto(ORIGIN + "/admin.html#pc", wait_until="domcontentloaded")
            page.wait_for_function("() => !document.getElementById('opsPcVersionsReload').disabled")
            page.click("#opsPcRefreshPreview")
            page.wait_for_function(
                "() => document.getElementById('opsPcRefreshStatus').textContent.includes('후보를 먼저 채택하세요')")
            text = page.locator("#opsPcRefreshStatus").inner_text()
            assert "관리자 세션을 확인할 수 없습니다" in text
            assert "[object Object]" not in text
            assert "어떤 PC에도 도우미를 주지 않습니다" in page.locator("#opsPcRolloutSummary").inner_text()
            assert page.locator("#opsPcRolloutAdopt").is_visible()
            assert not page.locator("#opsPcRolloutNext").is_visible()
            page.close()
        finally:
            browser.close()


@pytest.mark.skipif(sync_playwright is None, reason="playwright is not installed")
@pytest.mark.parametrize("width", [1440, 390])
def test_a_waiting_candidate_is_adopted_only_after_the_confirmation(width):
    """Stage, target and candidate are shown; cancelling sends nothing; a refusal is explained."""
    def snapshot(rc, digit):
        return {"version": f"0.3.0-rc{rc}", "sha256": digit * 64}

    rollout = {"initialized": True, "revision": 7, "stage": "all", "percent": 10,
               "stable": snapshot(6, "a"), "target": snapshot(7, "b"),
               "candidate": {**snapshot(15, "c"), "release_manifest_sha256": "d" * 64, "refusal": None},
               "groups": {name: {"total": 1, "updated": 0, "failed": 0, "rollback": 0}
                          for name in ("internal", "percentage", "remaining")}}
    sent, asked, answers = [], [], [(409, {"error": "candidate_files_mismatch"}), (200, {"ok": True})]

    def route(intercept):
        path = urlsplit(intercept.request.url).path
        status = 200
        if path == "/api/admin/session":
            data = {"ok": True, "authenticated": True, "role": "ADMIN",
                    "capabilities": {"admin_hub": True, "chat_admin": True}}
        elif path == "/api/admin/ops-pc-versions/rollout":
            sent.append(intercept.request.post_data_json)
            status, data = answers.pop(0)
            if status == 200:
                rollout.update(revision=8, stage="internal", stable=rollout["target"],
                               target=snapshot(15, "c"), candidate=None)
        elif path == "/api/admin/ops-pc-versions":
            data = {"ok": True, "devices": [], "rollout": rollout}
        elif path.startswith("/api/"):
            data = {"ok": True, "members": [], "feedback": [], "audit": []}
        else:
            file = STATIC / path.lstrip("/")
            intercept.fulfill(path=str(file)) if file.is_file() else intercept.fulfill(status=404, body="")
            return
        intercept.fulfill(status=status, content_type="application/json", body=json.dumps(data))

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": width, "height": 900})
            page.route(ORIGIN + "/**", route)
            page.goto(ORIGIN + "/admin.html#pc", wait_until="domcontentloaded")
            adopt = page.locator("#opsPcRolloutAdopt")
            adopt.wait_for(state="visible")
            assert page.locator("#opsPcRolloutSummary").inner_text() == (
                "지금 단계 전체 · 지금 목표 0.3.0-rc7 · 안정 0.3.0-rc6")
            assert page.locator("#opsPcRolloutCandidate").inner_text() == "채택 대기 0.3.0-rc15"
            _shot(page, f"waiting-{width}")

            def answer(accept):
                page.once("dialog", lambda box: (asked.append(box.message),
                                                 box.accept() if accept else box.dismiss()))
                adopt.click()

            answer(False)
            assert sent == []
            assert "0.3.0-rc7 → 0.3.0-rc15" in asked[0] and "전체 → 내부 PC" in asked[0]
            assert "새로 연결하는 PC: 0.3.0-rc7 제공" in asked[0]
            answer(True)
            page.locator("#opsPcRolloutStatus", has_text="게시된 파일이 후보의 해시와 다르거나").wait_for()
            answer(True)
            page.wait_for_function("() => document.getElementById('opsPcRolloutAdopt').hidden")
            assert sent == [{"action": "adopt", "revision": 7, "candidate_sha256": "c" * 64,
                             "candidate_manifest_sha256": "d" * 64}] * 2
            assert page.locator("#opsPcRolloutSummary").inner_text() == (
                "지금 단계 내부 PC · 지금 목표 0.3.0-rc15 · 안정 0.3.0-rc7")
            _shot(page, f"adopted-{width}")
        finally:
            browser.close()


def _shot(page, name):
    folder = os.environ.get("PC_ROLLOUT_SHOTS")
    if folder:
        page.locator("#opsPcRollout").screenshot(path=str(Path(folder) / f"{name}.png"))
