"""Regression checks for shared ephemeral HTTP serving in browser tests."""
from __future__ import annotations

from contextlib import ExitStack
from pathlib import Path
from urllib.request import urlopen

import pytest

from _support import static_server


def test_port_zero_allocates_distinct_concurrent_servers(tmp_path, monkeypatch):
    monkeypatch.delenv("IMR_BASE_URL", raising=False)
    (tmp_path / "index.html").write_text("동시 시험 서버", encoding="utf-8")
    with ExitStack() as stack:
        first = stack.enter_context(static_server.serve_static_site(tmp_path))
        second = stack.enter_context(static_server.serve_static_site(tmp_path))
        assert first != second
        assert first.startswith("http://127.0.0.1:")
        assert second.startswith("http://127.0.0.1:")
        with urlopen(first + "index.html", timeout=5) as response:
            assert response.read().decode("utf-8") == "동시 시험 서버"
        with urlopen(second + "index.html", timeout=5) as response:
            assert response.read().decode("utf-8") == "동시 시험 서버"


def test_environment_url_prevents_local_binding_and_local_build(monkeypatch, tmp_path):
    monkeypatch.setenv("IMR_BASE_URL", "https://councillor-prototype-v2.pages.dev/")
    def fail(*_args, **_kwargs):
        raise AssertionError("Remote mode must not build or bind localhost")
    monkeypatch.setattr(static_server.http.server, "ThreadingHTTPServer", fail)
    monkeypatch.setattr(static_server.subprocess, "run", fail)
    expected = "https://councillor-prototype-v2.pages.dev/"
    with static_server.serve_static_site(None) as url:
        assert url == expected
    with static_server.serve_built_site(tmp_path) as url:
        assert url == expected


def test_bad_url_configuration_is_rejected(monkeypatch):
    monkeypatch.setenv("IMR_BASE_URL", "ftp://invalid")
    with pytest.raises(ValueError, match="IMR_BASE_URL"):
        static_server.configured_base_url()


def test_no_browser_test_opens_its_own_http_listener():
    root = Path(__file__).parent
    for path in root.glob("test_*.py"):
        if path.name == Path(__file__).name:
            continue
        source = path.read_text(encoding="utf-8")
        assert "ThreadingHTTPServer(" not in source, path.name
        assert "TCPServer(" not in source, path.name
        assert ".serve_forever" not in source, path.name
        assert '127.0.0.1:9443' not in source, path.name

def test_extensionless_route_uses_matching_html_file(tmp_path, monkeypatch):
    monkeypatch.delenv("IMR_BASE_URL", raising=False)
    (tmp_path / "activity.html").write_text("의정활동 내용", encoding="utf-8")
    with static_server.serve_static_site(tmp_path) as base:
        with urlopen(base + "activity", timeout=5) as response:
            assert response.read().decode("utf-8") == "의정활동 내용"
