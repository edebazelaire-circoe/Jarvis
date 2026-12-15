"""Le rythme des points d'étape réels (maestro-fluid-conversation Slice 06, F5) : `jarvis/domain/progress_pacing.py`."""

from jarvis.domain.progress_pacing import ProgressPacer
from jarvis.domain.symphonia_assistant import TurnOutcome, TurnProgress, TurnStatus


def step(seq: int, label: str) -> TurnProgress:
    return TurnProgress(seq, label)


def test_nothing_before_eight_seconds_then_the_latest_known_step() -> None:
    pacer = ProgressPacer(100.0)
    assert pacer.offer(103.0, step(1, "Je lis votre agenda.")) is None
    assert pacer.offer(107.9, step(1, "Je lis votre agenda.")) is None
    said = pacer.offer(108.0, step(2, "J'ai trouvé trois cartes."))
    assert said is not None and said.label == "J'ai trouvé trois cartes.", "the latest step, the intermediate one is skipped"


def test_at_most_one_every_ten_seconds_never_stacked_and_never_twice_the_same() -> None:
    pacer = ProgressPacer(0.0)
    assert pacer.offer(8.0, step(1, "Je lis votre agenda.")) is not None
    assert pacer.offer(12.0, step(2, "Je cherche une carte.")) is None
    assert pacer.offer(17.9, step(2, "Je cherche une carte.")) is None
    assert pacer.offer(18.0, step(2, "Je cherche une carte.")) is not None
    assert pacer.offer(40.0, step(2, "Je cherche une carte.")) is None, "same step"
    assert pacer.offer(41.0, step(3, "Je cherche une carte.")) is None, "same words"
    assert pacer.offer(42.0, None) is None and pacer.said == 2


def test_a_three_tool_turn_has_at_most_two_updates_and_none_after_the_answer() -> None:
    pacer = ProgressPacer(0.0)
    said = [pacer.offer(t, step(seq, label)) for t, seq, label in (
        (3.0, 1, "Je lis votre agenda."), (9.0, 2, "J'ai trouvé trois cartes."), (14.0, 3, "Je regarde la deuxième."),
        (19.0, 3, "Je regarde la deuxième."), (25.0, 4, "Je prépare la réponse."))]
    spoken = [item.label for item in said if item]
    assert spoken == ["J'ai trouvé trois cartes.", "Je regarde la deuxième."], "first at 9 s (>= 8 s), next >= 10 s later"
    assert pacer.said == 2
    pacer.close()
    assert pacer.offer(40.0, step(9, "Trop tard.")) is None, "none after the answer"


def test_the_per_turn_cap() -> None:
    pacer = ProgressPacer(0.0, max_updates=2)
    assert [pacer.offer(10.0 * (i + 1), step(i, f"étape {i}")) is not None for i in range(4)] == [True, True, False, False]


def test_a_malformed_progress_is_ignored_never_a_failure() -> None:
    assert TurnProgress.parse({"seq": 3, "label": "  Je lis   votre agenda. ", "steps": 2}) == TurnProgress(3, "Je lis votre agenda.", 2)
    for bad in (None, "x", {"seq": "3", "label": "a"}, {"seq": 1}, {"seq": 1, "label": "   "}, {"seq": True, "label": "a"},
                {"seq": -1, "label": "a"}):
        assert TurnProgress.parse(bad) is None
    outcome = TurnOutcome.from_payload({"ok": True, "status": "pending", "turn_id": "t1", "progress": {"seq": "x"}})
    assert outcome.status is TurnStatus.PENDING and outcome.progress is None
    good = TurnOutcome.from_payload({"ok": True, "status": "pending", "turn_id": "t1",
                                     "progress": {"seq": 4, "label": "Je lis votre agenda.", "steps": 1, "source": "agent"}})
    assert good.progress == TurnProgress(4, "Je lis votre agenda.", 1)
    assert TurnOutcome.from_payload(good.to_payload()) == good
    done = TurnOutcome.from_payload({"ok": True, "status": "done", "turn_id": "t1", "message": {"content": "Voilà."},
                                     "progress": {"seq": 4, "label": "x"}})
    assert done.progress is None, "a finished turn carries no progress"
