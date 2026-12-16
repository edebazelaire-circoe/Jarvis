"""Cerveaux de Maestro : la face client du contrat Symphonia `docs/concepts/maestro-brains.md` (source de vérité).

Tâche `maestro-brains-v1`, Slice 01. Domaine pur : aucune E/S, aucune horloge, aucun réseau. Ce module lit et écrit
exactement le fil de Symphonia ; il ne décide rien. Trois enveloppes :

- la **lecture des rôles** (`GET /api/maestro/brains`) : `BrainBinding` par rôle (`voice`, `speech`, `task`, `ui`),
  dans cet ordre, et les agents Symphonia que la personne peut lier (`EligibleAgent`). Chaque rôle porte le nœud du
  graphe de Maestro qu'il est (`maestro_brain_id` : `voice`, `luna`, `core`, `tool_brain` ; Speech remplace `luna`) ;
- la **publication de Speech** (`publication` d'une annonce du long-poll de genre `speech_publication`) :
  `silent_context` (Voice doit le savoir, sans le dire) ou `speak` (Voice l'amène, avec ses mots ; texte exact
  seulement si `verbatim`). `ignore` ne passe jamais le fil : il est refusé ici aussi ;
- l'**observation de la voix** (Maestro → Symphonia) : ce que Voice a réellement dit ou entendu, `confirmed` (transcrit
  par le fournisseur) ou `estimated` (ce qui devait être joué). Ce n'est jamais un tour de la personne.

Les objets sont fermés (une clé inconnue est refusée), comme côté Symphonia : un changement du fil est un changement
du contrat, fait des deux côtés avec les fixtures `tests/fixtures/maestro_brains/` (copies conformes).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
import re
from typing import Any

from jarvis.domain.symphonia_assistant import WireError, parse_instant

BRAINS_PATH = "/api/maestro/brains"
SPEECH_ANNOUNCEMENT_KIND = "speech_publication"
#: Ordre du fil et nœud du graphe de Maestro de chaque rôle (décision H3 de la tâche).
BRAIN_ROLES = ("voice", "speech", "task", "ui")
MAESTRO_GRAPH_IDS = {"voice": "voice", "speech": "luna", "task": "core", "ui": "tool_brain"}
ROLE_KEYS = {"voice": None, "speech": "maestro_speech", "task": "personal_assistant", "ui": "maestro_ui"}
BRAIN_STATES = frozenset({"bound", "unbound", "disabled", "unavailable", "client_owned"})
FALLBACKS = {"speech": "legacy_announcements", "ui": "no_ui_brain", "task": "pa_unavailable",
             "voice": "maestro_voice_config"}
#: Raisons de `degraded_reason` (contrat § 3.1) : celles du titulaire, puis celles de la disponibilité (§ 3.6, Slices
#: 02 et 05) -- un titulaire qui existe et est actif, mais ne peut pas tenir le rôle maintenant.
HOLDER_REASONS = frozenset({"agent_not_found", "agent_disabled", "agent_identity_changed", "role_unreadable",
                            "subscriptions_unmaterialized"})
READINESS_REASONS = frozenset({"events_module_missing", "speech_module_missing", "task_reports_not_subscribed",
                               "ui_failures_not_subscribed", "session_openings_not_subscribed", "ui_requests_not_subscribed",
                               "maestro_session_absent",
                               "maestro_ui_capabilities_missing"})
DEGRADED_REASONS = HOLDER_REASONS | READINESS_REASONS
#: Clés des réglages propres à un rôle (contrat § 3.3) : Speech (Slice 02), UI (Slice 05). Symphonia les valide ;
#: Maestro les lit telles quelles (aucun second schéma ici), ce tableau ne fait que les nommer.
ROLE_SETTING_KEYS = {"speech": frozenset({"rebrief_max_items", "hot_path_max_tool_calls", "task_query_max_per_wake",
                                          "briefing_deadline_ms", "run_model", "run_reasoning"}),
                     "ui": frozenset({"max_mutations_per_run", "preferred_forms"})}
SOURCES = frozenset({"assignment", "default", "none", "client"})
SUBSCRIPTION_STATUSES = frozenset({"active", "suspended", "pending"})
ACTIVITY_PHASES = ("woken", "started", "noop", "completed", "failed")
PUBLICATION_MODES = frozenset({"silent_context", "speak"})
FRESHNESS = frozenset({"verified", "reported", "stale"})
#: « Speech pour tout » (tâche `maestro-speech-owns-voice`, Slice 01, contrat § 13) : marqueur de repli de la
#: publication, marques de latence d'une activité, valeurs par défaut et bornes des réglages de Speech.
FALLBACK_MARKERS = frozenset({"speech_deadline"})
FALLBACK_ID_PREFIX = "fallback:"
LATENCY_MARKS = ("T0", "T1", "T_ack", "T2", "T3", "T3p", "T4", "T5", "T6", "T7")
PATH_MARKS = ("T0", "T1", "T2", "T3", "T4", "T5", "T6", "T7")
#: Qui estampille quoi. Les marques de Maestro (T0, T1, T_ack, T2, T6, T7) ne voyagent jamais dans une activité de
#: Symphonia : Maestro les garde dans sa propre trace.
MARK_OWNERS = {"T0": "voice", "T1": "voice", "T_ack": "voice", "T2": "core", "T3": "task", "T3p": "task",
               "T4": "event_module", "T5": "speech", "T6": "core", "T7": "voice"}
ACTIVITY_MARKS = {"task": frozenset({"T3", "T3p"}), "speech": frozenset({"T3", "T4", "T5"}), "ui": frozenset()}
#: `run_model` / `run_reasoning` (maestro-fluid-conversation Slice 11, G5) : le modèle et la réflexion des tours de Speech, des
#: textes choisis chez Symphonia (jamais bornés ici, seulement non vides) ; les autres réglages sont des entiers bornés.
SPEECH_TEXT_SETTINGS = {"run_model": "sonnet-5.5-claude", "run_reasoning": "rapid"}
SPEECH_SETTING_DEFAULTS = {"rebrief_max_items": 12, "hot_path_max_tool_calls": 3, "task_query_max_per_wake": 2,
                           "briefing_deadline_ms": 12_000, **SPEECH_TEXT_SETTINGS}
SPEECH_SETTING_RANGES = {"rebrief_max_items": (0, 12), "hot_path_max_tool_calls": (1, 6),
                         "task_query_max_per_wake": (0, 4), "briefing_deadline_ms": (2_000, 30_000)}
SPEECH_DEADLINE = "speech_deadline"
MAX_OBSERVATION_TEXT_CHARS = 4000

_CODE = re.compile(r"[a-z][a-z0-9_.:-]{0,79}")
_CANDIDATE_ID = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
_OBSERVATION_ID = re.compile(r"vobs_[0-9a-f]{32}")
_SESSION_ID = re.compile(r"mae_[0-9a-f]{32}")
_ANNOUNCEMENT_ID = re.compile(r"mann_[0-9a-f]{32}")


def _closed(payload: object, name: str, required: set[str], optional: set[str] = frozenset()) -> dict[str, Any]:
    if not isinstance(payload, Mapping):
        raise WireError(f"{name} must be a JSON object")
    missing = required - set(payload)
    if missing:
        raise WireError(f"{name} lacks {', '.join(sorted(missing))}")
    unknown = set(payload) - required - set(optional)
    if unknown:
        raise WireError(f"unexpected {name} fields: {', '.join(sorted(map(str, unknown)))}")
    return dict(payload)


def _text(value: object, name: str, low: int, high: int) -> str:
    if not isinstance(value, str) or not low <= len(value) <= high:
        raise WireError(f"{name} must be a string of {low} to {high} characters")
    return value


def _flag(value: object, name: str) -> bool:
    if not isinstance(value, bool):
        raise WireError(f"{name} must be a boolean")
    return value


def _unit(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0.0 <= float(value) <= 1.0:
        raise WireError(f"{name} must be a number in [0, 1]")
    return float(value)


def _one_of(value: object, allowed: frozenset[str] | tuple[str, ...], name: str) -> str:
    if value not in allowed:
        raise WireError(f"{name} must be one of {sorted(allowed)}")
    return str(value)


# ---------------------------------------------------------------------- lecture des rôles


@dataclass(frozen=True, slots=True)
class BrainSubscription:
    """Une ligne du réveil d'un rôle : une intention déclarée et/ou l'abonnement d'événements qui la sert."""

    descriptor_key: str
    filters: Mapping[str, Any]
    status: str
    managed: bool
    subscription_id: str | None
    note: str = ""

    @classmethod
    def from_payload(cls, payload: object) -> BrainSubscription:
        data = _closed(payload, "brain subscription",
                       {"descriptor_key", "filters", "status", "managed", "subscription_id"}, {"note"})
        if not isinstance(data["filters"], Mapping):
            raise WireError("brain subscription filters must be an object")
        sid = data["subscription_id"]
        status = _one_of(data["status"], SUBSCRIPTION_STATUSES, "brain subscription status")
        if sid is not None:
            _text(sid, "brain subscription id", 1, 128)
        if status == "pending" and sid is not None:
            raise WireError("a pending brain subscription has no subscription id")
        return cls(_text(data["descriptor_key"], "descriptor_key", 3, 200), dict(data["filters"]), status,
                   _flag(data["managed"], "managed"), sid, _text(data.get("note", ""), "note", 0, 300))


def validate_marks(marks: object, role: str | None = None) -> dict[str, str]:
    """Marques de latence d'une activité : connues, instants UTC, celles du rôle seulement, chemin principal sans
    retour en arrière (comme Symphonia, § 13.4). Identifiants et instants : jamais de contenu."""
    if not isinstance(marks, Mapping):
        raise WireError("brain activity marks must be an object {mark: instant}")
    allowed = ACTIVITY_MARKS[role] if role is not None else frozenset(LATENCY_MARKS)
    stamped: dict[str, Any] = {}
    for key, instant in marks.items():
        _one_of(key, LATENCY_MARKS, "brain activity mark")
        if key not in allowed:
            raise WireError(f"mark {key} is not stamped by a {role} activity")
        stamped[key] = parse_instant(instant, f"mark {key}")
    path = [stamped[mark] for mark in PATH_MARKS if mark in stamped]
    if any(later < earlier for earlier, later in zip(path, path[1:])):
        raise WireError("main-path marks must not run backwards")
    return {mark: marks[mark] for mark in LATENCY_MARKS if mark in marks}


@dataclass(frozen=True, slots=True)
class BrainActivity:
    """Une étape du travail d'un cerveau (`maestro_brain.<phase>`) : identifiants et codes seulement."""

    activity_id: str
    role: str
    phase: str
    at: str
    agent_key: str = ""
    run_id: str = ""
    trigger: str = ""
    reason_code: str = ""
    outcome: str = ""
    error_code: str = ""
    duration_ms: int | None = None
    marks: Mapping[str, str] = field(default_factory=dict)

    @property
    def event(self) -> str:
        return f"maestro_brain.{self.phase}"

    @classmethod
    def from_payload(cls, payload: object) -> BrainActivity:
        data = _closed(payload, "brain activity", {"activity_id", "event", "role", "phase", "at"},
                       {"agent_key", "run_id", "trigger", "reason_code", "outcome", "error_code", "duration_ms",
                        "marks"})
        phase = _one_of(data["phase"], ACTIVITY_PHASES, "brain activity phase")
        if data["event"] != f"maestro_brain.{phase}":
            raise WireError("brain activity event does not match its phase")
        role = _one_of(data["role"], ("speech", "task", "ui"), "brain activity role")
        parse_instant(data["at"], "brain activity at")
        codes = {name: data.get(name, "") for name in ("trigger", "reason_code", "outcome", "error_code")}
        for name, value in codes.items():
            if value and not (isinstance(value, str) and _CODE.fullmatch(value)):
                raise WireError(f"brain activity {name} must be a code")
        if (phase == "failed") != bool(codes["error_code"]) or (phase == "noop") != bool(codes["reason_code"]):
            raise WireError("brain activity error_code / reason_code do not match its phase")
        duration = data.get("duration_ms")
        if duration is not None and (isinstance(duration, bool) or not isinstance(duration, int) or duration < 0):
            raise WireError("brain activity duration_ms must be a non-negative integer")
        marks = validate_marks(data["marks"], role) if "marks" in data else {}
        return cls(_text(data["activity_id"], "activity_id", 1, 128), role, phase, data["at"],
                   _text(data.get("agent_key", ""), "agent_key", 0, 200), _text(data.get("run_id", ""), "run_id", 0, 160),
                   codes["trigger"], codes["reason_code"], codes["outcome"], codes["error_code"], duration, marks)


_BINDING_FIELDS = {"role", "role_key", "maestro_brain_id", "agent_key", "agent_identity", "display_name", "enabled",
                   "state", "degraded_reason", "fallback", "source", "subscriptions", "settings", "last_activity"}


@dataclass(frozen=True, slots=True)
class BrainBinding:
    """Un rôle tel que Symphonia le sert : son agent, son état, ce qui se passe à la place (`fallback`)."""

    role: str
    maestro_brain_id: str
    agent_key: str | None
    agent_identity: str
    display_name: str
    enabled: bool
    state: str
    degraded_reason: str | None
    fallback: str
    source: str
    subscriptions: tuple[BrainSubscription, ...]
    settings: Mapping[str, Any]
    last_activity: BrainActivity | None

    @property
    def runs(self) -> bool:
        """Le cerveau tourne-t-il comme lié ? Sinon, seul son `fallback` s'applique."""
        return self.state == "bound"

    @classmethod
    def from_payload(cls, payload: object) -> BrainBinding:
        data = _closed(payload, "brain", _BINDING_FIELDS)
        role = _one_of(data["role"], BRAIN_ROLES, "brain role")
        state = _one_of(data["state"], BRAIN_STATES, "brain state")
        if data["role_key"] != ROLE_KEYS[role] or data["maestro_brain_id"] != MAESTRO_GRAPH_IDS[role]:
            raise WireError("brain role_key / maestro_brain_id do not match the role")
        if data["fallback"] != ("none" if state == "bound" else FALLBACKS[role]):
            raise WireError("brain fallback does not match its role and state")
        if (role == "voice") != (state == "client_owned"):
            raise WireError("voice, and only voice, is client_owned")
        reason = data["degraded_reason"]
        if reason is not None:
            _one_of(reason, DEGRADED_REASONS, "brain degraded_reason")
        if state == "unavailable" and reason is None:
            raise WireError("an unavailable brain says why")
        agent_key = data["agent_key"]
        if agent_key is not None:
            _text(agent_key, "brain agent_key", 1, 200)
        if (state == "bound" and agent_key is None) or (state == "unbound" and agent_key is not None):
            raise WireError("brain agent_key does not match its state")
        if not isinstance(data["subscriptions"], list) or not isinstance(data["settings"], Mapping):
            raise WireError("brain subscriptions must be a list and settings an object")
        enabled = _flag(data["enabled"], "brain enabled")
        if role == "task" and not enabled:
            raise WireError("the task brain cannot be disabled")
        activity = data["last_activity"]
        return cls(role, data["maestro_brain_id"], agent_key, _text(data["agent_identity"], "agent_identity", 0, 200),
                   _text(data["display_name"], "display_name", 0, 200), enabled, state, reason, data["fallback"],
                   _one_of(data["source"], SOURCES, "brain source"),
                   tuple(BrainSubscription.from_payload(item) for item in data["subscriptions"]), dict(data["settings"]),
                   None if activity is None else BrainActivity.from_payload(activity))


@dataclass(frozen=True, slots=True)
class EligibleAgent:
    agent_key: str
    display_name: str
    enabled: bool


@dataclass(frozen=True, slots=True)
class BrainsSnapshot:
    """Réponse de `GET /api/maestro/brains` : les quatre rôles une fois chacun, dans l'ordre du fil."""

    brains: tuple[BrainBinding, ...]
    eligible_agents: tuple[EligibleAgent, ...]

    def by_graph_id(self, brain_id: str) -> BrainBinding:
        """Le rôle d'un nœud du graphe de Maestro (`voice`, `luna`, `core`, `tool_brain`)."""
        return next(item for item in self.brains if item.maestro_brain_id == brain_id)

    @classmethod
    def from_payload(cls, payload: object) -> BrainsSnapshot:
        data = _closed(payload, "brains response", {"ok", "brains", "eligible_agents"})
        if data["ok"] is not True or not isinstance(data["brains"], list) or not isinstance(data["eligible_agents"], list):
            raise WireError("brains response must be ok with two lists")
        brains = tuple(BrainBinding.from_payload(item) for item in data["brains"])
        if tuple(item.role for item in brains) != BRAIN_ROLES:
            raise WireError("brains response must list voice, speech, task, ui once each, in order")
        agents = []
        for item in data["eligible_agents"]:
            entry = _closed(item, "eligible agent", {"agent_key", "display_name", "enabled"})
            agents.append(EligibleAgent(_text(entry["agent_key"], "agent_key", 1, 200),
                                        _text(entry["display_name"], "display_name", 0, 200),
                                        _flag(entry["enabled"], "enabled")))
        return cls(brains, tuple(agents))


# ---------------------------------------------------------------------- publication de Speech


@dataclass(frozen=True, slots=True)
class SourceRef:
    kind: str
    ref: str
    observed_at: str | None = None


_PUBLICATION_OPTIONAL = {"fallback"}
_PUBLICATION_FIELDS = {"mode", "candidate_id", "subject", "facts", "source_refs", "currentness", "importance",
                       "urgency", "confidence", "open_loop", "already_known_by_user", "expires_at", "supersedes",
                       "verbatim"}


@dataclass(frozen=True, slots=True)
class SpeechPublication:
    """Ce que Speech publie pour Voice. `facts` est un briefing sémantique, jamais un texte à lire ; seul `verbatim`
    (avec `speak`) impose un texte exact : celui de l'annonce (`text`). `supersedes` retire des candidats obsolètes."""

    mode: str
    candidate_id: str
    subject: str
    facts: tuple[str, ...]
    source_refs: tuple[SourceRef, ...]
    as_of: str
    freshness: str
    importance: float
    urgency: float
    confidence: float
    open_loop: bool
    already_known_by_user: bool | None
    expires_at: str | None
    supersedes: tuple[str, ...]
    verbatim: bool
    text: str | None
    fallback: str | None = None

    @classmethod
    def from_payload(cls, payload: object, *, content: str) -> SpeechPublication:
        data = _closed(payload, "publication", _PUBLICATION_FIELDS, _PUBLICATION_OPTIONAL)
        mode = _one_of(data["mode"], PUBLICATION_MODES, "publication mode")  # `ignore` ne passe jamais le fil
        if not _CANDIDATE_ID.fullmatch(str(data["candidate_id"])):
            raise WireError("publication candidate_id is malformed")
        facts = data["facts"]
        if not isinstance(facts, list) or not 1 <= len(facts) <= 12:
            raise WireError("publication facts must hold 1 to 12 facts")
        refs = data["source_refs"]
        if not isinstance(refs, list) or len(refs) > 16:
            raise WireError("publication source_refs must be a list of at most 16")
        sources = []
        for item in refs:
            ref = _closed(item, "source ref", {"kind", "ref"}, {"observed_at"})
            if not (isinstance(ref["kind"], str) and re.fullmatch(r"[a-z][a-z0-9_.-]{0,63}", ref["kind"])):
                raise WireError("source ref kind must be a code")
            if ref.get("observed_at") is not None:
                parse_instant(ref["observed_at"], "source ref observed_at")
            sources.append(SourceRef(ref["kind"], _text(ref["ref"], "source ref", 1, 256), ref.get("observed_at")))
        currentness = _closed(data["currentness"], "currentness", {"as_of", "freshness"})
        as_of = parse_instant(currentness["as_of"], "currentness as_of")
        expires = data["expires_at"]
        if expires is not None and parse_instant(expires, "publication expires_at") <= as_of:
            raise WireError("publication expires_at must be after currentness as_of")
        known = data["already_known_by_user"]
        if known is not None:
            _flag(known, "already_known_by_user")
        supersedes = data["supersedes"]
        if (not isinstance(supersedes, list) or len(supersedes) > 8
                or any(not _CANDIDATE_ID.fullmatch(str(item)) or item == data["candidate_id"] for item in supersedes)):
            raise WireError("publication supersedes must name at most 8 other candidates")
        verbatim = _flag(data["verbatim"], "verbatim")
        if verbatim and mode != "speak":
            raise WireError("verbatim is only valid with speak")
        fallback = data.get("fallback")
        freshness = _one_of(currentness["freshness"], FRESHNESS, "currentness freshness")
        if fallback is not None:
            _one_of(fallback, FALLBACK_MARKERS, "publication fallback")
            if mode != "speak" or verbatim or freshness != "reported":
                raise WireError("a deadline fallback is a speak briefing, never verbatim, freshness reported")
            if not str(data["candidate_id"]).startswith(FALLBACK_ID_PREFIX):
                raise WireError(f"a fallback candidate_id starts with {FALLBACK_ID_PREFIX!r}")
        return cls(mode, data["candidate_id"], _text(data["subject"], "subject", 1, 200),
                   tuple(_text(fact, "fact", 1, 500) for fact in facts), tuple(sources), currentness["as_of"],
                   freshness,
                   _unit(data["importance"], "importance"), _unit(data["urgency"], "urgency"),
                   _unit(data["confidence"], "confidence"), _flag(data["open_loop"], "open_loop"), known, expires,
                   tuple(supersedes), verbatim, content if verbatim else None, fallback)


@dataclass(frozen=True, slots=True)
class SpeechAnnouncement:
    """Une annonce du long-poll de genre `speech_publication` (les annonces `delegated_mission_report` restent des
    `symphonia_assistant.Announcement`, inchangées)."""

    announcement_id: str
    content: str
    created_at: str
    publication: SpeechPublication
    turn_id: str | None = None
    agent_run_id: str | None = None

    @classmethod
    def from_payload(cls, payload: object) -> SpeechAnnouncement:
        data = _closed(payload, "speech announcement", {"announcement_id", "kind", "content", "created_at",
                                                        "publication"}, {"turn_id", "agent_run_id"})
        if data["kind"] != SPEECH_ANNOUNCEMENT_KIND:
            raise WireError("a speech announcement has kind speech_publication")
        if not _ANNOUNCEMENT_ID.fullmatch(str(data["announcement_id"])):
            raise WireError("announcement_id is malformed")
        content = _text(data["content"], "announcement content", 1, 4000)
        parse_instant(data["created_at"], "announcement created_at")
        return cls(data["announcement_id"], content, data["created_at"],
                   SpeechPublication.from_payload(data["publication"], content=content),
                   None if data.get("turn_id") is None else _text(data["turn_id"], "turn_id", 1, 128),
                   None if data.get("agent_run_id") is None else _text(data["agent_run_id"], "agent_run_id", 1, 160))


def is_speech_announcement(payload: object) -> bool:
    """Vrai pour une annonce qui porte une publication de Speech (à lire avec `SpeechAnnouncement`)."""
    return isinstance(payload, Mapping) and payload.get("kind") == SPEECH_ANNOUNCEMENT_KIND


# ---------------------------------------------------------------------- « Speech pour tout » (contrat § 13)

_QUERY_ID = re.compile(r"sq_[0-9a-f]{32}")
#: `ignored` (maestro-fluid-conversation S10/S12, G3) : le PA a reçu le tour de parole et n'avait rien à faire dans Symphonia.
TASK_STATUSES = frozenset({"completed", "needs_user", "failed", "progress", "ignored"})
TASK_TRIGGERS = frozenset({"delegated_mission_wake", "direct_turn"})  # `speech_query` n'émet JAMAIS de compte rendu
QUERY_TURN_TRIGGER = "speech_query"
VOICE_DELIVERIES = frozenset({"speech_brain", "legacy_announcement", "none"})
FORBIDDEN_REPORT_FIELDS = frozenset({"speak", "text", "verbatim", "say", "publication", "script", "utterance"})
ANSWER_CODES = {"pending": frozenset({"task_query_pending"}),
                "refused": frozenset({"task_query_depth", "task_query_budget", "task_query_not_found"})}
GRAPH_EDGE_KINDS = {"delegation": ("voice", "task"), "observations": ("voice", "speech"), "reports": ("task", "speech"),
                    "queries": ("speech", "task"), "briefing": ("speech", "voice"), "ui_requests": ("task", "ui"),
                    "legacy_speech": ("task", "voice")}
#: S12 (G3) : plus d'arête `direct_answer` (le PA ne parle jamais à la voix), retirée du contrat partagé avec Symphonia.
SPEECH_BOUND_EDGES = frozenset({"observations", "reports", "queries", "briefing"})
SPEECH_UNBOUND_EDGES = frozenset({"legacy_speech"})


def _count(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise WireError(f"{name} must be a non-negative integer")
    return value


@dataclass(frozen=True, slots=True)
class TaskReport:
    """`assistant.task.reported.v1` : l'état que Task rend à Speech (jamais une parole). Lu ici pour valider le contrat ;
    Maestro ne consomme pas ces comptes rendus (Speech seul les lit)."""

    status: str
    trigger: str
    voice_delivery: str
    turn_id: str
    root_id: str
    request_turn_id: str
    request_label: str
    progress_seq: int
    result_chars: int

    @classmethod
    def from_payload(cls, payload: object) -> TaskReport:
        if isinstance(payload, Mapping):
            for name in sorted(FORBIDDEN_REPORT_FIELDS & set(payload)):
                raise WireError(f"{name}: no field of a task report obliges anyone to say something")
        data = _closed(payload, "task report",
                       {"schema", "audience", "status", "trigger", "voice_delivery", "turn_id", "agent_run_id",
                        "conversation_id", "agent_key", "summary", "missions", "source_refs"},
                       {"root_id", "maestro_session_id", "result_excerpt", "result_chars", "error_code", "error_class",
                        "request", "progress_seq"})
        if data["schema"] != 1:
            raise WireError("task report schema must be 1")
        if data["trigger"] == QUERY_TURN_TRIGGER:
            raise WireError("trigger: a speech query turn never emits a task report")
        status = _one_of(data["status"], TASK_STATUSES, "task report status")
        trigger = _one_of(data["trigger"], TASK_TRIGGERS, "task report trigger")
        delivery = _one_of(data["voice_delivery"], VOICE_DELIVERIES, "task report voice_delivery")
        audience = _closed(data["audience"], "audience", {"user_id", "organization_id"})
        _text(audience["user_id"], "audience user_id", 1, 256)
        _text(audience["organization_id"], "audience organization_id", 0, 256)
        for name, high in (("turn_id", 128), ("agent_run_id", 160), ("conversation_id", 128), ("agent_key", 200)):
            _text(data[name], name, 1, high)
        summary = _closed(data["summary"], "summary", {"missions_total", "missions_completed", "missions_failed",
                                                      "missions_cancelled", "missions_live", "approvals_pending",
                                                      "questions_open"})
        counts = {name: _count(value, f"summary {name}") for name, value in summary.items()}
        missions = data["missions"]
        if not isinstance(missions, list) or len(missions) > 20 or counts["missions_total"] < len(missions):
            raise WireError("missions are bounded and missions_total states the real count")
        derived = dict.fromkeys(("missions_completed", "missions_failed", "missions_cancelled", "missions_live"), 0)
        for item in missions:
            entry = _closed(item, "mission", {"mission_id", "state"}, {"error_code"})
            key = {"completed": "missions_completed", "failed": "missions_failed", "interrupted": "missions_failed",
                   "cancelled": "missions_cancelled"}.get(_text(entry["state"], "mission state", 1, 64), "missions_live")
            _text(entry["mission_id"], "mission_id", 1, 128)
            derived[key] += 1
        if any(counts[name] != value for name, value in derived.items()):
            raise WireError("summary does not match the missions")
        refs = data["source_refs"]
        if not isinstance(refs, list) or len(refs) > 16:
            raise WireError("source_refs must be a list of at most 16")
        for ref in refs:
            entry = _closed(ref, "source ref", {"kind", "ref"}, {"observed_at"})
            _text(entry["ref"], "source ref", 1, 256)
        failed = status == "failed"
        if failed != ("error_code" in data) or failed != ("error_class" in data):
            raise WireError("error_code and error_class <-> failed")
        waiting = counts["approvals_pending"] + counts["questions_open"] > 0
        if (status == "needs_user") != waiting and status in ("needs_user", "completed", "progress"):
            raise WireError("needs_user names what waits on the person, and only it")
        if failed and delivery == "legacy_announcement":
            raise WireError("a failed turn is never voiced as prose")
        excerpt = data.get("result_excerpt", "")
        chars = data.get("result_chars", 0)
        _text(excerpt, "result_excerpt", 0, 1500)
        if ("result_chars" in data) != ("result_excerpt" in data) or _count(chars, "result_chars") < len(excerpt):
            raise WireError("result_excerpt is bounded and result_chars states the real size")
        seq = data.get("progress_seq", 0)
        if (status == "progress") != bool(seq) or not (isinstance(seq, int) and not isinstance(seq, bool)
                                                       and 0 <= seq <= 999):
            raise WireError("progress_seq 1..999 <-> progress")
        if status == "progress" and (excerpt or delivery == "legacy_announcement"):
            raise WireError("a progress report is never a result, never voiced as prose")
        if trigger == "delegated_mission_wake" and not data.get("root_id"):
            raise WireError("a delegated mission wake names its root")
        request = data.get("request")
        request_turn, label = "", ""
        if request is not None:
            entry = _closed(request, "request", {"turn_id", "label"})
            request_turn, label = _text(entry["turn_id"], "request turn_id", 1, 128), _text(entry["label"], "request label", 1, 200)
        return cls(status, trigger, delivery, data["turn_id"], data.get("root_id", ""), request_turn, label, seq, chars)


@dataclass(frozen=True, slots=True)
class SpeechQuery:
    """Speech -> Task : `{query_id, question, ref?, deadline_ms}` (contrat § 13.3)."""

    query_id: str
    question: str
    deadline_ms: int
    ref_kind: str = ""
    ref: str = ""

    @classmethod
    def from_payload(cls, payload: object) -> SpeechQuery:
        data = _closed(payload, "query", {"query_id", "question", "deadline_ms"}, {"ref"})
        query_id = _query_id(data["query_id"])
        deadline = data["deadline_ms"]
        if isinstance(deadline, bool) or not isinstance(deadline, int) or not 500 <= deadline <= 30_000:
            raise WireError("deadline_ms must be an integer 500..30000")
        kind, ref = "", ""
        if "ref" in data:
            entry = _closed(data["ref"], "query ref", {"kind", "ref"}, {"observed_at"})
            if not (isinstance(entry["kind"], str) and re.fullmatch(r"[a-z][a-z0-9_.-]{0,63}", entry["kind"])):
                raise WireError("query ref kind must be a code")
            if entry.get("observed_at") is not None:
                parse_instant(entry["observed_at"], "query ref observed_at")
            kind, ref = entry["kind"], _text(entry["ref"], "query ref", 1, 256)
        return cls(query_id, _text(data["question"], "question", 1, 500), deadline, kind, ref)


def _query_id(value: object) -> str:
    if not isinstance(value, str) or not _QUERY_ID.fullmatch(value):
        raise WireError("query_id must be sq_ + 32 hex")
    return value


def _bounded_answer(answer: object, chars: object) -> None:
    _text(answer, "answer", 1, 1500)
    if isinstance(chars, bool) or not isinstance(chars, int) or chars < len(str(answer)):
        raise WireError("answer_chars states the real size of the answer")


@dataclass(frozen=True, slots=True)
class SpeechQueryAnswer:
    """La réponse synchrone de Task : `answered`, `pending` (`task_query_pending`) ou `refused` (profondeur, budget,
    introuvable)."""

    query_id: str
    status: str
    answer: str = ""
    code: str = ""

    @classmethod
    def from_payload(cls, payload: object) -> SpeechQueryAnswer:
        data = _closed(payload, "query answer", {"query_id", "status"}, {"answer", "answer_chars", "code"})
        query_id = _query_id(data["query_id"])
        status = _one_of(data["status"], ("answered", "pending", "refused"), "query answer status")
        if status == "answered":
            if "code" in data or not {"answer", "answer_chars"} <= set(data):
                raise WireError("an answered query carries answer and answer_chars, and no code")
            _bounded_answer(data["answer"], data["answer_chars"])
            return cls(query_id, status, data["answer"])
        if "answer" in data or "answer_chars" in data:
            raise WireError(f"answer: a {status} query has no answer")
        return cls(query_id, status, "", _one_of(data.get("code"), ANSWER_CODES[status], f"{status} query code"))


@dataclass(frozen=True, slots=True)
class TaskAnswered:
    """`assistant.task.answered.v1` : la réponse TARDIVE de Task à Speech (état pour Speech, jamais parole pour Voice)."""

    query_id: str
    status: str
    query_turn_id: str
    agent_run_id: str
    answer: str = ""
    error_code: str = ""

    @classmethod
    def from_payload(cls, payload: object) -> TaskAnswered:
        data = _closed(payload, "task answered", {"schema", "audience", "query_id", "status", "query_turn_id",
                                                  "agent_run_id"},
                       {"answer", "answer_chars", "error_code", "error_class"})
        if data["schema"] != 1:
            raise WireError("task answered schema must be 1")
        audience = _closed(data["audience"], "audience", {"user_id", "organization_id"})
        _text(audience["user_id"], "audience user_id", 1, 256)
        _text(audience["organization_id"], "audience organization_id", 0, 256)
        status = _one_of(data["status"], ("answered", "failed"), "task answered status")
        carried = {"answer", "answer_chars"} if status == "answered" else {"error_code", "error_class"}
        if set(data) & {"answer", "answer_chars", "error_code", "error_class"} != carried:
            raise WireError(f"a {status} answer carries exactly {sorted(carried)}")
        if status == "answered":
            _bounded_answer(data["answer"], data["answer_chars"])
        else:
            for name in ("error_code", "error_class"):
                if not (isinstance(data[name], str) and _CODE.fullmatch(data[name])):
                    raise WireError(f"{name} must be a code")
        return cls(_query_id(data["query_id"]), status, _text(data["query_turn_id"], "query_turn_id", 1, 128),
                   _text(data["agent_run_id"], "agent_run_id", 1, 160), data.get("answer", ""),
                   data.get("error_code", ""))


def emits_task_report(trigger: str) -> bool:
    """« Un tour d'interrogation n'émet jamais `assistant.task.reported.v1` » (contrat § 13.3)."""
    if trigger == QUERY_TURN_TRIGGER:
        return False
    _one_of(trigger, TASK_TRIGGERS, "turn trigger")
    return True


def parse_speech_settings(settings: object) -> dict[str, int | str]:
    """Réglages de Speech (contrat § 3.3) : clés fermées, entiers bornés (et `run_model` / `run_reasoning`, textes non vides) ;
    les défauts complètent."""
    data = {} if settings is None else settings
    if not isinstance(data, Mapping):
        raise WireError("settings must be an object")
    unknown = set(data) - set(SPEECH_SETTING_DEFAULTS)
    if unknown:
        raise WireError(f"undeclared Speech settings {sorted(map(str, unknown))}")
    out = dict(SPEECH_SETTING_DEFAULTS)
    for key, value in data.items():
        if key in SPEECH_TEXT_SETTINGS:
            if not isinstance(value, str) or not value.strip() or len(value) > 80:
                raise WireError(f"{key} must be a non-empty text of at most 80 characters")
            out[key] = value
            continue
        low, high = SPEECH_SETTING_RANGES[key]
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise WireError(f"{key} must be an integer {low}..{high}")
        out[key] = value
    return out


def validate_graph_state(payload: object) -> dict[str, Any]:
    """Un état du graphe : les quatre nœuds, les arêtes de l'état. Speech lié : AUCUNE arête Task -> Voice ; non lié :
    l'arête Task -> Voice existe, seule marquée `fallback` (repli L7), jamais comme lien normal."""
    data = _closed(payload, "graph state", {"speech_state", "nodes", "edges"})
    speech_state = _one_of(data["speech_state"], BRAIN_STATES, "graph speech_state")
    if not isinstance(data["nodes"], list) or not isinstance(data["edges"], list):
        raise WireError("graph nodes and edges are lists")
    nodes = [_closed(item, "node", {"role", "state"}) for item in data["nodes"]]
    if tuple(item["role"] for item in nodes) != BRAIN_ROLES:
        raise WireError(f"nodes must list {list(BRAIN_ROLES)} once each, in order")
    for item in nodes:
        _one_of(item["state"], BRAIN_STATES, "node state")
    if nodes[1]["state"] != speech_state:
        raise WireError("speech_state does not match the Speech node")
    kinds: list[str] = []
    for item in data["edges"]:
        edge = _closed(item, "edge", {"kind", "from", "to", "fallback"})
        if edge["kind"] not in GRAPH_EDGE_KINDS:
            raise WireError(f"edge kind must be one of {sorted(GRAPH_EDGE_KINDS)}")
        if (edge["from"], edge["to"]) != GRAPH_EDGE_KINDS[edge["kind"]]:
            raise WireError(f"{edge['kind']} runs {' -> '.join(GRAPH_EDGE_KINDS[edge['kind']])}")
        if _flag(edge["fallback"], "edge fallback") != (edge["kind"] in SPEECH_UNBOUND_EDGES):
            raise WireError("fallback is true on the fallback edge, and only on it")
        kinds.append(edge["kind"])
    present = set(kinds)
    if len(present) != len(kinds):
        raise WireError("an edge kind appears once")
    if speech_state == "bound":
        if present & SPEECH_UNBOUND_EDGES or not SPEECH_BOUND_EDGES <= present:
            raise WireError("a bound Speech has its five edges (direct answer included) and NO fallback Task -> Voice edge")
    elif present & SPEECH_BOUND_EDGES or not SPEECH_UNBOUND_EDGES <= present:
        raise WireError("a Speech that is not bound has no Speech edge and shows the Task -> Voice fallback edge")
    return dict(data)


# ---------------------------------------------------------------------- observation de la voix


@dataclass(frozen=True, slots=True)
class VoiceObservation:
    """Ce que Voice a réellement dit (`voice_output`) ou entendu (`user_heard`). Envoyé par Maestro, jamais comme tour."""

    observation_id: str
    maestro_session_id: str
    kind: str
    text: str
    text_basis: str
    started_at: str
    interrupted: bool = False
    played_ms: int | None = None
    turn_id: str | None = None
    announcement_id: str | None = None
    candidate_id: str | None = None

    def __post_init__(self) -> None:
        if not _OBSERVATION_ID.fullmatch(str(self.observation_id)):
            raise WireError("observation_id must be vobs_ + 32 hex")
        if not _SESSION_ID.fullmatch(str(self.maestro_session_id)):
            raise WireError("maestro_session_id is malformed")
        _one_of(self.kind, ("voice_output", "user_heard"), "observation kind")
        _one_of(self.text_basis, ("confirmed", "estimated"), "observation text_basis")
        _text(self.text, "observation text", 0, MAX_OBSERVATION_TEXT_CHARS)
        parse_instant(self.started_at, "observation started_at")
        _flag(self.interrupted, "interrupted")
        if self.kind == "voice_output":
            if isinstance(self.played_ms, bool) or not isinstance(self.played_ms, int) or self.played_ms < 0:
                raise WireError("a voice_output says how many milliseconds were played")
        elif (self.played_ms is not None or self.interrupted or self.announcement_id is not None
              or self.candidate_id is not None or not self.text):
            raise WireError("a user_heard observation carries text only, no playback facts")
        if self.turn_id is not None:
            _text(self.turn_id, "turn_id", 1, 128)
        if self.announcement_id is not None and not _ANNOUNCEMENT_ID.fullmatch(self.announcement_id):
            raise WireError("announcement_id is malformed")
        if self.candidate_id is not None and not _CANDIDATE_ID.fullmatch(self.candidate_id):
            raise WireError("candidate_id is malformed")

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"observation_id": self.observation_id,
                                   "maestro_session_id": self.maestro_session_id, "kind": self.kind,
                                   "text": self.text, "text_basis": self.text_basis, "started_at": self.started_at,
                                   "interrupted": self.interrupted}
        for name in ("played_ms", "turn_id", "announcement_id", "candidate_id"):
            if getattr(self, name) is not None:
                payload[name] = getattr(self, name)
        return payload

    @classmethod
    def from_payload(cls, payload: object) -> VoiceObservation:
        data = _closed(payload, "observation",
                       {"observation_id", "maestro_session_id", "kind", "text", "text_basis", "started_at",
                        "interrupted"}, {"played_ms", "turn_id", "announcement_id", "candidate_id"})
        return cls(data["observation_id"], data["maestro_session_id"], data["kind"], data["text"], data["text_basis"],
                   data["started_at"], data["interrupted"], data.get("played_ms"), data.get("turn_id"),
                   data.get("announcement_id"), data.get("candidate_id"))


def observations_request(observations: tuple[VoiceObservation, ...]) -> dict[str, Any]:
    """Le corps de `POST /api/maestro/sessions/<id>/observations` (route bâtie par la Slice 02) : 1 à 32 observations."""
    if not 1 <= len(observations) <= 32 or len({item.observation_id for item in observations}) != len(observations):
        raise WireError("an observations request holds 1 to 32 distinct observations")
    return {"observations": [item.to_payload() for item in observations]}


__all__ = [
    "ACTIVITY_MARKS", "BRAINS_PATH", "BRAIN_ROLES", "DEGRADED_REASONS", "FALLBACK_ID_PREFIX", "FALLBACK_MARKERS",
    "GRAPH_EDGE_KINDS", "LATENCY_MARKS", "MAESTRO_GRAPH_IDS", "MARK_OWNERS", "READINESS_REASONS", "ROLE_SETTING_KEYS",
    "SPEECH_ANNOUNCEMENT_KIND", "SPEECH_DEADLINE", "SPEECH_SETTING_DEFAULTS", "SPEECH_TEXT_SETTINGS", "BrainActivity", "BrainBinding",
    "BrainSubscription", "BrainsSnapshot", "EligibleAgent", "SourceRef", "SpeechAnnouncement", "SpeechPublication",
    "SpeechQuery", "SpeechQueryAnswer", "TaskAnswered", "TaskReport", "VoiceObservation", "emits_task_report",
    "is_speech_announcement", "observations_request", "parse_speech_settings", "validate_graph_state",
    "validate_marks",
]
