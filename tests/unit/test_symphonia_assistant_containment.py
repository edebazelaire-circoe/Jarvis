"""Mode assistant Symphonia : « un seul cerveau répond » (`docs/symphonia-assistant-mode.md` §§ 1, 3, 8 ; Slice 05).

Chaque chemin qui ferait répondre un modèle local est fermé, et chaque fermeture est prouvée ici :

- ligne de commande → résolveur unique → environnement du processus (et refus explicite, sortie 2) ;
- Voix (D04 révisée, décisions Humain D01/D02/Q2 du 2026-12-08) : composition Duplex GPT-Live 1.1 délégant au PA
  (orchestration cerveau, délégation client) par défaut, `continuous_brain` sur choix explicite
  (`assistant_voice_composition`), jamais Simple ni Front Brain ni la voie spéculative, toujours sans délégation Back
  Brain, quel que soit le choix enregistré ou `JARVIS_VOICE_ARCH` ; aucune bascule fantôme ; Gemini Live refusée ;
  le réglage du mode assistant écrit et validé par `POST /api/settings` ;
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
from jarvis.domain.live_prompt import LIVE_PROMPT_ID
from jarvis.domain.maestro_identity import IDENTITY_PROMPT_SOURCE
from jarvis.domain.voice_architecture import DuplexVoiceConfig, VoiceConfigError
from jarvis.runtime.voice_composition import resolve_voice_composition
from jarvis.runtime.voice_switch import plan_voice_switch
from jarvis.v2_config import DEFAULT_LIVE_MODEL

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


STORED_CHOICES = [{"voice_arch": "legacy"}, {}, SIMPLE, FRONT, DUPLEX,
                  {**DUPLEX, "voice_arch": "legacy", "voice_surface": {"back_brain_delegation": True}},
                  _selection({"architecture": "duplex", "brain_orchestration": False,
                              "conversation_model": {"provider_id": "openai", "model_id": "gpt-live-1"}})]
ROLLBACK = {C.ASSISTANT_VOICE_COMPOSITION_SETTING: "continuous_brain"}


@pytest.mark.parametrize("settings", STORED_CHOICES)
def test_assistant_mode_composes_duplex_live_1_1_delegating_to_the_pa_by_default(settings):
    composition = resolve_voice_composition(settings, environ={**ASSISTANT_ENV, "JARVIS_VOICE_ARCH": "legacy"})
    config = composition.selection.config
    assert isinstance(config, DuplexVoiceConfig) and not composition.selection.uses_compatibility_runtime
    # GPT-Live 1.1 (D01) même si un Duplex `gpt-live-1` est enregistré en mode local : ce choix y est verrouillé.
    assert config.conversation_model.provider_id == "openai" and config.conversation_model.model_id == DEFAULT_LIVE_MODEL
    # Le PA seul Core : orchestration cerveau et délégation client toujours, jamais la voie spéculative locale.
    assert config.brain_orchestration is True and config.client_delegation is True
    assert composition.back_brain_delegation is False and composition.assistant_mode is True
    assert composition.assistant_composition == "duplex" and composition.stack_id == "openai_realtime"


@pytest.mark.parametrize("settings", STORED_CHOICES)
def test_continuous_brain_stays_selectable_as_the_rollback(settings):
    composition = resolve_voice_composition({**settings, **ROLLBACK},
                                            environ={**ASSISTANT_ENV, "JARVIS_VOICE_ARCH": "legacy"})
    assert composition.direct_conversation is False  # ni Simple, ni Front Brain, ni Duplex : aucun modèle vocal ne répond
    assert composition.selection.compatibility.execution_mode == "continuous_brain"
    assert composition.back_brain_delegation is False and composition.assistant_composition == "continuous_brain"
    from jarvis.runtime import realtime_tools
    assert realtime_tools.tools_for(continuous_brain=True) == []  # le catalogue de la surface est vide


def test_the_assistant_duplex_identity_carries_the_maestro_prompt_not_the_local_one():
    assistant = resolve_voice_composition({}, environ=ASSISTANT_ENV)
    local_same_selection = resolve_voice_composition({"voice_architecture": assistant.selection.to_dict()}, environ={})
    assert local_same_selection.assistant_mode is False
    # Même sélection, autres règles : l'identité change (la Voix locale n'est jamais prise pour celle de Maestro).
    assert assistant.configuration_id != local_same_selection.configuration_id
    assert IDENTITY_PROMPT_SOURCE != LIVE_PROMPT_ID


@pytest.mark.parametrize("value", ["simple", "front_brain", "legacy", "Duplex", "", 1, True, ["duplex"]])
def test_an_unknown_stored_composition_is_refused_never_coerced(value):
    with pytest.raises(VoiceConfigError) as refused:
        resolve_voice_composition({C.ASSISTANT_VOICE_COMPOSITION_SETTING: value}, environ=ASSISTANT_ENV)
    assert refused.value.code == C.VOICE_COMPOSITION_INVALID
    # Le mode local ne lit pas ce réglage : rien n'y change.
    assert resolve_voice_composition({C.ASSISTANT_VOICE_COMPOSITION_SETTING: value, "voice_arch": "legacy"},
                                     environ={}).selection.compatibility.execution_mode == "legacy"


def test_local_mode_keeps_every_architecture_exactly_as_before():
    assert resolve_voice_composition({"voice_arch": "legacy"}, environ={}).selection.compatibility.execution_mode == "legacy"
    assert resolve_voice_composition(DUPLEX, environ={}).direct_conversation is True
    assert resolve_voice_composition(DUPLEX, environ={}).selection.config.conversation_model.model_id == "gpt-live-1"
    assert resolve_voice_composition({**DUPLEX, **ROLLBACK}, environ={}).selection.config.conversation_model.model_id == "gpt-live-1"
    assert resolve_voice_composition({"voice_arch": "legacy"}, environ={"JARVIS_ASSISTANT_MODE": "local"}
                                     ).selection.compatibility.execution_mode == "legacy"


@pytest.mark.parametrize("choice", [{}, ROLLBACK])
def test_containment_never_rewrites_the_stored_settings(choice):
    stored = {**DUPLEX, **choice, "voice_arch": "legacy", "voice_stack": "openai_realtime", "audio_input_device": "mic-3",
              "voice_stack_settings": {"openai_realtime": {"voice": "cedar", "turn_mode": "auto"}}}
    before = json.loads(json.dumps(stored))
    contained = C.contained_voice_settings(stored)
    assert stored == before
    if choice:
        assert "voice_architecture" not in contained and contained["voice_arch"] == "continuous_brain"
    else:
        assert contained["voice_architecture"]["config"]["conversation_model"]["model_id"] == DEFAULT_LIVE_MODEL
        assert contained["voice_architecture"]["config"]["brain_orchestration"] is True
        # GPT-Live n'émet jamais `speech_started` : `provider` ne coupait plus jamais (2026-12-12).
        assert contained["voice_architecture"]["config"]["barge_in_decider"] == "local"
    assert contained["voice_surface"] == {"back_brain_delegation": False}
    assert contained["audio_input_device"] == "mic-3" and contained["voice_stack_settings"] == stored["voice_stack_settings"]


@pytest.mark.parametrize("choice", [{}, ROLLBACK])
def test_no_phantom_voice_switch_while_the_stored_choice_is_ignored(choice):
    running = resolve_voice_composition({"voice_arch": "legacy", **choice}, environ=ASSISTANT_ENV).configuration_id
    plan = plan_voice_switch({"voice_arch": "legacy", **choice}, {**DUPLEX, **choice, "voice_arch": "continuous_brain"},
                             running_configuration_id=running, environ=ASSISTANT_ENV)
    assert plan is None  # même composition effective des deux côtés : la Voix n'est pas relancée pour rien


def test_choosing_the_rollback_or_duplex_again_asks_for_exactly_one_voice_switch():
    to_rollback = plan_voice_switch({}, ROLLBACK, environ=ASSISTANT_ENV)
    back_to_duplex = plan_voice_switch(ROLLBACK, {C.ASSISTANT_VOICE_COMPOSITION_SETTING: "duplex"}, environ=ASSISTANT_ENV)
    assert to_rollback is not None and back_to_duplex is not None
    assert back_to_duplex.target_configuration_id == resolve_voice_composition({}, environ=ASSISTANT_ENV).configuration_id


def test_an_unreadable_mode_never_falls_back_to_a_local_voice():
    with pytest.raises(AssistantModeError):
        resolve_voice_composition({}, environ={"JARVIS_ASSISTANT_MODE": "symphonia"})  # URL absente


def test_duplex_ignores_a_stored_gemini_stack_it_never_uses():
    composition = resolve_voice_composition({"voice_stack": "gemini_live", "voice_arch": "legacy"}, environ=ASSISTANT_ENV)
    assert composition.stack_id == "openai_realtime" and composition.assistant_composition == "duplex"


async def test_voice_refuses_gemini_live_in_assistant_mode_before_opening_anything(tmp_path, clean_env):
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    (runtime / "control-center-settings.json").write_text(json.dumps({"voice_stack": "gemini_live", "voice_arch": "legacy",
                                                                      **ROLLBACK}), encoding="utf-8")
    for key, value in {**ASSISTANT_ENV, "JARVIS_RUNTIME_DIR": str(runtime), "JARVIS_DATA_ROOT": str(tmp_path / "data")}.items():
        clean_env.setenv(key, value)
    with pytest.raises(RuntimeError) as refused:
        await app._run_voice_v2()
    assert C.VOICE_STACK_REFUSED in str(refused.value) and "OpenAI Realtime" in str(refused.value)
    events = [json.loads(line) for line in (runtime / "trace.jsonl").read_text(encoding="utf-8").splitlines()]
    kinds = [row.get("kind") for row in events]
    assert "voice.assistant_mode.contained" in kinds and "voice.assistant_mode.stack_refused" in kinds
    assert not (runtime / "core.token").exists()  # refusé avant le jeton de Core : rien n'a été ouvert


class _StopAfterSleepTimer(Exception):
    """Sentinelle : la Voix a passé la garde du mode assistant et le minuteur de veille, on s'arrête là."""


@pytest.mark.parametrize("stored, composition, close_after", [
    ({}, "duplex", 300.0),
    ({"active_timeout_s": "0"}, "duplex", 300.0),  # « jamais » ne vaut pas pour une séance GPT-Live facturée
    ({"active_timeout_s": "120"}, "duplex", 120.0),
    (ROLLBACK, "continuous_brain", 300.0),
    ({**ROLLBACK, "active_timeout_s": "0"}, "continuous_brain", 0.0),  # retour arrière : rien ne change
])
async def test_voice_starts_the_assistant_composition_and_bounds_a_live_session_by_the_sleep_timer(
        tmp_path, clean_env, stored, composition, close_after):
    from jarvis.protocol import client as protocol_client
    from jarvis.runtime import simple_wake_word
    from jarvis.v2_config import V2Settings, VoiceArchitecture

    runtime = tmp_path / "runtime"
    runtime.mkdir()
    (runtime / "core.token").write_text("t" * 32, encoding="utf-8")
    (runtime / "control-center-settings.json").write_text(json.dumps({
        **SIMPLE, **stored, "voice_arch": "legacy", "openai_api_key": "sk-test-not-a-real-key"}), encoding="utf-8")
    for key, value in ASSISTANT_ENV.items():
        clean_env.setenv(key, value)
    settings = V2Settings(tmp_path / "data", runtime, "127.0.0.1", 1, "Europe/Paris", runtime / "core.token", 12, 90.0,
                          "unused", "cedar", True, VoiceArchitecture.LEGACY)
    clean_env.setattr(V2Settings, "load", classmethod(lambda cls: settings))

    async def ready(self):
        return {"ready": True}

    def stop(**_kwargs):
        raise _StopAfterSleepTimer

    clean_env.setattr(protocol_client.LocalCoreClient, "health", ready)
    clean_env.setattr(simple_wake_word, "simple_wake_backends", stop)
    clean_env.setattr(app, "_idle_speech_detector", lambda *args: None)
    with pytest.raises(_StopAfterSleepTimer):
        await app._run_voice_v2()
    rows = [json.loads(line) for line in (runtime / "trace.jsonl").read_text(encoding="utf-8").splitlines()]
    [contained] = [row["data"] for row in rows if row.get("kind") == "voice.assistant_mode.contained"]
    assert contained["composition"] == composition and contained["back_brain_delegation"] is False
    if composition == "duplex":
        assert contained["live_model"] == DEFAULT_LIVE_MODEL and contained["brain_orchestration"] is True
    [timer] = [row["data"] for row in rows if row.get("kind") == "voice.assistant_mode.sleep_timer"]
    assert timer["session_close_after_s"] == close_after and timer["composition"] == composition
    assert timer["live_standby"] is (False if composition == "duplex" else None)
    assert timer["replaced_live_idle_timeout_s"] == (10.0 if composition == "duplex" else None)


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


async def test_settings_expose_the_assistant_voice_composition_and_its_choices(assistant_control):
    composition = (await _settings(assistant_control))["assistant_containment"]["voice_composition"]
    assert composition["setting"] == "assistant_voice_composition" and composition["writable"] is True
    assert composition["value"] == composition["default"] == "duplex" and composition["problem"] is None
    assert [choice["id"] for choice in composition["choices"]] == ["duplex", "continuous_brain"]
    assert composition["choices"][0]["live_model"] == DEFAULT_LIVE_MODEL
    assert (await _settings(assistant_control))["assistant_containment"]["voice_architecture"] == "duplex"


@pytest.mark.parametrize("value", ["continuous_brain", "duplex"])
async def test_the_assistant_voice_composition_is_writable_in_assistant_mode(assistant_control, tmp_path, value):
    settings_file = tmp_path / "control-center-settings.json"
    assert (await assistant_control.save_settings(JsonRequest({"active_timeout_s": "45"}))).status == 200
    before = json.loads(settings_file.read_text(encoding="utf-8"))
    response = await assistant_control.save_settings(JsonRequest({"assistant_voice_composition": value}))
    assert response.status == 200
    stored = json.loads(settings_file.read_text(encoding="utf-8"))
    assert stored.pop("assistant_voice_composition") == value
    assert stored == before  # rien d'autre n'est réécrit (ni `voice_arch`, ni `voice_architecture`)
    body = json.loads(response.text)["assistant_containment"]
    assert body["voice_composition"]["value"] == body["voice_architecture"] == value


@pytest.mark.parametrize("value", ["simple", "front_brain", "legacy", "", None, 3, ["duplex"]])
async def test_an_unknown_assistant_voice_composition_is_refused_with_its_code(assistant_control, local_control,
                                                                                tmp_path, value):
    settings_file = tmp_path / "control-center-settings.json"
    before = settings_file.read_text(encoding="utf-8") if settings_file.exists() else None
    for control in (assistant_control, local_control):
        with pytest.raises(web.HTTPBadRequest) as refused:
            await control.save_settings(JsonRequest({"assistant_voice_composition": value}))
        assert refused.value.headers[SETTINGS_ERROR_CODE_HEADER] == C.VOICE_COMPOSITION_INVALID
    after = settings_file.read_text(encoding="utf-8") if settings_file.exists() else None
    assert after == before


async def test_a_hand_written_unknown_composition_is_shown_as_a_problem_not_hidden(assistant_control, tmp_path):
    (tmp_path / "control-center-settings.json").write_text(json.dumps({"assistant_voice_composition": "simple"}),
                                                           encoding="utf-8")
    block = (await _settings(assistant_control))["assistant_containment"]
    assert block["voice_architecture"] is None and block["voice_composition"]["stored"] == "simple"
    assert block["voice_composition"]["problem"]["code"] == C.VOICE_COMPOSITION_INVALID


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
