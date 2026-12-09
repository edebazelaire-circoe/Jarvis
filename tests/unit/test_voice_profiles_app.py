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


def test_assistant_mode_duplex_carries_the_selection_and_its_rollback_does_not():
    env = {"JARVIS_ASSISTANT_MODE": "symphonia", "JARVIS_SYMPHONIA_URL": "http://127.0.0.1:8000"}
    assert resolve_voice_composition(INVENTORY, environ=env).live_voice == CUSTOM
    rollback = {**INVENTORY, "assistant_voice_composition": "continuous_brain"}
    assert resolve_voice_composition(rollback, environ=env).live_voice is None
