// R5 A2 - approved-memory review & list/detail section moved out of the app.js
// closure under B1's four rules: (a) own DOM/state declarations live inside
// create() without touching deps, (b) top-level listener and window-contract
// wiring run from app.js at their original positions, (c) shared state/DOM is
// read through the shared app context, (d) module API registers on app.provide.
(() => {
  "use strict";
  window.PadiemChatMemoryModule = {
    create(deps) {
      // Approved-memory review UI (#2340)
      const clawApprovedMemory = document.getElementById("clawApprovedMemory");
      // #4488 Phase A: the approved-memory panel is progressive disclosure on the
      // Claw entry; its <details> wrapper is hidden whenever the panel is.
      const clawApprovedDisclosure = document.getElementById("clawApprovedDisclosure");
      const clawApprovedRefresh = document.getElementById("clawApprovedRefresh");
      const clawApprovedLoading = document.getElementById("clawApprovedLoading");
      const clawApprovedError = document.getElementById("clawApprovedError");
      const clawApprovedList = document.getElementById("clawApprovedList");
      const clawApprovedEmpty = document.getElementById("clawApprovedEmpty");
      const settingsDialog = document.getElementById("settingsDialog");
      const settingsButton = document.getElementById("settingsButton");
      // #261223: the saved-memory list lives inside the Settings dialog.
      // A page that has no Settings dialog is the standalone module harness,
      // where the panel itself is the screen; there the owner gate still loads it.
      const memoryScreenOpen = () => !settingsDialog
        || settingsDialog.open === true || settingsDialog.hasAttribute("open");

      let approvedMemoryInFlight = false;

      // #9911: card/detail rendering lives in chat-memory-render-module.js.
      const memoryRender = window.PadiemChatMemoryRenderModule.create(deps);

      function setApprovedMemoryStatus(message, state, code = "") {
        if (!clawApprovedError) return;
        if (!message) {
          clawApprovedError.hidden = true;
          clawApprovedError.textContent = "";
          clawApprovedError.removeAttribute("data-state");
          return;
        }
        clawApprovedError.hidden = false;
        clawApprovedError.textContent = message;
        const reference = deps.failureCodeNote(code, "");
        if (reference) clawApprovedError.appendChild(reference);
        if (state) clawApprovedError.dataset.state = state;
        else clawApprovedError.removeAttribute("data-state");
      }

      // Proposal review surface: rendered from preview memory_proposals. Approve is
      // impossible until the user explicitly approves; reject never persists.
      function renderMemoryProposalReview(proposals) {
        if (!deps.clawMemoryReview) return;
        deps.clawMemoryReview.replaceChildren();
        if (!Array.isArray(proposals) || proposals.length === 0) {
          deps.clawMemoryReview.hidden = true;
          return;
        }
        const heading = document.createElement("h3");
        heading.className = "claw-memory-review-title";
        heading.textContent = deps.clawT("claw-memory-review-title");
        deps.clawMemoryReview.appendChild(heading);
        proposals.forEach((proposal) => {
          if (!proposal || typeof proposal !== "object") return;
          const safe = {
            type: typeof proposal.type === "string" ? proposal.type : "",
            name: typeof proposal.name === "string" ? proposal.name : "",
            note: typeof proposal.note === "string" ? proposal.note : "",
            source_channel: typeof proposal.source_channel === "string" ? proposal.source_channel : "",
          };
          const card = document.createElement("div");
          card.className = "claw-memory-proposal";
          const title = document.createElement("strong");
          title.className = "claw-memory-proposal-name";
          title.textContent = safe.name;
          const meta = document.createElement("span");
          meta.className = "claw-memory-proposal-type";
          meta.textContent = safe.type;
          const note = document.createElement("p");
          note.className = "claw-memory-proposal-note";
          note.textContent = safe.note;
          const actions = document.createElement("div");
          actions.className = "claw-memory-proposal-actions";
          const approveBtn = document.createElement("button");
          approveBtn.type = "button";
          approveBtn.className = "claw-memory-approve";
          approveBtn.textContent = deps.clawT("claw-memory-approve");
          approveBtn.addEventListener("click", () => approveProposal(safe));
          const rejectBtn = document.createElement("button");
          rejectBtn.type = "button";
          rejectBtn.className = "claw-memory-reject";
          rejectBtn.textContent = deps.clawT("claw-memory-reject");
          rejectBtn.addEventListener("click", () => rejectProposal(safe));
          actions.append(approveBtn, rejectBtn);
          card.append(title, meta, note, actions);
          deps.clawMemoryReview.appendChild(card);
        });
        deps.clawMemoryReview.hidden = false;
      }

      function proposalBody(proposal) {
        return { type: proposal.type, name: proposal.name, note: proposal.note || null, source_channel: proposal.source_channel || null };
      }

      async function approveProposal(proposal) {
        if (approvedMemoryInFlight) return;
        approvedMemoryInFlight = true;
        setApprovedMemoryStatus("", "");
        try {
          const response = await fetch("/api/claw/memory/approve", {
            method: "POST",
            headers: { "Content-Type": "application/json", "Accept": "application/json" },
            cache: "no-store",
            body: JSON.stringify({ approved: true, proposal: proposalBody(proposal) }),
          });
          const data = await response.json().catch(() => null);
          if (!response.ok || !data || data.ok !== true || !data.memory) {
            throw deps.mappedUiError(deps.approvedMemoryErrorMessage(data, response), data);
          }
          await fetchApprovedMemoryList();
        } catch (error) {
          setApprovedMemoryStatus(deps.safeLocalUiMessage(error, deps.clawT("claw-memory-error-generic")), "error", error?.code);
        } finally {
          approvedMemoryInFlight = false;
        }
      }

      async function rejectProposal(proposal) {
        if (approvedMemoryInFlight) return;
        approvedMemoryInFlight = true;
        setApprovedMemoryStatus("", "");
        try {
          const response = await fetch("/api/claw/memory/reject", {
            method: "POST",
            headers: { "Content-Type": "application/json", "Accept": "application/json" },
            cache: "no-store",
            body: JSON.stringify({ proposal: proposalBody(proposal) }),
          });
          const data = await response.json().catch(() => null);
          if (!response.ok || !data || data.ok !== true || data.persisted !== false) {
            throw deps.mappedUiError(deps.approvedMemoryErrorMessage(data, response), data);
          }
          await fetchApprovedMemoryList();
        } catch (error) {
          setApprovedMemoryStatus(deps.safeLocalUiMessage(error, deps.clawT("claw-memory-error-generic")), "error", error?.code);
        } finally {
          approvedMemoryInFlight = false;
        }
      }

      async function saveApprovedMemoryEdit(memoryId, name, note) {
        if (!memoryId || approvedMemoryInFlight) return;
        const cleanName = String(name || "").trim();
        if (!cleanName) {
          setApprovedMemoryStatus(deps.clawT("claw-memory-error-invalid-edit"), "error");
          return;
        }
        approvedMemoryInFlight = true;
        setApprovedMemoryStatus("", "");
        try {
          const response = await fetch(`/api/claw/memory/${encodeURIComponent(memoryId)}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json", "Accept": "application/json" },
            cache: "no-store",
            body: JSON.stringify({ name: cleanName, note: String(note || "") }),
          });
          const data = await response.json().catch(() => null);
          if (!response.ok || !data || data.ok !== true || !data.memory) {
            throw deps.mappedUiError(deps.approvedMemoryErrorMessage(data, response), data);
          }
          memoryRender.renderApprovedMemoryDetail(data.memory, { notice: deps.clawT("claw-memory-saved") });
        } catch (error) {
          setApprovedMemoryStatus(deps.safeLocalUiMessage(error, deps.clawT("claw-memory-error-generic")), "error", error?.code);
        } finally {
          approvedMemoryInFlight = false;
        }
      }

      // #8981: deleting asks once; a declined question sends nothing.
      async function deleteApprovedMemory(memoryId) {
        if (!memoryId || approvedMemoryInFlight) return;
        approvedMemoryInFlight = true;
        try {
          const confirmed = await window.PadiemConfirmDialog.confirm({
            title: deps.clawT("claw-memory-delete-title"),
            message: deps.clawT("claw-memory-delete-message"),
            cancelLabel: deps.clawT("claw-memory-cancel"),
            confirmLabel: deps.clawT("claw-memory-delete"),
          });
          if (!confirmed) return;
          setApprovedMemoryStatus("", "");
          const response = await fetch(`/api/claw/memory/${encodeURIComponent(memoryId)}`, {
            method: "DELETE",
            headers: { "Accept": "application/json" },
            cache: "no-store",
          });
          const data = await response.json().catch(() => null);
          if (!response.ok || !data || data.ok !== true || data.deleted !== true) {
            throw deps.mappedUiError(deps.approvedMemoryErrorMessage(data, response), data);
          }
          await fetchApprovedMemoryList();
          if (data.trashed === true && clawApprovedError) {
            // #9911: offer undo right after a trash move.
            setApprovedMemoryStatus(deps.clawT("claw-memory-trashed"), "info");
            const undo = document.createElement("button");
            undo.type = "button";
            undo.textContent = deps.clawT("claw-memory-undo");
            undo.addEventListener("click", async () => {
              if (approvedMemoryInFlight) return;
              approvedMemoryInFlight = true;
              try {
                const restored = await fetch(`/api/claw/memory/${encodeURIComponent(memoryId)}/restore`, {
                  method: "POST",
                  headers: { "Accept": "application/json" },
                  cache: "no-store",
                });
                const restoredData = await restored.json().catch(() => null);
                if (!restored.ok || !restoredData || restoredData.ok !== true) {
                  throw deps.mappedUiError(deps.approvedMemoryErrorMessage(restoredData, restored), restoredData);
                }
                setApprovedMemoryStatus("", "");
                await fetchApprovedMemoryList();
              } catch (error) {
                setApprovedMemoryStatus(deps.safeLocalUiMessage(error, deps.clawT("claw-memory-error-generic")), "error", error?.code);
              } finally {
                approvedMemoryInFlight = false;
              }
            });
            clawApprovedError.appendChild(undo);
          }
        } catch (error) {
          setApprovedMemoryStatus(deps.safeLocalUiMessage(error, deps.clawT("claw-memory-error-generic")), "error", error?.code);
        } finally {
          approvedMemoryInFlight = false;
        }
      }

      // Unguarded fetch: callers hold the single-flight flag while awaiting this.
      async function fetchApprovedMemoryList() {
        if (!clawApprovedMemory) return;
        setApprovedMemoryStatus("", "");
        if (clawApprovedLoading) clawApprovedLoading.hidden = false;
        if (clawApprovedList) clawApprovedList.hidden = true;
        if (clawApprovedEmpty) clawApprovedEmpty.hidden = true;
        if (clawApprovedList) clawApprovedList.replaceChildren();
        try {
          const response = await fetch("/api/claw/memory", { headers: { "Accept": "application/json" }, cache: "no-store" });
          const data = await response.json().catch(() => null);
          if (!response.ok || !data || !Array.isArray(data.memories)) {
            throw deps.mappedUiError(deps.approvedMemoryErrorMessage(data, response), data);
          }
          if (clawApprovedLoading) clawApprovedLoading.hidden = true;
          if (clawApprovedList) clawApprovedList.hidden = false;
          if (data.memories.length === 0) {
            if (clawApprovedEmpty) clawApprovedEmpty.hidden = false;
            return;
          }
          data.memories.forEach((memory) => {
            if (!memory || typeof memory.memory_id !== "string") return;
            clawApprovedList?.appendChild(memoryRender.renderApprovedMemoryCard(memory));
          });
          // #5882: when the server returns a next cursor, append "load more" and keep the cursor on the button.
          if (clawApprovedList && typeof data.next_cursor === "string" && data.next_cursor) {
            const more = document.createElement("button");
            more.type = "button";
            more.className = "recent-item memory-more";
            more.id = "clawApprovedMore";
            more.dataset.cursor = data.next_cursor;
            more.textContent = deps.uiT("projects-more");
            more.addEventListener("click", () => { void loadMoreApprovedMemories(more.dataset.cursor); });
            clawApprovedList.appendChild(more);
          }
        } catch (error) {
          if (clawApprovedLoading) clawApprovedLoading.hidden = true;
          setApprovedMemoryStatus(deps.safeLocalUiMessage(error, deps.clawT("claw-memory-error-generic")), "error", error?.code);
        }
      }

      async function loadApprovedMemoryList() {
        if (approvedMemoryInFlight) return;
        approvedMemoryInFlight = true;
        try {
          await fetchApprovedMemoryList();
        } finally {
          approvedMemoryInFlight = false;
        }
      }

      async function loadMoreApprovedMemories(cursor) {
        if (!cursor || approvedMemoryInFlight || !clawApprovedList) return;
        approvedMemoryInFlight = true;
        const more = document.getElementById("clawApprovedMore");
        if (more) more.disabled = true;
        try {
          const response = await fetch(
            `/api/claw/memory?cursor=${encodeURIComponent(cursor)}`,
            { headers: { "Accept": "application/json" }, cache: "no-store" },
          );
          const data = await response.json().catch(() => null);
          if (response.status === 400) {
            // Expired or forged cursor: stop, remove the button and show a notice.
            if (more) more.remove();
            setApprovedMemoryStatus(deps.uiT("projects-more-stale"), "error");
            return;
          }
          if (!response.ok || !data || !Array.isArray(data.memories)) return;
          data.memories.forEach((memory) => {
            if (!memory || typeof memory.memory_id !== "string") return;
            clawApprovedList.appendChild(memoryRender.renderApprovedMemoryCard(memory));
          });
          const next = typeof data.next_cursor === "string" ? data.next_cursor : "";
          if (more && next) {
            more.dataset.cursor = next;
            more.disabled = false;
          } else if (more) {
            more.remove();
          }
        } finally {
          approvedMemoryInFlight = false;
        }
      }

      async function loadApprovedMemoryDetail(memoryId, options = {}) {
        if (!clawApprovedMemory || approvedMemoryInFlight) return;
        approvedMemoryInFlight = true;
        setApprovedMemoryStatus("", "");
        if (clawApprovedLoading) clawApprovedLoading.hidden = false;
        if (clawApprovedList) clawApprovedList.hidden = true;
        if (clawApprovedEmpty) clawApprovedEmpty.hidden = true;
        try {
          const response = await fetch(`/api/claw/memory/${encodeURIComponent(memoryId)}`, { headers: { "Accept": "application/json" }, cache: "no-store" });
          const data = await response.json().catch(() => null);
          if (!response.ok || !data || !data.memory) {
            throw deps.mappedUiError(deps.approvedMemoryErrorMessage(data, response), data);
          }
          if (clawApprovedLoading) clawApprovedLoading.hidden = true;
          if (clawApprovedList) clawApprovedList.hidden = false;
          memoryRender.renderApprovedMemoryDetail(data.memory);
          if (options.editing === true) memoryRender.renderApprovedMemoryDetail(data.memory, { editing: true });
          // #4488 Phase A follow-up: a detail opened from inside the panel must be
          // visible (run-history focus parity — open the disclosure first).
          if (clawApprovedDisclosure) clawApprovedDisclosure.open = true;
        } catch (error) {
          if (clawApprovedLoading) clawApprovedLoading.hidden = true;
          setApprovedMemoryStatus(deps.safeLocalUiMessage(error, deps.clawT("claw-memory-error-generic")), "error", error?.code);
        } finally {
          approvedMemoryInFlight = false;
        }
      }

      function syncApprovedMemoryVisibility() {
        if (!clawApprovedMemory) return;
        // #9658: saved memory lives in Settings now (owner-authenticated
        // surface only); the settings dialog itself gates when it is seen.
        const show = deps.authState.authenticated === true;
        clawApprovedMemory.hidden = !show;
        // #9601: hide the settings wrapper with the panel, so a guest sees
        // no empty padded band between the memory and BYOK sections.
        const wrapper = clawApprovedMemory.closest?.(".settings-section");
        if (wrapper) wrapper.hidden = !show;
        if (clawApprovedDisclosure) clawApprovedDisclosure.hidden = !show;
        if (show && memoryScreenOpen()) loadApprovedMemoryList();
      }

      let openedMemoryLoad = false;
      function loadOpenedMemoryScreen() {
        if (deps.authState.authenticated !== true) return;
        if (!memoryScreenOpen()) { openedMemoryLoad = false; return; }
        if (openedMemoryLoad) return;
        openedMemoryLoad = true;
        syncApprovedMemoryVisibility();
        if (!openedMemoryLoad) loadApprovedMemoryList();
      }

      // R5 A2 (rule (b)): registered from app.js at the original listener block.
      function wireMemoryListeners() {
        if (clawApprovedRefresh) {
          clawApprovedRefresh.addEventListener("click", () => loadApprovedMemoryList());
        }
        // #261223: read the saved-memory list when its screen is opened,
        // never on the first screen behind the closed Settings dialog.
        if (settingsButton) settingsButton.addEventListener("click", loadOpenedMemoryScreen);
        if (settingsDialog) {
          settingsDialog.addEventListener("toggle", () => {
            if (settingsDialog.open) loadOpenedMemoryScreen();
            else openedMemoryLoad = false;
          });
        }
      }

      // R5 A2 (rule (b)): exposes the window contract at the original app.js line.
      function wireMemoryReviewContract() {
        window.PadiemChatMemoryReview = Object.freeze({
          render: renderMemoryProposalReview,
          sync: () => {
            syncApprovedMemoryVisibility();
            deps.syncClawRunHistoryVisibility();
          },
        });
      }

      return {
        setApprovedMemoryStatus,
        renderMemoryProposalReview,
        proposalBody,
        approveProposal,
        rejectProposal,
        renderApprovedMemoryCard: memoryRender.renderApprovedMemoryCard,
        renderApprovedMemoryDetail: memoryRender.renderApprovedMemoryDetail,
        fetchApprovedMemoryList,
        loadApprovedMemoryList,
        loadMoreApprovedMemories,
        loadApprovedMemoryDetail,
        saveApprovedMemoryEdit,
        deleteApprovedMemory,
        syncApprovedMemoryVisibility,
        wireMemoryListeners,
        wireMemoryReviewContract,
      };
    },
  };
})();