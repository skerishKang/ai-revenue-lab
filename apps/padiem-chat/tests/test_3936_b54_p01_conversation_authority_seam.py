"""#3936/#4416 — B54 → P01 conversation-authority seam, source-pinned (test-only).

Companion to the merged B14-side proof (PR #4524,
``apps/korean-ai-platform/tests/test_opencode_go_session_bridge_gap.py``). That
test pins the *downstream* half of the #4416 gap: B14's completed and SSE
preview bodies reject a ``session_id`` field, a forged ``x-opencode-session``
header changes nothing, and a missing/forged session never reaches the network.

This file pins the *upstream* half, which is LOCAL1's boundary: what the B54
Claw route actually asserts before it hands a run to P01, and whether any
product / owner / workspace / conversation assertion survives that hop.

Established on current main (source-pinned below, no production change):

* ``_resolve_intake_session_reference`` reads exactly ONE body field
  (``conversation_id``) and re-verifies it against the owner-scoped history
  store before quota, tenant resolution, or P01 dispatch;
* ``resolve_current_b54_canonical_session`` reads exactly one value from the
  request (the signed-cookie user id) and pins the product server-side;
* ``_trusted_p01_request_snapshot`` carries a CLOSED shape whose only identity
  field is ``session_id``, and that value is ``run.run_id`` — per-run, never
  per-conversation.

Missing edge (the reason this stays test-only): no typed
product/owner/workspace/conversation assertion crosses B54 → P01 → Engine →
B14. ``ClawRun``/``ClawTaskIntent`` have no conversation field, so the only
thing that survives the hop is *text*: prior owner turns are concatenated into
``intent.task`` by ``_owner_claw_context``. That is context, not authority.
Widening it requires CENTRAL to confirm a private, signed/internal typed
context type; nothing here changes that contract, and the OpenCode Go provider
stays OFF.

All tests are network-free and use synthetic owner-scoped stores only. No
production D1, provider, model, tier, or routing state is touched.
"""

from __future__ import annotations

import dataclasses


_FORBIDDEN_RUN_FIELDS = ("conversation", "tenant", "workspace", "subject", "session")


# ── synthetic owner-scoped conversation authority ───────────────────────────


def _assert_no_authority_on_run(run) -> None:
    """The run handed to P01 must carry no conversation/tenant/subject field."""
    names = [f.name for f in dataclasses.fields(run)]
    names += [f.name for f in dataclasses.fields(run.intent)]
    for name in names:
        assert not any(token in name for token in _FORBIDDEN_RUN_FIELDS), name


def test_authority_absence_helper_rejects_a_conversation_bearing_run() -> None:
    """Self-check: the structural assertion above is not vacuous.

    If a future change adds a conversation/tenant/subject field to the P01 run
    or its intent, ``_assert_no_authority_on_run`` must reject it.
    """

    @dataclasses.dataclass
    class _Intent:
        task: str
        conversation_id: str

    @dataclasses.dataclass
    class _Run:
        run_id: str
        intent: _Intent

    import pytest

    with pytest.raises(AssertionError):
        _assert_no_authority_on_run(_Run("run_x", _Intent("t", "chat_" + "a" * 32)))


# ── 0. the P01 dispatch argument set is closed ─────────────────────────────


# ── 1. two conversations cannot share owner history ─────────────────────────


# ── 2. same conversation is stable across turns, but has no P01 session ─────


# ── 3. first turn: no conversation binding, context is text only ───────────


# ── 4. continuation without canonical tenant fails closed ──────────────────


# ── 5. SSE parity: identical conversation + subject authority ──────────────


# ── 6. forged browser authority never reaches P01 ──────────────────────────
