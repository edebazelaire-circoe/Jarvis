"""Mode assistant Symphonia : « un seul cerveau répond » (`docs/symphonia-assistant-mode.md` § 3, Slice 05).

En mode assistant, la seule source d'une réponse de fond est `BrainOrchestrator` → backend Symphonia (le PA). Ce
module porte la **politique** appliquée par chaque surface qui pourrait faire répondre un modèle local ; le mode
lui-même vient du résolveur unique (`jarvis.domain.symphonia_assistant.resolve_assistant_mode`), jamais d'ailleurs.

| Chemin local | Fermeture | Où elle s'applique |
| --- | --- | --- |
| Voix `legacy`, Simple, Front Brain, Duplex (le modèle vocal répond lui-même) | composition **forcée** en compatibilité `continuous_brain` (catalogue vide, chaque tour complet part à Core) ; `voice_arch`, `voice_architecture` et `JARVIS_VOICE_ARCH` sont ignorés, rien n'est réécrit | `voice_composition.resolve_voice_composition` (Voix, Control Center, graphe, bascule de Voix) |
| Délégation Voix → Back Brain | composée à `False` | même endroit |
| `ClaudeGateway` (agent du Control Center joint par la Voix) | jamais construit (capture continue) | `app._run_voice_v2` |
| Agent local interrogé sans Core (`/api/agent/ask`, `/send`, `/start`, `/restart`, `/console/open`, `/bindings/activate`) | refus `409` `assistant_mode_local_brain_refused` ; agent local jamais démarré | `ControlCenter` |
| Choix du cerveau principal (`provider`, `model` du cerveau Core, `cli.agent`, `voice_arch`, `voice_architecture`) | verrouillé : `423 brain_config_field_locked` (fenêtre du cerveau), `409 assistant_mode_setting_locked` (`POST /api/settings`) sur un **changement** ; la valeur enregistrée est conservée | `BrainConfigService`, `ControlCenter.save_settings` |

Les réglages et effets de Jarvis restent (D06) : rien n'est effacé, une valeur enregistrée reprend effet en mode local.
"""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
import os
from typing import Any

from jarvis.domain.symphonia_assistant import LOCAL_BRAIN_REFUSED, AssistantModeConfig, resolve_assistant_mode

# `LOCAL_BRAIN_REFUSED` (refus d'une route qui ferait répondre un cerveau local, § 3) vit dans le contrat typé : Core
# (route Back Brain, `jarvis.protocol.server`) le renvoie aussi, et le protocole n'importe pas `jarvis.runtime`.
#: Refus stable d'un changement de réglage qui contredit le mode (`POST /api/settings`).
SETTING_LOCKED = "assistant_mode_setting_locked"
#: Pile vocale sans contrôles de sortie sémantiques (Gemini Live) : la Voix refuse de démarrer.
VOICE_STACK_REFUSED = "assistant_mode_voice_stack_refused"

#: Réglages (`control-center-settings.json`) qui choisissent qui répond : un changement est refusé en mode assistant.
LOCKED_SETTINGS: tuple[str, ...] = ("agent_cli", "voice_arch", "voice_architecture")
#: Architecture vocale imposée : la surface capte, Core (donc le PA) répond.
CONTAINED_VOICE_ARCH = "continuous_brain"
_VOICE_ARCHITECTURE_SETTING = "voice_architecture"
_VOICE_SURFACE_SETTING = "voice_surface"


def process_assistant_mode(environ: Mapping[str, str] | None = None) -> AssistantModeConfig:
    """Le mode de ce processus, par le résolveur unique (l'option `--mode` a déjà été portée dans l'environnement par
    `jarvis.app`). Un mode illisible lève `AssistantModeError` : jamais de retour silencieux au mode local."""

    return resolve_assistant_mode(environ=os.environ if environ is None else environ)


def contained_voice_settings(settings: Mapping[str, Any]) -> dict[str, Any]:
    """Une **copie** des réglages telle que la Voix doit la composer en mode assistant.

    Le choix versionné (`voice_architecture` : Simple, Front Brain, Duplex) est retiré et `voice_arch` vaut
    `continuous_brain` : `load_voice_architecture` projette alors la compatibilité continue, qui passe devant
    `JARVIS_VOICE_ARCH`. La délégation Voix → Back Brain est coupée. Tout le reste (pile, voix, micro, VAD, clés) est
    gardé tel quel ; le fichier de réglages n'est jamais réécrit.
    """

    contained = deepcopy(dict(settings))
    contained.pop(_VOICE_ARCHITECTURE_SETTING, None)
    contained["voice_arch"] = CONTAINED_VOICE_ARCH
    surface = contained.get(_VOICE_SURFACE_SETTING)
    contained[_VOICE_SURFACE_SETTING] = {**(surface if isinstance(surface, Mapping) else {}),
                                         "back_brain_delegation": False}
    return contained


def locked_changes(previous: Mapping[str, Any], updated: Mapping[str, Any]) -> tuple[str, ...]:
    """Les réglages verrouillés que `updated` change par rapport à `previous` (renvoyer la valeur affichée est permis)."""

    return tuple(key for key in LOCKED_SETTINGS if previous.get(key) != updated.get(key))


def lock_reason(config: AssistantModeConfig) -> str:
    """Pourquoi un contrôle est verrouillé, dit à la personne (aucun secret : l'origine seulement)."""

    return (f"Mode assistant Symphonia : le cerveau principal est votre assistant personnel de Symphonia "
            f"({config.symphonia_origin}). Ce choix est conservé et reprendra effet en mode local.")


def refusal_message(config: AssistantModeConfig) -> str:
    return (f"Mode assistant Symphonia : seul votre assistant personnel de Symphonia ({config.symphonia_origin}) "
            "répond, par Maestro Core. L'agent local ne répond pas dans ce mode.")


def containment_payload(config: AssistantModeConfig) -> dict[str, Any]:
    """Ce que ce processus a verrouillé, pour la page (`/api/status`, `/api/settings`). Jamais l'état de connexion :
    celui-là vient de Core (bloc `assistant`), il n'est pas recalculé ici."""

    if not config.is_symphonia:
        return {"active": False}
    return {"active": True, "symphonia_origin": config.symphonia_origin, "reason": lock_reason(config),
            "locked_settings": list(LOCKED_SETTINGS), "voice_architecture": CONTAINED_VOICE_ARCH,
            "local_brain_code": LOCAL_BRAIN_REFUSED, "setting_code": SETTING_LOCKED}


__all__ = [
    "CONTAINED_VOICE_ARCH", "LOCAL_BRAIN_REFUSED", "LOCKED_SETTINGS", "SETTING_LOCKED", "VOICE_STACK_REFUSED",
    "containment_payload", "contained_voice_settings", "lock_reason", "locked_changes", "process_assistant_mode",
    "refusal_message",
]
