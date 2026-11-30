/* La main pilote Symphonia : cible de session et flux `barehands.remote` v1.

   Contrat C4 de la tâche maestro-hands-welcome-open-pages (Slice 04) ;
   `docs/barehands-contracts.md` § 18. Décision Humain D1 : la caméra reste
   dans la fenêtre de Maestro, Symphonia Desktop reçoit la position et les
   gestes de la main, dessine un curseur-main sur sa fenêtre principale et y
   rejoue clic gauche, clic droit et glisser.

   Ce module tient trois choses, et seulement elles :

   1. **La cible de session** `control_center | symphonia` — jamais un réglage
      stocké : une mémoire de page. Sans lecteur du flux (Desktop absent) la
      main pilote cette page, comme avant. Avec un lecteur, la cible par défaut
      est `symphonia` ; la personne la change dans le contrôle « La main
      pilote : Symphonia / Maestro ». Un parcours ouvert dans Maestro
      (calibration, test) la **suspend** : ces parcours se conduisent dans
      cette page. En cible `symphonia`, la couche DOM de la page est coupée
      (`JarvisBarehands.remote.route(true)`) : aucun `elementFromPoint`, aucune
      capture, aucun événement synthétique ici.
   2. **Les images** : chaque image d'interaction du contrôleur devient une
      image C4 — le point visé normalisé dans [0, 1] du cadre de travail de la
      main (le jeton est en pixels d'une fenêtre qui *est* ce cadre, après
      miroir et marge : diviser par sa taille rend un point indépendant de la
      taille de la fenêtre de Maestro), les contacts, et les événements du
      moteur de pincement. Une règle d'appariement : un `move`, un `up` ou un
      `cancel` ne part que si son `down` est parti — Desktop ne voit jamais un
      relâchement sans appui.
   3. **La publication** : `POST /api/barehands/remote/frames`, par lots, au
      plus 60 images par seconde (fenêtre glissante : au-delà, une image au
      même état se fond dans la précédente, événements gardés), une
      requête à la fois, un appui ou un relâchement part tout de suite. Les
      images de la main ne partent que si un lecteur écoute ; un changement de
      cycle de vie ou de cible part toujours dès que Bare Hands a tourné dans
      cette page, pour que l'image la plus récente du serveur dise l'état
      courant ; une page où il n'a jamais tourné se tait
      (`stateWorthPublishing`).

   Deux blocs, comme le canal de commandes : le **modèle pur** (exécuté par
   node, `tests/unit/test_barehands_remote_js.py`) et le **bloc navigateur**
   (le contrôle, le branchement sur `window.JarvisBarehands`), inséré APRÈS
   `control_center_barehands.js`, dont il lit la surface au chargement. */
(function(root){
  'use strict';

  /* ------------------------------------------------- le vocabulaire (C4)

     Miroir de `jarvis/domain/barehands_remote.py`, parité assertée par
     `tests/unit/test_barehands_remote.py::test_the_vocabulary_is_the_page_vocabulary`. */
  const SCHEMA='barehands.remote',SCHEMA_VERSION=1;
  const FRAMES_ROUTE='/api/barehands/remote/frames';
  const LIFECYCLES=Object.freeze(['off','starting','sleep','active','error']);
  const TARGETS=Object.freeze(['symphonia','control_center']);
  const PHASES=Object.freeze(['down','move','up','cancel']);
  const INTENTS=Object.freeze(['undecided','click','drag']);
  const TARGET=Object.freeze({SYMPHONIA:'symphonia',CONTROL_CENTER:'control_center'});
  const MAX_FRAMES_PER_SECOND=60;
  const MAX_FRAMES_PER_BATCH=60;
  const MAX_EVENTS_PER_FRAME=16;
  const MAX_HANDS=2;
  /* Cadence d'envoi d'un lot quand rien ne presse : 20 requêtes par seconde
     au plus, trois images chacune à 60 Hz. Un appui ou un relâchement n'attend
     pas. */
  const FLUSH_MS=50;
  /* File bornée : une seconde d'images. Au-delà (serveur lent ou arrêté), les
     plus anciennes images sans événement partent les premières. */
  const QUEUE_MAX=60;
  const POST_TIMEOUT_MS=2000;
  const BACKOFF_BASE_MS=250,BACKOFF_MAX_MS=5000;
  /* Quatre décimales : 0,4 px sur un écran de 4 000 px, et une image courte. */
  const unit=value=>Math.round(Math.min(1,Math.max(0,value))*1e4)/1e4;

  /* ------------------------------------------------- la cible

     Pure : qui la lit sait **pourquoi** (`reason`), et l'écran le dit.
     `choice` est le choix de la personne pour cette session (`null` = aucun). */
  function effectiveTarget(input){
    const o=input||{};
    if(o.flow)return Object.freeze({target:TARGET.CONTROL_CENTER,reason:'flow',flow:String(o.flow)});
    if(o.consumer!==true)return Object.freeze({target:TARGET.CONTROL_CENTER,reason:'no_consumer',flow:null});
    if(o.choice===TARGET.CONTROL_CENTER)return Object.freeze({target:TARGET.CONTROL_CENTER,reason:'chosen',flow:null});
    if(o.choice===TARGET.SYMPHONIA)return Object.freeze({target:TARGET.SYMPHONIA,reason:'chosen',flow:null});
    return Object.freeze({target:TARGET.SYMPHONIA,reason:'default',flow:null});
  }

  /* **Une page éteinte se tait.** Deux pages du même Control Center peuvent être
     ouvertes (la fenêtre de Maestro et un onglet de navigateur) : celle où Bare
     Hands n'a jamais tourné n'a rien à dire au flux, et ses images « off » se
     mêleraient à celles de la page dont la main pilote. Une image d'état part
     donc si le cycle de vie n'est pas `off`, ou si la dernière que cette page a
     publiée ne l'était pas (l'extinction se dit une fois). `last` : le cycle de
     vie de la dernière image d'état publiée par cette page, `null` au départ. */
  function stateWorthPublishing(last,lifecycle){
    return lifecycle!=='off'||(last!==null&&last!==undefined&&last!=='off');
  }

  /* Le cycle de vie d'une image, depuis l'instantané de la couture de cycle de
     vie (`starting` y voyage à côté de `lifecycle`, qui le range sous `off`). */
  function frameLifecycle(snapshot){
    const s=snapshot||{};
    if(s.starting===true)return 'starting';
    return LIFECYCLES.includes(s.lifecycle)?s.lifecycle:'off';
  }

  /* ------------------------------------------------- les images

     `deps.createSlotAllocator` : celui du contrat de page (fentes 0 et 1, par
     identité de piste). `deps.timeOrigin` : `performance.timeOrigin`, pour
     rendre en millisecondes Unix les instants du moteur (`performance.now()`). */
  function createFrameBuilder(deps){
    const d=deps||{};
    if(typeof d.createSlotAllocator!=='function')
      throw Object.assign(new TypeError('createFrameBuilder : createSlotAllocator est requis'),
        {code:'barehands_remote_builder_invalid'});
    const slots=d.createSlotAllocator(MAX_HANDS);
    const timeOrigin=Number(d.timeOrigin)||0;
    /* Les contacts dont le `down` est parti : `main|canal` → {id, slot, x, y}.
       C'est la règle d'appariement : rien d'autre ne fait partir un `move`,
       un `up` ou un `cancel`. */
    const held=new Map();
    /* Le dernier point visé de chaque main, pour un `cancel` (le moteur n'a
       plus de point à donner quand il annule). */
    const lastAim=new Map();
    const stats={hands:0,events:0,skippedEvents:0,unslotted:0};
    const point=(token,w,h)=>{
      if(!token||!(w>0)||!(h>0))return null;
      const x=Number(token.x),y=Number(token.y);
      return Number.isFinite(x)&&Number.isFinite(y)?{x:unit(x/w),y:unit(y/h)}:null;
    };
    function build(input){
      const o=input||{};
      const lifecycle=LIFECYCLES.includes(o.lifecycle)?o.lifecycle:'off';
      const target=TARGETS.includes(o.target)?o.target:TARGET.CONTROL_CENTER;
      const vp=o.viewport||{};
      const w=Number(vp.width),h=Number(vp.height);
      const tokens=Array.isArray(o.tokens)?o.tokens:[];
      const pressed=new Set();
      for(const contact of Array.isArray(o.contacts)?o.contacts:[])
        if(contact&&contact.state==='pressed')pressed.add(`${String(contact.handTrackId)}|${contact.channel}`);
      const live=new Set();
      for(const token of tokens)if(token&&token.id!==undefined&&token.id!==null)live.add(String(token.id));
      for(const entry of held.values())live.add(entry.id);
      slots.retain([...live]);
      const aims=new Map();
      const hands=[];
      for(const token of tokens){
        if(!token||token.id===undefined||token.id===null||hands.length>=MAX_HANDS)continue;
        const id=String(token.id);
        const slot=slots.slot(id);
        if(slot===null){stats.unslotted+=1;continue}
        const at=point(token,w,h);
        if(!at)continue;
        aims.set(id,at);lastAim.set(id,at);
        const progress=Number(token.progress);
        hands.push({slot,shown:token.shown===true,x:at.x,y:at.y,
          pressed:pressed.has(`${id}|primary`),secondary_pressed:pressed.has(`${id}|secondary`),
          progress:unit(Number.isFinite(progress)?progress:0)});
      }
      const events=[];
      for(const event of Array.isArray(o.events)?o.events:[]){
        if(!event||!PHASES.includes(event.phase))continue;   // `approach` : rien à rejouer
        if(event.handTrackId===undefined||event.handTrackId===null){stats.skippedEvents+=1;continue}
        const id=String(event.handTrackId);
        const channel=event.channel==='secondary'?'secondary':'primary';
        const key=`${id}|${channel}`;
        let entry=held.get(key);
        if(event.phase==='down'){
          const at=aims.get(id);
          const slot=slots.slot(id);
          if(!at||slot===null){stats.skippedEvents+=1;continue}
          entry={id,slot,x:at.x,y:at.y};
          held.set(key,entry);
        }else{
          if(!entry){stats.skippedEvents+=1;continue}   // son `down` n'est pas parti
          const at=aims.get(id)||(event.phase==='cancel'?lastAim.get(id):null)||{x:entry.x,y:entry.y};
          entry={...entry,x:at.x,y:at.y};
          if(event.phase==='up'||event.phase==='cancel')held.delete(key);else held.set(key,entry);
        }
        if(events.length>=MAX_EVENTS_PER_FRAME){stats.skippedEvents+=1;continue}
        const t=Number(event.t);
        events.push({phase:event.phase,channel,slot:entry.slot,x:entry.x,y:entry.y,
          intent:INTENTS.includes(event.intent)?event.intent:'undecided',
          t:Math.max(0,Math.round(timeOrigin+(Number.isFinite(t)?t:0)))});
      }
      for(const id of [...lastAim.keys()])if(!live.has(id))lastAim.delete(id);
      stats.hands+=hands.length;stats.events+=events.length;
      return {lifecycle,target,hands,events};
    }
    return Object.freeze({
      build,
      /* Une image d'état : cycle de vie et cible, sans main. */
      state(input){
        const o=input||{};
        return {lifecycle:LIFECYCLES.includes(o.lifecycle)?o.lifecycle:'off',
          target:TARGETS.includes(o.target)?o.target:TARGET.CONTROL_CENTER,hands:[],events:[]};
      },
      /* La cible change, le cycle de vie quitte `active` : les contacts partis
         sont oubliés ici. Desktop relâche de lui-même tout bouton tenu quand
         la cible quitte `symphonia` ou le cycle de vie `active` (contrat C4) ;
         un `up` publié ensuite serait un relâchement sans appui pour lui. */
      forget(){held.clear();lastAim.clear()},
      reset(){held.clear();lastAim.clear();slots.clear()},
      held:()=>held.size,
      stats:()=>({...stats}),
    });
  }

  /* ------------------------------------------------- la publication

     `deps.post(body)` → `{status, body}` (lève sur une panne de transport) ;
     `deps.onAnswer(body)` reçoit la réponse du serveur (`remote_consumer`) ;
     horloge et minuteries injectées. */
  function createPublisher(deps){
    const d=deps||{};
    const log=typeof d.log==='function'?d.log:()=>{};
    const queue=[];
    let inFlight=false,timer=null,failures=0,overflowNoticed=false;
    const stats={pushed:0,merged:0,dropped:0,sent:0,batches:0,refused:0,failures:0};
    /* Les instants des images **envoyées** dans la dernière seconde (fenêtre
       glissante, horloge de la page) : c'est elle qui tient « au plus 60 images
       par seconde ». Un lot n'emporte jamais plus que la place qui reste. */
    const sentAt=[];
    const inWindow=now=>{while(sentAt.length&&now-sentAt[0]>=1000)sentAt.shift();return sentAt.length};
    const stateOf=frame=>`${frame.lifecycle}|${frame.target}`;
    function schedule(ms){
      if(timer!==null)return;
      timer=d.setTimeout(()=>{timer=null;flush()},ms);
    }
    function trim(){
      while(queue.length>QUEUE_MAX){
        const quiet=queue.findIndex(frame=>!frame.events.length);
        queue.splice(quiet>=0?quiet:0,1);
        stats.dropped+=1;
        if(!overflowNoticed){overflowNoticed=true;
          log('warn','barehands.remote_queue_overflow',{queued:queue.length,max:QUEUE_MAX})}
      }
    }
    function push(frame,options){
      const now=Number(d.now());
      stats.pushed+=1;
      const last=queue[queue.length-1];
      const urgent=!!(options&&options.urgent)||frame.events.length>0;
      /* Fondre plutôt qu'empiler : quand la seconde n'a plus de place (images
         envoyées + en attente), une image au même état que la dernière en
         attente remplace ses mains et ajoute ses événements — jamais un appui
         perdu. Un changement d'état ne se fond jamais : il attend sa place. */
      const room=MAX_FRAMES_PER_SECOND-inWindow(now)-queue.length;
      if(last&&room<=0&&stateOf(last)===stateOf(frame)
        &&last.events.length+frame.events.length<=MAX_EVENTS_PER_FRAME){
        last.hands=frame.hands;
        last.events=last.events.concat(frame.events);
        stats.merged+=1;
      }else{
        queue.push(frame);
        trim();
      }
      if(urgent&&!inFlight&&failures===0){
        if(timer!==null){d.clearTimeout(timer);timer=null}
        flush();
      }else schedule(failures?backoff():FLUSH_MS);
    }
    const backoff=()=>Math.min(BACKOFF_MAX_MS,BACKOFF_BASE_MS*Math.pow(2,Math.max(0,failures-1)));
    async function flush(){
      if(inFlight||!queue.length)return;
      if(timer!==null){d.clearTimeout(timer);timer=null}
      const now=Number(d.now());
      const room=MAX_FRAMES_PER_SECOND-inWindow(now);
      if(room<=0){schedule(Math.max(1,sentAt[0]+1000-now));return}
      /* Retirées de la file : un lot en vol ne se fond plus avec rien. */
      const batch=queue.splice(0,Math.min(room,MAX_FRAMES_PER_BATCH));
      for(let i=0;i<batch.length;i+=1)sentAt.push(now);
      inFlight=true;
      let retry=false;
      try{
        const answer=await d.post({frames:batch});
        if(answer&&answer.status===200){
          if(failures)log('info','barehands.remote_publish_recovered',{failures});
          failures=0;overflowNoticed=false;
          stats.sent+=batch.length;stats.batches+=1;
          if(typeof d.onAnswer==='function')d.onAnswer(answer.body||{});
        }else if(answer&&answer.status>=400&&answer.status<500){
          /* Un lot refusé ne deviendra jamais valide : il n'est pas renvoyé, et
             la cause du serveur est dite telle quelle (Error Logs). */
          stats.refused+=batch.length;
          const error=(answer.body&&answer.body.error)||{};
          log('error','barehands.remote_frames_refused',{status:answer.status,code:error.code||null,
            message:String(error.message||'').slice(0,300),frames:batch.length});
        }else throw new Error(`HTTP ${answer?answer.status:'?'}`);
      }catch(error){
        failures+=1;stats.failures+=1;retry=true;
        sentAt.splice(sentAt.length-batch.length,batch.length);   // pas parties : elles ne comptent pas
        queue.unshift(...batch);trim();
        if(failures===1||failures%20===0)
          log('warn','barehands.remote_publish_failed',{error:String((error&&error.message)||error),failures,
            retryMs:backoff()});
      }finally{
        inFlight=false;
        if(queue.length)schedule(retry?backoff():0);
      }
    }
    return Object.freeze({push,flush,stats:()=>({...stats,queued:queue.length,failures,inFlight}),
      queued:()=>queue.length});
  }

  const api=Object.freeze({SCHEMA,SCHEMA_VERSION,FRAMES_ROUTE,LIFECYCLES,TARGETS,PHASES,INTENTS,TARGET,
    MAX_FRAMES_PER_SECOND,MAX_FRAMES_PER_BATCH,MAX_EVENTS_PER_FRAME,FLUSH_MS,QUEUE_MAX,
    effectiveTarget,stateWorthPublishing,frameLifecycle,createFrameBuilder,createPublisher});
  if(typeof module!=='undefined'&&module.exports)module.exports=api;
  if(typeof window==='undefined'||typeof document==='undefined')return;

  /* ------------------------------------------------- le bloc navigateur */

  const HOST_ID='barehandsRemote';
  const LABEL=Object.freeze({symphonia:'Symphonia',control_center:'Maestro'});
  const TITLE=Object.freeze({
    symphonia:'La main pilote la fenêtre de Symphonia : pointer, clic gauche, clic droit, glisser.',
    control_center:'La main pilote cette fenêtre de Maestro.',
  });
  const FLOW_NOTE=Object.freeze({calibration:'Pendant la calibration, la main pilote Maestro',
    benchmark:'Pendant le test, la main pilote Maestro'});
  /* Placement : le haut, au centre — une zone que le contrat de la coque laisse
     vide (`docs/control-center-shell.md` › Zones) ; sous la rangée du lanceur
     en fenêtre étroite. Rang 32 (registre des couches) : celui des contrôles
     de la page, sous les sélecteurs et menus qui s'ouvrent par-dessus. */
  const STYLE=`
#${HOST_ID}{position:fixed;z-index:32;top:var(--shell-gutter,18px);left:50%;transform:translateX(-50%);
  display:flex;align-items:center;gap:8px;min-height:var(--shell-control,34px);padding:3px 4px 3px 12px;
  border-radius:999px;border:1px solid var(--shell-stroke,rgba(174,205,220,.12));
  background:var(--shell-glass-bg,rgba(5,11,16,.46));backdrop-filter:blur(14px);
  color:var(--text,#d8e8ef);font:12px/1.2 var(--font,system-ui,sans-serif);box-sizing:border-box}
#${HOST_ID}[hidden]{display:none}
#${HOST_ID} .bhr-label{color:var(--muted,#8aa3b0);white-space:nowrap}
#${HOST_ID} .bhr-seg{display:flex;gap:2px;padding:2px;border-radius:999px;background:rgba(0,0,0,.28)}
#${HOST_ID} .bhr-seg button{appearance:none;border:0;border-radius:999px;padding:5px 12px;min-height:26px;
  background:transparent;color:inherit;font:inherit;cursor:pointer;white-space:nowrap;
  transition:background var(--shell-dur-fast,120ms) var(--shell-ease,ease),color var(--shell-dur-fast,120ms) var(--shell-ease,ease)}
#${HOST_ID} .bhr-seg button:hover{background:rgba(255,255,255,.06)}
#${HOST_ID} .bhr-seg button[aria-pressed=true]{background:color-mix(in srgb,var(--bh-accent,var(--accent,#6ee7ff)) 26%,transparent);
  color:var(--bh-accent,var(--accent,#6ee7ff));font-weight:600}
#${HOST_ID} .bhr-seg button[aria-disabled=true]{cursor:not-allowed;opacity:.5}
#${HOST_ID} .bhr-seg button:focus-visible{outline:var(--shell-focus-w,2px) solid var(--shell-focus,var(--accent,#6ee7ff));
  outline-offset:var(--shell-focus-offset,2px)}
#${HOST_ID} .bhr-note{color:var(--sem-alert,#ff9f43);padding-right:8px;white-space:nowrap}
#${HOST_ID} .bhr-note[hidden]{display:none}
@media(max-width:700px){#${HOST_ID}{top:calc(var(--shell-gutter,10px) + var(--shell-control,34px) + 8px)}}
@media(prefers-reduced-motion:reduce){#${HOST_ID} .bhr-seg button{transition:none}}`;

  function installBarehandsRemote(){
    const surface=window.JarvisBarehands;
    if(!surface||!surface.remote||typeof surface.openLifecycleSeam!=='function')
      throw new Error('JarvisBarehandsRemote : control_center_barehands.js doit être inséré avant ce module');
    const contracts=window.JarvisBarehandsContracts;
    if(!contracts||typeof contracts.createSlotAllocator!=='function')
      throw new Error('JarvisBarehandsRemote : control_center_barehands_contracts.js est absent');
    const log=(level,event,data)=>{
      const line=`[barehands] ${event} ${JSON.stringify(data||{})}`;
      if(level==='error'){
        console.error(line);
        /* Même remontée que les pannes du pointeur : `runtime/errors.jsonl`,
           donc Error Logs — ce dépôt n'a pas d'`obsClientLog`. */
        fetch('/api/barehands/failures',{method:'POST',headers:{'Content-Type':'application/json'},cache:'no-store',
          body:JSON.stringify({code:String(event).replace(/[^a-z_]/g,'_').slice(0,64),
            message:JSON.stringify(data||{}).slice(0,4000),stack:''})})
          .catch(failure=>console.warn('[barehands] panne du flux non journalisée côté serveur',failure));
      }else if(level==='warn')console.warn(line);
      else console.info(line);
    };

    async function post(body){
      const controller=new AbortController();
      const deadline=window.setTimeout(()=>controller.abort(),POST_TIMEOUT_MS);
      try{
        const response=await fetch(FRAMES_ROUTE,{method:'POST',cache:'no-store',credentials:'same-origin',
          headers:{'Content-Type':'application/json'},body:JSON.stringify(body),signal:controller.signal});
        const text=await response.text();
        let parsed=null;
        /* intentionnel : un corps illisible se juge sur son statut, que le publieur dit avec sa cause */
        try{parsed=text?JSON.parse(text):null}catch(_error){parsed=null}
        return {status:response.status,body:parsed};
      }finally{window.clearTimeout(deadline)}
    }

    const view={choice:null,consumer:false,lifecycle:'off',flow:null,applied:null};
    const builder=createFrameBuilder({createSlotAllocator:contracts.createSlotAllocator,
      timeOrigin:performance.timeOrigin});
    const publisher=createPublisher({post,log,now:()=>performance.now(),
      setTimeout:(fn,ms)=>window.setTimeout(fn,ms),clearTimeout:id=>window.clearTimeout(id),
      onAnswer:body=>{if(body&&typeof body.remote_consumer==='boolean')setConsumer(body.remote_consumer,'frames')}});

    let host=null,label=null,note=null;
    const buttons={};
    function mount(){
      if(host)return;
      if(!document.getElementById(`${HOST_ID}-style`)){
        const style=document.createElement('style');style.id=`${HOST_ID}-style`;style.textContent=STYLE;
        document.head.appendChild(style);
      }
      host=document.createElement('div');host.id=HOST_ID;host.hidden=true;
      host.setAttribute('role','group');host.setAttribute('aria-label','La main pilote');
      label=document.createElement('span');label.className='bhr-label';label.textContent='La main pilote';
      const seg=document.createElement('div');seg.className='bhr-seg';
      for(const target of TARGETS){
        const button=document.createElement('button');
        button.type='button';button.dataset.target=target;button.textContent=LABEL[target];
        button.title=TITLE[target];button.setAttribute('aria-pressed','false');
        button.addEventListener('click',()=>choose(target,'button'));
        buttons[target]=button;seg.appendChild(button);
      }
      note=document.createElement('span');note.className='bhr-note';note.hidden=true;note.setAttribute('role','status');
      host.appendChild(label);host.appendChild(seg);host.appendChild(note);
      document.body.appendChild(host);
    }
    /* Montré seulement quand il y a un choix à faire : un lecteur connecté et
       Bare Hands qui tourne (ou démarre). Le reste du temps la main pilote
       cette page et il n'y a rien à dire. */
    function paint(){
      if(!host)return;
      const applied=view.applied||effectiveTarget(view);
      const shown=view.consumer&&['starting','sleep','active'].includes(view.lifecycle);
      host.hidden=!shown;
      host.dataset.target=applied.target;host.dataset.reason=applied.reason;
      for(const target of TARGETS){
        const button=buttons[target];
        button.setAttribute('aria-pressed',String(applied.target===target));
        if(applied.flow)button.setAttribute('aria-disabled','true');else button.removeAttribute('aria-disabled');
      }
      const flowNote=applied.flow?(FLOW_NOTE[applied.flow]||`Pendant ${applied.flow}, la main pilote Maestro`):'';
      note.textContent=flowNote;note.hidden=!flowNote;
    }
    let lastPublished=null;
    function publishState(source){
      const applied=view.applied||effectiveTarget(view);
      if(!stateWorthPublishing(lastPublished,view.lifecycle))return;
      lastPublished=view.lifecycle;
      try{publisher.push(builder.state({lifecycle:view.lifecycle,target:applied.target}),{urgent:true})}
      catch(error){log('warn','barehands.remote_state_not_published',{source,error:String((error&&error.message)||error)})}
    }
    /* La cible effective, appliquée là où elle agit : la couche DOM de la page
       (`route`), l'image d'état, le contrôle. Journalisée à chaque changement,
       avec sa raison — le chemin normal compris. */
    function apply(source){
      let flow=null;
      try{flow=surface.openFlow()}catch(error){log('warn','barehands.remote_flow_unreadable',{error:String((error&&error.message)||error)})}
      view.flow=flow;
      const next=effectiveTarget(view);
      const previous=view.applied;
      const changed=!previous||previous.target!==next.target||previous.reason!==next.reason;
      view.applied=next;
      if(!previous||previous.target!==next.target){
        surface.remote.route(next.target===TARGET.SYMPHONIA);
        builder.forget();
      }
      if(changed){
        log('info','barehands.remote_target',{target:next.target,reason:next.reason,flow:next.flow,source,
          consumer:view.consumer,routed:surface.remote.route()});
        publishState(source);
      }
      paint();
      return next;
    }
    function choose(target,source){
      if(!TARGETS.includes(target))
        throw Object.assign(new Error(`cible inconnue : ${String(target)} (${TARGETS.join(', ')})`),
          {code:'barehands_remote_target_unknown'});
      if(view.flow){
        log('info','barehands.remote_target_refused',{target,source,reason:'flow',flow:view.flow});
        paint();
        return Object.freeze({ok:false,code:'barehands_remote_target_suspended',target:view.applied.target,
          reason:FLOW_NOTE[view.flow]||'Un parcours est ouvert dans Maestro'});
      }
      view.choice=target;
      const applied=apply(source||'api');
      return Object.freeze({ok:true,target:applied.target,reason:applied.reason});
    }
    function setConsumer(value,source){
      const next=value===true;
      if(next===view.consumer)return;
      view.consumer=next;
      log('info','barehands.remote_consumer',{consumer:next,source});
      apply(source);
    }

    mount();
    surface.openLifecycleSeam('remote',snapshot=>{
      const lifecycle=frameLifecycle(snapshot);
      if(lifecycle===view.lifecycle)return;
      view.lifecycle=lifecycle;
      if(lifecycle!=='active')builder.forget();
      publishState('lifecycle');
      apply('lifecycle');
    });
    surface.remote.status(block=>{
      /* Un statut sans le champ (Control Center plus ancien) ne vaut pas « personne
         n'écoute » d'un lecteur déjà vu : on ne devine pas, on garde. */
      if(block&&typeof block==='object'&&typeof block.remote_consumer==='boolean')
        setConsumer(block.remote_consumer,'status');
      apply('status');   // un parcours a pu s'ouvrir ou se fermer depuis le dernier battement
    });
    surface.remote.frames(material=>{
      /* Un parcours qui s'ouvre se voit à l'image suivante : la suspension de
         la cible ne dépend pas d'un battement de statut. */
      let flow=null;
      try{flow=surface.openFlow()}catch(_error){flow=view.flow}  // dit par `apply` au prochain battement
      if((flow||null)!==(view.flow||null))apply('flow');
      if(!view.consumer)return;
      const frame=builder.build({lifecycle:view.lifecycle,target:view.applied.target,tokens:material.tokens,
        events:material.events,contacts:material.contacts,viewport:material.viewport});
      publisher.push(frame);
    });
    apply('install');

    window.JarvisBarehandsRemote=Object.freeze({
      /* La cible effective (`symphonia` | `control_center`), ce que le reçu
         d'une commande de cycle de vie porte (`target`). */
      target:()=>(view.applied||effectiveTarget(view)).target,
      state:()=>Object.freeze({choice:view.choice,consumer:view.consumer,lifecycle:view.lifecycle,flow:view.flow,
        target:(view.applied||effectiveTarget(view)).target,reason:(view.applied||effectiveTarget(view)).reason,
        routed:surface.remote.route(),shown:!!host&&!host.hidden}),
      /* La même porte que le contrôle : `symphonia` | `control_center`. */
      choose:target=>choose(target,'api'),
      stats:()=>Object.freeze({publisher:publisher.stats(),builder:builder.stats()}),
    });
    log('info','barehands.remote_installed',{target:view.applied.target,reason:view.applied.reason});
  }

  /* Même confinement que les autres modules Bare Hands : la page servie n'a
     qu'une balise `<script>`, une levée ici ne doit emporter que ce module. */
  try{installBarehandsRemote()}
  catch(error){
    console.error('[barehands] barehands.remote_not_installed '
      +JSON.stringify({error:String((error&&error.message)||error)}));
  }
})(typeof window!=='undefined'?window:globalThis);
