"""Engine PC 도구 설명은 files_write를 건넬 때만 그 이름을 안내한다."""
from __future__ import annotations

from app import pc_tools_turn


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


def test_with_files_write_read_descriptions_point_to_it():
    tools = _descriptions(["query_drives", "files_list", "files", "files_write"])
    hint = " If the request ends with changing a file, choose files_write."
    assert tools["files_list"].endswith(hint)
    assert tools["files"].endswith(hint)
