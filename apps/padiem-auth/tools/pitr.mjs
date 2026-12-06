// Small local metadata files only. Never use Cloudflare PITR bookmarks as an
// export of customer rows, and never print a bookmark on stdout.
import { chmod, mkdir, open, readFile, rename, unlink } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { dirname, join } from 'node:path';
import { validConfirmationRunId, validPitrBookmark } from '../pitr-backup.mjs';

const PURPOSE = 'email-confirmation-adoption-v1';

function safeOrigin(origin) {
  let url;
  try { url = new URL(origin || ''); } catch { throw new Error('invalid_origin'); }
  if (url.protocol !== 'https:' || url.pathname !== '/' || url.search || url.hash || url.username || url.password) throw new Error('invalid_origin');
  return url;
}

export async function adminPost({ origin = 'https://auth.padiem.net', path, secret, body, fetcher = fetch }) {
  if (typeof secret !== 'string' || secret.length < 32) throw new Error('admin_secret_missing');
  const response = await fetcher(new URL(path, safeOrigin(origin)), {
    method: 'POST', headers: { authorization: `Bearer ${secret}`, 'content-type': 'application/json' }, body: JSON.stringify(body),
  });
  const result = await response.json().catch(() => null);
  if (response.status !== 200 || !result?.ok) throw new Error(`admin_call_failed_status_${response.status}`);
  return result;
}

function markerBase(bookmark, runId = null, confirmedAt = null) {
  return { purpose: PURPOSE, object: 'google-account-registry', bookmark, confirmation_run_id: runId, confirmed_at: confirmedAt };
}

function markerDigest(value) {
  return createHash('sha256').update(JSON.stringify(value)).digest('hex');
}

export async function saveBookmarkMarker({ file, bookmark, runId = null, confirmedAt = null }) {
  if (typeof file !== 'string' || !file) throw new Error('bookmark_file_required');
  const next = markerBase(bookmark, runId, confirmedAt);
  let existing = null;
  try { existing = JSON.parse(await readFile(file, 'utf8')); } catch (error) { if (error.code !== 'ENOENT') throw error; }
  if (existing) {
    const firstAdoption = existing.confirmation_run_id === null && existing.confirmed_at === null && validConfirmationRunId(runId) && Number.isSafeInteger(confirmedAt);
    const sameMarker = existing.object === next.object && existing.bookmark === next.bookmark && existing.confirmation_run_id === runId && existing.confirmed_at === confirmedAt;
    if (!firstAdoption && !sameMarker) throw new Error('bookmark_marker_conflict');
    const accepted = sameMarker ? markerDigest(markerBase(existing.bookmark, runId, confirmedAt)) : markerDigest(markerBase(existing.bookmark, null, null));
    if (existing.purpose !== PURPOSE || existing.sha256 !== accepted) throw new Error('bookmark_marker_invalid');
    if (sameMarker) return { reused: true };
  }
  const parent = dirname(file);
  await mkdir(parent, { recursive: true, mode: 0o700 });
  await chmod(parent, 0o700);
  const partial = join(parent, `.pitr-partial-${crypto.randomUUID()}`);
  let handle;
  try {
    handle = await open(partial, 'wx', 0o600);
    await handle.writeFile(Buffer.from(JSON.stringify({ ...next, sha256: markerDigest(next) }), 'utf8'));
    await handle.sync();
    await handle.close();
    handle = null;
    await rename(partial, file);
    await chmod(file, 0o600);
  } finally {
    if (handle) await handle.close();
    try { await unlink(partial); } catch { /* already renamed */ }
  }
  return { saved: true };
}

export async function loadBookmarkMarker(file, { adoptionRequired = false } = {}) {
  if (typeof file !== 'string' || !file) throw new Error('bookmark_required');
  const data = JSON.parse(await readFile(file, 'utf8'));
  await assertMarker(data);
  if (adoptionRequired && (typeof data.confirmation_run_id !== 'string' || !Number.isSafeInteger(data.confirmed_at))) throw new Error('confirmation_run_marker_required');
  return data;
}

async function assertMarker({ bookmark, purpose, object, confirmation_run_id: runId = null, confirmed_at: confirmedAt = null, sha256 }) {
  if (!validPitrBookmark(bookmark) || purpose !== PURPOSE || object !== 'google-account-registry' || sha256 !== markerDigest(markerBase(bookmark, runId, confirmedAt))) throw new Error('bookmark_marker_invalid');
}

export async function captureBookmarkMarker({ secret, file, ...input }) {
  const result = await adminPost({ ...input, path: '/internal/admin/pitr/bookmark', secret, body: {} });
  const saved = await saveBookmarkMarker({ file, bookmark: result.bookmark });
  return { captured: true, ...saved };
}

export async function pitrRestore(input) {
  const data = await loadBookmarkMarker(input.file);
  if (input.apply !== true) return { apply: false, marker_valid: true };
  // The onNext restore may reset the fetch response. The caller needs a separate
  // read after reconnecting; it does not imply a reset failed to happen.
  return adminPost({ ...input, path: '/internal/admin/pitr/restore', secret: input.secret, body: { bookmark: data.bookmark, apply: true } });
}

export async function rollbackConfirmationAdoption({ file, secret, apply = false, ...input }) {
  const data = await loadBookmarkMarker(file, { adoptionRequired: true });
  const result = await adminPost({ ...input, secret, path: '/internal/admin/confirmation-adoption/rollback', body: {
    run_id: data.confirmation_run_id, confirmed_at: data.confirmed_at, apply: apply === true,
  } });
  return { removed: result.removed, conflict: result.conflict, apply: result.apply };
}
