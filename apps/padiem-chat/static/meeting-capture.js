/* #4647: Meeting capture is independent of Chat/Claw message/STT transport.
 * Browser MediaRecorder + SpeechRecognition; no provider keys or server uploads.
 * Media belongs to the user until a separately authorized Drive WRITE seam exists.
 */
(function (root, factory) {
  "use strict";
  const api = factory(root);
  if (typeof module === "object" && module && module.exports) module.exports = api;
  if (root) root.PadiemMeetingCapture = api;
  if (root && root.document) api.mount(root, root.document);
})(typeof globalThis !== "undefined" ? globalThis : this, function (root) {
  "use strict";
  const MODES = Object.freeze(["record", "transcribe", "both"]);
  const MAX_AUDIO_BYTES = 180 * 1024 * 1024;
  const COMPUTER_AUDIO_CHUNK_MS = 10000;
  const COMPUTER_AUDIO_MAX_BYTES = 3 * 1024 * 1024;
  const TRANSCRIBE_PATH = "/api/voice/transcribe";
  const MIME_TYPES = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg;codecs=opus"];
  const MEETING_INTENT = /^(?:(?:지금|이제|곧|오늘)\s*)?(?:(?:회의|미팅).{0,35})?(?:회의(?:록| ?정리)\s*(?:준비|작성|만들)|녹음\s*(?:준비|시작)|전사\s*(?:준비|시작))(?:해\s*줘|해\s*주세요|해줘|해라|해|\s*부탁해|\s*시작해|\s*줘|\s*주세요)?[.!?\s]*$/u;

  function isMeetingIntent(text) {
    return typeof text === "string" && MEETING_INTENT.test(text.trim());
  }
  function supportsComputerAudio(win) {
    // getDisplayMedia itself is exposed in several non-Chromium browsers, but
    // only desktop Chrome/Edge can hand back a tab/system audio track. Keep the
    // option hidden everywhere else instead of offering a control that cannot
    // produce the promised audio.
    const navigator = win && win.navigator;
    const userAgent = String(navigator && navigator.userAgent || "");
    const chromiumDesktop = /(?:Edg|Chrome)\//.test(userAgent)
      && !/(?:OPR|Opera|SamsungBrowser|EdgA|EdgiOS|CriOS|FxiOS|Firefox|Android|iPhone|iPad|Mobile)/.test(userAgent);
    const AudioContext = win && (win.AudioContext || win.webkitAudioContext);
    return chromiumDesktop
      && Boolean(navigator && navigator.mediaDevices && typeof navigator.mediaDevices.getDisplayMedia === "function")
      && typeof AudioContext === "function"
      && win.isSecureContext !== false;
  }
  function chooseMime(Recorder) {
    if (!Recorder || typeof Recorder.isTypeSupported !== "function") return "";
    return MIME_TYPES.find((type) => Recorder.isTypeSupported(type)) || "";
  }
  function createController(host) {
    const report = typeof host.report === "function" ? host.report : () => {};
    const change = typeof host.change === "function" ? host.change : () => {};
    let active = false, pending = false, mode = "", stream = null, recorder = null;
    let recognizer = null, stopPromise = null, restartTimer = null, recognitionFailed = false;
    let recognitionEndResolver = null, committedIndices = new Set();
    let parts = [], bytes = 0, lines = [], interim = "", artifact = null, startedAt = 0;
    let microphoneStream = null, displayStream = null, mixedStream = null;
    let audioContext = null, microphoneSource = null, displaySource = null;
    let displayAudioTrack = null, displayAudioEndedHandler = null;
    let computerAudio = "off", computerAudioNotice = "";
    let serverTranscription = false, chunkRecorder = null, chunkTimer = null;
    let chunkStopResolver = null, chunkQueue = Promise.resolve(), chunkSeq = 0;
    const snapshot = () => Object.freeze({
      active, pending, mode, transcript: lines.join("\n"), interim, artifact,
      startedAt, bytes, recognitionFailed, computerAudio, computerAudioNotice,
    });
    const notify = () => change(snapshot());
    function copy(key, fallback) {
      try {
        const value = typeof host.translate === "function" ? host.translate(key) : "";
        return typeof value === "string" && value ? value : fallback;
      } catch (_) { return fallback; }
    }
    function stopStreamTracks(target) {
      if (!target || typeof target.getTracks !== "function") return;
      target.getTracks().forEach((track) => { try { track.stop(); } catch (_) {} });
    }
    function disconnect(node) {
      if (node && typeof node.disconnect === "function") { try { node.disconnect(); } catch (_) {} }
    }
    function removeDisplayAudioEnded() {
      if (displayAudioTrack && displayAudioEndedHandler
          && typeof displayAudioTrack.removeEventListener === "function") {
        try { displayAudioTrack.removeEventListener("ended", displayAudioEndedHandler); } catch (_) {}
      }
      displayAudioTrack = null;
      displayAudioEndedHandler = null;
    }
    function stopDisplayCapture() {
      removeDisplayAudioEnded();
      disconnect(displaySource);
      displaySource = null;
      stopStreamTracks(displayStream);
      displayStream = null;
    }
    function closeAudioContext() {
      disconnect(microphoneSource);
      disconnect(displaySource);
      microphoneSource = null;
      displaySource = null;
      if (audioContext && typeof audioContext.close === "function") {
        try { void audioContext.close(); } catch (_) {}
      }
      audioContext = null;
      mixedStream = null;
    }
    const stopTracks = () => {
      const seen = new Set();
      [stream, microphoneStream, mixedStream, displayStream].forEach((target) => {
        if (!target || typeof target.getTracks !== "function" || seen.has(target)) return;
        seen.add(target);
        stopStreamTracks(target);
      });
      closeAudioContext();
      stream = null;
      microphoneStream = null;
      displayStream = null;
    };
    function setComputerAudio(state, notice) {
      computerAudio = state;
      computerAudioNotice = notice || "";
      notify();
    }
    function detachDisplayAudio() {
      removeDisplayAudioEnded();
      disconnect(displaySource);
      displaySource = null;
      stopStreamTracks(displayStream);
      displayStream = null;
    }
    function onDisplayAudioEnded() {
      if (!active) return;
      detachDisplayAudio();
      setComputerAudio("mic-only", copy("meeting-computer-audio-lost",
        "컴퓨터 소리 공유가 끝나 마이크만으로 계속합니다."));
    }
    async function acquireDisplayAudio() {
      if (!host.mediaDevices?.getDisplayMedia) return false;
      let captured;
      try {
        // Call this before getUserMedia: getDisplayMedia needs the click's
        // transient activation, which a slow microphone permission prompt can
        // outlive. The video track is not wanted: stop it as soon as the picker
        // returns.
        captured = await host.mediaDevices.getDisplayMedia({ video: true, audio: true });
      } catch (error) {
        const denied = error?.name === "NotAllowedError" || error?.name === "SecurityError";
        setComputerAudio("mic-only", denied
          ? copy("meeting-computer-audio-denied", "화면 공유를 거절해 마이크만으로 계속합니다.")
          : copy("meeting-computer-audio-start-failed", "화면 공유를 시작하지 못해 마이크만으로 계속합니다."));
        return false;
      }
      const videoTracks = typeof captured.getVideoTracks === "function" ? captured.getVideoTracks() : [];
      videoTracks.forEach((track) => { try { track.stop(); } catch (_) {} });
      const audioTracks = typeof captured.getAudioTracks === "function" ? captured.getAudioTracks() : [];
      if (!audioTracks.length) {
        // The video track was already stopped above; there is nothing left to
        // keep from the screen stream when no audio track was shared.
        setComputerAudio("mic-only", copy("meeting-computer-audio-missing",
          "소리 공유가 선택되지 않아 마이크만으로 계속합니다."));
        return false;
      }
      displayStream = captured;
      displayAudioTrack = audioTracks[0];
      return true;
    }
    async function mixComputerAudio() {
      try {
        const AudioContext = host.AudioContext || host.webkitAudioContext;
        if (typeof AudioContext !== "function") throw new Error("audio_context_unavailable");
        const context = new AudioContext();
        const destination = context.createMediaStreamDestination();
        const micSource = context.createMediaStreamSource(microphoneStream);
        const screenSource = context.createMediaStreamSource(displayStream);
        // Never connect the mix to context.destination: the meeting must not
        // echo the microphone or the shared tab back through the speakers.
        micSource.connect(destination);
        screenSource.connect(destination);
        if (context.state === "suspended" && typeof context.resume === "function") {
          try { await context.resume(); } catch (_) {}
        }
        displaySource = screenSource;
        microphoneSource = micSource;
        audioContext = context;
        mixedStream = destination.stream;
        stream = mixedStream;
        displayAudioEndedHandler = onDisplayAudioEnded;
        if (typeof displayAudioTrack.addEventListener === "function") {
          displayAudioTrack.addEventListener("ended", displayAudioEndedHandler);
        }
        setComputerAudio("active", "");
        return true;
      } catch (_) {
        stopDisplayCapture();
        closeAudioContext();
        setComputerAudio("mic-only", copy("meeting-computer-audio-mix-failed",
          "컴퓨터 소리를 합치지 못해 마이크만으로 계속합니다."));
        return false;
      }
    }
    function startMainRecorder() {
      const mimeType = chooseMime(host.MediaRecorder);
      recorder = mimeType
        ? new host.MediaRecorder(stream, { mimeType })
        : new host.MediaRecorder(stream);
      recorder.ondataavailable = (event) => {
        if (!event?.data?.size) return;
        parts.push(event.data);
        bytes += event.data.size;
        if (bytes >= MAX_AUDIO_BYTES && active) {
          report("recording_size_limit");
          void stop();
        }
      };
      recorder.onerror = () => report("recording_error");
      recorder.start(10000);
    }
    function stopChunkRecorder() {
      clearTimeout(chunkTimer);
      chunkTimer = null;
      const current = chunkRecorder;
      if (!current || current.state === "inactive") {
        chunkRecorder = null;
        return Promise.resolve();
      }
      return new Promise((resolve) => {
        chunkStopResolver = resolve;
        try { current.requestData?.(); } catch (_) {}
        try { current.stop(); }
        catch (_) { chunkRecorder = null; resolve(); }
      });
    }
    function startChunkRecorder() {
      if (!active || !serverTranscription || !stream) return;
      let held = [];
      const mimeType = chooseMime(host.MediaRecorder);
      let current;
      try {
        current = mimeType ? new host.MediaRecorder(stream, { mimeType }) : new host.MediaRecorder(stream);
        current.ondataavailable = (event) => {
          if (event?.data?.size) held.push(event.data);
        };
        current.onstop = () => {
          if (chunkRecorder === current) chunkRecorder = null;
          clearTimeout(chunkTimer);
          chunkTimer = null;
          if (held.length) {
            const blob = new Blob(held, { type: current.mimeType || "audio/webm" });
            held = [];
            chunkSeq += 1;
            chunkQueue = chunkQueue
              .then(() => transcribeComputerChunk(blob, chunkSeq))
              .catch(() => {});
          }
          if (active && serverTranscription) startChunkRecorder();
          const resolve = chunkStopResolver;
          chunkStopResolver = null;
          if (resolve) resolve();
        };
        current.start();
        chunkRecorder = current;
        chunkTimer = setTimeout(() => {
          if (chunkRecorder === current) void stopChunkRecorder();
        }, COMPUTER_AUDIO_CHUNK_MS);
      } catch (_) {
        serverTranscription = false;
        setComputerAudio("mic-only", copy("meeting-computer-audio-transcribe-start-failed",
          "컴퓨터 소리 받아쓰기를 시작하지 못해 마이크만으로 계속합니다."));
      }
    }
    async function transcribeComputerChunk(blob, sequence) {
      if (!blob || !blob.size || typeof host.fetch !== "function") return;
      if (blob.size > COMPUTER_AUDIO_MAX_BYTES) {
        setComputerAudio(computerAudio, copy("meeting-computer-audio-chunk-too-large",
          "컴퓨터 소리 일부가 받아쓰기 용량을 넘어 건너뛰었습니다."));
        return;
      }
      const utteranceId = "meeting-" + Date.now() + "-" + sequence;
      try {
        const response = await host.fetch(TRANSCRIBE_PATH, {
          method: "POST",
          credentials: "same-origin",
          headers: {
            "Content-Type": "application/octet-stream",
            "X-Padiem-Audio-Type": (blob.type || "audio/webm").split(";", 1)[0],
            "X-Padiem-Utterance-Id": utteranceId,
          },
          body: blob,
        });
        const data = await response.json().catch(() => null);
        if (!response.ok) {
          const code = data?.error?.code || "transcribe_failed";
          throw new Error(code);
        }
        const value = typeof data?.text === "string" ? data.text.trim() : "";
        if (value) {
          lines.push(value);
          notify();
        }
      } catch (_) {
        setComputerAudio(computerAudio, copy("meeting-computer-audio-transcribe-failed",
          "컴퓨터 소리를 글로 받아 적지 못했습니다. 녹음은 계속됩니다."));
      }
    }
    async function start(selected, options) {
      if (!MODES.includes(selected)) throw new Error("invalid_meeting_mode");
      if (active || pending) throw new Error("meeting_already_active");
      const Recorder = host.MediaRecorder, Recognition = host.SpeechRecognition;
      const requestedComputerAudio = options?.computerAudio === true;
      let useComputerAudio = requestedComputerAudio && supportsComputerAudio(host);
      if (selected !== "transcribe" && typeof Recorder !== "function") throw new Error("recording_not_supported");
      if (useComputerAudio && typeof Recorder !== "function") useComputerAudio = false;
      if (selected !== "record" && !useComputerAudio && typeof Recognition !== "function") {
        throw new Error("live_transcription_not_supported");
      }
      pending = true;
      mode = selected;
      lines = []; interim = ""; parts = []; bytes = 0; artifact = null;
      committedIndices = new Set();
      recognitionFailed = false;
      computerAudio = "off";
      computerAudioNotice = "";
      serverTranscription = false;
      try {
        if (useComputerAudio) {
          useComputerAudio = await acquireDisplayAudio();
        }
        if (selected !== "transcribe" || useComputerAudio) {
          if (!host.mediaDevices?.getUserMedia) throw new Error("microphone_not_supported");
          microphoneStream = await host.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
          stream = microphoneStream;
        }
        if (useComputerAudio) {
          useComputerAudio = await mixComputerAudio();
        }
        if (requestedComputerAudio && !useComputerAudio && !computerAudioNotice) {
          computerAudio = "mic-only";
          computerAudioNotice = copy("meeting-computer-audio-unsupported",
            "컴퓨터 소리 공유를 지원하지 않아 마이크만으로 계속합니다.");
        }
        stream = mixedStream || microphoneStream;
        serverTranscription = useComputerAudio && selected !== "record";
        active = true;
        startedAt = Date.now();
        if (selected !== "transcribe") startMainRecorder();
        if (serverTranscription) startChunkRecorder();
        if (!useComputerAudio && selected !== "record") {
          recognizer = new Recognition();
          recognizer.lang = "ko-KR";
          recognizer.continuous = true;
          recognizer.interimResults = true;
          recognizer.onresult = (event) => {
            let provisional = "";
            for (let i = event.resultIndex || 0; i < event.results.length; i += 1) {
              const row = event.results[i];
              const value = String(row?.[0]?.transcript || "").trim();
              if (!value) continue;
              if (row.isFinal) {
                if (!committedIndices.has(i)) { lines.push(value); committedIndices.add(i); }
              } else provisional += (provisional ? " " : "") + value;
            }
            interim = provisional;
            notify();
          };
          recognizer.onerror = (event) => {
            recognitionFailed = true;
            interim = "";
            report("transcription_error:" + String(event?.error || "unknown"));
            if (mode === "transcribe") void stop();
            notify();
          };
          recognizer.onend = () => {
            if (recognitionEndResolver) { recognitionEndResolver(); recognitionEndResolver = null; }
            if (active && !recognitionFailed && mode !== "record") {
              committedIndices = new Set();
              restartTimer = setTimeout(() => {
                restartTimer = null;
                if (!active || recognitionFailed) return;
                try { recognizer.start(); }
                catch (_) { recognitionFailed = true; report("transcription_restart_failed"); notify(); }
              }, 350);
            }
          };
          try { recognizer.start(); }
          catch (error) {
            recognitionFailed = true;
            report("transcription_start_failed");
            if (selected === "transcribe") throw error;
          }
        }
        if (!recognitionFailed) report(selected === "record" ? "recording" : "meeting_active");
        notify();
        return snapshot();
      } catch (error) {
        active = false;
        serverTranscription = false;
        clearTimeout(chunkTimer);
        chunkTimer = null;
        try { recognizer?.abort?.(); } catch (_) {}
        try { if (recorder?.state !== "inactive") recorder?.stop?.(); } catch (_) {}
        try { if (chunkRecorder?.state !== "inactive") chunkRecorder?.stop?.(); } catch (_) {}
        stopTracks(); recorder = null; recognizer = null; chunkRecorder = null;
        report("meeting_start_failed");
        throw error;
      } finally {
        pending = false;
        notify();
      }
    }
    async function stop() {
      if (stopPromise) return stopPromise;
      if (!active) return snapshot();
      active = false;
      serverTranscription = false;
      clearTimeout(restartTimer);
      restartTimer = null;
      let recognitionDone = Promise.resolve();
      if (recognizer) {
        const currentRecognition = recognizer;
        recognitionDone = new Promise((resolve) => {
          const timeout = setTimeout(() => { recognitionEndResolver = null; resolve(); }, 1200);
          recognitionEndResolver = () => { clearTimeout(timeout); resolve(); };
        });
        try { currentRecognition.stop(); }
        catch (_) { recognitionEndResolver?.(); recognitionEndResolver = null; }
        recognizer = null;
      }
      stopPromise = (async () => {
        await recognitionDone;
        await stopChunkRecorder();
        // A final chunk is uploaded in onstop. Wait for the short queue so the
        // last words are not dropped, while keeping a bounded UI stop.
        await new Promise((resolve) => {
          const timer = setTimeout(resolve, 8000);
          chunkQueue.finally(() => { clearTimeout(timer); resolve(); });
        });
        if (recorder) {
          const current = recorder;
          if (current.state !== "inactive") {
            await new Promise((resolve) => {
              const prior = current.onstop;
              current.onstop = (event) => { if (typeof prior === "function") prior(event); resolve(); };
              try { current.stop(); } catch (_) { resolve(); }
            });
          }
          if (parts.length) artifact = new Blob(parts, { type: current.mimeType || "audio/webm" });
          recorder = null;
        }
        stopTracks();
        computerAudio = "off";
        interim = "";
        report(recognitionFailed ? "meeting_stopped_with_transcription_error" : "meeting_stopped");
        notify();
        return snapshot();
      })();
      try { return await stopPromise; }
      finally { stopPromise = null; }
    }
    function discard() {
      if (active || pending || stopPromise) throw new Error("meeting_active");
      parts = []; lines = []; interim = ""; artifact = null; bytes = 0; startedAt = 0; mode = "";
      recognitionFailed = false; computerAudio = "off"; computerAudioNotice = "";
      notify();
    }
    return Object.freeze({ start, stop, discard, snapshot });
  }

  function mount(win, doc) {
    // The first-class sidebar entry and central workspace are static HTML.
    // Never append a second nav button or create a modal at runtime.
    const trigger = doc.getElementById("meetingNavButton");
    const dialog = doc.getElementById("meetingView");
    if (!trigger || !dialog) return null;
    const find = (id) => doc.getElementById(id);
    const status = find("meetingStatus"), statusText = find("meetingStatusText");
    const elapsed = find("meetingElapsed");
    const text = find("meetingTranscript");
    const startButton = find("meetingStart"), stopButton = find("meetingStop");
    const downloadAudio = find("meetingDownloadAudio"), downloadText = find("meetingDownloadText");
    const interim = find("meetingInterim");
    const draftInClaw = find("meetingDraftInClaw");
    const driveAudio = find("meetingSaveAudioDrive"), driveText = find("meetingSaveTextDrive");
    const exportsRow = find("meetingExports"), unsavedNote = find("meetingUnsavedNote");
    const transcriptBlock = find("meetingTranscriptBlock");
    const computerRow = find("meetingComputerAudioRow");
    const computerToggle = find("meetingComputerAudio");
    const computerHint = find("meetingComputerAudioHint");
    const computerDisclosure = find("meetingComputerAudioDisclosure");
    const computerNotice = find("meetingComputerAudioNotice");
    const computerSupported = supportsComputerAudio(win);
    if (computerRow) computerRow.hidden = !computerSupported;
    if (!computerSupported && computerToggle) computerToggle.checked = false;
    let uploadInFlight = false;
    let uploadAbort = null;
    let signedIn = false, audio = null;
    let elapsedTimer = 0;
    const statuses = {
      recording: "녹음 중 · 마이크가 켜져 있습니다.",
      meeting_active: "회의 중 · 마이크가 켜져 있습니다.",
      meeting_stopped: "회의 종료 · 결과를 확인하고 다운로드하세요.",
      meeting_stopped_with_transcription_error: "회의 종료 · 받아쓰기가 일부 중단됐습니다. 녹음 파일을 확인하세요.",
      recording_error: "녹음 장치 오류가 발생했습니다. 자료를 확인하세요.",
      recording_size_limit: "녹음 용량 한도에 도달하여 종료합니다.",
      meeting_start_failed: "마이크를 시작하지 못했습니다. 권한 또는 브라우저를 확인하세요.",
      transcription_start_failed: "받아쓰기를 시작하지 못했습니다. 녹음이 켜져 있다면 계속 기록됩니다.",
      transcription_restart_failed: "받아쓰기가 중단됐습니다. 녹음이 켜져 있다면 계속 기록됩니다.",
    };
    const say = (value) => {
      // The status paragraph keeps role=status/aria-live; the text lives in a
      // child span so the elapsed timer beside it never gets wiped.
      statusText.textContent = statuses[value] || (value.startsWith("transcription_error")
        ? "받아쓰기가 중단됐습니다. 녹음이 켜져 있다면 계속 기록됩니다."
        : value);
    };
    const currentMode = () => dialog.querySelector('input[name="meetingMode"]:checked')?.value || "record";
    function updateComputerAudioCopy() {
      if (!computerRow) return;
      if (!computerSupported) { computerRow.hidden = true; return; }
      computerRow.hidden = false;
      const enabled = Boolean(computerToggle?.checked);
      const state = controller.snapshot();
      if (computerHint) computerHint.hidden = !enabled || state.active;
      if (computerDisclosure) computerDisclosure.hidden = !enabled || currentMode() === "record";
      if (computerNotice) {
        computerNotice.textContent = state.computerAudioNotice;
        computerNotice.hidden = !state.computerAudioNotice;
      }
    }
    function formatElapsed(startedAt) {
      const total = Math.max(0, Math.floor((Date.now() - startedAt) / 1000));
      const seconds = String(total % 60).padStart(2, "0");
      const minutes = Math.floor(total / 60);
      const hours = Math.floor(minutes / 60);
      return hours > 0
        ? hours + ":" + String(minutes % 60).padStart(2, "0") + ":" + seconds
        : minutes + ":" + seconds;
    }
    function tickElapsed() {
      if (!elapsedTimer) return;
      const startedAt = controller?.snapshot?.().startedAt || 0;
      if (!startedAt) return;
      elapsed.textContent = "· " + formatElapsed(startedAt);
    }
    function stopElapsed() {
      win.clearInterval(elapsedTimer);
      elapsedTimer = 0;
      elapsed.textContent = "";
      elapsed.hidden = true;
    }
    function startElapsed() {
      stopElapsed();
      elapsed.hidden = false;
      elapsedTimer = win.setInterval(tickElapsed, 1000);
      tickElapsed();
    }
    // Results exist only after the meeting stops: before that the export row
    // stays hidden entirely (대표 결정 2026-11-08 — disabled gray buttons
    // read as broken). A Drive upload in flight is the one transient that
    // keeps its visible-but-disabled state.
    function applyResultVisibility() {
      const active = controller.snapshot().active;
      const hasAudio = Boolean(audio) && !active;
      const hasText = Boolean(text.value.trim()) && !active;
      const mode = currentMode();
      const audioVisible = hasAudio && mode !== "transcribe";
      const textVisible = hasText && mode !== "record";
      downloadAudio.hidden = !audioVisible;
      driveAudio.hidden = !audioVisible;
      downloadText.hidden = !textVisible;
      driveText.hidden = !textVisible;
      draftInClaw.hidden = !textVisible;
      const anyVisible = audioVisible || textVisible;
      exportsRow.hidden = !anyVisible;
      unsavedNote.hidden = !anyVisible;
      // The editable transcript panel belongs to the transcription modes only;
      // record-only never shows it, live or otherwise.
      transcriptBlock.hidden = mode === "record";
      driveAudio.disabled = !hasAudio || !signedIn || uploadInFlight;
      driveText.disabled = !hasText || !signedIn || uploadInFlight;
      updateComputerAudioCopy();
    }
    const controller = createController({
      MediaRecorder: win.MediaRecorder,
      SpeechRecognition: win.SpeechRecognition || win.webkitSpeechRecognition,
      mediaDevices: win.navigator?.mediaDevices,
      navigator: win.navigator,
      AudioContext: win.AudioContext || win.webkitAudioContext,
      isSecureContext: win.isSecureContext,
      fetch: typeof win.fetch === "function" ? win.fetch.bind(win) : null,
      translate: (key) => win.__padiemLocale?.text?.(key) || "",
      report: say,
      change: (state) => {
        startButton.disabled = state.active || state.pending || !signedIn;
        stopButton.disabled = !state.active;
        dialog.querySelectorAll('input[name="meetingMode"]').forEach((radio) => { radio.disabled = state.active || state.pending; });
        if (computerToggle) computerToggle.disabled = state.active || state.pending;
        if (!state.active && state.artifact) audio = state.artifact;
        // Preserve user edits after stop; the recognizer owns text only while active.
        if (state.active) text.value = state.transcript;
        interim.textContent = state.interim ? "인식 중: " + state.interim : "";
        if (state.active && !elapsedTimer) startElapsed();
        applyResultVisibility();
      },
    });
    dialog.querySelectorAll('input[name="meetingMode"]').forEach((radio) => {
      radio.addEventListener("change", applyResultVisibility);
    });
    computerToggle?.addEventListener("change", updateComputerAudioCopy);
    function download(blob, name) {
      const url = win.URL.createObjectURL(blob);
      const anchor = doc.createElement("a");
      anchor.href = url; anchor.download = name;
      anchor.style.display = "none"; doc.body.appendChild(anchor);
      anchor.click(); anchor.remove();
      win.setTimeout(() => win.URL.revokeObjectURL(url), 60000);
    }
    function open() {
      const shell = doc.querySelector(".app-shell");
      if (!shell) return false;
      shell.dataset.state = "meeting";
      dialog.hidden = false;
      trigger.setAttribute("aria-current", "page");
      // Owner decision: a visitor may open the page. Recording, drafting and
      // Drive saving still require a session, so the note says what is missing
      // instead of the click doing nothing.
      signedIn = win.PadiemAuthSession?.get?.()?.authenticated === true || signedIn;
      if (!signedIn) say("파디엠 로그인 후 회의 정리를 이용할 수 있습니다.");
      // Use the same app.js view synchronizer as Claw, Calendar, Connectors.
      win.dispatchEvent(new win.CustomEvent("padiem:meeting-open"));
      shell?.classList.remove("sidebar-open");
      find("mobileMenu")?.setAttribute("aria-expanded", "false");
      if (find("sidebarScrim")) find("sidebarScrim").hidden = true;
      void loadRecords();
      return true;
    }
    trigger.addEventListener("click", open);
    // Keep the recording controls in view; changing sidebar workspaces while
    // microphone capture is live could otherwise conceal the active recorder.
    doc.addEventListener("click", (event) => {
      if (!controller.snapshot().active && !uploadInFlight) return;
      const nav = event.target?.closest?.(".side-nav .side-item, #newChatButton");
      if (!nav || nav === trigger) return;
      event.preventDefault();
      event.stopImmediatePropagation?.();
      say("회의 녹음 또는 업로드를 종료한 뒤 다른 화면으로 이동할 수 있습니다.");
    }, true);
    win.addEventListener("beforeunload", (event) => {
      if (!controller.snapshot().active && !uploadInFlight) return;
      event.preventDefault();
      event.returnValue = "";
    });
    win.addEventListener("padiem:auth-state", (event) => {
      signedIn = event?.detail?.authenticated === true;
      if (!signedIn || recordsInFlight?.owner !== win.PadiemAuthSession?.get?.()?.ownerKey) recordsInFlight = null;
      startButton.disabled = !signedIn || controller.snapshot().active;
      if (!signedIn) {
        uploadAbort?.abort();
        audio = null; text.value = ""; interim.textContent = "";
        dialog.hidden = true;
        trigger.setAttribute("aria-current", "false");
        const discard = () => {
          audio = null; text.value = "";
          stopElapsed();
          // The ledger is server-side owner data; leaving the browser session must
          // drop the in-page handle so the next sign-in cannot address it.
          meetingRef = "";
          if (recordsList) recordsList.replaceChildren();
          if (recordsDetail) recordsDetail.replaceChildren();
          if (recordsStatus) recordsStatus.textContent = "";
          if (saveTitleButton) saveTitleButton.disabled = true;
          trashUi?.reset();
          controller.discard();
          applyResultVisibility();
        };
        if (controller.snapshot().active) void controller.stop().then(discard);
        else discard();
        say("로그아웃되어 회의 데이터를 지웠습니다.");
      }
    });
    startButton.addEventListener("click", async () => {
      if (!signedIn || uploadInFlight) return;
      if ((audio || text.value.trim()) && typeof win.confirm === "function" &&
          !win.confirm("이전 회의 결과가 지워집니다. 파일을 보관했습니까?")) return;
      audio = null; text.value = "";
      stopElapsed();
      applyResultVisibility();
      const selected = dialog.querySelector('input[name="meetingMode"]:checked')?.value;
      const withComputerAudio = computerSupported && Boolean(computerToggle?.checked);
      startButton.disabled = true;
      try {
        await controller.start(selected, { computerAudio: withComputerAudio });
        void startLedger(selected);
      }
      catch (error) { say(error.message === "live_transcription_not_supported" ? "이 브라우저는 실시간 받아쓰기를 지원하지 않습니다." : statuses.meeting_start_failed); }
      finally { if (!controller.snapshot().active) startButton.disabled = !signedIn; }
    });
    stopButton.addEventListener("click", async () => {
      stopButton.disabled = true;
      const state = await controller.stop();
      text.value = state.transcript;
      audio = state.artifact;
      stopElapsed();
      applyResultVisibility();
      void closeLedger();
    });
    text.addEventListener("input", applyResultVisibility);
    draftInClaw.addEventListener("click", () => {
      if (!signedIn || uploadInFlight || controller.snapshot().active || !text.value.trim()) return;
      const composer = find("messageInput");
      const clawNav = find("clawNavButton");
      const prompt = "다음 회의에서 받아쓴 글을 바탕으로 회의 정리 초안을 작성해 주세요. 원문에 없는 사실·담당자·기한을 추정하지 말고, 주요 논의·결정사항·할 일 후보·미정 사항을 구분해 주세요.\\n\\n" + text.value.trim();
      // #5895-C: no transcript length ceiling. The composer carries the whole
      // transcript; only a missing composer blocks the handoff.
      if (!composer || !clawNav) {
        say("Claw 입력창을 열 수 없습니다. TXT를 내려받아 파일로 전달하세요.");
        return;
      }
      clawNav.click();
      if (doc.querySelector(".app-shell")?.dataset.state !== "claw") { say("Claw 화면을 열 수 없습니다."); return; }
      composer.value = prompt;
      composer.dispatchEvent(new win.Event("input", { bubbles: true }));
      // setNavActive() from the Claw navigation hides the meeting workbench.
      composer.focus?.();
      // Human chooses Send through the existing authorized composer form, never automatic.
    });
    // #4647 meeting ledger. PADIEM stores only the record index (title, mode,
    // times, Drive file id); audio and transcript bytes stay in the browser and in
    // the user's own Drive. A ledger failure must never stop, discard or falsely
    // complete a recording, so every call below degrades to a truthful note.
    const LEDGER = "/api/claw/meetings";
    const MODE_LABEL = { record: "녹음만", transcribe: "받아쓰기만", both: "녹음 + 받아쓰기" };
    const recordsList = find("meetingRecordsList"), recordsEmpty = find("meetingRecordsEmpty");
    const recordsStatus = find("meetingRecordsStatus"), recordsDetail = find("meetingRecordsDetail");
    const titleInput = find("meetingTitleInput"), saveTitleButton = find("meetingSaveTitle");
    const trashApi = root && root.PadiemMeetingTrash ? root.PadiemMeetingTrash
      : (typeof require === "function" ? require("./meeting-trash.js") : null);
    let meetingRef = "", recordsInFlight = null, trashUi = null;
    const note = (value) => { if (recordsStatus) recordsStatus.textContent = value; };
    async function ledger(method, path, payload) {
      const response = await win.fetch(path, {
        method, credentials: "same-origin", cache: "no-store", redirect: "error",
        headers: payload === undefined
          ? { "Accept": "application/json" }
          : { "Accept": "application/json", "Content-Type": "application/json" },
        body: payload === undefined ? undefined : JSON.stringify(payload),
      });
      const data = await response.json().catch(() => null);
      if (!response.ok || !data || data.ok !== true) {
        throw new Error((data && data.error && data.error.code) || "ledger_unavailable");
      }
      return data;
    }
    function renderRecords(rows) {
      if (!recordsList) return;
      recordsList.replaceChildren();
      if (recordsEmpty) recordsEmpty.hidden = rows.length > 0;
      rows.forEach((row) => {
        const item = doc.createElement("div");
        item.className = "meeting-record";
        const open = doc.createElement("button");
        open.type = "button"; open.className = "meeting-record-open";
        open.textContent = row.title + " · " + (MODE_LABEL[row.mode] || row.mode)
          + " · " + (row.status === "active" ? "하는 중" : "종료");
        open.addEventListener("click", () => { void openRecord(row.meeting_ref); });
        const remove = doc.createElement("button");
        remove.type = "button"; remove.className = "meeting-record-delete";
        remove.textContent = "삭제";
        remove.addEventListener("click", () => { void removeRecord(row.meeting_ref); });
        item.append(open, remove);
        recordsList.appendChild(item);
      });
    }
    async function loadRecords({ afterRestore = false } = {}) {
      if (trashUi && trashUi.showingTrash()) return trashUi.loadTrash();
      if (afterRestore && recordsInFlight) recordsInFlight.pending = true;
      if (!signedIn || !recordsList || recordsInFlight) return;
      const read = { owner: win.PadiemAuthSession?.get?.()?.ownerKey };
      recordsInFlight = read;
      try {
        // A refresh must not erase the verdict the user just acted on (delete,
        // title saved), so the note is left standing unless this call failed.
        const data = await ledger("GET", LEDGER);
        if (read === recordsInFlight && !trashUi?.showingTrash()) renderRecords(data.meetings || []);
      } catch (_) {
        if (read !== recordsInFlight || trashUi?.showingTrash()) return;
        renderRecords([]);
        note("회의 기록을 불러오지 못했습니다. 녹음과 다운로드는 계속 사용할 수 있습니다.");
      } finally {
        if (read === recordsInFlight) {
          recordsInFlight = null;
          if (read.pending && !dialog.hidden) void loadRecords();
        }
      }
    }
    function renderDetail(data) {
      if (!recordsDetail) return;
      recordsDetail.replaceChildren();
      const heading = doc.createElement("p");
      heading.className = "meeting-record-heading";
      heading.textContent = data.meeting.title + " · "
        + (data.meeting.ended_at ? "종료" : "하는 중");
      recordsDetail.appendChild(heading);
      (data.artifacts || []).forEach((artifact) => {
        const line = doc.createElement("p");
        line.className = "meeting-record-artifact";
        if (artifact.state === "drive_saved" && artifact.drive_file_id) {
          // Only a real Drive receipt becomes a link; nothing is claimed for the
          // file when the upload itself never completed.
          const link = doc.createElement("a");
          link.href = "https://drive.google.com/file/d/"
            + encodeURIComponent(artifact.drive_file_id) + "/view";
          link.target = "_blank"; link.rel = "noopener noreferrer";
          link.textContent = artifact.filename || artifact.kind;
          line.append((artifact.kind === "audio" ? "녹음 원본: "
            : artifact.kind === "transcript" ? "받아쓴 글: " : "회의록: "), link);
        } else {
          line.textContent = (artifact.kind === "audio" ? "녹음 원본: "
            : artifact.kind === "transcript" ? "받아쓴 글: " : "회의록: ")
            + (artifact.state === "local_only" ? "이 기기에만 있음 (Drive 미저장)"
               : "Drive 저장 실패");
        }
        recordsDetail.appendChild(line);
      });
      (data.actions || []).forEach((action) => {
        const line = doc.createElement("p");
        line.className = "meeting-record-action";
        line.textContent = (action.kind === "decision" ? "결정: " : "후속: ") + action.summary
          + (action.owner_label ? " · " + action.owner_label : "")
          + (action.due_date ? " · " + action.due_date : "")
          + " · " + (action.status === "candidate" ? "후보"
            : action.status === "confirmed" ? "확정"
              : action.status === "dismissed" ? "보류 취소" : "일정 등록됨");
        recordsDetail.appendChild(line);
      });
    }
    async function openRecord(ref) {
      meetingRef = ref;
      if (saveTitleButton) saveTitleButton.disabled = true;
      try {
        const data = await ledger("GET", LEDGER + "/" + encodeURIComponent(ref));
        renderDetail(data);
        if (titleInput) titleInput.value = data.meeting.title;
        if (saveTitleButton) saveTitleButton.disabled = false;
        note("");
      } catch (_) {
        note("회의 기록을 확인하지 못했습니다.");
      }
    }
    async function removeRecord(ref) {
      if (trashUi) return trashUi.removeRecord(ref);
    }
    async function startLedger(mode) {
      if (!signedIn) return;
      meetingRef = "";
      const title = (titleInput && titleInput.value.trim())
        || ("회의 " + new Date().toISOString().slice(0, 10));
      try {
        const data = await ledger("POST", LEDGER, { title, mode });
        meetingRef = data.meeting.meeting_ref;
      } catch (_) {
        meetingRef = "";
        note("회의 기록을 시작하지 못했습니다. 녹음 자체는 계속됩니다.");
      }
    }
    async function closeLedger() {
      if (!meetingRef) return;
      // The reference stays live after ending: the Drive save for this meeting
      // happens once the recording has stopped, and must still be attached.
      try {
        await ledger("POST", LEDGER + "/" + encodeURIComponent(meetingRef) + "/end", {});
      } catch (_) {
        note("회의 종료 상태를 기록하지 못했습니다. 결과는 그대로 남아 있습니다.");
      }
      await loadRecords();
    }
    async function recordArtifact(kind, receipt, blob) {
      if (!meetingRef) return;
      try {
        await ledger("POST", LEDGER + "/" + encodeURIComponent(meetingRef) + "/artifacts", {
          kind, state: "drive_saved", drive_file_id: receipt.fileId,
          filename: receipt.name || ("padiem-meeting-" + kind),
          mime_type: blob.type, byte_size: blob.size,
        });
      } catch (_) {
        note("Google Drive 파일은 저장됐지만 회의 기록에 참조를 남기지 못했습니다.");
      }
    }
    trashUi = trashApi ? trashApi.mount({
      win, doc, ledgerPath: LEDGER, ledger, status: recordsStatus, list: recordsList,
      empty: recordsEmpty, detail: recordsDetail, toggle: find("meetingTrashToggle"),
      getMeetingRef: () => meetingRef, setMeetingRef: (value) => { meetingRef = value; },
      setSaveTitleDisabled: (value) => { if (saveTitleButton) saveTitleButton.disabled = value; },
      loadLive: loadRecords,
    }) : null;
    if (saveTitleButton) saveTitleButton.addEventListener("click", async () => {
      if (!meetingRef || !titleInput) return;
      saveTitleButton.disabled = true;
      try {
        await ledger("PATCH", LEDGER + "/" + encodeURIComponent(meetingRef),
                     { title: titleInput.value.trim() });
        note("회의 제목을 기록에 저장했습니다.");
        await loadRecords();
      } catch (_) {
        note("회의 제목을 저장하지 못했습니다.");
      } finally {
        saveTitleButton.disabled = !meetingRef;
      }
    });
    async function storeInDrive(kind) {
      if (!signedIn || uploadInFlight || controller.snapshot().active) return;
      const blob = kind === "audio"
        ? (audio ? new Blob([audio], { type: audio.type.split(";", 1)[0] }) : null)
        : (text.value.trim() ? new Blob([text.value], { type: "text/plain" }) : null);
      if (!blob) return;
      const provider = win.PadiemMeetingDriveUpload;
      if (!provider?.upload) { say("Google Drive 업로드를 사용할 수 없습니다. 다운로드하여 보관해 주세요."); return; }
      uploadInFlight = true;
      uploadAbort = new win.AbortController();
      startButton.disabled = true;
      driveAudio.disabled = true;
      driveText.disabled = true;
      say("Google Drive에 저장하는 중입니다. 파일은 Padiem 서버에 저장되지 않습니다.");
      try {
        const result = await provider.upload(blob, { signal: uploadAbort.signal });
        if (!signedIn) return;
        // Report success only on real Drive files.create receipt, never on local completion.
        statusText.replaceChildren(doc.createTextNode("고객 Google Drive 저장 완료 · "));
        const link = doc.createElement("a");
        link.href = "https://drive.google.com/file/d/" + encodeURIComponent(result.fileId) + "/view";
        link.target = "_blank"; link.rel = "noopener noreferrer";
        link.textContent = "Google Drive에서 열기";
        statusText.append(link);
        void recordArtifact(kind === "text" ? "transcript" : kind, result, blob);
      } catch (error) {
        if (!signedIn) return;
        const code = error?.code || "";
        if (provider?.reportUploadLimitError?.(error, say)) return;
        if (code === "drive_write_unavailable") {
          // The button stays visible by design; a missing Drive write grant
          // gets a short notice with the connection screen one click away.
          statusText.replaceChildren(doc.createTextNode(
            "Google Drive 쓰기 권한이 아직 연결되지 않았습니다. "));
          const connect = doc.createElement("a");
          connect.href = "#";
          connect.textContent = "연결 화면으로 이동";
          connect.addEventListener("click", (event) => {
            event.preventDefault();
            find("connectorsNavButton")?.click();
          });
          statusText.append(connect);
          statusText.append(doc.createTextNode(" · 파일을 먼저 다운로드하여 보관해 주세요."));
        } else {
          say("Google Drive 저장에 실패했습니다. 녹음·받아쓰기 원본은 이 화면에 남아 있습니다. 파일을 다운로드해 보관해 주세요.");
        }
      } finally {
        uploadInFlight = false;
        uploadAbort = null;
        startButton.disabled = !signedIn || controller.snapshot().active;
        applyResultVisibility();
      }
    }
    driveAudio.addEventListener("click", () => { void storeInDrive("audio"); });
    driveText.addEventListener("click", () => { void storeInDrive("text"); });
    downloadAudio.addEventListener("click", () => {
      if (audio && !controller.snapshot().active) {
        download(audio, "padiem-meeting-" + Date.now() + (audio.type.includes("mp4") ? ".m4a" : ".webm"));
      }
    });
    downloadText.addEventListener("click", () => {
      if (text.value.trim() && !controller.snapshot().active) {
        download(new Blob([text.value], { type: "text/plain;charset=utf-8" }), "padiem-meeting-" + Date.now() + ".txt");
      }
    });
    // Called from the shared Claw form before any model request. Only explicit meeting setup
    // intents are diverted. Other prompts continue to the existing P01 route.
    function tryOpenFromClaw(value) {
      const shell = doc.querySelector(".app-shell");
      if (!signedIn || shell?.dataset.state !== "claw" || !isMeetingIntent(value)) return false;
      return open();
    }
    /* #4647/#3531: this module owns its own composer interception instead of
       forking the shared submit handler in app.js, which must stay a plain
       general-chat submit with no shell-state branch (#3531). A capture-phase
       listener runs before that handler on the same form: an explicit
       meeting-setup intent in the Claw shell opens the workbench and consumes
       the submit, and every other prompt reaches the general conversation
       exactly as before. */
    let composerSubmitHookInstalled = false;
    function interceptComposerSubmit() {
      if (composerSubmitHookInstalled) return;
      const form = doc.getElementById("composerForm");
      if (!form) return;
      composerSubmitHookInstalled = true;
      form.addEventListener("submit", (event) => {
        const field = doc.getElementById("messageInput");
        if (!field || !tryOpenFromClaw(field.value)) return;
        event.preventDefault();
        event.stopImmediatePropagation();
        field.value = "";
      }, true);
    }
    interceptComposerSubmit();
    applyResultVisibility();
    return Object.freeze({ open, tryOpenFromClaw, controller });
  }
  return Object.freeze({ MODES, isMeetingIntent, chooseMime, supportsComputerAudio, createController, mount });
});
