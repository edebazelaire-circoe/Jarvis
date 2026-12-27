/* Voix de Maestro (GPT-Live) dans `voice_audio` › `voice_output` (maestro-duplex-live11-custom-voices, Slice 04 ;
   contrat des routes : `docs/voice-profiles.md` § 7, guide d'usage § 10).

   Ce que la personne vient voir : la voix choisie, celle qui parle vraiment, et la liste où en choisir une autre.
   Le reste est derrière une action : créer une voix originale (description texte, jamais d'audio), l'écouter,
   la retirer de la liste locale.

   Requêtes (routes et charges du serveur, inchangées) :
   - lecture   : `GET /api/voices` ;
   - choix     : `POST /api/settings {"live_voice": "<nom intégré | voice_…>"}` (toujours une valeur explicite : sans
                 elle, Duplex reprend la voix partagée et un changement de celle-ci ne rouvre pas la séance) ;
   - création  : `POST /api/voices {name, description, script_hint?}` (ne choisit jamais la voix créée) ;
   - écoute    : `POST /api/voices/{voice}/preview` → `audio/wav`, lu dans la page ;
   - retrait   : `DELETE /api/voices/{id}` après une confirmation sur place.

   Vérité du serveur seulement : après chaque action, la liste est relue (`GET /api/voices`) ; rien n'est supposé
   réussi avant la réponse. Une action à la fois ; chaque attente dit ce qu'elle fait, depuis combien de temps, et a
   une échéance (au-delà, elle le dit, rend la main et relit l'état). Jamais une clé : la page n'en reçoit aucune
   (`creation.api_key_set` est un booléen). */
(function(root){
  'use strict';
  const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const slug=v=>String(v??'').replace(/[^A-Za-z0-9_-]/g,'_');
  const ROUTES=Object.freeze({
    list:'/api/voices',create:'/api/voices',settings:'/api/settings',
    preview:voice=>`/api/voices/${encodeURIComponent(voice)}/preview`,
    remove:voice=>`/api/voices/${encodeURIComponent(voice)}`,
  });
  /* Échéances côté page, au-delà de celles du serveur (création : 30 s chez OpenAI ; écoute : 45 s par la route). */
  const WAIT_MS=Object.freeze({read:15000,select:20000,remove:15000,create:45000,preview:60000,composition:20000});

  /* Phrase de repli par code, quand le serveur n'en donne pas (corps vide, page sans réponse). Le serveur écrit déjà
     en français la cause réelle (`docs/voice-profiles.md` § 7) : c'est elle qui est montrée d'abord, jamais remplacée
     par une phrase générique. */
  const MESSAGES=Object.freeze({
    voice_request_invalid:'Demande de création illisible.',
    voice_name_invalid:'Nom de voix refusé.',voice_name_too_short:'Donnez un nom à la voix.',voice_name_too_long:'Nom trop long.',
    voice_description_invalid:'Description refusée.',voice_description_too_short:'Description trop courte pour décrire un timbre.',
    voice_description_too_long:'Description trop longue.',
    voice_script_hint_invalid:'Texte d’essai refusé.',voice_script_hint_too_long:'Texte d’essai trop long.',
    voice_creation_in_progress:'Une création de voix est déjà en cours : attendez sa fin.',
    voice_provider_key_missing:'Aucune clé OpenAI sur ce poste.',
    voice_provider_invalid:'OpenAI a refusé la demande telle qu’écrite.',
    voice_provider_unauthorized:'OpenAI refuse la clé de ce poste.',
    voice_provider_forbidden:'OpenAI interdit la création de voix pour ce projet.',
    voice_provider_not_found:'OpenAI ne trouve pas le service de voix pour cette clé.',
    voice_provider_unavailable:'OpenAI est indisponible pour le moment.',
    voice_provider_refused:'OpenAI a refusé la demande.',
    voice_provider_network:'OpenAI n’a pas pu être joint.',
    voice_provider_malformed:'Réponse d’OpenAI illisible : aucune voix enregistrée.',
    voice_creation_failed:'La création a échoué : aucune voix enregistrée.',
    voice_provider_conflict:'OpenAI signale un conflit avec une autre demande.',
    voice_provider_rate_limited:'OpenAI limite les demandes (quota, débit ou limite de 100 voix).',
    voice_provider_timeout:'OpenAI n’a pas répondu à temps.',
    voice_profile_not_saved:'Voix créée chez OpenAI, mais pas enregistrée ici.',
    voice_profile_unknown:'Cette voix n’est plus dans la liste.',
    voice_profile_selected:'C’est la voix choisie : choisissez-en une autre avant de la retirer.',
    voice_preview_in_progress:'Une écoute est déjà en cours : attendez sa fin.',
    voice_preview_busy:'Maestro écoute ou parle en ce moment.',
    voice_preview_refused:'OpenAI a refusé d’ouvrir une séance avec cette voix.',
    voice_preview_network:'La séance d’écoute n’a pas pu joindre OpenAI.',
    voice_preview_failed:'La séance d’écoute a été interrompue.',
    voice_preview_silent:'La voix est restée muette pendant l’écoute.',
    voice_preview_timeout:'L’écoute n’a pas abouti à temps.',
    live_voice_invalid:'Référence de voix mal formée.',
    live_voice_unknown:'Cette voix n’est pas dans la liste.',
    page_timeout:'Pas de réponse du Control Center à temps.',
    page_network:'Le Control Center ne répond pas.',
  });
  /* Ce qu'il faut faire ensuite, quand le message du serveur ne le dit pas déjà. */
  const NEXT=Object.freeze({
    voice_provider_unauthorized:'Vérifiez ou remplacez la clé OpenAI de ce poste (lien ci-dessous).',
    voice_provider_forbidden:'Le projet de cette clé doit avoir accès aux voix GPT-Live et ne pas être en Zero Data Retention.',
    voice_provider_rate_limited:'Réessayez plus tard ; au-delà de 100 voix, l’organisation ne peut plus en créer.',
    voice_provider_invalid:'Reformulez la description (voix adulte, originale, sans nom de personne ni de personnage).',
    page_timeout:'Relisez l’état avec « Relire l’état » avant de recommencer.',
  });
  /* `detail` de `voice_preview_busy` : ce que fait la voix de Maestro. */
  const BUSY=Object.freeze({voice_listening:'Maestro écoute.',voice_speaking:'Maestro parle.',voice_thinking:'Maestro réfléchit.',
    voice_waiting:'Maestro attend la suite de votre phrase.',live_session_open:'Une séance GPT-Live de Maestro est ouverte.'});
  const KEY_LINK_CODES=new Set(['voice_provider_key_missing','voice_provider_unauthorized']);

  /* `{code, message, detail, provider_status, provider_message, status}` → ce que montre la région d'erreur : le message
     du serveur (sinon la phrase de repli du code), puis un fait par ligne. */
  /* La page des clés comme la personne la lit dans cette édition (« Plugins & MCP » en édition complète,
     « Connexions » en édition produit) : le registre des Réglages en décide (`categoryLabel`), jamais un libellé
     recopié ici. Sans registre (module seul), le libellé de l'édition produit. */
  function keysPage(){
    const R=root.JarvisSettingsRegistry;
    const options=typeof root.settingsEditionOptions==='function'?root.settingsEditionOptions():undefined;
    const page=R&&typeof R.categoryLabel==='function'?R.categoryLabel('connections',options,R.page):'Connexions';
    const section=R&&R.page&&typeof R.page.section==='function'&&R.page.section('providers');
    return ['Réglages',page,section?section.label:'Fournisseurs'].join(' › ');
  }

  function describeError(err,action){
    const e=err||{},code=e.code||'',title=e.message||MESSAGES[code]||'Échec sans message du serveur.';
    const lines=[];
    if(code==='voice_preview_busy'&&BUSY[e.detail])lines.push({k:'État',v:BUSY[e.detail]});
    else if(code==='voice_profile_not_saved'&&e.detail)lines.push({k:'Identifiant OpenAI',v:e.detail});
    if(e.provider_status)lines.push({k:'Statut OpenAI',v:`HTTP ${e.provider_status}`});
    if(e.provider_message)lines.push({k:'Message d’OpenAI',v:e.provider_message});
    if(NEXT[code])lines.push({k:'Que faire',v:NEXT[code]});
    if(code)lines.push({k:'Code',v:code});
    return {action,code,title,lines,keyLink:KEY_LINK_CODES.has(code)};
  }

  const titleCase=v=>{const s=String(v||'');return s?s.charAt(0).toUpperCase()+s.slice(1):s};
  /* Nom lisible d'une voix : le nom donné pour une voix originale, le nom intégré sinon. */
  function voiceName(state,voice,fallbackName){
    if(!voice)return '';
    const custom=((state&&state.custom)||[]).find(item=>item.id===voice);
    if(custom)return custom.name;
    return fallbackName||titleCase(voice);
  }
  /* En mode assistant la voix est relue chez Symphonia à chaque séance ; en mode local elle est lue au démarrage. */
  const applyMoment=state=>state&&state.identity_source==='symphonia'?'à la prochaine séance vocale':'au prochain démarrage de la voix';
  const isCustom=(state,voice)=>((state&&state.custom)||[]).some(item=>item.id===voice);
  /* La voix explicitement choisie pour GPT-Live (`live_voice`), seule marquée « Voix choisie ». Sans choix (anciens
     réglages), la voix partagée est dite telle quelle et reste choisissable : la choisir écrit une valeur explicite. */
  const chosen=state=>{const s=state&&state.selection;return s&&s.live_voice&&s.effective&&s.effective.source==='live_voice'?s.effective.voice:null};
  const sharedDefault=state=>{const s=state&&state.selection;return s&&s.effective&&s.effective.source==='shared'?s.effective.voice:null};

  function fact(label,value,extra){
    return `<div class="vp-fact"><dt>${esc(label)}</dt><dd>${value}${extra||''}</dd></div>`;
  }
  const synthTag='<span class="tag vp-synth" title="Voix générée à partir d’une description : synthétique et originale">Synthétique</span>';

  /* La voix choisie et celle qui parle vraiment ; les écarts dits en clair. */
  function currentHtml(state){
    const sel=state.selection||{},eff=sel.effective||{},runtime=state.runtime,comp=state.composition||{};
    const name=voiceName(state,eff.voice,eff.name),custom=eff.kind==='custom';
    const facts=[fact('Voix choisie',`<strong class="vp-current-name">${esc(name||'—')}</strong>`,custom?` ${synthTag}`:'')];
    facts.push(fact('Origine du choix',esc(eff.source==='live_voice'?'Votre choix pour GPT-Live':`Voix partagée « ${titleCase(sel.shared_voice)} » (aucun choix GPT-Live enregistré)`)));
    let speaking;
    if(!runtime)speaking='Pas encore connue : la voix n’a pas démarré en GPT-Live depuis ce choix.';
    else{const r=runtime.effective||{};speaking=voiceName(state,r.voice,r.name)||'—'}
    facts.push(fact('Voix en service',esc(speaking)));
    const notes=[];
    if(runtime&&runtime.refused){
      const refused=runtime.refused,r=runtime.effective||{};
      notes.push(`<div class="notice bad" data-vp-refused><strong>OpenAI a refusé la voix « ${esc(voiceName(state,refused.voice))} ».</strong> `
        +`Maestro parle avec la voix précédente, « ${esc(voiceName(state,r.voice,r.name))} ».`
        +(refused.code?`<div class="hint">Code : ${esc(refused.code)}</div>`:'')+'</div>');
    }else if(runtime&&runtime.matches_settings===false){
      notes.push(`<div class="notice" data-vp-pending-apply>Votre choix s’appliquera ${applyMoment(state)}.</div>`);
    }
    if(state.migration_error)
      notes.push(`<div class="notice bad" data-vp-migration>${esc(state.migration_error.message)}<div class="hint">Code : ${esc(state.migration_error.code)}</div></div>`);
    if(sel.problem==='live_voice_unknown')
      notes.push(`<div class="notice bad" data-vp-problem>La voix enregistrée n’est plus dans la liste : Maestro prend la voix partagée « ${esc(titleCase(sel.shared_voice))} ». Choisissez une voix ci-dessous.</div>`);
    if(comp.custom_voices_usable===false)
      notes.push(`<div class="notice" data-vp-unusable><strong>Voix originales inactives avec la composition actuelle.</strong> ${esc(comp.reason||'')}</div>`);
    return `<dl class="vp-current">${facts.join('')}</dl>${notes.join('')}`;
  }

  function voiceRow(state,view,voice){
    const id=voice.id,selected=chosen(state)===id,busy=!!view.busy,previewing=view.busy==='preview'&&view.target===id;
    const serverPreview=!!(state.preview&&state.preview.in_progress),custom=voice.kind==='custom';
    const label=voice.name;
    const listen=`<button type="button" class="action small" data-vp-listen="${esc(id)}" aria-label="Écouter ${esc(label)}"${busy||serverPreview?' disabled':''}>${previewing?'Écoute en cours':'Écouter'}</button>`;
    const shared=!selected&&sharedDefault(state)===id?'<span class="set-badge vp-chosen">Voix partagée, en service par défaut</span>':'';
    const use=selected?'<span class="set-badge set-badge-ok vp-chosen">Voix choisie</span>'
      :`${shared}<button type="button" class="action small primary" data-vp-use="${esc(id)}" aria-label="Utiliser la voix ${esc(label)}"${busy?' disabled':''}>Utiliser cette voix</button>`;
    const removing=view.confirm===id;
    const remove=custom&&!removing?`<button type="button" class="action small vp-quiet" data-vp-remove="${esc(id)}" aria-label="Retirer ${esc(label)} de la liste"${busy?' disabled':''}>Retirer</button>`:'';
    const confirm=removing?`<div class="vp-confirm" role="group" aria-labelledby="vp_confirm_${slug(id)}">
        <p id="vp_confirm_${slug(id)}">Retirer « ${esc(label)} » de cette liste ?</p>
        <p class="hint">La voix existe toujours chez OpenAI et compte toujours dans la limite de ${esc((state.limits||{}).max_prompt_voices_per_organization||100)} voix de l’organisation : OpenAI ne permet pas de la supprimer.</p>
        <div class="vp-row-actions"><button type="button" class="action small vp-danger" data-vp-remove-confirm="${esc(id)}"${busy?' disabled':''}>Retirer de la liste</button>
        <button type="button" class="action small" data-vp-remove-cancel${busy?' disabled':''}>Annuler</button></div></div>`:'';
    const audio=view.audio&&view.audio.voice===id?`<div class="vp-audio" data-vp-audio>
        <audio controls preload="auto" src="${esc(view.audio.url)}" aria-label="Extrait de ${esc(label)}"></audio>
        <dl class="vp-facts vp-facts-inline">${fact('Durée de l’extrait',esc(view.audio.seconds?`${String(view.audio.seconds).replace('.',',')} s`:'inconnue'))}
        ${fact('Facturation','Séance GPT-Live facturée à la minute active')}</dl></div>`:'';
    return `<li class="vp-voice${selected?' is-selected':''}${custom?' is-custom':''}" data-vp-voice="${esc(id)}"${selected?' aria-current="true"':''}>
      <div class="vp-voice-head"><span class="vp-name" id="vp_name_${slug(id)}">${esc(label)}</span>${custom?synthTag:''}</div>
      ${voice.description?`<p class="vp-desc">${esc(voice.description)}</p>`:''}
      <div class="vp-row-actions">${listen}${use}${remove}</div>${confirm}${audio}</li>`;
  }

  function createHtml(state,view){
    const lim=state.limits||{},form=view.form||{},busy=!!view.busy,serverBusy=!!(state.creation&&state.creation.in_progress);
    const fieldErr=f=>view.fieldError&&view.fieldError.field===f?`<p class="vp-field-error" id="vp_err_${f}">${esc(view.fieldError.message)}</p>`:'';
    const described=f=>view.fieldError&&view.fieldError.field===f?` aria-invalid="true" aria-describedby="vp_err_${f} vp_hint_${f}"`:` aria-describedby="vp_hint_${f}"`;
    const len=String(form.description||'').length;
    const demo=state.demo||{};
    const keyNote=state.creation&&state.creation.api_key_set===false&&!(view.error&&view.error.code==='voice_provider_key_missing')
      ?`<div class="notice bad" data-vp-key-missing>Aucune clé OpenAI sur ce poste : la création sera refusée. <button type="button" class="linkish" data-vp-open-keys>Ajouter une clé dans ${esc(keysPage())}</button></div>`:'';
    return `<section class="vp-create" id="vpCreate" aria-labelledby="vpCreateTitle">
      <h4 id="vpCreateTitle" tabindex="-1">Nouvelle voix originale</h4>
      <p class="vp-rule" data-vp-responsible>${esc(state.responsible_use||'')}</p>
      ${keyNote}
      <form class="vp-form" data-vp-create-form novalidate>
        <div class="vp-field"><label for="vp_name">Nom</label>
          <input id="vp_name" name="name" maxlength="${esc(lim.name_max_chars||64)}" autocomplete="off" value="${esc(form.name||'')}"${described('name')}${busy?' disabled':''}>
          <p class="hint" id="vp_hint_name">Visible dans cette liste seulement (${esc(lim.name_max_chars||64)} caractères au plus).</p>${fieldErr('name')}</div>
        <div class="vp-field"><label for="vp_description">Description de la voix</label>
          <textarea id="vp_description" name="description" rows="4" maxlength="${esc(lim.description_max_chars||1000)}"${described('description')}${busy?' disabled':''}>${esc(form.description||'')}</textarea>
          <p class="hint" id="vp_hint_description">Timbre, âge adulte, accent, débit, intention. <span data-vp-count>${len}</span> / ${esc(lim.description_max_chars||1000)} caractères, ${esc(lim.description_min_chars||20)} au moins.</p>
          ${demo.description?`<button type="button" class="linkish vp-example" data-vp-example${busy?' disabled':''}>Partir de l’exemple « ${esc(demo.name||'Exemple')} »</button>`:''}
          ${fieldErr('description')}</div>
        <details class="vp-hint-text" data-vp-script${form.scriptOpen||form.script_hint?' open':''}><summary>Texte d’essai (facultatif)</summary>
          <div class="vp-field"><label for="vp_script">Texte d’essai</label>
            <textarea id="vp_script" name="script_hint" rows="2" maxlength="${esc(lim.script_hint_max_chars||2000)}"${described('script_hint')}${busy?' disabled':''}>${esc(form.script_hint||'')}</textarea>
            <p class="hint" id="vp_hint_script_hint">Une phrase typique que la voix aura à dire, pour guider sa création. Vide = aucun texte (${esc(lim.script_hint_max_chars||2000)} caractères au plus).</p>${fieldErr('script_hint')}</div>
        </details>
      <dl class="vp-facts vp-facts-small" aria-label="Coût et limites">
        ${fact('Création',esc(lim.creation_billed===false?'Gratuite':'Facturée'))}
        ${fact('Écoute','Facturée à la minute active de GPT-Live')}
        ${fact('Zero Data Retention',esc(lim.creation_zdr_compatible===false?'Création incompatible (refusée par OpenAI)':'Compatible'))}
        ${fact('Limite',esc(`${lim.max_prompt_voices_per_organization||100} voix par organisation OpenAI`))}
        ${fact('Suppression chez OpenAI',esc(lim.provider_delete===false?'Impossible : retirer ne fait que l’enlever de cette liste':'Possible'))}
      </dl>
        <div class="vp-form-actions">
          <button type="submit" class="action primary" data-vp-create${busy||serverBusy?' disabled':''}>${view.busy==='create'?'Création en cours':'Créer la voix'}</button>
          <button type="button" class="action" data-vp-create-close${view.busy==='create'?' disabled':''}>Fermer</button>
          ${serverBusy&&view.busy!=='create'?'<span class="hint">Une création est déjà en cours (autre fenêtre) : attendez sa fin.</span>':''}
        </div>
      </form></section>`;
  }

  /* Le corps (redessiné à chaque changement), hors régions vivantes. Pur : testé par node. */
  function bodyHtml(state,view){
    const v=view||{};
    if(!state)return v.error
      ?'<div class="vp-bar"><button type="button" class="linkish" data-vp-refresh>Relire l’état</button></div>'
      :'<p class="hint">Chargement des voix</p>';
    const custom=(state.custom||[]).map(p=>({id:p.id,name:p.name,description:p.description,kind:'custom'}));
    const builtin=(state.builtin||[]).map(id=>({id,name:titleCase(id),kind:'builtin'}));
    const builtinOpen=v.builtinOpen===undefined?!custom.length:v.builtinOpen;
    const customList=custom.length
      ?`<ul class="vp-list" aria-labelledby="vpCustomTitle">${custom.map(item=>voiceRow(state,v,item)).join('')}</ul>`
      :'<p class="hint vp-empty">Aucune voix originale pour l’instant.</p>';
    return `${currentHtml(state)}
      <div class="vp-group"><div class="vp-group-head"><h4 id="vpCustomTitle" tabindex="-1">Vos voix originales</h4><span class="hint">${custom.length} sur ${esc((state.limits||{}).max_prompt_voices_per_organization||100)} pour l’organisation</span></div>${customList}</div>
      <details class="vp-group vp-builtin" data-vp-builtin${builtinOpen?' open':''}><summary>Voix intégrées d’OpenAI (${builtin.length})</summary>
        <ul class="vp-list vp-list-builtin">${builtin.map(item=>voiceRow(state,v,item)).join('')}</ul></details>
      <div class="vp-bar">
        ${v.createOpen?'':`<button type="button" class="action" data-vp-create-open${v.busy?' disabled':''}>Créer une voix originale</button>`}
        <button type="button" class="linkish" data-vp-refresh${v.busy?' disabled':''}>Relire l’état</button>
      </div>
      ${v.createOpen?createHtml(state,v):''}`;
  }

  function errorHtml(error){
    if(!error)return '';
    const lines=(error.lines||[]).map(l=>`<div class="vp-err-line"><span class="vp-k">${esc(l.k)}</span> <span>${esc(l.v)}</span></div>`).join('');
    return `<strong class="vp-err-title">${esc(error.title)}</strong>${lines}`
      +(error.keyLink?`<button type="button" class="linkish" data-vp-open-keys>Ouvrir ${esc(keysPage())}</button>`:'');
  }

  /* La section entière ; les deux régions vivantes sont posées une fois par montage, puis seul leur contenu change. */
  function html(state,view){
    const v=view||{};
    return `<div class="vp" data-voice-profiles-view>
      <div class="vp-composition" data-vp-composition-slot></div>
      <div class="vp-live" id="voiceProfilesStatus" role="status" aria-live="polite">${pendingHtml(v)}${v.pending?'':esc(v.status||'')}</div>
      <div class="vp-live vp-error" id="voiceProfilesError" role="alert">${errorHtml(v.error)}</div>
      <div class="vp-body">${bodyHtml(state,v)}</div></div>`;
  }
  /* Attente : ce qui se passe, depuis combien de temps (compteur hors annonce), et l'échéance. */
  function pendingHtml(v){
    if(!v.pending)return '';
    return `<span class="vp-spin" aria-hidden="true"></span><span>${esc(v.pending)}</span> <span class="vp-elapsed" aria-hidden="true" data-vp-elapsed>${esc(v.elapsed||0)} s</span>`
      +(v.pendingNote?` <span class="hint">${esc(v.pendingNote)}</span>`:'');
  }

  /* Une requête bornée : `{ok, status, code, body, headers, blob?}` ; jamais d'exception pour un refus du serveur.
     Le corps d'une erreur de route est `{ok:false, error:{…}}` ; celui de `/api/settings` est une phrase, son code
     voyage dans l'en-tête `X-Jarvis-Error-Code`. */
  async function request(doFetch,waits,path,init,kind,opt){
    const controller=typeof AbortController==='function'?new AbortController():null;
    const timer=setTimeout(()=>{if(controller)controller.abort()},waits[kind]);
    try{
      const response=await doFetch(path,{...(init||{}),...(controller?{signal:controller.signal}:{})});
      const headerCode=response.headers&&response.headers.get?response.headers.get('X-Jarvis-Error-Code'):null;
      if(response.ok&&opt&&opt.blob){const blob=await response.blob();return {ok:true,status:response.status,blob,headers:response.headers}}
      const text=await response.text();let body=null;
      try{body=text?JSON.parse(text):null}catch(_e){body=null /* `/api/settings` répond en texte : gardé ci-dessous */}
      if(response.ok&&!(body&&body.ok===false))return {ok:true,status:response.status,body,headers:response.headers};
      const err=body&&typeof body.error==='object'&&body.error?body.error:{};
      return {ok:false,status:response.status,error:{code:err.code||headerCode||'',message:err.message||(body?'':text.trim()),
        detail:err.detail??null,provider_status:err.provider_status??null,provider_message:err.provider_message??null,status:response.status}};
    }catch(e){
      const timedOut=e&&e.name==='AbortError';
      return {ok:false,status:0,error:{code:timedOut?'page_timeout':'page_network',
        message:timedOut?`Aucune réponse après ${Math.round(waits[kind]/1000)} s : l’action n’est peut-être pas terminée. L’état a été relu.`:String(e&&e.message||e),status:0}};
    }finally{clearTimeout(timer)}
  }


  /* --- Composition de la voix en mode assistant (décision Human Q2 : retour arrière choisissable dans les réglages) ---
     Une seule implémentation, montée à deux endroits : en tête du bloc « Voix de Maestro » (Voix & transcription) et
     dans Avancé › Architecture & compatibilité. Les choix, libellés, descriptions, la valeur et le problème viennent du
     serveur (`assistant_containment.voice_composition`) ; le choix s'enregistre tout de suite par
     `POST /api/settings {"assistant_voice_composition": <id>}`, seul champ envoyé ; le serveur décide la bascule de Voice
     (`voice.switch`), que le contrôle dit. Deux boutons `aria-pressed` plutôt que des boutons radio : une flèche ne doit
     jamais enregistrer (ni redémarrer la voix) à chaque frappe. */
  function compositionHtml(setting,view){
    const s=setting||{},v=view||{},prefix=slug(v.idPrefix||'vc'),choices=s.choices||[];
    const current=choices.find(c=>c.id===s.value)||null,busy=!!v.busy;
    const buttons=choices.map(c=>`<button type="button" class="vc-opt" data-composition-choice="${esc(c.id)}" aria-pressed="${c.id===s.value?'true':'false'}"${busy?' disabled':''}>${esc(c.label)}</button>`).join('');
    const problem=s.problem?`<div class="notice bad" data-composition-problem><strong>Composition enregistrée illisible.</strong> ${esc(s.problem.message)}<div class="hint">Choisissez une composition : elle est enregistrée tout de suite.</div></div>`:'';
    const desc=current?`<p class="vc-desc" id="${prefix}_desc">${esc(current.description)}${current.live_model?` <span class="tag">${esc(current.live_model)}</span>`:''}</p>`:'';
    const sw=v.switchPending?'<div class="notice info" data-composition-restart>Bascule demandée : la voix de Maestro redémarre avec les réglages enregistrés.</div>':'';
    return `<fieldset class="vc" data-assistant-composition-group aria-describedby="${prefix}_desc ${prefix}_hint"><legend>Composition de la voix</legend>
      <div class="vc-seg" role="group" aria-label="Composition de la voix">${buttons}</div>${desc}${problem}
      <div class="vc-live" role="status" aria-live="polite" data-composition-status>${v.pending?`<span class="vp-spin" aria-hidden="true"></span><span>${esc(v.pending)}</span> <span class="vp-elapsed" aria-hidden="true" data-composition-elapsed>${esc(v.elapsed||0)} s</span>`:esc(v.status||'')}</div>
      <div class="vc-live vp-error" role="alert" data-composition-error>${errorHtml(v.error)}</div>${sw}
      <p class="hint" id="${prefix}_hint">Enregistré dès que vous choisissez. Simple et Front Brain restent verrouillés : en mode assistant, seul votre assistant Symphonia répond sur le fond.</p></fieldset>`;
  }

  /* `opts` : `fetch`, `setting()` (le réglage servi, relu à chaque rendu), `switchPending()` (bascule demandée selon les
     derniers réglages lus), `onSettings(data)` (la page garde les réglages renvoyés), `onSaved(choice)` (le bloc relit
     ses voix), `isCurrent()`, `idPrefix`, `log`, `waitMs`. Renvoie `{render, destroy, destroyed}`. */
  function createComposition(host,options){
    const opts=options||{};
    const doFetch=opts.fetch||((...args)=>root.fetch(...args));
    const log=opts.log||root.console;
    const waits={...WAIT_MS,...(opts.waitMs||{})};
    const view={busy:null,pending:'',elapsed:0,status:'',error:null,idPrefix:opts.idPrefix||'vc'};
    let dead=false,ticker=null;
    const alive=()=>!dead&&(!opts.isCurrent||opts.isCurrent());
    const setting=()=>(typeof opts.setting==='function'?opts.setting():null);
    function render(focus){
      if(!alive())return;
      const s=setting();
      if(!s){host.innerHTML='';return}
      const draw=()=>{host.innerHTML=compositionHtml(s,{...view,switchPending:typeof opts.switchPending==='function'&&opts.switchPending()});
        host.querySelectorAll('[data-composition-choice]').forEach(b=>b.addEventListener('click',()=>choose(b.dataset.compositionChoice)));
        host.querySelectorAll('[data-vp-open-keys]').forEach(b=>b.addEventListener('click',()=>{if(typeof opts.openKeys==='function')opts.openKeys()}))};
      const UI=root.JarvisSettingsUI;
      if(UI&&typeof UI.keepFocus==='function')UI.keepFocus(host,draw);else draw();
      if(focus){const el=host.querySelector(focus);if(el)el.focus({preventScroll:true})}
    }
    const focusOf=id=>`[data-composition-choice="${String(id).replace(/["\\]/g,'\\$&')}"]`;
    async function choose(id){
      const s=setting();
      if(view.busy||!s||id===s.value)return;
      const choice=(s.choices||[]).find(c=>c.id===id),label=choice?choice.label:id;
      view.busy=id;view.pending=`Enregistrement de « ${label} » en cours`;view.elapsed=0;view.status='';view.error=null;
      const started=Date.now();clearInterval(ticker);
      ticker=setInterval(()=>{if(!alive()){clearInterval(ticker);return}view.elapsed=Math.round((Date.now()-started)/1000);
        const el=host.querySelector('[data-composition-elapsed]');if(el)el.textContent=`${view.elapsed} s`},1000);
      render();
      const result=await request(doFetch,waits,ROUTES.settings,{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({assistant_voice_composition:id})},'composition');
      clearInterval(ticker);ticker=null;view.busy=null;view.pending='';
      if(dead)return;
      if(!result.ok){
        view.error=describeError(result.error,'composition');
        log.error('voice_composition_save_failed',{composition:id,code:view.error.code,status:result.status});
        render(focusOf(id));return;
      }
      if(typeof opts.onSettings==='function')opts.onSettings(result.body);
      const switching=!!(result.body&&result.body.voice&&result.body.voice.switch&&result.body.voice.switch.pending);
      log.info('voice_composition_saved',{composition:id,switching});
      view.status=switching?`« ${label} » enregistrée.`:`« ${label} » enregistrée : elle s’appliquera au prochain démarrage de la voix.`;
      render(focusOf(id));
      if(typeof opts.onSaved==='function')opts.onSaved(id);
    }
    return {render,get destroyed(){return dead},destroy(){dead=true;clearInterval(ticker);ticker=null}};
  }

  /* `opts` : `fetch` (celui de la page par défaut), `isCurrent()` (faux dès que la section est quittée),
     `onSettings(data)` (la page garde les réglages relus après un choix), `openKeys()` (ouvre la page des clés, section Fournisseurs),
     `log` (console par défaut), `state` (dernier état connu, montré pendant la relecture), `onState(state)`,
     `waitMs` (échéances, `WAIT_MS` par défaut). Renvoie `{load, destroy, destroyed, view}`. */
  function create(host,options){
    const opts=options||{};
    const doFetch=opts.fetch||((...args)=>root.fetch(...args));
    const log=opts.log||root.console;
    const waits={...WAIT_MS,...(opts.waitMs||{})};
    let dead=false,state=opts.state||null,ticker=null,ticket=0;
    const alive=()=>!dead&&(!opts.isCurrent||opts.isCurrent());
    const view={busy:null,target:null,pending:'',pendingNote:'',elapsed:0,status:'',error:null,createOpen:false,
      form:{name:'',description:'',script_hint:'',scriptOpen:false},fieldError:null,confirm:null,audio:null,builtinOpen:undefined};

    function render(focus){
      if(!alive())return;
      const UI=root.JarvisSettingsUI;
      const draw=()=>{
        const body=host.querySelector('.vp-body'),status=host.querySelector('#voiceProfilesStatus'),error=host.querySelector('#voiceProfilesError');
        if(!body||!status||!error){host.innerHTML=html(state,view);mountComposition();bind();return}
        /* L'extrait en cours de lecture survit au rendu : le même élément `<audio>` est remis à sa place. */
        const playing=host.querySelector('[data-vp-audio] audio');
        body.innerHTML=bodyHtml(state,view);
        const slot=host.querySelector('[data-vp-audio] audio');
        if(playing&&slot&&playing.getAttribute('src')===slot.getAttribute('src'))slot.replaceWith(playing);
        const nextStatus=pendingHtml(view)+(view.pending?'':esc(view.status||''));
        if(status.innerHTML!==nextStatus)status.innerHTML=nextStatus;
        const nextError=errorHtml(view.error);
        if(error.innerHTML!==nextError)error.innerHTML=nextError;
        bind();
      };
      if(UI&&typeof UI.keepFocus==='function')UI.keepFocus(host,draw);else draw();
      if(focus){const el=host.querySelector(focus);
        if(el){if(UI&&typeof UI.landFocus==='function')UI.landFocus(el,{scroll:true});else el.focus()}}
    }
    function on(selector,event,handler){host.querySelectorAll(selector).forEach(el=>el.addEventListener(event,e=>handler(el,e)))}
    function bind(){
      on('[data-vp-use]','click',el=>select(el.dataset.vpUse));
      on('[data-vp-listen]','click',el=>listen(el.dataset.vpListen));
      on('[data-vp-remove]','click',el=>{view.confirm=el.dataset.vpRemove;view.error=null;render(`[data-vp-remove-cancel]`)});
      on('[data-vp-remove-cancel]','click',()=>{const id=view.confirm;view.confirm=null;render(id?`[data-vp-remove="${cssEscape(id)}"]`:null)});
      on('[data-vp-remove-confirm]','click',el=>remove(el.dataset.vpRemoveConfirm));
      on('[data-vp-create-open]','click',()=>{view.createOpen=true;view.error=null;render('#vp_name')});
      on('[data-vp-create-close]','click',()=>{view.createOpen=false;view.fieldError=null;render('[data-vp-create-open]')});
      on('[data-vp-refresh]','click',()=>refresh({announce:true}).then(()=>render('[data-vp-refresh]')));
      on('[data-vp-open-keys]','click',()=>{if(typeof opts.openKeys==='function')opts.openKeys()});
      on('[data-vp-builtin]','toggle',el=>{view.builtinOpen=el.open});
      on('[data-vp-script]','toggle',el=>{view.form.scriptOpen=el.open});
      on('[data-vp-example]','click',()=>{
        const demo=(state&&state.demo)||{},form=host.querySelector('[data-vp-create-form]');
        readForm(form);view.form.description=demo.description||'';if(!view.form.name.trim())view.form.name=demo.name||'';
        render('#vp_description');
      });
      on('[data-vp-create-form]','submit',(el,e)=>{e.preventDefault();createVoice(el)});
      on('#vp_description','input',el=>{const count=host.querySelector('[data-vp-count]');if(count)count.textContent=String(el.value.length)});
      on('[data-vp-create-form] input, [data-vp-create-form] textarea','input',el=>{view.form[el.name]=el.value});
      const audio=host.querySelector('[data-vp-audio] audio');
      if(audio&&view.audio&&!view.audio.played){
        view.audio.played=true;
        /* L'écoute a été demandée par un clic : la lecture part seule ; un navigateur qui la refuse laisse les
           commandes de l'extrait, et le dit. */
        const played=audio.play();
        if(played&&typeof played.catch==='function')played.catch(e=>{
          log.info('voice_profiles_autoplay_blocked',{voice:view.audio&&view.audio.voice,reason:e&&e.name||''});
          if(!alive())return;view.status='Extrait prêt : appuyez sur lecture.';render();
        });
      }
    }
    function cssEscape(v){return root.CSS&&root.CSS.escape?root.CSS.escape(v):String(v).replace(/["\\]/g,'\\$&')}
    function readForm(form){
      if(!form)return;
      for(const name of ['name','description','script_hint']){const el=form.elements[name];if(el)view.form[name]=el.value}
    }

    const call=(path,init,kind,opt)=>request(doFetch,waits,path,init,kind,opt);
    /* Mode assistant : la composition en tête du bloc (`opts.composition()` rend le réglage servi, `null` hors de ce
       mode). Son emplacement est hors du corps redessiné : le contrôle garde son état entre deux rendus du bloc. Après
       un choix, les voix sont relues (« voix originales inactives » sous Continu). */
    let composition=null;
    function mountComposition(){
      const slot=host.querySelector('[data-vp-composition-slot]');
      if(composition){composition.destroy();composition=null}
      if(!slot||typeof opts.composition!=='function'||!opts.composition())return;
      composition=createComposition(slot,{fetch:doFetch,log,waitMs:opts.waitMs,idPrefix:'vpComposition',isCurrent:alive,
        setting:opts.composition,switchPending:opts.switchPending,onSettings:opts.onSettings,openKeys:opts.openKeys,
        onSaved:()=>{refresh()}});
      composition.render();
    }

    /* Une action : l'interface se fige, l'attente se dit et se compte ; l'issue se dit ; la main est toujours rendue. */
    function begin(kind,target,pending,note){
      const mine=++ticket;
      view.busy=kind;view.target=target;view.pending=pending;view.pendingNote=note||'';view.elapsed=0;view.status='';view.error=null;
      clearInterval(ticker);const started=Date.now();
      ticker=setInterval(()=>{
        if(!alive()){clearInterval(ticker);return}
        view.elapsed=Math.round((Date.now()-started)/1000);
        const el=host.querySelector('[data-vp-elapsed]');if(el)el.textContent=`${view.elapsed} s`;
      },1000);
      render();
      return mine;
    }
    function end(){clearInterval(ticker);ticker=null;view.busy=null;view.target=null;view.pending='';view.pendingNote=''}
    function fail(action,result,context){
      const error=describeError(result.error,action);
      log.error('voice_profiles_action_failed',{action,code:error.code,status:result.status,...(context||{})});
      view.error=error;
      return error;
    }

    async function refresh(options){
      const announce=options&&options.announce;
      if(announce){begin('read',null,'Relecture des voix en cours')}
      const result=await call(ROUTES.list,{headers:{Accept:'application/json'}},'read');
      if(dead)return null;
      if(announce)end();
      if(!result.ok){
        fail('read',result);
        if(alive())render();
        return null;
      }
      state=result.body;if(opts.onState)opts.onState(state);
      if(announce)view.status='État relu.';
      log.info('voice_profiles_loaded',{custom:(state.custom||[]).length,selected:chosen(state),runtime:!!state.runtime});
      render();
      if(composition)composition.render();  // la bascule demandée a pu changer (choix d'une voix)
      return state;
    }

    async function select(voice){
      if(view.busy)return;
      const name=voiceName(state,voice);
      const mine=begin('select',voice,`Choix de la voix « ${name} » en cours`);
      const result=await call(ROUTES.settings,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({live_voice:voice})},'select');
      if(dead||mine!==ticket)return;
      end();
      if(!result.ok){fail('select',result,{voice});await refresh();render(`[data-vp-use="${cssEscape(voice)}"]`);return}
      if(opts.onSettings)opts.onSettings(result.body);
      const switching=!!(result.body&&result.body.voice&&result.body.voice.switch&&result.body.voice.switch.pending);
      log.info('voice_profiles_selected',{voice,switching});
      await refresh();
      if(!alive())return;
      const usable=!(state&&state.composition&&state.composition.custom_voices_usable===false);
      view.status=switching?`Voix « ${name} » choisie : la voix de Maestro redémarre pour la prendre.`
        :usable?`Voix « ${name} » choisie : elle s’appliquera ${applyMoment(state)}.`
        :`Voix « ${name} » enregistrée : elle s’appliquera quand la voix repassera en Duplex GPT-Live.`;
      render(`[data-vp-listen="${cssEscape(voice)}"]`);
    }

    async function remove(voice){
      if(view.busy)return;
      const name=voiceName(state,voice);
      const mine=begin('remove',voice,`Retrait de « ${name} » en cours`);
      const result=await call(ROUTES.remove(voice),{method:'DELETE'},'remove');
      if(dead||mine!==ticket)return;
      end();view.confirm=null;
      if(!result.ok){fail('remove',result,{voice});await refresh();render(`[data-vp-remove="${cssEscape(voice)}"]`);return}
      log.info('voice_profiles_removed',{voice});
      await refresh();
      if(!alive())return;
      view.status=(result.body&&result.body.message)||`« ${name} » retirée de la liste.`;
      render('#vpCustomTitle');
    }

    async function listen(voice){
      if(view.busy)return;
      const name=voiceName(state,voice);
      /* Une écoute à la fois : l'extrait précédent s'arrête et sa mémoire est rendue. */
      dropAudio();
      const mine=begin('preview',voice,`Écoute de « ${name} » en préparation`,`Séance GPT-Live courte, ${Math.round(waits.preview/1000)} s au plus.`);
      const result=await call(ROUTES.preview(voice),{method:'POST'},'preview',{blob:true});
      if(dead){return}
      if(mine!==ticket)return;
      end();
      if(!result.ok){fail('preview',result,{voice});await refresh();render(`[data-vp-listen="${cssEscape(voice)}"]`);return}
      const seconds=result.headers&&result.headers.get?result.headers.get('X-Jarvis-Preview-Seconds'):null;
      const url=root.URL&&typeof root.URL.createObjectURL==='function'?root.URL.createObjectURL(result.blob):'';
      view.audio={voice,url,seconds:seconds?Number(seconds).toFixed(1):'',played:false};
      log.info('voice_profiles_preview_ready',{voice,seconds,stop:result.headers&&result.headers.get?result.headers.get('X-Jarvis-Preview-Stop'):null});
      view.status=`Extrait de « ${name} » prêt.`;
      await refresh();
      render(`[data-vp-audio] audio`);
    }
    function dropAudio(){
      const audio=host.querySelector('[data-vp-audio] audio');if(audio){try{audio.pause()}catch(_e){/* élément déjà détaché : rien à arrêter */}}
      if(view.audio&&view.audio.url&&root.URL&&typeof root.URL.revokeObjectURL==='function')root.URL.revokeObjectURL(view.audio.url);
      view.audio=null;
    }

    const FIELD_OF=code=>/^voice_name_/.test(code)?'name':/^voice_description_/.test(code)?'description':/^voice_script_hint_/.test(code)?'script_hint':null;
    async function createVoice(form){
      if(view.busy)return;
      readForm(form);
      const lim=(state&&state.limits)||{},f=view.form;
      const payload={name:f.name,description:f.description};
      if(f.script_hint.trim())payload.script_hint=f.script_hint;
      /* Garde locale des bornes servies (le serveur revalide) : une saisie vide ou trop courte ne part pas. */
      const local=!f.name.trim()?{field:'name',message:'Donnez un nom à la voix.'}
        :f.description.trim().length<(lim.description_min_chars||20)?{field:'description',message:`La description doit compter au moins ${lim.description_min_chars||20} caractères.`}:null;
      if(local){view.fieldError=local;view.error=null;view.status='';render(local.field==='name'?'#vp_name':'#vp_description');return}
      view.fieldError=null;
      const mine=begin('create',null,`Création de « ${f.name.trim()} » chez OpenAI en cours`,'La création continue même si vous quittez cette page.');
      const result=await call(ROUTES.create,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)},'create');
      if(dead||mine!==ticket)return;
      end();
      if(!result.ok){
        const error=fail('create',result);
        const field=FIELD_OF(error.code);
        if(field)view.fieldError={field,message:error.title+(result.error.message&&result.error.message!==error.title?` ${result.error.message}`:'')};
        await refresh();
        if(alive())render(field?(field==='name'?'#vp_name':field==='description'?'#vp_description':'#vp_script'):'[data-vp-create]');
        return;
      }
      const profile=result.body.profile||{},reused=result.body.reused===true;
      log.info('voice_profiles_created',{voice:profile.id,reused});
      view.createOpen=false;view.form={name:'',description:'',script_hint:'',scriptOpen:false};
      await refresh();
      if(!alive())return;
      view.status=reused?`Cette voix existait déjà (« ${profile.name} ») : aucune nouvelle voix n’a été créée chez OpenAI.`
        :`Voix « ${profile.name} » créée et ajoutée à la liste. Elle n’est pas encore utilisée : « Utiliser cette voix » pour la choisir.`;
      render(`[data-vp-use="${cssEscape(profile.id)}"]`);
    }

    async function load(){
      render();
      return refresh();
    }

    return {load,refresh,view,get state(){return state},get destroyed(){return dead},
      destroy(){dead=true;clearInterval(ticker);ticker=null;dropAudio();if(composition){composition.destroy();composition=null}}};
  }

  const exported=Object.freeze({html,bodyHtml,create,describeError,keysPage,compositionHtml,createComposition,ROUTES,WAIT_MS,MESSAGES});
  root.JarvisVoiceProfiles=exported;
  if(typeof module!=='undefined'&&module.exports)module.exports=exported;
})(typeof window!=='undefined'?window:globalThis);
