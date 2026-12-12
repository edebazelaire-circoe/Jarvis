"""L'accueil de lancement côté Core : `GET` / `POST /v1/assistant/welcome` (`docs/symphonia-assistant-mode.md` § 9.5).

Tâche maestro-hands-welcome-open-pages, Slice 03 (contrat C6). À l'ouverture de Maestro en mode assistant, le PA
accueille la personne par un message qu'il génère (décision Humain D2). Deux demandeurs, une seule garde :

- la **Voix**, après s'être activée d'elle-même (déclencheur `launch`) et abonnée à `/v1/events` : la réponse du PA est
  dite (Core ne rejoue rien, d'où cet ordre) et écrite au Chat ;
- la **page du Control Center**, quand la Voix est coupée ou indisponible : la réponse est écrite, pas dite.

La garde est ici, en mémoire : **au plus un accueil par processus Core et par `launch_id`**. Le `launch_id` vient du
lanceur (`JARVIS_LAUNCH_ID`, le même pour Core, le Control Center et la Voix) ; sans lui, Core en tire un pour son
processus (`new_launch_id`). Un redémarrage de la Voix, un lancement de focus (§ 9.2, qui ne touche à aucun enfant) ou
un second onglet ne refont donc pas d'accueil : la seconde demande rend `already_submitted`. Symphonia tient sa propre
garde (un accueil par Maestro Session, rejeu par `client_request_id`).

Second fait, distinct de l'accueil : **une Voix de ce lancement s'est-elle déjà ouverte ?** (`voice_opened`, dit par
la Voix dans sa demande). C'est lui, et lui seul, qui retient au repos une Voix relancée. Que la page ait envoyé
l'accueil avant (Voix encore en démarrage) n'empêche jamais la première Voix de s'ouvrir : Maestro est actif dès
l'ouverture (D3) ; elle n'envoie simplement pas de second accueil.

Le tour soumis est un tour `source = system` dont la corrélation est `greeting:<launch_id>` : le backend Symphonia le
reconnaît (`greeting_launch_id`) et l'envoie en `kind: "greeting"` avec un message vide. Son texte persisté par Core
(`WELCOME_TURN_TEXT`) n'est donc jamais transmis, et un tour système n'est jamais une bulle de la personne au Chat
(`docs/chat.md` › *Projection*). Le tour vise la conversation de la liaison courante, celle du Chat et de la Voix.

**Speech lié (tâche `maestro-speech-owns-voice`, Slice 11, décision D2).** Quand la Voix s'est ouverte et que Speech tient la
voix avec un contexte d'ouverture (`opens_by_voice`), AUCUN tour d'accueil n'est confié au PA : la Voix accueille d'elle-même,
tout de suite, à partir du contexte d'ouverture qu'elle a reçu en briefing. Le tour système porte alors
`OPENING_BY_VOICE_TURN_TEXT` (le backend en tire la seule parole `speech_opening:<launch_id>`), la même garde « un accueil par
lancement » s'applique, et l'issue est `opened_by_voice`. Une demande de la page, ou d'une Voix qui ne s'est pas ouverte, reste
l'accueil écrit du PA (rien ne dirait la parole) ; Speech non lié : l'accueil du PA d'aujourd'hui (L7).

Refus : mode local `409 assistant_welcome_local_mode` (rendu par la route, ce service n'existe pas dans ce mode) ;
connexion pas `ready` `409 assistant_welcome_not_ready` — la garde n'est pas consommée, l'appelant redemandera ;
Core à l'arrêt `503 core_stopping`. Journal `core.assistant.welcome.*` (identifiants seulement).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from jarvis.domain.speech_bridge import OPENING_BY_VOICE_TURN_TEXT
from jarvis.domain.symphonia_assistant import ConnectionState, greeting_correlation_id
from jarvis.domain.v2 import AddressingDecision, BrainTurnInput, BrainTurnSource, utc_now

WELCOME_SCHEMA_VERSION = 1
WELCOME_LOCAL_MODE = "assistant_welcome_local_mode"
WELCOME_NOT_READY = "assistant_welcome_not_ready"
#: Qui demande l'accueil : la Voix (dit et écrit) ou la page du Control Center (écrit). Tracé, jamais une branche.
WELCOME_REQUESTERS = frozenset({"voice", "page"})
#: Texte du tour que Core persiste (un tour exige un texte) : jamais transmis au PA, jamais montré au Chat.
WELCOME_TURN_TEXT = "[Maestro ouvert : accueil de lancement demandé au PA]"
JOURNAL_PREFIX = "core.assistant.welcome."


class WelcomeRefused(Exception):
    """Refus stable d'une demande d'accueil : `(statut HTTP, code, message, détails)`."""

    def __init__(self, status: int, code: str, message: str, **details: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.details = details


@dataclass(frozen=True, slots=True)
class _Submitted:
    correlation_id: str
    conversation_id: str
    turn_id: str
    submitted_at: datetime
    requested_by: str
    #: `voice` (la Voix accueille d'elle-même, aucun tour au PA) ou `pa` (accueil du PA).
    opened_by: str = "pa"


class AssistantWelcome:
    """La garde « un accueil par lancement » et la soumission du tour d'accueil à l'orchestrateur."""

    def __init__(self, *, brain: Any, sessions: Any, assistant_status: Callable[[], Mapping[str, object]],
                 launch_id: str, launch_id_source: str, diagnostics: Any = None,
                 clock: Callable[[], datetime] = utc_now, opens_by_voice: Callable[[], bool] | None = None) -> None:
        self._brain = brain
        self._sessions = sessions
        self._assistant_status = assistant_status
        self.launch_id = launch_id
        #: `env` (reçu du lanceur) ou `process` (tiré par ce Core) : dit au journal et dans `status()`.
        self.launch_id_source = launch_id_source
        self._correlation_id = greeting_correlation_id(launch_id)
        self._diagnostics = diagnostics
        self._clock = clock
        #: Capacité du backend (`None` : jamais d'ouverture par la voix) : Speech tient-il la voix, contexte reçu ?
        self._opens_by_voice = opens_by_voice
        self._lock = asyncio.Lock()
        self._submitted: _Submitted | None = None
        #: Première ouverture d'une Voix pour ce lancement (dite par la Voix) : une Voix relancée reste au repos.
        self._voice_opened_at: datetime | None = None

    def status(self) -> dict[str, object]:
        """`GET /v1/assistant/welcome` : `pending` tant qu'aucun accueil n'est parti pour ce lancement."""

        sent = self._submitted
        return {"schema_version": WELCOME_SCHEMA_VERSION, "launch_id": self.launch_id,
                "launch_id_source": self.launch_id_source, "status": "pending" if sent is None else "submitted",
                "correlation_id": self._correlation_id,
                "conversation_id": None if sent is None else sent.conversation_id,
                "turn_id": None if sent is None else sent.turn_id,
                "submitted_at": None if sent is None else sent.submitted_at.isoformat(),
                "requested_by": None if sent is None else sent.requested_by,
                "opened_by": None if sent is None else sent.opened_by,
                "voice_opened": self._voice_opened_at is not None,
                "voice_opened_at": None if self._voice_opened_at is None else self._voice_opened_at.isoformat()}

    async def request(self, requested_by: str, *, voice_opened: bool = False) -> tuple[int, dict[str, object]]:
        """Soumettre l'accueil s'il n'est pas déjà parti : `(202, statut)`, `(200, statut)` déjà fait, ou `WelcomeRefused`.

        `voice_opened` (la Voix seulement) : sa séance s'est ouverte ; retenu avant toute autre règle, même si l'accueil
        est refusé ou déjà parti — c'est un fait sur la Voix, pas sur l'accueil. Sérialisé : deux demandes simultanées
        (Voix et page) n'en soumettent qu'une.
        """

        async with self._lock:
            if voice_opened and self._voice_opened_at is None:
                self._voice_opened_at = self._clock()
                self._trace("voice_opened", "une Voix de ce lancement s'est ouverte : une Voix relancée restera au repos",
                            data={"launch_id": self.launch_id, "welcome_already_submitted": self._submitted is not None})
            if self._submitted is not None:
                self._trace("already_submitted", "accueil déjà demandé pour ce lancement : rien de plus",
                            data={"launch_id": self.launch_id, "requested_by": requested_by,
                                  "first_requested_by": self._submitted.requested_by})
                return 200, {**self.status(), "outcome": "already_submitted"}
            connection = self._connection()
            if connection != ConnectionState.READY.value:
                self._trace("refused", "accueil refusé : la connexion à Symphonia n'est pas prête", level="info",
                            data={"launch_id": self.launch_id, "requested_by": requested_by,
                                  "code": WELCOME_NOT_READY, "connection": connection})
                raise WelcomeRefused(409, WELCOME_NOT_READY, f"the Symphonia connection is {connection}, not ready",
                                     connection=connection)
            view = await self._sessions.current()
            conversation_id = view.binding.conversation_id
            by_voice = requested_by == "voice" and voice_opened and self._speech_opens()
            turn = BrainTurnInput(conversation_id=conversation_id,
                                  text=OPENING_BY_VOICE_TURN_TEXT if by_voice else WELCOME_TURN_TEXT,
                                  correlation_id=self._correlation_id, source=BrainTurnSource.SYSTEM,
                                  addressing=AddressingDecision.ADDRESSED)
            try:
                acceptance = await self._brain.submit(turn)
            except RuntimeError as exc:
                # `submit()` refuse tout tour pendant l'arrêt de Core : la garde reste libre.
                raise WelcomeRefused(503, "core_stopping", str(exc)[:200]) from None
            opened_by = "voice" if by_voice else "pa"
            self._submitted = _Submitted(self._correlation_id, conversation_id, acceptance.turn_id, self._clock(),
                                         requested_by, opened_by)
            self._trace("opened_by_voice" if by_voice else "submitted",
                        "accueil de lancement dit par la Voix (Speech lié) : aucun tour au PA" if by_voice
                        else "accueil de lancement soumis au PA",
                        data={"launch_id": self.launch_id, "requested_by": requested_by, "opened_by": opened_by,
                              "conversation_id": conversation_id, "correlation_id": self._correlation_id,
                              "turn_id": acceptance.turn_id, "duplicate": acceptance.duplicate})
            return 202, {**self.status(), "outcome": "opened_by_voice" if by_voice else "submitted"}

    def _speech_opens(self) -> bool:
        reader = self._opens_by_voice
        if reader is None:
            return False
        try:
            return reader() is True
        except Exception as exc:  # noqa: BLE001 - optional capability: unreadable = the PA welcomes, said once
            self._trace("opens_by_voice_failed", "Speech lié illisible : l'accueil reste celui du PA", level="warning",
                        data={"launch_id": self.launch_id, "exception_type": type(exc).__name__})
            return False

    def _connection(self) -> str:
        try:
            block = self._assistant_status()
        except Exception as exc:  # noqa: BLE001 - capture: `assistant_status` never raises by contract; said if it does
            self._trace("refused", "état de la connexion illisible", level="error",
                        data={"launch_id": self.launch_id, "exception_type": type(exc).__name__})
            return "unknown"
        value = block.get("connection") if isinstance(block, Mapping) else None
        return value if isinstance(value, str) else "unknown"

    def _trace(self, kind: str, message: str, *, level: str = "info", data: dict[str, object] | None = None) -> None:
        if self._diagnostics is None:
            return
        try:
            self._diagnostics.emit(JOURNAL_PREFIX + kind, message, level=level, data=data or {})
        except Exception:  # noqa: BLE001 - argued silence: a broken journal never changes whether the PA welcomes
            pass


__all__ = ["AssistantWelcome", "JOURNAL_PREFIX", "WELCOME_LOCAL_MODE", "WELCOME_NOT_READY", "WELCOME_REQUESTERS",
           "WELCOME_SCHEMA_VERSION", "WELCOME_TURN_TEXT", "WelcomeRefused"]
