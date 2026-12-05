#!/usr/bin/env node
// Immediate pre-adoption recovery. Default compares without writing.
// --apply removes only confirmations absent from the verified backup.
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
import { restoreEmailConfirmationAdoption } from './auth-state-backup.mjs';

export function restoreOptions(args) {
  let origin = 'https://auth.padiem.net', file = null, apply = false;
  for (let index = 0; index < args.length; index++) {
    if (args[index] === '--origin') origin = args[++index] || '';
    else if (args[index] === '--file') file = args[++index] || null;
    else if (args[index] === '--apply') apply = true;
    else throw new Error('invalid_arguments');
  }
  if (!file) throw new Error('backup_target_required');
  return { origin, file, apply };
}

async function main() {
  const { origin, file, apply } = restoreOptions(process.argv.slice(2));
  let secret = process.env.PADIEM_AUTH_ADMIN_SECRET || '';
  if (!secret && process.env.PADIEM_AUTH_ADMIN_SECRET_FILE) secret = readFileSync(process.env.PADIEM_AUTH_ADMIN_SECRET_FILE, 'utf8').trim();
  const result = await restoreEmailConfirmationAdoption({ secret, origin, file, apply });
  console.log(`AUTH_STATE_RESTORE ok apply=${result.apply ? 1 : 0} removed=${result.removed} conflict=${result.conflict}`);
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main().catch(error => { console.error(`AUTH_STATE_RESTORE failed code=${error instanceof Error && /^[a-z0-9_]+$/.test(error.message) ? error.message : 'unknown'}`); process.exitCode = 1; });
}
