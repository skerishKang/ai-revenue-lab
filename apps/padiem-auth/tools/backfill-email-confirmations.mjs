#!/usr/bin/env node
// Adopt existing accounts into the optional email-confirmation feature (#9378).
// Default: read-only dry-run. Only --apply writes. Prints aggregate counts only.
// Usage:
//   PADIEM_AUTH_ADMIN_SECRET_FILE=<path> node tools/backfill-email-confirmations.mjs [--apply] [--origin https://auth.padiem.net]
// The environment-variable form PADIEM_AUTH_ADMIN_SECRET is also accepted.
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
import { adminPost, loadBookmarkMarker, saveBookmarkMarker } from './pitr.mjs';

export async function emailConfirmationBackfill({ secret, apply = false, origin = 'https://auth.padiem.net', bookmarkFile, fetcher = fetch }) {
  const marker = await loadBookmarkMarker(bookmarkFile);
  if (apply && marker.confirmation_run_id !== null && !/^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(marker.confirmation_run_id)) throw new Error('confirmation_run_marker_required');
  const runId = apply ? marker.confirmation_run_id || crypto.randomUUID() : null;
  const result = await adminPost({
    origin, secret, path: '/internal/email-confirmation/backfill', fetcher,
    body: { ...(apply ? { apply: true, pitrBookmark: marker.bookmark, confirmationRunId: runId } : {}) },
  });
  const body = { ...result, status: 200 };
  const fields = ['ok', 'apply', 'total_accounts', 'already_verified', 'updated', 'verified', 'remaining'];
  const counts = ['total_accounts', 'already_verified', 'updated', 'verified', 'remaining'];
  if (!body || fields.some(field => !Object.hasOwn(body, field)) ||
      body.ok !== true || body.apply !== apply || counts.some(field => !Number.isSafeInteger(body[field]) || body[field] < 0)) {
    throw new Error('backfill_result_invalid');
  }
  if (apply) {
    if (result.confirmation_run_id !== runId || !Number.isSafeInteger(body.confirmed_at)) throw new Error('backfill_confirmation_marker_invalid');
    await saveBookmarkMarker({ file: bookmarkFile, bookmark: marker.bookmark, runId, confirmedAt: body.confirmed_at });
  }
  return body;
}

async function main() {
  const args = process.argv.slice(2);
  let origin = 'https://auth.padiem.net', apply = false, bookmarkFile = null;
  for (let index = 0; index < args.length; index++) {
    if (args[index] === '--apply') apply = true;
    else if (args[index] === '--origin') origin = args[++index] || '';
    else if (args[index] === '--bookmark-file') bookmarkFile = args[++index] || null;
    else throw new Error('usage: node tools/backfill-email-confirmations.mjs --bookmark-file <file> [--apply] [--origin https://auth.padiem.net]');
  }
  if (!bookmarkFile) throw new Error('bookmark_required');
  let secret = process.env.PADIEM_AUTH_ADMIN_SECRET || '';
  if (!secret && process.env.PADIEM_AUTH_ADMIN_SECRET_FILE) secret = readFileSync(process.env.PADIEM_AUTH_ADMIN_SECRET_FILE, 'utf8').trim();
  const result = await emailConfirmationBackfill({ secret, apply, origin, bookmarkFile });
  console.log(`EMAIL_CONFIRMATION_BACKFILL ok mode=${apply ? 'apply' : 'dry-run'} total=${result.total_accounts} already=${result.already_verified} updated=${result.updated} verified=${result.verified} remaining=${result.remaining}`);
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main().catch(error => {
    console.error(`EMAIL_CONFIRMATION_BACKFILL failed code=${error instanceof Error && /^[a-z0-9_]+$/.test(error.message) ? error.message : 'unknown'}`);
    process.exitCode = 1;
  });
}
