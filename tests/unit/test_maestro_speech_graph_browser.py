"""Graphe d'architecture en mode assistant dans un vrai Chrome (maestro-speech-owns-voice, Slice 06, L5 / L7).

Page statique (le module + son adaptateur de fixture, jamais le Control Center vivant) sur les fixtures produites par le
service : Speech lié -- aucune arête Task -> Voice ; Speech non lié -- la parole historique, seulement en repli. Bureau et
390 px de large ; `JARVIS_BROWSER_SHOTS` garde les captures.
"""

from __future__ import annotations

import json
from pathlib import Path

from tests.unit.test_architecture_settings_browser import FIXTURE, build_page, run_plan, shots_dir

FIXTURES = FIXTURE.parent
LEGACY = "core.speech->voice.speech_in"
EDGES = "JSON.stringify([...document.querySelectorAll('[data-arch-edge]')].map(e=>e.getAttribute('data-arch-edge')))"
LABELS = "JSON.stringify([...document.querySelectorAll('.arch-label span')].map(e=>e.textContent))"


# Aucune puce de port rognée (chaque puce tient dans son nœud) et aucun libellé d'arête n'en recouvre un autre.
GEOMETRY = """(()=>{const bad=[];for(const n of document.querySelectorAll('.arch-node')){const r=n.getBoundingClientRect();
for(const p of n.querySelectorAll('.arch-port')){const q=p.getBoundingClientRect();if(q.bottom>r.bottom+0.5||q.right>r.right+0.5)bad.push('port:'+n.dataset.archNode+':'+p.textContent.trim())}}
const L=[...document.querySelectorAll('.arch-label')].map(e=>[e.textContent.trim(),e.getBoundingClientRect()]);
for(let i=0;i<L.length;i++)for(let j=i+1;j<L.length;j++){const a=L[i][1],b=L[j][1];
if(Math.min(a.right,b.right)>Math.max(a.left,b.left)&&Math.min(a.bottom,b.bottom)>Math.max(a.top,b.top))bad.push('label:'+L[i][0]+'/'+L[j][0])}
return JSON.stringify(bad)})()"""


def _snapshot(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _run(tmp_path: Path, name: str, width: int, height: int, tag: str) -> dict:
    page = build_page(tmp_path, _snapshot(name))
    shots = shots_dir(tmp_path)
    steps = [{"wait": 400}, {"eval": EDGES}, {"eval": LABELS}, {"eval": GEOMETRY}, {"shot": str(shots / f"{tag}_graph.png")},
             {"eval": "window.__view.select('node','luna');'selected'"}, {"wait": 200},
             {"eval": "document.querySelector('[data-arch-inspector]')?document.querySelector('[data-arch-inspector]').innerText:''"},
             {"shot": str(shots / f"{tag}_speech.png")},
             {"eval": "window.__view.select('node','core');'selected'"}, {"wait": 200},
             {"eval": "document.querySelector('[data-arch-inspector]')?document.querySelector('[data-arch-inspector]').innerText:''"},
             {"shot": str(shots / f"{tag}_task.png")}]
    out = run_plan(tmp_path, page, steps, width=width, height=height)
    return {"edges": json.loads(out[1]), "labels": json.loads(out[2]), "geometry": json.loads(out[3]), "speech": out[7], "task": out[11]}


def test_bound_speech_draws_no_task_to_voice_edge_on_desktop_and_phone(tmp_path):
    for width, height, tag in ((1360, 980, "bound_desktop"), (390, 844, "bound_mobile")):
        got = _run(tmp_path, "architecture_snapshot_assistant.json", width, height, tag)
        assert got["geometry"] == []
        assert LEGACY not in got["edges"]
        assert {"core.reports->luna.reports", "luna.queries->core.queries", "luna.speech->voice.speech_in",
                "voice.observations->luna.observations"} <= set(got["edges"])
        assert {"comptes rendus", "interrogation · réponse", "briefing · parole"} <= set(got["labels"])
        assert "Dernière décision" in got["speech"] and "Rend compte à Speech." in got["task"]


def test_unbound_speech_shows_the_historical_edge_only_as_the_fallback(tmp_path):
    for width, height, tag in ((1360, 980, "unbound_desktop"), (390, 844, "unbound_mobile")):
        got = _run(tmp_path, "architecture_snapshot_assistant_unbound.json", width, height, tag)
        assert got["geometry"] == []
        assert LEGACY in got["edges"] and "luna.speech->voice.speech_in" not in got["edges"]
        assert "repli · parole directe" in got["labels"]
        assert "Parle directement à la voix" in got["task"]
