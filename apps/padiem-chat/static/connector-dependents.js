// #8985 — the shared "what uses this connection" line for the removal confirm.
//
// The Connectors screen already has three reviewed removal flows (Drive, Gmail,
// the GitHub/Drive generic manager). Each keeps its own two-click confirm; this
// module only fetches the read-only dependency summary and writes ONE bounded
// sentence into the flow's existing feedback element, before the second click.
// It never confirms, cancels, posts or changes a connection.
(() => {
  "use strict";

  const COPY = {
    loading: "connectors-dependents-loading",
    both: "connectors-dependents-usage",
    automations: "connectors-dependents-automations-only",
    projects: "connectors-dependents-projects-only",
    unknown: "connectors-dependents-unknown",
  };
  const TIMEOUT_MS = 1500; // tier-limit-keep: 4 확인 조회 대기 상한(응답 지연 보호)

  function text(key, variables) {
    const locale = window.__padiemLocale;
    if (locale && typeof locale.text === "function") return locale.text(key, variables || null);
    return key;
  }

  function sentence(summary) {
    if (!summary || summary.available !== true) return text(COPY.unknown);
    const kinds = summary.kinds || {};
    const automations = Number(kinds.automations?.count) || 0;
    const projects = Number(kinds.projects?.count) || 0;
    if (automations > 0 && projects > 0) return text(COPY.both, {automations, projects});
    if (automations > 0) return text(COPY.automations, {automations});
    if (projects > 0) return text(COPY.projects, {projects});
    // Nothing uses it: keep the flow's own confirm sentence.
    return null;
  }

  async function summary(connectorId) {
    const controller = typeof AbortController === "function" ? new AbortController() : null;
    const timer = setTimeout(() => controller && controller.abort(), TIMEOUT_MS);
    try {
      const response = await fetch(
        `/api/connectors/${encodeURIComponent(connectorId)}/dependents`,
        {credentials: "same-origin", cache: "no-store",
         headers: {Accept: "application/json"},
         signal: controller ? controller.signal : undefined},
      );
      const body = await response.json().catch(() => null);
      return response.ok && body && body.ok === true ? body : null;
    } catch (_) {
      return null;
    } finally {
      clearTimeout(timer);
    }
  }

  function styleNotice(element) {
    // #7811: theme tokens only. The confirm line sits on the page backdrop in
    // some themes, so give exactly the lines that carry the usage answer the
    // same bright chip + ink pairing the connector buttons already use.
    if (!element || !element.style) return;
    element.style.padding = "6px 10px";
    element.style.borderRadius = "var(--radius-sm)";
    element.style.background = "var(--capability-nav-connectors-surface)";
    element.style.color = "var(--text-panel-ink)";
  }

  function currentConnectorId() {
    const view = document.getElementById("connectorDetail");
    if (view && !view.hidden) {
      const match = /^#connectors\/(.+)$/.exec(String(window.location.hash || ""));
      if (match) return decodeURIComponent(match[1]);
    }
    return "";
  }

  function connectorIdFor(card) {
    const explicit = card && card.dataset ? card.dataset.connectorId : "";
    if (explicit === "connector:google:drive@1") return "google-drive";
    if (explicit === "connector:google:gmail@1") return "gmail";
    if (explicit === "connector:google:calendar@1") return "google-calendar";
    if (card && card.dataset && card.dataset.connector === "github") return "github";
    return card && card.dataset ? card.dataset.connector === "google-drive" ? "google-drive" : "" : "";
  }

  async function descriptionFor(card) {
    const id = connectorIdFor(card) || currentConnectorId();
    if (!id) return null;
    const summaryBody = await summary(id);
    return sentence(summaryBody);
  }

  window.PadiemConnectorDependents = Object.freeze({
    text,
    sentence,
    summary,
    descriptionFor,
    connectorIdFor,
    styleNotice,
  });
})();
