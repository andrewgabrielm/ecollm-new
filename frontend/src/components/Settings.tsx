import { useCallback, useEffect, useRef, useState } from "react";
import type { ChatApi, Preferences } from "../api/client";

type PreferenceKey =
  | "exact_cache_enabled"
  | "persistent_analytics_enabled"
  | "local_learning_enabled"
  | "workload_persistence_enabled";

export function Settings({
  api,
  connection,
}: {
  api: ChatApi;
  connection: "checking" | "ready" | "offline";
}) {
  const [prefs, setPrefs] = useState<Preferences | null>(null);
  const [saving, setSaving] = useState(false);
  const [clearing, setClearing] = useState(false);
  const [resetting, setResetting] = useState(false);
  const [notice, setNotice] = useState("");
  const mounted = useRef(true);

  const load = useCallback(async () => {
    if (connection !== "ready") return;
    try {
      const loadedPrefs = await api.getPreferences();
      if (mounted.current) setPrefs(loadedPrefs);
    } catch {
      /* will retry on next connection change */
    }
  }, [api, connection]);

  useEffect(() => {
    mounted.current = true;
    void load();
    return () => {
      mounted.current = false;
    };
  }, [load]);

  async function togglePreference(key: PreferenceKey, label: string) {
    if (!prefs || saving) return;
    setSaving(true);
    setNotice("");
    try {
      const updated = await api.updatePreferences({ [key]: !prefs[key] });
      if (mounted.current) {
        setPrefs(updated);
        setNotice(`${label} ${updated[key] ? "enabled" : "disabled"}.`);
      }
    } catch {
      if (mounted.current) setNotice("Could not update preference.");
    } finally {
      if (mounted.current) setSaving(false);
    }
  }

  async function clearCache() {
    if (clearing) return;
    setClearing(true);
    setNotice("");
    try {
      const deleted = await api.clearCache();
      if (mounted.current)
        setNotice(
          deleted > 0
            ? `Cleared ${deleted} cached entries.`
            : "Cache is empty.",
        );
    } catch {
      if (mounted.current) setNotice("Could not clear cache.");
    } finally {
      if (mounted.current) setClearing(false);
    }
  }

  async function resetPreferences() {
    if (resetting) return;
    setResetting(true);
    setNotice("");
    try {
      const defaults = await api.resetPreferences();
      if (mounted.current) {
        setPrefs(defaults);
        setNotice("Preferences reset to defaults.");
      }
    } catch {
      if (mounted.current) setNotice("Could not reset preferences.");
    } finally {
      if (mounted.current) setResetting(false);
    }
  }

  if (connection !== "ready" || !prefs) return null;

  return (
    <div className="settings-panel">
      <p className="field-note">
        These settings belong to your account only. Other people on this device
        keep their own.
      </p>
      <label className="toggle-row">
        <input
          type="checkbox"
          checked={prefs.exact_cache_enabled}
          onChange={() => void togglePreference("exact_cache_enabled", "Cache")}
          disabled={saving}
        />
        <span>Exact cache</span>
      </label>
      <p className="field-note">
        Cache identical non-sensitive requests locally. PII requests are never
        cached.
      </p>
      {prefs.exact_cache_enabled && (
        <button
          className="quiet small"
          onClick={() => void clearCache()}
          disabled={clearing}
        >
          {clearing ? "Clearing..." : "Clear cache"}
        </button>
      )}
      <label className="toggle-row">
        <input
          type="checkbox"
          checked={prefs.persistent_analytics_enabled}
          onChange={() =>
            void togglePreference(
              "persistent_analytics_enabled",
              "Local analytics",
            )
          }
          disabled={saving}
        />
        <span>Local analytics</span>
      </label>
      <p className="field-note">
        Keep a small, typed, allowlisted record of each chat turn for the local
        dashboard. Prompt and answer text never land here.
      </p>
      <label className="toggle-row">
        <input
          type="checkbox"
          checked={prefs.local_learning_enabled}
          onChange={() =>
            void togglePreference("local_learning_enabled", "Local learning")
          }
          disabled={
            saving ||
            (!prefs.learned_router_available && !prefs.local_learning_enabled)
          }
        />
        <span>Local learning</span>
      </label>
      <p className="field-note">
        {prefs.learned_router_available
          ? "Use the trained router promoted on this device. Turning this off falls back to the rules router."
          : "No trained router has been promoted on this device yet, so this would have no effect: the rules router decides. Train and promote one first (make train-router / promote-router)."}
      </p>
      <label className="toggle-row">
        <input
          type="checkbox"
          checked={prefs.workload_persistence_enabled}
          onChange={() =>
            void togglePreference("workload_persistence_enabled", "Saved chats")
          }
          disabled={saving}
        />
        <span>Save chat history</span>
      </label>
      <p className="field-note">
        Keeps your conversations on this device so they survive a reload and a
        sign-out. This is the only setting that writes prompts and answers to
        disk. Turning it off immediately deletes your saved conversations (other
        accounts are not affected).
      </p>
      <button
        className="quiet small"
        onClick={() => void resetPreferences()}
        disabled={resetting}
      >
        {resetting ? "Resetting..." : "Reset preferences"}
      </button>
      {notice && (
        <p className="settings-notice" role="status">
          {notice}
        </p>
      )}
    </div>
  );
}
