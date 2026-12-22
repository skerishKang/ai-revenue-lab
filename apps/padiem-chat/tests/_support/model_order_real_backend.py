"""#10261 Cross-app harness: the real model server on a temporary local port.

Chat's admin order routes relay to the model server. These tests do not hand the
relay a fake JSON document: the model server's own ASGI app (its app factory,
order store, registry reader and caller-proof check) is started on 127.0.0.1 in
its own Python environment with a temporary synthetic registry and a synthetic
proof secret, and the real Chat app (its admin routes and HTTP client source)
is pointed at it. All model, provider and identity names here are synthetic.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import httpx

REPO_ROOT = Path(__file__).resolve().parents[4]
PLATFORM_ROOT = REPO_ROOT / "apps" / "korean-ai-platform"
PROOF_SECRET = "synthetic-proof-value-" + "p" * 24
CHAT_ORIGIN = "https://chat.example.test"
OWNER_ID = "usr_order_owner"

ALPHA = "example-a/alpha"
BETA = "example-a/beta"
GAMMA = "example-b/gamma"
DELTA = "example-b/delta"
OFF = "example-b/off"
GRADES = ("free", "plus", "pro", "max", "admin")
REGISTRY_NAME = "b14_models.json"
OVERLAY_NAME = "b14_models.overrides.json"


_DISPLAY = {"alpha": "모델 알파", "beta": "모델 베타", "gamma": "모델 감마",
            "delta": "모델 델타", "off": "모델 꺼짐"}


def _row(provider_id: str, upstream: str, capabilities: list[str], enabled: bool = True) -> dict:
    return {
        "id": f"{provider_id}/{upstream}",
        "provider_id": provider_id,
        "upstream_model": upstream,
        "display_name": _DISPLAY[upstream],
        "provider_name": "메이커 엑스" if provider_id == "example-a" else "메이커 와이",
        "capabilities": capabilities,
        "context_window": 8192,
        "input_price_usd_per_1m": 0.0,
        "output_price_usd_per_1m": 0.0,
        "source": "synthetic",
        "source_checked_at": "2026-12-01",
        "enabled": enabled,
    }


def registry_document() -> dict:
    return {
        "version": "padiem.models.private.v1",
        "comment": "Synthetic catalog for the cross-app order suite.",
        "providers": {
            "example-a": {
                "base_origin": "https://example-a.example.invalid/v1",
                "allowed_hosts": ["example-a.example.invalid"],
                "credential_binding": "PADIEM_B14_CREDENTIAL_01",
            },
            "example-b": {
                "base_origin": "https://example-b.example.invalid/v1",
                "allowed_hosts": ["example-b.example.invalid"],
                "credential_binding": "PADIEM_B14_CREDENTIAL_02",
            },
        },
        "models": [
            _row("example-a", "alpha", ["chat"]),
            _row("example-a", "beta", ["chat"]),
            _row("example-b", "gamma", ["chat", "image"]),
            _row("example-b", "delta", ["chat"]),
            _row("example-b", "off", ["chat", "image"], enabled=False),
        ],
        "tiers": {
            "free": {"primary": ALPHA, "fallback": [BETA], "image_order": [GAMMA]},
            "plus": {"primary": ALPHA, "fallback": [BETA, GAMMA]},
            "pro": {"primary": BETA, "fallback": [ALPHA]},
            "max": {"primary": GAMMA, "fallback": [ALPHA]},
            "admin": {"primary": DELTA, "fallback": [ALPHA]},
        },
    }


LAUNCHER = r'''
import sys

platform_root, repo_root, port = sys.argv[1], sys.argv[2], int(sys.argv[3])
for path in (
    repo_root + "/packages/padiem-ai-core",
    repo_root + "/packages/padiem-control-plane",
    platform_root,
):
    sys.path.insert(0, path)

import uvicorn
from app.factory import create_app
from app.pilot import router_core

# The synthetic registry rows carry no real credential. The order routes only
# read the registry document; these status hooks are the same ones the model
# server's own order suite installs for its synthetic registry.
router_core._credential_status_for = lambda cm: (
    True, "key_available", "platform_secret", cm.platform_provider_id
)
router_core._platform_secret_present = lambda cm: True
router_core.excluded_from_owner_customer_selection = lambda model_id: False
router_core.free_candidate_excluded_from_execution = lambda model_id: False

uvicorn.run(create_app(), host="127.0.0.1", port=port, log_level="warning")
'''


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _can_import_app_factory(cmd: list[str]) -> bool:
    probe = "import sys; sys.path.insert(0, sys.argv[1]); import app.factory"
    try:
        done = subprocess.run(
            [*cmd, "-c", probe, str(PLATFORM_ROOT)],
            capture_output=True, text=True, timeout=180,
        )
    except Exception:
        return False
    return done.returncode == 0


def platform_python_command() -> list[str]:
    """The interpreter that can import the model server's own app factory.

    An explicit PADIEM_PLATFORM_PYTHON wins; then the model server's own virtual
    environment beside its sources; finally uv, with that project's locked
    environment (a separate process because both apps own a package named app).
    """
    override = os.environ.get("PADIEM_PLATFORM_PYTHON", "").strip()
    candidates: list[list[str]] = []
    if override:
        candidates.append([override])
    for rel in ("Scripts/python.exe", "bin/python", "bin/python3"):
        venv_python = PLATFORM_ROOT / ".venv" / rel
        if venv_python.exists():
            candidates.append([str(venv_python)])
    for cmd in candidates:
        if _can_import_app_factory(cmd):
            return cmd
    uv = shutil.which("uv")
    if uv:
        return [uv, "run", "--project", str(PLATFORM_ROOT), "--locked", "python"]
    raise AssertionError(
        "no Python can import the model server's app factory; set PADIEM_PLATFORM_PYTHON"
    )


def proof_headers(raw_body: bytes) -> dict[str, str]:
    from app.b14_service_proof import service_proof_headers

    return service_proof_headers(PROOF_SECRET, raw_body)


def sanitize(text: str) -> str:
    """Strip the synthetic proof secret from any diagnostic text."""
    return text.replace(PROOF_SECRET, "[redacted]") if PROOF_SECRET else text


def expect_status(response, expected: int, server: "PlatformServer", *, what: str) -> None:
    """Assert an HTTP status; a mismatch names the body and the server log end."""
    if response.status_code == expected:
        return
    raise AssertionError(
        f"{what} answered {response.status_code}, expected {expected}\n"
        f"response body: {sanitize(response.text[:400])}\n"
        f"--- model server log tail ---\n{server.log_tail()}"
    )


class PlatformServer:
    """The real model server app on 127.0.0.1 with a temporary registry."""

    def __init__(self, work_dir: Path):
        self.work_dir = work_dir
        self.registry = work_dir / REGISTRY_NAME
        self.overlay = work_dir / OVERLAY_NAME
        self.order_file = work_dir / "b14_models.tier-order.json"
        self.log = work_dir / "model-server.log"
        self.port = free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.proc: subprocess.Popen | None = None

    def log_tail(self, limit: int = 2000) -> str:
        """End of the model server log, never carrying the synthetic secret."""
        try:
            text = self.log.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return "(no model server log)"
        return sanitize(text)[-limit:]

    def start(self) -> "PlatformServer":
        self.registry.write_text(json.dumps(registry_document()), encoding="utf-8")
        # The private registry loader refuses a document that other accounts can
        # read on POSIX (registry_permissions_too_open); the model server's own
        # order suite also creates its synthetic registry owner-only (0600).
        self.registry.chmod(0o600)
        launcher = self.work_dir / "launcher.py"
        launcher.write_text(LAUNCHER, encoding="utf-8", newline="\n")
        env = dict(os.environ)
        env.pop("VIRTUAL_ENV", None)
        env.pop("UV_PROJECT_ENVIRONMENT", None)
        # A leftover from another test must not change which registry this
        # server reads: the switch names this test's temporary document.
        env.pop("PADIEM_MODELS_REGISTRY_OVERRIDE", None)
        env["PADIEM_B14_SERVICE_PROOF_SECRET"] = PROOF_SECRET
        env["PADIEM_MODELS_REGISTRY"] = str(self.registry)
        env["B14_REGISTRY_PATH"] = str(self.registry)
        env["B14_REGISTRY_OVERLAY_PATH"] = str(self.overlay)
        env["PYTHONPATH"] = os.pathsep.join(
            [str(REPO_ROOT / "packages" / "padiem-ai-core"),
             str(REPO_ROOT / "packages" / "padiem-control-plane")]
            + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else [])
        )
        cmd = platform_python_command() + [str(launcher), str(PLATFORM_ROOT), str(REPO_ROOT), str(self.port)]
        log_handle = open(self.log, "w", encoding="utf-8")
        self.proc = subprocess.Popen(cmd, env=env, stdout=log_handle, stderr=subprocess.STDOUT, cwd=str(self.work_dir))
        deadline = time.time() + 120
        last_answer = ""
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise AssertionError("model server exited early:\n" + self.log_tail())
            try:
                r = httpx.get(self.base + "/api/pilot/v1/admin/model-order/effective",
                              headers=proof_headers(b""), timeout=2)
                if r.status_code == 200:
                    body = r.json()
                    effective = body.get("effective") if isinstance(body, dict) else None
                    # A registry the server refused still answers 200 here with an
                    # empty effective table: that is not ready. Wait for real grades.
                    if (isinstance(body, dict) and body.get("ok") is True
                            and isinstance(effective, dict) and effective):
                        return self
                    last_answer = sanitize(r.text[:300])
                else:
                    last_answer = sanitize(r.text[:300])
            except Exception:
                pass
            time.sleep(0.5)
        raise AssertionError(
            "model server did not become ready\n"
            f"last effective answer: {last_answer or '(none)'}\n"
            f"--- model server log tail ---\n{self.log_tail()}"
        )

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except Exception:
                self.proc.kill()


class AdminAuthorizer:
    def __init__(self, allowed: bool = True):
        self.allowed = allowed

    async def is_global_model_admin(self, *, user_id: str) -> bool:
        return self.allowed


class ChatAdminApp:
    """The real Chat app whose model-admin routes relay to the model server."""

    def __init__(self, model_server_base: str, *, allowed: bool = True):
        from app.auth import SESSION_COOKIE, create_session_token
        from app.b14_model_ops_source import HttpsModelOpsSource
        from app.b14_tier_order_source import HttpsTierOrderSource
        from app.config import Settings
        from app.main import create_app

        self.session_secret = "synthetic-session-value-" + "q" * 16
        self.settings = Settings.from_values(
            runtime_mode="mock", auth_mode="password", public_base_url=CHAT_ORIGIN,
            session_secret=self.session_secret, session_max_age_seconds=3600,
        )
        self.app = create_app(
            settings=self.settings, history_store=SimpleNamespace(),
            central_model_admin_authorizer=AdminAuthorizer(allowed),
        )
        self.app.state.b14_model_ops_source = HttpsModelOpsSource(model_server_base, PROOF_SECRET)
        self.app.state.b14_tier_order_source = HttpsTierOrderSource(model_server_base, PROOF_SECRET)
        self.token = create_session_token(self.settings, OWNER_ID, canonical_session_id=None)

    def call(self, method: str, path: str, body: dict | None = None, *, token: str | None = None) -> httpx.Response:
        from app.auth import SESSION_COOKIE

        async def run() -> httpx.Response:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.app), base_url=CHAT_ORIGIN,
            ) as client:
                client.cookies.set(SESSION_COOKIE, self.token if token is None else token)
                return await client.request(
                    method, path, content=None if body is None else json.dumps(body).encode("utf-8"),
                    headers={"Origin": CHAT_ORIGIN, "Accept": "application/json",
                             **({"Content-Type": "application/json"} if body is not None else {})},
                )

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(run())
        # Called from a thread that already runs a loop (the browser harness):
        # answer on a short-lived worker thread with its own loop.
        import concurrent.futures

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(asyncio.run, run()).result()


def order_view_tuple(body: dict) -> dict:
    """The view fields an order answer must carry, for assertions."""
    return {key: body.get(key) for key in
            ("version", "updated_at", "status", "reason", "stored", "effective",
             "defaults", "history", "skipped")}
