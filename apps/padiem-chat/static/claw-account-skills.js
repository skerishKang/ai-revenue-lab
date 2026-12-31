/* #8981 PR 2: account-only skill proposals after verified multi-step PC work. */
(() => {
  "use strict";
  const ROOT = "/api/claw/skills";
  const RUN = /^run_[0-9a-f]{24}$/;
  const RECEIPT = /^dsp_[0-9a-f]{32}$/;
  const SKILL = /^skl_[0-9a-f]{32}$/;
  const observed = new Map();
  const offered = new Set();
  const revisionsOffered = new Set();
  const list = document.getElementById("accountSkillList");
  const libraryPanel = document.getElementById("librarySkillsPanel");
  const libraryStatus = document.getElementById("accountSkillLibraryStatus");
  const trashToggle = document.getElementById("accountSkillTrashToggle");
  let ownerIdentity = "";
  let listGeneration = 0;
  let rows = [];
  let nextCursor = null;
  let loading = false;
  let libraryOpenPending = false;
  let trashMode = false;

  function text(key, vars) {
    return window.__padiemLocale?.text?.(key, vars) || key;
  }
  function element(tag, cls, key) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (key) {
      node.dataset.skillLocale = key;
      node.textContent = text(key);
    }
    return node;
  }
  function message(where, key, error) {
    if (!where) return;
    where.textContent = text(key);
    where.dataset.error = error ? "true" : "false";
  }
  function button(key, primary, action, cls = "account-skill-action") {
    const node = element("button", cls, key);
    node.type = "button";
    if (primary) node.dataset.primary = "true";
    node.addEventListener("click", action);
    return node;
  }
  function currentOwner() {
    const session = window.PadiemAuthSession?.get?.();
    if (!session || session.authenticated !== true) return "";
    return typeof session.ownerKey === "string" && session.ownerKey ? session.ownerKey : "";
  }
  function syncTrashToggle() {
    if (!trashToggle) return;
    trashToggle.setAttribute("aria-pressed", trashMode ? "true" : "false");
    const key = trashMode ? "skill-library-trash-toggle-off" : "skill-library-trash-toggle";
    trashToggle.dataset.skillLocale = key;
    trashToggle.textContent = text(key);
  }
  function resetOwner() {
    const key = currentOwner();
    if (key === ownerIdentity) return;
    ownerIdentity = key;
    observed.clear();
    offered.clear();
    revisionsOffered.clear();
    rows = [];
    nextCursor = null;
    trashMode = false;
    syncTrashToggle();
    listGeneration += 1;
    loading = false;
    libraryOpenPending = false;
    if (list) list.replaceChildren();
    if (libraryPanel && !libraryPanel.hidden) {
      message(libraryStatus, key ? "skill-library-empty" : "skill-library-signin");
    }
  }
  async function api(path, method = "GET", body) {
    const options = {
      method, credentials: "same-origin", cache: "no-store",
      headers: { Accept: "application/json" },
    };
    if (body !== undefined) {
      options.headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(body);
    }
    const response = await fetch(ROOT + path, options);
    const data = await response.json().catch(() => null);
    if (!response.ok || data?.ok !== true) throw new Error("skill_request_failed");
    return data;
  }

  // A visual progress frame cannot create eligibility: server receipts and the
  // completed owner-scoped run are always revalidated by POST /proposals.
  function observePcProgress(runId, frame) {
    resetOwner();
    if (!ownerIdentity || !RUN.test(runId || "") || !frame
        || frame.pc_run_id !== runId || frame.stage !== "result"
        || !RECEIPT.test(frame.dispatch_id || "")) return;
    const refs = observed.get(runId) || new Set();
    refs.add(frame.dispatch_id);
    observed.set(runId, refs);
  }

  function reviewCard(article, initial, runId, ownerAtStart, options = {}) {
    if (!article?.isConnected || currentOwner() !== ownerAtStart) return;
    const body = options.host || article.querySelector(".assistant-body");
    if (!body || body.querySelector(".account-skill-offer")) return;
    const card = element("section", "account-skill-offer");
    card.dataset.skillRun = runId;
    const heading = element("h3", "", options.titleKey || "skill-offer-title");
    const help = element("p", "", options.helpKey || "skill-offer-note");
    const actions = element("div", "account-skill-actions");
    const editor = element("div", "account-skill-review");
    editor.hidden = true;
    const status = element("p", "account-skill-status");
    let proposal = initial;
    let sending = false;
    let confirmed = true;
    let inputs = [];

    function documentValue() {
      return {
        name: inputs[0].value,
        description: inputs[1].value,
        steps: inputs.slice(2).map(item => item.value),
      };
    }
    function paintEditor() {
      editor.replaceChildren();
      editor.appendChild(element("h3", "", "skill-review-heading"));
      editor.appendChild(element("p", "", "skill-review-proof"));
      const fields = [
        ["skill-review-name", proposal.name, "input"],
        ["skill-review-description", proposal.description, "textarea"],
        ...proposal.steps.map(item => ["skill-review-steps", item.text, "textarea"]),
      ];
      inputs = fields.map(([labelKey, value, tag]) => {
        const field = element("label", "account-skill-field");
        field.appendChild(element("span", "", labelKey));
        const input = document.createElement(tag);
        if (tag === "input") input.type = "text";
        else input.rows = 2;
        input.value = value || "";
        input.addEventListener("input", () => {
          confirmed = false;
          save.disabled = true;
          message(status, "skill-review-recheck");
        });
        field.appendChild(input);
        editor.appendChild(field);
        return input;
      });
      editor.appendChild(element("p", "", "skill-review-redacted"));
      editor.appendChild(element("p", "", "skill-review-not-saved"));
      const editActions = element("div", "account-skill-actions");
      const check = button("skill-review-edit-check", false, async () => {
        if (sending) return;
        sending = true;
        try {
          const response = await api("/proposals", "PATCH", {
            proposal_id: proposal.proposal_id,
            digest: proposal.digest,
            document: documentValue(),
          });
          if (!article.isConnected || currentOwner() !== ownerAtStart) return;
          proposal = response.proposal;
          confirmed = true;
          paintEditor(); // Server-redacted text is shown again before approval.
          message(status, "skill-review-redacted");
        } catch (_) {
          message(status, "skill-review-error", true);
        } finally {
          sending = false;
        }
      });
      const save = button("skill-review-save", true, async () => {
        if (sending || !confirmed) return;
        sending = true;
        save.disabled = true;
        message(status, "skill-review-saving");
        try {
          await api("/approve", "POST", {
            proposal_id: proposal.proposal_id,
            digest: proposal.digest,
            approved: true,
          });
          if (!article.isConnected || currentOwner() !== ownerAtStart) return;
          card.replaceChildren(element("p", "account-skill-status", "skill-review-saved"));
          window.dispatchEvent(new CustomEvent("padiem:skill-saved"));
          window.dispatchEvent(new CustomEvent("padiem:account-skill-changed"));
        } catch (_) {
          message(status, "skill-review-error", true);
          save.disabled = false;
        } finally {
          sending = false;
        }
      });
      save.disabled = !confirmed;
      editActions.append(check, save);
      editor.appendChild(editActions);
    }

    async function reject() {
      if (sending) return;
      sending = true;
      try {
        await api("/reject", "POST", { proposal_id: proposal.proposal_id });
        card.remove();
      } catch (_) {
        message(status, "skill-review-error", true);
      } finally {
        sending = false;
      }
    }
    const open = button("skill-offer-review", true, () => {
      editor.hidden = false;
      open.disabled = true;
      paintEditor();
    });
    const decline = button("skill-offer-no", false, () => { void reject(); });
    actions.append(open, decline);
    card.append(heading, help, actions, editor, status);
    body.appendChild(card);
  }

  async function offerCompleted(article, runId) {
    resetOwner();
    const owner = ownerIdentity;
    if (!owner || !RUN.test(runId || "") || offered.has(runId)
        || !article?.isConnected) return false;
    const refs = [...(observed.get(runId) || [])];
    if (refs.length < 2) return false;
    offered.add(runId); // Covers duplicate terminal frames and repeated render.
    observed.delete(runId);
    try {
      const result = await api("/proposals", "POST", {
        run_id: runId,
        dispatch_ids: refs,
        name: text("skill-default-name"),
        description: text("skill-default-when"),
      });
      if (!result.proposal || !article.isConnected || currentOwner() !== owner) return false;
      reviewCard(article, result.proposal, runId, owner);
      return true;
    } catch (_) {
      // Without canonical terminal receipts the request fails closed. Never
      // show a save card for a model answer, one tool call or failed work.
      return false;
    }
  }

  async function offerRevision(article, runId, skillId) {
    resetOwner();
    const owner = ownerIdentity;
    if (!owner || !RUN.test(runId || "") || !SKILL.test(skillId || "")
        || !article?.isConnected || revisionsOffered.has(runId)) return false;
    const refs = [...(observed.get(runId) || [])];
    if (!refs.length) return false;
    revisionsOffered.add(runId);
    try {
      const result = await api("/proposals", "POST", {
        skill_id: skillId, run_id: runId, dispatch_ids: refs,
      });
      if (!result.proposal || !article.isConnected || currentOwner() !== owner) return false;
      reviewCard(article, result.proposal, runId, owner, {
        titleKey: "skill-revision-offer-title",
        helpKey: "skill-revision-offer-note",
      });
      return true;
    } catch (_) {
      // Without signed use and terminal evidence there is no suggestion.
      return false;
    }
  }

  function reviewProposal(host, proposal, options = {}) {
    resetOwner();
    const owner = ownerIdentity;
    if (!owner || !host?.isConnected) return;
    reviewCard(host, proposal, "", owner, {
      host, titleKey: options.titleKey || "skill-version-review-title",
      helpKey: options.helpKey || "skill-version-review-note",
    });
  }

  function libraryVisible() {
    return Boolean(libraryPanel && !libraryPanel.hidden
      && document.querySelector(".app-shell")?.dataset.state === "library");
  }
  function libraryMessage(key) {
    message(libraryStatus, key, key === "skill-library-error");
  }
  function libraryMessageWithUndo(key, skillId) {
    libraryMessage(key);
    if (!libraryStatus) return;
    libraryStatus.appendChild(button("skill-library-undo", false, () => {
      void restoreSkill(skillId, true);
    }, "account-skill-library-action"));
  }
  async function restoreSkill(skillId, undo) {
    if (!SKILL.test(skillId || "") || currentOwner() !== ownerIdentity) return;
    try {
      const result = await api("/" + encodeURIComponent(skillId) + "/restore", "POST");
      if (result.restored !== true) throw new Error("skill_restore_failed");
      if (currentOwner() !== ownerIdentity) return;
      window.dispatchEvent(new CustomEvent("padiem:account-skill-changed"));
      await loadLibrary();
      libraryMessage("skill-library-restored");
    } catch (_) {
      libraryMessage(undo ? "skill-library-restore-error" : "skill-library-restore-error");
    }
  }
  async function permanentSkill(row) {
    if (!window.PadiemConfirmDialog?.confirm || !SKILL.test(row?.skill_id || "")) return;
    const accepted = await window.PadiemConfirmDialog.confirm({
      title: text("skill-library-permanent-title"),
      message: text("skill-library-permanent-note", { name: row.name || "" }),
      cancelLabel: text("skill-library-cancel"),
      confirmLabel: text("skill-library-permanent-confirm"),
    });
    if (!accepted || !libraryVisible() || currentOwner() !== ownerIdentity) return;
    try {
      const result = await api("/" + encodeURIComponent(row.skill_id) + "/permanent",
        "DELETE", { name: row.name || "" });
      if (result.purged !== true) throw new Error("skill_purge_failed");
      rows = rows.filter(item => item.skill_id !== row.skill_id);
      drawLibrary();
      libraryMessage("skill-library-permanent-done");
    } catch (_) {
      libraryMessage("skill-library-permanent-error");
    }
  }
  function drawTrash() {
    libraryMessage(rows.length ? "skill-library-trash-help" : "skill-library-trash-empty");
    rows.forEach(row => {
      if (!SKILL.test(row.skill_id || "")) return;
      const card = element("article", "account-skill-library-item");
      const title = element("h3");
      title.textContent = row.name || "";
      const description = element("p");
      description.textContent = row.description || "";
      const actions = element("div", "account-skill-actions");
      actions.append(
        button("skill-library-restore", false, () => { void restoreSkill(row.skill_id, false); },
          "account-skill-library-action"),
        button("skill-library-permanent", false, () => { void permanentSkill(row); },
          "account-skill-library-action"),
      );
      card.append(title, description, actions);
      list.appendChild(card);
    });
    if (nextCursor) {
      list.appendChild(button("skill-library-more", false, () => {
        void loadLibrary(true);
      }, "account-skill-library-action"));
    }
  }
  function drawLibrary() {
    if (!list) return;
    list.replaceChildren();
    if (!ownerIdentity) {
      libraryMessage("skill-library-signin");
      return;
    }
    if (trashMode) {
      drawTrash();
      return;
    }
    libraryMessage(rows.length ? "skill-library-help" : "skill-library-empty");
    rows.forEach(row => {
      if (!SKILL.test(row.skill_id || "")) return;
      const card = element("article", "account-skill-library-item");
      card.appendChild(element("h3"));
      card.querySelector("h3").textContent = row.name || "";
      const description = element("p");
      description.textContent = row.description || "";
      card.appendChild(description);
      const actions = element("div", "account-skill-actions");
      const detailHost = element("div", "account-skill-detail");
      detailHost.hidden = true;
      const detailBtn = button("skill-library-view", false, async () => {
        try {
          const data = await api("/" + encodeURIComponent(row.skill_id));
          if (!libraryVisible() || currentOwner() !== ownerIdentity) return;
          detailHost.replaceChildren();
          const detail = data.skill;
          detailHost.appendChild(element("h3"));
          detailHost.querySelector("h3").textContent = detail.name || "";
          const body = element("p");
          body.textContent = detail.description || "";
          detailHost.appendChild(body);
          const steps = element("ol", "account-skill-detail-steps");
          (Array.isArray(detail.steps) ? detail.steps : []).forEach(item => {
            const li = element("li");
            li.textContent = typeof item?.text === "string" ? item.text : "";
            steps.appendChild(li);
          });
          detailHost.appendChild(steps);
          detailHost.appendChild(button("skill-library-close", false, () => {
            detailHost.hidden = true;
          }, "account-skill-library-action"));
          detailHost.hidden = false;
          window.PadiemSkillVersions?.render?.(detailHost, row, data.skill);
        } catch (_) {
          libraryMessage("skill-library-error");
        }
      }, "account-skill-library-action");
      const deleteBtn = button("skill-library-delete", false, async () => {
        if (!window.PadiemConfirmDialog?.confirm) return;
        const accepted = await window.PadiemConfirmDialog.confirm({
          title: text("skill-library-delete-title"),
          message: text("skill-library-delete-note"),
          cancelLabel: text("skill-library-cancel"),
          confirmLabel: text("skill-library-delete"),
        });
        if (!accepted || !libraryVisible() || currentOwner() !== ownerIdentity) return;
        try {
          const result = await api("/" + encodeURIComponent(row.skill_id), "DELETE");
          if (result.deleted !== true) throw new Error("skill_delete_failed");
          window.dispatchEvent(new CustomEvent("padiem:account-skill-changed"));
          rows = rows.filter(item => item.skill_id !== row.skill_id);
          drawLibrary();
          libraryMessageWithUndo("skill-library-deleted", row.skill_id);
        } catch (_) {
          libraryMessage("skill-library-delete-error");
        }
      }, "account-skill-library-action");
      const enabled = row.enabled !== false;
      const toggleBtn = button(enabled ? "skill-library-disable" : "skill-library-enable", false, async () => {
        if (!libraryVisible() || currentOwner() !== ownerIdentity) return;
        toggleBtn.disabled = true;
        try {
          const response = await api("/" + encodeURIComponent(row.skill_id), "PATCH", {
            enabled: !enabled,
          });
          if (!response.skill || currentOwner() !== ownerIdentity || !libraryVisible()) return;
          row.enabled = response.skill.enabled === true;
          drawLibrary();
          libraryMessage(row.enabled ? "skill-library-enabled" : "skill-library-disabled");
        } catch (_) {
          libraryMessage("skill-library-error");
        } finally {
          toggleBtn.disabled = false;
        }
      }, "account-skill-library-action");
      actions.append(detailBtn, toggleBtn, deleteBtn);
      card.append(actions, detailHost);
      list.appendChild(card);
    });
    if (nextCursor) {
      list.appendChild(button("skill-library-more", false, () => {
        void loadLibrary(true);
      }, "account-skill-library-action"));
    }
  }

  async function loadLibrary(more = false, opened = false) {
    resetOwner();
    if (!libraryVisible() || !ownerIdentity) {
      if (!ownerIdentity) drawLibrary();
      return;
    }
    if (loading) {
      if (opened && !more) libraryOpenPending = true;
      return;
    }
    const generation = ++listGeneration;
    const owner = ownerIdentity;
    loading = true;
    libraryMessage("skill-library-loading");
    try {
      const params = [];
      if (trashMode) params.push("trashed=1");
      if (more && nextCursor) params.push("cursor=" + encodeURIComponent(nextCursor));
      const url = params.length ? "?" + params.join("&") : "";
      const data = await api(url);
      if (generation !== listGeneration || currentOwner() !== owner || !libraryVisible()) return;
      if (!Array.isArray(data.skills)) throw new Error("invalid_list");
      rows = more ? rows.concat(data.skills) : data.skills;
      nextCursor = typeof data.next_cursor === "string" ? data.next_cursor : null;
      drawLibrary();
    } catch (_) {
      if (generation === listGeneration) libraryMessage("skill-library-error");
    } finally {
      if (generation === listGeneration) {
        loading = false;
        if (libraryOpenPending) {
          libraryOpenPending = false;
          if (currentOwner() === owner && libraryVisible()) void loadLibrary();
        }
      }
    }
  }

  function reset() {
    ownerIdentity = "";
    observed.clear();
    offered.clear();
    revisionsOffered.clear();
    rows = [];
    nextCursor = null;
    trashMode = false;
    syncTrashToggle();
    listGeneration++;
    loading = false;
    libraryOpenPending = false;
    if (list) list.replaceChildren();
  }
  function toggleTrash() {
    resetOwner();
    if (!ownerIdentity) {
      drawLibrary();
      return;
    }
    trashMode = !trashMode;
    rows = [];
    nextCursor = null;
    syncTrashToggle();
    void loadLibrary();
  }
  if (trashToggle) {
    trashToggle.setAttribute("aria-pressed", "false");
    trashToggle.addEventListener("click", toggleTrash);
  }
  window.addEventListener("padiem:account-changed", reset);
  window.addEventListener("padiem:auth-state", resetOwner);
  window.addEventListener("padiem:skill-library-open", () => { void loadLibrary(); });
  window.addEventListener("padiem:skill-saved", () => {
    if (libraryVisible()) void loadLibrary();
  });
  window.addEventListener("padiem:localechange", () => {
    document.querySelectorAll("[data-skill-locale]").forEach(node => {
      node.textContent = text(node.dataset.skillLocale);
    });
  });
  resetOwner();
  document.querySelectorAll("[data-skill-locale]").forEach(node => {
    node.textContent = text(node.dataset.skillLocale);
  });
  window.PadiemAccountSkills = Object.freeze({
    observePcProgress,
    offerCompleted,
    offerRevision,
    reviewProposal,
    openLibrary: (more) => loadLibrary(more, true),
    reset,
  });
  if (typeof module !== "undefined" && module.exports) {
    module.exports = window.PadiemAccountSkills;
  }
})();
