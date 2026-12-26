"""질문 하나가 로그인 서버에 물은 것들의 시간표. 실제 캐시, 연결, 요청 경계를 지난다. 서버의 답만 대역이다."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging

import httpx
import pytest
from starlette.responses import JSONResponse

from _support.pc_tool_lanes import RUN
from app import identity_call_map as metrics
from app.chat_stream_timing import ChatStreamTiming
from app.control_plane_identity_worker import CloudflareControlPlaneIdentityAuthority as Authority
from app.identity_call_cache import CachedIdentityAuthority
from app.local_service_bridge import HttpRpcBinding
from app.pc_correlation import run_hash
from app.request_telemetry import RequestTelemetryMiddleware

CHAT, ENGINE = "/api/chat/stream", "/internal/chat/engine-pc-files"
CURRENT, MEMBER = "resolve_current_auth_session", "resolve_product_user_for_subject"
OTHER_RUN = "chat_pcq_" + "e" * 32
OWNER, SUBJECT = "usr_" + "a" * 32, "sub_" + "c" * 32
TOKEN, SESSION, DEVICE = ("fixture-%s-never-log" % name for name in ("token", "session", "device"))
EMAIL = "fixture@private.invalid"


def binding(client):
    return HttpRpcBinding("https://identity.example.test", TOKEN * 2, client=client)


async def request(path, work):
    """운영의 요청 경계를 지나는 요청 하나."""
    async def endpoint(scope, receive, send):
        await JSONResponse(await work())(scope, receive, send)

    app = RequestTelemetryMiddleware(endpoint, emitter=lambda _event: None)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://example.test") as client:
        return await client.post(path)


def fields(line):
    return dict(word.split("=", 1) for word in line.split()[1:])


def timelines(caplog):
    """[(머리, [[번호, 구간, 물음, 제품, 어떻게, 시작, 끝]])]"""
    told = []
    for record in caplog.records:
        line = record.getMessage()
        if not line.startswith("identity_call_timeline "):
            continue
        # The run's short hash is the journal's own link between a question and its PC work.
        assert RUN not in line and "example.test" not in line
        for value in (SUBJECT, OWNER, TOKEN, SESSION, EMAIL, DEVICE):
            assert value not in line and hashlib.sha256(value.encode()).hexdigest()[:12] not in line
        head, *rows = line.split(" | ")
        rows = [[*row.split()[:5], *map(int, row.split()[5].split("-"))] for row in rows]
        assert fields(head)["calls"] == str(len(rows))
        told.append((fields(head), rows))
    return told


def answered(delay=0.0, first=200):
    codes = [first]

    async def answer(asked):
        await asyncio.sleep(delay)
        told = {"product_user_id": OWNER} if asked.url.path.endswith(MEMBER) else {"email": EMAIL, "device": DEVICE}
        return httpx.Response(codes.pop() if codes else 200, json={"ok": True, **told})

    return httpx.AsyncClient(transport=httpx.MockTransport(answer))


async def ask(rpc, product="b62", user=OWNER):
    return await rpc.resolve_current_auth_session({"product_id": product, "product_user_id": user})


async def member(port, subject=SUBJECT):
    return await port.resolve_product_user_for_subject(product_id="b62", canonical_subject_id=subject)


async def test_remembered_joined_sent_and_sent_again_are_told_apart(caplog):
    caplog.set_level(logging.INFO)
    async with answered(0.05, first=409) as client:
        rpc = binding(client)
        cached = CachedIdentityAuthority(inner := Authority(rpc))

        async def question():
            await asyncio.gather(member(cached), member(cached))
            return [await member(cached), await member(inner), await ask(rpc, "b54-padiem-claw") and "pc"]

        assert (await request(CHAT, question)).json() == [OWNER, OWNER, "pc"]
    [(head, rows)] = timelines(caplog)
    assert (head["kind"], head["asks"]) == ("question", "2") and "run_hash" not in head
    assert sorted(row[:5] for row in rows[:3]) == [
        ["1", "preflight", MEMBER, "chat", how] for how in ("join", "resent", "sent")]
    assert [row[:5] for row in rows[3:]] == [
        ["1", "preflight", MEMBER, "chat", "hit"], ["1", "preflight", MEMBER, "chat", "hit"],
        ["2", "preflight", CURRENT, "pc", "sent"]]
    by = {row[4]: row for row in rows[:3]}
    assert by["resent"][5] >= by["sent"][6] and by["join"][6] >= by["resent"][6] - 1
    assert all(row[5] == row[6] for row in rows if row[4] == "hit")


async def test_calls_sent_together_overlap_and_calls_in_turn_do_not(caplog):
    caplog.set_level(logging.INFO)
    async with answered(0.1) as client:
        rpc = binding(client)

        async def question():
            await asyncio.sleep(0.05)
            await asyncio.gather(ask(rpc), ask(rpc, "b54-padiem-claw"))
            await ask(rpc)

        await request(CHAT, question)
    [(head, (one, two, again))] = timelines(caplog)
    assert min(one[6], two[6]) - max(one[5], two[5]) >= 60 and again[5] >= max(one[6], two[6])
    assert one[5] >= 30, "counted from the start of the question"
    assert (one[0], two[0], again[0], head["asks"]) == ("1", "2", "1", "2"), "the third asked what the first did"


async def test_every_stage_of_a_question_is_named(caplog):
    caplog.set_level(logging.INFO)
    async with answered() as client:
        rpc = binding(client)

        async def callback():
            metrics.link_run(RUN)
            await ask(rpc)

        async def question():
            with metrics.identity_stage("login"):
                await ask(rpc)
            timing = ChatStreamTiming()
            await ask(rpc)
            timing.mark("usage")
            await ask(rpc)
            metrics.link_run(RUN)
            await asyncio.sleep(0.05)
            await request(ENGINE, callback)
            with metrics.identity_stage("save"):
                await ask(rpc)
            with metrics.identity_stage("keepwarm"):
                await ask(rpc)

        await request(CHAT, question)
    [(head, rows)] = timelines(caplog)
    assert [(row[0], row[1]) for row in rows] == [("1", name) for name in ("login", "preflight", "tools", "engine", "save")]
    assert rows[3][5] >= 40, "the callback is on the clock of its question"
    assert head["run_hash"] == run_hash(RUN) and not metrics._open_runs


async def test_two_questions_at_once_keep_their_own_lines(caplog):
    caplog.set_level(logging.INFO)
    async with answered(0.05) as client:
        rpc = binding(client)

        def asking(run, *products):
            async def callback():
                metrics.link_run(run)
                await ask(rpc, products[0], SUBJECT)

            async def question():
                metrics.link_run(run)
                for product in products:
                    await ask(rpc, product)
                await request(ENGINE, callback)

            return request(CHAT, question)

        await asyncio.gather(asking(RUN, "b62", "b62"), asking(OTHER_RUN, "b54-padiem-claw"))
    told = {head["run_hash"]: [(row[0], row[1], row[3]) for row in rows] for head, rows in timelines(caplog)}
    assert told == {run_hash(RUN): [("1", "preflight", "chat"), ("1", "preflight", "chat"), ("2", "engine", "chat")],
                    run_hash(OTHER_RUN): [("1", "preflight", "pc"), ("2", "engine", "pc")]}


@pytest.mark.parametrize("linked", [True, False])
async def test_a_callback_without_its_question_tells_its_own(caplog, linked):
    """누구의 콜백인지 모르면 마침 열려 있는 다른 질문에 붙이지 않는다."""
    caplog.set_level(logging.INFO)
    async with answered() as client:
        async def callback():
            if linked:
                metrics.link_run(RUN)
            await ask(binding(client))

        async def another_question():
            metrics.link_run(OTHER_RUN)
            await request(ENGINE, callback)

        await request(CHAT, another_question)
    [(head, rows)] = timelines(caplog)
    assert head["kind"] == "engine" and rows[0][:2] == ["1", "engine"] and ("run_hash" in head) is linked


async def test_a_question_that_asked_nothing_adds_no_line_and_a_refusal_is_on_it(caplog):
    caplog.set_level(logging.INFO)

    async def nothing():
        return "답"

    assert (await request(CHAT, nothing)).json() == "답" and timelines(caplog) == []
    async with answered(first=403) as client:
        async def refused():
            with pytest.raises(Exception, match="forbidden"):
                await ask(binding(client))

        await request(CHAT, refused)
    [(_head, rows)] = timelines(caplog)
    assert [row[4] for row in rows] == ["sent"]


async def test_a_question_that_was_left_closes_its_line_and_its_run(caplog):
    caplog.set_level(logging.INFO)
    async with answered(30) as client:
        async def question():
            metrics.link_run(OTHER_RUN)
            metrics.link_run(RUN)
            await ask(binding(client))

        left = asyncio.ensure_future(request(CHAT, question))
        while not (metrics._open_runs and next(iter(metrics._open_runs.values())).spans):
            await asyncio.sleep(0)
        assert list(metrics._open_runs) == [run_hash(RUN)]
        left.cancel()
        with pytest.raises(asyncio.CancelledError):
            await left
    [(_head, rows)] = timelines(caplog)
    assert rows[0][6] >= rows[0][5] and not metrics._open_runs


@pytest.mark.parametrize("ending", [None, RuntimeError, asyncio.CancelledError], ids=["answered", "failed", "left"])
async def test_no_ending_leaves_a_question_in_the_open_runs(ending):
    async def question():
        metrics.link_run(OTHER_RUN)
        metrics.link_run(RUN)
        assert list(metrics._open_runs) == [run_hash(RUN)]
        if ending is not None:
            raise ending
        return "답"

    if ending is None:
        assert (await request(CHAT, question)).json() == "답"
    else:
        with pytest.raises(ending):
            await request(CHAT, question)
    assert not metrics._open_runs


@pytest.mark.parametrize("broken", ["write", "build", "number"])
async def test_a_timeline_that_cannot_be_told_changes_nothing(monkeypatch, caplog, broken):
    caplog.set_level(logging.INFO)

    def fail(*_args, **_named):
        raise RuntimeError(TOKEN)

    target = {"write": (metrics.TIMELINE, "info"), "build": (metrics._Map, "timeline"), "number": (metrics, "_Span")}[broken]
    async with answered(first=409) as client:
        rpc = binding(client)

        async def question():
            metrics.link_run(RUN)
            return [await ask(rpc), await member(CachedIdentityAuthority(Authority(rpc)))]

        whole = await request(CHAT, question)
        caplog.clear()
        monkeypatch.setattr(*target, fail)
        assert json.loads((await request(CHAT, question)).content) == whole.json()
    assert timelines(caplog) == [] and TOKEN not in caplog.text and not metrics._open_runs
    assert any(record.getMessage().startswith("identity_call_map ") for record in caplog.records), "the summary is still told"
