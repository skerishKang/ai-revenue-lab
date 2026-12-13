/* #9864 PR1 — chat composer key confirmation card.
   A pasted provider key never enters the chat request: the composer submit
   is intercepted here, the masked card is shown in the conversation, and the
   raw key stays only in this card's closure until 등록 (one server-side
   verify+save through the existing /api/byok/register lane) or 취소 (drops
   the key, sends nothing, saves nothing). Server intake masks again as a
   second line for clients that skip this module. PR1 is member self scope
   only; shared/tier options are the PR2 admin lane. */
(() => {
  "use strict";
  const COPY = {
    ko: {
      title: "키 등록 확인",
      masked: "가린 키",
      provider: "공급처 후보",
      providerUnknown: "확인되지 않음 (등록할 때 확인합니다)",
      scope: "쓰는 범위: 나만(BYOK)",
      rank: "순위 위치: 공용·등급 순위에는 들어가지 않습니다.",
      undo: "되돌리는 방법: 설정에서 이 키를 삭제하면 됩니다.",
      register: "등록",
      cancel: "취소",
      verifying: "키를 확인하고 있습니다…",
      registered: "등록됐습니다. 이 키는 나만(BYOK)으로 저장됐습니다.",
      failed: "등록하지 못했습니다. 키를 확인하거나 고급 입력을 이용해 주세요.",
      cancelled: "취소했습니다. 저장된 것은 없습니다.",
    },
    en: {
      title: "Confirm key registration",
      masked: "Masked key",
      provider: "Provider candidate",
      providerUnknown: "Unknown (checked at registration)",
      scope: "Scope: me only (BYOK)",
      rank: "Ranking: not added to any shared or tier ranking.",
      undo: "Undo: delete this key in Settings.",
      register: "Register",
      cancel: "Cancel",
      verifying: "Checking the key…",
      registered: "Registered as my own key (BYOK).",
      failed: "Not registered. Check the key or use advanced entry.",
      cancelled: "Cancelled. Nothing was saved.",
    },
  };
  // Same prefix hints the server detector uses (byok_client._BYOK_PREFIXES);
  // a prefix is only a hint — registration still verifies server-side.
  const PREFIX_PROVIDERS = [
    ["sk-ant-", "anthropic"], ["AIza", "gemini"], ["sk-or-", "openrouter"],
    ["sk-proj-", "openai"], ["sk-", "openai"], ["gsk_", "groq"],
    ["xai-", "xai"], ["pplx-", "perplexity"], ["hf_", "huggingface"],
  ];
  const TOKEN_RE = /[A-Za-z0-9][A-Za-z0-9._~+\-/=]+/g;

  function copy() {
    const lang = document.documentElement.lang || "ko";
    return COPY[lang] || COPY.ko;
  }
  function validKey(token) {
    return token.length >= 16 && token.length <= 512 && !/[^\x21-\x7e]/.test(token); // tier-limit-keep: 1 보안 — 기존 API 키 길이·문자 형식 검사 유지
  }
  function providerOf(token) {
    for (const [prefix, provider] of PREFIX_PROVIDERS) {
      if (token.startsWith(prefix)) return provider;
    }
    return null;
  }
  function maskedOf(key) {
    return key.slice(0, 4) + "…" + key.slice(-4); // tier-limit-keep: 1 보안 — 화면 가림 글자 수, 사용량 한도 아님
  }
  function candidateOf(text) {
    if (typeof text !== "string" || !text) return null;
    const bearer = text.match(/\bBearer\s+(\S+)/i);
    if (bearer) {
      const token = bearer[1].replace(/["',;]+$/, "");
      if (validKey(token)) return { key: token, provider: providerOf(token) };
    }
    const explicit = /등록해|register/i.test(text);
    for (const match of text.matchAll(TOKEN_RE)) {
      const token = match[0].replace(/\.+$/, "");
      if (!validKey(token)) continue;
      const provider = providerOf(token);
      if (provider || (explicit && /\d/.test(token))) return { key: token, provider };
    }
    return null;
  }
  function providerDisplay(providerId) {
    const host = window.PadiemByokOneScreenHost;
    const rows = host && Array.isArray(host.providers) ? host.providers : [];
    const row = rows.find((item) => item && item.provider === providerId);
    return row && row.display_name ? row.display_name : providerId;
  }

  function showCard(candidate) {
    const list = document.getElementById("messageList");
    const template = document.getElementById("assistantMessageTemplate");
    if (!list || !template || !template.content) return false;
    const t = copy();
    let rawKey = candidate.key;
    const masked = maskedOf(candidate.key);
    const fragment = template.content.cloneNode(true);
    const article = fragment.querySelector(".assistant-message");
    const content = article && article.querySelector(".assistant-content");
    if (!article || !content) return false;
    const productLabel = article.querySelector("[data-assistant-product]");
    if (productLabel) {
      const shell = document.querySelector(".app-shell");
      productLabel.textContent = shell && shell.dataset.state === "claw" ? "Padiem Claw" : "Padiem Chat";
    }
    const runtime = article.querySelector("[data-runtime-label]");
    if (runtime) runtime.textContent = t.title;
    content.replaceChildren();
    const lines = [
      t.title,
      t.masked + ": " + masked,
      (candidate.provider ? t.provider + ": " + providerDisplay(candidate.provider)
        : t.providerUnknown),
      t.scope,
      t.rank,
      t.undo,
    ];
    for (const line of lines) {
      const p = document.createElement("p");
      p.textContent = line;
      content.appendChild(p);
    }
    const status = document.createElement("p");
    status.className = "reference-note";
    status.hidden = true;
    content.appendChild(status);
    const actions = document.createElement("div");
    const registerBtn = document.createElement("button");
    registerBtn.type = "button";
    registerBtn.className = "retry-button";
    registerBtn.textContent = t.register;
    const cancelBtn = document.createElement("button");
    cancelBtn.type = "button";
    cancelBtn.className = "retry-button";
    cancelBtn.textContent = t.cancel;
    actions.append(registerBtn, cancelBtn);
    content.appendChild(actions);

    cancelBtn.addEventListener("click", () => {
      rawKey = null;
      const input = document.getElementById("messageInput");
      if (input) {
        input.value = "";
        input.dispatchEvent(new Event("input", { bubbles: true }));
      }
      registerBtn.disabled = true;
      cancelBtn.disabled = true;
      status.hidden = false;
      status.textContent = t.cancelled;
    });
    registerBtn.addEventListener("click", async () => {
      if (!rawKey) return;
      const key = rawKey;
      registerBtn.disabled = true;
      cancelBtn.disabled = true;
      status.hidden = false;
      status.textContent = t.verifying;
      try {
        const response = await fetch("/api/byok/register", {
          method: "POST",
          headers: { "Content-Type": "application/json", "Accept": "application/json" },
          cache: "no-store",
          credentials: "same-origin",
          body: JSON.stringify({ key, scope: "self" }),
        });
        const data = await response.json().catch(() => null);
        if (response.ok && data && data.ok === true) {
          rawKey = null;
          actions.remove();
          status.textContent = t.registered + " (" + masked + ")";
          return;
        }
        registerBtn.disabled = false;
        cancelBtn.disabled = false;
        status.textContent = (data && data.reason)
          || (data && data.error && data.error.message) || t.failed;
      } catch (_) {
        registerBtn.disabled = false;
        cancelBtn.disabled = false;
        status.textContent = t.failed;
      }
    });

    list.appendChild(fragment);
    list.hidden = false;
    const emptyState = document.getElementById("emptyState");
    if (emptyState) emptyState.hidden = true;
    if (article.scrollIntoView) article.scrollIntoView({ block: "nearest" });
    return true;
  }

  document.addEventListener("submit", (event) => {
    const form = event.target;
    if (!form || form.id !== "composerForm") return;
    const input = document.getElementById("messageInput");
    if (!input) return;
    const candidate = candidateOf(input.value);
    if (!candidate) return;
    event.preventDefault();
    event.stopPropagation();
    if (showCard(candidate)) {
      input.value = "";
      input.dispatchEvent(new Event("input", { bubbles: true }));
    }
  }, true);

  window.PadiemChatKeyCard = Object.freeze({ candidateOf, maskedOf });
})();
