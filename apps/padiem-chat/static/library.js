(() => {
  "use strict";

  // #4489: the sidebar Library destination.
  //
  // Scope contract (do not widen):
  //   - Owns #filesNavButton behavior and the Library view only.
  //   - Navigable for any signed-in owner, whether or not project-file storage is
  //     provisioned. Protected actions stay unavailable with an accurate reason.
  //   - Reads only the canonical owner-scoped project-file pages this service
  //     publishes (`/api/project-files`), and opens stored content only through
  //     the library viewer seam (`static/library-file-viewer.js`, #7782). It
  //     never fetches file bytes itself, builds a second reader, walks projects
  //     one by one, or indexes Drive, local PC, provider or Claw workspace data.
  //   - Pages are walked with the server's keyset cursor until the caller reaches the
  //     oldest stored file. Nothing here claims a complete listing unless the server
  //     reported no further page and every read succeeded.
  //   - This service does not persist chat images, so the image collection reports
  //     that truthfully instead of showing a fabricated list.
  //   - No browser storage primitive is read or written here.

  const OWNER_FILES_ENDPOINT = "/api/project-files";
  const OWNER_FILES_PAGE = 50;

  const shell = document.querySelector(".app-shell");
  const navButton = document.getElementById("filesNavButton");
  const view = document.getElementById("libraryView");
  const kicker = document.getElementById("libraryKicker");
  const heading = document.getElementById("libraryTitle");
  const subtitle = document.getElementById("librarySubtitle");
  const closeButton = document.getElementById("libraryCloseButton");
  const filesTab = document.getElementById("libraryFilesTab");
  const imagesTab = document.getElementById("libraryImagesTab");
  const skillsTab = document.getElementById("librarySkillsTab");
  const outputsTab = document.getElementById("libraryOutputsTab");
  const note = document.getElementById("libraryNote");
  const filesPanel = document.getElementById("libraryFilesPanel");
  const imagesPanel = document.getElementById("libraryImagesPanel");
  const skillsPanel = document.getElementById("librarySkillsPanel");
  const outputsPanel = document.getElementById("libraryOutputsPanel");
  const fileList = document.getElementById("libraryFileList");
  const imageList = document.getElementById("libraryImageList");
  const messageList = document.getElementById("messageList");

  if (!shell || !navButton || !view || !kicker || !heading || !subtitle || !closeButton) return;
  if (!filesTab || !imagesTab || !note || !filesPanel || !imagesPanel) return;
  if (!fileList || !imageList) return;

  let signedIn = false;
  let projectFilesReady = false;
  let authSignature = "";
  let lastAuthProjection = null;
  let activeTab = "files";
  let generation = 0;
  let loading = false;
  let loadingMore = false;
  let outcome = "idle";
  let rows = [];
  let cursor = null;
  let hasMore = false;
  let partialFailure = false;
  let complete = false;

  function friendlyType(mediaType) {
    const map = {
      "application/pdf": "PDF",
      "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "Excel",
      "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "Word",
      "application/vnd.openxmlformats-officedocument.presentationml.presentation": "PowerPoint",
      "application/vnd.ms-excel": "Excel",
      "application/msword": "Word",
      "application/vnd.ms-powerpoint": "PowerPoint",
      "text/plain": "텍스트",
      "text/markdown": "Markdown",
      "text/csv": "CSV",
      "text/html": "HTML",
      "image/png": "PNG",
      "image/jpeg": "JPEG",
      "image/gif": "GIF",
      "image/webp": "WebP",
      "application/zip": "ZIP",
      "application/json": "JSON",
    };
    return map[mediaType] || mediaType || "";
  }

  function copy(ko, en) {
    return document.documentElement.lang.toLowerCase().startsWith("en") ? en : ko;
  }

  const TEXT = {
    title: () => copy("라이브러리", "Library"),
    kicker: () => copy("Padiem Library", "Padiem Library"),
    subtitle: () => copy(
      "이 계정에 실제로 저장된 파일만 표시됩니다.",
      "Only files actually stored for this account are listed.",
    ),
    close: () => copy("채팅으로 돌아가기", "Back to chat"),
    files: () => copy("파일", "Files"),
    images: () => copy("이미지", "Images"),
    outputs: () => copy("저장한 답변", "Saved answers"),
    outputsHelp: () => copy(
      "답변 아래 ⋯ 메뉴에서 저장한 답변을 여기서 다시 열 수 있습니다.",
      "Open the answers you saved from the ··· menu here again.",
    ),
    outputsLogin: () => copy(
      "저장한 답변을 보려면 로그인하세요.",
      "Sign in to see your saved answers.",
    ),
    login: () => copy(
      "저장된 파일을 확인하려면 로그인하세요.",
      "Sign in to see your saved files.",
    ),
    loading: () => copy("불러오는 중…", "Loading…"),
    retry: () => copy("다시 시도", "Retry"),
    errorTitle: () => copy("파일 목록을 불러오지 못했습니다", "The file list could not be loaded"),
    errorBody: () => copy(
      "네트워크나 서버 상태를 확인한 뒤 다시 시도하세요.",
      "Check your connection or the server, then try again.",
    ),
    storageOff: () => copy(
      "이 계정에는 저장된 파일이 없습니다. 프로젝트 파일 저장이 아직 켜지지 않았습니다.",
      "No files are stored for this account. Project-file storage is not enabled yet.",
    ),
    empty: () => copy(
      "아직 저장된 파일이 없습니다. 프로젝트에 파일을 추가하면 여기에 표시됩니다.",
      "No saved files yet. Files added to a project will appear here.",
    ),
    incompleteEmpty: () => copy(
      "확인한 페이지에서 파일을 찾지 못했습니다. 전체 목록을 확인한 것은 아닙니다.",
      "No files found in the pages read so far. This is not a complete listing.",
    ),
    partial: () => copy(
      "일부 페이지를 불러오지 못했습니다. 아래 목록은 전체가 아닙니다.",
      "Some pages could not be read, so this list may be incomplete.",
    ),
    loadMore: () => copy("이전 파일 더 보기", "Load earlier files"),
    loadingMore: () => copy("이전 파일 불러오는 중…", "Loading earlier files…"),
    reachedEnd: () => copy(
      "가장 오래된 파일까지 확인했습니다.",
      "Reached the oldest stored file.",
    ),
    imagesTitle: () => copy("이미지는 저장되지 않습니다", "Images are not stored"),
    imagesBody: () => copy(
      "Padiem Chat은 대화에 올린 이미지를 별도 라이브러리로 보관하지 않습니다. 이미지는 요청할 때만 사용되므로 지난 대화의 붙인 파일을 여기서 다시 열 수 없습니다. 저장된 문서 파일은 파일 탭에 표시됩니다.",
      "Padiem Chat does not keep chat image uploads as a library. An image is used only for the request it was sent with, so earlier attachments cannot be reopened here. Stored document files appear in the Files tab.",
    ),
    project: (name) => copy(`프로젝트 ${name}`, `Project ${name}`),
    unnamedProject: () => copy("프로젝트 이름 확인 불가", "project name unavailable"),
    moreAvailable: () => copy(
      "이보다 오래된 저장 파일이 있습니다.",
      "Older stored files are available.",
    ),
    meta: (chars, mediaType) => {
      const type = friendlyType(mediaType);
      if (!type) return copy(`${chars.toLocaleString()}자`, `${chars.toLocaleString()} characters`);
      return copy(`${type} · ${chars.toLocaleString()}자`, `${type} · ${chars.toLocaleString()} characters`);
    },
    open: () => copy("프로젝트에서 열기", "Open in project"),
    viewStored: () => copy("저장한 글 보기", "View stored content"),
    openBlocked: () => copy(
      "지금 열 수 없습니다. 진행 중인 요청을 마친 뒤 다시 시도하세요.",
      "Cannot open right now. Finish the request in progress, then try again.",
    ),
    count: (total) => copy(
      `저장된 파일 ${total}개`,
      `${total} stored file${total === 1 ? "" : "s"}`,
    ),
    // The plain total is only truthful once the server reported no further page and
    // every read succeeded; anything else says how much was actually confirmed.
    countSoFar: (total) => copy(
      `지금까지 확인한 파일 ${total}개`,
      `${total} file${total === 1 ? "" : "s"} read so far`,
    ),
  };

  function setNote(text) {
    note.textContent = text || "";
    note.hidden = !text;
  }

  // One monotonic generation per intent. A response carrying an older generation
  // is dropped before it can touch the DOM, so a superseded read or a session
  // flip can never paint over the current one.
  function invalidate() {
    generation += 1;
    loading = false;
    loadingMore = false;
    outcome = "idle";
    rows = [];
    cursor = null;
    hasMore = false;
    partialFailure = false;
    complete = false;
    fileList.replaceChildren();
    imageList.replaceChildren();
    setNote("");
  }

  function buildRow({ title, meta, detail, action, onOpen }) {
    const item = document.createElement("div");
    item.className = "library-item";
    if (action) item.setAttribute("role", "listitem");

    const text = document.createElement("div");
    text.className = "library-item-text";
    const titleEl = document.createElement("p");
    titleEl.className = "library-item-title";
    titleEl.textContent = title;
    text.appendChild(titleEl);
    for (const value of [meta, detail]) {
      if (!value) continue;
      const line = document.createElement("p");
      line.className = value === meta ? "library-item-meta" : "library-item-detail";
      line.textContent = value;
      text.appendChild(line);
    }
    item.appendChild(text);

    if (action) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "library-item-action tool-secondary";
      button.textContent = action.label;
      button.addEventListener("click", (event) => {
        if (event && typeof event.stopPropagation === "function") event.stopPropagation();
        action.run();
      });
      item.appendChild(button);
    }

    // #7782 — clicking the row opens the stored content read-only. The action
    // button keeps its own behaviour and stops the row click from double-firing.
    if (onOpen) {
      item.classList.add("library-item-openable");
      item.setAttribute("role", "button");
      item.setAttribute("tabindex", "0");
      item.setAttribute("aria-label", `${title} — ${TEXT.viewStored()}`);
      item.addEventListener("click", () => onOpen());
      item.addEventListener("keydown", (event) => {
        if (event && (event.key === "Enter" || event.key === " ")) {
          if (typeof event.preventDefault === "function") event.preventDefault();
          onOpen();
        }
      });
    }
    return item;
  }

  function renderFiles() {
    fileList.replaceChildren();
    if (!signedIn) {
      setNote(TEXT.login());
      return;
    }
    if (loading) {
      setNote(TEXT.loading());
      return;
    }
    if (outcome === "error") {
      setNote(TEXT.errorBody());
      fileList.appendChild(buildRow({
        title: TEXT.errorTitle(),
        action: { label: TEXT.retry(), run: () => loadFiles() },
      }));
      return;
    }
    if (outcome === "storage-off") {
      setNote(TEXT.storageOff());
      return;
    }
    if (outcome !== "ready") {
      setNote("");
      return;
    }
    if (!rows.length) {
      // An unfinished walk or a failed page read is NOT a truthful empty account.
      setNote((!complete || partialFailure)
        ? [TEXT.incompleteEmpty(), partialFailure ? TEXT.partial() : ""].filter(Boolean).join(" · ")
        : TEXT.empty());
      if (hasMore) appendLoadMore();
      return;
    }
    setNote([
      complete ? TEXT.count(rows.length) : TEXT.countSoFar(rows.length),
      partialFailure ? TEXT.partial() : "",
      complete ? TEXT.reachedEnd() : "",
    ].filter(Boolean).join(" · "));
    for (const file of rows) {
      const label = typeof file.project_name === "string" && file.project_name
        ? file.project_name
        : TEXT.unnamedProject();
      fileList.appendChild(buildRow({
        title: file.name,
        meta: TEXT.project(label),
        detail: TEXT.meta(Number(file.content_chars) || 0, String(file.media_type || "")),
        action: { label: TEXT.open(), run: () => openProjectFiles(file) },
        onOpen: () => openStoredFile(file, label),
      }));
    }
    if (hasMore) appendLoadMore();
  }

  function appendLoadMore() {
    fileList.appendChild(buildRow({
      title: TEXT.moreAvailable(),
      action: {
        label: loadingMore ? TEXT.loadingMore() : TEXT.loadMore(),
        run: () => loadMore(),
      },
    }));
  }

  function renderImages() {
    imageList.replaceChildren();
    imageList.appendChild(buildRow({
      title: TEXT.imagesTitle(),
      detail: TEXT.imagesBody(),
    }));
    setNote("");
  }

  function render() {
    kicker.textContent = TEXT.kicker();
    heading.textContent = TEXT.title();
    subtitle.textContent = TEXT.subtitle();
    closeButton.textContent = "✕";
    closeButton.setAttribute("aria-label", TEXT.close());
    closeButton.title = TEXT.close();
    filesTab.textContent = TEXT.files();
    imagesTab.textContent = TEXT.images();
    if (skillsTab) skillsTab.textContent = window.__padiemLocale?.text?.("skill-library-tab") || TEXT.files();
    if (outputsTab) outputsTab.textContent = TEXT.outputs();
    if (activeTab === "skills") subtitle.textContent = window.__padiemLocale?.text?.("skill-library-help") || TEXT.subtitle();
    if (activeTab === "outputs") subtitle.textContent = TEXT.outputsHelp();
    filesTab.setAttribute("aria-selected", activeTab === "files" ? "true" : "false");
    imagesTab.setAttribute("aria-selected", activeTab === "images" ? "true" : "false");
    skillsTab?.setAttribute("aria-selected", activeTab === "skills" ? "true" : "false");
    outputsTab?.setAttribute("aria-selected", activeTab === "outputs" ? "true" : "false");
    filesPanel.hidden = activeTab !== "files";
    imagesPanel.hidden = activeTab !== "images";
    if (skillsPanel) skillsPanel.hidden = activeTab !== "skills";
    if (outputsPanel) outputsPanel.hidden = activeTab !== "outputs";
    if (activeTab === "files") {
      renderFiles();
    } else if (activeTab === "images") {
      renderImages();
    } else if (activeTab === "outputs") {
      setNote(signedIn ? "" : TEXT.outputsLogin());
    }
  }

  function isOpen() {
    return shell.dataset.state === "library";
  }

  function syncVisibility() {
    const active = isOpen();
    view.hidden = !active;
    navButton.setAttribute("aria-current", active ? "page" : "false");
    if (active) render();
    // #9658: run history lives in this view now and follows its visibility.
    window.dispatchEvent(new CustomEvent("padiem:library-visibility", { detail: { open: active } }));
  }

  function closeSidebar() {
    shell.classList.remove("sidebar-open");
    const menu = document.getElementById("mobileMenu");
    if (menu) menu.setAttribute("aria-expanded", "false");
    const scrim = document.getElementById("sidebarScrim");
    if (scrim) scrim.hidden = true;
  }

  function leaveLibrary() {
    // Only the surface state changes, so an in-flight request and the selected
    // model are untouched; the existing chat surface decides its own state.
    const hasMessages = Boolean(messageList && !messageList.hidden && messageList.childElementCount > 0);
    shell.dataset.state = hasMessages ? "chat" : "home";
    syncVisibility();
    window.PadiemChatRouting?.syncRouteHash?.();
  }

  function openLibrary() {
    // Owner decision: a visitor may open the page. loadFiles() still refuses an
    // unauthenticated call, so the view renders its signed-in note instead of rows.
    shell.dataset.state = "library";
    syncVisibility();
    closeSidebar();
    (activeTab === "skills" ? skillsPanel : activeTab === "outputs" ? outputsPanel : filesPanel)?.focus();
    if (activeTab === "skills") void window.PadiemAccountSkills?.openLibrary?.();
    if (activeTab === "outputs") window.dispatchEvent(new CustomEvent("padiem:library-saved-open"));
    // The fragment table belongs to app.js; this screen asks it to publish the
    // destination the state above just chose.
    window.PadiemChatRouting?.syncRouteHash?.();
    if (activeTab === "files" && outcome !== "ready" && !loading) loadFiles();
  }

  // #7782 — the stored content and the project file list both live in the
  // library viewer seam (static/library-file-viewer.js), the one path that
  // reads file content with the server's own owner scope. This surface only
  // hands over the row it already listed; a missing seam is an honest refusal.
  function openStoredFile(file, label) {
    const viewer = window.PadiemChatLibraryFiles;
    if (!viewer || typeof viewer.openFile !== "function") {
      setNote(TEXT.openBlocked());
      return false;
    }
    viewer.openFile({
      id: file.id,
      project_id: file.project_id,
      name: file.name,
      media_type: file.media_type,
      content_chars: Number(file.content_chars) || 0,
      project_name: label,
    });
    return true;
  }

  function openProjectFiles(file) {
    const viewer = window.PadiemChatLibraryFiles;
    if (!viewer || typeof viewer.openProjectFiles !== "function") {
      setNote(TEXT.openBlocked());
      return false;
    }
    const label = typeof file.project_name === "string" && file.project_name
      ? file.project_name
      : TEXT.unnamedProject();
    viewer.openProjectFiles(file.project_id, label);
    return true;
  }

  // Exactly one fetch site for this whole surface: every read is a bounded, owner-scoped
  // page of the canonical project-file route.
  async function fetchPage(url, seq) {
    const response = await fetch(url, {
      headers: { "Accept": "application/json" },
      credentials: "same-origin",
      cache: "no-store",
    });
    if (seq !== generation) return null;
    const data = await response.json().catch(() => null);
    if (!response.ok || !data || !Array.isArray(data.files)) throw new Error("unavailable");
    return data;
  }

  // Appends one page in the server's keyset order. A row already shown is never shown
  // twice; a row the server did not send is never implied. Returning false means this
  // generation was superseded, so no state moves at all.
  async function readPage(after, seq) {
    const query = after === null
      ? `${OWNER_FILES_ENDPOINT}?limit=${OWNER_FILES_PAGE}`
      : `${OWNER_FILES_ENDPOINT}?limit=${OWNER_FILES_PAGE}&cursor=${encodeURIComponent(after)}`;
    const data = await fetchPage(query, seq);
    if (data === null) return false;
    const seen = new Set(rows.map((file) => file.id));
    for (const item of data.files) {
      if (!item || typeof item.id !== "string" || seen.has(item.id)) continue;
      if (typeof item.name !== "string" || typeof item.project_id !== "string") continue;
      seen.add(item.id);
      rows.push(item);
    }
    hasMore = data.has_more === true;
    cursor = typeof data.next_cursor === "string" ? data.next_cursor : null;
    return true;
  }

  async function loadFiles() {
    if (!signedIn || loading) return;
    const seq = ++generation;
    loading = true;
    outcome = "idle";
    rows = [];
    cursor = null;
    hasMore = false;
    partialFailure = false;
    complete = false;
    render();
    try {
      if (!projectFilesReady) {
        outcome = "storage-off";
        return;
      }
      if (!(await readPage(null, seq))) return;
      outcome = "ready";
      complete = !hasMore && !partialFailure;
    } catch (_) {
      if (seq !== generation) return;
      outcome = "error";
    } finally {
      if (seq === generation) {
        loading = false;
            if (isOpen() && activeTab === "files") render();
      }
    }
  }

  // Walking back through the same keyset is a continuation of one read, not a new
  // intent: it keeps the current generation, so a session flip mid-page still discards
  // the result instead of appending another account's rows. A failed page keeps what is
  // already shown and marks the listing not complete — never "all files loaded".
  async function loadMore() {
    if (!signedIn || loading || loadingMore || !hasMore || typeof cursor !== "string") return;
    const seq = generation;
    loadingMore = true;
    if (isOpen() && activeTab === "files") render();
    try {
      if (!(await readPage(cursor, seq)) || seq !== generation) return;
      // A successful retry covers the previously failed page; do not retain an
      // obsolete partial-warning after the walk recovers.
      partialFailure = false;
      complete = !hasMore;
    } catch (_) {
      if (seq === generation) {
        partialFailure = true;
        complete = false;
      }
    } finally {
      loadingMore = false;
      if (seq === generation && isOpen() && activeTab === "files") render();
    }
  }

  // Entry availability follows the canonical capability projection, so it
  // re-checks when that projection changes — never on a timer.
  // The stable identity of the signed-in account, never the visible name alone:
  // two accounts may share a display name. product-capabilities.js publishes the
  // status payload's unique account key, and older/curated projections may still
  // carry the user object itself, so accept both shapes.
  function ownerKeyOf(projection) {
    if (!projection || typeof projection !== "object") return "";
    for (const name of ["ownerKey", "userId", "user_id", "ownerId", "accountId"]) {
      const value = projection[name];
      if (typeof value === "string" && value) return value;
    }
    const user = projection.user && typeof projection.user === "object" ? projection.user : null;
    if (user) {
      for (const name of ["id", "user_id", "email"]) {
        const value = user[name];
        if (typeof value === "string" && value) return value;
      }
    }
    return typeof projection.displayName === "string" ? projection.displayName : "";
  }

  function applyAuthState(auth) {
    const nextSignedIn = Boolean(auth && auth.loaded === true && auth.authenticated === true);
    const nextProjectFilesReady = Boolean(auth && auth.projectFilesReady === true);
    const nextProjection = auth && typeof auth === "object" ? auth : null;
    const previousProjection = lastAuthProjection;
    lastAuthProjection = nextProjection;
    signedIn = nextSignedIn;
    projectFilesReady = nextProjectFilesReady;
    // #7164: the reload trigger is the SESSION signature (signed-in, storage,
    // and the owner key) — not object identity. Every background auth refresh
    // mints a new frozen projection with the same booleans, and reloading on
    // identity alone re-fetched page 1 every few seconds and flickered the list
    // while the user was reading it. A direct account switch still crosses here:
    // the owner key changes with the session even when every boolean does not.
    const ownerKey = ownerKeyOf(nextProjection);
    // A signed-in projection that carries no owner identity at all cannot prove
    // the rows belong to the same account, so each new projection is still a
    // boundary (fail closed). Named/identified refreshes keep one signature.
    const unidentifiableOwner = nextSignedIn && ownerKey === "";
    const signature = `${nextSignedIn}/${nextProjectFilesReady}/${ownerKey}`;
    const changed = signature !== authSignature
      || (unidentifiableOwner && nextProjection !== previousProjection);
    authSignature = signature;
    if (!changed) return;
    // Login as well as logout crosses here, so a new account can never inherit
    // the previous owner's rendered rows. invalidate() empties the rows before
    // the fresh owner-scoped request below.
    if (changed) {
      invalidate();
      window.PadiemAccountSkills?.reset?.();
    }
    if (!signedIn && isOpen()) leaveLibrary();
    // The sidebar no longer lists recent project files, so a signed-in
    // projection must not spend a first-screen read on a page nobody opened.
    if (isOpen()) {
      render();
      if (changed && signedIn && activeTab === "files") loadFiles();
      if (changed && signedIn && activeTab === "skills") void window.PadiemAccountSkills?.openLibrary?.();
      if (changed && signedIn && activeTab === "outputs") window.dispatchEvent(new CustomEvent("padiem:library-saved-open"));
    }
  }

  function readCapabilityAuth() {
    const api = window.PadiemProductCapabilities;
    if (!api || typeof api.get !== "function") return null;
    try {
      const state = api.get();
      return state && state.auth ? state.auth : null;
    } catch (_) {
      return null;
    }
  }

  function selectTab(next) {
    if (activeTab === next) return;
    invalidate();
    activeTab = next;
    render();
    if (next === "files") loadFiles();
    if (next === "skills") void window.PadiemAccountSkills?.openLibrary?.();
    if (next === "outputs") window.dispatchEvent(new CustomEvent("padiem:library-saved-open"));
  }

  filesTab.addEventListener("click", () => selectTab("files"));
  imagesTab.addEventListener("click", () => selectTab("images"));
  skillsTab?.addEventListener("click", () => selectTab("skills"));
  outputsTab?.addEventListener("click", () => selectTab("outputs"));
  navButton.addEventListener("click", openLibrary);
  // 11-03 audit: a shared #padiem-library link opens this screen. app.js owns
  // the fragment table and publishes the request; the entry and its open path
  // stay in this module.
  window.addEventListener("padiem:route-restore", (event) => {
    if (event && event.detail && event.detail.hash === "#padiem-library") navButton.click();
  });
  closeButton.addEventListener("click", leaveLibrary);

  window.addEventListener("padiem:capabilitychange", (event) => {
    const auth = event && event.detail ? event.detail.auth : null;
    applyAuthState(auth || readCapabilityAuth());
  });

  window.addEventListener("padiem:localechange", () => {
    if (isOpen()) render();
  });

  // Any other path that leaves the Library surface (new chat, Claw, Calendar,
  // opening a conversation) hides this view without importing this module.
  if (typeof MutationObserver === "function") {
    new MutationObserver(syncVisibility).observe(shell, {
      attributes: true,
      attributeFilter: ["data-state"],
    });
  }

  function applySession(session) {
    if (!session) return;
    applyAuthState({
      loaded: true,
      authenticated: session.authenticated === true,
      projectFilesReady: session.storage === true,
      ownerKey: session.ownerKey,
      displayName: session.displayName,
    });
  }

  // Use the same signature for status events and capability refreshes, so
  // one owner transition clears rows once and identical refreshes do not load.
  window.addEventListener("padiem:auth-state", (event) => {
    applySession(window.PadiemAuthSession?.get() || event.detail);
  });
  const session = window.PadiemAuthSession?.get();
  if (session) applySession(session);
  else applyAuthState(readCapabilityAuth());
  syncVisibility();

  window.PadiemChatLibrary = Object.freeze({
    isOpen,
    getOutcome: () => outcome,
    getRowCount: () => rows.length,
    hasMore: () => hasMore,
    isComplete: () => complete,
    hasPartialFailure: () => partialFailure,
    isLoadingMore: () => loadingMore,
  });
})();
