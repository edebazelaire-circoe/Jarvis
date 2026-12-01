"""La règle du nom (décision Humain D8, 2026-12-01) : « Maestro » adresse exactement comme « Jarvis ».

Contrat : `docs/symphonia-assistant-mode.md`, *Règle du nom (PM-D8)* ; implémentation unique
`jarvis/domain/address_name.py`, lue par le classement d'adressage de la surface, ses commandes de veille, le filtre
d'écho, le vocatif d'une séance PRESENTATION et la politique de réflexe. Cas d'origine (Slice 08) : « Ouvre Work, s'il
te plaît. » dit plus de 30 s après la dernière parole de Maestro était classé incertain et perdu.
"""

from __future__ import annotations

import pytest

from jarvis.domain.address_name import ADDRESS_NAMES, mentions_address_name, opens_with_address_name
from jarvis.domain.presentation_addressed_turn import is_vocative_address
from jarvis.domain.reflex_policy import conversational_wait_reason, normalized_tokens
from jarvis.domain.v2 import AddressingDecision
from jarvis.runtime.realtime_audio import ConservativeAddressingClassifier, is_sleep_command
from jarvis.runtime.turn_filters import noise_reason

#: Formes qu'un modèle de transcription écrit pour une personne qui appelle Maestro.
ADDRESSED_BY_NAME = (
    "Maestro, ouvre Work s'il te plaît.",
    "maestro ouvre Work",
    "MAESTRO, ouvre Work.",
    "Hey Maestro, ouvre Work.",
    "Hé Maestro ouvre Work",
    "Ok maestro : ouvre Work",
    "Ouvre Work, Maestro.",
    "Ouvre Work s'il te plaît Maestro !",
    "Maëstro, ouvre Work",
    "MAÉSTRO ouvre Work",
    "Merci Maestro",
    "(Maestro) ouvre Work",
)


def test_the_names_are_closed_and_jarvis_keeps_its_place() -> None:
    assert ADDRESS_NAMES == ("jarvis", "maestro")


@pytest.mark.parametrize("text", ADDRESSED_BY_NAME)
def test_maestro_anywhere_is_a_mention(text: str) -> None:
    assert mentions_address_name(text)
    assert mentions_address_name(text.replace("Maestro", "Jarvis").replace("maestro", "jarvis").replace("MAESTRO", "JARVIS"))


@pytest.mark.parametrize("text", [
    "", "   ", "Ouvre Work s'il te plaît.", "le maestria de l'orchestre", "maestros", "jarvisation", "Maestrojarvis", None, 42,
])
def test_a_word_that_only_contains_a_name_is_not_a_mention(text: object) -> None:
    assert not mentions_address_name(text)


@pytest.mark.parametrize("text, opens", [
    ("Maestro, ouvre Work", True), ("  MAESTRO   ouvre Work", True), ("Maëstro ouvre Work", True),
    ("Jarvis, ouvre Work", True), ("Hey Maestro, ouvre Work", False), ("Ouvre Work, Maestro", False),
    ("comme Maestro l'a dit", False), (None, False),
])
def test_the_vocative_is_the_prefix_for_both_names(text: object, opens: bool) -> None:
    assert opens_with_address_name(text) is opens
    assert is_vocative_address(text) is opens


@pytest.mark.parametrize("text", ADDRESSED_BY_NAME)
def test_the_surface_addresses_maestro_even_out_of_the_engagement_window(text: str) -> None:
    """Le cas de la Slice 08 : hors fenêtre d'engagement (> 30 s), le nom seul adresse."""

    classifier = ConservativeAddressingClassifier()
    assert classifier.classify(text, active=True, engaged=False) is AddressingDecision.ADDRESSED
    assert classifier.classify(text, active=True, engaged=True) is AddressingDecision.ADDRESSED
    assert classifier.classify(text, active=True) is AddressingDecision.ADDRESSED


def test_without_a_name_the_room_rule_is_unchanged() -> None:
    """La règle qui protège des conversations de la pièce reste : sans nom et hors fenêtre, incertain."""

    classifier = ConservativeAddressingClassifier()
    assert classifier.classify("Ouvre Work, s'il te plaît.", active=True, engaged=False) is AddressingDecision.UNCERTAIN
    assert classifier.classify("Ouvre Work, s'il te plaît.", active=True, engaged=True) is AddressingDecision.ADDRESSED
    assert classifier.classify("le maestria de l'orchestre était parfait hier soir à la salle Pleyel",
                               active=True, engaged=False) is AddressingDecision.UNCERTAIN
    assert classifier.classify("Maestro, ouvre Work", active=False) is AddressingDecision.ADDRESSED


@pytest.mark.parametrize("text", [
    "Maestro mute", "maestro, mute", "Maestro stop listening", "Maestro, arrête d'écouter", "Maestro arrete d'ecouter",
    "Maëstro mute", "Jarvis mute", "Jarvis, arrête d'écouter",
])
def test_the_sleep_commands_open_with_either_name(text: str) -> None:
    assert is_sleep_command(text)


@pytest.mark.parametrize("text", ["Maestro ne mute pas", "mute Maestro", "Maestro mute le micro", "mute"])
def test_a_sleep_command_is_still_the_whole_sentence(text: str) -> None:
    assert not is_sleep_command(text)


def test_the_name_wins_over_residual_echo_for_both_names() -> None:
    # Par-dessus la voix de Maestro, deux mots sans mot d'interruption sont un reste d'écho ; un nom prononcé est un propos.
    assert noise_reason("La plateforme.", near_playback=True) == "residual_echo"
    assert noise_reason("Maestro, plateforme.", near_playback=True) is None
    assert noise_reason("Jarvis, plateforme.", near_playback=True) is None


def test_the_reflex_policy_reads_past_either_name() -> None:
    assert normalized_tokens("Maestro, d'accord") == ["d", "accord"] == normalized_tokens("Jarvis, d'accord")
    assert conversational_wait_reason("Maestro, ok merci") == "acknowledgement_only"
    assert normalized_tokens("Ouvre Work, Maestro") == ["ouvre", "work", "maestro"]
