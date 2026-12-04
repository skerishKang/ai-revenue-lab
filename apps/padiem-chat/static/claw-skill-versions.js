/* Immutable owner skill versions. Rollback is a reviewed NEW version. */
(() => {
  "use strict";
  const SKILL = /^skl_[0-9a-f]{32}$/;
  const BASE = "/api/claw/skills";
  const t = (key, vars) => window.__padiemLocale?.text?.(key, vars) || key;
  const owner = () => {
    const session = window.PadiemAuthSession?.get?.();
    return session?.authenticated === true && session.ownerKey || "";
  };
  function element(tag, cls, key) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (key) {
      node.dataset.skillLocale = key;
      node.textContent = t(key);
    }
    return node;
  }
  function button(key, action) {
    const node = element("button", "account-skill-library-action", key);
    node.type = "button";
    node.addEventListener("click", action);
    return node;
  }
  async function api(path, method = "GET", body) {
    const opts = {
      method, credentials: "same-origin", cache: "no-store",
      headers: { Accept: "application/json" },
    };
    if (body !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const response = await fetch(BASE + path, opts);
    const value = await response.json().catch(() => null);
    if (!response.ok || value?.ok !== true) throw new Error("skill_version_request_failed");
    return value;
  }
  function changesText(changes) {
    const known = {
      created: "skill-version-change-created",
      name: "skill-version-change-name",
      description: "skill-version-change-description",
      steps: "skill-version-change-steps",
      unchanged: "skill-version-change-unchanged",
    };
    return (Array.isArray(changes) ? changes : [])
      .map(item => known[item]).filter(Boolean).map(key => t(key)).join(" · ");
  }
  function formatDate(value) {
    const time = new Date(value);
    if (!Number.isFinite(time.getTime())) return "";
    return time.toLocaleDateString(document.documentElement?.lang || "ko-KR");
  }

  async function render(host, row, current) {
    const identity = owner();
    if (!identity || !host?.isConnected || !SKILL.test(row?.skill_id || "")) return;
    const sid = row.skill_id;
    const section = element("section", "account-skill-versions");
    section.appendChild(element("h4", "", "skill-version-heading"));
    const status = element("p", "account-skill-status");
    status.setAttribute("role", "status");
    const list = element("ol", "account-skill-version-list");
    const actions = element("div", "account-skill-actions");
    section.append(status, list, actions);
    host.appendChild(section);
    let loading = false;
    let nextCursor = null;

    const valid = () => host.isConnected && owner() === identity && !host.hidden;

    async function propose(data, titleKey, helpKey) {
      if (!valid()) return;
      try {
        const response = await api("/proposals", "POST", data);
        if (!valid()) return;
        if (typeof window.PadiemAccountSkills?.reviewProposal !== "function") return;
        window.PadiemAccountSkills.reviewProposal(host, response.proposal, { titleKey, helpKey });
      } catch (_) {
        status.textContent = t("skill-version-error");
      }
    }
    const edit = button("skill-version-edit", () => {
      void propose({ skill_id: sid }, "skill-version-review-title", "skill-version-review-note");
    });
    actions.appendChild(edit);

    async function load(more = false) {
      if (loading || !valid()) return;
      loading = true;
      status.textContent = t("skill-version-loading");
      try {
        const url = "/" + encodeURIComponent(sid) + "?view=versions"
          + (more && nextCursor ? "&cursor=" + encodeURIComponent(nextCursor) : "");
        const result = await api(url);
        if (!valid()) return;
        if (!Array.isArray(result.versions)) throw new Error("invalid_skill_versions");
        if (!more) list.replaceChildren();
        const currentVersion = result.current_version;
        for (const version of result.versions) {
          if (!Number.isSafeInteger(version.version) || version.version < 1) continue;
          const item = element("li", "account-skill-version-item");
          const label = element("span", "account-skill-version-title");
          label.textContent = t("skill-version-number", { version: version.version });
          if (version.version === currentVersion) {
            label.textContent += " · " + t("skill-version-current");
          }
          const date = element("span", "account-skill-version-date");
          date.textContent = formatDate(version.approved_at);
          const changed = element("span", "account-skill-version-changes");
          changed.textContent = changesText(version.changes);
          const info = element("div", "account-skill-version-meta");
          info.append(label, date, changed);
          item.append(info);
          if (version.version !== currentVersion) {
            item.appendChild(button("skill-version-restore", async () => {
              if (!valid() || !window.PadiemConfirmDialog?.confirm) return;
              const accepted = await window.PadiemConfirmDialog.confirm({
                title: t("skill-version-restore-title"),
                message: t("skill-version-restore-confirm", { version: version.version }),
                cancelLabel: t("skill-library-cancel"),
                confirmLabel: t("skill-version-restore"),
              });
              if (!accepted || !valid()) return;
              await propose(
                { skill_id: sid, restore_version: version.version },
                "skill-version-review-title", "skill-version-review-restore-note",
              );
            }));
          }
          list.appendChild(item);
        }
        nextCursor = typeof result.next_cursor === "string" ? result.next_cursor : null;
        const older = actions.querySelector?.("[data-skill-version-more]");
        older?.remove();
        if (nextCursor) {
          const moreButton = button("skill-library-more", () => { void load(true); });
          moreButton.dataset.skillVersionMore = "true";
          actions.appendChild(moreButton);
        }
        status.textContent = "";
      } catch (_) {
        if (valid()) status.textContent = t("skill-version-error");
      } finally {
        loading = false;
      }
    }
    void load();
  }

  window.PadiemSkillVersions = Object.freeze({ render });
})();
