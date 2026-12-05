// Explicit local-only proof: node apps/padiem-auth/test/workerd-backup.e2e.mjs
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { createServer } from 'node:net';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const repo = resolve(fileURLToPath(new URL('.', import.meta.url)), '../../..');
const wrangler = resolve(repo, 'node_modules/wrangler/bin/wrangler.js');
const workspace = mkdtempSync(join(tmpdir(), 'auth-workerd-backup-'));
const config = resolve(repo, 'apps/padiem-auth/test/workerd-backup.wrangler.jsonc');

async function port() {
  const server = createServer();
  await new Promise((resolve, reject) => { server.once('error', reject); server.listen(0, '127.0.0.1', resolve); });
  const value = server.address().port;
  await new Promise(resolve => server.close(resolve));
  return value;
}

function nativeStop(pid) {
  return new Promise(resolve => {
    if (process.platform === 'win32') {
      const killer = spawn('taskkill', ['/pid', String(pid), '/T', '/F'], { windowsHide: true, stdio: 'ignore' });
      killer.once('exit', () => resolve());
      killer.once('error', () => resolve());
    } else { try { process.kill(pid, 'SIGTERM'); } catch { /* already stopped */ } resolve(); }
  });
}

const selectedPort = await port();
const child = spawn(process.execPath, [wrangler, 'dev', '--config', config, '--port', String(selectedPort), '--local'], {
  cwd: workspace,   stdio: 'ignore', windowsHide: true,
});
let failure = null;
let exited = false;
child.once('exit', () => { exited = true; });

async function post(path, body = {}) {
  const response = await fetch(`http://127.0.0.1:${selectedPort}${path}`, {
    method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body),
  });
  if (response.status !== 200) {
    throw new Error(`harness_status_${response.status}`);
  }
  return response.json();
}

try {
  let ready = false;
  while (!ready) {
    if (exited) throw new Error('workerd_stopped_before_ready');
    try { await post('/seed'); ready = true; }
    catch (error) {
      if (error instanceof TypeError) await new Promise(resolve => setTimeout(resolve, 250));
      else throw error;
    }
  }
  const exported = await post('/export');
  assert.equal(exported.summary.signature_valid, true);
  assert.equal(exported.summary.objects, 5);
  assert.ok(exported.summary.rows >= 4);
  const backfilled = await post('/backfill');
  assert.equal(backfilled.result.updated, 2);
  assert.notEqual(backfilled.before.summary.sha256, exported.summary.sha256);
  const restored = await post('/restore', { backup: exported.bundle });
  assert.equal(restored.result.removed, 2);
  assert.equal(restored.result.conflict, 0);
  assert.equal(restored.after.summary.sha256, exported.summary.sha256);
  for (const summary of [exported.summary, backfilled.result, restored.result, restored.after.summary]) {
    assert.ok(!JSON.stringify(summary).includes('synthetic-secret-token'));
    assert.ok(!JSON.stringify(summary).includes('synthetic-a'));
  }
  console.log(`WORKERD_AUTH_BACKUP_E2E=PASS objects=${exported.summary.objects} tables=${exported.summary.tables} rows=${exported.summary.rows} restored=${restored.result.removed} sha256=${exported.summary.sha256} match=1`);
} catch (error) {
  failure = error;
} finally {
  await nativeStop(child.pid);
  await new Promise(resolve => { if (exited) resolve(); else child.once('exit', resolve); });
  rmSync(workspace, { recursive: true, force: true });
}
if (failure) throw failure;
