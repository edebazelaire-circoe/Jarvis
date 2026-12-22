"""Faux serveur Symphonia : les routes du fil Maestro (`docs/concepts/maestro-interface.md` côté Symphonia).

Sert la Slice 02 (`SymphoniaPersonalAssistantBrainBackend`) en test et dans le smoke en bac à sable, avant que le vrai
serveur (Slice 03) n'existe. Il répond avec les formes des fixtures `tests/fixtures/symphonia_assistant/`, construites
par les enveloppes typées du contrat (`jarvis/domain/symphonia_assistant.py`) ; il refuse comme le contrat § 10 le dit
(enveloppe canonique pour la porte et `/api/maestro/*`, enveloppe « service » pour `turn_not_found`).

Ce qu'il fait : rachat d'un Launcher Login Link (303 + `Set-Cookie`, usage unique), porte d'authentification par le
seul cookie, en-tête `X-Maestro-Protocol` exigé, enregistrement / remplacement / long-poll / résultat / fermeture de
Maestro Session, envoi d'un tour idempotent par `client_request_id` avec écho, sondage, arrêt par `turn_id`. Tout est
en mémoire. Les leviers des tests : `mint_link`, `forget_sessions` (redémarrage), `expire_user_sessions`,
`queue_action`, `result_refusals`, `echo`, `answer`, `greeting_script`. L'enregistrement applique le plafond V1 du
serveur (`read` seul).

Tour d'accueil (`kind: "greeting"`, contrat C2 de la tâche maestro-hands-welcome-open-pages) : validé avant tout
stockage comme `admit_maestro_turn` le fait côté Symphonia — `kind` inconnu `400 turn_kind_unknown`, sans Maestro
Session `400 greeting_requires_maestro_session`, message non vide `400 greeting_message_not_empty` ; au plus UN accueil
par Maestro Session (même `client_request_id` = rejeu du même tour, autre clé `409 maestro_greeting_already_sent`). Le
PA répond `greeting_script` ; `greetings` note chaque accueil accepté.

Il note chaque requête (`requests`) : méthode, chemin, en-têtes pertinents et corps, pour que les tests prouvent ce que
le client envoie (et ce qu'il n'envoie pas : `Origin`, `Sec-Fetch-Site`).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import secrets
from typing import Any, Callable

from aiohttp import web

from tests.support_maestro_identity import payload as identity_wire
from jarvis.domain.symphonia_assistant import (
    PROTOCOL_HEADER,
    UI_CAPABILITIES,
    PROTOCOL_VERSION,
    TURN_KIND_GREETING,
    TURN_KINDS,
    TURN_STOPPED_CODE,
    ActionRequest,
    ActionsPoll,
    AssistantIdentity,
    MaestroSession,
    RefusedCapability,
    RegistrationResponse,
    SessionRegistration,
    TurnDispatch,
    TurnOutcome,
    TurnProgress,
    TurnStatus,
    WireError,
    SideEffect,
    format_instant,
)

SESSION_MAX_AGE_S = 43199


@dataclass
class TurnScript:
    """Ce que le PA fait d'un tour : répond `answer` après `delay_s`, ou échoue avec `fail_code`."""

    answer: str = "Votre prochain rendez-vous est le point équipe, demain à 9 heures."
    delay_s: float = 0.0
    fail_code: str | None = None
    fail_message: str = "the PA run failed"
    #: Speech pour tout : la réponse (ou l'échec) du tour porte `speech_owned: true`.
    speech_owned: bool = False
    #: Points d'étape réels du tour en cours (Slice 06) : `(secondes depuis le début du tour, seq, libellé)` ; le sondage
    #: `pending` rend le dernier dont l'instant est passé.
    progress: tuple[tuple[float, int, str], ...] = ()


@dataclass
class _Turn:
    turn_id: str
    conversation_id: str
    client_request_id: str
    maestro_session_id: str | None
    message: str
    ready_at: float
    script: TurnScript
    stopped: bool = False
    kind: str | None = None


@dataclass
class _Session:
    record: MaestroSession
    instance_id: str
    state: str = "live"
    actions: list[ActionRequest] = field(default_factory=list)
    announcements: list[dict[str, Any]] = field(default_factory=list)
    action_event: asyncio.Event = field(default_factory=asyncio.Event)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _refusal(status: int, code: str, message: str, **details: object) -> web.Response:
    """Enveloppe de refus canonique (`send_error_response`, contrat Symphonia § 4)."""

    body: dict[str, Any] = {"ok": False, "status": status, "code": code, "message": message, "error": message,
                            "error_code": code}
    if details:
        body["details"] = details
    return web.json_response(body, status=status)


def _service_refusal(status: int, code: str, message: str, **details: object) -> web.Response:
    return web.json_response({"ok": False, "error": {"code": code, "message": message, "details": details}},
                             status=status)


def _admitted(capability: Any) -> bool:
    if capability.name in UI_CAPABILITIES:
        return capability.side_effect is UI_CAPABILITIES[capability.name]
    if capability.side_effect is SideEffect.LOCAL_CONTROL:
        return capability.name == "barehands"
    return capability.side_effect is SideEffect.READ


class FakeSymphonia:
    """Un Displayer Symphonia minimal, conforme au fil Maestro ; démarrer avec `start()`, arrêter avec `stop()`."""

    def __init__(self, *, port: int = 0, agent_id: str = "alfred", display_name: str = "Alfred") -> None:
        self.port = port
        self.assistant = AssistantIdentity(agent_id, display_name, "enabled")
        self.links: set[str] = set()
        self.user_sessions: dict[str, str] = {}  # jeton de session -> état (`live` / `expired`)
        self.sessions: dict[str, _Session] = {}
        self.turns: dict[str, _Turn] = {}
        self.by_request: dict[str, str] = {}
        self.requests: list[dict[str, Any]] = []
        self.stops: list[dict[str, Any]] = []
        self.results: list[dict[str, Any]] = []
        self.registrations: list[dict[str, Any]] = []
        self.conversation_id = "home.chat-20261127184415-2d1b02e0"
        #: Le `voice_context` que l'enregistrement rend (Speech lié, Slice 11 maestro-speech-owns-voice) ; `None` : réponse ancienne.
        self.voice_context: dict[str, Any] | None = None
        #: Faux : le serveur oublie l'écho `maestro_session_id` (serveur trop ancien).
        self.echo = True
        #: Délai maximal d'un long-poll, quel que soit `wait` (les tests le raccourcissent).
        self.max_wait_s = 30.0
        #: Ce que le PA fait de chaque tour (texte du tour -> script) ; défaut : `default_script`.
        self.answer: Callable[[str], TurnScript] = lambda text: self.default_script
        self.default_script = TurnScript()
        #: Ce que le PA répond à l'accueil de lancement (`kind: "greeting"`, message vide).
        self.greeting_script = TurnScript(answer="Bonsoir ! Ravi de vous retrouver. Que puis-je faire pour vous ?")
        #: Accueils acceptés : `{maestro_session_id, client_request_id, turn_id}` ; un par Maestro Session.
        self.greetings: list[dict[str, Any]] = []
        #: Refus forcé sur l'envoi d'un tour : (statut, code) pour les N prochains envois.
        self.dispatch_refusals: list[tuple[int, str]] = []
        #: Nombre d'envois dont la réponse est perdue (connexion coupée APRÈS l'enregistrement du tour).
        self.drop_dispatch_responses = 0
        #: Refus forcé sur le résultat d'une action : (statut, code) pour les N prochains résultats.
        self.result_refusals: list[tuple[int, str]] = []
        #: Réponse de `GET /api/maestro/brains` (contrat `maestro-brains.md` § 3.1) ; `None` : route absente (404).
        self.brains_payload: dict[str, Any] | None = None
        #: Réponse de `GET /api/maestro/identity` (contrat `maestro-identity.md`) ; `None` : route absente (404).
        self.identity_payload: dict[str, Any] | None = identity_wire()
        #: Corps reçus par `POST …/observations` (contrat `maestro-brains.md` § 5.4, Slice 03), dans l'ordre.
        self.observation_batches: list[dict[str, Any]] = []
        #: Tours de parole reçus par `POST …/utterances` (README maestro-fluid-conversation § « Contrat Tour de parole »,
        #: Slice 12), un par `utterance_id` (un rejeu ne s'ajoute pas) ; `utterance_posts` compte TOUS les envois.
        self.utterances: list[dict[str, Any]] = []
        self.utterance_posts = 0
        #: Refus forcé sur les N prochains envois d'un tour de parole : (statut, code).
        self.utterance_refusals: list[tuple[int, str]] = []
        #: Nombre d'envois dont la réponse est perdue (connexion coupée APRÈS l'enregistrement du tour).
        self.drop_utterance_responses = 0
        self._runner: web.AppRunner | None = None

    # -- cycle de vie ------------------------------------------------------------------------------------

    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    async def start(self) -> None:
        app = web.Application(middlewares=[self._record])
        app.add_routes([
            web.get("/api/auth/launcher-link", self.redeem),
            web.post("/api/maestro/sessions", self.register),
            web.get("/api/maestro/sessions/{session_id}/actions", self.poll),
            web.post("/api/maestro/sessions/{session_id}/actions/{action_id}/result", self.result),
            web.post("/api/maestro/sessions/{session_id}/close", self.close_session),
            web.post("/api/assistant/threads/main/messages", self.dispatch),
            web.get("/api/assistant/threads/main/messages/{turn_id}", self.turn),
            web.post("/api/assistant/threads/main/stop", self.stop_turn),
            web.get("/api/maestro/brains", self.brains),
            web.get("/api/maestro/identity", self.identity),
            web.post("/api/maestro/sessions/{session_id}/observations", self.observations),
            web.post("/api/maestro/sessions/{session_id}/utterances", self.utterance),
        ])
        self._runner = web.AppRunner(app, access_log=None, shutdown_timeout=0.5)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", self.port)
        await site.start()
        self.port = self._runner.addresses[0][1]

    async def stop(self) -> None:
        """Arrêt (panne) : les connexions tombent ; l'état en mémoire est gardé pour un `start()` sur le même port."""

        runner, self._runner = self._runner, None
        for session in self.sessions.values():
            session.action_event.set()
        if runner is not None:
            await runner.cleanup()

    # -- leviers des tests ---------------------------------------------------------------------------------

    def mint_link(self, *, host: str | None = None) -> str:
        """Un Launcher Login Link neuf (usage unique). `host` : l'hôte que le lien imprimé nomme."""

        token = secrets.token_urlsafe(24)
        self.links.add(token)
        return f"http://{host or '127.0.0.1'}:{self.port}/api/auth/launcher-link?token={token}"

    def forget_sessions(self) -> None:
        """Redémarrage du serveur : les Maestro Sessions (en mémoire) et les tours en vol sont oubliés."""

        for session in self.sessions.values():
            session.action_event.set()
        self.sessions.clear()
        self.turns.clear()
        self.by_request.clear()

    def expire_user_sessions(self) -> None:
        """La session `desktop` expire : chaque cookie connu répond désormais `401 session_expired`."""

        for token in self.user_sessions:
            self.user_sessions[token] = "expired"

    def queue_action(self, capability: str = "calendar_list", arguments: dict[str, Any] | None = None, *,
                     timeout_s: float = 20.0, turn_id: str | None = None) -> ActionRequest:
        """Remettre une action à la session vivante (la plus récente) au prochain long-poll."""

        session = [item for item in self.sessions.values() if item.state == "live"][-1]
        action = ActionRequest(f"mact_{secrets.token_hex(16)}", capability, dict(arguments or {}),
                               _now() + timedelta(seconds=timeout_s), _now(), turn_id)
        session.actions.append(action)
        session.action_event.set()
        return action

    def queue_announcement(self, content: str, *, announcement_id: str | None = None,
                           kind: str = "delegated_mission_report", **extra: Any) -> dict[str, Any]:
        """Remettre une annonce du PA (contrat § 6.5) à la session vivante au prochain long-poll ; une annonce
        fournie telle quelle (`announcement_id` répété) sert à éprouver le dédoublonnage du client."""

        session = [item for item in self.sessions.values() if item.state == "live"][-1]
        item = {"announcement_id": announcement_id or f"mann_{secrets.token_hex(16)}", "kind": kind,
                "content": content, "created_at": _now().strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z", **extra}
        session.announcements.append(item)
        session.action_event.set()
        return item

    def queue_publication(self, publication: dict[str, Any], content: str, *,
                          announcement_id: str | None = None) -> dict[str, Any]:
        """Remettre une publication de Speech (`speech_publication`, contrat `maestro-brains.md` § 5.2)."""

        return self.queue_announcement(content, announcement_id=announcement_id, kind="speech_publication",
                                       publication=publication)

    def live_session(self) -> MaestroSession | None:
        live = [item.record for item in self.sessions.values() if item.state == "live"]
        return live[-1] if live else None

    def requests_to(self, path_prefix: str) -> list[dict[str, Any]]:
        return [item for item in self.requests if item["path"].startswith(path_prefix)]

    # -- porte ---------------------------------------------------------------------------------------------

    @web.middleware
    async def _record(self, request: web.Request, handler):  # noqa: ANN001
        body: Any = None
        if request.can_read_body:
            try:
                body = await request.json()
            except ValueError:
                body = "<not json>"
        self.requests.append({
            "method": request.method, "path": request.path, "query": dict(request.query), "body": body,
            "cookie": request.headers.get("Cookie"), "origin": request.headers.get("Origin"),
            "sec_fetch_site": request.headers.get("Sec-Fetch-Site"),
            "protocol": request.headers.get(PROTOCOL_HEADER), "host": request.headers.get("Host"),
            "features": request.headers.get("X-Maestro-Features"),
        })
        return await handler(request)

    def _authenticate(self, request: web.Request) -> web.Response | None:
        cookie = request.headers.get("Cookie") or ""
        name, _, value = cookie.partition("=")
        if name != f"symphonia_session_{self.port}" or value not in self.user_sessions:
            return _refusal(401, "auth_required", "Authentification requise : connectez-vous pour accéder à Symphonia.",
                            reason="no_session" if not cookie else "unknown_session")
        if self.user_sessions[value] != "live":
            return _refusal(401, "session_expired", "Votre session a expiré : reconnectez-vous.")
        return None

    def _protocol(self, request: web.Request) -> web.Response | None:
        received = request.headers.get(PROTOCOL_HEADER)
        if received != str(PROTOCOL_VERSION):
            return _refusal(400, "maestro_protocol_unsupported",
                            "Cette version de l'interface Maestro n'est pas prise en charge par ce serveur Symphonia.",
                            received=received, supported_versions=[PROTOCOL_VERSION])
        return None

    def _live_session(self, session_id: str) -> _Session | web.Response:
        session = self.sessions.get(session_id)
        if session is None or session.state == "closed":
            return _refusal(404, "maestro_session_not_found",
                            "Cette session Maestro n'existe pas ou plus sur le serveur.", session_id=session_id)
        if session.state == "expired":
            return _refusal(410, "maestro_session_expired", "Cette session Maestro a expiré faute de renouvellement.",
                            session_id=session_id)
        return session

    # -- routes --------------------------------------------------------------------------------------------

    async def identity(self, request: web.Request) -> web.Response:
        refused = self._authenticate(request) or self._protocol(request)
        if refused is not None:
            return refused
        if self.identity_payload is None:
            return web.Response(status=404)
        return web.json_response(self.identity_payload)

    async def redeem(self, request: web.Request) -> web.Response:
        token = request.query.get("token") or ""
        if token not in self.links:
            return _refusal(401, "login_link_invalid", "Ce lien de connexion est invalide, expiré ou déjà utilisé.")
        self.links.discard(token)
        session_token = secrets.token_urlsafe(32)
        self.user_sessions[session_token] = "live"
        response = web.Response(status=303, headers={"Location": "/", "Referrer-Policy": "no-referrer"})
        response.headers["Set-Cookie"] = (f"symphonia_session_{self.port}={session_token}; Path=/; HttpOnly; "
                                          f"SameSite=Strict; Max-Age={SESSION_MAX_AGE_S}")
        return response

    async def brains(self, request: web.Request) -> web.Response:
        refused = self._authenticate(request)
        if refused is not None:
            return refused
        if self.brains_payload is None:
            return _refusal(404, "not_found", "Route inconnue.")
        return web.json_response(self.brains_payload)

    async def observations(self, request: web.Request) -> web.Response:
        refused = self._authenticate(request) or self._protocol(request)
        if refused is not None:
            return refused
        session = self._live_session(request.match_info["session_id"])
        if isinstance(session, web.Response):
            return session
        body = await request.json()
        items = body.get("observations") if isinstance(body, dict) else None
        if not isinstance(items, list) or not 1 <= len(items) <= 32 or set(body) != {"observations"}:
            return _refusal(400, "voice_observation_invalid", "Observations hors contrat.")
        if any(item.get("maestro_session_id") != session.record.session_id for item in items):
            return _refusal(400, "voice_observation_session_mismatch", "Une observation nomme une autre session.")
        self.observation_batches.append(body)
        return web.json_response({"ok": True, "accepted": len(items)})

    async def utterance(self, request: web.Request) -> web.Response:
        refused = self._authenticate(request) or self._protocol(request)
        if refused is not None:
            return refused
        found = self.sessions.get(request.match_info["session_id"])
        if found is not None and found.state == "closed":
            return _refusal(409, "maestro_session_closed", "Cette session Maestro est fermée.")
        session = self._live_session(request.match_info["session_id"])
        if isinstance(session, web.Response):
            return session
        self.utterance_posts += 1
        if self.utterance_refusals:
            status, code = self.utterance_refusals.pop(0)
            return _refusal(status, code, "Refus forcé du tour de parole.")
        try:
            body = await request.json()
        except ValueError:
            return _refusal(400, "maestro_utterance_invalid", "Corps non JSON.", field="", reason="not_json")
        # Même contrat que `tests/fixtures/maestro_brains/utterances.json` (codes `maestro_utterance_invalid` / `_too_long`).
        from jarvis.domain.symphonia_assistant import UtteranceRequest, WireError
        try:
            UtteranceRequest.from_payload(body)
        except WireError as exc:
            if exc.code == "utterance_too_long":
                return _refusal(413, "maestro_utterance_too_long", "Tour de parole trop long.", field="text")
            return _refusal(400, "maestro_utterance_invalid", str(exc), field="utterance")
        utterance_id = body["utterance_id"]
        replayed = any(item["utterance_id"] == utterance_id for item in self.utterances)
        if not replayed:
            self.utterances.append(body)
        if self.drop_utterance_responses:
            self.drop_utterance_responses -= 1
            request.transport.close()  # type: ignore[union-attr]
            return web.Response(status=202)
        return web.json_response({"utterance_id": utterance_id, "replayed": replayed,
                                  "task": "replayed" if replayed else "started",
                                  "speech": "grouped" if replayed else "woken"}, status=202)

    async def register(self, request: web.Request) -> web.Response:
        refused = self._authenticate(request) or self._protocol(request)
        if refused is not None:
            return refused
        try:
            registration = SessionRegistration.from_payload(await request.json())
        except (WireError, ValueError) as exc:
            return _refusal(400, "maestro_session_invalid", str(exc))
        self.registrations.append(registration.to_payload())
        # Plafond V1 du serveur (contrat § 8.4, amendé D4 et maestro-brains-v1 S05) : `read` accepté ; `local_control`
        # pour `barehands` seulement ; un nom de la table UI seulement sous SA classe ; le reste refusé et nommé.
        accepted = tuple(c.name for c in registration.capabilities if _admitted(c))
        refused = tuple(RefusedCapability(c.name, "maestro_capability_side_effect_refused",
                                          "Seules les capacités en lecture sont acceptées dans cette version.")
                        for c in registration.capabilities if not _admitted(c))
        replaced = None
        for session_id, session in list(self.sessions.items()):
            if session.instance_id == registration.client.instance_id and session.state == "live":
                session.state = "closed"
                session.action_event.set()
                replaced = session_id
        now = _now()
        record = MaestroSession(f"mae_{secrets.token_hex(16)}", "live", registration.lease_seconds,
                                now + timedelta(seconds=registration.lease_seconds), now, accepted, refused, replaced)
        self.sessions[record.session_id] = _Session(record, registration.client.instance_id)
        body = RegistrationResponse(record, self.assistant).to_payload()
        if self.voice_context is not None:
            body["voice_context"] = self.voice_context
        return web.json_response(body, status=201)

    async def poll(self, request: web.Request) -> web.Response:
        refused = self._authenticate(request) or self._protocol(request)
        if refused is not None:
            return refused
        session = self._live_session(request.match_info["session_id"])
        if isinstance(session, web.Response):
            return session
        wait = min(float(request.query.get("wait", "25")), self.max_wait_s)
        if not session.actions and not session.announcements:
            session.action_event.clear()
            try:
                await asyncio.wait_for(session.action_event.wait(), wait)
            except TimeoutError:
                pass
        current = self._live_session(session.record.session_id)
        if isinstance(current, web.Response):
            return current
        actions, session.actions = tuple(session.actions), []
        announcements, session.announcements = session.announcements, []
        lease = _now() + timedelta(seconds=session.record.lease_seconds)
        payload = ActionsPoll(session.record.session_id, "live", lease, actions).to_payload()
        if announcements:
            payload["announcements"] = announcements  # § 6.5 : la clé n'existe que s'il y a quelque chose à remettre
        return web.json_response(payload)

    async def result(self, request: web.Request) -> web.Response:
        refused = self._authenticate(request) or self._protocol(request)
        if refused is not None:
            return refused
        session = self._live_session(request.match_info["session_id"])
        if isinstance(session, web.Response):
            return session
        self.results.append({"action_id": request.match_info["action_id"], "body": await request.json()})
        if self.result_refusals:
            status, code = self.result_refusals.pop(0)
            return _refusal(status, code, f"refused: {code}")
        return web.json_response({"ok": True, "session_id": session.record.session_id,
                                  "action_id": request.match_info["action_id"], "accepted": True})

    async def close_session(self, request: web.Request) -> web.Response:
        refused = self._authenticate(request) or self._protocol(request)
        if refused is not None:
            return refused
        session = self._live_session(request.match_info["session_id"])
        if isinstance(session, web.Response):
            return session
        session.state = "closed"
        session.action_event.set()
        return web.json_response({"ok": True, "session_id": session.record.session_id, "state": "closed"})

    async def dispatch(self, request: web.Request) -> web.Response:
        refused = self._authenticate(request)
        if refused is not None:
            return refused
        body = await request.json()
        maestro_session_id = body.get("maestro_session_id")
        if maestro_session_id is not None:
            refused = self._protocol(request)
            if refused is not None:
                return refused
            session = self._live_session(maestro_session_id)
            if isinstance(session, web.Response):
                return session
        if self.dispatch_refusals:
            status, code = self.dispatch_refusals.pop(0)
            return _refusal(status, code, f"refused: {code}")
        refused = self._greeting_refusal(body, maestro_session_id)
        if refused is not None:
            return refused
        try:
            dispatch = TurnDispatch.from_payload(body)
        except WireError as exc:
            return _service_refusal(400, "invalid_request", str(exc))
        loop = asyncio.get_running_loop()
        replayed = dispatch.client_request_id in self.by_request
        if replayed:
            turn = self.turns[self.by_request[dispatch.client_request_id]]
        else:
            script = self.greeting_script if dispatch.is_greeting else self.answer(dispatch.message)
            turn = _Turn(secrets.token_hex(16), self.conversation_id, dispatch.client_request_id,
                         maestro_session_id, dispatch.message, loop.time() + script.delay_s, script,
                         kind=dispatch.kind)
            self.turns[turn.turn_id] = turn
            self.by_request[dispatch.client_request_id] = turn.turn_id
            if dispatch.is_greeting:
                self.greetings.append({"maestro_session_id": maestro_session_id,
                                       "client_request_id": dispatch.client_request_id, "turn_id": turn.turn_id})
        payload: dict[str, Any] = {"ok": True, "pending": True, "turn_id": turn.turn_id,
                                   "session_id": turn.conversation_id, "agent_id": self.assistant.agent_id,
                                   "agent_run_id": f"assistant-{turn.turn_id}"}
        if replayed:
            payload["replayed"] = True
        if self.echo and maestro_session_id is not None:
            payload["maestro_session_id"] = maestro_session_id
        if self.drop_dispatch_responses > 0:
            self.drop_dispatch_responses -= 1
            if request.transport is not None:
                request.transport.close()
            raise ConnectionResetError("fake: connection dropped after the turn was stored")
        return web.json_response(payload)

    def _greeting_refusal(self, body: Any, maestro_session_id: object) -> web.Response | None:
        """Les refus C2 d'un tour d'accueil, avant tout stockage (`admit_maestro_turn` côté Symphonia)."""

        kind = body.get("kind") if isinstance(body, dict) else None
        if kind is None:
            return None
        if kind not in TURN_KINDS:
            return _refusal(400, "turn_kind_unknown", "Ce genre de tour n'existe pas.", kind=str(kind)[:40])
        if kind != TURN_KIND_GREETING:
            return None
        if maestro_session_id is None:
            return _refusal(400, "greeting_requires_maestro_session", "Un accueil vient d'une session Maestro.")
        if body.get("message") != "":
            return _refusal(400, "greeting_message_not_empty", "Un accueil n'a pas de texte : le PA le rédige.")
        key = body.get("client_request_id")
        sent = [item for item in self.greetings if item["maestro_session_id"] == maestro_session_id]
        if sent and sent[0]["client_request_id"] != key:
            return _refusal(409, "maestro_greeting_already_sent", "Cette session Maestro a déjà reçu son accueil.")
        return None

    async def turn(self, request: web.Request) -> web.Response:
        refused = self._authenticate(request)
        if refused is not None:
            return refused
        turn = self.turns.get(request.match_info["turn_id"])
        if turn is None:
            return _service_refusal(404, "turn_not_found", f"unknown assistant turn {request.match_info['turn_id']!r}",
                                    turn_id=request.match_info["turn_id"])
        if turn.stopped:
            outcome = TurnOutcome(turn.turn_id, TurnStatus.FAILED, error_code=TURN_STOPPED_CODE,
                                  error_message="Arrêté à votre demande.")
        elif asyncio.get_running_loop().time() < turn.ready_at:
            elapsed = asyncio.get_running_loop().time() - (turn.ready_at - turn.script.delay_s)
            due = [item for item in turn.script.progress if item[0] <= elapsed]
            outcome = TurnOutcome(turn.turn_id, TurnStatus.PENDING,
                                  progress=TurnProgress(due[-1][1], due[-1][2], len(due)) if due else None)
        elif turn.script.fail_code is not None:
            outcome = TurnOutcome(turn.turn_id, TurnStatus.FAILED, error_code=turn.script.fail_code,
                                  error_message=turn.script.fail_message, speech_owned=turn.script.speech_owned)
        else:
            outcome = TurnOutcome(turn.turn_id, TurnStatus.DONE, answer=turn.script.answer,
                                  speech_owned=turn.script.speech_owned)
        payload = outcome.to_payload()
        if outcome.status is TurnStatus.DONE:
            payload["message"]["at"] = format_instant(_now())
            payload["conversation_id"] = turn.conversation_id
            payload["ui_actions"] = []
        return web.json_response(payload)

    async def stop_turn(self, request: web.Request) -> web.Response:
        refused = self._authenticate(request)
        if refused is not None:
            return refused
        body = await request.json()
        self.stops.append(body)
        turn = self.turns.get(body.get("turn_id") or "")
        live = (turn is not None and not turn.stopped and turn.conversation_id == body.get("session_id")
                and asyncio.get_running_loop().time() < turn.ready_at)
        if live:
            turn.stopped = True
        return web.json_response({"ok": True, "session_id": body.get("session_id"),
                                  "turn_stop": {"outcome": "requested" if live else "not_live"}})
