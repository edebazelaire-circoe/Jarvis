"""Graphe et fenêtre du cerveau en mode assistant, côté page (maestro-brains-v1, Slice 06 ; docs/architecture-graph.md § 8).

Exécutés par node sur les fixtures produites par le service (`architecture_snapshot_assistant.json`,
`brain_config_{speech,ui}_assistant.json`). Seul le transport est simulé ; les minuteries de la page sont injectées pour
piloter le fil d'activité pas à pas. Rien n'est inventé côté page : chaque pulsation vient d'une étape servie.
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]
CANVAS = ROOT / "jarvis" / "runtime" / "control_center_architecture_settings.js"
PANEL = ROOT / "jarvis" / "runtime" / "control_center_brain_config_panel.js"
FIXTURES = ROOT / "tests" / "fixtures"
UI_LINK = "core.ui_requests->tool_brain.requests"


def load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def run(tmp_path: Path, prelude: str, source: str, data: dict):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node absent")
    blob = tmp_path / "data.json"
    blob.write_text(json.dumps(data), encoding="utf-8")
    script = tmp_path / "t.cjs"
    script.write_text(
        "const errors=[],infos=[];console.error=(c,e,x)=>errors.push([c,e&&e.code||null]);console.info=(c,d)=>infos.push([c,d]);\n"
        f"const DATA=JSON.parse(require('node:fs').readFileSync({json.dumps(str(blob))},'utf8'));\n"
        + prelude +
        "const out=v=>process.stdout.write(JSON.stringify(v));\n"
        "const tick=()=>new Promise(r=>setTimeout(r,5));\n"
        "(async()=>{" + source + "})().catch(e=>{process.stderr.write(String(e&&e.stack||e));process.exit(1)});",
        encoding="utf-8")
    done = subprocess.run([node, str(script)], capture_output=True, text=True, encoding="utf-8", timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


CANVAS_PRELUDE = (
    f"const A=require({json.dumps(str(CANVAS))});\n"
    "const host={innerHTML:'',clientWidth:1300,attrs:{},events:[],listeners:{},setAttribute(k,v){this.attrs[k]=v},"
    "addEventListener(t,f){(this.listeners[t]=this.listeners[t]||[]).push(f)},removeEventListener(){},"
    "dispatchEvent(e){this.events.push([e.type,e.detail]);return true},querySelector(){return null},querySelectorAll(){return[]},contains(){return false}};\n"
    # Minuteries pilotées : la page programme sa sonde, le test la déclenche.
    "const timers=[];const clock={setInterval:()=>null,clearInterval:()=>{},setTimeout:(fn,ms)=>{timers.push({fn,ms});return timers.length},clearTimeout:()=>{}};\n"
    # `fire` déclenche la prochaine sonde (pas la fin d'une pulsation, programmée à 1 850 ms).
    "const fire=async()=>{const i=timers.findIndex(t=>t.ms!==1850);if(i>=0){const [t]=timers.splice(i,1);await t.fn()}await tick()};\n"
)


def test_role_nodes_show_their_agent_and_the_inspector_links_to_the_canonical_editor(tmp_path):
    out = run(tmp_path, CANVAS_PRELUDE, """
const a=A.createFixtureAdapter(DATA.snap);const v=A.mount(host,{adapter:a,...clock});await v.ready;
const graph=host.innerHTML;v.select('node','luna');const insp=host.innerHTML;v.select('node','tool_brain');
out({graph,insp,ui:host.innerHTML,errors});""", {"snap": load("architecture_snapshot_assistant.json")})
    graph = out["graph"]
    assert out["errors"] == []
    assert 'class="arch-agent"' in graph and ">Speech Brain</span></span>" in graph and ">Alfred</span></span>" in graph
    assert 'class="arch-agent none"' in graph and "aucun agent" in graph  # UI sans agent : dit, pas caché
    assert 'data-arch-brain="speech"' in out["insp"] and "Ouvrir dans Symphonia" in out["insp"]
    assert 'href="http://127.0.0.1:4806/agents/speech_brain" target="_blank" rel="noopener noreferrer"' in out["insp"]
    assert "Dernière activité" in out["insp"] and "published_silent_context" in out["insp"]
    assert "l’écran reste à Maestro" in out["ui"].replace("&#39;", "’") and "data-arch-open-agent" not in out["ui"]


def test_bound_speech_draws_no_task_to_voice_edge_and_names_what_each_edge_carries(tmp_path):
    out = run(tmp_path, CANVAS_PRELUDE, """
const a=A.createFixtureAdapter(DATA.snap);const v=A.mount(host,{adapter:a,...clock});await v.ready;
const graph=host.innerHTML;v.select('node','luna');const speech=host.innerHTML;v.select('node','core');
out({graph,speech,task:host.innerHTML,errors});""", {"snap": load("architecture_snapshot_assistant.json")})
    graph = out["graph"]
    assert out["errors"] == []
    assert 'data-arch-edge="core.speech-&gt;voice.speech_in"' not in graph  # L5 : aucune arête Task -> Voice
    for edge in ("core.reports-&gt;luna.reports", "luna.queries-&gt;core.queries", "luna.speech-&gt;voice.speech_in"):
        assert f'data-arch-edge="{edge}"' in graph
    for words in ("comptes rendus", "interrogation · réponse", "briefing · parole"):
        assert f"<span>{words}</span>" in graph
    assert "arch-edge m-governed ch-speech on" in graph and " on fb" not in graph  # aucun repli dessiné
    assert "Dernière décision" in out["speech"] and "a briefé en silence" in out["speech"]
    assert "Dernier saut" in out["speech"] and "1,8 s" in out["speech"] and "data-arch-deadlines>0<" in out["speech"]
    assert "Rend compte à Speech." in out["task"]


def test_unbound_speech_draws_the_historical_edge_only_as_a_distinct_fallback(tmp_path):
    out = run(tmp_path, CANVAS_PRELUDE, """
const v=A.mount(host,{adapter:A.createFixtureAdapter(DATA.snap),...clock});await v.ready;
const graph=host.innerHTML;v.togglePanel('legend');const legend=host.innerHTML;v.select('node','core');
out({graph,legend,task:host.innerHTML,errors});""", {"snap": load("architecture_snapshot_assistant_unbound.json")})
    graph = out["graph"]
    assert 'data-arch-edge="core.speech-&gt;voice.speech_in"' in graph
    assert "arch-edge m-governed ch-speech on fb" in graph and "<span>repli · parole directe</span>" in graph
    assert "luna.speech-" not in graph and "core.reports-" not in graph  # aucune arête de Speech sans Speech
    assert "<strong>Repli</strong>" in out["legend"]
    assert "Parle directement à la voix" in out["task"]


def test_the_hot_path_deadline_pulses_speech_to_voice_with_its_own_tone_and_is_counted(tmp_path):
    speech_voice = "luna.speech->voice.speech_in"
    step = {"activity_id": "bact_9", "event": "maestro_brain.noop", "role": "speech", "phase": "noop",
            "at": "2026-12-10T09:30:24Z", "trigger": "event", "reason_code": "speech_deadline",
            "targets": {"node": "luna", "connections": [speech_voice], "tone": "warn"}}
    feeds = [{"ok": True, "activities": [], "latest": "bact_1", "reset": False},
             {"ok": True, "activities": [step], "latest": "bact_9", "reset": False}]
    out = run(tmp_path, CANVAS_PRELUDE, """
const a=A.createFixtureAdapter(DATA.snap,{activity:DATA.feeds});const v=A.mount(host,{adapter:a,...clock});await v.ready;
await fire();await fire();v.togglePanel('state');const state=host.innerHTML;v.togglePanel('state');v.select('node','luna');
out({pulsed:state,insp:host.innerHTML,errors});""", {"snap": load("architecture_snapshot_assistant.json"), "feeds": feeds})
    assert f'<g data-arch-edge="{speech_voice.replace(">", "&gt;")}" class="pulse tone-warn">' in out["pulsed"]
    assert "li class=\"tone-warn\"" in out["pulsed"]
    assert "data-arch-deadlines>1<" in out["insp"]


def test_each_served_activity_step_pulses_its_node_and_link_then_the_graph_is_reread(tmp_path):
    step = {"activity_id": "bact_2", "event": "maestro_brain.woken", "role": "ui", "phase": "woken",
            "at": "2026-12-09T10:00:05Z", "trigger": "event",
            "targets": {"node": "tool_brain", "connections": [UI_LINK], "tone": "ok"}}
    old = {**step, "activity_id": "bact_1", "at": "2026-12-09T09:59:00Z"}
    feeds = [{"ok": True, "activities": [old], "latest": "bact_1", "reset": False},
             {"ok": True, "activities": [step], "latest": "bact_2", "reset": False},
             {"ok": True, "activities": [], "latest": "bact_2", "reset": False}]
    out = run(tmp_path, CANVAS_PRELUDE, """
const a=A.createFixtureAdapter(DATA.snap,{activity:DATA.feeds});const v=A.mount(host,{adapter:a,...clock});await v.ready;
await fire();const primed=host.innerHTML;const loadsAfterPrime=a.calls.filter(c=>c[0]==='load').length;
await fire();const pulsed=host.innerHTML;v.togglePanel('state');const state=host.innerHTML;
await fire();
out({primed,pulsed,state,calls:a.calls,loadsAfterPrime,next:timers.map(t=>t.ms),errors,
     live:v.state.live,cursor:v.state.activity.cursor});""",
              {"snap": load("architecture_snapshot_assistant.json"), "feeds": feeds})
    # Première lecture : l'historique, sans pulsation (ce n'est pas « maintenant »).
    assert " pulse " not in out["primed"] and 'class="pulse' not in out["primed"]
    # Étape nouvelle : le nœud de l'UI Brain et la liaison du PA pulsent, puis le graphe est relu sans indicateur.
    assert 'data-arch-node="tool_brain"' in out["pulsed"] and "pulse tone-ok" in out["pulsed"]
    assert f'<g data-arch-edge="{UI_LINK.replace(">", "&gt;")}" class="pulse tone-ok">' in out["pulsed"]
    loads = [c for c in out["calls"] if c[0] == "load"]
    assert len(loads) == out["loadsAfterPrime"] + 1
    assert [c[1] for c in out["calls"] if c[0] == "loadActivity"] == [None, "bact_1", "bact_2"]
    assert out["cursor"] == "bact_2" and out["live"].startswith("Activité : UI Brain · réveillé")
    assert "Activité des cerveaux" in out["state"] and "UI Brain · réveillé · 10:00:05" in out["state"]
    assert out["next"] == [1850, 3000] and out["errors"] == []


def test_an_unreadable_feed_is_said_once_and_polled_slower(tmp_path):
    feeds = [{"error": {"code": "maestro_brains_unreachable", "message": "Symphonia n’a pas répondu."}}]
    out = run(tmp_path, CANVAS_PRELUDE, """
const a=A.createFixtureAdapter(DATA.snap,{activity:DATA.feeds});const v=A.mount(host,{adapter:a,...clock});await v.ready;
v.togglePanel('state');await fire();await fire();
out({html:host.innerHTML,errors,next:timers.map(t=>t.ms)});""",
              {"snap": load("architecture_snapshot_assistant.json"), "feeds": feeds})
    assert out["errors"] == [["maestro_brains_unreachable", "maestro_brains_unreachable"]]  # une fois par série
    assert "data-arch-activity-problem" in out["html"] and "Symphonia n’a pas répondu." in out["html"]
    assert out["next"] == [15000]


def test_unreadable_roles_are_announced_above_the_graph(tmp_path):
    snap = load("architecture_snapshot_assistant.json")
    snap["maestro_brains"] = {"status": "unavailable", "code": "maestro_brains_core_unreachable",
                              "reason": "Core est injoignable.", "symphonia_origin": None}
    out = run(tmp_path, CANVAS_PRELUDE, """
const v=A.mount(host,{adapter:A.createFixtureAdapter(DATA.snap),...clock});await v.ready;out({html:host.innerHTML});""",
              {"snap": snap})
    assert "data-arch-brains-unavailable" in out["html"] and "Core est injoignable." in out["html"]


def test_local_mode_graph_never_polls_activity(tmp_path):
    out = run(tmp_path, CANVAS_PRELUDE, """
const v=A.mount(host,{adapter:A.createFixtureAdapter(DATA.snap,{activity:[{activities:[]}]}),...clock});await v.ready;
out({timers:timers.length,html:host.innerHTML});""", {"snap": load("architecture_snapshot_duplex.json")})
    assert out["timers"] == 0 and "arch-agent" not in out["html"]


PANEL_PRELUDE = (
    f"const P=require({json.dumps(str(PANEL))});\n"
    "const el=()=>({innerHTML:'',attrs:{},className:'',setAttribute(k,v){this.attrs[k]=v},addEventListener(){},removeEventListener(){},remove(){this.removed=true}});\n"
    "const doc={createElement:el,head:null,activeElement:null,body:null};\n"
    "const host={ownerDocument:doc,children:[],events:[],appendChild(c){this.children.push(c)},dispatchEvent(e){this.events.push([e.type,e.detail]);return true}};\n"
    "const quiet={setInterval:()=>null,clearInterval:()=>{}};\n"
    "const html=w=>w.element.innerHTML.replace(/&#39;/g,\"'\").replace(/&quot;/g,'\"').replace(/&gt;/g,'>').replace(/&lt;/g,'<').replace(/&amp;/g,'&');\n"
)


def test_the_speech_window_leads_with_the_bound_agent_and_a_searchable_served_list(tmp_path):
    out = run(tmp_path, PANEL_PRELUDE, """
const a=P.createFixtureAdapter({luna:DATA.speech});const w=P.open(host,{adapter:a,brainId:'luna',...quiet});await tick();
out({html:html(w),errors});""", {"speech": load("brain_config_speech_assistant.json")})
    h = out["html"]
    assert out["errors"] == []
    assert h.index('data-bcp-field="symphonia"') < h.index('data-bcp-field="connections"')
    assert 'data-bcp-holder' in h and "<strong>Speech Brain</strong>" in h
    assert 'href="http://127.0.0.1:4806/agents/speech_brain"' in h and "Ouvrir dans Symphonia" in h
    assert 'placeholder="Rechercher un agent…"' in h and "4 servis par Symphonia" in h
    assert 'data-bcp-value="old_helper"' in h and "Désactivé dans Symphonia : activez-le avant de le lier." in h
    assert 'data-bcp-radio="role_enabled"' in h and 'data-bcp-input="rebrief_max_items"' in h and 'max="12"' in h
    assert 'data-bcp-input="model"' not in h and "Modèle" not in h.split('data-bcp-field="symphonia"')[0]


def test_one_apply_sends_one_symphonia_patch_with_agent_switch_and_settings(tmp_path):
    speech = load("brain_config_speech_assistant.json")
    after = json.loads(json.dumps(speech))
    after["fields"]["agent"]["value"] = "ui_brain"
    after["revision"] = "c-after"
    out = run(tmp_path, PANEL_PRELUDE, """
const a=P.createFixtureAdapter({luna:DATA.speech});const w=P.open(host,{adapter:a,brainId:'luna',...quiet});await tick();
w.setDraft('agent','ui_brain');w.setDraft('role_enabled','off');w.setDraft('rebrief_max_items',3);
w.setDraft('agent','old_helper');w.setDraft('agent','ui_brain');
a.script({result:{ok:true,changed:true,applies:'live',config:DATA.after}});
const r=await w.apply();
out({r,patches:a.calls.filter(c=>c[0]==='patch'),html:html(w),errors});""", {"speech": speech, "after": after})
    assert out["r"]["ok"] is True and out["r"]["done"] == ["symphonia"]
    assert out["patches"] == [["patch", "luna", {"base_revision": speech["revision"], "symphonia": {
        "agent_id": "ui_brain", "enabled": False, "settings": {"rebrief_max_items": 3}}}]]
    assert "Rôle Symphonia : enregistré, effectif immédiatement." in out["html"]


def test_a_symphonia_refusal_is_shown_with_its_code_and_the_draft_is_kept(tmp_path):
    out = run(tmp_path, PANEL_PRELUDE, """
const a=P.createFixtureAdapter({luna:DATA.speech});const w=P.open(host,{adapter:a,brainId:'luna',...quiet});await tick();
w.setDraft('agent','ui_brain');
a.script({result:{ok:false,status:409,code:'brain_agent_unavailable',reason:'Cet agent est désactivé.',field:'symphonia',config:DATA.speech}});
const r=await w.apply();out({r,html:html(w),draft:w.state.draft});""", {"speech": load("brain_config_speech_assistant.json")})
    assert out["r"]["code"] == "brain_agent_unavailable" and out["draft"] == {"agent": "ui_brain"}
    assert "Refusé : Rôle Symphonia" in out["html"] and "Cet agent est désactivé." in out["html"]
    assert "brain_agent_unavailable" in out["html"]


def test_ui_forms_toggle_in_served_order_and_an_unreadable_role_is_said(tmp_path):
    ui = load("brain_config_ui_assistant.json")
    down = json.loads(json.dumps(ui))
    down["symphonia"] = {"role": "ui", "status": "unavailable", "code": "maestro_brains_core_unreachable",
                         "reason": "Core est injoignable.", "origin": None, "switchable": True}
    out = run(tmp_path, PANEL_PRELUDE, """
const a=P.createFixtureAdapter({tool_brain:DATA.ui,luna:DATA.down});
const w=P.open(host,{adapter:a,brainId:'tool_brain',...quiet});await tick();
w.setDraft('preferred_forms',['browser']);const one=w.state.draft.preferred_forms;
const h1=html(w);
const w2=P.open(host,{adapter:a,brainId:'luna',...quiet});w2.confirm(true);await tick();
out({one,h1,h2:html(w2)});""", {"ui": ui, "down": down})
    assert out["one"] == ["browser"]
    assert 'data-bcp-toggle="preferred_forms" data-bcp-value="browser"' in out["h1"] and "1 / 4" in out["h1"]
    assert "Rôle de Symphonia illisible" in out["h2"] and "Core est injoignable." in out["h2"]
    assert "maestro_brains_core_unreachable" in out["h2"]
