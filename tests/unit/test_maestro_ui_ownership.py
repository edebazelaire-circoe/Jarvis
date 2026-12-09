"""Un seul propriétaire de l'écran quand l'UI Brain de Symphonia est lié (maestro-brains-v1 Slice 05, décision H4).

Contrat : Symphonia `maestro-brains.md` § 4 (fallback `no_ui_brain`) et § 12 ; face Jarvis `docs/maestro-brains.md`
§ UI Brain et `docs/tool-brain-contracts.md` §16/§20. Ce qui doit tenir :

- la connexion Symphonia relit `GET /api/maestro/brains` (à l'enregistrement, puis à cadence) et publie l'état du rôle UI
  (`runtime/maestro-ui-brain.json`) ; un échec de lecture n'atteint jamais la connexion ;
- lié : les outils d'écran de Jarvis qui écrivent sont refusés `ui_delegated` (création comprise), les lectures restent ;
  le Tool Brain local (décideur Claude CLI) ne possède jamais l'écran ;
- publication absente, périmée ou illisible : pas d'UI Brain (fail-safe, l'écran ne gèle jamais) ;
- de bout en bout : un vrai Core annonce les sept capacités et sert `ui_perceive` / `ui_present` à Symphonia.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from jarvis.runtime.display_mcp import DisplayToolError, SceneDisplayTools
from jarvis.runtime.tool_brain_ownership import (
    ACTIVE_HEALTHY, OWNERSHIP_DIRECT, UI_BRAIN_BOUND, UI_BRAIN_TTL_S, UI_DELEGATED, DelegationGate, Health,
    OwnershipArbiter, UiBrainView, decide, read_ui_brain, ui_brain_path, ui_brain_write_tools, write_ui_brain,
)
from tests.unit.test_symphonia_brain_backend import backend_for, connected, symphonia, until  # noqa: F401 - fixture
from tests.unit.test_tool_brain_ownership import SpyTransport

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "maestro_brains"
HEALTHY = Health(True, 3, 0, "completed")


def brains(*, ui_bound: bool) -> dict:
    payload = json.loads((FIXTURES / "brains_read.json").read_text(encoding="utf-8"))
    if ui_bound:
        ui = payload["brains"][3]
        ui.update(agent_key="ui_brain", display_name="Iris", state="bound", fallback="none", source="assignment")
    return payload


# ================================================================ publication et lecteurs


def test_the_publication_is_fail_safe(tmp_path) -> None:
    assert read_ui_brain(tmp_path) == UiBrainView(False, "no_publication")
    assert not read_ui_brain(None).bound
    write_ui_brain(tmp_path, UiBrainView(True, "ui_role_bound", "ui_brain", "Iris"), wall=lambda: 1000.0)
    assert read_ui_brain(tmp_path, wall=lambda: 1001.0) == UiBrainView(True, "ui_role_bound", "ui_brain", "Iris")
    stale = read_ui_brain(tmp_path, wall=lambda: 1000.0 + UI_BRAIN_TTL_S + 1)
    assert not stale.bound and stale.reason == "stale_publication"
    ui_brain_path(tmp_path).write_text("{not json", encoding="utf-8")
    assert read_ui_brain(tmp_path) == UiBrainView(False, "unreadable_publication")
    ui_brain_path(tmp_path).write_text(json.dumps({"schema": "other", "bound": True, "beat": 1}), encoding="utf-8")
    assert not read_ui_brain(tmp_path).bound


async def test_a_bound_ui_brain_refuses_every_jarvis_screen_write_and_keeps_the_reads(tmp_path) -> None:
    write_ui_brain(tmp_path, UiBrainView(True, "ui_role_bound", "ui_brain", "Iris"), wall=lambda: 1000.0)
    events: list[tuple] = []
    gate = DelegationGate(tmp_path, server="jarvis-display", wall=lambda: 1001.0,
                          emit=lambda kind, message, **extra: events.append((kind, extra["data"])))
    writes = {name for server, name in ui_brain_write_tools() if server == "jarvis-display"}
    assert {"scene_create_object", "scene_add_artifact", "scene_update_object", "scene_archive"} <= writes
    for tool in sorted(writes):
        message = gate.refusal(tool)
        assert message is not None and "UI Brain de Symphonia (Iris)" in message, tool
    for tool in ("scene_inspect", "scene_query", "scene_get", "scene_capture", "ui_intent_publish", "prefab_search"):
        assert gate.refusal(tool) is None, tool
    assert {data["reason"] for kind, data in events if kind == "ui_ownership.refused"} == {UI_BRAIN_BOUND}
    # Par le vrai serveur d'affichage : refus `ui_delegated` avant que rien n'atteigne la scène.
    spy = SpyTransport()
    tools = SceneDisplayTools(spy, delegation=gate)
    with pytest.raises(DisplayToolError) as refused:
        await tools.create_object(kind="window", category="note", title="Non")
    assert refused.value.code == UI_DELEGATED and spy.commands == []
    board_gate = DelegationGate(tmp_path, server="jarvis-workspace", wall=lambda: 1001.0)
    assert board_gate.refusal("board_switch") is not None


def test_a_stale_or_unbound_publication_gives_the_screen_back_to_jarvis(tmp_path) -> None:
    write_ui_brain(tmp_path, UiBrainView(True, "ui_role_bound", "ui_brain"), wall=lambda: 1000.0)
    late = DelegationGate(tmp_path, server="jarvis-display", wall=lambda: 1000.0 + UI_BRAIN_TTL_S + 5)
    assert late.refusal("scene_create_object") is None
    write_ui_brain(tmp_path, UiBrainView(False, "ui_role_unbound"), wall=lambda: 1000.0)
    assert DelegationGate(tmp_path, server="jarvis-display", wall=lambda: 1001.0).refusal("scene_move") is None


def test_the_local_tool_brain_never_owns_the_screen_while_the_ui_brain_is_bound(tmp_path) -> None:
    assert decide("active", HEALTHY, ui_brain_bound=True) == (OWNERSHIP_DIRECT, UI_BRAIN_BOUND)
    assert decide("active", HEALTHY) == ("tool_brain", ACTIVE_HEALTHY)
    bound = [False]
    status = lambda: {"running": True, "counters": {"completed": 3}, "consecutive_failures": 0,  # noqa: E731
                      "last_outcome": "completed"}
    arbiter = OwnershipArbiter(status, "active", tmp_path, ui_brain=lambda: bound[0])
    assert arbiter.executor_allowed() is True
    bound[0] = True
    assert arbiter.executor_allowed() is False and arbiter.view.reason == UI_BRAIN_BOUND
    assert not arbiter.view.fallback  # une remise volontaire, pas un repli
    # Par défaut, l'arbitre lit la publication de la connexion Symphonia (même dossier runtime).
    other = tmp_path / "other"
    write_ui_brain(other, UiBrainView(True, "ui_role_bound", "ui_brain"))
    assert OwnershipArbiter(status, "active", other).executor_allowed() is False


# ================================================================ la connexion Symphonia


async def test_the_connection_reads_the_roles_and_publishes_the_ui_role(symphonia, tmp_path) -> None:
    symphonia.brains_payload = brains(ui_bound=True)
    backend, journal = backend_for(symphonia, tmp_path)
    try:
        await connected(backend)
        await until(lambda: read_ui_brain(tmp_path / "runtime").bound)
        assert backend.connection.ui_brain_bound is True
        assert read_ui_brain(tmp_path / "runtime").agent_key == "ui_brain"
        assert journal.of("brains.ui_role")[0]["bound"] is True
        symphonia.brains_payload = brains(ui_bound=False)
        await backend.connection.refresh_brains()
        assert not read_ui_brain(tmp_path / "runtime").bound
        assert backend.connection.ui_brain_bound is False
        symphonia.brains_payload = brains(ui_bound=True)
        await backend.connection.refresh_brains()
    finally:
        await backend.close()
    after = read_ui_brain(tmp_path / "runtime")
    assert not after.bound and after.reason == "shutdown"  # un Core arrêté ne laisse pas l'écran délégué


async def test_a_brains_read_failure_never_touches_the_connection(symphonia, tmp_path) -> None:
    backend, journal = backend_for(symphonia, tmp_path)  # route absente : 404
    try:
        await connected(backend)
        await until(lambda: journal.of("brains.read_failed"))
        invalid = copy.deepcopy(brains(ui_bound=False))
        invalid["brains"].pop()
        symphonia.brains_payload = invalid
        assert await backend.connection.refresh_brains() is None
        assert journal.of("brains.read_invalid")
        assert backend.connection.state.value == "ready"
    finally:
        await backend.close()
    assert not read_ui_brain(tmp_path / "runtime").bound


async def test_a_real_core_declares_the_ui_capabilities_and_serves_perceive_and_present(symphonia, tmp_path) -> None:
    """De bout en bout dans le processus : Core sonde `attach_ui_scene`, la session annonce les sept capacités, et deux
    actions du « UI Brain » (perception puis présentation, avec `observed`) passent par la vraie scène de Core."""

    from jarvis.core.v2_app import JarvisCoreApplication

    backend, journal = backend_for(symphonia, tmp_path)
    core = JarvisCoreApplication(data_root=tmp_path / "core", brain_backend=backend, diagnostics=journal)
    await core.start()
    try:
        await connected(backend)
        names = [c["name"] for c in symphonia.registrations[-1]["capabilities"]]
        assert names[-7:] == ["ui_perceive", "ui_inspect", "ui_prefabs", "ui_present", "ui_arrange", "ui_focus",
                              "ui_surface"]
        assert set(symphonia.live_session().capabilities) >= set(names[-7:])
        symphonia.queue_action("ui_perceive", {"include": ["scene", "board"]})
        await until(lambda: symphonia.results)
        perceived = symphonia.results[0]["body"]
        assert perceived["status"] == "ok" and perceived["result"]["schema"] == "tool_brain.perception/1"
        state = perceived["result"]["state"]
        symphonia.queue_action("ui_present", {"observed": state, "form": "text", "title": "Météo de Lyon",
                                              "text": "Soleil, 18 °C."})
        await until(lambda: len(symphonia.results) == 2)
        presented = symphonia.results[1]["body"]
        assert presented["status"] == "ok", presented
        created = (await core.scene.snapshot()).get_object(presented["result"]["object_id"])
        assert created is not None and created.payload.title == "Météo de Lyon"
        symphonia.queue_action("ui_present", {"observed": state | {"epoch": "e-old"}, "form": "text", "title": "X"})
        await until(lambda: len(symphonia.results) == 3)
        assert symphonia.results[2]["body"]["error"]["code"] == "stale_scene_epoch"
    finally:
        await core.stop()
        await backend.close()
