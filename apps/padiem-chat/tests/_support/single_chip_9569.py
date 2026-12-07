"""#9569 칩 시험 공용 라우트 헬퍼.

회원·관리자 세션의 칩 메뉴를 같은 합성 응답으로 띄운다. 회원 세션은 실제
모델 이름·참조·입력 길이를 받지 않고, 관리자 세션만 원본을 받는다.
"""
from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ORIGIN = "https://chat.test"
STATIC = Path(__file__).resolve().parents[2] / "static"
MODELS_MEMBER = [
    {"ref": None, "basis": "fixture-basis-a", "label": None,
     "depth_default": "normal", "depth_choices": ["off", "normal", "deep"],
     "input_default": None, "input_max": None},
    {"ref": None, "basis": "fixture-basis-b", "label": None,
     "depth_default": "normal", "depth_choices": ["off", "normal", "deep"],
     "input_default": None, "input_max": None},
]
MODELS_ADMIN = [
    {"ref": "fixture-ref-a", "basis": "fixture-basis-a", "label": "시험 모델 하나",
     "depth_default": "normal", "depth_choices": ["off", "normal", "deep"],
     "input_default": 800, "input_max": 2400},
    {"ref": "fixture-ref-b", "basis": "fixture-basis-b", "label": "시험 모델 둘",
     "depth_default": "normal", "depth_choices": ["off", "normal", "deep"],
     "input_default": 800, "input_max": 2400},
]
REAL_MODEL_NAMES = ("시험 모델 하나", "시험 모델 둘", "fixture-ref-a", "fixture-ref-b")


def serve_asset(route, path):
    if urlsplit(route.request.url).netloc != urlsplit(ORIGIN).netloc:
        return route.abort()
    local = STATIC / path.lstrip("/")
    if local.is_file():
        return route.fulfill(path=local)
    return route.fulfill(status=404)


def make_route(admin: bool):
    def route_handler(route):
        url = urlsplit(route.request.url)
        path, query = url.path, parse_qs(url.query)
        if url.netloc != urlsplit(ORIGIN).netloc:
            return route.abort()
        if path == "/api/auth/status":
            return route.fulfill(json={"ok": True, "ready": True, "authenticated": True,
                "user": {"name": "검증 사용자"}, "member_grade": "max", "history_ready": True,
                "project_files_ready": False, "session_state": "signed_in"})
        if path == "/api/account/model-selection":
            return route.fulfill(json={"ok": True, "selection": {"tier": "max"}, "restorable_tier": "max"})
        if path == "/api/chat/conversation-options":
            tier = query["tier"][0]
            return route.fulfill(json={"tier": tier,
                "models": MODELS_ADMIN if admin else MODELS_MEMBER,
                "administrator": admin, "show_models": admin,
                "grade_label": "Max",
                "selection": {"tier": tier, "model": None, "basis": "fixture-basis-a",
                              "depth": None, "input_chars": None}})
        if path == "/api/b66/admin/me":
            return route.fulfill(json={"ok": True, "admin": admin,
                                       "state": "admin" if admin else "not_admin"})
        if path == "/api/orchestration/status":
            return route.fulfill(json={"orchestration_ready": False, "authenticated": True})
        if path == "/health":
            return route.fulfill(json={"ok": True, "history": True, "mode": "mock"})
        if path.startswith("/api/"):
            return route.fulfill(json={"ok": True, "conversations": [], "list": [], "items": [],
                                       "providers": [], "credentials": []})
        return serve_asset(route, "/index.html" if path == "/" else path)
    return route_handler
