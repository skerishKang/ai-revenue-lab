"""Engine PC 도구 설명은 읽기 도구에 files_write 안내를 붙이지 않는다."""
from __future__ import annotations

from app import pc_tools_turn

MAIN_FILES_LIST = (
    "List the names inside one PC drive or folder only. A pasted absolute Windows path inside an "
    "approved folder or drive is supported after server validation; never read file contents."
)
MAIN_FILES = "Read the requested PC file contents only when the user's turn asks for contents."
WRITE_DESCRIPTION = (
    "Save, rename, move or delete one PC file, or create a folder; find or read it first "
    "when needed. Do not choose it for read-only requests. Every change keeps the "
    "original in a backup on the same drive and reports where it went."
)


def _descriptions(scopes):
    return {tool.name: tool.description
            for tool in pc_tools_turn.definitions({"allowed_scopes": scopes})}


def test_without_files_write_no_definition_mentions_it():
    for scopes in (
        ["query_drives", "files_list", "files"],
        ["query_drives", "files_list"],
        ["query_drives", "files"],
        ["files_list"],
        ["files"],
    ):
        tools = _descriptions(scopes)
        assert "files_write" not in tools
        assert all("files_write" not in description for description in tools.values()), scopes


def test_with_files_write_read_descriptions_stay_main_and_write_is_unchanged():
    tools = _descriptions(["query_drives", "files_list", "files", "files_write"])
    assert tools["files_list"] == MAIN_FILES_LIST
    assert tools["files"] == MAIN_FILES
    assert "choose files_write" not in tools["files_list"]
    assert "choose files_write" not in tools["files"]
    assert tools["files_write"] == WRITE_DESCRIPTION
