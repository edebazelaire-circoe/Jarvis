"""Filtre déterministe des acquiescements (task `maestro-fluid-conversation`, Slice 04, F3).

Une parole qui n'est QU'un acquiescement, une relance ou un salut (« ouais », « allô », « mm », « ok », « d'accord »,
« vas-y »…) n'est jamais une demande : la déléguer coûte un tour complet du PA pour rien (trace du 2026-12-15 :
« Ouais » → 12,5 s de PA). Le modèle de voix y répond seul ; la Voix retient la délégation (`live_delegation`).

Règle : après normalisation (minuscules, sans accents, sans ponctuation, apostrophes unifiées), la phrase se décompose
ENTIÈREMENT en unités de la liste (mots ou expressions) et compte au plus `MAX_WORDS` mots. Un seul mot hors liste (« non »,
« oui mais », « ok ouvre la carte ») la rend délégable : la liste exclut volontairement « non », « et », « stop »,
« annule », qui portent un sens de correction ou de commande.
"""
from __future__ import annotations

import re
import unicodedata

#: Au-delà, la phrase est trop longue pour n'être qu'un acquiescement.
MAX_WORDS = 5

#: Mots seuls (formes normalisées : sans accent, minuscules).
BACKCHANNEL_WORDS = frozenset({
    "ouais", "ouai", "oui", "ouiii", "yes", "yeah", "yep", "ok", "okay", "okey", "dac", "allo", "mm", "mmm", "mmh", "mhm",
    "hm", "hmm", "hum", "ah", "oh", "eh", "he", "hein", "ben", "bah", "bon", "voila", "super", "parfait", "merci", "exact",
    "entendu", "compris", "bonjour", "bonsoir", "salut", "hello", "coucou", "euh", "heu", "um", "uh",
})
#: Expressions de plusieurs mots (formes normalisées).
BACKCHANNEL_PHRASES = (
    "d'accord", "vas y", "va y", "ca marche", "tres bien", "bien sur", "c'est bon", "c'est ca", "je vois", "pas de souci",
    "ca roule", "bien recu", "tout a fait", "ca va",
)
_PHRASE_RE = re.compile("|".join(re.escape(p) for p in sorted(BACKCHANNEL_PHRASES, key=len, reverse=True)))


def _normalise(text: str) -> str:
    folded = unicodedata.normalize("NFKD", str(text or "").lower().replace("’", "'").replace("œ", "oe"))
    plain = "".join(ch for ch in folded if not unicodedata.combining(ch))
    plain = re.sub(r"\[[^\]]*\]", " ", plain)          # annotations de transcription : « [clear throat] »
    return " ".join(re.sub(r"[^a-z0-9']+", " ", plain).split())


def is_backchannel(text: str | None) -> bool:
    """Vrai si `text` n'est faite que d'acquiescements / relances / saluts (jamais déléguée)."""

    normalised = _normalise(text or "")
    if not normalised:
        return False
    words = normalised.split()
    if len(words) > MAX_WORDS:
        return False
    rest = _PHRASE_RE.sub(" ", normalised).split()
    return all(word in BACKCHANNEL_WORDS for word in rest)


#: Formules d'offre ou de question, pour une transcription sans point d'interrogation.
_OFFER_RE = re.compile(
    r"\b(?:souhaitez vous|voulez vous|desirez vous|dois je|puis je|si vous voulez|si vous le souhaitez|je peux vous|"
    r"je vous detaille|je vous propose|on y va)\b")


def is_open_offer(text: str | None) -> bool:
    """La dernière parole de l'assistant attend-elle un oui ? (finit par une question, ou propose / offre quelque chose).

    Seul endroit de cette heuristique : un « oui », « vas-y », « d'accord » qui répond à une offre EST une demande
    (confirmation), jamais un simple acquiescement (`LiveDelegationController`, trace `backchannel_confirms_offer`)."""

    raw = " ".join(str(text or "").split())
    if not raw:
        return False
    if raw.rstrip(" \"»)").endswith("?"):
        return True
    last = [part for part in re.split(r"(?<=[.!?])\s+", raw) if part][-1]
    return _OFFER_RE.search(_normalise(last).replace("'", " ")) is not None
