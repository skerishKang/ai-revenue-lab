"""Characterize read receipts across an actual queue downgrade."""
import asyncio
import hashlib
import sys
from pathlib import Path

import httpx
import pytest
from starlette.routing import Route

sys.path.insert(0, str(Path(__file__).resolve().parent / "_support"))
from queue_result_attempt_support import CONV, NODE, OWNER, RUN, _claim, _post, _wire, result_stack
from test_107_5_mixed_queue_receipt import old_queue
from app import oracle_mesh_result_routes
from app.oracle_mesh_engine_output import _engine_pc_result_body


@pytest.mark.parametrize("result_stack", ["queue"], indirect=True)
@pytest.mark.parametrize("flag,text", [(False, "PADIEM_IMAGE_CONTENT:image/png:AA=="), (True, "invalid-image-private-text")])
def test_tagged_read_loses_flag_on_head_queue_then_recovers(result_stack, tmp_path, flag, text):
    async def scenario():
        with result_stack() as system:
            dispatch_id = await _claim(system, kind="read")
            accepted = await _post(system, {**_wire(dispatch_id, text), "content_is_image": flag})
            assert accepted.status_code == 200, accepted.text
            proxy = system.chat.state.history_store
            factory = proxy._client._client_factory
            row = await proxy.get_oracle_mesh_dispatch_for_owner(user_id=OWNER, dispatch_id=dispatch_id)
            assert row["content_is_image"] is flag
            pin = await proxy.get_oracle_mesh_dispatch_pin(user_id=OWNER, dispatch_id=dispatch_id)
            assert pin["result_sha256"] == hashlib.sha256(text.encode()).hexdigest()
            assert await proxy.get_oracle_mesh_dispatch_for_owner(user_id="foreign", dispatch_id=dispatch_id) is None

            async def project(dispatch):
                body, error = await _engine_pc_result_body(
                    proxy, uid=OWNER, payload={"run_id": RUN, "subject_id": OWNER},
                    dispatch=dispatch, run={"conversation_id": CONV}, device_id=NODE, mode="read", limits=None,
                )
                assert error is None
                return body

            typed = await project(row)
            if flag:
                assert typed["image"] == {"type": "error", "code": "pc_image_invalid"}
                assert typed["output"] != text
            else:
                assert typed["image"] is None
                assert typed["output"] == text
            with old_queue(tmp_path, tmp_path / "queue.db") as transport:
                proxy._client._client_factory = lambda **kw: httpx.AsyncClient(transport=transport, **kw)
                old_row = await proxy.get_oracle_mesh_dispatch_for_owner(user_id=OWNER, dispatch_id=dispatch_id)
                assert "content_is_image" not in old_row
                assert old_row == {key: value for key, value in row.items() if key != "content_is_image"}
                assert await proxy.get_oracle_mesh_dispatch_pin(user_id=OWNER, dispatch_id=dispatch_id) == pin
                assert await proxy.get_oracle_mesh_dispatch_for_owner(user_id="foreign", dispatch_id=dispatch_id) is None
                legacy = await project(old_row)
                if flag:
                    assert legacy["output"] == text
                    assert legacy["image"] is None
                    assert legacy["content_sha256"] == hashlib.sha256(text.encode()).hexdigest()
                else:
                    assert legacy["output"] != text
                    assert legacy["image"]["type"] == "image"
                    assert legacy["image"]["mimeType"] == "image/png"
                    assert legacy["image"]["data"] == "AA=="
            proxy._client._client_factory = factory
            recovered = await proxy.get_oracle_mesh_dispatch_for_owner(user_id=OWNER, dispatch_id=dispatch_id)
            assert recovered["content_is_image"] is flag
            assert await project(recovered) == typed
    asyncio.run(scenario())


@pytest.mark.parametrize("result_stack", ["queue"], indirect=True)
def test_untagged_original_http_bytes_match_on_real_head_queue(result_stack, tmp_path, monkeypatch):
    async def scenario():
        with result_stack() as system:
            text = "legacy 그대로\nPADIEM_PC_IMAGE_V1:collision end"
            dispatch_id = await _claim(system, kind="read")
            accepted = await _post(system, _wire(dispatch_id, text))
            assert accepted.status_code == 200, accepted.text
            monkeypatch.setattr(oracle_mesh_result_routes, "current_user_id", lambda request: OWNER)
            system.chat.router.routes.append(Route("/original/{dispatch_id}",
                                                   oracle_mesh_result_routes.oracle_mesh_read_original))
            proxy = system.chat.state.history_store
            factory = proxy._client._client_factory
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=system.chat),
                                         base_url="https://chat.invalid") as client:
                new = await client.get(f"/original/{dispatch_id}")
                assert new.status_code == 200
                assert new.content == text.encode("utf-8")
                with old_queue(tmp_path, tmp_path / "queue.db") as transport:
                    proxy._client._client_factory = lambda **kw: httpx.AsyncClient(transport=transport, **kw)
                    old = await client.get(f"/original/{dispatch_id}")
                    assert old.status_code == new.status_code
                    assert old.content == new.content
                    assert old.headers["content-type"] == new.headers["content-type"]
                    assert old.headers["x-oracle-mesh-content-sha256"] == new.headers["x-oracle-mesh-content-sha256"]
                proxy._client._client_factory = factory
    asyncio.run(scenario())
