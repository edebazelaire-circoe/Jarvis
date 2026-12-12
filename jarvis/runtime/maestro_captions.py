"""Sous-titres de Maestro : ce que Maestro prononce, écrit par Voice, lu par sa fenêtre.

Contrat : `docs/symphonia-assistant-mode.md` § 8 ter. Décision Humain du 2026-12-11 : les sous-titres s'affichent
dans la fenêtre de Maestro (pas sur l'accueil de Symphonia) et ne montrent **que la voix de Maestro**, jamais ce que
la personne dit.

**Écriture (Voice).** `MaestroCaptions` reçoit du bridge (`RealtimeConversationBridge`) les transcriptions de sortie
du fournisseur (`realtime.assistant_transcript_delta`, puis `realtime.assistant_transcript` quand le fournisseur en
donne une finale) **au rythme de la lecture** : le bridge les fait passer par sa file de lecture, derrière l'audio qui
les précède, si bien que le texte suit la voix au lieu de la devancer. Un barge-in efface le sous-titre et la sortie
coupée n'en écrit plus. L'état tient dans `<racine runtime>/.voice_caption` (même bus que `.voice_state`), réécrit au
plus toutes les `WRITE_EVERY_S` secondes (le dernier texte part toujours) :

    {"id": "<sortie>", "text": "<tout ce qui a été dit de cette sortie>", "final": false, "ts": <s Unix>}

**Lecture (Control Center).** `GET /api/maestro/caption` (`read_caption`) rend l'enveloppe `maestro.caption` v1 :

    {"schema": "maestro.caption", "schema_version": 1, "online": <Voice bat>, "state": "<état de la boule>",
     "id": "<sortie>" | null, "text": "<texte>", "final": <bool>, "age_ms": <âge du dernier mot> | null}

Voice hors ligne, fichier absent, illisible ou plus vieux que `MAX_AGE_S` : `text` vide. La fenêtre décide seule de
ce qu'elle montre (la phrase en cours) et quand elle l'efface. Boucle locale seulement (`READ_GUARDED_ROUTES`) :
le texte de Maestro ne sort jamais de la machine par cette route. Rien n'est journalisé par lecture.
"""

from __future__ import annotations

import asyncio
from collections import deque
import json
from pathlib import Path
import time
from typing import Any, Callable, Iterable

from jarvis.runtime.maestro_activity import orb_state, read_voice_signal
from jarvis.runtime.visual_signals import VisualSignalBus

SCHEMA = "maestro.caption"
SCHEMA_VERSION = 1
ROUTE = "/api/maestro/caption"
CAPTION_FILE = ".voice_caption"
#: Messages du fournisseur qui portent le texte prononcé par Maestro.
DELTA_EVENT = "realtime.assistant_transcript_delta"
FINAL_EVENT = "realtime.assistant_transcript"
CAPTION_EVENTS = frozenset({DELTA_EVENT, FINAL_EVENT})
#: Au plus une écriture du fichier par intervalle : un fournisseur envoie des dizaines de fragments par seconde.
WRITE_EVERY_S = 0.1
#: Un sous-titre plus vieux n'est plus rendu (une voix tuée sans nettoyage ne laisse pas sa dernière phrase).
MAX_AGE_S = 60.0
#: Le fichier garde la fin du texte d'une sortie, coupée à un espace : la fenêtre n'en montre que la phrase en cours.
MAX_TEXT_CHARS = 4000
PAYLOAD_KEYS = ("schema", "schema_version", "online", "state", "id", "text", "final", "age_ms")


def _identity(payload: dict[str, Any]) -> str:
    """La sortie d'un fragment, par la règle du bridge (`_output_identity`) : demande de parole, sinon sortie."""

    return str(payload.get("speech_id") or payload.get("output_id") or "maestro")


def _bounded(text: str) -> str:
    if len(text) <= MAX_TEXT_CHARS:
        return text
    tail = text[-MAX_TEXT_CHARS:]
    space = tail.find(" ")
    return tail[space + 1:] if 0 <= space < 80 else tail


class MaestroCaptions:
    """Le sous-titre courant de Voice : une sortie à la fois, la plus récente gagne."""

    def __init__(self, runtime_root: Path, *, clock: Callable[[], float] = time.time,
                 write_every_s: float = WRITE_EVERY_S) -> None:
        self.path = Path(runtime_root) / CAPTION_FILE
        self._clock = clock
        self._every = write_every_s
        self._id: str | None = None
        self._text = ""
        self._final = False
        self._cut: deque[str] = deque(maxlen=64)
        self._last_write = float("-inf")
        self._pending: asyncio.TimerHandle | None = None

    @property
    def current(self) -> dict[str, Any] | None:
        if self._id is None:
            return None
        return {"id": self._id, "text": self._text, "final": self._final}

    def observe(self, message_type: str, payload: dict[str, Any] | None) -> None:
        """Ajouter ce que Maestro vient de dire (fragment ou finale du fournisseur)."""

        if message_type not in CAPTION_EVENTS:
            return
        payload = payload or {}
        key = _identity(payload)
        if key in self._cut:
            return
        text = str(payload.get("text") or "")
        if key != self._id:
            if message_type == DELTA_EVENT and not text.strip():
                return
            self._id, self._text, self._final = key, "", False
        if message_type == FINAL_EVENT:
            if text.strip():
                self._text = _bounded(text.strip())
            self._final = True
        else:
            self._text = _bounded(self._text + text)
        self._schedule()

    def cut(self, keys: Iterable[str] = ()) -> None:
        """Barge-in : le sous-titre disparaît et les sorties coupées n'en écrivent plus."""

        for key in keys:
            if key and key not in self._cut:
                self._cut.append(str(key))
        if self._id is not None and self._id not in self._cut:
            self._cut.append(self._id)
        self.clear()

    def clear(self) -> None:
        self._id, self._text, self._final = None, "", False
        if self._pending is not None:
            self._pending.cancel()
            self._pending = None
        self.path.unlink(missing_ok=True)

    def _schedule(self) -> None:
        if self._pending is not None:
            return
        wait = self._last_write + self._every - self._clock()
        if wait <= 0:
            self._write()
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._write()
            return
        self._pending = loop.call_later(wait, self._flush)

    def _flush(self) -> None:
        self._pending = None
        self._write()

    def _write(self) -> None:
        self._last_write = self._clock()
        if self._id is None:
            return
        VisualSignalBus._atomic_text(self.path, json.dumps(
            {"id": self._id, "text": self._text, "final": self._final, "ts": self._last_write}, ensure_ascii=False))


def read_caption(runtime_root: Path, *, heartbeat_max_age_s: float, now: float | None = None) -> dict[str, Any]:
    """L'enveloppe `maestro.caption` v1 (jamais d'exception pour un fichier absent ou abîmé)."""

    moment = time.time() if now is None else now
    signal = read_voice_signal(runtime_root, max_age_s=heartbeat_max_age_s, now=moment)
    caption: dict[str, Any] = {}
    if signal.online:
        try:
            value = json.loads((Path(runtime_root) / CAPTION_FILE).read_text(encoding="utf-8"))
            if isinstance(value, dict):
                caption = value
        except (OSError, ValueError):
            pass  # intentionnel : pas encore de sous-titre (ou en cours d'écriture) = rien à montrer.
    ts = caption.get("ts")
    age = moment - float(ts) if isinstance(ts, (int, float)) else None
    fresh = age is not None and age <= MAX_AGE_S and isinstance(caption.get("text"), str)
    return {"schema": SCHEMA, "schema_version": SCHEMA_VERSION, "online": signal.online,
            "state": orb_state(signal.state),
            "id": str(caption.get("id")) if fresh and caption.get("id") else None,
            "text": caption["text"] if fresh else "",
            "final": bool(caption.get("final")) if fresh else False,
            "age_ms": int(max(0.0, age) * 1000) if fresh and age is not None else None}
