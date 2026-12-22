"""Les valeurs d'identité de Maestro encore rangées sur ce PC, le temps de la migration vers Symphonia.

`control-center-settings.json` : `live_voice`, `live_voice_previous`, `custom_voices` et la surcharge de prompt
`live.duplex.addition`. Elles sont importées une fois par Core (`adapters/symphonia_identity.py`), puis retirées du
fichier après en avoir écrit une copie `maestro-identity-backup-<horodatage>.json` à côté (jamais écrasée, jamais relue
par Maestro). Aucune valeur n'est abandonnée en silence.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from jarvis.runtime import voice_profiles as vp
from jarvis.runtime import voice_stack
from jarvis.runtime.architecture_graph import FileSettingsStore
from jarvis.runtime.prompt_overrides import PROMPT_OVERRIDES_SETTING, stored_prompt_override_document

ADDITION_PROMPT_ID = "live.duplex.addition"
BACKUP_PREFIX = "maestro-identity-backup-"
_VOICE_KEYS = (vp.LIVE_VOICE_SETTING, vp.LIVE_VOICE_PREVIOUS_SETTING, vp.CUSTOM_VOICES_SETTING)


def _override_entry(settings: dict[str, Any]) -> Any:
    document = settings.get(PROMPT_OVERRIDES_SETTING)
    entries = document.get("overrides") if isinstance(document, dict) else None
    return entries.get(ADDITION_PROMPT_ID) if isinstance(entries, dict) else None


def _effective_addition(settings: dict[str, Any]) -> str:
    """Le texte réellement appliqué aujourd'hui : une surcharge périmée ou refusée n'est pas importée."""

    from jarvis.runtime.prompt_catalog import default_prompt_registry

    layers = default_prompt_registry().inspect(stored_prompt_override_document(settings))["layers"]
    return next(item["current_text"] for item in layers if item["prompt_id"] == ADDITION_PROMPT_ID)


class LocalIdentityStore:
    def __init__(self, runtime_root: Path | str) -> None:
        self.runtime_root = Path(runtime_root)
        self.settings = FileSettingsStore(self.runtime_root)

    def pending(self) -> bool:
        settings = self.settings.read()
        return any(key in settings for key in _VOICE_KEYS) or _override_entry(settings) is not None

    def import_body(self) -> dict[str, Any]:
        """Le corps de `POST /api/maestro/identity/import`. Sans voix GPT-Live choisie, la voix partagée que le PC
        emploie réellement est importée, pour que le téléphone parle avec la même."""

        settings = self.settings.read()
        spec = voice_stack.OPENAI_REALTIME
        shared = str(voice_stack.settings_for(settings, spec.id).get("voice") or "").strip() \
            or str(spec.defaults().get("voice"))
        choice = vp.resolve_live_voice(settings, shared)
        body: dict[str, Any] = {"addition": _effective_addition(settings),
                                "custom_voices": [profile.to_payload() for profile in vp.inventory(settings)]}
        if vp.is_builtin_voice(choice.selected.voice_id) or vp.find_profile(settings, choice.selected.voice_id):
            body["live_voice"] = choice.selected.voice_id
        previous = settings.get(vp.LIVE_VOICE_PREVIOUS_SETTING)
        if vp.is_builtin_voice(previous) or (isinstance(previous, str) and vp.find_profile(settings, previous)):
            body["previous_voice"] = previous
        return body

    def retire(self) -> str | None:
        """Sauvegarder puis retirer les valeurs locales ; rend le chemin de la copie, `None` s'il n'y avait rien."""

        settings = self.settings.read()
        removed: dict[str, Any] = {key: settings[key] for key in _VOICE_KEYS if key in settings}
        entry = _override_entry(settings)
        if entry is not None:
            removed[f"{PROMPT_OVERRIDES_SETTING}.{ADDITION_PROMPT_ID}"] = entry
        if not removed:
            return None
        backup = self._write_backup(removed)
        # Relu juste avant d'écrire : un autre réglage enregistré entre-temps n'est pas écrasé.
        settings = self.settings.read()
        for key in _VOICE_KEYS:
            settings.pop(key, None)
        if _override_entry(settings) is not None:
            del settings[PROMPT_OVERRIDES_SETTING]["overrides"][ADDITION_PROMPT_ID]
        self.settings.write(settings)
        return str(backup)

    def _write_backup(self, removed: dict[str, Any]) -> Path:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        path = self.runtime_root / f"{BACKUP_PREFIX}{stamp}.json"
        with path.open("x", encoding="utf-8") as handle:
            json.dump({"saved_at": stamp, "values": removed}, handle, ensure_ascii=False, indent=2)
        return path
