"""Names-only first decision benchmark only. No PC handlers or external network."""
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
NAMES, THINGS = bench.PLAIN_QUESTIONS
NO, YES = {NAMES: False, THINGS: False}, {NAMES: True, THINGS: True}


def _message(message):
    return httpx.Response(200, json={'choices': [{'message': message}]})


def _ok(arguments, name=FILES_LIST):
    raw = arguments if isinstance(arguments, str) else json.dumps(arguments)
    return _message({'content': None, 'tool_calls': [
        {'id': 'x', 'type': 'function', 'function': {'name': name, 'arguments': raw}}]})


def _run(cases, respond):
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        return bench.evaluate(cases, client, URL, 'fixture')


def test_corpus_is_closed_and_keeps_the_answer_key():
    assert len({case.question for case in CASES}) == len(CASES) == 28
    plain = [case for case in CASES if case.plain]
    assert len(plain) == 12 and plain == list(CASES[:12])
    assert {case.tool for case in CASES} == {QUERY_DRIVES, FILES_LIST}
    assert all(case.tool == FILES_LIST for case in CASES if not case.plain)
    assert sum(case.tool == QUERY_DRIVES for case in plain) == 3


def test_the_product_is_asked_as_it_is_and_no_question_of_ours_is_its_example():
    from app import chat_pc_drive, pc_first_decision

    assert bench.tool_schemas() == [tool.to_provider_schema() for tool in chat_pc_drive.CHAT_PC_TOOL_DEFINITIONS]
    assert bench.names_are_enough is pc_first_decision.names_are_enough
    assert bench.PLAIN_QUESTIONS is pc_first_decision.PLAIN_QUESTIONS
    told = json.dumps(bench.tool_schemas(), ensure_ascii=False)
    assert all(case.question not in told for case in CASES)


def test_one_request_a_case_and_no_credentials():
    asked = []

    def respond(request):
        body = json.loads(request.content)
        assert request.method == 'POST' and 'authorization' not in request.headers
        assert set(body) == {'model', 'messages', 'tools', 'tool_choice', 'stream'}
        assert body['tool_choice'] == 'auto' and body['stream'] is False and body['tools'] == bench.tool_schemas()
        system, user = body['messages']
        assert (system['role'], system['content']) == ('system', bench.places_note([{'label': 'C'}, {'label': 'D'}]))
        asked.append(user['content'])
        return _ok(NO)

    _run(CASES[:3], respond)
    assert asked == [case.question for case in CASES[:3]]


@pytest.mark.parametrize('arguments, answers, plain', [
    (NO, [False, False], True), (YES, [True, True], False),
    ({NAMES: False, THINGS: True}, [False, True], False), ({NAMES: True, THINGS: False}, [True, False], False),
    ({NAMES: False}, [False, 'missing'], False), ({THINGS: False}, ['missing', False], False), ({}, ['missing'] * 2, False),
    ({NAMES: 'private-sentinel', THINGS: None}, ['not_boolean'] * 2, False), ({NAMES: 0, THINGS: 0}, ['not_boolean'] * 2, False)])
def test_every_answer_and_the_verdict_are_told_for_each_case(arguments, answers, plain):
    result = _run([CASES[0], CASES[12]], lambda _request: _ok(arguments))
    wanted = {'tool_right': True, 'answers': dict(zip((NAMES, THINGS), answers)), 'plain': plain}
    assert result['cases'] == [{'case': 1, **wanted, 'right': plain}, {'case': 2, **wanted, 'right': not plain}]
    assert (result['total'], result['error'], result['tool_right']) == (2, 0, 2)
    assert (result['plain_right'], result['more_right']) == (int(plain), int(not plain))
    assert result['wrongly_plain'] == ([2] if plain else []) and result['wrong_cases'] == ([2] if plain else [1])
    assert result['answers'] == {name: {str(value).lower(): 2} for name, value in zip((NAMES, THINGS), answers)}
    assert result['median_ms'] >= 0 and 'private-sentinel' not in json.dumps(result)


def test_the_wrong_tool_is_never_right():
    result = _run([CASES[0], CASES[12]], lambda _request: _ok(NO, name=QUERY_DRIVES))
    assert result['tool_right'] == result['plain_right'] == result['more_right'] == 0
    assert result['wrong_cases'] == [1, 2] and result['wrongly_plain'] == [2]


@pytest.mark.parametrize('reply, error', [
    (httpx.Response(503, text='private-sentinel'), True), (httpx.Response(200, text='private-sentinel'), True),
    (httpx.Response(200, json=['private-sentinel']), True), (_ok('{not json'), True),
    (_message('private-sentinel'), True), (_message({'content': None, 'tool_calls': ['x']}), True),
    (_message({'content': 'private-sentinel'}), False), (_ok('["private-sentinel"]'), False),
], ids=['refused', 'no-json', 'a-list', 'broken-arguments', 'no-message', 'broken-call', 'only-words', 'arguments-not-an-object'])
def test_an_unreadable_answer_is_an_error_and_a_missing_one_is_not_credit(reply, error):
    result = _run([CASES[0]], lambda _request: reply)
    assert result['error'] == int(error) and result['plain_right'] == 0 and result['wrongly_plain'] == []
    assert result['cases'][0] == {'case': 1, 'error': True} if error else result['wrong_cases'] == [1]
    assert (result['median_ms'] is None) is error and 'private-sentinel' not in json.dumps(result)


def test_report_never_carries_questions_or_answers():
    dumped = json.dumps(_run(CASES, lambda _request: _ok({**NO, 'path': 'private-sentinel'})), allow_nan=False)
    assert 'private-sentinel' not in dumped and URL not in dumped
    assert all(case.question not in dumped for case in CASES)


@pytest.mark.parametrize('url', ['http://example.invalid/v1', 'https://user:secret@example.invalid/',
                                 'https://example.invalid/?key=secret', 'file:///tmp/example'])
def test_live_url_rejects_credentials_and_insecure_remote(url):
    assert not bench.valid_endpoint(url)


def _cli(*options):
    return subprocess.run([sys.executable, '-m', 'tools.pc_first_listing_choice', *options],
                          cwd=ROOT, capture_output=True, timeout=120)


def test_bad_live_endpoint_is_an_error_without_echo():
    run = _cli('--live', '--endpoint', 'https://example.invalid/?key=private-sentinel', '--model', 'fixture')
    assert run.returncode != 0 and b'private-sentinel' not in run.stdout + run.stderr


def test_endpoint_without_live_is_refused():
    run = _cli('--endpoint', 'https://example.invalid/', '--model', 'fixture')
    assert run.returncode != 0 and b'use --live explicitly' in run.stderr


def test_default_cli_is_offline_and_prints_only_numbers():
    run = _cli()
    assert run.returncode == 0, run.stderr
    told = json.loads(run.stdout)
    assert told['mode'] == 'fake' and len(told['result']['cases']) == told['result']['total'] == len(CASES)
    assert (told['result']['plain_right'], told['result']['more_right'], told['result']['wrong_cases']) == (12, 16, [])
    text = run.stdout.decode('utf-8')
    assert 'http' not in text and all(case.question not in text for case in CASES)
