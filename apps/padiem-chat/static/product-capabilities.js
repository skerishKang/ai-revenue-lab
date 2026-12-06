(() => {
  "use strict";

  const nativeFetch = window.fetch.bind(window);
  // #sidebarSearchButton (conversation search) intentionally has no script
  // wiring here: it must never toggle web-search mode or the center web card.
  const loginButton = document.getElementById("loginButton");
  const accountName = document.getElementById("accountName");
  const accountContainer = document.querySelector(".sidebar-account");
  const projectsNavButton = document.getElementById("projectsNavButton");
  const modePill = document.querySelector(".model-pill");
  const modeHost = document.querySelector(".composer-tools");

  const SESSION_STATES = new Set(["unavailable", "guest", "signed_in", "expired"]);
  const EMPTY_DEPLOYMENT = Object.freeze({
    loaded: false,
    webSearch: false,
    deepResearch: false,
    auth: false,
    projects: false,
    projectFiles: false,
    savedOutputs: false,
  });
  const EMPTY_AUTH = Object.freeze({
    loaded: false,
    ready: false,
    authenticated: false,
    historyReady: false,
    projectFilesReady: false,
    sessionState: "unavailable",
    displayName: "",
    // #7164: the stable account key the Library uses to tell one owner from
    // another when a direct account switch keeps every boolean identical.
    // Presentation only: every read is still owner-scoped on the server.
    ownerKey: "",
    memberGrade: "free",
    // #5479: true while the status endpoint has not answered yet. A request
    // that produced no answer at all sets it to false, which is a different
    // situation and gets its own session state.
    statusReachable: true,
  });
  // #5479: the status request produced no answer. This is not "not read yet"
  // and not the server's own "unavailable".
  const UNREACHABLE_AUTH = Object.freeze({
    ...EMPTY_AUTH,
    sessionState: "unreachable",
    statusReachable: false,
  });

  const TIER_ORDER = Object.freeze(["free", "plus", "pro", "max"]);
  function availableTiers() {
    const current = auth.memberGrade;
    const index = TIER_ORDER.indexOf(current);
    return TIER_ORDER.slice(0, index < 0 ? 1 : index + 1);
  }
  function tierStatus(tier) {
    // System failure: auth loaded but not ready → unavailable for all.
    if (auth.loaded && !auth.ready) return "unavailable";
    return availableTiers().includes(tier) ? "available" : "upgrade";
  }

  const TIER_COPY = Object.freeze({
    ko: Object.freeze({
      label: "AI 등급",
      title: "모델 선택",
      description: "등급이 높을수록 더 고급 모델을 사용할 수 있습니다.",
      truth: "더 높은 등급의 모델을 사용하려면 업그레이드가 필요합니다.",
      available: "사용 가능",
      unavailable: "사용 불가",
      upgrade: "업그레이드",
      adminNote: "관리자 전용 모델로 호출합니다.",
      free: "Padiem Free",
      plus: "Padiem Plus",
      pro: "Padiem Pro",
      max: "Padiem Max",
      admin: "Padiem 관리자",
    }),
    en: Object.freeze({
      label: "AI tier",
      title: "Choose model",
      description: "Higher tiers unlock more advanced models.",
      truth: "Upgrade is required to use higher-tier models.",
      available: "Available",
      unavailable: "Unavailable",
      upgrade: "Upgrade",
      adminNote: "Calls the admin-only model.",
      free: "Padiem Free",
      plus: "Padiem Plus",
      pro: "Padiem Pro",
      max: "Padiem Max",
      admin: "Padiem Admin",
    }),
  });

  // Existing tier picker derives its availability only from server-verified membership.
  const TIER_LIST = Object.freeze(["free", "plus", "pro", "max"]);

  let selectedTier = "free";
  // #9500: until the server's own answers settle this account's tier, the pill
  // draws a neutral, width-stable placeholder instead of a tier name. The
  // browser's boot default is not a fact about the account, so writing it on
  // the button made every signed-in reload flash the wrong grade first. The
  // server stays the only authority (#5222): nothing is remembered locally and
  // drawn ahead of the answers, and the placeholder is the fail-closed side -
  // a late or failed verification draws the best server-verified value at the
  // deadline below, never an unverified higher tier.
  let tierLabelVerified = false;
  let tierVerifyDeadlineTimer = null;
  const TIER_VERIFY_DEADLINE_MS = 8000;
  // Administrator entry visibility is proven per session by the server-side
  // global model admin gate; it is never derived from a username or grade.
  let adminAvailable = false;
  // #5222: "adminVerified" means the server PROVED this account is (not) an
  // administrator. A probe that could not complete stays unverified, so a
  // temporary failure is never cached as a denial and never destroys the
  // account's stored preference.
  let adminVerified = false;
  let adminProbeInFlight = null;
  let adminProbeAt = 0;
  const ADMIN_PROBE_TTL_MS = 60000;
  // A probe that could not complete is cached only briefly and retried soon,
  // so a temporary failure never pins the administrator lane as a denial.
  const ADMIN_PROBE_UNVERIFIED_TTL_MS = 2000;
  const ADMIN_PROBE_RETRY_MS = 5000;
  let adminProbeRetryTimer = null;
  // #5222: the account's last explicitly selected tier. It lives on the server
  // under the signed session's own account, so the browser never names the
  // account and one account can never inherit another account's selection.
  const MODEL_SELECTION_PATH = "/api/account/model-selection";
  let accountSelection = null;
  // Monotonic auth generation: a response that belongs to an older session is
  // never applied to the current one.
  let authEpoch = 0;
  // Monotonic explicit-choice sequence: a server read that started before the
  // user's own choice must never undo that choice.
  let selectionWriteSeq = 0;

  // PADIEM Custom (BYOK) is a customer-owned provider key lane. It is a
  // separate selection from the PADIEM-provided tiers, never derived from a
  // member grade, and only the server-returned last four key characters are
  // ever rendered. The raw key is written once and never read back.
  const CUSTOM_COPY = Object.freeze({
    ko: Object.freeze({
      heading: "내 API 키",
      description: "내 키로 답변을 받아요. Padiem이 제공하는 모델과는 따로 골라 쓸 수 있어요.",
      option: "Padiem Custom",
      optionHint: "내 키로 답변 받기",
      modelLabel: "모델",
      stateReady: "사용 가능",
      stateKey: "키 필요",
      stateLogin: "로그인 필요",
      stateExpired: "세션 만료",
      stateUnavailable: "사용 불가",
      stateLoading: "확인 중",
      keyLabel: "API 키",
      keyPlaceholder: "API 키를 입력하세요 (16자 이상)",
      keyHint: "키 원문은 저장 후 다시 표시되지 않으며, Padiem 서버에 암호화되어 보관됩니다.",
      register: "등록",
      registering: "등록 중…",
      registered: "등록됨 · 사용 가능",
      selectPlaceholder: "선택하세요",
      advancedSummary: "고급 · 직접 설정하기",
      detectFailed: "키를 자동으로 알아내지 못했어요. '직접 설정하기'에서 골라 주세요.",
      remove: "삭제",
      deleteBusy: "삭제 중…",
      deleted: "API 키를 삭제했습니다.",
      deleteNoop: "삭제할 키가 없습니다.",
      deleteConfirm: "저장된 API 키를 삭제할까요? 삭제하면 Padiem Custom을 사용할 수 없습니다.",
      loginNeeded: "로그인 후 Padiem Custom을 사용할 수 있습니다.",
      authExpired: "로그인이 만료되었습니다. 다시 로그인한 뒤 키를 저장해 주세요.",
      unavailable: "Padiem Custom을 현재 사용할 수 없습니다.",
      checkFailed: "Padiem Custom 자격증명 상태를 확인하지 못했습니다.",
      retry: "다시 확인",
      keyLength: "API 키는 공백 없이 16자 이상 512자 이하여야 합니다.",
      saveFailed: "API 키를 저장하지 못했습니다.",
      deleteFailed: "API 키를 삭제하지 못했습니다.",
      providerLabel: "공급사",
      modelPlaceholder: "공급사 모델 ID를 입력하세요",
      modelRequired: "모델 ID를 먼저 선택하거나 입력해 주세요.",
      reasoningLabel: "추론 강도",
      reasoningHint: "모델이 받지 않으면 오류로 알려 드립니다. 기본은 값을 보내지 않습니다.",
      reasoningDefault: "기본",
      reasoningMinimal: "최소",
      reasoningLow: "낮음",
      reasoningMedium: "중간",
      reasoningHigh: "높음",
      loadModels: "모델 목록 불러오기",
      loadingModels: "모델 목록 확인 중…",
      modelsLoaded: "사용할 수 있는 모델을 불러왔습니다.",
      modelsFailed: "모델 목록을 불러오지 못했습니다.",
      endpointLabel: "API 엔드포인트 (선택)",
      endpointPlaceholder: "https://<your-endpoint>/v1",
      endpointHint: "비워 두면 공급사 기본 주소를 사용합니다. 공개 HTTPS 주소만 저장됩니다.",
      test: "연결 테스트",
      testing: "확인 중…",
      testOk: "키가 잘 연결되었습니다.",
      testFailed: "공급사 연결을 확인하지 못했습니다.",
      keyRequired: "API 키를 저장한 뒤 Padiem Custom을 선택할 수 있습니다.",
    }),
    en: Object.freeze({
      heading: "My API key",
      description: "Get answers with your own key. Choose it separately from the models Padiem provides.",
      option: "Padiem Custom",
      optionHint: "Get answers with my key",
      modelLabel: "Model",
      stateReady: "Available",
      stateKey: "Key required",
      stateLogin: "Sign-in required",
      stateExpired: "Session expired",
      stateUnavailable: "Unavailable",
      stateLoading: "Checking",
      keyLabel: "API key",
      keyPlaceholder: "Enter your API key (16+ characters)",
      keyHint: "The raw key is shown once and never again; it is stored encrypted on the Padiem server.",
      register: "Register",
      registering: "Registering…",
      registered: "Registered · ready to use",
      selectPlaceholder: "Select",
      advancedSummary: "Advanced · set it up manually",
      detectFailed: "We couldn't recognize the key automatically. Choose it under 'Advanced'.",
      remove: "Delete",
      deleteBusy: "Deleting…",
      deleted: "API key deleted.",
      deleteNoop: "There was no key to delete.",
      deleteConfirm: "Delete the stored API key? Padiem Custom will stop working until you register another key.",
      loginNeeded: "Sign in to use Padiem Custom.",
      authExpired: "Your session expired. Sign in again before saving a key.",
      unavailable: "Padiem Custom is currently unavailable.",
      checkFailed: "Could not verify the Padiem Custom credential status.",
      retry: "Check again",
      keyLength: "An API key must be 16 to 512 characters with no spaces.",
      saveFailed: "Could not save the API key.",
      deleteFailed: "Could not delete the API key.",
      providerLabel: "Provider",
      modelPlaceholder: "Enter the provider model ID",
      modelRequired: "Choose or enter a model ID first.",
      reasoningLabel: "Reasoning effort",
      reasoningHint: "If the model rejects it, you get a clear error. Default sends no value.",
      reasoningDefault: "Default",
      reasoningMinimal: "Minimal",
      reasoningLow: "Low",
      reasoningMedium: "Medium",
      reasoningHigh: "High",
      loadModels: "Load model list",
      loadingModels: "Checking model list…",
      modelsLoaded: "Available models loaded.",
      modelsFailed: "Could not load the provider model list.",
      endpointLabel: "API endpoint (optional)",
      endpointPlaceholder: "https://<your-endpoint>/v1",
      endpointHint: "Leave empty to use the provider's default address. Only public HTTPS addresses are stored.",
      test: "Test connection",
      testing: "Checking…",
      testOk: "Your key is connected.",
      testFailed: "Could not verify the provider connection.",
      keyRequired: "Save an API key before selecting Padiem Custom.",
    }),
  });

  let autoKeyInput = null;
  let autoRegisterButton = null, customAdvanced = null;
  let autoDetection = null, autoSequence = 0;
  let customSelection = null;
  let customViaEngine = false;
  let customProviders = [];
  let customCredentials = [];
  let customLoadState = "idle";
  let customLoadError = "";
  let customMutation = null;
  let customRequestSeq = 0;
  let customAuthRefreshAt = 0;
  let customFocusPending = false;
  let customMessageText = "";
  let customMessageState = "info";
  let customProviderId = null;
  // #5824: true only after the user picked a provider in the advanced section.
  let customProviderChosen = false;
  let customProviderSignature = "";
  let customModelValue = "";
  let customModelOptions = [];
  let customModelState = "idle";
  let customModelSeq = 0;
  let customTestState = "idle";
  let customOption = null;
  let customOptionTitle = null;
  let customOptionModel = null;
  let customOptionState = null;
  let customHeadingEl = null;
  let customDescriptionEl = null;
  let customKeyLabelEl = null;
  let customKeyHintEl = null;
  let customPanel = null;
  let customStatusEl = null;
  let customGuestNote = null;
  let customDeleteButton = null;
  let customMessageEl = null;
  let customRetryButton = null;
  let customProviderLabelEl = null;
  let customProviderSelect = null;
  let customModelLabelEl = null;
  let customModelSelect = null;
  let customModelInput = null;
  let customModelDatalist = null;
  let customModelListButton = null;
  let customEndpointLabelEl = null;
  let customEndpointInput = null;
  let customEndpointHintEl = null;
  let customReasoningLabelEl = null;
  let customReasoningSelect = null;
  let customReasoningHintEl = null;
  let customTestButton = null;

  const ACCOUNT_COPY = Object.freeze({
    ko: Object.freeze({
      guest: "게스트",
      signedIn: "로그인됨",
      expired: "세션 만료",
      login: "로그인",
      logout: "로그아웃",
      signInAgain: "다시 로그인",
      loginTitle: "Google 계정으로 로그인합니다",
      logoutTitle: "현재 계정에서 로그아웃합니다",
      expiredTitle: "세션이 만료되었습니다. 다시 로그인합니다",
      unavailableTitle: "로그인 기능이 설정되지 않았습니다",
      unreachableTitle: "로그인 상태를 확인하지 못했습니다. 다시 시도해 주세요",
    }),
    en: Object.freeze({
      guest: "Guest",
      signedIn: "Signed in",
      expired: "Session expired",
      login: "Sign in",
      logout: "Sign out",
      signInAgain: "Sign in again",
      loginTitle: "Sign in with your Google account",
      logoutTitle: "Sign out of the current account",
      expiredTitle: "Your session expired. Sign in again",
      unavailableTitle: "Login is not configured",
      unreachableTitle: "Could not verify your sign-in status. Please try again",
    }),
  });

  let deployment = EMPTY_DEPLOYMENT;
  let auth = EMPTY_AUTH;
  let authRefreshQueued = false;
  let authRefreshTail = Promise.resolve();
  // #7073: one screen load must not read the same session several times. The
  // boot read, the auth-state re-read and the pageshow re-read used to queue
  // behind each other even when they asked the server for the very same
  // session. refreshAuth is now a single-flight: a caller that arrives while
  // a read is in flight shares its promise, and a caller that arrives just
  // after the same session was answered reuses it inside a short window
  // (the #7086 sharing pattern, cf. PAIRINGS_READ_WINDOW_MS in
  // pc-connect-flow.js). Session signals a server answer pushed (401/403)
  // pass {force} so the window can never mask them, and {background}
  // refreshes (window focus, login-button mismatch) keep their re-read so
  // expiry detection stands. The session key never crosses accounts: a
  // different owner or a different authenticated state is never answered
  // from the window.
  let authReadInFlight = null;
  let authReadAt = 0;
  let authReadKey = "";
  const AUTH_READ_SHARED_WINDOW_MS = 10000;
  // #5554: the tier restore of the CURRENT auth generation. The outgoing
  // request waits for this one, not for every refresh that was queued after it
  // (a window focus queues one), so a background refresh can no longer hold a
  // user's message in the composer.
  let tierRestoreTail = null;
  let modePanel = null;
  let accountAvatar = null;

  function bool(value) {
    return value === true;
  }

  function text(value, max = 80) {
    return typeof value === "string" ? value.trim().slice(0, max) : "";
  }

  function setText(element, value) {
    if (element && element.textContent !== value) element.textContent = value;
  }

  // #9500: one measured width covers every tier name and the verifying
  // placeholder alike, so the pill's box never changes while the first screen
  // settles and the composer does not shift (CLS). A document without layout
  // (the behaviour harness) keeps today's natural width.
  let tierLabelReservePx = 0;
  let tierLabelReserveKey = "";

  function tierLabelReserveWidth(copy) {
    if (!modePill) return 0;
    const names = TIER_LIST.map((tier) => copy[tier])
      .filter((name) => typeof name === "string" && name);
    if (typeof copy.admin === "string" && copy.admin) names.push(copy.admin);
    const key = names.join("\u0000");
    if (key === tierLabelReserveKey) return tierLabelReservePx;
    const label = modePill.querySelector("span:last-child");
    if (!label || typeof label.getBoundingClientRect !== "function") return tierLabelReservePx;
    const previous = label.textContent;
    let widest = 0;
    names.forEach((name) => {
      label.textContent = name;
      const width = label.getBoundingClientRect().width;
      if (typeof width === "number" && width > widest) widest = width;
    });
    label.textContent = previous;
    if (widest > 0) {
      tierLabelReserveKey = key;
      tierLabelReservePx = Math.ceil(widest);
    }
    return tierLabelReservePx;
  }

  function settleTierLabel() {
    if (tierLabelVerified) return;
    tierLabelVerified = true;
    if (tierVerifyDeadlineTimer !== null) {
      window.clearTimeout(tierVerifyDeadlineTimer);
      tierVerifyDeadlineTimer = null;
    }
    // The one draw the verified account gets: the label goes from the neutral
    // placeholder straight to the server-verified tier, with no tier name in
    // between.
    syncModeCopy();
  }

  function scheduleTierVerifyDeadline() {
    // A verification that never answers cannot hold the placeholder forever:
    // at the deadline the pill draws the best server-verified value so far,
    // which for a browser the server has not answered at all is the guest
    // default it shows today.
    if (tierVerifyDeadlineTimer !== null) return;
    tierVerifyDeadlineTimer = window.setTimeout(() => {
      tierVerifyDeadlineTimer = null;
      settleTierLabel();
    }, TIER_VERIFY_DEADLINE_MS);
  }

  function projectDeployment(data) {
    if (!data || typeof data !== "object" || Array.isArray(data)) return EMPTY_DEPLOYMENT;
    return Object.freeze({
      loaded: true,
      webSearch: bool(data.web_tools_ready),
      deepResearch: bool(data.deep_research_ready),
      auth: bool(data.auth_configured) && bool(data.history_store_bound),
      projects: bool(data.projects_code_ready),
      projectFiles: bool(data.project_files_code_ready) && bool(data.project_file_store_bound),
      savedOutputs: bool(data.saved_outputs_code_ready) && bool(data.saved_output_store_bound),
    });
  }

  function projectAuth(data) {
    if (!data || typeof data !== "object" || Array.isArray(data)) return EMPTY_AUTH;
    const ready = bool(data.ready);
    const authenticated = ready && bool(data.authenticated);
    let sessionState = SESSION_STATES.has(data.session_state) ? data.session_state : "guest";
    if (!ready) sessionState = "unavailable";
    else if (authenticated) sessionState = "signed_in";
    else if (sessionState === "signed_in") sessionState = "guest";
    const displayName = authenticated && data.user && typeof data.user === "object"
      ? text(data.user.name)
      : "";
    // #7164: two accounts can share a display name, so the Library's session
    // signature needs the account itself. The status payload carries the
    // signed-in user's email (history.py UserProfile.public_dict) and nothing
    // else unique; it stays in memory and is never an access authority.
    const ownerKey = authenticated && data.user && typeof data.user === "object"
      ? text(data.user.email, 160)
      : "";
    return Object.freeze({
      loaded: true,
      ready,
      authenticated,
      historyReady: bool(data.history_ready),
      projectFilesReady: bool(data.project_files_ready),
      sessionState,
      displayName,
      ownerKey,
      memberGrade: authenticated && TIER_ORDER.includes(data.member_grade) ? data.member_grade : "free",
      uiLimits: authenticated && data.ui_limits && typeof data.ui_limits === "object"
        ? Object.freeze({ ...data.ui_limits }) : null,
      statusReachable: true,
    });
  }

  function publicState() {
    return Object.freeze({ deployment, auth });
  }

  function dispatch() {
    window.dispatchEvent(new CustomEvent("padiem:capabilitychange", { detail: publicState() }));
  }

  function setHidden(element, hidden) {
    if (element) element.hidden = Boolean(hidden);
  }


  function currentAccountCopy() {
    return ACCOUNT_COPY[document.documentElement.lang === "en" ? "en" : "ko"];
  }

  function expectedAccountActionText() {
    const copy = currentAccountCopy();
    if (auth.sessionState === "signed_in") return copy.logout;
    if (auth.sessionState === "expired") return copy.signInAgain;
    return copy.login;
  }

  // locale.js localizes the same button and runs after every capabilitychange,
  // so its copy is a legitimate presentation and must not look like a foreign
  // mutation to the observer below.
  function localeAccountActionText() {
    const locale = window.__padiemLocale;
    if (!locale || typeof locale.text !== "function") return "";
    const key = auth.sessionState === "signed_in"
      ? "logout"
      : auth.sessionState === "expired" ? "sign-in-again" : "login";
    try {
      return text(locale.text(key), 40);
    } catch (_) {
      return "";
    }
  }

  function expectedAccountNameText() {
    const copy = currentAccountCopy();
    if (auth.sessionState === "signed_in") return auth.displayName || copy.signedIn;
    if (auth.sessionState === "expired") return copy.expired;
    if (auth.sessionState === "guest") return copy.guest;
    return "";
  }

  function ensureAccountAvatar() {
    if (!accountContainer || accountAvatar) return accountAvatar;
    accountAvatar = document.createElement("span");
    accountAvatar.className = "account-avatar";
    accountAvatar.setAttribute("aria-hidden", "true");
    if (accountName) accountContainer.insertBefore(accountAvatar, accountName);
    else accountContainer.prepend(accountAvatar);
    return accountAvatar;
  }

  function sessionStateForPresentation() {
    // #5479: three different situations, three different session states.
    // "pending" is "not read yet", "unavailable" is the server's own word for a
    // session store that is not ready, and "unreachable" is a status request
    // that produced no answer at all.
    if (auth.loaded) return auth.sessionState;
    return auth.statusReachable === false ? "unreachable" : "pending";
  }

  function firstPaintSignedInHint() {
    // #7459: the boolean hint comes from auth-session.js, which owns the only
    // stored flag. This projection keeps no identity of its own.
    try {
      const store = window.PadiemAuthSession;
      return Boolean(store && typeof store.lastKnownAuthenticated === "function" && store.lastKnownAuthenticated());
    } catch (_) {
      return false;
    }
  }

  function sessionPresentation(state) {
    // The same rule app.js applies, so the two projections cannot drift apart.
    const shared = typeof window.PadiemSessionPresentation === "function"
      ? window.PadiemSessionPresentation(state)
      : {
        accountHidden: state === "pending" || state === "unavailable",
        loginHidden: state === "pending" || state === "unavailable" || state === "signed_in",
        loginDisabled: state === "pending" || state === "unavailable",
        accountNameHidden: state !== "guest" && state !== "expired" && state !== "signed_in",
      };
    // #7459: "not read yet" keeps the account row visible with a neutral
    // placeholder. Neither the login button nor an unconfirmed initial is
    // drawn, so a signed-in browser never flashes a guest sign-in entry.
    if (state === "pending") {
      return { accountHidden: false, loginHidden: true, loginDisabled: true, accountNameHidden: true };
    }
    return shared;
  }

  function syncAccountPresentation() {
    if (!loginButton || !accountContainer) return;
    const copy = currentAccountCopy();
    const state = sessionStateForPresentation();
    const available = auth.loaded && auth.ready && state !== "unavailable";
    const shared = sessionPresentation(state);
    const pending = state === "pending";
    const signedInHint = pending && firstPaintSignedInHint();
    accountContainer.dataset.accountHint = signedInHint ? "signed_in" : "";
    const pendingLogin = document.getElementById("loginPending");
    if (pendingLogin) pendingLogin.hidden = !pending || signedInHint;
    accountContainer.dataset.accountState = state;
    accountContainer.hidden = shared.accountHidden;
    // #5560: the sign-out entry moved into Settings > Account. The sidebar
    // keeps the sign-in affordance for a guest or an expired session, and the
    // signed-in profile (name and avatar) is the one-step Settings entry.
    // The button element and its text stay: the auth projection and the
    // outputs feature read them as the session signal.
    // #5479: an unknown session state keeps the sign-in entry point reachable.
    loginButton.hidden = shared.loginHidden;
    loginButton.removeAttribute("aria-busy");
    loginButton.disabled = shared.loginDisabled;
    loginButton.setAttribute("aria-disabled", shared.loginDisabled ? "true" : "false");

    if (!available) {
      if (accountName) {
        accountName.hidden = signedInHint ? false : shared.accountNameHidden;
        setText(accountName, "");
      }
      if (accountAvatar) accountAvatar.hidden = !signedInHint;
      setText(loginButton, copy.login);
      loginButton.title = state === "unreachable"
        ? copy.unreachableTitle
        : state === "unavailable" ? copy.unavailableTitle : copy.loginTitle;
      return;
    }

    const avatar = ensureAccountAvatar();
    avatar.hidden = false;
    if (state === "signed_in") {
      const visibleName = auth.displayName || copy.signedIn;
      setText(accountName, visibleName);
      accountName.hidden = false;
      setText(avatar, visibleName.charAt(0).toUpperCase() || "P");
      setText(loginButton, copy.logout);
      loginButton.title = copy.logoutTitle;
      return;
    }
    if (state === "expired") {
      setText(accountName, copy.expired);
      accountName.hidden = false;
      setText(avatar, "!");
      setText(loginButton, copy.signInAgain);
      loginButton.title = copy.expiredTitle;
      return;
    }
    setText(accountName, copy.guest);
    accountName.hidden = false;
    setText(avatar, document.documentElement.lang === "en" ? "G" : "게");
    setText(loginButton, copy.login);
    loginButton.title = copy.loginTitle;
  }

  function accountPresentationMatchesTrustedState() {
    if (!loginButton || !accountContainer) return true;
    const state = sessionStateForPresentation();
    const available = auth.loaded && auth.ready && state !== "unavailable";
    const shared = sessionPresentation(state);
    if (accountContainer.hidden !== shared.accountHidden || loginButton.hidden !== shared.loginHidden) return false;
    if (!available) {
      if (!accountName) return true;
      return accountName.hidden && accountName.textContent.trim() === "";
    }
    if (loginButton.textContent.trim() !== expectedAccountActionText()) return false;
    if (accountContainer.dataset.accountState !== state) return false;
    if (accountName && (accountName.hidden || accountName.textContent.trim() !== expectedAccountNameText())) return false;
    return true;
  }

  function syncAccountVisibility() {
    const authAvailable = auth.loaded && auth.ready && auth.sessionState !== "unavailable";
    const projectsAvailable = deployment.loaded
      && deployment.projects
      && authAvailable
      && auth.authenticated
      && auth.historyReady;
    syncAccountPresentation();
    setHidden(projectsNavButton, !projectsAvailable);
  }

  function syncAll() {
    syncAccountVisibility();
    dispatch();
  }

  function currentModeCopy() {
    return TIER_COPY[document.documentElement.lang === "en" ? "en" : "ko"];
  }

  function ensureModeStyles() {
    if (document.querySelector('link[data-b62-mode-styles="true"]')) return;
    const link = document.createElement("link");
    link.rel = "stylesheet";
    link.href = "./mode-presentation.css";
    link.dataset.b62ModeStyles = "true";
    document.head.appendChild(link);
  }

  function commitTier(tier, { force = false, keepCustom = false } = {}) {
    if (!force && selectedTier === tier) return false;
    selectedTier = tier;
    // #5222: restoring the account's own tier never cancels the customer's
    // separate PADIEM Custom (BYOK) selection.
    if (!keepCustom) customSelection = null;
    syncModeCopy();
    window.dispatchEvent(new CustomEvent("padiem:tierchange", { detail: { tier } }));
    return true;
  }

  function selectTier(tier) {
    if (tier === "admin") {
      if (!adminAvailable) return false;
      commitTier(tier, { force: true });
      return true;
    }
    if (!availableTiers().includes(tier)) return false;
    commitTier(tier, { force: true });
    return true;
  }

  // #5222: the tier this account may actually use right now, highest first.
  // The server-verified member grade is the ceiling, not a floor: the user may
  // still pick any lower tier. The administrator lane is the default only
  // once the server has verified it, so an unverified probe never presents it
  // as executable.
  function highestAvailableTier() {
    if (adminAvailable && adminVerified) return "admin";
    const tiers = availableTiers();
    return tiers.length ? tiers[tiers.length - 1] : "free";
  }

  // #5222: an explicit user choice replaces the account's stored preference.
  // Restoring the account's own preference never writes one back.
  async function persistAccountSelection(tier) {
    if (!auth.authenticated) return false;
    const ticket = authEpoch;
    selectionWriteSeq += 1;
    try {
      const response = await nativeFetch(MODEL_SELECTION_PATH, {
        method: "PUT",
        headers: { "Content-Type": "application/json", "Accept": "application/json" },
        cache: "no-store",
        credentials: "same-origin",
        body: JSON.stringify({ tier }),
      });
      if (ticket !== authEpoch) return false;
      if (response.status === 403) {
        // The server refused this tier for this account. The central policy
        // wins: re-read the authoritative state instead of keeping a tier the
        // account may not use.
        void refreshAuth({ force: true });
        return false;
      }
      if (!response.ok) return false;
      const data = await response.json().catch(() => null);
      if (ticket !== authEpoch) return false;
      if (data && data.ok === true) {
        accountSelection = data.selection && typeof data.selection === "object"
          ? data.selection
          : null;
      }
      return true;
    } catch (_) {
      // A transient write failure never clears the stored preference; the next
      // successful read still returns the account's own last choice.
      return false;
    }
  }

  function applyAccountSelection(payload) {
    const restorable = payload && typeof payload.restorable_tier === "string"
      ? payload.restorable_tier
      : "";
    // #5222: with no usable stored preference the account keeps the tier it
    // really has, instead of falling back to the Free tier. An administrator
    // therefore lands on the administrator lane, and a Max member on Max.
    let next = highestAvailableTier();
    if (restorable === "admin") {
      // The administrator lane is executable only after the server verified
      // this account; an unverified probe never presents it as usable.
      if (adminAvailable && adminVerified) next = "admin";
    } else if (restorable && availableTiers().includes(restorable)) {
      next = restorable;
    }
    commitTier(next, { keepCustom: true });
  }

  async function fetchAccountSelection(epoch) {
    const ticket = epoch === undefined ? authEpoch : epoch;
    // A read that started before an explicit user choice must never undo it.
    const writeTicket = selectionWriteSeq;
    try {
      const response = await nativeFetch(MODEL_SELECTION_PATH, {
        headers: { "Accept": "application/json" },
        cache: "no-store",
        credentials: "same-origin",
      });
      if (ticket !== authEpoch || writeTicket !== selectionWriteSeq) return null;
      if (!response.ok) return null;
      const data = await response.json().catch(() => null);
      if (ticket !== authEpoch || writeTicket !== selectionWriteSeq) return null;
      if (!data || data.ok !== true) return null;
      return {data, ticket, writeTicket};
    } catch (_) {
      // A transient read failure never destroys the stored preference: it stays
      // on the server for this account and returns with the next read.
      return null;
    }
  }

  function commitAccountSelection(read) {
    // #5554: the read and the apply are separate so the account selection can be
    // FETCHED while the administrator probe is still in flight. The apply still
    // happens only after the administrator lane is known, and a read that lost
    // its generation or its write ticket is still discarded.
    if (!read) return null;
    if (read.ticket !== authEpoch || read.writeTicket !== selectionWriteSeq) return null;
    accountSelection = read.data.selection && typeof read.data.selection === "object"
      ? read.data.selection
      : null;
    applyAccountSelection(read.data);
    return read.data;
  }

  async function refreshAccountSelection(epoch) {
    return commitAccountSelection(await fetchAccountSelection(epoch));
  }

  function tierSelectionReady() {
    // The restore for the current auth generation has settled. A request that
    // waits for this never leaves with a tier that was not verified yet.
    const pending = tierRestoreTail || authRefreshTail;
    return pending.then(() => undefined, () => undefined);
  }

  // #5824: the screen wording ships in locale.js (ko+en). The frozen table
  // stays as the offline fallback; locale.js keys win when present.
  const CUSTOM_LOCALE_KEYS = Object.freeze({
    register: "byok-register",
    registering: "byok-registering",
    registered: "byok-registered",
    selectPlaceholder: "byok-select-placeholder",
    advancedSummary: "byok-advanced-summary",
    detectFailed: "byok-detect-failed",
  });

  function customCopy() {
    const base = CUSTOM_COPY[document.documentElement.lang === "en" ? "en" : "ko"];
    const locale = window.__padiemLocale;
    if (!locale || typeof locale.text !== "function") return base;
    const overlaid = { ...base };
    Object.keys(CUSTOM_LOCALE_KEYS).forEach((field) => {
      const key = CUSTOM_LOCALE_KEYS[field];
      const value = locale.text(key);
      if (typeof value === "string" && value && value !== key) overlaid[field] = value;
    });
    return overlaid;
  }

  function customProvider() {
    if (!customProviders.length) return null;
    return customProviders.find((row) => row.provider === customProviderId) || customProviders[0];
  }

  function customCredential() {
    const provider = customProvider();
    if (provider) {
      const exact = customCredentials.find((row) => row.provider === provider.provider);
      if (exact) return exact;
    }
    // #5824: with no explicit provider choice the saved credential row is the
    // only registered state, so the status line still reads "registered".
    return customCredentials.length ? customCredentials[0] : null;
  }

  function customModelId() {
    const provider = customProvider();
    if (!provider) return "";
    if (provider.manual_model) {
      return customModelInput ? String(customModelInput.value || "").trim() : customModelValue;
    }
    return customModelSelect ? String(customModelSelect.value || "").trim() : customModelValue;
  }

  function customUsageState() {
    if (!auth.authenticated) {
      if (!auth.loaded || !auth.ready) return "unavailable";
      return auth.sessionState === "expired" ? "expired" : "login";
    }
    if (customLoadState === "loading" || customLoadState === "idle") return "loading";
    if (customLoadState === "auth") return "expired";
    if (customLoadState === "unavailable" || !customProvider()) return "unavailable";
    return customCredential() ? "ready" : "key";
  }

  function customIsSelectable() {
    const state = customUsageState();
    return state === "ready" || state === "key";
  }

  function errorMessage(data) {
    return data && data.error && typeof data.error.message === "string"
      ? text(data.error.message, 200)
      : "";
  }

  function setCustomMessage(message, state = "info") {
    customMessageText = text(message, 240);
    customMessageState = state;
    syncCustomSection();
  }

  function clearCustomState() {
    autoSequence += 1;
    autoDetection = null;
    if (autoKeyInput) autoKeyInput.value = "";
    if (autoRegisterButton) autoRegisterButton.disabled = true;
    customProviders = [];
    customCredentials = [];
    customLoadState = "idle";
    customLoadError = "";
    customMutation = null;
    customSelection = null;
    customProviderId = null;
    customProviderSignature = "";
    customModelValue = "";
    customModelOptions = [];
    customModelState = "idle";
    customModelSeq += 1;
    customTestState = "idle";
    customRequestSeq += 1;
    syncModeCopy();
  }

  function syncProviderOptions() {
    if (!customProviderSelect) return;
    const signature = customProviders.map((row) => row.provider).join("|");
    if (signature !== customProviderSignature) {
      customProviderSignature = signature;
      customProviderSelect.textContent = "";
      // #5824: an empty placeholder is the only provider default.
      const placeholder = document.createElement("option");
      placeholder.value = "";
      placeholder.textContent = customCopy().selectPlaceholder;
      customProviderSelect.appendChild(placeholder);
      customProviders.forEach((row) => {
        const option = document.createElement("option");
        option.value = row.provider;
        option.textContent = row.display_name;
        customProviderSelect.appendChild(option);
      });
    }
    const credential = customCredential();
    const shown = customProviderChosen && customProviderId
      ? customProviderId : credential ? credential.provider : "";
    customProviderSelect.value = customProviders.some((row) => row.provider === shown)
      ? shown : "";
  }

  function syncModelOptions(provider) {
    const registry = Boolean(provider && !provider.manual_model);
    if (customModelLabelEl) {
      customModelLabelEl.htmlFor = registry ? "modeCustomModelSelect" : "modeCustomModelInput";
    }
    if (customModelSelect) {
      customModelSelect.hidden = !registry;
      const listed = registry && Array.isArray(provider.models) ? provider.models : [];
      const signature = listed.join("|");
      if (customModelSelect.dataset.signature !== signature) {
        customModelSelect.dataset.signature = signature;
        customModelSelect.textContent = "";
        // #5824: an empty placeholder is the only default; a model is picked.
        const placeholder = document.createElement("option");
        placeholder.value = "";
        placeholder.textContent = customCopy().selectPlaceholder;
        customModelSelect.appendChild(placeholder);
        listed.forEach((model) => {
          const option = document.createElement("option");
          option.value = model;
          option.textContent = model;
          customModelSelect.appendChild(option);
        });
      }
      if (registry) {
        if (!listed.includes(customModelValue)) customModelValue = "";
        customModelSelect.value = customModelValue;
      }
    }
    if (customModelInput) customModelInput.hidden = registry;
    if (customModelDatalist) {
      const signature = customModelOptions.join("|");
      if (customModelDatalist.dataset.signature !== signature) {
        customModelDatalist.dataset.signature = signature;
        customModelDatalist.textContent = "";
        customModelOptions.forEach((model) => {
          const option = document.createElement("option");
          option.value = model;
          customModelDatalist.appendChild(option);
        });
      }
    }
  }

  function syncCustomSection() {
    if (!customOption) return;
    const copy = customCopy();
    if (customHeadingEl) customHeadingEl.textContent = copy.heading;
    if (customDescriptionEl) customDescriptionEl.textContent = copy.description;
    if (customKeyLabelEl) customKeyLabelEl.textContent = copy.keyLabel;
    if (customKeyHintEl) customKeyHintEl.textContent = copy.keyHint;
    if (customProviderLabelEl) customProviderLabelEl.textContent = copy.providerLabel;
    if (customModelLabelEl) customModelLabelEl.textContent = copy.modelLabel;
    if (customEndpointLabelEl) customEndpointLabelEl.textContent = copy.endpointLabel;
    if (customEndpointHintEl) customEndpointHintEl.textContent = copy.endpointHint;
    if (customRetryButton) customRetryButton.textContent = copy.retry;
    const state = customUsageState();
    const selectable = state === "ready" || state === "key";
    const credential = customCredential();
    // #5824: advanced fields follow an explicit user choice only.
    const provider = customProviderChosen ? customProvider() : null;
    const busy = customMutation !== null;
    // #5824: registered state = one status line + 삭제; the key input and
    const hasKey = Boolean(credential);
    if (autoKeyInput) {
      autoKeyInput.disabled = busy || !auth.authenticated;
      autoKeyInput.hidden = hasKey;
    }
    if (customKeyLabelEl) customKeyLabelEl.hidden = hasKey;
    if (customKeyHintEl) customKeyHintEl.hidden = hasKey;
    // #5824: 등록은 자동 확인을 포함하므로 미리 검증된 결과를 요구하지 않는다.
    if (autoRegisterButton) {
      autoRegisterButton.textContent = copy.register;
      autoRegisterButton.disabled = busy || !auth.authenticated;
      autoRegisterButton.hidden = hasKey;
    }

    syncProviderOptions();
    syncModelOptions(provider);
    const model = customModelId();

    customOption.disabled = !selectable;
    customOption.setAttribute("aria-disabled", selectable ? "false" : "true");
    customOption.setAttribute("aria-pressed", customSelection && selectable ? "true" : "false");
    customOption.dataset.modeStatus = state === "ready" ? "available" : state === "key" ? "key" : "unavailable";
    // #6828: the tier row is a PADIEM grade, so it never carries a supplier or
    // model name from the provider list. Only the PADIEM name is rendered.
    if (customOptionTitle) customOptionTitle.textContent = copy.option;
    if (customOptionModel) {
      customOptionModel.textContent = provider
        ? copy.optionHint
        : "";
      customOptionModel.hidden = !provider;
    }
    if (customOptionState) {
      const labels = {
        ready: copy.stateReady,
        key: copy.stateKey,
        loading: copy.stateLoading,
        login: copy.stateLogin,
        expired: copy.stateExpired,
        unavailable: copy.stateUnavailable,
      };
      customOptionState.textContent = labels[state] || copy.stateUnavailable;
      customOptionState.className = "mode-option-state mode-option-state--"
        + (state === "ready" ? "available" : state === "unavailable" ? "unavailable" : "upgrade");
    }

    if (customPanel) customPanel.hidden = !auth.authenticated;
    if (customGuestNote) {
      customGuestNote.hidden = auth.authenticated;
      customGuestNote.textContent = !auth.loaded || !auth.ready
        ? copy.unavailable
        : auth.sessionState === "expired" ? copy.authExpired : copy.loginNeeded;
    }
    if (customStatusEl) {
      // #5824: before any action the screen shows no status line; a status
      // line appears once a credential exists or the lane cannot be checked.
      const statusText = state === "loading" ? copy.stateLoading
        : state === "expired" ? copy.authExpired
        : state === "unavailable" ? (customLoadError || copy.unavailable)
        : credential ? copy.registered : "";
      customStatusEl.textContent = statusText;
      customStatusEl.hidden = !statusText;
      customStatusEl.dataset.state = state;
    }

    const controlsDisabled = busy || !auth.authenticated
      || state === "loading" || state === "unavailable" || state === "expired";
    if (customProviderSelect) {
      customProviderSelect.disabled = controlsDisabled || !customProviders.length;
    }
    if (customModelSelect) {
      customModelSelect.disabled = controlsDisabled || !provider || !provider.models.length;
    }
    if (customModelInput) {
      customModelInput.disabled = controlsDisabled || !provider;
      customModelInput.placeholder = copy.modelPlaceholder;
    }
    if (customModelListButton) {
      customModelListButton.hidden = !provider || !provider.supports_model_listing;
      customModelListButton.disabled = controlsDisabled || !credential
        || customModelState === "loading";
      customModelListButton.textContent = customModelState === "loading"
        ? copy.loadingModels : copy.loadModels;
    }
    if (customEndpointLabelEl) {
      customEndpointLabelEl.hidden = !provider || !provider.supports_custom_endpoint;
    }
    if (customEndpointInput) {
      customEndpointInput.hidden = !provider || !provider.supports_custom_endpoint;
      customEndpointInput.disabled = controlsDisabled || !provider;
      customEndpointInput.placeholder = copy.endpointPlaceholder;
    }
    if (customEndpointHintEl) {
      customEndpointHintEl.hidden = !provider || !provider.supports_custom_endpoint;
    }
    if (customTestButton) {
      customTestButton.hidden = !provider || !provider.supports_connection_test || !credential;
      customTestButton.disabled = controlsDisabled || !credential
        || customTestState === "testing";
      customTestButton.textContent = customTestState === "testing"
        ? copy.testing : copy.test;
    }
    if (customDeleteButton) {
      customDeleteButton.textContent = busy && customMutation === "delete" ? copy.deleteBusy : copy.remove;
      customDeleteButton.hidden = !credential;
      customDeleteButton.disabled = busy || !credential;
    }
    if (customMessageEl) {
      customMessageEl.textContent = customMessageText;
      customMessageEl.dataset.state = customMessageState;
      customMessageEl.hidden = !customMessageText;
    }
    if (customRetryButton) {
      customRetryButton.hidden = !(auth.authenticated && state === "unavailable");
    }
    if (customFocusPending && !controlsDisabled && modePanel && !modePanel.hidden) {
      customFocusPending = false;
      const target = customAdvanced && !customAdvanced.open ? autoKeyInput
        : customModelInput && !customModelInput.hidden && !model ? customModelInput : autoKeyInput;
      window.setTimeout(() => {
        try { target.focus(); } catch (_) { /* focus is an enhancement */ }
      }, 0);
    }
  }

  function focusCustomModel() {
    const target = customModelInput && !customModelInput.hidden
      ? customModelInput : customModelSelect;
    try { if (target) target.focus(); } catch (_) { /* focus is an enhancement */ }
  }

  function selectCustom() {
    if (!auth.authenticated) return false;
    const state = customUsageState();
    if (state !== "ready" && state !== "key") return false;
    // #5824: without a credential the lane choice IS the key form — open it
    // and focus the key input; provider/model resolve from the registration.
    if (!customCredential()) {
      customMessageText = "";
      customMessageState = "info";
      customFocusPending = true;
      syncCustomSection();
      return true;
    }
    const provider = customProvider();
    if (!provider) return false;
    const model = customModelId();
    if (!model) {
      // A typed-but-unknown model id is never accepted as a success.
      setCustomMessage(customCopy().modelRequired, "error");
      if (customAdvanced) customAdvanced.open = true;
      focusCustomModel();
      return false;
    }
    customSelection = {
      provider: provider.provider,
      model,
      reasoning_effort: customReasoningSelect && customReasoningSelect.value !== "default"
        ? customReasoningSelect.value : null,
    };
    customMessageText = "";
    customMessageState = "info";
    syncModeCopy();
    if (state === "key") {
      // Stay open with the key form so the next action is obvious.
      customFocusPending = true;
      syncCustomSection();
      return true;
    }
    closeModePanel({ restoreFocus: true });
    return true;
  }

  function selectCustomProvider(providerId) {
    // #5824: the placeholder is a real state — no provider is chosen and the
    // 모델 칸 stays empty until the user picks one.
    if (!providerId) {
      customProviderChosen = false;
      customProviderId = null;
      customModelValue = "";
      customModelOptions = [];
      customModelState = "idle";
      customModelSeq += 1;
      customTestState = "idle";
      customMessageText = "";
      customMessageState = "info";
      if (customModelInput) customModelInput.value = "";
      if (customEndpointInput) customEndpointInput.value = "";
      syncModeCopy();
      return;
    }
    if (!customProviders.some((row) => row.provider === providerId)) return;
    customProviderChosen = true;
    customProviderId = providerId;
    const provider = customProvider();
    customModelValue = "";
    customModelOptions = provider && Array.isArray(provider.models)
      ? provider.models.slice() : [];
    customModelState = "idle";
    customModelSeq += 1;
    customTestState = "idle";
    customMessageText = "";
    customMessageState = "info";
    if (customModelInput) customModelInput.value = "";
    if (customEndpointInput) customEndpointInput.value = "";
    syncModeCopy();
  }

  function onCustomModelChanged() {
    customModelValue = customModelId();
    customMessageText = "";
    customMessageState = "info";
    syncCustomSection();
  }

  async function loadCustomModels() {
    const provider = customProvider();
    if (!provider || !provider.supports_model_listing || customModelState === "loading") return;
    const copy = customCopy();
    if (!customCredential()) {
      setCustomMessage(copy.keyRequired, "info");
      return;
    }
    const ticket = ++customModelSeq;
    customModelState = "loading";
    syncCustomSection();
    try {
      const response = await nativeFetch(
        "/api/chat/custom/models?provider=" + encodeURIComponent(provider.provider),
        {
          headers: { "Accept": "application/json" },
          cache: "no-store",
          credentials: "same-origin",
        },
      );
      const data = await response.json().catch(() => null);
      if (ticket !== customModelSeq) return;
      if (!response.ok || !data || data.ok !== true) {
        customModelState = "error";
        setCustomMessage(errorMessage(data) || copy.modelsFailed, "error");
        return;
      }
      customModelOptions = (Array.isArray(data.models) ? data.models : [])
        .filter((row) => typeof row === "string" && row.length > 0 && row.length <= 200)
        .slice(0, 500);
      customModelState = "ready";
      setCustomMessage(copy.modelsLoaded, "ok");
    } catch (_) {
      if (ticket !== customModelSeq) return;
      customModelState = "error";
      setCustomMessage(copy.modelsFailed, "error");
    }
    syncCustomSection();
  }

  async function testCustomConnection() {
    const provider = customProvider();
    if (!provider || !provider.supports_connection_test || customTestState === "testing") return;
    const copy = customCopy();
    if (!customCredential()) {
      setCustomMessage(copy.keyRequired, "info");
      return;
    }
    customTestState = "testing";
    setCustomMessage("", "info");
    syncCustomSection();
    try {
      const response = await nativeFetch(
        "/api/chat/custom/credential/test?provider=" + encodeURIComponent(provider.provider),
        {
          headers: { "Accept": "application/json" },
          cache: "no-store",
          credentials: "same-origin",
        },
      );
      const data = await response.json().catch(() => null);
      if (!response.ok || !data || data.ok !== true) {
        if (response.status === 401) {
          customTestState = "idle";
          clearCustomState();
          setCustomMessage(copy.authExpired, "error");
          void refreshAuth({ force: true });
          return;
        }
        customTestState = "idle";
        setCustomMessage(errorMessage(data) || copy.testFailed, "error");
        return;
      }
      customTestState = "idle";
      setCustomMessage(copy.testOk, "ok");
    } catch (_) {
      customTestState = "idle";
      setCustomMessage(copy.testFailed, "error");
    }
    syncCustomSection();
  }

  function openCustomCredentials() {
    openModePanel();
    if (!auth.authenticated) return false;
    customFocusPending = true;
    syncCustomSection();
    return true;
  }

  async function refreshCustomStatus() {
    const ticket = ++customRequestSeq;
    if (!auth.authenticated) {
      customViaEngine = false;
      customProviders = [];
      customCredentials = [];
      customLoadState = "idle";
      customLoadError = "";
      customSelection = null;
      syncModeCopy();
      return;
    }
    customLoadState = "loading";
    customLoadError = "";
    syncCustomSection();
    try {
      const response = await nativeFetch("/api/chat/custom/credential", {
        headers: { "Accept": "application/json" },
        cache: "no-store",
        credentials: "same-origin",
      });
      if (ticket !== customRequestSeq) return;
      if (response.status === 401) {
        customProviders = [];
        customCredentials = [];
        customLoadState = "auth";
        customSelection = null;
        // Refresh the account presentation once; the guard prevents a loop if
        // the server keeps reporting an unusable session.
        if (Date.now() - customAuthRefreshAt > 30000) {
          customAuthRefreshAt = Date.now();
          void refreshAuth({ force: true });
        }
        syncModeCopy();
        return;
      }
      const data = await response.json().catch(() => null);
      if (ticket !== customRequestSeq) return;
      if (!response.ok || !data || data.ok !== true) {
        customProviders = [];
        customCredentials = [];
        customLoadState = "unavailable";
        customLoadError = response.status === 503
          ? errorMessage(data) || customCopy().unavailable
          : customCopy().checkFailed;
        customSelection = null;
        syncModeCopy();
        return;
      }
      customViaEngine = data.byok_engine_enabled === true;
      const providers = Array.isArray(data.providers) ? data.providers : [];
      const credentials = Array.isArray(data.credentials) ? data.credentials : [];
      customProviders = providers
        .filter((row) => row && typeof row.provider === "string" && row.provider)
        .slice(0, 8)
        .map((row) => {
          const listed = Array.isArray(row.models)
            ? row.models.filter((model) => typeof model === "string"
              && model.length > 0 && model.length <= 200)
            : (typeof row.model === "string" && row.model ? [row.model] : []);
          return Object.freeze({
            provider: row.provider,
            display_name: text(row.display_name, 120) || customCopy().option,
            models: Object.freeze(listed.slice(0, 500)),
            manual_model: row.manual_model === true,
            supports_model_listing: row.supports_model_listing === true,
            supports_connection_test: row.supports_connection_test === true,
            supports_custom_endpoint: row.supports_custom_endpoint === true,
            default_endpoint: typeof row.default_endpoint === "string" ? row.default_endpoint : "",
          });
        });
      const known = new Set(customProviders.map((row) => row.provider));
      customCredentials = credentials
        .filter((row) => row && known.has(row.provider)
          && typeof row.key_last4 === "string" && row.key_last4.length > 0)
        .map((row) => Object.freeze({
          provider: row.provider,
          key_last4: row.key_last4.replace(/[^A-Za-z0-9]/g, "").slice(-4),
          endpoint: typeof row.endpoint === "string" ? row.endpoint : "",
          endpoint_is_default: row.endpoint_is_default !== false,
        }));
      customLoadState = customProviders.length ? "ready" : "unavailable";
      if (!customProviders.length) customLoadError = customCopy().unavailable;
      if (!customProviders.some((row) => row.provider === customProviderId)) {
        // #5824: no provider is selected by default. The advanced section
        // starts empty and only the user's own choice fills it.
        customProviderId = null;
        customProviderChosen = false;
        customModelValue = "";
        customModelOptions = [];
        customModelState = "idle";
        customModelSeq += 1;
        customTestState = "idle";
        if (customModelInput) customModelInput.value = "";
        if (customEndpointInput) customEndpointInput.value = "";
      }
      if (customSelection) {
        const selectedProvider = customProviders.find(
          (row) => row.provider === customSelection.provider,
        );
        const stillValid = selectedProvider && customSelection.model
          && (selectedProvider.manual_model
            || selectedProvider.models.includes(customSelection.model));
        customSelection = stillValid
          ? { provider: selectedProvider.provider, model: customSelection.model }
          : null;
      }
      // #5824: a status refresh never writes a stored endpoint into the
      // field — the field starts empty and only the user's own input fills
      // it (an explicit save may echo the endpoint it just stored).
      syncModeCopy();
    } catch (_) {
      if (ticket !== customRequestSeq) return;
      customProviders = [];
      customCredentials = [];
      customLoadState = "unavailable";
      customLoadError = customCopy().checkFailed;
      customSelection = null;
      syncModeCopy();
    }
  }

  // #5824: one 등록 action includes the check. A key pasted into the single
  // input is detected by the server (#5887) and registered in the same click
  // (#5889). A provider+model the user chose in the advanced section takes
  // the reviewed manual credential path instead (the top key is sent there
  // too — the advanced section no longer owns a second key input).
  async function registerFromKey() {
    if (customMutation || !auth.authenticated || !autoKeyInput) return;
    const copy = customCopy();
    const key = autoKeyInput.value.trim();
    if (key.length < 16 || key.length > 512 || /[^\x21-\x7e]/.test(key)) {
      setCustomMessage(copy.keyLength, "error");
      autoKeyInput.focus();
      return;
    }
    const provider = customProviderChosen ? customProvider() : null;
    const model = provider ? customModelId() : "";
    if (provider && model) {
      await saveCustomKey(key);
      return;
    }
    if (provider && !model) {
      // An explicit provider choice always travels with an explicit model;
      // silently re-detecting would discard the user's own pick.
      setCustomMessage(copy.modelRequired, "error");
      focusCustomModel();
      return;
    }
    await detectAndRegister(key);
  }

  async function detectAndRegister(key) {
    const copy = customCopy();
    const ticket = ++autoSequence;
    customMutation = "auto-register";
    setCustomMessage(copy.registering, "info");
    syncCustomSection();
    try {
      const detectPayload = { key };
      const detected = await nativeFetch("/api/byok/detect", {
        method: "POST", headers: { "Content-Type": "application/json", "Accept": "application/json" },
        credentials: "same-origin", cache: "no-store", body: JSON.stringify(detectPayload),
      });
      const probe = await detected.json().catch(() => null);
      if (ticket !== autoSequence) return;
      const verified = Boolean(detected.ok && probe && probe.verified === true
        && typeof probe.provider === "string" && probe.provider
        && Array.isArray(probe.models) && probe.models.length);
      if (!verified) {
        // The provider could not be recognised: only now the advanced section
        // opens so the user can choose it by hand.
        setCustomMessage((probe && probe.reason) || copy.detectFailed, "error");
        if (customAdvanced) customAdvanced.open = true;
        return;
      }
      const registerPayload = { key, provider: probe.provider, model: probe.models[0] };
      const response = await nativeFetch("/api/byok/register", {
        method: "POST", headers: { "Content-Type": "application/json", "Accept": "application/json" },
        credentials: "same-origin", cache: "no-store", body: JSON.stringify(registerPayload),
      });
      const data = await response.json().catch(() => null);
      if (ticket !== autoSequence) return;
      if (!response.ok || !data || data.ok !== true || !data.selection) {
        setCustomMessage((data && data.reason) || errorMessage(data) || copy.detectFailed, "error");
        if (customAdvanced) customAdvanced.open = true;
        return;
      }
      autoKeyInput.value = "";
      // The registered selection is kept internally for the lane; the form
      // never re-renders the detected provider or model names.
      customProviderId = data.selection.provider;
      customModelValue = data.selection.model;
      customModelOptions = Array.isArray(data.models) ? data.models : [];
      customSelection = { provider: customProviderId, model: customModelValue };
      customMutation = null;
      // #5824: the refreshed status line is the only success feedback.
      customMessageText = "";
      customMessageState = "info";
      await refreshCustomStatus();
      if (ticket !== autoSequence) return;
      syncModeCopy();
      // #5824: success is the one-line status plus 삭제 — no extra message.
    } catch (_) {
      if (ticket === autoSequence) {
        setCustomMessage(copy.detectFailed, "error");
        if (customAdvanced) customAdvanced.open = true;
      }
    } finally {
      if (ticket === autoSequence) { customMutation = null; syncCustomSection(); }
    }
  }

  async function saveCustomKey(key) {
    if (customMutation) return;
    const provider = customProvider();
    if (!provider || !auth.authenticated) return;
    const copy = customCopy();
    if (key.length < 16 || key.length > 512 || /[^\x21-\x7e]/.test(key)) {
      setCustomMessage(copy.keyLength, "error");
      if (autoKeyInput) autoKeyInput.focus();
      return;
    }
    const endpoint = customEndpointInput
      ? String(customEndpointInput.value || "").trim() : "";
    const payload = { provider: provider.provider, api_key: key };
    if (endpoint) payload.endpoint = endpoint;
    customMutation = "save";
    customMessageText = "";
    customMessageState = "info";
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
          customMutation = null;
          clearCustomState();
          setCustomMessage(copy.authExpired, "error");
          void refreshAuth({ force: true });
          return;
        }
        setCustomMessage(errorMessage(data) || copy.saveFailed, "error");
        return;
      }
      // Never keep or re-render the raw key after the write succeeds.
      if (autoKeyInput) autoKeyInput.value = "";
      customMutation = null;
      await refreshCustomStatus();
      const stored = customCredential();
      if (customEndpointInput) {
        customEndpointInput.value = stored
          && stored.endpoint_is_default === false && stored.endpoint
          ? stored.endpoint : "";
      }
      // #5824: success is the one-line status plus 삭제 — no extra message.
    } catch (_) {
      setCustomMessage(copy.saveFailed, "error");
    } finally {
      customMutation = null;
      syncCustomSection();
    }
  }

  async function deleteCustomKey() {
    if (customMutation || !auth.authenticated) return;
    const provider = customProvider();
    if (!provider || !customCredential()) return;
    const copy = customCopy();
    if (typeof window.confirm === "function" && !window.confirm(copy.deleteConfirm)) return;
    customMutation = "delete";
    customMessageText = "";
    customMessageState = "info";
    syncCustomSection();
    try {
      const response = await nativeFetch(
        "/api/chat/custom/credential?provider=" + encodeURIComponent(provider.provider),
        {
          method: "DELETE",
          headers: { "Accept": "application/json" },
          cache: "no-store",
          credentials: "same-origin",
        },
      );
      const data = await response.json().catch(() => null);
      if (!response.ok || !data || data.ok !== true) {
        if (response.status === 401) {
          customMutation = null;
          clearCustomState();
          setCustomMessage(copy.authExpired, "error");
          void refreshAuth({ force: true });
          return;
        }
        setCustomMessage(errorMessage(data) || copy.deleteFailed, "error");
        return;
      }
      if (autoKeyInput) autoKeyInput.value = "";
      if (customEndpointInput) customEndpointInput.value = "";
      customTestState = "idle";
      customMutation = null;
      await refreshCustomStatus();
      setCustomMessage(data.deleted === true ? copy.deleted : copy.deleteNoop, "ok");
    } catch (_) {
      setCustomMessage(copy.deleteFailed, "error");
    } finally {
      customMutation = null;
      syncCustomSection();
    }
  }

  function createCustomSection() {
    const copy = customCopy();
    const section = document.createElement("section");
    section.className = "mode-custom-section";
    section.setAttribute("aria-labelledby", "modeCustomTitle");

    const heading = document.createElement("div");
    heading.className = "mode-custom-heading";
    const title = document.createElement("strong");
    title.id = "modeCustomTitle";
    title.textContent = copy.heading;
    const description = document.createElement("small");
    description.textContent = copy.description;
    heading.append(title, description);
    customHeadingEl = title;
    customDescriptionEl = description;

    customOption = document.createElement("button");
    customOption.type = "button";
    customOption.className = "mode-option mode-option--custom";
    customOption.dataset.modeValue = "custom";
    const customCopyBlock = document.createElement("span");
    customCopyBlock.className = "mode-option-copy";
    customOptionTitle = document.createElement("strong");
    customOptionModel = document.createElement("small");
    customOptionModel.className = "mode-option-model";
    customCopyBlock.append(customOptionTitle, customOptionModel);
    customOptionState = document.createElement("span");
    customOptionState.className = "mode-option-state";
    customOption.append(customCopyBlock, customOptionState);
    customOption.addEventListener("click", () => {
      if (!customIsSelectable()) return;
      selectCustom();
    });

    const form = document.createElement("div");
    form.className = "mode-custom-credential";
    form.hidden = true;

    const status = document.createElement("p");
    status.className = "mode-custom-status";
    status.setAttribute("role", "status");
    status.setAttribute("aria-live", "polite");

    // Every provider and model rendered here comes from the server capability
    // payload. The browser never invents a provider/model that the server will
    // not accept, and a manually typed model is passed through for the provider
    // to accept or reject rather than being treated as a success.
    customProviderLabelEl = document.createElement("label");
    customProviderLabelEl.className = "mode-custom-key-label";
    customProviderLabelEl.htmlFor = "modeCustomProvider";
    customProviderLabelEl.textContent = copy.providerLabel;
    customProviderSelect = document.createElement("select");
    customProviderSelect.id = "modeCustomProvider";
    customProviderSelect.className = "mode-custom-select";
    customProviderSelect.addEventListener("change", () => {
      selectCustomProvider(customProviderSelect.value);
    });

    customModelLabelEl = document.createElement("label");
    customModelLabelEl.className = "mode-custom-key-label";
    customModelLabelEl.htmlFor = "modeCustomModelSelect";
    customModelLabelEl.textContent = copy.modelLabel;
    customModelSelect = document.createElement("select");
    customModelSelect.id = "modeCustomModelSelect";
    customModelSelect.className = "mode-custom-select";
    customModelSelect.addEventListener("change", onCustomModelChanged);
    customModelInput = document.createElement("input");
    customModelInput.type = "text";
    customModelInput.id = "modeCustomModelInput";
    customModelInput.className = "mode-custom-key-input";
    customModelInput.autocomplete = "off";
    customModelInput.maxLength = 200;
    customModelInput.placeholder = copy.modelPlaceholder;
    customModelInput.setAttribute("list", "modeCustomModelOptions");
    customModelInput.setAttribute("autocapitalize", "off");
    customModelInput.setAttribute("spellcheck", "false");
    customModelInput.hidden = true;
    customModelInput.addEventListener("input", onCustomModelChanged);
    customModelDatalist = document.createElement("datalist");
    customModelDatalist.id = "modeCustomModelOptions";
    customModelListButton = document.createElement("button");
    customModelListButton.type = "button";
    customModelListButton.className = "mode-custom-action mode-custom-model-load";
    customModelListButton.textContent = copy.loadModels;
    customModelListButton.hidden = true;
    customModelListButton.addEventListener("click", () => void loadCustomModels());

    // #6838: the BYOK user picks the reasoning effort in the same panel.
    // "default" sends no field: the provider/model default stands.
    customReasoningLabelEl = document.createElement("label");
    customReasoningLabelEl.className = "mode-custom-key-label";
    customReasoningLabelEl.htmlFor = "modeCustomReasoning";
    customReasoningLabelEl.textContent = copy.reasoningLabel;
    customReasoningSelect = document.createElement("select");
    customReasoningSelect.id = "modeCustomReasoning";
    customReasoningSelect.className = "mode-custom-select";
    customReasoningHintEl = document.createElement("small");
    customReasoningHintEl.className = "mode-custom-hint";
    customReasoningHintEl.textContent = copy.reasoningHint;
    for (const [value, key] of [["default", "reasoningDefault"],
        ["minimal", "reasoningMinimal"], ["low", "reasoningLow"],
        ["medium", "reasoningMedium"], ["high", "reasoningHigh"]]) {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = copy[key];
      customReasoningSelect.appendChild(option);
    }

    customEndpointLabelEl = document.createElement("label");
    customEndpointLabelEl.className = "mode-custom-key-label";
    customEndpointLabelEl.htmlFor = "modeCustomEndpoint";
    customEndpointLabelEl.textContent = copy.endpointLabel;
    customEndpointInput = document.createElement("input");
    customEndpointInput.type = "url";
    customEndpointInput.id = "modeCustomEndpoint";
    customEndpointInput.className = "mode-custom-key-input";
    customEndpointInput.autocomplete = "off";
    customEndpointInput.maxLength = 2048;
    customEndpointInput.setAttribute("autocapitalize", "off");
    customEndpointInput.setAttribute("spellcheck", "false");
    customEndpointInput.setAttribute("aria-describedby", "modeCustomEndpointHint");
    customEndpointHintEl = document.createElement("small");
    customEndpointHintEl.className = "mode-custom-hint";
    customEndpointHintEl.id = "modeCustomEndpointHint";
    customEndpointHintEl.textContent = copy.endpointHint;

    // #5824: the advanced section owns no key field; the single top input is
    // sent with the manual choice too.
    const actions = document.createElement("div");
    actions.className = "mode-custom-actions";
    customDeleteButton = document.createElement("button");
    customDeleteButton.type = "button";
    customDeleteButton.className = "mode-custom-action mode-custom-delete";
    customDeleteButton.addEventListener("click", () => void deleteCustomKey());
    customTestButton = document.createElement("button");
    customTestButton.type = "button";
    customTestButton.className = "mode-custom-action mode-custom-test";
    customTestButton.textContent = copy.test;
    customTestButton.hidden = true;
    customTestButton.addEventListener("click", () => void testCustomConnection());
    actions.append(customDeleteButton, customTestButton);

    const hint = document.createElement("small");
    hint.className = "mode-custom-hint";
    hint.id = "modeCustomKeyHint";
    hint.textContent = copy.keyHint;
    customKeyHintEl = hint;

    customMessageEl = document.createElement("p");
    customMessageEl.className = "mode-custom-message";
    customMessageEl.setAttribute("role", "status");
    customMessageEl.setAttribute("aria-live", "polite");

    customRetryButton = document.createElement("button");
    customRetryButton.type = "button";
    customRetryButton.className = "mode-custom-retry";
    customRetryButton.textContent = copy.retry;
    customRetryButton.addEventListener("click", () => void refreshCustomStatus());

    // #5824: one guide line, one key input, one 등록 button — the check runs
    // inside the registration; no second key form, no result card.
    const autoLabel = document.createElement("label");
    autoLabel.htmlFor = "modeAutoByokKey";
    autoLabel.className = "mode-custom-key-label";
    autoLabel.textContent = copy.keyLabel;
    customKeyLabelEl = autoLabel;
    autoKeyInput = document.createElement("input");
    autoKeyInput.id = "modeAutoByokKey";
    autoKeyInput.type = "password";
    autoKeyInput.className = "mode-custom-key-input";
    autoKeyInput.autocomplete = "new-password";
    autoKeyInput.maxLength = 512;
    autoKeyInput.placeholder = copy.keyPlaceholder;
    autoKeyInput.setAttribute("spellcheck", "false");
    autoKeyInput.setAttribute("aria-describedby", "modeCustomKeyHint");
    const invalidate = () => {
      autoSequence += 1; autoDetection = null;
    };
    autoKeyInput.addEventListener("input", invalidate);
    autoKeyInput.addEventListener("keydown", event => {
      if (event.key === "Enter") { event.preventDefault(); void registerFromKey(); }
    });
    const autoActions = document.createElement("div");
    autoActions.className = "mode-custom-actions";
    autoRegisterButton = document.createElement("button");
    autoRegisterButton.type = "button"; autoRegisterButton.textContent = copy.register;
    autoRegisterButton.className = "mode-custom-action";
    autoRegisterButton.id = "modeAutoByokRegister";
    autoRegisterButton.addEventListener("click", () => void registerFromKey());
    autoActions.append(autoRegisterButton);
    customAdvanced = document.createElement("details");
    customAdvanced.id = "modeCustomAdvanced";
    const advancedTitle = document.createElement("summary");
    advancedTitle.textContent = copy.advancedSummary;
    customAdvanced.append(advancedTitle);
    customAdvanced.append(
      customProviderLabelEl,
      customProviderSelect,
      customModelLabelEl,
      customModelSelect,
      customModelInput,
      customModelDatalist,
      customModelListButton,
      customEndpointLabelEl,
      customEndpointInput,
      customEndpointHintEl,
      customReasoningLabelEl,
      customReasoningSelect,
      customReasoningHintEl,
    );
    form.append(status, autoLabel, autoKeyInput, hint, autoActions, actions,
      customAdvanced, customMessageEl, customRetryButton);

    customGuestNote = document.createElement("p");
    customGuestNote.className = "mode-custom-guest-note";
    customGuestNote.setAttribute("role", "status");

    customPanel = form;
    customStatusEl = status;
    section.append(heading, customOption, form, customGuestNote);
    return section;
  }

  function createModeOption(tier) {
    const copy = currentModeCopy();
    const status = tier === "admin" ? "available" : tierStatus(tier);
    const available = status === "available";
    const button = document.createElement("button");
    button.type = "button";
    button.className = "mode-option";
    button.dataset.modeValue = tier;
    button.dataset.modeStatus = status;
    button.disabled = status === "unavailable";
    button.setAttribute("aria-disabled", status === "unavailable" ? "true" : "false");
    button.setAttribute("aria-pressed", tier === selectedTier && available ? "true" : "false");

    const title = document.createElement("strong");
    title.textContent = copy[tier];
    const state = document.createElement("span");
    state.className = "mode-option-state mode-option-state--" + status;
    const icon = document.createElement("span");
    icon.className = "mode-option-state-icon";
    icon.setAttribute("aria-hidden", "true");
    icon.textContent = status === "available" ? "✓" : status === "upgrade" ? "↑" : "—";
    const label = document.createElement("span");
    label.textContent = status === "available" ? copy.available : status === "upgrade" ? copy.upgrade : copy.unavailable;
    state.append(icon, label);
    button.append(title, state);
    button.addEventListener("click", () => {
      if (tier === "admin") {
        if (!selectTier(tier)) return;
        void persistAccountSelection(tier);
        closeModePanel({ restoreFocus: true });
        return;
      }
      const currentStatus = tierStatus(tier);
      if (currentStatus === "unavailable") return;
      if (currentStatus === "upgrade") {
        const truthEl = modePanel?.querySelector("[data-mode-truth]");
        if (truthEl) truthEl.textContent = copy.truth;
        if (truthEl) {
          truthEl.classList.add("is-highlighted");
          window.setTimeout(() => truthEl.classList.remove("is-highlighted"), 1200);
        }
        return;
      }
      if (!selectTier(tier)) return;
      void persistAccountSelection(tier);
      closeModePanel({ restoreFocus: true });
    });
    return button;
  }

  function syncModeCopy() {
    if (!modePill || !modePanel) return;
    syncAdminOption();
    const copy = currentModeCopy();
    const custom = customSelection ? customCopy() : null;
    const activeLabel = custom ? custom.option : copy[selectedTier];
    const label = modePill.querySelector("span:last-child");
    if (label) {
      // #9500: the pill names a tier only once the server has verified one.
      // Before that the label is the neutral placeholder; the reserved width
      // keeps the button's box identical across the whole first draw.
      const reserve = tierLabelReserveWidth(copy);
      if (reserve > 0) label.style.minWidth = reserve + "px";
      if (tierLabelVerified) {
        label.removeAttribute("data-tier-verifying");
        setText(label, activeLabel);
      } else {
        label.setAttribute("data-tier-verifying", "true");
        setText(label, "");
      }
    }
    modePill.setAttribute("aria-label", tierLabelVerified ? `${copy.label}: ${activeLabel}` : copy.label);
    modePill.dataset.modelSelection = custom ? "custom" : selectedTier;
    const title = modePanel.querySelector("[data-mode-title]");
    const description = modePanel.querySelector("[data-mode-description]");
    const truth = modePanel.querySelector("[data-mode-truth]");
    if (title) title.textContent = copy.title;
    if (description) description.textContent = copy.description;
    if (truth) {
      truth.textContent = selectedTier === "admin" ? copy.adminNote : copy.truth;
    }
    modePanel.querySelectorAll("[data-mode-value]").forEach((button) => {
      const tier = button.dataset.modeValue;
      if (!copy[tier]) return;
      const status = tier === "admin" ? "available" : tierStatus(tier);
      const available = status === "available";
      button.dataset.modeStatus = status;
      button.disabled = status === "unavailable";
      button.setAttribute("aria-disabled", status === "unavailable" ? "true" : "false");
      button.setAttribute("aria-pressed", tier === selectedTier && available && !custom ? "true" : "false");
      const optionTitle = button.querySelector("strong");
      const stateEl = button.querySelector(".mode-option-state");
      if (optionTitle) optionTitle.textContent = copy[tier];
      if (stateEl) {
        stateEl.className = "mode-option-state mode-option-state--" + status;
        stateEl.textContent = "";
        const icon = document.createElement("span");
        icon.className = "mode-option-state-icon";
        icon.setAttribute("aria-hidden", "true");
        icon.textContent = status === "available" ? "✓" : status === "upgrade" ? "↑" : "—";
        const stateLabel = document.createElement("span");
        stateLabel.textContent = status === "available" ? copy.available : status === "upgrade" ? copy.upgrade : copy.unavailable;
        stateEl.append(icon, stateLabel);
      }
    });
    syncCustomSection();
  }

  function closeModePanel({ restoreFocus = false } = {}) {
    if (!modePill || !modePanel || modePanel.hidden) return;
    modePanel.hidden = true;
    modePill.setAttribute("aria-expanded", "false");
    if (restoreFocus) modePill.focus();
  }

  function openModePanel() {
    if (!modePill || !modePanel) return;
    if (auth.authenticated) {
      void refreshAdminPresence().then(() => {
        if (!modePanel || modePanel.hidden) return;
        syncModeCopy();
      });
      void refreshCustomStatus();
    }
    modePanel.hidden = false;
    modePill.setAttribute("aria-expanded", "true");
    const active = customSelection && customOption
      ? customOption
      : modePanel.querySelector(`[data-mode-value="${selectedTier}"]`);
    if (active) active.focus();
  }

  function syncAdminOption() {
    if (!modePanel) return;
    const list = modePanel.querySelector(".mode-option-list");
    if (!list) return;
    let adminButton = list.querySelector('[data-mode-value="admin"]');
    if (!adminAvailable) {
      if (adminButton) adminButton.remove();
      return;
    }
    if (!adminButton) {
      adminButton = createModeOption("admin");
      list.appendChild(adminButton);
    }
  }

  async function refreshAdminPresence(epoch) {
    // The B62 product's own operator authority (/api/b66/admin/me) reports
    // the verified Google admin with HTTP 200 {ok, admin} — guests and
    // ordinary members simply get admin:false, so no error text is needed.
    // #5222: a probe that could not complete is reported as unknown, never as
    // a denial, so a temporary failure neither hides nor destroys anything.
    if (!auth.authenticated) {
      adminAvailable = false;
      adminVerified = false;
      adminProbeInFlight = null;
      adminProbeAt = 0;
      syncAdminOption();
      return false;
    }
    const ticket = epoch === undefined ? authEpoch : epoch;
    const ttl = adminVerified ? ADMIN_PROBE_TTL_MS : ADMIN_PROBE_UNVERIFIED_TTL_MS;
    if (Date.now() - adminProbeAt < ttl) {
      return adminAvailable;
    }
    if (adminProbeInFlight) {
      try {
        await adminProbeInFlight;
      } catch (_) {
        // A failed probe hides the administrator entry by default.
      }
      return adminAvailable;
    }
    const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
    const timer = window.setTimeout(() => {
      try {
        if (controller) controller.abort();
      } catch (_) {
        // Ignore abort errors; the probe fails closed below.
      }
    }, 5000);
    const probe = (async () => {
      try {
        const response = await nativeFetch("/api/b66/admin/me", {
          headers: { Accept: "application/json" },
          cache: "no-store",
          signal: controller ? controller.signal : undefined,
        });
        if (!response.ok) return "unknown";
        const data = await response.json().catch(() => null);
        if (!data || data.ok !== true) return "unknown";
        const state = typeof data.state === "string" ? data.state : "";
        if (state === "admin") return "admin";
        if (state === "not_admin" || state === "guest") return "not_admin";
        if (state === "unavailable") return "unknown";
        if (typeof data.admin === "boolean") return data.admin === true ? "admin" : "not_admin";
        return "unknown";
      } catch (_) {
        return "unknown";
      } finally {
        window.clearTimeout(timer);
      }
    })();
    adminProbeInFlight = probe;
    let state = "unknown";
    try {
      state = await probe;
    } finally {
      adminProbeInFlight = null;
    }
    if (ticket !== authEpoch) return adminAvailable;
    adminAvailable = state === "admin";
    adminVerified = state === "admin" || state === "not_admin";
    adminProbeAt = Date.now();
    if (!adminAvailable && selectedTier === "admin") {
      // The administrator lane is not executable right now. The account's
      // stored preference stays on the server and returns with the next
      // verified administrator probe. What the browser shows meanwhile is the
      // account's own highest tier that IS executable right now.
      commitTier(highestAvailableTier());
    }
    syncAdminOption();
    if (!adminAvailable && !adminVerified) {
      scheduleAdminProbeRetry();
    }
    return adminAvailable;
  }

  function scheduleAdminProbeRetry() {
    if (adminProbeRetryTimer !== null) return;
    adminProbeRetryTimer = window.setTimeout(() => {
      adminProbeRetryTimer = null;
      if (!auth.authenticated) return;
      void refreshAuth({ force: true });
    }, ADMIN_PROBE_RETRY_MS);
  }

  function toggleModePanel() {
    if (!modePanel || modePanel.hidden) openModePanel(); else closeModePanel({ restoreFocus: true });
  }

  function installModePresentation() {
    if (!modePill || !modeHost || modePill.dataset.modeControl === "true") return;
    ensureModeStyles();
    modePill.dataset.modeControl = "true";
    modeHost.classList.add("tier-control-host");
    modePill.setAttribute("role", "button");
    modePill.setAttribute("tabindex", "0");
    modePill.setAttribute("aria-haspopup", "dialog");
    modePill.setAttribute("aria-expanded", "false");

    modePanel = document.createElement("section");
    modePanel.className = "mode-presentation-panel";
    modePanel.id = "modePresentationPanel";
    modePanel.hidden = true;
    modePanel.setAttribute("role", "dialog");
    modePanel.setAttribute("aria-modal", "false");
    modePanel.setAttribute("aria-labelledby", "modePresentationTitle");

    const header = document.createElement("div");
    header.className = "mode-presentation-header";
    const title = document.createElement("strong");
    title.id = "modePresentationTitle";
    title.dataset.modeTitle = "true";
    const description = document.createElement("small");
    description.dataset.modeDescription = "true";
    header.append(title, description);

    const list = document.createElement("div");
    list.className = "mode-option-list";
    list.setAttribute("role", "group");
    list.append(...TIER_LIST.map((tier) => createModeOption(tier)));

    const truth = document.createElement("p");
    truth.className = "mode-presentation-truth";
    truth.dataset.modeTruth = "true";
    // PADIEM Custom is a customer-owned key lane, visually separated from the
    // PADIEM-provided tiers and intentionally absent from TIER_LIST.
    modePanel.append(header, list, truth, createCustomSection());
    syncCustomSection();
    syncAdminOption();
    // One common Chat/Claw tier picker. The composer keeps exactly the Chat
    // visual hierarchy; Claw shows only the chosen grade (no model picker).
    modeHost.appendChild(modePanel);
    scheduleTierVerifyDeadline();
    syncModeCopy();

    modePill.addEventListener("click", toggleModePanel);
    modePill.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        toggleModePanel();
      }
      if (event.key === "Escape") closeModePanel({ restoreFocus: true });
    });
    modePanel.addEventListener("keydown", (event) => {
      if (event.key === "Escape") {
        event.preventDefault();
        closeModePanel({ restoreFocus: true });
      }
    });
    document.addEventListener("pointerdown", (event) => {
      if (!modePanel || modePanel.hidden) return;
      if (modePanel.contains(event.target) || modePill.contains(event.target)) return;
      closeModePanel();
    });
  }

  async function refreshDeployment() {
    try {
      const response = await nativeFetch("/health", {
        headers: { "Accept": "application/json" },
        cache: "no-store",
      });
      const data = await response.json().catch(() => null);
      deployment = response.ok ? projectDeployment(data) : EMPTY_DEPLOYMENT;
    } catch (_) {
      deployment = EMPTY_DEPLOYMENT;
    }
    syncAll();
    return deployment;
  }

  async function readAuthStatusOnce() {
    const response = await nativeFetch("/api/auth/status", {
      headers: { "Accept": "application/json" },
      cache: "no-store",
    });
    const data = await response.json().catch(() => null);
    return { ok: response.ok, data };
  }

  async function readAuthStatusWithRetry() {
    // #6114: a Python Worker restart can eat one status read (1101/1102). A
    // request that produced NO answer never counts as signed-out: ask once
    // more before the projection reports unreachable. A definitive guest
    // answer (a 200 that says ready and not authenticated) is not re-asked.
    for (let attempt = 0; attempt < 2; attempt += 1) {
      try {
        const answer = await readAuthStatusOnce();
        if (answer.ok) return answer;
      } catch (_) { /* no answer yet; one more ask */ }
    }
    return { ok: false, data: null };
  }

  function currentAuthKey() {
    return String(auth.authenticated === true) + "|" + (auth.ownerKey || "") + "|" + (auth.sessionState || "");
  }

  async function readAuthFresh() {
    let nextAuth = EMPTY_AUTH;
    try {
      const answer = await readAuthStatusWithRetry();
      nextAuth = answer.ok ? projectAuth(answer.data) : UNREACHABLE_AUTH;
    } catch (_) {
      nextAuth = UNREACHABLE_AUTH;
    }
    auth = nextAuth;
    authEpoch += 1;
    const epoch = authEpoch;
    // #7073: record just-answered sessions so a follow-up refresh inside the
    // window is answered from memory. An unreachable answer (no server
    // answer at all) is never marked: the next caller must ask again.
    if (auth.loaded === true) {
      authReadAt = Date.now();
      authReadKey = currentAuthKey();
    }
    if (!auth.authenticated) clearCustomState();
    // #5554: the administrator probe and this account's stored model selection
    // are two INDEPENDENT reads of the same signed-in session. They used to run
    // one after the other, so every outgoing request waited for two sequential
    // round trips (measured 5.5s of pure stall before the request even left the
    // browser). They now run CONCURRENTLY; the selection is still APPLIED only
    // after the administrator presence is known, because the administrator lane
    // may only be restored for a verified administrator.
    const selectionRead = auth.authenticated ? fetchAccountSelection(epoch) : null;
    await refreshAdminPresence(epoch);
    if (selectionRead) {
      // #5222: restore this account's own last selection, after the server
      // re-verified the member grade and the administrator lane.
      commitAccountSelection(await selectionRead);
    } else {
      // A signed-out browser keeps no account selection.
      accountSelection = null;
    }
    const selectionValid = selectedTier === "admin"
      ? adminAvailable
      : availableTiers().includes(selectedTier);
    if (!selectionValid) {
      // The account keeps the tier it really has; it never falls back to the
      // Free tier while a higher tier is the one it is entitled to.
      selectedTier = highestAvailableTier();
      window.dispatchEvent(new CustomEvent("padiem:tierchange", { detail: { tier: selectedTier } }));
    }
    // #9500: this generation's server answers have settled - the verified
    // grade, the administrator lane and the account's own stored selection -
    // so this is the moment the pill may name a tier.
    settleTierLabel();
    syncModeCopy();
    syncAll();
    if (auth.authenticated) void refreshCustomStatus();
    return auth;
  }

  function refreshAuth(options) {
    const background = !!(options && options.background);
    const force = !!(options && options.force);
    // A caller that arrives while a read is in flight shares that read: the
    // same session one load later arrives still in flight (boot read + the
    // auth-state event that follows the app's own status read).
    if (authReadInFlight) {
      if (!background) tierRestoreTail = authReadInFlight;
      return authReadInFlight;
    }
    // The pageshow and public refreshers arrive right after the boot read
    // (initial-load pageshow, or the app surface inviting a refresh) asking
    // for the identical session: answer from the just-finished read.
    if (!background && !force && authReadAt > 0
        && Date.now() - authReadAt < AUTH_READ_SHARED_WINDOW_MS
        && authReadKey === currentAuthKey()) {
      return Promise.resolve(auth);
    }
    const run = readAuthFresh();
    const flight = run.catch(() => EMPTY_AUTH);
    authReadInFlight = flight;
    flight.finally(() => {
      if (authReadInFlight === flight) authReadInFlight = null;
    });
    authRefreshTail = flight;
    // #5554: an outgoing request waits for the restore of the generation it
    // depends on. A BACKGROUND refresh (window focus, a UI text mismatch) only
    // refreshes the state; it must never become the prerequisite of a request
    // that is already leaving, because it re-reads the account selection and
    // held the user's message in the composer for seconds.
    if (!background) tierRestoreTail = run;
    return run;
  }

  function queueAuthRefresh() {
    if (authRefreshQueued) return;
    authRefreshQueued = true;
    window.setTimeout(() => {
      authRefreshQueued = false;
      refreshAuth({background: true});
    }, 0);
  }

  if (loginButton) {
    const authUiObserver = new MutationObserver(() => {
      if (auth.sessionState !== "signed_in") return;
      const expectedAction = expectedAccountActionText();
      const actualAction = loginButton.textContent.trim();
      if (actualAction !== expectedAction && actualAction !== localeAccountActionText()) queueAuthRefresh();
    });
    authUiObserver.observe(loginButton, { childList: true, subtree: true });
    loginButton.addEventListener("click", () => {
      if (auth.sessionState !== "signed_in") return;
      loginButton.disabled = true;
      loginButton.setAttribute("aria-disabled", "true");
      loginButton.setAttribute("aria-busy", "true");
    }, { capture: true });
  }

  function reconcileAccountPresentationAfterLocaleBootstrap() {
    window.setTimeout(() => {
      if (auth.loaded) syncAccountPresentation();
    }, 0);
  }

  if (document.readyState === "complete") {
    reconcileAccountPresentationAfterLocaleBootstrap();
  } else {
    window.addEventListener("load", reconcileAccountPresentationAfterLocaleBootstrap, { once: true });
  }

  window.addEventListener("pageshow", () => {
    refreshDeployment();
    refreshAuth();
  });
  window.addEventListener("focus", queueAuthRefresh);
  window.addEventListener("padiem:localechange", () => {
    syncModeCopy();
    syncCustomSection();
    reconcileAccountPresentationAfterLocaleBootstrap();
  });
  let customAuthEventState = null;
  window.addEventListener("padiem:auth-state", (event) => {
    const authenticated = Boolean(event && event.detail && event.detail.authenticated === true);
    if (customAuthEventState === authenticated) return;
    customAuthEventState = authenticated;
    if (!authenticated) {
      // #5222: a signed-out browser keeps no account selection. The other
      // account's stored preference stays on the server for that account only.
      accountSelection = null;
      commitTier("free");
      clearCustomState();
      syncCustomSection();
      // A real flip is forced: the window never masks a session change.
      void refreshAuth({ force: true });
      return;
    }
    // A new sign-in is a different account: re-read the server state so this
    // account's own stored preference is restored, never the previous one.
    // The re-read itself refreshes the custom credential list at its end, so
    // a direct refreshCustomStatus here would read the same list twice
    // (#7073).
    void refreshAuth({ force: true });
  });

  window.PadiemProductCapabilities = Object.freeze({
    get: publicState,
    refresh: async () => {
      await Promise.all([refreshDeployment(), refreshAuth()]);
      return publicState();
    },
  });
  window.PadiemTierSelection = Object.freeze({
    get: () => selectedTier,
    set: (tier) => {
      const value = String(tier || "").toLowerCase();
      if (!selectTier(value)) return false;
      void persistAccountSelection(value);
      return true;
    },
    available: () => availableTiers(),
    open: openModePanel,
    close: () => closeModePanel({ restoreFocus: true }),
    ready: tierSelectionReady,
  });
  window.PadiemCustomSelection = Object.freeze({
    viaEngine: () => auth.authenticated && customViaEngine,
    get: () => (customSelection
      ? Object.freeze({ provider: customSelection.provider, model: customSelection.model,
        reasoning_effort: customSelection.reasoning_effort || null })
      : null),
    select: () => selectCustom(),
    open: openCustomCredentials,
    refresh: refreshCustomStatus,
  });

  installModePresentation();
  syncAll();
  Promise.all([refreshDeployment(), refreshAuth()]);
})();