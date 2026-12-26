"""Only the currently offered pair and its trusted stable predecessor are eligible."""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.pc_document_parser_ready import paired_document_parser_ready
from app.pc_helper_rollout import _snapshot

PC = "node//rollout-parser-fixture"
NOW = datetime.now(timezone.utc)


def release(rc, helper, parser, manifest):
    version = f"0.3.0-rc{rc}"
    root = f"https://downloads.padiem.net/pc-helper/{version}/"
    return {"version": version, "sha256": helper * 64, "parser_sha256": parser * 64,
            "release_manifest_sha256": manifest * 64,
            "download_url": root + "padiem-user-helper.exe",
            "parser_download_url": root + "padiem-document-parser.exe",
            "release_manifest_url": root + "pc-helper-manifest.json",
            "min_supported_version": "0.3.0-rc1"}


RC4 = release(4, "1", "2", "3")
RC5 = release(5, "a", "b", "c")
RC6 = release(6, "d", "e", "f")


def world(installed=RC5, *, saved=RC5, stable=RC5, stage="all", managed=True,
          row_exists=True, age=0, previous_verified=None):
    observed = {"task_present": True, "install_dir_present": True, "pipe_open": True,
                "interactive_session": True, "helper_status_present": True,
                "helper_build": installed["sha256"][:12], "helper_sha256": installed["sha256"],
                "helper_version": installed["version"], "parser_sha256": installed["parser_sha256"],
                "release_manifest_sha256": installed["release_manifest_sha256"]}
    row = {"device_id": PC, "received_at": (NOW - timedelta(seconds=age)).isoformat(),
           "helper_sha256": installed["sha256"], "helper_version": installed["version"],
           "state": observed}

    class Pairing:
        async def load_helper_rollout(self):
            plan = {"stage": stage, "percent": 25,
                    "stable": _snapshot(stable), "target": _snapshot(saved)}
            if previous_verified is not None:
                plan["parser_previous_verified"] = previous_verified
            return {"revision": 1, "plan": plan} if row_exists else None

        async def resolve_helper_rollout_device(self, **kwargs):
            return {"device_id": PC, "managed": managed}

    class Store:
        async def load_helper_ready(self, **kwargs):
            return row

    return SimpleNamespace(pc_device_pairing_store=Pairing(), mesh_device_drive_store=Store(),
                           pc_pairing_user_helper_url=RC6["download_url"],
                           pc_pairing_user_helper_sha256=RC6["sha256"],
                           pc_pairing_user_parser_sha256=RC6["parser_sha256"],
                           pc_pairing_user_manifest_sha256=RC6["release_manifest_sha256"]), row


def ready(state):
    return asyncio.run(paired_document_parser_ready(state, device_id=PC, now=NOW))


#: The row an adoption of RC6 writes after RC5 was opened to every PC.
ADOPTED = {"saved": RC6, "stable": RC5, "stage": "internal", "previous_verified": True}


def test_recorded_pair_stays_ready_while_a_candidate_waits():
    state, _ = world()
    assert ready(state) is True


def test_unadopted_candidate_pair_is_not_trusted():
    state, _ = world(RC6)
    assert ready(state) is False


def test_previous_pair_stays_ready_when_new_offer_arrives():
    state, _ = world(**ADOPTED)
    assert ready(state) is True


def test_current_pair_stays_ready():
    state, _ = world(RC6, **ADOPTED)
    assert ready(state) is True


def test_older_pair_is_not_eligible():
    state, _ = world(RC4)
    assert ready(state) is False


@pytest.mark.parametrize("field", ["helper_sha256", "parser_sha256", "release_manifest_sha256"])
def test_previous_pair_requires_every_digest(field, caplog):
    state, row = world(**ADOPTED)
    # Keep the first 12 characters identical; compare the entire digest.
    row["state"][field] = row["state"][field][:-1] + "9"
    if field == "helper_sha256":
        row[field] = row["state"][field]
    with caplog.at_level("INFO", logger="app.pc_document_parser_ready"):
        assert ready(state) is False
    assert field in caplog.text
    assert row["state"][field] not in caplog.text


def test_previous_pair_requires_manifest_evidence():
    state, row = world(**ADOPTED)
    row["state"].pop("release_manifest_sha256")
    assert ready(state) is False


def test_previous_pair_requires_fresh_open_pipe():
    state, _ = world(age=181, **ADOPTED)
    assert ready(state) is False
    state, row = world(**ADOPTED)
    row["state"]["pipe_open"] = False
    assert ready(state) is False


def test_no_saved_rollout_does_not_invent_previous_pair():
    state, _ = world(row_exists=False)
    assert ready(state) is False


def test_new_target_is_not_trusted_when_stable_is_still_offered():
    state, _ = world(RC6, managed=False)
    assert ready(state) is False


def test_previous_pair_is_refused_below_raised_minimum(monkeypatch):
    from app import pc_helper_version_routes as versions
    monkeypatch.setattr(versions, "MIN_SUPPORTED_VERSION", RC6["version"])
    state, _ = world(**ADOPTED)
    assert ready(state) is False


def test_superseding_unfinished_rollout_does_not_accept_older_stable():
    state, _ = world(RC4, stable=RC4, saved=RC5, stage="percentage")
    assert ready(state) is False


def test_saved_verified_predecessor_survives_stage_changes():
    from app.pc_helper_rollout import adopt_plan, change_plan, stored_plan
    row = {"revision": 1, "plan": {"stage": "all", "percent": 25,
           "stable": _snapshot(RC4), "target": _snapshot(RC5)}}
    plan = adopt_plan(stored_plan(row, RC6), RC6)
    assert plan["stable"]["version"] == RC5["version"]
    assert plan["parser_previous_verified"] is True
    stored = change_plan(plan, "next", 25)
    assert stored["parser_previous_verified"] is True
    state, _ = world(saved=RC6, stage=stored["stage"],
                     previous_verified=stored["parser_previous_verified"])
    assert ready(state) is True


def test_legacy_active_target_without_predecessor_proof_refuses_old_pair():
    state, _ = world(saved=RC6, stage="all")
    assert ready(state) is False
