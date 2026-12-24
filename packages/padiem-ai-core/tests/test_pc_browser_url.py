"""The one address rule of the PC browser: public pages and the member's own PC."""
import pytest

from padiem_ai_core.pc_browser_failure import (
    BROWSER_HELPER_OUTDATED, browser_failure_answer, refused_step_code,
)
from padiem_ai_core.pc_browser_result import PcBrowserResultError, browser_observation
from padiem_ai_core.pc_browser_url import (
    is_own_pc_url, normalize_pc_browser_landing, normalize_pc_browser_url,
)
from padiem_ai_core.web_runtime import normalize_public_url

OWN = "http://127.0.0.1:9082/docs"
PUBLIC = "https://example.com/"


@pytest.mark.parametrize("value,expected", [
    (OWN, OWN),
    ("http://localhost", "http://localhost/"),
    ("HTTPS://LocalHost:8443/a?b=c#frag", "https://localhost:8443/a?b=c"),
    ("http://127.255.0.9:1/", "http://127.255.0.9:1/"),
    ("http://[::1]:65535/x", "http://[::1]:65535/x"),
    ("http://[0:0:0:0:0:0:0:1]/", "http://[::1]/"),
])
def test_own_pc_addresses_open_and_the_public_rule_still_refuses_them(value, expected):
    assert normalize_pc_browser_url(value) == expected
    assert is_own_pc_url(value)
    with pytest.raises(ValueError):
        normalize_public_url(value)


@pytest.mark.parametrize("value", [
    # Other computers and the router.
    "http://192.168.0.1/", "http://10.0.0.8:3000/", "http://172.16.0.9/", "http://169.254.169.254/",
    "http://100.64.0.1/", "http://0.0.0.0:3000/", "http://[fe80::1]/", "http://[fd00::1]/", "http://[::]/",
    "http://printer.local/", "http://nas.lan/", "http://x.localhost/", "http://localhost.localdomain/",
    # Confusing spellings of an own-PC address.
    "http://127.1/", "http://127.0.1/", "http://2130706433/", "http://0x7f000001/", "http://0x7f.0.0.1/",
    "http://0177.0.0.1/", "http://017700000001/", "http://127.0.0.01/", "http://127.0.0.1./", "http://localhost./",
    "http://[::ffff:127.0.0.1]/", "http://[::ffff:7f00:1]/", "http://[::1%25eth0]/",
    "http://１２７．０．０．１/", "http://127。0。0。1/", "http://ｌｏｃａｌｈｏｓｔ/",
    # Credentials, a host a browser would read differently, and bad ports.
    "http://user:pass@localhost/", "http://user@127.0.0.1/", "http://@localhost/", "http://localhost@192.168.0.1/",
    "http://127.0.0.1\\@example.com/", "http://127.0.0.1\\x/", "http://example.com\\@127.0.0.1/",
    "http://localhost:0/", "http://localhost:65536/", "http://localhost:x/",
    # Not a web page.
    "file:///C:/x.html", "file://localhost/C:/x.html", "javascript:alert(1)", "data:text/html,x",
    "ftp://localhost/", "ws://localhost/", "localhost:3000", "//localhost/", "http://localhost/\n", "http://local\thost/",
    "", "http://", "http://localhost/" + "x" * 2050, None, 1,
])
def test_everything_else_is_refused(value):
    if value == "http://localhost/\n":
        assert normalize_pc_browser_url(value) == "http://localhost/"  # Outer blanks are trimmed, as before.
        return
    with pytest.raises(ValueError):
        normalize_pc_browser_url(value)
    assert not is_own_pc_url(value)


@pytest.mark.parametrize("value", [PUBLIC, "https://광주.kr/path?q=1#frag", "http://8.8.8.8:81/"])
def test_public_addresses_keep_the_public_rule(value):
    assert normalize_pc_browser_url(value) == normalize_public_url(value)
    assert not is_own_pc_url(value)


def test_only_a_page_on_this_pc_leads_into_this_pc():
    assert normalize_pc_browser_landing(OWN, came_from="http://localhost:3000/") == OWN
    assert normalize_pc_browser_landing(PUBLIC, came_from=OWN) == PUBLIC
    assert normalize_pc_browser_landing(PUBLIC, came_from=PUBLIC) == PUBLIC
    for came_from in (PUBLIC, None, "", "http://127.1/"):
        with pytest.raises(ValueError):
            normalize_pc_browser_landing(OWN, came_from=came_from)
    with pytest.raises(ValueError):
        normalize_pc_browser_landing("http://192.168.0.1/", came_from=OWN)


def _opened(url, start_url):
    return browser_observation("browser_open", dispatch_id="dsp_1", expected_action=None, start_url=start_url,
                               receipt={"ok": "true", "result": {"state": "opened", "url": url, "title": "t"}})


def test_a_result_inside_this_pc_needs_a_start_inside_this_pc():
    assert _opened(OWN, OWN)["url"] == OWN
    with pytest.raises(PcBrowserResultError):
        _opened(OWN, PUBLIC)
    with pytest.raises(PcBrowserResultError):
        _opened("http://192.168.0.1/", OWN)


def test_only_an_own_pc_start_names_an_outdated_connector():
    assert refused_step_code("browser_url_rejected", OWN) == BROWSER_HELPER_OUTDATED
    assert refused_step_code("browser_url_rejected", PUBLIC) == "browser_url_rejected"
    assert refused_step_code("browser_url_rejected", None) == "browser_url_rejected"
    assert refused_step_code("browser_landing_rejected", OWN) == "browser_landing_rejected"
    assert refused_step_code("browser_unavailable", OWN) == "browser_unavailable"
    assert "연결 프로그램을 업데이트" in browser_failure_answer(BROWSER_HELPER_OUTDATED)
