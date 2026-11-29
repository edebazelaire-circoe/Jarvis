"""Activité de Maestro pour Symphonia Desktop : `GET /api/maestro/activity` (contrat `maestro.activity` v1).

Contrat : `docs/symphonia-assistant-mode.md` § 8 bis. Fixture partagée, identique à l'octet dans le dépôt
Symphonia : `tests/fixtures/maestro_activity/orb_activity_v1.json`.

**Ce que la boule montre, et rien d'autre.** La boule du Control Center (thème Cosmos,
`control_center_work.js`, `setSnapshot({state, online})`) reçoit deux faits de `GET /api/status` :
`voice_state` et `voice_online`. Ils viennent du bus visuel que Voice écrit (`VisualSignalBus` :
`<racine runtime>/.voice_state` et `.voice_heartbeat`). Ce module les lit **par la même règle**
(`read_voice_signal`, que `status()` appelle aussi) et les publie dans une enveloppe versionnée, pour que la boule
de l'accueil de Symphonia (Desktop) montre la même activité que la fenêtre de Maestro :

    {"schema": "maestro.activity", "schema_version": 1,
     "epoch": "<identifiant de ce Control Center>", "seq": <entier, +1 à chaque changement observé>,
     "at": <instant de la lecture, ms Unix>, "online": <Voice bat>, "state": "<état de la boule>"}

- `state` ∈ `ORB_STATES` (un contenu illisible ou inconnu du fichier devient `idle`, comme la boule le fait) ;
  `idle` quand Voice ne bat plus — `online` dit alors `false` et la boule passe au gris.
- `epoch` change à chaque démarrage du Control Center ; `seq` croît d'une unité chaque fois que la paire
  (`state`, `online`) lue diffère de la précédente, dans cette époque. Un lecteur ordonne donc ses lectures par
  (`epoch`, `seq`) sans comparer d'horloges.
- **Aucun contenu** : ni transcription, ni texte, ni audio, ni forme d'onde, ni nom — deux faits et trois repères.
- **Lecture seule** : ce module n'écrit rien (la remise à zéro d'un bus périmé reste à `status()`, qui la faisait
  déjà). **Boucle locale seulement** : la route est dans `READ_GUARDED_ROUTES` du Control Center (Host et Origin de
  boucle locale, jamais `Sec-Fetch-Site: cross-site`), et le Control Center n'écoute que sur 127.0.0.1.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import threading
import time
from typing import Any, Callable
import uuid

from jarvis.runtime.visual_signals import VisualSignalBus

#: Nom et version de l'enveloppe. Un champ ajouté plus tard reste en version 1 (le lecteur ignore ce qu'il ne
#: connaît pas) ; un champ changé de sens fait une version 2.
SCHEMA = "maestro.activity"
SCHEMA_VERSION = 1
#: La route, sur le serveur du Control Center (`ui_url` du § 9.4).
ROUTE = "/api/maestro/activity"
#: Les états que la boule sait dessiner (ceux que `VisualSignalBus.state` accepte).
ORB_STATES = frozenset(VisualSignalBus.VALID_STATES)
#: Les clés de l'enveloppe, dans l'ordre où elles sont écrites (épinglées par la fixture partagée).
PAYLOAD_KEYS = ("schema", "schema_version", "epoch", "seq", "at", "online", "state")


@dataclass(frozen=True)
class VoiceSignal:
    """Ce que la boule reçoit : l'état écrit par Voice (brut) et si Voice bat."""

    state: str
    online: bool


def read_voice_signal(runtime_root: Path, *, max_age_s: float, now: float | None = None) -> VoiceSignal:
    """La règle de `GET /api/status` : Voice est en ligne quand son battement a au plus `max_age_s` secondes ;
    l'état n'est lu que dans ce cas (sinon `idle`). Un fichier absent ou illisible n'est pas une erreur : c'est
    l'état normal d'une voix arrêtée ou pas encore démarrée."""

    moment = time.time() if now is None else now
    online = False
    try:
        beat = float((runtime_root / ".voice_heartbeat").read_text(encoding="utf-8").strip())
        online = max(0.0, moment - beat) <= max_age_s
    except (OSError, ValueError):
        pass  # intentionnel : pas de battement lisible = Voice hors ligne, ce que `online = False` dit déjà.
    state = "idle"
    if online:
        try:
            state = (runtime_root / ".voice_state").read_text(encoding="utf-8").strip() or "idle"
        except OSError:
            pass  # intentionnel : Voice bat mais n'a pas encore écrit d'état ; la boule montre alors `idle`.
    return VoiceSignal(state=state, online=online)


def orb_state(raw: str) -> str:
    """L'état tel que la boule le dessine : un état inconnu de `ORB_STATES` devient `idle` (`setSnapshot`)."""

    return raw if raw in ORB_STATES else "idle"


class MaestroActivity:
    """L'enveloppe `maestro.activity` d'un Control Center : une époque par instance, un compteur de changements."""

    def __init__(self, runtime_root: Path, *, max_age_s: float, clock: Callable[[], float] = time.time,
                 epoch: str | None = None) -> None:
        self.runtime_root = runtime_root
        self.max_age_s = max_age_s
        self._clock = clock
        self.epoch = epoch or uuid.uuid4().hex
        self._seq = 0
        self._last: tuple[str, bool] | None = None
        # Les lectures arrivent sur la boucle aiohttp, mais un test ou un outil peut lire depuis un fil : le
        # compteur ne doit jamais sauter ni reculer.
        self._lock = threading.Lock()

    def snapshot(self) -> dict[str, Any]:
        """Lit le bus visuel maintenant et rend l'enveloppe (jamais d'exception pour un fichier absent)."""

        now = self._clock()
        signal = read_voice_signal(self.runtime_root, max_age_s=self.max_age_s, now=now)
        pair = (orb_state(signal.state), signal.online)
        with self._lock:
            if pair != self._last:
                self._seq += 1
                self._last = pair
            seq = self._seq
        return {"schema": SCHEMA, "schema_version": SCHEMA_VERSION, "epoch": self.epoch, "seq": seq,
                "at": int(now * 1000), "online": pair[1], "state": pair[0]}
