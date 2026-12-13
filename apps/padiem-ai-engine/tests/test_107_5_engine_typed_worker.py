"""Typed PC read projection at the Engine's no-Pillow Worker boundary."""
import base64
import json
import subprocess
import sys
from pathlib import Path

import pytest

ENGINE = Path(__file__).resolve().parents[1]
# A real, small PNG; the subprocess must not import Pillow to forward it.
PNG = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='
SCRIPT = r'''
import asyncio, builtins, json, sys
real_import = builtins.__import__
def guarded(name, *args, **kwargs):
    if name == 'PIL' or name.startswith('PIL.'):
        raise ImportError('Pillow blocked by test')
    return real_import(name, *args, **kwargs)
if sys.argv[1] == 'blocked':
    builtins.__import__ = guarded
from app import claw_pc_query_step_driver as driver
_project_pc_file_result = driver._project_pc_file_result
if sys.argv[2] == 'small-cap':
    driver.PC_FILES_READ_MAX_BYTES = 2
final = json.load(sys.stdin)
async def main():
    try:
        value = await _project_pc_file_result(op='read', path='x.png', final=final,
            dispatch_id='fixture', granted=(), service=None, request_factory=None,
            secret=None, owner=None, emit_progress=lambda *_: None,
            first_chunk=None, first_chunk_fallback=None)
        return {'result': value}
    except Exception as exc:
        return {'error': type(exc).__name__, 'code': getattr(exc, 'code', None), 'message': str(exc)}
print(json.dumps(asyncio.run(main())))
'''


def project(final, *, block_pillow=True, small_cap=False):
    completed = subprocess.run([sys.executable, '-c', SCRIPT,
                                'blocked' if block_pillow else 'available',
                                'small-cap' if small_cap else 'normal'], cwd=ENGINE,
                               input=json.dumps(final), text=True, capture_output=True, check=True)
    return json.loads(completed.stdout)


def row(stored=False):
    text = 'private tagged payload 한글'
    result = {'output': text, 'content_bytes': len(text.encode()), 'content_is_image': True,
              'termination': 'exited', 'exit_code': 0,
              '_pc_image': {'type': 'image', 'mimeType': 'image/png', 'data': PNG}}
    if stored:
        result['output_ref'] = {'handle': 'a' * 64, 'size': len(text.encode()),
                                'head': text, 'tail': '', 'truncated': False}
    return result


@pytest.mark.parametrize('stored', [False, True])
def test_real_engine_forwards_valid_typed_image_without_pillow(stored):
    final = row(stored)
    result = project(final)
    assert result['result']['_pc_image'] == final['_pc_image']
    assert final['output'] not in json.dumps(result, ensure_ascii=False)
    assert result['result']['content_is_image'] is True


@pytest.mark.parametrize('block_pillow', [False, True])
@pytest.mark.parametrize('stored', [False, True])
@pytest.mark.parametrize('bad', ['missing', True, -1, 1])
def test_typed_result_rejects_invalid_content_byte_counts(stored, bad, block_pillow):
    final = row(stored)
    if bad == 'missing':
        del final['content_bytes']
    else:
        final['content_bytes'] = bad
    result = project(final, block_pillow=block_pillow)
    assert result.get('error') == 'ToolHandlerError'
    assert result.get('code') == 'pc_files_output_missing'
    assert final['output'] not in json.dumps(result, ensure_ascii=False)
    assert PNG not in json.dumps(result, ensure_ascii=False)


def test_typed_result_never_echoes_untrusted_digest_text():
    final = row()
    final['result_sha256'] = 'PADIEM_IMAGE_CONTENT:secret-tagged-payload'
    result = project(final)
    assert final['result_sha256'] not in json.dumps(result, ensure_ascii=False)


def test_safe_image_metadata_survives_while_unknown_text_is_removed():
    final = row()
    final['_pc_image'].update(resized=False, original_size=[1, 1], result_size=[1, 1],
                              original_bytes=68, result_bytes=68, extra='secret tagged payload')
    image = project(final)['result']['_pc_image']
    assert image['resized'] is False
    assert image['original_size'] == [1, 1]
    assert image['result_bytes'] == 68
    assert 'extra' not in image


def test_stored_boolean_count_cannot_equal_integer_size():
    final = row(True)
    final['content_bytes'] = True
    final['output_ref']['size'] = 1
    result = project(final)
    assert result.get('code') == 'pc_files_output_missing'


@pytest.mark.parametrize('data,mime', [('', 'image/png'), ('YWJj', 'image/png'),
                                       (PNG, 'image/jpeg'), ('@@@', 'image/png')])
@pytest.mark.parametrize('stored', [False, True])
def test_invalid_wire_block_is_refused_without_pillow(data, mime, stored):
    final = row(stored)
    final['_pc_image'] = {'type': 'image', 'mimeType': mime, 'data': data}
    result = project(final)
    assert result.get('code') == 'pc_image_typed_result_failed'
    assert final['output'] not in json.dumps(result, ensure_ascii=False)


@pytest.mark.parametrize('stored', [False, True])
def test_member_image_block_byte_cap_is_enforced_without_pillow(stored):
    from padiem_ai_core.pc_tool_limits import IMAGE_BYTE_CAP_MEMBER

    final = row(stored)
    final['_pc_image']['data'] = base64.b64encode(
        b'\x89PNG\r\n\x1a\n' + b'x' * IMAGE_BYTE_CAP_MEMBER).decode()
    result = project(final)
    assert result.get('code') == 'pc_image_typed_result_failed'
    assert final['output'] not in json.dumps(result, ensure_ascii=False)


@pytest.fixture(scope='module')
def large_valid_png():
    from io import BytesIO
    from random import Random
    from PIL import Image
    from padiem_ai_core.image_helpers import MAX_IMAGE_BYTES, MAX_IMAGE_PIXELS
    from padiem_ai_core.pc_read_image_validation import valid_pc_read_image_block

    width, height = 2500, 2400
    assert width * height < MAX_IMAGE_PIXELS
    pixels = Random(1075).randbytes(width * height * 3)
    output = BytesIO()
    Image.frombytes('RGB', (width, height), pixels).save(output, format='PNG')
    raw = output.getvalue()
    assert len(raw) > MAX_IMAGE_BYTES
    block = {'type': 'image', 'mimeType': 'image/png',
             'data': base64.b64encode(raw).decode('ascii')}
    assert valid_pc_read_image_block(block)
    return block


@pytest.mark.parametrize('stored', [False, True])
def test_admin_forwards_real_image_larger_than_legacy_byte_limit_without_pillow(large_valid_png, stored):
    final = row(stored)
    final['read_unbounded'] = True
    final['_pc_image'] = dict(large_valid_png, extra='secret tagged payload')
    result = project(final)
    assert 'error' not in result, result
    image = result['result']['_pc_image']
    assert image == large_valid_png
    assert final['output'] not in result['result']['output']


def test_member_rejects_real_image_larger_than_byte_limit_without_pillow(large_valid_png):
    final = row(True)
    final['_pc_image'] = large_valid_png
    result = project(final)
    assert result.get('code') == 'pc_image_typed_result_failed'
    assert final['output'] not in json.dumps(result, ensure_ascii=False)


def test_inline_typed_read_respects_existing_limit():
    final = row()
    result = project(final, block_pillow=False, small_cap=True)
    assert result.get('code') == 'pc_files_output_too_large'
    assert final['output'] not in json.dumps(result, ensure_ascii=False)
    assert PNG not in json.dumps(result, ensure_ascii=False)
