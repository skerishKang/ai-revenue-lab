"""Engine PC files_write 설명은 기존 main 글과 정확히 같다."""
from __future__ import annotations

from app import pc_tools_turn


def test_engine_files_write_description_matches_main_text():
    tools = {tool.name: tool.description
             for tool in pc_tools_turn.definitions(
                 {"allowed_scopes": ["query_drives", "files_list", "files", "files_write"]})}
    assert tools["files_write"] == (
        "Create, replace, edit part of, move or delete one PC file. Every change keeps the "
        "original in a backup on the same drive and reports where it went."
    )
