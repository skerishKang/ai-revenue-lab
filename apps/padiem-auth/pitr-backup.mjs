// #2150 PITR helpers. Cloudflare's local development has no durable log and
// cannot supply PITR methods; in that case the caller receives null/503, not a
// pretend checkpoint.
export function validPitrBookmark(value) {
  return typeof value === 'string' && /^[A-Za-z0-9][A-Za-z0-9-]+$/.test(value);
}

export function validConfirmationRunId(value) {
  return typeof value === 'string' && /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(value);
}

export async function currentPitrBookmark(registry) {
  if (typeof registry.getCurrentBookmark !== 'function') return null;
  const bookmark = await registry.getCurrentBookmark();
  return validPitrBookmark(bookmark) ? bookmark : null;
}

export async function schedulePitrRestore(registry, bookmark) {
  if (!validPitrBookmark(bookmark) || typeof registry.onNextSessionRestoreBookmark !== 'function') return null;
  const undoBookmark = await registry.onNextSessionRestoreBookmark(bookmark);
  if (!validPitrBookmark(undoBookmark)) return null;
  return { scheduled: true, undo_bookmark: undoBookmark, restart_required: true };
}

export function restoreConfirmationAdoption(state, { runId, confirmedAt, apply = false }) {
  if (!validConfirmationRunId(runId) || !Number.isSafeInteger(confirmedAt) || apply !== false && apply !== true) return null;
  return state.storage.transactionSync(() => {
    const marked = state.sql.exec('SELECT fingerprint FROM email_confirmations WHERE adoption_id=? AND confirmed_at=?', runId, confirmedAt).toArray();
    const changed = Boolean(state.sql.exec('SELECT fingerprint FROM email_confirmations WHERE adoption_id=? AND confirmed_at<>?', runId, confirmedAt).toArray()[0]);
    if (changed) return { ok: true, apply, removed: 0, conflict: 1 };
    const removed = apply ? state.sql.exec('DELETE FROM email_confirmations WHERE adoption_id=? AND confirmed_at=? RETURNING fingerprint', runId, confirmedAt).toArray().length : marked.length;
    return { ok: true, apply, conflict: 0, removed };
  });
}
