"""2026-12-02 - the folded/opened flag of the recent list cannot widen the persistence gate.

The owner allowed ONE more UI-state hint: whether the person opened the recent-conversations
list, one key, one file, one boolean ("1" or "0"), closed call shapes. These tests pin that seam
so it cannot turn into a general localStorage allowance.
"""

import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "b62_browser_persistence_audit",
    ROOT / ".github/scripts/b62_browser_persistence_audit.py",
)
audit = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(audit)

_FILE = audit.SIDEBAR_MEMORY_FILE
_OTHER_FILE = "apps/padiem-chat/static/history.js"
_DECL = audit.SIDEBAR_MEMORY_DECLARATION


def _allowed(line: str, *, relative: str = _FILE, declaration: str = _DECL) -> bool:
    text = f"{declaration}\n{line}\n"
    start = text.index("localStorage")
    return audit._is_reviewed_sidebar_memory(relative, text, start, text.count(_DECL))


class ReviewedSidebarMemoryAllowance(unittest.TestCase):
    def test_reviewed_accesses_are_allowed(self) -> None:
        for line in (
            "const value = window.localStorage.getItem(HISTORY_EXPANDED_KEY);",
            'if (expanded === true) window.localStorage.setItem(HISTORY_EXPANDED_KEY, "1");',
            'else window.localStorage.setItem(HISTORY_EXPANDED_KEY, "0");',
        ):
            self.assertTrue(_allowed(line), line)

    def test_only_the_boolean_value_may_be_written(self) -> None:
        for line in (
            "window.localStorage.setItem(HISTORY_EXPANDED_KEY, title);",
            'window.localStorage.setItem(HISTORY_EXPANDED_KEY, "alice@example.com");',
            'window.localStorage.setItem(HISTORY_EXPANDED_KEY, "2");',
            "window.localStorage.setItem(HISTORY_EXPANDED_KEY, token);",
        ):
            self.assertFalse(_allowed(line), line)

    def test_any_other_key_or_call_is_still_a_violation(self) -> None:
        for line in (
            'window.localStorage.setItem("padiem.chat.history", text);',
            'window.localStorage.getItem("padiem.chat.sidebar.historyExpanded");',
            "window.localStorage.removeItem(HISTORY_EXPANDED_KEY);",
            "window.localStorage.clear();",
            'window.localStorage.setItem(HISTORY_EXPANDED_KEY2, "1");',
        ):
            self.assertFalse(_allowed(line), line)

    def test_aliasing_the_store_is_still_a_violation(self) -> None:
        self.assertFalse(_allowed("const store = window.localStorage;"))

    def test_the_exception_is_confined_to_one_file(self) -> None:
        self.assertFalse(_allowed('window.localStorage.setItem(HISTORY_EXPANDED_KEY, "1");', relative=_OTHER_FILE))

    def test_a_moved_or_duplicated_key_declaration_revokes_the_exception(self) -> None:
        line = 'window.localStorage.setItem(HISTORY_EXPANDED_KEY, "1");'
        self.assertFalse(_allowed(line, declaration='const HISTORY_EXPANDED_KEY = "other";'))
        self.assertFalse(_allowed(line, declaration=f"{_DECL}\n{_DECL}"))

    def test_the_other_reviewed_hint_is_not_widened_by_this_one(self) -> None:
        text = f'{audit.AUTH_HINT_DECLARATION}\nwindow.localStorage.setItem(HISTORY_EXPANDED_KEY, "1");\n'
        start = text.index("localStorage")
        self.assertFalse(audit._is_reviewed_auth_hint(audit.AUTH_HINT_FILE, text, start, 1))

    def test_the_shipped_file_passes_the_whole_gate(self) -> None:
        # The real tree: every storage use in the static files is a reviewed one.
        audit.main()


if __name__ == "__main__":
    unittest.main()
