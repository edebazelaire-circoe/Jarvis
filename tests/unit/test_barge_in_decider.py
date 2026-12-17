"""Qui coupe JARVIS quand on lui parle par-dessus : le fournisseur ou ce poste.

Le fil GPT-Live n'émet jamais `speech_started` : en mode « provider », une vraie
voix est rejetée (`barge_in_not_confirmed`) et JARVIS continue. En mode « local »
(défaut), la preuve mesurée localement (voix proche, marge d'énergie) coupe seule.
Même capture duplex réelle, même PCM, un seul paramètre qui change.
"""

from __future__ import annotations

import asyncio

import pytest

from jarvis.domain.voice_architecture import DuplexVoiceConfig, VoiceConfigError, VoiceModelRef
from jarvis.runtime.realtime_audio import NEAR_END_SIGNAL
from tests.unit.test_barge_in_while_thinking import _bridge, _consume, _finish, Microphone
from tests.unit.test_voice_duplex import audio_delta, event, mix, noise, silence, tone, until


async def _jarvis_speaks(queue, bridge):
    await queue.put(event("realtime.output_started", output_id="out-1", speech_id="out-1"))
    await queue.put(audio_delta(40, output_id="out-1", speech_id="out-1", item_id="item-1", content_index=0))
    await until(lambda: bridge._playing)


async def _user_talks_over(decider, *, voice: bool):
    bridge, audio, capture, session, journal, *_ = _bridge(barge_in_decider=decider)
    queue, running = await _consume(bridge)
    microphone = Microphone(capture)
    try:
        await _jarvis_speaks(queue, bridge)
        reference = tone(3.0, amplitude=0.3)
        if voice:
            mic = mix(tone(3.0, amplitude=0.02), silence(1.5) + tone(1.5, amplitude=0.4, freq=180.0),
                      noise(3.0, amplitude=0.001))
        else:
            mic = mix(tone(3.0, amplitude=0.02), noise(3.0, amplitude=0.001))
        microphone.play(mic, reference)
        if voice:
            # Le détecteur réel lève lui-même le candidat quand la voix arrive.
            await until(lambda: microphone.signals >= 1, timeout=5.0)
            bridge._on_capture_signal(NEAR_END_SIGNAL)
        else:
            await asyncio.sleep(0.05)
            bridge._on_capture_signal(NEAR_END_SIGNAL)
        # Jamais de `speech_started` : c'est exactement le fil GPT-Live.
        await asyncio.sleep(2.0)
        return journal, audio, bridge
    finally:
        await _finish(queue, running, microphone)


async def test_local_decider_cuts_on_a_real_voice_without_any_provider_event():
    journal, audio, _ = await _user_talks_over("local", voice=True)
    assert journal.count("voice.barge_in") == 1, journal.of("voice.barge_in_rejected")
    assert audio.stop_output_calls >= 1
    assert journal.of("voice.barge_in_confirming")[0]["data"]["decider"] == "local"


async def test_provider_decider_keeps_waiting_for_an_event_that_never_comes():
    journal, audio, _ = await _user_talks_over("provider", voice=True)
    assert journal.count("voice.barge_in") == 0
    assert journal.of("voice.barge_in_rejected")[-1]["data"]["code"] == "barge_in_not_confirmed"
    assert audio.stop_output_calls == 0


async def test_local_decider_does_not_cut_on_jarvis_own_echo():
    journal, audio, _ = await _user_talks_over("local", voice=False)
    assert journal.count("voice.barge_in") == 0
    assert audio.stop_output_calls == 0
    assert audio.gains[-1] == 1.0 if audio.gains else True


async def test_provider_speech_started_does_not_cut_in_local_mode():
    bridge, audio, capture, session, journal, *_ = _bridge(barge_in_decider="local")
    queue, running = await _consume(bridge)
    microphone = Microphone(capture)
    try:
        await _jarvis_speaks(queue, bridge)
        microphone.play(mix(tone(3.0, amplitude=0.02), noise(3.0, amplitude=0.001)), tone(3.0, amplitude=0.3))
        await asyncio.sleep(0.05)
        await queue.put(event("realtime.speech_started", item_id="echo"))
        await asyncio.sleep(0.5)
        assert journal.count("voice.barge_in") == 0
    finally:
        await _finish(queue, running, microphone)


def test_config_default_is_local_and_validates():
    ref = VoiceModelRef("openai", "gpt-live-1")
    assert DuplexVoiceConfig(ref).barge_in_decider == "local"
    assert DuplexVoiceConfig(ref, barge_in_decider="provider").barge_in_decider == "provider"
    with pytest.raises(VoiceConfigError):
        DuplexVoiceConfig(ref, barge_in_decider="nobody")


# -- Fil GPT-Live : la transcription confirme, et la preuve tenue tranche (12/12/2026) --------------------


async def _talk_over_with_transcript(decider, *, voice: bool, said_by_jarvis: str = "", heard: str = "",
                                     candidate: bool = True):
    """JARVIS parle, un candidat acoustique s'ouvre, puis GPT-Live transcrit `heard`.

    C'est la trace du 12/12/2026 09:20:52 : « C'est bon, c'est ok ça » transcrit
    1,47 s après le candidat, et la réponse jouée jusqu'au bout.
    """

    bridge, audio, capture, session, journal, *_ = _bridge(barge_in_decider=decider)
    queue, running = await _consume(bridge)
    microphone = Microphone(capture)
    try:
        await _jarvis_speaks(queue, bridge)
        if said_by_jarvis:
            await queue.put(event("realtime.assistant_transcript_delta", output_id="out-1", text=said_by_jarvis))
        reference = tone(3.0, amplitude=0.3)
        if voice:
            mic = mix(tone(3.0, amplitude=0.02), silence(1.5) + tone(1.5, amplitude=0.4, freq=180.0),
                      noise(3.0, amplitude=0.001))
        else:
            # L'annulation d'écho du poste a étouffé la voix : la capture ne voit que l'écho.
            mic = mix(tone(3.0, amplitude=0.02), noise(3.0, amplitude=0.001))
        microphone.play(mic, reference)
        await asyncio.sleep(0.05)
        if candidate:
            bridge._on_capture_signal(NEAR_END_SIGNAL)
        await asyncio.sleep(0.1)
        if heard:
            await queue.put(event("realtime.transcript_delta", text=heard, item_id=None))
        await asyncio.sleep(0.6)
        return journal, audio, bridge
    finally:
        await _finish(queue, running, microphone)


@pytest.mark.parametrize("decider", ["provider", "local"])
async def test_live_transcript_of_the_person_confirms_the_candidate_and_cuts(decider):
    journal, audio, _ = await _talk_over_with_transcript(decider, voice=False, heard="C'est bon, c'est ok ça")
    assert journal.count("voice.barge_in") == 1, journal.of("voice.barge_in_rejected")
    assert journal.count("voice.barge_in_transcript_confirmed") == 1
    assert audio.stop_output_calls >= 1


async def test_live_transcript_of_jarvis_own_words_never_cuts():
    journal, audio, _ = await _talk_over_with_transcript(
        "local", voice=False, said_by_jarvis="Je vous affiche la fiche du client tout de suite.",
        heard="la fiche du client")
    assert journal.count("voice.barge_in_transcript_confirmed") == 0
    assert journal.count("voice.barge_in") == 0
    assert audio.stop_output_calls == 0


async def test_live_transcript_without_an_acoustic_candidate_never_cuts():
    journal, audio, _ = await _talk_over_with_transcript("local", voice=False, heard="Attendez", candidate=False)
    assert journal.count("voice.barge_in") == 0
    assert audio.stop_output_calls == 0


async def test_live_transcript_too_short_to_be_words_never_cuts():
    journal, audio, _ = await _talk_over_with_transcript("local", voice=False, heard="Hm")
    assert journal.count("voice.barge_in") == 0


async def _voice_then_quiet(bridge_tweak=None):
    """Une vraie voix, assez longue pour la preuve, puis le silence avant la fin de la fenêtre.

    10/12/2026 09:36:06 : 550 ms de voix, 30 dB de marge, rejetée `barge_in_local_voice_gone`
    à 896 ms d'une fenêtre de 900 ms.
    """

    bridge, audio, capture, session, journal, *_ = _bridge(barge_in_decider="local")
    bridge.barge_in_sustain_s = 2.0  # la fenêtre ne se referme pas d'elle-même pendant le test
    if bridge_tweak is not None:
        bridge_tweak(bridge)
    queue, running = await _consume(bridge)
    microphone = Microphone(capture)
    try:
        await _jarvis_speaks(queue, bridge)
        seconds = 14.0
        voice = silence(1.5) + tone(1.0, amplitude=0.4, freq=180.0) + silence(seconds - 2.5)
        microphone.play(mix(tone(seconds, amplitude=0.02), voice, noise(seconds, amplitude=0.001)),
                        tone(seconds, amplitude=0.3))
        await until(lambda: microphone.signals >= 1, timeout=5.0)
        bridge._on_capture_signal(NEAR_END_SIGNAL)
        await until(lambda: journal.count("voice.barge_in") or journal.count("voice.barge_in_rejected"),
                    timeout=5.0)
        return journal, audio
    finally:
        await _finish(queue, running, microphone)


async def test_local_voice_that_stops_after_enough_evidence_still_cuts():
    journal, audio = await _voice_then_quiet()
    assert journal.count("voice.barge_in") == 1, journal.of("voice.barge_in_rejected")
    assert audio.stop_output_calls >= 1


async def test_local_voice_that_stops_without_enough_evidence_is_rejected():
    # Même scène, preuve jugée insuffisante : c'est le rejet d'avant, `voice_gone`.
    def insufficient(bridge):
        bridge._barge_evidence_sufficient = lambda: False

    journal, audio = await _voice_then_quiet(insufficient)
    assert journal.count("voice.barge_in") == 0
    assert journal.of("voice.barge_in_rejected")[-1]["data"]["code"] == "barge_in_local_voice_gone"


async def test_a_phantom_transcript_without_a_near_end_voice_never_cuts_the_voice():
    """S13 (17/12/2026 10:47:21) : « doute » (5 lettres) transcrit sans aucune voix proche coupait la voix, qui disait « oui je vous
    écoute » à quelqu'un qui n'avait rien dit. Sans candidat acoustique, aucun mot transcrit ne coupe."""

    bridge, audio, capture, session, journal, *_ = _bridge(barge_in_decider="local")
    session.floor_guard = True
    queue, running = await _consume(bridge)
    microphone = Microphone(capture)
    try:
        await _jarvis_speaks(queue, bridge)
        await queue.put(event("realtime.transcript_delta", text="doute", item_id=None))
        await queue.put(event("realtime.transcript_delta", text=" je pense que oui", item_id=None))
        await asyncio.sleep(0.6)
        assert journal.count("voice.barge_in") == 0 and audio.stop_output_calls == 0
    finally:
        await _finish(queue, running, microphone)


async def test_a_real_near_end_voice_with_words_cuts_within_the_confirmation_window():
    journal, audio, _ = await _talk_over_with_transcript("local", voice=False, heard="Attends, je voulais dire autre chose")
    assert journal.count("voice.barge_in") == 1
    assert journal.of("voice.barge_in_transcript_confirmed")[0]["data"]["after_candidate_ms"] <= 1500
    assert audio.stop_output_calls >= 1


async def test_a_single_short_word_with_a_candidate_does_not_cut_on_a_floor_guard_session():
    bridge, audio, capture, session, journal, *_ = _bridge(barge_in_decider="local")
    session.floor_guard = True
    queue, running = await _consume(bridge)
    microphone = Microphone(capture)
    try:
        await _jarvis_speaks(queue, bridge)
        microphone.play(mix(tone(3.0, amplitude=0.02), noise(3.0, amplitude=0.001)), tone(3.0, amplitude=0.3))
        await asyncio.sleep(0.05)
        bridge._on_capture_signal(NEAR_END_SIGNAL)
        await asyncio.sleep(0.1)
        await queue.put(event("realtime.transcript_delta", text="doute", item_id=None))
        await asyncio.sleep(0.5)
        assert journal.count("voice.barge_in_transcript_confirmed") == 0
    finally:
        await _finish(queue, running, microphone)


async def test_a_rejection_because_the_output_finished_never_teaches_the_voice_as_echo():
    """S13 : 10:14:59 « barge_in_output_finished, learned: true, voiced_ms 0 » : la voix de la personne apprise comme écho."""

    bridge, audio, capture, session, journal, *_ = _bridge(barge_in_decider="local")
    learns = []
    audio.release_near_end = lambda learn=True: learns.append(learn)
    queue, running = await _consume(bridge)
    microphone = Microphone(capture)
    try:
        await bridge._reject_barge_confirmation("barge_in_output_finished")
        assert learns == [False]
        assert journal.of("voice.barge_in_rejected")[-1]["data"]["learned"] is False
    finally:
        await _finish(queue, running, microphone)
