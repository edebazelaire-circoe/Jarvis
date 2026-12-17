"""Slice 13 : une annonce de Speech n'est jamais dite par-dessus la personne ; elle est retenue, signalée, puis dite au clic, à un
« vas-y », ou quand la personne s'est tue assez longtemps (`SpeechScheduler._hold_for_person`)."""

from __future__ import annotations

import asyncio

from jarvis.domain.speech_bridge import Delivery, publication_work_id
from jarvis.domain.v2 import SpeechKind, SpeechRequest
from tests.fakes.speech_context import source
from tests.fakes.virtual_time_loop import run_virtual
from tests.unit.test_speech_scheduler_live_end_of_speech import close, rig, shared, until
from tests.unit.test_v2_speech_scheduler import CONVERSATION

AID = "mann_" + "a" * 32


def announcement(text="Retour de Vatinel : la vérification est terminée.", speech_id="speech-ann", work_id=None):
    return SpeechRequest(CONVERSATION, text, kind=SpeechKind.RESULT, correlation_id="corr-1", source=source("corr-1"),
                         id=speech_id, work_id=work_id or publication_work_id(Delivery.SPEAK, AID))


class Person:
    """La surface Live vue de l'ordonnanceur : l'âge de la dernière parole de la personne."""

    def __init__(self, loop, age=1.0):
        self.loop, self.base, self.age, self.given = loop, loop.time(), age, 0

    def age_s(self):
        return None if self.age is None else self.age + (self.loop.time() - self.base)

    def give_floor(self):
        self.given += 1
        self.age = None


def _wire(scheduler, surface, person):
    published, briefings = [], []
    surface.person_words_age_s = person.age_s
    surface.give_floor = person.give_floor

    async def append_briefing(text):
        briefings.append(text)

    surface.append_briefing = append_briefing
    scheduler.hold_publish = published.append
    return published, briefings


def test_an_announcement_while_the_person_speaks_is_held_then_said_on_release():
    async def scenario():
        surface = shared(lambda request: [(300, 0)])
        scheduler, journal, _, consumer = await rig(surface)
        person = Person(asyncio.get_running_loop(), age=0.4)
        published, briefings = _wire(scheduler, surface, person)
        try:
            scheduler._enqueue(announcement())
            await asyncio.sleep(2.0)
            assert surface.spoken == [], "rien n'est dit pendant que la personne parle"
            held = [view for view in published if view]
            assert held[0]["count"] == 1 and held[0]["subject"] == "Retour de Vatinel :"
            assert held[0]["text"].startswith("Maestro aimerait vous dire quelque chose")
            assert len(briefings) == 1 and "Retour de Vatinel" in briefings[0]
            person.age = 0.2  # la personne parle toujours
            assert scheduler.release_hold("go_ahead")
            await until(lambda: len(surface.spoken) == 1)
            await asyncio.sleep(0.5)
            return published, person, list(surface.spoken), journal
        finally:
            await close(surface, scheduler, consumer)

    published, person, spoken, journal = run_virtual(scenario())
    assert len(spoken) == 1 and person.given == 1
    assert published[-1] is None, "la notification disparaît quand Maestro a parlé"
    assert journal.of("voice.speech.held") and journal.of("voice.speech.hold_released")


def test_an_announcement_is_said_after_the_person_has_been_quiet_long_enough():
    async def scenario():
        surface = shared(lambda request: [(300, 0)])
        scheduler, _, _, consumer = await rig(surface)
        person = Person(asyncio.get_running_loop(), age=0.5)
        published, _ = _wire(scheduler, surface, person)
        try:
            scheduler._enqueue(announcement())
            await asyncio.sleep(3.0)
            assert surface.spoken == []
            await until(lambda: len(surface.spoken) == 1, budget_s=10.0)  # 6 s depuis les derniers mots
            return len(surface.spoken)
        finally:
            await close(surface, scheduler, consumer)

    assert run_virtual(scenario()) == 1


def test_the_window_click_releases_what_is_held():
    async def scenario():
        surface = shared(lambda request: [(300, 0)])
        scheduler, _, _, consumer = await rig(surface)
        person = Person(asyncio.get_running_loop(), age=0.3)
        _wire(scheduler, surface, person)
        clicks = {"id": None}
        scheduler.hold_release_poll = lambda: clicks["id"]
        try:
            scheduler._enqueue(announcement())
            await asyncio.sleep(1.0)
            assert surface.spoken == []
            clicks["id"] = "click-1"
            await until(lambda: len(surface.spoken) == 1)
            return len(surface.spoken), person.given
        finally:
            await close(surface, scheduler, consumer)

    assert run_virtual(scenario()) == (1, 1)


def test_nothing_is_held_when_the_person_is_quiet():
    async def scenario():
        surface = shared(lambda request: [(300, 0)])
        scheduler, _, _, consumer = await rig(surface)
        person = Person(asyncio.get_running_loop(), age=None)
        published, _ = _wire(scheduler, surface, person)
        try:
            scheduler._enqueue(announcement())
            await until(lambda: len(surface.spoken) == 1)
            return published
        finally:
            await close(surface, scheduler, consumer)

    assert [view for view in run_virtual(scenario()) if view] == []


def test_a_hold_with_two_announcements_is_one_notification():
    async def scenario():
        surface = shared(lambda request: [(300, 0)])
        scheduler, _, _, consumer = await rig(surface)
        person = Person(asyncio.get_running_loop(), age=0.3)
        published, _ = _wire(scheduler, surface, person)
        try:
            scheduler._enqueue(announcement("Retour de Vatinel : fini.", "s1"))
            second = "mann_" + "b" * 32
            scheduler._enqueue(announcement("Rendez-vous demain : à 9 h.", "s2", publication_work_id(Delivery.SPEAK, second)))
            await asyncio.sleep(1.0)
            return [view for view in published if view][-1]
        finally:
            await close(surface, scheduler, consumer)

    view = run_virtual(scenario())
    assert view["count"] == 2 and view["text"] == "Maestro a 2 choses à vous dire"


def test_the_publication_subject_is_the_notification_subject():
    async def scenario():
        surface = shared(lambda request: [(300, 0)])
        scheduler, _, _, consumer = await rig(surface)
        person = Person(asyncio.get_running_loop(), age=0.3)
        published, _ = _wire(scheduler, surface, person)
        try:
            request = announcement("Un long texte sans rapport.")
            from dataclasses import replace
            scheduler._enqueue(replace(request, subject="Retour de Vatinel"))
            await asyncio.sleep(1.0)
            return [view for view in published if view][0]
        finally:
            await close(surface, scheduler, consumer)

    assert run_virtual(scenario())["subject"] == "Retour de Vatinel"


def test_an_announcement_interrupted_before_it_was_heard_goes_back_to_the_hold_and_is_said_later():
    async def scenario():
        surface = shared(lambda request: [(5000, 0)])
        scheduler, journal, _, consumer = await rig(surface)
        person = Person(asyncio.get_running_loop(), age=None)
        published, _ = _wire(scheduler, surface, person)
        try:
            scheduler._enqueue(announcement())
            await until(lambda: len(surface.spoken) == 1)
            scheduler.note_interruption(None)  # la personne coupe la parole, 0 ms entendue
            scheduler.note_floor_decided("noise")
            await asyncio.sleep(2.0)
            held = [view for view in published if view]
            assert held and held[0]["subject"] == "Retour de Vatinel :", "re-held with a notification"
            assert len(surface.spoken) == 1, "not said again while the person may still speak"
            scheduler.release_hold("click")
            await until(lambda: len(surface.spoken) == 2)
            return len(surface.spoken), journal.of("voice.speech.reheld")
        finally:
            await close(surface, scheduler, consumer)

    spoken, reheld = run_virtual(scenario())
    assert spoken == 2 and len(reheld) == 1


def test_the_rehold_cap_follows_the_original_announcement_not_each_re_enqueued_request():
    """16:43-16:45 : 5 `voice.speech.reheld` en chaîne (chaque nouvelle demande repartait à zéro) : la même annonce dite et coupée sans fin."""
    async def scenario():
        surface = shared(lambda request: [(5000, 0)])
        scheduler, journal, _, consumer = await rig(surface)
        person = Person(asyncio.get_running_loop(), age=None)
        published, _ = _wire(scheduler, surface, person)
        try:
            scheduler._enqueue(announcement())
            await until(lambda: len(surface.spoken) == 1)
            scheduler.note_interruption(None)  # 1re coupure : remise en retenue
            scheduler.note_floor_decided("noise")
            await asyncio.sleep(2.0)
            scheduler.release_hold("click")
            await until(lambda: len(surface.spoken) == 2)
            scheduler.note_interruption(None)  # 2e coupure de la MÊME annonce : plus jamais remise en retenue
            scheduler.note_floor_decided("noise")
            await asyncio.sleep(8.0)
            return len(surface.spoken), len(journal.of("voice.speech.reheld"))
        finally:
            await close(surface, scheduler, consumer)

    spoken, reheld = run_virtual(scenario())
    assert (spoken, reheld) == (2, 1)


def test_an_acknowledgement_cancels_every_held_announcement_and_they_never_come_back():
    async def scenario():
        surface = shared(lambda request: [(300, 0)])
        scheduler, journal, _, consumer = await rig(surface)
        person = Person(asyncio.get_running_loop(), age=0.3)
        published, _ = _wire(scheduler, surface, person)
        try:
            scheduler._enqueue(announcement())
            await asyncio.sleep(1.0)
            assert [view for view in published if view]
            assert scheduler.cancel_held_by_person("rejection") == 1
            person.age = None
            await asyncio.sleep(10.0)
            return len(surface.spoken), published[-1], journal.of("voice.speech.hold_cancelled_by_person")
        finally:
            await close(surface, scheduler, consumer)

    spoken, last_view, trace = run_virtual(scenario())
    assert spoken == 0 and last_view is None and trace[0]["data"]["cancelled"] == 1


def _closing_briefing(slots):
    return {"text": "Speech : la personne a clos ce sujet. N'en reparlez plus.", "refs": {"withdraw_slots": list(slots),
                                                                                       "candidate_ids": ["closed:live-1"]}}


def test_a_closing_note_withdraws_a_held_announcement_that_was_never_said():
    async def scenario():
        surface = shared(lambda request: [(300, 0)])
        scheduler, journal, _, consumer = await rig(surface)
        person = Person(asyncio.get_running_loop(), age=0.3)
        published, briefings = _wire(scheduler, surface, person)
        try:
            request = announcement()
            from dataclasses import replace
            scheduler._enqueue(replace(request, supersedes_key="speech:cand-a"))
            await asyncio.sleep(1.0)
            assert [view for view in published if view]
            scheduler._start_briefing(_closing_briefing(["speech:cand-a"]))
            person.age = None
            await asyncio.sleep(10.0)
            return len(surface.spoken), published[-1], journal.of("voice.speech.withdrawn_by_speech"), len(briefings)
        finally:
            await close(surface, scheduler, consumer)

    spoken, last_view, trace, briefings = run_virtual(scenario())
    assert spoken == 0 and last_view is None and trace[0]["data"]["withdrawn"] == 1
    assert briefings >= 1, "la voix reçoit aussi la note de clôture en contexte discret"


def test_a_closing_note_withdraws_a_re_held_announcement_and_leaves_other_slots_alone():
    async def scenario():
        surface = shared(lambda request: [(5000, 0)])
        scheduler, journal, _, consumer = await rig(surface)
        person = Person(asyncio.get_running_loop(), age=None)
        published, _ = _wire(scheduler, surface, person)
        try:
            from dataclasses import replace
            scheduler._enqueue(replace(announcement(), supersedes_key="speech:cand-a"))
            other = "mann_" + "c" * 32
            await until(lambda: len(surface.spoken) == 1)
            scheduler.note_interruption(None)  # coupée : remise en retenue
            scheduler.note_floor_decided("noise")
            await asyncio.sleep(2.0)
            assert [view for view in published if view]
            scheduler._start_briefing(_closing_briefing(["speech:cand-a", "speech:cand-z"]))
            await asyncio.sleep(10.0)
            return len(surface.spoken), published[-1]
        finally:
            await close(surface, scheduler, consumer)

    spoken, last_view = run_virtual(scenario())
    assert spoken == 1 and last_view is None


def test_a_started_announcement_superseded_by_a_newer_one_of_the_same_slot_is_cut_not_finished():
    """17:54:01 : le SPEAK « la demande attend dans le dock » fini 44 s après son remplacement par « aucune demande »."""
    async def scenario():
        surface = shared(lambda request: [(8000, 0)])
        scheduler, journal, _, consumer = await rig(surface)
        person = Person(asyncio.get_running_loop(), age=None)
        _wire(scheduler, surface, person)
        cuts = []

        async def interrupt(reason):
            cuts.append(reason)
            return True

        scheduler.interrupt_output = interrupt
        try:
            from dataclasses import replace
            scheduler._enqueue(replace(announcement(), supersedes_key="speech:topic-a"))
            await until(lambda: len(surface.spoken) == 1)
            second = "mann_" + "d" * 32
            scheduler._enqueue(replace(announcement("Aucune demande n'apparaît.", "s2", publication_work_id(Delivery.SPEAK, second)),
                                       supersedes_key="speech:topic-a"))
            await asyncio.sleep(1.0)
            return cuts, journal.of("voice.speech.superseded_cut")
        finally:
            await close(surface, scheduler, consumer)

    cuts, trace = run_virtual(scenario())
    assert cuts == ["superseded"] and len(trace) == 1
