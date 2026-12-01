"""Isolated Engine process for the signed PC range round trip."""

import asyncio
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
import json
import sys
from types import SimpleNamespace
from unittest.mock import patch

from app.claw_pc_query_step_driver import build_chat_pc_query_tool_binding, build_live_pc_query_driver
from app.execution_admission import TrustedExecutionAdmission
from app.execution_admission_service import AdmissionBoundOrchestrationEngineService


def main():
    protocol = sys.stdout
    secret = sys.argv[1]

    def send(message):
        print(json.dumps(message), file=protocol, flush=True)

    class ChatCallback:
        async def fetch(self, request):
            send({"callback": {"url": request.url, "headers": request.headers, "body": request.body}})
            response = json.loads(sys.stdin.buffer.readline())

            async def text():
                return response["body"]

            return SimpleNamespace(status=response["status"], text=text)

    class TestAdmission:
        def resolve_admission(self, request):
            now = datetime.now(timezone.utc)
            return TrustedExecutionAdmission(
                decision_id="test-admission", app_id=request.app_id, subject_id=request.subject_id,
                capability=request.capability, allowed=True, authority_ref="test:authority",
                policy_revision="test:policy", issued_at=now - timedelta(minutes=1),
                expires_at=now + timedelta(minutes=5), request_fingerprint=request.request_fingerprint,
            )

    def request_factory(url, **fields):
        request = SimpleNamespace(url=url, **fields)
        request.js_object = request
        return request

    async def fail_if_called(*args, **kwargs):
        raise AssertionError("MCP range readers do not invoke model selection")

    callback = ChatCallback()
    binding = build_chat_pc_query_tool_binding(service=callback, request_factory=request_factory, secret=secret)

    def driver_factory(model_id, model_policy, task_type, optimize_for, **kwargs):
        return build_live_pc_query_driver(
            b14_client=SimpleNamespace(execute=fail_if_called), model_id=model_id,
            model_policy=model_policy, task_type=task_type, optimize_for=optimize_for,
            service=callback, request_factory=request_factory, secret=secret, **kwargs,
        )

    async def poll_without_delay(_seconds, *args, **kwargs):
        await sleep(0)

    payload = json.loads(sys.stdin.buffer.readline())
    service = AdmissionBoundOrchestrationEngineService(
        runtime_factory=lambda _: SimpleNamespace(run=fail_if_called), b14_service_bound=True,
        admission_adapter=TestAdmission(), tool_binding_resolver=lambda _: binding,
        pc_query_step_driver_factory=driver_factory,
    )
    sleep = asyncio.sleep
    with redirect_stdout(sys.stderr), patch.object(asyncio, "sleep", poll_without_delay):
        outcome = asyncio.run(service.orchestrate_payload(payload))
    send({"status": outcome.status_code, "body": outcome.body})


if __name__ == "__main__":
    main()
