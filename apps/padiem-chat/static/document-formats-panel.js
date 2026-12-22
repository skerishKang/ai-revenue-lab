/* #10292 — the 지원 형식 (supported formats) panel lists what the file picker
 * really accepts. The one truth is PadiemAttachmentCapabilities: the same
 * object the input's accept attribute, the attach button and the starter card
 * copy derive from, including the runtime binary-support gate. Nothing here
 * writes a format name of its own, so the panel can never drift from the
 * files the picker offers.
 */
(() => {
  "use strict";

  function text(key) {
    const value = window.__padiemLocale?.text?.(key);
    return typeof value === "string" && value && value !== key ? value : "";
  }

  function render() {
    const panel = document.getElementById("documentFormatsPanel");
    const capabilities = window.PadiemAttachmentCapabilities;
    if (!panel || !capabilities) return;
    const language = document.documentElement.lang === "en" ? "en" : "ko";
    const copy = capabilities.copy(language);
    let title = panel.querySelector("strong");
    if (!title) {
      title = document.createElement("strong");
      title.setAttribute("data-locale-key", "document-formats");
    }
    title.textContent = text("document-formats") || title.textContent;
    const rows = [
      ["attachment-photo", copy.imageFormats],
      ["attachment-document", copy.documentFormats],
    ].map(([labelKey, formats]) => {
      const row = document.createElement("p");
      row.dataset.formatsGroup = labelKey;
      const label = text(labelKey);
      row.textContent = label ? `${label} ${formats}` : formats;
      return row;
    });
    panel.replaceChildren(title, ...rows);
  }

  // The locale table is filled on DOMContentLoaded, so the first paint of the
  // panel waits for the same moment; every later language or capability change
  // redraws the rows.
  function start() {
    const toggle = document.getElementById("documentFormatsToggle");
    render();
    if (toggle) toggle.addEventListener("click", render);
    window.addEventListener("padiem:localechange", render);
    window.addEventListener("padiem:attachmentcapabilitychange", render);
    window.addEventListener("padiem:file-lane-capability", render);
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start, { once: true });
  else start();
})();
