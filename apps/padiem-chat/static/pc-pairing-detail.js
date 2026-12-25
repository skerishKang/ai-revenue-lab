// A connector directory row's second line, kept out of the size-capped card.
// Only fields already in the account's pairing answer are shown: the executor's
// cached drive inventory and the last time Mesh actually saw the PC.
(() => {
  "use strict";

  const COPY = {
    ko: {
      drivesLine: "드라이브",
      drivesPending: "드라이브 확인 중",
      drivesUnavailable: "드라이브를 확인하지 못했습니다",
      drivesEmpty: "보고된 드라이브가 없습니다",
      lastUsed: "마지막 사용",
    },
    en: {
      drivesLine: "Drives",
      drivesPending: "Checking drives",
      drivesUnavailable: "Could not check drives",
      drivesEmpty: "No reported drives",
      lastUsed: "Last used",
    },
  };

  function locale() {
    return String(document.documentElement.lang || "ko").toLowerCase().startsWith("en")
      ? COPY.en : COPY.ko;
  }

  function timestamp(value) {
    const seen = new Date(value || "");
    if (Number.isNaN(seen.getTime())) return "";
    const pad = (n) => String(n).padStart(2, "0");
    return seen.getFullYear() + "-" + pad(seen.getMonth() + 1) + "-" + pad(seen.getDate())
      + " " + pad(seen.getHours()) + ":" + pad(seen.getMinutes());
  }

  function text(link) {
    const t = locale();
    const reason = window.PadiemPcConnectionDisplay?.offlineReason?.(link);
    const parts = reason ? [reason] : [];
    if (link.drivesStatus === "ready") {
      const drives = Array.isArray(link.drives) ? link.drives : [];
      if (!drives.length) {
        parts.push(t.drivesEmpty);
      } else {
        // The server owns inventory length; an honest extra drive is never
        // clipped here just to fit a second display quota.
        const names = drives.map((drive) => drive.path || drive.name).filter(Boolean);
        parts.push(t.drivesLine + " " + names.join(" · "));
      }
    } else if (link.drivesStatus === "unavailable") {
      parts.push(t.drivesUnavailable);
    } else {
      parts.push(t.drivesPending);
    }
    const seen = timestamp(link.last_seen_at);
    if (seen) parts.push(t.lastUsed + " " + seen);
    return parts.join(" · ");
  }

  window.PadiemPcPairingRowDetail = Object.freeze({ text, timestamp });
})();