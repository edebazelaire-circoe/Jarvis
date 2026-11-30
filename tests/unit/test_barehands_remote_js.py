"""La main pilote Symphonia, côté page : cible de session, images C4, publication (Slice 04 de maestro-hands-welcome-open-pages).

Contrat C4 (`docs/barehands-contracts.md` § 18) ; code : `jarvis/runtime/control_center_barehands_remote.js` (modèle pur)
et `Core.createInteractionRoute` dans `jarvis/runtime/control_center_barehands.js`. Exécutés par node, sur le **vrai**
contrôleur Bare Hands devant une main synthétique (`tests/fixtures/barehands_benchmark_driver.cjs`, `landmarksAt`) :

- la cible suit le lecteur, le choix de la personne et le parcours ouvert ;
- en cible `symphonia` la couche DOM de la page ne reçoit **rien** (ni survol, ni clic) pendant que le suivi, le
  pincement et l'intention de pointer tournent ; le clic gauche, le clic droit et le glisser produisent les séquences
  des fixtures partagées, et chaque image produite passe la validation du serveur (`jarvis/domain/barehands_remote.py`) ;
- le point visé est normalisé dans le cadre de travail : la même main donne la même image quelle que soit la taille de
  la fenêtre ;
- la publication tient au plus 60 images par seconde sans perdre un événement, envoie un appui tout de suite, ne
  renvoie pas un lot refusé et recule sur une panne de transport ;
- `activate()` pendant un démarrage attend ce démarrage (la capacité `barehands` du PA allume puis active).
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

import pytest

from jarvis.domain import barehands_remote as vocab

ROOT = Path(__file__).resolve().parents[2]
REMOTE = ROOT / "jarvis" / "runtime" / "control_center_barehands_remote.js"
DRIVER = ROOT / "tests" / "fixtures" / "barehands_benchmark_driver.cjs"
FIXTURES = ROOT / "tests" / "fixtures" / "barehands_remote"


def run_node(tmp_path: Path, source: str) -> object:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node absent")
    script = tmp_path / "barehands-remote.cjs"
    script.write_text(
        f"const D=require({json.dumps(str(DRIVER))});\n"
        f"const R=require({json.dumps(str(REMOTE))});\n"
        "const {B,C,landmarksAt}=D;\n"
        "const out=v=>process.stdout.write(JSON.stringify(v));\n"
        + RIG
        + "(async()=>{" + source + "})().catch(e=>{console.error(e&&e.stack||e);process.exit(1)});",
        encoding="utf-8",
    )
    completed = subprocess.run([node, str(script)], capture_output=True, text=True, encoding="utf-8", timeout=60,
                               check=False)
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


#: Le vrai contrôleur, son interaction routée devant une couche DOM qui note chaque appel, et le constructeur d'images
#: branché comme la page le branche (`frames(fn)`). La main : `landmarksAt` du banc (miroir, marge, paume de 0,08) ;
#: `second` rapproche le bout du majeur du pouce (pincement secondaire, clic droit).
RIG = r"""
async function rig(o){
  const opts=o||{};
  const vp=opts.viewport||{width:1280,height:720};
  const state={now:0,videoTime:0,result:{landmarks:[]}};
  const frames=new Map();let id=0;let controller=null;
  const dom={calls:[],hover(){this.calls.push('hover')},click(){this.calls.push('click');return true},
    clear(){this.calls.push('clear')},takeClicks(){this.calls.push('takeClicks');return []},
    refusal(){this.calls.push('refusal');return ''},targets(){this.calls.push('targets');return []},
    captures(){this.calls.push('captures');return []}};
  const route=B.createInteractionRoute({dom,semantics:()=>controller.semantics(),now:()=>state.now,viewport:()=>vp});
  const builder=R.createFrameBuilder({createSlotAllocator:C.createSlotAllocator,timeOrigin:1764500000000});
  const built=[];
  route.frames(m=>built.push(builder.build({lifecycle:'active',target:route.routed()?'symphonia':'control_center',
    tokens:m.tokens,events:m.events,contacts:m.contacts,viewport:m.viewport})));
  if(opts.routed!==false)route.route(true);
  controller=B.createController({options:{},getUserMedia:async()=>({getTracks:()=>[],getVideoTracks:()=>[]}),
    createLandmarker:async()=>({detectForVideo:()=>state.result,close(){}}),
    attachVideo:async()=>({element:{},width:480,height:480,currentTime:()=>state.videoTime,dispose(){}}),
    overlay:{mount(){},unmount(){},render(){},watch(){}},interaction:route,captures:()=>route.captures(),
    requestFrame:fn=>{const i=++id;frames.set(i,fn);return i},cancelFrame:i=>frames.delete(i),
    now:()=>state.now,viewport:()=>vp,onStatus:()=>{}});
  await controller.activate();
  const hand=(x,y,gap,second)=>{
    const lm=landmarksAt({x,y,gap,posture:'aim'},vp);
    if(second)lm[12]={x:lm[4].x+.004,y:lm[4].y,z:0};
    return lm;
  };
  return {vp,dom,route,builder,built,controller,
    tick(){state.now+=1000/30;state.videoTime+=1;const p=[...frames.values()];frames.clear();p.forEach(f=>f())},
    hold(n,x,y,gap,second){for(let i=0;i<n;i+=1){state.result={landmarks:[hand(x,y,gap,second)]};this.tick()}},
    events(){return built.flatMap(f=>f.events)}};
}
"""


def fixture_events(name: str) -> list[tuple[str, str, str]]:
    sequence = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    return [(e["phase"], e["channel"], e["intent"]) for frame in sequence for e in frame["events"]]


def compress(events: list[tuple[str, str, str]]) -> list[tuple[str, str, str]]:
    """Une suite de `move` identiques n'en fait qu'un : la fixture en montre deux ou trois, le moteur une par image."""

    out: list[tuple[str, str, str]] = []
    for event in events:
        if not out or event != out[-1] or event[0] != "move":
            out.append(event)
    return out


# ------------------------------------------------------------------------------------------- la cible


def test_the_target_follows_the_reader_the_choice_and_the_open_flow(tmp_path):
    seen = run_node(tmp_path, r"""
      const t=o=>{const r=R.effectiveTarget(o);return [r.target,r.reason,r.flow]};
      out({
        nobody:t({consumer:false}),
        nobodyChoseSymphonia:t({consumer:false,choice:'symphonia'}),
        reader:t({consumer:true}),
        readerChoseMaestro:t({consumer:true,choice:'control_center'}),
        readerChoseSymphonia:t({consumer:true,choice:'symphonia'}),
        calibration:t({consumer:true,choice:'symphonia',flow:'calibration'}),
        lifecycle:[R.frameLifecycle({lifecycle:'off',starting:true}),R.frameLifecycle({lifecycle:'sleep'}),
          R.frameLifecycle({lifecycle:'nonsense'}),R.frameLifecycle(null)],
      });
    """)
    assert seen["nobody"] == ["control_center", "no_consumer", None]
    assert seen["nobodyChoseSymphonia"] == ["control_center", "no_consumer", None], "pas de lecteur, rien à piloter"
    assert seen["reader"] == ["symphonia", "default", None], "un lecteur connecté : la cible par défaut"
    assert seen["readerChoseMaestro"] == ["control_center", "chosen", None]
    assert seen["readerChoseSymphonia"] == ["symphonia", "chosen", None]
    assert seen["calibration"] == ["control_center", "flow", "calibration"], "un parcours suspend la cible"
    assert seen["lifecycle"] == ["starting", "sleep", "off", "off"]


# ------------------------------------------------------------------------------------------- le vrai moteur


def test_a_left_click_on_symphonia_never_touches_the_page_and_matches_the_fixture(tmp_path):
    seen = run_node(tmp_path, r"""
      const r=await rig();
      r.hold(40,400,300,.65);    // la main se pose et vise (intention de pointer établie)
      r.hold(5,400,300,.12);     // pincement bref
      r.hold(10,400,300,.65);    // relâché
      const pointing=r.built.filter(f=>f.hands.length&&f.hands[0].shown).length;
      out({frames:r.built,dom:r.dom.calls,routed:r.route.routed(),state:r.controller.state(),pointing,
        stats:r.builder.stats()});
    """)
    assert seen["state"] == "active" and seen["routed"] is True
    assert set(seen["dom"]) <= {"clear"}, "en cible symphonia la page ne reçoit que des remises à zéro, jamais un survol"
    assert seen["pointing"] > 0, "l'intention de pointer tourne toujours"
    events = [(e["phase"], e["channel"], e["intent"]) for f in seen["frames"] for e in f["events"]]
    assert compress(events) == compress(fixture_events("sequence_left_click.json")) or \
        events == [("down", "primary", "undecided"), ("up", "primary", "click")], events
    hover = json.loads((FIXTURES / "frame_hover.json").read_text(encoding="utf-8"))
    for frame in seen["frames"]:
        parsed = vocab.parse_frame(frame)  # ce que le serveur accepte, rien de plus
        assert parsed == frame
        for hand in frame["hands"]:
            assert tuple(hand) == tuple(hover["hands"][0]), "mêmes clés, même ordre que la fixture"
        for event in frame["events"]:
            assert tuple(event) == vocab.EVENT_KEYS
            assert event["t"] >= 1764500000000, "instant Unix (timeOrigin + horloge du moteur)"
    down = next(e for f in seen["frames"] for e in f["events"] if e["phase"] == "down")
    assert abs(down["x"] - 400 / 1280) < 0.01 and abs(down["y"] - 300 / 720) < 0.01, down


def test_a_right_click_and_a_drag_produce_the_fixture_sequences(tmp_path):
    seen = run_node(tmp_path, r"""
      const r=await rig();
      r.hold(40,600,300,.65);
      r.hold(5,600,300,.65,true);   // pouce + majeur : clic droit
      r.hold(10,600,300,.65);
      const right=r.events().map(e=>[e.phase,e.channel,e.intent]);
      r.built.length=0;
      r.hold(20,300,400,.65);
      r.hold(4,300,400,.12);
      for(let i=0;i<15;i+=1)r.hold(1,300+i*20,400,.12);
      r.hold(10,600,400,.12);
      r.hold(10,600,400,.65);
      const drag=r.events();
      out({right,drag,dom:r.dom.calls,frames:r.built});
    """)
    right = [tuple(e) for e in seen["right"]]
    assert right == fixture_events("sequence_right_click.json"), right
    drag = [(e["phase"], e["channel"], e["intent"]) for e in seen["drag"]]
    assert compress(drag)[:1] == [("down", "primary", "undecided")]
    assert compress(drag)[-2:] == compress(fixture_events("sequence_drag.json"))[-2:], compress(drag)
    moves = [e for e in seen["drag"] if e["phase"] == "move" and e["intent"] == "drag"]
    assert moves and moves[-1]["x"] > moves[0]["x"] + 0.1, "le glisser emporte le point"
    assert set(seen["dom"]) <= {"clear"}
    for frame in seen["frames"]:
        vocab.parse_frame(frame)


def test_the_aim_point_is_normalised_independently_of_the_window_size(tmp_path):
    seen = run_node(tmp_path, r"""
      const at=[];
      for(const vp of [{width:1280,height:720},{width:640,height:360},{width:1920,height:1080}]){
        const r=await rig({viewport:vp});
        r.hold(40,vp.width*.3,vp.height*.6,.65);
        const last=r.built[r.built.length-1];
        at.push([last.hands[0].x,last.hands[0].y]);
      }
      out(at);
    """)
    for x, y in seen:
        assert abs(x - 0.3) < 0.005 and abs(y - 0.6) < 0.005, seen


def test_unrouted_the_page_gets_the_hand_as_before_and_frames_still_flow(tmp_path):
    seen = run_node(tmp_path, r"""
      const r=await rig({routed:false});
      r.hold(30,400,300,.65);
      const before=r.dom.calls.filter(c=>c==='hover').length;
      r.route.route(true);
      const cleared=r.dom.calls[r.dom.calls.length-1];
      const mark=r.dom.calls.length;
      r.hold(10,400,300,.65);
      const after=r.dom.calls.slice(mark);
      r.route.route(false);
      r.hold(5,400,300,.65);
      out({before,cleared,after,back:r.dom.calls.slice(mark).filter(c=>c==='hover').length,frames:r.built.length});
    """)
    assert seen["before"] == 30, "cible control_center : chaque image passe par la couche DOM, comme avant"
    assert seen["cleared"] == "clear", "couper la couche DOM la vide une fois (ce qui était tenu est annulé)"
    assert "hover" not in seen["after"] and "click" not in seen["after"]
    assert seen["back"] == 5
    assert seen["frames"] == 45, "les images partent au lecteur dans les deux régimes"


def test_activate_during_a_start_waits_for_it(tmp_path):
    """La capacité `barehands` du PA écrit l'interrupteur maître puis demande `activate` : la page voit l'interrupteur
    au battement (`enable()` lancé), puis la commande arrive pendant le démarrage."""

    seen = run_node(tmp_path, r"""
      let release=null;const gate=new Promise(r=>{release=r});
      const statuses=[];
      const c=B.createController({options:{},getUserMedia:async()=>{await gate;return {getTracks:()=>[],getVideoTracks:()=>[]}},
        createLandmarker:async()=>({detectForVideo:()=>({landmarks:[]}),close(){}}),
        attachVideo:async()=>({element:{},width:480,height:480,currentTime:()=>0,dispose(){}}),
        overlay:{mount(){},unmount(){},render(){},watch(){}},interaction:{hover(){},click(){},clear(){},takeClicks:()=>[]},
        requestFrame:()=>1,cancelFrame:()=>{},now:()=>0,viewport:()=>({width:100,height:100}),
        onStatus:s=>statuses.push(s.state)});
      const first=c.enable();
      const during=c.state();
      const second=c.enable();
      const woke=c.activate();
      release();
      const results=[await first,await second,await woke];
      // Un démarrage annulé ne laisse pas de promesse partagée derrière lui.
      c.disable();
      const again=await c.enable();
      out({during,results,state:c.state(),again,same:first===second,statuses});
    """)
    assert seen["during"] == "starting"
    assert seen["same"] is True, "un second enable() rend le démarrage en vol"
    assert seen["results"] == ["sleep", "sleep", "active"], seen
    assert seen["again"] == "sleep"


# ------------------------------------------------------------------------------------------- le constructeur


def test_a_move_up_or_cancel_never_leaves_without_its_down(tmp_path):
    seen = run_node(tmp_path, r"""
      const b=R.createFrameBuilder({createSlotAllocator:C.createSlotAllocator,timeOrigin:1000});
      const vp={width:1000,height:500};
      const tok=(id,x,y)=>({id,x,y,shown:true,progress:1});
      const ev=(phase,id,intent,t)=>({phase,channel:'primary',handTrackId:id,intent,t,x:null,y:null});
      const frames=[];
      // Un relâchement dont l'appui n'est jamais parti (cible changée, fenêtre de taille nulle) : rien.
      frames.push(b.build({lifecycle:'active',target:'symphonia',tokens:[tok('a',500,250)],events:[ev('up','a','click',5)],viewport:vp}));
      // Appui sans point (fenêtre de taille nulle) : rien non plus, et son relâchement suit.
      frames.push(b.build({lifecycle:'active',target:'symphonia',tokens:[tok('a',500,250)],events:[ev('down','a','undecided',6)],viewport:{width:0,height:0}}));
      frames.push(b.build({lifecycle:'active',target:'symphonia',tokens:[tok('a',500,250)],events:[ev('up','a','click',7)],viewport:vp}));
      // Un vrai appui, puis la main perdue : l'annulation part au dernier point visé.
      frames.push(b.build({lifecycle:'active',target:'symphonia',tokens:[tok('a',250,100)],events:[ev('down','a','undecided',8)],viewport:vp}));
      frames.push(b.build({lifecycle:'active',target:'symphonia',tokens:[tok('a',300,125)],events:[ev('move','a','drag',9)],viewport:vp}));
      frames.push(b.build({lifecycle:'active',target:'symphonia',tokens:[],events:[ev('cancel','a','drag',10)],viewport:vp}));
      // `approach` n'est jamais publié ; `forget` (cible changée) oublie les appuis partis.
      frames.push(b.build({lifecycle:'active',target:'symphonia',tokens:[tok('b',100,100)],events:[{...ev('approach','b','undecided',11)},ev('down','b','undecided',11)],viewport:vp}));
      b.forget();
      frames.push(b.build({lifecycle:'active',target:'control_center',tokens:[tok('b',100,100)],events:[ev('up','b','click',12)],viewport:vp}));
      out({frames:frames.map(f=>f.events),hands:frames.map(f=>f.hands),stats:b.stats(),held:b.held()});
    """)
    events = seen["frames"]
    assert events[0] == [] and events[1] == [] and events[2] == []
    assert events[3] == [{"phase": "down", "channel": "primary", "slot": 0, "x": 0.25, "y": 0.2,
                          "intent": "undecided", "t": 1008}]
    assert events[4][0]["phase"] == "move" and (events[4][0]["x"], events[4][0]["y"]) == (0.3, 0.25)
    assert events[5] == [{"phase": "cancel", "channel": "primary", "slot": 0, "x": 0.3, "y": 0.25,
                          "intent": "drag", "t": 1010}]
    assert [e["phase"] for e in events[6]] == ["down"]
    assert events[7] == [], "après `forget`, le relâchement d'un appui oublié ne part pas"
    assert seen["hands"][1] == [], "fenêtre de taille nulle : pas de point, pas de main"
    assert seen["held"] == 0
    assert seen["stats"]["skippedEvents"] == 4


# ------------------------------------------------------------------------------------------- la publication


PUBLISHER = r"""
function harness(o){
  const opts=o||{};
  let now=0;const timers=[];const posts=[];const postTimes=[];const logs=[];const answers=[];
  let mode=opts.mode||'ok';
  const p=R.createPublisher({
    now:()=>now,
    setTimeout:(fn,ms)=>{const t={fn,at:now+ms,done:false};timers.push(t);return t},
    clearTimeout:t=>{if(t)t.done=true},
    log:(level,event,data)=>logs.push([level,event,data]),
    onAnswer:body=>answers.push(body),
    post:async body=>{
      posts.push(body.frames.map(f=>({events:f.events.length,lifecycle:f.lifecycle})));
      for(const _ of body.frames)postTimes.push(now);
      if(mode==='down')throw new Error('Failed to fetch');
      if(mode==='refuse')return {status:400,body:{error:{code:'barehands_remote_frame_invalid',message:'x'}}};
      return {status:200,body:{ok:true,remote_consumer:true}};
    },
  });
  const settle=()=>new Promise(r=>setImmediate(r));
  async function advance(ms){
    const end=now+ms;
    for(;;){
      const due=timers.filter(t=>!t.done&&t.at<=end).sort((a,b)=>a.at-b.at)[0];
      if(!due)break;
      now=Math.max(now,due.at);due.done=true;due.fn();await settle();
    }
    now=end;await settle();
  }
  const frame=(events,lifecycle)=>({lifecycle:lifecycle||'active',target:'symphonia',
    hands:[{slot:0,shown:true,x:.5,y:.5,pressed:false,secondary_pressed:false,progress:0}],
    events:Array.from({length:events||0},()=>({phase:'move',channel:'primary',slot:0,x:.5,y:.5,intent:'drag',t:1}))});
  /* Le plus grand nombre d'images envoyées dans une fenêtre d'une seconde. */
  const busiest=()=>postTimes.reduce((best,at,i)=>Math.max(best,postTimes.filter(t=>t>=at&&t<at+1000).length),0);
  return {p,posts,logs,answers,advance,frame,settle,busiest,setNow:v=>{now=v},now:()=>now,setMode:m=>{mode=m}};
}
"""


def test_publication_holds_sixty_frames_per_second_without_losing_an_event(tmp_path):
    seen = run_node(tmp_path, PUBLISHER + r"""
      const h=harness();
      // Une seconde d'images à 125 Hz (8 ms), un événement toutes les 10 images.
      let pushedEvents=0;
      for(let i=0;i<125;i+=1){
        const n=i%10===0?1:0;pushedEvents+=n;
        h.p.push(h.frame(n));
        await h.advance(8);
      }
      await h.advance(500);
      const sentFrames=h.posts.reduce((n,b)=>n+b.length,0);
      const sentEvents=h.posts.reduce((n,b)=>n+b.reduce((m,f)=>m+f.events,0),0);
      out({sentFrames,sentEvents,pushedEvents,batches:h.posts.length,stats:h.p.stats(),answers:h.answers.length,
        busiest:h.busiest()});
    """)
    assert seen["busiest"] <= vocab.MAX_FRAMES_PER_SECOND, seen
    assert seen["sentFrames"] < 125, "les images en trop se sont fondues"
    assert seen["sentEvents"] == seen["pushedEvents"] == 13, "aucun événement perdu en fondant les images"
    assert seen["stats"]["merged"] > 0 and seen["stats"]["queued"] == 0
    assert seen["batches"] <= 40, "pas une requête par image"
    assert seen["answers"] == seen["batches"], "chaque réponse est lue (remote_consumer)"


def test_a_press_leaves_at_once_and_a_quiet_frame_waits_for_the_batch(tmp_path):
    seen = run_node(tmp_path, PUBLISHER + r"""
      const h=harness();
      h.p.push(h.frame(0));
      await h.settle();
      const quiet=h.posts.length;
      await h.advance(R.FLUSH_MS);
      const batched=h.posts.length;
      h.setNow(h.now()+100);
      h.p.push(h.frame(1));
      await h.settle();
      const urgent=h.posts.length;
      h.p.push(h.frame(0,'sleep'),{urgent:true});
      await h.settle();
      out({quiet,batched,urgent,state:h.posts.length,last:h.posts[h.posts.length-1]});
    """)
    assert seen["quiet"] == 0 and seen["batched"] == 1
    assert seen["urgent"] == 2, "un appui part sans attendre le lot"
    assert seen["state"] == 3 and seen["last"] == [{"events": 0, "lifecycle": "sleep"}]


def test_a_refused_batch_is_dropped_and_said_and_a_dead_server_is_retried_with_backoff(tmp_path):
    seen = run_node(tmp_path, PUBLISHER + r"""
      const h=harness({mode:'refuse'});
      h.p.push(h.frame(1));await h.settle();
      const refused={posts:h.posts.length,stats:h.p.stats(),logs:h.logs.map(l=>[l[0],l[1],l[2].code||null])};
      const d=harness({mode:'down'});
      d.p.push(d.frame(1));await d.settle();
      for(let i=0;i<70;i+=1)d.p.push(d.frame(0)),await d.advance(20);
      const queued=d.p.queued();
      const tries=d.posts.length;
      d.setMode('ok');
      await d.advance(6000);
      out({refused,queued,tries,after:d.p.stats(),logs:d.logs.map(l=>[l[0],l[1]])});
    """)
    assert seen["refused"]["posts"] == 1 and seen["refused"]["stats"]["refused"] == 1
    assert seen["refused"]["stats"]["queued"] == 0, "un lot refusé n'est jamais renvoyé"
    assert ["error", "barehands.remote_frames_refused", "barehands_remote_frame_invalid"] in seen["refused"]["logs"]
    assert seen["queued"] <= 60, "la file reste bornée pendant la panne"
    assert seen["tries"] < 20, "recul : pas une requête par image pendant la panne"
    assert seen["after"]["queued"] == 0 and seen["after"]["sent"] > 0
    assert ["warn", "barehands.remote_publish_failed"] in seen["logs"]
    assert ["info", "barehands.remote_publish_recovered"] in seen["logs"]


# ------------------------------------------------------------------------------------------- le reçu d'une commande


def test_a_lifecycle_receipt_says_where_the_hand_acts(tmp_path):
    commands = ROOT / "jarvis" / "runtime" / "control_center_barehands_commands.js"
    seen = run_node(tmp_path, f"const CH=require({json.dumps(str(commands))});" + r"""
      const make=(target)=>{let life='sleep';
        return CH.createCommandChannel({surface:()=>({lifecycle:()=>life,activate:async()=>{life='active'},
          sleep:()=>{life='sleep'},calibrate:async()=>({ok:true})}),
          target,now:()=>0,sleep:async()=>{},random:()=>.5,request:async()=>({status:200,body:{}}),log:()=>{}})};
      out({
        symphonia:await make(()=>'symphonia').dispatch('activate'),
        maestro:await make(()=>'control_center').dispatch('deactivate'),
        unknown:await make(()=>'elsewhere').dispatch('activate'),
        throws:await make(()=>{throw new Error('module absent')}).dispatch('activate'),
        none:await make(undefined).dispatch('activate'),
        flow:await make(()=>'symphonia').dispatch('calibrate'),
      });
    """)
    assert seen["symphonia"] == {"outcome": "applied", "lifecycle": "active", "code": None, "reason": None,
                                 "target": "symphonia"}
    assert seen["maestro"]["target"] == "control_center" and seen["maestro"]["outcome"] == "duplicate"
    for case in ("unknown", "throws", "none"):
        assert "target" not in seen[case], "absent ou illisible : le reçu n'invente pas de cible"
        assert seen[case]["outcome"] == "applied"
    assert "target" not in seen["flow"], "seules les commandes de cycle de vie disent la cible"


def test_a_page_where_bare_hands_never_ran_stays_silent(tmp_path):
    """Deux pages du même Control Center (la fenêtre de Maestro, un onglet) : celle où Bare Hands n'a jamais tourné ne
    publie pas d'image d'état, sinon ses « off » se mêleraient au flux de la page dont la main pilote. Constaté pendant
    l'essai réel de la Slice : un onglet resté ouvert publiait `starting` / `error` entre deux images de la vraie page."""

    seen = run_node(tmp_path, r"""
      const w=R.stateWorthPublishing;
      out([w(null,'off'),w('off','off'),w(null,'starting'),w(null,'sleep'),w('active','off'),w('off','active'),
        w('error','off'),w(undefined,'off')]);
    """)
    assert seen == [False, False, True, True, True, True, True, False]
