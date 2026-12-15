from __future__ import annotations

import asyncio
import inspect
import os
from collections.abc import Callable, Mapping
import dataclasses
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import jarvis
from jarvis.adapters.fake_calendar import InMemoryCalendarBackend
from jarvis.adapters.jsonl_history import JsonlHistoryStore
from jarvis.adapters.process_tree import ref_alive
from jarvis.adapters.sqlite_conversation_events import SQLiteConversationEventStore
from jarvis.adapters.sqlite_mcp_plugins import SQLiteMcpPluginRepository
from jarvis.adapters.sqlite_scene import SQLiteSceneRepository
from jarvis.adapters.sqlite_state import SQLiteStateRepository
from jarvis.adapters.sqlite_workspace_board import SQLiteBoardRepository
from jarvis.adapters.sqlite_session_context import SQLiteContextRepository
from jarvis.adapters.context_workspace import FileContextWorkspaces
from jarvis.adapters.board_memory_store import FileBoardMemoryStore
from jarvis.adapters.file_prefab_library import FilePrefabLibrary, FilePrefabRuntime
from jarvis.adapters.file_presentation_studio_stage_ledger import FileStageLedger
from jarvis.adapters.file_presentation_studio_store import FilePresentationStudioStore
from jarvis.adapters.file_purge_backups import FilePurgeBackups
from jarvis.adapters.file_presentation_template_store import FilePresentationTemplateStore
from jarvis.adapters.sqlite_board_artifact_links import SQLiteBoardArtifactLinks
from jarvis.adapters.artifact_payloads import FileArtifactPayloads
from jarvis.adapters.sqlite_artifacts import SQLiteArtifactRepository
from jarvis.adapters.sqlite_mission_history import SQLiteMissionHistoryRepository
from jarvis.adapters.sqlite_work_methods import SQLiteWorkMethodRepository
from jarvis.adapters.sqlite_session_activity import SQLiteActivityLedger
from jarvis.adapters.sqlite_captures import SQLiteCaptureRepository
from jarvis.core.artifact_service import ArtifactService
from jarvis.core.upload_service import BoardDropSeam, UploadService
from jarvis.domain.artifacts import ARTIFACTS_DIR
from jarvis.domain.uploads import upload_bounds
from jarvis.domain.product_connectors import ConnectorFacts, connector_policy, connectors_payload
from jarvis.domain.product_edition import FULL_EDITION, ProductEdition, ProductEditionPolicy
from jarvis.core.capture_service import CaptureAssociation, CaptureService, NoCaptureSources
from jarvis.core.recording_transcriber import RecordingTranscriber
from jarvis.core.capture_api import CaptureApi
from jarvis.core.dossier_service import DossierService
from jarvis.core.workspace_service import WorkspaceService
from jarvis.core.context_catchup import build_catchup
from jarvis.core.context_enrichment import ContextEnrichmentWorker
from jarvis.adapters.windows_notifications import NullNotificationDelivery
from jarvis.core.brain_context import ATTENTION_QUEUE_SIZE, DEFAULT_WAKE_INTERVAL_S, BrainContextBuilder, WorkAttentionPolicy
from jarvis.core.board_attribution import BoardAttributingSink
from jarvis.core.board_service import BoardService
from jarvis.core.brain_service import (
    BRAIN_NOTICE_DROPPED_KIND, BRAIN_NOTICE_POLL_FAILED_KIND, DEFAULT_TURN_BUDGET_S, BrainOrchestrator,
)
from jarvis.core.agenda_reminders import DEFAULT_TICK_S as DEFAULT_AGENDA_TICK_S, AgendaReminderService, events_from_outcome
from jarvis.core.calendar_service import CalendarService
from jarvis.domain.agenda_reminders import AgendaEvent, AgendaSettings
from jarvis.core.conversation_event_emitter import ConversationEventEmitter
from jarvis.core.conversation_event_query import ConversationEventQueryService
from jarvis.core.prefab_witness import ConversationUtteranceWitness
from jarvis.core.credential_vault import CredentialVault
from jarvis.core.drive_service import DriveService
from jarvis.core.interaction_mode import InteractionModeService
from jarvis.core.memory_wiring import MemoryWiring
from jarvis.core.local_capability_host import LocalCapabilityHost
from jarvis.core.presentation_studio_engine_gate import StudioEngineGate
from jarvis.core.remotion_player import RemotionPlayerService
from jarvis.domain.presentation_studio_engine import Engine, EngineAvailability
from jarvis.ports.remotion import RemotionFactory
from jarvis.core.local_capability_service import LocalCapabilityService
from jarvis.core.remotion_studio_service import RemotionStudioService, prefab_source_provider
from jarvis.ports.remotion_render import RenderRunner
from jarvis.ports.remotion_studio import StudioRunner
from jarvis.core.mcp_plugin_service import McpPluginService
from jarvis.domain.remotion_capability import remotion_manifest
from jarvis.ports.local_capabilities import CapabilityRunner, LocalCapabilityStore
from jarvis.core.prefab_draft_coalescer import PrefabDraftCoalescer
from jarvis.core.prefab_events import PrefabEventService
from jarvis.core.prefab_service import PrefabService
from jarvis.core.presentation_artifacts import PresentationArtifacts
from jarvis.core.presentation_live_refs import LiveRefResolver
from jarvis.adapters.export_destination import ExportDestination
from jarvis.core.document_export_service import DocumentExportService, presentation_title_reader
from jarvis.core.presentation_render_service import PresentationRenderService
from jarvis.core.remotion_master_project import MasterProjectReader
from jarvis.core.presentation_snapshot_packager import PresentationPackager
from jarvis.core.presentation_studio_autosave import PresentationStudioHistory
from jarvis.core.presentation_studio_edit import PresentationStudioEditService
from jarvis.core.presentation_studio_events import StudioEditEvents, StudioPlaybackEvents, StudioPresenterEvents
from jarvis.core.presentation_live_refs import LiveRefResolver
from jarvis.core.presentation_studio_authoring import PresentationStudioAuthoring
from jarvis.core.presentation_studio_pins import StudioPinRegistry
from jarvis.core.presentation_studio_playback import PresentationStudioPlaybackService
from jarvis.core.presentation_studio_compare import PresentationStudioCompare
from jarvis.core.presentation_studio_composition import PresentationStudioComposition
from jarvis.core.presentation_studio_composition_clock import PresentationStudioCompositionClock
from jarvis.core.voice_channel import VoiceChannelService
from jarvis.core.remotion_master_project import MasterProjectReader
from jarvis.core.presentation_studio_scene_variants import PresentationStudioSceneVariants
from jarvis.core.presentation_studio_template import PresentationStudioTemplates
from jarvis.core.presentation_studio_upgrades import PresentationStudioUpgrades
from jarvis.core.presentation_studio_presenter import PresentationStudioPresenter
from jarvis.core.presentation_studio_reload import (
    DEFAULT_MAX_WAIT_S as STUDIO_RELOAD_MAX_WAIT_S, DEFAULT_QUIET_S as STUDIO_RELOAD_QUIET_S,
    PresentationStudioReloadService,
)
from jarvis.core.presentation_studio_reload_stage import StageWindows
from jarvis.core.presentation_studio_service import PresentationStudioService
from jarvis.core.presentation_studio_run_surface import RunSurface
from jarvis.core.presentation_studio_stage import LegacyStageReclaimer, StageLedger
from jarvis.core.presentation_studio_variant_events import StudioVariantEvents
from jarvis.core.presentation_studio_variants import PresentationStudioVariants
from jarvis.core.presentation_studio_purge import PresentationPurge
from jarvis.core.presentation_studio_rail import PresentationRail
from jarvis.core.presentation_working_set import PresentationWorkingSetStore
from jarvis.core.scene_capture import SceneCaptureBroker
from jarvis.core.scene_file_watcher import SceneFileWatcher
from jarvis.core.scene_projector import RESTART_GRACE_S, SceneProjector
from jarvis.core.scene_service import SceneService
from jarvis.core.session_manager import SessionManager
from jarvis.core.speech_authority import SpeechAuthority
from jarvis.core.v2_services import (
    ConversationService, CoreEventBus, JobService, NotificationService, NullDiagnosticSink, SchedulerService,
)
from jarvis.core.v2_tools import CoreToolRouter
from jarvis.core.mission_history import MissionHistoryService
from jarvis.core.work_method_learning import WorkMethodLearningService
from jarvis.core.work_state import WorkStateStore
from jarvis.domain.work_state import WorkItem
from jarvis.core.voice_ledger import VoiceLedgerService
from jarvis.core.live_lifecycle import LiveLifecycleService
from jarvis.core.live_reaper import LiveLifecycleWatchdog
from jarvis.domain.brain_context import BrainPrefabEvent
from jarvis.domain.speech_bridge import NOTICE_CHANNEL_KEY, NOTICE_CHANNEL_QUIET
from jarvis.domain.brain_notice import NOTICE_TYPING_FIELDS
from jarvis.domain.v2 import BrainTurnInput, Device, Job, MissedRunPolicy, Notification, NotificationPriority, ProtocolEnvelope, ScheduledItem, ScheduledStatus, TurnKind, utc_now
from jarvis.domain.capture import CaptureChannel
from jarvis.ports.capture import CaptureRepair, CaptureSourceRegistry
from jarvis.ports.transcription import TranscriptionBackend
from jarvis.ports.context_enrichment import ContextEnrichmentModel
from jarvis.ports.mcp_plugins import RemoteMcpConnector, Sealer
from jarvis.ports.scene import SceneCaptureStore, SceneRepository
from jarvis.ports.v2 import DiagnosticSink


@dataclass(slots=True)
class CoreHealth:
    ready: bool = False
    status: str = "starting"
    detail: str = ""


#: Fail closed: the engine gate exists unless a caller explicitly opts out (`engine_gate=False`, or this default patched by the test
#: conftest for the historical worlds that pair HTML scenes with the Remotion default engine).
ENGINE_GATE_DEFAULT = True


class JarvisCoreApplication:
    """Long-lived provider-neutral v0.2 application container.

    Concrete adapters are injected. Defaults are deterministic/local so Core can
    start headlessly with no microphone, Realtime provider, Calendar credentials
    or Windows UI dependency.
    """

    def __init__(self, *, data_root: Path, timezone: str = "Europe/Paris", calendar_backend=None, drive_backend=None, brain_backend=None, notification_delivery=None, workers=None, diagnostics: DiagnosticSink | None = None, supersede_stale_replies: bool = False, brain_turn_budget_s: float = DEFAULT_TURN_BUDGET_S, live_sideband_closer=None, live_provider_max_session_s: float | None = None, live_owner_process_alive: Callable[[str], bool] | None = ref_alive, work_attention_wake_interval_s: float = DEFAULT_WAKE_INTERVAL_S, scene_repository: SceneRepository | None = None, scene_restart_grace_s: float = RESTART_GRACE_S, scene_capture_store: SceneCaptureStore | None = None, sealer: Sealer | None = None, connector: RemoteMcpConnector | None = None, mcp_allow_loopback_http: bool = False, capture_sources: CaptureSourceRegistry | None = None, capture_repairs: Mapping[CaptureChannel, CaptureRepair] | None = None, recording_transcription: Callable[[], TranscriptionBackend | None] | None = None, context_enrichment: Callable[[], ContextEnrichmentModel | None] | None = None, context_enrichment_enabled: bool = True, file_change_notifier_factory=None, agenda_settings: Callable[[], AgendaSettings] | None = None, agenda_tick_s: float = DEFAULT_AGENDA_TICK_S, agenda_clock: Callable[[], datetime] | None = None, memory: MemoryWiring | None = None, local_capability_runner: CapabilityRunner | None = None, local_capability_store: LocalCapabilityStore | None = None, remotion: RemotionFactory | None = None, engine_gate: bool | None = None, remotion_studio_runner: StudioRunner | None = None, remotion_studio_idle_s: float | None = None, upstream_fetcher=None, upstream_engine=None, remotion_import_owners=None, remotion_render_runner: RenderRunner | None = None, authoring_compiler=None, authoring_engine_pin=None, product_edition: ProductEditionPolicy = FULL_EDITION, export_destination: ExportDestination | None = None, connectors_needing_authorization: frozenset[str] = frozenset()) -> None:
        root = Path(data_root).resolve()
        # Slice 07 (board-session) : tout diagnostic qui nomme une conversation
        # liée porte son `board_id` (alertes d'arrière-plan attribuées). Le
        # résolveur est branché dès que `SessionManager` existe, plus bas.
        attributing = BoardAttributingSink(diagnostics) if diagnostics is not None else None
        diagnostics = attributing
        self._diagnostics: DiagnosticSink = diagnostics or NullDiagnosticSink()
        self.health = CoreHealth()
        self.state = SQLiteStateRepository(root / "state" / "jarvis.sqlite3")
        self.history = JsonlHistoryStore(root / "history")
        # Conversation Event log (handoff conversation-observability, Slice 02):
        # same state DB, connection and lifecycle as `self.state` (schema v2).
        # Core owns it. Slice 03a: Core producers (voice admission, brain,
        # outcomes) enqueue through one bounded non-blocking emitter, and
        # `POST /v1/conversation-events` appends batches from other processes.
        self.conversation_events = SQLiteConversationEventStore(self.state, diagnostics=diagnostics)
        self.conversation_event_emitter = ConversationEventEmitter(self.conversation_events, diagnostics=diagnostics)
        # Slice 04: read side for the authenticated `GET /v1/conversation-events...` routes.
        self.conversation_event_queries = ConversationEventQueryService(self.conversation_events,
                                                                        diagnostics=diagnostics)
        self.events = CoreEventBus(diagnostics=diagnostics)
        # Mode d'interaction (handoff jarvis-presentation-interaction-mode,
        # Slice 02) : Core possède la valeur effective vivante et sa révision.
        # Le service reste en mémoire : un mode effectif est un fait de cette
        # vie du processus, dérivé du type du Board actif (`self.boards`
        # ci-dessous, `docs/boards.md` › *Board type*) ; aucune demande venue de
        # l'extérieur de Core n'est prise (Slice 01b). Décision D15 : il
        # n'entre **pas** dans `VoiceComposition.configuration_id`, donc un
        # passage SIMPLE ⇄ PRESENTATION ne redémarre jamais Voice ; le
        # changement voyage par `interaction.mode.changed` sur `/v1/events`.
        self.interaction_mode = InteractionModeService(events=self.events, diagnostics=diagnostics)
        # Canal vocal (handoff jarvis-unified-chat-and-board-drop, Slice 04) : état en
        # mémoire nourri par les rapports de Voice ; `write_gate()` verrouille le Chat.
        # Un autre axe qu'`interaction_mode` : jamais lu ni écrit par lui.
        self.voice_channel = VoiceChannelService(diagnostics=diagnostics)
        # Mémoire de séance PRESENTATION (Slice 04) : sujets, faits avec leur
        # provenance, ressources préparées, et un fil de parole récente qui
        # reste frais même quand l'analyse ambiante est en retard (Décision
        # D06). En mémoire seulement, bornée, liée à une séance : ce n'est
        # **pas** de la mémoire à long terme et rien n'en est versé
        # automatiquement dans la mémoire canonique (Décision D13). Aucun
        # producteur n'est câblé ici : la Slice 06 écrira, les Slices 08 et 10
        # liront. Le seul câblage de cette Slice est le retrait : dès que le
        # mode effectif n'est plus PRESENTATION, la séance est vidée, et
        # l'abonné est synchrone pour que cela arrive au moment du changement.
        self.presentation_working_set = PresentationWorkingSetStore(diagnostics=diagnostics)
        self.interaction_mode.add_listener(self.presentation_working_set.apply_interaction_mode)
        # Boards de travail (handoff board-session, Slice 02) : même base,
        # même connexion que `self.state` (schéma v3). `start()` migre vers le
        # Board `default`, réapplique son mode, puis enregistre chaque
        # changement de mode sur le Board actif (`jarvis/core/board_service.py`).
        # Édition produit (`docs/product-edition.md`) : types de Board disponibles, défaut de création,
        # repli de démarrage. Résolue par `app.py` depuis `JARVIS_PRODUCT_EDITION` ; `full` par défaut.
        self.product_edition = product_edition
        self.boards = BoardService(
            SQLiteBoardRepository(self.state), interaction_mode=self.interaction_mode, diagnostics=diagnostics,
            edition=product_edition,
        )
        # Plugins MCP distants (handoff generic-mcp-plugin-runtime, Slice 02) :
        # même base, même connexion que `self.state` (schéma v4). Registre et
        # blobs scellés dans un seul adaptateur ; le `sealer` (DPAPI) et le
        # `connector` (Slice 03) sont injectés par `app.py:_run_core_v2`. Sans
        # sealer, aucun identifiant n'est accepté (`mcp_vault_unavailable`) ;
        # sans connecteur, `connect` répond `mcp_connector_unavailable`.
        mcp_store = SQLiteMcpPluginRepository(self.state)
        # Connecteurs de l'édition (Slice 05 presentation-edition, `docs/product-connectors.md`) : la politique
        # des outils externes (`side_effect`) et le cadrage des résultats s'appliquent dans ce service, à l'appel.
        self.connector_policy = connector_policy(product_edition)
        #: Connecteurs natifs dont le consentement manquait au démarrage (`app._google_backend`).
        self.connectors_needing_authorization = frozenset(connectors_needing_authorization)
        if self.connectors_needing_authorization:
            self._diagnostics.emit("connectors.authorization_required", "Autorisation Google à donner",
                                   level="warning", data={"connectors": sorted(self.connectors_needing_authorization)})
        self.mcp_plugins = McpPluginService(
            mcp_store, CredentialVault(mcp_store, sealer, diagnostics=diagnostics), connector=connector,
            diagnostics=diagnostics, allow_loopback_http=mcp_allow_loopback_http,
            connector_policy=self.connector_policy,
        )
        # Capacités locales installables (Remotion ; handoff jarvis-remotion-presentation-integration, Slice 04,
        # `docs/local-capabilities.md`) : AUCUN lancement au démarrage (l'installation est une action explicite
        # par route) ; seul `reconcile()` s'exécute dans `start()`. Sans `local_capability_runner` (tests, Core
        # headless), l'hôte répond `runner_unavailable` : ni npm, ni réseau, ni processus.
        # Le magasin concret (fichiers) est injecté par `app.py` (racine de composition) : le coeur n'importe aucun
        # adaptateur pour cela. Sans magasin (tests, Core headless) : `None`, les routes répondent `runner_unavailable`.
        capability_host = None if local_capability_store is None else LocalCapabilityHost(
            local_capability_store, runner=local_capability_runner, manifests={"remotion": remotion_manifest()},
            diagnostics=diagnostics)
        self.local_capabilities: LocalCapabilityService | None = None if capability_host is None else LocalCapabilityService(
            capability_host, diagnostics=diagnostics)
        self.conversations = ConversationService(self.state, self.history)
        # Mémoire à long terme (handoff jarvis-memory-intelligence-knowledge, Slice 05) : le magasin canonique,
        # le rappel et le constructeur du bloc `memory` viennent de `jarvis/core/memory_wiring.py`
        # (`jarvis/app.py` le construit une fois et donne le même magasin au worker de maintenance). Absent
        # (tests, Core sans mémoire) : aucun bloc `memory`, les routes `/v1/memory/*` répondent
        # `memory_unavailable`. Démarré et arrêté avec Core ; jamais bloquant.
        self.memory: MemoryWiring = memory or MemoryWiring.absent()
        self.memory.bind_recent_turn(self._recent_user_turn)
        # Autorité de parole (handoff board-session, Slice 04b) : la liaison
        # foreground de la Session ouverte, seule conversation qui parle. Son
        # verrou sérialise bascules de Board et nouvelles Sessions ; la porte
        # de `BrainOrchestrator` la lit à chaque parole.
        self.speech_authority = SpeechAuthority()
        # Hôte des cerveaux de Board : capacité optionnelle du backend
        # (`ControlCenterBrainBackend.board_host`), découverte comme
        # `next_notices`. Absent : les transitions n'activent aucun CLI.
        # Seul un `activate` coroutine est retenu : un double de test générique
        # (`MagicMock`) ne devient pas un hôte par accident.
        host = getattr(brain_backend, "board_host", None)
        self.board_host = host if inspect.iscoroutinefunction(getattr(host, "activate", None)) else None
        # Sessions Jarvis (handoff board-session, Slice 03) : liaison foreground
        # du Board actif = conversation de vérité de Voice
        # (`GET /v1/sessions/current`). Handoff session-context-recording,
        # Slice 03 : le démarrage **reprend** la Session ouverte (D02), et
        # chaque Session a un Context actif dont le dossier vit sous
        # `<data_root>/sessions/` (même base v5, même connexion). Handoff
        # board-memory-workspace-inspector, Slice 03 : le bloc `board` de chaque
        # tour porte la mémoire du Board, lue bornée sous `<data_root>/boards/`.
        self.sessions = SessionManager(
            SQLiteBoardRepository(self.state), boards=self.boards, conversations=self.conversations,
            diagnostics=diagnostics, authority=self.speech_authority, host=self.board_host, events=self.events,
            contexts=SQLiteContextRepository(self.state), workspaces=FileContextWorkspaces(root),
            board_memory=FileBoardMemoryStore(root), data_root=root,
            # V1.2 Slice 03 : recherches du Board et leur fraîcheur dans le bloc `board`, en Presentation seulement.
            research_freshness=product_edition.edition is ProductEdition.PRESENTATION,
        )
        # Registre d'Artifacts et ledger d'activité (handoff
        # session-context-recording, Slice 04) : même base v6, même connexion ;
        # payloads sous `<data_root>/artifacts/`. Les transitions de Session et
        # de Context écrivent leur activité par leurs propres transactions.
        self.artifacts = ArtifactService(
            SQLiteArtifactRepository(self.state), SQLiteActivityLedger(self.state), FileArtifactPayloads(root),
            diagnostics=diagnostics,
        )
        # Fichiers téléversés (handoff jarvis-unified-chat-and-board-drop, Slice 07) : pièces jointes du
        # chat, façade sur le registre ; bornes relues de l'environnement à chaque appel (`upload_bounds`).
        self.uploads = UploadService(
            self.artifacts, association=self._upload_association, bounds=lambda: upload_bounds(os.environ),
            artifacts_root=Path(root).resolve() / ARTIFACTS_DIR, diagnostics=diagnostics,
            # Dépôt sur le Board affiché (Slice 08) : Board actif, liens, lien explicite de rattrapage. Lus à
            # l'appel : `self.workspace` et `self.board_artifact_links` sont construits plus bas.
            board_drop=BoardDropSeam(active_board=self._active_board_id, links_of=self._links_of_artifact,
                                     link=self._link_dropped_artifact, unlink=self._unlink_dropped_artifact,
                                     present=self._present_dropped_artifact))
        # Propriétaire des captures (handoff session-context-recording, Slice
        # 05, D-CAP) : seule vérité d'état ; même base v7, même connexion ;
        # association prise au Context actif du démarrage. Aucune source réelle
        # installée ici (Slices 06/07) : `NoCaptureSources` refuse
        # (`unsupported_source`). Il note chaque changement de Context.
        self.captures = CaptureService(
            SQLiteCaptureRepository(self.state), self.artifacts, capture_sources or NoCaptureSources(),
            association=self._capture_association, repairs=capture_repairs, diagnostics=diagnostics,
        )
        self.sessions.add_association_listener(self.captures.association_changed)
        # Transcription des enregistrements audio explicites depuis leur spool
        # durable (Slice 06, D-AUDIO). `recording_transcription` rend le
        # fournisseur du moment (relu à chaque essai) ou `None` : la
        # transcription est alors `unavailable` et relançable, l'enregistrement
        # n'en dépend jamais.
        self.transcripts = RecordingTranscriber(
            self.artifacts, self.captures.get, recording_transcription or (lambda: None), diagnostics=diagnostics)
        self.captures.add_started_listener(self.transcripts.on_capture_started)
        self.captures.add_stopped_listener(self.transcripts.on_capture_stopped)
        # Mémoire vivante du Context actif (Slice 08) : worker de Core, hors du
        # cerveau et des modes, qui tient `summary.md` depuis le ledger.
        # `context_enrichment` rend le modèle sans outil du moment ou `None` :
        # le worker est alors `unavailable`, rien ne plante.
        self.context_enrichment = ContextEnrichmentWorker(
            self.sessions, self.artifacts, context_enrichment or (lambda: None), diagnostics=diagnostics,
            enabled=context_enrichment_enabled)
        self.sessions.add_association_listener(self.context_enrichment.on_association_changed)
        # Surface HTTP des Contexts, captures, Artifacts et transcriptions (Slice 09) :
        # façade sans état sur les propriétaires ci-dessus, servie par
        # `jarvis/protocol/capture_routes.py` (UI et `jarvis-capture` via le CC).
        self.capture_api = CaptureApi(sessions=self.sessions, artifacts=self.artifacts, captures=self.captures,
                                      transcripts=self.transcripts, enrichment=self.context_enrichment)
        # Inspection du workspace (handoff board-memory-workspace-inspector, Slice 04) :
        # lectures sans effet de bord sur les magasins canoniques (même base, même
        # connexion), servies par `jarvis/protocol/workspace_routes.py`.
        self.board_artifact_links = SQLiteBoardArtifactLinks(self.state)  # one instance: workspace and presentation bridge
        self.workspace = WorkspaceService(
            boards=SQLiteBoardRepository(self.state), contexts=SQLiteContextRepository(self.state),
            artifacts=self.artifacts, links=self.board_artifact_links, memory=FileBoardMemoryStore(root),
            authority=self.speech_authority, diagnostics=diagnostics)
        if attributing is not None:
            attributing.resolve = self.sessions.cached_board_of
        self.boards.configure_transitions(sessions=self.sessions, authority=self.speech_authority,
                                          host=self.board_host, events=self.events)
        self.voice_ledger = VoiceLedgerService(self.conversations, diagnostics=diagnostics,
                                               live_session_stopped=self._live_session_stopped)
        self.live_lifecycle = LiveLifecycleService(
            self.state, diagnostics=diagnostics, accepting_new=lambda: self.health.ready,
        )
        self.live_reaper = LiveLifecycleWatchdog(
            self.live_lifecycle, closer=live_sideband_closer, diagnostics=diagnostics,
            provider_max_session_seconds=live_provider_max_session_s,
            process_ref_alive=live_owner_process_alive,
        )
        self.scheduler = SchedulerService(self.state, self.events)
        # État de travail détaillé, possédé par Core (handoff work-state, tâche
        # 11) : alimenté par les jobs et par l'ingress `/v1/work/observations`,
        # en mémoire seulement (voir `jarvis/core/work_state.py`).
        self.work_state = WorkStateStore(events=self.events, diagnostics=diagnostics)
        # Historique durable des missions (handoff organic-agent-orchestration, Slice 03, D18) : même base v10,
        # même connexion ; aucun statut d'exécution, il se lit dans `work_state`. Abonné tolérant au bus pour la
        # seule règle éphémère. Les déclarations du hook arrivent à la Slice 05 (`record_declaration`).
        mission_history_store = SQLiteMissionHistoryRepository(self.state)
        self.mission_history = MissionHistoryService(
            mission_history_store, work_state=self.work_state, events=self.events,
            diagnostics=diagnostics)
        # Slice 12 : candidats de Work Method relus de ce même historique (jamais persistés) et versions promues
        # par une personne (table v11, append-only). Aucun agent n'y écrit.
        self.work_method_learning = WorkMethodLearningService(
            mission_history_store, SQLiteWorkMethodRepository(self.state), diagnostics=diagnostics)
        self.jobs = JobService(self.state, self.events, workers or {}, diagnostics=diagnostics, work_state=self.work_state,
                               board_of=self.sessions.board_of)
        # Scène constellation (handoff jarvis-constellation-scene-runtime,
        # Slice 02) : durable, contrairement à l'état de travail, dans son
        # propre fichier (`scene.sqlite3`, schéma et cycle de vie propres,
        # indépendants de `jarvis.sqlite3`). Un fichier
        # de scène refusé rend la scène indisponible, jamais Core. Hors du bus
        # à dessein : `/v1/events` relaie tout le bus à Voice (voir
        # `jarvis/core/scene_service.py`). `scene_repository` : injection de
        # test uniquement.
        # Prefabs de fenêtre (handoff jarvis-scene-window-prefab-foundation,
        # Slice 02) : catalogue = bases livrées dans le paquet
        # (`jarvis/prefabs/base/`, jamais écrit) + bibliothèque de cette
        # installation (`<data_root>/prefabs/`). Core est seule autorité de
        # validation. Construit avant la scène : Slice 04, il valide chaque
        # bloc `prefab` neuf ou changé (`SceneService.prefab_validator`). Slice
        # 07 : le témoin de la porte d'édition de base cherche la demande citée
        # dans les tours de l'utilisateur des 30 dernières minutes
        # (`ConversationUtteranceWitness`, Conversation Events).
        # Slice 03 : le runtime des cadres (`jarvis/prefabs/runtime/`) part avec chaque paquet de version.
        prefab_package = Path(jarvis.__file__).resolve().parent / "prefabs"
        # Rétention des sources de scène du Studio (Slice 01a/06) : le registre des épinglages est branché ICI, avant le
        # service des prefabs (qui l'interroge sous son verrou d'écriture) ; la scène vivante lui est liée plus bas.
        # Fermé tant que son index n'est pas construit (`start()`) : rien n'est archivé avant.
        self.studio_pins = StudioPinRegistry(diagnostics=diagnostics)
        self.prefabs = PrefabService(
            FilePrefabLibrary(prefab_package / "base", root),
            user_utterance_witness=ConversationUtteranceWitness(self.conversation_event_queries,
                                                                diagnostics=diagnostics),
            diagnostics=diagnostics,
            runtime=FilePrefabRuntime(prefab_package / "runtime"),
            pin_registry=self.studio_pins,
        )
        # Moteur Remotion (handoff jarvis-remotion-presentation-integration, Slice 10) : compilateur de la capacité locale (prêt
        # seulement si la capacité est `ready`/`running`), écouteur du bac à sable (ouvert à la demande, jamais au démarrage),
        # service de lecture et porte du moteur. Sans capacité locale (tests, Core headless) ou sans écouteur configuré, le moteur
        # `remotion` rapporte « indisponible » avec sa raison : un document `remotion` ne se joue ni ne s'édite alors, et rien
        # d'autre (Slidecar) ne joue à sa place (`docs/presentation-engine.md`).
        composition = None if remotion is None else remotion(capability_host, local_capability_store, local_capability_runner, diagnostics)
        remotion_compiler = None if composition is None else composition.compiler
        self.remotion_sandbox = None if composition is None else composition.sandbox
        self.remotion_player = RemotionPlayerService(self.prefabs, remotion_compiler, self.remotion_sandbox, diagnostics=diagnostics,
                                                     problem=None if composition is None else composition.problem)
        # La porte du moteur est FERMÉE par défaut (Slice 10, reprise QA) : un Core construit sans la composition Remotion (banc de
        # test virtuel, scripts) rapporte « aucun adaptateur Remotion » et refuse de jouer, d'éditer ou de prévisualiser un document
        # `remotion` ; il ne joue jamais du HTML à sa place. Se passer de la porte est un choix EXPLICITE (`engine_gate=False`) : les
        # mondes de test historiques (HTML par défaut) le font par `tests/conftest.py`, jamais un Core lancé par `jarvis/app.py`.
        use_gate = engine_gate if engine_gate is not None else (remotion is not None or ENGINE_GATE_DEFAULT)
        self.studio_engine_gate = None if not use_gate else StudioEngineGate(
            lambda: {Engine.SLIDECAR: EngineAvailability(True), Engine.REMOTION: self.remotion_player.availability()},
            diagnostics=diagnostics)
        # Studio Remotion OPTIONNEL (Slice 11, `docs/remotion-studio.md`) : processus supplémentaire de la capacité locale Remotion,
        # lancé seulement par `POST /v1/local-capabilities/remotion/studio/open` (jamais au démarrage, jamais par l'aperçu).
        # Il ne reçoit de la bibliothèque que des octets en lecture seule ; arrêté avec Core et avant tout changement de la capacité.
        self.remotion_studio: RemotionStudioService | None = None
        if remotion_studio_runner is not None and self.local_capabilities is not None:
            capabilities = self.local_capabilities
            self.remotion_studio = RemotionStudioService(
                remotion_studio_runner, source_provider=prefab_source_provider(self.prefabs),
                capability_status=lambda: str(capabilities.host.status("remotion").get("status")),
                diagnostics=diagnostics, **({} if remotion_studio_idle_s is None else {"idle_timeout_s": remotion_studio_idle_s}))
            capabilities.before_operation = self._stop_studio_before
        # Presentations du Studio (handoff jarvis-interactive-presentation-studio, Slice 02) : magasin de fichiers
        # `<data_root>/presentations/` (jamais SQLite : pas de migration, `docs/presentation-studio.md`), Core seul
        # écrivain. Indépendant de la scène : un état d'exécution (fenêtre, lecture) n'y entre jamais.
        self.presentation_studio = PresentationStudioService(FilePresentationStudioStore(
            root, on_flush_refused=lambda scope: self._diagnostics.emit(
                "core.presentation_studio.folder_flush_refused",
                "Le systeme de fichiers refuse le vidage du dossier apres un remplacement: un commit survit a un arret du processus, "
                "pas forcement a une coupure de courant", level="warning", data={"scope": scope})), diagnostics=diagnostics,
                                                             prefabs=self.prefabs, pins=self.studio_pins,
                                                             engine_gate=self.studio_engine_gate)
        # Import d'un modele Remotion amont (Slice 18, `docs/remotion-import.md`) : seul Core parle au reseau, par un port. Sans
        # `upstream_fetcher` et `upstream_engine` (le jeu de paquets livre ; tests, Core headless) il n'y a pas d'importeur : les routes repondent 503, rien n'est telecharge.
        self.remotion_import = None
        if upstream_fetcher is not None and upstream_engine is not None:
            from jarvis.core.remotion_import_service import RemotionImportService
            self.remotion_import = RemotionImportService(upstream_fetcher, self.prefabs, self.presentation_studio, engine=upstream_engine,
                                                         allowed_owners=remotion_import_owners, diagnostics=diagnostics)
        # API d'édition sémantique (Slice 05) : une porte pour la voix (`brain`) et l'interface (`user`). La conversation
        # vivante est lue à chaque fait (`self.brain` n'existe pas encore ici).
        studio_events = StudioEditEvents(self.conversation_event_emitter, lambda: self.brain.live_conversation_id())
        # Historique d'annulation borné (Slice 08, mémoire seulement) : crochet synchrone du service d'édition ; un annuler
        # est une édition par ce même service. Les commits restent durables à l'acquittement (aucun tampon).
        self.presentation_studio_history = PresentationStudioHistory(self.presentation_studio, diagnostics=diagnostics)
        self.presentation_studio_edit = PresentationStudioEditService(
            self.presentation_studio, diagnostics=diagnostics, events=studio_events,
            history=self.presentation_studio_history)
        self.presentation_studio_history.bind(self.presentation_studio_edit)
        # Graphe des variantes (Slice 16): brancher, activer, renommer, archiver sous confirmation, restaurer, reconcilier apres un
        # arret brutal. Meme verrou, meme magasin, meme porte d'ecriture de variante que le service ci-dessus; archiver vide l'anneau
        # d'annulation de la variante (`drop_variant`, condition d'entree de la Slice 08).
        self.presentation_studio_variants = PresentationStudioVariants(
            self.presentation_studio, history=self.presentation_studio_history, diagnostics=diagnostics,
            events=StudioVariantEvents(self.conversation_event_emitter, lambda: self.brain.live_conversation_id()))
        # Planificateur d'ecriture (Slice 11): verifie et assemble le brouillon que le cerveau soumet en UNE transaction (prefabs
        # publies sous `presentation-studio.`, puis la Presentation entiere par un seul renommage de dossier). Aucun outil MCP ici: ils
        # viennent avec la Slice 21; le relais du Control Center force l'acteur `user`.
        # Remotion Slice 15 : l'agent redige des sources Remotion. Le compilateur de la capacite locale les compile avant toute ecriture
        # (absent -> `engine_unavailable`, jamais un repli), l'empreinte du jeu de paquets livre est celle que declarent les sources
        # generees, et les references vivantes d'une scene sont lues pour le SEUL Board actif (`authorised_boards` est derive ici, jamais de
        # la declaration de la scene).
        self.live_refs = LiveRefResolver(boards=SQLiteBoardRepository(self.state), memory=FileBoardMemoryStore(root),
                                         artifacts=self.artifacts, links=self.board_artifact_links, diagnostics=diagnostics)
        self.presentation_studio_authoring = PresentationStudioAuthoring(
            self.presentation_studio, self.prefabs, variants=self.presentation_studio_variants,
            pins=self.presentation_studio_variants.pin_index, registry=self.studio_pins, compiler=authoring_compiler or remotion_compiler,
            engine_pin=authoring_engine_pin or (None if composition is None else composition.engine_pin), live_refs=self.live_refs, boards=self._authorised_boards,
            authored=self.presentation_studio_edit.record_authored_scenes)
        # Pont Presentation -> Artifacts (Remotion Slice 08) : sans etat propre ; la table `board_artifact_links` reste l'unique
        # proprietaire de « quels Boards montrent cette source » (`docs/presentation-artifacts.md`). Le workspace le lit.
        self.presentation_artifacts = PresentationArtifacts(
            self.presentation_studio, self.artifacts, self.board_artifact_links, diagnostics=diagnostics)
        self.workspace.bind_presentations(self.presentation_artifacts)
        # Gel en paquet autonome (Slice 09) et rendu / export (Slice 16) : le paquet est la SEULE entrée d'un rendu. Le rendu n'existe que si
        # un runner est injecté ET que la capacité locale Remotion existe (jamais un effet du démarrage : un rendu est une demande explicite).
        self.presentation_packager = PresentationPackager(
            studio=self.presentation_studio, artifacts=self.artifacts, snapshots=self.presentation_artifacts, prefabs=self.prefabs,
            resolver=LiveRefResolver(boards=SQLiteBoardRepository(self.state), memory=FileBoardMemoryStore(root), artifacts=self.artifacts,
                                     links=self.board_artifact_links, diagnostics=diagnostics),
            runtime=None if remotion_render_runner is None else (
                lambda: (lambda engine: None if engine is None else engine.to_dict())(remotion_render_runner.installed_engine())),
            diagnostics=diagnostics)
        self.presentation_render: PresentationRenderService | None = None
        if remotion_render_runner is not None and self.local_capabilities is not None:
            render_capabilities = self.local_capabilities
            self.presentation_render = PresentationRenderService(
                artifacts=self.artifacts, snapshots=self.presentation_artifacts, packager=self.presentation_packager,
                runner=remotion_render_runner, installed_engine=remotion_render_runner.installed_engine,
                capability_status=lambda: str(render_capabilities.host.status("remotion").get("status")), diagnostics=diagnostics,
                preview_root=getattr(remotion_render_runner, "preview_dir", None),
                # master handoff Slice 06 rework: a whole-video export plans the live variant before freezing (refused 409 when incompatible)
                live_master=MasterProjectReader(studio=self.presentation_studio, prefabs=self.prefabs, diagnostics=diagnostics).live_plan)
        # Export explicite vers `Documents\Jarvis` (presentation-edition-v1 Slice 03, `docs/export.md`) : COPIE d'un dérivé final
        # désigné par son id, jamais un chemin ; la racine n'est ni lue ni créée au démarrage (premier export seulement).
        self.document_export = DocumentExportService(
            artifacts=self.artifacts,
            destination=export_destination or ExportDestination.from_environment(data_root=root),
            title_of=presentation_title_reader(self.artifacts, self.presentation_studio), diagnostics=diagnostics)
        self.scene = SceneService(
            scene_repository or SQLiteSceneRepository(root / "state" / "scene.sqlite3"),
            diagnostics=diagnostics,
            prefab_validator=self.prefabs,
        )
        # Rechargement à chaud des scènes (Slice 06) : une édition de source = candidat validé, version publiée par le
        # coalesceur de la 01a (une rafale = une version), pin ré-écrit, surface de lecture de Variantes re-épinglée, montage
        # confirmé par l'hôte ou retour arrière. La scène vivante est aussi une source de pins : un cadre que l'hôte peut recharger
        # n'est jamais archivé sous lui.
        self.studio_pins.bind_scene(self.scene)
        # Dossier du Board (handoff jarvis-board-ui-wheel-dossier-refactor, Slice 05) : projection de la mémoire et
        # des Artifacts liés, Ranger et « Afficher sur le Board » ; ne possède rien (`docs/dossier.md`).
        self.dossier = DossierService(
            workspace=self.workspace, boards=SQLiteBoardRepository(self.state), artifacts=self.artifacts,
            links=self.board_artifact_links, memory=FileBoardMemoryStore(root), scene=self.scene, data_root=root,
            diagnostics=diagnostics)
        self.prefab_drafts = PrefabDraftCoalescer(self.prefabs, quiet_s=STUDIO_RELOAD_QUIET_S,
                                                  max_wait_s=STUDIO_RELOAD_MAX_WAIT_S, diagnostics=diagnostics)
        # Surface de lecture de Variantes (native-studio-playback-fix Slice 09) : une lecture se montre DANS Variantes, en mémoire ;
        # aucune fenêtre du Board n'est créée pour jouer. Les anciennes fenêtres `studio_stage` / `studio_aux` d'un Core précédent sont
        # archivées une dernière fois (registre d'ids relu puis mis de côté, balayage par catégorie ET préfixe). Les pins qu'elle montre
        # (scène, détours) sont une source de pins.
        self.presentation_studio_stage = RunSurface(
            validator=self.prefabs, diagnostics=diagnostics,
            reclaimer=LegacyStageReclaimer(self.scene, StageLedger(FileStageLedger(root), diagnostics=diagnostics),
                                           diagnostics=diagnostics))
        self.studio_pins.add_source("variants_run", self.presentation_studio_stage.pins)
        self.studio_stage = StageWindows(self.presentation_studio_stage, diagnostics=diagnostics)
        self.presentation_studio_reload = PresentationStudioReloadService(
            self.presentation_studio, self.prefabs, self.prefab_drafts, self.studio_stage, pins=self.studio_pins,
            edits=self.presentation_studio_edit, events=studio_events, diagnostics=diagnostics,
            builder=self.remotion_player,
            studio_workspace=None if self.remotion_studio is None else self.remotion_studio.workspace_base)
        # Événements des cadres (Slice 04) : `state` écrit `prefab.data` par le
        # réducteur (acteur `user`, `basis` contrôlée sous le verrou de la
        # scène), `notify` est consigné ; aucun n'exécute d'outil.
        # Slice 09 (native-studio-playback-fix) : les cadres de la surface de lecture de Variantes envoient leurs événements ici aussi ;
        # un `state` écrit les données de la surface (mémoire), jamais un objet du Board.
        self.prefab_events = PrefabEventService(self.scene, self.prefabs, diagnostics=diagnostics,
                                                surface=self.presentation_studio_stage)
        # Lecture d'une Presentation (Slice 12) : etat en memoire de Core (R6), une surface de lecture par run (Variantes, Slice 09),
        # detours en calques toujours retires, mode d'interaction commute/restaure par `InteractionModeService`. Controle de direction artistique :
        # le service de la Slice 09 (`require_art_direction`), obligatoire : une lecture serieuse sans direction artistique est
        # refusee (`presentation_studio_art_direction_required`), et sans ce controle le coeur ne demarre pas.
        if not callable(getattr(self.presentation_studio, "require_art_direction", None)):
            raise RuntimeError("the presentation studio service must provide require_art_direction (playback gate)")
        self.presentation_studio_playback = PresentationStudioPlaybackService(
            self.presentation_studio, self.presentation_studio_edit, self.presentation_studio_stage,
            self.interaction_mode, bus=self.events, diagnostics=diagnostics, stage_observer=self.studio_stage,
            gate=self.presentation_studio, detour_validator=self.prefabs, timeline_source=self.prefabs,
            events=StudioPlaybackEvents(self.conversation_event_emitter, lambda: self.brain.live_conversation_id()))
        # Slice 16 x Slice 12 : la lecture reste liee a sa variante; archiver la variante jouee est refuse.
        self.presentation_studio_variants.bind_playback(self.presentation_studio_playback)
        # Rail permanent des presentations : masquer / archiver (rail.json a cote du manifeste), etat de travail en memoire (bleu / vert /
        # orange, alimente par les outils du cerveau, `edit_committed` et les echecs d'edition) et demandes d'ecran du cerveau.
        self.presentation_studio_rail = PresentationRail(self.presentation_studio)
        self.presentation_studio_rail.bind_playback(self.presentation_studio_playback)
        # Rail actif (S07, D10) : apercu = dernier `presentation_still` complet de chaque presentation, lu dans le registre (borne, cache).
        self.presentation_studio_rail.bind_artifacts(self.artifacts)

        async def _rail_edit_committed(presentation_id: str, _variant_id: str, _revision: int, _origin: object | None) -> None:
            self.presentation_studio_rail.on_edit_committed(presentation_id)

        self.presentation_studio_edit.add_commit_listener(_rail_edit_committed)
        self.presentation_studio_edit.add_failure_listener(self.presentation_studio_rail.on_edit_failed)
        # Variantes locales d'une scene (Slice 17): lecture, apercu en memoire (la lecture montre l'apercu sur sa surface de
        # Variantes, en pause seulement), promotion par l'operation de branche de la Slice 16. Les ecritures sont des operations
        # d'edition (`scene_variant.*`), donc la meme porte que la voix.
        self.presentation_studio_scene_variants = PresentationStudioSceneVariants(
            self.presentation_studio, self.presentation_studio_edit, self.presentation_studio_variants,
            diagnostics=diagnostics)
        self.presentation_studio_scene_variants.bind_playback(self.presentation_studio_playback)
        # Comparaison et composition de variantes (Slice 19): la comparaison est un etat d'interface en memoire (2 ou 4 variantes,
        # scenes logiques synchronisees) qui n'ecrit aucune variante; la composition cree UNE variante enfant par l'operation de
        # branche de la Slice 16 (`compose=`), sources immuables, provenance par dimension ecrite avec elle.
        self.presentation_studio_compare = PresentationStudioCompare(self.presentation_studio)
        self.presentation_studio_composition = PresentationStudioComposition(
            self.presentation_studio, self.presentation_studio_variants)
        # Modeles reutilisables (Slice 20) : le code reutilisable est publie dans la bibliotheque partagee (`self.prefabs`, jamais un
        # second catalogue) ; le document `ptp_...` ne garde que la composition, dans `<data_root>/presentation_templates/`.
        self.presentation_studio_templates = PresentationStudioTemplates(
            self.presentation_studio, self.prefabs, FilePresentationTemplateStore(root), edit=self.presentation_studio_edit,
            diagnostics=diagnostics)
        # Nouvelle version d'un prefab epingle (Remotion Slice 19) : avis en lecture seule, essai dans une variante enfant (branche de la
        # Slice 16), jamais de mise a jour automatique ni de pin remplace sans variante.
        self.presentation_studio_upgrades = PresentationStudioUpgrades(
            self.presentation_studio, self.presentation_studio_variants, self.prefabs, edit=self.presentation_studio_edit)
        # Horloge de composition (native-studio-playback-fix Slice 04) : la carte pure des scenes Remotion d'une variante, en lecture
        # seule (manifestes des pins) ; Core ne tient aucune horloge de media pour la video continue.
        self.presentation_studio_composition_clock = PresentationStudioCompositionClock(
            self.presentation_studio, self.prefabs, diagnostics=diagnostics)
        # master-project-studio-export Slice 05 (`docs/remotion-master-project.md` § 11): the ONE live readiness read of a variant's master
        # project (route `.../master-project`, Remotion Studio's master target); read only, no process.
        self.remotion_master_project = MasterProjectReader(studio=self.presentation_studio, prefabs=self.prefabs, diagnostics=diagnostics)
        # Slice 06 x Slice 12 : le rechargement lit la position de la lecture et re-epingle la surface `variants-run-<run_id>` que
        # la lecture lui a liee (`stage_observer`, Slice 09) ; une scene non affichee est seulement re-epinglee.
        self.presentation_studio_reload.bind_playback(self.presentation_studio_playback)
        # native-studio-playback-fix Slice 12 : Remotion Studio publie son espace de travail dans une scene par la SEULE porte d'edition de
        # source (`apply_source_edit`, acteur `user`) : nouvelle version, conflit sur la base, retour arriere = republier.
        if self.remotion_studio is not None:
            from jarvis.core.remotion_studio_publish import VariantScenePublisher
            self.remotion_studio.bind_publisher(VariantScenePublisher(self.presentation_studio, self.presentation_studio_reload))
            self.remotion_studio.bind_master_reader(self.remotion_master_project.live_plan)
            # Slice 13 rework (QA B3): the user opening (or syncing) a scene in Remotion Studio ends the agent's permission on it.
            edits = self.presentation_studio_edit
            self.remotion_studio.add_scene_listener(lambda pin: edits.release_authored_for_pin(pin.prefab_id, pin.version))
        # Pins : une source par magasin (undo 08 ; variantes vivantes et archivees 16 par `rebuild` ; scene vivante et surface de
        # lecture de Variantes, liees plus haut ; retenues en vol du rechargement).
        self.studio_pins.add_source("undo", self.presentation_studio_history.pins)
        # Purge definitive des presentations ARCHIVEES (demande explicite de l'utilisateur, plan + jeton + oui) : sauvegarde complete
        # sous `<data_root>/backups/purge-presentations-<horodatage>/` (dossiers, sources de scene, Artifacts, copie coherente de
        # jarvis.sqlite3), puis effacement ; chaque etat en memoire qui nomme la presentation l'oublie ensuite.
        self.presentation_studio_purge = PresentationPurge(self.presentation_studio, backups=FilePurgeBackups(root))
        self.presentation_studio_purge.bind_artifacts(self.artifacts, self.state.backup_to)
        self.presentation_studio_purge.bind_prefabs(self.prefabs)
        self.presentation_studio_purge.bind_playback(self.presentation_studio_playback)
        for name, hook in (("variants", self.presentation_studio_variants.drop_presentation),
                           ("pins", self.studio_pins.forget_presentation),
                           ("rail", self.presentation_studio_rail.forget),
                           ("compare", self.presentation_studio_compare.forget),
                           ("reload", self.presentation_studio_reload.forget_presentation),
                           ("stage", self.studio_stage.unbind),
                           ("edit", self.presentation_studio_edit.forget_presentation),
                           ("engine_choice", self.presentation_studio.forget_presentation)):
            self.presentation_studio_purge.add_forget_hook(name, hook)
        # Projection runtime (Slice 04) : chaque sous-agent et chaque job
        # deviennent des étoiles sans tour du cerveau. Seul écrivain `runtime`
        # de la scène ; abonné tolérant de `core.work.updated`, il se
        # réconcilie depuis l'instantané de travail. Démarré après la scène,
        # arrêté avant sa fermeture. Slice 10 : au démarrage, il marque
        # « état inconnu » les étoiles d'une vie précédente, relit l'issue
        # persistée des jobs terminés, et interrompt après
        # `scene_restart_grace_s` celles qu'aucun producteur n'a redites.
        # Slice 09 (partie 2) : captures visuelles exceptionnelles, rendues par la
        # page meneuse visible du Control Center. Sans magasin injecté (tests,
        # outils), la route répond `capture_unavailable`.
        self.scene_captures = SceneCaptureBroker(scene_capture_store, diagnostics=diagnostics)
        self.scene_projector = SceneProjector(
            work=self.work_state, scene=self.scene, events=self.events, diagnostics=diagnostics,
            restart_grace_s=scene_restart_grace_s, job_outcomes=self.jobs.observe_persisted_outcomes,
            # Slice 08 (orchestration) : rôles et relations réelles lus dans l'historique des missions (lecture seule).
            missions=self.mission_history,
        )
        # Purge des archivés : ce que la projection peut encore écrire garde sa pierre tombale (sinon l'étoile renaîtrait).
        self.scene.attach_archive_retention(self.scene_projector.retained_archive_ids)
        # Fenêtres liées à un fichier (`ScenePayload.source_path`) : le résumé
        # suit le fichier, sans tour du cerveau.
        self.scene_file_watcher = SceneFileWatcher(self.scene, diagnostics=diagnostics, notifier_factory=file_change_notifier_factory)
        # Tâche 12 : le cerveau lit ce même magasin à chaque tour, et une
        # politique abonnée à `core.work.updated` retient pour lui les échecs,
        # interruptions et blocages (voir `jarvis/core/brain_context.py`).
        #
        # Le réveil est câblé. Sans lui, la politique n'était qu'un tampon :
        # un sous-agent pouvait mourir sans un mot, et l'utilisateur ne
        # l'apprenait qu'en reparlant de lui-même — donc jamais s'il se taisait.
        # Le rappel arrive par une fermeture, car `self.brain` n'existe que
        # plus bas ; il ne dit rien lui-même, il ouvre un tour et laisse le
        # cerveau choisir ses mots.
        # Slice 04b : portée par Board — seul le Board qui a la parole voit son
        # travail (plus le travail non attribué) et peut être réveillé.
        self.work_attention = WorkAttentionPolicy(
            diagnostics=diagnostics,
            wake=self._wake_brain_for_work,
            wake_interval_s=work_attention_wake_interval_s,
            active_board=lambda: self.speech_authority.board_id,
        )
        self.brain_context = BrainContextBuilder(
            reader=self.work_state,
            store_id=self.work_state.store_id,
            attention=self.work_attention,
            diagnostics=diagnostics,
            active_board=lambda: self.speech_authority.board_id,
            # Slice 05 (organic-agent-orchestration) : la mission de chaque sous-agent retenu, sans E/S.
            missions=self._mission_of,
            # Slice 06 : les relations connues de chaque sous-agent retenu, une ligne chacune, sans E/S.
            relations=self._relations_of,
        )
        self.notifications =NotificationService(self.state, notification_delivery or NullNotificationDelivery())
        self.calendar = CalendarService(calendar_backend or InMemoryCalendarBackend())
        # Pas de repli en mémoire pour Drive : un faux Drive donnerait à
        # l'utilisateur la certitude d'avoir déposé un fichier qui n'existe pas.
        self.drive = DriveService(drive_backend)
        # Le cerveau autoritaire vit dans Core (Décision 01). Le backend fort est
        # injecté depuis l'extérieur (Décision 28) : à défaut, l'objet nul défini
        # dans `brain_service` garde un démarrage headless possible sans jamais
        # faire croire qu'un tour a été traité.
        # `jobs` est la couture d'annulation (`WorkCanceller`) : une décision
        # explicite du cerveau doit arrêter le job qu'elle vise, sinon
        # l'annulation ne serait qu'une écriture d'état.
        self.brain = BrainOrchestrator(
            conversations=self.conversations,
            events=self.events,
            backend=brain_backend,
            jobs=self.jobs,
            diagnostics=diagnostics,
            supersede_stale_replies=supersede_stale_replies,
            turn_budget_s=brain_turn_budget_s,
            work_context=self.brain_context,
            voice_ledger=self.voice_ledger,
            conversation_events=self.conversation_event_emitter,
            speech_authority=self.speech_authority,
            board_of=self.sessions.board_of,
            board_context=self.sessions.board_context,
            session_context=self._session_context,
            memory_context=self.memory.context,
            attachments_context=self.uploads.brain_attachments,
            prefab_events=self._take_prefab_events,
            prefab_events_requeue=self.prefab_events.requeue_notify,
        )
        self.outcomes = self.brain.outcomes
        self.voice_admission = self.brain.admission
        # Presentateur Jarvis (Slice 14) : dit les lignes de la partition par `announce_notice` UNIQUEMENT (aucune seconde pile
        # vocale), observe les faits de parole que Voice enregistre deja (`mouth.speech.*`, via l'emetteur d'evenements de Core),
        # execute les sequences verrouillees. Construit apres le cerveau ; ne fait rien tant qu'aucune lecture n'est active.
        self.presentation_studio_presenter = PresentationStudioPresenter(
            self.presentation_studio_playback, self.brain, diagnostics=diagnostics,
            events=StudioPresenterEvents(self.conversation_event_emitter, lambda: self.brain.live_conversation_id()))
        self.conversation_event_emitter.add_listener(self.presentation_studio_presenter.on_event)
        from jarvis.core.back_brain import BackBrainTaskService
        self.back_brain = BackBrainTaskService(self.jobs, self.conversations, self.voice_ledger)
        self.tools = CoreToolRouter(scheduler=self.scheduler, calendar=self.calendar, drive=self.drive, timezone=timezone,
                                    frame_untrusted_content=self.connector_policy.frame_untrusted_content,
                                    native_calendar=self.connector_policy.offers_native_calendar,
                                    memory_tools=lambda: self.memory.tools)
        self._stopped = asyncio.Event()
        self._notification_task: asyncio.Task[None] | None = None
        self._notification_queue: asyncio.Queue[ProtocolEnvelope] | None = None
        # Relais spontanés du cerveau (fin d'un sous-agent) : capacité
        # optionnelle du backend, détectée structurellement comme les autres.
        self._brain_notices = getattr(brain_backend, "next_notices", None)
        # Mode d'interaction remis au backend cerveau (Slice 07) : le modèle
        # doit savoir qu'il présente, sinon il rédige des phrases que la porte
        # de parole du processus Voice jettera. Capacité optionnelle, détectée
        # comme `next_notices` ci-dessus ; l'abonné est synchrone, comme celui
        # de la mémoire de séance, pour que le tour suivant porte déjà la
        # bonne valeur.
        # Journal de diagnostic remis au backend (capacité optionnelle) : ce que
        # l'adaptateur retire de la réponse de l'agent doit se voir (Slice 04).
        attach_diagnostics = getattr(brain_backend, "attach_diagnostics", None)
        if callable(attach_diagnostics) and diagnostics is not None:
            attach_diagnostics(diagnostics)
        # Mode assistant Symphonia (`docs/symphonia-assistant-mode.md` § 10) : le backend reçoit CE routeur, la frontière
        # d'outils et sa politique (`V2ActionBroker`), pour exécuter les capacités locales que le PA demande. Capacité
        # optionnelle, sondée après `attach_diagnostics` (le manifeste annoncé est journalisé) ; le backend du Control
        # Center ne l'a pas.
        attach_core_tools = getattr(brain_backend, "attach_core_tools", None)
        if callable(attach_core_tools):
            attach_core_tools(self.tools)
        # UI Brain de Symphonia (tâche maestro-brains-v1, Slice 05) : le backend reçoit la scène, les Boards et les
        # prefabs de CE Core pour exécuter les capacités d'interface (`ui_*`) que l'agent lié au rôle UI demande, par les
        # mêmes propriétaires que le Tool Brain. Capacité optionnelle : le backend du Control Center ne l'a pas.
        attach_ui_scene = getattr(brain_backend, "attach_ui_scene", None)
        if callable(attach_ui_scene):
            attach_ui_scene(self.scene, self.boards, self.prefabs)
        # Pont Voice / Speech (tâche maestro-brains-v1, Slice 03) : le backend observe le registre vocal de CE Core (ce
        # que Voice a réellement dit et entendu) pour le rendre au Speech Brain, et sert le briefing permanent qu'une
        # séance vocale neuve reçoit au démarrage (`speech_briefing`). Capacités optionnelles, sondées comme les autres.
        attach_voice_ledger = getattr(brain_backend, "attach_voice_ledger", None)
        if callable(attach_voice_ledger):
            attach_voice_ledger(self.voice_ledger)
        self._speech_briefing = getattr(brain_backend, "speech_briefing", None)
        # Réponses directes du PA que la voix n'a pas dites (séance close à la réponse, Slice 03 maestro-fluid-conversation) :
        # rejouées une fois à l'ouverture suivante. Capacités optionnelles du backend Symphonia.
        self._direct_answers_pending = getattr(brain_backend, "direct_answers_pending", None)
        self._count_direct_answer_replay = getattr(brain_backend, "count_direct_answer_replay", None)
        self._direct_replay_task: asyncio.Task[None] | None = None
        observe_mode = getattr(brain_backend, "observe_interaction_mode", None)
        if callable(observe_mode):
            self.interaction_mode.add_listener(observe_mode)
        # Rappels d'agenda proactifs : absents sans lecteur de réglages (tests, Core sans Control Center).
        self.agenda_reminders: AgendaReminderService | None = None
        if agenda_settings is not None:
            from zoneinfo import ZoneInfo
            self.agenda_reminders = AgendaReminderService(
                settings=agenda_settings, fetch=self._fetch_agenda, wake=self.brain.wake_for_agenda,
                memory_path=root / "agenda_reminders.json", zone=ZoneInfo(timezone), diagnostics=diagnostics or NullDiagnosticSink(),
                user_turn_at=lambda: self.brain.last_user_turn_at,
                **({"clock": agenda_clock} if agenda_clock is not None else {}), tick_s=agenda_tick_s,
                frame_untrusted_content=self.connector_policy.frame_untrusted_content)
        self._brain_notice_task: asyncio.Task[None] | None = None
        self._host_align_task: asyncio.Task[bool] | None = None
        self._work_attention_task: asyncio.Task[None] | None = None
        self._work_attention_queue: asyncio.Queue[ProtocolEnvelope] | None = None

    def _mission_of(self, item: WorkItem) -> tuple[str | None, bool] | None:
        """L'appartenance de mission connue d'un travail, pour le contexte du cerveau (`MissionHistoryService.mission_ref`)."""

        ref = self.mission_history.mission_ref(item.source, item.external_id)
        return (ref.mission_id, ref.mission_owner) if ref is not None and ref.mission_id is not None else None

    def _relations_of(self, item: WorkItem) -> tuple[str, ...]:
        """Les relations connues d'un travail, pour le contexte du cerveau (`MissionHistoryService.relation_refs`)."""

        return self.mission_history.relation_refs(item.source, item.external_id)

    async def start(self) -> None:
        if self.health.ready:
            return
        try:
            await self.state.initialize()
            # Une ligne par étape de migration appliquée (de, vers, lignes changées) : la seule trace, avec la
            # sauvegarde `.v<N>.bak`, qu'une base a migré (Slice 08 de la refonte roue/Dossier).
            for step in getattr(self.state, "migrations_applied", None) or []:
                self._diagnostics.emit("core.state.migrated",
                                       f"jarvis.sqlite3 migrée de v{step['from']} à v{step['to']} ({step['rows']} lignes changées)",
                                       data=dict(step))
            # Worker d'embeddings de l'index sémantique (s'il existe) : tâche de fond, ne lève pas, ne bloque pas.
            await self.memory.start()
            # Before any route or task can admit a turn: repair user events a
            # crash lost between the durable turn and the emitter commit.
            # Needs only `state` (same DB); never raises.
            await self.voice_admission.backfill_user_turns_accepted(self.conversation_events)
            # Avant toute route : Board `default` garanti (migration idempotente),
            # puis Session **reprise** (la restée ouverte, même conversation ;
            # sinon une neuve sur le dernier Board actif — la toute première
            # Session de la base adopte la conversation la plus récente) et son
            # Context actif garanti, puis mode de ce Board
            # réappliqué (`board_restore`) et abonnement au mode. Le serveur ne
            # démarre qu'après `start()` : aucune route ne voit Core sans
            # Session. Lève seulement si la base refuse.
            await self.boards.ensure_default()
            await self.sessions.start()
            # Captures restées ouvertes d'une vie précédente (Core mort avec
            # l'arbre) : réparation de famille puis `partial`/`failed`,
            # `capture.gap`, jamais relancées (Slice 05). **Avant** la reprise
            # générique : la réparation (en-tête WAV) doit précéder la
            # promotion du `.partial`. Ne lève pas.
            recovered = await self.captures.recover()
            # Transcriptions d'enregistrements reprises depuis leur curseur
            # (Slice 06) : leurs projections `pending` ont un propriétaire
            # vivant, la reprise générique les laisse. Les dernières captures
            # arrêtées par l'arrêt normal de Core (qui ne notifie pas) et
            # restées sans projection sont rattrapées. Ne lève pas.
            await self.transcripts.recover(recovered.partial + recovered.complete, recent=self.captures.recent)
            # Artifacts restés `pending` d'une vie précédente -> `partial` ou
            # `failed`, avant tout écrivain (Slice 04). Ne lève pas.
            # Les rendus de présentation `pending` (Slice 16) ont leur propre reprise (un `.partial` de vidéo n'est jamais promu à l'aveugle) :
            # ils sont laissés ici, puis `reconcile` tue un processus de rendu orphelin et les rend `failed` / `partial`. Ne lève pas.
            render_owner = None if self.presentation_render is None else PresentationRenderService.owns
            # Téléversements `pending` (Slice 07 chat) : jamais promus `partial` (un fichier tronqué n'est pas
            # joignable) ; `uploads.recover` les solde `failed` sans payload juste après. Ne lève pas.
            await self.artifacts.recover_pending(
                owned=lambda artifact: (self.transcripts.owns(artifact) or self.uploads.owns(artifact)
                                        or (render_owner is not None and render_owner(artifact))))
            await self.uploads.recover()
            if self.presentation_render is not None:
                await self.presentation_render.reconcile()
            # Après les reprises : le worker reprend depuis le curseur de chaque Context.
            self.context_enrichment.start()
            await self.boards.start(ensure_default=False)
            # Plugins MCP : `connecting` laissé par un arrêt brutal remis à
            # `disconnected` avant toute route. Ne lève pas (registre illisible :
            # journalisé, chaque route le rendra 500).
            await self.mcp_plugins.start()
            # Capacités locales : une installation « en cours » d'une vie précédente devient `failed`/`install_interrupted`,
            # un processus disparu devient `crashed`. N'installe, ne lance, n'arrête rien. Ne lève pas.
            if self.local_capabilities is not None:
                await asyncio.to_thread(self.local_capabilities.reconcile)
            if self.remotion_studio is not None:
                await self.remotion_studio.reconcile()
            # Ne lève pas : un refus est journalisé et la scène reste
            # indisponible pendant que le reste de Core démarre. Fichier
            # distinct de `state` : indépendante du rattrapage ci-dessus.
            await self.scene.start()
            # Balayage des publications interrompues puis chargement du
            # catalogue des prefabs. Ne lève pas (catalogue illisible :
            # journalisé, chaque demande relit).
            await self.prefabs.start()
            # Slice 16, AVANT la reprise de la Slice 08: les fichiers de variante retrouvent le dossier que le manifeste leur donne
            # (archivage/restauration interrompus), les orphelins sont rapportes. Ordre obligatoire: la reprise ci-dessous recharge en
            # tache de fond la variante ACTIVE de chaque Presentation; un archivage interrompu qui devait changer l'active a pu deja
            # deplacer ce fichier vers archive/, et la reprise le rapporterait introuvable alors que la reconciliation le remet en place.
            # Ne leve pas.
            await self.presentation_studio_variants.start()
            # Restes d'écritures interrompues des Presentations balayés, variante active de chaque Presentation rechargée
            # (reprise, Slice 08). Ne lève pas.
            await self.presentation_studio.start()
            # Slice 06: apres la reconciliation des variantes (ci-dessus, ordre garanti par la Slice 16) et la reprise de la Slice 08,
            # l'index des épinglages est construit depuis les documents, variantes archivees comprises (la rétention reste fermée
            # tant qu'il manque), puis les scènes dont le pin n'avait pas été vu monte sont retrouvées. Ne lèvent pas.
            await self.studio_pins.rebuild(self.presentation_studio_variants)
            await self.presentation_studio_reload.recover()
            # Objets de scene que la lecture d'une vie precedente a laisses (arret brutal) : repris par liste d'ids,
            # jamais par filtre (Slice 12). Apres la scene et le catalogue. Ne leve pas.
            await self.presentation_studio_playback.start_service()
            # Rétention des captures (5 fichiers, 24 h). Ne lève pas.
            await self.scene_captures.start()
            # Slice 10, avant toute écriture de la projection et toute route :
            # les étoiles non terminées d'une vie précédente passent à
            # `unknown`, la grâce est armée. Ne lève pas (scène indisponible :
            # la boucle reprend le marquage).
            await self.scene_projector.reconcile_restart()
            # Après la scène (même indisponible : la projection attend et le
            # journalise), avant `jobs.recover()` dont les interruptions
            # doivent atteindre la scène.
            self.scene_projector.start()
            self.scene_file_watcher.start()
            self.live_reaper.start()
            await self.state.save_device(Device())
            # Subscribe before recovery: overdue schedules and interrupted jobs
            # may emit events immediately during startup.
            self._notification_queue = self.events.subscribe()
            self._notification_task = asyncio.create_task(self._notification_loop(self._notification_queue), name="jarvis-v2-notifications")
            # Abonné tolérant : une éviction éteindrait l'attention pour la vie
            # du processus (rien ne se réabonne), alors qu'une rafale coûte au
            # pire une note — le statut du travail, lui, reste dans l'instantané.
            self._work_attention_queue = self.events.subscribe(max_queue=ATTENTION_QUEUE_SIZE, lossy=True)
            self._work_attention_task = asyncio.create_task(self.work_attention.run(self._work_attention_queue), name="jarvis-work-attention")
            # Historique des missions : journalise son état, s'abonne au bus ; ne lève pas (magasin refusé :
            # historique `degraded`, Core démarre quand même).
            await self.mission_history.start()
            await self.notifications.recover()
            await self.jobs.recover()
            await self._ensure_system_schedules()
            await self.scheduler.start()
            if self.agenda_reminders is not None:
                self.agenda_reminders.start()
            if callable(self._brain_notices):
                self._brain_notice_task = asyncio.create_task(self._brain_notice_loop(self._brain_notices), name="jarvis-brain-notices")
            if self.board_host is not None:
                # Slice 04b : le Control Center met au premier plan la liaison de
                # la Session neuve (CLI neuf). En tâche de fond, ne lève pas : un
                # Control Center absent se réalignera seul (`/v1/sessions/current`).
                self._host_align_task = asyncio.create_task(self.boards.align_host(), name="jarvis-board-host-align")
            self.health.ready = True
            self.health.status = "ok"
            self.health.detail = ""
        except Exception as exc:
            self.health.ready = False
            self.health.status = "fail"
            self.health.detail = f"{type(exc).__name__}: {exc}"
            await self.context_enrichment.close()
            await self.memory.stop()
            await self.live_reaper.stop()
            await self._stop_notification_loop()
            await self._stop_work_attention()
            await self.mission_history.stop()
            await self._stop_scene()
            try:
                await self.state.close()
            except Exception:
                pass
            raise

    async def connector_status(self) -> dict[str, object]:
        """`GET /v1/edition/connectors` : manifeste des connecteurs de l'édition et leur état produit.

        Faits lus ici, rien d'autre : Drive relié, agenda persistant, vue publique des plugins MCP
        (`public_view`, jamais `credential_ref`). Aucun réseau : l'état est celui que Core connaît.
        """

        plugins = [plugin.public_view() for plugin in await self.mcp_plugins.list_plugins()]
        facts = ConnectorFacts(drive_available=self.drive.available,
                               calendar_persisted=bool(self.calendar.storage.get("persisted")), plugins=plugins,
                               needs_authorization=self.connectors_needing_authorization)
        return connectors_payload(self.connector_policy, facts)

    async def _authorised_boards(self) -> frozenset[str]:
        """Boards a presentation's live references may read (Remotion Slice 15, `docs/presentation-live-refs.md`): the Board the user is
        working with, nothing else. Derived here, in trusted Core code, never from the declaration of a scene."""

        return frozenset({await self.boards.active_board_id()})

    async def _recent_user_turn(self, turn: BrainTurnInput) -> str:
        """Le tour utilisateur précédent de la conversation : il aide un rappel à résoudre les pronoms d'une phrase courte."""

        for item in reversed(await self.conversations.list_turns(turn.conversation_id, limit=6)):
            if item.kind is TurnKind.USER and item.correlation_id != turn.correlation_id and item.content.strip():
                return item.content
        return ""

    def _take_prefab_events(self) -> tuple[BrainPrefabEvent, ...]:
        """Bloc `prefab_events` du tour (Slice 07 prefabs, D-EVENTS) : `notify` pas encore remis, marqués remis."""

        return tuple(BrainPrefabEvent(seq=entry.seq, at=entry.at, object_id=entry.object_id, prefab=entry.prefab,
                                      event=entry.event, payload=entry.payload_preview())
                     for entry in self.prefab_events.take_undelivered_notify())

    async def _session_context(self, conversation_id: str | None):
        """Bloc `session_context` du tour, complété du rattrapage du Context actif (Slice 08).

        Un registre illisible n'empêche pas le tour : le bloc part sans
        rattrapage, et l'échec est journalisé (`core.context.catchup_failed`).
        """

        block = await self.sessions.session_context(conversation_id)
        if block is None or block.workspace_error is not None:
            return block
        try:
            catchup = await build_catchup(self.artifacts, block.jarvis_session_id, block.context_id,
                                          self._live_capture_ids())
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - capture: logged, the turn leaves with the summary only
            self._diagnostics.emit("core.context.catchup_failed",
                                   f"Rattrapage du Context non assemblé : {type(exc).__name__}: {str(exc)[:200]}",
                                   level="error", data={"context_id": block.context_id,
                                                        "exception_type": type(exc).__name__})
            return block
        return dataclasses.replace(block, activity=catchup.activity, latest_seq=catchup.latest_seq,
                                   transcript_tail=catchup.transcript_tail, transcript_ref=catchup.transcript_ref,
                                   artifact_refs=catchup.artifact_refs)

    async def _live_session_stopped(self, session_id: str) -> bool:
        """Le cycle de vie Live de Core tient-il cette séance pour arrêtée ? Preuve du registre vocal à la liaison."""

        from jarvis.domain.live_lifecycle import LiveLifecycleState
        record = await self.live_lifecycle.status(session_id)
        return record is not None and record.state is LiveLifecycleState.STOPPED

    def _live_capture_ids(self) -> frozenset[str]:
        """Ids des captures **en cours** et de leurs Artifacts : seule leur parole entre au rattrapage."""

        return frozenset(value for record in self.captures.status().captures
                         for value in (record.capture_id, record.artifact_id) if value)

    async def _upload_association(self) -> tuple[str, str]:
        """Session et Context actifs à la création d'un téléversement (`session_not_found` sans Session)."""

        view = await self.sessions.current_context()
        return view.context.jarvis_session_id, view.context.context_id

    async def _active_board_id(self) -> str:
        """Board affiché : `active_board_id` de la Session ouverte (`session_not_found` sans Session)."""

        return (await self.sessions.current()).session.active_board_id

    async def _links_of_artifact(self, artifact_id: str) -> dict[str, str]:
        links = await self.board_artifact_links.boards_of_artifact(artifact_id, limit=500)
        return {link.board_id: link.origin.value for link in links}

    async def _link_dropped_artifact(self, board_id: str, artifact_id: str) -> None:
        """Rattrapage d'un dépôt dont le Board a changé pendant la création : lien explicite, `origin=user`."""

        await self.workspace.artifact_link(board_id, artifact_id, origin="user")

    async def _unlink_dropped_artifact(self, board_id: str, artifact_id: str) -> None:
        """Après ce rattrapage : retrait du lien automatique posé sur le Board devenu actif (`origin=user`)."""

        await self.workspace.artifact_unlink(board_id, artifact_id, origin="user")

    async def _present_dropped_artifact(self, board_id: str, artifact_id: str) -> str | None:
        """Image déposée : fenêtre de la scène du Board affiché (`Dossier.present`), l'Artifact restant sa source."""

        shown = await self.dossier.present(board_id, f"artifact:{artifact_id}", origin="user")
        return shown["object_id"]

    async def _capture_association(self) -> CaptureAssociation:
        """Session et Context actifs au démarrage d'une capture (D-CAP, `docs/capture.md`)."""

        view = await self.sessions.current_context()
        return CaptureAssociation(view.context.jarvis_session_id, view.context.context_id)

    async def _wake_brain_for_work(self, notes) -> None:
        """Rappel de `WorkAttentionPolicy` : ouvrir un tour sur un changement de fond.

        Rien n'est dit ici, et rien n'est consommé : le cerveau décide s'il
        parle, et seuls les changements qu'un contexte de tour a vraiment
        portés sont retirés de l'attente (`take_delivered`). Une exception est
        déjà absorbée et signalée par la politique appelante
        (`core.work.attention_wake_failed`) ; le changement attend alors le
        tour suivant plutôt que d'éteindre la boucle.
        """

        await self.brain.wake_for_work_attention(tuple(notes))

    async def _fetch_agenda(self, start: datetime, end: datetime) -> list[AgendaEvent]:
        """Relire l'agenda par l'outil calendrier du plugin connecté (lecture seule).

        Aucun nom de plugin n'est figé : le premier outil `*calendar.list_events`
        d'un plugin actif et connecté. Aucun plugin calendrier = erreur claire,
        tracée une fois par la boucle (`core.agenda.fetch_failed`).
        """

        catalog = await self.mcp_plugins.external_tools()
        tool = next((item for item in catalog.get("tools", ()) if str(item.get("name", "")).endswith("calendar.list_events")), None)
        if tool is None:
            raise RuntimeError("aucun plugin connecté ne fournit calendar.list_events")
        outcome = await self.mcp_plugins.call(tool["tool_id"], {"start": start.isoformat(), "end": end.isoformat(), "limit": 200},
                                              caller={"agent": "core-agenda"})
        return events_from_outcome(outcome)

    async def _ensure_system_schedules(self) -> None:
        if "memory_maintenance" not in self.jobs.workers:
            return
        existing = await self.state.list_scheduled_items()
        if any(item.idempotency_key == "system:memory-maintenance-daily" and item.status is not ScheduledStatus.CANCELLED for item in existing):
            return
        item = ScheduledItem(
            kind="job",
            payload={"job_kind": "memory_maintenance", "payload": {}},
            next_fire_at=utc_now() + timedelta(days=1),
            recurrence_seconds=24 * 60 * 60,
            missed_run_policy=MissedRunPolicy.SKIP,
            idempotency_key="system:memory-maintenance-daily",
        )
        await self.scheduler.create(item)

    async def _notification_loop(self, queue: asyncio.Queue[ProtocolEnvelope]) -> None:
        try:
            while True:
                event = await queue.get()
                if event.message_type not in {"schedule.triggered", "schedule.triggered_late", "job.completed", "job.failed", "job.interrupted"}:
                    continue
                reference = str(event.payload.get("scheduled_item_id") or event.payload.get("job_id") or event.correlation_id)
                if event.message_type.startswith("schedule."):
                    payload = event.payload.get("payload") if isinstance(event.payload.get("payload"), dict) else {}
                    if event.payload.get("kind") == "job":
                        job_kind = str(payload.get("job_kind") or "").strip()
                        job_payload = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}
                        scheduled_for = str(event.payload.get("scheduled_for") or "unknown")
                        try:
                            await self.jobs.submit(Job(kind=job_kind, payload=job_payload, requested_by_conversation_id=event.conversation_id, idempotency_key=f"schedule:{reference}:{scheduled_for}"))
                        except Exception as exc:
                            notification = Notification(summary="Tâche planifiée Maestro en échec", body=f"Impossible de lancer {job_kind or 'la tâche'} ({type(exc).__name__}).", priority=NotificationPriority.HIGH, originating_reference_id=reference, idempotency_key=f"schedule-dispatch-failed:{reference}:{scheduled_for}")
                            try:
                                await self.notifications.create(notification, deliver=True)
                            except Exception:
                                pass
                        continue
                    summary = "Rappel Maestro"
                    body = str(payload.get("message") or "Un rappel est arrivé à échéance.")
                elif event.message_type == "job.completed":
                    summary, body = "Tâche Maestro terminée", f"La tâche {event.payload.get('kind', '')} est terminée."
                else:
                    summary, body = "Tâche Maestro à vérifier", f"État: {event.message_type}."
                notification = Notification(summary=summary, body=body, priority=NotificationPriority.NORMAL, originating_reference_id=reference, idempotency_key=f"event:{event.message_type}:{reference}")
                try:
                    await self.notifications.create(notification, deliver=True)
                except Exception:
                    # Notification state is persisted as FAILED by the service;
                    # the Core event loop must stay alive if the OS channel fails.
                    continue
        finally:
            self.events.unsubscribe(queue)

    async def _brain_notice_loop(self, next_notices) -> None:
        """Faire dire, dès qu'ils arrivent, les relais que le cerveau rédige seul.

        `next_notices()` attend (longuement) et ne lève pas en temps normal ;
        une exception inattendue est absorbée avec une pause, pour que la
        boucle survive à un backend fautif sans tourner à vide.

        Chaque relais est une notice typée (mapping `text`, `kind`,
        `supersedes_key`, `ttl_s`, `work_id` : `jarvis/domain/brain_notice.py`)
        transmise telle quelle à `announce_notice`, qui valide le genre et
        refuse en le traçant ce qui sort du contrat. Un backend qui rend encore
        de simples textes (ancien format) produit des `result` : compatibilité,
        `docs/legacy/untyped-brain-notices.md`.

        Aucune panne ne tue la boucle en silence : une lecture en échec est
        tracée (`core.brain.notice_poll_failed`) puis retentée ; un relais dont
        l'annonce lève est tracé (`core.brain.notice_dropped`,
        `reason=announce_failed`) et les suivants passent.
        """
        loop = asyncio.get_running_loop()
        while True:
            started = loop.time()
            try:
                notices = await next_notices()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - the loop must outlive a faulty backend; captured, then retried
                self._diagnostics.emit(BRAIN_NOTICE_POLL_FAILED_KIND, "lecture des relais spontanés en échec : nouvel essai dans 5 s",
                                       level="error", data={"code": "notice_poll_failed", "exception_type": type(exc).__name__,
                                                            "error": str(exc)[:300]})
                await asyncio.sleep(5.0)
                continue
            for notice in notices or ():
                await self._announce_one_notice(notice)
            if not notices and loop.time() - started < 0.05:
                # Un backend qui rend la main aussitôt ne doit pas monopoliser la boucle.
                await asyncio.sleep(1.0)

    async def _announce_one_notice(self, notice: object) -> None:
        """Un relais : l'annoncer, et tracer au lieu de propager une panne d'annonce.

        La conversation d'origine (reprise QA 04a, clé `conversation_id` du
        relais) est transmise : un relais d'un Board qui n'a plus la parole est
        retenu par la porte de parole. Absente : la conversation qui parle.
        """
        try:
            if isinstance(notice, Mapping) and notice.get(NOTICE_CHANNEL_KEY) == NOTICE_CHANNEL_QUIET:
                # Publication silencieuse de Speech (Slice 03) : un contexte discret, jamais une parole.
                refs = {name: notice.get(name) for name in ("announcement_ids", "candidate_ids") if notice.get(name)}
                await self.brain.announce_context(str(notice.get("text") or ""), refs=refs)
                return
            if isinstance(notice, Mapping):
                origin = notice.get("conversation_id")
                await self.brain.announce_notice(
                    str(notice.get("text") or ""),
                    **{name: notice.get(name) for name in NOTICE_TYPING_FIELDS},
                    conversation_id=origin if isinstance(origin, str) and origin else None)
            else:
                await self.brain.announce_notice(str(notice), conversation_id=getattr(notice, "conversation_id", None))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - one bad relay must not kill the loop; captured with its cause
            self._diagnostics.emit(BRAIN_NOTICE_DROPPED_KIND, "relais du cerveau non annoncé : l'annonce a échoué",
                                   level="error", data={"reason": "announce_failed", "code": "announce_failed",
                                                        "exception_type": type(exc).__name__, "error": str(exc)[:300]})

    #: Attente (au plus) d'un nouvel abonné à `/v1/events` après l'ouverture d'une séance : la voix de la séance neuve.
    DIRECT_REPLAY_SUBSCRIBE_TIMEOUT_S = 30.0
    #: Laisse l'accueil de la séance partir avant la réponse rejouée.
    DIRECT_REPLAY_GRACE_S = 1.5

    def arm_direct_answer_replay(self) -> None:
        """Une séance vocale s'ouvre : rejouer, une fois la voix abonnée, les réponses du PA qu'elle n'a pas dites.

        Appelé par la route du contexte de conversation (le démarrage d'une séance). Core ne rejoue rien aux abonnés
        (Décision 31) : la parole n'est donc publiée qu'après l'arrivée d'un nouvel abonné. Une réponse déjà dite n'est
        plus gardée ; une rejouée sans succès deux fois devient du contexte (`DirectAnswerKeeper`). Ne lève jamais."""

        pending = self._direct_answers_pending
        if not callable(pending) or (self._direct_replay_task is not None and not self._direct_replay_task.done()):
            return
        try:
            if not pending():
                return
        except Exception as exc:  # noqa: BLE001 - optional capability: captured, nothing is replayed
            self._diagnostics.emit("core.brain.direct_replay_failed", "réponses du PA en attente illisibles", level="error",
                                   data={"exception_type": type(exc).__name__, "error": str(exc)[:300]})
            return
        baseline = self.events.subscriber_count
        self._direct_replay_task = asyncio.create_task(self._replay_direct_answers(baseline), name="jarvis-direct-replay")

    async def _replay_direct_answers(self, baseline: int) -> None:
        from jarvis.domain.speech_bridge import direct_answer_work_id

        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.DIRECT_REPLAY_SUBSCRIBE_TIMEOUT_S
        while self.events.subscriber_count <= baseline:
            if loop.time() >= deadline:
                self._diagnostics.emit("core.brain.direct_replay_skipped", "voix pas abonnée à temps : réponses du PA gardées",
                                       level="warning", data={"reason": "not_subscribed"})
                return
            await asyncio.sleep(0.2)
        await asyncio.sleep(self.DIRECT_REPLAY_GRACE_S)
        try:
            answers = self._direct_answers_pending()
        except Exception:  # noqa: BLE001 - same capability, same capture as above
            return
        for correlation_id, text in answers:
            if callable(self._count_direct_answer_replay):
                self._count_direct_answer_replay(correlation_id)
            self._diagnostics.emit("core.brain.direct_replayed", "réponse du PA non entendue : redite à l'ouverture",
                                   data={"correlation_id": correlation_id, "chars": len(text)})
            try:
                await self.brain.announce_notice(text, kind="result", work_id=direct_answer_work_id(correlation_id))
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - one answer must not block the next
                self._diagnostics.emit("core.brain.direct_replay_failed", "réponse du PA non redite", level="error",
                                       data={"correlation_id": correlation_id, "exception_type": type(exc).__name__,
                                             "error": str(exc)[:300]})

    def speech_briefing(self) -> str | None:
        """Le briefing permanent de Speech pour une séance vocale neuve (Slice 03) ; `None` sans Speech.

        Lu par la route du contexte de conversation ; ne lève jamais (une panne coûte le briefing, pas la séance)."""

        reader = self._speech_briefing
        if not callable(reader):
            return None
        try:
            text = reader()
        except Exception as exc:  # noqa: BLE001 - optional capability: captured, the voice session starts un-briefed
            self._diagnostics.emit("core.brain.speech_briefing_failed", "briefing de Speech illisible : séance sans",
                                   level="error", data={"exception_type": type(exc).__name__, "error": str(exc)[:300]})
            return None
        return text if isinstance(text, str) and text.strip() else None

    async def _stop_brain_notice_loop(self) -> None:
        replay, self._direct_replay_task = self._direct_replay_task, None
        if replay is not None:
            replay.cancel()
            await asyncio.gather(replay, return_exceptions=True)
        task, self._brain_notice_task = self._brain_notice_task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _stop_notification_loop(self) -> None:
        task, self._notification_task = self._notification_task, None
        queue, self._notification_queue = self._notification_queue, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if queue is not None:
            self.events.unsubscribe(queue)

    async def _stop_work_attention(self) -> None:
        task, self._work_attention_task = self._work_attention_task, None
        queue, self._work_attention_queue = self._work_attention_queue, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if queue is not None:
            self.events.unsubscribe(queue)
        await self.work_attention.stop()

    async def _stop_scene(self) -> None:
        """Arrêter la projection, puis fermer la scène : aucun écrivain ne survit à la fermeture.

        `scene_projector.stop()` annule aussi la minuterie de grâce de
        redémarrage (Slice 10) : aucune tâche ne lui survit.

        Le cerveau n'écrit pas la scène dans cette Slice ; le transport HTTP
        (Slice 03) est arrêté par son serveur avant `stop()`, et une commande
        encore en vol termine sa transaction (`close` attend le verrou).
        """

        await self.presentation_studio_presenter.close()  # d'abord le pilote : il ne doit plus rien dire pendant la fermeture
        await self.presentation_studio_playback.close()  # fin propre d'une lecture vivante, avant la fermeture de la scene
        await self.scene_file_watcher.stop()
        await self.scene_projector.stop()
        await self.scene.close()

    async def stop(self) -> None:
        if self.health.status == "stopped":
            return
        self.health.ready = False
        self.health.status = "stopping"
        # Plus de rechargement accepté ; la rafale de retouches en attente est publiée (`flush`, sinon jamais) et les
        # éditions en vol finissent (bornées) AVANT que la scène et les prefabs ne se ferment.
        await self.presentation_studio_reload.close()
        # Une capture en attente échoue aussitôt (`capture_cancelled`).
        self.scene_captures.close()
        # La reprise des Presentations (Slice 08) tourne derrière le démarrage : on l'arrête sans rien écrire.
        await self.presentation_studio.stop()
        # Captures explicites arrêtées et finalisées avant toute fermeture
        # (`core_shutdown`), bornées par l'échéance d'arrêt des sources.
        await self.captures.close()
        # Transcriptions arrêtées où elles sont : curseur durable, reprises au démarrage.
        await self.transcripts.close()
        # Enrichissement arrêté entre deux tours : curseur durable, rejeu borné au démarrage.
        await self.context_enrichment.close()
        self.back_brain.stopping = True
        self.jobs.owned.stopping = True
        await self.live_reaper.stop()
        # Le cerveau s'arrête en premier : ses tâches écrivent en base via
        # ConversationService et publient sur le bus, deux ressources fermées plus bas.
        # Le relais spontané le précède : il alimente le cerveau.
        await self._stop_brain_notice_loop()
        if self.agenda_reminders is not None:
            await self.agenda_reminders.stop()
        align, self._host_align_task = self._host_align_task, None
        if align is not None and not align.done():
            align.cancel()
            await asyncio.gather(align, return_exceptions=True)
        # La politique d'état de travail aussi : un réveil pourrait nourrir le cerveau.
        await self._stop_work_attention()
        await self.mission_history.stop()
        await self.brain.stop()
        await self._stop_notification_loop()
        await self.scheduler.stop()
        try:
            if not await self.back_brain.stop():
                self.health.status = "state_persistence_unknown"
                self.health.detail = "back brain submission remains owned while storage completes"
                return
            if not await self.jobs.stop():
                self.health.status = "state_persistence_unknown" if self.jobs.owned.persistence_failures else "cleanup_unknown"
                self.health.detail = "back brain finalization remains owned and unconfirmed"
                return
        finally:
            # Sur tous les chemins, retours anticipés et exceptions compris : la
            # projection (dernier écrivain runtime) s'arrête après les jobs,
            # pour que leurs fins atteignent la scène, et avant la fermeture.
            await self._stop_scene()
        # Juste avant la fermeture de la base, après les arrêts qui peuvent
        # rendre la main sur une persistance incertaine (la vidange ne doit pas
        # allonger ce chemin-là) : vidange bornée, le reste est compté et tracé.
        # Après la scène : fichier distinct, aucun des deux n'écrit dans l'autre.
        await self.conversation_event_emitter.stop()
        # Le worker d'embeddings s'arrête : un index dérivé ne retient rien de durable.
        await self.memory.stop()
        # Aucune écriture de plugin en vol à la fermeture ; connexions fermées ≤ 5 s (Slice 03).
        await self.mcp_plugins.stop()
        # Une installation npm en vol est interrompue (arbre tué, état `failed`, reprise par `repair`) ; ne lève pas.
        if self.presentation_render is not None:
            await self.presentation_render.stop()  # annule le rendu en cours (arbre tué), les travaux en file échouent `interrupted`
        if self.remotion_studio is not None:
            await self.remotion_studio.stop()
        if self.local_capabilities is not None:
            await self.local_capabilities.stop()
        # L'écouteur du bac à sable Remotion (ouvert à la demande) est fermé avec Core.
        if self.remotion_sandbox is not None:
            await self.remotion_sandbox.stop()
        await self.state.close()
        self.health.status = "stopped"
        self._stopped.set()

    def _stop_studio_before(self, _capability_id: str, _operation: str) -> None:
        """Crochet de `LocalCapabilityService` : le Studio d'abord ; un arrêt raté refuse l'opération (code `stop_failed`)."""

        from jarvis.domain.local_capabilities import LocalCapabilityError, LocalCapabilityErrorCode
        from jarvis.domain.remotion_studio import StudioError
        try:
            self.remotion_studio.stop_for_capability_change()
        except StudioError as exc:
            raise LocalCapabilityError(LocalCapabilityErrorCode.STOP_FAILED, f"the Remotion Studio could not be stopped: {exc.code.value}") from None

    async def wait(self) -> None:
        await self._stopped.wait()
