"""A new .csv with Korean text gets one UTF-8 BOM; append and existing BOM keep bytes."""
from __future__ import annotations

import unittest

from padiem_ai_core.pc_action_verification import UTF8_BOM, pc_written_bytes

KOREAN = "이름,값\n가나,10\n".encode("utf-8")
ASCII = b"name,value\n1,2\n"


class PcWrittenCsvBytesTests(unittest.TestCase):
    def test_a_new_korean_csv_gets_the_utf8_bom(self):
        for path in ("a.csv", "dir/Table.CSV", "C:/x/y.Csv"):
            with self.subTest(path=path):
                written = pc_written_bytes(path, KOREAN)
                self.assertEqual(written, UTF8_BOM + KOREAN)
                self.assertEqual(written[:3], b"\xef\xbb\xbf")

    def test_append_never_adds_a_bom(self):
        for path in ("a.csv", "dir/Table.CSV"):
            with self.subTest(path=path):
                self.assertEqual(pc_written_bytes(path, KOREAN, append=True), KOREAN)

    def test_existing_or_explicit_bom_is_not_doubled(self):
        once = pc_written_bytes("a.csv", KOREAN)
        self.assertEqual(pc_written_bytes("a.csv", once), once)
        explicit = ("\ufeff이름,값\n가나,10\n").encode("utf-8")
        self.assertEqual(pc_written_bytes("a.csv", explicit), explicit)
        self.assertFalse(pc_written_bytes("a.csv", explicit).startswith(UTF8_BOM * 2))

    def test_ascii_csv_and_other_files_keep_their_bytes(self):
        for path, raw in (("a.csv", ASCII), ("a.txt", KOREAN), ("a.csv.txt", KOREAN)):
            with self.subTest(path=path):
                self.assertEqual(pc_written_bytes(path, raw), raw)


if __name__ == "__main__":
    unittest.main()
