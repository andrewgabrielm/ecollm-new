import { useCallback, useEffect, useState } from "react";
import type { ChatApi, ModelsOverview, Preferences } from "../api/client";

const tasks: { id: string; label: string; example: string }[] = [
  { id: "qa", label: "Questions", example: "What is the capital of France?" },
  { id: "code", label: "Code", example: "Write a function that…" },
  { id: "summarise", label: "Summaries", example: "Summarise this text" },
  { id: "reason", label: "Reasoning", example: "Step by step, …" },
  { id: "extract", label: "Extraction", example: "List the dates in…" },
  { id: "classify", label: "Classification", example: "Is this positive?" },
  { id: "format", label: "Formatting", example: "Return JSON with…" },
];

export function RoutingPanel({
  api,
  connection,
  onChanged,
}: {
  api: ChatApi;
  connection: "checking" | "ready" | "offline";
  onChanged?: () => void;
}) {
  const [prefs, setPrefs] = useState<Preferences | null>(null);
  const [models, setModels] = useState<ModelsOverview | null>(null);
  const [cloudReady, setCloudReady] = useState(false);
  const [saving, setSaving] = useState(false);
  const [notice, setNotice] = useState("");

  const load = useCallback(async () => {
    if (connection !== "ready") return;
    try {
      const [p, m, c] = await Promise.all([
        api.getPreferences(),
        api.listModels(),
        api.getCloudDestinations(),
      ]);
      setPrefs(p);
      setModels(m);
      setCloudReady(c.destinations.some((row) => row.ready));
    } catch {
      setNotice("Routing settings could not be loaded.");
    }
  }, [api, connection]);

  useEffect(() => {
    void load();
  }, [load]);

  async function save(update: Parameters<ChatApi["updatePreferences"]>[0]) {
    setSaving(true);
    setNotice("");
    try {
      setPrefs(await api.updatePreferences(update));
      setNotice("Saved. New messages use this routing.");
      onChanged?.();
    } catch {
      setNotice("Could not save routing.");
    } finally {
      setSaving(false);
    }
  }

  if (!prefs || !models)
    return <p className="field-note">{notice || "Loading…"}</p>;

  const active = models.models.filter((item) => item.status === "active");
  const pinned = (task: string) =>
    prefs.task_models.find((item) => item.task === task)?.model_id ?? "";
  const prefersCloud = (task: string) =>
    prefs.cloud_preferred_tasks.includes(task);

  function setModel(task: string, modelId: string) {
    const rest = prefs!.task_models.filter((item) => item.task !== task);
    void save({
      task_models: modelId ? [...rest, { task, model_id: modelId }] : rest,
    });
  }
  function toggleCloud(task: string) {
    const current = prefs!.cloud_preferred_tasks;
    void save({
      cloud_preferred_tasks: current.includes(task)
        ? current.filter((item) => item !== task)
        : [...current, task],
    });
  }

  return (
    <section aria-labelledby="routing-title">
      <h3 id="routing-title">Routing</h3>
      <p className="field-note">
        By default ecolm picks a local model for each message from the kind of
        task it detects. Pin a model per task, or send a task to the cloud
        first. “Prefer cloud” only applies in <em>Ask first</em> and{" "}
        <em>Auto cloud</em> modes; if the cloud fails, the local model answers.
      </p>
      {!cloudReady && (
        <p className="field-note field-warn">
          No cloud provider is ready, so “Prefer cloud” has no effect until you
          set one up in the Cloud tab.
        </p>
      )}
      <table className="routing-table">
        <thead>
          <tr>
            <th scope="col">Task</th>
            <th scope="col">Local model</th>
            <th scope="col">Prefer cloud</th>
          </tr>
        </thead>
        <tbody>
          {tasks.map((task) => (
            <tr key={task.id}>
              <th scope="row">
                {task.label}
                <span className="field-note"> e.g. “{task.example}”</span>
              </th>
              <td>
                <select
                  aria-label={`Local model for ${task.label}`}
                  value={pinned(task.id)}
                  onChange={(event) => setModel(task.id, event.target.value)}
                  disabled={saving}
                >
                  <option value="">Auto</option>
                  {active.map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.runtime_tag}
                    </option>
                  ))}
                </select>
              </td>
              <td>
                <input
                  type="checkbox"
                  aria-label={`Prefer cloud for ${task.label}`}
                  checked={prefersCloud(task.id)}
                  onChange={() => toggleCloud(task.id)}
                  disabled={saving}
                />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {notice && (
        <p className="settings-notice" role="status">
          {notice}
        </p>
      )}
    </section>
  );
}
