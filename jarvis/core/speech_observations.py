"""Ce que Voice a réellement dit et entendu, rendu au Speech Brain (tâche maestro-brains-v1, Slice 03, décision D009).

Contrat : Symphonia `docs/concepts/maestro-brains.md` § 5.4 / § 5.7 ; face client `docs/maestro-brains.md` § Pont
Voice / Speech. Source unique : le registre vocal canonique de Core (`VoiceLedgerService`), qui reçoit déjà toute
l'évidence des deux compositions (GPT-Live : transcription de sortie du fournisseur ; Realtime : texte confirmé). Ce
module ne lit que ses instantanés immuables (`add_observer`) ; il n'écrit rien dans le registre.

Une observation par énoncé, une seule fois :

- `voice_output` — une parole de Voice CLOSE (complète, coupée, ou soldée `unknown` par la séance Live, qui n'a pas de
  fin de réponse). Texte : le texte confirmé (Realtime), sinon la transcription de sortie du fournisseur (GPT-Live) —
  `confirmed` — sinon le texte voulu — `estimated`. Coupée (`VoiceLedgerService.speech_was_cut`) : `interrupted`, et
  le texte est ce qui a été entendu au prorata de l'audio joué (`estimate_heard_text`, `estimated`). Une parole qui
  porte une publication (`work_id` `speech_publication:…`) nomme son `announcement_id` et son `candidate_id`.
- `user_heard` — une transcription de la personne close : validée (tour), ou suivie d'une autre, ou séance arrêtée.

Jamais un tour : rien de ceci n'est envoyé au PA (la décision Duplex « les réflexes ne montent pas au PA » tient :
une observation alimente la Speech Projection, pas le fil du PA). N'envoie rien tant que Speech n'est pas lié (le
texte de la personne ne quitte pas le poste sans destinataire) ; ce qui est clos pendant ce temps est oublié.
"""

from __future__ import annotations

from collections import OrderedDict, deque
from collections.abc import Callable
from datetime import datetime, timezone
import secrets

from jarvis.core.voice_ledger import VoiceLedgerService
from jarvis.domain.brain_context import estimate_heard_text
from jarvis.domain.maestro_brains import MAX_OBSERVATION_TEXT_CHARS, VoiceObservation
from jarvis.domain.speech_bridge import parse_progress_publication_work_id, parse_publication_work_id
from jarvis.domain.symphonia_assistant import format_instant
from jarvis.domain.voice_events import VoicePlaybackStatus
from jarvis.domain.voice_frontend import FrontendState
from jarvis.domain.voice_state import VoiceConversationSnapshot, VoiceSpeechRecord, VoiceSpeechState

#: Taille maximale d'un envoi (`POST …/observations`, contrat § 5.4 : 1 à 32).
MAX_BATCH = 32
#: Observations en attente d'envoi au-delà desquelles les plus anciennes sont abandonnées (comptées au journal).
MAX_QUEUE = 256
#: Un énoncé (de la voix ou de la personne) de ce nombre de caractères ou moins est un fragment : 21 des 40 observations retenues par Speech
#: (17/12/2026) en étaient (S16d).
MIN_OUTPUT_CHARS = 15
_SETTLED_STATES = frozenset({VoiceSpeechState.COMPLETE, VoiceSpeechState.INTERRUPTED, VoiceSpeechState.CANCELLED,
                             VoiceSpeechState.UNSPOKEN})


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _settled(speech: VoiceSpeechRecord, stopped: bool) -> bool:
    if speech.local_active:
        return False
    return (stopped or speech.state in _SETTLED_STATES
            or speech.playback_status in (VoicePlaybackStatus.COMPLETE, VoicePlaybackStatus.UNKNOWN))


class SpeechObservationFeed:
    """Projette le registre vocal en `VoiceObservation`, une fois chacune, et les met en file d'envoi.

    `session_id` : la Maestro Session vivante (`None` : rien n'est envoyable). `enabled` : Speech est-il lié ?
    `candidate_of` : `announcement_id` → `candidate_id` (la boîte des publications). `on_confirmed_spoken` : appelé pour
    un candidat que Voice a confirmé avoir dit en entier (la boîte ne le redira pas)."""

    def __init__(self, *, session_id: Callable[[], str | None], enabled: Callable[[], bool],
                 candidate_of: Callable[[str], str | None], on_confirmed_spoken: Callable[[str], None],
                 clock: Callable[[], datetime] = _utc_now,
                 user_heard: Callable[[], bool] = lambda: True) -> None:
        #: Slice 12 : vrai tant que Symphonia ne reçoit pas les tours de parole eux-mêmes (`POST …/utterances`) ; une voix
        #: qui les envoie n'a plus à dire ce qu'elle a entendu, Symphonia l'enregistre depuis le tour.
        self._user_heard = user_heard
        self._session_id, self._enabled = session_id, enabled
        self._candidate_of, self._on_confirmed_spoken = candidate_of, on_confirmed_spoken
        self._clock = clock
        self._seen: OrderedDict[tuple[str, ...], None] = OrderedDict()
        self._queue: deque[VoiceObservation] = deque()
        self.dropped = 0
        self.skipped = 0

    # -- projection -----------------------------------------------------------------------------------

    def observe(self, conversation_id: str, snapshot: VoiceConversationSnapshot) -> int:
        """Lecteur du registre (`VoiceLedgerService.add_observer`). Rend le nombre d'observations mises en file."""

        del conversation_id  # Voice n'a qu'une conversation à la fois ; la Maestro Session est celle de la connexion.
        maestro_session = self._session_id() if self._enabled() else None
        stopped = snapshot.lifecycle == FrontendState.STOPPED
        now = format_instant(self._clock())
        queued = 0
        current = snapshot.current_session_id  # les séances d'avant (instantané rechargé) ne sont jamais rejouées
        for speech in snapshot.speeches:
            if speech.correlation.session_id != current:
                continue
            key = ("out", speech.correlation.session_id, speech.correlation.speech_id or speech.correlation.output_id
                   or speech.correlation.provider_output_id or "")
            if key in self._seen or not _settled(speech, stopped):
                continue
            self._mark(key)
            observation = self._output(maestro_session, speech, now) if maestro_session else None
            queued += self._enqueue(observation, maestro_session)
        users = snapshot.users
        for index, user in enumerate(users):
            key = ("in", user.correlation.session_id, user.transcript_id)
            if user.correlation.session_id != current or key in self._seen or not user.text.strip():
                continue
            if len(user.text.strip()) <= MIN_OUTPUT_CHARS:
                self._mark(key)  # un fragment de reconnaissance (≤ 15 caractères) n'est jamais une observation
                self.skipped += 1
                continue
            later = any(other.correlation.session_id == user.correlation.session_id for other in users[index + 1:])
            if not (user.committed or later or stopped):
                continue  # encore en train d'être dite
            self._mark(key)
            observation = (VoiceObservation(_observation_id(), maestro_session, "user_heard",
                                            user.text[:MAX_OBSERVATION_TEXT_CHARS], "confirmed", now,
                                            turn_id=_turn(user.correlation.turn_id))
                           if maestro_session and self._user_heard() else None)
            queued += self._enqueue(observation, maestro_session)
        return queued

    def _output(self, maestro_session: str, speech: VoiceSpeechRecord, now: str) -> VoiceObservation | None:
        played = max(0, int(speech.played_ms or 0))
        generated = " ".join(item.text.strip() for item in speech.generated if item.text.strip())
        cut = VoiceLedgerService.speech_was_cut(speech)
        if speech.confirmed_text and not cut:
            text, basis = speech.confirmed_text, "confirmed"
        elif generated and not cut:
            text, basis = generated, "confirmed"  # la transcription de sortie du fournisseur (GPT-Live)
        elif cut:
            text, basis = estimate_heard_text(generated or speech.intended_text or "", played,
                                              speech.received_audio_ms), "estimated"
        else:
            text, basis = speech.intended_text or "", "estimated"
        if not text.strip() and not played:
            return None  # ni dit ni joué
        if (not VoiceLedgerService.speech_was_cut(speech) and len(text.strip()) <= MIN_OUTPUT_CHARS
                and not parse_publication_work_id(speech.correlation.backend_work_id)):
            self.skipped += 1
            return None  # un fragment (« rapide, », « relevé ») n'est pas un énoncé : Speech n'en tire rien : rien à rapporter (une parole jamais commencée n'est pas un énoncé)
        publication = parse_publication_work_id(speech.correlation.backend_work_id)
        announcement_id = (publication[1] if publication
                           else parse_progress_publication_work_id(speech.correlation.backend_work_id))
        candidate_id = self._candidate_of(announcement_id) if announcement_id else None
        if candidate_id and basis == "confirmed" and not cut and speech.state != VoiceSpeechState.UNSPOKEN:
            self._on_confirmed_spoken(candidate_id)
        return VoiceObservation(_observation_id(), maestro_session, "voice_output", text[:MAX_OBSERVATION_TEXT_CHARS],
                                basis, now, interrupted=cut, played_ms=played,
                                turn_id=_turn(speech.correlation.turn_id), announcement_id=announcement_id,
                                candidate_id=candidate_id)

    def _mark(self, key: tuple[str, ...]) -> None:
        self._seen[key] = None
        while len(self._seen) > 1024:
            self._seen.popitem(last=False)

    def _enqueue(self, observation: VoiceObservation | None, maestro_session: str | None) -> int:
        if observation is None:
            if maestro_session is None:
                self.skipped += 1
            return 0
        self._queue.append(observation)
        while len(self._queue) > MAX_QUEUE:
            self._queue.popleft()
            self.dropped += 1
        return 1

    # -- envoi ----------------------------------------------------------------------------------------

    @property
    def pending(self) -> int:
        return len(self._queue)

    def take_batch(self) -> tuple[VoiceObservation, ...]:
        """Les prochaines observations d'UNE Maestro Session (≤ 32, contrat § 5.4), retirées de la file."""

        if not self._queue:
            return ()
        session = self._queue[0].maestro_session_id
        batch: list[VoiceObservation] = []
        while self._queue and len(batch) < MAX_BATCH and self._queue[0].maestro_session_id == session:
            batch.append(self._queue.popleft())
        return tuple(batch)


def _observation_id() -> str:
    return f"vobs_{secrets.token_hex(16)}"


def _turn(turn_id: str | None) -> str | None:
    return turn_id if turn_id and len(turn_id) <= 128 else None


__all__ = ["MAX_BATCH", "MAX_QUEUE", "SpeechObservationFeed"]
