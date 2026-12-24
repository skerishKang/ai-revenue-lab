"""#7078 B: JWKS cache refresh behaviour of the ES256 verifier.

Covers the production failure where an empty/expired in-memory JWKS cache made
request-time verification answer 503 (fail-closed) instead of fetching keys on
the request. The verifier now refreshes once (single-flight), reuses the last
good keys for a bounded stale window, and reports a reason code.

Run:
    python -m pytest packages/padiem-auth-verify/tests/test_verify_jwks_refresh.py -q
"""
from __future__ import annotations

import asyncio
import base64
import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import verify as v  # noqa: E402

KEY = ec.generate_private_key(ec.SECP256R1())


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _jwk(kid: str) -> dict:
    numbers = KEY.public_key().public_numbers()
    return {
        "kid": kid,
        "kty": "EC",
        "crv": "P-256",
        "x": _b64(numbers.x.to_bytes(32, "big")),
        "y": _b64(numbers.y.to_bytes(32, "big")),
        "alg": "ES256",
        "use": "sig",
    }


def _token(kid: str, *, iat: int) -> str:
    header = _b64(json.dumps({"alg": "ES256", "typ": "JWT", "kid": kid}).encode())
    body = _b64(json.dumps({
        "iss": v.ISSUER,
        "aud": "b62",
        "token_use": "access",
        "iat": iat,
        "exp": iat + 600,
        "sub": "user-1",
        "account_id": "sub_" + "a" * 10,
        "sid": "sid-1",
    }).encode())
    der = KEY.sign((header + "." + body).encode(), ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    return header + "." + body + "." + _b64(r.to_bytes(32, "big") + s.to_bytes(32, "big"))


class Clock:
    def __init__(self, now: float = 1_700_000_000.0):
        self.now = now

    def __call__(self) -> float:
        return self.now


class Fetcher:
    def __init__(self, payload: dict, *, fail_after: int | None = None, delay: float = 0.0):
        self.payload = payload
        self.fail_after = fail_after
        self.delay = delay
        self.calls = 0
        self._lock = threading.Lock()

    def __call__(self) -> dict:
        if self.delay:
            time.sleep(self.delay)
        with self._lock:
            self.calls += 1
            calls = self.calls
        if self.fail_after is not None and calls > self.fail_after:
            raise OSError("jwks down")
        return self.payload


def _verifier(fetcher, clock, **kwargs):
    return v.Verifier(audience="b62", fetcher=fetcher, clock=clock, **kwargs)


def test_cold_cache_fetches_once_and_verifies(clock=None):
    clock = Clock()
    fetcher = Fetcher({"keys": [_jwk("k1")]})
    verifier = _verifier(fetcher, clock)
    assert verifier.cached is None
    result = verifier.verify(_token("k1", iat=int(clock.now)))
    assert result["accountId"].startswith("sub_")
    assert fetcher.calls == 1
    assert verifier.last_refresh_reason == "jwks_refreshed"


def test_refresh_failure_uses_stale_keys_within_the_hour():
    clock = Clock()
    fetcher = Fetcher({"keys": [_jwk("k1")]}, fail_after=1)
    verifier = _verifier(fetcher, clock, cache_seconds=60)
    verifier.verify(_token("k1", iat=int(clock.now)))
    clock.now += 120  # past TTL, inside the one-hour stale window
    result = verifier.verify(_token("k1", iat=int(clock.now)))
    assert result["sessionId"] == "sid-1"
    assert fetcher.calls == 2
    assert verifier.last_refresh_reason == "jwks_stale_used"


def test_refresh_failure_without_keys_is_unavailable():
    clock = Clock()
    fetcher = Fetcher({"keys": []}, fail_after=0)
    verifier = _verifier(fetcher, clock)
    with pytest.raises(OSError):
        verifier.verify(_token("k1", iat=int(clock.now)))
    assert verifier.last_refresh_reason == "jwks_unavailable"


def test_stale_window_expiry_refuses():
    clock = Clock()
    fetcher = Fetcher({"keys": [_jwk("k1")]}, fail_after=1)
    verifier = _verifier(fetcher, clock, cache_seconds=60, stale_seconds=3600)
    verifier.verify(_token("k1", iat=int(clock.now)))
    clock.now += 3601
    with pytest.raises(OSError):
        verifier.verify(_token("k1", iat=int(clock.now)))
    assert verifier.last_refresh_reason == "jwks_unavailable"


def test_unknown_kid_refreshes_onces():
    clock = Clock()
    keys = {"keys": [_jwk("k1")]}
    fetcher = Fetcher(keys)
    verifier = _verifier(fetcher, clock)
    verifier.verify(_token("k1", iat=int(clock.now)))
    keys["keys"] = [_jwk("k1"), _jwk("k2")]  # rotation
    verifier.verify(_token("k2", iat=int(clock.now)))
    assert fetcher.calls == 2


def test_unknown_kid_still_absent_after_refresh_is_invalid():
    clock = Clock()
    fetcher = Fetcher({"keys": [_jwk("k1")]})
    verifier = _verifier(fetcher, clock)
    verifier.verify(_token("k1", iat=int(clock.now)))
    with pytest.raises(ValueError):
        verifier.verify(_token("nope", iat=int(clock.now)))
    assert fetcher.calls == 2


def test_concurrent_cold_requests_fetch_once():
    clock = Clock()
    fetcher = Fetcher({"keys": [_jwk("k1")]}, delay=0.05)
    verifier = _verifier(fetcher, clock)
    results: list[bool] = []
    errors: list[Exception] = []

    def worker():
        try:
            verifier.verify(_token("k1", iat=int(clock.now)))
            results.append(True)
        except Exception as exc:  # pragma: no cover - failure path
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors
    assert len(results) == 8
    assert fetcher.calls == 1


class SlowFetcher:
    """Holds the fetch open until the test releases it."""

    def __init__(self, payload: dict | None):
        self.payload = payload
        self.calls = 0
        self.entered = threading.Event()
        self.release = threading.Event()

    def __call__(self) -> dict:
        self.calls += 1
        self.entered.set()
        assert self.release.wait(10)
        if self.payload is None:
            raise OSError("jwks down")
        return self.payload


def _in_thread(call):
    box: dict = {}

    def run():
        try:
            box["value"] = call()
        except Exception as exc:
            box["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, box


def test_a_valid_key_is_used_while_another_caller_is_fetching():
    clock = Clock()
    verifier = _verifier(Fetcher({"keys": [_jwk("k1")]}), clock)
    token = _token("k1", iat=int(clock.now))
    verifier.verify(token)
    slow = verifier.fetcher = SlowFetcher({"keys": [_jwk("k1")]})
    refresher, _ = _in_thread(lambda: verifier._keys(True))
    assert slow.entered.wait(5)
    reader, box = _in_thread(lambda: verifier.verify(token))
    reader.join(1)
    answered = not reader.is_alive()
    slow.release.set()
    refresher.join(5)
    reader.join(5)
    assert answered, "a caller holding a valid key waited for the key endpoint"
    assert box["value"]["sessionId"] == "sid-1"


def test_concurrent_callers_share_one_failed_fetch():
    clock = Clock()
    slow = SlowFetcher(None)
    verifier = _verifier(slow, clock)
    token = _token("k1", iat=int(clock.now))
    jobs = [_in_thread(lambda: verifier.verify(token)) for _ in range(6)]
    assert slow.entered.wait(5)
    time.sleep(0.2)
    slow.release.set()
    for thread, _box in jobs:
        thread.join(5)
    assert [type(box.get("error")) for _thread, box in jobs] == [OSError] * 6
    assert slow.calls == 1


def test_an_unknown_kid_does_not_settle_for_an_older_ordinary_refresh():
    """A rotation published during someone else's refresh is still picked up."""
    clock = Clock()
    slow = SlowFetcher({"keys": [_jwk("k1")]})
    verifier = _verifier(slow, clock)
    first, _ = _in_thread(lambda: verifier.verify(_token("k1", iat=int(clock.now))))
    assert slow.entered.wait(5)
    rotated, box = _in_thread(lambda: verifier.verify(_token("k2", iat=int(clock.now))))
    time.sleep(0.1)
    slow.release.set()
    first.join(5)
    # The first answer has only k1; the refresh for the unknown kid sees k2.
    assert slow.calls >= 1
    rotated.join(5)
    assert box["error"].args[0] == "unknown_key"
    clock.now += v.KID_REFRESH_MIN_INTERVAL_SECONDS
    slow.payload = {"keys": [_jwk("k2")]}
    assert verifier.verify(_token("k2", iat=int(clock.now)))["sessionId"] == "sid-1"


# --- async callers ----------------------------------------------------------


async def _ticks(done):
    count = 0
    while not done.is_set():
        await asyncio.sleep(0.01)
        count += 1
    return count


def test_async_callers_share_one_fetch_without_stopping_the_loop_or_using_its_threads():
    clock = Clock()
    slow = SlowFetcher({"keys": [_jwk("k1")]})
    verifier = _verifier(slow, clock)
    token = _token("k1", iat=int(clock.now))

    async def main():
        asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(1))
        waiting = [asyncio.ensure_future(verifier.verify_async(token)) for _ in range(40)]
        await asyncio.sleep(0.1)
        # The loop runs, and its shared worker threads are free for others.
        assert await asyncio.wait_for(asyncio.to_thread(lambda: "free"), 1) == "free"
        assert not any(task.done() for task in waiting)
        waiting[0].cancel()  # a caller that leaves does not cancel the others
        slow.release.set()
        results = await asyncio.gather(*waiting, return_exceptions=True)
        assert isinstance(results[0], asyncio.CancelledError)
        return results[1:]

    results = asyncio.run(main())
    assert [row["sessionId"] for row in results] == ["sid-1"] * 39
    assert slow.calls == 1


@pytest.mark.parametrize("name", [
    "valid", "unknown_kid", "expired", "tampered", "wrong_audience",
    "down_without_keys", "down_with_keys", "down_past_the_hour", "rotated", "retired",
])
def test_async_and_sync_verification_agree(name):
    def outcome(call_async):
        clock = Clock()
        payload = {"keys": [_jwk("k1")]}
        fetcher = Fetcher(payload)
        verifier = _verifier(fetcher, clock, cache_seconds=60)
        if name != "down_without_keys":
            verifier._keys()
        token = _token("nope" if name == "unknown_kid" else "k1", iat=int(clock.now))
        if name == "expired":
            clock.now += 700
        elif name == "tampered":
            token = token.rsplit(".", 1)[0] + "." + _b64(b"\x01" * 64)
        elif name == "wrong_audience":
            verifier.audience = "other"
        elif name == "down_without_keys":
            fetcher.fail_after = 0
        elif name == "down_with_keys":
            fetcher.fail_after = 1
            clock.now += 120
        elif name == "down_past_the_hour":
            fetcher.fail_after = 1
            clock.now += 3601
        elif name == "rotated":
            payload["keys"] = [_jwk("k2")]
            clock.now += 6
            token = _token("k2", iat=int(clock.now))
        elif name == "retired":
            payload["keys"] = [_jwk("k2")]
            clock.now += 61
        try:
            result = asyncio.run(verifier.verify_async(token)) if call_async else verifier.verify(token)
        except Exception as exc:
            result = (type(exc).__name__, exc.args)
        return result, fetcher.calls, verifier.last_refresh_reason, verifier.until, verifier.stale_until

    assert outcome(True) == outcome(False)


def test_background_refresh_never_makes_the_caller_wait_and_does_not_pile_up():
    clock = Clock()
    verifier = _verifier(Fetcher({"keys": [_jwk("k1")]}), clock)
    verifier._keys()
    until = verifier.until
    slow = verifier.fetcher = SlowFetcher(None)
    started = verifier.refresh_in_background()
    assert started is not None
    assert verifier.refresh_in_background() is None  # already on its way
    assert verifier.verify(_token("k1", iat=int(clock.now)))["sessionId"] == "sid-1"
    slow.release.set()
    started.exception(5)
    assert verifier.refresh_in_background() is None  # just tried
    assert slow.calls == 1
    assert verifier.until == until, "a failed refresh must not extend the keys"
    clock.now += v.KID_REFRESH_MIN_INTERVAL_SECONDS
    assert verifier.refresh_in_background() is not None


def test_a_failed_or_abandoned_fetch_does_not_block_the_next_request():
    clock = Clock()
    slow = SlowFetcher(None)
    verifier = _verifier(slow, clock)
    token = _token("k1", iat=int(clock.now))

    async def main():
        # The only request waiting for the fetch goes away before the answer.
        leaving = asyncio.ensure_future(verifier.verify_async(token))
        await asyncio.sleep(0.05)
        leaving.cancel()
        with pytest.raises(asyncio.CancelledError):
            await leaving
        # The next one joins the same fetch and is told that it failed.
        joining = asyncio.ensure_future(verifier.verify_async(token))
        await asyncio.sleep(0.05)
        slow.release.set()
        with pytest.raises(OSError):
            await asyncio.wait_for(joining, 5)
        assert slow.calls == 1
        # The one after that asks again and is answered.
        slow.payload = {"keys": [_jwk("k1")]}
        return await asyncio.wait_for(verifier.verify_async(token), 5)

    assert asyncio.run(main())["sessionId"] == "sid-1"
    assert slow.calls == 2
