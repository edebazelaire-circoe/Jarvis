"""Un faux Symphonia pour l'identité de Maestro (`docs/concepts/maestro-identity.md` du dépôt Symphonia)."""

from __future__ import annotations

from typing import Any

from jarvis.domain.maestro_identity import PERFORMANCE_NOTE_HEAD, MaestroIdentity

RULES_ID = "maestro.live.assistant.v4.4"
RULES = "RÈGLES DE MAESTRO servies par Symphonia."
OPENING_FRAME = "CADRE D'OUVERTURE servi par Symphonia : "
OPENING_TEXT = "Bonjour, ouverture servie par Symphonia ?"
RECAP_FRAME = "CADRE DU COMPLÉMENT servi par Symphonia : "
BUILTIN = ["cedar", "ash", "verse", "ballad", "echo", "sage", "alloy", "marin", "coral", "shimmer"]


def payload(*, held: bool = True, revision: int = 3, addition: str = "", live_voice: str = "",
            previous_voice: str = "", custom_voices: list | None = None, rules: str = RULES) -> dict[str, Any]:
    voices = list(custom_voices or [])
    profile = next((item for item in voices if item["id"] == live_voice), None)
    plain = instructions = "\n".join([rules, addition] if addition else [rules])
    note = {"added": profile is not None}
    if profile is not None:
        instructions += PERFORMANCE_NOTE_HEAD + "\n" + profile["description"]
    usable = live_voice in BUILTIN or profile is not None
    fallback = next((v for v in (previous_voice, "marin", "cedar") if v in BUILTIN and v != live_voice), None)
    return {"ok": True, "identity": {
        "held": held, "revision": revision if held else 0, "rules": {"id": RULES_ID, "text": rules},
        "opening": {"frame": OPENING_FRAME, "text": OPENING_TEXT, "recap_frame": RECAP_FRAME}, "addition": addition, "live_voice": live_voice,
        "previous_voice": previous_voice, "custom_voices": voices, "builtin_voices": BUILTIN,
        "session": {"instructions": instructions, "voice": live_voice if usable else None,
                    "fallback_voice": fallback,
                    "fallback_instructions": plain if fallback else None, "performance_note": note}}}


def identity(**values: Any) -> MaestroIdentity:
    return MaestroIdentity.from_payload(payload(**values))


class FakeSymphoniaConnection:
    """La connexion authentifiée de Core : sert les trois routes d'identité, et garde l'ordre des appels."""

    def __init__(self, *, held: bool = False, **state: Any) -> None:
        self.held = held
        self.revision = 3 if held else 0
        self.state: dict[str, Any] = {"addition": "", "live_voice": "", "previous_voice": "", "custom_voices": [],
                                      **state}
        self.calls: list[tuple[str, str, Any]] = []
        #: `{(méthode, chemin): exception}` à lever.
        self.failures: dict[tuple[str, str], BaseException] = {}

    def answer(self) -> dict[str, Any]:
        return payload(held=self.held, revision=self.revision, **self.state)

    async def call(self, method, path, *, operation, json_body=None, params=None, timeout_s=None):  # noqa: ANN001
        from jarvis.adapters.symphonia_brain import SymphoniaCallError
        from jarvis.domain.symphonia_assistant import RefusalReaction

        self.calls.append((method, path, json_body))
        if (method, path) in self.failures:
            raise self.failures[(method, path)]

        def refuse(code: str, status: int, message: str) -> None:
            raise SymphoniaCallError(operation, code, reaction=RefusalReaction.IGNORE, reason=None, status=status,
                                     message=message)

        if method == "POST":
            if self.held:
                refuse("maestro_identity_already_held", 409, "Déjà détenue.")
            self.state.update(json_body)
            self.held, self.revision = True, 1
        elif method == "PUT":
            body = dict(json_body)
            if body.pop("expected_revision", self.revision) != self.revision:
                refuse("maestro_identity_changed", 409, "L'identité a changé.")
            if "live_voice" in body and body["live_voice"] != self.state["live_voice"]:
                self.state["previous_voice"] = self.state["live_voice"]
            self.state.update(body)
            self.held, self.revision = True, self.revision + 1
        return self.answer()


def plug_core(center: Any, runtime_root: Any, connection: FakeSymphoniaConnection) -> None:
    """Brancher le Control Center d'essai sur le vrai relais de Core, lui-même sur le faux Symphonia."""

    from jarvis.adapters.symphonia_identity import SymphoniaIdentity
    from jarvis.domain.maestro_identity import MaestroIdentityUnavailable
    from jarvis.protocol.client import CoreProtocolError
    from jarvis.runtime.maestro_identity_local import LocalIdentityStore

    relay = SymphoniaIdentity(connection, LocalIdentityStore(runtime_root))

    class Core:
        async def maestro_identity(self):
            return await self._relayed(relay.read())

        async def update_maestro_identity(self, body):
            return await self._relayed(relay.update(body))

        @staticmethod
        async def _relayed(operation):
            try:
                return await operation
            except MaestroIdentityUnavailable as exc:
                raise CoreProtocolError(exc.status, exc.code, exc.message) from None

    async def call(operation):
        return await operation(Core())

    center.maestro_identity._call = call
