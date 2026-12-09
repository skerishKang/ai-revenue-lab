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
  });

  const progressLabelCatalog = Object.freeze({
    run_started: ["질문을 확인하는 중이에요"],
    context_prepared: ["질문을 확인하는 중이에요"],
    plan_created: ["답변 방향을 정리하는 중이에요"],
    tool_started: ["웹 검색을 하는 중이에요", "PC 작업을 하는 중이에요", "도구를 사용하는 중이에요"],
    tool_completed: ["웹 검색을 마쳤어요", "PC 작업을 마쳤어요", "도구 사용을 마쳤어요"],
    tool_failed: ["웹 검색을 하지 못했어요", "PC 작업을 하지 못했어요", "도구 작업을 하지 못했어요"],
    retry_started: ["다시 시도하는 중이에요"],
    retry_completed: ["다시 시도했어요"],
    answer_started: ["답변을 만드는 중이에요"],
    pc_progress: ["PC 요청을 받았어요", "PC가 작업을 시작했어요", "PC 작업을 하는 중이에요", "PC 결과를 확인했어요"],
    heartbeat: ["작업 중"],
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
    const safeEntry = { type: "progress", kind: value.kind, sequence: value.sequence, label: value.label, at: Date.now() };
    if (value.kind === "pc_progress") safeEntry.stage = value.stage;
    if (Number.isSafeInteger(value.elapsed_ms)) safeEntry.ms = value.elapsed_ms;
    env.append(safeEntry);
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
        ? entry.label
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

  function completedHeading(waitedMs) {
    const seconds = Math.floor(Math.max(0, waitedMs) / 1000);
    const pad = (value) => String(value).padStart(2, "0");
    const clock = `${pad(Math.floor(seconds / 60))}:${pad(seconds % 60)}`;
    const value = seconds < 60 ? `${seconds}초` : clock;
    const english = seconds < 60 ? `${seconds}s` : clock;
    return Object.freeze({ ko: `작업 완료 · ${value}`, en: `Completed · ${english}` });
  }

  window.PadiemStageTimeline = Object.freeze({
    taskEventCatalog,
    progressLabelCatalog,
    recordTaskEvent,
    recordProgressFrame,
    clearTaskEvent,
    taskStages,
    completedHeading,
  });
})();
