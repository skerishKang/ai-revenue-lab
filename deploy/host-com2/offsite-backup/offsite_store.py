"""The R2 store surface: a directory double for rehearsal and the signed S3 client."""
from __future__ import annotations

import hashlib
import hmac
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from offsite_common import (
    RETRY_ATTEMPTS, OffsiteError, _now, _sha256,
)


class FileSystemR2:
    """The rehearsal double: same surface, a directory as the bucket."""

    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.operations: list[tuple[str, str]] = []
        self._corrupt_on_read: set[str] = set()

    def _path(self, key: str) -> Path:
        target = (self.root / key).resolve()
        if not target.is_relative_to(self.root):
            raise OffsiteError("r2_key_escaped")
        return target

    def put(self, key: str, data: bytes) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        self.operations.append(("put", key))

    def get(self, key: str) -> bytes | None:
        path = self._path(key)
        if not path.is_file():
            return None
        data = path.read_bytes()
        self.operations.append(("get", key))
        if key in self._corrupt_on_read:
            return data[:-1] + bytes([data[-1] ^ 0xFF])
        return data

    def list(self, prefix: str) -> list[tuple[str, int]]:
        self.operations.append(("list", prefix))
        found = []
        for path in self.root.rglob("*"):
            if path.is_file():
                key = path.relative_to(self.root).as_posix()
                if key.startswith(prefix):
                    found.append((key, path.stat().st_size))
        return sorted(found)

    def delete(self, key: str) -> None:
        self.operations.append(("delete", key))
        self._path(key).unlink(missing_ok=True)

    def corrupt_on_read(self, key: str) -> None:
        self._corrupt_on_read.add(key)


class S3R2Store:
    """Cloudflare R2's S3 API with AWS SigV4 — no boto3, no extra dependency."""

    def __init__(self, endpoint: str, bucket: str, token_id: str, token_secret: str):
        parsed = urllib.parse.urlsplit(endpoint)
        if parsed.scheme != "https" or not parsed.hostname:
            raise OffsiteError("r2_endpoint_invalid")
        self.host = parsed.netloc
        self.base_path = parsed.path.rstrip("/")
        self.bucket = bucket
        self.token_id = token_id
        self.token_secret = token_secret

    @staticmethod
    def _hmac(key: bytes, message: str) -> bytes:
        return hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()

    def _signed_request(self, method: str, key: str, query: dict[str, str] | None = None,
                        body: bytes = b"") -> tuple[str, dict[str, str]]:
        now = _now()
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        day = now.strftime("%Y%m%d")
        segments = [self.bucket] + (key.split("/") if key else [])
        canonical_uri = "/".join(
            urllib.parse.quote(part, safe="-_.~") for part in segments
        )
        uri = f"{self.base_path}/{canonical_uri}"
        items = sorted((query or {}).items())
        canonical_query = "&".join(
            f"{urllib.parse.quote(name, safe='-_.~')}={urllib.parse.quote(value, safe='-_.~')}"
            for name, value in items
        )
        payload_hash = _sha256(body)
        canonical_headers = (
            f"host:{self.host}\n"
            f"x-amz-content-sha256:{payload_hash}\n"
            f"x-amz-date:{amz_date}\n"
        )
        signed_headers = "host;x-amz-content-sha256;x-amz-date"
        canonical_request = "\n".join(
            (method, uri, canonical_query, canonical_headers, signed_headers, payload_hash)
        )
        scope = f"{day}/auto/s3/aws4_request"
        string_to_sign = "\n".join(
            ("AWS4-HMAC-SHA256", amz_date, scope, _sha256(canonical_request.encode()))
        )
        key_date = self._hmac(("AWS4" + self.token_secret).encode(), day)
        key_region = self._hmac(key_date, "auto")
        key_service = self._hmac(key_region, "s3")
        signing = self._hmac(key_service, "aws4_request")
        signature = hmac.new(signing, string_to_sign.encode(), hashlib.sha256).hexdigest()
        authorization = (
            f"AWS4-HMAC-SHA256 Credential={self.token_id}/{scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        )
        url = f"https://{self.host}{uri}"
        if canonical_query:
            url += "?" + canonical_query
        headers = {
            "host": self.host,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
            "authorization": authorization,
        }
        return url, headers

    def _request(self, method: str, key: str, query=None, body=b"") -> tuple[int, bytes]:
        last: Exception | None = None
        for attempt in range(RETRY_ATTEMPTS):
            url, headers = self._signed_request(method, key, query, body)
            request = urllib.request.Request(url, data=body if method != "GET" else None,
                                             headers=headers, method=method)
            try:
                with urllib.request.urlopen(request, timeout=60) as response:
                    return response.status, response.read()
            except urllib.error.HTTPError as exc:
                if exc.code == 404:
                    return 404, b""
                if exc.code < 500 or attempt == RETRY_ATTEMPTS - 1:
                    raise OffsiteError(f"r2_status_{exc.code}") from None
                last = exc
            except (urllib.error.URLError, TimeoutError) as exc:
                last = exc
            time.sleep(1 + attempt)
        raise OffsiteError("r2_unreachable") from last

    def put(self, key: str, data: bytes) -> None:
        status, _ = self._request("PUT", key, body=data)
        if status not in (200, 201):
            raise OffsiteError(f"r2_put_status_{status}")

    def get(self, key: str) -> bytes | None:
        status, data = self._request("GET", key)
        return None if status == 404 else data

    def list(self, prefix: str) -> list[tuple[str, int]]:
        found: list[tuple[str, int]] = []
        token = ""
        while True:
            query = {"list-type": "2", "prefix": prefix, "max-keys": "1000"}
            if token:
                query["continuation-token"] = token
            status, data = self._request("GET", "", query)
            if status != 200:
                raise OffsiteError(f"r2_list_status_{status}")
            text = data.decode("utf-8", errors="replace")
            for block in text.split("<Contents>")[1:]:
                key = block.split("<Key>", 1)[1].split("</Key>", 1)[0]
                size = int(block.split("<Size>", 1)[1].split("</Size>", 1)[0])
                found.append((key, size))
            token = ""
            if "<IsTruncated>true</IsTruncated>" in text:
                token = text.split("<NextContinuationToken>", 1)[1].split(
                    "</NextContinuationToken>", 1
                )[0]
            else:
                return sorted(found)

    def delete(self, key: str) -> None:
        status, _ = self._request("DELETE", key)
        if status not in (200, 204):
            raise OffsiteError(f"r2_delete_status_{status}")
