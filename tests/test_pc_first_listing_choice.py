"""Names-only first decision benchmark only. No PC handlers or external network."""
import asyncio
import copy
import json
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from tools import pc_first_listing_choice as bench
from tools.pc_first_listing_cases import CASES, FILES_LIST, QUERY_DRIVES

ROOT = Path(__file__).resolve().parents[1]
URL = 'https://example.invalid/chat/completions'


def _snapshot():
    return copy.deepcopy([tool.to_provider_schema() for tool in bench.CHAT_PC_TOOL_DEFINITIONS])


def _method_of(body):
    schemas = body['tools']
    if any('needs_more_than_names' in s['function'].get('parameters', {}).get('properties', {})
           for s in schemas):
        return 'reversed'
    if any('required' in s['function'].get('parameters', {}) for s in schemas):
        return 'required'
    return 'now'


def _call(name, arguments):
    return {'id': 'x', 'type': 'function',
            'function': {'name': name, 'arguments': json.dumps(arguments)}}


def _ok(name, arguments):
    return httpx.Response(200, json={'choices': [{'message': {
        'content': None, 'tool_calls': [_call(name, arguments)]}}]})


def test_corpus_is_closed_and_keeps_the_answer_key():
    assert len({case.question for case in CASES}) == len(CASES) == 24
    plain = [case for case in CASES if case.plain]
    assert len(plain) == 12 and len(CASES) - len(plain) == 12
    assert {case.tool for case in CASES} == {QUERY_DRIVES, FILES_LIST}
    assert all(case.tool == FILES_LIST for case in CASES if not case.plain)
    assert sum(case.tool == QUERY_DRIVES for case in plain) == 3


def test_three_method_shapes_and_the_original_definitions_stay_unchanged():
    before = _snapshot()
    shapes = {method: bench.tool_schemas(method) for method in bench.METHODS}
    assert _snapshot() == before

    def by_name(schemas):
        return {schema['function']['name']: schema['function'] for schema in schemas}

    now, required, reversed_ = (by_name(shapes[m]) for m in bench.METHODS)
    assert list(now) == ['query_drives', 'files_list', 'files', 'browser']
    assert shapes['now'] == before
    assert 'required' not in now['query_drives']['parameters']
    for name in bench.EDITED_TOOLS:
        assert required[name]['parameters']['required'] == ['just_the_names']
        assert 'needs_more_than_names' not in required[name]['parameters']['properties']
        properties = reversed_[name]['parameters']['properties']
        assert 'just_the_names' not in properties
        note = properties['needs_more_than_names']
        assert note == {'type': 'boolean', 'description': bench.REVERSED_NOTE}
        assert reversed_[name]['parameters']['required'] == ['needs_more_than_names']
    for name in ('files', 'browser'):
        assert required[name] == now[name] == reversed_[name]
    for method in bench.METHODS:
        for schema in shapes[method]:
            assert schema['type'] == 'function'
            assert schema['function']['description'] == now[schema['function']['name']]['description']


def test_request_shape_rotation_and_no_credentials():
    calls = []
    picked = list(CASES[:3])

    def respond(request):
        body = json.loads(request.content)
        calls.append(body)
        assert request.method == 'POST'
        assert 'authorization' not in request.headers
        assert set(body) == {'model', 'messages', 'tools', 'tool_choice', 'stream'}
        assert body['tool_choice'] == 'auto' and body['stream'] is False
        assert [m['role'] for m in body['messages']] == ['system', 'user']
        assert body['messages'][0]['content'] == bench.places_note([{'label': 'C'}, {'label': 'D'}])
        assert body['messages'][1]['content'] in {c.question for c in picked}
        return _ok('files_list', {'just_the_names': True})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        asyncio.run(bench.evaluate(picked, client, URL, 'fixture'))
    firsts = [_method_of(calls[index * 3]) for index in range(3)]
    assert firsts == ['now', 'required', 'reversed']
    assert len(calls) == 9
    assert sum(_method_of(call) == 'now' for call in calls) == 3


def test_mark_counts_follow_each_methods_meaning():
    picked = [CASES[0], CASES[12]]
    assert picked[0].plain and not picked[1].plain
    seen = {method: None for method in bench.METHODS}

    def respond(request):
        body = json.loads(request.content)
        method = _method_of(body)
        seen[method] = body['tools']
        if method == 'now':
            return _ok('files_list', {'just_the_names': True})
        if method == 'required':
            return _ok('files_list', {'just_the_names': False})
        return _ok('files_list', {'needs_more_than_names': False})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        rows = asyncio.run(bench.evaluate(picked, client, URL, 'fixture'))
    assert set(seen) == set(bench.METHODS)
    assert (rows['now']['plain'], rows['now']['not_plain'], rows['now']['plain_right'],
            rows['now']['wrongly_plain'], rows['now']['wrong_cases']) == (2, 0, 1, 1, [2])
    assert (rows['required']['plain'], rows['required']['not_plain'], rows['required']['plain_right'],
            rows['required']['wrongly_plain'], rows['required']['wrong_cases']) == (0, 2, 0, 0, [1])
    assert (rows['reversed']['plain'], rows['reversed']['not_plain'], rows['reversed']['plain_right'],
            rows['reversed']['wrongly_plain'], rows['reversed']['wrong_cases']) == (2, 0, 1, 1, [2])
    for row in rows.values():
        assert row['total'] == 2 and row['tool_right'] == 2
        assert row['no_mark'] == row['error'] == 0
        assert row['median_ms'] >= 0


def test_missing_marker_is_counted_as_no_mark():
    picked = [CASES[0]]

    def respond(request):
        return _ok('files_list', {})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        rows = asyncio.run(bench.evaluate(picked, client, URL, 'fixture'))
    for row in rows.values():
        assert row['no_mark'] == 1 and row['error'] == 0
        assert row['plain'] == row['not_plain'] == row['plain_right'] == 0
        assert row['wrong_cases'] == [1]


def test_server_errors_no_tool_call_and_broken_arguments_are_not_credit():
    picked = [CASES[0], CASES[12]]

    def respond(request):
        method = _method_of(json.loads(request.content))
        if method == 'now':
            return httpx.Response(503, text='private-sentinel')
        if method == 'required':
            return httpx.Response(200, json={'choices': [{'message': {
                'content': 'private-sentinel'}}]})
        return httpx.Response(200, json={'choices': [{'message': {
            'content': None, 'tool_calls': [_call('files_list', {'path': 'private-sentinel'})]}}]})

    def broken(request):
        return httpx.Response(200, json={'choices': [{'message': {'content': None, 'tool_calls': [
            {'id': 'x', 'type': 'function',
             'function': {'name': 'files_list', 'arguments': '{not json'}}]}}]})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        rows = asyncio.run(bench.evaluate(picked, client, URL, 'fixture'))
    assert (rows['now']['error'], rows['now']['tool_right'], rows['now']['median_ms']) == (2, 0, None)
    assert (rows['required']['error'], rows['required']['tool_right'],
            rows['required']['no_mark'], rows['required']['wrong_cases']) == (0, 0, 2, [1, 2])
    assert (rows['reversed']['error'], rows['reversed']['tool_right']) == (0, 2)
    assert rows['reversed']['wrong_cases'] == [1, 2]
    assert 'private-sentinel' not in json.dumps(rows)

    with httpx.Client(transport=httpx.MockTransport(broken)) as client:
        rows = asyncio.run(bench.evaluate([CASES[0]], client, URL, 'fixture'))
    assert all(row['error'] == 1 and row['tool_right'] == 0 for row in rows.values())


def test_report_never_carries_questions_or_answers():
    picked = [CASES[0], CASES[5]]

    def respond(request):
        body = json.loads(request.content)
        assert body['messages'][1]['content'] in {c.question for c in picked}
        return _ok('files_list', {'just_the_names': True, 'note': 'private-sentinel'})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        rows = asyncio.run(bench.evaluate(picked, client, URL, 'fixture'))
    dumped = json.dumps({'mode': 'fake', 'methods': rows}, allow_nan=False)
    assert 'private-sentinel' not in dumped
    for case in CASES:
        assert case.question not in dumped
    assert URL not in dumped


@pytest.mark.parametrize('url', ['http://example.invalid/v1', 'https://user:secret@example.invalid/',
                                 'https://example.invalid/?key=secret', 'file:///tmp/example'])
def test_live_url_rejects_credentials_and_insecure_remote(url):
    assert not bench.valid_endpoint(url)


def test_bad_live_endpoint_is_an_error_without_echo():
    run = subprocess.run([sys.executable, '-m', 'tools.pc_first_listing_choice', '--live',
                          '--endpoint', 'https://example.invalid/?key=private-sentinel',
                          '--model', 'fixture'], cwd=ROOT, capture_output=True, timeout=120)
    assert run.returncode != 0
    assert b'private-sentinel' not in run.stdout + run.stderr


def test_endpoint_without_live_is_refused():
    run = subprocess.run([sys.executable, '-m', 'tools.pc_first_listing_choice',
                          '--endpoint', 'https://example.invalid/', '--model', 'fixture'],
                         cwd=ROOT, capture_output=True, timeout=120)
    assert run.returncode != 0
    assert b'use --live explicitly' in run.stderr


def test_default_cli_is_offline_and_prints_only_numbers():
    run = subprocess.run([sys.executable, '-m', 'tools.pc_first_listing_choice'], cwd=ROOT,
                         capture_output=True, check=True, timeout=120)
    result = json.loads(run.stdout)
    assert result['mode'] == 'fake'
    assert set(result['methods']) == set(bench.METHODS)
    for row in result['methods'].values():
        assert row['total'] == len(CASES)
        assert row['error'] == 0
        assert row['tool_right'] + row['error'] == len(CASES)
    text = run.stdout.decode('utf-8')
    assert 'http' not in text
    for case in CASES:
        assert case.question not in text
