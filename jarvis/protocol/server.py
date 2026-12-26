from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import asdict
import hmac
import re

from aiohttp import web

from jarvis.core.v2_app import JarvisCoreApplication
from jarvis.core.assistant_welcome import WELCOME_LOCAL_MODE, WELCOME_REQUESTERS, AssistantWelcome, WelcomeRefused
from jarvis.domain.speech_bridge import CONTEXT_BRIEFING_KEY
from jarvis.domain.scene import SceneActor, SceneCommand
from jarvis.domain.scene_purge import ScenePurgeCode, ScenePurgeError
from jarvis.domain.symphonia_assistant import (
    LOCAL_BRAIN_REFUSED, AssistantConnectionStatus, AssistantMode, AssistantModeConfig, UtteranceRequest, WireError,
)
from jarvis.domain.conversation_event_ingest import (
    MAX_CONVERSATION_EVENT_BATCH_BODY_BYTES, decode_conversation_event_batch, encode_append_results,
)
from jarvis.domain.conversation_event_export import EXPORT_MEDIA_TYPE, export_filename
from jarvis.domain.conversation_event_query import (
    CONVERSATIONS_PARAMS, EVENTS_PARAMS, EXPORT_PARAMS, LOOKUP_PARAMS, SESSIONS_PARAMS, TRANSCRIPT_PARAMS,
    check_event_id, conversations_query, encode_event_page, encode_event_response, encode_summary_page, events_query,
    export_query, lookup_query, query_params, sessions_query, transcript_query,
)
from jarvis.domain.conversation_event_search import SEARCH_PARAMS, encode_search_page, search_query
from jarvis.core.conversation_event_query import ConversationEventBusyError
from jarvis.domain.conversation_event_store import ConversationEventStoreError
from jarvis.domain.conversation_transcript import TranscriptTooLargeError
from jarvis.domain.conversation_events import MAX_CONTENT_CHARS, ConversationEventError
from jarvis.domain.brain_context import BrainPresentationContext
from jarvis.domain.v2 import PROTOCOL_VERSION, AddressingDecision, BrainTurnInput, BrainTurnSource, TurnKind, jsonable
from jarvis.domain.work_state import WorkObservationBatch
from jarvis.core.session_manager import DEFAULT_HISTORY_LIMIT as DEFAULT_SESSION_HISTORY_LIMIT
from jarvis.domain.workspace_board import BoardError, BoardErrorCode
from jarvis.ports.workspace_board import BoardStoreError
from jarvis.domain.mcp_plugins import McpErrorCode, McpPlugin, McpPluginError
from jarvis.ports.mcp_plugins import McpPluginStoreError
from jarvis.domain.live_lifecycle import LiveCloseEvidence, LiveLifecycleConflict, LiveLifecycleState
from jarvis.domain.voice_channel import VOICE_CHANNEL_SCHEMA_VERSION
from jarvis.ports.scene import ScenePatchWindow, SceneStoreError, SceneUnavailableError
from jarvis.private_runtime import runtime_reserve
from jarvis.protocol import scene_wire
from jarvis.protocol.capture_routes import CaptureProtocolRoutes
from jarvis.protocol.local_capability_routes import LocalCapabilityProtocolRoutes
from jarvis.protocol.remotion_import_routes import RemotionImportProtocolRoutes
from jarvis.protocol.remotion_player_routes import RemotionPlayerProtocolRoutes
from jarvis.protocol.presentation_render_routes import PresentationRenderProtocolRoutes
from jarvis.protocol.export_routes import ExportProtocolRoutes
from jarvis.protocol.remotion_studio_routes import RemotionStudioProtocolRoutes
from jarvis.protocol.prefab_routes import PrefabProtocolRoutes
from jarvis.protocol.memory_routes import MemoryProtocolRoutes
from jarvis.protocol.maestro_identity_routes import MaestroIdentityProtocolRoutes
from jarvis.protocol.maestro_brain_routes import MaestroBrainProtocolRoutes, SymphoniaBrainRoles
from jarvis.protocol.mission_routes import MissionProtocolRoutes
from jarvis.protocol.work_method_routes import WorkMethodProtocolRoutes
from jarvis.protocol.presentation_studio_playback_routes import PresentationStudioPlaybackRoutes
from jarvis.protocol.presentation_studio_authoring_routes import PresentationStudioAuthoringRoutes
from jarvis.protocol.presentation_studio_rail_routes import PresentationStudioRailRoutes
from jarvis.protocol.presentation_studio_routes import PresentationStudioProtocolRoutes
from jarvis.protocol.presentation_studio_scene_variants_routes import PresentationStudioSceneVariantsRoutes
from jarvis.protocol.presentation_studio_compose_routes import PresentationStudioComposeRoutes
from jarvis.protocol.presentation_studio_template_routes import PresentationStudioTemplateRoutes
from jarvis.protocol.presentation_studio_upgrades_routes import PresentationStudioUpgradesRoutes
from jarvis.protocol.presentation_studio_variants_routes import PresentationStudioVariantsRoutes
from jarvis.protocol.workspace_routes import WorkspaceProtocolRoutes
from jarvis.protocol.upload_routes import UploadProtocolRoutes
from jarvis.core.scene_capture import SceneCaptureError
from jarvis.core.ui_intents import UiIntentRefused
from jarvis.domain.scene_capture import CAPTURE_CANCELLED, MAX_CAPTURE_BYTES, MAX_CAPTURE_REQUEST_BYTES
from jarvis.protocol.strict_json import loads_strict_json
from jarvis.v2_config import validate_loopback_host


#: How often a long Core read checks that its HTTP client is still there.
CLIENT_CHECK_S = 0.25
#: Characters per streamed transcript chunk.
TEXT_CHUNK_CHARS = 64 * 1024
#: Largest `/v1/boards*` body: a full Board edit (1 500-char summary, 3 x 64
#: refs of 256 chars, metadata) stays far below it.
MAX_BOARD_BODY_BYTES = 128 * 1024
#: Largest `/v1/mcp/*` body (ARCH §4.3), checked in the handler.
MAX_MCP_BODY_BYTES = 256 * 1024
#: Largest `/v1/voice/channel/*` body: a report is a few hundred bytes.
MAX_VOICE_CHANNEL_BODY_BYTES = 4 * 1024


def _optional_text(value: object, field: str) -> str | None:
    """Normaliser un champ texte optionnel de la requête.

    Absent, `null` et chaîne vide désignent la même chose : « non fourni ».
    Un type non textuel est en revanche une erreur de l'appelant, pas une
    absence, et doit produire un 400 plutôt qu'un silence.
    """

    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string when present")
    return value.strip() or None


def _presentation_context(value: object) -> BrainPresentationContext | None:
    """Le bloc `presentation_context` d'un tour cerveau (Slice 05, P4), validé.

    Absent ou `null` : aucun contexte, le tour d'avant. Présent : sa forme
    fermée est vérifiée par `BrainPresentationContext.from_payload`, dont le
    `ValueError` devient un 400 — le message nomme le champ fautif, jamais la
    parole qu'il porte.
    """

    if value is None:
        return None
    return BrainPresentationContext.from_payload(value)


def _chat_refusal(status: int, code: str, message: str, **details: str) -> web.Response:
    """Refus stable d'un tour écrit (`docs/chat.md` › *Error codes*) ; `details` : `reason`, `current_conversation_id`."""

    return web.json_response({"error": {"code": code, "message": message, **details}}, status=status)


def _live_enum(enum_type, value: object, field: str):
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string")
    try:
        return enum_type(value)
    except ValueError as exc:
        raise ValueError(f"invalid {field}") from exc


class LocalProtocolServer:
    def __init__(self, core: JarvisCoreApplication, *, host: str, port: int, token: str,
                 installation: Mapping[str, object] | None = None,
                 assistant_status: Callable[[], Mapping[str, object]] | None = None,
                 assistant_mode: AssistantModeConfig | None = None,
                 assistant_welcome: AssistantWelcome | None = None,
                 maestro_brains: "SymphoniaBrainRoles | None" = None,
                 maestro_identity: Any = None) -> None:
        self.core = core
        #: Rôles des cerveaux de Symphonia pour le graphe de Maestro (maestro-brains-v1 Slice 06,
        #: `jarvis/adapters/symphonia_brain_roles.py`) : construit en mode assistant seulement ; sans lui,
        #: `/v1/maestro/brains*` répond `409 maestro_brains_local_mode`.
        self._maestro_brains = maestro_brains
        #: Identité de Maestro (`adapters/symphonia_identity.py`) : mode assistant seulement, sinon `409`.
        self._maestro_identity = maestro_identity
        #: Mode et provenance des racines (`jarvis.data_root.installation_diagnostics`), sans chemin absolu.
        self.installation = dict(installation) if installation is not None else None
        #: Bloc `assistant` de `/v1/health` (docs/symphonia-assistant-mode.md § 8) : lu du backend cerveau en mode
        #: assistant Symphonia (`assistant_status()`, ne lève jamais) ; `{"mode": "local"}` sans lui.
        self._assistant_status = assistant_status
        #: Mode de ce Core, résolu par le composition root avec le résolveur unique (`resolve_assistant_mode`, celui
        #: de `_brain_backend_from_env`). En mode assistant Symphonia, la route Back Brain (agent local) est refusée :
        #: « un seul cerveau répond » tient dans Core, pas seulement par l'absence d'émetteur (client § 3).
        self._assistant_mode = assistant_mode if assistant_mode is not None else AssistantModeConfig()
        #: Accueil de lancement (§ 9.5, Slice 03 maestro-hands-welcome-open-pages) : construit par le composition root
        #: en mode assistant seulement ; sans lui, `/v1/assistant/welcome` répond `409 assistant_welcome_local_mode`.
        self._assistant_welcome = assistant_welcome
        self.host = validate_loopback_host(host)
        self.port = port
        if len(token) < 32:
            raise ValueError("local protocol token must contain at least 32 characters")
        self.token = token
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        #: Levé par `stop()` avant que le runner attende les handlers en vol :
        #: tout long-poll (scène, Conversation Events) et toute lecture longue
        #: (`_unless_client_left`) rendent la main sans attendre leur échéance.
        #: Un seul signal pour les deux fonctionnalités ; recréé par `start()`.
        self._stopping = asyncio.Event()
        #: Requête HTTP du cerveau dont la capture occupe la place (client parti : place rendue au suivant).
        self._capture_client: web.Request | None = None

    def _authorized(self, request: web.Request) -> bool:
        return hmac.compare_digest(request.headers.get("Authorization", ""), f"Bearer {self.token}")

    @web.middleware
    async def _auth(self, request: web.Request, handler):
        if not self._authorized(request):
            return web.json_response({"error": {"code": "unauthorized", "message": "invalid local session credential"}}, status=401)
        if request.headers.get("X-Jarvis-Protocol", str(PROTOCOL_VERSION)) != str(PROTOCOL_VERSION):
            return web.json_response({"error": {"code": "protocol_mismatch", "message": f"supported version is {PROTOCOL_VERSION}"}}, status=426)
        try:
            return await handler(request)
        except BoardError as exc:
            # Before `ValueError`, which it subclasses: a Board refusal keeps
            # its stable code and its own status (404/409/400/5xx).
            return web.json_response({"error": {"code": exc.code.value, "message": str(exc)}}, status=exc.status)
        except BoardStoreError as exc:
            # A damaged Board row: surfaced with its table/key, never repaired.
            # `board_store_unreadable` (damaged row) or `board_store_failed` (SQLite refused).
            return web.json_response({"error": {"code": exc.code, "message": str(exc)}}, status=500)
        except McpPluginError as exc:
            # Before `ValueError`, which it subclasses: stable code and status
            # of `docs/mcp/plugins.md` §8.2. Messages never carry a secret.
            return web.json_response({"error": {"code": exc.code.value, "message": str(exc)}}, status=exc.status)
        except McpPluginStoreError as exc:
            # A damaged plugin row or a refused SQLite call: surfaced, never repaired.
            return web.json_response({"error": {"code": exc.code, "message": str(exc)}}, status=500)
        except KeyError as exc:
            return web.json_response({"error": {"code": "not_found", "message": str(exc)}}, status=404)
        except ValueError as exc:
            return web.json_response({"error": {"code": "invalid_request", "message": str(exc)}}, status=400)
        except LiveLifecycleConflict as exc:
            status = 503 if exc.code == "live_core_not_accepting" else 409
            return web.json_response({"error": {"code": exc.code, "message": exc.code}}, status=status)

    def _app(self) -> web.Application:
        # Largest body of any `/v1` route: a worst-case conversation event batch
        # (aiohttp's 1 MiB default would answer 413). Applies to every route.
        app = web.Application(middlewares=[self._auth], client_max_size=MAX_CONVERSATION_EVENT_BATCH_BODY_BYTES)
        app.add_routes([
            web.get("/v1/health", self.health),
            web.post("/v1/conversations", self.create_conversation),
            web.get("/v1/conversations/{conversation_id}/context", self.context),
            web.post("/v1/conversations/{conversation_id}/turns", self.append_turn),
            web.post("/v1/conversations/{conversation_id}/brain-turns", self.submit_brain_turn),
            web.post("/v1/conversations/{conversation_id}/brain-turns/cancel", self.cancel_brain_turn),
            web.post("/v1/conversations/{conversation_id}/utterances", self.submit_utterance),
            web.get("/v1/conversations/{conversation_id}/speech-context", self.speech_context),
            web.get("/v1/conversations/{conversation_id}/outcomes", self.list_brain_outcomes),
            web.get("/v1/conversations/{conversation_id}/outcomes/{outcome_id}", self.get_brain_outcome),
            web.post("/v1/conversations/{conversation_id}/outcomes/{outcome_id}/select", self.select_brain_outcome),
            web.post("/v1/conversations/{conversation_id}/voice/session", self.bind_voice_session),
            web.post("/v1/conversations/{conversation_id}/voice/session/settle", self.settle_voice_session),
            web.post("/v1/conversations/{conversation_id}/voice/observations", self.submit_voice_observations),
            web.post("/v1/conversations/{conversation_id}/voice/admitted-turns", self.admit_voice_turn),
            web.post("/v1/conversations/{conversation_id}/back-brain/tasks", self.submit_back_brain_task),
            web.get("/v1/conversations/{conversation_id}/back-brain/tasks", self.list_back_brain_tasks),
            web.get("/v1/conversations/{conversation_id}/back-brain/tasks/{job_id}", self.back_brain_task_status),
            web.post("/v1/conversations/{conversation_id}/back-brain/tasks/{job_id}/cancel", self.cancel_back_brain_task),
            web.get("/v1/conversations/{conversation_id}/voice/snapshot", self.voice_snapshot),
            web.post("/v1/conversations/{conversation_id}/voice/speech", self.register_voice_speech),
            web.post("/v1/live/sessions/reserve", self.reserve_live_session),
            web.get("/v1/live/sessions/current", self.live_session_status),
            web.get("/v1/live/sessions/{session_id}", self.live_session_status),
            web.post("/v1/live/sessions/{session_id}/mark-start", self.mark_live_session_start),
            web.post("/v1/live/sessions/{session_id}/bind", self.bind_live_session),
            web.post("/v1/live/sessions/{session_id}/heartbeat", self.heartbeat_live_session),
            web.post("/v1/live/sessions/{session_id}/transition", self.transition_live_session),
            web.post("/v1/live/sessions/{session_id}/usage", self.update_live_session_usage),
            web.post("/v1/live/sessions/{session_id}/claim-reap", self.claim_live_session_reap),
            web.post("/v1/live/sessions/{session_id}/finalize", self.finalize_live_session),
            web.post("/v1/live/sessions/{session_id}/acknowledge-closed", self.acknowledge_live_session_closed),
            web.post("/v1/tools/call", self.call_tool),
            web.post("/v1/ui-intents", self.publish_ui_intent),
            web.get("/v1/ui-intents", self.list_ui_intents),
            web.post("/v1/actions/{action_id}/confirmation", self.confirm_action),
            web.post("/v1/work/observations", self.ingest_work_observations),
            web.get("/v1/work/snapshot", self.work_snapshot),
            web.get("/v1/interaction-mode", self.interaction_mode),
            web.post("/v1/interaction-mode", self.refuse_interaction_mode_request),
            # Canal vocal et état du Chat (jarvis-unified-chat-and-board-drop, Slice 04, `docs/chat.md`).
            web.post("/v1/voice/channel/report", self.voice_channel_report),
            web.post("/v1/voice/channel/disable", self.voice_channel_disable),
            web.get("/v1/chat/state", self.chat_state),
            # Maestro s'ouvre actif (maestro-hands-welcome-open-pages, Slice 03, client § 9.5) : réveil de la Voix à la
            # réouverture (Control Center -> Core -> Voix par la réponse du rapport) et accueil de lancement par le PA.
            web.post("/v1/voice/channel/wake", self.voice_channel_wake),
            web.get("/v1/assistant/welcome", self.assistant_welcome_status),
            web.post("/v1/assistant/welcome", self.request_assistant_welcome),
            # Boards (handoff board-session, Slice 02). `active` before
            # `{board_id}`: aiohttp matches in registration order.
            web.get("/v1/boards", self.list_boards),
            web.post("/v1/boards", self.create_board),
            web.get("/v1/boards/active", self.active_board),
            # Édition produit (jarvis-presentation-edition-v1, Slice 01, `docs/product-edition.md`) :
            # segment fixe avant `{board_id}`, comme `active` (aucun Board ne s'appelle ainsi).
            web.get("/v1/boards/edition", self.product_edition),
            # Connecteurs de l'édition (Slice 05, `docs/product-connectors.md`) : manifeste et états produit.
            web.get("/v1/edition/connectors", self.edition_connectors),
            web.get("/v1/boards/{board_id}", self.get_board),
            web.patch("/v1/boards/{board_id}", self.update_board),
            web.post("/v1/boards/{board_id}/archive", self.archive_board),
            web.post("/v1/boards/switch", self.switch_board),
            # Sessions (handoff board-session, Slice 03). `current` and `new`
            # are fixed segments; no `{session_id}` route exists yet.
            web.get("/v1/sessions/current", self.current_session),
            web.get("/v1/sessions", self.list_sessions),
            web.post("/v1/sessions/new", self.new_session),
            web.post("/v1/sessions/bindings/report", self.report_binding_agent),
            # Plugins MCP distants (generic-mcp-plugin-runtime, Slice 02) : registre
            # et identifiants. `connect`, `refresh`, OAuth et outils : Slices 03-04.
            web.get("/v1/mcp/plugins", self.list_mcp_plugins),
            web.post("/v1/mcp/plugins", self.create_mcp_plugin),
            web.get("/v1/mcp/plugins/{plugin_id}", self.get_mcp_plugin),
            web.patch("/v1/mcp/plugins/{plugin_id}", self.update_mcp_plugin),
            web.delete("/v1/mcp/plugins/{plugin_id}", self.delete_mcp_plugin),
            web.put("/v1/mcp/plugins/{plugin_id}/credential", self.set_mcp_plugin_credential),
            web.post("/v1/mcp/plugins/{plugin_id}/disconnect", self.disconnect_mcp_plugin),
            # Slice 03 : connexion, relecture des outils, retour OAuth relayé par le CC.
            web.post("/v1/mcp/plugins/{plugin_id}/connect", self.connect_mcp_plugin),
            web.post("/v1/mcp/plugins/{plugin_id}/refresh", self.refresh_mcp_plugin),
            web.post("/v1/mcp/oauth/callback", self.complete_mcp_oauth),
            # Slice 04 : catalogue externe et appel, pour la passerelle `jarvis-tools`
            # et la vue fusionnée du Control Center (`docs/mcp/plugins.md` §8.1).
            web.get("/v1/mcp/tools", self.list_mcp_tools),
            web.post("/v1/mcp/tools/call", self.call_mcp_tool),
            web.post("/v1/work/cancel", self.cancel_work),
            web.get("/v1/scene/snapshot", self.scene_snapshot),
            web.get("/v1/scene/patches", self.scene_patches),
            web.post("/v1/scene/commands", self.scene_command),
            # Purge définitive des objets archivés (2026-10-18) : plan + jeton, puis exécution confirmée.
            web.post("/v1/scene/archived/purge-plan", self.scene_purge_plan),
            web.post("/v1/scene/archived/purge", self.scene_purge),
            web.post("/v1/scene/captures", self.scene_capture),
            web.put("/v1/scene/captures/{capture_id}", self.scene_capture_upload),
            web.post("/v1/conversation-events", self.ingest_conversation_events),
            web.get("/v1/conversation-events", self.list_conversation_events),
            web.get("/v1/conversation-events/conversations", self.list_event_conversations),
            web.get("/v1/conversation-events/sessions", self.list_event_sessions),
            web.get("/v1/conversation-events/lookup", self.lookup_conversation_events),
            web.get("/v1/conversation-events/events/{event_id}", self.get_conversation_event),
            web.get("/v1/conversation-events/transcript", self.conversation_transcript),
            web.get("/v1/conversation-events/export", self.export_conversation_events),
            web.get("/v1/conversation-events/search", self.search_conversation_events),
            web.get("/v1/events", self.events),
            # Contexts, captures, Artifacts, transcriptions, activité (session-context-recording,
            # Slice 09) : `jarvis/protocol/capture_routes.py`, refus codés par leur propre garde.
            *CaptureProtocolRoutes(self.core).routes(),
            *WorkspaceProtocolRoutes(self.core).routes(),
            # Téléversements (jarvis-unified-chat-and-board-drop, Slice 07) : `upload_routes.py`, corps lu en flux.
            *UploadProtocolRoutes(getattr(self.core, "uploads", None)).routes(),
            # Mémoire à long terme (jarvis-memory-intelligence-knowledge, Slice 05) : lectures seules, `memory_routes.py`.
            *MemoryProtocolRoutes(self.core).routes(),
            *MaestroBrainProtocolRoutes(self._maestro_brains).routes(),
            *MaestroIdentityProtocolRoutes(self._maestro_identity).routes(),
            # Historique des missions et déclarations de sous-agents (organic-agent-orchestration, Slice 05) :
            # `mission_routes.py`, ingestion stricte du relais du Control Center et lectures.
            *MissionProtocolRoutes(self.core).routes(),
            # Work Methods : catalogue, candidats appris de l'historique, promotion explicite par une personne
            # (organic-agent-orchestration, Slice 12) : `work_method_routes.py`.
            *WorkMethodProtocolRoutes(self.core).routes(),
            # Catalogue des prefabs (jarvis-scene-window-prefab-foundation, Slice 03) : lectures ; les routes
            # à segment fixe des Slices 04/07 s'insèrent avant `{prefab_id}` dans `prefab_routes.py`.
            *PrefabProtocolRoutes(self.core).routes(),
            # Capacités locales installables (jarvis-remotion-presentation-integration, Slice 04) : `local_capability_routes.py`.
            *LocalCapabilityProtocolRoutes(self.core).routes(),
            # Lecture d'une scène Remotion (jarvis-remotion-presentation-integration, Slice 10) : `remotion_player_routes.py`.
            *RemotionPlayerProtocolRoutes(self.core).routes(),
            # Import d'un modele Remotion amont (Slice 18) : `remotion_import_routes.py`, explicite, jamais un outil d'agent.
            *RemotionImportProtocolRoutes(self.core).routes(),
            # Studio Remotion optionnel (Slice 11) : `remotion_studio_routes.py`, préfixe frère `/v1/local-capabilities/remotion/studio`.
            *RemotionStudioProtocolRoutes(self.core).routes(),
            # Rendu / export d'une présentation gelée (Slice 16) : `presentation_render_routes.py`, préfixe frère `.../remotion/render`.
            *PresentationRenderProtocolRoutes(self.core).routes(),
            # Export explicite d'un fichier final vers Documents\Jarvis (presentation-edition-v1 Slice 03) : `export_routes.py`.
            *ExportProtocolRoutes(self.core).routes(),
            # Presentations du Studio (jarvis-interactive-presentation-studio, Slice 02) : `presentation_studio_routes.py`.
            *PresentationStudioProtocolRoutes(self.core).routes(),
            # Graphe des variantes (Slice 16) : `presentation_studio_variants_routes.py`.
            *PresentationStudioVariantsRoutes(self.core).routes(),
            # Rail des presentations (masquer, archiver, renommer, etat de travail, demandes d'ecran) : `presentation_studio_rail_routes.py`.
            *PresentationStudioRailRoutes(self.core).routes(),
            # Comparaison et composition de variantes (Slice 19) : `presentation_studio_compose_routes.py`.
            *PresentationStudioComposeRoutes(self.core).routes(),
            # Variantes locales d'une scene (Slice 17) : `presentation_studio_scene_variants_routes.py`.
            *PresentationStudioSceneVariantsRoutes(self.core).routes(),
            # Modeles reutilisables (Slice 20) : `presentation_studio_template_routes.py`.
            *PresentationStudioTemplateRoutes(self.core).routes(),
            # Nouvelle version d'un prefab epingle, essai en variante (Remotion Slice 19) : `presentation_studio_upgrades_routes.py`.
            *PresentationStudioUpgradesRoutes(self.core).routes(),
            # Planificateur d'ecriture (Slice 11): `presentation_studio_authoring_routes.py`, verifier / assembler un brouillon.
            *PresentationStudioAuthoringRoutes(self.core).routes(),
            # Lecture d'une Presentation (Slice 12) : `presentation_studio_playback_routes.py`, etat en memoire de Core.
            *PresentationStudioPlaybackRoutes(self.core).routes(),
        ])
        return app

    async def start(self) -> None:
        # Nouvel événement plutôt que `clear()` : un `asyncio.Event` déjà
        # attendu reste lié à sa boucle, un redémarrage sur une autre boucle
        # lèverait `RuntimeError`.
        self._stopping = asyncio.Event()
        #: Requête HTTP du cerveau dont la capture occupe la place (client parti : place rendue au suivant).
        self._capture_client: web.Request | None = None
        self._runner = web.AppRunner(self._app(), access_log=None)
        await self._runner.setup()
        self._site = web.TCPSite(self._runner, self.host, self.port)
        try:
            await self._site.start()
        except OSError as exc:
            await self.stop()
            raise RuntimeError(f"Jarvis Core cannot bind {self.host}:{self.port}: {exc}") from exc

    async def stop(self) -> None:
        self._stopping.set()
        # Une capture en attente rend la main tout de suite (`capture_cancelled`).
        self.core.scene_captures.close()
        site, self._site = self._site, None
        runner, self._runner = self._runner, None
        if site is not None:
            await site.stop()
        if runner is not None:
            await runner.cleanup()

    async def health(self, request: web.Request) -> web.Response:
        store = self.core.conversation_events
        status, detail = self.core.health.status, self.core.health.detail
        # Runtimes privés du paquet cassés (docs/windows-packaging.md) : Core sert (`ready`), mais jamais `ok` sans réserve.
        reserve = runtime_reserve((self.installation or {}).get("runtimes"))
        if reserve is not None and status == "ok":
            status, detail = "degraded", reserve
        return web.json_response({"protocol_version": PROTOCOL_VERSION, "ready": self.core.health.ready, "status": status, "detail": detail,
                                  # `scene` : disponibilité de la scène constellation (Slice 03). Elle ne
                                  # change pas `ready` : une scène refusée n'empêche pas Core de servir.
                                  "scene": scene_wire.availability_block(self.core.scene.availability, self.core.scene.capacity),
                                  # Loss visibility (Slice 04): Core emitter + ingestion counters, store read health.
                                  "conversation_events": {
                                      "emitter": asdict(self.core.conversation_event_emitter.counters),
                                      "store": {"unreadable_rows": store.unreadable_rows,
                                                "diagnostic_failures": store.diagnostic_failures},
                                      "query_failures": self.core.conversation_event_queries.failures},
                                  # Mode assistant (Slice 02 jarvis-symphonia-pa-integration) : relayé tel quel par
                                  # `/api/status` et `launcher.json`. Il ne change pas `ready` : Core sert même dégradé.
                                  "assistant": (dict(self._assistant_status()) if self._assistant_status is not None
                                                else AssistantConnectionStatus(AssistantMode.LOCAL).to_payload()),
                                  # Produit installé ou checkout, provenance des racines (Slice 02 presentation-edition).
                                  **({"installation": self.installation} if self.installation is not None else {})})

    async def create_conversation(self, request: web.Request) -> web.Response:
        body = await request.json() if request.can_read_body else {}
        conversation = await self.core.conversations.create(device_id=str(body.get("device_id") or "windows-desktop"))
        return web.json_response(jsonable(conversation), status=201)

    async def context(self, request: web.Request) -> web.Response:
        conversation_id = request.match_info["conversation_id"]
        context = await self.core.voice_ledger.context(conversation_id)
        if context is None:
            context = await self.core.conversations.rehydration_context(conversation_id)
        # Briefing permanent de Speech (maestro-brains-v1, Slice 03) : une séance vocale neuve démarre en le sachant.
        briefing = getattr(self.core, "speech_briefing", None)
        text = briefing() if callable(briefing) else None
        if text:
            context = {**context, CONTEXT_BRIEFING_KEY: text}
        return web.json_response(context)

    def _voice_unavailable(self) -> web.Response | None:
        if not self.core.health.ready:
            return web.json_response({"error": {"code": "core_stopping", "message": "Core is not accepting voice observations"}}, status=503)
        return None

    @staticmethod
    async def _voice_body(request: web.Request, keys: set[str]) -> dict:
        raw = await request.read()
        if len(raw) > 1_048_576:
            raise ValueError("canonical voice request exceeds byte bound")
        body = loads_strict_json(raw, invalid_message="invalid canonical voice JSON")
        if not isinstance(body, dict) or set(body) != keys:
            raise ValueError("invalid canonical voice request fields")
        return body

    async def bind_voice_session(self, request: web.Request) -> web.Response:
        unavailable = self._voice_unavailable()
        if unavailable is not None:
            return unavailable
        body = await self._voice_body(request, {"session_id"})
        return web.json_response(await self.core.voice_ledger.bind_session(request.match_info["conversation_id"], body["session_id"]))

    async def settle_voice_session(self, request: web.Request) -> web.Response:
        unavailable = self._voice_unavailable()
        if unavailable is not None:
            return unavailable
        await self._voice_body(request, set())
        return web.json_response(await self.core.voice_ledger.settle_unconfirmed_close(request.match_info["conversation_id"]))

    async def submit_voice_observations(self, request: web.Request) -> web.Response:
        unavailable = self._voice_unavailable()
        if unavailable is not None:
            return unavailable
        body = await self._voice_body(request, {"session_id", "events"})
        return web.json_response(await self.core.voice_ledger.ingest(request.match_info["conversation_id"], body["session_id"], body["events"]))

    async def voice_snapshot(self, request: web.Request) -> web.Response:
        return web.json_response(await self.core.voice_ledger.snapshot(request.match_info["conversation_id"]))

    async def _back_brain_body(self, request):
        from jarvis.domain.back_brain import decode_request
        if request.query:
            raise ValueError("unexpected query")
        raw = bytearray()
        async for chunk in request.content.iter_chunked(4096):
            raw.extend(chunk)
            if len(raw) > 16384:
                raise ValueError("back brain request exceeds byte bound")
        return decode_request(bytes(raw))

    async def submit_back_brain_task(self, request):
        from jarvis.domain.back_brain import BackBrainSubmitRequest
        if self._assistant_mode.is_symphonia:
            return self._back_brain_refused_in_assistant_mode(request)
        if not self.core.health.ready:
            return web.json_response({"error": {"code": "core_unavailable"}}, status=503)
        value = BackBrainSubmitRequest.from_payload(await self._back_brain_body(request))
        if value.conversation_id != request.match_info["conversation_id"]:
            raise ValueError("conversation identity mismatch")
        result = await self.core.back_brain.submit(value)
        return web.json_response(result.to_payload())

    def _back_brain_refused_in_assistant_mode(self, request) -> web.Response:
        """Mode assistant Symphonia : aucune tâche Back Brain (Claude/Codex local) n'est créée, rien n'est lu du corps.

        Lister, lire et annuler restent permis (lecture, ou arrêt d'un travail d'avant le mode) : seule la création
        ferait répondre un cerveau local. Refus journalisé (`core.back_brain.assistant_mode_refused`, `warning`).
        """

        conversation_id = request.match_info["conversation_id"]
        diagnostics = getattr(self.core, "_diagnostics", None)
        if diagnostics is not None:
            diagnostics.emit("core.back_brain.assistant_mode_refused",
                             "Tâche Back Brain refusée : en mode assistant Symphonia, seul le PA répond",
                             level="warning", data={"code": LOCAL_BRAIN_REFUSED, "conversation_id": conversation_id})
        message = (f"Mode assistant Symphonia : seul l'Assistant personnel de Symphonia "
                   f"({self._assistant_mode.symphonia_origin}) répond ; aucune tâche Back Brain locale n'est créée.")
        return web.json_response({"error": {"code": LOCAL_BRAIN_REFUSED, "message": message}}, status=409)

    async def list_back_brain_tasks(self, request):
        if set(request.query) - {"limit"} or len(request.query.getall("limit", [])) > 1:
            raise ValueError("unexpected list query")
        raw = request.query.get("limit", "32")
        if not raw.isascii() or not raw.isdigit():
            raise ValueError("invalid list limit")
        return web.json_response(await self.core.back_brain.list(request.match_info["conversation_id"], limit=int(raw)))

    async def back_brain_task_status(self, request):
        if request.query:
            raise ValueError("unexpected status query")
        return web.json_response(await self.core.back_brain.status(request.match_info["conversation_id"], request.match_info["job_id"]))

    async def cancel_back_brain_task(self, request):
        value = await self._back_brain_body(request)
        if set(value) != {"schema_version"} or type(value["schema_version"]) is not int or value["schema_version"] != 1:
            raise ValueError("invalid cancel request")
        return web.json_response(await self.core.back_brain.cancel(request.match_info["conversation_id"], request.match_info["job_id"]))

    async def admit_voice_turn(self, request: web.Request) -> web.Response:
        from jarvis.domain.voice_admission import MAX_ADMISSION_JSON_BYTES, decode_voice_admission
        unavailable = self._voice_unavailable()
        if unavailable is not None:
            return unavailable
        if request.query:
            raise ValueError("unexpected voice admission query")
        raw = bytearray()
        async for chunk in request.content.iter_chunked(8192):
            raw.extend(chunk)
            if len(raw) > MAX_ADMISSION_JSON_BYTES:
                raise ValueError("voice admission request exceeds byte bounds")
        admission = decode_voice_admission(bytes(raw))
        if admission.conversation_id != request.match_info["conversation_id"]:
            raise ValueError("voice admission conversation differs from route")
        result = await self.core.voice_admission.admit_voice_turn(admission)
        return web.json_response(result.to_payload())

    async def speech_context(self, request: web.Request) -> web.Response:
        if request.query:
            raise ValueError("unexpected speech context query")
        return web.json_response(await self.core.brain.speech_context(request.match_info["conversation_id"]))

    async def list_brain_outcomes(self, request: web.Request) -> web.Response:
        if set(request.query) - {"limit"} or len(request.query.getall("limit", [])) > 1:
            raise ValueError("invalid outcome query")
        value = request.query.get("limit", "32")
        if not value.isascii() or not value.isdecimal() or len(value) > 3:
            raise ValueError("invalid outcome limit")
        return web.json_response(await self.core.outcomes.list(request.match_info["conversation_id"], limit=int(value)))

    async def get_brain_outcome(self, request: web.Request) -> web.Response:
        if request.query:
            raise ValueError("unexpected outcome query")
        outcome = await self.core.outcomes.get(request.match_info["conversation_id"], request.match_info["outcome_id"])
        return web.json_response(outcome.to_payload())

    async def select_brain_outcome(self, request: web.Request) -> web.Response:
        unavailable = self._voice_unavailable()
        if unavailable is not None:
            return unavailable
        if request.query:
            raise ValueError("unexpected selection query")
        body = await self._voice_body(request, {"selection_id"})
        return web.json_response(await self.core.brain.select_outcome(
            request.match_info["conversation_id"], request.match_info["outcome_id"], body["selection_id"]))

    async def register_voice_speech(self, request: web.Request) -> web.Response:
        unavailable = self._voice_unavailable()
        if unavailable is not None:
            return unavailable
        body = await self._voice_body(request, {"correlation", "intended_text"})
        return web.json_response(await self.core.voice_ledger.register_speech(request.match_info["conversation_id"], body["correlation"], body["intended_text"]))

    @staticmethod
    def _live_response(record) -> web.Response:
        return web.json_response({"record": record.to_payload() if record is not None else None})

    async def reserve_live_session(self, request: web.Request) -> web.Response:
        unavailable = self._voice_unavailable()
        if unavailable is not None:
            return unavailable
        body = await self._voice_body(request, {
            "session_id", "owner_incarnation_id",
        })
        record = await self.core.live_lifecycle.reserve(
            body["session_id"], body["owner_incarnation_id"],
        )
        return self._live_response(record)

    async def live_session_status(self, request: web.Request) -> web.Response:
        if request.query:
            raise ValueError("unexpected Live status query")
        return self._live_response(await self.core.live_lifecycle.status(
            request.match_info.get("session_id")
        ))

    async def bind_live_session(self, request: web.Request) -> web.Response:
        body = await self._voice_body(request, {
            "owner_incarnation_id", "owner_epoch", "expected_revision",
            "provider_session_id",
        })
        return self._live_response(await self.core.live_lifecycle.bind(
            request.match_info["session_id"], body["owner_incarnation_id"],
            body["owner_epoch"], body["expected_revision"], body["provider_session_id"],
        ))

    async def mark_live_session_start(self, request: web.Request) -> web.Response:
        unavailable = self._voice_unavailable()
        if unavailable is not None:
            return unavailable
        body = await self._voice_body(request, {
            "owner_incarnation_id", "owner_epoch", "expected_revision",
        })
        return self._live_response(await self.core.live_lifecycle.mark_start(
            request.match_info["session_id"], body["owner_incarnation_id"],
            body["owner_epoch"], body["expected_revision"],
        ))

    async def heartbeat_live_session(self, request: web.Request) -> web.Response:
        body = await self._voice_body(request, {
            "owner_incarnation_id", "owner_epoch", "expected_revision",
        })
        return self._live_response(await self.core.live_lifecycle.heartbeat(
            request.match_info["session_id"], body["owner_incarnation_id"],
            body["owner_epoch"], body["expected_revision"],
        ))

    async def transition_live_session(self, request: web.Request) -> web.Response:
        body = await self._voice_body(request, {
            "owner_incarnation_id", "owner_epoch", "expected_revision", "target", "close_reason",
        })
        return self._live_response(await self.core.live_lifecycle.transition(
            request.match_info["session_id"], body["owner_incarnation_id"],
            body["owner_epoch"], body["expected_revision"],
            _live_enum(LiveLifecycleState, body["target"], "target"),
            body["close_reason"],
        ))

    async def update_live_session_usage(self, request: web.Request) -> web.Response:
        body = await self._voice_body(request, {
            "owner_incarnation_id", "owner_epoch", "expected_revision",
            "active_seconds", "provider_usage_seconds", "provider_usage_final",
        })
        return self._live_response(await self.core.live_lifecycle.usage(
            request.match_info["session_id"], body["owner_incarnation_id"],
            body["owner_epoch"], body["expected_revision"], body["active_seconds"],
            body["provider_usage_seconds"], body["provider_usage_final"],
        ))

    async def claim_live_session_reap(self, request: web.Request) -> web.Response:
        body = await self._voice_body(request, {
            "reaper_incarnation_id", "expected_revision",
        })
        return self._live_response(await self.core.live_lifecycle.claim_reap(
            request.match_info["session_id"], body["reaper_incarnation_id"],
            body["expected_revision"],
        ))

    async def finalize_live_session(self, request: web.Request) -> web.Response:
        body = await self._voice_body(request, {
            "owner_incarnation_id", "owner_epoch", "expected_revision",
            "provider_session_id", "active_seconds", "provider_usage_seconds",
            "close_reason", "close_evidence",
        })
        evidence = _live_enum(LiveCloseEvidence, body["close_evidence"], "close_evidence")
        if evidence is LiveCloseEvidence.OPERATOR_ACKNOWLEDGED:
            # Seul le constat explicite de l'utilisateur (route ci-dessous) la pose.
            raise ValueError("operator acknowledgement has its own route")
        if evidence is LiveCloseEvidence.OWNER_PROCESS_EXITED:
            # Constat de Core seul (son reaper), jamais une affirmation d'un client.
            raise ValueError("owner process exit is observed by Core only")
        return self._live_response(await self.core.live_lifecycle.finalize(
            request.match_info["session_id"], body["owner_incarnation_id"],
            body["owner_epoch"], body["expected_revision"], body["provider_session_id"],
            body["active_seconds"], body["provider_usage_seconds"],
            body["close_reason"], evidence,
        ))

    async def acknowledge_live_session_closed(self, request: web.Request) -> web.Response:
        """L'utilisateur constate qu'une clôture jamais confirmée est terminée (Control Center)."""
        await self._voice_body(request, set())
        return self._live_response(await self.core.live_reaper.acknowledge_closed(
            request.match_info["session_id"],
        ))

    async def append_turn(self, request: web.Request) -> web.Response:
        body = await request.json()
        kind = TurnKind(str(body.get("kind", "user")))
        content = body.get("content")
        correlation_id = str(body.get("correlation_id") or "").strip()
        if not isinstance(content, str) or not correlation_id:
            raise ValueError("content and correlation_id are required")
        if kind == TurnKind.ASSISTANT and await self.core.voice_ledger.has_ledger(request.match_info["conversation_id"]):
            raise ValueError("canonical assistant history requires confirmed voice observations")
        turn = await self.core.conversations.append_turn(request.match_info["conversation_id"], kind, content, correlation_id=correlation_id, reference_id=body.get("reference_id"), metadata=body.get("metadata") or {})
        # Legacy voice ingress (`VoiceArchitecture.LEGACY`): the durable user
        # turn is the accepted transcript. Same single producer as admission.
        self.core.voice_admission.record_user_turn_accepted(turn)
        return web.json_response(jsonable(turn), status=201)

    async def submit_brain_turn(self, request: web.Request) -> web.Response:
        """Ingress autoritaire d'un tour utilisateur complet (spec section 4).

        Voie unique
        -----------
        Ce handler ne persiste rien lui-même : il délègue à
        `BrainOrchestrator.submit()`, seul propriétaire du triptyque
        « déduplication → persistance → dépêche cerveau ». `POST .../turns`
        reste le chemin des tours ordinaires ; un tour routé vers le cerveau ne
        doit jamais emprunter les deux, sinon il serait écrit deux fois.

        Réponse immédiate
        -----------------
        L'accusé est rendu sans attendre le modèle fort : `submit()` publie
        `brain.turn.accepted` puis lance le backend dans une tâche possédée par
        Core. Les suites du tour (`brain.speech.requested`, `brain.work.*`)
        arrivent par le flux `/v1/events` déjà existant (Décision 05).

        Idempotence et fenêtre de crash
        -------------------------------
        `correlation_id` est la clé de déduplication obligatoire ;
        `provider_item_id` n'est qu'une clé secondaire, absente des surfaces qui
        n'en produisent pas (Décision 24). Un rejeu portant la même corrélation
        rend l'accusé d'origine avec `duplicate=true` et ne redéclenche aucun
        travail. Cette déduplication est **en mémoire** : elle ne survit pas à un
        redémarrage de Core (Décision 29). Si Core redémarre entre la
        persistance d'un tour et le rejeu de ce tour par la surface, le tour
        sera persisté et dépêché une seconde fois. Cette fenêtre est assumée et
        documentée, pas colmatée : aucune garantie transactionnelle n'est
        promise ici. La corriger supposerait une déduplication persistée, qui
        relève d'une décision d'architecture et non de ce endpoint.

        Codes de statut
        ---------------
        - 202 : tour accepté et dépêché ;
        - 200 : rejeu reconnu comme doublon, rien de nouveau n'a été écrit ;
        - 400 : corps invalide (JSON illisible, `content`/`correlation_id`
          manquants, champ optionnel mal typé, `source` ou `addressing`
          inconnue, `addressing="ambient"`) ;
        - 401 / 426 : authentification ou version de protocole (middleware) ;
        - 404 : conversation inconnue ;
        - 409 (`source=text` seulement, `docs/chat.md`) : `chat_conversation_not_foreground`,
          `chat_input_locked` (`reason`), `chat_request_conflict` ; 400 `chat_text_too_long` ;
        - 503 : Core en cours d'arrêt, aucun nouveau tour n'est accepté.

        Tour écrit (`source=text`) : gardes dans l'ordre de `docs/chat.md` (validation,
        rejeu, binding courant, verrou vocal synchrone) avant `submit`. Les autres
        sources gardent exactement le chemin d'avant.
        """

        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError("brain turn body must be a JSON object")
        content = body.get("content")
        if not isinstance(content, str) or not content.strip():
            raise ValueError("content is required")
        correlation_id = _optional_text(body.get("correlation_id"), "correlation_id")
        if not correlation_id:
            raise ValueError("correlation_id is required")
        source = _optional_text(body.get("source"), "source") or BrainTurnSource.REALTIME.value
        # Décision 44 : la surface dit ce qu'elle a cru du tour. Absent, le tour
        # vaut `addressed` — c'est le cas de toutes les surfaces existantes.
        # `ambient` est refusé par le domaine, donc rendu 400 ici : un tour non
        # adressé n'entre pas dans le cerveau par ce chemin ni par un autre.
        addressing = _optional_text(body.get("addressing"), "addressing") or AddressingDecision.ADDRESSED.value
        text_turn = source == BrainTurnSource.TEXT.value
        # Étape 1 (tour écrit) : bornes du texte et des pièces jointes, avant toute lecture d'état.
        if text_turn and len(content) > MAX_CONTENT_CHARS:
            return _chat_refusal(400, "chat_text_too_long", f"content exceeds {MAX_CONTENT_CHARS} characters")
        attachments = body.get("attachments")
        if attachments is not None and not isinstance(attachments, list):
            raise ValueError("attachments must be a list of Artifact ids")
        attachments = tuple(attachments or ())
        if attachments and not text_turn:
            raise ValueError("attachments are accepted on text turns only")
        if attachments:
            uploads = getattr(self.core, "uploads", None)
            limit = uploads.bounds.max_attachments if uploads is not None else 0
            if len(attachments) > limit:
                return _chat_refusal(400, "too_many_attachments", f"a message carries at most {limit} attachments")
        turn = BrainTurnInput(
            conversation_id=request.match_info["conversation_id"],
            text=content,
            correlation_id=correlation_id,
            source=BrainTurnSource(source),
            addressing=AddressingDecision(addressing),
            provider_item_id=_optional_text(body.get("provider_item_id"), "provider_item_id"),
            interrupted_speech_id=_optional_text(body.get("interrupted_speech_id"), "interrupted_speech_id"),
            # Slice 05 (P4) : la projection d'un tour adressé en PRESENTATION.
            # Absente ou nulle : le tour d'avant. Hors forme : `ValueError`,
            # donc 400 — jamais transmise à moitié à un modèle.
            presentation_context=_presentation_context(body.get("presentation_context")),
            # Ids d'Artifact distincts (`_check_attachments` : forme, doublon -> 400) ; existence, nature,
            # Session et état vérifiés par `_text_turn_guards` (étape 5).
            attachments=attachments,
        )
        if text_turn:
            refused, replay = await self._text_turn_guards(turn, body)
            if refused is not None:
                return refused
            # Étape 4 (linéarisation de la course « envoi / réveil vocal ») : lecture
            # synchrone du verrou, **aucun `await`** d'ici à `submit`. Un rejeu ne la
            # passe pas : un renvoi après une bascule vocale reste un 200 doublon.
            reason = None if replay else self.core.voice_channel.write_gate()
            if reason is not None:
                return _chat_refusal(409, "chat_input_locked", "the voice channel holds the conversation",
                                     reason=reason)
        try:
            acceptance = await self.core.brain.submit(turn)
        except ValueError as exc:
            # Même `client_request_id`, autre texte, après un redémarrage (le rejeu
            # mémoire n'existe plus) : `persist_turn` refuse l'identité.
            if text_turn and "admission identity conflicts" in str(exc):
                return _chat_refusal(409, "chat_request_conflict", "this client_request_id was sent with another content")
            raise
        except RuntimeError as exc:
            # `submit()` refuse tout nouveau tour pendant l'arrêt de Core. Ce
            # n'est pas une erreur de l'appelant : la surface peut réessayer sur
            # une instance vivante, avec la même corrélation.
            return web.json_response({"error": {"code": "core_stopping", "message": str(exc)}}, status=503)
        if text_turn and acceptance.duplicate:
            # Deux envois concurrents, même `client_request_id`, textes différents : le
            # second a passé le rejeu avant que le premier soit durable, et le doublon
            # mémoire de `submit` ne compare pas le texte. Le tour durable tranche.
            record = await self.core.brain.admitted_turn(turn.conversation_id, turn.correlation_id)
            if record is None or record.content != turn.text:
                return _chat_refusal(409, "chat_request_conflict", "this client_request_id was sent with another content")
        source = await self.core.outcomes.source(turn.conversation_id, acceptance.correlation_id)
        payload = {**jsonable(acceptance), **await self.core.brain.speech_context(turn.conversation_id),
                   "source": source.to_payload() if source else None}
        return web.json_response(payload, status=200 if acceptance.duplicate else 202)

    async def submit_utterance(self, request: web.Request) -> web.Response:
        """Un tour de parole fini de la personne, tel quel, pour Symphonia (maestro-fluid-conversation, Slice 12, G2).

        Corps : `UtteranceRequest` (`utterance_id`, `text`, `started_at`, `ended_at`, `end_reason`). Core ne l'interprète
        pas : il le met dans la boîte d'envoi du mode assistant (`UtteranceOutbox`, bornée, ordonnée, renvoyée avec le même
        id tant que Symphonia n'a pas accusé) et répond tout de suite.

        - 202 : mis en file (`status: queued`) ou rejeu reconnu (`status: replayed`) ;
        - 400 : corps invalide ; 413 : texte au-delà de 32 768 octets ;
        - 404 `utterances_unavailable` : ce Core n'est pas en mode assistant Symphonia ;
        - 503 : Core en cours d'arrêt (la voix peut réessayer avec le même id).
        """

        body = await request.json()
        try:
            utterance = UtteranceRequest.from_payload(body)
        except WireError as exc:
            status = 413 if exc.code == "utterance_too_long" else 400
            return web.json_response({"error": {"code": exc.code, "message": str(exc)}}, status=status)
        submit = getattr(self.core.brain.backend, "submit_utterance", None)
        if not callable(submit):
            return web.json_response({"error": {"code": "utterances_unavailable",
                                                "message": "this Core has no Symphonia assistant"}}, status=404)
        try:
            payload = submit(utterance)
        except RuntimeError as exc:
            return web.json_response({"error": {"code": "core_stopping", "message": str(exc)}}, status=503)
        return web.json_response(payload, status=202)

    async def _text_turn_guards(self, turn: BrainTurnInput, body: dict) -> tuple[web.Response | None, bool]:
        """Étapes 1 à 3 de `docs/chat.md` › *Core: same `brain-turns` route* pour un tour écrit.

        Rend `(refus, rejeu)` : un refus stable, ou `rejeu=True` quand le tour durable
        de cette corrélation existe déjà (les gardes suivantes ne s'appliquent pas,
        `submit` rendra le doublon). Aucun message ne cite le texte du tour.
        """

        # 1. Validation : faite par `submit_brain_turn` avant de construire le tour (texte, nombre et
        # forme des pièces jointes).
        # 2. Rejeu d'abord : même identité durable que `persist_turn`.
        record = await self.core.brain.admitted_turn(turn.conversation_id, turn.correlation_id)
        if record is not None:
            if (record.content != turn.text or record.metadata.get("source") != turn.source.value
                    or record.metadata.get("attachments") != (list(turn.attachments) or None)):
                return _chat_refusal(409, "chat_request_conflict",
                                     "this client_request_id was sent with another content"), False
            return None, True
        # 3. Le tour vise la conversation du binding courant, celle de Voice.
        unavailable = self._sessions_unavailable()
        if unavailable is not None:
            return unavailable, False
        view = await self.core.sessions.current()
        current = view.binding.conversation_id
        if current != turn.conversation_id:
            return _chat_refusal(409, "chat_conversation_not_foreground",
                                 "the conversation is not the one of the current Session binding",
                                 current_conversation_id=current), False
        # 5. Pièces jointes (Slice 07) : vérifiées **avant** l'étape 4, qui doit rester la dernière lecture
        # avant `submit` sans `await` entre les deux (`docs/chat.md` : point de linéarisation).
        if turn.attachments:
            uploads = getattr(self.core, "uploads", None)
            if uploads is None:
                return _chat_refusal(503, "core_unavailable", "attachments are not wired in this Core"), False
            refusal = await uploads.attachment_refusal(turn.attachments, view.session.jarvis_session_id,
                                                     view.binding.board_id)
            if refusal is not None:
                return _chat_refusal(refusal.status, refusal.code, refusal.message), False
        return None, False

    async def cancel_brain_turn(self, request: web.Request) -> web.Response:
        """Abandonner la réponse d'un tour en vol (barge-in pendant la réflexion).

        La corrélation voyage dans le corps, pas dans le chemin : elle contient
        des deux-points (`realtime:{conversation}:{item}`) et n'a pas à être
        échappée deux fois pour traverser une URL.

        Ne tue rien de ce que le tour a lancé : voir
        `BrainOrchestrator.cancel_turn()`. Rend toujours 200, avec
        `cancelled=false` quand plus rien ne tournait — la surface interrompt
        souvent au moment exact où le tour se termine, et cette course n'est pas
        une erreur.
        """

        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError("cancel body must be a JSON object")
        correlation_id = _optional_text(body.get("correlation_id"), "correlation_id")
        if not correlation_id:
            raise ValueError("correlation_id is required")
        result = await self.core.brain.cancel_turn(request.match_info["conversation_id"], correlation_id)
        return web.json_response(result)

    async def publish_ui_intent(self, request: web.Request) -> web.Response:
        """`POST /v1/ui-intents` `{schema_version, intent, conversation_id?, correlation_id?}` (Tool Brain, Slice 4).

        Jarvis déclare ce qu'il veut montrer (`UiIntentDraft`), jamais une commande d'écran. Rattachée au tour
        en vol (`BrainOrchestrator.publish_ui_intent`) : 200 `{accepted: true, intent_id, ...}`, 409
        `no_turn_in_flight` / `too_many_intents` (refus attribués, pas des erreurs de transport), 400 forme.
        """

        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError("ui intent body must be a JSON object")
        unknown = sorted(str(key)[:40] for key in set(body) - {"schema_version", "intent", "conversation_id", "correlation_id"})
        if unknown:
            raise ValueError(f"unknown fields: {unknown[:5]}")
        try:
            result = self.core.brain.publish_ui_intent(
                body.get("intent"), conversation_id=_optional_text(body.get("conversation_id"), "conversation_id"),
                correlation_id=_optional_text(body.get("correlation_id"), "correlation_id"))
        except UiIntentRefused as refusal:
            return web.json_response({"accepted": False, "code": refusal.code, "message": str(refusal)}, status=409)
        return web.json_response(result)

    async def list_ui_intents(self, request: web.Request) -> web.Response:
        """`GET /v1/ui-intents?conversation_id=&correlation_id=` : intentions retenues (lecture du Tool Brain)."""

        unknown = set(request.query) - {"conversation_id", "correlation_id"}
        conversation_id = request.query.get("conversation_id")
        if unknown or not conversation_id:
            raise ValueError("conversation_id is required; no other query parameter is accepted")
        return web.json_response({"intents": self.core.brain.list_ui_intents(
            conversation_id, correlation_id=request.query.get("correlation_id"))})

    async def call_tool(self, request: web.Request) -> web.Response:
        body = await request.json()
        name = str(body.get("name") or "").strip()
        arguments = body.get("arguments") or {}
        if not name or not isinstance(arguments, dict):
            raise ValueError("tool name and object arguments are required")
        result = await self.core.tools.call(name, arguments, conversation_id=body.get("conversation_id"))
        return web.json_response(result)

    async def confirm_action(self, request: web.Request) -> web.Response:
        body = await request.json()
        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("confirmation text is required")
        return web.json_response(await self.core.tools.resolve_confirmation(request.match_info["action_id"], text))

    async def ingest_work_observations(self, request: web.Request) -> web.Response:
        """Ingress des observateurs de travail d'un autre processus (handoff work-state, tâche 11).

        Corps : `WorkObservationBatch` (`source`, `producer_id`, 0 à 64
        `observations` ; un lot vide revendique seulement la source pour ce
        producteur, Slice 10). Strict : un champ inconnu, à l'enveloppe comme dans
        une observation, rend 400 et rien n'est appliqué — une trace brute de
        fournisseur n'entre pas dans Core. Une observation valide mais périmée,
        en double ou contredisant une fin n'est pas une erreur : elle est
        comptée dans `outcomes` et ignorée.

        Réponse 200 : `store_id` (change à chaque démarrage de Core : le
        producteur renvoie alors son état complet), `revision`, `outcomes`,
        `interrupted` (éléments d'une instance précédente du producteur).
        """

        body = await request.json()
        try:
            batch = WorkObservationBatch.from_payload(body)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid work observation batch: {exc}") from exc
        result = await self.core.work_state.ingest(batch)
        return web.json_response(result.to_payload())

    async def ingest_conversation_events(self, request: web.Request) -> web.Response:
        """Ingress des Conversation Events produits hors de Core (voix, Control Center).

        Corps : `{"schema_version": 1, "events": [1..32 événements encodés]}`
        (`conversation_event_ingest.encode_conversation_event_batch`). Strict :
        un événement invalide, un champ interdit ou un événement réservé à Core
        (`user.*`, `brain.*`, producteur `core.*`) rend 400 et rien n'est écrit ;
        le message nomme l'index et la règle, jamais la valeur.

        Réponse 200 : `{"schema_version": 1, "results": [{"event_id",
        "sequence", "status"}]}` dans l'ordre du lot, `status` parmi `appended`,
        `duplicate`, `conflict` (le premier exemplaire est gardé). 503
        `conversation_events_unavailable` : stockage en échec, rien n'est
        acquitté, rejouer le même lot est sûr.
        """

        body = await request.json()
        try:
            events = decode_conversation_event_batch(body)
        except ConversationEventError as exc:
            count = len(body["events"]) if isinstance(body, dict) and isinstance(body.get("events"), list) else None
            self.core.conversation_event_emitter.note_ingest_rejected(str(exc), event_count=count)
            raise
        try:
            results = await self.core.conversation_event_emitter.append_now(events)
        except ConversationEventStoreError:
            return web.json_response({"error": {"code": "conversation_events_unavailable",
                                                "message": "conversation event store unavailable; retry the same batch"}},
                                     status=503)
        return web.json_response(encode_append_results(results))

    # -- Conversation Event query API (Slice 04) --------------------------------
    #
    # Contract: `docs/conversation-events.md`, "Query and live API". Parameters
    # are strict (`conversation_event_query`): 400 `invalid_request` naming the
    # parameter, never its value. Storage failure or Core stopping: 503
    # `conversation_events_unavailable`. An unknown conversation is an empty page.

    @staticmethod
    def _events_unavailable() -> web.Response:
        return web.json_response({"error": {"code": "conversation_events_unavailable",
                                            "message": "conversation event store unavailable; retry"}}, status=503)

    async def list_event_conversations(self, request: web.Request) -> web.Response:
        """Conversations by most recent store activity; page with `before_sequence=next_cursor`."""
        query = conversations_query(query_params(request.query.items(), CONVERSATIONS_PARAMS))
        try:
            page = await self.core.conversation_event_queries.conversations(**query)
        except ConversationEventStoreError:
            return self._events_unavailable()
        return web.json_response(encode_summary_page(page))

    async def list_event_sessions(self, request: web.Request) -> web.Response:
        """Sessions of one conversation by first appearance; page with `after_sequence=next_cursor`."""
        query = sessions_query(query_params(request.query.items(), SESSIONS_PARAMS))
        try:
            page = await self.core.conversation_event_queries.sessions(query.pop("conversation_id"), **query)
        except ConversationEventStoreError:
            return self._events_unavailable()
        return web.json_response(encode_summary_page(page))

    async def list_conversation_events(self, request: web.Request) -> web.Response:
        """Events of one conversation after `after_sequence` (exclusive), ascending sequence.

        `wait_ms` (0 to 25000) turns the request into a long-poll that returns as
        soon as a page holds visible events, or after `wait_ms` with the cursor
        advanced past what was scanned; it also ends when the client disconnects.
        `projection=chat` keeps the Chat's events only (`docs/chat.md`, "Reading").
        """
        query = events_query(query_params(request.query.items(), EVENTS_PARAMS))
        try:
            page = await self.core.conversation_event_queries.events(
                query["conversation_id"], after_sequence=query["after_sequence"], limit=query["limit"],
                visibility=query["visibility"], projection=query["projection"], wait_s=query["wait_ms"] / 1000,
                interrupt=self._stopping,
                # aiohttp does not cancel a handler whose client left: stop holding the wait ourselves.
                disconnected=lambda: request.transport is None or request.transport.is_closing())
        except ConversationEventStoreError:
            return self._events_unavailable()
        return web.json_response(encode_event_page(page))

    async def lookup_conversation_events(self, request: web.Request) -> web.Response:
        """Events carrying one lookup id (`field` in `LOOKUP_FIELDS`), ascending sequence."""
        query = lookup_query(query_params(request.query.items(), LOOKUP_PARAMS))
        try:
            page = await self.core.conversation_event_queries.lookup(query.pop("field"), query.pop("value"), **query)
        except ConversationEventStoreError:
            return self._events_unavailable()
        return web.json_response(encode_event_page(page))

    async def get_conversation_event(self, request: web.Request) -> web.Response:
        """One stored event. 404 `conversation_event_not_found` when absent or unreadable (store diagnosed it)."""
        query_params(request.query.items(), frozenset())
        event_id = check_event_id(request.match_info["event_id"])
        try:
            stored = await self.core.conversation_event_queries.event(event_id)
        except ConversationEventStoreError:
            return self._events_unavailable()
        if stored is None:
            return web.json_response({"error": {"code": "conversation_event_not_found",
                                                "message": "no readable stored conversation event has this id"}},
                                     status=404)
        return web.json_response(encode_event_response(stored))

    # -- Slice 06: readable transcript, JSONL export, search -------------------
    #
    # Contract: `docs/conversation-events.md`, "Readable transcript", "JSONL
    # export", "Search". Same strict parameters and error shapes as the reads above.

    @staticmethod
    def _busy(exc: ConversationEventBusyError) -> web.Response:
        return web.json_response({"error": {"code": exc.code, "message": str(exc)}}, status=429)

    async def _unless_client_left(self, request: web.Request, work):
        """Run `work` (a coroutine), cancelling it when the HTTP client disconnects or the server stops.

        aiohttp does not cancel a handler whose client left: an abandoned search or
        transcript would otherwise keep costing Core CPU. Returns None when cancelled.
        """
        task = asyncio.ensure_future(work)
        try:
            while True:
                done, _ = await asyncio.wait({task}, timeout=CLIENT_CHECK_S)
                if done:
                    return task.result()
                if request.transport is None or request.transport.is_closing() or self._stopping.is_set():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    return None
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def conversation_transcript(self, request: web.Request) -> web.StreamResponse:
        """Readable transcript (`text/plain`), rendered by the pure domain renderer.

        `mode` = `plain` (public items) or `detailed` (plus diagnostic items);
        `utc_offset_minutes` (default 0) shifts the printed times and is stated in
        the header. 413 `transcript_too_large` above the event or text budget (use
        the export); 429 `projection_busy` when two builds already run. The text is
        streamed in 64 KiB chunks; the build stops if the client leaves.
        """
        query = transcript_query(query_params(request.query.items(), TRANSCRIPT_PARAMS))
        try:
            text = await self._unless_client_left(request, self.core.conversation_event_queries.transcript(
                query["conversation_id"], mode=query["mode"], utc_offset_minutes=query["utc_offset_minutes"]))
        except ConversationEventStoreError:
            return self._events_unavailable()
        except ConversationEventBusyError as exc:
            return self._busy(exc)
        except TranscriptTooLargeError as exc:
            return web.json_response({"error": {"code": "transcript_too_large", "message": str(exc)}}, status=413)
        if text is None:
            return web.Response(status=499)
        response = web.StreamResponse(headers={"Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store"})
        await response.prepare(request)
        for start in range(0, len(text), TEXT_CHUNK_CHARS):
            await response.write(text[start:start + TEXT_CHUNK_CHARS].encode("utf-8"))
        await response.write_eof()
        return response

    async def export_conversation_events(self, request: web.Request) -> web.StreamResponse:
        """JSONL export streamed page by page: header, stored events, trailer.

        The extent is frozen before the response starts (a storage failure then is
        a plain 503, 429 `projection_busy` when two builds already run). A failure
        while streaming closes the connection without a trailer: the receiver sees
        an incomplete file, never a silently short one. A client that leaves stops
        the export at its next write and frees its slot.
        """
        query = export_query(query_params(request.query.items(), EXPORT_PARAMS))
        try:
            export = await self.core.conversation_event_queries.open_export(query["conversation_id"])
        except ConversationEventStoreError:
            return self._events_unavailable()
        except ConversationEventBusyError as exc:
            return self._busy(exc)
        chunks = export.chunks()
        try:
            filename = export_filename(query["conversation_id"])
            response = web.StreamResponse(headers={
                "Content-Type": f"{EXPORT_MEDIA_TYPE}; charset=utf-8",
                "Content-Disposition": f"attachment; filename=\"{filename}\"",
                "Cache-Control": "no-store"})
            await response.prepare(request)
            try:
                async for chunk in chunks:
                    await response.write(chunk)
            except ConversationEventStoreError:
                if request.transport is not None:
                    request.transport.close()  # no trailer, no clean end: the file reads as incomplete
                return response
            await response.write_eof()
            return response
        finally:
            await chunks.aclose()
            export.release()

    async def search_conversation_events(self, request: web.Request) -> web.Response:
        """Bounded newest-first search over public content and safe metadata; page with `before_sequence`.

        One search at a time (429 `search_busy`); it stops if the client leaves.
        """
        query = search_query(query_params(request.query.items(), SEARCH_PARAMS))
        try:
            page = await self._unless_client_left(
                request, self.core.conversation_event_queries.search(query.pop("query"), **query))
        except ConversationEventStoreError:
            return self._events_unavailable()
        except ConversationEventBusyError as exc:
            return self._busy(exc)
        if page is None:
            return web.Response(status=499)
        return web.json_response(encode_search_page(page))

    async def work_snapshot(self, request: web.Request) -> web.Response:
        """État de travail normalisé tenu par Core, indépendant de tout Control Center."""

        snapshot = await self.core.work_state.snapshot()
        return web.json_response({"store_id": self.core.work_state.store_id, **snapshot.to_payload()})

    async def interaction_mode(self, request: web.Request) -> web.Response:
        """Valeur effective du mode d'interaction, sa révision, et les modes annoncés.

        Lecture, donc jamais de refus métier : un client qui vient de démarrer
        (ou qui a manqué un évènement) retrouve ici l'état entier plutôt que
        d'attendre le prochain changement.
        """

        del request
        return web.json_response(self.core.interaction_mode.snapshot())

    async def refuse_interaction_mode_request(self, request: web.Request) -> web.Response:
        """Refuser **toute** demande de mode : 409 ``interaction_mode_derived``, tracé, rien de changé.

        Le mode suit le type du Board actif (Slice 01b de
        `jarvis-board-ui-wheel-dossier-refactor`, `docs/interaction-mode.md` ›
        *Control plane*). Aucune origine n'est admise, ``presentation_studio_run``
        comprise : le Studio appelle `InteractionModeService.request` en
        processus et ne passe jamais par HTTP. La route reste pour qu'un client
        d'une version plus ancienne lise un refus nommé plutôt qu'un 404 ou un 405.
        """

        try:
            payload = await request.json()
        except ValueError:
            payload = None  # argued: the refusal does not depend on the body; a malformed one is refused the same way
        body = payload if isinstance(payload, dict) else {}
        exc = self.core.interaction_mode.refuse_external_request(body.get("mode"), source=body.get("source"))
        return web.json_response({"error": {"code": exc.code, "message": str(exc)}}, status=409)

    # ------------------------------------------------------------ Canal vocal et Chat (Slice 04)

    @staticmethod
    async def _voice_channel_body(request: web.Request) -> object:
        if request.query:
            raise ValueError("unexpected voice channel query")
        raw = await request.read()
        if len(raw) > MAX_VOICE_CHANNEL_BODY_BYTES:
            raise ValueError(f"voice channel request exceeds {MAX_VOICE_CHANNEL_BODY_BYTES} bytes")
        return loads_strict_json(raw, invalid_message="invalid voice channel JSON")

    async def voice_channel_report(self, request: web.Request) -> web.Response:
        """`POST /v1/voice/channel/report` (Voice) : rapport retenu ou ignoré ; la réponse porte la demande en cours."""

        return web.json_response(self.core.voice_channel.report(await self._voice_channel_body(request)))

    async def voice_channel_disable(self, request: web.Request) -> web.Response:
        """`POST /v1/voice/channel/disable` (Control Center) : « Passer au chat ». 202 demande, 200 rien à faire.

        Ne touche ni Session, ni Board, ni Brain, ni `InteractionMode` : Voice coupe sa propre session.
        """

        status, payload = self.core.voice_channel.disable(await self._voice_channel_body(request))
        return web.json_response(payload, status=status)

    # ------------------------------------------------------------ Maestro s'ouvre actif (Slice 03 mhw, client § 9.5)

    async def voice_channel_wake(self, request: web.Request) -> web.Response:
        """`POST /v1/voice/channel/wake` (Control Center) : réveiller la Voix à la réouverture. 202 demande, 200 rien à faire.

        La demande voyage vers Voice dans la réponse de son rapport (`wake_request`), comme « Passer au chat ». Aucun
        accueil : la Voix s'ouvre en silence. 409 `voice_switching` pendant une désactivation en cours.
        """

        status, payload = self.core.voice_channel.wake(await self._voice_channel_body(request))
        return web.json_response(payload, status=status)

    def _welcome_unavailable(self) -> web.Response | None:
        if self._assistant_welcome is None:
            return web.json_response({"error": {"code": WELCOME_LOCAL_MODE,
                                                "message": "the launch welcome exists in Symphonia assistant mode only"}},
                                     status=409)
        return self._sessions_unavailable()

    async def assistant_welcome_status(self, request: web.Request) -> web.Response:
        """`GET /v1/assistant/welcome` : `pending` ou `submitted` pour ce lancement (`launch_id`)."""

        if request.query:
            raise ValueError("unexpected welcome query")
        unavailable = self._welcome_unavailable()
        if unavailable is not None:
            return unavailable
        return web.json_response(self._assistant_welcome.status())

    async def request_assistant_welcome(self, request: web.Request) -> web.Response:
        """`POST /v1/assistant/welcome` `{"requested_by": "voice"|"page", "voice_opened"?: bool}` : un accueil par lancement.

        `voice_opened` vient de la Voix seulement (sa séance s'est ouverte). 202 soumis, 200 déjà soumis (`outcome`),
        409 `assistant_welcome_not_ready` (connexion pas prête, garde libre), 409 `assistant_welcome_local_mode`,
        503 `core_stopping`.
        """

        if request.query:
            raise ValueError("unexpected welcome query")
        body = await self._voice_channel_body(request)
        if (not isinstance(body, dict) or "requested_by" not in body or not set(body) <= {"requested_by", "voice_opened"}
                or body["requested_by"] not in WELCOME_REQUESTERS
                or ("voice_opened" in body and (type(body["voice_opened"]) is not bool
                                                or body["requested_by"] != "voice"))):
            raise ValueError("welcome request must be {\"requested_by\": \"voice\" | \"page\"}, plus "
                             "\"voice_opened\": true|false from the voice only")
        unavailable = self._welcome_unavailable()
        if unavailable is not None:
            return unavailable
        try:
            status, payload = await self._assistant_welcome.request(body["requested_by"],
                                                                    voice_opened=body.get("voice_opened") is True)
        except WelcomeRefused as refused:
            return web.json_response({"error": {"code": refused.code, "message": str(refused), **refused.details}},
                                     status=refused.status)
        return web.json_response(payload, status=status)

    async def chat_state(self, request: web.Request) -> web.Response:
        """`GET /v1/chat/state` : liaison courante (Session, Board, conversation) et bloc `voice` avec le verrou."""

        if request.query:
            raise ValueError("unexpected chat state query")
        unavailable = self._sessions_unavailable()
        if unavailable is not None:
            return unavailable
        binding = (await self.core.sessions.current()).binding
        return web.json_response({"schema_version": VOICE_CHANNEL_SCHEMA_VERSION,
                                  "jarvis_session_id": binding.jarvis_session_id, "board_id": binding.board_id,
                                  "conversation_id": binding.conversation_id, **self.core.voice_channel.snapshot()})

    # ------------------------------------------------------------ Boards (Slice 02)

    @staticmethod
    async def _board_body(request: web.Request, *, required: bool, kind: str = "board") -> object:
        if request.query:
            raise ValueError(f"unexpected {kind} query")
        raw = await request.read()
        if len(raw) > MAX_BOARD_BODY_BYTES:
            raise ValueError(f"{kind} request exceeds {MAX_BOARD_BODY_BYTES} bytes")
        if not raw:
            if required:
                raise ValueError(f"{kind} request needs a JSON object body")
            return None
        return loads_strict_json(raw, invalid_message=f"invalid {kind} JSON")

    async def _board_view(self, board) -> dict:
        return {"board": board.to_payload(), "active": board.board_id == await self.core.boards.active_board_id()}

    async def list_boards(self, request: web.Request) -> web.Response:
        """`GET /v1/boards[?include_archived=true]` : Boards, et l'id du Board actif."""

        unknown = set(request.query) - {"include_archived"}
        if unknown:
            raise ValueError(f"unexpected query parameters: {', '.join(sorted(unknown))}")
        flag = request.query.get("include_archived", "false")
        if flag not in {"true", "false"}:
            raise ValueError("include_archived must be true or false")
        boards = await self.core.boards.list(include_archived=flag == "true")
        return web.json_response({"boards": [board.to_payload() for board in boards],
                                  "active_board_id": await self.core.boards.active_board_id()})

    async def create_board(self, request: web.Request) -> web.Response:
        """`POST /v1/boards` `{title, ...champs éditables}` -> 201. Refus : `invalid_title`, `invalid_board`,
        409 `board_kind_unavailable` (type exclu par l'édition produit)."""

        board = await self.core.boards.create(await self._board_body(request, required=True))
        return web.json_response(await self._board_view(board), status=201)

    async def edition_connectors(self, request: web.Request) -> web.Response:
        """`GET /v1/edition/connectors` : connecteurs de l'édition, états produit, règles des outils externes."""

        if request.query:
            raise ValueError("unexpected connectors query")
        return web.json_response(await self.core.connector_status())

    async def product_edition(self, request: web.Request) -> web.Response:
        """`GET /v1/boards/edition` : édition active, types de Board disponibles et défaut de création."""

        if request.query:
            raise ValueError("unexpected product edition query")
        return web.json_response(self.core.boards.edition.to_payload())

    async def active_board(self, request: web.Request) -> web.Response:
        """`GET /v1/boards/active` : le Board de la Session ouverte, `default` sans Session."""

        if request.query:
            raise ValueError("unexpected board query")
        return web.json_response(await self._board_view(await self.core.boards.get_active()))

    async def get_board(self, request: web.Request) -> web.Response:
        if request.query:
            raise ValueError("unexpected board query")
        return web.json_response(await self._board_view(await self.core.boards.get(request.match_info["board_id"])))

    async def update_board(self, request: web.Request) -> web.Response:
        """`PATCH /v1/boards/{id}` : seuls les champs passés changent. Archivé : 409 `board_archived`."""

        board = await self.core.boards.update(request.match_info["board_id"],
                                              await self._board_body(request, required=True))
        return web.json_response(await self._board_view(board))

    async def archive_board(self, request: web.Request) -> web.Response:
        """`POST /v1/boards/{id}/archive` (corps vide) : Board actif -> 409 `board_is_active`. Rejouable."""

        body = await self._board_body(request, required=False)
        if body not in (None, {}):
            raise ValueError("archive takes no body")
        return web.json_response(await self._board_view(await self.core.boards.archive(request.match_info["board_id"])))

    async def switch_board(self, request: web.Request) -> web.Response:
        """`POST /v1/boards/switch` `{board_id}` (Slice 04b) : la transaction de bascule de `BoardService`.

        200 `{session, binding, board, previous_board_id, changed}` (`changed`
        faux pour le Board déjà actif). Refus : 404 `board_not_found`, 409
        `board_archived`, 409 `board_kind_unavailable` (type exclu par l'édition
        produit), 400 `invalid_board`, 502 `board_activation_failed`
        (rien écrit), 500 `board_switch_rolled_back` (hôte et mode rétablis,
        rien écrit), 503 `core_unavailable`.
        """

        unavailable = self._sessions_unavailable()
        if unavailable is not None:
            return unavailable
        body = await self._board_body(request, required=True, kind="board switch")
        if not isinstance(body, dict) or set(body) != {"board_id"}:
            raise BoardError(BoardErrorCode.INVALID_BOARD, 'board switch body must be {"board_id": "..."}')
        result = await self.core.boards.switch(body["board_id"])
        return web.json_response(result.to_payload())

    # ------------------------------------------------------------ MCP plugins (generic-mcp-plugin-runtime, Slice 02)
    # Contract: `docs/mcp/plugins.md` §8. Every answer carries `public_view()`,
    # never `credential_ref` nor a credential value.

    def _mcp_refused(self, request: web.Request, exc: McpPluginError) -> McpPluginError:
        """Journalise un refus de corps/requête (`mcp.plugin.refused`, code seul, jamais le corps) et le rend."""

        resource = request.match_info.route.resource
        route = resource.canonical if resource is not None else request.path
        self.core.mcp_plugins.note_refused(f"{request.method} {route}", exc.code,
                                           plugin_id=request.match_info.get("plugin_id"))
        return exc

    def _mcp_no_query(self, request: web.Request) -> None:
        if request.query:
            raise self._mcp_refused(request, McpPluginError(McpErrorCode.PLUGIN_INVALID,
                                                            "unexpected query parameters"))

    async def _mcp_body(self, request: web.Request, *, allowed: frozenset[str],
                        required: frozenset[str] = frozenset(), empty_ok: bool = False) -> dict:
        try:
            return await self._parse_mcp_body(request, allowed=allowed, required=required, empty_ok=empty_ok)
        except McpPluginError as exc:
            raise self._mcp_refused(request, exc) from None

    @staticmethod
    async def _parse_mcp_body(request: web.Request, *, allowed: frozenset[str],
                              required: frozenset[str] = frozenset(), empty_ok: bool = False) -> dict:
        if request.query:
            raise McpPluginError(McpErrorCode.PLUGIN_INVALID, "unexpected query parameters")
        raw = await request.read()
        if len(raw) > MAX_MCP_BODY_BYTES:
            raise McpPluginError(McpErrorCode.PLUGIN_INVALID, f"request exceeds {MAX_MCP_BODY_BYTES} bytes")
        if not raw:
            if empty_ok:
                return {}
            raise McpPluginError(McpErrorCode.PLUGIN_INVALID, "request needs a JSON object body")
        try:
            body = loads_strict_json(raw, invalid_message="invalid MCP plugin request JSON")
        except ValueError as exc:
            raise McpPluginError(McpErrorCode.PLUGIN_INVALID, str(exc)) from None
        if not isinstance(body, dict):
            raise McpPluginError(McpErrorCode.PLUGIN_INVALID, "request body must be a JSON object")
        unknown = sorted(str(key)[:40] for key in body if key not in allowed)
        if unknown:
            raise McpPluginError(McpErrorCode.PLUGIN_INVALID, f"unknown fields: {unknown[:5]}")
        missing = sorted(required - body.keys())
        if missing:
            raise McpPluginError(McpErrorCode.PLUGIN_INVALID, f"missing fields: {missing}")
        return body

    @staticmethod
    def _mcp_plugin(plugin: McpPlugin, *, status: int = 200) -> web.Response:
        return web.json_response({"plugin": plugin.public_view()}, status=status)

    async def list_mcp_plugins(self, request: web.Request) -> web.Response:
        """`GET /v1/mcp/plugins` : `{plugins, vault_available, catalog_revision}`."""

        self._mcp_no_query(request)
        service = self.core.mcp_plugins
        plugins = await service.list_plugins()
        return web.json_response({"plugins": [plugin.public_view() for plugin in plugins],
                                  "vault_available": service.vault_available,
                                  "catalog_revision": service.catalog_revision})

    async def create_mcp_plugin(self, request: web.Request) -> web.Response:
        """`POST /v1/mcp/plugins` `{endpoint, display_name?}` -> 201. Aucun accès réseau."""

        body = await self._mcp_body(request, allowed=frozenset({"endpoint", "display_name"}),
                                    required=frozenset({"endpoint"}))
        plugin = await self.core.mcp_plugins.create(body["endpoint"], body.get("display_name"))
        return self._mcp_plugin(plugin, status=201)

    async def get_mcp_plugin(self, request: web.Request) -> web.Response:
        self._mcp_no_query(request)
        return self._mcp_plugin(await self.core.mcp_plugins.get(request.match_info["plugin_id"]))

    async def update_mcp_plugin(self, request: web.Request) -> web.Response:
        """`PATCH /v1/mcp/plugins/{id}` `{enabled?, display_name?}` : jamais la connexion."""

        body = await self._mcp_body(request, allowed=frozenset({"enabled", "display_name"}))
        plugin = await self.core.mcp_plugins.update(request.match_info["plugin_id"], enabled=body.get("enabled"),
                                                    display_name=body.get("display_name"))
        return self._mcp_plugin(plugin)

    async def set_mcp_plugin_credential(self, request: web.Request) -> web.Response:
        """`PUT /v1/mcp/plugins/{id}/credential` `{strategy, header_name?, value}` : scellé, jamais renvoyé."""

        body = await self._mcp_body(request, allowed=frozenset({"strategy", "header_name", "value"}),
                                    required=frozenset({"strategy", "value"}))
        plugin = await self.core.mcp_plugins.set_static_credential(
            request.match_info["plugin_id"], strategy=body["strategy"], header_name=body.get("header_name"),
            value=body["value"])
        return self._mcp_plugin(plugin)

    async def disconnect_mcp_plugin(self, request: web.Request) -> web.Response:
        """`POST /v1/mcp/plugins/{id}/disconnect` (corps vide ou `{}`) : identifiants oubliés, `enabled` gardé."""

        await self._mcp_body(request, allowed=frozenset(), empty_ok=True)
        return self._mcp_plugin(await self.core.mcp_plugins.disconnect(request.match_info["plugin_id"]))

    async def delete_mcp_plugin(self, request: web.Request) -> web.Response:
        """`DELETE /v1/mcp/plugins/{id}` -> `{removed: id}` ; ligne et identifiants en une transaction."""

        await self._mcp_body(request, allowed=frozenset(), empty_ok=True)
        plugin_id = request.match_info["plugin_id"]
        await self.core.mcp_plugins.remove(plugin_id)
        return web.json_response({"removed": plugin_id})

    async def connect_mcp_plugin(self, request: web.Request) -> web.Response:
        """`POST /v1/mcp/plugins/{id}/connect` `{strategy?}` -> 200 connecté / 202 `authorizing` + URL (≤ 20 s)."""

        body = await self._mcp_body(request, allowed=frozenset({"strategy"}), empty_ok=True)
        outcome = await self.core.mcp_plugins.connect(request.match_info["plugin_id"],
                                                      strategy=body.get("strategy", "auto"))
        payload: dict = {"status": outcome.status, "plugin": outcome.plugin.public_view()}
        if outcome.authorization_url is not None:
            payload["authorization_url"] = outcome.authorization_url
        return web.json_response(payload, status=202 if outcome.status == "authorizing" else 200)

    async def refresh_mcp_plugin(self, request: web.Request) -> web.Response:
        """`POST /v1/mcp/plugins/{id}/refresh` : relit la liste d'outils de la session ouverte."""

        await self._mcp_body(request, allowed=frozenset(), empty_ok=True)
        return self._mcp_plugin(await self.core.mcp_plugins.refresh(request.match_info["plugin_id"]))

    async def complete_mcp_oauth(self, request: web.Request) -> web.Response:
        """`POST /v1/mcp/oauth/callback` `{state, code?, iss?, error?, error_description?}` -> `{plugin}`.

        `error_description` est accepté et ignoré : un texte de l'AS n'est ni
        journalisé ni renvoyé.
        """

        body = await self._mcp_body(request, allowed=frozenset({"code", "state", "iss", "error",
                                                                "error_description"}),
                                    required=frozenset({"state"}))
        plugin = await self.core.mcp_plugins.complete_oauth(body.get("code"), body["state"], body.get("iss"),
                                                            body.get("error"))
        return self._mcp_plugin(plugin)

    async def list_mcp_tools(self, request: web.Request) -> web.Response:
        """`GET /v1/mcp/tools?since_revision=` : `{catalog_revision, unchanged, plugins, tools}` (Slice 04)."""

        unknown = sorted(key for key in request.query if key != "since_revision")
        raw = request.query.get("since_revision")
        since: int | None = None
        if unknown or (raw is not None and not re.fullmatch(r"-?[0-9]{1,19}", raw)):
            raise self._mcp_refused(request, McpPluginError(McpErrorCode.PLUGIN_INVALID,
                                                            "only an integer since_revision is accepted"))
        if raw is not None:
            since = int(raw)
        return web.json_response(await self.core.mcp_plugins.external_tools(since))

    async def call_mcp_tool(self, request: web.Request) -> web.Response:
        """`POST /v1/mcp/tools/call` `{tool_id, arguments?, caller?, timeout_s?}` -> `ToolCallOutcome` (Slice 04).

        `timeout_s` (facultatif, 1 à 120, défaut 60) : ajout Slice 04 au corps de
        l'ARCH §4.3, pour tester et borner le délai. Un refus garde son code et
        son statut (§8.2) ; une erreur de l'outil distant est 200 `ok: false`.
        """

        body = await self._mcp_body(request, allowed=frozenset({"tool_id", "arguments", "caller", "timeout_s"}),
                                    required=frozenset({"tool_id"}))
        caller = body.get("caller", {})
        timeout_s = body.get("timeout_s")
        if not isinstance(caller, dict) or (timeout_s is not None and (
                isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)) or not 1 <= timeout_s <= 120)):
            raise self._mcp_refused(request, McpPluginError(
                McpErrorCode.PLUGIN_INVALID, "caller must be an object and timeout_s a number from 1 to 120"))
        outcome = await self.core.mcp_plugins.call(body["tool_id"], body.get("arguments", {}), caller=caller,
                                                   timeout_s=None if timeout_s is None else float(timeout_s))
        return web.json_response(outcome)

    # ------------------------------------------------------------ Sessions (Slice 03)

    def _sessions_unavailable(self) -> web.Response | None:
        # `SessionManager.start()` runs inside `core.start()`, before this
        # server starts; this only covers a Core stopping or failed underneath.
        if not self.core.health.ready or not self.core.sessions.started:
            return web.json_response({"error": {"code": "core_unavailable", "message": "core is not ready"}},
                                     status=503)
        return None

    async def current_session(self, request: web.Request) -> web.Response:
        """`GET /v1/sessions/current` : `{session, binding, context?}` ; `binding.conversation_id` est celle de Voice.

        `context` (handoff session-context-recording, Slice 03) : le Context
        actif, son dossier absolu et `sessions_root` (ce que le Control Center
        accorde au CLI par `--add-dir` dès son adoption, avant le premier tour).
        Absent si les Contexts sont désactivés ; `context_error` (code stable) si
        sa lecture échoue — la Session, elle, est rendue : Voice n'en dépend pas.
        """

        if request.query:
            raise ValueError("unexpected session query")
        unavailable = self._sessions_unavailable()
        if unavailable is not None:
            return unavailable
        payload = (await self.core.sessions.current()).to_payload()
        try:
            context = await self.core.sessions.context_brief_payload()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - capture: the Session still answers, the code says why
            code = getattr(exc, "code", None)
            payload["context_error"] = str(getattr(code, "value", code) or "context_store_failed")
            self.core.sessions.trace_context_failure(exc, origin="sessions_current")
        else:
            if context is not None:
                payload["context"] = context
        return web.json_response(payload)

    async def list_sessions(self, request: web.Request) -> web.Response:
        """`GET /v1/sessions[?limit=N]` : historique en lecture seule, la plus récente d'abord."""

        unknown = set(request.query) - {"limit"}
        if unknown:
            raise ValueError(f"unexpected query parameters: {', '.join(sorted(unknown))}")
        raw = request.query.get("limit")
        if raw is None:
            limit = DEFAULT_SESSION_HISTORY_LIMIT
        elif raw.isascii() and raw.isdigit() and len(raw) <= 4:
            limit = int(raw)
        else:
            raise ValueError("limit must be a positive integer")
        sessions = await self.core.sessions.history(limit=limit)
        return web.json_response({"sessions": [session.to_payload() for session in sessions]})

    async def new_session(self, request: web.Request) -> web.Response:
        """`POST /v1/sessions/new` `{expected_session_id?}` -> 201 `{session, binding, closed_session}`.

        `expected_session_id` d'une Session déjà close (double clic, deux
        onglets) : 409 `session_closed`, rien n'est ouvert.
        """

        unavailable = self._sessions_unavailable()
        if unavailable is not None:
            return unavailable
        body = await self._board_body(request, required=False, kind="session")
        if body is None:
            body = {}
        if not isinstance(body, dict) or set(body) - {"expected_session_id"}:
            raise BoardError(BoardErrorCode.INVALID_SESSION, 'new session body must be {} or {"expected_session_id": "..."}')
        expected = body.get("expected_session_id")
        if expected is not None and not isinstance(expected, str):
            raise BoardError(BoardErrorCode.INVALID_SESSION, "expected_session_id must be a string")
        closed, view = await self.core.sessions.start_new_session(expected_session_id=expected)
        return web.json_response({**view.to_payload(), "closed_session": closed.to_payload()}, status=201)

    async def report_binding_agent(self, request: web.Request) -> web.Response:
        """`POST /v1/sessions/bindings/report` : le Control Center rapporte le CLI d'une liaison (Slice 04a).

        Corps strict `{jarvis_session_id, board_id, agent_cli, agent_session_id}`
        (`agent_session_id` peut être `null`). Rend `{binding}`. Liaison
        inconnue : 404 `binding_not_found`. Autorisé sur une liaison close :
        son CLI peut encore finir du travail et changer d'identifiant.
        """

        unavailable = self._sessions_unavailable()
        if unavailable is not None:
            return unavailable
        body = await self._board_body(request, required=True, kind="session")
        keys = {"jarvis_session_id", "board_id", "agent_cli", "agent_session_id"}
        if not isinstance(body, dict) or set(body) != keys:
            raise BoardError(BoardErrorCode.INVALID_BINDING,
                             "binding report must be {jarvis_session_id, board_id, agent_cli, agent_session_id}")
        for name in ("jarvis_session_id", "board_id", "agent_cli"):
            if not isinstance(body[name], str):
                raise BoardError(BoardErrorCode.INVALID_BINDING, f"{name} must be a string")
        if body["agent_session_id"] is not None and not isinstance(body["agent_session_id"], str):
            raise BoardError(BoardErrorCode.INVALID_BINDING, "agent_session_id must be a string or null")
        binding = await self.core.sessions.record_agent(
            body["jarvis_session_id"], body["board_id"], agent_cli=body["agent_cli"],
            agent_session_id=body["agent_session_id"],
        )
        return web.json_response({"binding": binding.to_payload()})

    async def cancel_work(self, request: web.Request) -> web.Response:
        """Arrêter le travail d'une étoile de la scène, à la demande de l'utilisateur (Slice 08).

        Corps strict `{"schema_version": 1, "source", "external_id"}` : le
        `work_ref` de l'étoile. Seuls les jobs Core (`source = job`) s'arrêtent :
        un sous-agent Claude n'a aucun arrêt individuel (409 `not_cancellable`,
        rien n'est touché). Job inconnu : 404. Réponse 200
        `{source, external_id, outcome, status}` avec `outcome` ∈ `cancelled`,
        `cancel_requested`, `cleanup_unknown`, `already_terminal`
        (`JobService.cancel_for_user`). Corps au-delà de 4 Kio : 413.
        """

        from jarvis.core.v2_services import JOB_WORK_SOURCE
        from jarvis.domain._checks import check_id

        if request.query:
            raise ValueError("unexpected cancel query")
        try:
            raw = await scene_wire.read_bounded_body(request, limit=scene_wire.MAX_WORK_CANCEL_BYTES)
        except scene_wire.SceneBodyTooLarge:
            return web.json_response(
                scene_wire.error_body(scene_wire.PAYLOAD_TOO_LARGE, f"work cancel request exceeds {scene_wire.MAX_WORK_CANCEL_BYTES} bytes"),
                status=413,
            )
        value = loads_strict_json(raw, invalid_message="invalid work cancel JSON")
        if not isinstance(value, dict) or set(value) != {"schema_version", "source", "external_id"}:
            raise ValueError("work cancel request must be {schema_version, source, external_id}")
        if type(value["schema_version"]) is not int or value["schema_version"] != 1:
            raise ValueError("unsupported work cancel schema_version")
        source, external_id = value["source"], value["external_id"]
        if not isinstance(source, str) or not isinstance(external_id, str):
            raise ValueError("source and external_id must be strings")
        check_id("external_id", external_id, required=True)
        if source != JOB_WORK_SOURCE:
            return web.json_response(
                {"error": {"code": "not_cancellable", "message": "only Core jobs can be stopped; this work has no individual stop"}},
                status=409,
            )
        if not self.core.health.ready:
            return web.json_response({"error": {"code": "core_unavailable", "message": "core is not ready"}}, status=503)
        outcome, job = await self.core.jobs.cancel_for_user(external_id)
        return web.json_response({"source": source, "external_id": external_id, "outcome": outcome, "status": job.status.value})

    # ------------------------------------------------------------ scène (Slice 03)

    def _scene_failure(self, exc: SceneStoreError) -> web.Response:
        """503 d'une scène non servie (`scene_unavailable`) ou d'une écriture échouée (`scene_persist_failed`).

        L'état de la scène (`error.scene`) et le code du magasin
        (`error.store_code`) voyagent avec l'erreur : le client distingue un
        fichier refusé d'une écriture momentanément impossible.
        """

        code = scene_wire.SCENE_UNAVAILABLE if isinstance(exc, SceneUnavailableError) else scene_wire.SCENE_PERSIST_FAILED
        return web.json_response(
            scene_wire.error_body(code, str(exc), scene=scene_wire.availability_block(self.core.scene.availability, self.core.scene.capacity), store_code=exc.code.value),
            status=503,
        )

    async def scene_snapshot(self, request: web.Request) -> web.Response:
        """Instantané complet de la scène active, avec `scene_id`, `epoch` et `revision`.

        L'encodage (jusqu'à ~11 MiB au pire, ~1,4 MiB réaliste) se fait hors de
        la boucle de Core : un instantané lu ne retarde pas la voix.
        """

        if request.query:
            raise ValueError("unexpected query")
        scene = self.core.scene
        try:
            snapshot = await scene.snapshot()
        except SceneUnavailableError as exc:
            return self._scene_failure(exc)
        body = await asyncio.to_thread(scene_wire.snapshot_body, snapshot, scene.epoch)
        return web.Response(text=body, content_type="application/json")

    async def scene_patches(self, request: web.Request) -> web.Response:
        """Long-poll des patchs postérieurs à `after` (`scene_id`, `epoch`, `after`, `wait_s`).

        Autre époque ou autre `scene_id`, `after` hors de l'anneau ou en avance
        sur Core : `resync_required` aussitôt, sans attendre et sans instantané.
        Sinon, rien de neuf : attente locale (`SceneService.wait_for_revision`,
        jamais `CoreEventBus`), bornée par Core à 30 s et interrompue par
        `stop()`, puis patchs rendus. Réponse bornée (`more: true` au-delà).
        """

        query = scene_wire.parse_patch_query(request.query)
        scene = self.core.scene
        try:
            window = await self._scene_window(query)
        except SceneUnavailableError as exc:
            return self._scene_failure(exc)
        capture = self.core.scene_captures.deliver(long_poll=query.wait_s > 0) if not window.resync_required else None
        body = scene_wire.patch_window_body(window, epoch=scene.epoch, after=query.after, capture_request=capture)
        return web.Response(text=body, content_type="application/json")

    async def _scene_window(self, query: scene_wire.PatchQuery) -> ScenePatchWindow:
        scene = self.core.scene
        if query.epoch != scene.epoch:
            current = await scene.snapshot()
            return ScenePatchWindow(current.scene_id, current.revision, (), resync_required=True)
        window = await scene.patches_since(query.after, scene_id=query.scene_id)
        if window.patches or window.resync_required or query.wait_s <= 0 or self._stopping.is_set():
            return window
        # Slice 09 (partie 2) : une demande de capture réveille aussi l'attente ;
        # une demande déjà donnée n'est redonnée qu'après `CAPTURE_REDELIVER_S`.
        captures = self.core.scene_captures
        wake = captures.wake_event()
        due = captures.delivery_due()
        if due == 0:
            return window
        wait_s = query.wait_s if due is None else min(query.wait_s, due)
        waiter = asyncio.ensure_future(scene.wait_for_revision(query.after, timeout_s=wait_s))
        closing = asyncio.ensure_future(self._stopping.wait())
        woken = asyncio.ensure_future(wake.wait())
        try:
            await asyncio.wait({waiter, closing, woken}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in (waiter, closing, woken):
                task.cancel()
            await asyncio.gather(waiter, closing, woken, return_exceptions=True)
        if not waiter.cancelled() and waiter.exception() is not None:
            raise waiter.exception()
        return await scene.patches_since(query.after, scene_id=query.scene_id)

    async def scene_command(self, request: web.Request) -> web.Response:
        """Une `SceneCommand` d'un appelant authentifié par jeton.

        Acteurs acceptés : `brain` et `user`. `runtime` est refusé (403
        `scene_actor_forbidden`) : l'écrivain runtime vit dans Core (Slice 04)
        et n'a pas besoin de HTTP. Un refus du domaine n'est pas une erreur
        HTTP : 200 avec `outcome` et `reason`. Corps illisible : 400 ; trop
        gros : 413 ; scène indisponible ou écriture échouée : 503.
        """

        if request.query:
            raise ValueError("unexpected query")
        try:
            raw = await scene_wire.read_bounded_body(request, scene_wire.MAX_SCENE_COMMAND_BYTES)
        except scene_wire.SceneBodyTooLarge:
            return web.json_response(
                scene_wire.error_body(scene_wire.PAYLOAD_TOO_LARGE, f"scene command exceeds {scene_wire.MAX_SCENE_COMMAND_BYTES} bytes"),
                status=413,
            )
        try:
            command = SceneCommand.from_payload(loads_strict_json(raw, invalid_message="invalid scene command JSON"))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid scene command: {exc}") from exc
        if command.actor is SceneActor.RUNTIME:
            return web.json_response(
                scene_wire.error_body(scene_wire.SCENE_ACTOR_FORBIDDEN, "actor runtime writes inside Core, never over HTTP"),
                status=403,
            )
        scene = self.core.scene
        try:
            update = await scene.apply(command)
        except SceneStoreError as exc:
            return self._scene_failure(exc)
        return web.json_response(scene_wire.command_body(update, epoch=scene.epoch), dumps=scene_wire.compact_json)

    # ------------------------------------------------------------ purge des archivés (2026-10-18)

    async def _purge_request(self, request: web.Request, keys: frozenset[str]) -> tuple[dict | None, web.Response | None]:
        if request.query:
            raise ValueError("unexpected query")
        try:
            raw = await scene_wire.read_bounded_body(request, scene_wire.MAX_PURGE_REQUEST_BYTES)
        except scene_wire.SceneBodyTooLarge:
            return None, web.json_response(scene_wire.error_body(scene_wire.PAYLOAD_TOO_LARGE, "purge request too large"),
                                           status=413)
        body = loads_strict_json(raw, invalid_message="invalid purge request JSON")
        if not isinstance(body, dict) or set(body) != keys or body["schema_version"] != 1:
            raise ValueError(f"purge request must be exactly {sorted(keys)} with schema_version 1")
        if body["actor"] not in (SceneActor.BRAIN.value, SceneActor.USER.value):
            if body["actor"] == SceneActor.RUNTIME.value:
                return None, web.json_response(
                    scene_wire.error_body(scene_wire.SCENE_ACTOR_FORBIDDEN, "actor runtime never purges the scene"), status=403,
                )
            raise ValueError("actor must be brain or user")
        return body, None

    @staticmethod
    def _purge_refusal(exc: ScenePurgeError) -> web.Response:
        status = 503 if exc.code is ScenePurgeCode.BACKUP_FAILED else 409
        extra = {"retry_after_s": round(exc.retry_after_s, 1)} if exc.retry_after_s is not None else {}
        return web.json_response(scene_wire.error_body(exc.code.value, exc.message, **extra), status=status)

    async def scene_purge_plan(self, request: web.Request) -> web.Response:
        """`{schema_version: 1, actor}` -> ce qu'une purge des archivés effacerait, et le jeton pour l'exécuter. N'écrit rien.

        200 `{scene_id, epoch, revision, purgeable{archived_ids, history_rows}, kept{archived_ids, history_rows, ids,
        reason}, confirmation, expires_at, ttl_s}` (`confirmation: null` : rien à purger). 409 `runtime_settling`
        (Core vient de démarrer) ; 403 pour `runtime` ; 503 scène non servie.
        """

        body, refused = await self._purge_request(request, frozenset({"schema_version", "actor"}))
        if refused is not None:
            return refused
        scene = self.core.scene
        try:
            offer = await scene.plan_archive_purge(actor=SceneActor(body["actor"]))
        except ScenePurgeError as exc:
            return self._purge_refusal(exc)
        except SceneStoreError as exc:
            return self._scene_failure(exc)
        return web.json_response(offer.to_payload(epoch=scene.epoch))

    async def scene_purge(self, request: web.Request) -> web.Response:
        """`{schema_version: 1, actor, confirmation, confirmed: true}` -> purge définitive, sauvegarde de la base d'abord.

        200 `{scene_id, epoch, revision, purged{archived_ids, history_rows}, kept{…}, backup_path, compacted}`. 400 sans
        `confirmed: true` ; 409 `confirmation_required` / `confirmation_stale` / `runtime_settling` ; 503
        `purge_backup_failed` (rien d'effacé) ou scène non servie. Aucun refus n'efface quoi que ce soit.
        """

        body, refused = await self._purge_request(request, frozenset({"schema_version", "actor", "confirmation", "confirmed"}))
        if refused is not None:
            return refused
        if body["confirmed"] is not True:
            raise ValueError("a purge runs only with confirmed: true, after the user said yes to the plan")
        scene = self.core.scene
        try:
            result = await scene.purge_archived(confirmation=body["confirmation"], actor=SceneActor(body["actor"]))
        except ScenePurgeError as exc:
            return self._purge_refusal(exc)
        except SceneStoreError as exc:
            return self._scene_failure(exc)
        return web.json_response(result.to_payload(epoch=scene.epoch))

    # ------------------------------------------------------------ capture (Slice 09, partie 2)

    @staticmethod
    def _capture_failure(exc: SceneCaptureError) -> web.Response:
        return web.json_response(scene_wire.error_body(exc.code, str(exc)), status=exc.status)

    async def scene_capture(self, request: web.Request) -> web.Response:
        """Demande de capture du cerveau : `{schema_version: 1, actor: "brain"}`, rendue quand la page a envoyé le PNG.

        200 `{capture_id, name, path, bytes, width, height, duration_ms}` ;
        409 `capture_busy` ; 504 `no_visible_page` (échéance 5 s) ; 503
        `capture_unavailable`, `scene_unavailable` ou `capture_cancelled` ; 403
        pour un autre acteur. Aucune route du Control Center ne la déclenche.
        """

        if request.query:
            raise ValueError("unexpected query")
        try:
            raw = await scene_wire.read_bounded_body(request, MAX_CAPTURE_REQUEST_BYTES)
        except scene_wire.SceneBodyTooLarge:
            return web.json_response(scene_wire.error_body(scene_wire.PAYLOAD_TOO_LARGE, "capture request too large"), status=413)
        body = loads_strict_json(raw, invalid_message="invalid capture request JSON")
        if not isinstance(body, dict) or set(body) != {"schema_version", "actor"} or body["schema_version"] != 1:
            raise ValueError("capture request must be {schema_version: 1, actor}")
        if body["actor"] != SceneActor.BRAIN.value:
            return web.json_response(
                scene_wire.error_body(scene_wire.SCENE_ACTOR_FORBIDDEN, "only the brain requests a scene capture"), status=403,
            )
        if self.core.scene.availability.state.value != "ready":
            return web.json_response(
                scene_wire.error_body(scene_wire.SCENE_UNAVAILABLE, "scene is not served: nothing to capture",
                                      scene=scene_wire.availability_block(self.core.scene.availability, self.core.scene.capacity)),
                status=503,
            )
        captures = self.core.scene_captures
        previous = self._capture_client
        if captures.delivery_pending() and previous is not None and (previous.transport is None or previous.transport.is_closing()):
            # Le client de la demande en attente est parti entre deux contrôles : place libérée tout de suite.
            captures.cancel()
            for _ in range(20):
                if not captures.delivery_pending():
                    break
                await asyncio.sleep(0)
        try:
            # Client parti (brain abandonné, CLI tué) : la demande est annulée dans le
            # quart de seconde, la place se libère au lieu d'un `capture_busy` jusqu'à l'échéance.
            work = captures.request()
            if not captures.delivery_pending():
                self._capture_client = request
            result = await self._unless_client_left(request, work)
        except SceneCaptureError as exc:
            return self._capture_failure(exc)
        if result is None:
            self.core.scene_captures.cancel()
            return self._capture_failure(SceneCaptureError(CAPTURE_CANCELLED, "capture request abandoned by its client", 503))
        return web.json_response(result)

    async def scene_capture_upload(self, request: web.Request) -> web.Response:
        """PNG d'une capture en attente, relayé par le Control Center depuis la page meneuse (≤ 2 MiB)."""

        if request.query:
            raise ValueError("unexpected query")
        capture_id = request.match_info["capture_id"]
        try:
            raw = await scene_wire.read_bounded_body(request, MAX_CAPTURE_BYTES)
        except scene_wire.SceneBodyTooLarge:
            return web.json_response(
                scene_wire.error_body(scene_wire.PAYLOAD_TOO_LARGE, f"capture exceeds {MAX_CAPTURE_BYTES} bytes"), status=413,
            )
        try:
            result = await self.core.scene_captures.complete(capture_id, raw)
        except SceneCaptureError as exc:
            return self._capture_failure(exc)
        return web.json_response({key: result[key] for key in ("capture_id", "bytes", "width", "height", "duration_ms")})

    async def events(self, request: web.Request) -> web.StreamResponse:
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(request)
        queue = self.core.events.subscribe()
        try:
            await ws.send_json({"protocol_version": PROTOCOL_VERSION, "message_type": "connected", "payload": {}})
            while not ws.closed:
                event_task = asyncio.create_task(queue.get())
                receive_task = asyncio.create_task(ws.receive())
                done, pending = await asyncio.wait({event_task, receive_task}, return_when=asyncio.FIRST_COMPLETED)
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                if event_task in done:
                    await ws.send_json(jsonable(event_task.result()))
                if receive_task in done:
                    message = receive_task.result()
                    if message.type in {web.WSMsgType.CLOSE, web.WSMsgType.CLOSED, web.WSMsgType.ERROR}:
                        break
                    if message.type == web.WSMsgType.TEXT:
                        await ws.send_json({"protocol_version": PROTOCOL_VERSION, "message_type": "ack", "payload": {"received": True}})
        finally:
            self.core.events.unsubscribe(queue)
            await ws.close()
        return ws
