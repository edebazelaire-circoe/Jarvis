"""Le rythme des points d'étape dits pendant un tour du PA (maestro-fluid-conversation Slice 06, F5).

Symphonia donne, à chaque sondage d'un tour en cours, le DERNIER point d'étape réel (`TurnProgress` : `seq` qui grandit,
`label`). Ce module décide seulement QUAND la personne en entend un ; il ne lit, n'invente ni ne reformule rien :

- jamais avant `first_after_s` (8 s) de tour : un tour court se passe de point d'étape ;
- au plus un tout les `every_s` (10 s), jamais empilés : le point d'étape dit est le DERNIER connu au moment de parler
  (les intermédiaires sont sautés, jamais mis en file) ;
- jamais deux fois la même étape (`seq`) ni deux fois le même libellé ;
- au plus `max_updates` par tour ;
- plus rien dès que le tour est rendu (`close`) : la réponse prend la suite, et un point d'étape déjà en file est
  dépassé par l'ordonnanceur de parole (`answered`).

Pur : l'horloge est passée en argument, aucune entrée-sortie.
"""
from __future__ import annotations

from jarvis.domain.symphonia_assistant import TurnProgress

PROGRESS_FIRST_AFTER_S = 8.0
PROGRESS_EVERY_S = 10.0
PROGRESS_MAX_PER_TURN = 4
#: Durée de vie d'un point d'étape à la parole : au-delà, l'instant est passé et il ne se dit plus.
PROGRESS_TTL_S = 8.0


class ProgressPacer:
    """Un par tour : `offer` à chaque sondage, il rend le point d'étape à dire maintenant, ou `None`."""

    def __init__(self, started_at: float, *, first_after_s: float = PROGRESS_FIRST_AFTER_S,
                 every_s: float = PROGRESS_EVERY_S, max_updates: int = PROGRESS_MAX_PER_TURN) -> None:
        self._started = started_at
        self._first_after = first_after_s
        self._every = every_s
        self._max = max_updates
        self._last_at: float | None = None
        self._last_seq = -1
        self._last_label = ""
        self._count = 0
        self._closed = False

    @property
    def said(self) -> int:
        return self._count

    def close(self) -> None:
        """Le tour est rendu (réponse, échec, arrêt) : plus aucun point d'étape."""

        self._closed = True

    def offer(self, now: float, progress: TurnProgress | None) -> TurnProgress | None:
        if self._closed or progress is None or self._count >= self._max:
            return None
        if progress.seq <= self._last_seq or progress.label == self._last_label:
            return None
        if now - self._started < self._first_after:
            return None
        if self._last_at is not None and now - self._last_at < self._every:
            return None
        self._last_at, self._last_seq, self._last_label = now, progress.seq, progress.label
        self._count += 1
        return progress
