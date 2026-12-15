/* The install file's 10-minute clock, shared by the Connectors PC card and the
 * 내 컴퓨터 guide (#7962). The server owns the deadline: it stamps the same
 * expiry into the download response that it enforces, and its polling answer
 * reports each code's state. Keep only public download metadata here, never
 * the file, a pairing code or a token value.
 */
(() => {
  "use strict";
  // list_codes reports the install state. `expired` is what it answers for a
  // pending code whose clock ran out, `cancelled` is the owner's cancel or a
  // revoked token, and the token states say the file itself no longer works.
  // `claimed` alone proves neither failure nor a direct connection.
  const DEAD_CODE_STATES = new Set(["expired", "cancelled"]);
  const DEAD_TOKEN_STATES = new Set(["expired", "revoked"]);

  function isDead(code) {
    if (!code) return false;
    return DEAD_CODE_STATES.has(code.state)
      || DEAD_TOKEN_STATES.has(code.install_token_state);
  }

  function findCode(codes, codeId) {
    if (!codeId || !Array.isArray(codes)) return null;
    return codes.find((code) => code && code.code_id === codeId) || null;
  }

  // Seconds left on the server's deadline, or null when the answer carries
  // none. A missing expiry keeps the one static sentence and no timer.
  function secondsLeft(expiresAt, now) {
    const stamp = Date.parse(expiresAt || "");
    if (!Number.isFinite(stamp)) return null;
    return Math.ceil((stamp - (now === undefined ? Date.now() : now)) / 1000);
  }

  function isStamped(expiresAt) {
    return secondsLeft(expiresAt) !== null;
  }

  // #8915: the browser clock and the server's can disagree, and a clock that
  // runs ahead makes every fresh file look already expired. The download
  // response carries the server's own Date header, so the offset between the
  // two clocks turns the deadline judgment into server time. A response
  // without the header keeps the browser clock (null).
  function skew(dateHeader) {
    const stamp = Date.parse(dateHeader || "");
    return Number.isFinite(stamp) ? stamp - Date.now() : null;
  }

  function formatRemaining(totalSeconds) {
    const minutes = Math.floor(totalSeconds / 60);
    const clock = String(totalSeconds % 60).padStart(2, "0");
    const english = (document.documentElement.lang || "ko").toLowerCase()
      .startsWith("en");
    return english ? `${minutes}m ${clock}s` : `${minutes}분 ${clock}초`;
  }

  function hasHelperTicket(headers) {
    return headers?.get?.("X-Padiem-Helper-Ticket") === "1";
  }

  function downloadInfo(headers) {
    return {
      codeId: headers?.get?.("X-PC-Pairing-Code-Id") || null,
      expiresAt: headers?.get?.("X-PC-Pairing-Expires-At") || null,
      serverSkew: skew(headers?.get?.("date")),
      helperTicket: hasHelperTicket(headers),
    };
  }

  // Keep both the program and the ticketed script (including its BOM) intact.
  async function readInstaller(response, maxBytes) {
    const bytes = await response.arrayBuffer();
    if (!bytes?.byteLength || bytes.byteLength > maxBytes) {
      return { ok: false, status: 0, code: "pc_pairing_too_large" };
    }
    return {
      ok: true,
      bytes,
      status: response.status,
      code: null,
      ...downloadInfo(response.headers),
    };
  }

  function directText() {
    return (document.documentElement.lang || "ko").toLowerCase().startsWith("en")
      ? {
        waiting: "Waiting for a direct helper connection",
        confirmed: "Direct helper connection confirmed",
        failed: "Direct helper connection failed",
      } : {
        waiting: "도우미 직접 접속 기다리는 중",
        confirmed: "도우미 직접 접속 확인됨",
        failed: "도우미 직접 접속 실패",
      };
  }

  // Each download owns its own clock. A direct receipt belongs to one code id,
  // not to a link (which can be reused), a key issuance or a presence update.
  function watchInstall({ codeId, expiresAt, serverSkew, helperTicket }, parts, locale, finish) {
    let timer = null;
    let deadlinePoll = null;
    let finalRead = false;
    let outcome = null;
    let claimed = false;

    function clear() {
      if (timer) clearInterval(timer);
      timer = null;
      deadlinePoll = null;
      parts.deadline.hidden = true;
    }

    function end(reason) {
      outcome = reason;
      clear();
      paintStatus();
      finish(reason);
    }

    function paintClock() {
      if (outcome) return;
      const t = locale();
      const now = serverSkew == null ? undefined : Date.now() + serverSkew;
      const left = secondsLeft(expiresAt, now);
      if (left !== null && left <= 0) {
        if (!helperTicket) return end("expired");
        parts.deadline.hidden = true;
        return deadlinePoll?.();
      }
      parts.deadline.textContent = left === null ? t.deadline : t.deadline + " "
        + t.remaining.replace("{time}", formatRemaining(left));
      parts.deadline.hidden = false;
    }

    function paintStatus() {
      const t = locale();
      parts.wait.textContent = helperTicket && !outcome ? directText().waiting : t.wait;
      parts.expiredText.textContent = t.expired;
      if (!helperTicket) return;
      if (outcome === "failed") parts.expiredText.textContent = directText().failed;
      if (outcome === "expired") parts.expiredText.textContent = directText().failed + " · " + t.expired;
    }

    function repaint() {
      paintStatus();
      paintClock();
    }

    function start() {
      if (helperTicket && !codeId) return end("failed");
      repaint();
      if (!outcome && isStamped(expiresAt)) timer = setInterval(paintClock, 1000);
    }

    // Save one ordinary poll for the server deadline. A hidden surface or an
    // in-flight read defers that poll to the next clock tick, without spending it.
    function schedulePoll(tick, handle, maxRounds) {
      if (!helperTicket || !isStamped(expiresAt)) return tick;
      deadlinePoll = () => tick(true);
      return () => {
        if (!finalRead && handle.rounds + 1 < maxRounds) return tick();
      };
    }

    // Only the latest accepted list response can settle the deadline. A newer
    // refresh can supersede the poll while its response is still in flight.
    function beginFinalRead() {
      finalRead = true;
      clear();
    }

    function inspect(codes) {
      if (outcome) return;
      const code = findCode(codes, codeId);
      if (helperTicket && code?.state === "claimed") claimed = true;
      if (helperTicket && (code?.state === "cancelled" || code?.install_token_state === "revoked")) {
        return end("failed");
      }
      // A claimed install's receipt outlives its download token, not revocation.
      if (helperTicket && code?.state === "claimed" && code.helper_direct === "confirmed") {
        return end("confirmed");
      }
      if (isDead(code)) return end("expired");
      if (helperTicket && code?.helper_direct === "failed") return end("failed");
      if (finalRead) end("expired");
    }

    return {
      codeId, helperTicket, start, clear, repaint, inspect, schedulePoll, beginFinalRead,
      unanswered() {
        if (finalRead && !outcome) end("failed");
      },
      get claimed() { return claimed; },
      get confirmed() { return outcome === "confirmed"; },
    };
  }

  window.PadiemPcInstallDeadline = {
    isDead,
    findCode,
    secondsLeft,
    isStamped,
    skew,
    formatRemaining,
    hasHelperTicket,
    downloadInfo,
    readInstaller,
    directText,
    watchInstall,
  };
})();