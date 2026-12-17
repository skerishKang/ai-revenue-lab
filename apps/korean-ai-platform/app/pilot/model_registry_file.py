"""Validated, owner-maintained B14 model registry. Only metadata, never secret values.

The catalog is read from the private registry document this host names in
PADIEM_MODELS_REGISTRY (#7241 3단계). ``b14_models.json`` stays in the tree as a
schema-shaped placeholder only: it carries no model, provider, host or credential
names, and nothing reads it as data any more. A host without the switch, or with
an unreadable document, serves an empty catalog and logs a reason code.
"""
from __future__ import annotations
import json
import logging
import os
import re
import tempfile
from pathlib import Path
from .reasoning_policy import normalize_policy
from .conversation_policy import validate_model_policies, validate_selection
from .platform_secrets import (
    CredentialSource, PlatformProviderSpec, register_platform_provider
)

REGISTRY_PATH = Path(__file__).with_name("b14_models.json")
REGISTRY_PATH_ENV = "B14_REGISTRY_PATH"
REGISTRY_OVERLAY_PATH_ENV = "B14_REGISTRY_OVERLAY_PATH"
_OVERLAY_SUFFIX = ".overrides.json"
_LOG = logging.getLogger(__name__)
#: One load per process. A failed reload keeps the last good snapshot.
_PRIVATE_SNAPSHOT = None


def registry_path() -> Path:
    """The one registry file this deployment reads.

    A host that keeps its application checkout read-only can relocate the file
    with B14_REGISTRY_PATH. That is the same authority at a different path, not
    a second one: nothing is merged with a package default, so a host either
    reads the file it points at or fails closed at boot.
    """
    raw = os.environ.get(REGISTRY_PATH_ENV, "").strip()
    return Path(raw).expanduser() if raw else REGISTRY_PATH


def overlay_path(base: Path | None = None) -> Path:
    """The Owner-written overlay applied on top of the base registry.

    The base file stays the shipped, source-controlled catalog. Everything the
    Owner registers from the model console lands here, next to the base file, so
    an application update never has to merge two human edits by hand. A host can
    relocate it with ``B14_REGISTRY_OVERLAY_PATH``.
    """
    raw = os.environ.get(REGISTRY_OVERLAY_PATH_ENV, "").strip()
    if raw:
        return Path(raw).expanduser()
    # #7241 3단계: the Owner overlay sits next to the document this host reads.
    # On a switched host that is the private registry, so a write and the next
    # boot agree about which file the overlay amends.
    selection = registry_switch_selection()
    target = base or (Path(selection).expanduser() if selection else registry_path())
    return target.with_name(target.stem + _OVERLAY_SUFFIX)
REGISTRY_SWITCH_ENV = "PADIEM_MODELS_REGISTRY"
REGISTRY_OVERRIDE_ENV = "PADIEM_MODELS_REGISTRY_OVERRIDE"
#: Reason codes for the fail-closed path. They are logged; no value is logged.
SWITCH_MISSING = "registry_switch_missing"
SWITCH_UNUSABLE = "private registry unavailable"


def registry_switch_selection() -> str:
    """The registry document this host was told to read, or ``""``.

    The switch is required for B14 (#7241 3단계): the repository no longer
    carries model, provider or host values, so a host that names no document
    cannot serve a catalog at all.
    """
    return (os.environ.get(REGISTRY_SWITCH_ENV, "").strip()
            or os.environ.get(REGISTRY_OVERRIDE_ENV, "").strip())


def private_registry_enabled() -> bool:
    """Whether this host named a private registry document (#6828 2-2).

    ``False`` is no longer a working mode: it answers "no catalog" from every
    reader below instead of the repository values (#7241 3단계).
    """
    return bool(registry_switch_selection())


def _private_module():
    from padiem_control_plane import models_registry
    return models_registry


def private_registry_snapshot(*, refresh: bool = False):
    """The loaded private snapshot, or ``None`` when it is not usable.

    The loader keeps the last good snapshot on a failed reload, so a half-written
    file cannot replace a working catalog. Nothing here falls back to the
    repository values: the switch means the private document is the authority.
    """
    global _PRIVATE_SNAPSHOT
    if _PRIVATE_SNAPSHOT is not None and not refresh:
        return _PRIVATE_SNAPSHOT if _PRIVATE_SNAPSHOT.ready else None
    try:
        loader = _private_module()
    except ImportError:
        _LOG.warning("models_registry_unavailable code=registry_loader_unavailable")
        return None
    previous = None
    if _PRIVATE_SNAPSHOT is not None and _PRIVATE_SNAPSHOT.loaded:
        previous = _PRIVATE_SNAPSHOT.registry
    _PRIVATE_SNAPSHOT = loader.load_snapshot(previous=previous)
    if not _PRIVATE_SNAPSHOT.ready:
        return None
    try:
        _install_document(_PRIVATE_SNAPSHOT.registry)
    except Exception as exc:
        # A document that validates but cannot become an install document is
        # just as unusable: report the code and install nothing.
        code = getattr(exc, "code", None) or "registry_conversion_failed"
        _LOG.warning("models_registry_unavailable code=%s", code)
        _PRIVATE_SNAPSHOT = loader.RegistryLoad(
            registry=_PRIVATE_SNAPSHOT.registry, loaded=False, code=code,
            path_name=_PRIVATE_SNAPSHOT.path_name, source=_PRIVATE_SNAPSHOT.source)
        return None
    return _PRIVATE_SNAPSHOT


def private_registry_state() -> dict:
    """Value-free state for the health surface: enabled, counts, reason code."""
    if not private_registry_enabled():
        # Fail closed: a host without the switch serves nothing, and says why.
        _LOG.warning("models_registry_unavailable code=%s", SWITCH_MISSING)
        return {"enabled": False, "ok": False, "models": 0, "reason": SWITCH_MISSING}
    load = private_registry_snapshot()
    if load is not None:
        return {"enabled": True, "ok": True, "models": len(load.registry.models),
                "reason": None}
    code = getattr(_PRIVATE_SNAPSHOT, "code", None) or "registry_loader_unavailable"
    models = len(_PRIVATE_SNAPSHOT.registry.models) if _PRIVATE_SNAPSHOT else 0
    return {"enabled": True, "ok": False, "models": models, "reason": code}


def _install_document(registry) -> dict:
    """The single private-v1 -> install-document conversion (#6828 2-2)."""
    try:
        loader = _private_module()
    except ImportError as exc:
        raise ModelRegistryError("private registry loader unavailable") from exc
    return validate_registry(loader.install_document(registry))


def _empty_catalog() -> None:
    from .catalog import CATALOG_BY_ID, CATALOG_MODELS
    CATALOG_BY_ID.clear()
    CATALOG_MODELS.clear()
    CONVERSATION_MODEL_SELECTION.clear()


_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}$")
_BINDING = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
_GROUPS = ("plus", "pro", "max")

# A Provider row may declare static extra request headers (for example a
# vendor-required version marker). The fixed auth header is built by the adapter,
# so a row can never replace it, and a row can never carry a key value: these are
# non-secret metadata only.
_REQUIRED_PROVIDER_KEYS = {
    "base_origin", "allowed_hosts", "credential_source",
    "credential_binding_name", "enabled",
}
_OPTIONAL_PROVIDER_KEYS = {"extra_headers", "display_name", "wire_format", "stream_done_on_finish"}
_REQUIRED_ROOT_KEYS = {"schema_version", "comment", "providers", "models", "groups"}
_OPTIONAL_ROOT_KEYS = {"retired_models", "conversation_model_selection"}
CONVERSATION_MODEL_SELECTION: dict[str, bool] = {}
_HEADER_NAME = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]{1,64}$")
_HEADER_VALUE = re.compile(r"^[\x20-\x7e]{0,512}$")
_RESERVED_HEADERS = frozenset({
    "authorization",
    "proxy-authorization",
    "cookie",
    "set-cookie",
    "host",
    "content-length",
    "transfer-encoding",
    "connection",
    "content-type",
})
# A bare long token is how a key value usually looks. Refuse it here instead of
# relying on a reviewer to notice a credential pasted into the registry.
_BARE_CREDENTIAL = re.compile(r"^[A-Za-z0-9_\-+/=.]{32,}$")
_CREDENTIAL_PREFIX = re.compile(r"^(?:bearer|basic|token)\s+", re.IGNORECASE)


def _validated_headers(raw: object) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict) or len(raw) > 16:
        raise ModelRegistryError("provider extra_headers must be a small mapping")
    headers: dict[str, str] = {}
    lowered: set[str] = set()
    for name, value in raw.items():
        if not isinstance(name, str) or not _HEADER_NAME.fullmatch(name):
            raise ModelRegistryError("invalid extra header name")
        folded = name.casefold()
        if folded in _RESERVED_HEADERS or folded in lowered:
            raise ModelRegistryError("extra header may not replace a fixed header")
        if not isinstance(value, str) or not _HEADER_VALUE.fullmatch(value):
            raise ModelRegistryError("invalid extra header value")
        if _CREDENTIAL_PREFIX.match(value) or _BARE_CREDENTIAL.fullmatch(value.strip()):
            raise ModelRegistryError("extra header value looks like a credential")
        lowered.add(folded)
        headers[name] = value
    return headers


def _validated_retired(raw: object, registered: set[str]) -> frozenset[str]:
    if raw is None:
        return frozenset()
    if not isinstance(raw, list):
        raise ModelRegistryError("retired_models must be a list")
    retired: set[str] = set()
    for model_id in raw:
        if not isinstance(model_id, str) or not _ID.fullmatch(model_id):
            raise ModelRegistryError("invalid retired model identity")
        if model_id in retired:
            raise ModelRegistryError("duplicate retired model identity")
        if model_id in registered:
            raise ModelRegistryError("retired model must not be registered")
        retired.add(model_id)
    return frozenset(retired)

# The capability vocabulary the registry may use. A capability that is not
# listed here is a typo, and a typo in the tool capability would silently
# disable tool calling for that model instead of failing loudly.
_KNOWN_CAPABILITIES = frozenset({
    "chat",
    "coding",
    "free",
    "image",
    "long_context",
    "tools",
})

class ModelRegistryError(ValueError):
    """Invalid source-controlled registry: reject without dispatch."""

def _strict_keys(row: dict, keys: set, label: str) -> None:
    if not isinstance(row,dict) or set(row) != keys:
        raise ModelRegistryError(label + ": unexpected/missing keys")

def _read_json(path: Path, label: str) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ModelRegistryError("invalid B14 JSON " + label) from exc
    if not isinstance(data, dict):
        raise ModelRegistryError("invalid B14 JSON " + label)
    return data


def _validated_fallback_append(raw: object) -> dict[str, list[str]]:
    if not isinstance(raw, dict):
        raise ModelRegistryError("overlay: tier_fallback_append must be a mapping")
    result = {}
    for grade, ids in raw.items():
        if grade not in ("free", "plus", "pro", "max"):
            raise ModelRegistryError("overlay: invalid fallback grade")
        if not isinstance(ids, list) or any(
            not isinstance(model_id, str) or not _ID.fullmatch(model_id)
            for model_id in ids
        ):
            raise ModelRegistryError("overlay: invalid fallback model ids")
        result[grade] = list(ids)
    return result


def merge_overlay(base: dict, overlay: dict) -> dict:
    """Apply the Owner overlay to the base document.

    Provider rows replace by id and model rows replace by id (new ids append).
    A retired identity always wins: an id in ``retired_models`` is absent from
    the effective catalog and from every group, whichever document named it.
    Group membership is therefore derived from the effective catalog instead of
    being a second hand-edited list that could disagree with it.
    """
    merged = json.loads(json.dumps(base))
    if not overlay:
        return merged
    unknown = set(overlay) - {"schema_version", "providers", "models", "retired_models", "conversation_model_selection", "tier_fallback_append"}
    if unknown:
        raise ModelRegistryError("overlay: unexpected keys")
    if "schema_version" in overlay and overlay["schema_version"] != 1:
        raise ModelRegistryError("overlay: unsupported schema")
    if "tier_fallback_append" in overlay:
        _validated_fallback_append(overlay["tier_fallback_append"])

    providers = overlay.get("providers", {})
    if not isinstance(providers, dict):
        raise ModelRegistryError("overlay: providers must be a mapping")
    merged["providers"].update(json.loads(json.dumps(providers)))
    if "conversation_model_selection" in overlay:
        selection = overlay["conversation_model_selection"]
        validate_selection(selection)
        merged["conversation_model_selection"] = {**merged.get("conversation_model_selection", {}), **selection}

    models = overlay.get("models", [])
    if not isinstance(models, list):
        raise ModelRegistryError("overlay: models must be a list")
    rows = {row.get("id"): row for row in merged["models"] if isinstance(row, dict)}
    order = [row.get("id") for row in merged["models"] if isinstance(row, dict)]
    for row in models:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            raise ModelRegistryError("overlay: invalid model row")
        if row["id"] not in rows:
            order.append(row["id"])
        rows[row["id"]] = json.loads(json.dumps(row))
    overlay_retired = overlay.get("retired_models", [])
    if not isinstance(overlay_retired, list) or not all(isinstance(x, str) for x in overlay_retired):
        raise ModelRegistryError("overlay: retired_models must be a list of ids")
    retired = set(base.get("retired_models") or []) | set(overlay_retired)
    retired = [model_id for model_id in dict.fromkeys(retired) if isinstance(model_id, str)]
    merged["models"] = [rows[model_id] for model_id in order if model_id not in retired]
    if retired:
        merged["retired_models"] = sorted(retired)
    else:
        merged.pop("retired_models", None)
    registered = {row["id"] for row in merged["models"]}
    merged["groups"] = {
        group: [model_id for model_id in items if model_id in registered]
        for group, items in merged["groups"].items()
    }
    return merged


def effective_private_document() -> dict:
    """The installed document the switch names, with the Owner overlay applied.

    The overlay keeps working on a switched host (#7241 3단계): it is read from
    beside the private document and merged before validation, exactly as it was
    merged on top of the shipped file before.
    """
    load = private_registry_snapshot()
    if load is None:
        raise ModelRegistryError(SWITCH_UNUSABLE)
    installed = _install_document(load.registry)
    overlay = read_overlay()
    if not overlay:
        return installed
    return validate_registry(merge_overlay(installed, overlay))


def read_registry(path: Path | None = None) -> dict:
    """Return the effective registry: the base document plus the Owner overlay.

    #6828 2-2: when the host switched to the private registry, this answers the
    converted private document and never the repository values. An unusable
    private document raises instead of silently using the shipped catalog.
    """
    if not private_registry_enabled():
        # #7241 3단계: no switch means no authority. The repository document is
        # a schema-shaped placeholder now, so reading it would answer rows this
        # deployment never approved — refused here instead.
        _LOG.warning("models_registry_unavailable code=%s", SWITCH_MISSING)
        raise ModelRegistryError(SWITCH_MISSING)
    return effective_private_document()


def read_overlay(path: Path | None = None) -> dict:
    """Return the Owner overlay document, or ``{}`` when none is installed."""
    target = overlay_path(path)
    if not target.is_file():
        return {}
    return _read_json(target, "registry overlay")


def overlay_state(path: Path | None = None) -> dict:
    """Value-free shape of the overlay, for the Owner console."""
    target = overlay_path(path)
    if not target.is_file():
        return {"present": False, "path": target.name, "providers": 0, "models": 0,
                "retired_models": 0}
    overlay = read_overlay(path)
    return {
        "present": True,
        "path": target.name,
        "providers": len(overlay.get("providers") or {}),
        "models": len(overlay.get("models") or []),
        "retired_models": len(overlay.get("retired_models") or []),
    }


def _current_base_document(path: Path | None = None) -> dict:
    """The document the overlay amends: the private one on a switched host.

    #7241 3단계: the shipped file is a placeholder, so an overlay validated
    against it would be merged onto a catalog nobody serves. The base this
    function answers is the same document ``read_registry()`` answers, without
    the overlay itself (which the caller is about to extend).
    """
    if private_registry_enabled() and path is None:
        load = private_registry_snapshot()
        if load is None:
            raise ModelRegistryError(SWITCH_UNUSABLE)
        return _install_document(load.registry)
    target = path or registry_path()
    return _read_json(target, "registry")


def write_overlay(update: dict, path: Path | None = None, *, fallback_append=None, fallback_remove=None) -> dict:
    """Merge ``update`` into the overlay and install it in one validated step.

    ``update`` may not replace tier data. ``fallback_append`` maps product
    grades to model-ID lists, extending each in order without duplicates;
    ``fallback_remove`` is a list of IDs removed from every grade (for
    retirement/deletion). Removal wins if an ID appears in both arguments.
    The effective install document never contains this overlay-only field.
    Validation happens before the overlay file is replaced.
    """
    if not isinstance(update, dict) or set(update) - {"providers", "models", "retired_models", "conversation_model_selection"}:
        raise ModelRegistryError("overlay: invalid update")
    target = overlay_path(path)
    protected = [path or registry_path()]
    selection_path = registry_switch_selection()
    if selection_path:
        protected.append(Path(selection_path).expanduser())
    if any(target.resolve() == Path(base).resolve() for base in protected):
        raise ModelRegistryError("overlay: cannot replace registry document")
    current = read_overlay(path)
    base_document = _current_base_document(path)
    if current:
        validate_registry(merge_overlay(base_document, current))
    fallback = _validated_fallback_append(current.get("tier_fallback_append", {}))
    additions = _validated_fallback_append(fallback_append) if fallback_append is not None else {}
    if fallback_remove is None:
        fallback_remove = []
    if not isinstance(fallback_remove, list) or any(
        not isinstance(model_id, str) or not _ID.fullmatch(model_id)
        for model_id in fallback_remove
    ):
        raise ModelRegistryError("overlay: invalid fallback removal ids")
    removed = set(fallback_remove)
    for grade, ids in additions.items():
        existing = fallback.setdefault(grade, [])
        seen = set(existing)
        for model_id in ids:
            if model_id not in seen:
                existing.append(model_id)
                seen.add(model_id)
    fallback = {grade: [model_id for model_id in ids if model_id not in removed]
                for grade, ids in fallback.items()}
    merged_overlay = {
        "schema_version": 1,
        "providers": dict(current.get("providers") or {}),
        "models": [dict(row) for row in current.get("models") or []],
        "retired_models": list(current.get("retired_models") or []),
    }
    if fallback or "tier_fallback_append" in current:
        merged_overlay["tier_fallback_append"] = fallback
    merged_overlay["providers"].update(json.loads(json.dumps(update.get("providers") or {})))
    selection = current.get("conversation_model_selection", {})
    selection_update = update.get("conversation_model_selection", {})
    validate_selection(selection)
    validate_selection(selection_update)
    if selection or selection_update:
        merged_overlay["conversation_model_selection"] = {**selection, **selection_update}
    rows = {row.get("id"): row for row in merged_overlay["models"] if isinstance(row, dict)}
    order = [row.get("id") for row in merged_overlay["models"] if isinstance(row, dict)]
    for row in update.get("models") or []:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            raise ModelRegistryError("overlay: invalid model row")
        if row["id"] not in rows:
            order.append(row["id"])
        rows[row["id"]] = json.loads(json.dumps(row))
    if "retired_models" in update:
        replacement = update["retired_models"]
        if (not isinstance(replacement, list)
                or not all(isinstance(x, str) for x in replacement)):
            raise ModelRegistryError("overlay: retired_models must be a list of ids")
        merged_overlay["retired_models"] = list(dict.fromkeys(replacement))
    merged_overlay["models"] = [rows[model_id] for model_id in order if model_id in rows]
    if not merged_overlay["providers"]:
        merged_overlay.pop("providers")
    if not merged_overlay["models"]:
        merged_overlay.pop("models")
    if not merged_overlay["retired_models"]:
        merged_overlay.pop("retired_models")

    effective = merge_overlay(base_document, merged_overlay)
    validate_registry(effective)
    text = json.dumps(merged_overlay, ensure_ascii=False, indent=2) + "\n"
    try:
        handle, temp_path = tempfile.mkstemp(dir=str(target.parent), prefix=target.name + ".")
        try:
            with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
                stream.write(text)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(temp_path, 0o600)
            os.replace(temp_path, target)
        except BaseException:
            try:
                os.unlink(temp_path)
            except OSError:
                pass
            raise
    except OSError as exc:
        raise ModelRegistryError("registry overlay write failed") from exc
    return effective


def install_registry() -> dict:
    """Re-read the effective registry and reinstall it into the adapter registry.

    The Owner console calls this after a write so the next request uses the new
    catalog without a process restart, and the base JSON file is untouched.
    """
    data = read_registry()
    install_models(data)
    return data

def private_document_from_install(data: dict) -> dict:
    """The private-v1 form of an install document (#7241 3단계 write path).

    On a switched host the Owner's registration screen writes the document the
    host reads. The tiers are carried over unchanged: this write adds or removes
    a Provider row, it never re-decides a grade roster.
    """
    data = validate_registry(data)
    tiers = {}
    load = private_registry_snapshot()
    if load is not None:
        image_key = _private_module().TIER_IMAGE_ORDER_KEY
        for name, tier in load.registry.tiers.items():
            entry = {"primary": tier["primary"], "fallback": list(tier["fallback"])}
            # The grade's image order travels with its roster: an owner-console
            # write must not silently drop it (Owner decision 2026-12-17).
            if image_key in tier:
                entry[image_key] = list(tier[image_key])
            tiers[name] = entry
    providers = {}
    for provider_id, entry in data["providers"].items():
        if entry["credential_source"] != CredentialSource.PLATFORM_SECRET.value:
            continue
        providers[provider_id] = {
            "base_origin": entry["base_origin"],
            "allowed_hosts": list(entry["allowed_hosts"]),
            "credential_binding": entry["credential_binding_name"],
        }
    models = []
    for row in data["models"]:
        model = {
            "id": row["id"],
            "provider_id": row["provider_id"],
            "upstream_model": row["upstream_model"],
            "capabilities": list(row["capabilities"]),
            "enabled": row["enabled"],
            "display_name": row["display_name"],
            "provider_name": row["provider_name"],
            "context_window": row["context_window"],
            "input_price_usd_per_1m": row["input_price_usd_per_1m"],
            "output_price_usd_per_1m": row["output_price_usd_per_1m"],
            "source": row["source"],
            "source_checked_at": row["source_checked_at"],
        }
        if "reasoning" in row:
            model["reasoning"] = row["reasoning"]
        models.append(model)
    return {
        "version": "padiem.models.private.v1",
        "comment": "Written by the B14 owner console (#7241 3\ub2e8\uacc4).",
        "providers": providers,
        "models": models,
        "tiers": tiers,
        "retired_models": list(data.get("retired_models") or []),
    }


def write_registry(data: dict, path: Path | None = None) -> None:
    """Validate fully, then replace the file in one step.

    The Owner's registration screen writes through here, so a half-edited
    registry — which would abort the next boot — is not reachable: the new
    content is validated before anything is written and moved into place with a
    single rename inside the same directory.

    On a switched host the target is the private document this host reads, and
    it is written in that document's own format with the private owner-only mode
    (#7241 3단계). The next read sees the new rows without a restart.
    """
    validate_registry(data)
    switched = private_registry_enabled() and path is None
    if switched:
        selection = registry_switch_selection()
        target = Path(selection).expanduser()
        document = private_document_from_install(data)
        # The private loader refuses a document it cannot use, so the written
        # file is validated with that same validator before it replaces one that
        # works: a bad tier or binding never reaches the host's boot path.
        _private_module().validate_document(document)
        mode = 0o600
    else:
        target = path or registry_path()
        document = data
        mode = 0o644
    text = json.dumps(document, ensure_ascii=False, indent=2) + "\n"
    try:
        handle, temp_path = tempfile.mkstemp(dir=str(target.parent), prefix=target.name + ".")
    except OSError as exc:
        raise ModelRegistryError("registry write failed") from exc
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temp_path, mode)
        if os.name == "posix":
            # The replacement is a fresh inode owned by this process. The
            # document belongs to the service account and its group, so keep
            # them: otherwise the first console write silently changes who can
            # read the host's registry.
            try:
                previous = target.stat()
            except OSError:
                previous = None
            if previous is not None:
                os.chown(temp_path, previous.st_uid, previous.st_gid)
        os.replace(temp_path, target)
    except OSError as exc:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise ModelRegistryError("registry write failed") from exc
    except BaseException:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise
    if switched:
        global _PRIVATE_SNAPSHOT
        _PRIVATE_SNAPSHOT = None

def validate_model_visibility(row: dict) -> None:
    from .tier_fallback import _ROSTER_GRADES

    if "visible_tiers" not in row and "default_candidate" not in row:
        return
    if "visible_tiers" not in row and row.get("default_candidate") is False:
        return
    tiers = row.get("visible_tiers")
    if (
        not isinstance(tiers, list) or not tiers
        or any(not isinstance(tier, str) or tier not in _ROSTER_GRADES for tier in tiers)
        or len(set(tiers)) != len(tiers)
        or type(row.get("default_candidate")) is not bool
    ):
        raise ModelRegistryError("invalid model visibility")


def validate_registry(data: dict) -> dict:
    """Validate any trusted source before modifying the active catalog."""
    if not isinstance(data, dict):
        raise ModelRegistryError("root: unexpected/missing keys")
    from .model_admin_probe import CHAT_COMPLETIONS

    root_keys = set(data)
    if not _REQUIRED_ROOT_KEYS <= root_keys or root_keys - _REQUIRED_ROOT_KEYS - _OPTIONAL_ROOT_KEYS:
        raise ModelRegistryError("root: unexpected/missing keys")
    try:
        validate_selection(data.get("conversation_model_selection", {}))
    except ValueError as exc:
        raise ModelRegistryError("invalid conversation model selection") from exc
    if data["schema_version"] != 1 or not isinstance(data["comment"],str):
        raise ModelRegistryError("unsupported B14 registry schema")
    if not isinstance(data["providers"],dict) or not data["providers"]:
        raise ModelRegistryError("providers must be a nonempty mapping")
    if not isinstance(data["models"],list) or not data["models"]:
        raise ModelRegistryError("models must be a nonempty list")
    if not isinstance(data["groups"],dict) or set(data["groups"]) != set(_GROUPS):
        raise ModelRegistryError("groups must be plus/pro/max")
    for pid, entry in data["providers"].items():
        if not isinstance(entry, dict):
            raise ModelRegistryError("provider: unexpected/missing keys")
        keys = set(entry)
        if not _REQUIRED_PROVIDER_KEYS <= keys or keys - _REQUIRED_PROVIDER_KEYS - _OPTIONAL_PROVIDER_KEYS:
            raise ModelRegistryError("provider: unexpected/missing keys")
        _validated_headers(entry.get("extra_headers"))
        if "wire_format" in entry and entry["wire_format"] != CHAT_COMPLETIONS:
            raise ModelRegistryError("unsupported configurable provider format")
        if "stream_done_on_finish" in entry and type(entry["stream_done_on_finish"]) is not bool:
            raise ModelRegistryError("invalid provider stream completion option")
        if "display_name" in entry and (
            not isinstance(entry["display_name"], str) or not entry["display_name"].strip()
            or not entry["display_name"].isprintable()
        ):
            raise ModelRegistryError("invalid provider display name")
        if not isinstance(pid,str) or not _ID.fullmatch(pid) or type(entry["enabled"]) is not bool:
            raise ModelRegistryError("invalid or disabled provider")
        if not isinstance(entry["allowed_hosts"],list) or not entry["allowed_hosts"] or not all(isinstance(x,str) and x for x in entry["allowed_hosts"]):
            raise ModelRegistryError("invalid host allowlist")
        if not isinstance(entry["credential_binding_name"],str):
            raise ModelRegistryError("invalid credential binding")
        if entry["credential_source"] == "platform_secret" and not _BINDING.fullmatch(entry["credential_binding_name"]):
            raise ModelRegistryError("expected secret binding NAME, not a value")
        try:
            PlatformProviderSpec(
                provider_id=pid,
                credential_source=CredentialSource(entry["credential_source"]),
                credential_binding_name=entry["credential_binding_name"],
                base_origin=entry["base_origin"],
                allowed_hosts=tuple(entry["allowed_hosts"]),
            )
        except (ValueError, TypeError) as exc:
            raise ModelRegistryError("invalid trusted provider metadata") from exc
    expected={"id","provider_id","upstream_model","display_name","provider_name",
              "capabilities","context_window","input_price_usd_per_1m",
              "output_price_usd_per_1m","source","source_checked_at","enabled"}
    found=set()
    for m in data["models"]:
        keys=set(m)
        # #6858: the Owner overlay carries the per-model reasoning block on an
        # otherwise exact row. Everything outside {expected, +reasoning} stays a
        # hard error, and the block itself must normalise or the boot aborts.
        if not expected <= keys or keys - expected - {"reasoning", "visible_tiers", "default_candidate", "conversation_policy"}:
            raise ModelRegistryError("model: unexpected/missing keys")
        validate_model_visibility(m)
        if "reasoning" in m:
            try:
                normalize_policy(m["reasoning"])
            except ValueError as exc:
                raise ModelRegistryError(f"model reasoning block rejected: {exc}") from exc
        mid=m["id"]
        if not isinstance(mid,str) or not _ID.fullmatch(mid) or mid in found or mid.startswith("padiem-profile/"):
            raise ModelRegistryError("invalid or duplicate model identity")
        found.add(mid)
        if m["provider_id"] not in data["providers"] or not mid.startswith(m["provider_id"]+"/"):
            raise ModelRegistryError("model provider mismatch")
        if type(m["enabled"]) is not bool or not isinstance(m["display_name"],str) or not m["display_name"].strip():
            raise ModelRegistryError("invalid model enabled/display")
        if not isinstance(m["provider_name"],str) or not m["provider_name"]:
            raise ModelRegistryError("invalid provider display")
        if not isinstance(m["upstream_model"],str) or not _ID.fullmatch(m["upstream_model"]):
            raise ModelRegistryError("invalid upstream identity")
        if not isinstance(m["capabilities"],list) or "chat" not in m["capabilities"] or len(set(m["capabilities"])) != len(m["capabilities"]) or not all(isinstance(x,str) and x for x in m["capabilities"]):
            raise ModelRegistryError("invalid model capabilities")
        unknown = sorted(set(m["capabilities"]) - _KNOWN_CAPABILITIES)
        if unknown:
            raise ModelRegistryError("unknown model capability: " + unknown[0])
        if not isinstance(m["context_window"],int) or m["context_window"]<0 or isinstance(m["context_window"],bool):
            raise ModelRegistryError("invalid context window")
        try:
            validate_model_policies(m, data["providers"][m["provider_id"]])
        except ValueError as exc:
            raise ModelRegistryError("invalid conversation model policy") from exc
        for field in ("input_price_usd_per_1m","output_price_usd_per_1m"):
            val=m[field]
            if val is not None and (isinstance(val,bool) or not isinstance(val,(float,int)) or val<0):
                raise ModelRegistryError("invalid model price")
        if "free" in m["capabilities"] and (m["input_price_usd_per_1m"]!=0 or m["output_price_usd_per_1m"]!=0):
            raise ModelRegistryError("free tag requires evidenced zero price")
        if not all(isinstance(m[f],str) and m[f].strip() for f in ("source","source_checked_at")):
            raise ModelRegistryError("invalid provenance")
    _validated_retired(data.get("retired_models"), found)
    seen=set()
    for group in _GROUPS:
        items=data["groups"][group]
        if not isinstance(items,list) or not all(isinstance(x,str) and x in found for x in items):
            raise ModelRegistryError("unknown model in group")
        if len(set(items))!=len(items) or (set(items) & seen):
            raise ModelRegistryError("duplicate model group assignment")
        seen.update(items)
    return data

def group_model_ids() -> dict[str,list[str]]:
    return read_registry()["groups"]

def installed_model_ids() -> frozenset[str]:
    return frozenset(m["id"] for m in read_registry()["models"])

def retired_model_ids(path: Path | None = None) -> frozenset[str]:
    """Exact model identities the Owner retired, read from the same registry.

    Every retirement surface (route tests, the evaluation gate, the dispatcher)
    derives from this list instead of keeping a second hand-maintained copy that
    a new registration could silently fall out of sync with.
    """
    return frozenset(read_registry(path).get("retired_models", []))

def provider_extra_headers(provider_id: str, path: Path | None = None) -> dict[str, str]:
    """Static request headers a Provider row declares (names only, no values)."""
    entry = read_registry(path)["providers"].get(provider_id)
    return dict(entry.get("extra_headers", {})) if entry else {}

def credential_binding_names(path: Path | None = None) -> frozenset[str]:
    """Every platform credential NAME the registry declares, enabled or not.

    Both entrypoints derive their per-request credential scope from this, so a
    new Provider is onboarded by this file plus the value on its own host;
    neither the Worker entrypoint nor the COM2 adapter keeps a second list that
    an onboarding would also have to edit. Disabled Providers are included so a
    Provider can be turned on without touching code. Names only — never values.
    """
    return frozenset(
        entry["credential_binding_name"]
        for entry in read_registry(path)["providers"].values()
        if entry["credential_source"] == CredentialSource.PLATFORM_SECRET.value
        and entry["credential_binding_name"]
    )

def _reasoning_fields(raw: dict) -> tuple[bool, str | None, bool]:
    """The catalog view of one row's reasoning block (#6838).

    Returns ``(supported, default, thought_summary)``. The thought-summary
    switch rides the same block and is honoured only on a supported model.
    """
    if "reasoning" not in raw:
        return (False, None, False)
    supported, _values, default, thought_summary = normalize_policy(raw["reasoning"])
    return (supported, default if supported else None, thought_summary if supported else False)


def install_models(data:dict|None=None) -> None:
    """Install the one canonical registry into existing B14 execution adapters."""
    from .catalog import CATALOG_BY_ID, CATALOG_MODELS, CatalogModel
    if data is None:
        load = private_registry_snapshot() if private_registry_enabled() else None
        if load is None:
            # Fail closed: no switch or an unusable document installs nothing.
            # The repository catalog is never substituted for either case.
            code = SWITCH_MISSING if not private_registry_enabled() else SWITCH_UNUSABLE
            _LOG.warning("models_registry_unavailable code=%s", code)
            _empty_catalog()
            return
        data = effective_private_document()
    else:
        data = validate_registry(data)
    # All validation first. Invalid edits must not partially modify in-memory state.
    parsed=[]
    specs=[]
    for pid, raw in data["providers"].items():
        specs.append(PlatformProviderSpec(
            provider_id=pid,
            credential_source=CredentialSource(raw["credential_source"]),
            credential_binding_name=raw["credential_binding_name"],
            base_origin=raw["base_origin"],
            allowed_hosts=tuple(raw["allowed_hosts"]),
            enabled=raw["enabled"],
            extra_headers=tuple(raw.get("extra_headers", {}).items()),
            stream_done_on_finish=bool(raw.get("stream_done_on_finish", False)),
        ))
    for index, raw in enumerate(data["models"]):
        # #6838/#6890: the reasoning block reaches the catalog here. Before
        # this call the block was validated at boot but never applied, so an
        # overlay-only reasoning decision stayed inert (see PR notes).
        supported, default, thought_summary = _reasoning_fields(raw)
        parsed.append(CatalogModel(
            model_id=raw["id"], upstream_model=raw["upstream_model"],
            display_name=raw["display_name"], provider=raw["provider_name"],
            provider_type="platform",
            input_price_usd_per_1m=raw["input_price_usd_per_1m"],
            output_price_usd_per_1m=raw["output_price_usd_per_1m"],
            context_window=raw["context_window"],
            capabilities=frozenset(raw["capabilities"]),
            platform_provider_id=raw["provider_id"],
            source=raw["source"],source_checked_at=raw["source_checked_at"],
            reasoning_supported=supported, reasoning_default=default,
            thought_summary_enabled=thought_summary,
            visible_tiers=tuple(raw["visible_tiers"]) if "visible_tiers" in raw else None,
            default_candidate=raw.get("default_candidate", False),
            conversation_policy=raw.get("conversation_policy"),
            sort_order=index,enabled=(raw["enabled"] and data["providers"][raw["provider_id"]]["enabled"]),
        ))
    CATALOG_BY_ID.clear()
    CATALOG_MODELS.clear()
    CONVERSATION_MODEL_SELECTION.clear()
    CONVERSATION_MODEL_SELECTION.update(data.get("conversation_model_selection", {}))
    for spec in specs:
        register_platform_provider(spec)
    for model in parsed:
        CATALOG_BY_ID[model.model_id] = model
