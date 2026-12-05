#!/usr/bin/env node
// Fetch an authenticated auth-state backup. Default is summary-only/dry-run.
// --save <file> is the only mode that writes a raw bundle (parent 0700/file 0600).
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
import { fetchAuthStateBackup } from './auth-state-backup.mjs';

export function backupOptions(args) {
  let origin = 'https://auth.padiem.net', target = null;
  for (let index = 0; index < args.length; index++) {
    if (args[index] === '--origin') origin = args[++index] || '';
    else if (args[index] === '--save') target = args[++index] || null;
    else throw new Error('invalid_arguments');
  }
  return { origin, target };
}

async function main() {
  const { origin, target } = backupOptions(process.argv.slice(2));
  let secret = process.env.PADIEM_AUTH_ADMIN_SECRET || '';
  if (!secret && process.env.PADIEM_AUTH_ADMIN_SECRET_FILE) secret = readFileSync(process.env.PADIEM_AUTH_ADMIN_SECRET_FILE, 'utf8').trim();
  const result = await fetchAuthStateBackup({ secret, origin, target });
  console.log(`AUTH_STATE_BACKUP ok objects=${result.objects} tables=${result.tables} rows=${result.rows} bytes=${result.bytes} sha256=${result.sha256} signature_valid=${result.signature_valid} saved=${result.saved ? 1 : 0} file_mode=${result.file_mode ?? 'not_saved'}`);
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main().catch(error => { console.error(`AUTH_STATE_BACKUP failed code=${error instanceof Error && /^[a-z0-9_]+$/.test(error.message) ? error.message : 'unknown'}`); process.exitCode = 1; });
}
