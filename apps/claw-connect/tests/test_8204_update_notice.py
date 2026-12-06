import json

import pytest

from claw_connect.user_helper_update_notice import UpdateNotice


def test_disabled_update_notifies_once_per_version_and_injected_clock(tmp_path):
    status = tmp_path / "helper-status.json"
    shown, marked = [], []
    now = [0]
    notice = UpdateNotice(status, clock=lambda: now[0],
                          notified=lambda: marked[-1] if marked else None,
                          mark=marked.append, show=shown.append)

    def report(version, auto=False, result="available"):
        status.write_text(json.dumps({"status": "installed", "update_result": result,
                                      "auto_update": auto, "update_available_version": version}))

    report("0.4.0", auto=True)
    notice()
    assert not shown
    report("0.4.0")
    now[0] += 30
    notice()
    now[0] += 30
    notice()
    assert shown == marked == ["0.4.0"]
    report("0.5.0")
    now[0] += 30
    notice()
    assert shown == marked == ["0.4.0", "0.5.0"]


def test_the_same_poll_runs_the_share_refresh_and_its_failure_never_costs_the_notice(tmp_path):
    status = tmp_path / "helper-status.json"
    shown, marked, refreshed = [], [], []
    now = [0]
    notice = UpdateNotice(status, clock=lambda: now[0],
                          notified=lambda: marked[-1] if marked else None,
                          mark=marked.append, show=shown.append,
                          also=lambda: refreshed.append(now[0]))
    status.write_text(json.dumps({"status": "installed", "update_result": "available",
                                  "auto_update": False, "update_available_version": "0.5.0"}))

    # The refresh rides the notice's own 30-second rate; it is not a second timer.
    notice()
    notice()
    assert refreshed == [0]
    now[0] += 30
    notice()
    assert refreshed == [0, 30]
    assert shown == marked == ["0.5.0"]

    def broken():
        raise RuntimeError("synthetic share read failure")

    failing = UpdateNotice(status, clock=lambda: 0,
                           notified=lambda: None, mark=marked.append, show=shown.append,
                           also=broken)
    with pytest.raises(RuntimeError):
        broken()
    failing()  # the notice absorbs it
    assert shown == ["0.5.0", "0.5.0"]
