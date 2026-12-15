// R5 A2 follow-up: approved-memory card/detail rendering, split out of
// chat-memory-module.js (#9911) so each file stays within its line budget.
// Pure rendering (no fetch, no in-flight flag): memory actions are reached
// through the shared app context at click time.
(() => {
  "use strict";
  window.PadiemChatMemoryRenderModule = {
    create(deps) {
      const clawApprovedList = document.getElementById("clawApprovedList");

      function renderApprovedMemoryCard(memory) {
        const card = document.createElement("div");
        card.className = "claw-approved-card";
        card.dataset.memoryId = memory.memory_id || "";

        const head = document.createElement("div");
        head.className = "claw-approved-card-head";
        const title = document.createElement("strong");
        title.className = "claw-approved-card-title";
        title.textContent = memory.name || "";
        const badge = document.createElement("span");
        badge.className = "claw-approved-card-badge";
        badge.textContent = memory.status === "approved" ? deps.clawT("claw-memory-status-approved") : deps.uiT("status-unknown");
        head.append(title, badge);

        const meta = document.createElement("div");
        meta.className = "claw-approved-card-meta";
        const memoryTypeKey = `claw-memory-type-${memory.memory_type || ""}`;
        const memoryType = memory.memory_type ? deps.uiT(memoryTypeKey) : "";  // uiT answers with the key itself when the locale has no label (#9658)
        const memoryTypeLabel = memoryType === memoryTypeKey ? memory.memory_type : memoryType;
        meta.textContent = `${memoryTypeLabel} · ${memory.created_at || ""}`;

        const note = document.createElement("p");
        note.className = "claw-approved-card-note";
        note.textContent = memory.note || "";

        const actions = document.createElement("div");
        actions.className = "claw-approved-card-actions";
        const detailBtn = document.createElement("button");
        detailBtn.type = "button";
        detailBtn.className = "claw-approved-action";
        detailBtn.textContent = deps.clawT("claw-memory-detail");
        detailBtn.addEventListener("click", () => {
          const id = card.dataset.memoryId;
          if (id) deps.loadApprovedMemoryDetail(id);
        });
        actions.append(
          detailBtn,
          actionButton("claw-memory-edit", "claw-approved-action", () => deps.loadApprovedMemoryDetail(card.dataset.memoryId, { editing: true })),
          actionButton("claw-memory-delete", "claw-approved-action claw-approved-delete", () => deps.deleteApprovedMemory(card.dataset.memoryId)),
        );
        card.append(head, meta, note, actions);
        return card;
      }

      function actionButton(labelKey, className, onClick) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = className;
        button.textContent = deps.clawT(labelKey);
        button.addEventListener("click", onClick);
        return button;
      }

      function renderApprovedMemoryDetail(memory, options = {}) {
        const existing = clawApprovedList?.querySelector(".claw-approved-detail");
        if (existing) existing.remove();
        const detail = document.createElement("div");
        detail.className = "claw-approved-detail";
        if (options.notice) {
          const notice = document.createElement("p");
          notice.className = "claw-approved-detail-notice";
          notice.setAttribute("role", "status");
          notice.textContent = options.notice;
          detail.appendChild(notice);
        }
        if (options.editing === true) {
          detail.appendChild(buildApprovedMemoryEditForm(memory));
        } else {
          const rows = [
            { label: deps.clawT("claw-memory-type"), value: memory.memory_type || "" },
            { label: deps.clawT("claw-memory-name"), value: memory.name || "" },
            { label: deps.clawT("claw-memory-note"), value: memory.note || "" },
            { label: deps.clawT("claw-memory-channel"), value: memory.source_channel || "" },
            { label: deps.clawT("claw-memory-status"), value: memory.status === "approved" ? deps.clawT("claw-memory-status-approved") : deps.uiT("status-unknown") },
            { label: deps.clawT("claw-memory-created"), value: memory.created_at || "" },
            { label: deps.clawT("claw-memory-updated"), value: memory.updated_at || "" },
          ];
          rows.forEach((row) => {
            const rowEl = document.createElement("div");
            rowEl.className = "claw-approved-detail-row";
            const label = document.createElement("span");
            label.className = "claw-approved-detail-label";
            label.textContent = row.label;
            const value = document.createElement("span");
            value.className = "claw-approved-detail-value";
            value.textContent = row.value;
            rowEl.append(label, value);
            detail.appendChild(rowEl);
          });
        }
        const actions = document.createElement("div");
        actions.className = "claw-approved-card-actions";
        if (options.editing === true) {
          actions.appendChild(actionButton("claw-memory-cancel", "claw-approved-action", () => renderApprovedMemoryDetail(memory)));
        } else {
          actions.append(
            actionButton("claw-memory-edit", "claw-approved-action", () => renderApprovedMemoryDetail(memory, { editing: true })),
            actionButton("claw-memory-delete", "claw-approved-action claw-approved-delete", () => deps.deleteApprovedMemory(memory.memory_id)),
          );
        }
        actions.appendChild(actionButton("claw-memory-close", "claw-approved-action", () => {
          detail.remove();
          deps.loadApprovedMemoryList();
        }));
        detail.appendChild(actions);
        clawApprovedList?.appendChild(detail);
      }

      // #8981: the owner edits name and note only; nothing else is sent.
      function buildApprovedMemoryEditForm(memory) {
        const field = (labelKey, input) => {
          const label = document.createElement("label");
          label.className = "claw-approved-edit-label";
          label.textContent = deps.clawT(labelKey);
          label.appendChild(input);
          return label;
        };
        const nameInput = document.createElement("input");
        nameInput.type = "text";
        nameInput.className = "claw-approved-edit-name";
        nameInput.maxLength = 120; // tier-limit-keep: 3 the same bound the server stores for a name
        nameInput.value = memory.name || "";
        const noteInput = document.createElement("textarea");
        noteInput.className = "claw-approved-edit-note";
        noteInput.maxLength = 500; // tier-limit-keep: 3 the same bound the server stores for a note
        noteInput.value = memory.note || "";
        const form = document.createElement("div");
        form.className = "claw-approved-edit";
        form.append(
          field("claw-memory-name", nameInput),
          field("claw-memory-note", noteInput),
          actionButton("claw-memory-save", "claw-approved-action claw-approved-save", () => deps.saveApprovedMemoryEdit(memory.memory_id, nameInput.value, noteInput.value)),
        );
        return form;
      }

      return {
        renderApprovedMemoryCard,
        renderApprovedMemoryDetail,
        buildApprovedMemoryEditForm,
        actionButton,
      };
    },
  };
})();
