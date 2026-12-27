from __future__ import annotations

import sys as _sys

# 로컬 venv에는 pytest가 없어 전역 Python의 pytest로 돌고, 그 환경에는 다른
# 작업대의 padiem-chat·korean-ai-code-agent가 editable로 설치되어 `app`과
# `kagent`가 남의 트리에서 읽힌다. 아래 어떤 import보다 먼저 이 저장소의
# 패키지들을 sys.path 맨 앞에 고정한다 — CI(올바른 venv)에서는 같은 내용이므로
# 동작이 바뀌지 않는다.
_repo_root = __import__("pathlib").Path(__file__).resolve().parents[3]
for _p in (
    str(_repo_root / "apps" / "padiem-chat"),
    str(_repo_root / "apps" / "korean-ai-code-agent" / "src"),
    str(_repo_root / "packages" / "padiem-ai-core"),
    str(_repo_root / "packages" / "padiem-control-plane"),
    # kagent·app이 import하는 엔진 클라이언트도 editable 설치본 없는 전역
    # Python 환경에서는 이 저장소의 소스를 쓴다 (CI와 동일 내용).
    str(_repo_root / "apps" / "padiem-ai-engine" / "clients" / "python"),
):
    if _p not in _sys.path:
        _sys.path.insert(0, _p)

# No test may change a real scheduled task, service or install folder of the PC it runs on: what a test starts and
# what it writes is looked at first. The guard is kept with the connector's tests and is loaded here by its path
# (apps/claw-connect/tests/_support): this folder's tests do not import that app. A tree that does not hold those
# files has nothing installed to guard, and nothing to load.
def _load_real_pc_guard(folder) -> None:
    import importlib.util

    for name in ("real_pc_gate", "real_pc_guard", "install_sandbox"):
        path = folder / (name + ".py")
        if name in _sys.modules or not path.is_file():
            continue
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        _sys.modules[name] = module
        spec.loader.exec_module(module)
    if "real_pc_guard" in _sys.modules:
        _sys.modules["real_pc_guard"].install()


_load_real_pc_guard(_repo_root / "apps" / "claw-connect" / "tests" / "_support")

import importlib
import json
import os
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from starlette import testclient as starlette_testclient

import app.model_policy as model_policy_module
from app.same_origin_guard import MUTATING_METHODS, expected_browser_origin
from padiem_control_plane import product_tier_routes as tier_routes
from padiem_control_plane import product_tier_routes_private

# A real same-origin browser always attaches Origin to a mutation, so an ASGI
# test client that omits it is not representing the traffic #3476 guards. The
# marker lets a test assert the missing-Origin case on purpose.
NO_BROWSER_ORIGIN_MARKER = "x-test-no-origin"

# #5002: JSON keeps the manifest out of the module import graph, so workflows
# that only collect a subset of this suite need no extra dependency.
_MODEL_PATH_MANIFEST = json.loads(
    (Path(__file__).resolve().parent / "model_path_manifest.json").read_text(
        encoding="utf-8"
    )
)
_MODEL_PATH_MARKERS = {
    module: _MODEL_PATH_MANIFEST["markers"][category]
    for module, category in _MODEL_PATH_MANIFEST["modules"].items()
}
_DEFAULT_MODEL_PATH_MARKER = _MODEL_PATH_MANIFEST["markers"][
    _MODEL_PATH_MANIFEST["default_category"]
]


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Attach exactly one #5002 execution-path marker per collected test."""
    for item in items:
        module = Path(str(item.fspath)).name
        item.add_marker(getattr(pytest.mark, _MODEL_PATH_MARKERS.get(module, _DEFAULT_MODEL_PATH_MARKER)))


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown():
    """Forget the lazily resolved names a test replaced on the connector lane.

    ``app.mcp_gateway_execution`` answers ``_PC_LANE_NAMES`` through a module
    ``__getattr__``. Undoing a ``monkeypatch`` of such a name writes the value it
    read into the module (pytest before 9.2), so the module stops asking the lane
    for the rest of the run. Whoever comes next then depends on which file ran
    before it. This runs after every fixture of the test is undone.
    """
    try:
        return (yield)
    finally:
        lane = _sys.modules.get("app.mcp_gateway_execution")
        for name in getattr(lane, "_PC_LANE_NAMES", ()):
            vars(lane).pop(name, None)


@pytest.fixture(autouse=True)
def _restore_process_environment() -> Iterator[None]:
    """Undo every direct ``os.environ`` write a test leaves behind.

    #7042 CI: a test that called ``build_app()`` let
    ``app.local_cpython._ensure_session_secret`` write
    ``PADIEM_CHAT_SESSION_SECRET`` straight into ``os.environ``. ``monkeypatch``
    only undoes its own ``setenv`` calls, so the next test compared Settings
    against a secret it never set. Each test now starts from the environment
    the previous test received.
    """
    before = dict(os.environ)
    try:
        yield
    finally:
        for name in list(os.environ):
            if name not in before:
                del os.environ[name]
        for name, value in before.items():
            if os.environ.get(name) != value:
                os.environ[name] = value


def _attach_reviewed_browser_origin(app: object, request: httpx.Request) -> None:
    if str(request.method).upper() not in MUTATING_METHODS:
        return
    if NO_BROWSER_ORIGIN_MARKER in request.headers:
        del request.headers[NO_BROWSER_ORIGIN_MARKER]
        return
    if request.headers.get("origin") is not None:
        return
    expected = expected_browser_origin(getattr(getattr(app, "state", None), "settings", None))
    if expected is not None:
        request.headers["origin"] = expected


@pytest.fixture(autouse=True)
def _simulate_same_origin_browser_mutations(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every ASGI test transport behave like a same-origin browser.

    Without this, #3476's Origin rule would be asserted only by
    ``test_3476_same_origin_guard.py`` and every unrelated cookie-authenticated
    mutation test would fail as a false positive. The expectation is read from
    the app under test, never hardcoded, so a test can never inject an Origin
    its own configuration would deny.
    """

    asgi_handle = httpx.ASGITransport.handle_async_request

    async def _asgi_handle(self: httpx.ASGITransport, request: httpx.Request):
        _attach_reviewed_browser_origin(self.app, request)
        return await asgi_handle(self, request)

    sync_handle = starlette_testclient._TestClientTransport.handle_request

    def _sync_handle(self: object, request: httpx.Request):
        _attach_reviewed_browser_origin(self.app, request)
        return sync_handle(self, request)

    monkeypatch.setattr(httpx.ASGITransport, "handle_async_request", _asgi_handle)
    monkeypatch.setattr(
        starlette_testclient._TestClientTransport,
        "handle_request",
        _sync_handle,
    )


_HOLD_POLICY_MODULES = {
    "test_attachments.py",
    "test_auth_history.py",
    "test_model_policy.py",
    "test_plus_space_bunny_image.py",
    "test_saved_outputs.py",
    "test_tier_route_consumer_coverage.py",
    "test_unassigned_profile_gate.py",
    # Derivation/identity tests that pin the real shared declaration, plus the
    # admin-gate tests that need the real executable set, must not run against
    # the synthetic Plus route.
    "test_product_tier_identity.py",
    "test_admin_model_select_261018.py",
    # Real owner-defined Free route test: synthetic Plus must not overwrite it.
    "test_free_member_chat_4317.py",
    # #5002: derives every B66 grade from the real shared active route.
    "test_b66_manual_model_choice_contract.py",
    # #5108: derives the static lane and the applied central route from the
    # real shared product-tier declaration.
    "test_5108_admin_route_projection.py",
    "test_5108_admin_route_revision_visibility.py",
    # #5108: the Chat route-execution gate is proven against the real shared
    # product-tier declaration, not the synthetic Plus route.
    "test_5108_chat_central_route_execution.py",
    # #5015: the orchestration route must preserve the real selected grade
    # (including the administrator exact model), so the synthetic Plus route
    # would erase the contract under test.
    "test_5015_orchestration_tier_model.py",
    # 예약 실행이 주인의 등급별 실제 등록부 라우트(plus 포함)를 모델 서버 요청에
    # 싣는지 보는 시험: 합성 Plus 라우트가 그 등급만 바꿔치기하면 안 된다.
    "test_cron_owner_grade_261222.py",
}


@pytest.fixture(autouse=True)
def _synthetic_plus_route_for_non_policy_contracts(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keep unrelated regressions independent from successor-model selection.

    Production source remains fail-closed with no executable Plus route. Tests whose
    purpose is to verify that HOLD state are excluded above. Every other Chat test
    gets one synthetic Plus route so it can keep testing its own contract.
    """

    module_name = Path(str(request.fspath)).name
    if module_name in _HOLD_POLICY_MODULES:
        return

    model_id = model_policy_module.DEFAULT_B14_MODEL_ID
    executable = frozenset({model_id})
    synthetic_route = tier_routes.ProductTierRoute(
        route_id="test.plus.synthetic.v1",
        status=tier_routes.ProductRouteStatus.EXECUTABLE,
        model_family="test",
        provider_id="test",
        model_id=model_id,
        evidence="test-only synthetic Plus route",
    )

    real_active_route_for = tier_routes.active_route_for
    real_effective_active_route_for = (
        product_tier_routes_private.effective_active_route_for
    )

    def _active_route_for(label: tier_routes.ProductTierLabel):
        if label is tier_routes.ProductTierLabel.PLUS:
            return synthetic_route
        return real_active_route_for(label)

    def _effective_route_for(label: tier_routes.ProductTierLabel):
        if label is tier_routes.ProductTierLabel.PLUS:
            return synthetic_route
        return real_effective_active_route_for(label)

    monkeypatch.setattr(
        product_tier_routes_private,
        "effective_active_route_for",
        _effective_route_for,
    )

    monkeypatch.setattr(
        model_policy_module,
        "EXECUTABLE_B14_MODEL_IDS",
        executable,
    )
    monkeypatch.setattr(tier_routes, "active_route_for", _active_route_for)

    # Runtime modules imported the route resolver by value, so patch those local
    # references too. Missing optional modules are harmless for unrelated tests.
    for module_name_to_patch in (
        "app.model_policy",
        "app.central_model_route_runtime",
        "app.claw_routes",
        "kagent.p01_adapter",
        "kagent.p01_orchestration_client",
    ):
        try:
            module_to_patch = importlib.import_module(module_name_to_patch)
        except ImportError:
            continue
        if hasattr(module_to_patch, "active_route_for"):
            monkeypatch.setattr(
                module_to_patch,
                "active_route_for",
                _active_route_for,
            )
        if hasattr(module_to_patch, "effective_active_route_for"):
            monkeypatch.setattr(
                module_to_patch,
                "effective_active_route_for",
                _effective_route_for,
            )

    for module_name_to_patch in (
        "kagent.p01_orchestration_client",
        "kagent.p01_approval_continuation",
    ):
        try:
            module_to_patch = importlib.import_module(module_name_to_patch)
        except ImportError:
            continue
        if hasattr(module_to_patch, "PADIEM_EXECUTABLE_MODEL_IDS"):
            monkeypatch.setattr(
                module_to_patch,
                "PADIEM_EXECUTABLE_MODEL_IDS",
                executable,
            )

    # A few tests imported immutable policy sets directly at module load time.
    module = request.module
    if hasattr(module, "active_route_for"):
        # #3767: a module that resolved the route by value at import time would
        # otherwise keep answering from the untouched declaration and defeat the
        # synthetic route this fixture installs. The genuine HOLD modules are
        # excluded above by ``_HOLD_POLICY_MODULES``.
        monkeypatch.setattr(module, "active_route_for", _active_route_for, raising=False)
    if hasattr(module, "EXECUTABLE_B14_MODEL_IDS"):
        monkeypatch.setattr(
            module,
            "EXECUTABLE_B14_MODEL_IDS",
            executable,
            raising=False,
        )
    if hasattr(module, "PADIEM_EXECUTABLE_MODEL_IDS"):
        monkeypatch.setattr(
            module,
            "PADIEM_EXECUTABLE_MODEL_IDS",
            executable,
            raising=False,
        )


@pytest.fixture
def cross_app_source_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep workspace packages visible to the cross-app subprocess from tests/."""
    root = Path(__file__).resolve().parents[3]
    paths = (root / "apps" / "korean-ai-code-agent" / "src",
             root / "packages" / "padiem-ai-core",
             root / "packages" / "padiem-control-plane",
             root / "apps" / "padiem-ai-engine" / "clients" / "python")
    existing = os.environ.get("PYTHONPATH", "")
    value = os.pathsep.join(str(path) for path in paths)
    monkeypatch.setenv("PYTHONPATH", value + (os.pathsep + existing if existing else ""))


@pytest.fixture(scope="session", autouse=True)
def _finish_migrated_template_session():
    """Clean only this pytest worker's immutable DB template files."""
    yield
    module = _sys.modules.get("_support.migrated_db_template")
    if module is not None:
        module.close_templates()

@pytest.fixture(scope="module", autouse=True)
def _no_test_server_outlives_its_module():
    """A module may not leave a test server running on a thread (#9315).

    Such a server keeps its event loop ticking through ``asyncio.sleep`` for
    the rest of the run, and a later test that swaps ``asyncio.sleep`` catches
    its ticks. It is stopped here and the module fails, by name.
    """
    from _support import server_threads

    before = server_threads.threads_now()
    yield
    left = server_threads.left_running(before)
    if left:
        server_threads.stop(left)
        pytest.fail("a test server was left running on a thread: "
                    + ", ".join(thread.name for thread, _ in left), pytrace=False)


# ── 외부 네트워크 기본 차단 (#5002) ──────────────────────────────────────
# 시험이 실제 DNS·실제 접속에 기대면 날짜나 네트워크 상태가 바뀔 때 같은
# 시험이 다른 얼굴을 한다(#9599). 루프백과 유닉스 소켓은 허용하고, 밖으로
# 나가려는 시도는 호스트를 밝힌 오류로 실패시킨다. 꼭 필요한 시험만
# @pytest.mark.allow_network 로 연다.

def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "allow_network: 외부 네트워크 접속을 허용하는 시험",
    )
    # #261223: 시험 모듈을 모으기 전에 한 번, 시험용 정적 서버가 연결을 이어 쓰게 한다.
    from _support import static_http_keep_alive

    static_http_keep_alive.install()


@pytest.fixture(autouse=True)
def _network_guard(request, monkeypatch):
    if "allow_network" in request.node.keywords:
        return
    import ipaddress
    import socket as _socket

    def _loopback(host) -> bool:
        if host is None or host == "" or host == "localhost" or (
            isinstance(host, str) and host.endswith(".localhost")
        ):
            return True
        try:
            return ipaddress.ip_address(host).is_loopback
        except Exception:
            return False

    def _is_ip(host) -> bool:
        try:
            ipaddress.ip_address(host)
            return True
        except Exception:
            return False

    def _blocked(host):
        raise OSError(f"시험이 외부 네트워크에 접속하려 함: {host}")

    _real_connect = _socket.socket.connect
    _real_connect_ex = _socket.socket.connect_ex
    _real_getaddrinfo = _socket.getaddrinfo
    _real_gethostbyname = _socket.gethostbyname
    _real_gethostbyname_ex = _socket.gethostbyname_ex

    def _connect(sock, address):
        if isinstance(address, str):  # AF_UNIX 경로
            return _real_connect(sock, address)
        host = address[0] if isinstance(address, tuple) and address else None
        if host is None or _loopback(host):
            return _real_connect(sock, address)
        _blocked(host)

    def _connect_ex(sock, address):
        if isinstance(address, str):
            return _real_connect_ex(sock, address)
        host = address[0] if isinstance(address, tuple) and address else None
        if host is None or _loopback(host):
            return _real_connect_ex(sock, address)
        _blocked(host)

    def _getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
        if host is None or _loopback(host) or (isinstance(host, str) and _is_ip(host)):
            return _real_getaddrinfo(host, port, family, type, proto, flags)
        raise _socket.gaierror(f"시험이 외부 네트워크에 접속하려 함: {host}")

    def _gethostbyname(host):
        if _loopback(host) or (isinstance(host, str) and _is_ip(host)):
            return _real_gethostbyname(host)
        _blocked(host)

    def _gethostbyname_ex(host):
        if _loopback(host) or (isinstance(host, str) and _is_ip(host)):
            return _real_gethostbyname_ex(host)
        _blocked(host)

    monkeypatch.setattr(_socket.socket, "connect", _connect)
    monkeypatch.setattr(_socket.socket, "connect_ex", _connect_ex)
    monkeypatch.setattr(_socket, "getaddrinfo", _getaddrinfo)
    monkeypatch.setattr(_socket, "gethostbyname", _gethostbyname)
    monkeypatch.setattr(_socket, "gethostbyname_ex", _gethostbyname_ex)
