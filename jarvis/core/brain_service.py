from __future__ import annotations

import asyncio
import inspect
from collections import OrderedDict
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import time
from typing import Any

from jarvis.core.latency import (
    FIRST_PUBLIC_PROGRESS as LATENCY_FIRST_PUBLIC_PROGRESS,
    WORK_COMPLETED as LATENCY_WORK_COMPLETED,
    LatencyTracker,
)
from jarvis.core.v2_services import (
    BRAIN_WORK_PROGRESS,
    ConversationService,
    CoreEventBus,
    NullDiagnosticSink,
)
from jarvis.domain.v2 import (
    BRAIN_NOT_ADDRESSED_ANSWER,
    DEFAULT_TRANSIENT_SPEECH_TTL_S,
    SPEECH_DELIVERY_PARTIAL,
    AddressingDecision,
    BrainEvent,
    BrainEventKind,
    BrainIntentRevision,
    BrainRunStatus,
    BrainTurnAcceptance,
    BrainTurnInput,
    BrainTurnResult,
    BrainTurnSource,
    BrainWorkingState,
    ProtocolEnvelope,
    SpeechKind,
    SpeechPriority,
    SpeechProvenance,
    SpeechRequest,
    TurnKind,
    TurnSetAside,
    utc_now,
)
from jarvis.core.brain_context import BrainContextBuilder
from jarvis.core.brain_outcomes import BrainOutcomeService, stable_identity
from jarvis.core.conversation_event_emitter import (
    PRODUCER_BRAIN_SERVICE,
    NullConversationEventEmitter,
    journal_ref,
    journal_trace,
    safe_error_class,
)
from jarvis.domain.conversation_events import ConversationEventType
from jarvis.core.ui_intents import UiIntentRefused, UiIntentRegistry
from jarvis.core.voice_admission import VoiceTurnAdmissionService
from jarvis.domain.brain_notice import NoticeTyping
from jarvis.domain.speech_bridge import parse_direct_answer_work_id
from jarvis.domain.speech_presentation import (
    OutcomeKind, OutcomeStatus, SpeechDependency, presentation_chunk_ids, semantic_text_spans, single_output_spans,
    speech_id,
)
from jarvis.domain.brain_context import (
    MAX_BRAIN_INTERRUPTIONS, MAX_BRAIN_PENDING_REPLIES, MAX_BRAIN_PREFAB_EVENTS,
    BrainBoardContext, BrainContext, BrainMemoryContext, BrainPendingReply, BrainPrefabEvent, BrainSessionContext, BrainSpeechInterruption,
    WorkAttention,
)
from jarvis.domain.ui_intent import UiIntentDraft
from jarvis.domain.work_attention_prompt import WORK_ATTENTION_WAKE_PROMPT
from jarvis.ports.v2 import BrainBackend, ConversationEventRecorder, DiagnosticSink, WorkCanceller, supports_brain_context
from jarvis.core.speech_authority import SpeechAuthority
from jarvis.domain.workspace_board import BoardError, BoardErrorCode

# Types d'événements publiés sur `CoreEventBus`. Les charges utiles suivent
# `docs/handoff-realtime-brain/docs/05-event-contracts.md` ; les clés que le
# contrat définit mais dont aucune source n'existe encore (`job_id`, `phase`,
# `fraction`, `result_ref`) sont publiées à `null` plutôt qu'omises, pour que le
# consommateur n'ait pas à distinguer « absent » de « inconnu ».
BRAIN_TURN_ACCEPTED = "brain.turn.accepted"
BRAIN_STATE_UPDATED = "brain.state.updated"
BRAIN_SPEECH_REQUESTED = "brain.speech.requested"
BRAIN_WORK_STARTED = "brain.work.started"
BRAIN_WORK_COMPLETED = "brain.work.completed"
BRAIN_WORK_FAILED = "brain.work.failed"
BRAIN_INTENT_REVISED = "brain.intent.revised"
# Revalidation de la présentation (Décision 48, `docs/conversation-events.md`,
# « Presentation revalidation ») : formulations d'intentions passées remises à
# un tour du cerveau, puis verdict par `speech_id` à la fin d'un tour réussi.
BRAIN_PRESENTATION_HANDED = "brain.presentation.handed"
BRAIN_PRESENTATION_VERDICT = "brain.presentation.verdict"
VERDICT_REVALIDATED = "revalidated_as"
VERDICT_NOT_REVALIDATED = "not_revalidated"
# Interruption unifiée (Slice 05, `docs/conversation-events.md`, « Unified
# interruption ») : un tour `uncertain` dont la tâche se termine sans que le
# cerveau l'ait pris (récusation `[pas-pour-moi]`, réponse vide, échec,
# annulation). Publié une fois par tour ; la promotion, elle, se lit dans
# `brain.intent.revised`. La voix y lit « ce n'était pas pour Jarvis ».
BRAIN_TURN_UNPROMOTED = "brain.turn.unpromoted"
BRAIN_TURN_UNPROMOTED_KIND = "core.brain.turn_unpromoted"

# Canaux de diagnostic (Décision 27 : l'observabilité passe par un
# `DiagnosticSink`, que le composition root branche sur `RuntimeJournal`).
BRAIN_TURN_FAILED_KIND = "core.brain.turn_failed"
#: Décision Humain D8 : le backend a mis un tour incertain de côté sans le lire
#: (`TurnSetAside`). Consigné `brain.turn.set_aside` pour que le Chat montre la
#: phrase ; jamais dit. Identifiants et code seulement, jamais les mots.
BRAIN_TURN_SET_ASIDE_KIND = "core.brain.turn_set_aside"
BRAIN_TURN_CANCELLED_KIND = "core.brain.turn_cancelled"
#: L'utilisateur a repris la parole pendant que le cerveau réfléchissait, et la
#: surface a demandé l'abandon de la réponse en vol (barge-in en réflexion).
BRAIN_TURN_ABANDONED_KIND = "core.brain.turn_abandoned"
#: Un tour adressé en PRESENTATION part avec son contexte de séance (Slice 05,
#: P4). Une taille et des identifiants, jamais la parole qu'il porte.
BRAIN_PRESENTATION_CONTEXT_KIND = "core.brain.presentation_context"
BRAIN_BACKEND_CONTRACT_KIND = "core.brain.backend_contract_violation"
BRAIN_WORK_CANCELLED_KIND = "core.brain.work_cancelled"
BRAIN_WORK_CANCEL_FAILED_KIND = "core.brain.work_cancel_failed"
BRAIN_SPEECH_DROPPED_KIND = "core.brain.speech_dropped"
# Disponibilité du cerveau : un tour qui dépasse son budget fait attendre
# l'utilisateur (et les tours suivants). `turn_slow` part au franchissement,
# `turn_over_budget` à la fin, avec la durée réelle.
BRAIN_TURN_SLOW_KIND = "core.brain.turn_slow"
BRAIN_TURN_OVER_BUDGET_KIND = "core.brain.turn_over_budget"
BRAIN_REPLIES_SUPERSEDED_KIND = "core.brain.replies_superseded"
# Réponses écrites, pas encore dites, remises au cerveau pour qu'il en juge.
BRAIN_REPLIES_PENDING_KIND = "core.brain.replies_pending"
BRAIN_NOTICE_RELAYED_KIND = "core.brain.notice_relayed"
BRAIN_PRESENTATION_VERDICT_KIND = "core.brain.presentation_verdict"
#: Une formulation suivie dont le registre vocal prouve qu'elle a été dispatchée :
#: elle n'est plus à juger, elle a été (ou est) dite.
BRAIN_PRESENTATION_DELIVERED_KIND = "core.brain.presentation_delivered"
BRAIN_PRESENTATION_UNTRACKED_KIND = "core.brain.presentation_untracked"
BRAIN_REVALIDATION_IGNORED_KIND = "core.brain.revalidation_ignored"
#: Formulations suivies par conversation (au-delà, la plus ancienne est oubliée, tracée).
MAX_TRACKED_PRESENTATIONS = 32
BRAIN_NOTICE_DROPPED_KIND = "core.brain.notice_dropped"
#: Contexte discret de Speech (maestro-brains-v1, Slice 03) remis à Voice par `brain.context.requested` (jamais une
#: parole) ; `…_dropped` quand Core n'a pas pu le publier.
BRAIN_CONTEXT_RELAYED_KIND = "core.brain.context_relayed"
BRAIN_CONTEXT_DROPPED_KIND = "core.brain.context_dropped"
#: Le message Core → Voice d'un contexte discret (même valeur que `jarvis.domain.speech_bridge.BRAIN_CONTEXT_REQUESTED`).
BRAIN_CONTEXT_REQUESTED = "brain.context.requested"
@dataclass(frozen=True, slots=True)
class _SpeechEmission:
    """Issue de `_emit_speech` : publiée (et son évènement), ou la raison du refus."""

    published: bool
    event_id: str | None
    reason: str | None


#: Lecture des relais (`next_notices`) en échec dans la boucle de Core (`v2_app`).
BRAIN_NOTICE_POLL_FAILED_KIND = "core.brain.notice_poll_failed"
BRAIN_BACKEND_TASK_STARTED_KIND = "core.brain.backend_task_started"
BRAIN_BACKEND_TASK_RESULT_KIND = "core.brain.backend_task_result"
BRAIN_WOKEN_KIND = "core.brain.woken_by_work"
BRAIN_WAKE_SKIPPED_KIND = "core.brain.wake_skipped"
#: Porte de parole des Boards (handoff board-session, Slice 04b) : une parole,
#: un relais, une sélection ou un réveil d'une conversation qui n'a pas la
#: parole est retenu, jamais publié. Le résultat reste durable (issue retenue).
BRAIN_SPEECH_WITHHELD_KIND = "core.brain.speech_withheld_inactive_board"
#: Raison `_SpeechEmission.reason` d'une parole retenue par cette porte.
SPEECH_WITHHELD_INACTIVE_BOARD = "inactive_board"
#: Disposition de sortie par corrélation (handoff jarvis-unified-chat-and-board-drop,
#: `docs/chat.md` › *Text disposition*) : un tour écrit au Chat ne produit aucune
#: parole. Son issue est retenue (`brain.message.published`), jamais demandée à la voix.
BRAIN_SPEECH_WITHHELD_TEXT_CHANNEL_KIND = "core.brain.speech_withheld_text_channel"
SPEECH_WITHHELD_TEXT_CHANNEL = "text_channel"
#: Corrélations dont le canal est connu en mémoire ; au-delà, relu du tour durable.
MAX_KNOWN_TURN_CHANNELS = 1024

#: Budget d'un tour cerveau, en secondes : au-delà, la conversation attend.
DEFAULT_TURN_BUDGET_S = 8.0

# Mesures 5 et 6 des six de `docs/04-testing-and-quality.md`. Elles se joignent
# par `work_id`, l'identifiant que le cerveau a lui-même nommé, et ne portent ni
# libellé public ni résumé : une latence n'a pas besoin de savoir ce qui a été
# fait, seulement combien de temps cela a pris.
BRAIN_FIRST_PROGRESS_LATENCY_KIND = "core.brain.latency.first_public_progress"
BRAIN_WORK_COMPLETED_LATENCY_KIND = "core.brain.latency.work_completed"

NO_BACKEND_ERROR = "brain_backend_not_configured"


@dataclass(slots=True)
class _TrackedPresentation:
    """Une formulation durable publiée, que Core suit jusqu'à son sort (Décision 48).

    `handed_to` : la corrélation du tour qui la juge en ce moment, ou None. Elle
    ne quitte le suivi que par un verdict, une preuve de dispatch (registre
    vocal) ou l'éviction bornée — jamais parce qu'un tour a échoué.
    """

    speech_id: str
    correlation_id: str
    work_id: str | None
    kind: str
    text: str
    intent_epoch: int
    seq: int
    chunk_ids: frozenset[str]
    handed_to: str | None = None
    supersedes_key: str | None = None


@dataclass(frozen=True, slots=True)
class _SpeechGate:
    """Résultat de la première porte de parole (`BrainOrchestrator._speech_gate`).

    `withheld` : retenue dès la première porte. `bound` : la conversation est
    celle d'un Board — la seconde porte (`_late_withheld`, synchrone, juste
    avant la publication) la re-vérifie. Une conversation sans Board, ou Core
    sans autorité posée, n'est jamais re-vérifiée (`_UNGATED`).
    """

    withheld: bool
    bound: bool
    board_id: str | None = None


_UNGATED = _SpeechGate(withheld=False, bound=False)


def _stable_error_class(value: str | None) -> str:
    """Réduire une erreur backend à un jeton court et stable.

    Un `error_class` sert à classer une panne, pas à la raconter :
    `docs/05-event-contracts.md` interdit d'y déverser une trace brute. Le
    détail complet part au journal de diagnostic, jamais sur le bus.
    """

    first_line = (value or "").strip().splitlines()
    token = first_line[0].strip() if first_line else ""
    return token[:120] or "brain_backend_error"


class NullBrainBackend:
    """Backend cerveau inerte, utilisé quand aucun modèle fort n'est injecté.

    Objet nul défini dans le cœur (Décision 28) : ce n'est pas un adaptateur
    fournisseur, donc sa place ici ne contourne pas le gate d'architecture.

    Il rend délibérément un échec plutôt qu'un succès vide : un tour « terminé »
    sans qu'aucun cerveau ne l'ait traité laisserait croire à l'appelant que la
    demande a été prise en charge. Le mode headless doit être visible, pas
    silencieux.
    """

    async def run_turn(self, turn: BrainTurnInput, state: BrainWorkingState, emit) -> BrainTurnResult:
        return BrainTurnResult(
            correlation_id=turn.correlation_id,
            status=BrainRunStatus.FAILED,
            error=NO_BACKEND_ERROR,
        )


@dataclass(slots=True)
class _TurnEventSink:
    """`BrainEventSink` lié à un tour, remis au backend le temps de son exécution.

    Le backend ne connaît jamais `CoreEventBus` (spec section 3) : il alimente
    ce puits, et l'orchestrateur seul traduit en `ProtocolEnvelope`. Le puits
    est confiné à la tâche du tour, donc sans concurrence interne ; les
    transitions d'état qu'il déclenche sont sérialisées par le verrou de
    l'orchestrateur.
    """

    orchestrator: BrainOrchestrator
    turn: BrainTurnInput

    async def emit(self, event: BrainEvent) -> None:
        if event.correlation_id != self.turn.correlation_id:
            raise ValueError("brain event correlation_id must match the running turn")
        if event.conversation_id != self.turn.conversation_id:
            raise ValueError("brain event conversation_id must match the running turn")
        await self.orchestrator._dispatch_backend_event(event)


class BrainOrchestrator:
    """Cerveau autoritaire de Jarvis, possédé par Core (Décisions 01 et 03).

    Propriété
    ---------
    - L'orchestrateur possède l'état de travail public de chaque conversation
      et est le seul à en produire les révisions. Le backend décrit ce qu'il
      observe, il ne transitionne rien.
    - L'orchestrateur possède les tâches asyncio d'exécution du backend : une
      tâche par `correlation_id`, indexée dans `_tasks`. `BrainBackend` n'expose
      volontairement pas de `cancel()` ; l'annulation passe par l'annulation de
      la tâche, donc par un `CancelledError` levé dans `run_turn`.
    - Un seul cerveau, pas de pool ni d'ordonnanceur multi-agents (Décision 03).
    - L'orchestrateur possède la **révision d'intention** : lui seul publie
      `brain.intent.revised`, et lui seul décide du sort du travail en cours.
      La règle est la rétention : un nouveau tour utilisateur, fût-il une
      interruption, garde tout ce qui tourne. Retirer du travail exige une
      décision explicite du cerveau désignant un `work_id`
      (`BrainEventKind.SUPERSEDED` ou `CANCELLED`) ; ni la surface vocale ni
      l'ordonnanceur de parole n'en ont le droit (spec section 9).
    - Corollaire de la Décision 44 : un tour dont la surface n'était pas sûre
      qu'il lui était adressé n'écrit pas l'intention en arrivant. Il est
      persisté et dépêché, mais l'état public reste celui d'avant jusqu'à ce que
      le cerveau montre qu'il le prend. Décider qu'un propos est une demande est
      une décision d'intention, et l'intention appartient au cerveau.

    Concurrence
    -----------
    - `submit()` rend une `BrainTurnAcceptance` sans jamais attendre le backend
      (spec section 4) : la persistance et la publication sont synchrones, le
      travail fort est différé dans une tâche.
    - `_lock` sérialise le triptyque indissociable « déduplication → persistance
      → révision d'état », de sorte que deux soumissions concurrentes portant la
      même corrélation ne puissent ni doubler l'écriture ni doubler la dépêche
      (Décision 06).
    - Les événements de bus sont publiés depuis la tâche qui les provoque, donc
      dans l'ordre causal : `brain.turn.accepted` précède toujours la parole du
      tour, puisqu'il est publié avant même la création de la tâche.

    Confidentialité
    ---------------
    Rien de ce qui est publié ne sort de `BrainWorkingState.to_public_payload()`
    ou d'un texte rédigé pour l'utilisateur (Décision 12).
    """

    #: Profondeur de relecture pour la dérivation d'état après redémarrage.
    #: Assez pour couvrir plusieurs échanges, assez peu pour que la lecture
    #: reste bornée : au-delà, ce n'est plus une reprise, c'est un historique.
    REHYDRATION_TURN_LIMIT = 50

    def __init__(
        self,
        *,
        conversations: ConversationService,
        events: CoreEventBus,
        backend: BrainBackend | None = None,
        jobs: WorkCanceller | None = None,
        diagnostics: DiagnosticSink | None = None,
        transient_speech_ttl_s: float = DEFAULT_TRANSIENT_SPEECH_TTL_S,
        supersede_stale_replies: bool = False,
        turn_budget_s: float = DEFAULT_TURN_BUDGET_S,
        work_context: BrainContextBuilder | None = None,
        voice_ledger=None,
        conversation_events: ConversationEventRecorder | None = None,
        speech_authority: SpeechAuthority | None = None,
        board_of: Any = None,
        board_context: Any = None,
        session_context: Any = None,
        prefab_events: Any = None,
        prefab_events_requeue: Any = None,
        memory_context: Any = None,
        attachments_context: Any = None,
    ) -> None:
        self._conversations = conversations
        # Bloc `attachments` d'un tour écrit (handoff jarvis-unified-chat-and-board-drop, Slice 07) :
        # `turn -> BrainAttachmentsContext | None` (async), lu du registre au moment du tour
        # (`UploadService.brain_attachments`). Absent, ou tour sans pièce : le contexte est celui d'avant.
        self._attachments_context = attachments_context
        # Bloc `memory` de chaque tour (handoff jarvis-memory-intelligence-knowledge,
        # Slice 05) : `turn -> BrainMemoryContext | None` (async, ne lève pas :
        # `jarvis/core/memory_context.py`). Absent : le contexte est celui d'avant.
        self._memory_context = memory_context
        # Bloc `prefab_events` (handoff prefab-foundation, Slice 07, D-EVENTS) :
        # `() -> tuple[BrainPrefabEvent, ...]`, les `notify` pas encore remis,
        # marqués remis par la lecture même (jamais à deux tours en vol à la
        # fois). Remise au moins une fois : un tour échoué ou annulé les rend
        # par `prefab_events_requeue(seqs)` (QA S07 F4), un tour réussi les
        # garde. Absent : rien.
        self._prefab_events = prefab_events
        self._prefab_events_requeue = prefab_events_requeue
        self._prefab_in_flight: dict[str, tuple[int, ...]] = {}
        # Bloc `session_context` de chaque tour (handoff session-context-recording,
        # Slice 03) : conversation -> `BrainSessionContext` (async), le Context
        # actif de sa Session. Absent : le contexte est celui d'avant.
        self._session_context = session_context
        # Porte de parole des Boards (Slice 04b) : seule la conversation de la
        # liaison foreground parle. Absente (tests, Core d'avant les Boards) :
        # tout passe, comme avant. `board_of` (conversation -> Board, async) ne
        # sert qu'à nommer le Board d'une parole retenue.
        self._speech_authority = speech_authority
        self._board_of = board_of
        # Bloc `board` de chaque tour : conversation -> `BrainBoardContext` (async).
        self._board_context = board_context
        self._board_context_takes_request = board_context is not None and _takes_keyword(board_context, "request")
        self._events = events
        self._backend: BrainBackend = backend or NullBrainBackend()
        # Optionnel : sans executeur cable, une annulation reste une decision
        # d'etat publiee, elle n'arrete simplement aucun job.
        self._jobs = jobs
        self._diagnostics: DiagnosticSink = diagnostics or NullDiagnosticSink()
        # Conversation Event log (conversation-observability Slice 03a): enqueue
        # only, never awaited, never raises (`conversation_event_emitter.py`).
        self._conversation_events = conversation_events or NullConversationEventEmitter()
        self.outcomes = BrainOutcomeService(conversations.state, events, self._diagnostics, self._conversation_events)
        # Chronomètre des deux mesures dont Core possède les deux bornes : le
        # travail commence et se solde ici, la surface vocale n'en voit rien.
        self._latency = LatencyTracker(self._diagnostics)
        self._transient_speech_ttl_s = transient_speech_ttl_s
        self._lock = asyncio.Lock()
        self.admission = VoiceTurnAdmissionService(conversations, self.outcomes, events, self._diagnostics,
            lock=self._lock, ledger=voice_ledger, on_activated=self._note_direct_admission,
            conversation_events=self._conversation_events)
        self._states: dict[str, BrainWorkingState] = {}
        # Réponses coupées déjà signalées au cerveau, par conversation (clé de
        # sortie du registre vocal). Bornées : seule la session en cours compte.
        self._voice_ledger = voice_ledger
        self._reported_interruptions: dict[str, dict[str, None]] = {}
        self._accepted: dict[str, BrainTurnAcceptance] = {}
        # Canal d'origine par (conversation, corrélation) : True pour un tour écrit
        # au Chat (`_text_only`). Rempli par `submit`, complété par le tour durable ;
        # borné, la plus ancienne entrée sort et se relit au besoin.
        self._text_channel: OrderedDict[tuple[str, str], bool] = OrderedDict()
        self._tasks: dict[str, asyncio.Task[None]] = {}
        # Conversation de chaque tâche en vol : `cancel_turn()` refuse ainsi
        # d'abandonner le tour d'une autre conversation. Borné par `_tasks`, et
        # retiré dans le même `finally`.
        self._task_conversations: dict[str, str] = {}
        # Seul le tour qui active un travail en devient propriétaire. Un tour
        # qui décrit un travail déjà actif ne peut pas le solder en échouant.
        # Aucun lien avec l'annulation des jobs exécutés indépendamment de Core.
        self._work_owners: dict[tuple[str, str], str] = {}
        # Corrélations dont l'échec a déjà été rédigé en parole. Un tour en
        # échec publie deux `brain.work.failed` (portée travail puis portée
        # tour) et le backend peut en plus émettre sa propre parole d'erreur :
        # l'utilisateur ne doit entendre la nouvelle qu'une fois. L'entrée est
        # retirée quand la tâche du tour se solde.
        self._error_spoken: set[str] = set()
        # Travaux annules explicitement par le cerveau, par conversation. Sert a
        # trancher la course « le resultat arrive pendant la revision » : une
        # parole dont le travail vient d'etre annule n'est plus vraie, meme si
        # la tache qui l'emet n'a pas encore vu l'annulation. Borne par le
        # nombre de travaux d'une conversation.
        self._cancelled_work: dict[str, set[str]] = {}
        # Tours `uncertain` soumis mais dont le cerveau n'a pas encore montré
        # qu'il les prenait (Décision 44). Indexés par corrélation, retirés dès
        # la promotion ou à la fin de la tâche du tour : bornés par le nombre de
        # tours en vol.
        self._unconfirmed_turns: dict[str, tuple[int, BrainTurnInput]] = {}
        # L'ordre d'arrivée distingue l'intention de l'ordre des réponses async.
        # Une confirmation ancienne ne remplace pas une intention plus récente ;
        # un tour encore incertain, lui, ne bloque aucune confirmation.
        self._turn_seq = 0
        self._confirmed_turn_order: dict[str, int] = {}
        self._stopping = False
        # Retour utilisateur n° 8 : l'ancienne règle d'ancienneté (périmer en
        # bloc, à chaque nouvelle intention, la parole déjà émise). Éteinte par
        # défaut depuis le 19/09/2026 et non réactivée par la Décision 48 ; gardée
        # pour pouvoir y revenir (`JARVIS_SUPERSEDE_STALE_REPLIES=1`).
        self._supersede_stale_replies = supersede_stale_replies
        # Décision 48 : toute formulation durable publiée, par conversation puis
        # par `speech_id`, jusqu'à son sort (`_TrackedPresentation`).
        self._presentations: dict[str, OrderedDict[str, _TrackedPresentation]] = {}
        # Réémissions liées par le cerveau pendant un tour : corrélation ->
        # {ancien speech_id -> nouveau}. Vidé avec la tâche du tour.
        self._revalidations: dict[str, dict[str, str]] = {}
        # Numéro d'ordre des paroles émises ; un tour incertain retient celui
        # de son arrivée (`_unconfirmed_since`), borné comme `_unconfirmed_turns`.
        self._speech_seq = 0
        self._unconfirmed_since: dict[str, int] = {}
        self._turn_budget_s = turn_budget_s
        # Conversation du dernier tour reçu : c'est là que va un relais
        # spontané du cerveau, qu'aucun tour n'attend (`announce_notice`).
        self._last_conversation_id: str | None = None
        # Intentions d'interface de Jarvis (Tool Brain S4) : bornées, en mémoire, lues par le Tool Brain.
        self.ui_intents = UiIntentRegistry(clock=utc_now)
        #: Dernier tour de l'utilisateur (hors tours ouverts par Core) : l'accusé d'un rappel d'agenda.
        self._last_user_turn_at: datetime | None = None
        # Travail en cours lu dans l'état de travail Core à chaque tour (tâche
        # 12 du handoff work-state), remis aux seuls backends qui savent le
        # recevoir (`supports_brain_context`).
        self._work_context = work_context

    # -- lecture ------------------------------------------------------------

    @property
    def backend(self) -> BrainBackend:
        return self._backend

    @property
    def active_turn_count(self) -> int:
        """Nombre de tours dont la tâche backend est encore en vol."""

        return len(self._tasks)

    async def speech_context(self, conversation_id: str) -> dict:
        return await self.outcomes.context(conversation_id)

    async def select_outcome(self, conversation_id: str, outcome_id: str, selection_id: str) -> dict:
        """An explicit presentation choice; never restarts its backend work."""
        speech_id(selection_id, "selection_id")
        if self._stopping:
            raise RuntimeError("brain orchestrator is stopping")
        gate = await self._speech_gate(conversation_id, origin="outcome_selection")
        if gate.withheld:
            raise self._not_foreground(conversation_id)
        async with self._lock:
            outcome = await self.outcomes.get(conversation_id, outcome_id)
            existing = await self.outcomes.repository.get_brain_selection(conversation_id, selection_id)
            if existing is not None:
                if existing.outcome_id != outcome_id:
                    raise ValueError("selection identity conflicts with existing outcome")
                return {"schema_version": 1, "outcome_id": outcome_id, "speech": existing.to_payload(), "duplicate": True}
            context = await self.outcomes.context(conversation_id)
            current = await self.outcomes.repository.get_current_brain_source(conversation_id)
            if current is None or not context["source_complete"]:
                raise ValueError("no complete current source for outcome presentation")
            # Choosing an available old result creates a new speech source.
            # Its immutable outcome keeps the original turn and dependencies.
            speech = SpeechRequest(id="outcome-speech-" + stable_identity(conversation_id, selection_id),
                                   conversation_id=conversation_id, correlation_id=current.correlation_id,
                                   text=outcome.text, kind=SpeechKind.RESULT, source=current, outcome_id=outcome.id,
                                   chunks=semantic_text_spans(outcome.text))
            # Seconde porte (B1), deux fois : avant d'écrire la sélection (rien
            # d'écrit si l'autorité est partie pendant les lectures), puis sans
            # `await` jusqu'à la publication. Un refus après l'écriture garde la
            # sélection durable ; elle n'est simplement pas dite.
            if self._late_withheld(gate, conversation_id, origin="outcome_selection", speech_id=speech.id,
                                   correlation_id=speech.correlation_id):
                raise self._not_foreground(conversation_id)
            await self.outcomes.repository.save_brain_selection(conversation_id, selection_id, speech)
            if self._late_withheld(gate, conversation_id, origin="outcome_selection", speech_id=speech.id,
                                   correlation_id=speech.correlation_id):
                raise self._not_foreground(conversation_id)
            event_id = self._record_speech_requested(speech, trace_kind="core.brain.outcome_selected")
            await self._publish(BRAIN_SPEECH_REQUESTED, speech.to_payload(), conversation_id, speech.correlation_id)
            # Parole publiée hors `_emit_speech` : suivie ici aussi, sinon la bouche
            # la retiendrait sans que Core la remette jamais (Décision 48).
            self._track_presentation(speech)
            self._diagnostics.emit("core.brain.outcome_selected", "available outcome selected for presentation", data={
                "conversation_id": conversation_id, "outcome_id": outcome.id, "speech_id": speech.id,
                "correlation_id": speech.correlation_id, **journal_ref(event_id)})
            return {"schema_version": 1, "outcome_id": outcome_id, "speech": speech.to_payload(), "duplicate": False}

    @staticmethod
    def _not_foreground(conversation_id: str) -> BoardError:
        return BoardError(BoardErrorCode.BRAIN_NOT_FOREGROUND,
                          f"conversation {conversation_id} belongs to a board that does not hold the speech authority")

    def working_state(self, conversation_id: str) -> BrainWorkingState:
        """État public courant d'une conversation, révision 0 si jamais touchée."""

        return self._states.get(conversation_id) or BrainWorkingState(conversation_id=conversation_id)

    async def rehydrate(self, conversation_id: str) -> dict[str, Any]:
        """Rendre de quoi reprendre une conversation après un mute (Décision 33).

        `Jarvis Mute` ne réveille pas la surface pour prononcer un résultat :
        la parole périme, le travail continue dans Core. Ce que l'utilisateur
        n'a pas entendu doit donc rester **lisible**, et c'est ce que rend
        cette projection — dont `known_public_facts`, où atterrit le résumé
        public de chaque tour terminé.

        Task08 : les résultats publics sont conservés séparément dans SQLite,
        avant toute publication de parole. `available_outcomes` reste lisible
        après redémarrage ; cette projection n'affirme aucune écoute. Les faits
        utiles au cerveau peuvent donc être disponibles sans avoir été dits.
        L'intention courante utilise sa source durable, indépendante des
        révisions d'état du processus. La reprise ne rejoue aucune candidate.
        """

        state = await self._ensure_state(conversation_id)
        return {**state.to_rehydration_payload(), **await self.outcomes.context(conversation_id),
                "available_outcomes": (await self.outcomes.list(conversation_id))["outcomes"]}

    async def _ensure_state(self, conversation_id: str) -> BrainWorkingState:
        """Résoudre l'état public d'une conversation, en le dérivant s'il est froid.

        Unique couture de la reprise à froid (Décision 38) : `rehydrate()` et
        `submit()` passent tous deux par ici, donc un tour faisant autorité qui
        arrive après un redémarrage de Core repart de la **même** dérivation
        que la réhydratation, et non d'un état vide. Sans cela, le cerveau
        commençait son premier tour aveugle alors que la dérivation dont il a
        besoin existait déjà juste à côté.

        L'état dérivé est mémorisé : les révisions suivantes repartent de lui
        plutôt que d'un état vide, et le magasin n'est plus relu.

        Verrou : ni `rehydrate()` ni `_derive_state()` ne prennent `_lock`, donc
        l'appel depuis `submit()` — qui le tient — ne peut pas s'auto-bloquer.

        Coût sur le chemin d'ingress : la lecture n'a lieu qu'une fois par
        conversation et par processus (dès la première résolution, `_states`
        répond), elle est bornée par `REHYDRATION_TURN_LIMIT`, et `submit()`
        écrit déjà dans ce même magasin sous ce même verrou. Elle n'ajoute donc
        pas de classe d'attente nouvelle, et l'invariant de la Tâche 03 tient :
        l'accusé est rendu avant toute exécution du backend, qui n'est lancé
        qu'ensuite.
        """

        cached = self._states.get(conversation_id)
        if cached is not None:
            return cached
        derived = await self._derive_state(conversation_id)
        # `setdefault` : une réhydratation concurrente a pu gagner la course
        # pendant la lecture du magasin ; c'est l'état déjà publié qui fait foi.
        return self._states.setdefault(conversation_id, derived)

    async def _derive_state(self, conversation_id: str) -> BrainWorkingState:
        """Reconstruire l'état public depuis tours, sources et résultats durables.

        Rien n'est inventé : l'intention vient d'un tour utilisateur marqué
        `authoritative`, les faits publics des tours assistants dont la
        provenance est `brain.speech` et le genre `result`. Les questions
        retenues sont celles posées **après** le dernier tour utilisateur ;
        au-delà, l'utilisateur a déjà repris la main.

        La révision repart de 0 : les numéros ne sont monotones que dans la
        vie d'un processus, et un consommateur qui redémarre avec Core repart
        lui aussi de zéro (Décision 31 : on ne rejoue pas, on réhydrate).

        Adressage incertain (Décision 44) : un tour marqué `uncertain` ne
        devient pas l'intention du seul fait d'être persisté — il l'est
        toujours, la Décision 06 l'exige — mais reste **en attente** jusqu'à
        trouver, plus loin dans le journal, une parole du cerveau portant sa
        corrélation. C'est la trace persistée de la même confirmation qu'en vol :
        le cerveau s'est adressé à l'utilisateur sur ce tour. Un tour récusé par
        `[pas-pour-moi]` ne produit aucune parole, donc rien ne le ressuscite.
        """

        intent = ""
        facts: list[str] = []
        questions: list[str] = []
        # Tours incertains vus mais pas encore confirmés, par corrélation. Le
        # journal est chronologique : l'arrivée du tour confirmé le plus récent
        # fait l'intention, même si une réponse plus ancienne arrive après.
        pending_uncertain: dict[str, tuple[int, str]] = {}
        confirmed_order = -1
        turns = await self._conversations.list_turns(conversation_id, limit=self.REHYDRATION_TURN_LIMIT)
        for order, turn in enumerate(turns):
            metadata = turn.metadata or {}
            if turn.kind is TurnKind.USER and metadata.get("authoritative"):
                if metadata.get("addressing") == AddressingDecision.UNCERTAIN.value:
                    pending_uncertain[turn.correlation_id] = (order, turn.content)
                    continue
                intent = turn.content
                confirmed_order = order
                # Un nouveau tour utilisateur clôt les questions ouvertes,
                # exactement comme en vol.
                questions.clear()
                pending_uncertain.clear()
                continue
            if turn.kind is not TurnKind.ASSISTANT:
                continue
            if metadata.get("provenance") != SpeechProvenance.BRAIN.value:
                continue
            speech_kind = str(metadata.get("speech_kind") or "")
            if speech_kind != SpeechKind.ERROR.value:
                confirmed = pending_uncertain.pop(turn.correlation_id, None)
                if confirmed is not None and confirmed[0] > confirmed_order:
                    # Résolu avant les filtres ci-dessous : une phrase coupée
                    # prouve quand même que le cerveau a pris ce tour, même si
                    # son contenu ne compte pas comme fait public.
                    confirmed_order, intent = confirmed
                    questions.clear()
            if metadata.get("delivery") == SPEECH_DELIVERY_PARTIAL:
                # Phrase coupee par la parole de l'utilisateur : elle est dans
                # l'historique parce que Jarvis l'a commencee, mais elle n'a pas
                # ete entendue jusqu'au bout. La compter comme un fait public
                # connu - ou comme une question posee - ferait exactement ce que
                # le critere d'acceptation 2 interdit.
                continue
            if speech_kind == SpeechKind.RESULT.value and turn.content not in facts:
                facts.append(turn.content)
            elif speech_kind == SpeechKind.QUESTION.value and turn.content not in questions:
                questions.append(turn.content)
        # Durable available results are knowledge, never evidence of hearing.
        for outcome in await self.outcomes.repository.list_brain_outcomes(conversation_id, limit=32):
            if outcome.text not in facts:
                facts.append(outcome.text)
        current_source = await self.outcomes.repository.get_current_brain_source(conversation_id)
        if current_source is not None:
            current_turn = await self.outcomes.repository.get_turn(current_source.turn_id)
            if current_turn is not None:
                intent = current_turn.content
            self._confirmed_turn_order[conversation_id] = current_source.intent_epoch
        return BrainWorkingState(
            conversation_id=conversation_id,
            current_user_intent=intent,
            known_public_facts=tuple(facts),
            unresolved_questions=tuple(questions),
        )

    def _note_direct_admission(self, turn: BrainTurnInput, source) -> None:
        """Shared lock held; update intent facts without starting backend work."""
        self._turn_seq = max(self._turn_seq, source.intent_epoch)
        self._confirmed_turn_order[turn.conversation_id] = source.intent_epoch
        self._last_conversation_id = turn.conversation_id
        if turn.source is not BrainTurnSource.SYSTEM:
            self._last_user_turn_at = datetime.now(timezone.utc)
        if turn.conversation_id in self._states:
            self._revise(turn.conversation_id, current_user_intent=turn.text, unresolved_questions=())
    # -- ingress ------------------------------------------------------------

    async def submit(self, turn: BrainTurnInput) -> BrainTurnAcceptance:
        """Accepter un tour utilisateur faisant autorité et rendre l'accusé immédiatement.

        Retourne avant toute exécution du backend. Un tour déjà accepté est
        reconnu comme doublon : il n'est ni repersisté, ni republié, ni
        redépêché, et l'accusé d'origine est rendu avec `duplicate=True`.

        Deux régimes, selon ce que la surface a cru de l'adressage (Décision 44) :

        - `addressed` : le tour devient l'intention courante sur-le-champ, comme
          il l'a toujours fait. Rien ne change pour le mode `legacy`, qui ne
          produit jamais d'autre marque.
        - `uncertain` : le tour est persisté et dépêché au cerveau, mais l'état
          public n'est **pas** révisé. Il ne le sera que si le cerveau montre
          qu'il prenait ce tour (`_promote_uncertain_turn`).

        Lève `KeyError` si la conversation est inconnue (validation avant toute
        écriture) et `RuntimeError` si l'orchestrateur est en cours d'arrêt.
        """

        if self._stopping:
            raise RuntimeError("brain orchestrator is stopping; no new turn is accepted")
        async with self._lock:
            duplicate = self._find_duplicate(turn)
            if duplicate is not None:
                return replace(duplicate, duplicate=True)

            admitted = await self.admission.persist_turn(turn)
            record = admitted.turn
            self._note_channel(turn.conversation_id, turn.correlation_id,
                               record.metadata.get("source") == BrainTurnSource.TEXT.value)
            if not await self.admission.claim_backend_dispatch(admitted):
                if record.metadata.get("addressing") != AddressingDecision.UNCERTAIN.value:
                    await self.outcomes.repository.activate_brain_source(turn.conversation_id, admitted.source)
                state = await self._ensure_state(turn.conversation_id)
                return BrainTurnAcceptance(turn_id=record.id, conversation_id=turn.conversation_id,
                                           correlation_id=turn.correlation_id, revision=state.revision, duplicate=True,
                                           provider_item_id=record.metadata.get("provider_item_id"),
                                           interrupted_speech_id=record.metadata.get("interrupted_speech_id"))
            # Le nouveau tour vaut réponse ou changement de sujet : les
            # questions restées ouvertes cessent de l'être. Le travail actif,
            # lui, n'est pas touché — c'est le cerveau qui décide de le réviser
            # ou de l'annuler (Décision 16).
            # Reprise à froid (Décision 38) : sur une conversation sans état en
            # cache — typiquement après un redémarrage de Core — l'état est
            # dérivé des tours persistés avant de réviser, sinon le cerveau
            # recevrait un état vide au premier tour faisant autorité. Résolu
            # ici, donc après `append_turn` : la conversation est validée, et
            # rien n'entre dans `_states` pour une conversation inconnue. Le
            # tour qu'on vient d'écrire est relu par la dérivation, sans
            # conséquence : sur un tour adressé, la révision ci-dessous impose
            # de toute façon cette intention et vide les questions ouvertes ; sur
            # un tour incertain, la dérivation le laisse en attente au lieu d'en
            # faire une intention (voir `_derive_state`).
            state = await self._ensure_state(turn.conversation_id)
            source = admitted.source
            self._turn_seq = max(self._turn_seq, source.intent_epoch)
            self._last_conversation_id = turn.conversation_id
            if turn.source is not BrainTurnSource.SYSTEM and turn.addressing is AddressingDecision.ADDRESSED:
                self._last_user_turn_at = datetime.now(timezone.utc)
            revision: BrainIntentRevision | None = None
            superseded: tuple[str, ...] = ()
            if turn.addressing is AddressingDecision.UNCERTAIN:
                # Moitié aval de la Décision 44. La surface ne jette plus un
                # tour douteux, elle transmet le doute : Core ne doit donc pas
                # le convertir aussitôt en vérité. Tant que le cerveau n'a pas
                # montré qu'il prenait ce tour, l'état public reste celui
                # d'avant — l'intention courante et les questions ouvertes
                # survivent. C'est exactement cet état-là que la Décision 45
                # renvoie au cerveau : une phrase captée à la télévision ne doit
                # pas devenir ce que Core lui affirme.
                self._unconfirmed_turns[turn.correlation_id] = (source.intent_epoch, turn)
                # Repère pour la promotion : seules les réponses émises avant
                # l'arrivée de ce tour pourront alors être déclarées périmées.
                self._unconfirmed_since[turn.correlation_id] = self._speech_seq
            elif (await self.outcomes.repository.activate_brain_source(turn.conversation_id, source)
                  or await self.outcomes.repository.get_current_brain_source(turn.conversation_id) == source):
                # Executing an older direct admission preserves its origin but
                # cannot make it the current intention again.
                self._confirmed_turn_order[turn.conversation_id] = source.intent_epoch
                state = self._revise(turn.conversation_id, current_user_intent=turn.text, unresolved_questions=())
                # Rétention par défaut, rendue explicite et observable : une
                # nouvelle intention utilisateur — y compris celle qui a coupé la
                # parole à Jarvis — garde tout le travail en cours. Core ne peut
                # d'ailleurs pas savoir ici ce que le cerveau va décider : seule une
                # décision explicite ultérieure retirera un travail.
                # La parole déjà émise par les tours précédents n'est pas
                # périmée d'office : la bouche retient ses formulations non
                # dites et Core les remet au cerveau quand ce tour commence
                # (`_take_pending_replies`, Décision 48). Seule l'ancienne règle
                # d'ancienneté, si on la rallume, en invalide la dépendance ici.
                superseded = await self._supersede_past_replies(turn.conversation_id, before_seq=None)
                revision = BrainIntentRevision(
                    conversation_id=turn.conversation_id,
                    revision=state.revision,
                    previous_revision=state.revision - 1,
                    superseded_work_ids=superseded,
                    retained_work_ids=tuple(work_id for work_id in state.active_work_ids if work_id not in superseded),
                )
            acceptance = BrainTurnAcceptance(
                turn_id=record.id,
                conversation_id=turn.conversation_id,
                correlation_id=turn.correlation_id,
                revision=state.revision,
                provider_item_id=turn.provider_item_id,
                interrupted_speech_id=turn.interrupted_speech_id,
            )
            self._remember(turn, acceptance)
            if not admitted.duplicate:
                # Un rejeu durable (redémarrage de Core) n'est pas une nouvelle
                # acceptation : même règle que `user.transcript.accepted`.
                self._record(ConversationEventType.BRAIN_TURN_ACCEPTED, conversation_id=turn.conversation_id,
                             source_ids=(turn.correlation_id,), occurred_at=utc_now(), turn_id=record.id,
                             correlation_id=turn.correlation_id,
                             attributes={"source": turn.source.value, "addressing": turn.addressing.value,
                                         "revision": state.revision})

            # L'accusé est dû dans tous les cas : le tour a bien été reçu et
            # persisté. Sur un tour incertain il porte la révision **courante**,
            # inchangée, et aucune révision d'intention ne le suit — en publier
            # une qui ne révise rien serait un mensonge. Répéter un numéro ne
            # désynchronise personne : `SpeechScheduler._note_revision` ne
            # s'alarme que d'un **saut** (Décision 31), et la promotion, quand
            # elle vient, reprend la suite à `revision + 1`.
            await self._publish(BRAIN_TURN_ACCEPTED, acceptance.to_payload(), turn.conversation_id, turn.correlation_id)
            if revision is not None:
                await self._publish(BRAIN_INTENT_REVISED, revision.to_payload(), turn.conversation_id, turn.correlation_id)
                await self._publish(BRAIN_STATE_UPDATED, state.to_public_payload(), turn.conversation_id, turn.correlation_id)
            self._note_superseded_replies(turn.conversation_id, turn.correlation_id, superseded)

            task = asyncio.create_task(self._run_turn(turn, state), name=f"jarvis-brain-{turn.correlation_id}")
            self._tasks[turn.correlation_id] = task
            self._task_conversations[turn.correlation_id] = turn.conversation_id
            return acceptance

    async def cancel_turn(self, conversation_id: str, correlation_id: str) -> dict[str, object]:
        """Abandonner la **réponse** d'un tour en vol, sans tuer ce qu'il a lancé.

        Seul appelant prévu : la surface vocale, quand l'utilisateur reprend la
        parole pendant que le cerveau réfléchit. Avant cette voie, l'interruption
        n'existait que pendant la parole : couper un cerveau silencieux ne
        produisait rien, le tour continuait, et sa réponse tombait ensuite
        par-dessus la question suivante.

        Ce qui est abandonné
        --------------------
        La tâche possédée par l'orchestrateur pour ce `correlation_id`, et elle
        seule. `_run_turn` sait déjà solder un `CancelledError` : trace, retrait
        de `_tasks`, des propriétés de travail et des tours incertains. Aucune
        parole ne part, aucun échec n'est publié — un tour abandonné n'est pas
        un tour en panne.

        Le travail que **ce tour** avait déclaré (`brain-turn:{correlation_id}`)
        est retiré de l'état public : sans cela, une réponse jamais rendue
        laisserait un travail actif pour toujours, et l'écran resterait occupé
        par un cerveau qui ne pense plus.

        Ce qui n'est **pas** touché
        ---------------------------
        Le travail exécutable. `_cancel_jobs()` n'est **pas** appelé : les jobs
        et les sous-agents vivent dans `OwnedJobExecution` / `BackBrainWorker`,
        hors de cette tâche. Ils continuent, rendront leur résultat, et le
        cerveau le relaiera par `announce_notice()`. La rétention de la
        Décision 16 tient : couper la parole n'annule pas la tâche (Décisions 15
        et 35). Interrompre JARVIS ne tue donc jamais ce qu'il a lancé — seule
        sa réponse orale est abandonnée.

        Rend `{"cancelled": bool, ...}`. `False` quand plus rien ne tournait sous
        cette corrélation : la surface a le droit d'arriver après la fin, et ce
        n'est pas une erreur.
        """

        task = self._tasks.get(correlation_id)
        owner_conversation = self._task_conversations.get(correlation_id)
        if task is None or task.done() or (owner_conversation is not None and owner_conversation != conversation_id):
            return {"cancelled": False, "conversation_id": conversation_id,
                    "correlation_id": correlation_id, "reason": "no_turn_in_flight",
                    "retired_work_ids": []}
        # Lu **avant** l'annulation : le `finally` de `_run_turn` retire ces
        # propriétés, et on ne saurait plus alors quel travail ce tour portait.
        owned = tuple(work_id for (conversation, work_id), owner in self._work_owners.items()
                      if conversation == conversation_id and owner == correlation_id)
        task.cancel()
        retained: tuple[str, ...] = ()
        state = None
        previous_revision = 0
        if owned:
            async with self._lock:
                current = self.working_state(conversation_id)
                previous_revision = current.revision
                retained = tuple(item for item in current.active_work_ids if item not in owned)
                if retained != current.active_work_ids:
                    state = self._revise(conversation_id, active_work_ids=retained)
        if state is not None:
            await self._publish_revision(
                BrainIntentRevision(
                    conversation_id=conversation_id,
                    revision=state.revision,
                    previous_revision=previous_revision,
                    cancelled_work_ids=owned,
                    retained_work_ids=retained,
                ),
                correlation_id=correlation_id,
            )
            await self._publish(BRAIN_STATE_UPDATED, state.to_public_payload(), conversation_id, correlation_id)
        self._diagnostics.emit(
            BRAIN_TURN_ABANDONED_KIND,
            "réponse du cerveau abandonnée : l'utilisateur a repris la parole pendant la réflexion",
            data={"conversation_id": conversation_id, "correlation_id": correlation_id,
                  "retired_work_ids": list(owned), "retained_work_ids": list(retained),
                  # Rendu explicite parce que c'est la promesse du barge-in en
                  # réflexion : rien de ce qui tourne n'est tué.
                  "jobs_cancelled": False},
        )
        return {"cancelled": True, "conversation_id": conversation_id,
                "correlation_id": correlation_id, "retired_work_ids": list(owned)}

    async def stop(self) -> None:
        """Annuler et solder tout travail cerveau en vol.

        Contrat d'arrêt : chaque tâche reçoit un `CancelledError`, l'arrêt attend
        qu'elles soient toutes soldées, et un tour annulé ne publie rien sur le
        bus — les abonnés disparaissent avec Core, et un `brain.work.failed`
        émis pendant l'arrêt ferait passer une extinction propre pour une panne.
        La trace reste dans le journal de diagnostic.
        """

        self._stopping = True
        self.admission.stopping = True
        tasks = tuple(self._tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        self._task_conversations.clear()

    # -- relais spontanés ---------------------------------------------------

    async def announce_notice(self, text: str, *, kind: SpeechKind | str | None = None,
                              supersedes_key: str | None = None, ttl_s: float | None = None,
                              work_id: str | None = None, conversation_id: str | None = None) -> bool:
        """Faire dire un relais que le cerveau a rédigé sans qu'aucun tour l'attende.

        Cas d'usage : un sous-agent d'arrière-plan se termine, le backend
        ouvre de lui-même un tour et le cerveau en résume le résultat ; le
        Control Center fait dire l'accusé d'une analyse de calibration, puis
        cette analyse. Aucun `run_turn` ne porte ces paroles ; sans cette voie,
        elles étaient perdues, ou livrées à la question suivante.

        Le texte est celui du cerveau (ou la phrase fixe du Control Center),
        jamais reformulé (Décision 13) ; Core n'en fabrique aucun (Décision
        14). Il part vers la conversation du dernier tour reçu. Un relais
        durable devient un fait public comme le résumé d'un tour terminé ; un
        relais transitoire (accusé, étape) décrit un instant et n'en devient
        pas un. La réponse convenue de silence (`[pas-pour-moi]`) et un texte
        vide ne produisent rien.

        **Genre déclaré** (contrat `jarvis/domain/brain_notice.py`, Slice 03) :

        - `kind` — `SpeechKind` ou sa valeur ; absent = `result` (ancien
          format, toujours dit). Un `ack`/`progress` reçoit une échéance : la
          sienne (`ttl_s`) ou celle de Core par défaut ;
        - `supersedes_key` — emplacement de parole partagé : l'accusé de
          calibration et son analyse portent `calibration:<évènement>`, et
          l'ordonnanceur vocal remplace l'accusé non commencé par l'analyse
          (`SpeechRequest.supersedes`, règle existante, non dupliquée) ;
        - `ttl_s` — durée de vie comptée depuis la création de la parole ici ;
        - `work_id` — le travail conclu, quand il est connu (fin de
          sous-agent).

        Tout relais durable est suivi par son `speech_id` (`_track_presentation`),
        avec ou sans `work_id` : s'il n'est pas dit avant qu'une nouvelle
        intention s'impose, la bouche le retient et Core le remet au cerveau
        (Décision 48).

        Un relais sans `work_id` garde une identité de présentation traçable :
        son `speech_id`, publié dans `core.brain.notice_relayed`. Une valeur
        hors contrat est refusée et tracée (`core.brain.notice_dropped`,
        `reason=invalid_notice`), jamais dite ni ignorée en silence.

        Provenance : le relais emprunte la corrélation de l'**intention
        courante**, comme `select_outcome` le fait d'un résultat disponible.
        C'est ce qui le rend prononçable : une `SpeechRequest` sans source est
        différée pour toujours par l'ordonnanceur vocal (`unknown_source`,
        `jarvis/runtime/speech_scheduler.py`), et une corrélation propre n'a
        aucune source — personne ne lui en allouerait. Emprunter l'intention
        courante, plutôt qu'en activer une nouvelle, évite aussi de périmer une
        réponse encore en vol : le relais se range derrière elle.

        Rend True si une parole a été publiée.
        """

        summary = (text or "").strip()
        target = conversation_id or self._speaking_conversation()
        if not summary or summary.casefold() == BRAIN_NOT_ADDRESSED_ANSWER.casefold():
            return False
        try:
            typing = NoticeTyping(kind=kind, supersedes_key=supersedes_key, ttl_s=ttl_s, work_id=work_id)
        except ValueError as exc:
            # Un genre hors contrat n'est ni deviné ni ramené au défaut : un
            # accusé mal typé en `result` redeviendrait une parole éternelle.
            self._diagnostics.emit(
                BRAIN_NOTICE_DROPPED_KIND,
                "relais du cerveau refusé : genre hors contrat",
                level="error",
                data={"reason": "invalid_notice", "code": "invalid_notice", "conversation_id": target,
                      "error": str(exc)[:300], "text": summary[:300]},
            )
            return False
        if self._stopping or not target:
            self._diagnostics.emit(
                BRAIN_NOTICE_DROPPED_KIND,
                "relais du cerveau sans conversation où le dire",
                level="warning",
                data={"reason": "stopping" if self._stopping else "no_conversation", "text": summary[:300]},
            )
            return False
        if await self._withhold_inactive(target, origin="notice"):
            return False
        current = await self.outcomes.repository.get_current_brain_source(target)
        if current is None:
            # Aucune intention n'a encore été activée : rien ne porterait cette
            # parole. Visible, jamais silencieux — c'est précisément le défaut
            # que ce chemin corrige.
            self._diagnostics.emit(
                BRAIN_NOTICE_DROPPED_KIND,
                "relais du cerveau sans intention courante où le dire",
                level="warning",
                data={"reason": "no_current_source", "conversation_id": target, "text": summary[:300]},
            )
            return False
        correlation_id = current.correlation_id
        speech = SpeechRequest(
            conversation_id=target,
            text=summary,
            # Nature posée par des littéraux de Core (garde des sites de
            # `SpeechRequest`) : le genre transporté ne fait que choisir parmi
            # les trois natures de relais, jamais une nature de sûreté.
            kind=(SpeechKind.ACK if typing.kind is SpeechKind.ACK
                  else SpeechKind.PROGRESS if typing.kind is SpeechKind.PROGRESS
                  else SpeechKind.RESULT),
            priority=SpeechPriority.NORMAL,
            correlation_id=correlation_id,
            work_id=typing.work_id,
            supersedes_key=typing.supersedes_key,
            provenance=SpeechProvenance.BRAIN,
        )
        if typing.ttl_s is not None:
            speech = replace(speech, expires_at=speech.created_at + timedelta(seconds=typing.ttl_s))
        # Échéance par défaut d'un transitoire fixée ici, et non seulement dans
        # `_emit_speech` (qui la respecte), pour que la trace dise la vraie.
        speech = speech.with_default_ttl(self._transient_speech_ttl_s)
        # `_emit_speech` re-passe les deux portes de parole : la bascule peut
        # valider pendant la lecture de l'intention courante ci-dessus (B1).
        emission = await self._emit_speech(speech, origin="notice", trace_kind=BRAIN_NOTICE_RELAYED_KIND)
        if not emission.published:
            # Retenue par la politique de parole de Core (raison déjà tracée par
            # `_emit_speech`) : ni relayée, ni fait public — le dire serait faux.
            if emission.reason in (SPEECH_WITHHELD_INACTIVE_BOARD, SPEECH_WITHHELD_TEXT_CHANNEL):
                # Déjà tracée par la porte (`speech_withheld_inactive_board`,
                # `speech_withheld_text_channel`), comme à la première porte
                # ci-dessus : une seule ligne. Un relais d'un tour écrit reste
                # visible au Chat (issue retenue), simplement pas dit.
                return False
            self._diagnostics.emit(
                BRAIN_NOTICE_DROPPED_KIND,
                "relais du cerveau non publié : retenu par la politique de parole",
                level="warning",
                data={"reason": emission.reason, "conversation_id": target, "correlation_id": correlation_id,
                      "speech_id": speech.id, "kind": speech.kind.value, "work_id": speech.work_id},
            )
            return False
        if not speech.is_transient:
            async with self._lock:
                facts = self.working_state(target).known_public_facts
                state = None if summary in facts else self._revise(target, known_public_facts=facts + (summary,))
            if state is not None:
                await self._publish(BRAIN_STATE_UPDATED, state.to_public_payload(), target, correlation_id)
        self._diagnostics.emit(
            BRAIN_NOTICE_RELAYED_KIND,
            "relais spontané du cerveau transmis à la voix",
            level="info",
            data={"conversation_id": target, "correlation_id": correlation_id, "speech_id": speech.id,
                  "kind": speech.kind.value, "supersedes_key": speech.supersedes_key, "work_id": speech.work_id,
                  "expires_at": speech.expires_at.isoformat() if speech.expires_at else None,
                  **journal_ref(emission.event_id)},
        )
        return True

    async def announce_context(self, text: str, *, refs: dict[str, object] | None = None,
                               conversation_id: str | None = None) -> bool:
        """Remettre à Voice un contexte discret : ce qu'elle doit SAVOIR, jamais une parole (Slice 03 maestro-brains-v1).

        Le pendant silencieux d'`announce_notice` : aucune `SpeechRequest`, aucune intention empruntée, aucun fait
        public ajouté. Core publie `brain.context.requested` `{text, refs}` vers la conversation qui a la parole
        (sans elle : sans conversation, la seule Voice du poste le prend) ; l'ordonnanceur de Voice l'injecte dans la
        séance en cours (`append_briefing`). Une Voice au repos ne le reçoit pas : la séance suivante démarre avec le
        briefing permanent (`speech_briefing` du contexte de conversation). `refs` : identifiants seulement.

        Rend True si le contexte a été publié.
        """

        summary = (text or "").strip()
        target = conversation_id or self._speaking_conversation()
        if not summary or self._stopping:
            self._diagnostics.emit(BRAIN_CONTEXT_DROPPED_KIND, "contexte discret non publié", level="warning",
                                   data={"reason": "stopping" if self._stopping else "empty", "conversation_id": target})
            return False
        payload = {"text": summary, "refs": dict(refs or {}), "conversation_id": target}
        await self._events.publish(ProtocolEnvelope(message_type=BRAIN_CONTEXT_REQUESTED, payload=payload,
                                                    conversation_id=target))
        self._diagnostics.emit(BRAIN_CONTEXT_RELAYED_KIND, "contexte discret de Speech transmis à la voix", level="info",
                               data={"conversation_id": target, "chars": len(summary), **dict(refs or {})})
        return True

    # -- réveil par un changement de travail --------------------------------

    async def wake_for_work_attention(self, notes: tuple[WorkAttention, ...]) -> bool:
        """Ouvrir un tour parce qu'un travail de fond a changé sans qu'on demande.

        C'est le `wake` de `WorkAttentionPolicy` (voir
        `jarvis/core/brain_context.py`). Sans lui, un échec, une interruption
        ou une attente n'était apprise par le cerveau qu'au prochain tour de
        l'utilisateur — donc jamais, s'il ne reparlait pas. Les tâches
        mouraient sans un mot.

        Core ne dit rien ici : il ouvre un tour et le cerveau choisit ses mots,
        ou se tait par la réponse convenue (Décisions 13 et 14). Le détail des
        changements n'est pas recopié dans la consigne : il arrive par le
        contexte de travail du tour, que `BrainContextBuilder` lit et borne, et
        que seul un tour effectivement remis consomme.

        Le réveil est abandonné — jamais rattrapé — quand un tour est déjà en
        vol : ce tour-là recevra les mêmes changements dans son contexte, et en
        ouvrir un second ne ferait que périmer sa réponse en la doublant.

        Un tour porte une intention, et celle-ci périme la parole des tours
        précédents encore en file (retour n° 8). C'est assumé : le réveil ne se
        déclenche que sur un échec, une interruption ou une attente, et un
        résultat qui n'a pas encore été dit reste lisible — l'issue publique
        est durable, et le cerveau la retrouve dans son contexte. Contrairement
        à `announce_notice`, qui emprunte l'intention courante parce qu'il n'a
        rien à faire penser, un réveil demande bien au cerveau de réfléchir :
        il lui faut son propre tour.

        Rend True si un tour a été soumis.
        """

        target = self._speaking_conversation()
        if self._stopping or not target or not notes:
            self._diagnostics.emit(
                BRAIN_WAKE_SKIPPED_KIND,
                "réveil abandonné : rien à réveiller",
                level="info",
                data={"reason": "stopping" if self._stopping else ("no_conversation" if not target else "no_notes"),
                      "notes": len(notes)},
            )
            return False
        if self._inactive_board_notes(notes):
            # Travail d'un Board qui n'a pas la parole : retenu, il attend que
            # l'utilisateur revienne sur ce Board (son contexte le lui remettra).
            # Tracé au nom du travail (son Board), pas de la conversation qui a
            # la parole : une note ne porte pas la conversation de son travail.
            await self._withhold_inactive(None, origin="work_wake", board_id=notes[0].board_id, force=True)
            self._diagnostics.emit(
                BRAIN_WAKE_SKIPPED_KIND,
                "réveil abandonné : le travail appartient à un Board qui n'a pas la parole",
                level="info",
                data={"reason": "inactive_board", "conversation_id": target, "notes": len(notes),
                      "board_ids": sorted({note.board_id for note in notes if note.board_id})},
            )
            return False
        if self.active_turn_count:
            self._diagnostics.emit(
                BRAIN_WAKE_SKIPPED_KIND,
                "réveil abandonné : un tour en vol porte déjà ces changements",
                level="info",
                data={"reason": "turn_in_flight", "conversation_id": target,
                      "notes": len(notes), "turns_in_flight": self.active_turn_count},
            )
            return False
        turn = BrainTurnInput(
            conversation_id=target,
            text=WORK_ATTENTION_WAKE_PROMPT,
            source=BrainTurnSource.SYSTEM,
            addressing=AddressingDecision.ADDRESSED,
        )
        try:
            acceptance = await self.submit(turn)
        except (KeyError, RuntimeError, ValueError) as exc:
            self._diagnostics.emit(
                BRAIN_WAKE_SKIPPED_KIND,
                "réveil refusé par l'orchestrateur ; les changements attendent le prochain tour",
                level="warning",
                data={"reason": "submit_refused", "conversation_id": target,
                      "notes": len(notes), "error_class": type(exc).__name__},
            )
            return False
        self._diagnostics.emit(
            BRAIN_WOKEN_KIND,
            "tour ouvert par un changement de travail de fond",
            level="info",
            data={"conversation_id": target, "correlation_id": turn.correlation_id,
                  "turn_id": acceptance.turn_id, "notes": len(notes),
                  "statuses": sorted({note.status.value for note in notes})},
        )
        return True

    @property
    def last_user_turn_at(self) -> datetime | None:
        """Quand l'utilisateur a parlé au cerveau pour la dernière fois (tours adressés, hors Core)."""

        return self._last_user_turn_at

    async def wake_for_agenda(self, prompt: str) -> bool:
        """Ouvrir un tour de rappel d'agenda ; le cerveau choisit ses mots ou se tait.

        Même contrat que `wake_for_work_attention` (Core ne rédige aucune
        phrase publique, Décision 14) : `prompt` est la consigne interne et
        les données de l'agenda, jamais prononcée. Abandonné, et rendu `False`
        pour que l'appelant retente, quand rien n'écoute (aucune
        conversation) ou quand un tour est en vol (le rappel ne doit ni le
        périmer ni le doubler). Rend True si un tour a été soumis.
        """

        target = self._speaking_conversation()
        reason = ("stopping" if self._stopping else "no_conversation" if not target
                  else "turn_in_flight" if self.active_turn_count else None)
        if reason is not None:
            self._diagnostics.emit(BRAIN_WAKE_SKIPPED_KIND, "rappel d'agenda abandonné pour l'instant", level="info",
                                   data={"reason": reason, "origin": "agenda"})
            return False
        turn = BrainTurnInput(conversation_id=target, text=prompt, source=BrainTurnSource.SYSTEM,
                              addressing=AddressingDecision.ADDRESSED)
        try:
            acceptance = await self.submit(turn)
        except (KeyError, RuntimeError, ValueError) as exc:
            self._diagnostics.emit(BRAIN_WAKE_SKIPPED_KIND, "rappel d'agenda refusé par l'orchestrateur", level="warning",
                                   data={"reason": "submit_refused", "origin": "agenda", "error_class": type(exc).__name__})
            return False
        self._diagnostics.emit(BRAIN_WOKEN_KIND, "tour ouvert par un rappel d'agenda", level="info",
                               data={"conversation_id": target, "correlation_id": turn.correlation_id,
                                     "turn_id": acceptance.turn_id, "origin": "agenda"})
        return True

    # -- intentions d'interface (Tool Brain, Slice 4) -----------------------

    def publish_ui_intent(self, payload: object, *, conversation_id: str | None = None,
                          correlation_id: str | None = None) -> dict[str, object]:
        """Enregistrer l'intention d'interface que Jarvis déclare pendant son tour (outil `ui_intent_publish`).

        Typée et bornée (`UiIntentDraft.from_payload` lève `ValueError` : le message nomme le champ, jamais sa
        valeur). Rattachée au tour **en vol** de la conversation qui a la parole : l'outil ne connaît pas sa
        corrélation, Core si. Sans tour en vol l'intention n'a pas de réponse à accompagner : refusée
        (`no_turn_in_flight`), jamais retenue sans ancrage. Aucune exécution ici, aucun effet sur la parole ;
        un seul fait est publié, `brain.ui_intent.published`, sans contenu.
        """

        draft = UiIntentDraft.from_payload(payload)
        conversation = conversation_id or self._speaking_conversation()
        if conversation is None:
            raise UiIntentRefused("no_turn_in_flight", "no conversation has a turn in flight")
        live = [key for key, owner in self._task_conversations.items()
                if owner == conversation and (task := self._tasks.get(key)) is not None and not task.done()]
        if correlation_id is not None and correlation_id not in live:
            raise UiIntentRefused("no_turn_in_flight", "that turn is not in flight")
        if correlation_id is None:
            if not live:
                raise UiIntentRefused("no_turn_in_flight", "no turn is in flight: publish the intent during your turn")
            correlation_id = live[-1]  # le plus récent : `_task_conversations` garde l'ordre d'arrivée
        intent = self.ui_intents.publish(conversation, correlation_id, draft)
        event_id = self._record(
            ConversationEventType.BRAIN_UI_INTENT_PUBLISHED, conversation_id=conversation,
            source_ids=(intent.intent_id,), occurred_at=intent.created_at, correlation_id=correlation_id,
            attributes={"kind": draft.kind.value, "timing": draft.timing.value, "ref_count": len(draft.refs),
                        **({"paragraph": draft.paragraph} if draft.paragraph is not None else {})})
        self._diagnostics.emit("core.brain.ui_intent_published", "UI intent published", data={
            "conversation_id": conversation, "correlation_id": correlation_id, "intent_id": intent.intent_id,
            "kind": draft.kind.value, "timing": draft.timing.value, "ref_count": len(draft.refs),
            "conversation_event_id": event_id})
        return {"accepted": True, "intent_id": intent.intent_id, "conversation_id": conversation,
                "correlation_id": correlation_id, "kind": draft.kind.value, "timing": draft.timing.value,
                "ref_count": len(draft.refs)}

    def list_ui_intents(self, conversation_id: str, *, correlation_id: str | None = None) -> list[dict]:
        return [item.to_payload() for item in self.ui_intents.list(conversation_id, correlation_id=correlation_id)]

    # -- autorité de parole (Slice 04b) -------------------------------------

    def live_conversation_id(self) -> str | None:
        """La conversation qui a la parole (la liaison foreground), `None` s'il n'y en a pas : jamais le dernier tour d'une
        conversation finie. Un producteur de Core y rattache un fait de la ligne de temps."""

        authority = self._speech_authority
        return authority.conversation_id if authority is not None else None

    def _speaking_conversation(self) -> str | None:
        """La conversation qui a la parole : la liaison foreground, sinon (sans Boards) le dernier tour reçu."""

        authority = self._speech_authority
        active = authority.conversation_id if authority is not None else None
        return active or self._last_conversation_id

    def _inactive_board_notes(self, notes: tuple[WorkAttention, ...]) -> bool:
        """Vrai quand **tous** les changements appartiennent à un autre Board que celui qui a la parole."""

        active = self._speech_authority.board_id if self._speech_authority is not None else None
        return active is not None and bool(notes) and all(
            note.board_id is not None and note.board_id != active for note in notes)

    async def _withhold_inactive(self, conversation_id: str | None, *, origin: str, speech_id: str | None = None,
                                 correlation_id: str | None = None, board_id: str | None = None,
                                 force: bool = False) -> bool:
        """Porte de parole : vrai (et tracé) si `conversation_id` est celle d'un Board qui n'a pas la parole."""

        gate = await self._speech_gate(conversation_id, origin=origin, speech_id=speech_id,
                                       correlation_id=correlation_id, board_id=board_id, force=force)
        return gate.withheld

    async def _speech_gate(self, conversation_id: str | None, *, origin: str, speech_id: str | None = None,
                           correlation_id: str | None = None, board_id: str | None = None,
                           force: bool = False) -> _SpeechGate:
        """Première porte de parole (peut attendre : lecture du Board). Voir `_SpeechGate`.

        Une conversation liée à **aucun** Board (conversation d'avant les
        Boards, conversation créée hors Session) n'est pas un Board : elle
        passe, comme avant, et n'est pas re-vérifiée avant publication. Voice
        n'écoute que la conversation de la liaison active
        (`GET /v1/sessions/current`). Une lecture du Board en échec retient par
        prudence. `force` : l'appelant a déjà établi que la parole ne revient
        pas à ce Board.

        Le passage n'est **pas** une autorisation durable : entre cette porte
        et la publication, l'appelant attend (rétention, promotion, verrou) et
        une bascule peut déplacer l'autorité. Chaque publication prononçable
        re-vérifie donc par `_late_withheld`, sans `await` entre ce contrôle et
        `_publish` (QA Slice 04b, B1).
        """

        authority = self._speech_authority
        if authority is None:
            return _UNGATED
        if not force and authority.allows(conversation_id):
            if authority.conversation_id is None:
                # Avant la première Session : aucune autorité, tout passe (docs/boards.md).
                return _UNGATED
            return _SpeechGate(withheld=False, bound=True, board_id=authority.board_id)
        if board_id is None and callable(self._board_of):
            try:
                board_id = await self._board_of(conversation_id)
            except Exception as exc:  # noqa: BLE001 - capture: withheld by caution, the trace says why
                self._diagnostics.emit("core.brain.speech_board_unknown",
                                       "Board d'une parole illisible : parole retenue par prudence", level="warning",
                                       data={"conversation_id": conversation_id, "exception_type": type(exc).__name__})
            else:
                if board_id is None and not force:
                    return _UNGATED
        self._trace_withheld(board_id, conversation_id, origin=origin, speech_id=speech_id,
                             correlation_id=correlation_id)
        return _SpeechGate(withheld=True, bound=True, board_id=board_id)

    def _late_withheld(self, gate: _SpeechGate, conversation_id: str | None, *, origin: str,
                       speech_id: str | None = None, correlation_id: str | None = None) -> bool:
        """Seconde porte, **synchrone** : à appeler juste avant `_publish`, sans `await` entre les deux.

        Vrai (et tracé, `late: true`) si l'autorité a quitté cette conversation
        depuis `_speech_gate`. L'issue durable déjà retenue reste retenue.
        """

        authority = self._speech_authority
        if not gate.bound or authority is None or authority.allows(conversation_id):
            return False
        self._trace_withheld(gate.board_id, conversation_id, origin=origin, speech_id=speech_id,
                             correlation_id=correlation_id, late=True)
        return True

    def _trace_withheld(self, board_id: str | None, conversation_id: str | None, *, origin: str,
                        speech_id: str | None = None, correlation_id: str | None = None, late: bool = False) -> None:
        authority = self._speech_authority
        self._diagnostics.emit(
            BRAIN_SPEECH_WITHHELD_KIND,
            "parole retenue : son Board n'a pas la parole",
            level="info",
            data={"board_id": board_id, "conversation_id": conversation_id, "origin": origin,
                  "active_board_id": authority.board_id if authority else None,
                  "active_conversation_id": authority.conversation_id if authority else None,
                  "speech_id": speech_id, "correlation_id": correlation_id, "late": late},
        )

    # -- déduplication ------------------------------------------------------

    def _find_duplicate(self, turn: BrainTurnInput) -> BrainTurnAcceptance | None:
        """Chercher un tour déjà accepté (Décision 24).

        `correlation_id` est la clé obligatoire ; `provider_item_id` n'est
        qu'une clé secondaire, absente des surfaces qui n'en produisent pas.
        Elle est portée par conversation, car un identifiant fournisseur n'est
        unique que dans le contexte d'une session.
        """

        for key in self._dedup_keys(turn):
            found = self._accepted.get(key)
            if found is not None:
                return found
        return None

    def _remember(self, turn: BrainTurnInput, acceptance: BrainTurnAcceptance) -> None:
        for key in self._dedup_keys(turn):
            self._accepted[key] = acceptance

    @staticmethod
    def _dedup_keys(turn: BrainTurnInput) -> tuple[str, ...]:
        keys = [f"correlation:{turn.dedup_key}"]
        secondary = turn.secondary_dedup_key
        if secondary:
            keys.append(f"provider_item:{turn.conversation_id}:{secondary}")
        return tuple(keys)

    # -- canal du tour (Chat) -----------------------------------------------

    async def admitted_turn(self, conversation_id: str, correlation_id: str):
        """Le tour utilisateur durable de cette corrélation (`ConversationTurn`), ou `None`.

        Même identité que `persist_turn` : `brain-turn-<stable_identity(conversation, correlation)>`.
        Lu par la route `brain-turns` (rejeu avant les gardes du Chat) et par `_text_only`.
        """

        return await self.outcomes.repository.get_turn(
            "brain-turn-" + stable_identity(conversation_id, correlation_id))

    def _note_channel(self, conversation_id: str, correlation_id: str, text_only: bool) -> None:
        key = (conversation_id, correlation_id)
        self._text_channel[key] = text_only
        self._text_channel.move_to_end(key)
        while len(self._text_channel) > MAX_KNOWN_TURN_CHANNELS:
            self._text_channel.popitem(last=False)

    async def _text_only(self, conversation_id: str | None, correlation_id: str | None) -> bool:
        """Vrai si le tour d'origine de cette corrélation a été écrit au Chat (`metadata.source == "text"`).

        Cache mémoire rempli par `submit` ; repli **durable** sur le tour persisté,
        pour qu'un résultat de sous-agent arrivé des heures plus tard, ou après un
        redémarrage de Core, reste muet. Une corrélation sans tour (relais sans
        intention, tour système) n'est pas un tour écrit.
        """

        if not conversation_id or not correlation_id:
            return False
        known = self._text_channel.get((conversation_id, correlation_id))
        if known is None:
            record = await self.admitted_turn(conversation_id, correlation_id)
            known = record is not None and record.metadata.get("source") == BrainTurnSource.TEXT.value
            self._note_channel(conversation_id, correlation_id, known)
        return known

    # -- état ---------------------------------------------------------------

    def _revise(self, conversation_id: str, **changes) -> BrainWorkingState:
        """Produire la révision suivante de l'état public. À appeler sous verrou."""

        current = self.working_state(conversation_id)
        updated = replace(current, revision=current.revision + 1, updated_at=utc_now(), **changes)
        self._states[conversation_id] = updated
        return updated

    def _revise_work(
        self,
        conversation_id: str,
        *,
        activate: str | None = None,
        complete: str | None = None,
        drop: str | None = None,
    ) -> BrainWorkingState | None:
        """Réviser les identifiants de travail, ou rendre None si rien ne change.

        Les révisions ne doivent pas s'incrémenter à vide : une progression qui
        ne modifie aucun identifiant ne mérite pas de nouvel état, sinon les
        numéros de révision perdent leur valeur de repère.
        """

        current = self.working_state(conversation_id)
        active = list(current.active_work_ids)
        completed = list(current.completed_work_ids)
        if activate and activate not in active:
            active.append(activate)
        for work_id in (complete, drop):
            if work_id and work_id in active:
                active.remove(work_id)
        if complete and complete not in completed:
            completed.append(complete)
        if tuple(active) == current.active_work_ids and tuple(completed) == current.completed_work_ids:
            return None
        return self._revise(conversation_id, active_work_ids=tuple(active), completed_work_ids=tuple(completed))

    def _revise_question(self, conversation_id: str, question: str) -> BrainWorkingState | None:
        """Enregistrer une question ouverte du cerveau. À appeler sous verrou.

        Le travail en cours n'est pas touché : `active_work_ids` reste tel
        quel, donc une question peut être posée — et répondue — pendant que le
        travail continue (TASK.md, étape 6). La question est retirée de l'état
        au tour utilisateur suivant, qui vaut réponse ou changement de sujet.
        """

        current = self.working_state(conversation_id)
        text = (question or "").strip()
        if not text or text in current.unresolved_questions:
            return None
        return self._revise(conversation_id, unresolved_questions=current.unresolved_questions + (text,))

    # -- réponses périmées --------------------------------------------------

    async def _supersede_past_replies(self, conversation_id: str, *, before_seq: int | None) -> tuple[str, ...]:
        """Ancienne règle d'ancienneté (retour n° 8), seulement si on la rallume.

        Appelée quand une nouvelle intention s'impose (tour adressé à son
        arrivée, `before_seq=None` ; tour incertain promu, `before_seq` = repère
        de son arrivée). Avec `supersede_stale_replies=True`, la dépendance de
        chaque formulation suivie qui a un `work_id` est invalidée en bloc (la
        bouche la solde `dependency_revoked`) et elle n'est remise à aucun tour.
        Éteinte (défaut, Décisions 47 et 48) : ne fait rien. Ne touche aucun
        travail. Rend les travaux périmés.
        """

        if not self._supersede_stale_replies:
            return ()
        tracked = self._presentations.get(conversation_id)
        if not tracked:
            return ()
        stale = [entry for entry in tracked.values() if entry.work_id and entry.handed_to is None
                 and (before_seq is None or entry.seq <= before_seq)]
        for entry in stale:
            tracked.pop(entry.speech_id, None)
            await self.outcomes.repository.invalidate_brain_dependency(
                conversation_id, SpeechDependency(entry.work_id, entry.correlation_id))
        return tuple(dict.fromkeys(entry.work_id for entry in stale if entry.work_id))

    def _note_superseded_replies(self, conversation_id: str, correlation_id: str, work_ids: tuple[str, ...]) -> None:
        if work_ids:
            self._diagnostics.emit(
                BRAIN_REPLIES_SUPERSEDED_KIND,
                "nouvelle intention : la parole encore en attente des tours précédents est périmée",
                level="info",
                data={"conversation_id": conversation_id, "correlation_id": correlation_id, "work_ids": list(work_ids)},
            )

    # -- revalidation de la présentation (Décision 48) -----------------------

    def _track_presentation(self, speech: SpeechRequest) -> None:
        """Suivre une formulation durable publiée jusqu'à son sort.

        Toute parole non transitoire qui a une source, avec ou sans `work_id`
        (réponse du cerveau, parole d'échec, relais de la Slice 03). Ses
        identifiants de morceau (`presentation_chunk_ids`, découpe normale et
        découpe fusionnée d'une surface sans fin de sortie) servent à lire la
        preuve de dispatch dans le registre vocal.
        """

        if speech.is_transient or speech.source is None:
            return
        self._speech_seq += 1
        spans = speech.chunks
        chunk_ids = {speech.id}
        if spans:
            chunk_ids.update(presentation_chunk_ids(speech.id, spans))
            chunk_ids.update(presentation_chunk_ids(speech.id, single_output_spans(spans)))
        tracked = self._presentations.setdefault(speech.conversation_id, OrderedDict())
        epoch = speech.source.intent_epoch
        # La nouvelle parole occupe l'emplacement d'une formulation suivie : la
        # bouche remplace celle-ci (`SpeechScheduler._may_supersede`, même règle
        # vue de Core, qui a émis les deux et connaît leurs clés). La remettre
        # au cerveau lui ferait redire ce qu'une parole plus fraîche dit déjà.
        for older in [entry for entry in tracked.values() if entry.speech_id != speech.id and (
                (speech.supersedes_key is not None and entry.supersedes_key == speech.supersedes_key
                 and entry.intent_epoch <= epoch)
                or (speech.work_id is not None and entry.work_id == speech.work_id and entry.intent_epoch < epoch))]:
            tracked.pop(older.speech_id)
            self._diagnostics.emit(
                BRAIN_PRESENTATION_UNTRACKED_KIND,
                "formulation remplacée par une parole plus récente du même emplacement : elle n'est plus remise",
                data={"conversation_id": speech.conversation_id, "speech_id": older.speech_id,
                      "correlation_id": older.correlation_id, "reason": "superseded",
                      "superseded_by": speech.id, "handed_to": older.handed_to})
        tracked[speech.id] = _TrackedPresentation(
            speech_id=speech.id, correlation_id=speech.correlation_id, work_id=speech.work_id,
            kind=speech.kind.value, text=speech.text, intent_epoch=epoch,
            seq=self._speech_seq, chunk_ids=frozenset(chunk_ids), supersedes_key=speech.supersedes_key)
        while len(tracked) > MAX_TRACKED_PRESENTATIONS:
            evicted = next((entry for entry in tracked.values() if entry.handed_to is None), None)
            if evicted is None:
                break
            tracked.pop(evicted.speech_id)
            self._diagnostics.emit(
                BRAIN_PRESENTATION_UNTRACKED_KIND,
                "formulation oubliée : trop de formulations suivies pour cette conversation",
                level="warning",
                data={"conversation_id": speech.conversation_id, "speech_id": evicted.speech_id,
                      "correlation_id": evicted.correlation_id, "reason": "tracking_capacity"})

    async def _delivered_speech_ids(self, conversation_id: str) -> frozenset[str]:
        """Identifiants que le registre vocal a vus dispatchés ; vide sans registre."""

        reader = getattr(self._voice_ledger, "registered_speech_ids", None)
        if reader is None:
            return frozenset()
        try:
            return frozenset(await reader(conversation_id))
        except Exception as exc:
            # Sans preuve de dispatch, la formulation est remise : au pire le
            # cerveau juge une phrase déjà dite. Jamais silencieux.
            self._diagnostics.emit("core.brain.delivery_evidence_unavailable",
                                   "preuve de dispatch illisible dans le registre vocal", level="warning",
                                   data={"conversation_id": conversation_id, "error_class": type(exc).__name__})
            return frozenset()

    async def _take_pending_replies(self, turn: BrainTurnInput) -> tuple[BrainPendingReply, ...]:
        """Remettre au tour qui commence les formulations d'intentions passées.

        Décision 48 (28/09/2026, amende la 47 ; à confirmer par l'Humain,
        HV-VOICE-STALE-04) : une formulation écrite pour une intention passée
        n'est plus prononçable d'elle-même. La bouche la retient
        (`held_for_brain`) ; Core la remet ici au cerveau, qui la redit —
        reformulée, par une nouvelle parole liée (`BrainEvent.revalidates`) — ou
        non. Une parole est dans un seul monde à la fois : prononçable, ou
        remise au cerveau.

        Remises : les formulations suivies d'une intention **plus ancienne que
        l'intention courante**, pas déjà remises à un tour en vol, moins celles
        que le registre vocal a vues dispatchées (elles ont été dites : elles
        quittent le suivi, `core.brain.presentation_delivered`). Les
        `MAX_BRAIN_PENDING_REPLIES` plus récentes vont au tour ; les plus
        anciennes reçoivent tout de suite le verdict `not_revalidated`
        (`pending_capacity`). Une parole tardive d'une corrélation dépassée
        arrive ici au tour suivant, comme les autres.

        Publie `brain.presentation.handed` (et `core.brain.replies_pending`) si
        la liste n'est pas vide. Ne touche ni outcome, ni fait public, ni
        travail, ni dépendance. Le verdict vient en fin de tour **réussi**
        (`_judge_hand_over`) ; un tour échoué ou abandonné rend la main
        (`_release_hand_over`) et la même formulation va au tour suivant.
        """

        conversation_id = turn.conversation_id
        tracked = self._presentations.get(conversation_id)
        current = self._confirmed_turn_order.get(conversation_id)
        if not tracked or current is None:
            return ()
        # Une réponse directe du PA est dite par la voix elle-même (S8) : jamais remise à un autre tour.
        past = [entry for entry in tracked.values() if entry.handed_to is None and entry.intent_epoch < current
                and parse_direct_answer_work_id(entry.work_id) is None]
        if not past:
            return ()
        delivered = await self._delivered_speech_ids(conversation_id)
        kept: list[_TrackedPresentation] = []
        for entry in past:
            if entry.chunk_ids & delivered:
                tracked.pop(entry.speech_id, None)
                self._diagnostics.emit(BRAIN_PRESENTATION_DELIVERED_KIND,
                                       "formulation déjà dispatchée : elle n'est pas remise au cerveau",
                                       data={"conversation_id": conversation_id, "speech_id": entry.speech_id,
                                             "correlation_id": entry.correlation_id})
            else:
                kept.append(entry)
        kept.sort(key=lambda entry: entry.seq)
        overflow, handed = kept[:-MAX_BRAIN_PENDING_REPLIES], kept[-MAX_BRAIN_PENDING_REPLIES:]
        if overflow:
            for entry in overflow:
                tracked.pop(entry.speech_id, None)
            await self._publish_verdicts(conversation_id, turn.correlation_id, [
                {"speech_id": entry.speech_id, "verdict": VERDICT_NOT_REVALIDATED, "revalidated_as": None,
                 "reason": "pending_capacity"} for entry in overflow])
        if not handed:
            return ()
        for entry in handed:
            entry.handed_to = turn.correlation_id
        speech_ids = [entry.speech_id for entry in handed]
        await self._publish(BRAIN_PRESENTATION_HANDED,
                            {"schema_version": 1, "conversation_id": conversation_id,
                             "correlation_id": turn.correlation_id, "speech_ids": speech_ids},
                            conversation_id, turn.correlation_id)
        self._diagnostics.emit(
            BRAIN_REPLIES_PENDING_KIND,
            "formulations d'intentions passées remises au cerveau : elles n'ont pas été dites",
            level="info",
            data={"conversation_id": conversation_id, "correlation_id": turn.correlation_id,
                  "speech_ids": speech_ids, "work_ids": [entry.work_id for entry in handed],
                  "kinds": [entry.kind for entry in handed]},
        )
        return tuple(BrainPendingReply(speech_id=entry.speech_id, correlation_id=entry.correlation_id,
                                       kind=entry.kind, text=entry.text, work_id=entry.work_id) for entry in handed)

    def _note_revalidation(self, event: BrainEvent, speech: SpeechRequest, published: bool) -> None:
        """Lier une réémission aux formulations remises qu'elle redit (lien explicite).

        Honoré seulement pour une parole durable effectivement publiée, et pour
        des `speech_id` remis à CE tour ; tout le reste est tracé et ignoré : le
        cerveau ne réhabilite pas ce qu'on ne lui a pas soumis.
        """

        tracked = self._presentations.get(event.conversation_id, {})
        links = self._revalidations.setdefault(event.correlation_id, {})
        for old_id in event.revalidates:
            entry = tracked.get(old_id)
            reason = ("not_published" if not published else "transient_reemission" if speech.is_transient
                      else "not_handed_to_this_turn" if entry is None or entry.handed_to != event.correlation_id
                      else None)
            if reason is None:
                links[old_id] = speech.id
                continue
            self._diagnostics.emit(BRAIN_REVALIDATION_IGNORED_KIND, "lien de réémission ignoré",
                                   level="warning",
                                   data={"conversation_id": event.conversation_id,
                                         "correlation_id": event.correlation_id, "speech_id": old_id,
                                         "revalidated_as": speech.id, "reason": reason})

    async def _judge_hand_over(self, turn: BrainTurnInput) -> None:
        """Fin d'un tour **réussi** : un verdict par formulation remise à ce tour."""

        tracked = self._presentations.get(turn.conversation_id)
        links = self._revalidations.pop(turn.correlation_id, {})
        if not tracked:
            return
        verdicts = []
        for entry in [entry for entry in tracked.values() if entry.handed_to == turn.correlation_id]:
            tracked.pop(entry.speech_id, None)
            new_id = links.get(entry.speech_id)
            verdicts.append({"speech_id": entry.speech_id,
                             "verdict": VERDICT_REVALIDATED if new_id else VERDICT_NOT_REVALIDATED,
                             "revalidated_as": new_id, "reason": "reemitted" if new_id else "not_reemitted"})
        if verdicts:
            await self._publish_verdicts(turn.conversation_id, turn.correlation_id, verdicts)

    def _release_hand_over(self, turn: BrainTurnInput) -> None:
        """Tour échoué, annulé ou abandonné : aucun verdict, la remise est rendue.

        Les formulations restent retenues par la bouche et suivies ici ; le
        prochain tour qui commence les reçoit à nouveau.
        """

        self._revalidations.pop(turn.correlation_id, None)
        released = []
        for entry in self._presentations.get(turn.conversation_id, {}).values():
            if entry.handed_to == turn.correlation_id:
                entry.handed_to = None
                released.append(entry.speech_id)
        if released:
            self._diagnostics.emit("core.brain.replies_released",
                                   "tour sans verdict : les formulations remises iront au tour suivant",
                                   data={"conversation_id": turn.conversation_id,
                                         "correlation_id": turn.correlation_id, "speech_ids": released})

    async def _publish_verdicts(self, conversation_id: str, correlation_id: str, verdicts: list[dict]) -> None:
        await self._publish(BRAIN_PRESENTATION_VERDICT,
                            {"schema_version": 1, "conversation_id": conversation_id,
                             "correlation_id": correlation_id, "verdicts": verdicts},
                            conversation_id, correlation_id)
        self._diagnostics.emit(
            BRAIN_PRESENTATION_VERDICT_KIND,
            "verdict du cerveau sur les formulations remises",
            level="info",
            data={"conversation_id": conversation_id, "correlation_id": correlation_id,
                  "revalidated": {item["speech_id"]: item["revalidated_as"] for item in verdicts
                                  if item["verdict"] == VERDICT_REVALIDATED},
                  "not_revalidated": [item["speech_id"] for item in verdicts
                                      if item["verdict"] == VERDICT_NOT_REVALIDATED],
                  "reasons": sorted({item["reason"] for item in verdicts})},
        )

    # -- adressage incertain ------------------------------------------------

    async def _promote_uncertain_turn(self, correlation_id: str) -> None:
        """Faire d'un tour `uncertain` l'intention courante, le cerveau l'ayant pris.

        Moitié aval de la Décision 44 : la surface transmet le doute, le cerveau
        le tranche. Ce n'est pas un jeton dédié qui le dit — il n'en existe qu'un,
        et c'est celui de la **récusation** (`BRAIN_NOT_ADDRESSED_ANSWER`, mappé
        en réponse vide par l'adaptateur). Le signal retenu est donc le plus
        honnête disponible sans rien inventer au contrat : le cerveau a produit,
        sur ce tour, quelque chose adressé à l'utilisateur — une parole qui n'est
        pas une erreur, ou un résumé public non vide en fin de tour. Un tour qui
        échoue, qui est annulé, ou qui se solde sans un mot ne prouve rien : il
        laisse l'état public exactement où il était.

        Idempotente : le premier signal promeut, les suivants ne trouvent plus
        rien à promouvoir, donc un tour ne consomme jamais deux révisions.

        Ne prend pas `_lock` à l'entrée : elle est appelée depuis des chemins
        qui le prennent juste après (`_emit_speech`, `_settle`), et
        `asyncio.Lock` n'est pas réentrant.
        """

        pending = self._unconfirmed_turns.get(correlation_id)
        arrived_at = self._unconfirmed_since.get(correlation_id, self._speech_seq)
        if pending is None:
            return
        turn_order, turn = pending
        async with self._lock:
            if turn_order <= self._confirmed_turn_order.get(turn.conversation_id, 0):
                # Le travail et son résultat restent valides ; seule la promotion
                # de cette ancienne intention est désormais sans effet.
                self._unconfirmed_turns.pop(correlation_id, None)
                self._unconfirmed_since.pop(correlation_id, None)
                return
            source = await self.outcomes.repository.get_brain_source(turn.conversation_id, correlation_id)
            if source is None or not await self.outcomes.repository.activate_brain_source(turn.conversation_id, source):
                return
            self._unconfirmed_turns.pop(correlation_id, None)
            self._unconfirmed_since.pop(correlation_id, None)
            self._confirmed_turn_order[turn.conversation_id] = turn_order
            previous_revision = self.working_state(turn.conversation_id).revision
            state = self._revise(turn.conversation_id, current_user_intent=turn.text, unresolved_questions=())
            # Même règle qu'à l'arrivée d'un tour adressé, appliquée au moment
            # où ce tour devient l'intention.
            superseded = await self._supersede_past_replies(turn.conversation_id, before_seq=arrived_at)
            revision = BrainIntentRevision(
                conversation_id=turn.conversation_id,
                revision=state.revision,
                previous_revision=previous_revision,
                superseded_work_ids=superseded,
                retained_work_ids=tuple(work_id for work_id in state.active_work_ids if work_id not in superseded),
            )
        # Même séquence que pour un tour adressé, simplement décalée au moment
        # où elle devient vraie. Le consommateur qui suit les numéros de révision
        # voit `previous_revision` suivre l'accusé sans trou (Décision 31).
        await self._publish(BRAIN_INTENT_REVISED, revision.to_payload(), turn.conversation_id, turn.correlation_id)
        await self._publish(BRAIN_STATE_UPDATED, state.to_public_payload(), turn.conversation_id, turn.correlation_id)
        self._note_superseded_replies(turn.conversation_id, turn.correlation_id, superseded)

    # -- exécution ----------------------------------------------------------

    async def _run_turn(self, turn: BrainTurnInput, state: BrainWorkingState) -> None:
        """Corps de la tâche possédée par l'orchestrateur pour un tour."""

        sink = _TurnEventSink(orchestrator=self, turn=turn)
        loop = asyncio.get_running_loop()
        started = loop.time()
        # Chien de garde de disponibilité : il ne coupe rien et ne fait rien
        # dire (Décision 14), il rend visible dans la trace un tour qui fait
        # attendre la conversation, au moment même où il la fait attendre.
        slow = loop.call_later(self._turn_budget_s, self._note_slow_turn, turn) if self._turn_budget_s > 0 else None
        cancelled = False
        # Issue du tour pour `brain.turn.unpromoted` : réussi sans preuve de
        # prise (`not_taken`, dont la récusation), échec, annulation.
        ending = "not_taken"
        try:
            result = await self._call_backend(turn, state, sink)
        except asyncio.CancelledError:
            cancelled = True
            ending = "cancelled"
            self._diagnostics.emit(
                BRAIN_TURN_CANCELLED_KIND,
                "tour cerveau annulé avant la fin du backend",
                level="info",
                data={"conversation_id": turn.conversation_id, "correlation_id": turn.correlation_id},
            )
            raise
        except Exception as exc:
            ending = "failed"
            event_id = self._record_turn_failed(turn, code="brain_backend_exception",
                                                error_class=safe_error_class(type(exc).__name__),
                                                trace_kind=BRAIN_TURN_FAILED_KIND)
            self._diagnostics.emit(
                BRAIN_TURN_FAILED_KIND,
                "le backend cerveau a échoué",
                level="error",
                data={
                    "conversation_id": turn.conversation_id,
                    "correlation_id": turn.correlation_id,
                    "error_class": type(exc).__name__,
                    **journal_ref(event_id),
                },
            )
            await self._publish_turn_failure(turn, error_class=type(exc).__name__)
        else:
            if result.status is BrainRunStatus.FAILED:
                ending = "failed"
            elif result.status is BrainRunStatus.CANCELLED:
                ending = "cancelled"
            try:
                await self._settle(turn, result)
            except Exception as exc:
                # Settlement belongs to Core, not to the backend. Do not turn
                # failed persistence into a false backend failure or leave an
                # unobserved exception on the owned asyncio task.
                event_id = self._record(
                    ConversationEventType.SYSTEM_FAILURE, conversation_id=turn.conversation_id,
                    source_ids=(turn.correlation_id, "brain_turn_settlement_failed"), occurred_at=utc_now(),
                    correlation_id=turn.correlation_id,
                    attributes={"code": "brain_turn_settlement_failed",
                                **({"error_class": type(exc).__name__} if safe_error_class(type(exc).__name__) else {})},
                    trace_ref=journal_trace("core.brain.turn_settlement_failed", "conversation_id", "correlation_id"))
                self._diagnostics.emit("core.brain.turn_settlement_failed", "public result settlement failed", level="error",
                                       data={"conversation_id": turn.conversation_id, "correlation_id": turn.correlation_id,
                                             "code": "brain_turn_settlement_failed", "error_class": type(exc).__name__,
                                             **journal_ref(event_id)})
        finally:
            if slow is not None:
                slow.cancel()
            self._settle_prefab_events(turn, delivered=ending not in ("failed", "cancelled"))
            if turn.correlation_id in self._unconfirmed_turns:
                # Publié avant de rendre la tâche (`active_turn_count`) : qui
                # attend la fin du tour a déjà reçu le verdict « non pris ».
                self._unconfirmed_turns.pop(turn.correlation_id, None)
                self._unconfirmed_since.pop(turn.correlation_id, None)
                await self._publish_unpromoted(turn, ending)
            elapsed_s = loop.time() - started
            if not cancelled and self._turn_budget_s > 0 and elapsed_s > self._turn_budget_s:
                self._diagnostics.emit(
                    BRAIN_TURN_OVER_BUDGET_KIND,
                    f"tour cerveau de {elapsed_s:.1f} s, au-delà de son budget",
                    level="warning",
                    data={
                        "conversation_id": turn.conversation_id,
                        "correlation_id": turn.correlation_id,
                        "duration_ms": round(elapsed_s * 1000),
                        "budget_ms": round(self._turn_budget_s * 1000),
                    },
                )
            self._tasks.pop(turn.correlation_id, None)
            self._task_conversations.pop(turn.correlation_id, None)
            for key, owner in tuple(self._work_owners.items()):
                if key[0] == turn.conversation_id and owner == turn.correlation_id:
                    self._work_owners.pop(key)
            self._error_spoken.discard(turn.correlation_id)
            # Sans verdict (échec, annulation, abandon), la remise est rendue ;
            # après un verdict il ne reste rien à rendre.
            self._release_hand_over(turn)
            # Un tour incertain que le cerveau n'a pas pris ne peut plus l'être
            # une fois sa tâche soldée : l'entrée s'en va avec elle.
            self._unconfirmed_turns.pop(turn.correlation_id, None)
            self._unconfirmed_since.pop(turn.correlation_id, None)

    async def _publish_unpromoted(self, turn: BrainTurnInput, ending: str) -> None:
        """Dire qu'un tour `uncertain` s'est soldé sans être pris (Slice 05).

        Appelée depuis le `finally` de `_run_turn`, y compris après une
        annulation : une panne du bus est tracée et avalée, jamais propagée
        par-dessus l'issue réelle du tour.
        """

        data = {"schema_version": 1, "conversation_id": turn.conversation_id,
                "correlation_id": turn.correlation_id, "reason": ending}
        try:
            await self._publish(BRAIN_TURN_UNPROMOTED, data, turn.conversation_id, turn.correlation_id)
        except Exception as exc:  # noqa: BLE001 - finally d'une tâche possédée : tracer, ne pas masquer
            self._diagnostics.emit(BRAIN_TURN_UNPROMOTED_KIND, "tour incertain non pris : publication en échec",
                                   level="error", data={**data, "code": "turn_unpromoted_publish_failed",
                                                        "exception_type": type(exc).__name__})
            return
        self._diagnostics.emit(BRAIN_TURN_UNPROMOTED_KIND, "tour incertain soldé sans être pris par le cerveau",
                               level="info", data=data)

    async def _call_backend(self, turn: BrainTurnInput, state: BrainWorkingState, sink: _TurnEventSink) -> BrainTurnResult:
        """Appeler le backend avec le contexte le plus riche qu'il sait recevoir.

        Un backend qui déclare `run_turn_with_context` reçoit un `BrainContext` :
        l'état public du tour et le travail en cours lu par Core à cet instant
        (Décision D16). Les autres reçoivent `run_turn(turn, state, emit)` comme
        avant, et l'état de travail n'est même pas lu pour eux : les
        changements retenus par la politique attendent un backend qui les
        transmette.
        """

        interruptions, state = await self._take_interruptions(turn.conversation_id, state, turn.correlation_id)
        # Remise faite pour tout backend : un backend sans contexte ne les voit
        # pas, et son tour réussi les solde donc `not_revalidated` (Décision 48).
        pending = await self._take_pending_replies(turn)
        if not supports_brain_context(self._backend):
            return await self._backend.run_turn(turn, state, sink)
        work = None
        if self._work_context is not None:
            work = await self._work_context.work_context(correlation_id=turn.correlation_id)
        # La mémoire part en même temps que le reste du contexte : son budget propre
        # (`recall.timeout_ms`) court en parallèle, il ne s'ajoute pas au travail, au Board, au Context.
        memory_task = (asyncio.create_task(self._turn_memory(turn), name="brain-turn-memory")
                       if self._memory_context is not None else None)
        try:
            board = await self._turn_board(turn)
            session_context = await self._turn_session_context(turn)
            attachments = await self._turn_attachments(turn)
            memory = await memory_task if memory_task is not None else None
        finally:
            if memory_task is not None and not memory_task.done():
                memory_task.cancel()
        # Slice 05 (P4) : le contexte de séance arrive **avec le tour**, construit
        # par Voice ; Core le remet tel quel et n'en garde rien. La ligne de
        # diagnostic dit qu'il est parti et sa taille — jamais ce qu'il dit.
        presentation = turn.presentation_context
        if presentation is not None:
            self._diagnostics.emit(
                BRAIN_PRESENTATION_CONTEXT_KIND,
                "contexte de séance PRESENTATION remis au cerveau avec le tour",
                data={"conversation_id": turn.conversation_id, "correlation_id": turn.correlation_id,
                      "chars": presentation.chars},
            )
        # Pris en dernier, juste avant l'appel : un événement n'est marqué remis
        # que par un tour qui part vraiment avec son contexte.
        prefab_events = self._take_prefab_events(turn)
        return await self._backend.run_turn_with_context(
            turn, BrainContext(state=state, work=work, interruptions=interruptions, pending_replies=pending,
                               board=board, session_context=session_context, prefab_events=prefab_events,
                               presentation=presentation, memory=memory, attachments=attachments), sink)

    async def _turn_attachments(self, turn: BrainTurnInput):  # noqa: ANN202 - BrainAttachmentsContext | None
        """Le bloc `attachments` d'un tour écrit qui en porte (Slice 07). Ne lève pas.

        Lecture en échec : le tour part sans le bloc, et le dit ; le cerveau ne
        reçoit alors aucun chemin et ne peut prétendre avoir lu une pièce.
        """

        if self._attachments_context is None or not turn.attachments:
            return None
        try:
            return await self._attachments_context(turn)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - capture: the turn leaves without its attachments block, said here
            self._diagnostics.emit("core.brain.attachments_context_failed",
                                   "pièces jointes du tour illisibles : le tour part sans bloc attachments",
                                   level="error", data={"conversation_id": turn.conversation_id,
                                                        "correlation_id": turn.correlation_id,
                                                        "attachments": len(turn.attachments),
                                                        "exception_type": type(exc).__name__})
            return None

    def _take_prefab_events(self, turn: BrainTurnInput) -> tuple[BrainPrefabEvent, ...]:
        """Les `notify` des fenêtres prefab pas encore remis (≤ 8, plus anciens d'abord). Ne lève pas."""

        if self._prefab_events is None:
            return ()
        try:
            events = tuple(self._prefab_events())[:MAX_BRAIN_PREFAB_EVENTS]
        except Exception as exc:  # noqa: BLE001 - capture: the turn leaves without its prefab block, said here
            self._diagnostics.emit("core.brain.prefab_events_failed",
                                   "événements de prefab illisibles : le tour part sans bloc prefab_events",
                                   level="warning", data={"conversation_id": turn.conversation_id,
                                                          "correlation_id": turn.correlation_id,
                                                          "exception_type": type(exc).__name__})
            return ()
        if events:
            self._prefab_in_flight[turn.correlation_id] = tuple(item.seq for item in events)
            self._diagnostics.emit("core.brain.prefab_events_delivered", "événements de prefab remis au cerveau",
                                   data={"conversation_id": turn.conversation_id,
                                         "correlation_id": turn.correlation_id, "count": len(events),
                                         "seq": [item.seq for item in events]})
        return events

    def _settle_prefab_events(self, turn: BrainTurnInput, *, delivered: bool) -> None:
        """Fin de tour : réussi, les gestes remis le restent ; échoué ou annulé, ils sont rendus. Ne lève pas."""

        seqs = self._prefab_in_flight.pop(turn.correlation_id, ())
        if delivered or not seqs or self._prefab_events_requeue is None:
            return
        data = {"conversation_id": turn.conversation_id, "correlation_id": turn.correlation_id, "seq": list(seqs)}
        try:
            self._prefab_events_requeue(seqs)
        except Exception as exc:  # noqa: BLE001 - capture: finally of the turn, the loss is said, never raised
            self._diagnostics.emit("core.brain.prefab_events_failed", "gestes de prefab non rendus après un tour "
                                   "échoué : ils sont perdus", level="warning",
                                   data={**data, "exception_type": type(exc).__name__})
            return
        self._diagnostics.emit("core.brain.prefab_events_requeued", "tour échoué ou annulé : les gestes de prefab "
                               "remis iront au tour suivant", data=data)

    async def _turn_board(self, turn: BrainTurnInput) -> BrainBoardContext | None:
        """Le bloc `board` du tour (Slice 04b) : le Board de sa conversation. Ne lève pas."""

        if self._board_context is None:
            return None
        try:
            if self._board_context_takes_request:
                # V1.2 Slice 03 : le texte du tour décide de la fraîcheur des recherches du Board (Presentation).
                return await self._board_context(turn.conversation_id, request=turn.text)
            return await self._board_context(turn.conversation_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - capture: the turn leaves without its board block, said here
            self._diagnostics.emit("core.brain.board_context_failed",
                                   "Board du tour illisible : le tour part sans bloc board", level="warning",
                                   data={"conversation_id": turn.conversation_id, "correlation_id": turn.correlation_id,
                                         "exception_type": type(exc).__name__})
            return None

    async def _turn_memory(self, turn: BrainTurnInput) -> BrainMemoryContext | None:
        """Le bloc `memory` du tour : profil stable, rappel borné, manifeste. Ne lève pas.

        Le diagnostic ne porte que des comptes, des durées et des codes de
        dégradation : jamais un texte de souvenir, jamais la requête de rappel.
        """

        if self._memory_context is None:
            return None
        started = time.perf_counter()
        try:
            block = await self._memory_context(turn)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - capture: the turn leaves without its memory block, said here
            self._diagnostics.emit("core.brain.memory_context_failed",
                                   "mémoire du tour illisible : le tour part sans bloc memory", level="warning",
                                   data={"conversation_id": turn.conversation_id, "correlation_id": turn.correlation_id,
                                         "exception_type": type(exc).__name__,
                                         "elapsed_ms": round((time.perf_counter() - started) * 1000, 3)})
            return None
        if block is None:
            return None
        data = {"conversation_id": turn.conversation_id, "correlation_id": turn.correlation_id,
                "items": len(block.recall), "omitted": block.omitted, "profile_chars": len(block.profile),
                "manifest_chars": len(block.knowledge_manifest), "degraded": list(block.degraded),
                "timings_ms": dict(block.timings_ms),
                "elapsed_ms": round((time.perf_counter() - started) * 1000, 3)}
        if block.error:
            self._diagnostics.emit("core.brain.memory_context_failed",
                                   "mémoire du tour en échec : le tour part avec un bloc memory dégradé",
                                   level="warning", data={**data, "code": block.error})
        else:
            self._diagnostics.emit("core.brain.memory_context_delivered", "mémoire du tour remise au cerveau",
                                   level="warning" if block.degraded else "info", data=data)
        return block

    async def _turn_session_context(self, turn: BrainTurnInput) -> BrainSessionContext | None:
        """Le bloc `session_context` du tour : le Context actif de sa Session. Ne lève pas."""

        if self._session_context is None:
            return None
        try:
            return await self._session_context(turn.conversation_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - capture: the turn leaves without its context block, said here
            self._diagnostics.emit("core.brain.session_context_failed",
                                   "Context du tour illisible : le tour part sans bloc session_context",
                                   level="warning",
                                   data={"conversation_id": turn.conversation_id, "correlation_id": turn.correlation_id,
                                         "exception_type": type(exc).__name__, "code": str(getattr(
                                             getattr(exc, "code", None), "value", getattr(exc, "code", None)) or "")})
            return None

    #: Libellé d'un fait public dont l'utilisateur n'a entendu que le début.
    INTERRUPTED_FACT_SUFFIX = "… [coupé par l'utilisateur : la suite n'a pas été entendue]"

    async def _take_interruptions(
        self, conversation_id: str, state: BrainWorkingState, correlation_id: str,
    ) -> tuple[tuple[BrainSpeechInterruption, ...], BrainWorkingState]:
        """Relever les réponses coupées depuis le dernier tour, une seule fois chacune.

        Le 17/09/2026, l'utilisateur coupait JARVIS au milieu d'une réponse et
        le cerveau la tenait pour dite en entier : `known_public_facts` la
        portait dès sa rédaction, et sa propre session en garde le texte. Le
        registre vocal de Core sait ce qui a été joué ; le cerveau le reçoit
        (`BrainContext.interruptions`), et le fait public est ramené au début
        entendu — retiré s'il n'a rien été entendu.
        """

        ledger = self._voice_ledger
        reader = getattr(ledger, "interrupted_speeches", None)
        if reader is None:
            return (), state
        try:
            found = await reader(conversation_id)
        except Exception as exc:
            self._diagnostics.emit("core.brain.interruptions_unavailable", "réponses coupées illisibles dans le registre vocal",
                                   level="warning", data={"conversation_id": conversation_id, "error_class": type(exc).__name__})
            return (), state
        reported = self._reported_interruptions.setdefault(conversation_id, {})
        fresh = [(key, item) for key, item in found if key not in reported]
        if not fresh:
            return (), state
        for key, _item in fresh:
            reported[key] = None
        while len(reported) > 256:
            reported.pop(next(iter(reported)))
        interruptions = tuple(item for _key, item in fresh[-MAX_BRAIN_INTERRUPTIONS:])
        revised = None
        async with self._lock:
            facts = list(self.working_state(conversation_id).known_public_facts)
            changed = False
            for item in interruptions:
                for index, fact in enumerate(facts):
                    if fact is not None and fact.strip() == item.text.strip():
                        facts[index] = item.heard_text + self.INTERRUPTED_FACT_SUFFIX if item.heard_text else None
                        changed = True
            if changed:
                revised = self._revise(conversation_id, known_public_facts=tuple(fact for fact in facts if fact))
        if revised is not None:
            await self._publish(BRAIN_STATE_UPDATED, revised.to_public_payload(), conversation_id, correlation_id)
            state = revised
        self._diagnostics.emit("core.brain.interruptions_reported", "réponses coupées signalées au cerveau",
                               data={"conversation_id": conversation_id, "count": len(interruptions),
                                     "played_ms": [item.played_ms for item in interruptions],
                                     "facts_revised": revised is not None})
        return interruptions, state

    def _note_slow_turn(self, turn: BrainTurnInput) -> None:
        self._diagnostics.emit(
            BRAIN_TURN_SLOW_KIND,
            "tour cerveau au-delà de son budget : la conversation attend",
            level="warning",
            data={
                "conversation_id": turn.conversation_id,
                "correlation_id": turn.correlation_id,
                "budget_ms": round(self._turn_budget_s * 1000),
                # Tours en vol derrière celui-ci : ceux que l'utilisateur attend.
                "other_turns_in_flight": max(0, len(self._tasks) - 1),
            },
        )

    async def _settle(self, turn: BrainTurnInput, result: BrainTurnResult) -> None:
        if result.correlation_id != turn.correlation_id:
            event_id = self._record_turn_failed(turn, code="backend_correlation_mismatch", error_class=None,
                                                trace_kind=BRAIN_BACKEND_CONTRACT_KIND)
            self._diagnostics.emit(
                BRAIN_BACKEND_CONTRACT_KIND,
                "le backend a rendu un résultat portant une autre corrélation",
                level="error",
                data={
                    "conversation_id": turn.conversation_id,
                    "expected_correlation_id": turn.correlation_id,
                    "returned_correlation_id": result.correlation_id,
                    **journal_ref(event_id),
                },
            )
            await self._publish_turn_failure(turn, error_class="backend_correlation_mismatch")
            return
        if result.status is BrainRunStatus.FAILED:
            event_id = self._record_turn_failed(turn, code="brain_backend_failed",
                                                error_class=safe_error_class(result.error),
                                                trace_kind=BRAIN_TURN_FAILED_KIND)
            self._diagnostics.emit(
                BRAIN_TURN_FAILED_KIND,
                "le backend cerveau a rendu un échec",
                level="warning",
                data={
                    "conversation_id": turn.conversation_id,
                    "correlation_id": turn.correlation_id,
                    "error": result.error,
                    **journal_ref(event_id),
                },
            )
            await self._publish_turn_failure(
                turn,
                error_class=_stable_error_class(result.error),
                public_summary=result.public_summary,
            )
            return
        if result.status is BrainRunStatus.CANCELLED:
            # Le backend a renoncé sans lever : rien à annoncer, mais la trace
            # doit exister, sinon un tour disparaît sans explication.
            self._diagnostics.emit(
                BRAIN_TURN_CANCELLED_KIND,
                "le backend cerveau a rendu une annulation",
                level="info",
                data={"conversation_id": turn.conversation_id, "correlation_id": turn.correlation_id},
            )
            return
        if result.set_aside is not None and self._record_set_aside(turn, result.set_aside):
            # Personne n'a lu la phrase : rien à juger, rien à retenir, aucune
            # parole. La remise éventuelle est rendue par le `finally` du tour.
            return

        # Tour réussi : verdict sur ce qui lui a été remis (Décision 48). Rien
        # de la vérité n'est touché ici : ni outcome, ni fait, ni travail.
        await self._judge_hand_over(turn)

        # Un tour qui se termine sans rien apprendre de public ne produit pas de
        # révision : même règle que pour les signaux de travail, sinon le numéro
        # de révision cesse de désigner un changement réel.
        summary = result.public_summary
        await self.outcomes.retain(conversation_id=turn.conversation_id, correlation_id=turn.correlation_id,
                                   work_id=None, text=summary, kind=OutcomeKind.TURN_RESULT)
        # Décision 44 : un résumé public non vide est la preuve que le cerveau a
        # répondu à ce tour, donc qu'il le prenait pour lui. Un résumé vide est
        # au contraire ce que produit la récusation `[pas-pour-moi]`.
        # La promotion précède l'ajout du fait pour que la révision d'intention
        # arrive avant l'état qui la porte.
        if summary.strip():
            await self._promote_uncertain_turn(turn.correlation_id)
        async with self._lock:
            facts = self.working_state(turn.conversation_id).known_public_facts
            if not summary.strip() or summary in facts:
                return
            state = self._revise(turn.conversation_id, known_public_facts=facts + (summary,))
        await self._publish(BRAIN_STATE_UPDATED, state.to_public_payload(), turn.conversation_id, turn.correlation_id)

    def _record_set_aside(self, turn: BrainTurnInput, reason: TurnSetAside) -> bool:
        """`brain.turn.set_aside` pour un tour incertain que le backend n'a pas lu (décision D8).

        Le Chat montre alors la phrase entendue (contenu de son
        `user.transcript.accepted`) avec un avis discret, au lieu de rien.
        Seul un tour `uncertain` peut être mis de côté : sur un autre tour, la
        demande du backend est une violation de contrat, dite en `error` et
        ignorée (rend False : le tour se solde comme un tour ordinaire).
        """

        ids = {"conversation_id": turn.conversation_id, "correlation_id": turn.correlation_id}
        if turn.addressing is not AddressingDecision.UNCERTAIN or turn.source is BrainTurnSource.SYSTEM:
            self._diagnostics.emit(
                BRAIN_BACKEND_CONTRACT_KIND,
                "le backend a mis de côté un tour qui n'était pas d'adressage incertain",
                level="error",
                data={**ids, "code": "set_aside_not_uncertain", "set_aside": reason.value,
                      "addressing": turn.addressing.value, "source": turn.source.value},
            )
            return False
        event_id = self._record(ConversationEventType.BRAIN_TURN_SET_ASIDE, conversation_id=turn.conversation_id,
                                source_ids=(turn.correlation_id,), occurred_at=utc_now(),
                                correlation_id=turn.correlation_id, attributes={"code": reason.value},
                                trace_ref=journal_trace(BRAIN_TURN_SET_ASIDE_KIND, "conversation_id", "correlation_id"))
        self._diagnostics.emit(
            BRAIN_TURN_SET_ASIDE_KIND,
            "tour incertain mis de côté sans être lu : la phrase est montrée au Chat, jamais dite",
            level="info",
            data={**ids, "code": reason.value, **journal_ref(event_id)},
        )
        return True

    def _record_turn_failed(self, turn: BrainTurnInput, *, code: str, error_class: str | None, trace_kind: str) -> str | None:
        """`brain.turn.failed`: allowlisted `code`/`error_class` only, never the raw error text."""

        attributes = {"code": code}
        if error_class is not None:
            attributes["error_class"] = error_class
        # The contract-violation line has no `correlation_id`: it joins by event id only.
        keys = () if trace_kind == BRAIN_BACKEND_CONTRACT_KIND else ("conversation_id", "correlation_id")
        return self._record(ConversationEventType.BRAIN_TURN_FAILED, conversation_id=turn.conversation_id,
                            source_ids=(turn.correlation_id,), occurred_at=utc_now(),
                            correlation_id=turn.correlation_id, attributes=attributes,
                            trace_ref=journal_trace(trace_kind, *keys))

    def _record_speech_requested(self, speech: SpeechRequest, *, trace_kind: str | None = None) -> str | None:
        """`brain.speech.requested`: the text Core hands to the voice surface, at the request's own time."""

        return self._record(ConversationEventType.BRAIN_SPEECH_REQUESTED, conversation_id=speech.conversation_id,
                            source_ids=(speech.id,), occurred_at=speech.created_at,
                            correlation_id=speech.correlation_id, speech_id=speech.id, work_id=speech.work_id,
                            outcome_id=speech.outcome_id, content=speech.text,
                            attributes={"kind": speech.kind.value, "priority": speech.priority.value,
                                        **({"supersedes_key": speech.supersedes_key} if speech.supersedes_key else {}),
                                        **({"expires_at": speech.expires_at.isoformat()} if speech.expires_at else {})},
                            trace_ref=journal_trace(trace_kind, "conversation_id", "speech_id") if trace_kind else None)

    def _record_work(self, event_type: ConversationEventType, event: BrainEvent, *, work_id: str,
                     content: str | None = None, attributes: dict | None = None,
                     trace_kind: str | None = None) -> str | None:
        """`brain.work.*`: identity (turn correlation, work name); `span_id` is the work id (contract).

        A backend signal without `work_id` names no span: nothing is recorded.
        """

        if not work_id:
            return None
        return self._record(event_type, conversation_id=event.conversation_id,
                            source_ids=(event.correlation_id, work_id), occurred_at=event.created_at,
                            correlation_id=event.correlation_id, work_id=work_id, span_id=work_id,
                            content=content if content and content.strip() else None, attributes=attributes or {},
                            trace_ref=journal_trace(trace_kind, "correlation_id", "work_id") if trace_kind else None)

    async def _publish_turn_failure(self, turn: BrainTurnInput, *, error_class: str, public_summary: str = "") -> None:
        """Signaler l'échec d'un tour entier, et le faire dire si le cerveau l'a rédigé.

        `work_id` est nul : la panne porte sur le tour, pas sur une unité de
        travail identifiée. Le contrat `brain.work.failed` reste le seul canal
        d'échec factuel, et l'envelope porte déjà la corrélation du tour.
        """

        await self.outcomes.retain(conversation_id=turn.conversation_id, correlation_id=turn.correlation_id,
                                   work_id=None, text=public_summary, kind=OutcomeKind.TURN_RESULT, status=OutcomeStatus.FAILED)
        await self._settle_failed_turn_work(turn, error_class=error_class)
        await self._publish(
            BRAIN_WORK_FAILED,
            {
                "work_id": None,
                "job_id": None,
                "error_class": error_class,
                "public_summary": public_summary,
            },
            turn.conversation_id,
            turn.correlation_id,
        )
        await self._speak_failure(
            conversation_id=turn.conversation_id,
            correlation_id=turn.correlation_id,
            work_id=None,
            public_summary=public_summary,
        )

    async def _settle_failed_turn_work(self, turn: BrainTurnInput, *, error_class: str) -> None:
        """Solder les travaux backend orphelins, sans annuler aucun job.

        L'échec du tour ne dit rien des travaux d'autres tours. Les événements
        terminaux et les annulations explicites ont déjà retiré leur propriété.
        La transition sous verrou précède la publication, comme celle d'un
        événement FAILED du backend. Aucune parole d'erreur n'est inventée.
        """

        settled: list[tuple[str, BrainWorkingState]] = []
        async with self._lock:
            for key, owner in tuple(self._work_owners.items()):
                conversation_id, work_id = key
                if conversation_id != turn.conversation_id or owner != turn.correlation_id:
                    continue
                self._work_owners.pop(key)
                state = self._revise_work(conversation_id, drop=work_id)
                work_key = self._work_latency_key(conversation_id, work_id)
                self._latency.forget(LATENCY_FIRST_PUBLIC_PROGRESS, work_key)
                self._latency.forget(LATENCY_WORK_COMPLETED, work_key)
                if state is not None:
                    settled.append((work_id, state))
        for work_id, state in settled:
            self._record(ConversationEventType.BRAIN_WORK_FAILED, conversation_id=turn.conversation_id,
                         source_ids=(turn.correlation_id, work_id), occurred_at=utc_now(),
                         correlation_id=turn.correlation_id, work_id=work_id, span_id=work_id,
                         attributes={"code": "turn_failed", **({"error_class": error_class}
                                                               if safe_error_class(error_class) else {})})
            await self._publish(
                BRAIN_WORK_FAILED,
                {"work_id": work_id, "job_id": None, "error_class": error_class, "public_summary": ""},
                turn.conversation_id,
                turn.correlation_id,
            )
            await self._publish(BRAIN_STATE_UPDATED, state.to_public_payload(), turn.conversation_id, turn.correlation_id)

    @staticmethod
    def _work_latency_key(conversation_id: str, work_id: str | None) -> str:
        # Deux conversations peuvent nommer leur travail de la même façon.
        return repr((conversation_id, work_id)) if work_id else ""

    async def _speak_failure(
        self,
        *,
        conversation_id: str,
        correlation_id: str,
        work_id: str | None,
        public_summary: str,
    ) -> None:
        """Décider de dire une panne — décision qui appartient à Core, pas à la surface.

        Décision 13 : le cerveau émet une parole complète ; la surface la
        restitue. Laisser l'ordonnanceur vocal fabriquer une phrase d'erreur à
        partir d'un `public_summary` remettrait de la politique de parole dans
        la surface, ce que la Décision 13 lui interdit.

        Décision 14 : sans texte rédigé par le cerveau, **rien** n'est
        prononcé. On ne fabrique aucune formulation de repli — l'échec reste
        visible dans `brain.work.failed`, dans le journal et dans l'état
        public.

        Une seule erreur par corrélation : voir `_error_spoken`.
        """

        summary = (public_summary or "").strip()
        if not summary or correlation_id in self._error_spoken:
            return
        await self._emit_speech(
            SpeechRequest(
                conversation_id=conversation_id,
                text=summary,
                kind=SpeechKind.ERROR,
                priority=SpeechPriority.HIGH,
                correlation_id=correlation_id,
                work_id=work_id,
                supersedes_key=work_id,
                provenance=SpeechProvenance.BRAIN,
            )
        )

    # -- traduction des signaux backend -------------------------------------

    async def _dispatch_backend_event(self, event: BrainEvent) -> None:
        """Traduire un `BrainEvent` en événements `brain.*` sur le bus."""

        if event.kind is BrainEventKind.SPEECH:
            await self._publish_speech(event)
            return
        # Les deux décisions de retrait sortent tôt : elles ne publient pas de
        # `brain.work.*` — retirer du travail n'est ni un avancement ni une
        # panne — mais une révision d'intention, qui est leur contrat propre.
        if event.kind is BrainEventKind.SUPERSEDED:
            await self._supersede_work(event)
            return
        if event.kind is BrainEventKind.CANCELLED:
            await self._cancel_work(event)
            return

        state: BrainWorkingState | None = None
        work_key = self._work_latency_key(event.conversation_id, event.work_id)
        if event.kind is BrainEventKind.ACCEPTED:
            async with self._lock:
                if await self._stale_work_event(event):
                    return
                self._claim_work(event)
                state = self._revise_work(event.conversation_id, activate=event.work_id)
            # Bornes de départ des mesures 5 et 6 : un travail accepté est un
            # travail qui commence, et c'est de là que l'utilisateur attend.
            self._latency.mark(LATENCY_FIRST_PUBLIC_PROGRESS, work_key)
            self._latency.mark(LATENCY_WORK_COMPLETED, work_key)
            event_id = self._record_work(ConversationEventType.BRAIN_WORK_STARTED, event, work_id=event.work_id,
                                         content=event.public_summary, trace_kind=BRAIN_BACKEND_TASK_STARTED_KIND)
            self._diagnostics.emit(
                BRAIN_BACKEND_TASK_STARTED_KIND,
                "backend task accepted",
                data={"conversation_id": event.conversation_id,
                      "correlation_id": event.correlation_id,
                      "work_id": event.work_id, **journal_ref(event_id)},
            )
            await self._publish(
                BRAIN_WORK_STARTED,
                {
                    "work_id": event.work_id,
                    "job_id": None,
                    "kind": None,
                    "public_label": event.public_summary,
                },
                event.conversation_id,
                event.correlation_id,
            )
        elif event.kind is BrainEventKind.PROGRESS:
            async with self._lock:
                if await self._stale_work_event(event):
                    return
                self._claim_work(event)
                state = self._revise_work(event.conversation_id, activate=event.work_id)
            # Mesure 5 : seule la **première** progression compte, et la marque
            # est consommée, donc les suivantes n'émettent rien.
            self._latency.measure(
                LATENCY_FIRST_PUBLIC_PROGRESS,
                work_key,
                kind=BRAIN_FIRST_PROGRESS_LATENCY_KIND,
                data={
                    "conversation_id": event.conversation_id,
                    "correlation_id": event.correlation_id,
                    "work_id": event.work_id,
                },
            )
            await self._publish(
                BRAIN_WORK_PROGRESS,
                {
                    "work_id": event.work_id,
                    "job_id": None,
                    "phase": None,
                    "fraction": None,
                    "public_summary": event.public_summary,
                },
                event.conversation_id,
                event.correlation_id,
            )
        elif event.kind is BrainEventKind.COMPLETED:
            outcome = await self.outcomes.retain(conversation_id=event.conversation_id, correlation_id=event.correlation_id,
                                                 work_id=event.work_id, text=event.public_summary, kind=OutcomeKind.WORK_RESULT,
                                                 dependency_known=self._work_owners.get((event.conversation_id, event.work_id), event.correlation_id) == event.correlation_id)
            async with self._lock:
                if await self._stale_work_event(event):
                    return
                self._work_owners.pop((event.conversation_id, event.work_id), None)
                state = self._revise_work(event.conversation_id, complete=event.work_id)
            # Mesure 6. Un travail qui se termine sans avoir jamais progressé
            # publiquement n'a pas de mesure 5 : sa marque est abandonnée, pas
            # fermée sur la fin, sinon les deux chiffres seraient le même.
            self._latency.measure(
                LATENCY_WORK_COMPLETED,
                work_key,
                kind=BRAIN_WORK_COMPLETED_LATENCY_KIND,
                data={
                    "conversation_id": event.conversation_id,
                    "correlation_id": event.correlation_id,
                    "work_id": event.work_id,
                },
            )
            self._latency.forget(LATENCY_FIRST_PUBLIC_PROGRESS, work_key)
            event_id = self._record_work(ConversationEventType.BRAIN_WORK_COMPLETED, event, work_id=event.work_id,
                                         content=event.public_summary, trace_kind=BRAIN_BACKEND_TASK_RESULT_KIND)
            self._diagnostics.emit(
                BRAIN_BACKEND_TASK_RESULT_KIND,
                "backend task completed",
                data={"conversation_id": event.conversation_id,
                      "correlation_id": event.correlation_id,
                      "work_id": event.work_id, "status": "completed", **journal_ref(event_id)},
            )
            await self._publish(
                BRAIN_WORK_COMPLETED,
                {
                    "work_id": event.work_id,
                    "job_id": None,
                    "result_ref": outcome.id if outcome else None,
                    "public_summary": event.public_summary,
                    "speech_pending": bool(event.speech_pending),
                },
                event.conversation_id,
                event.correlation_id,
            )
        else:  # BrainEventKind.FAILED
            await self.outcomes.retain(conversation_id=event.conversation_id, correlation_id=event.correlation_id,
                                       work_id=event.work_id, text=event.public_summary,
                                       kind=OutcomeKind.WORK_RESULT, status=OutcomeStatus.FAILED,
                                       dependency_known=self._work_owners.get((event.conversation_id, event.work_id), event.correlation_id) == event.correlation_id)
            async with self._lock:
                if await self._stale_work_event(event):
                    return
                self._work_owners.pop((event.conversation_id, event.work_id), None)
                state = self._revise_work(event.conversation_id, drop=event.work_id)
            # Une panne n'est pas une durée d'exécution : mesurer un travail qui
            # a échoué mélangerait deux populations dans le même chiffre.
            self._latency.forget(LATENCY_FIRST_PUBLIC_PROGRESS, work_key)
            self._latency.forget(LATENCY_WORK_COMPLETED, work_key)
            error_class = safe_error_class(event.error)
            event_id = self._record_work(ConversationEventType.BRAIN_WORK_FAILED, event, work_id=event.work_id,
                                         content=event.public_summary,
                                         attributes={"error_class": error_class} if error_class else None,
                                         trace_kind=BRAIN_BACKEND_TASK_RESULT_KIND)
            self._diagnostics.emit(
                BRAIN_BACKEND_TASK_RESULT_KIND,
                "backend task failed",
                data={"conversation_id": event.conversation_id,
                      "correlation_id": event.correlation_id,
                      "work_id": event.work_id, "status": "failed", **journal_ref(event_id)},
            )
            await self._publish(
                BRAIN_WORK_FAILED,
                {
                    "work_id": event.work_id,
                    "job_id": None,
                    "error_class": _stable_error_class(event.error),
                    "public_summary": event.public_summary,
                    "speech_pending": bool(event.speech_pending),
                },
                event.conversation_id,
                event.correlation_id,
            )
            # Correction d'orchestrateur A : un backend peut rapporter un échec
            # prononçable sans émettre lui-même de parole. C'est à Core de
            # décider qu'il faut le dire, pas à l'ordonnanceur vocal.
            await self._speak_failure(
                conversation_id=event.conversation_id,
                correlation_id=event.correlation_id,
                work_id=event.work_id,
                public_summary=event.public_summary,
            )

        if state is not None:
            await self._publish(BRAIN_STATE_UPDATED, state.to_public_payload(), event.conversation_id, event.correlation_id)

    async def _stale_work_event(self, event: BrainEvent) -> bool:
        """An old producer cannot retarget a newer reuse of its work name.

        A newer Core turn may explicitly designate still-running older work.
        With missing provenance that distinction is unknown, hence refused.
        Called under the state lock; outcomes are retained before terminal use.
        """
        owner = self._work_owners.get((event.conversation_id, event.work_id))
        if owner is None or owner == event.correlation_id:
            return False
        source = await self.outcomes.source(event.conversation_id, event.correlation_id)
        owned_source = await self.outcomes.source(event.conversation_id, owner)
        if source is not None and owned_source is not None and source.intent_epoch > owned_source.intent_epoch:
            return False
        self._diagnostics.emit("core.brain.stale_work_observation", "work observation cannot target this generation", data={
            "conversation_id": event.conversation_id, "correlation_id": event.correlation_id,
            "work_id": event.work_id, "owner_correlation_id": owner,
            "event_kind": event.kind.value, "reason": "older_or_unknown_source"})
        return True

    def _claim_work(self, event: BrainEvent) -> None:
        """Rattacher une nouvelle activation au tour, sous `_lock`."""

        if event.work_id and event.work_id not in self.working_state(event.conversation_id).active_work_ids:
            self._work_owners[(event.conversation_id, event.work_id)] = event.correlation_id
            self._cancelled_work.get(event.conversation_id, set()).discard(event.work_id)

    # -- révision d'intention -----------------------------------------------

    async def _supersede_work(self, event: BrainEvent) -> None:
        """Déclarer périmée la parole en file d'un travail, sans l'arrêter.

        Moitié non destructrice de la révision : le travail reste actif — il
        est donc republié dans `retained_work_ids` — mais ce qui attendait
        d'être dit à son sujet ne décrit plus l'intention courante. C'est
        exactement la Décision 31 appliquée à un travail précis : on périme, on
        ne rejoue pas, et on ne réécrit pas la phrase à la place du cerveau.

        Un travail déjà annulé n'est pas supersédable : il n'y a plus rien à
        périmer, et republier son identifiant ferait croire qu'il tourne.

        La révision est incrémentée bien qu'aucun champ de l'état public ne
        change : la révision **est** le message. Elle est donc annoncée par
        `brain.intent.revised` seul, sans `brain.state.updated` qui répéterait
        une charge utile identique sans dire ce qui a bougé.
        """

        work_id = str(event.work_id)  # garanti non vide par BrainEvent
        async with self._lock:
            if await self._stale_work_event(event):
                return
            if work_id in self._cancelled_work.get(event.conversation_id, ()):
                return
            owner = self._work_owners.get((event.conversation_id, work_id), event.correlation_id)
            await self.outcomes.repository.invalidate_brain_dependency(event.conversation_id, SpeechDependency(work_id, owner))
            current = self.working_state(event.conversation_id)
            previous_revision = current.revision
            state = self._revise(event.conversation_id)
            retained = tuple(item for item in state.active_work_ids if item != work_id)
        await self._publish_revision(
            BrainIntentRevision(
                conversation_id=event.conversation_id,
                revision=state.revision,
                previous_revision=previous_revision,
                superseded_work_ids=(work_id,),
                retained_work_ids=retained,
            ),
            correlation_id=event.correlation_id,
        )

    async def _cancel_work(self, event: BrainEvent) -> None:
        """Arrêter un travail sur décision explicite du cerveau, et lui seul.

        Seule voie d'annulation du projet : ni une interruption de la parole,
        ni un nouveau tour utilisateur ne retirent du travail (spec section 12,
        point 9). L'appelant a nommé un `work_id` ; rien d'autre n'est touché.

        Idempotente : annuler deux fois le même travail ne produit qu'une
        révision. Sans cela, un cerveau bavard ferait avancer les numéros de
        révision sans qu'aucun changement ne leur corresponde.
        """

        work_id = str(event.work_id)  # garanti non vide par BrainEvent
        async with self._lock:
            if await self._stale_work_event(event):
                return
            cancelled = self._cancelled_work.setdefault(event.conversation_id, set())
            if work_id in cancelled:
                return
            owner = self._work_owners.get((event.conversation_id, work_id), event.correlation_id)
            await self.outcomes.repository.invalidate_brain_dependency(event.conversation_id, SpeechDependency(work_id, owner))
            cancelled.add(work_id)
            self._work_owners.pop((event.conversation_id, work_id), None)
            # Un travail annulé n'aboutira pas : ses deux mesures sont
            # abandonnées, pas fermées.
            work_key = self._work_latency_key(event.conversation_id, work_id)
            self._latency.forget(LATENCY_FIRST_PUBLIC_PROGRESS, work_key)
            self._latency.forget(LATENCY_WORK_COMPLETED, work_key)
            current = self.working_state(event.conversation_id)
            previous_revision = current.revision
            retained = tuple(item for item in current.active_work_ids if item != work_id)
            state = self._revise(event.conversation_id, active_work_ids=retained)
        job_ids = await self._cancel_jobs(work_id)
        event_id = self._record_work(ConversationEventType.BRAIN_WORK_CANCELLED, event, work_id=work_id,
                                     trace_kind=BRAIN_WORK_CANCELLED_KIND)
        self._diagnostics.emit(
            BRAIN_WORK_CANCELLED_KIND,
            "travail annulé sur décision explicite du cerveau",
            level="info",
            data={
                "conversation_id": event.conversation_id,
                "correlation_id": event.correlation_id,
                "work_id": work_id,
                "job_ids": list(job_ids),
                "retained_work_ids": list(retained),
                **journal_ref(event_id),
            },
        )
        self._diagnostics.emit(
            BRAIN_BACKEND_TASK_RESULT_KIND,
            "backend task cancelled",
            data={"conversation_id": event.conversation_id,
                  "correlation_id": event.correlation_id,
                  "work_id": work_id, "status": "cancelled"},
        )
        await self._publish_revision(
            BrainIntentRevision(
                conversation_id=event.conversation_id,
                revision=state.revision,
                previous_revision=previous_revision,
                cancelled_work_ids=(work_id,),
                retained_work_ids=retained,
            ),
            correlation_id=event.correlation_id,
        )
        # L'annulation retire un identifiant de `active_work_ids` : là, l'état
        # public change vraiment, donc il est republié.
        await self._publish(BRAIN_STATE_UPDATED, state.to_public_payload(), event.conversation_id, event.correlation_id)

    async def _cancel_jobs(self, work_id: str) -> tuple[str, ...]:
        """Répercuter l'annulation sur le travail exécutable, s'il y en a.

        Une absence d'exécuteur ou un échec d'annulation ne doit pas empêcher
        la révision d'être publiée : la décision du cerveau reste vraie, et un
        job qui survit doit être visible au diagnostic plutôt que de faire
        échouer le tour en cours.
        """

        if self._jobs is None:
            return ()
        try:
            return tuple(await self._jobs.cancel_work(work_id) or ())
        except Exception as exc:
            self._diagnostics.emit(
                BRAIN_WORK_CANCEL_FAILED_KIND,
                "annulation du travail exécutable en échec",
                level="error",
                data={
                    "work_id": work_id,
                    "error": f"{type(exc).__name__}: {exc}",
                },
            )
            return ()

    async def _publish_revision(self, revision: BrainIntentRevision, *, correlation_id: str) -> None:
        await self._publish(
            BRAIN_INTENT_REVISED,
            revision.to_payload(),
            revision.conversation_id,
            correlation_id,
        )

    async def _publish_speech(self, event: BrainEvent) -> None:
        """Publier une demande de parole, réancrée sur la corrélation du tour.

        Le backend peut fabriquer une `SpeechRequest` avec sa propre corrélation ;
        l'orchestrateur impose celle du tour, sans quoi la parole ne serait plus
        rattachable à ce que l'utilisateur a dit.
        """

        speech: SpeechRequest = event.speech  # garanti non nul par BrainEvent
        if speech.correlation_id != event.correlation_id:
            speech = replace(speech, correlation_id=event.correlation_id)
        emission = await self._emit_speech(speech)
        if event.revalidates:
            # Lien explicite de réémission (Décision 48) : jamais déduit du texte.
            self._note_revalidation(event, speech, emission.published)

    async def _emit_speech(self, speech: SpeechRequest, *, origin: str = "speech",
                           trace_kind: str | None = None) -> _SpeechEmission:
        """Appliquer la politique de parole de Core, puis publier.

        La porte de parole des Boards (première porte, puis seconde juste avant
        la publication) retient la parole d'un Board qui n'a pas la parole :
        raison `inactive_board`. `origin` nomme l'appelant dans cette trace.

        Deux règles, toutes deux du ressort du cerveau et non de la surface :

        - une parole **transitoire** (progression, accusé) part toujours avec
          une échéance. Sans elle, rien ne la périme hors révision d'intention
          ou trou de flux, et une étape depuis longtemps dépassée reste
          prononçable (Décision 31). Une échéance déjà fixée par le backend est
          respectée : il en sait plus que la valeur par défaut.
        - une question devient un point ouvert de l'état de travail, sans
          fermer le travail en cours : l'utilisateur peut y répondre pendant que
          le travail continue.

        `trace_kind` : ligne de journal que l'appelant écrit pour cette parole
        (jointure `[conversation_id, speech_id]` du `brain.speech.requested`).
        Rend si la parole a été publiée, l'identifiant de l'évènement (`None`
        si Core n'enregistre pas d'évènements) ou la raison du non-publié.
        """

        # Retain a result before any presentation filter. Backend-authored
        # source/outcome IDs are not authority; Core resolves the actual turn.
        outcome = None
        ambiguous_dependency = self._work_owners.get((speech.conversation_id, speech.work_id), speech.correlation_id) != speech.correlation_id
        if speech.kind in (SpeechKind.RESULT, SpeechKind.ERROR):
            outcome = await self.outcomes.retain(conversation_id=speech.conversation_id, correlation_id=speech.correlation_id,
                                                 work_id=speech.work_id, text=speech.text, kind=OutcomeKind.SPEECH_RESULT,
                                                 status=OutcomeStatus.FAILED if speech.kind is SpeechKind.ERROR else OutcomeStatus.COMPLETED,
                                                 dependency_known=not ambiguous_dependency)
        if await self._text_only(speech.conversation_id, speech.correlation_id):
            # Disposition `text_channel` (docs/chat.md) : après la rétention, l'issue
            # est déjà publiée au Chat ; avant la porte des Boards, rien n'est dit.
            self._diagnostics.emit(
                BRAIN_SPEECH_WITHHELD_TEXT_CHANNEL_KIND, "parole retenue : le tour a été écrit au Chat",
                level="info", data={"conversation_id": speech.conversation_id,
                                    "correlation_id": speech.correlation_id, "speech_id": speech.id,
                                    "kind": speech.kind.value})
            return _SpeechEmission(False, None, SPEECH_WITHHELD_TEXT_CHANNEL)
        gate = await self._speech_gate(speech.conversation_id, origin=origin, speech_id=speech.id,
                                       correlation_id=speech.correlation_id)
        if gate.withheld:
            # Après la rétention : le résultat d'un Board de fond reste une
            # issue durable, que son cerveau retrouvera au retour sur ce Board.
            return _SpeechEmission(False, None, SPEECH_WITHHELD_INACTIVE_BOARD)
        source = outcome.source if outcome else await self.outcomes.source(speech.conversation_id, speech.correlation_id, speech.work_id)
        if ambiguous_dependency or (speech.work_id and source is not None and not source.dependencies):
            self._diagnostics.emit("core.brain.speech_deferred", "work name has ambiguous presentation dependency", data={
                "conversation_id": speech.conversation_id, "correlation_id": speech.correlation_id,
                "speech_id": speech.id, "outcome_id": outcome.id if outcome else None,
                "reason": "ambiguous_work_dependency"})
            return _SpeechEmission(False, None, "ambiguous_work_dependency")
        try:
            chunks = speech.chunks or semantic_text_spans(speech.text)
        except ValueError:
            # The public result is already durable. Presentation capacity is
            # not a backend execution failure and never justifies truncation.
            self._diagnostics.emit("core.brain.speech_deferred", "speech exceeds semantic presentation capacity", data={
                "conversation_id": speech.conversation_id, "correlation_id": speech.correlation_id,
                "speech_id": speech.id, "outcome_id": outcome.id if outcome else None,
                "reason": "semantic_chunk_capacity"})
            return _SpeechEmission(False, None, "semantic_chunk_capacity")
        speech = replace(speech, source=source, outcome_id=outcome.id if outcome else None,
                         chunks=chunks)
        invalidated = await self.outcomes.repository.list_invalidated_brain_dependencies(speech.conversation_id)
        dependency = SpeechDependency(speech.work_id, speech.correlation_id) if speech.work_id else None
        # Course « le résultat arrive au moment de la révision » : la tâche du
        # tour précédent peut être en train d'émettre la parole d'un travail que
        # le cerveau vient d'annuler. Elle est retenue ici, sans attendre que la
        # surface la filtre — l'ordonnanceur vocal ne verrait qu'une phrase
        # légitime, et la Décision 13 lui interdit d'en juger le contenu.
        if dependency is not None and dependency in invalidated:
            self._diagnostics.emit(
                BRAIN_SPEECH_DROPPED_KIND,
                "parole abandonnée : son travail a été annulé par le cerveau",
                level="info",
                data={
                    "conversation_id": speech.conversation_id,
                    "correlation_id": speech.correlation_id,
                    "speech_id": speech.id,
                    "work_id": speech.work_id,
                    "kind": speech.kind.value,
                },
            )
            return _SpeechEmission(False, None, "work_cancelled")

        speech = speech.with_default_ttl(self._transient_speech_ttl_s)
        if speech.kind is not SpeechKind.ERROR:
            # Décision 44 : le cerveau s'adresse à l'utilisateur sur ce tour —
            # il répond, il questionne, il annonce ce qu'il fait. C'est qu'il
            # l'a pris pour lui. Une parole d'**erreur** est exclue : une panne
            # de l'agent ne dit rien de l'adressage. La promotion passe avant
            # `_revise_question`, sinon elle effacerait la question que le
            # cerveau vient de poser sur ce tour-là.
            await self._promote_uncertain_turn(speech.correlation_id)
        # Seconde porte (B1) : plus aucun `await` d'ici à la publication. Une
        # bascule validée pendant les attentes ci-dessus a déplacé l'autorité ;
        # la parole est alors retenue, l'issue durable reste retenue.
        if self._late_withheld(gate, speech.conversation_id, origin=origin, speech_id=speech.id,
                               correlation_id=speech.correlation_id):
            return _SpeechEmission(False, None, SPEECH_WITHHELD_INACTIVE_BOARD)
        if speech.kind is SpeechKind.ERROR:
            self._error_spoken.add(speech.correlation_id)
        # Après la promotion : celle-ci sera remise au cerveau si une nouvelle
        # intention s'impose avant qu'elle soit dite (Décision 48), avec ou sans
        # `work_id`. Une parole transitoire a déjà son échéance.
        self._track_presentation(speech)
        event_id = self._record_speech_requested(speech, trace_kind=trace_kind)
        await self._publish(BRAIN_SPEECH_REQUESTED, speech.to_payload(), speech.conversation_id, speech.correlation_id)
        if speech.kind is SpeechKind.QUESTION:
            # Après la publication (et non avant) : une question retenue par la
            # seconde porte n'ouvre pas de point dans l'état de travail.
            async with self._lock:
                state = self._revise_question(speech.conversation_id, speech.text)
            if state is not None:
                await self._publish(BRAIN_STATE_UPDATED, state.to_public_payload(), speech.conversation_id,
                                    speech.correlation_id)
        return _SpeechEmission(True, event_id, None)

    def _record(self, event_type: ConversationEventType, *, conversation_id: str, source_ids: tuple[str, ...],
                occurred_at, **fields) -> str | None:
        """Enqueue one Brain conversation event (never awaits, never raises); returns its id or None."""

        return self._conversation_events.record(event_type, producer=PRODUCER_BRAIN_SERVICE,
                                                conversation_id=conversation_id, source_ids=source_ids,
                                                occurred_at=occurred_at, **fields)

    async def _publish(self, message_type: str, payload: dict, conversation_id: str, correlation_id: str) -> None:
        if message_type in (BRAIN_TURN_ACCEPTED, BRAIN_INTENT_REVISED):
            source = await self.outcomes.source(conversation_id, correlation_id)
            payload = {**payload, **await self.outcomes.context(conversation_id),
                       "source": source.to_payload() if source else None}
        await self._events.publish(
            ProtocolEnvelope(
                message_type=message_type,
                payload=payload,
                correlation_id=correlation_id,
                conversation_id=conversation_id,
            )
        )


def _takes_keyword(callback: object, name: str) -> bool:
    """Le rappel accepte-t-il le mot-clé `name` ? (rappels d'avant la V1.2 Slice 03 : non, appelés sans.)"""

    try:
        parameters = inspect.signature(callback).parameters  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False
    parameter = parameters.get(name)
    return (parameter is not None and parameter.kind in {inspect.Parameter.POSITIONAL_OR_KEYWORD,
                                                         inspect.Parameter.KEYWORD_ONLY}) or any(
        item.kind is inspect.Parameter.VAR_KEYWORD for item in parameters.values())
