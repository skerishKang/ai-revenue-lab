"""The byte stream leaves the executor intact except for framed CLI XML."""

import base64
import json

from kagent.local_agent_shell_streams import render_powershell_stderr
from kagent.local_agent_user_helper_outcome import parse_user_helper_outcome


_XML_ROOT = b'<Objs Version="1.1.0.1" xmlns="http://schemas.microsoft.com/powershell/2004/04">'


def test_mixed_native_bytes_and_real_clixml_messages():
    native = "rg: \ucc3e\uc744 \uc218 \uc5c6\uc74c\r\n".encode("cp949")
    document = _XML_ROOT + b'<S S="Error">PowerShell &amp; _xD83D__xDE42__x000D__x000A_</S></Objs>'
    mixed = b"native before\n#< CLIXML\r\n" + native + document + b"native after\xff\r\n"
    assert render_powershell_stderr(mixed) == (
        b"native before\n" + native + "PowerShell & \U0001f642\r\n".encode("utf-8") + b"native after\xff\r\n"
    )


def test_unframed_or_malformed_xml_is_untouched():
    for raw in (b'<Objs><S>literal</S></Objs>', b'#< CLIXML\n' + _XML_ROOT + b'<S>malformed</Objs>',
                b'#< CLIXML\r\n<Objs xmlns="https://example.test"><S>not PowerShell</S></Objs>',
                b'git: fatal error & details\r\n'):
        assert render_powershell_stderr(raw) == raw


def test_user_outcome_retains_both_binary_streams_and_nonzero_exit():
    stdout, stderr = b"output\r\n", b"native error\xff\n"
    reply = json.dumps({
        "status": "ok", "exit_code": 128,
        "stdout_b64": base64.b64encode(stdout).decode("ascii"),
        "stderr_b64": base64.b64encode(stderr).decode("ascii"),
    }).encode("ascii")
    outcome = parse_user_helper_outcome(reply)
    assert outcome.termination == "exited" and outcome.exit_code == 128
    assert outcome.body == stdout + stderr
