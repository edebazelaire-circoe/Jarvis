"""Graphe d'architecture en mode assistant : rôles de Symphonia sur les nœuds de Maestro (maestro-brains-v1, Slice 06).

Contrat : docs/architecture-graph.md § 8, docs/brain-config.md § 7. Symphonia est joué par une lecture conforme au fil
(fixture `tests/fixtures/maestro_brains/brains_read.json`, copie de celle de Symphonia) ; Core par une fausse connexion
qui reçoit les appels authentifiés (`call`). Rien n'est supposé côté Maestro : chaque état vient de cette lecture.
"""

from __future__ import annotations

from copy import deepcopy
import os
import json
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import pytest

from jarvis.adapters.symphonia_brain import SymphoniaCallError
from jarvis.adapters.symphonia_brain_roles import BrainRolesRefused, SymphoniaBrainRoles
from jarvis.domain.brain_config import BrainConfigError
from jarvis.domain.maestro_brain_graph import (
    LINK_CORE_SPEECH, LINK_SPEECH_QUERIES, LINK_SPEECH_VOICE, LINK_TASK_REPORTS, LINK_UI_REQUESTS,
    LINK_VOICE_OBSERVATIONS, activity_targets, agent_editor_url, overlay_brains,
)
from jarvis.domain.maestro_brains import BrainActivity
from jarvis.domain.symphonia_assistant import DegradedReason, RefusalReaction
from jarvis.protocol.maestro_brain_routes import MaestroBrainProtocolRoutes
from jarvis.runtime.architecture_graph import ArchitectureGraphService, FileSettingsStore, RuntimeObservations
from jarvis.runtime.architecture_graph_routes import ArchitectureGraphRoutes
from jarvis.runtime.architecture_layout import ArchitectureLayoutStore
from jarvis.runtime.brain_config import BrainConfigService
from jarvis.runtime.brain_config_http import BrainConfigRoutes
from jarvis.runtime.maestro_brains_http import MaestroBrainsRoutes, MaestroBrainsUnavailable
from jarvis.runtime.tool_brain_ownership import JARVIS_DEFAULT

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
ASSISTANT = {"JARVIS_ASSISTANT_MODE": "symphonia", "JARVIS_SYMPHONIA_URL": "http://127.0.0.1:4806"}
ORIGIN = "http://127.0.0.1:4806"


@pytest.fixture(autouse=True)
def speech_bridge(monkeypatch):
    """Le pont Voice / Speech de la Slice 03 est présent (la tâche intègre les deux Slices) ; un test qui veut l'absence
    le dit (`speech_bridge.absent()`). Indépendant de la branche où le test tourne."""

    import jarvis.runtime.architecture_graph as graph_module

    class Bridge:
        @staticmethod
        def absent() -> None:
            monkeypatch.setattr(graph_module, "speech_bridge_built", lambda: False)

    monkeypatch.setattr(graph_module, "speech_bridge_built", lambda: True)
    return Bridge


def brains_read() -> dict:
    return json.loads((FIXTURES / "maestro_brains" / "brains_read.json").read_text(encoding="utf-8"))


def _graph(tmp_path: Path, environ: dict) -> ArchitectureGraphService:
    return ArchitectureGraphService(tmp_path, store=FileSettingsStore(tmp_path), environ=environ,
                                    observe=lambda: RuntimeObservations(None, JARVIS_DEFAULT, True))


class FakeBrains:
    """Le client du Control Center (`MaestroBrainsClient`) joué en mémoire : une lecture conforme, des écritures qui
    la changent comme Symphonia le ferait, ou un refus imposé."""

    def __init__(self, read: dict | None = None, *, refuse: MaestroBrainsUnavailable | None = None) -> None:
        self.payload = read if read is not None else brains_read()
        self.refuse, self.updates, self.reads = refuse, [], 0
        self.active, self.symphonia_origin = True, ORIGIN
        self.feed: dict = {"ok": True, "activities": [], "latest": None, "reset": False}

    def _role(self, role: str) -> dict:
        return next(item for item in self.payload["brains"] if item["role"] == role)

    async def read(self, *, timeout_s: float | None = None) -> dict:
        self.reads += 1
        if self.refuse:
            raise self.refuse
        return deepcopy(self.payload)

    async def update(self, role: str, body: dict) -> dict:
        if self.refuse:
            raise self.refuse
        self.updates.append((role, body))
        item = self._role(role)
        if "agent_id" in body:
            agent = next(a for a in self.payload["eligible_agents"] if a["agent_key"] == body["agent_id"])
            item.update(agent_key=agent["agent_key"], display_name=agent["display_name"], source="assignment")
        if "enabled" in body:
            item["enabled"] = body["enabled"]
        if "settings" in body:
            item["settings"] = body["settings"]
        bound = item["enabled"] and item["agent_key"]
        item.update(state="bound" if bound else ("disabled" if not item["enabled"] else "unbound"),
                    fallback="none" if bound else {"speech": "legacy_announcements", "ui": "no_ui_brain",
                                                   "task": "pa_unavailable"}[role], degraded_reason=None)
        return {"ok": True, "brain": deepcopy(item), "changed": True}

    async def activity(self, after: str | None) -> dict:
        return deepcopy(self.feed)


# ------------------------------------------------------------------ projection


def test_assistant_mode_projects_speech_task_and_ui_on_the_existing_node_ids(tmp_path):
    snap = _graph(tmp_path, ASSISTANT).snapshot().to_dict()
    nodes = {n["id"]: n for n in snap["nodes"]}
    assert {i: nodes[i]["label"] for i in ("luna", "core", "tool_brain")} == {
        "luna": "Speech Brain", "core": "Task Brain · PA", "tool_brain": "UI Brain"}
    assert {i: nodes[i]["details"]["brain_role"] for i in ("voice", "luna", "core", "tool_brain")} == {
        "voice": "voice", "luna": "speech", "core": "task", "tool_brain": "ui"}
    links = {c["id"]: c for c in snap["connections"]}
    for link, node in ((LINK_TASK_REPORTS, "luna"), (LINK_SPEECH_QUERIES, "luna"), (LINK_SPEECH_VOICE, "luna"),
                       (LINK_VOICE_OBSERVATIONS, "luna"),
                       (LINK_UI_REQUESTS, "tool_brain")):
        assert links[link]["mutability"] == "governed" and links[link]["enabled"] is False
        assert links[link]["governed_by"] == {"kind": "brain_config", "node": node, "field": "role_enabled"}
    # Slice 06 (L5) : briefing ET parole sont UNE arête de Speech vers Voice ; Task ne parle pas à Voice.
    speech = links[LINK_SPEECH_VOICE]
    assert speech["source"]["node"] == "luna" and speech["target"]["node"] == "voice" and speech["channel"] == "speech"
    assert "briefe" in speech["purpose"]
    assert "core.context->voice.context" not in links and "luna.publications->core.publications" not in links
    # La parole historique de Core est le repli : gouvernée par Speech, jamais une arête verrouillée normale.
    legacy = links[LINK_CORE_SPEECH]
    assert legacy["mutability"] == "governed" and legacy["governed_by"]["node"] == "luna" and legacy["enabled"] is False
    assert links[LINK_VOICE_OBSERVATIONS]["binding"] == "fixed:maestro.observations"
    # Duplex contenu : la voix délègue toujours au PA, le réglage enregistré n'est ni lu ni un interrupteur.
    assert links["voice.delegate->core.request"]["mutability"] == "required_locked"
    # Slice 07 : le CLI local n'est pas démarré en mode assistant -- aucun second chemin d'exécution à côté du PA.
    assert nodes["subagents"]["state"] == "inactive" and "missions déléguées" in nodes["subagents"]["state_reason"]
    assert links["core.agents->subagents.spawn"]["enabled"] is False


def test_without_the_slice_03_bridge_no_speech_voice_link_is_drawn(tmp_path, speech_bridge):
    speech_bridge.absent()
    ids = {c.id for c in _graph(tmp_path, ASSISTANT).snapshot().connections}
    assert LINK_TASK_REPORTS in ids and LINK_UI_REQUESTS in ids
    assert not {LINK_SPEECH_VOICE, LINK_VOICE_OBSERVATIONS} & ids
    assert LINK_SPEECH_QUERIES in ids and LINK_CORE_SPEECH in ids  # sans pont, Speech ne joint pas Voice : repli visible


def test_local_mode_graph_is_unchanged(tmp_path):
    local = _graph(tmp_path, {}).snapshot()
    assert all("brain_role" not in (n.details or {}) for n in local.nodes)
    assert [n.label for n in local.nodes if n.id in ("core", "tool_brain")] == ["Core Brain", "Tool Brain"]
    assert not {LINK_TASK_REPORTS, LINK_SPEECH_QUERIES, LINK_SPEECH_VOICE, LINK_UI_REQUESTS,
                LINK_VOICE_OBSERVATIONS} & {c.id for c in local.connections}
    assert local.revision != _graph(tmp_path, ASSISTANT).snapshot().revision
    assert next(n for n in local.nodes if n.id == "subagents").state.value == "active"


# ------------------------------------------------------------------ overlay


def test_the_overlay_sets_each_role_node_from_the_symphonia_read(tmp_path):
    snap = _graph(tmp_path, ASSISTANT).snapshot().to_dict()
    out = overlay_brains(snap, brains_read())
    nodes = {n["id"]: n for n in out["nodes"]}
    assert nodes["luna"]["state"] == "active" and "Speech Brain" in nodes["luna"]["state_reason"]
    assert nodes["core"]["details"]["brain"]["display_name"] == "Alfred"
    assert nodes["tool_brain"]["state"] == "inactive"
    assert "Aucun agent de Symphonia" in nodes["tool_brain"]["state_reason"]
    assert "l’écran reste à Maestro" in nodes["tool_brain"]["state_reason"]
    links = {c["id"]: c for c in out["connections"]}
    assert links[LINK_TASK_REPORTS]["enabled"] is True
    assert links[LINK_SPEECH_QUERIES]["enabled"] is True and links[LINK_SPEECH_VOICE]["enabled"] is True
    assert links[LINK_VOICE_OBSERVATIONS]["enabled"] is True
    assert links[LINK_CORE_SPEECH]["fallback"] is False and links[LINK_CORE_SPEECH]["label"] == "réponse directe"  # F2
    assert links[LINK_SPEECH_VOICE]["label"] == "briefing · parole" and links[LINK_TASK_REPORTS]["label"] == "comptes rendus"
    assert links[LINK_SPEECH_QUERIES]["label"] == "interrogation · réponse"
    nodes = {n["id"]: n for n in out["nodes"]}
    assert nodes["core"]["details"]["brain"]["flow_words"] == "Rend compte à Speech."
    assert nodes["luna"]["details"]["brain"]["decision_words"] == "a briefé en silence"
    assert nodes["luna"]["details"]["brain"]["hop_ms"] == 1840
    assert links[LINK_UI_REQUESTS]["enabled"] is False
    assert out["maestro_brains"] == {"status": "ok"}


def test_an_unavailable_role_says_why_in_plain_words(tmp_path):
    read = brains_read()
    ui = read["brains"][3]
    ui.update(agent_key="ui_brain", display_name="UI Brain", state="unavailable",
              degraded_reason="maestro_session_absent", fallback="no_ui_brain", source="assignment")
    nodes = {n["id"]: n for n in overlay_brains(_graph(tmp_path, ASSISTANT).snapshot().to_dict(), read)["nodes"]}
    assert nodes["tool_brain"]["state"] == "unavailable"
    assert nodes["tool_brain"]["state_reason"].startswith("Aucun écran Maestro n’est connecté")


def test_unreadable_roles_make_every_role_node_unavailable_never_guessed(tmp_path):
    out = overlay_brains(_graph(tmp_path, ASSISTANT).snapshot().to_dict(), None,
                         problem=("maestro_brains_unreachable", "Symphonia n’a pas répondu."))
    nodes = {n["id"]: n for n in out["nodes"]}
    assert {nodes[i]["state"] for i in ("luna", "core", "tool_brain")} == {"unavailable"}
    assert nodes["luna"]["state_reason"] == "Symphonia n’a pas répondu."
    assert out["maestro_brains"]["status"] == "unavailable" and out["maestro_brains"]["code"] == "maestro_brains_unreachable"
    assert not any(c["enabled"] for c in out["connections"] if c["id"] in (LINK_TASK_REPORTS, LINK_UI_REQUESTS))
    assert not {c["id"] for c in out["connections"]} & {LINK_TASK_REPORTS, LINK_SPEECH_QUERIES, LINK_SPEECH_VOICE,
                                                         LINK_VOICE_OBSERVATIONS}  # aucun chemin de Speech supposé


@pytest.mark.parametrize(("payload", "node", "links", "tone"), [
    ({"role": "speech", "phase": "woken", "trigger": "event"}, "luna", [LINK_TASK_REPORTS], "ok"),
    ({"role": "speech", "phase": "completed", "outcome": "published_speak"}, "luna",
     [LINK_SPEECH_VOICE], "ok"),
    ({"role": "speech", "phase": "completed", "outcome": "published_silent_context"}, "luna",
     [LINK_SPEECH_VOICE], "ok"),
    ({"role": "task", "phase": "completed", "trigger": "direct_turn", "outcome": "reported_completed"}, "core",
     [LINK_TASK_REPORTS], "ok"),
    ({"role": "task", "phase": "completed", "trigger": "direct_turn", "outcome": "reported_progress"}, "core",
     [LINK_TASK_REPORTS], "ok"),
    ({"role": "speech", "phase": "started", "trigger": "ask_task"}, "luna", [LINK_SPEECH_QUERIES], "ok"),
    ({"role": "task", "phase": "completed", "trigger": "speech_query"}, "core", [LINK_SPEECH_QUERIES], "ok"),
    ({"role": "speech", "phase": "noop", "reason_code": "speech_deadline"}, "luna", [LINK_SPEECH_VOICE], "warn"),
    ({"role": "speech", "phase": "failed", "error_code": "speech_deadline"}, "luna", [], "bad"),
    ({"role": "speech", "phase": "started", "trigger": "voice_observation"}, "luna", [LINK_VOICE_OBSERVATIONS], "ok"),
    ({"role": "speech", "phase": "completed", "outcome": "ignored"}, "luna", [], "ok"),
    ({"role": "ui", "phase": "started", "trigger": "event"}, "tool_brain", [LINK_UI_REQUESTS], "ok"),
    ({"role": "task", "phase": "failed", "error_code": "x_failed"}, "core", [], "bad"),
    ({"role": "speech", "phase": "noop", "reason_code": "already_known_by_user"}, "luna", [], "quiet"),
])
def test_activity_targets_name_the_node_and_the_link_a_step_travelled(payload, node, links, tone):
    activity = BrainActivity.from_payload({"activity_id": "bact_1", "event": f"maestro_brain.{payload['phase']}",
                                           "at": "2026-12-09T10:00:00Z", **payload})
    present = {LINK_TASK_REPORTS, LINK_SPEECH_QUERIES, LINK_SPEECH_VOICE, LINK_UI_REQUESTS, LINK_CORE_SPEECH,
               LINK_VOICE_OBSERVATIONS}
    assert activity_targets(activity, present) == {"node": node, "connections": links, "tone": tone}
    assert activity_targets(activity, set())["connections"] == []


def test_agent_editor_url_is_the_canonical_symphonia_agents_route():
    assert agent_editor_url(ORIGIN, "speech brain/1") == ORIGIN + "/agents/speech%20brain%2F1"
    assert agent_editor_url(None, "x") is None and agent_editor_url(ORIGIN, None) is None


# ------------------------------------------------------------------ Core : relais sur la connexion authentifiée


class FakeConnection:
    def __init__(self, answers: dict) -> None:
        self.answers, self.calls, self.refreshed = answers, [], 0

    async def call(self, method, path, *, operation, json_body=None, params=None, timeout_s=None):
        self.calls.append((method, path, json_body, params))
        answer = self.answers[(method, path)]
        if isinstance(answer, Exception):
            raise answer
        return deepcopy(answer)

    async def refresh_brains(self):
        self.refreshed += 1


def _refused(code: str, status: int | None, *, transport: bool = False) -> SymphoniaCallError:
    return SymphoniaCallError("op", code, reaction=RefusalReaction.DEGRADE, reason=DegradedReason.SYMPHONIA_ERROR,
                              status=status, transport=transport)


async def test_core_reads_validates_and_writes_then_refreshes_the_ui_publication():
    conn = FakeConnection({("GET", "/api/maestro/brains"): brains_read(),
                           ("PUT", "/api/maestro/brains/ui"): {"ok": True, "brain": brains_read()["brains"][3],
                                                               "changed": True}})
    roles = SymphoniaBrainRoles(conn)
    assert (await roles.read())["brains"][1]["agent_key"] == "speech_brain"
    answer = await roles.update("ui", {"agent_id": "ui_brain"})
    assert answer["changed"] is True and conn.calls[-1] == ("PUT", "/api/maestro/brains/ui", {"agent_id": "ui_brain"}, None)
    assert conn.refreshed == 1


@pytest.mark.parametrize(("error", "code", "status"), [
    (_refused("brain_agent_not_found", 404), "brain_agent_not_found", 404),
    (_refused("maestro_no_session_cookie", None), "maestro_brains_not_connected", 503),
    (_refused("symphonia_transport_failed", None, transport=True), "maestro_brains_unreachable", 503),
])
async def test_core_relays_a_refusal_with_its_code_and_status(error, code, status):
    roles = SymphoniaBrainRoles(FakeConnection({("PUT", "/api/maestro/brains/speech"): error}))
    with pytest.raises(BrainRolesRefused) as caught:
        await roles.update("speech", {"agent_id": "nobody"})
    assert (caught.value.code, caught.value.status) == (code, status) and caught.value.message


async def test_core_relays_symphonias_own_refusal_sentence_and_falls_back_to_its_table_without_one():
    from jarvis.domain.maestro_brain_graph import refusal_words
    from jarvis.domain.symphonia_assistant import refusal_from_payload

    said = "Cet agent n'a pas le module events : il ne peut pas être réveillé par un événement."
    payload = {"ok": False, "error": {"code": "brain_agent_missing_module", "message": f"  {said}\n "}}
    error = SymphoniaCallError.from_refusal("brains.update", refusal_from_payload(409, payload))
    assert error.message == said and said not in str(error)  # the sentence never enters the logs
    roles = SymphoniaBrainRoles(FakeConnection({("PUT", "/api/maestro/brains/speech"): error}))
    with pytest.raises(BrainRolesRefused) as caught:
        await roles.update("speech", {"agent_id": "nobody"})
    assert (caught.value.code, caught.value.status, caught.value.message) == ("brain_agent_missing_module", 409, said)
    silent = SymphoniaCallError.from_refusal("brains.update", refusal_from_payload(404, {"code": "brain_agent_not_found"}))
    roles = SymphoniaBrainRoles(FakeConnection({("PUT", "/api/maestro/brains/speech"): silent}))
    with pytest.raises(BrainRolesRefused) as caught:
        await roles.update("speech", {"agent_id": "nobody"})
    assert caught.value.message == refusal_words("brain_agent_not_found")


async def test_core_refuses_voice_unknown_roles_and_unknown_fields_before_calling_symphonia():
    conn = FakeConnection({})
    roles = SymphoniaBrainRoles(conn)
    for role, body, code in (("voice", {"enabled": False}, "brain_role_not_configurable"),
                             ("router", {"enabled": False}, "brain_role_unknown"),
                             ("task", {"enabled": False}, "maestro_brains_request_invalid")):
        with pytest.raises(BrainRolesRefused) as caught:
            await roles.update(role, body)
        assert caught.value.code == code
    assert conn.calls == []


async def test_core_reads_the_activity_feed_and_says_when_symphonia_has_none():
    step = json.loads((FIXTURES / "maestro_brains" / "brain_activity.json").read_text(encoding="utf-8"))[0]
    conn = FakeConnection({("GET", "/api/maestro/brains/activity"): {"ok": True, "activities": [step],
                                                                     "latest": step["activity_id"], "reset": False}})
    feed = await SymphoniaBrainRoles(conn).activity("bact_0")
    assert feed["count"] == 1 and conn.calls[-1][3] == {"after": "bact_0"}
    old = SymphoniaBrainRoles(FakeConnection({("GET", "/api/maestro/brains/activity"): _refused("not_found", 404)}))
    with pytest.raises(BrainRolesRefused) as caught:
        await old.activity(None)
    assert caught.value.code == "maestro_brain_activity_unsupported" and caught.value.status == 501


async def test_core_routes_answer_local_mode_and_relay_a_read():
    for roles, status in ((None, 409), (SymphoniaBrainRoles(FakeConnection({("GET", "/api/maestro/brains"): brains_read()})), 200)):
        app = web.Application()
        app.add_routes(MaestroBrainProtocolRoutes(roles).routes())
        async with TestClient(TestServer(app)) as client:
            response = await client.get("/v1/maestro/brains")
            body = await response.json()
            assert response.status == status
            assert (body["error"]["code"] == "maestro_brains_local_mode") if status == 409 else body["ok"] is True


# ------------------------------------------------------------------ Control Center : graphe, fil, fenêtre du cerveau


async def _client(tmp_path: Path, brains) -> TestClient:
    graph = _graph(tmp_path, ASSISTANT)
    service = BrainConfigService(graph, environ=ASSISTANT, brains=brains)
    app = web.Application()
    app.add_routes([*ArchitectureGraphRoutes(graph, ArchitectureLayoutStore(tmp_path), brains=brains).routes(),
                    *BrainConfigRoutes(service).routes(),
                    *MaestroBrainsRoutes(brains, connection_ids=lambda: {c.id for c in graph.snapshot().connections}).routes()])
    client = TestClient(TestServer(app))
    await client.start_server()
    return client


async def test_the_served_graph_carries_the_roles_and_degrades_explicitly(tmp_path):
    client = await _client(tmp_path, FakeBrains())
    try:
        snap = await (await client.get("/api/architecture")).json()
        assert snap["maestro_brains"] == {"status": "ok", "symphonia_origin": ORIGIN}
        luna = next(n for n in snap["nodes"] if n["id"] == "luna")
        assert luna["state"] == "active" and luna["details"]["brain"]["state_words"] == "lié"
    finally:
        await client.close()
    client = await _client(tmp_path, FakeBrains(refuse=MaestroBrainsUnavailable(
        "maestro_brains_core_unreachable", 503, "Core est injoignable.")))
    try:
        snap = await (await client.get("/api/architecture")).json()
        assert snap["maestro_brains"]["status"] == "unavailable"
        assert next(n for n in snap["nodes"] if n["id"] == "tool_brain")["state_reason"] == "Core est injoignable."
    finally:
        await client.close()


async def test_the_activity_feed_names_the_graph_elements_each_step_travelled(tmp_path):
    brains = FakeBrains()
    brains.feed = {"ok": True, "latest": "bact_2", "reset": False, "count": 1, "activities": [
        {"activity_id": "bact_2", "event": "maestro_brain.woken", "role": "ui", "phase": "woken",
         "at": "2026-12-09T10:00:00Z", "trigger": "event"}]}
    client = await _client(tmp_path, brains)
    try:
        feed = await (await client.get("/api/maestro/brains/activity?after=bact_1")).json()
    finally:
        await client.close()
    assert feed["latest"] == "bact_2"
    assert feed["activities"][0]["targets"] == {"node": "tool_brain", "connections": [LINK_UI_REQUESTS], "tone": "ok"}


async def test_the_brain_window_shows_the_symphonia_role_and_its_declared_settings(tmp_path):
    brains = FakeBrains()
    client = await _client(tmp_path, brains)
    try:
        speech = await (await client.get("/api/brains/luna/config")).json()
        ui = await (await client.get("/api/brains/tool_brain/config")).json()
        task = await (await client.get("/api/brains/core/config")).json()
    finally:
        await client.close()
    sym = speech["symphonia"]
    assert sym["status"] == "ok" and sym["role"] == "speech" and sym["editor_url"] == ORIGIN + "/agents/speech_brain"
    fields = speech["fields"]
    assert "model" not in fields and "instructions" not in fields  # Speech n'est pas Luna : rien du Front Brain
    assert fields["agent"]["value"] == "speech_brain" and fields["agent"]["editable"] is True
    off = next(c for c in fields["agent"]["choices"] if c["value"] == "old_helper")
    assert off["available"] is False and off["reason"]  # montré, jamais caché : Symphonia dit pourquoi
    assert fields["role_enabled"]["value"] == "on" and fields["rebrief_max_items"]["value"] == 12
    assert {"max_mutations_per_run", "preferred_forms", "role_enabled"} <= set(ui["fields"])
    assert ui["fields"]["preferred_forms"]["max_items"] == 4 and "activation" in ui["fields"]  # Tool Brain local gardé
    assert "role_enabled" not in task["fields"] and task["fields"]["agent"]["value"] == "alfred_2"
    assert task["fields"]["provider"]["editable"] in (True, False)  # champs locaux de Core inchangés


async def test_binding_and_switching_a_role_go_to_symphonia_and_come_back_as_read(tmp_path):
    brains = FakeBrains()
    client = await _client(tmp_path, brains)
    try:
        ui = await (await client.get("/api/brains/tool_brain/config")).json()
        bound = await client.patch("/api/brains/tool_brain/config",
                                   json={"base_revision": ui["revision"], "symphonia": {"agent_id": "ui_brain"}})
        body = await bound.json()
        assert bound.status == 200 and body["applies"] == "live"
        assert body["config"]["symphonia"]["state"] == "bound" and body["config"]["fields"]["agent"]["value"] == "ui_brain"
        stale = await client.patch("/api/brains/tool_brain/config",
                                   json={"base_revision": ui["revision"], "symphonia": {"enabled": False}})
        assert stale.status == 409 and (await stale.json())["code"] == "brain_config_revision_stale"
        off = await client.patch("/api/brains/tool_brain/config", json={
            "base_revision": body["config"]["revision"],
            "symphonia": {"enabled": False, "settings": {"max_mutations_per_run": 4}}})
        assert off.status == 200 and (await off.json())["config"]["symphonia"]["state"] == "disabled"
        graph = await (await client.get("/api/architecture")).json()
        assert next(n for n in graph["nodes"] if n["id"] == "tool_brain")["state"] == "inactive"
    finally:
        await client.close()
    assert brains.updates == [("ui", {"agent_id": "ui_brain"}),
                              ("ui", {"enabled": False, "settings": {"max_mutations_per_run": 4}})]


async def test_a_bound_ui_role_locks_the_local_tool_brain_settings_in_its_window(tmp_path):
    """Slice 07 (one screen owner): while UI is bound in Symphonia, the local Tool Brain decider is off the path, so its
    model / activation / instructions are shown locked with the reason -- never offered as if they still decided."""
    from jarvis.runtime.brain_config import UI_BOUND_LOCAL_REASON

    brains = FakeBrains()
    client = await _client(tmp_path, brains)
    try:
        ui = await (await client.get("/api/brains/tool_brain/config")).json()
        assert ui["fields"]["model"]["editable"] is True  # unbound: the local Tool Brain may still act
        bound = await (await client.patch("/api/brains/tool_brain/config", json={
            "base_revision": ui["revision"], "symphonia": {"agent_id": "ui_brain"}})).json()
        fields = bound["config"]["fields"]
        for key in ("model", "activation", "instructions"):
            assert fields[key]["editable"] is False and fields[key]["reason"] == UI_BOUND_LOCAL_REASON
        assert fields["agent"]["editable"] is True and fields["role_enabled"]["editable"] is True
        refused = await client.patch("/api/brains/tool_brain/config", json={
            "base_revision": bound["config"]["revision"], "model": "sonnet"})
        assert refused.status == 423 and (await refused.json())["code"] == "brain_config_field_locked"
        off = await (await client.patch("/api/brains/tool_brain/config", json={
            "base_revision": bound["config"]["revision"], "symphonia": {"enabled": False}})).json()
        assert off["config"]["fields"]["model"]["editable"] is True  # role off: the local Tool Brain is back
    finally:
        await client.close()


async def test_a_symphonia_refusal_keeps_its_code_and_status_and_task_cannot_be_switched_off(tmp_path):
    brains = FakeBrains()
    client = await _client(tmp_path, brains)
    try:
        task = await (await client.get("/api/brains/core/config")).json()
        off = await client.patch("/api/brains/core/config",
                                 json={"base_revision": task["revision"], "symphonia": {"enabled": False}})
        assert off.status == 422 and (await off.json())["code"] == "brain_config_field_unsupported"
        brains.refuse = MaestroBrainsUnavailable("maestro_brains_core_unreachable", 503, "Core est injoignable.")
        down = await (await client.get("/api/brains/core/config")).json()
        assert down["symphonia"]["status"] == "unavailable" and down["fields"]["agent"]["editable"] is False
        refused = await client.patch("/api/brains/core/config",
                                     json={"base_revision": down["revision"], "symphonia": {"agent_id": "old_helper"}})
        body = await refused.json()
        assert refused.status == 503 and body["code"] == "brain_config_symphonia_unavailable"
        assert body["reason"] == "Core est injoignable."
    finally:
        await client.close()
    assert brains.updates == []


async def test_a_symphonia_write_refusal_passes_through_with_its_own_code(tmp_path):
    brains = FakeBrains()
    client = await _client(tmp_path, brains)
    try:
        speech = await (await client.get("/api/brains/luna/config")).json()

        async def refuse(role, body):
            raise MaestroBrainsUnavailable("brain_agent_unavailable", 409, "Cet agent est désactivé.")

        brains.update = refuse
        refused = await client.patch("/api/brains/luna/config",
                                     json={"base_revision": speech["revision"], "symphonia": {"agent_id": "old_helper"}})
        body = await refused.json()
    finally:
        await client.close()
    assert refused.status == 409 and body["code"] == "brain_agent_unavailable" and body["reason"] == "Cet agent est désactivé."
    assert body["config"]["symphonia"]["agent_key"] == "speech_brain"  # rien n'a changé, relu


def test_brain_config_error_keeps_a_relayed_status():
    error = BrainConfigError("brain_agent_not_found", "x")
    error.status = 404
    assert error.status == 404


async def test_the_role_window_fixtures_are_produced_by_the_service(tmp_path):
    """`tests/fixtures/brain_config_{speech,ui}_assistant.json` : la fenêtre du cerveau en mode assistant, telle que le
    service la sert (Speech lié, UI sans agent). `JARVIS_WRITE_BRAIN_CONFIG_FIXTURES=1` les réécrit."""

    service = BrainConfigService(_graph(tmp_path, ASSISTANT), environ=ASSISTANT, brains=FakeBrains())
    for brain_id, name in (("luna", "speech"), ("tool_brain", "ui")):
        produced = await service.describe(brain_id)
        path = FIXTURES / f"brain_config_{name}_assistant.json"
        if os.environ.get("JARVIS_WRITE_BRAIN_CONFIG_FIXTURES") == "1":
            path.write_text(json.dumps(produced, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        assert json.loads(path.read_text(encoding="utf-8")) == produced, f"{path.name} à régénérer"


async def test_the_assistant_graph_fixture_is_served_by_the_routes(tmp_path):
    """`tests/fixtures/architecture_snapshot_assistant.json` : le graphe que la page reçoit en mode assistant (rôles
    posés, lien vers l'éditeur de l'agent). `JARVIS_WRITE_ARCHITECTURE_FIXTURES=1` le réécrit."""

    client = await _client(tmp_path, FakeBrains())
    try:
        produced = await (await client.get("/api/architecture")).json()
    finally:
        await client.close()
    path = FIXTURES / "architecture_snapshot_assistant.json"
    if os.environ.get("JARVIS_WRITE_ARCHITECTURE_FIXTURES") == "1":
        path.write_text(json.dumps(produced, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    assert json.loads(path.read_text(encoding="utf-8")) == produced, f"{path.name} à régénérer"


# ------------------------------------------------------------------ graphe des états (Slice 06, L5 / L7)

_EDGE_KIND = {LINK_TASK_REPORTS: "reports", LINK_SPEECH_QUERIES: "queries", LINK_SPEECH_VOICE: "briefing",
              LINK_VOICE_OBSERVATIONS: "observations", LINK_UI_REQUESTS: "ui_requests", LINK_CORE_SPEECH: "legacy_speech",
              "voice.delegate->core.request": "delegation"}
_ROLE_ORDER = {"luna": "speech", "core": "task", "tool_brain": "ui"}


def _drawn_edges(out: dict) -> set[str]:
    """Les arêtes que la page dessine pour ce graphe (allumées ou non) : même vocabulaire que la fixture partagée."""

    return {("direct_answer" if c["id"] == LINK_CORE_SPEECH and c.get("fallback") is False else _EDGE_KIND[c["id"]])
            for c in out["connections"] if c["id"] in _EDGE_KIND}


@pytest.mark.parametrize("name", ["speech_bound", "speech_unbound", "speech_unavailable"])
def test_the_drawn_edges_are_the_ones_of_the_shared_graph_state_fixture(tmp_path, name):
    from jarvis.domain.maestro_brains import validate_graph_state

    fixture = validate_graph_state(json.loads((FIXTURES / "maestro_brains" / "maestro_graph_states.json").read_text(
        encoding="utf-8"))[name])
    read = brains_read()
    for brain in read["brains"]:
        if brain["role"] == "speech":
            brain["state"] = fixture["speech_state"]
            if fixture["speech_state"] != "bound":
                brain.update(enabled=fixture["speech_state"] != "disabled", degraded_reason=None, last_activity=None)
                if fixture["speech_state"] == "unbound":
                    brain.update(agent_key=None, display_name="", source="none")
                brain["fallback"] = "legacy_announcements"
                if fixture["speech_state"] == "unavailable":
                    brain["degraded_reason"] = "agent_not_found"
    out = overlay_brains(_graph(tmp_path, ASSISTANT).snapshot().to_dict(), read)
    expected = {edge["kind"] for edge in fixture["edges"]}
    # Le graphe réel n'a pas de relai UI bouclé ici : les arêtes de la fixture sont un sous-ensemble de celles dessinées.
    assert _drawn_edges(out) == expected
    task_to_voice = [c for c in out["connections"] if c["source"]["node"] == "core" and c["target"]["node"] == "voice"
                     and c["channel"] == "speech"]
    if fixture["speech_state"] == "bound":
        # F2 (maestro-fluid-conversation): bound, the Task -> Voice edge is the direct answer, a normal link.
        assert [c["id"] for c in task_to_voice] == [LINK_CORE_SPEECH]
        assert task_to_voice[0]["fallback"] is False and task_to_voice[0]["label"] == "réponse directe"
    else:
        assert [c["id"] for c in task_to_voice] == [LINK_CORE_SPEECH]
        assert task_to_voice[0]["fallback"] is True and task_to_voice[0]["enabled"] is True
        assert LINK_SPEECH_VOICE not in {c["id"] for c in out["connections"] if c.get("enabled")}
        assert next(n for n in out["nodes"] if n["id"] == "core")["details"]["brain"]["flow_words"].startswith("Parle")


def test_unreadable_roles_never_light_the_fallback_edge(tmp_path):
    out = overlay_brains(_graph(tmp_path, ASSISTANT).snapshot().to_dict(), None,
                         problem=("maestro_brains_unreachable", "Symphonia n’a pas répondu."))
    legacy = next(c for c in out["connections"] if c["id"] == LINK_CORE_SPEECH)
    assert legacy["fallback"] is True and legacy["enabled"] is False


def test_the_speech_decision_and_hop_come_from_the_marks_of_its_last_activity():
    from jarvis.domain.maestro_brain_graph import speech_activity_words

    last = {"outcome": "published_speak", "duration_ms": 9, "marks": {"T3": "2026-12-10T09:30:12Z",
                                                                         "T5": "2026-12-10T09:30:16Z"}}
    assert speech_activity_words(last) == {"decision_words": "a parlé", "hop_ms": 4000}
    assert speech_activity_words({"reason_code": "speech_deadline", "duration_ms": 12000}) == {
        "decision_words": "délai tenu : parole de repli", "hop_ms": 12000}
    assert speech_activity_words(None) == {}


async def test_the_unbound_speech_graph_fixture_is_served_by_the_routes(tmp_path):
    """`tests/fixtures/architecture_snapshot_assistant_unbound.json` : Speech sans agent -- aucune arête de Speech, la
    parole historique de Task vers Voice dessinée comme repli. `JARVIS_WRITE_ARCHITECTURE_FIXTURES=1` le réécrit."""

    read = brains_read()
    speech = next(item for item in read["brains"] if item["role"] == "speech")
    speech.update(agent_key=None, display_name="", state="unbound", fallback="legacy_announcements", source="none",
                  last_activity=None)
    client = await _client(tmp_path, FakeBrains(read))
    try:
        produced = await (await client.get("/api/architecture")).json()
    finally:
        await client.close()
    ids = {c["id"] for c in produced["connections"]}
    assert LINK_CORE_SPEECH in ids and not {LINK_TASK_REPORTS, LINK_SPEECH_QUERIES, LINK_SPEECH_VOICE} & ids
    path = FIXTURES / "architecture_snapshot_assistant_unbound.json"
    if os.environ.get("JARVIS_WRITE_ARCHITECTURE_FIXTURES") == "1":
        path.write_text(json.dumps(produced, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    assert json.loads(path.read_text(encoding="utf-8")) == produced, f"{path.name} à régénérer"
