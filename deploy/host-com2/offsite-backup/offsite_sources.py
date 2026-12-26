"""Finding a backupable source: the service table, installed checks and generations."""
from __future__ import annotations

import importlib.util
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NamedTuple

from offsite_common import (
    GENERATION_ID_FORMATS, GENERATION_OPS_ENV, GENERATIONS_DIR_ENV, MOUNT_ROOT_ENV,
    RUNTIME_POINTER_ENV, STATUS_FAIL, STATUS_UNKNOWN, UNIT_DIRS,
    DEFAULT_D1_MOUNT_ROOT, DEFAULT_GENERATIONS_DIR,
    OffsiteError, SourceUnresolved,
)


class ServiceSource(NamedTuple):
    """Where one service's backupable SQLite lives, and how to tell it exists."""

    name: str
    # "glob": newest SQLite copy, "file": newest file as-is, "d1": generation,
    # "mesh": live files bundled in memory (offsite_mesh.py)
    kind: str
    dir_env: str = ""
    default_dir: str = ""
    pattern: str = ""
    label: str = ""  # d1 generations only: the seed name inside the generation
    units: tuple[str, ...] = ()  # systemd unit names that mean "installed on this host"


MESH_SERVICE = "mesh"

SERVICES: dict[str, ServiceSource] = {
    "queue": ServiceSource(
        "queue", "glob",
        "OFFSITE_QUEUE_BACKUP_DIR", "/opt/padiem/backups/mesh-queue", "queue-*.sqlite",
        units=("padiem-mesh-queue.service", "padiem-mesh-queue-backup.service"),
    ),
    "chat": ServiceSource(
        "chat", "glob",
        "OFFSITE_CHAT_BACKUP_DIR", "/mnt/d/padiem/chat-com2/backups", "chat-*.sqlite3",
        units=("padiem-chat-com2.service", "padiem-chat-com2-backup.service"),
    ),
    "broker": ServiceSource(
        "broker", "glob",
        "OFFSITE_BROKER_BACKUP_DIR", "/mnt/d/padiem/broker/backups", "broker-*.sqlite3",
        units=("padiem-broker.service", "padiem-broker-backup.service"),
    ),
    # #9378: the lovetree DB dump. Its newest file is carried as it is; nothing opens it.
    "lovetree-db": ServiceSource(
        "lovetree-db", "file",
        "OFFSITE_LOVETREE_BACKUP_DIR", "/opt/padiem/lovetree-api/backups/daily", "lovetree-*.dump",
        units=("lovetree-api.service",),
    ),
    # The D1 pair is the data the COM2 disk holds nowhere else. Windows paths are
    # read through /mnt/<drive>, and only ever read.
    "d1-chat": ServiceSource("d1-chat", "d1", label="chat"),
    "d1-engine": ServiceSource("d1-engine", "d1", label="engine"),
    # The MeshCentral identity (config, certificates, keys, main DB). Only judged when
    # OFFSITE_MESH_BACKUP=on, and always after every other target.
    MESH_SERVICE: ServiceSource(MESH_SERVICE, "mesh", default_dir="/opt/padiem/meshcentral-data"),
}


def _is_file_kind(service: str) -> bool:
    source = SERVICES.get(service)
    return source is not None and source.kind == "file"


def _latest_backup(directory: str, pattern: str, *, max_age_hours: int) -> Path:
    base = Path(directory)
    candidates = sorted(
        (p for p in base.glob(pattern) if p.is_file()), key=lambda p: p.stat().st_mtime
    )
    if not candidates:
        raise OffsiteError(f"backup_missing:{base.name}")
    newest = candidates[-1]
    age = time.time() - newest.stat().st_mtime
    if age > max_age_hours * 3600:
        raise OffsiteError("backup_stale")
    return newest


def unit_present(names: tuple[str, ...], unit_dirs: tuple[str, ...] = UNIT_DIRS) -> bool:
    """True when systemd knows a unit of this name on this host."""
    for directory in unit_dirs:
        for name in names:
            if Path(directory, name).is_file():
                return True
    return False


def service_installed(
    source: ServiceSource, env: dict[str, str], *, unit_dirs: tuple[str, ...] = UNIT_DIRS
) -> bool:
    """Installed means this host has the service or its data location at all."""
    if source.kind == "d1":
        mount = env.get(MOUNT_ROOT_ENV, "").strip() or DEFAULT_D1_MOUNT_ROOT
        return bool(mount) and Path(mount).is_dir()
    directory = env.get(source.dir_env, "").strip() or source.default_dir
    return (bool(directory) and Path(directory).is_dir()) or unit_present(
        source.units, unit_dirs
    )


def generations_dir(env: dict[str, str]) -> Path:
    return Path(env.get(GENERATIONS_DIR_ENV, "").strip() or DEFAULT_GENERATIONS_DIR)


def _load_generation_ops(env: dict[str, str]):
    """The reviewed generation authority: scripts/ops/com2_backup_schedule.py.

    It re-hashes every seed against the published pointer before returning it, so
    a half-published generation cannot be handed to this tool as a backup source.
    """

    explicit = env.get(GENERATION_OPS_ENV, "").strip()
    if explicit:
        # An operator named the authority; if that file is not there, saying so is
        # the answer. Falling back to a different copy would hide a bad install.
        path = Path(explicit)
        if not path.is_file():
            raise OffsiteError("generation_ops_missing")
        return _import_generation_ops(path)
    for path in (
        Path(__file__).resolve().parents[3] / "scripts" / "ops" / "com2_backup_schedule.py",
        Path("/opt/padiem/offsite-backup/com2_backup_schedule.py"),
    ):
        if path.is_file():
            return _import_generation_ops(path)
    raise OffsiteError("generation_ops_missing")


def _import_generation_ops(path: Path):
    spec = importlib.util.spec_from_file_location("com2_backup_schedule_ops", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("com2_backup_schedule_ops", module)
    spec.loader.exec_module(module)
    return module


def _generation_captured(generation: str) -> datetime | None:
    for fmt in GENERATION_ID_FORMATS:
        try:
            return datetime.strptime(generation, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _resolve_generation(
    env: dict[str, str], *, max_age_hours: int, reference: datetime
) -> dict[str, Any]:
    """The published D1 generation, verified once and shared by both labels."""

    root = generations_dir(env)
    pointer = env.get(RUNTIME_POINTER_ENV, "").strip()
    ops = _load_generation_ops(env)
    # Only generations_dir steers the resolver; endpoint and key_id belong to the
    # schedule tool's own upload path, which this call never reaches.
    config = ops.BackupConfig(
        endpoint="offsite-resolve-only",
        key_id="offsite-resolve-only",
        generations_dir=root,
        generation_pointer=Path(pointer) if pointer else None,
    )
    try:
        resolved = ops.resolve_generation(config)
    except Exception as exc:  # the authority's own failure codes are the contract
        raise SourceUnresolved(STATUS_FAIL, f"generation:{exc}") from None
    if not isinstance(resolved, dict):
        raise SourceUnresolved(STATUS_FAIL, "generation:generation_config_incomplete")
    generation = str(resolved.get("generation") or "")
    captured = _generation_captured(generation)
    if captured is None:
        # A generation whose id is not an instant cannot be judged for freshness.
        raise SourceUnresolved(STATUS_UNKNOWN, f"generation_capture_unparsable:{generation}")
    age_hours = (reference - captured).total_seconds() / 3600
    if age_hours > max_age_hours:
        raise SourceUnresolved(STATUS_FAIL, f"generation_stale:{round(age_hours)}h")
    return {
        "generation": generation,
        "captured_utc": captured.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "snapshot": Path(resolved["snapshot"]),
        "databases": resolved["databases"],
    }


def _resolve_source(
    source: ServiceSource, env: dict[str, str], *, generation: dict[str, Any] | None,
    max_age_hours: int,
) -> tuple[Path, dict[str, Any]]:
    """Name the file this service's backup must carry, or raise SourceUnresolved."""
    if source.kind in ("glob", "file"):
        directory = env.get(source.dir_env, "").strip() or source.default_dir
        try:
            path = _latest_backup(directory, source.pattern, max_age_hours=max_age_hours)
        except OffsiteError as exc:
            raise SourceUnresolved(STATUS_FAIL, str(exc)) from None
        return path, {"source_file": path.name}
    if generation is None:
        raise SourceUnresolved(STATUS_UNKNOWN, "generation_unresolved")
    record = generation["databases"].get(source.label)
    if not isinstance(record, dict):
        raise SourceUnresolved(STATUS_FAIL, f"generation_{source.label}_missing")
    path = generation["snapshot"] / record["file"]
    if not path.is_file():
        raise SourceUnresolved(STATUS_FAIL, f"generation_{source.label}_missing")
    return path, {
        "source_file": record["file"],
        "generation": generation["generation"],
        "captured_utc": generation["captured_utc"],
        "database": record["database"],
    }
