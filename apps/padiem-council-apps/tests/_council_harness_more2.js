// Scenarios added for #10246 (의원3종 디자인 회차 수리, 2026-12-22).
// Evaluated INSIDE _council_harness.js (direct eval), so these scenarios share
// the harness's fake DOM, fetch recorder and state. Do not run on its own.
Object.assign(SCENARIOS, {
  async design_fixes_1222_book_stars() {
    // #10246 1: 활동집 홑별표 기울임 표시 정리 — 결과칸·저장 본문·hwpx·docx·txt
    // 내려받기 모두 정리된 글, 이미 저장된 옛 원고는 화면 표시만 정리하고 파일은
    // 그대로 둔다. 곱하기·홑별표·목록 표시는 보존한다.
    authState = { authenticated: true, user: { name: "테스트 사용자" } };
    storedFiles.length = 0;
    requests.length = 0;
    chatPayloads.length = 0;
    alerts.length = 0;
    pageErrors.length = 0;
    downloads.length = 0;
    downloadDetails.length = 0;
    saveBodies.length = 0;
    const NL = String.fromCharCode(10);
    const oldRaw = [
      "1. *근거 기록: 기록.txt* 예전 활동집",
      "",
      "*강조* 문장과 3*4 계산, 3 * 4 곱셈, * 홀로 별표와 *짝없는 별표",
      "- 목록 항목",
    ].join(NL);
    // #10344 1: "근거 기록:" 줄은 본문에서 빼 확인할 곳으로 옮기고, 본문은 빈 줄 없이 시작한다.
    const oldCleaned = [
      "강조 문장과 3*4 계산, 3 * 4 곱셈, * 홀로 별표와 *짝없는 별표",
      "· 목록 항목",
    ].join(NL);
    const bookFile = stored("활동집 - 2026년 10월 예전 원고.txt", oldRaw, "text/plain", null, null, "book");
    stored("기록.txt", "회의 일시: 2026-12-01T10:00" + NL + NL + "원문 내용", "text/plain", null, null, "meeting");

    const s = spawnSession();
    const api = s.ctx.window.PadiemCouncilApps;
    await api.init();
    await sleep(60);
    const meetingBtn = s.root.querySelectorAll(".council-card-select")
      .find((b) => b.dataset.tool === "meeting");
    if (meetingBtn) await meetingBtn.dispatch("click");
    await sleep(100);

    // Text downloads build a Blob; capture its parts so the .txt bytes can be read.
    const createdBlobs = [];
    s.ctx.URL.createObjectURL = (blob) => { createdBlobs.push(blob); return "blob:fixture"; };
    const grab = async (id) => {
      downloads.length = 0;
      downloadDetails.length = 0;
      createdBlobs.length = 0;
      await find(s, id).dispatch("click");
      await sleep(20);
      return {
        names: downloads.slice(),
        details: downloadDetails.map((d) => ({
          name: d.download,
          bytes: d.bytes ? Buffer.from(d.bytes).toString("base64") : null,
        })),
        textBlob: createdBlobs.map((b) => (b && b.parts ? b.parts.map(String).join("") : "")).join(""),
      };
    };
    const bookStored = () => storedFiles.find((f) => f.id === bookFile.id);

    // 1) 옛 저장본을 연다 — 화면 표시는 정리, 서버 저장본은 그대로.
    const openBtn = s.root.querySelectorAll(".council-book-open")
      .find((b) => b.getAttribute("data-file-id") === String(bookFile.id));
    if (!openBtn) throw new Error("saved book row missing");
    await openBtn.dispatch("click");
    await sleep(80);
    const reopened = {
      output: find(s, "councilBookOutput").value,
      resultHidden: find(s, "councilBookResult").hidden,
      storedText: bookStored().text,
      fileMutations: requests
        .filter((r) => r.method !== "GET" && String(r.url).indexOf("/files") >= 0)
        .map((r) => r.method + " " + r.url),
    };

    // 2) 열기만 한 상태의 내려받기 (.hwpx/.docx/.txt) 도 정리된 글.
    const hwpxReopen = await grab("councilBookDownloadHwpx");
    const docxReopen = await grab("councilBookDownloadDocx");
    const txtReopen = await grab("councilBookDownload");
    const storedAfterReopenDownloads = bookStored().text;

    // 3) 옛 원고를 다시 저장하면 정리된 글이 새 파일로 저장되고 옛 파일은 그대로.
    await find(s, "councilBookSave").dispatch("click");
    await sleep(120);
    const reopenedSaved = {
      oldStoredText: bookStored().text,
      books: storedFiles.filter((f) => f.doc_kind === "book")
        .map((f) => ({ id: f.id, name: f.name, text: f.text })),
    };

    // 4) 새로 생성: 초안·대조본 모두 홑별표 기울임을 정리한다.
    const dirtyDraft = [
      "1. *근거 기록: 기록.txt* 활동집 초안",
      "",
      "*강조* 문장과 3*4 계산, 3 * 4 곱셈, 3*4*5 계산, * 홀로 별표",
      "* 첫째 목록",
      "- 둘째 목록",
      "*짝없는 별표",
    ].join(NL);
    const dirtyChecked = [
      "1. *고친 근거 기록* 고친 활동집",
      "",
      "*고친 강조* 문장과 3*4 계산, 3 * 4 곱셈, 3*4*5 계산, * 홀로 별표",
      "* 고친 목록",
      "- 고친 둘째",
      "*짝없는 별표",
      "",
      "고친 곳: 2",
    ].join(NL);
    // #10344 1: 같은 이유로 "근거 기록:" 줄은 대조 요청 글에서도 빠진다.
    const cleanedDraft = [
      "강조 문장과 3*4 계산, 3 * 4 곱셈, 3*4*5 계산, * 홀로 별표",
      "· 첫째 목록",
      "· 둘째 목록",
      "*짝없는 별표",
    ].join(NL);
    const cleanedChecked = [
      "1. 고친 근거 기록 고친 활동집",
      "",
      "고친 강조 문장과 3*4 계산, 3 * 4 곱셈, 3*4*5 계산, * 홀로 별표",
      "· 고친 목록",
      "· 고친 둘째",
      "*짝없는 별표",
    ].join(NL);
    chatPayloads.length = 0;
    chatResponseOverride = [sseResponse([dirtyDraft]), sseResponse([dirtyChecked])];
    const cb = find(s, "councilMeetingArchive").querySelector(".council-book-check");
    cb.checked = true;
    await find(s, "councilBookGenerate").dispatch("click");
    await sleep(120);
    const prompts = chatPayloads.map((p) => (p && p.messages && p.messages[0] ? p.messages[0].content : ""));
    const generated = {
      output: find(s, "councilBookOutput").value,
      fact: text(find(s, "councilBookFactResult")),
      prompt2: prompts[1] || "",
    };
    const hwpxGen = await grab("councilBookDownloadHwpx");
    const docxGen = await grab("councilBookDownloadDocx");
    const txtGen = await grab("councilBookDownload");
    const countBeforeGenSave = storedFiles.length;
    await find(s, "councilBookSave").dispatch("click");
    await sleep(120);
    const generatedSaved = {
      saved: storedFiles.slice(countBeforeGenSave)
        .map((f) => ({ id: f.id, name: f.name, doc_kind: f.doc_kind, text: f.text })),
      allBooks: storedFiles.filter((f) => f.doc_kind === "book")
        .map((f) => ({ id: f.id, name: f.name, text: f.text })),
    };
    chatResponseOverride = null;
    return {
      oldRaw, oldCleaned, cleanedDraft, cleanedChecked,
      reopened,
      reopenDownloads: {
        hwpx: hwpxReopen, docx: docxReopen, txt: txtReopen, storedAfter: storedAfterReopenDownloads,
      },
      reopenedSaved,
      generated,
      genDownloads: { hwpx: hwpxGen, docx: docxGen, txt: txtGen },
      generatedSaved,
      alerts, pageErrors,
    };
  },
  async firstuse_doc_titles_1222() {
    // #10262 1: 다시 연 원고의 문서 제목은 폼이 아니라 저장된 파일 이름에서 온다.
    // 한글(HWPX)·워드(DOCX)·내 PC에 저장 모두. 새로 생성하면 지금처럼 폼 값.
    // SNS·회의정리·활동집은 다시 연 상태에서 제목이 그대로인지 함께 본다.
    authState = { authenticated: true, user: { name: "테스트 사용자" } };
    storedFiles.length = 0;
    requests.length = 0;
    chatPayloads.length = 0;
    alerts.length = 0;
    pageErrors.length = 0;
    downloads.length = 0;
    downloadDetails.length = 0;
    binaryUploads.length = 0;
    pcSavesPosted.length = 0;
    binaryUploadFail = false;
    pcSaveFails = false;
    const NL = String.fromCharCode(10);
    const speechMain = stored("축사_원래행사_2026-12-01.txt",
      "존경하는 주민 여러분," + NL + NL + "감사의 말씀을 드립니다.", "text/plain", null, null, "speech");
    const speechNum = stored("축사_가을큰잔치_2026-12-05 (2).txt",
      "두 번째 저장본 본문입니다.", "text/plain", null, null, "speech");
    const speechPlain = stored("내가쓴글.txt",
      "이름에 날짜가 없는 원고입니다.", "text/plain", null, null, "speech");
    stored("SNS_인스타그램_원래행사_2026-12-21.txt", "인스타 저장 본문", "text/plain", null, null, "sns");
    stored("원래 회의.txt", "회의 일시: 2026-12-01T10:00" + NL + NL + "원래 회의 본문",
      "text/plain", null, null, "meeting");
    const savedBook = stored("활동집 - 2026년 10월 예전 원고.txt", "1. 옛 활동집 제목" + NL + NL + "책 본문",
      "text/plain", null, null, "book");
    pcLinks = [{
      link_id: "pclink_" + "1".repeat(32), label: "내 PC", state: "active",
      mesh_node_id: "node/meshdomain1/qa-pc",
      roots: [{ state: "active", path: "C:/Users/qa" }],
    }];
    const pcFileNames = [];
    const exchange = {
      open(options) {
        pcFileNames.push(options.fileName || "");
        void fetch("/api/pc/save", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ path: "문서/2026", file_id: options.fileId }),
        }).then(async (res) => {
          const body = await res.json();
          if (body.ok !== true) return;
          if (options.onSave) options.onSave(body.saved || {}, "문서");
        });
      },
    };
    const s = spawnSession({ PadiemPcFileExchange: exchange });
    const api = s.ctx.window.PadiemCouncilApps;
    await api.init();
    await sleep(80);
    const b64 = (buf) => (buf ? Buffer.from(buf).toString("base64") : null);
    const grab = async (ids) => {
      const out = {};
      for (const id of ids) {
        downloads.length = 0;
        downloadDetails.length = 0;
        await find(s, id).dispatch("click");
        await sleep(30);
        out[id] = {
          names: downloads.slice(),
          detail: downloadDetails.map((d) => ({ name: d.download, bytes: b64(d.bytes) })),
        };
      }
      return out;
    };
    const speechIds = ["councilSpeechDownloadHwpx", "councilSpeechDownloadDocx", "councilSpeechDownload"];
    const rowTitle = (b) => b.title || b.getAttribute("title") || "";
    const openSpeech = async (file) => {
      const row = find(s, "councilSpeechSaved").querySelectorAll(".council-saved-open")
        .find((b) => rowTitle(b) === file.name);
      if (!row) throw new Error("saved speech row missing: " + file.name);
      await row.dispatch("click");
      await sleep(60);
    };
    const lastUpload = () => {
      const up = binaryUploads[binaryUploads.length - 1];
      return up ? { name: up.name, mediaType: up.mediaType, docKind: up.docKind, bytes: b64(up.bytes) } : null;
    };
    const pcSave = async (label) => {
      await find(s, "councilSpeechPcSave").dispatch("click");
      await sleep(20);
      const chooser = find(s, "councilSpeechResult").querySelector(".council-pc-format-choice");
      await chooser.querySelectorAll("button").find((b) => text(b) === label).dispatch("click");
      await sleep(60);
      return lastUpload();
    };
    const out = {};

    // 1) 다시 연 축사 — 내려받기 셋 + 내 PC에 저장(한글·워드).
    await api.select("speech", false);
    await sleep(60);
    await openSpeech(speechMain);
    out.mainOpened = find(s, "councilSpeechOutput").value;
    out.mainDownloads = await grab(speechIds);
    out.mainPcHwpx = await pcSave("한글");
    out.mainPcDocx = await pcSave("워드");
    out.mainPcNames = pcFileNames.slice();

    // 2) " (2)" 저장본과 날짜가 없는 이름.
    await openSpeech(speechNum);
    out.numberedDownloads = await grab(["councilSpeechDownloadHwpx"]);
    await openSpeech(speechPlain);
    out.plainDownloads = await grab(["councilSpeechDownloadDocx"]);

    // 3) 새로 생성하면 지금처럼 폼의 행사명이 제목. (생성은 reopenedName 을 비운다)
    const sf = find(s, "councilSpeechForm");
    sf.querySelector("[name=event]").value = "새 행사";
    sf.querySelector("[name=date]").value = "2026-12-22";
    await sf.dispatch("submit");
    await sleep(120);
    out.freshOutput = find(s, "councilSpeechOutput").value;
    out.freshDownloads = await grab(["councilSpeechDownloadHwpx"]);

    // 4) SNS — 다시 열면 저장 이름의 플랫폼 제목 그대로.
    await api.select("sns", false);
    await sleep(60);
    const snsRow = find(s, "councilSnsSaved").querySelectorAll(".council-saved-open")
      .find((b) => rowTitle(b) === "SNS_인스타그램_원래행사_2026-12-21.txt");
    await snsRow.dispatch("click");
    await sleep(60);
    out.snsReopened = await grab(["councilSnsDownloadHwpx"]);
    out.snsTitleText = text(find(s, "councilSnsResultTitle"));

    // 5) 회의정리 — 다시 열면 저장 이름이 회의명 칸으로 돌아오고 문서 제목도 그것.
    await api.select("meeting", false);
    await sleep(60);
    const mRow = find(s, "councilMeetingArchive").querySelectorAll(".council-archive-item button")
      .find((b) => deepText(b).indexOf("원래 회의") >= 0);
    await mRow.dispatch("click");
    await sleep(60);
    out.meetingTitleField = find(s, "councilMeetingForm").querySelector("[name=title]").value;
    out.meetingReopened = await grab(["councilMeetingDownloadHwpx"]);

    // 6) 활동집 — 다시 열어도 첫 줄에서 제목.
    const openBook = s.root.querySelectorAll(".council-book-open")
      .find((b) => b.getAttribute("data-file-id") === String(savedBook.id));
    await openBook.dispatch("click");
    await sleep(60);
    out.bookReopened = await grab(["councilBookDownloadHwpx"]);

    // 7) 새 형식(제목 한 줄)과 옛 형식(제목 후보) 첫 줄 모두에서 제목·파일 이름이 맞다.
    find(s, "councilBookOutput").value = "《두 번의 회의, 하나의 잔치: 오곡리 경로잔치 기록》" + NL + NL + "본문";
    out.bookNewFormat = await grab(["councilBookDownloadHwpx", "councilBookDownload"]);
    find(s, "councilBookOutput").value = "1. 책·활동집 제목 후보 3개" + NL + NL + "본문";
    out.bookOldFormat = await grab(["councilBookDownloadHwpx"]);

    return { ...out, alerts, pageErrors };
  },
  async firstuse_offtopic_1222() {
    // #10262 5: 입력과 무관한 결과 알림 — 생성이 끝난 뒤에만, 비교 기준은 생성 당시 입력값.
    // 저장·복사·내려받기는 막지 않고 알림 문구는 그 글에 들어가지 않는다. 활동집에는 없다.
    authState = { authenticated: true, user: { name: "테스트 사용자" } };
    storedFiles.length = 0;
    requests.length = 0;
    chatPayloads.length = 0;
    alerts.length = 0;
    pageErrors.length = 0;
    downloads.length = 0;
    downloadDetails.length = 0;
    streamDelayMs = 0;
    pcLinks = [];
    const NL = String.fromCharCode(10);
    const NOTICE = "입력한 내용과 다른 글일 수 있습니다. 확인한 뒤 써 주세요.";
    const OFFTOPIC = "오늘은 날씨가 참 좋습니다. 산책하기 좋은 하루입니다. 커피 한 잔과 함께 책을 읽었습니다.";
    stored("축사_지난행사_2026-12-01.txt", "지난 축사 저장 본문입니다.", "text/plain", null, null, "speech");
    stored("SNS_인스타그램_지난행사_2026-12-01.txt", "지난 인스타 저장 본문입니다.", "text/plain", null, null, "sns");
    stored("지난 회의.txt", "회의 일시: 2026-12-01T10:00" + NL + NL + "지난 회의 원문", "text/plain", null, null, "meeting");
    const s = spawnSession();
    const api = s.ctx.window.PadiemCouncilApps;
    await api.init();
    await sleep(80);
    const createdBlobs = [];
    s.ctx.URL.createObjectURL = (blob) => { createdBlobs.push(blob); return "blob:fixture"; };
    const notice = (resultId) => {
      const node = s.root._descendants().find((n) => n.id === resultId + "Offtopic");
      return node ? { hidden: !!node.hidden, text: text(node), role: node.getAttribute("role") } : null;
    };
    const setValue = async (node, value, type) => { node.value = value; await node.dispatch(type || "input"); await sleep(10); };
    const b64 = (bytes) => (bytes ? Buffer.from(bytes).toString("base64") : null);
    const grabTxt = async (id) => {
      downloads.length = 0; downloadDetails.length = 0; createdBlobs.length = 0;
      await find(s, id).dispatch("click");
      await sleep(25);
      return { names: downloads.slice(), text: createdBlobs.map((b) => (b && b.parts ? b.parts.map(String).join("") : "")).join("") };
    };
    const grabDoc = async (id) => {
      downloads.length = 0; downloadDetails.length = 0;
      await find(s, id).dispatch("click");
      await sleep(25);
      return { names: downloads.slice(), bytes: downloadDetails.length ? b64(downloadDetails[0].bytes) : null };
    };
    const out = { noticeText: NOTICE, offtopic: OFFTOPIC };

    // ── 축사 ──
    await api.select("speech", false);
    await sleep(60);
    const sf = find(s, "councilSpeechForm");
    sf.querySelector("[name=event]").value = "오곡리 경로잔치";
    // 1) 생성 중에는 안 보이고, 끝난 뒤 무관한 글이면 보인다.
    streamDelayMs = 90;
    chatResponseOverride = [sseResponse([OFFTOPIC.slice(0, 24), OFFTOPIC.slice(24)])];
    await sf.dispatch("submit");
    await sleep(120);
    out.speechDuring = { resultHidden: find(s, "councilSpeechResult").hidden, notice: notice("councilSpeechResult") };
    await sleep(420);
    streamDelayMs = 0;
    out.speechOfftopic = { resultHidden: find(s, "councilSpeechResult").hidden, notice: notice("councilSpeechResult"), output: find(s, "councilSpeechOutput").value };
    // 저장 본문에는 알림 문구가 없다.
    const speechBefore = storedFiles.length;
    await find(s, "councilSpeechSave").dispatch("click");
    await sleep(120);
    out.speechSaved = storedFiles.slice(speechBefore).map((f) => ({ name: f.name, hasNotice: String(f.text || "").indexOf(NOTICE) >= 0, text: f.text }));
    out.speechTxt = await grabTxt("councilSpeechDownload");
    out.speechHwpx = await grabDoc("councilSpeechDownloadHwpx");
    out.speechDocx = await grabDoc("councilSpeechDownloadDocx");
    // 2) 결과 글을 고쳐 행사명 낱말이 들어가면 사라진다.
    await setValue(find(s, "councilSpeechOutput"), OFFTOPIC + " 오곡리 경로잔치 이야기");
    out.speechAfterEdit = notice("councilSpeechResult");
    // 3) 다시 생성해 맞는 글이 오면 사라진다.
    chatResponseOverride = [sseResponse(["존경하는 오곡리 주민 여러분, 오곡리 경로잔치에 오신 것을 환영합니다."])];
    await sf.dispatch("submit");
    await sleep(120);
    out.speechMatched = { notice: notice("councilSpeechResult"), output: find(s, "councilSpeechOutput").value };
    // 4) 띄어쓰기만 다른 행사명: 결과에 붙어 있어도 맞는 글로 본다.
    chatResponseOverride = [sseResponse(["오곡리경로잔치가 열렸습니다. 함께해요."])];
    await sf.dispatch("submit");
    await sleep(120);
    out.speechNoSpace = notice("councilSpeechResult");
    // 5) 비교 기준은 생성 당시 입력값: 생성 뒤 폼의 행사명을 결과에 있는 낱말로 바꿔도 알림은 그대로.
    chatResponseOverride = [sseResponse([OFFTOPIC])];
    await sf.dispatch("submit");
    await sleep(120);
    sf.querySelector("[name=event]").value = "날씨";
    await sleep(20);
    out.speechSnapshot = notice("councilSpeechResult");
    // 6) 두 글자 이상 낱말이 없으면 행사명 전체로 비교한다.
    sf.querySelector("[name=event]").value = "봄";
    chatResponseOverride = [sseResponse(["가을이 깊어갑니다."])];
    await sf.dispatch("submit");
    await sleep(120);
    out.speechShortMiss = notice("councilSpeechResult");
    chatResponseOverride = [sseResponse(["봄맞이 축제에 오신 것을 환영합니다."])];
    await sf.dispatch("submit");
    await sleep(120);
    out.speechShortHit = notice("councilSpeechResult");
    // 7) 목록에서 다시 열면 남아 있던 알림도 지운다.
    chatResponseOverride = [sseResponse([OFFTOPIC])];
    await sf.dispatch("submit");
    await sleep(120);
    out.speechBeforeReopen = notice("councilSpeechResult");
    const speechRow = find(s, "councilSpeechSaved").querySelectorAll(".council-saved-open")
      .find((b) => (b.title || b.getAttribute("title")) === "축사_지난행사_2026-12-01.txt");
    await speechRow.dispatch("click");
    await sleep(60);
    out.speechReopen = notice("councilSpeechResult");

    // ── SNS ──
    await api.select("sns", false);
    await sleep(60);
    const nf = find(s, "councilSnsForm");
    nf.querySelector("[name=event]").value = "오곡리 경로잔치";
    nf.querySelector("[name=content]").value = "어르신 초청 점심 대접";
    chatResponseOverride = [sseResponse([OFFTOPIC])];
    await nf.dispatch("submit");
    await sleep(120);
    out.snsOfftopic = {
      notice: notice("councilSnsResult"),
      outputHidden: find(s, "councilSnsOutput").hidden,
      previewHidden: find(s, "councilSnsPreview").hidden,
    };
    // 글 편집 화면에서도 보인다.
    await find(s, "councilSnsEdit").dispatch("click");
    await sleep(30);
    out.snsEditing = { notice: notice("councilSnsResult"), outputHidden: find(s, "councilSnsOutput").hidden };
    // 결과 글을 고쳐 행사명 낱말이 들어가면 사라진다.
    await setValue(find(s, "councilSnsOutput"), OFFTOPIC + " 오곡리");
    out.snsAfterEdit = notice("councilSnsResult");
    chatResponseOverride = [sseResponse(["오곡리 경로잔치에서 어르신을 모셨습니다."])];
    await nf.dispatch("submit");
    await sleep(120);
    out.snsMatched = notice("councilSnsResult");
    // 저장 본문에 알림 문구 없음, 저장한 뒤 다시 연 원고에도 없음.
    chatResponseOverride = [sseResponse([OFFTOPIC])];
    await nf.dispatch("submit");
    await sleep(120);
    out.snsBeforeSave = { notice: notice("councilSnsResult"), output: find(s, "councilSnsOutput").value };
    const snsBefore = storedFiles.length;
    await find(s, "councilSnsSave").dispatch("click");
    await sleep(150);
    out.snsSaved = storedFiles.slice(snsBefore).map((f) => ({ name: f.name, hasNotice: String(f.text || "").indexOf(NOTICE) >= 0, text: f.text }));
    const snsRow = find(s, "councilSnsSaved").querySelectorAll(".council-saved-open")
      .find((b) => (b.title || b.getAttribute("title")) === "SNS_인스타그램_지난행사_2026-12-01.txt");
    await snsRow.dispatch("click");
    await sleep(60);
    out.snsReopen = notice("councilSnsResult");

    // ── 회의정리 ──
    await api.select("meeting", false);
    await sleep(60);
    const mf = find(s, "councilMeetingForm");
    mf.querySelector("[name=title]").value = "주민 간담회";
    mf.querySelector("[name=content]").value = "도로 보수 논의";
    chatResponseOverride = [sseResponse([OFFTOPIC])];
    await mf.dispatch("submit");
    await sleep(120);
    out.meetingOfftopic = notice("councilMeetingResult");
    chatResponseOverride = [sseResponse(["주민 간담회에서 도로 보수 논의가 있었습니다."])];
    await mf.dispatch("submit");
    await sleep(120);
    out.meetingMatched = notice("councilMeetingResult");
    // 세 글자 이상 낱말이 없으면 알리지 않는다.
    mf.querySelector("[name=title]").value = "회의";
    mf.querySelector("[name=content]").value = "안녕 참 좋아";
    chatResponseOverride = [sseResponse([OFFTOPIC])];
    await mf.dispatch("submit");
    await sleep(120);
    out.meetingNoTokens = notice("councilMeetingResult");
    // 다시 연 회의 기록에는 알림 없음.
    mf.querySelector("[name=title]").value = "주민 간담회";
    mf.querySelector("[name=content]").value = "도로 보수 논의";
    chatResponseOverride = [sseResponse([OFFTOPIC])];
    await mf.dispatch("submit");
    await sleep(120);
    out.meetingBeforeReopen = notice("councilMeetingResult");
    const mRow = find(s, "councilMeetingArchive").querySelectorAll(".council-archive-item button")
      .find((b) => deepText(b).indexOf("지난 회의") >= 0);
    await mRow.dispatch("click");
    await sleep(60);
    const openYes = s.root._descendants().find((n) => n.id === "councilArchiveOpenYes");
    if (openYes) { await openYes.dispatch("click"); await sleep(60); }
    out.meetingReopen = notice("councilMeetingResult");
    // 활동집에는 알림 자리가 없다.
    out.bookHasNotice = s.root._descendants().some((n) => n.id === "councilBookResultOfftopic");

    streamDelayMs = 0;
    chatResponseOverride = null;
    return { ...out, alerts, pageErrors };
  },
  async single_login_1222() {
    // #10280: 로그인 전에는 창 없이 공통 로그인으로 바로 이동한다 — 단추·카드·메뉴·검색
    // 어느 길로 들어와도 주소는 하나이고, 고른 도구를 적어 둔다. 두 번 눌러도 한 번만
    // 옮겨 가고, 비밀번호 요청은 나가지 않는다. 서버가 상태를 답하지 못하면 옮기지 않고
    // 창에 알리며 로그인 단추를 숨긴다. 다시 누르면 상태를 한 번 더 확인한다.
    const LOGIN_URL = "/auth/shared/start?return_to=%2Fapps%2Fcouncil%2F";
    authState = { authenticated: false, methods: { password: true, google: true }, session_state: "guest" };
    loginOutcome = null; authStatusQueue = null; authStatusOutcome = null; fetchRejects = null;
    storedFiles.length = 0; requests.length = 0; loginAttempts.length = 0;
    alerts.length = 0; pageErrors.length = 0;
    const fresh = () => {
      const moves = []; const bag = {};
      const s = spawnSession({
        location: { hash: "", assign: (url) => moves.push(url) },
        localStorage: { getItem: (k) => (k in bag ? bag[k] : null), setItem: (k, v) => { bag[k] = String(v); } },
      });
      return { s, moves, bag };
    };
    const out = { loginUrl: LOGIN_URL };
    // 1) '로그인' 단추 — 두 번 눌러도 한 번만 옮긴다.
    {
      const { s, moves, bag } = fresh();
      await s.ctx.window.PadiemCouncilApps.init();
      await sleep(20);
      await find(s, "councilAuthAction").dispatch("click");
      await sleep(20);
      await find(s, "councilAuthAction").dispatch("click");
      await sleep(20);
      out.loginButton = { moves: moves.slice(), remembered: bag["padiem-council-tool"] || "",
        panelHidden: find(s, "councilAuthPanel").hidden };
    }
    // 2) 카드 단추(회의정리)
    {
      const { s, moves, bag } = fresh();
      const api = s.ctx.window.PadiemCouncilApps;
      await api.init();
      await sleep(20);
      const button = s.root.querySelectorAll(".council-card-select").find((b) => b.dataset.tool === "meeting");
      await button.dispatch("click");
      await sleep(20);
      await button.dispatch("click");
      await sleep(20);
      out.cardButton = { moves: moves.slice(), remembered: bag["padiem-council-tool"] || "",
        pending: api.state().pending, anyToolBuilt: Boolean(s.root._descendants().find((n) => n.id === "councilMeetingForm")),
        panelHidden: find(s, "councilAuthPanel").hidden };
    }
    // 3) 상단 메뉴(SNS)
    {
      const { s, moves, bag } = fresh();
      await s.ctx.window.PadiemCouncilApps.init();
      await sleep(20);
      const item = s.root.querySelectorAll("[data-nav]").find((n) => n.getAttribute("data-nav") === "sns");
      await item.dispatch("click");
      await sleep(20);
      out.topMenu = { moves: moves.slice(), remembered: bag["padiem-council-tool"] || "",
        panelHidden: find(s, "councilAuthPanel").hidden };
    }
    // 4) 검색(축사)
    {
      const { s, moves, bag } = fresh();
      await s.ctx.window.PadiemCouncilApps.init();
      await sleep(20);
      find(s, "councilSearch").value = "축사";
      await find(s, "councilSearchForm").dispatch("submit");
      await sleep(20);
      out.search = { moves: moves.slice(), remembered: bag["padiem-council-tool"] || "",
        panelHidden: find(s, "councilAuthPanel").hidden };
    }
    out.loginAttempts = loginAttempts.length;
    authState = { authenticated: true, user: { name: "테스트 사용자", email: "council@example.test" } };
    return { ...out, endpoints: endpointSet(), alerts, pageErrors };
  },
  async single_login_unavailable_1222() {
    // #10280 2: 서버가 로그인 상태를 답하지 못하면 옮기지 않고 창에 알리며 로그인 단추를
    // 숨긴다. '로그인'을 다시 누르면 상태를 한 번 더 확인하고, 서버가 답하면 그대로 진행한다.
    const LOGIN_URL = "/auth/shared/start?return_to=%2Fapps%2Fcouncil%2F";
    const fault = () => ({ ok: false, status: 500, json: async () => { throw new Error("HTML, not JSON"); } });
    const signedOut = () => json({ authenticated: false, session_state: "guest", methods: { password: true } });
    authState = { authenticated: false, methods: { password: true }, session_state: "guest" };
    loginOutcome = null; authStatusQueue = null; fetchRejects = null;
    authStatusOutcome = fault();
    storedFiles.length = 0; requests.length = 0; loginAttempts.length = 0;
    alerts.length = 0; pageErrors.length = 0;
    const moves = []; const bag = {};
    const s = spawnSession({
      location: { hash: "", assign: (url) => moves.push(url) },
      localStorage: { getItem: (k) => (k in bag ? bag[k] : null), setItem: (k, v) => { bag[k] = String(v); } },
    });
    const api = s.ctx.window.PadiemCouncilApps;
    const first = await api.init();
    await sleep(20);
    const readsAfterInit = statusReads;
    await s.root.querySelectorAll(".council-card-select").find((b) => b.dataset.tool === "sns").dispatch("click");
    await sleep(20);
    const blocked = {
      initUnavailable: Boolean(first.unavailable), unavailable: api.state().unavailable === true,
      moves: moves.slice(), panelHidden: find(s, "councilAuthPanel").hidden,
      status: text(find(s, "councilAuthStatus")),
      linkHidden: find(s, "councilAuthLoginLink").hidden,
      hintHidden: find(s, "councilAuthNewTabHint").hidden,
      readsAfterInit, readsAfterPick: statusReads,
      anyToolBuilt: Boolean(s.root._descendants().find((n) => n.id === "councilSnsForm")),
    };
    // 다시 눌러도 아직 서버가 답하지 못하면 그대로 알림, 이동은 없다.
    await find(s, "councilAuthAction").dispatch("click");
    await sleep(30);
    const still = {
      moves: moves.slice(), panelHidden: find(s, "councilAuthPanel").hidden,
      status: text(find(s, "councilAuthStatus")), linkHidden: find(s, "councilAuthLoginLink").hidden,
      reads: statusReads,
    };
    // 이번에는 서버가 '로그인 전'이라고 답한다 — 고른 도구를 적어 두고 공통 로그인으로 간다.
    authStatusOutcome = signedOut();
    await find(s, "councilAuthAction").dispatch("click");
    await sleep(40);
    const proceeded = {
      moves: moves.slice(), remembered: bag["padiem-council-tool"] || "",
      reads: statusReads, panelHidden: find(s, "councilAuthPanel").hidden,
      loginUrl: LOGIN_URL,
    };
    authStatusQueue = null; authStatusOutcome = null;
    return { blocked, still, proceeded, loginAttempts: loginAttempts.length, alerts, pageErrors };
  },
});


// #10344 (2026-12-24): 활동집 근거·확인 글 분리, 요청 글의 지어낸 문장 줄이기,
// SNS 날짜·장소 줄, 기간 안내. Pure builders and the split helper only; the
// screen behaviour lives in the Playwright module.
Object.assign(SCENARIOS, {
  async round_1224_pure() {
    const s = spawnSession();
    const api = s.ctx.window.PadiemCouncilApps;
    const m = api.meeting;
    const contents = ["[기록: 가온동 준비 회의.txt]\n회의 일시: 2026-12-10T14:00\n본문"];
    const NL = String.fromCharCode(10);
    const cases = {
      marker: ["본문 한 문단입니다.", "", "[확인할 곳]", "1장: 가온동 준비 회의.txt — 행사 일시 확인", "2장: 가온동 경로당 간담회.txt — 난방비 기한 확인"].join(NL),
      bareLine: ["1장. 준비", "", "행사는 12월 27일 오후 2시로 했다.", "근거 기록: 가온동 준비 회의.txt, 가온동 경로당 간담회.txt", "마무리 인사."].join(NL),
      lineEnd: ["행사는 2층 강당에서 열기로 했다 (근거: 가온동 준비 회의.txt).", "다음 간담회는 1월 초로 했다."].join(NL),
      duplicate: ["A 문단 (근거: 가온동 준비 회의.txt).", "근거 기록: 가온동 준비 회의.txt"].join(NL),
      keepOther: ["회의 일시(2026-12-10 오후 2시)는 그대로 둔다 (확인 필요 없음).", "(근거 없음) 표시도 남긴다."].join(NL),
      plain: ["그냥 본문.", "두 번째 줄."].join(NL),
      partial: ["본문 한 줄.", "", "[확"].join(NL),
      oldLine: ["1장 본문.", "근거: 가온동 준비 회의.txt, 가온동 경로당 간담회.txt", "근거: 지방자치법 제28조"].join(NL),
      innerParen: ["장소는 강당이다 (근거: 가온동 준비 회의 (2).txt)."].join(NL),
      bareMark: ["본문 한 줄.", "", "확인할 곳:", "1장: 가온동 준비 회의.txt — 날짜"].join(NL),
      markInSentence: ["확인할 곳: 주차장 두 곳을 다음 회의에서 정한다."].join(NL),
      partialFull: ["본문 한 줄.", "", "[확인할 곳]", "1장: 가온동 준비 회의.txt — 날짜"].join(NL),
    };
    const out = {
      bookPrompt: m.buildBookPrompt(contents),
      factPrompt: m.buildBookFactCheckPrompt(contents, "초안 본문"),
      sns: {},
      split: {},
    };
    const formOf = (fields) => toForm(fields);
    out.speech = api.speech.buildPrompt(formOf({ event: "가온동 행사" }));
    out.blogPhoto = api.sns.buildPrompt(formOf({ event: "가온동 행사", content: "내용" }), "blog", [{ name: "secret-name.jpg" }]);
    for (const platform of ["blog", "facebook", "instagram"]) {
      out.sns[platform] = {
        with: api.sns.buildPrompt(formOf({ event: "가온동 행사", whenwhere: "2026-12-27 오후 2시, 주민센터", content: "내용" }), platform, []),
        without: api.sns.buildPrompt(formOf({ event: "가온동 행사", whenwhere: "", content: "내용" }), platform, []),
      };
    }
    for (const [key, text] of Object.entries(cases)) {
      const r = m.splitBookDraft(text);
      out.split[key] = { body: r.body, notes: r.notes };
    }
    const first = { body: "첫 초안", notes: ["첫 확인 글"] };
    const plain = (r) => ({ body: r.body, notes: r.notes, count: r.count });
    out.merge = {
      countBeforeMark: plain(m.mergeBookCheck(first, ["고친 본문.", "", "고친 곳: 3", "", "[확인할 곳]", "1장: 기록.txt — 날짜"].join(NL))),
      noNotes: plain(m.mergeBookCheck(first, ["고친 본문.", "", "고친 곳: 0"].join(NL))),
      empty: plain(m.mergeBookCheck(first, "고친 곳: 2")),
    };
    return out;
  },
});
