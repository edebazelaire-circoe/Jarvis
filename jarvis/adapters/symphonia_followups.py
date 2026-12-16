"""F4 (task `maestro-fluid-conversation`, Slice 04) : ce que la personne ajoute pendant un tour du PA n'est jamais perdu.

Le PA Home de Symphonia n'accepte qu'un tour à la fois par conversation : un second `POST …/messages` pendant qu'un tour
tourne est refusé (`assistant_turn_running`, la barrière du Home) et la voix disait alors un échec. Symphonia n'offre pas de
message de suite livré au tour en cours pour le Home (la Turn Inbox de `chat/turn_inbox.py` sert les Chiefs et les PM de Task).
La Voix garde donc l'ordre de son côté : un tour qui arrive pendant qu'un autre tourne ATTEND, et tout ce qui attend part
ensemble, UN seul tour, dès que le tour en cours est rendu (« ça s'ajoute à la suite », comme la Turn Inbox des Chiefs).

Un tour en attente est donc :

* `followup_queued` à son arrivée (trace) ;
* fusionné avec ceux qui arrivent derrière lui, dans l'ordre (`merge_followup_text`) ; le premier de la file porte le tour
  fusionné (sa corrélation, son émetteur) et les autres se terminent `COMPLETED` sans parole, tracés `followup_merged` ;
* jamais plus long que son tour de tête : `release` est appelé dans le `finally` du tour de tête, issue quelconque (réponse,
  échec, annulation) ; une annulation d'un tour en attente le retire de la file.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field, replace

from jarvis.domain.v2 import BrainTurnInput

#: Séparateur du texte fusionné : chaque ajout garde sa phrase, dans l'ordre où la personne les a dits.
FOLLOWUP_SEPARATOR = "\n"


def merge_followup_text(turns: list[BrainTurnInput]) -> str:
    """Les paroles en attente, dans l'ordre d'arrivée, une par ligne (jamais réécrites, jamais résumées)."""

    return FOLLOWUP_SEPARATOR.join(turn.text.strip() for turn in turns if turn.text.strip())


@dataclass(slots=True)
class _Waiting:
    turn: BrainTurnInput
    #: Résultat attendu : `("run", merged_turn)` pour le chef de file, `("merged", leader_correlation)` pour les autres.
    verdict: asyncio.Future = field(default_factory=lambda: asyncio.get_running_loop().create_future())


class TurnFollowUps:
    """File par conversation des tours qui arrivent pendant qu'un tour du PA tourne."""

    def __init__(self) -> None:
        self._active: dict[str, str] = {}
        self._waiting: dict[str, list[_Waiting]] = {}

    def active_correlation(self, conversation_id: str) -> str | None:
        return self._active.get(conversation_id)

    def waiting_count(self, conversation_id: str) -> int:
        return len(self._waiting.get(conversation_id, ()))

    def begin(self, turn: BrainTurnInput) -> bool:
        """Vrai : ce tour part tout de suite (il devient le tour de tête). Faux : un tour tourne, il doit `park`."""

        if turn.conversation_id in self._active:
            return False
        self._active[turn.conversation_id] = turn.correlation_id
        return True

    async def park(self, turn: BrainTurnInput) -> tuple[str, object]:
        """Mettre le tour en attente jusqu'à la fin du tour de tête : `("run", tour_fusionné)` ou `("merged", chef)`."""

        waiting = _Waiting(turn)
        self._waiting.setdefault(turn.conversation_id, []).append(waiting)
        try:
            return await waiting.verdict
        except asyncio.CancelledError:
            queue = self._waiting.get(turn.conversation_id, [])
            if waiting in queue:
                queue.remove(waiting)
                if not queue:
                    self._waiting.pop(turn.conversation_id, None)
            elif waiting.verdict.done() and not waiting.verdict.cancelled() and waiting.verdict.result()[0] == "run":
                # Désigné chef de file puis annulé avant de partir : le témoin passe à la suite de la file.
                self.release(turn.conversation_id, turn.correlation_id)
            raise

    def release(self, conversation_id: str, correlation_id: str) -> None:
        """Le tour de tête est rendu (issue quelconque) : la file attendante part, fusionnée, derrière lui."""

        if self._active.get(conversation_id) != correlation_id:
            return
        queue = self._waiting.pop(conversation_id, [])
        if not queue:
            del self._active[conversation_id]
            return
        leader = queue[0]
        merged = leader.turn if len(queue) == 1 else replace(leader.turn, text=merge_followup_text([w.turn for w in queue]))
        self._active[conversation_id] = leader.turn.correlation_id
        for follower in queue[1:]:
            if not follower.verdict.done():
                follower.verdict.set_result(("merged", leader.turn.correlation_id))
        if not leader.verdict.done():
            leader.verdict.set_result(("run", merged))
