import ast
import faulthandler
import sys
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import tier_limit_guard as guard
from tier_limit_scan import python_findings, stable_dump, text_findings


class TierLimitGuardTests(unittest.TestCase):
    def setUp(self):
        # Every test here ends: a run that hangs is cut off and fails the job.
        faulthandler.dump_traceback_later(120, exit=True)
        self.addCleanup(faulthandler.cancel_dump_traceback_later)

    def test_python_sites(self):
        cases = (
            "MAX_ITEMS = 10 * 2", "def f(timeout: float = 20): pass",
            'schema = {"maxItems": 2}', "x = rows[1:100]",
            "if len(values) > 4: pass", "call(\n timeout=25)",
            "await asyncio.wait_for(task, 15)",
        )
        for source in cases:
            with self.subTest(source=source):
                self.assertTrue(list(python_findings(source)))

    def test_expression_fingerprints_keep_the_python_313_dump(self):
        # The allowlist fingerprints were recorded with Python 3.13, whose
        # ast.dump() omits empty lists and optional None fields by default.
        self.assertEqual(stable_dump(ast.parse("from . import x").body[0]),
                         "ImportFrom(names=[alias(name='x')], level=1)")
        self.assertEqual(stable_dump(ast.parse("x = None").body[0].value), "Constant(value=None)")
        finding, = python_findings("if len(values) > 4: pass")
        self.assertEqual(finding.expression,
                         " Compare(left=Call(func=Name(id='len', ctx=Load()), "
                         "args=[Name(id='values', ctx=Load())]), ops=[Gt()], "
                         "comparators=[Constant(value=4)])")

    def test_other_product_sources(self):
        for source in ('const maxItems: number = 2', '{"maximum": 10}',
                       'items.slice(0,\n 5)', 'AbortSignal.timeout(1000)'):
            self.assertTrue(list(text_findings(source)), source)

    def test_only_a_reasoned_comment_can_exempt_a_bound(self):
        for number in range(1, 7):
            self.assertFalse(list(python_findings(f"MAX_X = 4 # tier-limit-keep: {number} reason")))
            self.assertFalse(list(text_findings(f"const MAX_X = 4 // tier-limit-keep: {number} reason")))
        for suffix in ("7 invalid", "3", ""):
            self.assertTrue(list(python_findings("MAX_X = 4 # tier-limit-keep: " + suffix)))
        self.assertTrue(list(python_findings('MAX_X = 4; s = "# tier-limit-keep: 2 reason"')))
        self.assertFalse(list(python_findings("MAX_X = limits.max_items")))
        self.assertFalse(list(text_findings('const note = "MAX_X = 4"; // MAX_X = 5')))


    def test_new_duplicate_fails_and_migrated_allowance_must_be_removed(self):
        key = ("path", "slice", "expr")
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = root / "limits.tsv"
            manifest.write_text(guard.render({key: [10]}), encoding="ascii")
            with (patch.object(guard, "ROOT", root), patch.object(guard, "MANIFEST", manifest.name),
                  patch.object(sys, "argv", ["guard"]), patch.object(guard, "inventory") as inventory):
                inventory.return_value = {key: [("app.py", 30)]}
                guard.main()
                inventory.return_value[key].append(("app.py", 32))
                with self.assertRaisesRegex(SystemExit, r"app.py:32"):
                    guard.main()
                inventory.return_value = {}
                with self.assertRaisesRegex(SystemExit, "stale"):
                    guard.main()
                with patch.object(sys, "argv", ["guard", "--prune"]):
                    guard.main()
                self.assertEqual(manifest.read_bytes(), b"")


    # -- #9316: three shapes the scanner used to miss. Each shape has sites that must
    # -- be found and sites that must not, so a later change cannot quietly move the line.

    @staticmethod
    def _reasons(source, scan=python_findings):
        return [finding.reason for finding in scan(source)]

    def test_range_comparison_bounds_are_found(self):
        cases = (
            "def f(length):\n    if type(length) is not int or not 1 <= length <= 65536:\n        raise ValueError\n",
            "def f(size):\n    if size > 4096:\n        return None\n",
            "def f(x):\n    return isinstance(x, int) and 1 <= x <= 1000\n",
            "ok = len(command) <= 50000\n",
            "def f(xs):\n    for x in xs:\n        if x > 300:\n            continue\n        use(x)\n",
            "while attempts < 5:\n    attempts += 1\n",
            "shown = n if n <= 200 else 200\n",
            "def f(text):\n    if len(a) + len(b) > 2 * 1024 * 1024:\n        raise ValueError\n",
        )
        for source in cases:
            with self.subTest(source=source):
                self.assertEqual(self._reasons(source), ["range"])

    def test_range_comparison_non_bounds_are_left_alone(self):
        cases = (
            # A named constant is governed where it is defined.
            "def f(wait):\n    return 0 <= wait <= TARGETS_WAIT_MAX_SECONDS\n",
            # Lower bounds and emptiness checks.
            "def f(parts):\n    if len(parts) < 2:\n        raise ValueError\n",
            "def f(count):\n    if count < 1:\n        raise ValueError\n",
            "def f(key):\n    if len(key) < 8:\n        return True\n    return False\n",
            # Index, encoding width, time-of-day, status code, ratio, port and version.
            "def f(idx):\n    if not 0 <= idx <= 100:\n        raise IndexError\n",
            "bad = any(ord(ch) < 32 for ch in text)\n",
            "ok = 0 <= value < 2**63\n",
            "ok = 0 <= hour <= 23\n",
            "def f(status):\n    return 200 <= status < 300\n",
            "ok = 0 <= percent <= 100\n",
            "def f(port):\n    if not 1 <= port <= 65535:\n        raise ValueError\n",
            "newer = schema_version <= 3\n",
            # A branch that carries on, and a fast path that returns, still serve larger values.
            "def f(size):\n    if size > 4096:\n        use_handle()\n",
            "def f(text):\n    if len(text) <= 300:\n        return text\n    return shorten(text)\n",
        )
        for source in cases:
            with self.subTest(source=source):
                self.assertEqual(self._reasons(source), [])

    def test_the_length_rule_keeps_its_own_reason(self):
        self.assertEqual(self._reasons("if len(values) > 4: pass"), ["length"])
        self.assertEqual(self._reasons("def f(v):\n    if len(v) > 4:\n        raise ValueError\n"), ["length"])

    def test_member_row_uses_without_a_grade_lookup_are_found(self):
        cases = (
            "search(source_max_bytes=MEMBER_LIMITS.search_max_content_file_bytes)\n",
            "MAX_CHARS = MEMBER_LIMITS.ui_chat_message_chars\n",
            "validate(arguments, MEMBER_LIMITS)\n",
            "def f(depth):\n    if depth > MEMBER_LIMITS.list_max_depth:\n        raise ValueError\n",
            "from padiem_ai_core.pc_tool_limits import IMAGE_LONG_EDGE_MEMBER\nEDGE = IMAGE_LONG_EDGE_MEMBER\n",
            "from padiem_ai_core.tier_limits import MEMBER_LIMITS as ROW\nlimit = ROW.rows\n",
            "budget = READ_MAX_BYTES_MEMBER\n",
        )
        for source in cases:
            with self.subTest(source=source):
                self.assertEqual(self._reasons(source), ["member"])

    def test_member_row_fallbacks_and_grade_values_are_left_alone(self):
        cases = (
            # The "unknown grade is the member row" fallbacks.
            "def f(limit=MEMBER_LIMITS.rows):\n    return limit\n",
            "def f(limits=MEMBER_LIMITS):\n    return limits\n",
            "tier = ContextVar('tier', default=MEMBER_LIMITS)\n",
            # Choosing or comparing the row is the grade decision itself.
            "def f():\n    return MEMBER_LIMITS\n",
            "is_member = limits is MEMBER_LIMITS\n",
            # The caller's grade row.
            "search(source_max_bytes=limits.search_max_content_file_bytes)\n",
            # A name that only ends in MEMBER.
            "name = HWPX_MANIFEST_MEMBER\n",
        )
        for source in cases:
            with self.subTest(source=source):
                self.assertEqual(self._reasons(source), [])

    def test_constants_outside_the_name_rule_are_found(self):
        for source in ("SEARCH_PAGE_SIZE = 50\n", "_INPUT_PART_CHARS = 3000\n", "SHELL_WAIT_MEMBER = 10\n",
                       "RETENTION_DAYS = 30\n", "_AUTH_SESSION_TTL_DEFAULT = 300\n",
                       "IDLE_WAIT_SECONDS_DEFAULT = 600\n", "_TTL = timedelta(minutes=30)\n"):
            with self.subTest(source=source):
                self.assertEqual(self._reasons(source), ["constant"])
        for source in ("const PAGE_SIZE = 20;", "export const GRAPHQL_BATCH_SIZE = 25;", '{"PAGE_SIZE": 20}'):
            with self.subTest(source=source):
                self.assertEqual(self._reasons(source, text_findings), ["constant"])
        # The existing name rule keeps its own reason.
        self.assertEqual(self._reasons("MAX_ITEMS = 10\n"), ["assignment"])

    def test_constants_that_are_not_bounds_are_left_alone(self):
        for source in ("PAIRING_CODE_CHARS = 12\n", "MIN_QUERY_CHARS = 2\n", "SCHEMA_VERSION = 3\n",
                       "DEFAULT_PORT = 8080\n", "page_size = 20\n", "HWPX_MANIFEST_MEMBER = 'mimetype'\n",
                       "_LENGTH = {'minimum': 1}\n", "REQUEST_ID_LENGTH = 24\n"):
            with self.subTest(source=source):
                self.assertEqual(self._reasons(source), [])
        for source in ("const pageSize = 20;", "const HEX_CHARS = 32;"):
            with self.subTest(source=source):
                self.assertEqual(self._reasons(source, text_findings), [])

    def test_a_reasoned_comment_exempts_the_new_shapes_too(self):
        for source in (
            "def f(size):\n    if size > 4096:  # tier-limit-keep: 4 one buffer\n        raise ValueError\n",
            "MAX_CHARS = MEMBER_LIMITS.chars  # tier-limit-keep: 5 member bound\n",
            "PAGE_SIZE = 50  # tier-limit-keep: 3 one page; the cursor continues\n",
        ):
            with self.subTest(source=source):
                self.assertEqual(self._reasons(source), [])
        self.assertEqual(self._reasons("const PAGE_SIZE = 20; // tier-limit-keep: 3 one page", text_findings), [])

    def test_a_new_bound_of_each_shape_fails_until_it_is_graded_or_reasoned(self):
        ungoverned = (
            "def read(length, limits):\n"
            "    if not 1 <= length <= 65536:\n"
            "        raise ValueError\n"
            "    return fetch(max_bytes=MEMBER_LIMITS.read_max_bytes)\n"
            "PAGE_SIZE = 50\n"
        )
        governed = (
            "def read(length, limits):\n"
            "    if not 1 <= length <= 65536:  # tier-limit-keep: 4 one transfer chunk\n"
            "        raise ValueError\n"
            "    return fetch(max_bytes=limits.read_max_bytes)\n"
            "PAGE_SIZE = 50  # tier-limit-keep: 3 one page; the cursor continues\n"
        )
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "apps").mkdir()
            sample = root / "apps" / "sample.py"
            manifest = root / "limits.tsv"
            manifest.write_bytes(b"")
            with (patch.object(guard, "ROOT", root), patch.object(guard, "MANIFEST", manifest.name),
                  patch.object(sys, "argv", ["guard"]),
                  patch.object(guard, "source_paths", lambda: iter(["apps/sample.py"]))):
                sample.write_text(ungoverned, encoding="utf-8")
                with self.assertRaises(SystemExit) as refused:
                    guard.main()
                message = str(refused.exception)
                for site in ("apps/sample.py:2 (range)", "apps/sample.py:4 (member)", "apps/sample.py:5 (constant)"):
                    self.assertIn(site, message)
                sample.write_text(governed, encoding="utf-8")
                guard.main()

    def test_the_list_grows_only_for_a_reason_the_base_never_held(self):
        previous = "a\t1\tslice\te\n"

        def base_git(*args):
            return b"blob" if args[0] == "ls-tree" else previous.encode()

        with patch.object(guard, "git", base_git):
            guard.check_base("base", previous)
            guard.check_base("base", "")  # shrinking is always allowed
            guard.check_base("base", previous + "b\t2\trange\tf\n")  # a newly added detection
            with self.assertRaisesRegex(SystemExit, "only shrink"):
                guard.check_base("base", previous + "c\t3\tslice\tg\n")
            # Once the base holds the reason, it is closed like every other.
            previous = "a\t1\tslice\te\nb\t2\trange\tf\n"
            with self.assertRaisesRegex(SystemExit, "only shrink"):
                guard.check_base("base", previous + "d\t4\trange\th\n")

    def test_existing_bound_can_move_but_cannot_gain_an_allowance(self):
        previous = "old-path\t2256\tslice\tmatching-expression\n"

        def base_git(*args):
            return b"blob" if args[0] == "ls-tree" else previous.encode()

        with patch.object(guard, "git", base_git):
            guard.check_base("base", "new-path\t44\tslice\tmatching-expression\n")
            with self.assertRaisesRegex(SystemExit, "only shrink"):
                guard.check_base("base", "new-path\t44\tslice\tdifferent-expression\n")
            with self.assertRaisesRegex(SystemExit, "only shrink"):
                guard.check_base("base", previous + "new-path\t44\tslice\tmatching-expression\n")
            with self.assertRaisesRegex(SystemExit, "only shrink"):
                guard.check_base("base", "new-path\t44\tslice\tmatching-expression\n"
                                         "other-path\t51\tslice\tmatching-expression\n")
            with self.assertRaisesRegex(SystemExit, "only shrink"):
                guard.check_base("base", "old-path\t45\tslice\tmatching-expression\n")

    def test_adopt_takes_in_only_the_sites_of_a_new_reason(self):
        known, fresh, same_reason = ("p", "slice", "e"), ("p", "range", "r"), ("p", "slice", "n")
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = root / "limits.tsv"
            base = guard.render({known: [10]})
            manifest.write_text(base, encoding="ascii")

            def base_git(*args):
                return b"blob" if args[0] == "ls-tree" else base.encode()

            with (patch.object(guard, "ROOT", root), patch.object(guard, "MANIFEST", manifest.name),
                  patch.object(guard, "git", base_git), patch.object(guard, "inventory") as inventory,
                  patch.object(sys, "argv", ["guard", "--base", "base", "--adopt"])):
                inventory.return_value = {known: [("app.py", 30)], fresh: [("app.py", 40)],
                                          same_reason: [("app.py", 50)]}
                with self.assertRaisesRegex(SystemExit, r"app.py:50 \(slice\)"):
                    guard.main()
                self.assertEqual(manifest.read_text(encoding="ascii"), base)
                del inventory.return_value[same_reason]
                guard.main()
                self.assertEqual(manifest.read_text(encoding="ascii"), guard.render({known: [10], fresh: [40]}))
                with patch.object(sys, "argv", ["guard", "--base", "base"]):
                    guard.main()
