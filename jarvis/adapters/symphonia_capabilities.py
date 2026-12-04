"""Capacités locales du mode assistant Symphonia : le manifeste borné et son exécuteur (`docs/symphonia-assistant-mode.md` § 10).

Le PA de Symphonia peut demander à Jarvis d'exécuter une capacité locale (`maestro.<nom>`, contrat Symphonia § 8). Ce
module dit LESQUELLES et COMMENT, et rien d'autre :

- **Liste blanche explicite** (`ALLOWLIST`). Une capacité = une action native de `CoreToolRouter` classée
  `ActionImpact.READ_ONLY` par `V2ActionBroker` (règle PM-D4 amendée), avec un schéma d'entrée typé, un exemple de sortie
  fidèle à ce que l'action rend, et un `side_effect: read`. Aucun nom d'outil n'est relayé tel quel : un nom absent de la
  liste est `unavailable`, jamais exécuté. Ni shell, ni fichier, ni DOM, ni « appeler n'importe quoi ».
- **Le chemin d'exécution est celui de Jarvis.** Chaque action passe par `CoreToolRouter.call` (le routeur EN PROCESSUS
  de Core, celui de `POST /v1/tools/call`) : sa politique décide. `confirm` n'est jamais accordé à distance (la demande
  de confirmation en attente est retirée par un « non », puis `denied`) ; `clarify` et `deny` sont `denied`.
- **Résultat typé, jamais fabriqué.** Chaque issue devient un `ActionResult` (`ok` / `error` / `denied` /
  `unavailable`) avec un code stable et une phrase que le PA peut redire ; une exception inattendue est `error`
  `local_capability_failed`, journalisée avec son type.

V1 : seule `memory_search` est offerte. `calendar_list` / `calendar_get` / `drive_search` / `drive_get` / `drive_read`
(aussi `READ_ONLY`) sont laissées hors de la liste : sans identifiants Google, l'agenda de Core est un agenda de repli
en mémoire (un succès vide y serait un mensonge) et Drive répond « Aucun Google Drive n'est configuré ». Les ajouter est
une entrée de `ALLOWLIST` plus un test, le jour où leurs identifiants sont prouvés.

**Exception étroite : `barehands`** (contrat C3 de maestro-hands-welcome-open-pages, décision Humain D4). Une seule
capacité hors lecture, classe `side_effect: local_control` (réversible, sans donnée de la personne, n'agit que sur cet
ordinateur) : activer Bare Hands ou le mettre en veille, sur demande explicite de la personne. Elle ne passe pas par
`CoreToolRouter` (ce n'est pas un outil du cerveau) mais par un pilote injecté (`BarehandsControl`, implanté par
`jarvis/adapters/barehands_capability.py` : Core → Control Center en boucle locale) ; annoncée seulement quand ce
pilote est branché et que les modèles MediaPipe sont installés. Elle ne produit jamais un clic (H5 : le flux de la main
n'a qu'un écrivain, la page du Control Center).

Le cycle de vie (tâche par action, échéance, annulation à la déconnexion, envoi du résultat) appartient à
`SymphoniaConnection` (`jarvis/adapters/symphonia_brain.py`) ; ce module ne fait pas d'E/S réseau (le pilote
`barehands`, injecté, en fait).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from jarvis.domain.memory import MAX_QUERY_CHARS, MemoryErrorCode, MemoryStoreError
from jarvis.domain.symphonia_assistant import (
    ActionError,
    ActionRequest,
    ActionResult,
    ActionStatus,
    CapabilityDescriptor,
    SideEffect,
    WireError,
)

#: Codes que Jarvis pose sur un résultat refusé (`error.code`, contrat Symphonia § 8.2) : stables, lus par le PA.
CODE_UNKNOWN = "maestro_capability_unknown"
CODE_INVALID_ARGUMENTS = "invalid_arguments"
CODE_CONFIRMATION_REQUIRED = "jarvis_confirmation_required"
CODE_CLARIFY = "jarvis_policy_clarify"
CODE_DENIED = "jarvis_policy_denied"
CODE_FAILED = "local_capability_failed"
CODE_RESULT_TOO_LARGE = "result_too_large"
#: Code de `CoreToolRouter` quand Core n'a pas de mémoire : la capacité ne peut pas s'exécuter maintenant.
MEMORY_UNAVAILABLE = MemoryErrorCode.UNAVAILABLE.value

MEMORY_SEARCH_LIMIT = 8
MEMORY_SEARCH_DEFAULT_LIMIT = 6


class CoreTools(Protocol):
    """Ce que l'exécuteur lit de `CoreToolRouter` (`jarvis/core/v2_tools.py`) : l'adaptateur n'importe pas `core`."""

    @property
    def memory_available(self) -> bool: ...

    def open_memory_turn(self) -> None: ...

    async def call(self, name: str, arguments: dict[str, object], *,
                   conversation_id: str | None) -> dict[str, object]: ...

    async def resolve_confirmation(self, action_id: str, text: str) -> dict[str, object]: ...


Emit = Callable[..., None]


class BarehandsControl(Protocol):
    """Ce que l'exécuteur lit du pilote Bare Hands (`ControlCenterBarehands`) : l'adaptateur n'importe pas aiohttp."""

    def available(self) -> bool: ...

    async def run(self, action: str) -> ActionResult: ...


@dataclass(frozen=True, slots=True)
class LocalCapability:
    """Une entrée de la liste blanche : ce que le PA voit (`descriptor`) et l'action de Core qui l'exécute (`action`)."""

    descriptor: CapabilityDescriptor
    #: Le nom de l'action `CoreToolRouter` / `V2ActionBroker` (une politique `READ_ONLY`, test à l'appui).
    action: str
    #: Arguments reçus -> arguments du routeur ; `ValueError` pour tout écart (politique locale, en plus du schéma).
    arguments: Callable[[Mapping[str, Any]], dict[str, object]]
    #: Réponse exécutée du routeur -> le résultat typé que le descripteur promet.
    result: Callable[[Mapping[str, object]], Any]
    #: Vrai quand l'action peut s'exécuter dans CE Core (une capacité impossible n'est pas annoncée).
    available: Callable[[CoreTools], bool]


def _memory_search_arguments(raw: Mapping[str, Any]) -> dict[str, object]:
    unknown = sorted(set(raw) - {"query", "limit"})
    if unknown:
        raise ValueError(f"unknown argument {unknown[0]!r}")
    query = raw.get("query")
    if not isinstance(query, str) or not query.strip():
        raise ValueError("query must be a non-empty string")
    if len(query) > MAX_QUERY_CHARS:
        raise ValueError(f"query must be at most {MAX_QUERY_CHARS} characters")
    limit = raw.get("limit", MEMORY_SEARCH_DEFAULT_LIMIT)
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MEMORY_SEARCH_LIMIT:
        raise ValueError(f"limit must be an integer between 1 and {MEMORY_SEARCH_LIMIT}")
    return {"query": query.strip(), "limit": limit}


def _memory_search_result(answer: Mapping[str, object]) -> dict[str, object]:
    return {"items": list(answer.get("items") or []), "degraded": list(answer.get("degraded") or []),
            "calls_left": answer.get("calls_left", 0)}


MEMORY_SEARCH = LocalCapability(
    descriptor=CapabilityDescriptor(
        name="memory_search",
        title="Chercher dans la mémoire de Maestro",
        description=(
            "Cherche dans la mémoire à long terme de Maestro, sur l'ordinateur de la personne : les notes qu'elle y a "
            "gardées (faits, préférences, décisions, contexte). Rend au plus 8 notes classées, chacune avec son titre "
            "et son texte (tronqué). Lecture seule. Au plus 3 recherches mémoire par tour : au-delà Maestro refuse "
            "(memory_tool_budget_exceeded). Un « degraded » non vide signale une recherche partielle, jamais « rien "
            "trouvé »."
        ),
        side_effect=SideEffect.READ,
        input_schema={
            "type": "object",
            "properties": {
                "query": {"type": "string", "minLength": 1, "maxLength": MAX_QUERY_CHARS,
                          "description": "Les mots cherchés, dans la langue de la personne (« dentiste rendez-vous »)."},
                "limit": {"type": "integer", "minimum": 1, "maximum": MEMORY_SEARCH_LIMIT,
                          "description": f"Nombre maximal de notes rendues ({MEMORY_SEARCH_DEFAULT_LIMIT} par défaut)."},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
        output_example={
            "items": [{"id": "mem_7f3a9c21", "title": "Préférence de café",
                       "text": "La personne prend son café sans sucre, avec un nuage de lait.",
                       "level": "L1", "retention": "long_term_memory", "source": "long_term_memory/mem_7f3a9c21",
                       "revision": 1, "why": "lexical #1"}],
            "degraded": [],
            "calls_left": 2,
        },
        timeout_seconds=20,
    ),
    action="memory_search",
    arguments=_memory_search_arguments,
    result=_memory_search_result,
    available=lambda tools: bool(tools.memory_available),
)

#: LA liste blanche V1 (§ 10). Rien d'autre n'est annoncé ni exécuté.
ALLOWLIST: tuple[LocalCapability, ...] = (MEMORY_SEARCH,)

#: Les actions du PA sur Bare Hands (`input_schema.action`) : la main pilote, ou la caméra reste prête sans piloter.
BAREHANDS_ACTIONS: tuple[str, ...] = ("activate", "sleep")

#: La capacité `barehands` (contrat C3) : descripteur identique à la fixture partagée
#: `tests/fixtures/symphonia_assistant/capability_barehands.json` (= `capability_barehands.json` côté Symphonia).
BAREHANDS = CapabilityDescriptor(
    name="barehands",
    title="Bare Hands, piloter à la main",
    description=(
        "Active ou met en veille Bare Hands sur l'ordinateur de la personne : la caméra de Maestro suit sa main, qui "
        "pilote alors l'interface de Symphonia (pointer, clic gauche, clic droit, glisser). À n'appeler que lorsque la "
        "personne le demande (« active les mains », « mets les mains en veille »)."
    ),
    side_effect=SideEffect.LOCAL_CONTROL,
    input_schema={
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": list(BAREHANDS_ACTIONS),
                       "description": "activate : la main pilote ; sleep : la caméra reste prête, la main ne pilote plus"},
        },
        "required": ["action"],
        "additionalProperties": False,
    },
    output_example={"lifecycle": "active", "target": "symphonia"},
    timeout_seconds=10,
)


def _barehands_action(raw: Mapping[str, Any]) -> str:
    unknown = sorted(set(raw) - {"action"})
    if unknown:
        raise ValueError(f"unknown argument {unknown[0]!r}")
    action = raw.get("action")
    if action not in BAREHANDS_ACTIONS:
        raise ValueError(f"action must be one of {', '.join(BAREHANDS_ACTIONS)}")
    return str(action)


def _refused(status: ActionStatus, code: str, message: str) -> ActionResult:
    return ActionResult(status, error=ActionError(code, message[:600]))


class LocalCapabilityExecutor:
    """Exécute UNE action du PA par `CoreToolRouter` et rend son `ActionResult`. Sans E/S réseau ni état partagé, sauf
    le tour mémoire courant (un tour neuf du PA ouvre un budget d'outils mémoire neuf, `CoreToolRouter.open_memory_turn`)."""

    def __init__(self, tools: CoreTools, *, emit: Emit, allowlist: tuple[LocalCapability, ...] = ALLOWLIST,
                 barehands: BarehandsControl | None = None) -> None:
        self._tools = tools
        self._emit = emit
        self._allowlist = {capability.descriptor.name: capability for capability in allowlist}
        self._barehands = barehands
        self._memory_turn: object = object()  # aucun tour encore : le premier ouvre le budget

    def _barehands_available(self) -> bool:
        if self._barehands is None:
            return False
        try:
            return bool(self._barehands.available())
        except OSError as exc:  # le dossier des modèles illisible : la capacité n'est pas annoncée, et on le dit
            self._emit("action.barehands_unavailable", "Bare Hands non annoncé : assets illisibles", level="warning",
                       data={"exception_type": type(exc).__name__})
            return False

    def manifest(self) -> tuple[CapabilityDescriptor, ...]:
        """Le Maestro Capability Manifest de CE Core : les entrées de la liste blanche qui peuvent s'exécuter ici,
        puis `barehands` quand son pilote est branché et que Bare Hands peut exister (assets MediaPipe présents)."""

        listed = tuple(c.descriptor for c in self._allowlist.values() if c.available(self._tools))
        return listed + ((BAREHANDS,) if self._barehands_available() else ())

    async def execute(self, action: ActionRequest) -> ActionResult:
        if action.capability == BAREHANDS.name:
            return await self._execute_barehands(action)
        capability = self._allowlist.get(action.capability)
        if capability is None or not capability.available(self._tools):
            return _refused(ActionStatus.UNAVAILABLE, CODE_UNKNOWN,
                            "Maestro ne propose pas cette capacité locale dans cette session.")
        try:
            arguments = capability.arguments(action.arguments)
        except ValueError as exc:
            return _refused(ActionStatus.ERROR, CODE_INVALID_ARGUMENTS, f"Arguments refusés par Maestro : {exc}")
        if action.turn_id != self._memory_turn:
            self._memory_turn = action.turn_id
            self._tools.open_memory_turn()
        try:
            answer = await self._tools.call(capability.action, arguments, conversation_id=None)
        except asyncio.CancelledError:
            raise
        except MemoryStoreError as exc:
            return self._memory_refusal(exc)
        except (ValueError, KeyError) as exc:
            # Refus de l'action elle-même (« query has no searchable word », identifiant inconnu) : dit tel quel.
            return _refused(ActionStatus.ERROR, CODE_INVALID_ARGUMENTS, f"Maestro n'a pas pu exécuter : {exc}")
        # argued: any other failure is a Jarvis defect; it becomes a typed `error` here and its type is journaled
        except Exception as exc:  # noqa: BLE001
            self._emit("action.failed", "capacité locale en échec : défaut de Jarvis", level="error",
                       data={"action_id": action.action_id, "capability": action.capability,
                             "exception_type": type(exc).__name__})
            return _refused(ActionStatus.ERROR, CODE_FAILED,
                            f"La capacité locale a échoué dans Maestro ({type(exc).__name__}).")
        return await self._settle(capability, answer)

    async def _execute_barehands(self, action: ActionRequest) -> ActionResult:
        """`barehands` (contrat C3) : arguments fermés, puis le pilote ; la politique locale décide, rien à distance."""

        if self._barehands is None or not self._barehands_available():
            return _refused(ActionStatus.UNAVAILABLE, CODE_UNKNOWN,
                            "Maestro ne propose pas cette capacité locale dans cette session.")
        try:
            wanted = _barehands_action(action.arguments)
        except ValueError as exc:
            return _refused(ActionStatus.ERROR, CODE_INVALID_ARGUMENTS, f"Arguments refusés par Maestro : {exc}")
        try:
            return await self._barehands.run(wanted)
        except asyncio.CancelledError:
            raise
        # argued: the driver maps every expected failure itself; anything left is a Jarvis defect, typed and journaled
        except Exception as exc:  # noqa: BLE001
            self._emit("action.failed", "capacité locale en échec : défaut de Jarvis", level="error",
                       data={"action_id": action.action_id, "capability": action.capability,
                             "exception_type": type(exc).__name__})
            return _refused(ActionStatus.ERROR, CODE_FAILED,
                            f"La capacité locale a échoué dans Maestro ({type(exc).__name__}).")

    async def _settle(self, capability: LocalCapability, answer: Mapping[str, object]) -> ActionResult:
        """La décision du routeur (`V2ActionBroker`) -> le résultat typé. Une confirmation n'est jamais accordée d'ici."""

        disposition = answer.get("disposition")
        message = answer.get("message") if isinstance(answer.get("message"), str) else None
        if disposition == "execute" and answer.get("executed") is True:
            try:
                return ActionResult(ActionStatus.OK, capability.result(answer))
            except WireError:
                return _refused(ActionStatus.ERROR, CODE_RESULT_TOO_LARGE,
                                "Le résultat dépasse la taille qu'une action Maestro peut rendre.")
        if disposition == "confirm":
            pending = answer.get("action_id")
            if isinstance(pending, str):
                # La demande de confirmation que le routeur garde est retirée (un « non ») : rien ne reste exécutable.
                await self._tools.resolve_confirmation(pending, "non")
            return _refused(ActionStatus.DENIED, CODE_CONFIRMATION_REQUIRED,
                            "Maestro exige une confirmation de la personne sur son ordinateur pour cette action ; "
                            "elle n'est pas accordée à distance.")
        if disposition == "clarify":
            return _refused(ActionStatus.DENIED, CODE_CLARIFY, "Maestro demande une précision : arguments incomplets.")
        if answer.get("code") == MEMORY_UNAVAILABLE:
            return _refused(ActionStatus.UNAVAILABLE, MEMORY_UNAVAILABLE, message or "La mémoire de Maestro est indisponible.")
        return _refused(ActionStatus.DENIED, CODE_DENIED, message or "La politique locale de Maestro a refusé cette action.")

    @staticmethod
    def _memory_refusal(exc: MemoryStoreError) -> ActionResult:
        budget = getattr(exc, "tool_code", None)
        if isinstance(budget, str):  # `MemoryToolBudgetError` : la règle du cerveau (3 appels par tour) a dit non
            return _refused(ActionStatus.DENIED, budget, str(getattr(exc, "tool_message", exc.message)))
        if exc.code is MemoryErrorCode.SCOPE_DENIED:
            return _refused(ActionStatus.DENIED, exc.code.value, exc.message)
        if exc.code in (MemoryErrorCode.UNAVAILABLE, MemoryErrorCode.DEGRADED):
            return _refused(ActionStatus.UNAVAILABLE, exc.code.value, exc.message)
        return _refused(ActionStatus.ERROR, exc.code.value, exc.message)


__all__ = [
    "ALLOWLIST", "BAREHANDS", "BAREHANDS_ACTIONS", "BarehandsControl", "CODE_CLARIFY", "CODE_CONFIRMATION_REQUIRED", "CODE_DENIED", "CODE_FAILED", "CODE_INVALID_ARGUMENTS",
    "CODE_RESULT_TOO_LARGE", "CODE_UNKNOWN", "CoreTools", "LocalCapability", "LocalCapabilityExecutor", "MEMORY_SEARCH",
]
