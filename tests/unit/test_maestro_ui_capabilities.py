"""Capacités d'interface de Maestro (`jarvis/runtime/maestro_ui_capabilities.py`, maestro-brains-v1 Slice 05).

Contrat : Symphonia `maestro-interface.md` § 8.7 et `maestro-brains.md` § 12 ; fixtures `tests/fixtures/maestro_brains/
ui_*.json` (copies conformes). Tout est RÉEL côté propriétaires : `SceneService` (SQLite) avec le validateur de prefabs de
Core (`PrefabService` sur la bibliothèque de base livrée), `read_ui_state`, `validate_call` et les adaptateurs du Tool
Brain. Ce qui doit tenir, pour chaque mutateur : chemin heureux, `observed` périmé (rien n'est écrit), refus du
propriétaire avec SON code, `unavailable` pour une scène non servie / une forme impossible ; et les sept descripteurs
annoncés sont exactement ceux de la fixture d'enregistrement.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import jarvis
from jarvis.adapters.file_prefab_library import FilePrefabLibrary
from jarvis.adapters.sqlite_scene import SQLiteSceneRepository
from jarvis.core.prefab_service import PrefabService
from jarvis.core.scene_service import SceneService
from jarvis.domain.browser_surface import surface_id_of
from jarvis.domain.scene import SceneActor, SceneCommand, SceneOp, Visibility, Representation
from jarvis.domain.symphonia_assistant import (
    UI_CAPABILITIES, ActionRequest, ActionStatus, CapabilityDescriptor, SideEffect,
)
from jarvis.ports.scene import SceneUnavailableError
from jarvis.runtime import maestro_ui_capabilities as ui
from jarvis.runtime.maestro_ui_capabilities import MaestroUiCapabilities, UI_DESCRIPTORS
from tests.unit.test_tool_brain_executor import FakeBoards, SpyScene, note

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "maestro_brains"
PACKAGE = Path(jarvis.__file__).resolve().parent / "prefabs" / "base"
A, B, C = "brain-note-a", "brain-note-b", "brain-note-c"


def load(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def canonical(value) -> str:  # noqa: ANN001
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


class SwitchingBoards(FakeBoards):
    """`FakeBoards` du Tool Brain + la porte d'écriture `switch(origin="brain")` de `BoardService`."""

    def __init__(self) -> None:
        super().__init__()
        self.switches: list[tuple[str, str]] = []

    async def switch(self, board_id, *, origin="protocol"):  # noqa: ANN001
        from types import SimpleNamespace

        self.switches.append((board_id, origin))
        previous, self.active = self.active, board_id
        return SimpleNamespace(changed=previous != board_id, previous_board_id=previous)


class Journal:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, dict]] = []

    def __call__(self, kind, message, *, level="info", data=None):  # noqa: ANN001
        self.events.append((kind, level, dict(data or {})))


FAKE_CATALOG = {"tools": [
    {"name": "scene_update_object", "server": "jarvis-display", "side_effect": "write",
     "ui": {"choice_providers": {"object_id": "scene.object"}, "reversibility": "reversible"}},
    {"name": "scene_pin", "server": "jarvis-display", "side_effect": "write",
     "ui": {"choice_providers": {"object_ids": "scene.object"}, "reversibility": "reversible"}},
    {"name": "scene_archive", "server": "jarvis-display", "side_effect": "destructive",
     "ui": {"choice_providers": {"object_ids": "scene.object"}, "reversibility": "irreversible"}},
    {"name": "board_switch", "server": "jarvis-workspace", "side_effect": "write",
     "ui": {"choice_providers": {"board_id": "board.switchable"}, "reversibility": "reversible"}},
]}


@pytest.fixture
async def rig(tmp_path):
    catalog = PrefabService(FilePrefabLibrary(PACKAGE, tmp_path / "data"))
    await catalog.start()
    service = SceneService(SQLiteSceneRepository(tmp_path / "scene.sqlite3"), prefab_validator=catalog)
    await service.start()
    for object_id in (A, B, C):
        assert (await service.apply(note(object_id))).outcome.value == "applied"
    scene, boards, journal = SpyScene(service), SwitchingBoards(), Journal()
    counter = iter(range(1, 1000))
    capabilities = MaestroUiCapabilities(scene, boards, catalog, emit=journal,
                                         catalog=lambda: _async(FAKE_CATALOG), new_id=lambda: f"{next(counter):012x}")
    capabilities.service, capabilities.spy, capabilities.boards_, capabilities.journal = service, scene, boards, journal
    yield capabilities
    await service.close()


async def _async(value):  # noqa: ANN001
    return value


def action(capability: str, arguments: dict) -> ActionRequest:
    now = datetime.now(timezone.utc)
    return ActionRequest("mact_" + "0" * 31 + "1", capability, arguments, now + timedelta(seconds=20), now)


async def run(rig, capability: str, **arguments):  # noqa: ANN001
    return await rig.execute(action(capability, arguments))


async def observed(rig) -> dict:  # noqa: ANN001
    result = await run(rig, "ui_perceive")
    assert result.status is ActionStatus.OK, result
    return result.result["state"]


async def obj(rig, object_id):  # noqa: ANN001
    return (await rig.service.snapshot()).get_object(object_id)


# ================================================================ descripteurs et fixtures


def test_the_seven_descriptors_are_exactly_the_registration_fixture() -> None:
    fixture = {item["name"]: item for item in load("ui_capabilities_registration.json")["capabilities"]}
    assert [d.name for d in UI_DESCRIPTORS] == list(UI_CAPABILITIES)
    for descriptor in UI_DESCRIPTORS:
        assert canonical(descriptor.to_payload()) == canonical(fixture[descriptor.name]), descriptor.name
        assert descriptor.side_effect is UI_CAPABILITIES[descriptor.name]
    # Le manifeste complet de la fixture (memory_search compris) se relit côté Jarvis sans perte.
    for payload in fixture.values():
        assert CapabilityDescriptor.from_payload(payload).to_payload() == payload


def test_the_closed_table_carries_the_ui_presentation_side_effect() -> None:
    assert SideEffect("ui_presentation") is SideEffect.UI_PRESENTATION
    assert {name for name, effect in UI_CAPABILITIES.items() if effect is SideEffect.READ} == {
        "ui_perceive", "ui_inspect", "ui_prefabs"}


def test_refusal_fixture_codes_are_the_ones_this_module_answers() -> None:
    refusals = load("ui_refusals.json")["action_results"]
    for item in refusals:
        status, code = item["result"]["status"], item["result"]["error"]["code"]
        result = ui.UiRefusal(ActionStatus(status), code).result()
        assert result.to_payload()["error"] == item["result"]["error"], code


async def test_without_a_scene_nothing_is_announced_and_an_action_is_unavailable() -> None:
    capabilities = MaestroUiCapabilities(None, None, emit=Journal())
    assert capabilities.manifest() == () and not capabilities.handles("ui_perceive")
    result = await capabilities.execute(action("ui_perceive", {}))
    assert result.status is ActionStatus.UNAVAILABLE


async def test_every_fixture_action_answers_the_fixture_result_shape(rig) -> None:
    """`ui_actions.json` : chaque capacité rend les clés du résultat de la fixture (les ids sont ceux de CET écran)."""

    state = await observed(rig)
    surface = await run(rig, "ui_present", observed=state, form="browser", title="Carte",
                        url="https://www.openstreetmap.org/")
    state = surface.result["state"]
    ids = {"brain-window-1a2b3c4d5e6f": A, "brain-window-9f8e7d6c5b4a": B, "surf_0a1b2c3d4e5f": surface.result["surface_id"]}
    for entry in load("ui_actions.json")["actions"]:
        arguments = json.loads(canonical(entry["action"]["arguments"]))
        for key, value in list(arguments.items()):
            if key == "observed":
                arguments[key] = state
            elif isinstance(value, str) and value in ids:
                arguments[key] = ids[value]
            elif isinstance(value, list):
                arguments[key] = [ids.get(item, item) for item in value]
        if entry["action"]["capability"] == "ui_present":
            arguments["prefab"] = {"prefab_id": "jarvis.table",
                                   "data": {"columns": [{"label": "Mois"}, {"label": "Ventes"}],
                                            "rows": [["Juil", "12"], ["Août", "15"]]}}
            arguments["form"] = "table"
        if entry["action"]["capability"] == "ui_inspect":
            arguments["id"] = A
        result = await rig.execute(action(entry["action"]["capability"], arguments))
        assert result.status is ActionStatus.OK, (entry["action"]["capability"], result)
        expected = entry["result"]["result"]
        if entry["action"]["capability"] in ("ui_perceive", "ui_inspect"):
            assert set(expected) - {"title", "summary", "kind", "id"} <= set(result.result)
            assert result.result["schema"] == expected["schema"]
        else:
            assert set(result.result) == set(expected), entry["action"]["capability"]
        if "state" in expected:
            assert set(result.result["state"]) == set(expected["state"])
            state = result.result["state"]


# ================================================================ lectures


async def test_perceive_returns_the_tool_brain_perception_with_its_state_reference(rig) -> None:
    result = await run(rig, "ui_perceive")
    data = result.result
    assert data["schema"] == "tool_brain.perception/1" and data["state"]["active_board_id"] == "default"
    assert data["state"]["scene_id"] and data["state"]["epoch"] == rig.service.epoch
    assert {item["id"] for item in data["scene"]["objects"]} == {A, B, C}
    assert "queue" not in data and "speech" not in data  # coutures du Tool Brain LOCAL, pas de ce chemin
    assert len(canonical(data).encode()) <= 8192


async def test_perceive_include_and_focus(rig) -> None:
    data = (await run(rig, "ui_perceive", include=["board"], focus_id=A)).result
    assert "board" in data and "scene" not in data and "surfaces" not in data
    assert data["focus"]["ok"] and data["focus"]["info"]["id"] == A
    refused = await run(rig, "ui_perceive", focus_id="brain-invented")
    assert refused.status is ActionStatus.ERROR and refused.error.code == "unknown_id"
    bad = await run(rig, "ui_perceive", include=["everything"])
    assert bad.status is ActionStatus.ERROR and bad.error.code == "invalid_arguments"


async def test_perceive_on_an_unserved_scene_says_so_in_the_perception(rig) -> None:
    rig._scene = UnservedScene()
    data = (await run(rig, "ui_perceive")).result
    assert data["scene"] is None and data["surfaces"]["status"] == "unavailable"
    assert data["state"]["scene_id"] is None


class UnservedScene:
    epoch = None
    writes = 0

    async def snapshot(self):
        raise SceneUnavailableError("scene_unavailable", "scene is starting")

    async def apply_if(self, plan):  # noqa: ANN001
        self.writes += 1
        raise SceneUnavailableError("scene_unavailable", "scene is starting")


async def test_inspect_reads_information_related_and_projects_actions_on_capabilities(rig) -> None:
    info = (await run(rig, "ui_inspect", id=A, view="information")).result
    assert info["schema"] == "tool_brain.inspection/1" and info["ok"] and info["info"]["title"] == A
    related = (await run(rig, "ui_inspect", id=A, view="related")).result
    assert related["kind"] == "related" and related["total"] == 0
    actions = (await run(rig, "ui_inspect", id=A, view="actions")).result
    names = {item["capability"]: item["ops"] for item in actions["items"]}
    assert set(names) == {"ui_arrange", "ui_focus"}  # scene_archive (irréversible) n'est pas une capacité
    assert {"hide", "pin", "unpin"} <= set(names["ui_arrange"])
    board = (await run(rig, "ui_inspect", id="board_aaa", view="actions")).result
    assert board["items"] == [{"capability": "ui_focus", "ops": ["focus", "reveal"]}]
    missing = await run(rig, "ui_inspect", id="brain-invented", view="information")
    assert missing.status is ActionStatus.ERROR and missing.error.code == "unknown_id"


async def test_prefabs_lists_the_catalog_with_data_keys(rig) -> None:
    data = (await run(rig, "ui_prefabs", query="table", limit=5)).result
    table = next(item for item in data["items"] if item["prefab_id"] == "jarvis.table")
    assert table["version"] >= 1 and set(table["data_keys"]) == {"columns", "rows"}
    # Slice 07: the prefab's own sample is the shape to send (columns are objects, rows arrays of cells).
    assert isinstance(table["sample_data"]["columns"][0], dict) and isinstance(table["sample_data"]["rows"][0], list)
    presented = await run(rig, "ui_present", observed=(await run(rig, "ui_perceive")).result["state"], form="table",
                          title="Échantillon", prefab={"prefab_id": "jarvis.table", "data": table["sample_data"]})
    assert presented.status is ActionStatus.OK, presented
    assert data["total"] == len(data["items"])
    none = await MaestroUiCapabilities(rig.spy, rig.boards_, None, emit=Journal()).execute(action("ui_prefabs", {}))
    assert none.status is ActionStatus.UNAVAILABLE and none.error.code == "ui_form_unsupported"


# ================================================================ ui_present


async def test_present_a_text_card_then_a_stale_observation_writes_nothing(rig) -> None:
    state = await observed(rig)
    result = await run(rig, "ui_present", observed=state, form="text", title="Météo", text="Soleil demain.")
    assert result.status is ActionStatus.OK, result
    created = await obj(rig, result.result["object_id"])
    assert created.payload.title == "Météo" and created.payload.summary == "Soleil demain."
    assert created.representation is Representation.WINDOW and result.result["outcome"] == "done"
    assert result.result["surface_id"] is None and result.result["state"]["revision"] > state["revision"]
    # Une révision plus ancienne n'est pas un refus (ids stables) ; une autre époque, si.
    again = await run(rig, "ui_present", observed=state, form="text", title="Encore")
    assert again.status is ActionStatus.OK
    writes = rig.spy.writes
    stale = await run(rig, "ui_present", observed={**state, "epoch": "e-other"}, form="text", title="Non")
    assert stale.status is ActionStatus.ERROR and stale.error.code == "stale_scene_epoch"
    board = await run(rig, "ui_present", observed={**state, "active_board_id": "board_aaa"}, form="text", title="Non")
    assert board.status is ActionStatus.ERROR and board.error.code == "stale_active_board"
    assert rig.spy.writes == writes  # rien n'a été écrit


async def test_present_refuses_ids_that_are_not_on_screen_with_the_owner_code(rig) -> None:
    state = await observed(rig)
    unknown = await run(rig, "ui_present", observed=state, form="text", title="X", near_id="brain-invented")
    assert unknown.status is ActionStatus.ERROR and unknown.error.code == "unknown_object"
    await rig.service.apply(SceneCommand(op=SceneOp.ARCHIVE, actor=SceneActor.USER, object_id=C))
    state = await observed(rig)
    archived = await run(rig, "ui_present", observed=state, form="text", title="X", replaces_id=C)
    assert archived.status is ActionStatus.ERROR and archived.error.code == "object_archived"


async def test_present_replaces_by_hiding_never_archiving(rig) -> None:
    state = await observed(rig)
    result = await run(rig, "ui_present", observed=state, form="text", title="Nouveau", replaces_id=A, near_id=B)
    assert result.status is ActionStatus.OK, result
    old = await obj(rig, A)
    assert old is not None and old.visibility is Visibility.HIDDEN  # masqué, toujours là
    new, near = await obj(rig, result.result["object_id"]), await obj(rig, B)
    assert new.geometry.x == near.geometry.x + near.geometry.w + ui.NEAR_GAP  # posé à côté de near_id


async def test_present_a_table_prefab_and_an_unrenderable_chart(rig) -> None:
    state = await observed(rig)
    data = {"columns": [{"label": "Mois"}, {"label": "Ventes"}], "rows": [["Juil", "12"]]}
    table = await run(rig, "ui_present", observed=state, form="table", title="Ventes",
                      prefab={"prefab_id": "jarvis.table", "data": data})
    assert table.status is ActionStatus.OK, table
    window = await obj(rig, table.result["object_id"])
    assert window.payload.prefab.prefab_id == "jarvis.table" and window.payload.prefab.data["rows"] == data["rows"]
    chart = await run(rig, "ui_present", observed=table.result["state"], form="chart", title="Ventes")
    assert chart.status is ActionStatus.UNAVAILABLE and chart.error.code == "ui_form_unsupported"
    hint = await run(rig, "ui_present", observed=table.result["state"], form="table", title="Ventes")
    assert hint.error.code == "invalid_arguments" and "jarvis.table" in hint.error.message
    wrong = await run(rig, "ui_present", observed=table.result["state"], form="table", title="Ventes",
                      prefab={"prefab_id": "jarvis.table", "data": {"rows": "nope"}})
    assert wrong.status is ActionStatus.ERROR and wrong.error.code not in ("local_capability_failed",)
    unknown = await run(rig, "ui_present", observed=table.result["state"], form="prefab", title="X",
                        prefab={"prefab_id": "custom.nothing"})
    assert unknown.status is ActionStatus.ERROR and unknown.error.code == "unknown_prefab"


async def test_present_a_browser_surface_and_refuse_an_unsafe_address(rig) -> None:
    state = await observed(rig)
    unsafe = await run(rig, "ui_present", observed=state, form="browser", title="X", url="javascript:alert(1)")
    assert unsafe.status is ActionStatus.ERROR and unsafe.error.code == "unsafe_url"
    private = await run(rig, "ui_present", observed=state, form="browser", title="X", url="http://192.168.1.2/")
    assert private.error.code == "unsafe_url"
    opened = await run(rig, "ui_present", observed=state, form="browser", title="Carte de Lyon",
                       url="https://www.openstreetmap.org/#map=12/45.76/4.84")
    assert opened.status is ActionStatus.OK, opened
    assert opened.result["surface_id"] == surface_id_of(opened.result["object_id"])


async def test_present_a_file_an_image_and_a_folder_from_local_paths(rig, tmp_path) -> None:
    state = await observed(rig)
    note_file, folder = tmp_path / "notes.txt", tmp_path / "dossier"
    note_file.write_text("bonjour", encoding="utf-8")
    folder.mkdir()
    file_result = await run(rig, "ui_present", observed=state, form="file", title="Notes", path=str(note_file))
    assert file_result.status is ActionStatus.OK, file_result
    artifact = await obj(rig, file_result.result["object_id"])
    assert artifact.kind.value == "artifact" and artifact.payload.source_path == str(note_file)
    folder_result = await run(rig, "ui_present", observed=file_result.result["state"], form="folder", title="Dossier",
                              path=str(folder), near_id=A)
    assert folder_result.status is ActionStatus.OK, folder_result
    attached = await obj(rig, folder_result.result["object_id"])
    assert attached.payload.items[0].ref == str(folder) and attached.payload.source_path == ""
    relations = (await rig.service.snapshot()).relations
    assert any(r.from_id == attached.object_id and r.to_id == A for r in relations)  # explique near_id
    missing = await run(rig, "ui_present", observed=folder_result.result["state"], form="image", title="X",
                        path=str(tmp_path / "absent.png"))
    assert missing.error.code == "path_not_found"
    mismatch = await run(rig, "ui_present", observed=folder_result.result["state"], form="folder", title="X",
                         path=str(note_file))
    assert mismatch.error.code == "path_kind_mismatch"


async def test_present_on_an_unserved_scene_is_unavailable(rig) -> None:
    state = await observed(rig)
    rig._scene = UnservedScene()
    result = await run(rig, "ui_present", observed=state, form="text", title="X")
    assert result.status is ActionStatus.UNAVAILABLE and result.error.code == "scene_unavailable"
    assert rig._scene.writes == 0


# ================================================================ ui_arrange, ui_focus, ui_surface


async def test_arrange_hides_pins_raises_and_moves(rig) -> None:
    state = await observed(rig)
    hidden = await run(rig, "ui_arrange", observed=state, object_ids=[A], op="hide")
    assert hidden.status is ActionStatus.OK and hidden.result["object_ids"] == [A]
    assert (await obj(rig, A)).visibility is Visibility.HIDDEN
    state = hidden.result["state"]
    pinned = await run(rig, "ui_arrange", observed=state, object_ids=[B], op="pin")
    assert (await obj(rig, B)).constraints.pinned_by_user
    raised = await run(rig, "ui_arrange", observed=pinned.result["state"], object_ids=[C], op="raise")
    assert raised.status is ActionStatus.OK, raised
    snapshot = await rig.service.snapshot()
    assert snapshot.get_object(C).layer > max(o.layer for o in snapshot.objects if o.object_id != C
                                              and o.visibility is Visibility.VISIBLE)
    moved = await run(rig, "ui_arrange", observed=raised.result["state"], object_ids=[C], op="move",
                      geometry={"x": 300, "y": 40, "w": 10, "h": 10})
    assert moved.status is ActionStatus.OK and (await obj(rig, C)).geometry.x == 300
    two = await run(rig, "ui_arrange", observed=moved.result["state"], object_ids=[B, C], op="resize",
                    geometry={"x": 0, "y": 0, "w": 5, "h": 5})
    assert two.error.code == "invalid_arguments"


async def test_arrange_refusals_keep_the_owner_codes(rig) -> None:
    state = await observed(rig)
    unknown = await run(rig, "ui_arrange", observed=state, object_ids=["brain-invented"], op="hide")
    assert unknown.status is ActionStatus.ERROR and unknown.error.code == "unknown_object"
    broad = await run(rig, "ui_arrange", observed=state, object_ids=[A, B, C], op="hide")
    assert broad.status is ActionStatus.ERROR and broad.error.code == "selection_too_broad"
    stale = await run(rig, "ui_arrange", observed={**state, "scene_id": "other"}, object_ids=[A], op="hide")
    assert stale.error.code == "stale_scene_epoch"
    assert all(item.visibility is Visibility.VISIBLE for item in [await obj(rig, i) for i in (A, B, C)])


async def test_focus_an_object_a_surface_a_board_and_signal_attention(rig) -> None:
    state = await observed(rig)
    focused = await run(rig, "ui_focus", observed=state, target_kind="scene_object", target_id=A, mode="reveal")
    assert focused.status is ActionStatus.OK and focused.result["target_id"] == A
    snapshot = await rig.service.snapshot()
    assert snapshot.get_object(A).representation is Representation.WINDOW
    attention = await run(rig, "ui_focus", observed=focused.result["state"], target_kind="scene_object", target_id=B,
                          mode="attention")
    assert attention.status is ActionStatus.OK, attention
    signals = [o for o in (await rig.service.snapshot()).objects if o.kind.value == "attention"]
    assert len(signals) == 1
    again = await run(rig, "ui_focus", observed=attention.result["state"], target_kind="scene_object", target_id=B,
                      mode="attention")
    assert again.status is ActionStatus.OK
    assert len([o for o in (await rig.service.snapshot()).objects if o.kind.value == "attention"]) == 1  # ranimé
    opened = await run(rig, "ui_present", observed=again.result["state"], form="browser", title="Doc",
                       url="https://example.org/")
    surface = await run(rig, "ui_focus", observed=opened.result["state"], target_kind="surface",
                        target_id=opened.result["surface_id"], mode="focus")
    assert surface.status is ActionStatus.OK, surface
    switched = await run(rig, "ui_focus", observed=surface.result["state"], target_kind="board", target_id="board_aaa",
                         mode="focus")
    assert switched.status is ActionStatus.OK and rig.boards_.switches == [("board_aaa", "brain")]
    assert switched.result["state"]["active_board_id"] == "board_aaa"
    archived = await run(rig, "ui_focus", observed=switched.result["state"], target_kind="board", target_id="board_old",
                         mode="focus")
    assert archived.error.code == "board_archived"
    attention_board = await run(rig, "ui_focus", observed=switched.result["state"], target_kind="board",
                                target_id="default", mode="attention")
    assert attention_board.error.code == "invalid_arguments"


async def test_surface_navigation_and_unknown_surface(rig) -> None:
    state = await observed(rig)
    opened = await run(rig, "ui_present", observed=state, form="browser", title="Doc", url="https://example.org/")
    sid = opened.result["surface_id"]
    scrolled = await run(rig, "ui_surface", observed=opened.result["state"], surface_id=sid, action="scroll",
                         direction="down")
    assert scrolled.status is ActionStatus.OK and scrolled.result["surface_id"] == sid
    moved = await run(rig, "ui_surface", observed=scrolled.result["state"], surface_id=sid, action="open",
                      url="https://example.org/page")
    assert moved.status is ActionStatus.OK
    back = await run(rig, "ui_surface", observed=moved.result["state"], surface_id=sid, action="history",
                     direction="back")
    assert back.status is ActionStatus.OK
    zoom = await run(rig, "ui_surface", observed=back.result["state"], surface_id=sid, action="zoom", direction="in")
    assert zoom.status is ActionStatus.OK
    unknown = await run(rig, "ui_surface", observed=zoom.result["state"], surface_id="surf_000000000000",
                        action="scroll", direction="down")
    assert unknown.status is ActionStatus.ERROR and unknown.error.code == "unknown_surface"
    unsafe = await run(rig, "ui_surface", observed=zoom.result["state"], surface_id=sid, action="open",
                       url="file:///etc/passwd")
    assert unsafe.error.code == "unsafe_url"


async def test_a_jarvis_defect_is_a_typed_error_and_journaled(rig) -> None:
    class Broken:
        epoch = "x"

        async def snapshot(self):
            raise RuntimeError("boom")

    rig._scene = Broken()
    result = await run(rig, "ui_perceive")
    assert result.status is ActionStatus.ERROR and result.error.code == "state_unreadable"
    rig._handlers["ui_perceive"] = _raise
    crashed = await run(rig, "ui_perceive")
    assert crashed.error.code == "local_capability_failed"
    assert any(kind == "ui.failed" and level == "error" for kind, level, _ in rig.journal.events)


async def _raise(_arguments):  # noqa: ANN001
    raise KeyError("defect")


async def test_unknown_arguments_are_refused_before_any_read(rig) -> None:
    state = await observed(rig)
    result = await run(rig, "ui_arrange", observed=state, object_ids=[A], op="hide", archive=True)
    assert result.error.code == "invalid_arguments" and "archive" in result.error.message
    bad = await run(rig, "ui_arrange", observed={"scene_id": "x"}, object_ids=[A], op="hide")
    assert bad.error.code == "invalid_arguments"
