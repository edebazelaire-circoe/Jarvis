"""Capacités d'interface de Maestro : les mains de l'UI Brain de Symphonia sur l'écran de Maestro.

Tâche `maestro-brains-v1`, Slice 05 (décision Humain H4). Contrat : Symphonia `docs/concepts/maestro-brains.md` § 12 et
`docs/concepts/maestro-interface.md` § 8.7 (source de vérité) ; face Jarvis : `docs/maestro-brains.md` § UI Brain et
`docs/tool-brain-contracts.md` § 20 (correspondance Tool Brain -> capacités).

L'UI Brain est un agent COMPLET de Symphonia (celui que la personne lie au rôle `maestro_ui`). Il voit et agit sur
l'écran de Maestro par sept capacités, remises comme actions Maestro sur le long-poll existant. Ce module en est
l'exécuteur, construit sur les pièces du Tool Brain, sans second chemin :

| Capacité | Pièce du Tool Brain |
| --- | --- |
| `ui_perceive` | `tool_brain_perception.build_perception` sur `read_ui_state` (`StateRef` = `state`) |
| `ui_inspect` | `INSPECTION_READS` : `get_information_on`, `list_related`, `get_available_actions` (projeté en capacités) |
| `ui_prefabs` | `PrefabService.search` de Core (la lecture de `prefab_search`) |
| `ui_present` | NOUVEAUX plans sur `run_scene_plan` (`upsert_object` fenêtre / prefab, artefact `upsert_object` ou `attach_artifact`), `SurfaceAdapter("surface_open")` ; `replaces_id` MASQUE, n'archive jamais |
| `ui_arrange` | `SceneUpdateManyAdapter`, `ScenePinAdapter`, `SceneUpdateObjectAdapter`, plan `raise` (`patch_selection`) |
| `ui_focus` | `browser_surface.plan_bring_forward` / `plan_focus`, `BoardSwitchAdapter`, signal `attach_signal` |
| `ui_surface` | `SurfaceAdapter` : `surface_open` (en place), `surface_scroll`, `surface_history`, `surface_zoom` |

Chaque mutateur, dans cet ordre, comme l'étape 4 de l'exécuteur du Tool Brain :

1. arguments fermés (Symphonia a déjà validé le schéma ; Maestro se défend quand même) ;
2. état faisant autorité relu MAINTENANT (`read_ui_state`) ; scène non servie -> `unavailable` `scene_unavailable` ;
3. `observed` contre cet état : autre scène / époque -> `stale_scene_epoch`, autre Board actif -> `stale_active_board`
   (une révision plus ancienne n'est pas un refus : les ids stables restent valides) ;
4. `validate_call` de l'outil propriétaire : un id qui n'est pas une valeur légale de l'état frais est refusé avec le
   code du propriétaire (`unknown_object`, `object_archived`, `unknown_surface`, `unsafe_url`, `board_archived`...) ;
5. écriture par l'adaptateur (`SceneService.apply_if`, acteur `brain` ; `BoardService.switch(origin="brain")`), dont le
   refus est rendu tel quel (`error` + code) et la panne d'infrastructure `unavailable`.

Un refus est un `ActionResult` `error` (ou `unavailable` pour `scene_unavailable` / `ui_form_unsupported`), jamais un
succès inventé ; un défaut de Jarvis est `error` `local_capability_failed`, journalisé avec son type. Le décideur Claude
CLI local du Tool Brain n'est sur AUCUN de ces chemins (il reste sous son mode historique `off|shadow|active`).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import uuid
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

from jarvis.domain.browser_surface import find_surface, plan_bring_forward
from jarvis.domain.scene import (
    MAX_PAYLOAD_SUMMARY_CHARS, RelationKind, Representation, SceneActor, SceneCommand, SceneGeometry, SceneObjectFields,
    SceneObjectKind, SceneOp, ScenePayload, ScenePayloadItem, ScenePrefabRef, SceneSnapshot, Visibility,
)
from jarvis.domain.scene_batch import SelectionChanges
from jarvis.domain.scene_selection import SceneSelection
from jarvis.domain.symphonia_assistant import (
    UI_CAPABILITIES, ActionError, ActionRequest, ActionResult, ActionStatus, CapabilityDescriptor, WireError,
)
from jarvis.runtime.tool_brain_adapters import (
    ScenePinAdapter, SceneUpdateManyAdapter, SceneUpdateObjectAdapter, SurfaceAdapter,
)
from jarvis.runtime.tool_brain_choices import (
    SCENE_UNAVAILABLE, STALE_ACTIVE_BOARD, STALE_SCENE_EPOCH, StateRef, UiState, read_ui_state, validate_call,
)
from jarvis.runtime.tool_brain_executor import (
    APPLIED, SCHEDULED_BY_OWNER, UNAVAILABLE, UNCHANGED, AdapterOutcome, BoardSwitchAdapter, ExecContext,
    ScenePlanner, core_board_switcher, run_scene_plan,
)
from jarvis.runtime.tool_brain_perception import (
    MAX_PERCEPTION_BYTES, build_perception, get_available_actions, get_information_on, list_related,
)

DISPLAY, SURFACE, WORKSPACE = "jarvis-display", "jarvis-surface", "jarvis-workspace"

# Codes propres à ce module (les autres sont ceux des propriétaires du Tool Brain).
UI_FORM_UNSUPPORTED = "ui_form_unsupported"
INVALID_ARGUMENTS = "invalid_arguments"
STATE_UNREADABLE = "state_unreadable"
PATH_NOT_FOUND = "path_not_found"
PATH_KIND_MISMATCH = "path_kind_mismatch"
PERCEPTION_BUDGET_TOO_SMALL = "perception_budget_too_small"
REPLACED_NOT_HIDDEN = "replaced_not_hidden"
CODE_FAILED = "local_capability_failed"
CODE_RESULT_TOO_LARGE = "result_too_large"
#: `ui_prefabs` : taille JSON au-delà de laquelle l'échantillon `sample_data` d'un prefab n'est pas joint (les clés restent).
PREFAB_SAMPLE_MAX_CHARS = 1200

#: Phrases dites au modèle de l'UI Brain pour les refus attendus (le code reste la vérité ; le détail du propriétaire suit).
_MESSAGES = {
    STALE_SCENE_EPOCH: "La scène a changé depuis ta perception : perçois à nouveau.",
    STALE_ACTIVE_BOARD: "Le Board actif a changé depuis ta perception : perçois à nouveau.",
    "unknown_object": "Cet objet n'existe pas à l'écran.",
    "object_archived": "Cet objet a été retiré de l'écran.",
    "unknown_surface": "Cette surface web n'est pas ouverte.",
    "unsafe_url": "Adresse refusée (http/https publique uniquement).",
    SCENE_UNAVAILABLE: "L'écran de Maestro n'est pas disponible.",
    UI_FORM_UNSUPPORTED: "Cette forme n'est pas disponible.",
    "selection_too_broad": "Ce changement masquerait la moitié ou plus de l'écran : refusé.",
}

#: Formes de `ui_present` -> famille d'écriture.
WINDOW_FORMS = ("text", "chart", "table", "prefab")
ARTIFACT_FORMS = ("image", "file", "folder")
#: Écart (unités de scène) entre un objet et ce qui est posé à côté de lui (`near_id`).
NEAR_GAP = 24.0


# ================================================================================ descripteurs (contrat § 8.7)
# Copie Jarvis de `ui_brain.UI_CAPABILITY_SPECS` (Symphonia) : `tests/fixtures/maestro_brains/
# ui_capabilities_registration.json` en est la forme exacte, et `tests/unit/test_maestro_ui_capabilities.py` y compare
# ces descripteurs octet pour octet (JSON canonique). Ne rien changer ici sans changer le contrat des deux côtés.

_STR = {"type": "string", "minLength": 1, "maxLength": 128}
_OBSERVED = {
    "type": "object",
    "description": "The state reference ui_perceive returned (state). Maestro refuses a stale one before any change.",
    "properties": {"scene_id": {"type": ["string", "null"], "maxLength": 128},
                   "epoch": {"type": ["string", "null"], "maxLength": 128},
                   "revision": {"type": ["integer", "null"], "minimum": 0},
                   "active_board_id": {"type": ["string", "null"], "maxLength": 128}},
    "required": ["scene_id", "epoch", "revision", "active_board_id"],
    "additionalProperties": False,
}
_GEOMETRY = {"type": "object", "properties": {k: {"type": "number"} for k in ("x", "y", "w", "h")},
             "required": ["x", "y", "w", "h"], "additionalProperties": False}
_STATE_EXAMPLE = {"scene_id": "scene-main", "epoch": "e-7f3a", "revision": 42, "active_board_id": "default"}


def _schema(properties: Mapping[str, Any], required: tuple[str, ...]) -> dict[str, Any]:
    return {"type": "object", "properties": dict(properties), "required": list(required), "additionalProperties": False}


def _descriptor(name: str, title: str, description: str, input_schema: dict[str, Any], output_example: Any,
                timeout_seconds: int) -> CapabilityDescriptor:
    return CapabilityDescriptor(name, title, description, UI_CAPABILITIES[name], input_schema, output_example,
                                timeout_seconds)


UI_DESCRIPTORS: tuple[CapabilityDescriptor, ...] = (
    _descriptor(
        "ui_perceive", "Voir l'écran de Maestro",
        "Bounded snapshot of what Maestro shows now: state reference, active Board, visible scene objects with their "
        "stable ids, open browser surfaces. Call it first; every id you act on comes from it.",
        _schema({"focus_id": _STR,
                 "include": {"type": "array", "maxItems": 3,
                             "items": {"type": "string", "enum": ["scene", "board", "browser"]}},
                 "max_bytes": {"type": "integer", "minimum": 1024, "maximum": 8192}}, ()),
        {"schema": "tool_brain.perception/1", "state": _STATE_EXAMPLE,
         "board": {"active": "default", "items": [{"id": "default", "title": "Accueil"}]},
         "scene": {"counts": {"objects": 2},
                   "objects": [{"id": "brain-window-1a2b3c4d5e6f", "kind": "window", "label": "Météo",
                                "shape": "window"}]},
         "surfaces": {"status": "available", "total": 0, "items": []}, "truncated": False},
        10),
    _descriptor(
        "ui_inspect", "Examiner un élément de l'écran",
        "Targeted read of one id from ui_perceive: its details, what it is linked to, or the UI actions legal on it "
        "now.",
        _schema({"id": _STR, "view": {"type": "string", "enum": ["information", "related", "actions"]}},
                ("id", "view")),
        {"schema": "tool_brain.inspection/1", "ok": True, "id": "brain-window-1a2b3c4d5e6f", "kind": "window",
         "title": "Météo", "summary": "Prévisions de demain"},
        10),
    _descriptor(
        "ui_prefabs", "Formes de présentation disponibles",
        "Prefabs (window templates: chart, table, checklist, browser…) Maestro can present, with their data shape. "
        "Read before presenting a chart, a table or another prefab.",
        _schema({"query": {"type": "string", "maxLength": 80},
                 "limit": {"type": "integer", "minimum": 1, "maximum": 20}}, ()),
        {"items": [{"prefab_id": "jarvis.table", "version": 1, "title": "Table", "data_keys": ["columns", "rows"],
                    "sample_data": {"columns": [{"label": "Jour"}, {"label": "Rendez-vous"}],
                                    "rows": [["Lundi", "Dentiste"]]}}], "total": 1},
        10),
    _descriptor(
        "ui_present", "Présenter à l'écran",
        "Put something new on Maestro's screen in the chosen form: a text card, a chart or table prefab, an image, a "
        "file or a folder (client-local path), or a browser surface (public http/https).",
        _schema({
            "observed": _OBSERVED,
            "form": {"type": "string", "enum": ["text", "chart", "table", "prefab", "image", "file", "folder",
                                                "browser"]},
            "title": {"type": "string", "minLength": 1, "maxLength": 120},
            "text": {"type": "string", "maxLength": 4000},
            "prefab": {"type": "object", "properties": {"prefab_id": {"type": "string", "maxLength": 96},
                                                        "version": {"type": "integer", "minimum": 1},
                                                        "data": {"type": "object"}},
                       "required": ["prefab_id"], "additionalProperties": False},
            "path": {"type": "string", "minLength": 1, "maxLength": 1024},
            "url": {"type": "string", "minLength": 8, "maxLength": 2048},
            "near_id": _STR,
            "geometry": _GEOMETRY,
            "replaces_id": _STR,
        }, ("observed", "form", "title")),
        {"outcome": "done", "object_id": "brain-window-9f8e7d6c5b4a", "surface_id": None,
         "state": {**_STATE_EXAMPLE, "revision": 43}},
        20),
    _descriptor(
        "ui_arrange", "Arranger l'écran",
        "Show, hide, move, resize, pin, fold or raise objects already on screen (ids from ui_perceive). Reversible; "
        "never deletes anything.",
        _schema({
            "observed": _OBSERVED,
            "object_ids": {"type": "array", "minItems": 1, "maxItems": 12, "items": _STR},
            "op": {"type": "string", "enum": ["show", "hide", "move", "resize", "pin", "unpin", "fold", "unfold",
                                              "raise"]},
            "geometry": _GEOMETRY,
            "near_id": _STR,
        }, ("observed", "object_ids", "op")),
        {"outcome": "done", "object_ids": ["brain-window-1a2b3c4d5e6f"], "state": {**_STATE_EXAMPLE, "revision": 43}},
        15),
    _descriptor(
        "ui_focus", "Attirer l'attention",
        "Bring one thing forward: focus a scene object or a browser surface, switch to a Board, or signal attention "
        "on an object (ids from ui_perceive).",
        _schema({
            "observed": _OBSERVED,
            "target_kind": {"type": "string", "enum": ["scene_object", "surface", "board"]},
            "target_id": _STR,
            "mode": {"type": "string", "enum": ["focus", "attention", "reveal"]},
        }, ("observed", "target_kind", "target_id", "mode")),
        {"outcome": "done", "target_id": "brain-window-1a2b3c4d5e6f", "state": {**_STATE_EXAMPLE, "revision": 43}},
        15),
    _descriptor(
        "ui_surface", "Naviguer dans une surface web",
        "Navigate an open browser surface (surface_id from ui_perceive): open another public address in it, scroll, "
        "go back or forward, zoom.",
        _schema({
            "observed": _OBSERVED,
            "surface_id": {"type": "string", "minLength": 5, "maxLength": 64},
            "action": {"type": "string", "enum": ["open", "scroll", "history", "zoom"]},
            "url": {"type": "string", "minLength": 8, "maxLength": 2048},
            "direction": {"type": "string", "enum": ["top", "bottom", "up", "down", "back", "forward", "in", "out",
                                                     "reset"]},
        }, ("observed", "surface_id", "action")),
        {"outcome": "done", "surface_id": "surf_0a1b2c3d4e5f", "state": {**_STATE_EXAMPLE, "revision": 43}},
        15),
)
assert tuple(d.name for d in UI_DESCRIPTORS) == tuple(UI_CAPABILITIES), "UI descriptors drifted from the closed table"

#: `get_available_actions` liste des outils du Tool Brain ; l'UI Brain n'agit que par capacités : outil -> (capacité, ops).
ACTION_PROJECTION: Mapping[str, tuple[str, tuple[str, ...]]] = {
    "scene_update_object": ("ui_arrange", ("show", "hide", "move", "resize", "fold", "unfold", "raise")),
    "scene_update_many": ("ui_arrange", ("show", "hide", "fold", "unfold", "raise")),
    "scene_pin": ("ui_arrange", ("pin", "unpin")),
    "scene_add_artifact": ("ui_present", ("near_id",)),
    "surface_focus": ("ui_focus", ("focus", "attention", "reveal")),
    "surface_open": ("ui_surface", ("open",)),
    "surface_scroll": ("ui_surface", ("scroll",)),
    "surface_history": ("ui_surface", ("history",)),
    "surface_zoom": ("ui_surface", ("zoom",)),
    "board_switch": ("ui_focus", ("focus", "reveal")),
}


# ================================================================================ refus typés


class UiRefusal(Exception):
    """Un refus attendu : `status` (`error` / `unavailable`), le code du propriétaire et une phrase bornée."""

    def __init__(self, status: ActionStatus, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}")
        self.status, self.code, self.detail = status, code, detail

    def result(self) -> ActionResult:
        base = _MESSAGES.get(self.code, f"Refusé par Maestro ({self.code}).")
        message = f"{base} {self.detail}".strip() if self.detail and self.detail not in base else base
        return ActionResult(self.status, error=ActionError(self.code, message[:600]))


def _invalid(detail: str) -> UiRefusal:
    return UiRefusal(ActionStatus.ERROR, INVALID_ARGUMENTS, f"Arguments refusés par Maestro : {detail}")


def _closed(arguments: Mapping[str, Any], allowed: set[str], required: set[str]) -> Mapping[str, Any]:
    if not isinstance(arguments, Mapping):
        raise _invalid("arguments must be an object")
    unknown = sorted(set(arguments) - allowed)
    if unknown:
        raise _invalid(f"unknown argument {unknown[0]!r}")
    missing = sorted(required - set(arguments))
    if missing:
        raise _invalid(f"missing argument {missing[0]!r}")
    return arguments


def _text_arg(arguments: Mapping[str, Any], name: str, *, high: int, required: bool = False) -> str | None:
    value = arguments.get(name)
    if value is None:
        if required:
            raise _invalid(f"{name} is required")
        return None
    if not isinstance(value, str) or (required and not value.strip()) or len(value) > high:
        raise _invalid(f"{name} must be a string of at most {high} characters")
    return value


def _one_of(arguments: Mapping[str, Any], name: str, allowed: tuple[str, ...]) -> str:
    value = arguments.get(name)
    if value not in allowed:
        raise _invalid(f"{name} must be one of {list(allowed)}")
    return str(value)


def parse_observed(raw: object) -> StateRef:
    """`observed` (contrat § 8.7) -> `StateRef` du Tool Brain. Objet fermé de quatre clés."""

    data = _closed(raw, {"scene_id", "epoch", "revision", "active_board_id"},
                   {"scene_id", "epoch", "revision", "active_board_id"}) if isinstance(raw, Mapping) else None
    if data is None:
        raise _invalid("observed must be the state object ui_perceive returned")
    for name in ("scene_id", "epoch", "active_board_id"):
        if data[name] is not None and not isinstance(data[name], str):
            raise _invalid(f"observed.{name} must be a string or null")
    revision = data["revision"]
    if revision is not None and (isinstance(revision, bool) or not isinstance(revision, int) or revision < 0):
        raise _invalid("observed.revision must be a non-negative integer or null")
    return StateRef(data["scene_id"], data["epoch"], revision, data["active_board_id"])


def _geometry_arg(raw: object) -> SceneGeometry | None:
    if raw is None:
        return None
    try:
        return SceneGeometry.from_payload(raw)
    except (TypeError, ValueError) as exc:
        raise _invalid(f"geometry: {exc}") from None


def _ids_arg(arguments: Mapping[str, Any]) -> list[str]:
    ids = arguments.get("object_ids")
    if not isinstance(ids, list) or not 1 <= len(ids) <= 12 or not all(isinstance(i, str) and i for i in ids):
        raise _invalid("object_ids must list 1 to 12 ids from ui_perceive")
    return list(dict.fromkeys(ids))


def _beside(snapshot: SceneSnapshot, near_id: str, size: SceneGeometry | None) -> SceneGeometry | None:
    """Une place à droite de `near_id` (même haut), à la taille `size` (sinon celle du voisin) ; `None` quand le voisin
    n'est pas placé (le résolveur de la scène place alors l'objet lui-même)."""

    near = snapshot.get_object(near_id)
    if near is None or near.geometry is None:
        return None
    w, h = (size.w, size.h) if size is not None else (near.geometry.w, near.geometry.h)
    return SceneGeometry(near.geometry.x + near.geometry.w + NEAR_GAP, near.geometry.y, w, h)


# ================================================================================ l'exécuteur


Emit = Callable[..., None]


class MaestroUiCapabilities:
    """Les sept capacités d'interface sur la scène, les Boards et les prefabs de CE Core.

    `scene` : `SceneService` (lecture `snapshot`/`epoch`, écriture `apply_if`). `boards` : `BoardService` (`list`,
    `active_board_id`, `switch`). `prefabs` : `PrefabService` (`search`, `get`) ou `None` (formes prefab indisponibles).
    `catalog` : fabrique asynchrone du catalogue MCP canonique (pour `get_available_actions`), `mcp_catalog` par défaut.
    """

    def __init__(self, scene: Any, boards: Any, prefabs: Any = None, *, emit: Emit,
                 catalog: Callable[[], Awaitable[Mapping[str, Any]]] | None = None,
                 new_id: Callable[[], str] | None = None) -> None:
        self._scene, self._boards, self._prefabs = scene, boards, prefabs
        self._emit = emit
        self._catalog = catalog
        self._new_id = new_id or (lambda: uuid.uuid4().hex[:12])
        self._handlers: dict[str, Callable[[Mapping[str, Any]], Awaitable[dict[str, Any]]]] = {
            "ui_perceive": self.perceive, "ui_inspect": self.inspect, "ui_prefabs": self.prefabs,
            "ui_present": self.present, "ui_arrange": self.arrange, "ui_focus": self.focus,
            "ui_surface": self.surface,
        }

    # -------------------------------------------------------------- manifeste et dispatch

    def manifest(self) -> tuple[CapabilityDescriptor, ...]:
        """Les sept descripteurs quand une scène est branchée ; aucun sinon (une capacité impossible n'est pas dite)."""

        return UI_DESCRIPTORS if self._scene is not None else ()

    def handles(self, capability: str) -> bool:
        return capability in self._handlers and self._scene is not None

    async def execute(self, action: ActionRequest) -> ActionResult:
        handler = self._handlers.get(action.capability)
        if handler is None or self._scene is None:
            return ActionResult(ActionStatus.UNAVAILABLE, error=ActionError(
                "maestro_capability_unknown", "Maestro ne propose pas cette capacité d'interface dans cette session."))
        try:
            result = await handler(action.arguments)
        except asyncio.CancelledError:
            raise
        except UiRefusal as refusal:
            self._emit("ui.refused", f"capacité d'interface refusée : {action.capability} ({refusal.code})",
                       level="warning" if refusal.status is ActionStatus.UNAVAILABLE else "info",
                       data={"action_id": action.action_id, "capability": action.capability, "code": refusal.code,
                             "status": refusal.status.value})
            return refusal.result()
        # argued: every expected refusal is a UiRefusal; anything else is a Jarvis defect, typed `error` and journaled
        except Exception as exc:  # noqa: BLE001
            self._emit("ui.failed", "capacité d'interface en échec : défaut de Jarvis", level="error",
                       data={"action_id": action.action_id, "capability": action.capability,
                             "exception_type": type(exc).__name__, "detail": str(exc)[:200]})
            return ActionResult(ActionStatus.ERROR, error=ActionError(
                CODE_FAILED, f"La capacité d'interface a échoué dans Maestro ({type(exc).__name__})."))
        try:
            answer = ActionResult(ActionStatus.OK, result)
        except WireError:
            return ActionResult(ActionStatus.ERROR, error=ActionError(
                CODE_RESULT_TOO_LARGE, "Le résultat dépasse la taille qu'une action Maestro peut rendre."))
        self._emit("ui.done", f"capacité d'interface servie : {action.capability}",
                   data={"action_id": action.action_id, "capability": action.capability,
                         "outcome": result.get("outcome"), "object_id": result.get("object_id"),
                         "target_id": result.get("target_id"), "surface_id": result.get("surface_id")})
        return answer

    # -------------------------------------------------------------- état

    async def _read(self) -> UiState:
        try:
            return await read_ui_state(self._scene, self._boards)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - capture: no authoritative state, no answer; typed and said
            raise UiRefusal(ActionStatus.ERROR, STATE_UNREADABLE,
                            f"état de l'écran illisible ({type(exc).__name__})") from exc

    async def _fresh(self, observed: StateRef, *, scene_needed: bool = True) -> UiState:
        """Étapes 2-3 : état frais, scène servie, `observed` du même monde (jamais corrigé, toujours refusé)."""

        state = await self._read()
        if scene_needed and state.scene is None:
            raise UiRefusal(ActionStatus.UNAVAILABLE, SCENE_UNAVAILABLE)
        now = state.ref()
        if state.scene is not None and (observed.scene_id != now.scene_id or observed.epoch != now.epoch):
            raise UiRefusal(ActionStatus.ERROR, STALE_SCENE_EPOCH)
        if observed.active_board_id != now.active_board_id:
            raise UiRefusal(ActionStatus.ERROR, STALE_ACTIVE_BOARD)
        return state

    @staticmethod
    def _validate(server: str, tool: str, arguments: Mapping[str, Any], state: UiState, observed: StateRef) -> None:
        """Étape 4 : `validate_call` du propriétaire contre l'état frais ; le premier refus, avec SON code."""

        verdict = validate_call(server, tool, arguments, state, observed=observed)
        if verdict.ok:
            return
        first = verdict.refusals[0]
        status = ActionStatus.UNAVAILABLE if first.code == SCENE_UNAVAILABLE else ActionStatus.ERROR
        raise UiRefusal(status, first.code, first.detail[:200])

    async def _state_after(self) -> dict[str, Any]:
        return (await self._read()).ref().to_dict()

    @staticmethod
    def _settled(outcome: AdapterOutcome) -> str:
        """Étape 5 : l'issue du propriétaire -> `done` / `unchanged` / `scheduled`, ou son refus tel quel."""

        if outcome.status == APPLIED:
            return "done"
        if outcome.status == UNCHANGED:
            return "unchanged"
        if outcome.status == SCHEDULED_BY_OWNER:
            return "scheduled"
        detail = str(outcome.detail.get("detail") or "")[:200]
        if outcome.status == UNAVAILABLE:
            raise UiRefusal(ActionStatus.UNAVAILABLE, outcome.code or SCENE_UNAVAILABLE, detail)
        raise UiRefusal(ActionStatus.ERROR, outcome.code or "refused", detail)

    async def _plan(self, observed: StateRef, plan: ScenePlanner) -> AdapterOutcome:
        return await run_scene_plan(self._scene, ExecContext(observed.scene_id), plan)

    # -------------------------------------------------------------- lectures

    async def perceive(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        args = _closed(arguments, {"focus_id", "include", "max_bytes"}, set())
        include = args.get("include")
        if include is not None and (not isinstance(include, list) or len(include) > 3
                                    or any(item not in ("scene", "board", "browser") for item in include)):
            raise _invalid("include lists scene, board and/or browser")
        max_bytes = args.get("max_bytes", MAX_PERCEPTION_BYTES)
        if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or not 1024 <= max_bytes <= MAX_PERCEPTION_BYTES:
            raise _invalid(f"max_bytes must be an integer 1024..{MAX_PERCEPTION_BYTES}")
        focus_id = _text_arg(args, "focus_id", high=128)
        state = await self._read()
        focus = get_information_on(state, focus_id) if focus_id else None
        if focus is not None and focus.get("ok") is False:
            code = str(focus.get("code") or "unknown_id")
            raise UiRefusal(ActionStatus.UNAVAILABLE if code == SCENE_UNAVAILABLE else ActionStatus.ERROR, code,
                            str(focus.get("detail") or "")[:200])
        budget = max_bytes - (len(_json(focus).encode("utf-8")) + 16 if focus is not None else 0)
        try:
            perception = build_perception(state, max_bytes=budget)
        except ValueError as exc:
            raise UiRefusal(ActionStatus.ERROR, PERCEPTION_BUDGET_TOO_SMALL, str(exc)[:200]) from None
        data = dict(perception.data)
        # `queue` / `speech` sont les coutures du Tool Brain LOCAL (sa file, sa parole) : rien sur ce chemin-ci.
        data.pop("queue", None)
        data.pop("speech", None)
        if include is not None:
            for wanted, key in (("scene", "scene"), ("board", "board"), ("browser", "surfaces")):
                if wanted not in include:
                    data.pop(key, None)
        if focus is not None:
            data["focus"] = focus
        return data

    async def inspect(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        args = _closed(arguments, {"id", "view"}, {"id", "view"})
        identifier = _text_arg(args, "id", high=128, required=True)
        view = _one_of(args, "view", ("information", "related", "actions"))
        state = await self._read()
        assert identifier is not None
        if view == "information":
            answer = get_information_on(state, identifier)
        elif view == "related":
            answer = list_related(state, identifier)
        else:
            answer = get_available_actions(await self._load_catalog(), state, identifier)
            if answer.get("ok"):
                answer = self._project_actions(answer)
        if answer.get("ok") is False:
            code = str(answer.get("code") or "unknown_id")
            status = ActionStatus.UNAVAILABLE if code == SCENE_UNAVAILABLE else ActionStatus.ERROR
            raise UiRefusal(status, code, str(answer.get("detail") or "")[:200])
        return answer

    async def _load_catalog(self) -> Mapping[str, Any]:
        if self._catalog is not None:
            return await self._catalog()
        from jarvis.runtime.mcp_catalog import cached_catalog

        return await cached_catalog()

    @staticmethod
    def _project_actions(answer: Mapping[str, Any]) -> dict[str, Any]:
        """Outils légaux maintenant (Tool Brain) -> les capacités et opérations qui les servent ; le reste est tu."""

        merged: dict[str, list[str]] = {}
        for row in answer.get("items", []):
            projected = ACTION_PROJECTION.get(row.get("tool"))
            if projected is None:
                continue
            capability, ops = projected
            known = merged.setdefault(capability, [])
            known.extend(op for op in ops if op not in known)
        if answer.get("id_kind") == "object" and "ui_arrange" in merged:
            merged.setdefault("ui_focus", ["focus", "attention", "reveal"])
        return {**{k: v for k, v in answer.items() if k != "items"},
                "items": [{"capability": name, "ops": ops} for name, ops in sorted(merged.items())]}

    async def prefabs(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        args = _closed(arguments, {"query", "limit"}, set())
        query = _text_arg(args, "query", high=80)
        limit = args.get("limit", 10)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20:
            raise _invalid("limit must be an integer 1..20")
        rows = await self._search_prefabs(query.strip() if query and query.strip() else None, limit)
        items = []
        for row in rows:
            item = {"prefab_id": row.prefab_id, "version": row.latest_version, "title": row.title,
                    "data_keys": [name[len("data."):] for name in row.input_names if name.startswith("data.")]}
            sample = await self._sample_data(row.prefab_id, row.latest_version)
            if sample is not None:
                item["sample_data"] = sample
            items.append(item)
        return {"items": items, "total": len(items)}

    async def _sample_data(self, prefab_id: str, version: int) -> dict[str, Any] | None:
        """The prefab's own valid `sample.data` (its manifest), when it fits `PREFAB_SAMPLE_MAX_CHARS` of JSON: the
        exact data SHAPE the UI Brain must send (maestro-brains-v1 Slice 07 -- with `data_keys` alone, Haiku guessed
        `columns` as strings and `rows` as objects, and `jarvis.table` was refused `prefab_invalid` twice). `None` when
        the manifest cannot be read (the keys stay) or the sample is too large."""

        reader = getattr(self._prefabs, "manifest", None)
        if not callable(reader):
            return None
        from jarvis.ports.prefabs import PrefabStoreError

        try:
            sample = dict((await reader(prefab_id, version)).sample_data)
        except PrefabStoreError as exc:  # argued: the listing keeps the keys; the cause is journaled
            self._emit("ui.prefab_sample_unavailable", "échantillon de prefab illisible", level="warning",
                       data={"prefab_id": prefab_id, "version": version, "code": exc.code.value})
            return None
        return sample if len(json.dumps(sample, ensure_ascii=False)) <= PREFAB_SAMPLE_MAX_CHARS else None

    async def _search_prefabs(self, query: str | None, limit: int) -> tuple[Any, ...]:
        if self._prefabs is None:
            raise UiRefusal(ActionStatus.UNAVAILABLE, UI_FORM_UNSUPPORTED, "les prefabs ne sont pas servis ici")
        from jarvis.ports.prefabs import PrefabStoreError

        try:
            return tuple(await self._prefabs.search(query, limit=limit))
        except PrefabStoreError as exc:
            raise UiRefusal(ActionStatus.ERROR, exc.code.value, exc.message[:200]) from None

    # -------------------------------------------------------------- ui_present

    async def present(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        args = _closed(arguments, {"observed", "form", "title", "text", "prefab", "path", "url", "near_id",
                                   "geometry", "replaces_id"}, {"observed", "form", "title"})
        observed = parse_observed(args["observed"])
        form = _one_of(args, "form", WINDOW_FORMS + ARTIFACT_FORMS + ("browser",))
        title = _text_arg(args, "title", high=120, required=True)
        text = _text_arg(args, "text", high=4000) or ""
        near_id = _text_arg(args, "near_id", high=128)
        replaces_id = _text_arg(args, "replaces_id", high=128)
        geometry = _geometry_arg(args.get("geometry"))
        assert title is not None
        prefab = await self._prefab_ref(form, args.get("prefab")) if form in ("chart", "table", "prefab") else None
        if form not in ("chart", "table", "prefab") and args.get("prefab") is not None:
            raise _invalid(f"prefab belongs to the chart, table and prefab forms, not {form}")
        state = await self._fresh(observed)
        for name, value in (("near_id", near_id), ("replaces_id", replaces_id)):
            if value is not None:
                self._validate(DISPLAY, "scene_update_object", {"object_id": value}, state, observed)
        if form == "browser":
            url = _text_arg(args, "url", high=2048, required=True)
            self._validate(SURFACE, "surface_open", {"url": url}, state, observed)
            outcome = await SurfaceAdapter(self._scene, "surface_open", self._new_id).execute(
                {"url": url, "label": title, **({"note": text} if text else {})}, ExecContext(observed.scene_id))
            settled = self._settled(outcome)
            object_id, surface_id = outcome.detail.get("object_id"), outcome.detail.get("surface_id")
        else:
            if args.get("url") is not None:
                raise _invalid(f"url belongs to the browser form, not {form}")
            object_id = f"brain-{'window' if form in WINDOW_FORMS else 'artifact'}-{self._new_id()}"
            plan = (self._window_plan(form, object_id, title, text, prefab, near_id, geometry)
                    if form in WINDOW_FORMS else
                    self._artifact_plan(form, object_id, title, text, self._path_arg(form, args), near_id, geometry))
            settled = self._settled(await self._plan(observed, plan))
            surface_id = None
        if replaces_id is not None and replaces_id != object_id:
            await self._hide_replaced(observed, replaces_id, str(object_id))
        return {"outcome": settled, "object_id": object_id, "surface_id": surface_id, "state": await self._state_after()}

    async def _prefab_ref(self, form: str, given: object) -> ScenePrefabRef:
        """Le bloc d'instance d'une fenêtre prefab : id et version (la dernière quand absente, épinglée), `data`."""

        if given is None:
            if form == "prefab":
                raise _invalid("the prefab form needs prefab {prefab_id, data} (ui_prefabs lists them)")
            rows = await self._search_prefabs(form, 1)
            if not rows:
                raise UiRefusal(ActionStatus.UNAVAILABLE, UI_FORM_UNSUPPORTED,
                                f"aucun prefab {form} dans le catalogue de ce Maestro")
            raise _invalid(f"form {form}: give prefab {{prefab_id: {rows[0].prefab_id!r}, data}} "
                           "(ui_prefabs gives its data shape: sample_data)")
        given = _closed(given, {"prefab_id", "version", "data"}, {"prefab_id"})
        prefab_id = given["prefab_id"]
        data = given.get("data", {})
        if not isinstance(prefab_id, str) or not prefab_id or not isinstance(data, Mapping):
            raise _invalid("prefab is {prefab_id: string, version?: integer, data?: object}")
        if self._prefabs is None:
            raise UiRefusal(ActionStatus.UNAVAILABLE, UI_FORM_UNSUPPORTED, "les prefabs ne sont pas servis ici")
        version = given.get("version")
        if version is None:
            from jarvis.ports.prefabs import PrefabStoreError

            try:
                version = (await self._prefabs.get(prefab_id)).latest_version
            except PrefabStoreError as exc:
                raise UiRefusal(ActionStatus.ERROR, exc.code.value, exc.message[:200]) from None
        try:
            return ScenePrefabRef(prefab_id=prefab_id, version=version, data=dict(data))
        except (TypeError, ValueError) as exc:
            raise _invalid(f"prefab: {exc}") from None

    def _window_plan(self, form: str, object_id: str, title: str, text: str, prefab: ScenePrefabRef | None,
                     near_id: str | None, geometry: SceneGeometry | None) -> ScenePlanner:
        if len(text) > MAX_PAYLOAD_SUMMARY_CHARS:
            raise _invalid(f"a text card holds at most {MAX_PAYLOAD_SUMMARY_CHARS} characters; present a longer text "
                           "with form prefab and prefab_id jarvis.document (data.body)")

        def plan(snapshot: SceneSnapshot) -> SceneCommand:
            place = geometry if geometry is not None or near_id is None else _beside(snapshot, near_id, None)
            fields = SceneObjectFields(kind=SceneObjectKind.WINDOW, category="note" if form == "text" else form,
                                       payload=ScenePayload(title=title, summary=text, prefab=prefab),
                                       representation=Representation.WINDOW, geometry=place)
            return SceneCommand(op=SceneOp.UPSERT_OBJECT, actor=SceneActor.BRAIN, object_id=object_id, fields=fields)

        return plan

    @staticmethod
    def _path_arg(form: str, args: Mapping[str, Any]) -> str:
        """Un chemin LOCAL de cet ordinateur, absolu, qui existe et a la bonne nature (dossier / fichier)."""

        path = _text_arg(args, "path", high=1024, required=True)
        assert path is not None
        if not os.path.isabs(path) or not path.isprintable():
            raise _invalid("path must be an absolute path on this computer, on one line")
        found = Path(path)
        if not found.exists():
            raise UiRefusal(ActionStatus.ERROR, PATH_NOT_FOUND, "ce chemin n'existe pas sur l'ordinateur de Maestro")
        if (form == "folder") != found.is_dir():
            raise UiRefusal(ActionStatus.ERROR, PATH_KIND_MISMATCH,
                            f"la forme {form} attend un {'dossier' if form == 'folder' else 'fichier'}")
        return path

    def _artifact_plan(self, form: str, object_id: str, title: str, text: str, path: str, near_id: str | None,
                       geometry: SceneGeometry | None) -> ScenePlanner:
        # `file` suit son fichier (`source_path` : Core en relit le texte quand il change) ; une image ou un dossier
        # n'a pas de texte à suivre : son chemin est une entrée de la charge (aucune lecture de binaire ni de dossier).
        def plan(_snapshot: SceneSnapshot) -> SceneCommand:
            # Construits DANS le plan : une borne du domaine dépassée devient `invalid_arguments` (`run_scene_plan`).
            payload = ScenePayload(title=title, summary=text[:MAX_PAYLOAD_SUMMARY_CHARS],
                                   items=(ScenePayloadItem(label=Path(path).name or path, ref=path),),
                                   source_path=path if form == "file" else "")
            fields = SceneObjectFields(category=form, payload=payload, representation=Representation.CAPSULE,
                                       geometry=geometry)
            if near_id is not None:
                from jarvis.runtime.display_mcp import SceneDisplayTools

                return SceneCommand(op=SceneOp.ATTACH_ARTIFACT, actor=SceneActor.BRAIN, object_id=object_id,
                                    fields=fields, target_id=near_id,
                                    relation_id=SceneDisplayTools._relation_id(RelationKind.EXPLAINS, object_id, near_id))
            return SceneCommand(op=SceneOp.UPSERT_OBJECT, actor=SceneActor.BRAIN, object_id=object_id,
                                fields=SceneObjectFields(kind=SceneObjectKind.ARTIFACT, category=form, payload=payload,
                                                         representation=Representation.CAPSULE, geometry=geometry))

        return plan

    async def _hide_replaced(self, observed: StateRef, replaces_id: str, created: str) -> None:
        """`replaces_id` : l'ancien objet est MASQUÉ (réversible), jamais archivé. Un échec est dit, jamais tu : le
        nouvel objet est déjà à l'écran."""

        outcome = await SceneUpdateObjectAdapter(self._scene).execute({"object_id": replaces_id, "visibility": "hidden"},
                                                                      ExecContext(observed.scene_id))
        if outcome.status in (APPLIED, UNCHANGED):
            return
        raise UiRefusal(ActionStatus.ERROR, REPLACED_NOT_HIDDEN,
                        f"{created} est à l'écran, mais {replaces_id} n'a pas pu être masqué ({outcome.code})")

    # -------------------------------------------------------------- ui_arrange

    async def arrange(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        args = _closed(arguments, {"observed", "object_ids", "op", "geometry", "near_id"},
                       {"observed", "object_ids", "op"})
        observed = parse_observed(args["observed"])
        ids = _ids_arg(args)
        op = _one_of(args, "op", ("show", "hide", "move", "resize", "pin", "unpin", "fold", "unfold", "raise"))
        geometry = _geometry_arg(args.get("geometry"))
        near_id = _text_arg(args, "near_id", high=128)
        state = await self._fresh(observed)
        context = ExecContext(observed.scene_id)
        if near_id is not None:
            self._validate(DISPLAY, "scene_update_object", {"object_id": near_id}, state, observed)
        if op in ("move", "resize"):
            if len(ids) != 1:
                raise _invalid(f"{op} places one object at a time")
            self._validate(DISPLAY, "scene_update_object", {"object_id": ids[0]}, state, observed)
            if geometry is None and op == "move" and near_id is not None:
                assert state.scene is not None
                current = state.scene.get_object(ids[0])
                geometry = _beside(state.scene, near_id, current.geometry if current is not None else None)
            if geometry is None:
                raise _invalid(f"{op} needs geometry {{x, y, w, h}}" + (" (or near_id with a placed neighbour)"
                                                                       if op == "move" else ""))
            outcome = await SceneUpdateObjectAdapter(self._scene).execute(
                {"object_id": ids[0], "geometry": geometry.to_payload()}, context)
        elif op in ("pin", "unpin"):
            self._validate(DISPLAY, "scene_pin", {"object_ids": ids}, state, observed)
            outcome = await ScenePinAdapter(self._scene).execute({"object_ids": ids, "pinned": op == "pin"}, context)
        elif op == "raise":
            self._validate(DISPLAY, "scene_update_many", {"object_ids": ids}, state, observed)
            outcome = await self._plan(observed, _raise_plan(ids))
        else:
            self._validate(DISPLAY, "scene_update_many", {"object_ids": ids}, state, observed)
            change = {"show": {"visibility": "visible"}, "hide": {"visibility": "hidden"},
                      "fold": {"representation": "capsule"}, "unfold": {"representation": "window"}}[op]
            outcome = await SceneUpdateManyAdapter(self._scene).execute({"object_ids": ids, **change}, context)
        return {"outcome": self._settled(outcome), "object_ids": ids, "state": await self._state_after()}

    # -------------------------------------------------------------- ui_focus

    async def focus(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        args = _closed(arguments, {"observed", "target_kind", "target_id", "mode"},
                       {"observed", "target_kind", "target_id", "mode"})
        observed = parse_observed(args["observed"])
        kind = _one_of(args, "target_kind", ("scene_object", "surface", "board"))
        target = _text_arg(args, "target_id", high=128, required=True)
        mode = _one_of(args, "mode", ("focus", "attention", "reveal"))
        assert target is not None
        state = await self._fresh(observed, scene_needed=kind != "board")
        context = ExecContext(observed.scene_id)
        if kind == "board":
            if mode == "attention":
                raise _invalid("attention signals a scene object or a surface, not a Board (use focus to switch)")
            self._validate(WORKSPACE, "board_switch", {"board_id": target}, state, observed)
            outcome = await BoardSwitchAdapter(core_board_switcher(self._boards)).execute({"board_id": target}, context)
        elif kind == "surface":
            self._validate(SURFACE, "surface_focus", {"surface_id": target}, state, observed)
            if mode == "attention":
                assert state.scene is not None
                outcome = await self._plan(observed, self._signal_plan(find_surface(state.scene, target).object_id))
            else:
                outcome = await SurfaceAdapter(self._scene, "surface_focus").execute({"surface_id": target}, context)
        else:
            self._validate(DISPLAY, "scene_update_object", {"object_id": target}, state, observed)
            if mode == "attention":
                outcome = await self._plan(observed, self._signal_plan(target))
            else:
                outcome = await self._plan(observed, _forward_plan(target, unfold=mode == "reveal"))
        return {"outcome": self._settled(outcome), "target_id": target, "state": await self._state_after()}

    @staticmethod
    def _signal_plan(target_id: str) -> ScenePlanner:
        """Un signal d'attention (`attach_signal`, acteur `brain`) relié à `target_id` ; son id est dérivé de la cible :
        le redemander ranime le même signal au lieu d'en empiler un second."""

        signal_id = "brain-attention-" + hashlib.sha256(target_id.encode("utf-8")).hexdigest()[:12]

        def plan(_snapshot: SceneSnapshot) -> SceneCommand:
            return SceneCommand(op=SceneOp.ATTACH_SIGNAL, actor=SceneActor.BRAIN, object_id=signal_id,
                                target_id=target_id,
                                fields=SceneObjectFields(kind=SceneObjectKind.ATTENTION, category="attention",
                                                         payload=ScenePayload(title="À regarder")))

        return plan

    # -------------------------------------------------------------- ui_surface

    async def surface(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        args = _closed(arguments, {"observed", "surface_id", "action", "url", "direction"},
                       {"observed", "surface_id", "action"})
        observed = parse_observed(args["observed"])
        surface_id = _text_arg(args, "surface_id", high=64, required=True)
        action = _one_of(args, "action", ("open", "scroll", "history", "zoom"))
        url = _text_arg(args, "url", high=2048)
        direction = args.get("direction")
        if action == "open":
            if url is None or direction is not None:
                raise _invalid("open takes url, and no direction")
            tool, call = "surface_open", {"surface_id": surface_id, "url": url}
        else:
            if url is not None:
                raise _invalid(f"{action} takes a direction, and no url")
            tool = f"surface_{action}"
            call = {"surface_id": surface_id, ("action" if action == "zoom" else "direction"): direction}
        state = await self._fresh(observed)
        self._validate(SURFACE, tool, call, state, observed)
        outcome = await SurfaceAdapter(self._scene, tool).execute(call, ExecContext(observed.scene_id))
        return {"outcome": self._settled(outcome), "surface_id": surface_id, "state": await self._state_after()}


def _forward_plan(object_id: str, *, unfold: bool) -> ScenePlanner:
    def plan(snapshot: SceneSnapshot) -> SceneCommand:
        item = snapshot.get_object(object_id)
        if item is None:
            raise KeyError(object_id)  # retiré entre la validation et l'écriture : `invalid_arguments`, rien d'écrit
        return plan_bring_forward(snapshot, item, unfold=unfold)

    return plan


def _raise_plan(ids: list[str]) -> ScenePlanner:
    """`raise` : les objets choisis passent au-dessus de tout autre objet visible, ensemble, en une commande."""

    def plan(snapshot: SceneSnapshot) -> SceneCommand:
        others = [item.layer for item in snapshot.objects
                  if item.object_id not in ids and item.visibility is Visibility.VISIBLE]
        from jarvis.domain.scene import MAX_LAYER

        layer = min(MAX_LAYER, (max(others) + 1) if others else max(
            (item.layer for item in snapshot.objects if item.object_id in ids), default=0))
        return SceneCommand(op=SceneOp.PATCH_SELECTION, actor=SceneActor.BRAIN, selection=SceneSelection(ids=tuple(ids)),
                            changes=SelectionChanges(layer=layer, visibility=Visibility.VISIBLE))

    return plan


def _json(value: Any) -> str:
    import json

    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


__all__ = [
    "ACTION_PROJECTION", "MaestroUiCapabilities", "UI_DESCRIPTORS", "UI_FORM_UNSUPPORTED", "UiRefusal",
    "parse_observed",
]
