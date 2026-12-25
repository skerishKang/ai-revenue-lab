/* B62 Padiem Chat / B54 Padiem Claw — the ONE computer connection state.
 *
 * The connect flow's pairing list is the one shared PC status value (plus the
 * older device-directory snapshot only for pages that do not load the flow).
 * This module turns that one value into the state that the composer status
 * control and the Connectors computer card render, so the surfaces can never
 * disagree about whether a computer is connected.
 *
 * The state vocabulary is the one the Connectors screen uses:
 *
 *   connected    — the server proved a usable computer
 *   connecting   — the state is still being read
 *   disconnected — no computer is connected
 *   unavailable  — the state could NOT be read (an error, never an OFF)
 *   preparing    — the computer connection lane is not set up here
 *
 * Nothing here ever claims a connection the server did not prove, and this
 * module opens no connection of its own: it only reads the published
 * snapshot and asks the existing directory control to re-read it.
 */
(() => {
  "use strict";

  const DIRECTORY_EVENT = "padiem:claw-device-directory";
  const PAIRING_EVENT = "padiem:pc-pairing-state";
  const STATE_EVENT = "padiem:computer-connection";

  const STATE = Object.freeze({
    CONNECTED: "connected",
    CONNECTING: "connecting",
    DISCONNECTED: "disconnected",
    UNAVAILABLE: "unavailable",
    PREPARING: "preparing",
  });
  // The server's six verdicts, shared with every screen through the display map.
  const SERVER_STATES = Object.freeze([
    "ready", "preparing", "offline", "paused", "none", "check_failed",
  ]);
  function serverVerdict(snapshot) {
    if (!snapshot || typeof snapshot !== "object") return "";
    const direct = typeof snapshot.connection_state === "string"
      ? snapshot.connection_state : "";
    if (SERVER_STATES.includes(direct)) return direct;
    if (snapshot.read === "not_ready" || snapshot.read === "unavailable") return "check_failed";
    if (snapshot.read !== "ok") return "";
    const state = typeof snapshot.state === "string" ? snapshot.state : "";
    return SERVER_STATES.includes(state) ? state : "";
  }

  function current() {
    const snapshot = window.PadiemClawDeviceDirectory;
    return snapshot && typeof snapshot === "object" ? snapshot : null;
  }

  function isPhoneDevice(device) {
    const platform = typeof device?.platform === "string"
      ? device.platform.trim().toLowerCase() : "";
    return platform === "android" || platform === "phone" || platform === "휴대폰";
  }

  function usableDevice(device) {
    return Boolean(
      device && !isPhoneDevice(device) && device.online === true &&
      device.revoked !== true && device.expired !== true,
    );
  }

  /* A server-confirmed execution target is NOT an online state. The Mesh
     execution grant says the server will route an approved task to this PC;
     it says nothing about whether the PC is reachable right now. The
     directory marks that row `executable` (state ACTION_REQUIRED or a saved
     Mesh target), and the flag is used only to avoid claiming the PC is
     disconnected. */
  function executableDevice(device) {
    return Boolean(device && !isPhoneDevice(device) && device.executable === true);
  }

  /* The one classification. The saved execution target decides the state when
     there is one: no other computer is substituted for it. */
  function classify(snapshot) {
    const verdict = serverVerdict(snapshot);
    if (verdict) return verdict;
    if (!snapshot || snapshot.readCompleted !== true) return STATE.CONNECTING;
    const status = typeof snapshot.statusCode === "string" ? snapshot.statusCode : "";
    if (status === "loading") return STATE.CONNECTING;
    if (status === "unconfigured") return STATE.PREPARING;
    if (status === "unavailable" || status === "readFailed" || status === "failed") {
      return STATE.UNAVAILABLE;
    }
    if (status === "login") return STATE.DISCONNECTED;
    if (snapshot.available !== true) return STATE.UNAVAILABLE;
    const devices = Array.isArray(snapshot.devices) ? snapshot.devices : [];
    if (!devices.length) return STATE.DISCONNECTED;
    const savedTargetId = typeof snapshot.savedTargetId === "string"
      ? snapshot.savedTargetId
      : "";
    if (savedTargetId) {
      const target = devices.find((device) => device.deviceId === savedTargetId);
      if (!target) return STATE.UNAVAILABLE;
      if (usableDevice(target)) return STATE.CONNECTED;
      if (target.revoked === true || target.expired === true) return STATE.UNAVAILABLE;
      // A saved Mesh target with no observed online state is unconfirmed,
      // not disconnected: the server already granted execution to it.
      if (executableDevice(target)) return STATE.UNAVAILABLE;
      return STATE.DISCONNECTED;
    }
    if (devices.some(usableDevice)) return STATE.CONNECTED;
    // The same rule without a saved target: a PC that the server marked as an
    // execution target must not be shown as entirely disconnected while its
    // online state is unobserved.
    if (devices.some(executableDevice)) return STATE.UNAVAILABLE;
    const needsAttention = devices.every((device) => (
      device.revoked === true || device.expired === true ||
      device.state === "ACTION_REQUIRED"
    ));
    return needsAttention ? STATE.UNAVAILABLE : STATE.DISCONNECTED;
  }

  /* The pairing list is the one shared PC status value the first-screen card,
     Connectors card, Claw home card and composer all read. Older directory
     snapshots remain a fallback only for pages/harnesses that do not load the
     connect flow. */
  function pairingSnapshot() {
    const flow = window.PadiemPcConnectFlow;
    if (!flow || typeof flow.current !== "function") return null;
    try {
      const snapshot = flow.current();
      if (!snapshot || typeof snapshot.read !== "string" || snapshot.read === "idle"
        || snapshot.endpointMissing === true) return null;
      return snapshot;
    } catch (_error) {
      return null;
    }
  }

  function classifyPairing(snapshot) {
    // The web session ended: a sign-in word, never a PC verdict or a failure.
    if (snapshot && snapshot.read === "login") return snapshot.state;
    const verdict = serverVerdict(snapshot);
    if (verdict) return verdict;
    if (snapshot && (snapshot.read === "not_ready" || snapshot.read === "unavailable")) {
      return "check_failed";
    }
    return "checking";
  }

  function publish() {
    const pairing = pairingSnapshot();
    if (pairing) {
      const state = classifyPairing(pairing);
      const api = window.PadiemPcConnectionDisplay;
      const display = api ? api.of(state) : { label: state, color: "" };
      const detail = {
        state: state,
        connection_state: state,
        label: display.label,
        color: display.color,
        devices: [],
        readCompleted: true,
        statusCode: pairing.read === "ok" ? "ok" : String(pairing.read || ""),
        executableReady: false,
        source: "pairings",
      };
      window.PadiemComputerConnection = detail;
      if (typeof window.dispatchEvent === "function" && typeof CustomEvent === "function") {
        window.dispatchEvent(new CustomEvent(STATE_EVENT, { detail: detail }));
      }
      return detail;
    }
    const snapshot = current();
    const state = classify(snapshot);
    const devices = snapshot && Array.isArray(snapshot.devices) ? snapshot.devices : [];
    const detail = {
      state: state,
      devices: devices,
      readCompleted: Boolean(snapshot && snapshot.readCompleted === true),
      statusCode: snapshot && typeof snapshot.statusCode === "string"
        ? snapshot.statusCode
        : "",
      // Presentation fact only: the server confirmed an execution target, so
      // the surfaces can name an unconfirmed online state instead of a
      // generic failure. It is never treated as an online state.
      executableReady: devices.some(executableDevice),
    };
    window.PadiemComputerConnection = detail;
    if (typeof window.dispatchEvent === "function" && typeof CustomEvent === "function") {
      window.dispatchEvent(new CustomEvent(STATE_EVENT, { detail: detail }));
    }
    return detail;
  }

  /* Ask the EXISTING directory control to re-read the canonical endpoint.
     The directory module stays the only reader; this only triggers its own
     refresh control, so no second connection and no second authority. */
  function requestRead() {
    const refresh = document.querySelector(".claw-device-manager-refresh");
    if (refresh && typeof refresh.click === "function") {
      refresh.click();
      return true;
    }
    return false;
  }

  function install() {
    window.addEventListener(DIRECTORY_EVENT, () => { publish(); });
    window.addEventListener(PAIRING_EVENT, () => { publish(); });
    for (const evt of ["padiem:auth-state", "padiem:auth-changed", "padiem:account-changed"]) {
      window.addEventListener(evt, () => { publish(); });
    }
    publish();
  }

  if (typeof window === "undefined" || typeof document === "undefined") return;
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", install, { once: true });
  } else {
    install();
  }

  window.PadiemComputerConnectionState = Object.freeze({
    STATE: STATE,
    classify: classify,
    classifyPairing: classifyPairing,
    current: publish,
    requestRead: requestRead,
  });
})();
