// Test-only workerd harness. It creates synthetic rows locally and never shares
// production bindings, credentials, hostnames or data.
import { AuthStateObject } from '../worker.mjs';
import { exportAuthStateBundle, restoreEmailConfirmationAdoption, verifyAuthStateBackup } from '../state-backup.mjs';

export { AuthStateObject };
const REGISTRY = 'google-account-registry';
const EPOCH = '2026-11-12T00:00:00+00:00';

function stateFor(env, name) {
  return new Proxy({}, { get(_target, method) { return async args => {
    const stub = env.AUTH_STATE.get(env.AUTH_STATE.idFromName(name));
    const response = await stub.fetch(`https://internal/${method}`, { method: 'POST', body: JSON.stringify(args) });
    if (!response.ok) throw new Error('state_failed');
    return (await response.json()).value;
  }; } });
}

async function seed(env) {
  const registry = stateFor(env, REGISTRY);
  for (const suffix of ['a', 'b']) {
    const fingerprint = `synthetic-${suffix}`;
    const accountId = `sub_${suffix}`;
    await registry.putAccount({ fingerprint, accountId, accountCreatedAt: 900, ageConfirmedAt: 950, now: 1000 });
    await registry.recordPasswordCredentialEpoch({ fingerprint, epoch: EPOCH });
  }
  await registry.indexAccountSession({ accountId: 'sub_a', objectId: 'O'.repeat(43), sessionId: 'S'.repeat(43), expires: 3000, now: 1000 });
  await stateFor(env, 'O'.repeat(43)).createSession({
    id: 'S'.repeat(43), client: 'b62', subject: 'sub_a', accountId: 'sub_a', expires: 3000,
    digest: 'synthetic-secret-token', amr: 'pwd',
  });
  return true;
}

async function exportBundle(env) {
  const bundle = await exportAuthStateBundle({ stateFor: name => stateFor(env, name), adminSecret: env.TEST_ADMIN_SECRET, now: 1000 });
  return { summary: await verifyAuthStateBackup(bundle, env.TEST_ADMIN_SECRET), bundle };
}

async function restore(env, bundle, apply) {
  const result = stateFor(env, REGISTRY).restoreEmailConfirmationAdoption({
    backupObject: bundle.objects.find(object => object.name === REGISTRY), apply,
  });
  return result;
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (request.method !== 'POST') return Response.json({ error: 'not_found' }, { status: 404 });
    if (url.pathname === '/seed') await seed(env);
    else if (url.pathname === '/export') return Response.json(await exportBundle(env));
    else if (url.pathname === '/backfill') {
      return Response.json({ before: await exportBundle(env), result: await stateFor(env, REGISTRY).emailConfirmationBackfill({ apply: true, now: 1000 }) });
    } else if (url.pathname === '/restore') {
      const { backup } = await request.json();
      await verifyAuthStateBackup(backup, env.TEST_ADMIN_SECRET);
      return Response.json({ before: await exportBundle(env), result: await restore(env, backup, true), after: await exportBundle(env) });
    } else return Response.json({ error: 'not_found' }, { status: 404 });
    return Response.json({ ok: true });
  },
};
