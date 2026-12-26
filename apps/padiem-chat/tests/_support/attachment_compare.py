"""두 채팅 경로의 실제 ASGI 요청과 저장 결과를 같은 형식으로 읽는다."""
from __future__ import annotations

import base64
import json
from copy import deepcopy
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app import file_lane
from app.chat_attachment_links import record_attachment
from app.queue_store_proxy import QueueForwardingHistoryStore
from app.tus_chat_attachment import ChatAttachmentStore

from _support.answer_lanes import ANSWER, LaneModel, prepare
from _support.compare_usage import MeasuredUsage
from _support.turn_save import (
    OWNER,
    body,
    chat_app,
    last_sse,
    open_store,
    post,
    saved_turns,
)

CHAT = '/api/chat'
STREAM = '/api/chat/stream'
IMAGE = {'type': 'image', 'name': 'dot.png', 'media_type': 'image/png'}
PNG = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='
PHOTO = {**IMAGE, 'base64': PNG}
DOC = {'type': 'document', 'name': 'a.txt', 'media_type': 'text/plain', 'text': 'sky-713'}
OTHER = {**DOC, 'name': 'b.txt', 'text': 'sea-298'}
FILE = 'file_' + 'a' * 32
FOLLOW = '앞 질문에 첨부한 문서의 내용을 다시 알려줘'
FIRST = '첫 문서를 확인했습니다.'
CASES = {
    'image': [PHOTO],
    'document': [DOC],
    'mixed': [DOC, PHOTO, OTHER],
    'over_limit': [DOC, PHOTO, OTHER, {**DOC, 'name': 'c.txt'}],
    'empty': [{**DOC, 'text': ''}],
    'unreadable': [{'type': 'file', 'file_id': FILE}],
    'follow_up': [],
    'binary': [IMAGE],
}


class Model(LaneModel):
    def __init__(self, turns):
        super().__init__(turns)
        self.inputs = []

    def _next(self, messages, options):
        self.inputs.append(deepcopy((messages, options.get('attachments', 'omitted'),
                                     options.get('additional_system_context'))))
        return super()._next(messages, options)


def setup(monkeypatch):
    prepare(monkeypatch)
    monkeypatch.setenv('PADIEM_CHAT_MAX_ATTACHMENTS_PER_MESSAGE', '3')
    monkeypatch.setattr(file_lane, 'owner', AsyncMock(return_value=OWNER))


async def binary_post(app, path, payload):
    header = json.dumps(payload).encode()
    raw = len(header).to_bytes(4, 'big') + header + base64.b64decode(PNG)

    async def framed(scope, receive, send):
        scope['headers'] = [(b'host', b'test'), (b'content-type', b'application/octet-stream'),
                            (b'content-length', str(len(raw)).encode())]

        async def read():
            message = await receive()
            return {**message, 'body': raw}

        await app(scope, read, send)

    return await post(framed, path, {})


async def upload(app, store, data):
    """객체 보관함만 메모리로 대신하고 파일 판독과 연결은 실제 구현을 쓴다."""
    meta = dict(attachment_id=FILE, user_id=OWNER, name=DOC['name'], media_type=DOC['media_type'],
                size_bytes=len(data), sha256=sha256(data).hexdigest(), conversation_id=None)
    key = f'chat-attachments/{OWNER}/{FILE}'
    bucket = {key + '/body': SimpleNamespace(body=data),
              key + '/meta.json': SimpleNamespace(body=json.dumps(meta).encode())}
    app.state.chat_attachment_store = ChatAttachmentStore(bucket)
    assert await record_attachment(store.db, attachment_id=FILE, user_id=OWNER, size_bytes=len(data))


def response(text):
    if not text.startswith('event:'):
        reply = json.loads(text)
        return reply, reply.get('answer')
    events = [last_sse(frame) for frame in text.strip().split('\n\n')]
    assert [name for name, _ in events if name in ('done', 'error')] == ['done']
    name, reply = events[-1]
    assert name == 'done' and reply['done'] is True
    return reply, ''.join(item['delta'] for event, item in events if event == 'delta')


async def observe(case, path):
    store, db = open_store()
    queue = AsyncMock()
    turns = [(ANSWER, 'stop')]
    if case == 'follow_up':
        turns.insert(0, (FIRST, 'stop'))
    model = Model(turns)
    app = chat_app(QueueForwardingHistoryStore(store, queue), model)
    app.state.usage_gate_enforced = True
    app.state.usage_gate = gate = MeasuredUsage(db)
    try:
        payload = body(attachments=CASES[case])
        prior_id = None
        if case == 'unreadable':
            await upload(app, store, b'\xff\xfe\x80')
        if case == 'follow_up':
            await upload(app, store, DOC['text'].encode())
            status, text = await post(app, CHAT, body(attachments=[{'type': 'file', 'file_id': FILE}]))
            assert status == 200, text
            prior = json.loads(text)
            assert prior['answer'] == FIRST
            prior_id = prior['conversation_id']
            assert prior['attachments'][0]['file_id'] == FILE
            payload = body(prior_id, FOLLOW)
        send = binary_post if case == 'binary' else post
        status, text = await send(app, path, payload)
        reply, answer = response(text)
        ids = [row[0] for row in db.execute('SELECT id FROM conversations')]
        assert ids == ([reply['conversation_id']] if status == 200 else [])
        if prior_id is not None:
            assert ids == [prior_id]
        return {
            'status': status, 'answer': answer, 'error': reply.get('error'),
            'attachments': reply.get('attachments'), 'evidence': reply.get('evidence'),
            'calls': model.calls, 'inputs': model.inputs, 'usage': gate.calls, 'pc': queue.mock_calls,
            'saved': saved_turns(db),
            'sources': [row[0] for row in db.execute('SELECT sources FROM messages ORDER BY sequence_number')],
            'uploads': [tuple(row) for row in db.execute('SELECT id, user_id, size_bytes FROM chat_attachments')],
            'links': [(row[0], row[1], row[2] == ids[0]) for row in db.execute(
                'SELECT attachment_id, user_id, conversation_id FROM chat_attachment_links')],
            'runs': db.execute('SELECT count(*) FROM claw_run_history').fetchone()[0],
        }
    finally:
        db.close()
