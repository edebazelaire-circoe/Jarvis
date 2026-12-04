"""La garde d'accueil de Core (`jarvis/core/assistant_welcome.py`, `docs/symphonia-assistant-mode.md` § 9.5).

Tâche maestro-hands-welcome-open-pages, Slice 03. La chaîne réelle est éprouvée par `test_assistant_opening.py` ; ici :
un accueil par lancement, la garde libre tant que la connexion n'est pas prête ou que Core s'arrête, deux demandes
simultanées qui n'en soumettent qu'une, la route stricte, le `launch_id` du composition root et celui du lanceur.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from aiohttp.test_utils import TestClient, TestServer
import pytest

from jarvis import app
from jarvis.core.assistant_welcome import WELCOME_TURN_TEXT, AssistantWelcome, WelcomeRefused
from jarvis.domain.symphonia_assistant import LAUNCH_ID_ENV, parse_launch_id
from jarvis.domain.v2 import AddressingDecision, BrainTurnSource

LAUNCH = "jvl_5c2e8a1f9b3d4e70"


class Brain:
    def __init__(self, *, delay_s: float = 0.0, stopping: bool = False) -> None:
        self.turns, self.delay_s, self.stopping = [], delay_s, stopping

    async def submit(self, turn):
        if self.stopping:
            raise RuntimeError("brain orchestrator is stopping; no new turn is accepted")
        await asyncio.sleep(self.delay_s)
        self.turns.append(turn)
        return SimpleNamespace(turn_id=f"brain-turn-{len(self.turns)}", duplicate=False)


class Sessions:
    async def current(self):
        return SimpleNamespace(binding=SimpleNamespace(conversation_id="conv-board-1"))


class Journal:
    def __init__(self) -> None:
        self.rows: list[tuple[str, str, dict]] = []

    def emit(self, kind, message, *, level="info", data=None):
        del message
        self.rows.append((kind, level, dict(data or {})))

    def kinds(self) -> list[str]:
        return [row[0] for row in self.rows]


def welcome(brain: Brain, connection: list[str], journal: Journal | None = None) -> AssistantWelcome:
    return AssistantWelcome(brain=brain, sessions=Sessions(),
                            assistant_status=lambda: {"mode": "symphonia", "connection": connection[0]},
                            launch_id=LAUNCH, launch_id_source="env", diagnostics=journal)


async def test_one_welcome_per_launch_the_turn_is_a_system_turn_with_the_greeting_correlation():
    brain, journal = Brain(), Journal()
    guard = welcome(brain, ["ready"], journal)
    assert guard.status()["status"] == "pending"
    status, first = await guard.request("voice")
    assert (status, first["outcome"], first["status"]) == (202, "submitted", "submitted")
    assert (first["conversation_id"], first["turn_id"], first["requested_by"]) == ("conv-board-1", "brain-turn-1",
                                                                                    "voice")
    status, second = await guard.request("page")
    assert (status, second["outcome"], second["requested_by"]) == (200, "already_submitted", "voice")
    [turn] = brain.turns
    assert turn.source is BrainTurnSource.SYSTEM and turn.addressing is AddressingDecision.ADDRESSED
    assert turn.correlation_id == f"greeting:{LAUNCH}" and turn.text == WELCOME_TURN_TEXT
    assert turn.conversation_id == "conv-board-1"
    assert journal.kinds() == ["core.assistant.welcome.submitted", "core.assistant.welcome.already_submitted"]
    assert journal.rows[1][2]["first_requested_by"] == "voice"


async def test_the_guard_records_a_voice_opening_apart_from_the_welcome_whichever_came_first():
    """Revue de la Slice 03 (D3) : la page a pu envoyer l'accueil avant que la Voix s'ouvre ; seul le fait « une Voix
    de ce lancement s'est ouverte » retient une Voix relancée, jamais l'accueil envoyé par la page."""

    brain, journal = Brain(), Journal()
    guard = welcome(brain, ["ready"], journal)
    assert (await guard.request("page"))[0] == 202
    assert guard.status()["voice_opened"] is False and guard.status()["voice_opened_at"] is None
    status, answer = await guard.request("voice", voice_opened=True)
    assert (status, answer["outcome"], answer["requested_by"], answer["voice_opened"]) == (
        200, "already_submitted", "page", True)
    assert len(brain.turns) == 1  # toujours un seul accueil
    await guard.request("voice", voice_opened=True)  # une Voix relancée qui se dirait ouverte : rien de plus
    assert [kind for kind in journal.kinds() if kind.endswith("voice_opened")] == ["core.assistant.welcome.voice_opened"]


async def test_a_voice_that_did_not_open_is_not_recorded_and_the_opening_survives_a_refusal():
    guard = welcome(Brain(), ["ready"], Journal())
    await guard.request("voice", voice_opened=False)  # séance pas ouverte : une Voix relancée pourra s'ouvrir
    assert guard.status()["voice_opened"] is False and guard.status()["status"] == "submitted"
    other = welcome(Brain(), ["reconnecting"], Journal())
    with pytest.raises(WelcomeRefused):
        await other.request("voice", voice_opened=True)  # l'accueil est refusé…
    assert other.status()["voice_opened"] is True  # …mais la Voix s'est bien ouverte : retenu


async def test_not_ready_refuses_without_consuming_the_guard():
    brain, journal, connection = Brain(), Journal(), ["reconnecting"]
    guard = welcome(brain, connection, journal)
    with pytest.raises(WelcomeRefused) as refused:
        await guard.request("page")
    assert (refused.value.status, refused.value.code) == (409, "assistant_welcome_not_ready")
    assert refused.value.details == {"connection": "reconnecting"} and brain.turns == []
    connection[0] = "ready"
    assert (await guard.request("page"))[0] == 202


async def test_a_stopping_core_refuses_without_consuming_the_guard():
    brain = Brain(stopping=True)
    guard = welcome(brain, ["ready"])
    with pytest.raises(WelcomeRefused) as refused:
        await guard.request("voice")
    assert (refused.value.status, refused.value.code) == (503, "core_stopping")
    assert guard.status()["status"] == "pending"


async def test_two_simultaneous_requests_submit_one_welcome():
    brain = Brain(delay_s=0.05)
    guard = welcome(brain, ["ready"])
    answers = await asyncio.gather(guard.request("voice"), guard.request("page"))
    assert sorted(status for status, _ in answers) == [200, 202] and len(brain.turns) == 1


async def test_an_unreadable_connection_status_is_refused_and_said():
    journal = Journal()

    def broken():
        raise RuntimeError("never by contract")

    guard = AssistantWelcome(brain=Brain(), sessions=Sessions(), assistant_status=broken, launch_id=LAUNCH,
                             launch_id_source="process", diagnostics=journal)
    with pytest.raises(WelcomeRefused) as refused:
        await guard.request("voice")
    assert refused.value.details == {"connection": "unknown"}
    assert ("core.assistant.welcome.refused", "error") in [(kind, level) for kind, level, _ in journal.rows]


async def test_the_core_route_is_strict_and_says_local_mode_without_the_guard(tmp_path):
    from jarvis.core.v2_app import JarvisCoreApplication
    from jarvis.protocol.server import LocalProtocolServer

    token = "q" * 48
    core = JarvisCoreApplication(data_root=tmp_path / "data")
    await core.start()
    guard = welcome(Brain(), ["ready"])
    with_guard = TestClient(TestServer(LocalProtocolServer(core, host="127.0.0.1", port=0, token=token,
                                                           assistant_welcome=guard)._app()))
    local = TestClient(TestServer(LocalProtocolServer(core, host="127.0.0.1", port=0, token=token)._app()))
    await with_guard.start_server()
    await local.start_server()
    headers = {"Authorization": f"Bearer {token}"}
    try:
        for body in ({}, {"requested_by": "desktop"}, {"requested_by": "voice", "x": 1},
                     {"requested_by": "voice", "voice_opened": "yes"}, {"requested_by": "page", "voice_opened": True},
                     {"voice_opened": True}):
            response = await with_guard.post("/v1/assistant/welcome", json=body, headers=headers)
            assert response.status == 400, body
        response = await with_guard.get("/v1/assistant/welcome?x=1", headers=headers)
        assert response.status == 400
        response = await with_guard.post("/v1/assistant/welcome", json={"requested_by": "voice"})
        assert response.status == 401
        response = await with_guard.post("/v1/assistant/welcome", json={"requested_by": "voice", "voice_opened": True},
                                         headers=headers)
        assert response.status == 202 and (await response.json())["outcome"] == "submitted"
        response = await with_guard.get("/v1/assistant/welcome", headers=headers)
        assert (await response.json())["status"] == "submitted" and guard.status()["voice_opened"] is True
        for method in ("GET", "POST"):
            response = await local.request(method, "/v1/assistant/welcome", json={"requested_by": "page"},
                                           headers=headers)
            assert response.status == 409
            assert (await response.json())["error"]["code"] == "assistant_welcome_local_mode"
    finally:
        await with_guard.close()
        await local.close()
        await core.stop()


@pytest.mark.parametrize(("raw", "source", "warned"), [
    (LAUNCH, "env", False), ("", "process", False), ("jvl_NOPE", "process", True),
])
def test_the_composition_root_takes_the_launchers_id_or_draws_one(monkeypatch, raw, source, warned):
    monkeypatch.setenv(LAUNCH_ID_ENV, raw)
    journal = Journal()
    core = SimpleNamespace(brain=Brain(), sessions=Sessions())
    guard = app._assistant_welcome(core, lambda: {"connection": "ready"}, journal)
    assert guard.launch_id_source == source and parse_launch_id(guard.launch_id)
    if source == "env":
        assert guard.launch_id == LAUNCH
    assert ("core.assistant.launch_id_invalid" in journal.kinds()) is warned
    [launch] = [data for kind, _, data in journal.rows if kind == "core.assistant.launch"]
    assert launch == {"launch_id": guard.launch_id, "launch_id_source": source}


def test_every_launch_hands_one_fresh_id_to_all_its_children(monkeypatch, tmp_path):
    from jarvis.domain.symphonia_assistant import resolve_assistant_mode
    from jarvis.runtime import product_launcher as L

    monkeypatch.setenv("JARVIS_RUNTIME_DIR", str(tmp_path / "runtime"))
    assistant = resolve_assistant_mode(cli_mode="symphonia-assistant", cli_url="http://127.0.0.1:8000", environ={})
    first = L.plan_from_environment({LAUNCH_ID_ENV: "jvl_0000000000000000"}, assistant=assistant)
    second = L.plan_from_environment({}, assistant=assistant)
    assert parse_launch_id(first.env[LAUNCH_ID_ENV]) != "jvl_0000000000000000"  # un lancement = un id neuf
    assert first.env[LAUNCH_ID_ENV] != second.env[LAUNCH_ID_ENV]


async def test_a_core_restarted_in_the_same_launch_does_not_welcome_twice(tmp_path):
    """Même `launch_id`, même base : le tour durable de la corrélation `greeting:<launch_id>` est un doublon."""

    from jarvis.core.v2_app import JarvisCoreApplication
    from jarvis.domain.v2 import BrainRunStatus, BrainTurnResult

    class Backend:
        def __init__(self) -> None:
            self.turns: list[str] = []

        async def run_turn(self, turn, state, emit):
            del state, emit
            self.turns.append(turn.correlation_id)
            return BrainTurnResult(correlation_id=turn.correlation_id, status=BrainRunStatus.COMPLETED)

    answers, backends = [], []
    for _ in range(2):  # deux processus Core successifs du même lancement
        backend = Backend()
        core = JarvisCoreApplication(data_root=tmp_path / "data", brain_backend=backend)
        await core.start()
        try:
            guard = AssistantWelcome(brain=core.brain, sessions=core.sessions,
                                     assistant_status=lambda: {"connection": "ready"}, launch_id=LAUNCH,
                                     launch_id_source="env")
            answers.append(await guard.request("voice"))
            while core.brain.active_turn_count:
                await asyncio.sleep(0.01)
        finally:
            await core.stop()
        backends.append(backend)

    assert [status for status, _ in answers] == [202, 202]  # la garde mémoire est neuve…
    assert backends[0].turns == [f"greeting:{LAUNCH}"] and backends[1].turns == []  # …le tour durable ne repart pas
