from __future__ import annotations

import json
import os
from pathlib import Path
import time
import uuid

from jarvis.domain.presentation_code import presentation_code


class VisualSignalBus:
    VALID_STATES = {"idle", "sleep", "waiting", "listening", "thinking", "speaking"}
    LIVE_RUNTIME_FILE = ".voice_live_runtime"
    VOICE_RUNTIME_FILE = ".voice_runtime"
    LIVE_STOP_REQUEST_FILE = ".voice_live_stop_request"
    LIVE_STOP_RECEIPT_FILE = ".voice_live_stop_receipt"

    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)

    def state(self, value: str) -> None:
        normalized = value.strip().lower()
        if normalized not in self.VALID_STATES:
            raise ValueError(f"invalid visual state: {value}")
        self._atomic_text(self.root / ".voice_state", normalized + "\n")

    def heartbeat(self) -> None:
        self._atomic_text(self.root / ".voice_heartbeat", f"{time.time()}\n")

    def reset(self) -> None:
        self.state("idle")
        self.alert(None)
        (self.root / ".voice_waveform").unlink(missing_ok=True)
        # Sous-titre de Maestro (`maestro_captions.py`) : une voix arrêtée ne laisse pas sa dernière phrase.
        (self.root / ".voice_caption").unlink(missing_ok=True)
        self.authorization(None)
        self.capture(None)
        self.presentation(None)
        self.live_runtime(None)
        self.voice_runtime(None)
        # Coupures micro / son (Slice 16) : une voix arrêtée n'en garde aucune, une demande en attente non plus.
        self.voice_mute(None)
        (self.root / self.MUTE_REQUEST_FILE).unlink(missing_ok=True)
        # Annonces retenues (Slice 13) : une voix arrêtée ne retient rien, un clic en attente non plus.
        self.voice_hold(None)
        (self.root / self.HOLD_REQUEST_FILE).unlink(missing_ok=True)

    #: État réel de l'autorisation de conversation vu par Voice (Solo Owner,
    #: tâche 07) : lu par le Control Center tant que Voice bat.
    AUTHORIZATION_FILE = ".voice_authorization"

    def authorization(self, report: dict[str, object] | None) -> None:
        """Publier ce que Voice applique vraiment (`ready` / `refused`, code, message), ou l'effacer."""

        path = self.root / self.AUTHORIZATION_FILE
        if report is None:
            path.unlink(missing_ok=True)
            return
        self._atomic_text(path, json.dumps({**report, "ts": time.time()}, ensure_ascii=False))

    #: État réel de la capture duplex vu par Voice (tâche 08) : annulation
    #: d'écho effectivement active ou non, disponibilité du vérificateur et
    #: fenêtres perdues. Scalaires seulement, jamais d'audio ni d'empreinte.
    CAPTURE_FILE = ".voice_capture"

    def capture(self, report: dict[str, object] | None) -> None:
        """Publier l'état effectif de la capture duplex, ou l'effacer."""

        path = self.root / self.CAPTURE_FILE
        if report is None:
            path.unlink(missing_ok=True)
            return
        self._atomic_text(path, json.dumps({**report, "ts": time.time()}, ensure_ascii=False))

    #: Relevé du mode PRESENTATION vu par Voice (handoff
    #: presentation-interaction-mode, Slice 10, P7) : séance, entrées, refus,
    #: arriéré, travaux en vol, points d'attention vivants. Scalaires
    #: seulement, jamais de parole de la salle.
    PRESENTATION_FILE = ".voice_presentation"

    def presentation(self, report: dict[str, object] | None) -> None:
        """Publier le relevé PRESENTATION, ou l'effacer.

        Chaque chaîne est réduite à un code (`presentation_code`) : une phrase
        n'atteint jamais le fichier, même si un appelant en glissait une. Le
        Control Center applique la même règle à la relecture.
        """

        path = self.root / self.PRESENTATION_FILE
        if report is None:
            path.unlink(missing_ok=True)
            return
        coded = {key: presentation_code(value) if isinstance(value, str) else value
                 for key, value in report.items()}
        self._atomic_text(path, json.dumps({**coded, "ts": time.time()}, ensure_ascii=False))

    def live_runtime(self, report: dict[str, object] | None) -> None:
        path = self.root / self.LIVE_RUNTIME_FILE
        if report is None:
            path.unlink(missing_ok=True)
            return
        self._atomic_text(path, json.dumps({**report, "ts": time.time()}, ensure_ascii=False))

    def voice_runtime(self, report: dict[str, object] | None) -> None:
        path = self.root / self.VOICE_RUNTIME_FILE
        if report is None:
            path.unlink(missing_ok=True)
            return
        self._atomic_text(path, json.dumps({**report, "ts": time.time()}, ensure_ascii=False))

    def request_live_stop(self, session_id: str) -> dict[str, object]:
        current = self.read_live_stop_request()
        if current is not None and current.get("session_id") == session_id:
            return current
        request = {"schema_version": 1, "request_id": str(uuid.uuid4()),
                   "session_id": session_id, "requested_at": time.time()}
        self._atomic_text(self.root / self.LIVE_STOP_REQUEST_FILE, json.dumps(request))
        return request

    def read_live_stop_request(self) -> dict[str, object] | None:
        return self._read_json(self.root / self.LIVE_STOP_REQUEST_FILE)

    def live_stop_receipt(self) -> dict[str, object] | None:
        return self._read_json(self.root / self.LIVE_STOP_RECEIPT_FILE)

    def complete_live_stop(self, request: dict[str, object], *, status: str,
                           message: str | None = None) -> None:
        if status not in {"accepted", "failed"}:
            raise ValueError("invalid Live stop receipt status")
        receipt = {"schema_version": 1, "request_id": request.get("request_id"),
                   "session_id": request.get("session_id"), "status": status,
                   "message": message, "completed_at": time.time()}
        self._atomic_text(self.root / self.LIVE_STOP_RECEIPT_FILE,
                          json.dumps(receipt, ensure_ascii=False))
        current = self.read_live_stop_request()
        if current is not None and current.get("request_id") == request.get("request_id"):
            (self.root / self.LIVE_STOP_REQUEST_FILE).unlink(missing_ok=True)

    # -- boutons « couper le micro » / « couper le son » de la fenêtre (Slice 16) ----------------------------
    #: Ce que Voice applique vraiment (`{"microphone", "sound", "request_id", "ts"}`), écrit par Voice seule.
    MUTE_FILE = ".voice_mute"
    #: L'état voulu par la fenêtre, entier (les deux coupures), avec son `request_id` ; écrit par le Control Center,
    #: appliqué par Voice (`jarvis/runtime/voice_mute.py`) qui recopie le `request_id` dans `MUTE_FILE`. Jamais
    #: effacé par Voice (aucune course entre « lire puis effacer » et une nouvelle demande) : une demande est en
    #: attente tant que son `request_id` diffère de celui de `MUTE_FILE`.
    MUTE_REQUEST_FILE = ".voice_mute_request"
    MUTE_TARGETS = ("microphone", "sound")

    def voice_mute(self, report: dict[str, object] | None) -> None:
        """Publier les coupures que Voice applique, ou les effacer (Voice arrêtée)."""

        path = self.root / self.MUTE_FILE
        if report is None:
            path.unlink(missing_ok=True)
            return
        self._atomic_text(path, json.dumps({**report, "ts": time.time()}, ensure_ascii=False))

    def read_voice_mute(self) -> dict[str, object] | None:
        return self._read_json(self.root / self.MUTE_FILE)

    def request_voice_mute(self, changes: dict[str, bool]) -> dict[str, object]:
        """Écrire l'état voulu : la demande encore en attente (sinon l'état appliqué) plus `changes`.

        Deux clics rapides sur deux boutons ne s'écrasent pas : le second part de ce que le premier voulait.
        """

        unknown = set(changes) - set(self.MUTE_TARGETS)
        if unknown or not changes or not all(isinstance(value, bool) for value in changes.values()):
            raise ValueError("invalid voice mute request")
        base = self.read_voice_mute_request() or self.read_voice_mute() or {}
        wanted = {target: base.get(target) is True for target in self.MUTE_TARGETS}
        wanted.update(changes)
        request = {"schema_version": 1, "request_id": str(uuid.uuid4()), **wanted, "requested_at": time.time()}
        self._atomic_text(self.root / self.MUTE_REQUEST_FILE, json.dumps(request))
        return request

    def read_voice_mute_request(self) -> dict[str, object] | None:
        return self._read_json(self.root / self.MUTE_REQUEST_FILE)

    # -- annonces retenues pendant que la personne parle (Slice 13) -------------------------------------------------
    #: Ce que Maestro retient (`{"hold_id", "count", "subject", "subjects", "text", "since", "ts"}`), écrit par Voice seule ;
    #: absent quand rien n'est retenu.
    HOLD_FILE = ".voice_hold"
    #: Le clic de la fenêtre sur la notification : `{"request_id", "hold_id"}`, écrit par le Control Center, lu par Voice.
    HOLD_REQUEST_FILE = ".voice_hold_request"

    def voice_hold(self, view: dict[str, object] | None) -> None:
        path = self.root / self.HOLD_FILE
        if view is None:
            path.unlink(missing_ok=True)
            return
        self._atomic_text(path, json.dumps({**view, "ts": time.time()}, ensure_ascii=False))

    def read_voice_hold(self) -> dict[str, object] | None:
        return self._read_json(self.root / self.HOLD_FILE)

    def request_voice_hold_release(self, hold_id: str | None = None) -> dict[str, object]:
        request = {"schema_version": 1, "request_id": str(uuid.uuid4()), "hold_id": hold_id, "requested_at": time.time()}
        self._atomic_text(self.root / self.HOLD_REQUEST_FILE, json.dumps(request))
        return request

    def read_voice_hold_request(self) -> dict[str, object] | None:
        return self._read_json(self.root / self.HOLD_REQUEST_FILE)

    @staticmethod
    def _read_json(path: Path) -> dict[str, object] | None:
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return value if isinstance(value, dict) else None

    def offline(self) -> None:
        self.reset()
        (self.root / ".voice_heartbeat").unlink(missing_ok=True)

    def alert(self, message: str | None) -> None:
        path = self.root / ".voice_alert"
        if message:
            self._atomic_text(path, message.strip() + "\n")
        else:
            path.unlink(missing_ok=True)

    def waveform(self, samples: list[float]) -> None:
        payload = {"ts": time.time(), "samples": samples[:64]}
        self._atomic_text(self.root / ".voice_waveform", json.dumps(payload))

    # Windows opens files without FILE_SHARE_DELETE, so a reader polling the bus
    # at the same moment makes os.replace fail with PermissionError. Retrying and
    # then writing in place keeps the signal flowing instead of killing the writer.
    REPLACE_ATTEMPTS = 5
    REPLACE_BACKOFF_S = 0.02

    @classmethod
    def _atomic_text(cls, path: Path, content: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(content, encoding="utf-8")
        for attempt in range(cls.REPLACE_ATTEMPTS):
            try:
                tmp.replace(path)
                return
            except PermissionError:
                if attempt + 1 < cls.REPLACE_ATTEMPTS:
                    time.sleep(cls.REPLACE_BACKOFF_S)
        try:
            path.write_text(content, encoding="utf-8")
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass
