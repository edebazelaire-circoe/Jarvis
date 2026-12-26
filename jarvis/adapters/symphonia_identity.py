"""L'identité de Maestro lue et écrite par Core chez Symphonia (`docs/concepts/maestro-identity.md` § 4).

Seul Core tient le cookie de Symphonia : Voice et le Control Center passent par `/v1/maestro/identity`
(`jarvis/protocol/maestro_identity_routes.py`), qui appelle ce relais sur la connexion authentifiée existante.

**Migration** : ce relais est le seul chemin vers l'identité, et chaque lecture ou écriture commence par elle. Tant que
Symphonia ne détient rien (`held: false`), les valeurs locales du PC sont importées (`POST …/import`) AVANT tout
`PUT`. Les valeurs locales ne sont retirées (après sauvegarde) que sur un 201, un 409 `already_held` ou une identité
déjà détenue ; un import refusé les laisse en place, se dit, et interdit les écritures.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any, Protocol

from jarvis.domain.maestro_identity import (
    IDENTITY_PATH, IMPORT_PATH, INVALID, MIGRATION_FAILED, NOT_CONNECTED, REQUEST_INVALID, UNREACHABLE, UNSUPPORTED,
    MaestroIdentity, MaestroIdentityUnavailable, unavailable_message,
)
from jarvis.domain.symphonia_assistant import WireError

UPDATE_FIELDS = frozenset({"addition", "live_voice", "custom_voices", "expected_revision"})
ALREADY_HELD = "maestro_identity_already_held"


class LocalIdentityValues(Protocol):
    """Les valeurs d'identité encore rangées sur ce PC (`jarvis/runtime/maestro_identity_local.py`)."""

    def pending(self) -> bool: ...

    def import_body(self) -> dict[str, Any]: ...

    def retire(self) -> str | None: ...


class SymphoniaIdentity:
    def __init__(self, connection: Any, local: LocalIdentityValues, *, journal: Any = None,
                 timeout_s: float = 8.0) -> None:
        self.connection, self.local, self.journal, self.timeout_s = connection, local, journal, float(timeout_s)
        self._lock = asyncio.Lock()

    async def read(self) -> dict[str, Any]:
        """La réponse de Symphonia, plus `migration_error` quand les valeurs locales n'ont pas pu être reprises."""

        async with self._lock:
            payload, problem = await self._migrated()
        return payload if problem is None else {**payload, "migration_error": problem}

    async def update(self, body: object) -> dict[str, Any]:
        if not isinstance(body, Mapping) or set(body) - UPDATE_FIELDS or not set(body) - {"expected_revision"}:
            raise MaestroIdentityUnavailable(REQUEST_INVALID, 400, "Champs permis : " + ", ".join(sorted(UPDATE_FIELDS)) + ".")
        async with self._lock:
            _, problem = await self._migrated()
            if problem is not None:
                raise MaestroIdentityUnavailable(MIGRATION_FAILED, 409, problem["message"])
            answer = await self._call("PUT", IDENTITY_PATH, operation="identity_update", json_body=dict(body))
            self._parse(answer)
        self._emit("identity.updated", "identité de Maestro écrite dans Symphonia",
                   data={"fields": sorted(set(body) - {"expected_revision"}),
                         "revision": answer["identity"].get("revision")})
        return answer

    async def migrate_when_connected(self, *, wait_s: float = 300.0, retry_s: float = 30.0) -> None:
        """À la connexion : reprendre les valeurs locales sans attendre qu'une voix ou une page lise l'identité."""

        while True:
            usable = await self.connection.wait_usable(wait_s)
            if isinstance(usable, tuple):
                try:
                    payload = await self.read()
                except MaestroIdentityUnavailable as refused:
                    self._emit("identity.migration_deferred", "identité illisible à la connexion", level="warning",
                               data={"code": refused.code, "status": refused.status})
                else:
                    if "migration_error" not in payload:
                        return
            await asyncio.sleep(retry_s)

    # -- internes ------------------------------------------------------------------------------------------

    async def _migrated(self) -> tuple[dict[str, Any], dict[str, str] | None]:
        payload = await self._call("GET", IDENTITY_PATH, operation="identity_read")
        identity = self._parse(payload)
        try:
            if identity.held:
                if self.local.pending():
                    self._retire("already_held")
                return payload, None
            body = self.local.import_body()
            try:
                imported = await self._call("POST", IMPORT_PATH, operation="identity_import", json_body=body)
            except MaestroIdentityUnavailable as refused:
                if refused.code != ALREADY_HELD:
                    raise
                payload = await self._call("GET", IDENTITY_PATH, operation="identity_read")
                self._parse(payload)
                self._retire("already_held")
                return payload, None
            self._parse(imported)
            self._emit("identity.imported", "valeurs locales reprises par Symphonia",
                       data={"fields": sorted(body), "custom_voices": len(body.get("custom_voices") or [])})
            self._retire("imported")
            return imported, None
        except (MaestroIdentityUnavailable, OSError, ValueError) as exc:
            code = getattr(exc, "code", None) or type(exc).__name__
            reason = exc.message if isinstance(exc, MaestroIdentityUnavailable) else f"Réglages locaux : {type(exc).__name__}."
            self._emit("identity.migration_failed", "valeurs locales non reprises : elles restent sur ce PC",
                       level="error", data={"code": str(code)})
            return payload, {"code": str(code), "message":
                             f"Les réglages de Maestro de ce PC n'ont pas pu être repris par Symphonia : {reason} "
                             "Ils sont conservés sur ce PC."}

    def _retire(self, cause: str) -> None:
        backup = self.local.retire()
        if backup is not None:
            self._emit("identity.local_values_retired", "valeurs locales retirées, copie de sauvegarde gardée",
                       data={"cause": cause, "backup": backup})

    def _parse(self, payload: object) -> MaestroIdentity:
        try:
            return MaestroIdentity.from_payload(payload)
        except WireError as exc:
            self._emit("identity.invalid", "identité de Symphonia hors contrat", level="error",
                       data={"error": str(exc)[:200]})
            raise MaestroIdentityUnavailable(INVALID, 502, unavailable_message(
                "Maestro et Symphonia ne sont peut-être pas à jour.")) from exc

    async def _call(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        from jarvis.adapters.symphonia_brain import SymphoniaCallError

        try:
            return await asyncio.wait_for(self.connection.call(method, path, timeout_s=self.timeout_s, **kwargs),
                                          timeout=self.timeout_s + 2.0)
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            raise MaestroIdentityUnavailable(UNREACHABLE, 504, unavailable_message("Symphonia n'a pas répondu à temps.")) from None
        except SymphoniaCallError as error:
            if error.code == "maestro_no_session_cookie":
                raise MaestroIdentityUnavailable(NOT_CONNECTED, 503, unavailable_message(
                    "Je ne suis pas encore connecté à Symphonia.")) from None
            if error.transport or error.status is None:
                raise MaestroIdentityUnavailable(UNREACHABLE, 503, unavailable_message("Symphonia est injoignable.")) from None
            if error.status == 404 and error.code in ("not_found", "http_404"):
                raise MaestroIdentityUnavailable(UNSUPPORTED, 501, unavailable_message(
                    "Ce serveur Symphonia ne la sert pas encore : une mise à jour est nécessaire.")) from None
            # La phrase de Symphonia d'abord : elle sait pourquoi elle refuse.
            raise MaestroIdentityUnavailable(error.code, error.status, error.message or unavailable_message(
                f"Symphonia a refusé ({error.code}).")) from None

    def _emit(self, kind: str, message: str, *, level: str = "info", data: Mapping[str, object] | None = None) -> None:
        if self.journal is None:
            return
        try:
            self.journal.emit("core.brain.symphonia." + kind, message, level=level, data=dict(data or {}))
        except Exception:  # noqa: BLE001
            pass  # argued: the journal is evidence, never authority over the answer served
