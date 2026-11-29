"""Relais du bloc `assistant` de Core (`docs/symphonia-assistant-mode.md` § 8, Slice 05).

Core `GET /v1/health` publie `assistant` (`AssistantConnectionStatus.to_payload()`, Slice 02). Le Control Center
(`/api/status`), sa fenêtre de préparation (ligne « Symphonia, le cerveau de Maestro », `product_readiness.py`) et le
lanceur (`launcher.json`) le **relaient tel quel** par `assistant_block_from_health`, sans le recalculer :

- mode local : `{"mode": "local"}`, sans aucune lecture de Core ;
- mode assistant : le bloc de Core, validé par `AssistantConnectionStatus.from_payload` puis rendu tel que reçu ;
- Core injoignable, bloc absent (Core d'avant la Slice 02) ou illisible : `{"mode": "local"}`, et la cause va au
  journal une fois par série (`ui.assistant_status_unavailable`), puis le retour une fois. La page dit déjà « Core
  injoignable » par ses autres lectures ; elle ne montre jamais un état de connexion que Core n'a pas publié.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any, Protocol

from jarvis.domain.symphonia_assistant import AssistantConnectionStatus, AssistantMode, AssistantModeConfig, WireError

LOCAL_BLOCK: dict[str, str] = {"mode": AssistantMode.LOCAL.value}
DEFAULT_READ_TIMEOUT_S = 2.0

#: Pourquoi un bloc n'a pas pu être relayé (journal seulement).
CORE_UNREACHABLE = "assistant_status_core_unreachable"
BLOCK_MISSING = "assistant_status_block_missing"
BLOCK_INVALID = "assistant_status_block_invalid"
MODE_MISMATCH = "assistant_status_mode_mismatch"


def assistant_block_from_health(health: object, *, expect_symphonia: bool = False) -> tuple[dict[str, Any], str | None]:
    """`(bloc à relayer, code du problème ou None)` depuis le corps de `GET /v1/health`.

    `expect_symphonia` (lecteur en mode assistant : relais de `/api/status`, fenêtre de préparation) : un bloc valide
    mais local est rendu tel quel (Core fait foi) avec le code `MODE_MISMATCH`, car l'agent local reste fermé ici et
    rien ne répondrait."""

    block = health.get("assistant") if isinstance(health, Mapping) else None
    if block is None:
        return dict(LOCAL_BLOCK), BLOCK_MISSING
    try:
        AssistantConnectionStatus.from_payload(block)
    except WireError:
        return dict(LOCAL_BLOCK), BLOCK_INVALID
    if expect_symphonia and block.get("mode") != AssistantMode.SYMPHONIA.value:
        return dict(block), MODE_MISMATCH
    return dict(block), None


class CoreHealthTransport(Protocol):
    async def replay_on_401(self, call): ...  # noqa: ANN001, ANN201 - `CoreLoopbackTransport`
    async def close(self) -> None: ...


class AssistantStatusView:
    """Lecture bornée de Core pour le battement de `/api/status` ; ne lève jamais (sauf annulation)."""

    def __init__(self, config: AssistantModeConfig, transport: CoreHealthTransport | None, *,
                 timeout_s: float = DEFAULT_READ_TIMEOUT_S, journal: Any = None) -> None:
        if timeout_s <= 0:
            raise ValueError("timeout_s must be positive")
        self.config, self.transport, self.timeout_s, self.journal = config, transport, timeout_s, journal
        self._problem: str | None = None

    async def read(self) -> dict[str, Any]:
        if not self.config.is_symphonia or self.transport is None:
            return dict(LOCAL_BLOCK)
        try:
            health = await asyncio.wait_for(self.transport.replay_on_401(lambda client: client.health()),
                                            timeout=self.timeout_s)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - capture: Core down, timeout, refused token -> said once, local block
            self._report(CORE_UNREACHABLE, {"exception_type": type(exc).__name__})
            return dict(LOCAL_BLOCK)
        # Core en mode local derrière ce Control Center en mode assistant : relayé tel quel (Core fait foi), mais dit.
        block, problem = assistant_block_from_health(health, expect_symphonia=True)
        self._report(problem, {})
        return block

    def _report(self, problem: str | None, data: dict[str, Any]) -> None:
        if problem == self._problem:
            return
        previous, self._problem = self._problem, problem
        if self.journal is None:
            return
        try:
            if problem is None:
                self.journal.emit("ui.assistant_status_recovered", "Bloc assistant de Core relu",
                                  data={"previous": previous})
            else:
                self.journal.emit("ui.assistant_status_unavailable",
                                  "Bloc assistant de Core non relayé : la page montre le mode local",
                                  level="warning", data={"code": problem, **data})
        except OSError:
            pass  # argued: an unwritable journal never changes the status served to the page

    async def aclose(self) -> None:
        if self.transport is not None:
            await self.transport.close()


__all__ = ["BLOCK_INVALID", "BLOCK_MISSING", "CORE_UNREACHABLE", "MODE_MISMATCH", "AssistantStatusView", "LOCAL_BLOCK",
           "assistant_block_from_health"]
