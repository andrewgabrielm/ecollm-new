import { useEffect, useState } from "react";
import { ApiError, type AuthUser, type ChatApi } from "../api/client";

const MIN_PASSWORD = 8;

/** Full-page sign-in / registration shown until a session exists. */
export function AuthGate({
  api,
  onAuthenticated,
  notice,
}: {
  api: ChatApi;
  onAuthenticated: (user: AuthUser) => void;
  notice?: string;
}) {
  const [mode, setMode] = useState<"login" | "register">("login");
  // Only the very first account is created here (it becomes the device
  // owner); afterwards the owner adds accounts from Settings → Account.
  const [registrationOpen, setRegistrationOpen] = useState(false);
  useEffect(() => {
    void api
      .getAuthStatus()
      .then((status) => {
        setRegistrationOpen(status.registration_open);
        if (status.registration_open) setMode("register");
      })
      .catch(() => setRegistrationOpen(false));
  }, [api]);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const registering = mode === "register";
  const tooShort = password.length > 0 && password.length < MIN_PASSWORD;
  const mismatch = registering && confirm.length > 0 && confirm !== password;
  const ready =
    username.trim().length > 0 &&
    password.length >= MIN_PASSWORD &&
    (!registering || confirm === password);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (!ready || busy) return;
    setBusy(true);
    setError("");
    try {
      if (registering) {
        try {
          await api.register(username.trim(), password);
        } catch (failure) {
          setError(
            failure instanceof ApiError && failure.code === "network"
              ? failure.message
              : "That username is taken or invalid. Try another.",
          );
          return;
        }
      }
      const session = await api.login(username.trim(), password);
      setPassword("");
      setConfirm("");
      onAuthenticated(session);
    } catch (failure) {
      setError(
        failure instanceof ApiError &&
          (failure.code === "network" || failure.code === "rate_limited")
          ? failure.message
          : "Incorrect username or password.",
      );
    } finally {
      setBusy(false);
    }
  }

  function switchMode() {
    setMode(registering ? "login" : "register");
    setError("");
    setConfirm("");
  }

  return (
    <div className="auth-page">
      <main className="auth-card" aria-labelledby="auth-gate-title">
        <div className="auth-brand">
          <img src="/icon.svg" width="40" height="40" alt="" />
          <span>ecolm</span>
        </div>
        <h1 id="auth-gate-title">
          {registering ? "Create your account" : "Welcome back"}
        </h1>
        <p className="auth-lede">
          {registering
            ? "This first account becomes the device owner: it can add other accounts and download models. Each account keeps its own chats and settings."
            : "Sign in to pick up where you left off."}
        </p>
        {notice && (
          <p className="settings-notice" role="status">
            {notice}
          </p>
        )}
        <form onSubmit={(e) => void submit(e)} noValidate>
          <label htmlFor="auth-gate-username">Username</label>
          <input
            id="auth-gate-username"
            type="text"
            autoComplete="username"
            autoFocus
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            maxLength={64}
            required
            disabled={busy}
          />
          <label htmlFor="auth-gate-password">Password</label>
          <div className="password-field">
            <input
              id="auth-gate-password"
              type={showPassword ? "text" : "password"}
              autoComplete={registering ? "new-password" : "current-password"}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              minLength={MIN_PASSWORD}
              maxLength={256}
              required
              disabled={busy}
              aria-describedby="auth-password-help"
              aria-invalid={tooShort}
            />
            <button
              type="button"
              className="quiet"
              onClick={() => setShowPassword(!showPassword)}
              aria-pressed={showPassword}
            >
              {showPassword ? "Hide" : "Show"}
            </button>
          </div>
          <p
            id="auth-password-help"
            className={tooShort ? "field-note field-warn" : "field-note"}
          >
            At least {MIN_PASSWORD} characters.
          </p>
          {registering && (
            <>
              <label htmlFor="auth-gate-confirm">Confirm password</label>
              <input
                id="auth-gate-confirm"
                type={showPassword ? "text" : "password"}
                autoComplete="new-password"
                value={confirm}
                onChange={(e) => setConfirm(e.target.value)}
                maxLength={256}
                required
                disabled={busy}
                aria-invalid={mismatch}
              />
              {mismatch && (
                <p className="field-note field-warn">Passwords do not match.</p>
              )}
            </>
          )}
          {error && (
            <div className="error" role="alert">
              {error}
            </div>
          )}
          <button
            className="primary auth-submit"
            type="submit"
            disabled={busy || !ready}
          >
            {busy ? "Please wait…" : registering ? "Create account" : "Sign in"}
          </button>
        </form>
        {registrationOpen ? (
          <p className="auth-switch">
            {registering ? "Already have an account?" : "New here?"}{" "}
            <button
              type="button"
              className="link-button"
              onClick={switchMode}
              disabled={busy}
            >
              {registering ? "Sign in" : "Create an account"}
            </button>
          </p>
        ) : (
          <p className="auth-switch">
            Need an account? Ask the device owner to create one for you.
          </p>
        )}
      </main>
    </div>
  );
}

/** Signed-in user chip; account actions live in Settings → Account. */
export function AuthBar({
  connection,
  user,
  onOpenAccount,
}: {
  connection: "checking" | "ready" | "offline";
  user: AuthUser | null;
  onOpenAccount: () => void;
}) {
  if (connection !== "ready" || !user?.authenticated) return null;
  return (
    <button
      className="quiet user-chip"
      onClick={onOpenAccount}
      aria-haspopup="dialog"
      title="Account settings"
    >
      <span className="avatar" aria-hidden="true">
        {(user.username ?? "?").slice(0, 1).toUpperCase()}
      </span>
      {user.username}
    </button>
  );
}
