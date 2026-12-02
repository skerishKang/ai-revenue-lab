"""Read a PC only for somebody who asked, whatever the probe switch says.

The queue lists a PC when a reader needs something from it: a person looked at its drives, or a
request needs its helper report (release, parser digest, whether the helper can take a command).
This starts the one executor loop that listens for those asks and answers each with the smallest
read that does it:

* a drive list is one short remote command (local_agent_mesh_drive_command);
* a helper report is one short remote command for the facts a file cannot show (the helper's pipe, its
  task, a signed-in user) and the small status files the helper writes (the private read port).

With nothing asked the loop sends a PC nothing: it makes one call to the queue every few seconds, and
the queue answers when somebody asks. It is the same loop whether MESH_QUEUE_PC_PROBE is on or off, so
the probe switch decides only whether the old rounds also run, never whether a reader gets an answer.

One line per read says what was read, never a PC name, id or path:

    oracle-mesh-executor evidence_read kind=helper pcs=1 commands=1 downloads=3 reports=1
"""
from __future__ import annotations

import threading
from typing import Any, Callable

from .local_agent_mesh_drive_reporter import MeshDriveReporter, TARGETS_WAIT_SECONDS


class EvidenceCounter:
    """What one asked-for read sent: file downloads and remote commands, counted without any name."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.downloads = 0
        self.commands = 0

    def record_download(self, count: int = 1) -> None:
        with self._lock:
            self.downloads += count

    def record_command(self, count: int = 1) -> None:
        with self._lock:
            self.commands += count

    def take(self) -> tuple[int, int]:
        with self._lock:
            taken = (self.commands, self.downloads)
            self.commands = self.downloads = 0
        return taken


def helper_reader(executor: Any, *, counter: EvidenceCounter | None = None,
                  print_line: Callable[[str], None] | None = None) -> Callable[[list[str]], int]:
    """The function that reads and reports the helper report of the PCs it is given."""
    from .local_agent_mesh_concurrency import console_line_busy
    from .local_agent_mesh_helper_command import MeshHelperCommandSource, run_helper_command
    from .local_agent_mesh_helper_ready import HelperStatusReadFallback

    counted = counter if counter is not None else EvidenceCounter()
    emit = print_line if print_line is not None else (lambda line: print(line, flush=True))
    commands = MeshHelperCommandSource(
        run=lambda node_ref: run_helper_command(executor, node_ref), busy=console_line_busy,
        on_command=counted.record_command)
    fallback = HelperStatusReadFallback(
        post=executor._post, read_port=executor._read_port,
        sysinfo_port=getattr(getattr(executor, "_command_port", None), "_sysinfo_port", None),
        stats=counted)

    def read(nodes: list[str]) -> int:
        reported = 0
        try:
            reported = fallback.observe(commands(nodes), nodes)
        finally:
            sent, downloads = counted.take()
            emit("oracle-mesh-executor evidence_read kind=helper pcs=%d commands=%d downloads=%d reports=%d"
                 % (len(nodes), sent, downloads, reported))
        return reported

    return read


def start_on_demand_evidence(executor: Any, probing: bool) -> Any:
    """Make ready the loop that answers asks for drive lists and helper reports.

    A reader's ask is answered whether the probe switch is on or off. With the switch off the
    loop is the on-demand drive reporter the entrypoint starts next (this only gives it the helper
    half and the listening wait, before it starts). With the switch on the old rounds own the
    executor's drive reporter, so this starts a second loop of its own, for the asks only.
    """
    if getattr(executor, "_queue_origin", None) is None:
        return None
    reporter = MeshDriveReporter(
        post=executor._post, source=executor.drive_command_source(),
        may_report=executor._claim_gate, on_demand=True,
        helper_read=helper_reader(executor), wait_seconds=TARGETS_WAIT_SECONDS)
    if probing:
        executor._evidence_reporter = reporter
        reporter.start()
    else:
        executor._drive_reporter = reporter  # start_drive_reporting starts this one
    return reporter


__all__ = ["EvidenceCounter", "helper_reader", "start_on_demand_evidence"]
