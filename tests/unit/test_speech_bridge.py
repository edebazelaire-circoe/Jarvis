"""Pont Voice / Speech (tâche maestro-brains-v1, Slice 03 ; `docs/maestro-brains.md` § Pont Voice / Speech).

Ce que ces tests tiennent, du fil jusqu'à la séance vocale :

- chaque voie : `silent_context` → contexte discret (jamais une parole), `speak` → parole `result` que GPT-Live
  reformule, `verbatim` → le texte exact, seulement là ; `supersedes` retire et hérite de l'emplacement de parole ;
  `expires_at` passé → jamais remis ; une remise identique n'est pas redite ; la prose historique est inchangée ;
- la composition : en Duplex le contexte discret entre par `thinking`, en `continuous_brain` par un message de
  contexte SANS réponse ; jamais `send_context` (qui demande une réponse) ;
- les observations : ce que Voice a dit (confirmé, coupé) et entendu repart au Speech Brain par lots ≤ 32, avec les
  identifiants de la publication ; rien tant que Speech n'est pas lié ;
- le re-briefing : une rafale de publications silencieuses donne UN contexte discret, et une séance neuve démarre
  avec le briefing permanent.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import pytest

from jarvis.core.speech_observations import MAX_BATCH, SpeechObservationFeed
from jarvis.core.voice_ledger import VoiceLedgerService
from jarvis.domain.maestro_brains import SpeechAnnouncement
from jarvis.domain.speech_bridge import (
    BRAIN_CONTEXT_REQUESTED, CONTEXT_BRIEFING_KEY, LIVE_SPEAK_FRAME, LIVE_VERBATIM_FRAME, NOTICE_CHANNEL_KEY,
    NOTICE_CHANNEL_QUIET, QUIET_HEADER, STANDING_HEADER, Delivery, PublicationInbox, live_commentary,
    is_progress_work_id, parse_publication_work_id, progress_slot, publication_work_id, quiet_context_texts,
)
from jarvis.domain.v2 import ProtocolEnvelope, SpeechKind, SpeechRequest
from jarvis.domain.voice_events import VoiceGenerationStatus, VoicePlaybackStatus
from jarvis.domain.voice_frontend import (
    FrontendState, VoiceContextRole, VoiceCorrelation, VoiceOperationKind,
)
from jarvis.domain.voice_state import (
    VoiceConversationSnapshot, VoiceGeneratedText, VoiceSpeechRecord, VoiceSpeechState, VoiceUserRecord,
)
from jarvis.domain.voice_events import UserCommitSource
from jarvis.runtime.conversation_context import MAX_INITIAL_CONTEXT_BYTES, selected_voice_context
from jarvis.runtime.live_frontend_session import LiveFrontendSession
from jarvis.runtime.speech_scheduler import SpeechScheduler
from tests.fakes.voice_frontend import FakeVoiceFrontend

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "maestro_brains"
FIXTURE_NOW = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)


def fixture(name: str) -> SpeechAnnouncement:
    return SpeechAnnouncement.from_payload(json.loads((FIXTURES / "announcements.json").read_text("utf-8"))[name])


def _instant(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def wire(cid: str, mode: str = "silent_context", facts: tuple[str, ...] = ("Un fait.",), *, subject: str = "Sujet",
         now: datetime | None = None, expires_in: float | None = None, supersedes: tuple[str, ...] = (),
         verbatim: bool = False, known: bool | None = None, announcement_id: str | None = None,
         text: str | None = None) -> dict:
    """Une annonce `speech_publication` comme Symphonia la sert (`render_briefing` pour le `content`)."""

    now = now or datetime.now(timezone.utc)
    content = text if verbatim else "\n".join([subject, *(f"- {fact}" for fact in facts)])
    item = {"announcement_id": announcement_id or "mann_" + format(abs(hash((cid, mode, facts, text))), "032x")[:32],
            "kind": "speech_publication", "content": content, "created_at": _instant(now),
            "publication": {"mode": mode, "candidate_id": cid, "subject": subject, "facts": list(facts),
                            "source_refs": [], "currentness": {"as_of": _instant(now - timedelta(seconds=5)),
                                                               "freshness": "reported"},
                            "importance": 0.5, "urgency": 0.5, "confidence": 0.9, "open_loop": False,
                            "already_known_by_user": known,
                            "expires_at": None if expires_in is None else _instant(now + timedelta(seconds=expires_in)),
                            "supersedes": list(supersedes), "verbatim": verbatim}}
    return item


def announcement(*args, **kwargs) -> SpeechAnnouncement:
    return SpeechAnnouncement.from_payload(wire(*args, **kwargs))


# ---------------------------------------------------------------------- les voies (domaine pur)


def test_each_publication_takes_its_one_path() -> None:
    inbox = PublicationInbox()
    receipts = [inbox.receive(fixture(name), FIXTURE_NOW) for name in ("silent_context", "speak", "speak_verbatim")]
    assert [(r.outcome, r.delivery) for r in receipts] == [
        ("queued", Delivery.QUIET), ("queued", Delivery.SPEAK), ("queued", Delivery.VERBATIM)]

    quiet, expired = inbox.take(FIXTURE_NOW, include_spoken=False)
    assert expired == [] and [item.delivery for item in quiet] == [Delivery.QUIET]
    assert quiet[0].work_id is None and "14 h 30" in quiet[0].text and "la personne le sait déjà" in quiet[0].text
    assert inbox.has_pending, "the spoken ones wait for include_spoken"

    spoken, _ = inbox.take(FIXTURE_NOW, include_spoken=True)
    speak, verbatim = spoken
    # speak: the facts as sentences (never the `subject` + `- fact` rendering), a work id naming the publication
    assert speak.text == "Le Chief a terminé la lecture de NOTES.md. Trois points demandent une décision de la personne."
    assert parse_publication_work_id(speak.work_id) == (Delivery.SPEAK, speak.announcement_id)
    # verbatim: the content exactly, and only here
    assert verbatim.text == "Il est temps de partir pour le dentiste."
    assert parse_publication_work_id(verbatim.work_id) == (Delivery.VERBATIM, verbatim.announcement_id)
    assert speak.slot == "speech:cand-mission-notes-done"


def test_a_correction_withdraws_what_it_supersedes_and_takes_its_slot() -> None:
    inbox = PublicationInbox()
    old = fixture("silent_context")
    inbox.receive(old, FIXTURE_NOW)
    receipt = inbox.receive(fixture("superseding_correction"), FIXTURE_NOW)

    assert receipt.withdrawn == ("cand-dentist-2026-12-08",)
    (item,), _ = inbox.take(FIXTURE_NOW, include_spoken=True)
    assert item.candidate_id == "cand-dentist-2026-12-08-v2"
    # the correction occupies the corrected candidate's speech slot: Voice replaces its unstarted speech
    assert item.slot == "speech:cand-dentist-2026-12-08"
    standing = inbox.standing(FIXTURE_NOW)
    assert "dentiste aujourd'hui à 14 h 30." not in standing and "16 h" in standing  # the old fact is withdrawn
    assert "corrige et remplace : « Rendez-vous dentiste »" in standing


def test_an_expired_publication_is_never_handed_out() -> None:
    inbox = PublicationInbox()
    late = FIXTURE_NOW.replace(hour=15, minute=1)
    assert inbox.receive(fixture("silent_context"), late).outcome == "expired"
    assert inbox.take(late, include_spoken=True) == ([], [])
    # received in time, expired before delivery: comes out as expired, never ready
    inbox.receive(fixture("speak_verbatim"), FIXTURE_NOW)
    ready, expired = inbox.take(FIXTURE_NOW.replace(hour=14, minute=31), include_spoken=True)
    assert ready == [] and [item.candidate_id for item in expired] == ["cand-leave-now"]
    assert inbox.standing(late) is None


def test_an_identical_redelivery_is_not_said_twice_and_a_revision_replaces_the_pending_one() -> None:
    inbox = PublicationInbox()
    first = announcement("cand-a", "speak", ("Version un.",), now=FIXTURE_NOW, announcement_id="mann_" + "a" * 32)
    again = announcement("cand-a", "speak", ("Version un.",), now=FIXTURE_NOW, announcement_id="mann_" + "b" * 32)
    revised = announcement("cand-a", "speak", ("Version deux.",), now=FIXTURE_NOW, announcement_id="mann_" + "c" * 32)
    assert inbox.receive(first, FIXTURE_NOW).outcome == "queued"
    assert inbox.receive(again, FIXTURE_NOW).outcome == "duplicate"
    assert inbox.receive(revised, FIXTURE_NOW).outcome == "revised"
    (item,), _ = inbox.take(FIXTURE_NOW, include_spoken=True)
    assert item.text == "Version deux." and item.announcement_id == "mann_" + "c" * 32
    # Voice confirmed saying it: the same version arriving again is already said
    inbox.note_confirmed_spoken("cand-a")
    assert inbox.receive(replace(revised, announcement_id="mann_" + "d" * 32), FIXTURE_NOW).outcome == "already_spoken"
    assert inbox.candidate_of("mann_" + "c" * 32) == "cand-a"


def test_work_ids_round_trip_and_frame_live_speech_only_for_publications() -> None:
    aid = "mann_" + "1" * 32
    assert parse_publication_work_id(publication_work_id(Delivery.SPEAK, aid)) == (Delivery.SPEAK, aid)
    assert parse_publication_work_id("brain-turn:corr-1") is None and parse_publication_work_id(None) is None
    with pytest.raises(ValueError):
        publication_work_id(Delivery.QUIET, aid)
    assert live_commentary(publication_work_id(Delivery.SPEAK, aid), "Fait.") == LIVE_SPEAK_FRAME + "Fait."
    assert live_commentary(publication_work_id(Delivery.VERBATIM, aid), "Exact.") == LIVE_VERBATIM_FRAME + "Exact."
    assert live_commentary("brain-turn:corr-1", "Réponse du PA.") == "Réponse du PA."


def test_quiet_texts_lose_no_line_and_stay_bounded() -> None:
    lines = [(f"k{index}", "x" * 1500) for index in range(5)]
    texts = quiet_context_texts(lines, limit=4000)
    assert [keys for _, keys in texts] == [["k0", "k1"], ["k2", "k3"], ["k4"]]
    assert all(text.startswith(QUIET_HEADER) and len(text) <= 4000 for text, _ in texts)


# ---------------------------------------------------------------------- la séance vocale


async def _ready(frontend: FakeVoiceFrontend) -> None:
    from jarvis.domain.voice_architecture import DuplexVoiceConfig, VoiceModelRef
    from jarvis.domain.voice_frontend import VoiceFrontendConfig, VoiceOperation
    await frontend.start(VoiceFrontendConfig(DuplexVoiceConfig(VoiceModelRef("openai", "gpt-live-1.1"))),
                         operation=VoiceOperation("start", VoiceCorrelation("live-session")))


def _appends(frontend: FakeVoiceFrontend) -> list[tuple[VoiceOperationKind, str]]:
    return [(kind, value.text) for kind, _, value in frontend.calls
            if kind in {VoiceOperationKind.QUIET_CONTEXT, VoiceOperationKind.SPOKEN_RESULT}]


async def test_live_briefing_is_thinking_and_speech_is_framed_commentary() -> None:
    frontend = FakeVoiceFrontend()
    await _ready(frontend)
    session = LiveFrontendSession(frontend, "live-session")
    aid = "mann_" + "2" * 32
    await session.append_briefing(QUIET_HEADER + "\n- Rendez-vous : 14 h 30.")
    await session.speak(SpeechRequest(conversation_id="conv", text="Le Chief a fini.", kind=SpeechKind.RESULT,
                                      work_id=publication_work_id(Delivery.SPEAK, aid)))
    await session.speak(SpeechRequest(conversation_id="conv", text="Partez maintenant.", kind=SpeechKind.RESULT,
                                      work_id=publication_work_id(Delivery.VERBATIM, aid)))
    await session.speak(SpeechRequest(conversation_id="conv", text="Réponse du PA.", kind=SpeechKind.RESULT))

    assert _appends(frontend) == [
        (VoiceOperationKind.QUIET_CONTEXT, QUIET_HEADER + "\n- Rendez-vous : 14 h 30."),
        (VoiceOperationKind.SPOKEN_RESULT, LIVE_SPEAK_FRAME + "Le Chief a fini."),
        (VoiceOperationKind.SPOKEN_RESULT, LIVE_VERBATIM_FRAME + "Partez maintenant."),
        (VoiceOperationKind.SPOKEN_RESULT, "Réponse du PA."),  # every other speech is unchanged
    ]


class _BriefingSession:
    """Une séance minimale pour l'ordonnanceur : enregistre ce qui entre en contexte et ce qui serait dit."""

    def __init__(self, *, briefing: bool = True, fail: bool = False) -> None:
        self.briefings: list[str] = []
        self.contexts: list[str] = []
        self.spoken: list[SpeechRequest] = []
        self._fail = fail
        if briefing:
            self.append_briefing = self._append_briefing

    async def _append_briefing(self, text: str) -> None:
        if self._fail:
            raise RuntimeError("provider refused the append")
        self.briefings.append(text)

    async def send_context(self, text: str) -> None:  # must never be used for a briefing (Realtime answers it)
        self.contexts.append(text)

    async def speak(self, request: SpeechRequest, *, output_id: str | None = None) -> str:
        self.spoken.append(request)
        return output_id or "out"


class _Journal:
    def __init__(self) -> None:
        self.rows: list[tuple[str, str, dict]] = []

    def emit(self, kind: str, message: str, *, level: str = "info", data=None) -> None:  # noqa: ANN001
        self.rows.append((kind, level, dict(data or {})))

    def of(self, kind: str) -> list[dict]:
        return [data for row_kind, _, data in self.rows if row_kind == kind]


@pytest.mark.parametrize("briefing, fail, trace", [
    (True, False, "voice.speech.briefing_appended"),
    (False, False, "voice.speech.briefing_unsupported"),
    (True, True, "voice.speech.briefing_failed"),
])
async def test_the_scheduler_injects_a_briefing_and_never_speaks_it(briefing, fail, trace) -> None:
    from tests.unit.test_voice_duplex import CONVERSATION, EmptyCore

    session = _BriefingSession(briefing=briefing, fail=fail)
    journal = _Journal()
    scheduler = SpeechScheduler(core=EmptyCore(), conversation_id=CONVERSATION, session=session, journal=journal)
    await scheduler.start()
    try:
        await scheduler.handle_core_event(ProtocolEnvelope(
            message_type=BRAIN_CONTEXT_REQUESTED, conversation_id=CONVERSATION,
            payload={"text": "Briefing.", "refs": {"announcement_ids": ["mann_" + "3" * 32]},
                     "conversation_id": CONVERSATION}))
        await asyncio.wait_for(_until(lambda: journal.of(trace)), 2)
    finally:
        await scheduler.stop()
    assert session.spoken == [] and session.contexts == []
    assert session.briefings == (["Briefing."] if briefing and not fail else [])
    assert journal.of(trace)[0]["announcement_ids"] == ["mann_" + "3" * 32]


async def _until(predicate) -> None:  # noqa: ANN001
    while not predicate():
        await asyncio.sleep(0.01)


def test_a_new_session_starts_with_the_standing_briefing_within_the_live_byte_budget() -> None:
    turns = [{"kind": "user", "content": "é" * 2000}, {"kind": "assistant", "content": "à" * 2000}]
    base = {"recent_turns": turns, "voice_ledger": {}}
    unchanged = selected_voice_context(base)
    assert [m.role for m in unchanged.messages] == [VoiceContextRole.USER, VoiceContextRole.ASSISTANT]

    briefing = STANDING_HEADER + "".join(f"\n- Fait numéro {index} : {'é' * 200}." for index in range(20))
    selected = selected_voice_context({**base, CONTEXT_BRIEFING_KEY: briefing})
    first = selected.messages[0]
    assert first.role is VoiceContextRole.DEVELOPER and first.text.startswith(STANDING_HEADER)
    assert briefing.startswith(first.text) and first.text.count("\n- ") >= 1  # whole lines only, never mid-line
    assert sum(len(m.text.encode("utf-8")) for m in selected.messages) <= MAX_INITIAL_CONTEXT_BYTES


# ---------------------------------------------------------------------- les observations (ce que Voice a vécu)

SESSION = "voice-session-1"
MAESTRO = "mae_" + "a" * 32
AID = "mann_" + "4" * 32


def _snapshot(*, speeches=(), users=(), lifecycle=FrontendState.ACTIVE) -> VoiceConversationSnapshot:
    return VoiceConversationSnapshot("conv", current_session_id=SESSION, lifecycle=lifecycle,
                                     speeches=tuple(speeches), users=tuple(users))


def _speech(speech_id: str, *, state=VoiceSpeechState.COMPLETE, playback=VoicePlaybackStatus.COMPLETE, played=1800,
            received=1800, confirmed=None, generated=None, intended="Texte voulu.", work_id=None) -> VoiceSpeechRecord:
    correlation = VoiceCorrelation(SESSION, speech_id=speech_id, backend_work_id=work_id)
    parts = (VoiceGeneratedText(f"t-{speech_id}", generated, True),) if generated else ()
    return VoiceSpeechRecord(correlation, intended_text=intended, generated=parts, state=state,
                             generation_status=VoiceGenerationStatus.COMPLETED, playback_status=playback,
                             played_ms=played, confirmed_text=confirmed, received_audio_ms=received,
                             first_played_order=1 if played else None)


def _feed(enabled: bool = True) -> tuple[SpeechObservationFeed, list[str]]:
    spoken: list[str] = []
    feed = SpeechObservationFeed(session_id=lambda: MAESTRO, enabled=lambda: enabled,
                                 candidate_of=lambda aid: "cand-x" if aid == AID else None,
                                 on_confirmed_spoken=spoken.append,
                                 clock=lambda: datetime(2026, 12, 9, 9, 0, tzinfo=timezone.utc))
    return feed, spoken


def test_what_voice_said_goes_back_once_with_the_publication_it_voiced() -> None:
    feed, spoken = _feed()
    live = _speech("s-live", state=VoiceSpeechState.UNKNOWN, playback=VoicePlaybackStatus.UNKNOWN,
                   generated="Le Chief a fini, trois points attendent votre décision.",
                   work_id=publication_work_id(Delivery.SPEAK, AID))
    realtime = _speech("s-rt", confirmed="Votre rendez-vous est à 16 h.")
    playing = _speech("s-playing", state=VoiceSpeechState.PLAYING, playback=VoicePlaybackStatus.PARTIAL)
    snapshot = _snapshot(speeches=(live, realtime, playing))

    assert feed.observe("conv", snapshot) == 2
    assert feed.observe("conv", snapshot) == 0, "once per utterance"
    batch = feed.take_batch()
    by_text = {item.text: item for item in batch}
    voiced = by_text["Le Chief a fini, trois points attendent votre décision."]
    assert (voiced.kind, voiced.text_basis, voiced.interrupted) == ("voice_output", "confirmed", False)
    assert (voiced.announcement_id, voiced.candidate_id, voiced.played_ms) == (AID, "cand-x", 1800)
    assert by_text["Votre rendez-vous est à 16 h."].text_basis == "confirmed"
    assert spoken == ["cand-x"], "the inbox learns the point was covered"


def test_a_cut_output_is_interrupted_and_estimated_never_proof() -> None:
    feed, spoken = _feed()
    cut = _speech("s-cut", state=VoiceSpeechState.INTERRUPTED, playback=VoicePlaybackStatus.PARTIAL, played=500,
                  received=3000, generated="Un deux trois quatre cinq six.", work_id=publication_work_id(Delivery.SPEAK, AID))
    feed.observe("conv", _snapshot(speeches=(cut,)))
    (item,) = feed.take_batch()
    assert item.interrupted and item.text_basis == "estimated" and item.played_ms == 500
    assert item.candidate_id == "cand-x" and spoken == []


def test_what_voice_heard_goes_back_when_the_utterance_is_closed() -> None:
    feed, _ = _feed()
    first = VoiceUserRecord(VoiceCorrelation(SESSION, turn_id="turn-1"), "tr-1", 1, "Bonjour Maestro.", True,
                            UserCommitSource.PROVIDER)
    open_ = VoiceUserRecord(VoiceCorrelation(SESSION), "tr-2", 1, "Et demain matin à neuf heures", False, None)
    feed.observe("conv", _snapshot(users=(first, open_)))
    (heard,) = feed.take_batch()
    assert (heard.kind, heard.text, heard.turn_id) == ("user_heard", "Bonjour Maestro.", "turn-1")
    feed.observe("conv", _snapshot(users=(first, open_), lifecycle=FrontendState.STOPPED))
    assert [item.text for item in feed.take_batch()] == ["Et demain matin à neuf heures"]


def test_what_voice_heard_no_longer_goes_back_once_symphonia_records_the_utterances_but_what_it_said_still_does() -> None:
    """S12 : une voix qui envoie les tours de parole (`POST …/utterances`) ne dit plus ce qu'elle a entendu ; ce qu'elle a dit part toujours."""

    sent_utterances = [False]
    spoken: list[str] = []
    feed = SpeechObservationFeed(session_id=lambda: MAESTRO, enabled=lambda: True, candidate_of=lambda aid: None,
                                 on_confirmed_spoken=spoken.append, user_heard=lambda: not sent_utterances[0],
                                 clock=lambda: datetime(2026, 12, 9, 9, 0, tzinfo=timezone.utc))
    first = VoiceUserRecord(VoiceCorrelation(SESSION, turn_id="turn-1"), "tr-1", 1, "Bonjour Maestro.", True, UserCommitSource.PROVIDER)
    feed.observe("conv", _snapshot(users=(first,)))
    assert [item.kind for item in feed.take_batch()] == ["user_heard"]
    sent_utterances[0] = True
    second = VoiceUserRecord(VoiceCorrelation(SESSION, turn_id="turn-2"), "tr-2", 1, "Crée un dossier.", True, UserCommitSource.PROVIDER)
    said = _speech("s-said", confirmed="Très bien, c'est noté.")
    feed.observe("conv", _snapshot(users=(first, second), speeches=(said,)))
    assert [(item.kind, item.text) for item in feed.take_batch()] == [("voice_output", "Très bien, c'est noté.")]


def test_nothing_leaves_while_speech_is_not_bound_and_batches_hold_32_at_most() -> None:
    feed, _ = _feed(enabled=False)
    many = [_speech(f"s-{index}", confirmed=f"Une phrase numéro {index} de la voix.") for index in range(40)]
    assert feed.observe("conv", _snapshot(speeches=many)) == 0 and feed.take_batch() == ()
    assert feed.skipped == 40
    bound, _ = _feed()
    assert bound.observe("conv", _snapshot(speeches=many)) == 40
    assert [len(bound.take_batch()) for _ in range(3)] == [MAX_BATCH, 8, 0]


def test_a_faulty_ledger_reader_never_breaks_ingestion() -> None:
    journal = _Journal()
    ledger = VoiceLedgerService(conversations=None, diagnostics=journal)  # type: ignore[arg-type]
    calls: list[str] = []
    ledger.add_observer(lambda conversation_id, snapshot: (_ for _ in ()).throw(RuntimeError("boom")))
    ledger.add_observer(lambda conversation_id, snapshot: calls.append(conversation_id))
    ledger._notify("conv", _snapshot())  # noqa: SLF001 - the hook itself
    assert calls == ["conv"]
    assert journal.of("voice.ledger.observer_failed")[0]["exception_type"] == "RuntimeError"
    assert VoiceLedgerService.speech_was_cut(_speech("x", state=VoiceSpeechState.UNKNOWN, played=500, received=3000))
    assert not VoiceLedgerService.speech_was_cut(_speech("y", state=VoiceSpeechState.UNKNOWN, played=2900,
                                                         received=3000))


# ---------------------------------------------------------------------- du long-poll à Core (faux Symphonia réel)

from tests.unit.test_symphonia_brain_backend import (  # noqa: E402 - the shared fake-Symphonia harness
    a_turn, backend_for, connected, dispatches, symphonia, until, STATE, RecordingSink, TurnScript,
)

__all__ = ["symphonia"]  # the fixture, re-exported for pytest


def _brains_with_speech_bound() -> dict:
    payload = json.loads((FIXTURES / "brains_read.json").read_text("utf-8"))
    assert next(item for item in payload["brains"] if item["role"] == "speech")["state"] == "bound"
    return payload


async def test_the_long_poll_feeds_quiet_context_and_speech_at_once_even_during_a_pa_turn(symphonia, tmp_path):
    symphonia.default_script = TurnScript(delay_s=0.6)
    backend, journal = backend_for(symphonia, tmp_path)
    try:
        await connected(backend)
        turn = asyncio.ensure_future(backend.run_turn(a_turn(), STATE, RecordingSink()))
        await until(lambda: dispatches(symphonia))
        speak = symphonia.queue_publication(**_split(wire("cand-report", "speak", ("Le Chief a fini.",),
                                                         expires_in=600)))
        symphonia.queue_publication(**_split(wire("cand-ctx", "silent_context", ("Rendez-vous à 14 h 30.",))))
        quiet = await asyncio.wait_for(backend.next_notices(), 5)  # during the turn: the quiet one passes
        # S12 (G4) : « la parole sort dès que la voix est libre » -- aucun tour du PA en vol ne la retient plus.
        spoken = await asyncio.wait_for(backend.next_notices(), 5)
        assert not turn.done(), "the publication did not wait for the PA turn"
        await asyncio.wait_for(turn, 5)
        assert not journal.of("announcement.held")
    finally:
        await backend.close()

    (context,) = quiet
    assert context[NOTICE_CHANNEL_KEY] == NOTICE_CHANNEL_QUIET and "14 h 30" in context["text"]
    assert context["candidate_ids"] == ["cand-ctx"]
    (notice,) = spoken
    assert notice["text"] == "Le Chief a fini." and notice["kind"] == "result"
    assert notice["work_id"] == publication_work_id(Delivery.SPEAK, speak["announcement_id"])
    assert notice["supersedes_key"] == "speech:cand-report" and 590 < notice["ttl_s"] <= 600
    # S16d (vue de debug) : le texte relayé à la voix est journalisé, borné (avant : jamais dans le journal).
    relayed = [row["text"] for row in journal.of("speech.relayed") if "text" in row] + [row["text"] for row in journal.of("speech.received") if "text" in row]
    assert any("Le Chief a fini" in text for text in relayed) and any("14 h 30" in text for text in relayed)
    assert all(len(text) <= 400 for text in relayed)
    assert len(dispatches(symphonia)) == 1, "a publication is never a turn"


async def test_a_rebrief_burst_is_one_quiet_context_and_the_standing_briefing(symphonia, tmp_path):
    backend, journal = backend_for(symphonia, tmp_path)
    try:
        await connected(backend)
        for index in range(6):
            symphonia.queue_publication(**_split(wire(f"cand-{index}", "silent_context", (f"Fait {index}.",),
                                                      known=index % 2 == 0)))
        await until(lambda: len(journal.of("speech.received")) == 6)
        notices = await asyncio.wait_for(backend.next_notices(), 5)
        briefing = backend.speech_briefing()
    finally:
        await backend.close()

    (context,) = notices
    assert context["candidate_ids"] == [f"cand-{index}" for index in range(6)]
    assert briefing.startswith(STANDING_HEADER) and all(f"Fait {index}." in briefing for index in range(6))


async def test_observations_reach_speech_only_while_it_is_bound(symphonia, tmp_path):
    backend, journal = backend_for(symphonia, tmp_path)
    symphonia.brains_payload = _brains_with_speech_bound()
    try:
        await connected(backend)
        await until(lambda: backend.connection.speech_brain_bound is True)
        session_id = backend.connection.session.session_id
        backend.connection.observe_voice("conv", _snapshot(speeches=(_speech("s-1", confirmed="Bonjour, comment allez-vous ?"),)))
        await until(lambda: symphonia.observation_batches, timeout=5)
    finally:
        await backend.close()

    (body,) = symphonia.observation_batches
    (item,) = body["observations"]
    assert item["maestro_session_id"] == session_id and item["text"] == "Bonjour, comment allez-vous ?" and item["kind"] == "voice_output"
    assert journal.of("observation.posted")[0]["accepted"] == 1
    assert journal.of("brains.speech_role")[0]["bound"] is True


def _split(item: dict) -> dict:
    return {"publication": item["publication"], "content": item["content"], "announcement_id": item["announcement_id"]}


async def test_a_real_core_routes_each_publication_and_returns_what_voice_lived(symphonia, tmp_path):
    """Bout à bout sur un vrai Core : `silent_context` → `brain.context.requested` (jamais `brain.speech.requested`),
    `speak` → une parole `result` portant la publication ; une séance neuve lit le briefing permanent dans le contexte
    de conversation ; ce que le registre vocal reçoit repart au Speech Brain, jamais au PA."""

    import aiohttp
    from aiohttp.test_utils import TestServer

    from jarvis.core.v2_app import JarvisCoreApplication
    from jarvis.domain import voice_events as events
    from jarvis.domain.voice_event_codec import encode_voice_event
    from jarvis.protocol.server import LocalProtocolServer
    from tests.unit.test_symphonia_brain_backend import QUESTION

    token = "t" * 48
    symphonia.brains_payload = _brains_with_speech_bound()
    backend, journal = backend_for(symphonia, tmp_path)
    core = JarvisCoreApplication(data_root=tmp_path / "data", brain_backend=backend, diagnostics=journal)
    await core.start()
    server = TestServer(LocalProtocolServer(core, host="127.0.0.1", port=0, token=token,
                                            assistant_status=backend.assistant_status)._app())
    await server.start_server()
    queue = core.events.subscribe(max_queue=512)
    base = f"http://127.0.0.1:{server.port}"
    try:
        await backend.start_connection()
        await until(lambda: backend.connection.speech_brain_bound is True)
        conversation_id = (await core.sessions.current()).binding.conversation_id
        async with aiohttp.ClientSession(headers={"Authorization": f"Bearer {token}"}) as http:
            body = {"content": QUESTION, "correlation_id": "voice:1", "source": "realtime", "addressing": "addressed"}
            async with http.post(f"{base}/v1/conversations/{conversation_id}/brain-turns", json=body) as response:
                assert response.status == 202
            await until(lambda: not core.brain.active_turn_count)
            silent = symphonia.queue_publication(**_split(wire("cand-ctx", "silent_context",
                                                               ("Rendez-vous à 14 h 30.",))))
            speak = symphonia.queue_publication(**_split(wire("cand-report", "speak", ("Le Chief a fini.",))))
            seen: dict[str, ProtocolEnvelope] = {}

            async def collect() -> None:
                while not {"context", "speech"} <= set(seen):
                    envelope = await queue.get()
                    payload = envelope.payload or {}
                    if envelope.message_type == BRAIN_CONTEXT_REQUESTED:
                        seen["context"] = envelope
                    elif envelope.message_type == "brain.speech.requested" and payload.get("text") == "Le Chief a fini.":
                        seen["speech"] = envelope
                    elif envelope.message_type == "brain.speech.requested" and "14 h 30" in str(payload.get("text")):
                        raise AssertionError("a silent publication was spoken")

            await asyncio.wait_for(collect(), 5)
            async with http.get(f"{base}/v1/conversations/{conversation_id}/context") as response:
                context = await response.json()
            # Voice's evidence: a new voice session, one confirmed output that voiced the `speak` publication.
            await http.post(f"{base}/v1/conversations/{conversation_id}/voice/session", json={"session_id": "vs-1"})
            source = FakeVoiceFrontend()
            correlation = VoiceCorrelation("vs-1", speech_id=seen["speech"].payload["speech_id"],
                                           backend_work_id=seen["speech"].payload["work_id"])
            payloads = [encode_voice_event(source.event(item, correlation=correlation)) for item in (
                events.AssistantTranscriptCompleted("tr-1", "Le Chief a terminé."),
                events.AssistantPlaybackEvidence(VoicePlaybackStatus.COMPLETE, 1500,
                                                 confirmed_text="Le Chief a terminé."))]
            async with http.post(f"{base}/v1/conversations/{conversation_id}/voice/observations",
                                 json={"session_id": "vs-1", "events": payloads}) as response:
                assert response.status == 200, await response.text()
        await until(lambda: symphonia.observation_batches, timeout=5)
    finally:
        core.events.unsubscribe(queue)
        await server.close()
        await core.stop()
        await backend.close()

    assert seen["context"].payload["refs"]["announcement_ids"] == [silent["announcement_id"]]
    assert "14 h 30" in seen["context"].payload["text"]
    speech = seen["speech"].payload
    assert speech["kind"] == "result" and speech["work_id"] == publication_work_id(Delivery.SPEAK,
                                                                                   speak["announcement_id"])
    assert context[CONTEXT_BRIEFING_KEY].startswith(STANDING_HEADER) and "14 h 30" in context[CONTEXT_BRIEFING_KEY]
    (batch,) = symphonia.observation_batches
    (observation,) = batch["observations"]
    assert observation["text"] == "Le Chief a terminé." and observation["text_basis"] == "confirmed"
    assert observation["announcement_id"] == speak["announcement_id"] and observation["candidate_id"] == "cand-report"
    assert len(dispatches(symphonia)) == 1, "only the person's own turn went to the PA"


async def test_continuous_brain_takes_a_briefing_as_context_without_a_response():
    """Retour arrière `continuous_brain` (Realtime) : le briefing est un message de contexte SANS `response.create` —
    à l'inverse de `send_context`, qui ferait parler le modèle."""

    from jarvis.domain.voice_frontend import VoiceStopReason
    from jarvis.runtime.realtime_frontend_session import RealtimeFrontendSession
    from tests.unit.test_realtime_frontend_adapter import operation, started

    frontend, wire = await started()
    facade = RealtimeFrontendSession(frontend, "session")
    before = len(wire.sent)
    await facade.append_briefing(QUIET_HEADER + "\n- Rendez-vous : 14 h 30.")
    sent = wire.sent[before:]
    await frontend.stop(VoiceStopReason.USER, operation=operation())

    assert [event["type"] for event in sent] == ["conversation.item.create"]
    assert sent[0]["item"]["content"][0]["text"].endswith("14 h 30.")


# ---------------------------------------------------------------------- points d'étape de Symphonia (S12, Slice 11 Symphonia)


def _with_turn(item: dict, turn: str) -> dict:
    item["publication"]["source_refs"] = [{"kind": "home_turn", "ref": turn}]
    return item


def test_a_progress_candidate_is_said_with_the_progress_frame_and_keeps_its_announcement() -> None:
    from jarvis.domain.speech_bridge import (
        LIVE_PROGRESS_FRAME, LIVE_SPEAK_FRAME, is_progress_work_id, live_commentary, parse_progress_candidate,
        parse_progress_publication_work_id,
    )

    assert parse_progress_candidate("progress:turn_9a42:3") == ("turn_9a42", 3) and parse_progress_candidate("cand-1") is None
    inbox = PublicationInbox()
    item = _with_turn(wire("progress:turn_9a42:3", "speak", ("Je lis votre agenda.",), announcement_id="mann_" + "7" * 32), "turn_9a42")
    inbox.receive(SpeechAnnouncement.from_payload(item), FIXTURE_NOW)
    plain = wire("cand-plain", "speak", ("Voici le résultat.",), announcement_id="mann_" + "8" * 32)
    inbox.receive(SpeechAnnouncement.from_payload(plain), FIXTURE_NOW)
    progress, result = inbox.take(FIXTURE_NOW, include_spoken=True)[0]
    assert progress.progress_turn == "turn_9a42" and progress.turn_id == "turn_9a42" and result.progress_turn is None
    assert is_progress_work_id(progress.work_id) and parse_progress_publication_work_id(progress.work_id) == progress.announcement_id
    assert parse_publication_work_id(progress.work_id) is None
    assert live_commentary(progress.work_id, "Je lis votre agenda.") == LIVE_PROGRESS_FRAME + "Je lis votre agenda."
    assert live_commentary(result.work_id, "Voici.").startswith(LIVE_SPEAK_FRAME)


def test_what_voice_said_as_a_published_progress_goes_back_with_its_publication() -> None:
    from jarvis.domain.speech_bridge import progress_publication_work_id

    spoken: list[str] = []
    feed = SpeechObservationFeed(session_id=lambda: MAESTRO, enabled=lambda: True,
                                 candidate_of=lambda aid: "progress:turn_1:2" if aid == AID else None,
                                 on_confirmed_spoken=spoken.append, clock=lambda: datetime(2026, 12, 9, 9, 0, tzinfo=timezone.utc))
    feed.observe("conv", _snapshot(speeches=(_speech("s-progress", confirmed="Je lis votre agenda.",
                                                      work_id=progress_publication_work_id(AID)),)))
    (item,) = feed.take_batch()
    assert item.announcement_id == AID and item.candidate_id == "progress:turn_1:2" and spoken == ["progress:turn_1:2"]


async def test_a_progress_is_never_spoken_only_the_results_are(symphonia, tmp_path):
    """S13 (retour du Human, 17/12/2026) : la personne n'a pas besoin d'entendre comment le travail avance. Un point d'étape
    (`progress:<tour>:<n>`) n'est plus remis à la parole de Core ; il est tracé `progress.not_spoken`. Un résultat l'est toujours."""

    backend, journal = backend_for(symphonia, tmp_path)
    try:
        await connected(backend)

        def publish(cid, turn, text, ann):
            symphonia.queue_publication(**_split(_with_turn(wire(cid, "speak", (text,), announcement_id=ann), turn)))

        publish("progress:turn_A:1", "turn_A", "Je lis votre agenda.", "mann_" + "1" * 32)
        publish("cand-result-A", "turn_A", "Votre rendez-vous est demain.", "mann_" + "2" * 32)
        publish("progress:turn_A:2", "turn_A", "Je prépare la réponse.", "mann_" + "3" * 32)
        publish("progress:turn_B:1", "turn_B", "Je cherche vos notes.", "mann_" + "4" * 32)
        await until(lambda: len(journal.of("speech.received")) == 4)
        notices = await asyncio.wait_for(backend.next_notices(), 5)
    finally:
        await backend.close()

    assert [(item["text"], item["kind"]) for item in notices] == [("Votre rendez-vous est demain.", "result")]
    assert parse_publication_work_id(notices[0]["work_id"]) is not None
    assert sorted(row["turn_id"] for row in journal.of("progress.not_spoken")) == ["turn_A", "turn_A", "turn_B"]
    assert journal.of("progress.relayed") == []


async def test_live_says_a_published_progress_with_its_frame_in_session_context() -> None:
    from jarvis.domain.speech_bridge import LIVE_PROGRESS_FRAME, progress_publication_work_id
    from jarvis.runtime.live_frontend_session import LiveFrontendSession

    frontend = FakeVoiceFrontend()
    await _ready(frontend)
    session = LiveFrontendSession(frontend, "live-session", converse_only=True)
    await session.speak(SpeechRequest(conversation_id="conv", text="Je lis votre agenda.", kind=SpeechKind.PROGRESS,
                                      correlation_id="speech:progress", work_id=progress_publication_work_id(AID)))
    assert _appends(frontend) == [(VoiceOperationKind.SPOKEN_RESULT, LIVE_PROGRESS_FRAME + "Je lis votre agenda.")]
    (call,) = [item for item in frontend.calls if item[0] is VoiceOperationKind.SPOKEN_RESULT]
    assert call[1].correlation.provider_delegation_id is None



def test_a_silent_closing_note_names_the_slots_of_every_candidate_it_supersedes_even_if_already_relayed() -> None:
    """S16c (Symphonia Slice 18) : « …N'en reparlez plus » : le `closed:<énoncé>` silencieux liste les SPEAK en attente."""
    inbox = PublicationInbox()
    for cid in ("cand-a", "cand-b"):
        inbox.receive(announcement(cid, "speak", ("Un point à dire.",), announcement_id="mann_" + cid.encode().hex().ljust(32, "0")[:32]), FIXTURE_NOW)
    relayed, _ = inbox.take(FIXTURE_NOW, include_spoken=True)  # déjà remis à Voice : plus dans la boîte
    assert {item.candidate_id for item in relayed} == {"cand-a", "cand-b"}
    inbox.receive(announcement("closed:live-1", "silent_context", ("La personne a clos ce sujet. N'en reparlez plus.",),
                               supersedes=("cand-a", "cand-b")), FIXTURE_NOW)
    (note,), _ = inbox.take(FIXTURE_NOW, include_spoken=False)
    assert note.delivery is Delivery.QUIET
    assert set(note.withdraw_slots) == {"speech:cand-a", "speech:cand-b"}


async def test_the_closing_note_reaches_core_as_quiet_context_with_the_slots_to_withdraw(symphonia, tmp_path):
    backend, journal = backend_for(symphonia, tmp_path)
    try:
        await connected(backend)
        symphonia.queue_publication(**_split(wire("cand-a", "speak", ("Un point à dire.",), announcement_id="mann_" + "a" * 32)))
        await until(lambda: len(journal.of("speech.received")) == 1)
        first = await asyncio.wait_for(backend.next_notices(), 5)  # remis à Voice
        symphonia.queue_publication(**_split(wire("closed:live-1", "silent_context", ("La personne a clos ce sujet. N'en reparlez plus.",),
                                                  supersedes=("cand-a",), announcement_id="mann_" + "b" * 32)))
        await until(lambda: len(journal.of("speech.received")) == 2)
        second = await asyncio.wait_for(backend.next_notices(), 5)
    finally:
        await backend.close()
    assert first and first[0]["supersedes_key"] == "speech:cand-a"
    (note,) = second
    assert note["channel"] == "quiet_context" and note["withdraw_slots"] == ["speech:cand-a"]
    assert "N'en reparlez plus" in note["text"]


def test_fragments_are_never_observations_but_a_short_announced_speech_still_is() -> None:
    """S16d (audit 17/12/2026) : 21 des 40 observations retenues par Speech étaient des fragments de 15 caractères ou moins."""
    feed, _ = _feed()
    fragments = [_speech("s-a", confirmed="rapide,"), _speech("s-b", confirmed="relevé")]
    user = VoiceUserRecord(VoiceCorrelation(SESSION, turn_id="turn-1"), "tr-1", 1, "Et demain", True, UserCommitSource.PROVIDER)
    assert feed.observe("conv", _snapshot(speeches=tuple(fragments), users=(user,))) == 0
    assert feed.skipped == 3 and feed.take_batch() == ()
    full = _speech("s-c", confirmed="Votre rendez-vous de demain est confirmé à neuf heures.")
    assert feed.observe("conv", _snapshot(speeches=(full,))) == 1


def test_the_same_content_heard_in_full_under_another_candidate_is_not_voiced_again_unprompted() -> None:
    """S16e (20:17:33 / 20:18:11) : « Réunion Vatinel… » publié sous deux candidats : dit, puis redit."""
    inbox = PublicationInbox()
    first = announcement("answer:live:1", "speak", ("Je n'ai pas pu relire le contenu de la réunion Vatinel.",), announcement_id="mann_" + "1" * 32)
    inbox.receive(first, FIXTURE_NOW)
    (item,), _ = inbox.take(FIXTURE_NOW, include_spoken=True)
    inbox.note_confirmed_spoken(item.candidate_id)  # entendu en entier
    duplicate = announcement("answer:live:2", "speak", ("Je n'ai pas pu relire le contenu de la réunion Vatinel.",), announcement_id="mann_" + "2" * 32)
    receipt = inbox.receive(duplicate, FIXTURE_NOW)
    assert receipt.outcome == "already_spoken" and inbox.take(FIXTURE_NOW, include_spoken=True) == ([], [])
    # un contenu différent, lui, passe
    other = announcement("answer:live:3", "speak", ("Le rendez-vous de demain est à neuf heures.",), announcement_id="mann_" + "3" * 32)
    assert inbox.receive(other, FIXTURE_NOW).outcome == "queued"
