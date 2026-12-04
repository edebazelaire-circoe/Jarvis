"""Le flux de la main `barehands.remote` v1 : vocabulaire, bornes et validation (contrat C4, `docs/barehands-contracts.md` § 18).

Bare Hands pilote Symphonia Desktop (décision Humain D1 de la tâche `maestro-hands-welcome-open-pages`) : la caméra
reste dans la fenêtre de Maestro, la page du Control Center publie ce que la main fait, Symphonia Desktop le lit et le
rejoue sur sa fenêtre principale. Ce module tient la **forme** du flux, sans E/S : ce qu'une image contient, ce que la
page a le droit d'envoyer, et l'enveloppe que le serveur diffuse. Le transport (anneau borné, SSE, lecteurs) est
`jarvis/runtime/barehands_remote.py` ; la page est `jarvis/runtime/control_center_barehands_remote.js`.

Fixtures partagées, identiques à l'octet dans Symphonia : `tests/fixtures/barehands_remote/*.json`.

**Une image** (ce que Desktop lit, une par `data:` du flux) :

    {"schema": "barehands.remote", "schema_version": 1, "epoch": "bhr_…", "seq": 12, "at": <ms Unix>,
     "lifecycle": "active", "target": "symphonia",
     "hands": [{"slot": 0, "shown": true, "x": .41, "y": .63, "pressed": false, "secondary_pressed": false,
                "progress": .12}],
     "events": [{"phase": "down", "channel": "primary", "slot": 0, "x": .25, "y": .3, "intent": "undecided",
                 "t": <ms Unix>}]}

- `epoch`, `seq`, `at` sont posés par le **serveur** (jamais par la page) : `epoch` neuf à chaque démarrage du Control
  Center, `seq` strictement croissant dans l'époque, `at` l'instant de publication.
- `x`, `y` ∈ [0, 1] : le point **visé** (pas la paume) dans le cadre de travail de la main — après miroir et marge —,
  donc indépendant de la taille de la fenêtre de Maestro.

**Invariant de confiance (H5)** : le flux est la main de la personne et rien d'autre. Seule la page du Control Center
écrit (route `POST …/frames`, Origin de la page exigé) ; aucun chemin du cerveau, du MCP, d'un agent ou du PA n'en
écrit. Ce module n'offre donc aucune fabrique d'image « au nom de » quelqu'un : il valide ce que la page envoie.
"""

from __future__ import annotations

import json
import math
from typing import Any

#: Nom et version de l'enveloppe. Un champ ajouté plus tard reste en version 1 (le lecteur ignore ce qu'il ne connaît
#: pas) ; un champ changé de sens fait une version 2.
SCHEMA = "barehands.remote"
SCHEMA_VERSION = 1

#: Routes du Control Center. La première n'est écrite que par la page ; la seconde n'est lue que par Desktop.
FRAMES_ROUTE = "/api/barehands/remote/frames"
STREAM_ROUTE = "/api/barehands/remote/stream"
ROUTE_PREFIX = "/api/barehands/remote"

#: États du contrôleur de la page (`control_center_barehands.js`, `STATE`), `starting` compris.
LIFECYCLES: tuple[str, ...] = ("off", "starting", "sleep", "active", "error")
#: Où la main agit : la fenêtre principale de Symphonia Desktop, ou la page de Maestro elle-même.
TARGET_SYMPHONIA = "symphonia"
TARGET_CONTROL_CENTER = "control_center"
TARGETS: tuple[str, ...] = (TARGET_SYMPHONIA, TARGET_CONTROL_CENTER)
#: Le moteur de pincement de la page (`PINCH_PHASE`, `PINCH_CHANNEL`, `PINCH_INTENT` du contrat de page) ; `approach`
#: n'est pas publié (rien à rejouer).
PHASES: tuple[str, ...] = ("down", "move", "up", "cancel")
CHANNELS: tuple[str, ...] = ("primary", "secondary")
INTENTS: tuple[str, ...] = ("undecided", "click", "drag")
#: `MAX_HANDS` du contrat de page.
SLOTS: tuple[int, ...] = (0, 1)

#: Les clés de l'enveloppe, dans l'ordre où elles sont écrites (épinglées par les fixtures).
PAYLOAD_KEYS: tuple[str, ...] = ("schema", "schema_version", "epoch", "seq", "at", "lifecycle", "target", "hands",
                                 "events")
#: Ce que la page envoie pour une image : l'enveloppe sans ce que le serveur pose.
FRAME_KEYS: frozenset[str] = frozenset({"lifecycle", "target", "hands", "events"})
HAND_KEYS: tuple[str, ...] = ("slot", "shown", "x", "y", "pressed", "secondary_pressed", "progress")
EVENT_KEYS: tuple[str, ...] = ("phase", "channel", "slot", "x", "y", "intent", "t")

#: Cadence maximale de publication de la page, en images par seconde (contrat C4).
MAX_FRAMES_PER_SECOND = 60
#: Un lot de la page : au plus une seconde d'images.
MAX_FRAMES_PER_BATCH = MAX_FRAMES_PER_SECOND
#: Événements d'une image : un pincement produit au plus quelques événements par main et par image.
MAX_EVENTS_PER_FRAME = 16
#: Une image diffusée tient dans un `data:` de 8 KiB (contrat C4) ; avec deux mains et seize événements elle en pèse
#: moins de 2.
MAX_FRAME_BYTES = 8 * 1024
#: Corps d'un lot : soixante images bornées, plus l'enveloppe du lot.
MAX_BATCH_BYTES = MAX_FRAMES_PER_BATCH * MAX_FRAME_BYTES + 1024
#: Préfixe de l'époque (`bhr_` + 12 hexadécimaux, la forme des fixtures).
EPOCH_PREFIX = "bhr_"

#: Codes stables des refus (corps `{"error": {code, message}}` et en-tête `X-Jarvis-Error-Code`).
FRAME_INVALID = "barehands_remote_frame_invalid"
BATCH_INVALID = "barehands_remote_batch_invalid"
BATCH_TOO_LARGE = "barehands_remote_batch_too_large"
#: Un écrivain qui n'est pas la page du Control Center (H5) : pas d'Origin, une autre origine, un autre service local.
WRITER_REFUSED = "barehands_remote_writer_refused"
BAD_REQUEST = "barehands_remote_bad_request"


class RemoteFrameError(ValueError):
    """Un lot ou une image refusés, avec un code stable et le statut HTTP qui va avec."""

    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


def _closed(raw: object, keys: frozenset[str] | tuple[str, ...], where: str, *, required: bool = True) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise RemoteFrameError(FRAME_INVALID, f"{where} doit être un objet JSON")
    unknown = set(raw) - set(keys)
    if unknown:
        raise RemoteFrameError(FRAME_INVALID, f"{where} : champ inconnu {', '.join(sorted(map(str, unknown)))}")
    if required:
        missing = [key for key in keys if key not in raw]
        if missing:
            raise RemoteFrameError(FRAME_INVALID, f"{where} : champ absent {', '.join(missing)}")
    return raw


def _choice(value: object, allowed: tuple[Any, ...], where: str) -> Any:
    # `True in (0, 1)` est vrai en Python : un booléen n'est jamais une fente ni un nom.
    if isinstance(value, bool) or value not in allowed:
        raise RemoteFrameError(FRAME_INVALID, f"{where} doit être {' | '.join(map(str, allowed))}")
    return value


def _flag(value: object, where: str) -> bool:
    if not isinstance(value, bool):
        raise RemoteFrameError(FRAME_INVALID, f"{where} doit être un booléen")
    return value


def _unit(value: object, where: str) -> float:
    """Un nombre fini de [0, 1]. Hors bornes = refus : une page qui sort du cadre a un défaut, Desktop ne devine pas."""

    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise RemoteFrameError(FRAME_INVALID, f"{where} doit être un nombre")
    if not 0.0 <= float(value) <= 1.0:
        raise RemoteFrameError(FRAME_INVALID, f"{where} doit être dans [0, 1]")
    return float(value) if isinstance(value, float) else int(value)


def _instant(value: object, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise RemoteFrameError(FRAME_INVALID, f"{where} doit être un entier de millisecondes Unix")
    return value


def parse_hand(raw: object, where: str) -> dict[str, Any]:
    hand = _closed(raw, HAND_KEYS, where)
    return {"slot": _choice(hand["slot"], SLOTS, where + ".slot"), "shown": _flag(hand["shown"], where + ".shown"),
            "x": _unit(hand["x"], where + ".x"), "y": _unit(hand["y"], where + ".y"),
            "pressed": _flag(hand["pressed"], where + ".pressed"),
            "secondary_pressed": _flag(hand["secondary_pressed"], where + ".secondary_pressed"),
            "progress": _unit(hand["progress"], where + ".progress")}


def parse_event(raw: object, where: str) -> dict[str, Any]:
    event = _closed(raw, EVENT_KEYS, where)
    return {"phase": _choice(event["phase"], PHASES, where + ".phase"),
            "channel": _choice(event["channel"], CHANNELS, where + ".channel"),
            "slot": _choice(event["slot"], SLOTS, where + ".slot"),
            "x": _unit(event["x"], where + ".x"), "y": _unit(event["y"], where + ".y"),
            "intent": _choice(event["intent"], INTENTS, where + ".intent"), "t": _instant(event["t"], where + ".t")}


def parse_frame(raw: object, where: str = "frame") -> dict[str, Any]:
    """Une image envoyée par la page (sans `schema`, `epoch`, `seq`, `at`) → l'image validée, champs dans l'ordre."""

    frame = _closed(raw, FRAME_KEYS, where)
    hands, events = frame["hands"], frame["events"]
    if not isinstance(hands, list) or len(hands) > len(SLOTS):
        raise RemoteFrameError(FRAME_INVALID, f"{where}.hands doit être une liste d'au plus {len(SLOTS)} mains")
    if not isinstance(events, list) or len(events) > MAX_EVENTS_PER_FRAME:
        raise RemoteFrameError(FRAME_INVALID,
                               f"{where}.events doit être une liste d'au plus {MAX_EVENTS_PER_FRAME} événements")
    parsed_hands = [parse_hand(hand, f"{where}.hands[{index}]") for index, hand in enumerate(hands)]
    if len({hand["slot"] for hand in parsed_hands}) != len(parsed_hands):
        raise RemoteFrameError(FRAME_INVALID, f"{where}.hands : deux mains sur la même fente")
    return {"lifecycle": _choice(frame["lifecycle"], LIFECYCLES, where + ".lifecycle"),
            "target": _choice(frame["target"], TARGETS, where + ".target"),
            "hands": parsed_hands,
            "events": [parse_event(event, f"{where}.events[{index}]") for index, event in enumerate(events)]}


def parse_batch(raw: object) -> list[dict[str, Any]]:
    """Le corps de `POST /api/barehands/remote/frames` : `{"frames": [...]}`, 1 à `MAX_FRAMES_PER_BATCH` images.

    Tout ou rien : une seule image fausse refuse le lot, parce qu'une image sautée en silence au milieu d'un pincement
    ferait rejouer à Desktop un `down` sans son `up`."""

    if not isinstance(raw, dict) or set(raw) != {"frames"}:
        raise RemoteFrameError(BATCH_INVALID, "le lot doit être exactement {\"frames\": [...]}")
    frames = raw["frames"]
    if not isinstance(frames, list) or not 1 <= len(frames) <= MAX_FRAMES_PER_BATCH:
        raise RemoteFrameError(BATCH_INVALID, f"frames doit être une liste de 1 à {MAX_FRAMES_PER_BATCH} images")
    return [parse_frame(frame, f"frames[{index}]") for index, frame in enumerate(frames)]


def envelope(frame: dict[str, Any], *, epoch: str, seq: int, at: int) -> dict[str, Any]:
    """L'image diffusée : l'enveloppe complète, dans l'ordre de `PAYLOAD_KEYS`."""

    return {"schema": SCHEMA, "schema_version": SCHEMA_VERSION, "epoch": epoch, "seq": seq, "at": at,
            "lifecycle": frame["lifecycle"], "target": frame["target"], "hands": frame["hands"],
            "events": frame["events"]}


def encode(payload: dict[str, Any]) -> str:
    """Une image en une ligne JSON compacte (une par `data:`), bornée à `MAX_FRAME_BYTES`."""

    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if len(text.encode("utf-8")) > MAX_FRAME_BYTES:
        raise RemoteFrameError(FRAME_INVALID, f"une image dépasse {MAX_FRAME_BYTES} octets", 413)
    return text


__all__ = [
    "BAD_REQUEST", "BATCH_INVALID", "BATCH_TOO_LARGE", "CHANNELS", "EPOCH_PREFIX", "EVENT_KEYS", "FRAMES_ROUTE",
    "FRAME_INVALID", "FRAME_KEYS", "HAND_KEYS", "INTENTS", "LIFECYCLES", "MAX_BATCH_BYTES", "MAX_EVENTS_PER_FRAME",
    "MAX_FRAMES_PER_BATCH", "MAX_FRAMES_PER_SECOND", "MAX_FRAME_BYTES", "PAYLOAD_KEYS", "PHASES", "ROUTE_PREFIX",
    "RemoteFrameError", "SCHEMA", "SCHEMA_VERSION", "SLOTS", "STREAM_ROUTE", "TARGETS", "TARGET_CONTROL_CENTER",
    "TARGET_SYMPHONIA", "WRITER_REFUSED", "encode", "envelope", "parse_batch", "parse_event", "parse_frame",
    "parse_hand",
]
