"""Local trace of each Duplex exchange: who answered, with or without the Core brain.

Decision Q3 (Human, 2026-12-08, `docs/symphonia-assistant-mode.md` § 5 bis): what GPT-Live answers by itself (a
reflex) is **not** sent to the PA; it stays in Maestro's local trace. The canonical transcript deltas already reach
Core's voice ledger (`VoiceObservationDispatcher`); this module adds the one record a reader needs to judge the
exchange: the user's words, the model's words, the timing, and whether a client delegation took place.

An exchange starts with the user's first transcript delta and ends when the user speaks again after the model spoke,
when a commentary append is about to be spoken (the model then relays Core, it no longer answers by itself), or when
the session closes. Kinds (`voice.live.exchange`, field `kind`):

- `delegated`: at least one client delegation during the exchange; the PA owns the answer.
- `reflex`: the model answered and nothing was delegated. Counted (`reflex_count`) and flagged
  `answered_without_delegation`, so an autonomous substantive answer can be found in the trace.
- `relayed`: the model spoke a commentary append (PA answer, announcement, welcome), not its own answer.
- `unanswered`: the user spoke, the model neither answered nor delegated.
- `spontaneous`: the model spoke with no user words and no commentary append. Flagged like a reflex.

Classification is conservative: an exchange that saw a commentary append is `relayed`, never `reflex`. The trace never
changes what is said; it is evidence only. Journal failures are swallowed (argued: the trace must never stop a voice).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import time

#: Transcript characters kept per side in one record (the voice ledger keeps the full canonical text).
MAX_TRACE_CHARS = 2000

#: S9 (supervision): the person's words of one spoken turn (`voice.live.user_turn`), kept whole up to this bound.
MAX_USER_TURN_CHARS = 4000

#: S9: a provider end of turn with no output at all for this long, then the person speaking again, is traced
#: (`voice.live.turn_no_response`): the voice let a whole turn go by in silence.
NO_RESPONSE_REPORT_MS = 2000


@dataclass(slots=True)
class _Exchange:
    started_ns: int
    user: list[str] = field(default_factory=list)
    model: list[str] = field(default_factory=list)
    delegations: list[str] = field(default_factory=list)
    commentary: int = 0
    #: Of those commentary appends, the real progress points (Slice 06): content, so never an empty acknowledgement.
    progress: int = 0
    last_user_ns: int | None = None
    first_model_ns: int | None = None
    first_audio_ns: int | None = None
    last_model_ns: int | None = None
    #: The user's last word before the model first spoke: the reflex latency is measured from there.
    user_before_model_ns: int | None = None
    #: Characters of the model's words that were actually played (S16).
    heard_chars: int = 0


class LiveExchangeTrace:
    """Accumulates the current exchange of one Live session and journals it when it ends."""

    def __init__(self, journal_of: Callable[[], object], ids: Callable[[], dict[str, object]], *,
                 clock_ns: Callable[[], int] = time.monotonic_ns) -> None:
        self._journal_of, self._ids, self._clock_ns = journal_of, ids, clock_ns
        self._current: _Exchange | None = None
        self.reflex_count = 0
        self.exchange_count = 0
        #: Fin de parole de la personne (VAD du fournisseur) dont le premier audio est encore attendu, et ce qui s'est passé
        #: depuis : `voice.live.turn_first_audio` (Slice 04 maestro-fluid-conversation).
        self._speech_end_ns: int | None = None
        self._delegated_since_end = False
        self._commentary_since_end = False
        #: Slice 12: the person's turn went to both brains as an utterance; the voice staying quiet is not a lost turn.
        self._utterance_since_end = False
        self._provider_vad_seen = False
        # S9 (supervision, logging only): the person's spoken turn reassembled across transcript fragments.
        self._turn_deltas: list[str] = []
        self._turn_started_ns: int | None = None
        self._turn_stopped_ns: int | None = None
        self._turn_model_audio_age_ms: int | None = None
        self._turn_index = 0
        self._last_flush_ns: int | None = None
        self._last_model_audio_ns: int | None = None

    def _flush_user_turn(self, reason: str) -> None:
        """S9: journal what the person said in this spoken turn, whole (`voice.live.user_turn`). Evidence only."""
        deltas, self._turn_deltas = self._turn_deltas, []
        started, stopped = self._turn_started_ns, self._turn_stopped_ns
        age, self._turn_model_audio_age_ms = self._turn_model_audio_age_ms, None
        self._turn_started_ns = self._turn_stopped_ns = None
        speech_ms = None if started is None or stopped is None else max(0, (stopped - started) // 1_000_000)
        if not deltas and not (speech_ms is not None and speech_ms >= 800):
            return
        journal = self._journal_of()
        if journal is None:
            return
        now = self._clock_ns()
        text = " ".join("".join(deltas).split())
        self._turn_index += 1
        try:
            journal.emit("voice.live.user_turn", "The person's spoken turn", level="info", data={
                **self._ids(), "turn_index": self._turn_index, "flush_reason": reason,
                "text": text[:MAX_USER_TURN_CHARS], "chars": len(text), "fragments": len(deltas),
                "speech_ms": speech_ms,
                # How long before this turn started the voice last produced audio: None = never, small = barge-in.
                "model_audio_age_ms_at_start": age,
                "since_previous_turn_ms": None if self._last_flush_ns is None else max(0, (now - self._last_flush_ns) // 1_000_000)})
        except Exception:  # noqa: BLE001 - argued: evidence only, never stops the voice
            pass
        self._last_flush_ns = now

    def _report_no_response(self, reason: str, now: int) -> None:
        """S9: the provider ended the person's turn and nothing (audio, delegation, relay) followed: say so."""
        ended = self._speech_end_ns
        if (ended is None or self._delegated_since_end or self._commentary_since_end
                or self._utterance_since_end):
            return  # delegated / relayed: the PA owns the answer, the voice staying quiet is not a lost turn
        waited_ms = max(0, (now - ended) // 1_000_000)
        if reason == "person_resumed" and waited_ms < NO_RESPONSE_REPORT_MS:
            return
        journal = self._journal_of()
        if journal is None:
            return
        try:
            journal.emit("voice.live.turn_no_response", "The person's turn got no output from the voice", level="warning",
                         data={**self._ids(), "reason": reason, "waited_ms": waited_ms,
                               "pending_user_chars": len("".join(self._turn_deltas).strip())})
        except Exception:  # noqa: BLE001 - argued: evidence only, never stops the voice
            pass

    def user_delta(self, text: str) -> None:
        now = self._clock_ns()
        if text:
            self._turn_deltas.append(text)
            if self._turn_started_ns is None:
                self._turn_started_ns = now
        current = self._current
        if current is not None and current.model:
            self.close("user_spoke_again")
            current = None
        if current is None:
            current = self._current = _Exchange(now)
        if text:
            current.user.append(text)
            if not self._provider_vad_seen:
                # S8 (16/12/2026 : 0 `turn_first_audio` en séance réelle) : le fil GPT-Live n'émet AUCUN évènement de début /
                # fin de parole (`session.input_transcript.delta` seulement), donc `speech_stopped` n'était jamais appelé.
                # Faute de VAD fournisseur, la fin de la parole est le dernier mot transcrit (un peu après la vraie fin :
                # la mesure est un majorant honnête du délai que la personne perçoit, pas un minorant).
                self._speech_end_ns = now
                self._delegated_since_end = self._commentary_since_end = self._utterance_since_end = False
        current.last_user_ns = now

    #: Une sortie du modèle de ce nombre de lettres ou moins, coupée par la reprise de parole de la personne, n'est pas un échange.
    FRAGMENT_LETTERS = 9

    def heard(self, text: str) -> None:
        """Texte du modèle réellement JOUÉ (S16) : un échange dont le modèle a généré des mots que personne n'a entendus est rapporté."""

        current = self._current
        if current is not None and text:
            current.heard_chars += len(text)

    def model_delta(self, text: str) -> None:
        if not text:
            return
        now = self._clock_ns()
        current = self._current or self._open(now)
        if current.first_model_ns is None:
            current.first_model_ns = now
            current.user_before_model_ns = current.last_user_ns
        current.model.append(text)
        current.last_model_ns = now

    def speech_stopped(self) -> None:
        """The provider's VAD says the person stopped speaking: start the end-of-turn -> first-audio clock."""
        self._provider_vad_seen = True
        self._speech_end_ns = self._clock_ns()
        self._turn_stopped_ns = self._speech_end_ns
        self._delegated_since_end = self._commentary_since_end = self._utterance_since_end = False

    def speech_started(self) -> None:
        """The person spoke again before any audio: the previous end of turn is void."""
        now = self._clock_ns()
        self._report_no_response("person_resumed", now)
        self._flush_user_turn("person_resumed")
        self._provider_vad_seen = True
        self._speech_end_ns = None
        self._turn_started_ns = now
        self._turn_model_audio_age_ms = (None if self._last_model_audio_ns is None
                                         else max(0, (now - self._last_model_audio_ns) // 1_000_000))

    def _emit_turn_first_audio(self, now: int) -> None:
        ended, self._speech_end_ns = self._speech_end_ns, None
        if ended is None:
            return
        kind = "delegated" if self._delegated_since_end else "relayed" if self._commentary_since_end else "chit_chat"
        journal = self._journal_of()
        if journal is None:
            return
        try:
            journal.emit("voice.live.turn_first_audio", "End of the person's turn to the voice's first audio",
                         level="info", data={**self._ids(), "kind": kind, "delegated": self._delegated_since_end,
                                             "speech_end_to_first_audio_ms": max(0, (now - ended) // 1_000_000),
                                             "end_source": "provider_vad" if self._provider_vad_seen
                                             else "last_user_transcript"})
        except Exception:  # noqa: BLE001 - argued: evidence only, never stops the voice
            pass

    def model_audio(self) -> None:
        """First audible output chunk of the exchange (silent PCM is filtered by the caller)."""
        self._emit_turn_first_audio(self._clock_ns())
        self._last_model_audio_ns = self._clock_ns()
        if self._turn_deltas:
            self._flush_user_turn("voice_answered")
        current = self._current
        if current is not None and current.first_audio_ns is None:
            current.first_audio_ns = self._clock_ns()

    def delegation(self, delegation_id: str) -> None:
        self._delegated_since_end = True
        self._flush_user_turn("delegation")
        current = self._current or self._open(self._clock_ns())
        if delegation_id not in current.delegations:
            current.delegations.append(delegation_id)

    def utterance_sent(self) -> None:
        """Slice 12: the person's turn reached Core for both brains: the answer comes from them, not from the voice."""
        self._utterance_since_end = True

    def commentary(self, *, progress: bool = False) -> None:
        """A commentary append is about to be spoken: the model's own answer, if any, is over. `progress`: it is a real
        progress point of the work under way (`speech_progress:*`), recorded as such (`progress_appends`)."""
        self._commentary_since_end = True
        current = self._current
        if current is not None and current.model:
            self.close("commentary")
            current = None
        current = current or self._open(self._clock_ns())
        current.commentary += 1
        current.progress += 1 if progress else 0

    def _open(self, now: int) -> _Exchange:
        self._current = _Exchange(now)
        return self._current

    def close(self, reason: str) -> dict[str, object] | None:
        if reason == "session_closed":
            self._report_no_response(reason, self._clock_ns())
            self._flush_user_turn(reason)
        current, self._current = self._current, None
        if current is None or not (current.user or current.model or current.delegations):
            return None
        user, model = " ".join("".join(current.user).split()), " ".join("".join(current.model).split())
        if (reason == "user_spoke_again" and model and not current.commentary and not current.delegations
                and current.heard_chars == 0 and sum(char.isalnum() for char in model) <= self.FRAGMENT_LETTERS):
            model = ""  # un fragment (« Maestro ? ») produit à chaque pause : l'échange reste celui de la personne
            current.model.clear()
        if current.delegations:
            kind = "delegated"
        elif current.commentary:
            kind = "relayed"
        elif user and model:
            kind = "reflex"
        elif user:
            kind = "unanswered"
        else:
            kind = "spontaneous"
        autonomous = kind in {"reflex", "spontaneous"}
        if autonomous:
            self.reflex_count += 1
        self.exchange_count += 1

        def ms(later: int | None, earlier: int | None) -> int | None:
            return None if later is None or earlier is None else max(0, (later - earlier) // 1_000_000)

        end = max(value for value in (current.last_model_ns, current.last_user_ns, current.started_ns)
                  if value is not None)
        closed_ns = self._clock_ns()
        record = {
            **self._ids(), "kind": kind, "close_reason": reason,
            "delegated": bool(current.delegations), "delegation_ids": list(current.delegations),
            "answered_without_delegation": autonomous, "reflex_count": self.reflex_count,
            "exchange_index": self.exchange_count, "commentary_appends": current.commentary,
            "progress_appends": current.progress,
            "user_text": user[:MAX_TRACE_CHARS], "model_text": model[:MAX_TRACE_CHARS],
            "user_chars": len(user), "model_chars": len(model),
            # S16 : ce que le modèle a généré et ce qui a été joué ; un échange avec des mots et 0 joué = une réponse jamais entendue.
            "heard_chars": current.heard_chars, "heard": current.heard_chars > 0,
            "response_ms": ms(current.first_model_ns, current.user_before_model_ns),
            "first_audio_ms": ms(current.first_audio_ns, current.user_before_model_ns or current.last_user_ns),
            "duration_ms": ms(end, current.started_ns),
            # S9 (supervision): when it happened. The record is journaled at CLOSE, which can come long after the last
            # activity (a delegated exchange closes when the PA answers): these place the exchange in time.
            "started_ago_ms": ms(closed_ns, current.started_ns), "ended_ago_ms": ms(closed_ns, end),
            "user_ended_ago_ms": ms(closed_ns, current.last_user_ns),
        }
        journal = self._journal_of()
        if journal is not None:
            try:
                journal.emit("voice.live.exchange",
                             "Live exchange answered by GPT-Live without delegation" if autonomous
                             else f"Live exchange ({kind})",
                             level="info", data=record)
            except Exception:  # noqa: BLE001 - argued: evidence only, never stops the voice
                pass
        return record
