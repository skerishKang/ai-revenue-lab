#!/usr/bin/env node
// Adopt existing accounts into the optional email-confirmation feature (#9378).
// Default: read-only dry-run. Only --apply writes. Prints aggregate counts only.
// Usage:
//   PADIEM_AUTH_ADMIN_SECRET_FILE=<path> node tools/backfill-email-confirmations.mjs [--apply] [--origin https://auth.padiem.net]
// The environment-variable form PADIEM_AUTH_ADMIN_SECRET is also accepted.
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';

export async function emailConfirmationBackfill({ secret, apply = false, origin = 'https://auth.padiem.net', fetcher = fetch }) {
  if (typeof secret !== 'string' || secret.length < 32) throw new Error('admin_secret_missing');
  let base;
  try { base = new URL(origin); } catch { throw new Error('invalid_origin'); }
  if (base.protocol !== 'https:' || base.pathname !== '/' || base.search || base.hash || base.username || base.password) throw new Error('invalid_origin');
  const response = await fetcher(new URL('/internal/email-confirmation/backfill', base), {
    method: 'POST',
    headers: { authorization: `Bearer ${secret}`, 'content-type': 'application/json' },
    body: JSON.stringify(apply ? { apply: true } : {}),
    signal: AbortSignal.timeout(30_000),
  });
  const body = await response.json().catch(() => null);
  const fields = ['ok', 'apply', 'total_accounts', 'already_verified', 'updated', 'verified', 'remaining'];
  const counts = ['total_accounts', 'already_verified', 'updated', 'verified', 'remaining'];
  if (response.status !== 200 || !body || fields.some(field => !Object.hasOwn(body, field)) ||
      body.ok !== true || body.apply !== apply || counts.some(field => !Number.isSafeInteger(body[field]) || body[field] < 0)) {
    throw new Error(`backfill_failed_status_${response.status}`);
  }
  return body;
}

async function main() {
  const args = process.argv.slice(2);
  let origin = 'https://auth.padiem.net', apply = false;
  for (let index = 0; index < args.length; index++) {
    if (args[index] === '--apply') apply = true;
    else if (args[index] === '--origin') origin = args[++index] || '';
    else throw new Error('usage: node tools/backfill-email-confirmations.mjs [--apply] [--origin https://auth.padiem.net]');
  }
  let secret = process.env.PADIEM_AUTH_ADMIN_SECRET || '';
  if (!secret && process.env.PADIEM_AUTH_ADMIN_SECRET_FILE) secret = readFileSync(process.env.PADIEM_AUTH_ADMIN_SECRET_FILE, 'utf8').trim();
  const result = await emailConfirmationBackfill({ secret, apply, origin });
  console.log(`EMAIL_CONFIRMATION_BACKFILL ok mode=${apply ? 'apply' : 'dry-run'} total=${result.total_accounts} already=${result.already_verified} updated=${result.updated} verified=${result.verified} remaining=${result.remaining}`);
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main().catch(error => {
    console.error(`EMAIL_CONFIRMATION_BACKFILL failed code=${error instanceof Error && /^[a-z0-9_]+$/.test(error.message) ? error.message : 'unknown'}`);
    process.exitCode = 1;
  });
}
