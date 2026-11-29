"""Le réflexe est borné par le fournisseur, et sa consigne ne lui permet qu'une phrase.

Handoff `maestro-latency-navigation-home-app-store`, Slice 01, décision PM-D1. Le
29 novembre 2026, sous Windows, un réflexe a duré 16,4 s : rien ne bornait sa
génération (`response.create` sans `max_output_tokens`) et la persona préfixée
lui accordait « une à trois phrases ». Ces tests verrouillent le plafond envoyé,
son absence sur la parole du cerveau (jamais raccourcie), la consigne d'une seule
phrase et le réglage de calibrage.

Ce qui n'est pas prouvé ici : qu'un vrai modèle s'arrête au plafond, ni que
120 jetons laissent passer un réflexe lent de dix mots et arrêtent une génération qui
s'emballe vers 5 s chez ce fournisseur. C'est la recette HV-01, lue dans
`voice.assistant.generated` (`docs/OPERATIONS.md`).
"""
from __future__ import annotations

import pytest

from jarvis.adapters.openai_realtime import (
    JARVIS_PERSONA,
    PERSONA_LENGTH_RULE,
    REFLEX_MAX_OUTPUT_TOKENS,
    OpenAIRealtimeSession,
    build_reflex_instruction,
)
from jarvis.domain.errors import ConfigurationError
from jarvis.domain.prompt_registry import PromptTarget
from jarvis.domain.v2 import SpeechRequest
from jarvis.runtime.prompt_runtime import prompt_channel, resolve_prompt
from jarvis.v2_config import REFLEX_MAX_OUTPUT_TOKENS_ENV, reflex_max_output_tokens
from tests.unit.test_surface_reflex_policy import FakeHttp, FakeWebSocket, _connect_keywords


async def test_the_reflex_response_carries_a_hard_provider_cap_and_the_brain_speech_none():
    websocket = FakeWebSocket()
    session = OpenAIRealtimeSession(websocket, object(), owns_http=False)  # type: ignore[arg-type]

    await session.speak_reflex(transcript="Compare les prix des deux offres")
    await session.speak(SpeechRequest(conversation_id="conversation", text="Une longue réponse utile."))

    reflex, brain = (message["response"] for message in websocket.sent)
    assert reflex["max_output_tokens"] == REFLEX_MAX_OUTPUT_TOKENS == 120
    # La réponse utile n'est jamais raccourcie : aucun plafond sur la parole du cerveau.
    assert "max_output_tokens" not in brain


def test_the_default_cap_lets_a_slow_ten_word_reflex_through_and_stops_a_runaway_near_five_seconds():
    """The derivation of `REFLEX_MAX_OUTPUT_TOKENS`, kept executable (QA S01 rework 1)."""
    audio_tokens_per_s = 20        # OpenAI « Realtime costs »: 1 token per 50 ms of assistant audio
    text_tokens_per_word = 1.8     # the transcript of the same words, counted in the same output tokens
    slow_words_per_s = 2.2         # the persona's « grave, posé » diction
    slow_ten_word_reflex = 10 / slow_words_per_s * audio_tokens_per_s + 10 * text_tokens_per_word

    assert slow_ten_word_reflex * 1.10 <= REFLEX_MAX_OUTPUT_TOKENS, "a compliant reflex is never cut mid-word"
    runaway_audio_s = (REFLEX_MAX_OUTPUT_TOKENS - 2 * 10) / audio_tokens_per_s
    assert runaway_audio_s <= 5.0, "a runaway generation stops around five seconds of audio"


async def test_the_cap_can_be_calibrated_and_is_checked_before_any_socket_opens():
    websocket = FakeWebSocket()
    session = OpenAIRealtimeSession(websocket, object(), owns_http=False, reflex_max_output_tokens=140)  # type: ignore[arg-type]
    await session.speak_reflex(transcript="Une demande")
    assert websocket.sent[0]["response"]["max_output_tokens"] == 140

    http = FakeHttp()
    for invalid in (0, 4097, True, "100", 1.5):
        with pytest.raises(ValueError):
            await OpenAIRealtimeSession.connect(api_key="k", model="m", voice="cedar", context={},
                                                session=http, reflex_max_output_tokens=invalid)  # type: ignore[arg-type]
    assert http.url == "", "a refused cap never opens the provider socket"

    connected = await OpenAIRealtimeSession.connect(api_key="k", model="m", voice="cedar", context={},
                                                    session=http, reflex_max_output_tokens=60)  # type: ignore[arg-type]
    assert connected.reflex_max_output_tokens == 60


def test_the_reflex_instruction_drops_the_persona_length_rule_and_allows_one_sentence_once():
    # The persona itself is unchanged: sessions still receive « une à trois phrases ».
    assert PERSONA_LENGTH_RULE in JARVIS_PERSONA
    assert JARVIS_PERSONA.endswith(PERSONA_LENGTH_RULE + " Ne joue pas la comédie et n'ajoute pas de didascalies.")

    instruction = build_reflex_instruction("Compare les prix")

    assert PERSONA_LENGTH_RULE not in instruction
    assert "une à trois phrases" not in instruction
    assert instruction.startswith("Tu es JARVIS")  # timbre and register still apply
    assert "Formule une seule phrase naturelle de trois à dix mots" in instruction
    assert "Dis-la une seule fois, puis tais-toi" in instruction
    assert "Cette limite prime sur toute règle de longueur donnée plus haut" in instruction


def test_the_registry_reflex_program_never_sends_the_length_rule():
    resolution = resolve_prompt(PromptTarget("reflex", None, "openai", None, None, "reflex"),
                                variables={"transcript": "Vérifie les commits", "avoid": ["Un instant."]})
    instructions = prompt_channel(resolution, "response.instructions")

    assert PERSONA_LENGTH_RULE not in instructions
    assert "« Un instant. »" in instructions and "Vérifie les commits" in instructions


@pytest.mark.parametrize(("raw", "expected"), [(None, None), ("", None), ("  ", None), ("140", 140), (" 1 ", 1), ("4096", 4096)])
def test_the_calibration_variable_is_read_as_a_bounded_integer(monkeypatch, raw, expected):
    if raw is None:
        monkeypatch.delenv(REFLEX_MAX_OUTPUT_TOKENS_ENV, raising=False)
    else:
        monkeypatch.setenv(REFLEX_MAX_OUTPUT_TOKENS_ENV, raw)
    assert reflex_max_output_tokens() == expected


@pytest.mark.parametrize("raw", ["0", "4097", "cent", "1.5"])
def test_an_unreadable_calibration_is_refused_with_the_variable_name(monkeypatch, raw):
    monkeypatch.setenv(REFLEX_MAX_OUTPUT_TOKENS_ENV, raw)
    with pytest.raises(ConfigurationError, match=REFLEX_MAX_OUTPUT_TOKENS_ENV):
        reflex_max_output_tokens()


def test_the_voice_composition_hands_the_calibrated_cap_to_the_openai_surface():
    keywords = _connect_keywords("_run_voice_v2", "RealtimeFrontendSession")

    assert keywords["reflex_max_output_tokens"] == "reflex_output_cap"
