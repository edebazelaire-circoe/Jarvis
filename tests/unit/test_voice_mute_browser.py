"""Les boutons « couper le micro » / « couper le son », mesurés dans Chrome (Slice 16).

La page servie (composée comme `ControlCenter.index`), sans tête, à 1440 × 900 et 600 × 800, dans les deux thèmes :
les deux boutons ronds sont au coin haut-droit, à droite de la puce GPT-Live, sans rien recouvrir ; leur état suit le
bloc `voice_mute` (`aria-pressed`, nom « Couper … » / « Rendre … », icône barrée) ; un clic envoie
`POST /api/voice/mute` avec la seule cible cliquée et montre l'état voulu « en cours » tant que Voice ne l'a pas
appliqué. Captures : `JARVIS_S16_EVIDENCE_DIR=<dossier>` (sinon `tmp_path`). Se saute sans Chrome ni node.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.unit.test_boards_card_browser import HARNESS, _chrome, _served_page

#: Le battement de la page est gelé (un `/api/status` qui ne répond jamais : la page servie en fichier n'a pas de
#: serveur), `POST /api/voice/mute` est enregistré et répond « en attente », la puce GPT-Live est montrée.
SETUP = r"""(()=>{
  const theme=%s;
  if(window.JarvisThemeAPI)window.JarvisThemeAPI.activate(theme,{persist:false});
  window.__mutePosts=[];
  const real=window.fetch.bind(window);
  window.fetch=(input,init)=>{
    const url=String(input&&input.url||input);
    if(url.includes('/api/status'))return new Promise(()=>{});
    if(url.includes('/api/voice/mute')){
      const body=JSON.parse(init.body);window.__mutePosts.push(body);
      const wanted={microphone:false,sound:false,...body};
      return Promise.resolve(new Response(JSON.stringify({ok:true,voice_mute:{available:true,microphone:false,sound:false,pending:true,wanted}}),
        {status:200,headers:{'Content-Type':'application/json'}}));
    }
    return real(input,init);
  };
  const live=document.getElementById('liveBanner');live.hidden=false;
  document.getElementById('liveElapsed').textContent='03:12';
  return document.documentElement.getAttribute('data-jarvis-theme')||'';
})()"""

RENDER = "(()=>{renderVoiceMute(%s);return true})()"

READ = r"""(()=>{
  const box=e=>{const r=e.getBoundingClientRect();return {l:r.left,t:r.top,r:r.right,b:r.bottom}};
  const host=document.getElementById('voiceMutes'),chip=document.querySelector('#liveBanner .live-chip');
  const buttons=[...host.querySelectorAll('button')].map(b=>({id:b.id,pressed:b.getAttribute('aria-pressed'),
    busy:b.getAttribute('aria-busy'),label:b.getAttribute('aria-label'),title:b.title,box:box(b),
    slash:getComputedStyle(b.querySelector('.slash')).display,color:getComputedStyle(b).color}));
  const controls=[];
  for(const el of document.querySelectorAll(window.JarvisShell.CONTROL_SELECTOR)){
    if(el.hidden||el.closest('[hidden]'))continue;
    const cs=getComputedStyle(el);if(cs.display==='none'||cs.visibility==='hidden')continue;
    const r=el.getBoundingClientRect();if(!(r.width>0&&r.height>0))continue;
    controls.push({name:el.id?'#'+el.id:'.'+el.classList[0],...box(el)});
  }
  const gutter=parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--shell-gutter'));
  return {hidden:host.hidden,host:box(host),chip:box(chip),buttons,controls,vw:innerWidth,gutter,
    overflowX:document.documentElement.scrollWidth>innerWidth,z:getComputedStyle(host).zIndex};
})()"""

IDLE = {"available": True, "microphone": False, "sound": False, "pending": False, "wanted": None}
MUTED = {"available": True, "microphone": True, "sound": True, "pending": False, "wanted": None}
VIEWPORTS = ((1440, 900), (600, 800))
THEMES = ("circuit-board", "cosmos")


def _overlap(a: dict, b: dict) -> bool:
    return min(a["r"], b["r"]) - max(a["l"], b["l"]) > 0.5 and min(a["b"], b["b"]) - max(a["t"], b["t"]) > 0.5


@pytest.fixture(scope="module")
def measured(tmp_path_factory) -> dict:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node absent")
    chrome = _chrome()
    tmp = tmp_path_factory.mktemp("mute")
    evidence = Path(os.environ.get("JARVIS_S16_EVIDENCE_DIR") or tmp)
    evidence.mkdir(parents=True, exist_ok=True)
    page = _served_page(tmp)
    plan = []
    for theme in THEMES:
        for width, height in VIEWPORTS:
            name = f"{theme}-{width}x{height}"
            plan.append({"width": width, "height": height, "actions": [
                {"a": "eval", "expr": SETUP % json.dumps(theme)},
                {"a": "wait", "expr": "false", "timeoutMs": 1300},  # le battement lancé au chargement retombe
                {"a": "eval", "expr": RENDER % json.dumps(IDLE)},
                {"a": "eval", "expr": READ},
                {"a": "shot", "path": str(evidence / f"mute-off-{name}.png")},
                {"a": "eval", "expr": RENDER % json.dumps(MUTED)},
                {"a": "eval", "expr": READ},
                {"a": "shot", "path": str(evidence / f"mute-on-{name}.png")},
                {"a": "eval", "expr": RENDER % json.dumps(IDLE)},
                {"a": "click", "selector": "#muteMicrophone"},
                {"a": "wait", "expr": "window.__mutePosts.length===1&&document.getElementById('muteMicrophone')"
                                      ".getAttribute('aria-pressed')==='true'", "timeoutMs": 2000},
                {"a": "eval", "expr": "window.__mutePosts"},
                {"a": "eval", "expr": READ},
                {"a": "eval", "expr": RENDER % json.dumps(None)},
                {"a": "eval", "expr": "document.getElementById('voiceMutes').hidden"},
            ]})
    done = subprocess.run([node, str(HARNESS), str(page), chrome, json.dumps(plan)],
                          capture_output=True, text=True, encoding="utf-8", timeout=300, check=False)
    assert done.returncode == 0, done.stderr
    steps = json.loads(done.stdout)
    out = {}
    index = 0
    for theme in THEMES:
        for size in VIEWPORTS:
            actions = steps[index]["actions"]
            out[(theme, size)] = {"theme": actions[0]["value"], "idle": actions[3]["value"],
                                  "muted": actions[6]["value"], "click_wait": actions[10],
                                  "posts": actions[11]["value"], "after_click": actions[12]["value"],
                                  "hidden_without_voice": actions[14]["value"]}
            index += 1
    return out


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("size", VIEWPORTS)
def test_two_round_buttons_at_the_corner_right_of_the_live_chip(measured, theme, size):
    seen = measured[(theme, size)]
    assert seen["theme"] == theme
    idle = seen["idle"]
    assert idle["hidden"] is False and idle["z"] == "35" and idle["overflowX"] is False
    mic, sound = idle["buttons"]
    assert (mic["id"], sound["id"]) == ("muteMicrophone", "muteSound")
    for button in (mic, sound):
        width, height = button["box"]["r"] - button["box"]["l"], button["box"]["b"] - button["box"]["t"]
        assert width == height == 34  # `--shell-control`, ronds
    # Au coin, sur la rangée de la puce, la puce à leur gauche et sans chevauchement.
    assert abs(idle["host"]["r"] - (idle["vw"] - idle["gutter"])) <= 1 and abs(idle["host"]["t"] - idle["chip"]["t"]) <= 1
    assert idle["chip"]["r"] <= idle["host"]["l"] - 6
    controls = idle["controls"]
    for i, a in enumerate(controls):
        for b in controls[i + 1:]:
            if {a["name"], b["name"]} & {"#voiceMutes", "#liveBanner"}:
                assert not _overlap(a, b), (a, b)


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("size", VIEWPORTS)
def test_the_buttons_say_what_voice_applies_and_what_a_click_does(measured, theme, size):
    seen = measured[(theme, size)]
    idle, muted = seen["idle"]["buttons"], seen["muted"]["buttons"]
    assert [(b["pressed"], b["label"], b["title"], b["slash"]) for b in idle] == [
        ("false", "Couper le micro", "Couper le micro", "none"), ("false", "Couper le son", "Couper le son", "none")]
    assert [(b["pressed"], b["label"], b["slash"]) for b in muted] == [
        ("true", "Rendre le micro", "inline"), ("true", "Rendre le son", "inline")]
    assert all(b["color"] != i["color"] for b, i in zip(muted, idle))  # encre rouge : visible sans lire


@pytest.mark.parametrize("theme", THEMES)
def test_a_click_posts_only_its_target_and_shows_the_wanted_state_as_pending(measured, theme):
    seen = measured[(theme, (1440, 900))]
    assert seen["click_wait"]["ok"] is True
    assert seen["posts"] == [{"microphone": True}]
    mic, sound = seen["after_click"]["buttons"]
    assert (mic["pressed"], mic["busy"], mic["label"]) == ("true", "true", "Rendre le micro (en cours…)")
    assert (sound["pressed"], sound["busy"]) == ("false", "false")
    assert seen["hidden_without_voice"] is True
