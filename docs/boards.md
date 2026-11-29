# Boards and Sessions (contract)

Canonical contract, documentation **Level 3** (vocabulary, contract, reusable
implementation and conformance/E2E gates). Handoff
`tasks/jarvis-board-session-context-runtime/` (Slices 01–08, V1 implemented);
design record: `tasks/jarvis-board-session-context-runtime/docs/06-resolved-architecture.md`.
Where this page and the design record differ, this page describes the code.

A **Board** is the durable workspace and context boundary; a **Session** is
one human/Jarvis conversation episode that may visit several Boards. Voice
talks to the active Board's brain through Core; the runtime around it
(Sessions, Boards, bindings, switch, speech authority, alerts) is
deterministic — there is no global reasoning Brain.

| Section | What it fixes | Code | Proof |
| --- | --- | --- | --- |
| *Glossary*, *Values*, *Lifecycle*, *Invariants*, *Errors* | vocabulary, values, transitions | `jarvis/domain/workspace_board.py`, `jarvis/ports/workspace_board.py` | `tests/unit/test_workspace_board_contract.py` |
| *Board type*, *Board memory*, *Non-activating inspection* | `board_kind` (fixed type, derived mode), memory locator and paths, memory errors, Board vs SessionContext ownership, memory disk store | `jarvis/domain/workspace_board.py`, `jarvis/domain/board_memory.py`, `jarvis/adapters/board_memory_store.py` | `tests/unit/test_board_memory_contract.py`, `tests/unit/test_board_memory_store.py` |
| *Board type* › product edition | which kinds an edition can create/activate (`full`, `presentation`), refusal `board_kind_unavailable`, startup fallback, legacy Boards — [product-edition.md](product-edition.md) | `jarvis/domain/product_edition.py` | `tests/unit/test_product_edition.py` |
| *Workspace inspection API* | side-effect-free reads of Sessions, Boards, bindings, Contexts, Artifacts, memory (`/v1/workspace/*`, `/api/workspace/*`) | `jarvis/core/workspace_service.py`, `jarvis/protocol/workspace_routes.py`, `jarvis/runtime/workspace_relay.py` | `tests/unit/test_workspace_inspection_api.py` |
| *Persistence* | SQLite v3, default-Board migration, v9 type migration, mode derived from the type | `jarvis/adapters/sqlite_workspace_board.py`, `jarvis/adapters/sqlite_state.py` (`_MIGRATIONS[9]`), `jarvis/core/board_service.py` | `test_board_store_sqlite.py`, `test_board_kind_migration_v9.py`, `test_board_service.py`, `test_board_protocol.py` |
| *Sessions* | Core start = resume the open Session, bindings, Voice conversation | `jarvis/core/session_manager.py` | `test_session_manager.py`, `test_session_protocol.py`, `test_voice_session_binding.py` |
| *Board agent pool* | one CLI per binding in the Control Center | `jarvis/runtime/board_brains.py` | `test_board_brains*.py` |
| *Switch and speech authority* | atomic switch, one speaker, Voice rebind, `board` block | `board_service.py`, `jarvis/core/speech_authority.py`, `brain_service.py`, `jarvis/runtime/board_routes.py`, `jarvis/runtime/board_brief.py` | `test_board_switch*.py`, `test_board_speech_authority.py`, `test_voice_board_rebind.py`, `test_board_brief.py` |
| *MCP tools* | `jarvis-workspace` parity with the screen and the workspace API (Boards, Sessions, history, memory, links) | `jarvis/runtime/workspace_mcp.py`, `jarvis/runtime/workspace_boards.py` | `test_workspace_mcp.py`, `test_mcp_catalog.py` |
| *Control Center Boards control* | bottom-left Board card (type, title, Voice presence line) and its panel: everyday quick browser (type, last opening, archived filter, « Inspecter ») | `jarvis/runtime/control_center_boards.js` | `test_boards_hud_js.py`, `test_boards_hud_browser.py`, `test_boards_card_browser.py`, `test_boards_status.py` |
| *Control Center Sessions & Boards manager* | dock `WSP`: Sessions, Boards, relations, memory editor, artifacts | `jarvis/runtime/control_center_workspace.js` | `test_workspace_manager_js.py`, `test_workspace_manager_browser.py` |
| *Alerts and absence* | Board-attributed, persisted alerts | `jarvis/runtime/background_events.py`, `jarvis/core/board_attribution.py` | `test_board_alerts*.py` |
| *End-to-end proof* | the whole runtime, real processes | — | `tests/integration/test_board_session_e2e.py` |

## Glossary

Words that look alike and must never be confused, then the runtime terms.

| Term | What it is | Where |
| --- | --- | --- |
| **Board** | The durable workspace and context boundary, like a ChatGPT Project: title, fixed type (`board_kind`: Assistant, Présentation or Réunion, chosen at creation), bounded context summary, task/artifact/project references, scene reference, plus a free-form **Board memory** folder. Its type designates the live interaction mode; no mode is stored on it. Survives Sessions. User-facing word: "Board". | `Board` in `jarvis/domain/workspace_board.py`; table `work_boards` |
| **Barehands board** | The pinned third-party AGPL stage (`stage.html`, port 8794) Jarvis presents on. Unrelated to Boards. Owns the unprefixed word `board` in code (`jarvis/ports/board.py`, config key `board`, `--no-board`). | `docs/ARCHITECTURE.md` › *Barehands (upstream board)* |
| **Session** (Jarvis Session) | One human/Jarvis conversation episode. Opens at the first Core start of a database or when a new Session is explicitly asked for; every later Core, Control Center or Brain restart **resumes** it (session-context-recording, D02); may visit several Boards; once closed, immutable history. Cross-module field `jarvis_session_id`, ids `jsess_…`. | `JarvisSession` |
| **Core conversation** | The Core `Conversation` (`conversation_id`) that carries the turns of one Session on one Board. One per binding. | `jarvis/domain/v2.py` |
| **CLI session** | The local agent's own resumable id (Claude `session_id`, Codex thread id). Stored as the binding's `agent_session_id`. Not a Session. | `jarvis/runtime/claude_local.py`, `codex_local.py` |

A **binding** (`BoardConversationBinding`) ties them together: for one
`(jarvis_session_id, board_id)` pair, the Core conversation, the agent CLI
kind and its CLI session, plus the agent process lifecycle.

| Runtime term | Meaning | Where |
| --- | --- | --- |
| **Active Board** | `active_board_id` of the open Session; `default` before the first Session | *Active Board (V1 pointer)* |
| **Board brain** | the agent CLI process of one binding, pooled in the Control Center; lifecycle `foreground` / `background_running` / `suspended` | `jarvis/runtime/board_brains.py` |
| **Speech authority** | the one conversation allowed to speak: the foreground binding of the open Session | `jarvis/core/speech_authority.py` |
| **Switch** | the Core transaction moving the active Board and the authority (`POST /v1/boards/switch`) | *Switch transaction* |
| **New Session** | closes the open Session and opens one on the same Board with a fresh conversation (`POST /v1/sessions/new`) | *New Session* |
| **`board` block** | the bounded Board context (title, summary, refs) Core joins to every turn; the only hydration of a Board brain | *`board` block of every turn* |
| **Board-attributed alert** | a background-event ledger entry carrying `board_id` / `board_title`; global, never speech | *Alerts and absence* |
| **Board memory** | free-form agent files of one Board under `<data_root>/boards/<board_id>/memory/`; not a SessionContext | *Board memory* |
| **Default Board** | `board_id="default"` (title « Board principal »), created by the migration | *Persistence* |

Other "session" words that are **not** a Jarvis Session: the Voice realtime
session, the Live frontend session (`live_frontend_session.py`), the
conversation-event `session_id`, the Presentation session.

## Values

### Board

| Field | Rule |
| --- | --- |
| `board_id` | `"default"` (migration Board) or `board_<hex>` |
| `title` | 1–120 chars, single printable line, no surrounding spaces (`invalid_title`) |
| `status` | `active` \| `archived` |
| `board_kind` | `BoardKind`: `assistant` (default) \| `presentation` \| `meeting`, strict, **fixed at creation** (*Board type*); a payload without the key decodes as `assistant`; `empty` exists only as a deprecated create input |
| `created_at`, `updated_at`, `last_opened_at` | timezone-aware; `updated_at ≥ created_at`; `last_opened_at` optional |
| `context_summary` | ≤ **1 500** chars, printable text plus `
` and `	` only (`invalid_board` otherwise). Refused above (`context_summary_too_long`), never truncated: the editor (UI, MCP, the Board's own brain) condenses. The limit keeps the per-turn `board` block (title + summary + refs) near 2 KB. |
| `task_refs`, `artifact_refs`, `project_refs` | a list or tuple (a string is refused, never split into characters) of opaque ids/paths, ≤ 64 each, ≤ 256 chars each, unique |
| `scene_ref` | optional `{kind:"global", scene_id, revision_at_leave}`; V1 scene is shared |
| `runtime_metadata` | flat map, ≤ 16 token keys, JSON scalar values (strings ≤ 256); frozen |

### Session

`jarvis_session_id`, `started_at`, `status` (`open` \| `closed`),
`active_board_id`, `visited_board_ids` (first-visit order, no duplicate,
contains `active_board_id`), `ended_at` and `end_reason` (`new_session` \|
`core_restart`) — set exactly when closed. `core_restart` is historical:
still decoded, never produced any more (Core start resumes the open Session,
*Core start = resume* below).

### Binding

`jarvis_session_id`, `board_id`, `conversation_id`, `agent_cli` (short token,
e.g. `claude`, `codex`), `agent_session_id` (nullable until the Control Center
reports it), `lifecycle`, `created_at`, `last_active_at`, `status`
(`open` \| `closed`).

Wire form: every value has `to_payload()` / `from_payload()` over plain JSON
dicts (SQLite JSON columns, HTTP bodies). `from_payload` is strict: unknown
keys, missing required keys, wrong types, naive timestamps and unknown enum
values are refused with the value's `invalid_*` code.

## Lifecycle

```text
Board:     active ──archive──▶ archived        (refused for the active Board)
Session:   open ──close(new_session)──▶ closed   (terminal)
           [historical rows may carry core_restart]
Binding lifecycle (agent process):
           suspended ──promote──▶ foreground ──demote──▶ background_running | suspended
           background_running ──last sub-agent ended (+60 s)──▶ suspended
Binding status: open ──session closed──▶ closed  (never foreground again)
```

- `foreground`: live CLI, receives turns, sole speech authority.
- `background_running`: live CLI kept for its sub-agents; no turns, no speech.
  The domain does not forbid it for any `agent_cli`: keeping Codex out of it
  (a per-turn process has no live CLI to keep) is a `BoardBrainPool` rule
  (*Board agent pool*).
- `suspended`: CLI stopped; `agent_session_id` resumes it.

**A Session ends only on an explicit new Session** (D02 of
`tasks/jarvis-session-context-recording-runtime/`). `close_session` and
`close_session_with_bindings` refuse any reason but `new_session`
(`invalid_session`). A Core, brain or Control Center restart **resumes** the
open Session (*Core start = resume* below). A Session holds Contexts (one
active): [session-context.md](session-context.md).

## Invariants

1. **Closed Sessions are immutable.** Every Session transition goes through
   `ensure_open`; closing, visiting, binding or promoting in a closed Session
   raises `session_closed`. `close_session` refuses an end before the start
   (`invalid_session`) rather than clamping it. A Session closes **with** its
   bindings (`close_session_with_bindings`): all become `closed`, the
   foreground one takes the lifecycle the caller chooses, a
   `background_running` one keeps finishing its work. Closing an already
   closed binding is a no-op.
2. **One foreground binding per Session** (`check_bindings`,
   `promote_binding(session, bindings, target)`): the Session must be open and
   own `target`; promoting demotes the previous foreground of **that**
   Session only, to the lifecycle the caller chooses. The rule is per Session,
   not global; since one Session is open at a time and a Session closes with
   its bindings, only the open Session has a foreground, so one Board has
   speech authority.
3. **One binding per `(Session, Board)`.** A/B/A in one Session returns the
   first binding (`find_binding`): same Core conversation, same CLI or its
   `--resume`. `new_binding` on an already-bound pair raises
   `binding_conflict`.
4. **Visiting** (`visit_board`) makes a Board active, appends it to
   `visited_board_ids` on first visit only; visiting the active Board is a
   no-op. Archived Boards cannot be visited, opened, edited or bound
   (`board_archived`).
5. **The active Board is never archived** (`board_is_active`).
6. **No transition cancels work.** Demotion and closure only change the
   lifecycle; the Control Center keeps a CLI with running sub-agents.
7. **The type never changes.** `update_board` has no `board_kind` argument;
   the service refuses a `PATCH` carrying it (`board_kind_immutable`).
8. Every transition takes `now` explicitly; values are frozen dataclasses.

## System invariants (V1)

What the running system guarantees, each proven end to end by
`tests/integration/test_board_session_e2e.py` (real Core + Control Center):

1. **One speech authority.** At any instant exactly one Core conversation may
   speak: the foreground binding of the open Session. Every other speech,
   notice, selection or wake is withheld and becomes an alert. Checked on the
   whole run by `tests/integration/board_session_timeline.py`
   (`check_single_authority`, over Core's bus and over `trace.jsonl`).
2. **No transition cancels work.** A switch or a new Session demotes the left
   brain; a CLI with running sub-agents stays `background_running` and
   finishes; only a Control Center / Jarvis restart ends CLI sub-agents
   (*Accepted V1 limits*).
3. **A switch is all or nothing.** Activation, mode and the SQLite commit
   succeed together or the previous Board, binding, CLI and mode stay
   (`board_activation_failed`, `board_switch_rolled_back`).
4. **A/B/A reuses; a restart resumes; a new Session is clean.** Within a
   Session a Board keeps its binding (same Core conversation, same or resumed
   CLI) — across Core restarts too (D02 of
   `jarvis-session-context-recording-runtime`). Only an explicit new Session
   gets a new conversation, a fresh CLI and a fresh active Context on the same
   Board; Boards, their summaries/refs, jobs and background work are
   untouched; the fresh CLI is hydrated only from the Board (`board` block)
   and its own Context (`session_context` block), never from an old
   conversation.
5. **Contexts never merge.** A turn carries only its own Board's block and
   the active Board's work (plus untagged work); other Boards' results reach
   the user as alerts, never as brain context.
6. **Mode from the Board type.** Entering a Board applies the mode its type
   designates (never the previous Board's mode); Core start applies the active
   Board's. A Réunion Board behaves as assistant (`meeting_planned`), never refused.
7. **Same semantics on screen and in MCP.** Both call the same Control Center
   routes and get the same codes.
8. **Absence is survivable.** Core start resumes the open Session (same id,
   active Board, conversation and active Context); the Control Center keeps or
   re-aligns its foreground on that binding and resumes its CLI thread
   (`agent_session_id`); alerts, their Board and their read state survive both
   restarts.

## Board type

A Board has **one fixed type** (D01-D03 of `jarvis-board-ui-wheel-dossier-refactor`):
`Board.board_kind` (`BoardKind`, `jarvis/domain/workspace_board.py`), internal
values `assistant` (default), `presentation`, `meeting`; user words Assistant /
Présentation / Réunion. It is the only truth of the Board's behaviour: there is no
separate, user-selected interaction mode any more.

- **Chosen at creation, never changed.** `create_board(board_kind=…)`, Core
  `POST /v1/boards` (`board_kind` optional, `assistant` when omitted; `empty` is
  accepted there only as a deprecated alias of `assistant`, never stored:
  `parse_board_kind_input`, trace `core.board.created` with `deprecated_kind`).
  `update_board` has no `board_kind`; a `PATCH /v1/boards/{id}` carrying it,
  even with the same value, is refused **409 `board_kind_immutable`** before any
  other check, nothing written, trace `core.board.kind_change_refused`
  (warning). For another type, create another Board. The MCP tool
  `board_create` takes it, `board_update` does not; the Boards control chooses it
  only in the create row.
- **The mode is derived.** `board_kind_mode(kind)` is the one mapping
  (`assistant` → `assistant`, `presentation` → `presentation`, `meeting` →
  `meeting`, shown as such); the behaviour that runs is
  `behaving_interaction_mode` of it, so a Réunion Board behaves as assistant.
  `BoardService` requests it from `InteractionModeService` at Core start
  (`source="board_restore"`) and on every switch (`source="board_switch"`).
  The Control Center shows the same mapping as the « stored » mode
  (`_board_stored_mode`).
- **Réunion** is a valid, openable Board; no meeting behaviour is invented: the
  mode trace says `status: "meeting_planned"`, and a switch to it is never
  rolled back for its mode.
- Stored in the Board payload JSON (`work_boards.data`), no column. Boards
  written before v9 were normalized once by the v9 migration (*Persistence*).
- **Product edition** ([product-edition.md](product-edition.md)). The kinds above
  are those of the `full` edition (development default). The `presentation`
  edition (`JARVIS_PRODUCT_EDITION=presentation`) makes only `presentation`
  available: it is the create default and the `default` Board's kind; creating
  or switching to another kind is refused **409 `board_kind_unavailable`**,
  nothing written; startup never resumes on such a Board (fallback: last
  available Board, else a new Presentation Board); legacy Assistant/Réunion
  Boards are kept intact, readable and editable, never activated.

## Board memory

**Contract (Slice 01 of `jarvis-board-memory-workspace-inspector`), disk
store (Slice 02), turn hydration (Slice 03, *Board memory hydration*
below), read API (Slice 04, *Workspace inspection API* below), semantic
mutations (Slice 05, *Board memory mutations* below), the `jarvis-workspace`
MCP tools (Slice 06, *MCP tools* below) and the deep manager UI (Slice 07,
*Control Center Sessions & Boards manager* below) and the quick browser in the
Board card (Slice 08, *Control Center Boards control* below).**
Contract `jarvis/domain/board_memory.py` (pure); store
`jarvis/adapters/board_memory_store.py` (`FileBoardMemoryStore`, port
`jarvis/ports/board_memory.py`, folder rules: [local-data.md](local-data.md)).

A Board owns a free-form **memory workspace**: a folder its agents organize
themselves, with no imposed schema and no mandatory file. One convention:
`summary.md` at its root, when present, is the memory digest read by the
`board` block hydration (`MEMORY_SUMMARY_NAME`, case ignored: `Summary.md` is
the same file).

| Concept | Owns | Lives in | Lifetime |
| --- | --- | --- | --- |
| `Board` (structured) | identity, title, fixed `board_kind`, status, timestamps, refs, scene ref: management metadata, validated and bounded | `work_boards.data` JSON | durable, across Sessions |
| Board memory | free-form agent files (notes, decisions, plans) | `<data_root>/boards/<board_id>/memory/` | durable, across Sessions; kept when the Board is archived (writes then refused `board_archived`) |
| `SessionContext` | the active agent's current cognitive workspace in **one** Session | `<data_root>/sessions/<jsess>/contexts/<jctx>/` ([session-context.md](session-context.md)) | one Session; no `board_id` |
| Artifact | media and derived payloads + provenance | artifact registry ([artifacts.md](artifacts.md)) | own lifecycle; linked to Boards by a link table (v8), never copied into the memory |

Board memory and SessionContext stay separate: a Board switch does not
switch, create or copy a Context, and a Context switch does not switch Boards.
`Board.artifact_refs` stay opaque legacy references, decodable and editable.
They are **not** where a Board's Artifacts, nor its Presentations, are listed:
the link table is the only owner of that (a Presentation is shown through its
frozen snapshots and renders, [presentation-artifacts.md](presentation-artifacts.md)).

**Locator.** `board_memory_root(board_id)` gives `boards/<board_id>/memory`,
**relative** to the data root and derived from the `board_id` alone, which
must be `default` or `board_` + lowercase letters, digits, `_`, `-`
(`invalid_board` otherwise; stricter than `Board`, because the id becomes a
folder name). The adapter joins it under the data root with
`safe_folders.ensure_folder_tree` (links, junctions, Windows limits). A client
never passes an absolute path nor a root.

**`BoardMemoryPath`**: the only path a client passes. Relative POSIX inside
`memory/`, never the root itself, at most 240 characters. Refused:

| Input | Code |
| --- | --- |
| absolute (`/x`), backslash-rooted or UNC (`\x`, `\\host`), drive (`C:`, `a:b`), any `..` segment (with `/` or `\`) | `memory_path_escape` |
| empty, empty or `.` segment (`a//b`, `./a`, `a/`), backslash separator, NUL or control character, one of `<>:"\|?*`, segment starting or ending with a space or ending with `.`, Windows reserved name with or without extensions, stem cut at the **first** dot (`CON`, `nul.txt`, `aux.tar.gz`, `COM1`, `LPT9.log`, superscript `COM¹`/`LPT³`…), 8.3 short name (`~` + digits at the end of the stem, before at most one extension: `PROGRA~1`, `SUMMAR~1.MD`, `a~12.txt`; `notes~draft.md`, `~tmp`, `a~1.tar.gz` stay valid), store write temporary (`.~bm` + anything + `.tmp`, case ignored), above 240 characters, not a string | `memory_path_invalid` |

`locator(board_id)` gives `boards/<board_id>/memory/<path>`. Case is not
folded here (`Summary.md` and `summary.md` are distinct values); case and
links or junctions on disk are the adapter's job.

**Store (Slice 02).** `FileBoardMemoryStore` knows no Board: existence and
archive rules are the service's. Every operation re-finds the root with
`safe_folders.ensure_folder_tree` for a **write** (created lazily by the first
`write`, `mkdir`, `move` or `delete`), and with `safe_folders.check_existing_tree`
for a **read** (`exists`, `tree`, `stat`, `read`, `search`), which **never
creates anything** (S4 rework): a missing root is an empty memory for `tree`
and `search` at the root, `memory_not_found` for a path. A root deleted
between the inspection API's `exists` check and the walk is therefore not
recreated (`test_a_memory_root_deleted_between_exists_and_walk_is_not_recreated`).
Chosen over running reads under the per-Board mutation lock: the lock only
orders this service's own writers, while the root can also be removed by the
Brain's file tools or by hand. It then
inspects every path component with `lstat`: a link, junction or reparse point
is never followed (`memory_path_escape`), a file where a folder is expected is
`memory_conflict`; an opened file is compared (`fstat`) to what `lstat` saw.
Returned paths are relative to `memory/`, never absolute.

**Races (S2 rework).** Every act (`write`, `mkdir`, `move`, `delete`) records
the identity (`st_dev`, `st_ino` from `lstat`) of each folder of the chain
`boards`, `boards/<id>`, `memory`, then every folder down to the parent, and
re-checks it **before** acting and **after** acting, together with the entry
acted on (the write temporary, the move source, each recursive-delete victim
and its parent, re-checked before **each** removal). A folder replaced
meanwhile (link, junction, another folder) or a substituted entry gives
`board_memory_unsafe` and an ERROR diagnostic `board.memory.chain_changed`
(`path`, `reason`, `landed`):

- seen before acting: nothing is published, moved or removed; the write
  temporary is removed only if `lstat` still shows the very file created;
- seen after acting (`landed`): the act may have landed outside `memory/` and
  is **not** undone (touching a path that no longer leads where it was seen
  would follow the link); the message says so.

What is guaranteed: no supported operation follows a link it has observed,
and identity is re-checked before and after acting. Residual risk: a
concurrent hostile local process with write access to the data root can still
win the race in the instant between the last check and the system call; it is
then seen right after and reported, not prevented. Write temporaries are
fresh (`open(..., "xb")`; a name already taken is never touched, another is
drawn, at most 8 tries) and their names are refused to clients.

**Case.** Names are case-insensitive on every system, as on NTFS (simple
per-character uppercase, not `casefold`: `ß` and `SS` stay distinct). Each
component is looked up in its folder, exact name first: `Summary.md` reads,
replaces or deletes the stored `summary.md`; `create`, `mkdir` over a file and
a `move` target that differ only by case from another entry are refused
(`memory_exists` / `memory_conflict`); `mkdir` reuses a folder stored under
another case. Returned paths (`stat`, `read`, `write`, `mkdir`, `move`,
`tree`) carry the names **as stored on disk**, so the ledger and the inspector
record the real name, not the client's spelling. A disk or root
failure is `BoardMemoryUnavailable` (`board_memory_unsafe` /
`board_memory_failed`, 500).

| Operation | Rule |
| --- | --- |
| `tree(path?, depth 1..8, max_entries 1..1000)` | depth-first, names sorted (case ignored), name + kind (`file`, `directory`, `link`) + size + mtime; links listed, never descended; `truncated` at the bound; write temporaries and unaddressable names counted in `skipped` |
| `stat(path)` | one entry |
| `read(path, offset, max_bytes 4..256 KiB)` | UTF-8 text only (`memory_not_text` on NUL or invalid UTF-8, or an offset inside a character); a page never splits a character (`next_offset`, `eof`); `sha256` is the hash of the **whole file** (not of the page), for `expected_sha256`, given only for a file of at most 1 MiB (`MAX_READ_HASH_BYTES`), `null` above (no full re-read on every page) |
| `search(query, path?, limit 1..200)` | literal, case-insensitive, per line; text files of at most 256 KiB only (others in `files_skipped`); at most 500 files and 16 MiB read; `truncated` at any bound |
| `write(path, content, mode, expected_sha256?)` | at most 256 KiB per call; `create` (`memory_exists` if occupied, never overwrites even in a race), `replace` (create or overwrite), `append` (creates; final size at most 4 MiB; refused on a binary); `expected_sha256` mismatch or missing file is `memory_conflict`; parents created; temporary + `fsync` + replace |
| `mkdir(path)` | parents created; an existing folder is not an error |
| `move(source, target)` | file or folder; never over an existing entry (`memory_exists`), never into itself (`memory_conflict`); case-only rename of the same entry allowed (`a.md` -> `A.md`) |
| `delete(path, recursive=False)` | a non-empty folder needs `recursive` (`memory_conflict`); recursive removes links themselves, never their target, at most 10 000 entries (counted first) |

**Errors** (`BoardMemoryError(ValueError)`, `code` + `status`; Board-level
refusals stay `BoardErrorCode`: `board_not_found`, `board_archived`,
`invalid_board`):

| Code | HTTP | When |
| --- | --- | --- |
| `memory_path_invalid`, `memory_path_escape` | 400 | the table above |
| `memory_not_found` | 404 | no such file or folder |
| `memory_exists` | 409 | create on an occupied path |
| `memory_conflict` | 409 | `expected_sha256` mismatch, file where a folder is expected or the reverse |
| `memory_too_large` | 413 | read or write above `MAX_MEMORY_IO_BYTES` (256 KiB per call) |
| `memory_not_text` | 415 | binary or non-UTF-8 file (listed with its size, never read) |

**Ledger.** Memory mutations and Board-artifact links append
`session_activity` events of family `board` (no DDL: `kind` has no CHECK):
`board.memory.written`, `board.memory.moved`, `board.memory.deleted`,
`board.artifact.linked`, `board.artifact.unlinked`; `data` carries the
`board_id` and relative paths, never file content ([artifacts.md](artifacts.md)
› *Activity ledger*); written by the workspace service (*Board memory
mutations* below), never by the store.

## Dossier

The **Dossier** is the human documentary view of one Board: its Board memory
and its linked registry Artifacts as one list, plus `Ranger` (durable first,
then the representation leaves the scene), « Afficher sur le Board » and the
agent -> UI channel that opens an entry on screen. It is a projection over the
two owners above, with no table of its own; every write goes through *Board
memory mutations* and the Board-artifact links, so the archive rule
(`board_archived`) and the ledger rows are unchanged. Contract, routes
(`/v1/workspace/boards/{board_id}/dossier*`), MCP tools (`dossier_*`) and codes:
[dossier.md](dossier.md) (handoff jarvis-board-ui-wheel-dossier-refactor, Slice 05).

## Non-activating inspection

Reading any Board, Session or memory (current, other or archived) is
**side-effect free** on the foreground: it never calls the switch, never
changes the open Session's `active_board_id` nor `visited_board_ids`, never
creates, promotes or demotes a binding, never touches speech authority, the
interaction mode or `last_opened_at`. Only `POST /v1/boards/switch` (and a new
Session) activates a Board. This holds for every inspection surface: UI, MCP
and delegated sub-agents. Writing another Board's memory is allowed only
through the explicit `board_id`-targeted workspace operations, and is still
non-activating.

### Board memory hydration

**Slice 03 of `jarvis-board-memory-workspace-inspector` (R3).** The `board`
block of every turn (*`board` block of every turn* below) carries the memory
of the turn's Board, read **at every turn** from the store (never copied into
the Session or a Context), so a switch shows on the next turn and A -> B -> A
gives back A's memory.

| Piece | Rule |
| --- | --- |
| `board_kind` | always in the block, counted in its 2 048-character budget; rendered `Type : <kind>.` unless `assistant` |
| `memory.locator` | `boards/<board_id>/memory`, relative to the data root (the API form) |
| `memory.path` | the same folder, absolute: what the brain opens with its file tools |
| `memory.entries` | `FileBoardMemoryStore.tree(depth=2, max_entries=40)`: name (relative to `memory/`), kind (`file`, `directory`, `link`), size of a file; never content. At most `MAX_BRAIN_BOARD_MANIFEST_ENTRIES = 40`, depth `MAX_BRAIN_BOARD_MANIFEST_DEPTH = 2`, serialized list <= `MAX_BRAIN_BOARD_MANIFEST_CHARS = 2 048`; `truncated: true` when more exist |
| `memory.summary` | head of `summary.md` read **by name** (case ignored, even when the 40-entry manifest stops before it), at most `MAX_BRAIN_BOARD_SUMMARY_BYTES = 2 048` UTF-8 bytes, cut on a whole character; `summary_clipped: true` when the file goes on |
| `memory.error` | stable code when the memory cannot be read (`board_memory_unsafe`, `board_memory_failed`, a `memory_*` code): no entries, no summary |
| `memory.summary_error` | only `summary.md` is unreadable (binary, invalid UTF-8): the manifest stays |
| `memory.research` | `presentation` only (V1.2 Slice 03): `{documents[], recency[], unread?}`, at most 8 `.md` files of `documents/research/` (topic of the turn first, then most recent; the rest counted in `unread`), front-matter read up to 16 KiB, with their freshness decision for the turn's text (`research_freshness.decide`; recency applies to on-topic documents only); absent otherwise. Rendered « Recherches du Board … » ([subagent-roles.md](subagent-roles.md) § 11) |

Budget: the Board part keeps its own 2 048 characters (memory **not**
counted there); the memory adds at most 40 entries / 2 048 serialized
characters of manifest plus 2 048 bytes of summary plus the two locators.
Built by Core (`SessionManager.board_context` -> `_board_memory_block` ->
`jarvis/core/board_hydration.py` `read_board_memory`, in a thread; Core
composition passes `FileBoardMemoryStore(data_root)`). Reading creates
`boards/<id>/memory` if missing (store rule). A store refusal or disk failure
degrades the block, never the turn; it is journaled
`core.board.memory_unreadable` (warning, `board_id`, `code`) when it appears
and `core.board.memory_readable` when it goes away, not at every turn. A Board
id the memory refuses (`invalid_board`) sends the block without `memory`. Any
other exception is a code defect: the turn leaves without its `board` block
(`core.brain.board_context_failed`).

**Rendering** (`render_board_memory`, `jarvis/runtime/board_brief.py`), under
the Board line:

- `Mémoire du Board (boards/<id>/memory) : <absolute path> — ta mémoire
  durable pour ce Board (…)`, then `Contenu (profondeur 2) : …` (`dir/`,
  `name (size)`, `link@`), ` — liste coupée…` when cut, then the summary
  between `<<< summary.md du Board` and `>>> fin de summary.md du Board`,
  framed as information, not instructions; its structural lines are
  neutralized like the Context summary (`neutralize_lines`);
- empty memory: one line ending `vide pour l'instant.`;
- `error`: one line `INDISPONIBLE (<code>) : n'y écris rien pour ce tour…`;
- **strict decoding**: a `locator` that is not `boards/<board_id>/memory` of
  **this** block's Board, a non-absolute `path` or a non-object `memory`
  render only `BRIEF_MEMORY_INVALID`; an entry out of contract (depth > 2,
  `..`, backslash, unknown kind) is skipped and the list is marked cut. The
  Control Center re-bounds everything (40 entries, 2 048 bytes of summary,
  2 400 bytes of listing) and trusts no remote bound.

**Folder grant.** The conversation Claude CLI gets `--add-dir
<data_root>/boards` beside `sessions/` (`ControlCenter(boards_dir=…)` from
`jarvis/app.py`, `ClaudeLocalAgent.boards_dir`, created with
`safe_folders.ensure_folder_tree` before each launch; refused or impossible:
`agent.add_dir_refused` / `agent_boards_dir_unavailable` once, and the CLI
starts without it). Constant for the Control Center's life in `full`: a Board
switch relaunches nothing. In a confined edition (`presentation`, V1.2 Slice
03, I-002 correction 1) the grant is scoped to the pool entry: only
`<data_root>/boards/<board_id>/memory` and `<data_root>/sessions/<jarvis_session_id>`,
and the unbound foreground is relaunched (`--resume`) once adopted
([product-capabilities.md](product-capabilities.md) › *Reading scope*). Same caveat as `sessions/`: with `bypassPermissions` it is
a grant, not a security boundary. Codex gets no `writable_roots` entry for it
(its default `danger-full-access` writes anywhere; `workspace-write` cannot
write Board memory — accepted limit: Codex never receives the native MCP
servers, so not `jarvis-workspace` either).

**Brain rule** (`BRAIN_SYSTEM_PROMPT`, section `MÉMOIRE DE BOARD`, +338 bytes):
durable knowledge of the active Board goes into its memory folder, free-form,
`summary.md` being the digest; never write another Board's memory except
through a workspace tool that names its `board_id` explicitly. Those tools are
`jarvis-workspace`'s (`BRAIN_WORKSPACE_PROMPT`, *MCP tools* below).

**Independence.** Hydration reads the Board of the turn's conversation only;
a Board switch creates, switches and copies no Context, and creating or
reactivating a Context changes neither `active_board_id` nor the foreground
binding (`tests/unit/test_board_memory_hydration.py`).

### Presentation project digest

**V1.2 Slice 02 of `jarvis-presentation-edition-v1-2`.** A convention layered
on the free-form Board memory, for the `presentation` edition only: generic
Board memory keeps no imposed schema, and the `full` prompt is unchanged byte
for byte. No table, no new field: the digest is the existing `summary.md`,
hydrated at every turn as above.

| Section (in this order) | Holds |
| --- | --- |
| `# <title>` | the project's name |
| `## Finalité` | why this presentation exists and for whom, one sentence |
| `## Objectifs` | concrete goals: deliverable, length, expected result |
| `## État actuel` | where the project stands, one or two sentences |
| `## Décisions` | decisions in force, dated (`AAAA-MM-JJ : …`) |
| `## Questions ouvertes` | open questions, each with the default chosen meanwhile |
| `## Prochaines étapes` | the next actions |
| `## Documents clés` | links: `documents/…`, `missions/…`, `presentation/production_brief.md`, the Board's presentations |

An empty section keeps its heading followed by `(rien)`. Template and rules:
`claude_local.PRESENTATION_SUMMARY_SECTIONS`, `PRESENTATION_SUMMARY_TEMPLATE`,
`BRAIN_PRESENTATION_MEMORY_SECTION` (section `MÉMOIRE DU PROJET : summary.md`
of the Presentation brain prompt, after `VOTRE RÔLE : LE PROJET DE
PRÉSENTATION`; [product-capabilities.md](product-capabilities.md) › *Derived
prompts*).

- **Size**: the brain keeps it under `PRESENTATION_SUMMARY_TARGET_BYTES`
  (1 800 bytes), below the 2 048-byte hydration cap, which is **not** raised:
  a rich project (3 goals, 4 decisions, 2 questions, 2 steps, 5 documents)
  measures 1 405 bytes (`test_a_rich_structured_digest_fits_the_hydration_cap_without_being_cut`).
  Detail (research, sources, plan, storyboard) lives in `documents/…` or the
  mission files and is linked; only decisions in force are kept; a digest
  received `coupé` is condensed at the next update.
- **When**: from the first turn, after a meaningful change (purpose or goal
  set or changed, decision, step reached, next step fixed, key document
  created, question pending), not at every sentence. A `QUESTION :` relayed
  from a sub-agent (the Interviewer) enters *Questions ouvertes* and leaves it
  once answered, so it survives a new Session. The brain writes it itself, in
  the turn, without a sub-agent (it alone has the conversation) and silently
  (never announced aloud). This is the only exception to the confined rule
  that delegates every write and to the « write nothing » of case B: in
  `presentation` both rules cite it inline
  (`subagent_roles.PRESENTATION_SUMMARY_EXCEPTION`, `keeps_project_digest`);
  `full` is unchanged byte for byte.
- **How**: `board_memory_read summary.md` -> `sha256`, then
  `board_memory_write mode replace` with that `expected_sha256` and the whole
  updated file; `memory_not_found` -> `mode create`; `memory_conflict` ->
  read again, merge into the new version, write with the new hash. Never
  overwrite without a read.
- **Resume**: on a Board's first turn after a restart, a new Session or a
  switch, the brain starts from the hydrated digest, says where the project
  stands and proposes the next step; it never asks the user « where were
  we? ». Key documents and the Dossier are opened only when the request needs
  them. The previous conversation is not the project store.
- **Degradation**: no `summary.md` -> empty memory, no failure; the first
  meaningful change creates it. Unreadable `summary.md` (binary, invalid
  UTF-8) -> `summary_error`, rendered `summary.md illisible (<code>)`: the
  brain does not trust it and tells the user once; only with their consent
  it rewrites the whole file with `replace` **without** `expected_sha256`
  (an unreadable file has no hash; the store accepts it). Memory `INDISPONIBLE` or `board_archived` -> no write, no
  retry (an archived Board refuses every mutation, *Board memory mutations*
  below; the active Board is never archived).
- **`context_summary` stays management metadata**: one line (the purpose),
  edited by `board_update`; never a copy of `summary.md`, which is the only
  detailed project truth.
- **Isolation**: hydration reads the turn's Board only; A -> B -> A returns
  each Board its own digest
  (`test_a_b_a_gives_each_presentation_board_its_own_digest`).

Tests: `tests/unit/test_presentation_project_continuity.py`.

### Research documents

**V1.2 Slice 04 of `jarvis-presentation-edition-v1-2`.** A substantial
research leaves one durable document in the Board memory:
`documents/research/<slug>.md`. Board memory is its only owner (revisable,
conditional writes, ledger, archive rule); the Dossier is its human projection;
no second registry, no registry Artifact kind « document »
([artifacts.md](artifacts.md): closed kinds), no copy to AppData exports or
`Documents/Jarvis`.

- **Format**: the front-matter read by Core at every turn (freshness, Slice 03),
  then `# <title>` and four sections, in this order: `## Résumé`, `## Constats`
  (each finding with its source), `## Incertitudes et contradictions`,
  `## Réutilisation` (what it allows to say, when to check again). Sources live
  once, in the front-matter (reference, `date`, `checked`, or `tried` +
  `status: failed`). Template `subagent_roles.RESEARCH_DOCUMENT_TEMPLATE`,
  sections `research_freshness.RESEARCH_BODY_SECTIONS` (`missing_body_sections`).
  Full example: [subagent-roles.md](subagent-roles.md) § 12.
- **Name**: `research_freshness.research_path(topic)` — lowercase ASCII, words
  joined by `-`, no date, at most 60 characters cut on a word
  (« Remotion vs Motion Canvas » -> `remotion-vs-motion-canvas.md`). One topic,
  one file: an existing document is updated, never duplicated.
- **Who and when**: the research agent that concludes (the Research Lead, or a
  single research agent for a multi-source question) writes it once the
  findings converge; agents launched by a Research Lead report to it and write
  nothing. A single factual lookup (a price, a date) leaves no document, unless
  it refreshes the existing document of its topic. The brain never writes it:
  it only links it under `## Documents clés` of `summary.md` when it becomes a
  key source.
- **How**: `board_memory_write mode create`; refresh: `board_memory_read` ->
  `sha256`, then `replace` with `expected_sha256`; `memory_conflict`: read,
  merge, one more attempt. The store publishes through a temporary file and an
  atomic replace: a failed write (conflict, archived Board, too large, disk
  refusal `board_memory_failed`) leaves the previous version intact.
- **Failure is said**: the agent's report then starts with « Document non
  enregistré : <code> » and still carries the whole result; the brain relays it
  as not saved and does not write it itself.
- **Reuse**: the brain's turn block lists the Board's research documents with
  their freshness decision (Slice 03). In `presentation`, the production brief
  and the author playbooks get `presentation_playbooks.RESEARCH_SOURCES_NOTE`
  (read `documents/research/` first, do not re-run a research a document
  covers, cite each document by path; missing or stale points go to
  « Questions »), and the brain's consigne for them cites the documents' paths.
- **Dossier**: the document is an ordinary memory entry (`note`); the Dossier
  reads its front-matter for the page and shows its `#` title (else its topic), its last
  check and its sources under « Recherches »
  ([dossier.md](dossier.md) › *Entry*).

`full` is unchanged byte for byte (role blocks, brain prompt, playbooks: the
note is added after the playbook in `presentation` only). Tests:
`tests/unit/test_research_documents.py`, `tests/unit/test_dossier_core_js.py`.


## Workspace inspection API

**Slice 04 of `jarvis-board-memory-workspace-inspector`.** One read model for
the human manager (UI, Slices 07-08) and the models (`jarvis-workspace` MCP,
Slice 06): `WorkspaceService` (`jarvis/core/workspace_service.py`) composes
the canonical stores (`BoardRepository`, `ContextRepository`,
`ArtifactService`, `BoardArtifactLinkStore`, `BoardMemoryStore`) and never
duplicates them. Core routes `jarvis/protocol/workspace_routes.py`; the
Control Center relays `/api/workspace/<rest>` to `/v1/workspace/<rest>`
unchanged (`jarvis/runtime/workspace_relay.py`, same mechanics as
`capture_relay.py`; `/api/workspace` is in `READ_GUARDED_ROUTES`). The routes
below are the `GET` reads; the `POST` / `DELETE` mutations are in *Board
memory mutations* below.

| Route (`/v1/workspace` + …) | Answer | Bounds |
| --- | --- | --- |
| `/sessions[?cursor&limit]` | open **and closed** Sessions, newest first, each with `open` | `limit` 1..100 (20) |
| `/sessions/{session_id}` | `session`, `boards` (visited, active, bound: Board brief + `active`, `visited`, `binding` with `conversation_id`, `agent_cli`, `agent_session_id`, `lifecycle`, `status`; `missing: true` for an absent Board), `contexts` (`items` with `workspace_ref`, `total`, `truncated`, `active_context_id`), `problems`; open Session only: `speech_authority` (read, never set) | newest 100 Contexts |
| `/sessions/{session_id}/activity[?cursor&limit&kind]` | ledger of **any** Session (open or closed), `seq` ascending, ids and codes only | `limit` 1..100 (50) |
| `/boards/{board_id}` | Board (archived included) payload, `active`, `sessions` (its bindings across every Session, with `session_status`, `active_in_session`), `artifacts.linked` (v8 links), `legacy_artifact_refs` (`Board.artifact_refs`, labelled `legacy: true`), `memory` summary | newest 100 bindings |
| `/relations?session_id=` or `?board_id=` (exactly one) | Session: Boards + bindings + Contexts + `problems`; Board: Sessions + bindings + linked-artifact count | as above |
| `/artifacts?board_id=` or `session_id=` or `context_id=` (exactly one) `[&kind&since&until&cursor&limit]` | artifact summaries (same shape as `GET /v1/artifacts`); `board_id` follows the v8 links | `limit` 1..100 (20) |
| `/artifacts/{artifact_id}/relations` | `artifact` summary, `origins`, `dependents` (`ArtifactService.relations`), `boards` (links with `origin`) | 256 per direction, 100 Boards |
| `/boards/{board_id}/presentation-sources` | the Board's presentation Artifacts **grouped by source**: `sources[]` = `source_ref`, live `source` (`exists` true / false / null = unreadable, `title`, `engine`, `revision`), `snapshots[]` (state, `variant_id`, `source_*_revision`, `engine`, `stale`, `linked_here`, `board_ids`, `renders[]`) ; `unreadable[]`, `truncated` (computed at read from `board_artifact_links`, nothing stored; [presentation-artifacts.md](presentation-artifacts.md#board-discoverability-slice-08)) | 200 linked rows, 256 relations, 100 links |
| `/presentation-sources/{presentation_id}` | one source: `source`, its `snapshots` with `renders` and `board_ids`, `board_ids` (every Board that shows it: reverse navigation); a vanished source answers `exists: false` with the lineage intact | scan 200 x 25 pages |
| `/boards/{board_id}/memory/tree[?path&depth&max_entries]` | `exists`, `locator`, entries (path, kind, size, mtime, depth), `truncated`, `skipped` | `depth` 1..8 (2), `max_entries` 1..500 (200) |
| `/boards/{board_id}/memory/stat?path=` | one entry | |
| `/boards/{board_id}/memory/read?path=[&offset&max_bytes]` | UTF-8 page, `next_offset`, `eof`, `size`, `sha256` (whole file, ≤ 1 MiB) | `max_bytes` 4..262 144 (65 536) |
| `/boards/{board_id}/memory/image?path=` | the bytes of a raster image (`.png .jpg .jpeg .gif .webp .bmp`; never SVG), `Content-Type` from the suffix, `nosniff`; 415 `memory_not_image` otherwise. For the Dossier grid (2026-10-29), relayed in bytes by the Control Center (`forward_bytes` allows only this and Artifact payloads) | whole file ≤ 8 MiB (413 `memory_too_large`) |
| `/boards/{board_id}/memory/search?q=[&path&limit]` | literal, case-insensitive matches (`path`, `line`, `preview`), `files_scanned`, `files_skipped`, `truncated` (see below) | `q` 1..200 printable characters, `limit` 1..100 (50) |

**Dropping on a Board** (code since Slice 08, handoff jarvis-unified-chat-and-board-drop):
a file, an image or a URL dropped on the scene of the **displayed** Board
becomes an Artifact (`upload` or `link`, provenance `board_drop`) linked to
that Board and listed by `/artifacts?board_id=` above; a drop on a Board that
is not active is refused (`board_drop_target_inactive`), a drop that races a
Board switch ends on the dropped-on Board only (rule: [chat.md](chat.md) ›
*Board drop*), a URL is never
fetched, and a drop is never a chat turn nor a scene object. The page says
where each item went (« Ajouté au Board « … » ») and opens this inspector's
Artefacts view on that Board. Contract and routes (`POST /api/boards/drop`,
`POST /api/boards/drop-link`): [chat.md](chat.md) › *Board drop*; kinds:
[artifacts.md](artifacts.md).

**Memory summary** (`board_inspect`): `locator`, `exists`, `entries`,
`files`, `directories`, `bytes`, `skipped`, `truncated` (one bounded walk,
depth 8, 1 000 entries), `summary` (`present`, `path`, `size`,
`modified_at` of `summary.md`, case ignored). A store refusal is said in the
answer (`error`, `message`) and never hides the Board.

**Guarantees.**

- **Side-effect free** (*Non-activating inspection* above): no route calls
  the switch, writes a Session, a binding, a Board, the ledger or speech
  authority; the memory root of a Board is **never created** by a read
  (`BoardMemoryStore.exists` first: a Board without memory answers
  `exists: false`, empty tree and search, `memory_not_found` for a path).
  Proven over real SQLite and data root: row counts of every table of
  `jarvis.sqlite3`, Sessions, bindings, Boards, speech authority, interaction
  mode and the `boards/` listing are identical before and after every route,
  Core and relay (`test_every_read_route_is_side_effect_free`).
- **Any Session, any Board**: closed Sessions, archived Boards and their
  memory are readable; `GET /v1/activity` keeps serving the open Session only.
- **Bounded**: every list is paged (`limit` ≤ 100) with an **opaque**
  `next_cursor` (`null` on the last page). A cursor is bound to its list
  **kind** (`sessions`, `artifacts`, `activity`) **and scope** (a short hash of
  `board_id:` / `session_id:` / `context_id:` + id for artifacts,
  `session_id:` + id for activity): a cursor replayed on another kind of list,
  on another Board/Session/Context, or holding an integer outside signed 64
  bits is refused `invalid_request` (400), never a 500.
- **`truncated` is not "no match"**: `memory/search` stops at `limit`
  matches, 500 files or 16 MiB read; `memory/tree` at `max_entries`. When a
  bound stops the walk, `truncated: true` is returned, **possibly with zero
  matches** (the files holding the text were not reached). Clients (UI,
  `jarvis-workspace` MCP) must show it as "search incomplete — narrow `path`",
  never as "nothing found"; `files_scanned` / `files_skipped` say how far it
  went.
- **Off the event loop**: memory store calls (disk walks, searches of
  several seconds) run in a thread; the relay waits 30 s for memory routes
  and `board_inspect` (10 s for the others).
- **Integrity said, not crashed**: an open Session whose `active_board_id`
  (or a visited Board) names a missing Board answers 200 with `problems`
  (`{code: board_not_found | binding_not_found, board_id, field, message}`)
  and a `missing` Board entry; also traced `core.workspace.integrity_problem`.

**Errors**: `{"error": {"code", "message"}}`, message without absolute path.
`session_not_found`, `board_not_found`, `artifact_not_found`,
`context_not_found`, `memory_not_found` 404; `invalid_request` (bound,
cursor, scope, unknown parameter), `invalid_board`, `invalid_artifact`,
`memory_path_invalid`, `memory_path_escape` 400; `memory_conflict` 409;
`memory_too_large` 413; `memory_not_text` 415; `core_unavailable` 503;
`board_memory_unsafe`, `board_memory_failed`, `board_store_*`,
`context_store_*`, `workspace_failed` 500. Every refusal is traced
`core.workspace.read_failed` (warning, error for 5xx); the expected path
`core.workspace.read` (operation, ids, count, duration) for **every** read
route, `session_list`, `activity` and `memory_stat` included.

## Board memory mutations

**Slice 05 of `jarvis-board-memory-workspace-inspector`.** Semantic write
operations on a Board's memory and its explicit artifact links, the parity
surface for the UI (Slice 07), the `jarvis-workspace` MCP (Slice 06) and
delegated sub-agents. Same service (`WorkspaceService`, methods
`memory_write`, `memory_mkdir`, `memory_move`, `memory_delete`,
`artifact_link`, `artifact_unlink`), same Core routes module and same relay
as the reads. The Board is always **named by the URL**: there is no "active
Board" default, and acting on another Board never activates it.

| Route (`/v1/workspace/boards/{board_id}` + …) | Body | Answer |
| --- | --- | --- |
| `POST /memory/write` | `{path, content, mode?, expected_sha256?, origin?}`; `mode` `create` (default, never overwrites) \| `replace` \| `append` | 201 when the file is new, 200 otherwise: `path` (as stored), `mode`, `created`, `bytes` (written), `size`, `sha256` (whole file after the write), `entry`, `activity_seq`, `jarvis_session_id` |
| `POST /memory/mkdir` | `{path, origin?}` | 201 created (parents too) / 200 already there (no ledger row) |
| `POST /memory/move` | `{from, to, origin?}` | `from`, `to`, `entry`; file or folder, never over an entry; a move that changes no on-disk name (`R.md` -> `r.md` when the disk holds `r.md`) writes no ledger row (`activity_seq: null`) |
| `POST /memory/delete` | `{path, recursive?, origin?}`; `recursive` defaults to `false` | `removed` (entries); a non-empty folder needs `recursive: true` (**destructive**, at most 10 000 entries) |
| `POST /artifacts/{artifact_id}` | `{origin?}` | explicit link (`origin='explicit'`): 201 created / 200 already linked (an `active_board` link keeps its origin; no row) |
| `DELETE /artifacts/{artifact_id}[?origin=]` | none | `removed: true` / `false` when there was no link (no row) |

Control Center: the same paths under `/api/workspace/boards/{board_id}/…`,
same methods, relayed unchanged (30 s for memory mutations).

**Requests.** Strict JSON object: unknown field, duplicate key, wrong type,
missing required field, query parameter on a `POST`, or a body on the
`DELETE` -> `invalid_request`. Body at most `MAX_MUTATION_BODY_BYTES` (2 MiB:
256 KiB of text escaped as `\uXXXX` and its margin), read whole by Core and
by the relay. `content` is UTF-8 text only: at most 256 KiB once encoded
(`memory_too_large` 413), no NUL character and no lone surrogate
(`memory_not_text` 415). `expected_sha256` is 64 lowercase hex characters,
the `sha256` of a read or a previous write; with it, a missing or changed
file is `memory_conflict`. `origin` is `user` (default, the UI) or `brain`
(the agent, MCP), the vocabulary of the capture routes; `"origin": null` is
`user`, as on the capture routes.

**Rules.**

- **Archived Board**: every mutation (memory and links) is refused
  `board_archived` (409), nothing touched; reads, search and inspection stay
  allowed.
- **Per-Board serialization**: one `asyncio.Lock` per Board, held from the
  archive check to the ledger row. The `expected_sha256` check and the
  replace of one writer are never interleaved with another mutation of the
  same Board through this service: two concurrent `replace` with the same
  `expected_sha256` -> exactly one succeeds, the other is `memory_conflict`
  (`test_two_concurrent_replaces_on_the_same_sha_one_wins`). Not covered: a
  writer outside the service (the Brain's own file tools under its
  `--add-dir boards` grant, another process) between check and replace; the
  store's chain re-checks still refuse links and substitutions.
- **Off the event loop**: every store call runs in a thread.
- **Never activating** (*Non-activating inspection* above): no mutation
  calls the switch, writes a Session, a binding or a Board, touches speech
  authority or the interaction mode. Proven over the real stack: after eight
  mutations on an inactive Board through the relay, Sessions, bindings,
  Boards, speech authority and mode are identical and only
  `session_activity` grew (`test_mutations_on_an_inactive_board_never_activate_it`).
- **Historical analysis** is the read API on any Board by id (archived
  included): `board_inspect`, `memory_tree`, `memory_read`, `memory_search`.
  No summarization runs in Core.

**Ledger rows.** Each mutation that changes something appends **one**
`session_activity` row, `jarvis_session_id` = the open Session when there is
one (`null` otherwise; `board.*` events do not require a Session), never a
Context; `data` never holds file content:

| Kind | `data` |
| --- | --- |
| `board.memory.written` (write) | `board_id`, `path`, `mode`, `entry_kind: file`, `created`, `bytes`, `size`, `sha256`, `conditional`, `origin` |
| `board.memory.written` (mkdir) | `board_id`, `path`, `mode: mkdir`, `entry_kind: directory`, `created: true`, `origin` |
| `board.memory.moved` | `board_id`, `from`, `to`, `entry_kind`, `origin` |
| `board.memory.deleted` | `board_id`, `path`, `recursive`, `removed`, `origin` |
| `board.artifact.linked` | `board_id`, `link_origin: explicit`, `origin`; `artifact_ids` = the artifact |
| `board.artifact.unlinked` | `board_id`, `origin`; `artifact_ids` = the artifact |

No row for a no-op: `mkdir` of an existing folder, a `move` onto its own
path, a link already there, an unlink of an absent link.

**Order and crash window.** Links: the link row and its ledger row are one
SQLite transaction, no window. Memory: the file operation first (atomic on
its own: temporary + `fsync` + replace), **then** the ledger row. If the
ledger append fails after the file operation succeeded, the answer is
`workspace_ledger_failed` (500) with `applied: true` and `result` (what was
done) in the error envelope, and an ERROR diagnostic
`core.workspace.ledger_failed`: the file change **happened** and is not
undone; retrying a `create` would then answer `memory_exists`. A Core crash
between the two steps leaves the file changed with no row: the ledger is
then incomplete, never wrong (every row describes a change that happened).
A relay timeout (504 `core_timeout`) leaves the outcome unknown: read the
tree or the activity back. Residual race: a Board archived by
`BoardService.archive` between the service's archive check and the file
operation (the two do not share a lock) is written once more.

**Errors.** Those of the reads, plus `board_archived` 409,
`memory_exists` 409, `memory_conflict` 409 (sha mismatch, folder/file
mismatch, non-empty folder without `recursive`, move into itself),
`memory_too_large` 413, `memory_not_text` 415, `workspace_ledger_failed`
500. Every refusal is traced `core.workspace.mutation_failed` (warning, error
for 5xx), every success `core.workspace.mutated` (operation, ids, bytes,
`seq`, `origin`, duration; never content); the relay journals each mutation
`workspace.request.relayed` (action, status, code).

**Guard.** `/api/workspace` is in the Control Center's `READ_GUARDED_ROUTES`:
**every** method, mutations included, needs a loopback Host, a loopback
Origin when one is sent, and never `Sec-Fetch-Site: cross-site` (403
`forbidden_origin`), stricter than the generic write guard (Origin only)
that `/api/boards` writes get. Proven for every mutation route with each of
the three foreign headers (`test_every_mutation_is_refused_from_a_foreign_origin`).

## Errors

`BoardError(ValueError)` with a stable `code` (`BoardErrorCode`) and `status`:

| Code | HTTP |
| --- | --- |
| `board_not_found`, `session_not_found`, `binding_not_found` | 404 |
| `board_archived`, `board_is_active`, `session_closed`, `binding_conflict` | 409 |
| `invalid_title`, `context_summary_too_long`, `invalid_board`, `invalid_session`, `invalid_binding` | 400 |
| `brain_not_foreground` — a turn aimed at a binding without speech authority (pool routing, 04a) | 409 |
| `board_kind_immutable` — a `PATCH` carrying `board_kind` (*Board type*) | 409 |
| `board_kind_unavailable` — create or switch to a kind the product edition does not make available ([product-edition.md](product-edition.md)) | 409 |
| `board_activation_failed` — the host (Control Center) could not activate the target agent; switch aborted, nothing written (04b) | 502 |
| `board_switch_rolled_back` — a step after activation failed (mode refused, write); previous activation restored, nothing committed, previous Board still active (04b). Server-side failure, hence 500 | 500 |

`*_not_found` are raised by services from a repository miss; the domain raises
`binding_not_found` only when `promote_binding` is given a binding outside the
set.

## Ownership

| Concern | Owner | Where |
| --- | --- | --- |
| Board store, Sessions, bindings | Core | `jarvis/core/board_service.py`, `jarvis/core/session_manager.py`; `jarvis.sqlite3` migration v3 (Slice 02–03) |
| Switch transaction, speech authority | Core | `board_service.py` coordinator; gate in `brain_service.py` (Slice 04b) |
| Board Brain processes (one agent per binding) | Control Center | `jarvis/runtime/board_brains.py` `BoardBrainPool` (Slice 04a), reached by Core through `POST /api/agent/bindings/activate` (`BoardBrainHost`, implemented by `ControlCenterBoardHost`, Slice 04b) |
| UI / MCP entry points | Control Center | `/api/boards*`, `/api/sessions*` relaying Core `/v1/boards*`, `/v1/sessions*` (`jarvis/runtime/board_routes.py`, Slice 04b); `jarvis-workspace` MCP calls the same routes (board-session Slice 05, moved off `jarvis-console` by board-memory Slice 06) and `/api/workspace/*` |
| Effective interaction mode | Core `InteractionModeService` | nothing persisted: derived from the active Board's fixed type (`board_kind`, *Board type*) by `BoardService` at Core start and on every switch |

There is no global reasoning Brain: Voice talks to the active Board's brain
through Core; the runtime around it is deterministic.

## Persistence

**Slice 02.** Store: tables of `jarvis.sqlite3` created by migration **v3**
(`sqlite_state._MIGRATIONS[3]`); adapter `jarvis/adapters/sqlite_workspace_board.py`
(`SQLiteBoardRepository`, same file, connection and lock as `SQLiteStateRepository`
through `run_serialized`); service `jarvis/core/board_service.py`
(`BoardService`, wired as `JarvisCoreApplication.boards`). Suites:
`tests/unit/test_board_store_sqlite.py`, `test_board_service.py`,
`test_board_protocol.py`.

| Table | Key | Extracted columns | Guards in the file |
| --- | --- | --- | --- |
| `work_boards` | `board_id` | `status`, `created_at`, `updated_at` | `status` CHECK |
| `jarvis_sessions` | `jarvis_session_id` | `status`, `started_at`, `active_board_id` | unique partial index: at most one `open` row; upsert updates only `WHERE status='open'` |
| `board_conversation_bindings` | `(jarvis_session_id, board_id)` | `conversation_id`, `lifecycle`, `status`, `created_at` | FKs to both tables; unique partial index: one `foreground` per Session |

Each row's `data` is the value's `to_payload()`; every read decodes it with
the strict `from_payload` and cross-checks the key columns. A damaged row
raises `BoardStoreError` (route: 500 `board_store_unreadable`, message naming
table and key); it is never skipped nor repaired. Any other SQLite failure
(`database is locked`, I/O) is raised as its subclass `BoardStoreUnavailable`
(route: 500 `board_store_failed`, SQLite's words and the operation kept).

- **Closed Session guard.** Saving any value over a `closed` row raises
  `session_closed`; the row is untouched. A second `open` Session is refused
  (`invalid_session`); a second foreground binding, or a binding to a missing
  Session/Board, is `binding_conflict`.
- **Closed binding guard.** A `closed` binding row never goes back to
  `status=open` nor to `lifecycle=foreground` (`session_closed`, row
  untouched); its lifecycle may still move between `background_running` and
  `suspended`, which `list_live_bindings` relies on.
- **`commit_switch`** writes Boards, Sessions and bindings in **one**
  `BEGIN IMMEDIATE` transaction; any failure (including the closed-Session
  guard) rolls back everything. It orders closing Sessions before the opening
  one and demoted bindings before the promoted one, so the partial unique
  indexes hold statement by statement.
- **Migration.** v2 → v3 is one transaction (DDL + version bump), preceded by
  the one-time backup `jarvis.sqlite3.v2.bak` ([state-model.md](state-model.md));
  a crash mid-step leaves v2 intact and the next start retries. The migration
  carries no product data.
- **Default Board** (06 section H). `BoardService.ensure_default()` inserts
  `board_id="default"` (type `assistant`) only when
  `work_boards` is empty, in one transaction (`insert_board_if_empty`):
  idempotent across restarts and concurrent starts. The **first Session** of
  the store (no Session row yet) adopts the most recent Core conversation into
  its binding (*Sessions* below).

### Active Board (V1 pointer)

No separate pointer table: the active Board is `active_board_id` of the
**open Session** (`jarvis_sessions`, persisted), and `default` when no Session
is open (only before Core start: every Core start resumes or opens a
Session). Slice 04b moves it by writing the Session (`commit_switch`) — a
second pointer would be a second truth.

- **Schema v9: fixed Board type** (Slice 01a of
  `jarvis-board-ui-wheel-dossier-refactor`). One **data-only** step
  (`sqlite_state._MIGRATIONS[9]`, no DDL: `tests/schema/jarvis_state.v9.sql`
  has the v8 DDL), in one transaction after the automatic
  `jarvis.sqlite3.v8.bak` copy. Each `work_boards.data` payload gets its fixed
  `board_kind` and loses `interaction_mode` / `interaction_mode_origin`:

  | Legacy payload (v8) | v9 `board_kind` |
  | --- | --- |
  | `board_kind` `presentation` or `meeting` (whatever the stored mode, even a user-chosen `assistant`) | kept |
  | `board_kind` `empty` or absent, mode `presentation` / `meeting` with origin `user` or `migrated` | that mode |
  | anything else (`unset` origin, `assistant` mode, no mode) | `assistant` |

  The legacy global setting is not read: an `unset` Board already behaved as
  assistant. Only rows still carrying legacy data are touched (a re-run changes
  nothing). A row the v8 code already refused is **left exactly as is** and keeps
  being reported by the strict decoder (`board_store_unreadable`), never
  repaired: a payload that is not a JSON object (malformed, `[…]`, `"…"`, `42`,
  `null`), a kind that is not one of the v8 strings, or a present
  `interaction_mode` / `interaction_mode_origin` outside its v8 values (`7`,
  `"Presentation"`, `null`).
  The version bump is deliberate although no DDL changes: a v8 binary would
  crash decoding `assistant`, it refuses the file instead (`state DB schema 9 is
  newer than supported 8`). Proof: `tests/unit/test_board_kind_migration_v9.py`
  (whole matrix, idempotence, backup, strict re-read, refusal by a v8 binary).
  **Diagnostics** (Slice 08): Core journals one `core.state.migrated` line per
  applied step (`{from: 8, to: 9, rows: <rows changed>}`, from
  `SQLiteStateRepository.migrations_applied`); a database already at v9 logs
  nothing. The `.v8.bak` copy is written in `journal_mode=DELETE`, so reading it
  never adds `-wal` / `-shm` beside it.
  **Rollback:** stop Jarvis, set `jarvis.sqlite3` and its `-wal`/`-shm` aside
  (never delete them without a copy), restore `jarvis.sqlite3.v8.bak` as
  `jarvis.sqlite3`, run the previous code ([local-data.md](local-data.md)).

### Interaction mode from the Board type

At Core start, before any route: `ensure_default()`, then the Session opens
(*Sessions* below), then `BoardService.start(ensure_default=False)` requests
the mode of the active Board's type (`source="board_restore"`, *Board type*).
Every switch requests the target's (`source="board_switch"`). `BoardService`
does not listen to `InteractionModeService` and writes no mode anywhere.

**No other writer (Slice 01b).** `POST /v1/interaction-mode` (any source),
`POST /api/interaction-mode`, `settings_set("interaction_mode")` (and since
Slice 08 `settings_get` / `settings_describe` for it) all refuse with
`interaction_mode_derived` and change nothing; the mode HUD is deleted (Slice 02:
no screen chooses a mode); the Control Center's
global replay is deleted. The only other in-process writer is a Presentation
Studio run, transient and restored to the Board type's mode
([interaction-mode.md](interaction-mode.md#persistence-owner--none-the-mode-is-derived-from-the-board-type)).
A switch to the Board already active (`core.board.switch_noop`, with `mode` and
`mode_source`) re-applies the type's mode (idempotent): a way back after a failed
Studio restore, which also stops a Studio run holding a transient mode there. The Control
Center reads the Board type's mode once per status beat (`board_mode` of
the `interaction_mode` block of `/api/status`, REUNION included) and writes none.

Diagnostics (`runtime/trace.jsonl`): `core.board.default_created`,
`core.board.default_absent` (warning), `core.board.created` (with
`board_kind`) / `updated` / `archived`, `core.board.kind_change_refused`
(warning), `core.board.interaction_mode.applied` (`board_kind`, `mode`,
`source`, `status: meeting_planned` for a Réunion Board),
`.apply_failed` / `.restore_failed` (error, with the real cause). Ids, codes and
mode values only.

### Core routes

Authenticated like every `/v1` route; errors are
`{"error": {"code", "message"}}` with the `BoardErrorCode` and its status.

| Route | Body | Answer |
| --- | --- | --- |
| `GET /v1/boards[?include_archived=true]` | — | 200 `{boards: [...], active_board_id}` |
| `POST /v1/boards` | `{title, board_kind?, context_summary?, task_refs?, artifact_refs?, project_refs?, scene_ref?, runtime_metadata?}` (`board_kind` defaults to the product edition's default, `assistant` in `full`) | 201 `{board, active}`; 400 `invalid_title` / `invalid_board` / `context_summary_too_long`; 409 `board_kind_unavailable` |
| `GET /v1/boards/active` | — | 200 `{board, active: true}` |
| `GET /v1/boards/edition` | — | 200 product edition availability payload ([product-edition.md](product-edition.md)) |
| `GET /v1/boards/{board_id}` | — | 200 `{board, active}`; 404 `board_not_found` |
| `PATCH /v1/boards/{board_id}` | any non-empty subset of the editable fields (never `board_kind`) | 200 `{board, active}`; 404; 409 `board_kind_immutable` (checked first) / `board_archived`; 400 |
| `POST /v1/boards/{board_id}/archive` | empty | 200 `{board, active}` (replayable); 409 `board_is_active`; 404 |
| `POST /v1/boards/switch` (Slice 04b) | `{board_id}` | 200 `{session, binding, board, previous_board_id, changed}`; 404 `board_not_found`; 409 `board_archived` / `board_kind_unavailable`; 400 `invalid_board`; 502 `board_activation_failed`; 500 `board_switch_rolled_back`; 503 `core_unavailable` |

Unknown fields and query parameters are 400; a body above 128 KiB is 400.
`board_kind` is chosen on create only (strict internal value or the deprecated `empty`, `invalid_board` otherwise); a `PATCH` carrying it is `board_kind_immutable`. `interaction_mode` is not a Board field: it is derived from the type (*Board type*). The Control Center relays
these routes as `/api/boards*` (Slice 04b, *Switch and speech authority*);
client methods `LocalCoreClient.list_boards`, `active_board`, `get_board`,
`create_board`, `update_board`, `archive_board`, `switch_board`.

## Sessions

**Slice 03.** Service `jarvis/core/session_manager.py` (`SessionManager`,
wired as `JarvisCoreApplication.sessions`), over the same
`SQLiteBoardRepository`. Suites: `tests/unit/test_session_manager.py`,
`test_session_protocol.py`, `test_voice_session_binding.py`.

### Core start = resume

Since Slice 03 of `jarvis-session-context-recording-runtime` (D02, D-SESS), a
restart is not a Session boundary. In `JarvisCoreApplication.start()`, after
`state.initialize()` and before the protocol server starts (so no route ever
sees Core without a Session):

1. `BoardService.ensure_default()`.
2. `SessionManager.start()`:
   - **a Session is open** (left by the previous life): it is **resumed** —
     same `jarvis_session_id`, active Board and conversation of the active
     binding; nothing is closed, no conversation is created, and nothing is
     written when the store is already consistent (`core.session.resumed`,
     with `reconciled_bindings` and `has_agent_session_id`). Repeated calls are
     idempotent. Bindings are reconciled by `resume_session_bindings`: the
     active Board's binding stays (or becomes again) `foreground` — it is the
     speech authority and the binding `align_host` re-activates, resuming its
     CLI by `agent_session_id` exactly like an A/B/A return; any other
     `foreground` binding becomes `suspended` (its CLI died with the old
     process); `background_running` / `suspended` keep their lifecycle (a
     snapshot the pool corrects itself). *Deviation from the letter of D-SESS,
     argued:* D-SESS says « foreground → suspended, then `align_host` resumes
     it »; the foreground binding is by invariant the active Board's binding,
     which is re-promoted at once, so it is kept `foreground` instead of being
     written twice — as a new Session's binding is written `foreground` before
     its CLI exists. If the active Board is archived or missing, the Session
     visits the fallback Board (`core.session.last_board_unavailable`); if its
     binding is missing (damaged store), it is rebuilt with a new conversation
     (`core.session.binding_rebuilt`, warning);
   - **no Session is open** (empty store, or a stop right after a closure): a
     new Session opens on the **last active Board** (the newest Session's
     `active_board_id`); `default` if that Board is
     archived or missing (`core.session.last_board_unavailable`, warning); the
     first active Board if `default` is unusable too; one `commit_switch`
     writes it with its first active Context;
   - its binding for that Board is `foreground` with a **new** Core
     conversation. Exception: when **no Session row has ever existed**
     (`list_sessions(limit=1)` empty), the first Session adopts the most
     recently updated Core conversation (`ConversationService.latest()` →
     `StateRepository.latest_conversation()`), in the same `commit_switch`, so
     the voice conversation in progress survives the upgrade. The decision does
     not depend on who created `default`: a crash between `ensure_default()`
     and this step, or a store where Slice 02 already created `default`, still
     adopts at the next start. Later runs never adopt.

   **Opening marks the Board opened.** The Board the Session opens on —
   new Session at start, Session resumed by a Core start (once per process,
   not on a repeated idempotent `start()`), or `start_new_session` — gets
   `last_opened_at = now` (`mark_opened`) in the same `commit_switch` as the
   Session. Without it the Board the user works in every day, never switched
   to, would read « jamais ouvert » in the Board list. `start_new_session`
   re-reads the Board under `SessionManager._lock` just before writing, so a
   rename that completes before that re-read (e.g. during the host
   activation) is kept. That lock is not `BoardService._lock` (taken by
   `update`/`archive`) and `commit_switch` rewrites the whole Board row, so a
   rename landing between the re-read and `commit_switch` (a few ms) is lost
   — the same residual window as `commit_promotion` (step 5 of the switch).
3. The open Session's active Context is guaranteed (`ensure_context`:
   adopted once for a Session that predates Contexts) and its folder created;
   a failure there is logged and does **not** stop Core
   ([session-context.md](session-context.md), *Workspace folder failure*).
4. `BoardService.start(ensure_default=False)`: mode of that Board restored.

A Session failure raises (`core.session.start_failed`, error): Core does not
start without a Session.

### Operations

| Operation | Effect |
| --- | --- |
| `current()` | open Session + binding of its active Board. `session_not_found` (404) before start; `binding_not_found` (404) if the active Board has no binding (damaged store, never filled in silently) |
| `start_new_session(expected_session_id=None)` | one transaction: open Session closed (`new_session`) with its bindings; new Session on the **same** active Board (its `last_opened_at`/`updated_at` set, nothing else); foreground binding with a new conversation. Other Boards, jobs and the interaction mode are not touched. `expected_session_id` naming a closed Session → `session_closed` (409), nothing opened (second click, two tabs) |
| `binding_for(session_id, board_id)` | get-or-create: A/B/A in one Session returns the first binding (same conversation). A new one is `suspended` with a new conversation; promotion is the switch (04b). Closed Session → `session_closed`; archived Board → `board_archived` (checked before any conversation is created) |
| `history(limit=20)` | Sessions newest first, `1 ≤ limit ≤ 100` (`invalid_session` otherwise). Read-only |

`agent_cli` is `pending` on a binding until the Control Center pool reports
the real CLI (see *Board agent pool* below).

Diagnostics: `core.session.opened` (`origin` `core_start` or `protocol`,
`adopted_conversation`), `core.session.closed` (`end_reason`, binding count),
`core.session.binding_created`, `core.session.last_board_unavailable`
(warning), `core.session.start_failed` (error). Ids and codes only.

### Session routes

Same authentication and error envelope as `/v1/boards*`
(`{"error": {"code", "message"}}`, `BoardErrorCode` and its status).

| Route | Body | Answer |
| --- | --- | --- |
| `GET /v1/sessions/current` | — | 200 `{session, binding, context?}` (`binding.conversation_id` is Voice's conversation; `context` = active Context, absolute folder and `sessions_root` — [session-context.md](session-context.md); a Context read failure gives `context_error` instead, the Session still answers); 503 `core_unavailable` when Core is not ready |
| `GET /v1/sessions[?limit=N]` | — | 200 `{sessions: [...]}` newest first; 400 `invalid_session` (limit out of 1..100), `invalid_request` (not an integer, unknown parameter) |
| `POST /v1/sessions/new` | `{}` or `{expected_session_id}` | 201 `{session, binding, closed_session}`; 409 `session_closed`; 404 `session_not_found`; 400 `invalid_session` (unknown field, wrong type); 502 `board_activation_failed`; 500 `board_switch_rolled_back`; 503 `core_unavailable` |
| `POST /v1/sessions/bindings/report` | `{jarvis_session_id, board_id, agent_cli, agent_session_id}` (Control Center, Slice 04a) | 200 `{binding}`; 404 `session_not_found` / `binding_not_found`; 400 `invalid_binding`; 503 `core_unavailable` |

Client: `LocalCoreClient.current_session`, `list_sessions`, `new_session`,
`report_binding_agent`. The Control Center relays them as `/api/sessions*`
(Slice 04b).

### Voice conversation

At each activation (`PersistentVoiceRuntime.activate`) Voice reads
`GET /v1/sessions/current` and uses `binding.conversation_id`
(`voice.session.selected`; `voice.session.rebound` when it replaces a
remembered id). The pointer `runtime/.voice_conversation` (and the
conversation id of a voice switch handoff, `jarvis/app.py`) is still written,
as a **cache**: it is read only when Core does not support Sessions — a client
without the method, or a 404 whose code is `http_error` (route absent on an
older Core: aiohttp answers in text) or `session_not_found` (no open Session);
`voice.session.unsupported`, warning — and then the historical path applies
(pointer, create on 404). Any other refusal, `binding_not_found` included
(damaged store, never filled in silently), is raised like a
`context()` failure, never bypassed with a possibly stale pointer. A new
Session is followed at the next activation.

## Board agent pool (Control Center)

**Slice 04a.** Module `jarvis/runtime/board_brains.py` (`BoardBrainPool`,
`BoardBrain`), wired in `jarvis/runtime/control_center.py`; Core transport
`jarvis/runtime/core_sessions.py` (`CoreSessionTransport`). Suites:
`tests/unit/test_board_brains.py` (pool, stubbed CLI process),
`tests/unit/test_board_brains_control_center.py` (routes, real Core).

One agent per **binding**, keyed by the binding's Core `conversation_id`;
exactly one **foreground**. `ControlCenter.agent` is the foreground's agent for
the CLI chosen in the settings, so every existing `/api/agent*` route reads the
foreground unchanged; `_switch_agent` (Claude <-> Codex) applies to the
foreground only.

| Lifecycle | Process | Turns | Notices |
| --- | --- | --- | --- |
| `foreground` | live | yes | read by Core (`/api/agent/notices`) and spoken |
| `background_running` | kept live: sub-agents running, or a turn not answered yet | refused (409) | stay in the agent's queue, journaled `spoken: false` |
| `suspended` | `stop()`; Claude `session_id` kept | — | — |

A pool stop is **deliberate** (Slice 04b QA rework, S3): the pool calls
`stop(reason=demoted|idle|cap|cli_switch|shutdown)` when the agent accepts it,
and the Claude agent then journals its process end as `agent.exit` at
**info** with `{reason, requested: true}` (`agent.stop` carries the reason
too). Only an exit nobody asked for (crash, non-zero code) stays an `agent.exit`
error in `errors.jsonl` and the Error Logs viewer. The request names **the process** it
stops, and is recorded only if that process was still running and its
output had not already ended: a crash just before the stop stays an error,
and a stop requested for a previous process never covers the next one
(QA 06/07 rework).

- **Demotion never cancels work.** An idle agent is suspended at once; a busy
  one becomes `background_running` and suspends itself **60 s after its last
  sub-agent ends** (a new sub-agent cancels the countdown).
- **Resume** = `start(resume=True)` with the saved id: `--resume <session_id>`.
  A binding activated with a stored `agent_session_id` of the same CLI resumes
  it too (Control Center restarted).
- **Cap: 3 live CLIs.** On activation, the oldest *idle* non-foreground agents
  are suspended; busy ones never are. Still above the cap:
  `board_brain.cap_exceeded` (warning), nothing is stopped.
- **Codex** (one process per turn): never `background_running`, never
  `restart()` by the pool (it clears the thread). Demoted: `suspended`, not
  stopped while a turn is in flight; its thread id resumes it.
- **Ready means ready** (04a QA rework, A1). An activation or a new Session
  succeeds only once the CLI is really up. Claude:
  `ClaudeLocalAgent.wait_ready(settle_s)` after `start()` — ready on its
  `system/init` event, or when the process is still alive after
  `READY_SETTLE_S` (4 s). The real `claude -p --input-format stream-json`
  writes nothing before its first input (measured on 2.1.x), so there is no
  earlier "started" signal; a doomed start exits inside the window (unknown
  option 0.24 s, `--resume` of a missing session 3.3 s with a `result` error).
  An exit inside the window raises `RuntimeError` with the exit code and the
  CLI's stderr / error result -> the pool stops the agent
  (`stop(reason="start_failed")`), forgets a created entry and re-raises ->
  502 `board_activation_failed`, nothing committed by Core. Only a start pays
  the window: A/B/A on a live CLI does not. Codex has no process between
  turns: its readiness is `start()`, which resolves the binary and has it
  answer `--version` (`cli_catalog.probe`); a missing binary fails the
  activation the same way.
- **Dead resume id -> fresh CLI (V1 behaviour, 04a QA rework).** When the
  failed start was a `--resume <id>` of a saved id (Claude session file
  deleted or expired), the pool retries **once**, in the same activation,
  with a fresh CLI (no `--resume`): journal
  `board_brain.resume_failed_fresh_start` (warning, `board_id`,
  `old_agent_session_id`, `exit_detail`). The conversation thread is lost;
  the Board context is not — the `board` block of every turn hydrates the
  fresh CLI. The stale id is dropped: the activation answer carries the fresh
  CLI's id (or `null` until it is known — the real CLI names its session only
  at the first turn, which then reports it through
  `POST /v1/sessions/bindings/report`), and Core's binding records it. A fresh
  start that fails too -> 502 `board_activation_failed`, the entry keeps its
  old id, nothing committed. A Board therefore never becomes unswitchable
  because of a dead resume id. **Codex:** `start()` never runs
  `exec resume`, so a stale thread id is not detectable at activation; it
  surfaces at the first turn (`codex exec resume <id>` fails), not here.
- **One open Session in the pool** (04a QA rework, A2). Activating (or
  starting fresh) a binding of Session S marks **every** entry bound to
  another Session `closed`: the previous foreground and the background
  entries of the old Session alike. A closed entry already `suspended` is
  forgotten at once (the `_suspend` eviction rule); a closed entry still
  working stays `background_running`, `closed: true`, and leaves when it
  suspends. After a new Session `/api/status` `boards.bindings` therefore
  never shows an entry of the old Session as open (a Core restart resumes
  the same Session: nothing is closed).
- **Start-up adoption.** The pool starts with one unbound foreground. The
  Control Center reads `GET /v1/sessions/current` in the background (Core may
  start later: retry 1 → 30 s) and adopts the running agent as that binding's
  foreground, without restarting it. A Core without Sessions (404 text) keeps
  the single-brain behaviour (`board_brain.sessions_unsupported`).
- **Journal context.** Each pool agent's `RuntimeJournal` is bound to
  `{board_id, jarvis_session_id}` (`RuntimeJournal.bind`), merged into the
  `data` of every line it (and its sub-agent tracker) writes.
- **Work relay.** Each Claude agent gets its own `TrackerWorkObserver`;
  `work_ingress.on_resync` resends the state of **every** pool agent.

### Routing and notices

- `POST /api/agent/ask` routes by `conversation.conversation_id` (sent by
  Core's `ControlCenterBrainBackend`): unknown or absent -> foreground; a
  demoted binding -> **409** `{ok:false, code:"brain_not_foreground"}`
  (`BoardErrorCode.BRAIN_NOT_FOREGROUND`, journal `board_brain.ask_refused`).
  Core's adapter keeps that code instead of a generic HTTP error.
- `GET /api/agent/notices` reads the foreground only. On promotion the pool
  records a **watermark** `(notice_epoch, last_notice_seq)`: the epoch change
  that follows would otherwise replay, from 0, what the agent relayed while in
  background.

### Reporting the CLI to Core

`agent_cli` / `agent_session_id` reach the binding two ways:

1. **Core-initiated activation** reads them in the answer of
   `POST /api/agent/bindings/activate` (Slice 04b's host capability).
2. **Control-Center-initiated changes** (start-up adoption, new Session,
   Claude <-> Codex switch, and after each `/api/agent/ask` once the CLI
   session id is known) call Core `POST /v1/sessions/bindings/report`
   `{jarvis_session_id, board_id, agent_cli, agent_session_id}` ->
   `SessionManager.record_agent` (`record_agent_session`). Deduplicated per
   binding; a failure is a `board_brain.report_failed` warning and is retried
   at the next turn. Accepted on a closed binding (its CLI may still finish
   work); unknown binding -> 404 `binding_not_found`; bad body -> 400
   `invalid_binding`.

### `POST /api/agent/bindings/activate` (internal, Core -> Control Center)

Body: the binding payload (`BoardConversationBinding.to_payload()`, strict,
<= 8 KiB). Answer 200 `{ok, conversation_id, board_id, jarvis_session_id,
agent_cli, agent_session_id, lifecycle, closed, previous}` — `previous` is
`{conversation_id, lifecycle}` of the demoted foreground (Slice 04b: Core
stores that lifecycle), `null` when nothing was demoted. Refusals, all
`{ok:false, code, error}`: 400 `invalid_binding`, 409 `session_closed`
(closed binding), 413 (body too large, code `invalid_binding`), 502
`board_activation_failed` (the CLI could not start, or exited during its
readiness window — see *Ready means ready*; nothing changed, the previous
foreground still is). The target is brought up **before** the
previous foreground is demoted.

**Authentication.** Same model as `/api/agent/ask`, which Core already calls
without a token: the Control Center listens on loopback only. The route is
stricter: every method under `/api/agent/bindings` is in
`READ_GUARDED_ROUTES` (loopback `Host`, loopback `Origin` when present, never
`Sec-Fetch-Site: cross-site`), so a browser page cannot activate a brain.

### New Session from the Control Center

`POST /api/agent/restart {"new_conversation": true}` calls Core
`POST /v1/sessions/new`, whose transaction (Slice 04b) activates the new
binding on this Control Center **before** committing: the new binding gets a
**fresh** CLI, the old foreground is demoted (never killed) and, its Session
being closed, leaves the pool once suspended. Only when Core has no host (its
answer names a binding the pool did not activate) does the Control Center
start the fresh CLI itself (`BoardBrainPool.start_fresh`). The answer is the
new agent's snapshot plus `board_brain`. A Core refusal or an unreachable Core
changes nothing on either side: 503 with Core's code
(`agent.restart.session_failed`, error). Without Core Sessions (404 text) the
historical behaviour applies (same CLI restarted without resume;
`agent.restart.session_unavailable`). A plain restart (no body) still restarts
the foreground agent, Codex included, as the user asked.

**Accepted V1 limit:** a Claude <-> Codex switch in the settings stops the
foreground's previous CLI even if it has sub-agents running (`_switch_agent`:
two CLIs writing the same repository must never run side by side). A Board
brain resumed after such a switch never reuses the other CLI's session id
(`BoardBrain.resume_id`): it starts fresh on the new CLI.

**Notices.** `GET /api/agent/notices` names the binding its notices come from
(`conversation_id`); Core passes it to `announce_notice`, whose gate withholds a
notice of a Board without the speech authority. A foreground demoted while a
poll waits returns no notice at all, with the new foreground's epoch
(`board_brain.notices_withheld`).

Diagnostics (`runtime/trace.jsonl`): `board_brain.adopted`, `.activated`,
`.started`, `.resumed`, `.demoted`, `.suspended` (`reason`
`demoted`/`idle`/`cap`), `.cap_exceeded` (warning), `.ask_refused` (warning),
`.activation_failed` (error), `.activation_refused`, `.reported`,
`.report_failed` (warning), `.adopt_deferred` (warning), `.sessions_unsupported`,
`.stop_failed` (warning), `.suspend_failed` (error); Core
`core.session.agent_reported`.

## Switch and speech authority

**Slice 04b.** Transaction in `jarvis/core/board_service.py` (`BoardService.switch`),
authority in `jarvis/core/speech_authority.py` (`SpeechAuthority`), gate in
`jarvis/core/brain_service.py`, host in `jarvis/adapters/control_center_brain.py`
(`ControlCenterBoardHost`), Control Center relay in
`jarvis/runtime/board_routes.py`, Voice rebind in `jarvis/runtime/voice_v2.py`
and `jarvis/runtime/speech_scheduler.py`. Suites:
`tests/unit/test_board_switch.py` (transaction, rollbacks, new Session),
`test_board_speech_authority.py` (one speaker, A/B/A, withheld notice/wake,
work scoping, board block), `test_board_switch_control_center.py` (real Core
<-> real Control Center: proxy, switch, Core restart, deferral),
`test_board_context_and_host.py` (host adapter, board block, route),
`test_voice_board_rebind.py` (scheduler forward, drain, rebind without restart).

### Switch transaction

`POST /v1/boards/switch {board_id}` (Control Center: `POST /api/boards/switch`).
Under `SpeechAuthority.lock` — the same lock as a new Session, always taken
before `SessionManager`'s own lock:

| Step | Failure | Committed |
| --- | --- | --- |
| 1. validate: open Session, Board exists and is not archived; the active Board is a no-op (`changed: false`) | 404 `board_not_found`, 409 `board_archived`, 400 `invalid_board` | nothing |
| 2. `binding_for(session, board)` (A/B/A returns the first binding) | as `binding_for` | only a new `suspended` binding, reused by the next visit |
| 3. `host.activate(target)` -> `POST /api/agent/bindings/activate` | 502 `board_activation_failed` (the host's own `session_closed` / `invalid_binding` keep their code); when the host state is **unknown** (timeout, unreadable answer) the previous binding is re-activated first | nothing |
| 4. mode of the target Board's type applied, `source="board_switch"` (never the previous Board's mode; a Réunion Board gets the assistant behaviour, never a refusal; nothing is written) | previous binding re-activated on the host, 500 `board_switch_rolled_back` | nothing |
| 5. `commit_promotion`: one `commit_switch` — Session (active + visited), bindings (target foreground with the CLI the host reported, previous demoted to the lifecycle the host reported: `background_running` if it works, else `suspended`), Board `last_opened_at`; everything re-read under the lock | host and mode restored, 500 `board_switch_rolled_back` | nothing (one SQLite transaction) |
| 6. `SpeechAuthority.set(target)` — no `await` between the commit and this line | — | — |
| 7. publish `board.switched`, then `board.voice_binding.changed {conversation_id, board_id, jarvis_session_id, reason}` | — | — |

Without a host (`JarvisCoreApplication` whose brain backend has no
`board_host`: tests, headless Core) steps 3 and the host restore are skipped.
The binding lifecycle stored by Core is a snapshot taken at transitions: the
pool later suspends a background CLI 60 s after its last sub-agent without
telling Core.

### New Session

`SessionManager.start_new_session` runs under the same lock: the new Session
and binding are built without writing, `host.activate(new binding)` starts a
fresh CLI (failure: 502, nothing written; the new conversation stays an
orphan), one `commit_switch` closes the old Session with its bindings (the old
foreground takes the lifecycle the host reported) and opens the new one
(failure: old binding re-activated, 500 `board_switch_rolled_back`), then the
authority moves and `board.voice_binding.changed` (`reason: new_session`) is
published. The Control Center's own `/api/agent/restart {new_conversation:true}`
goes through this same transaction (04a QA rework): Core activates the fresh
CLI on it before committing, and the Control Center only starts one itself
when its foreground is not already the new binding (Core without a host) — no
double activation, and a failure leaves both sides unchanged (the route
answers 503 with Core's code; only an older Core without Sessions keeps the
historical restart).

**Relay timeout** (Slice 04b QA rework, S2). The Control Center relays
`POST /v1/boards/switch` and `POST /v1/sessions/new` (both `/api/boards/switch`
/ `/api/sessions/new` and the `/api/agent/restart` path) with
`CORE_TRANSITION_TIMEOUT_S = 150 s` (`jarvis/runtime/core_sessions.py`), not
the client's default 10 s: Core's transaction waits for this same Control
Center (`ControlCenterBoardHost.TIMEOUT_S`, 60 s) and, when the host state is
unknown, once more to restore the previous brain. Past that deadline the
answer is truthful: 504 `core_transition_timeout` ("the outcome is unknown,
Core may still commit it; read `GET /api/sessions/current`",
`board.request.core_timeout` warning), and the restart path journals
`agent.restart.session_timeout` — never "nothing changed".
Only these two transitions may answer 504: any other relayed request whose
Core call times out (10 s client default: a read or a simple write during a
Core stall) answers **503 `core_unreachable`** (`board.request.core_unreachable`),
a write adding that its outcome is unknown (QA 06/07 rework). The page and the
`jarvis-workspace` transition tools wait longer than this relay (165 s and 170 s) and treat a
504 as "outcome unknown", never as a failure.

### Core start and Control Center re-alignment

Core start resumes the open Session (or opens the first one) and sets the
authority on its active binding; `BoardService.align_host()` then activates
that binding on the host in the background (a surviving Control Center keeps
its live CLI; a restarted one resumes the CLI thread by the binding's
`agent_session_id` — `board_brain.relaunched` / `--resume`) (`core.board.host_aligned`, or `core.board.host_align_deferred`
warning when the Control Center is down). The Control Center closes the
remaining gap itself: at its own start it adopts `GET /v1/sessions/current`
(Slice 04a), and when a turn names a conversation the pool does not know
while its foreground is bound to another one, it re-reads
`/v1/sessions/current` and activates that binding before serving the turn
(`board_brain.realigned`). A pool activation whose binding belongs to another
Session marks every pool entry of other Sessions closed (one open Session at a
time; suspended ones are forgotten); a binding Core says is open is never kept closed (rollback
of a new Session).

### Speech authority (Core gate)

One conversation speaks: `SpeechAuthority.conversation_id`, the foreground
binding of the open Session. In `BrainOrchestrator`:

- `_emit_speech`: after the outcome is retained (durable), a speech of another
  conversation is withheld;
- `select_outcome`: refused with 409 `brain_not_foreground`;
- `announce_notice` targets the authority's conversation (not the last turn
  received); an explicit inactive conversation is withheld;
- `wake_for_work_attention` targets the authority's conversation; a wake whose
  notes all belong to other Boards is skipped (`reason: inactive_board`).

**Two gates, no `await` between the second and the publish** (Slice 04b QA
rework, B1). The first gate may await (it reads the conversation's Board);
the path then awaits again (outcome retention, turn promotion, the
orchestrator lock, a selection write) and a switch can commit in between. So
every speakable publish (`brain.speech.requested` from `_emit_speech`, which
carries notices and error speech too, and from `select_outcome`) re-checks
`SpeechAuthority.allows()` synchronously right before `_publish`
(`_late_withheld`); a late refusal is the same withheld line with
`late: true`, and the durable outcome stays retained. A late-refused question
opens no question in the working state (it is recorded after the publish);
a late-refused notice returns `False`; a late-refused selection is 409
`brain_not_foreground` (a selection already written stays written, unspoken).
`wake_for_work_attention` publishes nothing speakable itself: its turn's
speech goes through `_emit_speech`.

**Unbound conversations are not gated.** A conversation bound to no Board
(created before Boards, or outside any Session) is not a Board: its speech
passes both gates, even while the authority moves. Only a conversation that
is the foreground binding, or whose Board lookup names a Board, is gated. A
failed Board lookup withholds by caution (`core.brain.speech_board_unknown`,
warning).

Each refusal is one `core.brain.speech_withheld_inactive_board` line
`{board_id, conversation_id, origin: speech|notice|outcome_selection|work_wake,
active_board_id, active_conversation_id, late}` an `attention` alert of that
Board (*Alerts and absence*). A `work_wake` line names the work's own Board and
`conversation_id: null` (a work note does not carry its conversation), never
the speaking conversation. Turns themselves are never refused: a background
Board keeps working, it only never speaks. Before the first Session (no
authority) the gate lets everything through.

### Board-scoped work context

`WorkObservation` / `WorkItem` / `WorkAttention` carry an optional `board_id`
(first Board affirmed wins; wire key `board_id`, `null` when unknown). Tagged
by the emitter: each pool agent's `TrackerWorkObserver` stamps its entry's
Board; Core jobs (back-brain included) resolve `requested_by_conversation_id`
through the bindings (`SessionManager.board_of`, cached). `BrainContextBuilder`
keeps the active Board's work **and** untagged work; notes of other Boards stay
pending (not delivered, not consumed) until their Board is active again, and
never wake the brain (`WorkAttentionPolicy`). `core.brain.work_context` counts
`other_boards`.

### `board` block of every turn

`BrainContext.board` (`BrainBoardContext.from_board`, the Board of the turn's
conversation) reaches the agent as `context.board` on every
`/api/agent/ask`: `board_id`, `title`, `context_summary`, `task_refs`,
`artifact_refs`, `project_refs`, and `omitted_refs` when some did not fit;
`board_kind` and `memory` since Slice 03 of `jarvis-board-memory-workspace-inspector`
(*Board memory hydration* above; `memory` has its own budget, not counted here).
Truncation rules, budget `MAX_BRAIN_BOARD_CONTEXT_CHARS = 2 048` characters of
**serialized** compact JSON — escapes and the `omitted_refs` / `summary_clipped`
keys included; the block never exceeds it (Slice 04b QA rework):

1. title (<= 120) and summary (<= 1 500) are kept whole — the Board contract
   bounds them and refuses longer summaries, it never truncates. Exception:
   a summary whose **escaped** form cannot fit on its own (quotes, backslashes
   and newlines cost two characters each: 1 500 quotes serialize to 3 000) is
   clipped in this block only, with `summary_clipped: true`, and no reference
   is sent (all counted in `omitted_refs`). The Board itself is never changed;
2. references are added whole, tasks then artifacts then projects, each in
   Board order, while the serialized block (with the `omitted_refs` count it
   would carry) stays within the budget;
3. the first reference that does not fit stops the addition; it and all later
   ones are counted in `omitted_refs`. A reference is never cut.

**Rendering (Slice 08).** The Control Center writes the block into the
agent's brief (`build_agent_brief` -> `jarvis/runtime/board_brief.py`,
`render_board_brief`): `Board : « <title> »` with a one-line scope rule, then
`Résumé du Board`, the non-empty reference lists, and a note when
`omitted_refs` > 0. Found missing by the Slice 08 E2E matrix: the block was
sent but never rendered, so a fresh CLI (new Session, dead resume id) was not
hydrated by anything. A turn posted straight to `/api/agent/ask` without
Core (tests, drivers) carries no block.

### Voice rebind

`SpeechScheduler.handle_core_event` routes `board.voice_binding.changed`
before its conversation filter: it freezes (every later brain event, old or
new conversation, is ignored with `reason: board_rebind`), drops its reflex
and calls `PersistentVoiceRuntime.request_board_rebind`. The `run()` loop then
executes `rebind_board()`:

1. `SpeechScheduler.drain(BOARD_REBIND_DRAIN_S = 6 s)`: what is playing and
   what was already queued (authorised before the switch) may finish; at the
   deadline the rest expires (`voice.board.rebind_drained`, warning);
2. `mute(VoiceStopReason.BOARD_SWITCH)`: for Live the durable lease is closed
   before anything reopens, so the one-unresolved-live-session index holds; an
   unconfirmed close stops here (`voice.board.rebind_failed`,
   `voice_rebind_close_pending`) — never a second session over the first;
3. `activate()`: reads `GET /v1/sessions/current`, reopens on that
   conversation (`voice.board.rebound`). Voice itself never restarts.

Voice in background: nothing to reopen (`voice.board.rebind_deferred`), the
next activation reads Core. Legacy (half-duplex) mode has no scheduler; its
next activation reads Core. **No dual authority during the gap:** from step 6
of the transaction Core withholds every speech of the old Board; the frozen
scheduler accepts nothing new; the new Board's speech published before the new
scheduler subscribes is not replayed (Decision 31) but stays a durable outcome.

### Brain-originated requests

`POST /api/boards/switch` and `POST /api/sessions/new` accept
`origin: "user" | "brain"` (default `user`, never relayed to Core). A `brain`
request while an `/api/agent/ask` is in flight would move the authority under
the turn's own answer: it answers 202 `{ok: true, status: "scheduled",
action}` and runs once no turn is in flight plus `BRAIN_DEFER_GRACE_S`
(1.5 s, time for Core to publish the answer), bounded by 1 860 s. Outcome
journaled `board.request.deferred_applied` / `_failed` / `_expired` /
`_cancelled`. No turn in flight: relayed at once.

**Pending requests** (Slice 05 QA rework, B1) — accepted, not yet sent to
Core. The Control Center serves one turn at a time, so they come from the turn
in flight (or the one that just ended, during the grace):

- a second **new Session** while one is pending is **merged** (202
  `merged: true`, `board.request.deferred_merged` info): one Session opens;
- a **switch** to the same Board is merged; to another Board it **replaces**
  the pending one (202 `replaced_board_id`, `board.request.deferred_replaced`
  info): the brain's last word wins, one switch is sent. A switch back to the
  current Board replaces a pending switch too (Core then records a no-op);
- pending requests are sent **in the order they were made**, one by one; a turn
  that starts during the grace is waited for as well;
- `GET /api/boards/pending` → `{ok, pending: [{action, board_id}]}` lists
  them (the `board_switch` tool reads it, below);
- a deferred new Session that Core refuses `session_closed` (another Session
  was opened meanwhile, e.g. from the screen) is **stale**, not a failure:
  `board.request.deferred_stale` at info. Every other refusal stays
  `board.request.deferred_failed` (error).

### Control Center routes

| Control Center | Core |
| --- | --- |
| `GET/POST /api/boards` | `GET/POST /v1/boards` |
| `GET /api/boards/active` | `GET /v1/boards/active` |
| `GET /api/boards/edition` | `GET /v1/boards/edition` |
| `GET /api/boards/pending` | — (Control Center only: pending brain requests) |
| `POST /api/boards/switch` | `POST /v1/boards/switch` |
| `GET/PATCH /api/boards/{board_id}` | `GET/PATCH /v1/boards/{board_id}` |
| `POST /api/boards/{board_id}/archive` | `POST /v1/boards/{board_id}/archive` |
| `GET /api/sessions/current` | `GET /v1/sessions/current` |
| `GET /api/sessions` | `GET /v1/sessions` |
| `POST /api/sessions/new` | `POST /v1/sessions/new` |

Transparent: Core's status and JSON (error envelope `{"error": {code,
message}}` included). Core down: 503 `core_unreachable`
(`board.request.core_unreachable`, warning); no Core transport: 503
`core_unconfigured`. There is no model-facing `bind_voice`, `attach_brain`
or speech-authority tool: the brain only switches Boards / opens Sessions
through these routes (MCP, Slice 05), and the runtime keeps every invariant.

Diagnostics: Core `core.board.switch_started`, `.switched`, `.switch_noop`,
`.switch_rolled_back` (error, `step`, `cause_code`), `.activation_failed`
(error, `host_state`), `.host_restored`, `.host_restore_failed` (error),
`.host_aligned`, `.host_align_deferred` (warning), `core.session.new_rolled_back`
(error), `core.brain.speech_withheld_inactive_board`, `core.job.board_unknown`
(warning), `core.brain.board_context_failed` (warning); Control Center
`board.request.*`, `board_brain.realigned`, `board_brain.realign_failed`;
Voice `voice.board.rebind_requested`, `.rebind_drained`, `.rebinding`,
`.rebound`, `.rebind_deferred`, `.rebind_failed`.

## MCP tools

**Server `jarvis-workspace`** (handoff `jarvis-board-memory-workspace-inspector`,
Slice 06): `jarvis/runtime/workspace_mcp.py` (`WorkspaceTools`, `build_server`,
`serve_stdio`, subcommand `python -m jarvis workspace-mcp`, `--mcp-config`
file `runtime/workspace-mcp.json`), Board/Session tools and the shared
transport in `jarvis/runtime/workspace_boards.py` (`BoardTools`), typed
results `jarvis/runtime/mcp_results.py`, metadata
`jarvis/runtime/mcp_tool_meta.py` (category `workspace`, « Boards et
mémoire »). Declared to the **Claude conversation** brain only, always (no
switch, like `jarvis-console`); never to Codex nor to the background job
profiles. Delegated sub-agents (`Agent` tool of the same CLI) inherit it. Full
table (routes, classes, results, error codes, context cost):
[mcp/tool-contract.md](mcp/tool-contract.md) §10.12 (and §10.9 for the nine
Board/Session tools, born on `jarvis-console` in the board-session handoff
and **moved** here without alias: `jarvis-console` keeps only `settings_*`).

| Tool | Does | Control Center route |
| --- | --- | --- |
| `board_list` | Boards + active id (summary rows, with `board_kind`) | `GET /api/boards` |
| `board_get` / `board_get_active` | one Board as the screen shows it | `GET /api/boards/{id}` / `/active` |
| `board_create` | new Board (`board_kind` optional, fixed for good; absent from the schema when the product edition has a single kind, [product-edition.md](product-edition.md)); does **not** switch | `POST /api/boards` |
| `board_update` | title, summary, refs (a list replaces the previous one); never the type | `PATCH /api/boards/{id}` |
| `board_archive` | archive (never the active Board) | `POST /api/boards/{id}/archive` |
| `board_switch` | conversation and voice move to that Board; the left Board keeps its background work | `POST /api/boards/switch`, `origin: brain` |
| `session_current` | open Session, active Board, visited Boards | `GET /api/sessions/current` |
| `session_new` | a clean conversation on the **same** Board; Boards and tasks untouched (« nouvelle conversation / session ») | `POST /api/sessions/new`, `origin: brain` |
| `session_list` | Sessions, open and closed, newest first (≤ 20 per page, cursor) | `GET /api/workspace/sessions` |
| `session_get` | one Session: its Boards (kind, status, binding lifecycle, `missing`), newest 10 Contexts, `problems` codes, speech-authority Board when open | `GET /api/workspace/sessions/{id}` |
| `board_inspect` | one Board, archived included, without opening it: Sessions it served (≤ 10), memory summary (counts, `summary.md` present), linked-artifact count, legacy refs (≤ 10) | `GET /api/workspace/boards/{id}` |
| `board_memory_tree` | entries (path, kind, size, mtime), depth ≤ 4, ≤ 100 entries, `truncated` | `GET …/memory/tree` |
| `board_memory_read` | one UTF-8 page ≤ 32 KiB (`next_offset`, `eof`, whole-file `sha256`) | `GET …/memory/read` |
| `board_memory_search` | literal, case-insensitive, ≤ 50 matches; `truncated` comes with the `note` « Recherche incomplète … », never « nothing found » | `GET …/memory/search` |
| `board_memory_write` | **destructive** (`replace` overwrites a whole file); `create` (default, never overwrites) / `replace` / `append`, optional `expected_sha256` | `POST …/memory/write`, `origin: brain` |
| `board_memory_move` | file or folder, never over an entry | `POST …/memory/move`, `origin: brain` |
| `board_memory_delete` | **destructive**; a non-empty folder needs `recursive` | `POST …/memory/delete`, `origin: brain` |
| `board_artifacts` | artifacts linked to a Board (v8 links), newest first, ≤ 20 per page | `GET /api/workspace/artifacts?board_id=` |
| `board_artifact_link` | explicit link, or unlink with `linked: false`; `changed: false` when already so | `POST` / `DELETE /api/workspace/boards/{id}/artifacts/{artifact_id}`, `origin: brain` |

(`…` = `/api/workspace/boards/{board_id}`.) Artifact details and provenance
stay on `jarvis-capture` (`artifact_get`, `artifact_search`): no duplicate.

- **Same routes as the UI**, never Core; the Board/Session part is tested by
  resolving every request of the tools against `BoardSessionRoutes.routes()`
  and end to end on a real Control Center + Core; the workspace part through
  the real relay `/api/workspace/*` and Core (`tests/unit/test_workspace_mcp.py`).
- **Never activating** (*Non-activating inspection* above). Every read and
  every memory or link mutation names its Board (`board_id`) or Session; none
  switches, binds, or touches speech authority: proven by
  `test_history_and_inspection_tools_read_any_board_without_activating_anything`
  (row counts of every table, Sessions, bindings, Boards, authority, mode and
  the `boards/` listing identical) and by the real delegated sub-agent trace
  of the handoff's Slice 06 `EVIDENCE.md`.
- **Mutations** send `origin: "brain"`: the `board.memory.*` /
  `board.artifact.*` ledger rows say the agent wrote them. Archived Board:
  `board_archived`.
- **Brain requests.** Called during the brain's turn (the normal case), a
  switch or a new Session is answered `status: "scheduled"` and applied once
  the turn ends (*Brain-originated requests* above); outside a turn,
  `applied`. The model is told to announce it, not to claim it done. A second
  `session_new` in the same turn is merged (`merged: true`, one Session); a
  second `board_switch` replaces the first (`replaced_board_id`). A
  `board_switch` to the active Board is `unchanged` only when no switch is
  pending (`GET /api/boards/pending`); otherwise it is sent and cancels the
  pending one (`scheduled`, « Tu restes sur … »).
- **Unknown outcome.** The transition tools wait 170 s (longer than the
  relay's 150 s); the relay's 504 `core_transition_timeout` on a switch or new
  Session is returned as `status: "unknown"` (« Je vérifie si c'est fait. »),
  never as a failure; the brain re-reads `session_current`. Memory tools and
  `board_inspect` wait 35 s (relay: 30 s), the other reads 15 s; a relay 504
  `core_timeout` on a mutation leaves the outcome unknown (the sentence says
  to read back).
- **Voice replies** (board-session Slice 05 QA rework, B2). `note` is one short
  sentence the brain can say as is, without internal words (« Nouvelle session
  à la fin de ta réponse. », « Passage sur « X » à la fin de ta réponse. »).
- **Errors** keep the stable codes (`BoardErrorCode`, `memory_*`,
  `workspace_ledger_failed` — said as *applied, do not redo* —,
  `artifact_not_found`…): tool error `Refus <code> : <what to do> (<source> :
  <real message>)`, source `Core` for a Core code, `Control Center` for the
  relay's own refusals (`invalid_request`, `core_unreachable`,
  `core_unconfigured`, `core_transition_timeout`, `core_timeout`,
  `forbidden_origin`, `http_error`) and for a body that is not the JSON
  envelope; the Control Center's own guard refusal `{ok: false, code}` keeps
  its code. Identifiers, bounds, modes and unknown arguments are refused
  before anything is sent. No `bind_voice`, `attach_brain` or
  speech-authority tool, no generic command tool, and `origin` is not a
  model argument.
- **Prompt.** `BRAIN_WORKSPACE_PROMPT` (`backend.claude.conversation.workspace`,
  every conversation program, after the capture block) names the tools by
  their `mcp__jarvis-workspace__…` prefix and says: to look at another or an
  old Board, use the read tools with its id, never `board_switch`; a sub-agent
  has the same tools.
- Diagnostics (MCP server journal): `board.tool` (info), `board.tool_failed`
  (warning, `code`, `route`, `status`) for every tool of the server;
  `workspace.server_started` / `_stopped`; launch failure
  `agent.workspace_mcp_failed` (`workspace_mcp_config_write_failed`).

## Control Center Boards control

**Slice 06**; a bottom-left **Board card** since Slice 02 of
`tasks/jarvis-board-ui-wheel-dossier-refactor/` (D04: the only everyday Board
switcher; D05: the top-left selector is gone). Module
`jarvis/runtime/control_center_boards.js`
(`window.JarvisBoards`, installed as `window.JarvisBoardsControl`), inserted by
`ControlCenter.index` (`BOARDS_SCRIPT_MARKER`). Suites:
`tests/unit/test_boards_hud_js.py` (node, DOM double),
`tests/unit/test_boards_hud_browser.py` (headless Chrome, served page, `fetch`
double), `tests/unit/test_boards_card_browser.py` (card geometry, Voice
presence on a real Control Center), `tests/unit/test_boards_status.py`
(`boards` status block, real Core + Control Center), z-index registry in
`docs/control-center-shell.md` checked by
`tests/unit/test_control_center_shell_layers.py`.
No Galaxy map or minimap (V1 non-goal).

**Placement.** Two slots declared in `control_center.html`, both
`data-keep-live="run"`: the card `#boardsHud`, bottom-left, in the envelope of
the interaction-mode control it replaced (left 18 px, 168-236 px wide, on the
rail shared with the Bare Hands badge and the scene notes; lifted above the
status centre under 820 px, right of the Bare Hands column at 700 px and
below; its button at rank 32), and `#boardsPanel` (rank 39 in both themes:
above the open wheel and the screenshot preview it may cover, below the
status centre, toasts and the page confirmation), opened **above** the card,
aligned on its edge and clamped to the viewport. During a Studio run shown in
Variantes both are drawn at 9150, in the rail's column when the Studio is
windowed; Archiver, Nouvelle session and Inspecter are then off (their page
confirmation and the deep manager would open under Variantes, invisible) and
say « Indisponible pendant la lecture : arrêtez la présentation dans
Variantes, puis réessayez. »; switch, create and rename stay. Geometry and ranks: [control-center-shell.md](control-center-shell.md)
› *Board card*. The module refuses to install, by name
(`boards.install_failed`, `boards_host_missing`), when a slot is missing,
without breaking the other page modules.

**Card.** Always shows the active Board's **type** (icon + word: Assistant
speech bubble cyan, Présentation screen violet, Réunion three people amber;
never colour alone) then its **title** (ellipsis, full title in
`title`/`aria-label`; the name starts with what the card shows: « Assistant
Jarvis : Board actif. … »). A Réunion Board reads `Réunion · prévu` and
`Agit en Assistant` on the card, the full sentence « Comportement Réunion
prévu : ce Board se comporte en Assistant pour l’instant. » in its name (D24;
Core's `meeting_planned` was only in the trace, QA 01a); the type selector at
creation offers `Réunion · prévu` with the full sentence on a help line under
the row while it is selected (`#boardsCreateKindHint`, the select's
`aria-describedby`), and a Réunion row's type badge carries the same sentence
in its tooltip. Tones: `ready`; `pending` (a
switch shows the target's title and type when the list knows it, and
`Bascule · N s`, a new Session `Nouvelle session · N s`, with a moving bar);
`unavailable` (Core without Boards or unreachable: `Indisponible` + a French
phrase such as `Core ne répond pas`, dashed, no type claimed; the code stays
in the tooltip / `aria-label`, never as body text); `unknown` (the status
poll itself failed: `Inconnu`, dashed). The sub-line counts other Boards whose
agent still works (`N en arrière-plan`).

**Voice presence line (moved from the interaction-mode control, Slice 02).**
`refreshStatus` hands the card the `boards`, `interaction_mode` and
`presentation` blocks of the same status (`gate(boards, mode, report)`). While
the effective mode is PRESENTATION (a Présentation Board, or a Studio run) the
card shows Voice's session as reported (`presenceOf`, `freshReport`, unchanged
from [interaction-mode.md](interaction-mode.md) › *The live Presentation
session*): « Écoute la salle », « Sourd à la salle », « Refusé par la voix »,
« Entrée échouée », « Séance inactive », each with its mark shape, the code
(`last_failure_code` / `blocker_code`) in `title`; a refusal or failed entry
also turns the card's stroke red. Never painted from a click; a refusal written
before the switch is discarded (p17); `null` (Voice offline) shows nothing. The
sentence is in the button's name and said once per change by
`#boardsPresenceAnnounce`; journal `boards.voice_presence_shown {state, code}`.
The card adds no mode toggle: the mode follows the Board type, and a Studio
run ends from the Studio.

**Panel** (`role="dialog"`, Escape closes and returns focus to the button,
arrow keys / Home / End move between Boards, outside click closes):

| Element | Behaviour | Route |
| --- | --- | --- |
| Board list | Core order; filter `En service N` / `Archivés N` (`#boardsFilter`, `aria-pressed`, back to « En service » at each opening; changing it scrolls the list back to the top, « En service » to its active row). Each row: title, `board_kind` badge (`Assistant` / `Présentation` / `Réunion`, the deep manager's words, `BOARD_KINDS`; an unknown value is shown raw) in a neutral tone (the cyan accent belongs to the active Board) and last opening relative to the page clock from the server's `last_opened_at` (« ouvert il y a 3 h », « jamais ouvert », exact date in the tooltip; Core sets it on every switch and on every Session open/resume, *Sessions*). Active one marked (filled dot, frame, `aria-current`, `Actif`); other Boards whose agent is `background_running` show `En fond`. Archived rows: `Archivé`, **no switch button**, only « Inspecter ». Loaded at each opening and when the status shows another active Board or Session | `GET /api/boards?include_archived=true`, `GET /api/sessions/current` |
| Switch | click a Board; the active one just closes the panel | `POST /api/boards/switch {board_id}` |
| Create | `Nouveau Board` field + type selector (`#boardsCreateKind`, `Assistant` default; the only place a type is chosen) + `Créer` (Enter); title trimmed, 1–120 code points, one printable line, checked before sending; `board_kind` sent only when not `assistant` (Core's default); refusal shown under the field; the new Board is **not** opened (focus moves to it) | `POST /api/boards {title, board_kind?}` |
| Edit | pencil → inline title field, `Enregistrer` / Enter saves, Escape cancels; the type is **not** offered (fixed at creation, *Board type*); one `PATCH {title}`, nothing sent when nothing changed; the row is repainted from the re-read list (a refusal, e.g. `board_kind_immutable` from an older client, stays in the row with the input kept) | `PATCH /api/boards/{id} {title}` |
| Inspecter | « Inspecter » icon (an « open elsewhere » arrow, not a magnifier read as « search »; accessible name « Inspecter X dans Sessions & Boards », same tooltip) on every row, archived included: closes the panel and opens the deep manager (`window.JarvisWorkspace.openBoard(id, {opener: #boardsButton})`, looked up at click time; Escape there brings the focus back to `#boardsButton`) on its **Boards** view, filter « Tous », that Board's row expanded and focused. A read, never a switch. Manager absent or refusing: the panel stays open and says so (`workspace_manager_missing`); a later rejection becomes a toast carrying its code. Inert while another Boards action is in flight | `/api/workspace/boards/{id}` (by the manager) |
| Archive | page confirmation (`confirmDialog`, danger; says it is irreversible in V1); **disabled for the active Board** (`aria-disabled`, still focusable: clicking it explains why, no request) | `POST /api/boards/{id}/archive` |
| Nouvelle session | page confirmation: new conversation on the same Board; Board, tasks and background work kept; sends the Session it read as `expected_session_id` (second click / other tab → `session_closed`). Its always-visible help line folds away at viewport heights ≤ 600 px (still the button's `aria-describedby`) so more rows fit | `POST /api/sessions/new` |

**Slice 08 (quick browser).** `jarvis-board-memory-workspace-inspector`
evolved this panel instead of adding a second selector: kind, last opening,
archived filter, kind on create (on edit until Slice 01a of the wheel/dossier refactor), « Inspecter ». Console events added:
`boards.filter_changed`, `boards.update_requested|_done|_failed` (the former
`rename_*`: an edit changes the title only since Slice 01a, the type is fixed at creation),
`boards.inspect_requested`, `boards.inspect_failed`. Everyday switching stays
here; memory, Sessions and artifacts stay in the deep manager. The move to
the bottom-left card (wheel/dossier refactor Slice 02) was exactly that: a
placement change of `#boardsHud` / `#boardsPanel`, not another Board
implementation.

**No optimistic painting.** The active Board shown always comes from the
`boards` status block (1 Hz) or the list re-read after an action. A request
never marks anything active; after success **and** failure the control
re-reads `/api/status` and the list, so a failure "rolls back" by showing the
server truth, then says why.

**Pending and deadlines.** One action at a time: while one is in flight every
other action is inert (`aria-disabled`), so no double submit. One word for the
wait, `Bascule`, with a live counter in the button (`Bascule · N s`), the
Board's row and the panel note (`Bascule… N s`). Client deadlines: **165 s**
for a switch or a new Session — longer than the relay's
`CORE_TRANSITION_TIMEOUT_S` (150 s), itself longer than Core's host activation
and its restore (2 × 60 s), so the page never gives up before the server has
settled (QA 06/07 rework) — and 15 s otherwise.

**Unknown outcome.** When a switch or new Session passes its client deadline,
or the relay answers 504 `core_transition_timeout`, the control does **not**
say it failed: it keeps the action busy and shows `Résultat inconnu,
vérification… N s` (button `Vérification · N s`, note "Ne recommencez pas"),
re-reads `/api/status`, the list and `/api/sessions/current` every 2 s, then
says the verdict once (toast and note agree): done (the target Board is active
/ a new Session is open) as a success; unchanged for 20 s of readable state
as `La bascule n’a pas eu lieu : « X » reste actif. Vous pouvez recommencer.`;
still unreadable after 90 s as `Résultat toujours inconnu … Vérifiez la liste
des Boards avant de recommencer.` A late answer of the original request is
ignored; only the verification decides (`boards.switch_unknown`,
`boards.switch_confirmed`). Other actions past 15 s say the outcome is unknown
and ask to check before retrying.

**Errors.** Stable codes become French sentences (`REFUSAL` in the module:
every `BoardErrorCode`, plus `core_unreachable`, `core_unconfigured`,
`board_store_*`, `invalid_request`, network, timeout); the server's own message
stays visible under it (`code · message`). A failed switch or new Session also
raises a toast. The page `api()` now unfolds the `{"error": {"code",
"message"}}` envelope (message and `e.code`); before, it produced
`[object Object]`. Console lines `[boards] <event> {json}` for the normal path
(`boards.*_requested`, `_done`, `panel_opened`) and failures (`boards.*_failed`,
`boards.list_failed`, error level). There is no browser-to-ErrorLogs channel in
this page; the server side of each refusal is already journaled by Core
(`core.board.*`) and the Control Center relay (`board.request.*`).

**Reduced motion.** The waiting bar stops (static full bar), the panel opens
without animation; the counters keep counting.

### Product edition (Slice 08 of `jarvis-presentation-edition-v1`)

The control reads Board kind availability from Core only (`GET /api/boards/edition`, through
`window.JarvisProductEdition`; contract [product-edition.md](product-edition.md) › *Availability*, page rules
[control-center-shell.md](control-center-shell.md) › *Product edition UI*). Pure helpers, exported on
`window.JarvisBoards`: `kindChoiceOf(kind, edition)` (`available` | `soon` | `unknown`), `defaultKindOf(edition)`,
`kindNoteOf(edition, now)`, `SOON`, and `rowsOf(…, {edition})` (`unavailable` per row).

| Situation | Kind screen | List |
| --- | --- | --- |
| Edition read, kind available | normal radio orb; the type proposed first is Core's `default_board_kind` | row switchable |
| Edition read, kind unavailable | orb `aria-disabled`, dashed and dimmed, tag « Bientôt disponible », described « <Type> : bientôt disponible. Cette édition de Maestro crée des Boards Présentation. »; choosing it says so, **no request** (journal `boards.kind_unavailable_chosen`) | a legacy Board of that kind: tag « Bientôt disponible », its pick `aria-disabled`, a click says why it does not open (journal `boards.switch_unavailable_kind`), no switch request; rename, inspect and archive stay |
| Not read yet | every orb `aria-disabled`, line « Lecture des types de Board auprès de Maestro… N s » (live seconds) | rows as before (Core still refuses a forged switch, 409) |
| Read failed | every orb `aria-disabled`, line « Types de Board illisibles — <cause> La création attend leur lecture. » with `code · message` and « Réessayer »; entering the kind screen re-reads at once | rows as before |

`createBoard` refuses locally a kind that is not `available` (journal `boards.create_kind_unavailable`): a body
without `board_kind` would otherwise be given the default of another edition. Without an edition source
(`deps.edition` absent: node extracts, older harnesses) every kind stays available, as before. In `full` the screen is
unchanged except that the kinds wait for Core's answer (a few milliseconds locally).

### `/api/status` → `boards`

Read once per status beat together with the interaction mode (one
`GET /v1/boards/active`, 1 s timeout, never raises):

| Field | Value |
| --- | --- |
| `available` | Core has Boards and answered |
| `active` | `{board_id, title}` of Core's active Board, `null` when unreadable |
| `jarvis_session_id` | Session of this Control Center pool's foreground binding (the speaking one) |
| `bindings` | pool entries `{board_id, lifecycle, agent_cli, closed}`: the open Session's, plus old-Session entries still working (`closed: true`) |
| `error` | `null`, or `{code, message}`: `core_unconfigured`, `core_boards_unsupported`, `core_unreachable`, Core's code |

## Control Center Sessions & Boards manager

**Slice 07 of `jarvis-board-memory-workspace-inspector`.** The deep manager:
an operability/debugging surface to check that each Board's memory is clear
and where it lives, without reading code. Module
`jarvis/runtime/control_center_workspace.js` (`JarvisWorkspaceCore`, pure, run
by node; browser block `window.JarvisWorkspace`), inserted by
`ControlCenter.index` at `WORKSPACE_SCRIPT_MARKER`, after the Boards control.
Opened by the dock button **`WSP`** (title « Sessions & Boards », between
`MCP` and `AGT`) as a full-screen `role="dialog"` `#workspaceManager` (`.wsp`,
rank 55 like the other full-screen views; the rest of the page is `inert`
while it is open, the toasts excepted — including the page's own
`confirmBack`/`#overlay` dialogs, which therefore cannot be used until the
view is closed; accepted, the manager never opens them).
The module reads `/api/sessions/current` (start of the overview, re-read after
a switch) besides the `/api/workspace/*`, `/api/boards*` and `/api/artifacts*`
families. Suites:
`tests/unit/test_workspace_manager_js.py` (node, server double speaking the
real shapes), `tests/unit/test_workspace_manager_browser.py` (headless Chrome
against a real Core + Control Center, no `fetch` double).

**Routes.** Its client refuses anything else **before** the network (exact
prefixes on a page-absolute path: a leading single `/`, no `//`, no `\`, no
empty, `.` or `..` segment — `x/api/...` or `evil/api/artifacts/x` are refused):
`GET /api/workspace/*`, `GET /api/boards?include_archived=true`,
`GET /api/sessions/current`, `GET /api/artifacts/{id}` (metadata + text cut at
2 000 characters), and `POST /api/workspace/boards/{id}/memory/{write,mkdir,move,delete}`
with `origin: "user"`. It never posts a switch itself (see *Switch* below) and
never deletes an artifact.

| View | Shows | Reads |
| --- | --- | --- |
| Vue d’ensemble | current Session, active Board (title, kind, id, memory locator, files/folders/bytes, `summary.md`), active Context (title, id, `workspace_ref`), foreground binding (lifecycle, `conversation_id`, `agent_cli`, `agent_session_id`, status) and whether it holds speech authority; the Session’s Boards with role and agent; data `problems` | `/api/sessions/current` → `/api/workspace/sessions/{id}` → `/api/workspace/boards/{active}` |
| Sessions | open **and closed** Sessions, newest first, paged by `next_cursor` (« Charger la suite »); a row expands into its Boards + bindings, Contexts, problems and its activity ledger (paged, `board.*` rows summarised with Board title and paths) | `/api/workspace/sessions`, `/{id}`, `/{id}/activity` |
| Boards | every Board, archived included, filter Tous / En service / Archivés, `board_kind` badge, « Actif maintenant » from the server; a row expands into memory summary, linked-artifact count, bindings across Sessions, **legacy** `artifact_refs` labelled as such | `/api/boards?include_archived=true`, `/api/workspace/boards/{id}` |
| Relations | from a Session: Session → Boards (active/visited) → binding, memory, artifacts; Contexts (each with « Artefacts du Context »), « Artefacts de la Session », problems; from a Board: Board → memory, linked artifacts (paged, each opens its detail), legacy refs, Sessions → bindings | `/api/workspace/relations?session_id=`, `/api/workspace/boards/{id}`, `/api/workspace/artifacts?board_id=` |
| Mémoire | Board picker (archived marked), locator, tree (depth 8, 500 entries, sizes; `truncated` said « Arborescence incomplète »), file viewer naming its owning Board (title + id; 64 KiB pages, « Lire la suite », size, `sha256`), literal search with optional folder (`truncated` said « Recherche incomplète — précisez le dossier », **never** « aucune correspondance »), and the editor | `/memory/tree`, `/read`, `/search`; mutations below |
| Artefacts | by Board, Session or Context, filters kind / since / until (UTC days), paged; a row expands into metadata, text, provenance and Board links with their origin (`active_board` « Board actif à la création », `explicit` « Lien explicite »). Provenance reads with its direction: origins « Cet artefact est *dérivé de / transcrit de / segment de / image extraite de / décrit d’après / rendu de* X », dependents « Cet artefact *a produit / a été transcrit en / contient le segment / a fourni l’image / a été décrit par / a été rendu en* Y ». **For a Board, a « Présentations de ce Board » section above the list** (Remotion Slice 08) groups source → copie figée → rendus: engine, `variante · révision P/V`, freshness (« À jour », « Source modifiée depuis », « Source supprimée », « Source illisible »), the orphan cases « Lié par un rendu seulement » / « Non lié à ce Board », « Aussi sur » to reach the other Boards, « Ouvrir la source » / « Ouvrir la variante » = the Studio explorer opened by id (a refusal is shown, never swallowed); read again on every Board choice and « Actualiser », nothing kept in the page; the four presentation kinds are labelled « Présentation figée / (vidéo) / (image) / (PDF) » ([presentation-artifacts.md](presentation-artifacts.md#board-discoverability-slice-08)). Each id opens that artifact **by id**: if it is not in the current list it is pinned above it (« Artefact hors de la liste courante », « Fermer ») and gets the focus | `/api/workspace/artifacts?…`, `/api/artifacts/{id}`, `/api/workspace/artifacts/{id}/relations`, `/api/workspace/boards/{id}/presentation-sources` |

**Memory editor.** Nouveau fichier (`create`, never overwrites), Remplacer
(`replace` with `expected_sha256` of the read; offered only once the whole file
is loaded), Ajouter à la fin (`append`), Nouveau dossier (`mkdir`), Renommer
(`move`), Supprimer (`delete`). One mutation at a time (every other write
control is disabled, with a live counter); after success **or** failure the
tree is read back, and the written or moved file is re-opened. The result says
the ledger row (`journal n° <activity_seq>`, or that nothing was recorded for a
no-op); the row itself is visible in the Sessions view.

**Destructive.** Supprimer never acts on the first click: it opens a
confirmation **inside the panel**, next to the row that asked (under the tree
row, or in the open-file pane; at the top only if that row is not rendered)
and scrolled into view (`role="alertdialog"`, red, the only solid
danger button of the view) naming the path, the Board and « pas de corbeille »;
for a non-empty folder a box « Supprimer aussi ses N éléments » sends
`recursive: true`. The focus lands on « Annuler »; Escape closes the
confirmation (then the form, then the view). When a confirmation or a form
closes (Annuler, Escape, success), the focus returns to the control that
opened it, or to « Nouveau fichier » when that row is gone. No `window.confirm`, `alert` or
`prompt` (asserted on the module source).

**Archived Board.** Read-only: a banner says so and **no** write control is
rendered (create, mkdir, replace, append, rename, delete); reads and search stay.
A `board_archived` refusal on a Board the list still showed active turns the
view read-only at once.

**Switch.** « Basculer sur ce Board » (Boards view, not for the active or an
archived Board) runs the Boards control’s own transaction —
`JarvisBoards.goToBoardFromAlert` → `JarvisBoardsControl.switchTo` →
`POST /api/boards/switch`, with its deadlines and unknown-outcome check — then
re-reads `/api/sessions/current`, the Session and `/api/boards`; the notice
says « confirmé par le serveur » only when the re-read shows the target
active, otherwise which Board stayed active and why.

**Entry from the Boards control (Slice 08).** `window.JarvisWorkspace.openBoard(id, {opener})`
(manager action `inspect-board`): Boards view, filter « Tous », that Board's
row expanded (never collapsed when it already was) and focused **once**, at its
first paint; while its detail loads, a re-render gives the focus back to the
row only if it was still there — a user who moved elsewhere is never pulled
back (`JarvisWorkspaceCore.boardFocusStep`). Closing the view returns the
focus to `opener` (the Boards control passes `#boardsButton`), else to the dock
button. Works for archived Boards; returns the detail read's promise. Logged
`workspace.inspect_board`.

**Actualiser and freshness.** « Actualiser » marks every read part of every
view to be read again and reads the shown view at once — every part of it:
list, open detail, memory tree, open file, search, open artifact (the other
views on their next visit; their data stays on screen under the reading
indicator until the answer). An open memory form is **kept** with its text and
a warning (« Votre saisie en cours est gardée telle quelle » — for
« Remplacer », the sha256 of its own read still guards it). The header never
says « à jour »: it says « Lu à HH:MM:SS », the **oldest** read among the parts
of the shown view (the Boards list, used by every view for titles, is not
counted). A view opened before the active Board is known picks it when
`/api/boards` or the overview answers.

**Translated values.** Enumerations are shown in French with the raw value in
the tooltip (`title="state : partial"`): artifact states (`pending` En cours,
`complete` Complet, `partial` Partiel, `failed` Échoué), Context status
(`active` Actif, `dormant` En sommeil), binding status (`open` ouverte,
`closed` close), lifecycle (Premier plan / En fond / Suspendu), tree entry
`link` (lien), relation kinds (above). An unknown value is shown as is, in
warning tone. Ids and event kinds (`board.memory.written`) stay raw: they are
what an engineer searches for.

**Waiting and errors.** Every read and write shows its label and a live
second counter (`data-wsp-since`, header status `Lecture… N s`); client
deadlines 15 s (35 s for memory routes and Board inspection, above the relay’s
30 s). A refusal is shown where it happened with a French title, the server’s
own message, `code · HTTP status`, a recovery hint and « Réessayer »; network,
timeout and non-JSON answers too. Console lines `[workspace] <event> {json}`
for the normal path (`workspace.*_read`, `workspace.memory_mutated`,
`workspace.switch_confirmed`) and failures (`*_failed`, error level for a
mutation); the server side of each refusal is journaled by Core
(`core.workspace.*`) and the relay (`workspace.request.relayed`).

## Alerts and absence

**Slice 07.** The existing background-event system (`BackgroundEventLedger`,
`GET /api/background`, `POST /api/background/ack`, `#bgPills` and its
popover) carries the source Board; no second notification system. Modules:
`jarvis/runtime/background_events.py` (classification, `board_id`,
persistence), `jarvis/core/board_attribution.py` (Core stamping),
`jarvis/runtime/control_center_boards.js` (`alertBoardOf`, `elsewhereOf`,
`pillLabelOf`, `goToBoardFromAlert`), `control_center.html` (pills, popover).
**Location (orbital UI Slice 06):** the pills live in the bottom **status
centre** (`#bgPills`, rank 40; the eye was removed by the wheel/dossier refactor Slice 02 and the recording indicators moved top-left in its Slice 04,
[control-center-shell.md](control-center-shell.md) › *Status centre*), no
longer left of the launcher; same ids (`#bgPills`, `.bgpill`, `#bgPop`), same
code. Each pill is a 32 px round button with an inline SVG icon per category
and its count in a badge (top right); the other-Board satellite moved to the
bottom right. The popover opens **above** the pill, centred on it and bounded
to the screen.
Suites: `tests/unit/test_board_alerts.py` (ledger, store, Core gate, real Core +
Control Center), `tests/unit/test_board_alerts_js.py` (node, DOM double),
`tests/unit/test_board_alerts_browser.py` (headless Chrome, served page).

**Attribution path.** Every alert names the Board its trace line names:

1. A pool agent writes under its bound journal (`RuntimeJournal.bind`,
   `{board_id, jarvis_session_id}`): sub-agent finished / failed, unspoken
   notices, failed spontaneous turns.
2. Core wraps its diagnostic sink in `BoardAttributingSink`: any diagnostic
   whose `data` names a `conversation_id` and no `board_id` gets the Board of
   that conversation from `SessionManager.cached_board_of` (the bindings cache,
   no I/O; every created or read binding goes through it). An explicit
   `board_id` is never replaced (the speech gate computes its own).
3. Fallback in the Control Center: a line with a `conversation_id` but no
   `board_id` is resolved through the pool's bindings
   (`ControlCenter._board_of_conversation`).
4. Titles: the Control Center keeps `board_id -> title` from the active Board
   of each status beat and, for other Boards, a bounded
   `GET /v1/boards?include_archived=true` (2 s timeout, at most every 30 s, in
   the background, `background.board_titles_failed` on failure). The title is
   stored with the alert, so it survives a restart with Core down; a renamed
   Board is shown under its new name.

**Classification** (added to the existing table):

| Trace line | Category | Detail |
| --- | --- | --- |
| `core.brain.speech_withheld_inactive_board` | `attention` | `réponse retenue` / `relais retenu` / `résultat retenu` / `réveil retenu` (from `origin`) |
| `agent.unsolicited_result` with `spoken: false` (a background agent's notice) | `said` | — |
| `agent.subagent.finished` of a Board agent | `done` / `failed` (`failed`, `killed`, `interrupted`, `stopped`) | description |

**Never speech.** Alerts are a screen projection only: the ledger writes to
no Core route and to no brain context. A Board without the speech authority
keeps working; its completion or failure is withheld by the Core gate
(*Speech authority*) and becomes an alert. Proven by
`test_an_inactive_board_completion_never_speaks_but_raises_an_attributed_alert`
(no `brain.speech.requested`, the withheld lines become `attention` alerts of
Board A, and B's next turn context contains nothing of them).

**Global visibility.** The ledger is one per Control Center, independent of
the active Board and of the Session: every alert is visible from any Board and
after a new Session.

**Labels (decision).** In the popover, an attributed alert **always** shows its
Board: discreet `Ce Board · <title>` for the active Board, accent
`Board « <title> »` for another one. Always, because the list is global and a
label that appeared only "elsewhere" would change meaning at every switch;
the emphasis, not the presence, marks what comes from elsewhere. An alert
whose line named no Board (voice process, pre-Board history) shows no label.
The pills cannot list alerts: a pill that counts unread alerts from another
Board carries a small filled satellite dot (bottom right since the orbital UI
Slice 06) and its label says
`… · dont N sur « <title> »`. When the active Board is unknown (Core without
Boards or unreachable, status without `boards`), nothing is marked as
"elsewhere": the pills carry no satellite, and in the popover every attributed
alert gets the neutral `Board « <title> »` label (tooltip "Board actif inconnu
pour l’instant") with **no** accent and **no** go-to action — a switch could
not succeed anyway (`alertBoardOf` returns `elsewhere: false`, like
`elsewhereOf`; QA 06/07 rework, point 4).

**Go to Board.** An alert from another (known) Board offers a button that
names its target, `Aller sur « <title> » →` (QA 06/07 rework, point 9). It
calls `JarvisBoardsControl.switchTo(board_id, {title})`, the same transaction
as the Boards panel: `POST /api/boards/switch {board_id}` (nothing else is
sent, no context travels), one action at a time, the Boards button shows
`Bascule · N s`, the clicked button shows `Bascule… N s` (`aria-busy`), a
refusal is said next to the button (`REFUSAL` sentence + `code · message`)
and in a toast, success closes the popover and re-reads the status. The
button frees itself after the control's deadline plus its verification
(165 s + 90 s) even if the request never settles (`boards.alert_jump_expired`);
an unknown outcome is verified like a panel switch. Another Boards action in
flight: nothing is sent, and it is said. Console lines
`[background] boards.alert_jump_*`. The alert stays unread after navigation
until acknowledged.

**Persistence** — `runtime/background-events.json` (`BackgroundEventStore`):

```json
{"version": 1,
 "ledger": {"seq": 12, "acknowledged": 9,
            "entries": [{"seq": 10, "ts": "...", "category": "failed", "kind": "agent.subagent.finished",
                         "label": "...", "detail": "...", "task_id": "", "board_id": "default",
                         "board_title": "Board principal", "seen": false}]},
 "trace": {"offset": 48213, "head": "<sha1 of the trace's first line>"}}
```

- Bounded to `MAX_ENTRIES` (60). Atomic write: `background-events.json.tmp`,
  `fsync`, `os.replace`.
- Written at once when a follow pass keeps an entry, on every acknowledgement
  (`POST /api/background/ack` answers `persisted`; its body is `{}` / absent
  = everything, `{seq}` = up to that sequence, `{category}` = one pill; a
  `seq` that is not a non-negative integer — string, boolean, `null`, float —
  or a malformed body is **400** `invalid_request` and acknowledges nothing,
  QA 06/07 rework point 8), and at Control Center
  stop; an offset that moves without a new entry is written at most every
  10 s. Lossless: lines re-read after a hard kill are exactly those that
  produced no entry.
- **Catch-up.** Without a file the follower starts at the end of the trace (no
  replay of old days, unchanged). With a file it resumes at the saved offset:
  lines written while the Control Center was down are read (1 MiB per pass).
- **Oversized line** (QA 06/07 rework, point 5). A trace line longer than the
  1 MiB read budget is skipped **whole**, up to its newline, so the cursor
  always rests on a line boundary (`TraceFollower.skipped_lines`, journal
  `background.trace_line_skipped`, warning). While that line is still being
  written, the cursor does not move. Before, the cursor was advanced into the
  middle of the line: the next pass failed the continuity check, re-read the
  trace from 0 (duplicates, the next alert lost) and that bad offset was
  persisted.
- **Rotation / truncation.** The saved `head` is checked once on resume: a
  trace replaced while down (deleted, rotated, truncated and regrown) has
  another first line and is re-read from 0; a trace shorter than the offset or
  gone restarts at 0; the existing continuity check (byte before the offset is
  a newline) still applies. `TraceFollower.resets` counts these restarts.
- **Corrupt file.** Unreadable JSON, wrong version, bad header or offset: the
  file is moved to `background-events.corrupt.json`, the ledger restarts empty
  (follower at the end), and the warning is visible: journal
  `background.store_unreadable` at `error` (Errors badge), `store_warning` in
  the `background` status block (one toast per page) and in
  `GET /api/background` (shown at the top of the popover). Single unreadable
  entries are dropped and counted (`N notification(s) … écartée(s)`); an
  entry whose `seq` repeats an earlier one is loaded once (counted as dropped).
  A failed
  write is `background.store_save_failed` (`error`, once per failure streak).

**`/api/status` → `background`** gains, only when non-empty: `sources`
(`[{board_id, title, counts}]`, unread alerts per source Board, newest first)
and `store_warning`. Events of `GET /api/background` gain `board_id` and
`board_title` (`null` when unknown).

## Accepted V1 limits

1. **Shared global scene.** `scene_ref` points at the one global
   constellation; per-Board scene isolation is deferred
   (`tasks/jarvis-board-session-context-runtime/Issues/per-board-scene-isolation.md`).
2. **CLI sub-agents do not survive a Control Center / Jarvis restart** (they
   are Control Center child processes). They are reported interrupted and
   Board-attributed. Core jobs survive. Survival across a Board switch and a
   new Session is met.
3. **Claude readiness costs ~4 s** on every switch or new Session that has to
   start or resume a CLI (`READY_SETTLE_S`: the real CLI writes nothing before
   its first input). A/B/A on a live CLI does not pay it.
4. **Codex:** never `background_running`; a stale thread id surfaces at the
   first turn, not at activation.
5. **Claude <-> Codex switch** in the settings stops the foreground's previous
   CLI even with sub-agents running.
6. **Archive is one-way** (no unarchive route or tool in V1).
7. **Core's stored binding lifecycle is a snapshot** taken at transitions; the
   pool suspends a background CLI 60 s after its last sub-agent without telling
   Core. `/api/status` `boards.bindings` is the live view.
8. **No cross-Board reasoning.** V1 exposes deterministic Board metadata and,
   by explicit `board_id`, another Board's memory, links and Session history
   (`board_inspect`, `board_memory_*`, `session_get`: *Non-activating
   inspection*); it never loads another Board's conversation. No Galaxy map /
   minimap.
9. **Schemas v8 and v9 are forward-only.** v9 (fixed Board type) is rolled back
   the same way from `jarvis.sqlite3.v8.bak` (*Persistence*).
   **v8:** Once Core has migrated `jarvis.sqlite3` to
   v8, a binary from before `jarvis-board-memory-workspace-inspector` refuses
   the base (`state DB schema 8 is newer than supported 7`, exit 2, base
   untouched). Going back = stop Jarvis, set the base and its `-wal`/`-shm`
   aside, restore `jarvis.sqlite3.v7.bak`
   ([local-data.md](local-data.md), [state-model.md](state-model.md)); what was
   written since (Board-artifact links, `board_kind`, ledger rows) stays in the
   base set aside; `boards/` memory folders stay on disk, unread by the older
   binary.

## End-to-end proof

`tests/integration/test_board_session_e2e.py` (Slice 08, ~25 s, runs by
default): real `JarvisCoreApplication` + `LocalProtocolServer` and real
`ControlCenter.start` on temporary directories, pointed at each other as in
`jarvis/app.py`; `claude` replaced by a real Python process speaking
stream-json (sub-agents, relays, `fail-start`, `fail-resume`, `fail-<task>`
flags). Scenarios: v2 store migration (backup, default Board, adopted voice
conversation, the legacy global mode no longer replayed, idempotent restart); A/B/A binding
reuse, `--resume` of a suspended Board, new Session clean and hydrated from
the Board with its background work still running; inactive-Board completion
and failure as attributed alerts with no speech, surviving a Control Center
restart with re-alignment and a Core restart that resumes the same Session; mode from the Board type on every switch
(Réunion as assistant) and at Core start, a live screen change never kept; MCP tools vs screen routes incl. archive guards; failed
switch rollback and dead-resume fallback. Every scenario ends with the
single-authority timeline check. Real-CLI evidence (real `claude`, isolated
Core + Control Center):
`tasks/jarvis-board-session-context-runtime/slices/08-e2e-rollout/EVIDENCE.md`.

`tests/integration/test_board_workspace_e2e.py`
(`jarvis-board-memory-workspace-inspector` Slice 09, ~40 s, same bench plus
`boards_dir` and `jarvis-workspace` wired as in `jarvis/app.py`; the MCP side
is the real FastMCP server talking HTTP to the real Control Center): v7 → v8
migration of a base made by the v7 code
(`tests/fixtures/sqlite_state/state_v7_real_shaped.sql`: one `.v7.bak`, no
row lost, no backfill, open Session resumed, then normal use and restart);
Board memory, ledger and `last_opened_at` across a Core restart; each turn
carries its own Board's memory, never another's, and the Context does not
follow the Board; every read route and read tool on an old and an archived
Board changes nothing (all tables, bindings, authority, mode, `boards/`, CLI
pool); screen vs MCP parity of results and error codes; path escapes over
HTTP and MCP including a real NTFS junction; archived Board readable
everywhere, writable nowhere. Real-agent evidence (delegated sub-agent on an
archived Board, process-level v7 → v8 migration and rollback):
`tasks/jarvis-board-memory-workspace-inspector/slices/09-e2e-rollout/EVIDENCE.md`.
