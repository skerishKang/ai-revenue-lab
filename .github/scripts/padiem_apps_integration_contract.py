#!/usr/bin/env python3
"""Single authority for how a PADIEM app connects to the existing platform.

An app here means an independently entered product surface (the 의원3종 entry is the
first): it owns its own work logic and screens, and it reaches PADIEM's existing
authentication, AI execution and project-file storage through the routes that
already serve Chat today. It does not get a second login, a second model router or
a second store.

This module is that boundary in one place, so an app, a reviewer and CI read the
same numbers instead of each keeping a copy. It lives under `.github` on purpose:
cross-product operational machinery belongs to the repository operations layer
(docs/architecture/PADIEM_AI_CAPABILITY_OWNERSHIP_REGISTRY_v1.md, IP-CONTROL
section), which also fixes `NEW_PYTHON_PACKAGE_FOR_DEPLOYMENT_RUNTIME = NO`.

`check` reads the real source and refuses on drift; it never mutates anything.
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path
from typing import Iterable

ROOT = Path(__file__).resolve().parents[2]

CHAT = ROOT / "apps/padiem-chat"
REQUEST_CONTRACT = CHAT / "app/request_contract.py"
CHAT_ROUTES = CHAT / "app/chat_routes.py"
CALENDAR_TURN = CHAT / "app/native_calendar_turn.py"
APP_FACTORY = CHAT / "app/app_factory.py"
APP_FACTORY_AUTH = CHAT / "app/app_factory_routes_auth.py"
APP_FACTORY_PROJECTS = CHAT / "app/app_factory_routes_projects.py"
APP_FACTORY_CHAT = CHAT / "app/app_factory_routes_chat.py"
APP_FACTORY_B66 = CHAT / "app/app_factory_routes_b66.py"
APP_FACTORY_CLAW = CHAT / "app/app_factory_routes_claw.py"
APP_FACTORY_CALENDAR = CHAT / "app/app_factory_routes_calendar.py"
APP_FACTORY_PC = CHAT / "app/app_factory_routes_pc.py"
APP_FACTORY_STATIC = CHAT / "app/app_factory_routes_static.py"
APP_FACTORY_ENROLLMENT = CHAT / "app/app_factory_routes_enrollment.py"
APP_FACTORY_MESH = CHAT / "app/app_factory_routes_mesh.py"
APP_FACTORY_SHARED_AUTH_COMPARISON = CHAT / "app/app_factory_routes_shared_auth_comparison.py"
APP_FACTORY_SHARED_LOGIN = CHAT / "app/app_factory_routes_shared_login.py"
HISTORY = CHAT / "app/history_types.py"
ORIGIN_GUARD = CHAT / "app/same_origin_guard.py"
PROJECT_FILE_ROUTES = CHAT / "app/project_file_routes.py"
PROJECT_FILES = CHAT / "app/project_files.py"
B14_PROOF = CHAT / "app/b14_service_proof.py"
WRANGLER = CHAT / "wrangler.toml"
DOCUMENT_NORMALIZATION = ROOT / "packages/padiem-ai-core/padiem_ai_core/document_normalization.py"
IDENTITY_AUTHORITY = ROOT / "packages/padiem-control-plane/identity_authority_worker.py"

#: The only platform routes an app may call. `/api/chat` is the AI lane: B14
#: routing, the model policy and the UsageGate all stay behind it. `/api/auth/status`
#: is the session read and `/api/auth/password/login` is the SAME session's credential
#: entry, so an app can sign a visitor in inside its own page (#5942) without a second
#: login system; signup, reset and logout stay with Chat.
PLATFORM_ROUTES: tuple[tuple[str, tuple[str, ...], str], ...] = (
    ("auth", ("GET",), "/api/auth/status"),
    ("login", ("POST",), "/api/auth/password/login"),
    ("generate", ("POST",), "/api/chat"),
    ("projects", ("GET", "POST"), "/api/projects"),
    ("files", ("GET", "POST"), "/api/projects/{project_id}/files"),
    ("file_detail", ("GET", "DELETE"), "/api/projects/{project_id}/files/{file_id}"),
    ("file_original", ("GET",), "/api/projects/{project_id}/files/{file_id}/original"),
)

#: Work identifiers accepted on the AI lane. Each is a routing label only: it lets
#: a declared request skip the shared native-calendar branch, which classifies a
#: second time inside `try_native_calendar_chat`, and it grants no identity, tier,
#: entitlement or tool scope. A new app adds its identifiers here and to
#: `_UTIL_SCOPES` in the same change; an unknown identifier is refused before any
#: model call, so an app cannot widen the set at runtime.
WORK_SCOPES = frozenset({"speech", "sns", "meeting"})

#: What the existing project-file contract accepts and enforces for an app.
STORED_TEXT_MEDIA = frozenset({"text/plain", "text/markdown", "text/csv", "application/json"})
STORED_IMAGE_MEDIA = frozenset({"image/png", "image/jpeg", "image/webp"})
#: #5882 PR-E — the storage ceiling is D1's per-row limit (2 MiB), measured in
#: bytes, plus the bounded JSON envelope the file route allows around one row's
#: text. It was 160,000 bytes and 40,000 characters before 077; both were
#: arbitrary and refused bodies D1 would hold.
MAX_STORED_BODY_BYTES = 2_359_296
MAX_STORED_TEXT_BYTES = 2_097_152

#: Canonical identity products the Control Plane admits today. An app that ever
#: needs its own canonical product id must change that allowlist and its
#: Production environment together; recording the current set here is what keeps
#: an app from quietly assuming such an id exists.
IDENTITY_PRODUCTS = frozenset({"b62", "b54-padiem-claw", "lovetree-4-0", "b61", "global-classroom"})

#: Products admitted only so the common login can obtain an account number
#: for a first-time user (#7541). They hold a product link and nothing else:
#: no session, no reverse lookup. Moving a product in or out of this tier is
#: a change to the same allowlist and is reported as the same drift.
IDENTITY_LINK_ONLY_PRODUCTS = frozenset({"b61", "global-classroom"})

#: Restated in the contract document; kept here so a reader cannot mistake an
#: app-side convenience for a new authority.
FORBIDDEN = (
    "a second session, login or token scheme",
    "forwarding a browser Origin to satisfy the same-origin guard",
    "a direct B14 dispatch without the service proof B14 requires",
    "a new store, table, bucket or Business number",
)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _quoted_set(text: str) -> frozenset[str]:
    return frozenset(value.strip().strip("\"'") for value in text.split(",") if value.strip())


def _assigned_int(source: str, name: str) -> int | None:
    match = re.search(rf"^{name} = ([0-9_]+)", source, re.M)
    return None if match is None else int(match.group(1).replace("_", ""))


def _registered_methods(path: str) -> Iterable[str]:
    # Route registrars now have auth, projects and chat owners (PR3, PR5, PR6).
    # Scan every real source owner; missing or narrowed routes fail closed.
    for source in (APP_FACTORY, APP_FACTORY_AUTH, APP_FACTORY_PROJECTS, APP_FACTORY_CHAT, APP_FACTORY_B66, APP_FACTORY_CLAW, APP_FACTORY_CALENDAR, APP_FACTORY_PC, APP_FACTORY_STATIC, APP_FACTORY_ENROLLMENT, APP_FACTORY_MESH, APP_FACTORY_SHARED_AUTH_COMPARISON, APP_FACTORY_SHARED_LOGIN):
        for line in _read(source).splitlines():
            if f'Route("{path}",' in line:
                return re.findall(r'"([A-Z]+)"', line.split("Route(", 1)[1])
    return ()


def _util_scopes() -> frozenset[str] | None:
    match = re.search(r"_UTIL_SCOPES = frozenset\(\{([^}]*)\}\)", _read(REQUEST_CONTRACT))
    return None if match is None else _quoted_set(match.group(1))


def _calls(tree: ast.AST, name: str) -> list[ast.Call]:
    return [node for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == name]


def _judges_with_the_declared_scope(function: ast.AST) -> bool:
    """Every ``calendar_turn`` call here receives the scope the request declared."""

    declared = {"declared_util_scope(raw)"}
    assigned: dict[str, list[str]] = {}
    for node in ast.walk(function):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                assigned.setdefault(ast.unparse(target), []).append(ast.unparse(node.value))
    declared |= {name for name, values in assigned.items() if set(values) == {"declared_util_scope(raw)"}}
    calls = _calls(function, "calendar_turn")
    return bool(calls) and all(
        any(item.arg == "util_scope" and ast.unparse(item.value) in declared for item in call.keywords)
        for call in calls)


def _enters_the_calendar_only_when_judged(function: ast.AST) -> bool:
    """The calendar runs only under ``if needs_native_calendar``, set from that judgement."""

    values = [ast.unparse(node.value) for node in ast.walk(function) if isinstance(node, ast.Assign)
              and [ast.unparse(target) for target in node.targets] == ["needs_native_calendar"]]
    judged = {ast.unparse(node.targets[0]) for node in ast.walk(function) if isinstance(node, ast.Assign)
              and _calls(node.value, "calendar_turn") and isinstance(node.value, ast.Call)
              and isinstance(node.value.func, ast.Name)}
    allowed = {f"{name}.op != 'none'" for name in judged}
    if len(values) != 1 or not (
        values[0] in allowed
        or values[0].startswith("calendar_turn(") and values[0].endswith(").op != 'none'")
    ):
        return False
    inside: set[ast.Call] = set()
    for node in ast.walk(function):
        if not isinstance(node, ast.If):
            continue
        parts = node.test.values if (
            isinstance(node.test, ast.BoolOp) and isinstance(node.test.op, ast.And)) else [node.test]
        if any(ast.unparse(part) == "needs_native_calendar" for part in parts):
            for child in node.body:
                inside.update(_calls(child, "try_native_calendar_chat"))
    calls = _calls(function, "try_native_calendar_chat")
    return bool(calls) and set(calls) == inside


def _calendar_branch_guarded() -> bool:
    """A request that declares its work identifier never reaches the native calendar.

    `try_native_calendar_chat` classifies the text a second time without knowing the
    identifier, so the caller must keep the declared request out. The judgement lives in
    `native_calendar_turn.calendar_turn`: it refuses any declared scope before it reads
    the text. Both chat handlers must pass the declared scope without a default.
    """

    turn = next((node for node in ast.parse(_read(CALENDAR_TURN)).body
                 if isinstance(node, ast.FunctionDef) and node.name == "calendar_turn"), None)
    if turn is None:
        return False
    scope = [default for item, default in zip(turn.args.kwonlyargs, turn.args.kw_defaults)
             if item.arg == "util_scope"]
    if scope != [None]:
        return False
    refusal = next((at for at, node in enumerate(turn.body) if isinstance(node, ast.If)
                    and ast.unparse(node.test) == "util_scope is not None"), None)
    if refusal is None or [ast.unparse(node) for node in turn.body[refusal].body] != ["return left_to_the_model"]:
        return False
    before = turn.body[:refusal]
    if "left_to_the_model = CalendarTurn('none', latest)" not in [ast.unparse(node) for node in before] or any(
            isinstance(node, ast.Return) for item in before for node in ast.walk(item)):
        return False

    routes = ast.parse(_read(CHAT_ROUTES))
    lanes = {node.name: node for node in routes.body
             if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
             and (_calls(node, "calendar_turn") or _calls(node, "try_native_calendar_chat"))}
    if set(lanes) != {"_api_chat_stream_calendar", "api_chat"}:
        return False
    # The streaming handler extracts the request and delegates calendar routing.
    # Checking only the callee would miss a caller that discarded the work label.
    stream = next((node for node in routes.body if isinstance(node, ast.AsyncFunctionDef)
                   and node.name == "_api_chat_stream_body"), None)
    helper = lanes["_api_chat_stream_calendar"]
    parameters = [arg.arg for arg in helper.args.args]
    if stream is None or "raw" not in parameters:
        return False
    calls = _calls(routes, helper.name)
    if len(calls) != 1 or calls != _calls(stream, helper.name):
        return False
    bindings = [node for node in ast.walk(stream) if isinstance(node, ast.Name)
                and node.id == "raw" and isinstance(node.ctx, ast.Store)]
    if len(bindings) != 1 or not any(
        isinstance(node, ast.Assign) and ast.unparse(node.value) == "intake_values"
        and isinstance(node.targets[0], ast.Tuple) and node.targets[0].elts
        and node.targets[0].elts[0] is bindings[0] and node.lineno < calls[0].lineno
        for node in stream.body
    ):
        return False
    arguments = dict(zip(parameters, calls[0].args))
    raw = arguments.get("raw")
    return isinstance(raw, ast.Name) and raw.id == "raw" and all(
        _judges_with_the_declared_scope(lane) and _enters_the_calendar_only_when_judged(lane)
        for lane in lanes.values()
    )


def findings() -> list[str]:
    """Drift codes, empty when the platform still offers what this contract claims."""

    drift: list[str] = []

    for name, methods, path in PLATFORM_ROUTES:
        registered = set(_registered_methods(path))
        if not registered or not set(methods) <= registered:
            drift.append(f"PLATFORM_ROUTE_{name.upper()}_MISSING")

    if _util_scopes() != WORK_SCOPES:
        drift.append("WORK_SCOPE_AUTHORITY_DRIFT")
    if 'raise BrowserRequestError("유틸 업무 식별자가 올바르지 않습니다.", reason="util_scope_invalid")' not in _read(REQUEST_CONTRACT):
        drift.append("WORK_SCOPE_NOT_REFUSED")
    if not _calendar_branch_guarded():
        drift.append("CALENDAR_BRANCH_NOT_GUARDED")

    guard = _read(ORIGIN_GUARD)
    if "Only ``Settings.public_base_url`` is consulted" not in guard:
        # The expected Origin comes from reviewed server config only. A bridge
        # that forwards a caller's Origin would empty this guard.
        drift.append("ORIGIN_AUTHORITY_DRIFT")
    if "**B — read-only (GET/HEAD):** out of scope" not in guard:
        drift.append("ORIGIN_GUARD_CLASS_B_UNDOCUMENTED")

    history = _read(HISTORY)
    projected = re.search(r"def public_dict\(self\)[^\n]*\n\s+return (\{[^}]*\})", history)
    fields = set() if projected is None else set(re.findall(r'"([a-z_]+)":', projected.group(1)))
    if fields != {"email", "name", "picture"}:
        # The session read keeps not carrying a user id. That is why an app cannot
        # trade this route for identity, and why a separate origin is stopped by
        # the host-only cookie rather than by this endpoint.
        drift.append("AUTH_STATUS_PROJECTION_CHANGED")

    body_limit = _assigned_int(_read(PROJECT_FILE_ROUTES), "MAX_PROJECT_FILE_BODY_BYTES")
    text_limit = _assigned_int(_read(PROJECT_FILES), "PROJECT_FILE_MAX_TEXT_BYTES")
    if body_limit != MAX_STORED_BODY_BYTES:
        drift.append("STORED_BODY_LIMIT_DRIFT")
    if text_limit != MAX_STORED_TEXT_BYTES:
        drift.append("STORED_TEXT_BYTES_LIMIT_DRIFT")
    if set(re.findall(r'"(image/[a-z]+)"', _read(PROJECT_FILES))) != STORED_IMAGE_MEDIA:
        drift.append("STORED_IMAGE_MEDIA_DRIFT")
    normalization = _read(DOCUMENT_NORMALIZATION)
    for media in sorted(STORED_TEXT_MEDIA):
        if f'"{media}"' not in normalization:
            drift.append(f"STORED_TEXT_MEDIA_{media.rsplit('/', 1)[-1].upper()}_UNAVAILABLE")

    proof = _read(B14_PROOF)
    if "X-Padiem-B14-Proof" not in proof or "HMAC-SHA256" not in proof:
        drift.append("B14_SERVICE_PROOF_AUTHORITY_DRIFT")
    wrangler = _read(WRANGLER)
    # 2026-11-10 Cloudflare B14 Worker retirement: the B14 lane calls the COM2
    # B14 over its public origin, so the contract requires the HTTPS upstream
    # switch plus the retained caller proof secret, and refuses the removed
    # Cloudflare-side service binding coming back.
    if 'B14_UPSTREAM_MODE = "https"' not in wrangler or "https://b14.padiem.net" not in wrangler:
        drift.append("B14_LANE_UPSTREAM_SWITCH_DRIFT")
    if "PADIEM_B14_SERVICE_PROOF_SECRET" not in wrangler:
        drift.append("B14_LANE_BINDING_DRIFT")
    if 'binding = "B14_SERVICE"' in wrangler:
        drift.append("B14_LANE_BINDING_DRIFT")

    allowed = re.search(
        r"_ALLOWED_PRODUCTS: frozenset\[str\] = frozenset\(\{([^}]*)\}\)", _read(IDENTITY_AUTHORITY)
    )
    link_only = re.search(
        r"_LINK_ONLY_PRODUCTS: frozenset\[str\] = frozenset\(\{([^}]*)\}\)", _read(IDENTITY_AUTHORITY)
    )
    if (
        allowed is None
        or _quoted_set(allowed.group(1)) != IDENTITY_PRODUCTS
        or link_only is None
        or _quoted_set(link_only.group(1)) != IDENTITY_LINK_ONLY_PRODUCTS
    ):
        drift.append("IDENTITY_PRODUCT_ALLOWLIST_DRIFT")

    return drift


def summary() -> dict[str, object]:
    return {
        "platform_routes": [f"{'|'.join(methods)} {path}" for _name, methods, path in PLATFORM_ROUTES],
        "work_scopes": sorted(WORK_SCOPES),
        "stored_text_media": sorted(STORED_TEXT_MEDIA),
        "stored_image_media": sorted(STORED_IMAGE_MEDIA),
        "max_stored_body_bytes": MAX_STORED_BODY_BYTES,
        "max_stored_text_bytes": MAX_STORED_TEXT_BYTES,
        "identity_products": sorted(IDENTITY_PRODUCTS),
        "identity_link_only_products": sorted(IDENTITY_LINK_ONLY_PRODUCTS),
        "forbidden": list(FORBIDDEN),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("check", "describe"), nargs="?", default="check")
    args = parser.parse_args(argv)

    if args.command == "describe":
        print(json.dumps(summary(), ensure_ascii=False, indent=2))
        return 0

    drift = findings()
    if drift:
        print("PADIEM_APPS_CONTRACT=DRIFT:" + ",".join(sorted(drift)))
        return 1
    print("PADIEM_APPS_CONTRACT=EXACT")
    print(f"PADIEM_APPS_CONTRACT_ROUTES={len(PLATFORM_ROUTES)}")
    print("PADIEM_APPS_CONTRACT_WORK_SCOPES=" + ",".join(sorted(WORK_SCOPES)))
    print("PRODUCTION_MUTATION=0")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
