"""La voix Live dans le processus Voice (`app._run_voice_v2`) : Duplex reçoit la sélection, Realtime jamais.

Contrat : `docs/voice-profiles.md` § Champ de voix. Même montage sans audio ni réseau que `test_app.py`.
"""

from __future__ import annotations

import json

import pytest

from jarvis import app
from jarvis.domain.voice_architecture import DuplexVoiceConfig, VoiceModelRef
from jarvis.runtime import voice_profiles as vp
from jarvis.runtime.voice_architecture_config import VoiceArchitectureSettings
from jarvis.runtime.voice_composition import resolve_voice_composition
from tests import support_maestro_identity as fake_identity
from tests.unit.test_app import _StopVoice, _start_voice, _voice_startup

CUSTOM = "voice_68e9c2b1a7f0"
INVENTORY = {vp.CUSTOM_VOICES_SETTING: [vp.VoiceProfile(CUSTOM, "Comédie", vp.DEMO_VOICE_DESCRIPTION, 0).to_settings()],
             vp.LIVE_VOICE_SETTING: CUSTOM,
             "voice_stack_settings": {"openai_realtime": {"voice": "ash"}}}


async def test_duplex_opens_the_selected_custom_voice_with_its_description(tmp_path, monkeypatch):
    from jarvis.runtime.live_frontend_session import LiveFrontendSession

    config = DuplexVoiceConfig(VoiceModelRef("openai", "gpt-live-1.1"))
    captured = _voice_startup(tmp_path, monkeypatch, env_arch=None, overrides={
        "voice_architecture": VoiceArchitectureSettings(config).to_dict(), **INVENTORY})
    connection: dict = {}

    async def connect(**kwargs):
        connection.update(kwargs)
        return object()

    monkeypatch.setattr(LiveFrontendSession, "connect", staticmethod(connect))
    with pytest.raises(_StopVoice):
        await app._run_voice_v2()
    await captured["realtime_factory"]({"voice_ledger": {"revision": 1}})

    assert connection["voice"] == CUSTOM and connection["voice_description"] == vp.DEMO_VOICE_DESCRIPTION
    status = vp.read_live_voice_status(captured["runtime_root"])
    assert status["selected"]["voice"] == CUSTOM and status["refused"] is None
    # L'identité publiée par Voice est celle que la page calcule : aucune bascule fantôme.
    stored = json.loads((captured["runtime_root"] / "control-center-settings.json").read_text(encoding="utf-8"))
    assert captured["configuration_id"] == resolve_voice_composition(stored, environ={}).configuration_id


async def test_continuous_brain_keeps_the_shared_builtin_voice_whatever_live_voice_says(tmp_path, monkeypatch):
    captured = _voice_startup(tmp_path, monkeypatch, env_arch=None,
                              overrides={"voice_arch": "continuous_brain", **INVENTORY})
    stack = await _start_voice(captured)
    assert captured["connect"]["voice"] == "ash"
    assert stack["data"]["voice"] == "ash" and stack["data"]["live_voice"] is None
    assert not (captured["runtime_root"] / vp.LIVE_VOICE_STATUS_FILE).exists()


def test_assistant_mode_keeps_no_local_live_voice_and_local_mode_does():
    env = {"JARVIS_ASSISTANT_MODE": "symphonia", "JARVIS_SYMPHONIA_URL": "http://127.0.0.1:8000"}
    assert resolve_voice_composition(INVENTORY, environ=env).live_voice is None
    assert resolve_voice_composition(INVENTORY, environ={}).live_voice is None  # pas Duplex par défaut en local
    local_duplex = {**INVENTORY, "voice_architecture": VoiceArchitectureSettings(
        DuplexVoiceConfig(VoiceModelRef("openai", "gpt-live-1.1"))).to_dict()}
    assert resolve_voice_composition(local_duplex, environ={}).live_voice == CUSTOM
    rollback = {**INVENTORY, "assistant_voice_composition": "continuous_brain"}
    assert resolve_voice_composition(rollback, environ=env).live_voice is None


async def test_assistant_mode_opens_each_session_from_the_symphonia_identity(tmp_path, monkeypatch):
    """Mode assistant : voix, reprise et instructions viennent de l'identité relue par Core à chaque séance ; les
    anciennes valeurs locales ne servent pas."""
    from jarvis.runtime.live_frontend_session import LiveFrontendSession
    from jarvis.runtime.maestro_identity_client import MaestroIdentityClient

    served = [fake_identity.identity(live_voice="sage"), fake_identity.identity(live_voice="verse", revision=4)]

    async def current(self):
        return served.pop(0)

    monkeypatch.setattr(MaestroIdentityClient, "current", current)
    captured = _voice_startup(tmp_path, monkeypatch, env_arch=None, overrides=dict(INVENTORY))
    monkeypatch.setenv("JARVIS_ASSISTANT_MODE", "symphonia")
    monkeypatch.setenv("JARVIS_SYMPHONIA_URL", "http://127.0.0.1:9")
    connections: list = []

    async def connect(**kwargs):
        connections.append(kwargs)
        return object()

    monkeypatch.setattr(LiveFrontendSession, "connect", staticmethod(connect))
    with pytest.raises(_StopVoice):
        await app._run_voice_v2()
    for _ in range(2):
        await captured["realtime_factory"]({"voice_ledger": {"revision": 1}})

    assert [item["voice"] for item in connections] == ["sage", "verse"]
    assert connections[0]["identity"].instructions_for("sage") == fake_identity.RULES
    assert connections[0]["assistant_mode"] is True


async def test_assistant_mode_without_any_identity_opens_no_session(tmp_path, monkeypatch):
    from jarvis.domain.maestro_identity import MaestroIdentityUnavailable, unavailable_message
    from jarvis.runtime.live_frontend_session import LiveFrontendSession
    from jarvis.runtime.maestro_identity_client import MaestroIdentityClient

    async def read(self):
        raise MaestroIdentityUnavailable("maestro_identity_unreachable", 503,
                                         unavailable_message("Symphonia est injoignable."))

    monkeypatch.setattr(MaestroIdentityClient, "read", read)
    captured = _voice_startup(tmp_path, monkeypatch, env_arch=None, overrides={})
    monkeypatch.setenv("JARVIS_ASSISTANT_MODE", "symphonia")
    monkeypatch.setenv("JARVIS_SYMPHONIA_URL", "http://127.0.0.1:9")

    async def connect(**kwargs):
        raise AssertionError("no GPT-Live session without Maestro's identity")

    monkeypatch.setattr(LiveFrontendSession, "connect", staticmethod(connect))
    with pytest.raises(_StopVoice):
        await app._run_voice_v2()
    with pytest.raises(MaestroIdentityUnavailable, match="L'identité de Maestro dans Symphonia n'est pas disponible"):
        await captured["realtime_factory"]({})
