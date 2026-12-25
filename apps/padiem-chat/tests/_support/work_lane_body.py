"""작업 길 시작 주소의 문을 열고 뒤에 남겨 둔 몸통을 부르는 시험 도구.

운영에서는 ``/api/orchestration``이 모든 질문을 채팅 길로 넘긴다. 몸통은 되돌릴 수 있게 남겨
두었으므로, HTTP로 몸통을 시험하던 파일은 이 도구로 문이 서기 전과 같은 주소를 쓴다.
"""
from __future__ import annotations

import pytest

from app import orchestration_routes


@pytest.fixture
def work_lane_body(monkeypatch):
    """앱을 만들기 전에 쓴다. 주소는 앱을 만들 때 붙는다."""
    monkeypatch.setattr(orchestration_routes, "hand_over_every_start", orchestration_routes.api_orchestration)


__all__ = ["work_lane_body"]
