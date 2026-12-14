"""Image receipts require both durable tri-state columns before consumption."""
import asyncio
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "_support"))
from queue_result_attempt_support import _attempts, _claim, _post, _wire, result_stack


@pytest.mark.parametrize("table", ["oracle_mesh_dispatch", "oracle_mesh_result_attempts"])
@pytest.mark.parametrize("flag", [True, False])
def test_missing_image_column_fails_before_consumption(result_stack, table, flag):
    async def scenario():
        with result_stack() as system:
            dispatch_id = await _claim(system, kind="read")
            system.db.execute(f"ALTER TABLE {table} DROP COLUMN content_is_image")
            before = dict(system.db.execute(
                "SELECT * FROM oracle_mesh_dispatch WHERE dispatch_id=?", (dispatch_id,)).fetchone())
            response = await _post(system, {**_wire(dispatch_id, "value"), "content_is_image": flag})
            assert response.status_code == 503, response.json()
            assert dict(system.db.execute(
                "SELECT * FROM oracle_mesh_dispatch WHERE dispatch_id=?", (dispatch_id,)).fetchone()) == before
            assert _attempts(system) == []
    asyncio.run(scenario())
