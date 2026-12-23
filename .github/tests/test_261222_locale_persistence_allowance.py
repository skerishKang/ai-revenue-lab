"""2026-12-22 - the remembered language value cannot widen the persistence gate.

The owner allowed ONE more UI setting: the language picked with the language button.
One key, one file, two literal values ("ko" and "en"), closed call shapes. These tests
pin that seam so it cannot turn into a general localStorage allowance.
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

_FILE = audit.LOCALE_FILE
_OTHER_FILE = "apps/padiem-chat/static/locale-extra.js"
_DECL = audit.LOCALE_DECLARATION


def _allowed(line: str, *, relative: str = _FILE, declaration: str = _DECL) -> bool:
    text = f"{declaration}\n{line}\n"
    start = text.index("localStorage")
    return audit._is_reviewed_locale(relative, text, start, text.count(_DECL))


class ReviewedLocalePersistenceAllowance(unittest.TestCase):
    def test_reviewed_accesses_are_allowed(self) -> None:
        for line in (
            "const value = window.localStorage.getItem(LOCALE_STORAGE_KEY);",
            'if (lang === "en") window.localStorage.setItem(LOCALE_STORAGE_KEY, "en");',
            'else window.localStorage.setItem(LOCALE_STORAGE_KEY, "ko");',
        ):
            self.assertTrue(_allowed(line), line)

    def test_only_literal_ko_and_en_may_be_written(self) -> None:
        for line in (
            "window.localStorage.setItem(LOCALE_STORAGE_KEY, lang);",
            'window.localStorage.setItem(LOCALE_STORAGE_KEY, "fr");',
            'window.localStorage.setItem(LOCALE_STORAGE_KEY, "EN");',
            'window.localStorage.setItem(LOCALE_STORAGE_KEY, "ko ");',
            'window.localStorage.setItem(LOCALE_STORAGE_KEY, "");',
            'window.localStorage.setItem(LOCALE_STORAGE_KEY, "en;account");',
            "window.localStorage.setItem(LOCALE_STORAGE_KEY, token);",
            'window.localStorage.setItem(LOCALE_STORAGE_KEY, "person@example.test");',
        ):
            self.assertFalse(_allowed(line), line)

    def test_any_other_key_or_call_is_still_a_violation(self) -> None:
        for line in (
            'window.localStorage.setItem("padiem.chat.locale", "en");',
            'window.localStorage.getItem("padiem.chat.locale");',
            "window.localStorage.removeItem(LOCALE_STORAGE_KEY);",
            "window.localStorage.clear();",
            'window.localStorage.setItem(LOCALE_STORAGE_KEY2, "en");',
        ):
            self.assertFalse(_allowed(line), line)

    def test_aliasing_the_store_is_still_a_violation(self) -> None:
        self.assertFalse(_allowed("const store = window.localStorage;"))

    def test_the_exception_is_confined_to_one_file(self) -> None:
        self.assertFalse(
            _allowed('window.localStorage.setItem(LOCALE_STORAGE_KEY, "en");', relative=_OTHER_FILE)
        )

    def test_a_moved_or_duplicated_key_declaration_revokes_the_exception(self) -> None:
        line = 'window.localStorage.setItem(LOCALE_STORAGE_KEY, "en");'
        self.assertFalse(_allowed(line, declaration='const LOCALE_STORAGE_KEY = "other";'))
        self.assertFalse(_allowed(line, declaration=f"{_DECL}\n{_DECL}"))

    def test_the_other_reviewed_hints_are_not_widened_by_this_one(self) -> None:
        text = f'{audit.AUTH_HINT_DECLARATION}\nwindow.localStorage.setItem(LOCALE_STORAGE_KEY, "en");\n'
        start = text.index("localStorage")
        self.assertFalse(audit._is_reviewed_auth_hint(audit.AUTH_HINT_FILE, text, start, 1))
        text = f'{audit.LOCALE_DECLARATION}\nwindow.localStorage.setItem(HISTORY_EXPANDED_KEY, "1");\n'
        start = text.index("localStorage")
        self.assertFalse(audit._is_reviewed_locale(audit.LOCALE_FILE, text, start, 1))

    def test_the_shipped_file_passes_the_whole_gate(self) -> None:
        audit.main()


if __name__ == "__main__":
    unittest.main()
