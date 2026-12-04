/* Mode assistant Symphonia : la puce de connexion au PA et le nom de l'assistant (`window.JarvisAssistantStatus`).
   Contrat : docs/symphonia-assistant-mode.md § 8. Source unique : le bloc `assistant` de `/api/status`, relayé tel
   quel depuis Core (`{"mode":"local"}` en mode local ou Core injoignable). Rien n'est deviné ni recalculé ici :
   - `degraded` : rouge et persistant, « SYMPHONIA INACCESSIBLE · MODE DÉGRADÉ », la phrase de Core, la prochaine
     tentative (compte à rebours) et depuis quand ;
   - `connecting` / `reconnecting` : calme (ambre), ce qui se passe et depuis combien de temps ;
   - `ready`, mode local, bloc absent : rien (la page reste celle de Jarvis). Le nom du PA sert là où la page nomme
     déjà l'assistant (bulles du Chat, ligne Agent du sous-menu JARVIS) ; le code reste « Jarvis ». */
(function(root){
  'use strict';
  const DEFAULT_NAME='Maestro';
  const TITLES=Object.freeze({
    degraded:'SYMPHONIA INACCESSIBLE · MODE DÉGRADÉ',
    reconnecting:'RECONNEXION À SYMPHONIA',
    connecting:'CONNEXION À SYMPHONIA',
  });
  /* Repli quand Core n'a pas mis de phrase (il en met toujours une en `degraded`, `DEGRADED_MESSAGES`). */
  const FALLBACK=Object.freeze({
    degraded:'Symphonia ne répond pas. Rien ne répond à votre place : Maestro réessaie automatiquement.',
    reconnecting:'Connexion à Symphonia interrompue : reprise automatique en cours.',
    connecting:'Ouverture de la session avec votre assistant Symphonia.',
  });
  /* Raisons qui attendent un nouveau lien de connexion (politique `credential`) : aucun appel réseau, pas d'échéance. */
  const CREDENTIAL=new Set(['auth_required','session_expired']);
  const isObject=value=>!!value&&typeof value==='object'&&!Array.isArray(value);
  function instant(value){const ms=typeof value==='string'?Date.parse(value):NaN;return Number.isFinite(ms)?ms:null}
  function span(seconds){
    const n=Math.max(0,Math.round(Number(seconds)||0)),h=Math.floor(n/3600),m=Math.floor(n%3600/60),s=n%60;
    return h?`${h} h ${String(m).padStart(2,'0')} min`:m?`${m} min ${String(s).padStart(2,'0')} s`:`${s} s`;
  }
  function paName(block){
    const pa=isObject(block)&&isObject(block.pa)?block.pa:null;
    const name=pa&&typeof pa.display_name==='string'?pa.display_name.trim():'';
    return name||null;
  }
  /* `block` : le bloc `assistant` ; `now` : instant de la page (ms). */
  function project(block,now){
    if(!isObject(block)||block.mode!=='symphonia')return {visible:false,mode:'local',name:null};
    const state=String(block.connection||'');
    const name=paName(block);
    if(!TITLES[state])return {visible:false,mode:'symphonia',state,name};
    const clock=Number.isFinite(now)?now:Date.now();
    const since=instant(block.since),next=instant(block.next_attempt_at);
    const attempts=Number.isFinite(Number(block.attempts))?Math.max(0,Math.trunc(Number(block.attempts))):0;
    const message=typeof block.message==='string'&&block.message.trim()?block.message.trim():FALLBACK[state];
    const parts=[];
    if(state==='degraded'){
      if(next!==null){
        const wait=(next-clock)/1000;
        parts.push(wait>0.5?`Nouvel essai dans ${span(wait)}`:'Nouvel essai en cours…');
      }else parts.push(CREDENTIAL.has(String(block.reason||''))?'En attente d’un nouveau lien de connexion':'Nouvel essai automatique');
      if(attempts)parts.push(`${attempts} tentative${attempts>1?'s':''}`);
    }else if(attempts)parts.push(`tentative ${attempts}`);
    if(since!==null)parts.push(`depuis ${span((clock-since)/1000)}`);
    return {visible:true,mode:'symphonia',state,name,tone:state==='degraded'?'bad':'calm',title:TITLES[state],
      message,next:parts.join(' · '),reason:typeof block.reason==='string'?block.reason:null,
      origin:typeof block.symphonia_origin==='string'?block.symphonia_origin:null};
  }
  /* Le dernier bloc relu par le battement de statut : le Chat et la roue y lisent le nom de l'assistant. */
  let current=null;
  function remember(block){current=isObject(block)?block:null}
  function name(){return (current&&current.mode==='symphonia'&&paName(current))||DEFAULT_NAME}
  /* Le PA dans une phrase des avis du mode assistant : « votre assistant Alfred » ; sans nom de PA (avant le premier
     battement prêt) « votre assistant Symphonia », jamais « votre assistant (Maestro) ». */
  function phrase(){const pa=current&&current.mode==='symphonia'?paName(current):null;return pa?`votre assistant ${pa}`:'votre assistant Symphonia'}
  function block(){return current}
  root.JarvisAssistantStatus=Object.freeze({project,remember,name,phrase,block,paName,span,TITLES,DEFAULT_NAME});

  /* ---- Accueil de lancement demandé par la page (tâche maestro-hands-welcome-open-pages, Slice 03 ; contrat
     docs/symphonia-assistant-mode.md § 9.5). La Voix le demande elle-même quand elle s'ouvre au lancement ; la page ne
     le demande que si la Voix ne le dira pas : voix coupée / en panne / non lancée → tout de suite ; sinon après une
     grâce (la Voix l'a alors déjà fait : Core répond `already_submitted`, rien de plus). Une demande par chargement de
     la page ; la route est idempotente (un accueil par lancement, garde dans Core). Affiché au Chat, dit seulement si
     une séance vocale écoute. Aucune action de la personne : pas de toast, une ligne console par issue. */
  const WELCOME=Object.freeze({graceMs:45000,retryMs:10000,maxTries:3,
    /* États de `voice_lifecycle` où aucune Voix ne demandera l'accueil (`jarvis/runtime/voice_lifecycle.py`). */
    silent:Object.freeze(['off','stopping','degraded','not_running'])});
  function welcomeMemo(){return {readyAt:null,phase:'idle',tries:0,nextAt:0}}
  /* Pur : que faire maintenant ? `{do:'wait'}` | `{do:'probe'}` (lire l'état de la voix) | `{do:'request',reason}`. */
  function welcomeStep(memo,assistant,now){
    if(memo.phase==='done'||memo.phase==='busy')return {do:'wait'};
    if(!isObject(assistant)||assistant.mode!=='symphonia'||assistant.connection!=='ready')return {do:'wait'};
    if(memo.readyAt===null){memo.readyAt=now;memo.phase='probe'}
    if(now<memo.nextAt)return {do:'wait'};
    if(memo.phase==='probe')return {do:'probe'};
    if(now-memo.readyAt>=WELCOME.graceMs)return {do:'request',reason:'grace_elapsed'};
    return {do:'wait'};
  }
  /* Pur : l'état de la voix lu (`voice_lifecycle.state`, `null` si illisible) → demander tout de suite ou attendre. */
  function welcomeProbed(memo,voiceState){
    memo.phase='grace';
    return WELCOME.silent.includes(voiceState)?{do:'request',reason:`voice_${voiceState}`}:{do:'wait'};
  }
  /* Pur : l'issue d'une demande (`status` HTTP, `code` du refus). Fini sur 200/202 et hors mode assistant ; sinon
     nouvel essai borné (`assistant_welcome_not_ready`, Core injoignable). */
  function welcomeSettled(memo,status,code,now){
    if(status===200||status===202||code==='assistant_welcome_local_mode'){memo.phase='done';return 'done'}
    memo.tries+=1;
    if(memo.tries>=WELCOME.maxTries){memo.phase='done';return 'gave_up'}
    memo.phase='grace';memo.nextAt=now+WELCOME.retryMs;memo.readyAt=Math.min(memo.readyAt,now-WELCOME.graceMs);
    return 'retry';
  }
  const welcomeState=welcomeMemo();
  async function readJson(response){try{return await response.json()}catch(_e){return null}}
  async function requestWelcome(reason){
    let status=0,code=null,payload=null;
    try{
      const response=await fetch('/api/assistant/welcome',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
      status=response.status;payload=await readJson(response);
      code=payload&&typeof payload.code==='string'?payload.code:null;
    }catch(error){code='network_error';console.error('[assistant] welcome_request_failed',error)}
    const verdict=welcomeSettled(welcomeState,status,code,Date.now());
    const facts={reason,status,code,outcome:payload&&payload.outcome||null,verdict};
    if(verdict==='done')console.info('[assistant] welcome_requested '+JSON.stringify(facts));
    else console.warn('[assistant] welcome_request_refused '+JSON.stringify(facts));
  }
  async function probeVoice(){
    let state=null;
    try{
      const response=await fetch('/api/voice/lifecycle');
      const payload=response.ok?await readJson(response):null;
      state=payload&&typeof payload.state==='string'?payload.state:null;
    }catch(error){console.warn('[assistant] welcome_voice_probe_failed',error)}
    return welcomeProbed(welcomeState,state);
  }
  /* Appelé à chaque battement de statut avec le bloc `assistant` ; ne lève jamais, une seule opération à la fois. */
  async function welcomeGate(assistant){
    if(typeof fetch!=='function')return;
    const step=welcomeStep(welcomeState,assistant,Date.now());
    if(step.do==='wait')return;
    welcomeState.phase='busy';/* un battement suivant n'en lance pas une seconde pendant celle-ci */
    try{
      const next=step.do==='probe'?await probeVoice():step;/* `probeVoice` repasse en `grace` */
      if(next.do!=='request')return;
      welcomeState.phase='busy';
      await requestWelcome(next.reason);/* `welcomeSettled` décide de la suite */
    }catch(error){
      welcomeState.phase='grace';console.error('[assistant] welcome_gate_failed',error);
    }
  }
  root.JarvisAssistantWelcome=Object.freeze({gate:welcomeGate,step:welcomeStep,probed:welcomeProbed,
    settled:welcomeSettled,memo:welcomeMemo,WELCOME});
})(typeof window!=='undefined'?window:globalThis);
