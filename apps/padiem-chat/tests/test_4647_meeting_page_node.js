"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const root = path.resolve(__dirname, "../static");
const html = fs.readFileSync(path.join(root, "index.html"), "utf8");
const app = fs.readFileSync(path.join(root, "app.js"), "utf8");
const capture = fs.readFileSync(path.join(root, "meeting-capture.js"), "utf8");
const views = fs.readFileSync(path.join(root, "standalone-views.css"), "utf8");
const locale = fs.readFileSync(path.join(__dirname, "fixtures", "locale_merged.js"), "utf8");
const sidebarCss = fs.readFileSync(path.join(root, "sidebar-utility.css"), "utf8");
const clawCss = fs.readFileSync(path.join(root, "claw-focus-layout.css"), "utf8");
const meetingCss = fs.readFileSync(path.join(root, "meeting-capture.css"), "utf8");
const polish = fs.readFileSync(path.join(root, "padiem-chat-ui-polish.css"), "utf8");
const frame = fs.readFileSync(path.join(root, "shared-six-panel-frame.css"), "utf8");
const frameLayout = fs.readFileSync(path.join(root, "padiem-glass-panel-layout.css"), "utf8");
const surfaces = fs.readFileSync(path.join(root, "padiem-surfaces.css"), "utf8");

test("Chat and Claw share a group; the tool menu and meeting entry remain reachable", () => {
  const order = [
    "newChatButton", "sidebarSearchButton", "clawNavButton",
    "utilNavButton", "calendarNavButton", "automationNavButton",
    "filesNavButton", "connectorsNavButton",
  ];
  const positions = order.map((id) => html.indexOf('id="' + id + '"'));
  assert.ok(positions.every((p) => p >= 0), "all existing navigation actions must be preserved");
  assert.deepEqual([...positions].sort((a, b) => a - b), positions);
  assert.doesNotMatch(html, /id="skillsNavButton"/);
  assert.ok(html.indexOf('class="sidebar-chat-claw-group"') < positions[0]);
  const workspace = html.indexOf('id="workspaceNav"');
  assert.ok(workspace > positions[2] && workspace < positions[3]);
  // #7365 moved the meeting entry into Util and connectors into the account menu.
  assert.match(html, /id="meetingCaptureHost" hidden><button[^>]*id="meetingNavButton"/);
  assert.match(sidebarCss, /\.sidebar-chat-claw-group\s*\{[\s\S]*?display:\s*flex;/);
  assert.match(clawCss, /#workspaceNav \.side-item:disabled\s*\{[\s\S]*?display:\s*flex;/);
  assert.equal((html.match(/id="meetingNavButton"/g) || []).length, 1);
  assert.doesNotMatch(html, /id="automationNavButton"[^>]*disabled/);
  assert.doesNotMatch(html, /id="filesNavButton"[^>]*disabled/);
  assert.doesNotMatch(html, /id="meetingNavButton"[^>]*disabled/);
  assert.match(html, /data-locale-key="nav-meeting"/);
  assert.match(locale, /"nav-meeting": "Meeting notes"/);
  assert.match(locale, /"nav-meeting": "회의 정리 — 녹음·기록"/);
});

test("meeting is a central workspace, never modal or second site", () => {
  assert.match(html, /<section id="meetingView" class="standalone-view meeting-view"[^>]*hidden>/);
  assert.doesNotMatch(html, /<dialog id="meetingDialog"/);
  assert.ok(html.indexOf('class="main-panel"') < html.indexOf('id="meetingView"'));
  assert.match(views, /\.app-shell\[data-state="meeting"\] \.meeting-view/);
  assert.match(views, /\.app-shell\[data-state="meeting"\] \.composer-wrap/);
  assert.match(app, /pageId: "meeting", navigationId: "meetingNavButton"[^\n]*panelId: "meetingView"/);
  assert.match(app, /panel\.hidden = entry\.panelId !== page\.panelId/);
  assert.match(app, /meetingNav\.setAttribute\("aria-current", state === "meeting"/);
});

test("one recorder, no private exit control, and the draft path still returns to Claw", () => {
  assert.match(capture, /getElementById\("meetingView"\)/);
  assert.match(capture, /getElementById\("meetingNavButton"\)/);
  assert.doesNotMatch(capture, /showModal\(|createElement\("dialog"\)|appendChild\(trigger\)/);
  assert.match(capture, /new win\.CustomEvent\("padiem:meeting-open"\)/);
  assert.match(app, /padiem:meeting-open/);
  assert.match(capture, /clawNav\.click\(\);/);
  assert.match(capture, /controller\.snapshot\(\)\.active && !uploadInFlight/);
  // Leaving the page is the sidebar's job, and the recorder still owns that gate.
  assert.doesNotMatch(capture, /meetingClose/);
  assert.match(capture, /\.side-nav \.side-item, #newChatButton/);
});

test("meeting header reuses the shared standalone view pattern and carries its own brand", () => {
  const start = html.indexOf('<section id="meetingView"');
  const meeting = html.slice(start, html.indexOf("</section>", start));
  assert.ok(start >= 0, "meeting workspace must exist");
  assert.match(meeting, /class="standalone-view-header meeting-header"/);
  assert.match(meeting, /class="standalone-view-kicker" data-locale-key="meeting-kicker"/);
  assert.match(meeting, /class="standalone-view-title" id="meetingTitle" data-locale-key="meeting-title"/);
  assert.doesNotMatch(meeting, /meetingClose|Claw로 돌아가기/);
  assert.doesNotMatch(meeting, /PADIEM CLAW|Padiem Claw/);
  assert.doesNotMatch(locale, /meeting-close/);
  // Every destination eyebrow is a Latin brand string in both locales; the meeting
  // page follows the same rule instead of translating the brand.
  assert.equal((locale.match(/"meeting-kicker": "Padiem Meeting"/g) || []).length, 2);
  assert.match(locale, /"meeting-title": "Meeting notes"/);
  assert.match(locale, /"meeting-title": "회의 정리 — 녹음·기록"/);
});

test("meeting first screen rises on the shared Chat/Claw curve", () => {
  assert.match(meetingCss, /\.meeting-header \{\s*animation: padiem-rise \.72s cubic-bezier\(\.2, \.75, \.2, 1\) both; \}/);
  assert.match(meetingCss, /\.meeting-panel \{\s*animation: padiem-rise \.82s \.08s cubic-bezier\(\.2, \.75, \.2, 1\) both; \}/);
  // The keyframes live in the shared sheet, so prove the page loads it first.
  assert.match(surfaces, /@keyframes padiem-rise \{/);
  const surfacesLink = html.indexOf('href="./padiem-surfaces.css"');
  const cinematicLink = html.indexOf('href="./padiem-cinematic-chat.css"');
  assert.ok(surfacesLink >= 0 && cinematicLink > surfacesLink,
    "the surfaces stylesheet must load before the cinematic chat stylesheet");
});

test("meeting view joins the shared glass frame instead of drawing its own surface", () => {
  const unified = views.slice(views.indexOf("One Glass page eyebrow"));
  assert.ok(unified.length > views.indexOf("One Glass page eyebrow") && unified.includes("padiem-glass"),
    "the shared Glass eyebrow block must exist");
  assert.match(unified, /\[data-state="meeting"\]/);
  assert.match(unified, /\.standalone-view-kicker, \.calendar-view-kicker, \.library-kicker, \.claw-workspace-kicker\) \{/);
  assert.match(unified, /\.standalone-view-kicker, \.calendar-view-kicker, \.library-kicker, \.claw-workspace-kicker\)::before \{/);
  assert.equal((frame.match(/\.automation-view, \.meeting-view/g) || []).length, 3,
    "meeting must share the frame paint, ultra-wide margin and collapsed width");
  assert.equal((frameLayout.match(/\.automation-view, \.meeting-view/g) || []).length, 2,
    "meeting must share the desktop frame geometry and page padding");
  assert.ok(frame.includes(".calendar-view, .connectors-view"), "the owner visual-lock frame literal stays intact");
  assert.doesNotMatch(meetingCss, /max-width:\s*1080px/);
  assert.doesNotMatch(meetingCss, /\.meeting-header\s+(p|h2)\s*\{/);
  assert.match(meetingCss, /@media \(min-width: 921px\)[\s\S]*data-state="meeting"\] \.meeting-panel \{[\s\S]*border: 0;/);
  assert.match(meetingCss, /@media \(max-width: 920px\)[\s\S]*data-state="meeting"\] \.main-panel \{/);
});

test("meeting nav carries the horizontal note glyph and no square-grid glyph remains", () => {
  const nav = html.slice(html.indexOf('id="meetingNavButton"'), html.indexOf("</button>", html.indexOf('id="meetingNavButton"')));
  assert.match(nav, /class="side-icon" aria-hidden="true">▥/);
  assert.equal((html.match(/▦/g) || []).length, 0);
});

test("a visitor may open the meeting page while the session guard stays on the controls", () => {
  // The entry is no longer inert: the owner decision is that every screen is
  // browsable without a session, so the guard moved from the nav to the actions.
  assert.doesNotMatch(capture, /trigger\.disabled/);
  assert.match(capture, /shell\.dataset\.state = "meeting";/);
  assert.match(capture, /if \(!signedIn\) say\("파디엠 로그인 후 회의 정리를 이용할 수 있습니다\."\);/);
  assert.match(capture, /startButton\.disabled = state\.active \|\| state\.pending \|\| !signedIn/);
  assert.match(capture, /startButton\.disabled = !signedIn \|\| controller\.snapshot\(\)\.active/);
  // 대표 결정 2026-11-08: results that do not exist are HIDDEN, not gray
  // disabled — the export row appears only after the meeting stops with an
  // artifact, the record-only mode never shows the transcript panel, and a
  // Drive upload in flight is the one visible-but-disabled transient.
  assert.match(capture, /downloadAudio\.hidden = !audioVisible/);
  assert.match(capture, /downloadText\.hidden = !textVisible/);
  assert.match(capture, /draftInClaw\.hidden = !textVisible/);
  assert.match(capture, /exportsRow\.hidden = !anyVisible/);
  assert.match(capture, /transcriptBlock\.hidden = mode === "record"/);
  assert.match(capture, /driveAudio\.disabled = !hasAudio \|\| !signedIn \|\| uploadInFlight/);
  assert.match(capture, /driveText\.disabled = !hasText \|\| !signedIn \|\| uploadInFlight/);
});

test("#5028: the meeting page nav lights up and its actions use the shared surface family", () => {
  // The sidebar entry must highlight on this page the way calendar/library/
  // claw already do; aria-current alone carried no visual state before.
  assert.match(meetingCss, /#meetingNavButton\[aria-current="page"\]\s*\{[\s\S]*?background: rgba\(121, 188, 231, 0\.22\);/);
  assert.match(meetingCss, /html\[data-theme="padiem-glass"\] #meetingNavButton\[aria-current="page"\]\s*\{/);
  // The connectors/automation entries live in the shared standalone contract.
  assert.match(views, /#connectorsNavButton\[aria-current="page"\],\s*\n#automationNavButton\[aria-current="page"\]\s*\{/);
  assert.match(views, /html\[data-theme="padiem-glass"\] #connectorsNavButton\[aria-current="page"\],\s*\nhtml\[data-theme="padiem-glass"\] #automationNavButton\[aria-current="page"\]\s*\{/);
  // Controls and exports share the bordered secondary chip family (util
  // result actions) instead of a transparent ghost surface. The block is
  // sliced so the negative assertion cannot reach later, legitimate
  // `background: transparent` panel rules.
  const actionsBlock = meetingCss.slice(
    meetingCss.indexOf(".meeting-controls button, .meeting-exports button, .meeting-records-new button {"),
    meetingCss.indexOf("}", meetingCss.indexOf(".meeting-controls button, .meeting-exports button, .meeting-records-new button {"))
  );
  assert.match(actionsBlock, /background: var\(--panel\); color: var\(--text\);/);
  assert.doesNotMatch(actionsBlock, /background:\s*transparent/);
  // The idle transcript area no longer over-expands the bright panel.
  assert.match(meetingCss, /\.meeting-panel textarea \{[\s\S]*?min-height: clamp\(180px, 24vh, 260px\);/);
  assert.doesNotMatch(meetingCss, /min-height: clamp\(200px, 30vh, 330px\)/);
});

test("the primary start control keeps its pill and wears the shared navy", () => {
  // 대표 결정 2026-11-08 (2차): the settings-done swap read as "더 안 예뻐졌다" —
  // the pill shape came back, and the color now rides the shared primary rule
  // (the composer send navy token, #7187 R3: the number lives in
  // padiem-tokens.css) instead of any meeting-local blue.
  assert.match(html, /<button type="button" id="meetingStart">회의 시작<\/button>/);
  assert.match(meetingCss, /#meetingStart \{ border-radius: 999px; \}/);
  // The shared primary selector includes the scoped standalone button so its
  // navy rule wins over the older accent declaration without removing the pill.
  assert.match(views, /\[data-state="meeting"\] \.meeting-controls #meetingStart \{\s*border-radius: 999px;/);
  assert.match(polish, /\.claw-inbox-primary, #meetingStart,/);
  assert.match(polish, /\[data-state="meeting"\] \.meeting-controls #meetingStart,/);
  assert.match(polish, /background: var\(--primary-bg\);/);
  assert.match(meetingCss, /\.meeting-modes input \{ accent-color: var\(--primary-bg\);/);
  // The record title input wears the shared form input look, and the save
  // button the shared secondary chip family.
  assert.match(polish, /\.meeting-records-new input \{[\s\S]*?border-radius: 10px;/);
  assert.match(meetingCss, /\.meeting-controls button, \.meeting-exports button, \.meeting-records-new button \{/);
});
