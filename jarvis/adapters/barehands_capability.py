"""La capacité locale `barehands` du PA : Core → Control Center en boucle locale (contrat C3, `docs/symphonia-assistant-mode.md` § 10).

Décision Humain D4 de maestro-hands-welcome-open-pages : **exception étroite** à la règle « capacités locales en
lecture seule ». Le PA peut activer Bare Hands ou le mettre en veille, sur demande explicite de la personne — jamais
produire un clic (H5 : le flux de la main n'a qu'un écrivain, la page du Control Center). Classe `local_control` :
réversible, sans donnée de la personne, n'agit que sur cet ordinateur.

Chemin (le même que la voix et le serveur MCP `jarvis-barehands`, rien de neuf côté page) :

1. `GET /api/barehands` : les assets MediaPipe et l'interrupteur maître ;
2. interrupteur éteint → `POST /api/barehands {"enabled": true}` (la page l'apprend au battement de `/api/status`, et
   rallume sa caméra en veille) ;
3. `POST /api/barehands/commands {"command": "activate" | "deactivate"}` : le canal de commandes du cerveau
   (long-poll de la page, reçu constaté). `sleep` du PA = `deactivate` du canal (veille, caméra gardée).

Le reçu de la page dit le cycle de vie atteint et où la main agit (`target`, contrat C4) : c'est le résultat rendu,
`{"lifecycle", "target"}`. Une commande prise mais sans reçu dans les 3 s du canal (`barehands_command_expired` : la
caméra démarre encore) est redemandée **une** fois — `activate` / `deactivate` sont idempotents (`duplicate`).

Issues (`ActionResult`, codes stables, jamais une cause relabellisée) :

- `ok` `{lifecycle, target}` (`target` est `null` si la page ne l'a pas dit) ;
- `unavailable` `barehands_assets_missing` — modèles MediaPipe absents ;
- `unavailable` `barehands_no_visible_page` — aucune page du Control Center ne tient le canal (fenêtre fermée) ;
- `unavailable` `barehands_channel_unreachable` — le Control Center ne répond pas ;
- `error` avec le code de la page ou du canal (`barehands_lifecycle_refused`, `barehands_command_expired`,
  `barehands_command_busy`…) et sa phrase ;
- `error` `local_capability_failed` — réponse illisible du Control Center (défaut de Jarvis).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
import json
from pathlib import Path
from typing import Any

import aiohttp

from jarvis.domain.barehands_command import (
    CHANNEL_UNREACHABLE,
    COMMAND_EXPIRED,
    NO_VISIBLE_PAGE,
)
from jarvis.domain.barehands_remote import TARGETS
from jarvis.domain.symphonia_assistant import ActionError, ActionResult, ActionStatus
from jarvis.runtime import barehands_test_mode

#: L'action du PA (`input_schema.action` du descripteur) → la commande du canal (`COMMANDS` de `barehands_command`).
COMMAND_OF: Mapping[str, str] = {"activate": "activate", "sleep": "deactivate"}
#: Codes propres à cette capacité (les autres sont ceux du canal, recopiés tels quels).
ASSETS_MISSING = "barehands_assets_missing"
CODE_FAILED = "local_capability_failed"
#: Lecture et écriture des réglages : une route locale qui répond en millisecondes.
SETTINGS_TIMEOUT_S = 3.0
#: Une commande : l'échéance du canal (3 s, `COMMAND_DEADLINE_S`) plus l'aller-retour.
COMMAND_TIMEOUT_S = 4.5
#: Une seconde demande seulement après `barehands_command_expired` (la page a pris la première).
COMMAND_ATTEMPTS = 2

Emit = Callable[..., None]


class _Unreachable(Exception):
    """Le Control Center n'a pas répondu (transport), avec la cause réelle."""


def _refused(status: ActionStatus, code: str, message: str) -> ActionResult:
    return ActionResult(status, error=ActionError(code, message[:600]))


class ControlCenterBarehands:
    """Exécute la capacité `barehands` par les routes de boucle locale du Control Center de CET ordinateur."""

    def __init__(self, *, base_url: str, vendor_root: Path, emit: Emit | None = None,
                 session_factory: Callable[[], aiohttp.ClientSession] | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self.vendor_root = Path(vendor_root)
        self._emit: Emit = emit or (lambda *_args, **_kwargs: None)
        self._session_factory = session_factory or aiohttp.ClientSession

    def attach_emit(self, emit: Emit) -> None:
        """Le journal de la connexion Symphonia (`core.brain.symphonia.*`), posé quand l'exécuteur est construit."""

        self._emit = emit

    def available(self) -> bool:
        """Bare Hands peut exister ici : les assets MediaPipe requis sont installés (`REQUIRED_ASSETS`)."""

        return bool(barehands_test_mode.describe_assets(self.vendor_root)["installed"])

    async def run(self, action: str) -> ActionResult:
        command = COMMAND_OF[action]
        try:
            async with self._session_factory() as http:
                return await self._run(http, action, command)
        except _Unreachable as exc:
            self._emit("action.barehands", "Bare Hands : le Control Center ne répond pas", level="warning",
                       data={"action": action, "code": CHANNEL_UNREACHABLE, "reason": str(exc)[:200]})
            return _refused(ActionStatus.UNAVAILABLE, CHANNEL_UNREACHABLE,
                            "Le Control Center de Maestro ne répond pas sur cet ordinateur : Bare Hands n'a pas "
                            "pu être piloté.")

    async def _run(self, http: aiohttp.ClientSession, action: str, command: str) -> ActionResult:
        status, state = await self._call(http, "GET", "/api/barehands", None, SETTINGS_TIMEOUT_S)
        if status != 200 or not isinstance(state, dict) or not isinstance(state.get("assets"), dict):
            return self._defect(action, f"GET /api/barehands a répondu {status}")
        if state["assets"].get("installed") is not True:
            missing = [str(name) for name in state["assets"].get("missing") or []][:6]
            self._emit("action.barehands", "Bare Hands : modèles MediaPipe absents", level="warning",
                       data={"action": action, "code": ASSETS_MISSING, "missing": missing})
            return _refused(ActionStatus.UNAVAILABLE, ASSETS_MISSING,
                            "Les modèles de suivi des mains (MediaPipe) ne sont pas installés sur cet ordinateur : "
                            "Bare Hands ne peut pas démarrer.")
        switched_on = False
        if state.get("enabled") is not True:
            status, body = await self._call(http, "POST", "/api/barehands", {"enabled": True}, SETTINGS_TIMEOUT_S)
            if status != 200:
                return self._defect(action, f"POST /api/barehands a répondu {status} ({_code_of(body)})")
            switched_on = True
        answer: Any = None
        for attempt in range(1, COMMAND_ATTEMPTS + 1):
            status, answer = await self._call(http, "POST", "/api/barehands/commands", {"command": command},
                                              COMMAND_TIMEOUT_S)
            if status == 200 or _code_of(answer) != COMMAND_EXPIRED or attempt == COMMAND_ATTEMPTS:
                break
            # La page a pris la commande sans répondre à temps (la caméra démarre) : la redemander rend l'état atteint.
            self._emit("action.barehands_retry", "Bare Hands : la page n'a pas répondu à temps, commande redemandée",
                       data={"action": action, "command": command, "attempt": attempt})
        data = {"action": action, "command": command, "switched_on": switched_on, "status": status}
        if status == 200 and isinstance(answer, dict) and answer.get("outcome") in ("applied", "duplicate"):
            target = answer.get("target") if answer.get("target") in TARGETS else None
            result = {"lifecycle": answer.get("lifecycle"), "target": target}
            self._emit("action.barehands", f"Bare Hands : {command} {answer['outcome']}",
                       data={**data, "outcome": answer["outcome"], **result})
            return ActionResult(ActionStatus.OK, result)
        if status == 200 and isinstance(answer, dict) and answer.get("outcome") == "refused":
            code = str(answer.get("code") or CODE_FAILED)
            reason = str(answer.get("reason") or "")
            self._emit("action.barehands", f"Bare Hands : {command} refusée par la page ({code})", level="warning",
                       data={**data, "code": code, "lifecycle": answer.get("lifecycle"), "reason": reason[:200]})
            return _refused(ActionStatus.ERROR, code,
                            f"Bare Hands n'a pas atteint l'état demandé (état « {answer.get('lifecycle')} »)"
                            + (f" : {reason}" if reason else "."))
        code = _code_of(answer)
        if code is None:
            return self._defect(action, f"POST /api/barehands/commands a répondu {status} sans code")
        message = _message_of(answer)
        self._emit("action.barehands", f"Bare Hands : {command} refusée par le canal ({code})", level="warning",
                   data={**data, "code": code})
        if code == NO_VISIBLE_PAGE:
            return _refused(ActionStatus.UNAVAILABLE, code,
                            "La fenêtre de Maestro n'est pas ouverte (ou elle est cachée) : Bare Hands ne peut pas "
                            "être piloté sans elle.")
        return _refused(ActionStatus.ERROR, code, message or f"Le canal Bare Hands a refusé ({code}).")

    def _defect(self, action: str, detail: str) -> ActionResult:
        self._emit("action.barehands", "Bare Hands : réponse inattendue du Control Center", level="error",
                   data={"action": action, "code": CODE_FAILED, "detail": detail[:200]})
        return _refused(ActionStatus.ERROR, CODE_FAILED, f"La capacité Bare Hands a échoué dans Maestro ({detail}).")

    async def _call(self, http: aiohttp.ClientSession, method: str, path: str, body: dict[str, Any] | None,
                    timeout_s: float) -> tuple[int, Any]:
        """Un appel de boucle locale : (statut, corps JSON ou `None`). Lève `_Unreachable` sur une panne de transport."""

        try:
            async with http.request(method, self.base_url + path, json=body,
                                    timeout=aiohttp.ClientTimeout(total=timeout_s)) as response:
                text = await response.text()
                code = response.headers.get("X-Jarvis-Error-Code")
        except (aiohttp.ClientError, TimeoutError, OSError) as exc:
            raise _Unreachable(f"{method} {path} : {type(exc).__name__} {exc}") from exc
        try:
            parsed: Any = json.loads(text) if text else None
        except ValueError:
            parsed = None  # intentionnel : un corps illisible se lit par son statut et son en-tête de code, ci-dessous
        if parsed is None and code:
            parsed = {"error": {"code": code, "message": text[:600]}}
        return response.status, parsed


def _code_of(body: Any) -> str | None:
    error = body.get("error") if isinstance(body, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    return code if isinstance(code, str) and code else None


def _message_of(body: Any) -> str:
    error = body.get("error") if isinstance(body, dict) else None
    message = error.get("message") if isinstance(error, dict) else None
    return message if isinstance(message, str) else ""


__all__ = ["ASSETS_MISSING", "COMMAND_ATTEMPTS", "COMMAND_OF", "ControlCenterBarehands"]
