"""Maestro en Duplex : la voix CONVERSE seulement (maestro-fluid-conversation, Slice 12, G1 et G2).

Composition réelle sauf les deux bouts : un faux fil GPT-Live en mémoire (`LiveWire`) et un faux Symphonia
(`tests/fakes/fake_symphonia.py`). Entre les deux, tout est de production :

    LiveFrontendSession (règles de Maestro v4, aucune délégation déclarée) → LiveUtteranceSender → LocalCoreClient (HTTP)
      → LocalProtocolServer (`…/utterances`, mode assistant) → SymphoniaPersonalAssistantBrainBackend (`UtteranceOutbox`)
      → faux Symphonia (`POST /api/maestro/sessions/<id>/utterances`, le PA et Speech y reçoivent le tour)

La voix ne délègue ni ne transmet : chaque tour de parole fini part tel quel, une fois, avec un `utterance_id` stable
(`live:<séance>:<n>`) ; ce que Symphonia (Speech) publie revient par `brain.speech.requested` → `LiveFrontendSession.speak`
(`session.commentary.append` de séance, jamais sur une délégation).

Scénarios : `session.start` sans délégation, tour coupé au silence, tour coupé quand la voix répond, mots pendant l'envoi =
tour suivant, rejeu de transport (même id), Core indisponible (`utterance_failed`), délégation du fournisseur ignorée, parole de
Speech dite sans comptabilité de tour, accueil, voie spéculative refusée, résultat tardif d'un tour abandonné jamais dit.
"""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass, field

from aiohttp.test_utils import TestServer
import pytest

from jarvis.core.v2_app import JarvisCoreApplication
from jarvis.domain.live_prompt import LIVE_OPERATING_RULES
from tests import support_maestro_identity as fake_identity
from jarvis.domain.speech_presentation import SpeechCandidateStatus
from jarvis.domain.symphonia_assistant import (
    ASSISTANT_MODE_ENV, LOCAL_BRAIN_REFUSED, SYMPHONIA_URL_ENV, ConnectionState, resolve_assistant_mode,
)
from jarvis.domain.v2 import BrainTurnInput, BrainTurnSource, SpeechKind, SpeechRequest
from jarvis.protocol.client import CoreProtocolError, LocalCoreClient
from jarvis.protocol.server import LocalProtocolServer
from jarvis.runtime.live_frontend_session import LiveFrontendSession
from jarvis.runtime.voice_composition import resolve_voice_composition
from jarvis.v2_config import DEFAULT_LIVE_MODEL
from tests.fakes.fake_symphonia import FakeSymphonia, TurnScript
from tests.integration.test_live_duplex_session import LiveWire
from tests.unit.test_symphonia_brain_backend import backend_for, dispatches

TOKEN = "t" * 48
QUIET_S = 0.15
AUDIBLE = base64.b64encode(b"\0\x10" * 240).decode()
GREETING_LAUNCH = "jvl_0123456789abcdef"


class Journal:
    def __init__(self) -> None:
        self.rows: list[tuple[str, str, dict]] = []

    def emit(self, kind: str, message: str, *, level: str = "info", data=None) -> None:  # noqa: ANN001
        self.rows.append((kind, level, dict(data or {})))

    def of(self, kind: str) -> list[dict]:
        return [data for row_kind, _level, data in self.rows if row_kind == kind]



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
        assistant_mode=composition.assistant_mode,
        identity=fake_identity.identity())
    journal = Journal()
    await session.attach_core(client or maestro.client, maestro.conversation_id, journal=journal)
    session._utterances.quiet_s = QUIET_S  # le vrai silence (1,2 s) ralentirait chaque scénario

    async def drain():
        async for _ in session.events():
            pass

    return Live(session, wire, journal, asyncio.create_task(drain()))




async def utterances_at_symphonia(maestro: Maestro, count: int) -> list[dict]:
    await until(lambda: len(maestro.symphonia.utterances) >= count)
    return list(maestro.symphonia.utterances)


# ====================================================================== composition et règles


async def test_the_assistant_live_session_starts_without_delegation_on_the_v4_rules(maestro):
    live = await open_live(maestro)
    try:
        start = live.wire.sent[0]
        assert start["type"] == "session.start" and start["session"]["model"] == DEFAULT_LIVE_MODEL
        assert start["session"]["instructions"].startswith(fake_identity.RULES)
        assert LIVE_OPERATING_RULES not in start["session"]["instructions"]
        assert "delegation" not in start["session"], "G1 : la voix converse, aucune délégation n'est déclarée"
        evidence = live.journal.of("voice.prompt")[0]
        assert evidence["program_id"] == "symphonia.maestro_identity"
        assert live.session._delegations is None and live.session._utterances is not None
        (config,) = live.journal.of("voice.live.session_config")
        assert config["model"] == DEFAULT_LIVE_MODEL and config["turn_detection"] == "provider_managed"
        assert config["instructions_chars"] == len(start["session"]["instructions"]) and config["delegation"] == "none"
        assert config["assistant_mode"] is True and "api_key" not in str(config) and "instructions" not in config
        assert config["prompt_ids"], "the prompt ids sent are traced"
    finally:
        await live.close()


async def test_local_duplex_keeps_the_jarvis_rules_and_its_client_delegation():
    wire = LiveWire()
    session = await LiveFrontendSession.connect(api_key="unused", voice="marin", context={},
                                                connector=lambda: asyncio.sleep(0, result=wire))
    try:
        assert wire.sent[0]["session"]["instructions"].startswith(LIVE_OPERATING_RULES)
        assert wire.sent[0]["session"]["delegation"] == {"type": "client"}
    finally:
        await session.close()


# ====================================================================== le tour de parole part tel quel


async def test_a_finished_turn_is_cut_after_the_quiet_and_sent_once_verbatim(maestro):
    live = await open_live(maestro)
    try:
        live.user("Quel est mon ")
        live.user("prochain rendez-vous ?")
        await live.settle()
        assert maestro.symphonia.utterances == [], "the turn is not over before the quiet"
        [sent] = await utterances_at_symphonia(maestro, 1)
        await asyncio.sleep(QUIET_S * 3)  # nothing more is sent for the same words
    finally:
        await live.close()

    assert len(maestro.symphonia.utterances) == 1 and maestro.symphonia.utterance_posts == 1
    assert sent["text"] == "Quel est mon prochain rendez-vous ?" and sent["end_reason"] == "quiet"
    assert sent["utterance_id"] == f"live:{live.session.session_id}:1"
    assert sent["started_at"].endswith("Z") and sent["ended_at"].endswith("Z") and sent["started_at"] <= sent["ended_at"]
    [trace] = live.journal.of("voice.live.utterance_sent")
    assert trace["utterance_id"] == sent["utterance_id"] and trace["end_reason"] == "quiet" and trace["outcome"] == "accepted"
    assert trace["chars"] == len(sent["text"]) and trace["quiet_ms"] >= QUIET_S * 1000 * 0.9
    assert isinstance(trace["send_ms"], int) and trace["attempts"] == 1
    # Nothing of the delegation world: no brain turn, no PA message from Jarvis, no Core turn.
    assert dispatches(maestro.symphonia) == []
    assert not await maestro.core.conversations.list_turns(maestro.conversation_id)
    assert live.journal.of("voice.live.delegation") == [] and not live.appends()


async def test_the_words_after_the_cut_open_the_next_utterance(maestro):
    live = await open_live(maestro)
    try:
        live.user("Envoie un message.")
        await live.settle()
        await asyncio.sleep(0.4)  # the quiet closed the first turn
        live.model("À qui ?")
        await live.settle()
        live.user(" À Paul.")
        await live.settle()
        first, second = await utterances_at_symphonia(maestro, 2)
    finally:
        await live.close()

    assert first["text"] == "Envoie un message." and second["text"] == "À Paul."
    assert [first["utterance_id"], second["utterance_id"]] == [f"live:{live.session.session_id}:1",
                                                               f"live:{live.session.session_id}:2"]


async def test_the_voice_starting_to_answer_cuts_the_turn_before_the_quiet(maestro):
    live = await open_live(maestro)
    live.session._utterances.quiet_s = 30.0  # only the voice can close this turn
    try:
        live.user("Bonjour Maestro.")
        await live.settle()
        await asyncio.sleep(0.4)
        live.model("Bonjour, je vous écoute.")
        await live.settle()
        [sent] = await utterances_at_symphonia(maestro, 1)
    finally:
        await live.close()

    assert sent["text"] == "Bonjour Maestro." and sent["end_reason"] == "voice_answered"


async def test_words_spoken_while_a_turn_is_being_sent_start_the_next_utterance(maestro):
    release = asyncio.Event()
    real = maestro.client.submit_utterance

    class SlowCore:
        def __getattr__(self, name):
            return getattr(maestro.client, name)

        async def submit_utterance(self, *args, **kwargs):
            await release.wait()
            return await real(*args, **kwargs)

    live = await open_live(maestro, client=SlowCore())
    try:
        live.user("Crée un dossier Factures.")
        await live.settle()
        await until(lambda: live.session._utterances._queue)  # cut, send held back
        live.user(" Et un autre pour les devis.")
        await live.settle()
        assert maestro.symphonia.utterances == []
        release.set()
        first, second = await utterances_at_symphonia(maestro, 2)
    finally:
        release.set()
        await live.close()

    assert first["text"] == "Crée un dossier Factures." and second["text"] == "Et un autre pour les devis."


async def test_nothing_is_sent_for_an_empty_turn(maestro):
    live = await open_live(maestro)
    try:
        live.user("   ")
        live.user("")
        await live.settle()
        await asyncio.sleep(QUIET_S * 3)
    finally:
        await live.close()

    assert maestro.symphonia.utterance_posts == 0 and live.journal.of("voice.live.utterance_sent") == []


async def test_the_session_closing_sends_what_the_person_just_said(maestro):
    live = await open_live(maestro)
    live.session._utterances.quiet_s = 30.0
    try:
        live.user("Note pour demain : appeler Paul.")
        await live.settle()
    finally:
        await live.close()
    [sent] = await utterances_at_symphonia(maestro, 1)
    assert sent["text"] == "Note pour demain : appeler Paul." and sent["end_reason"] == "session_closed"


async def test_a_transport_loss_replays_the_same_id_and_symphonia_sees_one_turn(maestro):
    maestro.symphonia.drop_utterance_responses = 1  # the first answer is lost AFTER Symphonia recorded the turn
    live = await open_live(maestro)
    try:
        live.user("Ajoute du sucre vanillé à ma liste.")
        [sent] = await utterances_at_symphonia(maestro, 1)
        await until(lambda: maestro.symphonia.utterance_posts >= 2)
        await until(lambda: live.journal.of("voice.live.utterance_sent"))
    finally:
        await live.close()

    assert len(maestro.symphonia.utterances) == 1 and maestro.symphonia.utterance_posts == 2
    posted = [item["body"]["utterance_id"] for item in maestro.symphonia.requests if item["path"].endswith("/utterances")]
    assert posted == [sent["utterance_id"]] * 2, "the retry reuses the id: Symphonia replays, never a second turn"


async def test_a_symphonia_refusal_is_never_retried(maestro):
    maestro.symphonia.utterance_refusals = [(409, "maestro_session_closed")]
    live = await open_live(maestro)
    try:
        live.user("Bonjour.")
        await until(lambda: maestro.symphonia.utterance_posts == 1)
        await asyncio.sleep(0.5)
    finally:
        await live.close()
    assert maestro.symphonia.utterance_posts == 1 and maestro.symphonia.utterances == []


class FailingCore:
    """Le vrai client de Core pour tout, sauf l'envoi du tour de parole, qui échoue comme demandé."""

    def __init__(self, client: LocalCoreClient, failure: BaseException) -> None:
        self._client, self.failure, self.submitted = client, failure, 0

    def __getattr__(self, name: str):
        return getattr(self._client, name)

    async def submit_utterance(self, *args, **kwargs):
        self.submitted += 1
        raise self.failure


async def test_core_refusing_the_turn_is_traced_as_a_failure_and_not_retried(maestro):
    failing = FailingCore(maestro.client, CoreProtocolError(400, "utterance_text_empty", "refused"))
    live = await open_live(maestro, client=failing)
    try:
        live.user("Bonjour.")
        await until(lambda: live.journal.of("voice.live.utterance_failed"))
    finally:
        await live.close()

    [failed] = live.journal.of("voice.live.utterance_failed")
    assert failing.submitted == 1 and failed["retryable"] is False and failed["http_status"] == 400
    assert failed["utterance_id"] == f"live:{live.session.session_id}:1" and failed["end_reason"] == "quiet"
    assert maestro.symphonia.utterances == [] and live.journal.of("voice.live.utterance_sent") == []


# ====================================================================== la voix ne délègue jamais


async def test_a_delegation_from_the_provider_is_ignored(maestro):
    live = await open_live(maestro)
    try:
        live.user("Quel temps fera-t-il demain ?")
        live.delegate("deleg-1")
        live.model("Je regarde.")
        await live.settle()
        [sent] = await utterances_at_symphonia(maestro, 1)
        await asyncio.sleep(0.2)
    finally:
        await live.close()

    assert dispatches(maestro.symphonia) == [], "no brain turn from Jarvis: the person's turn went as an utterance"
    assert live.journal.of("voice.live.delegation") == []
    assert sent["text"] == "Quel temps fera-t-il demain ?"


# ====================================================================== ce que Speech publie, la voix le dit


async def test_a_speech_publication_is_said_at_once_with_no_pa_turn_bookkeeping(maestro):
    """Une publication de Speech part en contexte de séance (`delegation_id: null`), encadrée, sans qu'aucun tour du PA ne
    soit suivi : plus de « tour en vol », plus de délégation à laquelle la rattacher."""
    from jarvis.domain.speech_bridge import LIVE_SPEAK_FRAME, Delivery, publication_work_id

    live = await open_live(maestro)
    try:
        report = SpeechRequest(conversation_id=maestro.conversation_id, text="La facture 42 est introuvable.",
                               kind=SpeechKind.RESULT, correlation_id="speech:cand-1",
                               work_id=publication_work_id(Delivery.SPEAK, "mann_" + "3" * 32))
        await live.session.speak(report)
        await live.settle()
        plain = SpeechRequest(conversation_id=maestro.conversation_id, text="Votre rendez-vous est à 9 heures.",
                              kind=SpeechKind.RESULT, correlation_id=f"live:{maestro.conversation_id}:whatever")
        await live.session.speak(plain)
        await live.settle()
    finally:
        await live.close()

    publication, other = live.appends()
    assert publication["delegation_id"] is None
    assert publication["content"] == LIVE_SPEAK_FRAME + "La facture 42 est introuvable."
    assert other["delegation_id"] is None and other["content"] == "Votre rendez-vous est à 9 heures."
    assert live.journal.of("voice.live.delegation") == []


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
    assert [item["kind"] for item in live.journal.of("voice.live.exchange")] in ([], ["relayed"])


# ====================================================================== voies fermées


async def test_the_speculative_back_brain_path_stays_refused_by_core(maestro):
    with pytest.raises(CoreProtocolError) as refused:
        await maestro.client.submit_back_brain_task(maestro.conversation_id, scope="speculative_analysis",
                                                    session_id="s", delegation_id="d")
    assert refused.value.status == 409 and refused.value.code == LOCAL_BRAIN_REFUSED


async def test_core_outside_assistant_mode_refuses_utterances(tmp_path):
    core = JarvisCoreApplication(data_root=tmp_path / "data")
    await core.start()
    server = TestServer(LocalProtocolServer(core, host="127.0.0.1", port=0, token=TOKEN)._app())
    await server.start_server()
    client = LocalCoreClient(host="127.0.0.1", port=server.port, token=TOKEN)
    try:
        conversation_id = (await core.sessions.current()).binding.conversation_id
        with pytest.raises(CoreProtocolError) as refused:
            await client.submit_utterance(conversation_id, utterance_id="live:s:1", text="Bonjour", started_at="2026-12-16T11:31:02.120Z",
                                          ended_at="2026-12-16T11:31:03.000Z", end_reason="quiet")
        with pytest.raises(CoreProtocolError) as invalid:
            await client.submit_utterance(conversation_id, utterance_id="live:s:1", text="  ", started_at="2026-12-16T11:31:02.120Z",
                                          ended_at="2026-12-16T11:31:03.000Z", end_reason="quiet")
    finally:
        await client.close()
        await server.close()
        await core.stop()
    assert refused.value.status == 404 and refused.value.code == "utterances_unavailable"
    assert invalid.value.status == 400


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
