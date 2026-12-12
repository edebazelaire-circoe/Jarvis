"""Bounded non-audio canonical batches from Voice to the existing Core owner.

Evidence is never a reason to lose the voice. The provider reader calls
`observe()` synchronously, once per provider event, and may hand over a whole
backlog without yielding to the loop: a GPT-Live session bound while Voice is
still connecting keeps buffering provider events until the bridge starts
reading (75 s on 2026-12-12, under disk load), then drains them in one burst
right when the greeting is dispatched. A fixed queue of 256 overflowed there
and the overflow killed the voice process (twice, 2/36 activations).

Two rules close that path:

- cumulative evidence is coalesced while it is still pending: the received
  audio duration of one output, a provider usage snapshot and a partial
  playback cursor each replace their own unsent predecessor (Core keeps the
  latest value anyway; sequence gaps are legal). Twenty seconds of audio
  chunks are one pending event, not hundreds.
- what still exceeds the pending bound is dropped and journaled, never
  raised into the provider reader; terminal control evidence (lifecycle,
  failure, final usage) is always admitted.
"""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import asdict, replace
from datetime import datetime, timezone
import time
import uuid

from jarvis.domain.voice_event_codec import encode_voice_event
from jarvis.domain.voice_events import (
    AssistantAudioChunk, AssistantAudioReceived, AssistantPlaybackEvidence, FrontendLifecycleChanged, VoiceEvent,
    VoiceFrontendFailed, VoicePlaybackStatus, VoiceUsageSource, VoiceUsageUpdated,
)
from jarvis.domain.voice_frontend import FrontendState, VoiceCorrelation, VoiceObservation


_SUBMIT_ATTEMPTS = 3
# Core's ingress accepts 1..32 events per batch (`VoiceLedgerService.ingest`).
BATCH_LIMIT = 32
# Pending events that cannot be coalesced (transcript deltas, turns, delegations,
# discrete playback outcomes). Reached only when Core stops answering for
# minutes; memory stays bounded, the voice stays up.
MAX_PENDING = 4096


def _output_key(correlation: VoiceCorrelation) -> str:
    return str(correlation.output_id or correlation.provider_output_id or correlation.speech_id or "")


def _coalesce_key(event: VoiceEvent) -> tuple | None:
    """Identity of a cumulative fact whose newest value supersedes any unsent older one."""

    payload = event.payload
    if isinstance(payload, AssistantAudioReceived):
        return ("audio_received", _output_key(event.correlation))
    if isinstance(payload, VoiceUsageUpdated) and payload.source is not VoiceUsageSource.PROVIDER_FINAL:
        return ("usage", payload.source.value)
    if (isinstance(payload, AssistantPlaybackEvidence) and payload.status is VoicePlaybackStatus.PARTIAL
            and payload.confirmed_text is None):
        return ("playback_partial", _output_key(event.correlation), payload.part)
    return None


def _terminal(event: VoiceEvent) -> bool:
    payload = event.payload
    return (isinstance(payload, (FrontendLifecycleChanged, VoiceFrontendFailed))
            or (isinstance(payload, VoiceUsageUpdated) and payload.source is VoiceUsageSource.PROVIDER_FINAL))


class _Pending:
    __slots__ = ("event", "key")

    def __init__(self, event: VoiceEvent, key: tuple | None) -> None:
        self.event, self.key = event, key


class VoiceObservationDispatcher:
    def __init__(self, core, conversation_id: str, session_id: str, *, on_failure=None, journal=None,
                 max_pending: int = MAX_PENDING) -> None:
        self.core, self.conversation_id, self.session_id = core, conversation_id, session_id
        self._pending: deque[_Pending] = deque()
        self._latest: dict[tuple, _Pending] = {}
        self._max_pending = max_pending
        self._in_flight = 0
        self._wakeup = asyncio.Event()
        self._idle = asyncio.Event()
        self._idle.set()
        self._sequence = 0
        self._received: dict[str, float] = {}
        self._worker: asyncio.Task | None = None
        self._failure: Exception | None = None
        self._on_failure, self._journal = on_failure, journal
        self.coalesced = 0
        self.dropped = 0
        self._dropping = False

    async def start(self) -> None:
        result = await asyncio.wait_for(self.core.bind_voice_session(self.conversation_id, self.session_id), 3.0)
        if result.get("result", {}).get("disposition") not in ("applied", "duplicate"):
            raise RuntimeError("voice_ledger_bind_rejected")
        self._worker = asyncio.create_task(self._run(), name="jarvis-voice-observations")

    @property
    def pending(self) -> int:
        return len(self._pending)

    @property
    def failed(self) -> bool:
        return self._failure is not None

    def observe(self, event: VoiceEvent) -> None:
        """Admit one observation; never raises into the provider reader.

        A failed transport already owns its consequence (journal, then
        `on_failure` closes the session in order); later evidence is dropped,
        not thrown at the reader, where it used to kill the voice process.
        """

        if self._failure is not None:
            self.dropped += 1
            return
        if isinstance(event.payload, AssistantAudioChunk):
            key = _output_key(event.correlation)
            if not key:
                raise RuntimeError("voice_audio_identity_missing")
            duration = len(event.payload.audio.pcm) * 1000 / (event.payload.audio.format.sample_rate_hz * 2)
            self._received[key] = self._received.get(key, 0) + duration
            if len(self._received) > 128:
                self._received.pop(next(iter(self._received)))
            event = replace(event, payload=AssistantAudioReceived(self._received[key]))
        key = _coalesce_key(event)
        slot = self._latest.get(key) if key is not None else None
        if slot is not None:
            # Same pending position, sequence and id: the newest cumulative value
            # simply travels in the older, still unsent observation.
            slot.event = replace(event, event_id=slot.event.event_id, sequence=slot.event.sequence)
            self.coalesced += 1
            return
        if len(self._pending) >= self._max_pending and not _terminal(event):
            self._drop()
            return
        # Assignment at the merged boundary, not provider receipt: local events
        # delayed behind acoustic fences cannot conflict with provider counters.
        self._sequence += 1
        slot = _Pending(replace(event, sequence=self._sequence), key)
        self._pending.append(slot)
        if key is not None:
            self._latest[key] = slot
        self._idle.clear()
        self._wakeup.set()

    def _drop(self) -> None:
        self.dropped += 1
        if self._dropping:
            return
        self._dropping = True
        if self._journal is not None:
            try:
                self._journal.emit("voice.observation_backlog", "Voice evidence backlog full: evidence dropped, voice kept",
                                   level="warning", data={"code": "voice_observation_backlog_dropped",
                                                          "conversation_id": self.conversation_id,
                                                          "session_id": self.session_id,
                                                          "pending": len(self._pending), "dropped": self.dropped})
            except Exception:  # noqa: BLE001 - argued: a journal failure must not reach the provider reader
                pass

    def local(self, payload, correlation: VoiceCorrelation) -> None:
        self.observe(VoiceEvent(str(uuid.uuid4()), 0, correlation,
                                VoiceObservation(datetime.now(timezone.utc), time.monotonic_ns()), payload))

    async def register_speech(self, correlation: VoiceCorrelation, text: str) -> None:
        await self.flush()
        result = await asyncio.wait_for(self.core.register_voice_speech(self.conversation_id, asdict(correlation), text), 3.0)
        if result.get("result", {}).get("disposition") not in ("applied", "duplicate"):
            raise RuntimeError("voice_ledger_speech_rejected")

    def _take_batch(self) -> list[VoiceEvent]:
        batch = []
        while self._pending and len(batch) < BATCH_LIMIT:
            slot = self._pending.popleft()
            if slot.key is not None and self._latest.get(slot.key) is slot:
                del self._latest[slot.key]
            batch.append(slot.event)
        return batch

    async def _run(self) -> None:
        try:
            while True:
                if not self._pending:
                    self._wakeup.clear()
                    self._idle.set()
                    await self._wakeup.wait()
                    # One bounded control batch, never a request carrying PCM or a
                    # synchronous HTTP call from the audio callback (at most 20 Hz).
                    await asyncio.sleep(0.05)
                batch = self._take_batch()
                if not batch:
                    continue
                if len(self._pending) < self._max_pending // 2:
                    self._dropping = False
                encoded = [encode_voice_event(event) for event in batch]
                # A Core stall of a few seconds must not kill the voice
                # session: a timed-out batch may have been applied, and the
                # ledger answers "duplicate" on replay, so retrying is safe.
                for attempt in range(_SUBMIT_ATTEMPTS):
                    try:
                        result = await asyncio.wait_for(self.core.submit_voice_observations(
                            self.conversation_id, self.session_id, encoded), 3.0)
                        break
                    except asyncio.TimeoutError:
                        if attempt == _SUBMIT_ATTEMPTS - 1:
                            raise
                results = result.get("results", [])
                if len(results) != len(batch) or any(item.get("disposition") not in ("applied", "ignored", "duplicate", "stale") for item in results):
                    raise RuntimeError("voice_ledger_evidence_rejected")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._fail(exc)

    def _fail(self, exc: Exception) -> None:
        if self._failure is not None:
            return
        self._failure = exc
        self._pending.clear()
        self._latest.clear()
        self._idle.set()
        if self._journal is not None:
            self._journal.emit("voice.observation_failed", "Canonical voice evidence transport failed", level="error",
                               data={"code": "voice_observation_failed", "conversation_id": self.conversation_id,
                                     "session_id": self.session_id, "exception_type": type(exc).__name__})
        if self._on_failure is not None:
            self._on_failure()

    async def flush(self) -> None:
        if self._failure is not None:
            raise RuntimeError("voice_observation_failed") from None
        await asyncio.wait_for(self._idle.wait(), 4.0)
        if self._failure is not None:
            raise RuntimeError("voice_observation_failed") from None

    async def close(self) -> None:
        try:
            await self.flush()
        finally:
            if self._worker is not None:
                self._worker.cancel()
                await asyncio.gather(self._worker, return_exceptions=True)

    async def reconcile_closed(self) -> None:
        """Control-only recovery after confirmed transport close, never audio proof.

        A failed observation stream stays failed. Missing text is not replayed or
        guessed; this explicit reconciliation only releases the old session.
        """
        if self._worker is not None:
            self._worker.cancel()
            await asyncio.gather(self._worker, return_exceptions=True)
        response = await asyncio.wait_for(self.core.voice_snapshot(self.conversation_id), 3.0)
        snapshot = response.get("snapshot")
        if snapshot is None or snapshot.get("current_session_id") != self.session_id:
            raise RuntimeError("voice_close_reconciliation_session_mismatch")
        if snapshot.get("lifecycle") == FrontendState.STOPPED.value:
            return
        self._sequence = max(self._sequence, snapshot.get("sequence_floor", -1),
                             *(entry["sequence"] for entry in snapshot.get("seen_events", [])))
        events = []
        for state in (FrontendState.STOPPING, FrontendState.STOPPED):
            self._sequence += 1
            events.append(encode_voice_event(VoiceEvent(str(uuid.uuid4()), self._sequence,
                VoiceCorrelation(self.session_id), VoiceObservation(datetime.now(timezone.utc), time.monotonic_ns()),
                FrontendLifecycleChanged(state))))
        result = await asyncio.wait_for(self.core.submit_voice_observations(self.conversation_id, self.session_id, events), 3.0)
        if any(item.get("disposition") not in ("applied", "duplicate") for item in result.get("results", [])) or len(result.get("results", [])) != 2:
            raise RuntimeError("voice_close_reconciliation_rejected")
