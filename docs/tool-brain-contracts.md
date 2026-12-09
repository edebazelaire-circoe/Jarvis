# Tool Brain: runtime contracts and canonical boundaries (Level 3 for sections 8-18, Level 2 audit for 1-7)

Audit of the live contracts a Tool Brain (a dedicated decider of UI-tool calls
and their timing, handoff `jarvis-tool-brain-ui-orchestrator`) must integrate
with. Sections 1 to 7 are the audit written before any Tool Brain code existed
(their frame, "the Tool Brain does not exist yet", is kept as written);
sections 8 to 18 are the behaviour that was built on it. This page names, with `file:line` anchors verified against the code on
branch `task/jarvis-tool-brain-ui-orchestrator`, what already exists, what is
missing, and the names later Slices (S2 to S10) must use.

- Level: **2** for sections 1-7 (dedicated contract, anchors pinned by
  `tests/unit/test_tool_brain_contracts.py`). Section 8 (UI tool choice
  contract, Slice S2) is **Level 3**: implementation
  `jarvis/runtime/tool_brain_choices.py`, conformance
  `tests/unit/test_tool_brain_choices.py`. Section 9 (perception, Slice S3) is
  **Level 3** too: `jarvis/runtime/tool_brain_perception.py`,
  `tests/unit/test_tool_brain_perception.py`. Sections 10 to 12 (speech progress,
  Jarvis UI intent, Jarvis capability awareness, Slice S4) are **Level 3** too:
  `tool_brain_speech.py`, `tool_brain_intents.py`, `tool_brain_brief.py`, domain
  `ui_intent.py`, Core `ui_intents.py`, conformance `test_tool_brain_speech.py`,
  `test_tool_brain_intents.py`, `test_tool_brain_brief.py`. Section 14 (action
  queue and executor, S6) and section 15 (UI capability adapters, browser
  surfaces, S7) are **Level 3**: `tool_brain_queue.py`, `tool_brain_executor.py`,
  `tool_brain_adapters.py`, `jarvis/domain/browser_surface.py`,
  `jarvis/runtime/surface_mcp.py`, prefab `jarvis.browser@1`, conformance
  `test_tool_brain_executor.py`, `test_tool_brain_adapters.py`,
  `test_browser_surface.py`, `test_surface_mcp.py`, `test_prefab_browser_js.py`.
  Section 16 (ownership, autonomy and guardrails, S8) is **Level 3**:
  `tool_brain_ownership.py`, `tool_brain_guardrails.py`, conformance
  `test_tool_brain_ownership.py`, `test_tool_brain_guardrails.py`.
  Section 17 (observability: Tool Brain events and timeline lane, S9) is
  **Level 3**: `tool_brain_events.py`, the actor and types in
  `jarvis/domain/conversation_events.py`, `control_center_timeline.js`,
  conformance `test_tool_brain_events.py`, `test_control_center_timeline_js.py`,
  `test_control_center_timeline_browser.py`.
  Section 18 (end-to-end validation, rollout and public intake, S10) is **Level 3**: `tests/replay/tool_brain_replay.py`,
  `scripts/tool_brain_live_session.py`, `jarvis/runtime/tool_brain_intake.py`, conformance `test_tool_brain_replay.py`,
  `test_tool_brain_intake.py`, `test_tool_brain_evidence_privacy.py`. With S10 the Tool Brain architecture (tool choice
  contract, perception, speech and intents, runtime, queue, adapters, ownership, observability) is stable canonical
  documentation: sections 8 to 18 are Level 3 (section 13, the runtime, included: `tool_brain_runtime.py`,
  `tool_brain_decider.py`, `tool_brain_wiring.py`, `test_tool_brain_runtime.py`, `test_tool_brain_decider.py`,
  `test_tool_brain_wiring.py`), sections 1 to 7 stay the Level 2 audit they were written as (tripwire test).
  The one remaining gap row is non-UI tool delegation (section 18.8), out of scope by design.
- Rule: one canonical owner per mutation or read. A Tool Brain adapter calls
  that owner; it never wraps two diverging paths and never keeps a second copy
  of a truth.
- Line numbers drift; the test pins symbols and behaviour, not lines.

Related contracts: [scene-model.md](scene-model.md),
[prefabs.md](prefabs.md), [boards.md](boards.md),
[conversation-events.md](conversation-events.md),
[mcp/tool-contract.md](mcp/tool-contract.md),
[presentation-mode.md](presentation-mode.md).

## 1. Tool inventory and canonical owners

### 1.1 Scene and window objects (the only "UI mutation" surface that exists)

| Concern | Canonical owner (single) | Anchor |
|---|---|---|
| Truth + reducer | pure `apply_scene_command(snapshot, command) -> SceneUpdate` | `jarvis/domain/scene.py:1488` |
| Authority matrix | `ALLOWED_SCENE_OPS[SceneActor] -> frozenset[SceneOp]`; `runtime` has 5 ops, `brain` and `user` have all | `jarvis/domain/scene.py:304` |
| Command / ops / actors | `SceneCommand` :1080, `SceneOp` :248, `SceneActor` :240 (`runtime` / `brain` / `user`) | `jarvis/domain/scene.py` |
| Storage + serialization | `SceneService.apply(command)` :333 and `apply_if(plan)` :346 (plan evaluated **under the lock** on the current snapshot: the only atomic read-then-write primitive) | `jarvis/core/scene_service.py` |
| Reads | `SceneService.snapshot()` :516, `patches_since(revision, scene_id=)` :519, `wait_for_revision(after, timeout_s=)` :535 | `jarvis/core/scene_service.py` |
| Wire (Core) | `GET /v1/scene/snapshot`, `GET /v1/scene/patches` (long-poll), `POST /v1/scene/commands` | `jarvis/protocol/server.py:222-224` |
| Brain-facing MCP | server `jarvis-display` (`SERVER_NAME`, `jarvis/runtime/display_mcp.py:138`), backend class `SceneDisplayTools` :737, transport `SceneTransport` / `CoreSceneTransport` | `jarvis/runtime/scene_view.py:153,186` |

`jarvis-display` tools (all verified `async def` in `display_mcp.py`):

| Kind | Tools (registration order) |
|---|---|
| Read (side effect `read`) | `scene_inspect` :2524, `scene_query` :2543, `scene_get` :2579, `scene_capture` :2787, `prefab_search` :2794, `prefab_get` :2804, `prefab_validate` :2813, `prefab_events` :2837 |
| Reversible write | `scene_create_object` :2596, `scene_update_object` :2633, `scene_update_many` :2669, `scene_move` :2695, `scene_pin` :2728, `scene_link` :2740, `scene_unlink` :2752, `scene_add_artifact` :2768 |
| Destructive | `scene_archive` :2714 (definitive; the id is tombstoned) |
| Prefab library (not scene UI) | `prefab_save` :2818, `prefab_edit_base` :2826 |

Facts that bind the Tool Brain:

- **One tool call = one `SceneCommand` = at most one revision.** Selection
  tools (`*_selection`, `jarvis/domain/scene_batch.py`) are all-or-nothing.
  Schemas are `additionalProperties: false` (`StrictDisplayMCP`, :2381).
- **The brain already has the user's authority** (`ALLOWED_SCENE_OPS`
  comment, `scene.py:293`). What stays refused is a truth of another layer
  (`runtime` execution fields, runtime-owned relations, resolver placement).
  So authority matrices need no change for a Tool Brain acting as `brain`.
- **The Tool Brain must act as `SceneActor.BRAIN`** (the Core HTTP route only
  accepts `brain` and `user`; `runtime` is 403, and the Control Center proxy
  forces `user`; `docs/scene-model.md` › *Actors over HTTP*). The actor is
  declared, not authenticated.
- **No focus operation exists** in the reducer (`docs/prefabs.md`:315 "Focus
  has no op"). "Focus a window" is today a browser-side gesture only
  (`onFocusIn`, `docs/prefabs.md`:381), not a runtime command.
- Everything the user sees in the scene is a **Jarvis scene object**: kinds
  `agent`, `job`, `artifact`, `attention`, `window`, `group`
  (`SceneObjectKind` :145); representations `point`, `capsule`, `window`
  (`Representation` :191); visibility `visible` / `hidden` (`Visibility`
  :199); disposition `active` / `archived` (`Disposition` :206).

### 1.2 Boards and Sessions

| Concern | Canonical owner | Anchor |
|---|---|---|
| Board / Session domain | `Board`, `JarvisSession`, `BoardConversationBinding`, `SceneRef` | `jarvis/domain/workspace_board.py:347,452,524,317` |
| Switch | `BoardService.switch(board_id, *, origin=)` (under `SpeechAuthority.lock`, 7-step transaction with rollback) | `jarvis/core/board_service.py:490`, `_switch_locked` :502 |
| New Session | `SessionManager.start_new_session(...)` | `jarvis/core/session_manager.py:434` |
| Reads | `BoardService.list/get/get_active/active_board_id`, `SessionManager.current/get/history` | `board_service.py:329-344`, `session_manager.py:398-425` |
| Brain-facing MCP | `jarvis-workspace`: `board_list/get/get_active/create/update/archive/switch`, `session_current/new/list/get`, `board_inspect`, memory and artifact tools | `jarvis/runtime/workspace_mcp.py:488-673` (`board_switch` :555, `session_new` :571) |
| Brain-origin switch semantics | `ORIGINS = {"user", "brain"}` (`board_routes.py:77`, never relayed to Core); with `origin: brain` **and** an agent turn in flight (`_ask_in_flight`, :184) the route answers `scheduled` (HTTP 202) and runs at turn end; with no turn in flight it runs at once; a second call replaces the first | `jarvis/runtime/board_routes.py:29-38,180-189`, `jarvis/runtime/workspace_boards.py:283-312`, `docs/boards.md` › *Switch* |
| Outcome events | Core bus `board.switched`, `board.voice_binding.changed` | `jarvis/core/speech_authority.py:31-32` |

Facts that bind the Tool Brain:

- A Tool Brain "switch Board" capability **is** `BoardService.switch`
  (via the same Core route `/api/boards/switch` or `workspace_boards`). Do not
  build a second Board state machine (decision D16).
- The deferral protects a brain turn from losing the floor under its feet. A
  Tool Brain call is not a brain tool call: S6/S7 must choose between
  `origin: "brain"` (deferred while a turn is in flight, so a mid-answer
  switch waits for the answer to be said) and `origin: "user"` (immediate, the
  floor moves at once). See gap G6. Either way the switch moves the speech
  binding (`SpeechAuthority`), which is exactly what the action queue must
  invalidate on.
- **The scene is global in V1.** `scene_ref.kind` is only `global`
  (`SceneRefKind` :223); `SceneRef.revision_at_leave` is informational. A Board
  switch does **not** change the scene objects. So "visible objects of the active
  Board" does not exist as a scene filter today (Issue
  `jarvis-board-session-context-runtime/Issues/per-board-scene-isolation.md`
  per `docs/boards.md`:1794).

### 1.3 Browser, window and process control

> **Update (S7, section 15): browser navigation now exists** as presentation
> verbs on scene windows (`jarvis-surface`, prefab `jarvis.browser`). The audit
> below is the state before S7 and stays as the reason the design reuses the
> scene window instead of adding a window system.

Verified by search of `jarvis/` before S7:

- No tool opens a URL, focuses, scrolls, goes back or forward, or zooms any
  browser or window surface. The only `webbrowser.open` is the one-shot launch
  of the Control Center page (`jarvis/app.py:1565`).
- A scene "window" is a Jarvis scene object (kind `window`, optional
  `payload.prefab`), not an OS or browser window. Prefab windows report
  `notify` events to the brain through `prefab_events`
  (`BrainContext.prefab_events`, `jarvis/domain/brain_context.py:1036`).
- Process, agent and job state are **read-only projections** into the scene
  (`exec_state`, `work_ref`; written by `runtime` only; `EXECUTION_FIELDS`
  `scene.py:313`). No UI tool starts, stops or focuses a process. Work
  cancellation is a separate Core route (`POST /v1/work/cancel`,
  `SceneTransport.work_cancel`).

**State of the contract before S7: browser navigation did not exist.** Anything
in the handoff phrased as "open/focus URL, scroll, back/forward, zoom" was new
surface (Slice 07b), not an adapter over an existing one: closed by section 15.

## 2. IDs and revision semantics

| Entity | Identity | Revision / version | Optimistic check available today |
|---|---|---|---|
| Scene | `SceneSnapshot.scene_id` (stable across restarts), plus `SceneService.epoch` :214, new at every Core `start()` | `SceneSnapshot.revision` (0 to 2^63-1, +1 per applied command; patch `revision = previous + 1`, `scene.py:1318`) | Cache key is `(scene_id, epoch, revision)`. Per-command precondition only through `apply_if(plan)` (plan sees the current snapshot under the lock) |
| Scene object | `object_id`: runtime stars `<source>:<external_id>` or hashed form (always contain `:`); brain objects `brain-<kind>-<uuid4 hex 12>` (`display_mcp.py:882,1303`); relations `brain-<relation kind>-<sha256[:16]>` (:1767); reserved forms refused for `brain`/`user` by `is_runtime_reserved_id` (`scene.py:1541`) | **No per-object revision.** Only the scene revision moves | A tombstone (`archived_ids`) makes any later command on an archived id `invalid / object_archived`: ids are never reused |
| Prefab | `prefab_id` (`jarvis.*` = base, protected) | integer `version`, instance pins a version (`scene_create_object prefab.version`) | `prefab.latest_version` in `scene_get` |
| Board | `board_id`: `"default"` or `board_` + opaque (`workspace_board._check_board_id`, `DEFAULT_BOARD_ID` :50, `BOARD_ID_PREFIX` :52) | **No revision**; `updated_at` and `last_opened_at` only | `SessionView`/`active_board_id` re-read; switch re-validates (archived, already active) inside the lock |
| Session | `jarvis_session_id`: `jsess_` + opaque (`SESSION_ID_PREFIX` :53) | none; `status` open/closed | `start_new_session(expected_session_id=...)` is the compare-and-swap |
| Conversation binding | `(jarvis_session_id, board_id) -> conversation_id`; the conversation id is what every event, turn and speech carries | none | n/a |
| Brain turn | `turn_id = "brain-turn-" + sha256(conversation_id, correlation_id)` (`domain/voice_admission.py:28`; `core/voice_admission.py:119`) | `BrainTurnAcceptance.revision` (working-state revision) | dedup by `correlation_id` |
| Browser / window surface | **none** | **none** | **none** |

Consequences for later Slices:

- A Tool Brain "object revision" precondition cannot be an object revision.
  Use the **scene revision + epoch** observed by the snapshot, and rely on the
  reducer's existing invalid results (`unknown_object`, `object_archived`,
  `unplaced`, ...) for object-level staleness. If a finer precondition is ever
  needed, it is a *domain* change (S6 decision), never a Tool Brain side table.
- The cheapest correct revalidation is **`SceneService.apply_if(plan)`**
  (plan built from the live snapshot, no await between check and write).
- `board_id` has no revision: Board staleness is "active Board changed", i.e.
  compare `active_board_id` (and the `board.switched` event) to the snapshot.

## 3. Speech, chunks, progress, interruption

### 3.1 What exists

Generation is not streamed: a brain answer reaches the mouth as a **whole**
`SpeechRequest` (`jarvis/domain/v2.py:452`: `id`, `correlation_id`, `work_id`,
`source: SpeechSource`, `outcome_id`, `chunks: tuple[SpeechTextSpan]`). So "the
future of the response" is real and known: the pending chunks of an already
generated text (decision D06 holds).

| Layer | Representation | Anchor |
|---|---|---|
| Provenance | `SpeechSource(turn_id, correlation_id, intent_id, intent_epoch, dependencies)`; `source.correlation_id == request.correlation_id` is validated | `jarvis/domain/speech_presentation.py:48`, `v2.py:~490` |
| Spans | `semantic_text_spans(text)`: explicit paragraph boundaries only, <= `MAX_SPEECH_CHUNKS` (16), contiguous exact ranges of the original text | `speech_presentation.py:127` |
| Merge (surface without output final, GPT-Live) | `single_output_spans` | `:143` |
| **Chunk id (deterministic)** | `presentation_chunk_ids(speech, spans)`: one span keeps the request id; several get `uuid5(NAMESPACE_URL, f"jarvis-speech:{speech}:{index}:{start}:{end}")`. Shared by the mouth (plays) and Core (reads dispatch proof in the voice ledger) | `speech_presentation.py:159`; users `core/brain_service.py:1357`, `runtime/speech_scheduler.py:2459` |
| Chunk object | `SpeechChunk(chain_id, index, count, span)`; `chain_id` = original request id | `speech_presentation.py:110`, built at `speech_scheduler.py:2464` |
| Chunk lifecycle | `SpeechCandidateStatus` (`eligible`, `selected`, `started`, `deferred`, `superseded`, `expired`, `completed`, `interrupted`, `unconfirmed`) held in `SpeechScheduler._candidates: {chunk_id: _Candidate(request, status, reason, chunk)}` | `speech_presentation.py:95`; `speech_scheduler.py:246` |
| Playout | `_ActiveSpeech` (`played_ms`, `interrupted`, `completion_basis`, ...) for the one speech playing | `speech_scheduler.py:206` |
| Heard evidence (Core) | `VoiceSpeechRecord` (`state: VoiceSpeechState`, `playback_status`, `played_ms`, `received_audio_ms`, `confirmed_text`), keyed by `VoiceCorrelation.speech_id` (= chunk id) | `jarvis/domain/voice_state.py:119`; `core/voice_ledger.py` |
| Heard text | **estimate only**: `estimate_heard_text(text, played_ms, total_ms)` is proportional, cut back to a whole word; no provider word alignment | `jarvis/domain/brain_context.py:372` |
| Diagnostic dump | `SpeechScheduler.presentation_snapshot()` -> `{source_complete, current_source, candidates[{status, reason, chunk{chain_id,index,count,span}, age_ms, ...}]}`. **No caller in `jarvis/`** (verified): it is a method awaiting a consumer, text excluded | `speech_scheduler.py:1882` |

Granularity of "progress": **chunk (paragraph) level**, plus `played_ms` for the
chunk being played; inside a chunk only a proportional estimate. There is no
`speech.chunk_progress` event and no per-word event today.

### 3.2 Interruption

1. The bridge stops playback and calls `SpeechScheduler.note_floor_taken("speaking" | "thinking")`
   (journal `voice.floor_taken`, event `mouth.floor.taken`) then
   `note_interruption(PlaybackCursor)` (`speech_scheduler.py:1364`): the active
   speech is marked `interrupted`, its chain is **blocked** (`_blocked_chains`),
   the rest of the queue is frozen until the new turn's addressing decision
   (`mouth.floor.released`, reason `addressed` / `noise` / `unaddressed` /
   `rejected` / timeouts).
2. Events: close `mouth.speech.interrupted` (public, `played_ms` attribute) for
   the interrupted chunk; later chunks of the chain end as `superseded` /
   `expired` / diagnostic closes (never played, text withheld).
3. Brain feedback: `BrainSpeechInterruption(text, heard_text, played_ms,
   total_ms)` through `BrainContext.interruptions`
   (`jarvis/domain/brain_context.py:395,1028`), built from
   `VoiceLedger.interrupted_speeches` (`core/voice_ledger.py:~200`).

A Tool Brain therefore receives interruption as `mouth.floor.taken` +
`mouth.speech.interrupted` (bus/log) and must treat all pending actions
triggered by chunks of that chain as obsolete (cancel or supersede).

## 4. Event and correlation ID mapping

Canonical store: `jarvis/domain/conversation_events.py` (schema v1), details in
[conversation-events.md](conversation-events.md). Mapping that the Tool Brain
timeline must join on (`TRACE_JOIN_FIELDS` :431):

```text
User      user.transcript.accepted    correlation_id C, turn_id T = "brain-turn-"+h(conv, C)     (producer core.voice_admission)
Brain     brain.turn.accepted         correlation_id C, turn_id T                                 (core.brain_service)
          brain.speech.requested      correlation_id C, speech_id R (request id, source_ids (R,)) (core.brain_service)
          brain.message.published     correlation_id C, outcome_id O
          brain.work.*                correlation_id C, work_id W (span_id = W)
Mouth     mouth.speech.queued/held    correlation_id C, speech_id = chunk id K                    (voice.speech_scheduler)
          mouth.speech.started        span_id = speech_id = K; parent_event_id = id(brain.speech.requested, source_ids (R,))
          mouth.speech.completed | interrupted | superseded | expired | failed | unconfirmed   (close of the same span K)
          mouth.floor.taken/released  correlation_id (of the interrupting/decided turn), attributes.while, source id floor_id
          mouth.reflex.started        correlation_id C, source_ids (C, output_id)
Subagent  subagent.started/...        task_id, span_id = task_id
Tool      tool.call.started/finished  span_id = call_id (realtime model tool calls only)
```

- **Joins**: `C` links User -> Brain -> every chunk. `parent_event_id` links
  each Mouth chunk to its `brain.speech.requested`. `K` (chunk id) is a pure
  function of `R` and the spans (section 3.1), so a Tool Brain can compute the
  chunk ids of a not-yet-spoken answer. A one-paragraph answer has `K == R`.
- **Event id** is `cev-` + sha256 of
  `["conversation-event", producer, event_type, conversation_id, *source_ids]`
  (`derive_conversation_event_id` :606): `producer` is part of the identity,
  so one producer per fact.
- **Producers**: Core emitter `jarvis/core/conversation_event_emitter.py:199`
  (`core.*` producers, not ingestable); out-of-process forwarder
  `jarvis/runtime/conversation_event_forwarder.py:188` (producers
  `voice.speech_scheduler`, `voice.realtime_audio`, `control_center.agent_tasks`
  :70-72). Ingestion (`jarvis/domain/conversation_event_ingest.py:59`) **refuses
  by denylist**: actors `user`/`brain` and producer `core`/`core.*` are
  Core-owned. There is **no producer allowlist** (this corrects an assumption
  in the readiness note: a new actor with a non-`core` producer is ingestable
  without any registry change).
- Instrumentation never changes behaviour (`record()` returns `None` on any
  invalid fact, counters only).
- **Timeline UI**: four hard-coded lanes (`LANES`,
  `jarvis/runtime/control_center_timeline.js:213`: `user`, `mouth`, `brain`,
  `subagent`). `laneOf` (:223) sends an unknown actor (`tool`, `system`) to
  `mouth` if the producer starts with `voice.`, else to `brain`. A new actor
  would silently land in the Brain lane until `laneOf`, `LANES`, the JS `SPECS`
  mirror (checked by `tests/unit/test_control_center_timeline_js.py`), CSS and
  docs are updated together.
- **Storage**: `actor` and `event_type` are plain TEXT, no CHECK
  (`docs/conversation-events.md` › *Schema*): a new actor or type needs **no
  SQLite migration**. A new envelope id column (an `action_id` correlation
  field) would need one, and would break the "span_id = natural id" pattern the
  `tool.call.*` events already use. Avoid it (see 6.3). Caveat: rows with an
  unknown `event_type` are *undecodable* for an older reader (skipped and
  counted, never returned): rollbacks lose Tool Brain rows from view.
- **Redaction**: attributes outside `ATTRIBUTE_KEYS` (:233) are rejected;
  forbidden name segments include `reasoning`, `thinking`, `prompt`,
  `arguments`, `args`, `token` (:246-254). Tool arguments and model reasoning
  therefore can never be stored in an event; `arguments_redacted: true` is the
  existing way to say "arguments exist".

## 5. MCP catalog and tool metadata

| Concern | Canonical owner | Anchor |
|---|---|---|
| Per-tool metadata (the **only copy**) | `ToolMeta(label, side_effect, idempotent, atomicity, output_format, parameter_rules, output_notes, deprecation)` inside `ServerMeta.tools` | `jarvis/runtime/mcp_tool_meta.py:71,83`; `DISPLAY` :103; `SERVERS` :436 |
| Side-effect classes | `SideEffect = Literal["read", "write", "destructive"]` | `mcp_tool_meta.py:29` |
| Annotations | `tool_annotations(server, name)` / `annotation_hints` derive MCP hints from the class | `:454-474` |
| Introspection of the **real** FastMCP servers (inert backend, nothing invoked) | `build_introspection_server(server)` :67, `describe_tool` :223, `build_catalog()` :256 | `jarvis/runtime/mcp_catalog.py` |
| Descriptor fields | `name, server, qualified_name (mcp__<server>__<tool>), category, label, summary, description, input_schema, parameters, parameter_rules, output, side_effect, idempotent, atomicity, annotations, deprecation, context_bytes` | `mcp_catalog.py:223` |
| Surfaced to humans | Control Center MCP inspector (`/api/mcp*`), contract `docs/mcp/tool-contract.md` | |
| Per-turn dynamic data the brain gets | `BrainContext` blocks (`board`, `session_context`, `prefab_events`, `presentation`, `interruptions`, `pending_replies`) and read tools (`scene_inspect`, `settings_describe` option lists) | `jarvis/domain/brain_context.py:1016` |

Facts that bind S2:

- Servers are **built once per brain launch**: enums and descriptions in a
  brain's tool schemas are frozen for the process. There is no per-turn
  "valid choices" injection. The main brain's frozen behaviour must not change.
- A Tool Brain is its *own caller*, so it can receive a **per-decision
  projection** of the same descriptors (`describe_tool` output) with a runtime
  `choices` block computed from authoritative state at snapshot time. The
  projection reads `ToolMeta` / `build_catalog`; it must not introduce a
  Tool-Brain-only registry (D13, D20).
- `ToolMeta` has no notion of "UI surface", "reversible UI" vs "destructive",
  "needs preconditions" or "choice provider". `side_effect: write` covers both
  `scene_move` (reversible) and `prefab_save` (library write). S2 extends
  `ToolMeta` (single copy) rather than adding a parallel table; the parity test
  `tests/unit/test_mcp_catalog.py` guards registration order.

## 6. Gap report: what S2..S10 create versus reuse

### 6.1 Reuse as is (do not rebuild)

| Need | Reuse |
|---|---|
| Scene mutation, authority, atomicity | `apply_scene_command`, `SceneService.apply/apply_if`, `jarvis-display` tools, actor `brain` |
| Scene reads and change feed | `SceneService.snapshot/patches_since/wait_for_revision`, `/v1/scene/*` |
| Board switch / Session new | `BoardService.switch`, `SessionManager.start_new_session`, `jarvis-workspace` `board_*`/`session_*` |
| Chunk identity | `presentation_chunk_ids`, `SpeechChunk`, `SpeechSource` |
| Heard evidence | `VoiceSpeechRecord`, `PlaybackCursor`, `BrainSpeechInterruption` |
| Event store and timeline | `ConversationEventType` + `_SPECS`, emitter / forwarder, `/v1/conversation-events*`, `control_center_timeline.js` |
| Tool metadata and introspection | `mcp_tool_meta.py`, `mcp_catalog.py` |
| Display seam (Presentation mode) | `PresentationDisplaySink` (`jarvis/core/presentation_display.py:67`), swap point `jarvis/runtime/presentation_runtime.py:~1762` (`DirectSceneDisplaySink`, `presentation_display_sink.py:37`) |

### 6.2 Gaps (each with the Slice that must close it)

| # | Gap (verified absent) | Closed by | Naming / decision |
|---|---|---|---|
| G1 | **Closed by S7 (section 15).** Browser / window navigation primitives (open or focus URL, scroll, back/forward, zoom), focus op, browser-surface ids | S7 (07b) | New display-surface verbs behind one owner; never in `jarvis-display` scene ops without a domain decision. Names: `surface_open`, `surface_focus`, `surface_scroll`, `surface_history`, `surface_zoom`; ids `surf_<opaque>` |
| G2 | **Closed by S2 (section 8).** Dynamic choices (`choice_provider`) and Tool-Brain projection of the catalog | S2 | Extend `ToolMeta` with `ui_surface`, `reversibility` (`reversible` / `irreversible`), `preconditions`, `choice_providers`; projection function next to `describe_tool` |
| G3 | Per-object revision | decided (agent 0): **not added** | use scene `(scene_id, epoch, revision)` + `apply_if` + reducer refusals |
| G4 | **Closed by S3 (section 9).** Perception snapshot (compact, board-scoped) | S3 | Pure projection over `SceneSnapshot` + `SessionView` + speech projection. Scene is global: Board-scoping is a presentation filter, say so |
| G5 | **Closed by S4 (section 10).** Speech progress projection: no `chunk_progress` event, no consumer of `presentation_snapshot()`, no word alignment | S4 | A read-only `SpeechProgress` projection (chunk level + `played_ms`, proportional inside a chunk). Do **not** add a second truth or per-word events. If an event is unavoidable, extend `mouth.speech.*` attributes |
| G6 | Board switch `origin` for a Tool Brain call | decided (agent 0): `origin: "brain"` | `ORIGINS` is closed to `user`/`brain`. Use `origin: "brain"` (inherits the turn-end deferral, safest while Jarvis speaks). Adding an origin token is a `board_routes.py` change and needs a decision |
| G7 | **Closed by S4 (section 11).** Jarvis to Tool Brain intent channel | S4 | Event `brain.ui_intent.published` (instant, diagnostic, Core-owned), correlation `C`, speech `R` optional; produced from a **typed** brain tool (non-prose, D05). Speech planning needs no new event: `brain.speech.requested` already carries the full generated text and `R` |
| G8 (closed S5, section 13) | Decision port, deterministic decider | S5 | `ToolBrainDecider` port (provider-neutral), fake decider; real adapter reuses `cli_catalog`/`model_catalog`. No API-model brain exists |
| G9 | Action queue with speech/event triggers, revalidation, replan | S6 | Ephemeral queue, invalidated on Board/Session authority change; trigger vocabulary = chunk id `K`, event type, `correlation_id`; revalidate via `apply_if` |
| G10 (closed S9, section 17) | Tool Brain lane in the timeline | S9 | New actor, event types, `laneOf` + `LANES` + CSS + JS `SPECS` + docs, in one change |
| G11 | Ownership guardrails (shadow vs live, destructive tools) | S8 | Mode default `shadow`; mechanical guard on `side_effect == destructive` / `reversibility != reversible` |
| G12 | Public intake for Presentation S08 | S10 | Document at Level 3: Tool Brain intake replaces `DirectSceneDisplaySink` at the swap point; `PresentationOutputIntent` only gets additive fields |

### 6.3 Canonical names (proposal; locked by S9, see section 17 for what was kept and what changed)

Convention verified in the registry: `ConversationEventType.value =
"<actor>.<noun>.<verb>"` (or `"<actor>.<verb>"`, e.g. `subagent.started`) where
`<actor>` equals the `ConversationActor` value;
verbs are past participles for facts (`accepted`, `published`, `requested`,
`started`, `completed`, `interrupted`), `*.started` / `*.completed|failed` for
spans, `snake_case` nouns. Adding a type is a contract change: enum,
`_SPECS`, `conversation-events.md` table and tests together.

Actor: `ConversationActor.TOOL_BRAIN = "tool_brain"`. Not `TOOL`: `tool` means
"a tool call made by the realtime model" (`tool.call.*`), a different producer
and lane.

| Proposed event type | Shape | Visibility | Required ids | Notes |
|---|---|---|---|---|
| `tool_brain.wake.requested` | instant | diagnostic | `correlation_id` optional | attributes `reason` (wake class), `source` (`event` / `tick`) |
| `tool_brain.snapshot.captured` | instant | diagnostic | | `revision` = scene revision seen |
| `tool_brain.decision.made` | instant | diagnostic | | `status`, `model`, `tokens`, `duration_ms`; no content |
| `tool_brain.inspect.requested` | instant | diagnostic | | `tool_name` |
| `tool_brain.action.queued` / `.cancelled` / `.rescheduled` | instant | diagnostic | | `priority`, `reason`; the action id is the `source_ids` entry and not an envelope field |
| `tool_brain.action.invalidated` | instant | diagnostic | | `code` = reducer refusal (`unknown_object`, `object_archived`, stale revision ...) |
| `tool_brain.action.started` | span open | diagnostic | | `span_id` = action id (like `tool.call.*`), `tool_name`, `arguments_redacted: true` |
| `tool_brain.action.completed` / `.failed` | span close | diagnostic | | `revision` = resulting scene revision, `code`, `error_class` |
| `tool_brain.replan.requested` | instant | diagnostic | | `reason` |
| `brain.ui_intent.published` | instant | diagnostic | `correlation_id` | actor `brain` (Core-owned); `kind` attribute |

Rules for these:

- `content` forbidden everywhere on `tool_brain.*` (reasoning and arguments must
  not leak; `reasoning`/`arguments` segments are already forbidden keys). A
  bounded human summary, if wanted, is a deliberate S9 decision.
- Reuse existing allowlisted attributes (`reason`, `code`, `status`, `kind`,
  `source`, `priority`, `revision`, `model`, `tokens`, `tool_name`,
  `duration_ms`, `arguments_redacted`, `error_class`) before adding any
  (`ATTRIBUTE_KEYS`, one more reviewed key at most per need).
- Producer id: if the Tool Brain runs inside Core, `core.tool_brain` through the
  Core emitter; if out of process, `tool_brain.runtime` through the forwarder
  (ingestable). Pick once: the producer is part of `event_id`.
- Do not invent `speech.chunk_started` / `speech.chunk_completed` /
  `speech.interrupted`: they already exist as `mouth.speech.started` /
  `mouth.speech.completed` / `mouth.speech.interrupted` (+ `mouth.floor.taken`),
  keyed by the chunk id. Only `speech.chunk_progress` has no counterpart (G5).

Non-event names: `ToolBrainDecider` (port), `ToolBrainAction` (queue record),
`SpeechProgress` (projection), `UiPerception` (snapshot). Use `ui` in prose
(user-visible surface), never "browser" for scene windows.

### 6.4 Cross-task dependencies (all merged in `main`)

`jarvis-scene-window-prefab-foundation` (prefab and window contract),
`jarvis-board-session-context-runtime`, `jarvis-mcp-semantic-batch-inspector`,
`jarvis-conversation-observability-timeline`,
`jarvis-session-context-recording-runtime`, and
`jarvis-presentation-interaction-mode` (its Slice 08 display sink is deferred
until this task's intake exists: gap G12). No blocking ambiguity remains; the
decisions needing a human are G3 (per-object revision) and G6 (switch origin),
both with a stated default.

## 7. Conformance

`tests/unit/test_tool_brain_contracts.py` pins: symbol existence (section 1 to
5 anchors), `ALLOWED_SCENE_OPS` shape, `SceneObjectKind`, `ConversationEventType`
registry invariants (actor prefix, one spec per type, span openers), the absence
of any browser-navigation tool in `jarvis-display` metadata, deterministic
chunk ids, and a User -> Brain -> Mouth correlation fixture. When a Slice
creates something listed as a gap, it updates this page and the matching test
in the same change.

## 8. UI tool choice contract (Slice S2, Level 3)

Goal: the Tool Brain builds a valid UI call **without inventing an identifier**.
It picks from values the runtime derived from authoritative state a moment ago,
and the same validator can refuse the call at mutation time.

### 8.1 What lives where (no second registry)

| Piece | Owner |
|---|---|
| Per-tool UI facts: `ui_surface` (`scene` / `board` / `browser`), `reversibility` (`reversible` / `irreversible`, writes only), `preconditions` (codes), `choice_providers` (parameter -> provider id) | `ToolMeta` in `jarvis/runtime/mcp_tool_meta.py` (the one copy). Vocabularies `CHOICE_PROVIDERS` and `UI_PRECONDITIONS` live next to it |
| Descriptor field `ui` (`null` for non-UI and external tools) | `mcp_catalog.describe_tool` via `ui_projection` |
| Provider implementations, state read, validator, manifest | `jarvis/runtime/tool_brain_choices.py` |

`reversibility` refines `side_effect`, it does not replace it. Mechanical
guardrails (S8) key on `side_effect == "destructive"` **or**
`reversibility == "irreversible"`. Tagged tools (V1): the 13 `scene_*` tools of
`jarvis-display` (`scene_archive` is `irreversible`) and `board_list`,
`board_get`, `board_get_active`, `board_switch` (`reversible`). Prefab library,
settings, memory, `session_*`, `board_create/update/archive` are **not** UI
tools here (`ui = null`); promoting one is a `ToolMeta` change plus a provider
when it takes an id. Browser primitives (G1, S7): the five `surface_*` tools of
`jarvis-surface` (`ui_surface = "browser"`, all `reversible`), section 15.

### 8.2 Choice providers

`ChoiceProvider(provider_id, list_choices(UiState), refusal(UiState, value))`.
A `Choice` is `value` (stable id, drives execution), `label` (<= 60 chars, one
line, never an authority) and `meta` (compact typed facts). One implementation
per `CHOICE_PROVIDERS` id (`PROVIDERS`, tested):

| Provider | Legal values now | Meta | Refusal code when absent |
|---|---|---|---|
| `scene.object` | active scene objects (visible first, then by id) | `kind, category, representation, visibility, exec_state, pinned, placed` | `object_archived` (tombstoned) else `unknown_object` |
| `scene.relation` | relations the brain may unlink (not `is_runtime_owned_relation`) | `kind, from_id, to_id` | `runtime_owned` else `unknown_relation` |
| `board.switchable` | non-archived Boards, current one marked | `status, active, board_kind` | `board_archived` else `board_not_found` |
| `board.readable` | every Board, archived included | same | `board_not_found` |
| `surface.browser` (S7) | open browser surfaces (`jarvis.browser` windows), by `surf_<opaque>` | `url, host, position, pages, zoom, scroll, visible, can_back, can_forward` | `unknown_surface` |

Codes are the owners' own (`SceneRefusal`, `BoardErrorCode`), so a Tool Brain
refusal and a reducer or service refusal read the same. One deliberate
strictness: `scene_unlink` of a non-existent id is a `duplicate` no-op in the
reducer; the validator refuses it (`unknown_relation`) because the Tool Brain
must not fabricate ids.

### 8.3 Authoritative state and freshness

`read_ui_state(scene, boards) -> UiState` reads `SceneService.snapshot()` and
`epoch`, `BoardService.list(include_archived=True)` and `active_board_id()`. A
scene that is not served gives `scene=None` (validator code
`scene_unavailable`); any other failure propagates (a guessed state would be a
fabricated id). `UiState.ref() -> StateRef(scene_id, epoch, revision,
active_board_id)` is what a decider keeps from its snapshot. Per the G3
decision there is **no per-object revision**:

- other `scene_id` / `epoch` -> `stale_scene_epoch`; other `active_board_id` on
  a Board tool -> `stale_active_board`;
- an older scene `revision` is **not** a refusal (ids are stable and never
  reused): it is reported as `Validation.revision_drift`; object-level
  staleness is the reducer's job (`unknown_object`, `object_archived`, ...);
- the atomic read-then-write stays `SceneService.apply_if(plan)` (section 2);
  the validator is a cheap pre-check, not a lock.

### 8.4 Validator

`validate_call(server, tool, arguments, state, *, observed=None) ->
Validation(refusals, revision_drift)`, pure. Order: unknown tool
(`unknown_tool`), non-UI tool (`not_ui_tool`), unserved scene, `observed`
freshness, then every parameter with a provider: **each** value (a list is
checked element by element, all failures reported) must be in the **full**
legal list, not only the advertised page. Absent optional parameters are not
checked (the schema decides). Same code for the Tool Brain and any Python
caller. The main brain's MCP servers are frozen per launch and are **not**
wired to it (their behaviour is unchanged); S6 calls it right before
`apply_if`. Read tools are validated too (a Tool Brain must not read ids it
invented), although the MCP read itself answers `not_found`.

### 8.5 Manifest

`build_manifest(catalog, state, *, include_surfaces=None, include_tools=None)`
(pure) and `await tool_brain_manifest(scene, boards, ...)` (reads state and the
cached catalog). Shape: `schema: "tool_brain.manifest/1"`, `state` (the
`StateRef`), `precondition_rules` (code -> rule, said once), `choices`
(provider id -> `{total, truncated, items[<= 48], unavailable?}`, said once per
provider) and `tools[]` = `name, server, label, summary (<= 140), surface,
side_effect, reversibility, idempotent, atomicity, preconditions[],
parameter_rules[], parameters[]`. Each parameter has a `mode`:

- `provider`: value taken from `choices[choices_ref]`;
- `enum`: closed list in the schema (`constraints.enum`);
- `bounded`: boolean or numeric range (`constraints`);
- `free_form`: the only case where the model writes the value (titles,
  summaries, `select` filters, new ids). Kept minimal: no `*_id` / `*_ids`
  parameter is free-form, except `scene_link.relation_id` (a **new** optional
  id, derived when absent). Free-form values are bounded by the advertised
  schema only.

Parameter descriptions are cut to 100 chars. The full 22-tool manifest (S7 added the five
`surface_*` tools) is about 30 KB for a 4-object scene (roughly 8k tokens): use `include_surfaces` /
`include_tools` for a targeted wake (the runtime does it since S10: executable and usable tools only, 18.3). The cap of 48 only limits what is
*advertised*; a decider narrows with the `scene_query` read tool, and the
validator always sees the full list.

### 8.6 Trace evidence

`agent-trace-analysis` was mandatory for this Slice with no model in the loop: the evidence is the deterministic
manifest and verdict fixtures in `tests/unit/test_tool_brain_choices.py` (size budget, refusal codes, no content). The real-model
traces were recorded in S10 (section 18, `evidence/trace-analysis.md`); they led to the scoped manifest (18.3).

## 9. Perception and world model (Slice S3, Level 3)

Goal: a decider understands what the user sees from a **bounded** snapshot and
zooms on one stable id with targeted reads, without full-state dumping.
Perception is a **projection**: no state, no write, no second source of truth.
Everything comes from the S2 `UiState` (`read_ui_state` over `SceneService` and
`BoardService`). Module `jarvis/runtime/tool_brain_perception.py`.

### 9.1 Snapshot (`tool_brain.perception/1`)

`build_perception(state, *, speech=None, queue=None, max_bytes=8192) ->
UiPerception` (pure) and `await perceive(scene, boards, ...)` (reads owners).
Keys: `schema`, `state` (the S2 `StateRef`: scene id, epoch, revision, active
Board; no per-object revision, G3), `board` (`active`, up to 8 active Boards,
active first, `more`, `archived`, `scene_scope: "global"`: the scene is global
in V1, so Board scoping is a presentation fact, never a filter), `scene`
(`null` when not served; else `counts` (objects, hidden, relations, by kind, by
non-unknown exec state), `objects[]`, `relations[]`), `surfaces`
(S7: `status: available`, `total`, `truncated`, `items[<= 8]` of `{surface_id, url, host, position, pages, zoom,
scroll, visible, can_back, can_forward}`, derived from the scene, no page content; `unavailable` only when the scene
is not served),
`queue` and `speech` seams, `truncated`, `omitted {objects, relations}`,
`budget {max_bytes}`.

Object entry: `id, kind, category, label (<= 60), shape` always; `state` (exec
state, omitted when `unknown`), `pinned` (only if true), `placed: false` (only
if unplaced), `summary` (<= 80 chars, one line), `prefab`. Payload items,
geometry, layers and work refs are **not** in the snapshot (inspect them).

### 9.2 Relevance and budget

- Only `visible` objects are listed (a hidden object is not seen; it is
  counted in `counts.hidden` and stays inspectable).
- Rank: attention signals, then nodes with an exec state needing a look
  (blocked, failed, running, pending, interrupted), then windows, then pinned,
  then the rest; ties by higher layer, then `object_id`. Deterministic.
- **Hard cap** `MAX_PERCEPTION_BYTES = 8192` (compact UTF-8 JSON, about 2.7k
  tokens at 3 bytes/token). Objects take the longest ranked **prefix** that fits
  80% of the room left after the skeleton; relations take the rest, only
  between kept objects. Over cap is impossible: a skeleton too big or an
  oversized wired `speech`/`queue` section raises `ValueError` (never silent).
  Measured: a 5-object scene is about 1.4 KB; a 400-note scene is 8.2 KB with 21
  objects kept and `truncated: true`, `omitted.objects: 379`.
- `truncated` is true iff something visible was omitted; a decider then
  narrows with `scene_query` (jarvis-display) or `get_information_on`.

### 9.3 Replay

`UiPerception.serialize()` is canonical (sorted keys, compact, no timestamp or
random field): same state gives the same bytes; `digest()` is its sha256. A
decision input is reconstructible from `(state, speech, queue, max_bytes)`.

### 9.4 Targeted reads (names in `INSPECTION_READS`)

All return `{schema: "tool_brain.inspection/1", ok, ...}`; a refusal carries
`code` + `id` (cut to 80 chars) and never raises.

| Read | Returns |
|---|---|
| `get_information_on(state, id)` | object (richer than the entry: title, summary <= 600, items <= 8 + total, geometry, work ref, origin, layer, related count), relation (`removable`) or Board (status, kind, `context_summary` <= 600, ref counts). Hidden objects included. Codes: `unknown_id`, `object_archived`, `scene_unavailable` |
| `list_related(state, id)` | links of a scene object, both directions, <= 24 (`total`, `truncated`) |
| `get_available_actions(catalog, state, id)` | UI tools from the canonical catalog (`ToolMeta` via `build_catalog`) where `id` is a legal value of a provider parameter, each re-checked by S2 `validate_call`; shows `side_effect` and `reversibility` for guardrails (S8) |
| `get_queue_state(queue=None)` | placeholder: `status: not_wired`, `count: 0` until S6 supplies a `QueueSection` |

`inspectable_ids(state)` lists the ids the reads accept now (objects incl.
hidden, relations, Boards). Id resolution order: object, relation, Board.

### 9.5 Seams for later Slices

- **S4 (speech)**: pass `SpeechSection("wired", {...})` built from its
  `SpeechProgress`; perception stores it verbatim and counts it in the budget.
  Perception invents no speech truth.
- **S6 (queue)**: pass `QueueSection("wired", items)`; `get_queue_state` reads it.
- **S5**: call `perceive(...)`, keep `state.ref()` for `validate_call(observed=)`.
- **S7 (done)**: `surfaces` is derived from `UiState.surfaces` (scene windows of prefab `jarvis.browser`), no
  second owner.

## 10. Speech progress (Slice S4, Level 3)

Goal: a decider knows what Jarvis is saying **now**, what generated segment
comes **next**, and which pending segments an interruption made **obsolete**.
Module `jarvis/runtime/tool_brain_speech.py`; conformance
`tests/unit/test_tool_brain_speech.py` (snapshots plus a real `SpeechScheduler`).

Read-only projection, **no second speech truth** and **no new `speech.*` event**
(decision R4): the plan is `SpeechScheduler.presentation_snapshot()` (finally
consumed; additive key `floor: {while, decision} | null`), the listening proof is
`VoiceSpeechRecord` handed in as `ChunkEvidence` (`evidence_from_voice_records`:
`total_ms` only once generation is `COMPLETED`, same rule as
`VoiceLedger.interrupted_speeches`). Listening facts stay the existing
`mouth.speech.started/completed/interrupted/superseded/expired/unconfirmed` and
`mouth.floor.taken/released`, keyed by chunk id `K` (section 4); that is the
"authoritative playback layer" emission required by the Slice.

`SpeechProgressTracker.observe(snapshot, evidence=None, *, texts=None,
max_bytes=2048) -> SpeechProgress`; `.to_section()` is the `SpeechSection("wired",
data)` S3 seam (perception counts it in its 8 KB budget). Shape
`tool_brain.speech/1`: `chains[<= 3]` (`chain` = request id R, `corr` = C, `n`,
`state` = `playing | interrupted | frozen | queued | done`, `heard`, `pending`,
`cursor`, `basis`, `chunks[]`, `obsolete?`, `restarts?`), `more_chains`, `floor`,
`obsolete_chunk_ids[<= 8]`. A chunk entry is `id` (= `presentation_chunk_ids`),
`i`, `ph` (`pending | playing | heard | interrupted | obsolete | unconfirmed`),
`s`/`e` (offsets in the original response text), `played_ms` (playing or cut),
`preview` (<= 60 chars, only when the caller supplies the response text, the
`brain.speech.requested` content; scheduler snapshots never carry text). Only
the cut chunk, the playing chunk and up to 3 upcoming chunks are listed; the
rest is counted.

- **Granularity**: chunk (paragraph). `cursor` = absolute offset in the response
  text: chunk end for heard chunks; inside the playing chunk
  `start + (end-start) * played_ms/total_ms` (`basis: proportional`), or the chunk
  start while `total_ms` is unknown (`basis: chunk_start`, a lower bound). No word
  alignment exists and none is invented.
- **Monotonic**: the tracker keeps the highest cursor per chain, so a regressing
  proof never moves it back. Explicit restart: a chain that returns entirely to
  `pending` after progress resets its cursor and bumps `restarts`. State of a
  chain that left the scheduler is dropped.
- **Interruption**: a chunk `interrupted` makes the later, unplayed chunks of its
  chain `obsolete` (`chain_interrupted`; section 3.2: chain blocked, never
  resumed). `superseded` / `expired` chunks are `obsolete` too. `unconfirmed`
  is never counted as heard. S6 cancels every queued action bound to a chunk id
  in `obsolete_chunk_ids` (or whose chain `state` is `interrupted`).
- **Budget**: `MAX_SPEECH_SECTION_BYTES = 2048`; reduction order previews, then
  upcoming chunks, then chains; a section that still does not fit raises
  `ValueError` (never silent truncation).
- **Future context** is the already generated response (spans, previews), never
  hidden reasoning.

## 11. Jarvis UI intent (Slice S4, Level 3, closes G7)

Goal: Jarvis tells the Tool Brain **what it wants the user to see**, typed and
bounded, and never a low-level command. Domain `jarvis/domain/ui_intent.py`;
Core `jarvis/core/ui_intents.py` + `BrainOrchestrator.publish_ui_intent`;
route `POST/GET /v1/ui-intents`; tool `ui_intent_publish` on `jarvis-display`;
reader helpers `jarvis/runtime/tool_brain_intents.py`; conformance
`tests/unit/test_tool_brain_intents.py`.

### 11.1 Channel decision (simplest canonical one)

An **MCP tool on an existing server**, not a typed block in the answer text.
Reasons: (1) G7 and D05 already name a typed brain tool; (2) a block inside the
answer would have to be stripped from the text before `semantic_text_spans` /
`presentation_chunk_ids` and from the history the brain re-reads, which puts the
speech path (exact span ranges, chunk ids shared with Core) at risk for no gain;
(3) the tool reuses the whole existing path (CLI brain -> `jarvis-display` ->
`CoreSceneTransport` -> Core, same token, same error and journal conventions);
(4) the paragraph anchor does not need the text. The server is `jarvis-display`
because it is the one already gated by `scene.enabled` and already holds the
Core transport; the tool is **not** a UI action (`ToolMeta.ui_surface = None`,
absent from the Tool Brain manifest, `docs/mcp/tool-contract.md` amendment).

### 11.2 Payload (`UiIntentDraft`)

`kind` (`reveal | attention | relevance | dismiss`), `refs[<= 8]` (`{kind:
object | board, id}`; `object` = S2 provider `scene.object`, `board` =
`board.switchable`, one table `PROVIDER_OF_REF`), `subject` (one line <= 80, for
what has no id yet), `timing` (`now | with_speech` default `| after_speech`),
`paragraph` (0..15, only with `with_speech`). Needs `refs` or `subject`.
Strict codec (unknown fields refused). **No** coordinates, layer, tool name or
command exists in the type. `paragraph` is the `SpeechChunk.index` of the
response paragraph the screen should follow: the chunk id is computed with
`anchor_chunk_id(draft, request_id, text)` (`presentation_chunk_ids`), no text
or id has to be copied by Jarvis.

### 11.3 Core semantics

Core mints `intent_id` and time, attaches the intent to the **in-flight turn** of
the speaking conversation (`correlation_id` C; the tool cannot know it) and keeps
it in a bounded registry (<= 8 per turn, <= 64 per conversation, oldest
forgotten and counted). No turn in flight: refused `no_turn_in_flight` (HTTP 409,
never retained without anchor); over the bound: `too_many_intents`. Shape errors
are HTTP 400 / tool `invalid_argument`, sent before anything is stored. Refs are
**not** validated against live state at publication (an intent is a hint, not a
right); the Tool Brain does it when it decides:
`check_intent_refs(draft, state)` reuses the S2 providers and owner codes
(`unknown_object`, `object_archived`, `board_not_found`, ...).
`GET /v1/ui-intents?conversation_id=&correlation_id=` returns the retained
intents (S5 reads them; the registry is not persisted, like the queue, D2).

### 11.4 Event `brain.ui_intent.published`

Actor `brain`, instant, diagnostic, producer `core.brain_service`, required
`correlation_id`, **content forbidden**, `source_ids = (intent_id,)` (no
envelope field, no migration). Attributes: `kind`, `timing`, `ref_count`, and
`paragraph` when set; three keys were added to `ATTRIBUTE_KEYS` (`timing`,
`ref_count`, `paragraph`), one reviewed need each. Refs and `subject` never leave
the registry. The event is registered with the JS `SPECS` mirror, a dot type and
a label in `control_center_timeline.js`, and in
[conversation-events.md](conversation-events.md).

### 11.5 Status of an intent against the speech (`intent_status`)

`intent_status(draft, correlation_id, speech_progress) -> due | pending |
obsolete | unanchored`, a pure function of `SpeechProgress.data` (per-chunk
`phases` string: `p` pending, `P` playing, `h` heard, `i` interrupted, `o`
obsolete, `u` unconfirmed). `now` is always due. `with_speech`: due once the
paragraph was started (even cut: its beginning was said), `pending` before,
`obsolete` when the paragraph will never be said (interruption made the tail
obsolete, superseded or expired, or the paragraph does not exist). Without a
paragraph: due once the response started. `after_speech`: due when the chain is
`done`, obsolete when interrupted. `unanchored`: no speech of that turn in the
scheduler. This is what makes "interruption marks future speech-bound actions
obsolete" a testable rule; S6 maps it to cancelling queued actions.

## 12. Jarvis capability awareness (Slice S4, Level 3)

Goal: Jarvis knows a Tool Brain exists, knows the whole UI capability surface,
never claims an action unavailable because "another brain does it", and knows
who executes the screen and how to declare an intent. Module
`jarvis/runtime/tool_brain_brief.py`, wired in `build_agent_brief`
(`render_tool_brain_brief(context["tool_brain"])`) and in
`ControlCenter._compose_ask` (added only when `scene.enabled`, i.e. when
`jarvis-display` is declared to the CLI; legacy callers without a `context`
dict get the text unchanged). Conformance `tests/unit/test_tool_brain_brief.py`.

- **Per turn, not in the system prompt**: the mode changes at run time (like
  `BRIEF_PRESENTATION_MODE`), and `BRAIN_DISPLAY_PROMPT` is fingerprint-tested
  and stays untouched. About 1.76 KB (`MAX_BRIEF_BYTES = 1900`).
- **Capability surface** = `ui_capability_surface()`, read from `ToolMeta`
  (`ui_surface`, `side_effect`, `reversibility`: the single copy S2 projects). A
  test pins it equal to the S2 manifest tool set, so catalog changes reach Jarvis
  without editing prose. Irreversible tools are named; browser/window navigation
  (G1, closed by S7) is named as **Tool Brain only** (`delegated_only_surfaces()`, from
  `ServerMeta.registration == "tool_brain"`): Jarvis never denies it, never gets it in
  its own action list, and in observation mode is told it only exists in delegated mode
  (`MISSING_SURFACES` is now empty).
- **Ownership** (`tool_brain_ownership()`, the seam S8 flips):
  `jarvis_direct` = observation (default now: the Tool Brain does not act, Jarvis
  executes the display tools once per gesture as before, hence no duplicate
  execution); `tool_brain` = delegated (Jarvis must not call the UI **action**
  tools, lists exactly those from `ToolMeta`, keeps reads, and the **direct
  fallback is explicit**: only for a precise gesture an intent cannot say, or a
  Tool Brain outage, and Jarvis says so). The fallback stays observable through
  the existing tool traces (`display.*` journal lines, `tool.call.*`); S8 adds the
  mechanical guard and counter, not a hidden path.
- **How to publish**: the line names `ui_intent_publish` and its typed fields
  (section 11), states "what the user should see, never where or how", and
  requires a call during the turn, before the answer, unspoken.
- **Agent-trace evidence**: no model is in the loop (the Tool Brain does not
  exist), so the evidence is the deterministic brief and the correlated trace
  fixture `test_trace_fixture_one_long_response_joins_intent_speech_progress_and_interruption`.
  Real-model traces (does Jarvis call the tool, in time, once) belong to S5/S10.

### 12.1 Public API for S5-S10

| Need | Call |
|---|---|
| Speech section of the perception | `SpeechProgressTracker.observe(scheduler.presentation_snapshot(), evidence_from_voice_records(records), texts=...).to_section()` then `build_perception(..., speech=section)` |
| Retained intents of a turn | `GET /v1/ui-intents?conversation_id=&correlation_id=` or `BrainOrchestrator.list_ui_intents` (payload = `UiIntent.to_payload()`) |
| Is an intent still valid | `check_intent_refs(draft, state)` (S2 providers), `intent_status(draft, correlation_id, speech.data)` |
| Chunk an intent is anchored on | `anchor_chunk_id(draft, request_id, response_text)` |
| What to cancel on interruption | `SpeechProgress.data["obsolete_chunk_ids"]`, chain `state == "interrupted"`, `intent_status == "obsolete"` |
| Flip execution ownership | `tool_brain_ownership()` (S8) |

## 13. Tool Brain runtime, shadow mode (Slice S5, Level 3, closes G8)

Goal: a provider-neutral decision cycle that wakes on what matters, decides from the bounded S2/S3/S4 inputs,
validates its own proposals and **executes nothing** (S6 executes). Port `jarvis/ports/tool_brain.py`; runtime
`jarvis/runtime/tool_brain_runtime.py`; deciders `jarvis/runtime/tool_brain_decider.py`; Core wiring
`jarvis/runtime/tool_brain_wiring.py`; conformance `tests/unit/test_tool_brain_runtime.py`,
`test_tool_brain_decider.py`, `test_tool_brain_wiring.py`.

### 13.1 Decider port (G8)

`ToolBrainDecider.decide(ToolBrainRequest, timeout_s) -> ToolBrainReply`, raising `DeciderError(code, detail)`
(`tool_brain_decider_unavailable | _timeout | _failed | _invalid_output`; `detail` is the provider's own words,
never relabelled). Request: `decision_id`, `trigger` (wake classes, reasons, conversation/correlation ids, no
spoken content), `perception` (S3), `manifest` (S2, full), `intents` (S4, each with `ref_refusals` re-checked now),
`inspections` (reads already done), `round`, `inspections_left`. Reply: `inspections[<= 3]` (`{read, id?}`),
`actions[<= 6]` (`{server, tool, arguments, reason, intent_id?}`), `rationale`. **A plan, never code**:
`reply_from_payload` is a strict codec (unknown fields, wrong shapes, arguments over 2 KB are
`invalid_output`). The decider has no handle on any service. Semantic validity is **not** judged by the codec.

Deciders (swap without touching perception, manifest or validator):

| Decider | Use |
|---|---|
| `ModelToolBrainDecider(model)` | text in, JSON out, no tool. `model` has the `ContextEnrichmentModel` shape; production reuses `ClaudeCliEnrichmentModel` (restricted `speculative_analysis` CLI: `--tools ""`, no MCP, no session) without the enrichment prompt fingerprint |
| `RuleToolBrainDecider` | deterministic reference: a valid `reveal`/`attention` intent becomes `get_information_on` then `scene_get` / `board_switch`. Tests, offline traces; not judgement |

Configuration (existing mechanisms; same preconditions as the enrichment worker: the configured CLI is Claude
**and** a native executable): `JARVIS_TOOL_BRAIN_MODEL` (default `haiku`), `JARVIS_TOOL_BRAIN_DECIDER=rule` (no
model). No model available: the provider returns `None`, the runtime is `unavailable` (backoff 60 s, 5 min,
15 min); nothing is executed and the UI is untouched.

### 13.2 Wake classes and cycle

`ToolBrainRuntime.wake(WakeClass, reason, urgent=None, conversation_id=, correlation_id=)` is synchronous,
non-blocking, never raises. Classes: `user_turn`, `ui_intent` (urgent by default), `speech` (urgent only for
interruption, supersession, expiry, floor taken), `ui_change` (scene revision or `board.*` bus fact), `tick`.

- **Coalescing**: wakes pending at decision time make **one** decision (`trigger.classes` counts each). Ordinary
  wakes wait `coalesce_s` (0.3) of calm, at most `max_delay_s` (2.0) after the first; urgent wakes do not wait.
  Any two decisions are `min_interval_s` (1.0) apart, urgent included (a superseded decision does not count).
- **Safety tick**: after `tick_interval_s` (30, `JARVIS_TOOL_BRAIN_TICK_S`, floor 5) without any wake, the loop
  wakes itself with `tick`. It is never the only path, and it costs a model call **only if the perception digest
  changed** since the last completed decision (`unchanged` otherwise): it catches a missed wake, not a quiet UI.
- **Decision**: `read_ui_state` -> `build_perception` (+ speech/queue seams if wired) -> `build_manifest` ->
  intents -> `decide`. Inspection loop: while the reply asks for reads and rounds remain
  (`max_inspection_rounds`, 3), run them (only `INSPECTION_READS`; S3 refuses unknown ids; a missing id or an
  unknown read is refused, never raised) and ask again with `inspections_left` decreasing; at 0 further reads are
  recorded as `budget_exhausted`. Each action then goes through
  `validate_call(..., fresh_state, observed=perception.ref)`: `would_apply`, or `rejected` with the owners'
  refusal codes (`unknown_object`, `board_archived`, `stale_scene_epoch`, `not_ui_tool`...). Validation uses a
  **fresh** read, not the decider's snapshot.
  S10 (section 18.2): the manifest is scoped (`scope_tools`), the objects named by valid intents are read in advance
  (`prefetched`), a repeated read is refused as `duplicate_read` and the decider is asked once more with no reads left.
- **Cancellation**: an urgent wake during the model call cancels it; the decision is recorded `superseded` with
  **no** actions and the newer wake decides at once.
- **Failure and backoff**: failure or timeout -> `failed`, delays 5, 30, 120, 600 s (last repeated); absent
  decider -> `unavailable`, 60, 300, 900 s. During the wait `step()` returns `backoff` without reading state or
  calling the model; wakes keep merging and return as one decision. A completed decision resets the count.
- **Shadow**: `ToolBrainMode.SHADOW` observes only; the runtime receives no executor and refuses one at
  construction. `ToolBrainMode.ACTIVE` is added by S6 (section 14). `off` ignores wakes and starts nothing.

### 13.3 Decision log and public API for S6-S10

| Need | Call |
|---|---|
| Recent decisions (bounded, `history_size` 64, oldest first) | `runtime.decisions(limit)` -> `ToolBrainDecision`; `.to_dict()` is `tool_brain.decision/1` |
| One decision | `runtime.get_decision(decision_id)` |
| Metrics | `runtime.status()`: mode, running, pending trigger, consecutive failures, backoff remaining, counters (wakes, coalesced, decisions, superseded, failed, unavailable, unchanged ticks, rate limited, would_apply, rejected), wakes by class, latency last/max/mean |
| Decision record | `outcome` (`completed / superseded / failed / unavailable`), `trigger`, `decider`, `model`, `perception_digest`/`perception_bytes` (replay via S3), `manifest_tools`, `rounds`, `inspections[{read,id,ok,code}]`, `actions[{server,tool,arguments,reason,intent_id,verdict,refusals,revision_drift}]`, `rationale`, `latency_ms`, `cost_usd`, `error_code`/`error_detail`, `backoff_s` |
| Wake from a new source | `runtime.wake(WakeClass.X, reason, ...)` |
| Execute (S6, done) | `active` mode queues `would_apply` verdicts and `UiActionExecutor` re-runs `validate_call` right before the owner call (section 14) |
| Timeline events (S9) | read `decisions()`; nothing is emitted to the Conversation Event timeline yet. Journal diagnostics only: `tool_brain.decision`, `tool_brain.started`, `tool_brain.off` (ids, counts, codes, never spoken text) |

### 13.4 Core wiring

Core never imports `jarvis.runtime`: `jarvis/app.py` calls `build_tool_brain(core, ...)` after constructing Core.
Core gets one neutral hook, `ConversationEventEmitter.add_listener` (read-only observer of every accepted event,
produced or ingested; a raising listener is diagnosed `core.conversation_events.listener_failed` and isolated).
`ToolBrainWakeSources` maps facts to wakes (`EVENT_WAKES`: `user.transcript.accepted`, `brain.turn.accepted`,
`brain.ui_intent.published`, `mouth.speech.started/completed/unconfirmed/interrupted/superseded/expired`,
`mouth.floor.taken/released`), subscribes to the Core bus (lossy) for `board.*`, and watches
`SceneService.wait_for_revision` (the scene is out of the bus by design; an unserved scene is retried every 5 s).
`JARVIS_TOOL_BRAIN=off` (default; unknown values are `off`) builds nothing; `shadow` observes. The main brain,
its prompts and its tools are not changed. Known limit: Core has no `SpeechScheduler` (it lives with Voice), so
the perception `speech` section stays `not_wired` there until a Core-side projection of the S4 tracker is
supplied through `speech_source`; speech wakes and interruptions still arrive through the facts above.


## 14. Action queue, executor and revalidation (Slice S6, Level 3)

Goal: the Tool Brain can plan ahead (tie a UI action to speech, an intent or a fact) without ever running a stale
action, and the **one** place that can mutate the UI revalidates against authoritative state at the last instant.
Modules: `jarvis/runtime/tool_brain_queue.py` (model, triggers, queue), `jarvis/runtime/tool_brain_executor.py`
(executor, adapters), runtime/wiring additions in `tool_brain_runtime.py` and `tool_brain_wiring.py`; conformance
`tests/unit/test_tool_brain_queue.py`, `test_tool_brain_executor.py`, `test_tool_brain_active.py`,
`test_tool_brain_wiring.py`.

### 14.1 Mode gate (nothing executes unless asked)

`ToolBrainMode` is `off | shadow | active`. `JARVIS_TOOL_BRAIN=active` is the **only** way to build a queue and an
executor (`build_tool_brain`); any other value is `off` or `shadow` (unknown values are `off`). The gate is
structural and doubled: the runtime constructor refuses a queue/executor outside `active` and `active` without both, and the
executor checks `gate()` (`mode is ACTIVE`) on every execution (`execution_disabled`, action stays pending).
Who owns the UI tools (Jarvis or the Tool Brain) is decided by S8 (section 16); the mode gate above is only the first of
the two conditions to execute.

### 14.2 Queue (ephemeral, in memory)

`ToolBrainActionQueue(clock=, supported=, max_pending=16, history_size=64, thrash_cooldown_s=5, max_reschedules=3)`.
The queue stores **intentions to mutate**, never UI state; a restart empties it (safe: nothing runs "on resume").
Action record (`tool_brain.action/1`, docs/02-architecture.md H): `action_id`, `server`, `tool`, `arguments`,
`priority` (`high|normal|low`), `trigger`, `planned_from` (`StateRef`) + `planned_from_snapshot` (perception digest),
`preconditions` (derived from the observed `StateRef`: `scene_epoch` = `scene_id@epoch`, `active_board`), `supersedes`,
`reason_code`, `reason`, `intent_id`, `decision_id`, `conversation_id`, `correlation_id`. Ids made by the runtime are
`act-<decision_id>-<n>`.

| Operation | Call | Refusal codes (typed, never coerced) |
|---|---|---|
| add | `add(record)` -> `AddResult(queued, duplicate, rejected)` | `invalid_action`, `invalid_priority`, `unsupported_tool` (no adapter), `queue_full`, `thrash_guard`, `unknown_action` (supersedes) |
| cancel | `cancel(id, code)` | `unknown_action`, `not_pending` |
| replace | `replace(old, record)`, atomic: new refused means old untouched | as add, plus `not_pending` |
| reprioritize | `reprioritize(id, priority)` | `invalid_priority`, `unknown_action`, `not_pending` |
| reschedule | `reschedule(id, trigger)`, at most 3 times, expiry never past 600 s from creation | `reschedule_limit`, `unknown_action`, `not_pending` |
| inspect | `inspect(id?)` (`tool_brain.queue/1`), `section()` (S3 `QueueSection`, no arguments), `views()` | `unknown_action` |

Order is deterministic: `(priority rank, arrival seq)`. `action_id` is idempotent (a replay is `duplicate`, even after the
record left the 64-entry history; 512 ids remembered); identical pending content (tool, args, trigger) returns the
existing id; an action just `invalidated` cannot be re-added for 5 s (`thrash_guard`).

### 14.3 Triggers (speech and facts first, clock last)

`Trigger.from_payload` is strict (unknown fields or shapes are `invalid_trigger`). Types:

| Trigger | Fires when |
|---|---|
| `now` (default) | at once |
| `speech_chunk {chunk_id}` | that chunk is `playing`, `heard`, `interrupted` or `unconfirmed` in S4 `SpeechProgress.data`; id not visible means wait |
| `speech {correlation_id, when: start or end, paragraph?}` | `intent_status` (S4 section 11.5, one rule) is `due` |
| `intent {intent_id}` | the intent row (`intents_source`) is `due` against the speech |
| `event {name}` | `queue.note_event(name)` after the action was planned (the `EVENT_WAKES` conversation facts, `board.*` bus facts, `scene_revision`), once |
| `delay {seconds <= 120}` | absolute fallback only when nothing semantic fits |

Every action expires (`expires_at`: 30 s for `now`, 120 s default, `delay + 30 s`, never over 600 s) and the expiry is
reported (`expired`, `action_expired`): nothing waits forever, including speech actions in a process without a speech
projection (Core, see section 13.4: speech triggers wait then expire there). **Interruption**: a speech-bound action
(any of the three speech triggers) is `gone` (`cancelled`, `speech_obsolete`) when its chunk is in `obsolete_chunk_ids`,
its chunk is `obsolete`, or its chain state is `interrupted` (even if the paragraph had started: the action never
runs after a cut). `queue.sweep` retires them, `queue.recheck` re-asks once the action is claimed.

### 14.4 Executor: revalidate, then mutate through the owner only

`UiActionExecutor.execute(action_id)` (one at a time under a lock):

1. gate (`execution_disabled`); 2. still due and alive against **fresh** speech (`not_due`, `speech_obsolete`,
`action_expired`); 3. `queue.claim`, `pending -> executing`, once (`not_pending` for a duplicate trigger or race);
4. `read_ui_state` now, preconditions (`stale_scene_epoch`, `stale_active_board`) then
`validate_call(..., observed=planned_from)` (`unknown_object`, `object_archived`, `board_archived`, ...): any refusal is
**`invalidated`** with every refusal listed, and the owner is never called; 5. `recheck` of the speech after the state
read; 6. the tool adapter calls the owner.

| Tool | Adapter | Owner call |
|---|---|---|
| `jarvis-display/scene_move` | `SceneMoveAdapter` | `SceneService.apply_if(plan)`: `TRANSLATE_SELECTION`, actor `brain`; the plan reads `scene_id` under the lock |
| `jarvis-workspace/board_switch` | `BoardSwitchAdapter` + `core_board_switcher` | `BoardService.switch(board_id, origin="brain")` |

S6 shipped these two; S7 (section 15) adds the reversible scene mutators and the surface verbs through the same seam
(`default_adapters` -> `scene_and_surface_adapters`). Every other tool is `unsupported_tool` at admission and `no_adapter` here
(`scene_archive` is S8: executable only through `DestructiveGuard`, section 16.3). Owner answers: scene `applied` / `duplicate` (`unchanged`) is `done`;
scene `invalid` / `rejected_authority` (reducer reason code, e.g. `unplaced`) is `invalidated`; `SceneUnavailableError`
is `invalidated` with `scene_unavailable`; Board `applied` / `unchanged` is `done`; Board `scheduled` (the Control Center
defers a brain request until the end of the turn; any `BoardSwitcher` may answer it) is `scheduled`: accepted, not yet
applied, terminal and never replayed; `BoardError` `board_not_found`, `board_archived` or `invalid_board` is
`invalidated`, any other `BoardError` or exception is `failed` (`execution_failed`, owner text kept). An applied switch
cancels the other pending actions at once (`authority_changed`); the `board.switched` and
`board.voice_binding.changed` bus facts do the same (`note_authority_change`). A cancellation during the write leaves
`failed` with `execution_interrupted`: the outcome is unknown and a relative `scene_move` is **never replayed**.

Rework guarantees: any exception after the claim (recheck, context, refusals, adapter) ends the action `failed` with
`execution_failed` (stack in the journal trace only, never in the decider-visible detail); a cancellation settles it
`execution_interrupted`, emits the result and re-raises. A scene that is not served is `failed`/`scene_unavailable`
(infrastructure, no replan streak). `executing` entries older than `MAX_EXECUTING_S` are reaped to `failed`/
`execution_stale` by the sweep. A `reschedule` queue op without a trigger is refused (`invalid_trigger`). `note_event`
only counts names an action is waiting on, and eviction never removes a waited name (no stranded waiter).

Exactly once: a terminal status (`done`, `scheduled`, `failed`, `invalidated`, `cancelled`, `superseded`, `expired`) is
final; `settle` refuses anything else; the lock plus `claim` make a double trigger a no-op.

### 14.5 Replan loop and bounds

Results go to the runtime (`attach(on_result=...)`). `invalidated` wakes `WakeClass.ACTION` ("action_invalidated",
urgent, detail `{action_id, tool, code}`): the decider's `trigger.invalidated[]` names the cause and the new perception is
the fresh state. Bounds: at most 3 consecutive invalidation replans (`replans_suppressed`, journal
`tool_brain.replan_suppressed`; reset by a success or by a decision that queues nothing), `thrash_guard`,
`min_interval_s`, `max_pending`. `failed` gives an ordinary `ACTION` wake. The pump (`ToolBrainRuntime.pump()`, its own
task, polling every 1 s while anything waits) sweeps dead actions then executes due ones (at most 8 per pass); a decision
in flight never blocks it.

### 14.6 Decider reply additions and public API for S7-S10

Reply (additive): action fields `trigger`, `priority`, `replaces`, `reason_code`; `queue_ops[<= 6]`
`{op: cancel, reprioritize or reschedule, action_id, priority?, trigger?}`. The decision records `actions[].queue`
(`outcome`, `action_id`, `code`) and `queue_ops[]` (`op`, `action_id`, `result`). Journal diagnostics (ids and codes, never
arguments): `tool_brain.action.done|scheduled|invalidated|failed|cancelled|expired`, `tool_brain.queue.authority_changed`,
`tool_brain.replan_suppressed`, `tool_brain.pump_failed`.

| Need | Call |
|---|---|
| New executable UI tool (S7, done: section 15) | an `ExecutionAdapter` in `default_adapters(...)` (the queue admits it through `supported`) plus its `ToolMeta` UI facts |
| Guardrails for irreversible or destructive tools (S8) | keep them out of `default_adapters`, or gate in the executor before step 6; the ownership default flip lives in `tool_brain_ownership` |
| Timeline events (S9) | read `runtime.decisions()`, `queue.inspect()`, `queue.views()` and the `tool_brain.action.*` diagnostics; the executor `on_result` sink is the single point to also emit conversation events |
| E2E (S10) | `JARVIS_TOOL_BRAIN=active`, `runtime.status()["queue"]`, counters `replans`, `replans_suppressed`, `actions_executed` |

Known limits: the queue is process-local (Core); Core has no speech projection yet (13.4), so speech-bound actions queued
there expire instead of firing until a `speech_source` is supplied; `scene_move` with `select` filters is validated by the
owner only (the choice validator checks explicit ids).

## 15. UI capability adapters and browser surfaces (Slice S7, Level 3)

Goal: extend what the executor can run beyond `scene_move` / `board_switch` to the practical UI repertoire, and close G1
(browser / window navigation) **without a second window system, a second state or a free-form id**. Split as READINESS R1
suggested: 07a adapters (scene mutators, Board and process semantics), 07b browser surface primitives.

### 15.1 07a: executable scene mutators (`jarvis/runtime/tool_brain_adapters.py`)

Every scene adapter builds one `SceneCommand` (actor `brain`) inside `run_scene_plan` (`tool_brain_executor.py`), which is
**the only scene write path of the Tool Brain**: `SceneService.apply_if(plan)`, so the snapshot the plan reads is the one
written under the same lock. Plans reuse the code of the MCP tools (`SceneDisplayTools._update_command`, `_merged_payload`,
`_geometry`, `selection_of`, relation id derivation): one rule, one place.

| Tool (server `jarvis-display`) | Adapter | Command | Notes |
|---|---|---|---|
| `scene_update_object` | `SceneUpdateObjectAdapter` | `set_visibility` / `set_geometry` / `set_representation` / `patch_object` | show, hide, move, resize, fold/unfold, layer, order, title; `prefab` and `source_path` are `unsupported_argument` (prefab state is written only by the surface verbs). Agent / job / task objects are presented exactly like any object: `exec_state` / `work_ref` are not parameters and the reducer refuses them |
| `scene_update_many` | `SceneUpdateManyAdapter` | `patch_selection` | one revision, all or nothing; hiding half or more of the visible objects (>= 3) without `confirm=true` is `selection_too_broad` (same rule as the MCP tool) |
| `scene_pin` | `ScenePinAdapter` | `pin_selection` / `unpin_selection` | |
| `scene_link` | `SceneLinkAdapter` | `link` | group = `groups` link from an existing group object; an identical link is `unchanged` without touching the user's layer |
| `scene_unlink` | `SceneUnlinkAdapter` | `unlink` | the validator refuses an unknown id (`unknown_relation`), the reducer refuses runtime-owned links (`runtime_owned`) |

Outcome mapping is the one of section 14.4: `applied` / `unchanged` is `done`; reducer `invalid` / `rejected_authority`, a stale
scene, an invalid argument or a plan-level refusal (`PlanRefused`, `SurfaceError`) is `invalidated` with the code. A write is
never retried. `scene_archive` (irreversible) is executable since S8, **only** through `DestructiveGuard` (section 16.3). Not executable, by
design and by test: `scene_create_object` and `scene_add_artifact` (producing content is Jarvis's job), every read tool.

Board semantics need no new adapter: `board_list` / `board_get` / `board_get_active` are reads served by the `board.*` providers and
the perception `board` block; `board_switch` is the S6 adapter. Create / archive of Boards are not UI operations here (not tagged).

### 15.2 07b: browser surfaces (the design)

Facts that forced it (section 1.3, `docs/prefabs.md`): a prefab frame is `sandbox="allow-scripts"` with
`default-src 'none'` (no network, no `allow-popups`, no `allow-top-navigation`); opening a link from a frame is the host's `open_url`
message; "Focus has no op"; the host already validates URLs (`JarvisPrefabProtocol.isAllowedUrl`). Embedding a third-party page would
reopen frame exfiltration and pointer problems, so:

- **A surface is a scene `window` object whose prefab is `jarvis.browser@1`** (new base prefab, locked in
  `catalog.lock.json`). Its state (`history[<= 32]` of `{url, label?}`, `index`, `zoom` 25..300, `scroll` 0..100, `body` notes) lives
  in `payload.prefab.data`: the scene stays the single owner and Core validates every write against the shipped manifest (second
  guard, tested). The frame **presents** the current page (host, address, notes, `n / total`, zoom badge, scroll position) and the
  user opens it in a tab (`jarvis.openUrl`, host-validated). The page is never loaded: **navigation here is presentation**; reading or
  researching the page stays Jarvis's.
- **Id**: `surf_<12 hex>` = `sha256(object_id)[:12]` (`surface_id_of`): stable, opaque, never reused (scene ids are tombstoned),
  derived, not stored. **Registered in the canonical state read**: `UiState.surfaces` (`surfaces_of(snapshot)`) and S3 perception
  `surfaces`; offered by the `surface.browser` provider.
- **Domain (pure)**: `jarvis/domain/browser_surface.py` (`plan_open`, `plan_history`, `plan_scroll`, `plan_zoom`, `plan_focus`
  -> `SceneCommand`). *Focus* is the existing screen composition in one command: visible, unfolded, layer then order above every
  other visible object (no new reducer op). Zoom steps `25, 50, 75, 100, 125, 150, 200, 300`; scroll `top`, `bottom`, `up`, `down`
  (quarter steps); history edges are `no_history`; a navigation drops the forward part and resets scroll; history is capped at 32
  (oldest dropped); the same address again is `duplicate`.
- **URL safety** (`check_surface_url`, code `unsafe_url`, also run by `validate_call` and again by the plan): http / https only (no
  `javascript:`, `data:`, `file:`, `blob:`, `ftp:`, scheme-relative), <= 2048 chars, no whitespace or control characters, no credentials,
  host must be an ASCII domain or a **public** IP (localhost, `*.local`, `*.internal`, private / loopback / link-local / mapped IPv4 and
  ambiguous numeric forms such as `2130706433`, `0x7f.1`, `127.1` are refused). Same family of rules as the page's `isAllowedUrl`.
  Non-ASCII (IDN) hosts must be given as punycode.
- **Tools**: server `jarvis-surface` (`surface_mcp.py`; `ServerMeta.SURFACE`, `registration = "tool_brain"`): `surface_open(url,
  surface_id?, label?, note?)`, `surface_focus`, `surface_scroll(direction)`, `surface_history(direction)`, `surface_zoom(action)`; all
  `write`, `reversible`, `ui_surface = "browser"`, choice provider `surface.browser`, preconditions `scene_available`,
  `surface_exists` / `url_public_http` (`UI_PRECONDITIONS`). Own server because `jarvis-display` has a deliberate tool ceiling for
  the main brain's context (`test_mcp_catalog`); `registration = "tool_brain"` means catalogued (schemas, effects, manifest) but
  **never declared to any main-brain launch** and excluded from the declared-context budget (its own budget is pinned). No
  `--mcp-config` is generated: wiring it to the main brain is a contract change for S8.
- **Execution**: `SurfaceAdapter` (same plans, `apply_if`); the result detail carries `surface_id` and `object_id`. Jarvis is told about
  the capability by the section 12 brief as "Tool Brain only"; it expresses it as an intent (the URL travels in the intent `subject`; the
  Tool Brain validates it like any argument).

### 15.3 Public API for S8-S10

| Need | Call |
|---|---|
| Executable set / extension seam | `default_adapters(scene, boards)`; add an adapter in `scene_and_surface_adapters` and the tool's `ToolMeta` |
| Gate irreversible tools (S8) | keep `scene_archive` out of `default_adapters`, or gate in the executor before the adapter call |
| Surfaces for a decider (S5/S10) | `UiState.surfaces`, perception `surfaces`, manifest `choices["surface.browser"]` (`include_surfaces=["browser"]`) |
| Open a URL as the Tool Brain | action `jarvis-surface/surface_open {url, surface_id?, label?, note?}`; refusals `unsafe_url`, `unknown_surface`, `no_history` come back as `invalidated` |
| Timeline (S9) | executor `on_result`; ids and codes only, URLs are arguments and never leave the queue record |

Known limits: the frame never loads the page (by security design), so "scroll" and "zoom" act on the presentation card and its notes,
not on the remote site; there is no in-frame back / forward control (the user acts in the tab); the main brain cannot call `surface_*`
(registration), it declares an intent.

## 16. Ownership, autonomy and guardrails (Slice S8, Level 3)

Goal: exactly **one** UI decision owner at any time, enforced in code (not by prompt text), a fail-safe fallback to Jarvis,
free execution of reversible actions and mechanical guardrails for irreversible ones. Modules:
`jarvis/runtime/tool_brain_ownership.py` (matrix, arbiter, publication, Jarvis-side gate),
`jarvis/runtime/tool_brain_guardrails.py` (`DestructiveGuard`, `UserTurnLedger`); wiring in `tool_brain_wiring.py`
(arbiter and guard are built by `build_tool_brain`), `tool_brain_runtime.py` (`owner_gate`, `flush_actions`),
`tool_brain_executor.py` (gate + guard), `display_mcp.py` / `board_routes.py` (Jarvis-side refusal), `tool_brain_brief.py`
(brief). Conformance: `test_tool_brain_ownership.py`, `test_tool_brain_guardrails.py`, plus the S8 cases in
`test_tool_brain_active.py`, `test_tool_brain_wiring.py`, `test_tool_brain_brief.py`.

### 16.1 One setting, one matrix

The only setting is `JARVIS_TOOL_BRAIN` (`off` default, `shadow`, `active`), read by Core. Core's **arbiter**
(`OwnershipArbiter`) derives the owner and **publishes** it (`runtime/tool-brain-ownership.json`, schema
`tool_brain.ownership/1`: `ownership`, `mode`, `reason`, `since`, `beat`; atomic write; heartbeat every 5 s; valid 20 s).
Everybody else (Jarvis's MCP servers, the Control Center brief) reads that file; nobody re-derives the owner.

| `JARVIS_TOOL_BRAIN` | Tool Brain health (`ToolBrainRuntime.status()`) | owner | reason |
|---|---|---|---|
| `off` (default; unknown values too) | nothing built | `jarvis_direct` | `mode_off` (readers: `no_publication`) |
| `shadow` | observes, executes nothing | `jarvis_direct` | `mode_shadow` |
| `active` | no completed decision since start | `jarvis_direct` | `not_proven` |
| `active` | decision loop not running | `jarvis_direct` | `runtime_down` |
| `active` | last decision outcome `unavailable` (no CLI, no model) | `jarvis_direct` | `decider_unavailable` |
| `active` | 2 consecutive failures | `jarvis_direct` | `decider_failing` |
| `active` | healthy, but under 60 s after the fallback | `jarvis_direct` | `hold_down` |
| `active` | publication impossible (disk) | `jarvis_direct` | `publish_failed` |
| `active` | proven and healthy | **`tool_brain`** | `active_healthy` |
| any | reader finds no file, a file older than 20 s, an unreadable file or a foreign schema | `jarvis_direct` | `no_publication`, `stale_publication`, `unreadable_publication` |

Hold-down is measured **from the fallback** (the moment ownership leaves `tool_brain`), not from the moment health returns: a
runtime that is healthy for the whole 60 s takes the screen back as soon as they have elapsed (this is the implemented behavior; the
earlier wording "healthy again for under 60 s" was wrong). Readers retry a failed or partial read of the publication once (2 tries,
5 ms apart, a transient `OSError` during the atomic replace on Windows) before falling back to `jarvis_direct`.

So the default install (`off`) and `shadow` change nothing: Jarvis keeps executing exactly as before, and no file is written
in `off`. A crashed Core cannot leave a delegation behind (TTL); a clean stop publishes `shutdown`.

### 16.2 Single owner, enforced mechanically (no double execution)

- **Tool Brain side**: `UiActionExecutor.gate` = mode `active` **and** `arbiter.executor_allowed()` (re-evaluated on every
  execution). The runtime only queues while `owner_gate()` is true (otherwise the decision stays an observation,
  `would_apply`, nothing queued: a queued copy of what Jarvis already did would be a second execution). Every ownership change
  **flushes** the action queue (`ownership_<owner>`).
- **Jarvis side**: `jarvis_delegated_tools()` = the UI write tools (`ToolMeta.ui_surface` set, `side_effect != read`) of the
  servers declared to the main brain **that the executor can run**: `jarvis-display` `scene_move`, `scene_update_object`,
  `scene_update_many`, `scene_pin`, `scene_link`, `scene_unlink`, `scene_archive` and `jarvis-workspace` `board_switch`.
  While the publication says `tool_brain`, these are **refused** with code `ui_delegated` (`DelegationGate` in
  `SceneDisplayTools._guard`, before any call reaches the transport; `BoardSessionRoutes._transition` for a brain-origin
  switch, HTTP 409). A brain-origin switch deferred during an ask is gated again when it fires (`board.request.deferred_delegated`,
`ui_delegated`, dropped). The user's own Board switch is never delegated. Content production (`scene_create_object`,
  `scene_add_artifact`), every read, `ui_intent_publish` and `prefab_*` stay with Jarvis. Hiding the tools was rejected: MCP
  servers are built once per brain launch (READINESS R2), so a runtime flip could not retract them; refusal at call time works hot.
- **Exclusion by construction**: both sides read the arbiter's publication; the transition order is "publish before the
  executor may act" (to `tool_brain`) and "executor withdrawn, then publish" (to `jarvis_direct`).
  `test_the_executor_and_jarvis_are_never_both_allowed_in_any_state` sweeps the matrix.
- **Fallback is explicit, tested and traced**: warning `tool_brain.ownership.changed` (`from`, `to`, `mode`, `reason`,
  `fallback`), `ui_ownership.fallback` on the reader side, and the Jarvis brief flips to "repli" (16.4). It is never silent and
  never a hidden path: Jarvis's tools return by the same publication that removed them. Refusals are traced `ui_ownership.refused`.

### 16.3 Guardrails for irreversible actions (`DestructiveGuard`)

`scene_purge_archived` (2026-10-18, definitive purge of already archived objects) is `destructive` but has **no**
`ui_surface` and no adapter: it is never delegated to the Tool Brain, never reaches `DestructiveGuard` (whose explicit-ids,
three-target rule would make a purge of hundreds of tombstones impossible), and stays with Jarvis in delegated mode. Its own
gate is Core's two-step confirmation token (`docs/scene-model.md` › *Archive purge*).

Reversible actions (`ToolMeta.reversibility == "reversible"`) are autonomous. Guarded: any tool `ToolMeta` marks `irreversible`
or `destructive` (today `scene_archive`, executable **only** through the guard) and the confirmed bulk hide
(`scene_update_many`, `visibility=hidden`, `confirm=true`, which bypasses the "half the screen" refusal). Checked in the
executor, after the S6 revalidation and before the adapter. A refusal is `invalidated` with `detail.guard = true` and the
code, and is final: the runtime counts `guard_refused`, traces `tool_brain.guard.refused` and does **not** wake the decider to replan.

| Code | Rule |
|---|---|
| `guard_unconfigured` | executor built without a guard: everything guarded is refused |
| `no_turn_context` | the action is tied to no conversation/correlation (safety tick, state): never |
| `not_user_turn` | the turn is not in the `UserTurnLedger` (fed only by `user.transcript.accepted`, which Core never produces for system turns) |
| `turn_too_old` | the user turn is older than 120 s |
| `scene_unavailable` | no scene snapshot: pinned / runtime-owned checks cannot run, so the guarded action is refused (never unchecked) |
| `targets_not_explicit` | archive: `object_ids` only, never a `select` filter (the adapter refuses it too) |
| `too_many_targets` | archive: at most 3 objects per action |
| `protected_pinned` / `protected_runtime_owned` | archive: never an object pinned by the user, never a runtime-origin object (agent/job stars, signals) |
| `no_user_intent_evidence` | archive: no published `dismiss` intent of **this** turn (same conversation and correlation) with an `object` ref for **each** target. Confirmed bulk hide: no `dismiss` intent of this turn at all (refs optional, a clear `subject` naming the scope is enough; whether the intent is clear is the decider's judgement) |
| `evidence_unreadable` | the intent registry raised: closed, with the cause |
| `rate_limited_turn` / `rate_limited_window` | archive: at most 1 guarded action per turn; at most 5 guarded objects per 600 s (budget spent when the check passes, kept on failure). Bulk hide has its **own** budget: 3 actions per turn, 120 objects per 600 s, at most 60 objects per action (`too_many_targets`) |

**Two levels.** Archive (final) keeps the strict rule above. Bulk hide (reversible, `visibility=hidden`, `confirm=true`) is light:
recent user turn (< 120 s), a `dismiss` intent of this turn, its own wide budget (so "hide every finished task", ~40 objects, goes
through). It acts only on the objects the *fresh* scene resolves; objects pinned by the user are skipped (never hidden), runtime-owned
ones (task stars) may be hidden since it is reversible.

**A refusal is never silent.** Besides the `tool_brain.guard.refused` trace, the runtime deposits the reason (first code + short
detail, last 4, `runtime/tool-brain-guard-refusals.json`) and the next turn's "Tool Brain - ecran" block (section 12) says
"refus du garde-fou, <outil> NON fait (<code> : <detail>)", so Jarvis tells the user instead of claiming success. Entries expire after 300 s.

Evidence = the existing `ui_intent_publish` kind `dismiss` (no new kind: the intent schema is pinned) from the turn the user
spoke in. The user-turn ledger (first-seen time per turn, never refreshed) blocks Jarvis initiative *outside* user turns. Within a user
turn the `dismiss` evidence is itself authored by Jarvis (`ui_intent_publish`), so it is bounded by the caps and pinned / runtime-owned
rules above, not independent proof of what the user said. A confirmed bulk hide resolves its targets once; the adapter then acts on
exactly those ids (the `select` is replaced by the evidence-covered `object_ids`). Voice only: typed input without
`user.transcript.accepted` cannot authorize an archive (fail closed; the user archives from the UI). **Undo**: not cheap (archived
ids are tombstoned and never reused), so none; the guard is *before* the action and the result carries a **receipt**
(`detail.archived`: id, kind, title, up to 8) to reconstruct what was removed. The reversible alternative is to hide.

### 16.4 Jarvis brief (section 12 amended)

`tool_brain_ownership(runtime_root=)` / `tool_brain_view` read the publication (default `jarvis_direct`). Delegated mode now says
the listed tools are refused (`ui_delegated`), content and reads stay Jarvis's, removal only on explicit user request through a
`dismiss` intent, and the tools return by themselves if the Tool Brain falls (the old "direct fallback on request" is gone: it
was exactly the double-execution hole). Block field `fallback` selects the text "repli" (Tool Brain down: execute yourself, once
per gesture) instead of "observation".

### 16.5 Known limits

Process-local arbiter (Core); the two sides agree to within one heartbeat read, and a call already in flight at a flip is not
cancelled (each action revalidates against fresh state, absolute updates are idempotent, relative moves are never replayed).
The speculative presentation preparation (`app.py scene_tools_factory`) has no gate (it is not the main brain and builds
content). Text-typed turns cannot authorize an archive. The real-model trace was recorded in S10 (section 18, `evidence/trace-analysis.md`).

## 17. Observability: Tool Brain events and timeline lane (Slice S9, Level 3, closes G10)

Goal: a developer sees, on the **existing** conversation timeline and from the **existing** canonical log, why an element
appeared, moved, did not appear or was cancelled, without reading raw logs. Modules: `jarvis/runtime/tool_brain_events.py`
(`ToolBrainEvents`, the single fact -> event translator), `jarvis/runtime/tool_brain_queue.py` (`observe`: lifecycle
observer), `jarvis/runtime/tool_brain_runtime.py` (`events=`), `jarvis/runtime/tool_brain_wiring.py` (builds it, ownership
hook), `jarvis/domain/conversation_events.py` (actor, types, attributes), `jarvis/domain/conversation_transcript.py`,
`jarvis/runtime/control_center_timeline.js` + `control_center.html` (optional lane). Full semantics, columns and rules:
[conversation-events.md](conversation-events.md) *Tool Brain events*.

### 17.1 What was registered (G10 as locked)

Actor `ConversationActor.TOOL_BRAIN = "tool_brain"`. Types (all diagnostic, `content` forbidden):

| Type | Shape | Written by | Notes |
|---|---|---|---|
| `tool_brain.wake.requested` | instant | runtime `_decide` | `reason` = wake classes (`user_turn,speech`...), `source` = `event` / `tick`, `kind` = the waking facts |
| `tool_brain.snapshot.captured` | instant | runtime | `revision` = scene revision read, `decision_id` |
| `tool_brain.inspect.requested` | instant | runtime | `tool_name` = the targeted read, `status` ok / refused, `code` |
| `tool_brain.decision.made` | instant | runtime | `status` = completed / superseded / failed / unavailable, `model`, `duration_ms`, `actions`, `rejected`, `code` |
| `tool_brain.action.queued` | **span open** | queue observer | `span_id` = action id, `tool_name`, `priority`, `kind` = trigger type, `reason` = reason code, `arguments_redacted` |
| `tool_brain.action.rescheduled` / `.started` | instant | queue observer | inside the bar |
| `tool_brain.action.cancelled` / `.invalidated` / `.completed` / `.failed` | **span close** | queue observer | `status` = the queue status (`cancelled`/`expired`/`superseded`, `invalidated`, `done`/`scheduled`, `failed`), `code`, `revision`, `error_class` |
| `tool_brain.replan.requested` | instant | runtime | `action_id`, `code`, `status` requested / suppressed (streak bound) |
| `tool_brain.ownership.changed` | instant | arbiter hook | `owner` (new), `source` (previous), `reason`, `fallback`, `status` direct / delegated / fallback |

Deviations from the section 6.3 proposal (decided in S9, with reasons):

1. **The span is the whole action lifecycle (`queued` opens), not `started`.** The proposal had `started` open and
   `queued` / `cancelled` / `invalidated` as instants. The queue can end an action before it starts (cancel, expiry,
   supersession, flush) and the executor settles `invalidated` / `cancelled` only after the claim, so any
   instant-based design leaves spans open or needs a claimed / unclaimed distinction. With `queued` as the open and four
   closers, every terminal status has exactly one closing type and the bar shows the wait (the diagnostic value) plus
   the end. `started` and `rescheduled` stay instants. `invalidated` is a span close for the same reason.
2. **`tool_brain.ownership.changed` is added** (not in G10): the S8 fallback to `jarvis_direct` must be visible.
3. **Seven reviewed attribute keys** instead of "one at most": `action_id`, `decision_id`, `intent_id`, `owner`,
   `fallback`, `actions`, `rejected` (non-envelope ids and decision counts). Instants cannot carry `span_id`, so the
   action id of `started` / `rescheduled` is an attribute; the span itself is reachable by `span_id` in search.

### 17.2 Producer and ingestion

Producer `core.tool_brain`, through the Core emitter (`PRODUCER_TOOL_BRAIN`): the Tool Brain runs in Core, so no
out-of-process forwarder is involved and the ingestion denylist (`is_core_owned`) refuses the producer, like all
`core.*`. No SQLite migration (actor and type are TEXT). A rollback to a build without these types makes their rows
undecodable for the old reader (skipped and counted, never returned).

### 17.3 Guarantees (tested)

- Observation never changes behaviour: no `events=` = pre-S9 behaviour and ids; a failing emitter loses events and counts them.
- Ids: `decision_id` / `action_id` carry a per-process `run_id`; an action keeps the conversation it was queued in.
- Causal chain by `parent_event_id`; correlation by `correlation_id` (user turn), `speech_id` (chunk), `intent_id`.
- Redaction: no content, arguments or rationale in any event or journal line the join adds.
- The Tool Brain never wakes itself (`EVENT_WAKES` has no `tool_brain.*`).

### 17.4 Timeline

Optional fifth lane **Tool Brain** (violet) between Brain and Sous-agents, present only when the conversation has Tool Brain
entries; without any, layout and markup are those of four lanes (pinned). Bars: solid = completed, dashed amber =
cancelled / invalidated, red hatched = failed, fading = still queued (labelled "en file"). Dots: wake, snapshot,
inspection, decision (diamond), execution start, reschedule, replan, ownership (amber and filled on a fallback or a
failed / unavailable decision). Same interaction patterns as the other lanes (focus, arrows across lanes, Enter for the
drawer with ids, outcome, causal parent / children and the trace drill-down, `aria-label` on every entry).

### 17.5 Known limits

A crash while an action is queued leaves its span open (retention skips that conversation (`open_span`), as for
every span). Ownership changes before any conversation is known are not recorded. Dense markers (wake, snapshot,
decision within a few hundred ms) overlap at 60 px/s like every dense rail; zoom to 160 px/s separates them. A real-model
session was rendered in S10 (section 18.5): at 1440 px the fifth lane needs a horizontal scroll.


## 18. End-to-end validation, rollout and public intake (Slice S10, Level 3)

Goal: prove the whole path under realistic timing with a real model, measure what it costs, harden what the traces showed,
and document how the Human turns the Tool Brain on (and off). Implementation and gates:
`tests/replay/tool_brain_replay.py` (harness), `tests/fixtures/tool_brain_replay/*.json` (12 scenarios),
`scripts/tool_brain_live_session.py` (isolated real session), `jarvis/runtime/tool_brain_intake.py` (public intake),
`scope_tools` in `tool_brain_choices.py`; conformance `tests/unit/test_tool_brain_replay.py`,
`test_tool_brain_intake.py`, `test_tool_brain_evidence_privacy.py`, plus additions to `test_tool_brain_runtime.py`,
`test_tool_brain_queue.py`, `test_tool_brain_choices.py`. Recorded evidence:
`tasks/jarvis-tool-brain-ui-orchestrator/slices/10-e2e-rollout-hardening/evidence/` (index `README.md`, findings
`trace-analysis.md`).

### 18.1 Replay and evaluation harness

`.venv/Scripts/python.exe -m tests.replay.tool_brain_replay [--scenario ID] [--decider scripted|rule] [--out DIR]` runs
every scenario through the **real** stack (wake -> `ToolBrainRuntime` -> queue -> `UiActionExecutor` -> `SceneService.apply_if`
on a SQLite scene with the prefab catalog; Board switches through a counting seam) on a fake monotonic clock (no sleeping:
coalescing, rate limit, backoff and expiry advance by steps). A scenario (`tool_brain.replay/1`) is the scene and Boards the
user sees plus ordered steps: `intents`, `speech`, `wake`, `event`, `advance`, `decide`, `pump`, `archive` (the world moves),
`expect_hidden` (timing oracle), `decider`. The scripted decider plays recorded wire answers through the production codec
(`reply_from_payload`), so a real model answer can be pasted as a fixture. Exit code 1 on any failure.

Scoring, two layers. **Invariants** (hard failures in every mode, scripted or live): an action reaches a mutation owner only
if the runtime judged it `would_apply` (`executed_without_would_apply`); no speech-bound action executes after an interruption
(`obsolete_speech_action_executed`); one owner write per executed action (`double_or_orphan_mutation`, `double_board_switch`);
no write outside the queue (`write_outside_queue`). **Metrics**: decisions by outcome, proposed / would_apply / rejected with
refusal codes, queue end states, executed, churn (cancelled + invalidated per queued), replans, invalid proposal rate, per-step
wall time. Scripted scenarios carry exact `expect`ations; live runs carry soft `live_expect` bounds (a model is not byte
deterministic). The oracle itself is tested (a planted violation is caught).

`--live` swaps the decider for `ModelToolBrainDecider` on the production CLI provider (tool-less, `--strict-mcp-config`,
no session; `JARVIS_TOOL_BRAIN_MODEL`), with a hard call cap (`--max-calls`, default 12), and records every prompt size, answer,
token count and cost (`call_stats`). `--bench` measures the Tool Brain's own overhead per stage.

### 18.2 What the real model taught (changes made)

Each item was found in a recorded trace, fixed, and pinned by a regression test (details in `trace-analysis.md`):

- **Manifest scope** (section 18.3). Prompt 32 KB -> 16 KB, cost per call -41 %.
- **Prefetch**: the runtime reads (`get_information_on`) every object a **valid** intent names (at most 3) before the first
  model call (`inspections[].prefetched`), because half of the real calls only asked for that read.
- **`duplicate_read`**: a read already answered is refused and said; the decider is asked once more with `inspections_left = 0`.
- **Obsolete or withdrawn intents** (`intent_is_gone`, `INTENT_WITHDRAWN`): an action citing an intent whose speech will never
  be said is refused at admission (`speech_obsolete`), whatever its trigger; intent rows carry `status`
  (`due|pending|obsolete|unanchored`, S4 rule) in the decider request.
- **`intent` trigger on a `now` intent** is due without any speech wired (Core has no speech projection, 13.4).
- Prompt: intent timing must map to a trigger; do not read an object only to show, move or hide it; never repeat a read.

### 18.3 Manifest scope per wake

`scope_tools(full_manifest, executable=, wake_classes=, intents=)` -> tool names; the runtime builds the manifest from them
(`build_manifest(..., include_tools=...)`). One table:

| Rule | Why (measured) |
|---|---|
| keep only tools the executor can run (`executable_tools()`; in shadow the same set, so shadow decisions equal what `active` would queue) | reads and creation tools have no adapter; the model proposed them (run 1) |
| drop a tool whose **required** provider parameter has no legal choice now (`surface_zoom` with no surface, `scene_unlink` with no link) | it cannot be called legally |
| show an irreversible tool (`scene_archive`) only when a `dismiss` intent exists and the wake is not the bare `tick` | the guard needs that intent anyway (16.3) |

12 objects: 22 tools / 29.4 KB -> 7 tools / 12.7 KB. **The scope is not an access control**: `validate_call`, the queue
`supported` set, the executor revalidation and `DestructiveGuard` still judge on the complete catalog. Narrowing further per
wake class (for example queue operations only for `speech` wakes) is not done: the measured gain is small next to the CLI floor.

### 18.4 Performance baseline and responsiveness budget

Measured on the development machine (Windows 11, `claude` 2.1.292, `haiku`), recorded in `evidence/performance/`:

| Stage | p50 | p95 | Budget (documented) |
|---|---|---|---|
| trigger -> decision recorded and queued (own overhead, instant decider) | 0.9 ms | 1.3 ms | p95 <= 25 ms for all local stages |
| queued -> executed by the owner | 1.8 ms | 2.0 ms | |
| invalidation -> replan decision starts | 1.0 ms | 1.2 ms | |
| model decision call (1 call, prompt 16 to 18 KB) | 3.4 s | 4.3 s | p95 <= 6 s, timeout 30 s (`decision_timeout_s`) |
| intent -> `now` action on screen | about 3.5 s | about 4.5 s | p95 <= 7 s |

Consequences: the Tool Brain adds about 4 ms; the model call is the whole latency (CLI cold start about 2.2 s of it). A `now`
action cannot beat about 3 s; speech-bound actions are planned ahead and land on their chunk when the answer is long enough. A
fixed multi-second tick hides nothing: critical wakes are event-driven (13.2). A budget breach is a defect to measure again, not
a reason to widen the numbers. Cost: about $0.008 per decision (the cache is written, never read: each call is a fresh process).
The numbers come from n = 11 final calls on one machine: a baseline to compare against, not a distribution.

### 18.5 Real-session validation

`.venv/Scripts/python.exe scripts/tool_brain_live_session.py --out DIR [--decider model] [--scenario shadow|active|timeline]`
boots an **isolated** Core (temp data and runtime roots, ephemeral loopback port, 17653/17654 refused), the real HTTP server,
`LocalCoreClient`, `build_tool_brain` as `jarvis/app.py` calls it, the ownership arbiter and file. `shadow`: decision, nothing
executed, owner stays `jarvis_direct`. `active`: a warm-up decision proves the owner (16), a published intent is decided and
a reversible op executes through the owner; then the decider is killed (errors: `decider_failing` after two failures; gone:
`decider_unavailable`) and the screen goes back to Jarvis, queue empty, scene untouched. `timeline` renders the recorded events
in the served page with headless Chrome over CDP. Stub decider by default; `--decider model` is paid (about 2 calls).

### 18.6 Public intake for semantic UI intents and cancellation (for `jarvis-presentation-interaction-mode` S08)

Entry condition of that deferred Slice: this task merged and this section at Level 3. `PresentationDisplaySink`
(`jarvis/core/presentation_display.py`: `publish(PresentationOutputIntent) -> DisplayReceipt`,
`withdraw_speculative(reason, *, correlation_id) -> int`) stays unchanged; S08's `ToolBrainDisplaySink` is a thin adapter over
`ToolBrainIntake` (`jarvis/runtime/tool_brain_intake.py`), swapped in on the line `display=DirectSceneDisplaySink(...)` of
`PresentationComposition.build`:

| Sink call | Intake call | Notes |
|---|---|---|
| `publish(intent)` | `submit(UiIntentDraft, conversation_id=, correlation_id=, urgent=)` -> `IntakeReceipt(accepted, code, intent_id, will_execute)` | map `reveal_prepared` -> kind `reveal`, `show_attention` -> `attention`, `resource_refs` -> object refs, timing `now`; urgency `immediate` -> `urgent=True`. The Tool Brain stays the owner of tools, ids and timing. Never raises: `tool_brain_off`, `invalid_intent`, `too_many_intents` are receipts |
| `withdraw_speculative(reason, correlation_id=)` | `withdraw(reason, correlation_id=)` -> count | cancels queued actions of the not-yet-shown intents (`intent_withdrawn`), the decider stops seeing them, a decision in flight cannot re-queue them; an intent already on screen is not counted and nothing is undone |

`will_execute` is true only when the mode is `active` and the screen is the Tool Brain's (`ToolBrainRuntime.can_execute`).
When false, the sink must keep the direct path (`DirectSceneDisplaySink`): exactly one executor ever acts. The intake does not
validate refs (the decider does, `ref_refusals`), registers into the same `UiIntentRegistry` Jarvis's intents use, and wakes the
runtime with class `ui_intent`. **Process boundary (S08's first task)**: the intake is a Core-side object; the presentation
composition runs in the voice process, so S08 adds a thin authenticated Core route over these two methods (not `POST
/v1/ui-intents`: that is Jarvis's tool route and refuses without a turn in flight). `tests/unit/test_tool_brain_intake.py` holds
a witness `ToolBrainDisplaySink` proving sufficiency on the real stack.

### 18.7 Rollout: default ownership migration, rollback

`JARVIS_TOOL_BRAIN` is the single switch and **its default stays `off`**: this task ships the capability, the Human flips it
after acceptance (a Human check, not a code change). Path, one step at a time, each step reversible by the previous value:

1. `off` (today, default): nothing built, Jarvis executes UI tools as always.
2. `shadow`: the Tool Brain decides and records (conversation timeline lane, `runtime.decisions()`), executes nothing, Jarvis
   keeps the screen. Gate to move on: use it for real conversations for a few days; every decision is understandable on the
   timeline; `invalid_output` / `failed` stay rare; cost and latency as 18.4; no unexpected `would_apply` on a destructive tool.
3. `active`: queue + executor + ownership. The Tool Brain owns the screen only after one completed healthy decision; Jarvis's
   screen-action tools are then refused `ui_delegated`; any outage hands the screen back (16) and is on the timeline.
   Gate to keep it: the replay and the real-session checks still pass on the Human's machine, perceived synchronization is
   accepted.

Rollback: set `JARVIS_TOOL_BRAIN=shadow` or `off` and restart Core (the setting is read at start). Ownership returns to Jarvis
at once (the arbiter publishes `jarvis_direct` on shutdown; a missing or stale `runtime/tool-brain-ownership.json` also means
Jarvis, at most 20 s after a crash). Nothing persists to clean: the queue is in memory. A second brain on the screen is
impossible by construction (executor gate + `ui_delegated`). Dependency to remember: `active` needs the configured CLI to be
Claude with a native executable, else the Tool Brain is `unavailable` and Jarvis keeps the screen.

### 18.8 Extension points (not built here)

Non-UI tool delegation: a new `ExecutionAdapter` plus `ToolMeta` facts (section 14.6) and its own guardrail class; out of scope
for V1 on purpose. A faster or trained decider: implement `ToolBrainDecider` (13.1); the recorded `model-calls.json` of
`--live --out` runs are the corpus, `call_stats` and the replay invariants are the acceptance gate.

### 18.9 Known limits

Core still has no speech projection (13.4), so real speech-bound behavior is proven by the replay only; the first intent after
an `active` start belongs to Jarvis until the owner is proven; the open S8 items (static Jarvis prompt wording about archiving,
speculative staging bypassing the gate, a 20 s window after a Core crash restarted in `off`, check-then-act windows,
"hide gradually") are unchanged; a redundant proposal for an effect already on screen is still queued (idempotent).

## 19. Remotion agent verbs: ownership (jarvis-remotion-presentation-integration, Slice 21)

The Tool Brain never executes the `jarvis-remotion` tools: they are `registration = "jarvis"` brain tools without a `ui_surface`, outside the scene capability adapters
(section 15). Ownership is enforced where the gesture is made, with the mechanisms this contract already relies on:

| Question | Owner / mechanism |
| --- | --- |
| Who owns the state a verb changes? | Core (capability, render jobs, imports, presentations); the Control Center cards stay the one UI owner. The tools call the same Core routes. |
| Who may start an install, export, import, trial or source edit? | Only an addressed user turn: the Control Center attests it (`presentation_studio_turn.py`); a turn Core opens alone (`source: system`) or a non-addressed turn is refused before any Core call (`remotion_user_turn_required`, `presentation_studio_source_request_user_only`). Ambient lane and Tool Brain wakes are never an addressed user turn. |
| Who may touch a stage object of the playback? | Unchanged: `studio_owned` in `tool_brain_executor.py` (section 16); none of the new verbs writes the scene. |
| Who acknowledges the unsandboxed Studio scene, a licence, or picks the engine? | The user, in the page. No tool has these arguments; Core also refuses `licence_ack` from any actor but `user`. |
| Where is it proven? | `tests/unit/test_remotion_mcp_tools.py`, `test_remotion_mcp_server.py`, `test_remotion_mcp_ownership.py`; real-model traces in the handoff `evidence/` index. |

## 20. Migration to the Symphonia UI Brain: Tool Brain pieces as UI capability handlers (maestro-brains-v1, Slice 05)

Human decision H4 (Symphonia task `maestro-brains-v1`): the UI Brain is a **full Symphonia agent** (the one bound to the
`maestro_ui` role, graph node `tool_brain`). It perceives and acts on Maestro's screen through seven Maestro actions on
the existing long-poll (Symphonia `maestro-interface.md` § 8.7, `maestro-brains.md` § 12). This contract's pieces become
the **Maestro-side handlers** of those capabilities (`jarvis/runtime/maestro_ui_capabilities.py`); fresh validation before
any mutation stays here. Client-side doc: `docs/maestro-brains.md` § UI Brain.

| UI capability | Built on (this contract) | Notes |
| --- | --- | --- |
| `ui_perceive` | `read_ui_state` + `build_perception` (§9), `StateRef` (§8) as `state` | `include` drops `scene` / `board` / `surfaces`; `focus_id` adds `get_information_on` within the byte budget; the local `queue` / `speech` seams are removed (not this path) |
| `ui_inspect` | `INSPECTION_READS` (§9): `get_information_on`, `list_related`, `get_available_actions` | `actions` is projected onto UI capabilities and ops (`ACTION_PROJECTION`); irreversible tools (`scene_archive`, links) are not capabilities and are not listed; a refused read is `error` with its code (`unknown_id`…) |
| `ui_prefabs` | Core `PrefabService.search` (the read behind `prefab_search`) | `{items[{prefab_id, version, title, data_keys}], total}` |
| `ui_present` | NEW plans run by `run_scene_plan` (§14.4, `SceneService.apply_if`, actor `brain`): `upsert_object` window (text card or prefab window), artifact `upsert_object` / `attach_artifact` (`near_id`); `SurfaceAdapter("surface_open")` (§15) | `replaces_id` HIDES through `SceneUpdateObjectAdapter`, never archives; a failed hide after a successful creation is `error` `replaced_not_hidden` naming both ids |
| `ui_arrange` | `SceneUpdateManyAdapter` (show/hide/fold/unfold, `selection_too_broad` kept), `ScenePinAdapter`, `SceneUpdateObjectAdapter` (move/resize: one object), a `raise` plan (`patch_selection` to the top layer) | never deletes |
| `ui_focus` | `browser_surface.plan_bring_forward` (extracted from `plan_focus`: object focus / reveal), `SurfaceAdapter("surface_focus")`, `BoardSwitchAdapter` (`board_switch`), `attach_signal` (attention) | attention on a Board is `invalid_arguments` |
| `ui_surface` | `SurfaceAdapter`: `surface_open` (in place), `surface_scroll`, `surface_history`, `surface_zoom` | `direction` carries the zoom action |

Every mutator runs the executor's step 4 (§14.4) without the queue: fresh `read_ui_state`; scene not served →
`unavailable` `scene_unavailable`; `observed` vs fresh state (`stale_scene_epoch`, `stale_active_board`; an older
revision is NOT a refusal); `validate_call` of the owner tool (state-constrained ids, owner codes); then the adapter.
`REFUSED` → action `error` with the owner's code; `UNAVAILABLE` → `unavailable`. Results are exactly the contract's
(`{outcome, …, state}` with the fresh `StateRef` after the write).

**What does NOT migrate.** The local Claude CLI decider (§13), the action queue and its triggers (§14.2-14.3), the speech
coupling (S4) and the destructive guard (§16.3) are not on the Brain path: the UI Brain decides in Symphonia, one call at
a time, and Symphonia bounds its mutations per run (`max_mutations_per_run`). The local Tool Brain stays under its legacy
`off|shadow|active` mode until the Symphonia Slice 07 decides its retirement.

**One owner (amends §16).** While Symphonia's brains read model says the UI role is `bound` (published by the Symphonia
connection in `runtime/maestro-ui-brain.json`, TTL 120 s, fail-safe to "not bound"): `decide(...)` answers
`jarvis_direct` / `ui_brain_bound` for the local Tool Brain (its executor stays closed; not a fallback), and
`DelegationGate` refuses `ui_delegated` EVERY Jarvis screen-writing tool (`ui_brain_write_tools`: `ui_surface` set and
side effect other than `read`, content creation included — the UI Brain owns presentation, D011). Reads stay. Tests:
`tests/unit/test_maestro_ui_capabilities.py`, `tests/unit/test_maestro_ui_ownership.py`.
