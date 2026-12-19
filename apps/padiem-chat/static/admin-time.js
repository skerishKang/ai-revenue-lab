/* #9555 — 관리자 화면 공통 시각 포맷. 서버 시각(UTC "Z"·오프셋·표시 없는 값)을
   Asia/Seoul로 그린다. 표기 모양은 화면마다 종전 형식을 지킨다. */
(() => {
  "use strict";
  const SEOUL_PARTS = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Seoul", year: "numeric", month: "2-digit",
    day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  });

  function parseAdminTime(iso) {
    // Naive stamps ("2026-12-11 00:21:00") are read as UTC so the Seoul
    // conversion is exact regardless of the viewer's timezone. Explicit
    // offsets are honored.
    let text = String(iso).trim().replace(" ", "T");
    if (/[+-]\d{4}$/.test(text)) {
      text = text.slice(0, -2) + ":" + text.slice(-2);
    }
    if (!/(Z|[+-]\d{2}:\d{2})$/i.test(text)) {
      text += /T\d{2}:/.test(text) ? "Z" : "T00:00:00Z";
    }
    const parsed = new Date(text);
    return Number.isNaN(parsed.getTime()) ? null : parsed;
  }

  function seoulParts(parsed) {
    const out = {};
    for (const part of SEOUL_PARTS.formatToParts(parsed)) out[part.type] = part.value;
    return out;
  }

  function fmtDate(iso) {
    if (typeof iso !== "string" || iso.length < 10) return "";
    const parsed = parseAdminTime(iso);
    if (!parsed) return "";
    const out = seoulParts(parsed);
    const hasTime = /[T ]\d{2}:/.test(iso);
    return `${Number(out.year)}. ${Number(out.month)}. ${Number(out.day)}.` +
      (hasTime ? ` ${out.hour}:${out.minute}` : "");
  }

  function stamp(value) {
    if (typeof value !== "string" || !value) return "—";
    const parsed = parseAdminTime(value);
    if (!parsed) return "—";
    const out = seoulParts(parsed);
    return `${out.year}-${out.month}-${out.day} ${out.hour}:${out.minute}`;
  }

  window.PadiemAdminFmtDate = fmtDate;
  window.PadiemAdminTime = Object.freeze({ fmtDate, stamp });
})();
