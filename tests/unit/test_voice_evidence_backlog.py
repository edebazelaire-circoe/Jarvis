"""Régressions du crash Voix à l'ouverture de Maestro (2026-12-10 et 2026-12-12).

Une séance GPT-Live liée pendant que la Voix se connecte encore (75 s sous
charge disque) accumule les évènements du fournisseur ; le lecteur les vide
d'un trait à l'activation, sans rendre la main à la boucle. La file fixe de
256 preuves débordait (`QueueFull`), le débordement remontait dans le lecteur
puis dans `stop()`, et le processus Voix sortait en code 2.
"""
from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timezone
import time
import uuid

import pytest

from jarvis.adapters.jsonl_history import JsonlHistoryStore
from jarvis.adapters.sqlite_state import SQLiteStateRepository
from jarvis.core.v2_services import ConversationService
from jarvis.core.voice_ledger import VoiceLedgerService
from jarvis.domain.voice_events import (
    AssistantAudioChunk, AssistantPlaybackEvidence, AssistantTranscriptDelta, FrontendLifecycleChanged,
    VoiceEvent, VoicePlaybackStatus,
)
from jarvis.domain.voice_frontend import (
    FrontendState, VoiceAudioChunk, VoicePcmFormat, VoiceCorrelation, VoiceObservation, VoiceOutputId,
    VoiceTranscriptId,
)
from jarvis.runtime.live_frontend_session import LiveFrontendSession
from jarvis.runtime.voice_observations import BATCH_LIMIT, VoiceObservationDispatcher
from tests.integration.test_live_duplex_session import SPECULATIVE, LiveWire


SESSION = "voice-session"
PCM_FORMAT = VoicePcmFormat(24000)


class Journal:
    def __init__(self) -> None:
        self.lines: list[tuple[str, str, dict]] = []

    def emit(self, kind, message, *, level="info", data=None):
        self.lines.append((kind, level, dict(data or {})))

    def kinds(self) -> list[str]:
        return [kind for kind, _level, _data in self.lines]


class SlowCore:
    """Core lent (disque chargé) qui accepte tout et garde chaque lot."""

    def __init__(self, delay: float = .02) -> None:
        self.delay = delay
        self.batches: list[list[dict]] = []

    async def bind_voice_session(self, *_):
        return {"result": {"disposition": "applied"}}

    async def submit_voice_observations(self, _conversation, _session, events):
        assert 1 <= len(events) <= BATCH_LIMIT
        await asyncio.sleep(self.delay)
        self.batches.append(events)
        return {"results": [{"disposition": "applied"} for _ in events]}

    async def register_voice_speech(self, *_):
        return {"result": {"disposition": "applied"}}

    async def submit_back_brain_task(self, *_args, **_kwargs):
        raise AssertionError("no delegation in these scenarios")

    def events(self) -> list[dict]:
        return [event for batch in self.batches for event in batch]


def event(payload, *, output: str | None = "output-a") -> VoiceEvent:
    correlation = VoiceCorrelation(SESSION, output_id=VoiceOutputId(output) if output else None)
    return VoiceEvent(str(uuid.uuid4()), 0, correlation,
                      VoiceObservation(datetime.now(timezone.utc), time.monotonic_ns()), payload)


def audio(ms: int = 20) -> AssistantAudioChunk:
    return AssistantAudioChunk(VoiceAudioChunk(bytes(PCM_FORMAT.sample_rate_hz * 2 * ms // 1000), PCM_FORMAT))


async def test_a_burst_of_audio_far_beyond_the_old_queue_is_coalesced_not_fatal():
    core, journal, failures = SlowCore(), Journal(), []
    dispatcher = VoiceObservationDispatcher(core, "conversation", SESSION, journal=journal,
                                            on_failure=lambda: failures.append(True))
    await dispatcher.start()
    # Le vidage d'un arriéré : 2 000 blocs audio (40 s) observés sans jamais céder la boucle.
    for _ in range(2000):
        dispatcher.observe(event(audio()))
    dispatcher.observe(event(AssistantTranscriptDelta(VoiceTranscriptId("t"), "Bonjour")))
    assert dispatcher.pending <= 2
    await dispatcher.close()
    assert not failures and "voice.observation_failed" not in journal.kinds()
    received = [item for item in core.events() if item["payload"]["kind"] == "assistant.audio_received"]
    assert len(received) == 1 and received[0]["payload"]["received_ms"] == pytest.approx(40_000)
    assert dispatcher.coalesced == 1999


async def test_coalesced_evidence_and_sequence_gaps_are_accepted_by_the_real_core_ledger(tmp_path):
    state = SQLiteStateRepository(tmp_path / "state.db")
    await state.initialize()
    try:
        conversations = ConversationService(state, JsonlHistoryStore(tmp_path / "history"))
        conversation = (await conversations.create()).id
        ledger = VoiceLedgerService(conversations)

        class LedgerCore(SlowCore):
            async def bind_voice_session(self, conversation_id, session_id):
                return await ledger.bind_session(conversation_id, session_id)

            async def submit_voice_observations(self, conversation_id, session_id, events):
                self.batches.append(events)
                return await ledger.ingest(conversation_id, session_id, events)

        core = LedgerCore()
        dispatcher = VoiceObservationDispatcher(core, conversation, SESSION)
        await dispatcher.start()
        for lifecycle in (FrontendState.STARTING, FrontendState.ACTIVE):
            dispatcher.observe(event(FrontendLifecycleChanged(lifecycle), output=None))
        for index in range(600):
            dispatcher.observe(event(audio()))
            if index % 100 == 0:
                dispatcher.observe(event(AssistantTranscriptDelta(VoiceTranscriptId("t"), f"mot{index} ")))
            dispatcher.local(AssistantPlaybackEvidence(VoicePlaybackStatus.PARTIAL, float(index + 1)),
                             VoiceCorrelation(SESSION, output_id=VoiceOutputId("output-a")))
        await dispatcher.close()
        speech = (await ledger.snapshot(conversation))["snapshot"]["speeches"][0]
        assert speech["received_audio_ms"] == pytest.approx(12_000)
        assert speech["played_ms"] == 600
        assert speech["generated"][0]["text"].startswith("mot0 mot100 ")
        sequences = [item["sequence"] for item in core.events()]
        assert sequences == sorted(sequences) and len(sequences) < 20
    finally:
        await state.close()


async def test_a_full_backlog_drops_evidence_with_one_journal_line_and_keeps_the_voice():
    core, journal, failures = SlowCore(), Journal(), []
    dispatcher = VoiceObservationDispatcher(core, "conversation", SESSION, journal=journal, max_pending=8,
                                            on_failure=lambda: failures.append(True))
    await dispatcher.start()
    for index in range(40):
        dispatcher.observe(event(AssistantTranscriptDelta(VoiceTranscriptId("t"), f"{index} ")))
    # La preuve terminale passe toujours, hors borne.
    dispatcher.observe(event(FrontendLifecycleChanged(FrontendState.STOPPING), output=None))
    assert dispatcher.dropped == 32 and dispatcher.pending == 9
    assert journal.kinds().count("voice.observation_backlog") == 1
    await dispatcher.close()
    assert not failures and not dispatcher.failed
    assert core.events()[-1]["payload"]["kind"] == FrontendLifecycleChanged.kind


async def test_evidence_after_a_transport_failure_is_dropped_never_raised_into_the_reader():
    class OfflineCore(SlowCore):
        async def submit_voice_observations(self, *_):
            raise ConnectionError("offline")

    failures = []
    dispatcher = VoiceObservationDispatcher(OfflineCore(), "conversation", SESSION,
                                            on_failure=lambda: failures.append(True))
    await dispatcher.start()
    dispatcher.observe(event(audio()))
    async with asyncio.timeout(2):
        while not dispatcher.failed:
            await asyncio.sleep(.01)
    assert failures == [True]
    for _ in range(500):
        dispatcher.observe(event(audio()))  # ne lève plus
    with pytest.raises(RuntimeError, match="voice_observation_failed"):
        await dispatcher.flush()


def _audio_delta(index: int) -> dict:
    return {"type": "session.output_audio.delta", "event_id": f"a{index}",
            "delta": base64.b64encode(bytes(960)).decode("ascii")}


async def test_live_backlog_drained_at_activation_neither_overflows_nor_kills_the_voice():
    """Le scénario du 2026-12-12 : liée pendant la connexion, lue d'un trait à l'activation."""

    wire, core, journal, failures = LiveWire(), SlowCore(.05), Journal(), []
    session = await LiveFrontendSession.connect(api_key="unused", voice="marin", context={},
        connector=lambda: asyncio.sleep(0, result=wire), architecture_config=SPECULATIVE)
    await session.attach_core(core, "conversation", journal=journal, on_failure=lambda: failures.append(True))
    # Personne ne lit encore : l'arriéré s'accumule chez l'adaptateur (sous sa propre borne).
    for index in range(250):
        wire.push(_audio_delta(index))
    async with asyncio.timeout(2):
        while len(session.frontend._events) < 250:
            await asyncio.sleep(0)
    # L'accueil part à l'instant de l'activation : ses preuves locales s'ajoutent à l'arriéré.
    for index in range(8):
        session._dispatcher.local(AssistantPlaybackEvidence(VoicePlaybackStatus.UNPLAYED, 0),
                                  VoiceCorrelation(session.session_id, output_id=VoiceOutputId(f"greeting-{index}")))
    consumed = 0

    async def consume():
        nonlocal consumed
        async for _ in session.events():
            consumed += 1

    reader = asyncio.create_task(consume())
    try:
        async with asyncio.timeout(2):
            while session.frontend._events:
                await asyncio.sleep(0)
        assert not reader.done()
        assert not failures and "voice.observation_failed" not in journal.kinds()
        assert session._dispatcher.pending < 20
    finally:
        result = await session.stop()
        await asyncio.gather(reader, return_exceptions=True)
    assert result.status.value == "completed"
    assert not failures
    received = [item for item in core.events() if item["payload"]["kind"] == "assistant.audio_received"]
    assert received and received[-1]["payload"]["received_ms"] == pytest.approx(250 * 20)


async def test_a_failed_evidence_transport_never_fails_the_provider_close():
    """`stop()` relançait `voice_observation_failed` : `voice.close()` le laissait tuer le processus (code 2)."""

    class OfflineCore(SlowCore):
        def __init__(self) -> None:
            super().__init__()
            self.offline = False

        async def submit_voice_observations(self, conversation, session, events):
            if self.offline:
                raise ConnectionError("offline")
            return await super().submit_voice_observations(conversation, session, events)

        async def voice_snapshot(self, _conversation):
            raise ConnectionError("offline")

    wire, core, journal = LiveWire(), OfflineCore(), Journal()
    session = await LiveFrontendSession.connect(api_key="unused", voice="marin", context={},
        connector=lambda: asyncio.sleep(0, result=wire), architecture_config=SPECULATIVE)
    await session.attach_core(core, "conversation", journal=journal)
    core.offline = True
    session._dispatcher.observe(event(audio(), output="x"))
    async with asyncio.timeout(2):
        while not session._dispatcher.failed:
            await asyncio.sleep(.01)
    result = await session.stop()  # ne lève pas
    assert result.status.value == "completed"
    closing = [data for kind, _level, data in journal.lines if kind == "voice.live.evidence_close"]
    assert closing and closing[0]["outcome"].startswith("pending:")
