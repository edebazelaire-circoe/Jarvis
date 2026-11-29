"""La boule de la fenêtre lit l'activité au même rythme que l'accueil de Symphonia (§ 8 bis, Slice 05).

« Exactement la même activité que dans sa fenêtre » : Symphonia Desktop lit `GET /api/maestro/activity` toutes les
200 ms pour la boule de son accueil ; la boule Cosmos de cette fenêtre ne l'apprenait que par `/api/status`, sondé
chaque seconde — jusqu'à une seconde de retard sur l'accueil (mesuré : 22 à 928 ms). Le suiveur de
`control_center_work.js` (`orbActivity`) la lit désormais à 200 ms, tant que Cosmos est actif ET la page visible.

Épinglé ici, sur le vrai code du suiveur exécuté dans node (horloge et minuteries à la main) :
- Cosmos visible : une lecture à la fois, la suivante 200 ms après le début de la précédente, l'état appliqué une fois
  par changement, une lecture plus ancienne de la même époque ignorée ;
- page masquée, autre thème : plus aucune lecture ; de retour : elle reprend ;
- tant qu'une lecture a moins d'une seconde, `/api/status` ne repeint pas la boule (il la reprend sinon) ;
- un échec est dit une fois par série, son retour aussi ; une enveloppe étrangère n'est jamais appliquée ;
- `/api/status` reste sondé chaque seconde pour tout le reste.
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]
WORK = ROOT / "jarvis" / "runtime" / "control_center_work.js"
PAGE = ROOT / "jarvis" / "runtime" / "control_center.html"
START = "  /* ---- maestro activity follower"
END = "  /* ---- end of the maestro activity follower ---- */"


def follower_source() -> str:
    source = WORK.read_text(encoding="utf-8")
    bridge = source[source.index("  function bridgeStatusApi(){"):source.index(START)]
    return bridge + source[source.index(START):source.index(END)]


HARNESS = r"""
let clock=0;const timers=[];let timerSeq=0;
const setTimeout=(fn,ms)=>{timerSeq+=1;timers.push({id:timerSeq,at:clock+ms,fn});return timerSeq};
const clearTimeout=id=>{const i=timers.findIndex(t=>t.id===id);if(i>=0)timers.splice(i,1)};
const performance={now:()=>clock};
const THEME_ID='cosmos';
const VALID_STATES=new Set(['idle','sleep','waiting','listening','thinking','speaking']);
const applied=[];let active='cosmos';
const apiObject={snapshot:{state:'idle',online:false},current:()=>active,
  setState(next){this.snapshot={state:next.state,online:next.online};applied.push(`${next.state}:${next.online}`)}};
const listeners={};
const document={visibilityState:'visible',addEventListener(type,fn){(listeners[type]=listeners[type]||[]).push(fn)}};
const errors=[],warns=[],infos=[];
const console={error:(...a)=>errors.push(a.join(' ')),warn:(...a)=>warns.push(a.join(' ')),info:(...a)=>infos.push(a.join(' '))};
let answers=[];const fetched=[];let inFlight=0,maxInFlight=0;
async function fetch(url,opts){
  fetched.push({url,at:clock,cache:opts&&opts.cache});inFlight+=1;maxInFlight=Math.max(maxInFlight,inFlight);
  try{const next=answers.shift();if(!next)throw new Error('connection refused');
    if(next.status&&next.status!==200)return {ok:false,status:next.status,json:async()=>({})};
    return {ok:true,status:200,json:async()=>next}}
  finally{inFlight-=1}
}
const AbortController=undefined;
let statusValue={voice_state:'idle',voice_online:false};
let api=async()=>statusValue;
const env=(state,seq,online=true,epoch='e1')=>({schema:'maestro.activity',schema_version:1,epoch,seq,at:0,online,state});
async function flush(){for(let i=0;i<10;i+=1)await Promise.resolve()}
async function advance(ms){
  const end=clock+ms;
  for(;;){await flush();timers.sort((a,b)=>a.at-b.at);const due=timers[0];if(!due||due.at>end)break;
    timers.shift();clock=Math.max(clock,due.at);due.fn()}
  clock=end;await flush();
}
"""


def run_node(tmp_path: Path, body: str) -> dict:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node absent")
    script = tmp_path / "orb-activity-window.cjs"
    script.write_text(HARNESS + follower_source() + "\n(async()=>{" + body + "})().catch(e=>{process.stderr.write(String(e.stack));process.exit(1)});\n",
                      encoding="utf-8")
    result = subprocess.run([node, str(script)], capture_output=True, text=True, encoding="utf-8", timeout=30, check=False)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_cosmos_visible_reads_every_200_ms_and_applies_each_change_once(tmp_path: Path):
    result = run_node(tmp_path, r"""
answers=[env('waiting',1),env('waiting',1),env('thinking',2),env('speaking',3),env('thinking',2)];
orbActivity.sync();
await advance(1000);
process.stdout.write(JSON.stringify({fetched:fetched.map(f=>[f.url,f.at,f.cache]),applied,maxInFlight,
  every:orbActivity.EVERY_MS,fresh:orbActivity.fresh(),state:orbActivity.state()}));
""")
    assert [url for url, _at, _cache in result["fetched"]][:5] == ["/api/maestro/activity"] * 5
    assert [at for _url, at, _cache in result["fetched"]][:5] == [0, 200, 400, 600, 800]
    assert all(cache == "no-store" for _url, _at, cache in result["fetched"])
    assert result["every"] == 200, "le même rythme que Desktop (MAESTRO_ACTIVITY_POLL_MS)"
    # waiting une seule fois ; le seq 2 revenu après le 3 de la même époque est ignoré.
    assert result["applied"] == ["waiting:true", "thinking:true", "speaking:true"]
    assert result["maxInFlight"] == 1
    assert result["state"]["seq"] == 3


def test_hidden_page_or_another_theme_reads_nothing_and_resumes(tmp_path: Path):
    result = run_node(tmp_path, r"""
answers=Array.from({length:50},(_,i)=>env('waiting',1));
orbActivity.sync();await advance(400);
const before=fetched.length;
document.visibilityState='hidden';listeners.visibilitychange.forEach(f=>f());
await advance(2000);
const hidden=fetched.length-before;
document.visibilityState='visible';listeners.visibilitychange.forEach(f=>f());
await advance(400);
const resumed=fetched.length-before-hidden;
active='circuit-board';orbActivity.stop();
const afterTheme=fetched.length;await advance(2000);
active='circuit-board';orbActivity.sync();await advance(1000);
process.stdout.write(JSON.stringify({before,hidden,resumed,themeReads:fetched.length-afterTheme,running:orbActivity.state().running}));
""")
    assert result["before"] >= 2
    assert result["hidden"] == 0
    assert result["resumed"] >= 2
    assert result["themeReads"] == 0 and result["running"] is False


def test_a_fresh_reading_owns_the_orb_and_status_takes_it_back_otherwise(tmp_path: Path):
    result = run_node(tmp_path, r"""
bridgeStatusApi();await flush();
const initial=applied.slice();
answers=[env('speaking',1)];
orbActivity.sync();await advance(10);
statusValue={voice_state:'thinking',voice_online:true};
await api('/api/status');
const whileFresh=apiObject.snapshot.state;
await advance(1300);                       // no more answers: every reading fails
await api('/api/status');
const afterStale=apiObject.snapshot.state;
process.stdout.write(JSON.stringify({initial,whileFresh,afterStale,errors,warns,fresh:orbActivity.fresh()}));
""")
    assert result["initial"] == ["idle:false"]
    assert result["whileFresh"] == "speaking", "/api/status ne repeint pas une boule qu'une lecture fraîche porte"
    assert result["afterStale"] == "thinking"
    assert result["fresh"] is False
    # Un échec n'éteint rien (la boule reste juste par /api/status) : un avertissement par série, jamais une erreur.
    assert result["errors"] == []
    assert len(result["warns"]) == 1 and "orb_activity_read_failed" in result["warns"][0]


def test_failures_are_said_once_per_series_a_foreign_envelope_is_never_applied_a_missing_route_stops(tmp_path: Path):
    result = run_node(tmp_path, r"""
answers=[env('listening',1),{status:500},{status:500},{schema:'jarvis.launcher-state',schema_version:2},
  {...env('dancing',4)},env('waiting',5),{status:404},env('speaking',6)];
orbActivity.sync();await advance(2400);
process.stdout.write(JSON.stringify({applied,errors,warns,infos,reads:fetched.length,running:orbActivity.state().running}));
""")
    assert result["applied"] == ["listening:true", "waiting:true"]
    assert result["errors"] == []
    # 500 / 500 / étrangère / inconnue : UNE série ; puis la route absente, qui arrête la lecture rapide.
    assert [w.split()[0:2] for w in result["warns"]] == [["[cosmos]", "orb_activity_read_failed"], ["[cosmos]", "orb_activity_route_absent"]]
    assert result["infos"] == ["[cosmos] orb_activity_recovered"]
    assert result["reads"] == 7 and result["running"] is False


def test_the_rest_of_the_page_keeps_its_one_second_status_poll_and_only_cosmos_starts_the_fast_read():
    page = PAGE.read_text(encoding="utf-8")
    work = WORK.read_text(encoding="utf-8")
    assert "setInterval(refreshStatus,1000)" in page
    assert "mount(){setCosmosTools(true);cosmosRenderer.mount();orbActivity.sync()}" in work
    assert "unmount(){orbActivity.stop();cosmosRenderer.unmount();setCosmosTools(false)}" in work
    circuit = work[work.index("id:'circuit-board'"):work.index("id:'cosmos'")]
    assert "orbActivity" not in circuit
