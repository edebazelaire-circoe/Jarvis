"""Maestro s'ouvre actif : la Voix s'active d'elle-même au lancement et le PA accueille (`docs/symphonia-assistant-mode.md` § 9.5).

Tâche maestro-hands-welcome-open-pages, Slice 03 (contrat C6, décisions Humain D2 et D3). Une tâche unique du
processus Voice, en mode assistant seulement, jamais après une bascule de pile (`switch_handoff`) :

1. attendre que la connexion de Core à Symphonia soit `ready` (`/v1/health` → `assistant.connection`), au plus
   `READY_TIMEOUT_S` ; au-delà, rien n'est ouvert (la page du Control Center demandera l'accueil, écrit) ;
2. lire `GET /v1/assistant/welcome` : un accueil déjà parti pour ce lancement (Voix redémarrée, page qui l'a demandé
   faute de Voix) → rien, la Voix reste au repos ;
3. ouvrir la séance par le déclencheur `launch` (`PersistentVoiceRuntime.open_unattended`, au plus
   `OPEN_TIMEOUT_S`) : pas l'accueil figé de `voice_greeting.py` ;
4. attendre que l'ordonnanceur de parole soit abonné à `/v1/events` (Core ne rejoue rien : une parole publiée avant
   serait perdue), au plus `SUBSCRIBE_TIMEOUT_S` ;
5. demander l'accueil à Core (`POST /v1/assistant/welcome`, `requested_by: "voice"`). Il est demandé même si la
   séance ne s'est pas ouverte : la réponse du PA est alors écrite au Chat, pas dite.

Ne lève jamais (sauf annulation) : chaque issue est une ligne `voice.launch_opening.*` du journal, et la fonction rend
son code (`welcomed`, `already_welcomed`, `not_ready`, …) pour les tests.
"""

from __future__ import annotations

import asyncio
from typing import Any

from jarvis.domain.v2 import VoiceLifecycleState

#: Borne de l'attente de `ready` (contrat C6) : la connexion est d'habitude prête quelques secondes après la Voix.
READY_TIMEOUT_S = 90.0
READY_POLL_S = 1.0
#: Borne de l'ouverture elle-même (fournisseur, micro) : au-delà, l'accueil est demandé quand même, écrit.
OPEN_TIMEOUT_S = 60.0
#: Borne de l'attente de l'abonnement de l'ordonnanceur de parole après l'ouverture.
SUBSCRIBE_TIMEOUT_S = 10.0
JOURNAL_PREFIX = "voice.launch_opening."


async def open_on_launch(voice: Any, core: Any, journal: Any, *, ready_timeout_s: float = READY_TIMEOUT_S,
                         poll_s: float = READY_POLL_S, open_timeout_s: float = OPEN_TIMEOUT_S,
                         subscribe_timeout_s: float = SUBSCRIBE_TIMEOUT_S) -> str:
    """Les cinq étapes de l'en-tête ; rend le code de l'issue."""

    def trace(kind: str, message: str, *, level: str = "info", **data: object) -> None:
        if journal is not None:
            journal.emit(JOURNAL_PREFIX + kind, message, level=level, data=data)

    loop = asyncio.get_running_loop()
    started = loop.time()
    trace("waiting", "Maestro s'ouvre actif : attente de la connexion à Symphonia", ready_timeout_s=ready_timeout_s)
    connection = await _wait_ready(core, trace, started=started, ready_timeout_s=ready_timeout_s, poll_s=poll_s)
    waited_s = round(loop.time() - started, 1)
    if connection != "ready":
        trace("not_ready", "Connexion à Symphonia pas prête à temps : la Voix reste au repos, sans accueil dit",
              level="warning", code="launch_opening_not_ready", connection=connection, waited_s=waited_s)
        return "not_ready"
    try:
        welcome = await core.assistant_welcome_status()
    except Exception as exc:  # noqa: BLE001 - capture: said, and the voice stays as it is (the page still welcomes)
        trace("welcome_status_failed", "État de l'accueil illisible : la Voix ne s'ouvre pas d'elle-même",
              level="warning", code=getattr(exc, "code", None) or "welcome_status_failed",
              exception_type=type(exc).__name__)
        return "welcome_status_failed"
    if welcome.get("status") != "pending":
        trace("skipped", "Accueil déjà parti pour ce lancement : la Voix reste au repos", reason="already_welcomed",
              launch_id=welcome.get("launch_id"), requested_by=welcome.get("requested_by"))
        return "already_welcomed"
    try:
        state = await asyncio.wait_for(voice.open_unattended("launch"), open_timeout_s)
        code = "launch_opening_not_opened"
    except TimeoutError:
        state, code = getattr(getattr(voice, "runtime", None), "state", None), "launch_opening_open_timeout"
    opened = state is VoiceLifecycleState.ACTIVE
    trace("opened" if opened else "not_opened",
          "Voix active sans geste" if opened else "La Voix ne s'est pas ouverte : l'accueil sera écrit, pas dit",
          level="info" if opened else "warning", state=getattr(state, "value", str(state)), waited_s=waited_s,
          **({} if opened else {"code": code}))
    subscribed = opened and await voice.speech_subscribed(subscribe_timeout_s)
    if opened and not subscribed:
        trace("not_subscribed", "Parole pas encore abonnée à Core : l'accueil risque de ne pas être dit",
              level="warning", code="launch_opening_not_subscribed", timeout_s=subscribe_timeout_s)
    try:
        answer = await core.request_assistant_welcome(requested_by="voice")
    except Exception as exc:  # noqa: BLE001 - capture: said with Core's code; the page welcomes after its grace
        code = getattr(exc, "code", None) or "welcome_request_failed"
        trace("welcome_failed", "Accueil du PA non demandé", level="warning", code=code,
              exception_type=type(exc).__name__)
        return code
    outcome = str(answer.get("outcome") or "")
    trace("welcome_requested", "Accueil du PA demandé à Core", outcome=outcome, launch_id=answer.get("launch_id"),
          spoken=subscribed, turn_id=answer.get("turn_id"))
    return "welcomed" if outcome == "submitted" else outcome or "welcome_unknown"


async def _wait_ready(core: Any, trace, *, started: float, ready_timeout_s: float, poll_s: float) -> str | None:
    """`assistant.connection` de `/v1/health` jusqu'à `ready` ou la borne ; Core injoignable dit une fois par série."""

    loop = asyncio.get_running_loop()
    connection: str | None = None
    failing = False
    while True:
        try:
            health = await core.health()
        except Exception as exc:  # noqa: BLE001 - capture: Core may still be starting; said once per episode
            if not failing:
                trace("health_unreachable", "Core ne répond pas encore : nouvel essai", level="warning",
                      code="core_unreachable", exception_type=type(exc).__name__)
            failing = True
        else:
            failing = False
            block = health.get("assistant") if isinstance(health, dict) else None
            connection = block.get("connection") if isinstance(block, dict) else None
            if connection == "ready":
                return connection
        if loop.time() - started >= ready_timeout_s:
            return connection
        await asyncio.sleep(poll_s)


__all__ = ["JOURNAL_PREFIX", "OPEN_TIMEOUT_S", "READY_TIMEOUT_S", "SUBSCRIBE_TIMEOUT_S", "open_on_launch"]
