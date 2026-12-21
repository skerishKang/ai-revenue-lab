// Optional "is this address yours" mail after an email signup (#7679).
//
// The signup is complete without it and the account works whether or not the
// link is ever opened. Opening it and pressing the button marks the address as
// confirmed, and from the next sign-in the profile handed to a service says so.
// Chat sends the mail and keeps nothing; this Worker keeps only a digest of the
// link, and the page never contains the token.
// #9504: the page wears the shared Chat glass surface from skin.mjs.
import { CHAT_GLASS_PAGE_CSS } from './skin.mjs';
export const EMAIL_CONFIRMATION_TTL_SECONDS = 7 * 24 * 3600;
const DIGEST_DOMAIN = 'padiem-email-confirmation:v1\0';

const strings = {
  ko: {
    title: '이메일 확인',
    lead: '이 이메일로 PADIEM 계정에 가입하신 분이 맞으면 아래 버튼을 눌러 주세요. 누르지 않아도 계정은 그대로 쓸 수 있습니다.',
    submit: '맞아요, 제 이메일입니다',
    complete: '이메일을 확인했습니다. 이 창은 닫으셔도 됩니다.',
    invalid: '링크가 올바르지 않거나 더 이상 쓸 수 없습니다. 확인하지 않아도 계정은 그대로 쓸 수 있습니다.',
    unavailable: '지금은 처리할 수 없습니다. 잠시 후 다시 시도해 주세요.',
  },
  en: {
    title: 'Confirm your email',
    lead: 'If you signed up for a PADIEM account with this email, press the button below. Your account keeps working even if you do not.',
    submit: 'Yes, this is my email',
    complete: 'Your email is confirmed. You can close this window.',
    invalid: 'This link is invalid or can no longer be used. Your account keeps working without it.',
    unavailable: 'This request cannot be completed right now. Please try again shortly.',
  },
};
export const confirmationStrings = lang => strings[lang === 'ko' ? 'ko' : 'en'];
export const validConfirmationToken = token => typeof token === 'string' && /^[A-Za-z0-9_-]{43}$/.test(token);
export const validConfirmationDigest = value => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value);

// The browser never chooses a return address. Each client carries its own
// exact HTTPS allowlist in verified server configuration; its first entry is
// used for the mail. An unknown, non-HTTPS or unlisted address is refused.
export function emailConfirmationRedirectFor(client, requested = null) {
  const allowed = client?.email_confirmation_redirect_uris;
  if (!Array.isArray(allowed) || !allowed.length) return null;
  const secure = value => {
    if (typeof value !== 'string') return false;
    try { const url = new URL(value); return url.protocol === 'https:' && !url.username && !url.password && !url.hash; }
    catch { return false; }
  };
  if (allowed.some(value => !secure(value))) return null;
  const candidate = requested === null ? allowed[0] : requested;
  return secure(candidate) && allowed.includes(candidate) ? candidate : null;
}

// The same digest Chat reports for the link it mailed. Only this is stored.
export async function confirmationTokenDigest(token) {
  const bytes = new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(DIGEST_DOMAIN + token)));
  return [...bytes].map(x => x.toString(16).padStart(2, '0')).join('');
}

const esc = value => String(value).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;').replaceAll("'", '&#39;');

export function confirmationPage(lang, langSuffix = '') {
  const text = confirmationStrings(lang);
  const htmlLang = lang === 'ko' ? 'ko' : 'en';
  // The button is deliberate: opening the link alone confirms nothing, so a
  // mail scanner that follows links cannot confirm an address.
  // #9504: the page wears the shared Chat glass surface (CHAT_GLASS_PAGE_CSS);
  // the markup, the wording and the token handling are unchanged.
  return `<!doctype html><html lang="${htmlLang}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="referrer" content="no-referrer"><title>${esc(text.title)}</title><style>${CHAT_GLASS_PAGE_CSS}</style></head><body><main><h1>${esc(text.title)}</h1><form id="confirm" method="post" action="/email/confirm${esc(langSuffix)}"><p>${esc(text.lead)}</p><button type="submit">${esc(text.submit)}</button></form><p id="result" role="status"></p><script>${confirmationClient(text, langSuffix)}</script></main></body></html>`;
}

function confirmationClient(text, langSuffix = '') {
  // A URL fragment is never sent in the page request or in a Referer. It is
  // cleared before anything else; only the confirming POST carries the token.
  return `(()=>{const token=new URLSearchParams(location.hash.slice(1)).get('token')||'';history.replaceState(null,'',location.pathname);const form=document.getElementById('confirm'),result=document.getElementById('result');form.addEventListener('submit',async event=>{event.preventDefault();const button=form.querySelector('button');button.disabled=true;try{const response=await fetch('/email/confirm${langSuffix}',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({token})});const data=await response.json();result.className=data.ok===true?'ok':'error';if(data.redirect_uri){location.replace(data.redirect_uri);return;}result.textContent=data.message||${JSON.stringify(text.unavailable)};if(data.ok||response.status===400){form.hidden=true;}}catch{result.className='error';result.textContent=${JSON.stringify(text.unavailable)};}finally{button.disabled=false;}});})();`;
}
