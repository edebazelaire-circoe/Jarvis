# 05 - Event Contracts

All cross-process Core events remain `ProtocolEnvelope` objects. Every brain event must carry `conversation_id`; work/speech events should also carry a stable `correlation_id` and explicit `work_id` / `speech_id` where relevant.

Where the correlation lives (as built, checked 2026-11-29): `BrainOrchestrator._publish` always sets it on the
**envelope** (`ProtocolEnvelope.correlation_id`, kept by `CoreClient.events()`). Some payloads repeat it
(`brain.turn.accepted`, `brain.speech.requested`, `brain.presentation.*`); the `brain.work.*` payloads below do
**not**. A consumer reads a work event's correlation from the envelope (`SpeechScheduler.handle_core_event`; until
Slice 01 of `maestro-latency-navigation-home-app-store` it read the payload and never matched any work).

## `brain.turn.accepted`

Purpose: acknowledge that Core persisted and accepted an authoritative completed user turn for brain processing.

Suggested payload:

```json
{
  "turn_id": "...",
  "provider_item_id": "...",
  "revision": 7,
  "interrupted_speech_id": null
}
```

## `brain.state.updated`

Purpose: publish a safe structured state revision for diagnostics/UI/rehydration.

Suggested payload:

```json
{
  "revision": 8,
  "current_user_intent": "Restrict the search to Paul's emails",
  "active_work_ids": ["work-1"],
  "unresolved_question_count": 0,
  "completed_work_count": 2
}
```

Do not put raw hidden reasoning in this event.

## `brain.speech.requested`

Purpose: request natural-language speech from the currently active voice surface.

Suggested payload:

```json
{
  "speech_id": "speech-123",
  "text": "I found the relevant thread. I am checking which messages still need a reply.",
  "kind": "progress",
  "priority": "normal",
  "work_id": "work-1",
  "supersedes_key": "work-1-progress",
  "interruptible": true,
  "expires_at": "2026-09-08T20:15:00+00:00",
  "provenance": "brain"
}
```

## `brain.context.requested`

Added by `maestro-brains-v1` Slice 03 ([maestro-brains.md](../../maestro-brains.md) § Pont Voice / Speech). Purpose:
quiet context for the active voice surface — something Voice must KNOW, never a speech request. Published by
`BrainOrchestrator.announce_context` (a Speech Brain `silent_context` publication); consumed by
`SpeechScheduler.handle_core_event`, which hands it to the session's `append_briefing` (GPT-Live `thinking`; Realtime
context item without `response.create`) and never to the mouth queue. It does not re-arm the voice activity timer.

```json
{
  "text": "Briefing de Speech (contexte discret : …)\n- Sujet : fait. (la personne le sait déjà)",
  "refs": {"announcement_ids": ["mann_…"], "candidate_ids": ["cand-…"]},
  "conversation_id": "conv-1"
}
```

`conversation_id` is the conversation that has the floor (absent before any turn: the single voice of the machine
takes it). Identifiers only in `refs`; the text never enters a journal.

## `brain.work.started`

Suggested payload:

```json
{
  "work_id": "work-1",
  "job_id": "job-1",
  "kind": "mail_search",
  "public_label": "Search relevant email"
}
```

## `brain.work.progress`

Suggested payload:

```json
{
  "work_id": "work-1",
  "job_id": "job-1",
  "phase": "cross_checking_calendar",
  "fraction": null,
  "public_summary": "Relevant messages found; cross-checking meetings"
}
```

`public_summary` is optional and must already be safe for user-facing use. Workers should not automatically create speech; the brain decides whether progress merits speech.

## `brain.work.completed`

Suggested payload:

```json
{
  "work_id": "work-1",
  "job_id": "job-1",
  "result_ref": "...",
  "public_summary": "Three messages need a reply"
}
```

## `brain.work.failed`

Suggested payload:

```json
{
  "work_id": "work-1",
  "job_id": "job-1",
  "error_class": "provider_unavailable",
  "public_summary": "I could not reach the mail source."
}
```

Do not place secrets or raw exception dumps in user-facing fields.

## `brain.intent.revised`

Purpose: tell downstream consumers that previous queued speech/work interpretation may be stale.

Suggested payload:

```json
{
  "revision": 9,
  "previous_revision": 8,
  "superseded_work_ids": [],
  "cancelled_work_ids": [],
  "retained_work_ids": ["work-1"]
}
```

## Voice delivery telemetry

These can remain local journal events unless Core needs them:

- `voice.speech.queued`
- `voice.speech.started`
- `voice.speech.completed`
- `voice.speech.interrupted`
- `voice.speech.expired`
- `voice.speech.superseded`

If assistant speech is persisted, use the normal conversation-turn API with provenance metadata rather than inventing a second transcript store.

2026-09-16: the conversation timeline projection of these events (and of the `brain.*` events above) is specified in [`docs/conversation-events.md`](../../conversation-events.md). It references the heard history; it does not replace it.

## `brain.presentation.handed` and `brain.presentation.verdict`

2026-09-28 (Decision 48, task `jarvis-voice-stale-speech-presentation` Slice 04): Core lists
the unstarted formulations of past intents it hands to a brain turn, then publishes one
verdict per `speech_id` (`revalidated_as` / `not_revalidated`) when that turn succeeds.
Payloads and rules: [`docs/conversation-events.md`](../../conversation-events.md),
« Presentation revalidation (handed / verdict) ».
