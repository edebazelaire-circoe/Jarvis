"""Tours de parole de la personne, de GPT-Live à Symphonia (maestro-fluid-conversation, Slice 12, G1 et G2).

La voix ne délègue plus : chaque tour de parole fini de la personne part tel quel à Core (`POST
/v1/conversations/<id>/utterances`), qui le remet à Symphonia (`POST /api/maestro/sessions/<id>/utterances`) où le PA et le
Speech Brain le reçoivent en parallèle.

Fin de tour sans VAD ni transcription finale (GPT-Live ne publie que des mots, `UserTranscriptDelta`) : le tour est CLOS

- `quiet` : `END_OF_TURN_QUIET_S` après le dernier mot transcrit, sans autre mot ;
- `voice_answered` : la voix se met à répondre (premier mot ou premier audible du modèle) avant ce silence ;
- `session_closed` : la séance se ferme.

Les mots dits après la coupe ouvrent le tour suivant, même pendant l'envoi du précédent. Le texte est la reconstruction des
mots reçus, mot pour mot, bornée (32 Kio, 4096 fragments, les plus anciens d'abord). Un tour vide n'est jamais envoyé.
L'envoi est ordonné, un à la fois ; un échec de transport est rejoué avec le même `utterance_id` (`live:<séance>:<n>`), un
refus `4xx` jamais. Core garde de son côté sa propre boîte bornée vers Symphonia (`UtteranceOutbox`).
"""
from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
import time

from jarvis.domain.symphonia_assistant import MAX_UTTERANCE_UTF8, utterance_id

#: Silence après le DERNIER mot transcrit qui clôt le tour de parole (secondes). Départ : 1,2 s, à mesurer dans la trace
#: (`voice.live.utterance_sent`, `quiet_ms` : le silence réellement attendu ; `voice.live.user_turn` : la parole) puis à régler
#: ICI, seul endroit. Plus court : on coupe une personne qui reprend son souffle ; plus long : toute réponse est retardée d'autant.
END_OF_TURN_QUIET_S = 1.2
#: La voix qui commence à répondre moins de ce délai après le dernier mot ne clôt pas encore le tour : c'est la queue d'une
#: réponse précédente que la personne vient de couper, pas une réponse à ce qu'elle dit. Slice 13 : une réponse que la garde de
#: parole jette (`floor_guard`, la personne parle encore) n'est jamais une réponse : `voice_started(suppressed=True)`.
VOICE_ANSWER_MIN_GAP_S = 0.3
MAX_TURN_DELTAS = 4096
MAX_TURN_UTF8 = MAX_UTTERANCE_UTF8
#: Essais d'un même tour vers Core (transport, 5xx), pauses entre eux ; au-delà, `voice.live.utterance_failed`.
RETRY_DELAYS_S = (0.25, 0.5, 1.0, 2.0, 4.0, 8.0)
#: Attente bornée, à la fermeture de la séance, de ce qui est encore à envoyer.
CLOSE_FLUSH_TIMEOUT_S = 5.0

#: `submit(utterance_id=, text=, started_at=, ended_at=, end_reason=)` : l'envoi à Core (`CoreClient.submit_utterance`).
Submit = Callable[..., Awaitable[dict]]


@dataclass(slots=True)
class _Pending:
    utterance_id: str
    text: str
    started_at: str
    ended_at: str
    end_reason: str
    quiet_ms: int
    cut_ns: int
    chars: int


def _instant(moment: datetime) -> str:
    """`2026-12-16T11:31:02.120Z` : UTC, millisecondes toujours présentes (le contrat les montre ainsi)."""

    return moment.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _retryable(failure: BaseException) -> bool:
    """Transport coupé, délai, Core qui s'arrête ou en erreur : le même id peut repartir. Un `4xx` de Core, jamais."""

    status = getattr(failure, "status", None)
    return status is None or status >= 500


class LiveUtteranceSender:
    """Un tampon de mots, un minuteur de silence, une file ordonnée d'envois."""

    def __init__(self, session_id: str, *, submit: Submit, journal_of: Callable[[], object],
                 ids: Callable[[], dict[str, object]], quiet_s: float = END_OF_TURN_QUIET_S,
                 retry_delays_s: tuple[float, ...] = RETRY_DELAYS_S, clock_ns: Callable[[], int] = time.monotonic_ns,
                 wall_clock: Callable[[], datetime] | None = None, on_sent: Callable[[str], None] | None = None,
                 on_turn: Callable[[str, str], None] | None = None) -> None:
        if quiet_s <= 0:
            raise ValueError("end-of-turn quiet must be positive")
        self.session_id = session_id
        self.quiet_s = quiet_s
        self._submit, self._journal_of, self._ids = submit, journal_of, ids
        self._delays = retry_delays_s or (1.0,)
        self._clock_ns = clock_ns
        self._wall = wall_clock or (lambda: datetime.now(timezone.utc))
        self._on_sent = on_sent
        #: `on_turn(text, end_reason)` : un tour vient d'être clos (Slice 13 : « vas-y » donne la parole à Maestro).
        self._on_turn = on_turn
        self._deltas: deque[str] = deque()
        self._bytes = 0
        self._truncated = False
        self._started_at: datetime | None = None
        self._last_word_ns: int | None = None
        self._last_word_at: datetime | None = None
        self._timer: asyncio.TimerHandle | None = None
        self._revision = 0
        self._number = 0
        self._queue: deque[_Pending] = deque()
        self._worker: asyncio.Task[None] | None = None
        self._closed = False
        self.sent = 0
        self.failed = 0

    # -- les mots ------------------------------------------------------------------------------------------

    def note_words(self, delta: str) -> None:
        """Un fragment de la personne (`UserTranscriptDelta`) : il prolonge le tour et réarme le silence."""

        if self._closed or not delta:
            return
        text = delta.strip()
        now = self._clock_ns()
        if text:
            if self._started_at is None:
                self._started_at = self._wall()
            self._last_word_ns = now
            self._last_word_at = self._wall()
        self._deltas.append(delta)
        self._bytes += len(delta.encode("utf-8"))
        while len(self._deltas) > MAX_TURN_DELTAS or self._bytes > MAX_TURN_UTF8:
            self._bytes -= len(self._deltas.popleft().encode("utf-8"))
            self._truncated = True
        if text:
            self._arm()

    def pending_text(self) -> str:
        """Les mots du tour en cours (pas encore clos), reconstruits."""

        return self._text()

    def has_words(self) -> bool:
        return self._last_word_ns is not None and bool(self._text())

    def _text(self) -> str:
        return " ".join("".join(self._deltas).split())

    def _arm(self) -> None:
        self._revision += 1
        if self._timer is not None:
            self._timer.cancel()
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._timer = None
            return
        self._timer = loop.call_later(self.quiet_s, self._on_quiet, self._revision)

    def _on_quiet(self, revision: int) -> None:
        if revision == self._revision and not self._closed:
            self.cut("quiet")

    def voice_started(self, *, suppressed: bool = False) -> None:
        """La voix commence à répondre : le tour de la personne est fini, sauf la queue d'une réponse qu'elle vient de couper."""

        if self._closed or suppressed or self._last_word_ns is None:
            return
        if (self._clock_ns() - self._last_word_ns) / 1e9 < VOICE_ANSWER_MIN_GAP_S:
            return
        self.cut("voice_answered")

    # -- la coupe et l'envoi -----------------------------------------------------------------------------------

    def cut(self, reason: str) -> bool:
        """Clore le tour en cours : un tour vide n'est jamais envoyé. Rend vrai quand un tour part en file."""

        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        self._revision += 1
        text, started = self._text(), self._started_at
        last_word_ns, truncated = self._last_word_ns, self._truncated
        self._deltas.clear()
        self._bytes = 0
        self._truncated = False
        ended = self._last_word_at or self._wall()
        self._started_at = self._last_word_ns = self._last_word_at = None
        if not text or started is None:
            return False
        now_ns = self._clock_ns()
        self._number += 1
        pending = _Pending(utterance_id(self.session_id, self._number), text, _instant(started),
                           _instant(ended), reason,
                           0 if last_word_ns is None else max(0, (now_ns - last_word_ns) // 1_000_000), now_ns,
                           len(text))
        if truncated:
            self._emit("voice.live.utterance_truncated", "The person's turn exceeded the bounds: oldest words dropped",
                       level="warning", data={"utterance_id": pending.utterance_id, "chars": pending.chars})
        self._queue.append(pending)
        if self._on_turn is not None:
            try:
                self._on_turn(text, reason)
            except Exception:  # noqa: BLE001 - argued: a listener never stops the person's turn from being sent
                pass
        if self._worker is None or self._worker.done():
            try:
                self._worker = asyncio.get_running_loop().create_task(self._run(), name="jarvis-live-utterances")
            except RuntimeError:
                self._worker = None
        return True

    async def _run(self) -> None:
        while self._queue:
            pending = self._queue[0]
            await self._send(pending)
            self._queue.popleft()

    async def _send(self, pending: _Pending) -> None:
        started = self._clock_ns()
        attempts = 0
        while True:
            attempts += 1
            try:
                await self._submit(utterance_id=pending.utterance_id, text=pending.text, started_at=pending.started_at,
                                   ended_at=pending.ended_at, end_reason=pending.end_reason)
            except asyncio.CancelledError:
                raise
            except Exception as failure:  # noqa: BLE001 - classified below; the sender must go on with the next turn
                if _retryable(failure) and attempts <= len(self._delays):
                    await asyncio.sleep(self._delays[attempts - 1])
                    continue
                self.failed += 1
                self._emit("voice.live.utterance_failed", "The person's turn could not be handed to Core", level="error",
                           data={"utterance_id": pending.utterance_id, "chars": pending.chars,
                                 "end_reason": pending.end_reason, "attempts": attempts,
                                 "exception_type": type(failure).__name__,
                                 "http_status": getattr(failure, "status", None),
                                 "code": getattr(failure, "code", None),
                                 "retryable": _retryable(failure),
                                 "send_ms": max(0, (self._clock_ns() - started) // 1_000_000)})
                return
            self.sent += 1
            self._emit("voice.live.utterance_sent", "The person's turn handed to Core for both brains", data={
                "utterance_id": pending.utterance_id, "chars": pending.chars, "end_reason": pending.end_reason,
                "quiet_ms": pending.quiet_ms, "attempts": attempts, "outcome": "accepted",
                "send_ms": max(0, (self._clock_ns() - started) // 1_000_000),
                "cut_to_accepted_ms": max(0, (self._clock_ns() - pending.cut_ns) // 1_000_000),
                "text": pending.text[:2000]})
            if self._on_sent is not None:
                try:
                    self._on_sent(pending.utterance_id)
                except Exception:  # noqa: BLE001 - evidence only
                    pass
            return

    def _emit(self, kind: str, message: str, *, level: str = "info", data: dict[str, object]) -> None:
        journal = self._journal_of()
        if journal is None:
            return
        try:
            journal.emit(kind, message, level=level, data={**self._ids(), **data})
        except Exception:  # noqa: BLE001 - argued: evidence only, never stops the voice
            pass

    async def close(self, timeout_s: float = CLOSE_FLUSH_TIMEOUT_S) -> None:
        """Fermeture de la séance : ce que la personne a dit part (`session_closed`), l'envoi en cours est attendu (borné)."""

        if self._closed:
            return
        self.cut("session_closed")
        self._closed = True
        worker = self._worker
        if worker is not None and not worker.done():
            try:
                await asyncio.wait_for(asyncio.shield(worker), timeout_s)
            except (TimeoutError, asyncio.CancelledError):
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)
            except Exception:  # noqa: BLE001 - evidence already journaled by `_send`
                pass


__all__ = ["CLOSE_FLUSH_TIMEOUT_S", "END_OF_TURN_QUIET_S", "LiveUtteranceSender", "MAX_TURN_DELTAS", "MAX_TURN_UTF8",
           "RETRY_DELAYS_S", "VOICE_ANSWER_MIN_GAP_S"]
