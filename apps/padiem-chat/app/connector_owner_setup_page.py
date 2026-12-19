"""PADIEM Connector owner-facing one-time pairing setup (operator-only mount).

GET page is served only to an active canonical B54 owner. No session/owner
scope from query parameters, no credential/cookie entered by this page. It
calls the existing signed-session consent/issue APIs, never a redeem API.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
# Keep JavaScript packaged INSIDE this Python Worker module: Cloudflare's
# Python dependency bundler need not ship unrelated sibling .js files.
_SCRIPT = r"""
"use strict";
// Isolated operator-acceptance UI. No localStorage, cookies, clipboard,
// URL tokens, hidden device scopes, console logs or credential persistence.
(() => {
  const el = (name) => document.getElementById(name);
  // Launch only: no browser session, enrollment code or cookie in OS URI.
  const launch = el("native-launch");
  launch?.addEventListener("click", () => {
    const hint = el("native-state");
    hint.textContent = '\ucee4\ub125\ud130 \uc2e4\ud589\uc744 \uc694\uccad\ud588\uc2b5\ub2c8\ub2e4. \uc2e4\uc81c \uc5f0\uacb0 \uc0c1\ud0dc\ub294 \uc11c\ubc84\uc5d0\uc11c \ud655\uc778\ud569\ub2c8\ub2e4.';
    try {
      window.location.href = "padiem-connector://start";
    } catch {
      hint.textContent = '\ucee4\ub125\ud130\ub97c \uc2e4\ud589\ud560 \uc218 \uc5c6\uc2b5\ub2c8\ub2e4. \uc124\uce58 \uc0c1\ud0dc\ub97c \ud655\uc778\ud558\uc138\uc694.';
    }
  });
  const device = el("device");
  const consent = el("consent");
  const grant = el("grant");
  const issue = el("issue");
  const verify = el("verify");
  const status = el("state");
  const secret = el("secret");
  const challenge = el("challenge");
  const code = el("code");
  let grantedDevice = null;
  let busy = false;
  let issued = false;
  const devicePattern = /^[A-Za-z0-9][A-Za-z0-9._:@+-]{0,255}$/;
  const clearCodes = () => {
    challenge.value = "";
    code.value = "";
    secret.hidden = true;
  };
  const reset = () => {
    grantedDevice = null;
    issued = false;
    issue.disabled = true;
    verify.disabled = true;
    clearCodes();
  };
  device.addEventListener("input", reset);
  consent.addEventListener("change", reset);
  window.addEventListener("pagehide", clearCodes);
  const post = async (path, payload) => {
    const response = await fetch(path, {
      method: "POST", mode: "same-origin", credentials: "same-origin",
      redirect: "error", referrerPolicy: "no-referrer", cache: "no-store",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const reply = await response.json();
    if (!response.ok || reply?.ok !== true) throw new Error("요청을 승인할 수 없습니다. 로그인과 PC 동의를 확인하세요.");
    return reply;
  };
  // PC offer correlation is not consent. This setup GET must NEVER approve.
  // Only the originating authenticated Claw Connect click may later send
  // approve-link from its original tab after verifying this local handoff.
  const pendingBox = el("pending-pc");
  const pendingState = el("pending-state");
  const pendingReturn = el("pending-return");
  const query = new URL(window.location.href).searchParams;
  const linkRef = query.get("request_ref");
  const singleRef = query.size === 1 && /^link\.[0-9a-f]{32}$/.test(linkRef || "");
  if (singleRef) {
    pendingBox.hidden = false;
    launch.hidden = true;
    el("operator-restore").hidden = true;
    let channel = null;
    let settled = false;
    // This page performs no approval. It closes only after the ONE approve
    // attempt in the original Claw tab reports its settlement, so a mere app
    // launch or an approval still in flight never closes the window.
    const settle = (type) => {
      if (settled) return;
      settled = true;
      if (channel) { try { channel.close(); } catch { } channel = null; }
      pendingState.textContent = type === "pc_offer_approved"
        ? "연결 요청이 처리되었습니다. Padiem 창에서 연결 상태를 확인합니다."
        : "연결 요청을 완료하지 못했습니다. Padiem 창에서 상태를 확인하세요.";
      try { window.close(); } catch { }
      // A window the browser did not open cannot close itself. Only in that
      // case is the manual way back to Claw offered.
      window.setTimeout(() => {
        if (!window.closed && pendingReturn) pendingReturn.hidden = false;
      }, 400);
    };
    try {
      if (typeof BroadcastChannel !== "function") throw new Error("no local receiver");
      channel = new BroadcastChannel("padiem-claw-pc-connect-v1");
      channel.onmessage = (event) => {
        const data = event && event.data;
        if (!data || Object.getPrototypeOf(data) !== Object.prototype) return;
        if (Object.keys(data).length !== 2 || typeof data.request_ref !== "string") return;
        if (data.request_ref !== linkRef) return;
        if (data.type !== "pc_offer_approved" && data.type !== "pc_offer_failed") return;
        settle(data.type);
      };
      channel.postMessage({ type: "pc_offer_ready", request_ref: linkRef });
      console.info("PADIEM_4139_STAGE=setup_handoff_posted");
      pendingState.textContent = "Padiem Claw 연결 승인을 기다리는 중입니다.";
      // No settlement means the approval may still be running. Stay open and
      // say exactly that instead of closing on an assumption.
      window.setTimeout(() => {
        if (settled) return;
        pendingState.textContent = "승인 결과를 확인하지 못했습니다. Padiem 창에서 연결 상태를 확인하세요.";
      }, 25000);
    } catch {
      // Never grant or POST from this page; no owner-click context here.
      console.info("PADIEM_4139_STAGE=setup_handoff_unavailable");
      pendingState.textContent = "연결 요청을 확인할 수 없습니다. Padiem 창에서 연결을 다시 시작해 주세요.";
    }
  }
  grant.addEventListener("click", async () => {
    if (busy || issued) return;
    const id = device.value.trim();
    if (!devicePattern.test(id) || !consent.checked) {
      status.textContent = "PC 기기 ID와 동의 항목을 확인하세요.";
      return;
    }
    busy = true;
    clearCodes();
    grant.disabled = true;
    try {
      const reply = await post("/api/claw/connector/enrollments/consent/grant", {
        device_id: id, confirmed: true,
        confirmation_version: "pc-enrollment-consent-v1",
      });
      if (reply.consent?.device_id !== id) throw new Error("PC 동의 확인에 실패했습니다.");
      grantedDevice = id;
      issue.disabled = false;
      status.textContent = "현재 PC에 대한 등록 동의가 승인되었습니다.";
    } catch {
      reset();
      status.textContent = "등록 동의 승인에 실패했습니다. 다시 로그인한 뒤 시도하세요.";
    } finally {
      busy = false;
      grant.disabled = false;
    }
  });
  issue.addEventListener("click", async () => {
    if (busy || issued || grantedDevice !== device.value.trim() || !consent.checked) return;
    busy = true;
    issue.disabled = true;
    try {
      const reply = await post("/api/claw/connector/enrollments/issue", {
        device_id: grantedDevice,
      });
      const out = reply.enrollment;
      if (out?.code_returned_once !== true ||
          typeof out.pairing_code !== "string" ||
          typeof out.challenge?.challenge_id !== "string" ||
          out.raw_device_credential !== false ||
          out.dispatch_authorized !== false) {
        throw new Error("잘못된 등록코드 응답");
      }
      challenge.value = out.challenge.challenge_id;
      code.value = out.pairing_code;
      secret.hidden = false;
      issued = true;
      verify.disabled = false;
      status.textContent = "일회용 등록코드가 발급되었습니다. 이 창에서만 확인할 수 있습니다.";
    } catch {
      clearCodes();
      status.textContent = "등록코드 발급에 실패했습니다. 동의와 로그인 상태를 확인하세요.";
    } finally {
      busy = false;
    }
  });
  verify.addEventListener("click", async () => {
    if (busy || !issued || grantedDevice !== device.value.trim()) return;
    busy = true;
    verify.disabled = true;
    try {
      // This is the existing canonical owner-scoped, read-only Broker
      // directory. Never declare ONLINE based on a browser-issued code.
      const response = await fetch("/api/claw/local-access/devices", {
        method: "GET", mode: "same-origin", credentials: "same-origin",
        redirect: "error", referrerPolicy: "no-referrer", cache: "no-store",
      });
      const result = await response.json();
      if (!response.ok || result?.ok !== true ||
          result?.available !== true || result?.ownerScoped !== true ||
          !Array.isArray(result.devices)) throw new Error("unavailable");
      const matched = result.devices.find(
        (item) => item?.deviceId === grantedDevice
      );
      if (!matched) {
        status.textContent = "아직 이 PC의 서버 등록 기록을 확인하지 못했습니다.";
      } else if (matched.state === "CONNECTED" && matched.usable === true &&
                 matched.revoked === false && matched.expired === false) {
        status.textContent = "서버에서 이 PC의 연결 상태를 확인했습니다.";
        clearCodes();
      } else if (matched.state === "OFFLINE" && matched.revoked === false &&
                 matched.expired === false && matched.usable === false) {
        status.textContent = "PC 등록 기록은 확인됐지만 현재는 오프라인입니다.";
        clearCodes();
      } else {
        status.textContent = "현재 등록이 사용 가능하지 않습니다. PC에서 상태를 확인하세요.";
      }
    } catch {
      status.textContent = "서버 등록 상태를 조회할 수 없습니다. Windows Connector의 상태를 확인하세요.";
    } finally {
      verify.disabled = false;
      busy = false;
    }
  });
})();
"""

from starlette.requests import Request
from starlette.responses import HTMLResponse, PlainTextResponse, Response

from padiem_control_plane.auth_sessions import AuthSessionSnapshot
from .auth_routes import auth_ready, current_user_id
from .b54_canonical_session import resolve_current_b54_canonical_session
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

SETUP_PATH = "/api/claw/connector/enrollments/setup"
SCRIPT_PATH = "/api/claw/connector/enrollments/setup.js"
_HEADERS = {
    "Cache-Control": "no-store, max-age=0",
    "Pragma": "no-cache",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; "
        "connect-src 'self'; base-uri 'none'; form-action 'none'; "
        "frame-ancestors 'none'"
    ),
}
_HTML = """<!doctype html>
<html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Padiem Connector — PC 등록</title>
<style>
body{font:16px system-ui,sans-serif;max-width:650px;margin:3rem auto;padding:0 1.5rem;line-height:1.6}
label{display:block;margin:1rem 0}input:not([type=checkbox]){box-sizing:border-box;width:100%;padding:.7rem}
button{padding:.7rem 1rem;margin:.4rem .5rem .4rem 0;cursor:pointer}
output,pre{display:block;padding:1rem;background:#f4f5f7;white-space:pre-wrap;overflow-wrap:anywhere}
code{font-size:.9em}
</style></head><body>
<h1>Padiem Connector &#8212; PC &#50672;&#44208;</h1>
<p>&#49444;&#52824;&#54620; &#52964;&#45349;&#53552;&#47484; &#49892;&#54665;&#54624; &#49688; &#51080;&#49845;&#45768;&#45796;. &#49436;&#48260; &#50672;&#44208;&#51008; &#46321;&#47197; &#54980; &#54869;&#51064;&#54633;&#45768;&#45796;.</p>
<button type="button" id="native-launch">&#52964;&#45349;&#53552; &#49892;&#54665;</button>
<output id="native-state" role="status" aria-live="polite">&#49444;&#52824;&#54620; &#52964;&#45349;&#53552;&#47484; &#49892;&#54665;&#54624; &#49688; &#51080;&#49845;&#45768;&#45796;. &#49436;&#48260; &#50672;&#44208;&#51008; &#46321;&#47197; &#54980; &#54869;&#51064;&#54633;&#45768;&#45796;.</output>
<section id="pending-pc" hidden>
<output id="pending-state" role="status" aria-live="polite">Padiem Claw 연결 승인을 기다리는 중입니다.</output>
<p id="pending-return" hidden><a href="/">Claw로 돌아가기</a></p>
</section>
<details id="operator-restore"><summary>&#44288;&#47532;&#51088;&#50857; &#46321;&#47197; &#48373;&#44396;</summary>
<p>PC의 <code>padiem-connector status</code>에 표시된 기기 ID를 입력하세요.
등록은 기존 Padiem 로그인 계정과 해당 PC에 대한 명시적 동의가 필요합니다.</p>
<label for="device">PC 기기 ID</label><input id="device" maxlength="256" autocomplete="off" spellcheck="false">
<label><input id="consent" type="checkbox"> 이 PC를 현재 계정에 등록하는 데 동의합니다.</label>
<button type="button" id="grant">등록 동의 승인</button>
<button type="button" id="issue" disabled>일회용 등록코드 발급</button>
<button type="button" id="verify" disabled>서버에서 PC 등록상태 확인</button>
<output id="state" role="status" aria-live="polite">동의를 승인한 후 등록코드를 발급하세요.</output>
<div id="secret" hidden>
<p>다음 두 값을 PC의 운영자 전용 Connector에 입력하세요. 이 페이지는 값을 저장하지 않습니다.</p>
<label for="challenge">Challenge ID</label><input id="challenge" readonly>
<label for="code">일회용 등록코드</label><input id="code" readonly type="text" autocomplete="off">
<p>Windows에서 <code>padiem-connector enroll &lt;challenge_id&gt; --operator-wss-review</code> 실행 후 표시되는 안전한 입력창에 코드를 입력하세요.</p>
</div>
</details>
<script src="/api/claw/connector/enrollments/setup.js" defer></script>
</body></html>"""


async def _signed_b54_owner(request: Request) -> bool:
    try:
        if not auth_ready(request):
            return False
        uid = current_user_id(request)
        if not uid:
            return False
        bridge = await resolve_current_b54_canonical_session(request)
        session = getattr(bridge, "auth_session", None)
        return (
            getattr(bridge, "product_user_id", None) == uid
            and isinstance(session, AuthSessionSnapshot)
            and session.product_id == "b54-padiem-claw"
            and session.is_active(now=datetime.now(timezone.utc))
            and bool(session.tenant_id)
        )
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="connector_owner_setup_page", stage="signed_b54_owner", exc=exc)
        return False


async def owner_setup_page(request: Request) -> Response:
    if not await _signed_b54_owner(request):
        return PlainTextResponse("Padiem owner login required.", status_code=401, headers=_HEADERS)
    return HTMLResponse(_HTML, headers=_HEADERS)


async def owner_setup_script(request: Request) -> Response:
    # Static public code contains NO user/session/device information. The
    # signed-in owner is still rechecked by each POST mutation separately.
    return Response(_SCRIPT, media_type="application/javascript", headers=_HEADERS)
