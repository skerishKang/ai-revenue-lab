import test from 'node:test';
import assert from 'node:assert/strict';
import { profileClaimAllowlist, verifiedIssuedProfile, verifiedProfile } from '../profile-claims.mjs';

const fields = ['email', 'email_verified', 'name', 'picture'];
const valid = { sub: 'private-google-sub', email: 'test@example.invalid', email_verified: true, name: 'Test', picture: '' };

test('client without allowlist receives no profile or subject', () => {
  assert.deepEqual(profileClaimAllowlist({}), []);
  assert.equal(verifiedProfile(valid, profileClaimAllowlist({})), null);
});

test('configured service receives only four verified fields, never sub', () => {
  const profile = verifiedProfile(valid, profileClaimAllowlist({profile_claims: fields}));
  assert.deepEqual(profile, {email: valid.email, email_verified: true, name: 'Test', picture: ''});
  assert.equal('sub' in profile, false);
});

test('a client may ask for less than four fields and receives only those', () => {
  const allowlist = profileClaimAllowlist({profile_claims: ['email', 'email_verified', 'name']});
  assert.deepEqual(allowlist, ['email', 'email_verified', 'name']);
  const claims = {...valid, picture: 'https://example.invalid/p.png'};
  const expected = {email: valid.email, email_verified: true, name: 'Test'};
  assert.deepEqual(verifiedProfile(claims, allowlist), expected);
  assert.deepEqual(verifiedIssuedProfile(expected, allowlist), expected);
  // The unconfirmed mailbox of a password login stays marked as unconfirmed.
  assert.deepEqual(verifiedIssuedProfile({...expected, email_verified: false}, allowlist), {...expected, email_verified: false});
});

test('reject unknown, duplicated, incomplete allowlists and unverified profiles', () => {
  // An email without its verification flag is refused, whatever else is asked for.
  for (const profile_claims of [null, [], ['email'], ['email', 'name'], ['email', 'name', 'picture'], ['email_verified', 'name'],
    [...fields, 'sub'], [...fields, 'email'], ['email', 'email_verified', 'email']]) {
    assert.throws(() => profileClaimAllowlist({profile_claims}));
  }
  for (const claims of [{...valid, email_verified: false}, {...valid, email: ''}, {...valid, picture: 123}]) {
    assert.throws(() => verifiedProfile(claims, fields));
  }
});
