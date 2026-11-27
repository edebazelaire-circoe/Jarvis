"""Mode assistant Symphonia : « un seul cerveau répond » (`docs/symphonia-assistant-mode.md` §§ 1, 3, 8 ; Slice 05).

Chaque chemin qui ferait répondre un modèle local est fermé, et chaque fermeture est prouvée ici :

- ligne de commande → résolveur unique → environnement du processus (et refus explicite, sortie 2) ;
- Voix : composition forcée en compatibilité `continuous_brain`, sans délégation, quel que soit le choix enregistré
  (legacy, Simple, Front Brain, Duplex) ou `JARVIS_VOICE_ARCH` ; aucune bascule fantôme ; Gemini Live refusée ;
- Control Center : `/api/agent/ask|send|start|restart|console/open|bindings/activate` refusées
  (`409 assistant_mode_local_brain_refused`) ; changement du CLI du cerveau ou de l'architecture vocale refusé
  (`409 assistant_mode_setting_locked`), tout autre réglage enregistré comme avant ;
- fenêtre du cerveau Core : `provider` et `model` verrouillés (`423 brain_config_field_locked`) ;
- `/api/status` relaie le bloc `assistant` de Core tel quel (fixtures), `{"mode": "local"}` en mode local ou Core
  injoignable.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
from types import SimpleNamespace

from aiohttp import web
import pytest

from jarvis import app
from jarvis.domain.brain_config import FIELD_LOCKED, BrainConfigError
from jarvis.domain.symphonia_assistant import (
    AssistantMode, AssistantModeConfig, AssistantModeError, resolve_assistant_mode,
)
from jarvis.runtime import assistant_containment as C
from jarvis.runtime.assistant_status import LOCAL_BLOCK, AssistantStatusView, assistant_block_from_health
from jarvis.runtime.control_center import SETTINGS_ERROR_CODE_HEADER, ControlCenter
from jarvis.runtime.voice_composition import resolve_voice_composition
from jarvis.runtime.voice_switch import plan_voice_switch

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "symphonia_assistant"
ORIGIN = "http://127.0.0.1:8000"
ASSISTANT_ENV = {"JARVIS_ASSISTANT_MODE": "symphonia", "JARVIS_SYMPHONIA_URL": ORIGIN}
SYMPHONIA = AssistantModeConfig(AssistantMode.SYMPHONIA, ORIGIN, "cli")


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"assistant_status_{name}.json").read_text(encoding="utf-8"))


def _selection(config: dict) -> dict:
    return {"voice_architecture": {"schema_version": 1, "config": config, "compatibility": None}}


DUPLEX = _selection({"architecture": "duplex", "conversation_model": {"provider_id": "openai", "model_id": "gpt-live-1"}})
FRONT = _selection({"architecture": "front_brain", "reflex_model": {"provider_id": "openai", "model_id": "gpt-realtime-2.1"},
                    "analysis_model": {"provider_id": "openai", "model_id": "gpt-5.6-luna"}})
SIMPLE = _selection({"architecture": "simple", "conversation_model": {"provider_id": "openai", "model_id": "gpt-realtime-2.1"}})


class JsonRequest:
    def __init__(self, payload: object) -> None:
        self.payload = payload
        self.can_read_body = True

    async def json(self) -> object:
        return self.payload


# ====================================================================== § 1 : ligne de commande → résolveur


@pytest.fixture
def clean_env(monkeypatch):
    for name in ("JARVIS_ASSISTANT_MODE", "JARVIS_SYMPHONIA_URL", "JARVIS_VOICE_ARCH", "JARVIS_SYMPHONIA_LOGIN_LINK",
                 "JARVIS_SYMPHONIA_LOGIN_LINK_FILE"):
        # `setenv` puis `delenv` : l'état d'origine est noté, donc ce que `_apply_cli_assistant_mode` écrit dans
        # `os.environ` est défait après le test (un `delenv` seul d'une variable absente ne note rien).
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    return monkeypatch


@pytest.mark.parametrize("command", ["core", "voice", "control-center", "launch"])
def test_each_runtime_command_takes_the_mode_and_the_origin(command):
    args = app._parser().parse_args([command, "--mode", "symphonia-assistant", "--symphonia-url", "http://localhost:8000/"])
    assert (args.mode, args.symphonia_url) == ("symphonia-assistant", "http://localhost:8000/")
    assert app._parser().parse_args([command]).mode is None  # rien donné : l'environnement ou le défaut local décide


def test_launch_takes_a_state_file_and_no_credential_option():
    args = app._parser().parse_args(["launch", "--mode", "symphonia-assistant", "--symphonia-url", ORIGIN,
                                     "--state-file", "/x/state.json"])
    assert args.state_file == "/x/state.json"
    with pytest.raises(SystemExit):
        app._parser().parse_args(["launch", "--login-link", "https://x/?token=abc"])  # § 2 : jamais en argument


def test_the_cli_mode_reaches_the_process_environment_through_the_single_resolver(clean_env):
    args = app._parser().parse_args(["core", "--mode", "symphonia-assistant", "--symphonia-url", "http://localhost:8000/"])
    app._apply_cli_assistant_mode(args)
    import os
    assert os.environ["JARVIS_ASSISTANT_MODE"] == "symphonia"
    assert os.environ["JARVIS_SYMPHONIA_URL"] == "http://localhost:8000"  # normalisée
    assert resolve_assistant_mode(environ=os.environ).is_symphonia  # chaque lecteur du processus voit le même fait


def test_without_cli_options_the_environment_is_untouched_and_local_stays_the_default(clean_env):
    app._apply_cli_assistant_mode(app._parser().parse_args(["voice"]))
    import os
    assert "JARVIS_ASSISTANT_MODE" not in os.environ
    assert C.process_assistant_mode().mode is AssistantMode.LOCAL


@pytest.mark.parametrize("argv, code", [
    (["voice", "--symphonia-url", ORIGIN], "symphonia_url_without_mode"),
    (["core", "--mode", "symphonia-assistant"], "symphonia_url_missing"),
    (["control-center", "--mode", "symphonia-assistant", "--symphonia-url", "http://10.0.0.5:8000"], "symphonia_url_insecure"),
])
def test_a_refused_mode_is_explicit_and_exits_2(clean_env, capsys, argv, code):
    with pytest.raises(AssistantModeError) as refused:
        app._apply_cli_assistant_mode(app._parser().parse_args(argv))
    assert refused.value.code == code
    clean_env.setattr(app, "load_project_environment", lambda: None)
    clean_env.setattr(app, "report_fatal", lambda *a, **k: None)
    clean_env.setattr(sys, "argv", ["jarvis", *argv])
    with pytest.raises(SystemExit) as exited:
        app.main()
    assert exited.value.code == 2
    assert capsys.readouterr().err.strip().startswith("Jarvis: ")


# ====================================================================== § 3 : voix


@pytest.mark.parametrize("settings", [{"voice_arch": "legacy"}, {}, SIMPLE, FRONT, DUPLEX,
                                      {**DUPLEX, "voice_arch": "legacy", "voice_surface": {"back_brain_delegation": True}}])
def test_assistant_mode_forces_continuous_brain_without_delegation(settings):
    composition = resolve_voice_composition(settings, environ={**ASSISTANT_ENV, "JARVIS_VOICE_ARCH": "legacy"})
    assert composition.direct_conversation is False  # ni Simple, ni Front Brain, ni Duplex : aucun modèle vocal ne répond
    assert composition.selection.compatibility.execution_mode == "continuous_brain"
    assert composition.back_brain_delegation is False
    from jarvis.runtime import realtime_tools
    assert realtime_tools.tools_for(continuous_brain=True) == []  # le catalogue de la surface est vide


def test_local_mode_keeps_every_architecture_exactly_as_before():
    assert resolve_voice_composition({"voice_arch": "legacy"}, environ={}).selection.compatibility.execution_mode == "legacy"
    assert resolve_voice_composition(DUPLEX, environ={}).direct_conversation is True
    assert resolve_voice_composition({"voice_arch": "legacy"}, environ={"JARVIS_ASSISTANT_MODE": "local"}
                                     ).selection.compatibility.execution_mode == "legacy"


def test_containment_never_rewrites_the_stored_settings():
    stored = {**DUPLEX, "voice_arch": "legacy", "voice_stack": "openai_realtime", "audio_input_device": "mic-3",
              "voice_stack_settings": {"openai_realtime": {"voice": "cedar", "turn_mode": "auto"}}}
    before = json.loads(json.dumps(stored))
    contained = C.contained_voice_settings(stored)
    assert stored == before
    assert "voice_architecture" not in contained and contained["voice_arch"] == "continuous_brain"
    assert contained["voice_surface"] == {"back_brain_delegation": False}
    assert contained["audio_input_device"] == "mic-3" and contained["voice_stack_settings"] == stored["voice_stack_settings"]


def test_no_phantom_voice_switch_while_the_stored_choice_is_ignored():
    running = resolve_voice_composition({"voice_arch": "legacy"}, environ=ASSISTANT_ENV).configuration_id
    plan = plan_voice_switch({"voice_arch": "legacy"}, {**DUPLEX, "voice_arch": "continuous_brain"},
                             running_configuration_id=running, environ=ASSISTANT_ENV)
    assert plan is None  # même composition effective des deux côtés : la Voix n'est pas relancée pour rien


def test_an_unreadable_mode_never_falls_back_to_a_local_voice():
    with pytest.raises(AssistantModeError):
        resolve_voice_composition({}, environ={"JARVIS_ASSISTANT_MODE": "symphonia"})  # URL absente


async def test_voice_refuses_gemini_live_in_assistant_mode_before_opening_anything(tmp_path, clean_env):
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    (runtime / "control-center-settings.json").write_text(json.dumps({"voice_stack": "gemini_live", "voice_arch": "legacy"}),
                                                          encoding="utf-8")
    for key, value in {**ASSISTANT_ENV, "JARVIS_RUNTIME_DIR": str(runtime), "JARVIS_DATA_ROOT": str(tmp_path / "data")}.items():
        clean_env.setenv(key, value)
    with pytest.raises(RuntimeError) as refused:
        await app._run_voice_v2()
    assert C.VOICE_STACK_REFUSED in str(refused.value) and "OpenAI Realtime" in str(refused.value)
    events = [json.loads(line) for line in (runtime / "trace.jsonl").read_text(encoding="utf-8").splitlines()]
    kinds = [row.get("kind") for row in events]
    assert "voice.assistant_mode.contained" in kinds and "voice.assistant_mode.stack_refused" in kinds
    assert not (runtime / "core.token").exists()  # refusé avant le jeton de Core : rien n'a été ouvert


# ====================================================================== § 3 : Control Center


@pytest.fixture
def assistant_control(tmp_path, clean_env):
    return ControlCenter(runtime_root=tmp_path, project_root=tmp_path, assistant=SYMPHONIA)


@pytest.fixture
def local_control(tmp_path, clean_env):
    return ControlCenter(runtime_root=tmp_path, project_root=tmp_path)


def _journal(control: ControlCenter) -> list[dict]:
    path = control.journal.trace_path
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


@pytest.mark.parametrize("handler, request_factory", [
    ("agent_ask", lambda: JsonRequest({"text": "quelle heure est-il ?"})),
    ("agent_send", lambda: JsonRequest({"text": "bonjour"})),
    ("agent_start", lambda: None),
    ("agent_restart", lambda: None),
    ("agent_console_open", lambda: None),
    ("agent_binding_activate", lambda: None),
])
async def test_every_route_that_would_make_the_local_agent_answer_is_refused(assistant_control, handler, request_factory):
    started = []
    assistant_control.board_brains.foreground_agent = lambda: started.append("agent") or pytest.fail("agent touched")
    response = await getattr(assistant_control, handler)(request_factory())
    assert response.status == 409
    body = json.loads(response.text)
    assert body["ok"] is False and body["code"] == C.LOCAL_BRAIN_REFUSED and ORIGIN in body["error"]
    assert started == []
    refusals = [row for row in _journal(assistant_control) if row.get("kind") == "agent.assistant_mode_refused"]
    assert refusals and refusals[-1]["data"]["code"] == C.LOCAL_BRAIN_REFUSED


async def test_local_mode_keeps_the_agent_routes(local_control):
    from jarvis.runtime.control_center import _local_brain_refusal
    assert _local_brain_refusal(local_control, "/api/agent/ask") is None
    assert _local_brain_refusal(SimpleNamespace(), "/api/agent/console/open") is None  # hôte sans mode : inchangé


async def _settings(control: ControlCenter) -> dict:
    return json.loads((await control.get_settings(None)).text)


async def test_settings_say_what_is_locked(assistant_control, local_control):
    locked = (await _settings(assistant_control))["assistant_containment"]
    assert locked["active"] is True and locked["symphonia_origin"] == ORIGIN
    assert locked["locked_settings"] == ["agent_cli", "voice_arch", "voice_architecture"]
    assert (await _settings(local_control))["assistant_containment"] == {"active": False}


async def test_saving_the_form_as_shown_is_accepted_and_other_settings_are_preserved(assistant_control, tmp_path):
    shown = await _settings(assistant_control)
    response = await assistant_control.save_settings(JsonRequest({
        "cli": {"agent": shown["cli"]["agent"]}, "voice": {"arch": shown["voice"]["arch"]}, "active_timeout_s": "45"}))
    assert response.status == 200
    stored = json.loads((tmp_path / "control-center-settings.json").read_text(encoding="utf-8"))
    assert stored["active_timeout_s"] == "45"


@pytest.mark.parametrize("payload, locked", [
    ({"cli": {"agent": "codex"}}, "agent_cli"),
    ({"voice": {"arch": "legacy"}}, "voice_arch"),
    ({"voice_arch": "legacy"}, "voice_arch"),
    ({"voice": {"brain_compatibility": True}}, "voice_arch"),
])
async def test_changing_the_main_brain_or_the_voice_architecture_is_refused(assistant_control, tmp_path, payload, locked):
    settings_file = tmp_path / "control-center-settings.json"
    before = settings_file.read_text(encoding="utf-8") if settings_file.exists() else None
    with pytest.raises(web.HTTPConflict) as refused:
        await assistant_control.save_settings(JsonRequest(payload))
    assert refused.value.headers[SETTINGS_ERROR_CODE_HEADER] == C.SETTING_LOCKED
    assert "Mode assistant Symphonia" in refused.value.text
    after = settings_file.read_text(encoding="utf-8") if settings_file.exists() else None
    assert after == before  # rien d'écrit
    rows = [row for row in _journal(assistant_control) if row.get("kind") == "settings.assistant_mode_locked"]
    assert locked in rows[-1]["data"]["settings"]


async def test_local_mode_still_changes_the_voice_architecture(local_control, tmp_path):
    response = await local_control.save_settings(JsonRequest({"voice_arch": "legacy"}))
    assert response.status == 200
    assert json.loads((tmp_path / "control-center-settings.json").read_text(encoding="utf-8"))["voice_arch"] == "legacy"


# ---------------------------------------------------------------------- fenêtre du cerveau Core


async def test_the_core_brain_picker_is_locked_with_its_reason(tmp_path):
    from tests.unit.test_brain_config import _service

    service, store, _switches, _journal_ = _service(tmp_path, {"agent_cli": "claude"})
    service.main_brain_lock = C.lock_reason(SYMPHONIA)
    fields = (await service.describe("core"))["fields"]
    for name in ("provider", "model"):
        assert fields[name]["editable"] is False and fields[name]["locked_by"] == "assistant_mode"
        assert ORIGIN in fields[name]["reason"]
    assert fields["instructions"]["editable"] is True and fields["delegation"]["editable"] is True  # conservés
    revision = (await service.describe("core"))["revision"]
    for body in ({"provider": "codex"}, {"model": "claude-haiku-5"}, {"provider": "codex", "model": ""}):
        with pytest.raises(BrainConfigError) as refused:
            await service.patch("core", {"base_revision": revision, **body})
        assert refused.value.code == FIELD_LOCKED and refused.value.status == 423
    assert store.read()["agent_cli"] == "claude"


async def test_the_control_center_wires_the_lock_into_the_brain_window(assistant_control, local_control):
    assert assistant_control.brain_config.main_brain_lock == C.lock_reason(SYMPHONIA)
    assert local_control.brain_config.main_brain_lock is None


# ====================================================================== § 8 : `/api/status`


class FakeCore:
    def __init__(self, health=None, error: Exception | None = None) -> None:
        self.health_payload, self.error, self.calls = health, error, 0

    async def replay_on_401(self, call):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return await call(SimpleNamespace(health=self._health))

    async def _health(self):
        return self.health_payload

    async def close(self):
        return None


class Journal:
    def __init__(self) -> None:
        self.rows: list[tuple[str, str, dict]] = []

    def emit(self, kind, message, *, level="info", data=None):
        self.rows.append((kind, level, data or {}))


@pytest.mark.parametrize("name", ["ready", "degraded"])
async def test_the_core_block_is_relayed_unchanged(name):
    block = fixture(name)
    core = FakeCore({"ready": True, "assistant": block})
    assert await AssistantStatusView(SYMPHONIA, core).read() == block


async def test_local_mode_never_reads_core():
    core = FakeCore({"assistant": fixture("ready")})
    local = AssistantModeConfig()
    assert await AssistantStatusView(local, core).read() == fixture("local") == LOCAL_BLOCK
    assert core.calls == 0


@pytest.mark.parametrize("core, code", [
    (FakeCore(error=ConnectionError("refused")), "assistant_status_core_unreachable"),
    (FakeCore({"ready": True}), "assistant_status_block_missing"),
    (FakeCore({"assistant": {"mode": "symphonia", "connection": "ready"}}), "assistant_status_block_invalid"),
])
async def test_core_unreachable_or_unreadable_is_the_local_block_said_once(core, code):
    journal = Journal()
    view = AssistantStatusView(SYMPHONIA, core, journal=journal)
    assert await view.read() == LOCAL_BLOCK and await view.read() == LOCAL_BLOCK
    assert [row for row in journal.rows if row[0] == "ui.assistant_status_unavailable"] == [
        ("ui.assistant_status_unavailable", "warning", {"code": code, **({"exception_type": "ConnectionError"}
                                                                          if "unreachable" in code else {})})]
    core.error, core.health_payload = None, {"assistant": fixture("ready")}
    assert await view.read() == fixture("ready")
    assert journal.rows[-1][0] == "ui.assistant_status_recovered"


async def test_a_local_core_behind_an_assistant_control_center_is_relayed_and_said():
    journal = Journal()
    view = AssistantStatusView(SYMPHONIA, FakeCore({"assistant": {"mode": "local"}}), journal=journal)
    assert await view.read() == {"mode": "local"}
    assert journal.rows[-1][2]["code"] == "assistant_status_mode_mismatch"


def test_the_pure_relay_rule():
    assert assistant_block_from_health({"assistant": fixture("degraded")}) == (fixture("degraded"), None)
    assert assistant_block_from_health("not json")[1] == "assistant_status_block_missing"


async def test_api_status_carries_the_block_and_the_containment(tmp_path, clean_env):
    control = ControlCenter(runtime_root=tmp_path, project_root=tmp_path, assistant=SYMPHONIA,
                            assistant_status=AssistantStatusView(SYMPHONIA, FakeCore({"assistant": fixture("degraded")})))
    status = json.loads((await control.status(None)).text)
    assert status["assistant"] == fixture("degraded")
    assert status["assistant_containment"]["active"] is True
    local = ControlCenter(runtime_root=tmp_path / "l", project_root=tmp_path)
    status = json.loads((await local.status(None)).text)
    assert status["assistant"] == {"mode": "local"} and status["assistant_containment"] == {"active": False}
