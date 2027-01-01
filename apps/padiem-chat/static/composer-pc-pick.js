/*
 * #10680 · 대화 입력칸의 '파일 붙이기'가 어디에서 붙일지 묻는다.
 *
 * - PC가 연결된 것을 이미 알고 있을 때만 작은 메뉴를 연다:
 *     "이 기기에서 고르기" / "내 PC에서 가져오기"
 * - 연결 여부를 모르거나 확인에 실패했으면 메뉴 없이 곧바로 이 기기의 파일
 *   고르기가 열린다(기다리게 하지 않는다).
 * - "내 PC에서 가져오기"는 새 고르기 화면을 만들지 않고 이미 있는
 *   pc-file-exchange.js의 open({ mode: "import" })를 그대로 부른다.
 * - 고른 파일은 이 기기에서 고른 파일과 같은 길(addAttachmentFiles)로 간다.
 *   파일 종류는 이름의 확장자에서 정한다.
 */
(() => {
  "use strict";
  const EXCHANGE_SCRIPT = "./pc-file-exchange.js";
  const EXCHANGE_CSS = "./pc-file-exchange.css";
  const PC_FILE = "/api/pc/file";
  // 실패 문구는 #10679의 것을 그대로 쓴다(한국어·영어 모두 locale-pc-connect.js).
  const FAILURE_KEY = Object.freeze({
    pc_file_access_denied: "pc-exchange-file-locked",
    pc_file_read_failed: "pc-exchange-file-locked",
    pc_file_changed_during_read: "pc-exchange-file-changed",
    pc_file_too_large: "pc-exchange-file-too-large",
    pc_files_output_too_large: "pc-exchange-file-too-large",
    pc_image_too_large: "pc-exchange-file-too-large",
    pc_file_not_found: "pc-exchange-file-not-found",
    pc_dispatch_expired: "pc-exchange-pc-unavailable",
    pc_file_download_stalled: "pc-exchange-pc-unavailable",
    pc_file_binary_not_supported: "pc-exchange-file-unsupported",
    pc_file_format_unsupported: "pc-exchange-file-unsupported",
    pc_reference_unreadable: "pc-exchange-file-unsupported",
    legacy_hwp_unsupported: "pc-exchange-file-unsupported",
  });

  let menu = null;
  let menuAnchor = null;
  let exchangeLoading = null;

  function text(key, fallback) {
    try {
      if (window.__padiemLocale && typeof window.__padiemLocale.text === "function") {
        const value = window.__padiemLocale.text(key);
        if (value && value !== key) return value;
      }
    } catch (_) {}
    return fallback;
  }

  function hint(key) {
    window.dispatchEvent(new CustomEvent("padiem:composer-hint", { detail: { key } }));
  }

  // 이미 읽어 둔 연결 상태만 본다. 없으면 null(모른다) — 이때는 기다리지 않고
  // 이 기기의 고르기를 바로 연다.
  function pcLinkedNow() {
    const flow = window.PadiemPcConnectFlow;
    if (!flow || typeof flow.current !== "function") return null;
    let current = null;
    try {
      current = flow.current();
    } catch (_) {
      return null;
    }
    if (!current || current.read !== "ok") return null;
    const links = Array.isArray(current.links) ? current.links : [];
    return links.some((link) => link && link.state === "active");
  }

  function capabilities() {
    return window.PadiemAttachmentCapabilities || null;
  }

  function pickerExtensions() {
    const caps = capabilities();
    if (!caps || typeof caps.pickerExtensions !== "function") return null;
    const list = caps.pickerExtensions();
    return Array.isArray(list) && list.length ? list : null;
  }

  function mediaTypeFor(name) {
    const caps = capabilities();
    return caps && typeof caps.mediaTypeForName === "function"
      ? caps.mediaTypeForName(name) : null;
  }

  function loadExchange() {
    if (window.PadiemPcFileExchange) return Promise.resolve(window.PadiemPcFileExchange);
    if (exchangeLoading) return exchangeLoading;
    exchangeLoading = new Promise((resolve, reject) => {
      const head = document.head;
      if (head && !document.querySelector('link[href="./pc-file-exchange.css"]')) {
        const css = document.createElement("link");
        css.rel = "stylesheet";
        css.href = EXCHANGE_CSS;
        head.appendChild(css);
      }
      const script = document.createElement("script");
      script.src = EXCHANGE_SCRIPT;
      script.onload = () => {
        if (window.PadiemPcFileExchange) resolve(window.PadiemPcFileExchange);
        else reject(new Error("pc_exchange_missing"));
      };
      script.onerror = () => reject(new Error("pc_exchange_failed"));
      document.head.appendChild(script);
    });
    return exchangeLoading;
  }

  function errorCodeOf(body) {
    return body && body.error && body.error.code;
  }

  async function fileFromPc(picked, onPcFile) {
    const name = String(picked && picked.name ? picked.name : "");
    if (!picked || typeof picked.fileId !== "string" || !picked.fileId || !name) {
      hint("pc-exchange-no-answer");
      return;
    }
    let response;
    try {
      response = await fetch(
        PC_FILE + "?dispatch_id=" + encodeURIComponent(picked.fileId),
        { credentials: "include", cache: "no-store" },
      );
    } catch (_) {
      hint("pc-exchange-pc-unavailable");
      return;
    }
    if (!response.ok) {
      let body = null;
      try { body = await response.json(); } catch (_) { body = null; }
      hint(FAILURE_KEY[errorCodeOf(body)] || "pc-exchange-no-answer");
      return;
    }
    let blob;
    try {
      blob = await response.blob();
    } catch (_) {
      hint("pc-exchange-no-answer");
      return;
    }
    const mediaType = mediaTypeFor(name);
    const file = new File([blob], name, mediaType ? { type: mediaType } : undefined);
    onPcFile(file);
  }

  function choosePc(onPcFile) {
    loadExchange().then((exchange) => {
      if (!exchange || typeof exchange.open !== "function") {
        hint("pc-exchange-no-answer");
        return;
      }
      const accept = pickerExtensions();
      exchange.open({
        mode: "import",
        accept: accept || undefined,
        onSelect: (picked) => { void fileFromPc(picked, onPcFile); },
      });
    }).catch(() => { hint("pc-exchange-no-answer"); });
  }

  function closeMenu(restoreFocus) {
    if (!menu) return;
    const anchor = menuAnchor;
    menu.remove();
    menu = null;
    menuAnchor = null;
    document.removeEventListener("keydown", onMenuKeydown, true);
    document.removeEventListener("pointerdown", onOutsidePointer, true);
    if (anchor) anchor.setAttribute("aria-expanded", "false");
    if (restoreFocus && anchor) {
      try { anchor.focus({ preventScroll: true }); } catch (_) {}
    }
  }

  function menuItems() {
    return menu ? Array.from(menu.querySelectorAll("[role='menuitem']")) : [];
  }

  function focusItem(index) {
    const items = menuItems();
    if (!items.length) return;
    const next = ((index % items.length) + items.length) % items.length;
    items[next].focus();
  }

  function onMenuKeydown(event) {
    if (!menu) return;
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      closeMenu(true);
      return;
    }
    if (event.key === "ArrowDown") { event.preventDefault(); focusItem(menuItems().indexOf(document.activeElement) + 1); return; }
    if (event.key === "ArrowUp") { event.preventDefault(); focusItem(menuItems().indexOf(document.activeElement) - 1); return; }
    if (event.key === "Home") { event.preventDefault(); focusItem(0); return; }
    if (event.key === "End") { event.preventDefault(); focusItem(menuItems().length - 1); return; }
    if (event.key === "Tab") { closeMenu(false); }
  }

  function onOutsidePointer(event) {
    if (!menu) return;
    const target = event.target;
    if (target && (menu.contains(target) || (menuAnchor && menuAnchor.contains(target)))) return;
    closeMenu(false);
  }

  function buildMenu(anchor, onLocal, onPcFile) {
    const root = document.createElement("div");
    root.className = "conversation-options composer-pc-menu";
    root.id = "composerPcMenu";
    root.setAttribute("role", "menu");
    root.setAttribute("aria-label", text("composer-pc-menu-label", "파일 붙이기"));
    root.style.position = "absolute";
    root.style.zIndex = "30";
    root.style.minWidth = "12rem";
    root.style.padding = "4px";
    root.style.border = "1px solid var(--border, rgba(0,0,0,.18))";
    root.style.borderRadius = "8px";
    root.style.background = "var(--surface, Canvas)";
    root.style.boxShadow = "0 6px 20px rgba(16, 34, 48, .18)";
    const entries = [
      { key: "composer-pc-pick-local", fallback: "이 기기에서 고르기", run: onLocal },
      { key: "composer-pc-pick-pc", fallback: "내 PC에서 가져오기", run: () => choosePc(onPcFile) },
    ];
    entries.forEach((entry, index) => {
      if (index) {
        const gap = document.createElement("div");
        gap.setAttribute("role", "none");
        gap.style.height = "2px";
        root.appendChild(gap);
      }
      const item = document.createElement("button");
      item.type = "button";
      item.setAttribute("role", "menuitem");
      item.tabIndex = -1;
      item.textContent = text(entry.key, entry.fallback);
      item.style.display = "block";
      item.style.width = "100%";
      item.style.minHeight = "44px";
      item.style.display = "flex";
      item.style.alignItems = "center";
      item.style.padding = "10px 12px";
      item.style.border = "0";
      item.style.borderRadius = "6px";
      item.style.background = "transparent";
      item.style.color = "inherit";
      item.style.font = "inherit";
      item.style.fontSize = "0.875rem";
      item.style.textAlign = "left";
      item.style.whiteSpace = "nowrap";
      item.style.cursor = "pointer";
      item.addEventListener("click", () => {
        closeMenu(true);
        entry.run();
      });
      root.appendChild(item);
    });
    return root;
  }

  function openMenu(anchor, onLocal, onPcFile) {
    if (menu) closeMenu(false);
    const host = anchor.parentElement || document.body;
    menu = buildMenu(anchor, onLocal, onPcFile);
    menuAnchor = anchor;
    host.appendChild(menu);
    const rect = { width: anchor.offsetWidth, height: anchor.offsetHeight };
    menu.style.bottom = (host.offsetHeight - anchor.offsetTop + 6) + "px";
    menu.style.left = Math.max(0, anchor.offsetLeft - Math.max(0, 180 - rect.width)) + "px";
    anchor.setAttribute("aria-expanded", "true");
    anchor.setAttribute("aria-haspopup", "menu");
    anchor.setAttribute("aria-controls", "composerPcMenu");
    document.addEventListener("keydown", onMenuKeydown, true);
    document.addEventListener("pointerdown", onOutsidePointer, true);
    focusItem(0);
    return true;
  }

  // 반환이 true면 이 모듈이 그 클릭을 맡았다는 뜻이다. false면 부른 쪽이
  // 지금처럼 이 기기의 파일 고르기를 연다.
  function open(anchor, options) {
    const settings = options || {};
    if (typeof settings.onLocal !== "function" || typeof settings.onPcFile !== "function") return false;
    if (pcLinkedNow() !== true) return false;
    return openMenu(anchor, settings.onLocal, settings.onPcFile);
  }

  window.PadiemComposerPcPick = Object.freeze({
    open,
    close: closeMenu,
    isOpen: () => Boolean(menu),
  });
})();
