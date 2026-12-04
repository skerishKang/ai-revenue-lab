"""#9400: a staged command writes one stage line before its pieces go out: the piece count, the command's
UTF-8 length and the dispatch id. The line never carries the command text, the path or the content."""
import base64
import re

from kagent import local_agent_meshcentral_staged_command as staged
from kagent.local_agent_meshcentral_command_port import MeshCentralCommandOutcome

NODE = "wYx8HR9Ou4C96Ys63dY8lYktUiTPf7PwRM8lclcOvW3V4KTM1Auk@Dd2cdXxSOwp"
DISPATCH = "dsp_" + "9" * 32
MARK = "STAGE-BODY-MARK-261204"


class _Rounds:
    """Answers each piece with its own confirmation, and the loader with a plain ok."""

    def __init__(self):
        self.calls = []

    def run_command(self, *, command, **_options):
        self.calls.append(command)
        if "AppendAllText" in command:
            offset = int(re.search(r"-ne (\d+)\)", command).group(1))
            piece = re.search(r"AppendAllText\(\$p,'([^']*)'", command).group(1)
            return MeshCentralCommandOutcome("exited", 0, (staged.STAGE_OK + str(offset + len(piece)) + "\n").encode())
        return MeshCentralCommandOutcome("exited", 0, b"ok\n")


def _args():
    names = ("node_ref", "timeout_seconds", "cancel_probe", "keep_dispatch_ids", "line_guard",
             "phase_observer", "dispatch_id", "session_lane", "line_probe", "deliver_as_file",
             "console_chunk_chars", "dispatch_expires_at", "silent_cap_seconds", "reap_idle_on_timeout")
    values = {"node_ref": NODE, "timeout_seconds": 30, "keep_dispatch_ids": (), "dispatch_id": DISPATCH,
              "deliver_as_file": False, "reap_idle_on_timeout": True}
    return {name: values.get(name) for name in names}


def _command(size):
    text = ("가나다라 " + MARK + " 한글 본문 ") * (size // 40 + 1)
    body = text.encode("utf-8")[:size].decode("utf-8", "ignore")
    payload = base64.b64encode(body.encode("utf-8")).decode("ascii")
    return "# " + MARK + "\n$payload = [Convert]::FromBase64String('" + payload + "'); 'done'"


def test_one_stage_line_names_the_pieces_the_bytes_and_the_dispatch(capsys):
    command = _command(2_000_000)
    rounds = _Rounds()
    staged.run_staged(rounds, command, _args())
    err = capsys.readouterr().err
    stage_lines = [line for line in err.splitlines() if line.startswith(staged.STAGE_JOURNAL_MARKER)]
    assert len(stage_lines) == 1
    fields = dict(part.split("=", 1) for part in stage_lines[0].split()[1:])
    assert int(fields["pieces"]) == len(staged.pieces(command)[0])
    assert int(fields["command_bytes"]) == len(command.encode("utf-8"))
    assert fields["dispatch_id"] == DISPATCH
    # The rounds really went out: pieces, then the loader.
    assert len(rounds.calls) == int(fields["pieces"]) + 1
    assert MARK not in err and "가나다" not in err


def test_the_line_shows_no_dispatch_when_there_is_none(capsys):
    args = _args()
    args["dispatch_id"] = None
    staged.run_staged(_Rounds(), _command(200_000), args)
    line = [l for l in capsys.readouterr().err.splitlines() if l.startswith(staged.STAGE_JOURNAL_MARKER)][0]
    assert line.endswith("dispatch_id=-")
