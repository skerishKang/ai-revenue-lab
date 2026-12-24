"""#3936: user-facing Claw refusal copy must never ship as replacement question marks.

Two 403 refusals in the general Claw lane were written to disk already
mojibake-corrupted (introduced that way in #3929): a signed-in owner whose
conversation could not be bound to the canonical B54 session, and one whose
conversation had no workspace scope, each received a sentence made only of
``?`` characters. The browser renders that literally, so the owner sees no
readable reason for a safe refusal.

This guard is deliberately narrow and mechanical: every message literal handed
to ``_error``/``_deny`` in the Worker app must contain no ``?`` character.
Korean copy is 3-byte UTF-8; when it is mangled by a lossy decode each byte
becomes ``?``, so a corrupted sentence always carries at least one ``?`` while
a correct Korean, English or absent message never does.
"""
from __future__ import annotations

import ast
from pathlib import Path


APP = Path(__file__).resolve().parents[1] / "app"


def _message_literals(path: Path) -> list[tuple[int, str]]:
    """Every string-literal argument of an ``_error``/``_deny`` call."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        callee = node.func
        name = getattr(callee, "id", None) or getattr(callee, "attr", None)
        if name not in {"_error", "_deny"}:
            continue
        for arg in node.args:
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                found.append((node.lineno, arg.value))
    return found


def test_no_refusal_message_ships_corrupted_question_marks():
    offenders = []
    scanned = 0
    for path in sorted(APP.glob("*.py")):
        for lineno, message in _message_literals(path):
            scanned += 1
            if "?" in message:
                offenders.append(f"{path.name}:{lineno}: {message!r}")
    assert scanned > 300, "the scan must actually reach the Worker refusal copy"
    assert offenders == [], (
        "a user-facing refusal message is corrupted and would render as '?' "
        f"in the browser: {offenders}"
    )


def test_pc_result_waiting_copy_is_readable_korean():
    """#9443: the PC wait notice must never ship as lossy question marks."""

    from app.pc_dispatch_wait_window import PC_RESULT_WAITING_TEXT

    assert PC_RESULT_WAITING_TEXT == (
        "PC 작업은 계속 진행 중입니다. 결과가 오면 이 대화에서 다시 볼 수 있습니다."
    )
    assert any("가" <= ch <= "힣" for ch in PC_RESULT_WAITING_TEXT)
    assert "?" not in PC_RESULT_WAITING_TEXT
