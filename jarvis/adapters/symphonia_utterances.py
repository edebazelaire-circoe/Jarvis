"""La boîte d'envoi des tours de parole de la personne vers Symphonia (maestro-fluid-conversation, Slice 12, G2).

La voix (GPT-Live) ne transmet rien : chaque tour de parole fini part tel quel à Core, qui le remet à Symphonia
(`POST /api/maestro/sessions/<id>/utterances`, README de la tâche § « Contrat Tour de parole »), où le PA et le Speech Brain
le reçoivent en parallèle. Cette boîte est la mémoire tampon bornée de Core : un accroc de Symphonia (coupure, redémarrage,
session à ré-enregistrer) ne perd rien, le même `utterance_id` est renvoyé jusqu'à l'accusé ; un refus `4xx` n'est jamais
rejoué. L'ordre des tours est gardé (un seul envoi à la fois).
"""
from __future__ import annotations

import asyncio
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from jarvis.domain.symphonia_assistant import UtteranceAck, UtteranceRequest

#: Tours en attente d'envoi au-delà desquels le plus ancien est abandonné (tracé, `utterance.dropped`).
MAX_PENDING = 32
#: Pauses entre deux essais d'un même tour (secondes) ; la dernière se répète jusqu'à l'âge maximal.
RETRY_DELAYS_S = (0.5, 1.0, 2.0, 4.0, 8.0)
#: Un tour qui n'a pas pu partir en si longtemps (15 min : un redémarrage de Symphonia ne doit pas perdre une longue explication)
#: est abandonné ; l'abandon est TOUJOURS une trace `error` (`utterance.dropped`), relevée par la revue (D17).
MAX_AGE_S = 900.0
#: Identifiants déjà reçus gardés pour reconnaître le rejeu d'un appelant (Voice → Core réessaie avec le même id).
SEEN_LIMIT = 512

#: Le sort d'un envoi, rendu par `Sender` : `ack` (202), `retry` (transport, 5xx, session à reprendre), `refused` (4xx).
Sender = Callable[[UtteranceRequest], Awaitable["SendOutcome"]]


@dataclass(frozen=True, slots=True)
class SendOutcome:
    kind: str  # "ack" | "retry" | "refused"
    ack: UtteranceAck | None = None
    code: str | None = None
    status: int | None = None


@dataclass(slots=True)
class _Entry:
    request: UtteranceRequest
    queued_at: float
    attempts: int = 0


class UtteranceOutbox:
    """File bornée et ordonnée de `UtteranceRequest`, vidée par une tâche de Core."""

    def __init__(self, send: Sender, *, emit: Callable[..., None], clock: Callable[[], float] | None = None,
                 retry_delays_s: tuple[float, ...] = RETRY_DELAYS_S, max_pending: int = MAX_PENDING,
                 max_age_s: float = MAX_AGE_S) -> None:
        self._send, self._emit = send, emit
        self._clock = clock or (lambda: asyncio.get_running_loop().time())
        self._delays = retry_delays_s or (1.0,)
        self._max_pending, self._max_age_s = max_pending, max_age_s
        self._queue: deque[_Entry] = deque()
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._inflight: _Entry | None = None
        self._closed = False

    @property
    def pending(self) -> int:
        return len(self._queue)

    def submit(self, request: UtteranceRequest) -> str:
        """Met un tour en file. `queued`, ou `replayed` (même id déjà reçu : jamais un second tour)."""

        if self._closed:
            raise RuntimeError("utterance outbox closed")
        if request.utterance_id in self._seen:
            self._emit("utterance.replayed", "tour de parole déjà reçu : rejeu ignoré",
                       data={"utterance_id": request.utterance_id})
            return "replayed"
        self._seen[request.utterance_id] = None
        while len(self._seen) > SEEN_LIMIT:
            self._seen.popitem(last=False)
        if len(self._queue) >= self._max_pending:
            # Le plus ancien qui n'est pas en cours d'envoi (celui-là part, il est déjà chez Symphonia peut-être).
            lost = next((entry for entry in self._queue if entry is not self._inflight), None)
            if lost is not None:
                self._queue.remove(lost)
                self._emit("utterance.dropped", "tour de parole PERDU : file pleine", level="error",
                           data={"utterance_id": lost.request.utterance_id, "reason": "queue_full",
                                 "chars": len(lost.request.text)})
        self._queue.append(_Entry(request, self._clock()))
        self._emit("utterance.queued", "tour de parole en file pour Symphonia", data={
            "utterance_id": request.utterance_id, "chars": len(request.text), "end_reason": request.end_reason,
            "pending": len(self._queue)})
        self._wake.set()
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(self._run(), name="jarvis-utterance-outbox")
        return "queued"

    async def drain(self, timeout_s: float) -> None:
        """Attend (borné) que la file soit vide : la fermeture ne perd pas ce qui vient d'être dit."""

        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_s
        while self._queue and loop.time() < deadline:
            await asyncio.sleep(0.05)

    async def close(self) -> None:
        self._closed = True
        self._wake.set()
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    def _done(self, entry: _Entry) -> None:
        self._inflight = None
        if entry in self._queue:
            self._queue.remove(entry)

    async def _run(self) -> None:
        while not self._closed:
            if not self._queue:
                self._wake.clear()
                if not self._queue:
                    await self._wake.wait()
                continue
            entry = self._queue[0]
            self._inflight = entry
            request = entry.request
            started = self._clock()
            try:
                outcome = await self._send(request)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - a defect here must not end the sender; retried as a transport loss
                outcome = SendOutcome("retry", code=f"send_failed:{type(exc).__name__}")
            entry.attempts += 1
            data = {"utterance_id": request.utterance_id, "attempt": entry.attempts,
                    "send_ms": int((self._clock() - started) * 1000),
                    "age_ms": int((self._clock() - entry.queued_at) * 1000), "chars": len(request.text)}
            if outcome.kind == "ack":
                self._done(entry)
                ack = outcome.ack
                self._emit("utterance.sent", "tour de parole remis à Symphonia", data={
                    **data, "replayed": bool(ack and ack.replayed), "task": ack.task if ack else None,
                    "speech": ack.speech if ack else None, "response_invalid": outcome.code if ack is None else None})
                continue
            if outcome.kind == "refused":
                self._done(entry)
                self._emit("utterance.refused", "tour de parole refusé par Symphonia : jamais rejoué", level="error",
                           data={**data, "code": outcome.code, "status": outcome.status})
                continue
            if self._clock() - entry.queued_at > self._max_age_s:
                self._done(entry)
                self._emit("utterance.dropped", "tour de parole PERDU : Symphonia injoignable trop longtemps",
                           level="error", data={**data, "reason": "too_old", "code": outcome.code})
                continue
            self._emit("utterance.retry", "tour de parole non remis : même identifiant rejoué", level="warning",
                       data={**data, "code": outcome.code, "status": outcome.status})
            await asyncio.sleep(self._delays[min(entry.attempts - 1, len(self._delays) - 1)])


__all__ = ["MAX_AGE_S", "MAX_PENDING", "RETRY_DELAYS_S", "SendOutcome", "Sender", "UtteranceOutbox"]
