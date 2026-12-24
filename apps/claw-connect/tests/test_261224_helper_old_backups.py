"""#9124: the helper also cleans the day folders the server's own command left on a drive."""
from __future__ import annotations

import os
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1]
for _path in (str(APP), str(APP / "tests" / "_support")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from claw_connect import helper_backup_store as backups  # noqa: E402
from claw_connect.helper_recycle_bin import RecycleUnavailable  # noqa: E402
from plain_rights import plain_rights  # noqa: E402,F401

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows rights and Recycle Bin")
ORIGINAL = "20261201093000-0a1b2c3d-문서_글.txt"


def _day(ago: int) -> str:
    return (date.today() - timedelta(days=ago)).isoformat()


def _old_day(place: Path, name: str, *files: str) -> Path:
    folder = place / name
    folder.mkdir(parents=True)
    for file in files or (ORIGINAL,):
        (folder / file).write_bytes(b"old lane")
    return folder


def _junction(link: Path, to: Path) -> None:
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(to)], check=True, capture_output=True, timeout=30)


@pytest.fixture()
def place(tmp_path):
    """A drive's backup folder on which this user's helper has already kept something."""
    folder = tmp_path / "backup"
    (backups.own_store(folder) / backups.KEEP_DAYS_FILE).write_text("7", encoding="ascii")
    return folder


@pytest.fixture()
def sent(monkeypatch):
    names = []

    def recycle(path):
        names.append(os.path.basename(path))
        os.rename(path, path + ".in-bin")

    monkeypatch.setattr(backups, "recycle", recycle)
    return names


def _next_day(place: Path) -> None:
    (backups.own_store(place) / backups.OLD_DAYS_MARKER).write_text(_day(1), encoding="ascii")


def test_only_the_commands_own_days_past_the_period_leave_and_once_a_day(place, sent):
    for ago in (30, 7, 6, 0):
        _old_day(place, _day(ago))
    backups.clean_all([place])
    assert sorted(sent) == sorted([_day(30), _day(7)])
    assert (place / _day(6) / ORIGINAL).is_file() and (place / _day(0) / ORIGINAL).is_file()
    _old_day(place, _day(8))
    backups.clean_all([place])
    assert len(sent) == 2 and (place / _day(8)).is_dir()
    _next_day(place)
    backups.clean_all([place])
    assert sent[2:] == [_day(8)]


def test_what_is_not_the_commands_stays(place, sent, tmp_path):
    names = ("내 폴더", "2026-1-1", "2026-13-45", "2026-01-01 복사본", "20260101", "２０２６-01-01")
    for name in names:
        _old_day(place, name)
    mine = _old_day(place, _day(20), ORIGINAL, "내가 넣은 글.txt")
    (place / _day(21)).write_bytes(b"a file named like a day")
    outside = _old_day(tmp_path, "밖")
    _junction(place / _day(22), outside)
    inner = _old_day(place, _day(23))
    _junction(inner / ORIGINAL.replace("0a", "0b"), outside)
    backups.clean_all([place])
    assert sent == [] and all((place / name / ORIGINAL).is_file() for name in names)
    assert (mine / "내가 넣은 글.txt").is_file() and (place / _day(21)).is_file()
    assert (outside / ORIGINAL).read_bytes() == b"old lane" and os.path.lexists(place / _day(22))


def test_a_backup_folder_that_is_a_link_is_not_followed(place, sent, tmp_path):
    outside = tmp_path / "밖"
    _old_day(outside, _day(30))
    linked = tmp_path / "linked"
    _junction(linked, outside)
    before = sorted(entry.name for entry in outside.iterdir())
    backups.clean_all([place, linked])
    assert sent == [] and sorted(entry.name for entry in outside.iterdir()) == before


@pytest.mark.parametrize("refusal", [RecycleUnavailable("no bin"), PermissionError(13, "denied")])
def test_what_cannot_go_to_the_bin_stays_and_is_asked_again_the_next_day(place, monkeypatch, refusal):
    asked = []

    def recycle(path):
        asked.append(os.path.basename(path))
        raise refusal

    monkeypatch.setattr(backups, "recycle", recycle)
    kept = [_old_day(place, _day(ago)) for ago in (9, 8)]
    backups.clean_all([place])
    assert sorted(asked) == sorted([_day(9), _day(8)])
    assert all((folder / ORIGINAL).read_bytes() == b"old lane" for folder in kept)
    backups.clean_all([place])
    assert len(asked) == 2
    _next_day(place)
    backups.clean_all([place])
    assert len(asked) == 4 and all(folder.is_dir() for folder in kept)


def test_a_day_this_user_may_not_move_stays_as_it_is(place, plain_rights):  # noqa: F811
    """The real bin code, on a folder whose rights refuse this user the deletion."""
    kept = _old_day(place, _day(9))
    who = "*" + backups._security().current_user_sid()
    for folder, rights in ((kept, "(DE,DC)"), (place, "(DC)")):
        subprocess.run(["icacls", str(folder), "/deny", who + ":" + rights], check=True, capture_output=True, timeout=30)
    try:
        backups.clean_all([place])
        assert (kept / ORIGINAL).read_bytes() == b"old lane"
    finally:
        for folder in (place, kept):
            subprocess.run(["icacls", str(folder), "/remove:d", who], check=True, capture_output=True, timeout=30)


def test_the_commands_own_marker_is_neither_read_nor_written(place, sent):
    marker = place / backups.PRUNE_MARKER
    marker.write_text(_day(0), encoding="ascii")
    _old_day(place, _day(9))
    backups.clean_all([place])
    assert sent == [_day(9)] and marker.read_text(encoding="ascii") == _day(0)


def test_a_drive_the_helper_has_not_written_on_is_cleaned_by_the_period_another_has(place, sent, tmp_path):
    other = tmp_path / "other"
    _old_day(other, _day(9))
    quiet = tmp_path / "quiet"
    _old_day(quiet, _day(1))
    backups.clean_all([place, other, quiet, tmp_path / "없는 드라이브"])
    assert sent == [_day(9)] and [entry.name for entry in quiet.iterdir()] == [_day(1)]


def test_without_a_period_from_the_server_nothing_is_cleaned(sent, tmp_path):
    other = tmp_path / "other"
    _old_day(other, _day(90))
    backups.clean_all([other])
    assert sent == [] and [entry.name for entry in other.iterdir()] == [_day(90)]
