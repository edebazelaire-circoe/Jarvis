"""Tours de parole de la voix vers Symphonia, côté Core (maestro-fluid-conversation, Slice 12) : le corps du contrat, la boîte
d'envoi bornée (même id rejoué, jamais un `4xx`), et l'envoi réel contre le faux Symphonia."""

from __future__ import annotations

import asyncio
import re

import pytest

from jarvis.adapters.symphonia_utterances import SendOutcome, UtteranceOutbox
from jarvis.domain.symphonia_assistant import (
    MAX_UTTERANCE_UTF8, UtteranceAck, UtteranceRequest, WireError, utterance_id,
)
from tests.unit.test_symphonia_brain_backend import TIMINGS, backend_for, connected, symphonia, until  # noqa: F401

__all__ = ["symphonia"]

BODY = {"utterance_id": "live:S:1", "text": "Bonjour Maestro.", "started_at": "2026-12-16T11:31:02.120Z",
        "ended_at": "2026-12-16T11:31:05.870Z", "end_reason": "quiet"}


class Journal:
    def __init__(self) -> None:
        self.rows: list[tuple[str, str, dict]] = []

    def emit(self, kind: str, message: str, *, level: str = "info", data=None) -> None:  # noqa: ANN001
        self.rows.append((kind, level, dict(data or {})))

    def of(self, kind: str) -> list[dict]:
        return [data for row_kind, _level, data in self.rows if row_kind == kind]


# ---------------------------------------------------------------------- le corps du contrat


def test_the_utterance_body_round_trips_exactly_the_contract_fields():
    request = UtteranceRequest.from_payload(BODY)
    assert request.to_payload() == BODY and utterance_id("S", 1) == "live:S:1"


@pytest.mark.parametrize("change, code", [
    ({"text": ""}, "utterance_text_empty"), ({"text": "   "}, "utterance_text_empty"),
    ({"text": "é" * (MAX_UTTERANCE_UTF8 // 2 + 1)}, "utterance_too_long"),
    ({"end_reason": "silence"}, "utterance_end_reason"), ({"utterance_id": ""}, "maestro_wire_invalid"),
    ({"utterance_id": "x" * 129}, "maestro_wire_invalid"), ({"started_at": "yesterday"}, "maestro_wire_invalid"),
])
def test_an_invalid_utterance_is_refused_before_anything_leaves(change, code):
    with pytest.raises(WireError) as refused:
        UtteranceRequest.from_payload({**BODY, **change})
    assert refused.value.code == code


def test_the_body_has_exactly_the_contract_fields():
    with pytest.raises(WireError):
        UtteranceRequest.from_payload({**BODY, "extra": 1})
    with pytest.raises(WireError):
        UtteranceRequest.from_payload({key: value for key, value in BODY.items() if key != "end_reason"})
    assert UtteranceRequest.from_payload({**BODY, "text": "é" * (MAX_UTTERANCE_UTF8 // 2)})  # exactly at the bound


def test_the_acknowledgement_must_echo_the_id_and_is_read_leniently():
    ack = UtteranceAck.from_payload({"utterance_id": "live:S:1", "replayed": True, "task": "replayed", "speech": "grouped", "more": 1},
                                    expected_id="live:S:1")
    assert (ack.replayed, ack.task, ack.speech) == (True, "replayed", "grouped")
    with pytest.raises(WireError):
        UtteranceAck.from_payload({"replayed": False}, expected_id="live:S:1")


# ---------------------------------------------------------------------- la boîte d'envoi


def request(number: int = 1, text: str = "Bonjour.") -> UtteranceRequest:
    return UtteranceRequest.from_payload({**BODY, "utterance_id": f"live:S:{number}", "text": text})


async def test_the_outbox_sends_in_order_one_at_a_time_and_ignores_a_replayed_id():
    journal, seen = Journal(), []

    async def send(item):
        seen.append(item.utterance_id)
        return SendOutcome("ack", ack=UtteranceAck(item.utterance_id, task="started", speech="woken"))

    outbox = UtteranceOutbox(send, emit=journal.emit)
    assert outbox.submit(request(1)) == "queued" and outbox.submit(request(2)) == "queued"
    assert outbox.submit(request(1)) == "replayed", "the same id again is a replay, never a second turn"
    await outbox.drain(2.0)
    await outbox.close()
    assert seen == ["live:S:1", "live:S:2"]
    assert [row["utterance_id"] for row in journal.of("utterance.sent")] == seen
    assert journal.of("utterance.sent")[0]["task"] == "started" and journal.of("utterance.replayed")


async def test_a_transport_blip_loses_nothing_and_replays_the_same_id():
    journal, calls = Journal(), []

    async def send(item):
        calls.append(item.utterance_id)
        return SendOutcome("ack", ack=UtteranceAck(item.utterance_id)) if len(calls) >= 3 else SendOutcome("retry", code="symphonia_transport_failed")

    outbox = UtteranceOutbox(send, emit=journal.emit, retry_delays_s=(0.005,))
    outbox.submit(request(1))
    await outbox.drain(3.0)
    await outbox.close()
    assert calls == ["live:S:1"] * 3 and len(journal.of("utterance.retry")) == 2 and journal.of("utterance.sent")[0]["attempt"] == 3


async def test_a_4xx_refusal_is_never_replayed_and_the_next_turn_still_goes():
    journal, calls = Journal(), []

    async def send(item):
        calls.append(item.utterance_id)
        return (SendOutcome("refused", code="maestro_session_closed", status=409) if item.utterance_id == "live:S:1"
                else SendOutcome("ack", ack=UtteranceAck(item.utterance_id)))

    outbox = UtteranceOutbox(send, emit=journal.emit, retry_delays_s=(0.005,))
    outbox.submit(request(1))
    outbox.submit(request(2))
    await outbox.drain(2.0)
    await outbox.close()
    assert calls == ["live:S:1", "live:S:2"] and journal.of("utterance.refused")[0]["status"] == 409


async def test_the_outbox_is_bounded_oldest_first_and_traces_what_it_drops():
    journal, gate, seen = Journal(), asyncio.Event(), []

    async def send(item):
        seen.append(item.utterance_id)
        await gate.wait()
        return SendOutcome("ack", ack=UtteranceAck(item.utterance_id))

    outbox = UtteranceOutbox(send, emit=journal.emit, max_pending=2)
    for number in range(1, 5):
        outbox.submit(request(number))
        await asyncio.sleep(0)
    gate.set()
    await outbox.drain(2.0)
    await outbox.close()
    dropped = journal.of("utterance.dropped")
    assert dropped and dropped[0]["reason"] == "queue_full"
    assert seen[0] == "live:S:1" and seen[-1] == "live:S:4", "the turn being sent stays, the oldest WAITING one is the one dropped"
    assert "live:S:2" not in seen and dropped[0]["utterance_id"] == "live:S:2"


async def test_a_turn_that_symphonia_never_takes_is_dropped_after_its_age_and_traced():
    journal = Journal()

    async def send(item):
        return SendOutcome("retry", code="symphonia_unreachable")

    outbox = UtteranceOutbox(send, emit=journal.emit, retry_delays_s=(0.005,), max_age_s=0.05)
    outbox.submit(request(1))
    await until(lambda: journal.of("utterance.dropped"))
    await outbox.close()
    assert journal.of("utterance.dropped")[0]["reason"] == "too_old"


# ---------------------------------------------------------------------- contre le faux Symphonia


async def test_the_backend_hands_the_turn_to_symphonia_and_stops_sending_user_heard(symphonia, tmp_path):  # noqa: F811
    backend, journal = backend_for(symphonia, tmp_path)
    try:
        await connected(backend)
        assert backend.connection.speech_feed._user_heard() is True
        answer = backend.submit_utterance(request(1, "Crée un dossier Factures."))
        assert answer["status"] == "queued" and backend.submit_utterance(request(1))["status"] == "replayed"
        await until(lambda: symphonia.utterances)
        assert backend.connection.speech_feed._user_heard() is False, "Symphonia records the person's words from the utterance"
    finally:
        await backend.close()
    [body] = symphonia.utterances
    assert body == {**BODY, "utterance_id": "live:S:1", "text": "Crée un dossier Factures."}
    [posted] = [item for item in symphonia.requests if item["path"].endswith("/utterances")]
    assert posted["protocol"] == "1" and posted["cookie"], "same protocol header and session cookie as the other routes"
    assert re.fullmatch(r"/api/maestro/sessions/[^/]+/utterances", posted["path"])
    assert journal.of("utterance.sent")[0]["utterance_id"] == "live:S:1"


async def test_a_lost_answer_replays_the_same_id_and_a_refusal_is_not_replayed(symphonia, tmp_path):  # noqa: F811
    symphonia.drop_utterance_responses = 1
    backend, journal = backend_for(symphonia, tmp_path)
    try:
        await connected(backend)
        backend.connection.utterances._delays = (0.01,)
        backend.submit_utterance(request(1))
        await until(lambda: journal.of("utterance.sent"))
        assert symphonia.utterance_posts == 2 and len(symphonia.utterances) == 1
        assert journal.of("utterance.sent")[0]["replayed"] is True, "Symphonia saw the same id again and said so"
        symphonia.utterance_refusals = [(400, "utterance_invalid")]
        backend.submit_utterance(request(2))
        await until(lambda: journal.of("utterance.refused"))
        await asyncio.sleep(0.1)
        assert symphonia.utterance_posts == 3
    finally:
        await backend.close()


async def test_a_session_to_register_again_is_retried_with_the_new_session(symphonia, tmp_path):  # noqa: F811
    backend, journal = backend_for(symphonia, tmp_path)
    try:
        await connected(backend)
        backend.connection.utterances._delays = (0.01,)
        symphonia.utterance_refusals = [(404, "maestro_session_not_found")]
        backend.submit_utterance(request(1))
        await until(lambda: symphonia.utterances, timeout=10.0)
    finally:
        await backend.close()
    assert [item["utterance_id"] for item in symphonia.utterances] == ["live:S:1"]
    assert journal.of("utterance.retry")
