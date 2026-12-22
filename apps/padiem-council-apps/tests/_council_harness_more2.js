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
});
