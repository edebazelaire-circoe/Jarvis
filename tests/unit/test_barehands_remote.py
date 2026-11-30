"""Le flux de la main `barehands.remote` v1, côté serveur (contrat C4 de maestro-hands-welcome-open-pages, Slice 04).

Contrat : `docs/barehands-contracts.md` § 18 ; code : `jarvis/domain/barehands_remote.py` (forme) et
`jarvis/runtime/barehands_remote.py` (époque, anneau, SSE). Ce qui est épinglé ici :

1. **Les fixtures partagées** `tests/fixtures/barehands_remote/*.json` (identiques à l'octet dans Symphonia, que Desktop
   lit) : chaque image s'y relit par la validation, et l'enveloppe que le serveur rebâtit est exactement la fixture.
2. **Un seul écrivain (H5)** : la page du Control Center (Origin de la page + `Sec-Fetch-Site: same-origin`) ; un appel
   sans Origin — le cerveau, le MCP, Core, un agent — est refusé, et aucun module Python ne vise la route d'écriture.
3. **Le flux** : la dernière image à la connexion, chaque image neuve dans un `data:` (≤ 8 KiB), `: keepalive`, un
   `seq` strictement croissant dans une époque neuve par instance ; le compte des lecteurs est dans `/api/status`.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer
import pytest

from jarvis.domain import barehands_remote as vocab
from jarvis.runtime.barehands_remote import BarehandsRemote
from jarvis.runtime.control_center import READ_GUARDED_ROUTES, ControlCenter

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests" / "fixtures" / "barehands_remote"
HOST = "127.0.0.1:8765"
PAGE = {"Host": HOST, "Origin": f"http://{HOST}", "Sec-Fetch-Site": "same-origin"}
DESKTOP = {"Host": HOST}  # le main de Desktop : `node:http`, ni Origin ni Sec-Fetch-*


def fixture_frames() -> list[dict]:
    frames: list[dict] = []
    for path in sorted(FIXTURES.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        frames.extend(data if isinstance(data, list) else [data])
    return frames


def page_frame(payload: dict) -> dict:
    """Ce que la page envoie : l'image sans ce que le serveur pose."""

    return {key: payload[key] for key in ("lifecycle", "target", "hands", "events")}


class Journal:
    def __init__(self) -> None:
        self.rows: list[tuple[str, str, dict]] = []

    def __call__(self, kind: str, message: str, *, level: str = "info", data=None) -> None:  # noqa: ANN001
        del message
        self.rows.append((kind, level, dict(data or {})))

    def kinds(self) -> list[str]:
        return [kind for kind, _, _ in self.rows]


@pytest.fixture
def control(tmp_path, monkeypatch):
    for name in ("OPENAI_API_KEY", "PORCUPINE_ACCESS_KEY", "JARVIS_VOICE_ARCH"):
        monkeypatch.delenv(name, raising=False)
    return ControlCenter(runtime_root=tmp_path, project_root=tmp_path)


# ------------------------------------------------------------------------------------------- la forme (fixtures)


def test_every_shared_fixture_is_a_valid_frame_and_rebuilds_byte_for_byte():
    frames = fixture_frames()
    assert len(frames) == 15, "les sept fixtures de S0 : 3 images seules + 4 séquences (3 + 2 + 4 + 3)"
    for payload in frames:
        assert tuple(payload) == vocab.PAYLOAD_KEYS
        assert payload["schema"] == vocab.SCHEMA and payload["schema_version"] == vocab.SCHEMA_VERSION
        assert payload["epoch"].startswith(vocab.EPOCH_PREFIX) and len(payload["epoch"]) == len("bhr_") + 12
        rebuilt = vocab.envelope(vocab.parse_frame(page_frame(payload)), epoch=payload["epoch"], seq=payload["seq"],
                                 at=payload["at"])
        assert rebuilt == payload
        assert json.dumps(rebuilt) == json.dumps(payload), "même ordre de clés que la fixture"
        assert len(vocab.encode(rebuilt).encode("utf-8")) <= vocab.MAX_FRAME_BYTES


def test_each_sequence_has_strictly_increasing_seq_and_one_epoch():
    for path in sorted(FIXTURES.glob("sequence_*.json")):
        sequence = json.loads(path.read_text(encoding="utf-8"))
        seqs = [frame["seq"] for frame in sequence]
        assert seqs == sorted(set(seqs)), path.name
        assert len({frame["epoch"] for frame in sequence}) == 1, path.name


def test_the_vocabulary_is_the_page_vocabulary():
    page = (ROOT / "jarvis" / "runtime" / "control_center_barehands_remote.js").read_text(encoding="utf-8")
    for name, values in (("LIFECYCLES", vocab.LIFECYCLES), ("TARGETS", vocab.TARGETS), ("PHASES", vocab.PHASES)):
        assert f"{name}=Object.freeze({json.dumps(list(values), separators=(',', ':'))})".replace('"', "'") in page, name
    assert f"MAX_FRAMES_PER_SECOND={vocab.MAX_FRAMES_PER_SECOND}" in page
    assert f"MAX_FRAMES_PER_BATCH={vocab.MAX_FRAMES_PER_BATCH}" in page
    assert f"MAX_EVENTS_PER_FRAME={vocab.MAX_EVENTS_PER_FRAME}" in page
    assert f"FRAMES_ROUTE='{vocab.FRAMES_ROUTE}'" in page


@pytest.mark.parametrize("mutate,where", [
    (lambda f: f.update(extra=1), "champ inconnu"),
    (lambda f: f.pop("events"), "champ absent"),
    (lambda f: f.update(lifecycle="running"), "lifecycle"),
    (lambda f: f.update(target="desktop"), "target"),
    (lambda f: f["hands"][0].update(x=1.2), "dans [0, 1]"),
    (lambda f: f["hands"][0].update(y=float("nan")), "nombre"),
    (lambda f: f["hands"][0].update(slot=True), "slot"),
    (lambda f: f["hands"][0].update(slot=2), "slot"),
    (lambda f: f["hands"][0].update(pressed=1), "booléen"),
    (lambda f: f["hands"].append(dict(f["hands"][0])), "même fente"),
    (lambda f: f["hands"].extend([dict(f["hands"][0], slot=1), dict(f["hands"][0], slot=0)]), "au plus 2"),
    (lambda f: f["events"].append({"phase": "approach", "channel": "primary", "slot": 0, "x": .5, "y": .5,
                                   "intent": "undecided", "t": 1}), "phase"),
    (lambda f: f["events"].append({"phase": "down", "channel": "primary", "slot": 0, "x": .5, "y": .5,
                                   "intent": "click", "t": -1}), "millisecondes"),
    (lambda f: f.update(events=[{"phase": "move", "channel": "primary", "slot": 0, "x": .5, "y": .5,
                                 "intent": "drag", "t": 1}] * 17), "au plus 16"),
])
def test_a_frame_out_of_contract_is_refused_with_its_code(mutate, where):
    frame = page_frame(json.loads((FIXTURES / "frame_hover.json").read_text(encoding="utf-8")))
    mutate(frame)
    with pytest.raises(vocab.RemoteFrameError) as caught:
        vocab.parse_frame(frame)
    assert caught.value.code == vocab.FRAME_INVALID
    assert where in str(caught.value)


@pytest.mark.parametrize("body", [[], {}, {"frames": []}, {"frames": "x"}, {"frames": [], "more": 1},
                                  {"frames": [page_frame(fixture_frames()[0])] * 61}])
def test_a_batch_out_of_contract_is_refused(body):
    with pytest.raises(vocab.RemoteFrameError) as caught:
        vocab.parse_batch(body)
    assert caught.value.code == vocab.BATCH_INVALID


# ------------------------------------------------------------------------------------------- l'anneau


def test_publish_stamps_epoch_seq_and_at_and_keeps_a_bounded_ring():
    journal = Journal()
    hub = BarehandsRemote(emit=journal, clock=lambda: 1764500000.0, ring_size=4)
    assert hub.epoch.startswith("bhr_") and len(hub.epoch) == 16
    assert BarehandsRemote(emit=journal).epoch != hub.epoch, "une époque par instance (un démarrage)"
    assert hub.target() == vocab.TARGET_CONTROL_CENTER and hub.latest() is None
    frames = [vocab.parse_frame(page_frame(frame)) for frame in fixture_frames()]
    published = hub.publish(frames[:3]) + hub.publish(frames[3:6])
    assert [frame["seq"] for frame in published] == [1, 2, 3, 4, 5, 6]
    assert {frame["epoch"] for frame in published} == {hub.epoch}
    assert {frame["at"] for frame in published} == {1764500000000}
    assert [seq for seq, _ in hub.lines_after(0)] == [3, 4, 5, 6], "l'anneau garde les 4 dernières"
    assert [seq for seq, _ in hub.lines_after(5)] == [6]
    assert json.loads(hub.lines_after(5)[0][1]) == published[-1] == hub.latest()
    assert journal.kinds().count("barehands.remote.first_frame") == 1


def test_refusals_are_journaled_without_flooding():
    journal = Journal()
    hub = BarehandsRemote(emit=journal)
    for _ in range(250):
        hub.refused(vocab.FRAME_INVALID, "frame : champ inconnu")
    rows = [row for row in journal.rows if row[0] == "barehands.remote.frames_refused"]
    assert [row[2]["refusals"] for row in rows] == [1, 200]
    assert {row[1] for row in rows} == {"warning"} and {row[2]["code"] for row in rows} == {vocab.FRAME_INVALID}


# ------------------------------------------------------------------------------------------- les routes


def _batch(*payloads: dict) -> dict:
    return {"frames": [page_frame(payload) for payload in payloads]}


async def _next_data(response, timeout: float = 2.0) -> dict:
    """La prochaine image du flux (les commentaires `:` sont sautés)."""

    while True:
        line = await asyncio.wait_for(response.content.readline(), timeout)
        assert line, "le flux s'est fermé"
        text = line.decode("utf-8").rstrip("\n")
        if text.startswith("data: "):
            assert len(line) <= vocab.MAX_FRAME_BYTES + len("data: \n")
            return json.loads(text[len("data: "):])


async def test_only_the_page_writes_frames(control):
    assert vocab.ROUTE_PREFIX in READ_GUARDED_ROUTES
    body = _batch(fixture_frames()[0])
    async with TestClient(TestServer(control._app)) as client:
        accepted = await client.post(vocab.FRAMES_ROUTE, json=body, headers=PAGE)
        assert accepted.status == 200, await accepted.text()
        answer = await accepted.json()
        assert answer == {"ok": True, "accepted": 1, "epoch": control.barehands_remote.epoch, "seq": 1,
                          "remote_consumer": False}
        # Le cerveau, le serveur MCP `jarvis-barehands`, Core, un agent : `aiohttp` / `urllib` sans Origin.
        for headers in (DESKTOP, {"Host": HOST, "Sec-Fetch-Site": "same-origin"},
                        {"Host": HOST, "Origin": f"http://{HOST}"},
                        {"Host": HOST, "Origin": f"http://{HOST}", "Sec-Fetch-Site": "none"}):
            refused = await client.post(vocab.FRAMES_ROUTE, json=body, headers=headers)
            assert refused.status == 403, headers
            assert (await refused.json())["error"]["code"] == vocab.WRITER_REFUSED
            assert refused.headers["X-Jarvis-Error-Code"] == vocab.WRITER_REFUSED
        # Une autre origine, un autre service local, une page inter-sites : refusés plus tôt, par le garde d'origine.
        for headers in ({"Host": HOST, "Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},
                        {"Host": HOST, "Origin": "http://127.0.0.1:3000", "Sec-Fetch-Site": "same-site"},
                        {"Host": "evil.example:8765", "Origin": "http://evil.example:8765",
                         "Sec-Fetch-Site": "same-origin"}):
            refused = await client.post(vocab.FRAMES_ROUTE, json=body, headers=headers)
            assert refused.status == 403, headers
        assert control.barehands_remote.seq == 1, "aucun refus n'a publié d'image"


async def test_a_bad_batch_is_refused_with_its_code_and_publishes_nothing(control):
    async with TestClient(TestServer(control._app)) as client:
        bad = _batch(fixture_frames()[0])
        bad["frames"][0]["hands"][0]["x"] = 2
        for body, code, status in ((bad, vocab.FRAME_INVALID, 400),
                                   ({"frames": []}, vocab.BATCH_INVALID, 400)):
            refused = await client.post(vocab.FRAMES_ROUTE, json=body, headers=PAGE)
            assert refused.status == status
            assert (await refused.json())["error"]["code"] == code
        garbage = await client.post(vocab.FRAMES_ROUTE, data=b"{not json", headers=PAGE)
        assert garbage.status == 400 and (await garbage.json())["error"]["code"] == vocab.BATCH_INVALID
        huge = await client.post(vocab.FRAMES_ROUTE, data=b" " * (vocab.MAX_BATCH_BYTES + 1), headers=PAGE)
        assert huge.status == 413 and (await huge.json())["error"]["code"] == vocab.BATCH_TOO_LARGE
    assert control.barehands_remote.seq == 0


async def test_the_stream_sends_the_current_frame_then_each_new_one_and_keepalives(control):
    control.barehands_remote = BarehandsRemote(emit=control.journal.emit, keepalive_s=0.05)
    frames = fixture_frames()
    async with TestClient(TestServer(control._app)) as client:
        await client.post(vocab.FRAMES_ROUTE, json=_batch(frames[0]), headers=PAGE)
        stream = await client.get(vocab.STREAM_ROUTE, headers=DESKTOP)
        assert stream.status == 200
        assert stream.headers["Content-Type"].startswith("text/event-stream")
        assert stream.headers["Cache-Control"] == "no-store"
        current = await _next_data(stream)
        assert current["seq"] == 1 and current["epoch"] == control.barehands_remote.epoch
        assert page_frame(current) == page_frame(frames[0])
        status = json.loads((await control.status(None)).text)["barehands"]
        assert status["remote_consumer"] is True and control.barehands_remote.readers == 1
        # Une seconde de keepalive au moins avant la suite : `: keepalive` sans image.
        assert await asyncio.wait_for(stream.content.readline(), 2.0) == b"\n", "une ligne vide clôt l'événement"
        keepalive = await asyncio.wait_for(stream.content.readline(), 2.0)
        assert keepalive == b": keepalive\n"
        posted = await client.post(vocab.FRAMES_ROUTE, json=_batch(*frames[3:7]), headers=PAGE)
        assert (await posted.json())["remote_consumer"] is True
        seen = [await _next_data(stream) for _ in range(4)]
        assert [frame["seq"] for frame in seen] == [2, 3, 4, 5]
        assert [page_frame(frame) for frame in seen] == [page_frame(frame) for frame in frames[3:7]]
        assert all(tuple(frame) == vocab.PAYLOAD_KEYS for frame in seen)
        stream.close()
        for _ in range(50):
            if control.barehands_remote.readers == 0:
                break
            await asyncio.sleep(0.02)
        assert control.barehands_remote.readers == 0, "le lecteur parti est décompté (au plus un keepalive plus tard)"
    status = json.loads((await control.status(None)).text)["barehands"]
    assert status["remote_consumer"] is False


async def test_the_stream_is_loopback_only_and_desktop_reads_without_origin(control):
    async with TestClient(TestServer(control._app)) as client:
        for headers in ({"Host": HOST, "Origin": "https://evil.example"},
                        {"Host": HOST, "Sec-Fetch-Site": "cross-site"},
                        {"Host": "evil.example:8765"},
                        {"Host": HOST, "Origin": "http://127.0.0.1:3000"}):
            refused = await client.get(vocab.STREAM_ROUTE, headers=headers)
            assert refused.status == 403, headers
        unexpected = await client.get(vocab.STREAM_ROUTE + "?since=3", headers=DESKTOP)
        assert unexpected.status == 400


async def test_stopping_the_control_center_ends_every_stream(control):
    async with TestClient(TestServer(control._app)) as client:
        stream = await client.get(vocab.STREAM_ROUTE, headers=DESKTOP)
        assert stream.status == 200
        for _ in range(50):
            if control.barehands_remote.readers == 1:
                break
            await asyncio.sleep(0.02)
        control.barehands_remote.close()
        rest = await asyncio.wait_for(stream.content.read(), 2.0)
        assert rest == b"", "aucune image, et la connexion se ferme"
    kinds = [row["kind"] for row in _journal_rows(control)]
    assert "barehands.remote.reader_connected" in kinds and "barehands.remote.reader_disconnected" in kinds


def _journal_rows(control: ControlCenter) -> list[dict]:
    path = control.journal.trace_path
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


# ------------------------------------------------------------------------------------------- H5, statiquement


def test_no_python_path_writes_frames_except_the_control_center_route():
    """H5 : le flux n'a qu'un écrivain. Aucun module du cerveau, du MCP, de Core ou des adaptateurs ne nomme la route
    d'écriture ni n'appelle `publish` ; seule la route du Control Center (que la page appelle) le fait."""

    writers = []
    for path in (ROOT / "jarvis").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "/api/barehands/remote/frames" in text or "FRAMES_ROUTE" in text or "barehands_remote.publish(" in text:
            writers.append(path.relative_to(ROOT).as_posix())
    # Le vocabulaire (qui nomme la route), le flux lui-même (qui décrit son écrivain) et la route de la page.
    assert sorted(writers) == ["jarvis/domain/barehands_remote.py", "jarvis/runtime/barehands_remote.py",
                               "jarvis/runtime/control_center.py"], writers


# ------------------------------------------------------------------------------------------- le reçu


def test_a_lifecycle_receipt_may_carry_the_target_and_nothing_else():
    from jarvis.domain.barehands_command import BAD_RECEIPT, BarehandsCommandError, parse_receipt

    base = {"outcome": "applied", "lifecycle": "active", "code": None, "reason": None}
    assert parse_receipt(base) == base, "sans cible, le reçu d'avant, au mot près"
    assert parse_receipt({**base, "target": "symphonia"}) == {**base, "target": "symphonia"}
    assert parse_receipt({**base, "target": "control_center"})["target"] == "control_center"
    for bad in ("desktop", None, 1):
        with pytest.raises(BarehandsCommandError) as caught:
            parse_receipt({**base, "target": bad})
        assert caught.value.code == BAD_RECEIPT
