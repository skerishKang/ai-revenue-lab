(() => {
  "use strict";

  // #7216 R5 A3 (pc-run): PC execution polling, unfinished-run resume, and
  // durable PC result recovery moved verbatim from app.js. Closure references
  // read live through deps getters; browser globals stay untouched.
  window.PadiemChatPcRunModule = {
    create(deps) {
      // Transport completion does not imply a completed durable PC run.
      // R5 part 2 B2: these two declarations moved here from app.js (rule (a)).
      const resolvedPcRuns = new Set();
      const pcResultRecovery = window.PadiemChatPcRecovery?.create?.({
        fetchImpl: window.fetch.bind(window),
      }) || null;
      // The PC lane carries no live P01 stage, so its status chip follows the
      // run's own observed status. The wording is the existing stage vocabulary,
      // and any status shown here is settled by the run's terminal outcome.
      function showPcRuntimeStatus(article, kind) {
        const text = window.PadiemClawRunEventProjection?.label?.(
          kind, document.documentElement.lang
        );
        if (!text) return false;
        window.PadiemChatLifecycle?.applyRuntimeLabel?.(article, text, "status");
        return true;
      }

      // #9124: a run waiting for its PC shows where it stands in the line and offers to leave it.
      function showQueueLine(article, runId, queue) {
        const line = window.PadiemClawQueueLine;
        const lifecycle = window.PadiemChatLifecycle;
        if (!line?.valid?.(queue)) {
          lifecycle?.recordQueueLine?.(article, null);
          return;
        }
        lifecycle?.recordQueueLine?.(article, {
          label: line.label(queue),
          cancel: async () => {
            const stopped = await line.cancel(runId);
            deps.invalidateClawRunsRead?.();
            deps.setNote?.(deps.uiT(stopped ? "pc-stop-sent" : "pc-stop-failed"), "status");
          },
        });
      }

      // Every status re-read (returning to the tab, the session renewal) makes a new user
      // object, so one account is told from another by its email, never by the object.
      function runOwner() {
        const user = deps.authState.authenticated === true ? deps.authState.user : null;
        return user ? (typeof user.email === "string" && user.email ? user.email : user) : null;
      }

      // Each file of one save request is its own run. Every one of them is followed to its
      // end, and what already ended stays on the screen beside the later results.
      async function waitForPcRunGroup(article, handle, runs, outboundMessages, signal, product) {
        const conversationId = handle.conversation_id;
        const owner = runOwner();
        const lines = typeof handle.pc_settled_answer === "string" ? [handle.pc_settled_answer] : [];
        let failed = handle.pc_settled_failed === true;
        for (const run of runs) {
          let result = null;
          await waitForAcceptedPcRun(article, {
            run_id: run.run_id, conversation_id: conversationId, collect: (ended) => { result = ended; },
          }, outboundMessages, signal, product);
          if (signal.aborted || !article.isConnected || runOwner() !== owner
              || deps.conversationState.getConversationId?.(product) !== conversationId) return;
          const told = typeof result?.answer === "string" && result.answer_source === "pc_command_result";
          if (result?.status !== "completed" || !told) failed = true;
          const line = told ? result.answer : run.no_result;
          if (typeof line === "string" && line) lines.push(line);
          resolvedPcRuns.add(run.run_id);
          const paragraph = document.createElement("p");
          paragraph.textContent = lines.join("\n");
          const content = article.querySelector(".assistant-content");
          content.replaceChildren();
          content.appendChild(paragraph);
        }
        window.PadiemChatLifecycle?.setTaskHint?.(article, null);
        window.PadiemChatLifecycle?.releasePreparingRuntimeLabel?.(article);
        deps.showPcRuntimeStatus(article, failed ? "run_failed" : "run_completed");
        deps.conversationState.setProduct?.(product);
        deps.conversationState.commitAssistant(outboundMessages, lines.join("\n"));
        deps.conversationState.setProduct?.(deps.conversationProduct);
        PadiemChatLifecycle.set(article, failed
          ? deps.MESSAGE_LIFECYCLE.FAILED : deps.MESSAGE_LIFECYCLE.COMPLETED);
        if (deps.authState.authenticated) deps.loadRecentConversations();
      }

      async function waitForAcceptedPcRun(article, handle, outboundMessages, signal, product) {
        const { run_id: runId, conversation_id: conversationId } = handle;
        const owner = runOwner();
        if (!runId || !conversationId) return;
        const runs = Array.isArray(handle.pc_pending_runs)
          ? handle.pc_pending_runs.filter((run) => typeof run?.run_id === "string" && run.run_id) : [];
        if (runs.length) {
          return waitForPcRunGroup(article, handle, runs, outboundMessages, signal, product);
        }
        // #7543: the chat_pcq row is promoted by a later signed Engine callback.
        // A poll that lands on another worker before that callback commits can
        // answer 404. Treat a short run of 404s as not-yet-promoted and keep
        // waiting; any other failure still ends this wait as before.
        const MAX_NOT_FOUND_ROUNDS = 5;
        let notFoundRounds = 0;
        let pollDelayMs = 2000; // tier-limit-keep: 2 limit repeated HTTP reads
        // Chat/Claw separation: the pending run belongs to the product that submitted it, so
        // the guard compares that product's own conversation id.
        for (;;) {
          if (signal.aborted || !article.isConnected || deps.authState.authenticated !== true
              || runOwner() !== owner
              || deps.conversationState.getConversationId?.(product) !== conversationId) return;
          await new Promise((resolve) => {
            if (signal.aborted) { resolve(); return; }
            let timer = null;
            let settled = false;
            const finish = () => {
              if (settled) return;
              settled = true;
              signal.removeEventListener?.("abort", onAbort);
              resolve();
            };
            const onAbort = () => { if (timer !== null) window.clearTimeout(timer); finish(); };
            timer = window.setTimeout(finish, pollDelayMs);
            if (!settled) signal.addEventListener?.("abort", onAbort, { once: true });
          });
          pollDelayMs = Math.min(10000, Math.ceil(pollDelayMs * 1.5)); // tier-limit-keep: 2 bounded backoff
          if (signal.aborted || !article.isConnected || runOwner() !== owner
              || deps.conversationState.getConversationId?.(product) !== conversationId) return;
          // The run keeps going on the PC while one read is lost, so a dropped connection
          // or a server that answers 5xx is asked again after the same growing pause.
          let response;
          try {
            response = await fetch(
              "/api/claw/runs/" + encodeURIComponent(runId) + "/pending-result",
              { headers: { Accept: "application/json", "Accept-Language": globalThis.__padiemLocale?.getCurrent?.() === "en" ? "en" : "ko" }, cache: "no-store", signal }
            );
          } catch (error) {
            if (signal.aborted || error?.name === "AbortError") throw error;
            continue;
          }
          if (!response.ok) {
            if (response.status >= 500) continue;
            if (response.status === 404 && notFoundRounds < MAX_NOT_FOUND_ROUNDS) {
              notFoundRounds += 1;
              continue;
            }
            return;
          }
          notFoundRounds = 0;
          const data = await response.json();
          const result = data?.result;
          if (!result || result.run_id !== runId || result.conversation_id !== conversationId) return;
          if (runOwner() !== owner || deps.conversationState.getConversationId?.(product) !== conversationId
              || !article.isConnected || signal.aborted) return;
          showQueueLine(article, runId, result.status === "pending" || result.status === "running"
            ? result.queue : null);
          if (result.status === "pending" || result.status === "running") {
            // A server-observed "running" is a real fact: the Engine reached a PC
            // step for this run. "pending" adds nothing over the preparing chip.
            if (result.status === "running") {
              // A running turn shows its status on the card, which owns that
              // surface, so the observed step is carried as the card's own hint.
              window.PadiemChatLifecycle?.setTaskHint?.(article, "tool");
              deps.showPcRuntimeStatus(article, "tool_started");
            }
            continue;
          }
          if (typeof handle.collect === "function") {
            handle.collect(result);
            return;
          }
          if (result.status !== "completed" || typeof result.answer !== "string") {
            window.PadiemChatLifecycle?.setTaskHint?.(article, null);
            if (result.status === "cancelled") {
              // The owner took the run out of the line (or stopped it): that is their own
              // stop, not a failure.
              deps.showPcRuntimeStatus(article, "run_cancelled");
              PadiemChatLifecycle.set(article, deps.MESSAGE_LIFECYCLE.CANCELLED);
              return;
            }
            if (result.reason === "pc_read_failed") {
              deps.showPcRuntimeStatus(article, "pc_read_failed");
            } else {
              deps.showPcRuntimeStatus(article, "run_failed");
            }
            PadiemChatLifecycle.set(article, deps.MESSAGE_LIFECYCLE.FAILED);
            // A failed PC turn may still carry its verified receipt body (for
            // example not_executed). That verified text is shown below; only
            // its absence ends here with the failure card.
            if (!(typeof result.answer === "string"
                  && result.answer_source === "pc_command_result")) return;
          }
          // #5015: only a verified PC command result may replace this article as
          // the run's completed PC result. A model reply is not a PC execution:
          // the model's own answer stays in place, and it is never presented as a
          // completed PC run.
          if (result.answer_source !== "pc_command_result") {
            if (result.answer_source === "model_reply") {
              // A model reply is not a completed PC execution, so a tool-running
              // status observed while waiting is released rather than confirmed.
              window.PadiemChatLifecycle?.setTaskHint?.(article, null);
              window.PadiemChatLifecycle?.applyRuntimeLabel?.(article, "", "status");
              PadiemChatLifecycle.set(article, deps.MESSAGE_LIFECYCLE.COMPLETED);
            }
            return;
          }
          if (resolvedPcRuns.has(runId)) return;
          resolvedPcRuns.add(runId);
          const content = article.querySelector(".assistant-content");
          content.replaceChildren();
          window.PadiemChatPcScopeNotice?.render?.(content, result.scope_notice);
          const paragraph = document.createElement("p");
          paragraph.textContent = result.answer;
          content.appendChild(paragraph);
          // The durable run answered: the preparing chip is released, and a
          // tool-running status shown while waiting settles on this run's real
          // completion instead of being left stale.
          window.PadiemChatLifecycle?.setTaskHint?.(article, null);
          window.PadiemChatLifecycle?.releasePreparingRuntimeLabel?.(article);
          if (result.status === "completed") {
            deps.showPcRuntimeStatus(article, "run_completed");
            deps.conversationState.setProduct?.(product);
            deps.conversationState.commitAssistant(outboundMessages, result.answer);
            deps.conversationState.setProduct?.(deps.conversationProduct);
            PadiemChatLifecycle.set(article, deps.MESSAGE_LIFECYCLE.COMPLETED);
          } else {
            PadiemChatLifecycle.set(article, deps.MESSAGE_LIFECYCLE.FAILED);
          }
          if (product === "claw") void window.PadiemAccountSkills?.offerCompleted?.(article, runId);
          if (deps.authState.authenticated) deps.loadRecentConversations();
          return;
        }
      }

      // An approved PC run can still be working when the approval request answers. That answer
      // is not the end: keep the turn open and show the stored result when it arrives.
      function followApproved(article, requestPayload, data) {
        if (data?.pc_pending !== true || typeof data.run_id !== "string"
            || typeof data.conversation_id !== "string") return false;
        if (!article.isConnected) return true; // The member opened another conversation meanwhile.
        const product = requestPayload?.product === "claw" ? "claw" : "chat";
        deps.conversationState.setConversationId(data.conversation_id, product);
        window.PadiemChatLifecycle?.applyRuntimeLabel?.(article, deps.uiT("pc-processing-note"), "status");
        PadiemChatLifecycle.set(article, deps.MESSAGE_LIFECYCLE.STREAMING);
        void waitForAcceptedPcRun(
          article, data, requestPayload?.messages || [], new AbortController().signal, product,
        ).catch(() => {
          if (article.isConnected) PadiemChatLifecycle.set(article, deps.MESSAGE_LIFECYCLE.FAILED);
        });
        return true;
      }
      // The approval card belongs to message-lifecycle.js, which has no reader of its own.
      window.PadiemChatPcRunModule.followApproved = followApproved;

      // #5895: a PC turn keeps running on the server after this tab goes away, and
      // the owner's run history already names unfinished runs (#3139 reconciles a
      // finished result back into the conversation that started it). Reopening that
      // conversation continues the same "still working" display, with the elapsed
      // time the server's own run row carries, and the stored answer lands in the
      // thread through the existing restore path. Nothing is submitted from here,
      // and no attempt count or deadline is chosen here.
      function pcWaitElapsed(createdAt) {
        const started = Date.parse(createdAt);
        if (!Number.isFinite(started)) return null;
        const clock = window.PadiemChatLifecycle?.elapsedClockText;
        if (typeof clock !== "function") return null;
        return clock(Math.max(0, Date.now() - started));
      }

      async function findUnfinishedPcRun(conversationId) {
        let runs = [];
        try {
          // Only this conversation's unfinished runs are asked for, so the answer
          // stays one small page however long the owner's run history is. The
          // page size is still the server's: no limit is sent.
          const narrowed = "?conversation_id=" + encodeURIComponent(conversationId) + "&unfinished=1";
          const response = await fetch("/api/claw/runs" + narrowed, {
            headers: { "Accept": "application/json" }, cache: "no-store",
          });
          const data = await response.json().catch(() => null);
          if (response.ok && data?.ok === true && Array.isArray(data.runs)) runs = data.runs;
        } catch (_) {
          // A failed read adds no knowledge: the run is never replayed from here.
          return null;
        }
        return runs.find((run) => run
          && window.PadiemChatPcRecovery?.validRunId?.(run.run_id) === true
          && (run.status === "pending" || run.status === "running")
          && run.session?.conversation_id === conversationId) || null;
      }

      // The runs this tab is already reading for a reopened conversation.
      const resumedPcRuns = new Set();

      async function resumeUnfinishedPcRun(conversationId) {
        if (!conversationId || !pcResultRecovery) return;
        const unfinished = await deps.findUnfinishedPcRun(conversationId);
        if (!unfinished || resolvedPcRuns.has(unfinished.run_id)) return;
        // The member may be reading or writing in another conversation by now. This
        // wait then keeps quiet: no note, and never a jump back to its conversation.
        const stillOpen = () => {
          const current = window.PadiemChatConversationState?.getConversationId?.();
          return current === undefined || current === conversationId;
        };
        const showWait = () => {
          if (!stillOpen()) return;
          const elapsed = deps.pcWaitElapsed(unfinished.created_at);
          deps.setNote(elapsed
            ? deps.uiT("pc-elapsed-note", { elapsed })
            : deps.uiT("pc-processing-note"), "status");
        };
        showWait();
        // Reopening the conversation joins the wait that is already running.
        if (resumedPcRuns.has(unfinished.run_id)) return;
        resumedPcRuns.add(unfinished.run_id);
        let result;
        try {
          result = await pcResultRecovery.waitForResult({
            runId: unfinished.run_id, conversationId, onPending: showWait,
          });
        } catch (_) {
          // The read was cancelled or the tab moved on; the run keeps running.
          return;
        } finally {
          resumedPcRuns.delete(unfinished.run_id);
        }
        if (result.kind === "pending") return;
        // This tab will not read that run again. A run that ended, answered or not,
        // left its own words in the conversation, so the conversation is read again.
        // Any other verdict only stops this screen from claiming that work is still
        // happening: the client is not the one that decides what a PC run said.
        resolvedPcRuns.add(unfinished.run_id);
        // The answer is stored: opening that conversation later shows it.
        if (!stillOpen()) return;
        deps.setNote(deps.idleNote());
        if ((result.kind === "completed" || result.kind === "failed") && result.conversationId === conversationId) {
          // A conversation is never redrawn under an answer that is still being made.
          if (deps.inFlight) { if (result.kind === "completed") showUnderItsQuestion(result); }
          else await deps.openSavedConversation(conversationId);
        }
      }

      // A reopened conversation shows the question whose PC work was still running with no
      // answer under it. The stored result goes right there. With no such question, or
      // more than one, nothing is guessed: opening the conversation again shows it.
      function showUnderItsQuestion(result) {
        const waiting = [...deps.messageList.querySelectorAll(".user-message")].filter(
          (question) => !question.nextElementSibling?.classList.contains("assistant-message"));
        if (waiting.length !== 1) return;
        deps.renderStoredAssistant(result.answer, null);
        const article = deps.messageList.lastElementChild;
        waiting[0].after(article);
        window.PadiemChatPcScopeNotice?.render?.(article.querySelector(".assistant-content"), result.scopeNotice);
      }

      function renderStoredPcAnswer(article, result, outboundMessages, contextSnapshot) {
        const content = article.querySelector(".assistant-content");
        if (!content) return false;
        const product = contextSnapshot.product || deps.conversationProduct;
        content.replaceChildren();
        // The recovery GET carries the same pinned notice as the live POST.
        window.PadiemChatPcScopeNotice?.render?.(content, result.scopeNotice);
        const paragraph = document.createElement("p");
        paragraph.textContent = result.answer;
        content.appendChild(paragraph);
        window.PadiemChatLifecycle?.releasePreparingRuntimeLabel?.(article);
        // The preparing release deliberately keeps a chip that already carries a
        // real status, and the PC wait paints one for the step it observed. A
        // recovered answer is that run's outcome, so the running wording is
        // released here too; it must not stay on a turn that has already answered.
        window.PadiemChatLifecycle?.applyRuntimeLabel?.(article, "", "status");
        deps.conversationState.setProduct?.(product);
        if (result.conversationId) {
          window.PadiemConversationOptions?.saveForNewConversation(result.conversationId, contextSnapshot);
          deps.conversationState.setConversationId(result.conversationId, product);
        }
        deps.conversationState.commitAssistant(outboundMessages, result.answer);
        deps.conversationState.setProduct?.(deps.conversationProduct);
        PadiemChatLifecycle.set(article, deps.MESSAGE_LIFECYCLE.COMPLETED);
        if (deps.authState.authenticated) deps.loadRecentConversations();
        article.scrollIntoView?.({ block: "nearest", behavior: "smooth" });
        return true;
      }

      // A long PC turn can outlive the browser connection. The server may already
      // have persisted the canonical answer, so recover it with the owner-scoped
      // run GET. This path never submits the PC turn again.
      async function recoverStoredPcResult(article, contextSnapshot, outboundMessages, skill, signal) {
        const runId = contextSnapshot?.pcRunId;
        if (!runId || !pcResultRecovery || resolvedPcRuns.has(runId)) return false;
        let first;
        try {
          first = await pcResultRecovery.recoverOnce({
            runId,
            conversationId: contextSnapshot.conversationId,
            signal,
          });
        } catch (error) {
          if (error && error.name === "AbortError") throw error;
          return false;
        }
        if (first.kind === "duplicate") return true;
        if (first.kind === "completed") {
          resolvedPcRuns.add(runId);
          return deps.renderStoredPcAnswer(article, first, outboundMessages, contextSnapshot);
        }
        if (first.kind !== "pending") {
          // A 404 means the server has no such result. Forget this run here and
          // now, so a retry over the same handle skips the check and renders its
          // own failure instead of reading a gone run again.
          if (first.gone === true) resolvedPcRuns.add(runId);
          return false;
        }
        if (first.conversationId) {
          window.PadiemConversationOptions?.saveForNewConversation(first.conversationId, contextSnapshot);
          deps.conversationState.setConversationId(first.conversationId, contextSnapshot.product);
        }
        PadiemChatLifecycle.set(article, deps.MESSAGE_LIFECYCLE.STREAMING);
        void pcResultRecovery.waitForResult({
          runId,
          conversationId: first.conversationId,
          signal,
        }).then((result) => {
          if (result.kind === "completed") {
            if (!resolvedPcRuns.has(runId)) {
              resolvedPcRuns.add(runId);
              deps.renderStoredPcAnswer(article, result, outboundMessages, contextSnapshot);
            }
            return;
          }
          if (result.kind === "pending") {
            // #5895: an unfinished run is not a failed run. Say what is actually
            // true — still processing, and the stored answer lands in this
            // conversation — instead of a failure the owner cannot act on.
            PadiemChatLifecycle.set(article, deps.MESSAGE_LIFECYCLE.STREAMING);
            window.PadiemChatLifecycle?.applyRuntimeLabel?.(article, deps.uiT("pc-processing-note"), "status");
            return;
          }
          if (result.gone === true) resolvedPcRuns.add(runId);
          if (article.isConnected && !signal.aborted) {
            deps.renderStreamError(article, deps.uiT("stream-incomplete"), outboundMessages, skill, contextSnapshot, false, deps.MESSAGE_LIFECYCLE.FAILED, null, "", true);
          }
        }).catch((error) => {
          if (error && error.name === "AbortError") return;
          if (article.isConnected && !signal.aborted) {
            PadiemChatLifecycle.set(article, deps.MESSAGE_LIFECYCLE.FAILED);
          }
        });
        return true;
      }

      return {
        showPcRuntimeStatus,
        waitForAcceptedPcRun,
        pcWaitElapsed,
        findUnfinishedPcRun,
        resumeUnfinishedPcRun,
        renderStoredPcAnswer,
        recoverStoredPcResult,
      };
    },
  };
})();
