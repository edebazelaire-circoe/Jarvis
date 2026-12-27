"""L'identité de Maestro détenue par Symphonia : contrat lu, migration des valeurs locales, repli dans le processus.

Faux Symphonia en mémoire (`tests/support_maestro_identity.py`), aucun réseau.
"""

from __future__ import annotations

import json

import pytest

from jarvis.adapters.symphonia_brain import SymphoniaCallError
from jarvis.adapters.symphonia_identity import SymphoniaIdentity
from jarvis.domain import live_prompt
from jarvis.domain.maestro_identity import MaestroIdentity, MaestroIdentityUnavailable
from jarvis.protocol.client import CoreProtocolError
from jarvis.runtime import voice_profiles as vp
from jarvis.runtime.maestro_identity_client import MaestroIdentityClient
from jarvis.runtime.maestro_identity_local import BACKUP_PREFIX, LocalIdentityStore
from jarvis.runtime.prompt_catalog import default_prompt_registry
from tests import support_maestro_identity as fake

CUSTOM = "voice_68e9c2b1a7f0"
PROFILE = vp.VoiceProfile(CUSTOM, "Comédie", vp.DEMO_VOICE_DESCRIPTION, 1765000000)
ADDITION = "Parlez plus lentement."


def write_local(root, **values) -> None:
    (root / "control-center-settings.json").write_text(json.dumps(values), encoding="utf-8")


def read_local(root) -> dict:
    return json.loads((root / "control-center-settings.json").read_text(encoding="utf-8"))


def local_values() -> dict:
    revision = default_prompt_registry().require("live.duplex.addition").default_revision
    return {"live_voice": CUSTOM, "live_voice_previous": "ash", "custom_voices": [PROFILE.to_settings()],
            "prompt_overrides": {"schema_version": 1, "overrides": {
                "live.duplex.addition": {"base_revision": revision, "text": ADDITION}}},
            "manual_wake_key": "f9"}


def backups(root) -> list[dict]:
    return [json.loads(path.read_text(encoding="utf-8")) for path in root.glob(BACKUP_PREFIX + "*.json")]


def relay(root, connection) -> SymphoniaIdentity:
    return SymphoniaIdentity(connection, LocalIdentityStore(root))


def failure(status: int, code: str, *, transport: bool = False) -> SymphoniaCallError:
    return SymphoniaCallError("identity", code, reaction=None, reason=None, status=None if transport else status,
                              transport=transport)


def test_jarvis_carries_no_maestro_rules_of_its_own():
    assert not hasattr(live_prompt, "MAESTRO_LIVE_OPERATING_RULES") and not hasattr(live_prompt, "MAESTRO_LIVE_PROMPT_ID")
    assert not [item for item in default_prompt_registry().describe() if item.prompt_id == "live.assistant.instructions"]


def test_the_note_follows_only_its_own_voice():
    identity = fake.identity(addition=ADDITION, live_voice=CUSTOM, custom_voices=[PROFILE.to_payload()])
    assert "Interprétation vocale" in identity.instructions_for(CUSTOM)
    assert identity.instructions_for("marin") == f"{fake.RULES}\n{ADDITION}"
    assert identity.fallback_voice == "marin" and ADDITION not in repr(identity)


def test_an_answer_outside_the_contract_is_refused():
    broken = fake.payload()
    broken["identity"]["session"]["instructions"] = ""
    with pytest.raises(ValueError):
        MaestroIdentity.from_payload(broken)


async def test_the_local_values_are_imported_before_any_write_then_retired_with_a_backup(tmp_path):
    write_local(tmp_path, **local_values())
    connection = fake.FakeSymphoniaConnection()
    await relay(tmp_path, connection).update({"live_voice": "sage"})

    assert [method for method, _, _ in connection.calls] == ["GET", "POST", "PUT"]
    imported = connection.calls[1][2]
    assert imported == {"addition": ADDITION, "custom_voices": [PROFILE.to_payload()], "live_voice": CUSTOM,
                        "previous_voice": "ash"}
    left = read_local(tmp_path)
    assert not {"live_voice", "live_voice_previous", "custom_voices"} & set(left) and left["manual_wake_key"] == "f9"
    assert left["prompt_overrides"]["overrides"] == {}
    (backup,) = backups(tmp_path)
    assert backup["values"]["live_voice"] == CUSTOM and backup["values"]["custom_voices"] == [PROFILE.to_settings()]
    assert backup["values"]["prompt_overrides.live.duplex.addition"]["text"] == ADDITION


async def test_without_an_explicit_live_voice_the_shared_voice_the_pc_uses_is_imported(tmp_path):
    write_local(tmp_path, voice_stack_settings={"openai_realtime": {"voice": "ash"}})
    connection = fake.FakeSymphoniaConnection()
    await relay(tmp_path, connection).read()
    assert connection.calls[1][2]["live_voice"] == "ash" and backups(tmp_path) == []


async def test_already_held_retires_the_local_values_without_overwriting(tmp_path):
    write_local(tmp_path, **local_values())
    connection = fake.FakeSymphoniaConnection(held=True, live_voice="sage")
    payload = await relay(tmp_path, connection).read()
    assert [method for method, _, _ in connection.calls] == ["GET"]
    assert payload["identity"]["live_voice"] == "sage" and "live_voice" not in read_local(tmp_path)
    assert len(backups(tmp_path)) == 1


async def test_a_409_between_read_and_import_counts_as_already_held(tmp_path):
    write_local(tmp_path, **local_values())
    connection = fake.FakeSymphoniaConnection()
    connection.failures[("POST", "/api/maestro/identity/import")] = failure(409, "maestro_identity_already_held")
    payload = await relay(tmp_path, connection).read()
    assert "migration_error" not in payload and "live_voice" not in read_local(tmp_path) and len(backups(tmp_path)) == 1


async def test_a_refused_import_keeps_the_local_values_says_it_and_blocks_writes(tmp_path):
    write_local(tmp_path, **local_values())
    before = read_local(tmp_path)
    connection = fake.FakeSymphoniaConnection()
    connection.failures[("POST", "/api/maestro/identity/import")] = failure(400, "maestro_identity_invalid")
    identity = relay(tmp_path, connection)
    payload = await identity.read()
    assert payload["migration_error"]["code"] == "maestro_identity_invalid"
    with pytest.raises(MaestroIdentityUnavailable) as refused:
        await identity.update({"addition": "x"})
    assert refused.value.code == "maestro_identity_migration_failed"
    assert read_local(tmp_path) == before and backups(tmp_path) == []
    assert "PUT" not in [method for method, _, _ in connection.calls]


@pytest.mark.parametrize("error,code", [
    (failure(503, "symphonia_transport_failed", transport=True), "maestro_identity_unreachable"),
    (failure(404, "not_found"), "maestro_identity_unsupported"),
    (failure(403, "forbidden"), "forbidden"),
])
async def test_unreachable_or_refusing_symphonia_is_said_and_nothing_local_moves(tmp_path, error, code):
    write_local(tmp_path, **local_values())
    connection = fake.FakeSymphoniaConnection()
    connection.failures[("GET", "/api/maestro/identity")] = error
    with pytest.raises(MaestroIdentityUnavailable) as refused:
        await relay(tmp_path, connection).read()
    assert refused.value.code == code and "identité de Maestro" in refused.value.message
    assert "live_voice" in read_local(tmp_path)


async def test_an_identity_read_earlier_is_reused_by_this_process_only():
    answers = [fake.payload(live_voice="sage"), CoreProtocolError(503, "maestro_identity_unreachable", "injoignable")]

    class Core:
        async def maestro_identity(self):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

    client = MaestroIdentityClient.for_core(Core())
    first = await client.current()
    assert await client.current() is first
    answers.append(CoreProtocolError(503, "maestro_identity_unreachable", "injoignable"))
    with pytest.raises(MaestroIdentityUnavailable):
        await MaestroIdentityClient.for_core(Core()).current()


async def test_core_relays_the_identity_over_the_local_protocol():
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from jarvis.protocol.maestro_identity_routes import MaestroIdentityProtocolRoutes

    class Relay:
        async def read(self):
            return fake.payload(live_voice="sage")

        async def update(self, body):
            raise MaestroIdentityUnavailable("live_voice_unknown", 400, "Voix inconnue.")

    for relay_under_test, status in ((Relay(), 200), (None, 409)):
        app = web.Application()
        app.add_routes(MaestroIdentityProtocolRoutes(relay_under_test).routes())
        async with TestClient(TestServer(app)) as client:
            response = await client.get("/v1/maestro/identity")
            assert response.status == status
            refused = await client.put("/v1/maestro/identity", json={"live_voice": "voice_x"})
            assert (await refused.json())["error"]["code"] == (
                "live_voice_unknown" if relay_under_test else "maestro_identity_local_mode")


async def test_the_brain_window_edits_the_addition_in_symphonia(tmp_path, monkeypatch):
    from jarvis.domain.symphonia_assistant import resolve_assistant_mode
    from jarvis.runtime.control_center import ControlCenter

    env = {"JARVIS_ASSISTANT_MODE": "symphonia", "JARVIS_SYMPHONIA_URL": "http://127.0.0.1:9"}
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("JARVIS_VOICE_ARCH", raising=False)
    center = ControlCenter(runtime_root=tmp_path, project_root=tmp_path, assistant=resolve_assistant_mode(environ=env))
    connection = fake.FakeSymphoniaConnection(held=True, addition="Avant.")
    fake.plug_core(center, tmp_path, connection)

    config = await center.brain_config.describe("voice")
    field = config["fields"]["instructions"]
    assert field["value"] == "Avant." and field["editable"] is True and field["effective_revision"] == "3"
    result = await center.brain_config.patch("voice", {"base_revision": config["revision"], "instructions": {
        "text": "Après.", "effective_revision": "3"}})
    assert result["changed"] is True and connection.state["addition"] == "Après."
    assert result["config"]["fields"]["instructions"]["value"] == "Après."
    path = tmp_path / "control-center-settings.json"
    assert "Après." not in (path.read_text(encoding="utf-8") if path.is_file() else "")


def test_the_fallback_voice_gets_the_server_fallback_instructions_and_the_heading_cut_only_without_them():
    voice = {"id": "voice_abc", "name": "N", "description": "timbre grave"}
    wire = fake.payload(live_voice="voice_abc", custom_voices=[voice])
    session = wire["identity"]["session"]
    session["fallback_instructions"] = "SERVIES POUR LA REPRISE"
    served = MaestroIdentity.from_payload(wire)
    assert served.instructions_for("voice_abc") == session["instructions"]
    assert served.instructions_for("marin") == "SERVIES POUR LA REPRISE"
    del session["fallback_instructions"]
    older = MaestroIdentity.from_payload(wire)
    assert older.fallback_instructions_served is False and older.instructions_for("marin") == fake.RULES


async def test_an_older_server_without_fallback_instructions_is_logged():
    from jarvis.runtime.maestro_identity_client import MaestroIdentityClient

    rows: list[str] = []

    class Journal:
        def emit(self, kind, _message, *, level="info", data=None):
            rows.append(kind)

    wire = fake.payload()

    class Core:
        async def maestro_identity(self):
            return wire

    client = MaestroIdentityClient.for_core(Core(), journal=Journal())
    await client.read()
    assert rows == []
    del wire["identity"]["session"]["fallback_instructions"]
    await client.read()
    assert rows == ["voice.identity.fallback_instructions_absent"]


def test_the_recap_frame_is_read_from_the_identity_and_empty_from_an_older_server():
    from jarvis.domain import speech_bridge
    from jarvis.domain.maestro_identity import MaestroIdentity

    wire = fake.payload()
    assert MaestroIdentity.from_payload(wire).opening_recap_frame == fake.RECAP_FRAME
    del wire["identity"]["opening"]["recap_frame"]
    assert MaestroIdentity.from_payload(wire).opening_recap_frame == ""
    assert not hasattr(speech_bridge, "LIVE_OPENING_RECAP_FRAME")
