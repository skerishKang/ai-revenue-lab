"""#8953 3c PR2: one versioned release for helper and document parser.

Keep the original helper rollout identity while binding the parser and the
canonical two-artifact manifest to the same immutable version directory.
A partial companion manifest is a refusal, never a helper-only fallback.
"""
from __future__ import annotations

import re
from urllib.parse import urlsplit

_SHA = re.compile(r"[0-9a-f]{64}\Z")
_VERSION = re.compile(r"[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}(?:-rc[0-9]{1,5})?\Z")
_PAIR_KEYS = frozenset({
    "parser_sha256", "parser_download_url",
    "release_manifest_sha256", "release_manifest_url",
})


def release_pair_from_helper(helper_url, parser_sha, manifest_sha) -> dict | None:
    if not isinstance(helper_url, str):
        return None
    try:
        uri = urlsplit(helper_url)
    except ValueError:
        return None
    version = uri.path.split("/")[-2] if len(uri.path.split("/")) >= 3 else ""  # tier-limit-keep: 1 fixed https release URL shape
    prefix = "https://downloads.padiem.net/pc-helper/" + version + "/"
    if (uri.scheme != "https" or uri.netloc != "downloads.padiem.net"
            or uri.query or uri.fragment or _VERSION.fullmatch(version) is None
            or helper_url != prefix + "padiem-user-helper.exe"):
        return None
    if (not isinstance(parser_sha, str) or _SHA.fullmatch(parser_sha) is None
            or not isinstance(manifest_sha, str) or _SHA.fullmatch(manifest_sha) is None):
        return None
    return {
        "parser_sha256": parser_sha,
        "parser_download_url": prefix + "padiem-document-parser.exe",
        "release_manifest_sha256": manifest_sha,
        "release_manifest_url": prefix + "pc-helper-manifest.json",
    }


def paired_or_legacy(manifest: object) -> bool:
    """Valid complete companion metadata or exactly a legacy helper-only record."""
    if not isinstance(manifest, dict):
        return False
    present = _PAIR_KEYS.intersection(manifest)
    if not present:
        return True
    if present != _PAIR_KEYS:
        return False
    pair = release_pair_from_helper(
        manifest.get("download_url"), manifest.get("parser_sha256"),
        manifest.get("release_manifest_sha256"),
    )
    return pair is not None and all(manifest.get(key) == value for key, value in pair.items())


def has_pair(manifest: object) -> bool:
    return isinstance(manifest, dict) and _PAIR_KEYS <= set(manifest)
