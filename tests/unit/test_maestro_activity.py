"""`GET /api/maestro/activity` : la boule de l'accueil de Symphonia voit ce que voit la boule de la fenêtre.

Contrat : `docs/symphonia-assistant-mode.md` § 8 bis ; code : `jarvis/runtime/maestro_activity.py`. Trois choses sont
épinglées ici :

1. **La même source, la même règle.** L'enveloppe porte exactement les deux faits que `GET /api/status` donne à la
   boule (`voice_state`, `voice_online`), lus par la même fonction, plus trois repères (`epoch`, `seq`, `at`).
2. **Rien d'autre.** Ni transcription, ni alerte, ni forme d'onde, ni nom ; la lecture n'écrit rien ; la route est
   réservée à la boucle locale.
3. **La fixture partagée** `tests/fixtures/maestro_activity/orb_activity_v1.json` — identique à l'octet dans le dépôt
   Symphonia, qui en tire sa boule (`maestro_orb.js`) et son lecteur (Desktop) — dit vrai sur le dessin Cosmos
   (`control_center_work.js`) : couleurs, cibles d'animation, lissage, règle de mouvement réduit, mots des états.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import time

from aiohttp.test_utils import TestClient, TestServer
import pytest

from jarvis.runtime.control_center import READ_GUARDED_ROUTES, VOICE_HEARTBEAT_MAX_AGE_S, ControlCenter
from jarvis.runtime.maestro_activity import (
    ORB_STATES,
    PAYLOAD_KEYS,
    ROUTE,
    SCHEMA,
    SCHEMA_VERSION,
    MaestroActivity,
    read_voice_signal,
)
from jarvis.runtime.visual_signals import VisualSignalBus

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests" / "fixtures" / "maestro_activity" / "orb_activity_v1.json"
#: Empreinte de la fixture, la même dans le test Symphonia (`tests/js/maestro_orb.test.js`) : la changer ici sans
#: la changer là-bas casse la boule de l'accueil sans que rien ne le dise.
FIXTURE_SHA256 = "e7701459cda5ae162c54028a3c910995c9247028c34e6dac8a2b95206ae07a0f"
COSMOS = ROOT / "jarvis" / "runtime" / "control_center_work.js"
WHEEL = ROOT / "jarvis" / "runtime" / "control_center_jarvis_wheel.js"


@pytest.fixture
def control(tmp_path, monkeypatch):
    for name in ("OPENAI_API_KEY", "PORCUPINE_ACCESS_KEY", "JARVIS_VOICE_ARCH"):
        monkeypatch.delenv(name, raising=False)
    return ControlCenter(runtime_root=tmp_path, project_root=tmp_path)


def fixture() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


async def _status_pair(control: ControlCenter) -> tuple[str, bool]:
    status = json.loads((await control.status(None)).text)
    return status["voice_state"], status["voice_online"]


async def _activity(control: ControlCenter) -> dict:
    return json.loads((await control.maestro_activity(None)).text)


# ------------------------------------------------------------------------------------------- même source, même règle


@pytest.mark.parametrize("state", sorted(ORB_STATES))
async def test_activity_carries_what_status_gives_the_orb(control, tmp_path, state):
    bus = VisualSignalBus(tmp_path)
    bus.heartbeat()
    bus.state(state)
    activity = await _activity(control)
    assert (activity["state"], activity["online"]) == (state, True)
    assert await _status_pair(control) == (state, True)


async def test_a_stale_heartbeat_is_offline_and_idle_for_both(control, tmp_path):
    bus = VisualSignalBus(tmp_path)
    bus.state("speaking")
    (tmp_path / ".voice_heartbeat").write_text(f"{time.time() - VOICE_HEARTBEAT_MAX_AGE_S - 1}\n", encoding="utf-8")
    activity = await _activity(control)
    assert (activity["state"], activity["online"]) == ("idle", False)
    # La lecture d'activité n'écrit rien : le bus périmé est encore là (c'est `status()` qui le remet à zéro).
    assert (tmp_path / ".voice_state").read_text(encoding="utf-8").strip() == "speaking"
    assert await _status_pair(control) == ("idle", False)


async def test_no_bus_at_all_is_offline(control):
    activity = await _activity(control)
    assert (activity["state"], activity["online"]) == ("idle", False)


def test_an_unknown_state_is_drawn_idle(tmp_path):
    (tmp_path / ".voice_heartbeat").write_text(f"{time.time()}\n", encoding="utf-8")
    (tmp_path / ".voice_state").write_text("dancing\n", encoding="utf-8")
    view = MaestroActivity(tmp_path, max_age_s=VOICE_HEARTBEAT_MAX_AGE_S)
    assert view.snapshot()["state"] == "idle"
    # `read_voice_signal` rend l'état brut, comme `/api/status` l'a toujours rendu ; la boule le normalise.
    assert read_voice_signal(tmp_path, max_age_s=VOICE_HEARTBEAT_MAX_AGE_S).state == "dancing"


def test_seq_moves_once_per_change_and_epoch_once_per_instance(tmp_path):
    clock = iter(range(1_000, 2_000)).__next__
    bus = VisualSignalBus(tmp_path)
    bus.heartbeat()
    bus.state("waiting")
    view = MaestroActivity(tmp_path, max_age_s=10**9, clock=lambda: float(clock()))
    first, again = view.snapshot(), view.snapshot()
    assert (first["seq"], again["seq"]) == (1, 1)
    assert again["at"] > first["at"]
    bus.state("thinking")
    assert view.snapshot()["seq"] == 2
    bus.state("thinking")
    assert view.snapshot()["seq"] == 2
    bus.state("speaking")
    assert view.snapshot()["seq"] == 3
    assert {first["epoch"], again["epoch"]} == {view.epoch}
    assert MaestroActivity(tmp_path, max_age_s=1).epoch != view.epoch


# ------------------------------------------------------------------------------------------------------- rien d'autre


async def test_the_envelope_has_no_content(control, tmp_path):
    bus = VisualSignalBus(tmp_path)
    bus.heartbeat()
    bus.state("speaking")
    bus.alert("Ducroix a dit que la marge est de 31 pour cent")
    bus.waveform([0.4, -0.3, 0.9])
    activity = await _activity(control)
    assert tuple(activity) == PAYLOAD_KEYS
    assert activity["schema"] == SCHEMA and activity["schema_version"] == SCHEMA_VERSION
    text = json.dumps(activity)
    assert "Ducroix" not in text and "samples" not in text and "0.9" not in text


async def test_the_route_is_loopback_only(control, tmp_path):
    assert ROUTE in READ_GUARDED_ROUTES
    VisualSignalBus(tmp_path).heartbeat()
    async with TestClient(TestServer(control._app)) as client:
        # Le main de Desktop : `node:http`, Host de boucle locale, ni Origin ni Sec-Fetch-*.
        plain = await client.get(ROUTE, headers={"Host": "127.0.0.1:8765"})
        assert plain.status == 200
        assert plain.headers["Cache-Control"] == "no-store"
        assert (await plain.json())["online"] is True
        # La page du Control Center elle-même (même origine) peut la lire aussi.
        same = await client.get(ROUTE, headers={"Host": "127.0.0.1:8765", "Origin": "http://127.0.0.1:8765",
                                                "Sec-Fetch-Site": "same-origin"})
        assert same.status == 200
        for headers in ({"Host": "127.0.0.1:8765", "Origin": "https://evil.example"},
                        {"Host": "127.0.0.1:8765", "Sec-Fetch-Site": "cross-site"},
                        {"Host": "evil.example:8765"},
                        {"Host": "127.0.0.1:8765", "Origin": "null"},
                        {"Host": "127.0.0.1:8765", "Origin": "http://127.0.0.1:3000"}):
            refused = await client.get(ROUTE, headers=headers)
            assert refused.status == 403, headers
            assert (await refused.json())["code"] == "forbidden_origin"


# --------------------------------------------------------------------------------------------- la fixture partagée


def test_the_shared_fixture_is_the_pinned_one():
    assert hashlib.sha256(FIXTURE.read_bytes()).hexdigest() == FIXTURE_SHA256


def test_the_fixture_describes_this_contract():
    contract = fixture()["contract"]
    assert (contract["schema"], contract["schema_version"], contract["route"]) == (SCHEMA, SCHEMA_VERSION, ROUTE)
    assert tuple(contract["payload_keys"]) == PAYLOAD_KEYS
    assert contract["voice_heartbeat_max_age_s"] == VOICE_HEARTBEAT_MAX_AGE_S
    assert set(fixture()["states"]) == ORB_STATES
    for example in fixture()["payload_examples"].values():
        assert tuple(example) == PAYLOAD_KEYS
        assert example["state"] in ORB_STATES and isinstance(example["online"], bool)
        assert (example["schema"], example["schema_version"]) == (SCHEMA, SCHEMA_VERSION)


def _numbers(text: str) -> list[float]:
    return [float(value) for value in re.findall(r"-?\d*\.?\d+", text)]


def _object(text: str) -> dict[str, float]:
    return {key: float(value) for key, value in re.findall(r"(\w+):(-?\d*\.?\d+)", text)}


def test_the_fixture_colours_are_the_cosmos_colours():
    source = COSMOS.read_text(encoding="utf-8")
    block = re.search(r"const STATE_COLORS=\{(.*?)\};", source, re.S).group(1)
    colours = {name: [int(n) for n in _numbers(rgb)] for name, rgb in re.findall(r"(\w+):\[([^\]]+)\]", block)}
    assert colours == fixture()["colors"]
    assert [int(n) for n in _numbers(re.search(r"const OFF_COLOR=\[([^\]]+)\]", source).group(1))] == fixture()["off_color"]
    assert re.search(r"const blue=\[(\d+),(\d+),(\d+)\]", source).groups() == tuple(str(n) for n in fixture()["speaking_ring_color"])
    spark = re.search(r"g\.addColorStop\(0,rgba\(\[(\d+),(\d+),(\d+)\]", source).groups()
    assert spark == tuple(str(n) for n in fixture()["thinking_spark_color"])


def test_the_fixture_targets_are_the_cosmos_targets():
    source = COSMOS.read_text(encoding="utf-8")
    body = re.search(r"targets\(\)\{(.*?)\n    \}", source, re.S).group(1)
    offline = re.search(r"if\(!this\.online\)return \{([^}]*)\}", body).group(1)
    by_state = dict(re.findall(r"if\(this\.state==='(\w+)'\)return \{([^}]*)\}", body))
    rest = re.findall(r"\n\s*return \{([^}]*)\}", body)[-1]
    expected = fixture()["targets"]
    assert _object(offline) == expected["offline"]
    for state in fixture()["states"]:
        assert _object(by_state.get(state, rest)) == expected[state], state
    constructor = re.search(r"this\.current=\{([^}]*)\}", source).group(1)
    assert _object(constructor) == fixture()["initial"]["current"]
    assert "this.color=[...STATE_COLORS.idle]" in source and "this.snapshot={state:'idle',online:false}" in source


def test_the_fixture_motion_rules_are_the_cosmos_rules():
    source = COSMOS.read_text(encoding="utf-8")
    easing = fixture()["easing"]
    assert f"Math.min({_js(easing['max_dt_s'])},Math.max({_js(easing['min_dt_s'])},(now-this.last)/1000))" in source
    assert f"ease=1-Math.exp(-dt*{_js(easing['rate_per_s'])})" in source
    assert f"this.reduced?{_js(fixture()['reduced_motion_rotation_factor'])}:1" in source
    assert f"master=this.online?1:{_js(fixture()['offline_master'])}" in source
    assert f"Math.min(window.devicePixelRatio||1,{fixture()['max_device_pixel_ratio']})" in source
    ticks = fixture()["ticks"]
    assert f"ticks=this.state==='thinking'?{ticks['thinking']}:{ticks['other']}" in source
    assert "matchMedia('(prefers-reduced-motion: reduce)')" in source


def test_the_fixture_words_are_the_wheel_words():
    source = WHEEL.read_text(encoding="utf-8")
    words = dict(re.findall(r"(\w+):Object\.freeze\(\{word:'([^']+)'", source))
    assert {state: words[state] for state in fixture()["states"]} == fixture()["words"]


def _js(value: float) -> str:
    """Un nombre comme le source minifié l'écrit (`.22`, `5.5`, `1`)."""

    text = f"{value:g}"
    return text[1:] if text.startswith("0.") else text
