import { useEffect, useState } from "react";
import { ApiError, type AuthUser, type ChatApi } from "../api/client";

const MIN_PASSWORD = 8;

export function AccountPanel({
  api,
  user,
  onSignedOut,
  onClaimed,
}: {
  api: ChatApi;
  user: AuthUser;
  onSignedOut: (user: AuthUser | null) => void;
  onClaimed?: () => void;
}) {
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [newUser, setNewUser] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [unclaimed, setUnclaimed] = useState(0);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    if (!user.is_owner) return;
    void api
      .unclaimedConversations()
      .then(setUnclaimed)
      .catch(() => setUnclaimed(0));
  }, [api, user.is_owner]);

  async function run(action: () => Promise<string>) {
    setBusy(true);
    setNotice("");
    setError("");
    try {
      setNotice(await action());
    } catch (failure) {
      setError(
        failure instanceof ApiError ? failure.message : "That did not work.",
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <section aria-labelledby="account-title">
      <h3 id="account-title">Account</h3>
      <dl className="details">
        <div>
          <dt>Username</dt>
          <dd>
            {user.username}
            {user.is_owner ? " (device owner)" : ""}
          </dd>
        </div>
        {user.created_at != null && (
          <div>
            <dt>Member since</dt>
            <dd>{new Date(user.created_at * 1000).toLocaleDateString()}</dd>
          </div>
        )}
      </dl>
      {notice && (
        <p className="settings-notice" role="status">
          {notice}
        </p>
      )}
      {error && (
        <div className="error" role="alert">
          {error}
        </div>
      )}

      <form
        className="stack-form"
        onSubmit={(event) => {
          event.preventDefault();
          if (!current || next.length < MIN_PASSWORD) return;
          void run(async () => {
            await api.changePassword(current, next);
            setCurrent("");
            setNext("");
            return "Password updated.";
          });
        }}
      >
        <h4>Change password</h4>
        <label htmlFor="current-password">Current password</label>
        <input
          id="current-password"
          type="password"
          autoComplete="current-password"
          value={current}
          onChange={(event) => setCurrent(event.target.value)}
          disabled={busy}
        />
        <label htmlFor="new-password">New password (min {MIN_PASSWORD})</label>
        <input
          id="new-password"
          type="password"
          autoComplete="new-password"
          value={next}
          onChange={(event) => setNext(event.target.value)}
          disabled={busy}
        />
        <button
          className="small"
          type="submit"
          disabled={busy || !current || next.length < MIN_PASSWORD}
        >
          Update password
        </button>
      </form>

      {user.is_owner && (
        <form
          className="stack-form"
          onSubmit={(event) => {
            event.preventDefault();
            if (!newUser.trim() || newPassword.length < MIN_PASSWORD) return;
            void run(async () => {
              await api.register(newUser.trim(), newPassword);
              const name = newUser.trim();
              setNewUser("");
              setNewPassword("");
              return `Account “${name}” created. They can sign in now.`;
            });
          }}
        >
          <h4>Add an account</h4>
          <p className="field-note">
            Only the device owner can create accounts. Each account has its own
            chats, routing and privacy settings.
          </p>
          <label htmlFor="add-username">Username</label>
          <input
            id="add-username"
            value={newUser}
            maxLength={64}
            onChange={(event) => setNewUser(event.target.value)}
            disabled={busy}
          />
          <label htmlFor="add-password">Password (min {MIN_PASSWORD})</label>
          <input
            id="add-password"
            type="password"
            autoComplete="new-password"
            value={newPassword}
            onChange={(event) => setNewPassword(event.target.value)}
            disabled={busy}
          />
          <button
            className="small"
            type="submit"
            disabled={
              busy || !newUser.trim() || newPassword.length < MIN_PASSWORD
            }
          >
            Create account
          </button>
        </form>
      )}

      {user.is_owner && unclaimed > 0 && (
        <div className="suggestion" role="note">
          <strong>
            {unclaimed} saved conversation{unclaimed === 1 ? "" : "s"} from
            before accounts existed
          </strong>
          <p>They belong to no account. Move them into yours?</p>
          <button
            className="small"
            onClick={() =>
              void run(async () => {
                const count = await api.claimConversations();
                setUnclaimed(0);
                onClaimed?.();
                return `Moved ${count} conversation${count === 1 ? "" : "s"} into your account.`;
              })
            }
            disabled={busy}
          >
            Move to my account
          </button>
        </div>
      )}

      <button
        className="danger-outline"
        onClick={() =>
          void run(async () => {
            try {
              onSignedOut(await api.logout());
            } catch {
              onSignedOut(null);
            }
            return "";
          })
        }
        disabled={busy}
      >
        Sign out
      </button>
    </section>
  );
}
