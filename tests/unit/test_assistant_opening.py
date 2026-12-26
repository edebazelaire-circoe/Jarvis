"""Maestro s'ouvre actif et le PA accueille (`docs/symphonia-assistant-mode.md` § 9.5, tâche maestro-hands-welcome-open-pages,
Slice 03, contrat C6).

La chaîne entière, en mémoire et sans réseau extérieur : faux Symphonia (`tests/fakes/fake_symphonia.py`) → vrai
backend `SymphoniaPersonalAssistantBrainBackend` → vrai Core (`JarvisCoreApplication`, `AssistantWelcome`,
`LocalProtocolServer`) → vrai `LocalCoreClient` → vrai `PersistentVoiceRuntime` en `continuous_brain` avec son
`SpeechScheduler` abonné à `/v1/events`. Les seuls doubles sont ceux du profil `virtual` du Test Lab : la session
fournisseur (`FakeRealtimeSession`, qui note chaque parole demandée), l'audio (`FakeAudio`) et le mot d'éveil
(`FakeWakeWord`, jamais actionné ici). Ce que ces tests tiennent :

- au lancement, la Voix passe `active` SANS touche, l'accueil part en `kind: "greeting"`, la réponse du PA est dite
  (parole demandée à la surface) et écrite au Chat (bulle du PA, aucune bulle de la personne), sans l'accueil figé ;
- un second lancement de la tâche (Voix redémarrée) et la page ne refont pas d'accueil ;
- Voix coupée : la page demande l'accueil, écrit seulement ; une Voix lancée ensuite ne s'ouvre pas d'elle-même ;
- réouverture : `POST /v1/voice/channel/wake` → la Voix se réveille par la réponse de son rapport, sans accueil ;
- les issues dégradées de la tâche (connexion jamais prête, ouverture ratée, refus de Core) sont dites au journal.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
import uuid

import aiohttp
import pytest

from jarvis import app
from jarvis.core.assistant_welcome import AssistantWelcome
from jarvis.core.v2_app import JarvisCoreApplication
from jarvis.domain.chat_projection import project_chat
from jarvis.domain.conversation_events import ConversationEventType
from jarvis.domain.symphonia_assistant import ConnectionState
from jarvis.domain.v2 import VoiceLifecycleState
from jarvis.domain.voice_greeting import GREETING_ONLINE
from jarvis.protocol.client import CoreProtocolError, LocalCoreClient
import jarvis.protocol.server as protocol_server
from jarvis.protocol.server import LocalProtocolServer
from jarvis.runtime import assistant_opening
from jarvis.runtime.assistant_opening import open_on_launch
from jarvis.runtime.speech_scheduler import SpeechScheduler
from jarvis.runtime.voice_v2 import PersistentVoiceRuntime
from jarvis.testlab.virtual.harness import (
    FAST_RECONNECT_DELAY_S,
    FakeAudio,
    FakeRealtimeSession,
    FakeWakeWord,
    FastShutdownRunner,
    RecordingJournal,
    RecordingSignals,
    free_port,
    wait_until,
)
from jarvis.v2_config import VoiceArchitecture
from tests.fakes.conversation_events import wait_emitter_settled
from tests.fakes.fake_symphonia import FakeSymphonia
from tests.unit.test_speech_bridge import _brains_with_speech_bound
from tests.unit.test_symphonia_brain_backend import backend_for

TOKEN = "w" * 48
LAUNCH = "jvl_5c2e8a1f9b3d4e70"
GREETING = "Bonsoir ! Ravi de vous retrouver. Que puis-je faire pour vous ?"


@pytest.fixture
async def symphonia():
    server = FakeSymphonia()
    server.max_wait_s = 0.2
    await server.start()
    try:
        yield server
    finally:
        await server.stop()


@asynccontextmanager
async def opening_stack(tmp_path, monkeypatch, symphonia: FakeSymphonia, *, voice: bool = True):
    import jarvis.runtime.realtime_audio as realtime_audio

    FakeAudio.instances.clear()
    monkeypatch.setattr(realtime_audio, "SoundDeviceRealtimeAudio", FakeAudio)
    monkeypatch.setattr(SpeechScheduler, "RECONNECT_DELAY_S", FAST_RECONNECT_DELAY_S)
    monkeypatch.setattr(protocol_server.web, "AppRunner", FastShutdownRunner)
    backend, backend_journal = backend_for(symphonia, tmp_path)
    core_journal = RecordingJournal()
    core = JarvisCoreApplication(data_root=tmp_path / "data", brain_backend=backend, diagnostics=core_journal)
    await core.start()
    await backend.start_connection()
    welcome = AssistantWelcome(brain=core.brain, sessions=core.sessions, assistant_status=backend.assistant_status,
                               launch_id=LAUNCH, launch_id_source="env", diagnostics=core_journal,
                               opens_by_voice=backend.opens_by_voice)
    port = free_port()
    server = LocalProtocolServer(core, host="127.0.0.1", port=port, token=TOKEN,
                                 assistant_status=backend.assistant_status, assistant_welcome=welcome)
    await server.start()
    client = LocalCoreClient(host="127.0.0.1", port=port, token=TOKEN)
    sessions: list[FakeRealtimeSession] = []

    async def factory(context):
        del context
        sessions.append(FakeRealtimeSession(name=f"s{len(sessions) + 1}"))
        return sessions[-1]

    run_tasks: list[asyncio.Task] = []

    def start_voice() -> SimpleNamespace:
        """Un processus Voice (premier, ou relancé dans le même lancement) : son runtime, son journal, sa boucle."""

        journal, wakeword = RecordingJournal(), FakeWakeWord()
        runtime = PersistentVoiceRuntime(wakeword=wakeword, core=client, realtime_factory=factory, journal=journal,
                                         signals=RecordingSignals(), auto_turn=True,
                                         voice_arch=VoiceArchitecture.CONTINUOUS_BRAIN, greet_on_first_wake=True)
        run_tasks.append(asyncio.create_task(runtime.run(), name=f"test-voice-runtime-{len(run_tasks)}"))
        return SimpleNamespace(voice=runtime, journal=journal, wakeword=wakeword)

    first = start_voice() if voice else SimpleNamespace(voice=None, journal=RecordingJournal(), wakeword=None)
    stack = SimpleNamespace(core=core, backend=backend, backend_journal=backend_journal, core_journal=core_journal,
                            welcome=welcome, client=client, port=port, voice=first.voice, journal=first.journal,
                            sessions=sessions, wakeword=first.wakeword, start_voice=start_voice)
    try:
        yield stack
    finally:
        for task in run_tasks:
            task.cancel()
        await asyncio.gather(*run_tasks, return_exceptions=True)
        await client.close()
        await server.stop()
        await core.stop()
        await backend.close()


async def chat_items(stack) -> tuple:
    conversation_id = (await stack.core.sessions.current()).binding.conversation_id
    await wait_emitter_settled(stack.core.conversation_event_emitter)
    page = await stack.core.conversation_events.list_conversation_events(conversation_id, limit=500)
    return project_chat(page.events, conversation_id=conversation_id), page


def logged(journal: RecordingJournal, kind: str) -> list[dict]:
    """Les données des lignes `kind` du journal (`RecordingJournal.of` rend les lignes entières)."""

    return [row["data"] for row in journal.of(kind)]


def greetings_sent(symphonia: FakeSymphonia) -> list[dict]:
    return [item["body"] for item in symphonia.requests
            if item["method"] == "POST" and item["path"] == "/api/assistant/threads/main/messages"]


async def test_maestro_opens_active_without_a_key_and_the_pa_welcome_is_spoken_and_written(
        symphonia, tmp_path, monkeypatch):
    async with opening_stack(tmp_path, monkeypatch, symphonia) as stack:
        outcome = await open_on_launch(stack.voice, stack.client, stack.journal, ready_timeout_s=10, poll_s=0.05,
                                       subscribe_timeout_s=5)
        assert outcome == "welcomed"
        assert stack.voice.runtime.state is VoiceLifecycleState.ACTIVE
        assert stack.wakeword.queue.empty()  # aucune touche, aucun mot d'éveil
        session = stack.sessions[-1]
        await wait_until(lambda: any(request.text == GREETING for request in session.spoken),
                         message="the PA welcome reached the voice surface")
        items, page = await chat_items(stack)
        # Une Voix relancée dans le même lancement reste au repos ; la page ne refait pas d'accueil.
        restarted = stack.start_voice()
        again = await open_on_launch(restarted.voice, stack.client, restarted.journal, ready_timeout_s=1, poll_s=0.05)
        by_page = await stack.client.request_assistant_welcome(requested_by="page")
        status = await stack.client.assistant_welcome_status()

    [sent] = greetings_sent(symphonia)
    assert sent["kind"] == "greeting" and sent["message"] == ""
    assert sent["client_request_id"] == f"jarvis:greeting:{LAUNCH}"
    # Dit : la réponse du PA, jamais l'accueil figé de `voice_greeting.py`.
    assert [request.text for request in session.spoken] == [GREETING]
    assert all(not request.text.startswith(GREETING_ONLINE[:12]) for request in session.spoken)
    # Écrit : une bulle du PA, aucune bulle de la personne (le tour d'accueil est un tour système).
    assert [(item.role, item.text) for item in items] == [("brain", GREETING)]
    types = [stored.event.event_type for stored in page.events]
    assert ConversationEventType.USER_TRANSCRIPT_ACCEPTED not in types
    assert ConversationEventType.BRAIN_MESSAGE_PUBLISHED in types
    assert again == "already_opened" and restarted.voice.runtime.state is VoiceLifecycleState.BACKGROUND
    assert len(stack.sessions) == 1  # la Voix relancée n'a ouvert aucune séance
    assert by_page["outcome"] == "already_submitted"
    assert status["status"] == "submitted" and status["requested_by"] == "voice" and status["launch_id"] == LAUNCH
    assert status["voice_opened"] is True
    submitted = logged(stack.core_journal, "core.assistant.welcome.submitted")
    assert [row["requested_by"] for row in submitted] == ["voice"]
    assert logged(stack.journal, "voice.launch_opening.welcome_requested")[0]["spoken"] is True
    assert logged(restarted.journal, "voice.launch_opening.skipped")[0]["reason"] == "already_opened"


async def test_speech_bound_with_a_recap_the_voice_greets_by_itself_and_no_greeting_goes_to_the_pa(
        symphonia, tmp_path, monkeypatch):
    """Slice 11 de `maestro-speech-owns-voice` (D2) : Symphonia a remis un `voice_context` à l'enregistrement, Speech est
    lié : la séance reçoit le contexte d'ouverture en briefing, la Voix accueille d'elle-même (parole
    `speech_opening:<launch_id>`), AUCUN tour `greeting` ne part au PA, et la garde reste « un accueil par lancement »."""

    from tests.support_maestro_identity import OPENING_TEXT

    symphonia.voice_context = {
        "schema": "maestro.voice_context.v1", "generated_at": "2026-12-12T14:00:00Z",
        "text": "Contexte d'ouverture (notes de la dernière session).\nÀ évoquer dès l'ouverture : le dentiste est avancé à 16 h.",
        "note_ids": ["dentiste"], "raised_note_ids": ["dentiste"]}
    symphonia.brains_payload = _brains_with_speech_bound()
    async with opening_stack(tmp_path, monkeypatch, symphonia) as stack:
        await wait_until(lambda: stack.backend.connection.speech_brain_bound is True)
        outcome = await open_on_launch(stack.voice, stack.client, stack.journal, ready_timeout_s=10, poll_s=0.05,
                                       subscribe_timeout_s=5)
        assert outcome == "opened_by_voice"
        session = stack.sessions[-1]
        await wait_until(lambda: any(request.text == OPENING_TEXT for request in session.spoken),
                         message="the voice greeted by itself")
        again = await stack.client.request_assistant_welcome(requested_by="page")
        status = await stack.client.assistant_welcome_status()
        briefing = stack.backend.speech_briefing()

    assert greetings_sent(symphonia) == []  # aucun accueil au PA
    spoken = [request for request in session.spoken]
    assert [request.text for request in spoken] == [OPENING_TEXT]
    assert spoken[0].work_id == f"speech_opening:{LAUNCH}"
    assert briefing is not None and briefing.startswith("Contexte d'ouverture")
    assert again["outcome"] == "already_submitted" and status["opened_by"] == "voice"
    [greeted] = logged(stack.journal, "voice.launch_opening.greeted")
    assert greeted["work_id"] == f"speech_opening:{LAUNCH}" and greeted["bind_to_request_ms"] >= 0
    assert logged(stack.core_journal, "core.assistant.welcome.opened_by_voice")[0]["opened_by"] == "voice"
    assert not logged(stack.core_journal, "core.assistant.welcome.submitted")


async def test_page_welcomes_first_then_the_voice_still_opens_without_a_second_welcome(
        symphonia, tmp_path, monkeypatch):
    """Course de la revue (D3) : la page envoie l'accueil pendant que la Voix démarre encore (premier lancement lent).

    Le processus Voice n'existe pas encore quand l'accueil part (sa parole est donc perdue, Core ne rejoue rien) ; il
    démarre ensuite, et cette première Voix du lancement s'ouvre quand même, sans touche (Maestro est actif dès
    l'ouverture) ; l'accueil, déjà écrit, n'est pas renvoyé. Ensuite seulement, une Voix relancée reste au repos.
    """

    async with opening_stack(tmp_path, monkeypatch, symphonia, voice=False) as stack:
        await wait_until(lambda: stack.backend.connection.state is ConnectionState.READY)
        answer = await stack.client.request_assistant_welcome(requested_by="page")
        await wait_until(lambda: not stack.core.brain.active_turn_count, message="the welcome turn settled")
        items, _ = await chat_items(stack)
        before = await stack.client.assistant_welcome_status()
        first = stack.start_voice()  # la Voix, lente au premier lancement, arrive après la page
        outcome = await open_on_launch(first.voice, stack.client, first.journal, ready_timeout_s=5, poll_s=0.05,
                                       subscribe_timeout_s=5)
        state = first.voice.runtime.state
        restarted = stack.start_voice()
        again = await open_on_launch(restarted.voice, stack.client, restarted.journal, ready_timeout_s=1, poll_s=0.05)
        after = await stack.client.assistant_welcome_status()

    assert answer["outcome"] == "submitted" and answer["requested_by"] == "page"
    assert [(item.role, item.text) for item in items] == [("brain", GREETING)]  # écrit par la page
    assert before["voice_opened"] is False
    assert outcome == "welcome_already_sent" and state is VoiceLifecycleState.ACTIVE  # ouverte sans touche
    assert first.wakeword.queue.empty()
    assert len(stack.sessions) == 1 and stack.sessions[0].spoken == []  # aucun second accueil
    assert len(greetings_sent(symphonia)) == 1
    [requested] = logged(first.journal, "voice.launch_opening.welcome_requested")
    assert requested["outcome"] == "already_submitted" and requested["spoken"] is False
    assert requested["requested_by"] == "page"
    assert again == "already_opened" and restarted.voice.runtime.state is VoiceLifecycleState.BACKGROUND
    assert len(stack.sessions) == 1
    assert after["voice_opened"] is True and after["requested_by"] == "page"
    assert [row["welcome_already_submitted"] for row in logged(stack.core_journal,
                                                               "core.assistant.welcome.voice_opened")] == [True]


async def test_reopening_maestro_wakes_the_voice_without_a_second_welcome(symphonia, tmp_path, monkeypatch):
    async with opening_stack(tmp_path, monkeypatch, symphonia) as stack:
        assert await open_on_launch(stack.voice, stack.client, stack.journal, ready_timeout_s=10,
                                    poll_s=0.05) == "welcomed"
        await wait_until(lambda: len(stack.sessions[-1].spoken) == 1)
        await stack.voice.mute()  # la Voix s'est endormie (délai d'inactivité, touche)
        await wait_until(lambda: stack.voice.runtime.state is VoiceLifecycleState.BACKGROUND)
        channel = app.VoiceChannelReporting()
        await app._report_voice_channel(stack.voice, stack.journal, channel)
        async with aiohttp.ClientSession(headers={"Authorization": f"Bearer {TOKEN}"}) as http:
            async with http.post(f"http://127.0.0.1:{stack.port}/v1/voice/channel/wake",
                                 json={"client_request_id": str(uuid.uuid4())}) as response:
                woken = (response.status, await response.json())
        await app._report_voice_channel(stack.voice, stack.journal, channel)  # la demande arrive avec la réponse
        await wait_until(lambda: stack.voice.runtime.state is VoiceLifecycleState.ACTIVE,
                         message="the voice reopened")
        await app._report_voice_channel(stack.voice, stack.journal, channel)
        snapshot = stack.core.voice_channel.snapshot()

    assert woken[0] == 202 and woken[1]["status"] == "pending"
    assert len(stack.sessions) == 2 and stack.sessions[-1].spoken == []  # rouverte en silence
    assert len(greetings_sent(symphonia)) == 1
    assert snapshot["voice"]["state"] == "active"
    assert logged(stack.journal, "voice.channel.wake_requested")[0]["request_id"] == woken[1]["request_id"]
    [served] = [row for row in logged(stack.journal, "voice.unattended_open") if row["trigger"] == "reopen"]
    assert served["state_after"] == "active"


# ---------------------------------------------------------------------- issues dégradées de la tâche (doubles)


class Voice:
    def __init__(self, state: VoiceLifecycleState = VoiceLifecycleState.ACTIVE, subscribed: bool = True) -> None:
        self.state, self.subscribed, self.opened = state, subscribed, []

    async def open_unattended(self, trigger: str) -> VoiceLifecycleState:
        self.opened.append(trigger)
        return self.state

    async def speech_subscribed(self, timeout_s: float) -> bool:
        del timeout_s
        return self.subscribed


class Core:
    def __init__(self, healths: list, *, voice_opened: bool = False, refusal: Exception | None = None) -> None:
        self.healths, self.voice_opened, self.refusal, self.requests = list(healths), voice_opened, refusal, []

    async def health(self) -> dict:
        item = self.healths.pop(0) if len(self.healths) > 1 else self.healths[0]
        if isinstance(item, Exception):
            raise item
        return {"ready": True, "assistant": {"mode": "symphonia", "connection": item}}

    async def assistant_welcome_status(self) -> dict:
        return {"status": "submitted" if self.voice_opened else "pending", "launch_id": LAUNCH,
                "voice_opened": self.voice_opened}

    async def request_assistant_welcome(self, *, requested_by: str, voice_opened: bool | None = None) -> dict:
        self.requests.append((requested_by, voice_opened))
        if self.refusal is not None:
            raise self.refusal
        return {"outcome": "submitted", "launch_id": LAUNCH, "turn_id": "t1"}


async def test_a_connection_never_ready_opens_nothing_and_says_so():
    journal, voice, core = RecordingJournal(), Voice(), Core(["connecting"])
    assert await open_on_launch(voice, core, journal, ready_timeout_s=0.2, poll_s=0.05) == "not_ready"
    assert voice.opened == [] and core.requests == []
    [row] = logged(journal, "voice.launch_opening.not_ready")
    assert row["connection"] == "connecting" and row["code"] == "launch_opening_not_ready"


async def test_core_unreachable_while_starting_is_said_once_then_the_opening_proceeds():
    journal, voice = RecordingJournal(), Voice()
    core = Core([ConnectionRefusedError("starting"), ConnectionRefusedError("starting"), "connecting", "ready"])
    assert await open_on_launch(voice, core, journal, ready_timeout_s=5, poll_s=0.01) == "welcomed"
    assert len(logged(journal, "voice.launch_opening.health_unreachable")) == 1
    assert voice.opened == ["launch"] and core.requests == [("voice", True)]


async def test_only_a_voice_that_already_opened_in_this_launch_keeps_a_restarted_voice_at_rest():
    journal, voice, core = RecordingJournal(), Voice(), Core(["ready"], voice_opened=True)
    assert await open_on_launch(voice, core, journal, ready_timeout_s=1, poll_s=0.01) == "already_opened"
    assert voice.opened == [] and core.requests == []
    assert logged(journal, "voice.launch_opening.skipped")[0]["reason"] == "already_opened"


async def test_a_voice_that_cannot_open_still_asks_for_the_written_welcome():
    """Elle ne se dit pas ouverte : une Voix relancée plus tard pourra encore s'ouvrir d'elle-même."""

    journal, voice, core = RecordingJournal(), Voice(VoiceLifecycleState.BACKGROUND), Core(["ready"])
    assert await open_on_launch(voice, core, journal, ready_timeout_s=1, poll_s=0.01) == "welcomed"
    assert core.requests == [("voice", False)]
    assert logged(journal, "voice.launch_opening.not_opened")[0]["code"] == "launch_opening_not_opened"
    assert logged(journal, "voice.launch_opening.welcome_requested")[0]["spoken"] is False


async def test_a_refused_welcome_returns_cores_code_and_is_journaled():
    refusal = CoreProtocolError(409, "assistant_welcome_not_ready", "the Symphonia connection is reconnecting")
    journal, voice, core = RecordingJournal(), Voice(subscribed=False), Core(["ready"], refusal=refusal)
    assert await open_on_launch(voice, core, journal, ready_timeout_s=1, poll_s=0.01) == "assistant_welcome_not_ready"
    assert logged(journal, "voice.launch_opening.not_subscribed")[0]["code"] == "launch_opening_not_subscribed"
    assert logged(journal, "voice.launch_opening.welcome_failed")[0]["code"] == "assistant_welcome_not_ready"


async def test_an_opening_that_never_ends_is_bounded_and_the_welcome_is_still_asked():
    class Stuck(Voice):
        runtime = SimpleNamespace(state=VoiceLifecycleState.CONNECTING)

        async def open_unattended(self, trigger: str) -> VoiceLifecycleState:
            self.opened.append(trigger)
            await asyncio.Event().wait()

    journal, voice, core = RecordingJournal(), Stuck(), Core(["ready"])
    assert await open_on_launch(voice, core, journal, ready_timeout_s=1, poll_s=0.01, open_timeout_s=0.1) == "welcomed"
    [row] = logged(journal, "voice.launch_opening.not_opened")
    assert row["code"] == "launch_opening_open_timeout" and row["state"] == "connecting"
    assert core.requests == [("voice", False)]
    assert logged(journal, "voice.launch_opening.welcome_requested")[0]["spoken"] is False


def test_the_bounds_are_the_contract_ones():
    assert assistant_opening.READY_TIMEOUT_S == 90.0 and assistant_opening.SUBSCRIBE_TIMEOUT_S == 10.0
    assert assistant_opening.OPEN_TIMEOUT_S == 60.0
