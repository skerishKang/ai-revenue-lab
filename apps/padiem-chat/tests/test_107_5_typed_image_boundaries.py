"""Typed read wire checks in Engine and image inspection in Chat."""
import base64
import io
import json
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image

from _support.mcp_gateway_transport import gateway, post  # noqa: F401

ROOT = Path(__file__).resolve().parents[3]
ENGINE = ROOT / 'apps' / 'padiem-ai-engine'
SCRIPT = r'''
import asyncio, json, sys
from app.claw_pc_query_step_driver import _project_pc_file_result
final = json.load(sys.stdin)
async def main():
    try:
        result = await _project_pc_file_result(op='read', path='x.png', final=final,
            dispatch_id='fixture', granted=(), service=None, request_factory=None,
            secret=None, owner=None, emit_progress=lambda *_: None,
            first_chunk=None, first_chunk_fallback=None)
        return {'result': result}
    except Exception as exc:
        return {'error': type(exc).__name__, 'message': str(exc)}
print(json.dumps(asyncio.run(main())))
'''


def png():
    buf = io.BytesIO()
    Image.new('RGB', (2, 2)).save(buf, format='PNG')
    return base64.b64encode(buf.getvalue()).decode('ascii')


def engine(final):
    result = subprocess.run([sys.executable, '-c', SCRIPT], cwd=ENGINE,
                            input=json.dumps(final), text=True, capture_output=True, check=True)
    return json.loads(result.stdout)


@pytest.mark.parametrize('stored', [False, True])
@pytest.mark.parametrize('case', ['missing', 'invalid', 'mismatch'])
def test_engine_rejects_invalid_typed_image(stored, case):
    wire = {'missing': 'secret raw data', 'invalid': 'PADIEM_IMAGE_CONTENT:image/png:YWJj',
            'mismatch': 'PADIEM_IMAGE_CONTENT:image/jpeg:' + png()}[case]
    final = {'output': wire, 'content_bytes': len(wire.encode()), 'content_is_image': True,
             'termination': 'exited', 'exit_code': 0}
    if stored:
        final['output_ref'] = {'handle': 'a' * 64, 'size': len(wire), 'head': wire,
                               'tail': '', 'truncated': False}
    result = engine(final)
    assert result.get('error') == 'ToolHandlerError'
    assert wire not in json.dumps(result)


def test_typed_image_exceeding_existing_pixel_limit_never_reaches_legacy_decoder(monkeypatch):
    import struct
    import zlib
    from app import oracle_mesh_engine_output as projection
    from padiem_ai_core.image_helpers import ImageContractError, MAX_IMAGE_PIXELS, inspect_image

    data = bytearray(base64.b64decode(png()))
    struct.pack_into('>II', data, 16, MAX_IMAGE_PIXELS + 1, 1)
    struct.pack_into('>I', data, 29, zlib.crc32(data[12:29]))
    encoded = base64.b64encode(data).decode()
    monkeypatch.setattr(projection, '_pc_image_projection',
                        lambda *args, **kwargs: pytest.fail('oversized image reached legacy decoder'))
    _, block = projection._typed_pc_image_projection('PADIEM_IMAGE_CONTENT:image/png:' + encoded)
    assert block == {'type': 'error', 'code': 'pc_image_invalid'}
    with pytest.raises(ImageContractError) as error:
        inspect_image(bytes(data))
    assert error.value.code == 'image_pixels_exceeded'


def test_typed_image_exceeding_existing_frame_limit_is_rejected(monkeypatch):
    from app import oracle_mesh_engine_output as projection
    from padiem_ai_core.image_helpers import ImageContractError, MAX_INSPECT_FRAMES, inspect_image

    frames = [Image.new('RGB', (1, 1), (i % 256, 0, 0)) for i in range(MAX_INSPECT_FRAMES + 1)]
    output = io.BytesIO()
    frames[0].save(output, format='GIF', save_all=True, append_images=frames[1:],
                   duration=10, optimize=False)
    with Image.open(io.BytesIO(output.getvalue())) as image:
        assert getattr(image, 'n_frames', 0) == MAX_INSPECT_FRAMES + 1
    encoded = base64.b64encode(output.getvalue()).decode()
    monkeypatch.setattr(projection, '_pc_image_projection',
                        lambda *args, **kwargs: pytest.fail('too many frames reached legacy decoder'))
    _, block = projection._typed_pc_image_projection('PADIEM_IMAGE_CONTENT:image/gif:' + encoded)
    assert block == {'type': 'error', 'code': 'pc_image_invalid'}
    with pytest.raises(ImageContractError) as error:
        inspect_image(output.getvalue())
    assert error.value.code == 'image_frame_count_exceeded'


@pytest.mark.parametrize('data,mime', [('YWJj', 'image/png'), (png(), 'image/jpeg')])
@pytest.mark.parametrize('stored', [False, True])
def test_chat_rejects_bad_image_block_passed_through_engine(gateway, data, mime, stored):
    final = {'output': 'private raw image output', 'content_bytes': 24, 'content_is_image': True,
             'termination': 'exited', 'exit_code': 0,
             '_pc_image': {'type': 'image', 'mimeType': mime, 'data': data}}
    if stored:
        final['output_ref'] = {'handle': 'a' * 64, 'size': 24, 'head': final['output'],
                               'tail': '', 'truncated': False}
    forwarded = engine(final)['result']
    assert forwarded['content_is_image'] is True
    assert forwarded['_pc_image'] == final['_pc_image']
    assert final['output'] not in json.dumps(forwarded)

    async def execute(*_args, **_kwargs):
        return {'status': 'completed', 'answer': 'ok', 'output': forwarded}

    gateway.app.state.mcp_gateway_executor = execute
    response = post(gateway, 'tools/call', params={'name': 'pc_read', 'arguments': {'path': 'x.png'}})
    result = response.json()['result']
    assert result['isError'] is True
    assert result['structuredContent']['code'] == 'pc_image_invalid'
    assert not any(block['type'] == 'image' for block in result['content'])
    assert data not in json.dumps(result)
    assert final['output'] not in json.dumps(result)


@pytest.mark.parametrize('name,args', [('pc_read', {'path': 'x.png'}),
    ('pc_shell_read', {'job_id': 'dsp_' + '1' * 32})])
@pytest.mark.parametrize('case', ['missing', 'invalid', 'mismatch'])
def test_gateway_rejects_invalid_typed_image_without_reflection(gateway, name, args, case):
    wire = 'PADIEM_IMAGE_CONTENT:image/png:secret-envelope'
    blocks = {'missing': None, 'invalid': {'type': 'image', 'mimeType': 'image/png', 'data': 'YWJj'},
              'mismatch': {'type': 'image', 'mimeType': 'image/jpeg', 'data': png()}}
    async def execute(*_args, **_kwargs):
        return {'status': 'completed', 'answer': wire, 'output': {'content_is_image': True,
                'content': wire, '_pc_image': blocks[case]}}
    gateway.app.state.mcp_gateway_executor = execute
    response = post(gateway, 'tools/call', params={'name': name, 'arguments': args})
    result = response.json()['result']
    assert result['isError'] is True
    text = json.dumps(result)
    assert wire not in text
    assert 'content_is_image' not in text
    assert not any(x['type'] == 'image' for x in result['content'])


def test_shell_typed_false_preserves_text_but_hides_tag(gateway):
    wire = 'PADIEM_IMAGE_CONTENT:image/png:YWJj'
    async def execute(*_args, **_kwargs):
        return {'status': 'completed', 'answer': 'ok', 'output': {'content_is_image': False, 'content': wire}}
    gateway.app.state.mcp_gateway_executor = execute
    response = post(gateway, 'tools/call', params={'name': 'pc_shell_read',
                     'arguments': {'job_id': 'dsp_' + '1' * 32}})
    result = response.json()['result']
    assert result['isError'] is False
    assert result['structuredContent']['output']['content'] == wire
    assert 'content_is_image' not in json.dumps(result)
