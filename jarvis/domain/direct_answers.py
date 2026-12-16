"""Réponses directes du PA dites tout de suite par la voix : gardées jusqu'à ce qu'elles soient dites, jamais deux fois.

Tâche `maestro-fluid-conversation`, Slice 03 (F2). Une réponse directe part à la voix dès que le PA a fini
(`SpeechRequest` `work_id` `direct_answer:<corrélation>`). Si la séance vocale est close à ce moment, ou si la parole
n'a jamais été tentée, la réponse ne doit ni se perdre ni revenir sans fin :

- `hold` la garde (une fois par corrélation) ; `said` la solde (la voix l'a dite, ou la personne a coupé) ;
- `fresh` rend, pour une séance qui s'ouvre, ce qui a moins de `max_age_s` — au plus `MAX_REPLAYS` fois chacune ;
- `stale` rend ce qui est plus vieux : plus dit à voix haute (la conversation a avancé), donné en contexte à l'ouverture,
  une seule fois.

Pur : l'heure est un paramètre, aucune E/S.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime

#: Au-delà, une réponse non entendue n'est plus dite : elle devient du contexte (la conversation a avancé).
STALE_AFTER_S = 600.0
#: Une réponse rejouée n'est rejouée que cette fois-là : si elle n'a toujours pas été dite, c'est du contexte ensuite.
MAX_REPLAYS = 2
MAX_HELD = 16


@dataclass(slots=True)
class HeldAnswer:
    correlation_id: str
    text: str
    held_at: datetime
    replays: int = 0
    as_context: bool = False

    def age_s(self, now: datetime) -> float:
        return max(0.0, (now - self.held_at).total_seconds())


class DirectAnswerKeeper:
    def __init__(self, *, max_age_s: float = STALE_AFTER_S, max_replays: int = MAX_REPLAYS) -> None:
        self.max_age_s, self.max_replays = max_age_s, max_replays
        self._held: OrderedDict[str, HeldAnswer] = OrderedDict()
        self._said: OrderedDict[str, None] = OrderedDict()

    def hold(self, correlation_id: str, text: str, now: datetime) -> bool:
        """Garder la réponse d'un tour ; `False` si elle est déjà gardée ou déjà dite (jamais deux fois)."""

        if not text.strip() or correlation_id in self._held or correlation_id in self._said:
            return False
        self._held[correlation_id] = HeldAnswer(correlation_id, text, now)
        while len(self._held) > MAX_HELD:
            self._held.popitem(last=False)
        return True

    def said(self, correlation_id: str) -> bool:
        """La voix l'a dite (ou la personne l'a coupée) : soldée. `True` si elle était gardée."""

        self._said[correlation_id] = None
        while len(self._said) > 128:
            self._said.popitem(last=False)
        return self._held.pop(correlation_id, None) is not None

    def fresh(self, now: datetime) -> list[HeldAnswer]:
        """À rejouer pour une séance qui s'ouvre : récentes, pas encore rejouées `max_replays` fois (compte une relecture)."""

        out: list[HeldAnswer] = []
        for item in self._held.values():
            if item.as_context or item.age_s(now) > self.max_age_s or item.replays >= self.max_replays:
                continue
            out.append(item)
        return out

    def count_replay(self, correlation_id: str) -> None:
        item = self._held.get(correlation_id)
        if item is not None:
            item.replays += 1

    def stale(self, now: datetime) -> list[HeldAnswer]:
        """Trop vieilles (ou rejouées sans succès) : à donner une fois en contexte, puis oubliées."""

        out = [item for item in self._held.values()
               if not item.as_context and (item.age_s(now) > self.max_age_s or item.replays >= self.max_replays)]
        for item in out:
            item.as_context = True
        for item in out:
            self._held.pop(item.correlation_id, None)
        return out

    @property
    def pending(self) -> int:
        return len(self._held)


__all__ = ["DirectAnswerKeeper", "HeldAnswer", "MAX_REPLAYS", "STALE_AFTER_S"]
