"""#9124 desktop: one input, sent once, let go whatever happens. Nothing here reaches a real PC."""
from __future__ import annotations

import pytest

from desktop_stand_in import ONE, StandIn, click, keys, monitor, typed

from claw_connect.helper_desktop_input import act
from claw_connect.helper_desktop_layout import Layout

NO_SLEEP = {"sleep": lambda seconds: None}
LEFT_ABOVE = Layout((monitor(0, 0, 2560, 1440, 150, True), monitor(-1920, -200, 1920, 1080, 100)))


def _heard(win):
    """The text the receiving window would have read."""
    raw = b""
    for kind, what, up, *_ in win.sent:
        if not up and kind == "char":
            raw += what.to_bytes(2, "little")
        elif not up and (kind, what) == ("key", 13):
            raw += "\n".encode("utf-16-le")
    return raw.decode("utf-16-le")


# -- click ----------------------------------------------------------------------------------------------
@pytest.mark.parametrize("x, y, real", [(0, 0, (-1920, -200)), (1920, 200, (0, 0)), (4479, 1639, (2559, 1439))])
def test_a_click_lands_on_the_real_pixel_under_the_pictures(x, y, real):
    win = StandIn(LEFT_ABOVE)
    got = act(win, click(x, y, LEFT_ABOVE), **NO_SLEEP)
    assert (got.state, got.reason) == ("acted", None)
    assert win.pointer() == real
    assert win.pressed() == [("button", "left", False), ("button", "left", True)]


@pytest.mark.parametrize("op,button,repeats", [("double_click", "left", 2), ("right_click", "right", 1)])
def test_added_click_variants_keep_left_monitor_coordinate_mapping(op, button, repeats):
    from desktop_stand_in import desktop_action
    win = StandIn(LEFT_ABOVE)
    got = act(win, desktop_action(op, 0, 0, LEFT_ABOVE), **NO_SLEEP)
    assert (got.state, win.pointer()) == ("acted", (-1920, -200))
    assert win.pressed() == [("button", button, up) for _ in range(repeats) for up in (False, True)]


@pytest.mark.parametrize("op,button,repeats", [("double_click", "left", 2), ("right_click", "right", 1)])
def test_added_click_variants_use_same_negative_x_pixel_as_click(op, button, repeats):
    from desktop_stand_in import desktop_action
    layout = Layout((monitor(0, 0, 1920, 1080, 100, True), monitor(-1920, 0, 1920, 1080, 100)))
    screen = layout.monitor_token(layout.monitors[0])
    win = StandIn(layout)
    request = desktop_action(op, 10, 20, layout)
    request = type(request)(request.dispatch_id, {**request.op, "screen": screen})
    got = act(win, request, **NO_SLEEP)
    assert (got.state, win.pointer()) == ("acted", (-1910, 20))
    assert win.pressed() == [("button", button, up) for _ in range(repeats) for up in (False, True)]


def test_a_swapped_mouse_still_gives_the_main_button():
    win = StandIn()
    win.swapped = True
    assert act(win, click(5, 5), **NO_SLEEP).state == "acted"
    assert win.pressed() == [("button", "right", False), ("button", "right", True)]


@pytest.mark.parametrize("now", [
    Layout((monitor(0, 0, 1920, 1080, 125, True),)), Layout((monitor(0, 0, 2560, 1440, 100, True),)),
    Layout((*ONE.monitors, monitor(-1920, 0, 1920, 1080)))])
def test_changed_monitors_or_scale_refuse_the_click(now):
    win = StandIn(now)
    got = act(win, click(5, 5, ONE), **NO_SLEEP)
    assert (got.state, got.reason, win.sent) == ("not_executed", "layout_changed", [])


def test_monitors_that_change_while_the_pointer_moves_refuse_the_click():
    win = StandIn()
    win.layouts = [ONE, Layout((monitor(0, 0, 1920, 1080, 125, True),))]
    got = act(win, click(5, 5), **NO_SLEEP)
    assert (got.state, got.reason, win.pressed()) == ("not_executed", "layout_changed", [])


def test_a_point_no_monitor_shows_is_refused():
    win = StandIn(LEFT_ABOVE)
    got = act(win, click(1920, 0, LEFT_ABOVE), **NO_SLEEP)
    assert (got.state, got.reason, win.sent) == ("not_executed", "outside_screens", [])


def test_a_point_on_the_captured_second_monitor_uses_that_monitor_origin():
    layout = Layout((monitor(0, 0, 1920, 1080, 100, True), monitor(1920, 0, 1920, 1080, 150)))
    request = click(10, 20, layout)
    request = type(request)(request.dispatch_id, {
        **request.op, "screen": layout.monitor_token(layout.monitors[1])})
    win = StandIn(layout)
    got = act(win, request, **NO_SLEEP)
    assert got.state == "acted" and win.pointer() == (1930, 20)


def test_stale_or_outside_single_monitor_picture_refuses_without_press():
    layout = Layout((monitor(0, 0, 1920, 1080, 100, True), monitor(1920, 0, 1920, 1080, 150)))
    request = click(10, 20, layout)
    request = type(request)(request.dispatch_id, {
        **request.op, "screen": layout.monitor_token(layout.monitors[1])})
    changed = Layout((monitor(0, 0, 1920, 1080, 100, True), monitor(1920, 0, 1920, 1080, 125)))
    win = StandIn(changed)
    got = act(win, request, **NO_SLEEP)
    assert (got.state, got.reason, win.pressed()) == ("not_executed", "layout_changed", [])


def test_a_pointer_that_does_not_arrive_presses_nothing():
    win, waits = StandIn(), []
    win.at = (900, 900)
    got = act(win, click(5, 5), sleep=waits.append)
    assert (got.state, got.reason, win.pressed()) == ("not_executed", "pointer_elsewhere", [])
    assert len(waits) == 10


def test_a_window_with_higher_rights_that_opens_under_the_pointer_is_not_clicked():
    win = StandIn()
    win.higher = {202}
    win.before_send = lambda call: setattr(win, "window", 202)
    got = act(win, click(5, 5), **NO_SLEEP)
    assert (got.state, got.reason, win.pressed()) == ("not_executed", "higher_rights_window", [])


# -- what refuses every input ------------------------------------------------------------------------------
@pytest.mark.parametrize("request_", [click(5, 5), keys("ctrl+s"), typed("비밀")], ids=["click", "keys", "type"])
@pytest.mark.parametrize("change, reason", [
    ({"states": ["screen_locked"]}, "screen_locked"), ({"states": ["secure_desktop"]}, "secure_desktop"),
    ({"higher": {101}}, "higher_rights_window"), ({"window": None, "front": None}, "no_target_window"),
    ({"held": True}, "keys_held_by_user")])
def test_a_refused_input_sends_nothing(request_, change, reason):
    win = StandIn()
    vars(win).update(change)
    got = act(win, request_, **NO_SLEEP)
    assert (got.state, got.reason, win.sent) == ("not_executed", reason, [])


def test_a_stop_before_the_first_press_sends_nothing():
    win = StandIn()
    got = act(win, typed("가"), stopped=lambda: True, **NO_SLEEP)
    assert (got.state, got.reason, win.sent) == ("not_executed", "stopped", [])


# -- keys --------------------------------------------------------------------------------------------------
def test_a_combo_goes_down_in_order_and_up_in_reverse():
    win = StandIn()
    got = act(win, keys("ctrl+shift+left"), **NO_SLEEP)
    assert got.state == "acted" and win.calls == 1 and "left" not in got.note
    assert win.sent == [("key", 17, False, False), ("key", 16, False, False), ("key", 37, False, True),
                        ("key", 37, True, True), ("key", 16, True, False), ("key", 17, True, False)]


@pytest.mark.parametrize("taken", [1, 2, 3, 4, 5])
def test_a_combo_cut_anywhere_leaves_no_key_down(taken):
    win = StandIn()
    win.accept = {1: taken}
    got = act(win, keys("ctrl+shift+a"), **NO_SLEEP)
    assert (got.state, got.reason, win.still_down()) == ("unknown", "input_blocked", [])


def test_a_combo_windows_did_not_take_at_all_was_not_done():
    win = StandIn()
    win.accept = {1: 0}
    got = act(win, keys("ctrl+a"), **NO_SLEEP)
    assert (got.state, got.reason, win.sent) == ("not_executed", "input_blocked", [])


@pytest.mark.parametrize("taken, state", [(0, "not_executed"), (1, "not_executed"), (2, "unknown")])
def test_a_click_cut_short_lets_the_button_go(taken, state):
    win = StandIn()
    win.accept = {2: taken}
    got = act(win, click(5, 5), **NO_SLEEP)
    assert (got.state, got.reason, win.still_down()) == (state, "input_blocked", [])


def test_a_call_that_breaks_may_have_pressed_so_everything_is_let_go(caplog):
    win = StandIn()

    def fail(call):
        if call == 1:
            raise OSError("비밀 글")

    win.before_send = fail
    got = act(win, keys("ctrl+a"), **NO_SLEEP)
    assert (got.state, got.reason) == ("unknown", "input_failed")
    assert win.sent == [("key", 65, True, False), ("key", 17, True, False)]
    assert "비밀" not in caplog.text


def test_a_release_is_tried_again_and_a_key_that_stays_down_is_said():
    win = StandIn()
    win.accept = {1: 1, 2: 0, 3: 0}
    assert act(win, keys("ctrl+a"), **NO_SLEEP).reason == "input_blocked" and win.still_down() == []
    stuck = StandIn()
    stuck.accept = {1: 1, 2: 0, 3: 0, 4: 0}
    got = act(stuck, keys("ctrl+a"), **NO_SLEEP)
    assert (got.state, got.reason) == ("unknown", "release_failed")


# -- text --------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text", [
    "안녕하세요", "ㅎㅏㄴ 한글 é", "👍🏽 👩‍👩‍👧‍👦 🇰🇷", "첫 줄\n둘째 줄\n\n끝", "a\tb", "가나다🙂\n" * 60])
def test_a_text_arrives_as_it_is_and_no_clipboard_is_asked(text):
    win = StandIn()
    got = act(win, typed(text), **NO_SLEEP)
    assert got.state == "acted" and _heard(win) == text and win.still_down() == []
    assert "%d UTF-16 units" % (len(text.encode("utf-16-le")) // 2) in got.note


def test_an_emojis_two_halves_go_in_one_call():
    win = StandIn()
    act(win, typed("🙂"), **NO_SLEEP)
    assert win.calls == 1 and win.sent == [("char", unit, up) for unit in (0xD83D, 0xDE42) for up in (False, True)]


@pytest.mark.parametrize("change, reason", [
    ({"front": 303}, "focus_changed"), ({"front": None}, "focus_changed"), ({"held": True}, "keys_held_by_user")])
def test_a_text_stops_when_the_member_takes_over(change, reason):
    win = StandIn()
    win.before_send = lambda call: vars(win).update(change) if call == 2 else None
    got = act(win, typed("비밀글입니다"), **NO_SLEEP)
    assert (got.state, got.reason, _heard(win), win.still_down()) == ("unknown", reason, "비밀", [])
    assert "비밀" not in got.note and "2 complete inputs" in got.note


def test_a_stop_in_the_middle_of_a_text_is_not_a_clean_stop():
    win = StandIn()
    got = act(win, typed("가나다"), stopped=lambda: win.calls >= 1, **NO_SLEEP)
    assert (got.state, got.reason, _heard(win)) == ("unknown", "stopped", "가")


@pytest.mark.parametrize("taken", [1, 2, 3])
def test_an_emoji_cut_in_the_middle_leaves_nothing_down(taken):
    win = StandIn()
    win.accept = {2: taken}
    got = act(win, typed("가🙂나"), **NO_SLEEP)
    assert (got.state, got.reason, win.still_down()) == ("unknown", "input_blocked", [])
