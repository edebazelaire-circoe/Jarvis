"""Sous-titres de Maestro (`docs/symphonia-assistant-mode.md` § 8 ter) : écriture par Voice, lecture par la fenêtre.

Décision Humain du 2026-12-11 : dans la fenêtre de Maestro, et **seulement la voix de Maestro**.

Épinglé ici :
- l'écrivain (`MaestroCaptions`) : fragments cumulés par sortie, finale du fournisseur, nouvelle sortie qui remplace,
  barge-in qui efface et fait taire la sortie coupée, écritures regroupées (le dernier texte part toujours) ;
- la lecture (`read_caption`, `GET /api/maestro/caption`) : Voice hors ligne, sous-titre périmé ou abîmé = rien ;
  route réservée à la boucle locale ; la remise à zéro du bus efface le sous-titre ;
- le bridge : le texte suit la lecture (affiché quand l'audio reçu avant lui a été joué), un barge-in l'efface, la
  sortie coupée n'en écrit plus, une panne de sous-titre n'arrête jamais la voix ; la parole de l'utilisateur n'y
  entre jamais.
"""

from __future__ import annotations

import asyncio
import json

from aiohttp.test_utils import TestClient, TestServer
import pytest

from jarvis.domain.v2 import ProtocolEnvelope
from jarvis.runtime.control_center import READ_GUARDED_ROUTES, VOICE_HEARTBEAT_MAX_AGE_S, ControlCenter
from jarvis.runtime.maestro_captions import (
    CAPTION_FILE, MAX_AGE_S, MAX_TEXT_CHARS, PAYLOAD_KEYS, ROUTE, SCHEMA, SCHEMA_VERSION, MaestroCaptions, read_caption,
)
from jarvis.runtime.visual_signals import VisualSignalBus
from tests.unit.test_v2_barge_in import (
    CHUNK_MS, ControllableSession, CountingAudio, RecordingCore, RecordingJournal, audio_delta, feed,
    output_started, speech_started, transcript,
)


def delta(text: str, **payload: object) -> ProtocolEnvelope:
    return ProtocolEnvelope(message_type="realtime.assistant_transcript_delta", payload={"text": text, **payload})


def final(text: str, **payload: object) -> ProtocolEnvelope:
    return ProtocolEnvelope(message_type="realtime.assistant_transcript", payload={"text": text, **payload})


class Clock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


def written(tmp_path) -> dict | None:
    path = tmp_path / CAPTION_FILE
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


# ------------------------------------------------------------------------------------------------------ l'écrivain


def test_fragments_add_up_per_output_and_a_new_output_replaces_the_old(tmp_path):
    captions = MaestroCaptions(tmp_path, write_every_s=0)
    captions.observe("realtime.assistant_transcript_delta", {"text": "Bonjour", "speech_id": "s1"})
    captions.observe("realtime.assistant_transcript_delta", {"text": ", je regarde.", "speech_id": "s1"})
    assert written(tmp_path)["text"] == "Bonjour, je regarde." and written(tmp_path)["id"] == "s1"
    assert written(tmp_path)["final"] is False
    captions.observe("realtime.assistant_transcript_delta", {"text": "Voilà", "output_id": "out-9"})
    assert written(tmp_path)["text"] == "Voilà" and written(tmp_path)["id"] == "out-9"


def test_the_provider_final_replaces_the_fragments(tmp_path):
    captions = MaestroCaptions(tmp_path, write_every_s=0)
    captions.observe("realtime.assistant_transcript_delta", {"text": "Bonjur", "speech_id": "s1"})
    captions.observe("realtime.assistant_transcript", {"text": "Bonjour.", "speech_id": "s1"})
    assert written(tmp_path) | {"ts": 0} == {"id": "s1", "text": "Bonjour.", "final": True, "ts": 0}


def test_other_messages_and_empty_openings_write_nothing(tmp_path):
    captions = MaestroCaptions(tmp_path, write_every_s=0)
    captions.observe("realtime.transcript_delta", {"text": "ce que dit la personne"})
    captions.observe("realtime.transcript", {"text": "ce que dit la personne"})
    captions.observe("realtime.assistant_transcript_delta", {"text": "  ", "speech_id": "s1"})
    assert written(tmp_path) is None


def test_a_cut_output_is_erased_and_never_written_again(tmp_path):
    captions = MaestroCaptions(tmp_path, write_every_s=0)
    captions.observe("realtime.assistant_transcript_delta", {"text": "Je vais vous", "speech_id": "s1"})
    captions.cut({"s1"})
    assert written(tmp_path) is None and captions.current is None
    captions.observe("realtime.assistant_transcript_delta", {"text": " expliquer", "speech_id": "s1"})
    assert written(tmp_path) is None
    captions.observe("realtime.assistant_transcript_delta", {"text": "D'accord.", "speech_id": "s2"})
    assert written(tmp_path)["text"] == "D'accord."


def test_a_long_answer_keeps_its_end(tmp_path):
    captions = MaestroCaptions(tmp_path, write_every_s=0)
    captions.observe("realtime.assistant_transcript_delta", {"text": "mot " * 3000 + "fin.", "speech_id": "s1"})
    text = written(tmp_path)["text"]
    assert len(text) <= MAX_TEXT_CHARS and text.endswith("fin.") and text.startswith("mot ")


def test_writes_are_grouped_without_a_loop_never_lost(tmp_path):
    clock = Clock()
    captions = MaestroCaptions(tmp_path, clock=clock, write_every_s=0.1)
    captions.observe("realtime.assistant_transcript_delta", {"text": "Un", "speech_id": "s1"})
    assert written(tmp_path)["text"] == "Un"
    clock.now += 0.01
    # Sans boucle asyncio (appel hors Voice), rien n'est différé : le texte part tout de suite.
    captions.observe("realtime.assistant_transcript_delta", {"text": " deux", "speech_id": "s1"})
    assert written(tmp_path)["text"] == "Un deux"


async def test_writes_are_grouped_and_the_last_text_always_lands(tmp_path):
    captions = MaestroCaptions(tmp_path, write_every_s=0.05)
    captions.observe("realtime.assistant_transcript_delta", {"text": "Un", "speech_id": "s1"})
    for word in (" deux", " trois", " quatre."):
        captions.observe("realtime.assistant_transcript_delta", {"text": word, "speech_id": "s1"})
    assert written(tmp_path)["text"] == "Un"  # regroupé : une écriture au plus par intervalle
    await asyncio.sleep(0.12)
    assert written(tmp_path)["text"] == "Un deux trois quatre."


async def test_clear_drops_a_pending_write(tmp_path):
    captions = MaestroCaptions(tmp_path, write_every_s=0.05)
    captions.observe("realtime.assistant_transcript_delta", {"text": "Un", "speech_id": "s1"})
    captions.observe("realtime.assistant_transcript_delta", {"text": " deux", "speech_id": "s1"})
    captions.clear()
    await asyncio.sleep(0.1)
    assert written(tmp_path) is None


def test_the_bus_reset_erases_the_caption(tmp_path):
    MaestroCaptions(tmp_path, write_every_s=0).observe(
        "realtime.assistant_transcript_delta", {"text": "Bonjour", "speech_id": "s1"})
    VisualSignalBus(tmp_path).offline()
    assert written(tmp_path) is None


# ----------------------------------------------------------------------------------------------------- la lecture


def test_the_reader_gives_the_text_only_while_voice_beats(tmp_path):
    bus = VisualSignalBus(tmp_path)
    MaestroCaptions(tmp_path, write_every_s=0).observe(
        "realtime.assistant_transcript_delta", {"text": "Bonjour", "speech_id": "s1"})
    offline = read_caption(tmp_path, heartbeat_max_age_s=VOICE_HEARTBEAT_MAX_AGE_S)
    assert tuple(offline) == PAYLOAD_KEYS
    assert offline | {} == {"schema": SCHEMA, "schema_version": SCHEMA_VERSION, "online": False, "state": "idle",
                            "id": None, "text": "", "final": False, "age_ms": None}
    bus.heartbeat()
    bus.state("speaking")
    online = read_caption(tmp_path, heartbeat_max_age_s=VOICE_HEARTBEAT_MAX_AGE_S)
    assert online["online"] is True and online["state"] == "speaking"
    assert online["text"] == "Bonjour" and online["id"] == "s1" and 0 <= online["age_ms"] < 5_000


def test_a_stale_or_broken_caption_is_nothing(tmp_path):
    bus = VisualSignalBus(tmp_path)
    bus.heartbeat()
    path = tmp_path / CAPTION_FILE
    path.write_text(json.dumps({"id": "s1", "text": "Ancien", "final": True, "ts": 0}), encoding="utf-8")
    assert read_caption(tmp_path, heartbeat_max_age_s=VOICE_HEARTBEAT_MAX_AGE_S)["text"] == ""
    path.write_text("{abîmé", encoding="utf-8")
    assert read_caption(tmp_path, heartbeat_max_age_s=VOICE_HEARTBEAT_MAX_AGE_S)["text"] == ""
    import time
    now = time.time()
    path.write_text(json.dumps({"id": "s1", "text": "Récent", "ts": now - MAX_AGE_S + 5}), encoding="utf-8")
    assert read_caption(tmp_path, heartbeat_max_age_s=VOICE_HEARTBEAT_MAX_AGE_S, now=now)["text"] == "Récent"


@pytest.fixture
def control(tmp_path, monkeypatch):
    for name in ("OPENAI_API_KEY", "PORCUPINE_ACCESS_KEY", "JARVIS_VOICE_ARCH"):
        monkeypatch.delenv(name, raising=False)
    return ControlCenter(runtime_root=tmp_path, project_root=tmp_path)


async def test_the_route_serves_the_caption_on_the_loopback_only(control, tmp_path):
    assert ROUTE in READ_GUARDED_ROUTES
    bus = VisualSignalBus(tmp_path)
    bus.heartbeat()
    MaestroCaptions(tmp_path, write_every_s=0).observe(
        "realtime.assistant_transcript_delta", {"text": "Bonjour", "speech_id": "s1"})
    async with TestClient(TestServer(control._app)) as client:
        page = await client.get(ROUTE, headers={"Host": "127.0.0.1:8765", "Origin": "http://127.0.0.1:8765",
                                                "Sec-Fetch-Site": "same-origin"})
        assert page.status == 200 and page.headers["Cache-Control"] == "no-store"
        assert (await page.json())["text"] == "Bonjour"
        for headers in ({"Host": "127.0.0.1:8765", "Origin": "https://evil.example"},
                        {"Host": "127.0.0.1:8765", "Sec-Fetch-Site": "cross-site"},
                        {"Host": "evil.example:8765"}):
            refused = await client.get(ROUTE, headers=headers)
            assert refused.status == 403, headers


# ------------------------------------------------------------------------------------------------------- le bridge


class RecordingCaptions:
    """Note ce que le bridge confie aux sous-titres, et l'audio déjà joué à cet instant."""

    def __init__(self, audio: CountingAudio, *, fail: bool = False) -> None:
        self.audio, self.fail = audio, fail
        self.calls: list[tuple] = []

    def observe(self, message_type: str, payload: dict) -> None:
        if self.fail:
            raise OSError("disque plein")
        self.calls.append(("observe", payload.get("text"), self.audio.playback_cursor().played_ms))

    def cut(self, keys) -> None:  # noqa: ANN001
        self.calls.append(("cut", tuple(sorted(keys))))

    def clear(self) -> None:
        self.calls.append(("clear",))


def bridge_with(captions_for, *, journal=None):  # noqa: ANN001
    from jarvis.runtime.realtime_audio import RealtimeConversationBridge
    from tests.unit.test_v2_barge_in import CONVERSATION

    audio, session = CountingAudio(), ControllableSession()
    captions = captions_for(audio)
    bridge = RealtimeConversationBridge(core=RecordingCore(), session=session, conversation_id=CONVERSATION,
                                        audio=audio, on_addressed=lambda: None, on_mute=lambda: None,
                                        auto_turn=True, continuous=True, journal=journal, captions=captions)
    return bridge, audio, captions


async def test_the_text_follows_the_audio_played_before_it():
    bridge, audio, captions = bridge_with(RecordingCaptions)
    out = {"output_id": "out-1", "speech_id": "s1"}
    await feed(bridge, [output_started(**out), audio_delta(2, **out), delta("Bonjour,", **out),
                        audio_delta(3, **out), delta(" ça va ?", **out), audio_delta(1, **out)])
    observed = [call for call in captions.calls if call[0] == "observe"]
    assert observed == [("observe", "Bonjour,", 2 * CHUNK_MS), ("observe", " ça va ?", 5 * CHUNK_MS)]
    assert captions.calls[-1] == ("clear",)  # fin de séance : rien ne reste à l'écran


async def test_a_barge_in_erases_the_caption_and_silences_the_cut_output():
    bridge, audio, captions = bridge_with(RecordingCaptions)
    out = {"output_id": "out-1", "speech_id": "s1"}
    await feed(bridge, [output_started(**out), audio_delta(2, **out), delta("Je vais vous", **out),
                        audio_delta(1, **out), speech_started(), delta(" expliquer", **out), audio_delta(1, **out)])
    names = [call[0] for call in captions.calls]
    assert names.index("cut") > names.index("observe")
    cut = next(call for call in captions.calls if call[0] == "cut")
    assert "s1" in cut[1]
    assert [call[1] for call in captions.calls if call[0] == "observe"] == ["Je vais vous"]


async def test_the_users_words_never_reach_the_captions():
    bridge, audio, captions = bridge_with(RecordingCaptions)
    await feed(bridge, [ProtocolEnvelope(message_type="realtime.transcript_delta", payload={"text": "secret"}),
                        transcript("mon code est 1234")])
    assert [call for call in captions.calls if call[0] == "observe"] == []


async def test_a_failing_caption_never_stops_the_voice():
    journal = RecordingJournal()
    bridge, audio, captions = bridge_with(lambda audio: RecordingCaptions(audio, fail=True), journal=journal)
    out = {"output_id": "out-1", "speech_id": "s1"}
    await feed(bridge, [output_started(**out), delta("Un", **out), audio_delta(2, **out), delta(" deux", **out),
                        audio_delta(2, **out)])
    assert audio.playback_cursor().played_ms == 4 * CHUNK_MS
    assert journal.count("voice.caption_failed") == 1


async def test_the_real_writer_behind_the_bridge(tmp_path):
    seen: list[str] = []

    class Spy(MaestroCaptions):
        def _write(self) -> None:
            super()._write()
            if self.current:
                seen.append(self.current["text"])

    bridge, audio, _ = bridge_with(lambda audio: Spy(tmp_path, write_every_s=0))
    out = {"output_id": "out-1", "speech_id": "s1"}
    await feed(bridge, [output_started(**out), delta("Bonjour", **out), audio_delta(1, **out),
                        delta(" à tous.", **out), audio_delta(1, **out)])
    assert seen[-1] == "Bonjour à tous."
    assert written(tmp_path) is None  # la séance finie, le sous-titre est effacé
