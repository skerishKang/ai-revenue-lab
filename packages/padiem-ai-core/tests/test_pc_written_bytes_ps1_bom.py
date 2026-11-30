"""A new .ps1 with Korean text gets its UTF-8 BOM; every other write keeps the request bytes."""
from __future__ import annotations

import unittest

from padiem_ai_core.pc_action_verification import UTF8_BOM, pc_written_bytes

KOREAN = "\ud55c\uae00".encode("utf-8")
ASCII = b"Write-Output 1\r\n"


class PcWrittenBytesTests(unittest.TestCase):
    def test_a_whole_file_ps1_with_non_ascii_text_and_no_bom_gets_the_bom(self):
        for path in ("a.ps1", "dir/Run.PS1", "C:/x/y.Ps1"):
            with self.subTest(path=path):
                self.assertEqual(pc_written_bytes(path, KOREAN), UTF8_BOM + KOREAN)

    def test_every_other_write_keeps_the_request_bytes(self):
        cases = (
            ("a.ps1", ASCII, False),
            ("a.ps1", UTF8_BOM + KOREAN, False),
            ("a.ps1", KOREAN, True),
            ("a.txt", KOREAN, False),
            ("a.ps1.txt", KOREAN, False),
            ("a.psm1", KOREAN, False),
            ("a.ps1", b"", False),
        )
        for path, raw, append in cases:
            with self.subTest(path=path, raw=raw, append=append):
                self.assertEqual(pc_written_bytes(path, raw, append=append), raw)

    def test_an_unknown_path_never_adds_a_bom(self):
        for path in (None, 7, b"a.ps1", ""):
            with self.subTest(path=path):
                self.assertEqual(pc_written_bytes(path, KOREAN), KOREAN)

    def test_the_bom_is_added_once(self):
        once = pc_written_bytes("a.ps1", KOREAN)
        self.assertEqual(pc_written_bytes("a.ps1", once), once)


if __name__ == "__main__":
    unittest.main()
