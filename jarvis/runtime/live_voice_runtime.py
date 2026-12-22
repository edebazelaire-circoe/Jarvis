"""La voix des sessions GPT-Live d'un processus Voice, et la reprise de la précédente sur refus (PM-D4).

Changer de voix rouvre la session (contrat fournisseur) : c'est une bascule de Voice, et le processus qui démarre lit
la nouvelle sélection (`voice_profiles.resolve_live_voice`). Si le fournisseur la refuse à l'ouverture (voix
supprimée ou inaccessible : erreur fournisseur ou fermeture avant `session.started`), la session est rouverte avec la
voix de reprise (sélection précédente, sinon voix partagée), le refus est journalisé en erreur et publié dans
`.live_voice_status` pour la page ; les activations suivantes de ce processus ne retentent pas la voix refusée. Une
panne de transport ou un délai dépassé ne sont pas un refus de la voix : ils remontent tels quels.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
import time
from typing import Any, TypeVar

from jarvis.domain.voice_frontend import VoiceErrorCode
from jarvis.runtime.voice_profiles import LiveVoice, LiveVoiceChoice, write_live_voice_status

T = TypeVar("T")

#: Codes d'échec d'ouverture qui disent « le fournisseur a refusé cette session » : la voix est en cause, la reprise
#: a un sens. `voice_transport_failed` et `voice_operation_timeout` n'en sont pas.
VOICE_REFUSAL_CODES = frozenset({VoiceErrorCode.PROVIDER.value, VoiceErrorCode.CLOSE_UNCONFIRMED.value})


class LiveVoiceRuntime:
    def __init__(self, choice: LiveVoiceChoice, *, runtime_root: Path, journal: Any = None) -> None:
        self.choice = choice
        self.runtime_root = Path(runtime_root)
        self.journal = journal
        self.refused: dict[str, Any] | None = None

    @property
    def current(self) -> LiveVoice:
        if self.refused is not None and self.choice.fallback is not None:
            return self.choice.fallback
        return self.choice.selected

    def refresh(self, choice: LiveVoiceChoice) -> None:
        """La sélection relue avant une séance (identité Symphonia) ; un refus ne vaut que pour la voix refusée."""

        if self.refused is not None and self.refused["voice"] != choice.selected.voice_id:
            self.refused = None
        self.choice = choice
        self.publish()

    def publish(self) -> None:
        """Démarrage du processus : la sélection lue et la voix qui sera ouverte, sans refus."""

        self._publish()
        if self.choice.problem:
            self._emit("voice.live_voice.unknown", "Voix Live enregistrée inconnue : voix partagée utilisée",
                       level="warning", data={"code": self.choice.problem, "effective": self.current.to_payload()})

    async def open(self, connect: Callable[[LiveVoice], Awaitable[T]]) -> T:
        voice = self.current
        try:
            session = await connect(voice)
        except RuntimeError as exc:
            code = str(exc)
            fallback = self.choice.fallback
            if (code not in VOICE_REFUSAL_CODES or self.refused is not None or fallback is None
                    or voice is not self.choice.selected):
                raise
            self.refused = {"voice": voice.voice_id, "kind": voice.kind, "code": code, "at": time.time()}
            self._publish()
            self._emit("voice.live_voice.refused", "Voix Live refusée à l'ouverture : la voix précédente reprend",
                       level="error", data={"code": "live_voice_refused", "provider_code": code,
                                            "refused": voice.to_payload(), "fallback": fallback.to_payload()})
            session = await connect(fallback)
        self._emit("voice.live_voice.applied", "Voix de la session GPT-Live",
                   data={**self.current.to_payload(), "fallback_after_refusal": self.refused is not None,
                         "performance_note": getattr(session, "performance_note", None)})
        return session

    def _publish(self) -> None:
        try:
            write_live_voice_status(self.runtime_root, self.choice, effective=self.current, refused=self.refused)
        except OSError as exc:
            # Argued: the status file only informs the page; the session itself must not fail on it. The journal says so.
            self._emit("voice.live_voice.status_write_failed", "État de la voix Live non publié", level="warning",
                       data={"exception_type": type(exc).__name__})

    def _emit(self, kind: str, message: str, *, level: str = "info", data: dict[str, Any]) -> None:
        if self.journal is not None:
            self.journal.emit(kind, message, level=level, data=data)
