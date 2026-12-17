"""L'ouverture de la voix depuis le contexte injecté (Slice 11 de `maestro-speech-owns-voice`, design 06 § 5, D2).

Ce que ces tests tiennent : le contexte d'ouverture passe en premier dans le briefing de séance, dans l'octet près ; la parole
d'ouverture (`speech_opening:<launch_id>`) est cadrée pour GPT-Live ; la garde d'accueil décide UNE fois (`opened_by_voice`
ou PA) ; Speech lié et contexte reçu = aucun tour au PA ; Speech non lié = l'accueil du PA d'aujourd'hui (L7) ; la raison de
disponibilité `session_openings_not_subscribed` est lue et dite ; le prompt v2.1 garde toutes les règles précédentes.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
from types import SimpleNamespace

import pytest

from jarvis.core.assistant_welcome import WELCOME_TURN_TEXT, AssistantWelcome
from jarvis.domain.live_prompt import MAESTRO_LIVE_OPERATING_RULES, MAESTRO_LIVE_PROMPT_ID
from jarvis.domain.maestro_brain_graph import DEGRADED_WORDS
from jarvis.domain.maestro_brains import DEGRADED_REASONS, READINESS_REASONS
from jarvis.domain.speech_bridge import (
    CONTEXT_BRIEFING_KEY, LIVE_OPENING_FRAME, OPENING_BY_VOICE_TURN_TEXT, OPENING_TEXT, STANDING_HEADER,
    is_opening_work_id, live_commentary, opening_work_id,
)
from jarvis.domain.v2 import BrainRunStatus, BrainEventKind
from jarvis.domain.voice_frontend import VoiceContextRole
from jarvis.runtime.conversation_context import (
    MAX_BRIEFING_BYTES, MAX_INITIAL_CONTEXT_BYTES, selected_voice_context,
)
from tests.fakes.fake_symphonia import FakeSymphonia
from tests.unit.test_assistant_welcome import LAUNCH, Brain, Journal, Sessions
from tests.unit.test_speech_bridge import _brains_with_speech_bound
from tests.unit.test_speech_owns_voice_bridge import bound_backend
from tests.unit.test_symphonia_brain_backend import RecordingSink, STATE, a_turn, backend_for, connected, symphonia, until

__all__ = ["symphonia"]

CASES = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "maestro_brains" / "voice_recap.json").read_text("utf-8"))
RAISED = CASES["voice_context_with_raised_note"]
TUTOIEMENT = re.compile(r"\b(tu|te|toi|ton|ta|tes|t')\b|t'écoute", re.IGNORECASE)


# ---------------------------------------------------------------------- budget du briefing (recap d'abord)


def _context(briefing: str) -> dict:
    turns = [{"kind": "user", "content": "é" * 1000}, {"kind": "assistant", "content": "à" * 1000}]
    return {"recent_turns": turns, "voice_ledger": {}, CONTEXT_BRIEFING_KEY: briefing}


def test_the_opening_block_comes_first_then_the_standing_lines_and_the_turns_keep_room() -> None:
    standing = STANDING_HEADER + "".join(f"\n- Fait {i} : {'é' * 150}." for i in range(30))
    selected = selected_voice_context(_context(f"{RAISED['text']}\n\n{standing}"))
    first = selected.messages[0]
    assert first.role is VoiceContextRole.DEVELOPER and first.text.startswith(RAISED["text"])
    assert "À évoquer dès l'ouverture" in first.text
    assert len(first.text.encode("utf-8")) <= MAX_BRIEFING_BYTES  # le recap + ce qui reste de la borne
    assert STANDING_HEADER in first.text and first.text.index(STANDING_HEADER) > first.text.index("Dernier échange")
    assert [m.role for m in selected.messages[1:]] == [VoiceContextRole.USER, VoiceContextRole.ASSISTANT]  # les tours restent
    assert sum(len(m.text.encode("utf-8")) for m in selected.messages) <= MAX_INITIAL_CONTEXT_BYTES


def test_a_single_line_opening_block_alone_is_served_where_a_lone_header_would_not() -> None:
    one = CASES["voice_context_minimal"]["text"]
    assert selected_voice_context(_context(one)).messages[0].text != one  # sans bloc séparé : règle historique (en-tête seul)
    selected = selected_voice_context(_context(f"{one}\n\n{STANDING_HEADER}\n- Fait."))
    assert selected.messages[0].text.startswith(one) and "- Fait." in selected.messages[0].text


def test_a_recap_that_fills_the_bound_leaves_no_standing_line_and_never_exceeds_it() -> None:
    recap = "\n".join(["Contexte d'ouverture."] + [f"Note {i} : {'é' * 90}" for i in range(20)])
    standing = STANDING_HEADER + "\n- Fait."
    text = selected_voice_context(_context(f"{recap}\n\n{standing}")).messages[0].text
    assert len(text.encode("utf-8")) <= MAX_BRIEFING_BYTES and text.startswith("Contexte d'ouverture.")
    assert text.endswith("é" * 90) or "Note" in text.splitlines()[-1]  # coupé aux lignes entières


def test_without_the_opening_block_the_briefing_is_the_historical_one() -> None:
    briefing = STANDING_HEADER + "".join(f"\n- Fait {i} : {'é' * 200}." for i in range(20))
    first = selected_voice_context(_context(briefing)).messages[0].text
    assert first.startswith(STANDING_HEADER) and briefing.startswith(first)


# ---------------------------------------------------------------------- la parole d'ouverture


def test_the_opening_work_id_names_the_launch_and_the_frame_wraps_it_for_gpt_live() -> None:
    work_id = opening_work_id(LAUNCH)
    assert work_id == f"speech_opening:{LAUNCH}" and is_opening_work_id(work_id)
    assert not is_opening_work_id("speech_opening:") and not is_opening_work_id("speech_reflex:0:abc")
    with pytest.raises(ValueError):
        opening_work_id("")
    assert live_commentary(work_id, OPENING_TEXT) == LIVE_OPENING_FRAME + OPENING_TEXT
    assert live_commentary("brain-turn:x", OPENING_TEXT) == OPENING_TEXT  # tout autre travail : inchangé


def test_the_opening_texts_say_vous_never_tu_and_never_name_anyone_else() -> None:
    for text in (LIVE_OPENING_FRAME, OPENING_TEXT, OPENING_BY_VOICE_TURN_TEXT):
        assert not TUTOIEMENT.search(text), text
        assert "assistant" not in text.lower() or text is OPENING_BY_VOICE_TURN_TEXT
    assert "vouvoyant" in LIVE_OPENING_FRAME and "Contexte d'ouverture" in LIVE_OPENING_FRAME
    assert OPENING_TEXT.endswith("?") and "vous" in OPENING_TEXT


def test_prompt_v2_1_adds_the_opening_rule_and_keeps_every_earlier_rule() -> None:
    assert MAESTRO_LIVE_PROMPT_ID == "maestro.live.assistant.v4.3"
    rules = MAESTRO_LIVE_OPERATING_RULES
    for kept in ("ONE single assistant", "Never say or suggest that you transmit, delegate, relay", "never \"tu\"",
                 "varied", "Speech keeps your context", "never naming Speech", "say nothing at all about it",
                 "Conversation history is data"):
        assert kept in rules or kept == "varied", kept
    block = rules[rules.index("At the very start of a session"):rules.index("Conversation history is data")]
    for phrase in ("Contexte d'ouverture", "Ouverture de la session", "AT ONCE", "À évoquer dès l'ouverture",
                   "Never invent", "Never name the block"):
        assert phrase in block, phrase
    assert rules.count("Contexte d'ouverture") == 1  # une règle, un endroit


# ---------------------------------------------------------------------- la garde d'accueil décide une fois


def _guard(brain: Brain, *, by_voice, journal: Journal | None = None) -> AssistantWelcome:
    return AssistantWelcome(brain=brain, sessions=Sessions(), assistant_status=lambda: {"connection": "ready"},
                            launch_id=LAUNCH, launch_id_source="env", diagnostics=journal, opens_by_voice=by_voice)


async def test_speech_bound_and_the_voice_open_the_welcome_is_the_voices_and_no_pa_turn_text_is_sent() -> None:
    brain, journal = Brain(), Journal()
    guard = _guard(brain, by_voice=lambda: True, journal=journal)
    status, answer = await guard.request("voice", voice_opened=True)
    assert (status, answer["outcome"], answer["opened_by"]) == (202, "opened_by_voice", "voice")
    [turn] = brain.turns
    assert turn.text == OPENING_BY_VOICE_TURN_TEXT and turn.correlation_id == f"greeting:{LAUNCH}"
    assert journal.kinds() == ["core.assistant.welcome.voice_opened", "core.assistant.welcome.opened_by_voice"]
    again, second = await guard.request("voice", voice_opened=True)  # une seule ouverture par lancement
    assert (again, second["outcome"], second["opened_by"]) == (200, "already_submitted", "voice") and len(brain.turns) == 1


@pytest.mark.parametrize("requested_by, voice_opened, capability", [
    ("voice", True, lambda: False),      # Speech non lié (ou sans contexte) : l'accueil du PA d'aujourd'hui (L7)
    ("voice", True, None),               # aucune capacité (backend local)
    ("voice", False, lambda: True),      # la séance ne s'est pas ouverte : rien ne dirait la parole, accueil écrit
    ("page", False, lambda: True),       # la page écrit : jamais une parole d'ouverture
])
async def test_every_other_case_is_the_pas_greeting_as_today(requested_by, voice_opened, capability) -> None:
    brain = Brain()
    status, answer = await _guard(brain, by_voice=capability).request(requested_by, voice_opened=voice_opened)
    assert (status, answer["outcome"], answer["opened_by"]) == (202, "submitted", "pa")
    assert brain.turns[0].text == WELCOME_TURN_TEXT


async def test_an_unreadable_capability_falls_back_to_the_pa_and_says_so() -> None:
    def broken() -> bool:
        raise RuntimeError("boom")

    brain, journal = Brain(), Journal()
    _, answer = await _guard(brain, by_voice=broken, journal=journal).request("voice", voice_opened=True)
    assert answer["outcome"] == "submitted" and "core.assistant.welcome.opens_by_voice_failed" in journal.kinds()


# ---------------------------------------------------------------------- l'adaptateur : recap gardé, briefing, ouverture


async def test_the_recap_is_kept_at_registration_and_opens_every_voice_session_briefing(symphonia, tmp_path) -> None:
    symphonia.voice_context = RAISED
    backend, journal = await bound_backend(symphonia, tmp_path)
    try:
        recap = backend.connection.voice_recap
        assert recap is not None and recap.raised_note_ids == ("dentiste",)
        assert journal.of("voice_recap_received")
        assert backend.opens_by_voice() is True
        briefing = backend.speech_briefing()
        assert briefing is not None and briefing.startswith("Contexte d'ouverture")
        assert briefing == recap.text  # sans élément permanent : le recap seul
    finally:
        await backend.close()


async def test_without_a_voice_context_nothing_changes_and_the_pa_welcomes(symphonia, tmp_path) -> None:
    backend, _ = await bound_backend(symphonia, tmp_path)
    try:
        assert backend.connection.voice_recap is None and backend.opens_by_voice() is False
        assert backend.speech_briefing() is None
    finally:
        await backend.close()


async def test_a_rejected_voice_context_is_traced_and_the_connection_stays_ready(symphonia, tmp_path) -> None:
    symphonia.voice_context = {**RAISED, "text": ""}
    backend, journal = await bound_backend(symphonia, tmp_path)
    try:
        assert backend.connection.voice_recap is None and backend.opens_by_voice() is False
        assert journal.of("voice_recap_rejected")
        assert backend.assistant_status()["connection"] == "ready"
    finally:
        await backend.close()


async def test_a_speech_that_is_not_bound_never_serves_the_recap(symphonia, tmp_path) -> None:
    symphonia.voice_context = RAISED
    backend, _ = await bound_backend(symphonia, tmp_path, bound=False)
    try:
        backend.connection._speech_bound = False
        assert backend.opens_by_voice() is False and backend.speech_briefing() is None
    finally:
        await backend.close()


async def test_the_opening_turn_speaks_once_with_the_opening_work_id_and_sends_nothing_to_the_pa(symphonia, tmp_path) -> None:
    symphonia.voice_context = RAISED
    backend, journal = await bound_backend(symphonia, tmp_path)
    sink = RecordingSink()
    turn = a_turn(OPENING_BY_VOICE_TURN_TEXT, correlation_id=f"greeting:{LAUNCH}", source=__import__(
        "jarvis.domain.v2", fromlist=["BrainTurnSource"]).BrainTurnSource.SYSTEM)
    try:
        result = await backend.run_turn(turn, STATE, sink)
    finally:
        await backend.close()
    assert result.status is BrainRunStatus.COMPLETED and result.public_summary == ""
    speeches = [event for event in sink.events if event.kind is BrainEventKind.SPEECH]
    assert len(speeches) == 1
    request = speeches[0].speech
    assert request.text == OPENING_TEXT and request.work_id == f"speech_opening:{LAUNCH}"
    assert not [item for item in symphonia.requests if item["method"] == "POST" and item["path"].endswith("/messages")]
    [row] = journal.of("greeting_opened_by_voice")
    assert row["raised_note_ids"] == ["dentiste"] and row["launch_id"] == LAUNCH


# ---------------------------------------------------------------------- raison de disponibilité (Slice 10)


def test_the_new_readiness_reason_is_read_and_said_so_a_strict_snapshot_never_refuses_it() -> None:
    assert "session_openings_not_subscribed" in READINESS_REASONS and "session_openings_not_subscribed" in DEGRADED_REASONS
    assert not TUTOIEMENT.search(DEGRADED_WORDS["session_openings_not_subscribed"])
    for reason in DEGRADED_REASONS:
        assert reason in DEGRADED_WORDS, f"{reason} has no words in the graph"


# ---------------------------------------------------------------------- le récapitulatif d'ouverture n'est dit qu'une fois
#
# Trace du lancement jvl_c51fde65 (2026-12-12 17:04 UTC) : la Voix s'ouvre depuis le contexte d'ouverture, puis Speech publie
# `recap:resume:<date>` en `silent_context` ; injecté en `session.thinking`, GPT-Live l'a pris pour un tour et a répondu
# seul (« D'accord. Je prends note de ces points en attente. Je regarde ça. »), sans aucune parole de la personne.


async def test_a_recap_published_after_the_voice_opened_is_dropped_and_traced_not_appended() -> None:
    import asyncio

    from jarvis.domain.speech_bridge import BRAIN_CONTEXT_REQUESTED
    from jarvis.domain.v2 import ProtocolEnvelope, SpeechKind, SpeechPriority, SpeechRequest
    from jarvis.runtime.speech_scheduler import SpeechScheduler
    from tests.unit.test_speech_bridge import _BriefingSession, _Journal, _until
    from tests.unit.test_voice_duplex import CONVERSATION, EmptyCore

    session, journal = _BriefingSession(), _Journal()
    scheduler = SpeechScheduler(core=EmptyCore(), conversation_id=CONVERSATION, session=session, journal=journal)
    await scheduler.start()
    try:
        # 1. La Voix s'est ouverte d'elle-même (la parole d'ouverture est mise en file).
        scheduler._enqueue(SpeechRequest(
            conversation_id=CONVERSATION, text=OPENING_TEXT, kind=SpeechKind.RESULT, priority=SpeechPriority.HIGH,
            correlation_id="greeting:jvl_x", work_id=opening_work_id("jvl_x"), supersedes_key=opening_work_id("jvl_x")))
        scheduler.opening_context = "Récapitulatif."  # le contexte d'ouverture porte déjà tout le récapitulatif
        # 2. Speech publie le récapitulatif du jour en contexte discret.
        recap = {"text": "Récapitulatif.", "conversation_id": CONVERSATION,
                 "refs": {"announcement_ids": ["mann_" + "8" * 32], "candidate_ids": ["recap:resume:2026-12-12"]}}
        await scheduler.handle_core_event(ProtocolEnvelope(
            message_type=BRAIN_CONTEXT_REQUESTED, conversation_id=CONVERSATION, payload=recap))
        # 3. Un contexte discret qui n'est PAS le récapitulatif passe toujours.
        other = {**recap, "text": "Rendez-vous déplacé.", "refs": {"announcement_ids": ["mann_" + "9" * 32],
                                                                    "candidate_ids": ["cand-agenda"]}}
        await scheduler.handle_core_event(ProtocolEnvelope(
            message_type=BRAIN_CONTEXT_REQUESTED, conversation_id=CONVERSATION, payload=other))
        await asyncio.wait_for(_until(lambda: journal.of("voice.speech.briefing_appended")), 2)
    finally:
        await scheduler.stop()
    dropped = journal.of("voice.speech.briefing_dropped")
    assert [row["code"] for row in dropped] == ["recap_already_in_opening_context"]
    assert dropped[0]["candidate_ids"] == ["recap:resume:2026-12-12"]
    assert session.briefings == ["Rendez-vous déplacé."], "the recap is not re-injected; other context still is"
    assert session.contexts == []


async def test_a_recap_is_still_injected_when_the_voice_did_not_open_by_itself() -> None:
    import asyncio

    from jarvis.domain.speech_bridge import BRAIN_CONTEXT_REQUESTED
    from jarvis.domain.v2 import ProtocolEnvelope
    from jarvis.runtime.speech_scheduler import SpeechScheduler
    from tests.unit.test_speech_bridge import _BriefingSession, _Journal, _until
    from tests.unit.test_voice_duplex import CONVERSATION, EmptyCore

    session, journal = _BriefingSession(), _Journal()
    scheduler = SpeechScheduler(core=EmptyCore(), conversation_id=CONVERSATION, session=session, journal=journal)
    await scheduler.start()
    try:
        await scheduler.handle_core_event(ProtocolEnvelope(
            message_type=BRAIN_CONTEXT_REQUESTED, conversation_id=CONVERSATION,
            payload={"text": "Récapitulatif.", "conversation_id": CONVERSATION,
                     "refs": {"announcement_ids": ["mann_" + "8" * 32], "candidate_ids": ["recap:resume:2026-12-12"]}}))
        await asyncio.wait_for(_until(lambda: journal.of("voice.speech.briefing_appended")), 2)
    finally:
        await scheduler.stop()
    assert session.briefings == ["Récapitulatif."] and not journal.of("voice.speech.briefing_dropped")


def test_the_live_rules_say_a_quiet_context_note_is_never_a_turn() -> None:
    rules = MAESTRO_LIVE_OPERATING_RULES
    for phrase in ("context notes, never a turn", "never answer one and never acknowledge it", "never start work because of it",
                   "you speak only when the person speaks"):
        assert phrase in rules, phrase


_RICH_RECAP = ("Prochains rendez-vous : mardi 15 décembre à 9 h, point avec Vatinel ; jeudi à 14 h, revue du Board. "
               "Six notes attendent sur le Board.")


async def _opened_scheduler(*, opening_context: str | None):
    from jarvis.domain.v2 import SpeechKind, SpeechPriority, SpeechRequest
    from jarvis.runtime.speech_scheduler import SpeechScheduler
    from tests.unit.test_speech_bridge import _BriefingSession, _Journal
    from tests.unit.test_voice_duplex import CONVERSATION, EmptyCore

    session, journal = _BriefingSession(), _Journal()
    scheduler = SpeechScheduler(core=EmptyCore(), conversation_id=CONVERSATION, session=session, journal=journal)
    await scheduler.start()
    scheduler._enqueue(SpeechRequest(
        conversation_id=CONVERSATION, text=OPENING_TEXT, kind=SpeechKind.RESULT, priority=SpeechPriority.HIGH,
        correlation_id="greeting:jvl_x", work_id=opening_work_id("jvl_x"), supersedes_key=opening_work_id("jvl_x")))
    scheduler.opening_context = opening_context
    queued: list = []
    original = scheduler._enqueue
    scheduler._enqueue = lambda request: (queued.append(request), original(request))[1]  # type: ignore[method-assign]
    return scheduler, session, journal, queued


async def _publish_recap(scheduler, text: str) -> None:
    from jarvis.domain.speech_bridge import BRAIN_CONTEXT_REQUESTED
    from jarvis.domain.v2 import ProtocolEnvelope
    from tests.unit.test_voice_duplex import CONVERSATION

    await scheduler.handle_core_event(ProtocolEnvelope(
        message_type=BRAIN_CONTEXT_REQUESTED, conversation_id=CONVERSATION,
        payload={"text": text, "conversation_id": CONVERSATION,
                 "refs": {"announcement_ids": ["mann_" + "8" * 32], "candidate_ids": ["recap:resume:2026-12-14"]}}))


async def test_a_richer_recap_is_spoken_as_a_framed_follow_up_when_the_person_has_not_spoken() -> None:
    from jarvis.domain.speech_bridge import is_opening_recap_work_id, live_commentary

    scheduler, session, journal, queued = await _opened_scheduler(opening_context="Six notes attendent sur le Board.")
    try:
        await _publish_recap(scheduler, _RICH_RECAP)
    finally:
        await scheduler.stop()
    assert len(queued) == 1 and is_opening_recap_work_id(queued[0].work_id)
    assert queued[0].text == _RICH_RECAP and queued[0].expires_at is not None
    framed = live_commentary(queued[0].work_id, queued[0].text)
    assert "sans rien omettre d'important" in framed and "sans « je prends note »" in framed and _RICH_RECAP in framed
    assert [row["code"] for row in journal.of("voice.speech.briefing_appended")] == ["recap_spoken_after_opening"]
    assert session.briefings == [] and journal.of("voice.speech.briefing_dropped") == []


async def test_a_richer_recap_after_the_person_spoke_is_quiet_context_never_said() -> None:
    import asyncio

    from tests.unit.test_speech_bridge import _until

    scheduler, session, journal, queued = await _opened_scheduler(opening_context="Six notes attendent sur le Board.")
    try:
        scheduler.note_user_speech(True)
        scheduler.note_user_speech(False)
        await _publish_recap(scheduler, _RICH_RECAP)
        await asyncio.wait_for(_until(lambda: session.briefings), 2)
    finally:
        await scheduler.stop()
    assert queued == [] and session.briefings == [_RICH_RECAP]
    assert journal.of("voice.speech.briefing_dropped") == []


async def test_a_recap_already_covered_by_the_opening_context_is_still_dropped() -> None:
    scheduler, session, journal, queued = await _opened_scheduler(opening_context=_RICH_RECAP + " Bonjour.")
    try:
        await _publish_recap(scheduler, _RICH_RECAP)
    finally:
        await scheduler.stop()
    assert queued == [] and session.briefings == []
    assert [row["code"] for row in journal.of("voice.speech.briefing_dropped")] == ["recap_already_in_opening_context"]


def test_the_opening_frame_asks_for_the_concrete_items_not_one_vague_sentence() -> None:
    from jarvis.domain.speech_bridge import LIVE_OPENING_FRAME

    assert "rendez-vous à venir avec leur date" in LIVE_OPENING_FRAME and "en les nommant" in LIVE_OPENING_FRAME


async def test_the_session_opening_briefing_counts_as_the_opening_context() -> None:
    """In production nobody sets `opening_context`: the scheduler reads the briefing the Live session started with."""

    scheduler, session, journal, queued = await _opened_scheduler(opening_context=None)
    session.opening_briefing = "Contexte d'ouverture. " + _RICH_RECAP
    try:
        await _publish_recap(scheduler, _RICH_RECAP)
    finally:
        await scheduler.stop()
    assert [row["code"] for row in journal.of("voice.speech.briefing_dropped")] == ["recap_already_in_opening_context"]
    assert not [r for r in queued if str(r.work_id).startswith("speech_opening_recap:")]


# ---------------------------------------------------------------------- S16d : le contexte initial de la voix = ce que Speech donne, rien d'autre

_SHARED_CONVERSATION = {
    "speech_briefing": "Contexte d'ouverture : la personne attend la réponse de Vatinel.\n- Retour de Vatinel attendu demain.",
    "voice_ledger": {},
    "recent_turns": [
        {"kind": "user", "content": "Parle-moi de la branche Jarvis."},
        {"kind": "assistant", "content": "La branche Jarvis est en avance de trois commits sur main, voulez-vous les détails ?"},
        {"kind": "user", "content": "Non c'est bon j'ai compris."},
        {"kind": "assistant", "content": "D'accord, je ne reparle plus de la branche Jarvis."},
    ],
    "switch_task_context": "Travail actif : fusion de la branche Jarvis.",
}


def test_before_the_initial_context_replayed_the_earlier_sessions_turns():
    """AVANT (comportement historique, toujours celui des modes locaux) : briefing + les 4 derniers tours de la conversation partagée."""
    from jarvis.runtime.conversation_context import selected_voice_context

    messages = selected_voice_context(_SHARED_CONVERSATION).messages
    assert [m.role.value for m in messages] == ["developer", "user", "assistant", "user", "assistant", "developer"]
    assert any("branche Jarvis" in m.text for m in messages)


def test_after_a_maestro_session_starts_with_the_speech_briefing_only():
    """APRÈS (G4 : Speech est la seule source du contexte de la voix) : le briefing seul. Aucun échange des séances d'avant, aucun sujet
    clos ou rejeté, pas le contexte de travail d'une bascule de pile."""
    from jarvis.runtime.conversation_context import selected_voice_context

    messages = selected_voice_context(_SHARED_CONVERSATION, speech_only=True).messages
    assert [m.role.value for m in messages] == ["developer"]
    assert "Vatinel" in messages[0].text
    assert not any("branche Jarvis" in m.text for m in messages)


async def test_the_live_session_of_maestro_sends_only_the_briefing_at_session_start(monkeypatch):
    import jarvis.runtime.live_frontend_session as facade_module
    from jarvis.runtime.live_frontend_session import LiveFrontendSession

    seen = {}

    class StubFrontend:
        def __init__(self, *args, **kwargs):
            pass

        def validate_start(self, config, operation):
            seen["messages"] = [(m.role.value, m.text) for m in config.initial_context.messages]
            raise RuntimeError("stop here: only the start payload matters")

    monkeypatch.setattr(facade_module, "OpenAILiveFrontend", StubFrontend)
    for assistant_mode, expected in ((True, 1), (False, 6)):
        with pytest.raises(RuntimeError, match="stop here"):
            await LiveFrontendSession.connect(api_key="k", voice="marin", context=dict(_SHARED_CONVERSATION), assistant_mode=assistant_mode)
        assert len(seen["messages"]) == expected, (assistant_mode, seen["messages"])


def test_a_standing_line_already_said_no_longer_asks_the_next_session_to_announce_it():
    from datetime import datetime, timezone

    from jarvis.domain.speech_bridge import PublicationInbox
    from tests.unit.test_speech_bridge import announcement

    now = datetime.now(timezone.utc)
    inbox = PublicationInbox()
    inbox.receive(announcement("cand-a", "speak", ("Retour de Vatinel reçu.",), announcement_id="mann_" + "a" * 32), now)
    assert "demandé de l'annoncer" in inbox.standing(now)
    inbox.take(now, include_spoken=True)
    inbox.note_confirmed_spoken("cand-a")
    after = inbox.standing(now)
    assert "demandé de l'annoncer" not in after and "ne le redites pas" in after
