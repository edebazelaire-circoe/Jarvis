"""Resolve explicit conversation behavior separately from compatibility metadata."""
from dataclasses import dataclass
import hashlib
import json
import os

from jarvis.domain.voice_architecture import DuplexVoiceConfig, FrontBrainVoiceConfig, VoiceConfigError
from jarvis.runtime.back_brain_delegation import delegation_enabled
from jarvis.runtime.voice_architecture_config import VoiceArchitectureSettings, load_voice_architecture
from jarvis.runtime.voice_profiles import explicit_live_voice
from jarvis.runtime.voice_stack import OPENAI_REALTIME
from jarvis.runtime.voice_capabilities import default_voice_registry
from jarvis.v2_config import LIVE_MODELS
from jarvis.domain.conversation_prompt import CONVERSATION_PROMPT_ID
from jarvis.domain.front_brain_prompt import FRONT_BRAIN_PROMPT_ID
from jarvis.domain.live_prompt import LIVE_PROMPT_ID
from jarvis.domain.maestro_identity import IDENTITY_PROMPT_SOURCE


@dataclass(frozen=True, slots=True)
class VoiceComposition:
    selection: VoiceArchitectureSettings
    stack_id: str
    #: Simple / Front Brain : la surface offre-t-elle `back_brain_delegate` (bloc `voice_surface`,
    #: `docs/architecture-graph.md`) ? Sans effet en Duplex (`brain_orchestration`) ni en compatibilité.
    back_brain_delegation: bool = True
    #: Composée en mode assistant Symphonia (`assistant_containment.contained_voice_settings`) : en Duplex, la session
    #: GPT-Live reçoit l’identité de Maestro détenue par Symphonia au lieu des règles de JARVIS.
    assistant_mode: bool = False
    #: Duplex seulement : la sélection Live explicite (`live_voice`, nom intégré ou `voice_…`), `None` quand Duplex
    #: garde la voix partagée. La voix est fixée au démarrage d'une session GPT-Live : en changer, c'est rouvrir la
    #: session, donc une bascule de Voice (`docs/voice-profiles.md` § Bascule).
    live_voice: str | None = None

    @property
    def direct_conversation(self) -> bool:
        return not self.selection.uses_compatibility_runtime

    @property
    def assistant_composition(self) -> str | None:
        """`duplex` ou `continuous_brain` en mode assistant (le nom du réglage `assistant_voice_composition`)."""
        if not self.assistant_mode:
            return None
        return "duplex" if isinstance(self.selection.config, DuplexVoiceConfig) else "continuous_brain"

    @property
    def configuration_id(self) -> str:
        identity = {"selection": self.selection.to_dict(), "conversation_prompt": CONVERSATION_PROMPT_ID,
                    "analysis_prompt": FRONT_BRAIN_PROMPT_ID}
        if isinstance(self.selection.config, DuplexVoiceConfig):
            # Seule la règle change d'un mode à l'autre ; les identités locales déjà publiées restent stables.
            identity["live_prompt"] = IDENTITY_PROMPT_SOURCE if self.assistant_mode else LIVE_PROMPT_ID
            if self.live_voice:
                # Seulement une sélection explicite : sans elle l'identité publiée reste celle d'avant cette clé.
                identity["live_voice"] = self.live_voice
        if not self.back_brain_delegation:
            # Seulement quand elle est coupée : les identités déjà publiées restent stables, et changer ce
            # réglage change l'identité, donc demande la bascule de Voice comme tout autre choix de surface.
            identity["back_brain_delegation"] = False
        return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


def resolve_voice_composition(settings, *, environ=None) -> VoiceComposition:
    """La composition que la Voix démarrera avec ces réglages, dans l'environnement de ce processus.

    Mode assistant Symphonia (`JARVIS_ASSISTANT_MODE`, `docs/symphonia-assistant-mode.md` § 3, D04 révisée) : la
    composition est Duplex GPT-Live (`DEFAULT_LIVE_MODEL`, orchestration cerveau, délégation client) par défaut, ou la
    compatibilité `continuous_brain` si `assistant_voice_composition` le dit ; jamais Simple, Front Brain ni une voie
    spéculative, quel que soit le choix enregistré ou `JARVIS_VOICE_ARCH`, et toujours sans délégation Back Brain
    (`assistant_containment.contained_voice_settings`). Un seul point pour tous les lecteurs (Voix, Control Center,
    graphe d'architecture, bascule de Voix) : l'identité publiée par la Voix et celle que la page calcule restent
    égales, aucune bascule fantôme n'est demandée. Un mode illisible lève (`AssistantModeError`, une
    `ConfigurationError`) ; une composition enregistrée inconnue lève `VoiceConfigError`.
    """
    from jarvis.runtime.assistant_containment import contained_voice_settings, process_assistant_mode

    env = os.environ if environ is None else environ
    contained = process_assistant_mode(env).is_symphonia
    if contained:
        settings = contained_voice_settings(settings)
    selection = load_voice_architecture(settings, environ=environ)
    if selection.uses_compatibility_runtime:
        return VoiceComposition(selection, selection.compatibility.stack_id,
                                back_brain_delegation=not contained, assistant_mode=contained)
    config = selection.config
    if isinstance(config, DuplexVoiceConfig):
        if config.conversation_model.provider_id != "openai" or config.conversation_model.model_id not in LIVE_MODELS:
            raise VoiceConfigError("voice_adapter_not_ready",
                                   "Duplex requires one of " + ", ".join(f"openai/{model}" for model in LIVE_MODELS))
        default_voice_registry().validate(config, require_ready=True)
        if contained and not (config.brain_orchestration and config.client_delegation):
            # Invariant de `contained_voice_settings` : GPT-Live ne répond jamais seul sur le fond en mode assistant.
            raise VoiceConfigError("assistant_mode_duplex_without_core",
                                   "Assistant mode requires Duplex with brain orchestration and client delegation")
        return VoiceComposition(selection, OPENAI_REALTIME.id, back_brain_delegation=not contained,
                                assistant_mode=contained,
                                # Mode assistant : la voix appartient à l'identité Symphonia, relue à chaque séance.
                                live_voice=None if contained else explicit_live_voice(settings) or None)
    model = config.reflex_model if isinstance(config, FrontBrainVoiceConfig) else config.conversation_model
    delegation = delegation_enabled(settings)
    if model.provider_id != "openai":
        raise VoiceConfigError("voice_adapter_not_ready", "Direct conversation currently requires the OpenAI Realtime adapter")
    if isinstance(config, FrontBrainVoiceConfig) and config.analysis_model.provider_id != "openai":
        raise VoiceConfigError("voice_adapter_not_ready", "Front Brain currently requires the OpenAI Responses adapter")
    default_voice_registry().validate(config, require_ready=True)
    return VoiceComposition(selection, OPENAI_REALTIME.id, back_brain_delegation=delegation)
