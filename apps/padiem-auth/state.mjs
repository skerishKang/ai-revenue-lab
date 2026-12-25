// Storage primitive only. Callers must authenticate the client and hash tokens first.
// One Durable Object per session serializes code consumption and refresh rotation.
import { validConfirmationRunId, validPitrBookmark } from './pitr-backup.mjs';

export class AuthState {
  constructor(state, { lazySchema = false } = {}) {
    this.storage = state.storage;
    this.sql = this.storage.sql;
    this._schemaGroups = new Set();
    if (!lazySchema) this._initializeFullSchema();
  }

  _initializeFullSchema() {
    this.sql.exec('CREATE TABLE IF NOT EXISTS blocked_accounts (account_id TEXT PRIMARY KEY)');
    this.sql.exec(`CREATE TABLE IF NOT EXISTS google_accounts (
      fingerprint TEXT PRIMARY KEY, account_id TEXT NOT NULL UNIQUE,
      state TEXT NOT NULL CHECK(state IN ('active','blocked'))
    )`);
    try { this.sql.exec('ALTER TABLE google_accounts ADD COLUMN account_created_at INTEGER'); } catch { /* column already exists */ }
    // #7818: the epoch second the member confirmed they are 14 or older.
    try { this.sql.exec('ALTER TABLE google_accounts ADD COLUMN age_confirmed_at INTEGER'); } catch { /* column already exists */ }
    this.sql.exec(`CREATE TABLE IF NOT EXISTS client_assertions (jti TEXT PRIMARY KEY, expires INTEGER NOT NULL)`);
    this.sql.exec(`CREATE TABLE IF NOT EXISTS login_requests (
      state_digest TEXT PRIMARY KEY, browser_digest TEXT NOT NULL, client TEXT NOT NULL,
      redirect TEXT NOT NULL, service_state TEXT NOT NULL, service_challenge TEXT NOT NULL,
      google_nonce TEXT NOT NULL, google_verifier TEXT NOT NULL, expires INTEGER NOT NULL,
      consumed INTEGER NOT NULL DEFAULT 0
    )`);
    try { this.sql.exec('ALTER TABLE login_requests ADD COLUMN lt_theme TEXT'); } catch { /* column already exists */ }
    try { this.sql.exec('ALTER TABLE login_requests ADD COLUMN lt_lang TEXT'); } catch { /* column already exists */ }
    try { this.sql.exec('ALTER TABLE login_requests ADD COLUMN lt_variant TEXT'); } catch { /* column already exists */ }
    // #7818 PR 2: a verified external identity waits here server-side while the
    // visitor confirms 14-or-older. The browser holds only an opaque handle.
    this.sql.exec(`CREATE TABLE IF NOT EXISTS age_confirmations (
      handle_digest TEXT PRIMARY KEY, browser_digest TEXT NOT NULL,
      payload TEXT NOT NULL, expires INTEGER NOT NULL
    )`);
    // A confirmed gate keeps its row for the code's lifetime with the final
    // redirect, so a second submit of the same form (double click, resend)
    // lands on the same place instead of an error.
    try { this.sql.exec('ALTER TABLE age_confirmations ADD COLUMN claimed INTEGER NOT NULL DEFAULT 0'); } catch { /* column already exists */ }
    try { this.sql.exec('ALTER TABLE age_confirmations ADD COLUMN result TEXT'); } catch { /* column already exists */ }
    this.sql.exec(`CREATE TABLE IF NOT EXISTS password_attempts (
      state_digest TEXT PRIMARY KEY, attempts INTEGER NOT NULL, expires INTEGER NOT NULL
    )`);
    this.sql.exec(`CREATE TABLE IF NOT EXISTS codes (
      digest TEXT PRIMARY KEY, client TEXT NOT NULL, redirect TEXT NOT NULL,
      challenge TEXT NOT NULL, subject TEXT NOT NULL, account_id TEXT NOT NULL, expires INTEGER NOT NULL, consumed INTEGER NOT NULL DEFAULT 0, amr TEXT
    )`);
    this.sql.exec('CREATE TABLE IF NOT EXISTS code_profiles (digest TEXT PRIMARY KEY, ciphertext TEXT NOT NULL, expires INTEGER NOT NULL)');
    this.sql.exec(`CREATE TABLE IF NOT EXISTS sessions (
      id TEXT PRIMARY KEY, client TEXT NOT NULL, subject TEXT NOT NULL, account_id TEXT NOT NULL,
      expires INTEGER NOT NULL, revoked INTEGER NOT NULL DEFAULT 0, amr TEXT
    )`);
    try { this.sql.exec('ALTER TABLE codes ADD COLUMN amr TEXT'); } catch { /* column already exists */ }
    try { this.sql.exec('ALTER TABLE sessions ADD COLUMN amr TEXT'); } catch { /* column already exists */ }
    this.sql.exec(`CREATE TABLE IF NOT EXISTS refresh_tokens (
      digest TEXT PRIMARY KEY, session_id TEXT NOT NULL, used INTEGER NOT NULL DEFAULT 0,
      grace_until INTEGER, grace_result TEXT, successor TEXT
    )`);
    this.sql.exec(`CREATE TABLE IF NOT EXISTS auth_session_index (
      account_id TEXT NOT NULL, object_id TEXT NOT NULL, session_id TEXT NOT NULL,
      expires INTEGER NOT NULL, PRIMARY KEY(account_id, object_id, session_id)
    )`);
    this.sql.exec(`CREATE TABLE IF NOT EXISTS account_deletion_locks (
      account_id TEXT PRIMARY KEY, lock_token TEXT NOT NULL, expires INTEGER NOT NULL
    )`);
    this.sql.exec(`CREATE TABLE IF NOT EXISTS account_deletion_audit (
      account_id_hash TEXT PRIMARY KEY, deleted_at INTEGER NOT NULL
    )`);
    this.sql.exec(`CREATE TABLE IF NOT EXISTS identity_deletion_tombstone (
      fingerprint TEXT PRIMARY KEY, deleted_at INTEGER NOT NULL
    )`);
    this.sql.exec(`CREATE TABLE IF NOT EXISTS account_chat_users (
      account_id TEXT NOT NULL, product_user_id TEXT NOT NULL,
      PRIMARY KEY(account_id, product_user_id)
    )`);
    this.sql.exec(`CREATE TABLE IF NOT EXISTS pending_chat_account_deletions (
      product_user_id TEXT PRIMARY KEY, account_id_hash TEXT NOT NULL, deleted_at INTEGER NOT NULL
    )`);
    // #7551: which Chat password credential an email identity was linked
    // with. The credential's creation time survives password change/reset and
    // changes on ordinary credential recreation. Mailbox-proven recovery may
    // restore this logical epoch; a different one has not proven ownership.
    this.sql.exec(`CREATE TABLE IF NOT EXISTS password_credential_epochs (
      fingerprint TEXT PRIMARY KEY, epoch TEXT NOT NULL
    )`);
    // #7679: the optional "is this address yours" mail. A link is kept as a
    // digest and works once. A confirmation belongs to the credential the
    // account was linked with and goes away with the account.
    this.sql.exec(`CREATE TABLE IF NOT EXISTS email_confirmation_tokens (
      token_digest TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, epoch TEXT NOT NULL, expires INTEGER NOT NULL
    )`);
    try { this.sql.exec('ALTER TABLE email_confirmation_tokens ADD COLUMN redirect_uri TEXT'); } catch { /* column already exists */ }
    this.sql.exec(`CREATE TABLE IF NOT EXISTS email_confirmations (
      fingerprint TEXT PRIMARY KEY, epoch TEXT NOT NULL, confirmed_at INTEGER NOT NULL
    )`);
    try { this.sql.exec('ALTER TABLE email_confirmations ADD COLUMN adoption_id TEXT'); } catch { /* column already exists */ }
    this.sql.exec(`CREATE TABLE IF NOT EXISTS email_confirmation_budget (
      scope TEXT NOT NULL, bucket INTEGER NOT NULL, used INTEGER NOT NULL, PRIMARY KEY(scope, bucket)
    )`);
    // #7789: the per-address day budget of failed logins. One row per
    // (address, day); a successful login never charges it.
    this.sql.exec(`CREATE TABLE IF NOT EXISTS login_failure_budget (
      source TEXT NOT NULL, day INTEGER NOT NULL, used INTEGER NOT NULL, PRIMARY KEY(source, day)
    )`);
    this._schemaGroups.add("full");
  }

  // A fresh short-lived login Durable Object does not need the entire account
  // registry, recovery and gate schema. Preserve existing persisted table shapes.
  _ensureSchemaFor(action) {
    if (this._schemaGroups.has('full')) return;
    const login = new Set(['createLogin','consumeLogin','beginPasswordAttempt',
      'createCode','exchangeCode','inspectRefresh','rotate','revoke','forceRevokeForAccountDeletion']);
    const age = new Set(['createAgeConfirmation','readAgeConfirmation','claimAgeConfirmation',
      'releaseAgeConfirmation','recordAgeConfirmationResult','readAgeConfirmationResult','consumeAgeConfirmation']);
    let group = 'full';
    if (login.has(action)) group = 'login';
    else if (action === 'claimAssertion') group = 'assertions';
    else if (action === 'loginFailureBudget' || action === 'resetLoginFailureBudget') group = 'failureBudget';
    else if (age.has(action)) group = 'age';
    if (this._schemaGroups.has(group)) return;
    if (group === 'full') {
      this._initializeFullSchema();
    } else if (group === 'login') {
      this.sql.exec('CREATE TABLE IF NOT EXISTS login_requests (state_digest TEXT PRIMARY KEY, browser_digest TEXT NOT NULL, client TEXT NOT NULL, redirect TEXT NOT NULL, service_state TEXT NOT NULL, service_challenge TEXT NOT NULL, google_nonce TEXT NOT NULL, google_verifier TEXT NOT NULL, expires INTEGER NOT NULL, consumed INTEGER NOT NULL DEFAULT 0)');
      try { this.sql.exec('ALTER TABLE login_requests ADD COLUMN lt_theme TEXT'); } catch { /* already migrated */ }
      try { this.sql.exec('ALTER TABLE login_requests ADD COLUMN lt_lang TEXT'); } catch { /* already migrated */ }
      try { this.sql.exec('ALTER TABLE login_requests ADD COLUMN lt_variant TEXT'); } catch { /* already migrated */ }
      this.sql.exec('CREATE TABLE IF NOT EXISTS password_attempts (state_digest TEXT PRIMARY KEY, attempts INTEGER NOT NULL, expires INTEGER NOT NULL)');
      this.sql.exec('CREATE TABLE IF NOT EXISTS codes (digest TEXT PRIMARY KEY, client TEXT NOT NULL, redirect TEXT NOT NULL, challenge TEXT NOT NULL, subject TEXT NOT NULL, account_id TEXT NOT NULL, expires INTEGER NOT NULL, consumed INTEGER NOT NULL DEFAULT 0, amr TEXT)');
      this.sql.exec('CREATE TABLE IF NOT EXISTS code_profiles (digest TEXT PRIMARY KEY, ciphertext TEXT NOT NULL, expires INTEGER NOT NULL)');
      this.sql.exec('CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, client TEXT NOT NULL, subject TEXT NOT NULL, account_id TEXT NOT NULL, expires INTEGER NOT NULL, revoked INTEGER NOT NULL DEFAULT 0, amr TEXT)');
      this.sql.exec('CREATE TABLE IF NOT EXISTS refresh_tokens (digest TEXT PRIMARY KEY, session_id TEXT NOT NULL, used INTEGER NOT NULL DEFAULT 0, grace_until INTEGER, grace_result TEXT, successor TEXT)');
      try { this.sql.exec('ALTER TABLE codes ADD COLUMN amr TEXT'); } catch { /* already migrated */ }
      try { this.sql.exec('ALTER TABLE sessions ADD COLUMN amr TEXT'); } catch { /* already migrated */ }
    } else if (group === 'assertions') {
      this.sql.exec('CREATE TABLE IF NOT EXISTS client_assertions (jti TEXT PRIMARY KEY, expires INTEGER NOT NULL)');
    } else if (group === 'failureBudget') {
      this.sql.exec('CREATE TABLE IF NOT EXISTS login_failure_budget (source TEXT NOT NULL, day INTEGER NOT NULL, used INTEGER NOT NULL, PRIMARY KEY(source, day))');
    } else if (group === 'age') {
      this.sql.exec('CREATE TABLE IF NOT EXISTS age_confirmations (handle_digest TEXT PRIMARY KEY, browser_digest TEXT NOT NULL, payload TEXT NOT NULL, expires INTEGER NOT NULL)');
      try { this.sql.exec('ALTER TABLE age_confirmations ADD COLUMN claimed INTEGER NOT NULL DEFAULT 0'); } catch { /* already migrated */ }
      try { this.sql.exec('ALTER TABLE age_confirmations ADD COLUMN result TEXT'); } catch { /* already migrated */ }
    }
    this._schemaGroups.add(group);
  }

  // Whether the address of this password account was confirmed by its mail
  // link (#7679). Only the credential the account was linked with counts.
  passwordEmailConfirmed({ fingerprint, epoch }) {
    if (typeof fingerprint !== 'string' || typeof epoch !== 'string' || !epoch) return false;
    return this.sql.exec('SELECT fingerprint FROM email_confirmations WHERE fingerprint=? AND epoch=?', fingerprint, epoch).toArray().length === 1;
  }

  // Admits one confirmation mail: a live account linked with this credential,
  // not confirmed yet, inside the hourly budget of its source and the daily
  // budget of the whole service. A refused mail costs nothing.
  reserveEmailConfirmation({ fingerprint, epoch, sourceDigest, now, sourceHourly = 3, globalDaily = 500 }) {
    if (typeof fingerprint !== 'string' || typeof epoch !== 'string' || !epoch ||
        typeof sourceDigest !== 'string' || !/^[A-Za-z0-9_-]{43}$/.test(sourceDigest) || !Number.isSafeInteger(now)) return false;
    return this.storage.transactionSync(() => {
      const account = this.accountByFingerprint(fingerprint);
      if (!account || account.state !== 'active' || this.identityIsDeleted({ fingerprint }) ||
          this.passwordCredentialEpoch({ fingerprint }) !== epoch || this.passwordEmailConfirmed({ fingerprint, epoch })) return false;
      const hour = Math.floor(now / 3600), day = Math.floor(now / 86400);
      this.sql.exec("DELETE FROM email_confirmation_budget WHERE (scope='all' AND bucket<?) OR (scope<>'all' AND bucket<?)", day, hour);
      const used = (scope, bucket) => this.sql.exec('SELECT used FROM email_confirmation_budget WHERE scope=? AND bucket=?', scope, bucket).toArray()[0]?.used ?? 0;
      if (used(sourceDigest, hour) >= sourceHourly || used('all', day) >= globalDaily) return false;
      for (const [scope, bucket] of [[sourceDigest, hour], ['all', day]]) {
        this.sql.exec('INSERT INTO email_confirmation_budget(scope,bucket,used) VALUES(?,?,1) ON CONFLICT(scope,bucket) DO UPDATE SET used=used+1', scope, bucket);
      }
      return true;
    });
  }

  // Keeps the digest of the one link that was mailed; an older link for the
  // same account stops working.
  recordEmailConfirmationToken({ fingerprint, epoch, tokenDigest, expires, now, redirectUri = null }) {
    if (typeof fingerprint !== 'string' || typeof epoch !== 'string' || !epoch || !/^[a-f0-9]{64}$/.test(tokenDigest ?? '') ||
        !Number.isSafeInteger(expires) || !Number.isSafeInteger(now) || expires <= now ||
        !(redirectUri === null || (typeof redirectUri === 'string' && /^https:\/\//.test(redirectUri)))) return false;
    return this.storage.transactionSync(() => {
      this.sql.exec('DELETE FROM email_confirmation_tokens WHERE expires<=? OR fingerprint=?', now, fingerprint);
      this.sql.exec('INSERT INTO email_confirmation_tokens(token_digest,fingerprint,epoch,expires,redirect_uri) VALUES(?,?,?,?,?) ON CONFLICT(token_digest) DO NOTHING', tokenDigest, fingerprint, epoch, expires, redirectUri);
      return true;
    });
  }

  // Single use: the link is removed whether or not it still names a live
  // account, and every refusal is the same answer.
  completeEmailConfirmation({ tokenDigest, now }) {
    if (!/^[a-f0-9]{64}$/.test(tokenDigest ?? '') || !Number.isSafeInteger(now)) return false;
    return this.storage.transactionSync(() => {
      const row = this.sql.exec('DELETE FROM email_confirmation_tokens WHERE token_digest=? AND expires>? RETURNING fingerprint,epoch,redirect_uri', tokenDigest, now).toArray()[0];
      if (!row) return false;
      const account = this.accountByFingerprint(row.fingerprint);
      if (!account || account.state !== 'active' || this.identityIsDeleted({ fingerprint: row.fingerprint }) ||
          this.passwordCredentialEpoch({ fingerprint: row.fingerprint }) !== row.epoch) return false;
      this.sql.exec('INSERT INTO email_confirmations(fingerprint,epoch,confirmed_at) VALUES(?,?,?) ON CONFLICT(fingerprint) DO UPDATE SET epoch=excluded.epoch,confirmed_at=excluded.confirmed_at', row.fingerprint, row.epoch, now);
      return { confirmed: true, redirect_uri: row.redirect_uri || null };
    });
  }

  // A live, non-admin Chat persona key has just been re-checked over the signed
  // server RPC. Attach the password fingerprint to the ONE common account that
  // already maps this product user, bind its credential epoch first, then make
  // the confirmation idempotent. An existing row and its timestamp never move.
  confirmPersonaKeyEmail({ productUserId, fingerprint, credentialEpoch, now }) {
    if (!/^usr_[0-9a-f]{32}$/.test(productUserId ?? '') || !/^[A-Za-z0-9_-]{43}$/.test(fingerprint ?? '') ||
        !/^[0-9][0-9T:.+\-Z]{9,39}$/.test(credentialEpoch ?? '') || !Number.isSafeInteger(now)) return null;
    return this.storage.transactionSync(() => {
      const mappings = this.sql.exec(
        'SELECT DISTINCT g.account_id FROM google_accounts g JOIN account_chat_users c ON c.account_id=g.account_id ' +
        'WHERE c.product_user_id=? AND g.state=?', productUserId, 'active').toArray();
      if (mappings.length !== 1 || this.identityIsDeleted({ fingerprint })) return null;
      const accountId = mappings[0].account_id;
      if (this.sql.exec('SELECT account_id FROM blocked_accounts WHERE account_id=?', accountId).toArray().length ||
          this.sql.exec('SELECT account_id FROM account_deletion_locks WHERE account_id=? AND expires>?', accountId, now).toArray().length) return null;
      const existing = this.accountByFingerprint(fingerprint);
      if (existing && (existing.account_id !== accountId || existing.state !== 'active')) return null;
      this.sql.exec("INSERT INTO google_accounts(fingerprint,account_id,state) VALUES(?,?,'active') ON CONFLICT(fingerprint) DO NOTHING", fingerprint, accountId);
      this.sql.exec('INSERT INTO account_chat_users(account_id,product_user_id) VALUES(?,?) ON CONFLICT DO NOTHING', accountId, productUserId);
      const knownEpoch = this.passwordCredentialEpoch({ fingerprint });
      if (knownEpoch !== null && knownEpoch !== credentialEpoch) return null;
      this.recordPasswordCredentialEpoch({ fingerprint, epoch: credentialEpoch });
      const before = this.sql.exec('SELECT confirmed_at FROM email_confirmations WHERE fingerprint=?', fingerprint).toArray()[0];
      this.sql.exec('INSERT INTO email_confirmations(fingerprint,epoch,confirmed_at) VALUES(?,?,?) ON CONFLICT(fingerprint) DO NOTHING',
        fingerprint, credentialEpoch, now);
      return { ok: true, updated: before ? 0 : 1 };
    });
  }

  // One operator-controlled adoption of existing accounts. Dry-run is the
  // default; only apply=true inserts and only for rows not already confirmed.
  // Password confirmations use their current credential epoch. A Google-only
  // historical identity has no password epoch and intentionally gets ''.
  emailConfirmationBackfill({ apply = false, now, pitrBookmark = null, confirmationRunId = null }) {
    if (apply !== false && apply !== true || !Number.isSafeInteger(now) ||
        apply && (!validPitrBookmark(pitrBookmark) || !validConfirmationRunId(confirmationRunId))) return null;
    return this.storage.transactionSync(() => {
      const count = sql => this.sql.exec(sql).toArray()[0].count;
      const before = {
        total_accounts: count('SELECT COUNT(*) AS count FROM google_accounts'),
        already_verified: count('SELECT COUNT(*) AS count FROM email_confirmations WHERE fingerprint IN (SELECT fingerprint FROM google_accounts)'),
      };
      if (apply) this.sql.exec(`INSERT INTO email_confirmations(fingerprint,epoch,confirmed_at,adoption_id)
        SELECT a.fingerprint,COALESCE(e.epoch,''),?,? FROM google_accounts a
        LEFT JOIN password_credential_epochs e ON e.fingerprint=a.fingerprint
        WHERE NOT EXISTS (SELECT 1 FROM email_confirmations c WHERE c.fingerprint=a.fingerprint)`, now, confirmationRunId);
      const verifiedAfter = count('SELECT COUNT(*) AS count FROM email_confirmations WHERE fingerprint IN (SELECT fingerprint FROM google_accounts)');
      return { ok: true, apply, ...before, updated: verifiedAfter - before.already_verified,
        verified: verifiedAfter, remaining: before.total_accounts - verifiedAfter, confirmation_run_id: confirmationRunId, confirmed_at: now };
    });
  }

  passwordCredentialEpoch({ fingerprint }) {
    return this.sql.exec('SELECT epoch FROM password_credential_epochs WHERE fingerprint=?', fingerprint).toArray()[0]?.epoch ?? null;
  }

  passwordRecoveryAccount({ fingerprint, now }) {
    if (this.identityIsDeleted({ fingerprint })) return null;
    const account = this.accountByFingerprint(fingerprint);
    const epoch = this.passwordCredentialEpoch({ fingerprint });
    if (!account || account.state !== 'active' || !epoch) return null;
    if (this.sql.exec('SELECT account_id FROM blocked_accounts WHERE account_id=?', account.account_id).toArray().length ||
        this.sql.exec('SELECT account_id FROM account_deletion_locks WHERE account_id=? AND expires>?', account.account_id, now).toArray().length) return null;
    return { account_id: account.account_id, credential_epoch: epoch };
  }

  // Whether a password sign-in with this credential may be bound to the
  // account the email fingerprint already maps to (#7551).
  //  - signup: never onto a live account; the credential was just created, so
  //    nothing proves the person owns that account.
  //  - login: only with the credential the account was linked with.
  passwordBindingRefused({ fingerprint, epoch, register = false }) {
    const current = this.accountByFingerprint(fingerprint);
    if (!current) return false;
    if (register) return true;
    const known = this.passwordCredentialEpoch({ fingerprint });
    return known !== null && known !== epoch;
  }

  recordPasswordCredentialEpoch({ fingerprint, epoch }) {
    if (typeof fingerprint !== 'string' || typeof epoch !== 'string' || !epoch) return false;
    this.sql.exec(
      'INSERT INTO password_credential_epochs(fingerprint,epoch) VALUES(?,?) ON CONFLICT(fingerprint) DO NOTHING',
      fingerprint, epoch,
    );
    return true;
  }

  accountByFingerprint(fingerprint) {
    return this.sql.exec('SELECT account_id,state FROM google_accounts WHERE fingerprint=?', fingerprint).toArray()[0] || null;
  }

  accountById(accountId) {
    return this.sql.exec('SELECT account_id,state FROM google_accounts WHERE account_id=?', accountId).toArray()[0] || null;
  }

  accountCreatedAt({ accountId }) {
    if (typeof accountId !== 'string') return null;
    return this.sql.exec('SELECT account_created_at FROM google_accounts WHERE account_id=?', accountId).toArray()[0] || null;
  }

  // #7818: null until the member confirms they are 14 or older at signup.
  ageConfirmedAt({ fingerprint = null, accountId = null } = {}) {
    if (typeof fingerprint === 'string') return this.sql.exec('SELECT age_confirmed_at FROM google_accounts WHERE fingerprint=?', fingerprint).toArray()[0]?.age_confirmed_at ?? null;
    if (typeof accountId === 'string') return this.sql.exec('SELECT age_confirmed_at FROM google_accounts WHERE account_id=?', accountId).toArray()[0]?.age_confirmed_at ?? null;
    return null;
  }

  putAccount({ fingerprint, accountId, accountCreatedAt = null, ageConfirmedAt = null, productUserId, now = Math.floor(Date.now() / 1000) }) {
    if (accountCreatedAt !== null && (!Number.isSafeInteger(accountCreatedAt) || accountCreatedAt < 0)) throw new Error('invalid_account_created_at');
    // #7818: first confirmation wins, like account_created_at above.
    if (ageConfirmedAt !== null && (!Number.isSafeInteger(ageConfirmedAt) || ageConfirmedAt < 0)) throw new Error('invalid_age_confirmed_at');
    return this.storage.transactionSync(() => {
      if (this.sql.exec('SELECT account_id FROM account_deletion_locks WHERE account_id=? AND expires>?', accountId, now).toArray().length) throw new Error('account_deletion_in_progress');
      if (this.sql.exec('SELECT account_id FROM blocked_accounts WHERE account_id=?', accountId).toArray().length) throw new Error('account_blocked');
      this.sql.exec("INSERT INTO google_accounts(fingerprint,account_id,state,account_created_at,age_confirmed_at) VALUES(?,?,'active',?,?) ON CONFLICT(fingerprint) DO NOTHING", fingerprint, accountId, accountCreatedAt, ageConfirmedAt);
      if (accountCreatedAt !== null) this.sql.exec('UPDATE google_accounts SET account_created_at=? WHERE fingerprint=? AND account_created_at IS NULL', accountCreatedAt, fingerprint);
      if (ageConfirmedAt !== null) this.sql.exec('UPDATE google_accounts SET age_confirmed_at=? WHERE fingerprint=? AND age_confirmed_at IS NULL', ageConfirmedAt, fingerprint);
      const record = this.accountByFingerprint(fingerprint);
      if (!record || record.account_id !== accountId || record.state !== 'active') throw new Error('identity_conflict');
      if (typeof productUserId === 'string' && /^usr_[A-Za-z0-9_-]{1,79}$/.test(productUserId)) {
        this.sql.exec('INSERT INTO account_chat_users(account_id,product_user_id) VALUES(?,?) ON CONFLICT DO NOTHING', accountId, productUserId);
      }
      return record;
    });
  }

  recordAccountChatUsers({ accountId, productUserIds }) {
    if (typeof accountId !== 'string' || !Array.isArray(productUserIds)) return 0;
    return this.storage.transactionSync(() => {
      let recorded = 0;
      for (const productUserId of productUserIds) {
        if (typeof productUserId === 'string' && /^usr_[A-Za-z0-9_-]{1,79}$/.test(productUserId)) {
          this.sql.exec('INSERT INTO account_chat_users(account_id,product_user_id) VALUES(?,?) ON CONFLICT DO NOTHING', accountId, productUserId);
          recorded++;
        }
      }
      return recorded;
    });
  }

  // #7078: password change/reset revokes the user's padiem-auth sessions.
  // account_chat_users is the only product-user -> canonical-account map here,
  // so a user with no shared login yet simply has nothing to revoke.
  accountIdsForChatUser({ productUserId }) {
    if (typeof productUserId !== 'string' || !/^usr_[A-Za-z0-9_-]{1,79}$/.test(productUserId)) return [];
    return this.sql.exec(
      'SELECT DISTINCT account_id FROM account_chat_users WHERE product_user_id=? ORDER BY account_id',
      productUserId,
    ).toArray().map((row) => row.account_id);
  }

  // A deleted identity must not be re-created by an automatic login. The
  // tombstone is keyed by the provider fingerprint (email/Google subject hash)
  // and is removed only by an explicit sign-up.
  identityIsDeleted({ fingerprint }) {
    return this.sql.exec('SELECT fingerprint FROM identity_deletion_tombstone WHERE fingerprint=?', fingerprint).toArray().length === 1;
  }

  clearIdentityDeletion({ fingerprint }) {
    this.sql.exec('DELETE FROM identity_deletion_tombstone WHERE fingerprint=?', fingerprint);
    return true;
  }

  pendingChatAccountDeletions({ accountIdHash } = {}) {
    if (typeof accountIdHash === 'string' && accountIdHash) {
      return this.sql.exec(
        'SELECT product_user_id FROM pending_chat_account_deletions WHERE account_id_hash=? ORDER BY product_user_id',
        accountIdHash
      ).toArray().map(row => row.product_user_id);
    }
    return this.sql.exec(
      'SELECT product_user_id FROM pending_chat_account_deletions ORDER BY deleted_at, product_user_id'
    ).toArray().map(row => row.product_user_id);
  }

  completeChatAccountDeletion({ productUserId }) {
    return this.sql.exec(
      'DELETE FROM pending_chat_account_deletions WHERE product_user_id=? RETURNING product_user_id',
      productUserId
    ).toArray().length === 1;
  }

  setAccountStatus({ accountId, blocked }) {
    if (!blocked) throw new Error('unblock is not implemented');
    return this.storage.transactionSync(() => {
      this.sql.exec('INSERT INTO blocked_accounts(account_id) VALUES(?) ON CONFLICT DO NOTHING', accountId);
      this.sql.exec("UPDATE google_accounts SET state='blocked' WHERE account_id=?", accountId);
      return true;
    });
  }

  claimAssertion({ key, expires, now }) {
    return this.storage.transactionSync(() => {
      this.sql.exec('DELETE FROM client_assertions WHERE expires<=?', now);
      const rows = this.sql.exec('INSERT INTO client_assertions(jti,expires) VALUES(?,?) ON CONFLICT DO NOTHING RETURNING jti', key, expires).toArray();
      return rows.length === 1;
    });
  }

  // #7789: the day count of failed logins from one address. `charge` records
  // one failure and returns the day count; without it the call only reads the
  // count, so the login POST refuses an address whose day count already
  // passed the limit without charging the refused attempt itself.
  loginFailureBudget({ source, day, charge = false }) {
    if (typeof source !== 'string' || !source.length || !Number.isSafeInteger(day)) return null;
    return this.storage.transactionSync(() => {
      this.sql.exec('DELETE FROM login_failure_budget WHERE day<?', day);
      if (charge) this.sql.exec('INSERT INTO login_failure_budget(source,day,used) VALUES(?,?,1) ON CONFLICT(source,day) DO UPDATE SET used=used+1', source, day);
      return this.sql.exec('SELECT used FROM login_failure_budget WHERE source=? AND day=?', source, day).toArray()[0]?.used ?? 0;
    });
  }

  // Operator reset of one address's day count (owner decision 2026-11-24):
  // our own office address can trip the limit while we develop, and waiting
  // for the next UTC day blocks real logins from that address. Only the given
  // address and day are cleared; the limit itself is unchanged. Returns the
  // count that was cleared.
  resetLoginFailureBudget({ source, day }) {
    if (typeof source !== 'string' || !source.length || !Number.isSafeInteger(day)) return null;
    return this.storage.transactionSync(() => {
      const previous = this.sql.exec('SELECT used FROM login_failure_budget WHERE source=? AND day=?', source, day).toArray()[0]?.used ?? 0;
      this.sql.exec('DELETE FROM login_failure_budget WHERE source=? AND day=?', source, day);
      return previous;
    });
  }

  createLogin({ stateDigest, browserDigest, client, redirect, serviceState, serviceChallenge, googleNonce, googleVerifier, expires, ltTheme = null, ltLang = null, ltVariant = null }) {
    this.sql.exec('INSERT INTO login_requests(state_digest,browser_digest,client,redirect,service_state,service_challenge,google_nonce,google_verifier,lt_theme,lt_lang,lt_variant,expires) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)', stateDigest, browserDigest, client, redirect, serviceState, serviceChallenge, googleNonce, googleVerifier, ltTheme, ltLang, ltVariant, expires);
  }

  consumeLogin({ stateDigest, browserDigest, now }) {
    return this.storage.transactionSync(() => {
      const rows = this.sql.exec('UPDATE login_requests SET consumed=1 WHERE state_digest=? AND browser_digest=? AND consumed=0 AND expires>? RETURNING client,redirect,service_state,service_challenge,google_nonce,google_verifier,lt_theme,lt_lang,lt_variant', stateDigest, browserDigest, now).toArray();
      return rows[0] || null;
    });
  }

  // #7818 PR 2: park / read / consume the verified Google identity while the
  // age gate is on screen. Handle and browser digests bind one short-lived
  // record to the login cookie; no identity value is sent to the browser.
  createAgeConfirmation({ handleDigest, browserDigest, payload, expires, now }) {
    // Clean only rows that are already expired at THIS instant. Using the new
    // row's expiry would erase other visitors' still-live gate records in the
    // single shared 'google-age-confirmation' state object.
    this.sql.exec('DELETE FROM age_confirmations WHERE expires<=?', now);
    this.sql.exec('INSERT INTO age_confirmations(handle_digest,browser_digest,payload,expires) VALUES(?,?,?,?)', handleDigest, browserDigest, payload, expires);
  }

  readAgeConfirmation({ handleDigest, browserDigest, now }) {
    return this.sql.exec('SELECT payload FROM age_confirmations WHERE handle_digest=? AND browser_digest=? AND expires>? AND claimed=0', handleDigest, browserDigest, now).toArray()[0]?.payload ?? null;
  }

  // Atomic first-wins claim of a confirmed gate. A concurrent second submit
  // gets null here and waits for the first one's recorded result instead.
  claimAgeConfirmation({ handleDigest, browserDigest, now }) {
    return this.sql.exec('UPDATE age_confirmations SET claimed=1 WHERE handle_digest=? AND browser_digest=? AND expires>? AND claimed=0 RETURNING payload', handleDigest, browserDigest, now).toArray()[0]?.payload ?? null;
  }

  recordAgeConfirmationResult({ handleDigest, browserDigest, result, expires }) {
    this.sql.exec('UPDATE age_confirmations SET result=?, expires=? WHERE handle_digest=? AND browser_digest=? AND claimed=1', result, expires, handleDigest, browserDigest);
  }

  // #9455: a resume failure after a successful claim used to leave the form
  // claimed with no result, so the same browser could never submit it again.
  // Release only an unrecorded claim; a recorded first-win result keeps its
  // own redirect and is never reopened.
  releaseAgeConfirmation({ handleDigest, browserDigest }) {
    this.sql.exec('UPDATE age_confirmations SET claimed=0 WHERE handle_digest=? AND browser_digest=? AND result IS NULL', handleDigest, browserDigest);
  }

  readAgeConfirmationResult({ handleDigest, browserDigest, now }) {
    const row = this.sql.exec('SELECT claimed, result FROM age_confirmations WHERE handle_digest=? AND browser_digest=? AND expires>?', handleDigest, browserDigest, now).toArray()[0];
    return row ? { claimed: row.claimed === 1, result: row.result ?? null } : null;
  }

  consumeAgeConfirmation({ handleDigest, browserDigest, now }) {
    return this.sql.exec('DELETE FROM age_confirmations WHERE handle_digest=? AND browser_digest=? AND expires>? RETURNING payload', handleDigest, browserDigest, now).toArray()[0]?.payload ?? null;
  }

  // One email-form attempt against a live login state. The attempt counter
  // bounds guessing against one rendered form without consuming the state, so
  // a mistyped first try can still succeed afterwards. A state that runs out
  // of attempts is consumed: it can no longer finish any leg, and the browser
  // restarts from /login with a fresh state.
  beginPasswordAttempt({ stateDigest, browserDigest, now, maxAttempts = 5 }) {
    return this.storage.transactionSync(() => {
      this.sql.exec('DELETE FROM password_attempts WHERE expires<=?', now);
      const rows = this.sql.exec('SELECT client,redirect,service_state,service_challenge,lt_lang,lt_variant FROM login_requests WHERE state_digest=? AND browser_digest=? AND consumed=0 AND expires>?', stateDigest, browserDigest, now).toArray();
      if (rows.length !== 1) return { ok: false, reason: 'invalid' };
      const counted = this.sql.exec('INSERT INTO password_attempts(state_digest,attempts,expires) VALUES(?,1,?) ON CONFLICT(state_digest) DO UPDATE SET attempts=attempts+1 RETURNING attempts', stateDigest, now + 600).toArray()[0];
      if (Number(counted?.attempts) > maxAttempts) {
        this.sql.exec('UPDATE login_requests SET consumed=1 WHERE state_digest=?', stateDigest);
        return { ok: false, reason: 'exhausted' };
      }
      return { ok: true, login: rows[0] };
    });
  }

  createCode({ digest, client, redirect, challenge, subject, accountId, expires, encryptedProfile, amr = null }) {
    return this.storage.transactionSync(() => {
      this.sql.exec('INSERT INTO codes(digest,client,redirect,challenge,subject,account_id,expires,amr) VALUES(?,?,?,?,?,?,?,?)', digest, client, redirect, challenge, subject, accountId, expires, amr);
      if (encryptedProfile) this.sql.exec('INSERT INTO code_profiles(digest,ciphertext,expires) VALUES(?,?,?)', digest, encryptedProfile, expires);
    });
  }

  clearExpiredProfiles(now) {
    this.sql.exec('DELETE FROM code_profiles WHERE expires<=?', now);
  }

  consumeCode({ digest, client, redirect, challenge, now }) {
    return this.storage.transactionSync(() => {
      const rows = this.sql.exec('UPDATE codes SET consumed=1 WHERE digest=? AND client=? AND redirect=? AND challenge=? AND consumed=0 AND expires>? RETURNING digest', digest, client, redirect, challenge, now).toArray();
      return rows.length === 1;
    });
  }

  createSession({ id, client, subject, accountId, expires, digest, amr = null }) {
    return this.storage.transactionSync(() => {
      this.sql.exec('INSERT INTO sessions(id,client,subject,account_id,expires,amr) VALUES(?,?,?,?,?,?)', id, client, subject, accountId, expires, amr);
      this.sql.exec('INSERT INTO refresh_tokens(digest,session_id) VALUES(?,?)', digest, id);
    });
  }

  // The code and session live in the same object: if creating either session row
  // fails, consuming the code must roll back too. Authentication and PKCE
  // verification happen before calling this method.
  exchangeCode({ codeDigest, client, redirect, challenge, now, id, expires, refreshDigest }) {
    return this.storage.transactionSync(() => {
      const rows = this.sql.exec('UPDATE codes SET consumed=1 WHERE digest=? AND client=? AND redirect=? AND challenge=? AND consumed=0 AND expires>? RETURNING subject,account_id,amr', codeDigest, client, redirect, challenge, now).toArray();
      if (rows.length !== 1) return false;
      const profile = this.sql.exec('DELETE FROM code_profiles WHERE digest=? AND expires>? RETURNING ciphertext', codeDigest, now).toArray()[0];
      this.sql.exec('DELETE FROM code_profiles WHERE digest=?', codeDigest);
      this.sql.exec('INSERT INTO sessions(id,client,subject,account_id,expires,amr) VALUES(?,?,?,?,?,?)', id, client, rows[0].subject, rows[0].account_id, expires, rows[0].amr ?? null);
      this.sql.exec('INSERT INTO refresh_tokens(digest,session_id) VALUES(?,?)', refreshDigest, id);
      const result = { subject: rows[0].subject, accountId: rows[0].account_id };
      if (rows[0].amr) result.amr = rows[0].amr;
      if (profile) result.encryptedProfile = profile.ciphertext;
      return result;
    });
  }

  inspectRefresh({ id, client, digest, now }) {
    return this.sql.exec('SELECT s.subject,s.account_id,s.expires,s.amr FROM sessions s JOIN refresh_tokens t ON t.session_id=s.id WHERE s.id=? AND s.client=? AND t.digest=? AND s.revoked=0 AND s.expires>?', id, client, digest, now).toArray()[0] || null;
  }

  rotate({ id, client, digest, replacement, encryptedResult, now }) {
    return this.storage.transactionSync(() => {
      const session = this.sql.exec('SELECT * FROM sessions WHERE id=? AND client=?', id, client).toArray()[0];
      if (!session || session.revoked || session.expires <= now) return { ok: false };
      const token = this.sql.exec('SELECT * FROM refresh_tokens WHERE session_id=? AND digest=?', id, digest).toArray()[0];
      if (!token) return { ok: false };
      if (token.used) {
        // A 30-second retry window covers concurrent browser tabs and a lost
        // response. Only the immediate predecessor qualifies, and only while
        // its successor remains unused; older replays still revoke the session.
        const next = this.sql.exec('SELECT used FROM refresh_tokens WHERE session_id=? AND digest=?', id, token.successor).toArray()[0];
        if (token.grace_until > now && token.grace_result && next && !next.used) {
          return { ok: true, encryptedResult: token.grace_result, accountId: session.account_id };
        }
        this.sql.exec('UPDATE sessions SET revoked=1 WHERE id=?', id);
        return { ok: false, replay: true };
      }
      if (!encryptedResult) throw new Error('encrypted response required');
      this.sql.exec('UPDATE refresh_tokens SET used=1,grace_until=?,grace_result=?,successor=? WHERE session_id=? AND digest=?', now + 30, encryptedResult, replacement, id, digest);
      this.sql.exec('INSERT INTO refresh_tokens(digest,session_id) VALUES(?,?)', replacement, id);
      return { ok: true, encryptedResult, accountId: session.account_id };
    });
  }

  forceRevokeForAccountDeletion({ id }) {
    return this.storage.transactionSync(() => {
      const rows = this.sql.exec('UPDATE sessions SET revoked=1 WHERE id=? AND revoked=0 RETURNING id', id).toArray();
      if (rows.length === 1) return true;
      return this.sql.exec('SELECT id FROM sessions WHERE id=? AND revoked=1', id).toArray().length === 1;
    });
  }

  indexAccountSession({ accountId, objectId, sessionId, expires, now }) {
    return this.storage.transactionSync(() => {
      const account = this.accountById(accountId);
      if (!account || account.state !== 'active') return false;
      if (this.sql.exec('SELECT account_id FROM account_deletion_locks WHERE account_id=? AND expires>?', accountId, now).toArray().length) return false;
      const rows = this.sql.exec(
        'INSERT INTO auth_session_index(account_id,object_id,session_id,expires) VALUES(?,?,?,?) ON CONFLICT DO NOTHING RETURNING session_id',
        accountId, objectId, sessionId, expires
      ).toArray();
      return rows.length === 1;
    });
  }

  beginAccountDeletion({ accountId, lockToken, now, leaseSeconds = 300 }) {
    return this.storage.transactionSync(() => {
      const blocked = this.sql.exec('SELECT account_id FROM blocked_accounts WHERE account_id=?', accountId).toArray().length > 0;
      if (blocked) return false;
      const current = this.sql.exec(
        'SELECT lock_token FROM account_deletion_locks WHERE account_id=? AND expires>?',
        accountId, now
      ).toArray();
      if (current.length) return current.length === 1 && current[0].lock_token === lockToken;
      this.sql.exec('DELETE FROM account_deletion_locks WHERE expires<=?', now);
      const rows = this.sql.exec(
        'INSERT INTO account_deletion_locks(account_id,lock_token,expires) VALUES(?,?,?) ON CONFLICT(account_id) DO UPDATE SET lock_token=excluded.lock_token,expires=excluded.expires WHERE account_deletion_locks.expires<=? RETURNING account_id',
        accountId, lockToken, now + leaseSeconds, now
      ).toArray();
      return rows.length === 1;
    });
  }

  indexedAccountSessions({ accountId }) {
    return this.sql.exec(
      'SELECT object_id,session_id FROM auth_session_index WHERE account_id=? ORDER BY object_id,session_id',
      accountId
    ).toArray();
  }

  releaseAccountDeletion({ accountId, lockToken }) {
    return this.sql.exec('DELETE FROM account_deletion_locks WHERE account_id=? AND lock_token=? RETURNING account_id', accountId, lockToken).toArray().length === 1;
  }

  finalizeAccountDeletion({ accountId, accountIdHash, lockToken, now }) {
    return this.storage.transactionSync(() => {
      if (!/^[a-f0-9]{64}$/.test(accountIdHash ?? '')) return false;
      const lock = this.sql.exec(
        'SELECT account_id FROM account_deletion_locks WHERE account_id=? AND lock_token=? AND expires>?',
        accountId, lockToken, now
      ).toArray();
      if (lock.length !== 1) {
        return this.sql.exec(
          'SELECT account_id_hash FROM account_deletion_audit WHERE account_id_hash=?',
          accountIdHash
        ).toArray().length === 1 && this.sql.exec(
          'SELECT product_user_id FROM pending_chat_account_deletions WHERE account_id_hash=?',
          accountIdHash
        ).toArray().length > 0;
      }
      this.sql.exec(
        'INSERT INTO identity_deletion_tombstone(fingerprint,deleted_at) SELECT fingerprint,? FROM google_accounts WHERE account_id=? ON CONFLICT(fingerprint) DO UPDATE SET deleted_at=excluded.deleted_at',
        now, accountId
      );
      this.sql.exec(
        'INSERT INTO pending_chat_account_deletions(product_user_id,account_id_hash,deleted_at) SELECT product_user_id,?,? FROM account_chat_users WHERE account_id=? ON CONFLICT(product_user_id) DO UPDATE SET account_id_hash=excluded.account_id_hash,deleted_at=excluded.deleted_at',
        accountIdHash, now, accountId
      );
      this.sql.exec('DELETE FROM account_chat_users WHERE account_id=?', accountId);
      this.sql.exec('DELETE FROM password_credential_epochs WHERE fingerprint IN (SELECT fingerprint FROM google_accounts WHERE account_id=?)', accountId);
      this.sql.exec('DELETE FROM email_confirmations WHERE fingerprint IN (SELECT fingerprint FROM google_accounts WHERE account_id=?)', accountId);
      this.sql.exec('DELETE FROM email_confirmation_tokens WHERE fingerprint IN (SELECT fingerprint FROM google_accounts WHERE account_id=?)', accountId);
      this.sql.exec('DELETE FROM google_accounts WHERE account_id=?', accountId);
      this.sql.exec('DELETE FROM auth_session_index WHERE account_id=?', accountId);
      // #7648: the completion RPC can be retried (a fresh prepare lock runs
      // this transaction again). The audit row keeps the FIRST deletion time —
      // the 365-day retention below counts from it — and nothing needs the
      // retry time, so a repeated completion writes nothing.
      this.sql.exec(
        'INSERT INTO account_deletion_audit(account_id_hash,deleted_at) VALUES(?,?) ON CONFLICT(account_id_hash) DO NOTHING',
        accountIdHash, now
      );
      this.sql.exec('DELETE FROM account_deletion_locks WHERE account_id=? AND lock_token=?', accountId, lockToken);
      this.pruneAccountDeletionAudit({ now });
      return true;
    });
  }

  pruneAccountDeletionAudit({ now }) {
    return this.sql.exec('DELETE FROM account_deletion_audit WHERE deleted_at<=? RETURNING account_id_hash', now - 365 * 24 * 60 * 60).toArray().length;
  }

  nextAccountDeletionAuditExpiry() {
    const row = this.sql.exec('SELECT MIN(deleted_at) AS deleted_at FROM account_deletion_audit').toArray()[0];
    return Number.isInteger(row?.deleted_at) ? row.deleted_at + 365 * 24 * 60 * 60 : null;
  }

  revoke({ id, client, digest, now }) {
    return this.storage.transactionSync(() => {
      const rows = this.sql.exec('UPDATE sessions SET revoked=1 WHERE id=? AND client=? AND revoked=0 AND expires>? AND EXISTS (SELECT 1 FROM refresh_tokens WHERE session_id=? AND digest=? AND used=0) RETURNING id', id, client, now, id, digest).toArray();
      return rows.length === 1;
    });
  }
}

