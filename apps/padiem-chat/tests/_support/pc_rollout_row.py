"""A recorded helper release for tests that only need one to exist.

Nothing is offered without a recorded row, so a fixture that sets a deployment
candidate also records it, the way an administrator's adoption does.
"""
from __future__ import annotations

from app.pc_helper_rollout import _snapshot
from app.pc_helper_version_routes import helper_manifest


def rollout_row(manifest, *, stable=None, stage="all", revision=1, **extra):
    return {"revision": revision, "plan": {
        "stage": stage, "percent": 10, "stable": stable and _snapshot(stable),
        "target": _snapshot(manifest), **extra}}


class RecordedRollout:
    """The part of the pairing store an offer reads: the row, and no known PC."""

    def __init__(self, row):
        self.row = row

    async def load_helper_rollout(self):
        return self.row

    async def resolve_helper_rollout_device(self, **_kwargs):
        return None


def record_candidate(state, **options):
    """Record this deployment's candidate on the store the state already has, or on a small one."""
    recorded = RecordedRollout(rollout_row(helper_manifest(state), **options))
    store = getattr(state, "pc_device_pairing_store", None)
    if store is None:
        state.pc_device_pairing_store = recorded
    else:
        store.load_helper_rollout = recorded.load_helper_rollout
