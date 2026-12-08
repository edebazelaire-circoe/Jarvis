"""Resolve explicit conversation behavior separately from compatibility metadata."""
from dataclasses import dataclass
import hashlib
import json
import os

from jarvis.domain.voice_architecture import DuplexVoiceConfig, FrontBrainVoiceConfig, VoiceConfigError
from jarvis.runtime.back_brain_delegation import delegation_enabled
from jarvis.runtime.voice_architecture_config import VoiceArchitectureSettings, load_voice_architecture
from jarvis.runtime.voice_stack import OPENAI_REALTIME
from jarvis.runtime.voice_capabilities import default_voice_registry
from jarvis.v2_config import LIVE_MODELS
from jarvis.domain.conversation_prompt import CONVERSATION_PROMPT_ID
from jarvis.domain.front_brain_prompt import FRONT_BRAIN_PROMPT_ID
from jarvis.domain.live_prompt import LIVE_PROMPT_ID


@dataclass(frozen=True, slots=True)
class VoiceComposition:
    selection: VoiceArchitectureSettings
    stack_id: str
    #: Simple / Front Brain : la surface offre-t-elle `back_brain_delegate` (bloc `voice_surface`,
    #: `docs/architecture-graph.md`) ? Sans effet en Duplex (`brain_orchestration`) ni en compatibilité.
    back_brain_delegation: bool = True

    @property
    def direct_conversation(self) -> bool:
        return not self.selection.uses_compatibility_runtime

    @property
    def configuration_id(self) -> str:
        identity = {"selection": self.selection.to_dict(), "conversation_prompt": CONVERSATION_PROMPT_ID,
                    "analysis_prompt": FRONT_BRAIN_PROMPT_ID}
        if isinstance(self.selection.config, DuplexVoiceConfig):
            identity["live_prompt"] = LIVE_PROMPT_ID
        if not self.back_brain_delegation:
            # Seulement quand elle est coupée : les identités déjà publiées restent stables, et changer ce
            # réglage change l'identité, donc demande la bascule de Voice comme tout autre choix de surface.
            identity["back_brain_delegation"] = False
        return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()


def resolve_voice_composition(settings, *, environ=None) -> VoiceComposition:
    """La composition que la Voix démarrera avec ces réglages, dans l'environnement de ce processus.

    Mode assistant Symphonia (`JARVIS_ASSISTANT_MODE`, `docs/symphonia-assistant-mode.md` § 3) : la composition est
    **forcée** en compatibilité `continuous_brain` sans délégation (`assistant_containment.contained_voice_settings`),
    quel que soit le choix enregistré ou `JARVIS_VOICE_ARCH`. Un seul point pour tous les lecteurs (Voix, Control
    Center, graphe d'architecture, bascule de Voix) : l'identité publiée par la Voix et celle que la page calcule restent
    égales, aucune bascule fantôme n'est demandée. Un mode illisible lève (`AssistantModeError`, une
    `ConfigurationError`).
    """
    from jarvis.runtime.assistant_containment import contained_voice_settings, process_assistant_mode

    env = os.environ if environ is None else environ
    contained = process_assistant_mode(env).is_symphonia
    if contained:
        settings = contained_voice_settings(settings)
    selection = load_voice_architecture(settings, environ=environ)
    if selection.uses_compatibility_runtime:
        return VoiceComposition(selection, selection.compatibility.stack_id,
                                back_brain_delegation=not contained)
    config = selection.config
    if isinstance(config, DuplexVoiceConfig):
        if config.conversation_model.provider_id != "openai" or config.conversation_model.model_id not in LIVE_MODELS:
            raise VoiceConfigError("voice_adapter_not_ready",
                                   "Duplex requires one of " + ", ".join(f"openai/{model}" for model in LIVE_MODELS))
        default_voice_registry().validate(config, require_ready=True)
        return VoiceComposition(selection, OPENAI_REALTIME.id)
    model = config.reflex_model if isinstance(config, FrontBrainVoiceConfig) else config.conversation_model
    delegation = delegation_enabled(settings)
    if model.provider_id != "openai":
        raise VoiceConfigError("voice_adapter_not_ready", "Direct conversation currently requires the OpenAI Realtime adapter")
    if isinstance(config, FrontBrainVoiceConfig) and config.analysis_model.provider_id != "openai":
        raise VoiceConfigError("voice_adapter_not_ready", "Front Brain currently requires the OpenAI Responses adapter")
    default_voice_registry().validate(config, require_ready=True)
    return VoiceComposition(selection, OPENAI_REALTIME.id, back_brain_delegation=delegation)
