/* #10295 — the PC pairing read's own deadline retry and verdict.
 *
 * One read stops at its own deadline (pc_pairing_timeout) or because the page
 * stopped it (pc_pairing_aborted). A stopped read is never a failure; a
 * deadline keeps a confirmed list, retries once when nothing was ever
 * confirmed, and settles as a failure only after that second deadline.
 * This lives beside pc-connect-flow.js so that file keeps its #7216 size cap.
 */
(() => {
  "use strict";

  const TIMEOUT = "pc_pairing_timeout";
  const ABORTED = "pc_pairing_aborted";

  function failure(ownDeadline, aborted, errorName) {
    if (ownDeadline) return TIMEOUT;
    if (aborted || errorName === "AbortError") return ABORTED;
    return null;
  }

  function failureResult(code) {
    return {
      ok: false, code, status: 0, body: null, text: "",
      ...(code === ABORTED ? { aborted: true } : {}),
    };
  }

  function needsReRead(result, state) {
    return result?.code === TIMEOUT && state.read !== "ok";
  }

  // The last confirmed list is the answer of a refresh that got none: no
  // surface clears its rows or shows a failure for it.
  function confirmedResult(state) {
    return {
      ok: true, status: 200, code: null, aborted: true, text: "",
      body: {
        ok: true, links: state.links.slice(), codes: state.codes.slice(),
        selectedDeviceId: state.selectedDeviceId,
      },
    };
  }

  // Returns null for an ordinary settled answer. For a timeout/abort it
  // applies the verdict to state and answers the settled result.
  function settle(result, { state, publish, install }) {
    if (result?.code !== ABORTED && result?.code !== TIMEOUT) return null;
    // A stopped read is never a failure; a deadline keeps what was confirmed
    // and fails only when there is no confirmed list to keep.
    if (state.read === "ok") return { result: confirmedResult(state) };
    if (result.code === ABORTED) {
      if (state.read !== "checking") {
        state.read = "checking";
        publish();
      }
      return { result };
    }
    // A second deadline without a confirmed list: the settled failure.
    state.everRead = true;
    state.selectedDeviceId = null;
    state.read = "unavailable";
    state.endpointMissing = false;
    if (install) install.unanswered?.();
    publish();
    return { result };
  }

  window.PadiemPcConnectRetry = Object.freeze({
    failure, failureResult, needsReRead, settle,
  });
})();
