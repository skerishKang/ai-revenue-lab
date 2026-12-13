"""lovetree_assistant find/tidy regression guard.

Production failure (2026-12-13): with the find provider enabled, the lazy
``padiem_ai_core.web_runtime`` import inside ``lovetree_web_search`` raised
ModuleNotFoundError on the B14 host because deploy staging never shipped
``web_runtime`` (or its ``contracts`` dependency). ``_service`` builds the
search callable for every mode, so all modes returned 500. The import
failure must disable only the find lane, and B14 staging must ship the
web_runtime closure so the provider builds when configured.

tree_tidy in production only ever returned ``unavailable``; every failure
path collapsed to the same body with no mode/reason record. The stated
request shape must answer ok/partial, and each unavailable path must leave
a content-free mode+reason log line.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.pilot.lovetree_assistant import (
    InMemoryLovetreeLedger,
    LovetreeAssistantModel,
    LovetreeAssistantService,
    LovetreeModelUnavailable,
)
from app.pilot.lovetree_assistant_runtime import (
    LOVETREE_WEB_PROVIDER_ENV,
    lovetree_web_search,
)

APP_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = APP_DIR.parents[1]
CORE_SOURCE = REPO_ROOT / "packages" / "padiem-ai-core" / "padiem_ai_core"
USER_HASH = "c" * 64

GOOD_CAPTURE = {
    "text": "영상의 분위기를 살려 제목을 짧게 다듬었어요. 원하는 칸만 검토하고 적용해 주세요.",
    "proposals": {"title": "봄날의 작은 공연", "tags": ["노래", "봄"], "tree_id": "tree-known"},
}


class FakeComplete:
    def __init__(self, result):
        self.result = result
        self.last_rank = 1
        self.last_attempts = []

    async def __call__(self, *, system, user):
        if isinstance(self.result, Exception):
            raise self.result
        if isinstance(self.result, str):
            return self.result
        return json.dumps(self.result, ensure_ascii=False)


def make_service(result, *, find_search=None):
    fake = FakeComplete(result)
    model = LovetreeAssistantModel(
        fake, rank_source=fake, json_complete=fake, json_rank_source=fake,
        find_search=find_search,
    )
    return LovetreeAssistantService(model, InMemoryLovetreeLedger())


def capture_request():
    return {
        "mode": "capture",
        "capture": {
            "video": {
                "url": "https://video.invalid/watch?v=public",
                "id": "video-public-001",
                "title": "공개 영상 제목",
                "channel": "공개 채널",
                "start_seconds": 12,
                "end_seconds": 48,
            },
            "draft": {
                "title": "지금 제목", "tags": ["기존 태그"],
                "memo": "메모", "tree_id": "tree-known",
            },
            "trees": [
                {"id": "tree-known", "name": "우리 나무",
                 "tags": ["노래", "봄"], "moment_count": 4},
            ],
        },
        "messages": [{"role": "user", "content": "대화 본문"}],
        "user_hash": USER_HASH,
    }


def tidy_request(moment_count=40, vocab_count=30):
    return {
        "mode": "tree_tidy",
        "tidy": {
            "tree": {"id": "tree-known", "name": "우리 나무"},
            "moments": [
                {"id": f"moment-{index}", "title": f"순간 {index}",
                 "note": f"메모 {index}", "tags": []}
                for index in range(1, moment_count + 1)
            ],
            "vocab": [f"어휘{index}" for index in range(vocab_count)],
            "limits": {"max_tags_per_moment": 3, "tag_max_chars": 24},
        },
        "user_hash": USER_HASH,
    }


def run(service, body):
    return asyncio.run(service.assist(body))


@pytest.fixture
def provider_enabled(monkeypatch):
    monkeypatch.setenv(LOVETREE_WEB_PROVIDER_ENV, "mock")


@pytest.fixture
def web_runtime_missing(monkeypatch):
    monkeypatch.setitem(sys.modules, "padiem_ai_core.web_runtime", None)


def test_missing_web_runtime_returns_none_with_reason_log(
        provider_enabled, web_runtime_missing, caplog):
    with caplog.at_level(logging.WARNING):
        assert lovetree_web_search() is None
    assert "reason=web_runtime_import_failed" in caplog.text


def test_service_construction_survives_missing_web_runtime(
        provider_enabled, web_runtime_missing):
    from app.pilot.lovetree_assistant_routes import _service

    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace()))
    service = _service(request)
    assert service.model.find_search is None


def test_capture_works_and_find_unavailable_when_web_runtime_missing(
        provider_enabled, web_runtime_missing):
    search = lovetree_web_search()
    service = make_service(GOOD_CAPTURE, find_search=search)
    captured = run(service, capture_request())
    assert captured["status"] == "ok"
    found = run(service, {
        "mode": "find",
        "find": {"query": "봄날 직캠", "locale": "ko"},
        "user_hash": USER_HASH,
    })
    assert found == {"ok": False, "error": "find_unavailable"}


def test_tree_tidy_stated_shape_answers_ok():
    service = make_service({
        "tag_proposals": [
            {"moment_id": "moment-1", "tags": ["봄", "노래"]},
        ],
    })
    answer = run(service, tidy_request())
    assert answer == {
        "status": "ok",
        "tag_proposals": [{"moment_id": "moment-1", "tags": ["봄", "노래"]}],
    }


def test_tree_tidy_unknown_moment_is_partial():
    service = make_service({
        "tag_proposals": [
            {"moment_id": "moment-unknown", "tags": ["봄"]},
            {"moment_id": "moment-2", "tags": ["공연"]},
        ],
    })
    answer = run(service, tidy_request())
    assert answer == {
        "status": "partial",
        "tag_proposals": [{"moment_id": "moment-2", "tags": ["공연"]}],
    }


@pytest.mark.parametrize(
    "result,reason",
    [
        ("설명뿐인 답이라 객체가 없다", "no_json_object"),
        ("{ not json }", "bad_json"),
        ({"unexpected": []}, "bad_shape"),
        (LovetreeModelUnavailable(), "model_unavailable"),
    ],
)
def test_tree_tidy_unavailable_leaves_mode_and_reason(result, reason, caplog):
    service = make_service(result)
    with caplog.at_level(logging.WARNING):
        answer = run(service, tidy_request())
    assert answer == {"status": "unavailable", "tag_proposals": []}
    assert f"mode=tree_tidy" in caplog.text
    assert f"reason={reason}" in caplog.text


def deploy_module_lists():
    deploy = (APP_DIR / "deploy.sh").read_text(encoding="utf-8")
    loops = [m.group(1).split()
             for m in re.finditer(r"for module in ([^;]+); do", deploy)]
    preflight = (
        REPO_ROOT / ".github" / "workflows"
        / "b14-worker-json-bundle-preflight.yml"
    ).read_text(encoding="utf-8")
    preflight_loops = [
        m.group(1).split()
        for m in re.finditer(r"for module in ([^;]+); do", preflight)
    ]
    return loops, preflight_loops


def test_deploy_staging_ships_web_runtime_closure():
    loops, preflight_loops = deploy_module_lists()
    assert len(loops) == 2 and loops[0] == loops[1]
    assert "web_runtime.py" in loops[0]
    assert "contracts.py" in loops[0]
    assert preflight_loops and "web_runtime.py" in preflight_loops[0]
    assert "contracts.py" in preflight_loops[0]


def test_staged_only_package_imports_web_runtime_and_builds_provider(tmp_path):
    loops, _ = deploy_module_lists()
    staged_root = tmp_path / "staged"
    package = staged_root / "padiem_ai_core"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text(
        '"""Deployment-staged package shell."""\n', encoding="utf-8")
    for name in loops[0]:
        source = CORE_SOURCE / name
        assert source.is_file(), name
        (package / name).write_bytes(source.read_bytes())
    script = (
        "import padiem_ai_core.web_runtime as web_runtime\n"
        "from pathlib import Path\n"
        "assert Path(web_runtime.__file__).resolve().is_relative_to(Path.cwd()), "
        "web_runtime.__file__\n"
        "provider = web_runtime.create_web_provider(web_runtime.WebRuntimeConfig(\n"
        "    provider='mock'))\n"
        "print(type(provider).__name__)\n"
    )
    env = {**os.environ, "PYTHONPATH": str(staged_root),
           "PYTHONDONTWRITEBYTECODE": "1"}
    completed = subprocess.run(
        [sys.executable, "-c", script], cwd=str(staged_root), env=env,
        capture_output=True, text=True, timeout=30, check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "MockWebProvider"
