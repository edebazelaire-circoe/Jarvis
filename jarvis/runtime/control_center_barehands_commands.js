/* Bare Hands V1 — canal de commandes du cerveau vers la page (Slice 12).
   Décision 6 : le bouton d'interface **et la voix** activent/désactivent Bare
   Hands.

   Ce module est le dernier tronçon d'un chemin que le constat F1 de la Slice 00
   a établi : parole → cerveau (CLI Claude) → outil MCP → Control Center → page.
   Il ne comprend aucune parole et ne reconnaît aucune intention ; il reçoit un
   **nom de commande** déjà décidé et le remet à un point d'entrée.

   Trois règles le tiennent entier :

   - **Le même point d'entrée que le bouton.** `ENTRY_POINTS` ne nomme que des
     méthodes de `window.JarvisBarehands`, et `activate`/`sleep` sont exactement
     ce que la pastille « Actif » du contrôle de cycle de vie appelle
     (`setAwake`) — c'était l'interrupteur de l'onglet Expérimental jusqu'à la
     Slice 02, c'est le bouton à icône de main depuis. Rien n'est réimplanté
     ici : une seconde implantation de « réveiller » diverge le jour où l'une
     des deux change, et personne ne voit laquelle la voix a prise. Effet de
     bord mesurable du choix : la couture de cycle de vie republie après une
     commande vocale, parce que `setAwake` finit par `refreshPanel()`, dont
     `publishLifecycle()` est la première ligne — donc le bouton suit la voix
     même l'onglet fermé.
   - **On rapporte ce que la page constate, jamais ce qu'on a demandé.**
     Après l'appel, le cycle de vie est **relu** (`surface.lifecycle()`). Un
     `activate` qui n'aboutit pas à `active` est un refus, pas un succès :
     `setAwake` avale ses erreurs dans `view.error` et ne rejette jamais, donc
     l'état relu est la seule vérité disponible.
   - **Rien ne tourne quand Bare Hands est éteint.** La boucle n'existe que
     pendant que l'interrupteur est vrai *et* que l'onglet est visible. Elle
     n'a pas de minuterie : c'est un long-poll qui se rappelle lui-même, comme
     celui de la scène (`createSceneLoop.poll`). L'interrupteur arrive par
     `/api/status`, le seul battement déjà permanent de la page — la même
     couture que `JarvisScene.gate`.

   Insertion : `control_center.py` / `control_center.html`, APRÈS
   `control_center_barehands.js`, qui pose `window.JarvisBarehands`. Le bloc
   navigateur le lit au chargement et **refuse de s'installer** sans lui : servi
   trop tôt, le canal ne s'installe pas et la console dit pourquoi, à
   l'insertion et non trois clics plus tard. Le refus est **rattrapé ici**
   (`installJarvisBarehandsCommands`) parce que la page servie concatène tous
   ses modules dans une seule balise `<script>` : une levée qui remonterait
   emporterait la scène, la timeline et le Test Lab avec elle. Un test de page
   vérifie l'ordre (constat F3 de la Slice 00). */
(function(root){
  'use strict';

  /* Le vocabulaire, et **le seul endroit** qui sait ce qu'une commande
     déclenche. Le miroir Python (`jarvis/domain/barehands_command.py`) n'en
     tient que les noms : un test de parité compare les deux tables, si bien
     qu'une commande ajoutée d'un côté seulement tombe tout de suite.

     `targets` : les états que le cycle de vie a le droit de montrer **après**
     l'appel. C'est un **ensemble**, pas un état unique, et la QA de la Slice 12
     a payé la différence : `sleep()` ne fait rien hors d'`ACTIVE`, donc
     `deactivate` depuis `off` — l'état de **tout onglet fraîchement ouvert** —
     laissait `off`, ce qui ne valait pas `sleep` et devenait un refus
     `barehands_lifecycle_refused`, dont la phrase accuse la caméra. Personne
     n'avait touché la caméra : la main ne tournait simplement pas. « Ne pilote
     plus » est vrai en `sleep` **et** en `off` ; les deux sont donc des fins
     acceptables, et rien à faire se dit `duplicate`. `error` n'en est pas une :
     là, quelque chose est cassé, et c'est le seul cas où la phrase sur la
     caméra dit la vérité.

     Les parcours (Slices 08 et 09) n'ont pas de `targets` : leur critère de
     succès est une décision produit que personne n'a encore prise, et inventer
     « ouvert » ici serait exactement le faux succès que cette Slice existe pour
     empêcher — d'où `confirmed()` plus bas.

     **Quatre portes de `JarvisBarehands` sont délibérément absentes de cette
     table**, et leur absence est une décision, pas un oubli :
     `enable`/`disable` (l'interrupteur appartient à l'utilisateur ; l'éteindre
     par la voix retirerait au cerveau l'outil qui vient de servir), `settings`
     et `tool`. La QA de la Slice 07 a mesuré que `tool('scissors')` normalise
     vers `pointer`, enregistre, n'affiche rien et **rend un succès** : router
     « prends le surligneur » par cette porte ferait dire à JARVIS que c'est
     fait pendant que la main change d'outil pour un autre. La commande d'outil
     n'entrera dans cette table que quand elle pourra être vérifiée — soit en
     relisant l'outil effectivement appliqué, soit derrière une porte qui
     refuse un nom inconnu. */
  const ENTRY_POINTS=Object.freeze({
    activate:Object.freeze({method:'activate',targets:Object.freeze(['active'])}),
    deactivate:Object.freeze({method:'sleep',targets:Object.freeze(['sleep','off'])}),
    calibrate:Object.freeze({method:'calibrate',targets:null}),
    /* **Alias déprécié** (Slice 07B, READINESS §4). Le parcours de tutoriel
       n'existe plus ; le nom reste parce qu'il est miroité sous assertion de
       parité au chargement dans `jarvis/domain/barehands_command.py` et
       `jarvis/runtime/barehands_mcp.py`, et que le retirer serait une rupture
       coordonnée sur trois fichiers là où l'alias tient le contrat **et**
       l'exigence produit — une seule surface visible.

       **Cette table ne route pas l'alias.** Elle continue de nommer
       `JarvisBarehands.tutorial()`, qui existe et qui ouvre la calibration en
       le disant. Router `tutorial` vers `'calibrate'` ici aurait caché la
       dépréciation à tout appelant direct de la surface (console, page plus
       ancienne) et aurait mis la décision dans le transport, alors que ce qui
       s'ouvre est une affaire de page. Le canal ne sait toujours pas ce qu'une
       commande déclenche : il le **relit** dans la confirmation. */
    tutorial:Object.freeze({method:'tutorial',targets:null}),
    exit_overlay:Object.freeze({method:'exitOverlay',targets:null}),
    /* **Le Tester** (tâche adaptative, Slice 10) : la même porte que son
       bouton (`JarvisBarehands.benchmark()` → `startBenchmark`), qui ouvre
       l'écran d'accueil du test sans lancer de run. Un parcours, donc pas de
       `targets` : il confirme (`{ok:true}`, `already` s'il était ouvert) ou
       refuse avec le code de sa porte d'entrée (`FLOW_GATE_CODES`). */
    test:Object.freeze({method:'benchmark',targets:null}),
  });
  const COMMANDS=Object.freeze(Object.keys(ENTRY_POINTS));

  /* **Les commandes de calibration** (tâche adaptative, Slice 06, READINESS
     D1/D2). Une table à part, pas des lignes de plus dans `ENTRY_POINTS` : ce
     ne sont pas des parcours à confirmer ni des états de cycle de vie à
     relire, mais des appels à la séance de l'agent
     (`JarvisBarehands.calibrationAgent`) qui portent une **charge utile**
     validée par le serveur et rendent un **résultat structuré**. Miroir de
     `jarvis/domain/barehands_calibration.CALIBRATION_COMMANDS` (test de
     parité). Les cinq commandes d'avant ne changent pas d'un octet : pas de
     charge utile, pas de résultat, mêmes codes. */
  const CALIBRATION_ENTRY_POINTS=Object.freeze({
    calibration_status:'status',
    calibration_record_feedback:'recordFeedback',
    calibration_propose_hypothesis:'proposeHypothesis',
    calibration_prepare_trial:'prepareTrial',
    calibration_commit_proposal:'commitProposal',
    calibration_resolve_trial:'resolveTrial',
    calibration_rollback_trial:'rollbackTrial',
    calibration_accept_trial:'acceptTrial',
    calibration_rerun_exercise:'rerun',
    calibration_next_exercise:'next',
  });
  const CALIBRATION_COMMANDS=Object.freeze(Object.keys(CALIBRATION_ENTRY_POINTS));
  const CALIBRATION_INACTIVE='barehands_calibration_inactive';
  const CALIBRATION_REFUSED='barehands_calibration_refused';
  /* Le motif des codes précis du contrat qui voyagent dans `result.errors`
     (le serveur refuse le reçu sinon). */
  const ERROR_CODE=/^barehands_[a-z0-9_]{2,64}$/;
  const isCalibration=name=>Object.prototype.hasOwnProperty.call(CALIBRATION_ENTRY_POINTS,name);

  /* Codes de refus que la page a le droit d'émettre. Liste fermée, et le
     serveur refuse tout autre code (`barehands_bad_receipt`) : un canal qui
     recopierait n'importe quelle chaîne rendrait la trace aussi fiable que la
     page qui l'a inventée. */
  const FLOW_ABSENT='barehands_flow_absent';
  const FLOW_UNCONFIRMED='barehands_flow_unconfirmed';
  const LIFECYCLE_REFUSED='barehands_lifecycle_refused';
  const COMMAND_UNKNOWN='barehands_command_unknown';
  /* **Les refus des portes d'entrée des parcours** (Slice 10 adaptative) :
     `{ok:false, code, reason}` d'une porte de parcours voyage **tel quel**
     quand son code est dans cette liste fermée (miroir exact de
     `FLOW_GATE_CODES` du domaine Python, test de parité). Le cerveau peut
     alors dire la vraie cause (éteint, caméra, autre parcours ouvert…) au
     lieu de « ça n'a pas démarré ». Tout autre refus reste
     `barehands_flow_unconfirmed`. */
  const FLOW_GATE_CODES=Object.freeze(['barehands_flow_busy',
    'barehands_calibration_disabled','barehands_calibration_lifecycle_off','barehands_calibration_no_camera',
    'barehands_benchmark_unavailable','barehands_benchmark_lifecycle_off','barehands_benchmark_no_camera']);
  const PAGE_CODES=Object.freeze([FLOW_ABSENT,FLOW_UNCONFIRMED,LIFECYCLE_REFUSED,COMMAND_UNKNOWN,...FLOW_GATE_CODES]);
  /* Ceux d'une commande de calibration (`CALIBRATION_PAGE_CODES` du domaine). */
  const CALIBRATION_PAGE_CODES=Object.freeze([CALIBRATION_INACTIVE,CALIBRATION_REFUSED,FLOW_ABSENT,COMMAND_UNKNOWN]);
  /* Même borne que `MAX_REASON_CHARS` du domaine Python : couper ici plutôt
     qu'au serveur garde le reçu identique des deux côtés, donc ce que la page
     croit avoir dit est ce que le cerveau lit. */
  const REASON_MAX_CHARS=200;

  /* **Un appel qui ne lève pas n'est pas une preuve.** Mesuré ailleurs dans ce
     sous-système (QA de la Slice 07) : `JarvisBarehands.tool('scissors')`
     normalise silencieusement vers `pointer`, enregistre, n'affiche rien et
     rend un succès. Un canal qui lirait « pas d'exception = fait » relaierait
     ce mensonge à la voix.

     D'où la règle, valable pour tout point d'entrée sans état observable : le
     parcours doit **confirmer**, en résolvant `true` ou `{ok:true}`. Tout le
     reste — `undefined`, `null`, `false`, un objet muet — est un refus
     `barehands_flow_unconfirmed`. Les Slices 08 et 09 héritent de ce contrat :
     c'est le prix d'entrée pour être annoncé à l'utilisateur. */
  function confirmed(answer){return answer===true||!!(answer&&answer.ok===true)}

  const ROUTE='/api/barehands/commands';
  /* Même attente que le long-poll de la scène, pour la même raison : sous les
     délais d'inactivité des proxys locaux, et assez long pour qu'une fenêtre
     ouverte soit presque toujours **déjà** en attente quand une commande naît. */
  const POLL_WAIT_S=25;
  const POLL_TIMEOUT_MS=(POLL_WAIT_S+15)*1000;
  /* Le reçu ne doit pas survivre à l'échéance de la commande (3 s côté
     serveur) : au-delà, le serveur a déjà rendu `barehands_no_visible_page` et
     le reçu ne ferait que remplir la trace. */
  const RECEIPT_TIMEOUT_MS=5000;
  const BACKOFF_BASE_MS=1000;
  const BACKOFF_MAX_MS=30000;
  const COMMAND_ID=/^[A-Za-z0-9_-]{32,64}$/;

  function backoffDelay(failures,random){
    const step=Math.min(BACKOFF_MAX_MS,BACKOFF_BASE_MS*Math.pow(2,Math.max(0,failures-1)));
    return Math.round(step*(0.75+0.5*random()));
  }

  /* Une commande reçue est-elle utilisable telle quelle ? Même forme que
     `validRequest` du répondeur de capture : un identifiant hors forme est un
     bug de serveur, pas une commande à tenter. */
  function validCommand(command){
    return !!command&&typeof command==='object'&&typeof command.id==='string'&&COMMAND_ID.test(command.id)
      &&typeof command.name==='string'&&Number.isInteger(command.remaining_ms)&&command.remaining_ms>=0
      /* Charge utile : seulement pour une commande de calibration, et un objet. */
      &&(command.payload===undefined||(isCalibration(command.name)&&!!command.payload
        &&typeof command.payload==='object'&&!Array.isArray(command.payload)));
  }

  function messageOf(error){return String(error&&error.message||error||'')}

  /* Le canal : une boucle de long-poll, une remise, un reçu.

     `deps` : `request(url,{method,body,timeoutMs})` → `{status,body}` (ne rejette
     que sur une panne réseau) ; `surface()` → l'objet `window.JarvisBarehands`
     ou rien ; `now()` ; `sleep(ms)` ; `random()` ; `log(level,event,data)`. */
  function createCommandChannel(deps){
    const stats={polls:0,received:0,applied:0,duplicate:0,refused:0,failed:0,invalid:0,receiptFailed:0};
    let enabled=false,visible=true,running=false,failures=0,last='',resyncing=false;
    /* Le dernier reçu **en entier** — nom, issue, code, motif, cycle de vie
       relu et horodatage. `state().last` n'en porte que deux champs et garde
       sa forme : c'est un accesseur que des tests lisent, et l'élargir aurait
       été une modification là où un ajout suffisait. */
    let lastReceipt=null;

    const active=()=>enabled&&visible;
    const log=(level,event,data)=>{if(deps.log)deps.log(level,event,data||{})};
    /* **Où la main agit**, dans le reçu d'une commande de cycle de vie
       (contrat C4 de maestro-hands-welcome-open-pages, Slice 04) :
       `symphonia` quand Symphonia Desktop lit le flux de la main, sinon
       `control_center`. Relu **après** la commande, comme le cycle de vie, et
       chez celui qui le décide (`JarvisBarehandsRemote.target()`) ; absent ou
       illisible, le reçu n'en dit rien plutôt que d'en inventer un. C'est ce
       que la capacité `barehands` du PA rend (`{lifecycle, target}`). */
    const REMOTE_TARGETS=['symphonia','control_center'];
    function withTarget(receipt){
      if(typeof deps.target!=='function')return receipt;
      try{
        const target=deps.target();
        return REMOTE_TARGETS.includes(target)?{...receipt,target}:receipt;
      }catch(error){
        log('warn','barehands.command_target_unreadable',{error:messageOf(error)});
        return receipt;
      }
    }

    /* Ce que la page fait vraiment d'une commande. Rend le reçu, **toujours** :
       cette fonction ne rejette pas, parce qu'un reçu manquant laisse le
       cerveau attendre son échéance pour apprendre « personne », alors que la
       page savait déjà quoi répondre. */
    /* **Une commande de calibration** : la porte de la séance de l'agent,
       sa réponse `{ok, result}` / `{ok:false, code, errors}` traduite en
       reçu. Ne rejette pas, pour la même raison que `dispatch`. */
    async function dispatchCalibration(name,payload,surface,lifecycleOf){
      const agent=surface&&surface.calibrationAgent;
      const method=CALIBRATION_ENTRY_POINTS[name];
      if(!agent||typeof agent[method]!=='function')
        return {outcome:'refused',lifecycle:lifecycleOf(),code:FLOW_ABSENT,
          reason:`JarvisBarehands.calibrationAgent.${method} n'existe pas dans cette version`,result:null};
      let answer;
      try{answer=await agent[method](payload||{})}
      catch(error){
        return {outcome:'refused',lifecycle:lifecycleOf(),code:CALIBRATION_REFUSED,reason:messageOf(error).slice(0,REASON_MAX_CHARS),
          result:{errors:[{code:'barehands_calibration_page_error',message:messageOf(error).slice(0,200)}]}};
      }
      if(answer&&answer.ok===true)
        return {outcome:'applied',lifecycle:lifecycleOf(),code:null,reason:null,result:answer.result};
      const errors=(answer&&Array.isArray(answer.errors)?answer.errors:[]).slice(0,8).map(e=>({
        code:ERROR_CODE.test(String(e&&e.code))?String(e.code):CALIBRATION_REFUSED,
        message:String(e&&e.message||'').slice(0,200)}));
      const code=answer&&answer.code===CALIBRATION_INACTIVE?CALIBRATION_INACTIVE:CALIBRATION_REFUSED;
      return {outcome:'refused',lifecycle:lifecycleOf(),code,
        reason:(errors[0]?errors[0].message:'refusé sans motif').slice(0,REASON_MAX_CHARS),
        result:errors.length?{errors}:null};
    }

    async function dispatch(name,payload){
      const surface=deps.surface&&deps.surface();
      const spec=Object.prototype.hasOwnProperty.call(ENTRY_POINTS,name)?ENTRY_POINTS[name]:null;
      const lifecycleOf=()=>{
        try{
          const value=surface&&typeof surface.lifecycle==='function'?surface.lifecycle():null;
          return typeof value==='string'?value:'error';
        }catch(error){
          /* Relire l'état ne doit pas transformer un refus en panne muette :
             on rend `error`, qui est un état légal du contrat. */
          log('warn','barehands.command_lifecycle_unreadable',{error:messageOf(error)});
          return 'error';
        }
      };
      if(isCalibration(name))return dispatchCalibration(name,payload,surface,lifecycleOf);
      if(!spec)return {outcome:'refused',lifecycle:lifecycleOf(),code:COMMAND_UNKNOWN,
        reason:`la page ne connaît pas la commande ${name}`};
      if(!surface||typeof surface[spec.method]!=='function'){
        /* Le point d'entrée est absent de **cette** page, et c'est exactement
           ce que le cerveau doit entendre. Les trois parcours existent depuis
           les Slices 08 et 09 ; ce code ne reste donc atteignable que pour une
           page plus ancienne que ce JARVIS, ou pour un module qui ne s'est pas
           installé — ce que les strings du § 12 disent déjà. Le transport, lui,
           n'a pas changé d'une ligne pour les accueillir : c'est ce qu'il
           promettait. */
        return {outcome:'refused',lifecycle:lifecycleOf(),code:FLOW_ABSENT,
          reason:`JarvisBarehands.${spec.method} n'existe pas dans cette version`};
      }
      const before=lifecycleOf();
      let answer;
      try{
        answer=await surface[spec.method]();
      }catch(error){
        return {outcome:'refused',lifecycle:lifecycleOf(),code:LIFECYCLE_REFUSED,reason:messageOf(error)};
      }
      const after=lifecycleOf();
      if(!spec.targets){
        /* Pas d'état observable à relire : la seule preuve possible est une
           confirmation explicite du parcours. Sans elle, refus. */
        if(!confirmed(answer)){
          /* La porte a refusé **en le disant** : son code (liste fermée) et
             sa phrase, bornée, voyagent tels quels (Slice 10). */
          const gate=answer&&answer.ok===false&&FLOW_GATE_CODES.includes(answer.code)?answer.code:null;
          if(gate){
            const said=typeof answer.reason==='string'&&answer.reason.trim()?answer.reason.trim()
              :`JarvisBarehands.${spec.method} a refusé (${gate})`;
            return {outcome:'refused',lifecycle:after,code:gate,reason:said.slice(0,REASON_MAX_CHARS)};
          }
          return {outcome:'refused',lifecycle:after,code:FLOW_UNCONFIRMED,
            reason:`JarvisBarehands.${spec.method} n'a pas confirmé le démarrage`};
        }
        /* **`already` n'est pas `applied`.** Un parcours déjà à l'écran rend
           `{ok:true, already:true}` — et il a raison, l'état demandé est
           l'état obtenu. Mais le jeter faisait dire à JARVIS « je l'ai
           ouvert » à qui redemande devant une coque déjà ouverte : le même
           faux récit que « c'est fait » sur un état qui n'a pas bougé, pour
           lequel le vocabulaire `duplicate` existe déjà et que la branche
           d'en dessous applique depuis la Slice 12. Les parcours n'ont pas
           d'état relisible (`spec.targets` est nul), donc seule leur
           confirmation peut porter la distinction : elle la porte. */
        /* **Le parcours a le droit de dire ce qu'il a ouvert** (Slice 07B).
           `reason` ne portait jusqu'ici que la cause d'un refus ; un succès
           l'avait toujours nul. C'est devenu insuffisant le jour où une
           commande a cessé d'ouvrir ce que son nom annonce : `tutorial` ouvre
           la calibration, et un reçu muet ferait dire à JARVIS « j'ai lancé le
           tutoriel » devant une calibration — le faux récit exact que ce canal
           existe pour empêcher.

           Ce n'est pas une entorse à « on rapporte ce que la page constate » :
           la phrase vient du parcours lui-même et décrit **ce qu'il a fait**,
           pas ce qu'on lui a demandé. Le canal ne la fabrique pas et ne la
           complète pas ; il la recopie, bornée, ou n'en met aucune. Le domaine
           Python l'accepte déjà pour toute issue (`parse_receipt` ne réserve
           que `code` aux refus) : aucun contrat n'a eu à bouger pour ça. */
        const said=answer&&typeof answer.reason==='string'?answer.reason.trim():'';
        return {outcome:answer&&answer.already===true?'duplicate':'applied',
          lifecycle:after,code:null,reason:said?said.slice(0,REASON_MAX_CHARS):null};
      }
      if(spec.targets.indexOf(after)<0)
        return withTarget({outcome:'refused',lifecycle:after,code:LIFECYCLE_REFUSED,
          reason:`état ${after} au lieu de ${spec.targets.join(' ou ')}`});
      /* L'état est acceptable. Reste à dire si quelque chose a **changé** :
         c'est la seule différence entre « c'est fait » et « rien à faire », et
         l'utilisateur n'entend pas la même phrase. */
      return withTarget({outcome:before===after?'duplicate':'applied',lifecycle:after,code:null,reason:null});
    }

    async function sendReceipt(id,receipt){
      const answer=await deps.request(`${ROUTE}/${encodeURIComponent(id)}`,
        {method:'POST',body:JSON.stringify(receipt),timeoutMs:RECEIPT_TIMEOUT_MS});
      if(answer.status!==200){
        stats.receiptFailed++;
        const error=answer.body&&answer.body.error||{};
        /* Le reçu refusé n'est pas rattrapable (l'identifiant est à usage
           unique) : il est journalisé avec le code du serveur, et la boucle
           continue. Le cerveau, lui, apprendra l'échéance par son propre appel. */
        log('warn','barehands.receipt_refused',{command:id.slice(0,8),status:answer.status,
          code:String(error.code||''),message:String(error.message||'')});
      }
    }

    async function apply(command){
      if(!validCommand(command)){stats.invalid++;log('warn','barehands.command_invalid',{});return 'invalid'}
      const short=command.id.slice(0,8);
      stats.received++;
      log('info','barehands.command_received',{command:command.name,id:short,remaining_ms:command.remaining_ms});
      const started=deps.now();
      let receipt;
      try{
        receipt=await dispatch(command.name,command.payload);
      }catch(error){
        /* `dispatch` est écrit pour ne pas rejeter ; s'il rejetait quand même,
           le cerveau doit l'apprendre comme un refus décrit, pas comme un
           silence de trois secondes. */
        stats.failed++;
        receipt=isCalibration(command.name)
          ?{outcome:'refused',lifecycle:'error',code:CALIBRATION_REFUSED,reason:messageOf(error).slice(0,REASON_MAX_CHARS),result:null}
          :{outcome:'refused',lifecycle:'error',code:LIFECYCLE_REFUSED,reason:messageOf(error)};
      }
      stats[receipt.outcome==='refused'?'refused':receipt.outcome]++;
      last=`${command.name}:${receipt.outcome}`;
      log(receipt.outcome==='refused'?'warn':'info',
        receipt.outcome==='refused'?'barehands.command_refused':'barehands.command_applied',
        {command:command.name,id:short,outcome:receipt.outcome,lifecycle:receipt.lifecycle,
          code:receipt.code||'',ms:deps.now()-started});
      /* **Ce que la page a constaté, rendu à la page** (Slice 09, Issue R13).
         Le canal n'a pas de surface à lui et n'en aura pas : il *donne* son
         reçu à qui sait dessiner. Ajouté plutôt que greffé sur `state().last`,
         qui garde sa forme `"<commande>:<issue>"` — un accesseur dont on
         change la forme casse ses lecteurs, et la Slice 09 n'avait besoin que
         d'un dépôt. Une sortie qui lève ne doit pas manger le reçu : le
         cerveau attend, et il attend la vérité du transport, pas celle de
         l'écran. */
      lastReceipt={name:command.name,outcome:receipt.outcome,code:receipt.code||'',
        reason:receipt.reason||'',lifecycle:receipt.lifecycle,at:deps.now()};
      /* Une commande de calibration se montre par la séance elle-même (la
         ligne des commandes de repli, en mots d'utilisateur) : le reçu brut
         « calibration_status » n'a rien à dire à l'écran. */
      if(typeof deps.onReceipt==='function'&&!isCalibration(command.name)){
        try{deps.onReceipt({...lastReceipt})}
        catch(error){log('warn','barehands.receipt_sink_failed',{command:command.name,id:short,error:messageOf(error)})}
      }
      try{
        await sendReceipt(command.id,receipt);
      }catch(error){
        stats.receiptFailed++;
        log('error','barehands.receipt_failed',{command:command.name,id:short,error:messageOf(error)});
      }
      return receipt.outcome;
    }

    /* La séance de calibration que **cette** page tient (Slice 06 adaptative) :
       présentée au long-poll, elle est ce qui fait remettre les commandes
       `calibration_*` à cette page et à nulle autre. */
    const pollUrl=()=>{
      let session=null;
      try{session=typeof deps.calibrationSession==='function'?deps.calibrationSession():null}
      catch(error){log('warn','barehands.command_calibration_session_unreadable',{error:messageOf(error)})}
      return `${ROUTE}?wait_s=${POLL_WAIT_S}`
        +(typeof session==='string'&&session?`&calibration=${encodeURIComponent(session)}`:'');
    };
    async function once(){
      stats.polls++;
      const answer=await deps.request(pollUrl(),{timeoutMs:POLL_TIMEOUT_MS,poll:true});
      if(answer.status!==200){
        const error=answer.body&&answer.body.error||{};
        throw new Error(String(error.message||`HTTP ${answer.status}`));
      }
      const command=answer.body&&answer.body.command;
      if(command)await apply(command);
    }

    async function loop(){
      running=true;
      try{
        while(active()){
          try{
            await once();
            failures=0;
          }catch(error){
            /* Un long-poll coupé **exprès** (`resync`) n'est pas une panne : on
               repart tout de suite, avec la séance à jour. */
            if(resyncing){resyncing=false;log('info','barehands.command_poll_resynced',{});continue}
            failures++;
            log('warn','barehands.command_poll_failed',{error:messageOf(error),failures});
            const delay=backoffDelay(failures,deps.random||Math.random);
            await deps.sleep(delay);
          }
        }
      }finally{
        /* Relâché quoi qu'il arrive : sans ça, un `setEnabled(true)` après une
           sortie par exception ne relancerait jamais la boucle, et Bare Hands
           serait allumé avec un canal muet — la panne exacte qu'aucun écran ne
           montre. */
        running=false;
      }
    }

    /* **Une seule boucle, et une seule condition d'arrêt : la porte elle-même.**

       Une première version comptait les générations pour faire sortir la
       boucle à la fermeture. C'était à la fois redondant — `while(active())`
       suffit — et faux : fermer puis rouvrir la porte pendant que la boucle
       est garée sur un long-poll incrémentait deux fois le compteur, si bien
       que la boucle sortait à sa reprise **alors que la porte était rouverte**,
       et que `running` valait encore vrai au moment de rouvrir, donc personne
       ne la relançait. Bare Hands allumé, canal muet, rien à l'écran pour le
       dire : exactement la panne que cette Slice doit rendre impossible.

       `running` seul empêche deux boucles ; `active()` seul les arrête. Une
       boucle garée sort au plus tard à la fin de son long-poll (25 s côté
       serveur), ce qui est la même latence qu'un onglet qui se recharge. */
    function evaluate(){
      if(!active()||running)return;
      /* Volontairement non attendu : la boucle vit aussi longtemps que la
         porte est ouverte, et `evaluate` est appelé depuis `/api/status`. */
      loop().catch(error=>log('error','barehands.command_loop_failed',{error:messageOf(error)}));
    }

    return {
      setEnabled(value){const next=!!value;if(next===enabled)return;enabled=next;evaluate()},
      setVisible(value){const next=!!value;if(next===visible)return;visible=next;evaluate()},
      /* **La séance de calibration a changé** (tenue ou lâchée) : le long-poll
         en cours a été ouvert sans elle — il est coupé pour repartir aussitôt
         avec elle, sans quoi une commande `calibration_*` attendrait jusqu'à
         25 s une page qui ne la demande pas. */
      resync(){
        if(!running||typeof deps.abort!=='function')return false;
        resyncing=true;
        try{deps.abort()}catch(error){resyncing=false;log('warn','barehands.command_resync_failed',{error:messageOf(error)});return false}
        return true;
      },
      /* Exposés pour les tests et pour `JarvisBarehands.adapters` : ce que le
         canal a vraiment fait, jamais ce qu'on lui a demandé. */
      apply,dispatch,
      state(){return {enabled,visible,running,failures,last}},
      /* Le dernier reçu en entier, pour l'écran de la Slice 09. `null` tant
         qu'aucune commande n'est passée : « jamais » et « la dernière a
         échoué » ne se dessinent pas pareil. */
      last(){return lastReceipt?{...lastReceipt}:null},
      stats(){return {...stats}},
    };
  }

  const api=Object.freeze({ENTRY_POINTS,COMMANDS,PAGE_CODES,FLOW_GATE_CODES,CALIBRATION_ENTRY_POINTS,CALIBRATION_COMMANDS,
    CALIBRATION_PAGE_CODES,confirmed,ROUTE,POLL_WAIT_S,POLL_TIMEOUT_MS,
    RECEIPT_TIMEOUT_MS,BACKOFF_BASE_MS,BACKOFF_MAX_MS,backoffDelay,validCommand,createCommandChannel});
  root.JarvisBarehandsCommands=api;
  /* Exécution par les tests (node) ; dans la page, `module` n'existe pas. */
  if(typeof module!=='undefined'&&module.exports)module.exports=api;

  if(typeof window==='undefined'||typeof document==='undefined')return;

  function installJarvisBarehandsCommands(){
    if(!window.JarvisBarehands)
      throw new Error('JarvisBarehandsCommands : control_center_barehands.js doit être inséré avant ce module');

    let pollController=null;
    async function request(url,options){
      const init=Object.assign({cache:'no-store'},options||{});
      const controller=new AbortController();
      const poll=!!init.poll;delete init.poll;
      if(poll)pollController=controller;
      const deadline=window.setTimeout(()=>controller.abort(),init.timeoutMs||POLL_TIMEOUT_MS);
      delete init.timeoutMs;
      init.signal=controller.signal;
      if(init.body)init.headers=Object.assign({'Content-Type':'application/json'},init.headers||{});
      try{
        const response=await fetch(url,init);
        const text=await response.text();
        let body=null;
        try{body=text?JSON.parse(text):null}catch(_error){body=null}
        return {status:response.status,body};
      }finally{
        window.clearTimeout(deadline);
        if(poll&&pollController===controller)pollController=null;
      }
    }

    const channel=createCommandChannel({
      calibrationSession:()=>{
        const agent=window.JarvisBarehands&&window.JarvisBarehands.calibrationAgent;
        return agent&&typeof agent.session==='function'?agent.session():null;
      },
      abort:()=>{if(pollController)pollController.abort()},
      request,
      surface:()=>window.JarvisBarehands,
      /* Où la main agit (contrat C4) : lu à l'appel, le module du flux est
         inséré après celui-ci. */
      target:()=>{const remote=window.JarvisBarehandsRemote;
        return remote&&typeof remote.target==='function'?remote.target():null},
      now:()=>Date.now(),
      sleep:ms=>new Promise(resolve=>window.setTimeout(resolve,ms)),
      random:Math.random,
      /* **Le reçu atteint l'écran** (Slice 09). Le canal ne dessine rien : il
         le remet à la surface Bare Hands, qui décide où ça se voit (coque,
         toast, panneau). Lu au moment de l'appel plutôt que capturé à
         l'installation — la surface est gelée, mais la lire tard garde ce
         module indifférent à l'ordre dans lequel les deux sont insérés. */
      onReceipt:entry=>{
        const surface=window.JarvisBarehands;
        if(surface&&surface.voice&&typeof surface.voice.record==='function')surface.voice.record(entry);
      },
      log:(level,event,data)=>{
        const line=`[barehands] ${event} ${JSON.stringify(data)}`;
        if(level==='error')console.error(line);
        else if(level==='warn')console.warn(line);
        else console.info(line);
      },
    });
    document.addEventListener('visibilitychange',()=>channel.setVisible(document.visibilityState!=='hidden'));
    channel.setVisible(document.visibilityState!=='hidden');
    /* L'interrupteur arrive par `/api/status`, appelé par `refreshStatus` de
       la page : aucune minuterie de plus, et le canal suit l'interrupteur à la
       seconde, comme le rendu de la scène. */
    window.JarvisBarehandsCommandChannel=Object.freeze({
      gate(barehands){channel.setEnabled(!!(barehands&&barehands.enabled===true))},
      /* Statut perdu : on ne **suppose pas** que Bare Hands est resté allumé.
         Fermer le canal est le choix sûr ; il rouvre au premier statut lu. */
      statusLost(){channel.setEnabled(false)},
      state:channel.state,stats:channel.stats,last:channel.last,resync:channel.resync,
    });
  }

  /* **La levée reste, mais elle ne sort pas d'ici.** La page servie n'a qu'**une
     seule** balise `<script>` : les cinq modules Bare Hands, la scène, la
     timeline, le Test Lab et ~2500 lignes de logique de page y sont concaténés.
     Une levée non rattrapée au chargement d'un module y avorte donc tout ce qui
     suit — la QA de la Slice 12 l'a relevé — alors que sous node, où chaque
     module est un `require()` séparé, elle ne tuait que le module. L'intention
     (casser à l'insertion, pas trois clics plus tard) est juste ; son rayon ne
     l'était pas. Rattrapée ici, la panne garde sa portée : ce canal ne
     s'installe pas, le reste de la page vit, et la console porte la cause. */
  try{
    installJarvisBarehandsCommands();
  }catch(error){
    console.error('[barehands] barehands.command_channel_not_installed '
      +JSON.stringify({error:String(error&&error.message||error)}));
  }
})(typeof window!=='undefined'?window:globalThis);
