"""La capacité locale `barehands` du PA (contrat C3 de maestro-hands-welcome-open-pages, Slice 04 côté Jarvis).

Contrat : `docs/symphonia-assistant-mode.md` § 10 ; code : `jarvis/adapters/symphonia_capabilities.py` (descripteur,
annonce, arguments) et `jarvis/adapters/barehands_capability.py` (Core → Control Center en boucle locale). Épinglé :

- le descripteur est la fixture partagée `tests/fixtures/symphonia_assistant/capability_barehands.json`, à l'octet
  près, classe `local_control` ; il n'est annoncé que quand le pilote est branché et que les modèles MediaPipe sont là ;
- l'exécution allume l'interrupteur maître s'il est éteint, puis passe par le canal de commandes du cerveau, et rend ce
  que la page a constaté (`{lifecycle, target}`) ; chaque échec garde son code (`barehands_assets_missing`,
  `barehands_no_visible_page`, `barehands_channel_unreachable`, le code de la page) ;
- de bout en bout sur le vrai Control Center : réglage écrit dans le vrai fichier, commande remise au long-poll d'une
  page simulée, reçu (avec `target`) rendu au PA.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import TestServer
import pytest

from jarvis.adapters.barehands_capability import COMMAND_OF, ControlCenterBarehands
from jarvis.adapters.symphonia_capabilities import (
    BAREHANDS,
    CODE_INVALID_ARGUMENTS,
    CODE_UNKNOWN,
    LocalCapabilityExecutor,
)
from jarvis.domain.symphonia_assistant import ActionRequest, ActionStatus, CapabilityDescriptor, SideEffect
from jarvis.runtime import barehands_test_mode
from jarvis.runtime.control_center import ControlCenter

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests" / "fixtures" / "symphonia_assistant" / "capability_barehands.json"
NOW = datetime(2026, 11, 30, 18, 0, tzinfo=timezone.utc)


class Journal:
    def __init__(self) -> None:
        self.rows: list[tuple[str, str, dict]] = []

    def __call__(self, kind: str, message: str, *, level: str = "info", data=None) -> None:  # noqa: ANN001
        del message
        self.rows.append((kind, level, dict(data or {})))


class Router:
    """Double minimal de `CoreToolRouter` : la mémoire présente ou non."""

    def __init__(self, memory: bool = True) -> None:
        self.memory_available = memory

    def open_memory_turn(self) -> None:
        return None

    async def call(self, name, arguments, *, conversation_id):  # noqa: ANN001
        raise AssertionError("barehands ne passe jamais par le routeur d'outils")

    async def resolve_confirmation(self, action_id, text):  # noqa: ANN001
        raise AssertionError("jamais de confirmation à distance")


class Driver:
    def __init__(self, *, available: bool = True, answer=None, raises: BaseException | None = None) -> None:
        self._available = available
        self.answer = answer
        self.raises = raises
        self.runs: list[str] = []

    def available(self) -> bool:
        return self._available

    async def run(self, action: str):
        self.runs.append(action)
        if self.raises is not None:
            raise self.raises
        return self.answer


def action(arguments: dict | None = None) -> ActionRequest:
    return ActionRequest("mact_" + "b" * 32, "barehands", {"action": "activate"} if arguments is None else arguments,
                         NOW + timedelta(seconds=10), NOW, "turn-1")


def vendor(tmp_path: Path, installed: bool = True) -> Path:
    root = tmp_path / "vendor"
    if installed:
        for name in barehands_test_mode.REQUIRED_ASSETS:
            relative, _ = barehands_test_mode.ASSETS[name]
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"x")
    return root


# ------------------------------------------------------------------------------------------- le descripteur


def test_the_descriptor_is_the_shared_fixture_byte_for_byte():
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert BAREHANDS.to_payload() == fixture
    assert json.dumps(BAREHANDS.to_payload(), ensure_ascii=False) == json.dumps(fixture, ensure_ascii=False)
    assert CapabilityDescriptor.from_payload(fixture) == BAREHANDS
    assert BAREHANDS.side_effect is SideEffect.LOCAL_CONTROL and BAREHANDS.tool_name == "maestro.barehands"
    assert set(COMMAND_OF) == set(fixture["input_schema"]["properties"]["action"]["enum"])


def test_barehands_is_announced_only_with_a_driver_and_the_models():
    journal = Journal()
    names = lambda executor: [d.name for d in executor.manifest()]  # noqa: E731
    assert names(LocalCapabilityExecutor(Router(), emit=journal)) == ["memory_search"]
    assert names(LocalCapabilityExecutor(Router(), emit=journal, barehands=Driver())) == ["memory_search", "barehands"]
    assert names(LocalCapabilityExecutor(Router(), emit=journal, barehands=Driver(available=False))) == ["memory_search"]
    assert names(LocalCapabilityExecutor(Router(memory=False), emit=journal, barehands=Driver())) == ["barehands"]


def test_the_real_driver_reads_the_mediapipe_models_on_disk(tmp_path):
    assert ControlCenterBarehands(base_url="http://127.0.0.1:1", vendor_root=vendor(tmp_path)).available() is True
    assert ControlCenterBarehands(base_url="http://127.0.0.1:1",
                                  vendor_root=tmp_path / "absent").available() is False


@pytest.mark.parametrize("arguments", [{}, {"action": "click"}, {"action": "activate", "x": 1}, {"action": True}])
async def test_arguments_out_of_contract_never_reach_the_driver(arguments):
    driver = Driver()
    result = await LocalCapabilityExecutor(Router(), emit=Journal(), barehands=driver).execute(action(arguments))
    assert result.status is ActionStatus.ERROR and result.error.code == CODE_INVALID_ARGUMENTS
    assert driver.runs == []


async def test_without_a_driver_or_the_models_it_is_unavailable():
    for executor in (LocalCapabilityExecutor(Router(), emit=Journal()),
                     LocalCapabilityExecutor(Router(), emit=Journal(), barehands=Driver(available=False))):
        result = await executor.execute(action())
        assert result.status is ActionStatus.UNAVAILABLE and result.error.code == CODE_UNKNOWN


async def test_a_driver_defect_is_a_typed_error_and_journaled():
    journal = Journal()
    result = await LocalCapabilityExecutor(Router(), emit=journal, barehands=Driver(raises=KeyError("x"))).execute(
        action({"action": "sleep"}))
    assert result.status is ActionStatus.ERROR and result.error.code == "local_capability_failed"
    assert ("action.failed", "error") in [(kind, level) for kind, level, _ in journal.rows]


# ------------------------------------------------------------------------------------------- le pilote, contre un faux CC


class FakeControlCenter:
    """Les trois routes que le pilote appelle, scriptées."""

    def __init__(self, *, enabled: bool = False, installed: bool = True, answers: list | None = None) -> None:
        self.enabled = enabled
        self.installed = installed
        self.answers = list(answers or [(200, {"outcome": "applied", "lifecycle": "active", "code": None,
                                              "reason": None, "target": "symphonia"})])
        self.calls: list[tuple[str, str, object]] = []
        self.app = web.Application()
        self.app.add_routes([web.get("/api/barehands", self.get), web.post("/api/barehands", self.save),
                             web.post("/api/barehands/commands", self.command)])

    async def get(self, request: web.Request) -> web.Response:
        self.calls.append(("GET", request.path, request.headers.get("Origin")))
        return web.json_response({"enabled": self.enabled, "assets": {"installed": self.installed,
                                                                      "missing": [] if self.installed else ["models/hand_landmarker.task"]}})

    async def save(self, request: web.Request) -> web.Response:
        body = await request.json()
        self.calls.append(("POST", request.path, body))
        self.enabled = body["enabled"]
        return web.json_response({"enabled": self.enabled})

    async def command(self, request: web.Request) -> web.Response:
        body = await request.json()
        self.calls.append(("POST", request.path, body))
        status, payload = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        return web.json_response(payload, status=status,
                                 headers={"X-Jarvis-Error-Code": payload["error"]["code"]} if status != 200 else None)


async def drive(tmp_path, fake: FakeControlCenter, wanted: str = "activate"):
    journal = Journal()
    async with TestServer(fake.app) as server:
        driver = ControlCenterBarehands(base_url=str(server.make_url("")), vendor_root=vendor(tmp_path), emit=journal)
        result = await driver.run(wanted)
    return result, journal


def refusal(code: str, status: int = 504) -> tuple[int, dict]:
    return status, {"error": {"code": code, "message": f"refus {code}"}}


async def test_off_it_switches_on_then_activates_and_says_where_the_hand_acts(tmp_path):
    fake = FakeControlCenter(enabled=False)
    result, journal = await drive(tmp_path, fake)
    assert result.status is ActionStatus.OK and result.result == {"lifecycle": "active", "target": "symphonia"}
    assert [(method, path) for method, path, _ in fake.calls] == [
        ("GET", "/api/barehands"), ("POST", "/api/barehands"), ("POST", "/api/barehands/commands")]
    assert fake.calls[1][2] == {"enabled": True} and fake.calls[2][2] == {"command": "activate"}
    assert fake.calls[0][2] is None, "Core appelle sans Origin, comme le serveur MCP"
    row = next(row for row in journal.rows if row[0] == "action.barehands")
    assert row[2]["switched_on"] is True and row[2]["target"] == "symphonia" and row[1] == "info"


async def test_on_it_does_not_rewrite_the_switch_and_sleep_is_the_channel_deactivate(tmp_path):
    fake = FakeControlCenter(enabled=True, answers=[(200, {"outcome": "duplicate", "lifecycle": "sleep", "code": None,
                                                           "reason": None, "target": "control_center"})])
    result, _ = await drive(tmp_path, fake, "sleep")
    assert result.result == {"lifecycle": "sleep", "target": "control_center"}
    assert [body for method, _, body in fake.calls if method == "POST"] == [{"command": "deactivate"}]


async def test_a_receipt_without_target_says_null_rather_than_guessing(tmp_path):
    fake = FakeControlCenter(enabled=True, answers=[(200, {"outcome": "applied", "lifecycle": "active",
                                                           "code": None, "reason": None})])
    result, _ = await drive(tmp_path, fake)
    assert result.result == {"lifecycle": "active", "target": None}


async def test_missing_models_are_unavailable_and_nothing_is_written(tmp_path):
    fake = FakeControlCenter(installed=False)
    result, _ = await drive(tmp_path, fake)
    assert result.status is ActionStatus.UNAVAILABLE and result.error.code == "barehands_assets_missing"
    assert [method for method, _, _ in fake.calls] == ["GET"]


async def test_no_maestro_window_is_unavailable_with_the_channel_code(tmp_path):
    fake = FakeControlCenter(enabled=True, answers=[refusal("barehands_no_visible_page")])
    result, _ = await drive(tmp_path, fake)
    assert result.status is ActionStatus.UNAVAILABLE and result.error.code == "barehands_no_visible_page"


async def test_a_command_taken_but_unanswered_is_asked_once_more(tmp_path):
    fake = FakeControlCenter(enabled=True, answers=[
        refusal("barehands_command_expired"),
        (200, {"outcome": "duplicate", "lifecycle": "active", "code": None, "reason": None, "target": "symphonia"})])
    result, journal = await drive(tmp_path, fake)
    assert result.status is ActionStatus.OK and result.result["lifecycle"] == "active"
    assert sum(1 for _, path, _ in fake.calls if path == "/api/barehands/commands") == 2
    assert "action.barehands_retry" in [kind for kind, _, _ in journal.rows]
    twice = FakeControlCenter(enabled=True, answers=[refusal("barehands_command_expired")])
    result, _ = await drive(tmp_path, twice)
    assert result.status is ActionStatus.ERROR and result.error.code == "barehands_command_expired"
    assert sum(1 for _, path, _ in twice.calls if path == "/api/barehands/commands") == 2, "une seule redemande"


async def test_a_page_refusal_keeps_its_code_and_reason(tmp_path):
    fake = FakeControlCenter(enabled=True, answers=[(200, {"outcome": "refused", "lifecycle": "error",
                                                           "code": "barehands_lifecycle_refused",
                                                           "reason": "Caméra refusée", "target": "symphonia"})])
    result, journal = await drive(tmp_path, fake)
    assert result.status is ActionStatus.ERROR and result.error.code == "barehands_lifecycle_refused"
    assert "Caméra refusée" in result.error.message and "error" in result.error.message
    assert any(level == "warning" for kind, level, _ in journal.rows if kind == "action.barehands")


async def test_a_busy_channel_keeps_its_code(tmp_path):
    fake = FakeControlCenter(enabled=True, answers=[refusal("barehands_command_busy", 409)])
    result, _ = await drive(tmp_path, fake)
    assert result.status is ActionStatus.ERROR and result.error.code == "barehands_command_busy"


async def test_an_unreachable_control_center_is_unavailable(tmp_path):
    journal = Journal()
    driver = ControlCenterBarehands(base_url="http://127.0.0.1:9", vendor_root=vendor(tmp_path), emit=journal)
    result = await driver.run("activate")
    assert result.status is ActionStatus.UNAVAILABLE and result.error.code == "barehands_channel_unreachable"
    assert journal.rows and journal.rows[-1][2]["code"] == "barehands_channel_unreachable"


# ------------------------------------------------------------------------------------------- de bout en bout


@pytest.fixture
def control(tmp_path, monkeypatch):
    for name in ("OPENAI_API_KEY", "PORCUPINE_ACCESS_KEY", "JARVIS_VOICE_ARCH"):
        monkeypatch.delenv(name, raising=False)
    return ControlCenter(runtime_root=tmp_path / "runtime", project_root=tmp_path,
                         barehands_vendor_root=vendor(tmp_path))


async def test_end_to_end_through_the_real_control_center_and_a_simulated_page(control, tmp_path):
    """Le vrai Control Center : l'interrupteur écrit dans le vrai fichier de réglages, le vrai courtier remet la
    commande au long-poll d'une page simulée, qui rend le reçu avec la cible (ce que `control_center_barehands_commands.js`
    envoie) ; le PA reçoit `{lifecycle, target}`."""

    import aiohttp

    async with TestServer(control._app) as server:
        base = str(server.make_url("")).rstrip("/")
        seen: list[dict] = []

        async def page() -> None:
            async with aiohttp.ClientSession() as http:
                for _ in range(40):
                    async with http.get(f"{base}/api/barehands/commands?wait_s=1") as response:
                        command = (await response.json())["command"]
                    if command is None:
                        continue
                    seen.append(command)
                    receipt = {"outcome": "applied", "lifecycle": "active", "code": None, "reason": None,
                               "target": "symphonia"}
                    async with http.post(f"{base}/api/barehands/commands/{command['id']}", json=receipt) as response:
                        assert response.status == 200, await response.text()
                    return

        simulated = asyncio.create_task(page())
        driver = ControlCenterBarehands(base_url=base, vendor_root=vendor(tmp_path))
        result = await driver.run("activate")
        await asyncio.wait_for(simulated, 5)
    assert result.status is ActionStatus.OK, result
    assert result.result == {"lifecycle": "active", "target": "symphonia"}
    assert [command["name"] for command in seen] == ["activate"]
    stored = json.loads((tmp_path / "runtime" / "control-center-settings.json").read_text(encoding="utf-8"))
    assert stored[barehands_test_mode.SETTING_KEY]["enabled"] is True, "l'interrupteur maître a été allumé"


def test_the_composition_root_gives_the_pa_backend_its_barehands_driver(monkeypatch, tmp_path):
    """`jarvis/app.py` assemble le pilote : boucle locale du Control Center (`JARVIS_UI_PORT`), dossier des modèles du
    Control Center (`JARVIS_BAREHANDS_VENDOR_DIR`)."""

    from jarvis.app import _brain_backend_from_env

    monkeypatch.setenv("JARVIS_ASSISTANT_MODE", "symphonia")
    monkeypatch.setenv("JARVIS_SYMPHONIA_URL", "http://127.0.0.1:8000")
    monkeypatch.setenv("JARVIS_UI_PORT", "18888")
    monkeypatch.setenv(barehands_test_mode.VENDOR_ENV, str(vendor(tmp_path)))
    monkeypatch.setenv("JARVIS_RUNTIME_DIR", str(tmp_path / "runtime"))
    backend = _brain_backend_from_env()
    driver = backend.connection._barehands
    assert isinstance(driver, ControlCenterBarehands)
    assert driver.base_url == "http://127.0.0.1:18888" and driver.vendor_root == vendor(tmp_path)
    backend.connection.attach_core_tools(Router())
    assert [capability.name for capability in backend.connection.manifest] == ["memory_search", "barehands"]
