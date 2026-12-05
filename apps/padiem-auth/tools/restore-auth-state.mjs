#!/usr/bin/env node
// Immediate adoption rollback (marker-limited) or full PITR restore with --pitr.
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
import { pitrRestore, rollbackConfirmationAdoption } from './pitr.mjs';
import { restoreOptions } from './backfill-operators.mjs';

async function main() {
  const { origin, file, apply, fullPitr } = restoreOptions(process.argv.slice(2));
  let secret = process.env.PADIEM_AUTH_ADMIN_SECRET || '';
  if (!secret && process.env.PADIEM_AUTH_ADMIN_SECRET_FILE) secret = readFileSync(process.env.PADIEM_AUTH_ADMIN_SECRET_FILE, 'utf8').trim();
  try {
    if (fullPitr && !apply) {
      const result = await pitrRestore({ origin, file, secret });
      console.log(`PITR_RESTORE_DRY_RUN=PASS marker_valid=${result.marker_valid ? 1 : 0}`);
    } else if (fullPitr) {
      const result = await pitrRestore({ origin, file, secret, apply: true });
      console.log(`PITR_RESTORE_REQUEST=RESPONSE_RECEIVED restart_required=${result.restart_required ? 1 : 0}`);
    } else {
      const result = await rollbackConfirmationAdoption({ origin, file, secret, apply });
      console.log(`CONFIRMATION_ADOPTION_ROLLBACK ok apply=${result.apply ? 1 : 0} removed=${result.removed} conflict=${result.conflict}`);
    }
  } catch (error) {
    if (fullPitr && apply && error instanceof Error && /^admin_call_failed_status_503$/.test(error.message)) {
      console.log('PITR_RESTORE_REQUEST=RESET observe_new_session=1');
    } else throw error;
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main().catch(error => { console.error(`AUTH_STATE_RESTORE failed code=${error instanceof Error && /^[a-z0-9_]+$/.test(error.message) ? error.message : 'unknown'}`); process.exitCode = 1; });
}
