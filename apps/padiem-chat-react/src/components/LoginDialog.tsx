import { useState, type FormEvent } from "react";
import { loginWithPassword } from "../api/chatApi";
import { Modal } from "./Modal";
import { useLocale } from "../i18n/LocaleProvider";

interface LoginDialogProps {
  open: boolean;
  onClose: () => void;
  onSignedIn: () => void;
}

/**
 * #5298 — the sign-in surface.
 *
 * The clone has no authentication of its own. This dialog posts to the
 * operational password route and the operational session cookie decides the
 * rest. The element ids and classes are the operational ones, so the approved
 * styling applies unchanged.
 */
export function LoginDialog({ open, onClose, onSignedIn }: LoginDialogProps) {
  const { t } = useLocale();
  const [identifier, setIdentifier] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [movedUrl, setMovedUrl] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    setMovedUrl(null);
    try {
      await loginWithPassword(identifier.trim(), password);
      setPassword("");
      onSignedIn();
      onClose();
    } catch (failure) {
      const loginUrl = (failure as { loginUrl?: unknown } | null)?.loginUrl;
      if (typeof loginUrl === "string" && loginUrl) setMovedUrl(loginUrl);
      setError(
        failure instanceof Error && failure.message
          ? failure.message
          : t("auth-login-failed") || "로그인 정보를 확인해 주세요.",
      );
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      open={open}
      onClose={onClose}
      className="auth-dialog"
      labelledBy="authDialogTitle"
    >
      <div className="auth-panel">
        <div className="auth-header">
          <div>
            <p>{t("auth-kicker") || "Padiem Account"}</p>
            <h2 id="authDialogTitle">{t("auth-title") || "로그인 / 회원가입"}</h2>
          </div>
          <button
            className="auth-close"
            id="authDialogClose"
            type="button"
            aria-label={t("auth-close") || "로그인 창 닫기"}
            onClick={onClose}
          >
            ×
          </button>
        </div>
        <form className="auth-form" id="passwordLoginForm" onSubmit={submit}>
          <h3>{t("auth-password-login") || "아이디로 로그인"}</h3>
          <label htmlFor="passwordLoginIdentifier">
            {t("auth-identifier") || "아이디 또는 이메일"}
          </label>
          <input
            id="passwordLoginIdentifier"
            name="identifier"
            type="text"
            autoComplete="username"
            maxLength={320 /* # tier-limit-keep: 3 로그인 식별자 수신 형식 */}
            required
            value={identifier}
            onChange={(event) => setIdentifier(event.target.value)}
          />
          <label htmlFor="passwordLoginPassword">{t("auth-password") || "비밀번호"}</label>
          <input
            id="passwordLoginPassword"
            name="password"
            type="password"
            autoComplete="current-password"
            maxLength={128 /* # tier-limit-keep: 3 서버 비밀번호 검증 길이 */}
            required
            value={password}
            onChange={(event) => setPassword(event.target.value)}
          />
          {error ? (
            <p className="auth-error" id="passwordLoginError" role="alert">
              {error}
            </p>
          ) : null}
          {movedUrl ? (
            <a className="auth-primary" id="passwordLoginMovedLink" href={movedUrl}>
              공통 로그인으로 이동
            </a>
          ) : null}
          <button className="auth-primary" id="passwordLoginSubmit" type="submit" disabled={busy}>
            {t("auth-login") || "로그인"}
          </button>
        </form>
      </div>
    </Modal>
  );
}
