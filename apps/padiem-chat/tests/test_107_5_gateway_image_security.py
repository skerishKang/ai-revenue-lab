"""Security regressions at the final MCP image delivery boundary."""
import base64
import io
import json

import pytest
from PIL import Image
from _support.mcp_gateway_transport import gateway, post  # noqa: F401

TOOLS = [('pc_read', {'path': 'x.png'}), ('pc_shell_read', {'job_id': 'dsp_' + '1' * 32})]


def image():
    stream = io.BytesIO()
    Image.new('RGB', (2, 2)).save(stream, format='PNG')
    return {'type': 'image', 'mimeType': 'image/png', 'data': base64.b64encode(stream.getvalue()).decode()}


def call(gateway, name, args, outcome):
    async def execute(*_args, **_kwargs):
        return outcome
    gateway.app.state.mcp_gateway_executor = execute
    response = post(gateway, 'tools/call', params={'name': name, 'arguments': args})
    assert response.status_code == 200
    return response.json()['result']


@pytest.mark.parametrize('name,args', TOOLS)
@pytest.mark.parametrize('nested', [False, True])
@pytest.mark.parametrize('stored', [False, True])
def test_typed_image_never_reflects_untrusted_nested_metadata(gateway, name, args, nested, stored):
    block = image()
    block.update(resized={'secret': 'SENSITIVE_METADATA'}, original_size=['SENSITIVE_METADATA'],
                 result_size={'nested': 'SENSITIVE_METADATA'}, original_bytes='SENSITIVE_METADATA')
    inner = {'content_is_image': True, '_pc_image': block} if nested else {'content_is_image': True}
    if stored:
        inner['output_ref'] = {'handle': 'a' * 64, 'head': 'SENSITIVE_METADATA'}
    outcome = {'status': 'completed', 'output': inner}
    if not nested:
        outcome['_pc_image'] = block
    result = call(gateway, name, args, outcome)
    assert result['isError'] is False
    assert 'SENSITIVE_METADATA' not in json.dumps(result)
    assert result['content'][1] == {k: block[k] for k in ('type', 'mimeType', 'data')}


@pytest.mark.parametrize('name,args', TOOLS)
@pytest.mark.parametrize('top,nested', [(False, True), (True, False)])
@pytest.mark.parametrize('stored', [False, True])
@pytest.mark.parametrize('status', ['completed', 'failed'])
def test_conflicting_flags_fail_closed_without_payload(gateway, name, args, top, nested, stored, status):
    wire = 'SENSITIVE_IMAGE_ENVELOPE'
    block = image()
    inner = {'content_is_image': nested, 'content': wire, '_pc_image': block}
    if stored:
        inner['output_ref'] = {'handle': 'a' * 64, 'head': wire, 'tail': wire}
    result = call(gateway, name, args, {'status': status, 'content_is_image': top,
                                        'answer': wire, 'output': inner})
    assert result['isError'] is True
    assert result['structuredContent']['code'] == 'pc_image_invalid'
    assert wire not in json.dumps(result)
    assert block['data'] not in json.dumps(result)
    assert not any(item['type'] == 'image' for item in result['content'])


@pytest.mark.parametrize('name,args', TOOLS)
def test_member_oversized_typed_image_is_rejected_before_decoding(gateway, monkeypatch, name, args):
    from app import member_grade_access
    from padiem_ai_core.pc_tool_limits import MEMBER_LIMITS
    async def not_admin(*_args):
        return False
    member_grade_access._PC_TOOL_LIMITS_CACHE.clear()
    monkeypatch.setattr(member_grade_access, 'is_model_admin', not_admin)
    data = base64.b64encode(b'x' * (MEMBER_LIMITS.image_byte_cap + 3)).decode()
    real_decode = base64.b64decode
    def tracked_decode(value, *args, **kwargs):
        assert value != data, 'oversized payload was decoded before the cap check'
        return real_decode(value, *args, **kwargs)
    monkeypatch.setattr(base64, 'b64decode', tracked_decode)
    result = call(gateway, name, args, {'status': 'completed', 'content_is_image': True,
        '_pc_image': {'type': 'image', 'mimeType': 'image/png', 'data': data}})
    assert result['isError'] is True
    assert result['structuredContent']['code'] == 'pc_image_size_limit_exceeded'
    assert data not in json.dumps(result)
    member_grade_access._PC_TOOL_LIMITS_CACHE.clear()


@pytest.mark.parametrize('name,args', TOOLS)
def test_valid_typed_metadata_uses_safe_scalars(gateway, name, args):
    block = image()
    block.update(resized=True, original_size=[30, 40], result_size=[2, 2], original_bytes=123)
    result = call(gateway, name, args, {'status': 'completed', 'content_is_image': True, '_pc_image': block})
    assert result['isError'] is False
    assert result['structuredContent']['image_info'] == {
        'resized': True, 'original_size': [30, 40], 'result_size': [2, 2],
        'original_bytes': 123, 'result_bytes': len(base64.b64decode(block['data']))}
    assert result['content'][1] == {k: block[k] for k in ('type', 'mimeType', 'data')}


@pytest.mark.parametrize('name,args', TOOLS)
def test_invalid_metadata_scalars_are_not_reflected(gateway, name, args):
    block = image()
    block.update(resized='SECRET', original_size=[1, 'SECRET'], result_size=[True, 2],
                 original_bytes=True, result_bytes='SECRET')
    result = call(gateway, name, args, {'status': 'completed', 'content_is_image': True, '_pc_image': block})
    assert result['isError'] is False
    assert 'SECRET' not in json.dumps(result)
    assert result['structuredContent']['image_info'] == {
        'resized': None, 'result_bytes': len(base64.b64decode(block['data']))}


@pytest.mark.parametrize('name,args', TOOLS)
@pytest.mark.parametrize('location', ['top', 'nested'])
def test_explicit_false_keeps_envelope_as_text(gateway, name, args, location):
    wire = 'PADIEM_IMAGE_CONTENT:image/png:YWJj'
    outcome = {'status': 'completed', 'answer': 'ok', 'output': {'content': wire}}
    (outcome if location == 'top' else outcome['output'])['content_is_image'] = False
    result = call(gateway, name, args, outcome)
    assert result['isError'] is False
    assert result['structuredContent']['output']['content'] == wire
    assert not any(item['type'] == 'image' for item in result['content'])
    assert 'content_is_image' not in json.dumps(result)
