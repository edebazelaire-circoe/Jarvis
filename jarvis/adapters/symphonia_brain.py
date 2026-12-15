"""Backend cerveau du mode assistant Symphonia (`docs/symphonia-assistant-mode.md` §§ 2, 4-8, 11).

En mode assistant Symphonia, le cerveau principal de Jarvis est l'Assistant personnel (PA) de la personne dans
Symphonia. Ce module occupe l'emplacement `BrainBackend` de Core à la place de `ControlCenterBrainBackend` ; il ne
touche à rien d'autre. Le fil (routes, enveloppes, codes de refus) appartient à Symphonia
(`docs/concepts/maestro-interface.md` là-bas) ; sa face client typée est `jarvis/domain/symphonia_assistant.py`,
réutilisée ici telle quelle.

Deux objets :

- `SymphoniaConnection` : la connexion de **ce** processus Core, établie au démarrage et pas au premier tour (§ 4).
  Elle rachète un Launcher Login Link (§ 2), garde le cookie de session **en mémoire**, enregistre une Maestro
  Session avec le manifeste des capacités locales (§ 10, `symphonia_capabilities.py`) et la tient vivante par le
  long-poll `…/actions`. Chaque action remise par le long-poll s'exécute dans SA tâche (le long-poll continue et
  renouvelle le bail), bornée par son échéance ; une déconnexion annule le travail local en vol, rien n'est rejoué.
  Son état (`connecting`, `ready`, `reconnecting`, `degraded`) et sa raison sont le bloc `assistant` de `/v1/health`
  (§ 8). La reprise est automatique, au rythme de `RETRY_POLICY` ; jamais un autre cerveau.
- `SymphoniaPersonalAssistantBrainBackend` : le tour (§ 5). Pas prêt → phrase d'erreur et `FAILED` à classe stable,
  **aucune réponse locale** ; prêt → `ACCEPTED` qui nomme le PA, envoi idempotent (`client_request_id`), écho de
  session vérifié, sondage chaque seconde, `COMPLETED` + parole de la réponse. Une annulation de Core demande
  l'arrêt de CE tour (`turn_id`), borné et protégé, puis relance `CancelledError`.

Propriété : comme `ControlCenterBrainBackend`, l'adaptateur ne possède rien du tour (ni état de travail, ni bus) :
il décrit par `BrainEventSink` et rend un `BrainTurnResult`. Il ne possède que sa session HTTP et sa connexion,
fermées par le composition root (`close`).

UI Brain (tâche maestro-brains-v1, Slice 05, `docs/maestro-brains.md` § UI Brain) : quand Core branche sa scène
(`attach_ui_scene`), la connexion annonce aussi les sept capacités d'interface (`maestro_ui_capabilities`) et les
exécute ; elle relit le rôle `ui` (`GET /api/maestro/brains`) à chaque enregistrement puis toutes les
`BRAINS_REFRESH_S`, et en publie l'état (`runtime/maestro-ui-brain.json`, `tool_brain_ownership.write_ui_brain`) :
lié, les outils d'écran de Jarvis sont refusés `ui_delegated` et le Tool Brain local s'efface (un seul propriétaire).

Pont Voice / Speech (tâche maestro-brains-v1, Slice 03, `docs/maestro-brains.md` § Pont Voice / Speech) : les
publications du Speech Brain arrivent par le même long-poll et passent par la boîte `PublicationInbox` — contexte
discret (`silent_context`), parole formulée par Voice (`speak`), texte exact (`verbatim`) — rendues à Core par
`next_notices` ; ce que Voice a réellement dit et entendu (registre vocal de Core, `attach_voice_ledger`) repart à
Speech par `POST …/observations`, seulement quand le rôle Speech est lié. Jamais au PA.

Secrets : le jeton d'un lien, le cookie et le texte d'un tour n'entrent dans aucun journal ni message d'erreur ;
`details` d'un refus n'est jamais lu en entier (seulement `details.reason`, par `refusal_from_payload`).
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.metadata
import os
from pathlib import Path
import random
import re
import secrets
import sys
from typing import Any
from urllib.parse import quote

import aiohttp

import jarvis
from jarvis.adapters.control_center_brain import public_answer_kind
from jarvis.adapters.symphonia_capabilities import BarehandsControl, CoreTools, LocalCapabilityExecutor
from jarvis.adapters.symphonia_followups import TurnFollowUps
from jarvis.core.speech_observations import SpeechObservationFeed
from jarvis.domain.maestro_brains import BRAINS_PATH, BrainsSnapshot, SpeechAnnouncement, observations_request
from jarvis.domain.speech_bridge import (
    NEUTRAL_ACK_TEXT, NOTICE_CHANNEL_KEY, NOTICE_CHANNEL_QUIET, OPENING_BY_VOICE_TURN_TEXT, OPENING_TEXT, REFLEX_TEXTS,
    BridgeItem, PublicationInbox, direct_answer_work_id, event_interrupt_work_id, opening_work_id,
    question_opened_work_id, question_slot_key, quiet_context_texts, reflex_slot, reflex_work_id,
)
from jarvis.domain.direct_answers import DirectAnswerKeeper
from jarvis.domain.brain_notice import MAX_NOTICE_TTL_S, MIN_NOTICE_TTL_S
from jarvis.runtime.tool_brain_ownership import UiBrainView, write_ui_brain
from jarvis.domain.symphonia_assistant import (
    ANNOUNCEMENT_KIND_ATTENTION_SETTLED,
    ANNOUNCEMENT_KIND_MISSION_REPORT,
    ANNOUNCEMENT_KIND_QUESTION_OPENED,
    CLIENT_NAME,
    CREDENTIAL_CHECK_S,
    DEFAULT_LEASE_S,
    DEFAULT_WAIT_S,
    DEGRADED_MESSAGES,
    LOGIN_LINK_ENV,
    LOGIN_LINK_FILE_ENV,
    MESSAGES_PATH,
    NOT_READY_FAILURE,
    PROTOCOL_HEADER,
    PROTOCOL_VERSION,
    RECONNECT_WINDOW_S,
    RETRY_POLICY,
    SESSIONS_PATH,
    STOP_PATH,
    STOP_TIMEOUT_S,
    TURN_CONNECT_GRACE_S,
    TURN_POLL_INTERVAL_S,
    ActionError,
    ActionRequest,
    ActionResult,
    ActionStatus,
    ActionsPoll,
    Announcement,
    AssistantConnectionStatus,
    AssistantIdentity,
    AssistantMode,
    AssistantModeConfig,
    CapabilityDescriptor,
    ClientIdentity,
    ConnectionState,
    DegradedReason,
    MaestroSession,
    Platform,
    Refusal,
    RefusalReaction,
    RegistrationResponse,
    RetryPolicy,
    SessionCookie,
    SessionRegistration,
    TurnDispatch,
    TurnDispatched,
    TurnFailure,
    TurnOutcome,
    TurnStatus,
    TurnStop,
    VoiceRecap,
    WireError,
    backoff_delay,
    classify_refusal,
    failure_speech,
    format_instant,
    greeting_launch_id,
    login_link_inbox,
    login_link_token,
    parse_session_cookie,
    redemption_url,
    refusal_from_payload,
)
from jarvis.domain.v2 import (
    AddressingDecision,
    BrainEvent,
    BrainEventKind,
    BrainRunStatus,
    BrainTurnInput,
    BrainTurnResult,
    BrainTurnSource,
    BrainWorkingState,
    SpeechKind,
    SpeechPriority,
    SpeechRequest,
    TurnSetAside,
)
from jarvis.ports.v2 import BrainEventSink

#: Préfixe des événements de journal de ce module (`docs/symphonia-assistant-mode.md` § 11).
JOURNAL_PREFIX = "core.brain.symphonia."
#: Délai d'un appel ordinaire (enregistrement, envoi, sondage d'un tour) : au-delà, Symphonia est injoignable.
REQUEST_TIMEOUT_S = 15.0
#: Marge du long-poll au-delà de son attente `wait` : aller-retour et latence du serveur.
POLL_MARGIN_S = 10.0
#: Fermeture de la Maestro Session à l'arrêt de Core : tentée, bornée, jamais bloquante.
CLOSE_TIMEOUT_S = 2.0
#: Un long-poll revenu vide plus vite que ceci est suivi d'une pause : un serveur qui n'attend pas ne fait pas tourner
#: la boucle à vide.
MIN_POLL_INTERVAL_S = 1.0
#: Préfixe de `client.instance_id`, tiré au hasard pour chaque processus Core (le serveur remplace la session d'un
#: même `instance_id`, jamais celle d'un autre Jarvis).
INSTANCE_PREFIX = "jvi_"
#: Distribution dont la version est annoncée à Symphonia (`client.version`).
DISTRIBUTION = "jarvis-local-v1"

#: En-tête d'annonce de capacité (protocole 1 inchangé, aucune version de fil neuve) : cette Maestro honore le drapeau
#: `speech_owned` d'une réponse de tour. Un Symphonia qui ne le reçoit pas ne l'envoie pas ; un Symphonia qui l'envoie à
#: une Maestro d'avant la tâche `maestro-speech-owns-voice` la voit ne pas l'annoncer.
#: En-tête, dans le briefing d'ouverture, des réponses du PA jamais entendues et trop anciennes pour être redites (Slice 03).
DIRECT_ANSWERS_STALE_HEADER = "Réponses du PA que la personne n'a pas entendues (anciennes : à ne mentionner que si elle les demande) :"
FEATURES_HEADER = "X-Maestro-Features"
FEATURES = "speech_owned"
#: Après l'échéance du briefing, l'attente de Voice s'éteint : le repli publié par l'hôte (ou la vraie publication) a eu
#: ce temps pour arriver.
REFLEX_WINDOW_GRACE_S = 3.0
#: Durée de vie d'un accusé réflexe à la parole : passé ce délai, il est périmé (la personne parlait, Voice était prise).
REFLEX_TTL_S = 8.0

#: Code d'une action reçue alors qu'aucun exécuteur n'est branché (Core sans routeur d'outils : manifeste vide, le
#: serveur n'en remet donc pas) : refus `unavailable`, jamais exécutée (§ 10).
ACTION_UNAVAILABLE_CODE = "maestro_capability_unavailable"
#: Marge prise sur l'échéance d'une action : Jarvis abandonne assez tôt pour que son `timeout` arrive avant celui du serveur.
ACTION_RESULT_MARGIN_S = 1.0
#: Relecture des rôles de Symphonia (`GET /api/maestro/brains`) : au plus tous les ceci, entre deux long-polls, et
#: aussitôt après chaque enregistrement. La publication du rôle UI vaut `UI_BRAIN_TTL_S` (120 s) : quatre relectures.
BRAINS_REFRESH_S = 30.0
#: Observations de la voix (Slice 03 maestro-brains-v1) : regroupées au plus ce délai avant l'envoi (`POST
#: …/observations`, ≤ 32 par envoi) ; un envoi refusé est tracé et abandonné (la route est idempotente, rien ne bloque).
OBSERVATIONS_FLUSH_S = 1.0

_REDACTIONS = (
    (re.compile(r"(token=)[^&\s'\"]+"), r"\1<redacted>"),
    (re.compile(r"(symphonia_session(?:_[0-9]{1,5})?=)[^;\s'\"]+"), r"\1<redacted>"),
)


def _redact(text: str) -> str:
    """Retirer d'un message d'exception tout jeton de lien ou valeur de cookie (défense en profondeur)."""

    for pattern, replacement in _REDACTIONS:
        text = pattern.sub(replacement, text)
    return text


def _digest(value: str) -> str:
    """Empreinte d'un lien déjà présenté : un jeton rachetable n'est jamais gardé en clair au-delà d'un essai."""

    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _client_platform() -> Platform:
    if sys.platform == "win32":
        return Platform.WINDOWS
    if sys.platform == "darwin":
        return Platform.MACOS
    return Platform.LINUX


def _client_version() -> str:
    try:
        version = importlib.metadata.version(DISTRIBUTION)
    except importlib.metadata.PackageNotFoundError:
        # argued: an unpacked product may carry no dist metadata; the module version stands in
        version = jarvis.__version__
    return version[:32]


def _settled_question_id(item: Announcement) -> str | None:
    """L'identifiant de la question du grill que cette annonce dit réglée à l'écran (`attention_settled`,
    `source.kind` `question`, § 7 ter), sinon `None` (une approbation, ou toute autre annonce)."""

    if item.kind != ANNOUNCEMENT_KIND_ATTENTION_SETTLED or item.source is None or item.source.kind != "question":
        return None
    return item.source.id


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class _NullSink:
    """Diagnostic par défaut, tant que Core n'a pas branché le sien (`attach_diagnostics`)."""

    def emit(self, kind: str, message: str, *, level: str = "info", data=None) -> None:  # noqa: ANN001
        del kind, message, level, data


@dataclass(frozen=True, slots=True)
class SymphoniaTimings:
    """Rythme de la connexion et du tour. Défauts : ceux du contrat (§ 12) ; les tests les resserrent."""

    poll_wait_s: int = DEFAULT_WAIT_S
    lease_s: int = DEFAULT_LEASE_S
    turn_poll_interval_s: float = TURN_POLL_INTERVAL_S
    connect_grace_s: float = TURN_CONNECT_GRACE_S
    reconnect_window_s: float = RECONNECT_WINDOW_S
    stop_timeout_s: float = STOP_TIMEOUT_S
    request_timeout_s: float = REQUEST_TIMEOUT_S
    close_timeout_s: float = CLOSE_TIMEOUT_S
    min_poll_interval_s: float = MIN_POLL_INTERVAL_S
    #: Facteur appliqué à chaque délai de reprise (`backoff_delay`) : 1 en production.
    retry_scale: float = 1.0
    #: Speech pour tout (réponses du Human, Q3) : sans briefing, UN accusé réflexe de Voice après ce délai, puis au plus
    #: un « toujours là-dessus » après le second. Réglages, jamais des constantes de logique ; 0 = pas d'accusé.
    reflex_ack_delay_s: float = 1.2
    still_on_it_delay_s: float = 20.0
    #: Échéance dure du briefing (Q2 : 12 s) : la valeur par défaut ; le réglage de Speech `briefing_deadline_ms`, lu
    #: avec les rôles, la remplace. Ni accusé réflexe ni attente n'en dépassent la fin (+ `REFLEX_WINDOW_GRACE_S`).
    briefing_deadline_s: float = 12.0


#: Longueur gardée de la phrase d'un refus de Symphonia (`SymphoniaCallError.message`).
REFUSAL_MESSAGE_MAX = 400


class SymphoniaCallError(Exception):
    """Un appel à Symphonia qui n'a pas abouti, déjà classé par `classify_refusal`. Message sans secret.

    `transport` : la requête n'a pas reçu de réponse HTTP (connexion refusée, délai) ; `status` : le statut HTTP
    quand il y en a un ; `code` : le code stable lu (`refusal_from_payload`) ou attribué ici ; `message` : la phrase
    du refus telle que Symphonia l'a écrite (une ligne, bornée, vide si elle n'en donne pas) -- un appelant qui la
    montre à la personne la préfère à sa propre table de mots. Elle n'entre jamais dans `str(error)` (journaux).
    """

    def __init__(self, operation: str, code: str, *, reaction: RefusalReaction, reason: DegradedReason | None,
                 status: int | None = None, transport: bool = False, exception_type: str | None = None,
                 detail_reason: str | None = None, message: str = "") -> None:
        super().__init__(f"{operation}: {code}" + (f" (HTTP {status})" if status is not None else ""))
        self.operation = operation
        self.code = code
        self.reaction = reaction
        self.reason = reason
        self.status = status
        self.transport = transport
        self.exception_type = exception_type
        self.detail_reason = detail_reason
        self.message = " ".join(str(message or "").split())[:REFUSAL_MESSAGE_MAX]

    @classmethod
    def from_refusal(cls, operation: str, refusal: Refusal) -> SymphoniaCallError:
        reaction, reason = classify_refusal(refusal)
        return cls(operation, refusal.code, reaction=reaction, reason=reason, status=refusal.status,
                   detail_reason=refusal.reason, message=refusal.message)

    @classmethod
    def from_transport(cls, operation: str, exc: BaseException) -> SymphoniaCallError:
        return cls(operation, "symphonia_transport_failed", reaction=RefusalReaction.DEGRADE,
                   reason=DegradedReason.SYMPHONIA_UNREACHABLE, transport=True, exception_type=type(exc).__name__)

    @classmethod
    def from_wire(cls, operation: str, exc: WireError, status: int) -> SymphoniaCallError:
        """Une réponse arrivée mais refusée par le contrat typé (écho absent, enveloppe invalide…)."""

        return cls.from_refusal(operation, Refusal(status, exc.code))

    @classmethod
    def unreadable(cls, operation: str, status: int) -> SymphoniaCallError:
        """Un succès HTTP dont le corps n'est pas un objet JSON : Symphonia en erreur (§ 4, « réponse illisible »)."""

        return cls(operation, "symphonia_bad_response", reaction=RefusalReaction.DEGRADE,
                   reason=DegradedReason.SYMPHONIA_ERROR, status=status)

    def log_data(self) -> dict[str, object]:
        data: dict[str, object] = {"operation": self.operation, "code": self.code, "status": self.status,
                                   "reaction": self.reaction.value,
                                   "reason": None if self.reason is None else self.reason.value}
        if self.exception_type is not None:
            data["exception_type"] = self.exception_type
        if self.detail_reason is not None:
            data["detail_reason"] = self.detail_reason
        return data


#: Exécuteur d'une action demandée par le PA ; rend son résultat typé. Seam de la Slice 04.
ActionHandler = Callable[[ActionRequest], Awaitable[ActionResult]]


class SymphoniaConnection:
    """Connexion de Core à Symphonia : lien → cookie → Maestro Session → long-poll, et l'état publié (§ 4).

    Une seule tâche de supervision fait avancer la connexion ; les tours la lisent (`wait_usable`, `call`) et lui
    signalent ce qu'ils apprennent (`report`, `reregister`). Chaque transition d'état est journalisée une fois
    (`core.brain.symphonia.connection`). Concurrence : tout tourne sur la boucle de Core ; les champs ne sont écrits
    qu'entre deux `await`, donc sans verrou, sauf la création de la session HTTP.
    """

    def __init__(self, config: AssistantModeConfig, *, runtime_root: Path, environ: Mapping[str, str] | None = None,
                 timings: SymphoniaTimings | None = None, clock: Callable[[], datetime] | None = None,
                 jitter: Callable[[], float] | None = None, action_handler: ActionHandler | None = None,
                 barehands: BarehandsControl | None = None) -> None:
        if not config.is_symphonia:
            raise ValueError("SymphoniaConnection needs the Symphonia assistant mode")
        #: Le pilote de la capacité `barehands` (contrat C3, `barehands_capability.py`) ; absent : pas annoncée.
        self._barehands = barehands
        self._runtime_root = runtime_root
        #: Les deux exécuteurs de capacités : locales (§ 10) et d'interface (UI Brain, Slice 05) ; `None` : non branché.
        self._local_executor: LocalCapabilityExecutor | None = None
        self._ui_capabilities: Any = None
        #: Dernière lecture des rôles (horloge de la boucle) ; `None` : à relire au prochain pas.
        self._brains_read_at: float | None = None
        #: Ce que Maestro croit du rôle UI (publié pour les outils d'écran et le Tool Brain local).
        self._ui_brain_bound: bool | None = None
        self.config = config
        env = os.environ if environ is None else environ
        # Sources du lien (§ 2) : la variable n'est lue qu'au démarrage ; le fichier et la boîte à chaque besoin.
        self._env_link: str | None = (env.get(LOGIN_LINK_ENV) or "").strip() or None
        link_file = (env.get(LOGIN_LINK_FILE_ENV) or "").strip()
        self._link_file = Path(link_file).expanduser() if link_file else None
        self._inbox = login_link_inbox(runtime_root)
        self._timings = timings or SymphoniaTimings()
        self._clock = clock or _utc_now
        self._jitter = jitter or (lambda: random.uniform(-1.0, 1.0))
        self._action_handler = action_handler or self._answer_unavailable
        #: Le manifeste annoncé à l'enregistrement (§ 10) ; vide tant qu'aucun exécuteur n'est branché.
        self._manifest: tuple[CapabilityDescriptor, ...] = ()
        #: Manifeste changé depuis l'enregistrement : la supervision ré-enregistre (remplacement, même `instance_id`).
        self._manifest_dirty = False
        #: Le PA sélectionné a changé côté Symphonia (un tour l'a appris, § 6) : la supervision ré-enregistre pour relire
        #: son identité (`assistant.display_name`), sans attendre une reconnexion.
        self._identity_dirty = False
        #: Une tâche par action en cours (jamais dans la tâche du long-poll) ; annulées à la déconnexion.
        self._action_tasks: set[asyncio.Task[None]] = set()
        #: Annonces du PA remises par le long-poll (§ 6.5), pas encore confiées à Core (`pending_announcements`).
        self._announcements: deque[Announcement] = deque()
        #: Annonces `interrupt: true` (Slice 13 agent-delegation-module-v1) : la personne a réglé à l'écran ce dont
        #: Maestro parle peut-être. Jamais retenues par un tour en vol (`next_notices` les rend aussitôt).
        self._interrupts: deque[Announcement] = deque()
        #: `announcement_id` déjà reçus (borné) : une annonce n'est jamais dite deux fois, même remise deux fois.
        self._seen_announcements: OrderedDict[str, None] = OrderedDict()
        #: Pont Voice / Speech (Slice 03) : les publications de Speech reçues, pas encore remises à Voice.
        self.speech_inbox = PublicationInbox()
        #: Posé à chaque annonce ou publication rangée : réveille `next_notices`.
        self.notice_ready = asyncio.Event()
        #: Ce que Maestro croit du rôle Speech (`None` avant toute lecture) : les observations ne partent que lié.
        self._speech_bound: bool | None = None
        #: Échéance dure du briefing de Speech (réglage `briefing_deadline_ms`, sinon `SymphoniaTimings`), en secondes.
        self.briefing_deadline_s: float = self._timings.briefing_deadline_s
        #: Notices d'attente de Voice (acquittement neutre, accusés réflexes), rendues AUSSITÔT par `next_notices` —
        #: même pendant un tour en vol : c'est précisément pour l'attente qu'elles existent.
        self._voice_waits: deque[dict[str, object]] = deque()
        #: Réponses directes du PA dites tout de suite par la voix (Slice 03, F2) : gardées jusqu'à ce que la voix les ait
        #: dites (registre vocal) ; rejouées une fois à la séance suivante si la voix était close, sinon en contexte.
        self.direct_answers = DirectAnswerKeeper()
        self.speech_feed = SpeechObservationFeed(
            session_id=lambda: self._session.session_id if self._session is not None else None,
            enabled=lambda: self._speech_bound is True, candidate_of=self.speech_inbox.candidate_of,
            on_confirmed_spoken=self.speech_inbox.note_confirmed_spoken, clock=self._clock_utc,
            on_direct_said=self.direct_answers.said)
        self._observations_ready = asyncio.Event()
        self._observation_task: asyncio.Task[None] | None = None
        self.identity = ClientIdentity(CLIENT_NAME, _client_version(), INSTANCE_PREFIX + secrets.token_hex(8),
                                       _client_platform())
        self._diagnostics: Any = _NullSink()
        self._http: aiohttp.ClientSession | None = None
        self._http_lock = asyncio.Lock()
        self._cookie: SessionCookie | None = None
        self._session: MaestroSession | None = None
        self._assistant: AssistantIdentity | None = None
        #: Le contexte d'ouverture de la dernière réponse d'enregistrement qui en portait un (Speech lié, Slice 11) :
        #: il ouvre le briefing de chaque séance vocale, avant les éléments permanents de Speech.
        self.voice_recap: VoiceRecap | None = None
        #: Raison d'attente d'un lien : `auth_required` au départ, `session_expired` si la session a expiré.
        self._credential_reason = DegradedReason.AUTH_REQUIRED
        #: Empreintes des liens déjà présentés : un lien n'est jamais racheté deux fois (contrat Symphonia § 3.2).
        self._presented: set[str] = set()
        #: Lien lu mais pas encore présenté (rachat coupé par une panne de transport) : réessayé, jamais perdu.
        self._pending_link: tuple[str, str] | None = None
        self._state = ConnectionState.CONNECTING
        self._reason: DegradedReason | None = None
        self._since = self._clock()
        self._next_attempt_at: datetime | None = None
        self._attempts = 0
        #: Dernière raison connue d'un échec : ce qu'un tour dit s'il arrive pendant `connecting` / `reconnecting`.
        self._last_reason: DegradedReason | None = None
        self._reconnect_deadline = 0.0
        self._hold_until = 0.0
        self._changed = asyncio.Event()
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._poll_task: asyncio.Task[None] | None = None
        self._closing = False

    # -- câblage ------------------------------------------------------------------------------------------

    def attach_diagnostics(self, sink) -> None:  # noqa: ANN001 - DiagnosticSink
        self._diagnostics = sink

    def attach_core_tools(self, tools: CoreTools) -> None:
        """Brancher le routeur d'outils de Core (`CoreToolRouter`) : le manifeste et son exécuteur (§ 10)."""

        attach = getattr(self._barehands, "attach_emit", None)
        if callable(attach):
            attach(self._emit)
        self._local_executor = LocalCapabilityExecutor(tools, emit=self._emit, barehands=self._barehands)
        self._compose_capabilities()

    def attach_ui_scene(self, scene: Any, boards: Any, prefabs: Any = None) -> None:
        """Brancher la scène, les Boards et les prefabs de Core : les capacités d'interface de l'UI Brain (Slice 05).

        Annoncées seulement quand une scène est là (`MaestroUiCapabilities.manifest`) ; une scène branchée mais pas
        servie au moment d'une action répond `unavailable` `scene_unavailable`, jamais un succès."""

        from jarvis.runtime.maestro_ui_capabilities import MaestroUiCapabilities

        self._ui_capabilities = MaestroUiCapabilities(scene, boards, prefabs, emit=self._emit)
        self._compose_capabilities()

    def _compose_capabilities(self) -> None:
        """Un seul manifeste (locales puis interface) et un seul aiguillage par nom de capacité."""

        local = self._local_executor.manifest() if self._local_executor is not None else ()
        ui = self._ui_capabilities.manifest() if self._ui_capabilities is not None else ()
        self.set_capabilities(tuple(local) + tuple(ui), self._dispatch_action)

    async def _dispatch_action(self, action: ActionRequest) -> ActionResult:
        ui = self._ui_capabilities
        if ui is not None and ui.handles(action.capability):
            return await ui.execute(action)
        if self._local_executor is not None:
            return await self._local_executor.execute(action)
        return await self._answer_unavailable(action)

    def set_capabilities(self, manifest: tuple[CapabilityDescriptor, ...], handler: ActionHandler) -> None:
        """Annoncer `manifest` et exécuter par `handler`. Un manifeste qui change sur une session vivante la remplace
        (ré-enregistrement, même `instance_id`) : le serveur solde `unavailable` ce que l'ancienne avait en attente."""

        self._action_handler = handler
        if manifest == self._manifest:
            return
        self._manifest = tuple(manifest)
        self._emit("action.manifest", "manifeste des capacités locales",
                   data={"capabilities": [capability.name for capability in self._manifest]})
        if self._session is not None and not self._closing:
            self._manifest_dirty = True
            self._cancel_actions("manifest_changed")
            self._interrupt()

    def refresh_assistant(self, agent_id: str | None) -> None:
        """Un tour a été servi par `agent_id` (écho de la dispatch) : si ce n'est plus le PA de l'enregistrement (la
        personne a changé son assistant sur la page Home), ré-enregistrer -- remplacement, même `instance_id` -- pour
        relire son nom. Appelé APRÈS le tour : la session que son run utilisait n'est pas remplacée en plein run."""

        assistant = self._assistant
        if (not agent_id or assistant is None or assistant.agent_id == agent_id or self._session is None
                or self._closing or self._identity_dirty):
            return
        self._emit("pa_changed", "le PA sélectionné a changé dans Symphonia : ré-enregistrement pour relire son nom",
                   data={"previous_agent_id": assistant.agent_id, "agent_id": agent_id})
        self._identity_dirty = True
        self._interrupt()

    @property
    def manifest(self) -> tuple[CapabilityDescriptor, ...]:
        return self._manifest

    def start(self) -> None:
        """Lancer la supervision (idempotent). Rend la main aussitôt : l'état se lit dans `status()`."""

        if self._task is not None or self._closing:
            return
        self._emit("connection", "connexion à Symphonia en cours", data=self._state_data())
        self._task = asyncio.create_task(self._supervise(), name="jarvis-symphonia-connection")
        self._observation_task = asyncio.create_task(self._send_observations(), name="jarvis-symphonia-observations")

    def _clock_utc(self) -> datetime:
        return self._clock()

    @property
    def state(self) -> ConnectionState:
        return self._state

    @property
    def session(self) -> MaestroSession | None:
        return self._session

    def status(self) -> AssistantConnectionStatus:
        """Le bloc `assistant` de `/v1/health` (§ 8). Jamais un chemin, un jeton ni un cookie."""

        degraded = self._state is ConnectionState.DEGRADED
        assistant = self._assistant
        return AssistantConnectionStatus(
            mode=AssistantMode.SYMPHONIA,
            connection=self._state,
            reason=self._reason,
            message=None if self._reason is None else DEGRADED_MESSAGES[self._reason],
            since=self._since,
            next_attempt_at=self._next_attempt_at if degraded else None,
            attempts=self._attempts,
            symphonia_origin=self.config.symphonia_origin,
            session_id=None if self._session is None else self._session.session_id,
            pa_agent_id=None if assistant is None else assistant.agent_id,
            pa_display_name=None if assistant is None else assistant.display_name,
        )

    async def wait_usable(self, grace_s: float) -> tuple[MaestroSession, AssistantIdentity] | DegradedReason:
        """La session prête, ou la raison pour laquelle un tour ne peut pas partir (§ 5.1).

        `ready` : tout de suite. `degraded` : tout de suite, avec sa raison. `connecting` / `reconnecting` : attendre au
        plus `grace_s` ; au-delà, la dernière raison d'échec connue (`symphonia_unreachable` sans autre indice).
        """

        loop = asyncio.get_running_loop()
        deadline = loop.time() + grace_s
        while True:
            if self._state is ConnectionState.READY and self._session is not None and self._assistant is not None:
                return self._session, self._assistant
            if self._state is ConnectionState.DEGRADED and self._reason is not None:
                return self._reason
            remaining = deadline - loop.time()
            if remaining <= 0:
                return self._last_reason or DegradedReason.SYMPHONIA_UNREACHABLE
            changed = self._changed
            try:
                await asyncio.wait_for(changed.wait(), remaining)
            except TimeoutError:
                pass  # argued: the loop re-reads the state and returns the reason once the grace is spent

    def report(self, error: SymphoniaCallError) -> None:
        """Un tour a appris quelque chose de la connexion (session perdue, cookie refusé, PA indisponible…).

        Même réaction que si la supervision l'avait vu ; le long-poll en vol est interrompu pour que la reprise
        commence tout de suite.
        """

        if self._closing:
            return
        self._fail(error)
        self._interrupt()

    async def reregister(self, error: SymphoniaCallError,
                         grace_s: float) -> tuple[MaestroSession, AssistantIdentity] | DegradedReason:
        """Session refusée par l'envoi d'un tour (`reregister`) : ré-enregistrer, puis attendre au plus `grace_s`."""

        self.report(error)
        return await self.wait_usable(grace_s)

    async def close(self) -> None:
        """Arrêt de Core : supervision arrêtée, session fermée (bornée, `…/close`), session HTTP fermée."""

        self._closing = True
        if self._ui_brain_bound:
            self._publish_ui_brain(UiBrainView(False, "shutdown"))  # un Core arrêté ne laisse pas l'écran délégué
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        sender, self._observation_task = self._observation_task, None
        if sender is not None:
            sender.cancel()
            await asyncio.gather(sender, return_exceptions=True)
        self._cancel_actions("closing")
        actions = [task for task in self._action_tasks if not task.done()]
        if actions:
            await asyncio.gather(*actions, return_exceptions=True)
        session = self._session
        if session is not None and self._cookie is not None:
            try:
                await self.call("POST", f"{SESSIONS_PATH}/{quote(session.session_id, safe='')}/close", json_body={},
                                timeout_s=self._timings.close_timeout_s, operation="close")
                self._emit("session_closed", "Maestro Session fermée", data={"session_id": session.session_id})
            except SymphoniaCallError as error:
                # argued: the lease lapses on its own within lease_seconds; a failed close is recorded, not retried
                self._emit("session_close_failed", "fermeture de la Maestro Session impossible : le bail expirera",
                           level="warning", data={"session_id": session.session_id, **error.log_data()})
        self._session = None
        async with self._http_lock:
            http, self._http = self._http, None
        if http is not None and not http.closed:
            await http.close()

    # -- requêtes ------------------------------------------------------------------------------------------

    async def call(self, method: str, path: str, *, operation: str, json_body: object | None = None,
                   params: Mapping[str, str] | None = None, timeout_s: float | None = None) -> dict[str, Any]:
        """Une requête authentifiée (contrat Symphonia § 3.3) ; rend le JSON d'un succès, lève `SymphoniaCallError`.

        Cookie posé à la main (aucune jarre), `X-Maestro-Protocol: 1`, pas d'`Origin`, redirections jamais suivies.
        Une réponse non 2xx ou `ok: false` est un refus lu par `refusal_from_payload`.
        """

        cookie = self._cookie
        if cookie is None:
            raise SymphoniaCallError(operation, "maestro_no_session_cookie", reaction=RefusalReaction.DEGRADE,
                                     reason=self._credential_reason)
        headers = {PROTOCOL_HEADER: str(PROTOCOL_VERSION), FEATURES_HEADER: FEATURES, "Cookie": cookie.header_value()}
        timeout = aiohttp.ClientTimeout(total=timeout_s or self._timings.request_timeout_s)
        http = await self._http_session()
        try:
            async with http.request(method, self.config.endpoint(path), json=json_body, params=params,
                                    headers=headers, allow_redirects=False, timeout=timeout) as response:
                status = response.status
                try:
                    payload = await response.json(content_type=None)
                except ValueError:
                    payload = None  # argued: an unreadable body is classified below from its HTTP status
        except asyncio.CancelledError:
            raise
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise SymphoniaCallError.from_transport(operation, exc) from None
        if 200 <= status < 300 and isinstance(payload, dict) and payload.get("ok") is not False:
            return payload
        if 200 <= status < 300 and not isinstance(payload, dict):
            raise SymphoniaCallError.unreadable(operation, status)
        raise SymphoniaCallError.from_refusal(operation, refusal_from_payload(status, payload))

    async def _http_session(self) -> aiohttp.ClientSession:
        async with self._http_lock:
            if self._http is None or self._http.closed:
                # `DummyCookieJar` : aucun cookie implicite (une jarre générique refuse ceux d'un hôte IP) ; chaque
                # requête porte son en-tête `Cookie` explicitement. Délais par requête.
                self._http = aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar(),
                                                   timeout=aiohttp.ClientTimeout(total=None))
            return self._http

    # -- supervision ---------------------------------------------------------------------------------------

    async def _supervise(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            while (wait := self._hold_until - loop.time()) > 0:
                await self._pause(wait)
            try:
                await self._step()
            except asyncio.CancelledError:
                raise
            except SymphoniaCallError as error:
                self._fail(error)
            # argued: the connection must outlive a client defect; captured below, then retried with backoff
            except Exception as exc:  # noqa: BLE001
                self._emit("supervisor_failed", "défaut du client Symphonia : nouvel essai avec reprise", level="error",
                           data={"exception_type": type(exc).__name__, "error": _redact(str(exc))[:300]})
                self._fail(SymphoniaCallError("supervise", "symphonia_client_defect",
                                              reaction=RefusalReaction.DEGRADE,
                                              reason=DegradedReason.SYMPHONIA_ERROR))

    async def _step(self) -> None:
        """Un pas : un cookie valable, puis une session, puis un long-poll (qui renouvelle le bail)."""

        if self._cookie is not None and self._cookie.expired(self._clock()):
            self._emit("cookie_expired", "cookie de session Symphonia expiré : un nouveau lien est nécessaire",
                       level="warning")
            self._drop_credentials(DegradedReason.SESSION_EXPIRED)
        if self._cookie is None:
            found = self._next_link()
            if found is None:
                self._await_credentials()
                return
            await self._redeem(*found)
        if self._session is None or self._manifest_dirty or self._identity_dirty:
            await self._register()
        await self._refresh_brains_if_due()
        await self._poll()

    async def _pause(self, seconds: float) -> None:
        self._wake.clear()
        try:
            await asyncio.wait_for(self._wake.wait(), seconds)
        except TimeoutError:
            pass  # argued: the pause simply ran its course

    def _hold(self, seconds: float) -> None:
        self._hold_until = asyncio.get_running_loop().time() + max(0.0, seconds)

    def _interrupt(self) -> None:
        poll = self._poll_task
        if poll is not None and not poll.done():
            poll.cancel()
        self._wake.set()

    # -- lien de connexion et cookie (§ 2) -------------------------------------------------------------------

    def _next_link(self) -> tuple[str, str] | None:
        """Le prochain lien à présenter : variable (une fois), fichier, boîte de dépôt (consommée). Lecture locale."""

        if self._pending_link is not None:
            return self._pending_link
        if self._env_link is not None:
            link, self._env_link = self._env_link, None
            if self._fresh("env", link):
                return "env", link
        if self._link_file is not None:
            text = self._read_link(self._link_file, "file", consume=False)
            if text is not None and self._fresh("file", text):
                return "file", text
        text = self._read_link(self._inbox, "inbox", consume=True)
        if text is not None and self._fresh("inbox", text):
            return "inbox", text
        return None

    def _read_link(self, path: Path, source: str, *, consume: bool) -> str | None:
        try:
            text: str | None = path.read_text(encoding="utf-8").strip() or None
        except FileNotFoundError:
            return None  # argued: no link deposited is the normal state between two renewals
        except (OSError, UnicodeDecodeError) as exc:
            self._emit("login_link_unreadable", "lien de connexion Symphonia illisible", level="warning",
                       data={"source": source, "exception_type": type(exc).__name__})
            text = None
        if consume:
            # La boîte est consommée qu'elle ait servi ou non (§ 2) : un lien n'y reste jamais.
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                self._emit("login_link_unconsumed", "boîte de dépôt du lien impossible à vider", level="error",
                           data={"source": source, "exception_type": type(exc).__name__})
        return text

    def _fresh(self, source: str, text: str) -> bool:
        """Un lien jamais présenté. Un lien mal formé est signalé une fois, puis ignoré tant qu'il ne change pas."""

        try:
            token = login_link_token(text)
        except WireError as exc:
            digest = _digest(text)
            if digest not in self._presented:
                self._presented.add(digest)
                self._emit("login_link_refused", "lien de connexion Symphonia mal formé : ignoré", level="warning",
                           data={"source": source, "code": exc.code})
            return False
        return _digest(token) not in self._presented

    async def _redeem(self, source: str, link: str) -> None:
        """Racheter le lien sur l'origine CONFIGURÉE, sans suivre la redirection, et garder le cookie reçu."""

        token = login_link_token(link)
        url = redemption_url(self.config, link)
        http = await self._http_session()
        try:
            async with http.get(url, headers={PROTOCOL_HEADER: str(PROTOCOL_VERSION)}, allow_redirects=False,
                                timeout=aiohttp.ClientTimeout(total=self._timings.request_timeout_s)) as response:
                status = response.status
                set_cookies = response.headers.getall("Set-Cookie", [])
                payload = None
                if status >= 400:
                    try:
                        payload = await response.json(content_type=None)
                    except ValueError:
                        payload = None  # argued: the refusal is then read from its HTTP status alone
        except asyncio.CancelledError:
            raise
        except (aiohttp.ClientError, TimeoutError) as exc:
            # Sans réponse, le lien n'a peut-être pas été consommé : il est gardé pour le prochain essai. `from None` :
            # l'exception d'aiohttp peut porter l'URL, donc le jeton.
            self._pending_link = (source, link)
            raise SymphoniaCallError.from_transport("redeem", exc) from None
        # Le serveur a répondu : ce lien est présenté, il ne le sera plus jamais.
        self._pending_link = None
        self._presented.add(_digest(token))
        if status >= 400:
            raise SymphoniaCallError.from_refusal("redeem", refusal_from_payload(status, payload))
        cookie: SessionCookie | None = None
        try:
            if not 300 <= status < 400:
                raise WireError(f"the login link redemption answered HTTP {status}, not a redirect")
            for header in set_cookies:
                if header.strip().startswith("symphonia_session"):
                    cookie = parse_session_cookie(header, now=self._clock())
                    break
            if cookie is None:
                raise WireError("the login link redemption set no session cookie")
        except WireError as exc:
            raise SymphoniaCallError.from_wire("redeem", exc, status) from None
        self._cookie = cookie
        self._session = None
        self._emit("login_link_redeemed", "lien de connexion Symphonia racheté : session ouverte",
                   data={"source": source, "cookie_expires_at": format_instant(cookie.expires_at)})

    def _drop_credentials(self, reason: DegradedReason) -> None:
        self._cookie = None
        self._session = None
        self._cancel_actions("credentials_dropped")
        self._credential_reason = reason
        if self._state is ConnectionState.READY:
            # Jamais `ready` sans session : la dégradation est publiée avant toute attente.
            self._set_state(ConnectionState.DEGRADED, reason)
        self._emit("credentials_dropped", "session Symphonia abandonnée : un nouveau lien est nécessaire",
                   level="warning", data={"reason": reason.value})

    def _await_credentials(self) -> None:
        """Aucun lien neuf : `degraded` pour la raison d'attente, relecture locale dans `CREDENTIAL_CHECK_S`."""

        delay = CREDENTIAL_CHECK_S * self._timings.retry_scale
        self._last_reason = self._credential_reason
        self._set_state(ConnectionState.DEGRADED, self._credential_reason)
        self._next_attempt_at = self._clock() + timedelta(seconds=delay)
        self._hold(delay)

    # -- session Maestro (§ 4 ; contrat Symphonia § 5) ------------------------------------------------------

    async def _register(self) -> None:
        manifest = self._manifest
        registration = SessionRegistration(self.identity, self._timings.lease_s, manifest)
        payload = await self.call("POST", SESSIONS_PATH, json_body=registration.to_payload(), operation="register")
        try:
            response = RegistrationResponse.from_payload(payload)
        except WireError as exc:
            raise SymphoniaCallError.from_wire("register", exc, 201) from None
        self._session, self._assistant = response.session, response.assistant
        self._note_voice_recap(response)
        self._manifest_dirty = manifest != self._manifest  # changé pendant l'enregistrement : encore une fois
        self._identity_dirty = False
        self._brains_read_at = None  # une session neuve change la disponibilité du rôle UI : relire aussitôt
        refused = response.session.refused_capabilities
        self._emit("session_registered", "Maestro Session enregistrée",
                   data={"session_id": response.session.session_id,
                         "replaced_session_id": response.session.replaced_session_id,
                         "pa_agent_id": response.assistant.agent_id,
                         "maestro_module": response.assistant.maestro_module,
                         "capabilities": list(response.session.capabilities),
                         "refused_capabilities": [{"name": item.name, "code": item.code} for item in refused]})
        if refused:
            self._emit("action.capabilities_refused", "capacités locales refusées par Symphonia", level="warning",
                       data={"refused": [{"name": item.name, "code": item.code} for item in refused]})
        self._set_state(ConnectionState.READY)

    def _note_voice_recap(self, response: RegistrationResponse) -> None:
        """Garder le `voice_context` d'un enregistrement (jamais rien d'autre qu'un texte déjà rédigé par Speech)."""

        if response.voice_context_rejected is not None:
            self._emit("voice_recap_rejected", "contexte d'ouverture de Symphonia refusé : accueil sans lui",
                       level="warning", data={"session_id": response.session.session_id,
                                              "reason": response.voice_context_rejected})
        recap = response.voice_context
        if recap is None:
            return
        self.voice_recap = recap
        self._emit("voice_recap_received", "contexte d'ouverture reçu de Symphonia (Speech lié)",
                   data={"session_id": response.session.session_id, "bytes": len(recap.text.encode("utf-8")),
                         "note_ids": list(recap.note_ids), "raised_note_ids": list(recap.raised_note_ids),
                         "generated_at": recap.generated_at})

    def opening_briefing(self, now: datetime) -> str | None:
        """Le briefing d'une séance vocale : le contexte d'ouverture d'abord (bloc séparé par une ligne vide), puis les
        éléments permanents de Speech. Sans Speech lié (`False`), le contexte d'ouverture n'est pas remis."""

        recap = self.voice_recap if self._speech_bound is not False else None
        standing = self.speech_inbox.standing(now)
        # Réponses du PA jamais entendues et trop vieilles pour être redites (Slice 03) : du contexte, une seule fois.
        stale = self.direct_answers.stale(now)
        if stale:
            lines = "\n".join(f"- {item.text}" for item in stale)
            self._emit("direct_answer.stale_as_context", "réponse du PA jamais entendue, trop ancienne : donnée en contexte",
                       data={"count": len(stale), "ages_s": [round(item.age_s(now)) for item in stale]})
            standing = f"{DIRECT_ANSWERS_STALE_HEADER}\n{lines}" if standing is None else f"{standing}\n\n{DIRECT_ANSWERS_STALE_HEADER}\n{lines}"
        if recap is None:
            return standing
        head = "\n".join(line.strip() for line in recap.text.splitlines() if line.strip())
        return head if standing is None else f"{head}\n\n{standing}"

    def fresh_direct_answers(self, now: datetime) -> list[tuple[str, str]]:
        """`(corrélation, texte)` des réponses directes récentes jamais entendues : à rejouer pour une séance qui s'ouvre
        (lu par Core au démarrage de la séance, `direct_answers_pending`). Ne les solde pas : seule la voix qui les dit le fait."""

        return [(item.correlation_id, item.text) for item in self.direct_answers.fresh(now)]

    def opens_by_voice(self) -> bool:
        """Speech tient la voix et a remis un contexte d'ouverture : la voix accueille d'elle-même (décision D2). Sans
        Speech lié, ou sans contexte reçu, l'accueil reste celui du PA (L7)."""

        return self._speech_bound is not False and self.voice_recap is not None

    async def _poll(self) -> None:
        """Le long-poll, dans une tâche fille qu'un tour peut interrompre (`report`) sans arrêter la supervision."""

        session = self._session
        if session is None:
            return
        task = asyncio.create_task(self._poll_once(session), name="jarvis-symphonia-actions-poll")
        self._poll_task = task
        try:
            await asyncio.wait({task})
        finally:
            self._poll_task = None
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        if task.cancelled():
            return  # interrompu par un tour : la boucle relit l'état
        task.result()

    async def _poll_once(self, session: MaestroSession) -> None:
        loop = asyncio.get_running_loop()
        started = loop.time()
        wait = self._timings.poll_wait_s
        payload = await self.call("GET", f"{SESSIONS_PATH}/{quote(session.session_id, safe='')}/actions",
                                  params={"wait": str(wait)}, timeout_s=wait + POLL_MARGIN_S, operation="poll")
        try:
            poll = ActionsPoll.from_payload(payload)
        except WireError as exc:
            raise SymphoniaCallError.from_wire("poll", exc, 200) from None
        for action in poll.actions:
            self._start_action(session, action)
        self._receive_announcements(poll)
        if not poll.actions and not poll.announcements and loop.time() - started < self._timings.min_poll_interval_s:
            self._hold(self._timings.min_poll_interval_s)

    # -- rôles des cerveaux (contrat Symphonia `maestro-brains.md` § 3.1 ; Slice 05 : le rôle UI) ---------------

    async def _refresh_brains_if_due(self) -> None:
        loop_now = asyncio.get_running_loop().time()
        if self._brains_read_at is not None and loop_now - self._brains_read_at < BRAINS_REFRESH_S:
            return
        self._brains_read_at = loop_now
        await self.refresh_brains()

    async def refresh_brains(self) -> BrainsSnapshot | None:
        """Relire les rôles et publier l'état du rôle UI. Un échec est journalisé et n'atteint jamais la connexion (le
        long-poll reste seul juge) ; la publication précédente vieillit alors jusqu'à ne plus valoir (fail-safe)."""

        try:
            payload = await self.call("GET", BRAINS_PATH, operation="brains_read")
            snapshot = BrainsSnapshot.from_payload(payload)
        except asyncio.CancelledError:
            raise
        except SymphoniaCallError as error:
            self._emit("brains.read_failed", "lecture des rôles de Symphonia impossible : rôle UI inchangé",
                       level="warning", data=error.log_data())
            return None
        except WireError as exc:
            self._emit("brains.read_invalid", "lecture des rôles de Symphonia hors contrat : rôle UI inchangé",
                       level="error", data={"code": exc.code, "error": str(exc)[:300]})
            return None
        self._note_speech_role(snapshot)
        ui = snapshot.by_graph_id("tool_brain")
        view = UiBrainView(ui.runs, f"ui_role_{ui.state}" + (f":{ui.degraded_reason}" if ui.degraded_reason else ""),
                           ui.agent_key or "", ui.display_name)
        if view.bound != self._ui_brain_bound:
            self._emit("brains.ui_role", "UI Brain de Symphonia lié : il possède l'écran de Maestro" if view.bound
                       else "UI Brain de Symphonia non lié : l'écran reste à Maestro",
                       data={"bound": view.bound, "state": ui.state, "degraded_reason": ui.degraded_reason,
                             "agent_key": ui.agent_key, "fallback": ui.fallback})
        self._ui_brain_bound = view.bound
        self._publish_ui_brain(view)
        return snapshot

    def _note_speech_role(self, snapshot: BrainsSnapshot) -> None:
        """Le rôle Speech (nœud `luna`) : lié, Voice lui rend ce qu'elle a dit et entendu (observations)."""

        speech = snapshot.by_graph_id("luna")
        if speech.runs != self._speech_bound:
            self._emit("brains.speech_role", "Speech Brain de Symphonia lié : Voice lui rend ce qu'elle dit et entend"
                       if speech.runs else "Speech Brain de Symphonia non lié : aucune observation envoyée",
                       data={"bound": speech.runs, "state": speech.state, "degraded_reason": speech.degraded_reason,
                             "agent_key": speech.agent_key, "fallback": speech.fallback})
        self._speech_bound = speech.runs
        deadline_ms = speech.settings.get("briefing_deadline_ms") if isinstance(speech.settings, Mapping) else None
        if isinstance(deadline_ms, int) and not isinstance(deadline_ms, bool) and deadline_ms > 0:
            self.briefing_deadline_s = deadline_ms / 1000.0

    def push_voice_wait(self, notice: dict[str, object]) -> None:
        """Ranger une notice d'attente de Voice (acquittement neutre, accusé réflexe) et réveiller `next_notices`."""

        self._voice_waits.append(notice)
        self.notice_ready.set()

    def take_voice_waits(self) -> list[dict[str, object]]:
        taken = list(self._voice_waits)
        self._voice_waits.clear()
        return taken

    @property
    def speech_brain_bound(self) -> bool | None:
        """Le rôle Speech lu au dernier rafraîchissement ; `None` avant toute lecture réussie."""

        return self._speech_bound

    def _publish_ui_brain(self, view: UiBrainView) -> None:
        try:
            write_ui_brain(self._runtime_root, view)
        except OSError as exc:
            # Les lecteurs verront la publication vieillir puis ne plus valoir : l'écran revient à Jarvis (fail-safe).
            self._emit("brains.ui_publish_failed", "état du rôle UI non publiable : il expirera", level="error",
                       data={"exception_type": type(exc).__name__, "error": str(exc)[:200]})

    @property
    def ui_brain_bound(self) -> bool | None:
        """Le rôle UI lu au dernier rafraîchissement ; `None` avant toute lecture réussie."""

        return self._ui_brain_bound

    # -- annonces du PA (contrat Symphonia § 6.5) --------------------------------------------------------------

    #: Mémoire des `announcement_id` reçus (le serveur en garde au plus 20 par session).
    SEEN_ANNOUNCEMENTS_MAX = 256

    def _receive_announcements(self, poll: ActionsPoll) -> None:
        """Ranger chaque annonce neuve pour Core ; ignorer (en le disant) un doublon ou une annonce hors forme.

        Le texte n'entre jamais au journal (secrets, § 11) : seulement l'identifiant, le genre et la longueur.
        """

        if poll.rejected_announcements:
            self._emit("announcement.rejected", "annonce du PA hors forme : écartée, rien n'est dit", level="warning",
                       data={"count": poll.rejected_announcements})
        #: Questions du grill réglées à l'écran dans CE poll : une `question_opened` servie après sa réponse ne se pose pas.
        settled_here: set[str] = set()
        for item in poll.announcements:
            data = {"announcement_id": item.announcement_id, "kind": item.kind, "turn_id": item.turn_id,
                    "chars": len(item.content)}
            if item.announcement_id in self._seen_announcements:
                self._emit("announcement.duplicate", "annonce du PA déjà reçue : pas redite", data=data)
                continue
            self._seen_announcements[item.announcement_id] = None
            while len(self._seen_announcements) > self.SEEN_ANNOUNCEMENTS_MAX:
                self._seen_announcements.popitem(last=False)
            question_id = _settled_question_id(item)
            if question_id is not None:
                settled_here.add(question_id)
                self._withdraw_question(question_id, settled_by=item.announcement_id)
            elif (item.kind == ANNOUNCEMENT_KIND_QUESTION_OPENED and item.source is not None
                  and item.source.id in settled_here):
                self._emit("announcement.withdrawn", "question du grill déjà réglée à l'écran : elle ne sera pas posée",
                           data={**data, "source_kind": item.source.kind, "source_id": item.source.id,
                                 "reason": "settled_on_screen"})
                continue
            if item.interrupt:
                # Slice 13 : un fait réglé à l'écran par la personne ; Maestro s'interrompt pour en prendre acte.
                data.update(interrupt=True, source_kind=item.source.kind if item.source is not None else None,
                            source_id=item.source.id if item.source is not None else None)
                self._emit("announcement.received", "évènement de l'écran reçu : Maestro en prendra acte aussitôt",
                           data=data)
                self._interrupts.append(item)
                self.notice_ready.set()
                continue
            if item.kind not in (ANNOUNCEMENT_KIND_MISSION_REPORT, ANNOUNCEMENT_KIND_ATTENTION_SETTLED,
                                 ANNOUNCEMENT_KIND_QUESTION_OPENED):
                # Contrat § 6.5 : un genre inconnu se dit de la même façon.
                data["unknown_kind"] = True
            self._emit("announcement.received", "annonce du PA reçue : elle sera dite", data=data)
            self._announcements.append(item)
            self.notice_ready.set()
        for publication in poll.publications:
            self._receive_publication(publication)

    def _withdraw_question(self, question_id: str, *, settled_by: str) -> None:
        """La personne a réglé à l'écran la question `question_id` : chaque `question_opened` de cette question encore
        dans la file des annonces (pas encore confiée à Core) en est retirée, tracée sans texte.

        Une question déjà confiée à Core n'est plus ici : elle attend dans la file de la bouche, où la prise d'acte de
        sa réponse la remplace (même emplacement de parole, `question_slot_key`) tant qu'elle n'a pas commencé ; une
        question déjà dite n'est touchée nulle part."""

        kept: deque[Announcement] = deque()
        for queued in self._announcements:
            if (queued.kind == ANNOUNCEMENT_KIND_QUESTION_OPENED and queued.source is not None
                    and queued.source.id == question_id):
                self._emit("announcement.withdrawn", "question du grill réglée à l'écran avant d'être posée : retirée",
                           data={"announcement_id": queued.announcement_id, "kind": queued.kind,
                                 "source_kind": queued.source.kind, "source_id": question_id,
                                 "settled_by": settled_by, "reason": "settled_on_screen"})
                continue
            kept.append(queued)
        self._announcements = kept

    def _receive_publication(self, item: SpeechAnnouncement) -> None:
        """Une publication de Speech (Slice 03) : rangée dans la boîte du pont, jamais dite telle quelle.

        Journal sans texte ni fait : identifiants, voie, issue (`queued`, `revised`, `expired`, `duplicate`,
        `already_spoken`) et les candidats retirés par `supersedes`."""

        publication = item.publication
        data: dict[str, object] = {"announcement_id": item.announcement_id, "candidate_id": publication.candidate_id,
                                   "mode": publication.mode, "verbatim": publication.verbatim,
                                   "supersedes": list(publication.supersedes)}
        if item.announcement_id in self._seen_announcements:
            self._emit("speech.duplicate", "publication de Speech déjà reçue : pas remise deux fois", data=data)
            return
        self._seen_announcements[item.announcement_id] = None
        while len(self._seen_announcements) > self.SEEN_ANNOUNCEMENTS_MAX:
            self._seen_announcements.popitem(last=False)
        receipt = self.speech_inbox.receive(item, self._clock())
        data.update(outcome=receipt.outcome, delivery=receipt.delivery.value, withdrawn=list(receipt.withdrawn))
        if receipt.outcome in ("queued", "revised"):
            self._emit("speech.received", "publication de Speech reçue : remise à Voice", data=data)
            self.notice_ready.set()
        else:
            self._emit("speech.dropped", "publication de Speech non remise à Voice", data=data)

    def now(self) -> datetime:
        return self._clock()

    def announcements_empty(self) -> bool:
        return not self._announcements

    def peek_announcement_id(self) -> str | None:
        """L'identifiant de la plus ancienne annonce en attente (historique, sinon publication), pour le journal."""

        if self._announcements:
            return self._announcements[0].announcement_id
        return self.speech_inbox.first_pending_announcement()

    def pending_interrupts(self) -> list[Announcement]:
        """Les annonces `interrupt: true` reçues et pas encore prises, retirées de la file."""

        items = list(self._interrupts)
        self._interrupts.clear()
        return items

    def pending_announcements(self) -> list[Announcement]:
        """Les annonces historiques reçues et pas encore prises, retirées de la file."""

        items = list(self._announcements)
        self._announcements.clear()
        return items

    # -- observations de la voix (Slice 03 ; contrat Symphonia `maestro-brains.md` § 5.4) -----------------------

    def observe_voice(self, conversation_id: str, snapshot: Any) -> None:
        """Lecteur du registre vocal de Core (`VoiceLedgerService.add_observer`) : met en file ce qui s'est clos."""

        if self.speech_feed.observe(conversation_id, snapshot):
            self._observations_ready.set()

    async def _send_observations(self) -> None:
        """Envoyer les observations en file, par lots de 32 au plus, regroupées `OBSERVATIONS_FLUSH_S`. Ne lève que
        `CancelledError` : un envoi refusé ou perdu est tracé (`observation.post_failed`) et abandonné."""

        while True:
            await self._observations_ready.wait()
            self._observations_ready.clear()
            await asyncio.sleep(OBSERVATIONS_FLUSH_S)
            while batch := self.speech_feed.take_batch():
                session_id = batch[0].maestro_session_id
                data: dict[str, object] = {
                    "session_id": session_id, "count": len(batch),
                    "kinds": sorted({item.kind for item in batch}),
                    "announcement_ids": [item.announcement_id for item in batch if item.announcement_id]}
                try:
                    answer = await self.call("POST", f"{SESSIONS_PATH}/{quote(session_id, safe='')}/observations",
                                             json_body=observations_request(batch), operation="observations")
                except asyncio.CancelledError:
                    raise
                except SymphoniaCallError as error:
                    self._emit("observation.post_failed", "observations de la voix refusées ou perdues : abandonnées",
                               level="warning", data={**data, **error.log_data()})
                    continue
                except Exception as exc:  # noqa: BLE001 - a defect here must not end the sender; captured, batch lost
                    self._emit("observation.post_failed", "envoi des observations de la voix en échec : abandonnées",
                               level="error", data={**data, "code": "observation_send_failed",
                                                    "exception_type": type(exc).__name__, "error": str(exc)[:300]})
                    continue
                self._emit("observation.posted", "observations de la voix rendues au Speech Brain",
                           data={**data, "accepted": answer.get("accepted")})
            if self.speech_feed.dropped:
                self._emit("observation.dropped", "observations de la voix abandonnées : file pleine", level="warning",
                           data={"count": self.speech_feed.dropped})
                self.speech_feed.dropped = 0

    # -- actions du PA (§ 10 ; contrat Symphonia § 8) ---------------------------------------------------------

    def _start_action(self, session: MaestroSession, action: ActionRequest) -> None:
        """Une action remise par le long-poll : jamais commencée après son échéance, sinon lancée dans SA tâche."""

        if action.expired(self._clock()):
            # Le serveur l'a déjà soldée `timeout` : elle n'est jamais commencée (contrat Symphonia § 8.1).
            self._emit("action.expired", "action Maestro reçue après son échéance : ignorée", level="warning",
                       data={"action_id": action.action_id, "capability": action.capability})
            return
        self._emit("action.received", "action Maestro reçue",
                   data={"action_id": action.action_id, "capability": action.capability, "turn_id": action.turn_id,
                         "deadline": format_instant(action.deadline)})
        task = asyncio.create_task(self._run_action(session, action),
                                   name=f"jarvis-symphonia-action-{action.action_id}")
        self._action_tasks.add(task)
        task.add_done_callback(self._action_tasks.discard)

    def _action_budget(self, action: ActionRequest) -> float:
        """Le temps laissé à l'exécution locale : jusqu'à l'échéance (au plus la durée annoncée par le serveur), moins
        `ACTION_RESULT_MARGIN_S` pour que le résultat parte avant que le serveur ne solde l'action `timeout`."""

        remaining = (action.deadline - self._clock()).total_seconds()
        if action.issued_at is not None:
            remaining = min(remaining, (action.deadline - action.issued_at).total_seconds())
        return max(0.0, remaining - ACTION_RESULT_MARGIN_S)

    async def _run_action(self, session: MaestroSession, action: ActionRequest) -> None:
        loop = asyncio.get_running_loop()
        started = loop.time()
        budget = self._action_budget(action)
        try:
            result = await asyncio.wait_for(self._action_handler(action), budget)
        except TimeoutError:
            result = ActionResult(ActionStatus.TIMEOUT, error=ActionError(
                "local_deadline", f"Maestro n'a pas terminé l'action avant son échéance ({budget:.0f} s) : abandonnée."))
        except asyncio.CancelledError:
            self._emit("action.cancelled", "action Maestro annulée : connexion perdue ou Core arrêté",
                       data={"action_id": action.action_id, "capability": action.capability})
            raise
        # argued: the handler maps every expected failure itself; anything left is a defect, answered `error`, journaled
        except Exception as exc:  # noqa: BLE001
            self._emit("action.failed", "exécuteur d'action en échec : défaut de Jarvis", level="error",
                       data={"action_id": action.action_id, "capability": action.capability,
                             "exception_type": type(exc).__name__})
            result = ActionResult(ActionStatus.ERROR, error=ActionError(
                "local_capability_failed", f"La capacité locale a échoué dans Maestro ({type(exc).__name__})."))
        path = (f"{SESSIONS_PATH}/{quote(session.session_id, safe='')}/actions/"
                f"{quote(action.action_id, safe='')}/result")
        data = {"action_id": action.action_id, "capability": action.capability, "status": result.status.value,
                "code": None if result.error is None else result.error.code,
                "duration_ms": int((loop.time() - started) * 1000)}
        try:
            await self.call("POST", path, json_body=result.to_payload(), operation="action_result")
        except SymphoniaCallError as error:
            # Rien n'est rejoué : un résultat tardif (`already_settled`) ou une session perdue (le long-poll s'en
            # aperçoit et ré-enregistre) laisse l'issue que le serveur a déjà donnée au PA.
            kind = "action.result_refused" if error.reaction is RefusalReaction.IGNORE else "action.result_failed"
            self._emit(kind, "résultat d'action non accepté par Symphonia : oublié", level="warning",
                       data={**data, **error.log_data()})
            return
        self._emit("action.settled", "action Maestro soldée", level="info" if result.status is ActionStatus.OK
                   else "warning", data=data)

    def _cancel_actions(self, reason: str) -> None:
        """Annuler le travail local en vol (déconnexion, remplacement, arrêt) : rien n'est rejoué ni soldé d'ici."""

        running = [task for task in self._action_tasks if not task.done() and not task.cancelling()]
        for task in running:
            task.cancel()
        if running:
            self._emit("action.cancelled_all", "actions Maestro en cours annulées",
                       data={"reason": reason, "count": len(running)})

    async def _answer_unavailable(self, action: ActionRequest) -> ActionResult:
        """Aucun exécuteur branché (Core sans routeur d'outils : tests, sans tête) : la capacité ne s'exécute pas.

        Le manifeste est alors vide, donc Symphonia ne remet aucune action ; une action reçue quand même est refusée
        `unavailable`, jamais exécutée ni réussie (contrat Symphonia § 8.3)."""

        self._emit("action.unavailable", "action Maestro refusée : aucun exécuteur de capacités locales",
                   level="warning", data={"action_id": action.action_id, "capability": action.capability})
        return ActionResult(ActionStatus.UNAVAILABLE, error=ActionError(
            ACTION_UNAVAILABLE_CODE, "Maestro n'exécute aucune capacité locale dans cette configuration."))

    # -- état ---------------------------------------------------------------------------------------------

    def _fail(self, error: SymphoniaCallError) -> None:
        """Réagir à un échec (§ 4) : `reconnecting` pour une perte passagère depuis `ready`, sinon `degraded`."""

        loop_now = asyncio.get_running_loop().time()
        self._attempts += 1
        self._emit("call_failed", f"appel Symphonia en échec ({error.operation})", level="warning",
                   data={**error.log_data(), "attempts": self._attempts})
        reason: DegradedReason | None
        if error.reaction is RefusalReaction.REREGISTER:
            if self._session is not None:
                self._emit("session_lost", "Maestro Session inconnue ou expirée côté serveur : ré-enregistrement",
                           level="warning", data={"session_id": self._session.session_id, "code": error.code})
            reason = None
        else:
            reason = error.reason or DegradedReason.SYMPHONIA_ERROR
            if reason in (DegradedReason.AUTH_REQUIRED, DegradedReason.SESSION_EXPIRED):
                self._drop_credentials(reason)
        self._session = None
        self._cancel_actions("connection_lost")
        if reason is not None:
            self._last_reason = reason
        if reason in (None, DegradedReason.SYMPHONIA_UNREACHABLE):
            if self._state is ConnectionState.READY:
                self._reconnect_deadline = loop_now + self._timings.reconnect_window_s
                self._set_state(ConnectionState.RECONNECTING)
                self._hold(0.0)
                return
            remaining = self._reconnect_deadline - loop_now
            if self._state is ConnectionState.RECONNECTING and remaining > 0:
                step = backoff_delay(max(1, self._attempts - 1), RetryPolicy.BACKOFF, jitter=self._jitter())
                self._hold(min(step * self._timings.retry_scale, remaining))
                return
            reason = reason or self._last_reason or DegradedReason.SYMPHONIA_ERROR
        delay = backoff_delay(self._attempts, RETRY_POLICY[reason], jitter=self._jitter()) * self._timings.retry_scale
        self._set_state(ConnectionState.DEGRADED, reason)
        self._next_attempt_at = self._clock() + timedelta(seconds=delay)
        self._hold(delay)

    def _set_state(self, state: ConnectionState, reason: DegradedReason | None = None) -> None:
        if (state, reason) == (self._state, self._reason):
            return
        self._state, self._reason = state, reason
        self._since = self._clock()
        if state is not ConnectionState.DEGRADED:
            self._next_attempt_at = None
        if state is ConnectionState.READY:
            self._attempts = 0
        level = {ConnectionState.DEGRADED: "error", ConnectionState.RECONNECTING: "warning"}.get(state, "info")
        message = {
            ConnectionState.CONNECTING: "connexion à Symphonia en cours",
            ConnectionState.READY: "connexion à Symphonia prête : Maestro Session vivante, PA résolu",
            ConnectionState.RECONNECTING: "connexion à Symphonia interrompue : ré-enregistrement",
            ConnectionState.DEGRADED: f"connexion à Symphonia dégradée ({None if reason is None else reason.value})",
        }[state]
        self._emit("connection", message, level=level, data=self._state_data())
        self._changed.set()
        self._changed = asyncio.Event()

    def _state_data(self) -> dict[str, object]:
        return {"connection": self._state.value, "reason": None if self._reason is None else self._reason.value,
                "attempts": self._attempts, "origin": self.config.symphonia_origin,
                "session_id": None if self._session is None else self._session.session_id}

    def _emit(self, kind: str, message: str, *, level: str = "info", data: dict[str, object] | None = None) -> None:
        self._diagnostics.emit(JOURNAL_PREFIX + kind, message, level=level, data=data or {})


class _TurnFailed(Exception):
    """Issue d'échec d'un tour, avec sa classe stable (`TurnFailure`) et le code qui l'a causée (diagnostic)."""

    def __init__(self, failure: TurnFailure, code: str, *, speech_owned: bool = False) -> None:
        super().__init__(f"{failure.value}: {code}")
        self.failure = failure
        self.code = code
        #: Le serveur a rendu l'échec avec le drapeau `speech_owned` : un compte rendu existe, Speech dira l'échec.
        self.speech_owned = speech_owned


class SymphoniaPersonalAssistantBrainBackend:
    """`BrainBackend` qui confie le tour au PA de la personne dans Symphonia (§ 5).

    Capacités optionnelles de Core (§ 7) : fournit `attach_diagnostics`, `base_url`, `close`, celles du mode
    assistant (`start_connection`, `assistant_status`, `attach_core_tools` — § 10, `attach_ui_scene` — UI Brain, Slice 05
    de maestro-brains-v1), et `next_notices` : les annonces
    spontanées du PA (contrat Symphonia § 6.5) dites par la voie des relais de Core (`announce_notice`), la même
    parole qu'une réponse de tour. N'a ni `board_host`, ni `observe_interaction_mode`, ni `run_turn_with_context` —
    Core les sonde et s'en passe.
    """

    #: Délai d'un tour (`JARVIS_BRAIN_TIMEOUT_S`, comme aujourd'hui).
    DEFAULT_TIMEOUT_S = 600.0

    def __init__(self, *, config: AssistantModeConfig, runtime_root: Path, environ: Mapping[str, str] | None = None,
                 timeout_s: float = DEFAULT_TIMEOUT_S, timings: SymphoniaTimings | None = None,
                 clock: Callable[[], datetime] | None = None, jitter: Callable[[], float] | None = None,
                 barehands: BarehandsControl | None = None) -> None:
        self.base_url = str(config.symphonia_origin)
        self.timeout_s = float(timeout_s)
        self._timings = timings or SymphoniaTimings()
        self.connection = SymphoniaConnection(config, runtime_root=runtime_root, environ=environ,
                                              timings=self._timings, clock=clock, jitter=jitter, barehands=barehands)
        self._diagnostics: Any = _NullSink()
        #: Demandes d'arrêt lancées par une annulation, attendues (bornées) à la fermeture.
        self._stoppers: set[asyncio.Task[None]] = set()
        #: Tours de la personne en vol chez le PA : une annonce attend qu'ils soient rendus (`next_notices`).
        self._turns_in_flight = 0
        self._no_turn_in_flight = asyncio.Event()
        self._no_turn_in_flight.set()
        #: Attente de Voice par tour (clé : corrélation), tant que Speech n'a pas parlé (`_VoiceWait`).
        self._voice_waits: dict[str, _VoiceWait] = {}
        #: F4 : les tours de la personne arrivés pendant un tour du PA (`symphonia_followups`).
        self._followups = TurnFollowUps()

    # -- capacités optionnelles de Core -------------------------------------------------------------------

    def attach_diagnostics(self, sink) -> None:  # noqa: ANN001 - DiagnosticSink
        """Recevoir le journal de Core (capacité optionnelle sondée par `v2_app`)."""

        self._diagnostics = sink
        self.connection.attach_diagnostics(sink)

    def attach_core_tools(self, tools: CoreTools) -> None:
        """Recevoir le routeur d'outils de Core (capacité optionnelle sondée par `v2_app`) : capacités locales (§ 10)."""

        self.connection.attach_core_tools(tools)

    def attach_ui_scene(self, scene: Any, boards: Any, prefabs: Any = None) -> None:
        """Recevoir la scène, les Boards et les prefabs de Core (capacité optionnelle sondée par `v2_app`) : les
        capacités d'interface de l'UI Brain de Symphonia (tâche maestro-brains-v1, Slice 05)."""

        self.connection.attach_ui_scene(scene, boards, prefabs)

    async def next_notices(self) -> tuple[dict[str, object], ...]:
        """Ce que Voice doit savoir ou dire sans qu'on le lui demande, rendu à la boucle des relais de Core
        (`v2_app._brain_notice_loop`). Attend longuement ; ne lève que `CancelledError`. Jamais un tour : rien n'est
        renvoyé au PA, rien n'est compté comme les mots de la personne.

        Trois sources, une file :

        - **contexte discret** (publication `silent_context`, Slice 03) : une notice `channel: quiet_context`, que Core
          publie en `brain.context.requested` (jamais une parole) ; rendue AUSSITÔT, même pendant un tour ;
        - **parole de Speech** (`speak`, `verbatim`) : une parole `result` (même ordonnanceur, même coupure) dont le
          `work_id` porte la publication (`speech_publication:<voie>:<announcement_id>`) et dont l'emplacement de parole
          (`supersedes_key`) est celui du candidat corrigé ; échéance = `expires_at` ;
        - **annonce historique** (`delegated_mission_report`, prose du PA) : voie de compatibilité
          `_legacy_report_notices` (`docs/legacy/prose-mission-report-announcements.md`) ;
        - **question du grill** (`question_opened`, Slice 15) : une parole `result` dont le `work_id`
          (`question_opened:<announcement_id>`) dit à GPT-Live de la poser avec ses mots, jamais lue telle quelle
          (`_question_notice`).

        Les paroles (Speech, historiques, questions du grill) attendent qu'aucun tour de la personne ne soit en vol chez
        le PA, puis passent juste après sa réponse ; aucune ne coupe Maestro (seule une annonce `interrupt: true` le
        fait, ci-dessus).
        """

        connection = self.connection
        held = False
        while True:
            connection.notice_ready.clear()
            waits = connection.take_voice_waits()
            interrupts = connection.pending_interrupts()
            if waits or interrupts:
                # Attente de Voice (acquittement neutre, accusés réflexes) : rendue aussitôt, même pendant un tour en vol.
                # Slice 13 : un évènement de l'écran n'est jamais retenu par un tour en vol — la personne vient d'agir,
                # Maestro doit le savoir maintenant ; la Voix coupe sa phrase (même séquence qu'un barge-in) puis en prend acte.
                return (*waits, *(self._event_interrupt_notice(item) for item in interrupts))
            quiet, expired = connection.speech_inbox.take(connection.now(), include_spoken=False)
            self._log_expired(expired)
            if quiet:
                return tuple(self._quiet_notices(quiet))
            legacy_waiting = not connection.announcements_empty()
            spoken_waiting = legacy_waiting or connection.speech_inbox.has_pending
            if spoken_waiting and not self._turns_in_flight:
                ready, expired = connection.speech_inbox.take(connection.now(), include_spoken=True)
                self._log_expired(expired)
                announcements = connection.pending_announcements()
                notices = [*(self._question_notice(item) for item in announcements
                             if item.kind == ANNOUNCEMENT_KIND_QUESTION_OPENED),
                           *self._legacy_report_notices([item for item in announcements
                                                         if item.kind != ANNOUNCEMENT_KIND_QUESTION_OPENED]),
                           *(self._spoken_notice(item, connection.now()) for item in ready)]
                notices = [item for item in notices if item is not None]
                if notices:
                    return tuple(notices)
                continue
            if spoken_waiting and not held:
                held = True
                first = connection.peek_announcement_id()
                self._emit("announcement.held", "annonce du PA gardée : un tour de la personne est en vol",
                           data={"announcement_id": first})
            waits = [asyncio.ensure_future(connection.notice_ready.wait())]
            if spoken_waiting:
                waits.append(asyncio.ensure_future(self._no_turn_in_flight.wait()))
            try:
                await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for waiter in waits:
                    waiter.cancel()
                await asyncio.gather(*waits, return_exceptions=True)

    #: Une prise d'acte qui n'a pas pu être dite dans ce délai ne veut plus rien dire (la conversation a avancé).
    EVENT_INTERRUPT_TTL_S = 30.0

    def _event_interrupt_notice(self, item: Announcement) -> dict[str, object]:
        """Une annonce `interrupt: true` → une parole `result` de Core, `work_id` `event_interrupt:<annonce>`.

        Le `work_id` dit à la Voix de couper Maestro d'abord (`SpeechScheduler`, Slice 13) et à GPT-Live de prendre
        acte avec ses mots (`live_commentary`) ; le texte est le fait de Symphonia, jamais lu tel quel sur GPT-Live.
        """

        self._emit("announcement.relayed", "évènement de l'écran confié à la parole de Core (interruption)",
                   data={"announcement_id": item.announcement_id, "kind": item.kind, "chars": len(item.content),
                         "interrupt": True, "source_kind": item.source.kind if item.source is not None else None})
        question_id = _settled_question_id(item)
        return {"text": item.content, "kind": SpeechKind.RESULT.value,
                # La réponse à l'écran d'une question du grill occupe l'emplacement de cette question : sa prise d'acte
                # remplace la question pas encore commencée dans la file de la bouche (`SpeechRequest.supersedes`).
                "supersedes_key": question_slot_key(question_id) if question_id is not None else None,
                "ttl_s": self.EVENT_INTERRUPT_TTL_S, "work_id": event_interrupt_work_id(item.announcement_id)}

    def _question_notice(self, item: Announcement) -> dict[str, object]:
        """Une annonce `question_opened` (Slice 15) → une parole `result` de Core, `work_id` `question_opened:<annonce>`.

        Pas d'échéance : la question reste ouverte tant que la personne n'y a pas répondu (une réponse à l'écran arrive
        en `attention_settled`, qui coupe Maestro). Le `work_id` dit à GPT-Live de la poser avec ses mots
        (`live_commentary`, `LIVE_QUESTION_FRAME`) ; il ne coupe rien (`SpeechScheduler` ne le lit pas)."""

        self._emit("announcement.relayed", "question du grill confiée à la parole de Core (à poser, sans couper)",
                   data={"announcement_id": item.announcement_id, "kind": item.kind, "chars": len(item.content),
                         "source_kind": item.source.kind if item.source is not None else None,
                         "source_id": item.source.id if item.source is not None else None})
        slot = (question_slot_key(item.source.id) if item.source is not None and item.source.kind == "question"
                else None)
        return {"text": item.content, "kind": SpeechKind.RESULT.value, "supersedes_key": slot, "ttl_s": None,
                "work_id": question_opened_work_id(item.announcement_id)}

    def _legacy_report_notices(self, items: list[Announcement]) -> list[dict[str, object]]:
        """REPLI DÉCIDÉ (L7, `docs/legacy/prose-mission-report-announcements.md`) : la prose du PA
        (`delegated_mission_report`, Speech non lié) dite telle quelle, comme avant la Slice 03. Ce n'est plus une
        compatibilité provisoire : elle ne se retire qu'avec le repli « Speech non lié » lui-même."""

        for item in items:
            self._emit("announcement.relayed", "annonce du PA confiée à la parole de Core",
                       data={"announcement_id": item.announcement_id, "kind": item.kind, "chars": len(item.content)})
            if self.connection.speech_brain_bound is True:
                # Symphonia décide qui possède la voix : une prose reçue alors que Speech est liée vient d'un état plus
                # récent que le nôtre (rôle relu au plus toutes les 30 s). Rien n'est perdu (L8) ; on le dit.
                self._emit("announcement.legacy_while_bound", "prose du PA reçue alors que Speech semble liée : dite "
                           "(Symphonia fait foi sur l'état du rôle)", level="warning",
                           data={"announcement_id": item.announcement_id})
        return [{"text": item.content, "kind": SpeechKind.RESULT.value, "supersedes_key": None, "ttl_s": None,
                 "work_id": None} for item in items]

    def _quiet_notices(self, items: list[BridgeItem]) -> list[dict[str, object]]:
        by_id = {item.announcement_id: item for item in items}
        notices = []
        for text, ids in quiet_context_texts([(item.announcement_id, item.text) for item in items]):
            data = {"announcement_ids": ids, "candidate_ids": [by_id[aid].candidate_id for aid in ids]}
            self._emit("speech.relayed", "publication de Speech confiée au contexte discret de Voice",
                       data={**data, "delivery": "quiet", "chars": len(text)})
            notices.append({NOTICE_CHANNEL_KEY: NOTICE_CHANNEL_QUIET, "text": text, **data})
        return notices

    def _spoken_notice(self, item: BridgeItem, now: datetime) -> dict[str, object] | None:
        ttl = item.ttl_s(now)
        if ttl is not None and ttl < MIN_NOTICE_TTL_S:
            self._log_expired([item])
            return None
        data = {"announcement_id": item.announcement_id, "candidate_id": item.candidate_id,
                "delivery": item.delivery.value, "slot": item.slot, "chars": len(item.text)}
        self._emit("speech.relayed", "publication de Speech confiée à la parole de Core", data=data)
        return {"text": item.text, "kind": SpeechKind.RESULT.value, "supersedes_key": item.slot,
                "ttl_s": None if ttl is None else min(ttl, MAX_NOTICE_TTL_S), "work_id": item.work_id}

    def _log_expired(self, items: list[BridgeItem]) -> None:
        for item in items:
            self._emit("speech.expired", "publication de Speech échue avant d'être remise : jamais dite",
                       data={"announcement_id": item.announcement_id, "candidate_id": item.candidate_id,
                             "delivery": item.delivery.value})

    def attach_voice_ledger(self, ledger: Any) -> None:
        """Recevoir le registre vocal de Core (capacité optionnelle sondée par `v2_app`, Slice 03) : ce que Voice a
        réellement dit et entendu repart au Speech Brain (observations), jamais au PA."""

        ledger.add_observer(self.connection.observe_voice)

    def speech_briefing(self) -> str | None:
        """Le briefing permanent de Speech, pour une séance vocale neuve (capacité optionnelle lue par Core)."""

        return self.connection.opening_briefing(self.connection.now())

    def direct_answers_pending(self) -> list[tuple[str, str]]:
        """Capacité optionnelle lue par Core à l'ouverture d'une séance vocale (Slice 03) : les réponses directes du PA
        récentes que la voix n'a pas dites (séance close au moment de la réponse), `(corrélation, texte)`."""

        return self.connection.fresh_direct_answers(self.connection.now())

    def count_direct_answer_replay(self, correlation_id: str) -> None:
        self.connection.direct_answers.count_replay(correlation_id)

    def opens_by_voice(self) -> bool:
        """Capacité optionnelle lue par la garde d'accueil de Core : la voix accueille-t-elle sans le PA ?"""

        return self.connection.opens_by_voice()

    async def start_connection(self) -> None:
        """Établir la connexion au démarrage de Core, avant le premier tour (§ 4). Rend la main aussitôt."""

        self.connection.start()

    def assistant_status(self) -> dict[str, object]:
        """Le bloc `assistant` de `/v1/health` (§ 8). Ne lève jamais : `/v1/health` doit toujours répondre."""

        try:
            return self.connection.status().to_payload()
        except WireError as exc:
            # Jamais attendu : l'état est cohérent par construction. Publié dégradé plutôt que `/v1/health` cassé.
            self._diagnostics.emit(JOURNAL_PREFIX + "status_invalid", "état de connexion incohérent", level="error",
                                   data={"code": exc.code, "error": str(exc)[:300]})
            return {"mode": AssistantMode.SYMPHONIA.value, "connection": ConnectionState.DEGRADED.value,
                    "reason": DegradedReason.SYMPHONIA_ERROR.value,
                    "message": DEGRADED_MESSAGES[DegradedReason.SYMPHONIA_ERROR], "since": None,
                    "next_attempt_at": None, "attempts": 0, "symphonia_origin": self.base_url, "session_id": None,
                    "pa": None, "protocol_version": PROTOCOL_VERSION}

    async def close(self) -> None:
        """Fermer : demandes d'arrêt en vol (bornées), Maestro Session, session HTTP. Appelé par le composition root."""

        if self._stoppers:
            await asyncio.gather(*tuple(self._stoppers), return_exceptions=True)
        await self.connection.close()

    # -- le tour ------------------------------------------------------------------------------------------

    async def run_turn(self, turn: BrainTurnInput, state: BrainWorkingState, emit: BrainEventSink) -> BrainTurnResult:
        """Un tour complet chez le PA (§ 5) ; l'état de travail de Core ne part pas en V1 (§ 7).

        F4 (maestro-fluid-conversation S4, `symphonia_followups`) : un tour de la personne qui arrive pendant qu'un autre
        tourne chez le PA attend et part, fusionné avec ceux qui le suivent, dès que le tour en cours est rendu : le PA
        Home n'accepte qu'un tour à la fois, et ce que la personne ajoute n'est jamais perdu. Les tours de Core
        (accueil, réveil) et d'adressage incertain ne passent pas par la file.
        """

        if turn.source is BrainTurnSource.SYSTEM or turn.addressing is AddressingDecision.UNCERTAIN:
            return await self._run_turn_counted(turn, state, emit)
        ids = {"conversation_id": turn.conversation_id, "correlation_id": turn.correlation_id}
        if not self._followups.begin(turn):
            self._emit("followup_queued", "tour de la personne reçu pendant un tour du PA : il part derrière lui",
                       data={**ids, "running_correlation_id": self._followups.active_correlation(turn.conversation_id),
                             "waiting": self._followups.waiting_count(turn.conversation_id) + 1})
            verdict, value = await self._followups.park(turn)
            if verdict == "merged":
                self._emit("followup_merged", "tour fusionné avec le suivant : une seule demande part au PA",
                           data={**ids, "into_correlation_id": value})
                return BrainTurnResult(correlation_id=turn.correlation_id, status=BrainRunStatus.COMPLETED)
            turn = value
            self._emit("followup_started", "tour mis en attente parti au PA (fusionné avec ce qui l'a suivi)",
                       data={**ids, "chars": len(turn.text)})
        try:
            return await self._run_turn_counted(turn, state, emit)
        finally:
            self._followups.release(turn.conversation_id, turn.correlation_id)

    async def _run_turn_counted(self, turn: BrainTurnInput, state: BrainWorkingState, emit: BrainEventSink) -> BrainTurnResult:
        """Le tour lui-même, compté « en vol » jusqu'à son issue (réponse émise comprise) : une annonce du PA attend
        derrière (§ 6.5)."""

        self._turns_in_flight += 1
        self._no_turn_in_flight.clear()
        try:
            return await self._run_turn(turn, state, emit)
        finally:
            # L'attente de Voice ne survit au tour que si Speech en a reçu la voix (`_settle_success`) ; sinon (tour
            # annulé, réponse dite par Core) elle s'éteint avec lui.
            self._end_voice_wait(turn.correlation_id, "turn_ended", only_unkept=True)
            self._turns_in_flight -= 1
            if not self._turns_in_flight:
                self._no_turn_in_flight.set()

    async def _run_turn(self, turn: BrainTurnInput, state: BrainWorkingState, emit: BrainEventSink) -> BrainTurnResult:
        del state
        work_id = f"brain-turn:{turn.correlation_id}"
        ids = {"conversation_id": turn.conversation_id, "correlation_id": turn.correlation_id}
        launch_id = greeting_launch_id(turn.correlation_id) if turn.source is BrainTurnSource.SYSTEM else None
        if launch_id is not None:
            # L'accueil de lancement (§ 5.9) : le seul tour que Core ouvre lui-même et qui part au PA.
            return await self._run_greeting(turn, launch_id, work_id, emit)
        if turn.source is BrainTurnSource.SYSTEM:
            # Tour ouvert par Core lui-même (réveil de travail de fond, rappel d'agenda) : son texte est une consigne
            # interne, jamais une parole de la personne. Le transmettre l'écrirait comme un message de la personne
            # dans la conversation Home du PA. Non transmis en V1 (décision d'implémentation, § 5.8).
            self._emit("system_turn_dropped", "tour ouvert par Core non transmis au PA (V1)", data=ids)
            return BrainTurnResult(correlation_id=turn.correlation_id, status=BrainRunStatus.COMPLETED)
        if turn.addressing is AddressingDecision.UNCERTAIN:
            # § 5.6 : Symphonia n'a pas de convention « pas pour moi » ; le PA répondrait à une phrase captée à côté.
            # Décision D8 : la règle reste, mais la phrase n'est plus perdue en silence. `set_aside` fait consigner
            # `brain.turn.set_aside` par Core, et le Chat la montre avec « commencez par « Maestro » » ; rien n'est dit.
            reason = TurnSetAside.ADDRESS_UNCERTAIN
            self._emit("uncertain_dropped", "tour d'adressage incertain non transmis au PA (V1), montré au Chat",
                       data={**ids, "code": reason.value})
            return BrainTurnResult(correlation_id=turn.correlation_id, status=BrainRunStatus.COMPLETED,
                                   set_aside=reason)
        self.connection.start()
        usable = await self.connection.wait_usable(self._timings.connect_grace_s)
        if isinstance(usable, DegradedReason):
            # § 5.1 : aucune réponse locale. La phrase dit pourquoi, la classe stable le classe.
            failure = NOT_READY_FAILURE[usable]
            return await self._settle_failure(turn, work_id, failure, usable.value, emit)
        session, assistant = usable
        await emit.emit(BrainEvent(kind=BrainEventKind.ACCEPTED, conversation_id=turn.conversation_id,
                                   correlation_id=turn.correlation_id, work_id=work_id,
                                   public_summary=f"Demande transmise à {assistant.display_name}."))
        self._begin_voice_wait(turn)
        if turn.attachments:
            self._emit("attachments_dropped", "pièces jointes non transmises au PA (V1)", level="warning",
                       data={**ids, "count": len(turn.attachments)})
        dispatched: TurnDispatched | None = None
        try:
            dispatched = await self._dispatch(turn, session)
            self._emit("turn_dispatched", "tour transmis au PA",
                       data={**ids, "turn_id": dispatched.turn_id, "replayed": dispatched.replayed,
                             "session_id": dispatched.maestro_session_id, "pa_agent_id": assistant.agent_id})
            answer, owned = await self._follow(turn, dispatched)
        except asyncio.CancelledError:
            await self._stop_after_cancel(turn, dispatched)
            raise
        except _TurnFailed as failed:
            return await self._settle_failure(turn, work_id, failed.failure, failed.code, emit,
                                              turn_id=None if dispatched is None else dispatched.turn_id,
                                              speech_owned=failed.speech_owned)
        self._emit("turn_completed", "réponse du PA reçue",
                   data={**ids, "turn_id": dispatched.turn_id, "answer_chars": len(answer)})
        result = await self._settle_success(turn, work_id, answer, emit, speech_owned=owned)
        # Le serveur dit quel agent a servi le tour : un PA changé sur la page Home est relu (nom des bulles, roue).
        self.connection.refresh_assistant(dispatched.agent_id)
        return result

    async def _dispatch(self, turn: BrainTurnInput, session: MaestroSession, *,
                        greeting_launch: str | None = None) -> TurnDispatched:
        """`POST …/messages` (§ 5.2) : un rejeu après panne de transport, un après ré-enregistrement, écho exigé.

        `greeting_launch` : l'accueil de ce lancement (§ 5.9), `kind: "greeting"` et message vide ; le texte interne
        du tour de Core ne part jamais.
        """

        retried_transport = retried_session = False
        while True:
            try:
                body = (TurnDispatch.for_greeting(greeting_launch, session.session_id) if greeting_launch is not None
                        else TurnDispatch.for_turn(turn.text, turn.correlation_id, session.session_id))
            except WireError as exc:
                raise _TurnFailed(TurnFailure.TURN_REFUSED, exc.code) from None
            try:
                payload = await self.connection.call("POST", MESSAGES_PATH, json_body=body.to_payload(),
                                                     operation="dispatch")
                try:
                    return TurnDispatched.from_payload(payload, expected_session_id=session.session_id)
                except WireError as exc:
                    raise SymphoniaCallError.from_wire("dispatch", exc, 200) from None
            except SymphoniaCallError as error:
                if error.transport and not retried_transport:
                    # Même `client_request_id` : le serveur rejoue, il ne lance jamais deux tours.
                    retried_transport = True
                    self._emit("dispatch_retry", "envoi du tour sans réponse : un nouvel essai, même clé",
                               level="warning", data={"correlation_id": turn.correlation_id, **error.log_data()})
                    continue
                if error.reaction is RefusalReaction.REREGISTER and not retried_session:
                    retried_session = True
                    usable = await self.connection.reregister(error, self._timings.connect_grace_s)
                    if isinstance(usable, DegradedReason):
                        raise _TurnFailed(NOT_READY_FAILURE[usable], error.code) from None
                    session = usable[0]
                    continue
                raise _TurnFailed(self._failure_of(error), error.code) from None

    # -- l'accueil de lancement (§ 5.9, tâche maestro-hands-welcome-open-pages, Slice 03) -------------------

    async def _run_greeting(self, turn: BrainTurnInput, launch_id: str, work_id: str,
                            emit: BrainEventSink) -> BrainTurnResult:
        """Le tour d'accueil : `kind: "greeting"` au PA, sa réponse dite et écrite comme une réponse ordinaire.

        Différences avec un tour de la personne : rien n'est dit si l'accueil n'aboutit pas (personne n'a rien
        demandé : une phrase d'erreur à l'ouverture serait du bruit) ; l'échec est un `FAILED` sans texte (Core ne
        prononce rien sans texte rédigé, Décision 14) et une ligne `greeting_failed` au journal, avec son code.
        """

        ids = {"conversation_id": turn.conversation_id, "correlation_id": turn.correlation_id, "launch_id": launch_id}
        if turn.text == OPENING_BY_VOICE_TURN_TEXT:
            return await self._open_by_voice(turn, launch_id, work_id, emit)
        self.connection.start()
        usable = await self.connection.wait_usable(self._timings.connect_grace_s)
        if isinstance(usable, DegradedReason):
            return await self._greeting_unsent(turn, work_id, NOT_READY_FAILURE[usable], usable.value, emit)
        session, assistant = usable
        await emit.emit(BrainEvent(kind=BrainEventKind.ACCEPTED, conversation_id=turn.conversation_id,
                                   correlation_id=turn.correlation_id, work_id=work_id,
                                   public_summary=f"Accueil demandé à {assistant.display_name}."))
        dispatched: TurnDispatched | None = None
        try:
            dispatched = await self._dispatch(turn, session, greeting_launch=launch_id)
            self._emit("greeting_dispatched", "accueil de lancement transmis au PA",
                       data={**ids, "turn_id": dispatched.turn_id, "replayed": dispatched.replayed,
                             "session_id": dispatched.maestro_session_id, "pa_agent_id": assistant.agent_id})
            answer, owned = await self._follow(turn, dispatched)
        except asyncio.CancelledError:
            await self._stop_after_cancel(turn, dispatched)
            raise
        except _TurnFailed as failed:
            return await self._greeting_unsent(turn, work_id, failed.failure, failed.code, emit,
                                               turn_id=None if dispatched is None else dispatched.turn_id)
        self._emit("greeting_completed", "accueil du PA reçu",
                   data={**ids, "turn_id": dispatched.turn_id, "answer_chars": len(answer)})
        result = await self._settle_success(turn, work_id, answer, emit, speech_owned=owned)
        self.connection.refresh_assistant(dispatched.agent_id)
        return result

    async def _open_by_voice(self, turn: BrainTurnInput, launch_id: str, work_id: str,
                             emit: BrainEventSink) -> BrainTurnResult:
        """Speech tient la voix : la voix accueille tout de suite, d'elle-même, à partir du contexte d'ouverture qu'elle a
        reçu en briefing. Aucun tour n'est confié au PA ; la seule parole est `speech_opening:<launch_id>` (cadre
        `LIVE_OPENING_FRAME` sur GPT-Live). Rien n'est écrit au Chat par ce tour : ce que la voix dit y arrive par son registre."""

        await emit.emit(BrainEvent(kind=BrainEventKind.ACCEPTED, conversation_id=turn.conversation_id,
                                   correlation_id=turn.correlation_id, work_id=work_id,
                                   public_summary="Ouverture par la voix."))
        opening_id = opening_work_id(launch_id)
        await emit.emit(BrainEvent(
            kind=BrainEventKind.SPEECH, conversation_id=turn.conversation_id, correlation_id=turn.correlation_id,
            work_id=work_id,
            speech=SpeechRequest(conversation_id=turn.conversation_id, text=OPENING_TEXT, kind=SpeechKind.RESULT,
                                 priority=SpeechPriority.HIGH, correlation_id=turn.correlation_id,
                                 work_id=opening_id, supersedes_key=opening_id)))
        recap = self.connection.voice_recap
        self._emit("greeting_opened_by_voice", "accueil de lancement dit par la voix : aucun tour confié au PA",
                   data={"conversation_id": turn.conversation_id, "correlation_id": turn.correlation_id,
                         "launch_id": launch_id, "work_id": opening_id,
                         "recap_bytes": 0 if recap is None else len(recap.text.encode("utf-8")),
                         "raised_note_ids": [] if recap is None else list(recap.raised_note_ids)})
        return BrainTurnResult(correlation_id=turn.correlation_id, status=BrainRunStatus.COMPLETED)

    async def _greeting_unsent(self, turn: BrainTurnInput, work_id: str, failure: TurnFailure, code: str,
                               emit: BrainEventSink, *, turn_id: str | None = None) -> BrainTurnResult:
        """Accueil non abouti : `FAILED` sans phrase (rien n'est dit ni écrit au Chat), la cause au journal."""

        # `maestro_greeting_already_sent` : le serveur a déjà accueilli cette Maestro Session — un fait, pas une panne.
        expected = code == "maestro_greeting_already_sent"
        self._emit("greeting_failed", "accueil de lancement non servi par le PA", level="info" if expected else "warning",
                   data={"conversation_id": turn.conversation_id, "correlation_id": turn.correlation_id,
                         "turn_id": turn_id, "error_class": failure.value, "code": code})
        await emit.emit(BrainEvent(kind=BrainEventKind.FAILED, conversation_id=turn.conversation_id,
                                   correlation_id=turn.correlation_id, work_id=work_id, error=failure.value))
        return BrainTurnResult(correlation_id=turn.correlation_id, status=BrainRunStatus.FAILED, error=failure.value)

    async def _follow(self, turn: BrainTurnInput, dispatched: TurnDispatched) -> tuple[str, bool]:
        """Sonder l'issue (§ 5.3) jusqu'au délai du tour (§ 5.4) : tout de suite, puis chaque `turn_poll_interval_s`.

        Le premier sondage part sans attendre (PM-D3, Slice 01 maestro-latency) : dormir
        d'abord ajoutait jusqu'à une seconde à une issue déjà prête (refus, rejeu, PA
        très rapide). La cadence des suivants ne change pas (« about once a second »,
        contrat Symphonia), donc leur phase non plus : pour un tour plus long qu'une
        seconde, l'attente résiduelle due au sondage reste de 0 à 1 s (0,5 s en moyenne).
        """

        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.timeout_s
        unreachable_since: float | None = None
        path = f"{MESSAGES_PATH}/{quote(dispatched.turn_id, safe='')}"
        first_poll = True
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                await self._request_stop(turn, dispatched, cause="timeout")
                raise _TurnFailed(TurnFailure.TURN_TIMEOUT, "turn_timeout")
            if not first_poll:
                await asyncio.sleep(min(self._timings.turn_poll_interval_s, remaining))
                if loop.time() >= deadline:
                    continue
            first_poll = False
            try:
                # Borné par ce qui reste du délai du tour : un sondage bloqué ne le prolonge pas.
                payload = await self.connection.call(
                    "GET", path, operation="turn_poll",
                    timeout_s=max(1.0, min(self._timings.request_timeout_s, deadline - loop.time())))
                try:
                    outcome = TurnOutcome.from_payload(payload)
                except WireError as exc:
                    raise SymphoniaCallError.from_wire("turn_poll", exc, 200) from None
            except SymphoniaCallError as error:
                if error.transport or error.reason is DegradedReason.SYMPHONIA_UNREACHABLE:
                    # Coupure passagère : le tour continue chez Symphonia ; abandon au-delà de la fenêtre de reprise.
                    unreachable_since = unreachable_since if unreachable_since is not None else loop.time()
                    if loop.time() - unreachable_since < self._timings.reconnect_window_s:
                        continue
                raise _TurnFailed(self._failure_of(error), error.code) from None
            unreachable_since = None
            if outcome.status is TurnStatus.PENDING:
                continue
            if outcome.status is TurnStatus.DONE:
                return (outcome.answer or "").strip(), outcome.speech_owned
            failure = outcome.failure or TurnFailure.TURN_FAILED
            # Le code du serveur va au journal, jamais dans la parole (§ 5.3).
            self._emit("turn_failed_remote", "le tour a échoué chez Symphonia", level="warning",
                       data={"conversation_id": turn.conversation_id, "correlation_id": turn.correlation_id,
                             "turn_id": dispatched.turn_id, "code": outcome.error_code,
                             "error": _redact(outcome.error_message or "")[:300]})
            raise _TurnFailed(failure, str(outcome.error_code), speech_owned=outcome.speech_owned)

    def _failure_of(self, error: SymphoniaCallError) -> TurnFailure:
        """Classe stable d'un tour pour un appel en échec ; la connexion apprend ce qui la concerne (`report`)."""

        if error.transport:
            return TurnFailure.NOT_READY_UNREACHABLE
        if error.reaction is RefusalReaction.TURN_LOST:
            return TurnFailure.TURN_LOST
        turn_level = (error.reason is DegradedReason.SYMPHONIA_ERROR and error.status is not None
                      and 400 <= error.status < 500)
        if error.reaction is RefusalReaction.DEGRADE and error.reason is not None and not turn_level:
            self.connection.report(error)
            return NOT_READY_FAILURE[error.reason]
        # Un refus propre à CE tour (4xx hors table, ré-enregistrement déjà tenté) : la connexion n'est pas en cause.
        return TurnFailure.TURN_REFUSED

    async def _request_stop(self, turn: BrainTurnInput, dispatched: TurnDispatched, *, cause: str) -> None:
        """`POST …/stop` pour CE tour (`turn_id` : jamais un tour tapé sur la page Home), borné ; ne lève pas."""

        data = {"conversation_id": turn.conversation_id, "correlation_id": turn.correlation_id,
                "turn_id": dispatched.turn_id, "cause": cause}
        try:
            payload = await self.connection.call(
                "POST", STOP_PATH, json_body=TurnStop(dispatched.conversation_id, dispatched.turn_id).to_payload(),
                timeout_s=self._timings.stop_timeout_s, operation="stop")
        except SymphoniaCallError as error:
            self._emit("turn_stop_failed", "arrêt du tour chez Symphonia impossible", level="warning",
                       data={**data, **error.log_data()})
            return
        stop = payload.get("turn_stop") if isinstance(payload.get("turn_stop"), dict) else {}
        self._emit("turn_stop_requested", "arrêt du tour demandé à Symphonia",
                   data={**data, "outcome": stop.get("outcome") if isinstance(stop.get("outcome"), str) else None})

    async def _stop_after_cancel(self, turn: BrainTurnInput, dispatched: TurnDispatched | None) -> None:
        """Annulation par Core (§ 5.5) : arrêt borné et protégé de l'annulation, puis l'appelant relance."""

        ids = {"conversation_id": turn.conversation_id, "correlation_id": turn.correlation_id}
        if dispatched is None:
            # Sans `turn_id`, un arrêt pourrait viser un tour de la page Home : aucun n'est demandé.
            self._emit("turn_cancelled", "tour annulé avant sa transmission confirmée : aucun arrêt demandé",
                       level="warning", data=ids)
            return
        self._emit("turn_cancelled", "tour annulé par Core : arrêt demandé à Symphonia",
                   data={**ids, "turn_id": dispatched.turn_id})
        stopper = asyncio.create_task(self._request_stop(turn, dispatched, cause="cancelled"),
                                      name="jarvis-symphonia-turn-stop")
        self._stoppers.add(stopper)
        stopper.add_done_callback(self._stoppers.discard)
        try:
            await asyncio.shield(stopper)
        except asyncio.CancelledError:
            pass  # argued: a second cancellation leaves the bounded stop running; close() awaits it

    def _speech_owns(self, flagged: bool, turn: BrainTurnInput, *, outcome: str) -> bool:
        """Speech possède-t-elle la voix de ce tour ? Le drapeau du serveur ET le rôle lié (L1 / L7).

        Un drapeau sans rôle lié (Speech tombée entre-temps) n'ôte pas la parole à Core : la personne doit entendre la
        réponse, c'est le repli documenté, tracé en avertissement."""

        if not flagged:
            return False
        if self.connection.speech_brain_bound is True:
            return True
        self._emit("turn.speech_owned_unbound", "drapeau speech_owned reçu alors que Speech n'est plus liée : Core dit "
                   "le tour lui-même", level="warning",
                   data={"conversation_id": turn.conversation_id, "correlation_id": turn.correlation_id,
                         "outcome": outcome})
        return False

    async def _settle_success(self, turn: BrainTurnInput, work_id: str, answer: str,
                              emit: BrainEventSink, *, speech_owned: bool = False) -> BrainTurnResult:
        owned = self._speech_owns(speech_owned, turn, outcome="done")
        # `speech_pending` : la voix (l'orbe) attend la parole de Speech, elle ne repasse pas à l'attente à la fin du tour.
        await emit.emit(BrainEvent(kind=BrainEventKind.COMPLETED, conversation_id=turn.conversation_id,
                                   correlation_id=turn.correlation_id, work_id=work_id, public_summary=answer,
                                   speech_pending=owned))
        if owned:
            # Speech pour tout (L1, L4) : le texte du PA est pour l'écran et l'historique (COMPLETED ci-dessus), jamais
            # une parole. La voix de ce tour est le briefing de Speech ; l'attente de Voice (accusés) continue jusque-là.
            self._emit("turn.speech_owned", "tour rendu sans parole de Core : le briefing de Speech le dira",
                       data={"conversation_id": turn.conversation_id, "correlation_id": turn.correlation_id,
                             "outcome": "done", "answer_chars": len(answer)})
            self._keep_voice_wait(turn.correlation_id)
            return BrainTurnResult(correlation_id=turn.correlation_id, status=BrainRunStatus.COMPLETED,
                                   public_summary=answer)
        if answer:
            # Réponse directe (Slice 03, F2) : un tour de la voix, Speech liée — la voix la dit tout de suite avec ses mots
            # (`direct_answer:<corrélation>`, cadre `LIVE_DIRECT_FRAME`) ; Speech la reçoit après coup en contexte. Gardée
            # jusqu'à ce que la voix l'ait dite (séance close → rejouée à l'ouverture suivante). Sinon, le chemin d'avant.
            direct = turn.source is BrainTurnSource.REALTIME and self.connection.speech_brain_bound is True
            speech_work = direct_answer_work_id(turn.correlation_id) if direct else work_id
            if direct:
                self.connection.direct_answers.hold(turn.correlation_id, answer, self.connection.now())
                self._emit("turn.direct_answer", "réponse du PA remise à la voix, dite tout de suite",
                           data={"conversation_id": turn.conversation_id, "correlation_id": turn.correlation_id,
                                 "answer_chars": len(answer), "work_id": speech_work})
            await emit.emit(BrainEvent(
                kind=BrainEventKind.SPEECH, conversation_id=turn.conversation_id, correlation_id=turn.correlation_id,
                work_id=work_id,
                speech=SpeechRequest(conversation_id=turn.conversation_id, text=answer, kind=public_answer_kind(answer),
                                     priority=SpeechPriority.HIGH, correlation_id=turn.correlation_id,
                                     work_id=speech_work, supersedes_key=work_id)))
        return BrainTurnResult(correlation_id=turn.correlation_id, status=BrainRunStatus.COMPLETED,
                               public_summary=answer)

    async def _settle_failure(self, turn: BrainTurnInput, work_id: str, failure: TurnFailure, code: str,
                              emit: BrainEventSink, *, turn_id: str | None = None,
                              speech_owned: bool = False) -> BrainTurnResult:
        """Parole d'erreur puis `FAILED` à classe stable : la personne entend pourquoi, rien ne répond à la place.

        Exception (Speech pour tout) : un échec que Symphonia a rendu avec `speech_owned` a un compte rendu chez Speech,
        qui le dira ; Core ne parle alors pas. Toute autre panne (Symphonia injoignable, refusée, sans drapeau) n'a aucun
        compte rendu possible : la phrase d'erreur de Core reste, la personne doit entendre que rien n'a marché."""

        speech = failure_speech(failure)
        self._emit("turn_failed", "tour non servi par le PA", level="warning",
                   data={"conversation_id": turn.conversation_id, "correlation_id": turn.correlation_id,
                         "turn_id": turn_id, "error_class": failure.value, "code": code})
        if self._speech_owns(speech_owned, turn, outcome="failed"):
            self._emit("turn.speech_owned", "tour échoué rendu sans parole de Core : le briefing de Speech le dira",
                       level="warning", data={"conversation_id": turn.conversation_id,
                                              "correlation_id": turn.correlation_id, "outcome": "failed",
                                              "error_class": failure.value})
            self._keep_voice_wait(turn.correlation_id)
            await emit.emit(BrainEvent(kind=BrainEventKind.FAILED, conversation_id=turn.conversation_id,
                                       correlation_id=turn.correlation_id, work_id=work_id, public_summary=speech,
                                       error=failure.value, speech_pending=True))
            return BrainTurnResult(correlation_id=turn.correlation_id, status=BrainRunStatus.FAILED,
                                   error=failure.value)
        await emit.emit(BrainEvent(
            kind=BrainEventKind.SPEECH, conversation_id=turn.conversation_id, correlation_id=turn.correlation_id,
            work_id=work_id,
            speech=SpeechRequest(conversation_id=turn.conversation_id, text=speech, kind=SpeechKind.ERROR,
                                 priority=SpeechPriority.HIGH, correlation_id=turn.correlation_id, work_id=work_id,
                                 supersedes_key=work_id)))
        await emit.emit(BrainEvent(kind=BrainEventKind.FAILED, conversation_id=turn.conversation_id,
                                   correlation_id=turn.correlation_id, work_id=work_id, public_summary=speech,
                                   error=failure.value))
        return BrainTurnResult(correlation_id=turn.correlation_id, status=BrainRunStatus.FAILED, error=failure.value)

    # -- l'attente de Voice : acquittement neutre et accusés réflexes (Speech pour tout, L6) --------------------------

    def _begin_voice_wait(self, turn: BrainTurnInput) -> None:
        """Un tour de la voix part chez le PA alors que Speech possède la voix : Voice reçoit un acquittement NEUTRE
        (contexte discret, aucun mot de Task) et, tant que Speech n'a rien publié, UN accusé réflexe de ses mots après
        `reflex_ack_delay_s`, au plus un « toujours là-dessus » après `still_on_it_delay_s`. Speech non liée : rien
        (le chemin d'aujourd'hui, L7). Tour tapé ou de Core : rien (aucune voix n'attend)."""

        connection = self.connection
        if turn.source is not BrainTurnSource.REALTIME or connection.speech_brain_bound is not True:
            return
        correlation = turn.correlation_id
        if correlation in self._voice_waits:
            return
        wait = _VoiceWait(correlation, baseline=connection.speech_inbox.received)
        self._voice_waits[correlation] = wait
        connection.push_voice_wait({NOTICE_CHANNEL_KEY: NOTICE_CHANNEL_QUIET, "text": NEUTRAL_ACK_TEXT})
        self._emit("ack.neutral", "acquittement neutre remis à Voice : la demande est partie, un briefing suivra",
                   data={"conversation_id": turn.conversation_id, "correlation_id": correlation})
        wait.task = asyncio.create_task(self._voice_wait_run(wait, turn.conversation_id),
                                        name="jarvis-symphonia-voice-wait")

    async def _voice_wait_run(self, wait: _VoiceWait, conversation_id: str) -> None:
        timings, connection = self._timings, self.connection
        ids = {"conversation_id": conversation_id, "correlation_id": wait.correlation_id}
        loop = asyncio.get_running_loop()
        started = loop.time()
        window = connection.briefing_deadline_s + REFLEX_WINDOW_GRACE_S
        delays = (timings.reflex_ack_delay_s, timings.still_on_it_delay_s)
        try:
            for index, delay in enumerate(delays):
                # La fenêtre du briefing borne l'accusé : le « toujours dessus » (index 1) est justement ce qui se dit
                # quand le briefing tarde, après une longue attente (la voix en juge le silence, `reflex_wanted`).
                if delay <= 0 or (index == 0 and delay > window):
                    self._emit("ack.suppressed", "accusé réflexe non prévu : délai nul ou hors de l'échéance du briefing",
                               data={**ids, "index": index, "reason": "not_configured"})
                    return
                await asyncio.sleep(max(0.0, started + delay - loop.time()))
                if connection.speech_inbox.received > wait.baseline:
                    # Speech a parlé (briefing, `progress` compris) : l'accusé réflexe n'a plus lieu d'être.
                    self._emit("ack.suppressed", "accusé réflexe supprimé : Speech a déjà publié", data={
                        **ids, "index": index, "reason": "briefing_arrived",
                        "elapsed_ms": round((loop.time() - started) * 1000)})
                    return
                if connection.speech_brain_bound is not True:
                    self._emit("ack.suppressed", "accusé réflexe supprimé : Speech n'est plus liée",
                               data={**ids, "index": index, "reason": "speech_unbound"})
                    return
                connection.push_voice_wait({
                    "text": REFLEX_TEXTS[index], "kind": SpeechKind.ACK.value,
                    "supersedes_key": reflex_slot(wait.correlation_id),
                    "ttl_s": max(MIN_NOTICE_TTL_S, REFLEX_TTL_S), "work_id": reflex_work_id(wait.correlation_id, index)})
                self._emit("ack.reflex_said", "accusé réflexe remis à la parole de Core (contenu vide : Voice l'exprime "
                           "avec ses mots)", data={**ids, "index": index,
                                                   "elapsed_ms": round((loop.time() - started) * 1000)})
        except asyncio.CancelledError:
            raise
        finally:
            if self._voice_waits.get(wait.correlation_id) is wait:
                del self._voice_waits[wait.correlation_id]

    def _keep_voice_wait(self, correlation_id: str) -> None:
        wait = self._voice_waits.get(correlation_id)
        if wait is not None:
            wait.keep = True

    def _end_voice_wait(self, correlation_id: str, reason: str, *, only_unkept: bool = False) -> None:
        wait = self._voice_waits.get(correlation_id)
        if wait is None or (only_unkept and wait.keep):
            return
        del self._voice_waits[correlation_id]
        if wait.task is not None and not wait.task.done():
            wait.task.cancel()
            self._emit("ack.suppressed", "attente de Voice close : plus d'accusé réflexe", data={
                "correlation_id": correlation_id, "reason": reason})

    def _emit(self, kind: str, message: str, *, level: str = "info", data: dict[str, object] | None = None) -> None:
        self._diagnostics.emit(JOURNAL_PREFIX + kind, message, level=level, data=data or {})


@dataclass(slots=True)
class _VoiceWait:
    """L'attente de Voice d'un tour confié au PA : la tâche des accusés, et si elle survit au tour (`keep`)."""

    correlation_id: str
    baseline: int
    keep: bool = False
    task: asyncio.Task[None] | None = None


__all__ = [
    "ACTION_UNAVAILABLE_CODE", "JOURNAL_PREFIX", "SymphoniaCallError", "SymphoniaConnection",
    "SymphoniaPersonalAssistantBrainBackend", "SymphoniaTimings",
]
