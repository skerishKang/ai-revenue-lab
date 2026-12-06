#!/usr/bin/env node
// Capture the current PITR bookmark to a small, non-customer metadata file.
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
import { captureBookmarkMarker } from './pitr.mjs';
import { restoreOptions } from './backfill-operators.mjs';

async function main() {
  const { origin, file } = restoreOptions(process.argv.slice(2));
  let secret = process.env.PADIEM_AUTH_ADMIN_SECRET || '';
  if (!secret && process.env.PADIEM_AUTH_ADMIN_SECRET_FILE) secret = readFileSync(process.env.PADIEM_AUTH_ADMIN_SECRET_FILE, 'utf8').trim();
  await captureBookmarkMarker({ origin, file, secret });
  console.log('PITR_BOOKMARK_CAPTURE=PASS saved=1 file_mode=0600');
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main().catch(error => { console.error(`PITR_BOOKMARK_CAPTURE failed code=${error instanceof Error && /^[a-z0-9_]+$/.test(error.message) ? error.message : 'unknown'}`); process.exitCode = 1; });
}
