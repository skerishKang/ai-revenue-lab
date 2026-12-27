"""카드 안내가 모델에게 보여 주는 예시와, 저장된 지난 대화에 있는 예전 모양의 같은 카드."""
from __future__ import annotations

import json
from pathlib import Path

from padiem_ai_core.dispatch_preinstruction import MAIL_CARD_GUIDE

CARDS = ("mail", "table", "schedule", "progress", "choice", "input", "confirm")
_FULL = Path(__file__).resolve().parents[1] / "fixtures" / "a2ui_full_form_cards.json"


def guide_card(name: str) -> dict:
    """안내에 적힌 예시. 카드마다 하나뿐이다."""
    [found] = [card for line in MAIL_CARD_GUIDE.splitlines() if line.startswith('{"card"')
               if (card := json.loads(line))["card"] == name]
    return found


def full_card(name: str) -> dict:
    """예전 안내대로 모델이 단추와 배치까지 다 적던 모양."""
    return json.loads(_FULL.read_text(encoding="utf-8"))[name]
