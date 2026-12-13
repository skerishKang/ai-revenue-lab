/* #9346 2단계 — BYOK one-screen flow, moved out of product-capabilities.js
   so that file stays under its #7216 cap. product-capabilities.js loads this
   module right after itself and calls it through window.PadiemByokOneScreen;
   all shared section state is reached through window.PadiemByokOneScreenHost,
   which product-capabilities.js publishes. Behaviour is unchanged: paste the
   key, detect fills an unchosen provider, one verify call, choose the model
   here, then save. The raw key is never stored beyond the password input. */
(() => {
  const host = window.PadiemByokOneScreenHost;
  if (!host) return;
  const nativeFetch = host.nativeFetch;
  const customCopy = host.customCopy;
  const customProvider = host.customProvider;
  const customCredential = host.customCredential;
  const customModelId = host.customModelId;
  const setCustomMessage = host.setCustomMessage;
  const clearCustomState = host.clearCustomState;
  const focusCustomModel = host.focusCustomModel;
  const refreshCustomStatus = host.refreshCustomStatus;
  const refreshAuth = host.refreshAuth;
  const syncCustomSection = host.syncCustomSection;

  function messageOf(data) {
    return data && data.error && typeof data.error.message === "string"
      ? host.text(data.error.message, 200)
      : "";
  }

  function codeOf(data) {
    return data && data.error && typeof data.error.code === "string" ? data.error.code : "";
  }

  // #9346 2단계: verify/save failures in plain words, in the same message line.
  // Server messages are sanitized upstream (no key, no upstream body); known
  // codes map to the short categories first.
  function credentialFailureMessage(data, status, copy) {
    const code = codeOf(data);
    if (code === "custom_key_invalid") return copy.keyLength;
    if (code === "custom_key_verification_unsupported") return copy.verifyUnsupported;
    if (code === "custom_provider_auth_failed" || status === 403) return copy.verifyKeyWrong;
    if (code === "custom_provider_rate_limited" || code === "byok_probe_rate_limited"
      || status === 429) return copy.verifyRateLimited;
    if (code === "custom_provider_unavailable" || code === "custom_connection_test_failed"
      || code === "malformed_custom_provider_response" || code === "custom_provider_rejected") {
      return copy.verifyNetwork;
    }
    return messageOf(data) || copy.verifyNetwork;
  }

  // CTO correction (#9346 단계2): detect fills only the provider field. Its
  // list is a hint, never the verified candidate; verify still runs once.
  async function detectProviderFromKey(key) {
    const copy = customCopy();
    const ticket = ++host.sequence;
    try {
      const response = await nativeFetch("/api/byok/detect", {
        method: "POST",
        headers: { "Content-Type": "application/json", "Accept": "application/json" },
        cache: "no-store",
        credentials: "same-origin",
        body: JSON.stringify({ key }),
      });
      const data = await response.json().catch(() => null);
      if (ticket !== host.sequence) return false;
      const found = Boolean(response.ok && data && data.verified === true
        && typeof data.provider === "string" && data.provider
        && Array.isArray(data.models) && data.models.length
        && host.providers.some((row) => row.provider === data.provider));
      if (!found) {
        host.providerChosen = false;
        host.providerId = null;
        host.detection = null;
        host.verified = null;
        setCustomMessage(copy.detectFailed, "error");
        if (host.providerSelect) host.providerSelect.focus();
        return false;
      }
      host.detection = {
        provider: data.provider,
        models: data.models.filter((row) => typeof row === "string" && Boolean(row) && !row.includes(key)),
      };
      host.providerChosen = true;
      host.providerId = data.provider;
      host.verified = null;
      host.modelValue = "";
      if (host.modelInput) host.modelInput.value = "";
      setCustomMessage(copy.detectFound, "ok");
      host.openAdvanced();
      return true;
    } catch (_) {
      if (ticket !== host.sequence) return false;
      host.providerChosen = false;
      host.providerId = null;
      host.detection = null;
      host.verified = null;
      setCustomMessage(copy.detectFailed, "error");
      if (host.providerSelect) host.providerSelect.focus();
      return false;
    }
  }

  // #9346 2단계: one screen, in order — paste the key (detect fills the
  // provider when none was chosen), press 키 확인 once (the existing verify
  // call, no save), choose the model right here, then 저장. Changing the
  // provider, the key, or the endpoint clears the verified candidate, so
  // 저장 cannot reuse a stale check.
  async function verifyCustomKey() {
    if (host.mutation || !host.auth.authenticated || !host.keyInput) return;
    const copy = customCopy();
    let key = host.keyInput.value.trim();
    if (key.length < 16 || key.length > 512 || /[^\x21-\x7e]/.test(key)) { // tier-limit-keep: 1 보안 — 기존 API 키 길이·문자 형식 검사 유지
      setCustomMessage(copy.keyLength, "error");
      host.keyInput.focus();
      return;
    }
    if (!host.providerChosen) {
      const filled = await detectProviderFromKey(key);
      if (!filled) return;
      key = host.keyInput.value.trim();
    }
    const provider = host.providerChosen ? customProvider() : null;
    if (!provider) {
      setCustomMessage(copy.providerRequired, "error");
      if (host.providerSelect) host.providerSelect.focus();
      return;
    }
    const endpoint = host.endpointInput
      ? String(host.endpointInput.value || "").trim() : "";
    const payload = { provider: provider.provider, api_key: key };
    if (endpoint) payload.endpoint = endpoint;
    const ticket = ++host.sequence;
    host.mutation = "verify";
    setCustomMessage(copy.verifying, "info");
    syncCustomSection();
    try {
      const response = await nativeFetch("/api/chat/custom/credential/verify", {
        method: "POST",
        headers: { "Content-Type": "application/json", "Accept": "application/json" },
        cache: "no-store",
        credentials: "same-origin",
        body: JSON.stringify(payload),
      });
      const data = await response.json().catch(() => null);
      if (ticket !== host.sequence) return false;
      if (!response.ok || !data || data.ok !== true) {
        if (response.status === 401) {
          host.mutation = null;
          clearCustomState();
          setCustomMessage(copy.authExpired, "error");
          void refreshAuth({ force: true });
          return false;
        }
        host.verified = null;
        setCustomMessage(credentialFailureMessage(data, response.status, copy), "error");
        return false;
      }
      const listed = Array.isArray(data.models) ? data.models : [];
      const models = [...new Set(listed.filter((row) => typeof row === "string"
        && Boolean(row) && !row.includes(key)))];
      const fallback = Array.isArray(provider.models) ? provider.models.slice() : [];
      host.verified = { provider: provider.provider, models: models.length ? models : fallback };
      host.mutation = null;
      return true;
    } catch (_) {
      if (ticket === host.sequence) {
        host.verified = null;
        setCustomMessage(copy.verifyNetwork, "error");
      }
      return false;
    } finally {
      if (ticket === host.sequence) { host.mutation = null; syncCustomSection(); }
    }
  }

  async function saveCustomKey(key) {
    if (host.mutation) return;
    const copy = customCopy();
    const provider = host.providerChosen ? customProvider() : null;
    if (!provider) {
      setCustomMessage(copy.providerRequired, "error");
      if (host.providerSelect) host.providerSelect.focus();
      return;
    }
    if (!host.auth.authenticated) return;
    if (!host.verified || host.verified.provider !== provider.provider) {
      setCustomMessage(copy.verifyRequired, "error");
      if (host.verifyButton) host.verifyButton.focus();
      else if (host.keyInput) host.keyInput.focus();
      return;
    }
    if (key.length < 16 || key.length > 512 || /[^\x21-\x7e]/.test(key)) { // tier-limit-keep: 1 보안 — 기존 API 키 길이·문자 형식 검사 유지
      setCustomMessage(copy.keyLength, "error");
      if (host.keyInput) host.keyInput.focus();
      return;
    }
    const model = customModelId();
    if (!model) {
      setCustomMessage(copy.modelRequired, "error");
      focusCustomModel();
      return;
    }
    const endpoint = host.endpointInput
      ? String(host.endpointInput.value || "").trim() : "";
    const payload = { provider: provider.provider, api_key: key };
    if (endpoint) payload.endpoint = endpoint;
    host.mutation = "save";
    host.messageText = "";
    host.messageState = "info";
    syncCustomSection();
    try {
      const response = await nativeFetch("/api/chat/custom/credential", {
        method: "PUT",
        headers: { "Content-Type": "application/json", "Accept": "application/json" },
        cache: "no-store",
        credentials: "same-origin",
        body: JSON.stringify(payload),
      });
      const data = await response.json().catch(() => null);
      if (!response.ok || !data || data.ok !== true) {
        if (response.status === 401) {
          host.mutation = null;
          clearCustomState();
          setCustomMessage(copy.authExpired, "error");
          void refreshAuth({ force: true });
          return;
        }
        setCustomMessage(credentialFailureMessage(data, response.status, copy), "error");
        return;
      }
      // Never keep or re-render the raw key after the write succeeds.
      if (host.keyInput) host.keyInput.value = "";
      host.verified = null;
      host.selection = {
        provider: provider.provider,
        model,
        reasoning_effort: host.reasoningSelect && host.reasoningSelect.value !== "default"
          ? host.reasoningSelect.value : null,
      };
      host.mutation = null;
      await refreshCustomStatus();
      const stored = customCredential();
      if (host.endpointInput) {
        host.endpointInput.value = stored
          && stored.endpoint_is_default === false && stored.endpoint
          ? stored.endpoint : "";
      }
      host.detection = null;
      host.verified = null;
      // #5824: success is the one-line status plus 삭제 — no extra message.
    } catch (_) {
      setCustomMessage(copy.saveFailed, "error");
    } finally {
      host.mutation = null;
      syncCustomSection();
    }
  }

  async function registerFromKey() {
    if (host.mutation || !host.auth.authenticated || !host.keyInput) return;
    if (!host.providerChosen) {
      setCustomMessage(customCopy().providerRequired, "error");
      host.openAdvanced();
      if (host.providerSelect) host.providerSelect.focus();
      return;
    }
    if (!customModelId()) {
      setCustomMessage(customCopy().modelRequired, "error");
      host.openAdvanced();
      focusCustomModel();
      return;
    }
    const key = host.keyInput.value.trim();
    if (await verifyCustomKey()) await saveCustomKey(key);
  }

  window.PadiemByokOneScreen = Object.freeze({
    detect: detectProviderFromKey,
    verify: verifyCustomKey,
    save: saveCustomKey,
    register: registerFromKey,
  });
})();
