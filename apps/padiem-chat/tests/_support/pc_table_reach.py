"""저장소 메서드마다 큐 전용 표에 닿는 SQL 을 코드에서 뽑는다(실행하지 않는다).

메서드가 부르는 저장소 메서드와 app 모듈 함수, 이름으로 참조한 모듈 상수까지 따라간다.
이름이 같은 메서드는 모두 따라가므로 실제보다 넓게 잡힐 수는 있어도 놓치지는 않는다.
"""
from __future__ import annotations

import ast
import dis
import importlib
import inspect
import textwrap
import types

from app.pc_store_guard import _TABLE

#: 호출자가 준 SQL 을 실행만 하는 도우미가 옛 열 호환 검사에 쓰는 문자열. SQL 이 아니다.
EXECUTOR_LITERALS = {
    (f"StoreCore.{name}", literal)
    for name in ("_first", "_run", "_all")
    for literal in ("oracle_mesh_dispatch", "INSERT INTO oracle_mesh_dispatch",
                    "UPDATE oracle_mesh_dispatch")
}


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _strings(key)
            yield from _strings(item)
    elif isinstance(value, (tuple, list, set, frozenset)):
        for item in value:
            yield from _strings(item)


def _implementations(store, name):
    """상속 순서에 있는 같은 이름의 구현 전부(super 호출 포함)."""
    for klass in store.__mro__:
        value = klass.__dict__.get(name)
        if isinstance(value, (staticmethod, classmethod)):
            value = value.__func__
        if isinstance(value, property):
            value = value.fget
        if isinstance(value, types.FunctionType):
            yield value


def dispatch_names(function):
    """큐에 묻는 이름. 이 호출은 Chat DB 로 가지 않는다.

    ``store._dispatch("이름")`` 과, 그것을 ``dispatch_lookup`` 인자로 받은 함수의 호출이다.
    """
    tree = ast.parse(textwrap.dedent(inspect.getsource(function)))
    return {
        node.args[0].value for node in ast.walk(tree)
        if isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant)
        and (getattr(node.func, "attr", None) == "_dispatch"
             or getattr(node.func, "id", None) == "dispatch_lookup")
    }


def _imported(function, module, name):
    package = function.__module__.rpartition(".")[0]
    for candidate in (f"{package}.{module}", module):
        try:
            return getattr(importlib.import_module(candidate), name, None)
        except ImportError:
            continue
    return None


def _step(store, function):
    tables, edges = set(), []
    asked = dispatch_names(function)

    def text(value):
        if (function.__qualname__, value) not in EXECUTOR_LITERALS:
            tables.update(match.group(1).lower() for match in _TABLE.finditer(value))

    def reference(value):
        if isinstance(value, types.FunctionType):
            if value.__module__.split(".")[0] == function.__module__.split(".")[0]:
                edges.append(value)
        else:
            for item in _strings(value):
                text(item)

    def scan(code):
        for constant in code.co_consts:
            if isinstance(constant, types.CodeType):
                scan(constant)
                continue
            for item in _strings(constant):
                if item == function.__doc__:
                    continue
                text(item)
                if item not in asked:
                    edges.extend(_implementations(store, item))
        module = ""
        for step in dis.get_instructions(code):
            if step.opname == "IMPORT_NAME":
                module = step.argval
            elif step.opname == "IMPORT_FROM":
                reference(_imported(function, module, step.argval))
            elif step.opname in ("LOAD_GLOBAL", "LOAD_NAME"):
                reference(function.__globals__.get(step.argval))
            elif step.opname in ("LOAD_ATTR", "LOAD_METHOD", "LOAD_SUPER_ATTR"):
                edges.extend(_implementations(store, step.argval))

    scan(function.__code__)
    return tables, edges


def reachable(store, name):
    """이 메서드에서 닿는 함수 전부와, 그 함수들이 쓰는 큐 전용 표."""
    pending, seen, tables = list(_implementations(store, name)), set(), set()
    while pending:
        function = pending.pop()
        if function in seen:
            continue
        seen.add(function)
        found, edges = _step(store, function)
        tables |= found
        pending.extend(edges)
    return seen, tables


def pc_table_methods(store):
    """``{공개 메서드: 닿는 표}`` — 큐 전용 표에 하나라도 닿는 것만."""
    found = {}
    for name in dir(store):
        if name.startswith("_"):
            continue
        _seen, tables = reachable(store, name)
        if tables:
            found[name] = tables
    return found
