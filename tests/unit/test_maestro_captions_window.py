"""Les sous-titres de la fenêtre de Maestro (`control_center_work.js`, `maestroCaptions` ; § 8 ter).

Épinglé sur le vrai code exécuté dans node (horloge, minuteries et DOM à la main) :
- seule la phrase en cours s'affiche, entière ; une phrase très longue passe par tranches de mots, sans « … » ;
- le texte reste 2,5 s après la fin de la parole puis s'efface, et ne revient pas au début de la parole suivante ;
- un sous-titre effacé par Voice (barge-in) disparaît tout de suite ; un vieux sous-titre trouvé au chargement ne
  s'affiche pas ;
- lecture rapide (200 ms) pendant la parole, lente (600 ms) sinon, aucune page masquée, une à la fois ;
- une enveloppe étrangère n'est jamais appliquée, un échec est dit une fois ; un 404 arrête la lecture.
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]
WORK = ROOT / "jarvis" / "runtime" / "control_center_work.js"
START = "  /* ---- maestro captions"
END = "  /* ---- end of the maestro captions ---- */"


def captions_source() -> str:
    source = WORK.read_text(encoding="utf-8")
    return source[source.index(START):source.index(END)]


HARNESS = r"""
let clock=0;const timers=[];let timerSeq=0;
const setTimeout=(fn,ms)=>{timerSeq+=1;timers.push({id:timerSeq,at:clock+ms,fn});return timerSeq};
const clearTimeout=id=>{const i=timers.findIndex(t=>t.id===id);if(i>=0)timers.splice(i,1)};
const performance={now:()=>clock};
const listeners={};
function element(tag){
  const classes=new Set();
  return {tag,id:'',className:'',textContent:'',isConnected:true,attrs:{},children:[],
    setAttribute(k,v){this.attrs[k]=v},appendChild(c){this.children.push(c);return c},
    classList:{toggle(name,on){if(on)classes.add(name);else classes.delete(name)},contains:n=>classes.has(n)}};
}
const app=element('div');const head=element('head');const byId={app};
const document={visibilityState:'visible',head,body:element('body'),
  addEventListener(type,fn){(listeners[type]=listeners[type]||[]).push(fn)},
  getElementById(id){return byId[id]||null},
  createElement(tag){const el=element(tag);return new Proxy(el,{set(t,k,v){t[k]=v;if(k==='id')byId[v]=t;return true}})}};
const window={};
const errors=[],warns=[],infos=[];
const console={error:(...a)=>errors.push(a.join(' ')),warn:(...a)=>warns.push(a.join(' ')),info:(...a)=>infos.push(a.join(' '))};
let answers=[];const fetched=[];let inFlight=0,maxInFlight=0;
async function fetch(url,opts){
  fetched.push({url,at:clock,cache:opts&&opts.cache});inFlight+=1;maxInFlight=Math.max(maxInFlight,inFlight);
  try{const next=answers.length>1?answers.shift():answers[0];if(!next)throw new Error('connection refused');
    if(next.status&&next.status!==200)return {ok:false,status:next.status,json:async()=>({})};
    return {ok:true,status:200,json:async()=>next}}
  finally{inFlight-=1}
}
const AbortController=undefined;
const cap=(text,state='speaking',id='s1',extra={})=>({schema:'maestro.caption',schema_version:1,online:true,state,id,
  text,final:false,age_ms:0,...extra});
async function flush(){for(let i=0;i<10;i+=1)await Promise.resolve()}
async function advance(ms){
  const end=clock+ms;
  for(;;){await flush();timers.sort((a,b)=>a.at-b.at);const due=timers[0];if(!due||due.at>end)break;
    timers.shift();clock=Math.max(clock,due.at);due.fn()}
  clock=end;await flush();
}
const node=()=>byId.maestroCaption;
const seen=()=>{const el=node();return el&&el.classList.contains('on')?el.textContent:''};
"""


def run_node(tmp_path: Path, body: str) -> dict:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node absent")
    script = tmp_path / "maestro-captions-window.cjs"
    script.write_text(HARNESS + captions_source() + "\n(async()=>{" + body + "})().catch(e=>{process.stderr.write(String(e.stack));process.exit(1)});\n",
                      encoding="utf-8")
    result = subprocess.run([node, str(script)], capture_output=True, text=True, encoding="utf-8", timeout=30, check=False)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_only_the_sentence_being_spoken_shows_whole(tmp_path: Path):
    result = run_node(tmp_path, r"""
const w=maestroCaptions.captionWindow;
const long='Je vais vous montrer '+Array.from({length:40},(_,i)=>`élément${i}`).join(' ')+' pour finir';
process.stdout.write(JSON.stringify({
  empty:w('  '),one:w('Bonjour, je regarde.'),two:w('Bonjour.  Je   regarde ça'),three:w('Oui ! Et alors ? Voilà…'),
  long:w(long),limit:maestroCaptions.CHUNK_CHARS,words:long.split(' ')}));
""")
    assert result["empty"] == ""
    assert result["one"] == "Bonjour, je regarde."
    assert result["two"] == "Je regarde ça"
    assert result["three"] == "Voilà…"
    assert len(result["long"]) <= result["limit"] and result["long"].endswith("pour finir")
    assert "…" not in result["long"] and set(result["long"].split(" ")) <= set(result["words"])


def test_the_caption_follows_speech_then_holds_and_never_comes_back(tmp_path: Path):
    result = run_node(tmp_path, r"""
const trail=[];
answers=[cap('Bonjour')];maestroCaptions.sync();await advance(10);trail.push(seen());
answers=[cap('Bonjour, je regarde.')];await advance(200);trail.push(seen());
answers=[cap('Bonjour, je regarde.','listening')];await advance(200);trail.push(seen());
await advance(2000);trail.push(seen());
await advance(600);trail.push(seen());                         // 2,5 s passées : effacé
answers=[cap('Bonjour, je regarde.','speaking')];await advance(600);trail.push(seen());  // nouvelle parole, ancien texte
answers=[cap('Voilà le résultat.','speaking','s2')];await advance(600);trail.push(seen());
process.stdout.write(JSON.stringify({trail,label:node().attrs['aria-label'],role:node().attrs.role}));
""")
    assert result["trail"] == ["Bonjour", "Bonjour, je regarde.", "Bonjour, je regarde.", "Bonjour, je regarde.",
                               "", "", "Voilà le résultat."]
    assert result["label"] == "Sous-titres de Maestro" and result["role"] == "status"


def test_a_barge_in_erases_at_once_and_an_old_caption_is_not_shown_on_load(tmp_path: Path):
    result = run_node(tmp_path, r"""
answers=[cap('Ancienne phrase.','listening','s0',{age_ms:30000})];maestroCaptions.sync();await advance(10);
const onLoad=seen();
answers=[cap('Je vais vous')];await advance(600);const speaking=seen();
answers=[cap('','listening',null,{id:null,age_ms:null})];await advance(200);const cut=seen();
process.stdout.write(JSON.stringify({onLoad,speaking,cut}));
""")
    assert result == {"onLoad": "", "speaking": "Je vais vous", "cut": ""}


def test_reads_fast_while_speaking_slow_otherwise_never_hidden(tmp_path: Path):
    result = run_node(tmp_path, r"""
answers=[cap('','idle',null)];maestroCaptions.sync();await advance(1800);
const slow=fetched.map(f=>f.at);
answers=[cap('Oui.')];await advance(800);
const fast=fetched.slice(slow.length).map(f=>f.at);
const before=fetched.length;
document.visibilityState='hidden';listeners.visibilitychange.forEach(f=>f());await advance(3000);
const hidden=fetched.length-before;
document.visibilityState='visible';listeners.visibilitychange.forEach(f=>f());await advance(10);
process.stdout.write(JSON.stringify({slow,fast,hidden,resumed:fetched.length-before-hidden,maxInFlight,
  cache:fetched.every(f=>f.cache==='no-store'),urls:[...new Set(fetched.map(f=>f.url))]}));
""")
    assert result["slow"] == [0, 600, 1200, 1800]
    assert result["fast"] == [2400, 2600]  # dès que Maestro parle : toutes les 200 ms
    assert result["hidden"] == 0 and result["resumed"] == 1
    assert result["maxInFlight"] == 1 and result["cache"] is True
    assert result["urls"] == ["/api/maestro/caption"]


def test_a_foreign_envelope_is_ignored_failures_said_once_and_404_stops(tmp_path: Path):
    result = run_node(tmp_path, r"""
answers=[{schema:'maestro.activity',schema_version:1,online:true,state:'speaking',text:'piège'}];
maestroCaptions.sync();await advance(1300);
const foreign=seen();const warned=warns.length;
answers=[cap('Revenu.')];await advance(600);const back=seen();
answers=[{status:404}];await advance(1000);const count=fetched.length;await advance(3000);
process.stdout.write(JSON.stringify({foreign,warned,back,infos,stoppedReads:fetched.length-count,
  running:maestroCaptions.state().running,warns}));
""")
    assert result["foreign"] == "" and result["warned"] == 1
    assert result["back"] == "Revenu." and result["infos"] == ["[maestro] caption_recovered"]
    assert result["stoppedReads"] == 0 and result["running"] is False
    assert any("caption_route_absent" in line for line in result["warns"])
