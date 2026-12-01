"""La règle du nom : quels mots, prononcés, adressent une phrase à l'assistant.

Décision Humain D8 (2026-12-01, tâche maestro-hands-welcome-open-pages) :
« Maestro » adresse **exactement comme** « Jarvis », dans tous les modes.
Maestro est le nom du produit (PM-D8, `docs/symphonia-assistant-mode.md`,
*Règle du nom*) ; une personne qui dit « Maestro, ouvre Work » parle à
l'assistant. Le mot d'éveil « Hey Jarvis » (détecteur acoustique) n'est pas
concerné : il ne lit pas de texte et reste inchangé.

Une seule source pour tous les lecteurs du texte d'une phrase :

- le classement d'adressage de la surface vocale
  (`ConservativeAddressingClassifier`, `jarvis/runtime/realtime_audio.py`) et
  ses commandes de veille (« Maestro mute ») ;
- le filtre d'écho (`noise_reason`, `jarvis/runtime/turn_filters.py`) : le nom
  prononcé l'emporte sur un reste d'écho ;
- le vocatif d'une séance PRESENTATION (`is_vocative_address`,
  `jarvis/domain/presentation_addressed_turn.py`) et la pause du suiveur de
  cues (`jarvis/runtime/presentation_studio_cue_follower.py`) ;
- la politique de réflexe, qui retire le nom en tête de phrase
  (`normalized_tokens`, `jarvis/domain/reflex_policy.py`).

Normalisation : minuscules (`casefold`), accents retirés (NFKD : « Maëstro »,
« MAÉSTRO » → `maestro`), mots `[a-z0-9]+` (la ponctuation et l'apostrophe
séparent : « Maestro, … », « hey Maestro ! »).

Pur : aucune E/S, bibliothèque standard seulement.
"""

from __future__ import annotations

import re
import unicodedata

#: Les noms qui adressent, sous leur forme normalisée. Fermé : ajouter un nom est
#: une décision Humain (D8 a ajouté `maestro`), jamais un réglage.
ADDRESS_NAMES: tuple[str, ...] = ("jarvis", "maestro")

_WORD = re.compile(r"[a-z0-9]+")


def fold_text(text: str) -> str:
    """Minuscules, sans accents, espaces repliés ; la ponctuation reste (préfixe du vocatif)."""

    decomposed = unicodedata.normalize("NFKD", text.casefold())
    stripped = "".join(char for char in decomposed if not unicodedata.combining(char))
    return " ".join(stripped.split())


def name_words(text: str) -> list[str]:
    """Les mots d'une phrase sous la forme où les noms se comparent."""

    return _WORD.findall(fold_text(text).replace("'", " "))


def mentions_address_name(text: object) -> bool:
    """Un nom est prononcé, où que ce soit dans la phrase (« merci Maestro », « hey Jarvis »)."""

    if not isinstance(text, str):
        return False
    return any(word in ADDRESS_NAMES for word in name_words(text))


def opens_with_address_name(text: object) -> bool:
    """La phrase **commence** par un nom (« Maestro, montre la courbe »).

    Préfixe de la forme repliée, comme l'était `startswith("jarvis")` avant D8 :
    c'est le vocatif, pas la mention, qui l'est.
    """

    if not isinstance(text, str):
        return False
    return fold_text(text).startswith(ADDRESS_NAMES)
