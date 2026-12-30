/** Sign-in, registration, recovery-code reset, and one-time recovery display modal backed by ALTCHA PBKDF2 PoW. */
import { ModalFrame } from "./ModalFrame";
import { useId, useState, type FormEvent } from "react";
import { Loader2, X } from "lucide-react";
import "altcha/external";
import "altcha/altcha.css";
import type {} from "altcha/types/react";
import Pbkdf2Worker from "altcha/workers/pbkdf2?worker";
import { AUTH_CHALLENGE_URL, loginAccount, registerAccount, resetAuthPassword } from "../api/client";
import { APP_NAME, MINIMUM_AGE } from "../config/brand";
import type { AuthUser } from "../types/api";
import type { LegalModalTab } from "./LegalModal";

$altcha.algorithms.set("PBKDF2/SHA-256", () => new Pbkdf2Worker());

export type AuthModalMode = "login" | "register";
type Mode = AuthModalMode | "reset";

interface AuthModalProps {
  open: boolean;
  initialMode?: AuthModalMode;
  onClose: () => void;
  onAuthenticated: (user: AuthUser, mode: AuthModalMode) => void;
  onOpenLegalModal: (type: LegalModalTab) => void;
}

const control = "mt-1 block w-full rounded-lg border border-slate-500 bg-[var(--bg-elevated)] px-3 py-2 text-sm";
const primary = "min-h-11 w-full rounded-lg bg-blue-700 px-4 py-2 text-sm font-semibold text-white hover:bg-blue-800 disabled:opacity-50";

export function AuthChallenge() {
  return <altcha-widget challenge={AUTH_CHALLENGE_URL} style={{
    "--altcha-color-base": "var(--bg-elevated)",
    "--altcha-color-base-content": "var(--text-primary)",
    "--altcha-border-color": "var(--border-strong)",
  }} />;
}

export function AuthModal(props: AuthModalProps) {
  return props.open ? <AuthDialog key={props.initialMode} {...props} /> : null;
}

function AuthDialog({ initialMode = "login", onAuthenticated, onClose, onOpenLegalModal }: AuthModalProps) {
  const [mode, setMode] = useState<Mode>(initialMode);
  const [requestCount, setRequestCount] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [recovery, setRecovery] = useState<{ user: AuthUser; codes: string[] } | null>(null);
  const [savedCodes, setSavedCodes] = useState(false);
  const termsId = useId();
  const title = recovery
    ? "Save your recovery codes"
    : { login: `Sign In to ${APP_NAME}`, register: `Create ${APP_NAME} Account`, reset: "Reset password" }[mode];

  function selectMode(next: Mode) {
    setMode(next);
    setError("");
    setNotice("");
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const username = String(form.get("username") ?? "").trim();
    const password = String(form.get("password") ?? "");
    const altcha = String(form.get("altcha") ?? "");
    setError("");
    if (!altcha) {
      setError("Complete the bot check before proceeding.");
      return;
    }
    if (mode !== "login" && password !== form.get("confirm")) {
      setError("Passwords do not match.");
      return;
    }
    setBusy(true);
    try {
      if (mode === "reset") {
        await resetAuthPassword({
          username, altcha, new_password: password,
          recovery_code: String(form.get("recovery_code") ?? ""),
        });
        selectMode("login");
        setNotice("Password reset. Sign in with your new password.");
      } else if (mode === "register") {
        const result = await registerAccount({
          username, password, altcha, terms_accepted: form.has("terms_accepted"),
        });
        if (result.user) {
          setRecovery({ user: result.user, codes: result.recovery_codes });
        }
      } else {
        const result = await loginAccount({ username, password, altcha });
        if (result.user) {
          onAuthenticated(result.user, "login");
          onClose();
        }
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "The request could not be completed.");
    } finally {
      // Remount ALTCHA after each submit because solved PoW challenges are single-use.
      setRequestCount((value) => value + 1);
      setBusy(false);
    }
  }

  function downloadCodes() {
    if (!recovery) return;
    const body = `${APP_NAME} recovery codes for ${recovery.user.username}\n\n${recovery.codes.join("\n")}\n`;
    const url = URL.createObjectURL(new Blob([body], { type: "text/plain;charset=utf-8" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = `${APP_NAME.toLowerCase()}-recovery-codes.txt`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  return (
    <ModalFrame
      titleId="auth-modal-title"
      onClose={onClose}
      dismissOnBackdrop={false}
      dismissOnEscape={!recovery && !busy}
      className="max-w-md overflow-y-auto overscroll-contain p-5"
    >
      <div className="mb-4 flex items-center justify-between">
        <h2 id="auth-modal-title" className="text-base font-semibold">{title}</h2>
        {!recovery && <button type="button" className="grid h-9 w-9 place-content-center rounded-lg hover:bg-[var(--bg-hover)]" onClick={onClose} disabled={busy} aria-label="Close authentication modal"><X size={18} /></button>}
      </div>
      {recovery ? (
        <div className="space-y-4">
          <p className="text-sm">Each code resets your password once. Save these now. You can only view them here.</p>
          <ul className="grid grid-cols-2 gap-2 rounded-lg bg-[var(--bg-elevated)] p-3 font-mono text-xs">
            {recovery.codes.map((code) => <li key={code}>{code}</li>)}
          </ul>
          <button type="button" className="underline" onClick={downloadCodes}>Download .txt</button>
          <label className="block text-sm"><input name="confirmedRecoveryCodes" type="checkbox" checked={savedCodes} onChange={(event) => setSavedCodes(event.target.checked)} /> I saved my recovery codes</label>
          <button type="button" className={primary} disabled={!savedCodes} onClick={() => {
            onAuthenticated(recovery.user, "register");
            onClose();
          }}>Continue</button>
        </div>
      ) : (
        <>
          <div className="mb-4 flex flex-wrap gap-1 rounded-lg bg-[var(--bg-elevated)] p-1 text-xs" role="group" aria-label="Authentication options">
            {([["login", "Sign In"], ["register", "Create Account"], ["reset", "Reset password"]] as const).map(([key, label]) => (
              <button key={key} type="button" disabled={busy} aria-pressed={mode === key}
                onClick={() => selectMode(key)}
                className="min-h-10 flex-1 whitespace-nowrap rounded-md px-2 font-semibold text-[var(--text-secondary)] transition hover:bg-[var(--bg-hover)] aria-pressed:bg-[var(--bg-panel)] aria-pressed:text-sky-800 aria-pressed:shadow-sm dark:aria-pressed:text-sky-300">
                {label}
              </button>
            ))}
          </div>
          {notice && <p role="status" className="mb-3 text-sm">{notice}</p>}
          <form key={mode} onSubmit={submit} className="space-y-4 text-sm">
            <label className="block">Username
              <input autoFocus required name="username" autoComplete="username" className={control} maxLength={mode === "register" ? 24 : 64} pattern={mode === "register" ? "[A-Za-z0-9_]{3,24}" : undefined} />
            </label>
            {mode === "register" && <p className="text-xs text-[var(--text-secondary)]">Use 3–24 letters, numbers or underscores. Choose a password with at least 12 characters.</p>}
            {mode === "reset" && <label className="block">Recovery code
              <input required name="recovery_code" autoComplete="off" maxLength={32} className={control} />
            </label>}
            <label className="block">{mode === "reset" ? "New password" : "Password"}
              <input required name="password" type="password" autoComplete={mode === "login" ? "current-password" : "new-password"} minLength={mode === "login" ? undefined : 12} maxLength={256} className={control} />
            </label>
            {mode !== "login" && <label className="block">Confirm password
              <input required name="confirm" type="password" autoComplete="new-password" minLength={12} maxLength={256} className={control} />
            </label>}
            {mode === "register" && (
              <div className="space-y-2 rounded-lg border border-line p-3 text-xs text-ink">
                <label className="flex items-start gap-2">
                  <input required type="checkbox" name="eligible" className="mt-0.5 shrink-0" />
                  <span>I am at least {MINIMUM_AGE} years old and am not located in the EU/EEA.</span>
                </label>
                <div className="flex items-start gap-2">
                  <input required type="checkbox" id={termsId} name="terms_accepted"
                    aria-labelledby={`${termsId}-label`} className="mt-0.5 shrink-0" />
                  <span id={`${termsId}-label`}>
                    <label htmlFor={termsId}>I agree to the </label>
                    <a href="#terms" className="underline underline-offset-2"
                      onClick={(event) => { event.preventDefault(); onOpenLegalModal("terms"); }}>Terms of Service</a>
                    <label htmlFor={termsId}> and acknowledge that I have read the </label>
                    <a href="#privacy" className="underline underline-offset-2"
                      onClick={(event) => { event.preventDefault(); onOpenLegalModal("privacy"); }}>Privacy Policy</a>
                    <label htmlFor={termsId}>.</label>
                  </span>
                </div>
              </div>
            )}
            <div className="my-4"><AuthChallenge key={requestCount} /></div>
            {error && <p role="alert" className="rounded-lg bg-rose-100 p-2 text-rose-900 dark:bg-rose-950 dark:text-rose-200">{error}</p>}
            <button type="submit" disabled={busy} className={primary} data-testid="auth-submit-btn">
              {busy && <Loader2 size={14} className="mr-2 inline animate-spin" />}
              {{ login: "Sign In", register: "Create Account", reset: "Reset password" }[mode]}
            </button>
          </form>
        </>
      )}
    </ModalFrame>
  );
}
