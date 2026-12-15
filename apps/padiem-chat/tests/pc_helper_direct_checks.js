// Exercise the shipped install surfaces with a controlled pairing list and clock.
const waiting = "도우미 직접 접속 기다리는 중";
const confirmed = "도우미 직접 접속 확인됨";
const failed = "도우미 직접 접속 실패";
const link = { link_id: "existing", state: "active", online: true };
const fresh = { ...link, link_id: "other", last_seen_at: new Date().toISOString() };
const claimed = { code_id: "current", state: "claimed", install_token_state: "active" };
const other = { ...claimed, code_id: "current-old", helper_direct: "confirmed" };
const lateReceipt = { ...claimed, install_token_state: "expired", helper_direct: "confirmed" };

const scriptSource = "\uFEFF" + "# PC 도우미 설치 스크립트\r\n".repeat(2048);
const ticketScript = { ...download("current"), text: scriptSource };
const oversizedScript = { ...ticketScript, text: scriptSource.repeat(4) };

function savedScript({ downloads, blobs }) {
  const file = downloads[0];
  const content = blobs[file?.url]?.parts[0];
  return file?.name.endsWith(".ps1") && content instanceof ArrayBuffer
    && Buffer.from(content).equals(Buffer.from(scriptSource));
}

function visible(node) {
  return node.hidden ? "" : [node.text, ...node.children.map(visible)].join(" ");
}

function download(id, ticket = "1") {
  return {
    status: 200, text: "fixture",
    headers: {
      "x-pc-pairing-code-id": id,
      "x-pc-pairing-expires-at": new Date(Date.now() + 600000).toISOString(),
      "x-padiem-helper-ticket": ticket,
    },
  };
}

async function cardFixture(makeDom, options = {}) {
  const timers = new Map();
  let now = Date.now();
  const clock = {
    Date: class extends Date { static now() { return now; } },
    setInterval(callback, ms) {
      timers.set(callback, ms);
      return callback;
    },
    clearInterval(callback) { timers.delete(callback); },
  };
  const list = { ok: true, links: [link], codes: [other] };
  const routes = {
    "GET *": () => ({ status: 200, body: list }),
    "POST /api/pc/pairings/install-exe": download("current"),
    "POST /api/pc/pairings/install-file": download("current"),
    ...options.routes,
  };
  const listeners = {};
  const dom = makeDom(routes, {
    clock, lang: options.lang,
    window: { addEventListener(type, listener) { listeners[type] = listener; } },
  });
  await new Promise(setImmediate);
  return {
    ...dom, list, routes, timers, listeners, actions: dom.sandbox.window.padiemPcPairing,
    text: () => visible(dom.card),
    tick(ms = 1, elapsed = ms) {
      now += elapsed;
      const callback = [...timers.keys()].find((cb) => timers.get(cb) === ms);
      return callback?.();
    },
  };
}

exports.card = async (makeDom, check) => {
  const card = await cardFixture(makeDom);
  await card.actions.connect();
  const initial = card.text();
  card.list.links.push(fresh);
  await card.tick();
  check("a missing install row and a new online link cannot confirm this download",
    initial.includes(waiting) && card.text().includes(waiting)
    && !card.text().includes("연결됨 ✓") && !card.text().includes(confirmed), card.text());
  card.list.codes.push({ ...claimed, device_key_issued_at: fresh.last_seen_at });
  await card.tick();
  check("a claim and key issuance without a direct receipt still wait",
    card.text().includes(waiting) && !card.text().includes(confirmed), card.text());
  card.list.codes = [other, { ...claimed, helper_direct: "waiting" }];
  await card.tick();
  check("a different code's confirmation never ends an explicit wait",
    card.text().includes(waiting) && card.timers.size === 2, card.text());
  card.list.codes = [{ ...claimed, helper_direct: "confirmed" }];
  await card.tick();
  check("the exact claimed code confirms without another link and stops both timers",
    card.text().includes(confirmed) && !card.text().includes(waiting)
    && !card.text().includes("설치 취소") && !card.timers.size, card.text());

  const legacy = await cardFixture(makeDom, { routes: {
    "POST /api/pc/pairings/install-exe": download("current", null),
  } });
  await legacy.actions.connect();
  const before = legacy.text();
  legacy.list.links.push(fresh);
  await legacy.tick();
  check("an unmarked download retains the original wait and fresh-link success",
    before.includes("몇 초마다 자동으로 확인합니다") && !before.includes("도우미 직접 접속")
    && legacy.text().includes("연결됨 ✓") && !legacy.text().includes("도우미 직접 접속"), legacy.text());

  const largeScript = await cardFixture(makeDom, { routes: {
    "POST /api/pc/pairings/install-file": ticketScript,
  } });
  await largeScript.actions.connectScript();
  check("the card saves a large ticketed script byte for byte including its UTF-8 BOM",
    savedScript(largeScript) && largeScript.text().includes(waiting), largeScript.text());

  const rejected = await cardFixture(makeDom, { routes: {
    "POST /api/pc/pairings/install-file": oversizedScript,
  } });
  await rejected.actions.connectScript();
  check("a ticketed script beyond the program byte budget is not handed out by the card",
    !rejected.downloads.length && !rejected.timers.size, rejected.text());
  rejected.routes["POST /api/pc/pairings/install-file"] = { ...download("current", null), text: scriptSource };
  await rejected.actions.connectScript();
  check("the unmarked script keeps the original text limit",
    !rejected.downloads.length && !rejected.timers.size, rejected.text());

  const script = await cardFixture(makeDom, { lang: "en" });
  await script.actions.connectScript();
  const englishWait = script.text();
  script.list.codes = [{ ...claimed, helper_direct: "failed" }];
  script.list.links.push(fresh);
  await script.tick();
  check("script failure takes precedence over a fresh link and offers a new download",
    englishWait.includes("Waiting for a direct helper connection")
    && script.text().includes("Direct helper connection failed") && !script.text().includes("expired")
    && script.text().includes("Download again") && !script.timers.size, script.text());
  script.document.documentElement.lang = "ko";
  script.observers[0]();
  check("a failed connection remains failed on a language change",
    script.text().includes(failed) && !script.text().includes(waiting), script.text());
  script.routes["POST /api/pc/pairings/install-file"] = download("retry");
  script.list.codes = [{ ...claimed, code_id: "retry", helper_direct: "confirmed" }];
  script.card.querySelector(".pc-pairing-redownload").click();
  await new Promise(setImmediate);
  check("a claimed script cannot be reissued and instead retries with a fresh script",
    script.text().includes(confirmed) && script.downloads.length === 2
    && script.downloads.every((file) => file.name.endsWith(".ps1"))
    && !script.calls.some(({ url }) => url.endsWith("/token/reissue")), script.text());
  script.document.documentElement.lang = "en";
  script.observers[0]();
  check("confirmed status follows the current language",
    script.text().includes("Direct helper connection confirmed"), script.text());

  const expired = await cardFixture(makeDom);
  await expired.actions.connect();
  expired.list.codes = [{ ...claimed, state: "expired", helper_direct: "failed" }];
  await expired.tick();
  check("server expiry ends the wait and retains the recovery action",
    expired.text().includes(failed) && expired.text().includes("설치 파일 시간이 지났어요")
    && expired.text().includes("다시 받기") && !expired.timers.size, expired.text());

  const capped = await cardFixture(makeDom);
  await capped.actions.connect();
  const reads = capped.calls.length + 45;
  for (let i = 0; i < 45; i += 1) await capped.tick();
  await capped.tick();
  const cappedWait = capped.text();
  await capped.tick(1000, 601000);
  await capped.tick();
  await capped.tick(1000);
  check("a missing row after the polling cap waits until the deadline without extra reads",
    cappedWait.includes(waiting) && capped.calls.length === reads && !capped.timers.size
    && capped.text().includes(failed) && capped.text().includes("다시 받기"), capped.text());

  const last = await cardFixture(makeDom);
  await last.actions.connect();
  const beforePolls = last.calls.length;
  for (let i = 0; i < 45; i += 1) await last.tick(1, 4000);
  last.list.links.push(fresh);
  await last.tick(1000, 300000);
  const stillWaiting = last.text().includes(waiting);
  last.list.codes = [lateReceipt];
  await last.tick(1000, 121000);
  check("the card reserves its final read for a late claimed receipt after token expiry",
    stillWaiting && last.calls.length - beforePolls === 45 && last.text().includes(confirmed)
    && !last.text().includes(failed) && !last.timers.size, last.text());

  const denied = await cardFixture(makeDom);
  await denied.actions.connect();
  denied.list.codes = [{ ...lateReceipt, install_token_state: "revoked" }];
  await denied.tick();
  check("even a claimed receipt cannot override revocation",
    denied.text().includes(failed) && !denied.text().includes(confirmed) && !denied.timers.size, denied.text());

  const noId = await cardFixture(makeDom, { routes: {
    "POST /api/pc/pairings/install-exe": download(null),
  } });
  await noId.actions.connect();
  check("a marked download without an id cannot fall back to link detection",
    noId.text().includes(failed) && !noId.timers.size && !noId.text().includes(confirmed), noId.text());

  const reissue = {
    status: 201, body: { pairing: {
      code_id: "next", code: "fixture", install_url: "https://example.invalid/?padiem_install_token=test",
    } },
  };
  for (const kind of ["exe", "file"]) {
    const route = `POST /api/pc/pairings/install-${kind}`;
    const replacing = await cardFixture(makeDom, { routes: {
      [route]: download("current", null),
      "POST /api/pc/pairings/current/token/reissue": reissue,
    } });
    if (kind === "exe") await replacing.actions.connect();
    else await replacing.actions.connectScript();
    replacing.routes[route] = download("next");
    replacing.list.codes = [{ ...claimed, helper_direct: "confirmed" }];
    await replacing.actions.reprepareInstall();
    const reissued = replacing.text();
    replacing.list.codes.push({ ...claimed, code_id: "next", helper_direct: "confirmed" });
    await replacing.tick();
    check(`${kind} reprepare follows the new header and confirms on the same link`,
      reissued.includes(waiting) && !reissued.includes(confirmed) && replacing.text().includes(confirmed)
      && replacing.downloads.length === 2 && !replacing.timers.size, replacing.text());
  }

  for (const [action, path] of [
    ["connect", "install-exe"],
    ["connectScript", "install-file"],
    ["cancelInstall", "current/token/revoke"],
    ["reprepareInstall", "current/token/reissue"],
  ]) {
    const prior = await cardFixture(makeDom);
    await prior.actions.connect();
    const beforeAction = prior.calls.length;
    prior.routes[`POST /api/pc/pairings/${path}`] = { status: 503, body: {} };
    await prior.actions[action]();
    prior.list.links.push(fresh);
    await prior.tick();
    const remains = prior.text();
    prior.list.codes = [{ ...claimed, helper_direct: "confirmed" }];
    await prior.tick();
    check(`failed ${action} keeps watching the previous download until its receipt arrives`,
      prior.calls.slice(beforeAction).some((call) => call.url.endsWith(path) && call.method === "POST")
      && remains.includes(waiting) && !remains.includes(confirmed) && prior.downloads.length === 1
      && prior.text().includes(confirmed) && !prior.timers.size, prior.text());
  }

  const concurrent = await cardFixture(makeDom);
  await concurrent.actions.connect();
  let refuseCancel;
  concurrent.routes["POST /api/pc/pairings/current/token/revoke"] = () =>
    new Promise((resolve) => { refuseCancel = resolve; });
  const cancellation = concurrent.actions.cancelInstall();
  concurrent.list.codes = [{ ...claimed, helper_direct: "confirmed" }];
  await concurrent.tick();
  refuseCancel({ status: 503, body: {} });
  await cancellation;
  check("a late cancellation refusal cannot erase a concurrent receipt",
    concurrent.text().includes(confirmed) && !concurrent.timers.size, concurrent.text());

  const stale = await cardFixture(makeDom);
  await stale.actions.connect();
  let release;
  const held = new Promise((resolve) => { release = resolve; });
  stale.routes["GET *"] = () => held;
  const oldPoll = stale.tick();
  const readsBefore = stale.calls.length;
  const overlapping = stale.tick();
  const singleFlight = stale.calls.length === readsBefore;
  stale.routes["GET *"] = { status: 200, body: stale.list };
  stale.routes["POST /api/pc/pairings/current/token/reissue"] = reissue;
  stale.routes["POST /api/pc/pairings/install-exe"] = download("next");
  await stale.actions.reprepareInstall();
  release({ status: 200, body: { links: [{ ...fresh, label: "stale" }], codes: [
    { ...claimed, helper_direct: "confirmed" },
  ] } });
  await Promise.all([overlapping, oldPoll]);
  check("one poll at a time; a superseded response cannot redraw a replacement",
    singleFlight && !stale.text().includes("stale") && stale.text().includes(waiting)
    && !stale.text().includes(confirmed), stale.text());

  const overlappingDeadline = await cardFixture(makeDom);
  await overlappingDeadline.actions.connect();
  overlappingDeadline.routes["GET *"] = () => new Promise((resolve) => { release = resolve; });
  const finalPoll = overlappingDeadline.tick(1000, 601000);
  let answerRefresh;
  overlappingDeadline.routes["GET *"] = () => new Promise((resolve) => { answerRefresh = resolve; });
  const refresh = overlappingDeadline.actions.shareApproved();
  release({ status: 200, body: overlappingDeadline.list });
  await finalPoll;
  const refreshing = overlappingDeadline.text();
  answerRefresh({ status: 200, body: { ...overlappingDeadline.list, codes: [lateReceipt] } });
  await refresh;
  check("a superseded deadline poll waits for the card's newer pairing answer",
    refreshing.includes(waiting) && overlappingDeadline.text().includes(confirmed)
    && !overlappingDeadline.timers.size, overlappingDeadline.text());

  const cancelling = await cardFixture(makeDom);
  await cancelling.actions.connect();
  cancelling.routes["GET *"] = () => new Promise((resolve) => { release = resolve; });
  const pending = cancelling.tick();
  cancelling.routes["POST /api/pc/pairings/current/token/revoke"] = { status: 200, body: { ok: true } };
  cancelling.routes["GET *"] = { status: 200, body: cancelling.list };
  await cancelling.actions.cancelInstall();
  release({ status: 503, body: {} });
  await pending;
  check("a late polling error cannot replace a successful cancellation",
    cancelling.text().includes("이 설치를 취소했습니다") && !cancelling.text().includes(waiting)
    && !cancelling.text().includes(confirmed) && !cancelling.timers.size, cancelling.text());

  const racing = await cardFixture(makeDom);
  racing.routes["POST /api/pc/pairings/install-exe"] = () => new Promise((resolve) => { release = resolve; });
  const slow = racing.actions.connect();
  racing.routes["POST /api/pc/pairings/install-file"] = download("next", null);
  await racing.actions.connectScript();
  release(download("current"));
  await slow;
  check("a late program response cannot replace a later unmarked script download",
    racing.downloads.length === 1 && !racing.text().includes(waiting)
    && racing.text().includes("몇 초마다 자동으로 확인합니다"), racing.text());
  racing.list.links.push(fresh);
  await racing.tick();

  const delayed = await cardFixture(makeDom);
  delayed.routes["GET *"] = () => new Promise((resolve) => { release = resolve; });
  const connecting = delayed.actions.connect();
  await new Promise(setImmediate);
  const during = delayed.text();
  delayed.routes["GET *"] = { status: 200, body: delayed.list };
  delayed.routes["POST /api/pc/pairings/current/token/revoke"] = { status: 200, body: { ok: true } };
  await delayed.actions.cancelInstall();
  release({ status: 200, body: { links: [link], codes: [{ ...claimed, helper_direct: "confirmed" }] } });
  await connecting;
  check("the download waits immediately and cancellation invalidates its first list read",
    during.includes(waiting) && delayed.text().includes("이 설치를 취소했습니다")
    && !delayed.text().includes(confirmed) && !delayed.timers.size, delayed.text());

  const owner = await cardFixture(makeDom);
  await owner.actions.connect();
  owner.sandbox.window.PadiemAuthGate = { authenticated: () => false };
  owner.listeners["padiem:auth-state"]();
  check("sign-out removes the card's pending install and both timers",
    owner.text().includes("로그인한 뒤") && !owner.text().includes("설치 취소")
    && !owner.text().includes(waiting) && !owner.timers.size, owner.text());

  const revoked = await cardFixture(makeDom);
  await revoked.actions.connectScript();
  revoked.list.links.push(fresh);
  revoked.list.codes = [{ ...claimed, state: "cancelled", install_token_state: "revoked", helper_direct: "failed" }];
  await revoked.tick();
  check("a server cancellation is a failure, not confirmation or timeout",
    revoked.text().includes(failed) && !revoked.text().includes("시간이 지났어요")
    && !revoked.text().includes(confirmed) && !revoked.timers.size, revoked.text());

  const disabled = await cardFixture(makeDom, { routes: {
    "POST /api/pc/pairings/install-file": download("current", "0"),
  } });
  disabled.list.codes = [{ ...claimed, helper_direct: "confirmed" }];
  await disabled.actions.connectScript();
  check("a non-opt-in header ignores a direct field even on the matching code",
    disabled.text().includes("몇 초마다 자동으로 확인합니다")
    && !disabled.text().includes("도우미 직접 접속"), disabled.text());
  disabled.list.links.push(fresh);
  await disabled.tick();

  const switched = await cardFixture(makeDom);
  await switched.actions.connect();
  switched.list.codes = [{ code_id: "current", state: "pending", helper_direct: "failed" }];
  await switched.tick();
  switched.routes["POST /api/pc/pairings/current/token/reissue"] = reissue;
  switched.routes["POST /api/pc/pairings/install-exe"] = download("next", null);
  await switched.actions.reprepareInstall();
  const unmarked = switched.card.textContent;
  switched.list.links.push(fresh);
  await switched.tick();
  check("an unmarked replacement clears the failed ticket and restores legacy behavior",
    !unmarked.includes("도우미 직접 접속") && switched.text().includes("연결됨 ✓"), switched.text());

  const refused = await cardFixture(makeDom);
  await refused.actions.connect();
  refused.list.ok = false;
  refused.list.codes = [{ ...claimed, helper_direct: "confirmed" }];
  await refused.tick();
  const unanswered = refused.text();
  refused.list.ok = true;
  await refused.tick();
  check("a negative pairing answer cannot supply a valid receipt",
    unanswered.includes(waiting) && !unanswered.includes(confirmed)
    && refused.text().includes(confirmed), unanswered);
};

async function modalFixture(makeDom, script = false, scriptResponse = ticketScript) {
  const list = { ok: true, links: [link], codes: [other] };
  const routes = {
    "GET *": () => ({ status: 200, body: list }),
    "POST /api/pc/pairings/install-exe": script
      ? { status: 503, body: { error: { code: "pc_pairing_connect_exe_unavailable" } } }
      : download("current"),
    "POST /api/pc/pairings/install-file": scriptResponse,
  };
  const dom = makeDom(routes, { fakeClock: true, pollMs: 4000 });
  await new Promise(setImmediate);
  const flow = dom.window.PadiemPcConnectFlow;
  flow.openModal();
  const modal = dom.body.querySelector(".pc-connect-backdrop");
  modal.querySelector(".pc-connect-install").click();
  await new Promise(setImmediate);
  return { ...dom, flow, modal, list, routes, text: () => visible(modal) };
}

exports.modal = async (makeDom, check) => {
  const modal = await modalFixture(makeDom);
  const initial = modal.text();
  modal.list.links.push(fresh);
  modal.list.codes.push({ ...claimed, helper_direct: "waiting" });
  await modal.advance(4000);
  check("the modal waits through a new legacy link and another ticket's receipt",
    initial.includes(waiting) && modal.text().includes(waiting) && !modal.text().includes(confirmed)
    && !modal.events.some((event) => event.type === "padiem:pc-connected"), modal.text());
  modal.list.codes = [{ ...claimed, helper_direct: "confirmed" }];
  await modal.advance(4000);
  check("the modal confirms the matched receipt without attributing an unrelated link",
    modal.text().includes(confirmed) && !modal.text().includes(waiting)
    && !modal.events.some((event) => event.type === "padiem:pc-connected"), modal.text());
  await modal.advance(10);
  check("the direct receipt closes the modal and cancels the clock",
    modal.modal.hidden && !modal.clock.timers.some((timer) => timer.active), modal.text());

  const rejected = await modalFixture(makeDom, true, oversizedScript);
  check("a ticketed script beyond the program byte budget is not handed out by the modal",
    !rejected.downloads.length && !rejected.clock.timers.some((timer) => timer.active), rejected.text());

  const fallback = await modalFixture(makeDom, true);
  const scriptWait = fallback.text();
  check("the modal saves a large ticketed script byte for byte including its UTF-8 BOM",
    savedScript(fallback) && scriptWait.includes(waiting), scriptWait);
  fallback.list.codes = [{ ...claimed, helper_direct: "failed" }];
  await fallback.advance(4000);
  check("the modal's script fallback stops on direct failure and can retry",
    fallback.downloads[0]?.name.endsWith(".ps1") && scriptWait.includes(waiting)
    && fallback.text().includes(failed) && fallback.text().includes("다시 받기")
    && !fallback.clock.timers.some((timer) => timer.active), fallback.text());
  fallback.routes["POST /api/pc/pairings/install-exe"] = download("retry", null);
  fallback.modal.querySelector(".pc-connect-redownload").click();
  await new Promise(setImmediate);
  fallback.list.links.push(fresh);
  const retried = fallback.text();
  await fallback.advance(4000);
  check("a new unmarked modal download returns to the legacy completion rule",
    retried.includes("몇 초마다 자동으로 확인합니다") && !retried.includes("도우미 직접 접속")
    && fallback.text().includes("연결됐어요 ✓") && !fallback.text().includes(failed), fallback.text());

  const expired = await modalFixture(makeDom);
  expired.list.links.push(fresh);
  await expired.advance(601000);
  check("an unconfirmed modal download expires even when its code is missing",
    expired.text().includes(failed) && expired.text().includes("설치 파일 시간이 지났어요")
    && !expired.text().includes(waiting) && !expired.clock.timers.some((timer) => timer.active), expired.text());

  const last = await modalFixture(makeDom);
  const beforePolls = last.calls.length;
  await last.advance(180000);
  last.list.links.push(fresh);
  await last.advance(419000);
  let resolveFinal;
  last.routes["GET *"] = () => new Promise((resolve) => { resolveFinal = resolve; });
  const deadline = last.advance(2000);
  await new Promise(setImmediate);
  const finalWait = last.text();
  resolveFinal?.({ status: 200, body: { ...last.list, codes: [lateReceipt] } });
  await deadline;
  check("the modal waits for the last budgeted read before judging a late claimed receipt",
    finalWait.includes(waiting) && !finalWait.includes(failed) && last.calls.length - beforePolls === 45
    && last.text().includes(confirmed) && !last.text().includes(failed), last.text());

  const overlappingDeadline = await modalFixture(makeDom);
  let releasePoll;
  overlappingDeadline.routes["GET *"] = () => new Promise((resolve) => { releasePoll = resolve; });
  const finalPoll = overlappingDeadline.advance(601000);
  await new Promise(setImmediate);
  let answerRefresh;
  overlappingDeadline.routes["GET *"] = () => new Promise((resolve) => { answerRefresh = resolve; });
  const refresh = overlappingDeadline.flow.refresh();
  releasePoll({ status: 200, body: overlappingDeadline.list });
  await finalPoll;
  const refreshing = overlappingDeadline.text();
  answerRefresh({ status: 200, body: { ...overlappingDeadline.list, codes: [lateReceipt] } });
  await refresh;
  check("a superseded deadline poll waits for the modal's newer pairing answer",
    refreshing.includes(waiting) && overlappingDeadline.text().includes(confirmed), overlappingDeadline.text());

  const stale = await modalFixture(makeDom);
  let release;
  stale.routes["GET *"] = () => new Promise((resolve) => { release = resolve; });
  const poll = stale.advance(4000);
  await new Promise(setImmediate);
  stale.flow.closeModal();
  stale.flow.openModal();
  release({ status: 200, body: { links: [fresh], codes: [{ ...claimed, helper_direct: "confirmed" }] } });
  await poll;
  await stale.advance(10);
  check("closing and reopening invalidates an in-flight modal receipt",
    !stale.modal.hidden && stale.text().includes("설치하고 연결하기")
    && !stale.text().includes(confirmed) && !stale.events.some((event) => event.type === "padiem:pc-connected"),
    stale.text());

  const late = await modalFixture(makeDom);
  late.list.codes = [{ ...claimed, helper_direct: "confirmed" }];
  late.list.links.push(fresh);
  await late.advance(4000);
  late.flow.closeModal();
  late.flow.openModal();
  await late.advance(10);
  check("a scheduled close cannot hide the next modal",
    !late.modal.hidden && late.text().includes("설치하고 연결하기"), late.text());
  late.routes["POST /api/pc/pairings/install-exe"] = () => new Promise((resolve) => { release = resolve; });
  late.modal.querySelector(".pc-connect-install").click();
  late.flow.closeModal();
  late.flow.openModal();
  release(download("late"));
  await new Promise(setImmediate);
  check("a closed modal cannot hand out a late file or restart its wait",
    late.downloads.length === 1 && late.text().includes("설치하고 연결하기")
    && !late.clock.timers.some((timer) => timer.active), late.text());

  const owner = await modalFixture(makeDom);
  owner.window.PadiemAuthGate = { authenticated: () => false };
  owner.window.dispatchEvent({ type: "padiem:auth-state" });
  check("sign-out removes the modal's direct wait and timers",
    !owner.text().includes(waiting) && !owner.clock.timers.some((timer) => timer.active), owner.text());

  const refused = await modalFixture(makeDom);
  refused.list.ok = false;
  refused.list.codes = [{ ...claimed, helper_direct: "confirmed" }];
  await refused.advance(4000);
  const unanswered = refused.text();
  refused.list.ok = true;
  await refused.advance(4000);
  check("a negative pairing answer cannot confirm the modal's install",
    unanswered.includes(waiting) && !unanswered.includes(confirmed)
    && refused.text().includes(confirmed), unanswered);
};