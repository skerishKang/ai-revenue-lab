// One confirmation screen after an email signup (#7679).
//
// The signup is already finished when this renders: the account, the one-time
// code and the cleared login cookie are exactly what the immediate redirect
// carried before. The screen only tells the person which address they signed
// up with, then returns them to the service on its own or by the button.
export const SIGNUP_COMPLETE_DELAY_SECONDS = 5;

const TEXT = Object.freeze({
  ko: Object.freeze({
    title: '가입했어요',
    lead: '이 이메일로 로그인하시면 됩니다.',
    mailNotice: '확인 메일을 보냈어요. 메일함에서 링크를 눌러 주세요. (7일 동안 쓸 수 있어요) 누르지 않아도 계정은 그대로 쓸 수 있어요.',
    resend: '메일이 안 왔나요? 다시 보내기',
    resent: '확인 메일을 다시 보냈어요.',
    resendUnavailable: '지금은 다시 보낼 수 없어요. 잠시 후 다시 시도해 주세요.',
    resendExpired: '안내가 만료되었어요. 다시 로그인해 주세요.',
    action: '서비스로 돌아가기',
    auto: `${SIGNUP_COMPLETE_DELAY_SECONDS}초 뒤 자동으로 이동합니다.`,
  }),
  en: Object.freeze({
    title: 'You are signed up',
    lead: 'Use this email to sign in from now on.',
    mailNotice: 'We sent you a confirmation email. Please open the link in it. (Valid for 7 days) You can keep using your account even without confirming.',
    resend: "Didn't get the email? Send it again",
    resent: 'We sent the confirmation email again.',
    resendUnavailable: 'This cannot be sent again right now. Please try again shortly.',
    resendExpired: 'This notice has expired. Please sign in again.',
    action: 'Return to the service',
    auto: `You will be taken back in ${SIGNUP_COMPLETE_DELAY_SECONDS} seconds.`,
  }),
});

export function signupCompleteText(lang) {
  return TEXT[lang === 'ko' ? 'ko' : 'en'];
}

// Enough of the address to recognise it, not enough to read it off a screen.
export function maskEmail(email) {
  const value = String(email ?? '');
  const at = value.lastIndexOf('@');
  if (at < 1) return '***';
  const local = [...value.slice(0, at)];
  return `${local.slice(0, local.length > 2 ? 2 : 1).join('')}***${value.slice(at)}`;
}

const esc = (value) => String(value)
  .replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;')
  .replaceAll('"', '&quot;').replaceAll("'", '&#39;');

// The return address is a registered redirect URI plus the code and state the
// redirect would have carried; it is only ever written as an escaped attribute.
// A screen that names the confirmation mail waits for the person to leave by
// the primary button, so it never carries the timed refresh.
export const signupCompleteRefresh = (href) =>
  `<meta http-equiv="refresh" content="${SIGNUP_COMPLETE_DELAY_SECONDS};url=${esc(href)}">`;

export const signupCompleteBody = ({ text, action, email, href, buttonClass, headingId = '', mailNotice = false, resend = '', resendStatus = '', resendAction = '/signup/confirmation/resend' }) =>
  `<h1${headingId ? ` id="${esc(headingId)}"` : ''}>${esc(text.title)}</h1><p class="done-lead">${esc(text.lead)}</p><p class="done-email">${esc(maskEmail(email))}</p>${mailNotice ? `<p class="done-mail">${esc(text.mailNotice)}</p>` : ''}${resend ? `<form method="post" action="${esc(resendAction)}"><input type="hidden" name="resend" value="${esc(resend)}"><button class="link" type="submit">${esc(text.resend)}</button></form>` : ''}${resendStatus ? `<p class="done-note" role="status">${esc(resendStatus)}</p>` : ''}<a class="${esc(buttonClass)}" href="${esc(href)}">${esc(action)}</a>${mailNotice ? '' : `<p class="done-note">${esc(text.auto)}</p>`}`;

// Only this screen carries these rules, so every other plain screen keeps its
// bytes.
// The resend button only exists while a reserved mail is being offered, so its
// rules are appended only then; the switch-off screen keeps its exact bytes.
export const SIGNUP_RESEND_CSS = 'button.link{display:block;width:auto;margin:12px auto 0;padding:0;border:0;background:none;font:inherit;font-size:13px;color:inherit;text-decoration:underline;text-underline-offset:3px;cursor:pointer;opacity:.9}';

export const PLAIN_SIGNUP_COMPLETE_CSS = 'h1{margin-bottom:12px}.done-lead{margin:0 0 6px;text-align:center;font-size:14px;color:var(--muted)}.done-email{margin:0 0 20px;text-align:center;font-size:16px;font-weight:600;overflow-wrap:anywhere}.done-mail{margin:0 0 20px;padding:10px 12px;border:1px solid var(--success-edge);border-radius:12px;background:var(--success-canvas);color:var(--success-ink);font-size:13px;line-height:1.6;text-align:center}.done-note{margin:12px 0 0;text-align:center;font-size:12px;color:var(--muted)}';
