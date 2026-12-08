"""Shared test conftest for Living Fiction tests."""

import os
import sys
import tempfile
from pathlib import Path

import pytest

# Ensure the app package is importable
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture
def temp_db_path():
    """Provide a temporary file-backed SQLite database path."""
    fd, path = tempfile.mkstemp(suffix=".db", prefix="lf_test_")
    os.close(fd)
    os.unlink(path)  # remove so SQLite creates fresh
    yield path
    if os.path.exists(path):
        os.remove(path)


@pytest.fixture
def db_conn(temp_db_path):
    """Provide a migrated SQLite connection."""
    from app.db import apply_migrations, get_connection
    conn = get_connection(temp_db_path)
    migrations_dir = str(
        Path(__file__).resolve().parent.parent / "migrations"
    )
    apply_migrations(conn, migrations_dir)
    yield conn
    conn.close()


# ── 외부 네트워크 기본 차단 (#5002) ──────────────────────────────────────
# 시험이 실제 DNS·실제 접속에 기대면 날짜나 네트워크 상태가 바뀔 때 같은
# 시험이 다른 얼굴을 한다. 루프백과 유닉스 소켓은 허용하고, 밖으로
# 나가려는 시도는 호스트를 밝힌 오류로 실패시킨다. 꼭 필요한 시험만
# @pytest.mark.allow_network 로 연다.

def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "allow_network: 외부 네트워크 접속을 허용하는 시험",
    )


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
