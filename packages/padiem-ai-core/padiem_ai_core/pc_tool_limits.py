"""One table for the connector's own bounds, by caller grade.

The connector's product bounds live here instead of being copied into Chat, the
Engine and the PC agent. The rule (owner decision 2026-11-29) is the same as the
model lane: an administrator has no bound of ours, and the limits that remain
are the receiving side's (the MCP app, the provider, the PC transport). A
receiving side that refuses is reported as its own error, never softened here.

Rows:

* ``ADMIN_LIMITS`` — verified global model admin only: no read, image, download
  or search-time bound. The original bytes are delivered; nothing is downscaled
  or re-encoded, and a search is not cut by our page/session clocks.
* ``MEMBER_LIMITS`` — Free, Plus, Pro and Max keep today's numbers. An unknown
  or unreadable grade is this row, never the admin row.

Rate, token count and local output bounds are not part of this table.
"""
from __future__ import annotations

from dataclasses import dataclass, field

#: One read answer's bound for a member (20 MB). A larger file pages through
#: the range reader instead of one answer.
READ_MAX_BYTES_MEMBER = 20_000_000
#: One delivered image's wire bound for a member: 300 KB, long edge 2000 px.
IMAGE_BYTE_CAP_MEMBER = 300_000
IMAGE_LONG_EDGE_MEMBER = 2_000
#: The connector's own one-download envelope for a member read (6 MB). The
#: administrator lane has none: the transfer streams what it is given and a
#: real refusal (disk, memory, the receiving app) is reported as itself.
DOWNLOAD_MAX_BYTES_MEMBER = 6_000_000
#: One paged PC search's time budgets for a member. ``None`` in the admin row
#: means our clocks do not cut the search.
SEARCH_PAGE_SECONDS_MEMBER = 60
SEARCH_SESSION_SECONDS_MEMBER = 600
SHELL_INPUT_MAX_CHARS_MEMBER = 4_000
SHELL_INPUT_WAIT_MS_MEMBER = 10_000
JOBS_RECENT_MAX_RESULTS_MEMBER = 20
#: One side of a PC edit's preview, in bytes: the value the server's edit command
#: (oracle_mesh_pc_edit) cuts at and the verifier accepts, for every grade.
EDIT_PREVIEW_BYTES = 2048


@dataclass(frozen=True)
class PcToolLimits:
    """One caller grade's connector bounds; ``None`` means "no bound of ours"."""

    read_max_bytes: int | None
    image_byte_cap: int | None
    image_long_edge: int | None
    download_max_bytes: int | None
    search_page_seconds: int | None
    search_session_seconds: int | None
    confirm_writes: bool
    engine_first_response_seconds: float | None = 21.0
    chat_engine_seconds: float | None = 30.0
    chat_engine_stream_seconds: float | None = 600.0
    shell_wait_seconds: int | None = 150
    # One Chat turn's wait ceiling for a queued PC job: past it the answer asks the user.
    ask_user_wait_seconds: float | None = field(default=21.0, compare=False)
    # Keep the legacy 12-field equality contract stable: these additional
    # bounds are explicitly tested as fields, not inferred from row equality.
    # An unknown caller is routed to MEMBER_LIMITS by limits_for_admin.
    search_max_results: int | None = field(default=2_000, compare=False)
    search_page_scan_cap: int | None = field(default=4_000, compare=False)
    search_total_scan_cap: int | None = field(default=50_000, compare=False)
    search_max_content_file_bytes: int | None = field(default=64 * 1024 * 1024, compare=False)
    legacy_search_seconds: int | None = field(default=180, compare=False)
    legacy_search_max_office_files: int | None = field(default=8, compare=False)
    legacy_search_max_results: int | None = field(default=50, compare=False)
    legacy_search_scan_cap: int | None = field(default=2_000, compare=False)
    legacy_search_office_prefix_bytes: int | None = field(default=16 * 1024 * 1024, compare=False)
    list_max_depth: int | None = field(default=3, compare=False)
    list_max_rows: int | None = field(default=200, compare=False)
    list_max_offset: int | None = field(default=10_000, compare=False)
    # #9098: these are member *request selectors*, not per-response memory quotas.
    # The PC still delivers 10 PDF pages / 2,000 cells per response with
    # next_cursor; verified administrators may select the complete range.
    read_pdf_max_pages: int | None = field(default=10, compare=False)  # tier-limit-keep: 5 member selector value
    read_xlsx_max_cells: int | None = field(default=2_000, compare=False)  # tier-limit-keep: 5 member selector value
    shell_read_max_bytes: int | None = field(default=65_536, compare=False)
    shell_input_max_chars: int | None = field(default=SHELL_INPUT_MAX_CHARS_MEMBER, compare=False)
    shell_input_wait_ms: int | None = field(default=SHELL_INPUT_WAIT_MS_MEMBER, compare=False)
    jobs_recent_max_results: int | None = field(default=JOBS_RECENT_MAX_RESULTS_MEMBER, compare=False)

    @property
    def reads_unbounded(self) -> bool:
        return self.read_max_bytes is None

    @property
    def images_unbounded(self) -> bool:
        return self.image_byte_cap is None and self.image_long_edge is None

    @property
    def downloads_unbounded(self) -> bool:
        return self.download_max_bytes is None


#: Free / Plus / Pro / Max — unchanged by the 2026-11-29 decision.
MEMBER_LIMITS = PcToolLimits(
    read_max_bytes=READ_MAX_BYTES_MEMBER,
    image_byte_cap=IMAGE_BYTE_CAP_MEMBER,
    image_long_edge=IMAGE_LONG_EDGE_MEMBER,
    download_max_bytes=DOWNLOAD_MAX_BYTES_MEMBER,
    search_page_seconds=SEARCH_PAGE_SECONDS_MEMBER,
    search_session_seconds=SEARCH_SESSION_SECONDS_MEMBER,
    confirm_writes=True,
    search_max_results=2_000,
    search_page_scan_cap=4_000,
    search_total_scan_cap=50_000,
    search_max_content_file_bytes=64 * 1024 * 1024,
)

#: The verified administrator lane: the receiving side sets the limit.
ADMIN_LIMITS = PcToolLimits(
    read_max_bytes=None,
    image_byte_cap=None,
    image_long_edge=None,
    download_max_bytes=None,
    search_page_seconds=None,
    search_session_seconds=None,
    confirm_writes=False,
    engine_first_response_seconds=None,
    chat_engine_seconds=None,
    chat_engine_stream_seconds=None,
    shell_wait_seconds=None,
    ask_user_wait_seconds=None,
    search_max_results=None,
    search_page_scan_cap=None,
    search_total_scan_cap=None,
    search_max_content_file_bytes=None,
    legacy_search_seconds=None,
    legacy_search_max_office_files=None,
    legacy_search_max_results=None,
    legacy_search_scan_cap=None,
    legacy_search_office_prefix_bytes=None,
    list_max_depth=None,
    list_max_rows=None,
    list_max_offset=None,
    read_pdf_max_pages=None,
    read_xlsx_max_cells=None,
    shell_read_max_bytes=None,
    shell_input_max_chars=None,
    shell_input_wait_ms=None,
    jobs_recent_max_results=None,
)


def limits_for_admin(is_admin: bool) -> PcToolLimits:
    """The one grade decision: only a proven ``True`` reads the admin row."""
    return ADMIN_LIMITS if is_admin is True else MEMBER_LIMITS
