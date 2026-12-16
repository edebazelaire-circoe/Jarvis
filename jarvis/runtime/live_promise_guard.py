"""Filet déterministe : GPT-Live promet du travail (« je regarde ») sans avoir délégué.

Trace du 2026-12-14 : « Quelle note ? » → « Je regarde » puis « . », aucun appel de délégation ; la personne a attendu
22 s. Le prompt (`maestro.live.assistant.v3`, comme la v2.4) demande la délégation en premier, mais un prompt est probabiliste. Quand,
pour une demande réellement dite (texte en attente non vide), les mots du modèle promettent du travail et qu'aucune
délégation n'existe à la fin de sa réponse (plus un court délai), la Voix délègue elle-même la demande par le chemin de
toute délégation (`LiveDelegationController.force_by_promise`). Une réponse sans promesse n'est jamais touchée : GPT-Live
peut répondre depuis le contexte.
"""
from __future__ import annotations

import re
import unicodedata

#: Délai après la fin de la réponse du modèle : une vraie délégation arrive dans les mêmes millisecondes.
PROMISE_GRACE_S = 1.5

#: Filet « longue parole sans délégation » (S8, 16/12/2026) : une explication de plusieurs phrases (notes, demande de
#: fonctionnalité, correction) ne doit jamais rester dans la voix : « Hum », « D'accord »… et rien n'arrivait au PA. Quand la
#: personne s'est tue `LONG_TURN_QUIET_S` secondes après avoir dit au moins `LONG_TURN_MIN_CHARS` caractères sans qu'aucune
#: délégation n'ait emporté ses mots, la Voix délègue elle-même ce qui a été dit.
LONG_TURN_MIN_CHARS = 240
LONG_TURN_QUIET_S = 4.0

_PROMISES = (
    r"\bje (?:vais |m'en vais )?(?:regarde|regardes?r?|verifie|verifier|cherche|chercher|consulte|consulter|"
    r"controle|checke|check|lance|ouvre|prepare|retrouve|jette un (?:oeil|coup d'oeil))\b",
    r"\bje (?:vais )?(?:m'en occupe|m'en charge|m'y mets|m'y met|my mets|men occupe|men charge|me renseigne|"
    r"vous (?:regarde|verifie|cherche|prepare|ouvre|retrouve))\b",
    # S8 : « je confie… », « je crée/ajoute/transmets… », « je vous confirme dès que c'est fait » (trace du 16/12 11:39).
    r"\bje (?:vais |m'en vais )?(?:confie|cree|creer|ajoute|ajouter|transmets|transmettre|redige|rediger|note|noter|"
    r"demande a)\b",
    r"\bdes que c'est (?:fait|termine|pret)\b",
    r"\b(?:un instant|une seconde|un moment|un petit instant|deux secondes|une petite seconde)\b",
    r"\bc'est en cours\b|\bje suis dessus\b|\bje m'y attelle\b",
)
_PROMISE_RE = re.compile("|".join(_PROMISES))


def _normalise(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text.lower().replace("’", "'").replace("œ", "oe"))
    return "".join(ch for ch in folded if not unicodedata.combining(ch))


def promises_work(text: str | None) -> bool:
    """Les mots du modèle annoncent-ils du travail en cours (« je regarde », « je m'en occupe », « un instant »…) ?"""

    return bool(text) and _PROMISE_RE.search(_normalise(text)) is not None
