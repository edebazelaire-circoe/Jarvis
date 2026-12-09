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
    reflex, delegated, relayed, *_ = (row[2] for row in journal.rows)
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
