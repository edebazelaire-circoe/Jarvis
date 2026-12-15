"""F4 (maestro-fluid-conversation S4) : ce que la personne ajoute pendant un tour du PA n'est jamais perdu."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from jarvis.adapters.symphonia_followups import TurnFollowUps, merge_followup_text
from jarvis.domain.v2 import BrainRunStatus, BrainTurnInput
from tests.fakes.fake_symphonia import TurnScript
from tests.unit.test_symphonia_brain_backend import (
    STATE, RecordingSink, a_turn, backend_for, connected, dispatches, symphonia, until,  # noqa: F401 - fixture
)


def turn(text: str, correlation_id: str, conversation_id: str = "conv-1") -> BrainTurnInput:
    return BrainTurnInput(conversation_id=conversation_id, text=text, correlation_id=correlation_id)


async def test_the_queue_serialises_a_conversation_and_merges_what_waits_in_order():
    queue = TurnFollowUps()
    head, one, two = turn("Ouvre mon agenda", "a"), turn("et demain aussi", "b"), turn("sans les réunions", "c")
    assert queue.begin(head) and not queue.begin(one)
    other = turn("autre conversation", "z", "conv-2")
    assert queue.begin(other), "deux conversations ne s'attendent jamais"
    first = asyncio.ensure_future(queue.park(one))
    second = asyncio.ensure_future(queue.park(two))
    await asyncio.sleep(0)
    assert queue.waiting_count("conv-1") == 2 and not first.done()
    queue.release("conv-1", "a")
    verdict, merged = await first
    assert verdict == "run" and merged.correlation_id == "b"
    assert merged.text == "et demain aussi\nsans les réunions"
    assert await second == ("merged", "b")
    assert queue.active_correlation("conv-1") == "b", "le tour fusionné devient le tour de tête"
    queue.release("conv-1", "b")
    assert queue.active_correlation("conv-1") is None and queue.begin(turn("suite", "d"))


async def test_a_single_waiting_turn_runs_unchanged_and_a_cancelled_one_leaves_the_queue():
    queue = TurnFollowUps()
    queue.begin(turn("x", "a"))
    only = turn("ajoute une étape", "b")
    parked = asyncio.ensure_future(queue.park(only))
    cancelled = asyncio.ensure_future(queue.park(turn("annulé", "c")))
    await asyncio.sleep(0)
    cancelled.cancel()
    await asyncio.sleep(0)
    assert queue.waiting_count("conv-1") == 1
    queue.release("conv-1", "a")
    verdict, merged = await parked
    assert verdict == "run" and merged is only
    assert merge_followup_text([only, SimpleNamespace(text="  "), turn("puis ferme", "e")]) == "ajoute une étape\npuis ferme"


async def test_a_release_by_another_correlation_changes_nothing():
    queue = TurnFollowUps()
    queue.begin(turn("x", "a"))
    queue.release("conv-1", "not-the-head")
    assert queue.active_correlation("conv-1") == "a"


async def test_words_added_during_a_pa_turn_reach_the_pa_as_the_next_turn(symphonia, tmp_path):
    """Bout à bout : le second tour n'est PAS envoyé pendant le premier (le Home le refuserait), il part derrière lui."""
    symphonia.default_script = TurnScript(delay_s=0.5)
    backend, journal = backend_for(symphonia, tmp_path)
    try:
        await connected(backend)
        head = asyncio.ensure_future(backend.run_turn(a_turn("Ouvre mon agenda", "corr-1"), STATE, RecordingSink()))
        await until(lambda: len(dispatches(symphonia)) == 1)
        sinks = [RecordingSink(), RecordingSink()]
        late = [asyncio.ensure_future(backend.run_turn(a_turn("et demain", "corr-2"), STATE, sinks[0])),
                asyncio.ensure_future(backend.run_turn(a_turn("sans les réunions", "corr-3"), STATE, sinks[1]))]
        await until(lambda: len(journal.of("followup_queued")) == 2)
        assert len(dispatches(symphonia)) == 1, "rien ne part tant que le tour de tête tourne"
        results = [await asyncio.wait_for(task, 6) for task in (head, *late)]
    finally:
        await backend.close()
    assert all(result.status is BrainRunStatus.COMPLETED for result in results)
    sent = dispatches(symphonia)
    assert [item["body"]["message"] for item in sent] == ["Ouvre mon agenda", "et demain\nsans les réunions"]
    assert sent[1]["body"]["client_request_id"] == "jarvis:corr-2"
    assert journal.of("followup_started") and journal.of("followup_merged")[0]["into_correlation_id"] == "corr-2"
    assert sinks[1].kinds() == [], "le tour fusionné ne parle pas deux fois"
    assert "speech" in sinks[0].kinds(), "la réponse du tour fusionné est dite par son chef de file"
