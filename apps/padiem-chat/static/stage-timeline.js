(() => {
  "use strict";
  // #stage-card (PR1, #7216 split): the turn stage timeline lives in its own
  // module so message-lifecycle.js stays under its size cap. The lifecycle
  // module delegates recording/rendering here through window.PadiemStageTimeline
  // and passes the article dataset accessors it owns.

  const taskEventCatalog = Object.freeze({
    request_sent: Object.freeze({ ko: "요청을 전달했어요.", en: "Your request was sent." }),
    request_accepted: Object.freeze({ ko: "요청을 접수했어요.", en: "Request accepted." }),
    question_checked: Object.freeze({ ko: "질문을 확인했어요.", en: "Question checked." }),
    reference_context: Object.freeze({ ko: "참고 정보를 확인했어요.", en: "Reference context checked." }),
    planning: Object.freeze({ ko: "답 방향을 정리했어요.", en: "Response plan prepared." }),
    tool_check: Object.freeze({ ko: "도구를 확인했어요.", en: "Tool availability checked." }),
    tool_started: Object.freeze({ ko: "도구 작업을 시작했어요.", en: "Tool work started." }),
    tool_completed: Object.freeze({ ko: "도구 작업을 마쳤어요.", en: "Tool work completed." }),
    tool_failed: Object.freeze({ ko: "도구 작업을 하지 못했어요.", en: "Tool work could not finish." }),
    pc_work: Object.freeze({ ko: "PC 작업을 진행했어요.", en: "PC work started." }),
    answer_started: Object.freeze({ ko: "답변을 만들기 시작했어요.", en: "Started building the answer." }),
    web_search: Object.freeze({ ko: "웹 검색을 마쳤어요.", en: "Web search finished." }),
    deep_research: Object.freeze({ ko: "심층 리서치를 사용했어요.", en: "Used deep research." }),
    evidence: Object.freeze({ ko: "출처와 근거를 확인했어요.", en: "Checked the sources and evidence." }),
    retry_started: Object.freeze({ ko: "다시 시도하는 중이에요.", en: "Retrying." }),
    retry_completed: Object.freeze({ ko: "다시 시도했어요.", en: "Retried." }),
    delayed: Object.freeze({ ko: "응답이 평소보다 오래 걸리고 있어요", en: "This is taking longer than usual" }),
    stalled: Object.freeze({ ko: "답이 잠시 멈춘 것 같아요. 계속 기다리는 중이에요", en: "The answer seems paused. Still waiting" }),
  });

  const progressLabelCatalog = Object.freeze({
    run_started: ["질문을 확인하는 중이에요"],
    context_prepared: ["질문을 확인하는 중이에요"],
    plan_created: ["답변 방향을 정리하는 중이에요"],
    tool_started: ["웹 검색을 하는 중이에요", "PC 작업을 준비하는 중이에요", "PC 작업을 하는 중이에요", "도구를 사용하는 중이에요"],
    tool_completed: ["웹 검색을 마쳤어요", "PC 작업을 마쳤어요", "도구 사용을 마쳤어요"],
    tool_failed: ["웹 검색을 하지 못했어요", "PC 작업 결과를 확인하지 못했어요", "PC 작업을 하지 못했어요", "도구 작업을 하지 못했어요"],
    retry_started: ["다시 시도하는 중이에요"],
    retry_completed: ["다시 시도했어요"],
    answer_started: ["답변을 만드는 중이에요"],
    pc_progress: ["PC 요청을 받았어요", "PC가 작업을 시작했어요", "PC 작업을 하는 중이에요", "PC 결과를 확인했어요"],
    heartbeat: ["작업 중"],
  });
  const progressLabelEnglish = Object.freeze({
    "PC 작업 결과를 확인하지 못했어요": "We couldn't confirm the PC task result",
  });
  const progressKindSet = new Set(Object.keys(progressLabelCatalog));
  const progressStageSet = new Set(["accepted", "picked_up", "executing", "result"]);

  function recordTaskEvent(article, key, env) {
    if (!article || !taskEventCatalog[key]) return;
    const events = env.events();
    if (!events.includes(key)) {
      events.push(key);
      env.append({ type: "event", key, at: Date.now() });
    }
    env.setEvents(events);
    env.refresh();
  }

  function clearTaskEvent(article, key, env) {
    if (!article || !taskEventCatalog[key]) return false;
    env.setEvents(env.events().filter((candidate) => candidate !== key));
    const timeline = env.timeline()
      .filter((entry) => !(entry.type === "event" && entry.key === key));
    env.setTimeline(timeline.slice(-env.limit));
    env.refresh();
    return true;
  }

  // PR1.1 (가): one stage is one row. A completion or failure frame replaces
  // the still-open row of the same family instead of adding a second row;
  // other tools stay independent. The family comes from the fixed label
  // wording because frames carry no tool field.
  function stageFamily(kind, label) {
    if (kind === "retry_started" || kind === "retry_completed") return "retry";
    if (typeof label !== "string") return "";
    if (label.startsWith("웹 검색")) return "web";
    if (label.startsWith("PC 작업") || label.startsWith("PC가") || label.startsWith("PC 요청") || label.startsWith("PC 결과")) return "pc";
    if (kind === "tool_started" || kind === "tool_completed" || kind === "tool_failed") return "tool";
    return "";
  }

  const pcProgressRowLabels = Object.freeze({
    accepted: "PC 작업을 하는 중이에요",
    picked_up: "PC 작업을 하는 중이에요",
    executing: "PC 작업을 하는 중이에요",
    result: "PC 결과를 확인했어요",
  });

  function latestStageIndex(entries, family) {
    for (let index = entries.length - 1; index >= 0; index--) {
      const entry = entries[index];
      if (entry && entry.type === "progress" && stageFamily(entry.kind, entry.label) === family) return index;
    }
    return -1;
  }

  function stageIsOpen(entry) {
    return entry.kind === "tool_started" || entry.kind === "retry_started" || entry.kind === "pc_progress";
  }

  function recordProgressFrame(article, value, env) {
    if (!article || !value || typeof value !== "object" || Array.isArray(value)
        || value.type !== "progress" || typeof value.kind !== "string" || !progressKindSet.has(value.kind)
        || !Number.isSafeInteger(value.sequence) || value.sequence < 1
        || typeof value.label !== "string") return false;
    const keys = Object.keys(value);
    if (keys.some((key) => !["type", "kind", "stage", "sequence", "elapsed_ms", "label"].includes(key))) return false;
    if (Object.hasOwn(value, "elapsed_ms")
        && (!Number.isSafeInteger(value.elapsed_ms) || value.elapsed_ms < 0)) return false;
    if (value.kind === "pc_progress") {
      if (typeof value.stage !== "string" || !progressStageSet.has(value.stage)) return false;
    } else if (Object.hasOwn(value, "stage")) return false;
    if (!progressLabelCatalog[value.kind].includes(value.label)) return false;
    const previous = env.timeline().filter((entry) => entry.type === "progress").at(-1);
    if (previous && value.sequence <= previous.sequence) return false;
    const entries = env.timeline();
    const family = stageFamily(value.kind, value.label);
    const latestIndex = family ? latestStageIndex(entries, family) : -1;
    const latest = latestIndex >= 0 ? entries[latestIndex] : null;
    const isCompletion = value.kind === "tool_completed" || value.kind === "tool_failed"
      || value.kind === "retry_completed";
    if (latest && isCompletion) {
      if (!stageIsOpen(latest)) return true; // duplicate terminal frame: row exists
      const now = Date.now();
      const replaced = { ...latest, kind: value.kind, label: value.label, sequence: value.sequence, at: now };
      const elapsed = Number.isSafeInteger(value.elapsed_ms) ? value.elapsed_ms
        : (Number.isSafeInteger(latest.at) ? Math.max(0, now - latest.at) : null);
      if (elapsed !== null) replaced.ms = elapsed;
      delete replaced.stage;
      entries[latestIndex] = replaced;
      env.setTimeline(entries.slice(-env.limit));
      env.refresh();
      return true;
    }
    if (latest && stageIsOpen(latest)
        && (value.kind === "tool_started" || value.kind === "retry_started")) {
      entries[latestIndex] = { ...latest, label: value.label, sequence: value.sequence };
      env.setTimeline(entries.slice(-env.limit));
      env.refresh();
      return true;
    }
    if (latest && stageIsOpen(latest) && value.kind === "pc_progress") {
      entries[latestIndex] = { ...latest, kind: "pc_progress", stage: value.stage,
        label: pcProgressRowLabels[value.stage] || value.label, sequence: value.sequence };
      env.setTimeline(entries.slice(-env.limit));
      env.refresh();
      return true;
    }
    const safeEntry = { type: "progress", kind: value.kind, sequence: value.sequence, label: value.label, at: Date.now() };
    if (value.kind === "pc_progress") safeEntry.stage = value.stage;
    if (Number.isSafeInteger(value.elapsed_ms)) safeEntry.ms = value.elapsed_ms;
    env.append(safeEntry);
    env.refresh();
    return true;
  }

  // PR1.1 (나): the B14 pc_progress lane reports through recordPcProgress, not
  // progress frames. Once any PC progress exists, a preparing PC row flips to
  // its executing wording in place.
  function notePcProgress(article, env) {
    if (!article) return false;
    const entries = env.timeline();
    const index = latestStageIndex(entries, "pc");
    if (index < 0) return false;
    const latest = entries[index];
    if (!stageIsOpen(latest) || latest.label !== "PC 작업을 준비하는 중이에요") return false;
    entries[index] = { ...latest, label: "PC 작업을 하는 중이에요" };
    env.setTimeline(entries.slice(-env.limit));
    env.refresh();
    return true;
  }

  function taskStages(entries, textFn) {
    // The two client-synthesized lead lines always come first; every other
    // entry keeps its arrival order, which the server's single sequence makes
    // the causal order of the turn.
    const leadRank = (entry) => entry.type === "event"
      && (entry.key === "request_sent" || entry.key === "request_accepted") ? 0 : 1;
    const ordered = entries
      .map((entry, index) => ({ entry, index }))
      .sort((a, b) => (leadRank(a.entry) - leadRank(b.entry)) || (a.index - b.index))
      .map(({ entry }) => entry);
    const startedAtByKind = new Map();
    return ordered.map((entry, index) => {
      const label = entry.type === "progress"
        ? textFn(entry.label, progressLabelEnglish[entry.label] || entry.label)
        : textFn(taskEventCatalog[entry.key].ko, taskEventCatalog[entry.key].en);
      let durationMs = null;
      if (entry.type === "progress") {
        if (entry.kind === "tool_started" || entry.kind === "retry_started") {
          if (Number.isSafeInteger(entry.at)) startedAtByKind.set(entry.kind, entry.at);
        } else if (entry.kind === "tool_completed" || entry.kind === "tool_failed"
            || entry.kind === "retry_completed") {
          const startKind = entry.kind === "retry_completed" ? "retry_started" : "tool_started";
          const startedAt = startedAtByKind.get(startKind);
          if (Number.isSafeInteger(entry.ms)) durationMs = entry.ms;
          else if (Number.isSafeInteger(entry.at) && Number.isSafeInteger(startedAt)) {
            durationMs = Math.max(0, entry.at - startedAt);
          }
        } else if (Number.isSafeInteger(entry.ms)) {
          durationMs = entry.ms;
        }
      }
      return Object.freeze({
        group: "agent",
        state: "ready",
        label,
        sequence: index + 1,
        durationMs,
      });
    });
  }

  // A turn that ended with a question to the member did not complete any work.
  function asksMember(article) {
    return article?.querySelector?.("[data-turn-status-chip]")?.dataset?.turnStatus === "needs_confirmation";
  }

  function completedHeading(waitedMs, article = null) {
    if (asksMember(article)) return Object.freeze({ ko: "답을 기다리고 있어요", en: "Waiting for your answer" });
    const seconds = Math.floor(Math.max(0, waitedMs) / 1000);
    const pad = (value) => String(value).padStart(2, "0");
    const clock = `${pad(Math.floor(seconds / 60))}:${pad(seconds % 60)}`;
    const value = seconds < 60 ? `${seconds}초` : clock;
    const english = seconds < 60 ? `${seconds}s` : clock;
    return Object.freeze({ ko: `작업 완료 · ${value}`, en: `Completed · ${english}` });
  }

  // A missing report is still meaningful on a work card. Only a real answer
  // can release the card, and only once the lifecycle confirms completion.
  const plainAnswers = new WeakSet();
  const ordinaryStages = new Set([
    "request_sent", "request_accepted", "question_checked", "reference_context", "planning",
    "tool_check", "answer_started", "run_started", "context_prepared", "plan_created",
  ]);

  function noteTurnResult(article, fields) {
    plainAnswers.delete(article);
    if (!fields || !(fields.done === true || fields.answer)) return;
    if (fields.turn_status && !["complete", "unknown"].includes(fields.turn_status)) return;
    if (fields.answer_incomplete || fields.error_code || fields.pc_pending || fields.run_id
        || fields.pc_session || fields.native_calendar
        || fields.decision_status === "pc_session" || fields.decision_status === "pc_session_confirm"
        || fields.scope_notice || fields.tool || fields.evidence?.length || fields.sources?.length
        || fields.orchestration || fields.answer_source === "pc_command_result") return;
    plainAnswers.add(article);
  }

  function settleCard(article, state, timeline, pcActive) {
    if (state !== "completed" || !plainAnswers.delete(article) || pcActive) return;
    if (article.dataset.answerIncomplete === "true" || article.dataset.taskEvidence === "true"
        || article.dataset.capabilityPreview === "synthetic" || article.dataset.taskHint === "tool") return;
    if (timeline(article).some(entry => !ordinaryStages.has(entry.key || entry.kind))) return;
    const card = article.querySelector('[data-orchestration-ui="kit"]');
    if (card && !card.querySelector('[data-capability-group="tool"], .capability-approval')) card.remove();
  }

  window.PadiemStageTimeline = Object.freeze({
    noteTurnResult,
    settleCard,
    taskEventCatalog,
    progressLabelCatalog,
    recordTaskEvent,
    recordProgressFrame,
    notePcProgress,
    clearTaskEvent,
    taskStages,
    completedHeading,
    asksMember,
  });
})();
