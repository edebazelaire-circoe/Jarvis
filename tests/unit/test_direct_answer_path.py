"""La réponse directe du PA est dite tout de suite par la voix (tâche `maestro-fluid-conversation`, Slice 03, F2).

Ce que ces tests tiennent :

- Speech liée, tour de la voix, réponse non « possédée » par Speech : la réponse part en `SPEECH` avec le `work_id`
  `direct_answer:<corrélation>` (cadre GPT-Live « dis-la maintenant, sans préambule ») ; elle est gardée jusqu'à être dite ;
- Speech non liée, ou tour tapé : le chemin d'avant, inchangé ;
- dite (ou coupée par la personne) = soldée, jamais rejouée ; jamais dite = rejouée une fois à l'ouverture suivante,
  sinon (trop ancienne, ou rejouée sans succès) donnée en contexte au briefing d'ouverture, une seule fois ;
- la séance close : la voix ne perd rien, et un second contexte de séance ne redit pas ce qui a été dit.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from jarvis.adapters.symphonia_brain import DIRECT_ANSWERS_STALE_HEADER
from jarvis.core.v2_app import JarvisCoreApplication
from jarvis.domain.direct_answers import DirectAnswerKeeper
from jarvis.domain.speech_bridge import (
    LIVE_DIRECT_FRAME, direct_answer_work_id, live_commentary, parse_direct_answer_work_id,
)
from jarvis.domain.v2 import BrainTurnSource, SpeechKind
from jarvis.domain.voice_events import VoicePlaybackStatus
from jarvis.domain.voice_state import VoiceSpeechState
from tests.unit.test_speech_bridge import _feed, _snapshot, _speech
from tests.unit.test_speech_owns_voice_bridge import bound_backend
from tests.unit.test_symphonia_brain_backend import ANSWER, STATE, RecordingSink, a_turn, symphonia

__all__ = ["symphonia"]

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)


# ---------------------------------------------------------------------- le cadre et la clé


def test_the_direct_answer_work_id_round_trips_and_gets_its_live_frame() -> None:
    work_id = direct_answer_work_id("live:conv:item_42")
    assert parse_direct_answer_work_id(work_id) == "live:conv:item_42"
    assert parse_direct_answer_work_id("brain-turn:x") is None and parse_direct_answer_work_id(None) is None
    framed = live_commentary(work_id, "Trois cartes.")
    assert framed == LIVE_DIRECT_FRAME + "Trois cartes." and "sans préambule" in LIVE_DIRECT_FRAME
    assert live_commentary("brain-turn:x", "Trois cartes.") == "Trois cartes."  # any other answer: unchanged


# ---------------------------------------------------------------------- le gardien


def test_the_keeper_holds_once_and_a_said_answer_is_never_held_or_replayed_again() -> None:
    keeper = DirectAnswerKeeper()
    assert keeper.hold("c1", "Réponse.", NOW) is True and keeper.hold("c1", "Réponse.", NOW) is False
    assert [item.correlation_id for item in keeper.fresh(NOW)] == ["c1"]
    assert keeper.said("c1") is True
    assert keeper.fresh(NOW) == [] and keeper.stale(NOW) == [] and keeper.hold("c1", "Réponse.", NOW) is False


def test_an_old_answer_becomes_context_once_and_a_replayed_one_stops_after_its_replays() -> None:
    keeper = DirectAnswerKeeper(max_age_s=600, max_replays=2)
    keeper.hold("old", "Ancienne.", NOW)
    keeper.hold("again", "Redite.", NOW + timedelta(minutes=9))
    later = NOW + timedelta(minutes=11)
    assert [item.correlation_id for item in keeper.fresh(later)] == ["again"]
    keeper.count_replay("again")
    keeper.count_replay("again")
    assert keeper.fresh(later) == []
    assert sorted(item.correlation_id for item in keeper.stale(later)) == ["again", "old"]
    assert keeper.stale(later) == [] and keeper.pending == 0, "given as context once, then forgotten"


# ---------------------------------------------------------------------- le tour


async def test_bound_and_not_owned_the_answer_goes_to_the_voice_at_once_and_is_held_until_said(symphonia, tmp_path) -> None:
    backend, journal = await bound_backend(symphonia, tmp_path)  # a server that does not stamp speech_owned (F2)
    try:
        sink = RecordingSink()
        await backend.run_turn(a_turn(), STATE, sink)
    finally:
        await backend.close()

    assert sink.kinds() == ["accepted", "completed", "speech"]
    speech = sink.events[2].speech
    assert speech.text == ANSWER and speech.kind in (SpeechKind.RESULT, SpeechKind.QUESTION)
    assert speech.work_id == direct_answer_work_id("corr-1"), "framed by the voice, keyed for the keeper"
    assert speech.supersedes_key == "brain-turn:corr-1", "the slot of the turn is unchanged"
    assert sink.events[1].speech_pending is False, "the voice says it itself: nothing more to wait for"
    assert [item.text for item in backend.connection.direct_answers.fresh(backend.connection.now())] == [ANSWER]
    assert journal.of("turn.direct_answer")


async def test_speech_not_bound_or_a_typed_turn_keeps_the_path_of_before(symphonia, tmp_path) -> None:
    backend, _ = await bound_backend(symphonia, tmp_path, bound=False)
    try:
        sink = RecordingSink()
        await backend.run_turn(a_turn(), STATE, sink)
        assert sink.events[2].speech.work_id == "brain-turn:corr-1"
        assert backend.connection.direct_answers.pending == 0
    finally:
        await backend.close()

    backend, _ = await bound_backend(symphonia, tmp_path)
    try:
        sink = RecordingSink()
        await backend.run_turn(a_turn(source=BrainTurnSource.TEXT), STATE, sink)
        assert sink.kinds() == ["accepted", "completed", "speech"]
        assert sink.events[2].speech.work_id == "brain-turn:corr-1" and backend.connection.direct_answers.pending == 0
    finally:
        await backend.close()


# ---------------------------------------------------------------------- dite, coupée, jamais dite


def test_what_the_voice_said_or_the_person_cut_is_settled_what_never_started_is_kept() -> None:
    said: list[str] = []
    feed, _ = _feed()
    feed._on_direct_said = said.append
    work = direct_answer_work_id("c-done")
    done = _speech("s1", confirmed="Trois cartes.", work_id=work)
    live = _speech("s2", state=VoiceSpeechState.UNKNOWN, generated="Une carte.", work_id=direct_answer_work_id("c-live"))
    never = _speech("s3", state=VoiceSpeechState.UNSPOKEN, playback=VoicePlaybackStatus.UNPLAYED, played=0, received=0,
                    intended="Jamais.",
                    work_id=direct_answer_work_id("c-never"))
    other = _speech("s4", confirmed="Autre.", work_id="brain-turn:x")
    feed.observe("conv", _snapshot(speeches=(done, live, never, other)))
    assert sorted(said) == ["c-done", "c-live"], "an unspoken answer stays held for the next opening"


# ---------------------------------------------------------------------- séance close : redite une fois


async def test_an_answer_that_arrived_while_the_voice_was_closed_is_replayed_once_at_the_next_opening(symphonia, tmp_path) -> None:
    backend, _ = await bound_backend(symphonia, tmp_path)
    try:
        await backend.run_turn(a_turn(), STATE, RecordingSink())  # nobody listens: the voice session is closed
        said: list[tuple[str, dict]] = []
        subscribers = [0]

        async def announce(text, **kwargs):
            said.append((text, kwargs))
            return True

        core = SimpleNamespace(
            events=SimpleNamespace(subscriber_count=0), DIRECT_REPLAY_SUBSCRIBE_TIMEOUT_S=3.0, DIRECT_REPLAY_GRACE_S=0.01,
            _diagnostics=SimpleNamespace(emit=lambda *a, **k: None), brain=SimpleNamespace(announce_notice=announce),
            _direct_answers_pending=backend.direct_answers_pending,
            _count_direct_answer_replay=backend.count_direct_answer_replay)
        core.events.subscriber_count = subscribers[0]
        task = asyncio.create_task(JarvisCoreApplication._replay_direct_answers(core, 0))
        await asyncio.sleep(0.3)
        assert said == [], "nothing is published before a voice session subscribes (Core replays nothing)"
        core.events.subscriber_count = 1  # the new session's scheduler subscribed
        await asyncio.wait_for(task, 3)
        assert [(text, kw["work_id"]) for text, kw in said] == [(ANSWER, direct_answer_work_id("corr-1"))]

        # the voice said it: the feed settles it; a later opening replays nothing
        feed = backend.connection.speech_feed
        feed.observe("conv", _snapshot(speeches=(_speech("s9", confirmed=ANSWER, work_id=direct_answer_work_id("corr-1")),)))
        assert backend.direct_answers_pending() == []
    finally:
        await backend.close()


async def test_a_replayed_answer_never_said_twice_over_becomes_context_in_the_opening_briefing(symphonia, tmp_path) -> None:
    backend, journal = await bound_backend(symphonia, tmp_path)
    try:
        await backend.run_turn(a_turn(), STATE, RecordingSink())
        for _ in range(2):
            backend.count_direct_answer_replay("corr-1")
        assert backend.direct_answers_pending() == []
        briefing = backend.speech_briefing()
        assert briefing is not None and DIRECT_ANSWERS_STALE_HEADER in briefing and ANSWER in briefing
        assert journal.of("direct_answer.stale_as_context")
        again = backend.speech_briefing()
        assert again is None or ANSWER not in again, "given as context once"
    finally:
        await backend.close()
