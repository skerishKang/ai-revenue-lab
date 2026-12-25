// Build the device-manager rows from the shared /api/pc/pairings snapshot.
// The pairing list is the default PC source; the broker directory stays only
// as the legacy fallback when the pairing endpoint is not present.
(() => {
  "use strict";

  function derive(snapshot) {
    if (!snapshot || snapshot.read !== "ok" || !Array.isArray(snapshot.links)) return null;
    const api = window.PadiemPcConnectionDisplay;
    const states = api ? api.STATES : [];
    const seen = new Set();
    const devices = [];
    const savedId = typeof snapshot.selectedDeviceId === "string" && snapshot.selectedDeviceId
      ? snapshot.selectedDeviceId : null;
    for (const link of snapshot.links) {
      if (!link || typeof link !== "object") continue;
      if (link.state === "revoked" || link.state === "replaced") continue;
      const id = typeof link.mesh_node_id === "string" && link.mesh_node_id
        ? link.mesh_node_id : link.link_id;
      if (typeof id !== "string" || !id || seen.has(id)) continue;
      seen.add(id);
      const state = states.includes(link.connection_state)
        ? link.connection_state : "none";
      const phone = link.device_kind === "phone";
      const selectable = !phone && link.state === "active" && link.paused !== true
        && !link.paused_at && !link.superseded_at;
      const drives = link.drivesStatus === "ready" && Array.isArray(link.drives)
        ? link.drives : [];
      devices.push({
        deviceId: id,
        deviceName: window.PadiemPcConnectionDisplay?.name?.(link)
          ?? (typeof link.label === "string" && link.label ? link.label : null),
        platform: phone ? "휴대폰" : "PC",
        state: state,
        connectionState: state,
        offlineReason: api?.offlineReason?.(link) || "",
        online: state === "ready" || state === "preparing",
        usable: state === "ready",
        revoked: false,
        expired: false,
        executable: false,
        selectable: selectable,
        selected: selectable && savedId === id,
        fromPairings: true,
        drivesStatus: link.drivesStatus === "ready" ? "ready"
          : (link.drivesStatus === "unavailable" ? "unavailable" : "pending"),
        ...(link.drivesStatus === "ready" ? {
          drives: drives,
          drivesUpdatedAt: link.drivesUpdatedAt,
        } : {}),
      });
    }
    const chosen = savedId
      ? devices.find((device) => device.deviceId === savedId && device.selectable) || null
      : null;
    return {
      ok: true,
      available: true,
      ownerScoped: true,
      fromPairings: true,
      selectedDeviceId: chosen ? chosen.deviceId : null,
      selectedDevice: chosen,
      canTarget: Boolean(chosen),
      connectionState: snapshot.connection_state || snapshot.state
        || (api ? api.aggregate(snapshot.links) : "none"),
      devices: devices,
    };
  }

  window.PadiemClawDeviceManagerPairings = Object.freeze({ derive: derive });
})();
