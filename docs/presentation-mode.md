# Presentation mode — index and owner map

Entry page for everything PRESENTATION. It **holds no contract of its own**: each
row points at the page or module that owns the rule. When this page and an owner
disagree, the owner wins and this page is stale. The Presentation **Studio**
(authored, editable, presentable decks; a different thing from this interaction
mode, which it consumes) is indexed in [presentation-studio.md](presentation-studio.md).

Status: Level 2 (index + owner map). The reveal path is Level 3: contract test
`tests/unit/test_presentation_staging_contract.py`. The Voice mode feed is
Level 3: contract in [interaction-mode.md](interaction-mode.md) › *The mode
follower*, tests `tests/unit/test_interaction_mode_follower.py`. The output
intent and display sink are Level 3: contract in
[presentation-response-policy.md](presentation-response-policy.md) › *Output
intent and display sink*, tests `tests/unit/test_presentation_intent.py`.

History: built by the 2026-09 handoff (`jarvis-presentation-interaction-mode-2026-09`,
decisions **D01–D14**); consolidated by the 2026-10 handoff
`jarvis-presentation-interaction-mode` (decisions **HD1–HD14**). The two lists are
different; the mapping is below. Code comments keep citing D01–D14 and are not
renumbered.

## Contract pages

| Page | Owns |
| --- | --- |
| [interaction-mode.md](interaction-mode.md) | the three modes, output disposition, the policy matrix, the control plane (Core service, routes, `interaction.mode.changed`; the mode derived from the Board type, Slice 01b; no mode control on screen since Slice 02 of the wheel/Dossier refactor, the Board card shows the type) |
| [presentation-audio-capture.md](presentation-audio-capture.md) | microphone ownership in PRESENTATION, explicit-address triggers (wake word, manual key) |
| [presentation-ambient-lane.md](presentation-ambient-lane.md) | continuous room speech → recent text, ambient triggers |
| [presentation-working-set.md](presentation-working-set.md) | the session working set and transcript tail, bounds, pruning |
| [presentation-addressed-turn.md](presentation-addressed-turn.md) | the addressed window and turn, its plan, the brain-context projection |
| [presentation-response-policy.md](presentation-response-policy.md) | the situation classifier and the speech gate (silence as success); the output intent and display sink |
| [presentation-speculative-preparation.md](presentation-speculative-preparation.md) | the speculative lane, capability table, hidden staging and **reveal** |
| [presentation-attention.md](presentation-attention.md) | fact-check attention: card, cue, never speech |

Neighbours owned elsewhere: Board persistence of the mode —
[boards.md](boards.md); the canonical timeline — [conversation-events.md](conversation-events.md);
the scene and its tools — [scene-model.md](scene-model.md),
[mcp/tool-contract.md](mcp/tool-contract.md); durable writes and operations —
[OPERATIONS.md](OPERATIONS.md); acceptance — [ACCEPTANCE_STATUS.md](ACCEPTANCE_STATUS.md).

## Owner map

One owner per concept. Reuse it; do not build a second one.

| Concept | Owner (module › symbol) | Contract |
| --- | --- | --- |
| Mode vocabulary | `domain/interaction_mode.py` › `InteractionMode`, `DEFAULT_INTERACTION_MODE`, `behaving_interaction_mode` | [interaction-mode.md](interaction-mode.md) |
| Live mode (Core) | `core/interaction_mode.py` › `InteractionModeService.request` / `add_listener`; event `interaction.mode.changed` | [interaction-mode.md](interaction-mode.md) › Control plane |
| Mode of a Board | nothing stored: the fixed Board type (`board_kind`) designates it (`board_kind_mode`), applied by `BoardService` at Core start and on every switch; no other writer but a transient Studio run | [boards.md](boards.md) › *Board type* |
| Voice copy of the mode | `runtime/interaction_mode_observer.py` › `InteractionModeObserver` (epoch + revision guard), fed for the life of the process by `follow_core_mode` (owned by `PersistentVoiceRuntime.run`, every architecture); `SpeechScheduler` also feeds it during a session | [interaction-mode.md](interaction-mode.md) |
| Brain mode hint | `adapters/control_center_brain.py` › `_turn_context` (mode in the turn context); `runtime/control_center.py` › `BRIEF_PRESENTATION_MODE` | [interaction-mode.md](interaction-mode.md) |
| Composition | `app.py` › `_presentation_composition`; `runtime/presentation_runtime.py` › `PresentationComposition.build`, `PresentationCoordinator` | [presentation-audio-capture.md](presentation-audio-capture.md) |
| Explicit address | `domain/explicit_address.py`; `runtime/explicit_address_lane.py` › `ExplicitAddressLane` | [presentation-audio-capture.md](presentation-audio-capture.md) |
| Address by name (« Jarvis », « Maestro », decision D8) | `domain/address_name.py` › `ADDRESS_NAMES`, `mentions_address_name`, `opens_with_address_name` (vocative, classifier, sleep commands, echo filter, cue follower, reflex tokens) | [presentation-addressed-turn.md](presentation-addressed-turn.md) § 12; [symphonia-assistant-mode.md](symphonia-assistant-mode.md) › *Règle du nom* |
| Addressed window / turn | `domain/presentation_addressed_turn.py`; `core/presentation_addressed_turn.py` | [presentation-addressed-turn.md](presentation-addressed-turn.md) |
| Ambient lane | `runtime/ambient_lane.py` › `AmbientIngestionLane`; `domain/ambient_observation.py` | [presentation-ambient-lane.md](presentation-ambient-lane.md) |
| Working set | `domain/presentation_working_set.py`; `core/presentation_working_set.py` › `PresentationWorkingSetStore` | [presentation-working-set.md](presentation-working-set.md) |
| Brain turn and context | `protocol/client.py` › `submit_brain_turn`; `domain/v2.py` › `BrainTurnInput`; `domain/brain_context.py` › `BrainContext` | — (code) |
| Speculative lane | `domain/presentation_speculative.py` (capability table); `core/presentation_speculative.py` › `PresentationSpeculativeService` | [presentation-speculative-preparation.md](presentation-speculative-preparation.md) |
| Preparation runner | `runtime/presentation_preparation.py` (restricted `ClaudeLocalAgent`) | [presentation-speculative-preparation.md](presentation-speculative-preparation.md) |
| Hidden staging and reveal | `HiddenSceneStager` (core port) → `LedgeredSceneStager` → `runtime/presentation_staging.py` › `DisplaySceneStager` → `SceneDisplayTools` | [presentation-speculative-preparation.md](presentation-speculative-preparation.md) › Reveal path |
| Scene tools | `runtime/display_mcp.py` › `SceneDisplayTools.create_object(visibility=)`, `update_object(visibility=)`, `archive` — there is **no** `set_visibility` | [mcp/tool-contract.md](mcp/tool-contract.md) |
| Output intent (semantic manifestation) | `domain/presentation_intent.py` › `PresentationOutputIntent`, `intent_for_plan`, `intent_for_attention` | [presentation-response-policy.md](presentation-response-policy.md) › Output intent and display sink |
| Display sink | `core/presentation_display.py` › `PresentationDisplaySink` (port), `PresentationDisplayPublisher`; adapter `runtime/presentation_display_sink.py` › `DirectSceneDisplaySink` (Tool Brain replaces it in 08) | [presentation-response-policy.md](presentation-response-policy.md) › Output intent and display sink |
| Speech manifestation | `runtime/presentation_speech_gate.py` › `PresentationSpeechGate.admit`, enforced in `SpeechScheduler._enqueue` | [presentation-response-policy.md](presentation-response-policy.md) |
| Attention | `domain/presentation_attention.py` › `decide_attention`; `core/presentation_attention.py` › `PresentationAttentionService` | [presentation-attention.md](presentation-attention.md) |
| Canonical timeline | `domain/conversation_events.py` (closed types, `_SPECS`); `runtime/conversation_event_forwarder.py`; Presentation adapter `runtime/presentation_timeline.py` › `PresentationTimeline` (lifecycle ports `PreparationLifecycle`, `AttentionLifecycle`; `system.mode.changed`, `system.attention.raised|cleared`, preparation `subagent.*`) | [conversation-events.md](conversation-events.md) › Presentation events |
| Remotion scene timeline (score anchors -> Player seek / play / pause; Core score stays master, the Player never triggers speech, a cue or a tool) | `domain/remotion_timeline.py` (`build_frame_map`, `target_segment`, `SegmentClock`); `core/presentation_studio_playback.py` (`timeline` of the view); browser `JarvisRemotionFrame.createTimelineFollower` | [presentation-studio.md](presentation-studio.md) › Remotion timeline bridge |
| Studio playback roles (Jarvis-presenter runs outside PRESENTATION) | `domain/presentation_studio_roles.py` › `requirements`, `plan_mode_entry`, `decide_restore`, `ScoreLineNotice`; source `presentation_studio_run` is not persisted by `BoardService` | [presentation-studio.md](presentation-studio.md) › Playback roles and speech authority |
| Voice → Control Center status | `runtime/visual_signals.py` › `VisualSignalBus.presentation` (`.voice_presentation`), written by `PresentationCoordinator.presentation_report`; read by `ControlCenter._presentation_report` (`/api/status.presentation`) | [OPERATIONS.md](OPERATIONS.md) › Relevé PRESENTATION |

## Decision numbering: HD ↔ D

| 2026-10 (HD) | 2026-09 (D) | Exists today | Gap → Slice (2026-10 handoff) |
| --- | --- | --- | --- |
| HD1 separate foundation | — | separate tasks | prefab not on `main` → 09 (deferred) |
| HD2 mode ≠ voice architecture | D01, D02 | same mode on every continuous architecture; legacy refused by precondition, at the mode change | **02 (fixed)**: process-lifetime mode follower |
| HD3 ambient has no authority | D03 | lane structurally separate; `BrainTurnInput` refuses AMBIENT | realtime path routes room speech as ADDRESSED/UNCERTAIN → 04 |
| HD4 explicit address wins | D04, D05 | arm preempts speculative; reserved slots | spoken wake suspended in an active session → vocative rule, 04 |
| HD5 fresh vs enriched | D06 | tail written before enrichment; projection built | projection never transported; deaf lane never prunes → 05 |
| HD6 background bounded | D07, D08 | pool, preemption, timeouts | pool size, unreachable capabilities → 06; invisible in timeline → 10 |
| HD7 manifest conservative | D09 | `AMBIENT_OBSERVATION` silent; matrix validated at construction | — |
| HD8 visual commands silent | D09, D10 | gate withholds | reveal broken in production → **01 (fixed)** |
| HD9 questions may speak | D10 | gate admits | answer lacks room context → 05 |
| HD10 discreet contradictions | D11 | judge + card + cue | same tone as failure → 10 |
| HD11 Tool Brain owns UI | D12 (partly) | no Tool Brain in code | semantic intent + sink port → 07; adapter → 08 (deferred) |
| HD12 Scene/Prefab visuals | D12 | stager via `SceneDisplayTools` (`artifact`) | prefab windows → 09 (deferred) |
| HD13 recording orthogonal | D13 | memory-only ambient; recording never counted | transcript text in the trace → 04, 11 |
| HD14 canonical observability | — (2026-09 D14 = SIMPLE regression boundary, still binding) | trace only | → 10 |

## Gaps by Slice

| Slice | Gap closed | Status |
| --- | --- | --- |
| 01 | `DisplaySceneStager.reveal` called the removed `set_visibility`; doubles hid it | **done** — `update_object(visibility="visible")` + contract test |
| 02 | process-lifetime mode follower in Voice; legacy refusal at the mode change | **done** — `follow_core_mode` owned by `PersistentVoiceRuntime.run`; `test_interaction_mode_follower.py` |
| 03 | Control Center renders the presentation status block (after 10) | open |
| 04 | brain-turn authority in an active session (explicit window or vocative); no room text in the trace | open |
| 05 | bounded presentation context on the brain-turn path; deaf-lane pruning | open |
| 06 | default pool 2 + 1 reserved, configurable; unreachable capabilities documented | open |
| 07 | `PresentationOutputIntent` + `PresentationDisplaySink` port, direct scene adapter | **done** — `show_prepared` publishes through the sink; `test_presentation_intent.py` |
| 08 | Tool Brain adapter | deferred until Tool Brain is on `main`; the public intake it writes against (semantic UI intent, `withdraw_speculative` = queue cancellation, `will_execute` for the fallback) is Level 3 in [tool-brain-contracts.md](tool-brain-contracts.md) section 18.6 (`runtime/tool_brain_intake.py`) |
| 09 | prefab staging | deferred until the scene/prefab foundation is on `main` |
| 10 | canonical timeline events, `stats()` in `/api/status`, distinct attention cue | open |
| 11 | deterministic scenario suite, privacy hardening | **delivered** — `tests/integration/test_presentation_scenarios.py` (scenarios 1-12, SIMPLE identity, planted-phrase sweep, latency under load); `tests/unit/test_dropped_transcript_privacy.py`; awaiting critical QA |

Update the Status column when a Slice lands; leave the rows.

## Known limitations (Slice 11, R6 of the task's resolved architecture)

- The addressed classifier is French-only and lexical; the vocative is prefix-only ("Jarvis, ...").
- Ambient transcription exists only on an OpenAI voice stack; elsewhere the lane is deaf and only explicit address works.
- The manual key arms an address window instead of stopping the session; a bare "oui" is room speech.
- A lost or corrupt staged-object ledger leaks hidden scene objects (overflow beyond 16 ids is only logged).
- The brain's `conversation` profile keeps the brief, room speech included, in the CLI session log; a brain answer that quotes the room is persisted like any answer.
- A brain-side reveal bypasses `use_resource`; preparation sub-agents are visible in the timeline only, not `CoreWork` items.
- Visual actions go through `PresentationDisplaySink` to `DirectSceneDisplaySink`; the Tool Brain (08) and prefab-backed resources (09) are deferred.
- Latency evidence is on fakes: loaded p50 within max(10 %, 5 ms) of quiet and loaded p95 under an absolute 20 ms ceiling (median of 5 runs; wall-clock, so absolute rather than a ratio). The real-host measurement is deferred to `HV-PRESENTATION-E2E-01`.
