"""Couper le micro / couper le son de Maestro (Slice 16, `docs/voice-lifecycle.md` › *Mute buttons*).

- le micro coupé : le vrai callback PortAudio remet du silence à la capture et à la file d'envoi, la séance reste
  ouverte ; au repos, le mot d'éveil et la parole d'IDLE sont suspendus, la touche reste ; rendu = engagement ;
- le son coupé : silence joué en temps réel par un multiplicateur distinct du gain du barge-in, fin de parole prouvée ;
- l'état vit dans `PersistentVoiceRuntime` et se repose sur chaque nouvel objet audio ;
- le fil fenêtre -> Control Center -> fichier -> Voice -> fichier -> `/api/status`, chaque bascule journalisée.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time

import numpy as np
import pytest

import jarvis.runtime.realtime_audio as realtime_audio
from jarvis.domain.v2 import VoiceLifecycleState, utc_now
from jarvis.domain.voice_rest import RestLevel
from jarvis.runtime.control_center import ControlCenter
from jarvis.runtime.realtime_audio import SoundDeviceRealtimeAudio
from jarvis.runtime.visual_signals import VisualSignalBus
from jarvis.runtime.voice_mute import apply_voice_mute_request, voice_mute_loop
from jarvis.runtime.voice_v2 import PersistentVoiceRuntime
from jarvis.v2_config import VoiceArchitecture
from tests.unit.test_realtime_audio_lifecycle import FakeInputStream, FakeOutputStream
from tests.unit.test_v2_speech_scheduler import FakeAudio, FakeClock, FakeCore, FakeVoiceSession, RecordingJournal
from tests.unit.test_voice_rest_levels import RestWakeWord

LOUD = (np.full(1200, 9000, dtype=np.int16)).tobytes()


# ------------------------------------------------------------------ audio : le micro


class RecordingCapture:
    """Capture duplex de test : garde ce qu'elle reçoit et le rend tel quel, avec un signal de voix proche."""

    def __init__(self) -> None:
        self.frames: list[bytes] = []
        self.released: list[bool] = []

    def process(self, raw: bytes):  # noqa: ANN201
        self.frames.append(raw)
        return raw, (("near_end",) if any(raw) else ())

    def release_near_end(self, *, learn: bool = True) -> None:
        self.released.append(learn)


async def _opened_audio(monkeypatch, capture=None):  # noqa: ANN001, ANN202
    callbacks = []

    class FakeSoundDevice:
        @staticmethod
        def RawInputStream(**kwargs):  # noqa: ANN003, N802
            callbacks.append(kwargs["callback"])
            return FakeInputStream()

        @staticmethod
        def RawOutputStream(**kwargs):  # noqa: ANN003, N802
            return FakeOutputStream()

    monkeypatch.setitem(sys.modules, "sounddevice", FakeSoundDevice)
    audio = SoundDeviceRealtimeAudio(capture=capture)
    await audio.start()
    return audio, callbacks[0]


async def _drain(audio):  # noqa: ANN001, ANN202
    await asyncio.sleep(0.01)
    sent = []
    while not audio._queue.empty():  # noqa: SLF001
        sent.append(audio._queue.get_nowait())  # noqa: SLF001
    return sent


async def test_a_muted_microphone_sends_silence_of_the_same_length_and_no_voice_signal(monkeypatch):
    capture = RecordingCapture()
    audio, callback = await _opened_audio(monkeypatch, capture)
    signals: list[str] = []
    audio.on_capture_signal = signals.append
    callback(LOUD, 1200, None, None)
    assert (await _drain(audio)) == [LOUD] and signals == ["near_end"]

    audio.set_input_muted(True)
    assert audio.input_muted is True and capture.released == [False]  # garde refermée sans apprendre
    signals.clear()
    callback(LOUD, 1200, None, None)
    sent = await _drain(audio)
    # Même longueur, que du silence, et la capture (vérificateur du propriétaire compris) n'a rien entendu non plus.
    assert sent == [bytes(len(LOUD))] and capture.frames[-1] == bytes(len(LOUD))
    assert signals == [] and audio.input_speech_active is False

    audio.set_input_muted(False)
    callback(LOUD, 1200, None, None)
    assert (await _drain(audio)) == [LOUD]
    await audio.close()


async def test_a_muted_microphone_without_duplex_capture_also_sends_silence(monkeypatch):
    audio, callback = await _opened_audio(monkeypatch)
    audio.set_input_muted(True)
    callback(LOUD, 1200, None, None)
    assert (await _drain(audio)) == [bytes(len(LOUD))]
    assert audio.captured_bytes == len(LOUD)  # le périphérique vit : la preuve d'entrée ne tombe pas
    await audio.close()


# ------------------------------------------------------------------ audio : le son


def test_a_muted_sound_plays_silence_without_marking_the_speech_incomplete():
    audio = SoundDeviceRealtimeAudio()
    block = (np.full(2400, 8000, dtype=np.int16)).tobytes()
    assert audio._apply_gain(block) == block  # noqa: SLF001
    audio.set_output_muted(True)
    ramp = np.frombuffer(audio._apply_gain(block), dtype=np.int16)  # noqa: SLF001
    assert ramp[0] == 8000 and ramp[-1] == 0  # rampe : pas de clic
    assert not any(np.frombuffer(audio._apply_gain(block), dtype=np.int16))  # noqa: SLF001
    # Le son coupé n'est pas un barge-in : la parole jouée en silence reste entière, sa fin se prouve.
    assert audio._write_incomplete is False  # noqa: SLF001
    audio.set_output_muted(False)
    back = np.frombuffer(audio._apply_gain(block), dtype=np.int16)  # noqa: SLF001
    assert back[0] == 0 and back[-1] == 8000
    assert audio._apply_gain(block) == block  # noqa: SLF001


async def test_the_barge_in_gain_reset_does_not_unmute_the_sound():
    audio = SoundDeviceRealtimeAudio()
    audio._output = FakeOutputStream()  # noqa: SLF001
    audio.set_output_muted(True)
    audio.set_output_gain(0.2)
    await audio.stop_output()  # le barge-in remet le gain à 1.0 …
    assert audio._output_gain == 1.0 and audio.output_muted is True  # noqa: SLF001  … jamais le son coupé
    block = (np.full(2400, 8000, dtype=np.int16)).tobytes()
    audio._apply_gain(block)  # noqa: SLF001
    assert not any(np.frombuffer(audio._apply_gain(block), dtype=np.int16))  # noqa: SLF001


# ------------------------------------------------------------------ runtime : l'état vit avec le processus

IDLE_AFTER_S, SLEEP_AFTER_S = 10.0, 30.0


class CountingWakeWord(RestWakeWord):
    def __init__(self) -> None:
        super().__init__()
        self.calls: list[str] = []

    async def suspend_for_active_session(self) -> None:
        self.calls.append("suspend_for_active_session")

    async def resume(self) -> None:
        self.calls.append("resume")


def _runtime(monkeypatch, journal):  # noqa: ANN001, ANN202
    FakeAudio.instances.clear()
    clock = FakeClock()
    clock.value = utc_now()
    monkeypatch.setattr(realtime_audio, "SoundDeviceRealtimeAudio", FakeAudio)
    core, session, wakeword = FakeCore(), FakeVoiceSession(), CountingWakeWord()

    async def active_board():
        return {}

    core.active_board = active_board

    async def factory(context):  # noqa: ANN001, ANN202
        del context
        return session

    runtime = PersistentVoiceRuntime(
        wakeword=wakeword, core=core, realtime_factory=factory, active_timeout_s=IDLE_AFTER_S,
        sleep_timeout_s=SLEEP_AFTER_S, clock=clock, journal=journal, auto_turn=True,
        voice_arch=VoiceArchitecture.CONTINUOUS_BRAIN,
    )
    return runtime, wakeword, clock


async def test_mutes_survive_a_session_reopen_and_reach_the_new_audio(monkeypatch):
    journal = RecordingJournal()
    runtime, wakeword, clock = _runtime(monkeypatch, journal)
    run_task = asyncio.create_task(runtime.run())
    try:
        await wakeword.queue.put("f9")
        await journal.wait_until(lambda: journal.count("audio.start") == 1)
        first = FakeAudio.instances[-1]
        assert await runtime.set_microphone_muted(True) is True
        assert runtime.set_sound_muted(True) is True
        assert (first.input_muted, first.output_muted) == (True, True)
        assert runtime.runtime.state is VoiceLifecycleState.ACTIVE  # la séance reste ouverte
        # Le temps coupé compte comme du silence : la séance retombe au repos par le délai habituel …
        clock.advance(IDLE_AFTER_S + 1)
        assert await runtime.check_timeout() is True
        assert "resume" not in wakeword.calls  # … sans rendre le micro au mot d'éveil
        assert wakeword.listening[-1] is False  # ni à la parole d'IDLE
        # … et une séance rouverte (touche) garde les deux coupures.
        await wakeword.queue.put("f9")
        await journal.wait_until(lambda: journal.count("audio.start") == 2)
        second = FakeAudio.instances[-1]
        assert second is not first and (second.input_muted, second.output_muted) == (True, True)
        assert [e["data"]["muted"] for e in journal.of("voice.mute.microphone")] == [True]
        assert [e["data"]["muted"] for e in journal.of("voice.mute.sound")] == [True]
    finally:
        run_task.cancel()
        await asyncio.gather(run_task, return_exceptions=True)


async def test_at_rest_the_muted_microphone_suspends_the_wake_word_and_unmuting_is_an_engagement(monkeypatch):
    journal = RecordingJournal()
    runtime, wakeword, clock = _runtime(monkeypatch, journal)
    assert runtime.runtime.state is VoiceLifecycleState.BACKGROUND and runtime.rest_level is RestLevel.SLEEP
    assert await runtime.set_microphone_muted(True) is True
    assert wakeword.calls == ["suspend_for_active_session"]  # la touche, elle, reste armée
    assert wakeword.listening[-1] is False
    assert await runtime.set_microphone_muted(True) is False  # idempotent, rien de journalisé deux fois
    clock.advance(SLEEP_AFTER_S * 3)
    assert await runtime.set_microphone_muted(False) is True
    assert wakeword.calls == ["suspend_for_active_session", "resume"]
    # Rendre le micro, c'est revenir vers Maestro : IDLE (la parole rouvre), horloge de SLEEP repartie.
    assert runtime.rest_level is RestLevel.IDLE and wakeword.listening[-1] is True
    assert await runtime.check_timeout() is False and runtime.rest_level is RestLevel.IDLE
    rows = journal.of("voice.mute.microphone")
    assert [row["data"]["muted"] for row in rows] == [True, False]
    assert rows[-1]["data"]["rest_level"] == "idle" and rows[-1]["data"]["source"] == "window"


# ------------------------------------------------------------------ fil : fenêtre -> Voice -> fenêtre


class JsonRequest:
    def __init__(self, payload: object) -> None:
        self.payload = payload

    async def json(self) -> object:
        return self.payload


class StubVoice:
    def __init__(self) -> None:
        self.microphone, self.sound = False, False

    async def set_microphone_muted(self, muted: bool, *, source: str) -> bool:
        self.microphone = muted
        return True

    def set_sound_muted(self, muted: bool, *, source: str) -> bool:
        self.sound = muted
        return True

    def mute_report(self) -> dict[str, object]:
        return {"microphone": self.microphone, "sound": self.sound}


@pytest.fixture
def control(tmp_path, monkeypatch):
    monkeypatch.setattr("jarvis.environment.load_project_environment", lambda: None)
    return ControlCenter(runtime_root=tmp_path, project_root=tmp_path)


def _beat(root) -> None:  # noqa: ANN001
    (root / ".voice_heartbeat").write_text(f"{time.time()}\n", encoding="utf-8")


async def test_the_window_request_reaches_voice_and_status_shows_only_what_voice_applied(control, tmp_path):
    routes = {(r.method, r.resource.canonical) for r in control._app.router.routes()}  # noqa: SLF001
    assert ("POST", "/api/voice/mute") in routes
    bus, voice, journal = VisualSignalBus(tmp_path), StubVoice(), RecordingJournal()
    _beat(tmp_path)
    loop = asyncio.create_task(voice_mute_loop(voice, bus, journal, poll_s=0.01))
    try:
        await asyncio.sleep(0.05)
        status = json.loads((await control.status(None)).text)["voice_mute"]
        assert status == {"available": True, "microphone": False, "sound": False, "pending": False, "wanted": None}
        answer = json.loads((await control.save_voice_mute(JsonRequest({"microphone": True}))).text)
        assert answer["ok"] is True
        # Pas encore appliquée : l'état voulu est dit en attente, jamais présenté comme acquis.
        assert answer["voice_mute"]["microphone"] is False and answer["voice_mute"]["pending"] is True
        assert answer["voice_mute"]["wanted"] == {"microphone": True, "sound": False}
        # Une seconde bascule avant l'application part de la première.
        await control.save_voice_mute(JsonRequest({"sound": True}))
        await asyncio.sleep(0.08)
        status = json.loads((await control.status(None)).text)["voice_mute"]
        assert status == {"available": True, "microphone": True, "sound": True, "pending": False, "wanted": None}
        assert (voice.microphone, voice.sound) == (True, True)
        assert journal.count("voice.mute.applied") >= 1
    finally:
        loop.cancel()
        await asyncio.gather(loop, return_exceptions=True)
    traced = [json.loads(line) for line in (tmp_path / "trace.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [row["data"].get("microphone", row["data"].get("sound")) for row in traced
            if row["kind"] == "voice.mute.requested"] == [True, True]


async def test_no_voice_means_no_buttons_and_a_coded_refusal(control, tmp_path):
    status = json.loads((await control.status(None)).text)["voice_mute"]
    assert status["available"] is False
    refused = await control.save_voice_mute(JsonRequest({"microphone": True}))
    assert refused.status == 409 and json.loads(refused.text)["code"] == "voice_mute_unavailable"
    assert not (tmp_path / VisualSignalBus.MUTE_REQUEST_FILE).exists()


@pytest.mark.parametrize("payload", [None, {}, {"microphone": "yes"}, {"volume": True}, {"sound": True, "x": 1}, [1]])
async def test_an_unreadable_request_is_a_coded_400(control, tmp_path, payload):
    _beat(tmp_path)
    VisualSignalBus(tmp_path).voice_mute({"microphone": False, "sound": False, "request_id": None})
    refused = await control.save_voice_mute(JsonRequest(payload))
    assert refused.status == 400 and json.loads(refused.text)["code"] == "voice_mute_invalid"


async def test_a_voice_restart_forgets_every_mute(tmp_path):
    bus = VisualSignalBus(tmp_path)
    bus.voice_mute({"microphone": True, "sound": True, "request_id": "r1"})
    bus.request_voice_mute({"microphone": True})
    bus.offline()  # ce que Voice fait à son démarrage
    assert bus.read_voice_mute() is None and bus.read_voice_mute_request() is None


async def test_an_invalid_file_is_ignored_once_and_said(tmp_path):
    bus, voice, journal = VisualSignalBus(tmp_path), StubVoice(), RecordingJournal()
    (tmp_path / VisualSignalBus.MUTE_REQUEST_FILE).write_text(json.dumps({"request_id": "x", "microphone": "on"}))
    handled = await apply_voice_mute_request(voice, bus, journal, None)
    assert handled == "x" and voice.microphone is False
    assert journal.count("voice.mute.request_invalid") == 1
    assert await apply_voice_mute_request(voice, bus, journal, handled) == "x"
    assert journal.count("voice.mute.request_invalid") == 1
