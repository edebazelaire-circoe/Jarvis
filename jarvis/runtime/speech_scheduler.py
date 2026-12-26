from __future__ import annotations

import asyncio
import re
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
import time
import uuid

from jarvis.core.conversation_event_emitter import PRODUCER_BRAIN_SERVICE, journal_ref, journal_trace, safe_error_class
from jarvis.core.interaction_mode import INTERACTION_MODE_CHANGED
from jarvis.core.speech_authority import BOARD_VOICE_BINDING_CHANGED
from jarvis.core.latency import FIRST_BRAIN_AUDIO as LATENCY_FIRST_BRAIN_AUDIO, LatencyTracker
from jarvis.core.v2_services import SystemClock
from jarvis.domain.speech_bridge import EVENT_INTERRUPT_REASON, parse_event_interrupt_work_id
from jarvis.domain.v2 import (
    SPEECH_DELIVERY_PARTIAL,
    TRANSIENT_SPEECH_KINDS,
    PlaybackCursor,
    ProtocolEnvelope,
    SpeechKind,
    SpeechPriority,
    SpeechProvenance,
    SpeechRequest,
)
from jarvis.runtime.floor_guard import AnnouncementHold, HOLD_AFTER_PERSON_S, subject_of
from jarvis.domain.speech_bridge import (
    is_opening_work_id, is_progress_work_id, opening_recap_work_id, parse_publication_work_id,
)
from jarvis.domain.reflex_policy import ReflexAction, ReflexDecision, decide_reflex
from jarvis.domain.voice_frontend import VoiceReflexRequest
from jarvis.domain.speech_presentation import (
    SpeechCandidateStatus, SpeechChunk, SpeechDependency, SpeechSource, presentation_chunk_ids, semantic_text_spans,
    single_output_spans,
)
from jarvis.domain.conversation_events import ConversationEventType, EventShape, event_shape
from jarvis.ports.v2 import Clock, ConversationEventRecorder, RealtimeOutputControl, supports_reflex
from jarvis.runtime.conversation_event_forwarder import PRODUCER_SPEECH_SCHEDULER, optional_id, public_text
from jarvis.runtime.journal import RuntimeJournal
from jarvis.domain.interaction_mode import DEFAULT_INTERACTION_MODE
from jarvis.runtime.interaction_mode_observer import InteractionModeObserver
from jarvis.runtime.output_admission import OutputAdmission, OutputAdmissionState
from jarvis.runtime.presentation_speech_gate import NO_FILLER_REASON, PresentationSpeechGate
from jarvis.runtime.conversation_presentation import ConversationCandidate
from jarvis.domain.voice_frontend import VoiceConversationRequest
from jarvis.domain.voice_playback import (
    FLOOR_DECIDED,
    FLOOR_DECISIONS,
    FLOOR_TAKEN,
    FLOOR_WHILE,
    LIVE_OUTPUT_AUDIBLE,
    LIVE_OUTPUT_QUIESCENT,
)

# Types d'événements Core consommés ici. Ils sont repris de `brain_service`
# sous forme de littéraux : le runtime ne doit pas importer `jarvis.core`
# pour connaître un nom de canal, et le contrat de transport est
# `docs/handoff-realtime-brain/docs/05-event-contracts.md`, pas un module.
BRAIN_SPEECH_REQUESTED = "brain.speech.requested"
#: Marqueur, dans le travail affiché, d'une parole de résultat encore attendue (l'orbe reste « en réflexion »).
RESULT_SPEECH_PREFIX = "result_speech:"
#: Au plus ce temps après la fin du tour du PA : la parole du résultat n'est pas venue, l'orbe repasse à l'écoute.
RESULT_SPEECH_WAIT_S = 60.0
BRAIN_TURN_ACCEPTED = "brain.turn.accepted"
BRAIN_STATE_UPDATED = "brain.state.updated"
BRAIN_INTENT_REVISED = "brain.intent.revised"
BRAIN_WORK_STARTED = "brain.work.started"
BRAIN_WORK_COMPLETED = "brain.work.completed"
BRAIN_WORK_FAILED = "brain.work.failed"
# Revalidation de la présentation (Décision 48, `docs/conversation-events.md`,
# « Presentation revalidation ») : Core liste les formulations qu'il remet au
# cerveau, puis rend un verdict par `speech_id` à la fin d'un tour réussi.
BRAIN_PRESENTATION_HANDED = "brain.presentation.handed"
BRAIN_PRESENTATION_VERDICT = "brain.presentation.verdict"
# Interruption unifiée (Slice 05) : tour `uncertain` soldé sans que le cerveau
# l'ait pris (récusation, réponse vide, échec, annulation).
BRAIN_TURN_UNPROMOTED = "brain.turn.unpromoted"
VERDICT_REVALIDATED = "revalidated_as"
VERDICT_NOT_REVALIDATED = "not_revalidated"
BRAIN_EVENT_PREFIX = "brain."
# Contexte discret de Speech (maestro-brains-v1, Slice 03, `docs/maestro-brains.md` § Pont Voice / Speech) : Core le
# publie (`BrainOrchestrator.announce_context`) ; il entre dans la séance par `append_briefing`, jamais par la parole.
BRAIN_CONTEXT_REQUESTED = "brain.context.requested"
SPEECH_BRIEFING_APPENDED = "voice.speech.briefing_appended"
SPEECH_BRIEFING_FAILED = "voice.speech.briefing_failed"
SPEECH_BRIEFING_UNSUPPORTED = "voice.speech.briefing_unsupported"
SPEECH_BRIEFING_DROPPED = "voice.speech.briefing_dropped"
#: Candidat de Speech qui reprend le récapitulatif du jour (`recap:resume:<date>`) : déjà dans le contexte d'ouverture.
RECAP_CANDIDATE_PREFIX = "recap:"
#: Borne d'un contexte discret accepté (même borne qu'un `VoiceTextUpdate`).
MAX_BRIEFING_TEXT = 8192
#: Un complément d'accueil non commencé après ce délai n'est plus dit (la conversation a avancé).
OPENING_RECAP_TTL_S = 45.0
# Évènement de l'écran qui interrompt Maestro (Slice 13 agent-delegation-module-v1, `docs/symphonia-assistant-mode.md`
# § 7 ter) : la parole de prise d'acte (`work_id` `event_interrupt:…`) coupe d'abord Maestro, puis passe.
SPEECH_EVENT_INTERRUPT = "voice.event_interrupt"
SPEECH_EVENT_INTERRUPT_FAILED = "voice.event_interrupt_failed"

# Télémétrie de livraison (docs/05, section « Voice delivery telemetry »).
# Journal local uniquement : Core n'a pas besoin de savoir ce que le
# haut-parleur a fait, et la Décision 27 dit que `RuntimeJournal` est le
# support d'observabilité de ce dépôt.
SPEECH_QUEUED = "voice.speech.queued"
SPEECH_DISPATCHED = "voice.speech.dispatched"
SPEECH_STARTED = "voice.speech.started"
SPEECH_COMPLETED = "voice.speech.completed"
SPEECH_INTERRUPTED = "voice.speech.interrupted"
SPEECH_EXPIRED = "voice.speech.expired"
SPEECH_SUPERSEDED = "voice.speech.superseded"
SPEECH_IGNORED = "voice.speech.ignored"
#: Rebind de Voice sur la conversation du Board qui a la parole (Slice 04b).
BOARD_REBIND_REQUESTED = "voice.board.rebind_requested"
BOARD_REBIND_DRAINED = "voice.board.rebind_drained"
SPEECH_TURN_ABANDONED = "voice.speech.turn_abandoned"
SPEECH_DECIDED = "voice.speech.presentation_decided"
SPEECH_ERROR_WITHHELD = "voice.speech.error_withheld"
#: Accueil de la première séance (`greet`) jamais mis en file : Core n'a pas
#: annoncé d'intention courante avant son échéance.
SPEECH_GREETING_DROPPED = "voice.speech.greeting_dropped"
#: Passé ce délai, l'accueil ne répond plus au réveil qui l'a demandé.
GREETING_TTL_S = 8.0
#: Compte rendu de fin de tâche (`announce_missed_result`) jamais mis en file : Core n'a pas
#: annoncé d'intention courante avant l'échéance.
SPEECH_MISSED_RESULT_DROPPED = "voice.speech.missed_result_dropped"
#: Une fois la séance rouverte pour lui, un compte rendu attend l'intention courante de Core au plus ce délai.
MISSED_RESULT_TTL_S = 20.0
# Verdict de Core qui ne trouve rien à retirer (parole déjà tentée, inconnue ou
# déjà soldée) : rien ne change, mais c'est dit.
SPEECH_VERDICT_IGNORED = "voice.speech.verdict_ignored"
#: Raison de l'état non éligible d'une formulation retenue pour le cerveau.
HELD_FOR_BRAIN = "held_for_brain"
# Interruption unifiée (Slice 05, `docs/ARCHITECTURE.md` « Speech, interruption
# and work ») : l'utilisateur a pris la parole (barge-in accepté, pendant la
# parole ou la réflexion). Rien ne démarre avant la décision d'adressage de son
# tour ; `FLOOR_TAKEN_REASON` est la raison de l'état non éligible de ce gel.
FLOOR_TAKEN_REASON = "floor_taken"
SPEECH_FLOOR_TAKEN = "voice.floor_taken"
SPEECH_FLOOR_RELEASED = "voice.floor_released"
#: Décisions du bridge qui rendent la file telle quelle. `addressed` et
#: `uncertain` ne dégèlent pas : l'intention nouvelle de Core le fera.
FLOOR_RELEASING_DECISIONS = frozenset({"noise", "unaddressed", "rejected"})
# Solde explicite d'une parole durable qui meurt sans avoir été tentée. Une
# réponse ne disparaît jamais en silence : ou elle est dite, ou cette ligne dit
# qui l'a retirée et ce qu'elle contenait.
SPEECH_ABANDONED = "voice.speech.abandoned"
# Tour adressé de PRESENTATION (Slices 10 et 11) : ce qui a empêché un tour
# d'être ouvert, livré ou clarifié. Une seule nature pour les trois, parce que
# le `code` dit lequel et qu'un opérateur cherche « le tour adressé a raté »
# avant de chercher « à quelle étape ».
PRESENTATION_TURN_FAILED = "voice.presentation.turn_failed"

#: La question posée quand deux ressources préparées sont également ancrées.
#: Une constante, pas une rédaction : il n'y a rien à écrire, seulement à
#: demander laquelle — et le modèle n'a aucun moyen de la remplacer.
CLARIFICATION_TEXT = "Il y a plusieurs éléments prêts sur ce sujet. Lequel voulez-vous voir ?"

# Accusé de réception de la surface (mode continu) : proposé par le bridge après
# un tour adressé, prononcé seulement si le cerveau n'a encore rien dit.
REFLEX_STARTED = "voice.reflex.started"
REFLEX_SKIPPED = "voice.reflex.skipped"
REFLEX_DECIDED = "voice.reflex.decided"

# Mesure 3 des six de `docs/04-testing-and-quality.md` : de la demande de parole
# du cerveau au premier bloc audio réellement rendu. Elle se joint par
# `speech_id`. Les deux bornes sont prises dans ce processus — la réception de
# la demande, pas son émission par Core — donc le transport Core → Voice n'y est
# pas compté, et une horloge monotone reste valable.
LATENCY_FIRST_BRAIN_AUDIO_KIND = "voice.latency.first_brain_audio"

# Diagnostics propres à l'ordonnanceur : ils ne décrivent pas le sort d'une
# demande de parole mais celui du flux qui les transporte.
STREAM_CLOSED = "voice.speech.stream_closed"
STREAM_FAILED = "voice.speech.stream_failed"
REVISION_GAP = "voice.speech.revision_gap"
OUTPUT_STALLED = "voice.speech.output_stalled"
# Live end of speech (Slice 02): a speech released because none of its audio was
# observed within `live_first_audio_timeout_s`. Neither completed nor interrupted:
# its own terminal line, candidate status and conversation event.
SPEECH_UNCONFIRMED = "voice.speech.unconfirmed"
PERSIST_FAILED = "voice.speech.persist_failed"
SPEAK_FAILED = "voice.speech.speak_failed"
PRODUCER_FAILED = "voice.conversation_events.producer_failed"

# Conversation Events (handoff conversation-observability, Slice 03b). Mouth
# events are recorded where the matching journal line is written, and that line
# carries `conversation_event_id` (`docs/conversation-events.md`). Memory is
# bounded like `_seen_speech_ids`.
_T = ConversationEventType

#: « Le bridge n'a pas ouvert ce tour » (Slice 04, P3). Distinct de `None`, qui
#: veut dire « ouvert par le bridge, autorisé sans plan » : dans ce cas-là,
#: rouvrir consommerait une fenêtre qui n'appartient plus à ce tour.
_NOT_OPENED = object()
MAX_MOUTH_EVENT_MEMORY = 4096

# Une progression ou un accusé sont vrais à l'instant où le cerveau les rédige
# et faux dès que l'intention change ou qu'un trou s'ouvre dans le flux. Un
# résultat, une erreur ou une question restent, eux, de la vérité que seul le
# cerveau peut retirer (Décisions 14 et 16) : la surface ne les jette jamais.
#
# La liste vient du domaine : Core l'utilise pour dater la péremption, cet
# ordonnanceur pour jeter ce qui n'est plus vrai. Deux copies divergeraient.
TRANSIENT_KINDS = TRANSIENT_SPEECH_KINDS

# How the mouth concluded a delivery (`voice.speech.completed`.completion_basis).
COMPLETION_PROVIDER_DONE = "provider_response_done"
COMPLETION_LOCAL_QUIESCENCE = "local_quiescence"
COMPLETION_UNCONFIRMED = "unconfirmed"
#: Pauses between sentences of one Live speech kept as values on its completion
#: (count and max cover all of them): bounded journal volume, no line per pause.
LIVE_PAUSES_KEPT = 8
#: A drain shorter than this between two audio writes is block jitter, not a
#: pause: GPT-Live streams one 100 ms block every 100 ms, and the device may
#: drain between two of them (the grace exists for that). Not counted.
LIVE_PAUSE_FLOOR_MS = 150


def live_pause_fields(active: "_ActiveSpeech") -> dict[str, object]:
    """Bounded pause evidence of a Live speech ended by local quiescence (Slice 06)."""
    return {"live_pause_count": active.live_pause_count, "live_pause_max_ms": active.live_pause_max_ms,
            "live_pauses_ms": list(active.live_pauses_ms)}


@dataclass(slots=True)
class _Floor:
    """L'utilisateur tient la parole : la file est gelée jusqu'à la décision de son tour."""

    floor_id: str
    while_: str
    since: float  # horloge de boucle
    correlation_id: str | None = None
    #: Dernière décision du bridge qui ne dégèle pas d'elle-même (`addressed`,
    #: `uncertain`) : la bouche attend alors l'intention nouvelle de Core.
    decision: str | None = None
    #: Corrélation du tour que la décision `addressed` / `uncertain` a envoyé à Core.
    decided_correlation_id: str | None = None
    deadline: asyncio.TimerHandle | None = None


@dataclass(slots=True)
class _ActiveSpeech:
    """Sortie vocale du cerveau en cours, du `speak()` à sa fin constatée.

    Fin constatée : `response.done` de cette sortie, ou, sur une surface sans
    fin de sortie (Live), audio entendu puis quiescence locale stable
    (`completion_basis`).

    Possédée par la boucle de livraison ; renseignée par les notifications que
    le bridge lui transmet. Toutes ces écritures ont lieu dans la même boucle
    asyncio, sans point de suspension entre lecture et écriture : aucun verrou
    n'est pris, et cette invariante doit être revue si un jour deux tâches
    pilotaient la même session.
    """

    request: SpeechRequest | ConversationCandidate
    output_id: str
    done: asyncio.Event = field(default_factory=asyncio.Event)
    status: str = "unknown"
    # Coupée par la parole de l'utilisateur, et ce qui en a été entendu. Le
    # statut du fournisseur ne suffit pas : `cancelled` peut aussi venir d'un
    # échec, et lui seul ne dit pas combien de millisecondes ont été jouées.
    interrupted: bool = False
    played_ms: int = 0
    admission: OutputAdmission | None = None
    # Live end of speech (surface without output final, Slice 02). The bridge
    # relays audio resumptions and device quiescences; none names this output.
    completion_basis: str | None = None
    audio_heard: bool = False
    heard: asyncio.Event = field(default_factory=asyncio.Event)
    quiescent_at: float | None = None
    grace: asyncio.TimerHandle | None = None
    release_after_quiescence_ms: float | None = None
    # Silent gaps inside this speech that audio ended (a grace restarted), in ms,
    # first `LIVE_PAUSES_KEPT` kept; count and max cover them all (Slice 06).
    live_pauses_ms: list[int] = field(default_factory=list)
    live_pause_count: int = 0
    live_pause_max_ms: int = 0


@dataclass(slots=True)
class _Candidate:
    request: SpeechRequest
    status: SpeechCandidateStatus
    reason: str
    chunk: SpeechChunk


@dataclass(slots=True)
class _Reflex:
    """Accusé de réception en attente : dû à `due`, caduc après `expires`.

    Échéances en temps de boucle asyncio (`loop.time()`) : ce sont des délais
    à attendre, pas des dates à comparer à celles du cerveau.
    """

    transcript: str
    correlation_id: str
    avoid: tuple[str, ...]
    due: float
    expires: float
    requested: float
    next_check: float
    output_id: str | None = None
    admission: OutputAdmission | None = None


#: Délais de sortie prolongés tant que le haut-parleur lit encore (surface sans fin de sortie).
MAX_BUSY_EXTENSIONS = 8


class SpeechScheduler:
    """Décide ce que la surface vocale dit maintenant, et le fait dire une fois.

    Propriété
    ---------
    - L'ordonnanceur possède la file de parole du cerveau et la sortie vocale
      qu'il a déclenchée. Il ne possède ni le micro (au bridge), ni le travail
      du cerveau (à Core), ni le texte (au cerveau : il n'en réécrit jamais un
      mot, Décision 13).
    - Sa durée de vie est celle du **transport vocal ACTIF**, pas celle du
      travail. `PersistentVoiceRuntime` le démarre juste avant le bridge et
      l'arrête au mute. Le travail lui survit dans Core (Décision 11), et son
      résultat n'est donc pas prononcé si l'utilisateur a coupé la voix entre
      temps (Décision 33) : il périme ici, et reste lisible dans Core.

    Concurrence
    -----------
    Deux tâches, une seule boucle asyncio.

    - `_consume_core_events` lit `/v1/events`, filtre, met en file, et se
      réabonne quand le flux se tait. Un abonné évincé pour file saturée ne
      reçoit aucune erreur (Décision 25) : la fermeture silencieuse est donc
      traitée comme un incident, pas comme une fin normale.
    - `_deliver_pending` est **le seul** appelant de `speak()`. C'est cette
      unicité qui garantit une seule sortie cerveau active à la fois : le
      fournisseur refuse un second `response.create` pendant une génération, et
      `speak()` n'a aucune protection propre. La boucle attend en plus que la
      surface soit silencieuse — y compris quand ce qui parle est un réflexe de
      surface, qui occupe le fournisseur tout autant.

    Ce que cet ordonnanceur ne fait pas
    -----------------------------------
    Il ne déclenche pas l'interruption : c'est le bridge qui possède le micro,
    donc lui qui voit l'utilisateur reprendre la parole et qui coupe la lecture
    (`RealtimeConversationBridge._barge_in`). L'ordonnanceur en est *notifié*
    par `note_interruption()`, parce qu'il est seul à savoir quelle
    `SpeechRequest` la sortie restituait. Une demande qui en périme une autre
    n'interrompt toujours rien : elle attend la fin de la phrase en cours.
    """

    # Marge au-delà de laquelle une sortie qu'on croyait en cours est suspecte.
    # Ne sert qu'à re-interroger l'adaptateur : c'est sa comptabilité qui
    # tranche, pas ce délai.
    OUTPUT_TIMEOUT_S = 30.0

    # Live end of speech (Slice 02, `docs/ARCHITECTURE.md`). A Live speech is
    # over when its audio was heard and the device then stayed drained for this
    # grace. 500 ms, the top of the 300–500 ms range: GPT-Live's silent blocks
    # are dropped before playback (`is_silent_pcm16`), so the device also
    # drains at every pause BETWEEN sentences of one answer, and the grace must
    # outlast such a pause rather than a mere 100 ms block jitter. Still meets
    # the acceptance bound (next speech ≤ grace + 250 ms after the real end,
    # p95 < 1 s). Real pause lengths are measured in Slice 06. Configurable.
    LIVE_COMPLETION_GRACE_MS = 500
    # No audio of a dispatched Live speech after this delay: release the mouth
    # as `unconfirmed` rather than hold it for the 30 s safety net. 8 s covers
    # the append → first PCM latency of GPT-Live (a few seconds) with margin.
    LIVE_FIRST_AUDIO_TIMEOUT_S = 8.0

    # Une reconnexion immédiate en boucle sur un Core absent ferait tourner le
    # processus à vide ; deux secondes restent invisibles à l'oreille.
    RECONNECT_DELAY_S = 2.0

    # Échéance de repli appliquée à une parole transitoire qui arrive sans
    # `expires_at`. Volontairement plus généreuse que celle de Core
    # (`DEFAULT_TRANSIENT_SPEECH_TTL_S`, 45 s) : quand les deux s'appliquent,
    # c'est celle du cerveau qui doit gagner. Cette valeur-ci n'est qu'un
    # filet, pour le jour où un backend oublierait de dater sa péremption.
    TRANSIENT_TTL_S = 60.0

    # Au-delà de son échéance, un accusé de réception arrive trop tard pour
    # être naturel : mieux vaut se taire jusqu'à la réponse.
    REFLEX_GRACE_S = 2.5

    # L'utilisateur parle : la parole attend qu'il ait fini, mais pas
    # indéfiniment — un VAD bloqué sur un bruit continu ne doit pas bâillonner
    # JARVIS.
    USER_SPEECH_HOLD_MAX_S = 8.0

    # Filet de la revalidation (Décision 48) : une formulation retenue pour le
    # cerveau sans verdict au-delà de ce délai expire (`held_for_brain_timeout`,
    # tracé et soldé). Couvre un tour du cerveau lent et un tour en échec suivi
    # d'une relance ; Core, lui, la remet encore au tour suivant.
    HELD_FOR_BRAIN_MAX_S = 120.0

    # Interruption unifiée (Slice 05) : filet du gel posé par un barge-in quand
    # aucune décision d'adressage n'arrive. Compté depuis la fin de la parole de
    # l'utilisateur (VAD), pas depuis la coupure : une longue phrase ne doit pas
    # l'épuiser. La décision normale tombe bien avant — transcription finale du
    # fournisseur (≈ 0,5–1,5 s après la fin de parole), classement local
    # (instantané), puis, pour un tour adressé, acceptation et activation de
    # l'intention par Core (quelques centaines de ms) : 2 s au plus
    # (`ADDRESSING_WINDOW_S` des juges S01). 4 s = cette fenêtre ×2 ; au-delà,
    # le silence de Jarvis coûte plus que le risque d'une parole ancienne, que
    # la Slice 04 retiendra de toute façon si une intention nouvelle arrive.
    # Pendant que l'utilisateur parle encore, le filet vaut
    # `user_speech_hold_s` + ce délai : un VAD bloqué sur un bruit continu ne
    # bâillonne pas Jarvis plus longtemps que l'attente du silence déjà bornée.
    FLOOR_TAKEN_MAX_S = 4.0
    # Tour `uncertain` : la décision appartient au cerveau (Décision 44), qui ne
    # la montre qu'en parlant (promotion) ou en se récusant à la fin de son tour
    # (`brain.turn.unpromoted`) — donc après la latence du modèle, pas après la
    # transcription. Filet compté depuis la décision `uncertain` du bridge : le
    # budget d'un tour du cerveau (`DEFAULT_TURN_BUDGET_S` de Core, 8 s, au-delà
    # duquel Core trace lui-même le tour comme lent) + `FLOOR_TAKEN_MAX_S` de
    # marge. Au-delà : dégel tracé (`code=floor_uncertain_timeout`).
    FLOOR_UNCERTAIN_MAX_S = 12.0

    def __init__(
        self,
        *,
        core,
        conversation_id: str,
        session: RealtimeOutputControl,
        journal: RuntimeJournal | None = None,
        clock: Clock | None = None,
        on_brain_activity: Callable[[], object] | None = None,
        on_brain_busy: Callable[[bool], object] | None = None,
        output_timeout_s: float | None = None,
        reconnect_delay_s: float | None = None,
        transient_ttl_s: float | None = None,
        reflex_delay_s: float = 0.0,
        reflex_require_work: bool = False,
        user_speech_hold_s: float | None = None,
        conversation_events: ConversationEventRecorder | None = None,
        interaction_mode: InteractionModeObserver | None = None,
        presentation_session: Callable[[], bool] | None = None,
        presentation_turns: object | None = None,
        on_voice_binding_changed: Callable[[str], object] | None = None,
        live_completion_grace_ms: int | None = None,
        live_first_audio_timeout_s: float | None = None,
        held_for_brain_max_s: float | None = None,
        floor_taken_max_s: float | None = None,
        floor_uncertain_max_s: float | None = None,
    ) -> None:
        self.core = core
        # Board qui a la parole (handoff board-session, Slice 04b). Cet
        # ordonnanceur est le seul abonné de `/v1/events` du processus Voice :
        # `board.voice_binding.changed` est remis au runtime (qui draine, coupe
        # et rouvre la session sur la nouvelle conversation), et à partir de
        # là plus aucun évènement cerveau n'est accepté ici — ni de l'ancienne
        # conversation, ni de la nouvelle, qui a son propre ordonnanceur.
        self.on_voice_binding_changed = on_voice_binding_changed
        self._rebinding_to: str | None = None
        # Tour adressé de PRESENTATION (Slice 10), câblé par la Slice 11. Un
        # **appelable** plutôt qu'un service : une séance PRESENTATION naît et
        # meurt sans redémarrer Voice (D15), tandis que cet ordonnanceur vit le
        # temps d'un transport vocal actif. Garder une référence donnerait, au
        # deuxième passage en PRESENTATION, un service de la séance d'avant —
        # qui refuserait tout, en silence. `None` : le comportement d'avant
        # cette Slice, et le cas de SIMPLE.
        self.presentation_turns = presentation_turns
        #: Livraisons de tours adressés en vol. Gardées pour qu'une tâche ne
        #: soit pas ramassée avant d'avoir fini (`asyncio` ne garde qu'une
        #: référence faible), et vidées par leur propre rappel.
        self._addressed_tasks: set[asyncio.Task] = set()
        #: Contextes discrets de Speech en cours d'injection (un à la fois, dans l'ordre : `_briefing_lock`).
        self._briefing_tasks: set[asyncio.Task] = set()
        self._briefing_lock = asyncio.Lock()
        #: La Voix s'est ouverte d'elle-même depuis le « Contexte d'ouverture » (`speech_opening:<launch_id>` mise en
        #: file dans cette séance) : le récapitulatif est déjà dans sa tête et dans sa bouche.
        self._opened_by_voice = False
        #: La personne a pris la parole depuis l'accueil dit par la voix : un récapitulatif tardif ne se dit plus, il
        #: entre en contexte discret. Le texte du contexte d'ouverture (s'il est connu) sert à reconnaître un récapitulatif
        #: qu'il couvre déjà.
        self._user_spoke_since_opening = False
        self.opening_context: str | None = None
        #: Prises d'acte d'un évènement de l'écran en cours (Slice 13) : attendre que la personne se taise, couper
        #: Maestro, puis mettre la parole en file. Une à la fois, dans l'ordre d'arrivée (`_event_lock`).
        self._event_tasks: set[asyncio.Task] = set()
        self._event_lock = asyncio.Lock()
        #: Identités des prises d'acte déjà prises en charge : une remise répétée du flux ne coupe pas deux fois.
        self._event_ids: OrderedDict[str, None] = OrderedDict()
        # Mode d'interaction (Slice 02) : cet ordonnanceur est le **seul**
        # abonné de `/v1/events` du processus Voice, donc le seul endroit où
        # `interaction.mode.changed` peut arriver. Il ne décide rien avec — il
        # le remet à l'observateur du processus, qui survit aux sessions.
        # Décision D15 : aucun redémarrage, le mode change à chaud.
        self.interaction_mode = interaction_mode
        # Contrat d'exécution du mode présentation (Slice 07). Il est construit
        # dans tous les cas et reste inerte tant que le mode n'est pas
        # PRESENTATION : sans observateur de mode (mode legacy, tests d'avant),
        # `mode()` rend le défaut et la porte laisse tout passer, ce qui est la
        # frontière de non-régression de la Décision 14.
        self.presentation = PresentationSpeechGate(
            mode=lambda: self.interaction_mode.mode if self.interaction_mode is not None else DEFAULT_INTERACTION_MODE,
            trace=self._trace,
            session=presentation_session,
        )
        # Enregistreur synchrone et borné (`ConversationEventForwarder`) : jamais
        # d'attente ni d'exception sur le chemin de la parole. None : rien.
        self.conversation_events = conversation_events
        # Demandes reçues de Core (`brain.speech.requested`, que Core enregistre
        # toujours) : seules elles ont un parent Conversation Event certain.
        self._core_speech_ids: OrderedDict[str, None] = OrderedDict()
        # Paroles dont `mouth.speech.started` est enregistré, et son heure : la
        # fermeture du span en reprend le début.
        self._mouth_started: OrderedDict[str, datetime] = OrderedDict()
        self.conversation_id = conversation_id
        self.session = session
        self.journal = journal
        self.clock = clock or SystemClock()
        monotonic = getattr(self.clock, "monotonic", None)
        self._monotonic = monotonic if callable(monotonic) else time.monotonic
        self.on_brain_activity = on_brain_activity
        # Prévenu quand le cerveau commence ou finit de travailler pour cette
        # conversation (au moins un `brain.work.started` sans fin connue).
        # C'est le seul fait qui dise « JARVIS agit » sur tous les chemins :
        # en GPT-Live aucune sortie ne porte de `speech_id`, et une tâche peut
        # finir sans rien dire. Sert à la couleur de l'orbe
        # (`PersistentVoiceRuntime.brain_work`).
        self.on_brain_busy = on_brain_busy
        #: Parole du résultat attendue après un tour du PA fini (`speech_pending`) : marqueurs et leurs échéances.
        self.result_speech_wait_s = RESULT_SPEECH_WAIT_S
        self._result_speech_timers: dict[str, asyncio.TimerHandle] = {}
        self._busy_work: set[str] = set()
        self.output_timeout_s = self.OUTPUT_TIMEOUT_S if output_timeout_s is None else output_timeout_s
        self.live_completion_grace_ms = (self.LIVE_COMPLETION_GRACE_MS if live_completion_grace_ms is None
                                         else max(0, int(live_completion_grace_ms)))
        self.live_first_audio_timeout_s = (self.LIVE_FIRST_AUDIO_TIMEOUT_S if live_first_audio_timeout_s is None
                                           else max(0.0, float(live_first_audio_timeout_s)))
        #: Times the `OUTPUT_TIMEOUT_S` safety net fired (`speech_output_stalled`).
        #: On a Live surface every one is an anomaly: the nominal end is local quiescence.
        self.output_stall_count = 0
        self.reconnect_delay_s = self.RECONNECT_DELAY_S if reconnect_delay_s is None else reconnect_delay_s
        self.transient_ttl_s = self.TRANSIENT_TTL_S if transient_ttl_s is None else transient_ttl_s
        self.held_for_brain_max_s = (self.HELD_FOR_BRAIN_MAX_S if held_for_brain_max_s is None
                                     else max(0.0, float(held_for_brain_max_s)))
        # Revalidation (Décision 48) : chaînes que Core a remises au cerveau,
        # instant (horloge de boucle) où chaque morceau a été retenu, filet armé
        # par morceau, et nouvelle parole d'une formulation `revalidated_as`.
        self._handed_chains: OrderedDict[str, None] = OrderedDict()
        self._held_since: dict[str, float] = {}
        self._hold_deadlines: dict[str, asyncio.TimerHandle] = {}
        self._revalidated_as: dict[str, str] = {}
        # Interruption unifiée (Slice 05) : gel posé par un barge-in accepté.
        self.floor_taken_max_s = (self.FLOOR_TAKEN_MAX_S if floor_taken_max_s is None
                                  else max(0.0, float(floor_taken_max_s)))
        self.floor_uncertain_max_s = (self.FLOOR_UNCERTAIN_MAX_S if floor_uncertain_max_s is None
                                      else max(0.0, float(floor_uncertain_max_s)))
        self._floor: _Floor | None = None

        self._pending: list[SpeechRequest] = []
        self._deferred: OrderedDict[str, SpeechRequest] = OrderedDict()
        self._candidates: OrderedDict[str, _Candidate] = OrderedDict()
        self._chain_next: OrderedDict[str, int] = OrderedDict()
        self._blocked_chains: set[str] = set()
        # Corrélations dont l'utilisateur a repris la parole pendant que le
        # cerveau réfléchissait : leur réponse n'a plus lieu d'être. Bornée,
        # parce qu'une demande de parole émise juste avant l'abandon peut
        # traverser `/v1/events` après lui, et serait sinon prononcée par-dessus
        # la nouvelle question.
        self._abandoned_correlations: OrderedDict[str, None] = OrderedDict()
        self._attempted_ids: set[str] = set()
        self._queued_at: dict[str, float] = {}
        self._current_source: SpeechSource | None = None
        self._source_complete = False
        self._intent_watermark = -1
        # Accueil demandé avant que Core ait dit son intention courante :
        # `(texte, échéance)`, mis en file dès qu'elle arrive.
        self._greeting: tuple[str, datetime] | None = None
        # Comptes rendus de fin de tâche publiés pendant IDLE / SLEEP, que personne n'a dits :
        # `(demande, échéance)`, mis en file dès que l'intention courante de Core est connue.
        self._missed_results: list[tuple[SpeechRequest, datetime]] = []
        self._invalidated_dependencies: set[SpeechDependency] = set()
        self._presentation_admissions: dict[str, OutputAdmission] = {}
        self._presentation_cancels: set[asyncio.Task] = set()
        self._presentation_cancelled: set[str] = set()
        self._presentation_expiries: dict[str, asyncio.TimerHandle] = {}
        self._source_refresh: asyncio.Task | None = None
        self._source_queries: set[asyncio.Task] = set()
        self._stopping = False
        self._source_generation = 0
        self._stream_connected = False
        #: Posé à chaque abonnement réussi à `/v1/events`, retiré à la coupure : `wait_subscribed` (accueil de
        #: lancement, Slice 03 maestro-hands-welcome-open-pages) attend dessus au lieu de sonder.
        self._subscribed = asyncio.Event()
        self._wakeup = asyncio.Event()
        self._active: _ActiveSpeech | None = None
        # Sorties fournisseur commencées et pas encore terminées, quelle qu'en
        # soit l'origine. Tant qu'il en reste une, parler créerait une seconde
        # réponse concurrente et le fournisseur répondrait
        # `conversation_already_has_active_response`.
        self._live_outputs: set[str] = set()
        self._idle = asyncio.Event()
        self._idle.set()
        self._last_revision: int | None = None
        # Demandes déjà vues, par `speech_id`. Core n'émet normalement chaque
        # parole qu'une fois, mais une reconnexion ou un doublon côté Core ne
        # doit pas faire répéter une phrase à Jarvis. Borné par le nombre de
        # paroles d'une session vocale, et vidé à l'arrêt.
        self._seen_speech_ids: set[str] = set()
        self._tasks: list[asyncio.Task[None]] = []
        self._running = False
        # Chronomètre de la mesure 3. Il vit ici parce que l'ordonnanceur est le
        # seul à dater l'arrivée d'une demande de parole ; le bridge, lui, est le
        # seul à voir l'audio, et le lui notifie (`note_output_event`).
        self._latency = LatencyTracker(journal)
        # Accusé de réception : délai laissé au cerveau avant que la surface
        # ne dise qu'elle a compris. 0 = jamais.
        self.reflex_delay_s = max(0.0, float(reflex_delay_s))
        # Retour arrière seulement : exiger un `brain.work.started` corrélé
        # avant d'autoriser le préambule. Voir `decide_reflex`.
        self.reflex_require_work = bool(reflex_require_work)
        self.user_speech_hold_s = self.USER_SPEECH_HOLD_MAX_S if user_speech_hold_s is None else user_speech_hold_s
        #: Création de la dernière réponse / erreur demandée : tout point d'étape antérieur est dépassé (Slice 06).
        self._answer_created_at: datetime | None = None
        self._reflex: _Reflex | None = None
        self._live_reflex: _Reflex | None = None
        self._reflex_work: OrderedDict[str, tuple[str, bool]] = OrderedDict()
        self._reflex_terminal: OrderedDict[str, bool] = OrderedDict()
        self._reflex_decisions: OrderedDict[str, ReflexDecision] = OrderedDict()
        self._reflex_used: set[str] = set()
        self._reflex_requested: set[str] = set()
        self._reflex_admissions: dict[str, OutputAdmission] = {}
        self._reflex_cancels: set[asyncio.Task] = set()
        self._reflex_cancelled: set[str] = set()
        self._reflex_expiries: dict[str, asyncio.TimerHandle] = {}
        # Posé par le runtime quand le bridge existe : une sortie dont le
        # fournisseur a fini la génération peut encore jouer ici pendant de
        # longues secondes. Sans lui, une phrase de plus de `output_timeout_s`
        # passait pour bloquée et la suivante partait par-dessus.
        self.output_alive: Callable[[str], bool] | None = None
        #: Sur une surface sans fin de sortie (Live), le bridge dit si du son est encore en lecture ici : l'identifiant
        #: réservé de la parole n'est pas celui du fournisseur, `output_alive` ne peut donc pas le savoir.
        self.live_output_busy: Callable[[], bool] | None = None
        #: Posé par le runtime quand le bridge existe : LA séquence d'arrêt du barge-in, ouverte à un évènement de
        #: l'écran (`RealtimeConversationBridge.interrupt_for_event`, Slice 13). Rend True si une parole a été coupée.
        self.interrupt_output: Callable[[str], Awaitable[bool]] | None = None
        self._user_speaking = False
        self._user_quiet = asyncio.Event()
        # Slice 13 : les annonces de Speech retenues pendant que la personne parle (`floor_guard.AnnouncementHold`). La fenêtre de
        # Maestro en montre le sujet (`hold_publish`, lu par `/api/status`) et rend le clic (`hold_release_poll`).
        self.hold = AnnouncementHold()
        self.hold_after_person_s = HOLD_AFTER_PERSON_S
        self.hold_publish: Callable[[dict | None], object] | None = None
        self.hold_release_poll: Callable[[], str | None] | None = None
        self._hold_event = asyncio.Event()
        self._hold_published: object = None
        self._hold_handled_request: str | None = None
        self._reheld: dict[str, int] = {}
        self._cancelled_announcements: set[str] = set()
        self._reheld_at: float | None = None
        self._user_quiet.set()
        self._active_continuation_until: float | None = None

    # -- cycle de vie -------------------------------------------------------

    @property
    def running(self) -> bool:
        return self._running

    @property
    def pending_count(self) -> int:
        return len(self._pending)

    @property
    def immediate_continuation_pending(self) -> bool:
        """A bounded, already-admitted utterance is being delivered now."""
        return self.immediate_continuation_until is not None

    @property
    def immediate_continuation_until(self) -> float | None:
        """Loop-clock deadline; durable/background work never creates one."""
        now = asyncio.get_running_loop().time()
        deadlines = []
        if self._active_continuation_until is not None:
            deadlines.append(self._active_continuation_until)
        for reflex in (self._live_reflex, self._reflex):
            if reflex is not None:
                deadlines.append(reflex.expires)
        future = [deadline for deadline in deadlines if deadline > now]
        return max(future) if future else None

    async def start(self) -> None:
        """Démarrer l'abonnement et la boucle de livraison."""

        if self._running:
            return
        if self._stopping:
            raise RuntimeError("A stopped scheduler requires a new frontend incarnation")
        self._running = True
        self._source_unknown("activation")
        self._tasks = [
            asyncio.create_task(self._consume_core_events(), name="jarvis-speech-events"),
            asyncio.create_task(self._deliver_pending(), name="jarvis-speech-delivery"),
        ]

    async def stop(self) -> None:
        """Arrêter l'ordonnanceur et périmer ce qui n'a pas été dit.

        Appelé quand la voix repasse au fond. La file n'est pas conservée pour
        « plus tard » : réveiller la surface pour dire un résultat que
        l'utilisateur a coupé irait contre sa propre commande (Décision 33).
        """

        self._running = False
        self._stopping = True
        self._source_complete = False
        self._stream_connected = False
        self._subscribed.clear()
        self._source_generation += 1
        # Solde des tours de présentation restés muets : la session s'arrête,
        # plus rien ne leur viendra. Sans cette ligne, le dernier tour d'une
        # séance serait le seul dont le silence ne serait jamais écrit.
        self.presentation.settle_all()
        # Livraisons de tours adressés encore en vol (Slice 11) : une
        # révélation de scène qui reviendrait après l'arrêt montrerait un écran
        # pour un tour que l'utilisateur a déjà quitté.
        addressed, self._addressed_tasks = self._addressed_tasks, set()
        addressed |= self._briefing_tasks  # un briefing en vol vise la séance qui s'arrête : la suivante l'a au démarrage
        self._briefing_tasks = set()
        addressed |= self._event_tasks  # une prise d'acte en attente vise la séance qui s'arrête : rien à couper
        self._event_tasks = set()
        for task in addressed:
            task.cancel()
        if addressed:
            await asyncio.gather(*addressed, return_exceptions=True)
        self._invalidate_reflex("voice_background")
        if self._active is not None:
            self._invalidate_presentation(self._active, "voice_background")
        for handle in self._presentation_expiries.values():
            handle.cancel()
        self._presentation_expiries.clear()
        for handle in self._hold_deadlines.values():
            handle.cancel()
        self._hold_deadlines.clear()
        if self._floor is not None:
            # La session s'arrête : le gel est soldé, tracé comme les autres.
            self._release_floor("voice_background")
        for query in tuple(self._source_queries):
            query.cancel()
        for handle in self._reflex_expiries.values():
            handle.cancel()
        self._reflex_expiries.clear()
        tasks, self._tasks = self._tasks, []
        for task in tasks:
            if task is not asyncio.current_task():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if self._source_queries:
            await asyncio.gather(*tuple(self._source_queries), return_exceptions=True)
        if self._reflex_cancels:
            await asyncio.gather(*tuple(self._reflex_cancels), return_exceptions=True)
        if self._presentation_cancels:
            await asyncio.gather(*tuple(self._presentation_cancels), return_exceptions=True)
        self._expire_all(reason="voice_background")
        for request in tuple(self._deferred.values()):
            self._decision(request, SpeechCandidateStatus.EXPIRED, "voice_background")
        self._deferred.clear()
        self._active = None
        self._reflex = None
        self._live_reflex = None
        self._reflex_work.clear()
        self._reflex_terminal.clear()
        self._reflex_decisions.clear()
        self._live_outputs.clear()
        # Sans notification : la voix repasse au fond et remet elle-même son
        # affichage à zéro (`PersistentVoiceRuntime` au mute).
        self._busy_work.clear()
        for timer in self._result_speech_timers.values():
            timer.cancel()
        self._result_speech_timers.clear()
        self._idle.set()
        self.note_user_speech(False)

    # -- accusé de réception et tour de parole ---------------------------------

    def request_reflex(self, transcript: str, *, correlation_id: str, avoid: tuple[str, ...] = ()) -> None:
        """Proposer un accusé de réception pour le tour qui vient d'être soumis.

        Il n'est prononcé qu'après `reflex_delay_s`, et seulement si le cerveau
        n'a encore rien demandé à dire : une réponse rapide le rend inutile, et
        la répétition « Entendu. » à chaque phrase était précisément ce qui
        rendait la conversation mécanique. Le plus récent remplace le
        précédent.

        Le silence du cerveau suffit : aucune déclaration de travail de fond
        n'est exigée (`decide_reflex`), sans quoi les tours auxquels le cerveau
        répond lui-même — l'immense majorité — resteraient sans accusé.
        """

        now = asyncio.get_running_loop().time()
        VoiceReflexRequest(transcript, avoid)  # Reuse the canonical bounds before retaining user data.
        if not isinstance(correlation_id, str) or not correlation_id or len(correlation_id) > 256 or correlation_id.strip() != correlation_id or not correlation_id.isprintable():
            raise ValueError("Reflex correlation must be a bounded printable ID")
        if correlation_id in self._reflex_requested:
            return  # Includes completed/expired candidates: never cancel or rearm a duplicate.
        if len(self._reflex_requested) >= 4096:
            return  # Session retention exhausted: silence, without forgetting dedup evidence.
        self._reflex_requested.add(correlation_id)
        self._invalidate_reflex("new_turn")
        due = now + self.reflex_delay_s
        candidate = _Reflex(
            transcript=transcript,
            correlation_id=correlation_id,
            avoid=tuple(avoid),
            due=due,
            expires=due + self.REFLEX_GRACE_S,
            requested=now,
            next_check=due,
        )
        decision = self._decide_reflex(candidate)
        self._record_reflex_decision(candidate, decision, "request")
        if decision.reason not in ("work_unconfirmed", "answer_may_arrive_quickly",
                                   "confirmed_work_wait", "brain_silent_wait"):
            return
        self._reflex = candidate
        self._wakeup.set()

    def note_addressed_turn(
        self, text: str, *, correlation_id: str, plan: object = _NOT_OPENED, turns: object = None,
        context_projected: bool = False,
    ) -> None:
        """Le bridge vient de soumettre un tour adressé : le classer.

        Point d'entrée du contrat de manifestation du mode présentation. Il est
        appelé pour **tous** les tours adressés du mode continu, quel que soit
        le mode d'interaction : la porte décide elle-même si elle retient
        quelque chose, et hors PRESENTATION elle ne retient rien.

        Ne lève jamais, et sans `try` ici : la porte est totale par
        construction — texte hostile, corrélation inutilisable, classement en
        panne et journal muet y sont tous soldés à l'intérieur, chacun avec sa
        ligne. Un garde supplémentaire ici serait un garde qu'aucun test ne
        peut atteindre.

        Slice 11 : quand une séance PRESENTATION vit, le tour adressé
        (Slice 10) est **ouvert** d'abord. Il décide la situation, résout le
        déictique contre la parole la plus fraîche et dit s'il y a quelque
        chose de préparé à montrer ; sa situation est ensuite passée à la
        porte, au lieu de la laisser reclasser — une décision, une vérité.

        Slice 04 (P3) : sur la voie du cerveau, le bridge a **déjà** ouvert le
        tour, avant de le soumettre. Il passe `plan` (peut-être `None` :
        autorisé sans plan) et le service qui l'a ouvert ; ce site ne rouvre
        jamais. Sans `plan`, l'ouverture se fait ici, comme avant — c'est la
        voie directe (P12), où Core rend l'identité du tour à l'admission.

        Slice 05 (P4) : `context_projected` dit que la projection du plan est
        partie avec le tour cerveau. Il est passé à la livraison, qui ne
        l'affirme dans la trace que si c'est vrai.
        """

        if plan is _NOT_OPENED:
            turns = self._presentation_turns()
            plan = self._open_addressed_turn(turns, text, correlation_id)
        elif turns is None:
            turns = self._presentation_turns()
        self.presentation.note_addressed_turn(
            text, correlation_id=correlation_id,
            situation=None if plan is None else plan.situation,
        )
        if plan is not None:
            # Le service est **celui qui a ouvert le tour**, pas celui qu'une
            # relecture rendrait : une séance PRESENTATION peut être retirée et
            # recomposée entre l'ouverture et la livraison, et livrer un plan
            # d'avant à un service d'après donnerait un refus typé pour une
            # raison qui n'a rien à voir avec ce que l'utilisateur a demandé.
            task = asyncio.create_task(
                self._deliver_addressed_turn(turns, plan, context_projected=context_projected),
                name="jarvis-presentation-turn",
            )
            # `asyncio` ne garde qu'une référence faible à une tâche détachée :
            # sans cet ensemble, le ramasse-miettes peut l'emporter avant
            # qu'elle n'ait révélé quoi que ce soit.
            self._addressed_tasks.add(task)
            task.add_done_callback(self._addressed_tasks.discard)

    def _presentation_turns(self):
        """Le service de tour adressé de la séance vivante, ou rien.

        Lu **à chaque tour** et jamais gardé : une séance PRESENTATION naît et
        meurt sans redémarrer Voice (D15), et cet ordonnanceur survit à
        plusieurs d'entre elles.
        """

        reader = self.presentation_turns
        if reader is None:
            return None
        try:
            return reader() if callable(reader) else reader
        except Exception as exc:  # noqa: BLE001 - une lecture ratée ne fait pas taire JARVIS
            self._trace(PRESENTATION_TURN_FAILED, "Séance PRESENTATION illisible", level="error",
                        data={"code": "presentation_turn_unreadable",
                              "exception_type": type(exc).__name__})
            return None

    def _open_addressed_turn(self, turns, text: str, correlation_id: str):
        """Ouvrir la fenêtre adressée. Rend le plan, ou `None`.

        `None` couvre trois cas volontairement indiscernables ici, parce qu'ils
        mènent tous au comportement d'avant cette Slice : aucune séance
        PRESENTATION, aucune fenêtre armée (l'utilisateur n'a ni appuyé ni dit
        le mot d'éveil), ou un refus typé du service. Chacun a déjà sa propre
        ligne, écrite par son propriétaire.
        """

        if turns is None:
            return None
        try:
            result = turns.open(text, correlation_id=correlation_id)
        except Exception as exc:  # noqa: BLE001 - un tour adressé en panne n'avale pas la parole
            self._trace(PRESENTATION_TURN_FAILED, "Ouverture du tour adressé en échec", level="error",
                        data={"code": "presentation_turn_open_failed",
                              "correlation_id": correlation_id,
                              "exception_type": type(exc).__name__})
            # Rework Slice 04, F4 : la fenêtre a servi cette phrase, même ratée.
            consume = getattr(turns, "consume_window", None)
            if callable(consume):
                try:
                    consume("presentation_turn_open_failed")
                except Exception as failure:  # noqa: BLE001 - dit, jamais levé
                    self._trace(PRESENTATION_TURN_FAILED, "Fenêtre adressée non épuisée", level="error",
                                data={"code": "presentation_window_not_consumed",
                                      "exception_type": type(failure).__name__})
            return None
        plan = getattr(result, "plan", None)
        return plan if getattr(result, "applied", False) and plan is not None else None

    async def _deliver_addressed_turn(self, turns, plan, *, context_projected: bool = False) -> None:
        """Exécuter la décision du plan, puis solder le tour.

        Trois sorties, et une seule parle. `SHOW_PREPARED` révèle ce qui était
        déjà prêt et ferme la mesure *visible*. `CLARIFY` demande laquelle —
        c'est la seule parole que cette voie produise, et elle n'est audible que
        parce que la Slice 07 a fait de `QUESTION` une nature de sûreté de la
        ligne `VISUAL_COMMAND`. `REFRESH` et `ASK_BRAIN` ne manifestent rien
        ici : le cerveau a déjà le tour.

        `conclude` est appelé quoi qu'il arrive : c'est ce qui rend « la séance
        est restée en PRESENTATION » un fait enregistré plutôt qu'une
        supposition.

        `context_projected` n'est transmis à `deliver` que lorsqu'il est vrai :
        un service sans ce paramètre (voie directe, doublures d'avant la
        Slice 05) reçoit exactement l'appel d'avant.
        """

        correlation_id = str(getattr(plan, "correlation_id", "") or "")
        if turns is None:
            return
        try:
            outcome = await (turns.deliver(plan, context_projected=True) if context_projected
                             else turns.deliver(plan))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - une livraison ratée ne casse pas la session
            self._trace(PRESENTATION_TURN_FAILED, "Livraison du tour adressé en échec", level="error",
                        data={"code": "presentation_turn_deliver_failed",
                              "correlation_id": correlation_id,
                              "exception_type": type(exc).__name__})
            return
        try:
            if getattr(outcome, "delivered", False) and getattr(outcome, "resource_id", ""):
                self._note_visible_if_drawn(turns, plan, outcome, correlation_id)
            if getattr(outcome, "speaks", False):
                self._speak_clarification(turns, plan, outcome)
        finally:
            turns.conclude(correlation_id)

    def _note_visible_if_drawn(self, turns, plan, outcome, correlation_id: str) -> None:
        """Fermer la borne **visible** seulement si un écran a bougé.

        Une réutilisation qui n'est pas un objet de scène ne dessine rien :
        `_show_prepared` réchauffe la ressource (température, dernier usage) et
        rend `delivered=True`. C'est juste — la ressource *a* servi — mais ce
        n'est pas une réaction visible, et fermer la mesure là-dessus donnait
        un nombre qui prétendait mesurer un écran qui n'avait pas changé.

        La nature vient du plan, pas du verdict : c'est le seul endroit qui
        sache si la ressource retenue était un objet de scène. Quand elle ne
        l'est pas, la ligne le dit — « réutilisée, rien à montrer » est un fait
        utile, et le silence qui suit est alors le comportement attendu et non
        une panne d'affichage.
        """

        from jarvis.domain.presentation_working_set import ResourceKind

        kind = getattr(getattr(getattr(plan, "context", None), "resource", None), "kind", None)
        if kind is ResourceKind.SCENE_OBJECT:
            # `deliver()` a attendu la révélation, donc l'objet est passé
            # visible côté Core. La mesure ne couvre pas le temps que la page
            # met à le peindre, et la Slice 10 le dit déjà.
            turns.note_visible_reaction(correlation_id)
            return
        self._trace(
            PRESENTATION_TURN_FAILED,
            "Ressource réutilisée sans écran : aucune réaction visible n'est mesurée",
            level="warning",
            data={"code": "presentation_reuse_without_screen",
                  "correlation_id": correlation_id,
                  "resource_id": str(getattr(outcome, "resource_id", ""))[:64],
                  "kind": getattr(kind, "value", None)},
        )

    def _speak_clarification(self, turns, plan, outcome) -> None:
        """Mettre en file la question de clarification. Une phrase, une nature.

        La **nature** est un littéral, `SpeechKind.QUESTION`, et pas la valeur
        que la Slice 10 a rendue — alors même que c'est la Slice 10 qui l'a
        décidée. La garde AST de la Slice 07 refuse un nom nu à cette place, et
        elle a raison de le faire : un champ recopié est un champ qu'un
        producteur futur peut remplir autrement, et `VISUAL_COMMAND` n'admet
        `QUESTION` que parce que c'est une nature de **sûreté**. Écrire le
        littéral et **refuser** tout autre verdict retire la possibilité au
        lieu de la traiter : ce site ne peut produire qu'une question, et une
        Slice 10 qui déciderait autre chose est refusée ici, bruyamment, plutôt
        que parlée.

        Le texte est une constante française : il n'y a rien à rédiger,
        seulement à demander laquelle.

        La borne **audible** se ferme ici, à la mise en file — c'est-à-dire au
        dernier instant que PRESENTATION contrôle. Au-delà commencent le
        fournisseur et la carte son, que les mesures de latence vocale
        existantes couvrent déjà ; les compter deux fois donnerait deux nombres
        pour une même attente.
        """

        correlation_id = str(getattr(plan, "correlation_id", "") or "")
        if getattr(outcome, "speech_kind", None) is not SpeechKind.QUESTION:
            self._trace(PRESENTATION_TURN_FAILED,
                        "Clarification d'une nature que ce site ne produit pas : rien n'est dit",
                        level="error",
                        data={"code": "presentation_clarification_kind_unexpected",
                              "correlation_id": correlation_id,
                              "kind": getattr(getattr(outcome, "speech_kind", None), "value", None)})
            return
        # Une parole sans `source` est **différée pour toujours**
        # (`_eligibility` : `unknown_source`), c'est-à-dire un silence qui se
        # lit comme une file qui attend. La question porte donc l'intention
        # courante de Core, et son absence est dite ici plutôt que découverte
        # dans une file qui ne se vide pas.
        source = self._current_source
        if source is None or not self._source_complete:
            self._trace(PRESENTATION_TURN_FAILED,
                        "Clarification impossible : Core n'annonce aucune intention courante",
                        level="error",
                        data={"code": "presentation_clarification_no_source",
                              "correlation_id": correlation_id,
                              "source_complete": self._source_complete})
            return
        if source.correlation_id != correlation_id:
            # L'intention de Core a changé pendant l'aller-retour vers la scène :
            # la question ne répond plus au tour qui l'a demandée. La poser
            # quand même donnerait une question sur l'écran d'avant.
            self._trace(PRESENTATION_TURN_FAILED,
                        "Clarification périmée : Core a changé de tour pendant la livraison",
                        level="warning",
                        data={"code": "presentation_clarification_stale_turn",
                              "correlation_id": correlation_id,
                              "current_correlation_id": source.correlation_id})
            return
        try:
            request = SpeechRequest(
                conversation_id=self.conversation_id,
                text=CLARIFICATION_TEXT,
                kind=SpeechKind.QUESTION,
                priority=SpeechPriority.HIGH,
                correlation_id=correlation_id,
                provenance=SpeechProvenance.BRAIN,
                source=source,
            )
        except (TypeError, ValueError) as exc:
            self._trace(PRESENTATION_TURN_FAILED, "Demande de clarification non constructible",
                        level="error",
                        data={"code": "presentation_clarification_invalid",
                              "correlation_id": correlation_id,
                              "exception_type": type(exc).__name__})
            return
        self._enqueue(request)
        self._wakeup.set()
        turns.note_audible_reaction(correlation_id)


    def _decide_reflex(self, reflex: _Reflex) -> ReflexDecision:
        now = asyncio.get_running_loop().time()
        decision = self._reflex_policy(reflex, now)
        if decision.action is ReflexAction.PREAMBLE and not self.presentation.allows_preamble():
            # Le préambule est du remplissage par construction : sa consigne lui
            # interdit tout contenu. En présentation il n'a rien à apporter
            # (Décision 10). `WAIT` et `SPEAK` ne sont pas touchés, et la
            # clarification passe par `SpeechKind.QUESTION`, que la matrice
            # admet sur toutes les lignes adressées (`safety_speech_kinds`) —
            # supprimer le remplissage ne rend pas JARVIS sourd.
            return ReflexDecision(ReflexAction.WAIT, NO_FILLER_REASON)
        return decision

    def _reflex_policy(self, reflex: _Reflex, now: float) -> ReflexDecision:
        return decide_reflex(text=reflex.transcript,
            enabled=self._running and self.reflex_delay_s > 0 and supports_reflex(self.session)
                    and callable(getattr(self.session, "invalidate_reflex", None)) and len(self._reflex_used) < 4096,
            admitted=True, user_speaking=self._user_speaking,
            useful_ready=bool(self._pending) or self._active is not None,
            work_confirmed=any(correlation == reflex.correlation_id and active for correlation, active in self._reflex_work.values()),
            work_terminal=reflex.correlation_id in self._reflex_terminal,
            noticeable_wait=now >= reflex.due, already_used=reflex.correlation_id in self._reflex_used,
            stale=now > reflex.expires, require_work=self.reflex_require_work)

    def _record_reflex_decision(self, reflex: _Reflex, decision: ReflexDecision, phase: str) -> None:
        self._reflex_decisions[reflex.correlation_id] = decision
        self._reflex_decisions.move_to_end(reflex.correlation_id)
        while len(self._reflex_decisions) > 128:
            self._reflex_decisions.popitem(last=False)
        self._trace(REFLEX_DECIDED, "Reflex gate decision", data={"conversation_id": self.conversation_id,
            "session_id": str(getattr(self.session, "session_id", "")) or None,
            "correlation_id": reflex.correlation_id, "action": decision.action.value, "reason": decision.reason,
            "phase": phase, "elapsed_ms": round((asyncio.get_running_loop().time() - reflex.requested) * 1000, 3)})

    def output_admission(self, output_id: str) -> OutputAdmission | None:
        return self._presentation_admissions.get(output_id) or self._reflex_admissions.get(output_id)

    def _note_voice_binding(self, envelope: ProtocolEnvelope) -> None:
        """`board.voice_binding.changed` : figer cet ordonnanceur et prévenir le runtime Voice."""

        payload = envelope.payload or {}
        target = payload.get("conversation_id") or envelope.conversation_id
        if not isinstance(target, str) or not target:
            self._trace(BOARD_REBIND_REQUESTED, "Changement de Board sans conversation : ignoré", level="warning",
                        data={"code": "voice_binding_without_conversation"})
            return
        if target == self.conversation_id and self._rebinding_to is None:
            return  # déjà la bonne conversation (évènement rejoué, ou nouvelle Session vue à l'activation)
        self._rebinding_to = target
        self._invalidate_reflex("board_switch")
        self._trace(BOARD_REBIND_REQUESTED, "Board changé : Voice se relie à sa conversation",
                    data={"conversation_id": self.conversation_id, "target_conversation_id": target,
                          "board_id": payload.get("board_id"), "reason": payload.get("reason")})
        callback = self.on_voice_binding_changed
        if callback is None:
            return
        try:
            callback(target)
        except Exception as exc:  # noqa: BLE001 - capture: the Core gate still withholds the old board, said here
            self._trace(BOARD_REBIND_REQUESTED, f"Rebind de Voice non demandé : {type(exc).__name__}",
                        level="error", data={"code": "voice_rebind_request_failed",
                                             "exception_type": type(exc).__name__})

    async def drain(self, timeout_s: float) -> bool:
        """Laisser finir ce qui joue et ce qui était déjà en file, borné ; le reste est périmé.

        Rend vrai si tout a été dit avant l'échéance. Aucune nouvelle demande
        n'entre pendant ce temps (`_rebinding_to`), et Core retient déjà la
        parole de l'ancien Board : ce qui se dit ici avait l'autorité quand il
        a été demandé.
        """

        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, timeout_s)
        while self._pending or self._active is not None or not self._idle.is_set():
            if loop.time() >= deadline or not self._running:
                self._expire_all(reason="board_switch")
                self._trace(BOARD_REBIND_DRAINED, "Parole de l'ancien Board périmée à l'échéance du changement",
                            level="warning", data={"conversation_id": self.conversation_id,
                                                   "timeout_s": timeout_s, "code": "voice_rebind_drain_timeout"})
                return False
            await asyncio.sleep(0.05)
        self._trace(BOARD_REBIND_DRAINED, "Parole de l'ancien Board dite avant le changement",
                    data={"conversation_id": self.conversation_id})
        return True

    def _invalidate_reflex(self, reason: str, *, correlation_id: str | None = None) -> None:
        seen: set[int] = set()
        for reflex in (self._reflex, self._live_reflex):
            if reflex is None or (correlation_id is not None and reflex.correlation_id != correlation_id):
                continue
            if id(reflex) in seen or (reflex.output_id is not None and reflex.output_id in self._reflex_cancelled):
                continue
            seen.add(id(reflex))
            if reflex.admission is not None and not reflex.admission.invalidate():
                continue  # A native write already began; this is not proven unplayed.
            self._record_reflex_decision(reflex, ReflexDecision(ReflexAction.WAIT, reason), "invalidate")
            self._skip_reflex(reflex, "brain_answered" if reason == "useful_content_ready" else reason)
            if reflex is self._reflex:
                self._reflex = None
            if reflex.output_id is not None:
                self._reflex_cancelled.add(reflex.output_id)
                cancel = getattr(self.session, "invalidate_reflex", None)
                if callable(cancel):
                    task = asyncio.create_task(self._cancel_reflex(cancel, reflex.output_id))
                    self._reflex_cancels.add(task)
                    task.add_done_callback(self._reflex_cancels.discard)

    async def _cancel_reflex(self, cancel, output_id: str) -> None:
        try:
            await asyncio.wait_for(cancel(output_id), self.output_timeout_s)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._trace(SPEAK_FAILED, "Reflex cancellation failed", level="warning",
                        data={"conversation_id": self.conversation_id, "output_id": output_id,
                              "code": "reflex_cancel_failed", "exception_type": type(exc).__name__})

    def _forget_reflex_work(self, reason: str) -> None:
        self._reflex_work.clear()
        self._reflex_terminal.clear()
        self._invalidate_reflex(reason)

    def note_user_speech(self, active: bool) -> None:
        """Le VAD du fournisseur entend l'utilisateur, ou ne l'entend plus."""

        self._user_speaking = bool(active)
        if active and self._opened_by_voice:
            self._user_spoke_since_opening = True
        if self._floor is not None:
            # Le filet du gel court depuis la fin de la parole de l'utilisateur.
            self._arm_floor_deadline()
        if self._user_speaking:
            self._user_quiet.clear()
            self._invalidate_reflex("user_speaking")
            reflex = self._reflex
            if reflex is not None:
                # L'utilisateur reprend la parole : l'accusé de sa phrase
                # précédente arriverait en travers de la nouvelle.
                self._reflex = None
                self._skip_reflex(reflex, "user_speaking")
        else:
            self._user_quiet.set()
            self._wakeup.set()

    async def abandon_turn(self, correlation_id: str | None) -> bool:
        """L'utilisateur a repris la parole pendant la réflexion : ce tour est abandonné.

        Trois gestes, dans cet ordre, parce que le dernier peut attendre le
        réseau et que les deux premiers rendent la main tout de suite :

        1. la corrélation est notée abandonnée, ce qui rend inéligible toute
           parole qui en vient — y compris celle qui traversait `/v1/events`
           au moment de l'interruption ;
        2. la file est replanifiée : les demandes déjà reçues pour ce tour
           sortent en `superseded`, et l'accusé de réception qui l'attendait
           est invalidé ;
        3. Core est prié d'abandonner la tâche du tour (`cancel_brain_turn`).
           Sans ce troisième geste, l'interruption ne ferait que **taire** le
           cerveau : il continuerait de réfléchir et sa réponse reviendrait
           plus tard, en travers de la question suivante.

        Ce qui tourne n'est pas tué : jobs et sous-agents vivent hors de la
        tâche du tour, et Core ne les touche pas (`BrainOrchestrator.cancel_turn`).

        Un échec du troisième geste est tracé sans rien casser : la file est
        déjà purgée localement, donc l'utilisateur a bien repris la main.

        Interruption unifiée (Slice 05) : ce tour-là est purgé, et le reste de
        la file est **gelé** comme après une coupure pendant la parole
        (`note_floor_taken("thinking")`, que le bridge pose déjà avant toute
        attente ; ici par sûreté, sans effet s'il est déjà posé) jusqu'à la
        décision d'adressage du tour suivant.
        """

        if not correlation_id or self._stopping:
            return False
        self.note_floor_taken("thinking", correlation_id=correlation_id)
        if correlation_id in self._abandoned_correlations:
            return False
        self._abandoned_correlations[correlation_id] = None
        while len(self._abandoned_correlations) > 64:
            self._abandoned_correlations.popitem(last=False)
        for queued in tuple(self._pending) + tuple(self._deferred.values()):
            if queued.correlation_id == correlation_id:
                self._defer(queued, SpeechCandidateStatus.SUPERSEDED, "turn_abandoned")
        self._invalidate_reflex("turn_abandoned", correlation_id=correlation_id)
        reflex = self._reflex
        if reflex is not None and reflex.correlation_id == correlation_id:
            self._reflex = None
            self._skip_reflex(reflex, "turn_abandoned")
        self._replan()
        cancel = getattr(self.core, "cancel_brain_turn", None)
        cancelled: object = None
        error: str | None = None
        if callable(cancel):
            try:
                result = await cancel(self.conversation_id, correlation_id=correlation_id)
                cancelled = bool((result or {}).get("cancelled")) if isinstance(result, dict) else None
            except Exception as exc:  # transport, 4xx, Core arrêté : jamais fatal ici
                error = f"{type(exc).__name__}: {exc}"
        self._trace(
            SPEECH_TURN_ABANDONED,
            "Tour du cerveau abandonné : l'utilisateur a repris la parole pendant la réflexion",
            level="warning" if error else "info",
            data={"conversation_id": self.conversation_id,
                  "session_id": str(getattr(self.session, "session_id", "")) or None,
                  "correlation_id": correlation_id,
                  "core_cancelled": cancelled,
                  "core_reachable": callable(cancel),
                  "error": error},
        )
        self._wakeup.set()
        return True

    @property
    def _without_output_final(self) -> bool:
        """La surface n'annonce jamais la fin d'une sortie (GPT-Live, duplex).

        Tout ce que l'ordonnanceur compte sur une fin *fournisseur* y est faux :
        aucun `realtime.response_done`, une identité de sortie du fournisseur
        qui ne se referme jamais et ne porte ni l'`output_id` réservé ni le
        `speech_id` (`live-output-<uuid>`). La fin d'une parole y est donc
        constatée localement (Slice 02) : audio entendu puis quiescence du
        périphérique stable pendant `live_completion_grace_ms`
        (`_note_live_playback`, `_await_output`). La surface restitue seule le
        texte entier en ajouts bornés et ordonnés
        (`live_frontend_session.append_segments`), d'où la fusion des
        paragraphes dans `_enqueue`.
        """

        return bool(getattr(self.session, "requires_local_quiescence_without_output_final", False))

    def _output_still_alive(self, output_id: str) -> bool:
        if getattr(self.session, "active_output_id", None) == output_id:
            return True
        alive = self.output_alive
        return bool(alive is not None and alive(output_id))

    def _skip_reflex(self, reflex: _Reflex, reason: str) -> None:
        self._trace(
            REFLEX_SKIPPED,
            "Reflex skipped",
            data={"conversation_id": self.conversation_id,
                  "session_id": str(getattr(self.session, "session_id", "")) or None,
                  "correlation_id": reflex.correlation_id, "reason": reason},
        )

    # -- notifications venues du bridge -------------------------------------

    async def note_output_event(self, event: ProtocolEnvelope) -> None:
        """Suivre la vie des sorties vocales observées par le bridge.

        Le bridge est le seul consommateur du flux du fournisseur : lire
        `session.events()` ici en ouvrirait un second, et les deux boucles se
        voleraient les évènements. L'ordonnanceur est donc notifié.
        """

        payload = event.payload or {}
        if event.message_type in (FLOOR_TAKEN, FLOOR_DECIDED):
            # Même canal, aucune suspension : le bridge l'envoie avant d'attendre
            # l'arrêt du périphérique, et le gel doit être posé à ce moment-là.
            self._note_floor_event(event.message_type, payload)
            return
        output_id = str(payload.get("output_id") or "")
        if event.message_type in (LIVE_OUTPUT_AUDIBLE, LIVE_OUTPUT_QUIESCENT):
            self._note_live_playback(event.message_type)
            return
        if event.message_type == "realtime.audio":
            if self._active is not None and isinstance(self._active.request, ConversationCandidate):
                return  # No backend speech latency/known intended text for direct generation.
            # Le bridge ne relaie que le **premier** bloc audio de chaque
            # sortie : il n'y a donc rien à dédupliquer ici, et la marque est de
            # toute façon consommée par la mesure. Une sortie sans `speech_id`
            # est un réflexe de surface, qui n'a pas de demande de parole à
            # chronométrer.
            speech_id = str(payload.get("speech_id") or "")
            # La sortie en cours ne renseigne la corrélation que si c'est bien
            # elle qui joue : recopier celle d'une autre parole rattacherait la
            # mesure au mauvais tour, ce qui est pire que de ne rien dire.
            active = self._active if self._active is not None and self._active.request.id == speech_id else None
            self._latency.measure(
                LATENCY_FIRST_BRAIN_AUDIO,
                speech_id,
                kind=LATENCY_FIRST_BRAIN_AUDIO_KIND,
                data={
                    "conversation_id": self.conversation_id,
                    "session_id": str(getattr(self.session, "session_id", "")) or None,
                    "speech_id": speech_id or None,
                    "output_id": output_id or None,
                    "correlation_id": active.request.correlation_id if active is not None else None,
                    "work_id": active.request.work_id if active is not None else None,
                    "kind": active.request.kind.value if active is not None else None,
                },
            )
            return
        if event.message_type == "realtime.output_started":
            if output_id and not self._without_output_final:
                # Sans fin de sortie, rien ne retirerait jamais cette identité :
                # la file resterait occupée pour la vie de la session, et plus
                # une seule parole du cerveau ne serait dite après la première
                # sortie du fournisseur. La quiescence locale est déjà tenue
                # par le bridge, et l'utilisateur par `_user_speaking`.
                self._live_outputs.add(output_id)
                self._idle.clear()
            return
        if event.message_type != "realtime.response_done":
            return
        status = str(payload.get("status") or "unknown")
        if output_id:
            self._live_outputs.discard(output_id)
        if not self._live_outputs:
            self._idle.set()
        active = self._active
        if active is not None and output_id and output_id == active.output_id:
            active.status = status
            active.completion_basis = COMPLETION_PROVIDER_DONE
            active.done.set()

    def _note_live_playback(self, message_type: str) -> None:
        """Turn the bridge's local playback evidence into a Live end of speech.

        Only on a surface without output final: elsewhere `response_done` is the
        end, and inventing a second one is forbidden. Neither signal names the
        output (Live ids are the adapter's, `live-output-<uuid>`), so audio is
        attributed to the speech the mouth is delivering — the scheduler is the
        only caller of `speak()`. Documented limit: audio the Live model speaks
        on its own while a brain speech is dispatched counts for that speech.

        - audible: this speech was heard; any running grace is cancelled;
        - quiescent after audio: the grace starts (once per silence: a repeated
          proof does not push the end further);
        - audible again during the grace: a pause between sentences, recorded
          (`live_pauses_ms`, `live_pause_count`, `live_pause_max_ms` on the
          completion) when it lasted at least `LIVE_PAUSE_FLOOR_MS` (shorter is
          block jitter). The final silence is `release_after_quiescence_ms`;
        - grace elapsed without audio: `completed`, basis `local_quiescence`.
        """

        active = self._active
        if active is None or active.done.is_set() or not self._without_output_final:
            return
        if message_type == LIVE_OUTPUT_AUDIBLE:
            active.audio_heard = True
            active.heard.set()
            # Audio resumed during the grace: a pause between two sentences of
            # this speech, unless it is block jitter. Measured to size the grace (Slice 06).
            gap = (None if active.quiescent_at is None
                   else int(round((asyncio.get_running_loop().time() - active.quiescent_at) * 1000)))
            if gap is not None and gap >= LIVE_PAUSE_FLOOR_MS:
                active.live_pause_count += 1
                active.live_pause_max_ms = max(active.live_pause_max_ms, gap)
                if len(active.live_pauses_ms) < LIVE_PAUSES_KEPT:
                    active.live_pauses_ms.append(gap)
            active.quiescent_at = None
            if active.grace is not None:
                active.grace.cancel()
                active.grace = None
            return
        if not active.audio_heard or active.quiescent_at is not None:
            return
        loop = asyncio.get_running_loop()
        active.quiescent_at = loop.time()
        active.grace = loop.call_later(self.live_completion_grace_ms / 1000, self._complete_on_quiescence, active)

    def _complete_on_quiescence(self, active: _ActiveSpeech) -> None:
        active.grace = None
        if active.done.is_set() or active.quiescent_at is None:
            return  # Audio resumed, or the delivery ended another way.
        active.release_after_quiescence_ms = round(
            (asyncio.get_running_loop().time() - active.quiescent_at) * 1000, 1)
        active.completion_basis = COMPLETION_LOCAL_QUIESCENCE
        # A barge-in during the grace keeps `interrupted`: `_speak` reads it first.
        active.status = "completed"
        active.done.set()

    def note_interruption(self, cursor: PlaybackCursor | None) -> None:
        """Marquer la parole en cours coupée par l'utilisateur (spec §12, étape 1).

        Synchrone et sans point de suspension : le bridge l'appelle juste après
        avoir arrêté la lecture, et rien ici ne doit retarder la suite de la
        séquence d'interruption.

        Un curseur absent (pile sans identifiant de sortie, Décision 21) ou
        désignant une autre sortie — un réflexe de surface, qui n'a pas de
        `SpeechRequest` — marque quand même la parole du cerveau en cours : le
        haut-parleur est unique, ce qui a été coupé est ce qui jouait. Seules
        les millisecondes entendues restent alors inconnues, donc nulles, et
        une parole dont rien n'a été entendu n'est pas persistée.

        Interruption unifiée (Slice 05) : couper une parole, c'est aussi
        prendre la parole. La chaîne coupée est bloquée comme avant, et le
        **reste** de la file est gelé (`note_floor_taken("speaking")`) jusqu'à
        la décision d'adressage du nouveau tour. Le bridge pose ce gel avant
        d'attendre l'arrêt du périphérique ; ici, par sûreté, sans effet s'il
        est déjà posé. Sans parole active (la réflexion, ou un réflexe de
        surface), rien n'est marqué ici : le bridge a posé le gel lui-même.
        """

        active = self._active
        if active is None:
            return
        self.note_floor_taken("speaking")
        active.interrupted = True
        candidate = self._candidates.get(active.request.id)
        if candidate is not None:
            self._blocked_chains.add(candidate.chunk.chain_id)
        self._replan()
        if cursor is not None and cursor.speech_id in {active.request.id, active.output_id}:
            active.played_ms = cursor.played_ms
        if self._without_output_final and not active.done.is_set():
            # Surface Live : aucune fin de sortie ne viendra. Le bridge vient
            # d'arrêter le périphérique et de jeter l'audio en vol, donc la
            # quiescence locale n'est plus relayée ; sans ce geste la parole
            # coupée tient la bouche jusqu'au filet de `output_timeout_s`
            # (30 s) et la réponse suivante n'est jamais dite à temps.
            if active.grace is not None:
                active.grace.cancel()
                active.grace = None
            active.status = "interrupted"
            active.done.set()

    # -- interruption unifiée (Slice 05) -------------------------------------

    def note_floor_taken(self, while_: str, *, correlation_id: str | None = None) -> None:
        """L'utilisateur prend la parole : plus rien d'ancien ne démarre avant la décision de son tour.

        Geste de bouche appelé à **tout** barge-in accepté, pendant la parole
        (`while_="speaking"`) comme pendant la réflexion (`"thinking"`) —
        Décision « Interruption unifiée » du 28/09/2026. Synchrone et sans point
        de suspension, comme `note_interruption` : le bridge le pose avant
        d'attendre l'arrêt du périphérique.

        Toute parole du cerveau encore en file devient non éligible
        (`deferred` / `floor_taken`) ; la parole active, elle, relève de la
        coupure (`note_interruption`). Le gel se lève sur :

        - une intention nouvelle de Core (tour adressé, ou incertain promu) :
          raison `addressed`, et les règles de la Slice 04 s'appliquent
          (`held_for_brain`) ; en conversation directe, la demande de réponse
          du nouveau tour (`request_conversation`) ;
        - une décision du bridge qui écarte le tour (`noise`, `unaddressed`,
          `rejected`, `note_floor_decided`) : la file reprend telle quelle ;
        - pour un tour `uncertain`, Core qui le solde sans promotion
          (`brain.turn.unpromoted` de CETTE corrélation) : raison `unaddressed` ;
        - le filet `floor_taken_max_s` après la fin de la parole de
          l'utilisateur (`floor_uncertain_max_s` après une décision
          `uncertain`) : raison `timeout`, tracé en warning ;
        - l'arrêt de la voix : raison `voice_background`.

        Rien d'autre : aucun travail, job ni sous-agent n'est touché
        (Décisions 15 et 35). Idempotent : un gel déjà posé n'est ni refait ni
        prolongé. Trace `voice.floor_taken` (`while`), évènement de conversation
        `mouth.floor.taken`.
        """

        if self._stopping or self._floor is not None:
            return
        state = while_ if while_ in FLOOR_WHILE else "speaking"
        floor = _Floor(floor_id=str(uuid.uuid4()), while_=state, since=self._loop_time(),
                       correlation_id=correlation_id if isinstance(correlation_id, str) and correlation_id else None)
        self._floor = floor
        self._arm_floor_deadline()
        self._trace(SPEECH_FLOOR_TAKEN, "User took the floor", data={
            **self._floor_fields(floor), "user_speaking": self._user_speaking,
            "pending": len(self._pending) + len(self._deferred),
            **self._floor_event(_T.MOUTH_FLOOR_TAKEN, floor, SPEECH_FLOOR_TAKEN)})
        self._replan()

    def note_floor_decided(self, decision: str, *, correlation_id: str | None = None) -> None:
        """Le bridge a classé le segment de l'utilisateur qui a suivi la coupure.

        `noise`, `unaddressed`, `rejected` : ce n'était pas un tour pour
        Jarvis, la file reprend telle quelle. `addressed`, `uncertain` : le tour
        est parti vers Core ; le gel attend son intention nouvelle (jamais une
        supposition de surface). `addressed` garde le filet
        `floor_taken_max_s` (Core active l'intention à l'acceptation) ;
        `uncertain` passe au filet `floor_uncertain_max_s` et attend que Core
        tranche CE tour : promotion (intention nouvelle ⇒ `addressed`) ou
        `brain.turn.unpromoted` (⇒ `unaddressed`). Sans gel, rien.
        """

        floor = self._floor
        if floor is None:
            return
        if decision not in FLOOR_DECISIONS:
            self._trace(SPEECH_IGNORED, "Invalid floor decision", level="warning",
                        data={"conversation_id": self.conversation_id, "reason": "invalid_floor_decision"})
            return
        if decision in FLOOR_RELEASING_DECISIONS:
            self._release_floor(decision, correlation_id=correlation_id)
            return
        floor.decision, floor.decided_correlation_id = decision, correlation_id
        if decision == "uncertain":
            self._arm_floor_deadline()

    def _note_unpromoted(self, payload: dict) -> None:
        """Core a soldé un tour `uncertain` sans que le cerveau le prenne : dégel `unaddressed`."""

        floor = self._floor
        correlation_id = payload.get("correlation_id")
        if (floor is None or floor.decision != "uncertain" or not isinstance(correlation_id, str)
                or correlation_id != floor.decided_correlation_id):
            return  # Un autre tour, ou aucun gel qui l'attende.
        self._release_floor("unaddressed", correlation_id=correlation_id)

    def _note_floor_event(self, message_type: str, payload: dict) -> None:
        correlation_id = payload.get("correlation_id")
        correlation_id = correlation_id if isinstance(correlation_id, str) and 0 < len(correlation_id) <= 256 else None
        if message_type == FLOOR_TAKEN:
            self.note_floor_taken(str(payload.get("while") or ""), correlation_id=correlation_id)
        else:
            self.note_floor_decided(str(payload.get("decision") or ""), correlation_id=correlation_id)

    def _arm_floor_deadline(self) -> None:
        """(Ré)armer le filet : `floor_taken_max_s` après la fin de parole de l'utilisateur."""

        floor = self._floor
        if floor is None:
            return
        if floor.deadline is not None:
            floor.deadline.cancel()
            floor.deadline = None
        base = self.floor_uncertain_max_s if floor.decision == "uncertain" else self.floor_taken_max_s
        delay = base + (self.user_speech_hold_s if self._user_speaking else 0.0)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return  # appel hors boucle (sonde synchrone) : le prochain signal armera
        floor.deadline = loop.call_later(delay, self._on_floor_deadline, floor.floor_id)

    def _on_floor_deadline(self, floor_id: str) -> None:
        floor = self._floor
        if floor is None or floor.floor_id != floor_id:
            return
        floor.deadline = None
        self._release_floor("timeout")

    def _release_floor(self, reason: str, *, correlation_id: str | None = None) -> None:
        """Lever le gel, dire pourquoi et depuis combien de temps, puis rendre la file."""

        floor, self._floor = self._floor, None
        if floor is None:
            return
        if floor.deadline is not None:
            floor.deadline.cancel()
            floor.deadline = None
        held_ms = max(0, int(round((self._loop_time() - floor.since) * 1000)))
        timeout = reason == "timeout"
        self._trace(
            SPEECH_FLOOR_RELEASED,
            "Floor released without an addressing decision" if timeout else "Floor released",
            level="warning" if timeout else "info",
            data={**self._floor_fields(floor), "reason": reason, "duration_ms": held_ms,
                  "decision": floor.decision, "decided_correlation_id": correlation_id,
                  **({"code": "floor_uncertain_timeout" if floor.decision == "uncertain" else "floor_taken_timeout",
                      "user_speaking": self._user_speaking} if timeout else {}),
                  **self._floor_event(_T.MOUTH_FLOOR_RELEASED, floor, SPEECH_FLOOR_RELEASED,
                                      reason=reason, duration_ms=held_ms)})
        if self._stopping:
            return
        self._replan()
        self._wakeup.set()

    def _floor_fields(self, floor: _Floor) -> dict[str, object]:
        return {"conversation_id": self.conversation_id,
                "session_id": str(getattr(self.session, "session_id", "")) or None,
                "floor_id": floor.floor_id, "while": floor.while_, "correlation_id": floor.correlation_id}

    def _floor_event(self, event_type: ConversationEventType, floor: _Floor, journal_kind: str, *,
                     reason: str | None = None, duration_ms: int | None = None) -> dict[str, object]:
        """Record one floor fact (diagnostic instant); return the journal `data` entry that joins it."""

        recorder = self.conversation_events
        if recorder is None:
            return {}
        try:
            attributes: dict[str, object] = {"while": floor.while_}
            if reason is not None:
                attributes["reason"] = reason
            if duration_ms is not None:
                attributes["duration_ms"] = duration_ms
            event_id = recorder.record(
                event_type, producer=PRODUCER_SPEECH_SCHEDULER, conversation_id=self.conversation_id,
                source_ids=(floor.floor_id,), occurred_at=self.clock.now(),
                session_id=optional_id(str(getattr(self.session, "session_id", "")) or None),
                correlation_id=optional_id(floor.correlation_id), trace_ref=journal_trace(journal_kind),
                attributes=attributes)
            return journal_ref(event_id)
        except Exception as exc:  # noqa: BLE001 - instrumentation never changes speech delivery
            self._trace(PRODUCER_FAILED, "Conversation event not recorded", level="warning",
                        data={"conversation_id": self.conversation_id, "event_type": event_type.value,
                              "exception_type": type(exc).__name__})
            return {}

    # -- consommation des évènements Core -----------------------------------

    async def _consume_core_events(self) -> None:
        """Rester abonné à `/v1/events` tant que la voix est active.

        Le flux peut se taire sans erreur : `CoreEventBus` désabonne un abonné
        dont la file déborde, et `events()` rend simplement la main quand le
        websocket se ferme (Décision 25). Une fin de boucle est donc traitée
        comme une coupure, pas comme un arrêt demandé — seule l'annulation de
        la tâche arrête cet abonnement.
        """

        while True:
            stream: AsyncIterator[ProtocolEnvelope] | None = None
            try:
                stream = self.core.events(on_connected=self._subscription_ready)
                async for envelope in stream:
                    await self.handle_core_event(envelope)
            except asyncio.CancelledError:
                await self._close_stream(stream)
                raise
            except Exception as exc:
                self._trace(
                    STREAM_FAILED,
                    f"Flux d'évènements Core interrompu: {type(exc).__name__}: {exc}",
                    level="warning",
                    data={"conversation_id": self.conversation_id, "code": "core_event_stream_failed"},
                )
            else:
                self._trace(
                    STREAM_CLOSED,
                    "Flux d'évènements Core fermé sans erreur : réabonnement",
                    level="warning",
                    data={"conversation_id": self.conversation_id, "code": "core_event_stream_closed"},
                )
            self._stream_connected = False
            self._subscribed.clear()
            self._source_unknown("stream_gap")
            await self._close_stream(stream)
            # Décision 31 : pas de rejeu. Ce qui a été manqué est perdu, donc
            # ce qui reste en file et n'est plus forcément vrai est jeté.
            self._drop_transient(reason="stream_gap")
            self._forget_reflex_work("stream_gap")
            # Une fin de travail a pu se perdre dans le trou : mieux vaut
            # rendre l'écoute à l'écran que laisser l'orbe figée au violet.
            await self._set_busy_work(set())
            # Attente de reconnexion volontairement sur `asyncio.sleep` et non
            # sur l'horloge injectée : celle-ci sert à dater et à comparer des
            # TTL, et une horloge de test qui « dort » instantanément
            # transformerait cette boucle en attente active qui ne rendrait
            # jamais la main à l'ordonnanceur asyncio.
            await asyncio.sleep(self.reconnect_delay_s)

    async def _close_stream(self, stream: AsyncIterator[ProtocolEnvelope] | None) -> None:
        aclose = getattr(stream, "aclose", None)
        if aclose is None:
            return
        try:
            await aclose()
        except Exception as exc:
            # Fermer un générateur déjà mort ne doit pas empêcher le
            # réabonnement, mais l'anomalie reste visible.
            self._trace(
                STREAM_FAILED,
                f"Fermeture du flux d'évènements Core en erreur: {type(exc).__name__}: {exc}",
                level="warning",
                data={"conversation_id": self.conversation_id, "code": "core_event_stream_close_failed"},
            )

    async def handle_core_event(self, envelope: ProtocolEnvelope) -> None:
        """Router un évènement Core. Point d'entrée unique, aussi pour les tests."""

        if self._stopping:
            return
        message_type = envelope.message_type
        if self.interaction_mode is not None and message_type == INTERACTION_MODE_CHANGED:
            # Routé **avant** le filtre cerveau : le mode n'est pas un
            # évènement de tour, et il n'appartient pas à une conversation.
            self.interaction_mode.observe(envelope)
            return
        if message_type == BOARD_VOICE_BINDING_CHANGED:
            # Avant le filtre de conversation : l'évènement porte justement la
            # conversation **suivante**, que ce filtre jetterait.
            self._note_voice_binding(envelope)
            return
        if not message_type.startswith(BRAIN_EVENT_PREFIX) and message_type != "voice.turn.admitted":
            return
        payload = envelope.payload or {}
        conversation_id = str(payload.get("conversation_id") or envelope.conversation_id or "")
        if self._rebinding_to is not None:
            self._trace(
                SPEECH_IGNORED,
                "Évènement cerveau reçu pendant le changement de Board",
                data={"conversation_id": conversation_id, "expected_conversation_id": self.conversation_id,
                      "rebinding_to": self._rebinding_to, "message_type": message_type, "reason": "board_rebind"},
            )
            return
        if conversation_id and conversation_id != self.conversation_id:
            self._trace(
                SPEECH_IGNORED,
                "Évènement cerveau d'une autre conversation",
                data={
                    "conversation_id": conversation_id,
                    "expected_conversation_id": self.conversation_id,
                    "message_type": message_type,
                },
            )
            return

        if message_type == BRAIN_CONTEXT_REQUESTED:
            # Avant le réarmement de l'activité : un briefing n'est ni un tour ni du travail du cerveau, il ne garde pas
            # une séance ouverte (une séance Live ouverte est facturée).
            self._start_briefing(payload)
            return
        # Décision 32 : le cerveau qui travaille est de l'activité utile. Le
        # délai repart du **dernier** évènement, donc un cerveau muet finit
        # quand même par rendre la session au fond.
        if message_type == "brain.source.changed":
            self.update_speech_context(payload)
        elif message_type in (BRAIN_TURN_ACCEPTED, BRAIN_INTENT_REVISED):
            self._note_revision(payload.get("revision"))
            self.update_speech_context(payload)
        elif message_type == BRAIN_STATE_UPDATED:
            self._note_revision(payload.get("revision"))
        await self._rearm_activity()
        if self._stopping:
            return

        if message_type == BRAIN_SPEECH_REQUESTED:
            request = self._read_request(payload)
            if request is not None:
                self._remember(self._core_speech_ids, request.id, None)
                # Borne de départ de la mesure 3, posée avant la mise en file :
                # l'attente du silence et le tri des demandes font partie du
                # délai que l'utilisateur subit, ils ne s'en retranchent pas.
                self._latency.mark(LATENCY_FIRST_BRAIN_AUDIO, request.id)
                if (parse_event_interrupt_work_id(request.work_id) is not None
                        and request.id not in self._seen_speech_ids and request.id not in self._event_ids):
                    self._start_event_interrupt(request)
                else:
                    self._enqueue(request)
        elif message_type == BRAIN_TURN_ACCEPTED:
            current = self._reflex or self._live_reflex
            if current is not None and current.correlation_id != payload.get("correlation_id"):
                self._invalidate_reflex("new_turn")
            self._note_revision(payload.get("revision"))
            # Un nouveau tour utilisateur faisant autorité est une révision
            # d'intention : ce qui attendait d'être dit sur l'intention
            # précédente ne l'est plus (spec section 6).
            self._replan()
        elif message_type == BRAIN_INTENT_REVISED:
            self._invalidate_reflex("intent_revised")
            for field in ("superseded_work_ids", "cancelled_work_ids"):
                for work_id in payload.get(field, ()) if isinstance(payload.get(field), (list, tuple)) else ():
                    if work_id in self._reflex_work:
                        correlation = self._reflex_work[work_id][0]
                        self._reflex_work[work_id] = (correlation, False)
                        self._reflex_terminal[correlation] = True
            while len(self._reflex_terminal) > 128:
                self._reflex_terminal.popitem(last=False)
            self._note_revision(payload.get("revision"))
            # Core a désigné le travail dont la parole n'est plus vraie. C'est
            # une décision du cerveau, pas une heuristique de surface : elle
            # emporte donc aussi les paroles durables (résultat, question), que
            # rien d'autre ne permet de retirer (Décision 14). Le travail
            # `retained` n'est jamais touché.
            # Work generation invalidations come from the exact dependency context, not reusable IDs.
            self._replan()
        elif message_type == BRAIN_STATE_UPDATED:
            self._note_revision(payload.get("revision"))
        elif message_type == BRAIN_PRESENTATION_HANDED:
            self._note_handed(payload)
        elif message_type == BRAIN_TURN_UNPROMOTED:
            self._note_unpromoted(payload)
        elif message_type == BRAIN_PRESENTATION_VERDICT:
            self._apply_verdicts(payload)
        elif message_type in (BRAIN_WORK_STARTED, BRAIN_WORK_COMPLETED, BRAIN_WORK_FAILED):
            # Contrat de Core : la corrélation d'un `brain.work.*` est celle de
            # l'**enveloppe** (`BrainOrchestrator._publish`) ; sa charge utile n'a
            # que `work_id`, `job_id`, `kind`/`result_ref`/`error_class` et un
            # résumé (`docs/handoff-realtime-brain/docs/05-event-contracts.md`).
            # La lire dans la charge utile ne trouvait jamais rien : aucun
            # travail n'était retenu pour le réflexe, `work_terminal` ne le
            # retenait jamais (Slice 01 maestro-latency, 29 novembre 2026).
            correlation, work_id = envelope.correlation_id, payload.get("work_id")
            if isinstance(correlation, str) and correlation and len(correlation) <= 256 and isinstance(work_id, str) and work_id and len(work_id) <= 256:
                active = message_type == BRAIN_WORK_STARTED
                # A late start cannot resurrect work already observed terminal.
                previous = self._reflex_work.get(work_id)
                if previous is not None and not previous[1]:
                    active = False
                self._reflex_work[work_id] = (correlation, active)
                while len(self._reflex_work) > 128:
                    self._reflex_work.popitem(last=False)
                if not active:
                    self._reflex_terminal[correlation] = True
                    while len(self._reflex_terminal) > 128:
                        self._reflex_terminal.popitem(last=False)
                    self._invalidate_reflex("work_terminal", correlation_id=correlation)
                self._wakeup.set()
        # `brain.work.*` n'est pas de la parole : ce sont des faits. Core émet
        # lui-même la `brain.speech.requested` quand un échec mérite d'être dit
        # (Décision 13) ; en fabriquer une ici remettrait de la politique de
        # parole dans la surface.
        await self._track_busy_work(message_type, payload, correlation_id=envelope.correlation_id)

    def _start_event_interrupt(self, request: SpeechRequest) -> None:
        """La personne vient de régler à l'écran ce dont Maestro parle peut-être (Slice 13) : la prise d'acte passe
        par une tâche à part, pour que le fil des évènements ne s'arrête pas pendant qu'on attend qu'elle se taise."""

        self._remember(self._event_ids, request.id, None)
        task = asyncio.create_task(self._event_interrupt(request), name="jarvis-speech-event-interrupt")
        self._event_tasks.add(task)
        task.add_done_callback(self._event_tasks.discard)

    async def _event_interrupt(self, request: SpeechRequest) -> None:
        """Couper Maestro (la séquence du barge-in, jamais une autre), puis mettre la prise d'acte en file.

        1. Jamais pendant que la personne parle : on attend qu'elle se taise (elle a la parole ; ce qu'elle dit part
           au PA comme d'habitude, et la prise d'acte suit).
        2. Si Maestro parle : `interrupt_output(EVENT_INTERRUPT_REASON)` — `_barge_in` du bridge, gel de la bouche
           compris, la phrase coupée abandonnée (rien ne reprend de soi-même). Le gel que CETTE coupure a posé est levé
           aussitôt (`event_interrupt`) : personne n'a pris la parole, aucune décision d'adressage ne viendra.
        3. La parole entre en file : elle part dès que la sortie est libre, encadrée pour GPT-Live
           (`live_commentary` : il prend acte avec ses mots et enchaîne).

        Ne lève pas : une coupure impossible est tracée et la prise d'acte part quand même, après la phrase en cours.
        """

        ref = parse_event_interrupt_work_id(request.work_id)
        data = {"conversation_id": self.conversation_id, "speech_id": request.id, "ref": ref}
        async with self._event_lock:
            waited = self._user_speaking
            self._trace(SPEECH_EVENT_INTERRUPT, "Évènement de l'écran : Maestro va en prendre acte",
                        data={**data, "phase": "received", "user_speaking": waited})
            while self._user_speaking and not self._stopping and not request.is_expired(self.clock.now()):
                # Borné par l'échéance de la prise d'acte : une voix qui ne finit jamais ne la retient pas pour
                # toujours (passée l'échéance, la mise en file la solde `expired`, tracée).
                try:
                    await asyncio.wait_for(self._user_quiet.wait(), timeout=1.0)
                except asyncio.TimeoutError:
                    continue
                await asyncio.sleep(0)  # une reprise de parole immédiate repose `_user_speaking`
            if self._stopping:
                return
            if self._user_speaking:
                self._trace(SPEECH_EVENT_INTERRUPT, "Prise d'acte échue pendant que la personne parlait",
                            level="warning", data={**data, "phase": "expired", "code": "event_interrupt_expired"})
                self._enqueue(request)
                return
            cut, floor_before = False, self._floor
            interrupt = self.interrupt_output
            if interrupt is not None:
                try:
                    cut = bool(await interrupt(EVENT_INTERRUPT_REASON))
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - captured: the acknowledgement still goes after the sentence
                    self._trace(SPEECH_EVENT_INTERRUPT_FAILED, "Coupure pour un évènement de l'écran impossible",
                                level="error", data={**data, "code": "event_interrupt_failed",
                                                     "exception_type": type(exc).__name__, "error": str(exc)[:300]})
            floor = self._floor
            if cut and floor is not None and floor is not floor_before:
                self._release_floor(EVENT_INTERRUPT_REASON)
            self._trace(SPEECH_EVENT_INTERRUPT, "Prise d'acte de l'évènement mise en file",
                        data={**data, "phase": "queued", "cut": cut, "waited_for_user": waited,
                              "interrupt_wired": interrupt is not None})
            self._enqueue(request)
            self._wakeup.set()

    def _start_briefing(self, payload: dict) -> None:
        """Injecter un contexte discret de Speech dans la séance, hors du fil des évènements (un append Live attend son
        accusé). Jamais une parole : aucune `SpeechRequest`, rien dans la file de la bouche."""

        text = payload.get("text")
        refs = payload.get("refs") if isinstance(payload.get("refs"), dict) else {}
        data = {"conversation_id": self.conversation_id, "chars": len(text) if isinstance(text, str) else 0,
                **{key: refs[key] for key in ("announcement_ids", "candidate_ids") if key in refs}}
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_BRIEFING_TEXT:
            self._trace(SPEECH_BRIEFING_FAILED, "Contexte discret de Speech hors forme : écarté", level="warning",
                        data={**data, "code": "briefing_invalid"})
            return
        withdraw = refs.get("withdraw_slots")
        if isinstance(withdraw, list) and withdraw:
            self.withdraw_slots([item for item in withdraw if isinstance(item, str)])
        candidate_ids = refs.get("candidate_ids")
        if (self._opened_by_voice and isinstance(candidate_ids, list) and candidate_ids
                and all(isinstance(item, str) and item.startswith(RECAP_CANDIDATE_PREFIX) for item in candidate_ids)):
            # Le récapitulatif d'ouverture a déjà pu être remis à la Voix (`voice_context` au démarrage). Le lui
            # redonner en `session.thinking` la fait répondre d'elle-même (« D'accord. Je prends note… », trace du
            # 2026-12-12) : jamais en contexte discret avant qu'elle n'ait parlé. Trois issues, toutes tracées :
            # déjà couvert → écarté ; plus riche et la personne n'a rien dit → dit en complément d'accueil ; sinon →
            # contexte discret (la voix s'en sert si on lui demande).
            if self._recap_covered_by_opening(text):
                self._trace(SPEECH_BRIEFING_DROPPED, "Récapitulatif déjà porté par le contexte d'ouverture : non réinjecté",
                            data={**data, "code": "recap_already_in_opening_context"})
                return
            if not self._user_spoke_since_opening and getattr(self.session, "opening_recap_missing", False):
                # Le cadre du complément fait partie de l'identité : sans lui, rien n'est dit après l'accueil.
                self._trace(SPEECH_BRIEFING_DROPPED, "Identité sans cadre de complément d'accueil : rien de plus n'est dit",
                            level="warning", data={**data, "code": "recap_frame_absent_from_identity"})
                return
            if not self._user_spoke_since_opening and self._speak_recap_followup(text, candidate_ids[0], data):
                return
        append = getattr(self.session, "append_briefing", None)
        if not callable(append):
            # Jamais `send_context` à la place : sur Realtime il demande une réponse, le briefing serait dit.
            self._trace(SPEECH_BRIEFING_UNSUPPORTED, "Séance vocale sans contexte discret : briefing non injecté",
                        level="warning", data={**data, "code": "briefing_unsupported"})
            return
        task = asyncio.create_task(self._append_briefing(append, text, data), name="jarvis-speech-briefing")
        self._briefing_tasks.add(task)
        task.add_done_callback(self._briefing_tasks.discard)

    def _recap_covered_by_opening(self, text: str) -> bool:
        """Le récapitulatif ne dit rien de plus que le contexte d'ouverture (connu) : mêmes mots, à 90 % près."""

        # Le briefing d'ouverture tel que la séance l'a reçu (`LiveFrontendSession.opening_briefing`), sauf contexte posé.
        context = self.opening_context or getattr(self.session, "opening_briefing", None)
        if not isinstance(context, str) or not context:
            return False
        words = re.findall(r"\w+", text.casefold())
        if not words:
            return True
        known = set(re.findall(r"\w+", context.casefold()))
        return sum(word in known for word in words) / len(words) >= 0.9

    def _speak_recap_followup(self, text: str, candidate_id: str, data: dict[str, object]) -> bool:
        """Dire le récapitulatif de la séance en complément de l'accueil (parole cadrée `speech_opening_recap:`)."""

        try:
            request = SpeechRequest(
                conversation_id=self.conversation_id, text=text[:MAX_BRIEFING_TEXT], kind=SpeechKind.RESULT,
                priority=SpeechPriority.NORMAL, correlation_id=f"opening_recap:{self.conversation_id}"[:200],
                work_id=opening_recap_work_id(candidate_id), supersedes_key=opening_recap_work_id(candidate_id),
                expires_at=self.clock.now() + timedelta(seconds=OPENING_RECAP_TTL_S))
        except ValueError:
            return False
        self._trace(SPEECH_BRIEFING_APPENDED, "Récapitulatif plus riche que l'accueil : dit en complément",
                    data={**data, "code": "recap_spoken_after_opening"})
        self._enqueue(request)
        self._wakeup.set()
        return True

    async def _append_briefing(self, append: Callable[[str], object], text: str, data: dict[str, object]) -> None:
        async with self._briefing_lock:
            try:
                await append(text)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - one lost briefing must not stop the voice; captured with its cause
                self._trace(SPEECH_BRIEFING_FAILED, "Contexte discret de Speech non injecté", level="error",
                            data={**data, "code": "briefing_append_failed", "exception_type": type(exc).__name__,
                                  "error": str(exc)[:300]})
                return
        self._trace(SPEECH_BRIEFING_APPENDED, "Contexte discret de Speech injecté dans la séance", data={**data, "text": text[:600]})

    async def _track_busy_work(self, message_type: str, payload: dict, *, correlation_id: object = None) -> None:
        """Suivre le travail du cerveau en cours, pour l'affichage seulement.

        `brain.work.started` ouvre un travail, `completed` / `failed` le
        ferment. `brain.state.updated` et `brain.intent.revised` ne peuvent
        qu'en retirer : l'état public est durable, et un identifiant resté
        actif après une fin perdue ne doit pas figer l'orbe au violet.
        """

        busy = set(self._busy_work)
        work_id = payload.get("work_id")
        valid = isinstance(work_id, str) and 0 < len(work_id) <= 256
        if message_type == BRAIN_WORK_STARTED and valid:
            busy.add(work_id)
        elif message_type in (BRAIN_WORK_COMPLETED, BRAIN_WORK_FAILED) and valid:
            busy.discard(work_id)
            if payload.get("speech_pending") is True:
                # Le tour du PA est fini mais sa parole (Speech) ne l'est pas : l'orbe reste « en réflexion » jusqu'à
                # ce que cette parole commence, au plus `RESULT_SPEECH_WAIT_S` (puis retour à l'écoute).
                self._expect_result_speech(busy, correlation_id if isinstance(correlation_id, str) and correlation_id else work_id)
        elif message_type == BRAIN_STATE_UPDATED and isinstance(payload.get("active_work_ids"), (list, tuple)):
            expected = {item for item in busy if item.startswith(RESULT_SPEECH_PREFIX)}
            busy &= {item for item in payload["active_work_ids"] if isinstance(item, str)}
            busy |= expected
        elif message_type == BRAIN_INTENT_REVISED:
            for field in ("superseded_work_ids", "cancelled_work_ids"):
                if isinstance(payload.get(field), (list, tuple)):
                    busy -= {item for item in payload[field] if isinstance(item, str)}
        else:
            return
        while len(busy) > 128:
            busy.pop()
        await self._set_busy_work(busy)

    def _expect_result_speech(self, busy: set[str], correlation: str) -> None:
        """Marquer « la parole du résultat de ce tour est attendue » dans l'ensemble du travail affiché."""

        marker = RESULT_SPEECH_PREFIX + correlation[:200]
        busy.add(marker)
        previous = self._result_speech_timers.pop(marker, None)
        if previous is not None:
            previous.cancel()
        loop = asyncio.get_running_loop()
        self._result_speech_timers[marker] = loop.call_later(
            self.result_speech_wait_s, lambda: asyncio.ensure_future(self._settle_result_speech(marker, "timeout")))

    async def _settle_result_speech(self, marker: str | None, reason: str) -> None:
        """La parole attendue a commencé (ou le délai est écoulé) : l'orbe peut quitter la réflexion."""

        markers = [marker] if marker is not None else [item for item in self._busy_work
                                                       if item.startswith(RESULT_SPEECH_PREFIX)]
        markers = [item for item in markers if item in self._busy_work]
        for item in markers:
            timer = self._result_speech_timers.pop(item, None)
            if timer is not None:
                timer.cancel()
        if not markers or self._stopping:
            return
        self._trace("voice.result_speech_settled", "Parole du résultat : l'attente affichée se termine",
                    data={"conversation_id": self.conversation_id, "reason": reason, "count": len(markers)})
        await self._set_busy_work(self._busy_work - set(markers))

    async def _set_busy_work(self, busy: set[str]) -> None:
        was_busy = bool(self._busy_work)
        self._busy_work = busy
        if was_busy == bool(busy) or self.on_brain_busy is None or self._stopping:
            return
        try:
            value = self.on_brain_busy(bool(busy))
            if hasattr(value, "__await__"):
                await value
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # La couleur de l'orbe est un confort ; l'abonnement aux évènements
            # du cerveau porte la parole. Un bus de signaux en échec ne doit
            # pas le couper.
            self._trace(
                "voice.brain_busy_display_failed",
                "Affichage du travail du cerveau impossible",
                level="warning",
                data={"conversation_id": self.conversation_id, "code": "brain_busy_display_failed",
                      "busy": bool(busy), "exception_type": type(exc).__name__},
            )

    def _read_request(self, payload: dict) -> SpeechRequest | None:
        """Reconstruire une demande de parole, ou dire pourquoi elle est inutilisable.

        Une charge utile invalide (texte vide, priorité inconnue) est un défaut
        de contrat côté Core, pas une raison de tuer l'abonnement : elle est
        signalée et ignorée.
        """

        raw = dict(payload)
        if not raw.get("conversation_id"):
            raw["conversation_id"] = self.conversation_id
        try:
            # Défense en profondeur : Core date lui-même la péremption de la
            # parole transitoire, mais un backend futur pourrait l'oublier. Une
            # progression sans échéance resterait alors prononçable
            # indéfiniment, ce que la Décision 31 interdit. Une échéance déjà
            # présente n'est jamais écrasée.
            return SpeechRequest.from_payload(raw).with_default_ttl(self.transient_ttl_s)
        except ValueError as exc:
            self._trace(
                SPEECH_IGNORED,
                f"Demande de parole invalide: {exc}",
                level="warning",
                data={
                    "conversation_id": self.conversation_id,
                    "speech_id": raw.get("speech_id"),
                    "reason": "invalid_payload",
                },
            )
            return None

    async def _rearm_activity(self) -> None:
        if self.on_brain_activity is None:
            return
        value = self.on_brain_activity()
        if hasattr(value, "__await__"):
            await value

    def _note_revision(self, value: object) -> None:
        """Suivre la révision monotone et détecter un trou (Décision 31).

        Un saut prouve qu'au moins un évènement a été manqué. Rien n'est
        rejoué : on jette ce qui n'est probablement plus vrai et on le dit au
        journal. La reprise de contexte se fait par l'état de Core, pas par une
        parole que la surface inventerait.
        """

        if not isinstance(value, int) or isinstance(value, bool):
            return
        previous = self._last_revision
        if previous is not None and value > previous + 1:
            self._forget_reflex_work("revision_gap")
            self._source_unknown("revision_gap")
            self._trace(
                REVISION_GAP,
                "Révision de l'état cerveau discontinue : des évènements ont été manqués",
                level="warning",
                data={
                    "conversation_id": self.conversation_id,
                    "expected_revision": previous + 1,
                    "received_revision": value,
                    "code": "brain_revision_gap",
                },
            )
            self._drop_transient(reason="revision_gap")
        if previous is None or value > previous:
            self._last_revision = value

    # -- file ---------------------------------------------------------------

    def presentation_snapshot(self) -> dict:
        """Bounded diagnostics; outcome ownership and text remain in Core."""
        floor = self._floor
        return {"source_complete": self._source_complete,
                "current_source": self._current_source.to_payload() if self._current_source else None,
                # Additif (Tool Brain S4) : la parole est gelée parce que l'utilisateur tient le plancher.
                "floor": {"while": floor.while_, "decision": floor.decision} if floor is not None else None,
                "candidates": [{**self._fields(item.request), "status": item.status.value,
                    "reason": item.reason, "outcome_id": item.request.outcome_id,
                    "source": item.request.source.to_payload() if item.request.source else None,
                    "chunk": item.chunk.to_payload(),
                    "age_ms": max(0, int((self.clock.now() - item.request.created_at).total_seconds() * 1000))}
                    for item in self._candidates.values()]}

    def update_speech_context(self, payload: dict) -> None:
        """Apply Core intent authority, never the general working-state revision."""
        if self._stopping:
            return
        watermark = self._intent_watermark
        try:
            if type(payload.get("schema_version")) is not int or payload["schema_version"] != 1 or payload.get("conversation_id") != self.conversation_id:
                raise ValueError("Invalid source context envelope")
            complete = payload["source_complete"]
            if type(complete) is not bool:
                raise ValueError("Invalid completeness")
            source = SpeechSource.from_payload(payload["current_speech_source"]) if payload["current_speech_source"] is not None else None
            raw = payload["invalidated_dependencies"]
            if not isinstance(raw, list) or len(raw) > 256:
                raise ValueError("Invalid dependencies")
            invalid = {SpeechDependency.from_payload(item) for item in raw}
            if len(self._invalidated_dependencies | invalid) > 4096:
                raise ValueError("Dependency retention exhausted")
            self._invalidated_dependencies.update(invalid)
            if source is not None and source.intent_epoch < self._intent_watermark:
                self._replan()  # Old snapshots may add tombstones, never roll intent backwards.
                return
            if source is not None and source.intent_epoch == self._intent_watermark and self._current_source is not None and source != self._current_source:
                raise ValueError("Conflicting source at the same epoch")
            if source is None and self._intent_watermark >= 0:
                raise ValueError("Current source disappeared")
            self._current_source = source
            if source is not None:
                self._intent_watermark = source.intent_epoch
            self._source_complete = complete
        except (ValueError, TypeError, KeyError):
            self._source_complete = False
        self._flush_greeting()
        self._flush_missed_results()
        self._update_analysis_source()
        if self._floor is not None and self._intent_watermark > watermark:
            # Intention nouvelle de Core (tour adressé, ou incertain promu) : la
            # décision est prise, et c'est la Slice 04 qui juge la file — le
            # replan du dégel retient d'emblée ce qui est devenu passé.
            self._release_floor("addressed", correlation_id=self._current_source.correlation_id
                                if self._current_source is not None else None)
            return
        self._replan()

    def _update_analysis_source(self) -> None:
        analysis = getattr(self.session, "analysis", None)
        if analysis is not None:
            analysis.update_source(source=self._current_source, source_complete=self._source_complete,
                                   invalidated_dependencies=tuple(self._invalidated_dependencies)[:256])

    async def wait_subscribed(self, timeout_s: float) -> bool:
        """Vrai dès que l'abonnement à `/v1/events` est établi, faux après `timeout_s` (ou à l'arrêt).

        Core ne rejoue rien (Décision 31) : ce qu'un appelant fait publier avant l'abonnement serait perdu.
        """

        if self._stream_connected:
            return True
        try:
            await asyncio.wait_for(self._subscribed.wait(), timeout_s)
        except TimeoutError:
            return False
        return self._stream_connected

    def _subscription_ready(self) -> None:
        if self._stopping:
            return
        self._stream_connected = True
        self._subscribed.set()
        self._resync_interaction_mode()
        self._source_unknown("subscribed")

    def _resync_interaction_mode(self) -> None:
        """Reprendre le mode d'interaction à chaque abonnement réussi (Slice 02).

        `CoreEventBus` ne rejoue rien et peut évincer un abonné lent : ce qui
        s'est dit pendant que le flux était coupé est perdu. Sans cette
        relecture, un processus Voice démarré après le dernier changement de
        mode resterait au mode assistant jusqu'au changement suivant — qui peut
        ne jamais venir, parce qu'un utilisateur qui présente ne rebascule pas
        pour faire plaisir au logiciel.

        Tâche à part, jamais attendue : l'abonnement au flux ne doit pas
        dépendre d'une lecture HTTP, et un Core qui traîne ne doit pas retarder
        la parole. Une panne est absorbée — l'évènement suivant rattrapera —
        mais elle est dite.
        """

        if self.interaction_mode is None or not self._running:
            return
        query = getattr(self.core, "interaction_mode", None)
        if not callable(query):
            return

        async def resync() -> None:
            try:
                self.interaction_mode.adopt(await query())
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - Core arrêté, jeton, réseau, délai
                self._trace(
                    "interaction.mode.resync_failed",
                    f"Mode d'interaction non relu à l'abonnement : {type(exc).__name__}: {exc}",
                    level="warning",
                    data={"code": "interaction_mode_resync_failed"},
                )

        task = asyncio.create_task(resync(), name="jarvis-interaction-mode-resync")
        self._tasks.append(task)
        task.add_done_callback(lambda done: self._tasks.remove(done) if done in self._tasks else None)

    def _source_unknown(self, reason: str) -> None:
        self._source_generation += 1
        self._source_complete = False
        self._update_analysis_source()
        self._replan()
        if self._source_refresh is not None and not self._source_refresh.done():
            self._source_refresh.cancel()
        if self._running and self._stream_connected and len(self._source_queries) < 8:
            self._source_refresh = asyncio.create_task(self._refresh_source(self._source_generation), name="jarvis-speech-source")
            self._source_queries.add(self._source_refresh)
            self._source_refresh.add_done_callback(self._source_queries.discard)

    async def _refresh_source(self, generation: int) -> None:
        query = getattr(self.core, "speech_context", None)
        if not callable(query):
            return
        try:
            payload = await asyncio.wait_for(query(self.conversation_id), self.output_timeout_s)
            if self._running and self._stream_connected and generation == self._source_generation:
                self.update_speech_context(payload)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if generation != self._source_generation or not self._running:
                return
            self._source_complete = False
            self._replan()
            self._trace(SPEECH_DECIDED, "Speech source unavailable", level="warning",
                        data={"conversation_id": self.conversation_id, "reason": "source_query_failed", "exception_type": type(exc).__name__})

    def _eligibility(self, request: SpeechRequest) -> tuple[SpeechCandidateStatus, str]:
        """Dire si une parole est prononçable maintenant, ou pourquoi elle ne l'est pas.

        Formulation d'une intention passée (Décision 48, 28/09/2026, amende la
        traduction de la décision utilisateur du 19/09 ; à confirmer par
        l'Humain, HV-VOICE-STALE-04) : *un résultat peut rester vrai
        indéfiniment sans que la phrase préparée pour l'annoncer reste
        prononçable indéfiniment.*

        - progression / accusé : leur vérité était un instant, passé —
          `superseded` / `stale_source` ;
        - résultat, erreur, question non encore tentés : **retenus**
          (`deferred` / `held_for_brain`, non éligibles). Core les remet au
          cerveau (`brain.presentation.handed`) qui les redit — par une nouvelle
          parole de l'intention courante — ou non ; le verdict de Core les solde
          `revalidated_as` / `not_revalidated` (`_apply_verdicts`). Une parole
          est soit prononçable, soit remise au cerveau, jamais les deux : une
          chaîne remise par Core est retenue même si la bouche ne la tenait pas
          encore pour passée. Filet : sans verdict après `held_for_brain_max_s`,
          `expired` / `held_for_brain_timeout`.

        Une parole déjà tentée n'est jamais retenue : sur Live, ce qui est
        ajouté ne se rappelle pas, et la retenue se fait toujours avant
        `speak_reserved`. Aucune règle d'ancienneté ne juge le contenu : seul le
        cerveau le fait.
        """
        if request.is_expired(self.clock.now()):
            return SpeechCandidateStatus.EXPIRED, "ttl"
        if (is_progress_work_id(getattr(request, "work_id", None)) and self._answer_created_at is not None
                and request.id not in self._attempted_ids
                and request.created_at <= self._answer_created_at):
            # Un point d'étape (Slice 06, F5) décrit un instant : dès qu'une réponse ou une erreur est demandée à la
            # parole après lui, il est dépassé et ne se dit jamais (aucun point d'étape après la réponse).
            return SpeechCandidateStatus.SUPERSEDED, "answered"
        candidate = self._candidates.get(request.id)
        if candidate is not None and candidate.chunk.chain_id in self._blocked_chains:
            return SpeechCandidateStatus.SUPERSEDED, "interrupted_chain"
        if request.correlation_id and request.correlation_id in self._abandoned_correlations:
            # Tour abandonné pendant la réflexion : même une parole déjà rédigée
            # ne répond plus à ce que l'utilisateur vient de dire.
            return SpeechCandidateStatus.SUPERSEDED, "turn_abandoned"
        if request.source is None:
            return SpeechCandidateStatus.DEFERRED, "unknown_source"
        if not self._source_complete or self._current_source is None:
            return SpeechCandidateStatus.DEFERRED, "source_state_unknown"
        if any(dependency in self._invalidated_dependencies for dependency in request.source.dependencies):
            return SpeechCandidateStatus.SUPERSEDED, "dependency_revoked"
        if (request.source.intent_id, request.source.intent_epoch) != (self._current_source.intent_id, self._current_source.intent_epoch):
            if isinstance(request, ConversationCandidate):
                if request.source.intent_epoch > self._intent_watermark:
                    return SpeechCandidateStatus.DEFERRED, "source_state_unknown"
                return SpeechCandidateStatus.SUPERSEDED, "stale_source"
            if request.kind in TRANSIENT_KINDS:
                # Une progression ou un accusé décrivent un instant. L'instant
                # est passé : leur vérité s'est évaporée toute seule.
                return SpeechCandidateStatus.SUPERSEDED, "stale_source"
            if request.source.intent_epoch > self._intent_watermark:
                # Intention plus récente que ce que la surface connaît : elle
                # arrive, elle sera replanifiée. Ce n'est pas du passé.
                return SpeechCandidateStatus.DEFERRED, "source_state_unknown"
            if self._chain_in_delivery(candidate):
                # La réponse a commencé d'être dite : sa fin n'est pas une
                # formulation à rejuger, on ne coupe pas une phrase en deux.
                return self._speakable(request, "chain_in_delivery")
            return self._hold(request)
        if (candidate is not None and candidate.chunk.chain_id in self._handed_chains
                and request.kind not in TRANSIENT_KINDS and not self._chain_in_delivery(candidate)):
            return self._hold(request)
        return self._speakable(request, "current_intent")

    def _speakable(self, request: SpeechRequest, reason: str) -> tuple[SpeechCandidateStatus, str]:
        if self._floor is not None:
            # L'utilisateur a pris la parole (Slice 05) : rien de ce qui était
            # prononçable ne démarre avant la décision d'adressage de son tour —
            # une réponse directe à un tour antérieur non plus. Celle du nouveau
            # tour est servie après le dégel (`request_conversation`).
            return SpeechCandidateStatus.DEFERRED, FLOOR_TAKEN_REASON
        if isinstance(request, ConversationCandidate):
            available = callable(getattr(self.session, "request_conversation", None)) and callable(getattr(self.session, "invalidate_unstarted_output", None))
            return (SpeechCandidateStatus.ELIGIBLE, reason) if available else (SpeechCandidateStatus.DEFERRED, "output_admission_unavailable")
        if not callable(getattr(self.session, "speak_reserved", None)) or not callable(getattr(self.session, "invalidate_unstarted_output", None)):
            return SpeechCandidateStatus.DEFERRED, "output_admission_unavailable"
        return SpeechCandidateStatus.ELIGIBLE, reason

    def _chain_in_delivery(self, candidate: _Candidate | None) -> bool:
        """Un morceau de cette chaîne a déjà été tenté (la réponse est en cours de restitution)."""
        return candidate is not None and self._chain_next.get(candidate.chunk.chain_id, 0) > 0

    def _hold(self, request: SpeechRequest) -> tuple[SpeechCandidateStatus, str]:
        """Retenir une formulation pour le cerveau, sous le filet `held_for_brain_max_s`."""
        if request.id in self._attempted_ids or request.id not in self._candidates:
            # Déjà dispatchée, ou pas encore un candidat (demande entière évaluée à
            # l'arrivée, avant découpe) : rien à armer.
            return SpeechCandidateStatus.DEFERRED, HELD_FOR_BRAIN
        now = self._loop_time()
        since = self._held_since.setdefault(request.id, now)
        if now - since >= self.held_for_brain_max_s:
            return SpeechCandidateStatus.EXPIRED, "held_for_brain_timeout"
        if request.id not in self._hold_deadlines:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = None  # appel hors boucle (sonde synchrone) : le prochain replan tranchera
            if loop is not None:
                # Petite marge : `call_at` peut partir à la résolution d'horloge près.
                self._hold_deadlines[request.id] = loop.call_at(
                    since + self.held_for_brain_max_s + 0.05, self._on_hold_deadline, request.id)
        return SpeechCandidateStatus.DEFERRED, HELD_FOR_BRAIN

    def _on_hold_deadline(self, speech_id: str) -> None:
        self._hold_deadlines.pop(speech_id, None)
        if self._stopping:
            return
        self._replan()
        self._wakeup.set()

    def _loop_time(self) -> float:
        try:
            return asyncio.get_running_loop().time()
        except RuntimeError:
            return self._monotonic()

    def _forget_hold(self, speech_id: str) -> None:
        handle = self._hold_deadlines.pop(speech_id, None)
        if handle is not None:
            handle.cancel()
        self._held_since.pop(speech_id, None)

    def _note_handed(self, payload: dict) -> None:
        """Core remet ces formulations au cerveau : elles ne sont plus prononçables."""
        ids = payload.get("speech_ids")
        if not isinstance(ids, list):
            self._trace(SPEECH_IGNORED, "Invalid hand-over", level="warning",
                        data={"conversation_id": self.conversation_id, "reason": "invalid_hand_over"})
            return
        for item in ids[:64]:
            if isinstance(item, str) and 0 < len(item) <= 256:
                self._handed_chains[item] = None
                self._handed_chains.move_to_end(item)
        while len(self._handed_chains) > 256:
            self._handed_chains.popitem(last=False)
        self._replan()

    def _apply_verdicts(self, payload: dict) -> None:
        """Appliquer le verdict du cerveau, par `speech_id` (chaîne Core).

        `revalidated_as` : l'ancienne formulation ne démarrera jamais, sa
        réémission est une nouvelle parole de l'intention courante. `not_revalidated` :
        elle est soldée, tracée avec son texte (`voice.speech.abandoned`). Rien
        n'est retiré d'une parole déjà tentée : le verdict est alors ignoré, et
        c'est dit (`voice.speech.verdict_ignored`).
        """
        verdicts = payload.get("verdicts")
        if not isinstance(verdicts, list):
            self._trace(SPEECH_IGNORED, "Invalid presentation verdict", level="warning",
                        data={"conversation_id": self.conversation_id, "reason": "invalid_verdict"})
            return
        for item in verdicts[:64]:
            speech_id = item.get("speech_id") if isinstance(item, dict) else None
            verdict = item.get("verdict") if isinstance(item, dict) else None
            new_id = item.get("revalidated_as") if isinstance(item, dict) else None
            if (not isinstance(speech_id, str) or not 0 < len(speech_id) <= 256
                    or verdict not in (VERDICT_REVALIDATED, VERDICT_NOT_REVALIDATED)
                    or (verdict == VERDICT_REVALIDATED and (not isinstance(new_id, str) or not 0 < len(new_id) <= 256))):
                self._trace(SPEECH_IGNORED, "Invalid presentation verdict", level="warning",
                            data={"conversation_id": self.conversation_id, "speech_id": speech_id if isinstance(speech_id, str) else None,
                                  "reason": "invalid_verdict"})
                continue
            self._handed_chains.pop(speech_id, None)
            chain = [(key, value) for key, value in self._candidates.items() if value.chunk.chain_id == speech_id]
            live = {queued.id: queued for queued in tuple(self._pending) + tuple(self._deferred.values())
                    if isinstance(queued, SpeechRequest)}
            started = any(key in self._attempted_ids for key, _ in chain)
            targets = [] if started else [live[key] for key, _ in chain if key in live]
            if not targets:
                reason = ("already_attempted" if any(key in self._attempted_ids for key, _ in chain)
                          else "retired" if chain else "unknown_speech")
                self._trace(SPEECH_VERDICT_IGNORED, "Presentation verdict with nothing to retire",
                            data={"conversation_id": self.conversation_id, "speech_id": speech_id,
                                  "verdict": verdict, "reason": reason, "cause": item.get("reason")})
                continue
            for request in targets:
                if verdict == VERDICT_REVALIDATED:
                    self._revalidated_as[request.id] = new_id
                self._defer(request, SpeechCandidateStatus.SUPERSEDED, verdict)
        self._replan()

    def _decision(self, request: SpeechRequest, status: SpeechCandidateStatus, reason: str) -> None:
        if isinstance(request, ConversationCandidate):
            self._trace("voice.conversation.presentation", "Direct conversation presentation", data={**self._fields(request), "status": status.value, "reason": reason})
            return
        candidate = self._candidates.get(request.id)
        if candidate is None or (candidate.status is status and candidate.reason == reason):
            return
        candidate.status, candidate.reason = status, reason
        terminal_channel = {SpeechCandidateStatus.EXPIRED: SPEECH_EXPIRED, SpeechCandidateStatus.SUPERSEDED: SPEECH_SUPERSEDED}.get(status)
        revalidated_as = self._revalidated_as.pop(request.id, None) if terminal_channel is not None else None
        if status not in (SpeechCandidateStatus.DEFERRED, SpeechCandidateStatus.ELIGIBLE, SpeechCandidateStatus.SELECTED):
            # Soldée ou tentée : le filet de la retenue n'a plus d'objet. Un
            # passage par `source_state_unknown` ne relance pas son délai.
            self._forget_hold(request.id)
        if terminal_channel is not None:
            closed = _T.MOUTH_SPEECH_EXPIRED if status is SpeechCandidateStatus.EXPIRED else _T.MOUTH_SPEECH_SUPERSEDED
            self._trace(terminal_channel, "Speech presentation retired", data={
                **self._fields(request), "reason": reason,
                **({"revalidated_as": revalidated_as} if revalidated_as else {}),
                **self._mouth_event(closed, request, terminal_channel, reason=reason, revalidated_as=revalidated_as)})
        if (status is SpeechCandidateStatus.DEFERRED and request.kind is SpeechKind.ERROR
                and reason != FLOOR_TAKEN_REASON):
            # Le gel d'un barge-in est borné et tracé à part (`voice.floor_taken`) :
            # ce n'est pas une intention périmée.
            # Une panne muette est le pire des cas : on ne sait pas qu'on ne sait
            # pas. Le 16/09/2026 à 07:38:57, la parole d'erreur du handover est
            # restée ici, `deferred`/`stale_source`, et personne n'a rien
            # entendu. Depuis la Décision de l'utilisateur du 19/09/2026, une
            # intention passée ne diffère plus rien ; ce qui reste différé l'est
            # pour une source inconnue ou une admission absente, donc pour un
            # temps borné — mais cela ne doit toujours pas passer pour un
            # silence normal.
            self._trace(SPEECH_ERROR_WITHHELD, "Erreur non prononcée : son intention n'est plus courante",
                        level="warning", data={**self._fields(request), "reason": reason,
                                               "outcome_id": request.outcome_id})
        if terminal_channel is not None and revalidated_as is None:
            # Réémise : son contenu est redit par la nouvelle parole, rien n'est soldé.
            self._settle_unspoken(request, status.value, reason)
        held_ref = (self._mouth_event(_T.MOUTH_SPEECH_HELD, request, SPEECH_DECIDED, reason=reason)
                    if status is SpeechCandidateStatus.DEFERRED and reason == HELD_FOR_BRAIN else {})
        self._trace(SPEECH_DECIDED, "Speech presentation decision", data={**self._fields(request), **held_ref,
            "status": status.value, "reason": reason, "outcome_id": request.outcome_id,
            "intent_id": request.source.intent_id if request.source else None,
            "intent_epoch": request.source.intent_epoch if request.source else None,
            "chunk": candidate.chunk.to_payload(),
            "age_ms": max(0, int((self.clock.now() - request.created_at).total_seconds() * 1000))})

    def _settle_unspoken(self, request: SpeechRequest, status: str, reason: str) -> None:
        """Solder à voix haute une parole durable qui meurt sans avoir été tentée.

        C'est un solde, pas un incident de file : il est dit une fois, en clair,
        avec le texte qui n'a pas été prononcé et la raison de son retrait.
        « Une réponse complète jetée mérite au minimum le même traitement que la
        parole d'erreur » (retour du 19/09/2026) — sans quoi cela « passe pour
        un silence normal ». Une progression ou un accusé ne sont pas soldés :
        leur vérité s'évapore d'elle-même, et le dire à chaque tour noierait le
        signal.
        """

        if request.kind in TRANSIENT_KINDS or request.id in self._attempted_ids:
            return
        self._trace(SPEECH_ABANDONED, "Réponse du cerveau soldée sans avoir été dite",
                    level="warning", data={**self._fields(request), "reason": reason, "status": status,
                                           "outcome_id": request.outcome_id, "text": public_text(request.text)})

    def _retain_candidate(self, candidate: _Candidate) -> bool:
        while len(self._candidates) >= 256:
            disposable = next((key for key, value in self._candidates.items()
                if value.status in {SpeechCandidateStatus.SUPERSEDED, SpeechCandidateStatus.EXPIRED,
                                    SpeechCandidateStatus.COMPLETED, SpeechCandidateStatus.INTERRUPTED,
                                    SpeechCandidateStatus.UNCONFIRMED}), None)
            if disposable is None:
                return False
            del self._candidates[disposable]
        self._candidates[candidate.request.id] = candidate
        return True

    def _defer(self, request: SpeechRequest, status: SpeechCandidateStatus, reason: str) -> None:
        if request in self._pending:
            self._pending.remove(request)
        self._queued_at.pop(request.id, None)
        self._deferred.pop(request.id, None)
        if isinstance(request, ConversationCandidate):
            self._decision(request, status, reason)
            return  # Direct input is never silently replayed after freshness loss.
        if status is SpeechCandidateStatus.DEFERRED:
            if len(self._deferred) >= 64:
                status, reason = SpeechCandidateStatus.SUPERSEDED, "deferred_capacity"
            else:
                self._deferred[request.id] = request
        self._decision(request, status, reason)

    def _on_current_intent(self, request: SpeechRequest) -> bool:
        source, current = request.source, self._current_source
        return (source is not None and current is not None
                and (source.intent_id, source.intent_epoch) == (current.intent_id, current.intent_epoch))

    def _may_supersede(self, newer: SpeechRequest, older: SpeechRequest) -> bool:
        """Qui a autorité pour remplacer qui, maintenant que le passé parle encore.

        Même origine exacte : la règle d'origine, inchangée. Origines
        différentes : seule une parole de l'intention **courante** remplace une
        formulation d'une intention passée (retenue pour le cerveau, Décision
        48) occupant le même emplacement — jamais l'inverse. Sans cette
        dissymétrie, un vieux résultat arrivé en retard effacerait le travail
        courant (`_enqueue`, « a late old result cannot remove current work »).
        """

        if not isinstance(newer, SpeechRequest) or not isinstance(older, SpeechRequest) or newer.id == older.id:
            return False
        if newer.source == older.source:
            return newer.supersedes(older)
        if not (self._on_current_intent(newer) and not self._on_current_intent(older)):
            return False
        # Entre deux origines, l'autorité vient de l'intention, pas de l'heure
        # de rédaction : une réponse reportée arrive forcément « après » celle
        # de l'intention courante, et `supersedes` la ferait gagner sur sa seule
        # date. La même clé de supersession désigne le même emplacement de
        # parole : l'intention courante l'occupe.
        return (newer.supersedes(older)
                or (newer.supersedes_key is not None and newer.supersedes_key == older.supersedes_key)
                or (newer.work_id is not None and newer.work_id == older.work_id))

    def _replan(self) -> None:
        for request in tuple(self._pending):
            status, reason = self._eligibility(request)
            if isinstance(request, ConversationCandidate) and reason in ("source_state_unknown", FLOOR_TAKEN_REASON):
                # Existing subscription barrier (or the floor's release) will replan this bounded
                # candidate: a direct reply is paused by the freeze, never dropped by it.
                continue
            if status is not SpeechCandidateStatus.ELIGIBLE:
                self._defer(request, status, reason)
        for request in tuple(self._deferred.values()):
            if request.id in self._attempted_ids:
                continue  # Re-expression requires a new Core request/chain identity.
            status, reason = self._eligibility(request)
            if status is SpeechCandidateStatus.ELIGIBLE and len(self._pending) < 64:
                others = [queued for queued in self._pending if isinstance(queued, SpeechRequest)
                          and self._candidates[queued.id].chunk.chain_id != self._candidates[request.id].chunk.chain_id]
                if any(self._may_supersede(queued, request) for queued in others):
                    self._defer(request, SpeechCandidateStatus.SUPERSEDED, "superseded_on_arrival")
                    continue
                for queued in others:
                    if self._may_supersede(request, queued):
                        self._defer(queued, SpeechCandidateStatus.SUPERSEDED, "superseded")
                active = self._active
                if active is not None and isinstance(active.request, SpeechRequest) and self._may_supersede(request, active.request):
                    self._invalidate_presentation(active, "superseded")
                    self._cut_superseded(active)
                self._deferred.pop(request.id, None)
                self._pending.append(request)
                self._decision(request, status, reason)
                self._note_queued(request)
            elif status is not SpeechCandidateStatus.ELIGIBLE:
                self._defer(request, status, reason)
        active = self._active
        if active is not None:
            status, reason = self._eligibility(active.request)
            # Une parole déjà dispatchée n'est jamais retenue pour le cerveau :
            # sur Live, ce qui est ajouté ne se rappelle pas (Décision 48). Le
            # gel d'un barge-in non plus : la coupure elle-même la traite.
            if status is not SpeechCandidateStatus.ELIGIBLE and reason not in (HELD_FOR_BRAIN, FLOOR_TAKEN_REASON):
                self._invalidate_presentation(active, reason)
        if any(self._eligibility(request)[0] is SpeechCandidateStatus.ELIGIBLE for request in self._pending):
            self._invalidate_reflex("useful_content_ready")
            self._wakeup.set()

    def _cut_superseded(self, active: _ActiveSpeech) -> None:
        """Une parole déjà commencée est remplacée par une plus récente du même emplacement : on la COUPE (la séquence du barge-in) au lieu de
        la laisser finir et de se contredire (17:54:01 : le SPEAK « la demande attend dans le dock » fini 44 s après que Speech l'avait
        remplacé par « aucune demande »). Elle n'est jamais remise en retenue."""

        interrupt = self.interrupt_output
        if interrupt is None or active.interrupted or active.done.is_set():
            return
        parsed = parse_publication_work_id(active.request.work_id) if isinstance(active.request, SpeechRequest) else None
        if parsed is not None:
            self._cancelled_announcements.add(parsed[1])
        self._trace("voice.speech.superseded_cut", "A started announcement was superseded: cut, not finished", data={
            "conversation_id": self.conversation_id, "speech_id": active.request.id, "output_id": active.output_id})

        async def cut() -> None:
            floor_before = self._floor
            try:
                cut_done = bool(await interrupt("superseded"))
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - captured: the superseded speech then simply ends
                self._trace(SPEECH_EVENT_INTERRUPT_FAILED, "Coupure d'une parole remplacée impossible", level="error", data={
                    "code": "superseded_cut_failed", "exception_type": type(exc).__name__, "error": str(exc)[:300]})
                return
            if cut_done and self._floor is not None and self._floor is not floor_before:
                self._release_floor("superseded")  # personne n'a pris la parole : la file reprend aussitôt avec la parole qui remplace

        task = asyncio.create_task(cut(), name="jarvis-speech-superseded-cut")
        self._presentation_cancels.add(task)
        task.add_done_callback(self._presentation_cancels.discard)

    def _invalidate_presentation(self, active: _ActiveSpeech, reason: str) -> None:
        if active.output_id in self._presentation_cancelled or active.admission is None or not active.admission.invalidate():
            return  # An attempted native write is no longer proven unplayed.
        self._presentation_cancelled.add(active.output_id)
        self._decision(active.request, SpeechCandidateStatus.DEFERRED, reason)
        task = asyncio.create_task(self._cancel_presentation(active.output_id), name="jarvis-speech-cancel")
        self._presentation_cancels.add(task)
        task.add_done_callback(self._presentation_cancels.discard)

    async def _cancel_presentation(self, output_id: str) -> None:
        try:
            await asyncio.wait_for(self.session.invalidate_unstarted_output(output_id), self.output_timeout_s)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._trace(SPEAK_FAILED, "Speech cancellation failed", level="warning",
                data={"output_id": output_id, "reason": "presentation_cancel_failed", "exception_type": type(exc).__name__})

    def _expire_presentation(self, active: _ActiveSpeech) -> None:
        self._presentation_expiries.pop(active.output_id, None)
        self._invalidate_presentation(active, "ttl")

    def greet(self, text: str, *, ttl_s: float = GREETING_TTL_S) -> None:
        """Dire l'accueil de la séance (`jarvis/domain/voice_greeting.py`).

        Une parole sans `source` est différée pour toujours (`_eligibility`) :
        l'accueil porte donc l'intention courante de Core, comme la
        clarification. Elle arrive par le flux juste après `start()` ; tant
        qu'elle manque, l'accueil attend, au plus `ttl_s`. C'est un accusé
        (`ACK`, transitoire) : si l'utilisateur enchaîne sur une demande, la
        nouvelle intention le périme au lieu de le faire dire par-dessus.
        """

        if self._stopping:
            return
        self._greeting = (text, self.clock.now() + timedelta(seconds=ttl_s))
        self._flush_greeting()

    def _flush_greeting(self) -> None:
        if self._greeting is None or self._stopping:
            return
        text, deadline = self._greeting
        if self.clock.now() >= deadline:
            self._greeting = None
            self._trace(SPEECH_GREETING_DROPPED, "Accueil non dit : aucune intention courante de Core à temps",
                        level="warning", data={"conversation_id": self.conversation_id,
                                               "source_complete": self._source_complete})
            return
        source = self._current_source
        if source is None or not self._source_complete:
            return
        self._greeting = None
        self.enqueue_controller_speech(SpeechRequest(
            conversation_id=self.conversation_id,
            text=text,
            kind=SpeechKind.ACK,
            correlation_id=source.correlation_id,
            provenance=SpeechProvenance.SYSTEM_NOTIFICATION,
            source=source,
            expires_at=deadline,
        ))

    def announce_missed_result(self, payload: dict, *, ttl_s: float = MISSED_RESULT_TTL_S) -> bool:
        """Dire le compte rendu d'une tâche terminée pendant que la voix était au repos.

        `payload` est la demande de parole telle que Core l'a publiée (`brain.speech.requested`)
        alors que personne n'écoutait. Même identité (`id`) : Core la voit dite, pas remise au
        cerveau pour une seconde annonce. Elle prend l'intention courante de la séance qui vient
        de s'ouvrir — une parole sans source reste différée pour toujours (`_eligibility`) — et,
        comme le texte est un résultat durable, elle ne périme pas d'elle-même : seule une
        nouvelle intention (l'utilisateur enchaîne) la remet au cerveau, comme tout résultat.
        Rend True si la demande est retenue.
        """

        if self._stopping:
            return False
        request = self._read_request(payload)
        if request is None or request.conversation_id != self.conversation_id:
            return False
        self._missed_results.append((request, self.clock.now() + timedelta(seconds=ttl_s)))
        self._flush_missed_results()
        return True

    def _flush_missed_results(self) -> None:
        if not self._missed_results or self._stopping:
            return
        source = self._current_source
        ready = source is not None and self._source_complete
        waiting: list[tuple[SpeechRequest, datetime]] = []
        for request, deadline in self._missed_results:
            if self.clock.now() >= deadline:
                self._trace(SPEECH_MISSED_RESULT_DROPPED,
                            "Compte rendu de fin de tâche non dit : aucune intention courante de Core à temps",
                            level="warning", data={"conversation_id": self.conversation_id, "speech_id": request.id,
                                                   "source_complete": self._source_complete})
            elif not ready:
                waiting.append((request, deadline))
            else:
                self.enqueue_controller_speech(replace(
                    request, source=source, correlation_id=source.correlation_id,  # type: ignore[union-attr]
                    expires_at=None))
        self._missed_results = waiting

    def enqueue_controller_speech(self, request: SpeechRequest) -> None:
        """Present a source-bound controller notice through normal admission."""
        self._enqueue(request)
        self._wakeup.set()

    def _enqueue(self, request: SpeechRequest) -> None:
        if self._stopping:
            return
        if request.id in self._seen_speech_ids or request.conversation_id != self.conversation_id:
            self._trace(SPEECH_IGNORED, "Speech request ignored", data={**self._fields(request), "reason": "duplicate_speech_id" if request.id in self._seen_speech_ids else "other_conversation"})
            return
        if len(self._seen_speech_ids) >= 4096:
            self._trace(SPEECH_IGNORED, "Speech identity capacity reached", data={**self._fields(request), "reason": "session_capacity"})
            return
        self._seen_speech_ids.add(request.id)
        if (request.kind in (SpeechKind.RESULT, SpeechKind.ERROR, SpeechKind.QUESTION)
                and not is_progress_work_id(request.work_id)
                and (self._answer_created_at is None or request.created_at > self._answer_created_at)):
            self._answer_created_at = request.created_at
        if is_opening_work_id(request.work_id):
            self._opened_by_voice = True
        # Contrat du mode présentation (Slice 07), avant toute mise en file et
        # **après** la déduplication : c'est ici que « montre-moi le bilan » se
        # termine sans qu'un mot soit prononcé, et une retransmission du flux
        # Core ne doit pas compter deux fois la même parole retenue. Inerte
        # hors PRESENTATION ; une erreur ou une demande de clarification n'y
        # sont jamais retenues (`safety_speech_kinds`, dans la matrice).
        if not self.presentation.admit(correlation_id=request.correlation_id, kind=request.kind,
                                       fields=self._fields(request)).admitted:
            # Slice 10 (P6) : la parole demandée par le cerveau se solde dans la
            # ligne de temps — `brain.speech.requested` → `superseded` — au lieu
            # de rester une demande orpheline. Diagnostique, avec le texte
            # retenu (règle des fermetures jamais tentées). Pas de `trace_ref` :
            # la ligne `voice.presentation.speech_withheld` est posée par la porte et
            # ne porte pas l'identifiant de l'événement.
            self._mouth_event(_T.MOUTH_SPEECH_SUPERSEDED, request, None, reason="presentation_withheld")
            return
        try:
            spans = request.chunks or semantic_text_spans(request.text)
        except ValueError:
            self._trace(SPEECH_DECIDED, "Speech presentation deferred", data={**self._fields(request), "status": "deferred", "reason": "semantic_chunk_limit", "outcome_id": request.outcome_id})
            return
        if len(spans) > 1 and self._without_output_final:
            # Une chaîne de paragraphes suppose qu'on puisse constater la fin
            # du précédent. Sans elle, chaque maillon finit « interrompu », la
            # chaîne est bloquée, et seul le premier paragraphe d'un résultat
            # était dit — le reste partait en `interrupted_chain`. La surface
            # découpe elle-même le texte en ajouts bornés : on la laisse faire.
            # Gardée après la fin locale (Slice 02) : enchaîner les maillons
            # mettrait la grâce de quiescence en silence entre chaque
            # paragraphe, sans rien gagner — la surface découpe déjà.
            # Fusion bornée par `MAX_SPEECH_CHUNK_TEXT`, qui est aussi la borne
            # du texte annoncé au ledger (`register_speech`).
            spans = single_output_spans(tuple(spans))
        if len(self._seen_speech_ids) + len(spans) > 4096:
            return
        # Replacement needs eligible authority (`_may_supersede`); a late old result cannot remove current work.
        incoming_status, incoming_reason = self._eligibility(request)
        existing = tuple(item for item in self._pending if isinstance(item, SpeechRequest)) + tuple(self._deferred.values())
        # Une formulation passée qui arrive alors que l'intention courante occupe
        # déjà son emplacement (même clé, même travail) en est l'ancienne
        # version : remplacée à l'arrivée, pas retenue (Décision 48).
        replaceable = (incoming_status is SpeechCandidateStatus.ELIGIBLE
                       or (incoming_status is SpeechCandidateStatus.DEFERRED and incoming_reason == HELD_FOR_BRAIN))
        if replaceable and any(self._may_supersede(queued, request) for queued in existing):
            self._trace(SPEECH_SUPERSEDED, "Speech superseded on arrival", data={
                **self._fields(request), "reason": "superseded_on_arrival",
                **self._mouth_event(_T.MOUTH_SPEECH_SUPERSEDED, request, SPEECH_SUPERSEDED, reason="superseded_on_arrival")})
            self._settle_unspoken(request, SpeechCandidateStatus.SUPERSEDED.value, "superseded_on_arrival")
            return
        for queued in existing:
            if incoming_status is SpeechCandidateStatus.ELIGIBLE and self._may_supersede(request, queued):
                self._defer(queued, SpeechCandidateStatus.SUPERSEDED, "superseded")
        active = self._active
        if incoming_status is SpeechCandidateStatus.ELIGIBLE and active is not None and isinstance(active.request, SpeechRequest) and self._may_supersede(request, active.request):
            self._invalidate_presentation(active, "superseded")
            self._cut_superseded(active)
        self._chain_next[request.id] = 0
        # Identité de chaque morceau partagée avec Core (`presentation_chunk_ids`),
        # qui lit la preuve de dispatch par ces identifiants.
        chunk_ids = presentation_chunk_ids(request.id, tuple(spans))
        for index, span in enumerate(spans):
            identifier = chunk_ids[index]
            self._seen_speech_ids.add(identifier)
            child = replace(request, id=identifier, text=request.text[span.start:span.end], chunks=())
            candidate = _Candidate(child, SpeechCandidateStatus.DEFERRED, "received", SpeechChunk(request.id, index, len(spans), span))
            if not self._retain_candidate(candidate):
                self._trace(SPEECH_IGNORED, "Speech candidate capacity reached", data={**self._fields(child), "reason": "candidate_capacity"})
                break
            status, reason = self._eligibility(child)
            if status is SpeechCandidateStatus.ELIGIBLE and len(self._pending) < 64:
                self._pending.append(child)
                self._decision(child, status, reason)
                self._note_queued(child)
                self._latency.mark(LATENCY_FIRST_BRAIN_AUDIO, child.id)
            else:
                self._defer(child, status if status is not SpeechCandidateStatus.ELIGIBLE else SpeechCandidateStatus.DEFERRED,
                            reason if status is not SpeechCandidateStatus.ELIGIBLE else "queue_capacity")
        self._replan()

    def _drop_transient(self, *, reason: str) -> None:
        """Jeter la parole transitoire que l'évènement courant rend caduque."""

        for queued in tuple(self._pending) + tuple(self._deferred.values()):
            if isinstance(queued, ConversationCandidate) or queued.kind in TRANSIENT_KINDS:
                self._defer(queued, SpeechCandidateStatus.SUPERSEDED, reason)

    def _expire_all(self, *, reason: str) -> None:
        for queued in tuple(self._pending):
            self._decision(queued, SpeechCandidateStatus.EXPIRED, reason)
        self._pending.clear()

    def _pop_next(self) -> SpeechRequest | None:
        self._replan()
        eligible = [request for request in self._pending
                    if (isinstance(request, ConversationCandidate) and self._eligibility(request)[0] is SpeechCandidateStatus.ELIGIBLE)
                    or (isinstance(request, SpeechRequest) and self._candidates[request.id].chunk.index == self._chain_next.get(self._candidates[request.id].chunk.chain_id))]
        if not eligible or self._user_speaking:
            return None
        direct = [item for item in eligible if isinstance(item, ConversationCandidate)]
        chosen = direct[-1] if direct else self._select(eligible)
        self._pending.remove(chosen)
        self._decision(chosen, SpeechCandidateStatus.SELECTED, "current_intent_then_priority")
        return chosen

    def _select(self, eligible: list[SpeechRequest]) -> SpeechRequest:
        """Intention courante d'abord, puis priorité, puis date de création.

        Décision du 28/09/2026 : toute parole de l'intention courante passe
        avant toute parole d'une intention antérieure, quelle que soit sa date.
        La priorité ne départage qu'à l'intérieur d'une même intention : une
        erreur ou une parole urgente gardent leur rang dans l'intention
        courante. `SpeechRequest.ordering_key` (priorité puis FIFO) ne suffit
        pas : à priorité égale il servait la réponse ancienne avant la fraîche
        — le « tour de retard ». Une formulation passée est d'ailleurs retenue
        (`held_for_brain`) avant d'arriver ici ; la clé reste juste si une
        parole passée restait en file le temps d'un replan.

        Exception : une chaîne **déjà en cours de restitution** (un morceau
        tenté, `_chain_in_delivery`) finit d'abord, avant même l'intention
        courante et quelle que soit la priorité — on ne coupe pas une phrase en
        deux (A1, B', A2). Le cas où l'utilisateur prend la parole pendant cette
        chaîne est celui du barge-in (Slice 05), pas de la sélection.
        """
        def rank(item: SpeechRequest) -> int:
            if self._chain_in_delivery(self._candidates.get(item.id)):
                return 0
            return 1 if self._on_current_intent(item) else 2

        return min(eligible, key=lambda item: (rank(item), *item.ordering_key))

    # -- livraison ----------------------------------------------------------

    async def _deliver_pending(self) -> None:
        """Boucle de livraison : seule voie d'accès à `speak()`."""

        while True:
            await self._wait_for_work()
            while self._pending:
                # Attendre le silence **avant** de choisir : une attente longue
                # peut voir arriver un résultat qui périme la progression qu'on
                # aurait sinon déjà retirée de la file.
                await self._wait_until_silent()
                if await self._hold_for_person():
                    continue
                request = self._pop_next()
                if request is None:
                    break
                await self._speak(request)
            await self._maybe_speak_reflex()

    # -- Slice 13 : l'annonce retenue pendant que la personne parle --------------------------------------------------

    HOLD_POLL_S = 0.15

    def _person_age_s(self) -> float | None:
        reader = getattr(self.session, "person_words_age_s", None)
        try:
            return reader() if callable(reader) else None
        except Exception:  # noqa: BLE001 - argued: a failing reader means no hold, the speech goes as before
            return None

    @staticmethod
    def _is_holdable(request: object) -> bool:
        """Une publication de Speech (`speak` / `verbatim`) : la seule parole qu'on retient. Erreurs, questions, prises d'acte
        d'un évènement de l'écran et accueil passent comme avant."""

        return (isinstance(request, SpeechRequest) and parse_publication_work_id(request.work_id) is not None
                and not is_progress_work_id(request.work_id))

    #: Une annonce coupée n'est remise en retenue que deux fois : une personne qui parle sans cesse ne doit pas la faire tourner.
    MAX_REHOLDS = 1

    def _rehold_interrupted(self, request: SpeechRequest, active: object) -> None:
        """Une publication de Speech coupée avant d'avoir été entendue en entier n'est jamais perdue : elle retourne à la retenue
        (notification dans la fenêtre), puis est dite quand la personne a fini. Une publication remplacée par une plus récente du
        même emplacement l'est par `_enqueue` (`supersedes_key`), jamais redite."""

        if self._stopping or not self._is_holdable(request):
            return
        # Le compte suit la PUBLICATION d'origine (son annonce), pas la demande : chaque remise en retenue crée une demande neuve, et le
        # plafond « deux fois » repartait à zéro à chaque fois (16:43-16:45 : 5 reheld en chaîne, la même annonce dite et coupée sans fin).
        parsed = parse_publication_work_id(request.work_id)
        origin = parsed[1] if parsed is not None else request.id
        count = self._reheld.get(origin, 0)
        if count >= self.MAX_REHOLDS or origin in self._cancelled_announcements:
            return
        loop_now = asyncio.get_running_loop().time()
        fresh = replace(request, id=str(uuid.uuid4()))
        self._reheld[origin] = count + 1
        while len(self._reheld) > 256:
            self._reheld.pop(next(iter(self._reheld)))
        self._reheld_at = loop_now
        self._trace("voice.speech.reheld", "Interrupted announcement goes back to the hold", data={
            "conversation_id": self.conversation_id, "speech_id": request.id, "new_speech_id": fresh.id,
            "played_ms": getattr(active, "played_ms", None), "count": count + 1})
        self._enqueue(fresh)
        self._wakeup.set()

    def withdraw_slots(self, slots: list[str]) -> int:
        """Speech a clos le sujet (publication `closed:*` dont `supersedes` nomme ces candidats) : ce qui attend encore sous leurs
        emplacements de parole (en file, retenu, remis en retenue) est retiré, jamais redit ; la parole en cours est seulement marquée
        pour ne pas être remise en retenue si elle est coupée."""

        wanted = set(slots)
        withdrawn = 0
        for queued in tuple(self._pending) + tuple(self._deferred.values()):
            if not self._is_holdable(queued) or queued.supersedes_key not in wanted:
                continue
            parsed = parse_publication_work_id(queued.work_id)
            if parsed is not None:
                self._cancelled_announcements.add(parsed[1])
            if queued in self._pending:
                self._pending.remove(queued)
                self._decision(queued, SpeechCandidateStatus.SUPERSEDED, "withdrawn_by_speech")
            else:
                self._defer(queued, SpeechCandidateStatus.SUPERSEDED, "withdrawn_by_speech")
            withdrawn += 1
        active = self._active
        if active is not None and isinstance(active.request, SpeechRequest) and active.request.supersedes_key in wanted:
            parsed = parse_publication_work_id(active.request.work_id)
            if parsed is not None:
                self._cancelled_announcements.add(parsed[1])
        if withdrawn:
            self.hold.retain_only({self._candidates[item.id].chunk.chain_id if item.id in self._candidates else item.id
                                   for item in self._pending if self._is_holdable(item)})
            self._publish_hold()
            self._trace("voice.speech.withdrawn_by_speech", "Announcements withdrawn: Speech closed the topic", data={
                "conversation_id": self.conversation_id, "withdrawn": withdrawn, "slots": len(wanted)})
        return withdrawn

    def cancel_held_by_person(self, reason: str = "rejection") -> int:
        """« C'est bon, j'ai compris » : tout ce que Maestro retient ou allait redire est abandonné, remis en retenue comprise."""

        cancelled = 0
        for queued in tuple(self._pending) + tuple(self._deferred.values()):
            if not self._is_holdable(queued):
                continue
            parsed = parse_publication_work_id(queued.work_id)
            if parsed is not None:
                self._cancelled_announcements.add(parsed[1])
            if queued in self._pending:
                self._pending.remove(queued)
                self._decision(queued, SpeechCandidateStatus.EXPIRED, "cancelled_by_person")
            else:
                self._defer(queued, SpeechCandidateStatus.SUPERSEDED, "cancelled_by_person")
            cancelled += 1
        active = self._active
        if active is not None and isinstance(active.request, SpeechRequest):
            parsed = parse_publication_work_id(active.request.work_id)
            if parsed is not None:
                self._cancelled_announcements.add(parsed[1])  # coupée par la personne : jamais remise en retenue
        had = self.hold.count
        self.hold.clear()
        self._reheld_at = None
        self._publish_hold()
        while len(self._cancelled_announcements) > 256:
            self._cancelled_announcements.pop()
        self._trace("voice.speech.hold_cancelled_by_person", "The person acknowledged or rejected: held announcements dropped", data={
            "conversation_id": self.conversation_id, "reason": reason, "cancelled": cancelled, "held": had})
        self._hold_event.set()
        return cancelled

    def release_hold(self, reason: str) -> bool:
        """La personne donne la parole (`click`, `go_ahead`) : ce qui est retenu part, la garde de parole se lève."""

        if not self.hold.release():
            return False
        give = getattr(self.session, "give_floor", None)
        if callable(give):
            give()
        self._trace("voice.speech.hold_released", "Held announcements released", data={
            "conversation_id": self.conversation_id, "reason": reason, "count": self.hold.count})
        self._hold_event.set()
        self._wakeup.set()
        return True

    def _poll_hold_request(self) -> None:
        poll = self.hold_release_poll
        if poll is None:
            return
        try:
            request_id = poll()
        except Exception:  # noqa: BLE001 - argued: the window's click is best effort, the quiet period still releases
            return
        if request_id and request_id != self._hold_handled_request:
            self._hold_handled_request = request_id
            self.release_hold("click")

    def _publish_hold(self) -> None:
        view = self.hold.view()
        marker = None if view is None else (view["hold_id"], view["count"])
        if marker == self._hold_published:
            return
        self._hold_published = marker
        if self.hold_publish is not None:
            try:
                self.hold_publish(view)
            except Exception:  # noqa: BLE001 - argued: the window is evidence, the voice never depends on it
                pass

    def _note_hold_to_voice(self, subject: str) -> None:
        """Le sujet part à la voix en contexte discret : « c'est quoi ? » reçoit une réponse. Jamais une parole."""

        append = getattr(self.session, "append_briefing", None)
        if not callable(append):
            return
        text = (f"Note discrète : vous avez quelque chose d'important à dire à la personne (sujet : {subject}). "
                "Vous le direz quand elle vous donnera la parole ; d'ici là, ne dites rien. "
                "Si elle demande ce que c'est, répondez par ce sujet en quelques mots, sans rien ajouter.")
        task = asyncio.create_task(self._append_briefing(append, text, {"conversation_id": self.conversation_id,
                                                                         "code": "hold_subject"}),
                                   name="jarvis-speech-hold-subject")
        self._briefing_tasks.add(task)
        task.add_done_callback(self._briefing_tasks.discard)

    async def _hold_for_person(self) -> bool:
        """Retenir les annonces de Speech tant que la personne parle ou vient de parler. Vrai : rien n'est dit, on réévalue."""

        pending = [item for item in self._pending]
        holdable = [item for item in pending if self._is_holdable(item)]
        if not holdable or len(holdable) != len(pending) or self.hold_after_person_s <= 0:
            self._clear_hold("nothing_held")
            return False
        age = self._person_age_s()
        if self._reheld_at is not None:
            # Une annonce coupée : la personne a pris la parole à cet instant, même sans mot transcrit encore.
            since = asyncio.get_running_loop().time() - self._reheld_at
            age = since if age is None else min(age, since)
        if self.hold.released or age is None or age >= self.hold_after_person_s:
            self._clear_hold("released" if self.hold.released else "quiet")
            return False
        keys: dict[str, SpeechRequest] = {}
        for item in holdable:
            candidate = self._candidates.get(item.id)
            keys.setdefault(candidate.chunk.chain_id if candidate is not None else item.id, item)
        self.hold.retain_only(set(keys))
        fresh = [key for key in keys if self.hold.add(key, subject_of(keys[key].text, getattr(keys[key], "subject", None)))]
        if fresh:
            self._trace("voice.speech.held", "Speech announcement held while the person speaks", data={
                "conversation_id": self.conversation_id, "count": self.hold.count,
                "person_gap_ms": None if age is None else round(age * 1000),
                "hold_after_person_ms": round(self.hold_after_person_s * 1000)})
            if self.hold.count == 1:
                self._note_hold_to_voice(self.hold.view()["subject"] or "")
        self._publish_hold()
        self._poll_hold_request()
        if self.hold.released:
            return True
        self._hold_event.clear()
        try:
            await asyncio.wait_for(self._hold_event.wait(), timeout=self.HOLD_POLL_S)
        except asyncio.TimeoutError:
            pass
        return True

    def _clear_hold(self, reason: str) -> None:
        if self.hold.count:
            self._trace("voice.speech.hold_ended", "Held announcements go to the voice", data={
                "conversation_id": self.conversation_id, "count": self.hold.count, "reason": reason})
        if self.hold.count or self.hold.released or self._hold_published is not None:
            self.hold.clear()
            self._reheld_at = None
            self._publish_hold()

    async def _wait_for_work(self) -> None:
        """Attendre une demande de parole, ou l'échéance de l'accusé en attente."""

        reflex = self._reflex
        if reflex is None or self._pending:
            await self._wakeup.wait()
        else:
            timeout = max(0.0, reflex.next_check - asyncio.get_running_loop().time())
            try:
                await asyncio.wait_for(self._wakeup.wait(), timeout=timeout)
            except asyncio.TimeoutError:
                pass
        self._wakeup.clear()

    async def _maybe_speak_reflex(self) -> None:
        """Dire l'accusé de réception s'il est dû et encore utile."""

        reflex = self._reflex
        if reflex is None:
            return
        if asyncio.get_running_loop().time() < reflex.due:
            return
        decision = self._decide_reflex(reflex)
        self._record_reflex_decision(reflex, decision, "deadline")
        if decision.action is not ReflexAction.PREAMBLE:
            if decision.reason == "work_unconfirmed":
                reflex.next_check = reflex.expires
            else:
                self._reflex = None
            return
        await self._wait_until_silent()
        if self._reflex is not reflex:
            # Retiré pendant l'attente : le cerveau a répondu, l'utilisateur a
            # repris la parole, ou un tour plus récent l'a remplacé.
            return
        decision = self._decide_reflex(reflex)
        self._record_reflex_decision(reflex, decision, "before_start")
        if decision.action is not ReflexAction.PREAMBLE:
            self._reflex = None
            return
        reflex.output_id = str(uuid.uuid4())
        reflex.admission = OutputAdmission(expires_at=reflex.expires)
        self._reflex_admissions[reflex.output_id] = reflex.admission
        self._reflex_used.add(reflex.correlation_id)
        self._live_reflex = reflex
        self._reflex_expiries[reflex.output_id] = asyncio.get_running_loop().call_at(reflex.expires, self._expire_reflex, reflex)
        try:
            output_id = await self.session.speak_reflex(transcript=reflex.transcript, avoid=reflex.avoid,
                                                       output_id=reflex.output_id, correlation_id=reflex.correlation_id)  # type: ignore[attr-defined]
        except asyncio.CancelledError:
            self._invalidate_reflex("start_cancelled")
            raise
        except Exception as exc:
            self._invalidate_reflex("start_failed")
            self._trace(
                SPEAK_FAILED,
                "La surface n'a pas pu démarrer le préambule",
                level="warning",
                data={"conversation_id": self.conversation_id, "correlation_id": reflex.correlation_id, "code": "reflex_speak_failed", "exception_type": type(exc).__name__},
            )
            return
        if self._reflex is reflex:
            self._reflex = None
        if output_id != reflex.output_id:
            self._invalidate_reflex("output_identity_mismatch")
            self._trace(SPEAK_FAILED, "Reserved reflex output identity changed", level="error",
                        data={"code": "reflex_output_identity_mismatch", "correlation_id": reflex.correlation_id})
            return
        if reflex.admission.state is OutputAdmissionState.INVALIDATED:
            return
        # Comme pour une parole du cerveau : marquer la sortie tout de suite
        # empêche un `speak()` de partir avant que le fournisseur ne confirme.
        self._live_outputs.add(str(output_id))
        self._idle.clear()
        self._trace(
            REFLEX_STARTED,
            "Preamble generation requested",
            data={"conversation_id": self.conversation_id,
                  "session_id": str(getattr(self.session, "session_id", "")) or None,
                  "correlation_id": reflex.correlation_id, "output_id": str(output_id),
                  **self._reflex_event(reflex, str(output_id))},
        )

    def _expire_reflex(self, reflex: _Reflex) -> None:
        self._reflex_expiries.pop(reflex.output_id, None)
        self._invalidate_reflex("too_late", correlation_id=reflex.correlation_id)

    async def _wait_until_silent(self) -> None:
        """Attendre que plus rien ne joue et que l'utilisateur ait fini de parler.

        Ne pas lancer une phrase par-dessus l'utilisateur : son tour à lui
        arrive, et ce qu'on dirait maintenant serait coupé par le barge-in.
        L'attente est bornée par `user_speech_hold_s`.
        """

        await self._wait_for_idle_output()
        if not self._user_speaking:
            return
        try:
            await asyncio.wait_for(self._user_quiet.wait(), timeout=self.user_speech_hold_s)
        except asyncio.TimeoutError:
            return
        await self._wait_for_idle_output()

    async def _wait_for_idle_output(self) -> None:
        """Attendre que plus aucune sortie ne joue, réflexe de surface compris.

        Une sortie ouverte dont la fin ne revient jamais — glitch fournisseur,
        websocket coupé au mauvais moment — condamnerait sinon l'ordonnanceur au
        silence définitif. Le délai ne conclut rien tout seul : il déclenche une
        relecture de la comptabilité de la session, seule à savoir si la surface
        parle encore.
        """

        while True:
            try:
                await asyncio.wait_for(self._idle.wait(), timeout=self.output_timeout_s)
                return
            except asyncio.TimeoutError:
                # `active_output_id` d'une surface sans fin de sortie ne désigne
                # que la dernière sortie *observée* : elle ne redevient jamais
                # nulle, et la prendre pour une lecture en cours condamnerait
                # cette attente à ne jamais finir.
                playing = None if self._without_output_final else getattr(self.session, "active_output_id", None)
                if playing is not None or any(
                    self._output_still_alive(output_id) for output_id in self._live_outputs
                ):
                    continue
                self._trace(
                    OUTPUT_STALLED,
                    "Sortie vocale sans fin annoncée : la file de parole est débloquée",
                    level="warning",
                    data={
                        "conversation_id": self.conversation_id,
                        "session_id": str(getattr(self.session, "session_id", "")) or None,
                        "live_outputs": sorted(self._live_outputs),
                        "code": "speech_surface_stalled",
                    },
                )
                self._live_outputs.clear()
                self._idle.set()
                return

    def request_conversation(self, *, input_item_ids: tuple[str, ...], source: SpeechSource) -> bool:
        request = VoiceConversationRequest(input_item_ids)
        if not isinstance(source, SpeechSource) or self._stopping or not self._running:
            return False
        identity = str(uuid.uuid5(uuid.NAMESPACE_URL, f"conversation:{self.conversation_id}:{source.correlation_id}"))
        if identity in self._seen_speech_ids or len(self._seen_speech_ids) >= 4096 or len(self._pending) >= 64:
            return False
        # Identité consommée **avant** la porte, comme dans `_enqueue` : une
        # réponse refusée reste une réponse déjà vue. Sans cette ligne ici, une
        # demande rejouée repassait la porte, gonflait `withheld` et écrivait
        # une seconde ligne pour une seule réponse logique.
        self._seen_speech_ids.add(identity)
        # Voie directe (SIMPLE, FRONT_BRAIN, DUPLEX) : la surface répond
        # elle-même, sans texte du cerveau. C'est une réponse parlée au tour,
        # donc jugée comme telle — sinon le mode présentation serait muet dans
        # une architecture et bavard dans l'autre pour la même phrase.
        if not self.presentation.admit(correlation_id=source.correlation_id, kind=SpeechKind.RESULT,
                                       fields={"conversation_id": self.conversation_id,
                                               "candidate_id": identity, "channel": "direct_conversation"}).admitted:
            return False
        candidate = ConversationCandidate(identity, self.conversation_id, source, request, self.clock.now() + timedelta(seconds=10))
        if self._floor is not None:
            # Conversation directe : ce tour admis EST la décision d'adressage
            # (Slice 05) ; la file est ensuite jugée par intention, comme ailleurs.
            # Seulement si la bouche connaît déjà l'intention de ce tour : sinon
            # une parole ancienne, encore « courante » pour elle, partirait la
            # première. `update_speech_context` dégèlera à son arrivée.
            if source.intent_epoch <= self._intent_watermark:
                self._release_floor("addressed", correlation_id=source.correlation_id)
            else:
                self._floor.decision, self._floor.decided_correlation_id = "addressed", source.correlation_id
        self._pending.append(candidate)
        self._decision(candidate, SpeechCandidateStatus.DEFERRED, "admitted_input")
        self._note_queued(candidate)
        self._replan()
        self._wakeup.set()
        return candidate in self._pending

    async def _speak_conversation(self, request: ConversationCandidate) -> None:
        if self._stopping or self._eligibility(request)[0] is not SpeechCandidateStatus.ELIGIBLE:
            return
        output_id = str(uuid.uuid4())
        expires = asyncio.get_running_loop().time() + max(0, (request.expires_at - self.clock.now()).total_seconds())
        token = OutputAdmission(expires_at=expires)
        active = _ActiveSpeech(request, output_id, admission=token)
        self._active = active
        self._active_continuation_until = min(
            expires, asyncio.get_running_loop().time() + self.output_timeout_s,
        )
        self._presentation_admissions[output_id] = token
        self._presentation_expiries[output_id] = asyncio.get_running_loop().call_at(expires, self._expire_presentation, active)
        self._live_outputs.add(output_id)
        self._idle.clear()
        queued_at = self._queued_at.pop(request.id, None)
        queue_wait_ms = None if queued_at is None else max(0.0, (self._monotonic() - queued_at) * 1000)
        self._trace(SPEECH_DISPATCHED, "Direct conversation dispatched to frontend", data={
            **self._fields(request), "output_id": output_id,
            "queue_wait_ms": round(queue_wait_ms, 1) if queue_wait_ms is not None else None,
        })
        self._trace("voice.conversation.requested", "Direct conversation generation requested", data={
            **self._fields(request), "output_id": output_id,
        })
        try:
            returned = await self.session.request_conversation(request.request.input_item_ids, source=request.source, output_id=output_id)
            if returned != output_id:
                raise ValueError("reserved conversation output identity changed")
            self._replan()
            self._decision(request, SpeechCandidateStatus.STARTED, "generation_requested")
            await self._await_output(active)
        except asyncio.CancelledError:
            self._invalidate_presentation(active, "start_cancelled")
            raise
        except Exception as exc:
            self._invalidate_presentation(active, "start_failed")
            self._trace(SPEAK_FAILED, "Direct conversation request failed", level="error",
                        data={**self._fields(request), "exception_type": type(exc).__name__, "code": "conversation_request_failed"})
            if self._output_still_alive(output_id):
                await self._await_output(active)
        finally:
            self._active = None
            self._active_continuation_until = None
            handle = self._presentation_expiries.pop(output_id, None)
            if handle is not None:
                handle.cancel()
            if not self._output_still_alive(output_id):
                self._live_outputs.discard(output_id)
                if not self._live_outputs:
                    self._idle.set()
        # Canonical playback ledger alone projects heard text. A generation
        # outcome never manufactures intended text or an assistant history turn.
        self._trace("voice.conversation.finished", "Direct conversation generation released", data={
            **self._fields(request), "output_id": output_id, "generation_status": active.status,
            "interrupted": active.interrupted})

    async def _speak(self, request: SpeechRequest) -> None:
        if isinstance(request, ConversationCandidate):
            await self._speak_conversation(request)
            return
        if self._stopping:
            return
        status, reason = self._eligibility(request)
        if status is not SpeechCandidateStatus.ELIGIBLE:
            self._defer(request, status, reason)
            return
        output_id = str(uuid.uuid4())
        expires = None if request.expires_at is None else asyncio.get_running_loop().time() + max(0, (request.expires_at - self.clock.now()).total_seconds())
        token = OutputAdmission(expires_at=expires)
        active = _ActiveSpeech(request=request, output_id=output_id, admission=token)
        self._active = active  # Own the reservation before any Core/provider await.
        self._active_continuation_until = min(
            expires if expires is not None else float("inf"),
            asyncio.get_running_loop().time() + self.output_timeout_s,
        )
        self._attempted_ids.add(request.id)
        self._presentation_admissions[output_id] = token
        if expires is not None:
            self._presentation_expiries[output_id] = asyncio.get_running_loop().call_at(expires, self._expire_presentation, active)
        self._live_outputs.add(output_id)
        self._idle.clear()
        speak_failed = False
        # Span rule: this invocation closes the mouth span only if it recorded
        # `mouth.speech.started`. A close without an open would render as an
        # `interrupted`/`completed` item carrying text the user never heard.
        started_recorded = False
        try:
            queued_at = self._queued_at.pop(request.id, None)
            queue_wait_ms = (None if queued_at is None else
                             max(0.0, (self._monotonic() - queued_at) * 1000))
            self._trace(SPEECH_DISPATCHED, "Speech dispatched to frontend", data={
                **self._fields(request), "output_id": output_id,
                "queue_wait_ms": round(queue_wait_ms, 1) if queue_wait_ms is not None else None,
            })
            returned = await self.session.speak_reserved(request, output_id=output_id)
            if returned != output_id:
                raise ValueError("Reserved output identity changed")
            self._replan()
            if token.state is not OutputAdmissionState.INVALIDATED:
                self._decision(request, SpeechCandidateStatus.STARTED, "generation_requested")
                started_ref = self._mouth_event(_T.MOUTH_SPEECH_STARTED, request, SPEECH_STARTED, output_id=output_id)
                started_recorded = bool(started_ref)
                self._trace(SPEECH_STARTED, "Speech generation requested", data={
                    **self._fields(request), "output_id": output_id, **started_ref})
                if not is_progress_work_id(getattr(request, "work_id", None)):
                    await self._settle_result_speech(None, "speech_started")
            await self._await_output(active)
        except asyncio.CancelledError:
            self._invalidate_presentation(active, "start_cancelled")
            # The tail below never runs: without this close a speech playing when
            # the voice goes to background (mute, idle timeout, shutdown) would
            # stay `open` forever. No journal line follows, hence no trace_ref.
            # One close per span: the tail and the failed branch are skipped.
            # Cancelled before the start was recorded (during `speak_reserved`,
            # or admission already invalidated): no span, nothing to close.
            if started_recorded:
                self._mouth_event(
                    _T.MOUTH_SPEECH_INTERRUPTED, request, None, output_id=output_id, status=active.status,
                    played_ms=active.played_ms if active.interrupted else None,
                    reason="voice_background" if self._stopping else "delivery_cancelled")
            raise
        except Exception as exc:
            self._invalidate_presentation(active, "start_failed")
            speak_failed = True
            self._trace(SPEAK_FAILED, "Speech request failed", level="error",
                        data={**self._fields(request), "code": "speech_speak_failed", "exception_type": type(exc).__name__,
                              # Kept without a recorded start (diagnostic evidence that this speech
                              # was never played), but then without its text.
                              **self._mouth_event(_T.MOUTH_SPEECH_FAILED, request, SPEAK_FAILED, output_id=output_id,
                                                  code="speech_speak_failed", error_class=type(exc).__name__,
                                                  with_content=False)})
            # Failed commands can still have created an output; retain the fence.
            if self._output_still_alive(output_id):
                await self._await_output(active)
        finally:
            self._active = None
            self._active_continuation_until = None
            handle = self._presentation_expiries.pop(output_id, None)
            if handle is not None:
                handle.cancel()
            if not self._output_still_alive(output_id):
                self._live_outputs.discard(output_id)
                if not self._live_outputs:
                    self._idle.set()
        candidate = self._candidates.get(request.id)
        unconfirmed = (active.status == COMPLETION_UNCONFIRMED and not active.interrupted
                       and token.state is not OutputAdmissionState.INVALIDATED and not speak_failed)
        if not unconfirmed and (active.interrupted or active.status != "completed"
                                or token.state is OutputAdmissionState.INVALIDATED):
            if candidate is not None:
                self._blocked_chains.add(candidate.chunk.chain_id)
            self._decision(request, SpeechCandidateStatus.INTERRUPTED, "delivery_not_complete")
            self._replan()
            # A failed start already closed the span (`mouth.speech.failed`): one close per span.
            interrupted_ref = {} if speak_failed or not started_recorded else self._mouth_event(
                _T.MOUTH_SPEECH_INTERRUPTED, request, SPEECH_INTERRUPTED, output_id=output_id, status=active.status,
                played_ms=active.played_ms, reason="user_barge_in" if active.interrupted else "delivery_not_complete")
            self._trace(SPEECH_INTERRUPTED, "Speech interrupted", level="warning", data={**self._fields(request),
                        "output_id": output_id, "status": active.status, "played_ms": active.played_ms,
                        **interrupted_ref})
            if active.interrupted and active.played_ms > 0:
                await self._persist(request, output_id=output_id, played_ms=active.played_ms)
            self._rehold_interrupted(request, active)
            return
        if candidate is not None:
            # Completed or unconfirmed: the chain goes on. Only an interruption blocks it.
            self._chain_next[candidate.chunk.chain_id] = candidate.chunk.index + 1
        if unconfirmed:
            # No audio of this Live speech was observed in time: the mouth is
            # released without claiming the text was heard — not persisted as an
            # assistant turn, and closed by its own event, not as `completed`.
            self._decision(request, SpeechCandidateStatus.UNCONFIRMED, "no_audio_observed")
            self._trace(SPEECH_UNCONFIRMED, "Speech unconfirmed", level="warning", data={
                **self._fields(request), "output_id": output_id, "status": active.status,
                "completion_basis": COMPLETION_UNCONFIRMED, "timeout_s": self.live_first_audio_timeout_s,
                "code": "speech_output_unconfirmed",
                **(self._mouth_event(_T.MOUTH_SPEECH_UNCONFIRMED, request, SPEECH_UNCONFIRMED, output_id=output_id,
                                     code="speech_output_unconfirmed", completion_basis=COMPLETION_UNCONFIRMED)
                   if started_recorded else {})})
            self._replan()
            return
        self._decision(request, SpeechCandidateStatus.COMPLETED, "output_completed")
        basis = active.completion_basis or COMPLETION_PROVIDER_DONE
        release_ms = active.release_after_quiescence_ms
        pauses = live_pause_fields(active) if basis == COMPLETION_LOCAL_QUIESCENCE else {}
        self._trace(SPEECH_COMPLETED, "Speech completed", data={
            **self._fields(request), "output_id": output_id, "completion_basis": basis,
            **({"release_after_quiescence_ms": release_ms} if release_ms is not None else {}), **pauses,
            **(self._mouth_event(_T.MOUTH_SPEECH_COMPLETED, request, SPEECH_COMPLETED, output_id=output_id,
                                 completion_basis=basis, release_after_quiescence_ms=release_ms,
                                 extra_attributes=pauses)
               if started_recorded else {})})
        finished = getattr(self.session, "note_speech_finished", None)
        if callable(finished):
            try:
                finished(output_id, completed=True)  # le texte joué part tout de suite au registre (observation `confirmed`)
            except Exception:  # noqa: BLE001 - argued: evidence only, never stops the mouth
                pass
        await self._persist(request, output_id=output_id)
        self._replan()

    async def _await_output(self, active: _ActiveSpeech) -> None:
        """Attendre la fin de la sortie, en interrogeant l'adaptateur si elle traîne.

        Deux fins nominales, selon la surface :

        - surface avec fin de sortie : `realtime.response_done` de CETTE sortie
          (`note_output_event`), `completion_basis = provider_response_done` ;
        - surface sans fin de sortie (`_without_output_final`, GPT-Live) : son
          audio a été entendu puis le périphérique est resté drainé pendant
          `live_completion_grace_ms` (`_note_live_playback`),
          `completion_basis = local_quiescence`. Si aucun audio n'arrive dans
          `live_first_audio_timeout_s`, la bouche est libérée avec le statut
          `unconfirmed` (trace `voice.speech.unconfirmed`, évènement
          `mouth.speech.unconfirmed`, statut de candidat `unconfirmed`) : ni
          complétée ni interrompue, la chaîne n'est pas bloquée.

        `output_timeout_s` n'est pas une échéance mais un filet : un intervalle
        de vérification. Seule la comptabilité de la session peut dire qu'une
        sortie est finie, et l'inventer ferait partir la parole suivante sur une
        réponse encore vivante — `conversation_already_has_active_response`.
        Chaque déclenchement trace `speech_output_stalled` (warning) et est
        compté (`output_stall_count`) ; sur Live, c'est toujours une anomalie.
        """

        if self._without_output_final and not active.audio_heard:
            waiters = {asyncio.ensure_future(active.done.wait()), asyncio.ensure_future(active.heard.wait())}
            try:
                await asyncio.wait(waiters, timeout=self.live_first_audio_timeout_s,
                                   return_when=asyncio.FIRST_COMPLETED)
            finally:
                for waiter in waiters:
                    waiter.cancel()
            if active.done.is_set():
                return
            if not active.audio_heard:
                # Traced once by the delivery tail (`voice.speech.unconfirmed`).
                active.status = COMPLETION_UNCONFIRMED
                active.completion_basis = COMPLETION_UNCONFIRMED
                return
        try:
            busy_extensions = 0
            while True:
                try:
                    await asyncio.wait_for(active.done.wait(), timeout=self.output_timeout_s)
                    return
                except asyncio.TimeoutError:
                    still_active = self._output_still_alive(active.output_id)
                    # Une parole longue sur Live (plus de 30 s) n'est pas « bloquée » tant que le haut-parleur la lit :
                    # la déclarer interrompue bloquait la chaîne et faisait dire la suivante par-dessus. Borné, pour
                    # qu'une quiescence jamais atteinte ne tienne pas la file indéfiniment.
                    if (not still_active and self._without_output_final and self.live_output_busy is not None
                            and busy_extensions < MAX_BUSY_EXTENSIONS and self.live_output_busy()):
                        busy_extensions += 1
                        still_active = True
                    self.output_stall_count += 1
                    self._trace(
                        OUTPUT_STALLED,
                        "Aucune fin de sortie reçue dans le délai",
                        level="warning",
                        data={
                            **self._fields(active.request),
                            "output_id": active.output_id,
                            "still_active": bool(still_active),
                            "without_output_final": self._without_output_final,
                            "audio_heard": active.audio_heard,
                            "stall_count": self.output_stall_count,
                            "code": "speech_output_stalled",
                        },
                    )
                    if still_active:
                        continue
                    self._live_outputs.discard(active.output_id)
                    if not self._live_outputs:
                        self._idle.set()
                    return
        finally:
            if active.grace is not None:
                active.grace.cancel()
                active.grace = None

    async def _persist(self, request: SpeechRequest, *, output_id: str, played_ms: int | None = None) -> None:
        """Écrire le tour assistant réellement prononcé, avec sa provenance.

        Spec section 15 : c'est l'API de tour normale qui est réutilisée, pas un
        second magasin de transcript. Le texte persisté est celui du cerveau —
        la surface s'est engagée à le restituer mot pour mot (Décision 13) —, et
        le bridge n'écrit rien pour cette réponse-là, sinon le même tour serait
        persisté deux fois, une fois `surface.reflex` et une fois `brain.speech`.

        `played_ms` marque une phrase coupée en cours de route. Le texte reste
        entier — la surface n'a pas le droit de le réécrire, et personne ne sait
        où le couper mot à mot —, mais la métadonnée dit qu'il n'a pas été
        entendu jusqu'au bout. C'est elle qui tient le critère d'acceptation 2 :
        Core ne compte pas une phrase partielle parmi les faits que
        l'utilisateur connaît.
        """

        if getattr(self.session, "canonical_history", False):
            # Task05: Core ledger owns heard history. Provider-generated text
            # and local playback evidence replace the old intended-text claim.
            return
        metadata: dict[str, object] = {
            "provenance": SpeechProvenance.BRAIN.value,
            "speech_id": request.id,
            "work_id": request.work_id,
            "speech_kind": request.kind.value,
            "priority": request.priority.label,
            "output_id": output_id,
        }
        if played_ms is not None:
            metadata["delivery"] = SPEECH_DELIVERY_PARTIAL
            metadata["played_ms"] = played_ms
        try:
            await self.core.append_turn(
                self.conversation_id,
                kind="assistant",
                content=request.text,
                correlation_id=request.correlation_id,
                metadata=metadata,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # L'utilisateur a entendu la phrase : ne pas pouvoir l'archiver est
            # une perte de mémoire, pas une panne de la voix. On continue.
            self._trace(
                PERSIST_FAILED,
                f"Tour assistant cerveau non persisté: {type(exc).__name__}: {exc}",
                level="error",
                data={**self._fields(request), "code": "speech_turn_persist_failed"},
            )

    # -- outillage ----------------------------------------------------------

    def _note_queued(self, request: SpeechRequest) -> None:
        self._queued_at[request.id] = self._monotonic()
        self._trace(SPEECH_QUEUED, "Speech queued", data={
            **self._fields(request), **self._mouth_event(_T.MOUTH_SPEECH_QUEUED, request, SPEECH_QUEUED)})

    # -- Conversation Events (Slice 03b) -------------------------------------

    @staticmethod
    def _remember(memory: OrderedDict, key: str, value: object) -> None:
        memory[key] = value
        memory.move_to_end(key)
        while len(memory) > MAX_MOUTH_EVENT_MEMORY:
            memory.popitem(last=False)

    def _mouth_event(self, event_type: ConversationEventType, request: SpeechRequest | ConversationCandidate,
                     journal_kind: str | None, *, output_id: str | None = None, reason: str | None = None,
                     status: str | None = None, played_ms: int | None = None, code: str | None = None,
                     error_class: str | None = None, with_content: bool = True,
                     completion_basis: str | None = None,
                     release_after_quiescence_ms: float | None = None,
                     revalidated_as: str | None = None,
                     extra_attributes: Mapping[str, object] | None = None) -> dict[str, object]:
        """Record one mouth speech fact; return the journal `data` entry that joins it.

        Synchronous and bounded: `record()` only validates and queues. Direct
        conversation candidates carry no speech text nor Core speech request:
        they are not mouth speech events (documented limit).
        """

        recorder = self.conversation_events
        if recorder is None or not isinstance(request, SpeechRequest):
            return {}
        try:
            now = self.clock.now()
            speech_id = request.id
            candidate = self._candidates.get(speech_id)
            chain_id = candidate.chunk.chain_id if candidate is not None else speech_id
            parent = (recorder.derive_event_id(_T.BRAIN_SPEECH_REQUESTED, producer=PRODUCER_BRAIN_SERVICE,
                                               conversation_id=request.conversation_id, source_ids=(chain_id,))
                      if chain_id in self._core_speech_ids else None)
            attributes: dict[str, object] = {"kind": request.kind.value, "priority": request.priority.label}
            if output_id is not None:
                attributes["output_id"] = output_id
            for key, value in (("reason", reason), ("status", status), ("code", code), ("error_class", error_class),
                               ("completion_basis", completion_basis)):
                token = safe_error_class(value)
                if token is not None:
                    attributes[key] = token
            if played_ms is not None:
                attributes["played_ms"] = int(played_ms)
            if release_after_quiescence_ms is not None:
                attributes["release_after_quiescence_ms"] = int(round(release_after_quiescence_ms))
            if revalidated_as is not None:
                attributes["revalidated_as"] = revalidated_as
            attributes.update(extra_attributes or {})
            fields: dict[str, object] = {
                "session_id": optional_id(str(getattr(self.session, "session_id", "")) or None),
                "correlation_id": request.correlation_id, "speech_id": speech_id,
                "work_id": optional_id(request.work_id), "parent_event_id": parent,
                "trace_ref": journal_trace(journal_kind) if journal_kind else None, "attributes": attributes,
            }
            shape = event_shape(event_type)
            started_at = self._mouth_started.get(speech_id)
            if shape is not EventShape.INSTANT:
                fields["span_id"] = speech_id
            if with_content and (shape is EventShape.SPAN_OPEN
                                 or (shape is EventShape.SPAN_CLOSE and started_at is None)):
                # The text sent for playback, once per span: on the open, or on a
                # close whose speech never started (what was withheld).
                fields["content"] = public_text(request.text)
            if shape is EventShape.SPAN_CLOSE and started_at is not None and started_at <= now:
                fields["started_at"] = started_at
            event_id = recorder.record(event_type, producer=PRODUCER_SPEECH_SCHEDULER,
                                       conversation_id=request.conversation_id, source_ids=(speech_id,),
                                       occurred_at=now, **fields)
            if event_id is not None and shape is EventShape.SPAN_OPEN:
                self._remember(self._mouth_started, speech_id, now)
            return journal_ref(event_id)
        except Exception as exc:  # noqa: BLE001 - instrumentation never changes speech delivery
            self._trace(PRODUCER_FAILED, "Conversation event not recorded", level="warning",
                        data={"conversation_id": self.conversation_id, "event_type": event_type.value,
                              "exception_type": type(exc).__name__})
            return {}

    def _reflex_event(self, reflex: _Reflex, output_id: str) -> dict[str, object]:
        recorder = self.conversation_events
        if recorder is None:
            return {}
        try:
            event_id = recorder.record(
                _T.MOUTH_REFLEX_STARTED, producer=PRODUCER_SPEECH_SCHEDULER, conversation_id=self.conversation_id,
                source_ids=(reflex.correlation_id, output_id), occurred_at=self.clock.now(),
                session_id=optional_id(str(getattr(self.session, "session_id", "")) or None),
                correlation_id=reflex.correlation_id, trace_ref=journal_trace(REFLEX_STARTED),
                attributes={"output_id": output_id})
            return journal_ref(event_id)
        except Exception as exc:  # noqa: BLE001 - instrumentation never changes speech delivery
            self._trace(PRODUCER_FAILED, "Conversation event not recorded", level="warning",
                        data={"conversation_id": self.conversation_id, "event_type": _T.MOUTH_REFLEX_STARTED.value,
                              "exception_type": type(exc).__name__})
            return {}

    def _fields(self, request: SpeechRequest) -> dict[str, object]:
        session_id = str(getattr(self.session, "session_id", "")) or None
        if isinstance(request, ConversationCandidate):
            return {"conversation_id": request.conversation_id, "candidate_id": request.id,
                    "correlation_id": request.correlation_id, "kind": "conversation",
                    "intent_id": request.source.intent_id, "intent_epoch": request.source.intent_epoch,
                    "session_id": session_id}
        return {
            "conversation_id": request.conversation_id,
            "session_id": session_id,
            "speech_id": request.id,
            "correlation_id": request.correlation_id,
            "work_id": request.work_id,
            "kind": request.kind.value,
            "priority": request.priority.label,
        }

    def _trace(self, kind: str, message: str, *, level: str = "info", data: dict[str, object] | None = None) -> None:
        if self.journal is not None:
            self.journal.emit(kind, message, level=level, data=data)
