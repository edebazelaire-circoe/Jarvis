"""Trace locale des échanges Duplex (Q3, `jarvis/runtime/live_exchange_trace.py`) : qui a répondu, avec ou sans PA."""

from __future__ import annotations

from jarvis.runtime.live_exchange_trace import MAX_TRACE_CHARS, LiveExchangeTrace


class Journal:
    def __init__(self) -> None:
        self.rows: list[tuple[str, str, dict]] = []

    def emit(self, kind, message, *, level="info", data=None):  # noqa: ANN001
        self.rows.append((kind, level, dict(data or {})))

    def kinds(self) -> list[str]:
        return [row[2]["kind"] for row in self.rows if row[0] == "voice.live.exchange"]


def trace(journal: Journal | None = None) -> tuple[LiveExchangeTrace, list[int]]:
    clock = [0]

    def now() -> int:
        clock[0] += 10_000_000  # 10 ms par lecture
        return clock[0]

    return LiveExchangeTrace(lambda: journal, lambda: {"session_id": "s", "conversation_id": "c"}, clock_ns=now), clock


def test_each_kind_is_classified_conservatively():
    journal = Journal()
    exchanges, _ = trace(journal)
    exchanges.user_delta("Salut.")
    exchanges.model_delta("Salut !")
    exchanges.model_audio()
    exchanges.user_delta("Quelle heure est-il ?")  # → reflex clos
    exchanges.delegation("d1")
    exchanges.model_delta("Je demande.")
    exchanges.commentary()  # → delegated clos ; la réponse du PA ouvre un échange relayé
    exchanges.model_delta("Il est neuf heures.")
    exchanges.user_delta("Hmm.")  # → relayed clos
    exchanges.close("session_closed")  # → unanswered
    exchanges.model_delta("Au fait, il pleut.")  # le modèle parle seul
    exchanges.close("session_closed")  # → spontaneous
    assert journal.kinds() == ["reflex", "delegated", "relayed", "unanswered", "spontaneous"]
    reflex, delegated, relayed, *_ = (row[2] for row in journal.rows if row[0] == "voice.live.exchange")
    assert reflex["answered_without_delegation"] is True and reflex["reflex_count"] == 1
    assert reflex["response_ms"] == 10 and reflex["first_audio_ms"] is not None
    assert delegated["delegation_ids"] == ["d1"] and delegated["answered_without_delegation"] is False
    assert relayed["commentary_appends"] == 1 and relayed["answered_without_delegation"] is False
    assert exchanges.reflex_count == 2  # reflex + spontaneous : les deux réponses que personne n'a déléguées


def test_texts_are_bounded_and_nothing_empty_is_traced():
    journal = Journal()
    exchanges, _ = trace(journal)
    assert exchanges.close("session_closed") is None
    exchanges.user_delta("x" * (MAX_TRACE_CHARS + 50))
    exchanges.model_delta("ok")
    record = exchanges.close("session_closed")
    assert len(record["user_text"]) == MAX_TRACE_CHARS and record["user_chars"] == MAX_TRACE_CHARS + 50


def test_a_broken_journal_never_breaks_the_voice():
    class Broken:
        def emit(self, *args, **kwargs):
            raise OSError("disk full")

    exchanges, _ = trace(Broken())  # type: ignore[arg-type]
    exchanges.user_delta("Bonjour.")
    exchanges.model_delta("Bonjour !")
    assert exchanges.close("session_closed")["kind"] == "reflex"


def _first_audio_rows(journal: Journal) -> list[dict]:
    return [row[2] for row in journal.rows if row[0] == "voice.live.turn_first_audio"]


def test_the_end_of_the_turn_to_first_audio_is_traced_for_chit_chat():
    """S4 : le repère du « premier mot < 1,5 s » est la fin de parole du fournisseur, pas un fragment de transcription."""
    journal = Journal()
    exchanges, clock = trace(journal)
    exchanges.user_delta("Tu vas bien ?")
    exchanges.speech_stopped()
    clock[0] += 700_000_000
    exchanges.model_audio()
    exchanges.model_audio()  # un seul événement par fin de parole
    (row,) = _first_audio_rows(journal)
    assert row["kind"] == "chit_chat" and row["delegated"] is False
    assert 700 <= row["speech_end_to_first_audio_ms"] <= 730 and row["session_id"] == "s"


def test_a_delegation_or_a_relayed_answer_is_not_chit_chat_and_unprompted_audio_is_not_traced():
    journal = Journal()
    exchanges, _ = trace(journal)
    exchanges.model_audio()  # ouverture de séance : aucune fin de parole
    exchanges.speech_stopped()
    exchanges.delegation("d1")
    exchanges.model_audio()
    exchanges.speech_stopped()
    exchanges.commentary()
    exchanges.model_audio()
    exchanges.speech_stopped()
    exchanges.speech_started()  # la personne reprend : cette fin de parole est annulée
    exchanges.model_audio()
    assert [row["kind"] for row in _first_audio_rows(journal)] == ["delegated", "relayed"]


def _rows(journal: Journal, kind: str) -> list[dict]:
    return [row[2] for row in journal.rows if row[0] == kind]


def test_the_persons_whole_turn_is_reassembled_from_fragments_and_traced():
    """S9 : `voice.live.user_turn` porte la parole entière de la personne, jamais seulement le dernier fragment."""
    journal = Journal()
    exchanges, clock = trace(journal)
    exchanges.speech_started()
    for fragment in ("Euh ", "fais-moi ", "un topo ", "sur le projet."):
        exchanges.user_delta(fragment)
    clock[0] += 2_000_000_000
    exchanges.speech_stopped()
    exchanges.delegation("d1")
    (turn,) = _rows(journal, "voice.live.user_turn")
    assert turn["text"] == "Euh fais-moi un topo sur le projet." and turn["fragments"] == 4
    assert turn["flush_reason"] == "delegation" and turn["speech_ms"] >= 2000 and turn["turn_index"] == 1
    assert turn["model_audio_age_ms_at_start"] is None  # the voice had never spoken: not a barge-in


def test_a_turn_started_while_the_voice_speaks_records_how_recently_it_spoke():
    journal = Journal()
    exchanges, clock = trace(journal)
    exchanges.model_audio()
    clock[0] += 120_000_000
    exchanges.speech_started()  # the person cuts in 120 ms after the voice's last audio
    exchanges.user_delta("Attends")
    exchanges.speech_stopped()
    exchanges.close("session_closed")
    (turn,) = _rows(journal, "voice.live.user_turn")
    assert 120 <= turn["model_audio_age_ms_at_start"] <= 150 and turn["flush_reason"] == "session_closed"


def test_a_turn_with_no_output_is_traced_when_the_person_comes_back_or_the_session_closes():
    journal = Journal()
    exchanges, clock = trace(journal)
    exchanges.speech_started()
    exchanges.user_delta("Tu m'entends ?")
    exchanges.speech_stopped()
    clock[0] += 4_000_000_000
    exchanges.speech_started()  # four silent seconds later the person repeats
    (row,) = _rows(journal, "voice.live.turn_no_response")
    assert row["reason"] == "person_resumed" and row["waited_ms"] >= 4000 and row["pending_user_chars"] == len("Tu m'entends ?")
    exchanges.user_delta("Allô ?")
    exchanges.speech_stopped()
    exchanges.close("session_closed")
    assert [r["reason"] for r in _rows(journal, "voice.live.turn_no_response")] == ["person_resumed", "session_closed"]


def test_a_short_pause_or_a_delegated_turn_is_not_a_missing_response():
    journal = Journal()
    exchanges, clock = trace(journal)
    exchanges.speech_started()
    exchanges.speech_stopped()
    clock[0] += 500_000_000
    exchanges.speech_started()  # a thinking pause, then more words
    exchanges.speech_stopped()
    exchanges.delegation("d1")  # the PA owns the answer
    exchanges.close("session_closed")
    assert _rows(journal, "voice.live.turn_no_response") == []


def test_without_a_provider_vad_the_last_transcribed_word_is_the_end_of_the_turn():
    """S8 : le fil GPT-Live n'annonce ni début ni fin de parole ; 0 `turn_first_audio` en séance réelle (16/12/2026)."""
    journal = Journal()
    exchanges, clock = trace(journal)
    exchanges.model_audio()  # ouverture de séance : aucune parole de la personne encore
    exchanges.user_delta("Tu vas")
    clock[0] += 200_000_000
    exchanges.user_delta(" bien ?")
    clock[0] += 900_000_000
    exchanges.model_audio()
    (row,) = _first_audio_rows(journal)
    assert row["kind"] == "chit_chat" and row["end_source"] == "last_user_transcript"
    assert 900 <= row["speech_end_to_first_audio_ms"] <= 930


def test_a_delegation_after_the_last_word_makes_the_turn_a_delegated_one_without_a_provider_vad():
    journal = Journal()
    exchanges, _ = trace(journal)
    exchanges.user_delta("Quelle note ?")
    exchanges.delegation("d1")
    exchanges.model_audio()
    assert [row["kind"] for row in _first_audio_rows(journal)] == ["delegated"]


def test_a_provider_vad_once_seen_stays_the_authority():
    journal = Journal()
    exchanges, clock = trace(journal)
    exchanges.speech_stopped()
    clock[0] += 100_000_000
    exchanges.user_delta("tard")  # un transcript qui traîne ne déplace pas la fin annoncée par le fournisseur
    clock[0] += 100_000_000
    exchanges.model_audio()
    (row,) = _first_audio_rows(journal)
    assert row["end_source"] == "provider_vad" and 200 <= row["speech_end_to_first_audio_ms"] <= 230


def test_a_turn_handed_to_both_brains_is_not_a_missing_response_when_the_voice_stays_quiet():
    """S12 : la voix ne répond pas à chaque tour (le PA et Speech le font) ; `utterance_sent` suffit à ne pas le tracer comme perdu."""
    silent, quiet = Journal(), Journal()
    for journal, sent in ((silent, False), (quiet, True)):
        exchanges, clock = trace(journal)
        exchanges.user_delta("Crée un dossier Factures.")
        exchanges.speech_stopped()
        if sent:
            exchanges.utterance_sent()
        clock[0] += 3_000_000_000  # three silent seconds, then the session closes
        exchanges.close("session_closed")
    assert [row for row in silent.rows if row[0] == "voice.live.turn_no_response"], "without the hand-over the same silence is a lost turn"
    assert not [row for row in quiet.rows if row[0] == "voice.live.turn_no_response"]

