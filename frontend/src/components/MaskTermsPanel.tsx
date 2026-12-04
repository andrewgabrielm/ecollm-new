import { useCallback, useEffect, useState } from "react";
import { ApiError, type ChatApi } from "../api/client";

const MAX_TERMS = 200;

function parse(text: string): string[] {
  return text
    .split(/[\n,]/)
    .map((item) => item.trim())
    .filter(Boolean);
}

/** Per-account words that are always masked before any model sees them. */
export function MaskTermsPanel({
  api,
  connection,
}: {
  api: ChatApi;
  connection: "checking" | "ready" | "offline";
}) {
  const [draft, setDraft] = useState("");
  const [saved, setSaved] = useState<string[]>([]);
  const [persisted, setPersisted] = useState(true);
  const [loaded, setLoaded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    if (connection !== "ready") return;
    try {
      const data = await api.getMaskTerms();
      setSaved(data.terms);
      setPersisted(data.persisted);
      setDraft(data.terms.join("\n"));
      setLoaded(true);
    } catch {
      setError("Your masked words could not be loaded.");
    }
  }, [api, connection]);

  useEffect(() => {
    void load();
  }, [load]);

  const pending = parse(draft);
  const changed = pending.join("\n") !== saved.join("\n");
  const invalid = pending.filter(
    (item) =>
      item.length < 2 || item.length > 100 || !/[\p{L}\p{N}]/u.test(item),
  );

  async function save() {
    setBusy(true);
    setNotice("");
    setError("");
    try {
      const data = await api.saveMaskTerms(pending);
      setSaved(data.terms);
      setDraft(data.terms.join("\n"));
      setNotice(
        data.terms.length
          ? `Saved. ${data.terms.length} word${data.terms.length === 1 ? "" : "s"} will be masked in your messages.`
          : "Cleared. Only automatically detected details are masked now.",
      );
    } catch (failure) {
      setError(
        failure instanceof ApiError && failure.code === "invalid_request"
          ? "Some entries were rejected. Each must be 2–100 characters and contain a letter or digit."
          : "Could not save your words.",
      );
    } finally {
      setBusy(false);
    }
  }

  if (!loaded && !error) return <p className="field-note">Loading…</p>;

  return (
    <section className="mask-terms" aria-labelledby="mask-terms-title">
      <h4 id="mask-terms-title">Always mask these words</h4>
      <p className="field-note">
        Names, companies, projects or anything else you never want a model to
        see. One per line (or comma-separated). They are matched as whole words,
        ignoring capitals, replaced with a placeholder before any local or cloud
        model sees your message, and put back only in the answer shown to you.
        This list is yours only.
      </p>
      <textarea
        aria-label="Words to always mask"
        rows={6}
        value={draft}
        onChange={(event) => setDraft(event.target.value)}
        placeholder={"e.g.\nJane Doe\nAcme Corp\nProject Falcon"}
        disabled={busy}
      />
      <div className="step-row">
        <button
          className="primary small"
          onClick={() => void save()}
          disabled={
            busy || !changed || invalid.length > 0 || pending.length > MAX_TERMS
          }
        >
          {busy ? "Saving…" : "Save words"}
        </button>
        <span className="field-note">
          {pending.length} / {MAX_TERMS}
          {invalid.length > 0 &&
            ` · ${invalid.length} too short, too long or without letters/digits`}
        </span>
      </div>
      <p className="field-note">
        {persisted
          ? "Stored encrypted to your Windows account; never written in plain text."
          : "This device has no secure store, so the list lasts until the backend restarts."}
      </p>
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
    </section>
  );
}
