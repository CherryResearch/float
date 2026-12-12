# float 

float is an experimental local-first learning agent designed to run on locally managed hardware with a focus on privacy. float specializes in long-term memory, background reflection, and user-controlled data collection, and is intended to be modular without requiring hosted infrastructure.

please know: float is still in the early stages of development. feedback, testing, and suggestions would be appreciated.

<img alt="float logo" src="docs/resources/floatlogo_transparent.png" />

## Overview

float leverages language models and a modular architecture to provide a platform for learning and interaction. I started working on this app to have a space to learn about AI and create a central, user-controlled platform for researching inference techniques and building domain-specific reinforcement learning sets. The long-term goal for float is a passive background knowledge agent that can learn, iterate, and model topics from serious research to daily life while keeping local data and user oversight first.

![Float UI snapshot](docs/ui-snapshot-2026-04-12.png)

## Status (Working Now vs Planned)

### Working now (alpha)
- Multi-mode chat (API, local, server) with model selection and conversation history stored under `data/conversations/`.
- Memory sensitivity labels and external-retrieval controls (alpha; cross-store and per-request privacy enforcement still need hardening).
- Built-in tools with approvals and scheduling; tool calls and thought/tool streams show up in the Agent Console.
- Browser-first computer use with shared session-backed tools, screenshot results in chat, native OpenAI computer-tool passthrough for API mode, and an experimental Windows desktop runtime.
- Memory + RAG with Knowledge UI, plus `threads` semantic tagging. Text-based durable memories and flexible embeddings work in tandem.
- Attachments + media viewer for images, PDFs, and common audio formats.
- Calendar events + scheduled actions/tasks, with durable Activity receipts, scheduled-tool permission/approval enforcement, bounded retries, cooperative stop, prompt restart checkpoints, and opt-in provider process isolation. Unknown external effects require reconciliation; non-cooperative tool isolation and enforcement across other execution lanes remain incomplete.
- Conversation export/import (markdown/json/text) and history management, including OpenAI-style export ZIP ingest from the History sidebar via file upload (MD/JSON/text/ZIP), currently by selecting a zip and saving a new conversation, but this flow is not yet manually tested.
- Reflections: bounded background thought tasks can review recent chats, memories, or a user-supplied question, then store useful notes or follow-ups without becoming an always-on autonomous process.
- Write history: action/write tracking with tunable retention helps inspect tool-side changes. Graph undo/redo restores captured values and complete claim roles transactionally for the selected graph records. Mixed-section undo and Action History JSON are outside that transaction; cross-store crash recovery and incomplete historical snapshots remain limitations.

### Planned / In progress
- *workflows* chain together models to create a smooth and customizable experience; bounded recursion allows for more complex behavior.
- *streaming* live, voice, and video based interaction with plans to connect to a Float server (pc -> cloud gpu, or pc -> phone) securely.
- *file management* float is intended to work with a desktop environment; control over files in the `data/` directory is a long-term goal.
- *persistence* float is intended to spend more time observing and thinking than responding. The current reflection system is bounded and inspectable; unattended background review, live observation, and long-form rolling conversations with context compacting are still being expanded.
- *proactive* float aims to grow into the ability to message the user directly for clarification while reasoning and to suggest tasks and events (for example, a "project review").
- *sensitivity detection* privacy-aware routing and masking so sensitive requests can stay local or be redacted before leaving the device.

## Command entry shortcuts
float's composer understands inline command tokens so you can trigger tools or search helpers without leaving the textarea. Typing `%{toolname}` (e.g. `%remember ...`) immediately flags the name as a tool call, `./` starts file search, `//` starts embedded-memory search, and `.//` blends both result sets. Suggestions appear alphabetically (like a terminal's `Tab` completion), render with a hyperlink-like treatment, and backspace at the end of a linked argument removes the link without losing the text.

**Settings → Output → Self** holds Float’s observations about its own habits and changing views. The file starts empty. By default Float can write a note, and chats on your device include up to 600 characters in the selected local or hosted model’s context. You can edit the notes, see which chat they came from, restore earlier text, limit excerpts to local models, or turn writing and chat use off independently.

| Trigger | Behavior |
| --- | --- |
| `%{toolname}` (for example `%remember ...`) | Calls a registered tool with the rest of the line as the payload. Suggestions are alphabetical and Tab accepts the highlighted entry before you finish typing the arguments. |
| `./` (file search) and `//` (memory search) | Begin inline lookups scoped to repository/file contents or saved memories. Results look like links you can click to insert structured context; Tab cycles through matches in lexical order. |
| `.//` | Performs a blended search across both files and memories so a single lookup can pull from either surface without switching commands. |

These inline tokens remain clickable until you delete the trailing space or the entire link, and hitting Backspace when your cursor sits just after the linked text automatically unlinks it so you can edit the raw words.

## Architecture

- **Language Models**: Local Transformers checkpoints (GPT-OSS and Gemma 4 lanes first), managed local providers (LM Studio/Ollama/custom OpenAI-compatible servers), and cloud API endpoints. Defaults focus on OpenAI `chat-latest` (shown in the UI as `GPT latest (...)`) for API chat and `gpt-oss-20b` for local chat. Hugging Face is used for gated local downloads, and API endpoints can be changed to other providers.
- **Data Store**: SQLite is the canonical store for durable memory, knowledge chunks, and the lightweight graph/claim substrate; Chroma is the local retrieval mirror, and Weaviate remains an optional vector backend. Using tool calls or manual user input, float can update, edit, store, and reason about memories. Ideally, long-form content is preserved without forcing everything into a naive vector-only search path. File-system interaction with markdown in a float workspace is being tested.
- **Tool Calling**: Built-in tools cover discovery, memory, retrieval, web, managed file access, compaction, reflections, action history, and guarded computer/capture surfaces. MCP remains available for external tool servers but is not required for built-ins.
- **Modular Design**: Allows for easy replacement of internal models and features.
- **Privacy**: `FLOAT_MEM_KEY` enables encryption of secret values in the memory store. New secret-memory Knowledge copies contain references, and protected/secret text is excluded from remote retrieval mirrors. Chat retrieval and recall results use the request's destination policy. Existing derived data, previously saved conversation text, and diagnostic captures still need separate review; this is not a blanket encryption or automatic redaction guarantee.
- **Workspaces**: each float deployment is based around an internal workspace folder that contains these databases and files, which can be synced selectively, including as nested source-owned workspaces, between devices or instances.


## Setup Instructions

### Prerequisites

- **Python 3.11+**
- **Node.js 20+** with npm (in WSL use NVM)
- **Redis server** (required for Celery/background workers; optional for backend/frontend-only local runs)
- *Docker* (optional backend-image experiment; not the recommended alpha path)

### Dependency Management with Poetry

We recommend using Poetry to manage Python dependencies, extras, and project packaging.

```bash
# Install Poetry (if not already installed)
pip install pipx
pipx install poetry
pipx ensurepath
poetry install
npm install
```
# Activate the project environment.
# Poetry locks the CPU-compatible reference pair. For CUDA, replace only the
# wheel source while keeping the versions declared in pyproject.toml aligned.
```bash
poetry env activate
# This prints the command to activate the associated environment.
poetry run python -m pip install --upgrade --force-reinstall --index-url https://download.pytorch.org/whl/cu128 torch==2.10.0 torchvision==0.25.0
```
CPU-only fallback (fixes `torchvision::nms` mismatch errors):
```bash
poetry run python -m pip install --upgrade --force-reinstall --index-url https://download.pytorch.org/whl/cpu torch==2.10.0 torchvision==0.25.0
```
Do not mix a Torch wheel from one release pair with torchvision from another.
`torchaudio` is not a Float dependency and does not need to be installed.
Then launch the servers with the provided CLI:
```bash
poetry run float
```

The terminal keeps the host name, IP addresses, local URLs, selected engine,
model and health in a fixed header. Where available, it shows GPU VRAM and system RAM side by side.
With Maya selected, the header also shows Inkling's load state, context and
sampling defaults. Scrollback stays quiet after the ready message unless a
problem needs attention or a failed request recovers. Use `--plain` for the
full service output or `--no-pinned-header` for service output with a banner.

Optional computer-use bootstrap:
```powershell
powershell -ExecutionPolicy Bypass -File scripts/bootstrap_computer_use.ps1
poetry run python scripts/computer_use_smoke.py --target all
```
This installs the Playwright browser runtime, installs Chromium, and runs direct browser plus Windows smoke checks. On non-Windows hosts, the browser runtime is the primary target and the Windows runtime is intentionally not expected to run.

### API connection

once launched, navigate to settings, and ensure the url points to https://api.openai.com/v1/responses
then add your openai API key from platform.openai.com
  - Float keeps only `chat-latest` as a static API fallback and polls the configured provider through `/api/openai/models` for concrete choices. The catalog prevents new selection of known deprecated or removed ids while preserving an old saved choice long enough to show a migration target. The model selector displays `GPT latest (model)` when provider inventory can infer the current concrete GPT family model. Message details use that response's recorded model identity; if no concrete model was reported, they say `GPT latest (model not reported)`.
  - Under **Settings → Models & Retrieval → Model library**, paste a Hugging Face model URL or `owner/repo` to add it to your personal catalog. Choose **Direct Transformers** for compatible checkpoints or **Provider / GGUF** for weights intended for LM Studio, Ollama, or another provider. Adding the link does not download weights until you use the model download control.

### Hugging Face tokens (for gated model downloads)

Some local models (e.g. Gemma) are gated on Hugging Face. Create a personal access token at https://huggingface.co/settings/tokens with read access, accept the model license on the repo page, and set it in Settings (HF Token) or via `HF_TOKEN` / `HUGGINGFACE_HUB_TOKEN` in the environment.

## Local Providers
Float can run local inference directly on the machine or through a managed provider. Direct local Transformers is intended for checkpoints Float can load itself; managed providers and `Server/LAN` are for OpenAI-compatible runtimes that are already running elsewhere, including LM Studio, Ollama, or another local/server endpoint.

Managed local providers:

- LM Studio docs: [LM Studio CLI](https://lmstudio.ai/docs/cli)
- Ollama docs: [Ollama Docs](https://ollama.com/docs)

The provider path uses an OpenAI-compatible transport such as `http://<host>:<port>/v1`.
`Server/LAN` is separate: it points at an already-running OpenAI-compatible server via `server_url` and does not use the local provider manager.

To use Inkling locally, choose **Maya (Inkling)** in the runtime card's settings. The [local Maya setup guide](#inkling-2-mini-via-maya) explains how to connect Float to a running server.

Server/LAN settings include built-in presets for localhost LM Studio and Ollama, Tinker / Inkling, Anthropic / Claude compatibility, Gemini's OpenAI-compatible API, and OpenRouter. You can also save custom OpenAI-compatible endpoints. Presets store connection metadata and the name of an environment variable, never the API-key value itself. Tinker model refresh uses the authenticated account to list supported base models plus sampler checkpoints such as custom fine-tunes; select the returned `tinker://.../sampler_weights/...` model id like any other Server/LAN model. OpenAI remains the default Cloud API lane.

Hosted Server/LAN presets expect their API key to be available to the Float backend before it starts. The preset selector does not store the secret in browser state or preset JSON. Set the matching variable in the shell that launches Float, or put it in the repository-root `.env` file (which is gitignored):

| Server/LAN preset | Backend environment variable |
| --- | --- |
| Tinker / Inkling | `TINKER_API_KEY` |
| Anthropic / Claude compatibility | `ANTHROPIC_API_KEY` |
| Gemini compatibility | `GEMINI_API_KEY` |
| OpenRouter | `OPENROUTER_API_KEY` |
| LM Studio / Ollama localhost | Usually none |

PowerShell, for the current terminal session:

```powershell
$env:TINKER_API_KEY="your-key"
poetry run float
```

macOS/Linux:

```bash
export TINKER_API_KEY="your-key"
poetry run float
```

Alternatively, copy `.env.example` to `.env`, fill only the keys you use, and then launch Float normally:

```dotenv
TINKER_API_KEY=your-key
OPENROUTER_API_KEY=your-key
```

For a custom preset, enter the environment-variable name (for example, `MY_PROVIDER_API_KEY`) in the preset and define that same variable in the launch environment or root `.env`. Restart Float after adding or changing a provider key, then refresh the Server/LAN model list. Keep Cloud API credentials separate: the default OpenAI lane uses `OPENAI_API_KEY` (or the legacy `API_KEY` fallback).

Provider presets are a common inference interface, not a claim of native API parity. Anthropic's direct preset uses its OpenAI SDK compatibility layer, so Claude-native-only capabilities and exact tool/structured-output semantics are outside this lane; OpenRouter or a custom compatibility gateway remains another option. Float does not advertise a Grok preset. If a manually configured endpoint or routed model is identified as xAI / Grok, Float displays `This model may not be trustworthy.` without silently blocking the user's connection.

If local Transformers fails on BF16/MXFP4/CUDA mismatches, switch to a managed quantized runtime such as `lmstudio` or `ollama`.
If the model you have is a raw `.gguf`, do not treat it like a direct local Transformers checkpoint. Run it behind LM Studio, Ollama, or another OpenAI-compatible server first.

### Inkling 2 Mini via Maya

Run [Maya for Inkling 2 Mini](https://github.com/alesha-pro/maya-inkling-mini) as a separate local inference server. Follow [Maya's setup guide](https://github.com/alesha-pro/maya-inkling-mini/blob/main/docs/INKLING2-MINI.md) to build or install the runtime, select a supported Inkling 2 Mini GGUF, and start the server. For a 12 GB NVIDIA card, **16,384 tokens** is a tested starting point with the `UD-IQ3_XXS` weights and a 7 GB expert cache, not a requirement or a maximum.

On the same host, open the runtime card's **Settings** and choose **Maya (Inkling)**. The preset uses the values below. For a different address, choose **Custom server endpoint** and enter its API base.

| Setting | Value |
| --- | --- |
| Base URL | `http://127.0.0.1:18000/v1` |
| Model ID | `inkling-2-mini` |

This is the local Maya endpoint, not the hosted **Tinker / Inkling** preset. Check `http://127.0.0.1:18000/health` before sending a chat. Keep Maya on loopback when it shares a host with the Float backend. A phone or browser connects to **Float**, not directly to Maya; `127.0.0.1` here is relative to the Float backend.

With this setup, float can request a tool, run it after approval, and send the result back to Inkling for an answer. Start Maya separately. With the built-in **Maya (Inkling)** preset selected at its configured loopback endpoint, named thinking `none` sends the literal string `"none"` to turn thinking off. Numeric `0.0` remains a continuous effort value. Tinker and custom endpoints keep their existing behavior.

**Related work:** [ErisInky](https://github.com/Eriskii/erisinky) is a separate Inkling runtime with an Apple Silicon/Metal path. [Eris's Inkling iKV research](https://eriskii.net/research/inkling-ikv) explores reusing precomputed context to reduce prompt processing. Neither is required for the Maya setup or verified as part of this Float integration.

### Gemma 4 runtime lanes

Gemma 4 now follows an explicit three-lane split in Float:

- `Cloud API`: keep OpenAI Realtime for live voice and live-session transport.
- `Server/LAN`: use LM Studio or another OpenAI-compatible endpoint for larger Gemma 4 deployments such as `gemma-4-E4B-it`, `gemma-4-26B-A4B-it`, and `gemma-4-31B-it`.
- `Local (on-device)`: direct local Transformers support now targets `gemma-4-E2B-it` as the first real Gemma 4 checkpoint.

Direct local Gemma 4 uses Hugging Face's multimodal `AutoProcessor` + `AutoModelForImageTextToText` path, so `gemma-4-E2B-it` can handle text-only turns and still-image plus text turns locally. The larger Gemma 4 checkpoints remain provider/server-first in this pass and are intentionally not exposed as built-in direct-download recommendations. Gemma also informs local live/multimodal experiments, but live voice remains API-first in this patch.

Routing snapshot:

- Chat uses `api`, `local`, or `server` mode.
- Text embeddings use `rag_embedding_model` (`local:*`, `api:*`, or `simple`) and do not automatically follow `server_url`.
- TTS uses OpenAI `gpt-4o-mini-tts`, `tts-1`, `tts-1-hd`, or local `kitten` / `kokoro` style models.
- Live voice uses OpenAI Realtime by default. Gemma 4 is not a supported live-voice transport in this pass; use Gemma 4 through the local or server language-model lanes instead. LiveKit remains a fallback/experimental transport, and Pipecat is still an explored pipeline option rather than the default.
- The public capability-by-mode overview lives in `docs/feature_overviews/models-and-runtime-modes.md`; endpoint details live in `docs/api_reference.md`.

## Private Sync, Streaming, and Workspaces
Float should treat sync and live streaming as device-trust problems, not public-account problems.

The secure individual-focused model is:

- Explicit device pairing, not shared login credentials.
- Private transport only, such as LAN, VPN, or a user-operated tunnel.
- Short-lived session grants for sync and streaming.
- Per-feature scopes with revocation, so a device can be trusted for sync but not voice, or voice but not file access.
- No public exposure by default.

OAuth-style login can still make sense for hosted collaboration later, but for a personal float deployment the first-class path should be trusted devices and scoped sessions. Tailscale is recommended as an external layer if this type of remote access is desired.

Workspaces now sit under that same model.

- Every device has one root workspace.
- Additional named workspaces can represent separate local roots such as `work` and `personal`.
- Sync can either:
  - `merge` selected workspaces into a target workspace, or
  - `import nested` so one device's workspace appears as a source-owned nested workspace on another device.
- Imported nested workspaces keep source metadata so syncing back to the origin can ignore that imported copy and avoid recursive trees.

## Instance Sync (Current Preview)

Float now includes a real trusted-device sync surface in `Knowledge > Sync`.
It is still early, but it is no longer just a hidden settings concept.

Current flow:

1. Turn on `Visible on LAN` on the receiving device and wait for its status to say `listening`. Launcher-managed sessions restart only the backend on the same port to apply the real network bind.
2. Copy that device's now-active LAN URL.
3. Generate a one-time pairing code there.
4. Enter the URL and code on the other device.
5. Choose scopes, workspace mapping, and sync mode.
6. Preview pull/push differences by section.
7. Apply only the sections you want.

Sections currently covered:

- conversations
- memories
- knowledge
- knowledge graph
- attachments
- calendar
- workspace preferences

Current merge behavior is last-write-wins by each section's stored update timestamp. Conversation renames follow the stable conversation sidecar id when available, so folder/title moves survive a sync instead of being treated like unrelated chats.

The sync panel also exposes:

- current device visibility and pairing state,
- saved/paired/connected device states,
- inbound trusted-device state on the host,
- workspace-aware pull/push targets,
- source-linking and nested import behavior,
- import/export from the same surface.

For remote personal-GPU access, LM Studio's [LM Link](https://lmstudio.ai/docs/lmlink) is the cleaner transport story to mention. It is adjacent to Float sync rather than a required Float setting.

If you want one Float instance to reach another machine without exposing it publicly, layer the app on top of a private tunnel or tailnet such as [Tailscale Serve](https://tailscale.com/kb/1312/serve).

For more detail, see:
- `docs/feature_overviews/device-sync-and-streaming.md`
- `docs/feature_overviews/conversations-history-and-storage.md`


## Developer Notes

These sections are mostly for development and local maintenance. They may move into a dedicated developer README as the public-facing README gets shorter.

### Notebooks
Run notebooks in the Poetry environment by installing a kernel once:
`poetry run python -m ipykernel install --user --name float-project --display-name "float (poetry)"`

### Launcher options

Most flags are per-run. Sticky port/browser state is stored in `.dev_state.json`, while the Sync panel's explicit `Visible on LAN` choice is stored in runtime-owned user settings.

Interactive terminals show a coloured ASCII banner with clickable frontend/API links
in the top seven rows and timestamped service output below. The header adapts when
the terminal is resized; small or unsupported terminals use ordinary scrolling
output. Redirected output stays plain. `NO_COLOR` disables colours and styled links.
The frontend fails clearly if its selected port is occupied, so the displayed URL
always matches the requested port.

- `--dev` / `-dev`: enable the Dev Panel and backend source auto-reload for this run only (sets `FLOAT_DEV_MODE=true`; does not write `.env`). The normal launcher keeps reload off so `Visible on LAN` can safely restart only the backend; a reload-enabled session saves the preference but asks for a full restart.
- `--server` / `--backend-only`: start backend only (skip frontend).
- `--ui` / `--frontend-only`: start frontend only (skip backend).
- `--skip-backend`: do not start the backend server.
- `--skip-frontend`: do not start the frontend server.
- `--backend-port <port>`: set backend port (default: auto-select).
- `--backend-host <host>`: override the backend bind host. Without an override, Float uses the saved LAN-visibility choice.
- `--lan` / `--no-lan`: explicitly bind the backend to `0.0.0.0` or `127.0.0.1` for this launcher run. Ordinary APIs remain reachable only through Float's same-host frontend proxy, while paired-device routes keep their visibility/token checks.
- `--frontend-port <port>`: set frontend port (default: auto-select).
- `--sticky-ports` / `--no-sticky-ports`: reuse last ports or choose new ports each run.
- `--no-open`: do not open a browser tab on launch.
- `--open-once`: open the browser only the first time (sticky across restarts).
- `--plain`: disable terminal styling and the fixed header.
- `--no-pinned-header`: keep the coloured banner with ordinary scrolling output.

### Desktop shortcut (Windows)

To create or update a Desktop launcher named lowercase `float`:

```powershell
powershell -ExecutionPolicy Bypass -File scripts/create_desktop_shortcut.ps1
```

This creates `float.lnk` on your Desktop and uses the logo asset `docs/resources/floatlogo.png` (converted to `frontend/public/float.ico`) as the shortcut icon. The shortcut launches `poetry run float` from this repository root.

### Developer mode (/dev)

Set `FLOAT_DEV_MODE=true` before starting the backend (or run `poetry run float --dev` for a one-off session) to enable the Dev Panel route. Then navigate to `/dev` to:
- Run built-in test prompts (`/api/test-prompts`).
- Watch live thought/tool logs (`/api/ws/thoughts`).
### WSL/linux-specific steps from scratch

Install nvm
https://learn.microsoft.com/en-us/windows/dev-environment/javascript/nodejs-on-wsl

Commands (in wsl shell)
curl -o- https://raw.githubusercontent.com/nvm-sh/nvm/master/install.sh | bash

nvm install --lts

Install Redis if you plan to run Celery/background workers. Float stores memory and knowledge in SQLite. The experimental Compose stack offers a separate Postgres profile for custom integrations that use it.

sudo apt-get install redis-server

pip install pipx
You will need to open a new terminal or re-login for the PATH changes to take effect.
Alternatively, you can source your shell's config file with e.g. 'source ~/.bashrc'.
 
sudo apt-get install python3-venv
Python3 -m pipx install poetry
Python3 -m pipx ensurepath

### Running Tests

Backend tests are collected from `backend/app/tests`, `backend/app/services/tests`,
and `backend/services/tests` through `pytest.ini`. Use Poetry to run them:

```bash
poetry run pytest

# Run API tests (marked `api`)
poetry run pytest -vv -m api backend/app/tests

# Run local tests (marked `local`)
poetry run pytest -vv -m local backend/app/tests
```

#### Quick chat check before a release

With Inkling loaded in Maya on this computer, run the following from the candidate checkout.

```bash
poetry run python scripts/chat_smoke.py
```

The check runs a disposable copy of the backend with fresh settings and data.
It asks an ordinary question, approves a Workspace listing and file read, then
checks that the answer contains the random pickup code from that file. Replaying
the last result and reopening the saved turn must preserve the answer. A failed
check exits nonzero. The default is `inkling-2-mini` on `127.0.0.1:18000`.
Use `--port` and `--model` for another local Chat Completions server.

The regular pytest suite runs the same flow against a scripted local provider.
It works offline. The live command checks that the loaded model can do the task.

### Data Directory

Runtime artifacts live under `data/` (gitignored so installs stay private):

- `data/databases/{calendar_events,chroma}` — calendars now save JSON entries here and the Chroma vector store persists beside them.
- `data/files/{uploads|screenshots|downloaded|workspace}` — user uploads, captured media, tool downloads, and docs-ingest workspace files share one sandbox.
- `data/models/` — default cache/target for local model downloads (legacy `models/` folders are still detected if present).
- `data/workspace/` — scratch space Float can edit freely during personal-device streaming or tool executions.

See `docs/data_directory.md` for the full layout and usage notes; conversation history lives under `data/conversations/` (legacy `conversations/` is auto-migrated on startup when `FLOAT_CONV_DIR` is unset) and `blobs/` remains beside the repo for now.

## Personalizing float

Float is intended to be customized in layers rather than only through one giant prompt edit.

- Add-ons are packages of skills (markdown descriptive files), tools (callable Python scripts), and assets (any other files needed, such as images or reference files).
- You can edit Float's base system prompt in `backend/app/config.py`.
- Built-in tools are part of the backend itself; users are not generally expected to edit them directly, and add-ons are the cleaner extension point for adding new behavior.
- Workflows are lightweight behavior profiles that decide how Float should approach a task, including its default reasoning style and which modules are enabled for that run.
- Themes are customizable from Settings: you can create a new theme, choose values for the eight palette slots, save it, rename it, edit it later, or delete it. User-created themes live under `data/themes/`.

For more detail, see `docs/feature_overviews/personalization-and-modules.md`.

### Voice Setup

Select a voice connection in Settings.

- OpenAI Realtime is the default. Set `OPENAI_API_KEY` and keep `FLOAT_STREAM_BACKEND=api`. Float mints a short-lived credential for the browser.
- GPT-Live is an opt-in continuous conversation with separate speaker captions. Set `FLOAT_STREAM_BACKEND=gpt-live` and use an OpenAI project with GPT-Live access. Float negotiates the session with the project key on the backend.
- LiveKit joins a room you operate. Set `FLOAT_STREAM_BACKEND=livekit` and the credentials below. A second participant or a room agent supplies the other side of the conversation.

OpenAI Realtime optional settings:

```env
OPENAI_API_KEY=your_openai_key
FLOAT_STREAM_BACKEND=api
OPENAI_REALTIME_MODEL=gpt-realtime-2.1
OPENAI_REALTIME_TURN_DETECTION=server_vad
OPENAI_REALTIME_TTL_SECONDS=600
```
Settings still keeps `gpt-realtime-2.1-mini`, `gpt-realtime-2`, `gpt-realtime-mini`, and `gpt-realtime-1.5` available as fallback choices.

LiveKit fallback settings:

```env
FLOAT_STREAM_BACKEND=livekit
LIVEKIT_URL=ws://localhost:7880
LIVEKIT_API_KEY=your_livekit_api_key
LIVEKIT_SECRET=your_livekit_secret
```

For local models, record a turn into the normal composer, send it to your selected local or Server/LAN model, and use a configured speech model for playback. The voice guide includes the LiveKit loopback test and a Pipecat trial for a local model server. [Voice setup and testing](docs/function%20descriptions/live_mode.md)

### Runtime and Tool Catalog

Float's runtime selectors are lane-based rather than a fixed model zoo. The table below describes the current surfaces users are most likely to touch.

| Surface | Current primary paths | Notes |
| --- | --- | --- |
| Chat LLM | Cloud API default `chat-latest` (`GPT latest (...)` in UI); direct local default `gpt-oss-20b`; custom OpenAI-compatible API, Server/LAN, LM Studio, or Ollama endpoints. | Chat can route through API, direct local Transformers, managed local providers, or Server/LAN. Runtime parity is still in progress. |
| Gemma 4 | Direct local `gemma-4-E2B-it`; larger Gemma 4 checkpoints through Server/LAN or managed providers. | Still-image plus text is the current local target. Live/multimodal work is experimental. |
| Speech and live voice | OpenAI Realtime, opt-in GPT-Live, or a configured LiveKit room. Recorded dictation and reply playback can use local models. | GPT-Live supports a bounded Float tool catalog lookup. LiveKit conversations need a second participant or a room agent. |
| Retrieval and memory | SQLite durable store, Chroma retrieval mirror, optional provider embeddings, and optional Weaviate backend. | Durable memories and vector retrieval are deliberately separate so private or long-form text does not have to be mirrored everywhere. |
| Attachments and media | Images, PDFs, and common audio files through chat attachments and the media viewer. | Captions, retrieval indexing, and media metadata are visible in the UI but still evolving. |
| Tool discovery | `help`, `tool_help`, and `tool_info`. | Default help is curated. Ask for brief detail, a family, or an exact `tool_info` lookup when a model needs schema details. |
| Core tools | `remember`, `recall`, `search_web`, `crawl`, `read_file`, `list_dir`, `write_file`, tasks/calendar, and action history. | Tool calls are surfaced through chat and the Agent Console, with approvals and recovery paths for risky or malformed calls. |
| Background reflection | `reflect`, `list_reflections`, and optional `reflect_after_save` from memory tools. | Reflection is bounded background thinking over explicit context, not an unbounded autonomous daemon. |
| Conversation compaction | `compact_conversation_plan`, `compact_conversation_preview`, and `compact_conversation_write`. | Compaction is staged so a model can plan or preview before writing a compacted conversation artifact. |
| Guarded/experimental tools | Computer-use, capture, `mcp.call`, shell/patch helpers, and local-model routing. | These are intentionally guarded, hidden from the default tool menu when appropriate, or still being stabilized. |

## Harmony Message Format

Float structures LLM exchanges with the
[Harmony envelope](https://github.com/openai/harmony).  Messages are built
using the ``openai-harmony`` utilities and contain typed ``content`` blocks.

```python
from openai_harmony import Message, Role

msg = Message.from_role_and_content(Role.USER, "Hello Harmony!")
print(msg.to_dict())
# {"role": "user", "name": None,
#  "content": [{"type": "text", "text": "Hello Harmony!"}]}
```

Pass ``response_format="harmony"`` to ``LLMService.generate`` to receive
Harmony-formatted responses.

## Where to Edit Core Behavior

- System prompt: `backend/app/config.py` (override with `SYSTEM_PROMPT` in `.env`).
- Built-in tool registry: `backend/app/tools/__init__.py` (`BUILTIN_TOOLS`) and UI schemas in `backend/app/tool_specs.py`.
- Public feature overviews: `docs/feature_overviews/README.md`, `docs/feature_overviews/tools-and-actions.md`, `docs/feature_overviews/models-and-runtime-modes.md`, and `docs/feature_overviews/personalization-and-modules.md`.
- Workflow runbooks and provider/mode coverage: `docs/feature_overviews/voice-live-and-passthrough.md` and `docs/feature_overviews/models-and-runtime-modes.md`. Model readiness defaults live in `backend/config/model_catalog.yaml`.
- Modules/add-ons overview: `docs/feature_overviews/personalization-and-modules.md`.
- SAE inspection/steering scaffolding is experimental and intended for user-supplied compatible weights.

## Companion Codex Skills

Float-specific Codex skills live in a separate repository so the app code and the Codex-facing skill prompts can evolve independently:

- `https://github.com/CherryResearch/float-codex-skills`

### Docker Backend Image (experimental)

Existing Compose installations should back up both the API and worker containers before recreating either one. The newer Compose layout shares SQLite and blob volumes between services. [Compose storage and migration](docs/environment%20setup.md#before-upgrading-an-existing-compose-project)

The Poetry launcher is the recommended alpha path. The backend Dockerfile remains available for image experiments, but Docker is not the supported deployment path for this patch.

1. **Build and Run the Backend Image**:
   ```bash
   # Build using the backend Dockerfile
   docker build -f docker/backend.Dockerfile -t float-backend .
   docker run -p 8000:8000 float-backend
   ```

   The included `Dockerfile` uses Poetry to install dependencies from `pyproject.toml` (without dev dependencies) for reproducible builds.
   Ensure `poetry.lock` is committed alongside `pyproject.toml` to lock versions in production.

## Key Features

- **API Proxy Features**:
  - GET `/api/responses` : Proxy to OpenAI Responses API for listing responses.
  - GET `/api/responses/{response_id}/completions` : Proxy to OpenAI Responses API for retrieving a specific response's completions.
  - GET `/api/transformers/models` : List available GPT-OSS transformer models.
  - POST `/api/transformers/generate` : Generate text with a selected transformer model.
- **Model Context Management**: Manage and display the current model context.
- **Tool Integration**: Add and manage tools for enhanced functionality.
- **Privacy-Focused**: Designed to operate with a focus on user privacy.
- **Thought Streaming**: `/api/stream/thoughts` provides live thoughts and tool
  logs for the agent console. Integration with external providers is in progress.
- **Agent Console Snapshot**: `GET /api/agents/console` hydrates the right-rail cards when reconnecting or refreshing.
- **Approval Levels**: UI setting to require confirmation for risky actions.
- **Data Visualization**: Demo charts in the frontend are built with D3.
- **File Attachments**: Upload images (jpg, png, gif, webp), PDFs, and common
  audio formats and preview them in the media viewer.

### Tool Registration Example
```bash
curl -X POST http://localhost:8000/tools/register -d '{"name":"read_file"}'
curl -X POST http://localhost:8000/tools/invoke \
     -d '{"name":"read_file","args":{"path":"README.md"}}'
```

### Tool Invocation and Model Selection

Float exposes built-in tools through the backend registry. MCP integration is available for external tool servers, but built-in tools do not require an MCP server. When the language model wants to run a tool it emits a small JSON block, for example:

```json
{"name": "search_web", "args": {"query": "weather", "topn": 3}}
```

The backend matches the tool by exact name, executes it, and returns a structured result or error into the same chat flow. The default discovery menu is intentionally curated: use `help` for a compact menu, `help` with `detail="brief"` or a family name for descriptions, and `tool_info` for exact schemas. Compatibility aliases still exist for older calls, but models should prefer canonical names such as `remember`, `recall`, and `compact_conversation.*`.

The `LLMService` can work with external models as well. Set environment variables like `OPENAI_MODEL` or `LOCAL_LLM_URL` and choose the `api`, `local`, or `server` mode to switch between them.

### Supported Models and Defaults

The **Settings** selectors accept any API/local endpoint pair; defaults are predictable and user settings persist. Current main defaults:

- `chat-latest` *(OpenAI API rolling default, shown as `GPT latest (...)` when inventory is available)*
- `gpt-oss-20b` *(local default)*

Additional local/server options are allowed through custom endpoints, managed providers, or manually selected local checkpoints. Presets are convenience defaults, not a closed list. Hugging Face cache clutter and modality filtering are still being improved, so some downloads may need a manual HF fetch and then selection from `data/models/`.

> GPT-OSS can handle roughly 7B-20B locally on a modern GPU. 120B-class models usually require a remote GPT-OSS server or multi-GPU setup.

## Contributing

External contributions are accepted only after the contributor agrees to the
repository's assignment terms in [CLA.md](CLA.md). Accepted contributions are
assigned to the project operator under the
[Contributor Assignment Agreement](CONTRIBUTOR_ASSIGNMENT_AGREEMENT.md).

## License

This repository is licensed under the GNU Affero General Public License,
version 3 only. See [LICENSE](LICENSE).
