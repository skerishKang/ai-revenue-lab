"""Upload one verified ciphertext, its manifest, weekly copy, retention and ledger."""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from offsite_common import PREFIX, STATUS_OK, OffsiteError, _now, _sha256


def prune_prefix(store: Any, prefix: str, keep: int) -> list[str]:
    names = sorted(key for key, _size in store.list(prefix) if key.endswith(".cbe1"))
    removed: list[str] = []
    for key in names[:-keep] if keep > 0 else names:
        removed.append(key)
        store.delete(key)
        manifest = key[: -len(".cbe1")] + ".json"
        store.delete(manifest)
    return removed


def _manifest_key(payload_key: str) -> str:
    return payload_key[: -len(".cbe1")] + ".json"


def _upload_one(
    store: Any, crypto: Any, key: bytes, key_id: str, *, service: str, backup_id: str,
    path: Path, evidence: dict[str, Any], state_dir: Path, now: datetime | None,
    keep_daily: int, keep_weekly: int, plaintext: bytes | None = None,
) -> dict[str, Any]:
    """One service's ciphertext, manifest, re-read verification, retention, ledger.

    `plaintext` is given by a source that only exists in memory; `path` is then a label.
    """
    if plaintext is None:
        plaintext = path.read_bytes()
    ciphertext = crypto.encrypt_payload(plaintext, key, key_id, service, backup_id)
    payload_key = f"{PREFIX}/{service}/daily/{backup_id}.cbe1"
    manifest = {
        "service": service,
        "backup_id": backup_id,
        "source_file": evidence.get("source_file", path.name),
        "plaintext_sha256": _sha256(plaintext),
        "ciphertext_sha256": _sha256(ciphertext),
        "bytes": len(ciphertext),
        "key_id": key_id,
        "created_at": _now().isoformat(timespec="milliseconds").replace("+00:00", "Z"),
    }
    manifest.update({k: v for k, v in evidence.items() if k != "source_file"})
    manifest_bytes = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
    store.put(payload_key, ciphertext)
    store.put(_manifest_key(payload_key), manifest_bytes)

    remote_payload = store.get(payload_key)
    remote_manifest = store.get(_manifest_key(payload_key))
    if remote_payload is None or _sha256(remote_payload) != manifest["ciphertext_sha256"]:
        raise OffsiteError("verify_mismatch_payload")
    if remote_manifest != manifest_bytes:
        raise OffsiteError("verify_mismatch_manifest")

    weekly_removed: list[str] = []
    stamp = now or _now()
    if stamp.weekday() == 6:  # Sunday UTC
        week = stamp.strftime("%Y-W%V")
        store.put(f"{PREFIX}/{service}/weekly/{week}.cbe1", ciphertext)
        store.put(_manifest_key(f"{PREFIX}/{service}/weekly/{week}.cbe1"), manifest_bytes)
        if store.get(f"{PREFIX}/{service}/weekly/{week}.cbe1") != ciphertext:
            raise OffsiteError("verify_mismatch_weekly")
        weekly_removed = prune_prefix(store, f"{PREFIX}/{service}/weekly/", keep_weekly)

    daily_removed = prune_prefix(store, f"{PREFIX}/{service}/daily/", keep_daily)
    ledger = state_dir / "ledger.jsonl"
    with ledger.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({
            "service": service, "backup_id": backup_id,
            "ciphertext_sha256": manifest["ciphertext_sha256"],
            "key_id": key_id, "at": manifest["created_at"],
        }, sort_keys=True) + "\n")
    os.chmod(ledger, 0o600)
    return {
        "service": service, "status": STATUS_OK, "backup_id": backup_id,
        "source_file": manifest["source_file"], "bytes": len(ciphertext),
        "plaintext_sha256": manifest["plaintext_sha256"],
        "ciphertext_sha256": manifest["ciphertext_sha256"],
        "generation": evidence.get("generation"),
        "daily_pruned": len(daily_removed), "weekly_pruned": len(weekly_removed),
    }
