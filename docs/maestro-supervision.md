# Maestro supervision: reviewing a live session

Task `maestro-fluid-conversation`, Slice 09. A coding agent (or the Human) reviews a real Maestro session end to end with one command
and judges its quality from evidence, not from impressions.

```
python scripts/maestro_session_review.py                       # last launch of runtime/trace.jsonl
python scripts/maestro_session_review.py --launch -2 --out review.md
python scripts/maestro_session_review.py --since 2026-12-16T11:31Z --until 2026-12-16T11:50Z --json
python scripts/maestro_session_review.py --trace <other checkout>/runtime/trace.jsonl --symphonia C:\Projects\AI\Symphonia
python scripts/maestro_session_review.py --no-symphonia        # Jarvis trace only
```

Read-only. It imports `scripts/maestro_conversation_report.py` (the latency bench) and reuses its parsing and measures; do not fork it.
`--symphonia` defaults to `$SYMPHONIA_ROOT`, else `C:\Projects\AI\Symphonia`. A missing source is said in the review, never guessed.

## Data sources

| Source | Where | Used for |
|---|---|---|
| Jarvis trace | `runtime/trace.jsonl` of the Jarvis checkout that ran (all times UTC) | everything |
| Symphonia run journals | `<symphonia>/local_project/artifacts/agent-runs/assistant-<turn_id>/events.jsonl` + `final_answer.md` (PA turns); `event-<agent>-<YYYYMMDDHHMMSSffffff>` (Speech brain, UTC stamp); `dm_<id>-t<n>` (delegated missions) | PA turn model, effort, passes, `provider_pass.timing`, tools, retries, answer text |
| Symphonia server log | `<symphonia>/logdir/observability/app-sessions/app_*.jsonl` | warnings/errors of the window |
| Provider transcripts | `C:\S\server\provider-homes\<home>\claude\projects\...` | not read by the script; open by hand when a PA pass needs its raw stream (tool arguments, thinking) |

Join key: `core.brain.symphonia.turn_dispatched.turn_id` = the `assistant-<turn_id>` directory. Delegation = `correlation_id`
(`live:<conversation>:<item>`) across `voice.live.delegation`, `core.brain.*`, `voice.speech.*`.

## Sections

1. **Scorecard** against the Task acceptance (README): at least 10 exchanges, chit-chat first word < 1.5 s (`voice.live.turn_first_audio`,
   with the origin of the end of turn: `provider_vad` or last word), request to first content p50 <= 15 s / p95 <= 30 s, a real progress
   point when the PA turn exceeds 10 s, 0 lost answers, <= 1 empty ack per request, 0 delegated acknowledgements. `NO DATA` = not measurable
   in this trace (never a pass).
2. **Anomalies**, detectors D1 to D18, each with count, timestamps, evidence.
3. **Conversation transcript**: person (reassembled across all fragments, never cut), voice, `DELEGATE` (request sent to the PA),
   `PA ANSWER` (text, PA time, model, effort), `PROGRESS`, `SPEECH` lifecycle, `SPEECH-BRAIN` publications, `BARGE-IN`, `TRUNCATION`,
   `STATE` / `SESSION`. `~` = person text rebuilt from older logs.
4. **Orb and voice state timeline**: `voice.visual` condensed into intervals (blips under 1 s absorbed, raw count given), time per state,
   `voice.lifecycle.state` intervals. Ends at the last Live session stop.
5. **PA turns**: per delegation, submit to PA, dispatch to run, run, run to done, model, effort, passes with `wall/cli/outside_cli/prepare` ms
   (Slice 05), tool calls with approximate durations (time since the preceding `parsed`), rejected outputs; Speech-brain runs; server log.
6. **Latency tables** from the bench.

## Detectors

| Id | Detects | Rule |
|---|---|---|
| D1 | answer produced, never said, or started then cut | `turn_completed` / `direct_answer` with no completed `voice.speech.started kind=result`; reason from `abandoned/expired/superseded`, session stop, or no `queued` |
| D2 | long speech, no delegation, no substantive answer | utterance >= 60 chars, no `delegation offered/submitted` and no voice answer >= 80 chars within 25 s |
| D3 | choppy turn-taking | >= 3 short person fragments (<= 25 chars) each answered by the voice within 4 s; turns starting < 800 ms after voice audio (`voice.live.user_turn`) |
| D4 | lifecycle flip during the conversation | any `voice.lifecycle.state` change while the Live session is open, except the first starting to active |
| D5 | long silence after the person spoke | end of turn to first audio >= 4 s, delegation to first audio >= 4 s, PA done to said >= 3 s, `voice.live.turn_no_response` |
| D6 | orb `thinking` while only the PA works | `thinking` outside any audible span longer than grace + 1 s (S8: `THINKING_BRAIN_GRACE_S` = 3 s) |
| D7 | contentless acks | > 1 empty ack per request; bare "Oui" / "Hum." to real speech; `speech kind=ack` |
| D8 | truncations | `voice.live.speech_truncated` |
| D9 | errors and warnings | every warning/error trace event, grouped by kind with reasons |
| D10 | missing expected events | no `turn_first_audio`, PA stage missing, no Symphonia run journal, trace without S9 logs |
| D11 | slow or wasteful PA turns | submit to dispatch >= 3 s, turn >= 15 s, rejected output retried, > 4 s outside provider passes |
| D12 | speech interrupted before heard | `voice.speech.interrupted` with < 300 ms played |
| D13 | request shorter than the speech | utterance (<= 30 s before) > 115% of `request_chars` + 20 |
| D14 | delegated acknowledgement | request text only "ouais", "allo", "ok" |
| D15 | Speech-brain runs failed or slow | non-completed status, rejected output, >= 20 s |
| D16 | safety nets fired | `voice.live.long_turn_forwarded`, `forced_by_long_turn`, `voice.live.promise_guard` (S8 guards: the voice did not delegate on its own) |
| D17 | person turn never handed to the brains (S12) | `voice.live.utterance_failed`; `utterance_sent` with `cut_to_accepted_ms` >= 3 s or more than one attempt; a person turn with no `utterance_sent` within 8 s of its end |
| D18 | Speech SPEAK never said (S12) | `core.brain.symphonia.speech.received` (speak / verbatim, queued) with no `voice.speech.started` for its `speech_publication:<delivery>:<announcement_id>` within 120 s (or said that late) |

**S12 (the voice only converses).** For a session whose `voice.live.session_config` says `delegation=none` (or that traced an utterance), the delegation
detectors D1, D2, D13, D14 and D16 are **retired**: they describe a world with no delegation and would only fire falsely. D17 and D18 replace them. The
scorecard keeps its rows; `Delegated acknowledgements` is trivially 0. The transcript gets an `UTTERANCE` lane (`voice.live.utterance_sent` / `_failed`).
Older traces (delegation) are reviewed exactly as before.

A `direct_answer_late` reason on `voice.speech.presentation_decided` (S8: a direct answer is never held for a later question) is visible in the
trace, not a detector: its absence is what D1 checks.

## Logs added for supervision (Slice 09)

| Event / fields | Where emitted |
|---|---|
| `voice.live.user_turn`: `turn_index`, `text` (whole turn, <= 4000), `chars`, `fragments`, `speech_ms`, `flush_reason`, `model_audio_age_ms_at_start`, `since_previous_turn_ms` | `LiveExchangeTrace._flush_user_turn` |
| `voice.live.turn_no_response`: `reason`, `waited_ms`, `pending_user_chars` | `LiveExchangeTrace._report_no_response` |
| `voice.live.exchange` + `started_ago_ms`, `ended_ago_ms`, `user_ended_ago_ms` (the record is written at close, which may be long after) | `LiveExchangeTrace.close` |
| `voice.live.session_config`: model, voice, instructions size, initial context size, rate, `turn_detection=provider_managed` (the Live start payload has no VAD setting), `provider_echo`, `prompt_ids` | `LiveFrontendSession.connect` (summary) / `attach_core` (emit); `OpenAILiveFrontend._handle` (`provider_started`) |
| `voice.visual` + `user_voice`, `previous`, `source` (two callers) | `PersistentVoiceRuntime._visual`, `_visual_source` |
| `voice.live.delegation status=brain_turn_submitted` + `request_text` (<= 2000) | `LiveDelegationController` submit |
| `core.brain.symphonia.turn.direct_answer` + `answer_text` (<= 1500); `progress.said` + `text` (<= 300) | `SymphoniaBrain` |
| `voice.live.speech_truncated` + `speech_id`, `delegation_id` (no content) | `LiveFrontendSession._append_chunked` |
| `voice.live.utterance_sent`: `utterance_id` (`live:<session>:<n>`), `chars`, `end_reason` (`quiet` / `voice_answered` / `session_closed`), `quiet_ms` (silence actually waited; the constant is `END_OF_TURN_QUIET_S` = 1.2 s in `runtime/live_utterances.py`), `attempts`, `outcome`, `send_ms`, `cut_to_accepted_ms`, `text` (<= 2000) | `LiveUtteranceSender` (Slice 12) |
| `voice.live.utterance_failed`: `utterance_id`, `chars`, `end_reason`, `attempts`, `exception_type`, `http_status`, `code`, `retryable`, `send_ms`; `voice.live.utterance_truncated` (the turn exceeded 32 KiB / 4096 fragments) | `LiveUtteranceSender` (Slice 12) |
| `core.brain.symphonia.utterance.queued/sent/retry/refused/dropped/replayed` (`utterance_id`, `attempt`, `send_ms`, `age_ms`, `task`, `speech`, `code`, `status`) | `UtteranceOutbox` (Core -> Symphonia, Slice 12) |

No audio, key or secret is logged. Not added: a cause for `voice.lifecycle.state` flips (an existing test pins the exact payload); the review
reports the flips and their timing.
