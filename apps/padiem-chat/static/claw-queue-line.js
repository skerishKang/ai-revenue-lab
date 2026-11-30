(() => {
  "use strict";

  // #9124: the Claw task card of a run that is waiting for its PC.
  // Wording the owner approved: "대기 중 · 앞에 N개 · N초째" and, only when it can be computed
  // from how long earlier commands really took, " · 예상 약 N분". An estimate the server did not
  // measure is left out, never filled in. The cancel button posts the existing run stop.
  const COUNT = (value) => Number.isSafeInteger(value) && value >= 0;

  function valid(queue) {
    return Boolean(queue) && typeof queue === "object" && !Array.isArray(queue)
      && queue.state === "queued";
  }

  function minutes(seconds) {
    return Math.max(1, Math.round(seconds / 60));
  }

  function label(queue, language) {
    if (!valid(queue)) return "";
    const english = String(language || document.documentElement.lang || "").toLowerCase().startsWith("en");
    const parts = [english ? "Waiting" : "대기 중"];
    if (COUNT(queue.ahead)) parts.push(english ? queue.ahead + " ahead" : "앞에 " + queue.ahead + "개");
    if (COUNT(queue.waited_seconds)) {
      parts.push(english ? queue.waited_seconds + " s" : queue.waited_seconds + "초째");
    }
    if (COUNT(queue.estimate_seconds) && queue.estimate_seconds > 0) {
      const wait = minutes(queue.estimate_seconds);
      parts.push(english ? "est. about " + wait + " min" : "예상 약 " + wait + "분");
    }
    return parts.join(" · ");
  }

  // The existing owner stop of a run: work the PC has not started is taken out of the line.
  async function cancel(runId, fetchImpl) {
    if (typeof runId !== "string" || !runId) return false;
    try {
      const response = await (fetchImpl || window.fetch.bind(window))("/api/pc/cancel", {
        method: "POST", credentials: "same-origin", cache: "no-store",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ run_id: runId }),
      });
      if (!response.ok) return false;
      const data = await response.json();
      return Boolean(data) && data.ok === true;
    } catch (_) {
      return false;
    }
  }

  window.PadiemClawQueueLine = Object.freeze({ valid, label, cancel });
})();
