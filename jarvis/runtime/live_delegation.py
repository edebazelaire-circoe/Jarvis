"""Bounded GPT-Live client delegation: real brain turn, or legacy speculation.

Brain-turn path (`brain_orchestration=True`, the only one composed in Symphonia assistant mode): one provider
delegation → exactly one `submit_brain_turn` on Core's `brain-turns` ingress, correlation
`live:<conversation_id>:<delegation_id>` (Core deduplicates replays on it). Core's BrainOrchestrator hands the turn to
its brain backend — the Symphonia PA in assistant mode — and the answer comes back as `brain.speech.requested`, spoken
by the SpeechScheduler through `LiveFrontendSession.speak` (commentary append on the same delegation). When Core does
not take the turn, GPT-Live is told so on that delegation (`UNAVAILABLE_NOTICE` / `UNCERTAIN_NOTICE`); nothing is
simulated. Every step is traced in `voice.live.delegation` with its timing (`docs/symphonia-assistant-mode.md` § 5 bis).

The delegation never awaits a tool result -- it is fire-and-forget, and the provider keeps it open until a commentary
append carries its `delegation_id`.

Direct answer (`maestro-fluid-conversation`, Slice 03, F2 -- supersedes L4 of `maestro-speech-owns-voice`): the PA's
answer to a direct request is said AT ONCE by the voice. The backend emits the `SPEECH` of the turn with work id
`direct_answer:<correlation>` (`LIVE_DIRECT_FRAME`), scoped to this delegation as its result (`note_result` / `pa_result`
fire); Speech only receives the report afterwards, as context (`answer_spoken`), and never republishes it. An answer that
arrives while the session is closed is replayed once at the next opening (`DirectAnswerKeeper`, Core
`arm_direct_answer_replay`). Only a stamped `speech_owned` outcome (failure, empty answer, older server) keeps the previous
Speech-owned path: no `SPEECH` for the turn, a content-free acknowledgement (`session.thinking`), real progress
points (`speech_progress:*`, one at most every ~10 s, none after the answer), then Speech's briefing (`speech_publication:*`, session context).
"""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from dataclasses import dataclass
import time
import uuid

from jarvis.domain.backchannel import is_backchannel
from jarvis.domain.voice_events import VoiceDelegationRequested
from jarvis.domain.voice_frontend import VoiceCorrelation, VoiceOperation, VoiceOperationStatus, VoiceTextUpdate

# Le fournisseur émet la délégation dans les mêmes millisecondes que le dernier
# delta d'entrée, parfois même avec un `offset_ms` antérieur à sa fin. On laisse
# donc la queue de transcription arriver avant de lire la demande, sans jamais
# filtrer sur cet offset.
TRAILING_GRACE_S = .4

#: Commentary appended on a delegation Core refused or could not receive (HTTP answer, connection refused): the
#: request was certainly not handed to the assistant. French, as Maestro speaks it; under the 500-byte append bound.
#: A fact only, in Maestro's own first person (one entity, « vous »: `maestro.live.assistant.v1.1`); the prompt tells
#: GPT-Live to say it plainly and never answer in its place.
UNAVAILABLE_NOTICE = "Je ne peux pas traiter votre demande pour le moment ; rien n'a été fait."
#: Same, when the submission outcome is unknown (timeout, connection lost after sending): say so, never guess.
UNCERTAIN_NOTICE = ("La liaison a été coupée pendant que je prenais votre demande : je ne sais pas si elle a été prise "
                    "en compte.")
#: Commentary appended on a delegation that carried no request text (transcript lost or not yet arrived): nothing went
#: to the assistant, and without this notice GPT-Live would wait for an answer that never comes. A speakable fact; the
#: Maestro prompt tells GPT-Live to ask the person to repeat.
NOT_HEARD_NOTICE = "Je n'ai pas bien entendu votre demande, rien n'a été fait : pourriez-vous la répéter ?"
#: Quiet context (never a turn to speak) appended on a delegation that carried only an acknowledgement (« ouais »,
#: « allô »…): nothing is sent to the PA (`backchannel_not_delegated`); the voice answers it by itself.
BACKCHANNEL_NOTICE = "La personne n'a fait qu'acquiescer ou relancer : ce n'est pas une demande, rien à faire."


def delegation_correlation_id(conversation_id: str, delegation_id: str) -> str:
    """The Core correlation of a delegated brain turn: deterministic, so a replay stays one turn."""

    return f"live:{conversation_id}:{delegation_id}"


def _submission_certainly_failed(failure: BaseException) -> bool:
    """Core answered (any HTTP status) or the connection was refused: the turn was not taken."""

    if getattr(failure, "status", None) is not None:
        return True
    return isinstance(failure, OSError) and not isinstance(failure, TimeoutError)


@dataclass(slots=True)
class _Timing:
    delegation_id: str
    offered_ns: int
    result_ns: int | None = None
    #: Phase whose first audible output is still awaited: `ack` after the delegation, `result` after the PA answer.
    awaiting_audio: str | None = "ack"


@dataclass(frozen=True, slots=True)
class _Trigger:
    session_id: str
    delegation_id: str
    context_revision: int
    offset_ms: int | None = None


class LiveDelegationController:
    """One nonblocking task per provider delegation; Core owns the work."""

    def __init__(self, session, *, max_pending: int = 4, poll_interval_s: float = .05,
                 brain_orchestration: bool = True, trailing_grace_s: float = TRAILING_GRACE_S,
                 clock_ns=time.monotonic_ns) -> None:
        if (type(max_pending) is not int or not 1 <= max_pending <= 16
                or poll_interval_s <= 0 or trailing_grace_s < 0):
            raise ValueError("invalid Live delegation bounds")
        self.session = session
        self.max_pending, self.poll_interval_s = max_pending, poll_interval_s
        self.brain_orchestration, self.trailing_grace_s = bool(brain_orchestration), trailing_grace_s
        # Les deux chemins tracent dans le même flux : la voie doit rester
        # lisible sans deviner, un `unavailable` spéculatif ne devant jamais
        # passer pour un échec de tour cerveau.
        self._path = "brain_turn" if self.brain_orchestration else "speculative"
        self._seen: OrderedDict[tuple[str, str], None] = OrderedDict()
        self._tasks: set[asyncio.Task] = set()
        self._closed = False
        self._clock_ns = clock_ns
        #: Timing per Core correlation of this session's delegations (bounded like `_seen`).
        self._timings: OrderedDict[str, _Timing] = OrderedDict()

    def _trace(self, status: str, *, job_id: str | None = None, offset_ms: int | None = None,
               level: str = "info", **extra) -> None:
        journal = getattr(self.session, "journal", None)
        if journal is None:
            return
        try:
            journal.emit("voice.live.delegation", "Live client delegation", level=level, data={
                "status": status, "path": self._path, "job_id": job_id, "offset_ms": offset_ms,
                "session_id": self.session.session_id,
                "conversation_id": getattr(self.session, "conversation_id", None), **extra,
            })
        except Exception:
            pass

    def _elapsed_ms(self, since_ns: int) -> int:
        return max(0, (self._clock_ns() - since_ns) // 1_000_000)

    def _correlation(self, delegation_id: str) -> str:
        return delegation_correlation_id(str(self.session.conversation_id), delegation_id)

    def note_result(self, correlation_id: str | None, *, kind: str | None = None, scoped: bool = False) -> None:
        """A Core speech for this correlation reaches the voice: the PA's answer (or its error) for that delegation.

        Traced once per delegation (`pa_result`, with `pa_result_ms` since the delegation); later chunks of the same
        turn are not re-timed. Speech of any other correlation (welcome, announcements) is not a delegation result.
        """

        timing = self._timings.get(correlation_id or "")
        if timing is None or timing.result_ns is not None:
            return
        timing.result_ns = self._clock_ns()
        timing.awaiting_audio = "result"
        self._trace("pa_result", delegation_id=timing.delegation_id, correlation_id=correlation_id,
                    pa_result_ms=(timing.result_ns - timing.offered_ns) // 1_000_000, speech_kind=kind,
                    delegation_scoped=scoped)

    def note_audio(self) -> None:
        """First audible model output after a delegation (`ack`) or after its PA answer (`result`).

        Inferred: GPT-Live gives no link between an audio chunk and a delegation, so the first audible chunk after
        the event is attributed to it (`inferred: true`).
        """

        for correlation_id, timing in self._timings.items():
            if timing.awaiting_audio is None:
                continue
            phase, timing.awaiting_audio = timing.awaiting_audio, None
            start = timing.offered_ns if phase == "ack" else (timing.result_ns or timing.offered_ns)
            self._trace("first_audio", delegation_id=timing.delegation_id, correlation_id=correlation_id,
                        phase=phase, first_audio_ms=self._elapsed_ms(start), inferred=True)

    def offer(self, event) -> bool:
        if self._closed or not isinstance(event.payload, VoiceDelegationRequested):
            return False
        delegation = event.correlation.provider_delegation_id
        if event.correlation.session_id != self.session.session_id or delegation is None:
            return False
        key = (str(event.correlation.session_id), str(delegation))
        if key in self._seen:
            # Same provider delegation seen again: still one Core turn (and Core would deduplicate the replay).
            self._trace("duplicate", delegation_id=str(delegation), offset_ms=event.payload.offset_ms)
            return True
        if len(self._tasks) >= self.max_pending or len(self._seen) >= 128:
            self._trace("capacity")
            return False
        self._seen[key] = None
        trigger = _Trigger(*key, event.payload.context_revision, event.payload.offset_ms)
        self._start(trigger, "offered")
        return True

    @property
    def busy(self) -> bool:
        """Une délégation est encore en cours d'envoi à Core."""

        return bool(self._tasks)

    def force_by_promise(self, *, context_revision: int = 0, status: str = "forced_by_promise") -> bool:
        """GPT-Live a promis du travail sans déléguer : la Voix délègue la demande en attente, par le même chemin.

        Identifiant synthétique (`forced-…`) : le fournisseur ne le connaît pas, donc aucun append ne lui est scopé
        (le résultat revient en contexte de séance, comme en Speech pour tout). Trace `forced_by_promise`.
        """

        if self._closed or not self.brain_orchestration:
            return False
        if len(self._tasks) >= self.max_pending or len(self._seen) >= 128:
            self._trace("capacity")
            return False
        delegation = f"forced-{uuid.uuid4().hex[:12]}"
        key = (str(self.session.session_id), delegation)
        self._seen[key] = None
        self._start(_Trigger(*key, context_revision, None), status)
        return True

    def _start(self, trigger: _Trigger, status: str) -> None:
        if self.brain_orchestration:
            correlation_id = self._correlation(trigger.delegation_id)
            self._timings[correlation_id] = _Timing(trigger.delegation_id, self._clock_ns())
            while len(self._timings) > 128:
                self._timings.popitem(last=False)
            self._trace(status, delegation_id=trigger.delegation_id, correlation_id=correlation_id,
                        offset_ms=trigger.offset_ms)
        if self.brain_orchestration:
            # La demande accumulée doit survivre à la réponse réflexe du modèle,
            # qui arrive dans la même poignée de millisecondes.
            hold = getattr(self.session, "hold_pending_request", None)
            if callable(hold):
                hold()
        runner = self._dispatch_brain_turn if self.brain_orchestration else self._submit_and_poll
        task = asyncio.create_task(runner(trigger), name=f"jarvis-live-delegation-{trigger.delegation_id}")
        self._tasks.add(task)
        task.add_done_callback(self._finished)

    def _finished(self, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        if not task.cancelled():
            task.exception()

    def _stale(self, trigger: _Trigger) -> bool:
        return self._closed or trigger.session_id != self.session.session_id

    async def _dispatch_brain_turn(self, trigger: _Trigger) -> None:
        """Route the delegation through the one authoritative brain ingress.

        Same path as `continuous_brain` (`POST /v1/conversations/{id}/brain-turns`),
        so the turn reaches the Claude CLI with its tools and its sub-agents.
        Fire-and-forget: the answer comes back as `brain.speech.requested`, which
        the SpeechScheduler already presents through the commentary channel.
        """
        try:
            # Le journal durable d'abord : Core capture sa dépendance sur des
            # observations déjà écrites, jamais sur l'état local en vol.
            await self.session.flush_observations()
            if self._stale(trigger):
                return
            if self.trailing_grace_s:
                await asyncio.sleep(self.trailing_grace_s)
            if self._stale(trigger):
                return
            await self.session.flush_observations()
            # Lu AVANT la prise : `take_pending_request` remet le drapeau à zéro. Séance sans le drapeau : on suppose
            # que la personne a parlé (le doute garde l'avis « pas entendu »).
            spoke_probe = getattr(self.session, "user_spoke_since_delegation", None)
            user_spoke = bool(spoke_probe()) if callable(spoke_probe) else True
            # Lu AVANT la prise (elle efface l'offre) : la dernière parole de la voix attendait-elle un oui ?
            offer_probe = getattr(self.session, "assistant_offer_open", None)
            offer_open = bool(offer_probe()) if callable(offer_probe) else False
            take = getattr(self.session, "take_pending_request", None)
            text = take() if callable(take) else self.session.pending_request_text()
            if not text and not user_spoke:
                # Réveil à peine entendu : la personne n'a encore rien dit, il n'y a rien à lui redemander. La
                # délégation tombe en silence (GPT-Live a pu dire « je m'en occupe » de lui-même, rien d'autre ne suit).
                self._trace("empty_request_nothing_said", offset_ms=trigger.offset_ms,
                            delegation_id=trigger.delegation_id)
                return
            if text and is_backchannel(text) and offer_open:
                # « oui », « vas-y » après « Je vous détaille ? » : une confirmation, donc une demande, déléguée.
                self._trace("backchannel_confirms_offer", offset_ms=trigger.offset_ms,
                            delegation_id=trigger.delegation_id, text=text[:80])
            elif text and is_backchannel(text):
                # F3 : « ouais », « allô », « mm »… ne sont jamais une demande. Aucun tour PA ne part ; la voix répond seule.
                self._trace("backchannel_not_delegated", offset_ms=trigger.offset_ms,
                            delegation_id=trigger.delegation_id, text=text[:80])
                try:
                    await self._append("thinking", BACKCHANNEL_NOTICE, trigger)
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 - a quiet note is best effort; the voice answers without it
                    pass
                return
            if not text:
                # Aucun tour vide ne part : mieux vaut perdre une délégation
                # qu'inventer une demande que l'utilisateur n'a pas faite.
                self._trace("empty_request", offset_ms=trigger.offset_ms, delegation_id=trigger.delegation_id,
                            level="warning")
                # GPT-Live attend une réponse sur cette délégation : lui dire qu'il n'y en aura pas, jamais un tour PA.
                await self._notify(trigger, NOT_HEARD_NOTICE, "empty_request_notice")
                return
            correlation_id = self._correlation(trigger.delegation_id)
            try:
                await self.session.core.submit_brain_turn(
                    self.session.conversation_id, content=text, correlation_id=correlation_id,
                    source="realtime", addressing="addressed", provider_item_id=trigger.delegation_id,
                )
            except asyncio.CancelledError:
                raise
            except Exception as failure:
                # 503 : Core s'arrête. La corrélation est déterministe, donc un
                # rejeu du même identifiant de délégation resterait unique.
                certain = _submission_certainly_failed(failure)
                self._trace("core_stopping" if getattr(failure, "status", None) == 503 else "rejected",
                            offset_ms=trigger.offset_ms, level="warning", delegation_id=trigger.delegation_id,
                            correlation_id=correlation_id, http_status=getattr(failure, "status", None),
                            code=getattr(failure, "code", None), exception_type=type(failure).__name__,
                            certain=certain)
                await self._notify(trigger, UNAVAILABLE_NOTICE if certain else UNCERTAIN_NOTICE, "unavailable_notice")
                return
            timing = self._timings.get(correlation_id)
            self._trace("brain_turn_submitted", offset_ms=trigger.offset_ms, delegation_id=trigger.delegation_id,
                        correlation_id=correlation_id, request_chars=len(text), request_text=text[:2000],
                        submit_ms=self._elapsed_ms(timing.offered_ns) if timing is not None else None)
        except asyncio.CancelledError:
            raise
        except Exception as failure:
            # Avant l'envoi (journal durable, lecture de la demande) : le tour n'est pas parti.
            self._trace("submission_unknown", offset_ms=trigger.offset_ms, level="warning",
                        delegation_id=trigger.delegation_id, exception_type=type(failure).__name__)
            await self._notify(trigger, UNAVAILABLE_NOTICE, "unavailable_notice")
        finally:
            # Ce que l'utilisateur a dit pendant l'envoi reste pour la demande
            # suivante : seul le verrou tombe.
            release = (getattr(self.session, "release_pending_request", None)
                       or getattr(self.session, "reset_pending_request", None))
            if callable(release):
                release()

    async def _notify(self, trigger: _Trigger, notice: str, trace: str) -> None:
        """Dire à GPT-Live, sur CETTE délégation, que le PA n'a pas reçu la demande : il le dit, rien n'est simulé.

        Commentary (un fait à dire), comme toute issue d'une délégation ; trace `<trace>_appended`, `_unconfirmed`
        (accusé absent ou séance close) ou `_failed` (exception de l'adaptateur).
        """

        try:
            acknowledged = await self._append("commentary", notice, trigger)
        except asyncio.CancelledError:
            raise
        except Exception as failure:  # noqa: BLE001 - captured: traced here, the session goes on
            self._trace(f"{trace}_failed", level="warning", delegation_id=trigger.delegation_id,
                        exception_type=type(failure).__name__)
            return
        self._trace(f"{trace}_appended" if acknowledged else f"{trace}_unconfirmed",
                    level="warning", delegation_id=trigger.delegation_id)

    async def _append(self, channel: str, text: str, trigger: _Trigger) -> bool:
        if self._stale(trigger):
            return False
        if not text or len(text.encode("utf-8")) > 500:
            return False
        correlation = VoiceCorrelation(trigger.session_id, provider_delegation_id=trigger.delegation_id)
        operation = VoiceOperation(self.session.operation_id(), correlation)
        method = (self.session.frontend.append_spoken_result if channel == "commentary"
                  else self.session.frontend.append_quiet_context)
        result = await method(VoiceTextUpdate(text, trigger.context_revision), operation=operation)
        return result.status is VoiceOperationStatus.COMPLETED

    async def _submit_and_poll(self, trigger: _Trigger) -> None:
        """Legacy `brain_orchestration=false` path: speculative analysis, no tools."""
        try:
            # The delegation event and every preceding transcript fragment must
            # be durable before Core captures its immutable dependency snapshot.
            await self.session.flush_observations()
            if self._stale(trigger):
                return
            submitted = await self.session.core.submit_back_brain_task(
                self.session.conversation_id, scope="speculative_analysis",
                session_id=trigger.session_id, delegation_id=trigger.delegation_id,
            )
            if submitted.status != "accepted" or submitted.job_id is None:
                self._trace("unavailable")
                return
            self._trace("accepted", job_id=submitted.job_id)
            last_progress = None
            while not self._stale(trigger):
                try:
                    revision = getattr(self.session, "input_observation_revision", 0)
                    await self.session.flush_observations()
                    status = await self.session.core.back_brain_task_status(self.session.conversation_id, submitted.job_id)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    # A Core restart does not erase its SQLite job. Keep the
                    # same stable identity and poll; never resubmit the work.
                    await asyncio.sleep(self.poll_interval_s)
                    continue
                # A Core response is only current for the local input that was
                # flushed before it. Never append across an in-flight correction.
                if revision != getattr(self.session, "input_observation_revision", 0):
                    await asyncio.sleep(self.poll_interval_s)
                    continue
                progress = status.get("progress")
                summary = progress.get("public_summary") if isinstance(progress, dict) else None
                if status.get("fresh") is True and isinstance(summary, str) and summary and summary != last_progress:
                    last_progress = summary
                    await self._append("thinking", summary, trigger)
                if revision != getattr(self.session, "input_observation_revision", 0):
                    await asyncio.sleep(self.poll_interval_s)
                    continue
                state = status.get("status")
                if state == "completed":
                    result = status.get("result")
                    text = result.get("text") if isinstance(result, dict) else None
                    if status.get("fresh") is True and isinstance(text, str):
                        acknowledged = await self._append("commentary", text, trigger)
                        self._trace("append_acknowledged" if acknowledged else "append_unconfirmed", job_id=submitted.job_id)
                    else:
                        self._trace("stale", job_id=submitted.job_id)
                    return
                if state in {"failed", "cancelled", "interrupted"}:
                    self._trace(str(state), job_id=submitted.job_id)
                    return
                await asyncio.sleep(self.poll_interval_s)
        except asyncio.CancelledError:
            raise
        except Exception:
            # No append is safer than converting an uncertain submission or a
            # stale/error result into conversational fact.
            self._trace("unknown")
            return

    async def close(self) -> None:
        self._closed = True
        tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
