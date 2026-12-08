// #8081 — share-unit approval for the owner's own connection card.
// The card stays a connect-and-name surface; this module renders the reported
// share candidates and the folders already opened, and calls the existing
// owner-scoped roots endpoint. It uses existing theme tokens and adds no CSS
// rule or colour literal.
// #9563: the approve control reads as a button ("이 폴더 열기" is the action,
// the consent sentence is the small note beside it), and a folder that was
// approved stays visible under its PC with its own close action, so the owner
// can see what is open and where to close it.
(() => {
  "use strict";

  const COPY = Object.freeze({
    ko: {
      open: "이 폴더 열기",
      note: "이 공유 폴더 안만 열립니다",
      // Sent to the server as the recorded consent; the server contract pins
      // this sentence, so it never changes with the button label.
      consent: "이 공유 폴더 안만 열린다",
      approved: "사용할 폴더에 추가했습니다.",
      close: "닫기",
      openedLabel: "열린 폴더",
    },
    en: {
      open: "Open this folder",
      note: "This shared folder only stays open",
      consent: "이 공유 폴더 안만 열린다",
      approved: "Added to the folders in use.",
      close: "Close",
      openedLabel: "Open folders",
    },
  });

  let lastApproved = null;

  function language() {
    const lang = (document.documentElement.lang || "ko").toLowerCase();
    return lang.startsWith("en") ? "en" : "ko";
  }

  function copy(code) {
    return COPY[code === "en" ? "en" : "ko"];
  }

  async function approve(link, candidate, onApproved) {
    if (!link || !candidate || typeof candidate.root_ref !== "string") return false;
    const response = await fetch(
      "/api/pc/pairings/" + encodeURIComponent(link.link_id) + "/roots",
      {
        method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          root_ref: candidate.root_ref,
          consent: copy(language()).consent,
        }),
      },
    );
    if (!response.ok) return false;
    lastApproved = { rootRef: candidate.root_ref, linkId: link.link_id };
    if (typeof onApproved === "function") await onApproved();
    return true;
  }

  async function close(link, root, onClosed) {
    if (!link || !root || typeof root.root_ref !== "string") return false;
    if (typeof onClosed !== "function") return false;
    // The card's own action reports the result on the card's status line and
    // reloads the list, which drops the closed folder from the row.
    await onClosed(link, root);
    return true;
  }

  function notice(rootRef, linkId, text) {
    const chip = document.createElement("span");
    chip.className = "pc-pairing-share-notice";
    chip.setAttribute("role", "status");
    chip.setAttribute("aria-live", "polite");
    chip.textContent = text;
    chip.dataset.rootRef = rootRef;
    if (linkId) chip.dataset.linkId = linkId;
    return chip;
  }

  // #9563 (2): a PC line keeps showing the folders opened for it, each with
  // its own close button, so an approved folder never disappears from the
  // card. Candidates stay in their own rows above it.
  function mountOpened(row, link, words, onClose) {
    const roots = Array.isArray(link.roots)
      ? link.roots.filter((root) => root && typeof root.root_ref === "string")
      : [];
    if (!roots.length) return;
    const wrap = document.createElement("div");
    wrap.className = "pc-pairing-shares-opened";
    wrap.setAttribute("style", "display:flex;flex:1 1 100%;align-items:center;"
      + "gap:8px;flex-wrap:wrap;min-height:32px;");
    const label = document.createElement("span");
    label.className = "pc-pairing-shares-opened-label";
    label.textContent = words.openedLabel + ":";
    label.setAttribute("style", "flex:none;font-size:12px;font-weight:700;"
      + "color:var(--muted);");
    wrap.append(label);
    for (const root of roots) {
      const chip = document.createElement("span");
      chip.className = "pc-pairing-share-opened";
      chip.setAttribute("style", "display:inline-flex;align-items:center;gap:6px;"
        + "min-height:32px;padding:2px 8px;border:1px solid var(--line);"
        + "border-radius:var(--radius-xs);background:var(--panel);");
      chip.dataset.rootRef = root.root_ref;
      const name = document.createElement("span");
      name.textContent = root.label || root.path || "";
      name.setAttribute("style", "overflow:hidden;text-overflow:ellipsis;"
        + "white-space:nowrap;font-size:12px;color:var(--muted);");
      chip.append(name);
      if (lastApproved && lastApproved.rootRef === root.root_ref
          && lastApproved.linkId === link.link_id) {
        chip.append(notice(root.root_ref, link.link_id, words.approved));
      }
      if (typeof onClose === "function") {
        const button = document.createElement("button");
        button.className = "pc-pairing-share-close";
        button.type = "button";
        button.textContent = words.close;
        button.setAttribute("style", "flex:none;min-height:32px;padding:2px 10px;"
          + "border:1px solid var(--line);border-radius:var(--radius-xs);"
          + "background:var(--panel);color:var(--danger);cursor:pointer;"
          + "font:inherit;font-size:11px;font-weight:700;");
        button.addEventListener("click", () => { void close(link, root, onClose); });
        chip.append(button);
      }
      wrap.append(chip);
    }
    row.append(wrap);
  }

  function mount(row, link, onApproved, onClose) {
    const words = copy(language());
    mountOpened(row, link, words, onClose);
    const candidates = Array.isArray(link.share_candidates) ? link.share_candidates : [];
    if (!candidates.length) return;
    const wrap = document.createElement("div");
    wrap.className = "pc-pairing-shares";
    wrap.setAttribute("style", "display:grid;flex:1 1 100%;gap:6px;");
    for (const candidate of candidates) {
      if (!candidate || typeof candidate.root_ref !== "string") continue;
      const share = document.createElement("div");
      share.className = "pc-pairing-share";
      share.setAttribute("style", "display:flex;align-items:center;gap:8px;min-height:32px;"
        + "padding:4px 8px;border:1px solid var(--line);border-radius:var(--radius-sm);"
        + "background:var(--panel);");
      share.dataset.rootRef = candidate.root_ref;
      const name = document.createElement("span");
      name.className = "pc-pairing-share-name";
      name.textContent = (candidate.mapped_drive ? candidate.mapped_drive + " " : "")
        + (candidate.label || candidate.path || "");
      name.setAttribute("style", "overflow:hidden;text-overflow:ellipsis;"
        + "white-space:nowrap;font-size:12px;color:var(--muted);");
      // #9563 (1): the consent sentence is the small note, the button is the
      // action, and both stay on one row with a 44px press target.
      const note = document.createElement("span");
      note.className = "pc-pairing-share-note";
      note.textContent = words.note;
      note.setAttribute("style", "overflow:hidden;text-overflow:ellipsis;"
        + "white-space:nowrap;font-size:11px;color:var(--muted);");
      const button = document.createElement("button");
      button.className = "pc-pairing-share-approve";
      button.type = "button";
      button.textContent = words.open;
      button.setAttribute("aria-label", words.open + " — " + name.textContent
        + " (" + words.note + ")");
      button.setAttribute("style", "flex:none;min-height:44px;padding:6px 14px;"
        + "border:1px solid var(--line);border-radius:var(--radius-xs);"
        + "background:var(--panel);color:var(--accent-strong);cursor:pointer;"
        + "font:inherit;font-size:12px;font-weight:700;");
      button.addEventListener("click", () => { void approve(link, candidate, onApproved); });
      share.append(name, note, button);
      wrap.append(share);
    }
    row.append(wrap);
  }

  window.PadiemPcShareApproval = Object.freeze({ copy, mount, approve, close });
})();
