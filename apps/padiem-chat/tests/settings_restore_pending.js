// A local signed-in fixture. Never forward a request to the network.
window.PadiemAuthSession = { get: () => ({ authenticated: true, ownerKey: "member" }) };
window.fetch = async () => ({
  ok: true,
  json: async () => ({ ok: true, outputs: [], meetings: [], skills: [] }),
});

window.checkRestoredLists = async () => {
  document.getElementById("meetingNavButton").click();
  // Let the empty initial reads finish before holding the post-restore response.
  await new Promise(resolve => setTimeout(resolve, 0));
  await testSettingsRestorePending("meeting_record");
  await testSettingsRestorePending("saved_output");
  document.querySelector(".app-shell").dataset.state = "library";
  document.getElementById("librarySkillsPanel").hidden = false;
  await testSettingsRestorePending("account_skill");
};

window.testSettingsRestorePending = async function (type) {
  const [path, field, selector] = {
    meeting_record: ["/api/claw/meetings", "meetings", "#meetingRecordsList .meeting-record-open"],
    saved_output: ["/api/outputs", "outputs", "#librarySavedList .output-item"],
    account_skill: ["/api/claw/skills", "skills", "#accountSkillList .account-skill-library-item > h3"],
  }[type];
  const check = (ok, reason) => { if (!ok) throw new Error(`${type}: ${reason}`); };
  const rows = ["a", "b"].map(key => {
    const id = type === "account_skill" ? "skl_" + key.repeat(32) : key;
    const title = `restore-pending-${key}`;
    return { id, title, meeting_ref: id, mode: "record", skill_id: id, name: title };
  });
  const original = window.fetch;
  let release;
  const held = new Promise(resolve => { release = resolve; });
  let reads = 0;
  let writes = 0;
  const doc = document.implementation.createHTMLDocument();
  doc.body.id = "trashSettingsSection";
  const settings = window.PadiemTrashSettings.create({ win: window, doc, fetch: async (url, init) => {
    if (init.method !== "POST" || url !== `${path}/${rows[writes].id}/restore`) return { ok: false };
    writes++;
    return { ok: true };
  } });
  window.fetch = async (url, init) => {
    if (url !== path || (init?.method || "GET") !== "GET") return original(url, init);
    const snapshot = rows.slice(0, writes);
    if (++reads === 1) await held;
    return { ok: true, json: async () => ({ ok: true, [field]: snapshot }) };
  };
  try {
    await settings.restore({ type, id: rows[0].id });
    check(reads === 1, "first restore did not start the list read");
    await settings.restore({ type, id: rows[1].id });
    check(writes === 2 && reads === 1, "expected two writes and one held read");
    release();
    // The fetch and JSON fixtures resolve entirely through microtasks.
    await new Promise(resolve => setTimeout(resolve, 0));
    check(reads === 2, `expected one trailing read, got ${reads - 1}`);
    const titles = Array.from(document.querySelectorAll(selector), node => node.textContent);
    check(rows.every(row => titles.some(title => title.includes(row.title))), "missing restored row");
  } finally {
    release();
    window.fetch = original;
  }
};
