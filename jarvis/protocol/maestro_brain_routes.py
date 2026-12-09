"""Routes HTTP de Core : rôles des cerveaux de Symphonia pour le graphe de Maestro (maestro-brains-v1, Slice 06).

Servies par `LocalProtocolServer` (jeton porteur exigé par son middleware) ; logique dans
`jarvis/adapters/symphonia_brain_roles.py`. Le Control Center les relaie sous `/api/maestro/brains*`
(`jarvis/runtime/maestro_brains_http.py`). Contrat : `docs/architecture-graph.md` § 8.

| Méthode | Route | Réponse |
| --- | --- | --- |
| GET | `/v1/maestro/brains` | la lecture de Symphonia (`GET /api/maestro/brains`), validée, telle quelle |
| PUT | `/v1/maestro/brains/{role}` | `{agent_id?, enabled?, settings?, …}` → la réponse de Symphonia (`{ok, brain, changed…}`) |
| GET | `/v1/maestro/brains/activity?after=` | le fil d'activité (`{ok, activities, latest, reset, count}`) |

Refus : `{"error": {"code", "message"}}` avec le statut du code — `maestro_brains_local_mode` 409 (Core en mode local),
`maestro_brains_not_connected` 503, `maestro_brains_unreachable` 503/504, `maestro_brains_invalid` 502,
`maestro_brains_request_invalid` 400, les codes de Symphonia avec leur statut (`brain_agent_not_found` 404…).
"""

from __future__ import annotations

import json
from typing import Any

from aiohttp import web

from jarvis.adapters.symphonia_brain_roles import REQUEST_INVALID, BrainRolesRefused, SymphoniaBrainRoles

MAX_BODY_BYTES = 32 * 1024  # la borne du PUT côté Symphonia (`MAX_BRAIN_UPDATE_BYTES`)
LOCAL_MODE = "maestro_brains_local_mode"


def _refusal(code: str, status: int, message: str) -> web.Response:
    return web.json_response({"error": {"code": code, "message": message}}, status=status)


class MaestroBrainProtocolRoutes:
    def __init__(self, roles: SymphoniaBrainRoles | None) -> None:
        self.roles = roles

    def routes(self) -> list[web.RouteDef]:
        return [web.get("/v1/maestro/brains", self.read), web.get("/v1/maestro/brains/activity", self.activity),
                web.put("/v1/maestro/brains/{role}", self.update)]

    async def read(self, _request: web.Request) -> web.Response:
        return await self._answer(lambda roles: roles.read())

    async def activity(self, request: web.Request) -> web.Response:
        after = request.query.get("after") or None
        return await self._answer(lambda roles: roles.activity(after))

    async def update(self, request: web.Request) -> web.Response:
        if request.content_length is not None and request.content_length > MAX_BODY_BYTES:
            return _refusal(REQUEST_INVALID, 400, "Corps de requête trop long.")
        try:
            body: Any = json.loads(await request.text() or "null")
        except ValueError:
            return _refusal(REQUEST_INVALID, 400, "Corps JSON illisible.")
        role = request.match_info["role"]
        return await self._answer(lambda roles: roles.update(role, body))

    async def _answer(self, operation) -> web.Response:  # noqa: ANN001 - `operation(roles)` est une coroutine
        if self.roles is None:
            return _refusal(LOCAL_MODE, 409, "Mode local : Core n'est pas branché sur Symphonia, aucun rôle de cerveau.")
        try:
            return web.json_response(await operation(self.roles))
        except BrainRolesRefused as refused:
            return _refusal(refused.code, refused.status, refused.message)


__all__ = ["LOCAL_MODE", "MaestroBrainProtocolRoutes", "SymphoniaBrainRoles"]
