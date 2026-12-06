"""#9124 step four - how the Chat host assembles the helper's own door from its switches.

The door is the route plus one more path on the direct door's named host. Both exist only
when the launcher opened the door, the operator turned the helper door on, and the device
keys (#9480) are on. Each case builds the real host.
"""
from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from app.direct_door import DOOR_LISTENING_ENV, DirectDoorMiddleware
from app.local_cpython import build_app
from app.mcp_connector_address import CONNECTOR_BASE_ENV, ConnectorAddress
from app.pc_helper_door import PC_HELPER_CONNECT_PATH, pc_helper_connect
from app.pc_helper_jobs import PC_HELPER_JOBS_TAKE_PATH, pc_helper_take

CONNECTOR = "https://mcp.padiem.test"
CONNECTOR_HOST = "mcp.padiem.test"
SECRET = "queue-service-secret-0123456789"
SWITCHES = ("MESH_QUEUE_PC_DEVICE_KEYS", "MESH_QUEUE_PC_HELPER_DOOR", "MESH_QUEUE_PC_HELPER_JOBS")


@pytest.fixture()
def host(tmp_path, monkeypatch):
    secret_file = tmp_path / "queue-service-secret.txt"
    secret_file.write_text(SECRET, encoding="utf-8")
    values = {
        "PADIEM_CHAT_CPYTHON_HOST": "1",
        "PADIEM_CHAT_PUBLIC_BASE_URL": "https://chat-com2-staging.padiem.net",
        "PADIEM_CHAT_AUTH_MODE": "off", "PADIEM_CHAT_WEB_PROVIDER": "off",
        "PADIEM_CHAT_RUNTIME_MODE": "mock", "PADIEM_CHAT_LOCAL_DATA_DIR": str(tmp_path),
        "PADIEM_CHAT_SESSION_SECRET": "test-local-secret-0123456789abcdef",
        "PC_QUEUE_BACKEND": "com2", "PC_QUEUE_ORIGIN": "http://127.0.0.1:8830",
        "PADIEM_CHAT_QUEUE_ALLOW_LOOPBACK_HTTP": "1",
        "PC_QUEUE_SERVICE_SECRET_FILE": str(secret_file),
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    for name in (*SWITCHES, DOOR_LISTENING_ENV, CONNECTOR_BASE_ENV, "PC_QUEUE_SERVICE_SECRET"):
        monkeypatch.delenv(name, raising=False)

    def build(*, keys=None, door=None, jobs=None, listening=True, connector=True):
        for name, value in zip(SWITCHES, (keys, door, jobs)):
            if value is not None:
                monkeypatch.setenv(name, value)
        if listening:
            monkeypatch.setenv(DOOR_LISTENING_ENV, "8805")
        if connector:
            monkeypatch.setenv(CONNECTOR_BASE_ENV, CONNECTOR)
        return build_app()

    return build


def _routes(app):
    return [route for route in app.router.routes if getattr(route, "path", None) == PC_HELPER_CONNECT_PATH]


def _doors(app):
    (installed,) = [item for item in app.user_middleware if item.cls is DirectDoorMiddleware]
    return installed.kwargs["doors"]


def _shut(app):
    assert _routes(app) == []
    assert not hasattr(app.state, "pc_helper_door_enabled")
    assert PC_HELPER_CONNECT_PATH not in _doors(app).get(CONNECTOR_HOST, ())


@pytest.mark.parametrize("keys,door", [(None, None), ("on", None), ("on", "off"), ("on", "ON-ish"),
                                       (None, "off"), ("off", "off")])
def test_the_helper_door_is_not_assembled_unless_its_own_switch_says_on(host, keys, door, capsys):
    app = host(keys=keys, door=door)
    _shut(app)
    assert _doors(app) == {CONNECTOR_HOST: ConnectorAddress(CONNECTOR, True).paths()}
    assert "pc_helper_door" not in capsys.readouterr().out


@pytest.mark.parametrize("keys", [None, "off"])
def test_the_helper_door_alone_without_the_device_keys_says_so_and_stays_shut(host, keys, capsys):
    app = host(keys=keys, door="on")
    _shut(app)
    assert _doors(app) == {CONNECTOR_HOST: ConnectorAddress(CONNECTOR, True).paths()}
    assert "pc_helper_door=off reason=device_keys_off" in capsys.readouterr().out


def test_both_switches_on_open_the_route_and_name_the_path_on_the_direct_door(host):
    app = host(keys="on", door="on")
    (route,) = _routes(app)
    assert route.methods == {"POST"} and route.endpoint is pc_helper_connect
    assert app.state.pc_helper_door_enabled is True and app.state.pc_device_keys_enabled is True
    assert _doors(app) == {CONNECTOR_HOST: ConnectorAddress(CONNECTOR, True).paths() | {PC_HELPER_CONNECT_PATH}}


def test_without_an_opened_door_the_route_exists_but_no_host_names_the_path(host):
    app = host(keys="on", door="on", listening=False)
    assert len(_routes(app)) == 1
    assert [item for item in app.user_middleware if item.cls is DirectDoorMiddleware] == []
    # Reached any way but the direct door, it is the same refusal and the queue is never asked
    # (the queue origin here is a closed port: a call would come back 503).
    answer = TestClient(app).post(PC_HELPER_CONNECT_PATH, content=b"{}")
    assert (answer.status_code, answer.json()) == (404, {"ok": False, "error": {"code": "not_found"}})


def test_an_open_door_without_a_connector_host_names_nothing_even_with_the_helper_door_on(host):
    app = host(keys="on", door="on", connector=False)
    assert _doors(app) == {}


def _take_routes(app):
    return [route for route in app.router.routes if getattr(route, "path", None) == PC_HELPER_JOBS_TAKE_PATH]


@pytest.mark.parametrize("keys,door,jobs", [
    ("on", "on", None), ("on", "on", "off"), ("on", "on", "ON-ish"), ("on", "on", ""),
    ("on", None, None), (None, None, None),
])
def test_the_jobs_door_is_not_assembled_unless_its_own_switch_says_on(host, keys, door, jobs, capsys):
    app = host(keys=keys, door=door, jobs=jobs)
    assert _take_routes(app) == [] and not hasattr(app.state, "pc_helper_jobs_enabled")
    door_paths = ConnectorAddress(CONNECTOR, True).paths()
    expected = door_paths | {PC_HELPER_CONNECT_PATH} if (keys, door) == ("on", "on") else door_paths
    assert _doors(app) == {CONNECTOR_HOST: expected}
    assert "pc_helper_jobs" not in capsys.readouterr().out


@pytest.mark.parametrize("keys,door", [("on", None), ("on", "off"), (None, "on"), (None, None)])
def test_the_jobs_switch_without_the_helper_door_says_so_and_stays_shut(host, keys, door, capsys):
    app = host(keys=keys, door=door, jobs="on")
    assert _take_routes(app) == [] and not hasattr(app.state, "pc_helper_jobs_enabled")
    assert PC_HELPER_JOBS_TAKE_PATH not in _doors(app).get(CONNECTOR_HOST, ())
    assert "pc_helper_jobs=off reason=helper_door_off" in capsys.readouterr().out


def test_all_three_switches_on_open_the_take_route_and_name_both_paths_on_the_direct_door(host):
    app = host(keys="on", door="on", jobs="on")
    (route,) = _take_routes(app)
    assert route.methods == {"POST"} and route.endpoint is pc_helper_take
    assert app.state.pc_helper_jobs_enabled is True and app.state.pc_helper_door_enabled is True
    assert _doors(app) == {CONNECTOR_HOST: ConnectorAddress(CONNECTOR, True).paths() | {
        PC_HELPER_CONNECT_PATH, PC_HELPER_JOBS_TAKE_PATH}}


def test_without_an_opened_door_the_take_route_exists_but_no_host_names_the_path(host):
    app = host(keys="on", door="on", jobs="on", listening=False)
    assert len(_take_routes(app)) == 1
    assert [item for item in app.user_middleware if item.cls is DirectDoorMiddleware] == []
    answer = TestClient(app).post(PC_HELPER_JOBS_TAKE_PATH, content=b"{}")
    assert (answer.status_code, answer.json()) == (404, {"ok": False, "error": {"code": "not_found"}})
