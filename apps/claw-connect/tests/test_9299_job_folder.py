"""#9299 - the user helper never needs a folder under C:\\ProgramData\\Padiem for its job records.

An earlier build (made while the user-profile job records of #9194 were missing from main) tried to create
C:\\ProgramData\\Padiem\\user-helper-jobs, which an ordinary user may not do (WinError 5), and ended in a
crash window. Current sources keep the records in the user's own profile and fall back to the legacy command lock
when that folder is unusable.
"""
from __future__ import annotations

import ast
from pathlib import Path

from claw_connect import user_command_admission

SOURCES = Path(__file__).resolve().parents[1]


def test_no_source_names_the_old_program_data_job_folder():
    offenders = [str(path.relative_to(SOURCES)) for path in list(SOURCES.glob("claw_connect/*.py")) + [SOURCES / "user_helper_entry.py"]
                 if "user-helper-jobs" in path.read_text(encoding="utf-8")]
    assert offenders == []


def test_the_job_records_live_in_the_user_profile(monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", r"C:\Users\fixture\AppData\Local")
    monkeypatch.setattr(user_command_admission.os, "name", "nt")
    directory = user_command_admission.user_jobs_directory()
    assert directory is not None and directory.parts[-2:] == ("Padiem", "helper-jobs")
    assert "ProgramData" not in str(directory)


def test_an_unusable_job_folder_disables_admission_instead_of_raising(monkeypatch, tmp_path):
    monkeypatch.setattr(user_command_admission, "user_jobs_directory", lambda: tmp_path / "Padiem" / "helper-jobs")

    def refused(directory):
        raise PermissionError(5, "access denied")

    monkeypatch.setattr(user_command_admission, "_ensure_user_only_folder", refused)
    assert user_command_admission.production_admission() is None
