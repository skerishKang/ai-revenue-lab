"""New desktop actions are exercised through the inert Windows stand-in only."""
from __future__ import annotations

from desktop_stand_in import StandIn, desktop_action
from claw_connect.helper_desktop_input import act


def test_scroll_uses_checked_coordinates():
    win = StandIn()
    got = act(win, desktop_action("scroll", 20, 30, direction="up", steps=2), sleep=lambda _: None)
    assert got.state == "acted" and ("wheel", 240, False) in win.sent
