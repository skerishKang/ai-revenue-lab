"""#9101: every voice bound is classified, and its reason stays at the definition.

No verified administrator grade reaches this private Worker. Its paid-route
gate resolves the Control Plane session (product, subject, tenant, entitlement,
reservation) and that session carries no administrator role, so a caller-
supplied value cannot lift anything here. Each number is therefore the
receiving side or a physical guard and keeps a ``tier-limit-keep`` reason.

This test pins the classification and the member values so a later edit cannot
quietly change a number or drop its reason.
"""
from __future__ import annotations

import ast
from pathlib import Path

import voice_stt_contract as c

APP_ROOT = Path(__file__).resolve().parents[1]
CONTRACT = APP_ROOT / "voice_stt_contract.py"
AUTH = APP_ROOT / "voice_stt_caller_auth.py"
WORKER = APP_ROOT / "worker.py"

#: (file, constant) -> the classification number that must be recorded.
KEPT = {
    (CONTRACT, "MAX_AUDIO_BYTES"): "3",
    (CONTRACT, "GROQ_JSON_ENVELOPE_BYTES"): "4",
    (CONTRACT, "MAX_REQUEST_BYTES"): "4",
    (CONTRACT, "GROQ_REQUEST_TIMEOUT_MS"): "4",
    (CONTRACT, "LIVE_TOKEN_REQUEST_TIMEOUT_MS"): "4",
    (CONTRACT, "MAX_UPSTREAM_RESPONSE_BYTES"): "4",
    (CONTRACT, "GROQ_MAX_CHUNK_MS"): "3",
    (CONTRACT, "MAX_RESERVATION_UNITS"): "3",
    (CONTRACT, "_MAX_SESSION_ID"): "1",
    (AUTH, "_MAX_OPAQUE_CHARS"): "1",
    (AUTH, "_MAX_GRANTS"): "1",
    (WORKER, "LIVE_TOKEN_MAX_BYTES"): "4",
}

_PREFIX = "#: tier-limit-keep: "


def _classification(path: Path, name: str) -> str:
    lines = path.read_text(encoding="utf-8").splitlines()
    index = next(
        i for i, line in enumerate(lines) if line.startswith(f"{name} = ")
    )
    marker = lines[index - 1]
    assert marker.startswith(_PREFIX), (path.name, name, marker)
    return marker[len(_PREFIX):].split()[0]


def test_each_bound_records_its_classification_and_reason():
    for (path, name), expected in KEPT.items():
        assert _classification(path, name) == expected, f"{path.name}:{name}"


def test_provider_and_physical_limits_match_official_upload_cap():
    assert c.MAX_AUDIO_BYTES == 25_000_000
    assert c.GROQ_JSON_ENVELOPE_BYTES == 65_536
    assert c.MAX_REQUEST_BYTES == 4 * ((25_000_000 + 2) // 3) + 65_536
    assert c.GROQ_REQUEST_TIMEOUT_MS == 25_000
    assert c.LIVE_TOKEN_REQUEST_TIMEOUT_MS == 8_000
    assert c.MAX_UPSTREAM_RESPONSE_BYTES == 256 * 1024
    assert c.MAX_RESERVATION_UNITS == 1_000_000


def test_the_fallback_chunk_boundary_is_unchanged():
    assert (c.GROQ_MIN_CHUNK_MS, c.GROQ_SILENCE_CUT_MS, c.GROQ_MAX_CHUNK_MS) == (
        4_000, 700, 30_000,
    )
    assert c.should_cut_groq_chunk(29_999, 0) is False
    assert c.should_cut_groq_chunk(30_000, 0) is True
    assert c.should_cut_groq_chunk(4_000, 699) is False
    assert c.should_cut_groq_chunk(4_000, 700) is True


def test_no_grade_field_can_reach_the_worker():
    """The caller presents two opaque clues and nothing that could lift a bound."""
    tree = ast.parse(AUTH.read_text(encoding="utf-8"), filename=str(AUTH))
    clues = next(
        node for node in ast.walk(tree)
        if isinstance(node, ast.ClassDef) and node.name == "CallerClues"
    )
    fields = [
        node.target.id for node in clues.body if isinstance(node, ast.AnnAssign)
    ]
    assert fields == ["product_id", "session_id"]
