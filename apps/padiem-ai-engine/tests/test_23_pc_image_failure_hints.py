"""#23: file-not-found, stalled download and network refusal have truthful hints."""
from app.claw_pc_query_step_driver import _pc_refusal_hint


def test_image_download_failure_hints_are_distinct_and_do_not_guess_path():
    download = _pc_refusal_hint("pc_file_download_failed")
    idle = _pc_refusal_hint("pc_file_download_stalled")
    absent = _pc_refusal_hint("pc_file_not_found")
    assert "MeshCentral" in download
    assert "\uc804\uc1a1\uc774 \uba48\ucdb0" in idle
    assert "\ucc3e\uc9c0 \ubabb\ud588\uc2b5\ub2c8\ub2e4" in absent
    assert len({download, idle, absent}) == 3
