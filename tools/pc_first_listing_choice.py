"""First-model names-only benchmark. Run from the repository root:

    python -m tools.pc_first_listing_choice
    python -m tools.pc_first_listing_choice --live --endpoint URL --model ID

Default: offline answer-key fake, NOT an accuracy or latency baseline.
Live: supply a trusted chat-completions endpoint that handles authentication
itself. No ambient credentials, retries or follow-up requests.

It asks what the product asks: the tool definitions, the questions that decide
whether the names are enough and the rule that reads their answers all come
from the product code. Only case numbers, true/false answers, counts and timing
statistics are emitted.
"""
from __future__ import annotations

import argparse
from collections import Counter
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
from app.pc_first_decision import PLAIN_QUESTIONS, names_are_enough, places_note  # noqa: E402

PLACES = [{'label': 'C'}, {'label': 'D'}]
MISSING, NOT_BOOLEAN = 'missing', 'not_boolean'


def valid_endpoint(url):
    try:
        parts = urlsplit(url)
        return bool(parts.hostname and parts.username is None and not parts.query
                    and not parts.fragment and '\\' not in url
                    and (parts.scheme == 'https' or (parts.scheme == 'http' and
                         parts.hostname in {'127.0.0.1', 'localhost', '::1'})))
    except ValueError:
        return False


def tool_schemas():
    """The product's own tool list, as a provider receives it."""
    return [tool.to_provider_schema() for tool in CHAT_PC_TOOL_DEFINITIONS]


def _payload(schemas, question, model):
    return {'model': model,
            'messages': [{'role': 'system', 'content': places_note(PLACES)},
                         {'role': 'user', 'content': question}],
            'tools': schemas, 'tool_choice': 'auto', 'stream': False}


def _fake(request):
    """The offline answer-key fake: it reads the case answer."""
    body = json.loads(request.content)
    case = next(item for item in CASES if item.question == body['messages'][-1]['content'])
    call = {'id': 'fake', 'type': 'function', 'function': {
        'name': case.tool, 'arguments': json.dumps(dict.fromkeys(PLAIN_QUESTIONS, not case.plain))}}
    return httpx.Response(200, json={'model': body['model'], 'choices': [{
        'finish_reason': 'tool_calls',
        'message': {'role': 'assistant', 'content': None, 'tool_calls': [call]}}]})


def _request(client, endpoint, model, schemas, question):
    """(tool, arguments, milliseconds), or None when there was no readable answer."""
    start = perf_counter()
    try:
        response = client.post(endpoint, json=_payload(schemas, question, model))
        elapsed = (perf_counter() - start) * 1000
        response.raise_for_status()
        choice, = response.json()['choices']
        calls = choice['message'].get('tool_calls')
        if not isinstance(calls, list) or not calls:
            return None, {}, elapsed
        function = calls[0]['function']
        raw = function.get('arguments')
        arguments = json.loads(raw) if isinstance(raw, str) else raw
        return function['name'], arguments if isinstance(arguments, dict) else {}, elapsed
    except (httpx.HTTPError, AttributeError, KeyError, TypeError, ValueError, RecursionError):
        return None


def _answer(arguments, name):
    if name not in arguments:
        return MISSING
    value = arguments[name]
    return value if isinstance(value, bool) else NOT_BOOLEAN


def _case_row(number, case, reply):
    if reply is None:
        return {'case': number, 'error': True}
    tool, arguments, _elapsed = reply
    plain = names_are_enough(arguments)
    return {'case': number, 'tool_right': tool == case.tool,
            'answers': {name: _answer(arguments, name) for name in PLAIN_QUESTIONS},
            'plain': plain, 'right': tool == case.tool and plain == case.plain}


def summarize(cases, rows, times):
    answered = [(case, row) for case, row in zip(cases, rows, strict=True) if 'error' not in row]
    return {
        'total': len(rows),
        'error': len(rows) - len(answered),
        'tool_right': sum(row['tool_right'] for _case, row in answered),
        'answers': {name: Counter(str(row['answers'][name]).lower() for _case, row in answered)
                    for name in PLAIN_QUESTIONS},
        'plain_right': sum(row['right'] for case, row in answered if case.plain),
        'more_right': sum(row['right'] for case, row in answered if not case.plain),
        'wrongly_plain': [row['case'] for case, row in answered if row['plain'] and not case.plain],
        'wrong_cases': [row['case'] for _case, row in answered if not row['right']],
        'median_ms': median(times) if times else None,
        'cases': rows,
    }


def evaluate(cases, client, endpoint, model):
    if not valid_endpoint(endpoint):
        raise ValueError('invalid benchmark endpoint')
    schemas, rows, times = tool_schemas(), [], []
    for number, case in enumerate(cases, 1):
        reply = _request(client, endpoint, model, schemas, case.question)
        rows.append(_case_row(number, case, reply))
        if reply is not None:
            times.append(reply[2])
    return summarize(cases, rows, times)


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
        report = evaluate(CASES, client, options.endpoint or 'https://example.invalid/',
                          options.model or 'fixture')
    print(json.dumps({'mode': 'live' if options.live else 'fake', 'result': report}, allow_nan=False))
    return int(bool(report['error']))


if __name__ == '__main__':
    raise SystemExit(main())
