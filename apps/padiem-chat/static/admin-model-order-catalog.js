/* #10261 모델 순서 화면의 모델 등록부 읽기 (합성 데이터 전용 변환). */
(() => {
  "use strict";

  function registryModels(data) {
    const providers = new Map();
    for (const row of (Array.isArray(data.providers) ? data.providers : [])) {
      if (row && typeof row.provider_id === "string") providers.set(row.provider_id, row);
    }
    const slots = new Map();
    for (const row of (Array.isArray(data.slot_usage) ? data.slot_usage : [])) {
      if (row && Number.isSafeInteger(row.slot_number)) slots.set(row.slot_number, row.configured === true);
    }
    const slotNumber = (name) => {
      const match = /^PADIEM_B14_CREDENTIAL_(0[1-9]|[1-9]\d*)$/.exec(typeof name === "string" ? name : "");
      return match ? Number(match[1]) : null;
    };
    const rows = Array.isArray(data.models) ? data.models : [];
    return rows.filter((row) => row && typeof row.id === "string").map((row) => {
      const provider = providers.get(row.provider_id);
      const providerEnabled = !provider || provider.enabled !== false;
      const enabled = row.enabled !== false && providerEnabled;
      let keyMissing = false;
      if (enabled && provider && provider.credential_source === "platform_secret") {
        const number = slotNumber(provider.credential_binding_name);
        if (number !== null && slots.has(number)) keyMissing = slots.get(number) !== true;
      }
      return {
        id: row.id,
        display: typeof row.display_name === "string" && row.display_name.trim() ? row.display_name : row.id,
        provider: typeof row.provider_name === "string" ? row.provider_name : "",
        capabilities: Array.isArray(row.capabilities) ? row.capabilities : [],
        enabled, keyMissing,
      };
    });
  }

  function moveItem(list, index, delta) {
    const next = index + delta;
    if (index < 0 || next < 0 || next >= list.length) return false;
    const [item] = list.splice(index, 1);
    list.splice(next, 0, item);
    return true;
  }

  function legacyFor(rows, grade) {
    const tier = grade.toUpperCase();
    const list = Array.isArray(rows) ? rows : [];
    return list.filter((row) =>
      row && row.tier === tier && ["chat", "claw", "b66"].includes(row.product));
  }

  window.PadiemModelOrderCatalog = Object.freeze({
    parseRegistry: registryModels, moveItem, legacyFor,
  });
})();
