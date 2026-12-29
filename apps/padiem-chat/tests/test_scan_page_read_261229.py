"""Cross-app reproduction: the scan-page request and the real B14 gateway checks.

The sending request is built by the real Chat scan reader. The receiving
gateway app runs its real multimodal contract and body validation in its own
interpreter (both apps own a package named ``app``); only the provider call is
a fake. Every model and grade identity here is synthetic.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from app.b14_service_proof import service_proof_headers
from app.document_convert_scan import CHAT_SCAN_READ_ENABLED_ENV, scan_page_reader
from app.pdfmd_scan_ocr import _is_scan_page_request

ROOT = Path(__file__).resolve().parents[3]
GRADES = ("free", "plus", "pro", "max", "admin")
PROOF_SECRET = "synthetic-scan-proof-" + "p" * 24
JPEG = b"\xff\xd8\xff" + b"synthetic-scan-image"

RECEIVER_SCRIPT = r'''
import json
import os
import sys

platform_root, core_root, control_root = sys.argv[1:4]
sys.path[:0] = [platform_root, core_root, control_root]
request = json.loads(sys.stdin.read())
os.environ["PADIEM_B14_SERVICE_PROOF_SECRET"] = request["proof_secret"]

from app.pilot import catalog as cat
from app.pilot import gateway as gw
from app.pilot import platform as plat
from app.pilot import router_core
from app.pilot import tier_fallback
from app.pilot.b14_runtime_config import runtime_config as rcfg
from app.pilot.catalog import CatalogModel
from app.pilot.multimodal_contract import install_gateway_multimodal_contract
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient


def catalog_model(model_id, capabilities):
    return CatalogModel(
        model_id=model_id,
        upstream_model=model_id,
        display_name=model_id,
        provider="Synthetic",
        provider_type="platform",
        input_price_usd_per_1m=0.0,
        output_price_usd_per_1m=0.0,
        capabilities=frozenset(capabilities),
        enabled=True,
        platform_provider_id="synthetic-scan-provider",
        credential_source="none",
    )


orders = {}
for case in request["cases"]:
    grade = case["grade"]
    orders[grade] = (case["image_model"],)
    cat.CATALOG_BY_ID[case["model"]] = catalog_model(case["model"], {"chat"})
    cat.CATALOG_BY_ID[case["image_model"]] = catalog_model(
        case["image_model"], {"chat", "image"}
    )

tier_fallback.tier_image_order = lambda grade: orders.get(grade, ())
tier_fallback.effective_tier_fallback = lambda: {
    case["grade"]: (case["model"],) for case in request["cases"]
}
tier_fallback.effective_tier_primaries = lambda: {
    case["grade"]: case["model"] for case in request["cases"]
}
router_core._credential_status_for = lambda cm: (
    True, "key_available", "platform_secret", cm.platform_provider_id
)
router_core._platform_secret_present = lambda cm: True
router_core.excluded_from_owner_customer_selection = lambda model_id: False
router_core.free_candidate_excluded_from_execution = lambda model_id: False
gw._write_ledger_record = lambda request_id, record: None
provider_calls = []


async def fake_provider(**kwargs):
    provider_calls.append(kwargs["model_id"])
    return {
        "id": "synthetic",
        "object": "chat.completion",
        "model": kwargs["model_id"],
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": "읽음"},
            "finish_reason": "stop",
        }],
        "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
        "_actual_response_model": kwargs["model_id"],
    }


plat.call_platform_chat_completions = fake_provider
rcfg.provider_mode = "live"
install_gateway_multimodal_contract(gw)
chat_path = "/api/pilot/v1/chat/completions"
application = Starlette(routes=[
    Route(chat_path, gw.pilot_chat_completions, methods=["POST"]),
])


def post(client, case):
    raw = case["body"].encode("utf-8")
    headers = {"Content-Type": "application/json", "Accept": "application/json",
               **case["headers"]}
    before = len(provider_calls)
    response = client.post(chat_path, content=raw, headers=headers)
    try:
        data = response.json()
    except Exception:
        data = {}
    error = data.get("error") if isinstance(data, dict) else None
    return {
        "grade": case["grade"],
        "status": response.status_code,
        "error_code": error.get("code") if isinstance(error, dict) else None,
        "error_message": error.get("message") if isinstance(error, dict) else None,
        "model": data.get("model") if isinstance(data, dict) else None,
        "provider_calls": len(provider_calls) - before,
    }


answers = []
with TestClient(application) as client:
    for case in request["cases"]:
        answers.append(post(client, case))
    bad = post(client, request["bad_case"])
print(json.dumps({"answers": answers, "bad": bad}, ensure_ascii=False))
'''


def _sender_case(grade: str) -> dict:
    model = f"synthetic-scan/{grade}-text"
    image_model = f"synthetic-scan/{grade}-image"
    reader = scan_page_reader(
        model=model,
        proof_secret=PROOF_SECRET,
        environ={CHAT_SCAN_READ_ENABLED_ENV: "true"},
        accepted_models=(image_model,),
        product_tier=grade,
    )
    payload = reader._payload(JPEG)
    assert _is_scan_page_request(payload)
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    return {
        "grade": grade,
        "model": model,
        "image_model": image_model,
        "body": raw,
        "headers": service_proof_headers(PROOF_SECRET, raw.encode("utf-8")),
    }


def _run_receiver() -> dict:
    cases = [_sender_case(grade) for grade in GRADES]
    bad_source = _sender_case("free")
    payload = json.loads(bad_source["body"])
    payload["unexpected"] = "bad"
    bad_raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    bad_case = {
        "grade": "free",
        "model": bad_source["model"],
        "image_model": bad_source["image_model"],
        "body": bad_raw,
        "headers": service_proof_headers(PROOF_SECRET, bad_raw.encode("utf-8")),
    }
    request = {
        "proof_secret": PROOF_SECRET,
        "cases": cases,
        "bad_case": bad_case,
    }
    submitted = subprocess.run(
        [
            sys.executable,
            "-c",
            RECEIVER_SCRIPT,
            str(ROOT / "apps" / "korean-ai-platform"),
            str(ROOT / "packages" / "padiem-ai-core"),
            str(ROOT / "packages" / "padiem-control-plane"),
        ],
        input=json.dumps(request, ensure_ascii=False),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert submitted.returncode == 0, submitted.stderr[-2000:]
    return json.loads(submitted.stdout.splitlines()[-1])


@pytest.fixture(scope="module")
def receiver_result() -> dict:
    return _run_receiver()


def test_every_grade_scan_request_passes_the_real_gateway_validator(receiver_result):
    by_grade = {answer["grade"]: answer for answer in receiver_result["answers"]}
    assert set(by_grade) == set(GRADES)
    for grade in GRADES:
        answer = by_grade[grade]
        assert (
            answer["status"], answer["error_code"], answer["error_message"]
        ) == (200, None, None), answer
        assert answer["provider_calls"] == 1, answer
        assert answer["model"] == f"synthetic-scan/{grade}-image"


def test_malformed_scan_request_still_returns_422(receiver_result):
    bad = receiver_result["bad"]
    assert (bad["status"], bad["error_code"]) == (422, "invalid_body")
    assert bad["provider_calls"] == 0
