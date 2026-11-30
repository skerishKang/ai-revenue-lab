/*  Identity source contract.
 *
 *  The Business-number list is NOT a literal in this file. The single identity
 *  source is `business-manifest.js` (window.ARL_MANIFEST); the core phase table
 *  and the manifest must name the same Businesses in the same order. When a
 *  Business is registered or retired, the manifest changes and this test follows
 *  it instead of pinning a count that goes stale.
 */
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import identityCore from "../../business-identity-core.js";
import { BUSINESS_PHASE_AUTHORITY, buildIdentitySource } from "../../business-identity-data.js";
import { ROOT } from "./fixtures.mjs";

function loadManifest(coreApi) {
  const source = readFileSync(path.join(ROOT, "business-manifest.js"), "utf-8");
  const window = {};
  if (coreApi) window.ARL_IDENTITY_CORE = coreApi;
  new Function("window", source)(window);
  return window.ARL_MANIFEST;
}

const MANIFEST = loadManifest(identityCore);
//: The authored Business list, read from its own source every run.
const EXPECTED_NUMBERS = MANIFEST.map((entry) => entry.number);

test("identity core table names exactly the manifest's Businesses, in order", () => {
  const table = identityCore.BUSINESS_PHASE_AUTHORITY;
  assert.equal(Object.isFrozen(table), true);
  assert.equal(table.length, EXPECTED_NUMBERS.length);
  assert.deepEqual(table.map((e) => e.n), EXPECTED_NUMBERS);
  // B56 is an intentional numbering gap; B62/B63 are reserved but unregistered
  // (see the core header). Policy pins, not counts.
  for (const reserved of [56, 62, 63]) {
    assert.equal(table.some((e) => e.n === reserved), false, `B${reserved} stays unregistered`);
  }
});

test("buildIdentitySource maps every represented Business to a phase status triple", () => {
  const source = identityCore.buildIdentitySource();
  assert.equal(Object.keys(source).length, EXPECTED_NUMBERS.length);
  for (const entry of identityCore.BUSINESS_PHASE_AUTHORITY) {
    const mapped = source[entry.n];
    assert.equal(mapped.uiStatus, entry.ui);
    assert.equal(mapped.uxStatus, entry.ux);
    assert.equal(mapped.backendStatus, entry.be);
  }
  assert.equal(source[56], undefined);
});

test("ESM wrapper shares the identical frozen table with the UMD core", () => {
  assert.equal(BUSINESS_PHASE_AUTHORITY, identityCore.BUSINESS_PHASE_AUTHORITY);
  assert.deepEqual(buildIdentitySource(), identityCore.buildIdentitySource());
});

test("manifest joins phase status from the single core source for every entry", () => {
  assert.deepEqual(MANIFEST.map((entry) => entry.number), EXPECTED_NUMBERS);
  for (const entry of MANIFEST) {
    const phase = identityCore.phaseStatusFor(entry.number);
    assert.ok(phase, `B${entry.number} has a core phase row`);
    assert.equal(entry.uiStatus, phase.ui, `B${entry.number} uiStatus joined from core`);
    assert.equal(entry.uxStatus, phase.ux, `B${entry.number} uxStatus joined from core`);
    assert.equal(entry.backendStatus, phase.be, `B${entry.number} backendStatus joined from core`);
  }
});

test("manifest degrades to safe defaults only when the core script is absent", () => {
  const manifest = loadManifest(null);
  for (const entry of manifest) {
    assert.equal(entry.uiStatus, "NOT_STARTED");
    assert.equal(entry.uxStatus, "BLOCKED_BY_UI");
    assert.equal(entry.backendStatus, "FROZEN");
  }
});

test("server handler resolves identitySource from the shared ESM wrapper", () => {
  const handler = readFileSync(path.join(ROOT, "functions/api/github-status.js"), "utf-8");
  assert.match(handler, /import \{ buildIdentitySource \} from "\.\.\/\.\.\/business-identity-data\.js"/);
  assert.match(handler, /const identitySource = buildIdentitySource\(\)/);
  assert.match(handler, /createGitHubStatusService\(\{[^}]*identitySource[^}]*\}\)/);
});

test("index.html loads the identity core before the manifest", () => {
  const html = readFileSync(path.join(ROOT, "index.html"), "utf-8");
  const coreAt = html.indexOf("business-identity-core.js");
  const manifestAt = html.indexOf("business-manifest.js");
  assert.ok(coreAt !== -1 && manifestAt !== -1, "both scripts present");
  assert.ok(coreAt < manifestAt, "core script must precede manifest");
});
