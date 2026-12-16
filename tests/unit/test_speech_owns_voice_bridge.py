"""Speech pour tout, côté Voice / Core (tâche `maestro-speech-owns-voice`, Slice 05).

Ce que ces tests tiennent :

- Speech liée ET drapeau `speech_owned` : le tour rend `COMPLETED` (écran, historique) et AUCUN `SPEECH` ; l'échec d'un tour
  de même ; hors de ces deux conditions le chemin d'aujourd'hui est inchangé octet pour octet (L7) ; une panne qui
  empêche tout compte rendu (Symphonia injoignable) garde la phrase d'erreur de Core ;
- l'attente de Voice : acquittement NEUTRE (aucun mot de Task) puis, si le tour dure, de VRAIS points d'étape (Slice 06,
  F5 : jamais un accusé sans contenu), rythmés, jamais après la réponse ; jamais pour un tour tapé ni Speech non liée ;
- la séance Live : le point d'étape est un commentary encadré, sans délégation, qui ne compte pas comme résultat ;
- aucun autre chemin ne porte du texte de Task à Voice (preuve par le code).
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
import re

import pytest

from jarvis.adapters.symphonia_brain import FEATURES, SymphoniaTimings
from jarvis.domain.speech_bridge import (
    LIVE_PROGRESS_FRAME, NEUTRAL_ACK_TEXT, NOTICE_CHANNEL_KEY, NOTICE_CHANNEL_QUIET, is_progress_work_id,
    live_commentary, progress_slot, progress_work_id,
)
from jarvis.domain.symphonia_assistant import TurnOutcome, TurnStatus, WireError
from jarvis.domain.v2 import BrainRunStatus, BrainTurnSource, SpeechKind, SpeechRequest
from jarvis.domain.voice_frontend import VoiceOperationKind
from tests.fakes.voice_frontend import FakeVoiceFrontend
from tests.unit.test_speech_bridge import (
    _brains_with_speech_bound, _feed, _snapshot, _speech, _split, announcement, wire, _ready, _appends,
)
from tests.unit.test_symphonia_brain_backend import (
    ANSWER, STATE, TIMINGS, RecordingSink, TurnScript, a_turn, backend_for, connected, dispatches, symphonia, until,
)

__all__ = ["symphonia"]  # the fixture, re-exported for pytest

#: Points d'étape resserrés (mêmes règles, délais divisés) : le premier après 150 ms de tour, puis au plus un par 250 ms.
FAST = replace(TIMINGS, progress_first_after_s=0.15, progress_every_s=0.25, briefing_deadline_s=1.0)
STEPS = ((0.05, 3, "Je lis votre agenda."), (0.2, 7, "J'ai trouvé trois cartes, je regarde la deuxième."),
         (0.3, 9, "Je prépare la réponse."))


async def bound_backend(symphonia, tmp_path, *, timings: SymphoniaTimings = FAST, bound: bool = True):
    if bound:
        symphonia.brains_payload = _brains_with_speech_bound()
    backend, journal = backend_for(symphonia, tmp_path, timings=timings)
    await connected(backend)
    if bound:
        await until(lambda: backend.connection.speech_brain_bound is True)
    return backend, journal


async def drain(backend, *, seconds: float) -> list[dict]:
    """Tout ce que `next_notices` rend pendant `seconds`."""

    notices: list[dict] = []
    loop = asyncio.get_running_loop()
    end = loop.time() + seconds
    while (left := end - loop.time()) > 0:
        try:
            notices.extend(await asyncio.wait_for(backend.next_notices(), left))
        except asyncio.TimeoutError:
            break
    return notices


# ---------------------------------------------------------------------- le fil


def test_the_turn_outcome_carries_speech_owned_and_refuses_a_non_boolean() -> None:
    owned = TurnOutcome("t-1", TurnStatus.DONE, answer="Texte.", speech_owned=True)
    assert owned.to_payload()["speech_owned"] is True
    assert TurnOutcome.from_payload(owned.to_payload()) == owned
    plain = TurnOutcome("t-1", TurnStatus.DONE, answer="Texte.")
    assert "speech_owned" not in plain.to_payload() and TurnOutcome.from_payload(plain.to_payload()).speech_owned is False
    failed = TurnOutcome("t-2", TurnStatus.FAILED, error_code="turn_failed", speech_owned=True)
    assert TurnOutcome.from_payload(failed.to_payload()).speech_owned is True
    with pytest.raises(WireError):
        TurnOutcome.from_payload({**owned.to_payload(), "speech_owned": "yes"})


async def test_every_call_announces_that_this_maestro_honours_speech_owned(symphonia, tmp_path) -> None:
    backend, _ = await bound_backend(symphonia, tmp_path, bound=False)
    try:
        await backend.run_turn(a_turn(), STATE, RecordingSink())
    finally:
        await backend.close()
    sent = [item for item in symphonia.requests if item["path"] in ("/api/maestro/sessions",
                                                                     "/api/assistant/threads/main/messages")]
    assert sent and all(item["features"] == FEATURES == "speech_owned" for item in sent)
    assert symphonia.registrations[0]["client"]["name"] == "jarvis"  # protocol 1, no new wire version


# ---------------------------------------------------------------------- le tour : aucune parole de Task


async def test_bound_and_owned_the_turn_has_no_speech_event_and_no_task_text_reaches_voice(symphonia, tmp_path) -> None:
    symphonia.default_script = TurnScript(speech_owned=True)
    backend, journal = await bound_backend(symphonia, tmp_path)
    try:
        sink = RecordingSink()
        result = await backend.run_turn(a_turn(), STATE, sink)
        notices = await drain(backend, seconds=0.2)
    finally:
        await backend.close()

    assert sink.kinds() == ["accepted", "completed"], "no SPEECH event: the briefing of Speech is the only voice"
    assert result.status is BrainRunStatus.COMPLETED and result.public_summary == ANSWER, "the screen keeps the text"
    assert sink.events[1].public_summary == ANSWER
    assert sink.events[1].speech_pending is True, "the orb waits for the Speech briefing, not the end of the PA turn"
    (owned,) = journal.of("turn.speech_owned")
    assert owned["outcome"] == "done" and ANSWER not in repr(journal.rows)
    # What Voice receives while it waits carries nothing of Task: the fixed neutral acknowledgement, then real progress.
    assert all(ANSWER not in str(notice) for notice in notices)
    assert notices[0] == {NOTICE_CHANNEL_KEY: NOTICE_CHANNEL_QUIET, "text": NEUTRAL_ACK_TEXT}
    assert "Task" not in NEUTRAL_ACK_TEXT and journal.of("ack.neutral")


async def test_owned_but_speech_not_bound_the_core_says_the_answer_as_before(symphonia, tmp_path) -> None:
    symphonia.default_script = TurnScript(speech_owned=True)
    backend, journal = await bound_backend(symphonia, tmp_path, bound=False)
    try:
        sink = RecordingSink()
        await backend.run_turn(a_turn(), STATE, sink)
        notices = await drain(backend, seconds=0.15)
    finally:
        await backend.close()

    assert sink.kinds() == ["accepted", "completed", "speech"] and sink.events[2].speech.text == ANSWER
    assert sink.events[1].speech_pending is False, "Core says it itself: nothing more to wait for"
    assert not journal.of("turn.speech_owned")
    assert journal.of("turn.speech_owned_unbound") == [] or journal.of("turn.speech_owned_unbound")[0]["outcome"] == "done"
    assert notices == [], "Speech not bound: no neutral acknowledgement, no progress (L7: today's path)"


async def test_bound_without_the_flag_keeps_todays_path_and_stops_waiting(symphonia, tmp_path) -> None:
    backend, journal = await bound_backend(symphonia, tmp_path)  # an older Symphonia: no `speech_owned`
    try:
        sink = RecordingSink()
        await backend.run_turn(a_turn(), STATE, sink)
        notices = await drain(backend, seconds=0.3)
    finally:
        await backend.close()

    assert sink.kinds() == ["accepted", "completed", "speech"] and sink.events[2].speech.text == ANSWER
    assert not journal.of("progress.said"), "the answer is spoken by Core at once: no progress over it"
    assert all(notice.get("kind") != SpeechKind.PROGRESS.value for notice in notices)


async def test_a_failed_turn_with_a_report_is_told_by_speech_but_an_unreachable_symphonia_is_told_by_core(
        symphonia, tmp_path) -> None:
    symphonia.default_script = TurnScript(fail_code="turn_failed", speech_owned=True)
    backend, journal = await bound_backend(symphonia, tmp_path)
    try:
        sink = RecordingSink()
        result = await backend.run_turn(a_turn(), STATE, sink)
        assert sink.kinds() == ["accepted", "failed"] and result.status is BrainRunStatus.FAILED
        assert journal.of("turn.speech_owned")[0]["outcome"] == "failed"

        # The same failure without the flag: no report can exist, Core's own sentence stays (the person must hear it).
        symphonia.default_script = TurnScript(fail_code="turn_failed")
        sink = RecordingSink()
        await backend.run_turn(a_turn(correlation_id="corr-2"), STATE, sink)
        assert sink.kinds() == ["accepted", "speech", "failed"] and sink.events[1].speech.kind is SpeechKind.ERROR

        # Symphonia gone: Core cannot reach it at all, whatever it would have said.
        await symphonia.stop()
        sink = RecordingSink()
        await backend.run_turn(a_turn(correlation_id="corr-3"), STATE, sink)
        assert "speech" in sink.kinds() and sink.events[-1].error
    finally:
        await backend.close()


# ---------------------------------------------------------------------- l'attente de Voice


async def test_a_slow_turn_gives_real_progress_with_content_and_no_empty_ack(symphonia, tmp_path) -> None:
    """Un tour de 3 outils : au plus 2 points d'étape dits, chacun avec le contenu de Symphonia, jamais un accusé vide,
    et rien après la réponse."""

    symphonia.default_script = TurnScript(speech_owned=True, delay_s=0.6, progress=STEPS)
    backend, journal = await bound_backend(symphonia, tmp_path)
    try:
        turn = asyncio.ensure_future(backend.run_turn(a_turn(), STATE, RecordingSink()))
        notices = await drain(backend, seconds=0.5)
        await asyncio.wait_for(turn, 5)
        after_answer = await drain(backend, seconds=0.4)
    finally:
        await backend.close()

    neutral, *said = notices
    assert neutral["text"] == NEUTRAL_ACK_TEXT
    assert 1 <= len(said) <= 2, "at most two spoken updates for a three-tool turn"
    corr = "corr-1"
    for notice in said:
        assert notice["kind"] == "progress" and notice["supersedes_key"] == progress_slot(corr)
        assert is_progress_work_id(notice["work_id"]) and 1 <= notice["ttl_s"] <= 10
        assert notice["text"] in {label for _, _, label in STEPS}, "the words are Symphonia's real step, nothing invented"
    assert [row["seq"] for row in journal.of("progress.said")] == [int(n["work_id"].split(":")[1]) for n in said]
    assert not [n for n in [*notices, *after_answer] if n.get("kind") == "ack"], "no contentless acknowledgement any more"
    assert not [n for n in after_answer if n.get("kind") == "progress"], "nothing after the answer"
    assert not journal.of("ack.reflex_said") and ANSWER not in repr(notices) and ANSWER not in repr(journal.rows)


async def test_a_short_turn_or_a_turn_without_content_says_nothing_on_top(symphonia, tmp_path) -> None:
    symphonia.default_script = TurnScript(speech_owned=True, delay_s=0.1, progress=((0.02, 2, "Je lis votre agenda."),))
    backend, journal = await bound_backend(symphonia, tmp_path, timings=replace(FAST, progress_first_after_s=5.0))
    try:
        await backend.run_turn(a_turn(), STATE, RecordingSink())
        symphonia.default_script = TurnScript(speech_owned=True, delay_s=0.5)  # no step to say: silence, not « je m'en occupe »
        await backend.run_turn(a_turn(correlation_id="corr-2"), STATE, RecordingSink())
        notices = await drain(backend, seconds=0.2)
    finally:
        await backend.close()
    assert [n for n in notices if n.get("kind") in {"ack", "progress"}] == [] and not journal.of("progress.said")


async def test_the_same_step_is_never_said_twice_and_a_stopped_turn_says_nothing_more(symphonia, tmp_path) -> None:
    symphonia.default_script = TurnScript(speech_owned=True, delay_s=0.8, progress=((0.02, 4, "Je lis votre agenda."),))
    backend, journal = await bound_backend(symphonia, tmp_path)
    try:
        turn = asyncio.ensure_future(backend.run_turn(a_turn(), STATE, RecordingSink()))
        notices = await drain(backend, seconds=0.6)
        turn.cancel()
        await asyncio.gather(turn, return_exceptions=True)
        later = await drain(backend, seconds=0.3)
    finally:
        await backend.close()
    assert [n["text"] for n in notices if n.get("kind") == "progress"] == ["Je lis votre agenda."]
    assert not [n for n in later if n.get("kind") == "progress"]


async def test_a_typed_turn_and_an_unbound_speech_get_no_acknowledgement(symphonia, tmp_path) -> None:
    symphonia.default_script = TurnScript(speech_owned=True)
    backend, journal = await bound_backend(symphonia, tmp_path)
    try:
        await backend.run_turn(a_turn(source=BrainTurnSource.TEXT), STATE, RecordingSink())
        notices = await drain(backend, seconds=0.2)
    finally:
        await backend.close()
    assert notices == [] and not journal.of("ack.neutral")


async def test_the_deadline_comes_from_the_speech_settings_and_bounds_the_window(symphonia, tmp_path) -> None:
    payload = _brains_with_speech_bound()
    speech = next(item for item in payload["brains"] if item["role"] == "speech")
    speech["settings"] = {**speech["settings"], "briefing_deadline_ms": 2_500}
    symphonia.brains_payload = payload
    backend, _ = await bound_backend(symphonia, tmp_path, bound=False)
    try:
        await until(lambda: backend.connection.briefing_deadline_s == 2.5)
    finally:
        await backend.close()


# ---------------------------------------------------------------------- la séance Live


async def test_live_says_a_progress_framed_and_never_as_a_delegation_result() -> None:
    frontend = FakeVoiceFrontend()
    await _ready(frontend)
    from jarvis.runtime.live_frontend_session import LiveFrontendSession

    session = LiveFrontendSession(frontend, "live-session")
    corr = "live:conv:deleg-1"
    session.note_delegation("deleg-1")
    text = "J'ai trouvé trois cartes, je regarde la deuxième."
    await session.speak(SpeechRequest(conversation_id="conv", text=text, kind=SpeechKind.PROGRESS,
                                      correlation_id=corr, work_id=progress_work_id(corr, 7)))

    assert _appends(frontend) == [(VoiceOperationKind.SPOKEN_RESULT, LIVE_PROGRESS_FRAME + text)]
    (call,) = [item for item in frontend.calls if item[0] is VoiceOperationKind.SPOKEN_RESULT]
    assert call[1].correlation.provider_delegation_id is None, "session context, not the answer of the delegation"
    assert live_commentary("brain-turn:corr-1", "Réponse du PA.") == "Réponse du PA."
    assert "rien d'autre" in LIVE_PROGRESS_FRAME and "deviner aucun résultat" in LIVE_PROGRESS_FRAME


def test_what_voice_said_as_a_progress_goes_back_to_speech_like_any_output() -> None:
    feed, _ = _feed()
    feed.observe("conv", _snapshot(speeches=(_speech("s-progress", confirmed="Je lis votre agenda.",
                                                      work_id=progress_work_id("live:conv:d", 3)),)))
    (item,) = feed.take_batch()
    assert (item.kind, item.text, item.text_basis) == ("voice_output", "Je lis votre agenda.", "confirmed")
    assert item.announcement_id is None, "a progress belongs to no publication"


def test_the_live_rules_state_the_briefing_rule_and_the_prompt_id_moved() -> None:
    from jarvis.domain.live_prompt import MAESTRO_LIVE_OPERATING_RULES, MAESTRO_LIVE_PROMPT_ID

    assert MAESTRO_LIVE_PROMPT_ID == "maestro.live.assistant.v3.1"
    for phrase in ("Speech keeps your context", "NO result", "Point d'étape", "pre-announce"):
        assert phrase in MAESTRO_LIVE_OPERATING_RULES
    assert MAESTRO_LIVE_OPERATING_RULES.count("ONE very short phrase") == 1  # one place, said once


# ---------------------------------------------------------------------- aucun autre chemin


def test_no_second_path_carries_task_text_to_voice() -> None:
    """Preuve par le code : dans l'adaptateur, une parole `SPEECH` ne naît qu'en deux endroits (le règlement d'un tour,
    réponse et échec), tous deux gardés par `_speech_owns` ; les notices dites sont celles de Speech, l'historique
    déclaré (Speech non liée) et l'attente sans contenu."""

    source = (Path(__file__).resolve().parents[2] / "jarvis" / "adapters" / "symphonia_brain.py").read_text("utf-8")
    # Deux règlements de tour (réponse, échec), gardés par `_speech_owns`, et la parole d'ouverture d'un lancement
    # (`_open_by_voice`, Slice 11) : une phrase fixe de Core, jamais un mot de Task (`OPENING_TEXT`).
    assert len(re.findall(r"kind=BrainEventKind\.SPEECH", source)) == 3
    opening = source[source.index("async def _open_by_voice"):source.index("async def _greeting_unsent")]
    assert "text=OPENING_TEXT" in opening and "answer" not in opening
    settle_success = source[source.index("async def _settle_success"):source.index("async def _settle_failure")]
    settle_failure = source[source.index("async def _settle_failure"):source.index("# -- l'attente de Voice")]
    assert "_speech_owns(" in settle_success and "_speech_owns(" in settle_failure
    assert settle_success.index("_speech_owns(") < settle_success.index("BrainEventKind.SPEECH")
    assert settle_failure.index("_speech_owns(") < settle_failure.index("BrainEventKind.SPEECH")
    # The notices handed to Core's speech: Speech's publications, the declared legacy prose, the content-free wait.
    # Plus the two Symphonia on-screen notices (Slices 13/15): an event settled on screen and a Board grill question,
    # both Symphonia's own text, never a word of Task.
    assert source.count('"kind": SpeechKind.RESULT.value') == 4  # + `_event_interrupt_notice`, `_question_notice`
    assert source.count("push_voice_wait(") == 3  # definition, neutral acknowledgement, progress


async def test_a_legacy_prose_announcement_while_speech_is_bound_is_traced(symphonia, tmp_path) -> None:
    backend, journal = await bound_backend(symphonia, tmp_path)
    try:
        symphonia.queue_announcement("Le Chief a fini.")
        await until(lambda: journal.of("announcement.received"))
        notices = await asyncio.wait_for(backend.next_notices(), 5)
    finally:
        await backend.close()
    assert notices[0]["text"] == "Le Chief a fini." and journal.of("announcement.legacy_while_bound")


async def test_a_real_core_publishes_the_neutral_context_and_the_progress_and_never_the_answer(symphonia, tmp_path) -> None:
    """Bout à bout sur un vrai Core : un tour de la voix dont Speech possède la parole donne `brain.context.requested`
    (acquittement neutre), `brain.speech.requested` `progress` (point d'étape typé) et AUCUN `brain.speech.requested` qui
    porte la réponse du PA."""

    import aiohttp
    from aiohttp.test_utils import TestServer

    from jarvis.core.v2_app import JarvisCoreApplication
    from jarvis.domain.speech_bridge import BRAIN_CONTEXT_REQUESTED
    from jarvis.protocol.server import LocalProtocolServer
    from tests.unit.test_symphonia_brain_backend import QUESTION

    token = "t" * 48
    symphonia.default_script = TurnScript(speech_owned=True, delay_s=0.5, progress=STEPS)
    symphonia.brains_payload = _brains_with_speech_bound()
    backend, journal = backend_for(symphonia, tmp_path, timings=FAST)
    core = JarvisCoreApplication(data_root=tmp_path / "data", brain_backend=backend, diagnostics=journal)
    await core.start()
    server = TestServer(LocalProtocolServer(core, host="127.0.0.1", port=0, token=token,
                                            assistant_status=backend.assistant_status)._app())
    await server.start_server()
    queue = core.events.subscribe(max_queue=512)
    seen: list = []
    try:
        await backend.start_connection()
        await until(lambda: backend.connection.speech_brain_bound is True)
        conversation_id = (await core.sessions.current()).binding.conversation_id
        async with aiohttp.ClientSession(headers={"Authorization": f"Bearer {token}"}) as http:
            body = {"content": QUESTION, "correlation_id": "voice:1", "source": "realtime", "addressing": "addressed"}
            async with http.post(f"http://127.0.0.1:{server.port}/v1/conversations/{conversation_id}/brain-turns",
                                 json=body) as response:
                assert response.status == 202

            async def collect() -> None:
                while True:
                    seen.append(await queue.get())

            collector = asyncio.ensure_future(collect())
            await until(lambda: not core.brain.active_turn_count)
            await until(lambda: journal.of("progress.said") and journal.of("turn.speech_owned"), timeout=5)
            await asyncio.sleep(0.2)
            collector.cancel()
    finally:
        core.events.unsubscribe(queue)
        await server.close()
        await core.stop()
        await backend.close()

    context = [item for item in seen if item.message_type == BRAIN_CONTEXT_REQUESTED]
    spoken = [item.payload for item in seen if item.message_type == "brain.speech.requested"]
    assert [item.payload["text"] for item in context] == [NEUTRAL_ACK_TEXT]
    assert spoken, "the progress is a typed notice Core accepted"
    assert all(payload["kind"] == "progress" and is_progress_work_id(payload["work_id"]) for payload in spoken)
    assert not [payload for payload in spoken if ANSWER in str(payload.get("text"))]
    assert not [item for item in seen if ANSWER in str(item.payload) and item.message_type == "brain.speech.requested"]


# ---------------------------------------------------------------------- l'ordonnanceur : pas de chevauchement


@pytest.fixture
def scheduler_origin():
    """Réancrer l'origine des horodatages du banc de l'ordonnanceur (il vieillit sinon avec la suite : TTL d'un accusé)."""

    import tests.unit.test_v2_speech_scheduler as bench

    bench.ORIGIN = bench.utc_now()


async def test_a_briefing_waits_for_the_progress_in_flight_and_a_newer_progress_replaces_an_unstarted_one(
        scheduler_origin) -> None:
    from jarvis.domain.speech_bridge import Delivery, publication_work_id
    from tests.unit.test_v2_speech_scheduler import (
        FakeCore, FakeVoiceSession, build_scheduler, busy_surface, finish_speech, release_surface, speech_envelope,
        wait_for,
    )

    core, session = FakeCore(), FakeVoiceSession()
    scheduler = build_scheduler(core, session)
    await scheduler.start()
    try:
        # A progress starts; the briefing (`speak` publication) arrives while it is being said: it waits, no overlap.
        await core.publish(speech_envelope("Je lis votre agenda.", kind=SpeechKind.PROGRESS, ttl_s=8,
                                           work_id=progress_work_id("corr-1", 3), supersedes_key=progress_slot("corr-1"),
                                           created_offset_s=1))
        await wait_for(lambda: len(session.spoken) == 1)
        briefing = publication_work_id(Delivery.SPEAK, "mann_" + "5" * 32)
        await core.publish(speech_envelope("Le point équipe est demain.", kind=SpeechKind.RESULT, work_id=briefing,
                                           supersedes_key="speech:cand-r", created_offset_s=2))
        await asyncio.sleep(0.05)
        assert session.texts() == ["Je lis votre agenda."], "the briefing does not start over the progress"
        await finish_speech(scheduler, session)
        await wait_for(lambda: len(session.spoken) == 2)
        assert session.texts()[1] == "Le point équipe est demain." and session.max_live_speaks == 1
        await finish_speech(scheduler, session)

        # Two progress points of one slot while the surface is busy: only the newest is ever said, never stacked.
        held = await busy_surface(scheduler)
        slot = progress_slot("corr-2")
        await core.publish(speech_envelope("Je lis votre agenda.", kind=SpeechKind.PROGRESS, ttl_s=8, supersedes_key=slot,
                                           created_offset_s=3))
        await wait_for(lambda: scheduler.pending_count == 1)
        await core.publish(speech_envelope("J'ai trouvé trois cartes.", kind=SpeechKind.PROGRESS, ttl_s=8,
                                           supersedes_key=slot, created_offset_s=4))
        await wait_for(lambda: scheduler.pending_count == 1)
        await release_surface(scheduler, held)
        await wait_for(lambda: len(session.spoken) == 3)
        await finish_speech(scheduler, session)
        assert session.texts()[2] == "J'ai trouvé trois cartes.", "only the newest of the slot is said"
    finally:
        await scheduler.stop()


async def test_a_progress_never_starts_after_the_answer_was_asked_for(scheduler_origin) -> None:
    from tests.unit.test_v2_speech_scheduler import (
        FakeCore, FakeVoiceSession, build_scheduler, busy_surface, finish_speech, release_surface, speech_envelope,
        wait_for,
    )

    core, session = FakeCore(), FakeVoiceSession()
    scheduler = build_scheduler(core, session)
    await scheduler.start()
    try:
        held = await busy_surface(scheduler)  # nothing can start: the progress waits behind the busy voice
        await core.publish(speech_envelope("Je lis votre agenda.", kind=SpeechKind.PROGRESS, ttl_s=8,
                                           work_id=progress_work_id("corr-1", 3), supersedes_key=progress_slot("corr-1"),
                                           created_offset_s=1))
        await wait_for(lambda: scheduler.pending_count == 1)
        await core.publish(speech_envelope("Votre prochain rendez-vous est demain.", kind=SpeechKind.RESULT,
                                           work_id="direct_answer:corr-1", supersedes_key="brain-turn:corr-1",
                                           created_offset_s=2))
        await release_surface(scheduler, held)
        await wait_for(lambda: len(session.spoken) == 1)
        await finish_speech(scheduler, session)
        await asyncio.sleep(0.1)
        assert session.texts() == ["Votre prochain rendez-vous est demain."], "the answer supersedes the progress"
    finally:
        await scheduler.stop()
