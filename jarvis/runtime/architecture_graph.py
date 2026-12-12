"""Graphe d'architecture vivant : projection du runtime et mutations transactionnelles (docs/architecture-graph.md).

Le graphe n'a pas d'état propre. Il **projette** les réglages qui portent réellement chaque liaison :

| Liaison | Réglage (`binding`) | Relu |
| --- | --- | --- |
| Surface Live -> Core (Duplex) | `voice_architecture.config.brain_orchestration` | au démarrage de Voice |
| Surface -> Core (Simple, Front Brain) | `voice_surface.back_brain_delegation` | au démarrage de Voice |
| Core -> Tool Brain | `tool_brain.mode` (`JARVIS_TOOL_BRAIN` prioritaire) | au démarrage de Core |
| Core -> Sous-agents | gouvernée par la config du cerveau Core (`brain-config.json`, `delegation`) | lecture seule ici |

et **observe** ce qui tourne (battement `.voice_runtime` de Voice, publication `tool-brain-ownership.json` du Tool
Brain, jeton de Core) pour dire honnêtement ce qui est déjà appliqué (`pending`).

Une écriture de liaison est une transaction : révision vérifiée, mutabilité vérifiée, nouvelle configuration
validée (la composition vocale cible doit se résoudre) **avant** l'écriture ; puis écriture atomique des réglages,
puis demande de bascule de Voice ; si la bascule ne peut pas être demandée, les réglages précédents sont réécrits.
Le retour est toujours le snapshot faisant foi, relu après coup.

Ce module vit dans le processus du Control Center (routes montées par la Slice 07) ; il ne parle ni à Core ni à
Voice autrement que par les fichiers du répertoire runtime qu'ils publient déjà.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass, replace
import json
import os
from pathlib import Path
import threading
import time
from typing import Any, Protocol

from jarvis.adapters.file_replace import replace_with_retry
from jarvis.domain.architecture_graph import (
    APPLY_FAILED, CONNECTION_GOVERNED, CONNECTION_INCOMPATIBLE, CONNECTION_LOCKED, CONNECTION_NOT_REMOVABLE,
    CONNECTION_UNBINDABLE, CONNECTION_UNKNOWN, REQUEST_INVALID, REVISION_STALE,
    Activation, Applies, ArchitectureGraphError, ArchitectureSnapshot, Channel, Connection, GovernedBy, Mutability,
    Node, NodeKind, NodeState, Pending, Port, PortDirection, PortRef, VoiceArchitectureRef, connection_id,
    port_incompatibility, topology_revision, validate_snapshot,
)
from jarvis.domain.brain_config import DEFAULT_DELEGATION, DelegationTendency
from jarvis.domain.maestro_brain_graph import ROLE_LABELS, speech_bridge_built
from jarvis.domain.symphonia_assistant import resolve_assistant_mode
from jarvis.domain.errors import ConfigurationError
from jarvis.domain.voice_architecture import DuplexVoiceConfig, FrontBrainVoiceConfig, VoiceConfigError
from jarvis.runtime.back_brain_delegation import (
    BACK_BRAIN_DELEGATION_FIELD, VOICE_SURFACE_SETTING, delegation_enabled,
)
from jarvis.runtime.tool_brain_ownership import (
    NO_PUBLICATION, SHUTDOWN, STALE_PUBLICATION, UNREADABLE_PUBLICATION, OwnershipView, read_ownership,
)
from jarvis.runtime import brain_config_store
from jarvis.runtime.tool_brain_wiring import (
    TOOL_BRAIN_MODE_ENV, TOOL_BRAIN_MODES, TOOL_BRAIN_SETTING, resolve_mode, settings_mode,
)
from jarvis.runtime.voice_architecture_config import (
    VOICE_ARCHITECTURE_SETTING, decode_voice_architecture, load_voice_architecture, store_voice_architecture,
)
from jarvis.runtime.voice_composition import VoiceComposition, resolve_voice_composition

SETTINGS_FILE = "control-center-settings.json"
VOICE_RUNTIME_FILE = ".voice_runtime"  # `VisualSignalBus.VOICE_RUNTIME_FILE`, publié chaque seconde par Voice
CORE_TOKEN_FILE = "core.token"  # `V2Settings.token_file` par défaut ; retiré à l'arrêt propre de Core
#: Même seuil que le Control Center (`VOICE_HEARTBEAT_MAX_AGE_S`) pour dire « Voice tourne ».
VOICE_HEARTBEAT_MAX_AGE_S = 5.0

# Identités stables des liaisons portées par un réglage (`binding`). `fixed:` = chemin du code, sans réglage.
BINDING_BRAIN_ORCHESTRATION = "voice_architecture.config.brain_orchestration"
BINDING_VOICE_DELEGATION = f"{VOICE_SURFACE_SETTING}.{BACK_BRAIN_DELEGATION_FIELD}"
BINDING_TOOL_BRAIN = f"{TOOL_BRAIN_SETTING}.mode"
BINDING_SUBAGENTS = "brain_config.core.delegation"
BINDING_VOICE_ARCH = "voice_architecture"
TOOL_BRAIN_CONNECTION = "core.events->tool_brain.wake"

ARCHITECTURE_LABELS = {
    "simple": "Simple", "front_brain": "Front Brain", "duplex": "Duplex",
    "legacy": "Un tour par appui (legacy)", "continuous_brain": "Cerveau continu", "unknown": "Inconnue",
}
_ARCH_CHANGE_HINT = "Changez d'architecture dans Avancé › Architecture & compatibilité."


# ------------------------------------------------------------------ ports, adapters

class SettingsStore(Protocol):
    """Lecture/écriture du fichier de réglages du Control Center (contenu brut, sans valeurs par défaut)."""

    def read(self) -> dict[str, Any]: ...

    def write(self, settings: dict[str, Any]) -> None: ...


class FileSettingsStore:
    """`<runtime>/control-center-settings.json`, même discipline que `ControlCenter._write_settings` : écriture
    complète dans un temporaire puis remplacement atomique ; le temporaire (qui porte des secrets) ne survit pas
    à un échec. La Slice 07 peut lui substituer les méthodes du Control Center."""

    def __init__(self, runtime_root: Path | str) -> None:
        self.path = Path(runtime_root) / SETTINGS_FILE

    def read(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {}  # argued: no settings file is the normal first-run state, every default applies
        loaded = json.loads(self.path.read_text(encoding="utf-8"))  # a corrupt file must surface, not read as {}
        if not isinstance(loaded, dict):
            raise ValueError(f"{self.path.name} n'est pas un objet JSON")
        return loaded

    def write(self, settings: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".graph.tmp")
        tmp.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass  # argued: same as the Control Center, best effort on Windows where chmod is advisory
        try:
            replace_with_retry(tmp, self.path)
        except OSError:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass  # argued: the replace failure is what the caller must see; the stray temp is reported by it
            raise


@dataclass(frozen=True, slots=True)
class RuntimeObservations:
    """Ce qui tourne, d'après les publications des processus. `voice` = rapport frais de Voice ou `None`."""

    voice: Mapping[str, object] | None
    tool_brain: OwnershipView
    core_running: bool


def observe_runtime(runtime_root: Path | str, *, wall: Callable[[], float] = time.time) -> RuntimeObservations:
    root = Path(runtime_root)
    voice: Mapping[str, object] | None = None
    try:
        report = json.loads((root / VOICE_RUNTIME_FILE).read_text(encoding="utf-8"))
        ts = report.get("ts") if isinstance(report, dict) else None
        if (isinstance(ts, (int, float)) and not isinstance(ts, bool)
                and wall() - float(ts) <= VOICE_HEARTBEAT_MAX_AGE_S):
            voice = report
    except (OSError, ValueError):
        voice = None  # argued: absent or half-replaced report reads as "Voice not running", as in the Control Center
    return RuntimeObservations(voice, read_ownership(root, wall=wall), (root / CORE_TOKEN_FILE).is_file())


def _live_tool_brain_mode(view: OwnershipView, core_running: bool) -> str | None:
    """Mode du Tool Brain qui tourne : `off` sans publication fraîche, `None` si on ne peut pas savoir."""

    if not core_running:
        return None
    if view.reason == UNREADABLE_PUBLICATION:
        return None
    if view.reason in (NO_PUBLICATION, STALE_PUBLICATION, SHUTDOWN):
        return "off"  # off ne construit ni ne publie rien ; une publication périmée est celle d'un ancien Core
    return view.mode if view.mode in ("shadow", "active") else "off"


# ------------------------------------------------------------------ projection

@dataclass(frozen=True, slots=True)
class _VoiceView:
    architecture: str
    source: str
    composition: VoiceComposition | None
    problem: str | None
    surface: str
    model: str
    stack: str


def _voice_view(settings: Mapping[str, Any], env: Mapping[str, str]) -> _VoiceView:
    try:
        composition = resolve_voice_composition(settings, environ=env)
        selection, problem = composition.selection, None
    except (VoiceConfigError, ConfigurationError) as exc:
        composition, problem = None, str(exc)
        try:
            selection = load_voice_architecture(settings, environ=env)
        except (VoiceConfigError, ConfigurationError):
            return _VoiceView("unknown", "settings", None, problem, "unknown", "", "")
    compat = selection.compatibility
    config = selection.config
    model = (config.reflex_model if isinstance(config, FrontBrainVoiceConfig) else config.conversation_model).model_id
    if compat is not None:
        return _VoiceView(compat.execution_mode, compat.architecture_source, composition, problem,
                          "gemini_live" if compat.stack_id == "gemini_live" else "realtime", model, compat.stack_id)
    surface = "live" if isinstance(config, DuplexVoiceConfig) else "realtime"
    return _VoiceView(config.architecture.value, "settings", composition, problem, surface, model, "openai_realtime")


def _flip_settings(settings: Mapping[str, Any], binding: str, enabled: bool) -> dict[str, Any]:
    """Copie des réglages où la liaison `binding` vaut `enabled` ; lève `VoiceConfigError` si invalide."""

    result = deepcopy(dict(settings))
    if binding == BINDING_BRAIN_ORCHESTRATION:
        selection = decode_voice_architecture(result[VOICE_ARCHITECTURE_SETTING])
        if not isinstance(selection.config, DuplexVoiceConfig):
            raise VoiceConfigError("voice_architecture_invalid", "brain_orchestration n'existe qu'en Duplex")
        store_voice_architecture(result, replace(selection.config, brain_orchestration=enabled))
    elif binding == BINDING_VOICE_DELEGATION:
        block = result.get(VOICE_SURFACE_SETTING)
        block = dict(block) if isinstance(block, dict) else {}
        block[BACK_BRAIN_DELEGATION_FIELD] = enabled
        result[VOICE_SURFACE_SETTING] = block
    elif binding == BINDING_TOOL_BRAIN:
        block = result.get(TOOL_BRAIN_SETTING)
        block = dict(block) if isinstance(block, dict) else {}
        previous = settings_mode(settings)
        # Rallumer reprend `active` s'il était persisté, sinon `shadow` (première marche du déploiement,
        # OPERATIONS.md) ; couper écrit `off`. Le choix shadow/active est un réglage du nœud, pas de la liaison.
        block["mode"] = ((previous.value if previous is not None and previous.value != "off" else "shadow")
                         if enabled else "off")
        result[TOOL_BRAIN_SETTING] = block
    else:
        raise KeyError(binding)
    return result


def _persisted_value(settings: Mapping[str, Any], binding: str, env: Mapping[str, str]) -> bool:
    if binding == BINDING_BRAIN_ORCHESTRATION:
        config = decode_voice_architecture(settings[VOICE_ARCHITECTURE_SETTING], validate_models=False).config
        return bool(getattr(config, "brain_orchestration", True))
    if binding == BINDING_VOICE_DELEGATION:
        return delegation_enabled(settings)
    if binding == BINDING_TOOL_BRAIN:
        return resolve_mode(settings, env)[0].value != "off"
    raise KeyError(binding)


def _configuration_id(settings: Mapping[str, Any], env: Mapping[str, str]) -> str | None:
    try:
        return resolve_voice_composition(settings, environ=env).configuration_id
    except (VoiceConfigError, ConfigurationError):
        return None


def _voice_link_state(settings: Mapping[str, Any], env: Mapping[str, str], binding: str,
                      running: Mapping[str, object] | None) -> tuple[bool, Pending | None]:
    """État vivant d'une liaison relue au démarrage de Voice.

    Voice publie l'identité de la configuration qu'il a chargée. Si elle diffère de celle des réglages, on
    cherche si c'est **cette** liaison qui l'explique (identité recalculée avec la valeur opposée) : alors le
    runtime vivant a l'ancienne valeur et la nouvelle est `pending`. Sinon (Voice arrêté, ou écart dû à un
    autre réglage), la valeur persistée est rendue sans `pending`.
    """

    persisted = _persisted_value(settings, binding, env)
    running_id = running.get("configuration_id") if running else None
    if not isinstance(running_id, str) or running_id == _configuration_id(settings, env):
        return persisted, None
    try:
        flipped = _configuration_id(_flip_settings(settings, binding, not persisted), env)
    except (VoiceConfigError, KeyError):
        flipped = None
    if flipped == running_id:
        return not persisted, Pending(persisted, Applies.VOICE_RESTART)
    return persisted, None


def _ports(*items: tuple[str, PortDirection, Channel, str]) -> tuple[Port, ...]:
    return tuple(Port(pid, direction, channel, family) for pid, direction, channel, family in items)


IN, OUT = PortDirection.IN, PortDirection.OUT


def project_architecture(settings: Mapping[str, Any], *, environ: Mapping[str, str] | None = None,
                         observations: RuntimeObservations,
                         delegation: DelegationTendency = DEFAULT_DELEGATION,
                         launched_delegation: DelegationTendency | None = None,
                         assistant: bool | None = None) -> ArchitectureSnapshot:
    """Snapshot de l'architecture **effective** : seulement les nœuds réels de l'architecture vocale courante.

    `assistant` : mode assistant Symphonia (`None` = lu par le résolveur unique dans `environ`). Les cerveaux y sont
    ceux de Symphonia (tâche maestro-brains-v1, Slice 06, § 8 de docs/architecture-graph.md) : Speech prend la place de
    `luna`, Task est `core` (le PA), UI est `tool_brain`, et les liaisons que ces rôles portent sont projetées
    **gouvernées** par la fenêtre du cerveau ; leur état vivant (`enabled`) et celui des nœuds sont posés par la lecture
    des rôles de Symphonia (`maestro_brain_graph.overlay_brains`), jamais supposés ici (coupées tant qu'elle manque).
    Le mode local est inchangé.

    `delegation` : tendance du cerveau Core (`brain-config.json`, Slice 02), qui gouverne la liaison vers les
    sous-agents. Le service la lit ; le défaut `standard` est le comportement d'avant ce réglage.
    `launched_delegation` : celle qu'a reçue le dernier CLI cerveau lancé (`brain-delegation-launched.json`),
    `None` si aucun lancement n'est connu.
    """

    env = os.environ if environ is None else environ
    if assistant is None:
        assistant = resolve_assistant_mode(environ=env).is_symphonia
    voice = _voice_view(settings, env)
    arch = voice.architecture
    voice_up = observations.voice is not None
    running_id = observations.voice.get("configuration_id") if observations.voice else None
    target_id = voice.composition.configuration_id if voice.composition else None

    if voice.problem:
        voice_state, voice_reason = NodeState.UNAVAILABLE, f"Configuration vocale refusée : {voice.problem}"
    elif not voice_up:
        voice_state, voice_reason = NodeState.INACTIVE, "Voice ne tourne pas (aucun battement récent)."
    elif isinstance(running_id, str) and target_id is not None and running_id != target_id:
        voice_state, voice_reason = NodeState.ACTIVE, "Une nouvelle configuration attend la relance de la voix."
    else:
        voice_state, voice_reason = NodeState.ACTIVE, ""
    endpoint_state = NodeState.ACTIVE if voice_up else NodeState.INACTIVE
    endpoint_reason = "" if voice_up else "Voice ne tourne pas."

    direct = arch in ("simple", "front_brain")
    delegate_channel = Channel.REQUEST if arch in ("duplex", "continuous_brain") else Channel.TOOL_CALL
    delegate_family = "brain_request" if delegate_channel is Channel.REQUEST else "brain_job"
    voice_ports = [("audio_in", IN, Channel.AUDIO, "audio"), ("audio_out", OUT, Channel.AUDIO, "audio"),
                   ("speech_in", IN, Channel.SPEECH, "speech")]
    if arch != "unknown":
        voice_ports.append(("delegate", OUT, delegate_channel, delegate_family))
    if arch == "front_brain":
        voice_ports += [("transcripts", OUT, Channel.EVENT, "transcript"), ("hints", IN, Channel.EVENT, "voice_hint")]
    bridge = bool(assistant) and speech_bridge_built()
    if bridge:
        voice_ports += [("observations", OUT, Channel.EVENT, "voice_observation")]
    surface_label = {"live": "GPT-Live", "realtime": "OpenAI Realtime", "gemini_live": "Gemini Live"}.get(voice.surface, "")
    nodes: list[Node] = [
        Node("mic", NodeKind.ENDPOINT, "Micro", endpoint_state, _ports(("audio_out", OUT, Channel.AUDIO, "audio")),
             Activation(False, "Entrée audio de la surface vocale."), endpoint_reason,
             endpoint_type="audio_input", process="voice"),
        Node("voice", NodeKind.BRAIN, "Voice Brain", voice_state, _ports(*voice_ports),
             Activation(False, "La surface vocale porte l'audio."), voice_reason,
             brain_type="voice_surface", process="voice", configurable=True,
             details={"surface": voice.surface, "surface_label": surface_label, "model": voice.model,
                      "stack": voice.stack, **({"brain_role": "voice"} if assistant else {})}),
    ]
    if assistant:
        nodes.append(Node(
            "luna", NodeKind.BRAIN, ROLE_LABELS["speech"], NodeState.INACTIVE,
            _ports(("reports", IN, Channel.EVENT, "task_report"), ("queries", OUT, Channel.EVENT, "speech_query"),
                   *((("speech", OUT, Channel.SPEECH, "speech"),
                      ("observations", IN, Channel.EVENT, "voice_observation")) if bridge else ())),
            Activation(False, "Rôle de Symphonia : agent et activation dans la fenêtre du cerveau."),
            "État lu dans Symphonia.", brain_type="speech_brain", process="symphonia", system=False, configurable=True,
            details={"brain_role": "speech"}))
    if arch == "front_brain":
        config = voice.composition.selection.config if voice.composition else None
        nodes.append(Node(
            "luna", NodeKind.BRAIN, "Front Brain « Luna »", voice_state,
            _ports(("transcripts", IN, Channel.EVENT, "transcript"), ("hints", OUT, Channel.EVENT, "voice_hint")),
            Activation(False, "Fait partie de l'architecture Front Brain. " + _ARCH_CHANGE_HINT), voice_reason,
            brain_type="front_brain", process="voice", configurable=True,
            details={"analysis_model": config.analysis_model.model_id if isinstance(config, FrontBrainVoiceConfig) else "",
                     "speculative_deltas": bool(getattr(config, "speculative_deltas", False))}))
    core_state = NodeState.ACTIVE if observations.core_running else NodeState.UNAVAILABLE
    core_ports = [("request", IN, Channel.REQUEST, "brain_request"), ("job", IN, Channel.TOOL_CALL, "brain_job"),
                  ("speech", OUT, Channel.SPEECH, "speech"), ("events", OUT, Channel.EVENT, "tool_brain_wake"),
                  ("agents", OUT, Channel.TOOL_CALL, "subagent_spawn")]
    if assistant:
        core_ports += [("reports", OUT, Channel.EVENT, "task_report"), ("queries", IN, Channel.EVENT, "speech_query"),
                       ("ui_requests", OUT, Channel.EVENT, "ui_request")]
    nodes.append(Node(
        "core", NodeKind.BRAIN, ROLE_LABELS["task"] if assistant else "Core Brain", core_state,
        _ports(*core_ports),
        Activation(False, "Core porte la conversation, le travail et la mémoire."),
        "" if observations.core_running else "Core n'est pas démarré (jeton de session absent).",
        brain_type="core", process="core", configurable=True, details={"brain_role": "task"} if assistant else {}))

    tool_mode, tool_source = resolve_mode(settings, env)
    live_mode = _live_tool_brain_mode(observations.tool_brain, observations.core_running)
    shown_mode = live_mode if live_mode is not None else tool_mode.value
    tool_state = {"active": NodeState.ACTIVE, "shadow": NodeState.SHADOW}.get(shown_mode, NodeState.INACTIVE)
    tool_reason = {
        "off": "Tool Brain coupé : Maestro garde seul la main sur l'écran.",
        "shadow": "Mode observation : décide et enregistre, n'exécute rien.",
        "active": f"Mode actif ; écran : {observations.tool_brain.ownership} ({observations.tool_brain.reason}).",
    }[shown_mode]
    if live_mode is None:
        tool_reason += " État vivant inconnu : Core arrêté ou publication illisible."
    env_raw = str(env.get(TOOL_BRAIN_MODE_ENV, "") or "").strip()
    env_locked_reason = (f"Imposé par l'environnement ({TOOL_BRAIN_MODE_ENV}={env_raw}) ; retirez la variable "
                         "pour le régler ici.") if tool_source == "env" else ""
    tool_ports = [("wake", IN, Channel.EVENT, "tool_brain_wake")]
    if assistant:
        tool_ports.append(("requests", IN, Channel.EVENT, "ui_request"))
    nodes.append(Node(
        "tool_brain", NodeKind.BRAIN, ROLE_LABELS["ui"] if assistant else "Tool Brain", tool_state, _ports(*tool_ports),
        Activation(tool_source != "env", env_locked_reason or "Mode lu au démarrage de Core."), tool_reason,
        brain_type="tool_brain", process="core", system=False, configurable=True,
        details={"mode": shown_mode, "persisted_mode": tool_mode.value, "mode_source": tool_source,
                 "modes": ["off", "shadow", "active"], "ownership": observations.tool_brain.ownership,
                 "ownership_reason": observations.tool_brain.reason, **({"brain_role": "ui"} if assistant else {})}))
    # Mode assistant (maestro-brains-v1 Slice 07) : le CLI cerveau local n'est ni démarré ni adopté
    # (docs/symphonia-assistant-mode.md § 2) ; personne ne lance donc ces sous-agents. Les montrer actifs, reliés au
    # Task Brain, laissait croire à un second chemin d'exécution à côté du PA.
    nodes.append(Node(
        "subagents", NodeKind.POOL, "Sous-agents", NodeState.INACTIVE if assistant else NodeState.ACTIVE,
        _ports(("spawn", IN, Channel.TOOL_CALL, "subagent_spawn")),
        Activation(False, "Lancés à la demande par le cerveau ; rôles et modèles dans l'onglet Sous-agents."),
        SUBAGENTS_ASSISTANT_REASON if assistant
        else "Lancés à la demande (outil Agent) ; rôle résolu par le registre des sous-agents.",
        process="cli", configurable=False))
    nodes.append(Node(
        "speakers", NodeKind.ENDPOINT, "Haut-parleurs", endpoint_state, _ports(("audio_in", IN, Channel.AUDIO, "audio")),
        Activation(False, "Sortie audio de la surface vocale."), endpoint_reason,
        endpoint_type="audio_output", process="voice"))

    def ref(node: str, port: str) -> PortRef:
        return PortRef(node, port)

    connections: list[Connection] = [
        Connection(ref("mic", "audio_out"), ref("voice", "audio_in"), Channel.AUDIO,
                   "Audio du micro vers la surface vocale", True, Mutability.REQUIRED_LOCKED,
                   "fixed:voice.capture", Applies.VOICE_RESTART,
                   locked_reason="La surface vocale ne fonctionne pas sans micro."),
        Connection(ref("voice", "audio_out"), ref("speakers", "audio_in"), Channel.AUDIO,
                   "Voix de Maestro vers les haut-parleurs", True, Mutability.REQUIRED_LOCKED,
                   "fixed:voice.playback", Applies.VOICE_RESTART,
                   locked_reason="La surface vocale dit les réponses ; il n'y a pas de synthèse séparée."),
    ]
    if arch == "duplex" and assistant:
        # Composition contenue du mode assistant (docs/symphonia-assistant-mode.md § 3) : Duplex délègue toujours au PA,
        # quel que soit le réglage enregistré (jamais relu, jamais réécrit) ; la liaison n'est donc pas un interrupteur.
        connections.append(Connection(
            ref("voice", "delegate"), ref("core", "request"), Channel.REQUEST,
            "Tours cerveau : la voix confie au PA tout ce qui n'est pas un réflexe", True, Mutability.REQUIRED_LOCKED,
            "fixed:assistant_containment.duplex", Applies.VOICE_RESTART,
            locked_reason="Mode assistant Symphonia : le PA est le seul cerveau de fond, la voix lui confie toujours "
                          "les demandes (composition contenue)."))
    elif arch == "duplex":
        enabled, pending = _voice_link_state(settings, env, BINDING_BRAIN_ORCHESTRATION, observations.voice)
        connections.append(Connection(
            ref("voice", "delegate"), ref("core", "request"), Channel.REQUEST,
            "Tours cerveau : la voix confie la demande à Core (outils, sous-agents)", enabled, Mutability.TOGGLEABLE,
            BINDING_BRAIN_ORCHESTRATION, Applies.VOICE_RESTART, pending=pending,
            impact_when_disabled=("La voix répond seule ; une demande d'action retombe sur l'analyse spéculative "
                                  "de Core, sans outils ni sous-agents.")))
    elif direct and voice.composition is not None:
        enabled, pending = _voice_link_state(settings, env, BINDING_VOICE_DELEGATION, observations.voice)
        connections.append(Connection(
            ref("voice", "delegate"), ref("core", "job"), Channel.TOOL_CALL,
            "Travail de fond : la voix confie la demande à Core (outil back_brain_delegate)", enabled,
            Mutability.TOGGLEABLE, BINDING_VOICE_DELEGATION, Applies.VOICE_RESTART, pending=pending,
            impact_when_disabled=("La voix traite seule : plus d'outil back_brain_delegate, aucun travail de fond, "
                                  "outil Core ni sous-agent.")))
    elif arch == "continuous_brain":
        connections.append(Connection(
            ref("voice", "delegate"), ref("core", "request"), Channel.REQUEST,
            "Chaque tour part au cerveau Core", True, Mutability.REQUIRED_LOCKED, BINDING_VOICE_ARCH,
            Applies.VOICE_RESTART,
            locked_reason="En mode cerveau continu, chaque tour part à Core. " + _ARCH_CHANGE_HINT))
    elif arch == "legacy":
        connections.append(Connection(
            ref("voice", "delegate"), ref("core", "job"), Channel.TOOL_CALL,
            "La voix confie le travail à l'agent du Control Center (claude_task)", True,
            Mutability.REQUIRED_LOCKED, BINDING_VOICE_ARCH, Applies.VOICE_RESTART,
            locked_reason="En mode legacy, le travail passe toujours par l'agent du Control Center. " + _ARCH_CHANGE_HINT))
    if arch == "front_brain":
        for source, target, purpose in ((ref("voice", "transcripts"), ref("luna", "transcripts"),
                                         "Transcriptions vers l'analyse de Luna"),
                                        (ref("luna", "hints"), ref("voice", "hints"),
                                         "Indications de Luna vers la surface vocale")):
            connections.append(Connection(source, target, Channel.EVENT, purpose, True, Mutability.REQUIRED_LOCKED,
                                          BINDING_VOICE_ARCH, Applies.VOICE_RESTART,
                                          locked_reason="Fait partie de l'architecture Front Brain. " + _ARCH_CHANGE_HINT))
    if assistant:
        # Mode assistant (maestro-speech-owns-voice Slice 06, L5/L7) : la parole de Core vers Voice n'est PLUS une arête
        # normale -- Speech porte parole et briefing (`luna.speech->voice.speech_in`, projetée par `_assistant_links`).
        # Celle-ci est le repli d'aujourd'hui (annonces du PA dites telles quelles) : gouvernée par Speech, coupée ici,
        # `overlay_brains` la montre (repli) quand Speech ne tourne pas et la retire quand il tourne.
        connections.append(Connection(
            ref("core", "speech"), ref("voice", "speech_in"), Channel.SPEECH,
            "Repli : Speech ne tourne pas, les annonces du PA sont dites telles quelles par la voix", False,
            Mutability.GOVERNED, "fixed:brain.speech.requested", None,
            governed_by=GovernedBy("brain_config", "luna", "role_enabled"),
            impact_when_disabled="Speech tourne : c'est lui qui parle (arête Speech vers Voice)."))
    else:
        connections.append(Connection(
            ref("core", "speech"), ref("voice", "speech_in"), Channel.SPEECH,
            "Parole demandée par Core (rappels, résultats de travail)", True, Mutability.REQUIRED_LOCKED,
            "fixed:brain.speech.requested", Applies.LIVE,
            locked_reason="La parole de Core passe toujours par la surface vocale."))

    tool_enabled_persisted = tool_mode.value != "off"
    if live_mode is None:
        tool_enabled, tool_pending = tool_enabled_persisted, None
    else:
        tool_enabled = live_mode != "off"
        tool_pending = (Pending(tool_enabled_persisted, Applies.CORE_RESTART)
                        if tool_enabled != tool_enabled_persisted else None)
    connections.append(Connection(
        ref("core", "events"), ref("tool_brain", "wake"), Channel.EVENT,
        "Réveils du Tool Brain : tours, intentions d'interface, parole, changements d'écran", tool_enabled,
        Mutability.REQUIRED_LOCKED if tool_source == "env" else Mutability.TOGGLEABLE,
        BINDING_TOOL_BRAIN, Applies.CORE_RESTART, locked_reason=env_locked_reason, pending=tool_pending,
        impact_when_disabled="Le Tool Brain ne se réveille plus ; Maestro garde seul la main sur l'écran."))
    # `never` coupe réellement la liaison : outil `Agent` retiré au lancement du CLI cerveau et appel refusé par le
    # hook dès l'appel suivant (docs/brain-config.md). Les autres niveaux ne changent que la consigne.
    agents_enabled, agents_pending = _subagents_link_state(delegation, launched_delegation)
    if assistant:
        agents_enabled, agents_pending = False, None  # le CLI local est fermé : rien ne passe par cette liaison
    connections.append(Connection(
        ref("core", "agents"), ref("subagents", "spawn"), Channel.TOOL_CALL,
        "Lancement de sous-agents (outil Agent) pour les rôles du registre",
        agents_enabled, Mutability.GOVERNED,
        BINDING_SUBAGENTS, None, governed_by=GovernedBy("brain_config", "core", "delegation"), pending=agents_pending,
        impact_when_disabled="Gouvernée par la tendance de délégation du cerveau Core (fenêtre du cerveau)."))

    if assistant:
        connections += _assistant_links(bridge=bridge)

    inputs = _revision_inputs(settings, env, delegation)
    if assistant:
        inputs["assistant"] = True  # seulement en mode assistant : la révision du mode local ne change pas
    snapshot = ArchitectureSnapshot(
        topology_revision(inputs),
        VoiceArchitectureRef(arch, ARCHITECTURE_LABELS.get(arch, arch), source=voice.source),
        tuple(nodes), tuple(connections))
    validate_snapshot(snapshot)
    return snapshot


#: Mode assistant : pourquoi le pool de sous-agents locaux est inactif (le PA délègue dans Symphonia).
SUBAGENTS_ASSISTANT_REASON = ("Mode assistant Symphonia : le cerveau CLI local n'est pas démarré, il ne lance aucun "
                              "sous-agent. Le PA confie le travail à ses missions déléguées, dans Symphonia.")


def _assistant_links(*, bridge: bool) -> list[Connection]:
    """Les liaisons des rôles de Symphonia (Slice 06) : gouvernées par l'activation du rôle (fenêtre du cerveau),
    coupées ici ; `overlay_brains` les allume d'après la lecture des rôles (jamais supposé)."""

    def governed(source: PortRef, target: PortRef, node: str, binding: str, purpose: str, impact: str) -> Connection:
        return Connection(source, target, Channel.EVENT, purpose, False, Mutability.GOVERNED, binding, None,
                          governed_by=GovernedBy("brain_config", node, "role_enabled"), impact_when_disabled=impact)

    links = [
        governed(PortRef("core", "reports"), PortRef("luna", "reports"), "luna", "symphonia:maestro_speech",
                 "Comptes rendus du PA vers Speech (assistant.task.reported.v1 : fin de tour, avancement, tour direct)",
                 "Speech ne tourne pas : le PA dit lui-même ses comptes rendus (annonces telles quelles)."),
        governed(PortRef("luna", "queries"), PortRef("core", "queries"), "luna", "symphonia:maestro_speech",
                 "Speech interroge le PA (speech.ask_task) ; la réponse revient par la même liaison",
                 "Speech ne tourne pas : aucune interrogation du PA."),
    ]
    if bridge:
        speech = governed(PortRef("luna", "speech"), PortRef("voice", "speech_in"), "luna", "symphonia:maestro_speech",
                          "Speech parle (speak) et briefe la voix (contexte discret, jamais dit), par Core qui relaie",
                          "Speech ne tourne pas : les annonces du PA restent dites telles quelles (repli).")
        links += [
            Connection(speech.source, speech.target, Channel.SPEECH, speech.purpose, False, Mutability.GOVERNED,
                       speech.binding, None, governed_by=speech.governed_by,
                       impact_when_disabled=speech.impact_when_disabled),
            governed(PortRef("voice", "observations"), PortRef("luna", "observations"), "luna", "fixed:maestro.observations",
                     "Ce que Voice a dit et entendu (observations)",
                     "Speech ne tourne pas : Maestro n'envoie aucune observation (jamais un tour, jamais au PA)."),
        ]
    links.append(governed(PortRef("core", "ui_requests"), PortRef("tool_brain", "requests"), "tool_brain",
                          "symphonia:maestro_ui", "Demandes d'affichage du PA vers l'UI Brain (maestro.ui.requested.v1)",
                          "L'UI Brain ne tourne pas : personne ne décide de l'écran à la place de Maestro."))
    return links


def _subagents_link_state(persisted: DelegationTendency,
                          launched: DelegationTendency | None) -> tuple[bool, Pending | None]:
    """État vivant de la liaison Core → Sous-agents et ce qui attend la relance du CLI cerveau.

    - vers `never` : le hook refuse dès l'appel suivant, la coupure est effective sans relance ;
    - depuis `never` : le CLI vivant n'a toujours pas l'outil `Agent` ; `enabled` reste faux et `pending` dit
      qu'il revient au prochain lancement du CLI (`core_restart`) ;
    - aucun lancement connu : la valeur enregistrée, sans `pending`.
    """

    if persisted is DelegationTendency.NEVER:
        return False, None
    if launched is DelegationTendency.NEVER:
        return False, Pending(True, Applies.CORE_RESTART)
    return True, None


def _revision_inputs(settings: Mapping[str, Any], env: Mapping[str, str],
                     delegation: DelegationTendency = DEFAULT_DELEGATION) -> dict[str, object]:
    keys = (VOICE_ARCHITECTURE_SETTING, "voice_arch", "voice_stack", VOICE_SURFACE_SETTING, TOOL_BRAIN_SETTING)
    # La tendance n'entre dans l'empreinte que hors du défaut : un graphe sans réglage garde la révision d'avant.
    governed = {} if delegation is DEFAULT_DELEGATION else {"governed": {BINDING_SUBAGENTS: delegation.value}}
    return {**governed,
            "settings": {key: settings.get(key) for key in keys},
            "env": {name: str(env.get(name, "") or "").strip()
                    for name in (TOOL_BRAIN_MODE_ENV, "JARVIS_VOICE_ARCH", "JARVIS_VOICE_STACK")}}


# ------------------------------------------------------------------ mutation

VoiceSwitchRequester = Callable[[Mapping[str, Any], Mapping[str, Any], RuntimeObservations], "dict[str, object] | None"]


def request_voice_switch(runtime_root: Path | str, env: Mapping[str, str]) -> VoiceSwitchRequester:
    """Demande à Voice de recharger sa configuration : la règle unique `voice_switch.plan_voice_switch`, la même
    que `POST /api/settings` (mise en commun à la Slice 07). Source = configuration publiée par Voice si fraîche
    (`observations.voice` ne porte qu'un battement frais), sinon celle des réglages précédents."""

    def issue(previous: Mapping[str, Any], updated: Mapping[str, Any],
              observations: RuntimeObservations) -> dict[str, object] | None:
        from jarvis.runtime.voice_switch import plan_voice_switch
        running = observations.voice.get("configuration_id") if observations.voice else None
        plan = plan_voice_switch(previous, updated, running_configuration_id=running, environ=env)
        return plan.issue(Path(runtime_root)) if plan is not None else None

    return issue


_VOICE_BINDINGS = frozenset({BINDING_BRAIN_ORCHESTRATION, BINDING_VOICE_DELEGATION})
_WRITABLE_BINDINGS = _VOICE_BINDINGS | {BINDING_TOOL_BRAIN}


@dataclass(frozen=True, slots=True)
class MutationResult:
    snapshot: ArchitectureSnapshot
    changed: bool
    voice_switch: Mapping[str, object] | None = None


class ArchitectureGraphService:
    """Snapshot et écritures de topologie. Les écritures sont sérialisées dans le processus (verrou) ;
    une écriture concurrente d'une autre page est détectée par la révision calculée."""

    def __init__(self, runtime_root: Path | str, *, store: SettingsStore | None = None,
                 environ: Mapping[str, str] | None = None,
                 observe: Callable[[], RuntimeObservations] | None = None,
                 voice_switch: VoiceSwitchRequester | None = None, journal: Any = None) -> None:
        self.runtime_root = Path(runtime_root)
        self.store = store or FileSettingsStore(self.runtime_root)
        self._environ = environ
        self._observe = observe or (lambda: observe_runtime(self.runtime_root))
        self._voice_switch = voice_switch
        self.journal = journal
        self._lock = threading.Lock()

    @property
    def environ(self) -> Mapping[str, str]:
        return os.environ if self._environ is None else self._environ

    @property
    def write_lock(self) -> threading.Lock:
        """Verrou des écritures de `control-center-settings.json` faites par ce processus hors de `/api/settings` :
        la configuration des cerveaux (Slice 02) le prend pour ses propres écritures du même fichier. Non réentrant :
        ne pas appeler une méthode d'écriture de ce service en le tenant."""
        return self._lock

    def delegation(self) -> DelegationTendency:
        return brain_config_store.delegation_for(self.runtime_root, "core")

    def launched_delegation(self) -> DelegationTendency | None:
        return brain_config_store.launched_delegation(self.runtime_root)

    def snapshot(self) -> ArchitectureSnapshot:
        return project_architecture(self.store.read(), environ=self.environ, observations=self._observe(),
                                    delegation=self.delegation(),
                                    launched_delegation=self.launched_delegation())

    def set_tool_brain_mode(self, mode: object, *, base_revision: object) -> MutationResult:
        """Choisir `off | shadow | active` (réglage du nœud Tool Brain, Slice 02). Même transaction que la liaison
        `core.events->tool_brain.wake`, dont c'est le seul autre écrivain : révision vérifiée, variable
        d'environnement prioritaire refusée, écriture atomique du bloc `tool_brain`, effet au démarrage de Core."""

        if not isinstance(mode, str) or mode not in TOOL_BRAIN_MODES:
            raise ArchitectureGraphError(REQUEST_INVALID, "Mode du Tool Brain inconnu : attendu off, shadow ou active.")
        with self._lock:
            settings = self.store.read()
            current = project_architecture(settings, environ=self.environ, observations=self._observe(),
                                           delegation=self.delegation(), launched_delegation=self.launched_delegation())
            self._check_revision(current, base_revision)
            conn = current.connection(TOOL_BRAIN_CONNECTION)
            if conn is not None and conn.mutability is Mutability.REQUIRED_LOCKED:
                raise ArchitectureGraphError(CONNECTION_LOCKED, conn.locked_reason)
            if settings_mode(settings) is not None and settings_mode(settings).value == mode:  # type: ignore[union-attr]
                self._emit("architecture.tool_brain.unchanged", "Mode du Tool Brain déjà enregistré", {"mode": mode})
                return MutationResult(current, False)
            updated = deepcopy(dict(settings))
            block = updated.get(TOOL_BRAIN_SETTING)
            block = dict(block) if isinstance(block, dict) else {}
            block["mode"] = mode
            updated[TOOL_BRAIN_SETTING] = block
            context = {"binding": BINDING_TOOL_BRAIN, "mode": mode}
            try:
                self.store.write(updated)
            except OSError as exc:
                self._emit("architecture.tool_brain.write_failed", "Écriture du mode du Tool Brain impossible",
                           {**context, "error_class": type(exc).__name__}, level="error")
                raise ArchitectureGraphError(APPLY_FAILED, f"Réglages non enregistrés : {type(exc).__name__}: {exc}") from exc
            self._emit("architecture.tool_brain.updated", "Mode du Tool Brain modifié",
                       {**context, "applies": Applies.CORE_RESTART.value})
        return MutationResult(self.snapshot(), True)

    def set_connection_enabled(self, conn_id: str, *, base_revision: object, enabled: object) -> MutationResult:
        if type(enabled) is not bool:
            raise ArchitectureGraphError(REQUEST_INVALID, "« enabled » doit être un booléen.")
        with self._lock:
            settings = self.store.read()
            observations = self._observe()
            current = project_architecture(settings, environ=self.environ, observations=observations,
                                           delegation=self.delegation(), launched_delegation=self.launched_delegation())
            conn = self._writable(current, conn_id, base_revision)
            if _persisted_value(settings, conn.binding, self.environ) == enabled:
                self._emit("architecture.connection.unchanged", "Liaison déjà dans l'état demandé",
                           {"connection_id": conn_id, "enabled": enabled, "binding": conn.binding})
                return MutationResult(current, False)
            return self._commit(settings, observations, conn, enabled)

    def create_connection(self, *, base_revision: object, source: object, target: object,
                          channel: object) -> MutationResult:
        with self._lock:
            current = self.snapshot()
            self._check_revision(current, base_revision)
            src, dst = _port_ref(source, "source"), _port_ref(target, "target")
            src_node, dst_node = current.node(src.node), current.node(dst.node)
            if src_node is None or dst_node is None:
                raise ArchitectureGraphError(CONNECTION_UNKNOWN, "Nœud absent de l'architecture courante.")
            src_port, dst_port = src_node.port(src.port), dst_node.port(dst.port)
            problem = port_incompatibility(src_port, dst_port)
            if problem is None and str(channel) != src_port.channel.value:  # type: ignore[union-attr]
                problem = f"Canal demandé « {channel} » différent de celui des ports ({src_port.channel.value})."  # type: ignore[union-attr]
            if problem:
                raise ArchitectureGraphError(CONNECTION_INCOMPATIBLE, problem)
            existing = current.connection(connection_id(src, dst))
            if existing is not None:
                raise ArchitectureGraphError(CONNECTION_UNBINDABLE, "Cette liaison existe déjà ; "
                                             + ("activez-la plutôt." if existing.mutability is Mutability.TOGGLEABLE
                                                else "elle ne se recrée pas."))
            raise ArchitectureGraphError(CONNECTION_UNBINDABLE, "Ports compatibles, mais aucun mécanisme du runtime "
                                         "ne peut porter cette liaison : elle n'aurait aucun effet réel.")

    def delete_connection(self, conn_id: str, *, base_revision: object) -> MutationResult:
        with self._lock:
            current = self.snapshot()
            conn = self._writable(current, conn_id, base_revision)
            if conn.mutability is not Mutability.CREATABLE_REMOVABLE:
                raise ArchitectureGraphError(CONNECTION_NOT_REMOVABLE,
                                             "Cette liaison ne se supprime pas ; désactivez-la plutôt.")
            raise ArchitectureGraphError(CONNECTION_UNBINDABLE, "Aucune liaison supprimable n'existe dans ce runtime.")

    # -- internals

    @staticmethod
    def _check_revision(current: ArchitectureSnapshot, base_revision: object) -> None:
        if base_revision != current.revision:
            raise ArchitectureGraphError(REVISION_STALE, "L'architecture a changé depuis votre lecture ; "
                                         "relisez-la avant de modifier une liaison.")

    def _writable(self, current: ArchitectureSnapshot, conn_id: str, base_revision: object) -> Connection:
        self._check_revision(current, base_revision)
        conn = current.connection(conn_id)
        if conn is None:
            raise ArchitectureGraphError(CONNECTION_UNKNOWN, f"Liaison inconnue dans l'architecture courante : {conn_id}.")
        if conn.mutability is Mutability.REQUIRED_LOCKED:
            raise ArchitectureGraphError(CONNECTION_LOCKED, conn.locked_reason)
        if conn.mutability is Mutability.GOVERNED:
            raise ArchitectureGraphError(CONNECTION_GOVERNED, "Liaison gouvernée par la tendance de délégation du "
                                         "cerveau : réglez-la dans la fenêtre du cerveau.")
        if conn.binding not in _WRITABLE_BINDINGS:  # a toggleable link without a writer is a projection defect
            raise ArchitectureGraphError(CONNECTION_UNBINDABLE, f"Aucun écrivain pour {conn.binding}.")
        return conn

    def _commit(self, settings: dict[str, Any], observations: RuntimeObservations, conn: Connection,
                enabled: bool) -> MutationResult:
        context = {"connection_id": conn.id, "binding": conn.binding, "enabled": enabled}
        try:
            updated = _flip_settings(settings, conn.binding, enabled)
            # Validation complète avant toute écriture : projection cohérente, et pour une liaison vocale,
            # composition cible démarrable (sinon Voice refuserait de démarrer sur ces réglages).
            project_architecture(updated, environ=self.environ, observations=observations, delegation=self.delegation())
            if conn.binding in _VOICE_BINDINGS:
                resolve_voice_composition(updated, environ=self.environ)
        except (VoiceConfigError, ConfigurationError, ValueError) as exc:
            self._emit("architecture.connection.rejected", "Configuration cible refusée, rien d'écrit",
                       {**context, "code": getattr(exc, "code", type(exc).__name__)}, level="warning")
            raise ArchitectureGraphError(APPLY_FAILED, f"Configuration refusée, rien n'a été écrit : {exc}") from exc
        switch = self.write_settings(settings, updated, voice=conn.binding in _VOICE_BINDINGS,
                                     observations=observations, context=context)
        self._emit("architecture.connection.updated", "Liaison du graphe modifiée",
                   {**context, "applies": conn.applies.value if conn.applies else None,
                    "voice_switch_request_id": switch.get("request_id") if switch else None})
        return MutationResult(self.snapshot(), True, switch)

    def write_settings(self, previous: dict[str, Any], updated: dict[str, Any], *, voice: bool,
                       observations: RuntimeObservations | None = None,
                       context: Mapping[str, object] | None = None) -> Mapping[str, object] | None:
        """Écrire `updated` (déjà validé par l'appelant) puis, pour un réglage relu par Voice, demander sa relance ;
        si la demande échoue, `previous` est réécrit. Rend la demande de bascule émise (ou `None`).

        L'appelant tient `write_lock` (la liaison du graphe, ou la configuration des cerveaux de la Slice 02, qui
        réutilise ici la même discipline au lieu d'en recopier une). Lève `ArchitectureGraphError(APPLY_FAILED)`.
        """

        context = dict(context or {})
        try:
            self.store.write(updated)
        except OSError as exc:
            self._emit("architecture.connection.write_failed", "Écriture des réglages impossible, rien d'écrit",
                       {**context, "error_class": type(exc).__name__}, level="error")
            raise ArchitectureGraphError(APPLY_FAILED, f"Réglages non enregistrés : {type(exc).__name__}: {exc}") from exc
        switch = None
        if voice:
            requester = self._voice_switch or request_voice_switch(self.runtime_root, self.environ)
            try:
                switch = requester(previous, updated, observations or self._observe())
            except (OSError, ValueError, VoiceConfigError, ConfigurationError) as exc:
                self._rollback(previous, context, exc)
                raise ArchitectureGraphError(APPLY_FAILED, "La voix n'a pas pu être relancée sur la nouvelle "
                                             f"configuration ; réglage précédent rétabli ({type(exc).__name__}).") from exc
        if switch:
            self._emit("voice.switch.requested", "Voice architecture switch requested", dict(switch))
        return switch

    def _rollback(self, previous: dict[str, Any], context: Mapping[str, object], cause: Exception) -> None:
        try:
            self.store.write(previous)
        except OSError as exc:
            self._emit("architecture.connection.rollback_failed",
                       "Bascule de Voice impossible ET réglages précédents non rétablis : état à vérifier",
                       {**context, "error_class": type(exc).__name__, "cause_class": type(cause).__name__},
                       level="error")
            raise ArchitectureGraphError(APPLY_FAILED, "Bascule de Voice impossible, et les réglages précédents n'ont "
                                         f"pas pu être rétablis ({type(exc).__name__}) : relisez l'architecture.") from exc
        self._emit("architecture.connection.rolled_back", "Bascule de Voice impossible, réglages précédents rétablis",
                   {**context, "cause_class": type(cause).__name__}, level="error")

    def _emit(self, kind: str, message: str, data: Mapping[str, object], *, level: str = "info") -> None:
        if self.journal is None:
            return
        try:
            self.journal.emit(kind, message, level=level, data=dict(data))
        except Exception:  # noqa: BLE001
            pass  # argued: the journal is evidence, never authority over a committed or refused write


def _port_ref(raw: object, name: str) -> PortRef:
    if not isinstance(raw, dict) or not isinstance(raw.get("node"), str) or not isinstance(raw.get("port"), str):
        raise ArchitectureGraphError(REQUEST_INVALID, f"« {name} » doit être {{node, port}}.")
    return PortRef(raw["node"], raw["port"])
