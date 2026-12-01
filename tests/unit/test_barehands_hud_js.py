"""Contrôle de cycle de vie Bare Hands de la barre du haut, exécuté par node.

Ce que ce fichier épingle :

- **une présentation par état**, et cinq et non trois : `off` gris atténué,
  `sleep` bleu ordinaire, `active` bleu plus clair **avec halo** — jamais vert —
  plus les deux que l'on subit, `starting` et `error`, qu'aucune pastille ne
  coche ;
- le sélecteur choisit les trois modes **directement** et les fait descendre sur
  les portes autoritaires (`disable` / `sleep` / `enable` / `activate`), dans
  l'ordre exact qui ne laisse pas le contrôleur en démarrage ;
- choisir « Éteint » écrit l'interrupteur maître à faux et rend la caméra ;
- **la couture** : une transition venue d'ailleurs repeint le bouton alors que
  l'onglet de réglages est fermé — c'est le seul chemin qui n'existait pas avant
  cette Slice, et c'est celui que la décision 7 exige ;
- un réveil en C et le retour en veille après 30 s, produits par le **vrai**
  moteur, peignent bien `sleep → active` et `active → sleep` ;
- un reçu de commande vocale laisse l'écran et le moteur d'accord ;
- le clavier atteint tout ce que la souris atteint, et l'ARIA dit l'état.

Les contrats et le moteur ne sont pas simulés : ce sont les vrais modules.
Seuls le DOM et le réseau sont des doubles — ce que node n'a pas.

**Ce que node ne permet pas, dit ici plutôt que caché.** Le bloc navigateur
charge MediaPipe par un `import()` d'une URL servie par Jarvis ; sous node il
échoue, et le contrôleur réel de la page ne dépasse donc jamais `starting` puis
`error`. Les présentations `sleep` et `active` sont par conséquent décrites sur
le **vrai contrôle** nourri d'instantanés issus du **vrai moteur**
(`test_a_c_wake_and_the_idle_timeout_paint_the_button`, qui fait tourner le
contrôleur de la Slice 02 avec sa caméra injectée), et la jonction entre les
deux — « tout statut émis atteint la couture » — est prouvée en vivant, à
l'onglet fermé, par `test_an_external_transition_repaints_the_button`.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
import shutil
import subprocess

import pytest

from jarvis.runtime.control_center import (
    BAREHANDS_HUD_SCRIPT_FILE,
    BAREHANDS_HUD_SCRIPT_MARKER,
    BAREHANDS_SCRIPT_MARKER,
    ControlCenter,
)

# Le monde navigateur de la Slice 07 est **réutilisé**, pas recopié : une
# seconde version décrirait une seconde page, et les deux divergeraient en
# silence. Seul ce qui manque à ce contrôle-là lui est ajouté ci-dessous.
from test_barehands_tools_settings_js import BROWSER_HEAD, TIMERS  # noqa: E402
from test_barehands_lifecycle_js import WORLD  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
RUNTIME = ROOT / "jarvis" / "runtime"
PAGE_HTML = RUNTIME / "control_center.html"
SCRIPT = RUNTIME / "control_center_barehands.js"
CONTRACTS = RUNTIME / "control_center_barehands_contracts.js"
HUD = RUNTIME / BAREHANDS_HUD_SCRIPT_FILE
COMMANDS = RUNTIME / "control_center_barehands_commands.js"
TARGET = RUNTIME / "control_center_barehands_target.js"
CALIBRATION = RUNTIME / "control_center_barehands_calibration.js"
RECORDER = RUNTIME / "control_center_barehands_recorder.js"
SCENE_INTERACT = RUNTIME / "control_center_scene_interact.js"
#: Le vocabulaire de dessin des mains (Slice 04). Le contrôle y prend son
#: icône et les cartes leurs schémas ; sous node il faut donc le charger
#: **avant** le module du HUD, exactement comme la page le sert avant lui.
HAND_ART = RUNTIME / "control_center_barehands_hand_art.js"

#: Ce que le double de navigateur de la Slice 07 n'a pas, parce que l'onglet
#: Expérimental n'en a pas eu besoin : un espace de noms SVG (l'icône de main
#: est du trait, pas du texte), un focus qui se déplace vraiment (sans lui,
#: aucune assertion de clavier ne veut dire quoi que ce soit), le retrait d'un
#: attribut, et une horloge qu'on avance à la main.
PATCH = r"""
const SCRIPT_PATH=%(script)s,CONTRACTS_PATH=%(contracts)s,HUD_PATH=%(hud)s;
const COMMANDS_PATH=%(commands)s;
const TARGET_PATH=%(target)s,CALIBRATION_PATH=%(calibration)s;
const RECORDER_PATH=%(recorder)s;
const SCENE_INTERACT_PATH=%(scene)s;
const HAND_ART_PATH=%(handart)s;
const C=require(CONTRACTS_PATH);
/* Chargé ici, avant tout le reste : le module du HUD le lit au chargement et
   **refuse de s'installer** sans lui, comme il refuse sans les contrats. */
const ART=require(HAND_ART_PATH);
""" % {
    "script": json.dumps(str(SCRIPT)),
    "contracts": json.dumps(str(CONTRACTS)),
    "handart": json.dumps(str(HAND_ART)),
    "hud": json.dumps(str(HUD)),
    "commands": json.dumps(str(COMMANDS)),
    "target": json.dumps(str(TARGET)),
    "calibration": json.dumps(str(CALIBRATION)),
    "recorder": json.dumps(str(RECORDER)),
    "scene": json.dumps(str(SCENE_INTERACT)),
}

DOM_PATCH = r"""
/* Le SVG et le focus, que l'onglet Expérimental n'exerçait pas. Un double qui
   ne peut pas déplacer le focus ne peut rien prouver d'un menu au clavier. */
const baseCreate=global.document.createElement;
const enrich=node=>{
  node.focus=function(){global.document.activeElement=this};
  node.blur=function(){if(global.document.activeElement===this)global.document.activeElement=null};
  node.removeAttribute=function(key){delete this.attrs[key]};
  /* `tagName`, en capitales, comme le vrai DOM. Le double de la Slice 07 ne
     portait que `tag` : un code qui trie ses nœuds sur la propriété standard
     — le piège à focus des cartes de la Slice 04 le fait — n'aurait rien
     trouvé sous node tout en marchant dans le navigateur, ce qui est le pire
     des deux mondes. */
  node.tagName=String(node.tag||'').toUpperCase();
  /* **Vider un nœud**, ce que le double de la Slice 07 ne savait pas faire :
     il n'avait ni `firstChild` ni `removeChild`. Les cartes de la Slice 04
     repeignent leur corps à chaque ouverture et à chaque seconde
     d'enregistrement ; sans ces deux-là, `while(body.firstChild)` ne tournait
     pas une seule fois et chaque peinture **empilait** une copie de plus. Les
     tests lisaient alors la première, c'est-à-dire la plus ancienne — un
     double qui ment dans le sens le plus coûteux. */
  Object.defineProperty(node,'firstChild',
    {get(){return this.children.length?this.children[0]:null},configurable:true});
  node.removeChild=function(child){
    const at=this.children.indexOf(child);
    if(at>=0)this.children.splice(at,1);
    if(child)child.parent=null;
    return child;
  };
  return node;
};
global.document.createElement=tag=>enrich(baseCreate(tag));
global.document.createElementNS=(ns,tag)=>{
  const node=enrich(baseCreate(tag));
  node.namespaceURI=ns;
  return node;
};
/* Un nœud de texte, que le double de la Slice 07 n'avait pas : les cartes de
   la Slice 04 mêlent du texte et des `<strong>` dans un même paragraphe, et
   tout écrire en `textContent` aurait effacé l'emphase. Il se comporte comme
   les autres nœuds — `textContent` et pas d'enfants — pour que le parcours
   d'arbre des tests n'ait pas deux formes à connaître. */
global.document.createTextNode=text=>{
  const node=enrich(baseCreate('#text'));
  node.textContent=String(text);
  return node;
};
/* L'horloge du démarrage se lit sur `Date.now()` : sous node elle doit
   s'avancer à la main, sinon « depuis combien de temps » ne se teste pas. */
global.clockMs=0;
Date.now=()=>global.clockMs;
const deepFind=(root,test)=>{
  for(const child of (root&&root.children)||[]){
    if(test(child))return child;
    const found=deepFind(child,test);
    if(found)return found;
  }
  return null;
};
const deepAll=(root,test)=>{
  const out=[];
  for(const child of (root&&root.children)||[]){
    if(test(child))out.push(child);
    for(const nested of deepAll(child,test))out.push(nested);
  }
  return out;
};
/* L'emplacement que `control_center.html` déclare. Le module refuse de
   s'installer sans lui, exprès : un contrôle posé au hasard du `body` sortirait
   du registre d'empilement sans que rien ne le dise. */
const hudHost=global.document.createElement('div');
hudHost.id='barehandsHud';
global.document.body.appendChild(hudHost);
/* Et celui de la palette d'outils (Slice 03), déclaré dans le même balisage et
   refusé sous le même principe. Les deux sont posés ici pour que le monde de
   ce fichier soit **la page entière** : un double qui n'aurait que l'un des
   deux ferait passer « la palette ne s'installe pas » pour la normale. */
const paletteHost=global.document.createElement('div');
paletteHost.id='barehandsPalette';
global.document.body.appendChild(paletteHost);
/* Et celui des deux cartes rapides (Slice 04), pour la même raison encore :
   ce monde est **la page entière**. Un double qui ne le déclarerait pas ferait
   passer « les cartes ne s'installent pas » pour la normale, et aucun test ne
   verrait qu'Aide et Diagnostic ont cessé d'être atteignables. */
const cardsHost=global.document.createElement('div');
cardsHost.id='barehandsCards';
global.document.body.appendChild(cardsHost);
"""

TAIL = r"""
delete require.cache[require.resolve(SCRIPT_PATH)];
const CORE=require(SCRIPT_PATH);
delete require.cache[require.resolve(HUD_PATH)];
const H=require(HUD_PATH);
const BAREHANDS=window.JarvisBarehands;
const settle=async()=>{for(let i=0;i<12;i+=1)await new Promise(r=>setImmediate(r))};
const host=document.getElementById(H.DOM.hostId);
const trigger=()=>document.getElementById(H.DOM.triggerId);
const caption=()=>document.getElementById(H.DOM.captionId);
const toneOf=node=>node.getAttribute(H.DOM.toneAttribute);
const modeButtons=root=>deepAll(root,n=>n.attrs&&n.attrs[H.DOM.modeAttribute]!==undefined);
const modeButton=(root,mode)=>modeButtons(root).find(n=>n.attrs[H.DOM.modeAttribute]===mode)||null;
/* Une seconde instance, **non abonnée** à la couture : c'est elle qu'on nourrit
   d'instantanés choisis pour décrire une présentation sans passer par un
   moteur. Celle de la page reste branchée sur la vraie couture, et les tests
   qui parlent d'elle ne touchent pas à celle-ci. */
const sandbox=(options)=>{
  const o=options||{};
  const box=document.createElement('div');
  box.id='barehandsHudSandbox'+Math.random().toString(36).slice(2);
  document.body.appendChild(box);
  const calls=[],logs=[];
  /* Un contrôleur en miniature, **qui republie**. Un double qui se contentait
     d'enregistrer les appels ne pouvait pas décrire un contrôle dont les
     décisions se lisent sur l'état courant : il lui aurait toujours servi
     l'état de départ, et toute garde « y a-t-il quelque chose à écrire »
     aurait été testée contre une page figée. Les quatre portes font donc ce
     que le vrai moteur fait — ni plus (aucune caméra, aucune image) ni moins.
     `o.activateFails` décrit le seul cas que le vrai moteur produit et que ce
     miniature ne produirait pas tout seul : un allumage qui échoue. */
  let state=snap();
  const publish=over=>{state=Object.assign({},state,over);control.render(state)};
  const surface={
    disable(){calls.push('disable');
      publish({enabled:false,lifecycle:'off',state:'off',starting:false,code:'disabled'});
      return Promise.resolve(null)},
    enable(){calls.push('enable');
      /* Allumer, c'est guetter : l'interaction attend un réveil explicite.
         Depuis une panne comme depuis l'extinction, c'est ce qui rarme. */
      const live=state.lifecycle==='sleep'||state.lifecycle==='active';
      publish(Object.assign({enabled:true},live?{}:{lifecycle:'sleep',state:'sleep',code:'sleep'}));
      return Promise.resolve(null)},
    activate(){calls.push('activate');
      if(o.activateFails)publish({lifecycle:'error',state:'error',code:o.activateFails});
      else publish({lifecycle:'active',state:'active',code:'woken'});
      return Promise.resolve(null)},
    sleep(){calls.push('sleep');
      if(state.lifecycle==='active')publish({lifecycle:'sleep',state:'sleep',code:'sleep'});
      return Promise.resolve(null)},
    /* Ce que la surface gelée porte depuis la Slice 02, et ce que le menu
       lit pour savoir ce qui se choisit. `o.settings===null` décrit une
       surface illisible, qui est une **troisième** cause de refus et ne doit
       pas se déguiser en « décoché ». */
    settings(){return o.settings===undefined
      ?{calibrationEnabled:true,tool:'pointer'}:o.settings},
    calibrate(){calls.push('calibrate');
      return Promise.resolve(o.calibrateRefuses
        ?{ok:false,code:o.calibrateRefuses,reason:'pas de caméra'}:{ok:true})},
    showSettings(){calls.push('showSettings');return Promise.resolve({ok:true})},
    showHelp(){calls.push('showHelp');return Promise.resolve({ok:true})},
    showDiagnostics(){calls.push('showDiagnostics');return Promise.resolve({ok:true})},
  };
  /* Le menu contextuel de la page, en double : il n'enregistre que ce qu'on
     lui **demande** d'afficher et rejoue `run(act)` à la demande, comme le
     vrai dispatcher de `control_center.html` (`menu.run(dataset.act)`). */
  const menus=[];
  const closes=[];
  const control=H.createHudControl({document,host:box,
    surface:()=>surface,now:()=>global.clockMs,
    showMenu:o.noMenu?undefined:spec=>{menus.push(spec);return spec},
    closeMenu:o.noMenu?undefined:restore=>{closes.push(!!restore)},
    setInterval:global.window.setInterval,clearInterval:global.window.clearInterval,
    setTimeout:global.window.setTimeout,log:(level,event,data)=>logs.push([level,event,data])});
  /* L'état de départ passe par le **même** chemin que la couture : `render`. */
  const start=from=>{state=snap(from);control.render(state);return state};
  return {box,control,calls,logs,menus,closes,surface,start,at:()=>state,
    /* Rejouer un clic dans le menu **comme la page le fait** : le dispatcher
       de `control_center.html` ferme puis appelle `run(act)`. Un test qui
       appellerait `runQuick` directement sauterait le contrat `run`, qui est
       tout ce que ce module a avec le menu. */
    lastMenu:()=>menus[menus.length-1]||null,
    clickMenu:act=>{const m=menus[menus.length-1];closes.push(true);return m.run(act)}};
};
/* La forme exacte que la couture publie. Écrite une fois ici pour que les
   tests de présentation décrivent un instantané et non une page. */
const snap=over=>Object.assign({lifecycle:'off',state:'off',starting:false,
  code:null,title:'',message:'',enabled:false,busy:false},over||{});
"""


def browser(setup: str = "") -> str:
    """Le monde navigateur, le contrôle installé, et un état de serveur posé
    avant le chargement (comme la Slice 07 : le serveur ne change pas d'avis
    entre le chargement de la page et la première image)."""

    return PATCH + BROWSER_HEAD + DOM_PATCH + TIMERS + setup + TAIL


def run_node(tmp_path: Path, source: str, name: str = "hud") -> object:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node absent")
    script = tmp_path / f"barehands-{name}.cjs"
    script.write_text(
        "const out=v=>process.stdout.write(JSON.stringify(v));\n"
        "(async()=>{" + source + "})().catch(e=>{console.error(e&&e.stack||e);process.exit(1)});",
        encoding="utf-8",
    )
    completed = subprocess.run(
        [node, str(script)], capture_output=True, text=True, encoding="utf-8", timeout=60, check=False,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


# ------------------------------------------------------------ présentations


def test_the_button_paints_one_presentation_for_each_lifecycle(tmp_path):
    """Décisions 3, 4 et 5, et le refus qu'elles impliquent.

    `off` gris, `sleep` bleu ordinaire, `active` bleu plus clair **et entouré**.
    `starting` et `error` ne sont pas des modes : aucune pastille n'y est
    cochée, sans quoi une caméra refusée se lirait « l'utilisateur l'a voulu »,
    exactement ce que l'état `ERROR` existe pour empêcher (contrat § 1)."""

    result = run_node(tmp_path, browser() + r"""
      const {box,control}=sandbox();
      const read=()=>({
        tone:toneOf(box),
        caption:caption?null:null,
        cap:deepFind(box,n=>n.id===H.DOM.captionId).textContent,
        checked:modeButtons(box).map(n=>[n.attrs[H.DOM.modeAttribute],n.attrs['aria-checked']]),
        label:deepFind(box,n=>n.id===H.DOM.triggerId).attrs['aria-label'],
        busy:deepFind(box,n=>n.id===H.DOM.triggerId).attrs['aria-busy'],
      });
      const seen={};
      control.render(snap({lifecycle:'off',state:'off'}));seen.off=read();
      control.render(snap({lifecycle:'sleep',state:'sleep',enabled:true}));seen.sleep=read();
      control.render(snap({lifecycle:'active',state:'active',enabled:true}));seen.active=read();
      control.render(snap({lifecycle:'off',state:'starting',starting:true,enabled:true}));seen.starting=read();
      control.render(snap({lifecycle:'error',state:'error',code:'camera_denied',
        title:'Caméra refusée',message:'Autorisez la caméra puis réessayez.'}));seen.error=read();
      out({seen,
        /* La feuille est lue telle quelle : l'échelle des trois tons y est
           écrite une seule fois et le halo n'appartient qu'à l'actif. */
        glow:{
          activeHasGlow:/data-bh-tone=active\][\s\S]{0,400}?--bh-hud-glow:0 0 0 1px/.test(H.STYLE),
          sleepNoGlow:/data-bh-tone=sleep\],[\s\S]{0,400}?--bh-hud-glow:none/.test(H.STYLE),
          offNoGlow:/data-bh-tone=off\],[\s\S]{0,300}?--bh-hud-glow:none/.test(H.STYLE),
        },
        /* L'actif n'est pas vert, et l'idée retirée ne doit pas revenir par la
           bande : ni le jeton `--ok`, ni sa valeur, ni le mot. */
        green:['--ok','#68e0a0','green'].filter(token=>H.STYLE.includes(token)),
      });
    """, name="presentation")

    seen = result["seen"]
    assert [seen[k]["tone"] for k in ("off", "sleep", "active", "starting", "error")] == [
        "off", "sleep", "active", "starting", "error"
    ]
    assert seen["off"]["cap"] == "ÉTEINT"
    assert seen["sleep"]["cap"] == "VEILLE"
    assert seen["active"]["cap"] == "ACTIF"
    assert seen["error"]["cap"] == "INTERROMPU"
    assert seen["starting"]["cap"].startswith("DÉMARRAGE ")
    # Un mode coché par état d'usage, et **aucun** hors des trois.
    assert dict(seen["off"]["checked"]) == {"off": "true", "sleep": "false", "active": "false"}
    assert dict(seen["sleep"]["checked"])["sleep"] == "true"
    assert dict(seen["active"]["checked"])["active"] == "true"
    assert set(dict(seen["error"]["checked"]).values()) == {"false"}
    assert set(dict(seen["starting"]["checked"]).values()) == {"false"}
    # La panne dit son motif ; le démarrage dit comment en sortir (RÈGLE ZÉRO).
    assert "camera_denied" in seen["error"]["label"]
    assert "Éteint" in seen["starting"]["label"] and "annuler" in seen["starting"]["label"]
    assert seen["starting"]["busy"] == "true" and seen["sleep"]["busy"] == "false"
    assert result["glow"] == {"activeHasGlow": True, "sleepNoGlow": True, "offNoGlow": True}
    assert result["green"] == [], "l'actif est bleu électrique, pas vert (décision 5)"


def test_the_chooser_is_three_times_the_same_hand_and_selects_directly(tmp_path):
    """Décision 6 : un sélecteur **visuel**, fait du même motif de main dans ses
    trois variantes, directement cliquable. Ni liste déroulante, ni cycle
    aveugle — et pas trois dessins différents, sinon « la même main » n'aurait
    servi à rien."""

    result = run_node(tmp_path, browser() + """
      const {box,control}=sandbox();
      control.render(snap({lifecycle:'sleep',state:'sleep',enabled:true}));
      const chooser=deepFind(box,n=>n.id===H.DOM.chooserId);
      const before=chooser.hidden;
      control.open();
      const options=modeButtons(box);
      const iconOf=node=>deepAll(node,n=>n.tag==='path'||n.tag==='circle')
        .map(n=>n.tag+':'+(n.attrs.d||(n.attrs.cx+','+n.attrs.cy)));
      const trig=deepFind(box,n=>n.id===H.DOM.triggerId);
      out({
        before,after:chooser.hidden,
        /* Pas une liste déroulante : aucun `select`, aucune `option`. */
        selects:deepAll(box,n=>n.tag==='select'||n.tag==='option').length,
        modes:options.map(n=>n.attrs[H.DOM.modeAttribute]),
        roles:[chooser.attrs.role].concat(options.map(n=>n.attrs.role)),
        /* Le même dessin partout : les trois pastilles portent exactement le
           tracé du bouton, seul le ton change. */
        sameHand:options.every(n=>JSON.stringify(iconOf(n))===JSON.stringify(iconOf(trig))),
        chipTones:options.map(n=>deepFind(n,c=>c.attrs&&c.attrs[H.DOM.toneAttribute])
          .attrs[H.DOM.toneAttribute]),
        captions:options.map(n=>deepAll(n,c=>c.className==='bh-hud-cap').map(c=>c.textContent)),
      });
    """, name="chooser")

    assert result["before"] is True and result["after"] is False
    assert result["selects"] == 0, "un sélecteur visuel, pas une liste déroulante"
    assert result["modes"] == ["off", "sleep", "active"]
    assert result["roles"] == ["menu", "menuitemradio", "menuitemradio", "menuitemradio"]
    assert result["sameHand"] is True
    assert result["chipTones"] == ["off", "sleep", "active"]
    assert result["captions"] == [["ÉTEINT"], ["VEILLE"], ["ACTIF"]]


def test_each_mode_drives_the_authoritative_entry_points_in_order(tmp_path):
    """Architecture § 1, littéralement. `OFF` écrit l'interrupteur maître à faux
    et rend la caméra ; `SLEEP` et `ACTIVE` s'assurent d'abord que Bare Hands
    est allumé.

    L'**ordre** compte et se teste : `enable()` avant `activate()` laisserait le
    contrôleur en démarrage, état où `activate()` rend la main tout de suite
    sans rien réveiller — c'est la panne que la Slice 02 a déjà payée une fois
    (commentaire de `LIFECYCLE_LABEL`)."""

    result = run_node(tmp_path, browser() + """
      const pick=async(mode,from,options)=>{
        const box=sandbox(options);
        box.start(from);
        box.control.open();
        await modeButton(box.box,mode).fire('click');
        await settle();
        const at=box.at();
        return {calls:box.calls,open:box.control.isOpen(),
          landed:[at.lifecycle,at.enabled]};
      };
      out({
        off:await pick('off',{lifecycle:'active',state:'active',enabled:true}),
        offFromError:await pick('off',{lifecycle:'error',state:'error',
          code:'camera_denied',enabled:true}),
        sleepFromActive:await pick('sleep',{lifecycle:'active',state:'active',enabled:true}),
        sleepFromSleep:await pick('sleep',{lifecycle:'sleep',state:'sleep',enabled:true}),
        sleepFromOff:await pick('sleep',{lifecycle:'off',state:'off'}),
        sleepFromStaleMaster:await pick('sleep',{lifecycle:'off',state:'off',enabled:true}),
        sleepFromError:await pick('sleep',{lifecycle:'error',state:'error',
          code:'camera_busy',enabled:true}),
        activeFromOff:await pick('active',{lifecycle:'off',state:'off'}),
        activeFromSleep:await pick('active',{lifecycle:'sleep',state:'sleep',enabled:true}),
        activeFromError:await pick('active',{lifecycle:'error',state:'error',code:'camera_busy'}),
        activeThatFails:await pick('active',{lifecycle:'off',state:'off'},
          {activateFails:'camera_denied'}),
      });
    """, name="mapping")

    # Éteindre, c'est `disable()` — l'écriture du maître **et** la caméra rendue.
    # Jamais `sleep()`, qui garderait l'objectif ouvert.
    assert result["off"]["calls"] == ["disable"]
    assert result["off"]["landed"] == ["off", False]
    # Depuis une panne aussi : l'utilisateur a demandé l'extinction, il l'obtient.
    assert result["offFromError"]["calls"] == ["disable"]
    assert result["offFromError"]["landed"] == ["off", False]
    # Endormir depuis l'interaction : on endort, et il n'y a rien à écrire —
    # le maître est déjà vrai et le moteur déjà vivant.
    assert result["sleepFromActive"]["calls"] == ["sleep"]
    assert result["sleepFromActive"]["landed"] == ["sleep", True]
    # Déjà en veille et déjà allumé : **aucun** appel. Un aller-retour serveur
    # par clic n'est pas une garantie de plus.
    assert result["sleepFromSleep"]["calls"] == []
    # Depuis l'extinction, `enable()` seul arme le guetteur : rien à endormir.
    assert result["sleepFromOff"]["calls"] == ["enable"]
    assert result["sleepFromOff"]["landed"] == ["sleep", True]
    # Maître resté vrai mais moteur éteint (démarrage avorté, panne) : il faut
    # bien rarmer, et c'est le seul chemin public qui le fasse. La garde ne
    # doit donc pas se contenter de regarder l'interrupteur.
    assert result["sleepFromStaleMaster"]["calls"] == ["enable"]
    assert result["sleepFromStaleMaster"]["landed"] == ["sleep", True]
    assert result["sleepFromError"]["calls"] == ["enable"]
    assert result["sleepFromError"]["landed"] == ["sleep", True]
    # Activer : la chaîne complète d'abord, la persistance ensuite. L'ordre est
    # porteur — `enable()` d'abord laisserait le contrôleur en démarrage.
    assert result["activeFromOff"]["calls"] == ["activate", "enable"]
    assert result["activeFromOff"]["landed"] == ["active", True]
    # Déjà allumé : la persistance n'a rien à faire.
    assert result["activeFromSleep"]["calls"] == ["activate"]
    assert result["activeFromError"]["calls"] == ["activate", "enable"]
    # Un allumage qui échoue ne s'enregistre pas comme un souhait exaucé, et
    # ne relance pas un second démarrage pour la même panne.
    assert result["activeThatFails"]["calls"] == ["activate"]
    assert result["activeThatFails"]["landed"] == ["error", False]
    # Un choix referme le sélecteur : il n'y a rien d'autre à y faire.
    for key in result:
        assert result[key]["open"] is False, key


def test_choosing_off_writes_the_master_switch_and_releases_the_camera(tmp_path):
    """« Éteint » doit être le seul mode où la posture en C ne peut rien. Deux
    choses le tiennent, et le test les prouve là où chacune est observable.

    Sur la **vraie page** : l'interrupteur maître part réellement à faux sur le
    serveur, donc il survit au rechargement, et plus rien n'est tenu.

    Sur le **vrai contrôleur** (le monde injecté de la Slice 02, le seul endroit
    où une caméra existe sous node) : le chemin que `disable()` emprunte quand
    quelque chose *est* tenu rend l'objectif, la vidéo, le modèle et la
    surimpression. Le bloc navigateur ne peut pas être poussé jusque-là — node
    n'a pas de caméra — et ce fichier préfère le dire que le simuler.

    Épinglé au passage : **choisir « Éteint » depuis une panne éteint vraiment.**
    Le bouton retombe sur `off`, parce qu'il décrit l'état courant et que
    l'utilisateur vient de le demander. Et il le fait **sans** émettre de toast
    ni déranger celui de la panne, qui reste à l'écran avec sa cause réelle :
    depuis `ERROR`, `controller.disable()` émet `off` et non `disabled`, et
    `off` n'est pas notifié. Le toast est le journal de l'événement, l'écran
    est l'état courant — deux métiers, et c'est le second que le bouton fait."""

    result = run_node(tmp_path, browser("server.state.enabled=true;") + WORLD + """
      await settle();
      const before={life:BAREHANDS.lifecycleStatus().lifecycle,enabled:BAREHANDS.state().enabled};
      /* Ce que la panne a déjà dit à l'écran, avant qu'on éteigne. */
      const toastsBefore=toasts.slice();
      const control=window.JarvisBarehandsHudControl;
      control.open();
      await modeButton(host,'off').fire('click');
      await settle();

      /* Le vrai contrôleur, avec sa caméra injectée : ce que « Éteint » rend
         quand il y a quelque chose à rendre. */
      const w=world({});
      const c=CORE.createController(w.deps);
      await c.enable();
      await c.activate();
      const held=[c.state(),w.track.stopped];
      c.disable();
      out({
        before,
        /* Ce que le serveur a **reçu**, pas ce que l'écran croit. */
        writes:server.calls.filter(c2=>c2.body).map(c2=>c2.body.enabled),
        enabled:BAREHANDS.state().enabled,
        life:BAREHANDS.lifecycleStatus().lifecycle,
        tone:toneOf(host),
        code:BAREHANDS.lifecycleStatus().code,
        /* `isEngagedState` est la question « quelque chose est-il tenu et à
           rendre ? » : après « Éteint », la réponse doit être non. */
        holding:CORE.isEngagedState(BAREHANDS.state().controller),
        controller:BAREHANDS.state().controller,
        /* Éteindre depuis une panne ne doit **rien** annoncer : le toast de la
           panne tient déjà l'écran avec la vraie cause, et une phrase de plus
           l'écraserait. */
        toastsBefore,toastsAfter:toasts.slice(),
        held,released:[c.state(),w.track.stopped],
        log:w.log.filter(line=>['track.stop','video.dispose','model.close','overlay.unmount']
          .includes(line)),
      });
    """, name="off")

    assert result["before"]["enabled"] is True
    assert result["writes"][-1] is False, "l'interrupteur maître part à faux sur le serveur"
    assert result["enabled"] is False
    assert result["holding"] is False, "plus rien n'est tenu"
    # L'utilisateur a demandé « Éteint » depuis une panne : il l'obtient.
    assert result["before"]["life"] == "error", "le départ est bien une panne"
    assert result["controller"] == "off"
    assert result["life"] == "off" and result["tone"] == "off"
    assert result["code"] == "off", "l'état courant, pas le motif d'une panne passée"
    # Et rien n'a été annoncé : le toast de la panne garde l'écran et sa cause.
    assert result["toastsAfter"] == result["toastsBefore"], (
        "éteindre depuis une panne n'émet aucun toast et n'écrase pas le sien"
    )
    assert "bad" in result["toastsBefore"], "le toast de la panne est bien là"
    # Et là où quelque chose est tenu, « Éteint » rend tout.
    assert result["held"] == ["active", False]
    assert result["released"] == ["off", True], "la caméra est rendue"
    assert sorted(set(result["log"])) == [
        "model.close", "overlay.unmount", "track.stop", "video.dispose"
    ]


# ------------------------------------------------------------- la couture


def test_an_external_transition_repaints_the_button_with_the_panel_closed(tmp_path):
    """**Le test de la couture.** Avant cette Slice, un changement de cycle de
    vie n'atteignait l'écran que par `refreshPanel()`, qui ne peint que l'onglet
    Expérimental **ouvert**. Ici l'onglet est fermé et la transition vient de la
    surface publique — celle qu'appellent la voix, le canal MCP et le panneau :
    le bouton doit suivre quand même.

    C'est aussi la preuve que la publication précède le garde-fou du panneau :
    placée après, elle n'aurait atteint personne."""

    result = run_node(tmp_path, browser("global.SET.open=false;") + """
      await settle();
      const start=[toneOf(host),caption().textContent];
      /* Une sonde **derrière** le contrôle : les consommateurs sont servis dans
         l'ordre d'inscription et le contrôle s'est inscrit au chargement, donc
         chaque relevé lit le bouton **déjà repeint**. C'est ce qui permet de
         décrire la suite des états traversés et pas seulement le dernier. */
      const tones=[];
      BAREHANDS.openLifecycleSeam('probe',()=>tones.push(toneOf(host)));
      await BAREHANDS.enable();
      await settle();
      const after=[toneOf(host),BAREHANDS.lifecycleStatus().lifecycle,
        BAREHANDS.lifecycleStatus().code];
      /* Relevé arrêté ici : la suite décrit l'extinction, qui a son propre
         verdict juste en dessous. */
      const tonesWhileStarting=tones.slice();
      await BAREHANDS.disable();
      await settle();
      out({
        /* Le contrôle est inscrit sous son nom : « le bouton écoute » ne doit
           pas s'écrire comme « personne n'écoute ». */
        seam:BAREHANDS.lifecycleSeam(),
        panelClosed:SET.open,
        start,tones:tonesWhileStarting,after,
        tonesAll:tones,
        back:[toneOf(host),BAREHANDS.lifecycleStatus().lifecycle,
          BAREHANDS.state().enabled],
        /* Et l'écran est d'accord avec le moteur, pas seulement plausible. */
        agreed:window.JarvisBarehandsHudControl.presentation().lifecycle
          ===BAREHANDS.lifecycleStatus().lifecycle,
      });
    """, name="seam")

    # **Slice 03** : la palette d'outils est le second consommateur de cette
    # couture — elle y lit la disponibilité de Bare Hands. C'est exactement ce
    # que le registre **nommé** existe pour permettre : deux abonnés d'une même
    # clé s'effaceraient en silence, deux noms distincts coexistent.
    assert result["seam"] == ["hud", "palette", "probe"]
    assert result["panelClosed"] is False, "l'onglet de réglages est bien fermé"
    assert result["start"] == ["off", "ÉTEINT"]
    # Le bouton a suivi **chaque** étape, l'onglet fermé : l'attente de
    # démarrage, puis la panne. Sous node il n'y a pas de caméra, donc allumer
    # finit mal — ce qui est décrit ici n'est pas l'issue, c'est que chaque
    # étape **arrive** au bouton sans que personne n'ait ouvert les réglages.
    assert result["tones"][0] == "off", "l'instantané courant est rejoué à l'inscription"
    assert "starting" in result["tones"], "le démarrage se voit passer"
    assert result["tones"][-1] == "error"
    assert result["tonesAll"][-1] == "off", "puis l'extinction, elle aussi suivie"
    assert result["after"] == ["error", "error", "camera_unsupported"]
    # Et le retour : éteindre écrit le maître à faux **et** ramène le bouton
    # sur `off`, depuis la panne comme depuis n'importe quel autre état.
    assert result["back"] == ["off", "off", False]
    assert result["agreed"] is True


def test_the_seam_replays_the_current_state_and_refuses_a_consumer_that_is_not_one(tmp_path):
    """La couture rejoue l'instantané courant à l'ouverture — sans quoi un
    contrôle installé après la dernière transition partirait d'un état d'usine,
    c'est-à-dire, au rechargement, indéfiniment. Un instantané inchangé ne se
    republie pas, et un consommateur qui n'est pas une fonction est refusé sous
    un code stable plutôt qu'inscrit sur rien."""

    result = run_node(tmp_path, browser() + """
      await settle();
      const heard=[];
      const opened=BAREHANDS.openLifecycleSeam('probe',s=>heard.push(JSON.stringify(s)));
      const replayed=heard.map(line=>JSON.parse(line).lifecycle);
      /* Une écriture de réglage : elle repeint le panneau plusieurs fois — au
         départ, pendant l'attente, au retour — sans que le cycle de vie bouge
         à chaque fois. L'abonné ne doit jamais recevoir deux fois de suite le
         même instantané, sinon « ça a changé » et « on a repeint » s'écrivent
         pareil chez lui. */
      await BAREHANDS.settings({assistance:C.SETTINGS_DEFAULTS.assistance});
      await settle();
      await BAREHANDS.disable();
      await settle();
      const repeats=heard.filter((line,at)=>at>0&&line===heard[at-1]).length;
      const closed=BAREHANDS.closeLifecycleSeam('probe');
      const before=heard.length;
      await BAREHANDS.enable();
      await settle();
      let refusal=null;
      try{BAREHANDS.openLifecycleSeam('broken',null)}
      catch(error){refusal=error.code}
      out({opened,replayed,repeats,closed,
        seamAfterClose:BAREHANDS.lifecycleSeam(),
        deafAfterClose:heard.length===before,
        refusal,
        /* La forme publiée, en entier : ce que tout abonné peut lire. */
        shape:Object.keys(BAREHANDS.lifecycleStatus()).sort(),
      });
    """, name="seamapi")

    # Le contrôle de la page, la palette de la Slice 03, plus la sonde.
    assert result["opened"] == 3, "les deux surfaces de la page, plus la sonde"
    assert result["replayed"] == ["off"], "l'instantané courant est rejoué tout de suite"
    assert result["repeats"] == 0, "un instantané identique ne se republie jamais"
    # `closeLifecycleSeam` rend ce qui **reste** : les deux surfaces de la page.
    assert result["closed"] == 2
    assert result["seamAfterClose"] == ["hud", "palette"], "fermer un nom ne ferme que celui-là"
    assert result["deafAfterClose"] is True
    assert result["refusal"] == "barehands_lifecycle_seam_invalid"
    assert result["shape"] == [
        "busy", "code", "enabled", "lifecycle", "message", "starting", "state", "title"
    ]


def test_a_c_wake_and_the_idle_timeout_paint_the_button(tmp_path):
    """Le réveil en C et le retour en veille après 30 s, produits par le **vrai**
    contrôleur de la Slice 02 avec sa caméra injectée, puis peints par le
    **vrai** contrôle.

    Rien n'est inventé entre les deux : les instantanés proviennent des statuts
    que le moteur émet sur `onStatus`, c'est-à-dire exactement ce que la couture
    transporte en vivant (prouvé à l'onglet fermé par le test précédent). Le
    bloc navigateur ne peut pas être poussé jusque-là sous node — MediaPipe n'y
    est pas chargeable — et ce fichier préfère le dire que le simuler."""

    result = run_node(tmp_path, browser() + WORLD + """
      const w=world({});
      const c=CORE.createController(w.deps);
      const statuses=[];
      w.deps.onStatus=s=>statuses.push(s);
      await c.enable();
      /* Le guetteur voit le C, le tient une seconde, et réveille. */
      w.state.result=C_POSE;
      for(let i=0;i<40;i+=1)w.step(50);
      const woke=statuses[statuses.length-1];
      /* Plus de main exploitable : au bout de SLEEP_TIMEOUT_MS on rendort. */
      w.state.result=NO_HAND;
      for(let i=0;i<40;i+=1)w.step(1000);
      const dozed=statuses[statuses.length-1];

      const {box,control}=sandbox();
      const paint=status=>{
        control.render(snap({lifecycle:C.lifecycleOfControllerState(status.state),
          state:status.state,code:status.code,title:status.title,
          message:status.message,enabled:true}));
        return {tone:toneOf(box),
          cap:deepFind(box,n=>n.id===H.DOM.captionId).textContent,
          checked:modeButtons(box).filter(n=>n.attrs['aria-checked']==='true')
            .map(n=>n.attrs[H.DOM.modeAttribute])};
      };
      /* L'ordre compte : veille, puis réveil, puis retour en veille. */
      const asleep=paint(statuses.find(s=>s.code==='sleep'));
      const awake=paint(woke);
      const again=paint(dozed);
      out({codes:[statuses.find(s=>s.code==='sleep').code,woke.code,dozed.code],
        states:[woke.state,dozed.state],asleep,awake,again});
    """, name="wake")

    # Le moteur a bien produit un réveil en C puis un rendormissement d'inactivité.
    assert result["codes"] == ["sleep", "woken", "idle_sleep"]
    assert result["states"] == ["active", "sleep"]
    # Et l'écran les peint : veille → actif → veille.
    assert [result["asleep"]["tone"], result["awake"]["tone"], result["again"]["tone"]] == [
        "sleep", "active", "sleep"
    ]
    assert [result["asleep"]["cap"], result["awake"]["cap"], result["again"]["cap"]] == [
        "VEILLE", "ACTIF", "VEILLE"
    ]
    assert result["awake"]["checked"] == ["active"]
    assert result["again"]["checked"] == ["sleep"]


def test_a_voice_receipt_leaves_the_screen_and_the_engine_agreed(tmp_path):
    """Le canal de commandes du cerveau (Slice 12) remet la commande au **même**
    point d'entrée que le bouton. Ce que la page constate doit donc se retrouver
    à l'écran sans qu'aucune ligne du canal ne parle du bouton."""

    result = run_node(tmp_path, browser() + """
      delete require.cache[require.resolve(COMMANDS_PATH)];
      const CMD=require(COMMANDS_PATH);
      await settle();
      const control=window.JarvisBarehandsHudControl;
      const before=[toneOf(host),control.presentation().lifecycle];
      const said=[];
      const channel=CMD.createCommandChannel({
        request:async()=>({status:200,body:{}}),
        surface:()=>window.JarvisBarehands,
        now:()=>global.clockMs,sleep:async()=>{},random:()=>0,
        onReceipt:entry=>said.push(entry),log:()=>{}});
      await channel.apply({name:'activate',id:'v'.repeat(40),remaining_ms:5000});
      await settle();
      out({
        before,
        /* Le reçu dit ce que la page a **constaté**, jamais ce qu'on a demandé. */
        receipt:{outcome:said[0].outcome,lifecycle:said[0].lifecycle},
        engine:BAREHANDS.lifecycleStatus().lifecycle,
        painted:control.presentation().lifecycle,
        tone:toneOf(host),
        cap:caption().textContent,
        /* Le motif du refus reste lisible à l'écran, pas seulement au reçu. */
        code:BAREHANDS.lifecycleStatus().code,
        spoken:deepFind(host,n=>n.id===H.DOM.announceId).textContent,
      });
    """, name="voice")

    assert result["before"] == ["off", "off"]
    # Sous node il n'y a pas de caméra : la commande vocale échoue. Ce qui est
    # décrit ici n'est pas l'issue, c'est que l'écran la reprenne.
    assert result["receipt"]["outcome"] == "refused"
    assert result["receipt"]["lifecycle"] == "error"
    assert result["painted"] == result["engine"] == result["receipt"]["lifecycle"]
    assert result["tone"] == "error" and result["cap"] == "INTERROMPU"
    assert result["code"] == "camera_unsupported"
    assert "camera_unsupported" in result["spoken"]


# ------------------------------------------------------------ clavier, ARIA


def test_the_keyboard_reaches_everything_the_mouse_reaches(tmp_path):
    """Tout ce que la souris atteint, le clavier l'atteint — et **rien de plus**
    ne se déclenche en chemin.

    Les flèches déplacent le focus sans choisir : un groupe de radios choisirait
    en passant dessus, et traverser ce sélecteur-là au clavier ouvrirait puis
    rendrait la caméra à chaque touche. C'est pourquoi c'est un menu
    (`menuitemradio`) et non un `radiogroup`."""

    result = run_node(tmp_path, browser() + """
      const sb=sandbox();
      const box=sb.box,control=sb.control,calls=sb.calls;
      sb.start({lifecycle:'sleep',state:'sleep',enabled:true});
      const trig=deepFind(box,n=>n.id===H.DOM.triggerId);
      const opts=modeButtons(box);
      const at=()=>opts.findIndex(n=>n===document.activeElement);
      const steps=[];
      /* Flèche bas sur le bouton : le menu s'ouvre sur le mode courant. */
      trig.fire('keydown',{key:'ArrowDown'});
      steps.push(['open',control.isOpen(),at()]);
      /* Les flèches font le tour, dans les deux sens, sans rien choisir. */
      opts[at()].fire('keydown',{key:'ArrowRight'});steps.push(['right',control.isOpen(),at()]);
      opts[at()].fire('keydown',{key:'ArrowRight'});steps.push(['wrap',control.isOpen(),at()]);
      opts[at()].fire('keydown',{key:'ArrowLeft'});steps.push(['left',control.isOpen(),at()]);
      opts[at()].fire('keydown',{key:'Home'});steps.push(['home',control.isOpen(),at()]);
      opts[at()].fire('keydown',{key:'End'});steps.push(['end',control.isOpen(),at()]);
      const movedWithoutChoosing=calls.slice();
      /* Un seul arrêt de tabulation dans le menu : celui du curseur. */
      const tabstops=opts.map(n=>n.attrs.tabindex);
      /* Entrée/Espace : le bouton natif émet son clic, qui choisit. */
      opts[at()].fire('click');
      await settle();
      const chosen=calls.slice();
      const focusBack=document.activeElement===trig;
      /* Échap referme et **rend le focus** : sinon il reste sur un nœud caché. */
      control.open();
      document.activeElement=opts[0];
      opts[0].fire('keydown',{key:'Escape'});
      const escaped=[control.isOpen(),document.activeElement===trig];
      /* Le focus qui part ailleurs referme aussi — sans quoi le menu resterait
         ouvert derrière ce que l'on vient de cliquer. */
      control.open();
      document.activeElement=null;
      opts[0].fire('focusout');
      tick();
      out({steps,movedWithoutChoosing,tabstops,chosen,focusBack,escaped,
        outsideClosed:control.isOpen()});
    """, name="keyboard")

    # Ouverture sur le mode courant (veille = index 1), puis tour complet.
    assert result["steps"] == [
        ["open", True, 1], ["right", True, 2], ["wrap", True, 0],
        ["left", True, 2], ["home", True, 0], ["end", True, 2],
    ]
    assert result["movedWithoutChoosing"] == [], "une flèche déplace le focus, elle ne choisit pas"
    assert result["tabstops"] == ["-1", "-1", "0"], "un seul arrêt de tabulation : le curseur"
    assert result["chosen"] == ["activate"], "le clic clavier choisit, lui"
    assert result["focusBack"] is True, "le focus revient au bouton après un choix"
    assert result["escaped"] == [False, True], "Échap referme et rend le focus"
    assert result["outsideClosed"] is False


def test_the_control_says_its_state_to_a_screen_reader(tmp_path):
    """Les équivalents ARIA de tout ce que la couleur dit. Un contrôle dont
    l'état ne vit que dans une teinte n'existe pas pour qui ne la voit pas."""

    result = run_node(tmp_path, browser() + """
      const {box,control}=sandbox();
      const trig=deepFind(box,n=>n.id===H.DOM.triggerId);
      const chooser=deepFind(box,n=>n.id===H.DOM.chooserId);
      const announcer=deepFind(box,n=>n.id===H.DOM.announceId);
      control.render(snap({lifecycle:'sleep',state:'sleep',enabled:true}));
      const closed=[trig.attrs['aria-expanded'],chooser.hidden];
      const spokenSleep=announcer.textContent;
      control.open();
      const opened=[trig.attrs['aria-expanded'],chooser.hidden];
      control.close({focus:true});
      control.render(snap({lifecycle:'active',state:'active',enabled:true}));
      const spokenActive=announcer.textContent;
      /* Une repeinture identique ne doit pas re-parler : une région vivante qui
         répète le même mot cesse d'être écoutée. */
      announcer.textContent='';
      control.render(snap({lifecycle:'active',state:'active',enabled:true}));
      const repeated=announcer.textContent;
      control.render(snap({lifecycle:'error',state:'error',code:'camera_busy',
        title:'Caméra occupée',message:'Une autre application l’utilise.'}));
      out({
        trigger:{haspopup:trig.attrs['aria-haspopup'],controls:trig.attrs['aria-controls'],
          type:trig.attrs.type,id:trig.id},
        chooserId:chooser.id,chooserRole:chooser.attrs.role,
        chooserLabel:chooser.attrs['aria-label'],
        live:{role:announcer.attrs.role,polite:announcer.attrs['aria-live']},
        closed,opened,spokenSleep,spokenActive,repeated,
        spokenError:announcer.textContent,
        /* Une écriture en vol désarme les pastilles et se dit. */
        busy:(()=>{control.render(snap({lifecycle:'sleep',state:'sleep',enabled:true,busy:true}));
          return [trig.attrs['aria-busy'],modeButtons(box).map(n=>n.disabled)]})(),
      });
    """, name="aria")

    assert result["trigger"] == {
        "haspopup": "menu", "controls": "barehandsHudChooser",
        "type": "button", "id": "barehandsHudButton",
    }
    assert result["chooserId"] == "barehandsHudChooser"
    assert result["chooserRole"] == "menu" and result["chooserLabel"] == "Mode Bare Hands"
    assert result["live"] == {"role": "status", "polite": "polite"}
    assert result["closed"] == ["false", True] and result["opened"] == ["true", False]
    assert result["spokenSleep"] == "Bare Hands : Veille."
    assert result["spokenActive"] == "Bare Hands : Actif."
    assert result["repeated"] == "", "le même état ne se redit pas"
    assert "camera_busy" in result["spokenError"]
    assert result["busy"] == ["true", [True, True, True]]


def test_a_start_that_can_last_says_how_long_it_has_lasted(tmp_path):
    """RÈGLE ZÉRO. Le démarrage attend `getUserMedia`, donc une invite de
    permission qu'aucune horloge ne borne. Sans compteur, « ça travaille » et
    « c'est figé » sont le même écran — et la sortie doit rester atteignable."""

    result = run_node(tmp_path, browser() + r"""
      const {box,control}=sandbox();
      const cap=()=>deepFind(box,n=>n.id===H.DOM.captionId).textContent;
      const trig=deepFind(box,n=>n.id===H.DOM.triggerId);
      global.clockMs=1000;
      control.render(snap({lifecycle:'off',state:'starting',starting:true,enabled:true}));
      const at0=cap();
      global.clockMs=4000;tick();
      const at3=cap();
      global.clockMs=12000;tick();
      const at11=cap();
      const armed=ticks();
      /* La sortie reste atteignable pendant l'attente : le sélecteur s'ouvre et
         « Éteint » annule un démarrage en vol. */
      control.open();
      const note=deepFind(box,n=>n.id===H.DOM.noteId);
      const escape=[control.isOpen(),note.hidden,note.textContent];
      control.close({focus:false});
      /* Le démarrage finit : le compteur se désarme de lui-même. */
      global.clockMs=13000;
      control.render(snap({lifecycle:'sleep',state:'sleep',enabled:true}));
      tick();
      out({at0,at3,at11,armed,escape,settled:cap(),
        label:trig.attrs['aria-label'],
        /* Mouvement coupé : le compteur, lui, ne s'arrête pas. */
        reducedMotionKeepsTheClock:/prefers-reduced-motion[\s\S]*animation:none/.test(H.STYLE),
      });
    """, name="starting")

    assert result["at0"] == "DÉMARRAGE 0 S"
    assert result["at3"] == "DÉMARRAGE 3 S"
    assert result["at11"] == "DÉMARRAGE 11 S"
    assert result["armed"] >= 1, "une minuterie d'affichage est bien armée"
    # Le sélecteur reste ouvrable et dit comment sortir.
    assert result["escape"][0] is True and result["escape"][1] is False
    assert "Éteint" in result["escape"][2]
    assert result["settled"] == "VEILLE", "le compteur se retire quand l'attente finit"
    assert result["reducedMotionKeepsTheClock"] is True


# --------------------------------------------------------------- la page


async def test_the_page_serves_the_pointer_before_the_hud_that_subscribes_to_it(tmp_path):
    """Constat F3 : un module de page est un repère substitué par le serveur, et
    son rang est porteur. Celui-ci lit `window.JarvisBarehands` **et** la couture
    de cycle de vie que le pointeur pose dessus — une surface **gelée**, donc
    impossible à compléter après coup. Servi trop tôt, le contrôle ne s'installe
    pas ; l'ordre est donc asserté par index dans la page servie, pas par la
    seule présence des repères."""

    control = ControlCenter(runtime_root=tmp_path, project_root=tmp_path)
    html = (await control.index(None)).text
    raw = PAGE_HTML.read_text(encoding="utf-8")

    assert BAREHANDS_HUD_SCRIPT_MARKER in raw, "le repère vit dans la page"
    assert raw.index(BAREHANDS_SCRIPT_MARKER) < raw.index(BAREHANDS_HUD_SCRIPT_MARKER)
    assert BAREHANDS_HUD_SCRIPT_MARKER not in html, "le repère a été remplacé"
    assert "root.JarvisBarehandsHud=api" in html
    assert html.index("window.JarvisBarehands=Object.freeze") < html.index(
        "function installJarvisBarehandsHud"
    )
    # L'emplacement est déclaré dans la page : c'est lui qui porte le rang
    # d'empilement du registre, et le module refuse de s'installer sans lui.
    assert 'id="barehandsHud"' in raw
    # Le registre d'empilement le nomme : docs/control-center-shell.md depuis la
    # Slice 01 de l'orbital UI, avec un miroir en tête de page.
    registry = (ROOT / "docs" / "control-center-shell.md").read_text(encoding="utf-8")
    assert "| 32 | `#barehandsHud` | `control_center_barehands_hud.js` | `#${DOM.hostId} .bh-hud-btn` |" in registry
    # Le miroir de la page nomme le contrôle au rang 32, quelle que soit la place de ses voisins (`#chatTab`,
    # que cette ligne citait, est devenu `#railDock` le 2026-10-29 : l'assertion littérale était périmée).
    mirror = re.search(r"@shell-layer 32: ([^\n*]+)", raw)
    assert mirror and "#barehandsHud" in [name.strip() for name in mirror.group(1).split(",")], \
        "le registre d'empilement le nomme"
    # Le contrôle n'entre pas dans le dock : le dock reste six boutons de texte.
    dock = raw[raw.index('<nav class="dock"'):raw.index("</nav>")]
    assert "barehandsHud" not in dock


def test_the_control_refuses_by_name_rather_than_guessing(tmp_path):
    """« Un refus codé plutôt qu'un défaut plausible » (contrat, § en tête).

    Trois absences possibles, trois refus nommés et confinés : sans la surface,
    sans la couture, sans l'emplacement. Et confinés veut dire confinés — la
    page servie n'a qu'une balise `<script>`, donc une levée qui remonterait
    emporterait la scène, la chronologie et le Test Lab avec elle."""

    result = run_node(tmp_path, PATCH + BROWSER_HEAD + DOM_PATCH + TIMERS + """
      const codes=[];
      const realError=console.error;
      console.error=line=>codes.push(String(line));
      const load=()=>{delete require.cache[require.resolve(HUD_PATH)];require(HUD_PATH)};
      /* 1. Aucun pointeur : la surface n'existe pas. */
      delete window.JarvisBarehands;
      load();
      /* 2. Une surface, mais pas de couture : le contrôle ne se tairait pas —
            il refuserait, parce qu'un bouton qui n'apprend jamais rien est
            indiscernable d'un bouton qui marche. */
      window.JarvisBarehands=Object.freeze({state:()=>({})});
      load();
      /* 3. La couture, mais pas les emplacements déclarés par la page. */
      window.JarvisBarehands=Object.freeze({state:()=>({}),
        openLifecycleSeam:()=>1,lifecycleSeam:()=>[]});
      hudHost.remove();
      cardsHost.remove();
      load();
      console.error=realError;
      /* **Slice 03** : le module porte deux surfaces, donc deux refus, et ils
         se trient par leur nom d'événement. C'est le point — un seul `try`
         pour les deux aurait fait d'un emplacement oublié la perte de la
         main. */
      const codeOf=line=>{const at=line.indexOf('{');
        return at<0?line:JSON.parse(line.slice(at)).code};
      const hudLines=codes.filter(l=>l.includes('barehands.hud_not_installed'));
      const palLines=codes.filter(l=>l.includes('barehands.palette_not_installed'));
      /* **Slice 04** : une troisième surface, donc un troisième `try` et un
         troisième refus. Les cartes n'ont besoin que de la surface gelée et de
         leur emplacement — pas d'une couture, puisqu'elles ne s'abonnent à
         rien — donc leurs deux causes ne sont pas celles des deux autres. */
      const cardLines=codes.filter(l=>l.includes('barehands.cards_not_installed'));
      out({installed:typeof window.JarvisBarehandsHud==='object',
        control:typeof window.JarvisBarehandsHudControl,
        palette:typeof window.JarvisBarehandsPalette,
        cards:typeof window.JarvisBarehandsHudCards,
        named:hudLines.length+palLines.length+cardLines.length===codes.length,
        codes:hudLines.map(codeOf),
        paletteCodes:palLines.map(codeOf),
        cardCodes:cardLines.map(codeOf)});
    """, name="refusals")

    # Le module s'expose quand même : c'est son **installation** qui refuse, pas
    # sa définition — la page servie n'a qu'une balise `<script>`, donc une levée
    # qui remonterait emporterait la scène, la chronologie et le Test Lab.
    assert result["installed"] is True
    assert result["control"] == "undefined", "aucun contrôle posé sur un refus"
    assert result["palette"] == "undefined", "ni palette : les deux refusent, chacune pour soi"
    assert result["named"] is True, "chaque refus part sous un nom cherchable"
    assert result["codes"] == [None, "barehands_hud_seam_missing", "barehands_hud_host_missing"]
    # **Slice 03** : la palette refuse en parallèle et sous **ses** codes. Sans
    # surface elle n'a pas de code (c'est la même absence que pour la main) ;
    # avec une surface trop ancienne, c'est sa couture d'outil qui manque.
    assert result["paletteCodes"] == [None, "barehands_palette_seam_missing",
                                      "barehands_palette_seam_missing"]
    # **Slice 04** : les cartes refusent elles aussi pour leur compte, et
    # **elles ne refusent pas aux mêmes moments** — c'est tout l'intérêt de
    # trois `try` au lieu d'un. Elles n'ont besoin d'aucune couture : elles ne
    # s'abonnent à rien, l'aide étant immobile et le diagnostic se relisant à
    # la seconde tant que sa carte est ouverte. Deux causes, donc, et non trois
    # comme pour la main : pas de surface (1), pas d'emplacement (3). Au
    # passage (2) elles s'installent alors que les deux autres échouent, ce qui
    # est exactement ce qu'on veut lire — une page à moitié servie garde ce
    # qu'elle peut garder.
    assert result["cardCodes"] == [None, "barehands_cards_host_missing"]
    # Et le global posé au passage (2) survit à l'échec de (3) : la page n'a
    # pas d'installation qui se défait. Le dire plutôt que de prétendre le
    # contraire — l'assertion décrit ce qui arrive, pas ce qui arrangerait.
    assert result["cards"] == "object"


# ------------------------------------------- les quatre actions rapides (Slice 02)


def test_the_right_click_offers_exactly_the_five_quick_actions(tmp_path):
    """**Décision 8**, et les deux absences qui la complètent.

    Cinq entrées, dans cet ordre : Réglages, Calibration, Test (Slice 09
    adaptative), Aide/Gestes, Diagnostic. **Aucune activation ni aucun mode** (décision 9) — le cycle de
    vie appartient au clic gauche, et deux commandes pour un même état
    finiraient par se contredire. **Aucun Tutoriel** (décision 10).

    Le menu n'est pas fabriqué ici : c'est le `.ctxmenu` de la page, atteint
    par son contrat `{title,items,pos,origin,run}`. Le double l'enregistre tel
    qu'il le reçoit, donc ce test décrit ce que la page affichera vraiment."""

    result = run_node(tmp_path, browser() + """
      const box=sandbox();
      box.start({lifecycle:'sleep',state:'sleep',enabled:true});
      const trig=deepFind(box.box,n=>n.id===H.DOM.triggerId);
      trig.fire('contextmenu',{clientX:120,clientY:90,preventDefault(){}});
      const menu=box.lastMenu();
      out({
        opened:!!menu,title:menu.title,
        acts:menu.items.map(i=>i.act),
        labels:menu.items.map(i=>i.label),
        /* Le contrat du menu, honoré : une origine pour rendre le focus, et
           `run` pour ne pas tomber dans le dispatcher des cartes d'agents. */
        origin:menu.origin===trig,hasRun:typeof menu.run==='function',
        noId:menu.id===undefined||menu.id===null,
        pos:[menu.pos.x,menu.pos.y],
        /* Aucun séparateur : « exactement cinq entrées » se lit sur la
           liste, pas sur ce qu'on veut bien y compter. */
        separators:menu.items.filter(i=>i==='-').length,
        /* La table des portes, telle que le module la déclare. */
        gates:H.QUICK_ORDER.map(a=>H.QUICK_GATE[a]),
      });
    """, name="quickmenu")

    assert result["opened"] is True
    assert result["title"] == "Bare Hands"
    # Cinq depuis la Slice 09 adaptative (décision 65) : « Tester… » juste
    # après « Calibrer… », un autre verbe pour une autre chose.
    assert result["acts"] == ["settings", "calibration", "benchmark", "help", "diagnostics"]
    assert result["labels"][1:3] == ["Calibrer…", "Tester…"]
    assert result["separators"] == 0
    # Ni activation, ni mode, ni tutoriel — dans les actions comme dans les mots.
    joined = " ".join(result["acts"] + result["labels"]).lower()
    for banned in ("activ", "éteint", "veille", "mode", "tutoriel", "tutorial"):
        assert banned not in joined, banned
    # Chaque entrée route vers une porte de la surface gelée, jamais vers une
    # seconde implantation.
    assert result["gates"] == ["showSettings", "calibrate", "benchmark", "showHelp", "showDiagnostics"]
    assert result["origin"] is True and result["hasRun"] is True
    # `id` reste vide : le dispatcher des cartes d'agents ne doit jamais voir
    # ce menu comme l'un des siens (`.ctxmenu` est un élément partagé).
    assert result["noId"] is True
    assert result["pos"] == [120, 90], "le menu s'ouvre sous le pointeur"


def test_each_quick_action_calls_the_gate_the_rest_of_the_page_calls(tmp_path):
    """**Un seul chemin par capacité.** Le menu route, il n'implante pas.

    Chaque entrée appelle la porte que l'onglet, la console et — pour la
    calibration — la voix appellent déjà. Une seconde implantation de
    « calibrer » ou de « montrer les réglages » divergerait le jour où l'une
    des deux changerait, sans que personne ne voie laquelle l'utilisateur a
    prise."""

    result = run_node(tmp_path, browser() + """
      const run=async(act,options)=>{
        const box=sandbox(options);
        box.start({lifecycle:'sleep',state:'sleep',enabled:true});
        box.control.openQuickMenu({x:0,y:0});
        /* `run(act)` ne rend rien, et c'est le contrat : le dispatcher de la
           page fait `menu.run(button.dataset.act)` et jette la valeur. Ce
           qu'on observe est donc l'effet, jamais un retour. */
        box.clickMenu(act);
        await settle();
        return {calls:box.calls,
          logs:box.logs.filter(l=>l[1].indexOf('hud_action')>=0)
            .map(l=>[l[0],l[1],l[2].act,l[2].code||null])};
      };
      out({
        settings:await run('settings'),
        calibration:await run('calibration'),
        help:await run('help'),
        diagnostics:await run('diagnostics'),
        /* Un refus que la porte rend elle-même (`{ok:false,code}`) : il se
           journalise ici, il ne se redit pas une seconde fois à l'écran —
           `calibrate()` a déjà posé son toast avec sa cause réelle. */
        refused:await run('calibration',{calibrateRefuses:'barehands_calibration_no_camera'}),
        /* Une porte absente — un moteur plus ancien que ce contrôle — refuse
           sous un nom cherchable au lieu de se taire. */
        missing:await (async()=>{
          const box=sandbox();
          box.start({lifecycle:'sleep',state:'sleep',enabled:true});
          delete box.surface.showHelp;
          box.control.openQuickMenu({x:0,y:0});
          box.clickMenu('help');
          await settle();
          return {failure:box.control.failure(),open:box.control.isOpen(),
            code:(box.logs.find(l=>l[1].indexOf('hud_action_failed')>=0)||[0,0,{}])[2].code};
        })(),
      });
    """, name="quickroute")

    assert result["settings"]["calls"] == ["showSettings"]
    assert result["calibration"]["calls"] == ["calibrate"]
    assert result["help"]["calls"] == ["showHelp"]
    assert result["diagnostics"]["calls"] == ["showDiagnostics"]
    # Le chemin normal se journalise aussi : « rien dans le journal » ne doit
    # pas vouloir dire à la fois « tout va bien » et « mort ».
    assert result["settings"]["logs"] == [["info", "barehands.hud_action_taken", "settings", None]]
    # Un refus rendu par la porte est journalisé sous sa cause réelle, jamais
    # réétiqueté en générique.
    assert result["refused"]["calls"] == ["calibrate"]
    assert result["refused"]["logs"] == [
        ["warn", "barehands.hud_action_refused", "calibration", "barehands_calibration_no_camera"]
    ]
    # Et une porte manquante : refus nommé, **vu** dans la bande du sélecteur.
    assert result["missing"]["code"] == "barehands_hud_entry_missing"
    assert "Aide" in result["missing"]["failure"]
    assert result["missing"]["open"] is True, "un refus se voit, il ne se devine pas"


def test_calibration_says_why_it_cannot_be_chosen(tmp_path):
    """**Une entrée grisée dit pourquoi.** Deux des trois refus de
    `startCalibration` sont connaissables avant le clic : ils sont affichés,
    sous le **code du moteur** et non sous un code inventé ici.

    Le troisième, `barehands_calibration_no_camera`, ne l'est pas — depuis une
    panne, `activate()` peut reprendre la caméra — donc l'entrée reste
    choisissable et le refus arrive à l'exécution. Griser dirait « ça ne
    marchera pas » là où la vérité est « il faut essayer pour savoir »."""

    result = run_node(tmp_path, browser() + """
      const at=(view,settings)=>H.quickItemsOf(view,settings)
        .find(i=>i.act===H.QUICK.CALIBRATION);
      const awake=H.presentationOf(snap({lifecycle:'sleep',state:'sleep',enabled:true}));
      const dark=H.presentationOf(snap({lifecycle:'off',state:'off',enabled:false}));
      const broken=H.presentationOf(snap({lifecycle:'error',state:'error',
        code:'camera_denied',enabled:true}));
      out({
        ok:at(awake,{calibrationEnabled:true}),
        unchecked:at(awake,{calibrationEnabled:false}),
        off:at(dark,{calibrationEnabled:true}),
        unreadable:at(awake,null),
        /* Une panne **ne** grise **pas** : `activate()` peut reprendre. */
        error:at(broken,{calibrationEnabled:true}),
        /* Aucune autre entrée ne se grise, sauf « Tester… » quand Bare Hands
           est éteint (Slice 09 adaptative) : elles n'ont pas de pré-condition
           connaissable, et la surface qu'elles ouvrent dit elle-même ce qui
           manque. */
        others:H.quickItemsOf(dark,null).filter(i=>i.act!==H.QUICK.CALIBRATION&&i.act!==H.QUICK.BENCHMARK)
          .map(i=>i.note===undefined),
        testerOff:H.quickItemsOf(dark,null).find(i=>i.act===H.QUICK.BENCHMARK),
        /* Le test ne dépend pas de « Proposer la calibration » : il ne
           mesure pas la main et ne change rien. */
        testerUnchecked:H.quickItemsOf(awake,{calibrationEnabled:false}).find(i=>i.act===H.QUICK.BENCHMARK),
      });
    """, name="quickdisabled")

    assert result["ok"] == {"act": "calibration", "label": "Calibrer…"}
    assert result["error"] == {"act": "calibration", "label": "Calibrer…"}
    # Décoché dans les réglages, et Bare Hands éteint : **deux causes, deux
    # codes** depuis la Slice 08. Ils en partageaient un, et seule la phrase
    # les distinguait — un code qui ne discrimine rien ne fait pas son métier,
    # et c'est la voix qui le payait, puisque le canal ne remonte qu'un code et
    # un `reason`. Les deux remèdes sont incompatibles : cocher une case, ou
    # rallumer Bare Hands.
    assert result["unchecked"]["note"] == "barehands_calibration_disabled"
    assert "Proposer la calibration" in result["unchecked"]["label"]
    assert result["off"]["note"] == "barehands_calibration_lifecycle_off"
    assert "éteint" in result["off"]["label"]
    assert result["unchecked"]["note"] != result["off"]["note"]
    # Une surface illisible est une **troisième** cause : elle ne se déguise
    # pas en « décoché », ce qui enverrait l'utilisateur cocher une case déjà
    # cochée.
    assert result["unreadable"]["note"] == "barehands_hud_surface_missing"
    assert "pas lisibles" in result["unreadable"]["label"]
    assert result["others"] == [True, True, True]
    assert result["testerOff"]["note"] == "barehands_benchmark_lifecycle_off"
    assert "éteint" in result["testerOff"]["label"]
    assert result["testerUnchecked"] == {"act": "benchmark", "label": "Tester…"}


def test_the_keyboard_reaches_the_same_menu_and_the_same_actions(tmp_path):
    """**Exigence de la Slice : un équivalent clavier.** Quatre actions qui
    n'auraient qu'un chemin, et ce chemin la souris, ne seraient pas
    atteignables du tout pour qui n'en a pas.

    La touche Menu et Maj+F10 ouvrent le **même** menu, aux mêmes entrées, au
    même `run`. Et comme la touche Menu produit *aussi* un `contextmenu` dans
    les navigateurs, la garde de 700 ms — le motif des cartes d'agents —
    empêche l'ouverture double ; passé le délai, la souris rouvre normalement."""

    result = run_node(tmp_path, browser() + """
      const box=sandbox();
      box.start({lifecycle:'sleep',state:'sleep',enabled:true});
      const trig=deepFind(box.box,n=>n.id===H.DOM.triggerId);
      let prevented=0;
      const key=(k,extra)=>trig.fire('keydown',
        Object.assign({key:k,preventDefault(){prevented+=1}},extra||{}));
      key('ContextMenu');
      const byMenuKey=box.lastMenu();
      key('F10',{shiftKey:true});
      const byShiftF10=box.lastMenu();
      const afterKeys=box.menus.length;
      /* Le `contextmenu` que la touche Menu produit derrière elle : dédupliqué. */
      trig.fire('contextmenu',{clientX:0,clientY:0,preventDefault(){prevented+=1}});
      const afterEcho=box.menus.length;
      /* Passé la garde, la souris rouvre. */
      global.clockMs+=H.KBD_MENU_GUARD_MS+1;
      trig.fire('contextmenu',{clientX:40,clientY:60,preventDefault(){prevented+=1}});
      const afterLater=box.menus.length;
      out({afterKeys,afterEcho,afterLater,prevented,
        sameActs:JSON.stringify(byMenuKey.items.map(i=>i.act))
          ===JSON.stringify(byShiftF10.items.map(i=>i.act)),
        acts:byMenuKey.items.map(i=>i.act),
        /* Ouvert au clavier, le menu s'ancre **sous le bouton** et non dans le
           coin de l'écran, où (0,0) l'aurait mis. */
        anchored:byMenuKey.pos.above!==byMenuKey.pos.y,
      });
    """, name="quickkeyboard")

    assert result["afterKeys"] == 2, "les deux touches ouvrent le menu"
    assert result["sameActs"] is True
    assert result["acts"] == ["settings", "calibration", "benchmark", "help", "diagnostics"]
    assert result["anchored"] is True
    # L'écho de la touche Menu ne rouvre rien ; la souris, plus tard, si.
    assert result["afterEcho"] == 2, "la garde de 700 ms déduplique l'écho du clavier"
    assert result["afterLater"] == 3
    assert result["prevented"] == 4, "le menu du navigateur est écarté à chaque fois"


def test_the_two_popups_never_cover_each_other_and_the_menu_refuses_by_name(tmp_path):
    """`.ctxmenu` est un élément **partagé** de la page, au rang 80 ; le
    sélecteur de mode est au rang 36. Les deux ouverts en même temps, le menu
    recouvrirait le sélecteur et l'on choisirait un mode à l'aveugle. Ouvrir
    l'un ferme donc l'autre, **dans les deux sens**.

    Et sans le menu de la page — une page servie à moitié — le clic droit
    refuse sous `barehands_hud_menu_missing`, à l'écran et au journal, mais le
    **bouton s'installe quand même** : perdre les actions rapides est moins
    grave que perdre le cycle de vie (décision 1)."""

    result = run_node(tmp_path, browser() + """
      const box=sandbox();
      box.start({lifecycle:'sleep',state:'sleep',enabled:true});
      const trig=deepFind(box.box,n=>n.id===H.DOM.triggerId);
      // Le menu d'abord, le sélecteur ensuite : le menu est refermé.
      trig.fire('contextmenu',{clientX:10,clientY:10,preventDefault(){}});
      box.control.open();
      const closedByChooser=box.closes.length;
      const chooserOpen=box.control.isOpen();
      // Le sélecteur ouvert, un clic droit le referme avant d'ouvrir le menu.
      global.clockMs+=H.KBD_MENU_GUARD_MS+1;
      trig.fire('contextmenu',{clientX:10,clientY:10,preventDefault(){}});
      const chooserAfter=box.control.isOpen();
      /* Sans menu de page : le contrôle vit, le clic droit refuse, et le refus
         se **voit** — la bande du sélecteur est le seul canal visible d'ici. */
      const bare=sandbox({noMenu:true});
      bare.start({lifecycle:'sleep',state:'sleep',enabled:true});
      const bareTrig=deepFind(bare.box,n=>n.id===H.DOM.triggerId);
      bareTrig.fire('contextmenu',{clientX:10,clientY:10,preventDefault(){}});
      const note=deepFind(bare.box,n=>n.id===H.DOM.noteId);
      out({closedByChooser,chooserOpen,chooserAfter,
        // Le bouton de cycle de vie, lui, est bien là et bien vivant.
        stillThere:!!bareTrig&&bare.control.presentation().lifecycle,
        failure:bare.control.failure(),
        seen:{hidden:note.hidden,text:note.textContent},
        code:(bare.logs.find(l=>l[1].indexOf('hud_menu_unavailable')>=0)||[0,0,{}])[2].code,
      });
    """, name="quickshared")

    assert result["closedByChooser"] >= 1, "ouvrir le sélecteur referme le menu"
    assert result["chooserOpen"] is True
    assert result["chooserAfter"] is False, "un clic droit referme le sélecteur"
    # Le refus confiné : le cycle de vie survit à l'absence du menu.
    assert result["stillThere"] == "sleep"
    assert result["code"] == "barehands_hud_menu_missing"
    assert "actions rapides" in result["failure"]
    assert result["seen"]["hidden"] is False and result["seen"]["text"] == result["failure"]


def test_the_page_lets_the_control_take_the_menu_it_does_not_build(tmp_path):
    """**Ce sur quoi l'injection repose, épinglé.**

    Le contrôle est inséré à la ligne du repère HUD, très en amont du menu
    contextuel de la page. Passer `showMenu` à cet instant ne marche que parce
    que c'est une **déclaration de fonction** : remontée et initialisée avant
    que le premier énoncé du `<script>` ne tourne. Réécrite un jour en
    `const showMenu=...`, elle serait en zone morte à l'insertion, `typeof`
    lèverait, et le contrôle s'installerait sans clic droit — silencieusement,
    puisque le module traite l'absence comme un cas légitime.

    `ctxMenu`, lui, **est** un `const` déclaré plus bas, et c'est pour cela que
    l'appel est enveloppé dans une flèche : il part au clic, pas à l'insertion.

    Et le module ne fabrique pas de second menu : un seul `.ctxmenu` existe
    dans la page, au rang 80 — au-dessus du sélecteur de mode (36), donc le
    menu recouvre bien le sélecteur qu'il remplace, et non l'inverse."""

    import asyncio

    control = ControlCenter(runtime_root=tmp_path / "runtime", project_root=tmp_path,
                            barehands_vendor_root=tmp_path / "vendor")
    served = asyncio.run(control.index(None)).text
    raw = PAGE_HTML.read_text(encoding="utf-8")

    # Déclarations de fonction : remontées, donc lisibles à l'insertion.
    assert "\nfunction showMenu({" in raw
    assert "\nfunction closeMenu(restore){" in raw
    # Le contrôle est inséré **avant** elles, et les prend quand même.
    assert served.index("function installJarvisBarehandsHud") < served.index("function showMenu({")
    assert "showMenu:typeof showMenu==='function'?spec=>showMenu(spec):undefined" in served
    # Un seul menu dans la page : le module en est un consommateur, pas un auteur.
    assert served.count('class="ctxmenu"') == 1
    assert "JarvisBarehandsHud" not in served[served.index('class="ctxmenu"'):
                                             served.index('class="ctxmenu"') + 400]
    # Les rangs : le menu (80) au-dessus du sélecteur de mode (36).
    registry = (ROOT / "docs" / "control-center-shell.md").read_text(encoding="utf-8")
    assert "| 80 | `.ctxmenu` | `control_center.html` | `.ctxmenu` | the one shared context menu, above the choosers it replaces |" in registry
    assert "@shell-layer 80: .ctxmenu" in raw
    assert ".ctxmenu{position:fixed;z-index:80" in raw
    assert "z-index:36" in served, "le sélecteur de mode garde son rang"



# ------------------------------------- l'interrupteur venu d'ailleurs


def test_a_switch_flipped_on_the_server_reaches_the_button_without_a_reload(tmp_path):
    """**Le bouton suit le serveur, sur le battement que la page fait déjà.**

    `enabled` est un réglage du serveur, et cette page n'est pas la seule à
    l'écrire : un outil MCP, un `curl`, un second onglet le changent sans
    qu'elle n'ait rien émis. Elle ne le relisait qu'au chargement et en réponse
    à ses *propres* écritures — le sélecteur affichait donc l'ancien mode
    jusqu'au prochain rechargement, caméra comprise.

    Trois garanties, et ce sont elles qui font la différence entre « ça
    marche » et « ça marche sans rien casser » :

    - **ça suit** : l'état, le réglage et ce que le bouton peint se mettent
      d'accord avec ce que le statut vient de dire ;
    - **ça n'écrit pas** : une lecture qui reposterait ferait une boucle
      POST/sondage, donc le compteur d'écritures du serveur ne bouge pas d'un
      cran pendant toute la séquence ;
    - **ça ne double pas une écriture en vol** : un statut calculé avant un
      POST qui n'a pas encore répondu ne rend pas l'ancienne valeur au moteur.

    Le rendu à l'écran, lui, se constate au pixel dans Chrome (le bouton passe
    de « VEILLE » à « ÉTEINT » en une seconde, webcam rendue) ; sous node,
    MediaPipe ne se charge pas et le contrôleur ne dépasse jamais `starting`,
    ce que ce fichier préfère dire que simuler."""

    result = run_node(tmp_path, browser("server.state.enabled=true;") + """
      await settle();
      const writes=()=>server.calls.filter(c=>c.body).length;
      const writesAtStart=writes();
      const seen=()=>({enabled:BAREHANDS.state().enabled,
        setting:BAREHANDS.settings().enabled,
        painted:BAREHANDS.lifecycleStatus().enabled,
        listening:BAREHANDS.lifecycleSeam().includes('hud')});
      const before=seen();
      /* Ce que `refreshStatus` fait a chaque seconde : le bloc `barehands` de
         `/api/status`, donne tel quel. Un statut qui ne dit rien de neuf ne
         doit rien declencher. */
      const unchanged=BAREHANDS.gate({enabled:true});
      /* Un statut sans bloc Bare Hands ne vaut pas « eteint » : on ne devine
         pas un interrupteur. */
      const silent=[BAREHANDS.gate(null),BAREHANDS.gate({}),BAREHANDS.gate({enabled:'false'})];
      const afterSilence=seen();
      /* Et maintenant le serveur dit non, sans que la page n'ait rien demande. */
      const off=BAREHANDS.gate({enabled:false});
      await settle();
      const afterOff=seen();
      /* Une ecriture en vol gagne : le statut peut etre plus vieux qu'elle. */
      const pending=BAREHANDS.tool('pan');
      const duringWrite=BAREHANDS.gate({enabled:true});
      const busySaw=BAREHANDS.state().enabled;
      await pending;
      await settle();
      /* Puis le serveur le rallume, toujours de l'exterieur. */
      const on=BAREHANDS.gate({enabled:true});
      await settle();
      out({before,unchanged,silent,afterSilence,off,afterOff,
        duringWrite,busySaw,on,afterOn:seen(),
        /* Le seul POST de la sequence est celui que le test a lui-meme
           demande (`tool`) : aucune reconciliation n'a reecrit le serveur. */
        writesDelta:writes()-writesAtStart,
        wrote:server.calls.filter(c=>c.body).slice(writesAtStart).map(c=>c.body.tool),
        /* Les huit autres reglages ne sont pas dans le statut et ne sont donc
           pas touches : les deviner d'usine effacerait l'outil choisi. */
        tool:BAREHANDS.settings().tool});
    """, name="gate")

    assert result["before"] == {"enabled": True, "setting": True, "painted": True,
                                "listening": True}, "le bouton écoute bien la couture"
    # Rien à faire : rien ne se passe.
    assert result["unchanged"] is None
    assert result["silent"] == [None, None, None], "un statut muet ne vaut pas « éteint »"
    assert result["afterSilence"] == result["before"]
    # Le serveur dit non : l'état, le réglage et ce que le bouton peint suivent.
    assert result["off"] is False
    assert result["afterOff"] == {"enabled": False, "setting": False, "painted": False,
                                  "listening": True}
    # Une écriture en vol n'est pas doublée par une lecture plus ancienne.
    assert result["duringWrite"] is None and result["busySaw"] is False
    # Et le retour à vrai passe par le même chemin.
    assert result["on"] is True
    assert result["afterOn"]["enabled"] is True and result["afterOn"]["painted"] is True
    # Aucune réconciliation n'a réécrit le serveur : pas de boucle POST/sondage.
    assert result["writesDelta"] == 1 and result["wrote"] == ["pan"]
    assert result["tool"] == "pan", "le statut ne réécrit pas les huit autres réglages"


def test_the_status_heartbeat_is_what_feeds_the_switch_and_nothing_polls_twice(tmp_path):
    """**Le battement existant, pas un second sondage.**

    `/api/status` bat déjà à la seconde pour le reste de la page et porte déjà
    `barehands.enabled` (Slice 12) ; la réconciliation s'y branche, comme la
    scène et comme le canal de commandes. Une seconde boucle sur
    `GET /api/barehands` dirait la même chose deux fois — et le jour où l'une
    des deux se tait, personne ne saurait laquelle.

    Épinglé aussi : réconcilier ne **réécrit** jamais. `gate` ne connaît que
    l'état local, le moteur et le rendu ; le seul POST du module reste celui de
    `saveSettings`, et la libération de la caméra est **le même code** que
    celui du chargement (`applyEnabled`, partagé avec `applyServerState`) — pas
    une seconde implantation qui divergerait."""

    import asyncio
    import re

    control = ControlCenter(runtime_root=tmp_path / "runtime", project_root=tmp_path,
                            barehands_vendor_root=tmp_path / "vendor")
    served = asyncio.run(control.index(None)).text
    source = SCRIPT.read_text(encoding="utf-8")

    # La page donne le bloc du statut à la surface, dans le battement qui existe.
    status = served[served.index("async function refreshStatus()"):]
    status = status[:status.index("\nasync function openPanel")]
    assert "JarvisBarehands.gate(s.barehands)" in status
    assert "JarvisBarehandsCommandChannel.gate(s.barehands)" in status, (
        "le canal de commandes garde le sien : deux consommateurs d'un même fait"
    )
    # Et personne n'ouvre une seconde boucle sur la route des réglages.
    for loop in re.findall(r"setInterval\([^)]*\)", served):
        assert "/api/barehands" not in loop, loop
    assert "setInterval(refreshStatus,1000)" in served

    # `gate` ne parle qu'à la page : ni POST, ni fetch, ni route. Lu sur le
    # **code**, commentaires retirés — ils nomment justement ce qu'il ne fait pas.
    body = source[source.index("  function gate(barehands){"):]
    body = body[:body.index("\n  /* Ce que le serveur vient de dire")]
    code = re.sub(r"/\*.*?\*/", "", body, flags=re.S)
    for forbidden in ("api(", "POST", "fetch(", "setInterval", "setTimeout"):
        assert forbidden not in code, forbidden
    assert "if(view.busy)return null" in code, "une écriture en vol n'est pas doublée"
    assert "applyEnabled(enabled)" in code

    # Et c'est le **même** chemin que le chargement : une seule implantation de
    # « le serveur dit non », donc une seule façon de rendre l'objectif.
    assert source.count("function applyEnabled(enabled){") == 1
    engine = source[source.index("  function applyEnabled(enabled){"):]
    engine = engine[:engine.index("\n  }") + 4]
    assert "controller.enable()" in engine and "controller.disable()" in engine
    assert "applyEnabled(state&&state.enabled===true)" in source, (
        "`applyServerState` passe par le même moteur"
    )


def test_select_method_is_the_same_sequence_as_the_chooser(tmp_path):
    """Slice 03 de la roue orbitale (D5) : `selectMethod` n'est pas une porte de
    plus. Souris = `choose('off')` (`disable`, avec le seul motif qui change la
    phrase du toast), Bare Hands = `choose('active')` (`activate` puis
    `enable`) ; une méthode inconnue se refuse sous un nom."""

    result = run_node(tmp_path, browser() + """
      const box=sandbox();
      let seen=null;const real=box.surface.disable;
      box.surface.disable=options=>{seen=options===undefined?'none':options;return real()};
      box.start({lifecycle:'active',state:'active',enabled:true});
      await box.control.selectMethod('mouse',{reason:'mouse_takeover'});await settle();
      const mouse={calls:[...box.calls],seen,landed:[box.at().lifecycle,box.at().enabled]};
      box.calls.length=0;
      await box.control.selectMethod('bare_hands');await settle();
      const hands={calls:[...box.calls],landed:[box.at().lifecycle,box.at().enabled]};
      let refused=null;try{await box.control.selectMethod('pen')}catch(e){refused=e.code}
      out({mouse,hands,refused,exported:Object.keys(window.JarvisBarehandsHudControl).includes('selectMethod')});
    """, name="select-method")
    assert result["mouse"] == {"calls": ["disable"], "seen": {"reason": "mouse_takeover"}, "landed": ["off", False]}
    assert result["hands"] == {"calls": ["activate", "enable"], "landed": ["active", True]}
    assert result["refused"] == "barehands_hud_method_unknown"
    assert result["exported"] is True


def test_an_unavailable_page_refuses_to_light_up_before_touching_the_camera(tmp_path):
    """Slice 04b de maestro-hands-welcome-open-pages : mode assistant sans modèles (`offer().surface` `unavailable`),
    Veille et Actif sont refusés **avant** tout appel au moteur (aucune caméra ouverte pour échouer), sous la phrase de
    la page et son code ; Éteint reste permis. `product` : la séquence d'avant."""

    result = run_node(tmp_path, browser() + """
      const offer={surface:'unavailable',code:'barehands_assets_missing',note:'modèles absents',
        reason:'Les modèles de suivi des mains ne sont pas installés avec ce Maestro.'};
      const box=sandbox();box.surface.offer=()=>offer;
      box.start({lifecycle:'off',state:'off'});
      const picked=await box.control.selectMethod('bare_hands');await settle();
      const active={out:picked,calls:[...box.calls],failure:box.control.failure(),open:box.control.isOpen(),
        logs:box.logs.filter(l=>l[1]==='barehands.hud_mode_refused').map(l=>l[2].code)};
      box.calls.length=0;box.control.close();box.control.open();
      await modeButton(box.box,'sleep').fire('click');await settle();
      const sleep={calls:[...box.calls],failure:box.control.failure()};
      box.calls.length=0;
      const off={out:await box.control.selectMethod('mouse'),calls:[...box.calls]};await settle();
      const ok=sandbox();ok.surface.offer=()=>({surface:'product',code:null,note:'',reason:''});
      ok.start({lifecycle:'off',state:'off'});
      await ok.control.selectMethod('bare_hands');await settle();
      out({active,sleep,off,product:ok.calls});
    """, name="unavailable")
    reason = "Les modèles de suivi des mains ne sont pas installés avec ce Maestro."
    assert result["active"]["out"] is None and result["active"]["calls"] == []
    assert result["active"]["failure"] == f"Le mode « Actif » n’a pas été pris : {reason}"
    assert result["active"]["open"] is True, "the refusal reopens the chooser on its sentence"
    assert result["active"]["logs"] == ["barehands_assets_missing"]
    assert result["sleep"] == {"calls": [], "failure": f"Le mode « Veille » n’a pas été pris : {reason}"}
    assert result["off"] == {"out": "off", "calls": ["disable"]}
    assert result["product"] == ["activate", "enable"]


def test_the_wheel_takes_the_column_only_while_it_is_on():
    """Roue allumée, le contrôle du haut-gauche et la bande d'outils quittent la
    vue par défaut (leurs fonctions sont dans Sélection) ; roue éteinte — son
    drapeau, retrait en Slice 04 — ils restent : c'est le retour arrière. Le
    navigateur le mesure (`test_selection_method_browser`)."""

    source = HUD.read_text(encoding="utf-8")
    assert "body:has(#toolWheel:not([hidden])) #${DOM.hostId}," in source
    assert "body:has(#toolWheel:not([hidden])) #${DOM.paletteId}{display:none}" in source
