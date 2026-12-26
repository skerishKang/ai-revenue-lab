"""입력 하나를 제품과 같은 함수로 읽는다. 기다림이 없는 시험이 쓰는 짧은 이름이다."""
from __future__ import annotations

import asyncio

from app.attachments import parse_attachments_async
from app.request_contract import _validate_payload_async


def parse_attachments(raw):
    return asyncio.run(parse_attachments_async(raw))


def validate_payload(raw):
    return asyncio.run(_validate_payload_async(raw))


__all__ = ["parse_attachments", "validate_payload"]
