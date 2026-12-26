"""#5927 follow-up — the PADIEM app ↔ platform contract cannot drift silently.

The contract itself lives in `.github/scripts/padiem_apps_integration_contract.py`.
These tests do two things: prove it holds against the real source today, and prove
each guard actually fires when the source it pins changes. A contract that cannot
fail is not a boundary, so every check here is written as a refusal test.
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONTRACT = ROOT / ".github/scripts/padiem_apps_integration_contract.py"

spec = importlib.util.spec_from_file_location("padiem_apps_integration_contract", CONTRACT)
assert spec and spec.loader
contract = importlib.util.module_from_spec(spec)
spec.loader.exec_module(contract)


def swap(monkeypatch, name: str, content: str, tmp_path: Path) -> None:
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    monkeypatch.setattr(contract, name, path)


def test_the_platform_offers_exactly_what_the_contract_claims() -> None:
    assert contract.findings() == []


def test_the_route_set_is_closed_and_methods_are_not_widened() -> None:
    paths = {path for _name, _methods, path in contract.PLATFORM_ROUTES}
    assert paths == {
        "/api/auth/status",
        "/api/auth/password/login",
        "/api/chat",
        "/api/projects",
        "/api/projects/{project_id}/files",
        "/api/projects/{project_id}/files/{file_id}",
        "/api/projects/{project_id}/files/{file_id}/original",
    }
    # A contract route an app may not call is one that is not registered at all.
    assert "PLATFORM_ROUTE_FILE_DETAIL_MISSING" not in contract.findings()
    assert "PLATFORM_ROUTE_LOGIN_MISSING" not in contract.findings()
    # The app may sign a visitor in; it may not register one, reset a password or
    # end someone else's session. Those stay Chat's, not an app's.
    for beyond in ("/api/auth/password/register", "/api/auth/password/reset/request",
                   "/api/auth/logout", "/auth/google/callback"):
        assert beyond not in paths, beyond


def test_extracted_auth_owner_missing_route_still_fails_closed(tmp_path, monkeypatch) -> None:
    original = contract._read(contract.APP_FACTORY_AUTH)
    auth = 'Route("/api/auth/status", auth_status, methods=["GET"])'
    login = 'Route("/api/auth/password/login", password_login, methods=["POST"])'
    assert auth in original and login in original

    without_auth = original.replace(auth, 'Route("/removed/auth", auth_status, methods=["GET"])')
    assert without_auth != original
    swap(monkeypatch, "APP_FACTORY_AUTH", without_auth, tmp_path)
    assert "PLATFORM_ROUTE_AUTH_MISSING" in contract.findings()

    without_login = original.replace(login, 'Route("/removed/login", password_login, methods=["POST"])')
    assert without_login != original
    swap(monkeypatch, "APP_FACTORY_AUTH", without_login, tmp_path)
    assert "PLATFORM_ROUTE_LOGIN_MISSING" in contract.findings()


def test_the_ai_lane_is_the_existing_chat_lane_not_a_second_router() -> None:
    generate = next(entry for entry in contract.PLATFORM_ROUTES if entry[0] == "generate")
    assert generate[1:] == (("POST",), "/api/chat")
    # The AI authority is asserted by the proof + binding checks below rather than
    # by a second implementation here.
    assert "B14_SERVICE_PROOF_AUTHORITY_DRIFT" not in contract.findings()
    assert "B14_LANE_BINDING_DRIFT" not in contract.findings()


def test_extracted_chat_owner_missing_generate_fails_closed(tmp_path, monkeypatch) -> None:
    original = contract._read(contract.APP_FACTORY_CHAT)
    route = 'Route("/api/chat", api_chat, methods=["POST"])'
    assert route in original, "test must modify the real Chat owner"
    without = original.replace(route, 'Route("/removed/chat", api_chat, methods=["POST"])', 1)
    assert without != original
    swap(monkeypatch, "APP_FACTORY_CHAT", without, tmp_path)
    assert contract.findings() == ["PLATFORM_ROUTE_GENERATE_MISSING"]
    narrowed = original.replace(route, 'Route("/api/chat", api_chat, methods=["GET"])', 1)
    assert narrowed != original
    swap(monkeypatch, "APP_FACTORY_CHAT", narrowed, tmp_path)
    assert contract.findings() == ["PLATFORM_ROUTE_GENERATE_MISSING"]


def test_extracted_b66_route_scanner_reads_real_owner(tmp_path, monkeypatch) -> None:
    owner = contract._read(contract.APP_FACTORY_B66)
    route = 'Route("/api/b66/runtime-config", b66_runtime_config, methods=["GET"])'
    assert route in owner, "the real B66 owner must hold this route"
    assert tuple(contract._registered_methods("/api/b66/runtime-config")) == ("GET",)
    without = owner.replace(route, 'Route("/removed/b66", b66_runtime_config, methods=["GET"])', 1)
    assert without != owner
    swap(monkeypatch, "APP_FACTORY_B66", without, tmp_path)
    assert tuple(contract._registered_methods("/api/b66/runtime-config")) == ()
    assert contract.findings() == [], "B66 is not on the platform app route allowlist"


def test_extracted_claw_route_scanner_reads_real_owner(tmp_path, monkeypatch) -> None:
    owner = contract._read(contract.APP_FACTORY_CLAW)
    route = 'Route("/api/claw/manual-intake/execute", claw_manual_intake_execute, methods=["POST"])'
    assert route in owner, "the real Claw route owner must contain this registration"
    assert tuple(contract._registered_methods("/api/claw/manual-intake/execute")) == ("POST",)
    without = owner.replace(route, 'Route("/removed/claw", claw_manual_intake_execute, methods=["POST"])', 1)
    assert without != owner
    swap(monkeypatch, "APP_FACTORY_CLAW", without, tmp_path)
    assert tuple(contract._registered_methods("/api/claw/manual-intake/execute")) == ()
    assert contract.findings() == [], "Claw does not widen the app platform route allowlist"


def test_extracted_calendar_route_scanner_reads_real_owner(tmp_path, monkeypatch) -> None:
    owner = contract._read(contract.APP_FACTORY_CALENDAR)
    route = 'Route("/api/calendar/today", calendar_today, methods=["GET"])'
    assert route in owner, "the actual Calendar registrar owns this GET"
    assert tuple(contract._registered_methods("/api/calendar/today")) == ("GET",)
    without = owner.replace(route, 'Route("/removed/calendar", calendar_today, methods=["GET"])', 1)
    assert without != owner
    swap(monkeypatch, "APP_FACTORY_CALENDAR", without, tmp_path)
    assert tuple(contract._registered_methods("/api/calendar/today")) == ()
    assert contract.findings() == [], "Calendar does not change the platform allowlist"


def test_extracted_pc_source_owner_is_scanned_without_widening_platform(tmp_path, monkeypatch) -> None:
    owner = contract._read(contract.APP_FACTORY_PC)
    assert 'Route(PC_PAIRING_PATH, pc_pairing_issue, methods=["POST"])' in owner
    assert 'Route(PC_FILE_PATH, pc_file_exchange_file, methods=["GET"])' in owner
    # PC routes use named path constants. A synthetic literal probes the same
    # source scanner without changing product routes or broadening allowlists.
    path = "/__pc_source_owner_probe__"
    literal = 'Route("/__pc_source_owner_probe__", pc_pairing_issue, methods=["POST"])'
    assert literal not in owner
    swap(monkeypatch, "APP_FACTORY_PC", owner + "\n" + literal + "\n", tmp_path)
    assert tuple(contract._registered_methods(path)) == ("POST",)
    swap(monkeypatch, "APP_FACTORY_PC", owner, tmp_path)
    assert tuple(contract._registered_methods(path)) == ()
    assert contract.findings() == [], "PC routes are not platform-app allowlist entries"


def test_extracted_static_owner_is_scanned_without_widening_platform(tmp_path, monkeypatch) -> None:
    owner = contract._read(contract.APP_FACTORY_STATIC)
    assert 'Route(COUNCILLOR_REDIRECT_PATH, councillor_redirect, methods=["GET"])' in owner
    assert 'Mount("/", app=CachedStaticFiles(directory=str(STATIC_DIR), html=True), name="static")' in owner
    # Static route uses a named constant. A temporary literal verifies the
    # scanner reads the actual new owner without changing product routing.
    probe = "/__static_owner_source_probe__"
    literal = 'Route("/__static_owner_source_probe__", councillor_redirect, methods=["GET"])'
    assert literal not in owner
    swap(monkeypatch, "APP_FACTORY_STATIC", owner + "\n" + literal + "\n", tmp_path)
    assert tuple(contract._registered_methods(probe)) == ("GET",)
    swap(monkeypatch, "APP_FACTORY_STATIC", owner, tmp_path)
    assert tuple(contract._registered_methods(probe)) == ()
    assert contract.findings() == [], "Static route source does not broaden the platform allowlist"


def test_extracted_enrollment_owner_is_scanned_without_widening_platform(tmp_path, monkeypatch) -> None:
    owner = contract._read(contract.APP_FACTORY_ENROLLMENT)
    assert "if connector_owner_enrollment is not None:" in owner
    assert "routes[-1:-1] = list(reviewed_owner_enrollment_routes(connector_owner_enrollment))" in owner
    assert 'Route(CONNECTOR_TXT_READ_REQUEST_PATH, connector_txt_read_request, methods=["POST"])' in owner
    assert 'Route(CONNECTOR_ANDROID_FOLDERS_PATH, connector_android_folders, methods=["GET"])' in owner
    # Product routes use constants, so test the scanner with a synthetic literal.
    probe = "/__enrollment_source_owner_probe__"
    literal = 'Route("/__enrollment_source_owner_probe__", connector_txt_read_request, methods=["POST"])'
    assert literal not in owner
    swap(monkeypatch, "APP_FACTORY_ENROLLMENT", owner + "\n" + literal + "\n", tmp_path)
    assert tuple(contract._registered_methods(probe)) == ("POST",)
    swap(monkeypatch, "APP_FACTORY_ENROLLMENT", owner, tmp_path)
    assert tuple(contract._registered_methods(probe)) == ()
    assert contract.findings() == [], "Enrolled owner routes are not platform-app allowlist entries"


def test_extracted_oracle_mesh_owner_is_scanned_without_broadening_platform(tmp_path, monkeypatch) -> None:
    owner = contract._read(contract.APP_FACTORY_MESH)
    route = 'Route("/internal/claw/engine-desktop", oracle_mesh_engine_desktop_call, methods=["POST"])'
    assert route in owner, "the real conditional Mesh registrar owns this route"
    assert "if oracle_mesh_return_source is not None:" in owner
    assert tuple(contract._registered_methods("/internal/claw/engine-desktop")) == ("POST",)
    without = owner.replace(route, 'Route("/removed/mesh", oracle_mesh_engine_desktop_call, methods=["POST"])', 1)
    assert without != owner
    swap(monkeypatch, "APP_FACTORY_MESH", without, tmp_path)
    assert tuple(contract._registered_methods("/internal/claw/engine-desktop")) == ()
    assert contract.findings() == [], "Mesh is not part of the platform app route allowlist"


def test_extracted_shared_auth_comparison_owner_is_scanned_without_broadening_platform(tmp_path, monkeypatch) -> None:
    owner = contract._read(contract.APP_FACTORY_SHARED_AUTH_COMPARISON)
    assert "def register_shared_auth_comparison_routes(" in owner
    assert "if shared_auth_comparison_flow is not None:" in owner
    assert "routes[0:0] = shared_auth_comparison_flow.routes(enabled=True)" in owner
    # The injected flow owns its Route objects; probe this source-owner scanner with a synthetic literal.
    probe = "/__shared_auth_comparison_owner_probe__"
    literal = 'Route("/__shared_auth_comparison_owner_probe__", test_handler, methods=["GET"])'
    assert literal not in owner
    swap(monkeypatch, "APP_FACTORY_SHARED_AUTH_COMPARISON", owner + "\n" + literal + "\n", tmp_path)
    assert tuple(contract._registered_methods(probe)) == ("GET",)
    swap(monkeypatch, "APP_FACTORY_SHARED_AUTH_COMPARISON", owner, tmp_path)
    assert tuple(contract._registered_methods(probe)) == ()
    assert contract.findings() == [], "Injected comparison routes are not platform-app routes"


def test_extracted_shared_login_owner_is_scanned_without_broadening_platform(tmp_path, monkeypatch) -> None:
    owner = contract._read(contract.APP_FACTORY_SHARED_LOGIN)
    assert "def register_shared_login_routes(" in owner
    assert "if shared_login_flow is not None:" in owner
    assert "routes[0:0] = shared_login_flow.login_routes()" in owner
    # SharedLoginFlow owns the literal routes; probe the relocated source with a synthetic literal.
    probe = "/__shared_login_owner_probe__"
    literal = 'Route("/__shared_login_owner_probe__", test_handler, methods=["POST"])'
    assert literal not in owner
    swap(monkeypatch, "APP_FACTORY_SHARED_LOGIN", owner + "\n" + literal + "\n", tmp_path)
    assert tuple(contract._registered_methods(probe)) == ("POST",)
    swap(monkeypatch, "APP_FACTORY_SHARED_LOGIN", owner, tmp_path)
    assert tuple(contract._registered_methods(probe)) == ()
    assert contract.findings() == [], "Shared Login source is not a new platform-app route"


def test_work_scopes_are_routing_labels_and_an_unknown_one_is_refused(tmp_path, monkeypatch) -> None:
    real = contract._read(contract.REQUEST_CONTRACT)
    assert "grants no identity, tier" in real or "not an authentication input" in real

    widened = real.replace('_UTIL_SCOPES = frozenset({"speech", "sns", "meeting"})',
                           '_UTIL_SCOPES = frozenset({"speech", "sns", "meeting", "admin"})')
    assert widened != real
    swap(monkeypatch, "REQUEST_CONTRACT", widened, tmp_path)
    assert "WORK_SCOPE_AUTHORITY_DRIFT" in contract.findings()

    unrefused = real.replace(
        'raise BrowserRequestError("유틸 업무 식별자가 올바르지 않습니다.", reason="util_scope_invalid")',
        "pass")
    swap(monkeypatch, "REQUEST_CONTRACT", unrefused, tmp_path)
    assert "WORK_SCOPE_NOT_REFUSED" in contract.findings()


def test_the_calendar_branch_guard_cannot_be_softened(tmp_path, monkeypatch) -> None:
    routes = contract._read(contract.CHAT_ROUTES)
    softened = (
        # the shared judgement stops refusing a declared request, or lets a caller forget it
        ("CALENDAR_TURN", "    if util_scope is not None:\n", "    if False:\n"),
        ("CALENDAR_TURN", "util_scope: Any) -> CalendarTurn", "util_scope: Any = None) -> CalendarTurn"),
        # one lane stops handing over what the request declared
        ("CHAT_ROUTES", "    calendar_ask = calendar_turn(messages, timezone_name=timezone_name, util_scope=util_scope)",
         "    calendar_ask = calendar_turn(messages, timezone_name=timezone_name, util_scope=None)"),
        ("CHAT_ROUTES", "calendar_turn(messages, timezone_name=timezone_name, util_scope=util_scope).op",
         "calendar_turn(messages, timezone_name=timezone_name, util_scope=None).op"),
        ("CHAT_ROUTES", "    util_scope = declared_util_scope(raw)\n", "    util_scope = None\n"),
        # The stream must pass the original request, not an empty scope carrier.
        ("CHAT_ROUTES", "store, latest_user_text, raw, browser_project_id)\n",
         "store, latest_user_text, {}, browser_project_id)\n"),
        ("CHAT_ROUTES", "await _api_chat_stream_calendar(", "await bypass_calendar("),
        ("CHAT_ROUTES", "    calendar_response, util_scope, google_connector_turn = await",
         "    raw = {}\n    calendar_response, util_scope, google_connector_turn = await"),
        # one lane enters the calendar without the judgement
        ("CHAT_ROUTES", "    if needs_native_calendar and not native_read_moved_to_connector:\n",
         "    if calendar_store is not None and not native_read_moved_to_connector:\n"),
        ("CHAT_ROUTES", "    if needs_native_calendar:\n", "    if True:\n"),
        ("CHAT_ROUTES", "    if needs_native_calendar:\n", "    if needs_native_calendar or calendar_store:\n"),
        ("CHAT_ROUTES", '    needs_native_calendar = calendar_ask.op != "none"\n', "    needs_native_calendar = True\n"),
    )
    for owner, guard, without in softened:
        with monkeypatch.context() as patch:
            real = contract._read(getattr(contract, owner))
            assert guard in real, guard
            swap(patch, owner, real.replace(guard, without), tmp_path)
            assert contract.findings() == ["CALENDAR_BRANCH_NOT_GUARDED"], (owner, without)
    swap(monkeypatch, "CHAT_ROUTES", routes, tmp_path)
    assert contract.findings() == []


def test_the_origin_expectation_stays_server_owned(tmp_path, monkeypatch) -> None:
    """A bridge that forwarded the caller's Origin would empty this guard."""

    real = contract._read(contract.ORIGIN_GUARD)
    swap(monkeypatch, "ORIGIN_GUARD",
         real.replace("Only ``Settings.public_base_url`` is consulted",
                      "the request Host is consulted"), tmp_path)
    assert "ORIGIN_AUTHORITY_DRIFT" in contract.findings()

    unclassified = real.replace("**B — read-only (GET/HEAD):** out of scope", "**B:**")
    swap(monkeypatch, "ORIGIN_GUARD", unclassified, tmp_path)
    assert "ORIGIN_GUARD_CLASS_B_UNDOCUMENTED" in contract.findings()


def test_the_session_read_still_does_not_carry_a_user_id(tmp_path, monkeypatch) -> None:
    """The reason a separate origin needs same-host routing, not a new endpoint."""

    real = contract._read(contract.HISTORY)
    leaking = real.replace('return {"email": self.email, "name": self.display_name, "picture": self.picture_url}',
                           'return {"uid": self.user_id, "email": self.email,'
                           ' "name": self.display_name, "picture": self.picture_url}')
    assert leaking != real
    swap(monkeypatch, "HISTORY", leaking, tmp_path)
    assert "AUTH_STATUS_PROJECTION_CHANGED" in contract.findings()


def test_the_storage_ceilings_and_media_are_the_existing_ones(tmp_path, monkeypatch) -> None:
    swap(monkeypatch, "PROJECT_FILE_ROUTES",
         contract._read(contract.PROJECT_FILE_ROUTES).replace(
             "MAX_PROJECT_FILE_BODY_BYTES = 2_359_296",
             "MAX_PROJECT_FILE_BODY_BYTES = 999"),
         tmp_path)
    assert "STORED_BODY_LIMIT_DRIFT" in contract.findings()

    swap(monkeypatch, "PROJECT_FILES",
         contract._read(contract.PROJECT_FILES).replace("PROJECT_FILE_MAX_TEXT_BYTES = 2_097_152",
                                                        "PROJECT_FILE_MAX_TEXT_BYTES = 10"),
         tmp_path)
    assert "STORED_TEXT_BYTES_LIMIT_DRIFT" in contract.findings()

    narrowed = contract._read(contract.DOCUMENT_NORMALIZATION).replace('"application/json": frozenset({".json"}),', "")
    swap(monkeypatch, "DOCUMENT_NORMALIZATION", narrowed, tmp_path)
    assert "STORED_TEXT_MEDIA_JSON_UNAVAILABLE" in contract.findings()


def test_a_new_canonical_product_id_cannot_be_assumed(tmp_path, monkeypatch) -> None:
    real = contract._read(contract.IDENTITY_AUTHORITY)
    widened = real.replace('frozenset({"b62", "b54-padiem-claw", "lovetree-4-0", "b61", "global-classroom"})',
                           'frozenset({"b62", "b54-padiem-claw", "lovetree-4-0", "b61", "global-classroom", "b72"})')
    assert widened != real
    swap(monkeypatch, "IDENTITY_AUTHORITY", widened, tmp_path)
    assert "IDENTITY_PRODUCT_ALLOWLIST_DRIFT" in contract.findings()


def test_a_link_only_product_cannot_be_quietly_promoted(tmp_path, monkeypatch) -> None:
    # 7541: b61 and global-classroom are admitted for account-number issuance
    # only. Dropping either from the link-only tier would hand it sessions and
    # the reverse lookup.
    real = contract._read(contract.IDENTITY_AUTHORITY)
    for remaining in ('{}', '{"b61"}', '{"global-classroom"}'):
        promoted = real.replace(
            '_LINK_ONLY_PRODUCTS: frozenset[str] = frozenset({"b61", "global-classroom"})',
            f'_LINK_ONLY_PRODUCTS: frozenset[str] = frozenset({remaining})')
        assert promoted != real
        swap(monkeypatch, "IDENTITY_AUTHORITY", promoted, tmp_path)
        assert "IDENTITY_PRODUCT_ALLOWLIST_DRIFT" in contract.findings(), remaining


def test_a_missing_platform_route_is_reported_by_name(tmp_path, monkeypatch) -> None:
    owner = contract._read(contract.APP_FACTORY_PROJECTS)
    needle = 'Route("/api/projects/{project_id}/files/{file_id}",'
    assert needle in owner, "owner moved without the file-detail guard"
    swap(monkeypatch, "APP_FACTORY_PROJECTS", owner.replace(needle, 'Route("/removed",'), tmp_path)
    assert contract.findings() == ["PLATFORM_ROUTE_FILE_DETAIL_MISSING"]


def test_extracted_project_routes_each_fail_closed_when_removed(tmp_path, monkeypatch) -> None:
    owner = contract._read(contract.APP_FACTORY_PROJECTS)
    for label, path in (
        ("PROJECTS", "/api/projects"),
        ("FILES", "/api/projects/{project_id}/files"),
        ("FILE_DETAIL", "/api/projects/{project_id}/files/{file_id}"),
        ("FILE_ORIGINAL", "/api/projects/{project_id}/files/{file_id}/original"),
    ):
        needle = f'Route("{path}",'
        assert needle in owner, (label, "removed test target")
        changed = owner.replace(needle, 'Route("/removed/by-contract-test",', 1)
        assert changed != owner
        swap(monkeypatch, "APP_FACTORY_PROJECTS", changed, tmp_path)
        assert contract.findings() == [f"PLATFORM_ROUTE_{label}_MISSING"], label


def test_the_cli_reports_exact_then_drift(tmp_path, monkeypatch) -> None:
    assert contract.main(["check"]) == 0
    assert contract.main(["describe"]) == 0
    # The original facade no longer owns any PLATFORM_ROUTES after PR6.
    # Mutate the actual Chat owner so this CLI guard still proves refusal.
    swap(monkeypatch, "APP_FACTORY_CHAT", "", tmp_path)
    assert contract.findings() == ["PLATFORM_ROUTE_GENERATE_MISSING"]
    assert contract.main(["check"]) == 1


def test_no_app_side_duplicate_of_the_platform_authorities() -> None:
    """An app must not grow its own copy of the model router, the session cookie
    or the file store while this contract exists."""

    auth_source = contract._read(ROOT / "apps/padiem-chat/app/auth.py")
    assert "padiem_session" in auth_source
    assert "SESSION_COOKIE" in auth_source
    assert "_UTIL_SCOPES" in contract._read(contract.REQUEST_CONTRACT)

    # The Chat Worker's own session cookie name stays single-sourced.
    cookie_declarations = [
        p for p in (ROOT / "apps/padiem-chat/app").glob("*.py")
        if "SESSION_COOKIE = " in p.read_text(encoding="utf-8")
    ]
    assert [p.name for p in cookie_declarations] == ["auth.py"]


def test_the_checker_runs_as_a_plain_script() -> None:
    done = subprocess.run([sys.executable, str(CONTRACT), "check"],
                          capture_output=True, text=True, encoding="utf-8", check=False)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "PADIEM_APPS_CONTRACT=EXACT" in done.stdout
    assert "PRODUCTION_MUTATION=0" in done.stdout
    payload = json.loads(subprocess.run([sys.executable, str(CONTRACT), "describe"],
                                        capture_output=True, text=True, encoding="utf-8", check=False).stdout)
    assert payload["work_scopes"] == ["meeting", "sns", "speech"]
    assert payload["max_stored_body_bytes"] == 2_359_296
    assert payload["max_stored_text_bytes"] == 2_097_152
