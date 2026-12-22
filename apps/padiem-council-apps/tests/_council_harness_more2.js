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
    const oldCleaned = [
      "1. 근거 기록: 기록.txt 예전 활동집",
      "",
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
      .find((b) => String(b.textContent).indexOf(bookFile.name) === 0);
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
    const cleanedDraft = [
      "1. 근거 기록: 기록.txt 활동집 초안",
      "",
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
    stored("활동집 - 2026년 10월 예전 원고.txt", "1. 옛 활동집 제목" + NL + NL + "책 본문",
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
      .find((b) => String(b.textContent).indexOf("활동집 - 2026년 10월 예전 원고.txt") === 0);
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
});
