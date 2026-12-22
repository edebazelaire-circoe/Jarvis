"""Duplex GPT-Live composition over the canonical VoiceFrontend port."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import time
from collections import OrderedDict, deque
from dataclasses import replace
import uuid

from jarvis.adapters.openai_live_frontend import OpenAILiveFrontend, aiohttp_live_connector
from jarvis.domain.maestro_identity import IDENTITY_PROMPT_SOURCE, MaestroIdentity, unavailable_message
from jarvis.domain.prompt_registry import PromptTarget
from jarvis.domain.speech_bridge import (
    is_progress_work_id, live_commentary, parse_event_interrupt_work_id,
    parse_publication_work_id, parse_question_opened_work_id,
)
from jarvis.domain.v2 import PlaybackCursor, ProtocolEnvelope, SpeechRequest
from jarvis.domain.voice_architecture import DuplexVoiceConfig, VoiceModelRef
from jarvis.domain.voice_events import (
    VoicePlaybackStatus as _PlaybackStatus,
    AssistantAudioChunk, AssistantGenerationFinished, AssistantPlaybackEvidence, AssistantTranscriptDelta,
    UserSpeechActivity, UserTranscriptDelta, VoiceDelegationRequested, VoiceSpeechPhase,
    VoiceFrontendFailed, VoicePlaybackStatus, VoiceUsageSource, VoiceUsageUpdated,
)
from jarvis.domain.voice_frontend import (
    FrontendState, VoiceAudioChunk, VoiceCorrelation, VoiceFrontendConfig,
    ProviderDelegationId, VoiceOperation, VoiceOperationResult, VoiceOperationStatus, VoicePcmFormat,
    VoiceStopReason, VoiceTextUpdate,
)
from jarvis.domain.speech_bridge import CONTEXT_BRIEFING_KEY
from jarvis.runtime.conversation_context import selected_voice_context
from jarvis.domain.backchannel import is_open_offer
from jarvis.runtime.live_delegation import LiveDelegationController, delegation_correlation_id
from jarvis.runtime.floor_guard import DEFER, HOLD, FloorGuard, is_carry_on, is_go_ahead, is_rejection
from jarvis.runtime.live_exchange_trace import LiveExchangeTrace
from jarvis.runtime.live_primary_owner import DurableLiveSessionOwner
from jarvis.runtime.live_utterances import LiveUtteranceSender
from jarvis.runtime.live_promise_guard import (
    LONG_TURN_MIN_CHARS, LONG_TURN_QUIET_S, PROMISE_GRACE_S, promises_work,
)
from jarvis.runtime.voice_observations import VoiceObservationDispatcher
from jarvis.v2_config import DEFAULT_LIVE_MODEL


#: Une explication longue (200+ mots) tient en entier : 256 fragments (mots) coupaient le début de la demande (16/12/2026).
MAX_REQUEST_UTF8 = 32768
# Évènements du fournisseur lus d'affilée sans rien rendre au consommateur
# avant de céder la boucle (voir `LiveFrontendSession.events`).
READER_YIELD_EVERY = 16
MAX_REQUEST_DELTAS = 4096
#: Silence de l'utilisateur (entre deux mots transcrits) au-delà duquel, si le
#: modèle a parlé entretemps, la frontière est tracée `kept_after_gap` au lieu
#: de `kept_over_model_speech`. Dans les deux cas la demande est GARDÉE : seule
#: une délégation (ou la fin de séance) la clôt, jamais un silence.
REQUEST_STALE_GAP_S = 8.0
# MAX_APPEND_UTF8 vaut 500 côté adaptateur : on découpe sous cette borne pour
# qu'un résultat de cerveau, régulièrement plus long, reste prononçable.
MAX_APPEND_CHUNK_UTF8 = 450
MAX_APPEND_CHUNKS = 12
_BOUNDARIES = (".!?…", ";:", ",")
_WHITESPACE = " \n\t"

#: Crête (PCM16) en dessous de laquelle un bloc de sortie Live est du silence.
#: GPT-Live diffuse un bloc de 100 ms toutes les 100 ms pendant toute la
#: session, qu'il parle ou non (sonde du fournisseur réel, 21/09/2026) : au
#: repos ce sont des zéros exacts, les fins de fondu montent à 8, et les pauses
#: à l'intérieur d'une phrase gardent une crête de 34 ou plus. 16 laisse de la
#: marge des deux côtés.
SILENT_OUTPUT_PEAK = 16


def is_silent_pcm16(pcm: bytes, peak: int = SILENT_OUTPUT_PEAK) -> bool:
    """Vrai quand aucun échantillon PCM16 (little-endian) ne dépasse `peak`."""
    samples = memoryview(pcm)[:len(pcm) - len(pcm) % 2].cast("h")
    return not samples or (max(samples) <= peak and min(samples) >= -peak)


def _head(rest: str, limit: int) -> str:
    """Longest prefix under the byte bound, cut at the latest natural boundary."""
    head = rest.encode("utf-8")[:limit].decode("utf-8", "ignore")
    if len(head) == len(rest):
        return head
    for group in _BOUNDARIES:
        index = max((head.rfind(mark) for mark in group), default=-1)
        if index > 0:
            return head[:index + 1]
    index = max((head.rfind(mark) for mark in _WHITESPACE), default=-1)
    # index 0 ne progresserait pas : on coupe alors au milieu du jeton, ce qui
    # reste préférable à une boucle sans fin ou à un texte muet.
    return head[:index] if index > 0 else head


def append_segments(text: str, limit: int = MAX_APPEND_CHUNK_UTF8) -> list[str]:
    """Ordered speakable segments; one segment for anything already short."""
    segments: list[str] = []
    rest = text.strip()
    while rest and len(rest.encode("utf-8")) > limit:
        head = _head(rest, limit)
        chunk = head.strip()
        if chunk:
            segments.append(chunk)
        rest = rest[len(head):].lstrip()
    if rest:
        segments.append(rest)
    return segments


INITIAL_CONTEXT_TRACE_CHARS = 4000


def initial_context_hash(context) -> str:
    digest = hashlib.sha256()
    for message in context.messages:
        digest.update(message.role.value.encode("utf-8") + b"\0" + message.text.encode("utf-8") + b"\0")
    return digest.hexdigest()[:16]


class LiveFrontendSession:
    """Migration facade for the existing device bridge; canonical Core remains primary."""

    canonical_history = True
    audio_observation_starts_output = True
    requires_local_quiescence_without_output_final = True

    def __init__(self, frontend: OpenAILiveFrontend, session_id: str, *, poll_interval_s: float = .05,
                 lifecycle_owner: DurableLiveSessionOwner | None = None, prompt_evidence=None,
                 brain_orchestration: bool = True, converse_only: bool = False) -> None:
        self.frontend, self.session_id = frontend, session_id
        #: Maestro (mode assistant Symphonia, Slice 12, G1/G2) : la voix converse seulement. Aucune délégation, aucun garde-fou
        #: de délégation ; chaque tour de parole fini part tel quel à Core (`LiveUtteranceSender`). Faux : les modes locaux.
        self.converse_only = bool(converse_only)
        self._utterances: LiveUtteranceSender | None = None
        #: Slice 13 : la voix ne coupe jamais la personne (`floor_guard`). Maestro seulement ; les modes locaux gardent leurs règles.
        self.floor_guard_enabled = self.converse_only
        #: Sorties retenues par la garde de parole : audio et transcript en attente, dans l'ordre d'arrivée.
        self._held_outputs: dict[str | None, list[tuple]] = {}
        #: Ce que la voix allait dire et que la personne n'a pas entendu (réponse retenue puis différée, ou reste d'une réponse coupée) :
        #: offert à la voix quand la personne a fini (`_resume_unsaid`), jamais perdu (règle du Human, 17/12/2026).
        self._unsaid: dict[str, str] = {}
        self._unsaid_traced: set[str] = set()
        self._reply_text: OrderedDict[str, str] = OrderedDict()
        self._received_ms: dict[str, float] = {}
        self._cut_outputs: dict[str, int] = {}
        self._resume_tasks: set[asyncio.Task] = set()
        self._push_task: asyncio.Task | None = None
        self._pushed_texts: OrderedDict[str, None] = OrderedDict()
        self._last_push_ns: int | None = None
        #: Sorties qui commencent juste après une note « Vous alliez dire » : la réponse du fournisseur à la note (trace du 17/12/2026
        #: 10:49 : une note toutes les 1-2 s, chacune suivie d'une sortie de 100 ms plus tard, qui devenait un nouveau « non dit »).
        self._note_reply_outputs: set[str] = set()
        #: Audio de la dernière sortie(s) (bornée) : ce qui n'a pas été joué quand la voix est coupée, rejoué si la personne
        #: n'avait rien à dire (`_replay_cut_output`). Par sortie : liste de (octets PCM).
        self._audio_log: OrderedDict[str, list[bytes]] = OrderedDict()
        self._replay_alias: dict[str, str] = {}
        self._replay_envelopes: list = []
        self._replays = 0
        #: S16 : le verrou de lecture d'un barge-in ne couvre que la QUEUE de la sortie coupée. Les sorties connues au moment du verrou
        #: et les mots de la personne depuis : une sortie nouvelle, après que la personne a reparlé, est la réponse à son tour
        #: suivant et se joue toujours (trace du 17/12/2026 10:47-10:54 : « T'es là » -> « Oui, je suis là » généré, jeté, muet).
        self._latched_outputs: set[str] = set()
        self._words_since_latch = False
        #: Évènements retenus avec leur sortie : observés par Core (« la voix a dit ») seulement quand ils sont JOUÉS.
        self._held_events: dict[str | None, list] = {}
        #: Paroles de l'ordonnanceur (publications de Speech) en cours : sortie -> corrélation et mots joués depuis leur append. À la fin
        #: (`note_speech_finished`) le registre de Core reçoit le texte réellement entendu, `confirmed`, avec l'annonce qu'il a dite :
        #: Speech ne voyait que des queues d'un mot et un lot `estimated` à la fermeture de la séance (17:52:55).
        self._speech_open: OrderedDict[str, tuple] = OrderedDict()
        self._words_since_cut = True
        self._cut_timer: asyncio.TimerHandle | None = None
        self._pushed_unsaid: str | None = None
        #: Sorties du fournisseur qui portent une publication de Speech (un append `speak` / `verbatim`) : leur reste est affaire de
        #: l'ordonnanceur (retenue, `SpeechScheduler._rehold_interrupted`), jamais du « Vous alliez dire » de la voix.
        self._announcement_expected_ns: list[int] = []
        self._announcement_outputs: set[str] = set()
        self._known_outputs: OrderedDict[str, None] = OrderedDict()
        self._floor_wake = asyncio.Event()
        self._reader_cleanup: asyncio.Future | None = None
        self._floor_timer: asyncio.TimerHandle | None = None
        self._floor = FloorGuard(clock_ns=lambda: self._monotonic_ns(), on_event=self._on_floor_event)
        #: Rappel posé par l'ordonnanceur : la personne a donné la parole (« vas-y », « je t'écoute »), ce que Maestro retient part.
        self.go_ahead_handler = None
        #: Rappel posé par l'ordonnanceur : la personne a compris / rejeté (« c'est bon », « arrête ») : les annonces retenues tombent.
        self.rejection_handler = None
        self._recent_heard = ""
        self._poll_interval_s = poll_interval_s
        self.core = None
        self.conversation_id: str | None = None
        self._dispatcher: VoiceObservationDispatcher | None = None
        self._delegations: LiveDelegationController | None = None
        self._outputs: OrderedDict[str, VoiceCorrelation] = OrderedDict()
        self._declared_outputs: set[str] = set()
        self._played_ms: dict[str, int] = {}
        self._settled_outputs: set[str] = set()
        self._reading = False
        self._reader_ended = asyncio.Event()
        self._reader_ended.set()
        self._close_task: asyncio.Task | None = None
        self._closed = False
        self.stop_result = None
        self.journal = None
        self.input_observation_revision = 0
        self._playback_suppressed = False
        #: Compte les coupures (`suppress_playback_until_session_end`, une par barge-in) : un append en segments ne s'arrête que
        #: sur une coupure NOUVELLE, jamais sur un verrou déjà posé avant lui (voir `_append_chunked`).
        self._suppress_epoch = 0
        #: Position du flux au moment du verrou, et position au-delà de laquelle l'audio est celui d'une parole
        #: demandée APRÈS le verrou (accusé ordonné de son append) : voir `suppress_playback_until_session_end`.
        self._latch_sequence: int | None = None
        self._resume_after: int | None = None
        self._dropped_while_suppressed = 0
        self._request_deltas: deque[str] = deque()
        self._request_bytes = 0
        self._request_held = False
        self._request_last_input_ns: int | None = None
        self._request_model_spoke = False
        self._request_model_delta = ""
        #: Une parole de la personne (même un fragment) a été transcrite depuis l'ouverture de la séance ou la
        #: dernière délégation : sans elle, une délégation vide n'a rien perdu (réveil, bruit), jamais un « pas entendu ».
        self._user_spoke_since_delegation = False
        #: Voix de GPT-Live : a-t-il dit des mots depuis les derniers mots de la personne, et quand pour la dernière fois.
        self._model_spoke_since_user = False
        self._last_model_words_ns: int | None = None
        #: Filet « promesse sans délégation » (`live_promise_guard`) : mots du modèle depuis ceux de la personne, délégation
        #: (réelle ou forcée) déjà faite pour cette demande, tâche du filet en attente.
        self._model_text_since_user: deque[str] = deque(maxlen=64)
        #: Dernière parole COMPLÈTE de la voix avant que la personne reprenne (survit à `_model_text_since_user`, vidée à la
        #: parole suivante) : sert à savoir si une offre / une question attend un oui (`backchannel.is_open_offer`).
        self._last_assistant_utterance = ""
        self._delegated_since_user = False
        self._promise_task: asyncio.Task | None = None
        self.promise_grace_s = PROMISE_GRACE_S
        self._long_turn_task: asyncio.Task | None = None
        self._spoken_revision = 0  # parole réelle de la personne (un fragment vide n'en est pas une)
        self.long_turn_quiet_s = LONG_TURN_QUIET_S
        self.long_turn_min_chars = LONG_TURN_MIN_CHARS
        self._monotonic_ns = time.monotonic_ns
        self.request_stale_gap_s = REQUEST_STALE_GAP_S
        self._brain_orchestration = brain_orchestration
        self._lifecycle_owner = lifecycle_owner
        #: Délégations client créées par CE fournisseur (même borne que l'adaptateur) : seules celles-là peuvent porter
        #: le `delegation_id` d'un append ; après une reconnexion, une réponse d'avant part en contexte de session.
        self._session_delegations: OrderedDict[str, None] = OrderedDict()
        self.exchanges = LiveExchangeTrace(lambda: self.journal, lambda: {
            "session_id": str(self.session_id), "conversation_id": self.conversation_id})
        self.prompt_applications = [dict(prompt_evidence)] if isinstance(prompt_evidence, dict) else []
        #: Preuve sans contenu de la note d'interprétation vocale ajoutée aux instructions (`connect`), ou `None`.
        self.performance_note: dict[str, object] | None = None
        #: Le briefing d'ouverture remis à GPT-Live au démarrage (posé par `create`), ou `None`.
        self.opening_briefing: str | None = None
        #: S9: résumé sans contenu de ce qui part au `session.start` (posé par `connect`), journalisé par `attach_core`.
        self.start_summary: dict[str, object] | None = None
        #: S16d : le texte (borné) du contexte initial servi, journalisé par `attach_core` (`voice.initial_context.served`).
        self.initial_context_texts: list[dict[str, str]] | None = None
        #: Cadre de la parole d'ouverture, lu dans l'identité (mode assistant).
        self.opening_frame = ""
        #: Cadre du complément d'accueil ; `opening_recap_missing` : l'identité n'en sert pas (rien après l'accueil).
        self.opening_recap_frame = ""
        self.opening_recap_missing = False

    @classmethod
    async def connect(cls, *, api_key: str, voice: str, context: dict[str, object],
                      architecture_config: DuplexVoiceConfig | None = None,
                      connector=None, poll_interval_s: float = .05,
                      start_timeout_s: float = 15.0, ack_timeout_s: float = 15.0,
                      close_timeout_s: float = 5.0, queue_limit: int = 256,
                      core=None, prompt_overrides=None, assistant_mode: bool = False,
                      voice_description: str | None = None, identity: MaestroIdentity | None = None, **_unused):
        mode = architecture_config or DuplexVoiceConfig(VoiceModelRef("openai", DEFAULT_LIVE_MODEL))
        from jarvis.runtime.prompt_runtime import prompt_channel, prompt_evidence, resolve_prompt
        # Mode assistant Symphonia : l'identité de Maestro est celle que Symphonia détient ; aucune n'est embarquée ici.
        if assistant_mode:
            if identity is None:
                raise RuntimeError(unavailable_message("Aucune identité reçue pour cette séance."))
            instructions = identity.instructions_for(voice)
            evidence = {"program_id": IDENTITY_PROMPT_SOURCE, "prompt_ids": [identity.rules_id],
                        "layer_revisions": [str(identity.revision)],
                        "static_fingerprint": hashlib.sha256(instructions.encode("utf-8")).hexdigest(),
                        "render_fingerprint": hashlib.sha256(instructions.encode("utf-8")).hexdigest(),
                        "channel": "session.instructions", "application": "sent"}
        else:
            resolution = resolve_prompt(
                PromptTarget("conversation", "duplex", "openai", mode.conversation_model.model_id, "explicit", "session"),
                overrides=prompt_overrides,
                variables={"context": context},
            )
            instructions = prompt_channel(resolution, "session.instructions")
            evidence = prompt_evidence(resolution, application="sent", channel="session.instructions")
        session_id = str(uuid.uuid4())
        owner = DurableLiveSessionOwner(core, session_id) if core is not None else None
        frontend = OpenAILiveFrontend(
            connector or aiohttp_live_connector(api_key), voice=voice,
            start_timeout_s=start_timeout_s, ack_timeout_s=ack_timeout_s,
            close_timeout_s=close_timeout_s, queue_limit=queue_limit,
            lifecycle_hooks=owner, delegation=not assistant_mode,
        )
        session = cls(frontend, session_id, poll_interval_s=poll_interval_s,
                      lifecycle_owner=owner,
                      prompt_evidence=evidence,
                      brain_orchestration=mode.brain_orchestration, converse_only=bool(assistant_mode))
        session.opening_frame = identity.opening_frame if assistant_mode else ""
        session.opening_recap_frame = identity.opening_recap_frame if assistant_mode else ""
        session.opening_recap_missing = bool(assistant_mode and not identity.opening_recap_frame)
        if owner is not None:
            owner.set_fenced_callback(session._on_fenced)
        # Voix originale (PM-D5) : sa description suit les règles, dans un bloc délimité qui ne règle que le jeu ;
        # la note est raccourcie pour tenir dans la borne, jamais les règles (`voice_profiles.with_performance_note`).
        from jarvis.runtime.voice_profiles import with_performance_note
        if assistant_mode:
            # Déjà composée par Symphonia, pour sa voix seulement (`instructions_for`).
            added = identity.note_added and voice == identity.session_voice
            session.performance_note = {"added": added}
        else:
            instructions, session.performance_note = with_performance_note(instructions, voice_description)
        # Le briefing d'ouverture remis à la voix : l'ordonnanceur s'en sert pour ne pas redire un récapitulatif de
        # Speech qui n'en dirait pas plus (`SpeechScheduler._recap_covered_by_opening`).
        briefing = context.get(CONTEXT_BRIEFING_KEY) if isinstance(context, dict) else None
        session.opening_briefing = briefing if isinstance(briefing, str) and briefing.strip() else None
        config = VoiceFrontendConfig(mode, initial_context=selected_voice_context(context, speech_only=bool(assistant_mode)),
                                     instructions=instructions,
                                     input_format=VoicePcmFormat(24000))
        # S9 (supervision, logging only): what is sent at `session.start`, journaled once by `attach_core`.
        session.initial_context_texts = [{"role": m.role.value, "text": m.text[:INITIAL_CONTEXT_TRACE_CHARS]}
                                         for m in config.initial_context.messages]
        session.start_summary = {
            "model": mode.conversation_model.model_id, "voice": voice,
            "instructions_chars": len(instructions), "instructions_bytes": len(instructions.encode("utf-8")),
            "initial_context_messages": len(config.initial_context.messages),
            "initial_context_bytes": sum(len(m.text.encode("utf-8")) for m in config.initial_context.messages),
            # S16d (debug) : ce qui est réellement servi, par message ; le texte (borné) est dans `voice.initial_context.served`.
            "initial_context_hash": initial_context_hash(config.initial_context),
            "initial_context": [{"role": m.role.value, "chars": len(m.text), "sha": hashlib.sha256(m.text.encode("utf-8")).hexdigest()[:12]}
                                for m in config.initial_context.messages],
            "input_rate_hz": config.input_format.sample_rate_hz,
            "delegation": "none" if assistant_mode else "client", "store": False,
            # The Live start payload carries no VAD / eagerness / silence setting: turn-taking is the provider's.
            "turn_detection": "provider_managed", "assistant_mode": bool(assistant_mode),
            "voice_description": bool(session.performance_note.get("added")), "brain_orchestration": str(mode.brain_orchestration)}
        operation = session._operation()
        # No durable lease and no provider socket exist until the exact bounded
        # startup payload has passed validation.
        frontend.validate_start(config, operation)
        if owner is not None:
            await owner.reserve()
        try:
            result = await frontend.start(config, operation=operation)
            session._require(result)
            return session
        except BaseException as failure:
            # ``start`` is shielded by the adapter and can outlive this caller.
            # Keep a facade-owned cleanup task until that owner settles, then
            # stop the resulting incarnation and wait for transport cleanup.
            cleanup = asyncio.create_task(
                session._cleanup_failed_connect(config), name="jarvis-live-connect-cleanup",
            )
            cancelled = isinstance(failure, asyncio.CancelledError)
            while not cleanup.done():
                try:
                    await asyncio.shield(cleanup)
                except asyncio.CancelledError:
                    cancelled = True
                except BaseException:
                    break
            if not cleanup.cancelled():
                try:
                    cleanup.result()
                except BaseException:
                    pass
            if cancelled:
                raise asyncio.CancelledError from None
            raise

    async def _cleanup_failed_connect(self, config: VoiceFrontendConfig) -> None:
        # Latch stop before joining the shielded start owner. If it is blocked
        # in provider-ID binding, the bind may complete for recovery but its
        # following ACTIVE transition is fenced.
        if self._lifecycle_owner is not None:
            try:
                await self._lifecycle_owner.begin_stop(VoiceStopReason.CANCELLED.value)
            except BaseException:
                pass
        try:
            await self.frontend.start(config, operation=self._operation())
        except BaseException:
            pass
        try:
            await self.frontend.stop(VoiceStopReason.CANCELLED, operation=self._operation())
        except BaseException:
            pass
        if self._lifecycle_owner is not None and self.frontend.state is not FrontendState.STOPPED:
            try:
                await self._lifecycle_owner.mark_unknown("connect_cleanup_unconfirmed")
            except BaseException:
                pass
        try:
            await self.frontend.wait_transport_closed()
        except BaseException:
            pass
        if self._lifecycle_owner is not None:
            try:
                await self._lifecycle_owner.close()
            except BaseException:
                pass

    async def _on_fenced(self) -> None:
        # Do not call back into the heartbeat owner task. A separate stop owner
        # performs urgent provider close even though further CAS is fenced.
        if self._close_task is None:
            self._close_task = asyncio.create_task(
                self._close(VoiceStopReason.ERROR), name="jarvis-live-fenced-stop",
            )

    def operation_id(self) -> str:
        return str(uuid.uuid4())

    def _operation(self, correlation: VoiceCorrelation | None = None) -> VoiceOperation:
        return VoiceOperation(self.operation_id(), correlation or VoiceCorrelation(self.session_id))

    @staticmethod
    def _require(result) -> None:
        if result.status not in {VoiceOperationStatus.ACCEPTED, VoiceOperationStatus.COMPLETED}:
            raise RuntimeError(result.error.code.value if result.error else "voice_operation_failed")

    async def attach_core(self, core, conversation_id: str, *, on_failure=None, journal=None) -> None:
        self.core, self.conversation_id = core, conversation_id
        self.journal = journal
        self._dispatcher = VoiceObservationDispatcher(core, conversation_id, self.session_id,
                                                      on_failure=on_failure, journal=journal)
        await self._dispatcher.start()
        if journal is not None:
            for item in self.prompt_applications:
                journal.emit("voice.prompt", "Prompt application recorded", data=dict(item))
            if self.start_summary is not None:
                try:
                    if self.initial_context_texts is not None:
                        journal.emit("voice.initial_context.served", "Initial context served to GPT-Live at session start", data={
                            "session_id": self.session_id, "conversation_id": conversation_id,
                            "hash": self.start_summary.get("initial_context_hash"), "messages": self.initial_context_texts})
                except Exception:  # noqa: BLE001 - argued: evidence only
                    pass
                try:
                    journal.emit("voice.live.session_config", "GPT-Live session configuration sent", data={
                        "session_id": self.session_id, "conversation_id": conversation_id, **self.start_summary,
                        "provider_echo": getattr(self.frontend, "provider_started", None),
                        "prompt_ids": [pid for item in self.prompt_applications for pid in (item.get("prompt_ids") or [])]})
                except Exception:  # noqa: BLE001 - argued: evidence only, never stops the voice
                    pass
        if self.converse_only:
            # Maestro : pas de délégation. Chaque tour de parole fini part tel quel à Core, qui le remet aux deux cerveaux.
            def submit(**fields):
                return core.submit_utterance(conversation_id, **fields)
            self._utterances = LiveUtteranceSender(
                self.session_id, submit=submit, journal_of=lambda: self.journal,
                ids=lambda: {"session_id": str(self.session_id), "conversation_id": self.conversation_id},
                on_sent=lambda _id: self.exchanges.utterance_sent(), on_turn=self._turn_closed)
            return
        self._delegations = LiveDelegationController(self, poll_interval_s=self._poll_interval_s,
                                                     brain_orchestration=self._brain_orchestration)

    # -- Slice 13 : la garde de parole -------------------------------------------------------------------------------

    @property
    def floor_guard(self) -> bool:
        """Le pont coupe le haut-parleur dès un mot transcrit de la personne (`_transcript_barge_in`)."""

        return self.floor_guard_enabled

    def _floor_blocks(self) -> bool:
        return self.floor_guard_enabled and self._floor.held()

    def person_words_age_s(self) -> float | None:
        """Secondes depuis le dernier mot transcrit de la personne ; `None` si aucun (ou parole donnée)."""

        return self._floor.person_age_s()

    def give_floor(self) -> None:
        """La personne donne la parole à Maestro (clic sur la notification, ou « vas-y ») : la garde se lève."""

        self._floor.give_floor()

    def _turn_closed(self, text: str, reason: str) -> None:
        """Un tour de la personne vient d'être clos : s'il ne fait que donner la parole, ce que Maestro retient part."""

        if is_rejection(text):
            self._cancel_unsaid_by_person()
            handler_ = self.rejection_handler
            if handler_ is not None:
                try:
                    handler_("rejection")
                except Exception:  # noqa: BLE001 - argued: a failing hook never stops the voice
                    pass
            return
        # « Non rien, continue » : la voix reprend sa phrase là où elle en était, rien d'autre à lui offrir ; sinon la personne a dit
        # quelque chose et ce qui n'a pas été entendu lui est offert en note.
        if not (is_carry_on(text) and self._replay_cut_output("carry_on_turn")):
            self._schedule_resume_unsaid()
        handler = self.go_ahead_handler
        if handler is None or not is_go_ahead(text):
            return
        self.give_floor()
        try:
            handler("go_ahead")
        except Exception:  # noqa: BLE001 - argued: a go-ahead that fails must never stop the voice
            pass
        self._trace_playback("voice.live.go_ahead", "The person gave the floor to Maestro", {
            "end_reason": reason, "chars": len(text)})

    # -- ce que la voix allait dire et que la personne n'a pas entendu ----------------------------------------------------

    UNSAID_MAX_CHARS = 600
    UNSAID_MERGE_SHORT_CHARS = 160

    def _defer_unsaid(self, output_id: object, text: str, why: str) -> None:
        key = str(output_id)
        if not text or key in self._announcement_outputs or key in self._note_reply_outputs:
            return
        self._unsaid[key] = (self._unsaid.get(key, "") + text)[-4000:]
        if key not in self._unsaid_traced:
            self._unsaid_traced.add(key)
            self._trace_playback("voice.live.reply_deferred", "A reply the person did not hear is kept for after their turn", {
                "why": why, "output_id": key})
        # La note ne part PAS pendant que la personne parle (elle déclenche une réponse du fournisseur : boucle du 17/12/2026 10:49) ;
        # une fois, à la clôture de son tour (`_resume_unsaid`).

    ANNOUNCEMENT_OUTPUT_WINDOW_S = 30.0
    NOTE_REPLY_WINDOW_S = 3.0

    def _note_announcement_output(self, output_id: str) -> None:
        """La première sortie nouvelle qui suit un append de publication est celle de cette publication."""

        if output_id in self._known_outputs:
            return
        self._known_outputs[output_id] = None
        while len(self._known_outputs) > 64:
            self._known_outputs.popitem(last=False)
        now = self._monotonic_ns()
        if self._last_push_ns is not None and (now - self._last_push_ns) / 1e9 <= self.NOTE_REPLY_WINDOW_S:
            self._note_reply_outputs.add(output_id)
        fresh = [ns for ns in self._announcement_expected_ns if (now - ns) / 1e9 <= self.ANNOUNCEMENT_OUTPUT_WINDOW_S]
        if fresh:
            self._announcement_outputs.add(output_id)
            fresh.pop(0)
        self._announcement_expected_ns = fresh

    def _note_cut_output(self) -> None:
        """Un barge-in coupe la réponse qui joue : retenir où, pour offrir le reste après."""

        output = self.active_output_id
        if output is None:
            return
        key = str(output)
        if key in self._announcement_outputs or key in self._note_reply_outputs:
            return  # une publication de Speech coupée : l'ordonnanceur la remet en retenue, la voix n'en garde rien
        if key not in self._unsaid and key in self._reply_text and key not in self._cut_outputs:
            self._cut_outputs[key] = int(self._played_ms.get(key, 0))
            self._arm_cut_resume()

    def _cancel_unsaid_by_person(self) -> None:
        """« C'est bon, j'ai compris » : ni le « non dit » ni sa note ne reviennent."""

        if self._unsaid or self._cut_outputs:
            self._trace_playback("voice.live.unsaid_cancelled", "The person acknowledged or rejected: the unsaid reply is dropped", {
                "outputs": len(self._unsaid) + len(self._cut_outputs)})
        self._unsaid.clear()
        self._unsaid_traced.clear()
        self._cut_outputs.clear()
        self._pushed_unsaid = None

    def _already_heard(self, text: str) -> bool:
        letters = "".join(char for char in text.casefold() if char.isalnum())
        heard = "".join(char for char in self._recent_heard.casefold() if char.isalnum())
        return bool(letters) and letters in heard

    def _unsaid_texts(self) -> list[str]:
        texts: list[str] = []
        order = list(self._unsaid)
        for key in self._cut_outputs:
            if key not in order:
                order.append(key)
        for key in order:
            if key in self._unsaid:
                text = " ".join(self._unsaid[key].split())
            else:
                total, played = self._received_ms.get(key, 0.0), self._cut_outputs[key]
                share = min(1.0, played / total) if total > 0 else 0.0
                if share >= 0.95:
                    continue
                words = self._reply_text.get(key, "").split()
                text = " ".join(words[int(len(words) * share):])
            if text and not self._is_fragment(text) and not self._already_heard(text):
                texts.append(text)  # jamais un contenu que la personne a déjà entendu
        return texts

    @staticmethod
    def _is_fragment(text: str) -> bool:
        """« Maestro ? », « De », « ? » : les sorties de quelques lettres que le fournisseur produit sur chaque pause (trace du
        17/12/2026 10:49) ne sont ni un « non dit » ni un échange."""

        return sum(char.isalnum() for char in text) <= LiveExchangeTrace.FRAGMENT_LETTERS

    UNSAID_PUSH_DEBOUNCE_S = 0.25

    def _unsaid_note(self) -> str | None:
        """Le « non dit » courant : un seul, le plus récent ; deux courts se joignent."""

        texts = self._unsaid_texts()
        if not texts:
            return None
        text = texts[-1]
        if len(texts) > 1 and len(text) < self.UNSAID_MERGE_SHORT_CHARS and len(texts[-2]) < self.UNSAID_MERGE_SHORT_CHARS:
            text = texts[-2] + " " + text
        return text[-self.UNSAID_MAX_CHARS:]

    def _schedule_push_unsaid(self) -> None:
        """Dès que du texte est différé ou coupé, la note part en contexte discret (`thinking`, qui ne déclenche pas de réponse) :
        elle est déjà dans le contexte de la voix quand le fournisseur génère sa réponse au tour fini de la personne."""

        if self._closed:
            return
        if self._push_task is not None and not self._push_task.done():
            self._push_task.cancel()  # les mots arrivent un par un : on n'envoie que le dernier état
        try:
            self._push_task = asyncio.get_running_loop().create_task(self._push_after_debounce(), name="jarvis-live-push-unsaid")
        except RuntimeError:
            self._push_task = None

    async def _push_after_debounce(self) -> None:
        try:
            await asyncio.sleep(self.UNSAID_PUSH_DEBOUNCE_S)
        except asyncio.CancelledError:
            return
        await self._push_unsaid()

    async def _push_unsaid(self) -> None:
        text = self._unsaid_note()
        if self._closed or not text or text in self._pushed_texts:
            return  # jamais deux fois le même texte
        replaces = self._pushed_unsaid is not None
        self._pushed_unsaid = text
        self._pushed_texts[text] = None
        while len(self._pushed_texts) > 32:
            self._pushed_texts.popitem(last=False)
        self._last_push_ns = self._monotonic_ns()
        framed = (f"Vous alliez dire : « {text} ». Si c'est toujours pertinent après ce que la personne vient d'ajouter, "
                  "dites-le maintenant, sinon laissez tomber." + (" Cette note remplace la précédente." if replaces else ""))
        try:
            await self.send_context(framed)
        except Exception:  # noqa: BLE001 - argued: a lost note never stops the voice
            return
        self._trace_playback("voice.live.reply_resumed", "The unsaid reply was given back to the voice as quiet context", {
            "chars": len(text), "outputs": len(self._unsaid) + len(self._cut_outputs), "replaces": replaces})

    def _schedule_resume_unsaid(self) -> None:
        if not (self._unsaid or self._cut_outputs) or self._closed:
            return
        try:
            task = asyncio.get_running_loop().create_task(self._resume_unsaid(), name="jarvis-live-resume-unsaid")
        except RuntimeError:
            return
        self._resume_tasks.add(task)
        task.add_done_callback(self._resume_tasks.discard)

    async def _resume_unsaid(self) -> None:
        """Le tour de la personne est clos : ce qui n'est pas encore parti part, puis l'état est soldé (la note vit dans le contexte)."""

        if self._push_task is not None and not self._push_task.done():
            self._push_task.cancel()
        await self._push_unsaid()
        self._unsaid.clear()
        self._unsaid_traced.clear()
        self._cut_outputs.clear()
        self._pushed_unsaid = None

    def _on_floor_event(self, phase: str, data: dict) -> None:
        self._trace_playback("voice.live.floor_held", "The voice stayed silent while the person speaks", {
            "phase": phase, **data})

    def _note_request_delta(self, delta: str) -> None:
        """Rebuild the current spoken request from word-level input fragments.

        The Live API publishes no input final: the delegation is the de-facto
        end of the request, so the only text a delegation can carry is what the
        session accumulated. Bounded on both sides, oldest first.
        """
        if not delta:
            return
        self._request_deltas.append(delta)
        self._request_bytes += len(delta.encode("utf-8"))
        while len(self._request_deltas) > MAX_REQUEST_DELTAS or self._request_bytes > MAX_REQUEST_UTF8:
            self._request_bytes -= len(self._request_deltas.popleft().encode("utf-8"))

    def _continue_request(self, observed_ns: int) -> None:
        """Keep the request across model speech, whatever the user's silence.

        A request is closed only by the delegation that carries it (or the end
        of the session). A long silence with a model reflex in between used to
        clear it (2026-12-11: « …la page des agences s'il te plaît » lost, the
        delegation then carried only a phantom « C'est fait »). Losing the
        request is worse than carrying an earlier sentence: it is kept, bounded
        by MAX_REQUEST_DELTAS / MAX_REQUEST_UTF8, oldest first. The gap only
        selects the trace decision.
        """
        last, self._request_last_input_ns = self._request_last_input_ns, observed_ns
        spoke, model_delta = self._request_model_spoke, self._request_model_delta
        self._request_model_spoke, self._request_model_delta = False, ""
        if not spoke or not self._request_deltas or self._request_held:
            return
        gap_s = (observed_ns - last) / 1e9 if last is not None else None
        after_gap = gap_s is not None and gap_s > self.request_stale_gap_s
        text = self.pending_request_text() or ""
        self._trace_request("kept_after_gap" if after_gap else "kept_over_model_speech", text, gap_s, model_delta)

    def _trace_request(self, decision: str, text: str, gap_s: float | None, model_delta: str) -> None:
        # Diagnostic des coupures de parole : ce que le modèle a dit pendant la
        # demande, la pause de l'utilisateur, et ce que la demande est devenue.
        if self.journal is None:
            return
        try:
            self.journal.emit("voice.live.request_boundary", "Live pending request crossed model speech", data={
                "session_id": self.session_id, "conversation_id": self.conversation_id,
                "decision": decision, "user_gap_s": None if gap_s is None else round(gap_s, 3),
                "stale_gap_s": self.request_stale_gap_s, "chars": len(text), "text": text[:2000],
                "model_delta": model_delta[:200],
            })
        except Exception:
            pass

    def _note_model_words(self, delta: str) -> None:
        if delta.strip():
            self._model_spoke_since_user = True
            self._model_text_since_user.append(delta)
            self._last_model_words_ns = self._monotonic_ns()

    def hold_pending_request(self) -> None:
        """Keep the accumulated request while a delegation is being dispatched.

        The model answers "je m'en charge" within the same few milliseconds:
        without the hold, its own transcript would erase the request text that
        the delegation is about to carry.
        """
        self._request_held = True

    def reset_pending_request(self) -> None:
        self._request_deltas.clear()
        self._request_bytes = 0
        self._request_held = False
        self._request_model_spoke, self._request_model_delta = False, ""

    def pending_request_text(self) -> str | None:
        text = " ".join("".join(self._request_deltas).split())
        return text or None

    def take_pending_request(self) -> str | None:
        """Read and remove exactly the request a delegation carries.

        Words heard while the brain turn is being submitted belong to the next
        request: `reset_pending_request` after the submission erased them.
        """
        text = self.pending_request_text()
        self._request_deltas.clear()
        self._request_bytes = 0
        self._request_model_spoke, self._request_model_delta = False, ""
        self._user_spoke_since_delegation = False
        self._last_assistant_utterance = ""  # l'offre a reçu sa réponse
        return text

    def assistant_offer_open(self) -> bool:
        """La dernière parole de la voix était-elle une question ou une offre qui attend la réponse de la personne ?"""

        return is_open_offer(self._last_assistant_utterance)

    def user_spoke_since_delegation(self) -> bool:
        """La personne a-t-elle dit quelque chose (transcrit) depuis l'ouverture ou la dernière délégation ?"""

        return self._user_spoke_since_delegation

    def release_pending_request(self) -> None:
        self._request_held = False

    async def flush_observations(self) -> None:
        if self._dispatcher is None:
            raise RuntimeError("Live Core observation dispatcher is not attached")
        await self._dispatcher.flush()

    @property
    def active_output_id(self) -> str | None:
        return next(reversed(self._outputs), None) if self._outputs else None

    async def send_audio(self, pcm: bytes) -> None:
        if self._lifecycle_owner is not None:
            self._lifecycle_owner.assert_active()
        for offset in range(0, len(pcm), 48000):
            chunk = pcm[offset:offset + 48000]
            if chunk:
                self._require(await self.frontend.send_audio(VoiceAudioChunk(chunk), operation=self._operation()))

    async def finish_input(self) -> bool:
        return False

    async def send_tool_result(self, call_id: str, result: dict[str, object]) -> None:
        del call_id, result
        raise RuntimeError("voice_operation_unsupported")

    async def send_context(self, text: str) -> None:
        if self._lifecycle_owner is not None:
            self._lifecycle_owner.assert_active()
        await self._append_chunked("thinking", text, VoiceCorrelation(self.session_id))

    async def append_briefing(self, text: str) -> None:
        """Contexte discret de Speech (maestro-brains-v1, Slice 03) : `session.thinking`, jamais une parole.

        GPT-Live le garde dans son contexte (et le compacte lui-même) ; il ne le dit pas de lui-même."""
        await self.send_context(text)

    async def keepalive(self) -> None:
        return None

    async def speak_reserved(self, request: SpeechRequest, *, output_id: str) -> str:
        return await self.speak(request, output_id=output_id)

    async def speak(self, request: SpeechRequest, *, output_id: str | None = None) -> str:
        if self._lifecycle_owner is not None:
            self._lifecycle_owner.assert_active()
        correlation = VoiceCorrelation(self.session_id, speech_id=request.id, output_id=output_id,
                                       source_correlation_id=request.correlation_id, backend_work_id=request.work_id)
        if self._dispatcher is not None:
            await self._dispatcher.register_speech(correlation, request.text)
        # Une publication de Speech n'est la réponse d'aucune délégation (maestro-brains-v1 Slice 07) : Core la
        # rattache au dernier tour de la personne (sa source courante), qui peut parler d'autre chose -- en E2E, le
        # rapport d'une facture partait comme « mise à jour » de la délégation « sucre vanillé ». Elle part donc en
        # contexte de session (`null`), comme les annonces du PA, et ne compte pas comme résultat de délégation.
        # Un accusé réflexe (Speech pour tout, L6) n'est pas non plus la réponse d'une délégation : sans contenu, il part
        # en contexte de session et ne compte pas comme résultat (`pa_result`). La prise d'acte d'un évènement de l'écran
        # (Slice 13) non plus, ni une question du grill à poser (Slice 15) : elles ne sont la réponse d'aucune délégation.
        publication = (parse_publication_work_id(request.work_id) is not None
                       or is_progress_work_id(request.work_id)
                       or parse_event_interrupt_work_id(request.work_id) is not None
                       or parse_question_opened_work_id(request.work_id) is not None)
        if parse_publication_work_id(request.work_id) is not None:
            self._announcement_expected_ns.append(self._monotonic_ns())
        if output_id is not None:
            self._speech_open[str(output_id)] = [correlation, [], 0.0]
            while len(self._speech_open) > 8:
                self._speech_open.popitem(last=False)
        delegation = None if publication else self._delegation_of(request.correlation_id)
        if self._delegations is not None and not publication:
            self._delegations.note_result(request.correlation_id, kind=getattr(request.kind, "value", None),
                                          scoped=delegation is not None)
        self.exchanges.commentary(progress=is_progress_work_id(request.work_id))
        # La réponse d'une délégation de CETTE séance part sur son `delegation_id` (contrat fournisseur : « include it
        # unchanged in updates about this task ») ; l'accueil, les annonces du PA et une réponse d'avant une
        # reconnexion partent en contexte de session (`null`), comme avant.
        # Une publication de Speech (Slice 03 maestro-brains-v1) est encadrée : « avec tes mots », ou « mot pour mot »
        # pour le seul verbatim. Toute autre parole part telle quelle.
        await self._append_chunked("commentary", live_commentary(request.work_id, request.text,
                                                   opening_frame=self.opening_frame,
                                                   recap_frame=self.opening_recap_frame),
                                   correlation if delegation is None else
                                   replace(correlation, provider_delegation_id=ProviderDelegationId(delegation)))
        return output_id or str(uuid.uuid4())

    def _delegation_of(self, correlation_id: str | None) -> str | None:
        """Le `delegation_id` d'une parole qui répond à une délégation de cette séance, sinon `None`."""

        if not correlation_id or self.conversation_id is None:
            return None
        prefix = delegation_correlation_id(self.conversation_id, "")
        if not correlation_id.startswith(prefix):
            return None
        delegation = correlation_id[len(prefix):]
        return delegation if delegation in self._session_delegations else None

    def note_delegation(self, delegation_id: str) -> None:
        self._session_delegations[delegation_id] = None
        while len(self._session_delegations) > 64:
            self._session_delegations.popitem(last=False)

    async def _append_chunked(self, channel: str, text: str, correlation: VoiceCorrelation) -> None:
        """Append one bounded segment at a time; the first one keeps the old contract.

        The provider refuses anything above MAX_APPEND_UTF8, so a whole brain
        answer used to be dropped without a word. Segments go out in order and
        stop as soon as the session can no longer speak: a half-said result is
        better than a wrong one, and what was dropped is traced, never silent.
        """
        method = (self.frontend.append_spoken_result if channel == "commentary"
                  else self.frontend.append_quiet_context)
        segments = append_segments(text)
        spoken = 0
        # Slice 13 (phrases non finies) : le verrou de lecture posé par un barge-in d'AVANT cet append n'est levé qu'à la première
        # trame audio qui suit l'accusé du premier segment (`_try_resume`) : au moment de pousser le second, il est encore posé.
        # Le tester coupait donc la fin de la parole alors que personne ne l'avait coupée (trace du 17/12/2026 09:21:02 : « 1/2
        # segments, 102 octets perdus », la parole de Speech finie en « … » sans sa fin). Seule une coupure NOUVELLE, posée pendant
        # cet append, l'arrête.
        epoch = self._suppress_epoch
        for index, chunk in enumerate(segments[:MAX_APPEND_CHUNKS]):
            # S8 : seul un append PARLÉ s'arrête quand l'audio est coupé (barge-in) ; une note discrète (`thinking`, contexte de
            # Speech) n'est pas du son : le verrou de lecture, levé seulement à la prochaine parole demandée, en coupait la
            # fin (3 fois ~800 octets de contexte perdus le 16/12/2026, voix coupée à 11:34:37 et 11:39:00).
            if index and (self._closed or (channel == "commentary" and self._suppress_epoch != epoch)):
                break
            operation = self._operation(correlation)
            result = await method(VoiceTextUpdate(chunk), operation=operation)
            if channel == "commentary":
                self.note_spoken_ack(operation.operation_id)
            if not index:
                self._require(result)
            elif result.status not in {VoiceOperationStatus.ACCEPTED, VoiceOperationStatus.COMPLETED}:
                break
            spoken = index + 1
        dropped = sum(len(chunk.encode("utf-8")) for chunk in segments[spoken:])
        if dropped and self.journal is not None:
            try:
                self.journal.emit("voice.live.speech_truncated", "Live append truncated", data={
                    "session_id": self.session_id, "conversation_id": self.conversation_id,
                    "channel": channel, "chunks": spoken, "segments": len(segments),
                    "dropped_bytes": dropped,
                    # S9: whose speech it belonged to (no content: the trace never holds the dropped text).
                    "speech_id": None if correlation.speech_id is None else str(correlation.speech_id),
                    "delegation_id": None if correlation.provider_delegation_id is None else str(correlation.provider_delegation_id),
                })
            except Exception:
                pass

    async def cancel_output(self, cursor: PlaybackCursor | None = None) -> None:
        del cursor  # Device suppression happens first; Live has no exact native cancel.
        self.suppress_playback_until_session_end()

    @property
    def playback_suppressed(self) -> bool:
        return self._playback_suppressed

    def suppress_playback_until_session_end(self) -> None:
        """Couper l'audio de la réponse en cours, jusqu'à la prochaine parole demandée.

        Le fournisseur n'a aucun moyen d'annuler une réponse ni aucune frontière native entre l'ancienne et la
        nouvelle : son reste arrive après la coupure. Le verrou jette donc tout l'audio, la queue comprise. Il ne
        dure plus jusqu'à la fin de la session (la réponse du cerveau, demandée ensuite, restait alors muette pour
        tout le reste de la session) : l'accusé d'un append de parole envoyé après le verrou est une frontière
        ORDONNÉE du flux. Tout ce qui le précède est la queue de l'ancienne réponse, tout ce qui le suit est la
        nouvelle parole (`note_spoken_ack`, `_try_resume`). Ni une entrée, ni un transcript, ni un nouvel
        identifiant de sortie ne lèvent le verrou : un identifiant neuf peut encore être une queue.
        Le pont l'appelle de façon synchrone avant d'attendre l'arrêt du périphérique.
        """
        self._suppress_epoch += 1
        self._note_cut_output()
        if not self._playback_suppressed:
            self._latched_outputs = set(self._outputs)
            self._words_since_latch = False
            self._latch_sequence = getattr(self.frontend, "last_sequence", None)
            self._resume_after = None
            self._dropped_while_suppressed = 0
            self._trace_playback("voice.live.playback_suppressed", "Live playback fenced by an interruption", {
                "latch_sequence": self._latch_sequence})
        self._playback_suppressed = True

    def note_spoken_ack(self, operation_id: object) -> None:
        """L'accusé de l'append de parole `operation_id` est arrivé : lire son rang dans le flux, une seule fois."""
        reader = getattr(self.frontend, "ack_boundary", None)
        boundary = reader(operation_id) if callable(reader) else None
        if boundary is None or not self._playback_suppressed:
            return
        if self._latch_sequence is not None and boundary <= self._latch_sequence:
            return  # Accusé traité avant le verrou : ce qui le suit peut encore être la queue coupée.
        self._resume_after = boundary if self._resume_after is None else max(self._resume_after, boundary)

    def _try_resume(self, event) -> bool:
        """Lever le verrou à la première trame audio postérieure à l'accusé d'une parole demandée après lui."""
        if self._resume_after is None or event.sequence <= self._resume_after:
            return False
        self._playback_suppressed = False
        dropped, self._dropped_while_suppressed = self._dropped_while_suppressed, 0
        self._resume_after = self._latch_sequence = None
        self._trace_playback("voice.live.playback_resumed", "Live playback resumed after a spoken-result boundary", {
            "dropped_chunks": dropped})
        return True

    def _trace_playback(self, kind: str, message: str, data: dict[str, object]) -> None:
        if self.journal is None:
            return
        try:
            self.journal.emit(kind, message, data={"session_id": self.session_id,
                                                   "conversation_id": self.conversation_id, **data})
        except Exception:
            pass

    async def truncate(self, cursor: PlaybackCursor) -> None:
        del cursor  # No alignment primitive exists for Live.

    async def invalidate_unstarted_output(self, output_id: str) -> None:
        del output_id

    def set_back_brain_presenter(self, presenter) -> None:
        del presenter  # Live commentary append is the result presentation path.

    def observe_playback(self, payload: dict, *, played_ms: int | None,
                         written_ms: int | None, terminal: bool = False) -> None:
        if self._dispatcher is None:
            return
        key = str(payload.get("output_id"))
        correlation = self._outputs.get(key)
        if correlation is None:
            return
        if played_ms is not None and played_ms > 0:
            status = VoicePlaybackStatus.UNKNOWN if terminal else VoicePlaybackStatus.PARTIAL
        elif written_ms == 0:
            status, played_ms = VoicePlaybackStatus.UNPLAYED, 0
        else:
            status = VoicePlaybackStatus.UNKNOWN
        if played_ms is not None:
            self._played_ms[key] = max(played_ms, self._played_ms.get(key, 0))
        if terminal:
            self._settled_outputs.add(key)
        self._dispatcher.local(AssistantPlaybackEvidence(status, played_ms, confirmed_text=None), correlation)

    def _settle_previous_outputs(self) -> None:
        """Live emits no response final, so Core would keep every speech GENERATING.

        A new output id only appears after an observed input/output alternation:
        earlier outputs can no longer grow. Settle them as UNKNOWN (no delivery
        claim) at the last lower bound already sent, which is not a regression.
        """
        if self._dispatcher is None:
            return
        for key, correlation in self._outputs.items():
            if key in self._settled_outputs:
                continue
            self._settled_outputs.add(key)
            self._dispatcher.local(AssistantPlaybackEvidence(
                VoicePlaybackStatus.UNKNOWN, self._played_ms.get(key), confirmed_text=None), correlation)

    def _observe(self, event) -> None:
        self._observe_exchange(event)
        if event.correlation.output_id and isinstance(event.payload, (AssistantTranscriptDelta, AssistantAudioChunk)):
            self._note_announcement_output(str(event.correlation.output_id))
        if isinstance(event.payload, AssistantTranscriptDelta):
            self._note_model_words(event.payload.delta)
            if event.correlation.output_id and event.payload.delta:
                out = str(event.correlation.output_id)
                self._reply_text[out] = (self._reply_text.get(out, "") + event.payload.delta)[-4000:]
                while len(self._reply_text) > 16:
                    gone, _ = self._reply_text.popitem(last=False)
                    self._received_ms.pop(gone, None)
                    self._cut_outputs.pop(gone, None)
        if (isinstance(event.payload, AssistantAudioChunk) and event.correlation.output_id
                and not is_silent_pcm16(event.payload.audio.pcm)):
            out = str(event.correlation.output_id)
            self._received_ms[out] = self._received_ms.get(out, 0.0) + len(event.payload.audio.pcm) / 48.0
        if isinstance(event.payload, UserTranscriptDelta) and event.payload.delta.strip():
            self._floor.note_words()
            self._words_since_cut = True
            self._words_since_latch = True
        if isinstance(event.payload, UserTranscriptDelta) and self._utterances is not None:
            self.input_observation_revision += 1
            self._utterances.note_words(event.payload.delta)
        elif isinstance(event.payload, UserTranscriptDelta):
            self.input_observation_revision += 1
            self._continue_request(event.observation.monotonic_ns)
            self._note_request_delta(event.payload.delta)
            if event.payload.delta.strip():
                self._user_spoke_since_delegation = True
                self._model_spoke_since_user = False
                said = " ".join("".join(self._model_text_since_user).split())
                if said:
                    self._last_assistant_utterance = said
                self._model_text_since_user.clear()
                self._delegated_since_user = False
                self._spoken_revision += 1
                self._schedule_long_turn_guard()
        elif (isinstance(event.payload, AssistantTranscriptDelta) and self._utterances is None
              and not self._request_held and self._request_deltas):
            # Le modèle a parlé pendant la demande. Ce n'est pas une fin de
            # demande : un « mm » ou une relance pendant une pause de
            # l'utilisateur effaçait ici le début de sa phrase, que le cerveau
            # ne recevait jamais. On décide à la reprise de l'utilisateur.
            if not self._request_model_spoke:
                self._request_model_spoke = True
                self._request_model_delta = event.payload.delta
        if event.correlation.output_id:
            key = str(event.correlation.output_id)
            if key not in self._outputs:
                self._settle_previous_outputs()
            self._outputs[key] = event.correlation
            while len(self._outputs) > 128:
                expired, _ = self._outputs.popitem(last=False)
                self._declared_outputs.discard(expired)
                self._played_ms.pop(expired, None)
                self._settled_outputs.discard(expired)
        if isinstance(event.payload, VoiceUsageUpdated) and self.journal is not None:
            try:
                self.journal.emit("voice.live.usage", "Live session usage updated", data={
                    "session_id": self.session_id,
                    "seconds": event.payload.duration_s,
                    "source": event.payload.source.value,
                    "usage_type": (
                        "final" if event.payload.source is VoiceUsageSource.PROVIDER_FINAL else "cumulative"
                    ),
                })
            except Exception:
                pass
        if self._dispatcher is not None and not (self.floor_guard_enabled and self._needs_heard_proof(event)):
            self._dispatcher.observe(event)
        if isinstance(event.payload, AssistantTranscriptDelta) and self._utterances is not None and event.payload.delta.strip():
            self._utterances.voice_started(suppressed=self._playback_suppressed or self._floor_blocks())
        if isinstance(event.payload, VoiceDelegationRequested):
            self._delegated_since_user = True
        if isinstance(event.payload, VoiceDelegationRequested) and self._delegations is not None:
            self._delegations.offer(event)
        if isinstance(event.payload, AssistantGenerationFinished):
            self._schedule_promise_guard()

    def _schedule_promise_guard(self) -> None:
        """Fin d'une réponse de GPT-Live : si elle promet du travail sans délégation, la Voix délègue (après un court délai)."""

        if (self._delegations is None or self._closed or self._delegated_since_user
                or not self.pending_request_text()
                or not promises_work(" ".join("".join(self._model_text_since_user).split()))):
            return
        if self._promise_task is not None and not self._promise_task.done():
            return
        revision = self.input_observation_revision
        try:
            self._promise_task = asyncio.get_running_loop().create_task(self._promise_guard(revision),
                                                                        name="jarvis-live-promise-guard")
        except RuntimeError:
            self._promise_task = None

    def _schedule_long_turn_guard(self) -> None:
        """Chaque parole de la personne rearme le filet : il ne part qu'après `long_turn_quiet_s` de silence."""

        if self._delegations is None or self._closed:
            return
        if self._long_turn_task is not None and not self._long_turn_task.done():
            self._long_turn_task.cancel()
        try:
            self._long_turn_task = asyncio.get_running_loop().create_task(
                self._long_turn_guard(self._spoken_revision), name="jarvis-live-long-turn-guard")
        except RuntimeError:
            self._long_turn_task = None

    async def _long_turn_guard(self, revision: int) -> None:
        """Filet « longue parole sans délégation » : la Voix transmet au PA ce que la personne a longuement expliqué."""

        try:
            await asyncio.sleep(self.long_turn_quiet_s)
            controller = self._delegations
            text = self.pending_request_text() or ""
            if (controller is None or self._closed or revision != self._spoken_revision
                    or self._delegated_since_user or controller.busy or len(text) < self.long_turn_min_chars):
                return
            self._delegated_since_user = True  # une seule fois par demande
            if controller.force_by_promise(status="forced_by_long_turn"):
                self.exchanges.delegation("forced_by_long_turn")
                if self.journal is not None:
                    try:
                        self.journal.emit("voice.live.long_turn_forwarded",
                                          "Long user turn without delegation: forwarded by Voice",
                                          data={"session_id": self.session_id, "conversation_id": self.conversation_id,
                                                "chars": len(text), "request": text[:500]})
                    except Exception:
                        pass
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - a safety net, never a cause of failure for the voice
            pass

    async def _promise_guard(self, revision: int) -> None:
        try:
            await asyncio.sleep(self.promise_grace_s)
            controller = self._delegations
            # Rien n'a changé depuis : la personne n'a pas repris la parole, aucune délégation (réelle ou en cours
            # d'envoi) n'est apparue, la demande est toujours là, et les mots du modèle promettent toujours.
            if (controller is None or self._closed or revision != self.input_observation_revision
                    or self._delegated_since_user or controller.busy or not self.pending_request_text()
                    or not promises_work(" ".join("".join(self._model_text_since_user).split()))):
                return
            self._delegated_since_user = True  # une seule fois par demande
            promised = " ".join("".join(self._model_text_since_user).split())
            if controller.force_by_promise():
                self.exchanges.delegation("forced_by_promise")
                if self.journal is not None:
                    try:
                        self.journal.emit("voice.live.promise_guard", "Live promise without delegation: delegated by Voice",
                                          data={"session_id": self.session_id, "conversation_id": self.conversation_id,
                                                "promised": promised[:200], "request": (self.pending_request_text() or "")[:500]})
                    except Exception:
                        pass
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - argued: a safety net, never a cause of failure for the voice
            pass

    def _observe_exchange(self, event) -> None:
        """Q3 : nourrir la trace locale de l'échange (réflexe ou délégué) ; jamais une cause de panne."""

        payload = event.payload
        try:
            if isinstance(payload, UserSpeechActivity):
                # S4 : la fin de parole du fournisseur (VAD), repère du « premier mot < 1,5 s » (`voice.live.turn_first_audio`).
                if payload.phase is VoiceSpeechPhase.STOPPED:
                    self.exchanges.speech_stopped()
                else:
                    self.exchanges.speech_started()
            elif isinstance(payload, UserTranscriptDelta):
                self.exchanges.user_delta(payload.delta)
            elif isinstance(payload, AssistantTranscriptDelta):
                self.exchanges.model_delta(payload.delta)
                if not self.floor_guard_enabled and not self._playback_suppressed:
                    self.exchanges.heard(payload.delta)  # sans garde de parole, ce qui n'est pas verrouillé est joué
            elif isinstance(payload, AssistantAudioChunk) and not is_silent_pcm16(payload.audio.pcm):
                self.exchanges.model_audio()
                if self._utterances is not None:
                    self._utterances.voice_started(suppressed=self._playback_suppressed or self._floor_blocks())
                if self._delegations is not None:
                    self._delegations.note_audio()
            elif isinstance(payload, VoiceDelegationRequested):
                delegation = event.correlation.provider_delegation_id
                if delegation is not None and event.correlation.session_id == self.session_id:
                    self.note_delegation(str(delegation))
                    self.exchanges.delegation(str(delegation))
        except Exception:  # noqa: BLE001 - argued: evidence only, the provider reader must go on
            pass

    AUDIO_LOG_MAX_BYTES = 48000 * 60  # 60 s de voix par sortie
    AUDIO_LOG_OUTPUTS = 3
    CUT_RESUME_QUIET_S = 2.5

    def _log_audio(self, output_id: str, pcm: bytes) -> None:
        log = self._audio_log.get(output_id)
        if log is None:
            log = self._audio_log[output_id] = []
            while len(self._audio_log) > self.AUDIO_LOG_OUTPUTS:
                self._audio_log.popitem(last=False)
        if sum(len(item) for item in log) + len(pcm) <= self.AUDIO_LOG_MAX_BYTES:
            log.append(pcm)

    def _has_cut_audio(self) -> bool:
        return any(key in self._audio_log for key in self._cut_outputs)

    def _replay_cut_output(self, why: str) -> bool:
        """La voix a été coupée (ou baissée) pour rien : elle reprend sa phrase là où la personne l'a interrompue, sans régénérer.

        Le reste non joué (déjà reçu, et ce que le fournisseur envoie encore après la coupure) est rejoué sous un nouvel identifiant
        de sortie, le verrou de lecture levé. Ce qui n'était pas à dire (la réponse du fournisseur à un tour vide) est écarté."""

        key = next((k for k in reversed(self._cut_outputs) if k in self._audio_log), None)
        if key is None:
            return False
        played = int(self._played_ms.get(key, 0) or self._cut_outputs.get(key, 0) or 0)
        data = b"".join(self._audio_log[key])
        remainder = data[(played * 48) // 2 * 2:]
        self._cut_outputs.pop(key, None)
        self._unsaid.pop(key, None)
        if not remainder:
            return False
        self._replays += 1
        new_id = f"{key}-resume{self._replays}"
        self._replay_alias[key] = new_id
        self._floor.allow(new_id)
        self._floor.give_floor()  # « non rien » : ces mots-là ne sont pas une prise de parole
        self._playback_suppressed = False
        self._resume_after = self._latch_sequence = None
        self._dropped_while_suppressed = 0
        common = {"output_id": new_id, "response_id": None, "item_id": None, "speech_id": None}
        for offset in range(0, len(remainder), 4800):
            self._replay_envelopes.extend(self._audio_envelopes(common, new_id, remainder[offset:offset + 4800]))
        self._floor_wake.set()
        self._trace_playback("voice.live.reply_replayed", "The cut reply resumes where it was interrupted", {
            "why": why, "output_id": key, "played_ms": played, "remainder_ms": round(len(remainder) / 48)})
        return True

    def _arm_cut_resume(self) -> None:
        """Après une coupure, sans un mot transcrit de la personne pendant `CUT_RESUME_QUIET_S` : c'était du bruit, la voix reprend."""

        self._words_since_cut = False
        if self._cut_timer is not None:
            self._cut_timer.cancel()
        try:
            self._cut_timer = asyncio.get_running_loop().call_later(self.CUT_RESUME_QUIET_S, self._cut_resume_due)
        except RuntimeError:
            self._cut_timer = None

    def _cut_resume_due(self) -> None:
        if not self._words_since_cut and not self._closed and self._cut_outputs:
            self._replay_cut_output("no_words_after_cut")

    def _audio_envelopes(self, common: dict, output_id: str | None, pcm: bytes):
        if output_id not in self._declared_outputs:
            self._declared_outputs.add(output_id)
            yield ProtocolEnvelope(message_type="realtime.output_started", payload=common)
        yield ProtocolEnvelope(message_type="realtime.audio", payload={**common, "pcm_b64": base64.b64encode(pcm).decode("ascii")})

    def _needs_heard_proof(self, event) -> bool:
        """Les mots et l'audio audibles du modèle ne sont rapportés à Core / Symphonia (`voice_output`) que JOUÉS (`_commit_heard`)."""

        payload = event.payload
        return ((isinstance(payload, AssistantTranscriptDelta) and bool(payload.delta.strip()))
                or (isinstance(payload, AssistantAudioChunk) and not is_silent_pcm16(payload.audio.pcm)))

    def _commit_heard(self, event) -> None:
        """Cet évènement du modèle est réellement joué : Core, Symphonia (Speech) et la trace d'échange peuvent le compter."""

        if isinstance(event.payload, AssistantTranscriptDelta):
            self.exchanges.heard(event.payload.delta)
            self._recent_heard = (self._recent_heard + event.payload.delta)[-2000:]
            for entry in self._speech_open.values():
                entry[1].append(event.payload.delta)
        elif isinstance(event.payload, AssistantAudioChunk):
            for entry in self._speech_open.values():
                entry[2] += len(event.payload.audio.pcm) / 48.0  # ms joués (PCM16 mono 24 kHz)
        if self._dispatcher is not None:
            self._dispatcher.observe(event)

    def note_speech_finished(self, output_id: str, *, completed: bool) -> None:
        """L'ordonnanceur a conclu cette parole : le registre de Core reçoit tout de suite le texte joué (`confirmed`, `COMPLETE`)."""

        entry = self._speech_open.pop(str(output_id), None)
        if entry is None or self._dispatcher is None or not completed:
            return
        correlation, heard, played_ms = entry
        text = " ".join("".join(heard).split())
        if not text or played_ms <= 0:
            return
        self._dispatcher.local(AssistantPlaybackEvidence(VoicePlaybackStatus.COMPLETE, played_ms, confirmed_text=text[:4000]), correlation)

    def _lift_latch(self, output_id: object) -> bool:
        """Le verrou de lecture ne couvre que la queue de la sortie coupée : la réponse au tour SUIVANT de la personne se joue."""

        if not self._playback_suppressed or not self._words_since_latch or output_id is None:
            return False
        if str(output_id) in self._latched_outputs:
            return False
        self._playback_suppressed = False
        dropped, self._dropped_while_suppressed = self._dropped_while_suppressed, 0
        self._resume_after = self._latch_sequence = None
        self._trace_playback("voice.live.playback_resumed", "Live playback resumed: the reply to the person's next turn", {
            "dropped_chunks": dropped, "reason": "next_turn_reply", "output_id": str(output_id)})
        return True

    def _floor_flush(self):
        """Rendre les retenues décidées (jetées si la personne a repris la parole, sinon jouées du début) et les reprises de phrases."""

        yield from self._drain_replay()
        yield from self._floor_decide()
        yield from self._drain_replay()

    def _drain_replay(self):
        if self._replay_envelopes:
            ready, self._replay_envelopes = self._replay_envelopes, []
            yield from ready

    def _floor_decide(self):
        if not self.floor_guard_enabled or not self._held_outputs:
            return
        decided = self._floor.poll()
        if self._held_outputs and any(self._floor.is_held(key) for key in self._held_outputs):
            self._arm_floor_timer()  # une retenue reste ouverte : la personne a parlé entre-temps, nouveau reste à attendre
        for output_id, verdict in decided:
            items = self._held_outputs.pop(output_id, [])
            held_events = self._held_events.pop(output_id, [])
            if verdict == "defer":
                for kind, first, _second in items:
                    if kind == "env":
                        self._defer_unsaid(output_id, str((first.payload or {}).get("text") or ""), "person_resumed_during_hold")
                continue
            if verdict != "release":
                continue
            carry_on = (self._utterances is not None and self._has_cut_audio()
                        and is_carry_on(self._utterances.pending_text()))
            if carry_on:
                # « Non rien, continue » : la réponse du fournisseur (« Ah ok ») n'a pas d'objet ; la voix coupée reprend sa phrase.
                self._utterances.voice_started(suppressed=False)
                self._floor.mute(output_id, "carry_on")
                self._note_reply_outputs.add(str(output_id))
                continue
            if self._playback_suppressed and not self._lift_latch(output_id):
                continue
            if self._utterances is not None:
                # La réponse retenue commence maintenant, `FLOOR_HOLD_S` après le dernier mot : c'est la fin du tour de la personne.
                self._utterances.voice_started(suppressed=False)
            for kind, first, second in items:
                if kind == "env":
                    yield first
                else:
                    yield from self._audio_envelopes(first, output_id, second)
            for held in held_events:
                self._commit_heard(held)

    def _legacy_events(self, event):
        payload, correlation = event.payload, event.correlation
        output_id = str(correlation.output_id) if correlation.output_id else None
        common = {"output_id": output_id, "response_id": None, "item_id": None,
                  "speech_id": correlation.speech_id}
        if isinstance(payload, AssistantAudioChunk):
            if output_id is not None and not is_silent_pcm16(payload.audio.pcm):
                self._log_audio(output_id, payload.audio.pcm)
            if output_id in self._replay_alias:
                # La suite d'une sortie coupée puis reprise (`_replay_cut_output`) arrive sous le nouvel identifiant.
                output_id = self._replay_alias[output_id]
                common["output_id"] = output_id
            elif self.playback_suppressed and not self._try_resume(event) and not self._lift_latch(output_id):
                self._dropped_while_suppressed += 1
                return  # Canonical received evidence remains, never playback.
            if is_silent_pcm16(payload.audio.pcm):
                # Le silence que GPT-Live diffuse entre deux paroles n'est pas
                # une parole. Remis au bridge, chaque bloc rallumait « JARVIS
                # parle » et la file de lecture ne se vidait jamais : l'orbe
                # restait orange du réveil à la fin de la session, et la fin de
                # parole (quiescence locale) ne pouvait pas survenir. L'audio
                # reçu reste observé ci-dessus (`_observe`) ; il n'est
                # simplement ni joué ni annoncé. Le haut-parleur ne perd rien :
                # sans bloc à jouer il se tait, ce que ces zéros disaient.
                return
            if self.floor_guard_enabled:
                verdict = self._floor.admit(output_id, len(payload.audio.pcm))
                if verdict == DEFER:
                    return  # La personne a la parole : rien n'est joué maintenant ; le texte est gardé (transcript, `_defer_unsaid`).
                if verdict == HOLD:
                    # Retenue : l'audio attend, du début, que `FLOOR_HOLD_S` passe sans nouveau mot (`_floor_flush`).
                    self._held_outputs.setdefault(output_id, []).append(("audio", common, payload.audio.pcm))
                    self._held_events.setdefault(output_id, []).append(event)
                    self._arm_floor_timer()
                    return
            yield from self._audio_envelopes(common, output_id, payload.audio.pcm)
            if self.floor_guard_enabled:
                self._commit_heard(event)
        elif isinstance(payload, AssistantTranscriptDelta):
            envelope = ProtocolEnvelope(message_type="realtime.assistant_transcript_delta",
                                        payload={**common, "text": payload.delta})
            if self.floor_guard_enabled and payload.delta.strip():
                # Les mots d'une réponse sont, comme son audio, le début d'une réponse : retenus tant que la personne parle, jetés
                # avec elle (ni légendés, ni pris pour l'écho), rendus à la fin de la retenue.
                if self._playback_suppressed and not self._lift_latch(output_id):
                    return  # la queue d'une sortie coupée : ni dite, ni légendée, ni rapportée comme dite
                verdict = self._floor.admit(output_id, 0)
                if verdict == DEFER:
                    self._defer_unsaid(output_id, payload.delta, "person_spoke")
                    return
                if verdict == HOLD:
                    self._held_outputs.setdefault(output_id, []).append(("env", envelope, None))
                    self._held_events.setdefault(output_id, []).append(event)
                    self._arm_floor_timer()
                    return
            yield envelope
            if self.floor_guard_enabled and payload.delta.strip():
                self._commit_heard(event)
        elif isinstance(payload, UserTranscriptDelta):
            yield ProtocolEnvelope(message_type="realtime.transcript_delta",
                                   payload={"text": payload.delta, "item_id": None})
        elif isinstance(payload, VoiceDelegationRequested) and self.converse_only:
            return  # Maestro : la voix ne délègue jamais ; une délégation du fournisseur ne fait rien (ni orbe violet)
        elif isinstance(payload, VoiceDelegationRequested):
            # Le fournisseur confie un vrai travail au client : le cerveau s'y
            # met. C'est le seul signal de finalité exploitable du fil Live, et
            # donc la seule chose qui puisse annoncer la réflexion à l'écran.
            # Le vocabulaire legacy porte ce fait par `realtime.transcript` et
            # `realtime.input_committed`, qu'un fil Live n'émet jamais : sans
            # cette traduction, l'orbe ne passe jamais au violet en duplex.
            yield ProtocolEnvelope(message_type="realtime.brain_pending",
                                   payload={**common, "pending": True})
        elif isinstance(payload, VoiceFrontendFailed):
            yield ProtocolEnvelope(message_type="realtime.error", payload={"error": {
                "code": payload.error.code.value, "message": payload.error.safe_message or payload.error.code.value}})

    async def events(self):
        self._reading = True
        self._reader_ended.clear()
        try:
            if self.floor_guard_enabled:
                # S16b : fermer le générateur interne quoi qu'il arrive (annulation du lecteur comprise). Sans `aclose`, l'annulation
                # du pont laissait la lecture `__anext__` du fournisseur en vol : `frontend.events()` restait pris, `_reading` retombait
                # à faux, et `_close` relisait `frontend.events()` -> « VoiceFrontend events are single-consumer » (ARRÊTER, 16:45:34,
                # processus Voix mort, code 2). Un seul lecteur des évènements du fournisseur pendant toute la vie de la séance.
                inner = self._events_with_floor()
                try:
                    async for converted in inner:
                        yield converted
                finally:
                    await inner.aclose()
                return
            quiet = 0
            async for event in self.frontend.events():
                self._observe(event)
                converted_any = False
                for converted in self._legacy_events(event):
                    converted_any = True
                    yield converted
                # Un arriéré du fournisseur (séance liée pendant que la Voix se
                # connecte encore) se vide d'un trait : le silence et l'usage ne
                # rendent rien au consommateur, donc rien ne suspend la boucle.
                # On cède la main de temps en temps pour que le transport des
                # preuves, le battement du bail et le reste tournent pendant ce
                # vidage (2026-12-12, rafale à l'ouverture de l'accueil).
                quiet = 0 if converted_any else quiet + 1
                if quiet >= READER_YIELD_EVERY:
                    quiet = 0
                    await asyncio.sleep(0)
        finally:
            self._reading = False
            self._reader_ended.set()

    async def _events_with_floor(self):
        """Les évènements du fournisseur ET le réveil de la garde de parole (Slice 13).

        Une réponse retenue part quand `FLOOR_HOLD_S` passe sans nouveau mot, même si le fournisseur n'envoie plus rien (une
        courte réponse peut finir de s'écouler pendant la retenue) : un minuteur (`_arm_floor_timer`) lève `_floor_wake`."""

        iterator = self.frontend.events().__aiter__()
        pending = wake = None
        quiet = 0
        try:
            while True:
                pending = pending or asyncio.ensure_future(iterator.__anext__())
                wake = wake or asyncio.ensure_future(self._floor_wake.wait())
                done, _ = await asyncio.wait({pending, wake}, return_when=asyncio.FIRST_COMPLETED)
                if wake in done:
                    wake = None
                    self._floor_wake.clear()
                    for converted in self._floor_flush():
                        yield converted
                if pending in done:
                    task, pending = pending, None
                    try:
                        event = task.result()
                    except StopAsyncIteration:
                        return
                    self._observe(event)
                    converted_any = False
                    for converted in self._legacy_events(event):
                        converted_any = True
                        yield converted
                    for converted in self._floor_flush():
                        converted_any = True
                        yield converted
                    quiet = 0 if converted_any else quiet + 1
                    if quiet >= READER_YIELD_EVERY:
                        quiet = 0
                        await asyncio.sleep(0)
        finally:
            # Libérer le fournisseur AVANT de dire que le lecteur a fini : la lecture `__anext__` en vol est annulée et attendue, puis
            # `frontend.events()` fermé (son `_reader_active` retombe). L'annulation du pont ne doit pas interrompre ce nettoyage
            # (`shield`), et `_close` l'attend (`_reader_cleanup`) avant de relire quoi que ce soit.
            async def release() -> None:
                tasks = [t for t in (pending, wake) if t is not None]
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                try:
                    await iterator.aclose()
                except BaseException:  # noqa: BLE001 - argued: releasing the provider reader never raises into the stop
                    pass

            self._reader_cleanup = asyncio.ensure_future(release())
            await asyncio.shield(self._reader_cleanup)

    def _arm_floor_timer(self) -> None:
        """Réveiller `events` quand la retenue la plus ancienne peut être décidée (reste du délai, puis une marge)."""

        if self._closed:
            return
        age = self._floor.person_age_s()
        delay = max(0.0, self._floor.hold_s - (age or 0.0)) + 0.01
        if self._floor_timer is not None:
            self._floor_timer.cancel()
        if self._cut_timer is not None:
            self._cut_timer.cancel()
        try:
            self._floor_timer = asyncio.get_running_loop().call_later(delay, self._floor_wake.set)
        except RuntimeError:
            self._floor_timer = None

    async def stop(self, reason: VoiceStopReason = VoiceStopReason.USER) -> VoiceOperationResult:
        if self._close_task is None:
            self._close_task = asyncio.create_task(self._close(reason), name="jarvis-live-session-close")
        return await asyncio.shield(self._close_task)

    async def close(self, reason: VoiceStopReason = VoiceStopReason.USER) -> VoiceOperationResult:
        return await self.stop(reason)

    async def _close(self, reason: VoiceStopReason) -> VoiceOperationResult:
        if self._closed:
            return self.stop_result
        if self._floor_timer is not None:
            self._floor_timer.cancel()
        if self._promise_task is not None:
            self._promise_task.cancel()
        if self._long_turn_task is not None:
            self._long_turn_task.cancel()
        if self._utterances is not None:
            await self._utterances.close()  # ce que la personne vient de dire part avant la fermeture (`session_closed`)
        if self._delegations is not None:
            await self._delegations.close()
        if self._lifecycle_owner is not None:
            persistence = self._lifecycle_owner.request_stop(reason.value)
            try:
                await asyncio.wait_for(asyncio.shield(persistence), timeout=.05)
            except BaseException:
                # The owned Core mutation continues. Storage latency/failure
                # never suppresses the urgent provider close.
                pass
        self.stop_result = await self.frontend.stop(reason, operation=self._operation())
        if (self._lifecycle_owner is not None
                and self.stop_result.status is not VoiceOperationStatus.COMPLETED):
            uncertain = self._lifecycle_owner.request_unknown(
                f"{reason.value}_close_unconfirmed",
            )
            try:
                await asyncio.wait_for(asyncio.shield(uncertain), timeout=.05)
            except BaseException:
                pass
        if self._reading:
            try:
                await asyncio.wait_for(self._reader_ended.wait(), 2)
            except TimeoutError:
                pass
        cleanup = self._reader_cleanup
        if cleanup is not None and not cleanup.done():
            try:
                await asyncio.wait_for(asyncio.shield(cleanup), 2)
            except BaseException:  # noqa: BLE001 - argued: waiting for the reader's release never fails a stop
                pass
        if not self._reading:
            # Bridge cancellation may release the subscription before stop.
            # Drain canonical lifecycle/failure evidence without playing audio.
            try:
                async for event in self.frontend.events():
                    self._observe(event)
            except RuntimeError as exc:  # noqa: BLE001 - argued: draining is evidence only, a stop never fails on it (single-consumer)
                self._trace_playback("voice.live.drain_skipped", "Provider events still owned by another reader at close", {
                    "exception_type": type(exc).__name__})
        self.exchanges.close("session_closed")
        if self._dispatcher is not None:
            await self._close_evidence()
        if self._lifecycle_owner is not None:
            await self._lifecycle_owner.close()
        self._closed = True
        return self.stop_result

    async def _close_evidence(self) -> None:
        """Clore le transport des preuves sans jamais faire échouer la fermeture.

        Le fournisseur est déjà fermé ici. Une preuve qui n'a pas pu partir
        (transport tombé, Core lent) ne doit pas remonter par `stop()` : elle
        tuait le processus Voix (code 2, 2026-12-10 et 2026-12-12), et la Voix
        relancée butait ensuite sur la séance restée ouverte. Même recours que
        la façade Realtime : la réconciliation de contrôle solde la séance dans
        le registre de Core ; si elle échoue aussi, Core la soldera à la
        liaison suivante, puisque son cycle de vie Live la sait arrêtée.
        """

        try:
            await self._dispatcher.close()
            return
        except Exception as exc:  # noqa: BLE001 - argued: evidence never fails a provider close
            close_error = exc
        try:
            await self._dispatcher.reconcile_closed()
            outcome = "reconciled"
        except Exception as exc:  # noqa: BLE001 - argued: Core settles the ledger at the next bind
            outcome = f"pending:{type(exc).__name__}"
        self._trace_playback("voice.live.evidence_close", "Voice evidence closed after a transport failure", {
            "code": "voice_evidence_close_degraded", "exception_type": type(close_error).__name__,
            "outcome": outcome, "dropped": self._dispatcher.dropped})
