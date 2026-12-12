"""Maestro pose à la voix les questions du grill du Board (Slice 15 agent-delegation-module-v1).

Contrat client : `docs/symphonia-assistant-mode.md` § 7 quater (contrat Symphonia `maestro-interface.md` § 6.5.2). Ce
fichier prouve, maillon par maillon :

- le fil : l'annonce `question_opened` (fixture copiée à l'octet de Symphonia) se lit, sans `interrupt` ;
- Core (le backend Symphonia) : elle n'est JAMAIS rendue pendant un tour en vol (attente normale, `announcement.held`),
  puis devient une parole `result` de `work_id` `question_opened:<annonce>`, sans échéance ; elle ne passe pas par la
  file des interruptions ; jamais un tour ;
- GPT-Live : les faits sont encadrés (« pose cette question … quand tu as fini ta phrase, avec ses choix et la
  recommandation »), jamais un texte à lire ; c'est une parole de séance, jamais la réponse d'une délégation ;
- la bouche : elle ne coupe pas Maestro (aucun `interrupt_output`), elle attend la fin de sa phrase.
"""

from __future__ import annotations

import asyncio

import jarvis.domain.symphonia_assistant as sa
from jarvis.domain.speech_bridge import (
    LIVE_QUESTION_FRAME,
    live_commentary,
    parse_event_interrupt_work_id,
    parse_question_opened_work_id,
    question_opened_work_id,
)
from jarvis.domain.v2 import ProtocolEnvelope, SpeechKind, SpeechPriority, SpeechProvenance, SpeechRequest
from tests.fakes.speech_context import source
from tests.unit.test_event_interrupt import _scheduler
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

    assert notices == ({"text": content, "kind": "result", "supersedes_key": None, "ttl_s": None,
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
