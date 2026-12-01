"""PC approved absolute-path mapping and path-escape refusals."""
from app.oracle_mesh_pc_paths import _pc_files_pick_root


def entry(path, label):
    return {"root_ref": None, "label": label, "path": path}


def test_drive_and_unicode_absolute_paths():
    roots = [entry("D:/", "D:")]
    assert _pc_files_pick_root(roots, "d:\\[작업]\\[01_폴더]\\자료") == (
        "D:/", "[작업]/[01_폴더]/자료")
    assert _pc_files_pick_root(roots, "D:/내 문서/사진/") == ("D:/", "내 문서/사진")
    assert _pc_files_pick_root(roots, "d:/") == ("D:/", "")
    assert _pc_files_pick_root(roots, "D:") == ("D:", "")


def test_deepest_approved_folder_and_segment_boundary():
    roots = [entry("C:/", "drive"), entry("C:/Work", "work"),
             entry("c:/work/team", "team")]
    assert _pc_files_pick_root(roots, "C:\\WORK\\TEAM\\memo.txt") == (
        "c:/work/team", "memo.txt")
    assert _pc_files_pick_root(roots, "c:/work/other") == ("C:/Work", "other")
    assert _pc_files_pick_root([entry("C:/Work", "work")], "C:/Working/a") is None


def test_outside_dot_segments_ads_unc_and_device_are_denied():
    roots = [entry("D:/Allowed", "allowed")]
    paths = ("C:/Allowed/file", "D:/Other/file", "D:/Allowed/../secret",
             "D:/Allowed/./file", "D:/Allowed/file:stream",
             "D:/Allowed/a//b", "D:/Allowed/a\\..\\b",
             "\\\\server\\share\\a", "\\\\?\\D:\\Allowed\\a",
             "\\\\.\\D:\\Allowed\\a", "/D:/Allowed/a")
    for path in paths:
        assert _pc_files_pick_root(roots, path) is None, path


def test_relative_and_labeled_paths_are_unchanged():
    roots = [entry("C:/Team", "team"), entry("D:/Data", "data")]
    assert _pc_files_pick_root(roots, "data/report.csv") == ("D:/Data", "report.csv")
    assert _pc_files_pick_root(roots, "report.csv") is None
    one = [entry("D:/Data", "data")]
    assert _pc_files_pick_root(one, "report.csv") == ("D:/Data", "report.csv")
    assert _pc_files_pick_root(one, "data/report.csv") == ("D:/Data", "report.csv")
    assert _pc_files_pick_root(one, "data/../secret") is None
