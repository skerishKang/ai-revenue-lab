"""A console writes its own start time without asking WMI, and the stop still finds the same number."""
from __future__ import annotations

import sys

import pytest

from _powershell_console import run_console
from kagent import local_agent_meshcentral_command_port as port
from kagent.local_agent_meshcentral_dispatch_job import own_start_time_ps

DISPATCH = "dsp_" + "a" * 32


def test_no_command_that_starts_asks_wmi_about_itself():
    for script in (port._wrap("'x'", DISPATCH, "host"), port._file_dispatch_console_script("'x'", DISPATCH, "host")):
        assert "StartTime" in script and "ProcessId=$PID" not in script


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell")
def test_the_written_time_is_the_one_wmi_gives_for_that_process(tmp_path):
    marker = tmp_path / "marker.pid"
    # Several processes: the last digit WMI drops is zero for one in ten.
    for _ in range(5):
        marker.unlink(missing_ok=True)
        wmi = run_console(
            "$m='" + str(marker) + "';" + own_start_time_ps("$m")
            + "[string](Get-CimInstance Win32_Process -Filter \"ProcessId=$PID\").CreationDate.ToFileTime()", tmp_path)
        assert marker.read_text("ascii").strip() == wmi.stdout.strip().decode("ascii") != ""
