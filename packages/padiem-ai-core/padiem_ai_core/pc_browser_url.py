"""Which addresses the member's own PC browser may open. The only place this is decided.

The PC browser runs on the member's PC, so besides public pages it may open a
page that same PC serves: ``localhost``, ``127.0.0.0/8`` and ``::1`` over http
or https on any port. Every other address keeps the public-URL contract
(``web_runtime.normalize_public_url``), which server-side web reading also uses
and which therefore never learns about own-PC addresses.

Only the plain spelling of an own-PC address counts. ``127.1``, a single
number, octal, hex, full-width digits or an IPv4-mapped IPv6 address falls
through to the public contract and is refused there.
"""
from __future__ import annotations

import ipaddress
from urllib.parse import SplitResult, urlsplit, urlunsplit

from .web_runtime import MAX_URL_CHARS, normalize_public_url

_LOOPBACK_V6 = ipaddress.IPv6Address("::1")


def _split(value: object) -> SplitResult:
    if not isinstance(value, str):
        raise ValueError("URL must be a string")
    raw = value.strip()
    if not raw or len(raw) > MAX_URL_CHARS or any(ord(ch) < 32 for ch in raw):
        raise ValueError("URL is empty, too long, or contains control characters")
    parsed = urlsplit(raw)
    # A browser reads a backslash as a slash, so the host it opens would differ
    # from the host judged here.
    if "\\" in parsed.netloc:
        raise ValueError("URL host is invalid")
    return parsed


def _own_pc_host(host: str | None) -> str | None:
    if host == "localhost":
        return host
    try:
        address = ipaddress.ip_address(host or "")
    except ValueError:
        return None
    if address.version == 4:
        return str(address) if address.is_loopback else None
    return "[::1]" if address == _LOOPBACK_V6 else None


def _own_pc_url(value: object) -> str | None:
    """The normalized own-PC address, or None when this is not one."""
    parsed = _split(value)
    host = _own_pc_host(parsed.hostname)
    if host is None or parsed.scheme.lower() not in {"http", "https"}:
        return None
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("URL userinfo is not allowed")
    port = parsed.port
    if port is not None and port < 1:
        raise ValueError("URL port is invalid")
    netloc = host if port is None else f"{host}:{port}"
    return urlunsplit((parsed.scheme.lower(), netloc, parsed.path or "/", parsed.query, ""))


def is_own_pc_url(value: object) -> bool:
    """Whether this address names a page the member's own PC serves."""
    try:
        return _own_pc_url(value) is not None
    except ValueError:
        return False


def normalize_pc_browser_url(value: str) -> str:
    """Normalize an address given to the PC browser tool itself, or refuse it."""
    own_pc = _own_pc_url(value)
    return own_pc if own_pc is not None else normalize_public_url(value)


def normalize_pc_browser_landing(value: str, *, came_from: str | None) -> str:
    """Normalize where a link or a redirect leads, or refuse it.

    A public page can never lead the browser into the member's own PC. Only a
    page that is already on this PC can.
    """
    url = normalize_pc_browser_url(value)
    if is_own_pc_url(url) and not is_own_pc_url(came_from):
        raise ValueError("a public page cannot lead to an address inside this PC")
    return url


__all__ = ["is_own_pc_url", "normalize_pc_browser_landing", "normalize_pc_browser_url"]
