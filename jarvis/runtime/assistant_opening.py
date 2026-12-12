"""Maestro s'ouvre actif : la Voix s'active d'elle-même au lancement et le PA accueille (`docs/symphonia-assistant-mode.md` § 9.5).

Tâche maestro-hands-welcome-open-pages, Slice 03 (contrat C6, décisions Humain D2 et D3). Une tâche unique du
processus Voice, en mode assistant seulement, jamais après une bascule de pile (`switch_handoff`) :

1. attendre que la connexion de Core à Symphonia soit `ready` (`/v1/health` → `assistant.connection`), au plus
   `READY_TIMEOUT_S` ; au-delà, rien n'est ouvert (la page du Control Center demandera l'accueil, écrit) ;
2. lire `GET /v1/assistant/welcome` : une Voix de ce lancement s'est **déjà ouverte** (`voice_opened` : cette Voix est
   une Voix relancée) → rien, elle reste au repos. Un accueil déjà envoyé par la page (Voix encore en démarrage) ne
   retient jamais la première Voix : Maestro est actif dès l'ouverture (D3) ;
3. ouvrir la séance par le déclencheur `launch` (`PersistentVoiceRuntime.open_unattended`, au plus
   `OPEN_TIMEOUT_S`) : pas l'accueil figé de `voice_greeting.py` ;
4. attendre que l'ordonnanceur de parole soit abonné à `/v1/events` (Core ne rejoue rien : une parole publiée avant
   serait perdue), au plus `SUBSCRIBE_TIMEOUT_S` ;
5. demander l'accueil à Core (`POST /v1/assistant/welcome`, `requested_by: "voice"`, `voice_opened`). Il est demandé
   même si la séance ne s'est pas ouverte : la réponse du PA est alors écrite au Chat, pas dite. Si la page l'a déjà
   envoyé, Core répond `already_submitted` : pas de second accueil, la Voix reste ouverte.

Speech lié (Slice 11, `maestro-speech-owns-voice`) : l'étape 5 ne confie rien au PA. Core répond `opened_by_voice` : la Voix
accueille d'elle-même, à partir du contexte d'ouverture de son briefing ; la fonction n'attend JAMAIS le PA, et journalise
`voice.launch_opening.greeted` avec la durée du rattachement (`bind`, fin de l'ouverture de la séance) à la demande de parole
(`bind_to_request_ms`) ; le premier son se lit au journal de la voix (`voice.latency.output_first_write`, `work_id`
`speech_opening:<launch_id>`), jamais attendu ici. Speech non lié : l'accueil du PA d'aujourd'hui (`welcomed`).

Ne lève jamais (sauf annulation) : chaque issue est une ligne `voice.launch_opening.*` du journal, et la fonction rend
son code (`welcomed`, `welcome_already_sent`, `already_opened`, `not_ready`, …) pour les tests.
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
    if welcome.get("voice_opened") is True:
        trace("skipped", "Une Voix de ce lancement s'est déjà ouverte : cette Voix relancée reste au repos",
              reason="already_opened", launch_id=welcome.get("launch_id"), welcome_status=welcome.get("status"))
        return "already_opened"
    try:
        state = await asyncio.wait_for(voice.open_unattended("launch"), open_timeout_s)
        code = "launch_opening_not_opened"
    except TimeoutError:
        state, code = getattr(getattr(voice, "runtime", None), "state", None), "launch_opening_open_timeout"
    opened = state is VoiceLifecycleState.ACTIVE
    bound_at = loop.time()
    trace("opened" if opened else "not_opened",
          "Voix active sans geste" if opened else "La Voix ne s'est pas ouverte : l'accueil sera écrit, pas dit",
          level="info" if opened else "warning", state=getattr(state, "value", str(state)), waited_s=waited_s,
          **({} if opened else {"code": code}))
    subscribed = opened and await voice.speech_subscribed(subscribe_timeout_s)
    if opened and not subscribed:
        trace("not_subscribed", "Parole pas encore abonnée à Core : l'accueil risque de ne pas être dit",
              level="warning", code="launch_opening_not_subscribed", timeout_s=subscribe_timeout_s)
    try:
        answer = await core.request_assistant_welcome(requested_by="voice", voice_opened=opened)
    except Exception as exc:  # noqa: BLE001 - capture: said with Core's code; the page welcomes after its grace
        code = getattr(exc, "code", None) or "welcome_request_failed"
        trace("welcome_failed", "Accueil du PA non demandé", level="warning", code=code,
              exception_type=type(exc).__name__)
        return code
    outcome = str(answer.get("outcome") or "")
    # `already_submitted` : la page l'a envoyé avant que cette Voix écoute — écrit, pas dit ; aucun second accueil.
    trace("welcome_requested", "Accueil du PA demandé à Core", outcome=outcome, launch_id=answer.get("launch_id"),
          spoken=subscribed and outcome == "submitted", requested_by=answer.get("requested_by"),
          turn_id=answer.get("turn_id"))
    if outcome == "opened_by_voice":
        trace("greeted", "La Voix accueille d'elle-même à partir du contexte d'ouverture : aucun tour au PA",
              launch_id=answer.get("launch_id"), spoken=subscribed, opened_by=answer.get("opened_by"),
              bind_waited_s=round(bound_at - started, 2), bind_to_request_ms=round((loop.time() - bound_at) * 1000),
              work_id=f"speech_opening:{answer.get('launch_id')}", first_sound="voice.latency.output_first_write")
    codes = {"submitted": "welcomed", "opened_by_voice": "opened_by_voice", "already_submitted": "welcome_already_sent"}
    return codes.get(outcome, outcome or "welcome_unknown")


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
