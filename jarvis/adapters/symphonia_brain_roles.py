"""Rôles des cerveaux de Symphonia, lus et écrits par Core pour le graphe d'architecture de Maestro.

Tâche `maestro-brains-v1`, Slice 06 (`docs/architecture-graph.md` § 8, `docs/maestro-brains.md` § Graphe). Seul Core
tient le cookie de Symphonia (`SymphoniaConnection`, mémoire du processus, docs/symphonia-assistant-mode.md § 2) : le
Control Center lui demande donc les rôles par le protocole local (`jarvis/protocol/maestro_brain_routes.py`), et ce
relais les demande à Symphonia par la requête authentifiée **existante** de la connexion (`SymphoniaConnection.call`),
sans second client, sans cache (PM-D1 : Maestro ne garde rien qu'il peut relire).

| Opération | Symphonia (contrat `docs/concepts/maestro-brains.md`) |
| --- | --- |
| `read()` | `GET /api/maestro/brains` (§ 3.1), validée par `BrainsSnapshot.from_payload` puis rendue telle quelle |
| `update(role, body)` | `PUT /api/maestro/brains/<role>` (§ 8) ; Task passe par le service du PA côté Symphonia ; ensuite la connexion relit les rôles (`refresh_brains`) pour que la publication du rôle UI suive aussitôt |
| `activity(after)` | `GET /api/maestro/brains/activity?after=` (§ 6.1) |

Un refus est `BrainRolesRefused(code, status, message)` : le code de Symphonia tel quel, sa phrase à elle
(`SymphoniaCallError.message`), et seulement quand elle n'en donne pas celle de `maestro_brain_graph.refusal_words`.
Rien ici ne parle à la connexion de son état : un refus des rôles n'est jamais une panne du long-poll (même règle
que `refresh_brains`).
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
import re
from typing import Any, Protocol

from jarvis.domain.maestro_brain_graph import CONFIGURABLE_ROLES, refusal_words
from jarvis.domain.maestro_brains import BRAINS_PATH, BrainActivity, BrainsSnapshot
from jarvis.domain.symphonia_assistant import WireError

ACTIVITY_PATH = BRAINS_PATH + "/activity"
#: Champs qu'un rôle accepte (contrat § 8) : la forme seulement ; Symphonia revalide tout (`brain_update_invalid`).
UPDATE_FIELDS: Mapping[str, frozenset[str]] = {
    "speech": frozenset({"agent_id", "enabled", "settings", "subscriptions"}),
    "ui": frozenset({"agent_id", "enabled", "settings", "subscriptions"}),
    "task": frozenset({"agent_id", "previous_agent", "continuity", "settings"}),
}
_CURSOR = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
#: Refus de Symphonia dont le statut HTTP est relayé tel quel ; les autres échecs disent pourquoi Maestro n'a rien.
NOT_CONNECTED = "maestro_brains_not_connected"
UNREACHABLE = "maestro_brains_unreachable"
INVALID = "maestro_brains_invalid"
REQUEST_INVALID = "maestro_brains_request_invalid"
ACTIVITY_UNSUPPORTED = "maestro_brain_activity_unsupported"


class BrainRolesRefused(Exception):
    """Un échec dit à l'appelant : code stable, statut HTTP, phrase en français, sans secret."""

    def __init__(self, code: str, status: int, message: str) -> None:
        super().__init__(f"{code} ({status}): {message}")
        self.code, self.status, self.message = code, int(status), message


class AuthenticatedCall(Protocol):
    async def call(self, method: str, path: str, *, operation: str, json_body: object | None = None,
                   params: Mapping[str, str] | None = None, timeout_s: float | None = None) -> dict[str, Any]: ...

    async def refresh_brains(self) -> Any: ...


class SymphoniaBrainRoles:
    """Relais de Core vers les rôles des cerveaux de Symphonia, sur la connexion authentifiée existante."""

    def __init__(self, connection: AuthenticatedCall, *, journal: Any = None, timeout_s: float = 8.0) -> None:
        self.connection, self.journal, self.timeout_s = connection, journal, float(timeout_s)
        self._activity_problem: str | None = None

    async def read(self) -> dict[str, Any]:
        payload = await self._call("GET", BRAINS_PATH, operation="brains_graph_read")
        try:
            BrainsSnapshot.from_payload(payload)
        except WireError as exc:
            self._emit("brains.graph_read_invalid", "rôles de Symphonia hors contrat", level="error",
                       data={"code": exc.code, "error": str(exc)[:300]})
            raise BrainRolesRefused(INVALID, 502, refusal_words(INVALID)) from exc
        return payload

    async def update(self, role: str, body: object) -> dict[str, Any]:
        if role not in CONFIGURABLE_ROLES:
            raise BrainRolesRefused("brain_role_not_configurable" if role == "voice" else "brain_role_unknown",
                                    400 if role == "voice" else 404,
                                    refusal_words("brain_role_not_configurable" if role == "voice"
                                                  else "brain_role_unknown"))
        if not isinstance(body, Mapping) or not body or set(body) - UPDATE_FIELDS[role]:
            raise BrainRolesRefused(REQUEST_INVALID, 400, "Corps refusé : champs permis pour ce rôle : "
                                    + ", ".join(sorted(UPDATE_FIELDS[role])) + ".")
        fields = sorted(body)
        try:
            answer = await self._call("PUT", f"{BRAINS_PATH}/{role}", operation="brains_graph_update",
                                      json_body=dict(body))
        except BrainRolesRefused as refused:
            self._emit("brains.graph_update_refused", "changement de rôle refusé par Symphonia", level="warning",
                       data={"role": role, "fields": fields, "code": refused.code, "status": refused.status})
            raise
        brain = answer.get("brain") if isinstance(answer, Mapping) else None
        self._emit("brains.graph_updated", "rôle de Symphonia changé depuis le graphe de Maestro",
                   data={"role": role, "fields": fields, "changed": answer.get("changed"),
                         "state": brain.get("state") if isinstance(brain, Mapping) else None,
                         "agent_key": brain.get("agent_key") if isinstance(brain, Mapping) else None,
                         "subscriptions_error": (answer.get("subscriptions_error") or {}).get("code")
                         if isinstance(answer.get("subscriptions_error"), Mapping) else None})
        # La publication du rôle UI (propriétaire de l'écran) suit tout de suite, pas au prochain rafraîchissement.
        await self.connection.refresh_brains()
        return answer

    async def activity(self, after: str | None) -> dict[str, Any]:
        if after is not None and not _CURSOR.fullmatch(after):
            raise BrainRolesRefused(REQUEST_INVALID, 400, "Le curseur « after » doit être un activity_id.")
        try:
            payload = await self._call("GET", ACTIVITY_PATH, operation="brains_activity",
                                       params={"after": after} if after else None)
        except BrainRolesRefused as refused:
            if refused.status == 404 and refused.code in ("not_found", "http_404"):
                refused = BrainRolesRefused(ACTIVITY_UNSUPPORTED, 501, "Ce Symphonia ne sert pas encore le fil "
                                            "d'activité des cerveaux : le graphe montre l'état sans pulsations.")
            self._activity_status(refused.code)
            raise refused from None
        try:
            if not isinstance(payload.get("activities"), list) or not isinstance(payload.get("reset"), bool):
                raise WireError("activity feed must carry activities and reset")
            activities = [BrainActivity.from_payload(item) for item in payload["activities"]]
            latest = payload.get("latest")
            if latest is not None and not (isinstance(latest, str) and _CURSOR.fullmatch(latest)):
                raise WireError("activity feed latest must be an activity_id")
        except WireError as exc:
            self._activity_status(INVALID)
            raise BrainRolesRefused(INVALID, 502, refusal_words(INVALID)) from exc
        self._activity_status(None)
        return {"ok": True, "activities": payload["activities"], "latest": latest, "reset": payload["reset"],
                "count": len(activities)}

    # -- internes

    async def _call(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        from jarvis.adapters.symphonia_brain import SymphoniaCallError

        try:
            return await asyncio.wait_for(self.connection.call(method, path, timeout_s=self.timeout_s, **kwargs),
                                          timeout=self.timeout_s + 2.0)
        except asyncio.CancelledError:
            raise
        except TimeoutError as exc:
            raise BrainRolesRefused(UNREACHABLE, 504, f"Symphonia n'a pas répondu en {self.timeout_s:.0f} s.") from exc
        except SymphoniaCallError as error:
            if error.code == "maestro_no_session_cookie":
                raise BrainRolesRefused(NOT_CONNECTED, 503, "Core n'est pas encore connecté à Symphonia (lien de "
                                        "connexion en attente) : les rôles ne peuvent pas être lus.") from None
            if error.transport or error.status is None:
                raise BrainRolesRefused(UNREACHABLE, 503, refusal_words(UNREACHABLE)) from None
            # La phrase de Symphonia d'abord (elle sait pourquoi elle refuse) ; la table locale seulement sans phrase.
            raise BrainRolesRefused(error.code, error.status, error.message or refusal_words(error.code)) from None

    def _activity_status(self, problem: str | None) -> None:
        """Le fil est sondé toutes les quelques secondes : un problème est dit une fois par série, son retour aussi."""
        if problem == self._activity_problem:
            return
        previous, self._activity_problem = self._activity_problem, problem
        if problem is None:
            self._emit("brains.activity_recovered", "fil d'activité des cerveaux relu", data={"previous": previous})
        else:
            self._emit("brains.activity_unavailable", "fil d'activité des cerveaux illisible", level="warning",
                       data={"code": problem})

    def _emit(self, kind: str, message: str, *, level: str = "info", data: Mapping[str, object] | None = None) -> None:
        if self.journal is None:
            return
        try:
            self.journal.emit("core.brain.symphonia." + kind, message, level=level, data=dict(data or {}))
        except Exception:  # noqa: BLE001
            pass  # argued: the journal is evidence, never authority over a relayed answer


__all__ = ["ACTIVITY_PATH", "BrainRolesRefused", "SymphoniaBrainRoles", "UPDATE_FIELDS"]
