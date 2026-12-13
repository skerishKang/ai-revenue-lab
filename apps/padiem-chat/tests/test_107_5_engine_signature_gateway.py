"""A forged Engine image with a valid signature still needs gateway decode."""
import base64
import json
import subprocess
import sys
from pathlib import Path

from _support.mcp_gateway_transport import gateway, post  # noqa: F401

ENGINE = Path(__file__).resolve().parents[3] / 'apps' / 'padiem-ai-engine'
SCRIPT = r'''
import asyncio, builtins, json, sys
original = builtins.__import__
def no_pillow(name, *args, **kwargs):
    if name == 'PIL' or name.startswith('PIL.'):
        raise ImportError('Pillow blocked')
    return original(name, *args, **kwargs)
builtins.__import__ = no_pillow
from app.claw_pc_query_step_driver import _project_pc_file_result
row = json.load(sys.stdin)
result = asyncio.run(_project_pc_file_result(op='read', path='x.png', final=row,
    dispatch_id='fixture', granted=(), service=None, request_factory=None, secret=None,
    owner=None, emit_progress=lambda *_: None, first_chunk=None, first_chunk_fallback=None))
print(json.dumps(result))
'''


def test_gateway_rejects_signature_only_payload_forwarded_by_engine(gateway):
    raw_text = 'PADIEM_IMAGE_CONTENT:secret-tagged-payload'
    # Looks like PNG to a signature check, but has no valid PNG chunks or pixels.
    data = base64.b64encode(b'\x89PNG\r\n\x1a\nnot-an-image').decode()
    final = {'output': raw_text, 'content_bytes': len(raw_text.encode()),
             'termination': 'exited', 'exit_code': 0, 'content_is_image': True,
             '_pc_image': {'type': 'image', 'mimeType': 'image/png', 'data': data}}
    process = subprocess.run([sys.executable, '-c', SCRIPT], cwd=ENGINE,
                             input=json.dumps(final), text=True, capture_output=True, check=True)
    engine_result = json.loads(process.stdout)
    assert engine_result['_pc_image']['data'] == data
    assert raw_text not in json.dumps(engine_result)

    async def execute(*_args, **_kwargs):
        return {'status': 'completed', 'answer': 'ok', 'output': engine_result}

    gateway.app.state.mcp_gateway_executor = execute
    response = post(gateway, 'tools/call', params={'name': 'pc_read', 'arguments': {'path': 'x.png'}})
    result = response.json()['result']
    assert result['isError'] is True
    assert not any(block['type'] == 'image' for block in result['content'])
    assert raw_text not in json.dumps(result)
    assert data not in json.dumps(result)
