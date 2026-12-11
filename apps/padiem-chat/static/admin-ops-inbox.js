/* 운영센터 받은함 — 거르기 드롭다운·페이지네이션·주소 해시(#9791).
   새 기능은 새 모듈에 둔다(#7216). 이 모듈은 admin-ops.js가 게이트가 열린
   뒤에 bind·wire할 때만 읽는다 — 게스트·일반 회원에게는 호출이 0건이다.
   상태(state)는 admin-ops.js와 같은 객체를 나눠 쓴다. */
(() => {
  "use strict";
  let $ = null;
  let node = null;
  let call = null;
  let setStatus = null;
  let siteName = null;
  let inboxSources = null;
  let paintAny = null;
  let FILTERS = null;
  let SOURCES = null;
  let state = null;

  const SITE_ENDPOINT = "/api/admin/site-feedback";
  const PAGE_SIZES = Object.freeze([10, 30, 50, 100]); // tier-limit-keep: 4 페이지당 개수 물리 보호 상한

  function paintInboxList() {
    const list = $("opsInboxList");
    list.replaceChildren();
    for (const item of state.inboxItems) list.append(paintAny(item));
    if (!state.inboxItems.length) {
      list.append(node("li", "아직 받은 의견이 없습니다.", "ops-row"));
    }
  }

  function inboxParams(kind) {
    const params = new URLSearchParams({ status: state.filter });
    if (kind === "site" && state.source !== "all") params.set("site", state.source);
    return params;
  }

  /* 출처가 하나면 그 페이지 구간만 서버에서 받는다. 전체(두 출처 합침)는
     합친 순서가 서버 구간과 어긋나지 않게 이 페이지 끝까지만 커서로 모아
     온 뒤 클라이언트에서 자른다(total은 서버 전체 건수). */
  async function fetchExactPage(kind) {
    const params = inboxParams(kind);
    params.set("limit", String(state.pageSize));
    params.set("offset", String((state.page - 1) * state.pageSize));
    const url = (kind === "site" ? SITE_ENDPOINT : "/api/admin/feedback")
      + "?" + params.toString();
    const { status: code, body } = await call(url);
    if (code !== 200 || body?.ok !== true) {
      return { error: body?.error?.code || code };
    }
    return { items: body.feedback || [], total: body.total, sites: body.sites };
  }

  async function fetchPrefix(kind, need) {
    const items = [];
    let total = null;
    let sites = null;
    let cursor = null;
    while (items.length < need) {
      const params = inboxParams(kind);
      if (cursor) params.set("cursor", cursor);
      const url = (kind === "site" ? SITE_ENDPOINT : "/api/admin/feedback")
        + "?" + params.toString();
      const { status: code, body } = await call(url);
      if (code !== 200 || body?.ok !== true) {
        return { error: body?.error?.code || code };
      }
      if (total === null && typeof body.total === "number") total = body.total;
      if (Array.isArray(body.sites)) sites = body.sites;
      items.push(...(body.feedback || []));
      cursor = body.next_cursor || null;
      if (!cursor) break;
    }
    return { items, total, sites };
  }

  async function loadInbox(reset) {
    if (state.busy) return;
    state.busy = true;
    setStatus("opsStatus", "불러오는 중…");
    try {
      const kinds = inboxSources();
      for (let attempt = 0; attempt < 2; attempt++) {
        const merged = [];
        let total = 0;
        let totalKnown = true;
        let failure = null;
        for (const kind of kinds) {
          const fetched = kinds.length === 1
            ? await fetchExactPage(kind)
            : await fetchPrefix(kind, state.page * state.pageSize);
          if (fetched.error) { failure = fetched.error; break; }
          if (typeof fetched.total === "number") total += fetched.total;
          else totalKnown = false;
          if (kind === "site" && Array.isArray(fetched.sites)) {
            syncSourceFilters(fetched.sites);
          }
          merged.push(...fetched.items);
        }
        if (failure) {
          // Fail closed: the guard codes pass through, no data is rendered.
          $("opsInboxList").replaceChildren();
          state.inboxItems = [];
          state.total = null;
          paintPager();
          setStatus("opsStatus", "받은함을 열 수 없습니다(" + failure + ").");
          return;
        }
        state.total = totalKnown ? total : null;
        const pages = pageCount();
        if (state.total !== null && total > 0 && state.page > pages) {
          state.page = pages;
          syncInboxHash();
          continue;
        }
        merged.sort((a, b) =>
          String(b.created_at || "").localeCompare(String(a.created_at || ""))
          || String(b.id || "").localeCompare(String(a.id || "")));
        const start = kinds.length === 1 ? 0 : (state.page - 1) * state.pageSize;
        state.inboxItems = merged.slice(start, start + state.pageSize);
        break;
      }
      if (reset) state.expanded.clear();
      paintInboxList();
      paintPager();
      setStatus("opsStatus", "");
    } catch (_) {
      setStatus("opsStatus", "받은함을 불러오는 중 연결이 끊겼습니다.");
    } finally {
      state.busy = false;
    }
  }

  function syncSourceFilters(sites) {
    const select = $("opsSourceFilter");
    if (!select) return;
    for (const site of sites) {
      if (select.querySelector(`option[value="${CSS.escape(site)}"]`)) continue;
      const option = document.createElement("option");
      option.value = site;
      option.textContent = siteName(site);
      select.append(option);
    }
    if (state.source !== "all") select.value = state.source;
  }

  function pageCount() {
    if (state.total === null) return 1;
    return Math.max(1, Math.ceil(state.total / state.pageSize));
  }

  function pageWindow(current, pages) {
    if (pages <= 9) return Array.from({ length: pages }, (_, i) => i + 1);
    const keep = new Set([1, pages, current - 1, current, current + 1]);
    const list = [...keep].filter((n) => n >= 1 && n <= pages).sort((a, b) => a - b);
    const out = [];
    let prev = 0;
    for (const n of list) {
      if (prev && n - prev > 1) out.push("…");
      out.push(n);
      prev = n;
    }
    return out;
  }

  function paintPager() {
    const pager = $("opsPager");
    if (!pager) return;
    if (state.total === null) { pager.hidden = true; return; }
    const pages = pageCount();
    pager.hidden = false;
    $("opsPagePrev").disabled = state.page <= 1;
    $("opsPageNext").disabled = state.page >= pages;
    const host = $("opsPageNumbers");
    host.replaceChildren();
    for (const entry of pageWindow(state.page, pages)) {
      if (entry === "…") {
        host.append(node("span", "…"));
        continue;
      }
      const button = node("button", String(entry), "ops-reload" +
        (entry === state.page ? " selected" : ""));
      button.type = "button";
      button.setAttribute("aria-label", entry + "쪽");
      if (entry === state.page) button.setAttribute("aria-current", "page");
      button.addEventListener("click", () => gotoPage(entry));
      host.append(button);
    }
  }

  function gotoPage(page) {
    const next = Math.min(Math.max(1, page), pageCount());
    if (next === state.page) return;
    state.page = next;
    syncInboxHash();
    void loadInbox(true);
  }

  /* 받은함 선택(상태·출처·크기·쪽)은 주소에 남긴다: 새로고침에도 유지된다. */
  function inboxHash() {
    const params = new URLSearchParams();
    if (state.filter !== "all") params.set("status", state.filter);
    if (state.source !== "all") params.set("source", state.source);
    if (state.pageSize !== 30) params.set("size", String(state.pageSize));
    if (state.page !== 1) params.set("page", String(state.page));
    const query = params.toString();
    return query ? "#ops-inbox?" + query : "#ops-inbox";
  }

  function syncInboxHash() {
    if (!state.opsWired || $("adminContent").hidden) return;
    const hash = inboxHash();
    if (location.hash !== hash) history.replaceState(null, "", hash);
  }

  function parseInboxHash() {
    const hash = location.hash;
    if (!hash.startsWith("#ops-inbox")) return false;
    const at = hash.indexOf("?");
    const params = new URLSearchParams(at >= 0 ? hash.slice(at + 1) : "");
    let changed = false;
    const status = params.get("status");
    if (status && FILTERS.some(([value]) => value === status) && status !== state.filter) {
      state.filter = status;
      changed = true;
    }
    const source = params.get("source");
    if (source && /^(all|[a-z][a-z0-9-]{0,31})$/.test(source) && source !== state.source) {
      state.source = source;
      changed = true;
    }
    const size = Number(params.get("size"));
    if (PAGE_SIZES.includes(size) && size !== state.pageSize) {
      state.pageSize = size;
      changed = true;
    }
    const page = Number(params.get("page"));
    if (Number.isInteger(page) && page >= 1 && page <= 100000 && page !== state.page) { // tier-limit-keep: 4 페이지 번호 물리 보호 상한
      state.page = page;
      changed = true;
    }
    return changed;
  }

  function syncFilterSelects() {
    const statusSelect = $("opsStatusFilter");
    if (statusSelect) statusSelect.value = state.filter;
    const sourceSelect = $("opsSourceFilter");
    if (sourceSelect) sourceSelect.value = state.source;
    const sizeSelect = $("opsPageSize");
    if (sizeSelect) sizeSelect.value = String(state.pageSize);
  }

  function buildFilterSelects() {
    const statusSelect = $("opsStatusFilter");
    statusSelect.replaceChildren();
    for (const [value, label] of FILTERS) {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = label;
      statusSelect.append(option);
    }
    statusSelect.value = state.filter;
    statusSelect.title = "아직 아무도 손대지 않은 의견만 봅니다.";
    statusSelect.addEventListener("change", () => {
      if (state.filter === statusSelect.value) return;
      state.filter = statusSelect.value;
      state.page = 1;
      syncInboxHash();
      void loadInbox(true);
    });
    const sourceSelect = $("opsSourceFilter");
    sourceSelect.replaceChildren();
    for (const [value, label] of SOURCES) {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = label;
      sourceSelect.append(option);
    }
    sourceSelect.value = state.source;
    sourceSelect.addEventListener("change", () => {
      if (state.source === sourceSelect.value) return;
      state.source = sourceSelect.value;
      state.page = 1;
      syncInboxHash();
      void loadInbox(true);
    });
    const sizeSelect = $("opsPageSize");
    sizeSelect.value = String(state.pageSize);
    sizeSelect.addEventListener("change", () => {
      const next = Number(sizeSelect.value);
      if (!PAGE_SIZES.includes(next) || next === state.pageSize) return;
      state.pageSize = next;
      state.page = 1;
      syncInboxHash();
      void loadInbox(true);
    });
  }

  function wireInbox() {
    parseInboxHash();
    buildFilterSelects();
    $("opsPagePrev").addEventListener("click", () => gotoPage(state.page - 1));
    $("opsPageNext").addEventListener("click", () => gotoPage(state.page + 1));
    void loadInbox(true);
  }

  function fromHash() {
    if (!parseInboxHash()) return false;
    syncFilterSelects();
    void loadInbox(true);
    return true;
  }

  window.PadiemOpsInbox = Object.freeze({
    bind(wired) {
      $ = wired.$;
      node = wired.node;
      call = wired.call;
      setStatus = wired.setStatus;
      siteName = wired.siteName;
      inboxSources = wired.inboxSources;
      paintAny = wired.paintAny;
      FILTERS = wired.FILTERS;
      SOURCES = wired.SOURCES;
      state = wired.state;
    },
    wire: wireInbox,
    load: loadInbox,
    hash: inboxHash,
    fromHash,
  });
})();
