#!/usr/bin/env python3
"""#5093 — daily encrypted COM2 SQLite backups to Cloudflare R2, and restore.

Every service on COM2 already writes a verified daily snapshot with SQLite
`VACUUM INTO` (queue #6135, chat #6144, broker #6162). This tool copies the
newest one per service off the machine:

* the two **D1 generations** are backed up too (`d1-chat`, `d1-engine`). Those are
  the real data: the 04:20 Windows task `PADIEM-COM2-D1-R2-Sync` publishes
  `storage-migration/snapshots/generations/<id>/{chat,engine}.sqlite3` and nothing
  but this tool takes them off the disk. Their source is resolved by the reviewed
  authority `scripts/ops/com2_backup_schedule.resolve_generation`, which re-hashes
  each seed against the published pointer before anything reads it, so a torn or
  half-published generation is never uploaded;
* the **lovetree DB dump** (`lovetree-db`, #9378) is the newest `lovetree-*.dump` in its
  folder, carried as it is: nothing opens it, its restore check is the hashes, and its
  rehearsal adds `pg_restore --list` when that tool is installed;
* the **MeshCentral identity** (`mesh`: config, certificates, keys, main DB) is bundled in
  memory while the server runs, only when `OFFSITE_MESH_BACKUP=on` and after every other
  target, so its failure is its own row (see offsite_mesh.py and README.md);
* encryption uses the SAME reviewed envelope as `scripts/ops/com2_backup.py`
  (PADIEM-CBE1, AES-256-GCM; AAD binds the service and backup id). The key file
  stays on COM2 (0600) and is NEVER uploaded — a stolen bucket without the key
  is ciphertext;
* after every upload the payload and manifest are downloaded again and their
  SHA-256 compared with what was sent; any mismatch fails the run;
* retention keeps N daily and M weekly generations (defaults 7 / 4). Weekly
  copies reuse the daily ciphertext under a weekly name; the manifest still
  carries the daily backup id, which is what the AAD was bound to;
* restore downloads, verifies the hash, decrypts and, for the SQLite kinds, runs
  `PRAGMA integrity_check`; only then does it replace a target file (the previous file
  is kept beside it).

Per-service status is reported, not averaged. A service that is not installed
(no unit file and no source path) is `NOT_INSTALLED`: reported, never a failure.
A service that IS installed but has no backup, or one older than
`MAX_AGE_HOURS`, is `FAIL`. `UNKNOWN` is never a success. The run exits non-zero
when any service is `FAIL`/`UNKNOWN` or when nothing at all was uploaded, so one
absent queue can no longer stop the D1 generations from being protected.

Nothing here decides cost or retention policy beyond the reviewed env values,
and nothing talks to a database that is running: the runbook stops the service
first. The R2 token is a bucket-scoped Object Read & Write token supplied as
0600 files; it is not created by this tool.

The implementation lives beside this entry point in offsite_common.py,
offsite_store.py, offsite_sources.py, offsite_upload.py, offsite_recovery.py and
offsite_mesh.py.
Their names are re-exported here so importers keep the same module surface.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any, Callable

_MODULE_DIR = str(Path(__file__).resolve().parent)
if _MODULE_DIR not in sys.path:
    sys.path.insert(0, _MODULE_DIR)

from offsite_common import (  # noqa: E402
    BUCKET_ENV, DEFAULT_D1_MOUNT_ROOT, DEFAULT_GENERATIONS_DIR, DUMP_LIST_TIMEOUT,
    ENDPOINT_ENV, GENERATION_ID_FORMATS, GENERATION_OPS_ENV, GENERATIONS_DIR_ENV,
    KEY_FILE_ENV, KEY_ID_ENV, MAX_AGE_HOURS, MOUNT_ROOT_ENV, PREFIX, RETRY_ATTEMPTS,
    R2_DIR_ENV, RUNTIME_POINTER_ENV, STATE_DIR_ENV, STATUS_FAIL, STATUS_NOT_INSTALLED,
    STATUS_OK, STATUS_UNKNOWN, TOKEN_ID_FILE_ENV, TOKEN_SECRET_FILE_ENV, UNIT_DIRS,
    OffsiteError, SourceUnresolved, _now, _sha256,
)
from offsite_store import FileSystemR2, S3R2Store  # noqa: E402
from offsite_sources import (  # noqa: E402
    MESH_SERVICE, SERVICES, ServiceSource, _generation_captured, _import_generation_ops,
    _is_file_kind, _latest_backup, _load_generation_ops, _resolve_generation,
    _resolve_source, generations_dir, service_installed, unit_present,
)
from offsite_upload import _manifest_key, _upload_one, prune_prefix  # noqa: E402
from offsite_recovery import _rehearse_file, count_dump_items, dump_list  # noqa: E402
from offsite_mesh import bundle, mesh_enabled, rehearse_mesh, restore_mesh  # noqa: E402

__all__ = [
    "FileSystemR2", "S3R2Store", "main", "prune_prefix", "restore_generation",
    "rehearse", "run_outcome", "run_upload", "table_row_counts",
]


def _load_crypto():
    """The reviewed envelope helpers from scripts/ops/com2_backup.py."""

    explicit = os.environ.get("OFFSITE_CRYPTO_PATH", "").strip()
    candidates = []
    if explicit:
        candidates.append(Path(explicit))
    candidates.append(Path(__file__).resolve().parents[3] / "scripts" / "ops" / "com2_backup.py")
    candidates.append(Path("/opt/padiem/offsite-backup/com2_backup.py"))
    for path in candidates:
        if path.is_file():
            spec = importlib.util.spec_from_file_location("com2_backup_crypto", path)
            module = importlib.util.module_from_spec(spec)
            # dataclasses resolve their module by name; register before exec.
            sys.modules.setdefault("com2_backup_crypto", module)
            spec.loader.exec_module(module)
            return module
    raise OffsiteError("crypto_module_missing")


def _read_secret_file(path_text: str, *, label: str) -> str:
    path = Path(path_text)
    try:
        value = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise OffsiteError(f"{label}_unreadable") from exc
    if not value:
        raise OffsiteError(f"{label}_empty")
    return value


def load_key(env: dict[str, str], crypto) -> tuple[bytes, str]:
    raw = _read_secret_file(env.get(KEY_FILE_ENV, ""), label="key")
    key = crypto.parse_encryption_key(raw)
    key_id = str(env.get(KEY_ID_ENV, "")).strip() or crypto.validate_key_id(
        Path(env.get(KEY_FILE_ENV, "")).name.replace(".", "-")
    )
    crypto.validate_key_id(key_id)
    return key, key_id


def _store_from_env(env: dict[str, str]) -> Any:
    double = env.get(R2_DIR_ENV, "").strip()
    if double:
        return FileSystemR2(double)
    endpoint = env.get(ENDPOINT_ENV, "").strip()
    bucket = env.get(BUCKET_ENV, "").strip()
    if not endpoint or not bucket:
        raise OffsiteError("r2_config_missing")
    token_id = _read_secret_file(env.get(TOKEN_ID_FILE_ENV, ""), label="r2_token_id")
    token_secret = _read_secret_file(env.get(TOKEN_SECRET_FILE_ENV, ""), label="r2_token_secret")
    return S3R2Store(endpoint, bucket, token_id, token_secret)


def _default_services(env: dict[str, str]) -> list[str]:
    return [name for name in SERVICES if name != MESH_SERVICE or mesh_enabled(env)]


def _mesh_row(upload: Callable[..., dict[str, Any]]) -> dict[str, Any]:
    """The mesh target, whose every failure is one FAIL row and never the run's end."""
    source = SERVICES[MESH_SERVICE]
    directory = Path(source.default_dir)
    try:
        plaintext, evidence = bundle(directory)
        return upload(service=source.name, path=directory, evidence=evidence, plaintext=plaintext)
    except OffsiteError as exc:
        reason = str(exc)
    except Exception as exc:  # its message may quote what it was reading: the type is enough
        reason = f"mesh_{type(exc).__name__}"
    return {"service": source.name, "status": STATUS_FAIL, "reason": reason}


def run_upload(
    env: dict[str, str], *, services: list[str] | None = None, now: datetime | None = None,
    unit_dirs: tuple[str, ...] = UNIT_DIRS,
) -> list[dict[str, Any]]:
    """Every requested service is judged; the healthy ones are then uploaded.

    Classifying first is what lets one absent queue report its own status without
    deciding the fate of the D1 generations. A failure of *our* write (store, key,
    verification) still aborts the run, because then nothing stored is trustable.
    """
    requested = list(dict.fromkeys(services or _default_services(env)))
    unknown = [name for name in requested if name not in SERVICES]
    if unknown:
        raise OffsiteError("service_unknown:" + ",".join(unknown))
    if MESH_SERVICE in requested and not mesh_enabled(env):
        raise OffsiteError("mesh_backup_off")

    crypto = _load_crypto()
    key, key_id = load_key(env, crypto)
    store = _store_from_env(env)
    state_dir = Path(env.get(STATE_DIR_ENV, "/var/lib/padiem-offsite-backup"))
    state_dir.mkdir(parents=True, exist_ok=True)
    backup_id = (now or _now()).strftime("%Y%m%d")
    keep_daily = int(env.get("OFFSITE_RETENTION_DAILY", "7"))
    keep_weekly = int(env.get("OFFSITE_RETENTION_WEEKLY", "4"))

    generation: dict[str, Any] | None = None
    generation_error: SourceUnresolved | None = None
    if any(SERVICES[name].kind == "d1" and service_installed(SERVICES[name], env, unit_dirs=unit_dirs)
           for name in requested):
        try:
            generation = _resolve_generation(
                env, max_age_hours=MAX_AGE_HOURS, reference=now or _now()
            )
        except SourceUnresolved as exc:
            generation_error = exc
        except OffsiteError as exc:
            # The authority itself is not deployed. That is the two generation
            # targets' failure, reported as such — the SQLite services on the same
            # disk still get their copy off the machine.
            generation_error = SourceUnresolved(STATUS_FAIL, str(exc))

    rows: dict[str, dict[str, Any]] = {}
    ready: list[tuple[ServiceSource, Path, dict[str, Any]]] = []
    for name in requested:
        source = SERVICES[name]
        if source.kind == "mesh":
            continue  # after all the others, below
        if not service_installed(source, env, unit_dirs=unit_dirs):
            rows[name] = {
                "service": name, "status": STATUS_NOT_INSTALLED,
                "reason": "unit_and_path_absent" if source.kind != "d1" else "path_absent",
            }
            continue
        if source.kind == "d1" and generation_error is not None:
            rows[name] = {"service": name, "status": generation_error.status,
                          "reason": generation_error.reason}
            continue
        try:
            path, evidence = _resolve_source(
                source, env, generation=generation, max_age_hours=MAX_AGE_HOURS
            )
        except SourceUnresolved as exc:
            rows[name] = {"service": name, "status": exc.status, "reason": exc.reason}
            continue
        ready.append((source, path, evidence))

    upload = partial(
        _upload_one, store, crypto, key, key_id, backup_id=backup_id, state_dir=state_dir,
        now=now, keep_daily=keep_daily, keep_weekly=keep_weekly,
    )
    for source, path, evidence in ready:
        rows[source.name] = upload(service=source.name, path=path, evidence=evidence)
    if MESH_SERVICE in requested:
        rows[MESH_SERVICE] = _mesh_row(upload)
    return [rows[name] for name in requested]


def run_outcome(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """FAIL or UNKNOWN anywhere fails the run; a run that uploaded nothing is not a pass."""
    failed = sorted(r["service"] for r in rows if r["status"] in (STATUS_FAIL, STATUS_UNKNOWN))
    uploaded = [r["service"] for r in rows if r["status"] == STATUS_OK]
    if failed:
        return {"status": "FAIL", "failed": failed, "uploaded": len(uploaded)}
    if not uploaded:
        return {
            "status": "UNKNOWN", "failed": ["no_service_produced_a_backup"],
            "uploaded": 0,
        }
    return {"status": "PASS", "failed": [], "uploaded": len(uploaded)}


def table_row_counts(path: Path) -> dict[str, int]:
    """Per-table row counts of a SQLite file, read-only. Views are not tables."""
    counts: dict[str, int] = {}
    connection = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        names = [
            row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
        for name in names:
            quoted = '"' + name.replace('"', '""') + '"'
            counts[name] = connection.execute(
                f"SELECT COUNT(*) FROM {quoted}"
            ).fetchone()[0]
    finally:
        connection.close()
    return counts


def _verify_staged(staged: Path) -> tuple[str, int, int]:
    connection = sqlite3.connect(f"file:{staged.as_posix()}?mode=ro", uri=True)
    try:
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        connection.close()
    counts = table_row_counts(staged)
    return str(integrity), len(counts), sum(counts.values())


def restore_generation(
    env: dict[str, str], *, service: str, backup_id: str, weekly_week: str | None,
    target: Path | None, replace: bool,
) -> dict[str, Any]:
    crypto = _load_crypto()
    key, key_id = load_key(env, crypto)
    store = _store_from_env(env)
    folder = f"{PREFIX}/{service}/weekly/{weekly_week}.cbe1" if weekly_week else \
        f"{PREFIX}/{service}/daily/{backup_id}.cbe1"
    ciphertext = store.get(folder)
    manifest_bytes = store.get(_manifest_key(folder))
    if ciphertext is None or manifest_bytes is None:
        raise OffsiteError("restore_object_missing")
    manifest = json.loads(manifest_bytes)
    if _sha256(ciphertext) != manifest.get("ciphertext_sha256"):
        raise OffsiteError("restore_hash_mismatch")
    if manifest.get("key_id") != key_id:
        raise OffsiteError("restore_key_id_mismatch")
    plaintext, _used_key = crypto.decrypt_payload(
        ciphertext, key, service, manifest["backup_id"], expected_key_id=key_id,
    )
    if _sha256(plaintext) != manifest.get("plaintext_sha256"):
        raise OffsiteError("restore_plaintext_mismatch")
    if SERVICES[service].kind == "mesh":
        # Never staged: a plaintext bundle of server keys must not be left on this disk.
        return restore_mesh(plaintext, manifest, target=target, replace=replace)

    staging = Path(env.get(STATE_DIR_ENV, "/var/lib/padiem-offsite-backup")) / "restore"
    staging.mkdir(parents=True, exist_ok=True)
    # The file kind is opaque here: the hashes above are its whole check, so it is never
    # opened as SQLite. The SQLite kinds keep their integrity gate.
    file_kind = _is_file_kind(service)
    suffix = "bin" if file_kind else "sqlite3"
    staged = staging / f"{service}-{manifest['backup_id']}.{suffix}"
    staged.write_bytes(plaintext)
    os.chmod(staged, 0o600)
    counts: dict[str, Any] = {"check": "sha256"}
    if not file_kind:
        integrity, tables, rows = _verify_staged(staged)
        if integrity != "ok":
            raise OffsiteError("restore_integrity_failed")
        counts = {"tables": int(tables), "rows": int(rows), "check": "sqlite_integrity"}
    replaced = False
    if replace:
        if target is None:
            raise OffsiteError("restore_target_required")
        if target.is_file():
            backup = target.with_name(f"{target.name}.pre-restore-{_now():%Y%m%dT%H%M%SZ}")
            target.replace(backup)
        target.write_bytes(staged.read_bytes())
        os.chmod(target, 0o600)
        replaced = True
    return {
        "service": service, "backup_id": manifest["backup_id"],
        "bytes": len(plaintext),
        "source_file": manifest.get("source_file"), "generation": manifest.get("generation"),
        "plaintext_sha256": manifest.get("plaintext_sha256"),
        "staged": str(staged), "replaced": replaced, **counts,
    }


def rehearse(env: dict[str, str], *, service: str, now: datetime | None = None) -> dict[str, Any]:
    """Upload one real source, bring it back, and prove what came back is that file.

    Local double only: the rehearsal must never be the reason a production bucket
    gains an object, so `OFFSITE_R2_DIR` (the directory-backed store) is required.
    """
    if not env.get(R2_DIR_ENV, "").strip():
        raise OffsiteError("rehearse_requires_local_bucket")
    source = SERVICES[service]
    if source.kind == "mesh":
        row = run_upload(env, services=[service], now=now)[0]
        if row["status"] != STATUS_OK:
            raise OffsiteError(f"rehearse_upload_{row['status'].lower()}:{row.get('reason')}")
        return rehearse_mesh(row, restore_generation(
            env, service=service, backup_id=row["backup_id"], weekly_week=None,
            target=None, replace=False,
        ))
    generation = (
        _resolve_generation(
            env, max_age_hours=MAX_AGE_HOURS, reference=now or _now()
        )
        if source.kind == "d1"
        else None
    )
    path, evidence = _resolve_source(
        source, env, generation=generation, max_age_hours=MAX_AGE_HOURS
    )
    rows = run_upload(env, services=[service], now=now)
    row = rows[0]
    if row["status"] != STATUS_OK:
        raise OffsiteError(f"rehearse_upload_{row['status'].lower()}:{row.get('reason')}")
    restored = restore_generation(
        env, service=service, backup_id=row["backup_id"], weekly_week=None,
        target=None, replace=False,
    )
    if source.kind == "file":
        return _rehearse_file(path, evidence, row, restored)
    source_counts = table_row_counts(path)
    restored_counts = table_row_counts(Path(restored["staged"]))
    source_sha = _sha256(path.read_bytes())
    if restored_counts != source_counts:
        difference = {
            name: (source_counts.get(name), restored_counts.get(name))
            for name in set(source_counts) | set(restored_counts)
            if source_counts.get(name) != restored_counts.get(name)
        }
        raise OffsiteError(f"rehearse_rows_mismatch:{sorted(difference)}")
    if restored["plaintext_sha256"] != source_sha:
        raise OffsiteError("rehearse_source_sha_mismatch")
    return {
        "service": service, "backup_id": row["backup_id"], "source_file": evidence["source_file"],
        "generation": evidence.get("generation"), "bytes": row["bytes"],
        "tables": len(source_counts), "rows": sum(source_counts.values()),
        "integrity": "ok", "plaintext_sha256": source_sha,
        "staged": restored["staged"],
    }


def _format_row(row: dict[str, Any]) -> str:
    parts = [f"OFFSITE_SERVICE={row['service']}", f"STATUS={row['status']}"]
    for label, field in (
        ("REASON", "reason"), ("BACKUP", "backup_id"), ("SOURCE", "source_file"),
        ("GENERATION", "generation"), ("BYTES", "bytes"), ("SHA256", "ciphertext_sha256"),
        ("DAILY_PRUNED", "daily_pruned"), ("WEEKLY_PRUNED", "weekly_pruned"),
    ):
        value = row.get(field)
        if value is not None:
            parts.append(f"{label}={value}")
    return " ".join(parts)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    names = sorted(SERVICES)

    upload = sub.add_parser("upload")
    upload.add_argument("--service", action="append", choices=names)

    restore = sub.add_parser("restore")
    restore.add_argument("--service", required=True, choices=names)
    restore.add_argument("--date", default="")
    restore.add_argument("--weekly", default="")
    restore.add_argument("--target", default="")
    restore.add_argument("--replace", action="store_true")

    listing = sub.add_parser("list")
    listing.add_argument("--service", required=True, choices=names)

    # Local double only: prove a stored generation can be brought back and read.
    rehearsal = sub.add_parser("rehearse")
    rehearsal.add_argument("--service", required=True, choices=names)

    args = parser.parse_args(argv)
    env = dict(os.environ)
    try:
        if args.command == "upload":
            rows = run_upload(env, services=args.service)
            for row in rows:
                print(_format_row(row))
            outcome = run_outcome(rows)
            failed = ",".join(outcome["failed"]) or "-"
            print(
                f"OFFSITE_RUN={outcome['status']} UPLOADED={outcome['uploaded']} FAILED={failed}"
            )
            return 0 if outcome["status"] == "PASS" else 3
        if args.command == "restore":
            if not args.date and not args.weekly:
                raise OffsiteError("restore_date_or_weekly_required")
            result = restore_generation(
                env, service=args.service, backup_id=args.date,
                weekly_week=args.weekly or None,
                target=Path(args.target) if args.target else None,
                replace=args.replace,
            )
            if args.service == MESH_SERVICE:
                print(
                    "OFFSITE_RESTORE=PASS service={service} backup={backup_id} bytes={bytes} "
                    "check={check} files={files} target={target}".format(**result)
                )
            elif _is_file_kind(args.service):
                print(
                    "OFFSITE_RESTORE=PASS service={service} backup={backup_id} bytes={bytes} "
                    "check={check} replaced={replaced} staged={staged}".format(**result)
                )
            else:
                print(
                    "OFFSITE_RESTORE=PASS service={service} backup={backup_id} bytes={bytes} "
                    "tables={tables} rows={rows} replaced={replaced} staged={staged}".format(**result)
                )
            return 0
        if args.command == "rehearse":
            result = rehearse(env, service=args.service)
            if args.service == MESH_SERVICE:
                print(
                    "OFFSITE_REHEARSAL=PASS service={service} backup={backup_id} "
                    "source={source_file} bytes={bytes} files={files} sha256={sha256}".format(**result)
                )
            elif _is_file_kind(args.service):
                listed = f"DUMP_LIST={result['dump_list']}"
                if result["dump_list"] == "PASS":
                    listed += f" DUMP_ITEMS={result['dump_items']}"
                print(
                    "OFFSITE_REHEARSAL=PASS service={service} backup={backup_id} "
                    "source={source_file} bytes={bytes} sha256={sha256} {listed} "
                    "staged={staged}".format(listed=listed, **result)
                )
            else:
                print(
                    "OFFSITE_REHEARSAL=PASS service={service} backup={backup_id} "
                    "source={source_file} generation={generation} bytes={bytes} tables={tables} "
                    "rows={rows} integrity={integrity} sha256={plaintext_sha256} "
                    "staged={staged}".format(**result)
                )
            return 0
        if args.command == "list":
            store = _store_from_env(env)
            for prefix in (f"{PREFIX}/{args.service}/daily/", f"{PREFIX}/{args.service}/weekly/"):
                for key, size in store.list(prefix):
                    print(f"OFFSITE_OBJECT={key} BYTES={size}")
            return 0
    except OffsiteError as exc:
        print(f"OFFSITE_FAILED reason={exc}")
        return 3
    except SourceUnresolved as exc:
        print(f"OFFSITE_FAILED reason={exc.reason}")
        return 3
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
