"""Exercise the request journal through the real cache, binding and ASGI boundary."""
import asyncio
import hashlib
import json
import logging
from types import SimpleNamespace

import httpx
import pytest
from starlette.requests import Request
from starlette.responses import JSONResponse

from _support.pc_tool_lanes import LISTED, RUN, PcLanes, event
from _support.turn_save import ANSWER
from app import chat_connector_tools as connectors
from app import chat_pc_drive, chat_routes, pc_work_context
from app import identity_call_map as metrics
from app import local_service_bridge as bridge
from app import oracle_mesh_engine_auth as engine
from app.control_plane_identity import IdentityBridgeError
from app.control_plane_identity_worker import CloudflareControlPlaneIdentityAuthority as Authority
from app.pc_correlation import run_hash
from app.identity_call_cache import CachedIdentityAuthority
from app.request_telemetry import RequestTelemetryMiddleware

CHAT = '/api/chat/stream'
ENGINE = '/internal/chat/engine-pc-files'
CURRENT = 'resolve_current_auth_session'
SUBJECT = 'sub_' + 'c' * 32
OWNER = 'usr_' + 'a' * 32
SESSION = 'fixture-session-never-log'
TOKEN = 'fixture-token-never-log'
DEVICE = 'fixture-device-never-log'
EMAIL = 'fixture@private.invalid'


def binding(client):
    return bridge.HttpRpcBinding('https://identity.example.test', TOKEN * 2, client=client)


async def request(path, work):
    async def endpoint(scope, receive, send):
        result = await work()
        await JSONResponse(result)(scope, receive, send)

    app = RequestTelemetryMiddleware(endpoint, emitter=lambda event: None)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://example.test') as client:
        return await client.post(path)


def fields(line):
    return dict(word.split('=', 1) for word in line.split()[1:])


def journal(caplog):
    lines = [record.getMessage() for record in caplog.records
             if record.getMessage().startswith(('identity_rpc_client ', 'identity_call_map '))]
    for value in (SUBJECT, OWNER, TOKEN, SESSION, EMAIL, DEVICE):
        assert all(value not in line and hashlib.sha256(value.encode()).hexdigest()[:12] not in line
                   for line in lines)
    return ([fields(line) for line in lines if line.startswith('identity_rpc_client ')],
            [fields(line) for line in lines if line.startswith('identity_call_map ')])


async def test_products_replay_and_exact_repeats_are_not_conflated(caplog):
    caplog.set_level(logging.INFO)
    requests = []

    def answer(req):
        requests.append(json.loads(req.content))
        return httpx.Response(409 if len(requests) == 1 else 200, json={'ok': True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
        rpc = binding(client)

        async def question():
            for product, uid in [('b62', OWNER), ('b54-padiem-claw', OWNER), ('b62', OWNER), ('b62', SUBJECT)]:
                await rpc.resolve_current_auth_session({'product_id': product, 'product_user_id': uid})
            return {'answer': 'unchanged'}

        result = await request(CHAT, question)
    assert result.content == b'{"answer":"unchanged"}'
    assert len(requests) == 5 and requests[0] == requests[1] == requests[3]
    events, summaries = journal(caplog)
    assert [row['product'] for row in events] == ['chat', 'chat', 'pc', 'chat', 'chat']
    assert [row['attempt'] for row in events] == ['1', '2', '1', '1', '1']
    original = ['method', 'status', 'ttfb_ms', 'reused', 'colo', 'attempt']
    for row in events:
        assert list(row) == [*original, 'product', 'stage', 'cache']
    assert {row['cache'] for row in events} == {'sent'}
    summary, = summaries
    assert (summary['kind'], summary['calls'], summary['sent'], summary['duplicate_sent']) == (
        'question', '4', '5', '2')
    assert 'run_hash' not in summary


async def test_real_single_flight_and_both_cache_layers(caplog):
    caplog.set_level(logging.INFO)
    posted = []

    async def answer(req):
        posted.append(req.url.path)
        await asyncio.sleep(0)
        return httpx.Response(200, json={'ok': True, 'product_user_id': OWNER})

    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
        inner = Authority(binding(client))
        cached = CachedIdentityAuthority(inner)

        def lookup(port):
            return port.resolve_product_user_for_subject(product_id='b62', canonical_subject_id=SUBJECT)

        async def question():
            results = await asyncio.gather(lookup(cached), lookup(cached))
            return [*results, await lookup(cached), await lookup(inner)]

        assert (await request(CHAT, question)).json() == [OWNER] * 4
    assert len(posted) == 1
    events, summaries = journal(caplog)
    assert sorted(e['cache'] for e in events) == ['hit', 'hit', 'join', 'sent']
    summary, = summaries
    assert (summary['preflight_calls'], summary['preflight_sent'], summary['duplicate_sent']) == ('4', '1', '0')


async def test_engine_callback_is_a_separate_request_and_uses_only_existing_hash(caplog):
    caplog.set_level(logging.INFO)
    req = Request({"type": "http", "app": SimpleNamespace(state=SimpleNamespace())})

    async def callback():
        _, _, refusal = await engine._engine_pc_files_owner(req, product='chat', subject_id=SUBJECT, run_id=RUN)
        assert refusal is not None
        return refusal.status_code

    async def question():
        assert (await request(ENGINE, callback)).json() == 503
        return 'same'

    assert (await request(CHAT, question)).json() == 'same'
    _, summaries = journal(caplog)
    nested, outer = summaries
    assert nested['kind'] == 'engine' and nested['run_hash'] == run_hash(RUN)
    assert outer['kind'] == 'question' and 'run_hash' not in outer
    assert RUN not in caplog.text


@pytest.mark.parametrize('scope', [
    pytest.param(lambda: metrics.identity_request({'method': 'POST', 'path': CHAT}), id='request'),
    pytest.param(lambda: metrics.identity_stage('login'), id='stage'),
    pytest.param(lambda: metrics.joined(CURRENT, 'b62'), id='join'),
    pytest.param(lambda: metrics.native_attempt(object(), CURRENT, {}), id='native'),
    pytest.param(lambda: metrics.native_attempt(binding(object()), CURRENT, {}), id='already-journaled'),
])
def test_frozen_refusal_passes_through_observation_unchanged(scope):
    refusal = IdentityBridgeError(401, 'inactive_auth_session', 'inactive')
    with metrics.identity_request({'method': 'POST', 'path': CHAT}), metrics.identity_stage('tools'):
        outer = metrics._current.get()
        with pytest.raises(IdentityBridgeError) as caught:
            with scope():
                raise refusal

        assert caught.value is refusal
        assert (caught.value.status_code, caught.value.code) == (401, 'inactive_auth_session')
        assert metrics._current.get() is outer
        assert metrics._override.get() == 'tools'


async def test_cached_login_refusal_remains_401(monkeypatch, caplog):
    from starlette.applications import Starlette
    from starlette.routing import Route
    from _support.turn_save import body, post
    from app import session_revocation_guard as guard

    caplog.set_level(logging.INFO)
    refusal = IdentityBridgeError(401, 'inactive_auth_session', 'inactive')
    observed = []

    async def resolve(payload):
        assert payload == {'session_id': SESSION}
        raise refusal

    async def ahead(kind, owner, session_id, foreground, background):
        try:
            return await foreground()
        except IdentityBridgeError as exc:
            observed.append(exc)
            raise

    claims = SimpleNamespace(user_id=OWNER, canonical_session_id=SESSION, persona_key_id=None)
    monkeypatch.setattr(guard, 'decode_session_claims', lambda settings, raw: claims)
    app = Starlette(routes=[Route(CHAT, chat_routes.api_chat_stream, methods=['POST'])])
    app.state.settings = SimpleNamespace(auth_mode='google', local_verify_enabled=False)
    app.state.history_store = object()
    app.state.control_plane_identity_authority = Authority(SimpleNamespace(resolve_auth_session=resolve))
    app.state.auth_validation_cache = SimpleNamespace(get_or_load_ahead=ahead)
    app.add_middleware(guard.SessionRevocationGuardMiddleware)
    app.add_middleware(RequestTelemetryMiddleware, emitter=lambda event: None)

    status, response = await post(app, CHAT, body(), headers=[(b'cookie', f'{guard.SESSION_COOKIE}={TOKEN}'.encode())])
    assert status == 401
    assert json.loads(response)['error']['code'] == 'login_required'
    error, = observed
    assert error is refusal
    assert (error.status_code, error.code) == (401, 'inactive_auth_session')
    _, summaries = journal(caplog)
    summary, = summaries
    assert summary['login_sent'] == '1'


async def test_native_binding_overlap_and_login_scope(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    from app.shared_session_middleware import ACCESS_COOKIE, SharedSessionMiddleware
    from _support.turn_save import post

    clock = [0.0]
    monkeypatch.setattr(metrics, 'perf_counter', lambda: clock[0])
    first = asyncio.Event()
    second = asyncio.Event()

    class Native:
        async def resolve_connector_workspace(self, payload):
            if clock[0] == 0.0:
                clock[0] = 1.0
            elif payload['session_id'] == SESSION:
                clock[0] = 2.0
                first.set()
                await second.wait()
                clock[0] = 5.0
            else:
                clock[0] = 4.0
                second.set()
            return {'ok': True, 'workspace': {'present': False}}

    port = Authority(Native())

    async def login(req, token):
        assert token == TOKEN
        await port.resolve_connector_workspace(session_id=SESSION)
        return OWNER

    async def endpoint(scope, receive, send):
        clock[0] = 1.0
        leader = asyncio.create_task(port.resolve_connector_workspace(session_id=SESSION))
        await first.wait()
        await port.resolve_connector_workspace(session_id=DEVICE)
        await leader
        await JSONResponse({'ok': True})(scope, receive, send)

    # The two lookup intervals [1,5] and [2,4] overlap completely.
    flow = SimpleNamespace(auth=SimpleNamespace(user_id=login))
    app = RequestTelemetryMiddleware(SharedSessionMiddleware(endpoint, flow=flow), emitter=lambda event: None)
    status, _ = await post(app, CHAT, {}, headers=[(b'cookie', f'{ACCESS_COOKIE}={TOKEN}'.encode())])
    assert status == 200
    events, summaries = journal(caplog)
    assert [e['stage'] for e in events] == ['login', 'preflight', 'preflight']
    summary, = summaries
    assert float(summary['preflight_wait_ms']) == 4000
    assert float(summary['wait_ms']) == 5000
    assert (summary['calls'], summary['sent'], summary['duplicate_sent']) == ('3', '3', '1')


@pytest.mark.parametrize('case,text', [
    ('ordinary', '두 문장으로 인사해 줘'), ('short', '내 PC는 연결됐니?'),
    ('tool', '내 PC의 D드라이브 목록 보여줘'), ('google', '구글 드라이브에서 보고서 찾아줘'),
])
@pytest.mark.parametrize('broken', [False, True], ids=['journal', 'offline-journal'])
async def test_stream_routes(monkeypatch, caplog, case, text, broken):
    caplog.set_level(logging.INFO)
    reply = (event(delta_content=ANSWER), event(done=True))
    lanes = PcLanes(monkeypatch, events=None if case == 'tool' else reply)
    original = chat_routes._chat_pc_tools_for_turn
    posted = []

    def answer(req):
        posted.append(req.url.path.rsplit('/', 1)[-1])
        return httpx.Response(200, json={'ok': True, 'workspace': {'present': False}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
        rpc = binding(client)

        async def context(_request, *, owner_id):
            await rpc.resolve_current_auth_session({'product_id': 'b62', 'product_user_id': OWNER})
            if case in ('short', 'tool'):
                await rpc.resolve_current_auth_session({'product_id': 'b54-padiem-claw', 'product_user_id': OWNER})
                await rpc.resolve_connector_owner_scope({'session_id': SESSION})

        async def offered(*args, **kwargs):
            await rpc.resolve_current_auth_session({'product_id': 'b62', 'product_user_id': OWNER})
            return await original(*args, **kwargs)

        async def google(_request, *, uid):
            await Authority(rpc).resolve_connector_workspace(session_id=SESSION)
            return connectors.ConnectorToolGrant(reason=connectors.GRANT_REASON_GRANTED,
                                                drive=True, calendar=False, gmail=False)

        async def connected(*_args, **_kwargs):
            return chat_pc_drive.PC_CONNECTION_AVAILABLE

        monkeypatch.setattr(pc_work_context, 'build_pc_work_context_text', context)
        monkeypatch.setattr(chat_routes, '_chat_pc_tools_for_turn', offered)
        monkeypatch.setattr(connectors, '_grant_decision_for_uid', google)
        monkeypatch.setattr(connectors, '_GRANT_CACHE', {})
        monkeypatch.setattr(chat_pc_drive, 'chat_pc_connection_state', connected)
        failed_writes = []

        def offline(*args):
            failed_writes.append(True)
            raise RuntimeError(EMAIL)

        if broken:
            monkeypatch.setattr(metrics.CLIENT, 'info', offline)
            monkeypatch.setattr(metrics._LOG, 'info', offline)
        status, frames = await lanes.frames('chat', text, pc_run_id=RUN)
    assert status == 200
    assert ''.join(v['delta'] for name, v in frames if name == 'delta') == (LISTED if case == 'tool' else ANSWER)
    assert lanes.sent_commands() == int(case == 'tool')
    assert ('resolve_connector_workspace' in posted) == (case == 'google')
    if broken:
        assert len(failed_writes) == len(posted) + 1
        assert EMAIL not in caplog.text
        return
    events, summaries = journal(caplog)
    summary, = summaries
    assert summary['kind'] == 'question'
    assert [e['method'] for e in events] == posted
    assert summary['calls'] == summary['sent'] == str(len(posted))
    assert summary['preflight_sent'] == ('3' if case in ('short', 'tool') else '1')
    assert summary['tools_sent'] == ('2' if case == 'google' else '1')
    assert summary['duplicate_sent'] == '1'
    assert (summary.get('run_hash') == run_hash(RUN)) == (case == 'tool')


async def test_cancelled_request_counts_the_send_but_never_waits_for_shielded_loader(caplog):
    caplog.set_level(logging.INFO)
    started, finish = asyncio.Event(), asyncio.Event()

    async def answer(req):
        started.set()
        await finish.wait()
        return httpx.Response(200, json={'ok': True, 'product_user_id': OWNER})

    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
        cached = CachedIdentityAuthority(Authority(binding(client)))

        async def lookup():
            return await cached.resolve_product_user_for_subject(product_id='b62', canonical_subject_id=SUBJECT)

        work = asyncio.create_task(request(CHAT, lookup))
        try:
            await started.wait()
            work.cancel()
            with pytest.raises(asyncio.CancelledError):
                await work
            _, summaries = journal(caplog)
        finally:
            finish.set()
            assert await lookup() == OWNER
    summary, = summaries
    assert summary['calls'] == summary['sent'] == '1'
    assert journal(caplog)[1] == summaries


async def test_engine_denial_and_foreground_request_never_mix(caplog):
    caplog.set_level(logging.INFO)

    def denied(req):
        return httpx.Response(403, json={'message': TOKEN})

    async with httpx.AsyncClient(transport=httpx.MockTransport(denied)) as client:
        port = Authority(binding(client))
        state = SimpleNamespace(control_plane_identity_authority=port)
        req = Request({'type': 'http', 'app': SimpleNamespace(state=state)})

        async def callback():
            _, _, refusal = await engine._engine_pc_files_owner(req, product='chat', subject_id=SUBJECT, run_id=RUN)
            assert refusal is not None
            return [refusal.status_code, json.loads(bytes(refusal.body))]

        async def question():
            metrics.link_run(DEVICE)
            return await asyncio.sleep(0, result='done')

        engine_result, screen = await asyncio.gather(request(ENGINE, callback), request(CHAT, question))
    assert engine_result.json()[0] == 401 and 'canonical_session_required' in engine_result.text
    assert screen.json() == 'done'
    events, summaries = journal(caplog)
    event_row, = events
    assert (event_row['stage'], event_row['method']) == ('engine', 'resolve_product_user_for_subject')
    two = {s['kind']: s for s in summaries}
    assert len(summaries) == 2 and two['engine']['engine_sent'] == '1'
    assert two['engine']['run_hash'] == run_hash(RUN)
    assert two['question']['calls'] == '0' and 'run_hash' not in two['question']


async def test_storage_and_keepwarm_and_unrelated_service(monkeypatch, caplog):
    from app import claw_general_run_history as history, claw_memory_routes as memory

    caplog.set_level(logging.INFO)
    monkeypatch.setattr(history, 'auth_ready', lambda req: True)
    monkeypatch.setattr(history, 'current_user_id', lambda req: OWNER)
    req = Request({'type': 'http', 'app': SimpleNamespace(state=SimpleNamespace())})

    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(200, json={'ok': True}))) as client:
        rpc = binding(client)

        async def workspace(req, uid):
            await rpc.resolve_auth_session({'session_id': SESSION})
            return 'workspace'

        monkeypatch.setattr(memory, '_resolve_memory_workspace', workspace)

        async def question():
            await rpc._warm_once()
            await rpc.other_service({'token': TOKEN})
            await history.project_completed_chat_turn(req, user_text=TOKEN, answer=EMAIL,
                                                      product='claw', conversation_id='conversation')
            return 'done'

        assert (await request(CHAT, question)).json() == 'done'
    events, summaries = journal(caplog)
    assert [e.get('stage') for e in events] == ['keepwarm', None, 'save']
    summary, = summaries
    assert summary['calls'] == summary['save_sent'] == '1'
    assert 'keepwarm_sent' not in summary


async def test_journal_failure_does_not_change_success_denial_or_retry(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    attempts = []

    def answer(req):
        attempts.append(req.url.path)
        return httpx.Response((409, 200, 403)[len(attempts) - 1], json={'ok': True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
        rpc = binding(client)

        async def question():
            result = await rpc.resolve_current_auth_session({'product_id': TOKEN, 'email': EMAIL, 'device': DEVICE})
            with pytest.raises(bridge.ServiceRpcHttpError) as refusal:
                await rpc.resolve_auth_session({'session_id': SESSION})
            return [result, refusal.value.code]

        baseline = await request(CHAT, question)
        events, _ = journal(caplog)
        assert all(e['product'] in ('chat', 'pc') for e in events)
        expected = list(attempts)
        attempts.clear()
        failures = []

        def fail(*args):
            failures.append(True)
            raise RuntimeError(TOKEN)

        monkeypatch.setattr(metrics.CLIENT, 'info', fail)
        monkeypatch.setattr(metrics._LOG, 'info', fail)
        actual = await request(CHAT, question)
    assert len(failures) == 4 and attempts == expected
    assert baseline.content == actual.content == b'[{"ok":true},"service_rpc_forbidden"]'
    assert TOKEN not in caplog.text


async def test_equivalent_payloads_are_counted_across_stages_not_between_requests(caplog):
    from app.chat_stream_timing import ChatStreamTiming

    caplog.set_level(logging.INFO)
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(200, json={'ok': True}))) as client:
        rpc = binding(client)

        async def question():
            timing = ChatStreamTiming()
            await rpc.resolve_current_auth_session({'product_id': 'b62', 'product_user_id': OWNER})
            timing.mark('usage')
            await rpc.resolve_current_auth_session({'product_user_id': OWNER, 'product_id': 'b62'})
            return None

        await request(CHAT, question)
        await request(CHAT, question)
    _, summaries = journal(caplog)
    assert len(summaries) == 2
    for row in summaries:
        assert row['duplicate_sent'] == row['tools_duplicate_sent'] == '1'
        assert row['preflight_duplicate_sent'] == '0'


async def test_refresh_ahead_does_not_charge_the_asking_request(caplog):
    from app.session_revocation_guard import SessionRevocationGuardMiddleware

    caplog.set_level(logging.INFO)
    guard = SessionRevocationGuardMiddleware(None)
    claims = SimpleNamespace(user_id=OWNER)

    async def ahead(kind, owner, session_id, foreground, background):
        refresh = asyncio.create_task(background())
        with pytest.raises(RuntimeError, match='offline'):
            await refresh
        return owner

    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(200, json={'ok': True}))) as client:
        rpc = binding(client)

        async def resolve(*, session_id):
            await rpc.resolve_auth_session({'session_id': session_id})
            raise RuntimeError('offline')

        async def question():
            verdict = await guard._resolve_canonical_session(
                claims, SESSION, resolve, SimpleNamespace(get_or_load_ahead=ahead))
            return verdict.authenticated

        assert (await request(CHAT, question)).json() is True
    events, summaries = journal(caplog)
    assert [e['stage'] for e in events] == ['keepwarm']
    assert [s['sent'] for s in summaries] == ['0']
