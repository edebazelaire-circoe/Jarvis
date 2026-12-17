from __future__ import annotations

import asyncio
import math
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable

from jarvis.core.v2_services import SystemClock
from jarvis.domain.errors import ConfigurationError
from jarvis.domain.explicit_address import ExplicitAddressSource
from jarvis.domain.speaker import (
    AuthorizationStatus,
    ConversationAuthorization,
    ConversationAuthorizationError,
    VerifierAvailability,
    assess_authorization,
)
from jarvis.domain.v2 import AddressingDecision, VoiceLifecycleState
from jarvis.domain.voice_frontend import FrontendState, VoiceOperationResult, VoiceOperationStatus
from jarvis.domain.voice_greeting import greeting_text
from jarvis.domain.voice_rest import RestLevel
from jarvis.ports.v2 import Clock, RealtimeSession, WakeWordBackend, supports_output_control
from jarvis.protocol.client import CoreProtocolError, LocalCoreClient
from jarvis.adapters.wakeword_own_stream import is_speech_label
from jarvis.runtime.completion_watch import CompletionWatcher
from jarvis.runtime.journal import RuntimeJournal
from jarvis.runtime.interaction_mode_observer import InteractionModeObserver, follow_core_mode
from jarvis.runtime.speech_scheduler import SpeechScheduler
from jarvis.runtime.maestro_captions import MaestroCaptions
from jarvis.runtime.visual_signals import VisualSignalBus
from jarvis.v2_config import VoiceArchitecture


#: Rebind de Board (Slice 04b) : temps laissé à la parole de l'ancien Board
#: (ce qui joue et ce qui était déjà en file) avant de fermer la session.
BOARD_REBIND_DRAIN_S = 6.0
#: Parole détectée en IDLE : laisser « Hey Jarvis » finir de se prononcer avant de rouvrir,
#: le mot d'éveil prend toujours le pas (il passe par `_wake_and_activate`, avec accueil).
SPEECH_WAKE_GRACE_S = 1.0
#: Un point sûr de fermeture (rien ne parle, rien n'est en vol) qui ne vient pas ne retient
#: pas la séance plus longtemps : au-delà, l'inactivité l'emporte.
IDLE_SAFE_POINT_MAX_S = 15.0
#: Une question posée dont JARVIS n'a pas encore commencé la réponse n'est pas du silence : la séance
#: n'est pas fermée dans ce délai après la fin de la parole de l'utilisateur. Fermer pendant que le
#: fournisseur prépare sa réponse perdait la réponse, et la fermeture n'était plus confirmée.
IDLE_AWAIT_REPLY_S = 12.0
#: Une fermeture fournisseur que ni Voice ni le réapeur de Core n'ont confirmée au bout de ce délai est
#: constatée fermée à la place de l'utilisateur (le bouton « CONFIRMER : SESSION FERMÉE » du Control Center) :
#: le websocket est coupé de notre côté, et l'index « une seule session Live non résolue » de Core empêche toute
#: ouverture tant que l'ancienne n'est pas soldée. Sans cela une fermeture ratée bloquait la voix pour de bon.
UNCONFIRMED_CLOSE_ACK_AFTER_S = 8.0

def _visual_source() -> str:
    """S9 (supervision, logging only): the two callers above `_visual`, e.g. `_on_brain_work>_dispatch`."""

    try:
        frame, names = sys._getframe(2), []
        while frame is not None and len(names) < 2:
            names.append(frame.f_code.co_name)
            frame = frame.f_back
        return ">".join(names)
    except Exception:  # noqa: BLE001 - evidence only
        return ""


def activation_source_for_label(label: object, *, manual_key: str = "f9") -> ExplicitAddressSource | None:
    """UN seul endroit où l'étiquette d'un détecteur devient une source d'activation.

    Les détecteurs rendent une étiquette : le nom de la touche manuelle (`f9`,
    ou la touche réglée) ou le mot d'éveil (`jarvis`). On la ramène au
    vocabulaire existant (`ExplicitAddressSource`), sans en créer un second ni
    un `keyboard_f9`. La source est de la **métadonnée de trace** : aucune
    branche de comportement n'en dépend (Slice 06). Étiquette vide ou non
    textuelle : `None` (source inconnue, jamais devinée).
    """

    if not isinstance(label, str) or not label.strip():
        return None
    if label.strip().casefold() == str(manual_key).strip().casefold():
        return ExplicitAddressSource.MANUAL_KEY
    return ExplicitAddressSource.WAKE_WORD


def detection_measures(raw: object) -> dict[str, object]:
    """Fournisseur, score et seuil d'une détection, tels que le détecteur les a mesurés.

    Des scalaires seulement : un nombre non fini (NaN, infini), un booléen ou un
    texte à la place d'un nombre sont omis, pour que le journal reste du JSON
    valide. Un détecteur qui ne mesure rien (touche, Porcupine) rend `{}`.
    """

    if not isinstance(raw, dict):
        return {}
    measures: dict[str, object] = {}
    provider = raw.get("provider")
    if isinstance(provider, str) and provider:
        measures["provider"] = provider[:64]
    for key in ("score", "threshold"):
        value = raw.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            try:
                if math.isfinite(value):
                    measures[key] = round(float(value), 4)
            except (OverflowError, ValueError):
                pass
    return measures


class UsefulActivityTracker:
    """Délai d'activité utile d'une session ACTIVE.

    `timeout_s <= 0` désactive le délai : la session ne rend alors la main que
    sur la touche de réveil, un mute vocal ou une panne irrécupérable.
    """

    def __init__(self, *, timeout_s: float, clock: Clock | None = None) -> None:
        self.timeout_s = timeout_s
        self.clock = clock or SystemClock()
        self._last_useful = self.clock.now()

    @property
    def enabled(self) -> bool:
        return self.timeout_s > 0

    def reset(self, decision: AddressingDecision = AddressingDecision.ADDRESSED) -> None:
        if decision is AddressingDecision.ADDRESSED:
            self._last_useful = self.clock.now()

    def expired(self) -> bool:
        if not self.enabled:
            return False
        return (self.clock.now() - self._last_useful).total_seconds() >= self.timeout_s

    def remaining_seconds(self) -> float | None:
        if not self.enabled:
            return None
        elapsed = (self.clock.now() - self._last_useful).total_seconds()
        return max(0.0, self.timeout_s - elapsed)


@dataclass(slots=True)
class VoiceRuntimeState:
    state: VoiceLifecycleState = VoiceLifecycleState.BACKGROUND
    conversation_id: str | None = None


#: 404 de `GET /v1/sessions/current` qui veulent dire « pas de Sessions ici » :
#: route absente (Core antérieur, 404 texte -> `http_error`) ou aucune Session
#: ouverte. `binding_not_found` n'en fait pas partie (base abîmée : levée).
SESSION_UNSUPPORTED_CODES = frozenset({"http_error", "session_not_found"})
#: Rapport du canal vocal (unified-chat Slice 04) : à chaque tic de supervision,
#: et, borné plus court, à l'entrée en CONNECTING avant l'ouverture du micro.
VOICE_CHANNEL_REPORT_TIMEOUT_S = 2.0
VOICE_CHANNEL_CONNECTING_TIMEOUT_S = 0.5

class PersistentVoiceRuntime:
    """Wake/background lifecycle. Core is never stopped by mute or inactivity.

    Deux architectures cohabitent, choisies par `voice_arch` (Décision 20) :

    - `LEGACY` : un appui de réveil, un tour, retour au fond dès que la réponse
      est terminée. Le micro est fermé au moment où le fournisseur clôt le tour,
      donc les haut-parleurs ne peuvent jamais nourrir le VAD suivant.
    - `CONTINUOUS_BRAIN` : une session ACTIVE couvre plusieurs tours. Seuls un
      mute explicite (touche de réveil ou « Jarvis mute »), le délai d'activité
      utile — sauf s'il vaut 0 — ou une panne irrécupérable ramènent au fond (Décisions 08 et 09). Le micro reste ouvert entre les
      tours ; l'écho acoustique (spec §11) est traité par la capture duplex
      que fournit `capture_factory` (`jarvis/audio/duplex.py`). `LEGACY`
      reste le repli half-duplex.

    Écouter, parler et travailler restent des projections d'activité : elles ne
    sont jamais encodées comme des états de `VoiceLifecycleState`.
    """

    def __init__(
        self,
        *,
        wakeword: WakeWordBackend,
        core: LocalCoreClient,
        realtime_factory: Callable[[dict[str, object]], Awaitable[RealtimeSession]],
        active_timeout_s: float = 90.0,
        clock: Clock | None = None,
        signals: VisualSignalBus | None = None,
        journal: RuntimeJournal | None = None,
        audio_input_device: int | str | None = None,
        audio_output_device: int | str | None = None,
        auto_turn: bool = False,
        claude=None,
        input_sample_rate: int = 24000,
        output_sample_rate: int = 24000,
        voice_arch: VoiceArchitecture = VoiceArchitecture.LEGACY,
        capture_factory: Callable[[], object] | None = None,
        reflex_delay_s: float = 0.0,
        reflex_require_work: bool = False,
        engagement_window_s: float = 30.0,
        authorization: ConversationAuthorization | None = None,
        authorization_error: ConversationAuthorizationError | None = None,
        echo_cancellation: bool | None = None,
        conversation_architecture=None,
        conversation_model: str | None = None,
        configuration_id: str | None = None,
        initial_conversation_id: str | None = None,
        switch_handoff: dict[str, object] | None = None,
        switch_bus=None,
        metric_recorder_factory: Callable[[], object] | None = None,
        conversation_events=None,
        presentation_audio=None,
        presentation=None,
        barge_in_decider: str = "provider",
        core_token_file: Path | None = None,
        manual_wake_key: str = "f9",
        greet_on_first_wake: bool = False,
        sleep_timeout_s: float | None = None,
        idle_speech_wake: bool = True,
        visible_sleep: bool = False,
        evidence_store=None,
    ) -> None:
        self.voice_arch = voice_arch
        #: Maestro (mode assistant) : la veille se voit. Quand il faut redire « Maestro » pour être entendu —
        #: séance au fond, ou séance ouverte hors fenêtre d'engagement —, l'orbe est grise (`sleep`), jamais le
        #: bleu de l'écoute active (cartes du 7 décembre 2026). Faux : le rendu d'avant (`idle` / `waiting`).
        self.visible_sleep = bool(visible_sleep)
        #: Preuve locale des tours envoyés au cerveau (`jarvis/runtime/voice_evidence.py`), ou None (coupée).
        self.evidence_store = evidence_store
        # Deux niveaux de repos (`jarvis/domain/voice_rest.py`) : IDLE (micro local, la parole
        # rouvre) puis SLEEP (gris, seuls le mot d'éveil, la touche ou une fin de tâche rouvrent).
        # `sleep_timeout_s=None` : l'ancien repos unique, ni IDLE ni SLEEP (legacy, SIMPLE, Front Brain).
        self.sleep_timeout_s = sleep_timeout_s if sleep_timeout_s and sleep_timeout_s > 0 else None
        #: La parole rouvre en IDLE seulement si le détecteur local existe et qu'aucune règle
        #: (Solo Owner sans vérificateur) ne l'interdit ; décidé à la composition.
        self.idle_speech_wake = bool(idle_speech_wake)
        self._rest = RestLevel.SLEEP
        #: Dernier engagement réel (réveil, adresse, parole de JARVIS) : l'horloge de SLEEP. La parole
        #: ambiante qui rouvre la séance en IDLE ne la repousse pas.
        self._engaged_at = None
        self._idle_blocked_since = None
        self._last_user_voice_at = None
        self._last_output_at = None
        self._unconfirmed_close_since = None
        self._unconfirmed_close_reason = None
        #: Comptes rendus de fin de tâche reçus au repos, à faire dire par la séance qui s'ouvre.
        self._pending_completions: list[dict[str, object]] = []
        self._completion_wake = asyncio.Event()
        self._completion_watcher: CompletionWatcher | None = None
        # Accueil vocal (`jarvis/domain/voice_greeting.py`) : une fois par
        # processus, à la première séance ouverte par un réveil.
        self.greet_on_first_wake = greet_on_first_wake
        self._greeted = False
        #: Nom de la touche manuelle, seulement pour dire la source d'une détection
        #: dans la trace (`activation_source_for_label`) ; jamais une branche.
        self.manual_wake_key = manual_wake_key
        # Qui coupe JARVIS quand on lui parle par-dessus (réglage Duplex).
        self.barge_in_decider = barge_in_decider
        # Mode d'interaction (Slice 02) : ce que Core dit du mode effectif.
        # Vit avec le **processus**, pas avec une session : une activation ne
        # doit pas réinitialiser ce que Core a déjà annoncé. Décision D15 : le
        # mode n'entre pas dans `configuration_id`, donc en changer ne
        # redémarre rien ici et ne coupe aucune audio.
        self.interaction_mode = InteractionModeObserver(journal=journal)
        # Son flux (P1) : `follow_core_mode`, démarré par `run()` et annulé par
        # `close()`. Il vit avec le processus, au repos comme en session, et
        # sur toutes les architectures — legacy compris, dont le refus de
        # PRESENTATION se dit ainsi au changement de mode.
        self._mode_follower: asyncio.Task[None] | None = None
        #: Le fichier de jeton de Core, relu par le suiveur quand Core refuse
        #: la poignée de main après un redémarrage indépendant (`None` : jamais).
        self._core_token_file = core_token_file
        # Conversation Events (Slice 03b) : l'enregistreur borné du processus
        # (`ConversationEventForwarder`), transmis à chaque ordonnanceur et bridge.
        # Sa vie est celle du processus Voice, pas celle d'une activation.
        self.conversation_events = conversation_events
        from jarvis.domain.voice_architecture import VoiceArchitectureId
        if conversation_architecture not in (None, VoiceArchitectureId.SIMPLE, VoiceArchitectureId.FRONT_BRAIN, VoiceArchitectureId.DUPLEX):
            raise ConfigurationError("Unsupported conversational voice architecture")
        self.conversation_architecture = conversation_architecture
        self.conversation_model = conversation_model
        self.configuration_id = configuration_id
        self.switch_handoff = switch_handoff
        self.switch_bus = switch_bus
        self.metric_recorder_factory = metric_recorder_factory
        self._metrics = None
        self._metric_live_record = None
        # Annulation d'écho demandée par les réglages de la pile (mode continu),
        # ou None si inconnu : sert seulement à dire au Control Center ce qui
        # a été demandé face à ce que la capture applique (tâche 08).
        self.echo_cancellation = echo_cancellation
        self._aec_failure_traced = False
        # Qui peut parler à JARVIS (`conversation_mode`, domaine `speaker`).
        # Absent : salle ouverte, le comportement d'avant ce réglage.
        self.authorization = authorization or ConversationAuthorization()
        # Réglage d'autorisation illisible (fichier écrit à la main) : Voice
        # ne devine pas ce qui était voulu — elle refuse d'écouter et le dit
        # à chaque réveil (tâche 07), au lieu de retomber sur la salle ouverte.
        self.authorization_error = authorization_error
        if self.continuous and not auto_turn:
            # Le mode continu est défini par le découpage des tours côté
            # fournisseur : c'est lui qui permet de garder le micro ouvert d'un
            # bout à l'autre de la session. En mode manuel, un tour se termine
            # par une fermeture du flux d'entrée, et enchaîner demanderait de
            # rouvrir PortAudio à chaque tour — précisément la manœuvre que la
            # séquence d'extinction actuelle rend risquée. On refuse au lieu de
            # dégrader en silence.
            raise ConfigurationError(
                "JARVIS_VOICE_ARCH=continuous_brain exige le mode de tour automatique. "
                "Remettez « Fin de tour » sur « auto » dans les réglages du Control Center, "
                "ou repassez JARVIS_VOICE_ARCH sur 'legacy'."
            )
        self.wakeword = wakeword
        self.core = core
        self.realtime_factory = realtime_factory
        self.clock = clock or SystemClock()
        self.activity = UsefulActivityTracker(timeout_s=active_timeout_s, clock=self.clock)
        self.runtime = VoiceRuntimeState(conversation_id=initial_conversation_id)
        self.signals = signals
        self.journal = journal
        self.audio_input_device = audio_input_device
        self.audio_output_device = audio_output_device
        self.auto_turn = auto_turn
        # Fréquences imposées par la pile vocale choisie : OpenAI Realtime veut
        # 24 kHz dans les deux sens, Gemini Live 16 kHz en entrée et 24 en sortie.
        self.input_sample_rate = input_sample_rate
        self.output_sample_rate = output_sample_rate
        # Passerelle vers l'agent Claude local, chemin legacy uniquement : en
        # mode continu, l'agent est joint par Core à travers un `BrainBackend`,
        # et cette passerelle n'est transmise à aucun bridge (Décisions 19 et 23).
        self.claude = claude
        # Mode continu : traitement duplex du micro (annulation d'écho, garde
        # d'écho). Fourni par le composition root, qui connaît l'adaptateur ;
        # créé une fois et gardé d'une session à l'autre pour ne pas
        # réapprendre la pièce à chaque réveil. Absent : micro brut.
        self.capture_factory = capture_factory
        self._capture: object | None = None
        # Capture partagée de PRESENTATION (Slice 05), quand le composition root
        # en fournit une. Absente — c'est le cas de SIMPLE, et le défaut — rien
        # ne change : le bridge ouvre son `RawInputStream` comme toujours.
        # Présente ET le mode effectif étant PRESENTATION, le bridge consomme le
        # PCM du hub au lieu d'ouvrir un second micro (`_shared_input_source`).
        self.presentation_audio = presentation_audio
        # Composition PRESENTATION complète (Slice 11) : la séance, la voie
        # ambiante, la préparation spéculative, la vérification et le tour
        # adressé, ouverts et fermés avec le mode. Absente — c'est le cas de
        # SIMPLE et le défaut — **rien de tout cela n'est construit**, et ce
        # fichier se comporte exactement comme avant (Décision D14).
        #
        # L'abonnement est posé ici, sur l'observateur du processus, parce que
        # le mode bouge à chaud (D15) : c'est le seul endroit qui vit aussi
        # longtemps que lui.
        self.presentation = presentation
        if presentation is not None:
            self.interaction_mode.add_listener(presentation.observe_mode)
        # Délai laissé au cerveau avant que la surface n'accuse réception
        # (0 = jamais), et fenêtre de conversation pour l'adressage.
        self.reflex_delay_s = reflex_delay_s
        self.reflex_require_work = reflex_require_work
        self.engagement_window_s = engagement_window_s
        self._session: RealtimeSession | None = None
        self._pending_canonical_close: RealtimeSession | None = None
        self._pending_audio = None
        self._mute_task: asyncio.Task | None = None
        self._bridge = None
        self._bridge_task: asyncio.Task[None] | None = None
        # Ordonnanceur de la parole du cerveau. Sa durée de vie est celle du
        # transport vocal ACTIF, pas celle du travail : il naît avec la session
        # et meurt au mute, tandis que le travail continue dans Core.
        self._speech: SpeechScheduler | None = None
        self._turn_submitted = False
        # Fait d'écran, indépendant de la bouche : le cerveau a reçu un tour
        # adressé et n'a pas encore ouvert la bouche. Voir `_displayed`.
        self._brain_working = False
        # Second fait d'écran, tenu par l'ordonnanceur de parole : Core a un
        # travail du cerveau en cours pour cette conversation. Voir `brain_work`.
        self._brain_busy = False
        # Délai de grâce d'un `brain_pending` que Core n'a pas (encore) relayé.
        self._brain_pending_expiry: asyncio.Task[None] | None = None
        # Dernier état demandé par la bouche, avant dérivation : il est
        # republié quand l'un des deux faits du cerveau change seul.
        self._requested_visual = "idle"
        # Troisième fait d'écran, prioritaire sur tous les autres : la voix de
        # l'utilisateur est captée en ce moment (vert), même pendant que JARVIS
        # parle ou réfléchit. Voir `user_voice`.
        self._user_voice = False
        self._stop = asyncio.Event()
        # Rebind sur le Board qui a la parole (handoff board-session, Slice
        # 04b) : demandé par l'ordonnanceur (`board.voice_binding.changed`),
        # exécuté par la boucle `run()` elle-même, qui possède la session.
        self._rebind_target: str | None = None
        self._rebind_requested = asyncio.Event()
        # Canal vocal vu de Core (unified-chat Slice 04, `docs/chat.md`) : une
        # incarnation par processus, `seq` strictement croissant ; Core ignore
        # un rapport plus ancien. Une panne de rapport est dite une fois par épisode.
        self.voice_incarnation_id = f"voice-{uuid.uuid4().hex}"
        self._channel_seq = 0
        self._channel_report_failing = False
        # Ouvertures demandées hors de la boucle (Slice 03 maestro-hands-welcome-open-pages) : `launch` (Maestro s'ouvre
        # actif) et `reopen` (réveil à la réouverture). Servies par `run()`, le seul qui possède la séance.
        self._open_requests: list[tuple[str, asyncio.Future]] = []
        self._open_wake = asyncio.Event()
        # Boutons « couper le micro » / « couper le son » de la fenêtre (Slice 16, `docs/voice-lifecycle.md`
        # › *Mute buttons*). Vivent avec le processus : une séance qui se rouvre les garde (reposés sur chaque nouvel
        # objet audio), un redémarrage de Maestro les remet à « non coupé ».
        self._microphone_muted = False
        self._sound_muted = False
        self._engaged_at = self.clock.now()
        self._visual(self._rest_visual())

    def _rest_visual(self) -> str:
        """Ce que l'orbe montre au repos : le gris de SLEEP, ou la veille d'avant (IDLE, ou repos unique)."""

        if self.visible_sleep:
            # Maestro au fond : seul « Maestro » (réveil) ou une fin de tâche le rouvre, donc gris.
            return "sleep"
        return "sleep" if self.sleep_timeout_s is not None and self._rest is RestLevel.SLEEP else "idle"

    @property
    def rest_level(self) -> RestLevel:
        return self._rest

    @property
    def continuous(self) -> bool:
        """Vrai quand une session ACTIVE doit couvrir plusieurs tours."""

        return self.conversation_architecture is not None or self.voice_arch is VoiceArchitecture.CONTINUOUS_BRAIN

    def _visual(self, state: str) -> None:
        self._requested_visual = state
        displayed = self._displayed(state)
        previous = getattr(self, "_last_displayed", None)
        if displayed != previous:
            # La couleur de l'orbe n'était tracée nulle part : un état qui restait vert ne pouvait pas se démontrer.
            # Une ligne par changement, jamais par appel ; l'état initial de veille n'en est pas un.
            self._last_displayed = displayed
            if previous is None and displayed in {"idle", "sleep"}:
                return self._signal_visual(displayed)
            self._trace("voice.visual", "Orb state changed", data={
                "requested": state, "displayed": displayed,
                "brain_working": bool(self._brain_working), "brain_busy": bool(self._brain_busy),
                # S9 (supervision): the other inputs of `_displayed`, and who asked for this state.
                "user_voice": bool(self._user_voice), "previous": previous,
                "source": _visual_source()})
        self._signal_visual(displayed)

    def _signal_visual(self, displayed: str) -> None:
        if self.signals is not None:
            self.signals.state(displayed)

    def _displayed(self, state: str) -> str:
        """Dériver la couleur à partir de deux faits, au lieu d'un seul champ.

        Le bus n'a qu'un état, et jusqu'ici le dernier émetteur l'écrasait :
        la fin de la parole du cerveau réflexe rendait l'écran à l'écoute
        alors que le cerveau principal réfléchissait toujours, et le violet ne
        revenait jamais. Les deux faits sont désormais tenus séparément — le
        cerveau réfléchit (`_brain_working`), quelque chose est en train
        d'être dit (« speaking ») — et la couleur en découle : on parle, donc
        orange ; sinon le cerveau travaille, donc violet ; sinon l'écoute ou
        la veille. L'alternance peut donc se répéter autant de fois qu'il le
        faut, sans rester coincée.

        « Le cerveau réfléchit » a deux sources : le bridge, dès que le tour
        part (`brain_pending`, immédiat), et Core, tant qu'un travail du
        cerveau est ouvert (`brain_work`, relayé par l'ordonnanceur). La
        seconde est la seule à savoir quand il a fini sur tous les chemins.
        """

        if state in {"idle", "sleep"}:
            # « idle » est la veille (IDLE : séance fermée, micro local), « sleep » le sommeil gris
            # (SLEEP) : session au fond, ou pas encore ouverte.
            return state
        if self._user_voice:
            # LISTEN (vert) : l'utilisateur parle, rien ne passe devant.
            return "listening"
        # S8 (retour du Human, 16/12/2026) : le travail du cerveau en arrière-plan ne rend PLUS l'orbe violette. Violet =
        # la voix elle-même réfléchit (réponse en cours, appel d'outil) ; quand elle a tout délégué et que le PA travaille,
        # la personne peut parler et la voix peut lui répondre : bleu. `_brain_working` / `_brain_busy` restent des faits
        # tracés (`voice.visual`) et pilotent la fin du violet demandé (`_settle_thinking`).
        if state == "listening":
            # Session ouverte, personne ne parle : WAIT (bleu), jamais le vert.
            return "waiting"
        return state

    #: Violet demandé par la voix au moment où elle délègue (appel d'outil) : elle réfléchit encore ; passé ce délai sans
    #: qu'elle ait parlé, c'est le PA qui travaille seul et l'orbe redevient bleue (S8).
    THINKING_BRAIN_GRACE_S = 3.0

    #: Un tour annoncé par le bridge que Core ne relaie jamais comme travail
    #: (délégation sans demande lisible, tour refusé) ne doit pas laisser
    #: l'orbe au violet : passé ce délai sans `brain.work.started`, l'annonce
    #: est oubliée. Core accepte un tour en moins d'une seconde.
    BRAIN_PENDING_GRACE_S = 10.0

    async def brain_pending(self, pending: bool) -> None:
        """Le bridge annonce que le cerveau doit encore répondre, ou non.

        Ne publie rien : l'évènement de bouche qui suit (`thinking`,
        `speaking`, retour à l'écoute) portera la couleur dérivée.
        """

        self._brain_working = bool(pending)
        self._cancel_brain_pending_expiry()
        if self._brain_working and self._speech is not None:
            self._brain_pending_expiry = asyncio.create_task(
                self._expire_brain_pending(), name="jarvis-voice-brain-pending-expiry",
            )

    async def brain_work(self, busy: bool) -> None:
        """Core commence ou finit de travailler sur un tour de la conversation.

        Relayé par l'ordonnanceur de parole (`brain.work.*`). Au début, le
        travail prend le relais de l'annonce du bridge. À la fin, les deux
        faits tombent : le tour est rendu, même si aucune parole n'en porte
        la fin — en GPT-Live aucune sortie n'a de `speech_id`, et une tâche
        simple finit sans rien dire. L'écran est republié tout de suite quand
        il montrait l'écoute ou la veille ; une parole en cours reste orange
        et redescendra d'elle-même.
        """

        self._brain_busy = bool(busy)
        self._cancel_brain_pending_expiry()
        if not busy:
            self._brain_working = False
        self._republish_rest()

    async def _expire_brain_pending(self) -> None:
        await asyncio.sleep(self.BRAIN_PENDING_GRACE_S)
        self._brain_pending_expiry = None
        if self._brain_working and not self._brain_busy:
            self._brain_working = False
            self._republish_rest()

    def _republish_rest(self) -> None:
        """Republier l'écoute ou la veille, avec la couleur dérivée à jour.

        « thinking » demandé par la bouche n'a qu'un sens en session active :
        le tour vient de partir au cerveau (`on_thinking` du bridge). Quand le
        cerveau a fini sans qu'une parole ramène l'écoute, c'est l'écoute qui
        revient — l'utilisateur vient de parler à JARVIS.
        """

        if self.runtime.state is not VoiceLifecycleState.ACTIVE:
            return
        requested = self._requested_visual
        if requested == "thinking" and not (self._brain_working or self._brain_busy):
            requested = "waiting"
        # « waiting » est l'état de repos d'une session ouverte depuis WAIT :
        # l'oublier ici laissait l'orbe violette après la fin du cerveau.
        if requested in {"idle", "waiting", "listening"}:
            self._visual(requested)

    def _cancel_brain_pending_expiry(self) -> None:
        task, self._brain_pending_expiry = self._brain_pending_expiry, None
        if task is not None and task is not asyncio.current_task():
            task.cancel()

    def _forget_brain_display(self) -> None:
        """La voix repasse au fond : plus aucun tour n'est affiché en cours."""

        self._cancel_brain_pending_expiry()
        task, self._settle_thinking_task = getattr(self, "_settle_thinking_task", None), None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
        self._brain_working = False
        self._brain_busy = False

    def _trace(self, kind: str, message: str, *, level: str = "info", data: dict[str, object] | None = None) -> None:
        if self.journal is not None:
            self.journal.emit(kind, message, level=level, data=data)

    async def _wake_and_activate(self, label: str) -> None:
        """Une détection en BACKGROUND : la tracer, puis `activate(source)` - le seul chemin.

        F9 et le mot d'éveil passent ici à l'identique ; ils ne diffèrent que par
        la source (et, pour le mot d'éveil, par les mesures du détecteur) qui
        part dans le JOURNAL, jamais dans la timeline.
        """

        source = activation_source_for_label(label, manual_key=self.manual_wake_key)
        measures = detection_measures(getattr(self.wakeword, "last_detection", None))
        before = self.runtime.state
        origin: dict[str, object] = {} if source is None else {"source": source.value}
        self._trace("voice.wake", "Wake detected",
                    data={**origin, "keyword": label, **measures, "state_before": before.value})
        try:
            await self.activate(source)
        finally:
            self._trace("voice.wake.outcome", "Wake handled",
                        data={**origin, "state_before": before.value, "state_after": self.runtime.state.value})

    async def run(self) -> None:
        if self.signals is not None:
            self.signals.heartbeat()
        self._trace("voice.start", "Voice runtime started")
        self._announce_static_refusal()
        detections = self.wakeword.detections()
        detection_task: asyncio.Task[str] | None = None
        rebind_task: asyncio.Task[bool] | None = None
        completion_task: asyncio.Task[bool] | None = None
        open_task: asyncio.Task[bool] | None = None
        stop_task = asyncio.create_task(self._stop.wait(), name="jarvis-voice-stop-wait")
        self._start_mode_follower()
        self._start_completion_watch()
        try:
            while not self._stop.is_set():
                if self._open_wake.is_set():
                    # Une ouverture demandée hors de la boucle (`request_open`) est servie ici, où vit la séance.
                    await self._serve_open_requests()
                    continue
                if open_task is not None and open_task.done():
                    open_task = None
                if open_task is None:
                    open_task = asyncio.create_task(self._open_wake.wait(), name="jarvis-voice-open-wait")
                if detection_task is None:
                    detection_task = asyncio.create_task(anext(detections), name="jarvis-manual-toggle")
                if rebind_task is None:
                    rebind_task = asyncio.create_task(self._rebind_requested.wait(), name="jarvis-voice-rebind-wait")
                if completion_task is None:
                    completion_task = asyncio.create_task(self._completion_wake.wait(), name="jarvis-voice-completion-wait")

                if self.runtime.state is VoiceLifecycleState.BACKGROUND:
                    try:
                        done, _ = await asyncio.wait({detection_task, stop_task, rebind_task, completion_task,
                                                      open_task}, return_when=asyncio.FIRST_COMPLETED)
                        if stop_task in done:
                            break
                        if open_task in done and detection_task not in done:
                            # Servie en tête de boucle. Un geste de la personne arrivé en même temps passe devant :
                            # il ouvre la séance, et la demande en attente se solde alors sans rien rouvrir.
                            open_task = None
                            continue
                        if rebind_task in done:
                            rebind_task = None
                            await self.rebind_board()
                            continue
                        if detection_task not in done and completion_task in done:
                            # Fin d'une tâche entière : le mot d'éveil, s'il arrive en même temps, passe devant.
                            completion_task = None
                            await self._activate_for_completion()
                            continue
                        keyword = detection_task.result()
                    except StopAsyncIteration:
                        break
                    detection_task = None
                    if is_speech_label(keyword):
                        # La parole ne rouvre qu'après un court délai : « Hey Jarvis » est toujours prioritaire.
                        detection_task = asyncio.create_task(anext(detections), name="jarvis-manual-toggle")
                        done, _ = await asyncio.wait({detection_task, stop_task}, timeout=SPEECH_WAKE_GRACE_S)
                        if stop_task in done:
                            break
                        if detection_task in done:
                            try:
                                keyword = detection_task.result()
                            except StopAsyncIteration:
                                break
                            detection_task = None
                            if not is_speech_label(keyword):
                                await self._wake_and_activate(keyword)
                                continue
                        await self._reopen_on_speech()
                        continue
                    await self._wake_and_activate(keyword)
                    continue

                bridge_task = self._bridge_task
                if bridge_task is None:
                    await self.mute()
                    # An UNKNOWN provider close is retained for reconciliation.
                    # Do not retry it at scheduler speed while no bridge can
                    # make progress; the durable Live reaper owns recovery.
                    if self._pending_canonical_close is not None:
                        if await self._recover_unconfirmed_close():
                            continue
                        try:
                            await asyncio.wait_for(self._stop.wait(), timeout=self.PENDING_CLOSE_RECHECK_S)
                        except TimeoutError:
                            pass
                    continue

                done, _ = await asyncio.wait({detection_task, bridge_task, stop_task, rebind_task},
                                             return_when=asyncio.FIRST_COMPLETED)
                if stop_task in done:
                    break
                if rebind_task in done and bridge_task not in done:
                    rebind_task = None
                    await self.rebind_board()
                    continue
                if detection_task in done:
                    try:
                        keyword = detection_task.result()
                    except StopAsyncIteration:
                        break
                    detection_task = None
                    if is_speech_label(keyword):
                        continue  # une parole d'IDLE qui arrive en séance ne veut plus rien dire
                    if self.runtime.state is VoiceLifecycleState.ACTIVE:
                        if self.continuous and self.presentation_turns() is not None:
                            # Slice 04 (P2a) : en PRESENTATION l'appui vient de la
                            # lane d'adresse explicite, et l'aiguillage a déjà armé
                            # la fenêtre (`PresentationWakeRouter._label`). Il veut
                            # dire « c'est à toi que je parle » : couper la session
                            # ici jetterait la phrase même qu'il annonce.
                            self._trace("voice.presentation_address_key",
                                        "Appui pendant la session PRESENTATION : fenêtre adressée armée, session gardée",
                                        data={**self._source_trace(keyword), "code": "presentation_address_key"})
                            continue
                        # Under server VAD the turn closes on silence, so the wake key
                        # only ever means "stop": there is nothing left to submit.
                        if self._turn_submitted or self.auto_turn:
                            self._trace("voice.manual_cancel", "Manual key cancelled the active response")
                            await self.mute()
                        else:
                            await self.submit_active_turn(source=keyword)
                    continue

                outcome = (await asyncio.gather(bridge_task, return_exceptions=True))[0]
                if self.runtime.state is not VoiceLifecycleState.BACKGROUND:
                    from jarvis.domain.voice_frontend import VoiceStopReason
                    await self.mute(
                        VoiceStopReason.ERROR
                        if isinstance(outcome, BaseException) else VoiceStopReason.USER
                    )
                if isinstance(outcome, BaseException) and not isinstance(outcome, asyncio.CancelledError):
                    self._trace("voice.failure", str(outcome), level="error")
                    raise outcome
        finally:
            if detection_task is not None:
                detection_task.cancel()
                await asyncio.gather(detection_task, return_exceptions=True)
            if rebind_task is not None:
                rebind_task.cancel()
                await asyncio.gather(rebind_task, return_exceptions=True)
            if completion_task is not None:
                completion_task.cancel()
                await asyncio.gather(completion_task, return_exceptions=True)
            if open_task is not None:
                open_task.cancel()
                await asyncio.gather(open_task, return_exceptions=True)
            # Personne n'attend pour toujours une ouverture que la boucle ne servira plus.
            pending_opens, self._open_requests = self._open_requests, []
            for _trigger, future in pending_opens:
                if not future.done():
                    future.set_result(self.runtime.state)
            if self._completion_watcher is not None:
                await self._completion_watcher.stop()
            stop_task.cancel()
            await asyncio.gather(stop_task, return_exceptions=True)
            await self.close()

    # -- repos : IDLE / SLEEP, parole et fins de tâche ------------------------

    def _start_completion_watch(self) -> None:
        """Écouter Core pendant le repos : une fin de tâche entière doit rouvrir une séance pour se dire."""

        if self._completion_watcher is None:
            self._completion_watcher = CompletionWatcher(
                core=self.core, on_completion=self._on_completion, journal=self.journal)
        self._completion_watcher.listening = self.runtime.state in (
            VoiceLifecycleState.BACKGROUND, VoiceLifecycleState.CONNECTING)
        self._completion_watcher.start()

    async def _on_completion(self, envelope) -> None:
        payload = dict(envelope.payload or {})
        if not payload.get("conversation_id") and envelope.conversation_id:
            payload["conversation_id"] = envelope.conversation_id
        known = {item.get("id") or item.get("speech_id") for item in self._pending_completions}
        if (payload.get("id") or payload.get("speech_id")) in known:
            return
        self._pending_completions.append(payload)
        del self._pending_completions[:-8]
        self._trace("voice.completion.received", "Fin de tâche reçue pendant le repos",
                    data={"rest": self._rest.value, "state": self.runtime.state.value,
                          "kind": payload.get("kind"), "work_id": payload.get("work_id")})
        self._completion_wake.set()

    async def _activate_for_completion(self) -> None:
        self._completion_wake.clear()
        if not self._pending_completions:
            return
        before = self.runtime.state
        self._trace("voice.completion.wake", "Séance rouverte pour dire une fin de tâche",
                    data={"rest": self._rest.value, "state_before": before.value})
        if not await self._activate_unattended("completion"):
            return
        if self.runtime.state is not VoiceLifecycleState.ACTIVE:
            self._trace("voice.completion.not_opened", "Fin de tâche non dite : la séance ne s'est pas ouverte",
                        level="warning", data={"state_after": self.runtime.state.value,
                                               "code": "completion_wake_not_opened"})

    async def _reopen_on_speech(self) -> None:
        """L'utilisateur parle pendant IDLE : rouvrir la séance avec la parole tampon."""

        if self._rest is not RestLevel.IDLE or not self.idle_speech_wake:
            self._take_speech_preroll()  # désarmé ou SLEEP : on n'en garde rien
            return
        self._trace("voice.idle.speech", "Parole détectée en IDLE : séance rouverte avec le pré-roll")
        await self._activate_unattended("speech")

    async def _activate_unattended(self, trigger: str) -> bool:
        """Une ouverture que personne n'a demandée à l'instant (parole, fin de tâche) ne fait jamais tomber Voice.

        Un appui sur la touche qui échoue lève, comme avant : l'utilisateur est là et le voit. Ici l'échec
        (fournisseur injoignable, Core indisponible) est tracé et la voix reste au repos ; `activate` a déjà
        refermé ce qu'il avait ouvert et alerté.
        """

        try:
            await self.activate(None, trigger=trigger)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - capture: the voice rests, the user wakes it again
            self._trace("voice.unattended_activation_failed",
                        f"Ouverture automatique ({trigger}) impossible : {type(exc).__name__}: {str(exc)[:200]}",
                        level="error", data={"code": "voice_unattended_activation_failed", "trigger": trigger,
                                             "exception_type": type(exc).__name__})
            return False
        return True

    # -- ouvertures demandées hors de la boucle (Slice 03 maestro-hands-welcome-open-pages, client § 9.5) ----

    def request_open(self, trigger: str) -> asyncio.Future:
        """Demander à `run()` d'ouvrir la séance (`launch`, `reopen`) ; le futur rend l'état après la tentative.

        Synchrone et sans attente : la boucle de supervision (réveil à la réouverture) ne doit pas rester bloquée
        pendant que le fournisseur répond. Plusieurs demandes en attente ne font qu'une ouverture.
        """

        future = asyncio.get_running_loop().create_future()
        self._open_requests.append((trigger, future))
        self._open_wake.set()
        return future

    async def open_unattended(self, trigger: str) -> VoiceLifecycleState:
        """Ouvrir la séance sans geste de la personne et rendre l'état obtenu ; déjà ouverte : rien à faire."""

        if self.runtime.state is not VoiceLifecycleState.BACKGROUND:
            return self.runtime.state
        return await self.request_open(trigger)

    async def _serve_open_requests(self) -> None:
        self._open_wake.clear()
        requests, self._open_requests = self._open_requests, []
        live = [(trigger, future) for trigger, future in requests if not future.done()]
        if live and self.runtime.state is VoiceLifecycleState.BACKGROUND:
            trigger = live[0][0]
            before = self.runtime.state
            await self._activate_unattended(trigger)
            if trigger == "launch" and self.runtime.state is VoiceLifecycleState.ACTIVE:
                # Le PA vient d'accueillir la personne : l'accueil figé du premier réveil n'a plus lieu d'être.
                self._greeted = True
            self._trace("voice.unattended_open", "Séance ouverte sans geste" if self.runtime.state is
                        VoiceLifecycleState.ACTIVE else "Séance non ouverte",
                        level="info" if self.runtime.state is VoiceLifecycleState.ACTIVE else "warning",
                        data={"trigger": trigger, "requests": len(live), "state_before": before.value,
                              "state_after": self.runtime.state.value})
        for _trigger, future in live:
            if not future.done():
                future.set_result(self.runtime.state)

    async def speech_subscribed(self, timeout_s: float) -> bool:
        """Vrai quand l'ordonnanceur de parole de la séance est abonné à `/v1/events` (attente bornée).

        Core ne rejoue rien : une parole publiée avant l'abonnement est perdue. L'accueil de lancement attend donc ceci.
        """

        speech = self._speech
        if speech is None:
            return False
        return await speech.wait_subscribed(timeout_s)

    def _set_speech_listening(self, enabled: bool) -> None:
        # Micro coupé : le détecteur de parole d'IDLE n'écoute pas non plus (Maestro n'entend RIEN).
        enabled = bool(enabled) and not self._microphone_muted
        setter = getattr(self.wakeword, "set_speech_listening", None)
        if callable(setter):
            try:
                setter(bool(enabled))
            except Exception as exc:  # noqa: BLE001 - sans détecteur de parole, le mot d'éveil et la touche restent
                self._trace("voice.idle.speech_unavailable", f"Détection de parole d'IDLE indisponible : {type(exc).__name__}",
                            level="warning", data={"code": "idle_speech_unavailable"})

    def _take_speech_preroll(self) -> tuple[bytes, int] | None:
        taker = getattr(self.wakeword, "take_speech_preroll", None)
        if not callable(taker):
            return None
        try:
            return taker()
        except Exception:  # noqa: BLE001 - un pré-roll perdu ne bloque jamais l'ouverture
            return None

    def _enter_rest(self, level: RestLevel, *, reason: str) -> None:
        """Passer à IDLE ou SLEEP (séance fermée) : visuel, détecteur de parole, trace."""

        changed = level is not self._rest
        self._rest = level
        self._set_speech_listening(
            level is RestLevel.IDLE and self.idle_speech_wake and self.sleep_timeout_s is not None)
        self._visual(self._rest_visual())
        if changed:
            self._trace(f"voice.{level.value}", "Voice au repos" if level is RestLevel.IDLE else "Voice endormie",
                        data={"reason": reason, "idle_after_s": self.activity.timeout_s,
                              "sleep_after_s": self.sleep_timeout_s})

    def _engaged(self) -> None:
        self._engaged_at = self.clock.now()

    def _sleep_due(self) -> bool:
        if self.sleep_timeout_s is None or self._engaged_at is None:
            return False
        return (self.clock.now() - self._engaged_at).total_seconds() >= self.sleep_timeout_s

    def _start_mode_follower(self) -> None:
        """Suivre le mode de Core tant que le processus vit (P1). Idempotent."""

        if self._mode_follower is not None and not self._mode_follower.done():
            return
        self._mode_follower = asyncio.create_task(
            follow_core_mode(self.interaction_mode, self.core, self.journal,
                             token_file=self._core_token_file),
            name="jarvis-interaction-mode-follower",
        )

    async def _stop_mode_follower(self) -> None:
        task, self._mode_follower = self._mode_follower, None
        if task is None:
            return
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    def request_board_rebind(self, conversation_id: str) -> None:
        """Rappel de l'ordonnanceur sur `board.voice_binding.changed` : la boucle `run()` exécute le rebind.

        Synchrone et sans attente : appelé depuis la tâche d'écoute de
        l'ordonnanceur, que le rebind va précisément arrêter.
        """

        self._rebind_target = conversation_id
        self._rebind_requested.set()

    async def rebind_board(self) -> bool:
        """Relier Voice à la conversation du Board qui a la parole, sans redémarrer Voice (Slice 04b).

        Session active : l'ancienne parole finit (`SpeechScheduler.drain`,
        borné par `BOARD_REBIND_DRAIN_S`), la session est fermée
        (`mute(board_switch)` : pour Live, le bail durable est clos avant toute
        réouverture, ce qui respecte l'index « une seule session Live non
        résolue »), puis `activate()` rouvre sur la conversation que Core dit
        active (`GET /v1/sessions/current`). Pendant ce trou, la porte de parole
        de Core retient déjà l'ancien Board : aucune double autorité.

        Voix au fond : rien à rouvrir, la prochaine activation lira la
        conversation de Core. Rend vrai si une session a été rouverte.
        """

        from jarvis.domain.voice_frontend import VoiceStopReason

        self._rebind_requested.clear()
        target, self._rebind_target = self._rebind_target, None
        if target is None:
            return False
        if self.runtime.state is not VoiceLifecycleState.ACTIVE:
            self._trace("voice.board.rebind_deferred", "Board changé pendant que la voix est au fond : "
                        "la prochaine activation lira la conversation de Core",
                        data={"conversation_id": target, "state": self.runtime.state.value})
            return False
        previous = self.runtime.conversation_id
        speech = self._speech
        drained = await speech.drain(BOARD_REBIND_DRAIN_S) if speech is not None else True
        self._trace("voice.board.rebinding", "Voice se relie au Board qui a la parole",
                    data={"previous_conversation_id": previous, "conversation_id": target, "drained": drained})
        await self.mute(VoiceStopReason.BOARD_SWITCH)
        if self.runtime.state is not VoiceLifecycleState.BACKGROUND:
            # Fermeture non confirmée (bail Live, audio) : ne jamais rouvrir par-dessus.
            self._trace("voice.board.rebind_failed", "Ancienne session non fermée : Voice ne se rouvre pas",
                        level="error", data={"code": "voice_rebind_close_pending", "conversation_id": target,
                                             "state": self.runtime.state.value})
            return False
        self.runtime.conversation_id = target
        try:
            await self.activate()
        except Exception as exc:  # noqa: BLE001 - capture: Voice stays in background, the user wakes it again
            self._trace("voice.board.rebind_failed",
                        f"Réouverture sur le nouveau Board impossible : {type(exc).__name__}: {str(exc)[:200]}",
                        level="error", data={"code": "voice_rebind_activation_failed", "conversation_id": target,
                                             "exception_type": type(exc).__name__})
            if self.signals is not None:
                self.signals.alert(f"Changement de Board : la voix n'a pas pu se rouvrir ({type(exc).__name__}).")
            return False
        reopened = self.runtime.state is VoiceLifecycleState.ACTIVE
        self._trace("voice.board.rebound" if reopened else "voice.board.rebind_failed",
                    "Voice reliée au nouveau Board" if reopened else "Voice non rouverte après le changement de Board",
                    level="info" if reopened else "error",
                    data={"conversation_id": self.runtime.conversation_id, "requested_conversation_id": target,
                          "previous_conversation_id": previous,
                          **({} if reopened else {"code": "voice_rebind_not_reopened"})})
        return reopened

    async def _session_conversation_id(self) -> str | None:
        """Conversation de la Session Core ouverte (`GET /v1/sessions/current`), ou `None` sans Sessions.

        `None` seulement quand Core ne prend pas la route en charge : client
        sans la méthode (Core ou double antérieur), ou 404 `http_error` (route
        absente d'un Core ancien : aiohttp répond en texte, sans code) ou 404
        `session_not_found` (aucune Session ouverte). Toute autre erreur est
        levée, comme pour `context()` — `binding_not_found` compris : le Board
        actif sans liaison est une base abîmée, jamais comblée en silence par
        un pointeur peut-être périmé.
        """

        reader = getattr(self.core, "current_session", None)
        if not callable(reader):
            return None
        try:
            payload = await reader()
        except CoreProtocolError as exc:
            if exc.status != 404 or exc.code not in SESSION_UNSUPPORTED_CODES:
                raise
            self._trace("voice.session.unsupported", "Core has no current session; using the remembered conversation",
                        level="warning", data={"code": exc.code})
            return None
        binding = payload.get("binding") if isinstance(payload, dict) else None
        conversation_id = binding.get("conversation_id") if isinstance(binding, dict) else None
        if not isinstance(conversation_id, str) or not conversation_id:
            raise ValueError("Core current session has no binding conversation_id")
        self._trace("voice.session.selected", "Conversation of the current Core session",
                    data={"conversation_id": conversation_id,
                          "jarvis_session_id": binding.get("jarvis_session_id"),
                          "board_id": binding.get("board_id")})
        return conversation_id

    async def activate(self, source: ExplicitAddressSource | None = None, *, trigger: str = "wake") -> None:
        """Ouvrir la séance depuis BACKGROUND - l'unique corps d'activation.

        `trigger` : `wake` (mot d'éveil, touche, réouverture de Board), `speech` (l'utilisateur
        parle pendant IDLE : sa parole tampon est transmise à la séance, pas d'accueil, SLEEP
        n'est pas repoussé), `completion` (fin de tâche entière : la séance dit le compte rendu),
        `launch` (Maestro s'ouvre actif en mode assistant : l'accueil est celui du PA, jamais la phrase
        figée de `voice_greeting.py`) ou `reopen` (Maestro rouvert alors qu'il tourne : aucun accueil).

        `source` (`wake_word` / `manual_key`) n'est que de la métadonnée de
        trace, posée sur `voice.connecting` ; elle ne change aucun
        comportement. Sans source (réouverture de `rebind_board`, appel direct) :
        aucune clé `source` dans la trace.
        """

        if self._mute_task is not None and not self._mute_task.done():
            return
        if self._pending_audio is not None:
            if not await self._reconcile_audio_close():
                return  # Never reopen a device still owned by native cleanup.
            self.runtime.state = VoiceLifecycleState.BACKGROUND
        if self._pending_canonical_close is not None:
            if not await self._close_provider_session(self._pending_canonical_close):
                return
            self.runtime.state = VoiceLifecycleState.BACKGROUND
        if self.runtime.state is not VoiceLifecycleState.BACKGROUND:
            return
        # Ni la réouverture d'un `rebind_board` (sans source), ni la reprise
        # d'une pile remplacée (`switch_handoff`) ne sont un « bonjour ».
        greeting_due = (self.greet_on_first_wake and not self._greeted and source is not None
                        and self.switch_handoff is None and trigger == "wake")
        capture: object | None = None
        capture_prepared = False
        if self.authorization.owner_enforced or self.authorization_error is not None:
            # Solo Owner (tâche 07) : accepté ou refusé avant d'ouvrir quoi que
            # ce soit — ni session fournisseur, ni micro, ni mot d'éveil
            # suspendu. La capture (et son vérificateur) est préparée d'abord :
            # c'est elle qui dit si la voix du propriétaire peut être reconnue.
            capture = self._duplex_capture() if self.continuous else None
            capture_prepared = True
            refusal = self._authorization_refusal(capture)
            if refusal is not None:
                self._refuse_activation(*refusal, phase="activation")
                return
        self.runtime.state = VoiceLifecycleState.CONNECTING
        self._visual("thinking")
        self._trace("voice.connecting", "Opening Realtime session",
                    data=None if source is None else {"source": source.value})
        # Le Chat se reverrouille avant que le micro s'ouvre (attente bornée,
        # un échec n'empêche jamais l'activation).
        await self.send_voice_channel_report(timeout_s=VOICE_CHANNEL_CONNECTING_TIMEOUT_S)
        context = None
        # Handoff board-session, Slice 03 : la conversation de vérité est celle
        # de la liaison du Board actif dans la Session Core ouverte. Le
        # pointeur `.voice_conversation` (et le relais d'un switch) n'est plus
        # qu'un cache, relu seulement face à un Core sans Sessions (compat,
        # retrait : docs/legacy/voice-conversation-pointer.md).
        session_conversation = await self._session_conversation_id()
        if session_conversation is not None:
            if self.runtime.conversation_id not in (None, session_conversation):
                self._trace("voice.session.rebound", "Conversation taken from the current Core session",
                            data={"previous_conversation_id": self.runtime.conversation_id,
                                  "conversation_id": session_conversation})
            self.runtime.conversation_id = session_conversation
            context = await self.core.context(session_conversation)
        elif self.runtime.conversation_id is not None:
            try:
                context = await self.core.context(self.runtime.conversation_id)
            except CoreProtocolError as exc:
                # Pointeur mémorisé (`.voice_conversation`, handoff) vers une
                # conversation que Core ne connaît plus — base restaurée ou
                # réinitialisée. Le 404 est définitif : on repart d'une
                # conversation neuve plutôt que de faire tomber la voix.
                if exc.status != 404:
                    raise
                self._trace("voice.conversation_unknown", "Remembered conversation unknown to Core; starting a new one",
                            level="warning", data={"conversation_id": self.runtime.conversation_id})
                self.runtime.conversation_id = None
        if self.runtime.conversation_id is None:
            conversation = await self.core.create_conversation()
            self.runtime.conversation_id = str(conversation["id"])
            context = await self.core.context(self.runtime.conversation_id)
        if self.switch_bus is not None and self.configuration_id is not None:
            self.switch_bus.remember_conversation(self.runtime.conversation_id, self.configuration_id)
        if self.switch_handoff is not None:
            from jarvis.runtime.voice_switch import active_task_context
            try:
                task_context = active_task_context(await self.core.work_snapshot())
            except Exception as exc:
                task_context = ""
                self._trace("voice.switch.context_degraded", "Active work context unavailable during switch",
                            level="warning", data={"code": "voice_switch_work_unavailable",
                                                   "exception_type": type(exc).__name__})
            if task_context:
                context = {**context, "switch_task_context": task_context}
        try:
            if self.metric_recorder_factory is not None:
                if self._metrics is not None:
                    self._finish_metrics("uncertain")
                if self._metrics is not None:
                    raise RuntimeError("previous voice metric report is still pending")
                self._metrics = self.metric_recorder_factory()
                self._metric_live_record = None
                self._metrics.start(conversation_id=self.runtime.conversation_id)
            self._session = await self.realtime_factory(context)
            if self._metrics is not None:
                self._metrics.identify_frontend(
                    session_id=str(getattr(self._session, "session_id", "unknown")),
                    prompt_applications=getattr(self._session, "prompt_applications", ()),
                )
            attach = getattr(self._session, "attach_core", None)
            if callable(attach):
                await attach(self.core, self.runtime.conversation_id,
                             on_failure=lambda: asyncio.create_task(self._close_failed_evidence(), name="jarvis-voice-evidence-stop"),
                             journal=self.journal)
        except Exception as exc:
            self.runtime.state = VoiceLifecycleState.ERROR
            if self.signals is not None:
                self.signals.alert(str(exc))
            self._trace("voice.provider_error", str(exc), level="error")
            if self._metrics is not None:
                self._finish_metrics("failed")
            if self.switch_handoff is not None and self.switch_bus is not None:
                self.switch_bus.mark_handoff_failed(
                    self.switch_handoff, code=f"replacement_start_failed:{type(exc).__name__}",
                )
                self._trace(
                    "voice.switch.replacement_failed", "Replacement voice frontend failed to start",
                    level="error", data={"code": "voice_switch_replacement_failed",
                                         "exception_type": type(exc).__name__,
                                         "request_id": self.switch_handoff.get("request_id")},
                )
            await self.mute()
            raise
        if self._session is None:
            # S16b (16:46:17-18, après le redémarrage de la Voix) : un ARRÊTER de la fenêtre est arrivé PENDANT l'ouverture (entre la
            # création de la séance et `attach_core`) ; il a fermé la séance et posé `_session = None`. Ce n'est pas une pile sans
            # contrôle de sortie (le message « NoneType n'implémente pas speak… », arch `legacy`, était trompeur) : l'ouverture est
            # annulée par l'arrêt, proprement, sans alerte ni échec d'ouverture automatique.
            self._trace("voice.activation_cancelled_by_stop", "Activation cancelled: the session was closed while opening",
                        level="warning", data={"code": "voice_activation_cancelled_by_stop", "trigger": trigger})
            return
        if self.continuous and not supports_output_control(self._session):
            # Décisions 21 et 22 : le mode continu s'appuie sur les contrôles de
            # sortie sémantiques du port `RealtimeOutputControl`. Une pile qui ne
            # les annonce pas (Gemini Live aujourd'hui) doit échouer bruyamment
            # plutôt que retomber en silence sur l'ancien cycle de vie.
            message = (
                "La pile vocale active ne sait pas piloter la sortie audio "
                f"({type(self._session).__name__} n'implémente pas speak/cancel_output/truncate). "
                "Le mode continu ne peut pas fonctionner sur cette pile : choisissez OpenAI Realtime "
                "dans les réglages du Control Center, ou repassez JARVIS_VOICE_ARCH sur 'legacy'."
            )
            self.runtime.state = VoiceLifecycleState.ERROR
            if self.signals is not None:
                self.signals.alert(message)
            self._trace(
                "voice.arch_unsupported",
                message,
                level="error",
                data={"arch": self.voice_arch.value, "code": "voice_arch_stack_without_output_control"},
            )
            await self.mute()
            raise ConfigurationError(message)
        suspend_started = self.clock.now()
        self._trace("voice.wake_suspend.begin", "Suspending the wake word for the active session")
        await self.wakeword.suspend_for_active_session()
        self._trace("voice.wake_suspend.end", "Wake word suspended for the active session",
                    data={"waited_s": round((self.clock.now() - suspend_started).total_seconds(), 3)})
        # La parole tampon d'IDLE n'est reprise que par la séance que cette parole a ouverte ;
        # pour tout autre déclencheur elle est jetée (rien de ce que le micro de repos a entendu ne survit).
        preroll = self._take_speech_preroll()
        if trigger != "speech":
            preroll = None
        self._set_speech_listening(False)
        self.activity.reset()
        if trigger != "speech":
            self._engaged()
        self._idle_blocked_since = None
        self._last_user_voice_at = None
        self._last_output_at = None
        self._turn_submitted = False
        self._brain_working = False
        self.runtime.state = VoiceLifecycleState.ACTIVE
        if self.signals is not None:
            self.signals.alert(None)
        self._trace(
            "voice.active",
            "Realtime session active",
            data={"conversation_id": self.runtime.conversation_id, "arch": self.conversation_architecture.value if self.conversation_architecture is not None else self.voice_arch.value},
        )
        if self.switch_handoff is not None:
            from jarvis.runtime.voice_switch import prompt_transition_evidence
            prompt_apps = getattr(self._session, "prompt_applications", ())
            evidence = prompt_transition_evidence(prompt_apps)
            self._trace(
                "voice.switch.completed", "Replacement voice frontend is active",
                data={"request_id": self.switch_handoff.get("request_id"),
                      "source_configuration_id": self.switch_handoff.get("source_configuration_id"),
                      "target_configuration_id": self.configuration_id,
                      "source_architecture": self.switch_handoff.get("source_architecture"),
                      "source_model": self.switch_handoff.get("source_model"),
                      "architecture": self.conversation_architecture.value if self.conversation_architecture else self.voice_arch.value,
                      "model": self.conversation_model, "prompt_applications": evidence,
                      "recent_turn_count": self.switch_handoff.get("recent_turn_count"),
                      "active_work_count": self.switch_handoff.get("active_work_count")},
            )
            if self.switch_bus is not None:
                self.switch_bus.clear_handoff(self.switch_handoff.get("request_id"))
            self.switch_handoff = None
        from jarvis.runtime.realtime_audio import RealtimeConversationBridge, SoundDeviceRealtimeAudio
        # Tâche 08 : en mode continu, la parole du cerveau arrive par
        # `/v1/events` et personne d'autre ne la restituerait. L'ordonnanceur
        # est créé avant le bridge parce que celui-ci lui relaie le cycle de
        # vie des sorties vocales.
        speech = (
            SpeechScheduler(
                core=self.core,
                conversation_id=self.runtime.conversation_id,
                session=self._session,  # type: ignore[arg-type]
                journal=self.journal,
                clock=self.clock,
                on_brain_activity=self.brain_activity,
                on_brain_busy=self.brain_work,
                reflex_delay_s=self.reflex_delay_s,
                reflex_require_work=self.reflex_require_work,
                conversation_events=self.conversation_events,
                interaction_mode=self.interaction_mode,
                # Une entrée refusée (Duplex, legacy) laisse le mode sur PRESENTATION sans séance :
                # la porte de parole ne retient que si une séance tourne vraiment.
                presentation_session=lambda: self.presentation is not None and getattr(self.presentation, "stack", None) is not None,
                # Slice 04b (board-session) : le Board actif change -> rebind.
                on_voice_binding_changed=self.request_board_rebind,
                # Slice 11 : lu **paresseusement**, comme le mode lui-même. Une
                # séance PRESENTATION naît et meurt sans redémarrer Voice
                # (D15), donc l'ordonnanceur ne peut pas en garder une
                # référence : il redemande celle qui vit, à chaque tour.
                presentation_turns=self.presentation_turns,
            )
            if self.continuous
            else None
        )
        self._speech = speech
        if speech is not None:
            self._wire_announcement_hold(speech)
        if speech is not None and hasattr(self._session, "set_back_brain_presenter"):
            self._session.set_back_brain_presenter(speech.enqueue_controller_speech)
        audio_options: dict[str, object] = {}
        if not capture_prepared:
            capture = self._duplex_capture() if self.continuous else None
        if capture is not None:
            audio_options["capture"] = capture
        shared_input = self._shared_input_source()
        if shared_input is not None:
            audio_options["input_source"] = shared_input
        barge_in_authority, owner_source = self._barge_in_policy(capture)
        if owner_source is not None:
            self._report_authorization("ready", phase="activation")
        audio = SoundDeviceRealtimeAudio(
            input_device=self.audio_input_device,
            output_device=self.audio_output_device,
            input_sample_rate=self.input_sample_rate,
            output_sample_rate=self.output_sample_rate,
            journal=self.journal,
            **audio_options,
        )
        self._apply_mutes(audio)
        if preroll is not None:
            primed_s = audio.prime_input(*preroll)
            self._trace("voice.idle.preroll", "Parole tampon d'IDLE transmise à la séance",
                        data={"primed_s": round(primed_s, 2), "conversation_id": self.runtime.conversation_id})
        bridge = RealtimeConversationBridge(
            core=self.core,
            session=self._session,
            conversation_id=self.runtime.conversation_id,
            audio=audio,
            on_addressed=self.addressed_activity,
            on_ambient=self.ambient_activity,
            on_mute=self.mute,
            on_listening=self.visual_listening,
            # Session ACTIVE mais rien d'adressé : la surface reste en veille
            # au lieu d'annoncer une écoute que l'utilisateur n'a pas demandée.
            on_idle=self.visual_idle,
            on_thinking=self.visual_thinking,
            on_speaking=self.visual_speaking,
            # Décision 08 : en continu, une réponse terminée rouvre l'écoute au
            # lieu de rendre la main au mot d'éveil.
            on_response_done=self.turn_completed if self.continuous else self.mute,
            # Fait tenu à part de la bouche : sans lui, la fin du préambule du
            # cerveau réflexe rendrait l'écran à l'écoute au lieu du violet.
            on_brain_pending=self.brain_pending,
            on_output_event=speech.note_output_event if speech is not None else None,
            # Tâche 09 : le bridge coupe la lecture, l'ordonnanceur sait quelle
            # demande de parole y était rattachée. Sans ce fil, l'historique
            # présenterait comme entendue une phrase tronquée.
            on_interruption=speech.note_interruption if speech is not None else None,
            # Sous-titres de Maestro (§ 8 ter) : ce qu'il prononce, lu par sa fenêtre.
            captions=MaestroCaptions(self.signals.root) if isinstance(getattr(self.signals, "root", None), Path) else None,
            # 19/09/2026 : couper JARVIS pendant qu'il réfléchit ne coupe aucune
            # phrase — il n'y en a pas. Ce fil-là abandonne le tour : la file de
            # parole est purgée et Core arrête la tâche du cerveau. Ce que le
            # tour avait lancé continue.
            on_turn_abandoned=speech.abandon_turn if speech is not None else None,
            # L'ordonnanceur ne parle pas par-dessus l'utilisateur, et décide
            # seul si un accusé de réception sert encore.
            on_user_speech=speech.note_user_speech if speech is not None else None,
            # Orbe verte tant que la voix de l'utilisateur est captée.
            on_user_voice=self.user_voice,
            on_reflex=speech.request_reflex if speech is not None else None,
            # Slice 07 : le contrat de manifestation du mode présentation. Il
            # est câblé dans **toutes** les architectures continues, et la
            # porte reste inerte hors PRESENTATION (Décision 14).
            on_addressed_turn=speech.note_addressed_turn if speech is not None else None,
            output_admission=speech.output_admission if speech is not None else None,
            engagement_window_s=self.engagement_window_s,
            auto_turn=self.auto_turn,
            continuous=self.continuous,
            direct_conversation=self.conversation_architecture is not None,
            on_conversation=speech.request_conversation if self.conversation_architecture is not None and speech is not None else None,
            journal=self.journal,
            # Solo Owner (tâche 05) : qui a le droit de couper JARVIS.
            barge_in_authority=barge_in_authority,
            barge_in_decider=self.barge_in_decider,
            evidence_store=self.evidence_store,
            owner_source=owner_source,
            # Tâche 07 : vérificateur perdu en cours de session → alerte.
            on_authorization_refused=self.authorization_lost if owner_source is not None else None,
            # Décision 19 : en mode continu, Voice ne possède plus le modèle
            # fort. Ne pas transmettre la passerelle rend l'interdiction
            # structurelle plutôt que conventionnelle — le bridge n'a
            # simplement plus de quoi appeler Claude.
            claude=None if self.continuous else self.claude,
            conversation_events=self.conversation_events,
            # Slice 04 (P2) : l'autorité d'un tour en PRESENTATION. Lu
            # paresseusement, comme pour l'ordonnanceur : `None` hors séance, et
            # le routage reste celui d'avant.
            presentation_turns=self.presentation_turns,
        )
        self._bridge = bridge
        if speech is not None:
            # Seul le bridge sait si une sortie joue encore localement.
            speech.output_alive = bridge.output_pending
            speech.live_output_busy = bridge.live_output_busy
            # Slice 13 : un évènement de l'écran coupe Maestro par LA séquence du barge-in, jamais une autre.
            speech.interrupt_output = bridge.interrupt_for_event
            await speech.start()
        self._bridge_task = asyncio.create_task(bridge.run(), name="jarvis-realtime-bridge")
        if greeting_due and speech is not None:
            self._greeted = True
            speech.greet(greeting_text(await self._active_board()))
        # Les fins de tâche reçues pendant le repos (ou l'ouverture) passent à l'ordonnanceur, qui
        # les dit ; le veilleur se tait tant que la séance écoute elle-même.
        if self._completion_watcher is not None:
            self._completion_watcher.listening = False
        pending, self._pending_completions = self._pending_completions, []
        self._completion_wake.clear()
        for payload in pending:
            if speech is None or not speech.announce_missed_result(payload):
                self._trace("voice.completion.not_said", "Fin de tâche non transmise à la parole",
                            level="warning", data={"code": "completion_not_announced",
                                                   "speech_id": payload.get("id") or payload.get("speech_id")})

    async def _active_board(self) -> object:
        """`GET /v1/boards/active` pour l'accueil, ou `None` : un échec ne coûte que la reprise proposée."""

        reader = getattr(self.core, "active_board", None)
        if not callable(reader):
            return None
        try:
            return await reader()
        except Exception as exc:  # noqa: BLE001 - l'accueil se dit sans titre
            self._trace("voice.greeting.board_unavailable", "Board actif illisible : accueil sans reprise",
                        level="warning", data={"exception_type": type(exc).__name__})
            return None

    def presentation_session(self):
        """La séance PRESENTATION vivante, ou rien.

        Deux sources, une seule réponse. La composition complète (Slice 11) est
        interrogée d'abord ; `presentation_audio=` reste accepté parce que la
        Slice 05 a livré ce paramètre et que ses tests le passent seul, sans
        voie ambiante ni tour adressé. Un composition root qui fournit les deux
        n'existe pas.
        """

        coordinator = self.presentation
        if coordinator is not None:
            return coordinator.audio
        return self.presentation_audio

    def presentation_turns(self):
        """Le service de tour adressé de la séance vivante, ou rien (Slice 10)."""

        coordinator = self.presentation
        return None if coordinator is None else coordinator.turns

    def _shared_input_source(self):
        """L'entrée partagée à donner au bridge, ou rien (Slice 05).

        Deux conditions, toutes les deux nécessaires : un composition root a
        fourni une capture PRESENTATION, **et** le mode effectif annoncé par
        Core est bien PRESENTATION. En SIMPLE la réponse est toujours `None`, et
        le chemin existant n'est pas seulement inchangé : il n'est pas atteint.

        Une capture PRESENTATION présente mais pas démarrée ne fait pas tomber
        le tour — ce serait perdre la parole de l'utilisateur pour une panne de
        périphérique. Le bridge ouvre alors son propre flux, **un seul**, et le
        dit à `error` : c'est dégradé, jamais silencieux.
        """

        session = self.presentation_session()
        if session is None:
            return None
        from jarvis.domain.interaction_mode import InteractionMode

        if self.interaction_mode.mode is not InteractionMode.PRESENTATION:
            return None
        try:
            return session.realtime_input_source()
        except Exception as exc:
            self._trace(
                "voice.presentation_capture_unavailable",
                f"Capture PRESENTATION partagée indisponible: {type(exc).__name__}: {exc}. "
                "Le tour s'ouvre sur le micro direct, seul flux d'entrée.",
                level="error",
                data={"code": getattr(exc, "code", "presentation_capture_unavailable")},
            )
            return None

    def _duplex_capture(self) -> object | None:
        """Le traitement duplex du micro, créé au premier réveil puis réutilisé."""

        if self.capture_factory is None:
            return None
        if self._capture is None:
            try:
                self._capture = self.capture_factory()
            except Exception as exc:
                # Sans lui, le micro part brut : dégradé, pas bloquant.
                self._trace(
                    "voice.duplex_unavailable",
                    f"Traitement duplex du micro indisponible: {type(exc).__name__}: {exc}",
                    level="warning",
                    data={"code": "duplex_capture_unavailable"},
                )
                self.capture_factory = None
                self._report_capture(None, phase="activation")
                return None
        reset = getattr(self._capture, "reset", None)
        if reset is not None:
            reset()
        self._report_capture(self._capture, phase="activation")
        return self._capture

    def _report_capture(self, capture: object | None, *, phase: str) -> None:
        """Déposer l'état effectif de la capture duplex pour le Control Center (tâche 08).

        Ce que Voice applique vraiment : annulation d'écho active, jamais
        construite (LiveKit absent ou en échec) ou tombée en cours de session
        (`canceller_failed`, la capture continue alors avec la garde seule) ;
        disponibilité du vérificateur et fenêtres perdues par sa file. Lu
        par attributs, sans rien exiger de la capture ; jamais bloquant.
        """

        requested = self.echo_cancellation
        if capture is None:
            active, code = False, "duplex_capture_unavailable"
        elif getattr(capture, "canceller", None) is None:
            active, code = False, ("aec_disabled" if requested is False else "aec_unavailable")
        elif getattr(capture, "canceller_failed", False) is True:
            active, code = False, "aec_failed"
            if not self._aec_failure_traced:
                self._aec_failure_traced = True
                self._trace(
                    "voice.duplex",
                    "Annulation d'écho tombée en cours de session : garde d'écho seule jusqu'au redémarrage de Voice",
                    level="warning",
                    data={"echo_cancellation": False, "requested": True, "code": "duplex_aec_failed"},
                )
        else:
            active, code = True, "aec_active"
        writer = getattr(self.signals, "capture", None)
        if writer is None:
            return
        try:
            observer = getattr(capture, "observer", None)
            verifier: dict[str, object] | None = None
            if observer is not None and hasattr(observer, "availability"):
                availability = observer.availability
                dropped = getattr(observer, "dropped_ms", 0)
                verifier = {
                    "availability": str(getattr(availability, "value", availability)),
                    "dropped_ms": dropped if isinstance(dropped, int) and not isinstance(dropped, bool) else 0,
                }
            writer(
                {
                    "echo_cancellation": {"requested": requested, "active": active, "code": code},
                    "verifier": verifier,
                    # Réglage que ce vérificateur sert, pour que le Control
                    # Center reconnaisse un constat périmé (redémarrage attendu).
                    "speaker_verification": (
                        None if self.authorization_error is not None else self.authorization.verification.value
                    ),
                    # `voice_arch` reste le champ opérationnel historique et
                    # vaut donc `legacy` pour une architecture explicite. Ces
                    # deux identifiants permettent au lecteur d'attribuer le
                    # constat à la composition exacte sans réinterpréter ce
                    # champ de compatibilité.
                    "configuration_id": self.configuration_id,
                    "architecture": (
                        self.conversation_architecture.value
                        if self.conversation_architecture is not None
                        else self.voice_arch.value
                    ),
                    "arch": self.voice_arch.value,
                    "phase": phase,
                }
            )
        except Exception as exc:
            # Le Control Center verra un état plus ancien ; Voice continue.
            self._trace(
                "voice.capture_report_failed",
                f"État de la capture non publié : {type(exc).__name__}",
                level="warning",
                data={"code": "capture_report_failed"},
            )

    def _barge_in_policy(self, capture: object | None):  # noqa: ANN202 - (BargeInAuthority, OwnerStateSource | None)
        """Autorité du barge-in pour la session qui s'ouvre (Solo Owner, tâche 05).

        Salle ouverte (défaut, et retour arrière) : l'autorité acoustique
        d'avant, sans rien tracer de plus. Solo Owner : la confirmation du
        propriétaire, par le vérificateur branché sur la capture duplex.

        Appelé une fois l'activation acceptée (`_authorization_refusal`) : un
        Solo Owner inapplicable ne vient jamais jusqu'ici, il est refusé
        avant, sans repli sur la salle ouverte (tâche 07). Un vérificateur qui
        lâche entre-temps (chargement du modèle pendant la connexion au
        fournisseur) est l'affaire du bridge : il referme l'entrée dès son
        abonnement et désactive la session en le disant. Sans source d'état du
        tout, lever plutôt que dégrader.
        """

        from jarvis.runtime.realtime_audio import BARGE_IN_AUTHORITY_KIND, BargeInAuthority

        authorization = self.authorization
        if not authorization.owner_enforced:
            return BargeInAuthority.ACOUSTIC, None
        source = self._owner_state_source(capture)
        if source is None:
            raise ConfigurationError(
                "Solo Owner sans vérificateur de locuteur branché : l'activation aurait dû être refusée."
            )
        self._trace(
            BARGE_IN_AUTHORITY_KIND,
            "Solo Owner : seule la voix du propriétaire coupe JARVIS et devient un tour",
            data={
                "conversation_id": self.runtime.conversation_id,
                "conversation_mode": authorization.mode.value,
                "speaker_verification": authorization.verification.value,
                "arch": self.voice_arch.value,
                "configured": BargeInAuthority.OWNER.value,
                "availability": self._availability_of(source).value,
                "authority": BargeInAuthority.OWNER.value,
                "status": AuthorizationStatus.READY.value,
            },
        )
        return BargeInAuthority.OWNER, source

    @staticmethod
    def _availability_of(source: object | None) -> VerifierAvailability:
        if source is None:
            return VerifierAvailability.NOT_INSTALLED
        try:
            return VerifierAvailability(getattr(source, "availability"))
        except Exception:
            return VerifierAvailability.FAILED

    @staticmethod
    def _owner_state_source(capture: object | None):  # noqa: ANN205 - OwnerStateSource | None
        """L'état du propriétaire publié par le vérificateur de la capture, s'il y en a un."""

        source = getattr(capture, "observer", None)
        if not all(hasattr(source, name) for name in ("add_owner_listener", "owner_state", "availability")):
            return None
        return source

    def _authorization_refusal(self, capture: object | None) -> tuple[str, str, dict[str, object]] | None:
        """Pourquoi la session qui s'ouvre ne peut pas appliquer Solo Owner, ou None (tâche 07).

        Même verdict que le Control Center (`assess_authorization`, même
        ordre des raisons), plus ce que seul Voice voit : le vérificateur
        réellement branché et sa disponibilité, et une capture capable de
        retenir la voix du propriétaire. Rend (code, message, détails).
        """

        error = self.authorization_error
        if error is not None:
            return (
                error.code,
                f"Réglage de conversation invalide : {error} Voice n'écoute pas tant qu'il n'est pas "
                "corrigé dans runtime/control-center-settings.json (ou conversation_mode remis sur "
                "open_room) ; relancez ensuite Voice.",
                {},
            )
        authorization = self.authorization
        if not authorization.owner_enforced:
            return None
        availability = self._availability_of(self._owner_state_source(capture))
        details: dict[str, object] = {"availability": availability.value}
        assessment = assess_authorization(authorization, availability, continuous=self.continuous)
        if assessment.status is AuthorizationStatus.REFUSED:
            return assessment.code, assessment.message, details
        if not isinstance(getattr(capture, "owner_buffer_ms", None), int) or capture.owner_buffer_ms <= 0:  # type: ignore[union-attr]
            return (
                "solo_owner_capture_unsupported",
                "Mode Solo Owner refusé : la capture duplex n'a pas de tampon de rejeu du propriétaire, elle "
                "ne pourrait pas écarter les autres voix sans perdre le début de vos phrases. Voice n'écoute "
                "pas dans ce mode. Retour arrière : conversation_mode sur open_room, puis relancez Voice.",
                details,
            )
        return None

    def _refuse_activation(self, code: str, message: str, details: dict[str, object], *, phase: str) -> None:
        """Solo Owner inapplicable : ne pas écouter, et dire pourquoi (trace, alerte, Control Center)."""

        from jarvis.runtime.realtime_audio import AUTHORIZATION_REFUSED_KIND

        error = self.authorization_error
        self._trace(
            AUTHORIZATION_REFUSED_KIND,
            message,
            level="warning",
            data={
                "conversation_id": self.runtime.conversation_id,
                "conversation_mode": None if error is not None else self.authorization.mode.value,
                "speaker_verification": None if error is not None else self.authorization.verification.value,
                "arch": self.voice_arch.value,
                "phase": phase,
                "code": code,
                **details,
            },
        )
        if self.signals is not None:
            self.signals.alert(message)
        self._report_authorization("refused", code=code, message=message, phase=phase)

    def _announce_static_refusal(self) -> None:
        """Au démarrage : dire tout de suite ce qui refusera chaque réveil, sans attendre le premier.

        Seules les raisons connues sans ouvrir la capture : réglage illisible,
        Solo Owner sous `legacy`. Le vérificateur, lui, se juge au réveil.
        """

        if self.authorization_error is None and not (self.authorization.owner_enforced and not self.continuous):
            return
        refusal = self._authorization_refusal(None)
        if refusal is not None:
            self._refuse_activation(*refusal, phase="startup")

    async def authorization_lost(self, code: str, message: str) -> None:
        """Le bridge a refermé Solo Owner en cours de session (vérificateur perdu, tâche 07).

        La trace est déjà écrite par le bridge ; ici, ce que l'utilisateur et
        le Control Center voient. Le bridge désactive ensuite la session.
        """

        if self.signals is not None:
            self.signals.alert(message)
        self._report_authorization("refused", code=code, message=message, phase="session")

    def _report_authorization(self, status: str, *, code: str = "", message: str = "", phase: str) -> None:
        """Déposer l'état réel de l'autorisation pour le Control Center (`voice.authorization.runtime`)."""

        writer = getattr(self.signals, "authorization", None)
        if writer is None:
            return
        error = self.authorization_error
        try:
            writer(
                {
                    "status": status,
                    "code": code or None,
                    "problem": message or None,
                    "conversation_mode": None if error is not None else self.authorization.mode.value,
                    "arch": self.voice_arch.value,
                    "phase": phase,
                }
            )
        except Exception as exc:
            # Le Control Center verra un état plus ancien ; Voice continue.
            self._trace(
                "voice.authorization_report_failed",
                f"État de l'autorisation non publié : {type(exc).__name__}",
                level="warning",
                data={"code": "authorization_report_failed"},
            )

    def _source_trace(self, label: object) -> dict[str, object]:
        """Vocabulaire des traces : `source` normalise (`manual_key`/`wake_word`), `keyword` brut.

        Journal seulement. `submit_active_turn(source=...)` ne porte aucune semantique en aval
        (l'etiquette n'est lue que par ces traces) : son comportement ne change pas.
        """

        source = activation_source_for_label(label, manual_key=self.manual_wake_key)
        origin: dict[str, object] = {} if source is None else {"source": source.value}
        if isinstance(label, str) and label:
            origin["keyword"] = label
        return origin

    async def submit_active_turn(self, *, source: str) -> bool:
        bridge = self._bridge
        if self.runtime.state is not VoiceLifecycleState.ACTIVE or bridge is None:
            return False
        self._turn_submitted = True
        origin = self._source_trace(source)
        self._trace("voice.manual_submit", "Manual key submitted the active turn", data=origin)
        try:
            submitted = await bridge.submit_input()
            if not submitted:
                if self.signals is not None:
                    self.signals.alert(
                        "Enregistrement trop court. Relancez l'écoute, attendez l'état LISTENING, "
                        "puis parlez avant d'envoyer."
                    )
                await self.mute()
            return submitted
        except Exception as exc:
            self.runtime.state = VoiceLifecycleState.ERROR
            if self.signals is not None:
                self.signals.alert(f"Impossible d'envoyer la commande: {exc}")
            self._trace(
                "voice.input_submit_failed",
                str(exc),
                level="error",
                data={**origin, "code": "voice_input_submit_failed"},
            )
            await self.mute()
            raise

    async def mute(self, reason=None) -> None:
        from jarvis.domain.voice_frontend import VoiceStopReason
        reason = reason or VoiceStopReason.USER
        if self._mute_task is None or self._mute_task.done():
            initiator = asyncio.current_task()
            if self._bridge_task is not None and self._bridge_task is not initiator:
                self._bridge_task.cancel()  # Stop admission before yielding to the owner task.
            self._mute_task = asyncio.create_task(self._mute_owned(initiator, reason), name="jarvis-voice-mute-owner")
            self._mute_task.add_done_callback(lambda task: None if task.cancelled() else task.exception())
        await asyncio.shield(self._mute_task)

    async def _mute_owned(self, initiator: asyncio.Task | None, reason) -> None:
        # Arrêté en premier : la parole en file doit périmer avant que la
        # session ne se ferme, et non partir vers un websocket mourant. Ce que
        # l'utilisateur a coupé ne se rattrape pas par une reprise surprise
        # (Décision 33) ; le résultat reste dans Core.
        speech, self._speech = self._speech, None
        if speech is not None:
            await speech.stop()
        self._forget_brain_display()
        bridge, self._bridge = self._bridge, None
        if bridge is not None:
            self._pending_audio = bridge.audio
        bridge_task, self._bridge_task = self._bridge_task, None
        inside_bridge = bridge_task is not None and bridge_task is initiator
        if bridge_task is not None and not inside_bridge:
            if not bridge_task.cancelling():
                bridge_task.cancel()
            await asyncio.gather(bridge_task, return_exceptions=True)
        # Plus de bridge, plus de voix captée. Remis ici et non en fin de
        # fermeture : une clôture non confirmée sort plus haut, et la session
        # suivante s'ouvrait verte.
        self._user_voice = False
        audio_closed = await self._reconcile_audio_close()
        if not inside_bridge and audio_closed:
            # Micro fermé (le bridge a refermé l'audio) : la capture duplex
            # oublie la session — état du propriétaire compris. Appelé depuis
            # le bridge lui-même, le micro vit encore : l'activation suivante
            # s'en chargera.
            self._end_capture_session()
        session, self._session = self._session, None
        live_record = None
        if session is not None:
            owner = getattr(session, "_lifecycle_owner", None)
            live_record = getattr(owner, "record", None)
            self._metric_live_record = live_record
            try:
                if not await self._close_provider_session(session, reason=reason):
                    return
            except Exception:
                if getattr(session, "canonical_history", False):
                    self._pending_canonical_close = session
                    self.runtime.state = VoiceLifecycleState.ERROR
                raise
            live_record = getattr(owner, "record", live_record)
            self._metric_live_record = live_record
        elif self._pending_canonical_close is not None:
            if not await self._close_provider_session(self._pending_canonical_close, reason=reason):
                return
        if not audio_closed:
            # The provider may already be STOPPED; device ownership is separate.
            self.runtime.state = VoiceLifecycleState.ERROR
            self._visual("thinking")  # Cleanup is pending; ERROR belongs to lifecycle + alert.
            if self.signals is not None:
                self.signals.alert("Audio cleanup is still pending. Voice cannot reopen yet.")
            return
        if not self._stop.is_set() and not self._microphone_muted:
            # Micro coupé : le mot d'éveil reste suspendu (la touche, elle, reste armée depuis l'activation).
            await self.wakeword.resume()
        self._turn_submitted = False
        # La session s'en va : plus personne ne réfléchit pour cet écran, et
        # la veille qui suit ne doit pas être repeinte en violet.
        self._brain_working = False
        self._user_voice = False
        self.runtime.state = VoiceLifecycleState.BACKGROUND
        if self._metrics is not None:
            self._finish_metrics("stopped", live_record=live_record)
        # Repos : IDLE quand c'est l'inactivité qui a fermé la séance (la parole peut la rouvrir),
        # SLEEP sinon (l'utilisateur a coupé, panne, changement de Board) ou si l'inactivité totale
        # est déjà atteinte.
        from jarvis.domain.voice_frontend import VoiceStopReason
        idle_close = reason is VoiceStopReason.IDLE and self.sleep_timeout_s is not None and not self._sleep_due()
        self._enter_rest(RestLevel.IDLE if idle_close else RestLevel.SLEEP,
                         reason=getattr(reason, "value", str(reason)))
        if self._completion_watcher is not None:
            # Consigne de l'utilisateur (2026-10-29), qui amende la Décision 33 : « je ne me réveille qu'au
            # Hey Jarvis ou si je reçois une notification de tâche complète ». Une fin de tâche entière
            # rouvre donc la séance après tout retour au repos, coupure volontaire comprise. Seule la voix
            # coupée (Off) l'empêche : Voice n'est alors plus lancée.
            self._completion_watcher.listening = True
        self._trace("voice.background", "Voice returned to background", data={"rest": self._rest.value})

    async def _close_provider_session(self, session, *, reason=None) -> bool:
        if reason is not None and self._unconfirmed_close_reason is None:  # la première raison, pas celle des relectures
            self._unconfirmed_close_reason = reason
        stop = getattr(session, "stop", None)
        result = await stop(reason) if reason is not None and callable(stop) else await session.close()
        if isinstance(result, VoiceOperationResult) and (
            result.status is not VoiceOperationStatus.COMPLETED or result.state is not FrontendState.STOPPED
        ):
            self._pending_canonical_close = session
            self.runtime.state = VoiceLifecycleState.ERROR
            self._trace("voice.provider_close_pending", "Provider closure remains unconfirmed", level="warning",
                        data={"code": "voice_close_unconfirmed", "frontend_state": result.state.value})
            if self.signals is not None:
                self.signals.alert("Voice session closure is unconfirmed. A new session cannot open yet.")
            return False
        if self._pending_canonical_close is session:
            self._pending_canonical_close = None
        return True

    async def _reconcile_audio_close(self) -> bool:
        audio = self._pending_audio
        if audio is None:
            return True
        try:
            closed = await audio.close()
        except Exception as exc:
            self.runtime.state = VoiceLifecycleState.ERROR
            self._trace("voice.device_cleanup_failed", "Audio cleanup failed; device remains owned", level="error",
                        data={"code": "voice_device_cleanup_failed", "exception_type": type(exc).__name__})
            return False
        if closed is False or getattr(audio, "cleanup_pending", False):
            self.runtime.state = VoiceLifecycleState.ERROR
            self._trace("voice.device_cleanup_pending", "Audio cleanup pending; activation unavailable", level="warning",
                        data={"code": "voice_device_cleanup_pending", "cleanup_pending": True})
            return False
        self._pending_audio = None
        return True

    async def _close_failed_evidence(self) -> None:
        try:
            await self.mute()
        except Exception as exc:
            self._trace("voice.evidence_cleanup_pending", "Voice close requires Core reconciliation", level="error",
                        data={"code": "voice_close_reconciliation_pending", "exception_type": type(exc).__name__})

    def _end_capture_session(self) -> None:
        if self._capture is not None:
            # Avant la remise à zéro, qui rend au vérificateur sa disponibilité
            # déclarée : c'est l'état de la session écoulée qu'on publie.
            self._report_capture(self._capture, phase="session_end")
        reset = getattr(self._capture, "reset", None)
        if reset is None:
            return
        try:
            reset()
        except Exception as exc:
            # Best effort : l'activation suivante remet de toute façon la
            # capture à zéro.
            self._trace(
                "voice.duplex_reset_failed",
                f"Remise à zéro de la capture duplex impossible: {type(exc).__name__}",
                level="warning",
                data={"code": "duplex_reset_failed"},
            )

    async def addressed_activity(self) -> None:
        self.activity.reset(AddressingDecision.ADDRESSED)
        self._engaged()

    async def ambient_activity(self) -> None:
        """Signal entendu mais pas adressé : il ne réarme rien (Décision 10).

        Le tracker ignore volontairement une remise à zéro AMBIENT. Passer
        quand même par ici plutôt que d'ignorer l'évènement rend la règle
        explicite et testable : du bruit, une conversation de fond ou une
        transcription partielle ne prolongent jamais la session.
        """

        self.activity.reset(AddressingDecision.AMBIENT)

    async def brain_activity(self) -> None:
        """Un signal de vie du cerveau réarme le délai d'inactivité (Décision 32).

        Le travail long vit désormais dans Core : sans ce réarmement, un cerveau
        qui travaille trois minutes verrait la voix repasser au fond au bout de
        quatre-vingt-dix secondes, et son résultat n'aurait plus de bouche.

        Le délai repart du **dernier** évènement cerveau, jamais d'une échéance
        fixe : un cerveau bloqué ou muet finit donc par rendre la session, au
        lieu de tenir le micro ouvert indéfiniment. Exception voulue : un délai
        de 0 (« jamais ») laisse la session ouverte jusqu'à la touche de réveil
        ou un mute vocal, cerveau actif ou non.
        """

        from jarvis.domain.voice_architecture import VoiceArchitectureId
        if self.conversation_architecture is not VoiceArchitectureId.DUPLEX:
            self.activity.reset(AddressingDecision.ADDRESSED)

    async def turn_completed(self) -> None:
        """Fin d'un tour en mode continu : on réécoute, on ne se tait pas.

        La réponse achevée est de la parole utile de JARVIS, donc elle réarme
        le délai (Décision 10), mais elle ne touche pas au cycle de vie : la
        session reste ACTIVE jusqu'à un mute, un délai dépassé ou une panne.
        """

        from jarvis.domain.voice_architecture import VoiceArchitectureId
        if self.conversation_architecture is not VoiceArchitectureId.DUPLEX:
            self.activity.reset(AddressingDecision.ADDRESSED)
        self._trace(
            "voice.turn_completed",
            "Tour terminé, la session continue d'écouter",
            data={"conversation_id": self.runtime.conversation_id},
        )
        await self.visual_listening()

    async def visual_listening(self) -> None:
        """Session ouverte, en attente : WAIT. Le vert ne vient que de `user_voice`."""

        if self.runtime.state is VoiceLifecycleState.ACTIVE:
            self._visual("waiting")

    async def user_voice(self, active: bool) -> None:
        """Le bridge capte la voix de l'utilisateur, ou ne la capte plus.

        Republie l'état demandé : la couleur en est dérivée (`_displayed`).
        Le délai d'inactivité, lui, est réarmé par `check_timeout` tant que
        cette voix dure.
        """

        self._user_voice = bool(active)
        if active:
            self._last_user_voice_at = self.clock.now()
        if self.runtime.state is VoiceLifecycleState.ACTIVE:
            self._visual(self._requested_visual)

    async def visual_idle(self) -> None:
        """Veille affichée alors que la session reste ACTIVE (mode continu).

        Le micro n'est pas fermé et le cycle de vie ne bouge pas : seul
        l'écran redescend. Une phrase qui n'était pas pour JARVIS ne doit ni
        l'allumer ni lui faire prendre la parole ; le réveil (touche ou
        « Jarvis… ») continue de passer, et rallume l'écoute.
        """

        if self.runtime.state is VoiceLifecycleState.ACTIVE:
            # Maestro : hors fenêtre il faut redire son nom, et l'orbe le montre (gris), au lieu du bleu de l'écoute.
            self._visual("sleep" if self.visible_sleep else "waiting")

    def _refresh_engagement_visual(self) -> None:
        """Maestro : faire suivre l'orbe à la fenêtre d'engagement, qui expire sans évènement (tic de supervision).

        Bleu (`waiting`) tant que la personne est écoutée sans dire « Maestro », gris (`sleep`) quand la fenêtre est
        retombée. Seuls ces deux états de repos sont touchés : parler, réfléchir et l'écoute verte gardent les leurs.
        """

        if not self.visible_sleep or self.runtime.state is not VoiceLifecycleState.ACTIVE:
            return
        engaged = getattr(self._bridge, "engaged", None)
        if not isinstance(engaged, bool):
            return
        requested = self._requested_visual
        if not engaged and requested in {"waiting", "listening"}:
            self._visual("sleep")
        elif engaged and requested == "sleep":
            self._visual("waiting")

    async def visual_thinking(self) -> None:
        if self.runtime.state is VoiceLifecycleState.ACTIVE:
            self._visual("thinking")
            self._arm_settle_thinking()

    def _arm_settle_thinking(self) -> None:
        """Le violet d'une délégation ne dure que le temps où la voix elle-même est occupée (`THINKING_BRAIN_GRACE_S`)."""

        task, self._settle_thinking_task = getattr(self, "_settle_thinking_task", None), None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
        if not (self._brain_working or self._brain_busy):
            return
        try:
            self._settle_thinking_task = asyncio.get_running_loop().create_task(
                self._settle_thinking(), name="jarvis-voice-settle-thinking")
        except RuntimeError:
            self._settle_thinking_task = None

    async def _settle_thinking(self) -> None:
        await asyncio.sleep(self.THINKING_BRAIN_GRACE_S)
        self._settle_thinking_task = None
        if (self.runtime.state is VoiceLifecycleState.ACTIVE and self._requested_visual == "thinking"
                and (self._brain_working or self._brain_busy)):
            self._visual("waiting")

    async def visual_speaking(self) -> None:
        if self.runtime.state is VoiceLifecycleState.ACTIVE:
            # This callback follows an accepted local device write. It is real
            # conversational activity; backend progress/usage callbacks are not.
            self.activity.reset(AddressingDecision.ADDRESSED)
            self._engaged()
            self._last_output_at = self.clock.now()
            self._visual("speaking")

    def _wire_announcement_hold(self, speech: SpeechScheduler) -> None:
        """Slice 13 : les annonces retenues pendant que la personne parle, vues dans la fenêtre (`VisualSignalBus.voice_hold`),
        libérées par un clic de la fenêtre ou par un « vas-y » de la personne (`LiveFrontendSession.go_ahead_handler`)."""

        signals = self.signals
        if signals is not None:
            speech.hold_publish = signals.voice_hold
            speech.hold_release_poll = lambda: (signals.read_voice_hold_request() or {}).get("request_id")
            # Un clic d'avant cette séance ne libère rien.
            speech._hold_handled_request = speech.hold_release_poll()
            signals.voice_hold(None)
        if hasattr(self._session, "go_ahead_handler"):
            self._session.go_ahead_handler = speech.release_hold
        if hasattr(self._session, "rejection_handler"):
            self._session.rejection_handler = speech.cancel_held_by_person

    # -- boutons de la fenêtre : couper le micro, couper le son (Slice 16) ------------------------------------

    @property
    def microphone_muted(self) -> bool:
        return self._microphone_muted

    @property
    def sound_muted(self) -> bool:
        return self._sound_muted

    def mute_report(self) -> dict[str, object]:
        """Ce que Voice applique vraiment, publié pour la fenêtre (`VisualSignalBus.voice_mute`)."""

        return {"microphone": self._microphone_muted, "sound": self._sound_muted}

    def _apply_mutes(self, audio: object) -> None:
        """Reposer les deux coupures sur un objet audio (nouvelle séance, ou bouton pressé pendant la séance)."""

        for name, value in (("set_input_muted", self._microphone_muted), ("set_output_muted", self._sound_muted)):
            setter = getattr(audio, name, None)
            if callable(setter):
                setter(value)

    def _current_audio(self) -> object | None:
        return getattr(self._bridge, "audio", None)

    async def set_microphone_muted(self, muted: bool, *, source: str = "window") -> bool:
        """Couper / rendre le micro sans fermer la séance. Rend True si l'état a changé.

        Coupé : l'audio de la séance envoie du silence (rien n'atteint le fournisseur, ni le barge-in, ni l'orbe
        verte) ; au repos, le mot d'éveil et le détecteur de parole d'IDLE sont suspendus — la touche reste armée.
        Le temps coupé compte comme du silence pour les minuteurs (la séance retombe en IDLE puis SLEEP comme dans
        une pièce silencieuse). Rendu : un engagement, comme un réveil — séance ouverte, délai d'inactivité réarmé ;
        au repos, retour en IDLE (la parole rouvre la séance) et horloge de SLEEP repartie.
        """

        muted = bool(muted)
        if muted == self._microphone_muted:
            return False
        self._microphone_muted = muted
        audio = self._current_audio()
        if audio is not None:
            self._apply_mutes(audio)
        background = self.runtime.state is VoiceLifecycleState.BACKGROUND
        if muted:
            if self._user_voice:
                await self.user_voice(False)  # l'orbe ne reste pas verte sur une voix que Maestro n'entend plus
            self._set_speech_listening(False)
            if background:
                await self.wakeword.suspend_for_active_session()
        else:
            self._engaged()
            self.activity.reset()
            if background and not self._stop.is_set():
                await self.wakeword.resume()
                if self.runtime.state is not VoiceLifecycleState.BACKGROUND:
                    # Une séance s'est ouverte pendant la reprise : son micro est le seul propriétaire.
                    await self.wakeword.suspend_for_active_session()
                elif self.sleep_timeout_s is not None and self.idle_speech_wake:
                    self._enter_rest(RestLevel.IDLE, reason="microphone_unmuted")
        self._trace("voice.mute.microphone", "Micro de Maestro coupé" if muted else "Micro de Maestro rendu",
                    data={"muted": muted, "source": source, "runtime_state": self.runtime.state.value,
                          "rest_level": self._rest.value if self.runtime.state is VoiceLifecycleState.BACKGROUND
                          else None, "session_audio": audio is not None})
        return True

    def set_sound_muted(self, muted: bool, *, source: str = "window") -> bool:
        """Couper / rendre le son de Maestro. Rend True si l'état a changé. Les sous-titres continuent."""

        muted = bool(muted)
        if muted == self._sound_muted:
            return False
        self._sound_muted = muted
        audio = self._current_audio()
        if audio is not None:
            self._apply_mutes(audio)
        self._trace("voice.mute.sound", "Son de Maestro coupé" if muted else "Son de Maestro rendu",
                    data={"muted": muted, "source": source, "runtime_state": self.runtime.state.value,
                          "session_audio": audio is not None})
        return True

    def live_runtime_report(self) -> dict[str, object] | None:
        """Return scalar Duplex supervision data; Core still owns lifecycle truth."""
        from jarvis.domain.voice_architecture import VoiceArchitectureId
        if self.conversation_architecture is not VoiceArchitectureId.DUPLEX:
            return None
        session = self._session or self._pending_canonical_close
        owner = getattr(session, "_lifecycle_owner", None)
        record = getattr(owner, "record", None)
        session_id = getattr(record, "session_id", None)
        remaining = self.activity.remaining_seconds()
        waiting = False
        if remaining == 0 and self.runtime.state is VoiceLifecycleState.ACTIVE:
            waiting = not self._live_idle_ready()
        return {
            "session_id": session_id,
            "model_id": self.conversation_model,
            "configuration_id": self.configuration_id,
            "architecture": self.conversation_architecture.value if self.conversation_architecture else self.voice_arch.value,
            "runtime_state": self.runtime.state.value,
            "idle_enabled": self.activity.enabled,
            "idle_timeout_s": self.activity.timeout_s,
            "idle_remaining_s": remaining,
            "idle_waiting_for_safe_point": waiting,
        }

    def voice_runtime_report(self) -> dict[str, object]:
        session = self._session or self._pending_canonical_close
        return {
            "configuration_id": self.configuration_id,
            "architecture": self.conversation_architecture.value if self.conversation_architecture else self.voice_arch.value,
            "model_id": self.conversation_model,
            "conversation_id": self.runtime.conversation_id,
            "session_id": getattr(session, "session_id", None),
            "runtime_state": self.runtime.state.value,
            "rest_level": self._rest.value if self.runtime.state is VoiceLifecycleState.BACKGROUND else None,
        }

    def voice_channel_report(self, ack: dict[str, object] | None = None) -> dict[str, object]:
        """Le prochain rapport `POST /v1/voice/channel/report` ; chaque appel consomme un `seq`."""

        self._channel_seq += 1
        return {
            "schema_version": 1,
            "voice_incarnation_id": self.voice_incarnation_id,
            "seq": self._channel_seq,
            "lifecycle_state": self.runtime.state.value,
            "conversation_id": self.runtime.conversation_id,
            "ack": ack,
        }

    async def send_voice_channel_report(self, *, ack: dict[str, object] | None = None,
                                        timeout_s: float = VOICE_CHANNEL_REPORT_TIMEOUT_S) -> dict[str, object] | None:
        """Rapporter l'état du canal à Core ; la réponse (avec la demande en cours), ou `None` si Core n'a pas répondu.

        Ne lève jamais (sauf annulation) : la boucle de Voice et l'activation
        continuent sans Core. La panne est journalisée une fois par épisode,
        le retour aussi.
        """

        sender = getattr(self.core, "voice_channel_report", None)
        if not callable(sender):
            return None
        try:
            answer = await asyncio.wait_for(sender(self.voice_channel_report(ack), timeout_s=timeout_s), timeout_s)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - capture: journaled once per episode, never blocks Voice
            if not self._channel_report_failing:
                self._channel_report_failing = True
                self._trace("voice.channel.report_failed", "Voice channel report to Core failed", level="warning",
                            data={"code": getattr(exc, "code", None) or "voice_channel_report_failed",
                                  "exception_type": type(exc).__name__})
            return None
        if self._channel_report_failing:
            self._channel_report_failing = False
            self._trace("voice.channel.report_restored", "Voice channel report to Core restored")
        return answer if isinstance(answer, dict) else None

    async def check_timeout(self) -> bool:
        # IDLE -> SLEEP : l'inactivité totale (depuis le dernier engagement réel) a atteint le délai.
        if (self.runtime.state is VoiceLifecycleState.BACKGROUND and self._rest is RestLevel.IDLE
                and self._sleep_due()):
            self._enter_rest(RestLevel.SLEEP, reason="inactivity")
            return False
        # Délai à 0 : `expired()` ne devient jamais vrai, donc ni mute ni
        # `voice.timeout_deferred` à chaque tic de la boucle de supervision.
        if self.runtime.state is not VoiceLifecycleState.ACTIVE:
            return False
        self._refresh_engagement_visual()
        from jarvis.domain.voice_architecture import VoiceArchitectureId
        duplex = self.conversation_architecture is VoiceArchitectureId.DUPLEX
        if not duplex and self.activity.enabled and getattr(self._bridge, "output_live", False) is True:
            # Le minuteur de veille est suspendu pendant que JARVIS / Maestro parle : il ne repart qu'à la fin de sa
            # parole (`turn_completed`), jamais du début d'une longue réponse (cartes du 7 décembre 2026). Le fil
            # Live (Duplex) a sa propre preuve de sortie (`_live_user_active`).
            self.activity.reset()
            return False
        if self.activity.enabled and self._user_voice and self._user_voice_holds_session():
            # Toutes architectures : tant que le bridge capte la voix de
            # l'utilisateur (orbe vert) pendant une conversation engagée, la
            # séance ne se ferme pas sous lui. Le délai ne commence à courir
            # qu'une fois qu'il s'est tu, même au milieu d'une longue
            # explication (retour utilisateur du 4 décembre 2026). Hors
            # conversation, une voix de la pièce ne retient rien (Décision 10).
            # `_user_voice` retombe seul après un court silence local.
            self._last_user_voice_at = self.clock.now()
            self.activity.reset()
            return False
        if duplex and self.activity.enabled and self._live_user_active():
            self._last_user_voice_at = self.clock.now()
            # Tant que l'utilisateur parle, le délai repart de zéro à chaque tic :
            # il ne commence à courir qu'une fois qu'il s'est tu. Le fil Live
            # n'a pas de transcription finale qui le réarmerait en cours de route.
            self.activity.reset()
            return False
        if not self.activity.expired():
            return False
        if duplex and self._awaiting_reply():
            return False
        # Le délai mesure l'attente de l'utilisateur, pas la durée d'un outil.
        # Couper ici tuait une tâche Claude en plein travail : la session
        # revenait au fond sans un mot pendant que l'agent continuait, et son
        # résultat n'avait plus où revenir.
        #
        # Ce report garde tout son sens en legacy, où le travail long vit dans
        # la tâche du bridge. En mode continu il ne couvre plus que les outils
        # courts de Core : le travail du cerveau appartient à Core, qui survit
        # au retour au fond (Décision 11), et son résultat revient par
        # `/v1/events`. C'est l'ordonnanceur de parole qui réarme le délai à
        # chaque évènement `brain.*` (Décision 32) : le report ci-dessous n'a
        # donc pas à connaître le cerveau, et un cerveau silencieux finit par
        # laisser le délai expirer normalement.
        if duplex and not self._live_idle_ready():
            # Une parole en cours est de l'activité : sans ce réarmement le délai expirait pendant
            # un monologue et la session se coupait à la seconde où l'utilisateur se taisait.
            if self._live_user_active():
                self.activity.reset()
                self._idle_blocked_since = None
                self._last_user_voice_at = self.clock.now()
                return False
            # Ni parole ni sortie en cours, mais le point sûr (capteur inconnu, reprise immédiate en
            # attente) ne vient pas : il ne retient pas la séance indéfiniment, sinon la facture court.
            now = self.clock.now()
            if self._idle_blocked_since is None:
                self._idle_blocked_since = now
            if (now - self._idle_blocked_since).total_seconds() < IDLE_SAFE_POINT_MAX_S:
                return False
            self._trace("voice.timeout_forced", "Point sûr de fermeture introuvable : l'inactivité l'emporte",
                        level="warning", data={"code": "idle_safe_point_timeout",
                                               "waited_s": round((now - self._idle_blocked_since).total_seconds(), 1)})
        self._idle_blocked_since = None
        if not duplex and getattr(self._bridge, "tool_in_flight", False):
            self._trace(
                "voice.timeout_deferred",
                "Délai d'inactivité atteint mais un outil travaille encore : session maintenue",
                level="warning",
                data={"conversation_id": self.runtime.conversation_id, "code": "timeout_deferred_tool_running"},
            )
            self.activity.reset()
            return False
        self._trace("voice.timeout", "Useful activity timeout reached")
        if duplex:
            owner = getattr(self._session, "_lifecycle_owner", None)
            if owner is not None:
                try:
                    await owner.idle_candidate()
                except Exception:
                    return False
        from jarvis.domain.voice_frontend import VoiceStopReason
        await self.mute(VoiceStopReason.IDLE)
        return True

    def _user_voice_holds_session(self) -> bool:
        holds = getattr(self._bridge, "user_voice_holds_session", None)
        return holds is True

    def _awaiting_reply(self) -> bool:
        """L'utilisateur a parlé et JARVIS n'a rien dit depuis : la réponse se prépare (bornée par `IDLE_AWAIT_REPLY_S`)."""

        spoke = self._last_user_voice_at
        if spoke is None or (self._last_output_at is not None and self._last_output_at >= spoke):
            return False
        return (self.clock.now() - spoke).total_seconds() < IDLE_AWAIT_REPLY_S

    def _live_user_active(self) -> bool:
        """L'utilisateur parle, ou une parole est en cours de sortie : le délai repart de zéro."""
        from jarvis.domain.live_idle import LiveIdleEvidence
        evidence_reader = getattr(self._bridge, "live_idle_evidence", None)
        if not callable(evidence_reader):
            return False
        try:
            evidence = evidence_reader()
        except Exception:
            return False
        return isinstance(evidence, LiveIdleEvidence) and (evidence.user_speaking or evidence.output_pending)

    def _live_idle_ready(self) -> bool:
        from jarvis.domain.live_idle import LiveIdleEvidence
        evidence_reader = getattr(self._bridge, "live_idle_evidence", None)
        if not callable(evidence_reader):
            return False
        try:
            evidence = evidence_reader()
        except Exception:
            return False
        if not isinstance(evidence, LiveIdleEvidence):
            return False
        if not evidence.locally_idle:
            return False
        continuation = getattr(self._speech, "immediate_continuation_pending", False)
        return type(continuation) is bool and not continuation

    async def close(self) -> None:
        self._stop.set()
        # Le suiveur de mode **avant** la séance : un changement de mode arrivé
        # pendant la fermeture ne doit pas rouvrir ce qui est en train d'être
        # fermé.
        await self._stop_mode_follower()
        from jarvis.domain.voice_frontend import VoiceStopReason
        # La séance PRESENTATION **d'abord**, et l'ordre n'est pas une élégance.
        # Cette méthode a deux sorties anticipées plus bas — une fermeture de
        # fournisseur non confirmée, un nettoyage audio encore en vol — et
        # toutes deux rendent la main **avant** `self.wakeword.close()`. Fermer
        # la séance après `mute()` laisserait donc le micro de la salle ouvert
        # dans exactement les deux cas où l'arrêt se passe mal, c'est-à-dire là
        # où il compte. Le hub, lui, sait fermer sous ses abonnés : `close()`
        # les marque fermés et les réveille.
        if self.presentation is not None:
            await self.presentation.aclose("voice_stopped")
        await self.mute(VoiceStopReason.SHUTDOWN)
        if self._pending_canonical_close is not None:
            self._finish_metrics("uncertain")
            self._trace("voice.stop_pending", "Voice provider closure is still unconfirmed", level="warning",
                        data={"code": "voice_close_unconfirmed"})
            return
        if self._pending_audio is not None:
            self._finish_metrics("uncertain")
            # Retain capture/runtime references while native ownership survives.
            self._trace("voice.stop_pending", "Voice provider closed; audio cleanup still pending", level="warning",
                        data={"code": "voice_device_cleanup_pending", "cleanup_pending": True})
            return
        # Après `mute()` : le micro est fermé, plus aucune trame n'arrive. La
        # capture duplex libère son observateur (fil du vérificateur de
        # locuteur), dont l'arrêt peut attendre une fenêtre en cours de calcul.
        capture, self._capture = self._capture, None
        close_capture = getattr(capture, "close", None)
        if close_capture is not None:
            await asyncio.to_thread(close_capture)
        await self.wakeword.close()
        await self.core.close()
        if self.claude is not None:
            await self.claude.close()
        if self.signals is not None:
            self.signals.offline()
        self._trace("voice.stop", "Voice runtime stopped")

    async def mode_switch(self) -> None:
        """Stop the current frontend without cancelling Core-owned work."""
        from jarvis.domain.voice_frontend import VoiceStopReason
        await self.mute(VoiceStopReason.SWITCH)

    def switch_close_pending(self) -> bool:
        return self._pending_canonical_close is not None or self._pending_audio is not None

    #: Rythme de relecture d'une clôture incertaine. Chaque tour relance la
    #: fermeture locale (déjà échouée, donc instantanée) et trace un
    #: avertissement : à 0,1 s, la trace en recevait dix par seconde.
    PENDING_CLOSE_RECHECK_S = 1.0

    async def _release_if_core_resolved(self) -> bool:
        """Rendre la voix dès que Core n'a plus de session Live en suspens.

        La fermeture locale garde son résultat raté pour toujours : sans cette
        relecture, une session close par Core (expiration, ou constat de
        l'utilisateur depuis le Control Center) laissait Voice bloqué jusqu'à
        sa relance. Core est la seule autorité : une lecture impossible ne
        libère rien.
        """

        reader = getattr(self.core, "live_session_status", None)
        if not callable(reader):
            return False
        try:
            unresolved = await reader()
        except Exception:
            return False
        if unresolved is not None or not self.accept_reaped_live_close():
            return False
        self._trace("voice.live_close_released", "Core no longer holds an unresolved Live session",
                    data={"code": "voice_close_resolved_by_core"})
        self._unconfirmed_close_since = None
        await self._settle_voice_ledger()
        self.runtime.state = VoiceLifecycleState.BACKGROUND
        # Avec la raison d'origine : une séance fermée pour inactivité retrouve IDLE, pas SLEEP.
        released_reason, self._unconfirmed_close_reason = self._unconfirmed_close_reason, None
        await self.mute(released_reason)
        return True

    async def _settle_voice_ledger(self) -> None:
        """Core ne tient plus de séance Live en suspens : son registre vocal ne doit plus tenir l'ancienne pour incertaine.

        Sans cela la liaison de la séance suivante est refusée (`voice_ledger_bind_rejected`) même une fois
        la fermeture soldée. Au mieux : un échec est tracé, la séance suivante le dira.
        """

        settle = getattr(self.core, "settle_voice_session", None)
        conversation_id = self.runtime.conversation_id
        if not callable(settle) or conversation_id is None:
            return
        try:
            answer = await settle(conversation_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - best effort
            self._trace("voice.live_close_ledger_settle_failed", f"Registre vocal non soldé : {type(exc).__name__}",
                        level="warning", data={"code": "voice_ledger_settle_failed", "exception_type": type(exc).__name__})
            return
        self._trace("voice.live_close_ledger_settled", "Registre vocal soldé après fermeture incertaine",
                    data={"settled": bool(isinstance(answer, dict) and answer.get("settled"))})

    async def _recover_unconfirmed_close(self) -> bool:
        """Sortir d'une fermeture fournisseur non confirmée, sans boucle infinie ni voix bloquée.

        1. Core seul est juge : son réapeur durable attache la séance par le canal latéral et la solde ;
           Voice se libère dès qu'il n'a plus de séance en suspens (`_release_if_core_resolved`).
        2. Au bout de `UNCONFIRMED_CLOSE_ACK_AFTER_S` sans solde, la fermeture est constatée à la place de
           l'utilisateur (même route que son bouton, `operator_acknowledged`, usage conservé non final) et
           tracée en avertissement ; la voix peut alors se rouvrir. Une fois par épisode, puis relecture.
        """

        if await self._release_if_core_resolved():
            return True
        now = self.clock.now()
        if self._unconfirmed_close_since is None:
            self._unconfirmed_close_since = now
            self._trace("voice.live_close_unconfirmed", "Fermeture fournisseur non confirmée : Core la reprend",
                        level="warning", data={"code": "voice_close_unconfirmed_handed_to_core"})
            return False
        if (now - self._unconfirmed_close_since).total_seconds() < UNCONFIRMED_CLOSE_ACK_AFTER_S:
            return False
        reader = getattr(self.core, "live_session_status", None)
        acknowledge = getattr(self.core, "acknowledge_live_session_closed", None)
        if not callable(reader) or not callable(acknowledge):
            return False
        self._unconfirmed_close_since = now  # un nouvel essai dans le même délai, jamais en rafale
        try:
            record = await reader()
            if record is not None:
                await acknowledge(getattr(record, "session_id", None) or record["session_id"])
                self._trace("voice.live_close_auto_acknowledged",
                            "Fermeture jamais confirmée : constatée fermée (websocket coupé de notre côté)",
                            level="warning", data={"code": "voice_close_auto_acknowledged",
                                                   "after_s": UNCONFIRMED_CLOSE_ACK_AFTER_S})
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - capture: the next episode retries, the voice stays blocked meanwhile
            self._trace("voice.live_close_ack_failed", f"Constat de fermeture impossible : {type(exc).__name__}",
                        level="error", data={"code": "voice_close_ack_failed", "exception_type": type(exc).__name__})
            return False
        return await self._release_if_core_resolved()

    def accept_reaped_live_close(self) -> bool:
        """Release a local Live facade only after Core proves no unresolved lease."""
        pending = self._pending_canonical_close
        if pending is None or getattr(pending, "_lifecycle_owner", None) is None:
            return False
        self._pending_canonical_close = None
        self._finish_metrics("stopped")
        return True

    def _finish_metrics(self, status: str, *, live_record=None) -> None:
        metrics = self._metrics
        if metrics is None:
            return
        record = live_record if live_record is not None else self._metric_live_record
        try:
            metrics.finish(status=status, live_record=record)
        except Exception as exc:
            self._trace("voice.metrics.report_failed", "Voice benchmark report failed", level="error",
                        data={"code": "voice_metrics_report_failed",
                              "exception_type": type(exc).__name__})
        else:
            self._metrics = None
            self._metric_live_record = None

    def request_switch_exit(self) -> None:
        self._stop.set()
