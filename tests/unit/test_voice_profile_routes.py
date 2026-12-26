"""`/api/voices` et la sélection `live_voice` de `POST /api/settings` ; écoute GPT-Live sur fil simulé.

Contrat : `docs/voice-profiles.md`. Aucune clé fournisseur réelle : une clé factice d'environnement, un créateur
simulé, un fil GPT-Live en mémoire.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
from pathlib import Path
import time
import wave

from aiohttp import web
import pytest

from jarvis.adapters.openai_voices import CreatedVoice, VoiceCreationError
from jarvis.domain.voice_architecture import DuplexVoiceConfig, VoiceModelRef
from jarvis.runtime import voice_profiles as vp
from jarvis.runtime.control_center import SETTINGS_ERROR_CODE_HEADER, ControlCenter
from jarvis.runtime.voice_architecture_config import VoiceArchitectureSettings
from jarvis.runtime.voice_preview import PREVIEW_SAMPLE_TEXT, VoicePreviewError, render_preview
from jarvis.runtime.voice_switch import VoiceSwitchBus
from tests import support_maestro_identity as fake_identity
from tests.integration.test_live_duplex_session import LiveWire

KEY = "sk-test-SECRET0123456789"
CUSTOM = "voice_68e9c2b1a7f0"
DUPLEX = VoiceArchitectureSettings(DuplexVoiceConfig(VoiceModelRef("openai", "gpt-live-1.1"))).to_dict()
BODY = {"name": "Comédie", "description": vp.DEMO_VOICE_DESCRIPTION}


class Request:
    def __init__(self, payload: object = None, **match_info: str) -> None:
        self.payload, self.match_info = payload, match_info

    async def json(self) -> object:
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


class FakeCreator:
    def __init__(self, *, gate: asyncio.Event | None = None, failure: VoiceCreationError | None = None) -> None:
        self.calls: list[tuple] = []
        self.gate, self.failure = gate, failure

    def __call__(self, api_key: str) -> "FakeCreator":
        assert api_key == KEY
        return self

    async def create(self, name, description, script_hint=None):
        self.calls.append((name, description, script_hint))
        if self.gate is not None:
            await self.gate.wait()
        if self.failure is not None:
            raise self.failure
        return CreatedVoice(f"{CUSTOM}{len(self.calls)}", name, 1765200000, None)


@pytest.fixture
def control(tmp_path, monkeypatch):
    for name in ("JARVIS_VOICE_ARCH", "JARVIS_ASSISTANT_MODE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    center = ControlCenter(runtime_root=tmp_path, project_root=tmp_path)
    settings = center._settings()
    settings["voice_architecture"] = DUPLEX
    center._write_settings(settings)
    return center


def body(response: web.Response) -> dict:
    return json.loads(response.text)


def everything_written(root: Path) -> str:
    return "\n".join(path.read_text(encoding="utf-8", errors="replace") for path in root.rglob("*") if path.is_file())


def test_the_routes_are_registered(control):
    routes = {(route.method, route.resource.canonical) for route in control._app.router.routes()}
    assert {("GET", "/api/voices"), ("POST", "/api/voices"), ("DELETE", "/api/voices/{voice_id}"),
            ("POST", "/api/voices/{voice}/preview")} <= routes


async def test_get_lists_builtins_inventory_selection_limits_and_disclosure(control):
    payload = body(await control.voice_profile_routes.list_voices(Request()))
    assert payload["builtin"] == list(vp.LIVE_BUILTIN_VOICES) and payload["custom"] == []
    assert payload["selection"]["live_voice"] is None and payload["selection"]["effective"]["source"] == "shared"
    assert payload["composition"] == {"architecture": "duplex", "assistant_composition": None, "duplex": True,
                                      "custom_voices_usable": True, "reason": None}
    assert payload["synthetic"] is True and "imitation" in payload["responsible_use"]
    assert payload["limits"]["max_prompt_voices_per_organization"] == 100
    assert payload["limits"]["creation_zdr_compatible"] is False and payload["limits"]["provider_delete"] is False
    assert payload["creation"] == {"in_progress": False, "api_key_set": True}
    assert payload["demo"]["description"] == vp.DEMO_VOICE_DESCRIPTION and payload["runtime"] is None


async def test_get_explains_why_a_realtime_composition_cannot_use_custom_voices(control):
    settings = control._settings()
    settings.pop("voice_architecture")
    settings["voice_arch"] = "continuous_brain"
    control._write_settings(settings)
    composition = body(await control.voice_profile_routes.list_voices(Request()))["composition"]
    assert composition["duplex"] is False and composition["custom_voices_usable"] is False
    assert "GPT-Live" in composition["reason"]


async def test_create_stores_the_profile_once_and_never_selects_it(control):
    creator = FakeCreator()
    control.voice_profile_routes.creator_factory = creator
    response = await control.voice_profile_routes.create_voice(Request({**BODY, "script_hint": "Bonjour à tous !"}))
    created = body(response)
    assert response.status == 201 and created["created"] is True
    assert created["profile"]["id"] == f"{CUSTOM}1" and created["profile"]["script_hint"] == "Bonjour à tous !"
    stored = json.loads(control.settings_path.read_text(encoding="utf-8"))
    assert [item["id"] for item in stored[vp.CUSTOM_VOICES_SETTING]] == [f"{CUSTOM}1"]
    assert vp.LIVE_VOICE_SETTING not in stored  # jamais choisie d'office
    assert VoiceSwitchBus(control.runtime_root).read_request() is None

    again = await control.voice_profile_routes.create_voice(Request(dict(BODY, script_hint="Bonjour à tous !")))
    assert again.status == 200 and body(again)["reused"] is True and len(creator.calls) == 1
    forced = await control.voice_profile_routes.create_voice(Request({**BODY, "script_hint": "Bonjour à tous !",
                                                                      "force": True}))
    assert forced.status == 201 and len(creator.calls) == 2
    listed = body(await control.voice_profile_routes.list_voices(Request()))["custom"]
    assert [item["id"] for item in listed] == [f"{CUSTOM}1", f"{CUSTOM}2"]


async def test_a_double_click_makes_one_provider_call_and_another_creation_waits(control):
    gate = asyncio.Event()
    creator = FakeCreator(gate=gate)
    control.voice_profile_routes.creator_factory = creator
    first = asyncio.create_task(control.voice_profile_routes.create_voice(Request(dict(BODY))))
    await asyncio.sleep(0)
    second = asyncio.create_task(control.voice_profile_routes.create_voice(Request(dict(BODY))))
    other = await control.voice_profile_routes.create_voice(Request({**BODY, "name": "Autre"}))
    assert other.status == 409 and body(other)["error"]["code"] == "voice_creation_in_progress"
    assert other.headers["X-Jarvis-Error-Code"] == "voice_creation_in_progress"
    gate.set()
    responses = await asyncio.gather(first, second)
    assert len(creator.calls) == 1
    assert sorted(response.status for response in responses) == [200, 201]
    assert {body(response)["profile"]["id"] for response in responses} == {f"{CUSTOM}1"}
    assert len(json.loads(control.settings_path.read_text(encoding="utf-8"))[vp.CUSTOM_VOICES_SETTING]) == 1


async def test_a_caller_that_leaves_does_not_lose_the_created_voice(control):
    gate = asyncio.Event()
    control.voice_profile_routes.creator_factory = FakeCreator(gate=gate)
    caller = asyncio.create_task(control.voice_profile_routes.create_voice(Request(dict(BODY))))
    await asyncio.sleep(0)
    caller.cancel()
    gate.set()
    await asyncio.gather(caller, return_exceptions=True)
    for _ in range(20):
        await asyncio.sleep(0)
    assert vp.inventory(json.loads(control.settings_path.read_text(encoding="utf-8")))


@pytest.mark.parametrize("failure", [
    VoiceCreationError("voice_provider_invalid", "OpenAI a refusé.", status=422, provider_status=400,
                       provider_message="Invalid value for 'prompt'"),
    VoiceCreationError("voice_provider_unauthorized", "Clé refusée.", status=502, provider_status=401),
    VoiceCreationError("voice_provider_forbidden", "Refusé.", status=502, provider_status=403),
    VoiceCreationError("voice_provider_not_found", "Inconnu.", status=502, provider_status=404),
    VoiceCreationError("voice_provider_rate_limited", "Quota.", status=429, provider_status=429),
    VoiceCreationError("voice_provider_unavailable", "Indisponible.", status=502, provider_status=503),
    VoiceCreationError("voice_provider_timeout", "Délai.", status=504),
])
async def test_provider_failures_reach_the_page_and_the_journal_with_their_code(control, failure):
    control.voice_profile_routes.creator_factory = FakeCreator(failure=failure)
    response = await control.voice_profile_routes.create_voice(Request(dict(BODY)))
    error = body(response)["error"]
    assert response.status == failure.status and error["code"] == failure.code
    assert error["provider_status"] == failure.provider_status
    assert response.headers["X-Jarvis-Error-Code"] == failure.code
    assert vp.inventory(control._settings()) == ()
    journal = everything_written(control.runtime_root)
    assert "voice.profile.failed" in journal and failure.code in journal
    assert KEY not in journal and KEY not in response.text


async def test_a_voice_created_but_not_saved_returns_its_id_and_is_journaled(control):
    control.voice_profile_routes.creator_factory = FakeCreator()

    def broken(settings):
        raise OSError("disk full")

    control.voice_profile_routes._write_settings = broken
    response = await control.voice_profile_routes.create_voice(Request(dict(BODY)))
    error = body(response)["error"]
    assert response.status == 500 and error["code"] == "voice_profile_not_saved" and error["detail"] == f"{CUSTOM}1"
    assert "voice.profile.not_saved" in everything_written(control.runtime_root)


async def test_validation_and_a_missing_key_are_refused_before_any_call(control, monkeypatch):
    creator = FakeCreator()
    control.voice_profile_routes.creator_factory = creator
    invalid = await control.voice_profile_routes.create_voice(Request({"name": "x", "description": "court"}))
    assert invalid.status == 400 and body(invalid)["error"]["code"] == "voice_description_too_short"
    unreadable = await control.voice_profile_routes.create_voice(Request(ValueError("not json")))
    assert unreadable.status == 400
    monkeypatch.delenv("OPENAI_API_KEY")
    missing = await control.voice_profile_routes.create_voice(Request(dict(BODY)))
    assert missing.status == 503 and body(missing)["error"]["code"] == "voice_provider_key_missing"
    assert creator.calls == []


async def test_removal_is_local_refuses_the_selected_voice_and_says_the_provider_keeps_it(control):
    control.voice_profile_routes.creator_factory = FakeCreator()
    await control.voice_profile_routes.create_voice(Request(dict(BODY)))
    await control.save_settings(Request({"live_voice": f"{CUSTOM}1"}))
    refused = await control.voice_profile_routes.remove_voice(Request(voice_id=f"{CUSTOM}1"))
    assert refused.status == 409 and body(refused)["error"]["code"] == "voice_profile_selected"
    await control.save_settings(Request({"live_voice": ""}))
    removed = await control.voice_profile_routes.remove_voice(Request(voice_id=f"{CUSTOM}1"))
    assert removed.status == 200 and body(removed)["provider_voice_kept"] is True
    unknown = await control.voice_profile_routes.remove_voice(Request(voice_id=f"{CUSTOM}1"))
    assert unknown.status == 404


# ------------------------------------------------------------------ sélection par POST /api/settings


async def test_selecting_a_custom_voice_requests_one_voice_switch_and_keeps_old_fields(control):
    control.voice_profile_routes.creator_factory = FakeCreator()
    await control.voice_profile_routes.create_voice(Request(dict(BODY)))
    before = VoiceSwitchBus(control.runtime_root).read_request()
    assert before is None
    response = await control.save_settings(Request({"live_voice": f"{CUSTOM}1"}))
    assert body(response)["voice"]["live_voice"] == f"{CUSTOM}1"
    request = VoiceSwitchBus(control.runtime_root).read_request()
    assert request is not None and request.target_architecture == "duplex"
    stored = json.loads(control.settings_path.read_text(encoding="utf-8"))
    assert stored[vp.LIVE_VOICE_SETTING] == f"{CUSTOM}1"
    assert stored.get("realtime_voice", "cedar") in vp.LIVE_BUILTIN_VOICES  # la voix partagée reste intégrée
    (control.runtime_root / ".voice_switch_request").unlink()
    await control.save_settings(Request({"live_voice": f"{CUSTOM}1"}))
    assert VoiceSwitchBus(control.runtime_root).read_request() is None  # même voix : aucune bascule


@pytest.mark.parametrize("value,code", [("voice_notInInventory", "live_voice_unknown"), ("nova!", "live_voice_invalid")])
async def test_an_unknown_selection_is_refused_and_nothing_is_written(control, value, code):
    before = control.settings_path.read_text(encoding="utf-8")
    with pytest.raises(web.HTTPBadRequest) as refused:
        await control.save_settings(Request({"live_voice": value}))
    assert refused.value.headers[SETTINGS_ERROR_CODE_HEADER] == code
    assert control.settings_path.read_text(encoding="utf-8") == before


@pytest.mark.parametrize("payload", [
    {"realtime_voice": CUSTOM},
    {"voice": {"settings": {"openai_realtime": {"voice": CUSTOM}}}},
])
async def test_the_shared_realtime_voice_never_accepts_a_custom_id(control, payload):
    settings = control._settings()
    vp.add_profile(settings, vp.VoiceProfile(CUSTOM, "Comédie", vp.DEMO_VOICE_DESCRIPTION, 0))
    control._write_settings(settings)
    with pytest.raises(web.HTTPBadRequest):
        await control.save_settings(Request(payload))


async def test_get_reports_what_voice_actually_opened_and_a_refusal(control):
    settings = control._settings()
    vp.add_profile(settings, vp.VoiceProfile(CUSTOM, "Comédie", vp.DEMO_VOICE_DESCRIPTION, 0))
    vp.select_live_voice(settings, CUSTOM)
    control._write_settings(settings)
    choice = vp.resolve_live_voice(settings, "cedar")
    vp.write_live_voice_status(control.runtime_root, choice, effective=choice.fallback,
                               refused={"voice": CUSTOM, "code": "voice_provider_failed", "at": time.time()})
    runtime = body(await control.voice_profile_routes.list_voices(Request()))["runtime"]
    assert runtime["matches_settings"] is True and runtime["effective"]["voice"] == "cedar"
    assert runtime["refused"]["code"] == "voice_provider_failed"


# ------------------------------------------------------------------ écoute


class PreviewWire(LiveWire):
    """Fil GPT-Live : silence continu, puis la phrase demandée dite (transcript + audio) après l'accusé."""

    def __init__(self, *, speak: bool = True, start: bool = True) -> None:
        super().__init__()
        self.speak, self.start = speak, start

    async def send_json(self, value):
        if value["type"] == "session.start" and not self.start:
            self.sent.append(value)
            return
        await super().send_json(value)
        if value["type"] == "session.start":
            self.push({"type": "session.output_audio.delta", "delta": base64.b64encode(b"\0\0" * 2400).decode()})
        if value["type"] == "session.commentary.append" and self.speak:
            assert value["delegation_id"] is None and value["content"] == PREVIEW_SAMPLE_TEXT
            self.push({"type": "session.output_transcript.delta", "delta": "Bonjour !", "start_ms": 0, "end_ms": 100})
            for _ in range(3):
                self.push({"type": "session.output_audio.delta",
                           "delta": base64.b64encode(b"\x00\x10" * 2400).decode()})
            self.push({"type": "session.output_audio.delta", "delta": base64.b64encode(b"\0\0" * 2400).decode()})


FAST = {"quiet_s": 0.05, "cap_s": 1.0, "poll_s": 0.01, "start_timeout_s": 0.2, "ack_timeout_s": 0.2,
        "close_timeout_s": 0.2}


async def test_preview_speaks_the_sample_with_the_custom_voice_and_closes_the_session():
    wire = PreviewWire()
    voice = vp.LiveVoice(CUSTOM, "custom", "preview", "Comédie", vp.DEMO_VOICE_DESCRIPTION)
    result = await render_preview(lambda: asyncio.sleep(0, result=wire), voice, **FAST)
    start = wire.sent[0]["session"]
    assert start["audio"]["output"]["voice"] == {"id": CUSTOM} and start["model"] == "gpt-live-1.1"
    assert vp.DEMO_VOICE_DESCRIPTION in start["instructions"]
    assert any(message["type"] == "session.close" for message in wire.sent) and wire.closed and result.closed
    assert result.stop_reason == "quiet" and result.billed_s == 1
    assert result.pcm.startswith(b"\x00\x10")  # le silence d'avant la parole n'est pas gardé
    with wave.open(io.BytesIO(result.wav())) as audio:
        assert (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) == (1, 2, 24000)
        assert audio.getnframes() == len(result.pcm) // 2


async def test_preview_that_never_speaks_is_bounded_by_the_cap_and_still_closed():
    wire = PreviewWire(speak=False)
    with pytest.raises(VoicePreviewError) as failed:
        await render_preview(lambda: asyncio.sleep(0, result=wire), vp.LiveVoice("marin", "builtin", "preview"),
                             **{**FAST, "cap_s": 0.1})
    assert failed.value.code == "voice_preview_silent" and failed.value.detail == "cap"
    assert any(message["type"] == "session.close" for message in wire.sent)


async def test_preview_start_timeout_is_named_and_the_transport_closed():
    wire = PreviewWire(start=False)
    with pytest.raises(VoicePreviewError) as failed:
        await render_preview(lambda: asyncio.sleep(0, result=wire), vp.LiveVoice("marin", "builtin", "preview"),
                             **FAST)
    assert (failed.value.code, failed.value.status) == ("voice_preview_timeout", 504)
    assert wire.closed


async def test_preview_of_a_voice_the_provider_refuses_is_named():
    class Refusing(PreviewWire):
        async def send_json(self, value):
            self.sent.append(value)
            if value["type"] == "session.start":
                self.push({"type": "error", "error": {"code": "voice_not_found"}})

    wire = Refusing()
    with pytest.raises(VoicePreviewError) as failed:
        await render_preview(lambda: asyncio.sleep(0, result=wire), vp.LiveVoice(CUSTOM, "custom", "preview"), **FAST)
    assert (failed.value.code, failed.value.status) == ("voice_preview_refused", 502)


async def test_preview_route_returns_wav_and_journals_the_billed_duration(control):
    settings = control._settings()
    vp.add_profile(settings, vp.VoiceProfile(CUSTOM, "Comédie", vp.DEMO_VOICE_DESCRIPTION, 0))
    control._write_settings(settings)
    wire = PreviewWire()
    routes = control.voice_profile_routes
    routes.connector_factory = lambda api_key: (lambda: asyncio.sleep(0, result=wire))
    routes.preview_options = FAST
    response = await routes.preview_voice(Request(voice=CUSTOM))
    assert response.status == 200 and response.content_type == "audio/wav" and response.body[:4] == b"RIFF"
    journal = everything_written(control.runtime_root)
    assert "voice.preview.completed" in journal and '"billed_s": 1' in journal and KEY not in journal


async def test_preview_is_refused_while_maestro_speaks_or_another_preview_runs(control):
    (control.runtime_root / ".voice_heartbeat").write_text(str(time.time()), encoding="utf-8")
    (control.runtime_root / ".voice_state").write_text("speaking\n", encoding="utf-8")
    routes = control.voice_profile_routes
    routes.connector_factory = lambda api_key: pytest.fail("no session may open while Maestro speaks")
    busy = await routes.preview_voice(Request(voice="marin"))
    assert busy.status == 409 and body(busy)["error"] == {
        "code": "voice_preview_busy", "detail": "voice_speaking", "provider_status": None, "provider_message": None,
        "message": body(busy)["error"]["message"]}
    async with routes._preview_lock:
        again = await routes.preview_voice(Request(voice="marin"))
    assert again.status == 409 and body(again)["error"]["code"] == "voice_preview_in_progress"


async def test_preview_refuses_an_unknown_voice_and_a_missing_key(control, monkeypatch):
    routes = control.voice_profile_routes
    assert (await routes.preview_voice(Request(voice="voice_unknownX"))).status == 404
    assert (await routes.preview_voice(Request(voice="not a voice"))).status == 400
    monkeypatch.delenv("OPENAI_API_KEY")
    missing = await routes.preview_voice(Request(voice="marin"))
    assert missing.status == 503 and body(missing)["error"]["code"] == "voice_provider_key_missing"


# ====================================================================== mode assistant : Symphonia détient la voix


def assistant_control(tmp_path, monkeypatch, connection):
    from jarvis.domain.symphonia_assistant import resolve_assistant_mode

    for name in ("JARVIS_VOICE_ARCH", "JARVIS_ASSISTANT_MODE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    mode = resolve_assistant_mode(environ={"JARVIS_ASSISTANT_MODE": "symphonia",
                                           "JARVIS_SYMPHONIA_URL": "http://127.0.0.1:9"})
    center = ControlCenter(runtime_root=tmp_path, project_root=tmp_path, assistant=mode)
    fake_identity.plug_core(center, tmp_path, connection)
    return center


def stored_locally(root: Path) -> dict:
    path = root / "control-center-settings.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


async def test_assistant_mode_reads_and_writes_voices_in_symphonia_never_on_the_pc(tmp_path, monkeypatch):
    connection = fake_identity.FakeSymphoniaConnection(held=True)
    center = assistant_control(tmp_path, monkeypatch, connection)
    center.voice_profile_routes.creator_factory = FakeCreator()

    created = await center.voice_profile_routes.create_voice(Request(dict(BODY)))
    assert created.status == 201
    voice_id = body(created)["profile"]["id"]
    assert [item["id"] for item in connection.state["custom_voices"]] == [voice_id]

    saved = await center.save_settings(Request({"live_voice": voice_id}))
    assert saved.status == 200 and connection.state["live_voice"] == voice_id
    listed = body(await center.voice_profile_routes.list_voices(Request()))
    assert listed["identity_source"] == "symphonia" and listed["selection"]["live_voice"] == voice_id
    assert [item["id"] for item in listed["custom"]] == [voice_id]
    assert not {"live_voice", "custom_voices"} & set(stored_locally(tmp_path))

    connection.state["live_voice"] = ""
    removed = await center.voice_profile_routes.remove_voice(Request(voice_id=voice_id))
    assert removed.status == 200 and connection.state["custom_voices"] == []


async def test_assistant_mode_shows_symphonia_refusals_and_invents_no_list(tmp_path, monkeypatch):
    from jarvis.adapters.symphonia_brain import SymphoniaCallError

    connection = fake_identity.FakeSymphoniaConnection(held=True)
    connection.failures[("GET", "/api/maestro/identity")] = SymphoniaCallError(
        "identity_read", "symphonia_transport_failed", reaction=None, reason=None, transport=True)
    center = assistant_control(tmp_path, monkeypatch, connection)
    creator = center.voice_profile_routes.creator_factory = FakeCreator()

    listed = await center.voice_profile_routes.list_voices(Request())
    assert listed.status == 503 and body(listed)["error"]["code"] == "maestro_identity_unreachable"
    assert "custom" not in body(listed)
    created = await center.voice_profile_routes.create_voice(Request(dict(BODY)))
    assert created.status == 503 and creator.calls == [], "no provider call when the voice could not be saved"
    saved = await center.save_settings(Request({"live_voice": "sage"}))
    assert saved.status == 503 and saved.headers[SETTINGS_ERROR_CODE_HEADER] == "maestro_identity_unreachable"
    assert "live_voice" not in stored_locally(tmp_path)
