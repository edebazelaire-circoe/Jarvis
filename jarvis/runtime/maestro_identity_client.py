"""L'identité de Maestro vue par les processus Voice et Control Center : toujours par Core, jamais un fichier.

Voice (`current`) : relue à chaque ouverture de séance ; la dernière lecture réussie ne sert de repli que dans CE
processus. Sans aucune lecture, l'ouverture échoue avec la phrase dite à la personne : aucune identité de secours n'est
embarquée dans Maestro. Control Center (`read`, `update`) : aucune réutilisation, une erreur se voit.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from jarvis.domain.maestro_identity import (
    CORE_UNREACHABLE, INVALID, MaestroIdentity, MaestroIdentityUnavailable, unavailable_message,
)
from jarvis.domain.symphonia_assistant import WireError

DEFAULT_TIMEOUT_S = 12.0

Call = Callable[[Callable[[Any], Awaitable[Any]]], Awaitable[Any]]


class MaestroIdentityClient:
    """`call(operation)` exécute `operation(client_core)` : `CoreLoopbackTransport.replay_on_401`, ou, dans Voice,
    le client Core lui-même."""

    def __init__(self, call: Call, *, timeout_s: float = DEFAULT_TIMEOUT_S, journal: Any = None) -> None:
        self._call, self.timeout_s, self.journal = call, float(timeout_s), journal
        self._last: MaestroIdentity | None = None

    @classmethod
    def for_core(cls, core: Any, **options: Any) -> "MaestroIdentityClient":
        async def call(operation: Callable[[Any], Awaitable[Any]]) -> Any:
            return await operation(core)

        return cls(call, **options)

    async def read(self) -> tuple[MaestroIdentity, Mapping[str, Any] | None]:
        payload = await self._core(lambda core: core.maestro_identity())
        identity = self._parse(payload)
        self._last = identity
        if not identity.fallback_instructions_served:
            self._emit("voice.identity.fallback_instructions_absent",
                       "Serveur Symphonia plus ancien : la note de jeu sera coupée à sa tête pour la voix de reprise",
                       level="warning", data={"revision": identity.revision})
        problem = payload.get("migration_error")
        return identity, problem if isinstance(problem, Mapping) else None

    async def update(self, body: Mapping[str, Any]) -> MaestroIdentity:
        identity = self._parse(await self._core(lambda core: core.update_maestro_identity(dict(body))))
        self._last = identity
        return identity

    async def current(self) -> MaestroIdentity:
        """L'identité d'une séance qui s'ouvre."""

        try:
            identity, _ = await self.read()
            return identity
        except MaestroIdentityUnavailable as exc:
            if self._last is None:
                self._emit("voice.identity.unavailable", "Identité de Maestro indisponible : la séance ne s'ouvre pas",
                           level="error", data={"code": exc.code})
                raise
            self._emit("voice.identity.reused", "Symphonia indisponible : identité lue plus tôt par ce processus",
                       level="warning", data={"code": exc.code, "revision": self._last.revision})
            return self._last

    def _parse(self, payload: object) -> MaestroIdentity:
        try:
            return MaestroIdentity.from_payload(payload)
        except WireError as exc:
            raise MaestroIdentityUnavailable(INVALID, 502, unavailable_message("Réponse hors contrat.")) from exc

    async def _core(self, operation: Callable[[Any], Awaitable[Any]]) -> Any:
        from jarvis.protocol.client import CoreProtocolError

        try:
            return await asyncio.wait_for(self._call(operation), timeout=self.timeout_s)
        except asyncio.CancelledError:
            raise
        except CoreProtocolError as exc:
            raise MaestroIdentityUnavailable(exc.code, exc.status, exc.message or unavailable_message(exc.code)) from None
        except Exception as exc:  # noqa: BLE001 - capture: aiohttp client failures have no common base we can name
            raise MaestroIdentityUnavailable(CORE_UNREACHABLE, 503, unavailable_message(
                f"Core ne répond pas ({type(exc).__name__}).")) from None

    def _emit(self, kind: str, message: str, *, level: str, data: Mapping[str, object]) -> None:
        if self.journal is not None:
            self.journal.emit(kind, message, level=level, data=dict(data))
