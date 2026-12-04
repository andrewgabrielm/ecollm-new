# ecolm — a local-first LLM broker

A chat application that answers from **small language models running on your own
machine**, and only reaches a cloud provider when you allow it: on local failure, or for
the task types you chose to send to the cloud. Prompts are scanned for identifiers and
masked before they reach any model; in *Ask first* mode a cloud call shows you the exact
text that will leave the machine and waits for your approval.

Everything runs on loopback. Local accounts keep each person's chats and settings apart
on a shared device; there is no server component and no telemetry leaves the device.

---

## Quick start

### Prerequisites

| Requirement | Version | Notes |
| --- | --- | --- |
| Python | 3.11 | One `.venv` in the project root; never a global install |
| uv | 0.11.8 | Dependency management |
| Node / npm | 24.11.1 / 11.6.2 | Frontend only |
| [Ollama](https://ollama.com) | 0.17+ | Local model runtime |

### First time

```sh
uv venv --python 3.11 .venv --no-python-downloads   # only if .venv is absent
make install
```

Pull the two models the catalog has reviewed and verified:

```sh
ollama pull qwen2.5:1.5b
ollama pull qwen2.5-coder:1.5b
```

### Every time

Ollama must be running first — the broker will not start real models without it. It is
often already running, because the Ollama desktop app starts it on login. Check before
starting another one:

```sh
curl -s http://127.0.0.1:11434/api/version
```

If that prints a version, Ollama is up — skip to the next step. If it prints nothing,
start it and leave it running in its own terminal:

```sh
ollama serve
```

`Error: listen tcp 127.0.0.1:11434: bind: address already in use` just means it was
already running. Nothing is wrong; carry on.

Then, in another terminal:

```sh
MOCK_MODE=0 make app-start
```

Open **<http://127.0.0.1:5173>**. The first time, you create the first account; it
becomes the **device owner** (see [Accounts](#accounts)).

**Windows, one click:** double-click `start.cmd` in the project folder (or run
`start.cmd -Mock` for synthetic models). It clears a stale lock from a previous crash,
starts Ollama if it isn't running, opens the backend and the UI in their own windows,
waits for each, and opens the browser. `stop.cmd` stops both (Ollama keeps running).
It works even though PowerShell scripts are disabled on the machine, and it uses the
root `.venv` when present.

**Desktop app (branch `desktop-app`, experimental):** the same broker and UI in one
native window, with no Vite or Node at runtime.

- Run from source: `python -m desktop` (add `--mock` for synthetic models). It needs
  `pywebview` and a built UI (`cd frontend && npm run build`).
- Build an executable: `desktop\build.cmd` → `dist\ecolm\ecolm.exe`. It needs the root
  `.venv` with the `desktop` extra:
  `uv venv --python 3.11 .venv && uv sync --locked --extra privacy-model --extra desktop`.
- Build an installer: `desktop\build-installer.cmd` →
  `dist\installer\ecolm-setup-<version>.exe` (needs Inno Setup 6:
  `winget install --id JRSoftware.InnoSetup -e --scope user`). It installs per-user
  (no admin) to `%LOCALAPPDATA%\Programs\ecolm`, adds a Start-menu entry and an
  uninstaller, and offers an optional desktop shortcut and a demo-mode shortcut. It
  warns if Ollama isn't installed. Uninstalling asks before deleting your data (the
  default is to keep it). The installer is unsigned, so Windows SmartScreen shows
  "unknown publisher".
- Data lives in `%LOCALAPPDATA%\ecolm\` instead of `var\`. On first run from source,
  the existing `var\broker.sqlite3` and trained routers are **copied** (never moved).
  A built exe can do the same with `--import-from C:\path\to\repo\var`.
- The app picks a free loopback port on each launch. It adds the write token only to
  same-origin requests, server-side, so the token never reaches the page. Only one
  copy runs at a time.
- Ollama is still a separate install. Without it the app opens and reports that no
  local models are available.

**Windows by hand** (two PowerShell windows):

```powershell
# window 1: backend (leave out the MOCK_MODE line for mock models)
$env:PYTHONPATH = (Get-Location).Path
$env:MOCK_MODE = "0"
python -m backend.api.server --ui

# window 2: UI
cd frontend; npm run dev
```

Stop the backend with **Ctrl+C**. Closing the window instead can leave `var\runtime.lock`
behind; if startup then fails with `runtime_operation_active_or_stale_lock` and no backend
is running, delete that file. Restart the UI whenever you restart the backend (it reads
the backend's bridge token at startup).

`app-start` launches the API and the UI together, checks both ports are free, clears a
stale UI socket from a previous crash, and waits for the backend to answer before starting
the frontend. Ctrl-C stops both.

```sh
make app-status   # what is running, which ports are held
make app-stop     # stop both, clean up
make app-reset    # clean slate before starting again
```

### Cleaning up before a fresh start

If a previous run was killed rather than stopped — closed terminal, crash, `kill -9` — it
can leave a PID file, a held port or a stale UI socket behind, and the next `app-start`
then fails with a port or socket error. One command clears all of it:

```sh
make app-reset
```

It stops anything this script started, removes stale PID files and the UI socket, and
prints `Clean. Ready to start.` It is safe to run when nothing is running.

It deliberately **does not kill processes it did not start** — if something else is
holding port 8000 or 5173 it names the process and exits non-zero, so an unrelated server
is never taken down by surprise. Ollama is also left running, since it is slow to reload
and shared with anything else using it.

To clear the app's own local state as well — saved conversations, telemetry, cache — the
whole directory is disposable:

```sh
make app-reset
rm -rf var/         # deletes saved chats, telemetry and cache; not reversible
```

### Without Ollama

Omit `MOCK_MODE=0` and the app runs on synthetic mock models. Nothing is downloaded and no
inference happens — useful for working on the UI, but the answers are fixtures, not a
model. The UI says **Synthetic demo** so the two are never confused.

### Checking it works

`http://127.0.0.1:8000/api/health` reports the truth about the current state:

```json
{"status":"ok","mode":"real","eligible_local_models":2,"worker_limit":1}
```

If Ollama stops while the app is running, this becomes `"status":"degraded"` with
`"eligible_local_models":0` rather than failing silently.

---

## How a request flows

The order is fixed, and the policy gate is the only door to generation. Routing cannot
skip it, and neither can a provider.

```
your message
    │
    ▼
 validate ─────────── reject malformed input, bounded sizes
    │
    ▼
 compose ──────────── current date + prior turns + new message, as one text
    │
    ▼
 mask ─────────────── scan for identifiers, substitute placeholders
    │                 (fails closed: no mask, no generation)
    ▼
 classify ─────────── task category, from the new message only
    │
    ▼
 route ────────────── rank eligible local models into an immutable plan
    │
    ▼
 POLICY GATE ──────── the only path to a model
    │
    ├── local cascade ──── model A, then model B if A fails validation
    │                      (your per-task or per-message model choice goes first)
    │
    └── cloud ──────────── only if the mode allows it AND
                            (local failed, OR you chose "prefer cloud" for this task,
                             OR the mode is Cloud only)
                            AND no hard-blocked identifier is present
                            AND (in Ask first) you approved this exact text
                            (if a preferred cloud call fails, the local model answers)
    │
    ▼
 inspect ──────────── check the answer before you see it
    │
    ▼
 restore ──────────── put your real values back, locally
```

**Masking before routing** is deliberate: the sanitized text is the only thing that becomes
trusted input, so no component downstream can ever see the raw prompt.

---

## Features

### Chat

- Multi-turn conversation with real memory — follow-ups like "now add them together" work.
- Enter sends, Shift+Enter for a newline.
- The mode chips above the message box choose where it may be answered: **Local**,
  **Ask first**, **Auto cloud**, **Cloud**. Next to them: a task hint and, with two or
  more local models, a model picker for this message.
- Each answer shows the model, the detected task, a **switched model** tag when it differs
  from the previous answer, the route, and latency.
- Messages sent while a model is busy wait their turn instead of failing. **Stop** cancels
  the running generation, so the next message starts straight away.

### Accounts

- The first account created on a device is the **owner**. After that the sign-in page no
  longer offers registration; the owner adds accounts in Settings → Account.
- Each account has its own saved chats, privacy settings, routing choices and analytics,
  and gets its privacy mode, task hint and last conversation back on sign-in.
- Five wrong passwords lock that username for 60 seconds.
- Conversations saved before accounts existed can be moved into the owner's account
  (Settings → Account).
- Accounts separate people sharing a device; they do not protect against someone with
  access to your Windows account or the `var/` directory.

### Local models and routing

Models are pinned by digest in `backend/config/catalog.yaml` and verified against that
digest after download. Two are installed by the quick start:

| Model | Declared for | |
| --- | --- | --- |
| `qwen2.5:1.5b` | qa, summarise, reason | installed |
| `qwen2.5-coder:1.5b` | code, format, extract | installed |
| `qwen2.5:0.5b` | qa, classify | reviewed, downloadable from the app |

Routing uses the task the message is classified as, and the model that declares it. When
memory only fits one model, the broker unloads the idle one (never deletes it, and never
touches models you run outside ecolm) so switching actually happens. If the first model
returns structurally invalid output (for example, malformed JSON when JSON was required),
the broker cascades to the second.

**Settings → Routing:** pin a local model per task type (or leave it on *Auto*), and tick
**Prefer cloud** for task types you want answered by the cloud first.

**Settings → Models:**

- Status of each model (active, loaded, installed, not installed) and whether it fits
  this machine.
- **Measure speed** runs one short fixed prompt per model and records tokens/second and
  time per answer on *this* device. It measures speed, not quality, and does not change
  routing.
- **Download** (owner only) a reviewed model through a single-use plan: size and disk
  shown first, digest checked against the registry before pulling and verified again
  after.
- **Candidates** in `backend/config/catalog_candidates.yaml` (`phi4-mini`, `llama3.2:3b`,
  `gemma3:4b`, `gemma3:1b`) carry registry-verified digests but no license approval. The
  owner reads the linked license and clicks *approve*; the approval is bound to that
  digest. A newly approved candidate starts routing after a backend restart.

### Privacy

Detection is restricted to identifiers matched by **regex or checksum** — email, phone,
credit card (Luhn-validated), SSN, IBAN, passport, driver's licence, bank number, ITIN,
crypto and IP addresses. Those are masked before any model sees them and restored only in
the answer shown to you.

Ordinary words are **not** masked. Presidio's name/place/organisation recognisers are
switched off because, with the small spaCy model, they tag ordinary vocabulary — they
read "Generate" as a person's name and "France" as a location, which replaced the words
the model needed and made it refuse to answer.

**The trade-off this makes:** a person's name typed into a prompt is not masked unless
you list it (below), so otherwise it reaches an authorized cloud provider as written. The
entity list is a single tuple in `backend/privacy/analyzer.py` and is deliberately not
reachable from the browser.

**Always mask these words** (Settings → Privacy & storage, per account): names, companies,
project names or anything else you list are matched as whole words, ignoring capitals, and
masked exactly like detected identifiers — before any local or cloud model sees them,
including the cloud-approval preview. The list is encrypted with Windows DPAPI before it
is stored (memory-only on other platforms). Small models sometimes write their own
stand-in (for example "[Recipient's Name]") instead of repeating the placeholder; the word
still never reaches the model, but then it cannot be put back into the answer.

### Cloud providers (optional, off by default)

Settings → **Cloud**. Groq is seeded; presets (OpenAI, Gemini, Claude and others) or any
OpenAI-compatible `/chat/completions` endpoint can be added.

Each provider card has three steps:

1. **API key**: paste it. Tick **Remember on this device** to keep it across restarts; it
   is then encrypted with Windows' per-user data protection (DPAPI) before it is stored.
   Without the tick, keys stay in memory and clear on restart. Keys are never echoed back.
2. **Model**: chosen from the models that key can reach. The choice is always kept.
3. **Test connection**: checks the key and model without sending any prompt.

The summary line names the provider cloud requests will go to (**In use**). In *Auto
cloud* and *Cloud* modes, if that provider fails, the next ready one is tried once; in
*Ask first* your approval covers one exact provider, so there is no failover.

Adding a destination widens where your text may travel, so it requires the local write
token, must be `https`, and must use a DNS hostname — address literals are refused, so the
cloud path cannot be pointed at loopback, a private range or a cloud metadata service.

### Saved chats (optional, off by default)

Settings → Privacy & storage → **Save chat history**, per account. Conversations persist
in local SQLite, appear in the sidebar, and the last one reopens on sign-in. This is the
only feature that writes prompts and answers to disk. Turning it off deletes your saved
conversations immediately; other accounts keep theirs.

**Local learning** stays disabled until a trained router has been promoted on the device
(`make train-router`, `make promote-router`); until then the rules router decides.

### Dashboard

Request counts, routes and latency, opt-in and aggregate-only. Prompt and answer text
never reach it.

---

## What is stored, and where

| Data | Location | Default |
| --- | --- | --- |
| Current conversation | Browser memory | Always |
| Accounts, sessions | `var/broker.sqlite3` (PBKDF2 password hashes, hashed tokens) | Always |
| Per-account settings, mode, last conversation id | `var/broker.sqlite3` (no message text) | Always |
| Saved conversations | `var/broker.sqlite3`, per account | **Off** |
| Cloud API keys | Process memory; DPAPI-encrypted in `var/` only if you tick *Remember* | Memory only |
| Chosen cloud model per provider | `var/broker.sqlite3` | Always |
| Placeholder maps | Process memory, request-scoped | Never persisted |
| Telemetry | `var/broker.sqlite3`, per account | **Off** |
| Answer cache | `var/broker.sqlite3` | **Off** |
| Model speed measurements, license approvals | `var/broker.sqlite3` | When you run or approve them |

Everything under `var/` is git-ignored. Deleting it resets the app.

---

## Project layout

```
backend/
  api/               FastAPI routes, request/response contracts, loopback guards
  broker/            Orchestrator, policy gate, routers, classifier
  privacy/           Analyzer, sanitizer, placeholder map, output inspector
  providers/         Ollama adapter, OpenAI-compatible cloud adapter, mocks
  model_management/  Catalog, hardware probe, registry, install lifecycle
  storage/           SQLite connection, migrations, conversations, destinations
  cache/  telemetry/  profiles/  learning/  config/
frontend/src/        React UI, generated API types, runtime-validating client
evaluation/          Benchmark fixtures and results
var/                 Local state (git-ignored)
```

The TypeScript API client is **generated from the live FastAPI schema**
(`make generate-api`); `make check-api` fails the build on drift, so the frontend cannot
disagree with the backend about a contract.

---

## Development

```sh
make lint            # ruff, strict mypy, secret scan, tsc, prettier, contract drift
make test            # offline pytest, sockets disabled
make test-privacy    # privacy suite
make test-ui         # TypeScript, RTL, production build
make smoke           # mock API + Playwright
make release-check   # all of the above
make help            # every implemented target
```

No test contacts a real endpoint, starts a runtime, or runs inference. Cloud and local
provider behaviour is exercised through intercepted HTTP.

Owner-run commands that touch real hardware or download anything are separate and
interactive: `profile-hardware`, `catalog-status`, `model-install`, `real-smoke`,
`feasibility`.

---

## Known limitations

These are real and currently true. None of them fail silently.

- **Task detection is keyword rules.** `make eval-classifier` reports accuracy on three
  invented sets; on messages it was not tuned on it is about 76% (the old rules: 39%).
  Set the task hint when it guesses wrong.
- **Routing uses declared tasks, not measured quality.** No quality benchmark has been
  run, so the router picks the model whose catalog entry declares the task. *Measure
  speed* records speed only. Pin a model per task in Settings → Routing if you disagree.
- **No tool calling.** Live data — weather, news, your calendar — cannot be fetched. The
  model answers from training data or declines. A cloud provider does not change this.
- **Small models.** 1.5B parameters. Fast and private, noticeably weaker than a
  frontier model at reasoning and long-form writing.
- **One generation at a time.** The real broker runs a single worker; further messages
  queue (up to 8, for at most 120 s) rather than fail.
- **"Remember on this device" is Windows-only.** Elsewhere cloud keys stay session-only.
- **Newly approved candidate models need a backend restart** before they are routed to.
- **Answer cache skips conversations.** The cache key does not include history, so any
  request carrying prior turns bypasses the cache rather than risk returning an answer
  from a different conversation.
- **Context is 8192 tokens.** Long conversations are trimmed oldest-first by the client,
  within limits that are derived from the window so they cannot silently overflow.

`BUILD_STATUS.md` records observed evidence for each of these, including the commands run
and what they printed.
