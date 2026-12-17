"""« Maestro aimerait vous dire quelque chose » : la notification d'une annonce retenue, mesurée dans Chrome (Slice 13).

La page servie (comme `ControlCenter.index`), sans tête, à 1440 × 900 et 600 × 800, dans les deux thèmes : un bloc `voice_hold`
montre une notification avec le SUJET (jamais le texte), plusieurs annonces = une seule notification « Maestro a N choses à
vous dire », un clic envoie `POST /api/voice/hold/release`, et quand Maestro ne retient plus rien la notification disparaît.
Captures : `JARVIS_S13_EVIDENCE_DIR=<dossier>` (sinon `tmp_path`). Se saute sans Chrome ni node.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.unit.test_boards_card_browser import HARNESS, _chrome, _served_page

SETUP = r"""(()=>{
  const theme=%s;
  if(window.JarvisThemeAPI)window.JarvisThemeAPI.activate(theme,{persist:false});
  window.__holdPosts=0;
  const real=window.fetch.bind(window);
  window.fetch=(input,init)=>{
    const url=String(input&&input.url||input);
    if(url.includes('/api/status'))return new Promise(()=>{});
    if(url.includes('/api/voice/hold/release')){window.__holdPosts++;
      return Promise.resolve(new Response(JSON.stringify({ok:true}),{status:200,headers:{'Content-Type':'application/json'}}))}
    return real(input,init);
  };
  return true;
})()"""

RENDER = "(()=>{renderVoiceHold(%s);return true})()"
READ = r"""(()=>{
  const toasts=[...document.querySelectorAll('#toasts .toast:not(.out)')].map(t=>{const r=t.getBoundingClientRect();
    return {title:t.querySelector('strong').textContent,sub:(t.querySelector('.ttxt span')||{}).textContent||'',
            l:r.left,t:r.top,r:r.right,b:r.bottom,warn:t.classList.contains('warn'),clickable:t.classList.contains('clickable')}});
  return {toasts,vw:innerWidth,vh:innerHeight,overflowX:document.documentElement.scrollWidth>innerWidth}
})()"""

ONE = {"hold_id": "hold-1", "count": 1, "subject": "Retour de Vatinel", "subjects": ["Retour de Vatinel"]}
TWO = {"hold_id": "hold-2", "count": 2, "subject": None, "subjects": ["Retour de Vatinel", "Rendez-vous demain"]}
VIEWPORTS = ((1440, 900), (600, 800))
THEMES = ("circuit-board", "cosmos")


@pytest.fixture(scope="module")
def measured(tmp_path_factory) -> dict:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node absent")
    chrome = _chrome()
    tmp = tmp_path_factory.mktemp("hold")
    evidence = Path(os.environ.get("JARVIS_S13_EVIDENCE_DIR") or tmp)
    evidence.mkdir(parents=True, exist_ok=True)
    page = _served_page(tmp)
    plan = []
    for theme in THEMES:
        for width, height in VIEWPORTS:
            name = f"{theme}-{width}x{height}"
            plan.append({"width": width, "height": height, "actions": [
                {"a": "eval", "expr": SETUP % json.dumps(theme)},
                {"a": "wait", "expr": "false", "timeoutMs": 1300},
                {"a": "eval", "expr": RENDER % json.dumps(ONE)},
                {"a": "eval", "expr": READ},
                {"a": "shot", "path": str(evidence / f"hold-one-{name}.png")},
                {"a": "eval", "expr": RENDER % json.dumps(TWO)},
                {"a": "eval", "expr": READ},
                {"a": "shot", "path": str(evidence / f"hold-two-{name}.png")},
                {"a": "click", "selector": "#toasts .toast:not(.out)"},
                {"a": "wait", "expr": "window.__holdPosts===1", "timeoutMs": 2000},
                {"a": "eval", "expr": "window.__holdPosts"},
                {"a": "eval", "expr": RENDER % json.dumps(ONE)},
                {"a": "eval", "expr": RENDER % json.dumps(None)},
                {"a": "wait", "expr": "document.querySelectorAll('#toasts .toast:not(.out)').length===0", "timeoutMs": 2000},
                {"a": "eval", "expr": READ},
            ]})
    done = subprocess.run([node, str(HARNESS), str(page), chrome, json.dumps(plan)],
                          capture_output=True, text=True, encoding="utf-8", timeout=300, check=False)
    assert done.returncode == 0, done.stderr
    steps = json.loads(done.stdout)
    out, index = {}, 0
    for theme in THEMES:
        for size in VIEWPORTS:
            actions = steps[index]["actions"]
            out[(theme, size)] = {"one": actions[3]["value"], "two": actions[6]["value"], "click_wait": actions[9],
                                  "posts": actions[10]["value"], "after_clear": actions[14]["value"]}
            index += 1
    return out


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("size", VIEWPORTS)
def test_the_notification_shows_the_subject_and_never_overflows(measured, theme, size):
    seen = measured[(theme, size)]
    [toast] = seen["one"]["toasts"]
    assert (toast["title"], toast["sub"], toast["warn"], toast["clickable"]) == (
        "Maestro aimerait vous dire quelque chose", "Retour de Vatinel", True, True)
    assert 0 <= toast["l"] and toast["r"] <= seen["one"]["vw"] and 0 <= toast["t"] and toast["b"] <= seen["one"]["vh"]
    assert not seen["one"]["overflowX"] and not seen["two"]["overflowX"]


@pytest.mark.parametrize("theme", THEMES)
def test_several_held_announcements_are_one_notification(measured, theme):
    toasts = measured[(theme, (1440, 900))]["two"]["toasts"]
    assert [(t["title"], t["sub"]) for t in toasts] == [("Maestro a 2 choses à vous dire", "Retour de Vatinel · Rendez-vous demain")]


@pytest.mark.parametrize("theme", THEMES)
def test_a_click_gives_the_floor_and_the_notification_goes_when_nothing_is_held(measured, theme):
    seen = measured[(theme, (1440, 900))]
    assert seen["click_wait"]["ok"] is True and seen["posts"] == 1
    assert seen["after_clear"]["toasts"] == []
