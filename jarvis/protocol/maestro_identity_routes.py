"""Routes HTTP de Core : identité de Maestro détenue par Symphonia (lue par Voice et le Control Center).

| Méthode | Route | Réponse |
| --- | --- | --- |
| GET | `/v1/maestro/identity` | `GET /api/maestro/identity` de Symphonia (après migration), plus `migration_error` éventuel |
| PUT | `/v1/maestro/identity` | `{addition? , live_voice?, custom_voices?, expected_revision?}` → la réponse de Symphonia |

Refus : `{"error": {"code", "message"}}` avec le statut du code ; Core en mode local : 409
`maestro_identity_local_mode`.
"""

from __future__ import annotations

import json
from typing import Any

from aiohttp import web

from jarvis.domain.maestro_identity import LOCAL_MODE, REQUEST_INVALID, MaestroIdentityUnavailable

MAX_BODY_BYTES = 512 * 1024  # la borne du PUT côté Symphonia


def _refusal(code: str, status: int, message: str) -> web.Response:
    return web.json_response({"error": {"code": code, "message": message}}, status=status)


class MaestroIdentityProtocolRoutes:
    def __init__(self, identity: Any) -> None:
        self.identity = identity

    def routes(self) -> list[web.RouteDef]:
        return [web.get("/v1/maestro/identity", self.read), web.put("/v1/maestro/identity", self.update)]

    async def read(self, _request: web.Request) -> web.Response:
        return await self._answer(lambda identity: identity.read())

    async def update(self, request: web.Request) -> web.Response:
        if request.content_length is not None and request.content_length > MAX_BODY_BYTES:
            return _refusal(REQUEST_INVALID, 400, "Corps de requête trop long.")
        try:
            body: Any = json.loads(await request.text() or "null")
        except ValueError:
            return _refusal(REQUEST_INVALID, 400, "Corps JSON illisible.")
        return await self._answer(lambda identity: identity.update(body))

    async def _answer(self, operation) -> web.Response:  # noqa: ANN001 - `operation(identity)` est une coroutine
        if self.identity is None:
            return _refusal(LOCAL_MODE, 409, "Mode local : Core n'est pas branché sur Symphonia.")
        try:
            return web.json_response(await operation(self.identity))
        except MaestroIdentityUnavailable as refused:
            return _refusal(refused.code, refused.status, refused.message)
