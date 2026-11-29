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
})(typeof window!=='undefined'?window:globalThis);
