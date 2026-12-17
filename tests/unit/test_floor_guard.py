"""Slice 13 (maestro-fluid-conversation) : la voix ne coupe jamais la personne.

Session du 17/12/2026 09:18-09:25 UTC : GPT-Live répondait à chaque pause de 0,3 à 0,4 s de la personne (`end_reason=voice_answered`,
`quiet_ms` 360-399), la voix finissait ses phrases en « Vatin | el », et un verrou de barge-in posé avant un append coupait sa
fin (`speech_truncated 1/2 segments`). Ces tests gardent : la garde de parole (pause en pleine phrase = aucun son, vraie fin = du
son), la retenue des annonces, le « vas-y », et l'append qui n'est plus coupé par un verrou d'avant lui.
"""

from __future__ import annotations

import asyncio

import pytest

from jarvis.domain.v2 import SpeechRequest
from jarvis.domain.voice_events import AssistantAudioChunk, UserTranscriptDelta
from jarvis.domain.voice_frontend import VoiceAudioChunk, VoiceCorrelation, VoiceOperationKind
from jarvis.runtime.floor_guard import MAX_HOLD_BYTES
from jarvis.runtime.floor_guard import (
    DEFER, FLOOR_HOLD_S, HOLD, HOLD_AFTER_PERSON_S, PLAY, AnnouncementHold, FloorGuard, is_go_ahead, subject_of,
)
from jarvis.runtime.live_frontend_session import LiveFrontendSession
from tests.fakes.voice_frontend import FakeVoiceFrontend
from tests.unit.test_speech_bridge import _ready


class Clock:
    def __init__(self) -> None:
        self.ns = 1_000_000_000

    def __call__(self) -> int:
        return self.ns

    def advance(self, seconds: float) -> None:
        self.ns += int(seconds * 1e9)


PCM = (4000).to_bytes(2, "little") * 2400  # 100 ms audibles


def test_a_reply_at_a_real_end_of_turn_is_held_then_played_from_its_start_within_the_hold():
    """Le fournisseur répond ~0,1 s après le dernier mot transcrit : la réponse est retardée (au plus FLOOR_HOLD_S), jamais perdue."""
    clock, events = Clock(), []
    guard = FloorGuard(clock_ns=clock, on_event=lambda phase, data: events.append((phase, data)))
    guard.note_words()
    clock.advance(0.1)
    assert guard.admit("out-1", len(PCM)) == HOLD and guard.admit("out-1", len(PCM)) == HOLD
    assert guard.poll() == []
    clock.advance(0.85)
    assert guard.poll() == [("out-1", "release")]
    assert guard.admit("out-1", len(PCM)) == PLAY
    release = [data for phase, data in events if phase == "release"][0]
    assert release["delay_ms"] == 850 <= FLOOR_HOLD_S * 1000


def test_a_mid_sentence_pause_followed_by_more_words_plays_nothing():
    clock, events = Clock(), []
    guard = FloorGuard(clock_ns=clock, on_event=lambda phase, data: events.append((phase, data)))
    guard.note_words()
    clock.advance(0.35)
    assert guard.admit("out-1", len(PCM)) == HOLD
    clock.advance(0.3)
    guard.note_words()  # la personne reprend pendant la retenue
    assert guard.poll() == [("out-1", "defer")]
    assert guard.admit("out-1", len(PCM)) == DEFER and guard.is_muted("out-1")
    clock.advance(5.0)
    assert guard.poll() == [] and guard.admit("out-1", len(PCM)) == DEFER
    assert guard.admit("out-2", len(PCM)) == PLAY
    assert guard.suppressed_ms("out-1") == pytest.approx(300.0)
    assert [phase for phase, _ in events] == ["hold", "defer"]


def test_a_full_hold_buffer_drops_the_output():
    guard = FloorGuard(clock_ns=Clock())
    guard.note_words()
    assert guard.admit("out-1", 10) == HOLD
    assert guard.admit("out-1", MAX_HOLD_BYTES) == DEFER


def test_the_voice_that_speaks_is_cut_when_the_person_resumes():
    clock = Clock()
    guard = FloorGuard(clock_ns=clock)
    assert guard.admit("out-1", len(PCM)) == PLAY
    clock.advance(1.0)
    guard.note_words()
    assert guard.admit("out-1", len(PCM)) == DEFER and guard.is_muted("out-1")


def test_giving_the_floor_lets_the_voice_speak_even_with_fresh_words_until_the_person_speaks_again():
    clock = Clock()
    guard = FloorGuard(clock_ns=clock)
    guard.note_words()
    guard.give_floor()  # « vas-y »
    assert not guard.held() and guard.person_age_s() is None
    assert guard.admit("announcement", len(PCM)) == PLAY
    clock.advance(1.5)
    guard.note_words()  # la personne reprend
    assert guard.held()


def test_constants_are_the_brief_starting_points():
    assert FLOOR_HOLD_S == 0.9 and HOLD_AFTER_PERSON_S == 6.0


@pytest.mark.parametrize("text", ["vas-y", "Vas-y !", "oui ?", "dis-moi", "Oui, je t'écoute", "je t'écoute", "Ouais vas-y dis-moi",
                                  "c'est quoi ?", "allez"])
def test_go_ahead_utterances(text):
    assert is_go_ahead(text)


@pytest.mark.parametrize("text", ["", "note dans le board que les notifications sont cassées", "oui mais attends je n'ai pas fini",
                                  "je t'écoute pas du tout quand tu me coupes la parole"])
def test_other_utterances_are_not_go_aheads(text):
    assert not is_go_ahead(text)


def test_subject_prefers_the_publication_field_then_the_first_words_and_is_bounded():
    assert subject_of("Le texte.", "Retour de Vatinel") == "Retour de Vatinel"
    assert subject_of("Retour de Vatinel : la vérification est finie. Le reste suit.") == "Retour de Vatinel :"
    long = subject_of("x " * 100)
    assert len(long) <= 60 and long.endswith("…")


def test_hold_counts_subjects_and_says_one_notification_for_several():
    hold = AnnouncementHold()
    assert hold.view() is None
    assert hold.add("a", "Retour de Vatinel") and not hold.add("a", "Retour de Vatinel")
    assert hold.view()["text"] == "Maestro aimerait vous dire quelque chose : Retour de Vatinel"
    hold.add("b", "Rendez-vous demain")
    view = hold.view()
    assert view["count"] == 2 and view["subject"] is None and view["text"] == "Maestro a 2 choses à vous dire"
    assert hold.release() and hold.released
    hold.retain_only(set())
    assert hold.view() is None and not hold.released


# ---------------------------------------------------------------------- la séance Live


def _audio(frontend, output_id):
    return frontend.event(AssistantAudioChunk(VoiceAudioChunk(PCM)), correlation=VoiceCorrelation("live-session", output_id=output_id))


def _words(frontend, text):
    return frontend.event(UserTranscriptDelta("input", text, 1), correlation=VoiceCorrelation("live-session"))


async def test_session_holds_a_reply_and_plays_it_after_the_hold_or_drops_it_if_the_person_resumes():
    frontend = FakeVoiceFrontend()
    await _ready(frontend)
    session = LiveFrontendSession(frontend, "live-session", converse_only=True)
    clock = Clock()
    session._monotonic_ns = clock
    try:
        session._observe(_words(frontend, " merci"))
        clock.advance(0.1)  # le fournisseur répond 0,1 s après le dernier mot
        first = _audio(frontend, "reply")
        session._observe(first)
        assert list(session._legacy_events(first)) == [] and list(session._floor_flush()) == []
        clock.advance(0.9)
        flushed = [item.message_type for item in session._floor_flush()]
        assert flushed == ["realtime.output_started", "realtime.audio"]
        # la personne reprend pendant une autre retenue : rien n'est joué
        session._observe(_words(frontend, " et"))
        clock.advance(0.3)
        early = _audio(frontend, "early")
        session._observe(early)
        assert list(session._legacy_events(early)) == []
        clock.advance(0.2)
        session._observe(_words(frontend, " aussi"))
        assert list(session._floor_flush()) == []
        clock.advance(3.0)
        assert list(session._floor_flush()) == [] and session._floor.is_muted("early")
    finally:
        await session.close()


async def test_local_modes_keep_their_behaviour():
    frontend = FakeVoiceFrontend()
    await _ready(frontend)
    session = LiveFrontendSession(frontend, "live-session")  # pas converse_only
    clock = Clock()
    session._monotonic_ns = clock
    try:
        session._observe(_words(frontend, " une"))
        clock.advance(0.35)
        event = _audio(frontend, "reply")
        session._observe(event)
        assert [item.message_type for item in session._legacy_events(event)] == ["realtime.output_started", "realtime.audio"]
    finally:
        await session.close()


async def test_a_go_ahead_turn_gives_the_floor_and_calls_the_handler():
    frontend = FakeVoiceFrontend()
    await _ready(frontend)
    session = LiveFrontendSession(frontend, "live-session", converse_only=True)

    from jarvis.runtime.live_utterances import LiveUtteranceSender

    async def submit(**fields):
        return {}

    session._utterances = LiveUtteranceSender("live-session", submit=submit, journal_of=lambda: None, ids=lambda: {},
                                              on_turn=session._turn_closed)
    calls = []
    session.go_ahead_handler = calls.append
    try:
        session._observe(_words(frontend, " vas-y"))
        assert session._utterances.cut("quiet")
        assert calls == ["go_ahead"] and session.person_words_age_s() is None
        session._observe(_words(frontend, " note que les cartes sont cassées"))
        session._utterances.cut("quiet")
        assert calls == ["go_ahead"]
    finally:
        await session.close()


async def test_an_append_is_not_cut_by_a_latch_that_was_set_before_it_started():
    """09:21:02.142 : « 1/2 segments, 102 octets perdus » : le verrou d'un barge-in d'AVANT était encore posé au 2e segment."""
    frontend = FakeVoiceFrontend()
    await _ready(frontend)
    session = LiveFrontendSession(frontend, "live-session")
    session.suppress_playback_until_session_end()  # barge-in d'avant
    assert session.playback_suppressed
    text = " ".join(f"Phrase {index} de la parole de Speech qui doit être dite en entier." for index in range(12))
    await session.speak(SpeechRequest(conversation_id="conversation", text=text, id="speech"), output_id="out")
    spoken = [value.text for kind, _, value in frontend.calls if kind is VoiceOperationKind.SPOKEN_RESULT]
    assert len(spoken) >= 2 and " ".join(spoken).replace("  ", " ") == text


async def test_a_new_barge_in_during_the_append_still_stops_the_rest():
    frontend = FakeVoiceFrontend()
    await _ready(frontend)
    session = LiveFrontendSession(frontend, "live-session")
    original = frontend.append_spoken_result

    async def one_then_cut(update, *, operation):
        result = await original(update, operation=operation)
        session.suppress_playback_until_session_end()
        return result

    frontend.append_spoken_result = one_then_cut
    text = " ".join(f"Point {index} du résultat complet du cerveau." for index in range(50))
    await session.speak(SpeechRequest(conversation_id="conversation", text=text, id="speech"), output_id="out")
    assert len([1 for kind, _, _ in frontend.calls if kind is VoiceOperationKind.SPOKEN_RESULT]) == 1


async def test_a_short_held_reply_plays_after_the_hold_even_if_the_provider_sends_nothing_more():
    """Une courte réponse finit de s'écouler pendant la retenue ; plus aucun évènement du fournisseur ne vient : un minuteur la rend."""
    import time

    frontend = FakeVoiceFrontend()
    await _ready(frontend)
    session = LiveFrontendSession(frontend, "live-session", converse_only=True)
    received = []

    async def consume():
        async for envelope in session.events():
            received.append((time.monotonic(), envelope.message_type))

    reader = asyncio.create_task(consume())
    try:
        await asyncio.sleep(0)
        frontend.inject(_words(frontend, " merci"))
        await asyncio.sleep(0.05)
        spoken_at = time.monotonic()
        frontend.inject(_audio(frontend, "short-reply"))
        await asyncio.sleep(0.3)
        assert not [kind for _, kind in received if kind in {"realtime.output_started", "realtime.audio"}], "held, not played yet"
        await asyncio.sleep(1.0)  # rien d'autre n'arrive du fournisseur
        played = [(moment, kind) for moment, kind in received if kind in {"realtime.output_started", "realtime.audio"}]
        assert [kind for _, kind in played] == ["realtime.output_started", "realtime.audio"]
        assert played[0][0] - spoken_at <= FLOOR_HOLD_S + 0.15
    finally:
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)
        await session.close()


# ---------------------------------------------------------------------- Slice 13 : la réponse n'est jamais abandonnée


def _quiet_notes(frontend):
    return [value.text for kind, _, value in frontend.calls if kind is VoiceOperationKind.QUIET_CONTEXT]


async def _session_with_turns(frontend):
    from jarvis.runtime.live_utterances import LiveUtteranceSender

    await _ready(frontend)
    session = LiveFrontendSession(frontend, "live-session", converse_only=True)

    async def submit(**fields):
        return {}

    session._utterances = LiveUtteranceSender("live-session", submit=submit, journal_of=lambda: None, ids=lambda: {},
                                              on_turn=session._turn_closed)
    return session


def _said(frontend, output_id, text):
    from jarvis.domain.voice_events import AssistantTranscriptDelta

    return frontend.event(AssistantTranscriptDelta("tr-1", text), correlation=VoiceCorrelation("live-session", output_id=output_id))


async def test_a_held_reply_the_person_interrupts_is_given_back_to_the_voice_after_their_turn():
    frontend = FakeVoiceFrontend()
    session = await _session_with_turns(frontend)
    clock = Clock()
    session._monotonic_ns = clock
    try:
        session._observe(_words(frontend, " je pense que"))
        clock.advance(0.2)
        for event in (_said(frontend, "reply", "Très bien, je vous écoute."), _audio(frontend, "reply")):
            session._observe(event)
            assert list(session._legacy_events(event)) == []
        clock.advance(0.3)
        session._observe(_words(frontend, " en fait non"))  # la personne reprend : rien n'est joué maintenant
        clock.advance(0.1)
        assert list(session._floor_flush()) == []
        assert _quiet_notes(frontend) == []
        await asyncio.sleep(0.4)
        assert _quiet_notes(frontend) == [], "aucune note pendant que la personne parle (elle déclenche une réponse du fournisseur)"
        clock.advance(2.0)
        session._utterances.cut("quiet")  # la personne a fini
        await asyncio.sleep(0.05)
        [note] = _quiet_notes(frontend)
        assert note.startswith("Vous alliez dire : « Très bien, je vous écoute. »") and "toujours pertinent" in note
        assert not session._unsaid
    finally:
        await session.close()


async def test_the_unplayed_remainder_of_a_reply_cut_by_a_barge_in_is_offered_after_the_turn():
    frontend = FakeVoiceFrontend()
    session = await _session_with_turns(frontend)
    clock = Clock()
    session._monotonic_ns = clock
    try:
        for word in (" Un", " deux", " trois", " quatre", " cinq", " six", " sept", " huit"):
            session._observe(_said(frontend, "reply", word))
        for _ in range(10):  # 1 s d'audio reçu
            session._observe(_audio(frontend, "reply"))
        session._played_ms["reply"] = 500  # la moitié jouée
        session.suppress_playback_until_session_end()
        session._observe(_words(frontend, " attends je voulais autre chose"))  # un vrai tour, pas un « continue »
        await asyncio.sleep(0.3)
        assert _quiet_notes(frontend) == []
        session._utterances.cut("quiet")
        await asyncio.sleep(0.05)
        [note] = _quiet_notes(frontend)
        assert "« cinq six sept huit »" in note
    finally:
        await session.close()


async def test_only_one_unsaid_survives_and_two_short_ones_merge():
    frontend = FakeVoiceFrontend()
    session = await _session_with_turns(frontend)
    try:
        session._defer_unsaid("a", "Première idée.", "person_spoke")
        session._defer_unsaid("b", "Seconde idée.", "person_spoke")
        await session._resume_unsaid()
        assert "Première idée. Seconde idée." in _quiet_notes(frontend)[0]
        session._defer_unsaid("c", "x" * 300, "person_spoke")
        session._defer_unsaid("d", "Dernière idée plus longue.", "person_spoke")
        await session._resume_unsaid()
        assert "Dernière idée plus longue." in _quiet_notes(frontend)[1] and "xxx" not in _quiet_notes(frontend)[1]
    finally:
        await session.close()


async def test_the_note_is_pushed_once_at_the_end_of_the_turn_and_never_the_same_text_twice():
    frontend = FakeVoiceFrontend()
    session = await _session_with_turns(frontend)
    try:
        session._defer_unsaid("a", "Première idée.", "person_spoke")
        session._defer_unsaid("b", "x" * 200, "person_spoke")
        await asyncio.sleep(0.4)
        assert _quiet_notes(frontend) == []
        await session._resume_unsaid()
        [note] = _quiet_notes(frontend)
        assert "xxx" in note and "Première" not in note
        session._defer_unsaid("c", "x" * 200, "person_spoke")
        await session._resume_unsaid()
        assert len(_quiet_notes(frontend)) == 1, "le même texte n'est jamais renvoyé"
        assert not [1 for kind, _, _ in frontend.calls if kind is VoiceOperationKind.SPOKEN_RESULT], "a note is never a spoken append"
    finally:
        await session.close()


async def test_a_cut_speech_announcement_is_left_to_the_scheduler_never_to_the_voice_leftover():
    """Pas de double livraison : la sortie d'une publication (append `speak`) coupée n'alimente pas « Vous alliez dire »."""
    from jarvis.domain.speech_bridge import Delivery, publication_work_id

    frontend = FakeVoiceFrontend()
    session = await _session_with_turns(frontend)
    try:
        request = SpeechRequest(conversation_id="conversation", text="Retour de Vatinel : fini.", id="speech",
                                work_id=publication_work_id(Delivery.SPEAK, "mann_" + "a" * 32))
        await session.speak(request, output_id="out")
        for word in (" Retour", " de", " Vatinel", " terminé"):
            session._observe(_said(frontend, "provider-out-1", word))
        for _ in range(10):
            session._observe(_audio(frontend, "provider-out-1"))
        session._played_ms["provider-out-1"] = 100
        session.suppress_playback_until_session_end()
        session._defer_unsaid("provider-out-1", "Retour de Vatinel", "person_spoke")  # même un report de la garde
        await session._resume_unsaid()
        assert _quiet_notes(frontend) == [], "the scheduler re-holds it; the voice keeps nothing"
        # une réponse propre de la voix, elle, est gardée
        for word in (" Je", " vous", " écoute", " bien"):
            session._observe(_said(frontend, "reflex-2", word))
        for _ in range(10):
            session._observe(_audio(frontend, "reflex-2"))
        session._played_ms["reflex-2"] = 100
        session.suppress_playback_until_session_end()
        await session._resume_unsaid()
        assert len(_quiet_notes(frontend)) == 1 and "Vous alliez dire" in _quiet_notes(frontend)[0]
    finally:
        await session.close()


# ---------------------------------------------------------------------- Slice 13 (suite) : pas de boucle, reprise après un faux départ


@pytest.mark.parametrize("text", ["", "   ", "non rien", "non, t'inquiète", "Non mais t'inquiète, j'ai rien dit", "continue", "vas-y continue", "oui"])
def test_carry_on_turns_are_recognised(text):
    from jarvis.runtime.floor_guard import is_carry_on

    assert is_carry_on(text)


@pytest.mark.parametrize("text", ["note dans le board que les cartes sont cassées", "ouvre le projet Vatinel", "non je voulais dire autre chose de plus long que ça"])
def test_a_turn_with_content_is_not_a_carry_on(text):
    from jarvis.runtime.floor_guard import is_carry_on

    assert not is_carry_on(text)


async def test_a_person_who_keeps_talking_across_several_pauses_gets_no_reply_loop_and_one_note_at_the_end():
    """10:49:24-10:49:31 : une note « Vous alliez dire » toutes les 1-2 s, chacune suivie d'une nouvelle sortie qui devenait un nouveau
    « non dit ». Aucune note pendant que la personne parle ; une seule à la clôture ; la sortie qui suit la note n'en refait pas une."""
    frontend = FakeVoiceFrontend()
    session = await _session_with_turns(frontend)
    clock = Clock()
    session._monotonic_ns = clock
    try:
        for index in range(6):
            session._observe(_words(frontend, f" mot{index}"))
            clock.advance(0.1)
            for event in (_said(frontend, f"reply-{index}", f"Réponse numéro {index}."), _audio(frontend, f"reply-{index}")):
                session._observe(event)
                assert list(session._legacy_events(event)) == []
            clock.advance(0.1)
            session._observe(_words(frontend, " et encore"))  # elle reprend pendant la retenue
            clock.advance(0.1)
            assert list(session._floor_flush()) == []
        await asyncio.sleep(0.4)
        assert _quiet_notes(frontend) == []
        clock.advance(2.0)
        session._utterances.cut("quiet")
        await asyncio.sleep(0.1)
        [note] = _quiet_notes(frontend)
        assert "Réponse numéro 5." in note
        # la sortie du fournisseur qui suit la note est sa réponse à la note : jamais un nouveau « non dit »
        event = _said(frontend, "after-note", "Ah oui.")
        session._observe(event)
        session._defer_unsaid("after-note", "Ah oui.", "person_spoke")
        session._observe(_words(frontend, " autre chose"))
        session._utterances.cut("quiet")
        await asyncio.sleep(0.1)
        assert len(_quiet_notes(frontend)) == 1
    finally:
        await session.close()


async def _cut_reply(frontend, session, *, played_ms=500):
    for word in (" Un", " deux", " trois", " quatre"):
        session._observe(_said(frontend, "reply", word))
    audio = []
    for index in range(10):  # 1 s de voix reçue, des blocs distincts pour reconnaître ce qui est rejoué
        pcm = (3000 + index).to_bytes(2, "little") * 2400
        event = frontend.event(AssistantAudioChunk(VoiceAudioChunk(pcm)), correlation=VoiceCorrelation("live-session", output_id="reply"))
        session._observe(event)
        audio.extend(session._legacy_events(event))
    assert [e.message_type for e in audio][:2] == ["realtime.output_started", "realtime.audio"]
    session._played_ms["reply"] = played_ms
    session.suppress_playback_until_session_end()  # le barge-in coupe
    # le fournisseur envoie encore la fin de la réponse après la coupure : gardée, pas jouée
    tail = frontend.event(AssistantAudioChunk(VoiceAudioChunk((4000).to_bytes(2, "little") * 2400)),
                          correlation=VoiceCorrelation("live-session", output_id="reply"))
    session._observe(tail)
    assert list(session._legacy_events(tail)) == []


async def test_a_cut_then_a_carry_on_turn_replays_the_unplayed_remainder_without_regenerating():
    import base64

    frontend = FakeVoiceFrontend()
    session = await _session_with_turns(frontend)
    try:
        await _cut_reply(frontend, session)
        session._observe(_words(frontend, " non t'inquiète j'ai rien dit"))
        session._utterances.cut("quiet")
        replay = list(session._floor_flush())
        kinds = [e.message_type for e in replay]
        assert kinds[0] == "realtime.output_started" and kinds.count("realtime.audio") == 6  # 0,5 s restantes + la queue (0,1 s)
        assert {e.payload["output_id"] for e in replay} == {"reply-resume1"}
        levels = [int.from_bytes(base64.b64decode(e.payload["pcm_b64"])[:2], "little") for e in replay if e.message_type == "realtime.audio"]
        assert levels == [3005, 3006, 3007, 3008, 3009, 4000], "joué depuis le point de coupure, sans regénération"
        assert not session.playback_suppressed
        assert _quiet_notes(frontend) == [], "pas de « Vous alliez dire » : la personne n'avait rien à dire"
        # la suite du fournisseur arrive désormais sous le nouvel identifiant
        more = frontend.event(AssistantAudioChunk(VoiceAudioChunk((4001).to_bytes(2, "little") * 2400)),
                              correlation=VoiceCorrelation("live-session", output_id="reply"))
        session._observe(more)
        assert [e.payload["output_id"] for e in session._legacy_events(more)] == ["reply-resume1"]
    finally:
        await session.close()


async def test_a_cut_then_a_real_request_does_not_replay_and_offers_the_note():
    frontend = FakeVoiceFrontend()
    session = await _session_with_turns(frontend)
    try:
        await _cut_reply(frontend, session)
        session._observe(_words(frontend, " en fait ouvre plutôt le projet Vatinel"))
        session._utterances.cut("quiet")
        await asyncio.sleep(0.1)
        assert list(session._floor_flush()) == []
        [note] = _quiet_notes(frontend)
        assert "Vous alliez dire" in note and "quatre" in note
    finally:
        await session.close()


async def test_a_cut_with_no_words_from_the_person_resumes_the_reply_after_the_quiet():
    frontend = FakeVoiceFrontend()
    session = await _session_with_turns(frontend)
    session.CUT_RESUME_QUIET_S = 0.2
    try:
        await _cut_reply(frontend, session)
        await asyncio.sleep(0.5)  # un micro-bruit : personne n'a parlé
        replay = list(session._floor_flush())
        assert [e.message_type for e in replay].count("realtime.audio") == 6
        assert _quiet_notes(frontend) == []
    finally:
        await session.close()


async def test_the_reply_the_provider_gives_to_a_carry_on_turn_is_swallowed_and_the_cut_reply_resumes():
    frontend = FakeVoiceFrontend()
    session = await _session_with_turns(frontend)
    clock = Clock()
    session._monotonic_ns = clock
    session._utterances._clock_ns = clock
    try:
        await _cut_reply(frontend, session)
        session._observe(_words(frontend, " non t'inquiète"))
        clock.advance(0.1)
        for event in (_said(frontend, "ah-ok", "Ah ok."), _audio(frontend, "ah-ok")):
            session._observe(event)
            assert list(session._legacy_events(event)) == []
        clock.advance(1.0)
        out = list(session._floor_flush())
        assert {e.payload["output_id"] for e in out if e.message_type == "realtime.audio"} == {"reply-resume1"}
        assert not [e for e in out if e.message_type == "realtime.assistant_transcript_delta"], "pas de « ah ok »"
    finally:
        await session.close()


# ---------------------------------------------------------------------- Slice 16 : la réponse au tour suivant se joue, rien n'est « dit » sans être joué


class _RecordingDispatcher:
    def __init__(self):
        self.events = []

    def observe(self, event):
        self.events.append(event)

    def local(self, *args, **kwargs):
        pass

    dropped = 0

    async def close(self):
        pass


def _kinds(dispatcher):
    return [type(event.payload).__name__ for event in dispatcher.events]


async def test_after_a_barge_in_the_reply_to_the_next_question_is_heard():
    """10:49:51 « T'es là » -> « Oui, je suis là » généré à 10:49:55 et jeté par le verrou : la voix muette, ARRÊTER à chaque fois."""
    frontend = FakeVoiceFrontend()
    session = await _session_with_turns(frontend)
    clock = Clock()
    session._monotonic_ns = clock
    session._utterances._clock_ns = clock
    try:
        await _cut_reply(frontend, session)
        assert session.playback_suppressed
        clock.advance(3.0)
        session._observe(_words(frontend, " Dis donc tu es là ?"))
        clock.advance(0.1)
        for event in (_said(frontend, "answer", "Oui, je suis là."), _audio(frontend, "answer")):
            session._observe(event)
            assert list(session._legacy_events(event)) == []  # retenue 0,9 s, comme toute réponse
        clock.advance(1.0)
        played = list(session._floor_flush())
        assert [e.message_type for e in played if e.message_type != "realtime.assistant_transcript_delta"] == ["realtime.output_started", "realtime.audio"]
        assert not session.playback_suppressed
    finally:
        await session.close()


async def test_only_played_words_are_reported_as_said_to_core():
    frontend = FakeVoiceFrontend()
    session = await _session_with_turns(frontend)
    dispatcher = _RecordingDispatcher()
    session._dispatcher = dispatcher
    clock = Clock()
    session._monotonic_ns = clock
    try:
        session._observe(_words(frontend, " je pense que"))
        clock.advance(0.2)
        for event in (_said(frontend, "reply", "Réponse jamais entendue."), _audio(frontend, "reply")):
            session._observe(event)
            list(session._legacy_events(event))
        before = len(dispatcher.events)
        clock.advance(0.3)
        session._observe(_words(frontend, " en fait non"))  # elle reprend : la réponse est différée
        clock.advance(0.2)
        list(session._floor_flush())
        assert [k for k in _kinds(dispatcher)[before:] if k != "UserTranscriptDelta"] == [], "rien de la réponse différée n'est rapporté"
        clock.advance(2.0)  # un vrai silence, puis une réponse qui se joue
        for event in (_said(frontend, "ok", "Voici ma réponse."), _audio(frontend, "ok")):
            session._observe(event)
            list(session._legacy_events(event))
        clock.advance(1.0)
        list(session._floor_flush())
        assert "AssistantTranscriptDelta" in _kinds(dispatcher) and "AssistantAudioChunk" in _kinds(dispatcher)
        texts = [e.payload.delta for e in dispatcher.events if type(e.payload).__name__ == "AssistantTranscriptDelta"]
        assert texts == ["Voici ma réponse."]
    finally:
        await session.close()


async def test_a_muted_tail_after_a_barge_in_is_not_reported_as_said():
    frontend = FakeVoiceFrontend()
    session = await _session_with_turns(frontend)
    dispatcher = _RecordingDispatcher()
    try:
        await _cut_reply(frontend, session)
        session._dispatcher = dispatcher
        tail = frontend.event(AssistantAudioChunk(VoiceAudioChunk((5000).to_bytes(2, "little") * 2400)),
                              correlation=VoiceCorrelation("live-session", output_id="reply"))
        session._observe(tail)
        assert list(session._legacy_events(tail)) == []
        session._observe(_said(frontend, "reply", " la fin de la phrase"))
        assert _kinds(dispatcher) == [], "la queue coupée n'est ni jouée ni rapportée"
    finally:
        await session.close()


def test_fragment_outputs_are_neither_exchanges_nor_unsaid():
    from jarvis.runtime.live_exchange_trace import LiveExchangeTrace

    records = []

    class Journal:
        def emit(self, kind, message, *, level="info", data=None):
            records.append((kind, data))

    clock = Clock()
    trace = LiveExchangeTrace(lambda: Journal(), lambda: {}, clock_ns=clock)
    trace.user_delta(" Non mais oublie Jarvis")
    trace.model_delta("Maestro ?")  # le fragment du fournisseur sur une pause
    trace.user_delta(" oublie")  # la personne reprend : l'échange se ferme
    trace.close("session_closed")
    first = [data for kind, data in records if kind == "voice.live.exchange"][0]
    assert first["model_text"] == "" and first["kind"] == "unanswered" and first["heard"] is False


async def test_a_generated_but_never_played_reply_is_marked_unheard_in_the_exchange():
    frontend = FakeVoiceFrontend()
    session = await _session_with_turns(frontend)
    records = []

    class Journal:
        def emit(self, kind, message, *, level="info", data=None):
            records.append((kind, data))

    session.journal = Journal()
    clock = Clock()
    session._monotonic_ns = clock
    try:
        session._observe(_words(frontend, " une question assez longue"))
        session._observe(_said(frontend, "r", "Une réponse complète que personne n'entendra."))
        session.exchanges.close("test")
        [exchange] = [data for kind, data in records if kind == "voice.live.exchange"]
        assert exchange["model_chars"] > 0 and exchange["heard_chars"] == 0 and exchange["heard"] is False
    finally:
        await session.close()


# ---------------------------------------------------------------------- S16b : ARRÊTER pendant une séance à garde de parole


async def _stop_cleanly_after_cancelled_reader(*, with_held_reply: bool):
    frontend = FakeVoiceFrontend()
    session = await _session_with_turns(frontend)

    async def consume():
        async for _ in session.events():
            pass

    # Course réelle : la fermeture de `frontend.events()` demande plusieurs tours de boucle après l'annulation du lecteur ; `_close`
    # relisait le fournisseur entre-temps (« events are single-consumer »). On ralentit cette fermeture.
    real_events = frontend.events

    async def slow_events():
        agen = real_events()
        try:
            async for item in agen:
                yield item
        finally:
            await asyncio.sleep(0.2)
            await agen.aclose()

    frontend.events = slow_events
    skipped = []
    session._trace_playback = lambda kind, message, data: skipped.append(kind) if kind == "voice.live.drain_skipped" else None
    reader = asyncio.create_task(consume())
    await asyncio.sleep(0.05)
    if with_held_reply:
        frontend.inject(_words(frontend, " merci"))
        await asyncio.sleep(0.02)
        frontend.inject(_audio(frontend, "held-reply"))  # retenue : la personne vient de parler
        await asyncio.sleep(0.05)
        assert session._held_outputs
    reader.cancel()  # le pont est annulé par l'arrêt (ARRÊTER de la fenêtre)
    await asyncio.gather(reader, return_exceptions=True)
    result = await asyncio.wait_for(session.stop(), 5)
    assert skipped == [], "l'arrêt a dû relire les évènements du fournisseur pendant qu'un lecteur les tenait encore"
    return frontend, session, result


@pytest.mark.parametrize("with_held_reply", [False, True])
async def test_stop_after_the_reader_is_cancelled_is_clean_with_or_without_a_held_reply(with_held_reply):
    """16:45:34 : `RuntimeError: VoiceFrontend events are single-consumer` à l'arrêt, processus Voix mort. Un seul lecteur des évènements
    du fournisseur pendant toute la vie de la séance ; l'arrêt n'en relit jamais."""
    frontend, session, result = await _stop_cleanly_after_cancelled_reader(with_held_reply=with_held_reply)
    assert result is not None and session._closed
    assert frontend._reader_active is False


async def test_stop_while_the_reader_is_still_running_is_clean():
    frontend = FakeVoiceFrontend()
    session = await _session_with_turns(frontend)
    seen = []

    async def consume():
        async for envelope in session.events():
            seen.append(envelope)

    reader = asyncio.create_task(consume())
    await asyncio.sleep(0.05)
    frontend.inject(_words(frontend, " bonjour"))
    await asyncio.wait_for(session.stop(), 5)
    await asyncio.wait_for(reader, 5)
    assert session._closed and frontend._reader_active is False


@pytest.mark.parametrize("with_held_reply", [False, True])
async def test_closing_the_events_generator_releases_the_provider_reader_at_once(with_held_reply):
    """Le pont abandonne `events()` pendant qu'il traite un évènement (le générateur est alors fermé par le ramasse-miettes, pas par une
    annulation dans son `await`) : le générateur interne de la garde de parole et sa lecture du fournisseur devaient être fermés avant
    que le lecteur soit déclaré fini. Sinon `_close` relisait `frontend.events()` : « events are single-consumer »."""
    frontend = FakeVoiceFrontend()
    session = await _session_with_turns(frontend)
    agen = session.events()
    frontend.inject(_words(frontend, " bonjour"))
    if with_held_reply:
        frontend.inject(_audio(frontend, "held-reply"))
    first = await asyncio.wait_for(agen.__anext__(), 2)  # un évènement rendu au pont : on est suspendu au `yield`
    assert first.message_type == "realtime.transcript_delta"
    await agen.aclose()  # fermeture par le ramasse-miettes / le pont
    assert frontend._reader_active is False, "le lecteur du fournisseur est resté pris après la fermeture de events()"
    assert session._reading is False
    result = await asyncio.wait_for(session.stop(), 5)
    assert result is not None and session._closed


@pytest.mark.parametrize("text", ["c'est bon", "Putain, c'est bon, j'ai compris", "arrête", "laisse tomber", "ta gueule", "on s'en fout", "ok ok",
                                  "j'ai compris, merci"])
def test_rejection_phrases_cancel(text):
    from jarvis.runtime.floor_guard import is_rejection

    assert is_rejection(text)


@pytest.mark.parametrize("text", ["", "affiche-moi la page des boards", "arrête la lecture du board Vatinel et ouvre les notes de la veille s'il te plaît",
                                  "note que c'est bon pour la réunion de demain matin avec toute l'équipe"])
def test_real_requests_are_not_rejections(text):
    from jarvis.runtime.floor_guard import is_rejection

    assert not is_rejection(text)


async def test_a_rejection_drops_the_unsaid_note_and_the_held_announcements_and_the_voice_is_not_told_again():
    frontend = FakeVoiceFrontend()
    session = await _session_with_turns(frontend)
    cancelled = []
    session.rejection_handler = cancelled.append
    try:
        await _cut_reply(frontend, session)
        session._observe(_words(frontend, " putain c'est bon j'ai compris"))
        session._utterances.cut("quiet")
        await asyncio.sleep(0.1)
        assert cancelled == ["rejection"]
        assert _quiet_notes(frontend) == [] and not session._unsaid and not session._cut_outputs
        assert list(session._floor_flush()) == [], "pas de reprise non plus : la personne ne veut plus l'entendre"
    finally:
        await session.close()


async def test_the_unsaid_note_never_carries_what_the_person_already_heard():
    frontend = FakeVoiceFrontend()
    session = await _session_with_turns(frontend)
    try:
        session._recent_heard = "Le projet Vatinel est actif et aucune validation n'est attendue de votre part."
        session._defer_unsaid("a", "aucune validation n'est attendue de votre part", "person_spoke")
        await session._resume_unsaid()
        assert _quiet_notes(frontend) == []
        session._defer_unsaid("b", "Autre chose de nouveau à dire maintenant.", "person_spoke")
        await session._resume_unsaid()
        assert len(_quiet_notes(frontend)) == 1
    finally:
        await session.close()


async def test_a_finished_announcement_sends_the_full_heard_text_confirmed_to_core_at_once():
    """S16d (audit 4a) : les réponses complètes n'arrivaient à Symphonia que par un lot `estimated` à la fermeture de la séance."""
    from jarvis.domain.speech_bridge import Delivery, publication_work_id
    from jarvis.domain.v2 import SpeechRequest
    from jarvis.domain.voice_events import VoicePlaybackStatus

    class Dispatcher(_RecordingDispatcher):
        def __init__(self):
            super().__init__()
            self.locals = []

        def local(self, payload, correlation):
            self.locals.append((payload, correlation))

        async def register_speech(self, correlation, text):
            pass

    frontend = FakeVoiceFrontend()
    session = await _session_with_turns(frontend)
    session._dispatcher = Dispatcher()
    clock = Clock()
    session._monotonic_ns = clock
    try:
        work = publication_work_id(Delivery.SPEAK, "mann_" + "a" * 32)
        await session.speak(SpeechRequest(conversation_id="conversation", text="Retour de Vatinel.", id="speech", work_id=work), output_id="out-1")
        clock.advance(5.0)
        for event in (_said(frontend, "provider-1", "Vatinel a répondu : "), _audio(frontend, "provider-1"),
                      _said(frontend, "provider-1", "la réunion est confirmée.")):
            session._observe(event)
            list(session._legacy_events(event))
        session.note_speech_finished("out-1", completed=True)
        [(evidence, correlation)] = session._dispatcher.locals
        assert evidence.status is VoicePlaybackStatus.COMPLETE
        assert evidence.confirmed_text == "Vatinel a répondu : la réunion est confirmée."
        assert correlation.backend_work_id == work
    finally:
        await session.close()
