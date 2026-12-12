# Data Directory

Float keeps runtime artifacts in `data/` (gitignored) so local installs stay tidy and private. Everything an agent writes should land somewhere inside this tree unless the user explicitly approves a different mount.

## Goals

1. **Single writable root** - permissions stay predictable on Windows/Linux/macOS because tools touch `data/` rather than arbitrary OS paths.
2. **Workspace sandboxing** - personal-device streaming and remote sessions expose managed folders, not the whole host filesystem.
3. **Readable layout** - humans can inspect uploads, screenshots, downloads, workspace roots, or databases without guessing where files live.

## Layout

```text
data/
  conversations/               # chat transcripts (+ *.meta.json sidecars)
  threads/                     # generated thread summaries (threads_summary.json)
  identity/
    soul.md                    # Float's self notes, editable by the owner
    versions.sqlite3           # previous text, settings, author, and originating chat turn
  databases/
    memory.sqlite3             # memory store backing /memory endpoints
    memory.sqlite3.history.key # device-local Fernet key for original wording and revisions
    reflections.sqlite3        # canonical reflection tasks and runs
    work_runs.sqlite3          # durable local Activity receipts + lifecycle states
    deployment_events.sqlite3 # content-free local software/data event ledger
    calendar_events/           # JSON payloads for upcoming/past events
    chroma/                    # Chroma vector store used by the RAG backend
  files/
    uploads/                   # user-provided files routed through the UI/API
    screenshots/               # captures created during streaming sessions
    downloaded/                # assets fetched by approved tools
    workspace/                 # root workspace plus named workspace roots / nested sync copies
  models/                      # default download/cache target for local models
  modules/
    addons/{addon}/config.json # local add-on manifest/config overrides
    skills/{skill_id}.md       # local skill markdown overrides
  themes/                      # user-created visual themes saved from Settings
  workspace/                   # tool-writable scratch space for general workflows
```

Conversation history lives under `data/conversations/` (legacy `conversations/` is auto-migrated on startup when `FLOAT_CONV_DIR` is unset). `blobs/` remains beside the repository root for now so existing tooling keeps working.

## Local chat diagnostics

`logs/chat.log` holds recent chat diagnostics. float keeps one previous file, `logs/chat.log.1`. Each is capped at 8 MiB, for up to 16 MiB of chat log records. New records over 8 KiB are replaced by a short omission marker. Rotation affects diagnostic records only. Saved conversations and other log files have separate storage.

When the latest tool reply is visible in the foreground chat, the browser can report the answer category, character count, tool count and status badge. Recognized count-only wording such as “2 results” has its own category. These records contain no prompt, answer, reasoning, tool arguments or results. Other existing chat log events can include content, so treat both files as private. Repeated identical reports are suppressed, and private or no-store turns are skipped. Opening a saved chat can produce a first-display observation without replaying its tool calls.

## Usage Notes

- `data/` is already gitignored - never check in user content.
- Use project-relative paths (`Path(__file__).resolve().parents[2] / "data" / ...`) so the same layout works on Windows and Linux.
- Documents/knowledge folder-ingest defaults to `data/files/workspace` so UI workflows stay inside the managed sandbox.
- **Documents** opens to the **Document library**, which lists indexed documents and saved attachments. Under **Filters → Source**, choose **Notes**, **Uploads**, or **Downloads** to narrow the library by recorded origin, note kind, or managed folder. Older items with unknown origins remain under **All sources**.
- Choose **Location → Workspace folder** to search `data/workspace/` by filename or folder on the device running Float. You and Float can put files there. To add one to the library, choose **Add → Upload file** in the library. Float’s self notes live in **Settings → Output & Prompting → Self**.
- Named workspace profiles typically live under `data/files/workspace/<slug>/` unless the user points them somewhere else.
- `list_dir(path='.')` starts at the configured data root. `workspace_only=true` limits it to the writable scratch folder, not the separate document-ingest folders. Use each file entry's `read_path` with `read_file`; the display `path` is relative to the selected listing scope. A synced Knowledge source label such as `Peer/workspace/note.md` does not establish a local file path. Reopen its returned source reference through `recall(query='knowledge_id:<id>')`, or use `recall(query='memory_key:<key>')` for a saved memory.
- To find a file without reading unrelated contents, combine `list_dir`'s `name_contains` filter with `recursive=true`. Follow `next_call` to page through matching files or a large text file. A `read_file` continuation includes both line and character position so long lines do not lose their remaining text. If the model prompt shortens a result further, its `prompt_next_call` or `prompt_next_start_line`/`prompt_next_start_column` takes precedence over the original page cursor.
- The Self file starts empty and holds up to 4,000 characters. Chats on the owner's device use up to 600 characters from its final paragraphs by default. Local-only excerpts keep the conversation on local models. Direct UTF-8 edits to `identity/soul.md` are recorded as owner edits when the file is next opened. Float can use `save_voice_note` to add an observation or revise one of its intact passages by quoting the old wording or supplying its revision. Keep the Markdown and its journal together in a private backup.
- `data/modules/` is optional. When used, it acts as the local untracked override area for add-on package config, local skill markdown, and related module assets, while repo-shipped content lives under the tracked root `modules/` tree.
- `data/themes/` is the local storage area for user-created or edited visual themes saved from Settings.
- Imported nested sync copies can create deeper workspace roots beneath an existing workspace, and synced attachments may also keep custody paths like `workspace/sync/<source>/...` so source ownership stays visible after sync.
- Tools should request:
  - Read access for everything under `data/`.
  - Read/write for `data/databases/` when mutating structured stores.
  - Full read/write/delete for `data/workspace/`.
- RAG "memorize"/"forget" operations work on `data/databases/chroma/`: they add/remove vector rows keyed to the knowledge item while leaving the underlying file/text in `data/files` or the knowledge store untouched.
- `work_runs.sqlite3` is the device-local Activity ledger. It keeps one current receipt snapshot per stable id, append-only lifecycle rows, and one current indexed snapshot per provider-attempt/effect id backed by internal transition rows. Receipt `event_count` counts lifecycle rows; `attempt_count` and `effect_count` count indexed attempt/effect snapshots, and each child snapshot has its own `transition_count`. Effect rows retain only allowlisted classification, certainty, policy, approval/permission, identifier, target-redaction, and digest fields; they do not retain tool arguments or raw results. Provider rows likewise exclude prompts, raw responses, error messages, and checkpoint bodies. These child journals currently cover the scheduled-action runner, and a successful tool return records an acknowledgement rather than independent remote reconciliation. Exact resume context remains in Calendar compatibility state until a protected checkpoint capsule exists. The database has no age-based retention policy, foreign-key enforcement, or versioned migration framework yet. It is not a Knowledge/RAG or sync source. Because the compact receipt summary can still contain useful result text, treat the whole ledger as local user data rather than content-free telemetry.
- The backend seeds missing directories at startup; scripts can assume the tree exists.
- Before adding a new artifact type, update this document and the README so agents know where to write.

## Tracked vs Local Module Assets

- `modules/` at the repo root is the tracked home for shipped module assets.
- `modules/skills/` holds the base skills Float ships with.
- `modules/addons/{addon}/config.json` is for repo-shipped workflow add-on manifests/config that should be discoverable in git.
- `data/modules/addons/{addon}/config.json` is optional and is for local or user-installed add-on manifests/config when a machine wants untracked overrides.
- `data/modules/skills/` is optional and is for local or user-written skill markdown that should override or extend the repo-shipped `modules/skills/` guidance.
- If an add-on id exists in both places, the local `data/` copy should override the tracked repo copy.
- If a skill markdown id exists in both places, the local `data/` copy should override the tracked repo copy.
- Legacy `models/` at the repo root is documentation-only. Keep placeholder README files there, but store actual checkpoints in `data/models/`.

## Recent Migrations

Source wording revisions, retention policy, consolidation suggestions and the current scan checkpoint are separate tables in the configured memory SQLite database. The history key is generated next to that database when the first version is saved. Protect both files when making a private backup. Ordinary memory sync and export operate on the current memory rows. Older JSON stores can still edit memories. The history and consolidation views require SQLite.

Wording history defaults to keeping the original submission and edits until the user deletes them. Explicit retention choices persist. Dated graph decisions store scope identifiers, source keys, revision fingerprints and any next review date in the same database. Float rebuilds the displayed observations from the current evidence. The private wording archive is never a search index.

- `calendar_events/` moved to `data/databases/calendar_events/` and is created automatically.
- Calendar, reflection, and Activity storage now resolve beneath the same `FLOAT_DATA_DIR`; `FLOAT_CALENDAR_DIR`, `FLOAT_REFLECTION_STORE`, and `FLOAT_WORK_RUN_STORE` remain explicit per-store overrides.
- The Chroma vector store now lives under `data/databases/chroma/` and respects `CHROMA_PERSIST_DIR`.
- Local model downloads default to `data/models/`; legacy `models/` folders are still detected for backward compatibility.
- `data/files/{uploads|screenshots|downloaded|workspace}` are created automatically so uploads, captures, and docs ingest share one sandbox.

## Workspace Notes

- The root workspace is the default unnamespaced local workspace.
- Additional workspace profiles are user settings, not separate databases.
- Sync can either merge into a target workspace or import another device's workspace as a nested synced workspace.
- Imported synced workspaces retain source-peer metadata so syncing back to the origin can avoid recursive trees.

Keep this document aligned with:
- `README.md`
- `docs/architecture_map.md`
- `docs/feature_overviews/device-sync-and-streaming.md`

Document any future moves in the repository docs at the same time so setup and storage guidance do not drift.
