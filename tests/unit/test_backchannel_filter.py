"""Filtre des acquiescements (Slice 04, F3) : jamais une demande, jamais déléguée."""
import pytest

from jarvis.domain.backchannel import BACKCHANNEL_PHRASES, BACKCHANNEL_WORDS, MAX_WORDS, is_backchannel


@pytest.mark.parametrize("text", [
    "Ouais", "ouais.", "Oui", "Allô ?", "Allo", "Mm", "mm hm", "Hmm...", "ok", "Okay", "D'accord.", "d’accord", "Vas-y",
    "euh ouais", "Ok, très bien.", "ça marche", "Voilà", "[clear throat] Ouais", "Bonjour", "Je vois",
])
def test_acknowledgements_are_backchannels(text):
    assert is_backchannel(text)


@pytest.mark.parametrize("text", [
    "", "   ", None, "Non", "Non, plutôt demain", "Ouvre mon agenda", "Ouais, ouvre mon agenda", "ok annule ça",
    "Quelle note ?", "Et demain ?", "Annule", "Stop", "ouais ouais ouais ouais ouais ouais",
])
def test_requests_and_corrections_are_never_backchannels(text):
    assert not is_backchannel(text)


def test_the_word_list_never_contains_a_correction_or_a_command():
    for word in ("non", "et", "stop", "annule", "arrete", "plutot", "laisse"):
        assert word not in BACKCHANNEL_WORDS
    assert not any("non" in phrase.split() for phrase in BACKCHANNEL_PHRASES)
    assert MAX_WORDS == 5
