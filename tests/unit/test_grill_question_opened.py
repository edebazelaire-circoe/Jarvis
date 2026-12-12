"""Maestro pose à la voix les questions du grill du Board (Slice 15 agent-delegation-module-v1).

Contrat client : `docs/symphonia-assistant-mode.md` § 7 quater (contrat Symphonia `maestro-interface.md` § 6.5.2). Ce
fichier prouve, maillon par maillon :

- le fil : l'annonce `question_opened` (fixture copiée à l'octet de Symphonia) se lit, sans `interrupt` ;
- Core (le backend Symphonia) : elle n'est JAMAIS rendue pendant un tour en vol (attente normale, `announcement.held`),
  puis devient une parole `result` de `work_id` `question_opened:<annonce>`, sans échéance ; elle ne passe pas par la
  file des interruptions ; jamais un tour ;
- GPT-Live : les faits sont encadrés (« pose cette question … quand tu as fini ta phrase, avec ses choix et la
  recommandation »), jamais un texte à lire ; c'est une parole de séance, jamais la réponse d'une délégation ;
- la bouche : elle ne coupe pas Maestro (aucun `interrupt_output`), elle attend la fin de sa phrase ;
- une question réglée à l'écran avant d'être dite n'est jamais posée : retirée de la file des annonces du backend
  (même poll, ou poll suivant pendant un tour en vol), ou remplacée dans la file de la bouche par la prise d'acte de sa
  réponse (même emplacement de parole) ; une question déjà dite n'est touchée nulle part.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace

import jarvis.domain.symphonia_assistant as sa
from jarvis.domain.speech_bridge import (
    LIVE_QUESTION_FRAME,
    live_commentary,
    parse_event_interrupt_work_id,
    parse_question_opened_work_id,
    question_opened_work_id,
    question_slot_key,
)
from jarvis.domain.v2 import ProtocolEnvelope, SpeechKind, SpeechPriority, SpeechProvenance, SpeechRequest
from tests.fakes.speech_context import source
from tests.unit.test_event_interrupt import _event_speech, _scheduler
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
from tests.unit.test_voice_duplex import CONVERSATION

FIXTURE = "actions_poll_response_question_opened.json"


# ---------------------------------------------------------------------- le fil


def test_the_symphonia_fixture_reads_as_a_non_interrupting_grill_question():
    [item] = sa.ActionsPoll.from_payload(load(FIXTURE)).announcements
    assert item.kind == sa.ANNOUNCEMENT_KIND_QUESTION_OPENED == "question_opened"
    assert item.interrupt is False and "interrupt" not in item.to_payload()
    assert item.source == sa.AnnouncementSource("question", "qin-7d2b9e4f1a6c")
    assert "Recommandation : « Le périmètre »" in item.content


# ---------------------------------------------------------------------- Core : après le tour en vol, jamais un tour


async def test_a_grill_question_waits_for_the_turn_in_flight_then_becomes_a_question_speech(symphonia, tmp_path):  # noqa: F811
    content = load(FIXTURE)["announcements"][0]["content"]
    symphonia.default_script = TurnScript(delay_s=0.6)
    backend, journal = backend_for(symphonia, tmp_path)
    try:
        await connected(backend)
        turn = asyncio.ensure_future(backend.run_turn(a_turn(), STATE, BrainSink()))
        await until(lambda: dispatches(symphonia))
        item = symphonia.queue_announcement(content, kind="question_opened",
                                            source={"kind": "question", "id": "qin-7d2b9e4f1a6c"})
        relay = asyncio.ensure_future(backend.next_notices())
        await until(lambda: journal.of("announcement.held"))
        assert not relay.done()  # la question attend la réponse du tour en vol, comme toute parole
        await asyncio.wait_for(turn, 5)
        notices = await asyncio.wait_for(relay, 5)
    finally:
        await backend.close()

    assert notices == ({"text": content, "kind": "result", "supersedes_key": "question:qin-7d2b9e4f1a6c", "ttl_s": None,
                        "work_id": f"question_opened:{item['announcement_id']}"},)
    received = journal.of("announcement.received")[0]
    assert received["kind"] == "question_opened" and "unknown_kind" not in received and "interrupt" not in received
    relayed = journal.of("announcement.relayed")[0]
    assert relayed["source_kind"] == "question" and relayed["source_id"] == "qin-7d2b9e4f1a6c"
    assert content not in repr(journal.rows)  # jamais le texte au journal
    assert len(dispatches(symphonia)) == 1  # jamais un tour


async def test_a_grill_question_and_a_mission_report_keep_their_own_speech(symphonia, tmp_path):  # noqa: F811
    backend, _journal = backend_for(symphonia, tmp_path)
    try:
        await connected(backend)
        question = symphonia.queue_announcement("Question ?", kind="question_opened",
                                                source={"kind": "question", "id": "qin-1"})
        symphonia.queue_announcement("C'est fait.")
        notices = await asyncio.wait_for(backend.next_notices(), 5)
    finally:
        await backend.close()

    by_text = {notice["text"]: notice["work_id"] for notice in notices}
    assert by_text == {"Question ?": f"question_opened:{question['announcement_id']}", "C'est fait.": None}


# ---------------------------------------------------------------------- GPT-Live : des faits à poser, pas un script


def test_gpt_live_receives_the_question_framed_never_a_sentence_to_read():
    ref = "mann_" + "c" * 32
    work_id = question_opened_work_id(ref)
    assert parse_question_opened_work_id(work_id) == ref
    assert parse_event_interrupt_work_id(work_id) is None  # rien ne coupe Maestro pour elle
    assert parse_question_opened_work_id("event_interrupt:" + ref) is None
    facts = "Grill du Board pose une question à la personne : « Qui valide ? »."
    assert live_commentary(work_id, facts) == LIVE_QUESTION_FRAME + facts
    for needle in ("pose cette question à la personne quand tu as fini ta phrase", "avec ses choix et la recommandation",
                   "ce n'est pas un texte à lire", "ne choisis jamais à sa place"):
        assert needle in LIVE_QUESTION_FRAME, needle


async def test_the_live_session_says_it_as_session_context_never_as_a_delegation_result():
    from jarvis.domain.voice_frontend import VoiceOperationKind
    from jarvis.runtime.live_frontend_session import LiveFrontendSession
    from tests.unit.test_speech_bridge import FakeVoiceFrontend, _appends, _ready

    frontend = FakeVoiceFrontend()
    await _ready(frontend)
    session = LiveFrontendSession(frontend, "live-session")
    request = _question_speech()
    await session.speak(request)
    assert _appends(frontend) == [(VoiceOperationKind.SPOKEN_RESULT, LIVE_QUESTION_FRAME + request.text)]
    [(_, operation, _)] = [call for call in frontend.calls if call[0] is VoiceOperationKind.SPOKEN_RESULT]
    assert operation.correlation.provider_delegation_id is None  # jamais la réponse d'une délégation


# ---------------------------------------------------------------------- la bouche : sans couper Maestro


def _question_speech(text: str = "Grill du Board pose une question à la personne : « Qui valide ? ».") -> SpeechRequest:
    return SpeechRequest(conversation_id=CONVERSATION, text=text, kind=SpeechKind.RESULT,
                         priority=SpeechPriority.NORMAL, correlation_id="c1", source=source("c1"),
                         provenance=SpeechProvenance.BRAIN, work_id=question_opened_work_id("mann_" + "d" * 32))


async def test_the_mouth_never_cuts_maestro_for_a_grill_question():
    scheduler, session, journal = await _scheduler()
    cuts: list[str] = []

    async def interrupt(reason: str) -> bool:
        cuts.append(reason)
        return True

    scheduler.interrupt_output = interrupt
    request = _question_speech()
    try:
        await scheduler.handle_core_event(ProtocolEnvelope(message_type="brain.speech.requested",
                                                           payload=request.to_payload()))
        await until(lambda: session.spoken)
    finally:
        await scheduler.stop()

    assert cuts == [] and [item.id for item in session.spoken] == [request.id]
    assert not journal.of("voice.event_interrupt")


# ---------------------------------------------------------------------- réglée à l'écran avant d'être dite : jamais posée

QID = "qin-7d2b9e4f1a6c"


async def test_a_question_settled_in_the_same_poll_is_never_asked(symphonia, tmp_path):  # noqa: F811
    backend, journal = backend_for(symphonia, tmp_path)
    try:
        await connected(backend)
        question = symphonia.queue_announcement("Question ?", kind="question_opened",
                                                source={"kind": "question", "id": QID})
        settled = symphonia.queue_announcement("Réponse cliquée.", kind="attention_settled", interrupt=True,
                                               source={"kind": "question", "id": QID})
        notices = await asyncio.wait_for(backend.next_notices(), 5)
        assert backend.connection.announcements_empty()  # la question n'attend plus nulle part
    finally:
        await backend.close()

    assert notices == ({"text": "Réponse cliquée.", "kind": "result", "supersedes_key": question_slot_key(QID),
                        "ttl_s": 30.0, "work_id": f"event_interrupt:{settled['announcement_id']}"},)
    [withdrawn] = journal.of("announcement.withdrawn")
    assert withdrawn["announcement_id"] == question["announcement_id"] and withdrawn["source_id"] == QID
    assert withdrawn["settled_by"] == settled["announcement_id"] and withdrawn["reason"] == "settled_on_screen"
    assert "Question ?" not in repr(journal.rows)  # jamais le texte au journal


async def test_a_question_held_by_a_turn_then_settled_by_the_next_poll_is_never_asked(symphonia, tmp_path):  # noqa: F811
    symphonia.default_script = TurnScript(delay_s=0.8)
    backend, journal = backend_for(symphonia, tmp_path)
    try:
        await connected(backend)
        turn = asyncio.ensure_future(backend.run_turn(a_turn(), STATE, BrainSink()))
        await until(lambda: dispatches(symphonia))
        question = symphonia.queue_announcement("Question ?", kind="question_opened",
                                                source={"kind": "question", "id": QID})
        relay = asyncio.ensure_future(backend.next_notices())
        await until(lambda: journal.of("announcement.held"))  # poll 1 : la question attend le tour en vol
        settled = symphonia.queue_announcement("Réponse cliquée.", kind="attention_settled", interrupt=True,
                                               source={"kind": "question", "id": QID})
        notices = await asyncio.wait_for(relay, 5)  # poll 2 : la prise d'acte passe aussitôt
        await asyncio.wait_for(turn, 5)
        assert backend.connection.announcements_empty()  # après le tour, rien à poser
    finally:
        await backend.close()

    assert [notice["work_id"] for notice in notices] == [f"event_interrupt:{settled['announcement_id']}"]
    [withdrawn] = journal.of("announcement.withdrawn")
    assert withdrawn["announcement_id"] == question["announcement_id"]
    assert not [row for row in journal.of("announcement.relayed") if row["kind"] == "question_opened"]


async def test_a_question_already_relayed_is_left_alone_by_its_settlement(symphonia, tmp_path):  # noqa: F811
    backend, journal = backend_for(symphonia, tmp_path)
    try:
        await connected(backend)
        symphonia.queue_announcement("Question ?", kind="question_opened", source={"kind": "question", "id": QID})
        [asked] = await asyncio.wait_for(backend.next_notices(), 5)
        symphonia.queue_announcement("Réponse cliquée.", kind="attention_settled", interrupt=True,
                                     source={"kind": "question", "id": QID})
        [ack] = await asyncio.wait_for(backend.next_notices(), 5)
    finally:
        await backend.close()

    assert asked["work_id"].startswith("question_opened:") and ack["work_id"].startswith("event_interrupt:")
    assert asked["supersedes_key"] == ack["supersedes_key"] == question_slot_key(QID)
    assert not journal.of("announcement.withdrawn")


async def test_an_approval_settlement_withdraws_no_question(symphonia, tmp_path):  # noqa: F811
    backend, journal = backend_for(symphonia, tmp_path)
    try:
        await connected(backend)
        symphonia.queue_announcement("Question ?", kind="question_opened", source={"kind": "question", "id": QID})
        symphonia.queue_announcement("Plugin autorisé.", kind="attention_settled", interrupt=True,
                                     source={"kind": "approval", "id": QID})
        [ack] = await asyncio.wait_for(backend.next_notices(), 5)
        [asked] = await asyncio.wait_for(backend.next_notices(), 5)
    finally:
        await backend.close()

    assert ack["supersedes_key"] is None and asked["work_id"].startswith("question_opened:")
    assert not journal.of("announcement.withdrawn")


def _started_output(journal) -> str:  # noqa: ANN001
    """La sortie de la dernière parole démarrée, telle que la bouche l'a tracée."""

    return journal.of("voice.speech.started")[-1]["data"]["output_id"]


def _slotted_question() -> SpeechRequest:
    return replace(_question_speech(), supersedes_key=question_slot_key(QID))


def _slotted_settlement() -> SpeechRequest:
    return replace(_event_speech("La personne a répondu à l'écran."), supersedes_key=question_slot_key(QID))


async def test_the_mouth_drops_a_question_not_yet_started_when_its_answer_settles_on_screen():
    scheduler, session, journal = await _scheduler()
    cuts: list[str] = []

    async def interrupt(reason: str) -> bool:
        # Ce que fait le vrai bridge (`_barge_in`) : il coupe la phrase en cours (gel de la bouche compris).
        cuts.append(reason)
        cut = _started_output(journal)
        scheduler.note_interruption(None)
        await scheduler.note_output_event(ProtocolEnvelope(message_type="realtime.response_done",
                                                           payload={"output_id": cut, "status": "cancelled"}))
        return True

    scheduler.interrupt_output = interrupt
    sentence = SpeechRequest(conversation_id=CONVERSATION, text="Je t'explique la suite.", kind=SpeechKind.RESULT,
                             priority=SpeechPriority.NORMAL, correlation_id="c1", source=source("c1"),
                             provenance=SpeechProvenance.BRAIN)
    question, settlement = _slotted_question(), _slotted_settlement()
    try:
        await scheduler.handle_core_event(ProtocolEnvelope(message_type="brain.speech.requested",
                                                           payload=sentence.to_payload()))
        await until(lambda: journal.of("voice.speech.started"))  # Maestro parle
        await scheduler.handle_core_event(ProtocolEnvelope(message_type="brain.speech.requested",
                                                           payload=question.to_payload()))
        await until(lambda: journal.of("voice.speech.queued")[1:])  # la question attend la fin de sa phrase
        await scheduler.handle_core_event(ProtocolEnvelope(message_type="brain.speech.requested",
                                                           payload=settlement.to_payload()))
        await until(lambda: len(session.spoken) == 2)
        await asyncio.sleep(0.2)
    finally:
        await scheduler.stop()

    assert cuts == ["event_interrupt"]
    # La question réglée à l'écran n'est jamais posée : la prise d'acte l'a remplacée dans la file.
    assert [item.work_id for item in session.spoken] == [None, settlement.work_id]
    [dropped] = [row["data"] for row in journal.of("voice.speech.superseded")
                 if row["data"]["work_id"] == question.work_id]
    assert dropped["reason"] == "superseded"


async def test_the_mouth_leaves_an_already_spoken_question_alone():
    scheduler, session, journal = await _scheduler()

    async def interrupt(reason: str) -> bool:
        return False

    scheduler.interrupt_output = interrupt
    question, settlement = _slotted_question(), _slotted_settlement()
    try:
        await scheduler.handle_core_event(ProtocolEnvelope(message_type="brain.speech.requested",
                                                           payload=question.to_payload()))
        await until(lambda: journal.of("voice.speech.started"))
        await scheduler.note_output_event(ProtocolEnvelope(message_type="realtime.response_done",
                                                           payload={"output_id": _started_output(journal),
                                                                    "status": "completed"}))
        await until(lambda: journal.of("voice.speech.completed"))  # la question a été dite jusqu'au bout
        await scheduler.handle_core_event(ProtocolEnvelope(message_type="brain.speech.requested",
                                                           payload=settlement.to_payload()))
        await until(lambda: len(session.spoken) == 2)
    finally:
        await scheduler.stop()

    assert [item.work_id for item in session.spoken] == [question.work_id, settlement.work_id]
    assert not [row for row in journal.of("voice.speech.superseded") if row["data"]["work_id"] == question.work_id]
