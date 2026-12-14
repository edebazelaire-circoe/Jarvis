"""Filet « promesse sans délégation » : GPT-Live dit « je regarde » sans déléguer (trace du 2026-12-14)."""
from types import SimpleNamespace

import pytest

from jarvis.domain.live_prompt import MAESTRO_LIVE_OPERATING_RULES, MAESTRO_LIVE_PROMPT_ID
from jarvis.domain.voice_events import (
    AssistantGenerationFinished, AssistantTranscriptDelta, UserTranscriptDelta, VoiceDelegationRequested,
    VoiceGenerationStatus,
)
from jarvis.domain.voice_frontend import VoiceCorrelation
from jarvis.runtime.live_frontend_session import LiveFrontendSession
from jarvis.runtime.live_promise_guard import promises_work
from tests.fakes.voice_frontend import FakeVoiceFrontend


class BrainCore:
    def __init__(self):
        self.turns = []

    async def submit_brain_turn(self, conversation_id, **kwargs):
        self.turns.append((conversation_id, kwargs))


def make_session():
    session = LiveFrontendSession(FakeVoiceFrontend(), "live-session")
    session.core, session.conversation_id = BrainCore(), "conversation"
    session.journal = SimpleNamespace(events=[], emit=lambda *a, data=None, **k: session.journal.events.append((a[0], data)))
    from jarvis.runtime.live_delegation import LiveDelegationController
    session._delegations = LiveDelegationController(session, trailing_grace_s=0)

    async def flush():
        return None

    session.flush_observations = flush
    session.promise_grace_s = 0.01
    return session


def feed(session, payload, delegation=None):
    correlation = VoiceCorrelation("live-session", provider_delegation_id=delegation)
    session._observe(SimpleNamespace(payload=payload, correlation=correlation,
                                     observation=SimpleNamespace(monotonic_ns=1)))


def user(session, text):
    feed(session, UserTranscriptDelta("t", text, 1))


def model(session, text):
    feed(session, AssistantTranscriptDelta("m", text))


def done(session):
    feed(session, AssistantGenerationFinished(VoiceGenerationStatus.COMPLETED))


async def settle(session):
    import asyncio
    await asyncio.sleep(0.1)
    controller = session._delegations
    while controller._tasks:
        await asyncio.sleep(0.01)


def statuses(session):
    return [data["status"] for name, data in session.journal.events if name == "voice.live.delegation"]


async def test_promise_without_delegation_is_delegated_by_the_voice():
    session = make_session()
    user(session, "Quelle note ?")
    model(session, "Je regarde")
    model(session, ".")
    done(session)
    await settle(session)
    assert statuses(session) == ["forced_by_promise", "brain_turn_submitted"]
    (conversation, turn), = session.core.turns
    assert conversation == "conversation" and turn["content"] == "Quelle note ?"
    assert turn["correlation_id"].startswith("live:conversation:forced-")
    assert [n for n, _ in session.journal.events if n == "voice.live.promise_guard"]


async def test_the_same_request_is_never_forced_twice():
    session = make_session()
    user(session, "Quelle note ?")
    model(session, "Je regarde")
    done(session)
    await settle(session)
    user(session, "")  # silence transcrit vide : pas une nouvelle demande
    model(session, "Je vérifie")
    done(session)
    await settle(session)
    assert len(session.core.turns) == 1


async def test_a_real_delegation_means_nothing_is_forced():
    session = make_session()
    user(session, "Quelle note ?")
    feed(session, VoiceDelegationRequested(1), delegation="real-1")
    model(session, "Je regarde")
    done(session)
    await settle(session)
    assert "forced_by_promise" not in statuses(session)
    assert len(session.core.turns) == 1  # la délégation réelle, une seule fois


async def test_a_real_delegation_after_the_response_within_the_grace_cancels_the_guard():
    session = make_session()
    session.promise_grace_s = 0.2
    user(session, "Quelle note ?")
    model(session, "Je regarde")
    done(session)
    feed(session, VoiceDelegationRequested(1), delegation="late-1")
    await settle(session)
    assert "forced_by_promise" not in statuses(session)
    assert len(session.core.turns) == 1


async def test_no_user_words_means_nothing_is_forced():
    session = make_session()
    model(session, "Bonjour, je regarde votre Board")
    done(session)
    await settle(session)
    assert session.core.turns == [] and statuses(session) == []


async def test_an_answer_without_promise_is_left_alone():
    session = make_session()
    user(session, "Quelle note ?")
    model(session, "Celle sur l'agence, d'après ce que je vous ai dit.")
    done(session)
    await settle(session)
    assert session.core.turns == [] and statuses(session) == []


async def test_the_person_speaking_again_during_the_grace_cancels_the_guard():
    session = make_session()
    session.promise_grace_s = 0.1
    user(session, "Quelle note ?")
    model(session, "Je regarde")
    done(session)
    user(session, " celle d'hier")
    await settle(session)
    assert "forced_by_promise" not in statuses(session) or len(session.core.turns) == 1


@pytest.mark.parametrize("text", ["Je regarde.", "Je vérifie lesquelles, justement", "Je m'en occupe", "Un instant…",
                                  "Je m’en charge", "Je vais chercher cela", "Je jette un œil"])
def test_promises_are_recognised(text):
    assert promises_work(text)


@pytest.mark.parametrize("text", ["", ".", "Bonjour", "Il y a six notes.", "Je vous écoute.", "Bien sûr."])
def test_plain_words_are_not_promises(text):
    assert not promises_work(text)


def test_the_prompt_puts_the_delegation_first_and_forbids_a_promise_without_one():
    rules = MAESTRO_LIVE_OPERATING_RULES
    assert MAESTRO_LIVE_PROMPT_ID == "maestro.live.assistant.v2.4"
    assert "your very first action is the client delegation tool call, BEFORE any spoken word" in rules
    assert "is NEVER said without a delegation made in the same turn" in rules
    assert "at most ONE very short first-person word" in rules
