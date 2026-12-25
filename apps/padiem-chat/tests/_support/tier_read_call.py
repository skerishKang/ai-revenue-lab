"""등급 읽기 API를 회원 한 명이 있는 가짜 저장소로 부른다."""
from __future__ import annotations

import json
from types import SimpleNamespace

from starlette.requests import Request

from app.member_tier_read_routes import KEY_HEADER, member_tier_read

ACCOUNT_ID = "sub_tierreadtwoservices0001"


async def call_tier_read(key: str):
    async def user_for(*, product_id, canonical_subject_id):
        assert (product_id, canonical_subject_id) == ("b62", ACCOUNT_ID)
        return "usr_" + "a" * 32

    async def access(_user_id):
        return {"status": "approved", "tier": "MAX"}

    async def receive():
        return {"type": "http.request", "body": json.dumps({"account_id": ACCOUNT_ID}).encode(), "more_body": False}

    state = SimpleNamespace(
        control_plane_identity_authority=SimpleNamespace(resolve_product_user_for_subject=user_for),
        b66_member_admin_store=SimpleNamespace(access_for_user=access))
    response = await member_tier_read(Request({
        "type": "http", "method": "POST", "path": "/api/ops/member-tier", "query_string": b"",
        "headers": [(b"content-type", b"application/json"), (KEY_HEADER.lower().encode(), key.encode())],
        "app": SimpleNamespace(state=state)}, receive))
    return response.status_code, json.loads(response.body)
