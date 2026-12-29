"""#3782 step 1 — PC browser lane contracts (no network, no real browser)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

_LOCAL_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_LOCAL_SRC) not in sys.path:
    sys.path.insert(0, str(_LOCAL_SRC))

from kagent import pc_browser_child, pc_browser_tools
from kagent.pc_browser_tools import (
    BROWSER_ACT_TOOL_ID,
    BROWSER_OPEN_TOOL_ID,
    BROWSER_READ_TOOL_ID,
    BROWSER_SCREENSHOT_TOOL_ID,
    MAX_INLINE_TEXT,
    PcBrowserError,
    PcBrowserSession,
    _backend_browser_found,
    _mcp_command,
    needs_confirmation,
    page_title,
    parse_snapshot,
    read_stored,
    resolve_target,
    store_text,
    tool_specs,
    validate_arguments,
)

SNAPSHOT = """### Page
- Page URL: https://example.com/after
- Page Title: After page
### Snapshot
```yaml
- main [ref=e2]:
  - heading "공지사항" [level=1] [ref=e4]
  - paragraph [ref=e7]: 첫 번째 문단입니다.
  - link "Learn more" [ref=e13] [cursor=pointer]:
    - /url: https://example.org/notice
  - textbox "검색" [ref=e20]
```"""


class FakeClient:
    """Stands in for the pinned MCP child process."""

    def __init__(self, snapshot: str = SNAPSHOT, *, fail: bool = False) -> None:
        self.snapshot = snapshot
        self.fail = fail
        self.calls: list[tuple[str, dict]] = []
        self.closed = False

    def call_tool(self, name, arguments=None):
        self.calls.append((name, dict(arguments or {})))
        if self.fail:
            return {"isError": True, "content": []}
        if name == "browser_snapshot":
            return {"content": [{"type": "text", "text": self.snapshot}]}
        if name == "browser_navigate":
            return {"content": [{"type": "text", "text": "### Page\n- Page URL: " + arguments["url"]}]}
        return {"content": [{"type": "text", "text": "done"}]}

    def close(self):
        self.closed = True


def test_parse_snapshot_keeps_text_title_and_link_url():
    nodes = parse_snapshot(SNAPSHOT)
    assert page_title(SNAPSHOT) == "After page"
    assert {"role": "heading", "name": "공지사항", "ref": "e4", "url": ""} in nodes
    assert {"role": "paragraph", "name": "첫 번째 문단입니다.", "ref": "e7", "url": ""} in nodes
    assert {"role": "link", "name": "Learn more", "ref": "e13",
            "url": "https://example.org/notice"} in nodes


def test_open_rejects_private_and_invalid_addresses_before_the_browser_is_asked():
    client = FakeClient()
    session = PcBrowserSession(client)
    for url in ("http://192.168.0.1/x", "http://127.1:8080", "file:///C:/x.html", "javascript:alert(1)"):
        with pytest.raises(PcBrowserError) as excinfo:
            session.open(url)
        assert excinfo.value.code == "browser_url_rejected"
    assert client.calls == []


def test_open_uses_the_canonical_url_and_reports_the_page():
    client = FakeClient()
    result = PcBrowserSession(client).open("https://example.com")
    assert result["state"] == "opened"
    assert client.calls[0] == ("browser_navigate", {"url": "https://example.com/"})
    assert result["title"] == "After page"


def test_read_returns_body_and_links_but_no_form_values():
    session = PcBrowserSession(FakeClient())
    session.open("https://example.com")
    result = session.read()
    assert "첫 번째 문단입니다." in result["text"]
    assert result["links"] == [{"name": "Learn more", "url": "https://example.org/notice"}]
    assert "검색" not in result["text"]
    encoded = json.dumps(result, ensure_ascii=False)
    for forbidden in ("cookie", "password", "localStorage", "<html", "e7"):
        assert forbidden not in encoded


def test_long_page_text_is_stored_under_a_handle_and_read_back():
    long_text = "가" * (MAX_INLINE_TEXT + 64)
    stored = store_text(long_text)
    assert stored["truncated"] == "true"
    assert len(stored["handle"]) == 64
    chunk = read_stored(stored["handle"], 0, 4096)
    assert chunk["text"].startswith("가")


def test_confirmation_is_required_for_login_payment_post_send_and_delete():
    assert needs_confirmation("Sign in")
    assert needs_confirmation("로그인")
    assert needs_confirmation("결제하기")
    assert needs_confirmation("게시")
    assert needs_confirmation("Send")
    assert needs_confirmation("삭제")
    assert not needs_confirmation("다음")


def test_click_on_a_confirm_action_asks_instead_of_executing():
    snapshot = SNAPSHOT.replace(
        '- link "Learn more" [ref=e13] [cursor=pointer]:',
        '- link "Sign in" [ref=e13] [cursor=pointer]:')
    client = FakeClient(snapshot)
    session = PcBrowserSession(client)
    session.open("https://example.com")
    session.read()
    client.calls.clear()
    result = session.act(action="click", text="Sign in")
    assert result["state"] == "needs_confirmation"
    assert "실행할까요" in result["question"]
    assert [name for name, _ in client.calls] == ["browser_snapshot"]


def test_click_passes_target_ref_and_element_name_to_the_browser():
    client = FakeClient()
    session = PcBrowserSession(client)
    session.open("https://example.com")
    result = session.act(action="click", name="Learn more")
    assert result["state"] == "acted"
    assert ("browser_click", {"target": "e13", "element": "Learn more"}) in client.calls


def test_type_requires_a_value_and_sends_it():
    client = FakeClient()
    session = PcBrowserSession(client)
    session.open("https://example.com")
    with pytest.raises(PcBrowserError):
        session.act(action="type", name="검색")
    session.act(action="type", name="검색", value="공지")
    assert ("browser_type", {"target": "e20", "element": "검색", "text": "공지"}) in client.calls


def test_target_resolution_prefers_an_exact_name_and_refuses_ambiguity():
    nodes = [{"role": "link", "name": "더 보기", "ref": "e1", "url": ""},
             {"role": "link", "name": "더 보기 전체", "ref": "e2", "url": ""}]
    assert resolve_target(nodes, text="더 보기", role=None, name=None)["ref"] == "e1"
    with pytest.raises(PcBrowserError) as ambiguous:
        resolve_target([{"role": "link", "name": "같은 이름", "ref": "e1", "url": ""},
                        {"role": "link", "name": "같은 이름", "ref": "e2", "url": ""}],
                       text=None, role=None, name="같은 이름")
    assert ambiguous.value.code == "browser_target_ambiguous"
    with pytest.raises(PcBrowserError) as missing:
        resolve_target(nodes, text="없음", role=None, name=None)
    assert missing.value.code == "browser_target_not_found"


def test_argument_validation_is_a_closed_shape():
    assert validate_arguments(BROWSER_OPEN_TOOL_ID, {"url": "https://example.com"}) == {"url": "https://example.com"}
    for tool_id, arguments in (
        (BROWSER_READ_TOOL_ID, {"cookie": "x"}),
        (BROWSER_OPEN_TOOL_ID, {"url": "https://example.com", "javascript": "alert(1)"}),
        (BROWSER_ACT_TOOL_ID, {"action": "evaluate"}),
        (BROWSER_SCREENSHOT_TOOL_ID, {"fullPage": True}),
        ("claw.pc.read_file", {"path": "x"}),
    ):
        with pytest.raises(PcBrowserError):
            validate_arguments(tool_id, arguments)


def test_tool_specs_expose_only_the_four_bounded_tools():
    specs = {spec.id: spec for spec in tool_specs()}
    assert set(specs) == {BROWSER_OPEN_TOOL_ID, BROWSER_READ_TOOL_ID,
                          BROWSER_SCREENSHOT_TOOL_ID, BROWSER_ACT_TOOL_ID}
    assert specs[BROWSER_OPEN_TOOL_ID].approval_policy.name == "NOT_REQUIRED"
    assert specs[BROWSER_ACT_TOOL_ID].approval_policy.name == "EXTERNAL_AUTHORIZATION"


def test_child_answers_one_json_document(monkeypatch, capsys):
    monkeypatch.setattr(pc_browser_child, "PcBrowserSession", lambda: PcBrowserSession(FakeClient()))
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO(json.dumps(
        {"tool_id": BROWSER_OPEN_TOOL_ID, "arguments": {"url": "https://example.com"}})))
    assert pc_browser_child.main([]) == 0
    answer = json.loads(capsys.readouterr().out)
    assert answer["ok"] == "true"
    assert answer["result"]["state"] == "opened"
    assert len(answer["request_id"]) == 32


def test_child_refuses_a_private_url_without_a_traceback(monkeypatch, capsys):
    monkeypatch.setattr(pc_browser_child, "PcBrowserSession", lambda: PcBrowserSession(FakeClient()))
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO(json.dumps(
        {"tool_id": BROWSER_OPEN_TOOL_ID, "arguments": {"url": "http://10.0.0.8/"}})))
    assert pc_browser_child.main([]) == 1
    answer = json.loads(capsys.readouterr().out)
    assert answer == {**answer, "ok": "false", "code": "browser_url_rejected"}


# ------------------------------------------------ missing-prerequisite fallback
def test_missing_npx_turns_only_the_browser_lane_off_with_guidance(monkeypatch):
    """No Node.js on the PC: the lane is off with guidance — never an install
    failure and never a crash of the other connector lanes."""
    monkeypatch.setattr(pc_browser_tools.shutil, "which", lambda name: None)
    with pytest.raises(PcBrowserError) as excinfo:
        _mcp_command()
    assert excinfo.value.code == "browser_unavailable"
    guidance = str(excinfo.value)
    assert "Node.js" in guidance and "18" in guidance


def test_missing_backend_browser_turns_only_the_browser_lane_off_with_guidance(monkeypatch):
    """Node is present but no Chrome/Edge: the same closed code, guidance
    naming the browser to install."""
    monkeypatch.setattr(
        pc_browser_tools.shutil, "which",
        lambda name: "npx" if name.startswith("npx") else None)
    monkeypatch.setattr(pc_browser_tools, "_backend_browser_found", lambda backend: False)
    with pytest.raises(PcBrowserError) as excinfo:
        _mcp_command()
    assert excinfo.value.code == "browser_unavailable"
    assert "Chrome" in str(excinfo.value)


def test_backend_browser_probe_checks_the_standard_windows_locations(tmp_path, monkeypatch):
    monkeypatch.setattr(pc_browser_tools.shutil, "which", lambda name: None)
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    monkeypatch.delenv("ProgramFiles(x86)", raising=False)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    assert _backend_browser_found("chrome") is False
    installed = tmp_path / "Google" / "Chrome" / "Application" / "chrome.exe"
    installed.parent.mkdir(parents=True)
    installed.write_bytes(b"MZ")
    assert _backend_browser_found("chrome") is True
    assert _backend_browser_found("opera") is False  # an unsupported backend stays off


def test_child_refusal_keeps_the_guidance_message(monkeypatch):
    monkeypatch.setattr(pc_browser_tools, "_backend_browser_found", lambda backend: False)
    answer = pc_browser_child.run(
        {"tool_id": BROWSER_OPEN_TOOL_ID, "arguments": {"url": "https://example.com"}})
    assert answer["ok"] == "false"
    assert answer["code"] == "browser_unavailable"
    assert "Chrome" in answer["message"]


def test_user_browser_dirs_stay_under_local_appdata(tmp_path, monkeypatch):
    system_root = tmp_path / "Windows"
    local = tmp_path / "Users" / "member" / "AppData" / "Local"
    monkeypatch.setenv("SystemRoot", str(system_root))
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    assert pc_browser_tools.work_profile_dir() == local / "PadiemClaw" / "browser-work-profile"
    assert pc_browser_tools.output_dir() == local / "PadiemClaw" / "browser-output"


def test_service_account_browser_dirs_stay_outside_windows(tmp_path, monkeypatch):
    """A service account's LOCALAPPDATA is under Windows, so its browser paths use ProgramData."""
    system_root = tmp_path / "Windows"
    local = system_root / "System32" / "config" / "systemprofile" / "AppData" / "Local"
    program_data = tmp_path / "ProgramData"
    monkeypatch.setenv("SystemRoot", str(system_root))
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("ProgramData", str(program_data))
    profile = pc_browser_tools.work_profile_dir()
    output = pc_browser_tools.output_dir()
    assert profile == program_data / "PadiemClaw" / "browser-work-profile"
    assert output == program_data / "PadiemClaw" / "browser-output"
    assert not pc_browser_tools._inside_system_root(profile)
    assert not pc_browser_tools._inside_system_root(output)
    monkeypatch.setattr(
        pc_browser_tools.shutil, "which",
        lambda name: "npx.cmd" if name.startswith("npx") else None)
    monkeypatch.setattr(pc_browser_tools, "_backend_browser_found", lambda backend: True)
    command = _mcp_command()
    assert command[command.index("--user-data-dir") + 1] == str(profile)
    assert command[command.index("--output-dir") + 1] == str(output)
