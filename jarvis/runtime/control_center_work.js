/* Logique pure du panneau Agents : garde de révision, projection d'un travail
   Core en carte, durées (tâche 13), et cohérence mode / vérification du
   locuteur (tâche 08).

   Ce fichier est inséré tel quel dans la page par `ControlCenter.index` : la
   page reste un document unique, sans ressource externe, donc sans risque de
   servir au navigateur une version que le serveur n'a plus. Les tests
   exécutent ce même fichier avec node — ces fonctions ne touchent ni au DOM
   ni à l'état de la page, elles ne dépendent que de leurs arguments. */

/* Statuts Core non terminaux : le travail n'a pas d'heure de fin. */
const ACTIVE=new Set(['pending','running','blocked']);

/* Révision Core : une réponse plus ancienne que l'instantané tenu pour le même
   magasin ne rembobine rien ; un autre store_id (Core redémarré) remplace
   tout. Même règle que `accept_snapshot` côté serveur. */
function acceptWork(held,next){
  if(!next||!next.store_id||typeof next.revision!=='number')return false;
  if(!held||held.store_id!==next.store_id)return true;
  return next.revision>=held.revision;
}

/* Date ISO de Core en millisecondes, ou null si elle manque ou ne se lit pas. */
function msOf(iso){const v=Date.parse(iso||'');return isFinite(v)?v:null}

/* Décalage « horloge serveur − horloge locale », estimé au milieu de
   l'aller-retour. null : le serveur n'a pas donné d'heure, et le décalage
   tenu ne change pas. */
function clockSkew(serverMs,sentAt,receivedAt){
  if(typeof serverMs!=='number'||!isFinite(serverMs))return null;
  return serverMs-Math.round((sentAt+receivedAt)/2);
}

/* Un travail Core affiché comme une carte. Les champs d'état viennent de Core
   et priment ; `diag` (tâche du tracker de même work_key) n'ajoute que ce
   que Core ne porte pas : prompt, type de sous-agent, tool_use_id, trace. */
function coreTask(item,diag){
  const d=diag||{};
  return {...d,id:item.external_id,provider_id:d.id||'',core:true,diag:!!diag,source:item.source,provider:item.source,
    kind:item.kind||d.kind||'other',status:item.status,description:item.label||'',activity:item.activity||'',
    summary:item.summary||'',model:item.model||'',error_class:item.error_class||'',
    started_ms:msOf(item.started_at),ended_ms:msOf(item.ended_at),background:!!item.background,
    tokens:item.tokens||0,tool_uses:item.tool_uses||0,parent_id:item.parent_external_id||null,
    progress:item.progress_fraction,work_id:item.work_id||'',revision:item.revision,
    /* Tâche éphémère : Core fait foi (il la rabaisse à la première fin anormale). */
    ephemeral:!!item.ephemeral};
}

function isRunning(t){return !!t&&ACTIVE.has(t.status)}

/* Durée tirée des seules dates faisant foi (started_at / ended_at de Core) et
   de l'heure serveur (`now` : horloge locale corrigée de `clockSkew`) : aucun
   compteur tenu à part. Terminé : durée figée. En cours : depuis le début.
   Sans date de début, ou terminé sans date de fin : rien à afficher. */
function taskElapsed(t,now){
  const start=Number(t.started_ms);
  if(!start)return null;
  const end=Number(t.ended_ms);
  if(end)return Math.max(0,end-start);
  return isRunning(t)?Math.max(0,now-start):null;
}

/* Vérification du locuteur à retenir quand le mode de conversation change
   (tâche 08). null : ne rien toucher, la valeur tenue reste — un aller-retour
   entre modes ne perd pas une observation enregistrée. '' : revenir au défaut
   du mode, parce que la valeur tenue serait refusée à l'enregistrement
   (solo_owner + shadow, open_room + enforce). Les combinaisons acceptées sont
   celles que le serveur décrit (`verification_modes_by_mode`) : la page ne
   redécide rien. */
function verificationForMode(current,allowed){
  if(!current)return null;
  if(!Array.isArray(allowed)||!allowed.length)return null;
  return allowed.includes(current)?null:'';
}

/* Brouillon d'autorisation après un changement de champ. Seules les clés
   touchées y restent : ce qui n'y figure pas n'est pas envoyé, et la valeur
   enregistrée (`stored`) continue de s'appliquer. Changer de mode relâche donc
   la vérification tenue dans le brouillon, et ne force le défaut du mode que
   si la valeur enregistrée serait refusée par le nouveau mode. */
function authDraftAfterChange(draft,key,value,stored,allowedByMode){
  const next={...draft,[key]:value};
  if(key!=='conversation_mode')return next;
  delete next.speaker_verification;
  const held={...stored,...next}.speaker_verification||'';
  const forced=verificationForMode(held,(allowedByMode||{})[value]);
  if(forced!==null)next.speaker_verification=forced;
  return next;
}

/* Exécution par les tests (node) ; dans la page, `module` n'existe pas. */
if(typeof module!=='undefined'&&module.exports)
  module.exports={ACTIVE,acceptWork,msOf,clockSkew,coreTask,isRunning,taskElapsed,verificationForMode,authDraftAfterChange};

/* --------------------------------------------------------------------------
   Jarvis Theme API (browser only) + Cosmos test theme.
   This block lives in the injected Control Center script so the theme layer can
   reuse the existing feature handlers without duplicating Agents/Trace/Settings.
   The Node unit tests that import this file never execute it.
   -------------------------------------------------------------------------- */
(function installJarvisThemeLayer(){
  if(typeof window==='undefined'||typeof document==='undefined')return;

  const STORAGE_KEY='jarvis.ui.theme';
  /* Identifiant du thème, et celui qu'il portait avant d'être rebaptisé. */
  const THEME_ID='cosmos';
  const LEGACY_THEME_ID='omega';
  const TAU=Math.PI*2;
  const VALID_STATES=new Set(['idle','sleep','waiting','listening','thinking','speaking']);
  const clamp=(v,min,max)=>Math.max(min,Math.min(max,v));
  const lerp=(a,b,t)=>a+(b-a)*t;
  const rgba=(rgb,a)=>`rgba(${Math.round(rgb[0])},${Math.round(rgb[1])},${Math.round(rgb[2])},${a})`;
  /* idle = IDLE (bleu grisé, séance fermée, micro local), sleep = SLEEP (gris), idle (ancien nom du repos unique), waiting = WAIT (bleu, session ouverte, personne
     ne parle), listening = LISTEN (vert, seulement quand la voix de
     l'utilisateur est captée). OFF (Voice hors ligne) : gris, `OFF_COLOR`. */
  const OFF_COLOR=[128,134,142];
  const STATE_COLORS={
    idle:[104,128,158],
    sleep:[128,134,142],
    waiting:[67,170,255],
    listening:[70,247,164],
    speaking:[255,151,61],
    thinking:[175,88,255],
  };

  /* ================================================= deux couleurs, deux rôles

     **`--cosmos-accent` est la couleur de l'agent, pas celle de l'interface.**
     `setSnapshot` plus bas la republie sur `document.documentElement` à chaque
     changement d'état vocal, depuis `STATE_COLORS` : bleu au repos, vert à
     l'écoute, orange quand JARVIS parle, violet quand il réfléchit. C'est
     juste, et c'est à l'orbe — la boule lumineuse **est** l'agent, c'est elle
     qui doit changer de couleur quand son état change.

     Ce qui ne l'était pas, c'est que le châssis s'y abonnait. La pastille
     d'état, les boutons de la barre d'outils et la carte de thème lisaient
     `--cosmos-accent` ; la colonne Bare Hands, sa palette, le jeton de main et
     la surimpression de calibration aussi. Tant que la voix était poussée au
     bouton, l'état dominant était `idle` et tout cela paraissait bleu. Depuis
     que le duplex GPT-Live parle en continu, l'état dominant est `speaking` :
     l'ambiance entière de la page virait à l'orange au rythme de la parole.
     L'utilisateur l'a dit mieux que nous — « c'est l'agent Jarvis qui doit
     changer de couleur selon ses états ; l'agent, c'est juste la boule
     lumineuse ».

     La règle tient donc en une phrase : **rien, hors de l'orbe, ne lit
     `--cosmos-accent`.** Le châssis prend `--accent`, le bleu de l'interface,
     qui ne dépend d'aucun état. La variable continue d'être publiée — l'orbe
     la possède et peut la donner — mais plus personne ne s'y abonne, et
     `tests/unit/test_agent_state_colour_stays_on_the_orb.py` le vérifie sur
     l'ensemble des fichiers servis plutôt que de faire confiance à ce
     commentaire. */
  const STYLE=`
#cosmosFace{position:absolute;inset:0;width:100%;height:100%;display:none;pointer-events:none;z-index:0}
html[data-jarvis-theme="cosmos"] #cosmosFace{display:block}
html[data-jarvis-theme="cosmos"] .face{display:none!important}
html[data-jarvis-theme="cosmos"] #app{background:
  radial-gradient(circle at 50% 48%,rgba(27,50,72,.18),transparent 34%),
  linear-gradient(180deg,#05090d 0%,#030609 100%)}
/* Peau seulement (docs/control-center-shell.md › One geometry, two skins) :
   la place et le rang de chaque surface de la coque sont ceux de la page, les
   mêmes dans les deux thèmes. Ici : couleurs, bordures, rayons, flou, icônes.
   tests/unit/test_control_center_shell_layers.py refuse toute position ou tout
   rang posé ici sur une surface de la coque. */
html[data-jarvis-theme="cosmos"] .dock .tool{display:block}
html[data-jarvis-theme="cosmos"] .dock button,
html[data-jarvis-theme="cosmos"] .rail-dock button{
  border-radius:10px;display:grid;place-items:center;
  border:1px solid var(--shell-stroke,rgba(174,205,220,.12));background:var(--shell-glass-bg,rgba(5,11,16,.46));
  color:rgba(213,231,239,.65);backdrop-filter:blur(16px);
  box-shadow:0 8px 24px rgba(0,0,0,.18);transition:var(--shell-dur,.18s) var(--shell-ease,ease)}
html[data-jarvis-theme="cosmos"] .dock button svg,
html[data-jarvis-theme="cosmos"] .rail-dock button svg{width:var(--shell-icon-sm,15px);height:var(--shell-icon-sm,15px);display:block}
html[data-jarvis-theme="cosmos"] .dock button:hover,
html[data-jarvis-theme="cosmos"] .dock button.active,
html[data-jarvis-theme="cosmos"] .rail-dock button:hover,
html[data-jarvis-theme="cosmos"] .rail-dock button[aria-expanded=true]{
  color:var(--accent,#6ee7ff);border-color:var(--shell-stroke-active,color-mix(in srgb,var(--accent,#6ee7ff) 46%,transparent));
  background:rgba(10,19,26,.72);transform:translateY(-1px)}
html[data-jarvis-theme="cosmos"] .dock .badge{right:-4px;top:-4px;transform:scale(.82)}
html[data-jarvis-theme="cosmos"] .bgpill{background:rgba(5,11,16,.56);backdrop-filter:blur(16px)}
html[data-jarvis-theme="cosmos"] .bgpop{border-radius:14px;background:rgba(4,10,15,.92);backdrop-filter:blur(26px)}
html[data-jarvis-theme="cosmos"] .panel{
  border:1px solid rgba(151,191,209,.14);border-radius:16px;
  background:var(--shell-glass-strong,rgba(4,10,15,.80));backdrop-filter:blur(26px);
  box-shadow:0 24px 80px rgba(0,0,0,.50);overflow:hidden}
html[data-jarvis-theme="cosmos"] .panel header{border-bottom-color:rgba(151,191,209,.12)}
html[data-jarvis-theme="cosmos"] .panel header h2{font-size:12px;letter-spacing:.1em}
/* Réglages (shell plein écran, Slice 02 de jarvis-settings-ui-reorganization) : le cosmos reste visible, flouté,
   derrière un voile plus léger ; le rail prend le verre du thème. */
html[data-jarvis-theme="cosmos"] .overlay{background:rgba(2,6,10,.72);backdrop-filter:blur(26px) saturate(1.15)}
html[data-jarvis-theme="cosmos"] .set-rail{background:rgba(5,11,16,.40)}
html[data-jarvis-theme="cosmos"] .choice.theme-choice{grid-template-columns:auto 1fr;border-radius:12px}
html[data-jarvis-theme="cosmos"] .choice.theme-choice.selected{
  border-color:color-mix(in srgb,var(--accent,#6ee7ff) 54%,transparent);
  background:color-mix(in srgb,var(--accent,#6ee7ff) 8%,#060d12)}
.theme-choice .theme-meta{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.theme-choice .theme-preview{margin-top:10px;height:48px;border:1px solid rgba(113,144,160,.12);
  border-radius:9px;position:relative;overflow:hidden;background:#05090d}
.theme-preview.circuit::before{content:'';position:absolute;inset:0;
  background:linear-gradient(90deg,transparent 24%,rgba(110,231,255,.16) 25% 26%,transparent 27% 54%,rgba(110,231,255,.13) 55% 56%,transparent 57%),
             linear-gradient(0deg,transparent 37%,rgba(110,231,255,.13) 38% 40%,transparent 41% 70%,rgba(110,231,255,.12) 71% 73%,transparent 74%)}
.theme-preview.circuit::after{content:'';position:absolute;width:30px;height:30px;border:1px solid #6ee7ff;border-radius:50%;
  left:50%;top:50%;transform:translate(-50%,-50%);box-shadow:0 0 16px rgba(110,231,255,.35)}
.theme-preview.cosmos::before{content:'';position:absolute;width:28px;height:28px;border:1px solid rgba(67,170,255,.78);
  border-radius:50%;left:50%;top:50%;transform:translate(-50%,-50%);box-shadow:0 0 18px rgba(67,170,255,.28)}
.theme-preview.cosmos::after{content:'';position:absolute;width:12px;height:12px;border-radius:50%;
  left:50%;top:50%;transform:translate(-50%,-50%);background:#43aaff;box-shadow:0 0 16px #43aaff}
@media(prefers-reduced-motion:reduce){
  html[data-jarvis-theme="cosmos"] .dock button,html[data-jarvis-theme="cosmos"] .rail-dock button{transition:none}
}`;

  function ensureStyle(){
    if(document.getElementById('jarvisThemeApiStyle'))return;
    const style=document.createElement('style');
    style.id='jarvisThemeApiStyle';
    style.textContent=STYLE;
    document.head.appendChild(style);
  }

  function toolIcon(name){
    const common='viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"';
    const icons={
      agents:`<svg ${common}><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87M16 3.13a4 4 0 0 1 0 7.75"/></svg>`,
      settings:`<svg ${common}><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .34 1.88l.06.06-2.83 2.83-.06-.06A1.7 1.7 0 0 0 15 19.4a1.7 1.7 0 0 0-1 .6 1.7 1.7 0 0 0-.4 1.1V21h-4v-.1A1.7 1.7 0 0 0 8.6 19.4a1.7 1.7 0 0 0-1.88.34l-.06.06-2.83-2.83.06-.06A1.7 1.7 0 0 0 4.6 15a1.7 1.7 0 0 0-.6-1 1.7 1.7 0 0 0-1.1-.4H3v-4h.1A1.7 1.7 0 0 0 4.6 8.6a1.7 1.7 0 0 0-.34-1.88l-.06-.06 2.83-2.83.06.06A1.7 1.7 0 0 0 9 4.6a1.7 1.7 0 0 0 1-.6 1.7 1.7 0 0 0 .4-1.1V3h4v.1A1.7 1.7 0 0 0 15.4 4.6a1.7 1.7 0 0 0 1.88-.34l.06-.06 2.83 2.83-.06.06A1.7 1.7 0 0 0 19.4 9a1.7 1.7 0 0 0 .6 1 1.7 1.7 0 0 0 1.1.4h.1v4h-.1a1.7 1.7 0 0 0-1.7.6Z"/></svg>`,
      trace:`<svg ${common}><path d="M3 12h4l2.2-6 4.1 12 2.2-6H21"/></svg>`,
      errors:`<svg ${common}><path d="M12 3 2.6 20h18.8L12 3Z"/><path d="M12 9v4M12 17h.01"/></svg>`,
      timeline:`<svg ${common}><path d="M4 4v16M10 4v7M10 15v5M16 4v3M16 11v9M20 4v16"/></svg>`,
      testlab:`<svg ${common}><path d="M10 3h4M10.5 3v6.2L5.2 18a2 2 0 0 0 1.7 3h10.2a2 2 0 0 0 1.7-3l-5.3-8.8V3"/><path d="M8 15h8"/></svg>`,
      mcp:`<svg ${common}><path d="M9 3v5M15 3v5"/><path d="M6 8h12v3a6 6 0 0 1-12 0Z"/><path d="M12 17v4"/></svg>`,
      workspace:`<svg ${common}><rect x="3" y="4" width="7" height="7" rx="1.5"/><rect x="14" y="4" width="7" height="7" rx="1.5"/><rect x="3" y="15" width="7" height="5" rx="1.5"/><path d="M10 7.5h4M6.5 11v4M17.5 11v6.5H10"/></svg>`,
      prefabs:`<svg ${common}><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 9h18M8 13h8M8 16.5h5"/></svg>`,
      inspector:`<svg ${common}><path d="M4 6h9M19 6h1M4 12h3M13 12h7M4 18h11M21 18h-1"/><circle cx="16" cy="6" r="2.2"/><circle cx="10" cy="12" r="2.2"/><circle cx="17.5" cy="18" r="2.2"/></svg>`,
    };
    return icons[name]||icons.trace;
  }

  /* Une icône par outil du lanceur (rangée et popover « Plus d’outils »). L'ordre
     est celui de la page, le même dans les deux thèmes (orbital-ui Slice 08) :
     la peau ne remplace que le libellé texte par l'icône. */
  function setCosmosTools(enabled){
    const specs=[
      ['openTimeline','timeline'],
      ['agentsButton','agents'],
      [null,'errors'],
      ['openSettings','settings'],
      [null,'trace'],
      ['openTestLab','testlab'],
      ['openMcpInspector','mcp'],
      ['openWorkspace','workspace'],
      ['openPrefabs','prefabs'],
      ['openStudioInspector','inspector'],
    ];
    for(const [id,name] of specs){
      const button=id?document.getElementById(id):document.querySelector(`.dock button[data-panel="${name}"]`);
      if(!button)continue;
      if(!button.dataset.jarvisOriginalHtml)button.dataset.jarvisOriginalHtml=button.innerHTML;
      /* Le nom du circuit imprimé est gardé et rendu au retour (QA S09 : après un aller-retour, WSP perdait
         « · mémoire, relations, artefacts ») ; en Cosmos l'icône remplace le code, qui sort du nom. Un nom réécrit
         entre-temps par un autre module (badge) est le plus frais : il n'est pas écrasé. */
      if(enabled){
        button.innerHTML=toolIcon(name);
        if(button.dataset.jarvisOriginalLabel===undefined)button.dataset.jarvisOriginalLabel=button.getAttribute('aria-label')||'';
        const plain=(button.dataset.jarvisOriginalLabel||button.title||name).replace(/ · [A-Z]{2,4}$/,'');
        button.setAttribute('aria-label',plain);button.dataset.jarvisCosmosLabel=plain;
      }else{
        button.innerHTML=button.dataset.jarvisOriginalHtml;
        const original=button.dataset.jarvisOriginalLabel;
        if(original!==undefined&&button.getAttribute('aria-label')===button.dataset.jarvisCosmosLabel){
          if(original)button.setAttribute('aria-label',original);else button.removeAttribute('aria-label');
        }
        delete button.dataset.jarvisOriginalLabel;delete button.dataset.jarvisCosmosLabel;
      }
    }
  }

  function ensureCosmosCanvas(){
    let canvas=document.getElementById('cosmosFace');
    if(canvas)return canvas;
    canvas=document.createElement('canvas');
    canvas.id='cosmosFace';
    canvas.setAttribute('aria-hidden','true');
    const root=document.getElementById('app');
    if(root)root.insertBefore(canvas,root.firstChild);
    return canvas;
  }

  function pointOnPolyline(points,progress){
    if(points.length<2)return points[0]||[0,0];
    let total=0;
    const lengths=[];
    for(let i=1;i<points.length;i++){
      const dx=points[i][0]-points[i-1][0],dy=points[i][1]-points[i-1][1];
      const len=Math.hypot(dx,dy);lengths.push(len);total+=len;
    }
    let remain=clamp(progress,0,1)*total;
    for(let i=0;i<lengths.length;i++){
      if(remain<=lengths[i]){
        const t=lengths[i]?remain/lengths[i]:0;
        return [lerp(points[i][0],points[i+1][0],t),lerp(points[i][1],points[i+1][1],t)];
      }
      remain-=lengths[i];
    }
    return points[points.length-1];
  }

  function stopMediaStream(stream){
    if(!stream)return;
    try{stream.getTracks().forEach(track=>{try{track.stop()}catch(_error){}})}catch(_error){}
  }

  function closeAudioContext(context){
    if(!context)return;
    try{const closed=context.close();if(closed&&typeof closed.catch==='function')closed.catch(()=>{})}catch(_error){}
  }

  class CosmosRenderer{
    constructor(){
      this.canvas=null;this.ctx=null;this.raf=0;this.last=0;this.rotation=0;
      this.state='idle';this.online=false;this.micStatus='idle';this.micLevel=0;
      this.micStream=null;this.audioContext=null;this.analyser=null;this.micData=null;this.micGeneration=0;this.mounted=false;
      this.circuits=[];this.resizeBound=()=>this.resize();this.frameBound=t=>this.frame(t);
      this.current={speed:.10,pulseHz:.24,pulseAmp:.07,glow:.56,listening:0,talking:0,circuit:0};
      this.color=[...STATE_COLORS.idle];this.snapshot={state:'idle',online:false};
      this.reduced=window.matchMedia&&window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    }
    mount(){
      this.canvas=ensureCosmosCanvas();
      if(!this.canvas)return;
      this.mounted=true;
      this.ctx=this.canvas.getContext('2d');
      window.addEventListener('resize',this.resizeBound);
      this.resize();this.last=performance.now();
      if(!this.raf)this.raf=requestAnimationFrame(this.frameBound);
      this.setSnapshot(this.snapshot);
    }
    unmount(){
      this.mounted=false;
      if(this.raf)cancelAnimationFrame(this.raf);
      this.raf=0;
      window.removeEventListener('resize',this.resizeBound);
      this.stopMic();
      if(this.ctx&&this.canvas)this.ctx.clearRect(0,0,this.canvas.width,this.canvas.height);
      this.canvas=null;this.ctx=null;
    }
    setSnapshot(snapshot){
      const state=VALID_STATES.has(snapshot&&snapshot.state)?snapshot.state:'idle';
      this.snapshot={state,online:!!(snapshot&&snapshot.online)};
      this.state=state;this.online=this.snapshot.online;
      const c=STATE_COLORS[state]||STATE_COLORS.idle;
      document.documentElement.style.setProperty('--cosmos-accent',`rgb(${c.join(',')})`);
      if(state==='listening'&&this.online)this.ensureMic();
      else if(this.micStream||this.audioContext||this.micStatus==='requesting'||this.micStatus==='active')this.stopMic();
      if(!this.online&&this.micStream)this.stopMic();
    }
    async ensureMic(){
      if(this.micStatus==='active'||this.micStatus==='requesting')return;
      if(!this.mounted||this.state!=='listening'||!this.online||document.documentElement.dataset.jarvisTheme!=='cosmos')return;
      if(!navigator.mediaDevices||typeof navigator.mediaDevices.getUserMedia!=='function'){
        this.micStatus='unavailable';return;
      }
      const generation=++this.micGeneration;let stream=null,context=null;
      this.micStatus='requesting';
      try{
        stream=await navigator.mediaDevices.getUserMedia({
          audio:{echoCancellation:false,noiseSuppression:false,autoGainControl:false},video:false
        });
        if(generation!==this.micGeneration||!this.mounted||this.state!=='listening'||!this.online||document.documentElement.dataset.jarvisTheme!=='cosmos'){
          stopMediaStream(stream);if(generation===this.micGeneration)this.micStatus='idle';return;
        }
        const AudioCtx=window.AudioContext||window.webkitAudioContext;
        if(!AudioCtx){
          stopMediaStream(stream);this.micStatus='unavailable';return;
        }
        context=new AudioCtx();
        const source=context.createMediaStreamSource(stream);
        const analyser=context.createAnalyser();
        analyser.fftSize=512;analyser.smoothingTimeConstant=.2;
        source.connect(analyser);
        if(generation!==this.micGeneration||!this.mounted||this.state!=='listening'||!this.online||document.documentElement.dataset.jarvisTheme!=='cosmos'){
          stopMediaStream(stream);closeAudioContext(context);if(generation===this.micGeneration)this.micStatus='idle';return;
        }
        this.micStream=stream;this.audioContext=context;this.analyser=analyser;
        this.micData=new Uint8Array(analyser.fftSize);this.micStatus='active';
      }catch(_error){
        if(stream&&this.micStream!==stream)stopMediaStream(stream);
        if(context&&this.audioContext!==context)closeAudioContext(context);
        if(generation===this.micGeneration&&this.mounted&&this.state==='listening'&&this.online)this.micStatus='denied';
      }
    }
    stopMic(){
      ++this.micGeneration;
      const stream=this.micStream,context=this.audioContext;
      this.micStream=null;this.audioContext=null;this.analyser=null;this.micData=null;this.micLevel=0;
      stopMediaStream(stream);closeAudioContext(context);
      if(this.micStatus==='active'||this.micStatus==='requesting')this.micStatus='idle';
    }
    resize(){
      if(!this.canvas||!this.ctx)return;
      const dpr=Math.min(window.devicePixelRatio||1,2);
      const w=Math.max(1,window.innerWidth),h=Math.max(1,window.innerHeight);
      this.canvas.width=Math.round(w*dpr);this.canvas.height=Math.round(h*dpr);
      this.canvas.style.width=w+'px';this.canvas.style.height=h+'px';
      this.ctx.setTransform(dpr,0,0,dpr,0,0);
      this.buildCircuits(w,h);
    }
    radius(w,h){return clamp(Math.min(w,h)*.165,92,178)}
    buildCircuits(w,h){
      const cx=w/2,cy=h/2,r=this.radius(w,h);
      this.circuits=[];
      const count=26;
      for(let i=0;i<count;i++){
        const a=TAU*i/count+Math.sin(i*2.17)*.045;
        const radial=[Math.cos(a),Math.sin(a)],tangent=[-radial[1],radial[0]];
        const side=i%2?1:-1;
        const p0=[cx+radial[0]*r*1.04,cy+radial[1]*r*1.04];
        const p1=[cx+radial[0]*r*(1.20+(i%4)*.035),cy+radial[1]*r*(1.20+(i%4)*.035)];
        const turn=r*(.12+(i%5)*.025)*side;
        const p2=[p1[0]+tangent[0]*turn,p1[1]+tangent[1]*turn];
        const reach=r*(.18+(i%6)*.035);
        const p3=[p2[0]+radial[0]*reach,p2[1]+radial[1]*reach];
        const finish=turn*(.38+((i*7)%5)*.08);
        const p4=[p3[0]+tangent[0]*finish,p3[1]+tangent[1]*finish];
        this.circuits.push({points:[p0,p1,p2,p3,p4],phase:(i*.173)%1,node:i%3===0});
      }
    }
    micWave(){
      if(!this.analyser||!this.micData)return null;
      this.analyser.getByteTimeDomainData(this.micData);
      let sum=0;
      for(const value of this.micData){const n=(value-128)/128;sum+=n*n}
      const rms=Math.sqrt(sum/this.micData.length);
      this.micLevel=lerp(this.micLevel,clamp(rms*3.2,0,1),.28);
      return this.micData;
    }
    targets(){
      if(!this.online)return {speed:.035,pulseHz:.14,pulseAmp:.025,glow:.18,listening:0,talking:0,circuit:0};
      if(this.state==='listening')return {speed:.22,pulseHz:.65,pulseAmp:.08,glow:.82,listening:1,talking:0,circuit:0};
      if(this.state==='speaking')return {speed:.32,pulseHz:1.05,pulseAmp:.16,glow:1.0,listening:0,talking:1,circuit:0};
      if(this.state==='thinking')return {speed:1.05,pulseHz:1.85,pulseAmp:.24,glow:1.28,listening:0,talking:0,circuit:1};
      return {speed:.10,pulseHz:.24,pulseAmp:.07,glow:.58,listening:0,talking:0,circuit:0};
    }
    frame(now){
      if(!this.ctx||!this.canvas)return;
      const dt=Math.min(.05,Math.max(.001,(now-this.last)/1000));this.last=now;
      const target=this.targets(),ease=1-Math.exp(-dt*5.5);
      for(const key of Object.keys(this.current))this.current[key]=lerp(this.current[key],target[key],ease);
      const targetColor=this.online?(STATE_COLORS[this.state]||STATE_COLORS.idle):OFF_COLOR;
      for(let i=0;i<3;i++)this.color[i]=lerp(this.color[i],targetColor[i],ease);
      this.rotation+=this.current.speed*dt*(this.reduced?.22:1);
      this.draw(now/1000);
      this.raf=requestAnimationFrame(this.frameBound);
    }
    draw(t){
      const ctx=this.ctx,w=this.canvas.clientWidth,h=this.canvas.clientHeight;
      if(!w||!h)return;
      const cx=w/2,cy=h/2,r=this.radius(w,h),master=this.online?1:.45;
      const pulse=(1+Math.sin(t*TAU*this.current.pulseHz-Math.PI/2))/2;
      const coreScale=1+(pulse-.5)*2*this.current.pulseAmp;
      ctx.clearRect(0,0,w,h);

      const halo=ctx.createRadialGradient(cx,cy,0,cx,cy,r*2.4);
      halo.addColorStop(0,rgba(this.color,.10*this.current.glow*master));
      halo.addColorStop(.38,rgba(this.color,.035*this.current.glow*master));
      halo.addColorStop(1,'rgba(0,0,0,0)');
      ctx.fillStyle=halo;ctx.fillRect(0,0,w,h);

      if(this.current.circuit>.01)this.drawCircuits(ctx,t,this.current.circuit*master);

      ctx.save();ctx.translate(cx,cy);ctx.rotate(this.rotation);
      ctx.strokeStyle=rgba(this.color,.11*master);ctx.lineWidth=1;
      ctx.beginPath();ctx.arc(0,0,r*1.18,0,TAU);ctx.stroke();
      for(let i=0;i<12;i++){
        const start=i*TAU/12+.06;
        const span=(i%3===0?.24:.13)+(this.current.circuit*.07);
        ctx.beginPath();ctx.lineWidth=i%3===0?1.6:1;
        ctx.strokeStyle=rgba(this.color,(i%3===0?.48:.23)*master);
        ctx.arc(0,0,r*(1+(i%2)*.07),start,start+span);ctx.stroke();
      }
      const ticks=this.state==='thinking'?64:40;
      for(let i=0;i<ticks;i++){
        const a=i*TAU/ticks,major=i%8===0;
        const inner=r*(1.105+(major?0:.008)),outer=inner+r*(major?.06:.026);
        ctx.beginPath();ctx.strokeStyle=rgba(this.color,(major?.45:.14)*master);ctx.lineWidth=major?1.3:.8;
        ctx.moveTo(Math.cos(a)*inner,Math.sin(a)*inner);ctx.lineTo(Math.cos(a)*outer,Math.sin(a)*outer);ctx.stroke();
      }
      ctx.restore();

      if(this.current.talking>.01)this.drawTalkingWave(ctx,cx,cy,r,t,this.current.talking*master);

      ctx.save();ctx.translate(cx,cy);
      const coreR=r*.46*coreScale;
      const coreGlow=ctx.createRadialGradient(0,0,0,0,0,coreR*1.65);
      coreGlow.addColorStop(0,rgba(this.color,(.90+.08*pulse)*master));
      coreGlow.addColorStop(.22,rgba(this.color,.46*this.current.glow*master));
      coreGlow.addColorStop(.58,rgba(this.color,.12*this.current.glow*master));
      coreGlow.addColorStop(1,'rgba(0,0,0,0)');
      ctx.fillStyle=coreGlow;ctx.beginPath();ctx.arc(0,0,coreR*1.65,0,TAU);ctx.fill();
      const disc=ctx.createRadialGradient(-coreR*.18,-coreR*.20,coreR*.04,0,0,coreR);
      disc.addColorStop(0,rgba([255,255,255],.78*master));
      disc.addColorStop(.15,rgba(this.color,.92*master));
      disc.addColorStop(.62,rgba(this.color,.20*master));
      disc.addColorStop(1,rgba(this.color,.025*master));
      ctx.fillStyle=disc;ctx.beginPath();ctx.arc(0,0,coreR,0,TAU);ctx.fill();
      ctx.strokeStyle=rgba(this.color,.56*master);ctx.lineWidth=1.2;ctx.beginPath();ctx.arc(0,0,coreR*1.08,0,TAU);ctx.stroke();
      ctx.strokeStyle=rgba(this.color,.16*master);ctx.beginPath();ctx.arc(0,0,r*.72,0,TAU);ctx.stroke();
      ctx.restore();

      if(this.current.listening>.01)this.drawListeningWave(ctx,cx,cy,r,this.current.listening*master);
      if(this.current.circuit>.01)this.drawThinkingParticles(ctx,cx,cy,r,t,this.current.circuit*master);

      if(this.state==='listening'&&this.online&&this.micStatus!=='active'){
        const text=this.micStatus==='requesting'?'MIC VISUEL - AUTORISATION...':
          this.micStatus==='denied'?'MIC VISUEL REFUSE':
          this.micStatus==='unavailable'?'MIC VISUEL INDISPONIBLE':'MIC VISUEL...';
        ctx.save();ctx.font='10px ui-monospace, SFMono-Regular, Consolas, monospace';
        ctx.textAlign='center';ctx.fillStyle=rgba(STATE_COLORS.listening,.48);
        ctx.fillText(text,cx,cy+r*1.62);ctx.restore();
      }
    }
    drawListeningWave(ctx,cx,cy,r,alpha){
      const data=this.micWave();
      const coreR=r*.43;
      ctx.save();ctx.beginPath();ctx.arc(cx,cy,coreR*.92,0,TAU);ctx.clip();
      ctx.beginPath();
      const count=128;
      for(let i=0;i<count;i++){
        const u=i/(count-1),x=(u*2-1)*coreR*.78;
        const envelope=Math.sqrt(Math.max(0,1-Math.pow(x/(coreR*.82),2)));
        const sample=data?((data[Math.floor(u*(data.length-1))]-128)/128):0;
        const y=sample*coreR*.82*envelope;
        if(i===0)ctx.moveTo(cx+x,cy+y);else ctx.lineTo(cx+x,cy+y);
      }
      ctx.strokeStyle=rgba(STATE_COLORS.listening,.92*alpha);ctx.lineWidth=2.2;
      ctx.shadowColor=rgba(STATE_COLORS.listening,.9);ctx.shadowBlur=12+this.micLevel*18;ctx.stroke();
      ctx.shadowBlur=0;
      ctx.strokeStyle=rgba(STATE_COLORS.listening,.14*alpha);ctx.lineWidth=7;ctx.stroke();
      ctx.restore();
    }
    drawTalkingWave(ctx,cx,cy,r,t,alpha){
      const blue=[72,181,255],points=220;
      ctx.save();ctx.beginPath();
      for(let i=0;i<=points;i++){
        const a=i/points*TAU;
        const wave=.56*Math.sin(a*14-t*8.4)+.27*Math.sin(a*23+t*5.1)+.17*Math.sin(a*7-t*3.0);
        const breath=.72+.28*Math.sin(t*5.6+a*2.0);
        const rr=r*(1.12+wave*breath*.044*alpha);
        const x=cx+Math.cos(a)*rr,y=cy+Math.sin(a)*rr;
        if(i===0)ctx.moveTo(x,y);else ctx.lineTo(x,y);
      }
      ctx.closePath();ctx.strokeStyle=rgba(blue,.82*alpha);ctx.lineWidth=1.8;
      ctx.shadowColor=rgba(blue,.9);ctx.shadowBlur=14;ctx.stroke();
      ctx.shadowBlur=0;ctx.strokeStyle=rgba(blue,.16*alpha);ctx.lineWidth=7;ctx.stroke();ctx.restore();
    }
    drawCircuits(ctx,t,alpha){
      ctx.save();ctx.globalCompositeOperation='lighter';
      const color=STATE_COLORS.thinking;
      for(let i=0;i<this.circuits.length;i++){
        const path=this.circuits[i],points=path.points;
        ctx.beginPath();ctx.moveTo(points[0][0],points[0][1]);
        for(let j=1;j<points.length;j++)ctx.lineTo(points[j][0],points[j][1]);
        ctx.strokeStyle=rgba(color,(.055+(i%4)*.012)*alpha);ctx.lineWidth=i%5===0?1.4:.9;ctx.stroke();
        for(let j=1;j<points.length;j++){
          const p=points[j];ctx.fillStyle=rgba(color,(j===points.length-1?.24:.10)*alpha);
          ctx.beginPath();ctx.arc(p[0],p[1],j===points.length-1?1.7:1.1,0,TAU);ctx.fill();
        }
        const speed=.18+(i%5)*.025;
        const p=pointOnPolyline(points,(t*speed+path.phase)%1);
        const g=ctx.createRadialGradient(p[0],p[1],0,p[0],p[1],8);
        g.addColorStop(0,rgba([230,194,255],.92*alpha));g.addColorStop(.35,rgba(color,.55*alpha));g.addColorStop(1,'rgba(0,0,0,0)');
        ctx.fillStyle=g;ctx.beginPath();ctx.arc(p[0],p[1],8,0,TAU);ctx.fill();
      }
      ctx.restore();
    }
    drawThinkingParticles(ctx,cx,cy,r,t,alpha){
      ctx.save();ctx.globalCompositeOperation='lighter';
      const color=STATE_COLORS.thinking;
      for(let i=0;i<22;i++){
        const a=t*(.7+(i%4)*.14)*(i%2?1:-1)+i*2.399;
        const rr=r*(.74+(i%5)*.085);
        const x=cx+Math.cos(a)*rr,y=cy+Math.sin(a)*rr;
        ctx.fillStyle=rgba(color,(.18+(i%3)*.08)*alpha);
        ctx.beginPath();ctx.arc(x,y,1+(i%4)*.35,0,TAU);ctx.fill();
      }
      ctx.restore();
    }
  }

  const cosmosRenderer=new CosmosRenderer();
  let snapshot={state:'idle',online:false};

  const context={
    root:()=>document.getElementById('app'),
    features:Object.freeze([
      {id:'agents',label:'Agents'},
      {id:'settings',label:'Settings'},
      {id:'trace',label:'Trace'},
      {id:'errors',label:'Errors'},
    ]),
  };

  const apiObject={
    version:1,
    registry:new Map(),
    activeId:null,
    snapshot,
    register(theme){
      if(!theme||typeof theme.id!=='string'||!theme.id.trim()||typeof theme.name!=='string')
        throw new TypeError('Invalid Jarvis theme');
      this.registry.set(theme.id,theme);return theme;
    },
    list(){return [...this.registry.values()].map(theme=>({
      id:theme.id,name:theme.name,status:theme.status||'stable',description:theme.description||'',preview:theme.preview||theme.id
    }))},
    current(){return this.activeId},
    setState(next){
      const state=VALID_STATES.has(next&&next.state)?next.state:'idle';
      snapshot={state,online:!!(next&&next.online)};this.snapshot=snapshot;
      const active=this.registry.get(this.activeId);
      if(active&&typeof active.setState==='function')active.setState(snapshot,context);
    },
    activate(id,{persist=true}={}){
      const next=this.registry.get(id);
      if(!next)throw new Error(`Unknown Jarvis theme: ${id}`);
      if(this.activeId===id){
        if(typeof next.setState==='function')next.setState(snapshot,context);
        return id;
      }
      const previous=this.registry.get(this.activeId);
      if(previous&&typeof previous.unmount==='function')previous.unmount(context);
      this.activeId=id;
      document.documentElement.dataset.jarvisTheme=id;
      if(typeof next.mount==='function')next.mount(context);
      if(typeof next.setState==='function')next.setState(snapshot,context);
      if(persist){try{localStorage.setItem(STORAGE_KEY,id)}catch(_error){}}
      document.dispatchEvent(new CustomEvent('jarvis-theme-changed',{detail:{id}}));
      return id;
    },
  };

  apiObject.register({
    id:'circuit-board',name:'Circuit imprimé',status:'experimental',preview:'circuit',
    description:'Interface HUD historique et visualiseur en circuit imprimé.',
    mount(){setCosmosTools(false);document.documentElement.style.removeProperty('--cosmos-accent')},
    unmount(){},
    setState(){},
  });
  apiObject.register({
    id:'cosmos',name:'Cosmos',status:'experimental',preview:'cosmos',
    description:'Interface épurée et incarnation réactive aux états de Maestro.',
    mount(){setCosmosTools(true);cosmosRenderer.mount();orbActivity.sync()},
    unmount(){orbActivity.stop();cosmosRenderer.unmount();setCosmosTools(false)},
    setState(next){cosmosRenderer.setSnapshot(next)},
  });

  window.JarvisThemeAPI=apiObject;
  /* Lecture rapide de l'activité de la boule (tests navigateur, diagnostic) : `state()` dit si elle tourne. */
  window.JarvisOrbActivity=Object.freeze({state:()=>orbActivity.state(),fresh:()=>orbActivity.fresh()});

  function appearanceHtml(){
    const active=apiObject.current();
    const cards=apiObject.list().map(theme=>`
      <label class="choice theme-choice ${theme.id===active?'selected':''}">
        <input type="radio" name="jarvisTheme" value="${esc(theme.id)}" ${theme.id===active?'checked':''}>
        <div>
          <div class="theme-meta"><strong>${esc(theme.name)}</strong>${theme.status==='experimental'?'<span class="tag warn">TEST</span>':''}</div>
          <div class="hint" style="margin-top:5px">${esc(theme.description)}</div>
          <div class="theme-preview ${theme.preview==='circuit'?'circuit':'cosmos'}" aria-hidden="true"></div>
        </div>
      </label>`).join('');
    return `<section>
      <h3>Apparence de Maestro</h3>
      <div class="hint" style="margin-bottom:14px">Le thème change le renderer et la présentation des outils, jamais leur comportement. Le choix s'applique immédiatement.</div>
      <div class="choices">${cards}</div>
      <div class="notice info"><strong>Cosmos</strong> lit uniquement l'état sémantique de Voice. En mode Listening, sa waveform centrale utilise le microphone du navigateur pour suivre le volume réel ; si l'autorisation est refusée, elle reste plate au lieu de simuler une voix.</div>
    </section>`;
  }

  /* Le choix s'applique tout de suite (`activate`, clé `localStorage` inchangée) et la carte choisie est marquée en
     place : redessiner la section arracherait le focus du bouton radio qu'on vient de cocher. */
  function bindAppearance(host){
    host.querySelectorAll('input[name=jarvisTheme]').forEach(input=>input.addEventListener('change',()=>{
      if(!input.checked)return;
      apiObject.activate(input.value);
      host.querySelectorAll('input[name=jarvisTheme]').forEach(other=>{
        const card=other.closest('.theme-choice');if(card)card.classList.toggle('selected',other===input)});
    }));
  }

  /* `voice_audio` (Personnalisation, hub des Réglages du 2026-10-23 ; avant : Interface) › Thème & scène visuelle : section
     enregistrée au registre des Réglages. Le thème est rendu ici ; les réglages
     d'affichage de la scène (`control_center_scene_page.js`, `window.JarvisSceneViewSettings`) s'ajoutent à la suite
     et sont détruits avec la section. */
  const THEME_SCENE_SECTION={id:'theme_scene',category:'voice_audio',order:5,save:'self',
    label:'Thème & scène visuelle',
    description:'Le thème et l’affichage de la scène s’appliquent immédiatement, dans ce navigateur seulement.',
    mount(host){
      host.innerHTML=appearanceHtml()+'<div data-scene-view-slot></div>';
      bindAppearance(host);
      const view=window.JarvisSceneViewSettings;
      if(view&&typeof view.mount==='function')view.mount(host.querySelector('[data-scene-view-slot]'));
    },
    destroy(){
      const view=window.JarvisSceneViewSettings;
      if(view&&typeof view.destroy==='function')view.destroy();
    },
  };
  function installSettingsSection(){
    if(typeof registerSettingsSection!=='function'){console.error('appearance_settings_shell_missing');return}
    registerSettingsSection(THEME_SCENE_SECTION);
  }

  /* `/api/status` (sondé chaque seconde) porte l'état de la boule tant que la lecture rapide ci-dessous n'est pas
     fraîche : sans elle (autre thème, page masquée, route en échec), rien ne change pour la page. */
  function bridgeStatusApi(){
    const baseApi=api;
    api=async function(path,opts){
      const value=await baseApi(path,opts);
      if(typeof path==='string'&&path.split('?')[0]==='/api/status'&&value&&typeof value==='object'&&!orbActivity.fresh()){
        apiObject.setState({state:value.voice_state||'idle',online:value.voice_online===true});
      }
      return value;
    };
    baseApi('/api/status').then(value=>{
      if(!orbActivity.fresh())apiObject.setState({state:value.voice_state||'idle',online:value.voice_online===true});
    }).catch(()=>{if(!orbActivity.fresh())apiObject.setState({state:'idle',online:false})});
  }

  /* ---- maestro activity follower (docs/symphonia-assistant-mode.md § 8 bis) ----------------------------------------
     « Exactement la même activité que dans sa fenêtre » (l'Humain, 2026-11-29) : la boule de l'accueil de Symphonia
     (Desktop) lit `GET /api/maestro/activity` toutes les 200 ms ; la boule de CETTE fenêtre la lit au même rythme,
     tant que le thème Cosmos est actif ET la page visible — les deux changent dans la même fenêtre d'environ 200 ms,
     depuis la même source (`read_voice_signal`, que `/api/status` utilise aussi). Une lecture à la fois, la suivante
     200 ms après le DÉBUT de la précédente ; ordonnées par (`epoch`, `seq`) ; une lecture de moins d'une seconde
     porte la boule, `/api/status` (1 s, inchangé pour tout le reste) la reprend sinon. Le circuit imprimé n'en lit
     rien. Un échec n'éteint rien — la boule reste juste par `/api/status` — : il est dit une fois par série sur la
     console (avertissement), le retour aussi ; une route absente (404 : un serveur qui ne la sert pas) arrête la
     lecture rapide jusqu'au prochain montage ou retour de la page. */
  const orbActivity=(function(){
    const ROUTE='/api/maestro/activity',EVERY_MS=200,FRESH_MS=1000,DEADLINE_MS=1000;
    const now=()=>(typeof performance!=='undefined'&&performance.now)?performance.now():Date.now();
    const st={timer:0,busy:false,running:false,epoch:null,seq:-1,at:-Infinity,failing:false,generation:0,visibilityBound:false};
    function wanted(){
      return apiObject.current()===THEME_ID&&(typeof document==='undefined'||document.visibilityState!=='hidden');
    }
    function stop(){
      st.running=false;st.generation+=1;st.at=-Infinity;
      if(st.timer)clearTimeout(st.timer);st.timer=0;st.busy=false;
    }
    function sync(){
      if(!st.visibilityBound&&typeof document!=='undefined'&&document.addEventListener){
        st.visibilityBound=true;document.addEventListener('visibilitychange',()=>sync());
      }
      if(!wanted()){if(st.running)stop();return}
      if(st.running)return;
      st.running=true;st.generation+=1;read(st.generation);
    }
    async function read(generation){
      if(!st.running||generation!==st.generation||st.busy)return;
      st.busy=true;const started=now();
      const abort=typeof AbortController==='function'?new AbortController():null;
      const deadline=setTimeout(()=>{if(abort)abort.abort()},DEADLINE_MS);
      try{
        const response=await fetch(ROUTE,{cache:'no-store',headers:{accept:'application/json'},signal:abort?abort.signal:undefined});
        if(response.status===404){
          if(generation===st.generation){console.warn('[cosmos] orb_activity_route_absent',ROUTE);stop()}
          return;
        }
        if(!response.ok)throw new Error(`HTTP ${response.status}`);
        const value=await response.json();
        if(generation!==st.generation)return;
        if(!value||value.schema!=='maestro.activity'||value.schema_version!==1||typeof value.online!=='boolean'||!VALID_STATES.has(value.state))
          throw new Error('maestro.activity: unexpected envelope');
        if(value.epoch===st.epoch&&value.seq<st.seq)return;
        st.epoch=value.epoch;st.seq=value.seq;st.at=now();
        if(st.failing){st.failing=false;console.info('[cosmos] orb_activity_recovered')}
        const shown=apiObject.snapshot;
        if(!shown||shown.state!==value.state||shown.online!==value.online)apiObject.setState({state:value.state,online:value.online});
      }catch(error){
        if(generation===st.generation&&!st.failing){st.failing=true;console.warn('[cosmos] orb_activity_read_failed',String(error&&error.message||error))}
      }finally{
        clearTimeout(deadline);
        if(generation===st.generation){
          st.busy=false;
          if(st.running)st.timer=setTimeout(()=>read(generation),Math.max(0,EVERY_MS-(now()-started)));
        }
      }
    }
    return {sync,stop,fresh:()=>st.running&&now()-st.at<FRESH_MS,state:()=>({running:st.running,epoch:st.epoch,seq:st.seq,failing:st.failing}),
      EVERY_MS,FRESH_MS,ROUTE};
  })();
  /* ---- end of the maestro activity follower ---- */

  /* ---- maestro captions (docs/symphonia-assistant-mode.md § 8 ter) ------------------------------------------------
     Sous-titres de Maestro (l'Humain, 2026-12-11 : « juste Maestro », dans sa fenêtre) : ce que Maestro prononce, lu
     sur `GET /api/maestro/caption`, que Voice écrit au rythme de la lecture. Tous thèmes. Seule la phrase en cours
     s'affiche, en entier (une phrase très longue passe par tranches de mots, comme un sous-titre de film) ; le texte
     reste 2,5 s après la fin de la parole puis s'efface. Lecture toutes les 200 ms tant que Maestro parle ou qu'un
     sous-titre est affiché, toutes les 600 ms sinon, jamais page masquée ; une lecture à la fois. Un échec est dit une
     fois par série sur la console, le retour aussi ; une route absente (404) arrête la lecture jusqu'au rechargement. */
  const maestroCaptions=(function(){
    const ROUTE='/api/maestro/caption',FAST_MS=200,SLOW_MS=600,HOLD_MS=2500,DEADLINE_MS=1000,CHUNK_CHARS=130;
    const now=()=>(typeof performance!=='undefined'&&performance.now)?performance.now():Date.now();
    const st={timer:0,busy:false,running:false,stopped:false,failing:false,generation:0,visibilityBound:false,
      id:null,expiredId:null,text:'',shown:'',changedAt:-Infinity,speaking:false,node:null};
    /* La phrase en cours : la dernière phrase non vide ; au-delà de CHUNK_CHARS, la dernière tranche de mots. */
    function captionWindow(text){
      const clean=String(text||'').replace(/\s+/g,' ').trim();
      if(!clean)return '';
      const sentences=clean.split(/(?<=[.!?…])\s+/).filter(Boolean);
      const last=sentences[sentences.length-1]||'';
      if(last.length<=CHUNK_CHARS)return last;
      const chunks=[];let line='';
      for(const word of last.split(' ')){
        if(line&&line.length+1+word.length>CHUNK_CHARS){chunks.push(line);line=word}else line=line?`${line} ${word}`:word;
      }
      if(line)chunks.push(line);
      return chunks[chunks.length-1]||'';
    }
    function node(){
      if(st.node&&st.node.isConnected)return st.node;
      if(typeof document==='undefined')return null;
      const host=document.getElementById('app')||document.body;
      if(!host)return null;
      if(!document.getElementById('maestroCaptionStyle')){
        const style=document.createElement('style');style.id='maestroCaptionStyle';
        style.textContent=`
.maestro-caption{position:absolute;z-index:31;left:50%;bottom:max(132px,16vh);transform:translate(-50%,6px);
  width:max-content;max-width:min(720px,calc(100vw - 32px));box-sizing:border-box;padding:10px 18px;border-radius:14px;
  background:rgba(3,8,12,.66);backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px);
  color:#f2fbff;font-family:system-ui,-apple-system,'Segoe UI',Roboto,'Helvetica Neue',Arial,sans-serif;
  font-size:clamp(17px,2.2vw,24px);font-weight:500;letter-spacing:0;line-height:1.4;text-align:center;
  text-wrap:balance;overflow-wrap:anywhere;text-shadow:0 1px 2px rgba(0,0,0,.6);
  opacity:0;pointer-events:none;transition:opacity .2s ease,transform .2s ease}
.maestro-caption.on{opacity:1;transform:translate(-50%,0)}
@media (prefers-reduced-motion:reduce){.maestro-caption{transition:none;transform:translate(-50%,0)}}`;
        document.head.appendChild(style);
      }
      const el=document.createElement('div');
      el.id='maestroCaption';el.className='maestro-caption';el.setAttribute('role','status');
      el.setAttribute('aria-live','off');el.setAttribute('aria-label','Sous-titres de Maestro');el.lang='fr';
      host.appendChild(el);st.node=el;return el;
    }
    /* Un sous-titre s'affiche tant que Maestro parle, puis HOLD_MS après sa dernière parole ou son dernier mot ;
       une fois effacé, il ne revient plus (`expiredId`) : la parole suivante attend son propre texte. */
    function render(){
      const holding=now()-st.changedAt<HOLD_MS;
      if(st.text&&!st.speaking&&!holding)st.expiredId=st.id;
      const visible=!!st.text&&st.id!==st.expiredId&&(st.speaking||holding);
      const line=visible?captionWindow(st.text):'';
      const el=node();if(!el)return;
      if(line&&line!==el.textContent)el.textContent=line; /* gardé en s'effaçant : le fondu montre encore la phrase */
      if(line)place(el);
      el.classList.toggle('on',!!line);
      st.shown=line;
    }
    /* Au-dessus des cartes du bas qui croisent son axe (Board, statut de la scène, centre d'état) : elles se
       recentrent en fenêtre étroite et passeraient sur la phrase. Ailleurs, la hauteur du style (`bottom`). */
    const BELOW=['#boardsHud','#statusCentre','.sc-status'];
    function place(el){
      if(typeof window==='undefined'||!window.innerHeight||typeof document.querySelectorAll!=='function')return;
      const height=window.innerHeight,width=window.innerWidth,half=Math.min(720,width-32)/2;
      let floor=height;
      for(const selector of BELOW)for(const card of document.querySelectorAll(selector)){
        const r=card.getBoundingClientRect();
        if(!r.width||!r.height||r.top<height*0.5||r.right<width/2-half||r.left>width/2+half)continue;
        if(getComputedStyle(card).visibility==='hidden')continue;
        floor=Math.min(floor,r.top);
      }
      el.style.bottom=floor<height?`${Math.max(Math.round(height-floor+12),132)}px`:'';
    }
    function apply(value){
      const speaking=value.online&&value.state==='speaking';
      const text=value.online?value.text:'';
      const id=value.id||null;
      if(!text){
        /* Voice l'a effacé (barge-in, fin de séance) : il disparaît tout de suite. */
        if(st.text){st.text='';st.id=null;st.changedAt=-Infinity}
      }else if(text!==st.text||id!==st.id){
        st.text=text;st.id=id;st.changedAt=now()-Math.max(0,Number(value.age_ms)||0);
      }
      if(st.speaking&&!speaking)st.changedAt=now();
      st.speaking=speaking;
      render();
    }
    function wanted(){return !st.stopped&&(typeof document==='undefined'||document.visibilityState!=='hidden')}
    function stop(){st.running=false;st.generation+=1;if(st.timer)clearTimeout(st.timer);st.timer=0;st.busy=false}
    function sync(){
      if(!st.visibilityBound&&typeof document!=='undefined'&&document.addEventListener){
        st.visibilityBound=true;document.addEventListener('visibilitychange',()=>sync());
      }
      if(!wanted()){if(st.running)stop();return}
      if(st.running)return;
      st.running=true;st.generation+=1;read(st.generation);
    }
    async function read(generation){
      if(!st.running||generation!==st.generation||st.busy)return;
      st.busy=true;const started=now();
      const abort=typeof AbortController==='function'?new AbortController():null;
      const deadline=setTimeout(()=>{if(abort)abort.abort()},DEADLINE_MS);
      try{
        const response=await fetch(ROUTE,{cache:'no-store',headers:{accept:'application/json'},signal:abort?abort.signal:undefined});
        if(response.status===404){
          if(generation===st.generation){console.warn('[maestro] caption_route_absent',ROUTE);st.stopped=true;stop()}
          return;
        }
        if(!response.ok)throw new Error(`HTTP ${response.status}`);
        const value=await response.json();
        if(generation!==st.generation)return;
        if(!value||value.schema!=='maestro.caption'||value.schema_version!==1||typeof value.online!=='boolean'||typeof value.text!=='string')
          throw new Error('maestro.caption: unexpected envelope');
        if(st.failing){st.failing=false;console.info('[maestro] caption_recovered')}
        apply(value);
      }catch(error){
        if(generation===st.generation&&!st.failing){st.failing=true;console.warn('[maestro] caption_read_failed',String(error&&error.message||error))}
        if(generation===st.generation&&st.text){st.speaking=false;render()}
      }finally{
        clearTimeout(deadline);
        if(generation===st.generation){
          st.busy=false;
          const every=(st.speaking||st.shown)?FAST_MS:SLOW_MS;
          if(st.running)st.timer=setTimeout(()=>read(generation),Math.max(0,every-(now()-started)));
        }
      }
    }
    return {sync,stop,captionWindow,shown:()=>st.shown,state:()=>({running:st.running,failing:st.failing,speaking:st.speaking,id:st.id}),
      ROUTE,FAST_MS,SLOW_MS,HOLD_MS,CHUNK_CHARS};
  })();
  window.MaestroCaptions=Object.freeze({shown:()=>maestroCaptions.shown(),state:()=>maestroCaptions.state()});
  /* ---- end of the maestro captions ---- */

  setTimeout(()=>{
    ensureStyle();
    installSettingsSection();
    bridgeStatusApi();
    maestroCaptions.sync();
    let initial='circuit-board';
    /* « Omega » s'appelle « Cosmos » depuis le 2026-09-20. Le choix déjà
       enregistré porte encore l'ancien identifiant : sans cette reprise, il
       serait inconnu du registre et l'utilisateur retrouverait silencieusement
       le circuit imprimé à sa prochaine ouverture. On le réécrit une fois, pour
       qu'il ne repasse pas ici au prochain chargement. */
    try{
      let stored=localStorage.getItem(STORAGE_KEY);
      if(stored===LEGACY_THEME_ID){stored=THEME_ID;try{localStorage.setItem(STORAGE_KEY,stored)}catch(_error){}}
      if(apiObject.registry.has(stored))initial=stored;
    }catch(_error){}
    apiObject.activate(initial,{persist:false});
  },0);
})();
