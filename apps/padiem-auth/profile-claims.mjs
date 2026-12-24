// Profile disclosure is opt-in per client; never infer permissions from a name.
const FIELDS = new Set(['email', 'email_verified', 'name', 'picture']);
// An email never leaves without its verification flag: a password login hands
// over an address nobody confirmed, and only this flag tells the client so.
// name and picture are optional, so a client can ask for less.
const REQUIRED = Object.freeze(['email', 'email_verified']);

export function profileClaimAllowlist(client) {
  const fields = client?.profile_claims;
  if (fields === undefined) return [];
  if (!Array.isArray(fields) || new Set(fields).size !== fields.length ||
      fields.some(field => !FIELDS.has(field)) || REQUIRED.some(field => !fields.includes(field))) {
    throw new Error('invalid profile allowlist');
  }
  return [...fields];
}

export function verifiedProfile(claims, allowlist) {
  if (!allowlist.length) return null;
  if (!claims || typeof claims.email !== 'string' || !claims.email.trim() ||
      claims.email.length > 320 || claims.email_verified !== true ||
      (claims.name != null && typeof claims.name !== 'string') ||
      (claims.picture != null && typeof claims.picture !== 'string')) {
    throw new Error('invalid verified profile');
  }
  const profile = { email: claims.email, email_verified: true,
    name: (claims.name || '').slice(0, 160), picture: (claims.picture || '').slice(0, 1000) };
  return Object.fromEntries(allowlist.map(field => [field, profile[field]]));
}

// Re-validation at /token for a profile THIS SERVER issued at code time inside
// its own encrypted profile blob. Google-issued claims were already held to
// verifiedProfile at the callback; password-issued claims carry
// email_verified:false by contract (a password login proves the credential,
// not the mailbox), so the boolean itself is what the bound must accept.
export function verifiedIssuedProfile(claims, allowlist) {
  if (!allowlist.length) return null;
  if (!claims || typeof claims.email !== 'string' || !claims.email.trim() ||
      claims.email.length > 320 ||
      (claims.email_verified !== true && claims.email_verified !== false) ||
      (claims.name != null && typeof claims.name !== 'string') ||
      (claims.picture != null && typeof claims.picture !== 'string')) {
    throw new Error('invalid issued profile');
  }
  const profile = { email: claims.email, email_verified: claims.email_verified === true,
    name: (claims.name || '').slice(0, 160), picture: (claims.picture || '').slice(0, 1000) };
  return Object.fromEntries(allowlist.map(field => [field, profile[field]]));
}
