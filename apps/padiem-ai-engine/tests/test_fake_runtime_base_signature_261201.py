"""#261201: fake Worker base classes in the Engine suite keep the runtime constructor.

workers-py WorkerEntrypoint and DurableObject take (ctx, env) with no defaults
(workers/entrypoints.py). A fake that defaults ctx, or takes *args, accepts a call
that passes env alone, which hides the constructor bug that broke every HTTP
identity request. Every fake base in these tests keeps the runtime signature.
"""

import re
from pathlib import Path

TESTS = Path(__file__).resolve().parent

# A fake base class whose __init__ is not exactly (self, ctx, env), with no defaults.
FAKE_BASE = re.compile(
    r"class\s+_?(?:Fake)?(?:WorkerEntrypoint|DurableObject)\b[^\n]*:\n"
    r"(?:[ \t]*\n)*[ \t]+def __init__\((?!\s*self,\s*ctx(?::[^,=)]*)?,\s*env(?::[^,=)]*)?,?\s*\))"
)

DEFAULTED = (
    "class _Fake" + "WorkerEntrypoint:\n"
    "    def __init__(self, ctx: Any = None, env: Any = None) -> None:\n"
)
RUNTIME = (
    "class _Fake" + "WorkerEntrypoint:\n"
    "    def __init__(self, ctx: Any, env: Any) -> None:\n"
)
RUNTIME_SPLIT = (
    "class _Fake" + "WorkerEntrypoint:\n"
    "    def __init__(\n"
    "        self,\n"
    "        ctx: Any,\n"
    "        env: Any,\n"
    "    ) -> None:\n"
)


def test_the_guard_flags_a_defaulted_or_variadic_fake_base() -> None:
    # Self-check: the guard must catch the old shapes, or it proves nothing.
    assert FAKE_BASE.search(DEFAULTED)
    assert FAKE_BASE.search("class _Fake" + "DurableObject:\n    def __init__(self, *args, **kwargs):\n")


def test_the_guard_accepts_the_runtime_constructor() -> None:
    assert FAKE_BASE.search(RUNTIME) is None
    assert FAKE_BASE.search(RUNTIME_SPLIT) is None


def test_fake_runtime_bases_keep_the_runtime_constructor() -> None:
    offenders = [
        path.relative_to(TESTS).as_posix()
        for path in sorted(TESTS.rglob("test_*.py"))
        if FAKE_BASE.search(path.read_text(encoding="utf-8"))
    ]
    assert offenders == []
