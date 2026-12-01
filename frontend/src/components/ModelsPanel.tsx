import { useCallback, useEffect, useState } from "react";
import {
  ApiError,
  type ChatApi,
  type InstallPlan,
  type LocalModel,
  type ModelsOverview,
} from "../api/client";

const gib = (bytes?: number | null) =>
  bytes == null ? "unknown" : `${(bytes / 1024 ** 3).toFixed(1)} GB`;

const blockedText: Record<string, string> = {
  mock_mode:
    "Mock mode — start the real runtime (MOCK_MODE=0) to manage models.",
  runtime_unavailable: "Ollama is not reachable. Start it and refresh.",
  managed_model_limit: "Three managed models are already installed.",
  memory_insufficient: "Not enough free memory on this device.",
  memory_unknown: "Memory could not be measured on this device.",
  disk_insufficient: "Not enough free disk space.",
  disk_unknown: "Free disk space could not be measured.",
  platform_unsupported: "Not reviewed for this platform.",
  platform_unknown: "This platform could not be identified.",
  owner_only: "Only the device owner can download models.",
  license_review_required:
    "Review the license before this model can be downloaded.",
};

const installErrors: Record<string, string> = {
  approval_conflict:
    "The plan expired or the runtime changed. Review the download again.",
  upstream_identity_changed:
    "The registry now serves different bytes than were reviewed. Download refused.",
  installed_identity_unverified:
    "Download finished but the installed digest did not match. Not activated.",
  install_failed: "The download failed. Check Ollama and your connection.",
  real_runtime_required: "Model downloads need the real local runtime.",
};

function statusLabel(model: LocalModel) {
  if (model.status === "active")
    return model.resident ? "Active · loaded" : "Active";
  if (model.status === "installed_inactive") return "Installed · not eligible";
  return "Not installed";
}

export function ModelsPanel({
  api,
  connection,
}: {
  api: ChatApi;
  connection: "checking" | "ready" | "offline";
}) {
  const [overview, setOverview] = useState<ModelsOverview | null>(null);
  const [loading, setLoading] = useState(false);
  const [plan, setPlan] = useState<InstallPlan | null>(null);
  const [installing, setInstalling] = useState<string | null>(null);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [benchmarking, setBenchmarking] = useState(false);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      setOverview(await api.listModels());
      setError("");
    } catch (failure) {
      setError(
        failure instanceof ApiError
          ? failure.message
          : "Could not load models.",
      );
    } finally {
      setLoading(false);
    }
  }, [api]);

  useEffect(() => {
    if (connection === "ready") void refresh();
  }, [connection, refresh]);

  async function approve(model: LocalModel) {
    setError("");
    setMessage("");
    try {
      setOverview(await api.approveLicense(model.id));
      setMessage(
        `License for ${model.runtime_tag} approved. It can now be downloaded.`,
      );
    } catch (failure) {
      setError(
        failure instanceof ApiError
          ? failure.message
          : "Could not record the approval.",
      );
    }
  }

  async function benchmark() {
    setBenchmarking(true);
    setError("");
    setMessage(
      "Measuring each active model on this device (a few seconds per model)…",
    );
    try {
      const run = await api.runBenchmark();
      setOverview(run.overview);
      const failed = run.results.filter((item) => !item.ok);
      setMessage(
        failed.length
          ? `Measured ${run.results.length - failed.length} of ${run.results.length} models; ${failed.map((item) => item.model_id).join(", ")} could not run.`
          : "Benchmark complete.",
      );
    } catch (failure) {
      setMessage("");
      setError(
        failure instanceof ApiError ? failure.message : "Benchmark failed.",
      );
    } finally {
      setBenchmarking(false);
    }
  }

  async function review(model: LocalModel) {
    setError("");
    setMessage("");
    try {
      setPlan(await api.planModelInstall(model.id));
    } catch (failure) {
      setError(
        failure instanceof ApiError
          ? failure.message
          : "Could not prepare the download.",
      );
    }
  }

  async function install(approved: InstallPlan) {
    setPlan(null);
    setInstalling(approved.model_id);
    setError("");
    setMessage(
      `Downloading ${approved.runtime_tag}… this can take a few minutes.`,
    );
    try {
      const result = await api.installModel(
        approved.model_id,
        approved.approval_digest,
      );
      if (result.status === "installed") {
        setMessage(
          `${approved.runtime_tag} installed, verified and ready for routing.`,
        );
        if (result.overview) setOverview(result.overview);
        else await refresh();
      } else {
        setMessage("");
        setError(
          installErrors[result.error ?? ""] ?? "The model was not installed.",
        );
      }
    } catch (failure) {
      setMessage("");
      setError(
        failure instanceof ApiError
          ? failure.message
          : "The model was not installed.",
      );
    } finally {
      setInstalling(null);
    }
  }

  const suggested = overview?.models.filter((m) => m.suggested) ?? [];

  return (
    <section
      className="settings-panel models-panel"
      aria-labelledby="models-title"
    >
      <div className="panel-heading">
        <h3 id="models-title">Local models</h3>
        <button
          type="button"
          className="quiet"
          onClick={() => void refresh()}
          disabled={loading || installing !== null}
        >
          {loading ? "Refreshing…" : "Refresh"}
        </button>
        <button
          type="button"
          onClick={() => void benchmark()}
          disabled={benchmarking || installing !== null || !overview}
        >
          {benchmarking ? "Measuring…" : "Measure speed"}
        </button>
      </div>
      {overview && (
        <p className="field-note">
          {overview.mode === "real"
            ? `Ollama ${overview.runtime_available ? "connected" : "unavailable"} · ${gib(overview.hardware.available_ram_bytes)} free of ${gib(overview.hardware.ram_bytes)} RAM · ${gib(overview.hardware.model_store_free_bytes)} disk free`
            : "Mock mode: models are synthetic and cannot be downloaded."}
        </p>
      )}
      {overview && overview.uncovered_tasks.length > 0 && (
        <p className="field-note">
          No active model declares:{" "}
          <strong>{overview.uncovered_tasks.join(", ")}</strong>. Requests of
          those kinds still go to the best general model.
        </p>
      )}
      {suggested.length > 0 && (
        <div className="suggestion" role="note">
          <strong>Suggested</strong>
          {suggested.map((model) => (
            <p key={model.id}>
              <code>{model.runtime_tag}</code> — {model.suggestion_reason} (
              {gib(model.size_bytes)} download)
            </p>
          ))}
        </div>
      )}
      {message && (
        <p className="settings-notice" role="status">
          {installing && <span className="spinner small" aria-hidden="true" />}{" "}
          {message}
        </p>
      )}
      {error && (
        <div className="error" role="alert">
          {error}
        </div>
      )}
      <ul className="model-list">
        {overview?.models.map((model) => (
          <li key={model.id} className={`model-row status-${model.status}`}>
            <div className="model-main">
              <span className="model-name">{model.runtime_tag}</span>
              <span
                className={`pill ${model.status === "active" ? "" : "subtle-pill"}`}
              >
                {statusLabel(model)}
              </span>
              {model.suggested && (
                <span className="pill pill-accent">Suggested</span>
              )}
            </div>
            <div className="model-meta">
              {model.tasks.length ? model.tasks.join(" · ") : "general"} ·{" "}
              {gib(model.size_bytes)} download · needs ~
              {gib(model.memory_bytes)} RAM
              {model.license && (
                <>
                  {" "}
                  · license{" "}
                  {model.license_url ? (
                    <a
                      href={model.license_url}
                      target="_blank"
                      rel="noreferrer noopener"
                    >
                      {model.license}
                    </a>
                  ) : (
                    model.license
                  )}
                </>
              )}
            </div>
            {model.benchmark && (
              <div className="model-bench">
                Measured here:{" "}
                {model.benchmark.output_tokens_per_second != null
                  ? `${model.benchmark.output_tokens_per_second.toFixed(1)} tokens/s · `
                  : ""}
                {model.benchmark.median_total_ms != null
                  ? `${(model.benchmark.median_total_ms / 1000).toFixed(1)} s per short answer`
                  : ""}
              </div>
            )}
            {model.restart_required && (
              <p className="field-note field-warn">
                Installed. Restart the backend to start routing to it.
              </p>
            )}
            {model.license_status === "needs_review" && overview?.is_owner && (
              <button
                type="button"
                className="quiet"
                onClick={() => void approve(model)}
              >
                I've reviewed the license — approve
              </button>
            )}
            {model.status === "not_installed" &&
              (model.installable ? (
                <button
                  type="button"
                  onClick={() => void review(model)}
                  disabled={installing !== null}
                >
                  {installing === model.id ? "Downloading…" : "Download…"}
                </button>
              ) : (
                <p className="field-note">
                  {blockedText[model.blocked_reason ?? ""] ??
                    "Not installable here."}
                </p>
              ))}
          </li>
        ))}
      </ul>
      <p className="field-note">
        Only reviewed catalog models can be downloaded. Each download is pinned
        to a digest, checked against the registry before pulling and verified
        again after install. “Measure speed” times one short fixed prompt per
        model on this device; it is a speed measurement, not a quality score.
        Choose which model handles each task in the Routing tab.
      </p>
      {plan && (
        <div
          className="modal-backdrop"
          role="presentation"
          onClick={() => setPlan(null)}
        >
          <div
            className="modal modal-narrow"
            role="dialog"
            aria-modal="true"
            aria-labelledby="install-title"
            onClick={(event) => event.stopPropagation()}
          >
            <header className="modal-header">
              <h2 id="install-title">Download {plan.runtime_tag}?</h2>
            </header>
            <div className="modal-body">
              <dl className="details">
                <div>
                  <dt>Download size</dt>
                  <dd>{gib(plan.size_bytes)}</dd>
                </div>
                <div>
                  <dt>Disk needed</dt>
                  <dd>{gib(plan.required_disk_bytes)}</dd>
                </div>
                <div>
                  <dt>Pinned digest</dt>
                  <dd>
                    <code>{plan.pinned_digest.slice(0, 16)}…</code>
                  </dd>
                </div>
                <div>
                  <dt>Offer expires</dt>
                  <dd>{new Date(plan.expires_at).toLocaleTimeString()}</dd>
                </div>
              </dl>
              <p className="fine-print">
                Ollama will fetch this model from its official registry. No
                prompts or chat data are sent.
              </p>
              <div className="dialog-actions">
                <button
                  type="button"
                  className="quiet"
                  onClick={() => setPlan(null)}
                >
                  Cancel
                </button>
                <button
                  type="button"
                  className="primary"
                  onClick={() => void install(plan)}
                >
                  Download and verify
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
    </section>
  );
}
