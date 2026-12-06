"""Service-only ingress contract; site links and key names are server-owned."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re

from .bounded_request_body import read_bounded_request_body

#: 러브트리 운영센터 주소 — 러브트리 정식 주소로 옮길 때(#169) 이 한 줄만 고친다.
#: 일일 요약의 종류별 바로가기(#8130)도 이 값에서 만든다.
LOVETREE_ADMIN = "https://lovetree-4-0.pages.dev/admin.html"
SITE_LINKS = {
    "lovetree": LOVETREE_ADMIN,
    # #8140: the local PC agent posts here over loopback. The ops-center link
    # is server-owned, never taken from the request.
    # PC is managed from Chat/Claw, so its alert must open Chat's admin PC page.
    # #9494 split the admin hub into pages and the PC page is the #pc hash;
    # the lovetree admin page has no PC view.
    "pc": "https://chat.padiem.net/admin#pc",
    # #9378: the COM2 host reports its own server health. The inbox is Chat's
    # admin ops view; the link is server-owned like the others.
    "chat": "https://chat.padiem.net/admin#ops-inbox",
}
SERVER_HEALTH_KINDS = frozenset({"server_health_down", "server_health_recovered"})
EVENT_KINDS = ("feedback_new", "feedback_append", "ai_round_score", "agent_stall",
               "pc_maintenance", "report_new", "server_health_down",
               "server_health_recovered")
KEY_HEADER = "X-Padiem-Ops-Notify-Key"
FIELDS = {"site", "kind", "audience", "title", "source_id"}
SOURCE_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate field")
        result[key] = value
    return result


async def read_event(request):
    """Bound the stream and refuse duplicate JSON keys."""
    raw = await read_bounded_request_body(request, max_bytes=4096)
    data = json.loads(raw, object_pairs_hook=_unique_object)
    if not isinstance(data, dict) or type(data.get("site")) is not str:
        raise ValueError("invalid event")
    return data


def authorized(site, presented):
    if site not in SITE_LINKS or not presented:
        return False
    expected = os.environ.get("PADIEM_OPS_NOTIFY_KEY_" + site.upper())
    if not expected:
        return False
    # Compare fixed-length digests, including for non-ASCII header input.
    return hmac.compare_digest(
        hashlib.sha256(presented.encode("utf-8")).digest(),
        hashlib.sha256(expected.encode("utf-8")).digest(),
    )


def title_fits(title):
    """접수 계약이 허용하는 제목인가 — 제목 상한을 판단하는 유일한 곳이다.

    알림 문구 쪽(`pc_helper_maintenance_host`)도 이 판단을 그대로 가져다 쓴다.
    숫자를 복사해 두지 않는다.
    """
    return 0 < len(title) <= 80


def clip_title(title):
    """계약 상한에 맞는 가장 긴 앞부분 — 새 숫자 없이 `title_fits`만 쓴다."""
    title = "" if title is None else str(title)
    while title and not title_fits(title):
        title = title.removesuffix(title[-1])  # 마지막 글자를 하나씩 덜어 낸다
    return title


def valid_event(data):
    if set(data) != FIELDS or any(type(value) is not str for value in data.values()):
        return False
    title = data["title"]
    return (
        data["site"] in SITE_LINKS
        and data["kind"] in EVENT_KINDS
        and (data["kind"] != "pc_maintenance" or data["site"] == "pc")
        # #9378: a server health notice is only about the two COM2 servers,
        # and the chat site carries nothing else.
        and (data["kind"] not in SERVER_HEALTH_KINDS
             or data["site"] in ("chat", "lovetree"))
        and (data["site"] != "chat" or data["kind"] in SERVER_HEALTH_KINDS)
        and data["audience"] in ("real", "ai")
        and title_fits(title)
        and bool(title.strip())
        and all(ch.isprintable() for ch in title)
        and SOURCE_ID.fullmatch(data["source_id"]) is not None
    )


def event_target(site, kind, source_id):
    identity = json.dumps([site, kind, source_id], separators=(",", ":"))
    return "notify_" + hashlib.sha256(identity.encode("utf-8")).hexdigest()
