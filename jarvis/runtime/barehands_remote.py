"""Le flux de la main côté serveur : époque, numéros, dernière image, anneau borné, lecteurs SSE (contrat C4).

Vocabulaire et validation : `jarvis/domain/barehands_remote.py`. Contrat : `docs/barehands-contracts.md` § 18.

- **Un écrivain** : la page du Control Center, par `POST /api/barehands/remote/frames` (lots validés tout ou rien). Le
  serveur pose `epoch` (neuve à chaque démarrage : une instance de cette classe), `seq` (+1 par image) et `at`
  (instant de publication). Rien d'autre n'appelle `publish` (H5, test statique à l'appui).
- **Des lecteurs** : Symphonia Desktop (main), par `GET /api/barehands/remote/stream`, `text/event-stream`. À la
  connexion, la dernière image (l'état courant : cycle de vie, cible) ; puis chaque image neuve, une par `data:` ;
  `: keepalive` toutes les `KEEPALIVE_S` secondes sans image. Un lecteur lent ne retient personne : il relit l'anneau
  depuis son dernier `seq`, et s'il est tombé derrière l'anneau il saute à la plus ancienne image gardée (Desktop
  n'exige qu'un `seq` croissant).
- **Le compte des lecteurs** est ce que la page lit dans `/api/status` (`barehands.remote_consumer`) : avec un lecteur,
  la cible par défaut de la session devient `symphonia`.

Journal (`barehands.remote.*`, chemin normal compris, jamais une image) : `reader_connected` / `reader_disconnected`
(`readers`, `sent`, `duration_ms`), `first_frame` (une fois par époque), `frames_refused` (code ; la première puis une
sur `REFUSAL_LOG_EVERY`).
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable
import secrets
import time
from typing import Any

from aiohttp import web

from jarvis.domain.barehands_remote import (
    EPOCH_PREFIX,
    TARGET_CONTROL_CENTER,
    encode,
    envelope,
)

#: Images gardées pour les lecteurs en retard : quatre secondes à 60 images/s.
RING_SIZE = 240
#: Commentaire SSE sans image (contrat C4) : garde la connexion ouverte et fait voir à Desktop qu'elle vit.
KEEPALIVE_S = 5.0
#: Une ligne de journal par refus de lot sur ce nombre (la première toujours) : une page boguée publie 20 lots/s.
REFUSAL_LOG_EVERY = 200

Emit = Callable[..., None]


class BarehandsRemote:
    """Le flux de la main d'UN Control Center : une époque, un compteur, un anneau, des lecteurs."""

    def __init__(self, *, emit: Emit, clock: Callable[[], float] = time.time, epoch: str | None = None,
                 ring_size: int = RING_SIZE, keepalive_s: float = KEEPALIVE_S) -> None:
        self._emit = emit
        self._clock = clock
        self.epoch = epoch or EPOCH_PREFIX + secrets.token_hex(6)
        self.keepalive_s = float(keepalive_s)
        self._seq = 0
        #: `(seq, ligne JSON)` des dernières images, déjà encodées : chaque lecteur écrit la même chaîne.
        self._ring: deque[tuple[int, str]] = deque(maxlen=int(ring_size))
        self._latest: dict[str, Any] | None = None
        #: Levé (puis remplacé) à chaque publication et à la fermeture : un lecteur le prend AVANT de relire l'anneau,
        #: donc une image publiée entre les deux le réveille quand même.
        self._changed = asyncio.Event()
        self._readers = 0
        self._closing = False
        self._refusals = 0

    # -- écriture (la page seulement) ---------------------------------------------------------------------

    def publish(self, frames: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Numéroter, horodater et diffuser des images DÉJÀ validées (`parse_batch`). Rend les enveloppes."""

        at = int(self._clock() * 1000)
        published = []
        for frame in frames:
            self._seq += 1
            payload = envelope(frame, epoch=self.epoch, seq=self._seq, at=at)
            self._ring.append((self._seq, encode(payload)))
            published.append(payload)
        if published:
            if self._latest is None:
                self._emit("barehands.remote.first_frame", "première image de la main publiée par la page",
                           data={"epoch": self.epoch, "lifecycle": published[0]["lifecycle"],
                                 "target": published[0]["target"], "readers": self._readers})
            self._latest = published[-1]
            self._wake()
        return published

    def refused(self, code: str, message: str) -> None:
        """Un lot refusé (forme, taille, écrivain) : journalisé avec son code, sans inonder le journal."""

        self._refusals += 1
        if self._refusals == 1 or self._refusals % REFUSAL_LOG_EVERY == 0:
            self._emit("barehands.remote.frames_refused", f"images de la main refusées : {message[:200]}",
                       level="warning", data={"code": code, "refusals": self._refusals})

    # -- lecture ------------------------------------------------------------------------------------------

    @property
    def readers(self) -> int:
        return self._readers

    @property
    def consumer(self) -> bool:
        """Au moins un lecteur est connecté : ce que `/api/status` publie (`remote_consumer`)."""

        return self._readers > 0

    @property
    def seq(self) -> int:
        return self._seq

    def latest(self) -> dict[str, Any] | None:
        return self._latest

    def target(self) -> str:
        """La cible de la dernière image de cette époque ; `control_center` tant que la page n'a rien publié."""

        return str(self._latest["target"]) if self._latest is not None else TARGET_CONTROL_CENTER

    def lines_after(self, seq: int) -> list[tuple[int, str]]:
        """Les images de l'anneau postérieures à `seq` (toutes celles gardées si le lecteur est tombé derrière)."""

        return [(number, line) for number, line in self._ring if number > seq]

    async def stream(self, request: web.Request) -> web.StreamResponse:
        """`GET /api/barehands/remote/stream` : la dernière image, puis chaque image neuve, keepalive toutes les 5 s."""

        response = web.StreamResponse(status=200, headers={
            "Content-Type": "text/event-stream; charset=utf-8",
            "Cache-Control": "no-store",
            # Rien entre le Control Center et Desktop ne doit retenir les images (proxy local, mise en tampon).
            "X-Accel-Buffering": "no",
        })
        await response.prepare(request)
        started = time.monotonic()
        self._readers += 1
        self._emit("barehands.remote.reader_connected", "un lecteur du flux de la main est connecté",
                   data={"readers": self._readers, "epoch": self.epoch, "seq": self._seq})
        sent = 0
        reason = "closed_by_reader"
        try:
            # L'état courant d'abord : un lecteur qui arrive sait aussitôt le cycle de vie et la cible.
            last = 0
            if self._ring:
                last, line = self._ring[-1]
                await response.write(f"data: {line}\n\n".encode("utf-8"))
                sent += 1
            while not self._closing:
                changed = self._changed
                pending = self.lines_after(last)
                if pending:
                    await response.write("".join(f"data: {line}\n\n" for _, line in pending).encode("utf-8"))
                    last = pending[-1][0]
                    sent += len(pending)
                    continue
                if request.transport is None or request.transport.is_closing():
                    break
                try:
                    await asyncio.wait_for(changed.wait(), timeout=self.keepalive_s)
                except TimeoutError:
                    await response.write(b": keepalive\n\n")
            else:
                reason = "server_closing"
        except ConnectionResetError:
            # argued: the reader went away (Desktop closed, reconnecting); its departure is journaled just below
            reason = "connection_reset"
        finally:
            self._readers -= 1
            self._emit("barehands.remote.reader_disconnected", "un lecteur du flux de la main est parti",
                       data={"readers": self._readers, "sent": sent, "reason": reason,
                             "duration_ms": int((time.monotonic() - started) * 1000)})
        return response

    # -- arrêt --------------------------------------------------------------------------------------------

    def close(self) -> None:
        """Arrêt du Control Center : chaque lecteur sort de sa boucle et sa connexion se ferme."""

        self._closing = True
        self._wake()

    def _wake(self) -> None:
        changed, self._changed = self._changed, asyncio.Event()
        changed.set()


__all__ = ["BarehandsRemote", "KEEPALIVE_S", "REFUSAL_LOG_EVERY", "RING_SIZE"]
