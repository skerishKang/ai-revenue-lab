"""Adoption check: the published release really is the pair this deployment names.

The environment carries only addresses and digests. Before a candidate may be
recorded, its published release manifest is read once and must match the pinned
digest and name exactly the pinned helper and parser; both files must be there
with the size it states. Their full bytes are checked by each PC on download.
"""
from __future__ import annotations

import hashlib
import json

import httpx


class CandidateMismatch(ValueError):
    """The published files are missing or are not the pinned pair."""


async def verify_published(candidate, *, transport=None) -> None:
    """Return when the pair matches; an unreachable host raises httpx.HTTPError."""
    async with httpx.AsyncClient(transport=transport, follow_redirects=False) as client:
        answer = await client.get(candidate["release_manifest_url"])
        _present(answer)
        if hashlib.sha256(answer.content).hexdigest() != candidate["release_manifest_sha256"]:
            raise CandidateMismatch("manifest digest")
        expected = (("padiem-user-helper.exe", candidate["sha256"], candidate["download_url"]),
                    ("padiem-document-parser.exe", candidate["parser_sha256"], candidate["parser_download_url"]))
        try:
            manifest = json.loads(answer.content)
            parts = manifest["artifacts"]
            named = [(part["filename"], part["sha256"]) for part in parts]
            sizes = [int(part["size_bytes"]) for part in parts]
            release = (manifest["schema"], manifest["version"])
        except (ValueError, KeyError, TypeError) as exc:
            raise CandidateMismatch("manifest shape") from exc
        pair = [(name, digest) for name, digest, _url in expected]
        if release != (1, candidate["version"]) or named != pair:
            raise CandidateMismatch("manifest pair")
        for (_, _, url), size in zip(expected, sizes, strict=True):
            head = await client.head(url)
            _present(head)
            length = head.headers.get("content-length")
            if length is not None and length != str(size):
                raise CandidateMismatch("file size")


def _present(answer) -> None:
    if answer.status_code >= 500:
        answer.raise_for_status()
    if answer.status_code != 200:
        raise CandidateMismatch("file missing")


__all__ = ["CandidateMismatch", "verify_published"]
