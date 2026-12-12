# Voice lifecycle: Off / Sleep / Active (product contract)

**Status:** contract, level 3 (implementation `jarvis/runtime/voice_lifecycle.py` + conformance tests).
**Introduced:** task `jarvis-presentation-edition-v1-2`, Slice 05.
**Builds on:** [chat.md](chat.md) › *Voice channel* (chat lock), [product-install.md](product-install.md) › *Launcher*,
[settings/voice-audio.md](settings/voice-audio.md) (wake word section), [OPERATIONS.md](OPERATIONS.md) (wake word
install and trace codes).

The **application** lifecycle and the **voice** lifecycle are two things. Opening JARVIS (the launcher, or
`core` + `control-center` in development) means JARVIS runs: Core, the Control Center and the Chat are available.
The voice is a separate, optional surface with three product states. They are a **projection** of internal states
that already exist; no second state machine is added.

| Product state | What is true | Internal facts it is projected from |
| --- | --- | --- |
| **Off** | the user chose « voix coupée »; the Voice process is not started (or has stopped); no microphone and no wake listener are open | `voice_lifecycle.preference == "off"` in `control-center-settings.json`; no Voice heartbeat |
| **Sleep** (default) | Voice runs in `background`, waiting for a wake: the manual key (F9 by default) always; the spoken wake word only when the `wake_word` block enables it **and** its engine is present on this machine | Voice heartbeat fresh, `.voice_runtime.runtime_state == "background"` |
| **Active** | a voice session is open (`connecting` or `active`), the Chat is locked (`chat_input_locked`, unchanged) | `.voice_runtime.runtime_state in {connecting, active}` |

When an active interaction ends, Voice returns to `background` by its existing rules (idle timeout, key, « Passer au
chat »): that is Sleep again. With GPT-Live (Duplex) that product state **Sleep** has two levels, IDLE then SLEEP,
described in the next section. Transitions and degraded reasons are said, never guessed:

| `state` | `code` | Meaning |
| --- | --- | --- |
| `starting` | `voice_starting` | Sleep wanted, the launcher started Voice, no heartbeat yet |
| `stopping` | `voice_stopping` | Off wanted, Voice still beats (it releases within a second) |
| `degraded` | `voice_provider_key_missing` | no key for the provider of the chosen voice stack: Voice is **not started** (no crash loop) |
| `degraded` | `voice_configuration_invalid` | the voice architecture/stack cannot be resolved (same check as Voice) |
| `degraded` | `voice_crash_loop` | Voice died `MAX_RESTARTS` times and was abandoned; switching Off then on again retries |
| `degraded` | `voice_runtime_error` | Voice reports `error` |
| `degraded` | `voice_not_launched` | the launcher runs without Voice (`JARVIS_LAUNCH_VOICE=0`) |
| `degraded` | `voice_preference_unreadable` | the stored block is present but unreadable: Voice is held (no microphone) until the user switches |
| `not_running` | `voice_not_running` | no launcher (development, `full` edition) and no Voice heartbeat: the voice is on, but Voice must be relaunched by hand (a fact, not a failure) |
| `off` | `voice_off` | user choice |

## Active, IDLE and SLEEP with GPT-Live (user request 2026-10-29)

Off / Sleep / Active above is the **product** contract (what the user can switch and what the Control Center says).
With GPT-Live (`voice_architecture` Duplex) the product state **Sleep** (`runtime_state == "background"`, no provider
session) is refined into two **rest levels** held by the Voice process
([`jarvis/domain/voice_rest.py`](../jarvis/domain/voice_rest.py)); `VoiceLifecycleState` is unchanged, so Core, the
Chat lock and the lifecycle projection above read exactly what they read before. The level is published as
`.voice_runtime.rest_level` (`idle` / `sleep`, `null` outside `background`) and in `.voice_state`.

| Level | Provider session | Local microphone | What reopens a session | Orb (`.voice_state`) |
| --- | --- | --- | --- | --- |
| **ACTIVE** | open (billed) | the session's | — | `waiting` / `listening` / `thinking` / `speaking` |
| **IDLE** | **closed** | open: wake word, key and **speech detector** | « Hey Jarvis » / F9 (always first), **the user speaking** (VAD, owner voice if Solo Owner), the end of a whole task | `idle` (the usual rest look; nothing is shown as listening without an address) |
| **SLEEP** | closed | open: wake word and key only | « Hey Jarvis » / F9, the end of a whole task. **Not** speech | `sleep` (gray) |

Transitions (delays are settings, see below; defaults 10 s and 30 s):

1. **ACTIVE → IDLE** after `idle_timeout_s` (10 s) without the user speaking nor JARVIS speaking
   (`PersistentVoiceRuntime.check_timeout`, ticked every second). The session is closed (`mute(IDLE)`), so the provider
   stops billing. What used to hold a session open is now bounded: the delay restarts while the user speaks or an
   output plays, but a « safe point » that never comes (sensor unknown, immediate continuation pending) holds it at
   most `IDLE_SAFE_POINT_MAX_S` (15 s), and the brain working no longer holds it at all (the end of the task wakes
   the voice, below).
2. **IDLE → ACTIVE by speech.** While IDLE the wake listener's own microphone stream also feeds a local detector
   ([`jarvis/audio/idle_speech.py`](../jarvis/audio/idle_speech.py)): an adaptive-floor energy gate, at least 4 voiced
   frames out of 8 (80 ms each). With Solo Owner configured, only the owner's voice (the local speaker verifier)
   confirms; without a verifier Solo Owner disables this path (`idle_speech_needs_owner_verifier`) instead of falling
   back to the open room. On confirmation the run loop waits `SPEECH_WAKE_GRACE_S` (1 s): if « Hey Jarvis » (or F9)
   arrives in that time it is handled as a wake, with its greeting — **the wake word always takes precedence**.
   Otherwise `activate(trigger="speech")` reopens the session and hands it the **buffered speech** (1.2 s of lead-in
   plus everything heard while the session connected, at most 6 s, resampled to the session rate and queued ahead of
   the live microphone, `SoundDeviceRealtimeAudio.prime_input`) so the first words are not lost. No greeting, and it
   does not push SLEEP back: the usual addressing decides whether the speech was for JARVIS (otherwise 10 s later the
   session closes again).
3. **IDLE → SLEEP** after `sleep_timeout_s` (30 s) of **total** inactivity — measured from the last real engagement
   (a wake, an addressed turn, JARVIS speaking), so 20 s after entering IDLE with the defaults. The orb turns gray
   and the speech detector is disarmed: from now on only « Hey Jarvis », F9 or the end of a whole task reopens.
   A session closed by an explicit user mute (key, « Passer au chat »), by an error or by a Board switch rests
   directly in SLEEP.
4. **IDLE / SLEEP → ACTIVE by the end of a whole task.** While the voice rests, `CompletionWatcher`
   ([`jarvis/runtime/completion_watch.py`](../jarvis/runtime/completion_watch.py)) keeps the Core event stream open
   and retains one thing: a durable brain `result` / `error` speech request (`is_task_completion_speech`). Voice then
   opens a session (`activate(trigger="completion")`, no greeting, SLEEP clock restarts) and
   `SpeechScheduler.announce_missed_result` says it with the same speech id, bound to the new session's current
   intent. Then the normal timers apply. This also holds after a manual mute (F9, « Passer au chat »): the user's rule is
   « I only wake on Hey Jarvis or on a whole-task notification », which amends Decision 33. Only the voice switched Off
   (no Voice process) never wakes.

### Speaking keeps the conversation (user report 2026-12-04)

In continuous mode a sentence is judged against the **engagement window** (30 s,
`RealtimeConversationBridge.engagement_window_s`): outside it, a sentence that does not name the
assistant is `uncertain`, and the Symphonia PA brain drops uncertain turns (`core.brain.symphonia.uncertain_dropped`).
The window used to run from the last addressed turn / JARVIS speech / wake only, so a long explanation
ended outside it and was lost, and every retry was lost the same way while the orb stayed blue
(14 sentences in a week, trace of 2026-11-28 → 2026-12-04). Now:

- the user's voice captured **during** an engaged conversation extends the window from the last word
  (`_note_user_voice` → `_voice_engaged_at`), at most `VOICE_ENGAGEMENT_MAX_S` (180 s) after the last real
  exchange, so a neighbouring conversation cannot hold it forever; a voice heard outside the window never
  re-engages by itself;
- the session's inactivity timeout (`check_timeout`, every architecture) restarts while that voice is
  heard and its sentence is not yet transcribed (`user_voice_holds_session`); once transcribed, its
  addressing decides (Decision 10 unchanged). In Solo Owner only the owner's voice holds;
- « Maestro » counts as the assistant's name like « Jarvis » (`jarvis/domain/address_name.py`), and leading
  hesitations (« euh », « bah ») no longer hide an imperative request (`without_leading_fillers`).

### Maestro: one sleep timer from the last word (user cards 2026-12-07)

Two clocks used to decide whether Maestro (assistant mode, then forced to `continuous_brain`; Duplex GPT-Live by default since 2026-12-08) still listened
without its name: the session inactivity delay (`active_timeout_s`, « Mise en veille après inactivité », 90 s by
default) and the bridge's engagement window (30 s). Outside the window a sentence without « Maestro » is `uncertain`
and the PA drops it, while the orb stayed the same blue (`visual_idle` published `waiting`): the person waited for a
slow answer, the window lapsed under her, and she had to repeat herself with « Maestro ». In assistant mode there is
now **one** timer:

- **Value**: the « Mise en veille après inactivité » setting, **5 minutes** by default for Maestro
  (`assistant_containment.maestro_sleep_timeout`: stored setting, then `JARVIS_ACTIVE_TIMEOUT_S`, then
  `MAESTRO_SLEEP_TIMEOUT_S` = 300 s). A stored 90 s is the local default the Control Center copies into the settings
  file on any save, not a choice, so it reads as 300 s; `0` (« jamais ») keeps the session open and the window at
  300 s. The same value closes the session **and** bounds the engagement window (`engagement_window_s`), so « the
  session listens » and « no need to say Maestro » no longer diverge. Outside assistant mode nothing changes (30 s).
- **Measured from the last word**, the person's or Maestro's: an addressed turn, the end of Maestro's speech
  (`realtime.response_done`), the person's voice during the conversation (rules above, Decision 10 unchanged: a
  voice heard outside the window never re-engages by itself, and the voice alone extends at most
  `VOICE_ENGAGEMENT_MAX_S` after the last exchange).
- **Duplex (assistant mode default since 2026-12-08)**: the same timer replaces the Duplex IDLE delay (10 s). GPT-Live
  over WebSocket has no provider standby, so an open session is billed as active (0.05 $/min): the session closes at
  most `session_close_after_s` after the last word, and « jamais » (`0`) falls back to 300 s for a Live session
  (`assistant_containment.live_session_close_after`, trace `voice.assistant_mode.sleep_timer`;
  [symphonia-assistant-mode.md](symphonia-assistant-mode.md) § 5 bis).
- **Suspended while Maestro speaks**: `RealtimeConversationBridge._engaged()` is true while output is live, and
  `PersistentVoiceRuntime.check_timeout` restarts the inactivity delay while the bridge reports `output_live` (every
  architecture except Duplex, which has its own output evidence). A late answer therefore puts Maestro back to active
  listening, and the timer restarts at the end of its speech, never at its start.
- **Visible sleep** (`visible_sleep`, assistant mode only): whenever the name is needed — session in the background,
  or session open but the window lapsed — the orb shows `sleep` (the existing gray, `STATE_COLORS.sleep`), never the
  blue of active listening (`waiting`). The supervision tick (`_refresh_engagement_visual`) follows the window, which
  lapses without any event; a voice that does not name Maestro does not turn it green. The drawing itself is
  unchanged (fixture `orb_activity_v1.json` shared byte for byte with Symphonia): a dimmer « sleep » glow would be a
  fixture change on both sides.

### Cutting Maestro off (user card 2026-12-07)

The acoustic barge-in (`_on_near_end` → provider `speech_started` → `_confirm_sustained_barge_in`) needs three proofs:
the echo guard open, the provider VAD still in speech after `barge_in_sustain_s` (0.9 s), and at least 350 ms of near
frames 6 dB above the predicted echo with no local gap over 300 ms. When one of them fails (`voice.barge_in_ignored`,
`voice.barge_in_rejected` with its `code`), the person's sentence was still transcribed and sent to the brain, but
**the playback was never cut by it**: she had to wait for the end. Now a final transcript cuts the speech still
playing (`_transcript_barge_in_evidence`, trace `voice.barge_in_by_transcript` with `evidence`) when all of these hold:

- it already passed the noise and echo filters (`noise_reason(near_playback=True)`, `EchoGuard`): Maestro's own
  sentence never cuts him nor becomes a turn;
- the segment began during Maestro's speech (`near_playback`) and output is still live; open room (`ACOUSTIC`) on the
  brain path — Solo Owner and direct conversation keep their own authority;
- proof that a person spoke: the assistant's name (« Maestro, attends »), or a voice confirmed by the local capture
  during the segment (`user_voice` signal: sustained near frames above the predicted echo). Without duplex capture
  there is no such proof and the acoustic path alone decides, as before.

The cut is the usual `_barge_in`: local stop first, the interrupted chain is blocked (`SpeechScheduler.note_interruption`),
so **what was not said is abandoned and nothing resumes by itself**; the sentence then goes to the brain as a normal
turn carrying `interrupted_speech_id`. This fallback cuts once the sentence is transcribed (after the provider's
end-of-speech silence), not at its first syllable: the immediate cut remains the acoustic path, whose thresholds are
unchanged (calibrated on real speakers, 2026-09-18).

### Phantom sentences (urgent user card 2026-12-07)

Sentences the person never said (« OK. », « Non pas. », « Il n'a pas. ») reached the PA as hers; a short « oui »
could validate an action in her place. Every path from a provider transcript to the brain goes through
`RealtimeConversationBridge._handle_admitted_transcript` → `_submit_brain_turn`, and « OK. » passed all of it:
`noise_reason` keeps any segment holding a `SHORT_INTERRUPTION_WORDS` word, `EchoGuard` ignores one-word segments,
the classifier makes any sentence of at most 8 words `addressed` while engaged, the engagement was extended by the
provider VAD alone, and no confidence nor local voice duration was asked for. Now (brain path of continuous mode):

- **Confidence**: the session asks the transcription model for token log-probabilities
  (`include: ["item.input_audio_transcription.logprobs"]`, only for a `*transcribe` model; `whisper-1` has none) and
  the transcript carries them (`logprobs`, `openai_realtime.transcript_logprobs`).
- **Short segments** (at most 2 words, hesitations excluded; `turn_filters.short_turn_reason`) are not sent when
  the mean confidence is under 60 % (`short_low_confidence`), when the duplex capture confirmed less than 300 ms of
  local voice during the segment (`short_without_local_voice`; no capture = no measure, criterion skipped), or during
  Maestro's speech or less than **4 s** after it when nothing measured a local voice (`short_near_playback`; no
  duplex capture). The assistant's name always wins (« oui Maestro »). Each refusal is traced
  `voice.transcript_dropped` with its `reason`, `since_playback_ms`, `voice_ms`, `mean_logprob`. A bare « oui » right
  after a question is sent when the duplex capture confirmed at least 300 ms of local voice (the person's choice,
  2026-12-08); without that proof it waits 4 s or needs the name. A short stop order (« stop », « attends », « chut ») said over Maestro with a
  confirmed local voice cuts his speech (`voice.barge_in_by_transcript`, `evidence: stop_word`) without becoming a
  turn. The Symphonia side (a short sentence never settles a pending question) is a separate change.
- **Engagement held by a real voice only**: the person's voice extends the window (rules above) only when the local
  capture confirmed it (`user_voice` signal), or the owner in Solo Owner; the provider VAD or a partial transcript
  alone no longer does. Without duplex capture the provider still decides, as before.
- **Evidence of each sent turn**: `voice.turn_evidence` (correlation id, item id, text, log-probabilities, mean,
  `near_playback`, `since_playback_ms`, `voice_ms`, addressing, WAV name), written when Core accepts the turn; and the
  segment's audio as heard by the provider, in WAV, under `<runtime root>/voice-evidence/`
  (`jarvis/runtime/voice_evidence.py`, kept in memory for the last 40 s by `SoundDeviceRealtimeAudio.recent_input`).
  **Privacy**: written for sent turns only (never for dropped room speech), never transmitted, outside git (the
  runtime root is ignored), bounded to the last 50 turns and 7 days, pruned at each write;
  `JARVIS_VOICE_EVIDENCE=0` turns it off (the trace line remains, without `wav`).

### A close the provider never confirms

Closing every 10 s exposes GPT-Live's `session.close` flakiness: measured on real GPT-Live, 3 closes out of 12 on the
code before this series (`569cd2cd`) and 5 out of 20 after it were never confirmed (`session.closed` missing after 5 s,
`unknown_reap_required`) — a provider behaviour, not caused by IDLE. The recovery is bounded and loop-free
(`PersistentVoiceRuntime._recover_unconfirmed_close`): Core's durable reaper owns it first (sideband attach, Voice
releases itself as soon as Core holds no unresolved Live session, and returns to the rest level it was closing to);
after `UNCONFIRMED_CLOSE_ACK_AFTER_S` (8 s) without result, Voice acknowledges the close in the user's place (same route
as the Control Center button, `operator_acknowledged`, traced `voice.live_close_auto_acknowledged`) because its websocket
is cut on our side and Core's single-unresolved-session index forbids any opening before. It then asks Core to settle
the voice ledger (`POST /v1/conversations/{id}/voice/session/settle`, only for an uncertain lifecycle), otherwise the next
bind is refused (`voice_ledger_bind_rejected`). Automatic openings (speech, end of task) never crash Voice: a failure is
traced `voice.unattended_activation_failed` and the voice rests.

### Evidence never kills the voice, and a crashed voice gives its session back

Canonical evidence (`VoiceObservationDispatcher`, `jarvis/runtime/voice_observations.py`) is a side channel: it never
fails the live session. A GPT-Live session bound while Voice is still connecting (75 s under disk load on 2026-12-12)
keeps buffering provider events until the bridge reads them, then the reader drains that backlog in one burst. Cumulative
facts are therefore coalesced while still unsent (received audio of one output, a usage snapshot, a partial playback
cursor: the newest value replaces its pending predecessor; the ledger accepts the sequence gap), the reader yields to the
loop every `READER_YIELD_EVERY` silent events, evidence past `MAX_PENDING` is dropped and journaled once
(`voice.observation_backlog`) while terminal control evidence always passes, `observe()` never raises into the provider
reader, and `LiveFrontendSession.stop()` never raises an evidence failure (`voice.live.evidence_close`, then the
control-only reconciliation). Before, a fixed 256 queue overflowed and the voice process exited with code 2.

A Voice that dies anyway must not lock its successor out:

- the primary owner identity names its process (`voice-<token>@<pid>:<creation time>`,
  `primary_incarnation_id`). Core's reaper remembers it before taking the session over and, once that precise process no
  longer exists (pid **and** creation time, `process_tree.ref_alive`), closes the session with evidence
  `owner_process_exited`: its only websocket died with it, and the provider closes a session whose connection is lost.
  Usage stays observed, never final; clients cannot post this evidence. Without it the relaunched Voice looped on
  `live_lease_held` while the sideband attach kept failing. A hard kill waits at most the 30 s lease.
- binding the next voice session settles a ledger session the dead Voice left open (`voice_state_close_required`) when
  Core's own Live lifecycle holds that session `STOPPED` (`voice.ledger.previous_session_settled`); without that proof
  the bind stays refused.

### Mute buttons (user card 2026-12-12, Slice 16)

Two round buttons « comme dans Teams » in Maestro's window, top-right, right of the live / Symphonia chip
([control-center-shell.md](control-center-shell.md) › *Zones*), shown while Voice runs, in local and assistant mode:

| Button | What it does | Where it is cut |
| --- | --- | --- |
| « Couper le micro » (`#muteMicrophone`) | Maestro hears **nothing**; the person talks to others; the session stays open, nothing restarts | `SoundDeviceRealtimeAudio` input callback: each captured block becomes the same length of silence **before** the duplex capture, the owner verifier and the send queue (so no near-voice signal, no barge-in, no green orb, no provider speech); the near-voice memory is forgotten and the echo gate closed without learning (`set_input_muted`). At rest: the wake word's microphone and the IDLE speech detector are suspended (`wakeword.suspend_for_active_session`, `_set_speech_listening(False)`); the **manual key stays armed** |
| « Couper le son » (`#muteSound`) | cuts Maestro's voice | a mute multiplier in `SoundDeviceRealtimeAudio._apply_gain`, separate from the barge-in gain (which `stop_output` resets to 1.0): the device plays silence in real time, so the playback cursor, barge-in truncation and end-of-speech proof stay right (a muted write is never `_write_incomplete`); the subtitles keep showing in sync |

- **State.** Held by `PersistentVoiceRuntime` (`set_microphone_muted`, `set_sound_muted`, `mute_report`), applied to
  the session's audio at once and re-applied to every new audio object (`activate`), so it **survives a session
  re-open**. It **resets to unmuted when Maestro (the Voice process) restarts**, a voice-stack switch included:
  `VisualSignalBus.reset()` at Voice start removes both files.
- **Mic mute and the timers (decision 2026-12-12).** Muted time counts as **silence**: the session closes to IDLE
  after the usual inactivity delay and IDLE falls to SLEEP as in a silent room, so a muted Maestro never keeps a
  billed GPT-Live session open. **Unmuting is an engagement**, like a wake: session open → inactivity delay re-armed;
  at rest → the wake word resumes and, where IDLE exists (Duplex rest levels with the speech detector), Voice goes
  back to IDLE with the SLEEP clock restarted, so the person simply speaks and the first words reopen the session
  (pre-roll). A key press or the end of a whole task still opens a session while muted: it opens muted.
- **Wire.** The window → `POST /api/voice/mute` `{"microphone": bool}` and/or `{"sound": bool}` (anything else:
  400 `voice_mute_invalid`; Voice not beating or older than the buttons: 409 `voice_mute_unavailable`, nothing
  written) → the Control Center writes the **whole wanted state** with a new `request_id` to
  `<runtime root>/.voice_mute_request` (a pending request is the base of the next one: two quick clicks never undo
  each other) → Voice (`jarvis/runtime/voice_mute.py`, `voice_mute_loop`, every 150 ms) applies it and publishes what
  it really applies to `.voice_mute` (`microphone`, `sound`, `request_id`) → `/api/status` `voice_mute`
  (`available`, `microphone`, `sound`, `pending`, `wanted`). The buttons show only what Voice applies; a request not
  yet applied shows the wanted state with `aria-busy` and « (en cours…) » in the name, never as done.
- **Visible.** `aria-pressed`, crossed icon and red ink when muted; name and `title` say what a click does
  (« Couper le micro » / « Rendre le micro »). A refused click is a toast and a console line.
- **Journal.** `voice.mute.requested` (Control Center), `voice.mute.refused` (`code`), `voice.mute.applied`,
  `voice.mute.microphone` / `voice.mute.sound` (`muted`, `source`, `runtime_state`, `rest_level`, `session_audio`),
  `voice.mute.request_invalid`, `voice.mute.apply_failed` (once per episode; Voice keeps running).
- **Tests.** `tests/unit/test_voice_mute.py` (real PortAudio callback, gain, runtime across a re-open, rest levels,
  the wire and its refusals), `tests/unit/test_voice_mute_browser.py` (Chrome: place, no overlap, states, click).

### Notifications: whole tasks only

Voice and Control Center report **only the end of a whole task**, never a sub-task nor an intermediate step, and
never the start of a task.

- Voice: `claude_local._push_notice` publishes the relay of a finished background task only when no other work is
  running (`AgentTaskTracker.whole_task_finished`: no running non-shell, non-ephemeral task). A sub-task finishing
  while the work continues is journaled `agent.unsolicited_result` with `held_subtask: true` and says nothing.
  Acknowledgements and progress are transient speech kinds and never wake the voice.
- Control Center: `agent.subagent.finished` carries `whole_task`; `background_events._classify` signals a successful
  completion (badge, toast) only when it is true (an older trace without the field counts as whole). A failure is
  always signalled: a task never dies in silence.

### Settings

`voice_architecture.config` (Duplex): `idle_timeout_s` (default 10, 5 to 3600) and `sleep_timeout_s` (default 30,
strictly greater than `idle_timeout_s`, at most 86400); Settings › Voice & audio › Conversation. Migration on read, no
schema bump (`voice_architecture_config.migrate_rest_timeouts`): a stored block with no `sleep_timeout_s` and
`idle_timeout_s` absent or equal to the old default (60 s, which closed the session) reads as 10 / 30; any other
`idle_timeout_s` is kept as the user's choice with SLEEP 20 s after it (30 s at least). The stored block is rewritten
only by the next save of the settings. The other architectures keep the single rest.
`JARVIS_IDLE_SPEECH=0` disables the speech-reopen path (wake word, key and end of task remain).

Limits: the speech detector lives in the openWakeWord own-stream detector (`OwnStreamWakeWordBackend`); with Porcupine or
no spoken wake word IDLE has no speech reopen (it still gives the orb its IDLE look for 20 s, then SLEEP).

## The one persisted preference

Block `voice_lifecycle` at the root of `runtime/control-center-settings.json` (no SQLite table, no migration):

```json
{"schema_version": 1, "preference": "sleep"}
```

- `sleep` is the default: a fresh profile (block **absent**) starts wake-ready.
- A block **present but unreadable** (not an object, another schema version, a value such as `"Off"`) reads as
  preference `unreadable` with a `problem` code (`voice_lifecycle_block_malformed`,
  `voice_lifecycle_stored_version_unreadable`, `voice_lifecycle_preference_invalid`). Every reader treats it like Off
  for the microphone: the launcher holds Voice (`voice_preference_unreadable`), Voice refuses to start or releases,
  the projection is `degraded` with a readable message, journaled once (`voice.lifecycle.state`, level warning, with
  `problem`). The switch rewrites a valid choice (QA rework m1).
- `off` survives every restart: nothing rewrites it but the user.
- Strict write (`apply_preference`): exactly `{"preference": "off" | "sleep"}`; refusals `voice_lifecycle_bad_payload`,
  `voice_lifecycle_preference_invalid` (header `X-Jarvis-Error-Code`). An unreadable stored block is **replaced**: it
  holds one choice only, and rewriting it is the way out.

## Who applies it

- **Launcher** (`product_launcher.py`): before starting Voice, `launch_decision` (preference, then the provider key
  through the same path Voice uses: `resolve_voice_composition` → stack → `credentials.secret_for`, `.env` included).
  Not wanted → Voice is *held* with its code, published in `launcher.json` (`roles.voice.held`), journaled
  `launcher.voice_held`. During the watch it re-reads the preference every `VOICE_GATE_EVERY_S` (1 s; the key only
  while Voice is not running): Off → `voice_stopping`, stop request, `child_stopped`; Sleep → `voice_released`,
  Voice started again (an abandoned Voice gets a fresh restart budget). A Voice exit while it is not wanted is not a
  crash (`voice_exited_held`). A Voice exit with code 0 is not a crash either, even when the Off that caused it was
  too short for the launcher to see (Off→Sleep in 0.25 s): `voice_exited_clean`, no crash restart consumed, and Voice
  is started again according to the **current** preference (QA rework m2). More than `VOICE_CLEAN_EXITS_MAX` (10)
  clean exits in 120 s still abandon it, so a Voice that would exit 0 in a loop does not spin forever.
  While Voice stops (`stop_role`, at most 15 + 5 s, measured 0.5 s) the watch loop waits (QA m3, accepted).
- **Without the launcher** (development, the `full` edition the user runs daily through `project jarvis`): the
  preference still applies to Voice itself (Off stops it, an unreadable block holds it), but nothing relaunches Voice
  after Sleep: the switch reads « à relancer » and the message says to relaunch Voice (or JARVIS); the Chat stays
  available. `project jarvis` and the user's scripts are unchanged (QA rework m4).
- **Voice** (`jarvis/app.py`): with `off` (or an unreadable block) persisted it exits 0 before composing anything
  (`voice.lifecycle.start_refused_off`); while running, `voice_lifecycle.run_until_released` returns on the launcher's
  stop request **or** on `off`, and the `finally` closes the session and the microphone (`voice.close()`,
  `voice.lifecycle.released` with `reason`). This also works without the launcher (development).
- **Quit** (« Quitter Maestro »): Control Center, Voice, then Core receive their stop request
  (`JARVIS_STOP_REQUEST_FILE`; Voice reads it since this Slice), 15 s grace, then `terminate`; each Job Object is
  closed, which ends Remotion, MCP servers and CLI children; ports are freed with their process.

## Surfaces

- `GET /api/voice/lifecycle` and the `voice_lifecycle` block of `GET /api/status`: `voice_lifecycle.project(...)`,
  `{preference, state, code, message, managed, voice_online, runtime_state, provider_key{present, provider, label,
  code}, wake{manual_key, manual_armed, voice_word{configured, provider, keyword, available, code, message, armed}},
  problem}`. Never optimistic: the answer to a POST is the projection re-read (`starting` / `stopping` until Voice's
  heartbeat confirms). The key value never leaves the server.
- `POST /api/voice/lifecycle` `{"preference": "off"|"sleep"}`: writes the block (`_write_settings`, other keys and
  secrets preserved), journals `voice.lifecycle.preference_saved {before, after, managed}`.
- JARVIS wheel (`control_center_jarvis_wheel.js`): line **Voix activée**, a `menuitemcheckbox` checked unless Off;
  its note is the server state (`coupée · OFF`, `veille · SLEEP`, `en conversation`, `démarrage…`, `arrêt…`,
  `indisponible`, `à relancer`) and its detail the message and code. Checked only for a readable `sleep`; with an
  unreadable choice a click writes `sleep`. One POST per click, 8 s deadline, a refusal is a toast plus
  `jarvis_wheel.voice_power_failed`.
- Main journey (V1.2 Slice 06): the Presentation home and Settings › Aide et assistance show a **Voix** line,
  `voiceLineOf(facts)` of the wheel module (Coupée / En veille / En conversation / Démarrage… / Arrêt… / Indisponible /
  À relancer, a plain hint, the code kept in the projection) with a button that calls the same `toggleVoice`; it is
  redrawn on the wheel's `jarvis:voice-line` event, never from a local state.
  The button is the useful action (`actionKind`, QA S06 m5): key missing gives Ajouter la cle vocale (Settings >
  Connexions > Fournisseurs); Voice not launched on this machine or unreadable configuration gives no button (the message
  says why); a crash loop keeps Couper la voix (what its message asks); otherwise switch off / on.
- Settings › Voix & audio › Mot d'éveil: `GET/POST /api/wake-word` carry `engine` (`voice_lifecycle.wake_engine`).
  Enabled but engine missing (`wake_package_missing`, `wake_model_missing`, `wake_model_mismatch`,
  `wake_porcupine_key_missing`, `wake_porcupine_package_missing`) shows « Moteur absent » and that only the key wakes
  JARVIS; it is never shown as plainly enabled.
- Readiness window: line `voice` (group computer, never required): Off → optional, Sleep/Active → ready with the
  wake means, key missing → action needed with `open_connections`, other degraded → optional with its code.
- Diagnostics: `voice.lifecycle.state` (Control Center, once per change of state/code), `voice.lifecycle.*` (Voice),
  `launcher.voice_held|voice_released|voice_stopping|voice_exited_held|voice_gate_failed` (launcher log and journal).

## Chat under every voice state

The Chat works in Off and Sleep (`chat_writable` for `absent` and `background`, [chat.md](chat.md)). Sending text
never changes the voice preference, never starts Voice, never opens a microphone, and a text turn's answer is never
spoken (`speech_withheld_text_channel`). In Active the Chat stays locked exactly as before.

## Greeting on the first wake

User feedback 2026-10-29: woken after start, JARVIS said nothing until spoken to. The first session a Voice process
opens from a wake (wake word or key) now says one fixed French sentence
([`jarvis/domain/voice_greeting.py`](../jarvis/domain/voice_greeting.py)): « Oui, monsieur. Voulez-vous reprendre
« <Board title> » ? » when the active Board is a named one, « Oui, monsieur. Je suis en ligne. » otherwise (default
Board, unreadable `GET /v1/boards/active`, title over 80 characters). Never on later wakes of the same process, a
`rebind_board` reopening or a stack switch hand-off; still nothing is opened before the wake.

It goes through `SpeechScheduler.greet`: an `ACK` with `system.notification` provenance carrying Core's current
speech source, held until Core announces it and dropped after `GREETING_TTL_S` (8 s,
`voice.speech.greeting_dropped`). A request spoken right after the wake moves Core's intent on and supersedes it
(`stale_source`). `JARVIS_VOICE_GREETING=0` turns it off.

## Wake word engine (HD-V12-01)

Internal V1.2 builds ship openWakeWord (CC BY-NC-SA models) so Sleep arms the spoken wake word; this is a
**production blocker** (P1) to replace before any commercial release ([release.md](release.md) › *Build channels*).
The package side is [windows-packaging.md](windows-packaging.md) › *Channels* (`build --channel internal`).

Default of a **blank profile** (no `wake_word` block), decided by one question,
`wake_word_install.installed_build_ships_engine()` (read once per process, `wake_word_settings.baseline`): is this
an installed product (product marker `jarvis-product.json` next to the code) whose package manifest declares the
wake word models (`runtime-manifest.json` › `models.wake_word`, written only by the internal build)?

| Machine | `installed_build_ships_engine` | Blank profile |
| --- | --- | --- |
| installed product, **internal** build | true | « Hey Jarvis » armed in Sleep (`enabled: true`, `openwakeword`, `hey_jarvis`), **plus** F9; Settings say « actif par défaut » |
| installed product, **production** build (manifest without `models`) | false | F9 only (`enabled: false`); unchanged |
| development checkout, `full` edition of the developer's machine (no product marker) | false, always | `DEFAULT_ENABLED = False` unchanged: nothing new listens, even with the `wakeword` extra and verified models |

The distinction is the product marker and what the package declares, never the edition setting nor the files
found on disk. The user turns the spoken wake word off in Settings › Voix & audio › Mot d'éveil: the written block
then wins over the default. A present but unreadable block always gives the safe defaults (disabled), never the
armed default.

**A broken engine is said, never silent** (QA S05b MA1). The default does not depend on the engine files being
present: if a model is missing or altered, or the Python package is gone, in an internal build (at any later start),
the setting stays enabled and the engine status (`voice_lifecycle.wake_engine`) carries a stable code
(`wake_model_missing`, `wake_model_mismatch`, `wake_package_missing`) with its message: the Mot d'éveil page shows
« Moteur absent », the readiness « Voix » line adds that message and the code, the voice word is not armed, and F9
still wakes. It never falls back to « Aucun mot de réveil vocal n'est activé ». `build_package.py verify` (and the
installer's repair) report the altered package.

## Conformance

`tests/unit/test_voice_lifecycle.py` (preference, launch matrix, hot toggle, quit, Voice self-release, projection,
routes, wake engine, readiness line), `tests/unit/test_chat_text_ingress.py::test_chat_in_off_or_sleep_reaches_the_brain_without_touching_voice`,
`tests/unit/test_jarvis_wheel_js.py::test_the_voice_switch_projects_the_server_state_and_never_the_hoped_one`,
`tests/unit/test_jarvis_wheel_browser.py` (switch in Chrome), `tests/unit/test_wake_word_settings_ui.py` and
`tests/unit/test_wake_word_settings_browser.py` (engine missing), `tests/unit/test_wake_word_installed_default.py`
(blank-profile default per machine).
