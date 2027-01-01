"""#9124 desktop: where a picture's point is on the real screens, and when there is no picture."""
from __future__ import annotations

import ctypes
import io
import itertools
import sys

import pytest

from desktop_stand_in import ONE, StandIn, monitor

from claw_connect import helper_desktop_capture as captures
from claw_connect.helper_desktop_capture import capture
from claw_connect.helper_desktop_layout import Layout

SCALES = (100, 125, 150, 200)
windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")


def _arrangements():
    for first, second in itertools.product(SCALES, repeat=2):
        main = monitor(0, 0, 2560, 1440, first, True)
        yield Layout((main, monitor(2560, 200, 1920, 1080, second)))  # right, lower
        yield Layout((main, monitor(-1920, 0, 1920, 1080, second)))  # left
        yield Layout((main, monitor(300, -2160, 3840, 2160, second)))  # above
        yield Layout((main, monitor(-3840, -500, 3840, 2160, second), monitor(2560, -10, 1080, 1920, 150)))


@pytest.mark.parametrize("layout", list(_arrangements()))
def test_every_monitors_corners_come_back_to_the_same_real_pixel(layout):
    assert layout.width == max(m.right for m in layout.monitors) - layout.left
    for m in layout.monitors:
        for x, y in itertools.product((m.left, (m.left + m.right) // 2, m.right - 1),
                                      (m.top, (m.top + m.bottom) // 2, m.bottom - 1)):
            assert layout.to_screen(x - layout.left, y - layout.top) == (x, y)
            across, down = layout.to_pointer(x, y)
            assert 0 <= across <= 65535 and 0 <= down <= 65535
            # Windows turns the pair back by this division; the middle of the pixel survives it.
            assert (layout.left + (across * layout.width >> 16), layout.top + (down * layout.height >> 16)) == (x, y)


def test_negative_monitors_start_the_picture_and_gaps_belong_to_nobody():
    layout = Layout((monitor(0, 0, 1920, 1080, 100, True), monitor(-1280, -1024, 1280, 1024, 125)))
    assert (layout.left, layout.top, layout.width, layout.height) == (-1280, -1024, 3200, 2104)
    assert layout.to_screen(0, 0) == (-1280, -1024) and layout.to_screen(1280, 1024) == (0, 0)
    for point in ((1280, 0), (0, 1024), (3200, 1500), (1500, 2104), (65535, 65535)):
        assert layout.to_screen(*point) is None


def test_the_token_is_the_arrangement_and_nothing_else():
    main, side = monitor(0, 0, 1920, 1080, 100, True), monitor(1920, 0, 1920, 1080, 100)
    base = Layout((main, side))
    assert base.token == Layout((side, main)).token
    changed = [Layout((main,)), *(Layout((main, monitor(1920, 0, 1920, 1080, s))) for s in SCALES[1:]),
               Layout((main, monitor(1920, 1, 1920, 1080))), Layout((main, monitor(1920, 0, 1080, 1920))),
               Layout((monitor(0, 0, 1920, 1080), monitor(1920, 0, 1920, 1080, 100, True)))]
    assert len({layout.token for layout in (base, *changed)}) == len(changed) + 1


@pytest.mark.parametrize("monitors", [(), (monitor(0, 0, 0, 0),)])
def test_no_monitor_is_not_a_layout(monitors):
    with pytest.raises(OSError):
        Layout(monitors)


def test_a_picture_carries_its_size_and_its_layouts_token():
    layout = Layout((monitor(0, 0, 1920, 1080, 150, True), monitor(-1920, 0, 1920, 1080)))
    got = capture(StandIn(layout))
    assert (got.state, got.reason, got.width, got.height) == ("captured", None, 1920, 1080)
    assert got.screen == layout.monitor_token(next(m for m in layout.monitors if m.primary))
    assert got.image == b"\xff\xd8\xff" + bytes([85])
    assert got.note.startswith("captured 1920x1080 jpeg 4B sha256 ") and "xff" not in repr(got)


def test_capture_defaults_to_foreground_monitor_and_keeps_full_layout_token():
    layout = Layout((monitor(0, 0, 1920, 1080, 100, True),
                     monitor(-1600, -200, 1600, 900, 150)))
    win = StandIn(layout)
    win.foreground_monitor_index = 0
    got = capture(win)
    assert (got.state, got.width, got.height, got.screen) == (
        "captured", 1600, 900, layout.monitor_token(layout.monitors[0]))
    assert win.grabbed_layouts == [Layout((layout.monitors[0],))]


def test_capture_chooses_monitor_with_largest_foreground_overlap():
    layout = Layout((monitor(0, 0, 1920, 1080, 100, True), monitor(1920, 0, 1600, 900, 150)))
    win = StandIn(layout)
    win.foreground_rect = (1700, 100, 2500, 700)
    got = capture(win)
    assert (got.width, got.height) == (1600, 900)
    assert win.grabbed_layouts == [Layout((layout.monitors[1],))]


def test_left_monitor_capture_coordinates_keep_negative_origin_across_dpi():
    layout = Layout((monitor(0, 0, 1920, 1080, 100, True), monitor(-1600, -200, 1600, 900, 150)))
    win = StandIn(layout)
    win.foreground_monitor_index = 0
    got = capture(win)
    assert (got.width, got.height, got.screen) == (1600, 900, layout.monitor_token(layout.monitors[0]))
    assert layout.picture_to_screen(0, 0, got.screen) == (-1600, -200)
    assert layout.picture_to_screen(1600, 900, got.screen) is None
    # DPI is represented in the token, while geometry and mapping remain physical pixels.
    assert got.screen != Layout((monitor(0, 0, 1920, 1080, 100, True),
                                 monitor(-1600, -200, 1600, 900, 100))).monitor_token(
                                     monitor(-1600, -200, 1600, 900, 100))


def test_capture_mapping_binds_three_monitor_layout_and_rejects_duplicate_sized_display():
    layout = Layout((monitor(0, 0, 1920, 1080, 100, True),
                     monitor(1920, 0, 1920, 1080, 150),
                     monitor(-1280, -200, 1280, 1024, 125)))
    right = next(item for item in layout.monitors if item.left == 1920)
    screen = layout.monitor_token(right)
    assert layout.picture_to_screen(10, 20, screen) == (1930, 20)
    assert layout.picture_to_screen(1920, 20, screen) is None
    moved = Layout((monitor(0, 0, 1920, 1080, 100, True),
                    monitor(-1920, 0, 1920, 1080, 150),
                    monitor(1920, 0, 1920, 1080, 125)))
    assert moved.picture_to_screen(10, 20, screen) is None
    duplicate = Layout((monitor(0, 0, 1920, 1080, 100, True),
                        monitor(1920, 0, 1920, 1080, 100)))
    right = next(item for item in duplicate.monitors if item.left == 1920)
    assert duplicate.picture_to_screen(10, 20, duplicate.monitor_token(right)) == (1930, 20)
    assert duplicate.picture_to_screen(1920, 20, duplicate.monitor_token(right)) is None


def test_foreground_monitor_unavailable_does_not_grab():
    win = StandIn()
    win.foreground_available = False
    got = capture(win)
    assert got.state == "captured" and got.screen == ONE.monitor_token(ONE.monitors[0])
    assert win.grabbed_layouts == [ONE]


@pytest.mark.parametrize("reason", ["screen_locked", "secure_desktop", "session_not_active", "other_desktop"])
@pytest.mark.parametrize("when", ["before", "during"])
def test_a_locked_screen_or_an_administrator_prompt_gives_the_reason(reason, when):
    win = StandIn()
    win.states = [reason] if when == "before" else [None, reason]
    if when == "before":
        win.grab = lambda layout: pytest.fail("nothing may be copied")
    got = capture(win)
    assert (got.state, got.reason, got.image) == ("desktop_unavailable", reason, None)


@pytest.mark.parametrize("pixels, black", [
    (b"\0\0\0\0" * 9, True), (b"\0\0\0\xff" * 9, True), (b"\0\0\0\0" * 8 + b"\0\0\x01\0", False)])
def test_a_black_picture_is_not_a_success(pixels, black):
    win = StandIn()
    win.pixels = pixels
    got = capture(win)
    assert (got.reason, got.image is None) == (("screen_black", True) if black else (None, False))


def test_monitors_that_move_during_the_copy_give_no_picture():
    win = StandIn()
    win.layouts = [ONE, Layout((monitor(0, 0, 1920, 1080, 125, True),))]
    assert capture(win).reason == "layout_changed"


def test_a_large_picture_loses_quality_and_never_size(monkeypatch):
    monkeypatch.setattr(captures, "JPEG_BYTES_MAX", 100)
    win, asked = StandIn(), []

    def jpeg(pixels, width, height, quality):
        asked.append((width, height, quality))
        return b"\xff\xd8\xff" + b"x" * (200 if quality > 50 else 50)

    win.jpegs = jpeg
    got = capture(win)
    assert (got.state, got.width, got.height) == ("captured", 1920, 1080)
    assert asked == [(1920, 1080, quality) for quality in (85, 70, 50)]
    win.jpegs = lambda *_: b"\xff\xd8\xff" + b"x" * 200
    assert (capture(win).state, capture(win).image) == ("output_too_large", None)


@pytest.mark.parametrize("fault", [OSError(5, "창 제목"), MemoryError("창 제목")])
def test_a_failed_copy_says_so_without_its_text(fault, caplog):
    win = StandIn()

    def grab(layout):
        raise fault

    win.grab = grab
    got = capture(win)
    assert (got.state, got.reason) == ("desktop_unavailable", "capture_failed")
    assert "창 제목" not in caplog.text and type(fault).__name__ in caplog.text


# -- the thin layer: only what can be tried without a screen, an input or a window ---------------------
def test_the_stand_in_has_the_layers_own_methods():
    from claw_connect.helper_desktop_win32 import DesktopWindows

    layer = {name for name in vars(DesktopWindows) if not name.startswith("_")}
    assert layer <= {name for name in dir(StandIn) if not name.startswith("_")}


@windows
def test_the_jpeg_of_made_up_pixels_is_a_jpeg_of_that_size_and_colour():
    from claw_connect.helper_desktop_win32 import DesktopWindows

    width, height = 64, 32
    red_over_blue = b"\x00\x00\xff\x00" * (width * 16) + b"\xff\x00\x00\x00" * (width * 16)
    win = DesktopWindows()
    image = win.jpeg(red_over_blue, width, height, 85)
    assert image.startswith(b"\xff\xd8\xff") and image.endswith(b"\xff\xd9")
    place = image.index(b"\xff\xc0")
    assert (int.from_bytes(image[place + 5:place + 7], "big"), int.from_bytes(image[place + 7:place + 9], "big")) == (
        height, width)
    pillow = pytest.importorskip("PIL.Image")
    with pillow.open(io.BytesIO(image)) as shown:
        top, bottom = shown.convert("RGB").getpixel((30, 4)), shown.convert("RGB").getpixel((30, 27))
    assert top[0] > 200 > 60 > top[2] and bottom[2] > 200 > 60 > bottom[0]
    with pytest.raises(OSError):
        win.jpeg(red_over_blue[4:], width, height, 85)


@windows
def test_an_event_becomes_the_record_windows_reads():
    from claw_connect import helper_desktop_win32 as layer

    win = layer.DesktopWindows()
    assert ctypes.sizeof(layer._Input) == (40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28)
    move = win._record(("move", (32768, 7), False))
    assert (move.type, move.mi.dx, move.mi.dy, move.mi.dwFlags) == (0, 32768, 7, 0xC001)
    for (button, up), flag in {("left", False): 2, ("left", True): 4, ("right", False): 8, ("right", True): 16}.items():
        assert win._record(("button", button, up)).mi.dwFlags == flag
    char = win._record(("char", 0xD83D, True))
    assert (char.type, char.ki.wVk, char.ki.wScan, char.ki.dwFlags) == (1, 0, 0xD83D, 6)
    arrow = win._record(("key", 37, False, True))
    assert (arrow.ki.wVk, arrow.ki.dwFlags) == (37, 1) and arrow.ki.wScan
