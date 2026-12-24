"""Durable, private, one-shot input for a queued PC shell."""
from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
import re
import time

from app.oracle_mesh_shell_input import shell_input_ref, valid_shell_input_url
from app.history import _now_iso
from padiem_ai_core.output_store import _sync_directory, exclusive_file_lock, write_output_state

SHELL_INPUT_METHODS = frozenset({"deposit_shell_input", "take_shell_input", "discard_shell_input"})
_REF = re.compile(r"[0-9a-f]{32}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_ADMISSION_GRACE_SECONDS = 3600


class PcShellInputStore:
    def __init__(self, directory, *, db):
        self.directory = Path(directory)
        self.db = db
        self._next_prune = 0.0

    def _path(self, ref, scope):
        if (isinstance(ref, str) and _REF.fullmatch(ref)
                and isinstance(scope, str) and _DIGEST.fullmatch(scope)):
            return self.directory / f"{scope}-{ref}.json"
        return None

    def _locked(self, operation, *args):
        with exclusive_file_lock(self.directory / ".lock"):
            return operation(*args)

    def _remove(self, path):
        if path.is_file():
            path.unlink()
            _sync_directory(self.directory)

    def _write(self, path, record):
        if path.exists():
            return False
        write_output_state(path, record)
        return True

    def _read(self, path):
        try:
            with path.open(encoding="utf-8") as stream:
                return json.load(stream)
        except FileNotFoundError:
            return None

    def _take(self, path, command_text):
        record = self._read(path)
        if not isinstance(record, dict) or record.get("marker") != command_text:
            return None
        marker = shell_input_ref(command_text)
        material = record.get("material")
        if not isinstance(material, str) or hashlib.sha256(material.encode("utf-8")).hexdigest() != marker.digest:
            self._remove(path)
            return None
        self._remove(path)
        return material

    async def deposit_shell_input(self, *, ref, scope, marker, material, callback_url):
        path = self._path(ref, scope)
        parsed = shell_input_ref(marker)
        if (path is None or parsed is None or (parsed.ref, parsed.scope) != (ref, scope)
                or not isinstance(material, str) or not material
                or not valid_shell_input_url(callback_url)
                or hashlib.sha256(material.encode("utf-8")).hexdigest() != parsed.digest):
            raise ValueError("invalid shell input reference")
        return await asyncio.to_thread(
            self._locked, self._write, path,
            {"marker": marker, "material": material, "callback_url": callback_url},
        )

    async def take_shell_input(self, *, ref, scope, dispatch_id, nonce_sha256):
        path = self._path(ref, scope)
        if path is None or not isinstance(nonce_sha256, str) or not _DIGEST.fullmatch(nonce_sha256):
            return None
        row = await self.db.prepare(
            "SELECT command_text FROM oracle_mesh_dispatch "
            "WHERE dispatch_id=? AND kind='command' AND state='pending' AND nonce_sha256=? "
            "AND claimed_until>? AND COALESCE(termination,'')<>'cancelled'"
        ).bind(dispatch_id, nonce_sha256, _now_iso()).first()
        marker = shell_input_ref(row["command_text"]) if row is not None else None
        if marker is None or (marker.ref, marker.scope) != (ref, scope):
            return None
        return await asyncio.to_thread(self._locked, self._take, path, marker.marker())

    async def material_for_helper(self, command_text):
        """The bytes a PC helper asks for piece by piece; they stay until the job is over (#9124)."""
        marker = shell_input_ref(command_text)
        path = self._path(marker.ref, marker.scope) if marker is not None else None
        record = await asyncio.to_thread(self._read, path) if path is not None else None
        material = record.get("material") if isinstance(record, dict) and record.get("marker") == command_text else None
        data = material.encode("utf-8") if isinstance(material, str) else b""
        return data if marker is not None and hashlib.sha256(data).hexdigest() == marker.digest else None

    async def discard_shell_input(self, *, ref, scope):
        path = self._path(ref, scope)
        if path is not None and self.directory.is_dir():
            await asyncio.to_thread(self._locked, self._remove, path)

    async def callback_url(self, *, ref, scope):
        path = self._path(ref, scope)
        record = await asyncio.to_thread(self._read, path) if path is not None else None
        if isinstance(record, dict) and valid_shell_input_url(record.get("callback_url")):
            return record["callback_url"]
        return None

    def _cleanup_candidates(self, cutoff, settled):
        for path in self.directory.glob("*.json*"):
            try:
                old = path.stat().st_mtime <= cutoff
                if not old and (not settled or path.suffix != ".json"):
                    continue
                record = self._read(path)
                marker = record.get("marker") if isinstance(record, dict) else None
                yield path, marker, old
            except FileNotFoundError:
                continue
            except ValueError:
                yield path, None, old

    async def prune_abandoned(self, *, settled=False):
        now = time.time()
        if not settled and now < self._next_prune:
            return
        self._next_prune = now + 60
        cutoff = now - _ADMISSION_GRACE_SECONDS
        files = await asyncio.to_thread(lambda: list(self._cleanup_candidates(cutoff, settled)))
        for path, marker, old in files:
            row = None
            if marker is not None and path.suffix == ".json":
                row = await self.db.prepare(
                    "SELECT state, termination FROM oracle_mesh_dispatch "
                    "WHERE command_text=? AND kind='command'"
                ).bind(marker).first()
            abandoned = row is None and old
            finished = row is not None and (row["state"] != "pending" or row["termination"] == "cancelled")
            if abandoned or finished:
                await asyncio.to_thread(self._locked, self._remove, path)

    async def discard_command(self, command_text):
        marker = shell_input_ref(command_text)
        if marker is not None:
            await self.discard_shell_input(ref=marker.ref, scope=marker.scope)
