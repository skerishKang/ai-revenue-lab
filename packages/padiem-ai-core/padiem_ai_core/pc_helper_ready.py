"""The user-session helper readiness wire shared by the PC agent lane and the Mesh queue.

#7987: a linked PC can be connected while a user-mode command cannot run on it,
because the user-session helper is not installed, no one is signed in to
Windows, or the helper is not listening. The executor observes five facts
about that from inside the already authenticated Mesh agent and forwards them
on the existing channel. This module is the whole shape of what may travel.

The shape is closed on purpose. Four values are a boolean or ``None`` ("could
not be read"), and one is the first twelve hex digits of the installed helper
build's SHA-256 or ``None``. There is no free text, so a user name, a path, a
device identity or a secret has nowhere to ride. Optional #8192 fields carry the public artifact SHA-256, bounded release label and UTC Mesh build timestamp. Ownership and receipt time
are supplied by the queue, never here, and readiness is display evidence only:
it neither grants nor blocks a PC command.
"""
from __future__ import annotations

import re
from typing import Any

HELPER_READY_FLAGS = ("task_present", "install_dir_present", "pipe_open", "interactive_session")
HELPER_READY_KEYS = frozenset({*HELPER_READY_FLAGS, "helper_build"})
_BUILD = re.compile(r"[0-9a-f]{12}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_AGENT_VERSION = re.compile(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z")
_RELEASE = re.compile(r"[0-9][0-9A-Za-z._-]{0,63}")
HELPER_UPDATE_RESULTS = frozenset({"current", "pending", "success", "hash_mismatch", "signature_mismatch",
                                   "manifest_rejected", "download_failed", "deferred", "rollback", "registration_failed", "available",
                                   # #9293: a recorded hash that was not the installed file was repaired / repair stopped after repeats.
                                   "drift_repaired", "drift_repair_limited",
                                   # #8961: the run stopped at a named stage (replace, restart, ...) and said so in the
                                   # install record (HELPER_FAILED_STEPS and is_failed_error below).
                                   "run_failed"})
#: #8961: the stage a ``run_failed`` run stopped at, in the updater's own fixed words.
HELPER_FAILED_STEPS = frozenset({"run", "status", "manifest", "download", "hash", "replace"})
#: Why it stopped: one lowercase word, the only shape the updater writes (any other message becomes
#: ``unexpected`` on the PC). It is not a closed list, so an updater newer than the server is still heard.
_FAILED_ERROR = re.compile(r"[a-z_]{1,60}")
#: Who observed the PC, when it was not the executor. The server writes it; no reporter may.
REPORTED_BY_HELPER = "helper"
REGISTRATION_ERRORS = frozenset({"updater_running", "excluded_computer", "missing_fixed_source",
                                 "invalid_install_record", "installed_digest_mismatch", "task_registration_failed",
                                 "task_registration_timeout", "task_process_start_failed", "version_unavailable"})
#: #7978 PR-B: share units the signed-in user's session can see. Each entry is one
#: share unit (``\\server\share``), optionally under the letter the user mapped it
#: to (``Z:=\\server\share``). Names only: no credential, folder listing or local
#: path has a shape here, so none can ride this field.
_MAX_SHARE_CANDIDATES = 8  # tier-limit-keep: 3 the report may name at most this many share units
_SHARE_CANDIDATE_MAX_CHARS = 200  # tier-limit-keep: 3 one server\share value, no free text
_SHARE_CANDIDATE_PATH_MAX_CHARS = 512  # tier-limit-keep: 3 the same bound a stored root path has
_SHARE_LETTER = re.compile(r"[A-Za-z]:")
HELPER_READY_OPTIONAL_KEYS = frozenset({"helper_sha256", "helper_version", "mesh_agent_version", "share_candidates",
                                      "update_result", "update_registration_error", "auto_update", "update_target_sha256",
                                      "helper_status_present", "updater_source_present", "updater_source_sha256", "updater_task_present",
                                      # #8359 F7: the SYSTEM self-heal watcher task (#8193) is observed like the updater task.
                                      "self_heal_task_present", "helper_install_ref_sha256",
                                      "parser_sha256", "release_manifest_sha256",
                                      # #9293: both hashes of a drift repair (the file that was replaced, the official file now installed).
                                      "drift_old_sha256", "drift_new_sha256",
                                      # #9124: the PC observed the SYSTEM job runner's installed bundle. Only
                                      # `True` is sent; anything else, or no key, means "not observed" (unsupported).
                                      "system_helper_present",
                                      "update_failed_step", "update_failed_error",
                                      # A helper's own word for a record that is there but tells no installation. An
                                      # outside observer says the same with ``helper_status_present`` and no digest.
                                      "install_record_broken", "reported_by"})
#: What only an observer outside the helper can say, or only the server may write.
_NOT_THE_HELPERS_WORD = frozenset({"mesh_agent_version", "self_heal_task_present", "system_helper_present",
                                   "reported_by"})


class HelperReadyError(ValueError):
    """Malformed readiness; messages never contain a reported value."""


def is_failed_error(value: Any) -> bool:
    """Whether this is a reason word an updater can have written."""
    return isinstance(value, str) and _FAILED_ERROR.fullmatch(value) is not None


def install_record_state(state: Any) -> str:
    """What a report says about the install record, the same word whoever looked at the PC.

    ``installed``, ``broken`` (it is there but tells no installation), ``missing``, or ``unknown``.
    """
    state = state if isinstance(state, dict) else {}
    if state.get("helper_sha256") or state.get("helper_build"):
        return "installed"
    if state.get("install_record_broken") is True or state.get("helper_status_present") is True:
        return "broken"
    return "missing" if state.get("helper_status_present") is False else "unknown"


def share_candidate(value: Any) -> dict[str, Any] | None:
    r"""One reported share unit in the one spelling the grant stores (#7978 PR-B).

    ``\\server\share`` becomes ``//server/share``; a mapped letter is kept beside
    it as ``mapped_drive`` and never replaces the share address, because the
    scope is judged on the share, not on the letter. Anything that is not a
    share unit - a bare server, a relative path, a folder outside a share - is
    ``None``. No credential, user name or file path has a shape here.

    The canonical dict this function returns is accepted too, unchanged: the door
    validates the wire once and the store re-validates the very dict the first
    validation produced, so a report that passed the door must pass the store as
    well. A canonical dict refused here cost every report that carried share
    units a 503 and kept the PC's row stale (261202 운영).
    """
    if isinstance(value, dict):
        if set(value) != {"path", "mapped_drive", "label"}:
            return None
        mapped, label, path = value["mapped_drive"], value["label"], value["path"]
        if not isinstance(path, str) or (mapped is not None and not isinstance(mapped, str)):
            return None
        rebuilt = share_candidate(path if not isinstance(mapped, str) or not mapped
                                  else f"{mapped}={path}")
        if rebuilt is None or rebuilt.get("label") != label:
            return None
        return rebuilt
    if not isinstance(value, str):
        return None
    text = value.strip()
    if (not text or len(text) > _SHARE_CANDIDATE_MAX_CHARS
            or any(ord(ch) < 32 or ord(ch) == 0x7F for ch in text)
            or "*" in text or "?" in text):
        return None
    mapped = None
    if not (text.startswith("\\\\") or text.startswith("//")):
        drive, marker, remainder = text.partition("=")
        if not marker or _SHARE_LETTER.fullmatch(drive.strip()) is None:
            return None
        mapped = drive.strip().upper()
        text = remainder.strip()
    path = text.replace("\\", "/")
    if not path.startswith("//"):
        return None
    path = "//" + path[2:].replace("//", "/").lstrip("/").rstrip("/")
    parts = [part for part in path[2:].split("/") if part]
    if len(parts) < 2 or len(path) > _SHARE_CANDIDATE_PATH_MAX_CHARS:
        return None
    if any(part in {".", ".."} for part in parts):
        return None
    # The approval unit is the share, so a report that names a folder inside one
    # names its share. A host is a name, never a credential: no user:pass@host.
    host, share = parts[0], parts[1]
    if ":" in host or "@" in host or ":" in share:
        return None
    unit = "//" + host + "/" + share
    return {"path": unit, "mapped_drive": mapped, "label": share}


def validate_share_candidates(value: Any) -> list[dict[str, Any]]:
    """The share units one report may carry, deduplicated by share address.

    A report that names any entry that is not a share unit is refused whole, the
    same way every other optional field is: the reporter must not be able to
    smuggle free text in beside a valid share. The same share under two letters
    is one candidate, and the first letter seen is kept as the hint.
    """
    if not isinstance(value, (list, tuple)) or len(value) > _MAX_SHARE_CANDIDATES:
        raise HelperReadyError("invalid share candidates")
    kept: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in value:
        candidate = share_candidate(entry)
        if candidate is None:
            raise HelperReadyError("invalid share candidate")
        if candidate["path"].casefold() in seen:
            continue
        seen.add(candidate["path"].casefold())
        kept.append(candidate)
    return kept


def validate_mesh_agent_version(value: Any) -> str | None:
    """The one bounded UTC build timestamp, or ``None`` when it is not that.

    #8634: the server-side node read and the wire validator now share this
    single grammar. It reports no value on failure; callers decide which
    value-free reason code to log.
    """
    if isinstance(value, str) and _AGENT_VERSION.fullmatch(value) is not None:
        return value
    return None


def validate_helper_ready(value: Any) -> dict[str, Any]:
    """Validate and return a fresh, stable observation suitable for comparison."""
    if (not isinstance(value, dict) or not HELPER_READY_KEYS <= set(value)
            or set(value) - HELPER_READY_KEYS - HELPER_READY_OPTIONAL_KEYS):
        raise HelperReadyError("invalid helper readiness fields")
    result: dict[str, Any] = {}
    for key in HELPER_READY_FLAGS:
        flag = value[key]
        if flag is not None and type(flag) is not bool:
            raise HelperReadyError("invalid helper readiness flag")
        result[key] = flag
    build = value["helper_build"]
    if build is not None and (not isinstance(build, str) or _BUILD.fullmatch(build) is None):
        raise HelperReadyError("invalid helper build")
    result["helper_build"] = build
    if "helper_sha256" in value:
        sha = value["helper_sha256"]
        if sha is not None and (not isinstance(sha, str) or _SHA256.fullmatch(sha) is None
                                or sha[:12] != build):
            raise HelperReadyError("invalid helper digest")
        result["helper_sha256"] = sha
    if "helper_version" in value:
        release = value["helper_version"]
        if release is not None and (not isinstance(release, str) or _RELEASE.fullmatch(release) is None
                                    or result.get("helper_sha256") is None):
            raise HelperReadyError("invalid helper release")
        result["helper_version"] = release
    if "mesh_agent_version" in value:
        version = value["mesh_agent_version"]
        if version is not None and validate_mesh_agent_version(version) is None:
            raise HelperReadyError("invalid Mesh Agent version")
        result["mesh_agent_version"] = version
    if "update_result" in value:
        update = value["update_result"]
        if not isinstance(update, str) or update not in HELPER_UPDATE_RESULTS:
            raise HelperReadyError("invalid helper update result")
        result["update_result"] = update
    if "update_target_sha256" in value:
        target = value["update_target_sha256"]
        if not isinstance(target, str) or _SHA256.fullmatch(target) is None:
            raise HelperReadyError("invalid target release digest")
        result["update_target_sha256"] = target
    if "update_failed_step" in value:
        step = value["update_failed_step"]
        if (result.get("update_result") != "run_failed" or not isinstance(step, str)
                or step not in HELPER_FAILED_STEPS):
            raise HelperReadyError("invalid helper update stage")
        result["update_failed_step"] = step
    if "update_failed_error" in value:
        if result.get("update_result") != "run_failed" or not is_failed_error(value["update_failed_error"]):
            raise HelperReadyError("invalid helper update error")
        result["update_failed_error"] = value["update_failed_error"]
    if "install_record_broken" in value:
        if value["install_record_broken"] is not True or result.get("helper_sha256"):
            raise HelperReadyError("invalid helper install record")
        result["install_record_broken"] = True
    if "reported_by" in value:
        if value["reported_by"] != REPORTED_BY_HELPER:
            raise HelperReadyError("invalid helper report source")
        result["reported_by"] = REPORTED_BY_HELPER
    for key in ("drift_old_sha256", "drift_new_sha256"):
        if key in value:
            digest = value[key]
            if (not isinstance(digest, str) or _SHA256.fullmatch(digest) is None
                    or value.get("update_result") != "drift_repaired"):
                raise HelperReadyError("invalid drift digest")
            result[key] = digest
    for key in ("helper_status_present", "updater_source_present", "updater_task_present",
                "self_heal_task_present"):
        if key in value:
            if type(value[key]) is not bool:
                raise HelperReadyError("invalid updater observation")
            result[key] = value[key]
    if "updater_source_sha256" in value:
        digest = value["updater_source_sha256"]
        if (not isinstance(digest, str) or _SHA256.fullmatch(digest) is None
                or result.get("updater_source_present") is not True):
            raise HelperReadyError("invalid updater source digest")
        result["updater_source_sha256"] = digest
    if "helper_install_ref_sha256" in value:
        ref = value["helper_install_ref_sha256"]
        if (not isinstance(ref, str) or _SHA256.fullmatch(ref) is None
                or not result.get("helper_sha256") or result.get("helper_status_present") is not True):
            raise HelperReadyError("invalid helper install reference")
        result["helper_install_ref_sha256"] = ref
    for key in ("parser_sha256", "release_manifest_sha256"):
        if key not in value:
            continue
        digest = value[key]
        if (not isinstance(digest, str) or _SHA256.fullmatch(digest) is None
                or not result.get("helper_sha256") or result.get("helper_status_present") is not True):
            raise HelperReadyError("invalid parser digest")
        result[key] = digest
    if "auto_update" in value:
        if type(value["auto_update"]) is not bool:
            raise HelperReadyError("invalid helper update preference")
        result["auto_update"] = value["auto_update"]
    if "update_registration_error" in value:
        reason = value["update_registration_error"]
        if (result.get("update_result") != "registration_failed" or not isinstance(reason, str)
                or reason not in REGISTRATION_ERRORS):
            raise HelperReadyError("invalid helper updater registration error")
        result["update_registration_error"] = reason
    if "system_helper_present" in value:
        # Any value other than a real boolean is "not known": it never rejects the whole report.
        flag = value["system_helper_present"]
        result["system_helper_present"] = flag if type(flag) is bool else None
    if "share_candidates" in value:
        result["share_candidates"] = validate_share_candidates(value["share_candidates"])
    return result


def validate_helper_own_report(value: Any) -> dict[str, Any]:
    """What a PC's own helper says about itself (#9124), in the shape every reader already takes.

    A value the helper could not read is ``None`` (the four flags) or simply not there: that is
    "not known", never "not there". A helper that is running cannot be missing, so a report that
    says its install record is absent, or that a record is there without the release it names, is
    refused: the readers take those two for a PC that needs an installation.
    """
    if not isinstance(value, dict) or set(value) & _NOT_THE_HELPERS_WORD:
        raise HelperReadyError("invalid helper report fields")
    result = validate_helper_ready(value)
    recorded = result.get("helper_status_present")
    if recorded is False or bool(recorded) != bool(result.get("helper_sha256")):
        raise HelperReadyError("invalid helper install record")
    if result["pipe_open"] is False or result["interactive_session"] is False:
        raise HelperReadyError("invalid helper presence")
    result["reported_by"] = REPORTED_BY_HELPER
    return result


__all__ = ["HELPER_FAILED_STEPS", "HELPER_READY_FLAGS", "HELPER_READY_KEYS", "HELPER_READY_OPTIONAL_KEYS",
           "HelperReadyError", "REPORTED_BY_HELPER", "install_record_state", "is_failed_error", "share_candidate",
           "validate_helper_own_report", "validate_helper_ready",
           "validate_mesh_agent_version", "validate_share_candidates"]
