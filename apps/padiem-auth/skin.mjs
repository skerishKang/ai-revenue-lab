// Brand skin for the common PADIEM login screen.
//
// The brand is chosen only from the registered client_id the auth Worker has
// already validated; there is no separate `service` parameter to choose a skin.
// A client without an entry here keeps the plain PADIEM screen. Three brands are
// registered: LoveTree (lovetree-4.0 PR #208; the four orbit photos and their
// size/opacity tokens follow #347) and PADIEM Chat (b62, the approved light/dark
// Chat skin without orbit photos) and Global Classroom, which wears the same
// Chat skin under its own name. The heading/lead come from the brand table
// and the small fixed line states that this is a PADIEM account, in both
// languages.
import { AUTH_SKIN_ASSETS } from './skin-assets.mjs';
import { SIGNUP_RESEND_CSS, signupCompleteBody, signupCompleteRefresh, signupCompleteText } from './signup-complete.mjs';

export const AUTH_SKIN_ASSET_PREFIX = '/assets/auth-skin/';

export const AUTH_BRANDS = Object.freeze({
  'b62': Object.freeze({
    id: 'b62',
    skin: 'chat',
    wordmark: 'PADIEM Chat',
    wordmarkSuffix: '',
    defaultTheme: 'light',
    orbit: false,
    strings: Object.freeze({
      ko: Object.freeze({
        loginTitle: 'Chat에 로그인',
        signupTitle: '이메일로 회원가입',
        eyebrow: 'PADIEM 계정',
        google: 'Google 계정으로 계속',
        divider: '또는 이메일로',
        email: '이메일',
        password: '비밀번호',
        name: '이름',
        optional: '선택',
        loginSubmit: '이메일로 로그인',
        signupSubmit: '회원가입',
                  loginAlt: '이메일로 회원가입',
          signupAlt: '이메일로 로그인',
          completeAction: 'Chat으로 돌아가기',
          ageConfirm: '만 14세 이상입니다',
          ageRequired: '(필수)',
          under14: '만 14세 미만이에요',
          needCheck: '만 14세 이상 확인에 체크해 주세요.',
          under14Notice: 'PADIEM Chat은 만 14세 이상부터 가입할 수 있어요.',
          under14Back: '가입 화면으로 돌아가기',
          privacyLabel: '개인정보처리방침',
          termsLabel: '이용약관',
      }),
      en: Object.freeze({
        loginTitle: 'Sign in to Chat',
        signupTitle: 'Create your account',
        eyebrow: 'PADIEM account',
        google: 'Continue with Google',
        divider: 'or with email',
        email: 'Email',
        password: 'Password',
        name: 'Name',
        optional: 'optional',
        loginSubmit: 'Sign in with email',
        signupSubmit: 'Create account',
                  loginAlt: 'Create an account with email',
          signupAlt: 'Sign in with email',
          completeAction: 'Return to Chat',
          ageConfirm: 'I am 14 or older',
          ageRequired: '(required)',
          under14: 'I am under 14',
          needCheck: 'Please confirm you are 14 or older.',
          under14Notice: 'You must be 14 or older to sign up for PADIEM Chat.',
          under14Back: 'Back to sign up',
          privacyLabel: 'Privacy Policy',
          termsLabel: 'Terms of Service',
      }),
    }),
  }),
  'lovetree-4-0': Object.freeze({
    id: 'lovetree-4-0',
    wordmark: 'LoveTree',
    wordmarkSuffix: '4.1',
    defaultTheme: 'night',
    strings: Object.freeze({
      ko: Object.freeze({
        loginTitle: 'LoveTree에 로그인',
        signupTitle: '이메일로 회원가입',
        eyebrow: 'PADIEM 계정',
        google: 'Google 계정으로 계속',
        divider: '또는 이메일로',
        email: '이메일',
        password: '비밀번호',
        name: '이름',
        optional: '선택',
        loginSubmit: '이메일로 로그인',
        signupSubmit: '회원가입',
                  loginAlt: '이메일로 회원가입',
          signupAlt: '이메일로 로그인',
          completeAction: 'LoveTree로 돌아가기',
          ageConfirm: '만 14세 이상입니다',
          ageRequired: '(필수)',
          under14: '만 14세 미만이에요',
          needCheck: '만 14세 이상 확인에 체크해 주세요.',
          under14Notice: '러브트리는 만 14세 이상부터 가입할 수 있어요.',
          under14Back: '가입 화면으로 돌아가기',
          privacyLabel: '개인정보처리방침',
          termsLabel: '이용약관',
      }),
      en: Object.freeze({
        loginTitle: 'Sign in to LoveTree',
        signupTitle: 'Create your account',
        eyebrow: 'PADIEM account',
        google: 'Continue with Google',
        divider: 'or with email',
        email: 'Email',
        password: 'Password',
        name: 'Name',
        optional: 'optional',
        loginSubmit: 'Sign in with email',
        signupSubmit: 'Create account',
                  loginAlt: 'Create an account with email',
          signupAlt: 'Sign in with email',
          completeAction: 'Return to LoveTree',
          ageConfirm: 'I am 14 or older',
          ageRequired: '(required)',
          under14: 'I am under 14',
          needCheck: 'Please confirm you are 14 or older.',
          under14Notice: 'You must be 14 or older to sign up for LoveTree.',
          under14Back: 'Back to sign up',
          privacyLabel: 'Privacy Policy',
          termsLabel: 'Terms of Service',
      }),
    }),
  }),
  'global-classroom': Object.freeze({
    id: 'global-classroom',
    skin: 'chat',
    wordmark: 'Global Classroom',
    wordmarkSuffix: '',
    defaultTheme: 'light',
    orbit: false,
    returnLink: true,
    strings: Object.freeze({
      ko: Object.freeze({
        loginTitle: 'Global Classroom에 로그인',
        signupTitle: '이메일로 회원가입',
        eyebrow: 'PADIEM 계정',
        google: 'Google 계정으로 계속',
        divider: '또는 이메일로',
        email: '이메일',
        password: '비밀번호',
        name: '이름',
        optional: '선택',
        loginSubmit: '이메일로 로그인',
        signupSubmit: '회원가입',
        loginAlt: '이메일로 회원가입',
        signupAlt: '이메일로 로그인',
        completeAction: 'Global Classroom으로 돌아가기',
        ageConfirm: '만 14세 이상입니다',
        ageRequired: '(필수)',
        under14: '만 14세 미만이에요',
        needCheck: '만 14세 이상 확인에 체크해 주세요.',
        under14Notice: 'Global Classroom은 만 14세 이상부터 가입할 수 있어요.',
        under14Back: '가입 화면으로 돌아가기',
        privacyLabel: '개인정보처리방침',
        termsLabel: '이용약관',
      }),
      en: Object.freeze({
        loginTitle: 'Sign in to Global Classroom',
        signupTitle: 'Create your account',
        eyebrow: 'PADIEM account',
        google: 'Continue with Google',
        divider: 'or with email',
        email: 'Email',
        password: 'Password',
        name: 'Name',
        optional: 'optional',
        loginSubmit: 'Sign in with email',
        signupSubmit: 'Create account',
        loginAlt: 'Create an account with email',
        signupAlt: 'Sign in with email',
        completeAction: 'Return to Global Classroom',
        ageConfirm: 'I am 14 or older',
        ageRequired: '(required)',
        under14: 'I am under 14',
        needCheck: 'Please confirm you are 14 or older.',
        under14Notice: 'You must be 14 or older to sign up for Global Classroom.',
        under14Back: 'Back to sign up',
        privacyLabel: 'Privacy Policy',
        termsLabel: 'Terms of Service',
      }),
    }),
  }),
});

const ACCOUNT_LINE = Object.freeze({
  ko: 'PADIEM 계정으로 로그인합니다 · 하나의 계정으로 PADIEM 서비스를 이용할 수 있어요',
  en: 'Signing in with a PADIEM account · One account works across PADIEM services',
});

// A service that signs in through another service's registered client. The entry
// is looked up under that client only, so a variant changes a few words of the
// client's own brand and can never select a different brand. Everything that is
// not named here stays the brand's own.
const AUTH_BRAND_VARIANTS = Object.freeze({
  'b62': Object.freeze({
    council: Object.freeze({
      wordmark: 'PADIEM 의원3종',
      strings: Object.freeze({
        ko: Object.freeze({
          loginTitle: '의원3종에 로그인',
          completeAction: '의원3종으로 돌아가기',
          under14Notice: 'PADIEM 의원3종은 만 14세 이상부터 가입할 수 있어요.',
        }),
        en: Object.freeze({
          loginTitle: 'Sign in to Council Tools',
          completeAction: 'Return to Council Tools',
          under14Notice: 'You must be 14 or older to sign up for PADIEM Council Tools.',
        }),
      }),
    }),
  }),
});

const ownEntry = (table, key) => typeof key === 'string' && Object.prototype.hasOwnProperty.call(table, key) ? table[key] : null;

const VARIANT_BRANDS = Object.freeze(Object.fromEntries(Object.entries(AUTH_BRAND_VARIANTS).map(([clientId, variants]) => {
  const base = AUTH_BRANDS[clientId];
  return [clientId, Object.freeze(Object.fromEntries(Object.entries(variants).map(([variant, words]) => [variant, Object.freeze({
    ...base,
    variant,
    wordmark: words.wordmark,
    strings: Object.freeze(Object.fromEntries(Object.entries(base.strings).map(([lang, strings]) => [lang, Object.freeze({ ...strings, ...words.strings[lang] })]))),
  })])))];
})));

// An unknown variant, or one listed under another client, is simply ignored.
export function resolveBrand(clientId, variant = '') {
  return ownEntry(ownEntry(VARIANT_BRANDS, clientId) || {}, variant) || ownEntry(AUTH_BRANDS, clientId);
}

// Only a registered brand gets a themed skin. LoveTree only honors the
// documented `garden` value and otherwise falls back to its night tokens.
// Chat honors `dark` (or its `night` alias) and otherwise falls back to its
// light tokens.
export function resolveTheme(brand, requested) {
  if (!brand) return '';
  const value = String(requested ?? '').toLowerCase();
  if (brand.skin === 'chat') {
    return value === 'dark' || value === 'night' ? 'dark' : brand.defaultTheme;
  }
  return value === 'garden' ? 'garden' : brand.defaultTheme;
}

// Stage 1 common-login language allowlist. The selected locale is kept for
// persistence, while displayLang maps every locale without translated strings
// to English (only ko/en translations exist in this stage).
export const AUTH_LANGS = Object.freeze(['ko', 'en', 'ja', 'es', 'pt', 'th']);

export function normalizeLang(value) {
  if (typeof value !== 'string') return '';
  const lower = value.toLowerCase();
  return AUTH_LANGS.includes(lower) ? lower : '';
}

export function displayLang(lang) {
  return lang === 'ko' ? 'ko' : 'en';
}

export function resolveLang(acceptLanguage) {
  const header = String(acceptLanguage ?? '').toLowerCase();
  if (!header) return 'ko';
  const ranked = header.split(',').map((part) => {
    const [tag, ...params] = part.trim().split(';');
    const weight = params.map((p) => p.trim()).find((p) => p.startsWith('q='));
    const q = weight ? Number(weight.slice(2)) : 1;
    return { tag: tag.trim(), q: Number.isFinite(q) ? q : 0 };
  }).filter((x) => x.tag && x.q > 0).sort((a, b) => b.q - a.q);
  for (const { tag } of ranked) {
    const primary = tag.split('-')[0];
    if (AUTH_LANGS.includes(primary)) return primary;
  }
  return 'ko';
}

// One chooser for every common-login route: valid ?lang, then valid cookie,
// then Accept-Language, then ko. Invalid query/cookie values are ignored.
export function resolveRequestLang({ query, cookie, acceptLanguage } = {}) {
  const fromQuery = normalizeLang(query);
  if (fromQuery) return { locale: fromQuery, source: 'query' };
  const fromCookie = normalizeLang(cookie);
  if (fromCookie) return { locale: fromCookie, source: 'cookie' };
  return { locale: resolveLang(acceptLanguage), source: 'header' };
}

export function padiemAccountLine(lang) {
  return ACCOUNT_LINE[displayLang(lang)];
}

const esc = (value) => String(value)
  .replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;')
  .replaceAll('"', '&quot;').replaceAll("'", '&#39;');

const decoded = new Map();

export function authSkinAsset(name) {
  const asset = AUTH_SKIN_ASSETS[name];
  if (!asset) return null;
  if (!decoded.has(name)) {
    decoded.set(name, Uint8Array.from(atob(asset.base64), (c) => c.charCodeAt(0)));
  }
  return { type: asset.type, bytes: decoded.get(name) };
}

const ageConfirmStyle = ({ checkLine, checkOn, checkInk, focus }) => `.check.age-screen,.padiem-check.age-screen{min-height:44px;align-items:center}#ageConfirm{appearance:none;-webkit-appearance:none;position:relative;flex:0 0 auto;width:20px;height:20px;margin:1px 0 0;padding:0;border:1.5px solid ${checkLine};border-radius:5px;background:transparent;cursor:pointer}#ageConfirm:checked{background:${checkOn};border-color:${checkOn}}#ageConfirm:checked::after{content:"";position:absolute;left:5px;top:1px;width:5px;height:9px;border:solid ${checkInk};border-width:0 2px 2px 0;transform:rotate(43deg)}#ageConfirm:focus-visible{outline:2px solid ${focus};outline-offset:2px}`;

export const AGE_CONFIRM_CHAT_CSS = ageConfirmStyle({ checkLine: 'var(--input-border)', checkOn: 'var(--primary-bg)', checkInk: 'var(--primary-ink)', focus: 'var(--primary-focus)' });
export const AGE_CONFIRM_LOVETREE_CSS = ageConfirmStyle({ checkLine: 'var(--lt-muted)', checkOn: 'var(--lt-primary)', checkInk: 'var(--lt-primary-ink)', focus: 'var(--lt-gold)' });
export const AGE_CONFIRM_PLAIN_CSS = ageConfirmStyle({ checkLine: 'var(--input-border)', checkOn: 'var(--primary-bg)', checkInk: 'var(--primary-ink)', focus: 'var(--primary-focus)' });

export const AUTH_SKIN_CSS = `
@font-face{font-family:'Gowun Batang';font-style:normal;font-weight:700;font-display:swap;src:url('/assets/auth-skin/fonts/GowunBatang-Bold.latin.woff2') format('woff2')}
@font-face{font-family:'Roboto';font-style:normal;font-weight:500;font-display:swap;src:url('/assets/auth-skin/fonts/Roboto-Medium.latin.woff2') format('woff2');unicode-range:U+0000-00FF,U+0131,U+0152-0153,U+02BB-02BC,U+02C6,U+02DA,U+02DC,U+2000-206F,U+20AC,U+2122,U+2191,U+2193,U+2212,U+2215,U+FEFF,U+FFFD}
@font-face{font-family:'Roboto';font-style:normal;font-weight:500;font-display:swap;src:url('/assets/auth-skin/fonts/Roboto-Medium.latin-ext.woff2') format('woff2');unicode-range:U+0100-02BA,U+02BD-02C5,U+02C7-02CC,U+02CE-02D7,U+02DD-02FF,U+1E00-1E9F,U+1EF2-1EFF,U+2020,U+20A0-20AB,U+20AD-20C4,U+2113,U+2C60-2C7F,U+A720-A7FF}
:root{--lt-ui:'Malgun Gothic','Apple SD Gothic Neo',system-ui,-apple-system,'Segoe UI',sans-serif;--lt-reading:'Gowun Batang','Noto Serif CJK KR',Batang,serif;--lt-stage:#040407;--lt-stage-2:#0a0a11;--lt-pearl:#f5f1e9;--lt-muted:#9b98a6;--lt-gold:#ffe6a6;--lt-gold-deep:#e6b14c;--lt-gold-line:rgba(255,230,166,.45);--lt-gold-glow:rgba(238,190,104,.68);--lt-rose-ink:#bd5d72;--lt-paper:#f5efe2;--lt-ink:#433a34;--lt-glass-strong:rgba(7,7,12,.9);--lt-line:rgba(255,255,255,.14);--lt-primary:#eee9e0;--lt-primary-ink:#0a090d;--lt-r-panel:22px;--lt-garden-shadow:0 18px 40px rgba(75,51,42,.16);--lt-google-fill:#131314;--lt-google-stroke:#8e918f;--lt-google-font:#e3e3e3;--orbit-size:clamp(220px,30vw,420px);--orbit-alpha:.8;--orbit-size-small:calc(var(--orbit-size) * .72);--orbit-out:64px;--orbit-card-half:220px;--orbit-gap:48px;--orbit-haze-clear:50%;--orbit-haze-end:78%;--orbit-haze-alpha:72%;color-scheme:dark}
body.garden{--lt-stage:#f7f0e8;--lt-stage-2:#fbf8f1;--lt-pearl:#403536;--lt-muted:#6f605a;--lt-gold:#98505e;--lt-gold-deep:#98505e;--lt-gold-line:rgba(152,80,94,.38);--lt-gold-glow:rgba(200,110,121,.32);--lt-rose-ink:#98505e;--lt-paper:#fffdf8;--lt-ink:#403536;--lt-glass-strong:rgba(255,253,248,.98);--lt-line:rgba(119,91,82,.18);--lt-primary:#98505e;--lt-primary-ink:#fffdf8;--lt-google-fill:#ffffff;--lt-google-stroke:#747775;--lt-google-font:#1f1f1f;--orbit-alpha:.7;color-scheme:light}
*{box-sizing:border-box}html,body{min-height:100%}body{margin:0;min-height:100dvh;background:var(--lt-stage);color:var(--lt-pearl);font-family:var(--lt-ui);-webkit-font-smoothing:antialiased}a{color:inherit}button,input{font:inherit}button,a,input{-webkit-tap-highlight-color:transparent}:focus-visible{outline:2px solid var(--lt-gold);outline-offset:3px}
.stage{position:relative;display:grid;place-items:center;min-height:100dvh;padding:48px 24px;overflow:hidden;background:radial-gradient(ellipse 82% 68% at 50% 42%,var(--lt-stage-2),var(--lt-stage) 72%),var(--lt-stage)}
.stage::after{content:'';position:absolute;inset:0;background:radial-gradient(ellipse 60% 56% at 50% 46%,transparent 0 var(--orbit-haze-clear),color-mix(in srgb,var(--lt-stage) var(--orbit-haze-alpha),transparent) var(--orbit-haze-end));pointer-events:none}
.orbit{position:absolute;z-index:0;height:var(--orbit-size);width:calc(var(--orbit-size) * .76);object-fit:cover;border:2px solid var(--lt-gold-line);border-radius:16px;box-shadow:0 24px 60px rgba(0,0,0,.46),0 0 22px var(--lt-gold-glow);opacity:var(--orbit-alpha);pointer-events:none}
.o1{left:calc(50% - var(--orbit-card-half) - var(--orbit-gap) - var(--orbit-size) * .76);top:6%;transform:rotate(-8deg)}
.o2{left:calc(50% + var(--orbit-card-half) + var(--orbit-gap));top:6%;transform:rotate(7deg)}
.o3{left:calc(50% - var(--orbit-card-half) - var(--orbit-gap) - var(--orbit-out) - var(--orbit-size-small) * .76);bottom:5%;transform:rotate(-4deg)}
.o4{left:calc(50% + var(--orbit-card-half) + var(--orbit-gap) + var(--orbit-out));bottom:5%;transform:rotate(4deg)}
.o3,.o4{height:var(--orbit-size-small);width:calc(var(--orbit-size-small) * .76)}
body.garden .orbit{box-shadow:0 18px 40px rgba(75,51,42,.16),0 0 18px var(--lt-gold-glow)}
.brand{position:absolute;z-index:3;left:30px;top:26px;display:inline-flex;align-items:baseline;gap:7px;min-height:44px;margin:0;color:var(--lt-pearl);font-size:11px;font-weight:700;letter-spacing:.22em}
.brand small{color:var(--lt-gold);font-size:10px;letter-spacing:.12em}
body.garden .brand{color:var(--lt-ink);font-family:var(--lt-reading);font-size:17px;letter-spacing:.04em}
body.garden .brand small{color:var(--lt-gold);font-family:var(--lt-ui);letter-spacing:.12em}
.auth-card{position:relative;z-index:2;width:min(440px,100%);padding:36px;border:1px solid var(--lt-gold-line);border-radius:var(--lt-r-panel);background:var(--lt-glass-strong);color:var(--lt-pearl);box-shadow:0 32px 96px rgba(0,0,0,.58),0 0 0 1px var(--lt-gold-line),0 0 34px var(--lt-gold-glow);backdrop-filter:blur(18px)}
body.garden .auth-card{background:var(--lt-paper);color:var(--lt-ink);border-color:var(--lt-gold-line);box-shadow:var(--lt-garden-shadow),0 0 0 1px var(--lt-gold-line)}
.eyebrow{margin:0 0 8px;color:var(--lt-muted);font-size:10px;font-weight:700;letter-spacing:.2em}
body.garden .eyebrow{color:var(--lt-rose-ink)}
h1{margin:0 0 24px;font-family:var(--lt-ui);font-size:25px;line-height:1.3;letter-spacing:-.02em;font-weight:700}
body.garden h1{font-family:var(--lt-ui);font-size:25px;line-height:1.3;letter-spacing:-.02em;font-weight:700}
.btn{display:flex;align-items:center;justify-content:center;gap:9px;width:100%;min-height:44px;padding:0 18px;border:1px solid transparent;border-radius:12px;font-family:var(--lt-ui);font-size:15px;font-weight:600;line-height:1.2;text-align:center;text-decoration:none;cursor:pointer}
.btn.primary{background:var(--lt-primary);color:var(--lt-primary-ink)}
.btn.primary:hover{filter:brightness(1.03)}
.btn.google{background:var(--lt-google-fill);color:var(--lt-google-font);border:1px solid var(--lt-google-stroke);font-family:'Roboto',var(--lt-ui);font-weight:500;font-size:14px;line-height:20px}
.btn.google:hover{filter:brightness(1.06)}
.btn.google .g-logo{display:block;flex:0 0 auto;width:18px;height:18px}
.divider{display:flex;align-items:center;gap:12px;margin:20px 0 4px;color:var(--lt-muted);font-size:11px;letter-spacing:.04em}
.divider::before,.divider::after{content:'';flex:1;height:1px;background:var(--lt-line)}
.field{display:grid;gap:7px;margin-top:14px;color:var(--lt-pearl);font-size:12px;font-weight:600}
body.garden .field{color:var(--lt-ink)}
.field small{color:var(--lt-muted);font-size:11px;font-weight:400}
.field input{width:100%;height:48px;padding:0 14px;border:1px solid var(--lt-line);border-radius:12px;background:rgba(255,255,255,.04);color:var(--lt-pearl);font-size:15px;font-weight:400}
.field input::placeholder{color:var(--lt-muted);opacity:.8}
.field input:focus{outline:none;border-color:var(--lt-gold);box-shadow:0 0 0 3px var(--lt-gold-line)}
body.garden .field input{background:var(--lt-paper);color:var(--lt-ink);border-color:var(--lt-line)}
body.garden .field input:focus{box-shadow:0 0 0 3px var(--lt-gold-line)}
.error{min-height:18px;margin:12px 0 0;color:var(--lt-pearl);font-size:12px;line-height:1.5}
body.garden .error{color:var(--lt-rose-ink)}
.submit{margin-top:14px}
.alt-link{display:flex;align-items:center;justify-content:center;min-height:44px;margin-top:12px;color:var(--lt-pearl);font-size:13px;text-decoration:underline;text-underline-offset:4px}
body.garden .alt-link{color:var(--lt-ink)}
.foot{position:absolute;z-index:2;bottom:18px;left:50%;transform:translateX(-50%);margin:0;color:var(--lt-muted);font-size:11px;letter-spacing:.04em;white-space:nowrap}
.check{display:flex;gap:10px;align-items:flex-start;margin-top:14px;font-size:13px;line-height:1.5;cursor:pointer}
.check input{flex:0 0 auto;width:18px;height:18px;margin:2px 0 0;accent-color:var(--lt-gold-deep)}
body.garden .check input{accent-color:var(--lt-rose-ink)}
button.alt-link{width:100%;border:0;background:none;padding:0;cursor:pointer}
.btn.primary:disabled{opacity:.55;cursor:not-allowed}
.doc-links{display:flex;justify-content:center;gap:10px;margin:18px 0 0;font-size:12px;color:var(--lt-muted)}
.doc-links a{text-underline-offset:3px}
.notice{margin:0 0 8px;font-size:15px;line-height:1.7}
@media (max-width:680px){.stage{padding:72px 16px 30px;place-items:start center}.stage::after{background:radial-gradient(ellipse 56% 52% at 50% 46%,transparent 0 42%,var(--lt-stage) 82%)}.brand{left:18px;top:16px}.orbit{width:128px;height:168px;opacity:.34}.o1{left:-26px;top:6%}.o2{left:auto;right:-28px;top:9%}.o3{left:auto;right:8%;bottom:2%;width:104px;height:137px}.o4{display:none}.auth-card{width:100%;padding:25px 22px;border-radius:18px}.auth-card h1{margin-bottom:18px}.foot{position:static;transform:none;margin-top:20px;text-align:center;white-space:normal}.divider{margin-top:16px}}
`;

export const AUTH_SKIN_CARD_IMAGES = Object.freeze([
  ['o1', '/assets/auth-skin/card-1.webp'],
  ['o2', '/assets/auth-skin/card-3.webp'],
  ['o3', '/assets/auth-skin/card-4.webp'],
  ['o4', '/assets/auth-skin/card-2.webp'],
]);

// #9504: the Chat-style surface tokens, taken value-for-value from the Chat
// client's own sheets (apps/padiem-chat/static). Each line names the token it
// copies; nothing here is an invented colour. Shared by the brand Chat skin,
// the brandless plain screens and the mail confirmation/recovery screens so a
// client-less visitor sees the same surface as a Chat one.
export const CHAT_GLASS_TOKENS = `
--ui:Pretendard,'Noto Sans KR',Inter,ui-sans-serif,system-ui,-apple-system,'Segoe UI',sans-serif;
--bg:#aeb6bf;
--stage:linear-gradient(180deg,rgba(26,34,42,.20),rgba(255,255,255,.05) 38%,rgba(29,38,47,.20)),radial-gradient(circle at 18% 22%,rgba(255,255,255,.38),transparent 34%),radial-gradient(circle at 76% 62%,rgba(105,156,189,.24),transparent 38%),linear-gradient(135deg,#88939d 0%,#b8c1c8 36%,#d5d9dc 58%,#909aa4 100%);
--text:#17202a;
--muted:#44515d;
--panel-bg:linear-gradient(160deg,rgba(246,249,251,.76),rgba(216,224,229,.56));
--panel-border:rgba(255,255,255,.66);
--panel-shadow:0 30px 90px rgba(17,25,33,.24),inset 0 1px 0 rgba(255,255,255,.62);
--panel-blur:blur(34px) saturate(112%);
--primary-bg:#355977;
--primary-border:#294b64;
--primary-hover-bg:#2e4d67;
--primary-ink:#ffffff;
--primary-focus:#6a9abc;
--focus-ring:rgba(121,188,231,.42);
--input-border:#56616b;
--input-fill:rgba(249,251,252,.94);
--placeholder-ink:#56616b;
--error-ink:#5f2929;
--error-edge:rgba(126,48,48,.24);
--error-canvas:linear-gradient(155deg,rgba(255,249,249,.96),rgba(246,229,229,.90));
--success-ink:#14532d;
--success-edge:rgba(20,83,45,.28);
--success-canvas:rgba(247,251,249,.92);
--wash:rgba(255,255,255,.62);
--veil-line:rgba(255,255,255,.38);
--radius-input:12px;
--google-fill:#ffffff;
--google-stroke:#747775;
--google-font:#1f1f1f;
color-scheme:light`;

// PADIEM Chat skin (b62): the Chat app's own default first-screen look — the
// padiem-glass atmosphere, its glass login panel and the navy primary button
// token (#7162 representative decision). #9504: this replaces the earlier
// flat grey card with the purple accent; every value now comes from Chat's
// token sheets via CHAT_GLASS_TOKENS. Light is the default; `dark` keeps
// riding lt_theme with the Chat dark tokens.
export const AUTH_CHAT_SKIN_CSS = `
@font-face{font-family:'Roboto';font-style:normal;font-weight:500;font-display:swap;src:url('/assets/auth-skin/fonts/Roboto-Medium.latin.woff2') format('woff2');unicode-range:U+0000-00FF,U+0131,U+0152-0153,U+02BB-02BC,U+02C6,U+02DA,U+02DC,U+2000-206F,U+20AC,U+2122,U+2191,U+2193,U+2212,U+2215,U+FEFF,U+FFFD}
@font-face{font-family:'Roboto';font-style:normal;font-weight:500;font-display:swap;src:url('/assets/auth-skin/fonts/Roboto-Medium.latin-ext.woff2') format('woff2');unicode-range:U+0100-02BA,U+02BD-02C5,U+02C7-02CC,U+02CE-02D7,U+02DD-02FF,U+1E00-1E9F,U+1EF2-1EFF,U+2020,U+20A0-20AB,U+20AD-20C4,U+2113,U+2C60-2C7F,U+A720-A7FF}
:root{${CHAT_GLASS_TOKENS}}
body.dark{--bg:#10151c;--stage:none;--panel-bg:#1a232d;--panel-border:#405365;--panel-shadow:0 10px 28px rgba(0,0,0,.28);--panel-blur:none;--text:#edf4fa;--muted:#b4c2d0;--primary-bg:#a2d5f5;--primary-border:#a2d5f5;--primary-hover-bg:#b7e0f7;--primary-ink:#132637;--primary-focus:#8ab4d6;--focus-ring:rgba(159,192,221,.32);--input-border:rgba(255,255,255,.45);--input-fill:rgba(255,255,255,.04);--placeholder-ink:#8ab4d6;--error-ink:#ff9d9d;--error-edge:rgba(255,157,157,.30);--error-canvas:rgba(58,35,35,.55);--success-ink:#a6d9b8;--success-edge:rgba(166,217,184,.30);--success-canvas:rgba(20,83,45,.28);--wash:rgba(255,255,255,.06);--veil-line:#2d3a47;--google-fill:#131314;--google-stroke:#8e918f;--google-font:#e3e3e3;color-scheme:dark}
*{box-sizing:border-box}html,body{min-height:100%}body{margin:0;min-height:100dvh;background-color:var(--bg);background-image:var(--stage);color:var(--text);font-family:var(--ui);-webkit-font-smoothing:antialiased}a{color:inherit}button,input{font:inherit}button,a,input{-webkit-tap-highlight-color:transparent}:focus-visible{outline:2px solid var(--primary-focus);outline-offset:3px}
.stage{position:relative;display:grid;place-items:center;min-height:100dvh;padding:48px 24px}
.brand{position:absolute;z-index:3;left:30px;top:26px;display:inline-flex;align-items:center;gap:8px;min-height:44px;margin:0;padding:0 14px;border:1px solid var(--veil-line);border-radius:999px;background:var(--wash);backdrop-filter:blur(10px);-webkit-backdrop-filter:blur(10px);color:var(--text);font-size:11px;font-weight:700;letter-spacing:.14em}
.brand-mark{display:inline-flex;align-items:center;justify-content:center;flex:0 0 auto;width:22px;height:22px;border:1px solid rgba(255,255,255,.48);border-radius:7px;background:rgba(73,84,94,.52);box-shadow:0 10px 26px rgba(17,25,33,.12),inset 0 1px 0 rgba(255,255,255,.16);color:#ffffff;font-size:12px;font-weight:700;letter-spacing:0}
.auth-card{position:relative;z-index:2;width:min(440px,100%);padding:24px;border:1px solid var(--panel-border);border-radius:18px;background:var(--panel-bg);color:var(--text);box-shadow:var(--panel-shadow);backdrop-filter:var(--panel-blur);-webkit-backdrop-filter:var(--panel-blur)}
.eyebrow{margin:0 0 8px;color:var(--muted);font-size:10px;font-weight:700;letter-spacing:.2em}
h1{margin:0 0 24px;font-family:var(--ui);font-size:25px;line-height:1.3;letter-spacing:-.02em;font-weight:700}
.btn{display:flex;align-items:center;justify-content:center;gap:9px;width:100%;min-height:44px;padding:0 16px;border:1px solid transparent;border-radius:12px;font-family:var(--ui);font-size:15px;font-weight:650;line-height:1.2;text-align:center;text-decoration:none;cursor:pointer}
.btn.primary{background:var(--primary-bg);border-color:var(--primary-border);color:var(--primary-ink)}
.btn.primary:hover{background:var(--primary-hover-bg)}
.btn.google{background:var(--google-fill);color:var(--google-font);border:1px solid var(--google-stroke);font-family:'Roboto',var(--ui);font-weight:500;font-size:14px;line-height:20px}
.btn.google:hover{filter:brightness(1.06)}
.btn.google .g-logo{display:block;flex:0 0 auto;width:18px;height:18px}
.divider{display:flex;align-items:center;gap:12px;margin:20px 0 4px;color:var(--muted);font-size:11px;letter-spacing:.04em}
.divider::before,.divider::after{content:'';flex:1;height:1px;background:var(--veil-line)}
.field{display:grid;gap:7px;margin-top:14px;color:var(--text);font-size:12px;font-weight:600}
.field small{color:var(--muted);font-size:11px;font-weight:400}
.field input{width:100%;height:48px;padding:0 14px;border:1px solid var(--input-border);border-radius:12px;background:var(--input-fill);color:var(--text);font-size:15px;font-weight:400}
.field input::placeholder{color:var(--placeholder-ink);opacity:1}
.field input:focus{outline:none;border-color:var(--primary-focus);box-shadow:0 0 0 3px var(--focus-ring)}
.error{min-height:18px;margin:12px 0 0;padding:10px 12px;border:1px solid var(--error-edge);border-radius:12px;background:var(--error-canvas);color:var(--error-ink);font-size:12px;line-height:1.5}
.error:empty{display:none}
.submit{margin-top:14px}
.alt-link{display:flex;align-items:center;justify-content:center;min-height:44px;margin-top:12px;color:var(--text);font-size:13px;text-decoration:underline;text-underline-offset:4px}
.foot{position:absolute;z-index:2;bottom:18px;left:50%;transform:translateX(-50%);margin:0;padding:6px 14px;border:1px solid var(--veil-line);border-radius:999px;background:var(--wash);backdrop-filter:blur(10px);-webkit-backdrop-filter:blur(10px);color:var(--muted);font-size:11px;letter-spacing:.04em;white-space:nowrap}
.check{display:flex;gap:10px;align-items:flex-start;margin-top:14px;font-size:13px;line-height:1.5;cursor:pointer}
.check input{flex:0 0 auto;width:18px;height:18px;margin:2px 0 0;accent-color:var(--primary-bg)}
button.alt-link{width:100%;border:0;background:none;padding:0;cursor:pointer}
.btn.primary:disabled{opacity:.55;cursor:not-allowed}
.doc-links{display:flex;justify-content:center;gap:10px;margin:18px 0 0;font-size:12px;color:var(--muted)}
.doc-links a{text-underline-offset:3px}
.notice{margin:0 0 8px;font-size:15px;line-height:1.7}
@media (max-width:680px){.stage{padding:72px 16px 30px;place-items:start center}.brand{left:18px;top:16px}.auth-card{width:100%;padding:22px 20px}.auth-card h1{margin-bottom:18px}.foot{position:static;transform:none;margin-top:20px;text-align:center;white-space:normal}.divider{margin-top:16px}}
`;

export const AUTH_CHAT_COMPLETE_CSS = '.auth-card h1{margin-bottom:12px}.done-lead{margin:0 0 6px;color:var(--muted);font-size:14px;line-height:1.6}.done-email{margin:0 0 24px;font-size:17px;font-weight:600;line-height:1.4;overflow-wrap:anywhere}.done-mail{margin:0 0 20px;padding:10px 12px;border:1px solid var(--success-edge);border-radius:12px;background:var(--success-canvas);color:var(--success-ink);font-size:13px;line-height:1.6;text-align:center}.done-note{margin:14px 0 0;color:var(--muted);font-size:12px;line-height:1.5;text-align:center}';

const shell = ({ brand, headingId, title, lang, theme, body, head = '' }) => {
  const css = brand.skin === 'chat' ? AUTH_CHAT_SKIN_CSS : AUTH_SKIN_CSS;
  const images = brand.orbit === false
    ? ''
    : AUTH_SKIN_CARD_IMAGES.map(([cls, src]) => `<img class="orbit ${cls}" src="${esc(src)}" alt="" width="240" height="316">`).join('');
  const suffix = brand.wordmarkSuffix ? `<small>${esc(brand.wordmarkSuffix)}</small>` : '';
  // #9504: the Chat skin carries the small rounded brand mark the Chat app's
  // own header shows; the LoveTree skin keeps its exact bytes.
  const mark = brand.skin === 'chat' ? '<span class="brand-mark" aria-hidden="true">P</span>' : '';
  return `<!doctype html><html lang="${esc(displayLang(lang))}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>${esc(title)}</title><meta name="referrer" content="no-referrer"><style>${css}</style>${head}</head><body class="${esc(theme)}"><div class="stage">${images}<p class="brand">${mark}<span>${esc(brand.wordmark)}</span>${suffix}</p><main class="auth-card" aria-labelledby="${esc(headingId)}">${body}</main><p class="foot">${esc(padiemAccountLine(lang))}</p></div></body></html>`;
};

const hiddenTheme = (theme) => `<input type="hidden" name="lt_theme" value="${esc(theme)}">`;

const emailField = (s) => `<label class="field" for="email">${esc(s.email)}<input id="email" name="email" type="email" required maxlength="255" autocomplete="username"></label>`;
const passwordField = (s, autocomplete) => `<label class="field" for="password">${esc(s.password)}<input id="password" name="password" type="password" required maxlength="128" autocomplete="${esc(autocomplete)}"></label>`;

// #7818: the shared privacy/terms links shown below every login and signup screen.
const docLinks = (s) => `<nav class="doc-links" aria-label="legal"><a href="/privacy">${esc(s.privacyLabel)}</a><span aria-hidden="true">·</span><a href="/terms">${esc(s.termsLabel)}</a></nav>`;
const hiddenBrand = (brand) => `<input type="hidden" name="brand" value="${esc(brand.id)}">`;
const hiddenCarry = (carry) => carry ? `<input type="hidden" name="carry" value="${esc(carry)}">` : '';
// #7818: self-declared 14-or-older confirmation. The browser disables the
// submit until the box is checked; the server refuses without it.
const ageField = (s, extraClass = '') => `<label class="check${extraClass}" for="ageConfirm"><input id="ageConfirm" name="age_confirm" value="yes" type="checkbox"><span>${esc(s.ageConfirm)} <small>${esc(s.ageRequired)}</small></span></label>`;
const ageGateScript = `<script>(function(){var c=document.getElementById("ageConfirm"),b=document.getElementById("signupSubmit");if(!c||!b)return;var t=function(){b.disabled=!c.checked};c.addEventListener("change",t);t()})();<\/script>`;
// #7818 follow-up: the age screen sends once. A second click or Enter is
// ignored so a double submit never lands on an error page.
const ageSubmitOnceScript = `<script>(function(){var b=document.getElementById("signupSubmit");if(!b||!b.form)return;var s=false;b.form.addEventListener("submit",function(e){if(s){e.preventDefault();return}s=true;setTimeout(function(){b.disabled=true},0)})})();<\/script>`;
const under14Button = (s) => `<button class="alt-link" type="submit" name="under14" value="1">${esc(s.under14)}</button>`;

// The way back to the service, on the brands that switch it on (`returnLink`).
// The address comes from the caller: the registered redirect's own origin.
const returnLink = (s, href) => href ? `<a class="alt-link" href="${esc(href)}">${esc(s.completeAction)}</a>` : '';

export function brandLoginPage({ brand, theme, lang, googleHref, formAction, signupHref, message = '', showGoogle = true, returnHref = '' }) {
  const s = brand.strings[displayLang(lang)] || brand.strings.ko;
  const google = showGoogle && googleHref
    ? `<a class="btn google" href="${esc(googleHref)}"><img class="g-logo" src="/assets/auth-skin/googleg-standard-color.svg" alt="" width="18" height="18">${esc(s.google)}</a><div class="divider"><span>${esc(s.divider)}</span></div>`
    : '';
  const body = `<p class="eyebrow">${esc(s.eyebrow)}</p><h1 id="login-title">${esc(s.loginTitle)}</h1>${google}<form method="post" action="${esc(formAction)}">${hiddenTheme(theme)}${emailField(s)}${passwordField(s, 'current-password')}<p class="error" role="alert">${esc(message)}</p><button class="btn primary submit" type="submit">${esc(s.loginSubmit)}</button></form><a class="alt-link" href="${esc(signupHref)}">${esc(s.loginAlt)}</a>${returnLink(s, returnHref)}${docLinks(s)}`;
  return shell({ brand, headingId: 'login-title', title: `${s.loginTitle} · ${brand.wordmark}`, lang, theme, body });
}

export function brandSignupPage({ brand, theme, lang, formAction, loginHref, message = '', carry = '', returnHref = '' }) {
  const s = brand.strings[displayLang(lang)] || brand.strings.ko;
  const body = `<p class="eyebrow">${esc(s.eyebrow)}</p><h1 id="signup-title">${esc(s.signupTitle)}</h1><form method="post" action="${esc(formAction)}">${hiddenTheme(theme)}${hiddenBrand(brand)}${hiddenCarry(carry)}<label class="field" for="name">${esc(s.name)} <small>${esc(s.optional)}</small><input id="name" name="name" type="text" maxlength="160" autocomplete="name"></label>${emailField(s)}${passwordField(s, 'new-password')}${ageField(s)}<p class="error" role="alert">${esc(message)}</p><button id="signupSubmit" class="btn primary submit" type="submit">${esc(s.signupSubmit)}</button>${under14Button(s)}</form>${loginHref ? `<a class="alt-link" href="${esc(loginHref)}">${esc(s.signupAlt)}</a>` : ''}${returnLink(s, returnHref)}${docLinks(s)}${ageGateScript}`;
  return shell({ brand, headingId: 'signup-title', title: `${s.signupTitle} · ${brand.wordmark}`, lang, theme, body });
}

// #7818 PR 2: the age gate has its own wording. The email signup screens from
// PR 1 keep theirs; only the gate and its under-14 notice use these strings.
export const AGE_CONFIRM_TEXT = Object.freeze({
  ko: Object.freeze({
    title: '나이 확인',
    lead: 'PADIEM 계정을 쓰려면 만 14세 이상인지 한 번만 확인해 주세요.',
    submit: '확인하고 계속',
    notice: '안내',
  }),
  en: Object.freeze({
    title: 'Confirm your age',
    lead: 'Please confirm once that you are 14 or older to use your PADIEM account.',
    submit: 'Confirm and continue',
    notice: 'Notice',
  }),
});

// #7818 PR 2: the same check as brandSignupPage for an external login whose
// account does not exist yet (or has no confirmation). No credential fields:
// the identity was already verified at the OAuth callback and stays on the
// server; the form carries only the opaque handle.
export function brandAgeConfirmPage({ brand, theme, lang, formAction, handle, message = '' }) {
  const s = brand.strings[displayLang(lang)] || brand.strings.ko;
  const t = AGE_CONFIRM_TEXT[displayLang(lang)] || AGE_CONFIRM_TEXT.en;
  const body = `<p class="eyebrow">${esc(s.eyebrow)}</p><h1 id="age-confirm-title">${esc(t.title)}</h1><p class="notice">${esc(t.lead)}</p><form method="post" action="${esc(formAction)}">${hiddenTheme(theme)}${hiddenBrand(brand)}<input type="hidden" name="handle" value="${esc(handle)}">${ageField(s, ' age-screen')}<p class="error" role="alert">${esc(message)}</p><button id="signupSubmit" class="btn primary submit" type="submit">${esc(t.submit)}</button>${under14Button(s)}</form>${docLinks(s)}${ageGateScript}${ageSubmitOnceScript}`;
  const ageCss = brand.skin === 'chat' ? AGE_CONFIRM_CHAT_CSS : AGE_CONFIRM_LOVETREE_CSS;
  return shell({ brand, headingId: 'age-confirm-title', title: `${t.title} · ${brand.wordmark}`, lang, theme, body, head: `<style>${ageCss}</style>` });
}

// #7818 PR 2: the under-14 notice shown from the gate. PR 1's brandUnderagePage
// keeps its signup wording; this one uses the notice title with the same body.
export function brandAgeNoticePage({ brand, theme, lang }) {
  const s = brand.strings[displayLang(lang)] || brand.strings.ko;
  const t = AGE_CONFIRM_TEXT[displayLang(lang)] || AGE_CONFIRM_TEXT.en;
  const body = `<p class="eyebrow">${esc(s.eyebrow)}</p><h1 id="age-notice-title">${esc(t.notice)}</h1><p class="notice" role="alert">${esc(s.under14Notice)}</p>${docLinks(s)}`;
  return shell({ brand, headingId: 'age-notice-title', title: `${t.notice} · ${brand.wordmark}`, lang, theme, body });
}

// #7818: shown when the visitor picks "under 14" instead of confirming.
// No account is created from this screen.
export function brandUnderagePage({ brand, theme, lang, signupHref }) {
  const s = brand.strings[displayLang(lang)] || brand.strings.ko;
  const body = `<p class="eyebrow">${esc(s.eyebrow)}</p><h1 id="signup-title">${esc(s.signupTitle)}</h1><p class="notice" role="alert">${esc(s.under14Notice)}</p>${signupHref ? `<a class="alt-link" href="${esc(signupHref)}">${esc(s.under14Back)}</a>` : ''}${docLinks(s)}`;
  return shell({ brand, headingId: 'signup-title', title: `${s.signupTitle} · ${brand.wordmark}`, lang, theme, body });
}

// Rules for the signup confirmation screen only (#7679). They travel in that
// page's own style element so the login and signup screens keep their bytes.
export const AUTH_SKIN_COMPLETE_CSS = '.auth-card h1{margin-bottom:12px}.done-lead{margin:0 0 6px;color:var(--lt-muted);font-size:14px;line-height:1.6}.done-email{margin:0 0 24px;font-size:17px;font-weight:600;line-height:1.4;overflow-wrap:anywhere}.done-mail{margin:0 0 20px;padding:10px 12px;border:1px solid var(--lt-line);border-radius:12px;background:rgba(255,255,255,.06);color:var(--lt-pearl);font-size:13px;line-height:1.6;text-align:center}.done-note{margin:14px 0 0;color:var(--lt-muted);font-size:12px;line-height:1.5;text-align:center}';

// #9504: the shared surface for the screens that never know a client — the
// email confirmation link, the password recovery pages. Same tokens, same
// glass panel and the same navy primary button as the Chat brand skin; only
// the simpler markup around them differs.
export const CHAT_GLASS_PAGE_CSS = `
:root{${CHAT_GLASS_TOKENS}}
*{box-sizing:border-box}html,body{min-height:100%}
body{margin:0;min-height:100dvh;display:flex;align-items:center;justify-content:center;padding:24px;background-color:var(--bg);background-image:var(--stage);background-attachment:fixed;background-size:cover;background-position:center;color:var(--text);font-family:var(--ui);-webkit-font-smoothing:antialiased}
main{width:100%;max-width:400px;padding:24px;border:1px solid var(--panel-border);border-radius:18px;background:var(--panel-bg);color:var(--text);box-shadow:var(--panel-shadow);backdrop-filter:var(--panel-blur);-webkit-backdrop-filter:var(--panel-blur)}
h1{margin:0 0 16px;font-size:25px;line-height:1.3;letter-spacing:-.02em;font-weight:700}
p{margin:0 0 14px;font-size:15px;line-height:1.7;word-break:keep-all;color:var(--text)}
button{display:flex;align-items:center;justify-content:center;width:100%;min-height:44px;margin:14px 0 0;padding:0 16px;border:1px solid var(--primary-border);border-radius:12px;background:var(--primary-bg);color:var(--primary-ink);font-family:var(--ui);font-size:15px;font-weight:650;cursor:pointer}
button:hover{background:var(--primary-hover-bg)}
button:disabled{opacity:.55;cursor:not-allowed}
input{width:100%;box-sizing:border-box;padding:11px 14px;border:1px solid var(--input-border);border-radius:12px;background:var(--input-fill);color:var(--text);font-size:15px}
input:focus{outline:none;border-color:var(--primary-focus);box-shadow:0 0 0 3px var(--focus-ring)}
label{display:block;margin:12px 0 4px;font-size:12px;font-weight:600;color:var(--muted)}
#result{display:none;margin:14px 0 0;padding:10px 12px;border-radius:12px;font-size:14px;line-height:1.6;word-break:keep-all}
#result.ok{display:block;border:1px solid var(--success-edge);background:var(--success-canvas);color:var(--success-ink)}
#result.error{display:block;border:1px solid var(--error-edge);background:var(--error-canvas);color:var(--error-ink)}
.hint{font-size:13px;color:var(--muted)}
@media (max-width:680px){body{align-items:flex-start}main{margin:16px 12px;max-width:none}}
`;

export function brandSignupCompletePage({ brand, theme, lang, email, continueHref, mailNotice = false, resend = '', resendStatus = '', resendAction = '/signup/confirmation/resend' }) {
  const s = brand.strings[displayLang(lang)] || brand.strings.ko;
  const text = signupCompleteText(lang);
  const body = `<p class="eyebrow">${esc(s.eyebrow)}</p>${signupCompleteBody({ text, action: s.completeAction, email, href: continueHref, buttonClass: 'btn primary', headingId: 'signup-complete-title', mailNotice, resend, resendStatus, resendAction })}`;
  const completeCss = (brand.skin === 'chat' ? AUTH_CHAT_COMPLETE_CSS : AUTH_SKIN_COMPLETE_CSS) + (resend ? SIGNUP_RESEND_CSS : '');
  // While the confirmation mail is named, the person leaves by the primary
  // button; the timed refresh stays on the screens that have no mail notice.
  return shell({ brand, headingId: 'signup-complete-title', title: `${text.title} · ${brand.wordmark}`, lang, theme, body, head: `${mailNotice ? '' : signupCompleteRefresh(continueHref)}<style>${completeCss}</style>` });
}
