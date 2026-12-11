/* #8035 운영센터 — the /admin tab frame, the inbox tab, the members tab and
   the small audit table. The inbox reuses the feedback window's own server
   functions (/api/admin/feedback*) and the members tab reuses the members
   endpoints (/api/admin/members*), so the screen and the operations tools
   share one path; nothing here reads SQL or duplicates a guard. This module
   fetches ONLY while the administrator gate has opened #adminContent —
   guests and normal members get zero /api/* calls from it, exactly like the
   page's own gate flow. The dashboard palette stays pinned (#4428): the
   panel follows the operator's ?theme= choice through its own scoped
   tokens, and the theme parameter is read here, not by theme-init. */
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const THEMES = ["light", "dark", "cinematic", "padiem-home", "padiem-glass"];
  const asked = new URLSearchParams(location.search).get("theme");
  if (THEMES.includes(asked)) {
    document.documentElement.setAttribute("data-theme", asked);
  }
  const STATUS_LABELS = Object.freeze({
    new: "새 의견(미처리)", reviewing: "고치는 중", fixed: "고침", deferred: "나중에",
  });
  const FILTERS = Object.freeze([
    ["all", "전체"], ["new", "새 의견(미처리)"], ["reviewing", "고치는 중"],
    ["fixed", "고침"], ["deferred", "나중에"],
  ]);
  // #7690 후속: 받은함은 Chat 의견과 사이트 의견을 함께 본다. 사이트 이름은
  // 발신 쪽 칸에 쓰고, 식별자(계정 원문)는 화면에 넣지 않는다.
  const SITE_ENDPOINT = "/api/admin/site-feedback";
  const SITE_LABELS = Object.freeze({
    lovetree: "러브트리", "miraen-home": "임미란 홈페이지", bookai: "북AI",
  });
  const SOURCES = Object.freeze([
    ["all", "전체"], ["chat", "Chat"],
    ["lovetree", "러브트리"], ["miraen-home", "임미란 홈페이지"], ["bookai", "북AI"],
  ]);
  const INBOX_HASH = "#ops-inbox";
  const MEMBERS_HASH = "#ops-members";
  const JOURNAL_HASH = "#ops-journal";
  const SCORES_HASH = "#ops-scores";
  const NEWS_HASH = "#ops-news";
  const state = {
    filter: "all", source: "all", pageSize: 30, page: 1, total: null,
    inboxItems: [], busy: false,
    membersQuery: "", membersCursor: null, membersBusy: false,
    memberDetailId: "", membersLoaded: false, opsWired: false,
    pcWired: false, expanded: new Set(),
  };

  function node(tag, value, className) {
    const el = document.createElement(tag);
    if (value !== undefined && value !== null) el.textContent = String(value);
    if (className) el.className = className;
    return el;
  }

  function setStatus(id, message) {
    const el = $(id);
    if (!el) return;
    el.hidden = !message;
    el.textContent = message || "";
  }

  const fmtDate = window.PadiemAdminFmtDate;

  async function call(url, options) {
    const response = await fetch(url, {
      credentials: "same-origin", cache: "no-store",
      headers: { Accept: "application/json", ...(options?.headers || {}) },
      ...options,
    });
    const body = await response.json().catch(() => null);
    return { status: response.status, body };
  }

  /* ---- tabs ------------------------------------------------------------ */

  const TABS = Object.freeze([
    ["inbox", "opsTabInbox", "opsInboxPane"],
    ["members", "opsTabMembers", "opsMembersPane"],
    ["journal", "opsTabJournal", "opsJournalPane"],
    ["scores", "opsTabScores", "opsScoresPane"],
    ["news", "opsTabNews", "opsNewsPane"],
  ]);

  function selectTab(name) {
    for (const [key, tabId, paneId] of TABS) {
      const on = key === name;
      const tab = $(tabId);
      const pane = $(paneId);
      if (!tab || !pane) continue;
      tab.classList.toggle("selected", on);
      tab.setAttribute("aria-selected", on ? "true" : "false");
      pane.hidden = !on;
    }
    /* 받은함 거르기 드롭다운은 받은함 탭일 때만 보인다. */
    const filters = $("opsInboxFilters");
    if (filters) filters.hidden = name !== "inbox";
    /* #9494: 회원 탭은 열 때 처음 한 번만 읽는다(운영센터 진입만으로는 0건). */
    if (name === "members" && !state.membersLoaded) void loadMembers(true);
    /* #8035 ③: 점수·일지 탭은 자기 모듈이 배선·읽기를 맡는다(#7216). */
    if ((name === "scores" || name === "journal") && window.PadiemOpsScores) {
      window.PadiemOpsScores.activate();
    }
    if (name === "news" && window.PadiemOpsNews) {
      window.PadiemOpsNews.activate();
    }
  }

  function applyHash() {
    /* #9494: 탭 해시는 운영센터 페이지가 열린 뒤에만 반영한다. */
    if (!state.opsWired || $("adminContent").hidden) return;
    const base = location.hash.split("?")[0];
    const known = [INBOX_HASH, MEMBERS_HASH, JOURNAL_HASH, SCORES_HASH, NEWS_HASH];
    if (known.includes(base)) {
      const panel = $("opsCenterPanel");
      if (panel) panel.scrollIntoView({ block: "start" });
    }
    if (base === INBOX_HASH) {
      selectTab("inbox");
      if (parseInboxHash()) {
        syncFilterSelects();
        void loadInbox(true);
      }
    } else if (base === MEMBERS_HASH) {
      selectTab("members");
    } else if (base === JOURNAL_HASH) {
      selectTab("journal");
    } else if (base === SCORES_HASH) {
      selectTab("scores");
    } else if (base === NEWS_HASH) {
      selectTab("news");
    }
  }

  /* ---- inbox (reuses the feedback window's server functions) ----------- */

  function senderName(item) {
    if (item.is_ai_tester && item.sender_display) return item.sender_display;
    return item.sender_email || item.sender_user_id || item.sender_label || "";
  }

  function isSiteItem(item) {
    return !!(item && typeof item.site === "string" && item.site);
  }

  function siteName(site) {
    return SITE_LABELS[site] || site;
  }

  function statusSelect(item, onChange) {
    const select = document.createElement("select");
    select.className = "ops-status-select";
    select.setAttribute("aria-label", "상태 바꾸기");
    for (const [value, label] of Object.entries(STATUS_LABELS)) {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = label;
      if (value === item.status) option.selected = true;
      select.append(option);
    }
    select.dataset.previous = item.status;
    select.addEventListener("change", () => { void onChange(item.id, select); });
    return select;
  }

  // #9494: 받은함은 기본으로 목록만 — 메모·답글 입력칸은 펼쳤을 때만 보인다.
  function detailParts(item) {
    const open = state.expanded.has(item.id);
    const detail = node("div", null, "ops-row-detail");
    detail.hidden = !open;
    const toggle = node("button", open ? "접기" : "펼치기", "ops-row-toggle");
    toggle.type = "button";
    toggle.setAttribute("aria-expanded", open ? "true" : "false");
    toggle.setAttribute("aria-label", "메모·답글 입력칸 펼치기");
    toggle.addEventListener("click", () => {
      const next = detail.hidden;
      detail.hidden = !next;
      if (next) state.expanded.add(item.id);
      else state.expanded.delete(item.id);
      toggle.setAttribute("aria-expanded", next ? "true" : "false");
      toggle.textContent = next ? "접기" : "펼치기";
    });
    return { detail, toggle };
  }

  function paintSiteRow(item) {
    const li = node("li", null, "ops-row");
    li.dataset.feedbackId = item.id;
    li.dataset.status = item.status;
    const { detail, toggle } = detailParts(item);

    const head = node("div", null, "ops-row-head");
    head.append(node("span", fmtDate(item.created_at), "ops-row-date"));
    head.append(node("span", "사이트 · " + siteName(item.site), "ops-chip"));
    head.append(statusSelect(item, changeSiteStatus), toggle);
    li.append(head);

    li.append(node("p", item.body, "ops-row-body"));
    const bits = [];
    if (item.external_feedback_id != null) bits.push("외부 의견 번호: " + item.external_feedback_id);
    if (item.external_status) bits.push("외부 상태: " + item.external_status);
    bits.push(item.external_is_ai_customer ? "AI 고객" : "사람 고객");
    if (item.external_title) bits.push("제목: " + item.external_title);
    if (item.external_category) bits.push("분류: " + item.external_category);
    li.append(node("p", bits.join(" · "), "ops-row-news"));
    if (item.external_append) {
      li.append(node("p", "덧붙임: " + item.external_append, "ops-row-body"));
    }
    if (item.ops_memo) {
      li.append(node("p", "운영 메모: " + item.ops_memo, "ops-reply"));
    }
    // #7690 역방향: 러브트리로 들어온 의견은 답글·상태를 고객에게 돌려보낸다
    // (운영 메모는 고객에게 안 보인다). 그 밖의 사이트 의견은 메모만 가능하다.
    if (item.external_feedback_id != null) {
      li.append(...outboxRows(item));
    } else {
      li.append(node("p", "운영 메모만 가능합니다. 고객에게 답글을 보낼 수 없습니다.", "ops-row-news"));
    }

    const form = document.createElement("div");
    form.className = "ops-reply-form";
    const input = document.createElement("textarea");
    input.className = "ops-reply-input";
    input.rows = 2;
    input.value = item.ops_memo || "";
    input.placeholder = "운영 메모(고객에게 보이지 않습니다)";
    input.setAttribute("aria-label", "운영 메모 입력");
    const save = node("button", "메모 저장", "ops-reply-send");
    save.type = "button";
    save.addEventListener("click", () => { void saveSiteMemo(item.id, input, li); });
    form.append(input, save);
    detail.append(form);
    if (item.external_feedback_id != null) {
      detail.append(replyForm(item));
    }
    li.append(detail);
    return li;
  }

  // ── #7690 역방향: 러브트리로 간 답글·상태 줄 ──────────────────────────────
  // 실제 모양은 admin-ops-site-reply.js가 맡고 여기는 연결만 한다(#7216 상한).
  if (window.PadiemOpsSiteReply) {
    window.PadiemOpsSiteReply.bind({
      node, call, setStatus, fmtDate,
      refreshInbox: () => { void loadInbox(true); },
    });
  }

  function outboxRows(item) {
    if (!window.PadiemOpsSiteReply) return [];
    return window.PadiemOpsSiteReply.rows(item);
  }

  function replyForm(item) {
    if (!window.PadiemOpsSiteReply) return node("div", null);
    return window.PadiemOpsSiteReply.replyForm(item);
  }

  function paintRow(item) {
    const li = node("li", null, "ops-row");
    li.dataset.feedbackId = item.id;
    li.dataset.status = item.status;
    const { detail, toggle } = detailParts(item);

    const head = node("div", null, "ops-row-head");
    head.append(node("span", fmtDate(item.created_at), "ops-row-date"));
    if (item.is_ai_tester) {
      head.append(node("span", "AI 테스터", "ops-chip ops-chip-ai"));
    }
    const sender = node("button", senderName(item), "ops-row-sender ops-link");
    sender.type = "button";
    sender.title = "회원 상세 열기";
    sender.addEventListener("click", () => { void openMemberDetail(item.sender_user_id); });
    head.append(sender);
    const select = document.createElement("select");
    select.className = "ops-status-select";
    select.setAttribute("aria-label", "상태 바꾸기");
    for (const [value, label] of Object.entries(STATUS_LABELS)) {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = label;
      if (value === item.status) option.selected = true;
      select.append(option);
    }
    select.dataset.previous = item.status;
    select.addEventListener("change", () => { void changeStatus(item.id, select); });
    head.append(select, toggle);
    li.append(head);

    li.append(node("p", item.body, "ops-row-body"));
    li.append(node("p", "의견 번호: " + item.id, "ops-row-news"));
    if (item.news) {
      li.append(node("p",
        `연결된 새 소식 #${item.news.number}: ${item.news.title}`,
        "ops-row-news"));
    }
    for (const reply of item.replies || []) {
      li.append(node("p",
        (reply.side === "ops" ? "운영 답변: " : "본인 말: ") +
        reply.body + "  (" + fmtDate(reply.created_at) + ")",
        reply.side === "ops" ? "ops-reply ops-reply-ops" : "ops-reply"));
    }

    const form = document.createElement("div");
    form.className = "ops-reply-form";
    const input = document.createElement("textarea");
    input.className = "ops-reply-input";
    input.rows = 2;
    input.placeholder = "답글 달기(고객에게 보입니다)";
    input.setAttribute("aria-label", "답글 입력");
    const send = node("button", "답글 달기", "ops-reply-send");
    send.type = "button";
    send.addEventListener("click", () => { void sendReply(item.id, input, li); });
    const tester = node("button",
      item.is_ai_tester ? "AI 테스터 표시 해제" : "AI 테스터 표시",
      "ops-ai-toggle");
    tester.type = "button";
    tester.addEventListener("click", () => {
      void toggleAiTester(item.id, !item.is_ai_tester, li);
    });
    form.append(input, send, tester);
    detail.append(form);
    li.append(detail);
    return li;
  }

  function paintAny(item) {
    return isSiteItem(item) ? paintSiteRow(item) : paintRow(item);
  }

  function replaceRow(item) {
    const fresh = paintAny(item);
    const old = document.querySelector(
      `#opsInboxList .ops-row[data-feedback-id="${CSS.escape(item.id)}"]`);
    if (old) old.replaceWith(fresh);
    const index = state.inboxItems.findIndex((entry) => entry.id === item.id);
    if (index >= 0) state.inboxItems[index] = item;
  }

  async function changeStatus(id, select) {
    const status = select.value;
    select.disabled = true;
    try {
      const { status: code, body } = await call(
        "/api/admin/feedback/" + encodeURIComponent(id), {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ status }),
        });
      if (code === 200 && body?.ok === true && body.feedback) {
        replaceRow(body.feedback);
        setStatus("opsStatus", "");
      } else {
        setStatus("opsStatus", "상태를 바꾸지 못했습니다(" +
          (body?.error?.code || code) + ").");
        select.value = select.dataset.previous || status;
      }
    } catch (_) {
      setStatus("opsStatus", "상태를 바꾸는 중 연결이 끊겼습니다.");
    } finally {
      const fresh = document.querySelector(
        `#opsInboxList .ops-row[data-feedback-id="${CSS.escape(id)}"] select`);
      if (fresh) {
        fresh.dataset.previous = fresh.value;
        fresh.disabled = false;
      }
    }
  }

  async function changeSiteStatus(id, select) {
    const status = select.value;
    select.disabled = true;
    try {
      const { status: code, body } = await call(
        SITE_ENDPOINT + "/" + encodeURIComponent(id), {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ status }),
        });
      if (code === 200 && body?.ok === true && body.feedback) {
        replaceRow(body.feedback);
        setStatus("opsStatus", "");
      } else {
        setStatus("opsStatus", "상태를 바꾸지 못했습니다(" +
          (body?.error?.code || code) + ").");
        select.value = select.dataset.previous || status;
      }
    } catch (_) {
      setStatus("opsStatus", "상태를 바꾸는 중 연결이 끊겼습니다.");
    } finally {
      const fresh = document.querySelector(
        `#opsInboxList .ops-row[data-feedback-id="${CSS.escape(id)}"] select`);
      if (fresh) {
        fresh.dataset.previous = fresh.value;
        fresh.disabled = false;
      }
    }
  }

  async function saveSiteMemo(id, input, li) {
    const save = li.querySelector(".ops-reply-send");
    save.disabled = true;
    try {
      const { status: code, body } = await call(
        SITE_ENDPOINT + "/" + encodeURIComponent(id), {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ ops_memo: input.value }),
        });
      if (code === 200 && body?.ok === true && body.feedback) {
        replaceRow(body.feedback);
        setStatus("opsStatus", "");
      } else {
        setStatus("opsStatus", "운영 메모를 저장하지 못했습니다(" +
          (body?.error?.code || code) + ").");
        save.disabled = false;
      }
    } catch (_) {
      setStatus("opsStatus", "운영 메모를 저장하는 중 연결이 끊겼습니다.");
      save.disabled = false;
    }
  }

  async function sendReply(id, input, li) {
    const text = input.value;
    const send = li.querySelector(".ops-reply-send");
    send.disabled = true;
    try {
      const { status: code, body } = await call(
        "/api/admin/feedback/" + encodeURIComponent(id) + "/replies", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ body: text }),
        });
      if (code === 201 && body?.ok === true && body.feedback) {
        replaceRow(body.feedback);
        setStatus("opsStatus", "");
      } else {
        setStatus("opsStatus", "답글을 보내지 못했습니다(" +
          (body?.error?.code || code) + ").");
        send.disabled = false;
      }
    } catch (_) {
      setStatus("opsStatus", "답글을 보내는 중 연결이 끊겼습니다.");
      send.disabled = false;
    }
  }

  async function toggleAiTester(id, enabled, li) {
    const button = li.querySelector(".ops-ai-toggle");
    button.disabled = true;
    try {
      const { status: code, body } = await call(
        "/api/admin/feedback/" + encodeURIComponent(id) + "/ai-tester", {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ ai_tester: enabled }),
        });
      if (code === 200 && body?.ok === true && body.feedback) {
        replaceRow(body.feedback);
        setStatus("opsStatus", "");
      } else {
        setStatus("opsStatus", "AI 테스터 표시를 바꾸지 못했습니다(" +
          (body?.error?.code || code) + ").");
        button.disabled = false;
      }
    } catch (_) {
      setStatus("opsStatus", "AI 테스터 표시를 바꾸는 중 연결이 끊겼습니다.");
      button.disabled = false;
    }
  }

  function inboxSources() {
    if (state.source === "chat") return ["chat"];
    if (state.source === "all") return ["chat", "site"];
    return ["site"];
  }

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

  const PAGE_SIZES = Object.freeze([10, 30, 50, 100]);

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
        host.append(node("span", "…", "ops-page-gap"));
        continue;
      }
      const button = node("button", String(entry), "ops-page-btn" +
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
    return query ? INBOX_HASH + "?" + query : INBOX_HASH;
  }

  function syncInboxHash() {
    if (!state.opsWired || $("adminContent").hidden) return;
    const hash = inboxHash();
    if (location.hash !== hash) history.replaceState(null, "", hash);
  }

  function parseInboxHash() {
    const hash = location.hash;
    if (!hash.startsWith(INBOX_HASH)) return false;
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
    if (Number.isInteger(page) && page >= 1 && page <= 100000 && page !== state.page) {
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

  /* ---- members tab ------------------------------------------------------ */

  function memberRow(member) {
    const li = node("li", null, "ops-row ops-member-row");
    const button = node("button", null, "ops-member-open");
    button.type = "button";
    button.append(
      node("span", member.email || member.id, "ops-member-email"),
      node("span", member.display_name || "이름 없음", "ops-member-name"),
      node("span", "가입 " + fmtDate(member.created_at), "ops-member-meta"),
      node("span", "활동 " + fmtDate(member.last_activity), "ops-member-meta"),
      node("span", member.tier, "ops-member-tier"),
      node("span", member.ai_tester ? "AI 테스터" : "일반", "ops-chip" +
        (member.ai_tester ? " ops-chip-ai" : "")),
      node("span", "의견 " + member.feedback_count, "ops-member-meta")
    );
    button.addEventListener("click", () => {
      void openMemberDetail(member.id);
    });
    li.append(button);
    return li;
  }

  async function loadMembers(reset) {
    if (state.membersBusy) return;
    state.membersBusy = true;
    setStatus("opsMembersStatus", "불러오는 중…");
    try {
      const params = new URLSearchParams();
      if (state.membersQuery) params.set("query", state.membersQuery);
      if (!reset && state.membersCursor) params.set("cursor", state.membersCursor);
      const { status: code, body } = await call("/api/admin/members?" + params.toString());
      const list = $("opsMembersList");
      if (code !== 200 || body?.ok !== true) {
        list.replaceChildren();
        $("opsMembersMore").hidden = true;
        setStatus("opsMembersStatus", "회원 목록을 열 수 없습니다(" +
          (body?.error?.code || code) + ").");
        return;
      }
      if (reset) list.replaceChildren();
      for (const member of body.members || []) list.append(memberRow(member));
      state.membersCursor = body.next_cursor || null;
      state.membersLoaded = true;
      $("opsMembersMore").hidden = !state.membersCursor;
      if (!(body.members || []).length) {
        list.append(node("li", "해당 회원이 없습니다.", "ops-row"));
      }
      setStatus("opsMembersStatus", "");
    } catch (_) {
      setStatus("opsMembersStatus", "회원 목록을 불러오는 중 연결이 끊겼습니다.");
    } finally {
      state.membersBusy = false;
    }
  }

  function paintMemberDetail(member) {
    const box = $("opsMemberDetail");
    box.replaceChildren();
    const card = node("div", null, "ops-row ops-member-detail");
    const head = node("div", null, "ops-row-head");
    const back = node("button", "← 목록", "ops-link ops-back");
    back.type = "button";
    back.addEventListener("click", () => {
      $("opsMemberDetail").hidden = true;
      $("opsMembersList").hidden = false;
      if (location.hash !== MEMBERS_HASH) location.hash = MEMBERS_HASH;
    });
    head.append(back, node("span", member.display_name || "이름 없음",
      "ops-row-sender"), node("span", member.email || "", "ops-row-date"));
    card.append(head);
    card.append(node("p",
      `가입 ${fmtDate(member.created_at)} · 마지막 활동 ${fmtDate(member.last_activity)}` +
      ` · 등급 ${member.tier}` +
      (member.ai_tester ? " · AI 테스터" : ""),
      "ops-member-detail-meta"));
    const counts = node("p", null, "ops-member-detail-meta");
    counts.append(node("strong", `의견 ${member.feedback_count}`, "ops-count"),
      node("strong", `대화 ${member.conversation_count}`, "ops-count"),
      node("strong", `PC 연결 ${member.pc_link_count}`, "ops-count"));
    card.append(counts);
    const listTitle = node("p", "이 회원의 의견", "ops-member-detail-label");
    card.append(listTitle);
    if (!(member.feedback || []).length) {
      card.append(node("p", "남긴 의견이 없습니다.", "ops-row-news"));
    }
    for (const item of member.feedback || []) {
      card.append(node("p",
        fmtDate(item.created_at) + " · " + (STATUS_LABELS[item.status] || item.status) +
        " · " + (item.body || "").slice(0, 80),
        "ops-reply"));
    }
    box.append(card);
    box.hidden = false;
    $("opsMembersList").hidden = true;
  }

  async function openMemberDetail(user_id) {
    if (!user_id) return;
    setStatus("opsMembersStatus", "회원 상세를 불러오는 중…");
    try {
      const { status: code, body } = await call(
        "/api/admin/members/" + encodeURIComponent(user_id));
      if (code === 200 && body?.ok === true && body.member) {
        setStatus("opsMembersStatus", "");
        paintMemberDetail(body.member);
      } else {
        setStatus("opsMembersStatus", "회원 상세를 열 수 없습니다(" +
          (body?.error?.code || code) + ").");
      }
    } catch (_) {
      setStatus("opsMembersStatus", "회원 상세를 불러오는 중 연결이 끊겼습니다.");
    }
  }

  function wireMembers() {
    const search = $("opsMemberSearch");
    search.addEventListener("keydown", (event) => {
      if (event.key !== "Enter") return;
      state.membersQuery = search.value.trim();
      state.membersCursor = null;
      void loadMembers(true);
    });
    $("opsMembersMore").addEventListener("click", () => { void loadMembers(false); });
  }

  /* ---- PC release observations (#8192) ---------------------------------- */
  function renderPcRollout(plan) {
    const panel = $("opsPcRollout");
    if (!panel) return;
    panel.hidden = !plan;
    if (!plan) return;
    const labels = { internal: "내부 PC", percentage: "일부 배포", all: "전체", paused: "멈춤", remaining: "나머지 PC" };
    $("opsPcRolloutSummary").textContent = "안정 " + plan.stable.version + " · 대상 " + plan.target.version +
      " · " + labels[plan.stage] + (plan.stage === "percentage" ? " " + plan.percent + "%" : "") +
      (plan.initialized ? "" : " · 기준 버전 미등록");
    const input = $("opsPcRolloutPercent");
    input.value = plan.percent;
    input.disabled = false;
    const buttons = { initialize: $("opsPcRolloutInitialize"), percentage: $("opsPcRolloutSave"),
      next: $("opsPcRolloutNext"), pause: $("opsPcRolloutPause") };
    for (const [action, button] of Object.entries(buttons)) {
      button.hidden = action === "initialize" ? plan.initialized : !plan.initialized;
      button.disabled = (action === "next" && plan.stage === "all") ||
        (action === "pause" && plan.stage === "paused");
      button.onclick = async () => {
        if ($("adminContent").hidden || !input.reportValidity()) return;
        for (const control of Object.values(buttons)) control.disabled = true;
        input.disabled = true;
        setStatus("opsPcRolloutStatus", "");
        try {
          const result = await call("/api/admin/ops-pc-versions/rollout", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ action, percent: Number(input.value), revision: plan.revision,
              target_sha256: plan.target.sha256 }),
          });
          if (result.status !== 200 || result.body?.ok !== true) {
            setStatus("opsPcRolloutStatus", "배포 설정을 저장하지 못했습니다. 다시 확인하세요.");
          }
        } catch (_) {
          setStatus("opsPcRolloutStatus", "배포 설정 연결에 실패했습니다.");
        } finally {
          await loadPcVersions();
        }
      };
    }
    const body = $("opsPcRolloutBody");
    body.replaceChildren();
    for (const name of ["internal", "percentage", "remaining"]) {
      const group = plan.groups[name];
      const row = node("tr");
      for (const value of [labels[name], group.total, group.updated, group.failed, group.rollback]) {
        row.append(node("td", value));
      }
      body.append(row);
    }
  }

  const refreshLabels = {refresh: "갱신 대상", updated: "갱신 완료", skipped: "건너뜀",
    reinstall_required: "재설치 필요", install: "신규 설치 대상", failed: "실패", queued: "응답 대기 중",
    pending: "자가 복구 대기"};
  const refreshReasons = {system_denied: "SYSTEM 권한 없음", status_missing: "상태 파일 없음",
    release_unknown: "설치 기록 없음",
    observation_stale: "상태 정보 오래됨", status_unknown: "상태 확인 불가",
    digest_unverified: "해시 확인 불가", already_current: "최신 상태", source_changed: "새 소스 확인",
    registered: "등록 완료", awaiting_receipt: "응답 대기", dispatch_failed: "명령 실패",
    registration_failed: "등록 실패", updater_running: "실행 중", dispatch_unconfirmed: "명령 확인 불가",
    dispatch_refused: "명령 거부", dispatch_denied: "명령 대상 확인 실패", receipt_unverified: "응답 검증 실패",
    watcher_missing: "감시기 없음", watcher_unregistered: "감시기 등록 실패",
    watcher_python_missing: "감시기 미등록(Python 없음)",
    // #9496: PCs the self-heal lane keeps (no managed mark): why one waits, and why an attempt failed.
    self_heal_pending: "다음 확인 대기", offline: "PC 연결 끊김", owner_auto_update_off: "소유자가 자동 갱신을 끔",
    owner_missing: "소유 계정 없음", owner_ambiguous: "소유 계정이 여러 개", link_missing: "연결 정보 없음",
    owner_setting_missing: "자동 갱신 설정 없음", owner_setting_invalid: "자동 갱신 설정 확인 불가",
    owner_unresolved: "소유자 세션 확인 불가", scope_subject: "소유자 범위 불일치", target_mismatch: "대상 PC 불일치",
    oracle_mesh_unconfigured: "원격 실행 준비 안 됨", reservation_denied: "동시 실행 한도", retry_waits: "재시도 간격 대기",
    in_flight: "진행 중", receipt_timeout: "응답 시간 초과", precontact_refused: "보내기 전 거절",
    attempts_exhausted: "재시도 한도 도달"};
  const retryLabels = {scheduled: "다음 주기에 다시 시도", exhausted: "재시도 한도 도달"};
  function registrationLabel(row) {
    if (row?.reason === "system_denied") {
      return "자동 갱신 제외 · " + refreshReasons.system_denied;
    }
    const label = row && refreshLabels[row.action];
    const retry = row && retryLabels[row.retry];
    return label ? label + " · " + (refreshReasons[row.reason] || "원인 확인 불가") + (retry ? " · " + retry : "") : "미확인";
  }
  const REFRESH_ERRORS = {
    canonical_session_required: "관리자 세션을 확인할 수 없습니다. 다시 로그인하세요.",
    connector_enrollment_csrf_denied: "보안 토큰이 만료되었습니다. 페이지를 다시 여세요.",
    enrollment_server_dependency_unavailable: "서버 준비가 끝나지 않았습니다. 잠시 뒤 다시 시도하세요.",
    canonical_session_inactive: "관리자 세션이 만료되었습니다.",
    refresh_unavailable: "갱신 상태를 불러올 수 없습니다.",
    invalid_refresh: "요청 형식이 올바르지 않습니다.",
    release_changed: "배포 버전이 바뀌었습니다. 화면을 다시 여세요.",
    administrator_required: "관리자 권한이 필요합니다.",
  };
  let previewSha = null;
  let rolloutInitialized = null;
  function refreshError(result) {
    const error = result.body && result.body.error;
    const code = error && typeof error === "object" ? error.code : error;
    return REFRESH_ERRORS[code] || code || "HTTP " + result.status;
  }
  async function refreshUpdaters(dryRun) {
    if ($("adminContent").hidden || (!dryRun && !previewSha)) return;
    const preview = $("opsPcRefreshPreview"), apply = $("opsPcRefreshApply");
    preview.disabled = apply.disabled = true;
    try {
      const result = await call("/api/admin/ops-pc-versions/refresh-updaters", {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify(dryRun ? {dry_run: true} : {dry_run: false, source_sha256: previewSha}),
      });
      previewSha = null;
      if (result.status !== 200 || result.body?.ok !== true || !Array.isArray(result.body.devices)) {
        const base = rolloutInitialized === false
          ? " 기준 버전이 없어 미리 보기가 제한됐습니다. 기준 버전을 먼저 등록하세요."
          : "";
        setStatus("opsPcRefreshStatus", "갱신 작업을 완료하지 못했습니다: " + refreshError(result).replace(/\.+$/, "") + "." + base);
        return;
      }
      const rows = result.body.devices;
      if (dryRun && rows.some(row => row.action === "refresh")) previewSha = result.body.source_sha256;
      const summary = Object.entries(refreshLabels).map(([key, value]) =>
        value + " " + rows.filter(row => row.action === key).length + "대").join(" · ");
      const base = dryRun && rolloutInitialized === false
        ? " 기준 버전이 없습니다. 기준 버전을 먼저 등록하세요 — 등록하면 현재 안정 버전이 기준선으로 저장되고 배포 단계가 전체로 열립니다."
        : "";
      setStatus("opsPcRefreshStatus", (dryRun ? "미리 보기: " : "실행 결과: ") + summary + "." + base);
      await loadPcVersions();
    } catch (_) {
      previewSha = null;
      setStatus("opsPcRefreshStatus", "갱신 작업을 완료하지 못했습니다 (연결 실패).");
    } finally {
      preview.disabled = false;
      apply.disabled = !previewSha;
    }
  }

  // #8204: only the bounded UTC build timestamp may reach the Mesh column.
  const MESH_VERSION = /^20\d{2}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$/;
  function meshVersion(value) {
    return typeof value === "string" && MESH_VERSION.test(value) ? value : null;
  }

  async function loadPcVersions() {
    const body = $("opsPcVersionsBody");
    if (!body || $("adminContent").hidden) return;
    const reload = $("opsPcVersionsReload");
    reload.disabled = true;
    try {
      const result = await call("/api/admin/ops-pc-versions");
      body.replaceChildren();
      renderPcRollout(null);
      if (result.status !== 200 || !Array.isArray(result.body?.devices)) {
        setStatus("opsPcVersionsStatus", "PC 버전 정보를 불러오지 못했습니다.");
        return;
      }
      renderPcRollout(result.body.rollout);
      rolloutInitialized = result.body.rollout ? result.body.rollout.initialized : null;
      for (const item of result.body.devices) {
        const row = node("tr");
        const missing = item.received_at ? "정보 없음" : "보고 없음";
        const version = item.helper_version
          ? item.helper_version + (item.helper_build ? " (" + item.helper_build + ")" : "")
          : item.helper_build || missing;
        const updateLabels = {current: "최신", pending: "확인 중", success: "업데이트 완료",
          hash_mismatch: "해시 불일치", signature_mismatch: "서명 불일치",
          download_failed: "내려받기 실패", manifest_rejected: "버전 정보 거부", deferred: "대기", rollback: "롤백",
          available: "새 버전 있음", registration_failed: "자동 업데이트 등록 실패"};
        const reportedVersion = updateLabels[item.update_result]
          ? version + " · " + updateLabels[item.update_result] +
            (item.update_registration_error ? " (" + item.update_registration_error + ")" : "") : version;
        const deviceLabel = item.display_name || (item.device_id ? "…" + item.device_id.slice(-6) : "정보 없음");
        for (const value of [deviceLabel, reportedVersion, meshVersion(item.mesh_agent_version) || missing,
          (item.received_at || item.last_healthy_at) ? fmtDate(item.received_at || item.last_healthy_at) : missing, registrationLabel(item.updater_registration)]) {
          row.append(node("td", value));
        }
        body.append(row);
      }
      setStatus("opsPcVersionsStatus", result.body.devices.length ? "" : "연결된 PC가 없습니다.");
    } catch (_) {
      body.replaceChildren();
      setStatus("opsPcVersionsStatus", "PC 버전 정보를 불러오지 못했습니다.");
    } finally {
      reload.disabled = false;
    }
  }

  /* ---- page wiring ------------------------------------------------------- */
  /* #9494: 각 페이지는 열 때 자기 데이터만 읽는다(개요·다른 페이지 0건). */

  function wireOps() {
    wireInbox();
    wireMembers();
    selectTab("inbox");
    // #9554: 탭 클릭은 해시만 바꾸고 창을 옮기지 않는다(replaceState는
    // 스크롤·hashchange를 일으키지 않고, 선택은 selectTab이 맡는다).
    function setHashNoScroll(hash) {
      if (location.hash !== hash) history.replaceState(null, "", hash);
    }
    for (const [key, tabId, , hash] of [
      ["inbox", "opsTabInbox", "", INBOX_HASH],
      ["members", "opsTabMembers", "", MEMBERS_HASH],
      ["journal", "opsTabJournal", "", JOURNAL_HASH],
      ["scores", "opsTabScores", "", SCORES_HASH],
      ["news", "opsTabNews", "", NEWS_HASH],
    ]) {
      const tab = $(tabId);
      if (!tab) continue;
      tab.addEventListener("click", () => {
        selectTab(key);
        setHashNoScroll(key === "inbox" ? inboxHash() : hash);
      });
    }
  }

  function wirePc() {
    $("opsPcRefreshPreview")?.addEventListener("click", () => { void refreshUpdaters(true); });
    $("opsPcRefreshApply")?.addEventListener("click", () => { void refreshUpdaters(false); });
    $("opsPcVersionsReload")?.addEventListener("click", () => { void loadPcVersions(); });
  }

  function openPage(page) {
    if ($("adminContent").hidden) return;
    if (page === "ops") {
      if (!state.opsWired) {
        state.opsWired = true;
        wireOps();
      }
      applyHash();
    } else if (page === "pc") {
      if (!state.pcWired) {
        state.pcWired = true;
        wirePc();
        void loadPcVersions();
      }
    } else if (page === "alerts") {
      /* #8105: 알림 상태판은 자기 모듈이 배선·읽기를 맡는다(#7216). */
      if (window.PadiemOpsAlerts) window.PadiemOpsAlerts.activate();
    } else if (page === "audit") {
      /* #9494: 감사 표는 자기 모듈(admin-ops-audit.js)이 배선·읽기를 맡는다. */
      if (window.PadiemOpsAudit) window.PadiemOpsAudit.activate();
    }
  }

  if (window.PadiemOpsAudit) {
    window.PadiemOpsAudit.bind({ node, call, setStatus, fmtDate });
  }

  const content = $("adminContent");
  const observer = new MutationObserver(() => {
    if (content.hidden) return;
    openPage(window.PadiemAdminPages ? window.PadiemAdminPages.current() : "overview");
  });
  observer.observe(content, { attributes: true, attributeFilter: ["hidden"] });
  if (!content.hidden) {
    openPage(window.PadiemAdminPages ? window.PadiemAdminPages.current() : "overview");
  }
  if (window.PadiemAdminPages) {
    window.PadiemAdminPages.onShow((page) => openPage(page));
  }
  /* 머리 새로고침 아이콘 하나로 지금 탭을 다시 읽는다(패널별 단추 대체).
     게이트가 닫힌 동안(게스트·일반 회원)은 아무것도 읽지 않는다. */
  $("refreshBtn")?.addEventListener("click", () => {
    if (content.hidden) return;
    const page = window.PadiemAdminPages ? window.PadiemAdminPages.current() : "overview";
    if (page === "ops") {
      const active = document.querySelector(".ops-tab.selected");
      const tabId = active ? active.id : "";
      if (tabId === "opsTabMembers") void loadMembers(true);
      else if (tabId === "opsTabScores" || tabId === "opsTabJournal") {
        window.PadiemOpsScores?.reload();
      } else if (tabId === "opsTabNews") window.PadiemOpsNews?.reload();
      else void loadInbox(true);
    } else if (page === "alerts") {
      window.PadiemOpsAlerts?.reload();
    } else if (page === "audit") {
      window.PadiemOpsAudit?.refreshIfOpen();
    }
  });
  window.addEventListener("hashchange", applyHash);
})();
