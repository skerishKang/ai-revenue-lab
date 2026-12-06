"""PC 자동 유지보수 알림 — 운영센터 링크와 한국어 제목.

지금 오던 알림은 "PC $D62t1: receipt_timeout"이었다. 이 시험은 두 가지를 고정한다.

1. PC는 Chat/Claw가 관리하므로 PC 알림의 운영센터 링크는 Chat 관리자 PC 페이지
   (#9494에서 주제별 페이지로 나뉜 뒤의 `#pc`)를 가리킨다. 러브트리 링크는 그대로다.
2. 제목은 PC 식별 끝 6자리와 사유 코드의 한국어 한 줄이다. MeshCentral 기기 id의
   알파벳($·@, #5172)이 제목에 새지 않고, 80자·출력 가능 글자 검사(valid_event)를
   지킨다. 이메일·PC 이름·경로는 넣지 않는다.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app import pc_helper_maintenance_host as host
from app.ops_alert_delivery import alert_message
from app.ops_notify_event import SITE_LINKS, clip_title, title_fits, valid_event

CHAT_ADMIN_PC = "https://chat.padiem.net/admin#pc"
LOVETREE_ADMIN = "https://lovetree-4-0.pages.dev/admin.html"
#: 실제 MeshCentral 기기 id 꼬리. 그대로 자르면 제목 첫 글자가 '$'가 된다.
DEVICE = "node//managed$D62t1"


def _event(title):
    return {"site": "pc", "kind": "pc_maintenance", "audience": "real",
            "title": title, "source_id": "notify_" + "a" * 64}


def test_pc_alerts_open_chat_admin_pc_page():
    assert SITE_LINKS["pc"] == CHAT_ADMIN_PC
    assert not SITE_LINKS["pc"].startswith(LOVETREE_ADMIN)


def test_the_lovetree_link_keeps_the_lovetree_admin_page():
    assert SITE_LINKS["lovetree"] == LOVETREE_ADMIN


def test_the_delivered_pc_alert_carries_the_chat_pc_link():
    entry = {
        "notify_site": "pc", "notify_audience": "real",
        "notify_kind": "pc_maintenance",
        "notify_title": host.maintenance_alert_title(DEVICE, "receipt_timeout"),
        "notify_source_id": "notify_" + "b" * 64,
    }
    text = alert_message(entry, base_url="https://chat.example.test")
    assert "운영센터: " + CHAT_ADMIN_PC in text
    assert LOVETREE_ADMIN not in text
    assert entry["notify_title"] in text


def test_the_pc_daily_summary_carries_the_chat_pc_link():
    entry = {
        "notify_site": "pc", "notify_audience": "summary",
        "notify_kind": None, "notify_day": "2026-12-05", "notify_count": 2,
        "notify_title": None, "notify_source_id": None,
    }
    text = alert_message(entry, base_url="https://chat.example.test")
    assert "운영센터: " + CHAT_ADMIN_PC in text
    assert LOVETREE_ADMIN not in text


@pytest.mark.parametrize(("reason", "phrase"), [
    ("receipt_timeout", "응답 없음(영수증 시간 초과)"),
    ("precontact_refused", "보내기 전 거절"),
    ("dispatch_unconfirmed", "전달 확인 안 됨"),
    ("dispatch_failed", "PC 실행 실패"),
    ("reservation_uncertain", "예약 상태 불확실"),
    ("digest_unverified", "파일 검증 실패"),
    ("status_missing", "상태 파일 없음"),
    ("receipt_unverified", "영수증 검증 실패"),
])
def test_each_reason_code_becomes_one_korean_line(reason, phrase):
    title = host.maintenance_alert_title(DEVICE, reason)
    assert title == "PC 끝자리 D62t1 · " + phrase
    assert reason not in title
    assert valid_event(_event(title))


def test_a_code_without_a_label_says_so_and_keeps_the_code():
    title = host.maintenance_alert_title(DEVICE, "brand_new_reason")
    assert title == "PC 끝자리 D62t1 · 알 수 없는 사유(brand_new_reason)"
    assert valid_event(_event(title))


def test_an_unknown_code_is_bounded_to_the_title_limit():
    title = host.maintenance_alert_title(DEVICE, "x" * 200)
    # 상한은 접수 계약 한 곳에만 있고, 긴 코드는 제목 전체가 그 안에서 잘린다.
    assert title.startswith("PC 끝자리 D62t1 · 알 수 없는 사유(")
    assert len(title) == 80 and len(title) == len(clip_title(title))
    assert valid_event(_event(title))


def test_the_contract_has_one_title_authority():
    # 숫자를 복사하지 않고 같은 판단을 쓴다 — 81자는 거절되고 80자는 통과한다.
    assert title_fits("가" * 80) and not title_fits("가" * 81)
    assert clip_title("가" * 81) == "가" * 80
    assert valid_event(_event(clip_title("가" * 81)))


@pytest.mark.parametrize("device", [
    "node//managed$D62t1", "node//pc@Ab12$", "node//$@$@$@", "node//a$B3d9Ef",
])
def test_no_mesh_identifier_symbol_reaches_the_title(device):
    title = host.maintenance_alert_title(device, "receipt_timeout")
    assert "$" not in title and "@" not in title
    assert "\n" not in title and title.isprintable()
    assert len(title) <= 80
    assert valid_event(_event(title))


def _state():
    audits, alerts = [], []

    class Audit:
        async def append(self, **kwargs):
            audits.append(kwargs)
            return True

    class Alerts:
        async def enqueue_event(self, event):
            alerts.append(event)
            return None

    return SimpleNamespace(ops_audit_store=Audit(), ops_alert_store=Alerts()), audits, alerts


def test_the_maintenance_notice_sends_the_korean_title_and_safe_tail():
    state, audits, alerts = _state()
    assert asyncio.run(host._notice(state, DEVICE, "claim-token", "receipt_timeout"))
    assert len(alerts) == 1
    event = alerts[0]
    assert event["title"] == "PC 끝자리 D62t1 · 응답 없음(영수증 시간 초과)"
    assert valid_event(event)
    assert audits[0]["target_id"] == "D62t1"
    assert DEVICE not in event["title"] and "node//" not in event["title"]
