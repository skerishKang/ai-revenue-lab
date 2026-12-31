// Scenarios split out of _council_harness.js to keep each test file under the
// #9347 size cap. This file is evaluated INSIDE _council_harness.js (direct eval),
// so the scenarios share the harness's fake DOM, fetch recorder and state.
// Do not run it on its own.
Object.assign(SCENARIOS, {
  async pc_import() {
    // 2026-11-02: 축사·SNS 참고 글의 "내 PC에서 가져오기"가 문서까지 잡는다.
    // 텍스트(.txt·.md)는 기존 /api/pc/reference 읽기, 문서(.hwpx·.docx·.pdf)는
    // /api/pc/file 원본 바이트 → #6584 tus 프로젝트 파일 경로 → Chat 추출 결과
    // (GET …/files/{id}의 file.content). 구형 .hwp는 #6598 사유 코드 문장으로
    // 거절하고, 다른 계정의 PC 파일은 서버 404 뒤 조용한 안내로 끝난다.
    authState = { authenticated: true, user: { name: "테스트 사용자" } };
    pcLinks = [{ state: "active" }];
    pcReferenceText = "예전 인사말 원고입니다. 문체를 참고하세요.";
    pcReferenceName = "예전 인사말.md";
    pcReferenceReads.length = 0;
    pcDispatches.length = 0;
    storedFiles.length = 0;
    pcFileBytes = { "pc-doc-hwpx": new Uint8Array([0x50, 0x4b, 0x03, 0x04, 0x2d, 0x00]) };
    pcFileRefusals = { "pc-file-other-account": true };
    pcExtractedText = "문서에서 추출한 예전 축사 본문입니다.";
    const opened = [];
    const uploads = [];
    let pick = null;
    const exchange = {
      open(options) {
        opened.push({ accept: options.accept || null, mode: options.mode || "import" });
        if (options.onSelect && pick) {
          const chosen = pick;
          pick = null;
          options.onSelect(chosen);
        }
      },
    };
    const uploader = {
      upload(options) {
        if (pcUploadFails) return Promise.reject(new Error("project-upload-unavailable"));
        const file = options.file || {};
        uploads.push({
          name: file.name, projectId: options.projectId,
          mediaType: options.mediaType, byteCount: file.__bytes ? file.__bytes.length : 0,
        });
        const storedFile = stored("예전 축사.hwpx", pcExtractedText, options.mediaType);
        return Promise.resolve({ file: { id: storedFile.id, name: storedFile.name } });
      },
    };
    const state = { PadiemPcFileExchange: exchange, PadiemProjectFileUpload: uploader };
    const A = spawnSession(state);
    await A.ctx.window.PadiemCouncilApps.init();
    await sleep(30);
    await A.root.querySelectorAll(".council-card-select")[0].dispatch("click");
    await sleep(40);
    const form = find(A, "councilSpeechForm");
    const pickBtn = form.querySelector(".council-pc-ref-pick");
    const status = () => text(form.querySelector(".council-pc-ref-status"));
    const previews = () => form.querySelectorAll(".council-pc-ref-preview").map((n) => text(n));

    // 문서(.hwpx): 원본 바이트 → tus 프로젝트 파일 → Chat 추출 본문이 참고 글로.
    pick = { fileId: "pc-doc-hwpx", name: "예전 축사.hwpx" };
    await pickBtn.dispatch("click");
    await sleep(80);
    const doc = {
      accept: opened[0] ? opened[0].accept : null,
      dispatches: pcDispatches.slice(),
      upload: uploads[0] || null,
      preview: previews()[0] || "",
    };

    // 구형 .hwp: 어떤 읽기도 부르지 않고 #6598 사유 코드의 문장으로 거절한다.
    pick = { fileId: "pc-doc-hwp", name: "옛날 축사.hwp" };
    await pickBtn.dispatch("click");
    await sleep(40);
    const hwp = {
      status: status(),
      dispatchesAfter: pcDispatches.length,
      uploadsAfter: uploads.length,
      referenceReadsAfter: pcReferenceReads.length,
    };

    // 텍스트(.md): 기존 /api/pc/reference 읽기 그대로.
    pick = { fileId: "pc-doc-md", name: "예전 인사말.md" };
    await pickBtn.dispatch("click");
    await sleep(40);
    const textMd = {
      reads: pcReferenceReads.slice(),
      previews: previews(),
      status: status(),
    };

    // 다른 계정의 PC 파일: 서버가 소유자 범위 404로 거절 — 조용한 안내, 업로드 없음.
    pick = { fileId: "pc-file-other-account", name: "남의 문서.hwpx" };
    await pickBtn.dispatch("click");
    await sleep(40);
    const foreign = {
      status: status(),
      dispatchesAfter: pcDispatches.length,
      uploadsAfter: uploads.length,
    };

    // tus 업로드 실패: 기존 '프로젝트에 올리지 못했습니다' 안내.
    pcUploadFails = true;
    pick = { fileId: "pc-doc-hwpx", name: "예전 축사.hwpx" };
    await pickBtn.dispatch("click");
    await sleep(40);
    const uploadFail = { status: status(), uploadsAfter: uploads.length };
    pcUploadFails = false;

    // 추출 본문이 비면(서버가 빈 content를 답함) 참고 글로 넣지 않는다.
    pcExtractedText = "";
    pick = { fileId: "pc-doc-hwpx", name: "예전 축사.hwpx" };
    await pickBtn.dispatch("click");
    await sleep(60);
    const emptyDoc = { status: status() };
    pcExtractedText = "문서에서 추출한 예전 축사 본문입니다.";

    // SNS 참고 글도 같은 형식 필터를 건다.
    await A.ctx.window.PadiemCouncilApps.select("sns", false);
    await sleep(40);
    await find(A, "councilSnsForm").querySelector(".council-pc-ref-pick").dispatch("click");
    await sleep(40);
    const snsAccept = opened[opened.length - 1] ? opened[opened.length - 1].accept : null;

    // 2026-11-05: 회의정리도 가져온다 — 참고 글이 아니라 회의 원문이라 '회의 내용'
    // 칸에 들어가고(수정 가능), 그 칸이 그대로 프롬프트로 간다. 미리보기 없음.
    await A.ctx.window.PadiemCouncilApps.select("meeting", false);
    await sleep(40);
    const meetingForm = find(A, "councilMeetingForm");
    const meetingContent = meetingForm.querySelector("[name=content]");
    meetingContent.value = "직접 적은 첫 줄";
    pick = { fileId: "pc-doc-md", name: "예전 인사말.md" };
    await meetingForm.querySelector(".council-pc-ref-pick").dispatch("click");
    await sleep(40);
    meetingForm.querySelector("[name=title]").value = "원문 가져온 회의";
    const meetingCalls = chatPayloads.length;
    await meetingForm.dispatch("submit");
    await sleep(40);
    const meetingImport = {
      pickLabel: text(meetingForm.querySelector(".council-pc-ref-pick")),
      content: meetingContent.value,
      previews: meetingForm.querySelectorAll(".council-pc-ref-preview").length,
      names: meetingForm.querySelectorAll(".council-pc-ref-name").map((n) => text(n)),
      prompt: chatPayloads[meetingCalls] && chatPayloads[meetingCalls].messages
        ? chatPayloads[meetingCalls].messages[0].content : "",
    };

    // 두 참고 글이 모두 프롬프트로 간다.
    await A.ctx.window.PadiemCouncilApps.select("speech", false);
    await sleep(40);
    const speech = find(A, "councilSpeechForm");
    speech.querySelector("[name=event]").value = "문서 참고 검증";
    await speech.dispatch("submit");
    await sleep(40);
    const prompt = chatPayloads[chatPayloads.length - 1];
    const out = {
      meetingImport,
      doc, hwp, textMd, foreign, uploadFail, emptyDoc, snsAccept,
      speechPrompt: prompt && prompt.messages && prompt.messages[0] ? prompt.messages[0].content : "",
      endpoints: endpointSet(),
      alerts, pageErrors,
    };
    pcLinks = [];
    pcFileBytes = null;
    pcFileRefusals = null;
    pcReferenceText = "예전 축사 원고입니다. 문체를 참고하세요.";
    pcReferenceName = "예전 축사.txt";
    return out;
  },
  async photo_trash() {
    // 261220: SNS photo delete asks on a line under the row, moves the stored
    // photo to the 30-day trash, and the notice line under the photo bundle can
    // restore it in place (roster + preview redrawn). A failed restore keeps the
    // failure band with 다시 시도.
    authState = { authenticated: true, user: { name: "테스트 사용자" } };
    storedFiles.length = 0;
    trashedFiles.length = 0;
    requests.length = 0;
    alerts.length = 0;
    restoreFailureOverride = null;

    const A = spawnSession();
    await A.ctx.window.PadiemCouncilApps.init();
    await sleep(30);
    const formA = find(A, "councilSnsForm");
    formA.querySelector("[name=event]").value = "사진 휴지통 검증";
    formA.querySelector("[name=content]").value = "본문";
    const inputA = find(A, "councilSnsPhotoInput");
    inputA.files = [
      { name: "첫째.png", type: "image/png", __bytes: "one" },
      { name: "둘째.png", type: "image/png", __bytes: "two" },
      { name: "셋째.png", type: "image/png", __bytes: "three" },
    ];
    await inputA.dispatch("change");
    await sleep(80);
    // Make the preview visible through the real generation path.
    await formA.dispatch("submit");
    await sleep(40);

    const photoIds = storedFiles.filter((f) => f.media_type.indexOf("image/") === 0).map((f) => f.id);
    const targetId = photoIds[1];
    const listA = () => find(A, "councilSnsPhotoList");
    const namesA = () => listA().querySelectorAll(".council-photo-name").map((n) => text(n));
    const removeFor = (id) => listA().querySelectorAll(".council-photo-remove")
      .find((b) => b.dataset.photoId === id);
    const deletes = () => requests.filter((r) => r.method === "DELETE").length;
    const restores = () => requests.filter((r) => r.method === "POST" && /\/restore$/.test(r.url)).length;
    const rosterFile = () => storedFiles.find((f) => f.name === "SNS 사진 구성.json");
    const rosterNames = () => {
      const file = rosterFile();
      if (!file) return null;
      try { return JSON.parse(file.text).photos.map((p) => p.name); } catch (_) { return null; }
    };
    const rosterWrites = () => requests.filter((r) => r.method === "POST" && r.headers["Content-Type"] === "application/json").length;
    const previewState = () => {
      const box = find(A, "councilSnsPreview");
      return { hidden: box.hidden,
        names: box.querySelectorAll(".council-preview-photo").map((img) => String(img.alt || "")) };
    };
    const previewBefore = previewState();

    // 1) 삭제 → the confirm line stands right under the row; no DELETE yet.
    await removeFor(targetId).dispatch("click");
    await sleep(20);
    const confirmLine = listA().querySelector(".council-photo-confirm");
    const confirmText = confirmLine ? text(confirmLine.querySelector(".council-photo-confirm-text")) : "";
    const confirmButtons = confirmLine ? confirmLine.querySelectorAll("button").map((b) => text(b)) : [];
    const confirmBelowRow = (() => {
      if (!confirmLine) return false;
      const items = listA().children;
      const rowIndex = items.findIndex((n) => n.classList.contains("council-photo-item")
        && n.querySelector(".council-photo-remove")
        && n.querySelector(".council-photo-remove").dataset.photoId === targetId);
      const confirmIndex = items.indexOf(confirmLine);
      return rowIndex >= 0 && confirmIndex === rowIndex + 1;
    })();
    const deletesAfterRemoveClick = deletes();
    const namesWhileConfirm = namesA();

    // 2) 취소 → no DELETE, the row stays and the confirm line goes.
    const cancelBtn = confirmLine && confirmLine.querySelector(".council-photo-confirm-no");
    if (cancelBtn) await cancelBtn.dispatch("click");
    await sleep(20);
    const afterCancel = {
      deletes: deletes(),
      confirmGone: !listA().querySelector(".council-photo-confirm"),
      names: namesA(),
    };

    // 3) 삭제 → 지우기 → DELETE once, photo gone, roster rewritten, notice shown.
    await removeFor(targetId).dispatch("click");
    await sleep(20);
    const yesBtn = listA().querySelector(".council-photo-confirm-yes");
    if (!yesBtn) throw new Error("confirm delete button missing");
    const rosterWritesBeforeDelete = rosterWrites();
    await yesBtn.dispatch("click");
    await sleep(60);
    const notice = find(A, "councilSnsPhotoTrashNotice");
    const afterDelete = {
      deletes: deletes(),
      deleteUrl: (requests.find((r) => r.method === "DELETE") || {}).url || "",
      names: namesA(),
      count: text(find(A, "councilSnsPhotoCount")),
      roster: rosterNames(),
      rosterWritesDelta: rosterWrites() - rosterWritesBeforeDelete,
      noticeText: text(notice),
      noticeHidden: notice.hidden,
      undoPresent: Boolean(notice.querySelector(".council-photo-trash-undo")),
      confirmGone: !listA().querySelector(".council-photo-confirm"),
      trashedStored: trashedFiles.some((f) => f.id === targetId),
      preview: previewState(),
    };

    // 4) 되돌리기 → one POST restore, photo back in its slot, roster + preview redrawn.
    const rosterWritesBeforeRestore = rosterWrites();
    const undoBtn = notice.querySelector(".council-photo-trash-undo");
    if (undoBtn) await undoBtn.dispatch("click");
    await sleep(60);
    const restoreRequest = requests.find((r) => r.method === "POST" && /\/restore$/.test(r.url)) || {};
    const afterRestore = {
      restores: restores(),
      restoreUrl: restoreRequest.url || "",
      restoreCredentials: restoreRequest.credentials || "",
      names: namesA(),
      roster: rosterNames(),
      rosterWritesDelta: rosterWrites() - rosterWritesBeforeRestore,
      noticeHidden: notice.hidden,
      noticeText: text(notice),
      trashedStored: trashedFiles.some((f) => f.id === targetId),
      storedAgain: storedFiles.some((f) => f.id === targetId),
      preview: previewState(),
    };

    // 5) 되돌리기 실패 → failure band (same classes + tone) with 다시 시도; retry succeeds.
    await removeFor(targetId).dispatch("click");
    await sleep(20);
    const yesAgain = listA().querySelector(".council-photo-confirm-yes");
    if (!yesAgain) throw new Error("confirm delete button missing (second)");
    await yesAgain.dispatch("click");
    await sleep(60);
    const restoreCallsBeforeFail = restores();
    const undoAgain = notice.querySelector(".council-photo-trash-undo");
    restoreFailureOverride = json({ error: { code: "project_file_trash_expired" } }, 409);
    if (undoAgain) await undoAgain.dispatch("click");
    await sleep(60);
    restoreFailureOverride = null;
    const retryBtn = notice.querySelector(".council-notice-retry");
    const failure = {
      restoreCalls: restores() - restoreCallsBeforeFail,
      text: text(notice),
      hidden: notice.hidden,
      tone: notice.dataset.tone || "",
      errorClass: notice.classList.contains("council-notice-error"),
      bandClass: notice.classList.contains("council-tool-notice"),
      retryLabel: retryBtn ? text(retryBtn) : "",
      namesStillMissing: namesA(),
      roster: rosterNames(),
    };
    if (retryBtn) await retryBtn.dispatch("click");
    await sleep(60);
    const afterRetry = {
      restores: restores() - restoreCallsBeforeFail,
      names: namesA(),
      roster: rosterNames(),
      preview: previewState(),
      noticeHidden: notice.hidden,
    };

    return {
      targetId, confirmText, confirmButtons, confirmBelowRow, deletesAfterRemoveClick,
      namesWhileConfirm, afterCancel, afterDelete, afterRestore, failure, afterRetry,
      previewBefore, alerts, pageErrors,
    };
  },
  async draft_cleanup() {
    // 261220 B: the three request prompts carry the body-only line; the result
    // box drops paired ** markers and a trailing 작성 결과/남은 일 paragraph
    // without touching the middle body. Activity-book prompts stay unchanged.
    authState = { authenticated: true, user: { name: "테스트 사용자" } };
    storedFiles.length = 0;
    requests.length = 0;
    chatPayloads.length = 0;
    pageErrors.length = 0;
    const dirty = [
      "**축사(안)**",
      "",
      "존경하는 주민 여러분, **반갑습니다**.",
      "",
      "남은 일은 본문 가운데 문단입니다.",
      "",
      "**작성 결과**: 초안을 작성했습니다.",
      "",
      "남은 일은 없습니다.",
    ].join("\n");
    const unpaired = "본문 **굵게** 그리고 **한쪽만";
    chatResponseOverride = sseResponse([dirty]);
    const s = spawnSession();
    await s.ctx.window.PadiemCouncilApps.init();
    await sleep(30);
    const speechForm = find(s, "councilSpeechForm");
    speechForm.querySelector("[name=event]").value = "초안 정리 검증";
    await speechForm.dispatch("submit");
    await sleep(40);
    const speech = {
      prompt: chatPayloads[chatPayloads.length - 1].messages[0].content,
      output: find(s, "councilSpeechOutput").value,
    };
    chatResponseOverride = sseResponse([dirty]);
    const snsForm = find(s, "councilSnsForm");
    snsForm.querySelector("[name=event]").value = "초안 정리 SNS";
    snsForm.querySelector("[name=content]").value = "행사 내용";
    await snsForm.dispatch("submit");
    await sleep(40);
    const sns = {
      prompt: chatPayloads[chatPayloads.length - 1].messages[0].content,
      output: find(s, "councilSnsOutput").value,
    };
    chatResponseOverride = sseResponse([dirty]);
    const meetingForm = find(s, "councilMeetingForm");
    meetingForm.querySelector("[name=title]").value = "초안 정리 회의";
    meetingForm.querySelector("[name=content]").value = "회의 내용";
    await meetingForm.dispatch("submit");
    await sleep(40);
    const meeting = {
      prompt: chatPayloads[chatPayloads.length - 1].messages[0].content,
      output: find(s, "councilMeetingOutput").value,
    };
    chatResponseOverride = sseResponse([unpaired]);
    await speechForm.dispatch("submit");
    await sleep(40);
    const loneMarker = find(s, "councilSpeechOutput").value;
    const bookPrompt = s.ctx.window.PadiemCouncilApps.meeting.buildBookPrompt(["[기록: x.txt]\n본문"]);
    chatResponseOverride = null;
    return { speech, sns, meeting, loneMarker, bookPrompt, alerts, pageErrors };
  },
  async generation_clock() {
    // 261220 C: the submit button and notice line tick together as
    // '생성 중… N초' every second, and the timer stops on completion.
    authState = { authenticated: true, user: { name: "테스트 사용자" } };
    storedFiles.length = 0;
    requests.length = 0;
    chatPayloads.length = 0;
    pageErrors.length = 0;
    streamDelayMs = 8;
    const s = spawnSession();
    await s.ctx.window.PadiemCouncilApps.init();
    await sleep(30);
    let now = 1766192400000;
    const RealDate = s.ctx.Date || Date;
    class FakeDate extends RealDate {
      constructor(...args) {
        if (args.length) super(...args);
        else super(now);
      }
      static now() { return now; }
    }
    s.ctx.Date = FakeDate;
    let active = new Map();
    const cleared = [];
    let nextId = 1;
    s.ctx.setInterval = (fn, ms) => {
      const id = nextId++;
      active.set(id, { fn, ms });
      return id;
    };
    s.ctx.clearInterval = (id) => {
      if (active.has(id)) {
        active.delete(id);
        cleared.push(id);
      }
    };
    const tickAll = () => { for (const item of Array.from(active.values())) item.fn(); };
    const waitDone = async (button, original) => {
      for (let i = 0; i < 80; i += 1) {
        if (text(button) === original && active.size === 0) return;
        await sleep(10);
      }
    };
    const out = {};
    // speech: full 0 → 1 → 12 → completion → stale tick ignored
    const speechForm = find(s, "councilSpeechForm");
    speechForm.querySelector("[name=event]").value = "진행 시간 검증";
    const speechBtn = find(s, "councilSpeechGenerate");
    const speechNotice = find(s, "councilSpeechNotice");
    void speechForm.dispatch("submit");
    await sleep(0);
    const firstInterval = Array.from(active.values())[0] || null;
    const speechStart = { button: text(speechBtn), notice: text(speechNotice),
                          active: active.size, intervalMs: firstInterval ? firstInterval.ms : null };
    const speechTick = firstInterval ? firstInterval.fn : null;
    now += 1000;
    tickAll();
    const speechOne = { button: text(speechBtn), notice: text(speechNotice) };
    now += 11000;
    tickAll();
    const speechTwelve = { button: text(speechBtn), notice: text(speechNotice) };
    await waitDone(speechBtn, "초안 생성");
    const speechDone = { button: text(speechBtn), notice: text(speechNotice),
                         tone: speechNotice.dataset.tone || "", active: active.size,
                         cleared: cleared.slice() };
    if (speechTick) speechTick();
    const speechStopped = { button: text(speechBtn), notice: text(speechNotice) };
    out.speech = { start: speechStart, one: speechOne, twelve: speechTwelve,
                   done: speechDone, stopped: speechStopped };

    // sns: start + one-second tick + stop
    active = new Map();
    cleared.length = 0;
    now += 5000;
    const snsForm = find(s, "councilSnsForm");
    snsForm.querySelector("[name=event]").value = "진행 시간 SNS";
    snsForm.querySelector("[name=content]").value = "행사 내용";
    const snsBtn = find(s, "councilSnsGenerate");
    const snsNotice = find(s, "councilSnsNotice");
    void snsForm.dispatch("submit");
    await sleep(0);
    const snsInterval = Array.from(active.values())[0] || null;
    const snsStart = { button: text(snsBtn), notice: text(snsNotice), active: active.size };
    const snsTick = snsInterval ? snsInterval.fn : null;
    now += 1000;
    tickAll();
    const snsOne = { button: text(snsBtn), notice: text(snsNotice) };
    await waitDone(snsBtn, "생성");
    const snsDone = { button: text(snsBtn), active: active.size };
    if (snsTick) snsTick();
    out.sns = { start: snsStart, one: snsOne, done: snsDone,
                stopped: { button: text(snsBtn), notice: text(snsNotice) } };

    // meeting: start + one-second tick + stop
    active = new Map();
    cleared.length = 0;
    now += 5000;
    const meetingForm = find(s, "councilMeetingForm");
    meetingForm.querySelector("[name=title]").value = "진행 시간 회의";
    meetingForm.querySelector("[name=content]").value = "회의 내용";
    const meetingBtn = find(s, "councilMeetingGenerate");
    const meetingNotice = find(s, "councilMeetingNotice");
    void meetingForm.dispatch("submit");
    await sleep(0);
    const meetingInterval = Array.from(active.values())[0] || null;
    const meetingStart = { button: text(meetingBtn), notice: text(meetingNotice), active: active.size };
    const meetingTick = meetingInterval ? meetingInterval.fn : null;
    now += 1000;
    tickAll();
    const meetingOne = { button: text(meetingBtn), notice: text(meetingNotice) };
    await waitDone(meetingBtn, "요약 생성");
    const meetingDone = { button: text(meetingBtn), active: active.size };
    if (meetingTick) meetingTick();
    out.meeting = { start: meetingStart, one: meetingOne, done: meetingDone,
                    stopped: { button: text(meetingBtn), notice: text(meetingNotice) } };
    streamDelayMs = 0;
    return Object.assign(out, { alerts, pageErrors });
  },
  async saved_dates() {
    // 261220 D: saved-list dates use the browser timezone, not UTC slices.
    authState = { authenticated: true, user: { name: "테스트 사용자" } };
    storedFiles.length = 0;
    requests.length = 0;
    stored("축사_날짜 검증_2026-12-20.txt", "본문", "text/plain", null, null, "speech");
    storedFiles[storedFiles.length - 1].updated_at = "2026-12-19T15:30:00Z";
    stored("축사_날짜 경계_2026-12-19.txt", "본문", "text/plain", null, null, "speech");
    storedFiles[storedFiles.length - 1].updated_at = "2026-12-19T14:30:00Z";
    stored("축사_작성시각_2026-12-20.txt", "본문", "text/plain", null, null, "speech");
    storedFiles[storedFiles.length - 1].created_at = "2026-12-19T16:00:00Z";
    stored("SNS_블로그_날짜 검증_2026-12-20.txt", "본문", "text/plain", null, null, "sns");
    storedFiles[storedFiles.length - 1].updated_at = "2026-12-19T15:00:00Z";
    const s = spawnSession();
    await s.ctx.window.PadiemCouncilApps.init();
    await sleep(40);
    const speechLabels = find(s, "councilSpeechSaved")
      .querySelectorAll(".council-saved-open").map((b) => deepText(b));
    const snsLabels = find(s, "councilSnsSaved")
      .querySelectorAll(".council-saved-open").map((b) => deepText(b));
    return {
      speechLabels, snsLabels,
      seoulHour: new Date("2026-12-19T15:30:00Z").getHours(),
      timezoneOffset: new Date("2026-12-19T15:30:00Z").getTimezoneOffset(),
      alerts, pageErrors,
    };
  },
  async reopen_save_name() {
    // 261220 E: a manuscript reopened from a saved list keeps its own file
    // name as the save default, so the same-name choice appears on collision.
    authState = { authenticated: true, user: { name: "테스트 사용자" } };
    storedFiles.length = 0;
    requests.length = 0;
    pageErrors.length = 0;
    stored("축사_원래행사_2026-12-01.txt", "원래 축사 본문", "text/plain", null, null, "speech");
    stored("SNS_블로그_원래행사_2026-12-01.txt", "원래 SNS 본문", "text/plain", null, null, "sns");
    stored("원래 회의.txt", "회의 일시: 2026-12-01T10:00" + String.fromCharCode(10) + String.fromCharCode(10) + "원래 회의 본문",
           "text/plain", null, null, "meeting");
    const s = spawnSession();
    await s.ctx.window.PadiemCouncilApps.init();
    await sleep(50);
    const choiceInfo = () => {
      const box = s.root.querySelectorAll(".council-save-choice")[0];
      if (!box) return { shown: false };
      const filename = box.querySelector(".council-save-file-name");
      const asNew = box.querySelector(".council-save-as-new");
      return {
        shown: true,
        filename: filename ? text(filename) : "",
        filenameTitle: filename ? filename.getAttribute("title") : null,
        asNewLabel: asNew ? text(asNew) : "",
        heading: text(box.querySelector(".council-save-choice-text")),
      };
    };
    const cancelChoice = async () => {
      const cancel = s.root.querySelectorAll(".council-save-cancel")[0];
      if (cancel) await cancel.dispatch("click");
      await sleep(30);
      return s.root.querySelectorAll(".council-save-choice").length === 0;
    };
    // speech
    await find(s, "councilSpeechSaved").querySelectorAll(".council-saved-open")[0].dispatch("click");
    await sleep(30);
    const speechOpen = { body: find(s, "councilSpeechOutput").value,
                         notice: text(find(s, "councilSpeechNotice")) };
    void find(s, "councilSpeechSave").dispatch("click");
    await sleep(60);
    const speechChoice = choiceInfo();
    const speechCancel = await cancelChoice();
    const speechAfterCancel = storedFiles.map((f) => f.name);
    // new generation clears the reopened name back to the form-derived name
    const speechForm = find(s, "councilSpeechForm");
    speechForm.querySelector("[name=event]").value = "새 행사";
    speechForm.querySelector("[name=date]").value = "2026-12-02";
    await speechForm.dispatch("submit");
    await sleep(40);
    const speechSave = find(s, "councilSpeechSave");
    await speechSave.dispatch("click");
    await sleep(50);
    const speechAfterNewGeneration = storedFiles.map((f) => f.name);
    // sns
    await find(s, "councilSnsSaved").querySelectorAll(".council-saved-open")[0].dispatch("click");
    await sleep(30);
    const snsOpen = { body: find(s, "councilSnsOutput").value,
                      notice: text(find(s, "councilSnsNotice")) };
    void find(s, "councilSnsSave").dispatch("click");
    await sleep(60);
    const snsChoice = choiceInfo();
    const snsCancel = await cancelChoice();
    const snsAfterCancel = storedFiles.map((f) => f.name);
    // meeting
    const archive = find(s, "councilMeetingArchive");
    const meetingRow = archive.querySelectorAll(".council-archive-item")[0];
    const meetingOpenBtn = meetingRow ? meetingRow.querySelectorAll("button")[0] : null;
    if (meetingOpenBtn) await meetingOpenBtn.dispatch("click");
    await sleep(30);
    const meetingOpen = { body: find(s, "councilMeetingOutput").value,
                          title: find(s, "councilMeetingForm").querySelector("[name=title]").value };
    void find(s, "councilMeetingSave").dispatch("click");
    await sleep(60);
    const meetingChoice = choiceInfo();
    const meetingCancel = await cancelChoice();
    const meetingAfterCancel = storedFiles.map((f) => f.name);
    return {
      speechOpen, speechChoice, speechCancel, speechAfterCancel, speechAfterNewGeneration,
      snsOpen, snsChoice, snsCancel, snsAfterCancel,
      meetingOpen, meetingChoice, meetingCancel, meetingAfterCancel,
      alerts, pageErrors,
    };
  },
  async book_cleanup_1220b() {
    // #10192 2: activity-book display markers are cleaned before and after the
    // fact-check pass; the fact-check note sits below the result body.
    authState = { authenticated: true, user: { name: "테스트 사용자" } };
    storedFiles.length = 0;
    requests.length = 0;
    chatPayloads.length = 0;
    alerts.length = 0;
    pageErrors.length = 0;
    const NL = String.fromCharCode(10);
    stored("기록.txt", "회의 일시: 2026-12-01T10:00" + NL + NL + "원문 내용",
           "text/plain", null, null, "meeting");
    const dirtyDraft = [
      "### 1. 책 제목 후보",
      "**다솜동 활동집**",
      "---",
      "* 첫째 항목",
      "- 둘째 항목",
      "본문은 그대로 **강조**입니다.",
    ].join(NL);
    const dirtyChecked = [
      "### 1. 책 제목 후보",
      "**고친 활동집**",
      "---",
      "* 고친 항목",
      "- 고친 둘째",
      "고친 본문",
      "",
      "고친 곳: 2",
    ].join(NL);
    chatResponseOverride = [sseResponse([dirtyDraft]), sseResponse([dirtyChecked])];
    const s = spawnSession();
    await s.ctx.window.PadiemCouncilApps.init();
    await sleep(30);
    const meetingBtn = s.root.querySelectorAll(".council-card-select")
      .find((b) => b.dataset.tool === "meeting");
    if (meetingBtn) await meetingBtn.dispatch("click");
    await sleep(60);
    const cb = find(s, "councilMeetingArchive").querySelector(".council-book-check");
    cb.checked = true;
    await find(s, "councilBookGenerate").dispatch("click");
    await sleep(60);
    const result = find(s, "councilBookResult");
    const order = result.children.map((n) => n.id || n.className || n.tagName);
    const prompts = chatPayloads.map((p) => p && p.messages && p.messages[0] ? p.messages[0].content : "");
    const success = {
      output: find(s, "councilBookOutput").value,
      fact: text(find(s, "councilBookFactResult")),
      prompt1: prompts[0] || "",
      prompt2: prompts[1] || "",
      order,
      factCheckIndex: order.indexOf("councilBookFactCheck"),
      factResultIndex: order.indexOf("councilBookFactResult"),
      outputIndex: order.indexOf("councilBookOutput"),
    };
    // Failure path: the fact-check request answers 503; the draft stays clean
    // and the same guidance still sits below the body.
    chatResponseOverride = [sseResponse([dirtyDraft]), json({ error: { code: "unavailable" } }, 503)];
    await find(s, "councilBookGenerate").dispatch("click");
    await sleep(60);
    const failOrder = result.children.map((n) => n.id || n.className || n.tagName);
    const failure = {
      output: find(s, "councilBookOutput").value,
      fact: text(find(s, "councilBookFactResult")),
      order: failOrder,
      factCheckIndex: failOrder.indexOf("councilBookFactCheck"),
      outputIndex: failOrder.indexOf("councilBookOutput"),
    };
    chatResponseOverride = null;
    const api = s.ctx.window.PadiemCouncilApps;
    const bookPrompt = api.meeting.buildBookPrompt(["[기록: 기록.txt]" + NL + "원문 내용"]);
    return { success, failure, bookPrompt, alerts, pageErrors };
  },
  async firstuse_book_sns_1221() {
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
    stored("회의.txt", "회의 일시: 2026-12-20T10:00" + NL + NL + "원문", "text/plain", null, null, "meeting");
    stored("SNS_인스타그램_원래행사_2026-12-21.txt", "인스타 저장 본문", "text/plain", null, null, "sns");
    stored("SNS_페이스북_기존행사_2026-12-21.txt", "페이스북 저장 본문", "text/plain", null, null, "sns");
    stored("옛날 글.txt", "옛날 SNS 본문", "text/plain", null, null, "sns");
    const s = spawnSession();
    const api = s.ctx.window.PadiemCouncilApps;
    await api.init();
    await sleep(60);
    const meetingBtn = s.root.querySelectorAll(".council-card-select")
      .find((b) => b.dataset.tool === "meeting");
    if (meetingBtn) await meetingBtn.dispatch("click");
    await sleep(80);
    const cb = find(s, "councilMeetingArchive").querySelector(".council-book-check");
    cb.checked = true;
    const draft = "청년 창업 간담회 활동 기록을 바탕으로 구성한 책 및 활동집 내용입니다." + NL + NL + "본문 첫 줄";
    const checked = draft + NL + NL + "고친 곳: 1";
    chatResponseOverride = [sseResponse([draft]), sseResponse([checked])];
    await find(s, "councilBookGenerate").dispatch("click");
    await sleep(80);
    find(s, "councilBookOutput").value = draft;
    const postCount = () => requests.filter((r) => r.method === "POST" && /\/api\/projects\/p1\/files$/.test(r.url)).length;
    const postsBefore = postCount();
    await find(s, "councilBookSave").dispatch("click");
    await sleep(120);
    const bookAfter = {
      output: find(s, "councilBookOutput").value,
      resultHidden: find(s, "councilBookResult").hidden,
      saveDisabled: find(s, "councilBookSave").disabled,
      saveLabel: text(find(s, "councilBookSave")),
      storedNames: storedFiles.filter((f) => f.doc_kind === "book").map((f) => f.name),
      posts: postCount() - postsBefore,
    };
    void find(s, "councilBookSave").dispatch("click");
    await sleep(80);
    const choiceBox = s.root.querySelectorAll(".council-save-choice")[0];
    const bookSecond = {
      choiceShown: Boolean(choiceBox),
      choiceText: choiceBox ? deepText(choiceBox) : "",
    };
    const cancelBook = s.root.querySelectorAll(".council-save-cancel")[0];
    if (cancelBook) await cancelBook.dispatch("click");
    await sleep(30);
    bookSecond.choiceGone = s.root.querySelectorAll(".council-save-choice").length === 0;
    bookSecond.posts = postCount() - postsBefore;
    bookSecond.storedBookCount = storedFiles.filter((f) => f.doc_kind === "book").length;

    await api.select("sns", false);
    await sleep(80);
    const snsList = find(s, "councilSnsSaved");
    const rowTitle = (b) => b.title || b.getAttribute("title") || "";
    const rowByTitle = (name) => snsList.querySelectorAll(".council-saved-open")
      .find((b) => rowTitle(b) === name);
    const activePlatform = () => {
      const tab = Array.from(s.ctx.document.querySelectorAll(".council-sns-tab"))
        .find((t) => t.getAttribute("aria-pressed") === "true");
      return tab ? tab.dataset.platform : "";
    };
    const snap = () => ({
      title: text(find(s, "councilSnsResultTitle")),
      platform: activePlatform(),
      previewHidden: find(s, "councilSnsPreview").hidden,
      outputHidden: find(s, "councilSnsOutput").hidden,
      output: find(s, "councilSnsOutput").value,
      notice: text(find(s, "councilSnsNotice")),
    });
    await rowByTitle("SNS_인스타그램_원래행사_2026-12-21.txt").dispatch("click");
    await sleep(60);
    const instagram = snap();
    // reopenedName remains the saved file name when saving again.
    void find(s, "councilSnsSave").dispatch("click");
    await sleep(80);
    const snsChoice = s.root.querySelectorAll(".council-save-choice")[0];
    const instagramSave = {
      choiceShown: Boolean(snsChoice),
      choiceText: snsChoice ? deepText(snsChoice) : "",
    };
    const cancelSns = s.root.querySelectorAll(".council-save-cancel")[0];
    if (cancelSns) await cancelSns.dispatch("click");
    await sleep(30);
    await rowByTitle("SNS_페이스북_기존행사_2026-12-21.txt").dispatch("click");
    await sleep(60);
    const facebook = snap();
    await rowByTitle("옛날 글.txt").dispatch("click");
    await sleep(60);
    const legacy = snap();
    chatResponseOverride = null;
    return { bookAfter, bookSecond, instagram, instagramSave, facebook, legacy, alerts, pageErrors };
  },
  async firstuse_downloads_1221() {
    authState = { authenticated: true, user: { name: "테스트 사용자" } };
    storedFiles.length = 0;
    requests.length = 0;
    alerts.length = 0;
    pageErrors.length = 0;
    downloads.length = 0;
    downloadDetails.length = 0;
    const NL = String.fromCharCode(10);
    stored("축사_원래행사_2026-12-01.txt", "원래 축사 본문", "text/plain", null, null, "speech");
    stored("SNS_인스타그램_원래행사_2026-12-21.txt", "인스타 저장 본문", "text/plain", null, null, "sns");
    stored("원래 회의.txt", "회의 일시: 2026-12-01T10:00" + NL + NL + "원래 회의 본문",
           "text/plain", null, null, "meeting");
    const s = spawnSession();
    const api = s.ctx.window.PadiemCouncilApps;
    await api.init();
    await sleep(60);
    const grab = async (ids) => {
      const out = {};
      for (const id of ids) {
        downloads.length = 0;
        downloadDetails.length = 0;
        await find(s, id).dispatch("click");
        await sleep(30);
        out[id] = {
          downloads: downloads.slice(),
          detailNames: downloadDetails.map((d) => d.download),
          detailBytes: downloadDetails.map((d) => d.bytes ? d.bytes.length : 0),
        };
      }
      return out;
    };
    const speechIds = ["councilSpeechDownloadHwpx", "councilSpeechDownloadDocx", "councilSpeechDownload"];
    const snsIds = ["councilSnsDownloadHwpx", "councilSnsDownloadDocx", "councilSnsDownload"];
    const meetingIds = ["councilMeetingDownloadHwpx", "councilMeetingDownloadDocx", "councilMeetingDownload"];
    const bookIds = ["councilBookDownloadHwpx", "councilBookDownloadDocx", "councilBookDownload"];
    const out = {};

    // speech new draft
    await api.select("speech", false);
    await sleep(50);
    const sf = find(s, "councilSpeechForm");
    sf.querySelector("[name=event]").value = "주민 감사의 밤";
    sf.querySelector("[name=date]").value = "2026-11-01";
    find(s, "councilSpeechOutput").value = "축사 본문입니다.";
    out.speechNew = await grab(speechIds);
    // speech reopened
    const rowTitle = (b) => b.title || b.getAttribute("title") || "";
    const speechRow = find(s, "councilSpeechSaved").querySelectorAll(".council-saved-open")
      .find((b) => rowTitle(b) === "축사_원래행사_2026-12-01.txt");
    await speechRow.dispatch("click");
    await sleep(40);
    out.speechReopened = await grab(speechIds);

    // sns new draft
    await api.select("sns", false);
    await sleep(50);
    const snsForm = find(s, "councilSnsForm");
    snsForm.querySelector("[name=event]").value = "청년 창업 간담회";
    const instaTab = Array.from(s.ctx.document.querySelectorAll(".council-sns-tab"))
      .find((t) => t.dataset.platform === "instagram");
    await instaTab.dispatch("click");
    await sleep(30);
    find(s, "councilSnsOutput").value = "인스타 본문입니다.";
    out.snsNew = await grab(snsIds);
    // sns new draft without event name (platform must not appear twice)
    snsForm.querySelector("[name=event]").value = "";
    const blogTab = Array.from(s.ctx.document.querySelectorAll(".council-sns-tab"))
      .find((t) => t.dataset.platform === "blog");
    await blogTab.dispatch("click");
    await sleep(30); find(s, "councilSnsOutput").value = "블로그 본문입니다.";
    out.snsNoEvent = await grab(snsIds);
    // sns reopened saved instagram file
    const snsRow = find(s, "councilSnsSaved").querySelectorAll(".council-saved-open")
      .find((b) => rowTitle(b) === "SNS_인스타그램_원래행사_2026-12-21.txt");
    await snsRow.dispatch("click");
    await sleep(50);
    out.snsReopened = await grab(snsIds);

    // meeting new live result
    await api.select("meeting", false);
    await sleep(50);
    const mf = find(s, "councilMeetingForm");
    mf.querySelector("[name=title]").value = "청년 창업 간담회 준비 회의";
    find(s, "councilMeetingOutput").value = "회의 요약 본문입니다.";
    out.meetingNew = await grab(meetingIds);
    // meeting reopened
    const mRow = find(s, "councilMeetingArchive").querySelectorAll(".council-archive-item button")
      .find((b) => deepText(b).indexOf("원래 회의") >= 0);
    await mRow.dispatch("click");
    await sleep(50);
    const openYes = s.root._descendants().find((n) => n.id === "councilArchiveOpenYes");
    if (openYes) { await openYes.dispatch("click"); await sleep(60); }
    out.meetingReopened = await grab(meetingIds);

    // book long first line
    find(s, "councilBookOutput").value =
      "청년 창업 간담회 활동 기록을 바탕으로 구성한 책 및 활동집 내용입니다." + NL + NL + "책 본문입니다.";
    out.bookLong = await grab(bookIds);
    // book short title regression
    find(s, "councilBookOutput").value = "1. 10월 활동집" + NL + NL + "책 본문입니다.";
    out.bookShort = await grab(bookIds);
    return { ...out, alerts, pageErrors };
  },
});
