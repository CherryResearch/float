# Environment Setup Guide

This document outlines the steps to set up the development environment for the Float project, covering both the backend and frontend components.

---

## Prerequisites

- **Python 3.11+**
- **Poetry** for Python package management.
- **Node.js 20+** with npm for frontend development.
- **Docker** (Optional, for experimental backend images; the Compose stack is not a verified full-app deployment).
- **Redis server** (Required for Celery/background workers; optional for backend/frontend-only local runs).

---

## Backend Setup

The backend is a FastAPI application managed with Poetry.

### 1. Install Dependencies

First, install the required Python packages using Poetry. This will create a virtual environment for the project.

```bash
poetry install
```

Hugging Face Hub is configured with the XET backend through extras in Poetry.
The project pins `huggingface-hub` with `hf-xet` and `hf-transfer` extras, so
no additional system dependencies (like git‑lfs) are required for model
downloads.

`poetry install` includes the Python Redis client used by Celery broker paths.
To install the optional Flower dashboard for worker monitoring, run:
```bash
poetry install --extras "workers"
```

### CUDA-enabled PyTorch (required for local GPU inference)

Poetry pins the compatible `torch==2.10.0` / `torchvision==0.25.0` pair, but
CUDA wheels live on vendor-specific indexes that cannot be selected dynamically
in `pyproject.toml`. After the initial install, replace only the wheel source and
keep those two versions aligned, then add the MXFP4 kernels:

```bash
poetry shell
python -m pip install --force-reinstall --index-url https://download.pytorch.org/whl/cu128 torch==2.10.0 torchvision==0.25.0
python -m pip install --upgrade kernels
```

> Prefer to stay outside the subshell? Prefix the commands with `poetry run`
> (for example, `poetry run python -m pip …`).
> If you have separately installed `uv`, `poetry run uv pip …` is an optional alternative for large wheels.

CPU-only fallback (fixes `torchvision::nms` mismatch errors):
```bash
poetry run python -m pip install --upgrade --force-reinstall --index-url https://download.pytorch.org/whl/cpu torch==2.10.0 torchvision==0.25.0
```

Verify that PyTorch now sees your GPU:

```bash
poetry run python - <<'PY'
import torch
print("torch:", torch.__version__)
print("cuda available:", torch.cuda.is_available())
if torch.cuda.is_available():
    idx = torch.cuda.current_device()
    print("device:", torch.cuda.get_device_name(idx))
PY
```

Swap `cu128` for the wheel index that matches your CUDA runtime. Do not mix a
Torch release with a torchvision release from a different compatibility pair;
`torchaudio` is not required by Float. When the backend restarts, the Settings → Inference Device
panel will show a CUDA badge so you can confirm the runtime is ready.

### 2. Configure Environment Variables

Create a `.env` file in the project root by copying the example file:

```bash
cp .env.example .env
```

The backend always loads the repo-root `.env` (even if you start the API from inside `backend/`), and the Settings UI persists changes back to the same file.

If you want to keep secrets completely out of the repository tree, set `FLOAT_ENV_FILE` to an absolute path (or a repo-relative path) before starting the backend. Example (Windows):

```powershell
$env:FLOAT_ENV_FILE="$env:USERPROFILE\\.config\\float\\.env"
```

> Note: legacy installs may have a `backend/.env` created when running from that working directory. The backend loads it as a non-overriding fallback when `FLOAT_ENV_FILE` is unset so you can migrate by saving settings once, then deleting `backend/.env`.

Open the `.env` file and add your OpenAI API key and any other necessary configurations. The most important variables are:

```env
# Your OpenAI API Key
OPENAI_API_KEY=your_openai_api_key

# The default model to use for API mode
OPENAI_MODEL=chat-latest

# The URL for a local LLM (e.g., Ollama)
LOCAL_LLM_URL=http://localhost:11434
```

Server/LAN provider presets keep credentials in the backend process environment. Set only the keys for providers you use, then restart Float so the process can detect them:

```env
TINKER_API_KEY=your_tinker_api_key
ANTHROPIC_API_KEY=your_anthropic_api_key
GEMINI_API_KEY=your_gemini_api_key
OPENROUTER_API_KEY=your_openrouter_api_key
```

The Settings UI persists `SERVER_URL`, `SERVER_PRESET_ID`, and custom preset metadata in `SERVER_PRESETS_JSON`. Custom presets may name an uppercase environment variable such as `MY_PROVIDER_API_KEY`; secret values are never written into preset JSON or returned by `/api/settings`. `OPENAI_API_KEY` and Cloud API mode remain the default path.

Optional Hugging Face settings (backend defaults XET high-performance mode on):

```env
# Speed up large downloads through the Hugging Face XET backend.
# The backend sets this to 1 by default.
# HF_XET_HIGH_PERFORMANCE=1

# Use an existing HF cache location (backend also auto-detects ~/.cache/huggingface/hub)
# HF_HOME=C:\\Users\\<you>\\.cache\\huggingface

# Authenticate for private or gated repos (alternatively: `huggingface-cli login`)
# HF_TOKEN=hf_xxx
```

### Vector Store Persistence

- `FLOAT_RAG_BACKEND` defaults to `chroma` for the local profile. Set it to
  `weaviate` (with matching services) or `memory` to change the vector backend.
- When `chroma` is active, the store persists to
  `CHROMA_PERSIST_DIR` (or `FLOAT_CHROMA_PATH`) and defaults to
  `data/databases/chroma/`. The backend creates the directory on start if it is
  missing.
- The **Settings → Service status** panel now includes a *Vector store* card that
  reads `/api/rag/status` and surfaces the configured backend, persistence path,
  document count, file footprint, and last update time. Use it to confirm the
  directory is writable when relocating the store to shared or external disks.
- The same payload also carries Celery heartbeat data, so the UI can show worker
  counts alongside the storage diagnostics without extra network probes.

Notes on the recent Hugging Face XET update:
- The Hub now uses XET for large file storage. With `hf-xet` installed, you do
  not need git‑lfs locally.
- We rely on `snapshot_download(repo_id=..., local_dir=...)`. The parameters
  `local_dir_use_symlinks` and `resume_download` were removed to match updated
  hub semantics and avoid deprecation warnings.
- The Settings UI calls backend endpoints for model size and download. If a
  model mapping is a placeholder or a repo is invalid/private, the UI will show
  size `--` and downloads will return clear 400/403/404 errors instead of
  breaking Settings.

### Vision Captioning (Optional)

- Default captioner is Google PaliGemma2 small: `google/paligemma2-3b-pt-224`.
- Set `VISION_CAPTION_MODEL` to override (local path or HF repo id).
- To avoid network downloads, prefetch the model using the backend’s download API:
  - `POST /api/models/jobs {"model":"paligemma2-3b-pt-224"}`
  - `GET /api/models/jobs/{id}` until `status` is `completed`
  - `GET /api/models/verify/paligemma2-3b-pt-224` to confirm
- If the model is gated, set `HUGGINGFACE_HUB_TOKEN` (or `HF_TOKEN`).

The captioner gracefully falls back to a placeholder caption when the model or heavy deps are unavailable, keeping tests and light setups fast.

All available settings can be configured from the **Settings** page in the UI once the application is running.

### 3. Launch the Backend

Activate the virtual environment created by Poetry and launch the application.

```bash
# Activate the environment
poetry shell

# Launch the backend server (typically on http://localhost:8000)
uvicorn app.main:app --reload
```

You can also use the project's launcher script, which handles both backend and frontend:
```bash
# Start both backend and frontend with automatic port selection
poetry run float
```

---

## Frontend Setup

The frontend is a React application built with Vite.

### 1. Install Dependencies

Install from the repository root. The root workspace lockfile is the only npm
dependency source of truth.

```bash
npm install
```
If you encounter errors later about `vite` not being recognized, it means this step was not completed successfully.

### 2. Start the Frontend Development Server

Once the dependencies are installed, you can start the Vite development server.

```bash
npm run dev --workspace frontend
```

The frontend will be available at `http://localhost:5173` (or the next available port) and will proxy API requests to the backend.

---

## Docker Backend Image (Experimental)

The Poetry launcher is the supported alpha setup. A Dockerfile is available for backend-image experiments; the Compose stack is not a verified full-app deployment.

### Build and Run the Backend Image

```bash
# Build the image from the project root
docker build -f docker/backend.Dockerfile -t float-backend .

# Run the container
docker run -p 8000:8000 --env-file .env float-backend
```

The Compose frontend is behind the `ui` profile, and its static nginx image does not provide Float's API proxy. Its `VITE_BACKEND_URL` setting also does not match the frontend's `VITE_API_BASE_URL` build-time configuration. Enabling the profile alone does not establish a working frontend/backend connection. Keep full-stack container work separate from the launcher setup above.

### Compose API and worker storage

For a fresh Compose project, `docker compose up -d backend worker` starts both services and Redis. Both processes use the same project volumes at `/app/data` (including the SQLite stores) and `/app/blobs` (attachment contents). Keep the Compose project name stable across upgrades. If you override `FLOAT_DATA_DIR` or an individual store path, mount its actual container path into both services.

Both processes default to the Redis service for their Celery queue. `CELERY_BROKER_URL` overrides `REDIS_URL`, and the result backend defaults to that broker unless `CELERY_RESULT_BACKEND` is supplied. A custom extension that uses Postgres can start the original database service and reuse its existing `db-data` volume with `docker compose --profile postgres up -d db`. Supply that extension's connection URL in its environment.

### Before upgrading an existing Compose project

The earlier API and worker could each hold a **different copy** of SQLite data and blobs in their container's writable layer. Recreating either container discards that copy. The new named volumes start empty. A Postgres volume backup does not contain Float's SQLite records.

1. Stop incoming writes and run `docker compose stop backend worker` in the original project. Keep both stopped containers. Record their IDs with `docker compose ps -a -q backend` and `docker compose ps -a -q worker`.
2. Make separate private backup directories for each container. Use `docker cp <container-id>:/app/data/. <backup-data-directory>` and `docker cp <container-id>:/app/blobs/. <backup-blobs-directory>` for each copy that exists. Copy whole directories, including SQLite journal and WAL files. Check any configured alternate paths and keep separate copies of container-local `/app/user_settings.json` and `/app/.env` when present. These two root-level files need their own persistent mounts if you rely on changes made inside containers.
3. Compare the two backups before selecting the data to restore. If both have unique records, keep both originals and reconcile them offline. Prepare one reviewed directory with `data/` and `blobs/` children. From the updated Compose file and the original project name, run a one-off copy with this directory mounted read-only. Substitute its absolute path below. Both destination volumes must be empty.

   ```bash
   docker compose run --rm --no-deps --volume "/absolute/reviewed-backup:/restore:ro" --entrypoint sh backend -ec 'test -d /restore/data && test -d /restore/blobs && test -z "$(ls -A /app/data)" && test -z "$(ls -A /app/blobs)" && cp -a /restore/data/. /app/data/ && cp -a /restore/blobs/. /app/blobs/'
   ```

   Verify the restored SQLite files pass `PRAGMA integrity_check` and contain known records. Keep existing Redis, log and Postgres volumes.
4. Only after verifying the restore, recreate the API and worker and check that a known record and attachment can be read. Retain the backups until a worker job and a subsequent container recreation have both been verified.

---

## Vector Stores (RAG)

RAG defaults to a local Chroma vector mirror stored under `data/databases/chroma/`. SQLite remains the canonical durable store for memory and knowledge rows. Weaviate is still available as an optional backend for experiments or deployments that explicitly choose it, but it is not required for normal local RAG.

### Optional Weaviate

- The Python client (`weaviate-client`) is installed by `poetry install`.
- A running Weaviate instance is required only when `FLOAT_RAG_BACKEND=weaviate`.
- Start via Docker Compose (local dev):
  - `docker compose up -d weaviate`
- Configure URL via env:
  - `WEAVIATE_URL` or `FLOAT_WEAVIATE_URL` (default `http://localhost:8080`).
- Optional auto-start for local dev:
  - Set `FLOAT_AUTO_START_WEAVIATE=true` and the backend will attempt to start
    the `weaviate` service via Docker Compose the first time it needs it.

Settings integration:
- The Settings page can check connectivity via `GET /api/weaviate/status`.
- A “Start Weaviate” button can call `POST /api/weaviate/start` to launch the
  container (best-effort) and report readiness.
- If Weaviate is not reachable and auto-start is disabled or fails, knowledge
  endpoints fall back to a non-persistent in-memory stub suitable for tests.

API quick reference:
- `GET /api/weaviate/status?url=<optional>` → `{ url, reachable }`
- `POST /api/weaviate/start` with body `{ "url"?: string, "wait_seconds"?: number }`
  → `{ url, started, reachable }`

## See Also

- [Architecture Map](architecture_map.md): Detailed codebase structure and request flow.
- [README.md](../README.md): High-level overview and project goals.
