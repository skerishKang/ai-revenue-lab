"""#5002: 시험 중 외부 네트워크 차단 장치 검증."""
from __future__ import annotations

import os
import socket
import tempfile

import pytest


def test_external_dns_is_refused_with_clear_message():
    with pytest.raises(socket.gaierror, match="시험이 외부 네트워크에 접속하려 함"):
        socket.getaddrinfo("example.com", 443)


def test_external_connect_is_refused_with_clear_message():
    with pytest.raises(OSError, match="시험이 외부 네트워크에 접속하려 함"):
        socket.create_connection(("93.184.216.34", 81), timeout=2)


def test_loopback_connect_and_localhost_dns_are_allowed():
    assert socket.getaddrinfo("localhost", None)
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        with socket.create_connection(("127.0.0.1", server.getsockname()[1]), timeout=2) as client:
            assert client.fileno() >= 0
            conn, _addr = server.accept()
            conn.close()


def test_unix_socket_is_allowed():
    if not hasattr(socket, "AF_UNIX"):
        pytest.skip("AF_UNIX를 지원하지 않는 플랫폼")
    path = os.path.join(tempfile.gettempdir(), f"network-guard-{os.getpid()}.sock")
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    try:
        with socket.socket(socket.AF_UNIX) as server:
            server.bind(path)
            server.listen(1)
            with socket.socket(socket.AF_UNIX) as client:
                client.connect(path)
                conn, _addr = server.accept()
                conn.close()
    finally:
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass


@pytest.mark.allow_network
def test_allow_network_marker_bypasses_the_guard():
    # 표식이 있으면 차단 문구 없는 실제 해석 오류(NXDOMAIN)가 그대로 나온다.
    with pytest.raises(socket.gaierror) as caught:
        socket.getaddrinfo("network-guard.invalid", 443)
    assert "시험이 외부 네트워크에 접속하려 함" not in str(caught.value)
