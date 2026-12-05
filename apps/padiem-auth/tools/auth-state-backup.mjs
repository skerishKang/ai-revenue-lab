// Operator helper shared by export and boundary-limited recovery commands.
// Nothing in successful stdout derives from a row, digest, value or secret.
import { chmod, lstat, mkdir, open, readFile, rename, unlink } from 'node:fs/promises';
import { dirname, join } from 'node:path';
import { verifyAuthStateBackup } from '../state-backup.mjs';

const text = new TextEncoder();

function safeOrigin(origin) {
  let base;
  try { base = new URL(origin); } catch { throw new Error('invalid_origin'); }
  if (base.protocol !== 'https:' || base.pathname !== '/' || base.search || base.hash || base.username || base.password) throw new Error('invalid_origin');
  return base;
}

async function adminPost({ origin, path, secret, body, fetcher = fetch }) {
  if (typeof secret !== 'string' || secret.length < 32) throw new Error('admin_secret_missing');
  const base = safeOrigin(origin);
  const response = await fetcher(new URL(path, base), {
    method: 'POST',
    headers: { authorization: `Bearer ${secret}`, 'content-type': 'application/json' },
    body: JSON.stringify(body),
  });
  const bytes = new Uint8Array(await response.arrayBuffer());
  return { response, bytes };
}

function count(value) {
  return Number.isSafeInteger(value) && value >= 0;
}

async function save({ bytes, target }) {
  if (typeof target !== 'string' || !target) throw new Error('backup_target_required');
  let existing = true;
  try { await lstat(target); } catch (error) { if (error.code === 'ENOENT') existing = false; else throw error; }
  if (existing) throw new Error('backup_file_exists');
  const parent = dirname(target);
  await mkdir(parent, { recursive: true, mode: 0o700 });
  await chmod(parent, 0o700);
  const partial = join(parent, `.backup-partial-${crypto.randomUUID()}`);
  let handle;
  try {
    handle = await open(partial, 'wx', 0o600);
    await handle.writeFile(bytes);
    await handle.sync();
    await handle.close();
    handle = null;
    await rename(partial, target);
    await chmod(target, 0o600);
  } finally {
    if (handle) await handle.close();
    try { await unlink(partial); } catch { /* already renamed */ }
  }
  return { saved: true, file_mode: 0o600 };
}

export async function fetchAuthStateBackup({ secret, origin = 'https://auth.padiem.net', target = null, fetcher = fetch }) {
  const { response, bytes } = await adminPost({ origin, path: '/internal/admin/state-export', secret, body: {}, fetcher });
  if (response.status !== 200) throw new Error(`export_failed_status_${response.status}`);
  const body = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(bytes));
  const summary = await verifyAuthStateBackup(body, secret);
  const saved = target === null ? { saved: false } : await save({ bytes, target });
  return { ...summary, bytes: text.encode(JSON.stringify(body)).length, ...saved };
}

export async function restoreEmailConfirmationAdoption({ secret, file, apply = false, origin = 'https://auth.padiem.net', fetcher = fetch }) {
  if (typeof file !== 'string' || !file) throw new Error('backup_target_required');
  const bytes = await readFile(file);
  const body = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(bytes));
  await verifyAuthStateBackup(body, secret);
  const { response } = await adminPost({
    origin, path: '/internal/admin/state-restore/email-confirmation-adoption', secret,
    body: { backup: body, ...(apply === true ? { apply: true } : {}) }, fetcher,
  });
  if (response.status !== 200) throw new Error(`restore_failed_status_${response.status}`);
  const result = await response.json();
  const valid = result && Object.keys(result).sort().join(',') === 'apply,conflict,ok,removed' &&
    result.ok === true && result.apply === apply && count(result.removed) && (result.conflict === 0 || result.conflict === 1);
  if (!valid) throw new Error('restore_shape_invalid');
  if (apply && result.conflict !== 0) throw new Error('restore_conflict');
  return { removed: result.removed, conflict: result.conflict, apply };
}
