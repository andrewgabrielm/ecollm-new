import { useCallback, useEffect, useRef, useState } from "react";
import type {
  ChatApi,
  CloudDestinationInfo,
  CloudDestinations,
  CloudModelOptions,
  CloudPreset,
  CloudTest,
} from "../api/client";

const problems: Record<string, string> = {
  no_key: "No API key saved yet.",
  no_model: "Key works. Choose a model to finish setup.",
  unreachable:
    "Could not reach the provider with this key. Check the key and your connection.",
  model_not_listed: "The chosen model is not available to this key.",
  unknown_provider: "This provider no longer exists.",
};

function statusOf(row: CloudDestinationInfo) {
  if (row.ready) return { label: "Ready", tone: "ok" };
  if (row.key_available) return { label: "Needs a model", tone: "warn" };
  return { label: "Needs a key", tone: "muted" };
}

export function CloudSettings({
  api,
  connection,
}: {
  api: ChatApi;
  connection: "checking" | "ready" | "offline";
}) {
  const [summary, setSummary] = useState<CloudDestinations | null>(null);
  const [failed, setFailed] = useState(false);
  const [notice, setNotice] = useState("");
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [remember, setRemember] = useState<Record<string, boolean>>({});
  const [options, setOptions] = useState<Record<string, CloudModelOptions>>({});
  const [tests, setTests] = useState<Record<string, CloudTest>>({});
  const [busy, setBusy] = useState<Record<string, boolean>>({});
  const [presets, setPresets] = useState<CloudPreset[]>([]);
  const [chosen, setChosen] = useState("");
  const [form, setForm] = useState({ display_name: "", endpoint: "" });
  const [adding, setAdding] = useState(false);
  const mounted = useRef(true);

  const working = (id: string, value: boolean) =>
    setBusy((previous) => ({ ...previous, [id]: value }));

  const load = useCallback(async () => {
    if (connection !== "ready") return;
    try {
      const [data, available] = await Promise.all([
        api.getCloudDestinations(),
        api.listCloudPresets().catch(() => [] as CloudPreset[]),
      ]);
      if (!mounted.current) return;
      setSummary(data);
      setPresets(available);
      setFailed(false);
    } catch {
      if (mounted.current) setFailed(true);
    }
  }, [api, connection]);

  useEffect(() => {
    mounted.current = true;
    void load();
    return () => {
      mounted.current = false;
    };
  }, [load]);

  // Listing models uses the key (no prompt is sent), so only once one exists.
  const loadModels = useCallback(
    async (modelId: string) => {
      working(modelId, true);
      try {
        const data = await api.listCloudModels(modelId);
        if (mounted.current)
          setOptions((previous) => ({ ...previous, [modelId]: data }));
      } catch {
        if (mounted.current)
          setOptions((previous) => ({
            ...previous,
            [modelId]: {
              model_id: modelId,
              models: [],
              reachable: false,
            },
          }));
      } finally {
        if (mounted.current) working(modelId, false);
      }
    },
    [api],
  );

  useEffect(() => {
    for (const row of summary?.destinations ?? []) {
      if (row.key_available && options[row.model_id] === undefined)
        void loadModels(row.model_id);
    }
  }, [summary, options, loadModels]);

  async function saveKey(modelId: string) {
    const draft = (drafts[modelId] ?? "").trim();
    if (!draft) return;
    working(modelId, true);
    setNotice("");
    try {
      const data = await api.setCloudKey(modelId, draft, {
        remember: Boolean(remember[modelId]),
      });
      if (!mounted.current) return;
      setSummary(data);
      setDrafts((previous) => ({ ...previous, [modelId]: "" }));
      setOptions((previous) => {
        const next = { ...previous };
        delete next[modelId];
        return next;
      });
      setTests((previous) => {
        const next = { ...previous };
        delete next[modelId];
        return next;
      });
    } catch {
      if (mounted.current)
        setNotice("That key was rejected. Keys are one line with no spaces.");
    } finally {
      if (mounted.current) working(modelId, false);
    }
  }

  async function chooseModel(modelId: string, runtimeModel: string) {
    if (!runtimeModel) return;
    working(modelId, true);
    setNotice("");
    try {
      const data = await api.setCloudModel(modelId, runtimeModel);
      if (!mounted.current) return;
      setSummary(data);
      await test(modelId);
    } catch {
      if (mounted.current) setNotice("Could not select that model.");
    } finally {
      if (mounted.current) working(modelId, false);
    }
  }

  async function test(modelId: string) {
    working(modelId, true);
    try {
      const result = await api.testCloud(modelId);
      if (mounted.current)
        setTests((previous) => ({ ...previous, [modelId]: result }));
    } catch {
      if (mounted.current) setNotice("The connection test could not run.");
    } finally {
      if (mounted.current) working(modelId, false);
    }
  }

  async function clearKey(modelId: string) {
    working(modelId, true);
    try {
      const data = await api.clearCloudKey(modelId);
      if (!mounted.current) return;
      setSummary(data);
      setOptions((previous) => {
        const next = { ...previous };
        delete next[modelId];
        return next;
      });
      setTests((previous) => {
        const next = { ...previous };
        delete next[modelId];
        return next;
      });
    } catch {
      if (mounted.current) setNotice("Could not remove the key.");
    } finally {
      if (mounted.current) working(modelId, false);
    }
  }

  async function addDestination() {
    const preset = presets.find((item) => item.model_id === chosen);
    const name = preset ? preset.display_name : form.display_name.trim();
    const endpoint = preset ? preset.endpoint : form.endpoint.trim();
    if (!name || !endpoint) {
      setNotice("Choose a provider, or give a custom one a name and endpoint.");
      return;
    }
    const slug = preset
      ? preset.model_id
      : name
          .toLowerCase()
          .replace(/[^a-z0-9]+/g, "-")
          .replace(/^-+|-+$/g, "")
          .slice(0, 48);
    if (!slug) {
      setNotice("Use a name with letters or numbers.");
      return;
    }
    setAdding(true);
    setNotice("");
    try {
      const data = await api.addCloudDestination({
        model_id: slug,
        display_name: name,
        endpoint,
        health_endpoint: preset
          ? preset.health_endpoint
          : endpoint.replace(/\/chat\/completions$/, "/models"),
      });
      if (!mounted.current) return;
      setSummary(data);
      setForm({ display_name: "", endpoint: "" });
      setChosen("");
      setPresets((previous) =>
        previous.filter((item) => item.model_id !== slug),
      );
      setNotice(`Added ${name}. Paste its API key below.`);
    } catch {
      if (mounted.current)
        setNotice(
          "Could not add that provider. It needs an https …/chat/completions endpoint.",
        );
    } finally {
      if (mounted.current) setAdding(false);
    }
  }

  async function removeDestination(modelId: string) {
    working(modelId, true);
    try {
      const data = await api.removeCloudDestination(modelId);
      if (mounted.current) setSummary(data);
    } catch {
      if (mounted.current)
        setNotice(
          "Built-in providers cannot be removed; remove the key instead.",
        );
    } finally {
      if (mounted.current) working(modelId, false);
    }
  }

  if (connection !== "ready") return null;
  if (failed)
    return (
      <div className="error" role="alert">
        Cloud settings could not be loaded.{" "}
        <button className="quiet" onClick={() => void load()}>
          Retry
        </button>
      </div>
    );
  if (!summary) return <p className="field-note">Loading cloud providers…</p>;

  const active = summary.destinations.find((row) => row.active);

  return (
    <section className="cloud-panel" aria-labelledby="cloud-title">
      <h3 id="cloud-title">Cloud providers</h3>
      <p className="field-note">
        Cloud is only used when your privacy mode allows it. Personal details
        are masked before anything is sent, and card/SSN numbers never leave
        this device.
      </p>
      <div
        className={active ? "cloud-summary ok" : "cloud-summary"}
        role="status"
      >
        {active
          ? `Cloud requests go to ${active.display_name} (${active.runtime_model}).`
          : "No provider is ready yet. Add a key and choose a model below."}
      </div>
      {notice && (
        <p className="settings-notice" role="status">
          {notice}
        </p>
      )}
      <ul className="cloud-list">
        {summary.destinations.map((row) => {
          const state = statusOf(row);
          const listed = options[row.model_id];
          const result = tests[row.model_id];
          const isBusy = Boolean(busy[row.model_id]);
          return (
            <li key={row.model_id} className="cloud-card">
              <header className="cloud-card-head">
                <strong>{row.display_name}</strong>
                <span className={`badge badge-${state.tone}`}>
                  {state.label}
                </span>
                {row.active && <span className="badge badge-ok">In use</span>}
              </header>
              <ol className="cloud-steps">
                <li>
                  <span className="step-title">API key</span>
                  {row.key_available ? (
                    <div className="step-row">
                      <span className="field-note">
                        {row.key_source === "stored"
                          ? "Saved on this device (encrypted to your Windows account)."
                          : row.key_source === "env"
                            ? "Provided by the environment."
                            : "Set for this session only. It clears when the backend restarts."}
                      </span>
                      <button
                        className="quiet small"
                        onClick={() => void clearKey(row.model_id)}
                        disabled={isBusy}
                      >
                        Remove key
                      </button>
                    </div>
                  ) : (
                    <form
                      className="step-row"
                      onSubmit={(event) => {
                        event.preventDefault();
                        void saveKey(row.model_id);
                      }}
                    >
                      <input
                        type="password"
                        autoComplete="off"
                        aria-label={`API key for ${row.display_name}`}
                        placeholder="Paste API key"
                        value={drafts[row.model_id] ?? ""}
                        onChange={(event) =>
                          setDrafts((previous) => ({
                            ...previous,
                            [row.model_id]: event.target.value,
                          }))
                        }
                        disabled={isBusy}
                      />
                      <button
                        type="submit"
                        className="primary small"
                        disabled={
                          isBusy || !(drafts[row.model_id] ?? "").trim()
                        }
                      >
                        Save key
                      </button>
                      {summary.remember_supported && (
                        <label className="inline-check">
                          <input
                            type="checkbox"
                            checked={Boolean(remember[row.model_id])}
                            onChange={(event) =>
                              setRemember((previous) => ({
                                ...previous,
                                [row.model_id]: event.target.checked,
                              }))
                            }
                          />
                          Remember on this device
                        </label>
                      )}
                    </form>
                  )}
                </li>
                <li>
                  <span className="step-title">Model</span>
                  {!row.key_available ? (
                    <span className="field-note">Add a key first.</span>
                  ) : listed?.models.length ? (
                    <select
                      aria-label={`Model for ${row.display_name}`}
                      value={row.runtime_model ?? ""}
                      onChange={(event) =>
                        void chooseModel(row.model_id, event.target.value)
                      }
                      disabled={isBusy}
                    >
                      <option value="" disabled>
                        Choose a model…
                      </option>
                      {listed.models.map((name) => (
                        <option key={name} value={name}>
                          {name}
                        </option>
                      ))}
                    </select>
                  ) : listed ? (
                    <span className="field-note">
                      No models listed for this key.{" "}
                      <button
                        className="quiet small"
                        onClick={() => void loadModels(row.model_id)}
                      >
                        Retry
                      </button>
                    </span>
                  ) : (
                    <span className="field-note">Loading models…</span>
                  )}
                </li>
                <li>
                  <span className="step-title">Check</span>
                  <div className="step-row">
                    <button
                      className="quiet small"
                      onClick={() => void test(row.model_id)}
                      disabled={isBusy || !row.key_available}
                    >
                      {isBusy ? "Checking…" : "Test connection"}
                    </button>
                    {result && (
                      <span
                        className={result.ok ? "test-ok" : "test-bad"}
                        role="status"
                      >
                        {result.ok
                          ? `✓ Connected — ${result.models_available} models available`
                          : (problems[result.problem ?? ""] ??
                            "Not working yet.")}
                      </span>
                    )}
                  </div>
                </li>
              </ol>
              <button
                className="link-button remove-provider"
                onClick={() => void removeDestination(row.model_id)}
                disabled={isBusy}
              >
                Remove provider
              </button>
            </li>
          );
        })}
      </ul>
      <details className="add-provider">
        <summary>Add a provider</summary>
        <label htmlFor="cloud-preset">Provider</label>
        <select
          id="cloud-preset"
          value={chosen}
          onChange={(event) => setChosen(event.target.value)}
        >
          <option value="">Custom OpenAI-compatible endpoint…</option>
          {presets.map((preset) => (
            <option key={preset.model_id} value={preset.model_id}>
              {preset.display_name}
            </option>
          ))}
        </select>
        {chosen === "" && (
          <>
            <label htmlFor="cloud-name">Name</label>
            <input
              id="cloud-name"
              value={form.display_name}
              onChange={(event) =>
                setForm({ ...form, display_name: event.target.value })
              }
              maxLength={64}
            />
            <label htmlFor="cloud-endpoint">Chat completions endpoint</label>
            <input
              id="cloud-endpoint"
              value={form.endpoint}
              onChange={(event) =>
                setForm({ ...form, endpoint: event.target.value })
              }
              placeholder="https://api.example.com/v1/chat/completions"
            />
          </>
        )}
        <button
          className="primary small"
          onClick={() => void addDestination()}
          disabled={adding}
        >
          {adding ? "Adding…" : "Add provider"}
        </button>
      </details>
    </section>
  );
}
