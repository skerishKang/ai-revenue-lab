"""#7543 전수표 회귀 가드 — 새 프로세스 전역 상태·반복 작업이 생기면 실패한다.

11-17 전수표와 그 뒤 재조사에서 확인한 시동 훅·백그라운드 태스크·변경되는
모듈 전역을 여기에 고정한다. 새 항목이 추가되면 이 시험이 먼저 실패하므로
#7543 표에 판정을 적은 뒤 기대값을 갱신한다. 코드는 읽기만 하고 운영 설정이나
비밀값은 쓰지 않는다.
"""
from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"

# (파일, 훅, 등록 함수) -> 등록 횟수. 11-17 표의 S04/S36과 재조사 3건 포함.
HOOKS = {
    ("app_factory.py", "on_shutdown", "drain_background_runs"): 1,
    ("local_cpython.py", "on_shutdown", "_stop_bound_wal"): 1,
    ("local_cpython.py", "on_shutdown", "closure"): 4,
    ("local_cpython.py", "on_shutdown", "exchange_close"): 1,
    ("local_cpython.py", "on_shutdown", "stop_identity_cache_metrics"): 1,
    ("local_cpython.py", "on_startup", "_arm_identity_keepwarm_on_startup"): 1,
    ("local_cpython.py", "on_startup", "_bound_wal_on_startup"): 1,
    ("local_cpython.py", "on_startup", "_compose_oracle_mesh_return_source_on_startup"): 1,
    # #261201 판정: 큐 표식 드레인 루프 시작. 큐 클라이언트가 있을 때만 등록된다.
    ("local_cpython.py", "on_startup", "_start_context_mark_drain"): 1,
    # #261201 판정: 같은 루프를 종료 때 취소한다.
    ("local_cpython.py", "on_shutdown", "_stop_context_mark_drain"): 1,
    ("loop_stall_watchdog.py", "on_shutdown", "_stop"): 1,
    ("loop_stall_watchdog.py", "on_startup", "_start"): 1,
    ("lovetree_ops_outbox.py", "on_shutdown", "closure"): 1,
    ("lovetree_ops_outbox.py", "on_startup", "start"): 1,
    ("ops_alert_delivery.py", "on_shutdown", "closure"): 1,
    ("ops_alert_delivery.py", "on_startup", "start"): 1,
    ("pc_helper_maintenance_host.py", "on_shutdown", "closure"): 1,
    ("pc_helper_maintenance_host.py", "on_startup", "start"): 1,
    # #9124 판정: 큐에 남은 도우미 결과를 찾는 루프의 시작과 취소. 스위치가 켜졌을 때만 등록된다.
    ("pc_helper_result_store.py", "on_startup", "start_looking"): 1,
    ("pc_helper_result_store.py", "on_shutdown", "stop_looking"): 1,
}

# 파일별 asyncio.create_task 횟수. 요청 수명 태스크와 시동 루프를 함께 센다.
TASK_COUNTS = {
    "auth_validation_cache.py": 2,
    # #261221 판정: 실행 연장 1 + 실행 본 작업 1. 본 작업은 요청 수명 안에서
    # asyncio.wait로 끝나고, 연장이 먼저 끝나거나 finally 에서 cancel·await 한다.
    # 두 태스크 모두 워커 전역 상태를 남기지 않는다.
    "claw_routes.py": 2,
    "com2_pc_offer_relay.py": 2,
    "connector_account_shadow.py": 4,
    "document_convert_routes.py": 1,
    "identity_call_cache.py": 1,
    # #261201 판정: 큐 표식 드레인 루프 태스크 1개(종료 때 취소). 이전 1 + 1.
    "local_cpython.py": 2,
    "loop_stall_watchdog.py": 1,
    "lovetree_ops_outbox.py": 2,
    "ops_alert_delivery.py": 2,
    "pc_helper_maintenance_host.py": 1,
    # #261226 판정: PC 답을 받으면서 쓰는 대로 화면에 보내는 태스크 1개. 요청 하나 안에서만 돈다.
    # 화면이 떠나면 취소하고 끝날 때까지 기다린 뒤 닫는다. 서버 전체에 남는 상태는 없다.
    "pc_live_answer.py": 1,
    # #9124 판정: 큐에 남은 결과를 찾는 루프 1개(종료 때 취소, 워커마다 하나)와
    # 도우미의 끝난 결과 하나를 저장하는 태스크 1개(일감마다 하나, 완료 콜백으로 정리).
    # 서버가 도중에 꺼지면 태스크는 사라지지만 결과는 큐의 받은 보고와 도우미에 남는다. 둘 다 큐가
    # 확정한 뒤에만 지운다. 도우미의 다음 마지막 보고가 처음부터 다시 저장하고, 60초 뒤에는 실행기도
    # 가져간다. 도우미도 실행기도 없으면 다시 켜진 서버의 찾는 루프가 저장한다. 영수증 키와 메시지
    # 번호가 같아 두 번 저장되지 않는다. 루프가 기억하는 것은 없고 무엇이 남았는지는 큐가 안다.
    "pc_helper_result_store.py": 2,
    # #9565 판정: 등급 해석 단일 비행(single-flight) 태스크 1개. 완료 콜백으로 항목을 정리한다.
    "session_identity_cache.py": 1,
    "worker_cache_generation.py": 1,
}

# 실제로 값이 바뀌는 모듈 전역. 상수 표현식(__all__·_NO_STORE 등)은 제외.
STATEFUL_GLOBALS = {
    ("auth_shadow_verify.py", "_denylist"),
    ("auth_shadow_verify.py", "_refresh_state"),
    ("b66_ai_chat_routes.py", "_RECENT_TURNS"),
    ("chat_connector_tools.py", "_GRANT_CACHE"),
    ("claw_routes.py", "_CLAW_EXECUTE_IDEMPOTENCY_CACHE"),
    ("control_plane_identity_worker.py", "_generation_store"),
    ("control_plane_identity_worker.py", "_product_user_cache"),
    ("document_convert_routes.py", "_BACKGROUND_RUNS"),
    # #10328 판정: 문서를 읽는 자식 프로세스 중 쉬는 것. 워커마다 따로 두고 회원 내용은 담지
    # 않는다. 서버가 끝나면 자식도 표준 입력이 닫혀 끝난다.
    ("document_read_process.py", "_idle"),
    ("identity_cache_metrics.py", "_counts"),
    ("identity_cache_metrics.py", "_rpc_counts"),
    # #261226 판정: 지금 도는 질문을 그 PC 실행 번호로 찾는 기록용 표. 요청이 끝나면 지운다. 판정에 쓰지 않고,
    # 워커마다 따로 있어도 된다(다른 워커의 콜백은 자기 줄을 따로 남긴다).
    ("identity_call_map.py", "_open_runs"),
    # #9053: the 60 s connector-grade memory, deliberately per worker (a stale
    # answer only lasts one minute and no cross-worker write is added for it).
    ("member_grade_access.py", "_PC_TOOL_LIMITS_CACHE"),
    ("ops_pc_self_heal.py", "_reports"),
    ("owner_model_preview_routes.py", "_ROSTER_CACHE"),
    ("owner_model_preview_routes.py", "_ROSTER_LOCKS"),
    ("owner_model_preview_routes.py", "_ROSTER_REFRESH"),
    ("pc_scope_cache.py", "_CACHE"),
    ("pc_scope_cache.py", "_LOCKS"),
    ("tus_core.py", "_PATCH_LOCKS"),
    ("worker_cache_generation.py", "_DEFAULT_STORE"),
    ("worker_cache_generation.py", "_LAST_KNOWN"),
    # 기상청 단기예보 메모리 캐시. 같은 지역·같은 발표만 잠깐 재사용하고 새 발표가
    # 오면 비운다. 회원 내용과 인증키는 담지 않고 DB에도 쓰지 않는다.
    ("weather_forecast.py", "_FORECAST_CACHE"),
}

_MUTABLE = (ast.Dict, ast.List, ast.Set, ast.DictComp, ast.ListComp, ast.SetComp)
_LOCK_FACTORIES = {"Lock", "RLock", "Event", "Condition", "deque", "defaultdict",
                   "OrderedDict", "ContextVar", "Semaphore"}
_MUTATORS = {"append", "add", "clear", "update", "pop", "popitem", "setdefault",
             "remove", "extend", "insert", "discard"}


def _read_facts():
    hooks, tasks = Counter(), Counter()
    stateful = set()
    for path in sorted(APP.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        candidates = set()
        for node in tree.body:
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                value = node.value
                if (isinstance(value, _MUTABLE)
                        or (isinstance(value, ast.Call) and isinstance(value.func, ast.Name)
                            and value.func.id in _LOCK_FACTORIES)):
                    for target in targets:
                        if isinstance(target, ast.Name) and not target.id.startswith("__"):
                            candidates.add(target.id)
        mutated = set()
        for node in ast.walk(tree):
            if (isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name)
                    and isinstance(node.ctx, ast.Store) and node.value.id in candidates):
                mutated.add(node.value.id)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                func = node.func
                if (func.attr in _MUTATORS and isinstance(func.value, ast.Name)
                        and func.value.id in candidates):
                    mutated.add(func.value.id)
                if (func.attr in ("append", "insert") and isinstance(func.value, ast.Attribute)
                        and func.value.attr in ("on_startup", "on_shutdown")):
                    arg = node.args[0] if node.args else None
                    name = arg.id if isinstance(arg, ast.Name) else "closure"
                    hooks[(path.name, func.value.attr, name)] += 1
                if func.attr == "create_task":
                    tasks[path.name] += 1
            if isinstance(node, ast.Global):
                for name in node.names:
                    if name in candidates:
                        mutated.add(name)
        for name in mutated:
            stateful.add((path.name, name))
    return hooks, tasks, stateful


def test_lifespan_hooks_are_the_audited_set():
    hooks, _tasks, _globals = _read_facts()
    assert dict(hooks) == HOOKS, "새 시동 훅/반복 작업 — #7543 표에 판정을 추가할 것"


def test_background_task_sites_are_the_audited_set():
    _hooks, tasks, _globals = _read_facts()
    assert dict(tasks) == TASK_COUNTS, "새 asyncio.create_task — #7543 표에 판정을 추가할 것"


def test_stateful_module_globals_are_the_audited_set():
    _hooks, _tasks, stateful = _read_facts()
    assert stateful == STATEFUL_GLOBALS, "새 프로세스 전역 상태 — #7543 표에 판정을 추가할 것"


def test_pending_result_poll_tolerates_the_promotion_gap():
    from _support.worker_state_source import pending_result_poll_source

    source = pending_result_poll_source()
    assert "MAX_NOT_FOUND_ROUNDS" in source
    assert "response.status === 404" in source
