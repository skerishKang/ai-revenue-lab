// #2150: read-only, authenticated state export and narrowly scoped recovery.
// Raw rows never enter application log lines or operator-tool summaries.
export const AUTH_STATE_BACKUP_VERSION = 'padiem-auth-state-backup/v1';
export const AUTH_STATE_ADOPTION_SCOPE = 'email-confirmation-adoption';
export const AUTH_STATE_SINGLETONS = Object.freeze([
  'google-account-registry',
  'google-age-confirmation',
  'password-login-gate',
  'client-assertion-replay',
]);

const encoder = new TextEncoder();
const quoted = name => `"${String(name).replaceAll('"', '""')}"`;
const clone = value => JSON.parse(JSON.stringify(value));
const sessionObjectName = name => AUTH_STATE_SINGLETONS.includes(name) || /^[A-Za-z0-9_-]{43}$/.test(name);

function unsignedBundle(bundle) {
  const value = clone(bundle);
  value.manifest.sha256 = '';
  value.manifest.signature = '';
  return value;
}

async function digest(value) {
  return [...new Uint8Array(await crypto.subtle.digest('SHA-256', encoder.encode(value)))].map(byte => byte.toString(16).padStart(2, '0')).join('');
}

async function hmac(secret, text) {
  const key = await crypto.subtle.importKey('raw', encoder.encode(secret), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  return [...new Uint8Array(await crypto.subtle.sign('HMAC', key, encoder.encode(text)))].map(byte => byte.toString(16).padStart(2, '0')).join('');
}

function tableSchema(sql) {
  return sql.exec("SELECT type,name,sql FROM sqlite_master WHERE type IN ('table','index') AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '\\_\\_cf\\_%' ESCAPE '\\' ORDER BY type,name").toArray();
}

function tableColumns(sql, name) {
  return sql.exec(`PRAGMA table_info(${quoted(name)})`).toArray().map(column => column.name);
}

// All cursors are consumed synchronously in the same transaction. There is no
// await between rows, so another DO request cannot interleave this snapshot.
export function snapshotSql(sql) {
  const schema = tableSchema(sql);
  const tables = {};
  let rows = 0;
  for (const entry of schema.filter(entry => entry.type === 'table')) {
    tables[entry.name] = sql.exec(`SELECT * FROM ${quoted(entry.name)} ORDER BY rowid`).toArray();
    rows += tables[entry.name].length;
  }
  return { schema, tables, table_rows: rows };
}

export async function signAuthStateBackup({ objects, adminSecret, now }) {
  if (!Array.isArray(objects) || !objects.length || !Number.isSafeInteger(now) || typeof adminSecret !== 'string' || adminSecret.length < 32) throw new Error('backup_input_invalid');
  const bundle = {
    version: AUTH_STATE_BACKUP_VERSION,
    scope: AUTH_STATE_ADOPTION_SCOPE,
    created_at: now,
    objects,
    manifest: { object_count: objects.length, table_count: 0, row_count: 0, sha256: '', signature: '' },
  };
  for (const object of objects) {
    if (!object || !sessionObjectName(object.name) || !snapshotShape(object.snapshot)) throw new Error('backup_shape_invalid');
    bundle.manifest.table_count += object.snapshot.schema.filter(entry => entry.type === 'table').length;
    bundle.manifest.row_count += object.snapshot.table_rows;
  }
  const book = unsignedBundle(bundle);
  bundle.manifest.sha256 = await digest(JSON.stringify(book));
  bundle.manifest.signature = await hmac(adminSecret, `padiem-auth-state-backup:v1\0${bundle.manifest.sha256}`);
  return bundle;
}

function snapshotShape(snapshot) {
  return snapshot && Array.isArray(snapshot.schema) && snapshot.schema.every(entry => ['table', 'index'].includes(entry.type) && typeof entry.name === 'string' && typeof entry.sql === 'string' || entry.type === 'table' && entry.sql === null) &&
    snapshot.tables && typeof snapshot.tables === 'object' && !Array.isArray(snapshot.tables) && Number.isSafeInteger(snapshot.table_rows) && snapshot.table_rows >= 0;
}

export async function verifyAuthStateBackup(bundle, adminSecret) {
  if (!bundle || bundle.version !== AUTH_STATE_BACKUP_VERSION || bundle.scope !== AUTH_STATE_ADOPTION_SCOPE ||
      !Number.isSafeInteger(bundle.created_at) || !Array.isArray(bundle.objects) || !bundle.objects.length ||
      !Number.isSafeInteger(bundle.manifest?.object_count) || bundle.manifest.object_count !== bundle.objects.length ||
      !Number.isSafeInteger(bundle.manifest?.table_count) || !Number.isSafeInteger(bundle.manifest?.row_count) ||
      !/^[a-f0-9]{64}$/.test(bundle.manifest?.sha256 ?? '') || !/^[a-f0-9]{64}$/.test(bundle.manifest?.signature ?? '') ||
      typeof adminSecret !== 'string' || adminSecret.length < 32) throw new Error('backup_shape_invalid');
  const expected = unsignedBundle(bundle);
  const sha256 = await digest(JSON.stringify(expected));
  const signed = await hmac(adminSecret, `padiem-auth-state-backup:v1\0${sha256}`);
  if (sha256 !== bundle.manifest.sha256 || signed !== bundle.manifest.signature) throw new Error('backup_signature_invalid');
  let tables = 0, rows = 0;
  for (const object of bundle.objects) {
    if (!sessionObjectName(object.name) || !snapshotShape(object.snapshot) || (object.bookmark !== null && typeof object.bookmark !== 'string')) throw new Error('backup_shape_invalid');
    const names = new Set(object.snapshot.schema.filter(entry => entry.type === 'table').map(entry => entry.name));
    if (names.size !== Object.keys(object.snapshot.tables).length || ![...names].every(name => Object.hasOwn(object.snapshot.tables, name))) throw new Error('backup_shape_invalid');
    let objectRows = 0;
    tables += names.size;
    for (const [name, values] of Object.entries(object.snapshot.tables)) {
      if (!Array.isArray(values)) throw new Error('backup_shape_invalid');
      objectRows += values.length;
    }
    if (objectRows !== object.snapshot.table_rows) throw new Error('backup_shape_invalid');
    rows += objectRows;
  }
  if (tables !== bundle.manifest.table_count || rows !== bundle.manifest.row_count) throw new Error('backup_shape_invalid');
  return { objects: bundle.objects.length, tables, rows, sha256: bundle.manifest.sha256, signature_valid: true };
}

export async function exportAuthStateBundle({ stateFor, adminSecret, now }) {
  const objects = [];
  for (const name of AUTH_STATE_SINGLETONS) {
    const result = await stateFor(name).exportStateBackup({});
    const bookmark = typeof result?.bookmark === 'string' ? result.bookmark : null;
    if (!result?.snapshot) throw new Error('backup_unavailable');
    objects.push({ name, bookmark, snapshot: result.snapshot });
  }
  const sessionObjects = await stateFor('google-account-registry').authSessionObjectIds({});
  if (!Array.isArray(sessionObjects) || sessionObjects.some(name => typeof name !== 'string' || !/^[A-Za-z0-9_-]{43}$/.test(name) || AUTH_STATE_SINGLETONS.includes(name))) throw new Error('backup_unavailable');
  for (const name of [...new Set(sessionObjects)]) {
    const result = await stateFor(name).exportStateBackup({});
    const bookmark = typeof result?.bookmark === 'string' ? result.bookmark : null;
    if (!result?.snapshot) throw new Error('backup_unavailable');
    objects.push({ name, bookmark, snapshot: result.snapshot });
  }
  return signAuthStateBackup({ objects, adminSecret, now });
}

function backupTable(snapshot, name) {
  if (!snapshot.tables[name] || !snapshot.schema.some(entry => entry.type === 'table' && entry.name === name)) throw new Error('backup_shape_invalid');
  return snapshot.tables[name];
}

// The live restoration deliberately does less than PITR. Existing rows must be
// unchanged; only confirmations absent from a verified pre-adoption snapshot
// are removed. If anything else differs, refuse before the first write.
export function restoreEmailConfirmationAdoption(state, bundleObject, { apply = false } = {}) {
  if (!bundleObject || bundleObject.name !== 'google-account-registry') throw new Error('backup_shape_invalid');
  const sourceSql = state.sql;
  const before = new Map(backupTable(bundleObject.snapshot, 'email_confirmations').map(row => [row.fingerprint, row]));
  const current = sourceSql.exec('SELECT * FROM email_confirmations ORDER BY rowid').toArray();
  for (const [fingerprint, row] of before) {
    const present = current.find(candidate => candidate.fingerprint === fingerprint);
    if (present && (present.epoch !== row.epoch || present.confirmed_at !== row.confirmed_at)) return { ok: true, apply, removed: 0, conflict: 1 };
  }
  return state.storage.transactionSync(() => {
    let removed = 0;
    for (const row of current) {
      if (!before.has(row.fingerprint)) {
        if (apply) sourceSql.exec('DELETE FROM email_confirmations WHERE fingerprint=?', row.fingerprint);
        removed++;
      }
    }
    return { ok: true, apply, removed, conflict: 0 };
  });
}

// Full-object restore exists for a quiescent local/staging safety copy, not an
// online endpoint. PITR is preferable in Production because it restores the
// whole SQLite log atomically and also covers transient rows.
export function restoreSnapshotSql(sql, snapshot) {
  if (!snapshotShape(snapshot)) throw new Error('backup_shape_invalid');
  const currentSchema = tableSchema(sql);
  const currentSignature = JSON.stringify(currentSchema);
  const backupSignature = JSON.stringify(snapshot.schema);
  if (currentSignature !== backupSignature) throw new Error('backup_schema_changed');
  for (const entry of snapshot.schema.filter(entry => entry.type === 'table')) {
    const columns = tableColumns(sql, entry.name);
    const rows = snapshot.tables[entry.name];
    for (const row of rows) if (JSON.stringify(Object.keys(row)) !== JSON.stringify(columns)) throw new Error('backup_shape_invalid');
  }
  const count = snapshot.table_rows;
  for (const entry of currentSchema.filter(entry => entry.type === 'table')) sql.exec(`DELETE FROM ${quoted(entry.name)}`);
  for (const entry of snapshot.schema.filter(entry => entry.type === 'table')) {
    const columns = tableColumns(sql, entry.name);
    for (const row of snapshot.tables[entry.name]) {
      const placeholders = columns.map(() => '?').join(',');
      const values = columns.map(column => row[column]);
      sql.exec(`INSERT INTO ${quoted(entry.name)}(${columns.map(quoted).join(',')}) VALUES(${placeholders})`, ...values);
    }
  }
  if (JSON.stringify(snapshotSql(sql)) !== JSON.stringify(snapshot)) throw new Error('backup_restore_mismatch');
  return { tables: snapshot.schema.filter(entry => entry.type === 'table').length, rows: count };
}
