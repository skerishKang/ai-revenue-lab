"""First-model names-only benchmark. Run from the repository root:

    python -m tools.pc_first_listing_choice
    python -m tools.pc_first_listing_choice --live --endpoint URL --model ID

Default: offline answer-key fake, NOT an accuracy or latency baseline.
Live: supply a trusted chat-completions endpoint that handles authentication
itself. No ambient credentials, retries or follow-up requests. The tool
definitions come from the product code unchanged; only a deep copy is edited.
Only counts, case numbers and timing statistics are emitted.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
import copy
import json
from pathlib import Path
from statistics import median
import sys
from time import perf_counter
from urllib.parse import urlsplit

import httpx
from padiem_ai_core.b14_execution import B14ExecutionConfig

from tools.pc_first_listing_cases import CASES

ROOT = Path(__file__).resolve().parents[1]
for _path in (
    str(ROOT / 'apps' / 'padiem-chat'),
    str(ROOT / 'apps' / 'korean-ai-code-agent' / 'src'),
    str(ROOT / 'packages' / 'padiem-ai-core'),
    str(ROOT / 'packages' / 'padiem-control-plane'),
    str(ROOT / 'apps' / 'padiem-ai-engine' / 'clients' / 'python'),
):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from app.chat_pc_drive import CHAT_PC_TOOL_DEFINITIONS  # noqa: E402
from app.pc_first_decision import places_note  # noqa: E402

METHODS = ('now', 'required', 'reversed')
EDITED_TOOLS = ('query_drives', 'files_list')
PLACES = [{'label': 'C'}, {'label': 'D'}]
FLAGS = {'now': 'just_the_names', 'required': 'just_the_names',
         'reversed': 'needs_more_than_names'}
NAMES_ONLY = '이름만'
NOT_NAMES_ONLY = '이름만 아님'
REVERSED_NOTE = (
    "True when the answer needs anything besides the plain list of names: counting, "
    "picking, filtering, sorting, comparing, explaining, summing up, sizes, dates, "
    "a set form, language or tone, or another request. False when showing the names "
    "as they are is the whole answer."
)


def valid_endpoint(url):
    try:
        parts = urlsplit(url)
        return bool(parts.hostname and parts.username is None and not parts.query
                    and not parts.fragment and '\\' not in url
                    and (parts.scheme == 'https' or (parts.scheme == 'http' and
                         parts.hostname in {'127.0.0.1', 'localhost', '::1'})))
    except ValueError:
        return False


def tool_schemas(method):
    """The chat-completions tool list for one method, edited on a deep copy."""
    schemas = copy.deepcopy([tool.to_provider_schema() for tool in CHAT_PC_TOOL_DEFINITIONS])
    if method == 'now':
        return schemas
    for schema in schemas:
        function = schema['function']
        if function['name'] not in EDITED_TOOLS:
            continue
        parameters = function['parameters']
        properties = parameters['properties']
        if method == 'required':
            parameters['required'] = ['just_the_names']
        else:
            properties.pop('just_the_names', None)
            properties['needs_more_than_names'] = {'type': 'boolean', 'description': REVERSED_NOTE}
            parameters['required'] = ['needs_more_than_names']
    return schemas


def _payload(schemas, question, model):
    return {'model': model,
            'messages': [{'role': 'system', 'content': places_note(PLACES)},
                         {'role': 'user', 'content': question}],
            'tools': schemas, 'tool_choice': 'auto', 'stream': False}


def _reply(payload, model, schemas, question):
    """The offline answer-key fake: it reads the case answer and the flag key."""
    case = next((item for item in CASES if item.question == question), None)
    name = case.tool if case is not None else 'files_list'
    plain = bool(case.plain) if case is not None else False
    reversed_flags = any(
        'needs_more_than_names' in schema['function'].get('parameters', {}).get('properties', {})
        for schema in schemas
    )
    if reversed_flags:
        arguments = {'needs_more_than_names': not plain}
    else:
        arguments = {'just_the_names': plain}
    call = {'id': 'fake', 'type': 'function',
            'function': {'name': name, 'arguments': json.dumps(arguments)}}
    return {'model': model,
            'choices': [{'finish_reason': 'tool_calls',
                         'message': {'role': 'assistant', 'content': None, 'tool_calls': [call]}}]}


def _fake(request):
    body = json.loads(request.content)
    return httpx.Response(200, json=_reply(body, body['model'], body['tools'],
                                           body['messages'][-1]['content']))


def _request(client, endpoint, model, schemas, question):
    start = perf_counter()
    try:
        response = client.post(endpoint, json=_payload(schemas, question, model))
        elapsed = (perf_counter() - start) * 1000
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            return None, None
        choice, = payload['choices']
        message = choice['message']
        if not isinstance(message, dict):
            raise ValueError('invalid message')
    except (httpx.HTTPError, KeyError, TypeError, ValueError, RecursionError):
        return None, None
    calls = message.get('tool_calls')
    if not isinstance(calls, list) or not calls or not isinstance(calls[0], dict):
        return {'tool': None, 'arguments': None}, elapsed
    function = calls[0].get('function')
    name = function.get('name') if isinstance(function, dict) else None
    raw = function.get('arguments') if isinstance(function, dict) else None
    if not isinstance(name, str):
        return {'tool': None, 'arguments': None}, elapsed
    try:
        arguments = json.loads(raw) if isinstance(raw, str) else raw
    except (ValueError, RecursionError):
        return None, None
    if not isinstance(arguments, dict):
        arguments = {}
    return {'tool': name, 'arguments': arguments}, elapsed


def mark_of(method, arguments):
    """이름만 / 이름만 아님 / 없음. reversed 는 false 가 '이름만'이다."""
    value = arguments.get(FLAGS[method]) if isinstance(arguments, dict) else None
    if value is True:
        return NOT_NAMES_ONLY if method == 'reversed' else NAMES_ONLY
    if value is False:
        return NAMES_ONLY if method == 'reversed' else NOT_NAMES_ONLY
    return None


def _classified(case, tool_right, mark):
    target = NAMES_ONLY if case.plain else NOT_NAMES_ONLY
    return bool(tool_right) and mark == target


def summarize(cases, rows):
    live = [row for row in rows if not row[3]]
    counts = Counter(mark for _, _, mark, _, _ in live)
    times = [elapsed for _, _, _, _, elapsed in live]
    return {
        'total': len(rows),
        'tool_right': sum(1 for _, tool_right, _, _, _ in live if tool_right),
        'plain': counts[NAMES_ONLY],
        'not_plain': counts[NOT_NAMES_ONLY],
        'no_mark': sum(1 for _, _, mark, _, _ in live if mark is None),
        'plain_right': sum(1 for number, tool_right, mark, _, _ in live
                           if cases[number - 1].plain
                           and _classified(cases[number - 1], tool_right, mark)),
        'wrongly_plain': sum(1 for number, _, mark, _, _ in live
                             if not cases[number - 1].plain and mark == NAMES_ONLY),
        'error': sum(1 for row in rows if row[3]),
        'median_ms': median(times) if times else None,
        'wrong_cases': [number for number, tool_right, mark, _, _ in live
                        if not _classified(cases[number - 1], tool_right, mark)],
    }


async def evaluate(cases, client, endpoint, model):
    if not valid_endpoint(endpoint):
        raise ValueError('invalid benchmark endpoint')
    schemas = {method: tool_schemas(method) for method in METHODS}
    rows = {method: [] for method in METHODS}
    for index, case in enumerate(cases):
        shift = index % len(METHODS)
        for method in METHODS[shift:] + METHODS[:shift]:
            decision, elapsed = _request(client, endpoint, model, schemas[method], case.question)
            if elapsed is None:
                rows[method].append((index + 1, False, None, True, None))
                continue
            mark = mark_of(method, decision['arguments'])
            rows[method].append((index + 1, decision['tool'] == case.tool, mark, False, elapsed))
    return {method: summarize(cases, rows[method]) for method in METHODS}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true')
    parser.add_argument('--endpoint')
    parser.add_argument('--model')
    options = parser.parse_args()
    if options.live:
        if not options.model or not options.endpoint or not valid_endpoint(options.endpoint):
            parser.error('live comparison requires a model and a trusted completion endpoint')
        transport = httpx.HTTPTransport(trust_env=False)
    else:
        if options.endpoint or options.model:
            parser.error('use --live explicitly for a real comparison')
        transport = httpx.MockTransport(_fake)
    with httpx.Client(transport=transport, trust_env=False, follow_redirects=False,
                      timeout=B14ExecutionConfig.timeout_seconds) as client:
        report = asyncio.run(evaluate(CASES, client, options.endpoint or 'https://example.invalid/',
                                      options.model or 'fixture'))
    print(json.dumps({'mode': 'live' if options.live else 'fake', 'methods': report},
                     allow_nan=False))
    return int(any(row['error'] for row in report.values()))


if __name__ == '__main__':
    raise SystemExit(main())
