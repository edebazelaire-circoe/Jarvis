"""Backend cerveau du mode assistant Symphonia (`jarvis/adapters/symphonia_brain.py`, Slice 02).

Contre un faux Symphonia réel (aiohttp, `tests/fakes/fake_symphonia.py`) qui sert les routes du fil Maestro avec les
formes des fixtures. Ce que ces tests tiennent (`docs/symphonia-assistant-mode.md` §§ 2, 4-8, 11) :

- un tour servi par le PA : `ACCEPTED` qui nomme le PA, envoi idempotent avec écho, sondage, `COMPLETED` + parole ;
- jamais de réponse locale : Symphonia injoignable, lien absent, écho manquant donnent une parole d'erreur et un
  `FAILED` à classe stable, et l'agent du Control Center n'est jamais appelé ;
- la reprise automatique (perte de connexion, session oubliée, cookie expiré, lien neuf dans la boîte de dépôt) ;
- l'annulation qui arrête CE tour (`turn_id`), le délai du tour, la session refusée à l'envoi ;
- la composition (`_brain_backend_from_env`) et un Core réel qui sert sans `board_host` / `next_notices` ;
- les capacités locales (Slice 04) : manifeste annoncé, action dans sa propre tâche pendant que le long-poll tient le
  bail, échéance locale, action échue jamais commencée, déconnexion qui annule sans rejouer, manifeste changé qui
  remplace la session, résultat refusé oublié, un Core réel qui exécute `memory_search` par son routeur ;
- qu'aucun jeton, cookie, lien ni texte de tour n'entre au journal.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
import inspect
import json
from pathlib import Path
import socket

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer
import pytest

from jarvis.adapters.control_center_brain import ControlCenterBrainBackend
from jarvis.adapters.symphonia_brain import (
    ACTION_UNAVAILABLE_CODE,
    SymphoniaPersonalAssistantBrainBackend,
    SymphoniaTimings,
)
from jarvis.domain.symphonia_assistant import (
    ASSISTANT_MODE_ENV,
    DEGRADED_MESSAGES,
    LOGIN_LINK_ENV,
    LOGIN_LINK_FILE_ENV,
    SYMPHONIA_URL_ENV,
    TURN_FAILURE_SPEECH,
    AssistantConnectionStatus,
    AssistantIdentity,
    AssistantModeError,
    ConnectionState,
    DegradedReason,
    TurnFailure,
    resolve_assistant_mode,
)
from jarvis.domain.v2 import (
    AddressingDecision,
    BrainEvent,
    BrainRunStatus,
    BrainTurnInput,
    BrainTurnSource,
    BrainWorkingState,
    SpeechKind,
    TurnSetAside,
)
from jarvis.ports.v2 import BrainBackend
from tests.fakes.fake_symphonia import FakeSymphonia, TurnScript
from tests.unit.test_symphonia_capabilities import FakeRouter

ANSWER = "Votre prochain rendez-vous est le point équipe, demain à 9 heures."
QUESTION = "Quel est mon prochain rendez-vous ?"
#: Rythme resserré : mêmes règles que le contrat, délais divisés par 100.
TIMINGS = SymphoniaTimings(poll_wait_s=1, turn_poll_interval_s=0.02, connect_grace_s=0.5, reconnect_window_s=0.4,
                           stop_timeout_s=1.0, request_timeout_s=2.0, close_timeout_s=1.0, min_poll_interval_s=0.02,
                           retry_scale=0.01)


class Journal:
    """Double de `DiagnosticSink` : garde chaque ligne (genre, niveau, message, données)."""

    def __init__(self) -> None:
        self.rows: list[tuple[str, str, str, dict]] = []

    def emit(self, kind: str, message: str, *, level: str = "info", data=None) -> None:  # noqa: ANN001
        self.rows.append((kind, level, message, dict(data or {})))

    def kinds(self) -> list[str]:
        return [row[0] for row in self.rows]

    def of(self, kind: str) -> list[dict]:
        return [row[3] for row in self.rows if row[0] == "core.brain.symphonia." + kind]


class RecordingSink:
    def __init__(self) -> None:
        self.events: list[BrainEvent] = []

    async def emit(self, event: BrainEvent) -> None:
        self.events.append(event)

    def kinds(self) -> list[str]:
        return [event.kind.value for event in self.events]


def a_turn(text: str = QUESTION, correlation_id: str = "corr-1", **extra) -> BrainTurnInput:
    return BrainTurnInput(conversation_id="conv-1", text=text, correlation_id=correlation_id, **extra)


STATE = BrainWorkingState(conversation_id="conv-1")


def backend_for(server: FakeSymphonia, tmp_path: Path, *, environ: dict[str, str] | None = None, link: bool = True,
                timeout_s: float = 5.0, timings: SymphoniaTimings = TIMINGS,
                ) -> tuple[SymphoniaPersonalAssistantBrainBackend, Journal]:
    env = dict(environ or {})
    if link:
        env.setdefault(LOGIN_LINK_ENV, server.mint_link())
    config = resolve_assistant_mode(environ={ASSISTANT_MODE_ENV: "symphonia", SYMPHONIA_URL_ENV: server.origin})
    backend = SymphoniaPersonalAssistantBrainBackend(config=config, runtime_root=tmp_path / "runtime", environ=env,
                                                     timeout_s=timeout_s, timings=timings, jitter=lambda: 0.0)
    journal = Journal()
    backend.attach_diagnostics(journal)
    return backend, journal


async def until(predicate, timeout: float = 5.0) -> None:  # noqa: ANN001
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.01)


async def connected(backend: SymphoniaPersonalAssistantBrainBackend,
                    state: ConnectionState = ConnectionState.READY) -> dict:
    await backend.start_connection()
    await until(lambda: backend.connection.state is state)
    return backend.assistant_status()


def dispatches(server: FakeSymphonia) -> list[dict]:
    return [item for item in server.requests
            if item["method"] == "POST" and item["path"] == "/api/assistant/threads/main/messages"]


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture
async def symphonia():
    server = FakeSymphonia()
    server.max_wait_s = 0.2
    await server.start()
    try:
        yield server
    finally:
        await server.stop()


# ---------------------------------------------------------------------- un tour servi par le PA


async def test_a_ready_turn_round_trips_through_the_personal_assistant(symphonia, tmp_path):
    backend, journal = backend_for(symphonia, tmp_path)
    try:
        status = await connected(backend)
        sink = RecordingSink()
        result = await backend.run_turn(a_turn(), STATE, sink)
    finally:
        await backend.close()

    assert AssistantConnectionStatus.from_payload(status).to_payload() == status
    assert status["connection"] == "ready" and status["reason"] is None and status["attempts"] == 0
    assert status["pa"] == {"agent_id": "alfred", "display_name": "Alfred"}
    assert status["session_id"].startswith("mae_") and status["symphonia_origin"] == symphonia.origin
    assert result.status is BrainRunStatus.COMPLETED and result.public_summary == ANSWER
    assert sink.kinds() == ["accepted", "completed", "speech"]
    assert sink.events[0].public_summary == "Demande transmise à Alfred."
    assert {event.work_id for event in sink.events} == {"brain-turn:corr-1"}
    speech = sink.events[2].speech
    assert speech is not None and speech.text == ANSWER and speech.kind is SpeechKind.RESULT
    # Ce que le client envoie : exactement le corps du contrat, l'en-tête de protocole, le cookie posé à la main,
    # aucune provenance de navigateur.
    [sent] = dispatches(symphonia)
    assert sent["body"] == {"message": QUESTION, "client_request_id": "jarvis:corr-1",
                            "maestro_session_id": status["session_id"]}
    assert sent["protocol"] == "1" and sent["origin"] is None and sent["sec_fetch_site"] is None
    assert sent["cookie"].startswith(f"symphonia_session_{symphonia.port}=")
    [registration] = symphonia.registrations
    assert registration["capabilities"] == [] and registration["lease_seconds"] == 60
    assert registration["client"]["name"] == "jarvis" and registration["client"]["instance_id"].startswith("jvi_")
    # La fermeture de Core ferme la Maestro Session.
    assert [item["path"] for item in symphonia.requests if item["path"].endswith("/close")] == [
        f"/api/maestro/sessions/{status['session_id']}/close"]
    assert journal.of("turn_dispatched")[0]["turn_id"] and journal.of("turn_completed")
    assert journal.of("session_registered")[0]["maestro_module"] == "enabled"


async def test_the_backend_matches_the_brain_backend_port_and_omits_the_control_center_capabilities():
    """§ 7 : la forme du port est tenue ; les capacités propres à l'agent local sont absentes, par construction."""

    assert inspect.iscoroutinefunction(SymphoniaPersonalAssistantBrainBackend.run_turn)
    assert (inspect.signature(SymphoniaPersonalAssistantBrainBackend.run_turn)
            == inspect.signature(BrainBackend.run_turn))
    for absent in ("board_host", "observe_interaction_mode", "run_turn_with_context"):
        assert not hasattr(SymphoniaPersonalAssistantBrainBackend, absent)
    # § 6.5 (annonces du PA) : `next_notices` est la voie des relais de Core.
    for present in ("attach_diagnostics", "close", "start_connection", "assistant_status", "next_notices"):
        assert callable(getattr(SymphoniaPersonalAssistantBrainBackend, present))


async def test_a_lost_dispatch_answer_is_replayed_once_with_the_same_key(symphonia, tmp_path):
    """§ 5.2 : un envoi sans réponse est rejoué une fois, même `client_request_id` ; le serveur ne lance qu'un tour."""

    backend, journal = backend_for(symphonia, tmp_path)
    try:
        await connected(backend)
        symphonia.drop_dispatch_responses = 1
        result = await backend.run_turn(a_turn(), STATE, RecordingSink())
    finally:
        await backend.close()

    assert result.status is BrainRunStatus.COMPLETED and result.public_summary == ANSWER
    sent = dispatches(symphonia)
    assert len(sent) == 2 and {item["body"]["client_request_id"] for item in sent} == {"jarvis:corr-1"}
    assert len(symphonia.turns) == 1
    assert journal.of("dispatch_retry")[0]["code"] == "symphonia_transport_failed"
    assert journal.of("turn_dispatched")[0]["replayed"] is True


async def test_a_failed_turn_speaks_a_stable_error_and_keeps_the_server_code_for_the_journal(symphonia, tmp_path):
    symphonia.default_script = TurnScript(fail_code="harness_not_found", fail_message="executable 'ollama' not found")
    backend, journal = backend_for(symphonia, tmp_path)
    try:
        await connected(backend)
        sink = RecordingSink()
        result = await backend.run_turn(a_turn(), STATE, sink)
    finally:
        await backend.close()

    assert result.status is BrainRunStatus.FAILED and result.error == "symphonia_turn_failed"
    assert sink.kinds() == ["accepted", "speech", "failed"]
    assert sink.events[1].speech.kind is SpeechKind.ERROR
    assert sink.events[1].speech.text == TURN_FAILURE_SPEECH[TurnFailure.TURN_FAILED]
    assert "harness_not_found" not in sink.events[1].speech.text
    assert journal.of("turn_failed_remote")[0]["code"] == "harness_not_found"


async def test_a_turn_the_server_forgot_is_lost_not_retried(symphonia, tmp_path):
    symphonia.default_script = TurnScript(delay_s=30)
    backend, _journal = backend_for(symphonia, tmp_path)
    try:
        await connected(backend)
        running = asyncio.create_task(backend.run_turn(a_turn(), STATE, RecordingSink()))
        await until(lambda: symphonia.turns)
        symphonia.turns.clear()  # le serveur a redémarré : le tour n'existe plus
        result = await asyncio.wait_for(running, 5)
    finally:
        await backend.close()

    assert result.status is BrainRunStatus.FAILED and result.error == "symphonia_turn_lost"
    assert len(dispatches(symphonia)) == 1


# ---------------------------------------------------------------------- jamais de réponse locale


async def test_assistant_mode_while_degraded_speaks_the_error_and_never_calls_the_local_brain(tmp_path, monkeypatch):
    """D04 : Symphonia injoignable → `degraded` + phrase d'erreur ; l'agent du Control Center n'est jamais appelé."""

    from jarvis.adapters.jsonl_history import JsonlHistoryStore
    from jarvis.adapters.sqlite_state import SQLiteStateRepository
    from jarvis.app import _brain_backend_from_env
    from jarvis.core.brain_service import BRAIN_SPEECH_REQUESTED, BRAIN_WORK_FAILED, BrainOrchestrator
    from jarvis.core.v2_services import ConversationService, CoreEventBus

    asked: list[object] = []

    async def ask(request: web.Request) -> web.Response:
        asked.append(await request.json())
        return web.json_response({"ok": True, "text": "Réponse du cerveau local."})

    app = web.Application()
    app.add_routes([web.post("/api/agent/ask", ask)])
    control_center = TestServer(app)
    await control_center.start_server()
    monkeypatch.setenv("JARVIS_UI_PORT", str(control_center.port))
    monkeypatch.setenv(ASSISTANT_MODE_ENV, "symphonia")
    monkeypatch.setenv(SYMPHONIA_URL_ENV, f"http://127.0.0.1:{free_port()}")  # personne n'écoute
    monkeypatch.setenv(LOGIN_LINK_ENV, "http://127.0.0.1:1/api/auth/launcher-link?token=" + "t" * 32)
    monkeypatch.setenv("JARVIS_RUNTIME_DIR", str(tmp_path / "runtime"))
    backend = _brain_backend_from_env()
    assert isinstance(backend, SymphoniaPersonalAssistantBrainBackend)
    journal = Journal()
    backend.attach_diagnostics(journal)
    state = SQLiteStateRepository(tmp_path / "state" / "jarvis.sqlite3")
    await state.initialize()
    try:
        status = await connected(backend, ConnectionState.DEGRADED)
        conversations = ConversationService(state, JsonlHistoryStore(tmp_path / "history"))
        events = CoreEventBus()
        brain = BrainOrchestrator(conversations=conversations, events=events, backend=backend)
        conversation = await conversations.create()
        queue = events.subscribe()
        await brain.submit(BrainTurnInput(conversation_id=conversation.id, text=QUESTION))
        await until(lambda: not brain.active_turn_count)
        published = []
        while not queue.empty():
            published.append(queue.get_nowait())
    finally:
        await backend.close()
        await state.close()
        await control_center.close()

    assert status["connection"] == "degraded" and status["reason"] == "symphonia_unreachable"
    assert status["message"] == DEGRADED_MESSAGES[DegradedReason.SYMPHONIA_UNREACHABLE]
    assert status["next_attempt_at"] is not None and status["attempts"] == 1 and status["session_id"] is None
    speeches = [event.payload for event in published if event.message_type == BRAIN_SPEECH_REQUESTED]
    assert [(item["kind"], item["text"]) for item in speeches] == [
        ("error", DEGRADED_MESSAGES[DegradedReason.SYMPHONIA_UNREACHABLE])]
    assert {event.payload["error_class"] for event in published
            if event.message_type == BRAIN_WORK_FAILED} == {"symphonia_unreachable"}
    assert asked == []
    assert journal.of("turn_failed")[0]["error_class"] == "symphonia_unreachable"


async def test_a_server_without_the_echo_is_a_protocol_mismatch(symphonia, tmp_path):
    symphonia.echo = False
    backend, _journal = backend_for(symphonia, tmp_path)
    try:
        await connected(backend)
        sink = RecordingSink()
        result = await backend.run_turn(a_turn(), STATE, sink)
        status = backend.assistant_status()
    finally:
        await backend.close()

    assert result.status is BrainRunStatus.FAILED and result.error == "symphonia_protocol_mismatch"
    assert sink.events[-2].speech.text == DEGRADED_MESSAGES[DegradedReason.PROTOCOL_MISMATCH]
    assert status["connection"] == "degraded" and status["reason"] == "protocol_mismatch"


async def test_a_turn_waits_the_grace_while_connecting_then_fails_without_answering(tmp_path):
    """§ 5.1 : pendant `connecting`, le tour attend la grâce ; au-delà, phrase d'erreur, rien d'autre."""

    hold = asyncio.Event()

    async def slow_redeem(request: web.Request) -> web.Response:
        del request
        await hold.wait()
        return web.Response(status=503)

    app = web.Application()
    app.add_routes([web.get("/api/auth/launcher-link", slow_redeem)])
    slow = TestServer(app)
    await slow.start_server()
    config = resolve_assistant_mode(environ={ASSISTANT_MODE_ENV: "symphonia",
                                             SYMPHONIA_URL_ENV: f"http://127.0.0.1:{slow.port}"})
    backend = SymphoniaPersonalAssistantBrainBackend(
        config=config, runtime_root=tmp_path, environ={LOGIN_LINK_ENV: "t" * 32}, timings=TIMINGS)
    try:
        await backend.start_connection()
        sink = RecordingSink()
        loop = asyncio.get_running_loop()
        started = loop.time()
        result = await backend.run_turn(a_turn(), STATE, sink)
        waited = loop.time() - started
        assert backend.connection.state is ConnectionState.CONNECTING
    finally:
        hold.set()
        await backend.close()
        await slow.close()

    assert TIMINGS.connect_grace_s <= waited < TIMINGS.connect_grace_s + 1.0
    assert result.error == "symphonia_unreachable" and sink.kinds() == ["speech", "failed"]


# ---------------------------------------------------------------------- reprise automatique


async def test_a_lost_connection_reconnects_by_itself_then_serves_the_next_turn(symphonia, tmp_path):
    backend, journal = backend_for(symphonia, tmp_path)
    try:
        first = await connected(backend)
        await symphonia.stop()
        symphonia.forget_sessions()  # un redémarrage oublie les Maestro Sessions, pas les sessions utilisateur
        await until(lambda: backend.connection.state is ConnectionState.DEGRADED)
        degraded = backend.assistant_status()
        failed = await backend.run_turn(a_turn(correlation_id="corr-down"), STATE, RecordingSink())
        await symphonia.start()
        await until(lambda: backend.connection.state is ConnectionState.READY)
        ready = backend.assistant_status()
        served = await backend.run_turn(a_turn(correlation_id="corr-up"), STATE, RecordingSink())
    finally:
        await backend.close()

    assert degraded["reason"] == "symphonia_unreachable" and degraded["session_id"] is None
    assert degraded["pa"] == first["pa"]  # le PA connu reste affiché pendant la panne
    assert failed.status is BrainRunStatus.FAILED and failed.error == "symphonia_unreachable"
    assert ready["session_id"] != first["session_id"] and ready["attempts"] == 0
    assert served.status is BrainRunStatus.COMPLETED and served.public_summary == ANSWER
    states = [row["connection"] for row in journal.of("connection")]
    assert states[:4] == ["connecting", "ready", "reconnecting", "degraded"] and states[-1] == "ready"


async def test_a_session_the_server_forgot_is_registered_again_without_degrading(symphonia, tmp_path):
    backend, journal = backend_for(symphonia, tmp_path)
    try:
        first = await connected(backend)
        symphonia.forget_sessions()
        await until(lambda: len(symphonia.registrations) == 2
                    and backend.connection.state is ConnectionState.READY)
        second = backend.assistant_status()
    finally:
        await backend.close()

    assert second["session_id"] != first["session_id"]
    assert journal.of("session_lost")[0]["code"] == "maestro_session_not_found"
    assert "degraded" not in [row["connection"] for row in journal.of("connection")]


async def test_a_session_refused_at_dispatch_is_registered_again_and_the_turn_sent_once_more(symphonia, tmp_path):
    backend, _journal = backend_for(symphonia, tmp_path)
    try:
        first = await connected(backend)
        symphonia.dispatch_refusals = [(410, "maestro_session_expired")]
        result = await backend.run_turn(a_turn(), STATE, RecordingSink())
    finally:
        await backend.close()

    assert result.status is BrainRunStatus.COMPLETED and result.public_summary == ANSWER
    sent = dispatches(symphonia)
    assert len(sent) == 2 and sent[0]["body"]["maestro_session_id"] == first["session_id"]
    assert sent[1]["body"]["maestro_session_id"] != first["session_id"]
    assert sent[0]["body"]["client_request_id"] == sent[1]["body"]["client_request_id"]


async def test_without_a_link_the_connection_waits_for_one_and_picks_up_the_inbox(symphonia, tmp_path):
    """`auth_required` : aucun appel réseau tant qu'aucun lien neuf n'arrive ; la boîte de dépôt est consommée."""

    backend, journal = backend_for(symphonia, tmp_path, link=False)
    inbox = tmp_path / "runtime" / "symphonia-login-link"
    try:
        status = await connected(backend, ConnectionState.DEGRADED)
        sink = RecordingSink()
        refused = await backend.run_turn(a_turn(), STATE, sink)
        await asyncio.sleep(0.1)
        assert symphonia.requests == []  # la politique `credential` ne fait que relire les sources locales
        inbox.parent.mkdir(parents=True, exist_ok=True)
        inbox.write_text(symphonia.mint_link() + "\n", encoding="utf-8")
        await until(lambda: backend.connection.state is ConnectionState.READY)
        served = await backend.run_turn(a_turn(correlation_id="corr-2"), STATE, RecordingSink())
    finally:
        await backend.close()

    assert status["reason"] == "auth_required"
    assert status["message"] == DEGRADED_MESSAGES[DegradedReason.AUTH_REQUIRED]
    assert refused.error == "symphonia_auth_required" and sink.kinds() == ["speech", "failed"]
    assert sink.events[0].speech.text == DEGRADED_MESSAGES[DegradedReason.AUTH_REQUIRED]
    assert not inbox.exists()
    assert served.status is BrainRunStatus.COMPLETED
    assert journal.of("login_link_redeemed")[0]["source"] == "inbox"


async def test_an_expired_user_session_degrades_until_a_fresh_link_file_arrives(symphonia, tmp_path):
    """`401 session_expired` → `degraded` (« à renouveler ») ; le lien déjà racheté n'est jamais représenté."""

    link_file = tmp_path / "link.txt"
    link_file.write_text(symphonia.mint_link(), encoding="utf-8")
    backend, journal = backend_for(symphonia, tmp_path, link=False, environ={LOGIN_LINK_FILE_ENV: str(link_file)})
    try:
        await connected(backend)
        symphonia.expire_user_sessions()
        await until(lambda: backend.connection.state is ConnectionState.DEGRADED)
        status = backend.assistant_status()
        settled = len(symphonia.requests)
        await asyncio.sleep(0.15)
        assert len(symphonia.requests) == settled  # pas de rachat du même lien, pas d'appel avec le cookie mort
        link_file.write_text(symphonia.mint_link(), encoding="utf-8")
        await until(lambda: backend.connection.state is ConnectionState.READY)
    finally:
        await backend.close()

    assert status["reason"] == "session_expired"
    assert status["message"] == DEGRADED_MESSAGES[DegradedReason.SESSION_EXPIRED]
    assert len(symphonia.requests_to("/api/auth/launcher-link")) == 2
    assert link_file.exists()  # le fichier appartient à qui l'a posé ; seule la boîte est consommée
    assert [row["source"] for row in journal.of("login_link_redeemed")] == ["file", "file"]


async def test_the_token_is_redeemed_on_the_configured_origin_whatever_host_the_link_names(symphonia, tmp_path):
    backend, _journal = backend_for(symphonia, tmp_path, environ={
        LOGIN_LINK_ENV: symphonia.mint_link(host="symphonia.invalid")})
    try:
        status = await connected(backend)
    finally:
        await backend.close()

    assert status["connection"] == "ready"
    [redeemed] = symphonia.requests_to("/api/auth/launcher-link")
    assert redeemed["host"] == f"127.0.0.1:{symphonia.port}"


# ---------------------------------------------------------------------- annulation, délai, tours non transmis


async def test_a_cancelled_turn_asks_symphonia_to_stop_that_turn_then_propagates(symphonia, tmp_path):
    symphonia.default_script = TurnScript(delay_s=30)
    backend, journal = backend_for(symphonia, tmp_path)
    try:
        await connected(backend)
        running = asyncio.create_task(backend.run_turn(a_turn(), STATE, RecordingSink()))
        await until(lambda: journal.of("turn_dispatched"))
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
    finally:
        await backend.close()

    [turn] = symphonia.turns.values()
    assert symphonia.stops == [{"session_id": symphonia.conversation_id, "turn_id": turn.turn_id}]
    assert turn.stopped
    assert journal.of("turn_stop_requested")[0]["outcome"] == "requested"


def turn_polls(server: FakeSymphonia) -> list[dict]:
    return [item for item in server.requests
            if item["method"] == "GET" and item["path"].startswith("/api/assistant/threads/main/messages/")]


async def test_the_first_poll_leaves_at_once_then_the_cadence_is_unchanged(symphonia, tmp_path):
    """PM-D3 (Slice 01 maestro-latency) : plus de sommeil avant le premier `GET …/messages/<turn_id>`.

    Intervalle de sondage volontairement long (0,6 s) : un PA déjà prêt est lu par le
    tout premier sondage, sans l'attendre ; un PA qui répond après le premier sondage est
    relu un intervalle plus tard, pas plus tôt.
    """

    slow_cadence = replace(TIMINGS, turn_poll_interval_s=0.6)
    backend, _journal = backend_for(symphonia, tmp_path, timings=slow_cadence)
    loop = asyncio.get_running_loop()
    try:
        await connected(backend)
        started = loop.time()
        ready = await backend.run_turn(a_turn(correlation_id="ready"), STATE, RecordingSink())
        ready_elapsed = loop.time() - started

        symphonia.default_script = TurnScript(delay_s=0.2)
        polls_before = len(turn_polls(symphonia))
        started = loop.time()
        later = await backend.run_turn(a_turn(correlation_id="later"), STATE, RecordingSink())
        later_elapsed = loop.time() - started
    finally:
        await backend.close()

    assert ready.status is BrainRunStatus.COMPLETED and later.status is BrainRunStatus.COMPLETED
    assert polls_before == 1, "an answer already there is read by the very first poll"
    assert ready_elapsed < 0.6, f"the first poll waited for the interval ({ready_elapsed:.2f} s)"
    assert len(turn_polls(symphonia)) - polls_before == 2, "pending at once, then done one interval later"
    assert later_elapsed >= 0.6, "the cadence after the first poll is unchanged"


async def test_a_turn_past_its_deadline_is_stopped_and_fails_as_a_timeout(symphonia, tmp_path):
    symphonia.default_script = TurnScript(delay_s=30)
    backend, _journal = backend_for(symphonia, tmp_path, timeout_s=0.3)
    try:
        await connected(backend)
        sink = RecordingSink()
        result = await backend.run_turn(a_turn(), STATE, sink)
    finally:
        await backend.close()

    assert result.status is BrainRunStatus.FAILED and result.error == "symphonia_turn_timeout"
    assert sink.events[-2].speech.text == TURN_FAILURE_SPEECH[TurnFailure.TURN_TIMEOUT]
    [turn] = symphonia.turns.values()
    assert symphonia.stops == [{"session_id": symphonia.conversation_id, "turn_id": turn.turn_id}]


async def test_uncertain_and_system_turns_are_not_forwarded_and_attachments_are_dropped(symphonia, tmp_path):
    backend, journal = backend_for(symphonia, tmp_path)
    try:
        await connected(backend)
        uncertain = RecordingSink()
        quiet = await backend.run_turn(a_turn(addressing=AddressingDecision.UNCERTAIN), STATE, uncertain)
        attached = await backend.run_turn(
            a_turn(correlation_id="corr-2", source=BrainTurnSource.TEXT, attachments=("jart_1",)), STATE,
            RecordingSink())
        woken = RecordingSink()
        system = await backend.run_turn(a_turn("Consigne interne de réveil.", correlation_id="corr-3",
                                               source=BrainTurnSource.SYSTEM), STATE, woken)
    finally:
        await backend.close()

    assert quiet.status is BrainRunStatus.COMPLETED and quiet.public_summary == "" and uncertain.events == []
    # Décision D8 : non transmis, mais mis de côté pour être montré (jamais dit : aucun événement, aucune parole).
    assert quiet.set_aside is TurnSetAside.ADDRESS_UNCERTAIN
    assert system.status is BrainRunStatus.COMPLETED and woken.events == [] and system.set_aside is None
    assert journal.of("system_turn_dropped") == [{"conversation_id": "conv-1", "correlation_id": "corr-3"}]
    assert journal.of("uncertain_dropped") == [{"conversation_id": "conv-1", "correlation_id": "corr-1",
                                                "code": "address_uncertain"}]
    assert attached.set_aside is None
    assert attached.status is BrainRunStatus.COMPLETED
    assert [item["body"]["client_request_id"] for item in dispatches(symphonia)] == ["jarvis:corr-2"]
    assert journal.of("attachments_dropped")[0]["count"] == 1


async def test_without_an_executor_the_manifest_is_empty_and_an_action_is_refused_unavailable(symphonia, tmp_path):
    backend, journal = backend_for(symphonia, tmp_path)
    try:
        await connected(backend)
        action = symphonia.queue_action()
        await until(lambda: symphonia.results)
    finally:
        await backend.close()

    assert symphonia.registrations[0]["capabilities"] == []
    assert symphonia.results == [{"action_id": action.action_id, "body": {
        "status": "unavailable", "error": {"code": ACTION_UNAVAILABLE_CODE,
                                           "message": "Maestro n'exécute aucune capacité locale dans cette configuration."}}}]
    assert journal.of("action.unavailable")[0]["capability"] == "calendar_list"


# ---------------------------------------------------------------------- capacités locales (Slice 04)


class BlockingRouter(FakeRouter):
    """`CoreToolRouter` dont l'exécution attend `release` : prouve qu'une action ne bloque pas le long-poll."""

    def __init__(self) -> None:
        super().__init__()
        self.release = asyncio.Event()
        self.started = asyncio.Event()
        self.cancelled = False

    async def call(self, name, arguments, *, conversation_id):  # noqa: ANN001
        self.calls.append((name, dict(arguments), conversation_id))
        self.started.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        return dict(self.answer)


def polls(server: FakeSymphonia) -> int:
    return sum(1 for item in server.requests if item["method"] == "GET" and item["path"].endswith("/actions"))


async def test_the_registration_announces_the_allowlist_and_an_action_round_trips(symphonia, tmp_path):
    backend, journal = backend_for(symphonia, tmp_path)
    router = FakeRouter()
    backend.attach_core_tools(router)
    try:
        await connected(backend)
        accepted = backend.connection.session.capabilities
        action = symphonia.queue_action("memory_search", {"query": "dentiste"}, turn_id="turn-1")
        await until(lambda: symphonia.results)
    finally:
        await backend.close()

    [announced] = symphonia.registrations[0]["capabilities"]
    assert announced["name"] == "memory_search" and announced["side_effect"] == "read"
    assert accepted == ("memory_search",)
    assert router.calls == [("memory_search", {"query": "dentiste", "limit": 6}, None)]
    [posted] = symphonia.results
    assert posted["action_id"] == action.action_id and posted["body"]["status"] == "ok"
    assert posted["body"]["result"]["items"][0]["title"] == "Dentiste"
    received, settled = journal.of("action.received")[0], journal.of("action.settled")[0]
    assert received["turn_id"] == "turn-1" and settled["status"] == "ok" and settled["code"] is None
    assert "dentiste" not in json.dumps(journal.rows, ensure_ascii=False)  # ni argument ni résultat au journal


async def test_an_action_runs_in_its_own_task_while_the_long_poll_keeps_the_lease(symphonia, tmp_path):
    backend, _ = backend_for(symphonia, tmp_path)
    router = BlockingRouter()
    backend.attach_core_tools(router)
    try:
        await connected(backend)
        symphonia.queue_action("memory_search", {"query": "dentiste"})
        await asyncio.wait_for(router.started.wait(), 5)
        seen = polls(symphonia)
        await until(lambda: polls(symphonia) >= seen + 2)  # le long-poll continue pendant que l'action tourne
        assert symphonia.results == [] and backend.connection.state is ConnectionState.READY
        router.release.set()
        await until(lambda: symphonia.results)
    finally:
        await backend.close()
    assert symphonia.results[0]["body"]["status"] == "ok"


async def test_an_action_past_its_local_budget_answers_timeout_before_the_server_deadline(symphonia, tmp_path):
    backend, journal = backend_for(symphonia, tmp_path)
    router = BlockingRouter()
    backend.attach_core_tools(router)
    try:
        await connected(backend)
        symphonia.queue_action("memory_search", {"query": "dentiste"}, timeout_s=1.5)
        await until(lambda: symphonia.results, timeout=5)
    finally:
        await backend.close()
    body = symphonia.results[0]["body"]
    assert body == {"status": "timeout", "error": {"code": "local_deadline", "message": body["error"]["message"]}}
    assert router.cancelled is True and journal.of("action.settled")[0]["status"] == "timeout"


async def test_an_action_handed_out_after_its_deadline_is_never_started(symphonia, tmp_path):
    backend, journal = backend_for(symphonia, tmp_path)
    router = FakeRouter()
    backend.attach_core_tools(router)
    try:
        await connected(backend)
        action = symphonia.queue_action("memory_search", {"query": "dentiste"}, timeout_s=-1)
        await until(lambda: journal.of("action.expired"))
    finally:
        await backend.close()
    assert router.calls == [] and symphonia.results == []
    assert journal.of("action.expired")[0]["action_id"] == action.action_id


async def test_a_lost_connection_cancels_the_local_work_and_retries_nothing(symphonia, tmp_path):
    backend, journal = backend_for(symphonia, tmp_path)
    router = BlockingRouter()
    backend.attach_core_tools(router)
    try:
        await connected(backend)
        symphonia.queue_action("memory_search", {"query": "dentiste"})
        await asyncio.wait_for(router.started.wait(), 5)
        await symphonia.stop()  # Symphonia tombe : le long-poll échoue
        await until(lambda: router.cancelled)
        assert journal.of("action.cancelled") and journal.of("action.cancelled_all")[0]["reason"] == "connection_lost"
        await symphonia.start()
        await until(lambda: backend.connection.state is ConnectionState.READY and len(symphonia.registrations) >= 2)
    finally:
        await backend.close()
    assert symphonia.results == [] and len(router.calls) == 1  # rien n'est soldé ni rejoué


async def test_a_manifest_change_replaces_the_live_session(symphonia, tmp_path):
    backend, journal = backend_for(symphonia, tmp_path)
    try:
        await connected(backend)
        first = backend.connection.session.session_id
        backend.attach_core_tools(FakeRouter())  # Core branche son routeur après coup : le manifeste change
        await until(lambda: len(symphonia.registrations) == 2 and backend.connection.session is not None
                    and backend.connection.session.session_id != first)
        replacement = backend.connection.session
        backend.attach_core_tools(FakeRouter())  # même manifeste : rien ne bouge
        await asyncio.sleep(0.1)
    finally:
        await backend.close()
    assert symphonia.registrations[0]["capabilities"] == []
    assert [c["name"] for c in symphonia.registrations[1]["capabilities"]] == ["memory_search"]
    assert replacement.replaced_session_id == first and replacement.capabilities == ("memory_search",)
    assert len(symphonia.registrations) == 2
    assert journal.of("action.manifest")[0]["capabilities"] == ["memory_search"]



async def test_a_pa_switched_on_the_home_page_is_read_again_after_the_turn_it_served(symphonia, tmp_path):
    """La personne change d'assistant sur la page Home : le serveur sert le tour par le nouvel agent (écho
    `agent_id` de la dispatch). Après ce tour -- jamais pendant -- Jarvis ré-enregistre (remplacement, même
    `instance_id`) et publie le nouveau nom ; un tour servi par le même agent ne ré-enregistre rien."""

    backend, journal = backend_for(symphonia, tmp_path)
    try:
        await connected(backend)
        first = backend.connection.session.session_id
        await backend.run_turn(a_turn(correlation_id="same-pa"), STATE, RecordingSink())
        await asyncio.sleep(0.1)
        assert len(symphonia.registrations) == 1  # même agent : rien ne bouge
        symphonia.assistant = AssistantIdentity("wilson", "Wilson", "enabled")
        sink = RecordingSink()
        result = await backend.run_turn(a_turn(correlation_id="switched"), STATE, sink)
        assert sink.events[0].public_summary == "Demande transmise à Alfred."  # ce tour-ci est parti sous l'ancien nom
        await until(lambda: backend.assistant_status()["pa"] == {"agent_id": "wilson", "display_name": "Wilson"})
        status = backend.assistant_status()
        follow = RecordingSink()
        await backend.run_turn(a_turn(correlation_id="after"), STATE, follow)
    finally:
        await backend.close()
    assert result.status is BrainRunStatus.COMPLETED
    assert status["connection"] == "ready" and status["session_id"] != first
    assert [r["client"]["instance_id"] for r in symphonia.registrations[1:]] == [
        symphonia.registrations[0]["client"]["instance_id"]]
    assert journal.of("pa_changed") == [{"previous_agent_id": "alfred", "agent_id": "wilson"}]
    assert follow.events[0].public_summary == "Demande transmise à Wilson."


async def test_a_result_the_server_refuses_is_journaled_and_forgotten(symphonia, tmp_path):
    backend, journal = backend_for(symphonia, tmp_path)
    backend.attach_core_tools(FakeRouter())
    symphonia.result_refusals.append((409, "maestro_action_already_settled"))
    try:
        await connected(backend)
        symphonia.queue_action("memory_search", {"query": "dentiste"})
        await until(lambda: journal.of("action.result_refused"))
        await asyncio.sleep(0.1)
        assert backend.connection.state is ConnectionState.READY
    finally:
        await backend.close()
    assert journal.of("action.result_refused")[0]["code"] == "maestro_action_already_settled"
    assert len(symphonia.results) == 1  # jamais renvoyé


async def test_a_write_capability_the_server_refuses_is_named_in_the_journal(symphonia, tmp_path):
    """Le plafond V1 est aussi celui du serveur : un descripteur `write` (jamais dans la liste blanche) serait refusé
    et nommé, jamais accepté en silence."""

    from jarvis.adapters.symphonia_capabilities import MEMORY_SEARCH
    from jarvis.domain.symphonia_assistant import CapabilityDescriptor, SideEffect

    write = CapabilityDescriptor("memory_append", "Écrire", "Écrit une note.", SideEffect.WRITE,
                                 {"type": "object"}, {})
    backend, journal = backend_for(symphonia, tmp_path)
    backend.connection.set_capabilities((MEMORY_SEARCH.descriptor, write), FakeRouter().call)
    try:
        await connected(backend)
    finally:
        await backend.close()
    assert backend.connection.manifest[1].name == "memory_append"
    refused = journal.of("action.capabilities_refused")[0]["refused"]
    assert refused == [{"name": "memory_append", "code": "maestro_capability_side_effect_refused"}]


async def test_no_token_cookie_link_or_turn_text_reaches_the_journal(symphonia, tmp_path):
    link = symphonia.mint_link()
    backend, journal = backend_for(symphonia, tmp_path, environ={LOGIN_LINK_ENV: link})
    try:
        await connected(backend)
        await backend.run_turn(a_turn(), STATE, RecordingSink())
        symphonia.expire_user_sessions()
        await until(lambda: backend.connection.state is ConnectionState.DEGRADED)
    finally:
        await backend.close()

    recorded = json.dumps(journal.rows, ensure_ascii=False, default=str)
    token = link.rsplit("=", 1)[1]
    cookies = list(symphonia.user_sessions)
    assert token not in recorded and all(cookie not in recorded for cookie in cookies)
    assert QUESTION not in recorded and ANSWER not in recorded
    assert all(row[0].startswith("core.brain.symphonia.") for row in journal.rows)


# ---------------------------------------------------------------------- composition et Core réel


def test_the_composition_root_selects_the_backend_from_the_mode(monkeypatch, tmp_path):
    from jarvis.app import _brain_backend_from_env

    monkeypatch.setenv("JARVIS_RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.setenv("JARVIS_UI_PORT", "18888")
    monkeypatch.delenv(ASSISTANT_MODE_ENV, raising=False)
    monkeypatch.setenv(SYMPHONIA_URL_ENV, "http://127.0.0.1:8000")  # une URL seule ne change jamais de cerveau
    assert isinstance(_brain_backend_from_env(), ControlCenterBrainBackend)

    monkeypatch.setenv(ASSISTANT_MODE_ENV, "symphonia")
    monkeypatch.setenv(SYMPHONIA_URL_ENV, "http://localhost:8000/")
    monkeypatch.setenv("JARVIS_BRAIN_TIMEOUT_S", "42")
    backend = _brain_backend_from_env()
    assert isinstance(backend, SymphoniaPersonalAssistantBrainBackend)
    assert backend.base_url == "http://localhost:8000" and backend.timeout_s == 42.0
    assert backend.assistant_status()["connection"] == "connecting"

    for mode, url, code in (("symphonia", "", "symphonia_url_missing"),
                            ("symphonia", "http://symphonia.example.com", "symphonia_url_insecure"),
                            ("brainless", "https://symphonia.example.com", "assistant_mode_invalid")):
        monkeypatch.setenv(ASSISTANT_MODE_ENV, mode)
        monkeypatch.setenv(SYMPHONIA_URL_ENV, url)
        with pytest.raises(AssistantModeError) as refused:
            _brain_backend_from_env()
        assert refused.value.code == code


async def test_a_real_core_serves_a_text_turn_through_the_pa_without_the_local_capabilities(symphonia, tmp_path):
    """PM-D5 : Core démarre et sert sans `board_host`, `next_notices`, `observe_interaction_mode` ; `/v1/health`
    publie le bloc `assistant` ; le tour écrit entre par la vraie route de Core."""

    from jarvis.core.v2_app import JarvisCoreApplication
    from jarvis.domain.conversation_events import ConversationEventType
    from jarvis.protocol.server import LocalProtocolServer
    from tests.fakes.conversation_events import wait_emitter_settled

    token = "t" * 48
    backend, journal = backend_for(symphonia, tmp_path)
    core = JarvisCoreApplication(data_root=tmp_path / "data", brain_backend=backend, diagnostics=journal)
    await core.start()
    server = TestServer(LocalProtocolServer(core, host="127.0.0.1", port=0, token=token,
                                            assistant_status=backend.assistant_status)._app())
    legacy = TestServer(LocalProtocolServer(core, host="127.0.0.1", port=0, token=token)._app())
    await server.start_server()
    await legacy.start_server()
    headers = {"Authorization": f"Bearer {token}"}
    try:
        assert core.board_host is None and core._brain_notices is not None  # annonces du PA (§ 6.5)
        await backend.start_connection()
        await until(lambda: backend.connection.state is ConnectionState.READY)
        published = backend.assistant_status()
        async with aiohttp.ClientSession(headers=headers) as http:
            async with http.get(f"http://127.0.0.1:{server.port}/v1/health") as response:
                health = await response.json()
            async with http.get(f"http://127.0.0.1:{legacy.port}/v1/health") as response:
                local_health = await response.json()
            core.voice_channel.started_at -= 10.0  # aucune Voix : après la grâce, le canal est `absent`
            conversation_id = (await core.sessions.current()).binding.conversation_id
            body = {"content": QUESTION, "correlation_id": "chat:smoke-1", "source": "text",
                    "addressing": "addressed"}
            async with http.post(f"http://127.0.0.1:{server.port}/v1/conversations/{conversation_id}/brain-turns",
                                 json=body) as response:
                accepted = response.status
        await until(lambda: not core.brain.active_turn_count)
        await wait_emitter_settled(core.conversation_event_emitter)
        page = await core.conversation_events.list_conversation_events(conversation_id, limit=500)
    finally:
        await server.close()
        await legacy.close()
        await core.stop()
        await backend.close()

    assert health["ready"] is True and health["assistant"] == published
    assert published["connection"] == "ready" and published["pa"]["display_name"] == "Alfred"
    assert local_health["assistant"] == {"mode": "local"}
    assert accepted == 202
    events = [item.event for item in page.events]
    started = [event for event in events if event.event_type is ConversationEventType.BRAIN_WORK_STARTED]
    completed = [event for event in events if event.event_type is ConversationEventType.BRAIN_WORK_COMPLETED]
    assert started and started[0].content == "Demande transmise à Alfred."
    assert completed and completed[0].content == ANSWER
    [sent] = dispatches(symphonia)
    assert sent["body"]["client_request_id"] == "jarvis:chat:smoke-1"


async def test_a_real_core_hands_its_tool_router_to_the_backend_and_executes_memory_search(symphonia, tmp_path):
    """Slice 04 : Core sonde `attach_core_tools`, le manifeste annoncé est celui de SA mémoire, et l'action du PA
    s'exécute par le vrai `CoreToolRouter` (politique `V2ActionBroker`, outils mémoire du cerveau)."""

    from jarvis.core.v2_app import JarvisCoreApplication
    from tests.unit.test_memory_routes import wiring_with_notes

    wiring, _ = await wiring_with_notes(tmp_path)
    backend, journal = backend_for(symphonia, tmp_path)
    core = JarvisCoreApplication(data_root=tmp_path / "core", brain_backend=backend, diagnostics=journal, memory=wiring)
    await core.start()
    try:
        await connected(backend)
        symphonia.queue_action("memory_search", {"query": "budget Atlas", "limit": 2}, turn_id="turn-1")
        await until(lambda: symphonia.results)
    finally:
        await core.stop()
        await backend.close()

    # maestro-brains-v1 S05 : Core branche aussi sa scène (`attach_ui_scene`) -> les sept capacités d'interface suivent.
    ui = ["ui_perceive", "ui_inspect", "ui_prefabs", "ui_present", "ui_arrange", "ui_focus", "ui_surface"]
    assert [c["name"] for c in symphonia.registrations[0]["capabilities"]] == ["memory_search", *ui]
    assert journal.of("action.manifest") == [{"capabilities": ["memory_search"]},  # probed after the journal exists
                                             {"capabilities": ["memory_search", *ui]}]
    body = symphonia.results[0]["body"]
    assert body["status"] == "ok" and body["result"]["items"][0]["title"] == "Budget Atlas"
    assert body["result"]["calls_left"] == 2 and body["result"]["degraded"] == []


async def test_run_core_v2_starts_the_connection_after_core_and_publishes_its_status(tmp_path, monkeypatch):
    """Le composition root sonde `start_connection` / `assistant_status` ; sans elles (mode local), rien ne change."""

    from types import SimpleNamespace

    from jarvis import app
    from jarvis.core import v2_app
    from jarvis.protocol import server as protocol_server
    from jarvis.runtime.journal import RuntimeJournal

    monkeypatch.setenv("JARVIS_RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.setenv("JARVIS_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setattr(app, "_announce_calendar_backend", lambda *args: None)
    monkeypatch.setattr(app, "_calendar_backend_from_env", lambda: None)
    monkeypatch.setattr(app, "_drive_backend_from_env", lambda: None)
    calls: list[str] = []
    servers: list[dict] = []

    async def start_connection():
        calls.append("start_connection")

    async def close():
        calls.append("backend.close")

    def status() -> dict:
        return {"mode": "symphonia"}

    class Core:
        #: Lus par la garde d'accueil de lancement (§ 9.5), construite en mode assistant seulement.
        brain = sessions = None

        def __init__(self, **kwargs):
            del kwargs

        async def start(self):
            calls.append("core.start")

        async def wait(self):
            pass

        async def stop(self):
            calls.append("core.stop")

    class Server:
        def __init__(self, *args, **kwargs):
            del args
            servers.append(kwargs)

        async def start(self):
            calls.append("server.start")

        async def stop(self):
            pass

    monkeypatch.setattr(v2_app, "JarvisCoreApplication", Core)
    monkeypatch.setattr(protocol_server, "LocalProtocolServer", Server)
    monkeypatch.setattr(app, "_brain_backend_from_env", lambda: SimpleNamespace(
        base_url="http://127.0.0.1:8000", start_connection=start_connection, assistant_status=status, close=close))
    assert await app._run_core_v2() == 0
    assert calls == ["core.start", "start_connection", "server.start", "core.stop", "backend.close"]
    assert servers[0]["assistant_status"] is status
    rows = [row for row in map(json.loads, RuntimeJournal(tmp_path / "runtime").trace_path.read_text(encoding="utf-8").splitlines())
            if row["kind"] == "brain.backend"]
    assert rows[-1]["message"] == "Cerveau relié à l'Assistant personnel de Symphonia"

    calls.clear()
    monkeypatch.setattr(app, "_brain_backend_from_env",
                        lambda: SimpleNamespace(base_url="http://127.0.0.1:9", close=close))
    assert await app._run_core_v2() == 0
    assert calls == ["core.start", "server.start", "core.stop", "backend.close"]
    assert servers[1]["assistant_status"] is None
    # Le serveur reçoit le mode du résolveur unique (celui de `_brain_backend_from_env`) : il refuse la route Back
    # Brain en mode assistant (§ 3). Ici l'environnement est local.
    assert servers[1]["assistant_mode"].is_symphonia is False

    calls.clear()
    monkeypatch.setenv("JARVIS_ASSISTANT_MODE", "symphonia")
    monkeypatch.setenv("JARVIS_SYMPHONIA_URL", "http://127.0.0.1:8000")
    monkeypatch.setattr(app, "_brain_backend_from_env", lambda: SimpleNamespace(
        base_url="http://127.0.0.1:8000", start_connection=start_connection, assistant_status=status, close=close))
    assert await app._run_core_v2() == 0
    assert servers[2]["assistant_mode"].is_symphonia and servers[2]["assistant_mode"].symphonia_origin == \
        "http://127.0.0.1:8000"
    # Accueil de lancement (Slice 03 mhw) : la garde n'existe qu'en mode assistant.
    assert servers[1]["assistant_welcome"] is None and servers[0]["assistant_welcome"] is None
    assert servers[2]["assistant_welcome"].launch_id.startswith("jvl_")


# ---------------------------------------------------------------------- accueil de lancement (§ 5.9, Slice 03 mhw)

LAUNCH = "jvl_5c2e8a1f9b3d4e70"
GREETING = "Bonsoir ! Ravi de vous retrouver. Que puis-je faire pour vous ?"


def a_greeting(launch_id: str = LAUNCH) -> BrainTurnInput:
    """Le tour que Core ouvre pour l'accueil (`core/assistant_welcome.py`) : `source = system`, corrélation d'accueil."""

    return BrainTurnInput(conversation_id="conv-1", text="[consigne interne : jamais transmise]",
                          correlation_id=f"greeting:{launch_id}", source=BrainTurnSource.SYSTEM)


async def test_the_launch_greeting_is_sent_as_kind_greeting_and_its_answer_is_spoken(symphonia, tmp_path):
    backend, journal = backend_for(symphonia, tmp_path)
    try:
        status = await connected(backend)
        sink = RecordingSink()
        result = await backend.run_turn(a_greeting(), STATE, sink)
    finally:
        await backend.close()

    # Le corps est exactement la fixture C2 (à la session près) : message vide, jamais le texte interne de Core.
    [sent] = dispatches(symphonia)
    assert sent["body"] == {"kind": "greeting", "message": "", "client_request_id": f"jarvis:greeting:{LAUNCH}",
                            "maestro_session_id": status["session_id"]}
    assert "consigne" not in json.dumps(symphonia.requests)
    assert symphonia.greetings[0]["client_request_id"] == f"jarvis:greeting:{LAUNCH}"
    # La réponse du PA est une réponse ordinaire : dite (SPEECH) et retenue (COMPLETED -> bulle du Chat dans Core).
    assert result.status is BrainRunStatus.COMPLETED and result.public_summary == GREETING
    assert sink.kinds() == ["accepted", "completed", "speech"]
    assert sink.events[0].public_summary == "Accueil demandé à Alfred."
    assert sink.events[2].speech.text == GREETING and sink.events[2].speech.kind is SpeechKind.RESULT
    assert journal.of("greeting_dispatched")[0]["launch_id"] == LAUNCH
    assert journal.of("greeting_completed")[0]["answer_chars"] == len(GREETING)
    assert journal.of("system_turn_dropped") == []


async def test_a_second_greeting_on_the_same_maestro_session_is_refused_silently(symphonia, tmp_path):
    """Une autre clé d'accueil sur une session déjà accueillie : `409 maestro_greeting_already_sent`, rien n'est dit."""

    backend, journal = backend_for(symphonia, tmp_path)
    try:
        await connected(backend)
        await backend.run_turn(a_greeting(), STATE, RecordingSink())
        replay = RecordingSink()
        replayed = await backend.run_turn(a_greeting(), STATE, replay)  # même clé : le même tour, rejoué
        other = RecordingSink()
        refused = await backend.run_turn(a_greeting("jvl_0000000000000001"), STATE, other)
        state = backend.connection.state
    finally:
        await backend.close()

    assert replayed.status is BrainRunStatus.COMPLETED and journal.of("greeting_dispatched")[1]["replayed"] is True
    assert len(symphonia.greetings) == 1
    assert refused.status is BrainRunStatus.FAILED and refused.error == "symphonia_turn_refused"
    assert other.kinds() == ["accepted", "failed"] and all(event.speech is None for event in other.events)
    assert other.events[1].public_summary == ""
    [failed] = [row for row in journal.rows if row[0] == "core.brain.symphonia.greeting_failed"]
    assert failed[1] == "info" and failed[3]["code"] == "maestro_greeting_already_sent"
    assert state is ConnectionState.READY  # un refus propre au tour ne dégrade pas la connexion


async def test_a_server_that_refuses_the_greeting_kind_costs_only_the_greeting(symphonia, tmp_path):
    """Un Symphonia d'avant C2 refuse le champ : l'accueil n'est pas dit, la connexion reste prête, le tour suivant sert."""

    backend, journal = backend_for(symphonia, tmp_path)
    try:
        await connected(backend)
        symphonia.dispatch_refusals.append((400, "invalid_request"))
        sink = RecordingSink()
        result = await backend.run_turn(a_greeting(), STATE, sink)
        following = await backend.run_turn(a_turn(), STATE, RecordingSink())
    finally:
        await backend.close()

    assert result.status is BrainRunStatus.FAILED and sink.kinds() == ["accepted", "failed"]
    [failed] = [row for row in journal.rows if row[0] == "core.brain.symphonia.greeting_failed"]
    assert failed[1] == "warning" and failed[3]["code"] == "invalid_request"
    assert following.status is BrainRunStatus.COMPLETED and following.public_summary == ANSWER


async def test_a_greeting_while_symphonia_is_unreachable_says_nothing_and_sends_nothing(tmp_path):
    config = resolve_assistant_mode(environ={ASSISTANT_MODE_ENV: "symphonia",
                                             SYMPHONIA_URL_ENV: f"http://127.0.0.1:{free_port()}"})
    backend = SymphoniaPersonalAssistantBrainBackend(
        config=config, runtime_root=tmp_path, environ={LOGIN_LINK_ENV: "t" * 32}, timings=TIMINGS, jitter=lambda: 0.0)
    journal = Journal()
    backend.attach_diagnostics(journal)
    try:
        await backend.start_connection()
        await until(lambda: backend.connection.state is ConnectionState.DEGRADED)
        sink = RecordingSink()
        result = await backend.run_turn(a_greeting(), STATE, sink)
    finally:
        await backend.close()

    assert result.status is BrainRunStatus.FAILED and result.error == "symphonia_unreachable"
    assert sink.kinds() == ["failed"] and sink.events[0].speech is None and sink.events[0].public_summary == ""
    assert journal.of("greeting_failed")[0]["code"] == "symphonia_unreachable"


# ---------------------------------------------------------------------- annonces du PA (contrat Symphonia § 6.5)

REPORT = "C'est bon, le Chief me confirme que la tâche est créée sur le tableau."


async def test_an_announcement_from_the_long_poll_becomes_one_spoken_result_notice(symphonia, tmp_path):
    """Le long-poll remet une annonce : Core reçoit UN relais `result` avec son texte ; une remise répétée du même
    `announcement_id` n'est pas redite ; un genre inconnu se dit pareil ; le texte n'entre pas au journal."""

    backend, journal = backend_for(symphonia, tmp_path)
    try:
        await connected(backend)
        first = symphonia.queue_announcement(REPORT, turn_id="7f3a9c2e5b1d4f6a8e0c2b4d6f8a0c1e")
        notices = await asyncio.wait_for(backend.next_notices(), 5)
        symphonia.queue_announcement(REPORT, announcement_id=first["announcement_id"])
        await until(lambda: journal.of("announcement.duplicate"))
        symphonia.queue_announcement("Autre nouvelle.", kind="future_kind")
        later = await asyncio.wait_for(backend.next_notices(), 5)
    finally:
        await backend.close()

    assert notices == ({"text": REPORT, "kind": "result", "supersedes_key": None, "ttl_s": None, "work_id": None},)
    assert [item["text"] for item in later] == ["Autre nouvelle."]
    assert journal.of("announcement.received")[1]["unknown_kind"] is True
    assert journal.of("announcement.duplicate")[0]["announcement_id"] == first["announcement_id"]
    assert REPORT not in repr(journal.rows)
    assert dispatches(symphonia) == []  # jamais renvoyée comme un tour


async def test_a_poll_without_announcements_relays_nothing(symphonia, tmp_path):
    backend, journal = backend_for(symphonia, tmp_path)
    try:
        await connected(backend)
        symphonia.queue_action()
        await until(lambda: journal.of("action.settled"))
        pending = asyncio.ensure_future(backend.next_notices())
        await asyncio.sleep(0.3)
        assert not pending.done()
        pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)
    finally:
        await backend.close()

    assert not journal.of("announcement.received")


async def test_an_announcement_goes_out_at_once_even_while_a_turn_is_in_flight(symphonia, tmp_path):
    """Slice 12 (G4) : plus aucune annonce ne attend un tour du PA en vol : c'est l'ordonnanceur de la voix qui attend que
    la voix et la personne se taisent. Le tour du PA continue sans elle."""

    symphonia.default_script = TurnScript(delay_s=0.6)
    backend, journal = backend_for(symphonia, tmp_path)
    try:
        await connected(backend)
        turn = asyncio.ensure_future(backend.run_turn(a_turn(), STATE, RecordingSink()))
        await until(lambda: dispatches(symphonia))
        symphonia.queue_announcement(REPORT)
        notices = await asyncio.wait_for(backend.next_notices(), 5)
        assert not turn.done(), "the announcement did not wait for the PA turn"
        result = await asyncio.wait_for(turn, 5)
    finally:
        await backend.close()

    assert result.status is BrainRunStatus.COMPLETED
    assert [item["text"] for item in notices] == [REPORT]
    assert not journal.of("announcement.held")


async def test_a_real_core_says_the_announcement_like_an_answer_and_never_as_a_turn(symphonia, tmp_path):
    """Bout à bout : long-poll → `next_notices` → `announce_notice` de Core → `brain.speech.requested` `result` du
    cerveau, la parole qui rouvre une voix au repos (`is_task_completion_speech`, `CompletionWatcher`) ; l'ordonnanceur
    de la voix la garde tant que la personne parle, puis la dit une fois. Aucun tour n'est envoyé au PA pour elle."""

    from jarvis.core.v2_app import JarvisCoreApplication
    from jarvis.domain.voice_rest import is_task_completion_speech
    from jarvis.protocol.server import LocalProtocolServer
    from jarvis.runtime.speech_scheduler import SpeechScheduler
    from tests.unit.test_voice_duplex import CONVERSATION, ControllableSession, EmptyCore

    token = "t" * 48
    backend, journal = backend_for(symphonia, tmp_path)
    core = JarvisCoreApplication(data_root=tmp_path / "data", brain_backend=backend, diagnostics=journal)
    await core.start()
    server = TestServer(LocalProtocolServer(core, host="127.0.0.1", port=0, token=token,
                                            assistant_status=backend.assistant_status)._app())
    await server.start_server()
    queue = core.events.subscribe(max_queue=512)
    try:
        await backend.start_connection()
        await until(lambda: backend.connection.state is ConnectionState.READY)
        core.voice_channel.started_at -= 10.0
        conversation_id = (await core.sessions.current()).binding.conversation_id
        body = {"content": QUESTION, "correlation_id": "voice:1", "source": "realtime", "addressing": "addressed"}
        async with aiohttp.ClientSession(headers={"Authorization": f"Bearer {token}"}) as http:
            async with http.post(f"http://127.0.0.1:{server.port}/v1/conversations/{conversation_id}/brain-turns",
                                 json=body) as response:
                assert response.status == 202
        await until(lambda: not core.brain.active_turn_count)
        symphonia.queue_announcement(REPORT)
        spoken = []

        async def speech_of(text):  # noqa: ANN001, ANN202
            while True:
                envelope = await queue.get()
                if (envelope.message_type == "brain.speech.requested"
                        and (envelope.payload or {}).get("text") == text):
                    return envelope

        envelope = await asyncio.wait_for(speech_of(REPORT), 5)
    finally:
        core.events.unsubscribe(queue)
        await server.close()
        await core.stop()
        await backend.close()

    payload = envelope.payload
    from jarvis.domain.v2 import SpeechProvenance
    assert payload["kind"] == "result" and payload.get("provenance") == SpeechProvenance.BRAIN.value
    assert is_task_completion_speech(envelope.message_type, payload)  # une voix au repos se rouvre pour la dire
    assert len(dispatches(symphonia)) == 1  # le seul tour envoyé est celui de la personne

    # La bouche de la voix : gardée pendant que la personne parle, puis dite une fois.
    # Même parole, rattachée à la source que connaît la bouche de test (`EmptyCore` : intention « c1 »).
    from jarvis.domain.v2 import ProtocolEnvelope, SpeechPriority, SpeechRequest
    from tests.fakes.speech_context import source
    request = SpeechRequest(conversation_id=CONVERSATION, text=payload["text"], kind=SpeechKind(payload["kind"]),
                            priority=SpeechPriority.NORMAL, correlation_id="c1", source=source("c1"),
                            provenance=SpeechProvenance(payload["provenance"]))
    session = ControllableSession()
    scheduler = SpeechScheduler(core=EmptyCore(), conversation_id=CONVERSATION, session=session,
                                user_speech_hold_s=0.2)
    await scheduler.start()
    try:
        scheduler.note_user_speech(True)
        await scheduler.handle_core_event(ProtocolEnvelope(message_type="brain.speech.requested",
                                                           payload=request.to_payload()))
        await asyncio.sleep(0.15)
        assert session.spoken == []
        scheduler.note_user_speech(False)
        await until(lambda: session.spoken)
        await asyncio.sleep(0.3)
    finally:
        await scheduler.stop()
    assert [item.text for item in session.spoken] == [REPORT]
