import { useCallback, useEffect, useRef, useState } from "react";
import {
  ApiError,
  createClient,
  type AuthUser,
  type ChatApi,
  type ChatRequest,
  type ChatResponse,
  type ConversationSummary,
  type Health,
  type Outcome,
  type Proposal,
  type LocalModel,
  type WorkspaceState,
  setUnauthenticatedHandler,
} from "./api/client";
import { ApprovalDialog } from "./components/ApprovalDialog";
import { Answer } from "./components/Answer";
import { AuthBar, AuthGate } from "./components/AuthBar";
import { Markdown } from "./components/Markdown";
import { CloudSettings } from "./components/CloudSettings";
import { Dashboard } from "./components/Dashboard";
import { AccountPanel } from "./components/AccountPanel";
import { MaskTermsPanel } from "./components/MaskTermsPanel";
import { ModelsPanel } from "./components/ModelsPanel";
import { RoutingPanel } from "./components/RoutingPanel";
import { SettingsPage, type SettingsTab } from "./components/SettingsPage";
import { Settings } from "./components/Settings";

const defaultApi = createClient();
type Mode = NonNullable<ChatRequest["mode"]>;
type Scope = NonNullable<ChatRequest["sensitivity_scope"]>;
type Task = NonNullable<ChatRequest["task_hint"]>;
type HistoryTurn = NonNullable<ChatRequest["history"]>[number];

// A restored conversation has no live metadata — it was not generated this
// session — so `response` is absent there rather than filled with invented
// timings, and the transcript renders those turns as plain text.
export type Turn = {
  key: string;
  role: "user" | "assistant";
  text: string;
  response?: ChatResponse;
};

// Mirrors HISTORY_TURN_LIMIT / HISTORY_CHARACTER_BUDGET in backend/api/schemas.py.
// Trimming here keeps a long session sending valid requests instead of collecting
// 422s once the transcript outgrows the server bound.
export const HISTORY_TURN_LIMIT = 20;
export const HISTORY_CHARACTER_BUDGET = 12000;

export function historyFrom(turns: Turn[]): HistoryTurn[] {
  const recent: HistoryTurn[] = [];
  let characters = 0;
  for (const turn of [...turns].reverse()) {
    if (recent.length >= HISTORY_TURN_LIMIT) break;
    if (characters + turn.text.length > HISTORY_CHARACTER_BUDGET) break;
    characters += turn.text.length;
    recent.unshift({ role: turn.role, content: turn.text });
  }
  return recent;
}

const modes: Record<Mode, string> = {
  local_only: "Local only",
  ask_before_cloud: "Ask before cloud",
  auto_cloud: "Allow automatic cloud",
  cloud_only: "Cloud only",
};
const modeShort: Record<Mode, string> = {
  local_only: "Local",
  ask_before_cloud: "Ask first",
  auto_cloud: "Auto cloud",
  cloud_only: "Cloud",
};
const modeNotes: Record<Mode, string> = {
  local_only: "Generation stays with eligible models on this device.",
  ask_before_cloud:
    "A permitted cloud fallback needs your approval of the exact sanitized text.",
  auto_cloud:
    "A permitted fallback may send sanitized text to cloud without another prompt.",
  cloud_only:
    "Skips local models entirely. Every request goes to the configured cloud provider, which needs a key and a chosen model. Hard-blocked identifiers are still refused.",
};
const taskNames: Record<Task, string> = {
  qa: "Question & answer",
  summarise: "Summarise",
  extract: "Extract",
  classify: "Classify",
  reason: "Reason",
  format: "Format",
  code: "Code",
};
const examples = [
  "What is the capital of France?",
  "Write a Python function that reverses a list",
  "Summarise what we discussed",
];

export function App({ api = defaultApi }: { api?: ChatApi }) {
  const [health, setHealth] = useState<Health | null>(null);
  const [connection, setConnection] = useState<
    "checking" | "ready" | "offline"
  >("checking");
  const [authUser, setAuthUser] = useState<AuthUser | null>(null);
  const [authChecked, setAuthChecked] = useState(false);
  const [authNotice, setAuthNotice] = useState("");
  const [settingsTab, setSettingsTab] = useState<SettingsTab | null>(null);
  const [localModels, setLocalModels] = useState<LocalModel[]>([]);
  const [modelChoice, setModelChoice] = useState("");
  const [errorAction, setErrorAction] = useState<"cloud" | null>(null);
  const lastRequest = useRef<ChatRequest | null>(null);
  // Workspace choices are restored once per sign-in before being saved back,
  // so the defaults never overwrite what the account had stored.
  const stateLoaded = useRef(false);
  const [prompt, setPrompt] = useState("");
  const [mode, setMode] = useState<Mode>("local_only");
  const [scope, setScope] = useState<Scope>("unspecified");
  const [task, setTask] = useState<Task | "">("");
  const [jsonFields, setJsonFields] = useState("");
  const [turns, setTurns] = useState<Turn[]>([]);
  const [pending, setPending] = useState<Proposal | null>(null);
  const [phase, setPhase] = useState<"idle" | "sending" | "approving">("idle");
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const configOpen = settingsTab !== null;
  const setConfigOpen = (open: boolean) => setSettingsTab(open ? "chat" : null);
  const [saved, setSaved] = useState<ConversationSummary[]>([]);
  const [savingEnabled, setSavingEnabled] = useState(false);
  const [conversationId, setConversationId] = useState<string>(() =>
    crypto.randomUUID(),
  );
  const generation = useRef(0);
  const mounted = useRef(true);
  const controllers = useRef(new Set<AbortController>());
  const pendingRef = useRef<Proposal | null>(null);
  const turnsRef = useRef<Turn[]>([]);
  const input = useRef<HTMLTextAreaElement>(null);
  const bottom = useRef<HTMLDivElement>(null);
  const busy = phase !== "idle";
  const locked = busy || pending !== null;

  useEffect(() => {
    turnsRef.current = turns;
  }, [turns]);
  useEffect(() => {
    if (!locked) input.current?.focus();
  }, [locked]);
  useEffect(() => {
    bottom.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [turns, busy, pending]);

  const refreshSaved = useCallback(async () => {
    try {
      const data = await api.listConversations();
      if (!mounted.current) return;
      setSavingEnabled(data.enabled);
      setSaved(data.conversations);
    } catch {
      /* The list is a convenience; chat still works without it. */
    }
  }, [api]);

  const cancelProposal = useCallback(
    async (proposal: Proposal) => {
      try {
        await api.approval(proposal.request_id, {
          proposal_id: proposal.proposal_id,
          decision: "cancel",
        });
      } catch {
        /* Server expiry remains the bounded fallback. */
      }
    },
    [api],
  );
  const reconnect = useCallback(async () => {
    setConnection("checking");
    const controller = new AbortController();
    controllers.current.add(controller);
    try {
      const value = await api.health(controller.signal);
      if (mounted.current) {
        setHealth(value);
        setConnection(value.status === "ok" ? "ready" : "offline");
      }
    } catch {
      if (mounted.current) {
        setConnection("offline");
        setHealth(null);
      }
    } finally {
      controllers.current.delete(controller);
    }
  }, [api]);
  useEffect(() => {
    if (connection === "ready") {
      void api
        .getAuthMe()
        .then(setAuthUser)
        .catch(() => setAuthUser(null))
        .finally(() => setAuthChecked(true));
    }
  }, [api, connection]);

  // A 401 anywhere (expired or revoked session) returns to the sign-in page.
  useEffect(() => {
    setUnauthenticatedHandler(() => {
      if (!mounted.current) return;
      setAuthNotice("Your session ended. Sign in to continue.");
      setAuthUser(null);
    });
    return () => setUnauthenticatedHandler(undefined);
  }, []);

  const signedIn = Boolean(authUser?.authenticated);
  const userId = authUser?.user_id ?? null;

  // Signing out (or switching account) must not leave the previous person's
  // conversation on screen.
  useEffect(() => {
    stateLoaded.current = false;
    generation.current++;
    pendingRef.current = null;
    setPending(null);
    setTurns([]);
    setSaved([]);
    setError("");
    setNotice("");
    setPhase("idle");
    setConversationId(crypto.randomUUID());
  }, [userId]);

  useEffect(() => {
    if (connection !== "ready" || !signedIn) return;
    let cancelled = false;
    void (async () => {
      let state: WorkspaceState | null = null;
      try {
        state = await api.getWorkspaceState();
      } catch {
        /* Defaults (local only) are the safe fallback. */
      }
      if (cancelled) return;
      if (state) {
        setMode(state.mode);
        setScope(state.sensitivity_scope);
        setTask(state.task_hint ?? "");
      }
      stateLoaded.current = true;
      const lastId = state?.last_conversation_id;
      if (lastId) {
        try {
          const messages = await api.readConversation(lastId);
          if (cancelled || !mounted.current || messages.length === 0) return;
          setConversationId(lastId);
          setTurns(
            messages.map((item, index) => ({
              key: `${lastId}-${index}`,
              role: item.role,
              text: item.content,
            })),
          );
          setNotice("Restored your last conversation.");
        } catch {
          /* Saving may be off; starting fresh is fine. */
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [api, connection, signedIn, userId]);

  const refreshModels = useCallback(async () => {
    try {
      const overview = await api.listModels();
      if (mounted.current)
        setLocalModels(
          overview.models.filter((item) => item.status === "active"),
        );
    } catch {
      /* The override menu is optional; routing still works without it. */
    }
  }, [api]);
  useEffect(() => {
    if (connection === "ready" && signedIn) void refreshModels();
  }, [connection, signedIn, refreshModels, settingsTab]);

  // Persist workspace choices (never message text) for the next sign-in.
  useEffect(() => {
    if (!signedIn || !stateLoaded.current) return;
    const timer = setTimeout(() => {
      void api
        .saveWorkspaceState({
          mode,
          sensitivity_scope: scope,
          task_hint: task || null,
          last_conversation_id:
            savingEnabled && turns.length > 0 ? conversationId : null,
        })
        .catch(() => undefined);
    }, 400);
    return () => clearTimeout(timer);
  }, [
    api,
    signedIn,
    mode,
    scope,
    task,
    conversationId,
    savingEnabled,
    turns.length,
  ]);

  useEffect(() => {
    if (connection === "ready" && authUser?.authenticated) {
      void refreshSaved();
    }
  }, [connection, authUser?.authenticated, refreshSaved, configOpen]);
  useEffect(() => {
    mounted.current = true;
    void reconnect();
    const active = controllers.current;
    return () => {
      mounted.current = false;
      generation.current++;
      for (const controller of active) controller.abort();
      if (pendingRef.current) void cancelProposal(pendingRef.current);
    };
  }, [reconnect, cancelProposal]);

  const updatePending = (proposal: Proposal | null) => {
    pendingRef.current = proposal;
    setPending(proposal);
  };
  const appendAnswer = (response: ChatResponse) => {
    setTurns((previous) => {
      const next: Turn[] = [
        ...previous,
        {
          key: `${response.request_id}-assistant`,
          role: "assistant",
          text: response.answer,
          response,
        },
      ];
      void persist(next);
      return next;
    });
  };
  // Saving is a side effect of a completed exchange, never a precondition for
  // showing it: a storage failure must not lose the answer on screen.
  const persist = (all: Turn[]) => {
    if (!savingEnabled || all.length === 0) return;
    void api
      .saveConversation(
        conversationId,
        all.map((item) => ({
          role: item.role,
          content: item.text,
          model_id:
            item.role === "assistant"
              ? (item.response?.model_id ?? null)
              : null,
        })),
      )
      .then((data) => {
        if (!mounted.current) return;
        setSavingEnabled(data.enabled);
        setSaved(data.conversations);
      })
      .catch(() => undefined);
  };

  async function openSaved(id: string) {
    if (locked) return;
    try {
      const messages = await api.readConversation(id);
      if (!mounted.current || messages.length === 0) return;
      generation.current++;
      setConversationId(id);
      setTurns(
        messages.map((item, index) => ({
          key: `${id}-${index}`,
          role: item.role,
          text: item.content,
        })),
      );
      setNotice("");
      setError("");
      setConfigOpen(false);
    } catch {
      setError("Could not open that conversation.");
    }
  }

  async function removeSaved(id: string) {
    try {
      await api.deleteConversation(id);
      await refreshSaved();
      if (id === conversationId) clear();
    } catch {
      setError("Could not delete that conversation.");
    }
  }
  function receive(outcome: Outcome) {
    if (outcome.status === "approval_required") {
      updatePending(outcome);
      setNotice("Review the cloud request before continuing.");
    } else if (outcome.status === "success") {
      updatePending(null);
      appendAnswer(outcome);
      setNotice("");
    } else {
      updatePending(null);
      setNotice("Cloud request declined. Your message was not sent onward.");
    }
  }

  function fail(failure: unknown) {
    const problem =
      failure instanceof ApiError ? failure : new ApiError("network");
    setError(problem.message);
    setErrorAction(
      mode !== "local_only" &&
        ["unavailable", "policy_blocked"].includes(problem.code)
        ? "cloud"
        : null,
    );
    setNotice("");
  }

  async function send() {
    const message = prompt.trim();
    if (!message || message.length > 8000 || locked) return;
    const current = ++generation.current;
    const history = historyFrom(turnsRef.current);
    setError("");
    setErrorAction(null);
    setNotice("");
    setTurns((previous) => [
      ...previous,
      { key: `${current}-user`, role: "user", text: message },
    ]);
    setPrompt("");
    setPhase("sending");
    const controller = new AbortController();
    controllers.current.add(controller);
    try {
      const requiredFields = jsonFields
        .split(",")
        .map((value) => value.trim())
        .filter(Boolean);
      if (
        task === "format" &&
        (requiredFields.length > 16 ||
          requiredFields.some(
            (value) => !/^[A-Za-z_][A-Za-z0-9_]{0,63}$/.test(value),
          ) ||
          new Set(requiredFields).size !== requiredFields.length)
      )
        throw new ApiError("invalid_request");
      const body: ChatRequest = {
        prompt: message,
        mode,
        sensitivity_scope: scope,
        ...(history.length ? { history } : {}),
        ...(task ? { task_hint: task } : {}),
        ...(modelChoice ? { preferred_model_id: modelChoice } : {}),
        ...(task === "format" && requiredFields.length
          ? {
              constraints: {
                response_format: "json",
                required_fields: requiredFields,
              },
            }
          : {}),
      };
      lastRequest.current = body;
      const outcome = await api.chat(body, controller.signal);
      if (!mounted.current || generation.current !== current) {
        if (outcome.status === "approval_required")
          await cancelProposal(outcome);
        return;
      }
      receive(outcome);
    } catch (failure) {
      if (mounted.current && generation.current === current) fail(failure);
    } finally {
      controllers.current.delete(controller);
      if (mounted.current && generation.current === current) setPhase("idle");
    }
  }

  async function decide(decision: "approve" | "decline" | "cancel") {
    if (!pending || busy) return;
    const proposal = pending;
    const current = ++generation.current;
    setPhase("approving");
    setError("");
    try {
      const outcome = await api.approval(proposal.request_id, {
        proposal_id: proposal.proposal_id,
        decision,
        ...(decision === "approve"
          ? {
              sanitized_preview: proposal.sanitized_preview,
              digest: proposal.digest,
            }
          : {}),
      });
      if (!mounted.current || generation.current !== current) return;
      const original = lastRequest.current;
      if (
        decision === "decline" &&
        outcome.status === "cancelled" &&
        proposal.reason === "cloud_preferred" &&
        original
      ) {
        // You preferred cloud for this kind of task but declined this one:
        // answer it with the local models instead of dropping it.
        updatePending(null);
        setNotice("Answering locally instead…");
        receive(await api.chat({ ...original, mode: "local_only" }));
        return;
      }
      receive(outcome);
    } catch (failure) {
      if (mounted.current && generation.current === current) {
        updatePending(null);
        void cancelProposal(proposal);
        fail(failure);
      }
    } finally {
      if (mounted.current && generation.current === current) {
        setPhase("idle");
        input.current?.focus();
      }
    }
  }

  const expire = useCallback(() => {
    const proposal = pendingRef.current;
    if (!proposal) return;
    pendingRef.current = null;
    setPending(null);
    setError("Approval expired. Send another message to try again.");
    setNotice("");
    void cancelProposal(proposal);
    input.current?.focus();
  }, [cancelProposal]);

  function clear() {
    generation.current++;
    if (pendingRef.current) void cancelProposal(pendingRef.current);
    updatePending(null);
    setTurns([]);
    setPrompt("");
    setPhase("idle");
    setError("");
    setConversationId(crypto.randomUUID());
    setNotice("Started a new conversation.");
    input.current?.focus();
  }

  if (connection === "ready" && !authChecked) {
    return (
      <div className="auth-page">
        <div className="loading">
          <span className="spinner" aria-hidden="true" />
          <p>Checking your session…</p>
        </div>
      </div>
    );
  }

  if (connection === "ready" && !signedIn) {
    return (
      <AuthGate
        api={api}
        notice={authNotice}
        onAuthenticated={(user) => {
          setAuthNotice("");
          setAuthUser(user);
        }}
      />
    );
  }

  return (
    <div className="workspace">
      <aside className="sidebar" aria-label="Workspace information">
        <a className="brand" href="/" aria-label="Ecolm home">
          <img src="/icon.svg" width="36" height="36" alt="" />
          ecolm<span>LOCAL WORKSPACE</span>
        </a>
        <div className="workspace-label">WORKSPACE</div>
        <button
          className="nav-current nav-button"
          onClick={clear}
          disabled={phase === "approving"}
        >
          <span aria-hidden="true">＋</span> New conversation
        </button>
        <button
          className="nav-button"
          onClick={() => setSettingsTab("models")}
          aria-haspopup="dialog"
        >
          <span aria-hidden="true">▤</span> Models
        </button>
        {savingEnabled && (
          <nav className="saved-list" aria-label="Saved conversations">
            <div className="workspace-label">SAVED</div>
            {saved.length === 0 ? (
              <p className="saved-empty">No saved conversations yet.</p>
            ) : (
              <ul>
                {saved.map((row) => (
                  <li
                    key={row.id}
                    className={
                      row.id === conversationId ? "current" : undefined
                    }
                  >
                    <button
                      className="saved-open"
                      onClick={() => void openSaved(row.id)}
                      disabled={locked}
                      title={row.title}
                    >
                      {row.title}
                    </button>
                    <button
                      className="saved-delete"
                      onClick={() => void removeSaved(row.id)}
                      aria-label={`Delete ${row.title}`}
                      disabled={locked}
                    >
                      ×
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </nav>
        )}
        <div className="sidebar-bottom">
          <div className="device-icon" aria-hidden="true">
            ⌘
          </div>
          <strong>On your terms.</strong>
          <p>
            {savingEnabled
              ? "Conversations are saved to this device under your account."
              : "Saving is off: chats live only in this tab. Turn on saving in Settings to keep them across sign-ins."}
          </p>
          <span className="sidebar-tag">
            {authUser?.username
              ? `Signed in as ${authUser.username}`
              : "Local workspace"}
          </span>
        </div>
      </aside>
      <main>
        <header className="topbar">
          <div>
            <span className="subtle">Workspace /</span>{" "}
            {turns.length > 0 ? "Conversation" : "New conversation"}
          </div>
          <div className="topbar-actions">
            <div className="connection">
              <span
                className={`connection-dot ${connection}`}
                aria-hidden="true"
              />
              {connection === "ready"
                ? `${health?.mode === "mock" ? "Mock broker" : "Broker"} connected`
                : connection === "checking"
                  ? "Connecting…"
                  : "Broker unavailable"}
              {connection === "offline" && (
                <button onClick={() => void reconnect()}>Reconnect</button>
              )}
            </div>
            <AuthBar
              connection={connection}
              user={authUser}
              onOpenAccount={() => setSettingsTab("account")}
            />
            <button
              className="quiet"
              onClick={() => setConfigOpen(true)}
              aria-haspopup="dialog"
            >
              Settings
            </button>
            <button
              className="quiet"
              onClick={clear}
              disabled={phase === "approving" || turns.length === 0}
            >
              New chat
            </button>
          </div>
        </header>
        <div className="main-layout">
          <section className="chat-area" aria-label="Local chat">
            <div className="demo-banner">
              <span className="pill">
                {health?.mode === "real" ? "Local runtime" : "Synthetic demo"}
              </span>
              <p>
                {health?.mode === "real"
                  ? "Verified local models. Responses are inspected and restored on this device."
                  : health?.notice === "ollama_unavailable_using_mock"
                    ? "Ollama is unavailable. This session is using synthetic mock models."
                    : health?.mode === "injected"
                      ? "Injected broker. Verify its configured providers before use."
                      : "Mock models and a fixture privacy scanner. Use invented examples."}
              </p>
            </div>
            <div className="conversation" aria-busy={busy}>
              {turns.length === 0 && !busy && !pending ? (
                <div className="empty-state">
                  <div className="empty-symbol" aria-hidden="true">
                    ✳
                  </div>
                  <h2>What's on your mind?</h2>
                  <p>
                    Ask anything. Local models answer first; cloud only runs if
                    you allow it and local cannot.
                  </p>
                  <div className="examples">
                    {examples.map((example) => (
                      <button
                        key={example}
                        onClick={() => {
                          setPrompt(example);
                          input.current?.focus();
                        }}
                      >
                        {example}
                      </button>
                    ))}
                  </div>
                </div>
              ) : (
                <ol className="transcript">
                  {turns.map((turn, index) =>
                    turn.role === "user" ? (
                      <li key={turn.key} className="turn turn-user">
                        <span className="turn-role">You</span>
                        <div className="bubble">{turn.text}</div>
                      </li>
                    ) : (
                      <li key={turn.key} className="turn turn-assistant">
                        <span className="turn-role">
                          {turn.response?.mock ? "Mock model" : "Assistant"}
                        </span>
                        {turn.response ? (
                          <Answer
                            result={turn.response}
                            previousModel={
                              turns
                                .slice(0, index)
                                .reverse()
                                .find((item) => item.response)?.response
                                ?.model_id
                            }
                          />
                        ) : (
                          <article className="answer">
                            <Markdown text={turn.text} />
                          </article>
                        )}
                      </li>
                    ),
                  )}
                </ol>
              )}
              {busy && (
                <div className="loading">
                  <span className="spinner" aria-hidden="true" />
                  <p>
                    {phase === "sending"
                      ? "Working through the local broker…"
                      : "Finishing your decision…"}
                  </p>
                </div>
              )}
              <p className="live-status" role="status">
                {notice}
              </p>
              {error && (
                <div className="error" role="alert">
                  {error}
                  {errorAction === "cloud" && (
                    <button
                      type="button"
                      className="quiet small"
                      onClick={() => setSettingsTab("cloud")}
                    >
                      Open cloud settings
                    </button>
                  )}
                </div>
              )}
              <div ref={bottom} />
            </div>
            <form
              className="composer"
              onSubmit={(event) => {
                event.preventDefault();
                void send();
              }}
            >
              <div
                className="mode-switch"
                role="radiogroup"
                aria-label="Where this message may be answered"
              >
                {(Object.keys(modes) as Mode[]).map((value) => (
                  <button
                    key={value}
                    type="button"
                    role="radio"
                    aria-checked={mode === value}
                    className={
                      mode === value ? "mode-chip active" : "mode-chip"
                    }
                    onClick={() => setMode(value)}
                    disabled={locked}
                    title={modeNotes[value]}
                  >
                    {modeShort[value]}
                  </button>
                ))}
                <select
                  aria-label="Task"
                  className="task-select"
                  value={task}
                  onChange={(event) => setTask(event.target.value as Task | "")}
                  disabled={locked}
                >
                  <option value="">Auto-detect task</option>
                  {(Object.keys(taskNames) as Task[]).map((value) => (
                    <option key={value} value={value}>
                      {taskNames[value]}
                    </option>
                  ))}
                </select>
                {localModels.length > 1 && (
                  <select
                    aria-label="Model"
                    className="task-select model-select"
                    value={modelChoice}
                    onChange={(event) => setModelChoice(event.target.value)}
                    disabled={locked || mode === "cloud_only"}
                  >
                    <option value="">Auto model</option>
                    {localModels.map((item) => (
                      <option key={item.id} value={item.id}>
                        {item.runtime_tag}
                      </option>
                    ))}
                  </select>
                )}
              </div>
              <p className="field-note mode-note">{modeNotes[mode]}</p>
              <label htmlFor="prompt">Your message</label>
              <textarea
                ref={input}
                id="prompt"
                value={prompt}
                onChange={(event) => setPrompt(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === "Enter" && !event.shiftKey) {
                    event.preventDefault();
                    void send();
                  }
                }}
                maxLength={8000}
                rows={3}
                placeholder="Ask anything…  (Enter to send, Shift+Enter for a new line)"
                disabled={locked}
                aria-describedby="prompt-help"
              />
              <div className="composer-footer">
                <span id="prompt-help">
                  {prompt.length.toLocaleString()} / 8,000 characters ·{" "}
                  {savingEnabled ? "Saved to your account" : "Not saved"}
                </span>
                {phase === "sending" ? (
                  <button
                    type="button"
                    onClick={() => {
                      generation.current++;
                      for (const controller of controllers.current)
                        controller.abort();
                      setPhase("idle");
                      void api.cancelChat().catch(() => undefined);
                      setNotice(
                        "Stopped. The model was told to stop generating.",
                      );
                    }}
                  >
                    Stop
                  </button>
                ) : (
                  <button
                    className="primary"
                    type="submit"
                    disabled={
                      locked || !prompt.trim() || connection !== "ready"
                    }
                  >
                    Send message
                  </button>
                )}
              </div>
            </form>
            <p className="below-composer">
              Local-first by default. Responses can be inaccurate; structure
              checks do not verify facts.
            </p>
          </section>
        </div>
        <footer className="page-footer">
          <span>ecolm · Local-first LLM broker</span>
          <span>
            {health?.mode === "real" ? "Local workspace" : "Mock workspace"} ·{" "}
            {savingEnabled ? "Chats saved to your account" : "Chats not saved"}
          </span>
        </footer>
      </main>
      {settingsTab && (
        <SettingsPage
          tab={settingsTab}
          onTab={setSettingsTab}
          onClose={() => setSettingsTab(null)}
          panels={{
            chat: (
              <section className="config-group">
                <span className="eyebrow">For each request</span>
                <label htmlFor="mode">Privacy mode</label>
                <select
                  id="mode"
                  value={mode}
                  onChange={(event) => setMode(event.target.value as Mode)}
                  disabled={locked}
                >
                  {Object.entries(modes).map(([value, label]) => (
                    <option key={value} value={value}>
                      {label}
                    </option>
                  ))}
                </select>
                <p className="field-note">{modeNotes[mode]}</p>
                <label htmlFor="scope">Sensitivity</label>
                <select
                  id="scope"
                  value={scope}
                  onChange={(event) => setScope(event.target.value as Scope)}
                  disabled={locked}
                >
                  <option value="unspecified">Unspecified</option>
                  <option value="non_sensitive">Non-sensitive</option>
                  <option value="confidential">Confidential</option>
                </select>
                <p className="field-note">
                  A request label. Scanning and policy checks still apply.
                </p>
                <label htmlFor="task">Task hint</label>
                <select
                  id="task"
                  value={task}
                  onChange={(event) => setTask(event.target.value as Task | "")}
                  disabled={locked}
                >
                  <option value="">Detect automatically</option>
                  {(Object.keys(taskNames) as Task[]).map((value) => (
                    <option key={value} value={value}>
                      {taskNames[value]}
                    </option>
                  ))}
                </select>
                <p className="field-note">
                  Guide the router without changing privacy policy.
                </p>
                {task === "format" && (
                  <>
                    <label htmlFor="json-fields">Required JSON fields</label>
                    <input
                      id="json-fields"
                      value={jsonFields}
                      onChange={(event) => setJsonFields(event.target.value)}
                      maxLength={256}
                      placeholder="e.g. answer, result"
                      disabled={locked}
                    />
                    <p className="field-note">
                      Optional comma-separated field names. Checks structure
                      only.
                    </p>
                  </>
                )}
              </section>
            ),
            routing: (
              <RoutingPanel
                api={api}
                connection={connection}
                onChanged={() => void refreshModels()}
              />
            ),
            cloud: <CloudSettings api={api} connection={connection} />,
            models: <ModelsPanel api={api} connection={connection} />,
            privacy: (
              <>
                <h3>Privacy &amp; storage</h3>
                <Settings api={api} connection={connection} />
                <MaskTermsPanel api={api} connection={connection} />
              </>
            ),
            analytics: <Dashboard api={api} connection={connection} />,
            account: authUser?.authenticated ? (
              <AccountPanel
                api={api}
                user={authUser}
                onSignedOut={(user) => {
                  setSettingsTab(null);
                  setAuthUser(user);
                }}
                onClaimed={() => void refreshSaved()}
              />
            ) : null,
          }}
        />
      )}
      {pending && (
        <ApprovalDialog
          proposal={pending}
          busy={phase === "approving"}
          onDecision={(decision) => void decide(decision)}
          onExpire={expire}
        />
      )}
    </div>
  );
}
