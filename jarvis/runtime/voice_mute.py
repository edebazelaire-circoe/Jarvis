"""Boutons « couper le micro » / « couper le son » de la fenêtre de Maestro, côté Voice (Slice 16).

La fenêtre (`control_center.html`) ne parle pas à Voice : elle écrit l'état voulu par `POST /api/voice/mute`, que le
Control Center pose dans `<racine runtime>/.voice_mute_request` (`VisualSignalBus.request_voice_mute`). Cette boucle,
lancée par le composition root de Voice à côté de la supervision, relit ce fichier toutes les `POLL_S` secondes,
applique ce qui change à `PersistentVoiceRuntime` (`set_microphone_muted`, `set_sound_muted`) et publie ce qui est
**réellement** appliqué dans `.voice_mute` avec le `request_id` traité. La page ne montre jamais que ce fichier-là.

Contrat : `docs/voice-lifecycle.md` › *Mute buttons*. Une panne ne fait jamais tomber Voice : elle est journalisée
une fois par épisode (`voice.mute.apply_failed`) et la boucle continue.
"""

from __future__ import annotations

import asyncio

from jarvis.runtime.visual_signals import VisualSignalBus

#: Délai entre deux lectures de la demande : un clic s'applique en moins d'un cinquième de seconde (« comme dans
#: Teams »), pour le prix d'une lecture de fichier.
POLL_S = 0.15


async def apply_voice_mute_request(voice, signals: VisualSignalBus, journal, handled_request_id: str | None) -> str | None:
    """Appliquer au plus une demande nouvelle ; publier l'état appliqué. Rend le dernier `request_id` traité."""

    request = signals.read_voice_mute_request()
    request_id = request.get("request_id") if isinstance(request, dict) else None
    if not isinstance(request_id, str) or request_id == handled_request_id:
        return handled_request_id
    wanted = {target: request.get(target) for target in VisualSignalBus.MUTE_TARGETS}
    if not all(isinstance(value, bool) for value in wanted.values()):
        if journal is not None:
            journal.emit("voice.mute.request_invalid", "Demande de coupure illisible : ignorée", level="warning",
                         data={"code": "voice_mute_request_invalid", "request_id": request_id})
        publish_voice_mute(voice, signals, request_id=request_id)
        return request_id
    await voice.set_microphone_muted(wanted["microphone"], source="window")
    voice.set_sound_muted(wanted["sound"], source="window")
    publish_voice_mute(voice, signals, request_id=request_id)
    if journal is not None:
        journal.emit("voice.mute.applied", "Coupures de la fenêtre appliquées",
                     data={"request_id": request_id, **voice.mute_report()})
    return request_id


def publish_voice_mute(voice, signals: VisualSignalBus, *, request_id: str | None) -> None:
    signals.voice_mute({**voice.mute_report(), "request_id": request_id})


async def voice_mute_loop(voice, signals: VisualSignalBus, journal=None, *, poll_s: float = POLL_S) -> None:
    """Servir les boutons de la fenêtre tant que Voice vit. Publie d'abord l'état de départ (rien de coupé)."""

    handled: str | None = None
    failing = False
    try:
        publish_voice_mute(voice, signals, request_id=None)
    except Exception as exc:  # noqa: BLE001 - capture: the loop below retries the publication on the next request
        if journal is not None:
            journal.emit("voice.mute.publish_failed", f"État des coupures non publié : {type(exc).__name__}",
                         level="warning", data={"code": "voice_mute_publish_failed",
                                                "exception_type": type(exc).__name__})
    while True:
        try:
            handled = await apply_voice_mute_request(voice, signals, journal, handled)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - capture: said once per episode, Voice keeps running
            if not failing and journal is not None:
                journal.emit("voice.mute.apply_failed", f"Coupure de la fenêtre non appliquée : {type(exc).__name__}",
                             level="error", data={"code": "voice_mute_apply_failed",
                                                  "exception_type": type(exc).__name__})
            failing = True
        else:
            failing = False
        await asyncio.sleep(poll_s)
