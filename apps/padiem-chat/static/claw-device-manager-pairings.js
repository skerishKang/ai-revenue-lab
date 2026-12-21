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
      const drives = link.drivesStatus === "ready" && Array.isArray(link.drives)
        ? link.drives : [];
      devices.push({
        deviceId: id,
        deviceName: typeof link.label === "string" && link.label ? link.label : null,
        platform: phone ? "휴대폰" : "PC",
        state: state,
        connectionState: state,
        online: state === "ready" || state === "preparing",
        usable: state === "ready",
        revoked: false,
        expired: false,
        executable: false,
        selectable: false,
        fromPairings: true,
        drivesStatus: link.drivesStatus === "ready" ? "ready"
          : (link.drivesStatus === "unavailable" ? "unavailable" : "pending"),
        ...(link.drivesStatus === "ready" ? {
          drives: drives,
          drivesUpdatedAt: link.drivesUpdatedAt,
        } : {}),
      });
    }
    return {
      ok: true,
      available: true,
      ownerScoped: true,
      fromPairings: true,
      connectionState: snapshot.connection_state || snapshot.state
        || (api ? api.aggregate(snapshot.links) : "none"),
      devices: devices,
    };
  }

  window.PadiemClawDeviceManagerPairings = Object.freeze({ derive: derive });
})();
