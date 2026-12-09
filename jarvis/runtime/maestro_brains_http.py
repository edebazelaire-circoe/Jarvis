"""Rôles des cerveaux de Symphonia vus du Control Center (maestro-brains-v1, Slice 06 ; `docs/architecture-graph.md` § 8).

Le Control Center n'a pas le cookie de Symphonia : il lit et écrit les rôles **par Core** (`/v1/maestro/brains*`,
`jarvis/protocol/maestro_brain_routes.py`), sur sa connexion de boucle locale (`CoreLoopbackTransport`, jeton relu sur
401), comme le relais du bloc `assistant` (`assistant_status.py`). Trois lecteurs :

- le graphe (`ArchitectureGraphRoutes`) pose l'état des rôles sur ses nœuds (`maestro_brain_graph.overlay_brains`) ;
- la fenêtre du cerveau (`BrainConfigService`) montre et écrit l'agent, l'activation et les réglages du rôle ;
- la page sonde le fil d'activité (`GET /api/maestro/brains/activity`) pour faire pulser nœuds et liaisons.

Mode local : aucune lecture de Core, refus `maestro_brains_local_mode`. Échec : `MaestroBrainsUnavailable(code, status,
message)` avec le code de Core ou de Symphonia, jamais un état supposé.

| Route du Control Center | Réponse |
| --- | --- |
| `GET /api/maestro/brains` | la lecture de Symphonia relayée par Core, chaque rôle avec ses mots (`views`) |
| `GET /api/maestro/brains/activity?after=` | le fil d'activité, chaque étape avec le nœud et les liaisons du graphe qu'elle a traversés (`targets`) |
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from typing import Any

from aiohttp import web

from jarvis.domain.maestro_brain_graph import activity_targets, binding_view, refusal_words
from jarvis.domain.maestro_brains import BrainActivity, BrainsSnapshot
from jarvis.domain.symphonia_assistant import AssistantModeConfig, WireError

LOCAL_MODE = "maestro_brains_local_mode"
CORE_UNREACHABLE = "maestro_brains_core_unreachable"
DEFAULT_TIMEOUT_S = 10.0


class MaestroBrainsUnavailable(Exception):
    def __init__(self, code: str, status: int, message: str) -> None:
        super().__init__(f"{code} ({status}): {message}")
        self.code, self.status, self.message = code, int(status), message


class MaestroBrainsClient:
    """Lecture et écriture des rôles par Core. Ne garde rien : chaque appel relit (PM-D1)."""

    def __init__(self, config: AssistantModeConfig, transport: Any, *, timeout_s: float = DEFAULT_TIMEOUT_S,
                 journal: Any = None) -> None:
        self.config, self.transport, self.timeout_s, self.journal = config, transport, float(timeout_s), journal

    @property
    def active(self) -> bool:
        return self.config.is_symphonia and self.transport is not None

    @property
    def symphonia_origin(self) -> str | None:
        return self.config.symphonia_origin

    async def read(self, *, timeout_s: float | None = None) -> dict[str, Any]:
        return await self._core(lambda client: client.maestro_brains(), "read", timeout_s)

    async def update(self, role: str, body: Mapping[str, Any]) -> dict[str, Any]:
        return await self._core(lambda client: client.update_maestro_brain(role, body), "update", None)

    async def activity(self, after: str | None) -> dict[str, Any]:
        return await self._core(lambda client: client.maestro_brain_activity(after), "activity", None)

    async def _core(self, call: Callable[[Any], Any], operation: str, timeout_s: float | None) -> dict[str, Any]:
        from jarvis.protocol.client import CoreProtocolError

        if not self.active:
            raise MaestroBrainsUnavailable(LOCAL_MODE, 409, refusal_words(LOCAL_MODE))
        try:
            return await asyncio.wait_for(self.transport.replay_on_401(call), timeout=timeout_s or self.timeout_s)
        except asyncio.CancelledError:
            raise
        except CoreProtocolError as exc:
            raise MaestroBrainsUnavailable(exc.code, exc.status, exc.message or refusal_words(exc.code)) from None
        except (TimeoutError, ConnectionError, OSError) as exc:
            self._emit("ui.maestro_brains.core_unreachable", "Core injoignable : rôles de Symphonia non lus",
                       {"operation": operation, "exception_type": type(exc).__name__}, level="warning")
            raise MaestroBrainsUnavailable(CORE_UNREACHABLE, 503, "Core est injoignable : les rôles de Symphonia ne "
                                           "peuvent pas être lus.") from None
        except Exception as exc:  # noqa: BLE001 - capture: aiohttp client failures have no common base we can name
            self._emit("ui.maestro_brains.core_failed", "Lecture des rôles par Core en échec",
                       {"operation": operation, "exception_type": type(exc).__name__}, level="warning")
            raise MaestroBrainsUnavailable(CORE_UNREACHABLE, 503, f"Core n'a pas répondu ({type(exc).__name__}).") from None

    def _emit(self, kind: str, message: str, data: Mapping[str, object], *, level: str = "info") -> None:
        if self.journal is None:
            return
        try:
            self.journal.emit(kind, message, level=level, data=dict(data))
        except OSError:
            pass  # argued: the journal is evidence, never authority over the answer served


def _refusal(exc: MaestroBrainsUnavailable) -> web.Response:
    return web.json_response({"ok": False, "code": exc.code, "reason": exc.message}, status=exc.status)


class MaestroBrainsRoutes:
    """`/api/maestro/brains*` du Control Center. `connection_ids()` : les liaisons du graphe courant (pour `targets`)."""

    def __init__(self, client: MaestroBrainsClient, *, connection_ids: Callable[[], set[str]]) -> None:
        self.client, self.connection_ids = client, connection_ids

    def routes(self) -> list[web.RouteDef]:
        return [web.get("/api/maestro/brains", self.read), web.get("/api/maestro/brains/activity", self.activity)]

    async def read(self, _request: web.Request) -> web.Response:
        try:
            payload = await self.client.read()
            parsed = BrainsSnapshot.from_payload(payload)
        except MaestroBrainsUnavailable as exc:
            return _refusal(exc)
        except WireError:
            return _refusal(MaestroBrainsUnavailable("maestro_brains_invalid", 502, refusal_words("maestro_brains_invalid")))
        views = {binding.role: binding_view(raw, binding) for raw, binding in zip(payload["brains"], parsed.brains,
                                                                                 strict=True)}
        return web.json_response({"ok": True, "symphonia_origin": self.client.symphonia_origin, "views": views,
                                  "eligible_agents": payload["eligible_agents"]})

    async def activity(self, request: web.Request) -> web.Response:
        try:
            feed = await self.client.activity(request.query.get("after") or None)
            present = self.connection_ids()
            items = []
            for raw in feed.get("activities") or []:
                activity = BrainActivity.from_payload(raw)
                items.append({**raw, "targets": activity_targets(activity, present)})
        except MaestroBrainsUnavailable as exc:
            return _refusal(exc)
        except WireError:
            return _refusal(MaestroBrainsUnavailable("maestro_brains_invalid", 502, refusal_words("maestro_brains_invalid")))
        return web.json_response({"ok": True, "activities": items, "latest": feed.get("latest"),
                                  "reset": bool(feed.get("reset"))})


__all__ = ["CORE_UNREACHABLE", "LOCAL_MODE", "MaestroBrainsClient", "MaestroBrainsRoutes", "MaestroBrainsUnavailable"]
