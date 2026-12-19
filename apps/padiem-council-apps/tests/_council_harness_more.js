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
    const rosterWrites = () => requests.filter((r) => r.method === "PUT" && r.url.indexOf("/files/") >= 0).length;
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
});
