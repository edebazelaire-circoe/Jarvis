"""Un évènement que la personne règle à l'écran interrompt Maestro (Slice 13 agent-delegation-module-v1, partie B).

Contrat client : `docs/symphonia-assistant-mode.md` § 7 ter. Ce fichier prouve, maillon par maillon :

- le fil : `interrupt` et `source` lus (absents = la forme d'avant), une valeur hors forme écarte l'annonce seule ;
- Core (le backend Symphonia) : une annonce `interrupt: true` n'est JAMAIS retenue par un tour en vol, elle devient une
  parole `result` de `work_id` `event_interrupt:<annonce>` ;
- GPT-Live : le fait est encadré (« prends-en acte avec tes mots, enchaîne »), jamais un texte à lire ;
- le bridge : `interrupt_for_event` est LA séquence du barge-in (`_barge_in`, raison `event_interrupt`), rien si Maestro
  ne parle pas ;
- la bouche : jamais pendant que la personne parle ; coupe, lève le gel qu'elle a posé, puis dit la prise d'acte.
"""

from __future__ import annotations

import asyncio

import pytest

import jarvis.domain.symphonia_assistant as sa
from jarvis.domain.speech_bridge import (
    EVENT_INTERRUPT_REASON,
    LIVE_EVENT_FRAME,
    event_interrupt_work_id,
    live_commentary,
    parse_event_interrupt_work_id,
)
from jarvis.domain.v2 import ProtocolEnvelope, SpeechKind, SpeechPriority, SpeechProvenance, SpeechRequest
from jarvis.runtime.speech_scheduler import SpeechScheduler
from tests.fakes.speech_context import source
from tests.unit.test_symphonia_assistant_contract import load
from tests.unit.test_symphonia_brain_backend import (  # noqa: F401 - `symphonia` est une fixture
    STATE,
    TurnScript,
    a_turn,
    backend_for,
    connected,
    dispatches,
    symphonia,
    until,
)
from tests.unit.test_symphonia_brain_backend import RecordingSink as BrainSink
from tests.unit.test_v2_barge_in import (
    CountingAudio,
    ControllableSession as BridgeSession,
    RecordingCore,
    RecordingJournal,
    audio_delta,
    build_bridge,
    output_started,
)
from tests.unit.test_voice_duplex import CONVERSATION, ControllableSession, EmptyCore

FACT = "La personne a répondu « Oui » à la question « Autoriser Maestro à piloter l'écran ? »."


# ---------------------------------------------------------------------- le fil


def test_interrupt_and_source_are_read_and_their_absence_is_the_old_shape():
    poll = sa.ActionsPoll.from_payload(load("actions_poll_response_event.json"))
    [item] = poll.announcements
    assert item.interrupt is True and item.kind == sa.ANNOUNCEMENT_KIND_ATTENTION_SETTLED
    assert item.source == sa.AnnouncementSource("question", "q_7f3a9c2e5b1d4f6a")
    old = sa.ActionsPoll.from_payload(load("actions_poll_response_announcement.json")).announcements[0]
    assert old.interrupt is False and old.source is None
    assert "interrupt" not in old.to_payload() and "source" not in old.to_payload()
    explicit = load("actions_poll_response_announcement.json")
    explicit["announcements"][0]["interrupt"] = False
    assert sa.ActionsPoll.from_payload(explicit).announcements[0].interrupt is False


@pytest.mark.parametrize("bad", [{"interrupt": "yes"}, {"source": "question"}, {"source": {"kind": "question"}},
                                 {"source": {"kind": "question", "id": "q", "extra": 1}}])
def test_a_malformed_interrupt_or_source_rejects_that_announcement_alone(bad):
    payload = load("actions_poll_response_event.json")
    good = dict(payload["announcements"][0])
    payload["announcements"] = [{**good, **bad, "announcement_id": "mann_" + "0" * 32}, good]
    poll = sa.ActionsPoll.from_payload(payload)
    assert [a.announcement_id for a in poll.announcements] == [good["announcement_id"]]
    assert poll.rejected_announcements == 1


# ---------------------------------------------------------------------- Core : jamais retenue par un tour en vol


async def test_an_interrupting_announcement_passes_a_turn_in_flight_and_becomes_an_event_speech(symphonia, tmp_path):  # noqa: F811
    symphonia.default_script = TurnScript(delay_s=1.0)
    backend, journal = backend_for(symphonia, tmp_path)
    try:
        await connected(backend)
        turn = asyncio.ensure_future(backend.run_turn(a_turn(), STATE, BrainSink()))
        await until(lambda: dispatches(symphonia))
        item = symphonia.queue_announcement(FACT, kind="attention_settled", interrupt=True,
                                            source={"kind": "approval", "id": "appr_1"})
        notices = await asyncio.wait_for(backend.next_notices(), 5)
        assert not turn.done()  # rendue pendant que le tour de la personne est encore en vol
        await asyncio.wait_for(turn, 5)
    finally:
        await backend.close()

    assert notices == ({"text": FACT, "kind": "result", "supersedes_key": None, "ttl_s": 30.0,
                        "work_id": f"event_interrupt:{item['announcement_id']}"},)
    received = journal.of("announcement.received")[0]
    assert received["interrupt"] is True and received["source_kind"] == "approval" and received["source_id"] == "appr_1"
    assert not journal.of("announcement.held")
    assert journal.of("announcement.relayed")[0]["interrupt"] is True
    assert FACT not in repr(journal.rows)  # jamais le texte au journal
    assert len(dispatches(symphonia)) == 1  # jamais un tour


# ---------------------------------------------------------------------- GPT-Live : un fait, pas un script


def test_gpt_live_receives_the_fact_framed_never_a_sentence_to_read():
    work_id = event_interrupt_work_id("mann_" + "a" * 32)
    assert parse_event_interrupt_work_id(work_id) == "mann_" + "a" * 32
    assert parse_event_interrupt_work_id("speech_publication:speak:mann_" + "a" * 32) is None
    framed = live_commentary(work_id, FACT)
    assert framed == LIVE_EVENT_FRAME + FACT
    assert "C'est bon, j'ai bien reçu" in LIVE_EVENT_FRAME and "étape suivante" in LIVE_EVENT_FRAME
    assert live_commentary(None, FACT) == FACT  # une autre parole reste telle quelle
    with pytest.raises(ValueError):
        event_interrupt_work_id("with space")


# ---------------------------------------------------------------------- le bridge : LA séquence du barge-in


async def test_the_bridge_cuts_maestro_through_the_barge_in_sequence_with_its_reason():
    calls: list[str] = []
    audio, session, journal = CountingAudio(calls), BridgeSession(), RecordingJournal()
    session.calls = calls
    floor: list[str] = []

    async def on_output_event(event):  # noqa: ANN001, ANN202
        floor.append(event.message_type)

    bridge = build_bridge(audio=audio, session=session, core=RecordingCore(), journal=journal)
    bridge.on_output_event = on_output_event
    results: list[bool] = []

    async def stream():  # noqa: ANN202
        for event in (output_started(output_id="out-1", speech_id="speech-1", response_id="resp-1"),
                      audio_delta(3, output_id="out-1", speech_id="speech-1", response_id="resp-1", item_id="i-1")):
            yield event
            await bridge.wait_idle()
        results.append(await bridge.interrupt_for_event())
        results.append(await bridge.interrupt_for_event())  # déjà coupé : rien de plus

    await bridge._consume(stream())  # noqa: SLF001

    assert results == [True, False]
    assert calls == ["stop_output", "cancel_output", "truncate"]  # l'ordre exact d'un barge-in
    [cut] = journal.of("voice.barge_in")
    assert cut["data"]["reason"] == EVENT_INTERRUPT_REASON and cut["data"]["speech_id"] == "speech-1"
    assert floor.count("voice.floor.taken") == 1  # la bouche est gelée d'abord, comme pour une voix
    assert journal.count("voice.event_interrupt.nothing_to_cut") == 1


async def test_a_silent_maestro_is_not_cut_and_a_user_barge_in_keeps_its_reason():
    audio, session, journal = CountingAudio(), BridgeSession(), RecordingJournal()
    bridge = build_bridge(audio=audio, session=session, core=RecordingCore(), journal=journal)
    results: list[bool] = []

    async def stream():  # noqa: ANN202
        results.append(await bridge.interrupt_for_event())
        yield output_started(output_id="out-1", speech_id="speech-1")
        await bridge.wait_idle()
        yield audio_delta(2, output_id="out-1", speech_id="speech-1")
        await bridge.wait_idle()
        yield ProtocolEnvelope(message_type="realtime.speech_started", payload={})
        await bridge.wait_idle()

    await bridge._consume(stream())  # noqa: SLF001
    assert results == [False] and audio.stop_output_calls == 1
    assert [row["data"]["reason"] for row in journal.of("voice.barge_in")] == ["user_speech"]


async def test_without_a_running_bridge_nothing_is_cut():
    bridge = build_bridge(audio=CountingAudio(), session=BridgeSession(), core=RecordingCore())
    assert await bridge.interrupt_for_event() is False


# ---------------------------------------------------------------------- la bouche


def _event_speech(text: str = FACT) -> SpeechRequest:
    return SpeechRequest(conversation_id=CONVERSATION, text=text, kind=SpeechKind.RESULT,
                         priority=SpeechPriority.NORMAL, correlation_id="c1", source=source("c1"),
                         provenance=SpeechProvenance.BRAIN, work_id=event_interrupt_work_id("mann_" + "b" * 32))


def _speech_event(request: SpeechRequest) -> ProtocolEnvelope:
    return ProtocolEnvelope(message_type="brain.speech.requested", payload=request.to_payload())


class Journal(RecordingJournal):
    pass


async def _scheduler(**kwargs):  # noqa: ANN003, ANN202
    session, journal = ControllableSession(), Journal()
    scheduler = SpeechScheduler(core=EmptyCore(), conversation_id=CONVERSATION, session=session, journal=journal,
                                **kwargs)
    await scheduler.start()
    return scheduler, session, journal


async def test_the_mouth_cuts_maestro_releases_its_own_freeze_then_says_the_acknowledgement():
    scheduler, session, journal = await _scheduler()
    cuts: list[str] = []

    async def interrupt(reason: str) -> bool:
        # Ce que fait le vrai bridge : il gèle la bouche (FLOOR_TAKEN) puis coupe.
        scheduler.note_floor_taken("speaking")
        cuts.append(reason)
        return True

    scheduler.interrupt_output = interrupt
    request = _event_speech()
    try:
        await scheduler.handle_core_event(_speech_event(request))
        await until(lambda: session.spoken)
        await asyncio.sleep(0.1)
    finally:
        await scheduler.stop()

    assert cuts == [EVENT_INTERRUPT_REASON]
    assert [item.id for item in session.spoken] == [request.id]
    released = journal.of("voice.floor_released")
    assert [row["data"]["reason"] for row in released] == [EVENT_INTERRUPT_REASON]
    phases = [row["data"]["phase"] for row in journal.of("voice.event_interrupt")]
    assert phases == ["received", "queued"]
    assert journal.of("voice.event_interrupt")[1]["data"]["cut"] is True


async def test_never_while_the_person_speaks_then_right_after():
    scheduler, session, journal = await _scheduler()
    cuts: list[str] = []

    async def interrupt(reason: str) -> bool:
        cuts.append(reason)
        return False  # Maestro ne parlait pas : rien à couper, la prise d'acte passe quand même

    scheduler.interrupt_output = interrupt
    try:
        scheduler.note_user_speech(True)
        await scheduler.handle_core_event(_speech_event(_event_speech()))
        await asyncio.sleep(0.3)
        assert cuts == [] and session.spoken == []
        scheduler.note_user_speech(False)
        await until(lambda: session.spoken)
    finally:
        await scheduler.stop()

    assert cuts == [EVENT_INTERRUPT_REASON]
    received = journal.of("voice.event_interrupt")[0]["data"]
    assert received["user_speaking"] is True
    # Rien n'a été coupé : aucun gel levé au nom de l'évènement.
    assert not [row for row in journal.of("voice.floor_released") if row["data"]["reason"] == EVENT_INTERRUPT_REASON]


async def test_an_ordinary_result_never_cuts():
    scheduler, session, journal = await _scheduler()
    cuts: list[str] = []

    async def interrupt(reason: str) -> bool:
        cuts.append(reason)
        return True

    scheduler.interrupt_output = interrupt
    ordinary = SpeechRequest(conversation_id=CONVERSATION, text="Résultat.", kind=SpeechKind.RESULT,
                             priority=SpeechPriority.NORMAL, correlation_id="c1", source=source("c1"),
                             provenance=SpeechProvenance.BRAIN)
    try:
        await scheduler.handle_core_event(_speech_event(ordinary))
        await until(lambda: len(session.spoken) == 1)
    finally:
        await scheduler.stop()
    assert cuts == [] and not journal.of("voice.event_interrupt")


async def test_a_failed_cut_is_said_and_the_acknowledgement_still_goes_once():
    scheduler, session, journal = await _scheduler()
    cuts: list[str] = []

    async def interrupt(reason: str) -> bool:
        cuts.append(reason)
        raise RuntimeError("bridge gone")

    scheduler.interrupt_output = interrupt
    event = _event_speech("Autre fait.")
    try:
        await scheduler.handle_core_event(_speech_event(event))
        await scheduler.handle_core_event(_speech_event(event))  # remise répétée : une seule prise d'acte
        await until(lambda: session.spoken)
        await asyncio.sleep(0.2)
    finally:
        await scheduler.stop()

    assert cuts == [EVENT_INTERRUPT_REASON] and [item.id for item in session.spoken] == [event.id]
    assert journal.of("voice.event_interrupt_failed")[0]["data"]["code"] == "event_interrupt_failed"


async def test_the_live_session_appends_the_framed_fact_as_session_commentary():
    from jarvis.domain.voice_frontend import VoiceOperationKind
    from jarvis.runtime.live_frontend_session import LiveFrontendSession
    from tests.unit.test_speech_bridge import FakeVoiceFrontend, _appends, _ready

    frontend = FakeVoiceFrontend()
    await _ready(frontend)
    session = LiveFrontendSession(frontend, "live-session")
    await session.speak(_event_speech())
    assert _appends(frontend) == [(VoiceOperationKind.SPOKEN_RESULT, LIVE_EVENT_FRAME + FACT)]
    [(_, operation, _)] = [call for call in frontend.calls if call[0] is VoiceOperationKind.SPOKEN_RESULT]
    assert operation.correlation.provider_delegation_id is None  # jamais la réponse d'une délégation


async def test_a_real_core_turns_the_interrupting_announcement_into_an_event_speech(symphonia, tmp_path):  # noqa: F811
    """Bout à bout côté Core : long-poll → `next_notices` → `announce_notice` → `brain.speech.requested` `result` dont
    le `work_id` porte la prise d'acte, sans tour envoyé au PA."""

    import aiohttp
    from aiohttp.test_utils import TestServer

    from jarvis.core.v2_app import JarvisCoreApplication
    from jarvis.protocol.server import LocalProtocolServer
    from tests.unit.test_symphonia_brain_backend import QUESTION

    token = "t" * 48
    backend, journal = backend_for(symphonia, tmp_path)
    core = JarvisCoreApplication(data_root=tmp_path / "data", brain_backend=backend, diagnostics=journal)
    await core.start()
    server = TestServer(LocalProtocolServer(core, host="127.0.0.1", port=0, token=token,
                                            assistant_status=backend.assistant_status)._app())
    await server.start_server()
    queue = core.events.subscribe(max_queue=512)
    try:
        await backend.start_connection()
        await until(lambda: backend.connection.state is sa.ConnectionState.READY)
        core.voice_channel.started_at -= 10.0
        conversation_id = (await core.sessions.current()).binding.conversation_id
        body = {"content": QUESTION, "correlation_id": "voice:1", "source": "realtime", "addressing": "addressed"}
        async with aiohttp.ClientSession(headers={"Authorization": f"Bearer {token}"}) as http:
            async with http.post(f"http://127.0.0.1:{server.port}/v1/conversations/{conversation_id}/brain-turns",
                                 json=body) as response:
                assert response.status == 202
        await until(lambda: not core.brain.active_turn_count)
        item = symphonia.queue_announcement(FACT, kind="attention_settled", interrupt=True,
                                            source={"kind": "question", "id": "q_1"})

        async def speech_of(text):  # noqa: ANN001, ANN202
            while True:
                envelope = await queue.get()
                if (envelope.message_type == "brain.speech.requested"
                        and (envelope.payload or {}).get("text") == text):
                    return envelope

        envelope = await asyncio.wait_for(speech_of(FACT), 5)
    finally:
        core.events.unsubscribe(queue)
        await server.close()
        await core.stop()
        await backend.close()

    payload = envelope.payload
    assert payload["kind"] == "result" and payload["work_id"] == f"event_interrupt:{item['announcement_id']}"
    assert payload.get("expires_at")  # une prise d'acte trop tardive n'est plus dite
    assert len(dispatches(symphonia)) == 1  # le seul tour envoyé est celui de la personne
