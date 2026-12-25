"""Command journal phase names — one source, byte-identical output.

The command journal line ``oracle-mesh-command phase=<name> ts=...`` is an
operational contract: ``scripts/ops/pc_read_measure.py`` matches it with
``oracle-mesh-(?:read|command) phase=(\\S+) ts=(\\S+) elapsed_ms=(\\d+)`` and
pins the stages on ``claimed`` and ``submit``, and operators grep these exact
names on the hosts. Before this module the names were string literals
scattered across the executor and the command port (recorded in
``docs/operations/PC_COMMAND_LIFECYCLE_20261109.md`` §5 PR-1), so a typo in
one call site would silently break the stage breakdown.

This module holds the names and nothing else. Every constant's value is the
literal that was already in the journal before the constants existed; the
contract test pins that equality so a rename here is a visible decision, not
a drift.
"""
from __future__ import annotations

#: The marker a command journal line starts with.
COMMAND_JOURNAL_MARKER = "oracle-mesh-command"

CLAIMED = "claimed"
START = "start"
SPAWN = "spawn"
REPLY = "reply"
RESULT = "result"
REFUSED = "refused"
ERROR = "error"
PERSISTED = "persisted"
SUBMIT = "submit"
SUBMIT_OK = "submit_ok"
SUBMIT_REFUSED = "submit_refused"
TIMEOUT = "timeout"
CANCEL = "cancel"
CANCEL_KILL_PREFIX = "cancel_kill_"
CANCEL_KILL = "cancel_kill"
CANCEL_KILL_UNVERIFIED = "cancel_kill_unverified"
CANCEL_KILL_REFUSED = "cancel_kill_refused"
SILENT_TIMEOUT = "silent_timeout"
HELPER_HEARTBEAT = "helper_heartbeat"
IDLE_REAP = "idle_reap"
IDLE_REAP_REFUSED = "idle_reap_refused"
IDLE_REAP_CLEARED = "idle_reap_cleared"
LINE_STALLED = "line_stalled"
LINE_RETRY = "line_retry"
LINE_GATE_CLOSED = "line_gate_closed"
LINE_GATE_BUSY = "line_gate_busy"
LINE_PROBE = "line_probe"
LINE_PROBE_REFUSED = "line_probe_refused"
LINE_PROBE_UNOBSERVED = "line_probe_unobserved"
LINE_CLEARED = "line_cleared"
LINE_RUNNING = "line_running"
SESSION_LANE = "session_lane"
SESSION_FALLBACK = "session_fallback"
SESSION_OPEN_REFUSED = "session_open_refused"
SESSION_OPEN_TIMEOUT = "session_open_timeout"
#: #52: a read-only command whose console said nothing goes once more under a new id.
SILENT_RETRY = "silent_retry"
#: Between ``spawn`` and ``reply``, as the client saw them (local_agent_mesh_client_marks):
#: its process runs, the server accepted the login, the command left, the PC's first words came,
#: PowerShell is up on the PC, the command is over there, the answer is here, the process ended.
CLIENT_UP = "client_up"
MESH_LOGIN = "mesh_login"
COMMAND_SENT = "command_sent"
PC_FIRST = "pc_first"
PC_SHELL_UP = "pc_shell_up"
PC_DONE = "pc_done"
PC_ANSWER = "pc_answer"
CLIENT_EXIT = "client_exit"

#: Every phase name the command journal may print, in one tuple so a test can
#: pin the whole vocabulary at once. ``CANCEL_KILL`` phases are composed:
#: the stop attempt appends the stop verdict to ``CANCEL_KILL_PREFIX``.
ALL_PHASES = (
    CLAIMED, START, SPAWN, REPLY, RESULT, REFUSED, ERROR, PERSISTED, SUBMIT, SUBMIT_OK, SUBMIT_REFUSED,
    TIMEOUT, CANCEL, SILENT_TIMEOUT, HELPER_HEARTBEAT, IDLE_REAP, IDLE_REAP_REFUSED,
    IDLE_REAP_CLEARED, LINE_STALLED, LINE_RETRY, LINE_GATE_CLOSED,
    LINE_GATE_BUSY, LINE_PROBE, LINE_PROBE_REFUSED, LINE_PROBE_UNOBSERVED,
    LINE_CLEARED, LINE_RUNNING, SESSION_LANE, SESSION_FALLBACK,
    SESSION_OPEN_REFUSED, SESSION_OPEN_TIMEOUT, CANCEL_KILL,
    CANCEL_KILL_UNVERIFIED, CANCEL_KILL_REFUSED, SILENT_RETRY, CLIENT_UP, MESH_LOGIN,
    COMMAND_SENT, PC_FIRST, PC_SHELL_UP, PC_DONE, PC_ANSWER, CLIENT_EXIT,
)
