"""`LiveUtteranceSender` (maestro-fluid-conversation, Slice 12) : la fin d'un tour de parole sans VAD ni transcription finale, et
l'envoi ordonné, rejoué avec le même identifiant, jamais pour un tour vide."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest

from jarvis.protocol.client import CoreProtocolError
from jarvis.runtime.live_utterances import (
    END_OF_TURN_QUIET_S, MAX_TURN_DELTAS, VOICE_ANSWER_MIN_GAP_S, LiveUtteranceSender,
)

QUIET = 0.05


class Journal:
    def __init__(self) -> None:
        self.rows: list[tuple[str, str, dict]] = []

    def emit(self, kind: str, message: str, *, level: str = "info", data=None) -> None:  # noqa: ANN001
        self.rows.append((kind, level, dict(data or {})))

    def of(self, kind: str) -> list[dict]:
        return [data for row_kind, _level, data in self.rows if row_kind == kind]


class Core:
    def __init__(self, failures=()) -> None:  # noqa: ANN001
        self.sent: list[dict] = []
        self.attempts = 0
        self.failures = list(failures)
        self.gate: asyncio.Event | None = None

    async def submit(self, **fields):
        self.attempts += 1
        if self.gate is not None:
            await self.gate.wait()
        if self.failures:
            raise self.failures.pop(0)
        self.sent.append(fields)
        return {"status": "queued"}


class Clock:
    """Horloge monotone et murale pilotées par le test (le silence réel reste celui de `call_later`)."""

    def __init__(self) -> None:
        self.ns = 0

    def __call__(self) -> int:
        return self.ns

    def advance(self, seconds: float) -> None:
        self.ns += int(seconds * 1e9)

    def wall(self) -> datetime:
        return datetime(2026, 12, 16, 11, 31, 2, tzinfo=timezone.utc) + (datetime.fromtimestamp(self.ns / 1e9, timezone.utc)
                                                                         - datetime.fromtimestamp(0, timezone.utc))


def make(core: Core | None = None, **options):  # noqa: ANN003
    core = core or Core()
    journal, clock = Journal(), Clock()
    sender = LiveUtteranceSender("S", submit=core.submit, journal_of=lambda: journal, ids=lambda: {"session_id": "S"},
                                 quiet_s=options.pop("quiet_s", QUIET), retry_delays_s=options.pop("retry_delays_s", (0.01, 0.01, 0.01)),
                                 clock_ns=clock, wall_clock=clock.wall, **options)
    return sender, core, journal, clock


async def until(predicate, timeout: float = 3.0) -> None:  # noqa: ANN001
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.005)


def test_the_starting_quiet_is_one_point_two_seconds_and_a_constant():
    assert END_OF_TURN_QUIET_S == 1.2 and 0 < VOICE_ANSWER_MIN_GAP_S < END_OF_TURN_QUIET_S


async def test_a_turn_is_cut_after_the_quiet_and_sent_once_verbatim():
    sender, core, journal, clock = make()
    for word in ("Crée ", "un ", "dossier ", "Factures."):
        sender.note_words(word)
        clock.advance(0.2)
    await until(lambda: core.sent)
    await asyncio.sleep(QUIET * 3)
    [sent] = core.sent
    assert sent["text"] == "Crée un dossier Factures." and sent["end_reason"] == "quiet" and sent["utterance_id"] == "live:S:1"
    assert sent["started_at"].endswith("Z") and sent["ended_at"].endswith("Z") and sent["started_at"] <= sent["ended_at"]
    [trace] = journal.of("voice.live.utterance_sent")
    assert trace["chars"] == len(sent["text"]) and trace["outcome"] == "accepted" and trace["attempts"] == 1
    assert isinstance(trace["send_ms"], int) and trace["end_reason"] == "quiet"


async def test_each_word_rearms_the_quiet_so_a_pause_inside_a_sentence_does_not_cut_it():
    # Marge x10 (quiet 0,5 s, pauses 0,05 s) : à 0,12 s / 0,06 s, un réveil retardé de 60 ms (minuteur Windows de 15,6 ms, machine
    # chargée) laissait le silence s'écouler au milieu de la phrase.
    sender, core, _journal, _clock = make(quiet_s=0.5)
    for word in ("Alors ", "voilà ", "ma ", "demande."):
        sender.note_words(word)
        await asyncio.sleep(0.05)  # much shorter than the quiet: the turn goes on
    assert core.sent == []
    await until(lambda: core.sent)
    assert core.sent[0]["text"] == "Alors voilà ma demande."


async def test_the_voice_answering_after_a_real_pause_closes_the_turn_at_once():
    sender, core, journal, clock = make(quiet_s=30.0)
    sender.note_words("Bonjour Maestro.")
    clock.advance(0.5)
    sender.voice_started()
    await until(lambda: core.sent)
    assert core.sent[0]["end_reason"] == "voice_answered"
    assert journal.of("voice.live.utterance_sent")[0]["quiet_ms"] == 500


async def test_the_tail_of_an_answer_the_person_just_cut_does_not_close_the_new_turn():
    sender, core, _journal, clock = make(quiet_s=30.0)
    sender.note_words("Attends,")
    clock.advance(VOICE_ANSWER_MIN_GAP_S / 3)
    sender.voice_started()  # the old answer's tail, right after the first word
    sender.voice_started(suppressed=True)  # or playback fenced by a barge-in
    clock.advance(1.0)
    sender.voice_started(suppressed=True)
    await asyncio.sleep(0.05)
    assert core.sent == [] and sender.has_words()


async def test_words_after_the_cut_start_the_next_utterance_even_while_the_first_is_being_sent():
    core = Core()
    core.gate = asyncio.Event()
    sender, core, _journal, _clock = make(core)
    sender.note_words("Premier tour.")
    await until(lambda: core.attempts == 1)  # cut, send held back
    sender.note_words("Deuxième tour.")
    await until(lambda: len(sender._queue) == 2)
    core.gate.set()
    await until(lambda: len(core.sent) == 2)
    assert [item["text"] for item in core.sent] == ["Premier tour.", "Deuxième tour."]
    assert [item["utterance_id"] for item in core.sent] == ["live:S:1", "live:S:2"]


async def test_nothing_is_sent_for_an_empty_turn_and_blank_fragments_never_start_one():
    sender, core, journal, _clock = make()
    sender.note_words("")
    sender.note_words("   ")
    sender.note_words("\n")
    assert not sender.has_words() and sender.cut("quiet") is False
    await sender.close()
    assert core.attempts == 0 and journal.rows == []


async def test_closing_the_session_sends_the_pending_turn_and_waits_for_it():
    sender, core, _journal, _clock = make(quiet_s=30.0)
    sender.note_words("Note pour demain.")
    await sender.close()
    assert [(item["text"], item["end_reason"]) for item in core.sent] == [("Note pour demain.", "session_closed")]
    sender.note_words("trop tard")  # a closed sender accepts nothing
    assert not sender.has_words()


async def test_a_transport_failure_replays_the_same_id_and_succeeds():
    sender, core, journal, _clock = make(Core(failures=[ConnectionResetError("lost"), TimeoutError()]))
    sender.note_words("Bonjour.")
    await until(lambda: core.sent)
    assert core.attempts == 3 and [item["utterance_id"] for item in core.sent] == ["live:S:1"]
    assert journal.of("voice.live.utterance_sent")[0]["attempts"] == 3


async def test_a_server_error_is_retried_but_a_4xx_never_is():
    sender, core, journal, _clock = make(Core(failures=[CoreProtocolError(503, "core_stopping", "stopping")]))
    sender.note_words("Un.")
    await until(lambda: core.sent)
    assert core.attempts == 2

    refusing = Core(failures=[CoreProtocolError(400, "utterance_text_empty", "refused")] * 5)
    sender, core, journal, _clock = make(refusing)
    sender.note_words("Deux.")
    await until(lambda: journal.of("voice.live.utterance_failed"))
    assert refusing.attempts == 1, "a 4xx is never replayed"
    [failed] = journal.of("voice.live.utterance_failed")
    assert failed["retryable"] is False and failed["http_status"] == 400 and failed["utterance_id"] == "live:S:1"


async def test_a_turn_that_cannot_go_after_all_the_attempts_is_traced_and_the_next_one_still_goes():
    core = Core(failures=[OSError("down")] * 4)
    sender, core, journal, _clock = make(core, retry_delays_s=(0.005, 0.005))
    sender.note_words("Perdu ?")
    await until(lambda: journal.of("voice.live.utterance_failed"))
    assert core.attempts == 3  # 1 + 2 retries
    sender.note_words("Suivant.")
    await until(lambda: core.sent)  # the 4th scripted failure hits it once, the replay goes through
    assert core.sent[0]["text"] == "Suivant." and core.sent[0]["utterance_id"] == "live:S:2"


async def test_the_turn_text_is_bounded_oldest_words_first_and_said_in_the_trace():
    sender, core, journal, _clock = make(quiet_s=30.0)
    for index in range(MAX_TURN_DELTAS + 10):
        sender.note_words(f"m{index} ")
    sender.cut("quiet")
    await until(lambda: core.sent)
    assert core.sent[0]["text"].startswith("m10 ") and core.sent[0]["text"].endswith(f"m{MAX_TURN_DELTAS + 9}")
    assert journal.of("voice.live.utterance_truncated")
