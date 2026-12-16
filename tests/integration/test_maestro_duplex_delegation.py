"""Maestro en Duplex : GPT-Live réflexe, le PA de Symphonia seul Core (D04 révisée, Slice 02 de la tâche
`maestro-duplex-live11-custom-voices` ; `docs/symphonia-assistant-mode.md` §§ 3, 5 bis).

Composition réelle sauf les deux bouts : un faux fil GPT-Live en mémoire (`LiveWire`) et un faux Symphonia
(`tests/fakes/fake_symphonia.py`). Entre les deux, tout est de production :

    LiveFrontendSession (règles de Maestro) → LiveDelegationController → LocalCoreClient (HTTP)
      → LocalProtocolServer (`brain-turns`, mode assistant) → BrainOrchestrator
      → SymphoniaPersonalAssistantBrainBackend → faux Symphonia (le PA)
    et retour : `brain.speech.requested` sur le bus de Core → `LiveFrontendSession.speak` → `session.commentary.append`.

L'ordonnanceur de parole (SpeechScheduler) est la seule pièce remplacée sur le retour : le test lit la demande de
parole sur le bus de Core et appelle `speak` comme lui ; sa politique (péremption, abandon) est la même qu'en
`continuous_brain` et prouvée ailleurs, sauf le cas `live:` vérifié en fin de fichier.

Scénarios : salut (réflexe, rien au PA, trace locale), question privée et demande d'action (un tour PA, aucune
confirmation avant le résultat), clarification, double événement de délégation, panne de Core (indisponibilité dite,
rien de simulé), reconnexion (même conversation PA), accueil du PA, voie spéculative refusée, résultat tardif d'un
tour abandonné jamais dit.
"""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass, field

from aiohttp.test_utils import TestServer
import pytest

from jarvis.core.v2_app import JarvisCoreApplication
from jarvis.domain.live_prompt import LIVE_OPERATING_RULES, MAESTRO_LIVE_OPERATING_RULES
from jarvis.domain.speech_presentation import SpeechCandidateStatus
from jarvis.domain.symphonia_assistant import (
    ASSISTANT_MODE_ENV, LOCAL_BRAIN_REFUSED, SYMPHONIA_URL_ENV, ConnectionState, resolve_assistant_mode,
)
from jarvis.domain.v2 import BrainTurnInput, BrainTurnSource, SpeechKind, SpeechRequest
from jarvis.protocol.client import CoreProtocolError, LocalCoreClient
from jarvis.protocol.server import LocalProtocolServer
from jarvis.runtime.live_delegation import NOT_HEARD_NOTICE, UNAVAILABLE_NOTICE, UNCERTAIN_NOTICE
from jarvis.runtime.live_frontend_session import LiveFrontendSession
from jarvis.runtime.voice_composition import resolve_voice_composition
from jarvis.v2_config import DEFAULT_LIVE_MODEL
from tests.fakes.fake_symphonia import FakeSymphonia, TurnScript
from tests.integration.test_live_duplex_session import LiveWire
from tests.unit.test_symphonia_brain_backend import backend_for, dispatches

TOKEN = "t" * 48
AUDIBLE = base64.b64encode(b"\0\x10" * 240).decode()
GREETING_LAUNCH = "jvl_0123456789abcdef"


class Journal:
    def __init__(self) -> None:
        self.rows: list[tuple[str, str, dict]] = []

    def emit(self, kind: str, message: str, *, level: str = "info", data=None) -> None:  # noqa: ANN001
        self.rows.append((kind, level, dict(data or {})))

    def of(self, kind: str) -> list[dict]:
        return [data for row_kind, _level, data in self.rows if row_kind == kind]

    def delegation(self, status: str) -> list[dict]:
        return [data for data in self.of("voice.live.delegation") if data["status"] == status]


async def until(predicate, timeout: float = 5.0) -> None:  # noqa: ANN001
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.01)


@dataclass
class Maestro:
    symphonia: FakeSymphonia
    core: JarvisCoreApplication
    client: LocalCoreClient
    conversation_id: str
    events: asyncio.Queue
    speech: list = field(default_factory=list)

    async def speech_for(self, correlation_id: str, timeout: float = 5.0) -> SpeechRequest:
        """La demande de parole que Core publie pour ce tour (`brain.speech.requested`), comme l'ordonnanceur la lit."""
        async with asyncio.timeout(timeout):
            while True:
                for payload in self.speech:
                    if payload.get("correlation_id") == correlation_id:
                        return SpeechRequest.from_payload(payload)
                envelope = await self.events.get()
                if envelope.message_type == "brain.speech.requested":
                    self.speech.append(dict(envelope.payload))


@pytest.fixture
async def maestro(tmp_path):
    symphonia = FakeSymphonia()
    symphonia.max_wait_s = 0.2
    await symphonia.start()
    backend, core_journal = backend_for(symphonia, tmp_path)
    core = JarvisCoreApplication(data_root=tmp_path / "data", brain_backend=backend, diagnostics=core_journal)
    await core.start()
    mode = resolve_assistant_mode(environ={ASSISTANT_MODE_ENV: "symphonia", SYMPHONIA_URL_ENV: symphonia.origin})
    server = TestServer(LocalProtocolServer(core, host="127.0.0.1", port=0, token=TOKEN,
                                            assistant_status=backend.assistant_status, assistant_mode=mode)._app())
    await server.start_server()
    client = LocalCoreClient(host="127.0.0.1", port=server.port, token=TOKEN)
    events = core.events.subscribe(max_queue=512)
    try:
        await backend.start_connection()
        await until(lambda: backend.connection.state is ConnectionState.READY)
        conversation_id = (await core.sessions.current()).binding.conversation_id
        yield Maestro(symphonia, core, client, conversation_id, events)
    finally:
        core.events.unsubscribe(events)
        await client.close()
        await server.close()
        await core.stop()
        await backend.close()
        await symphonia.stop()


@dataclass
class Live:
    session: LiveFrontendSession
    wire: LiveWire
    journal: Journal
    reader: asyncio.Task
    clock_ms: int = 0

    def _interval(self) -> dict:
        self.clock_ms += 100
        return {"start_ms": self.clock_ms, "end_ms": self.clock_ms + 50}

    def user(self, text: str) -> None:
        self.wire.push({"type": "session.input_transcript.delta", "delta": text, **self._interval()})

    def model(self, text: str) -> None:
        self.wire.push({"type": "session.output_transcript.delta", "delta": text, **self._interval()})
        self.wire.push({"type": "session.output_audio.delta", "delta": AUDIBLE})

    def delegate(self, delegation_id: str) -> None:
        self.wire.push({"type": "session.delegation.created", "offset_ms": self.clock_ms,
                        "delegation": {"id": delegation_id, "type": "delegation", "target": "client"}})

    def appends(self, channel: str = "commentary") -> list[dict]:
        return [message for message in self.wire.sent if message["type"] == f"session.{channel}.append"]

    async def settle(self) -> None:
        """Laisser le lecteur avaler ce que le fil a poussé."""
        await until(lambda: self.wire.incoming.empty())
        await asyncio.sleep(0.05)

    async def close(self) -> None:
        await self.session.close()
        await asyncio.gather(self.reader, return_exceptions=True)


async def open_live(maestro: Maestro, client=None) -> Live:  # noqa: ANN001
    """Une séance Duplex du mode assistant, composée par le résolveur unique comme la Voix la compose."""
    composition = resolve_voice_composition({}, environ={ASSISTANT_MODE_ENV: "symphonia",
                                                         SYMPHONIA_URL_ENV: maestro.symphonia.origin})
    wire = LiveWire()
    session = await LiveFrontendSession.connect(
        api_key="unused", voice="marin", context={}, connector=lambda: asyncio.sleep(0, result=wire),
        poll_interval_s=.005, architecture_config=composition.selection.config,
        assistant_mode=composition.assistant_mode)
    journal = Journal()
    await session.attach_core(client or maestro.client, maestro.conversation_id, journal=journal)

    async def drain():
        async for _ in session.events():
            pass

    return Live(session, wire, journal, asyncio.create_task(drain()))


def correlation(maestro: Maestro, delegation_id: str) -> str:
    return f"live:{maestro.conversation_id}:{delegation_id}"


# ====================================================================== composition et règles


async def test_the_assistant_live_session_starts_on_live_1_1_with_the_maestro_rules(maestro):
    live = await open_live(maestro)
    try:
        start = live.wire.sent[0]
        assert start["type"] == "session.start" and start["session"]["model"] == DEFAULT_LIVE_MODEL
        assert start["session"]["instructions"].startswith(MAESTRO_LIVE_OPERATING_RULES)
        assert LIVE_OPERATING_RULES not in start["session"]["instructions"]
        assert start["session"]["delegation"] == {"type": "client"}
        evidence = live.journal.of("voice.prompt")[0]
        assert evidence["program_id"] == "voice.duplex.openai.assistant.session"
        assert live.session._delegations.brain_orchestration is True  # jamais la voie spéculative
        # S9 : la configuration réellement envoyée est tracée, sans contenu ni secret.
        (config,) = live.journal.of("voice.live.session_config")
        assert config["model"] == DEFAULT_LIVE_MODEL and config["turn_detection"] == "provider_managed"
        assert config["instructions_chars"] == len(start["session"]["instructions"]) and config["delegation"] == "client"
        assert config["assistant_mode"] is True and "api_key" not in str(config) and "instructions" not in config
    finally:
        await live.close()


async def test_local_duplex_keeps_the_jarvis_rules():
    wire = LiveWire()
    session = await LiveFrontendSession.connect(api_key="unused", voice="marin", context={},
                                                connector=lambda: asyncio.sleep(0, result=wire))
    try:
        assert wire.sent[0]["session"]["instructions"].startswith(LIVE_OPERATING_RULES)
    finally:
        await session.close()


# ====================================================================== réflexe (Q3)


async def test_a_greeting_is_a_reflex_kept_in_the_local_trace_and_never_sent_to_the_pa(maestro):
    live = await open_live(maestro)
    try:
        live.user("Bonjour Maestro.")
        live.model("Bonjour ! Je t'écoute.")
        await live.settle()
        live.user("Merci.")  # la personne reparle après la réponse : l'échange réflexe est clos
        await live.settle()
        await live.session.flush_observations()
        snapshot = (await maestro.core.voice_ledger.snapshot(maestro.conversation_id))["snapshot"]
    finally:
        await live.close()

    assert dispatches(maestro.symphonia) == []  # rien au PA
    assert not await maestro.core.conversations.list_turns(maestro.conversation_id)  # aucun tour de cerveau
    assert live.journal.of("voice.live.delegation") == []
    reflex = live.journal.of("voice.live.exchange")[0]
    assert reflex["kind"] == "reflex" and reflex["answered_without_delegation"] is True
    assert reflex["delegated"] is False and reflex["delegation_ids"] == [] and reflex["reflex_count"] == 1
    assert reflex["user_text"] == "Bonjour Maestro." and reflex["model_text"] == "Bonjour ! Je t'écoute."
    assert isinstance(reflex["response_ms"], int) and isinstance(reflex["first_audio_ms"], int)
    # La trace locale de Maestro garde aussi l'observation canonique (registre vocal de Core, jamais le PA).
    assert any(user["text"].startswith("Bonjour Maestro.") for user in snapshot["users"])
    assert not live.appends()  # aucun append : Maestro n'a rien injecté


# ====================================================================== tours délégués


async def test_a_private_question_reaches_the_pa_once_and_its_answer_is_spoken_on_the_same_delegation(maestro):
    live = await open_live(maestro)
    try:
        live.user("Quel est mon prochain rendez-vous ?")
        live.delegate("deleg-1")
        live.model("Je demande à l'assistant.")
        await until(lambda: len(dispatches(maestro.symphonia)) == 1)
        request = await maestro.speech_for(correlation(maestro, "deleg-1"))
        await live.session.speak(request)
        await live.settle()
    finally:
        await live.close()

    [sent] = dispatches(maestro.symphonia)
    assert sent["body"]["message"] == "Quel est mon prochain rendez-vous ?"
    assert sent["body"]["client_request_id"] == f"jarvis:{correlation(maestro, 'deleg-1')}"
    [answer] = live.appends()
    assert answer["delegation_id"] == "deleg-1" and answer["content"] == TurnScript().answer
    statuses = [data["status"] for data in live.journal.of("voice.live.delegation") if data["status"] != "first_audio"]
    assert statuses == ["offered", "brain_turn_submitted", "pa_result"]
    submitted = live.journal.delegation("brain_turn_submitted")[0]
    assert submitted["correlation_id"] == correlation(maestro, "deleg-1") and submitted["request_chars"] > 0
    assert isinstance(submitted["submit_ms"], int)
    result = live.journal.delegation("pa_result")[0]
    assert isinstance(result["pa_result_ms"], int) and result["delegation_scoped"] is True
    assert {data["phase"] for data in live.journal.delegation("first_audio")} >= {"ack"}
    exchanges = live.journal.of("voice.live.exchange")
    assert exchanges[0]["kind"] == "delegated" and exchanges[0]["delegation_ids"] == ["deleg-1"]
    assert exchanges[0]["answered_without_delegation"] is False
    assert all(item["kind"] != "reflex" for item in exchanges)


async def test_an_action_request_is_one_pa_turn_and_nothing_confirms_it_before_the_result(maestro):
    done = "C'est fait : le mail à Paul est parti."
    maestro.symphonia.answer = lambda text: TurnScript(answer=done, delay_s=0.3)
    live = await open_live(maestro)
    try:
        live.user("Envoie un mail à Paul pour décaler la réunion.")
        live.delegate("deleg-action")
        live.model("Je transmets à l'assistant.")
        await until(lambda: len(dispatches(maestro.symphonia)) == 1)
        await live.settle()
        before_result = live.appends()
        request = await maestro.speech_for(correlation(maestro, "deleg-action"))
        await live.session.speak(request)
    finally:
        await live.close()

    assert before_result == []  # Maestro n'a rien affirmé tant que le PA n'avait pas répondu
    assert [append["content"] for append in live.appends()] == [done]
    assert live.appends()[0]["delegation_id"] == "deleg-action"
    assert len(dispatches(maestro.symphonia)) == 1


async def test_a_clarification_is_a_reflex_then_the_completed_request_goes_once_to_the_pa(maestro):
    live = await open_live(maestro)
    try:
        live.user("Envoie un message.")
        live.model("À qui ?")
        await live.settle()
        live.user(" À Paul.")
        live.delegate("deleg-clarified")
        await until(lambda: len(dispatches(maestro.symphonia)) == 1)
        await live.settle()
    finally:
        await live.close()

    [sent] = dispatches(maestro.symphonia)
    assert sent["body"]["message"] == "Envoie un message. À Paul."  # la demande entière, une fois
    kinds = [item["kind"] for item in live.journal.of("voice.live.exchange")]
    assert kinds == ["reflex", "delegated"]


async def test_a_speech_publication_never_rides_the_delegation_of_the_last_turn(maestro):
    """Slice 07 (E2E scenario 3): Core ties a Speech publication to the person's LAST turn (its current source), which
    may be about something else. It must reach Live in session context (`delegation_id: null`), framed, and never be
    counted as that delegation's result."""
    from jarvis.domain.speech_bridge import LIVE_SPEAK_FRAME, Delivery, publication_work_id

    live = await open_live(maestro)
    try:
        live.user("Ajoute du sucre vanillé à ma liste.")
        live.delegate("deleg-other")
        live.model("Je demande à l'assistant.")
        await until(lambda: len(dispatches(maestro.symphonia)) == 1)
        answer = await maestro.speech_for(correlation(maestro, "deleg-other"))
        await live.session.speak(answer)
        report = SpeechRequest(conversation_id=maestro.conversation_id, text="La facture 42 est introuvable.",
                               kind=SpeechKind.RESULT, correlation_id=correlation(maestro, "deleg-other"),
                               work_id=publication_work_id(Delivery.SPEAK, "mann_" + "3" * 32))
        await live.session.speak(report)
        await live.settle()
    finally:
        await live.close()

    first, publication = live.appends()
    assert first["delegation_id"] == "deleg-other"
    assert publication["delegation_id"] is None
    assert publication["content"] == LIVE_SPEAK_FRAME + "La facture 42 est introuvable."
    assert len(live.journal.delegation("pa_result")) == 1  # the publication is not a delegation result


async def test_a_repeated_delegation_event_is_one_pa_turn(maestro):
    live = await open_live(maestro)
    try:
        live.user("Qu'est-ce que j'ai demain ?")
        live.delegate("deleg-twice")
        live.delegate("deleg-twice")
        await until(lambda: len(dispatches(maestro.symphonia)) == 1)
        await maestro.speech_for(correlation(maestro, "deleg-twice"))
        await asyncio.sleep(0.2)
    finally:
        await live.close()

    assert len(dispatches(maestro.symphonia)) == 1
    assert len(live.journal.delegation("offered")) == 1 and len(live.journal.delegation("duplicate")) == 1
    assert len(live.journal.delegation("brain_turn_submitted")) == 1


async def test_a_delegation_before_any_words_is_dropped_without_a_notice(maestro):
    live = await open_live(maestro)
    try:
        live.delegate("deleg-early")  # la personne n'a encore rien dit : rien à transmettre, rien à redemander
        live.delegate("deleg-early")
        await until(lambda: any(data["status"] == "empty_request_nothing_said"
                                for data in live.journal.of("voice.live.delegation")))
        await live.settle()
        await asyncio.sleep(0.2)
    finally:
        await live.close()

    assert dispatches(maestro.symphonia) == [] and live.appends() == []
    assert [data["status"] for data in live.journal.of("voice.live.delegation")] == [
        "offered", "duplicate", "empty_request_nothing_said"]


async def test_a_delegation_with_lost_words_is_never_sent_and_gpt_live_is_told_once(maestro):
    live = await open_live(maestro)
    try:
        live.session._user_spoke_since_delegation = True  # la personne a parlé, sa demande est perdue
        live.delegate("deleg-empty")  # aucune transcription retenue : rien à transmettre
        live.delegate("deleg-empty")
        await until(lambda: live.appends())
        await live.settle()
        await asyncio.sleep(0.2)
    finally:
        await live.close()

    assert dispatches(maestro.symphonia) == []
    assert not await maestro.core.conversations.list_turns(maestro.conversation_id)
    assert [(item["delegation_id"], item["content"]) for item in live.appends()] == [("deleg-empty", NOT_HEARD_NOTICE)]
    assert [data["status"] for data in live.journal.of("voice.live.delegation")] == [
        "offered", "duplicate", "empty_request", "empty_request_notice_appended"]


class FailingCore:
    """Le vrai client de Core pour tout, sauf l'envoi du tour, qui échoue comme demandé."""

    def __init__(self, client: LocalCoreClient, failure: BaseException) -> None:
        self._client, self.failure, self.submitted = client, failure, 0

    def __getattr__(self, name: str):
        return getattr(self._client, name)

    async def submit_brain_turn(self, *args, **kwargs):
        self.submitted += 1
        raise self.failure


@pytest.mark.parametrize("failure, notice, status", [
    (CoreProtocolError(503, "core_stopping", "Core is stopping"), UNAVAILABLE_NOTICE, "core_stopping"),
    (ConnectionRefusedError("refused"), UNAVAILABLE_NOTICE, "rejected"),
    (TimeoutError(), UNCERTAIN_NOTICE, "rejected"),
], ids=["core_stopping_503", "connection_refused", "timeout_uncertain"])
async def test_core_unavailable_is_said_on_the_delegation_and_nothing_is_simulated(maestro, failure, notice, status):
    failing = FailingCore(maestro.client, failure)
    live = await open_live(maestro, client=failing)
    try:
        live.user("Quel temps fera-t-il demain ?")
        live.delegate("deleg-down")
        await until(lambda: live.appends())
        await live.settle()
    finally:
        await live.close()

    assert failing.submitted == 1 and dispatches(maestro.symphonia) == []
    [said] = live.appends()
    assert said == {**said, "delegation_id": "deleg-down", "content": notice}
    [trace] = live.journal.delegation(status)
    assert trace["certain"] is (notice == UNAVAILABLE_NOTICE)
    assert live.journal.delegation("unavailable_notice_appended")
    assert live.journal.delegation("brain_turn_submitted") == []


async def test_a_reconnection_keeps_the_same_pa_conversation_and_a_late_answer_is_still_said(maestro):
    maestro.symphonia.answer = lambda text: TurnScript(answer=f"Réponse à : {text}", delay_s=0.3)
    first = await open_live(maestro)
    try:
        first.user("Résume mes mails.")
        first.delegate("deleg-before")
        await until(lambda: len(dispatches(maestro.symphonia)) == 1)
    finally:
        await first.close()  # la séance GPT-Live tombe ; le tour du PA continue
    second = await open_live(maestro)
    try:
        second.user("Et mon agenda ?")
        second.delegate("deleg-after")
        await until(lambda: len(dispatches(maestro.symphonia)) == 2)
        for delegation in ("deleg-before", "deleg-after"):
            await second.session.speak(await maestro.speech_for(correlation(maestro, delegation)))
    finally:
        await second.close()

    sent = dispatches(maestro.symphonia)
    assert len({item["body"]["maestro_session_id"] for item in sent}) == 1  # même Maestro Session, même fil du PA
    assert [item["body"]["client_request_id"] for item in sent] == [
        f"jarvis:{correlation(maestro, 'deleg-before')}", f"jarvis:{correlation(maestro, 'deleg-after')}"]
    turns = await maestro.core.conversations.list_turns(maestro.conversation_id)
    assert [turn.content for turn in turns if turn.kind.value == "user"] == ["Résume mes mails.", "Et mon agenda ?"]
    # La réponse d'avant la reconnexion part en contexte de session (délégation inconnue du nouveau fournisseur).
    assert [(item["delegation_id"], item["content"]) for item in second.appends()] == [
        (None, "Réponse à : Résume mes mails."), ("deleg-after", "Réponse à : Et mon agenda ?")]


async def test_the_pa_welcome_is_spoken_under_duplex_in_session_context(maestro):
    live = await open_live(maestro)
    try:
        greeting = f"greeting:{GREETING_LAUNCH}"
        await maestro.core.brain.submit(BrainTurnInput(conversation_id=maestro.conversation_id, text="accueil",
                                                       correlation_id=greeting, source=BrainTurnSource.SYSTEM))
        await live.session.speak(await maestro.speech_for(greeting))
        await live.settle()
    finally:
        await live.close()

    assert maestro.symphonia.greetings and dispatches(maestro.symphonia)[0]["body"].get("kind") == "greeting"
    [welcome] = live.appends()
    assert welcome["delegation_id"] is None and welcome["content"] == maestro.symphonia.greeting_script.answer
    assert live.journal.delegation("pa_result") == []  # un accueil n'est pas la réponse d'une délégation
    assert [item["kind"] for item in live.journal.of("voice.live.exchange")] in ([], ["relayed"])


# ====================================================================== voies fermées


async def test_the_speculative_back_brain_path_stays_refused_by_core(maestro):
    with pytest.raises(CoreProtocolError) as refused:
        await maestro.client.submit_back_brain_task(maestro.conversation_id, scope="speculative_analysis",
                                                    session_id="s", delegation_id="d")
    assert refused.value.status == 409 and refused.value.code == LOCAL_BRAIN_REFUSED


async def test_a_late_answer_of_an_abandoned_live_turn_is_never_spoken():
    """Le cas `live:` de la mémoire des tours abandonnés de l'ordonnanceur (même règle qu'en `continuous_brain`)."""
    from tests.unit.test_thinking_turn_abandon import CancellingCore
    from tests.unit.test_v2_speech_scheduler import (
        FakeVoiceSession, RecordingJournal, build_scheduler, busy_surface, speech_envelope,
    )

    core, session, journal = CancellingCore(), FakeVoiceSession(), RecordingJournal()
    scheduler = build_scheduler(core, session, journal=journal)
    await busy_surface(scheduler)
    turn = "live:conversation:deleg-abandoned"
    await scheduler.abandon_turn(turn)
    await scheduler.handle_core_event(speech_envelope("Votre rendez-vous est à 9 heures.", kind=SpeechKind.RESULT,
                                                      correlation_id=turn))
    assert scheduler.pending_count == 0
    decided = [event for event in journal.of("voice.speech.presentation_decided")
               if event["data"]["reason"] == "turn_abandoned"]
    assert decided and decided[-1]["data"]["status"] == SpeechCandidateStatus.SUPERSEDED.value
