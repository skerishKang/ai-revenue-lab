"""Owner-editable grade model order stored beside the Owner overlay (#10261).

The private registry document stays read-only for the model server: its
``tiers`` stay the base roster. The administrator's grade order (full order per
grade, the temporarily disabled candidates and the image order) lands in a
separate file in the same writable data folder as the Owner overlay:

    <overlay base>.tier-order.json

No stored file (or an unusable file) answers the registry order exactly as
before. Every save replaces the whole file in one atomic rename, so a crash
never leaves a half-written document behind. Each change keeps the previous
order in a bounded history, and a revert saves one history entry again as a
new change. History carries only the time and the order — never an account id
or an email.

A model retired after the order was stored is skipped on read: the rest of the
order and every other grade stay in effect, the skip is reported by the admin
read and logged, and a new save removes it. A corrupt file falls back to the
registry order and is only replaced by an explicit recovery save, which keeps
the corrupt file beside the new one under a suffixed name.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import tempfile
import threading
from datetime import datetime, timezone

from . import model_registry_file

_LOG = logging.getLogger(__name__)

ORDER_SUFFIX = ".tier-order.json"
GRADES = ("free", "plus", "pro", "max", "admin")
SCHEMA_VERSION = 1
_GRADE_KEYS = frozenset({"order", "disabled", "image_order"})
_DOCUMENT_KEYS = frozenset({"schema_version", "version", "updated_at", "grades", "history"})
_HISTORY_KEYS = frozenset({"at", "version", "grades"})
HISTORY_KEEP = 20  # tier-limit-keep: 3 이력 보관 개수, 받는 쪽 한계
_WRITE_LOCK = threading.Lock()
_LOGGED_CODE: str | None = None
_LOGGED_SKIPPED: tuple | None = None


class TierOrderError(ValueError):
    """A refused order change. Carries a bounded reason code and a message."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class KnownModel:
    """One registered model row as the order logic sees it."""

    capabilities: frozenset[str]
    enabled: bool = True


def model_info(entry: object) -> KnownModel:
    """Read a registry entry from a KnownModel, a mapping or a legacy capability set."""
    if isinstance(entry, KnownModel):
        return entry
    if isinstance(entry, dict):
        capabilities = entry.get("capabilities")
        return KnownModel(frozenset(capabilities or ()), entry.get("enabled", True) is not False)
    if (isinstance(entry, (tuple, list)) and len(entry) == 2
            and isinstance(entry[0], (set, frozenset, list, tuple))
            and isinstance(entry[1], bool)):
        return KnownModel(frozenset(entry[0]), entry[1])
    return KnownModel(frozenset(entry or ()), True)


@dataclass(frozen=True)
class GradeOrder:
    """One grade's stored order: full list, temporarily off, image order."""

    order: tuple[str, ...]
    disabled: frozenset[str]
    image_order: tuple[str, ...]

    def effective(self) -> tuple[str, ...]:
        """The enabled candidates, in stored order."""
        return tuple(model_id for model_id in self.order if model_id not in self.disabled)

    def to_document(self) -> dict:
        return {
            "order": list(self.order),
            "disabled": [model_id for model_id in self.order if model_id in self.disabled],
            "image_order": list(self.image_order),
        }


def order_file_present(path: Path | None = None) -> bool:
    """Whether a stored order file exists at all (no content is read)."""
    return (path or order_path()).is_file()


def order_path() -> Path:
    """The order file beside the writable Owner overlay."""
    overlay = model_registry_file.overlay_path()
    name = overlay.name
    if name.endswith(".overrides.json"):
        name = name[: -len(".overrides.json")]
    elif name.endswith(".json"):
        name = name[: -len(".json")]
    return overlay.with_name(name + ORDER_SUFFIX)


def _now() -> str:
    return datetime.now(tz=timezone.utc).isoformat()


def _log_once(code: str) -> None:
    """Record an unusable order file once per distinct reason, not per request."""
    global _LOGGED_CODE
    if _LOGGED_CODE != code:
        _LOGGED_CODE = code
        _LOG.warning("model_order_unavailable code=%s fallback=registry_order", code)


def _clear_log_once() -> None:
    global _LOGGED_CODE
    _LOGGED_CODE = None


def _log_skipped(skipped: list[dict]) -> None:
    """Record skipped models once per distinct skipped set, not per request."""
    global _LOGGED_SKIPPED
    signature = tuple(
        (item["grade"], item["model_id"], item["reason"]) for item in skipped
    )
    if signature == _LOGGED_SKIPPED:
        return
    _LOGGED_SKIPPED = signature
    for item in skipped:
        _LOG.warning(
            "model_order_model_skipped grade=%s model_id=%s reason=%s",
            item["grade"], item["model_id"], item["reason"],
        )


def clear_log_state() -> None:
    """Forget the once-only log markers (tests and a repaired file)."""
    global _LOGGED_SKIPPED
    _clear_log_once()
    _LOGGED_SKIPPED = None


def _id_list(raw: object, label: str) -> tuple[str, ...]:
    if not isinstance(raw, list) or not all(isinstance(item, str) and item for item in raw):
        raise TierOrderError("model_order_invalid_shape", f"{label}은(는) 모델 id 목록이어야 합니다.")
    if len(set(raw)) != len(raw):
        raise TierOrderError("model_order_duplicate_model", f"{label}에 같은 모델이 두 번 들어 있습니다.")
    return tuple(raw)


def validate_grade(grade: str, raw: object, registered: dict[str, frozenset[str]]) -> GradeOrder:
    """Validate one grade's new order strictly against the registered catalog."""
    if grade not in GRADES:
        raise TierOrderError("model_order_invalid_grade", f"알 수 없는 등급입니다: {grade}")
    if not isinstance(raw, dict) or set(raw) != _GRADE_KEYS:
        raise TierOrderError(
            "model_order_invalid_shape",
            f"{grade} 등급은 order, disabled, image_order만 가져야 합니다.",
        )
    order = _id_list(raw["order"], f"{grade} 순서")
    disabled = _id_list(raw["disabled"], f"{grade} 잠시 끔 목록")
    image_order = _id_list(raw["image_order"], f"{grade} 사진용 순서")
    for model_id in disabled:
        if model_id not in order:
            raise TierOrderError("model_order_disabled_not_in_order", f"순서에 없는 모델은 잠시 끌 수 없습니다: {model_id}")
    off = frozenset(disabled)
    for model_id in order:
        if model_id not in registered:
            raise TierOrderError("model_order_unknown_model", f"등록되지 않은 모델입니다: {model_id}")
        if not model_info(registered[model_id]).enabled and model_id not in off:
            raise TierOrderError(
                "model_order_model_disabled",
                f"등록부에서 사용 안 함으로 표시된 모델은 순서에 넣을 수 없습니다: {model_id}",
            )
    enabled = [model_id for model_id in order if model_id not in off]
    if len(enabled) < 1:  # tier-limit-keep: 1 켜진 후보가 하나도 없으면 등급을 비울 수 없다
        raise TierOrderError("model_order_empty_grade", f"{grade} 등급에 켜진 후보가 없습니다. 하나 이상 켜 두어야 합니다.")
    for model_id in image_order:
        if model_id not in registered:
            raise TierOrderError("model_order_unknown_model", f"등록되지 않은 모델입니다: {model_id}")
        info = model_info(registered[model_id])
        if not info.enabled:
            raise TierOrderError(
                "model_order_model_disabled",
                f"등록부에서 사용 안 함으로 표시된 모델은 순서에 넣을 수 없습니다: {model_id}",
            )
        if "image" not in info.capabilities:
            raise TierOrderError("model_order_image_capability", f"사진을 읽지 못하는 모델은 사진용 순서에 넣을 수 없습니다: {model_id}")
    return GradeOrder(order=order, disabled=off, image_order=image_order)


def _validated_grades(raw: object, registered: dict[str, frozenset[str]]) -> dict[str, GradeOrder]:
    if not isinstance(raw, dict):
        raise TierOrderError("model_order_invalid_shape", "grades는 등급별 순서표여야 합니다.")
    return {grade: validate_grade(grade, entry, registered) for grade, entry in raw.items()}


def _filter_grade(grade: str, raw: object, registered: dict[str, frozenset[str]]):
    """Read one stored grade, skipping models that are no longer registered.

    Returns ``(GradeOrder | None, skipped)``. The grade answers the registry
    order (``None``) only when nothing registered or enabled is left in it.
    """
    if not isinstance(raw, dict) or set(raw) != _GRADE_KEYS:
        raise TierOrderError("model_order_invalid_shape", f"{grade} 등급 항목의 모양이 올바르지 않습니다.")
    raw_order = _id_list(raw["order"], f"{grade} 순서")
    raw_disabled = _id_list(raw["disabled"], f"{grade} 잠시 끔 목록")
    raw_image = _id_list(raw["image_order"], f"{grade} 사진용 순서")
    skipped: list[dict] = []
    order: list[str] = []
    for model_id in raw_order:
        if model_id not in registered:
            skipped.append({"grade": grade, "model_id": model_id, "reason": "model_not_registered"})
        elif not model_info(registered[model_id]).enabled:
            skipped.append({"grade": grade, "model_id": model_id, "reason": "model_disabled"})
        else:
            order.append(model_id)
    off = frozenset(model_id for model_id in raw_disabled if model_id in order)
    image_order: list[str] = []
    for model_id in raw_image:
        if model_id not in registered:
            skipped.append({"grade": grade, "model_id": model_id, "reason": "model_not_registered"})
        else:
            info = model_info(registered[model_id])
            if not info.enabled:
                skipped.append({"grade": grade, "model_id": model_id, "reason": "model_disabled"})
            elif "image" not in info.capabilities:
                skipped.append({"grade": grade, "model_id": model_id, "reason": "model_cannot_read_image"})
            else:
                image_order.append(model_id)
    if not order:
        skipped.append({"grade": grade, "model_id": None, "reason": "grade_has_no_registered_candidate"})
        return None, skipped
    grade_order = GradeOrder(order=tuple(order), disabled=off, image_order=tuple(image_order))
    if not grade_order.effective():
        skipped.append({"grade": grade, "model_id": None, "reason": "grade_has_no_enabled_candidate"})
        return None, skipped
    return grade_order, skipped


def _history_grades_shape(raw: object) -> dict[str, dict]:
    """Shape of one history snapshot, without registry checks.

    A model retired after the snapshot was taken must not make the CURRENT
    order unusable: the registry check runs when that entry is reverted to.
    """
    if not isinstance(raw, dict):
        raise TierOrderError("model_order_invalid_shape", "이력의 순서표가 올바르지 않습니다.")
    shaped: dict[str, dict] = {}
    for grade, entry in raw.items():
        if grade not in GRADES or not isinstance(entry, dict) or set(entry) != _GRADE_KEYS:
            raise TierOrderError("model_order_invalid_shape", "이력의 등급 항목이 올바르지 않습니다.")
        order = _id_list(entry["order"], f"{grade} 이력 순서")
        disabled = _id_list(entry["disabled"], f"{grade} 이력 잠시 끔 목록")
        image_order = _id_list(entry["image_order"], f"{grade} 이력 사진용 순서")
        shaped[grade] = {"order": list(order), "disabled": list(disabled),
                         "image_order": list(image_order)}
    return shaped


def _validated_history(raw: object) -> list[dict]:
    """History entries keep only time, version and the order they held."""
    if not isinstance(raw, list):
        raise TierOrderError("model_order_invalid_shape", "history는 목록이어야 합니다.")
    entries = []
    for entry in raw:
        if not isinstance(entry, dict) or set(entry) != _HISTORY_KEYS:
            raise TierOrderError("model_order_invalid_shape", "이력 항목의 모양이 올바르지 않습니다.")
        at, version = entry["at"], entry["version"]
        if not isinstance(at, str) or not at or type(version) is not int or version < 0:
            raise TierOrderError("model_order_invalid_shape", "이력 항목의 시각·버전이 올바르지 않습니다.")
        entries.append({"at": at, "version": version,
                        "grades": _history_grades_shape(entry["grades"])})
    return entries


def _load_document(path: Path | None = None) -> tuple[dict | None, str | None]:
    """Return ``(document, failure_code)``; an absent file is ``(None, None)``."""
    target = path or order_path()
    if not target.is_file():
        return None, None
    try:
        raw = target.read_bytes()
        document = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None, "model_order_unreadable"
    if not isinstance(document, dict):
        return None, "model_order_unreadable"
    return document, None


def _parse_header(document: dict) -> tuple[int, str]:
    if set(document) != _DOCUMENT_KEYS:
        raise TierOrderError("model_order_invalid_shape", "순서 파일의 모양이 올바르지 않습니다.")
    if document["schema_version"] != SCHEMA_VERSION:
        raise TierOrderError("model_order_invalid_shape", "순서 파일의 스키마 버전이 올바르지 않습니다.")
    version, updated_at = document["version"], document["updated_at"]
    if type(version) is not int or version < 1 or not isinstance(updated_at, str) or not updated_at:
        raise TierOrderError("model_order_invalid_shape", "순서 파일의 버전·시각이 올바르지 않습니다.")
    return version, updated_at


def _parse_stored_document(document: dict, registered: dict[str, frozenset[str]]):
    """Parse one stored document, skipping models no longer registered."""
    version, updated_at = _parse_header(document)
    raw_grades = document["grades"]
    if not isinstance(raw_grades, dict):
        raise TierOrderError("model_order_invalid_shape", "grades는 등급별 순서표여야 합니다.")
    grades: dict[str, GradeOrder] = {}
    skipped: list[dict] = []
    for grade, raw in raw_grades.items():
        if grade not in GRADES:
            raise TierOrderError("model_order_invalid_shape", "알 수 없는 등급이 순서 파일에 있습니다.")
        grade_order, grade_skipped = _filter_grade(grade, raw, registered)
        skipped.extend(grade_skipped)
        if grade_order is not None:
            grades[grade] = grade_order
    history = _validated_history(document["history"])
    return version, updated_at, grades, history, skipped


def _previous_grades(history: list[dict], registered: dict[str, frozenset[str]]) -> dict[str, GradeOrder]:
    """The immediately previous version's order per grade (history tail)."""
    if not history:
        return {}
    previous: dict[str, GradeOrder] = {}
    for grade, raw in history[-1]["grades"].items():
        try:
            grade_order, _skipped = _filter_grade(grade, raw, registered)
        except TierOrderError:
            grade_order = None
        if grade_order is not None and grade_order.effective():
            previous[grade] = grade_order
    return previous


def _read_usable(registered: dict[str, frozenset[str]], path: Path | None = None):
    """Parse the file once; a bad file logs once and answers ``None``."""
    document, code = _load_document(path)
    if code is not None:
        _log_once(code)
        return None
    if document is None:
        return None
    try:
        version, updated_at, grades, history, skipped = _parse_stored_document(document, registered)
    except TierOrderError as exc:
        _log_once(exc.code)
        return None
    _clear_log_once()
    _log_skipped(skipped)
    return {"version": version, "updated_at": updated_at, "grades": grades,
            "history": history, "skipped": skipped,
            "previous": _previous_grades(history, registered)}


def stored_grades(registered: dict[str, frozenset[str]], *, path: Path | None = None) -> dict[str, GradeOrder]:
    """The stored order per grade, or ``{}`` when absent or unusable.

    An unusable file never raises into a request: the answer is the registry
    order (an empty mapping) and the reason code is logged once. A retired
    model inside an otherwise usable file is skipped and logged; the rest of
    the order and the other grades stay in effect.
    """
    state = _read_usable(registered, path)
    return state["grades"] if state is not None else {}


def stored_table(registered: dict[str, frozenset[str]], *, path: Path | None = None):
    """``(current grades, previous version grades)`` from one file read.

    The previous version is the tail of the stored history; its absence (the
    first save) is an empty mapping, which callers read as the registry order.
    """
    state = _read_usable(registered, path)
    if state is None:
        return {}, {}
    return state["grades"], state["previous"]


def read_state(registered: dict[str, frozenset[str]], *, path: Path | None = None) -> dict:
    """The stored order file as a value-free state for the admin read."""
    document, code = _load_document(path)
    if code is not None:
        _log_once(code)
        return {"status": "unreadable", "reason": code, "version": 0,
                "updated_at": None, "grades": {}, "history": [], "skipped": []}
    if document is None:
        return {"status": "registry", "reason": None, "version": 0,
                "updated_at": None, "grades": {}, "history": [], "skipped": []}
    try:
        version, updated_at, grades, history, skipped = _parse_stored_document(document, registered)
    except TierOrderError as exc:
        _log_once(exc.code)
        return {"status": "unreadable", "reason": exc.code, "version": 0,
                "updated_at": None, "grades": {}, "history": [], "skipped": []}
    _clear_log_once()
    _log_skipped(skipped)
    return {"status": "ok", "reason": None, "version": version,
            "updated_at": updated_at,
            "grades": {grade: value.to_document() for grade, value in grades.items()},
            "history": history, "skipped": skipped}


def _preserve_corrupt(target: Path) -> Path:
    """Keep a corrupt file beside the new one; never delete it."""
    stamp = datetime.now(tz=timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = target.with_name(f"{target.name}.corrupt-{stamp}")
    suffix = 1
    while backup.exists():
        backup = target.with_name(f"{target.name}.corrupt-{stamp}-{suffix}")
        suffix += 1
    try:
        os.replace(target, backup)
    except OSError as exc:
        raise TierOrderError("model_order_write_failed", "깨진 순서 파일을 옆에 남기지 못했습니다.") from exc
    _LOG.warning("model_order_corrupt_preserved name=%s", backup.name)
    return backup


def _load_for_write(registered: dict[str, frozenset[str]], path: Path | None = None,
                    *, recover: bool = False):
    document, code = _load_document(path)
    if code is None and document is not None:
        try:
            version, _updated_at, grades, history, _skipped = _parse_stored_document(document, registered)
            return version, grades, history
        except TierOrderError:
            code = "model_order_unreadable"
    if code is None:
        return 0, {}, []
    target = path or order_path()
    if recover and target.exists():
        _preserve_corrupt(target)
        return 0, {}, []
    raise TierOrderError(
        "model_order_unreadable",
        "저장된 순서 파일을 읽지 못해 아무것도 바꾸지 않았습니다. "
        "복구 표시와 함께 저장하면 깨진 파일을 옆에 남기고 새로 저장합니다.",
    )


def _atomic_write(target: Path, document: dict) -> None:
    """Replace the whole order file in one rename; never leave half a file."""
    text = json.dumps(document, ensure_ascii=False, indent=2) + "\n"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        handle, temp_path = tempfile.mkstemp(dir=str(target.parent), prefix=target.name + ".")
    except OSError as exc:
        raise TierOrderError("model_order_write_failed", "순서를 저장하지 못했습니다.") from exc
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temp_path, 0o600)
        os.replace(temp_path, target)
    except BaseException as exc:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        if isinstance(exc, OSError):
            raise TierOrderError("model_order_write_failed", "순서를 저장하지 못했습니다.") from exc
        raise


def _snapshot(version: int, grades: dict[str, GradeOrder], at: str) -> dict:
    return {"at": at, "version": version,
            "grades": {grade: value.to_document() for grade, value in grades.items()}}


def _document(version: int, grades: dict[str, GradeOrder], history: list[dict], at: str) -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "version": version,
        "updated_at": at,
        "grades": {grade: grades[grade].to_document() for grade in GRADES if grade in grades},
        "history": history[-HISTORY_KEEP:],
    }


def save_grades(
    payload_grades: object, *, expected_version: object,
    registered: dict[str, frozenset[str]], path: Path | None = None,
    recover: bool = False,
) -> dict:
    """Validate and save the given grades as one new version.

    A grade mapped to ``None`` drops its stored entry, so that grade answers
    the registry order again. A stale ``expected_version`` is refused without
    touching the file. A corrupt file is only replaced with ``recover=True``;
    the corrupt file is preserved beside the new one.
    """
    if not isinstance(payload_grades, dict) or not payload_grades:
        raise TierOrderError("model_order_invalid_shape", "바꿀 등급을 하나 이상 보내야 합니다.")
    with _WRITE_LOCK:
        version, current, history = _load_for_write(registered, path, recover=recover)
        if type(expected_version) is not int or expected_version != version:
            raise TierOrderError("model_order_version_conflict",
                                 "그사이 순서가 바뀌었습니다. 최신 상태를 다시 읽고 저장해 주세요.")
        merged = dict(current)
        for grade, raw in payload_grades.items():
            if grade not in GRADES:
                raise TierOrderError("model_order_invalid_grade", f"알 수 없는 등급입니다: {grade}")
            if raw is None:
                merged.pop(grade, None)
            else:
                merged[grade] = validate_grade(grade, raw, registered)
        at = _now()
        new_history = list(history)
        if version > 0:
            new_history.append(_snapshot(version, current, at))
        document = _document(version + 1, merged, new_history, at)
        _atomic_write(path or order_path(), document)
        clear_log_state()
        return document


def revert_grades(
    *, expected_version: object, history_version: object,
    registered: dict[str, frozenset[str]], path: Path | None = None,
) -> dict:
    """Save one history entry again as a new change."""
    if type(history_version) is not int:
        raise TierOrderError("model_order_invalid_shape", "되돌릴 이력 버전이 올바르지 않습니다.")
    with _WRITE_LOCK:
        version, current, history = _load_for_write(registered, path)
        if type(expected_version) is not int or expected_version != version:
            raise TierOrderError("model_order_version_conflict",
                                 "그사이 순서가 바뀌었습니다. 최신 상태를 다시 읽고 저장해 주세요.")
        target = next((entry for entry in history if entry["version"] == history_version), None)
        if target is None:
            raise TierOrderError("model_order_history_missing", "되돌릴 이력을 찾지 못했습니다.")
        try:
            restored = _validated_grades(target["grades"], registered)
        except TierOrderError as exc:
            raise TierOrderError("model_order_history_unusable",
                                 "그 이력의 순서는 지금 등록부로 되돌릴 수 없습니다: " + exc.message) from exc
        at = _now()
        new_history = list(history)
        new_history.append(_snapshot(version, current, at))
        document = _document(version + 1, restored, new_history, at)
        _atomic_write(path or order_path(), document)
        clear_log_state()
        return document
