"""The admin PC table says why a PC's update stopped, the same whichever way the PC was seen.

One install record goes through both real readers - the PC's own helper, and the server's look at the
file - then through the real store and the real admin route. What the page draws from the answer is in
test_261225_admin_pc_update_failure_browser.py.
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[3]
for _path in (REPO / "apps/claw-connect", REPO / "apps/korean-ai-code-agent/src"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from app import pc_helper_version_routes as routes  # noqa: E402
from app.d1_sqlite import SqliteD1  # noqa: E402
from app.mesh_device_drive_store import D1MeshDeviceDriveStore  # noqa: E402
from app.pc_helper_update import helper_update_script  # noqa: E402
from claw_connect import helper_status_report as own  # noqa: E402
from kagent.local_agent_mesh_helper_ready import _file_state  # noqa: E402
from padiem_ai_core import pc_helper_ready as wire  # noqa: E402
from _support.ops_audit_helpers import database  # noqa: E402

DEVICE = "node//fixture"
NOW = datetime(2026, 12, 25, 1, 0, tzinfo=timezone.utc)
GOOD = {"status": "installed", "sha256": "a" * 64, "version": "0.3.0-rc15"}
FAILED = {**GOOD, "update_result": "run_failed", "update_failed_step": "replace", "update_failed_error": "replace_failed"}
NOTHING = {"update_result": None, "update_failed_step": None, "update_failed_error": None, "helper_version": None}
CASES = {
    "failed": (json.dumps(FAILED), {**NOTHING, "update_result": "run_failed", "update_failed_step": "replace",
                                    "update_failed_error": "replace_failed", "helper_version": "0.3.0-rc15", "install_record": None}),
    "newer-word": (json.dumps({**FAILED, "update_failed_error": "a_word_of_a_later_updater"}),
                   {**NOTHING, "update_result": "run_failed", "update_failed_step": "replace", "helper_version": "0.3.0-rc15",
                    "update_failed_error": "a_word_of_a_later_updater", "install_record": None}),
    "private": (json.dumps({**FAILED, "update_failed_step": "C:/Users/x", "update_failed_error": "C:/Users/x"}),
                {**NOTHING, "update_result": "run_failed", "helper_version": "0.3.0-rc15", "install_record": None}),
    "good": (json.dumps({**GOOD, "update_result": "current"}),
             {**NOTHING, "update_result": "current", "helper_version": "0.3.0-rc15", "install_record": None}),
    "not-installed": (json.dumps({**FAILED, "status": "not_installed"}), {**NOTHING, "install_record": "broken"}),
    "not-json": ("{half", {**NOTHING, "install_record": "broken"}),
    "empty": ("", {**NOTHING, "install_record": "broken"}),
}


def _by_the_helper(tmp_path, text):
    data = tmp_path / "ProgramData"
    (data / "Padiem").mkdir(parents=True)
    if text is not None:
        (data / "Padiem" / "helper-status.json").write_text(text, encoding="utf-8")
    places = own.Places(data=data, windows=tmp_path / "Windows", shares=tmp_path / "shares.json")
    return wire.validate_helper_own_report(own.own_state(places))


def _by_the_server(_tmp_path, text):
    return wire.validate_helper_ready(_file_state(text.encode("utf-8"))[0])


def _shown(monkeypatch, state):
    """The admin route's row for a PC whose report was ``state`` (None: it never reported)."""
    db, _ = database(full=True)
    drives = D1MeshDeviceDriveStore(SqliteD1(db))

    class Pairing:
        async def list_active_device_ids(self): return [DEVICE]
        async def list_helper_update_preferences(self, **_who): return []

    async def allowed(_request): return None

    monkeypatch.setattr(routes, "_central_admin", allowed)
    monkeypatch.setattr(routes, "current_user_id", lambda _request: "fixture")
    monkeypatch.setattr(routes, "helper_manifest", lambda _state: None)
    monkeypatch.setattr(routes, "view_only_masked", lambda _request, body: body)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        pc_device_pairing_store=Pairing(), mesh_device_drive_store=drives)))

    async def go():
        if state is not None:
            assert await drives.upsert_helper_ready(device_id=DEVICE, state=state, received_at=NOW)
        return await routes.admin_ops_pc_versions(request)

    try:
        answer = asyncio.run(asyncio.wait_for(go(), 30))
    finally:
        db.close()
    assert answer.status_code == 200, answer.body
    (row,) = json.loads(answer.body)["devices"]
    return row


@pytest.mark.parametrize("name", sorted(CASES))
@pytest.mark.parametrize("seen", [_by_the_helper, _by_the_server], ids=["helper", "server"])
def test_one_record_reads_the_same_whoever_looked(tmp_path, monkeypatch, name, seen):
    text, expected = CASES[name]
    row = _shown(monkeypatch, seen(tmp_path, text))
    assert {key: row.get(key) for key in expected} == expected
    assert "C:/" not in json.dumps(row)


def test_only_a_pc_without_a_report_has_nothing_said_about_its_record(tmp_path, monkeypatch):
    never = _shown(monkeypatch, None)
    assert never["received_at"] is None and "install_record" not in never
    missing = {**dict.fromkeys(wire.HELPER_READY_KEYS), "helper_status_present": False}
    assert _shown(monkeypatch, missing)["install_record"] == "missing"
    # The helper runs but found no record: it does not claim one is broken.
    assert _shown(monkeypatch, _by_the_helper(tmp_path, None))["install_record"] == "unknown"


def test_a_report_cannot_say_broken_beside_an_installed_release():
    broken = {**dict.fromkeys(wire.HELPER_READY_KEYS), "install_record_broken": True}
    assert wire.validate_helper_own_report(broken)["install_record_broken"] is True
    for change in ({"install_record_broken": False}, {"install_record_broken": "yes"},
                   {"helper_sha256": "a" * 64, "helper_build": "a" * 12}):
        with pytest.raises(wire.HelperReadyError):
            wire.validate_helper_ready({**broken, **change})


def test_every_word_the_updater_can_stop_a_run_with_has_a_plain_korean_reason():
    page = (REPO / "apps/padiem-chat/static/admin-ops-pc.js").read_text(encoding="utf-8")
    known = set(re.findall(r"[a-z_]{4,}", " ".join(re.findall(r'\["[^"]+", "([a-z_ ]+)"\]', page))))
    script = helper_update_script()
    #: Words of -Force, of registering or removing the updater, and of refreshing the script itself: none ends a run's record.
    elsewhere = {"force_not_permitted", "missing_fixed_source", "pending_rollback", "task_registration_failed",
                 "updater_running", "invalid_updater_pin", "updater_sha_mismatch"}
    thrown = set(re.findall(r"throw '([a-z_]+)'", script)) - elsewhere
    thrown |= {name + tail for name in re.findall(r"Read-UpdateRecord \S+ '([a-z_]+)'", script)
               for tail in re.findall(r"throw \(\$name \+ '([a-z_]+)'\)", script)}
    assert len(thrown) > 40 and thrown - known == set()
