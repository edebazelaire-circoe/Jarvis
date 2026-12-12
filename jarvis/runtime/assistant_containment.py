"""Mode assistant Symphonia : « un seul cerveau de fond » (`docs/symphonia-assistant-mode.md` § 3, D04 révisée).

En mode assistant, la seule source d'une réponse de fond est `BrainOrchestrator` → backend Symphonia (le PA). Ce
module porte la **politique** appliquée par chaque surface qui pourrait faire répondre un modèle local ; le mode
lui-même vient du résolveur unique (`jarvis.domain.symphonia_assistant.resolve_assistant_mode`), jamais d'ailleurs.

D04 révisée (décisions Humain D01/D02/Q2 du 2026-12-08) : la voix est **Duplex GPT-Live** par défaut — GPT-Live est
le cerveau réflexe (salut, accusé, clarification, reformulation, attente confirmée) et délègue tout le reste au PA par
la délégation client (`brain_orchestration=True`, `LiveDelegationController` → `brain-turns`) ; `continuous_brain`
reste choisissable comme retour arrière (réglage `assistant_voice_composition`). L'invariant ne change pas : un seul
cerveau de fond, le PA par Core.

| Chemin local | Fermeture | Où elle s'applique |
| --- | --- | --- |
| Voix `legacy`, Simple, Front Brain (le modèle vocal répond lui-même, avec outils) | jamais composés : la composition est Duplex(GPT-Live, orchestration cerveau, délégation client) ou `continuous_brain` selon `assistant_voice_composition` ; `voice_arch`, `voice_architecture` et `JARVIS_VOICE_ARCH` sont ignorés, rien n'est réécrit | `voice_composition.resolve_voice_composition` (Voix, Control Center, graphe, bascule de Voix) |
| Duplex sans orchestration cerveau (voie spéculative locale) | impossible : la composition est construite ici avec `brain_orchestration=True` ; Core refuse de toute façon la route Back Brain (`409`) | même endroit ; `jarvis.protocol.server` |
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
#: Composition de retour arrière : la surface capte, chaque tour complet part à Core (donc au PA).
CONTAINED_VOICE_ARCH = "continuous_brain"
#: Composition par défaut (D01) : GPT-Live répond aux réflexes et délègue le reste au PA.
DUPLEX_COMPOSITION = "duplex"
#: Réglage propre au mode assistant (`control-center-settings.json`), écrit par `POST /api/settings` : la seule
#: façon de choisir la voix dans ce mode. Absent = défaut. Sans effet en mode local (le choix local reste à
#: `voice_architecture`).
ASSISTANT_VOICE_COMPOSITION_SETTING = "assistant_voice_composition"
ASSISTANT_VOICE_COMPOSITIONS: tuple[str, ...] = (DUPLEX_COMPOSITION, CONTAINED_VOICE_ARCH)
DEFAULT_ASSISTANT_VOICE_COMPOSITION = DUPLEX_COMPOSITION
#: Refus stable d'une valeur inconnue de ce réglage (`400` à l'écriture, refus de démarrer la Voix à la lecture).
VOICE_COMPOSITION_INVALID = "assistant_voice_composition_invalid"
_COMPOSITION_LABELS = {
    DUPLEX_COMPOSITION: ("Duplex GPT-Live (par défaut)",
                         "GPT-Live écoute et répond aux réflexes (salut, accusé, clarification) ; tout le reste part "
                         "à votre assistant personnel de Symphonia, seul à répondre sur le fond."),
    CONTAINED_VOICE_ARCH: ("Continu (retour arrière)",
                           "Chaque phrase complète part à votre assistant personnel de Symphonia ; la voix ne répond "
                           "jamais seule."),
}
_VOICE_ARCHITECTURE_SETTING = "voice_architecture"
_VOICE_SURFACE_SETTING = "voice_surface"


def process_assistant_mode(environ: Mapping[str, str] | None = None) -> AssistantModeConfig:
    """Le mode de ce processus, par le résolveur unique (l'option `--mode` a déjà été portée dans l'environnement par
    `jarvis.app`). Un mode illisible lève `AssistantModeError` : jamais de retour silencieux au mode local."""

    return resolve_assistant_mode(environ=os.environ if environ is None else environ)


def parse_assistant_voice_composition(raw: object) -> str:
    """La composition demandée : une des valeurs de `ASSISTANT_VOICE_COMPOSITIONS`, exactement.

    Jamais de valeur corrigée en silence : une valeur inconnue lève `VoiceConfigError` (`VOICE_COMPOSITION_INVALID`),
    rendue `400` par `POST /api/settings` et refus de démarrer par la Voix.
    """

    from jarvis.domain.voice_architecture import VoiceConfigError

    if isinstance(raw, str) and raw in ASSISTANT_VOICE_COMPOSITIONS:
        return raw
    shown = raw if isinstance(raw, str) and len(raw) <= 64 else type(raw).__name__
    raise VoiceConfigError(VOICE_COMPOSITION_INVALID,
                           f"Composition vocale du mode assistant inconnue (« {shown} ») : choisissez "
                           + " ou ".join(f"« {item} »" for item in ASSISTANT_VOICE_COMPOSITIONS) + ".")


def assistant_voice_composition(settings: Mapping[str, Any]) -> str:
    """La composition enregistrée pour le mode assistant ; absente (ou `null`) = `DEFAULT_ASSISTANT_VOICE_COMPOSITION`."""

    raw = settings.get(ASSISTANT_VOICE_COMPOSITION_SETTING)
    return DEFAULT_ASSISTANT_VOICE_COMPOSITION if raw is None else parse_assistant_voice_composition(raw)


def _assistant_duplex_selection() -> dict[str, Any]:
    """La sélection Duplex du mode assistant, toujours la même (aucune valeur locale n'y entre).

    Modèle `DEFAULT_LIVE_MODEL` (GPT-Live 1.1, D01) même si un Duplex `gpt-live-1` est enregistré en mode local : ce
    choix local est verrouillé dans ce mode (`voice_architecture`), la personne ne pourrait donc pas le corriger, et
    l'identité publiée ne doit pas dépendre d'un réglage qu'elle ne voit pas. Orchestration cerveau et délégation
    client toujours actives : sans elles GPT-Live répondrait seul, ou la voie spéculative locale serait demandée.
    Délais IDLE/SLEEP par défaut ; la Voix borne la séance par le minuteur de Maestro (`app._run_voice_v2`).
    Interruption décidée sur ce poste (`local`) : le fil GPT-Live n'émet jamais `speech_started`, le décideur
    `provider` attendait donc une confirmation qui ne vient pas (12/12/2026 : 40 candidats sur 40 rejetés
    `barge_in_not_confirmed`, aucune coupure). Le `provider` « éprouvé jusqu'au 2026-12-09 » tournait sur l'ancien
    fil Realtime, qui l'émet. La preuve locale tranche, et la transcription des mots de la personne confirme aussi
    (`RealtimeAudioBridge._transcript_barge_in`).
    """

    from jarvis.domain.voice_architecture import DuplexVoiceConfig, VoiceModelRef
    from jarvis.runtime.voice_architecture_config import VoiceArchitectureSettings
    from jarvis.v2_config import DEFAULT_LIVE_MODEL

    config = DuplexVoiceConfig(VoiceModelRef("openai", DEFAULT_LIVE_MODEL), client_delegation=True,
                               brain_orchestration=True, barge_in_decider="local")
    return VoiceArchitectureSettings(config).to_dict()


def contained_voice_settings(settings: Mapping[str, Any]) -> dict[str, Any]:
    """Une **copie** des réglages telle que la Voix doit la composer en mode assistant.

    `duplex` (défaut) : `voice_architecture` est remplacé par la sélection Duplex du mode assistant
    (`_assistant_duplex_selection`). `continuous_brain` : le choix versionné est retiré et `voice_arch` vaut
    `continuous_brain`, que `load_voice_architecture` projette en compatibilité continue devant `JARVIS_VOICE_ARCH`.
    Dans les deux cas la délégation Voix → Back Brain est coupée, et tout le reste (pile, voix, micro, VAD, clés) est
    gardé tel quel ; le fichier de réglages n'est jamais réécrit. Une composition enregistrée inconnue lève
    `VoiceConfigError` (`VOICE_COMPOSITION_INVALID`).
    """

    choice = assistant_voice_composition(settings)
    contained = deepcopy(dict(settings))
    contained.pop(_VOICE_ARCHITECTURE_SETTING, None)
    if choice == DUPLEX_COMPOSITION:
        contained[_VOICE_ARCHITECTURE_SETTING] = _assistant_duplex_selection()
    else:
        contained["voice_arch"] = CONTAINED_VOICE_ARCH
    surface = contained.get(_VOICE_SURFACE_SETTING)
    contained[_VOICE_SURFACE_SETTING] = {**(surface if isinstance(surface, Mapping) else {}),
                                         "back_brain_delegation": False}
    return contained


def voice_composition_payload(settings: Mapping[str, Any] | None) -> dict[str, Any]:
    """Le réglage `assistant_voice_composition` pour la page (Slice 04) : valeur, défaut, choix, problème éventuel."""

    from jarvis.v2_config import DEFAULT_LIVE_MODEL

    raw = (settings or {}).get(ASSISTANT_VOICE_COMPOSITION_SETTING)
    problem = None
    try:
        value: str | None = assistant_voice_composition(settings or {})
    except ValueError as exc:  # VoiceConfigError : valeur écrite à la main, dite telle quelle
        value, problem = None, {"code": getattr(exc, "code", VOICE_COMPOSITION_INVALID), "message": str(exc)}
    return {
        "setting": ASSISTANT_VOICE_COMPOSITION_SETTING, "value": value, "stored": raw,
        "default": DEFAULT_ASSISTANT_VOICE_COMPOSITION, "writable": True, "problem": problem,
        "choices": [{"id": item, "label": _COMPOSITION_LABELS[item][0], "description": _COMPOSITION_LABELS[item][1],
                     **({"live_model": DEFAULT_LIVE_MODEL} if item == DUPLEX_COMPOSITION else {})}
                    for item in ASSISTANT_VOICE_COMPOSITIONS],
    }


#: Minuteur de veille de Maestro (cartes du 7 décembre 2026) : cinq minutes depuis le dernier mot, de la personne ou
#: de Maestro. Tant qu'il court, la personne n'a pas à redire « Maestro » ; la séance vocale se ferme à la même échéance.
MAESTRO_SLEEP_TIMEOUT_S = 300.0
#: Le défaut du mode local. Le Control Center l'écrit dans le fichier de réglages au premier enregistrement de
#: n'importe quel réglage (`ControlCenter._settings`) : lu en mode assistant, il ne dit donc pas un choix de la personne.
_LOCAL_DEFAULT_ACTIVE_TIMEOUT_S = 90.0


def maestro_sleep_timeout(overrides: Mapping[str, Any], environ: Mapping[str, str] | None = None) -> float:
    """Le minuteur de veille de Maestro, en secondes : le réglage « Mise en veille après inactivité » s'il a été choisi.

    Ordre : réglage enregistré (`active_timeout_s`), puis `JARVIS_ACTIVE_TIMEOUT_S`, puis `MAESTRO_SLEEP_TIMEOUT_S`.
    Une valeur égale au défaut du mode local (90 s) n'est pas un choix (voir ci-dessus) : Maestro garde ses 5 minutes.
    `0` (« jamais ») reste un choix. Une valeur illisible retombe sur la suivante, jamais sur une panne.
    """

    from jarvis.domain.errors import ConfigurationError
    from jarvis.v2_config import parse_active_timeout

    env = os.environ if environ is None else environ
    for name, raw in (("active_timeout_s", overrides.get("active_timeout_s")),
                      ("JARVIS_ACTIVE_TIMEOUT_S", env.get("JARVIS_ACTIVE_TIMEOUT_S"))):
        if raw is None or not str(raw).strip():
            continue
        try:
            value = parse_active_timeout(raw, name=name)
        except ConfigurationError:
            continue
        if value == _LOCAL_DEFAULT_ACTIVE_TIMEOUT_S:
            continue
        return value
    return MAESTRO_SLEEP_TIMEOUT_S


def live_session_close_after(sleep_after_s: float) -> float:
    """Délai de fermeture d'une séance Duplex en mode assistant : le minuteur de veille de Maestro, jamais au-delà.

    GPT-Live sur WebSocket n'a pas de veille fournisseur : une séance ouverte est facturée en actif (0,05 $/min au
    2026-12-08) jusqu'à sa fermeture. Le minuteur de Maestro remplace donc l'IDLE Duplex (10 s) pour que la personne
    n'ait pas à redire « Maestro » pendant cinq minutes, mais « jamais » (`0`) ne peut pas valoir pour une séance
    facturée sans fin : il retombe sur `MAESTRO_SLEEP_TIMEOUT_S`. Ce n'est pas une refonte du modèle de veille.
    """

    return sleep_after_s if sleep_after_s > 0 else MAESTRO_SLEEP_TIMEOUT_S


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


def containment_payload(config: AssistantModeConfig, settings: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Ce que ce processus a verrouillé, pour la page (`/api/status`, `/api/settings`). Jamais l'état de connexion :
    celui-là vient de Core (bloc `assistant`), il n'est pas recalculé ici.

    `voice_architecture` est la composition effective (`duplex` ou `continuous_brain`, `None` si la valeur
    enregistrée est illisible) ; `voice_composition` porte le réglage choisissable (`voice_composition_payload`).
    """

    if not config.is_symphonia:
        return {"active": False}
    composition = voice_composition_payload(settings)
    return {"active": True, "symphonia_origin": config.symphonia_origin, "reason": lock_reason(config),
            "locked_settings": list(LOCKED_SETTINGS), "voice_architecture": composition["value"],
            "voice_composition": composition,
            "local_brain_code": LOCAL_BRAIN_REFUSED, "setting_code": SETTING_LOCKED}


__all__ = [
    "ASSISTANT_VOICE_COMPOSITIONS", "ASSISTANT_VOICE_COMPOSITION_SETTING", "CONTAINED_VOICE_ARCH",
    "DEFAULT_ASSISTANT_VOICE_COMPOSITION", "DUPLEX_COMPOSITION", "LOCAL_BRAIN_REFUSED", "LOCKED_SETTINGS",
    "MAESTRO_SLEEP_TIMEOUT_S", "SETTING_LOCKED", "VOICE_COMPOSITION_INVALID", "VOICE_STACK_REFUSED",
    "assistant_voice_composition", "containment_payload", "contained_voice_settings", "live_session_close_after",
    "lock_reason", "locked_changes", "maestro_sleep_timeout", "parse_assistant_voice_composition", "process_assistant_mode",
    "refusal_message", "voice_composition_payload",
]
