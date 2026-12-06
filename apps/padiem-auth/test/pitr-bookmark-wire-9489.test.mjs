// #9489: zero-argument state calls (getCurrentBookmark, abort) must reach the
// Durable Object as a valid JSON body. The regression wired the real
// durableStateBindingFor -> AuthStateObject.fetch path, which the direct
// registry fakes in pitr-backup.test.mjs never exercise.
import test from 'node:test';
import assert from 'node:assert/strict';
import { DatabaseSync } from 'node:sqlite';
import { AuthStateObject, createApp, stateBindingFor } from '../worker.mjs';

const ORIGIN = 'https://auth.padiem.net';
const ADMIN = 'synthetic-admin-secret-at-least-32-bytes';
const BOOKMARK = '0000007b-0000b26e-00001538-0c3e87bb37b3db5cc52eedb93cd3b96b';

function fakeBacking() {
  const database = new DatabaseSync(':memory:');
  const restored = [];
  let aborted = 0;
  const sql = { exec(query, ...values) {
    const statement = database.prepare(query);
    if (statement.columns().length) return { toArray: () => statement.all(...values) };
    statement.run(...values);
    return { toArray: () => [] };
  } };
  const storage = {
    sql,
    transactionSync(operation) { database.exec('BEGIN'); try { const result = operation(); database.exec('COMMIT'); return result; } catch (error) { database.exec('ROLLBACK'); throw error; } },
    async getCurrentBookmark() { return BOOKMARK; },
    async onNextSessionRestoreBookmark(bookmark) { restored.push(bookmark); return `undo-${bookmark}`; },
  };
  // state.id keeps the constructor schema lazy; fetch() still runs
  // _ensureSchemaFor, which needs the real sql wrapper above.
  const state = { id: 'synthetic', storage, async abort() { aborted++; } };
  return { state, restored, abortedCount: () => aborted, close() { database.close(); } };
}

// A DO namespace whose stubs are the real AuthStateObject.fetch, so every
// state call crosses the actual wire serialization of worker.mjs.
function durableNamespace(registry) {
  return {
    idFromName: (name) => name,
    get: (name) => ({ async fetch(url, init) {
      if (name !== 'google-account-registry') throw new Error(`unexpected object ${name}`);
      return registry.fetch(new Request(url, init));
    } }),
  };
}

test('zero-argument state calls carry a JSON body through the real DO wire', async () => {
  const backing = fakeBacking();
  const registry = new AuthStateObject(backing.state, {});
  const env = { AUTH_STATE: durableNamespace(registry) };
  const registryProxy = stateBindingFor(env)('google-account-registry');

  assert.equal(await registryProxy.getCurrentBookmark(), BOOKMARK);
  assert.equal(await registryProxy.onNextSessionRestoreBookmark(BOOKMARK), `undo-${BOOKMARK}`);
  assert.deepEqual(backing.restored, [BOOKMARK]);
  await registryProxy.abort();
  assert.equal(backing.abortedCount(), 1);
});

test('POST /internal/admin/pitr/bookmark returns 200 over the real DO wire', async () => {
  const backing = fakeBacking();
  const registry = new AuthStateObject(backing.state, {});
  const env = { AUTH_STATE: durableNamespace(registry) };
  const stateFor = stateBindingFor(env);
  const app = createApp({
    clients: {}, googleClientId: 'synthetic', googleClientSecret: 'synthetic',
    identityKey: new Uint8Array(32).fill(8), refreshKey: new Uint8Array(32).fill(9),
    adminSecret: ADMIN, signingKey: null, signingKid: 'auth', jwks: { keys: [] },
    stateFor, now: () => 1000, defer: async work => work,
  });
  const response = await app.fetch(new Request(ORIGIN + '/internal/admin/pitr/bookmark', {
    method: 'POST',
    headers: { 'content-type': 'application/json', authorization: `Bearer ${ADMIN}` },
    body: JSON.stringify({}),
  }));
  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), { ok: true, object: 'google-account-registry', bookmark: BOOKMARK });
});
