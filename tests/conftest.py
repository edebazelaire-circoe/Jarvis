from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any

import pytest

from jarvis.domain.events import StateEvent
from jarvis.domain.messages import CancellationToken, UserTurn
from jarvis.domain.results import AgentResult, SpeechResult

#: Logique pure de la page du Control Center : le fichier même que
#: `ControlCenter.index` insère dans la page servie au navigateur.
CONTROL_CENTER_WORK_JS = Path(__file__).resolve().parents[1] / "jarvis" / "runtime" / "control_center_work.js"
CONTROL_CENTER_SCENE_JS = CONTROL_CENTER_WORK_JS.with_name("control_center_scene.js")
_NODE = shutil.which("node")

#: Racine du dépôt, et le répertoire que le Test Lab (Slice 10) compose sous la racine
#: runtime RÉELLE quand un test oublie de lui donner un `tmp_path`.
REPO_ROOT = Path(__file__).resolve().parents[1]
TESTLAB_REAL_ROOT = REPO_ROOT / "runtime" / "testlab"


@pytest.fixture(autouse=True)
def historical_core_worlds_opt_out_of_the_engine_gate(request, monkeypatch):
    """Remotion Slice 10 : le Core ferme la porte du moteur PAR DÉFAUT (`ENGINE_GATE_DEFAULT = True`, un Core sans moteur Remotion refuse un
    document `remotion`). Les mondes de test historiques (présentations créées « remotion » par défaut mais garnies de scènes HTML) s'en
    passent ici, explicitement et visiblement ; un test de la porte porte `@pytest.mark.engine_gate` (ou passe `remotion=`/`engine_gate=`)."""

    if request.node.get_closest_marker("engine_gate") is None:
        monkeypatch.setattr("jarvis.core.v2_app.ENGINE_GATE_DEFAULT", False)


@pytest.fixture(autouse=True)
def data_root_is_never_the_real_one(monkeypatch, tmp_path_factory):
    """Les bases réelles du PC (`~/.jarvis/data`, `docs/local-data.md`) ne sont jamais celles d'un test.

    Sans `JARVIS_DATA_ROOT`, la racine par défaut est celle du poste : un test
    qui chargerait `V2Settings` sans racine ouvrirait les vraies bases. Chaque
    test reçoit donc une racine temporaire ; il peut la remplacer ou la retirer.
    """
    monkeypatch.setenv("JARVIS_DATA_ROOT", str(tmp_path_factory.mktemp("data-root")))


@pytest.fixture(autouse=True)
def testlab_stays_in_its_temporary_root(request):
    """Un test du Test Lab qui compose contre le `runtime/` du dépôt échoue tout de suite.

    Un `TestLabApi` construit sans racine explicite tombe sur `JARVIS_RUNTIME_DIR`, donc
    sur `runtime/` — il y crée `testlab/work/.supervisor.lock` et, le temps du test, ferme
    le Test Lab au Jarvis qui tourne sur ce poste. C'est arrivé une fois pendant la
    Slice 10 ; ce garde-fou refuse au lieu de compter sur quelqu'un pour le remarquer.

    Deux mesures, la première suffisant seule : aucune racine composée ne doit sortir du
    dépôt-temporaire, et `runtime/testlab` ne doit pas apparaître pendant le test.
    """
    module = Path(str(getattr(request.node, "fspath", ""))).name
    if not module.startswith("test_testlab"):
        yield
        return
    from jarvis.testlab import composition

    existed = TESTLAB_REAL_ROOT.exists()
    composed: list[Path] = []
    original = composition.TestLab.__init__

    def recording(self, config, **options):  # noqa: ANN001 - même signature que l'original
        composed.append(Path(config.root))
        original(self, config, **options)

    composition.TestLab.__init__ = recording
    try:
        yield
    finally:
        composition.TestLab.__init__ = original
    inside_repo = [root for root in composed if _under(root, REPO_ROOT)]
    appeared = TESTLAB_REAL_ROOT.exists() and not existed
    if appeared:
        shutil.rmtree(TESTLAB_REAL_ROOT, ignore_errors=True)
    assert not inside_repo, (f"{request.node.nodeid} a composé un Test Lab dans le dépôt "
                             f"({inside_repo[0]}) au lieu d'un tmp_path")
    assert not appeared, f"{request.node.nodeid} a créé {TESTLAB_REAL_ROOT} (supprimé)"


#: Fonts the Control Center is designed with on Windows (`ui-monospace,SFMono-Regular,Consolas,monospace` and
#: `"Segoe UI Variable Text","Segoe UI",system-ui,sans-serif`), and the installed Linux family whose advances
#: come closest to each when the Windows one is absent (docs/release.md › Browser tests on a host without the
#: Windows fonts). Consolas advances 0.550 em; Ubuntu Mono 0.56 vs DejaVu Sans Mono 0.602. Liberation Sans
#: carries Arial's metrics, close to Segoe UI; DejaVu Sans, the default, is far wider.
_WINDOWS_FONT_STAND_INS = (("Consolas", ("monospace",), "Ubuntu Mono"),
                           ("Segoe UI", ("sans-serif", "sans", "system-ui"), "Liberation Sans"))


def _fc_family(pattern: str) -> str:
    try:
        return subprocess.run(["fc-match", "-f", "%{family}", pattern], capture_output=True, text=True,
                              timeout=10, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


@pytest.fixture(scope="session", autouse=True)
def headless_chrome_measures_text_with_windows_like_fonts(tmp_path_factory):
    """Browser layout tests measure with the metrics the page is designed for, on a Linux host too.

    The browser tests (`tests/unit/_*_browser.mjs`, Chrome without a head) assert that a hint fits on one line, a
    description is not cut, two chips share a row at 200 % zoom... with the page's fonts. Without Consolas and
    Segoe UI, Linux Chrome falls back to DejaVu Sans Mono / DejaVu Sans, 9 to 15 % wider: the same page then wraps
    and clips where Windows does not, and those tests are red for the host, not for the code. Here, only on a
    fontconfig host lacking the Windows family, and only when the stand-in is installed, the generic families the
    page falls back to are aliased to the closest installed metrics through a session `FONTCONFIG_FILE` (inherited
    by node and Chrome). Nothing changes on Windows, on macOS (no fontconfig in Chrome) or when `FONTCONFIG_FILE`
    is already set.
    """

    if sys.platform != "linux" or os.environ.get("FONTCONFIG_FILE") or shutil.which("fc-match") is None:
        yield
        return
    aliases = []
    for windows, generics, stand_in in _WINDOWS_FONT_STAND_INS:
        if windows in _fc_family(windows) or stand_in not in _fc_family(stand_in):
            continue
        aliases += [f'  <alias binding="strong"><family>{generic}</family><prefer><family>{stand_in}</family></prefer>'
                    f'</alias>' for generic in generics]
    if not aliases:
        yield
        return
    conf = tmp_path_factory.mktemp("fontconfig") / "fonts.conf"
    conf.write_text('<?xml version="1.0"?>\n<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">\n<fontconfig>\n'
                    '  <include ignore_missing="yes">/etc/fonts/fonts.conf</include>\n' + "\n".join(aliases)
                    + "\n</fontconfig>\n", encoding="utf-8")
    os.environ["FONTCONFIG_FILE"] = str(conf)
    try:
        yield
    finally:
        os.environ.pop("FONTCONFIG_FILE", None)


def _under(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
    except ValueError:
        return False
    return True


@pytest.fixture
def page_logic():
    """Exécuter la logique pure de la page avec node, et rendre son résultat.

    Les règles de l'interface (garde de révision, durées, projection d'un
    travail Core, cohérence mode/vérification) sont ainsi prouvées en
    exécutant le code servi, pas en relisant sa source : une erreur de logique
    qui conserverait le texte ne passerait plus.

    `body` est le corps d'une fonction ; `W` y désigne le module chargé, et la
    valeur rendue revient décodée depuis JSON.
    """

    def run(body: str) -> Any:
        if _NODE is None:
            pytest.skip("node absent")
        script = (
            f"const W=require({json.dumps(str(CONTROL_CENTER_WORK_JS))});"
            f"console.log(JSON.stringify((()=>{{{body}}})()))"
        )
        result = subprocess.run(
            [_NODE, "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=60
        )
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)

    return run


@pytest.fixture
def scene_logic(tmp_path):
    """Exécuter le client pur de la scène (`control_center_scene.js`) avec node.

    Même principe que `page_logic` : `body` est le corps d'une fonction où `S`
    désigne le module chargé et `D` les données `data` (écrites dans un
    fichier : un parcours de parité dépasse la longueur d'une ligne de
    commande). Node absent : le test est sauté.
    """

    def run(body: str, data: Any = None) -> Any:
        if _NODE is None:
            pytest.skip("node absent")
        data_file = tmp_path / f"scene-data-{len(list(tmp_path.glob('scene-data-*')))}.json"
        data_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        script = (
            f"const S=require({json.dumps(str(CONTROL_CENTER_SCENE_JS))});"
            f"const D=JSON.parse(require('fs').readFileSync({json.dumps(str(data_file))},'utf8'));"
            f"console.log(JSON.stringify((()=>{{{body}}})()))"
        )
        result = subprocess.run(
            [_NODE, "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=120
        )
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)

    return run


@dataclass
class RecordingStatePublisher:
    events: list[StateEvent] = field(default_factory=list)
    waveforms: list[list[float] | None] = field(default_factory=list)
    cleaned: bool = False

    async def publish(self, event: StateEvent, *, waveform=None):
        self.events.append(event)
        self.waveforms.append(None if waveform is None else list(waveform))

    async def cleanup(self):
        self.cleaned = True


class ScriptedAgent:
    def __init__(self, *results: AgentResult):
        self.results = deque(results)
        self.turns: list[UserTurn] = []

    async def respond(self, turn, tools):
        self.turns.append(turn)
        if not self.results:
            raise AssertionError("No scripted agent result left")
        return self.results.popleft()


class RecordingTTS:
    def __init__(self):
        self.texts: list[str] = []
        self.tokens: list[CancellationToken] = []

    async def speak(self, text: str, *, interrupt: CancellationToken):
        self.texts.append(text)
        self.tokens.append(interrupt)
        return SpeechResult(
            duration_ms=1,
            interrupted=interrupt.cancelled,
            provider="fake",
            model="fake",
        )


class RecordingBoard:
    def __init__(self, *, fail: bool = False):
        self.calls: list[dict[str, Any]] = []
        self.fail = fail

    async def present(self, title, body, *, x=None, y=None):
        if self.fail:
            raise ConnectionError("board down")
        payload = {"title": title, "body": body, "x": x, "y": y}
        self.calls.append(payload)
        return {"presented": True, **payload}

    async def health(self):
        return not self.fail


@pytest.fixture
def agent_result_factory():
    def make(text="", tool_calls=(), continuation_token=None):
        return AgentResult(
            text=text,
            tool_calls=tuple(tool_calls),
            provider="fake",
            model="fake",
            duration_ms=1,
            continuation_token=continuation_token,
        )
    return make
