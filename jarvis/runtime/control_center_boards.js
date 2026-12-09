/* Boards — la carte Board du bas-gauche (handoff jarvis-board-session-context-runtime,
   Slice 06 ; déplacée du haut-gauche par la Slice 02 de
   jarvis-board-ui-wheel-dossier-refactor, D04).

   Contrat : `docs/boards.md`. Un Board est l'espace de travail durable ; une
   Session est la conversation en cours avec Jarvis. Ce module montre **en
   permanence**, dans une carte compacte du coin bas-gauche, le **type** du Board
   actif (Assistant / Présentation / Réunion, icône et accent, Réunion dite
   « prévue » : D24) et son **titre**, et ouvre un panneau simple : liste des
   Boards (l'actif marqué), bascule au clic, création (type choisi à la création,
   fixé ensuite : D02), renommage, archivage, et « Nouvelle session ». C'est
   la seule entrée quotidienne de navigation entre Boards (D04, D05).

   **Présence de la voix (Slice 02, retour critique déplacé).** La carte porte
   aussi la ligne de séance PRESENTATION que Voice rapporte (`/api/status.
   presentation` : « Refusé par la voix », séance sourde, entrée ratée,
   écoute) tant que le mode en vigueur est PRESENTATION — un Board Présentation,
   ou une lecture du Studio sur n'importe quel Board. Elle vivait dans le
   contrôle de mode d'interaction, retiré avec son sélecteur (D03) ; la logique
   pure (`presenceOf`, `freshReport`) est reprise telle quelle. Pendant une
   lecture montrée dans Variantes, la carte reste vivante et dessinée au-dessus
   (`data-keep-live="run"`, rangs du registre).

   **Navigateur rapide** (handoff jarvis-board-memory-workspace-inspector,
   Slice 08). Le même panneau, pas un second sélecteur : chaque ligne dit le
   type du Board (`board_kind`) et sa dernière ouverture (lue sur le
   serveur), un filtre « En service / Archivés » montre les archivés à part
   (lisibles, jamais ouvrables), le type se choisit à la création et ne change
   plus (D02 : seul le titre se modifie, `PATCH /api/boards/{id}`), et « Inspecter » ouvre le
   gestionnaire profond (`WSP`, `window.JarvisWorkspace.openBoard`) sur ce
   Board. L'inspection profonde (mémoire, Sessions, artefacts) reste là-bas.

   **Routes.** Uniquement celles du Control Center (`/api/boards*`,
   `/api/sessions*`, `jarvis/runtime/board_routes.py`), jamais MCP ni Core en
   direct. Ce sont les mêmes que les outils `jarvis-workspace` (parité UI/MCP).
   La présence de la voix n'a aucune route : elle arrive dans le statut.

   **Aucune peinture optimiste.** Le Board actif affiché vient **toujours** du
   bloc `boards` de `GET /api/status` (sondé chaque seconde par la page, porte
   `gate`) ou de la liste relue après une action. Un clic ne marque rien comme
   actif : il part en requête, montre son attente, puis relit le serveur. Un
   échec n'a donc rien à défaire — « revenir à la vérité du serveur » est
   structurel : on relit, et c'est la relecture qui peint.

   **RÈGLE ZÉRO.** Une bascule peut durer plusieurs secondes (Core active
   l'agent du Board cible, jusqu'à 60 s côté hôte). Pendant toute attente : le
   bouton et la ligne disent ce qui se passe, avec un compteur vivant et une
   barre qui bouge ; toute autre action est bloquée (pas de double envoi) ; et
   l'attente a une **échéance** au-delà de laquelle le contrôle rend la main,
   dit combien de temps il a attendu, et relit le serveur.

   **Emplacements.** Deux, déclarés dans `control_center.html` pour que leurs
   rangs vivent au registre d'empilement : `#boardsHud` (la carte, au bas du
   bord gauche ; ce module en pose la place, partagée avec Bare Hands et les
   notes de la scène, voir `GEO`) et `#boardsPanel` (le sélecteur : un voile
   plein écran, flouté, par-dessus la scène ; un écran à la fois — la grille
   des Boards, puis la création en deux temps, le type puis le titre). Ce module refuse de s'installer si l'un
   manque, sous un nom cherchable, et ce refus est rattrapé : la page concatène
   tous ses modules dans un seul `<script>`. */
(function(root){
  'use strict';

  const DOM=Object.freeze({
    hostId:'boardsHud',
    panelId:'boardsPanel',
    styleId:'boardsStyle',
    triggerId:'boardsButton',
    titleId:'boardsTitle',
    subId:'boardsSub',
    /* Le type du Board actif, en tête de la carte (Slice 02). */
    kindId:'boardsKind',
    /* La séance PRESENTATION que Voice rapporte, et sa région vivante. */
    presenceId:'boardsPresence',
    presenceAnnounceId:'boardsPresenceAnnounce',
    headingId:'boardsHeading',
    closeId:'boardsClose',
    noteId:'boardsNote',
    listId:'boardsList',
    createInputId:'boardsCreateTitle',
    createButtonId:'boardsCreate',
    createErrorId:'boardsCreateError',
    createKindId:'boardsCreateKind',
    /* Ce qu'un type « prévu » fait vraiment, dit au moment du choix (D24). */
    createKindHintId:'boardsCreateKindHint',
    filterId:'boardsFilter',
    filterAttribute:'data-bd-filter',
    sessionLineId:'boardsSessionLine',
    newSessionId:'boardsNewSession',
    announceId:'boardsAnnounce',
    boardAttribute:'data-board-id',
    actionAttribute:'data-bd-action',
    toneAttribute:'data-bd-tone',
    busyAttribute:'data-bd-busy',
    kindAttribute:'data-bd-kind',
    presenceAttribute:'data-bd-presence',
    /* Le sélecteur plein écran : l'écran montré (`browse`, `kind`, `name`), le retour,
       l'orbe « Nouveau Board » et les orbes du type à la création. */
    screenAttribute:'data-bd-screen',
    backId:'boardsBack',
    newBoardId:'boardsNewBoard',
    createKindPickId:'boardsCreateKindPick',
    /* Édition produit (Slice 08 presentation-edition) : la ligne d'état des types (lecture, refus, « bientôt ») et
       sa reprise, sous les orbes du type. */
    kindNoteId:'boardsKindNote',
    kindRetryId:'boardsKindRetry',
    availAttribute:'data-bd-avail',
  });

  /* Borne du titre : celle du contrat (`docs/boards.md` › Values › Board). */
  const TITLE_MAX=120;
  /* Séparateurs de ligne Unicode, refusés comme les sauts de ligne. */
  const LINE_BREAKS=[String.fromCharCode(0x2028),String.fromCharCode(0x2029)];

  /* Échéances client, par action. Une bascule et une nouvelle Session
     passent par le relais du Control Center, qui attend Core jusqu'à
     `CORE_TRANSITION_TIMEOUT_S` = 150 s (`jarvis/runtime/core_sessions.py` :
     activation de l'agent par l'hôte, 60 s, puis sa restauration éventuelle) :
     le client attend **plus** longtemps que le relais, 165 s, sinon il
     annoncerait un échec pendant que Core valide encore (QA 06/07, point 1).
     Le reste est une écriture SQLite. */
  const DEADLINE_MS=Object.freeze({
    switch:165000,new_session:165000,create:15000,update:15000,archive:15000,list:15000});

  /* Type d'un Board (`BoardKind`, `docs/boards.md` › *Board type*), mots
     identiques à ceux du gestionnaire profond (`JarvisWorkspaceCore.BOARD_KINDS`,
     épinglé par `test_boards_hud_js`). L'ordre est celui du sélecteur. Une
     valeur inconnue s'affiche telle quelle, jamais maquillée. */
  const BOARD_KINDS=Object.freeze({assistant:'Assistant',presentation:'Présentation',meeting:'Réunion'});
  const DEFAULT_KIND='assistant';

  /* Un type dont le comportement dédié n'existe pas encore (D24) : le Board
     s'ouvre et se comporte en Assistant (Core le trace `meeting_planned`). La
     carte, la liste et le choix du type à la création le **disent à l'écran** :
     un Board Réunion qui se tairait sur ce point ferait croire à un mode
     réunion qui n'existe pas (QA 01a). */
  const PLANNED=Object.freeze({
    meeting:Object.freeze({tag:'prévu',short:'Agit en Assistant',
      said:'Comportement Réunion prévu : ce Board se comporte en Assistant pour l’instant.'}),
  });

  /* Issue inconnue (échéance client, ou 504 `core_transition_timeout` du
     relais) d'une bascule ou d'une nouvelle Session : on relit le serveur
     toutes les `EVERY_MS` jusqu'à savoir. « N'a pas eu lieu » n'est dit
     qu'après `SETTLE_MS` d'état relu et inchangé ; au-delà de `MAX_MS` sans
     lecture possible, l'issue reste inconnue et c'est dit. Jamais
     d'invitation à recommencer tant que l'action peut encore aboutir. */
  const VERIFY=Object.freeze({EVERY_MS:2000,SETTLE_MS:20000,MAX_MS:90000});
  const VERIFIABLE=new Set(['switch','new_session']);

  const PATH=Object.freeze({
    /* Archivés compris : un seul aller-retour nourrit les deux filtres et
       leurs comptes. */
    list:'/api/boards?include_archived=true',
    create:'/api/boards',
    switch:'/api/boards/switch',
    session:'/api/sessions/current',
    newSession:'/api/sessions/new',
    board:id=>`/api/boards/${encodeURIComponent(id)}`,
    archive:id=>`/api/boards/${encodeURIComponent(id)}/archive`,
  });

  /* Les codes stables (`BoardErrorCode`, et ceux du relais du Control
     Center) traduits pour l'écran. Le message de Core reste visible à côté,
     en détail : on ne remplace jamais la vraie cause par une phrase générique. */
  const REFUSAL=Object.freeze({
    board_not_found:'Ce Board n’existe plus : il a été archivé ou retiré ailleurs.',
    board_archived:'Ce Board est archivé : il ne peut plus être ouvert ni modifié.',
    board_is_active:'Le Board actif ne peut pas être archivé. Basculez d’abord sur un autre Board.',
    session_closed:'La session a changé entre-temps (autre onglet, voix ou redémarrage). Rien n’a été fait ; l’affichage a été relu.',
    session_not_found:'Aucune session ouverte : Core n’a pas encore démarré sa session.',
    binding_conflict:'Une autre bascule est en cours. Réessayez dans un instant.',
    binding_not_found:'La liaison du Board actif est introuvable côté Core.',
    brain_not_foreground:'Ce Board n’a pas la parole.',
    invalid_title:'Titre refusé : 1 à 120 caractères, sur une seule ligne.',
    context_summary_too_long:'Le résumé du Board dépasse 1 500 caractères.',
    invalid_board:'Demande refusée par Core : Board invalide.',
    invalid_session:'Demande refusée par Core : session invalide.',
    invalid_binding:'Demande refusée par Core : liaison invalide.',
    invalid_request:'Demande mal formée, refusée par le Control Center.',
    board_activation_failed:'L’agent du Board n’a pas pu démarrer. Rien n’a changé : le Board précédent reste actif.',
    board_switch_rolled_back:'La bascule a échoué en cours de route et a été annulée. Le Board précédent reste actif.',
    board_kind_immutable:'Le type d’un Board est fixé à sa création. Créez un autre Board pour un autre type.',
    // Édition produit (docs/product-edition.md) : type exclu de cette édition, création ou bascule refusée.
    board_kind_unavailable:'Ce type de Board n’est pas disponible dans cette édition. Rien n’a changé.',
    board_store_unreadable:'Le stockage des Boards est illisible.',
    board_store_failed:'Le stockage des Boards est indisponible.',
    core_unreachable:'Core ne répond pas. Rien n’a changé.',
    core_unavailable:'Core n’est pas prêt. Rien n’a changé.',
    core_transition_timeout:'Core n’a pas confirmé à temps : le résultat est inconnu. Vérification en cours, ne recommencez pas.',
    core_unconfigured:'Ce Control Center ne connaît pas Core : les Boards sont indisponibles.',
    core_boards_unsupported:'Ce Core ne gère pas encore les Boards.',
    network:'Le Control Center ne répond pas.',
  });

  /* Ce que chaque action dit pendant son attente. */
  const WAITING=Object.freeze({
    switch:'Bascule…',
    new_session:'Nouvelle session…',
    create:'Création…',
    update:'Enregistrement…',
    archive:'Archivage…',
  });

  const ROW_WAITING=Object.freeze({switch:'Bascule',update:'Enregistrement',archive:'Archivage'});

  /* L'état « indisponible » du bouton, en mots : le code reste en détail
     (infobulle), jamais comme texte principal (QA 06/07, point 9). */
  const UNAVAILABLE=Object.freeze({
    core_unreachable:'Core ne répond pas',core_unconfigured:'Core non configuré',
    core_boards_unsupported:'Core sans Boards',core_unavailable:'Core pas prêt'});
  const VERIFYING='Résultat inconnu, vérification…';

  /* Pendant une lecture montrée dans Variantes (`html.jvx-run`), la carte et son panneau sont
     dessinés au-dessus du Studio (9150), mais la confirmation de la page (`.cdialog-back`, 85) et
     le gestionnaire Sessions & Boards (`.wsp`, 55) restent dessous, invisibles : une action qui
     les ouvrirait rendrait la page inerte sans rien montrer (QA Slice 02, B1). Ces actions
     — Archiver, Nouvelle session, Inspecter — sont donc éteintes le temps de la lecture, et le
     disent ; la bascule, la création et le renommage n'ouvrent aucune couche et restent permis. */
  const RUN_BLOCKED='Indisponible pendant la lecture : arrêtez la présentation dans Variantes, puis réessayez.';
  const ARCHIVE_ACTIVE_REASON='Le Board actif ne peut pas être archivé : basculez d’abord sur un autre Board.';
  const NEW_SESSION_HINT='Nouvelle conversation avec Maestro sur ce Board. Le Board, ses tâches et le travail en cours sont conservés.';
  const ARCHIVED_HINT='Archivés : lisibles dans le gestionnaire Sessions & Boards, ils ne s’ouvrent plus.';
  const INSPECT_MISSING='Le gestionnaire Sessions & Boards n’est pas installé : ouvrez Sessions & Boards depuis le dock (WSP).';

  const isObject=value=>!!value&&typeof value==='object'&&!Array.isArray(value);
  const text=value=>value===undefined||value===null?'':String(value);

  /* ------------------------------------------------ logique pure (testée) */

  /* Un titre tel que le contrat l'accepte : non vide une fois rogné, 120
     caractères au plus (comptés en points de code, comme Python), une seule
     ligne imprimable. Les espaces autour sont rognés **avant** l'envoi : Core
     les refuserait, et l'utilisateur ne les voit pas. */
  function validateTitle(raw){
    const value=text(raw).trim();
    if(!value)return {ok:false,value,error:'Donnez un titre au Board.'};
    const length=[...value].length;
    if(length>TITLE_MAX)return {ok:false,value,error:`Titre trop long : ${length} caractères sur ${TITLE_MAX}.`};
    // eslint-disable-next-line no-control-regex
    if(/[\u0000-\u001f\u007f-\u009f]/.test(value)||LINE_BREAKS.some(c=>value.includes(c)))
      return {ok:false,value,error:'Le titre doit tenir sur une seule ligne, sans caractère de contrôle.'};
    return {ok:true,value,error:''};
  }

  /* Le refus d'une requête, lu dans l'erreur que lève la porte réseau `api`
     de la page (`status`, `code`, `message` — l'enveloppe `{error:{code,
     message}}` des routes Boards y est dépliée). */
  function refusalOf(error){
    const status=error&&typeof error.status==='number'?error.status:null;
    const detail=text(error&&error.message);
    let code=text(error&&error.code);
    if(!code)code=status?`http_${status}`:'network';
    const known=REFUSAL[code];
    return Object.freeze({code,status,detail,
      text:known||(detail?`Échec : ${detail}`:`Échec (${code}).`)});
  }

  /* Le Board actif : le bloc de statut d'abord (1 Hz, le plus frais), la liste
     relue ensuite. */
  function activeIdOf(block,listing){
    if(isObject(block)&&isObject(block.active)&&block.active.board_id)return String(block.active.board_id);
    if(isObject(listing)&&listing.active_board_id)return String(listing.active_board_id);
    return null;
  }

  /* Boards dont un agent travaille encore en arrière-plan. */
  function workingIdsOf(block){
    const ids=new Set();
    if(!isObject(block)||!Array.isArray(block.bindings))return ids;
    for(const row of block.bindings)
      if(isObject(row)&&row.lifecycle==='background_running'&&row.board_id)ids.add(String(row.board_id));
    return ids;
  }

  /* Ce que la carte montre. Quatre tons :
     - `ready` : le Board actif, confirmé par le dernier statut ;
     - `pending` : une bascule ou une nouvelle Session est en vol ;
     - `unavailable` : Core n'a pas de Boards, ou ne répond pas ;
     - `unknown` : le sondage de statut lui-même est tombé.
     `eyebrow` est la ligne du type, en tête de la carte ; `kind` est vide quand
     le type n'est pas connu (bascule vers un Board pas encore listé, statut
     perdu, Core indisponible) : la carte ne prétend alors aucun type. */
  function triggerViewOf(block,pending,seconds){
    const secs=Math.max(0,Math.floor(seconds||0));
    const verifying=!!(pending&&pending.verifying);
    const typed=(raw,extra)=>{
      const k=raw?kindOf(raw):null;
      return Object.assign({kind:k?k.kind:'',kindLabel:k?k.label:'',planned:k?k.planned:null,
        eyebrow:k?`${k.label}${k.planned?` · ${k.planned.tag}`:''}`:'Board'},extra);
    };
    if(pending&&pending.kind==='switch')
      return typed(text(pending.boardKind),{tone:'pending',title:text(pending.title),
        sub:verifying?`Vérification · ${secs} s`:`Bascule · ${secs} s`});
    if(block===null||block===undefined)
      return typed('',{tone:'unknown',title:'Inconnu',sub:'Statut perdu'});
    const active=isObject(block.active)?block.active:null;
    if(pending&&pending.kind==='new_session')
      return typed(active?text(active.board_kind)||DEFAULT_KIND:'',{tone:'pending',title:text(active&&active.title)||'Board',
        sub:verifying?`Vérification · ${secs} s`:`Nouvelle session · ${secs} s`});
    if(!block.available||!active){
      const code=isObject(block.error)?text(block.error.code):'';
      return typed('',{tone:'unavailable',title:'Indisponible',sub:UNAVAILABLE[code]||'Core indisponible',code});
    }
    const working=[...workingIdsOf(block)].filter(id=>id!==String(active.board_id)).length;
    const view=typed(text(active.board_kind)||DEFAULT_KIND,{tone:'ready',title:text(active.title)||text(active.board_id)});
    view.sub=[view.planned?view.planned.short:'',working?`${working} en arrière-plan`:''].filter(Boolean).join(' · ');
    return view;
  }

  /* Le type d'un Board en mots. Absent : `assistant`, comme Core le décode. */
  function kindOf(raw){
    const kind=text(raw)||DEFAULT_KIND;
    return {kind,label:BOARD_KINDS[kind]||kind,planned:PLANNED[kind]||null};
  }

  const MONTHS=['janv.','févr.','mars','avr.','mai','juin','juil.','août','sept.','oct.','nov.','déc.'];

  /* « Dernière ouverture » relative, depuis l'horodatage du serveur
     (`last_opened_at`, posé par la bascule et l’ouverture d’une Session) et l'horloge de la page. Une heure
     du serveur un peu en avance se lit « à l’instant », jamais « dans 2 min ».
     `exact` va dans l'infobulle. */
  function openedOf(iso,nowMs){
    const at=Date.parse(text(iso));
    if(!iso||!Number.isFinite(at))return {label:'jamais ouvert',exact:''};
    const d=new Date(at),p=n=>String(n).padStart(2,'0');
    const exact=`Dernière ouverture : ${d.getDate()} ${MONTHS[d.getMonth()]} ${d.getFullYear()} à ${p(d.getHours())}:${p(d.getMinutes())}`;
    const s=Math.max(0,Math.floor((Number(nowMs)-at)/1000));
    let label;
    if(!Number.isFinite(s)||s<60)label='ouvert à l’instant';
    else if(s<3600)label=`ouvert il y a ${Math.floor(s/60)} min`;
    else if(s<86400)label=`ouvert il y a ${Math.floor(s/3600)} h`;
    else if(s<7*86400)label=`ouvert il y a ${Math.floor(s/86400)} j`;
    else{
      const now=new Date(Number(nowMs));
      label=`ouvert le ${d.getDate()} ${MONTHS[d.getMonth()]}${d.getFullYear()!==now.getFullYear()?` ${d.getFullYear()}`:''}`;
    }
    return {label,exact};
  }

  const isArchived=b=>b.status==='archived';

  /* Combien de Boards dans chaque filtre. */
  function countsOf(listing){
    const boards=isObject(listing)&&Array.isArray(listing.boards)?listing.boards.filter(isObject):[];
    const archived=boards.filter(isArchived).length;
    return {active:boards.length-archived,archived};
  }

  /* Les lignes du panneau, dans l'ordre de Core. `options.view` : `active`
     (par défaut, les Boards en service) ou `archived` ; `options.now` date la
     dernière ouverture. */
  function rowsOf(listing,block,pending,options){
    const view=options&&options.view==='archived'?'archived':'active';
    const nowMs=options&&Number.isFinite(options.now)?options.now:Date.now();
    const boards=isObject(listing)&&Array.isArray(listing.boards)?listing.boards:[];
    const activeId=activeIdOf(block,listing),working=workingIdsOf(block);
    return boards.filter(isObject).filter(b=>isArchived(b)===(view==='archived')).map(b=>{
      const id=String(b.board_id),archived=isArchived(b),active=!archived&&id===activeId;
      const kind=kindOf(b.board_kind),opened=openedOf(b.last_opened_at,nowMs);
      /* Slice 08 : un Board d'un type que l'édition n'active pas (hérité) ; `options.edition` absent : aucun. */
      const unavailable=!archived&&!!options&&options.edition!==undefined&&kindChoiceOf(kind.kind,options.edition).state==='soon';
      return {
        unavailable,
        board_id:id,title:text(b.title)||id,active,archived,
        kind:kind.kind,kindLabel:kind.label,planned:kind.planned?kind.planned.said:'',
        opened:opened.label,openedExact:opened.exact,
        working:!active&&!archived&&working.has(id),
        pending:!!(pending&&pending.boardId===id)?pending.kind:null,
        canArchive:!active&&!archived,
        archiveReason:active?ARCHIVE_ACTIVE_REASON:'',
      };
    });
  }

  /* ------------------------------------- édition produit (Slice 08 presentation-edition)

     Le choix du type et la liste lisent la disponibilité de **Core** (`GET /v1/boards/edition` relayé, lue par
     `JarvisProductEdition`, `docs/product-edition.md` › *Availability*) ; ce module ne tient aucune table. Un type
     indisponible est une capacité **à venir** (D01) : « Bientôt disponible », jamais une erreur, jamais actionnable
     (aucune requête ne part). Tant que Core n'a pas répondu, aucun type n'est proposé : la création attend, elle
     ne devine pas. Sans source d'édition (contrôle construit sans `deps.edition` : extraits, tests d'avant la
     Slice 08), tout reste disponible, comme avant. */
  const SOON=Object.freeze({
    tag:'Bientôt disponible',
    said:label=>`${label} : bientôt disponible. Cette édition de Maestro crée des Boards Présentation.`,
    row:label=>`Board ${label} : ce type n’est pas disponible dans cette édition. Il reste lisible, renommable et archivable, mais ne s’ouvre pas.`,
  });
  const KIND_WAIT='Lecture des types de Board auprès de Maestro…';

  /* `edition` : l'état de `JarvisProductEdition` (`{status, model, error, since}`), ou `null` sans source. */
  function kindChoiceOf(kind,edition){
    if(edition===null||edition===undefined)return {kind,state:'available'};
    const model=edition.model;
    if(!model||!model.kinds||!Object.prototype.hasOwnProperty.call(model.kinds,kind))return {kind,state:'unknown'};
    return {kind,state:model.kinds[kind].available?'available':'soon'};
  }
  /* Le type proposé d'office : le défaut de Core (`default_board_kind`), sinon l'historique. */
  function defaultKindOf(edition){
    return edition&&edition.model&&edition.model.defaultKind?edition.model.defaultKind:DEFAULT_KIND;
  }
  /* La ligne sous les orbes du type : `null` (rien à dire), lecture en cours (avec ses secondes), refus de lecture
     (avec sa vraie cause et une reprise), ou l'édition qui ne crée qu'une partie des types. */
  function kindNoteOf(edition,nowMs){
    if(edition===null||edition===undefined)return null;
    if(!edition.model){
      if(edition.status==='error'&&edition.error){
        const said=refusalOf(edition.error);
        const cause=said.code==='timeout'?'Maestro n’a pas répondu à temps.':said.text;
        return {tone:'bad',retry:true,code:said.code,
          text:`Types de Board illisibles — ${cause} La création attend leur lecture.`,
          detail:said.detail&&said.detail!==said.text?`${said.code} · ${said.detail}`:said.code};
      }
      /* Pas encore demandée : la lecture part à l'ouverture du panneau (`ensure`). */
      if(edition.status==='idle')return {tone:'wait',retry:false,code:'',text:KIND_WAIT,detail:''};
      const secs=Math.max(0,Math.floor(((Number(nowMs)||0)-(Number(edition.since)||0))/1000));
      return {tone:'wait',retry:false,code:'',text:`${KIND_WAIT}${Number(edition.since)?` ${secs} s`:''}`,detail:''};
    }
    const model=edition.model,soon=(model.order||[]).filter(k=>model.kinds[k]&&!model.kinds[k].available);
    if(!soon.length)return null;
    const names=soon.map(k=>BOARD_KINDS[k]||k);
    const avail=(model.available||[]).map(k=>BOARD_KINDS[k]||k);
    return {tone:'info',retry:false,code:'',detail:'',
      text:`Cette édition crée des Boards ${avail.join(', ')}. ${names.join(' et ')} ${names.length>1?'arrivent':'arrive'} bientôt.`};
  }

  /* ------------------------------------- présence de la voix (Slice 02)

     La séance PRESENTATION **telle que Voice la rapporte** (`/api/status.
     presentation`, publié par la Slice 10, P7, de `jarvis-presentation-
     interaction-mode`). Reprise telle quelle du contrôle de mode d'interaction,
     retiré par la Slice 02 de `jarvis-board-ui-wheel-dossier-refactor` : ce
     retour critique déménage sur la carte Board, il ne disparaît pas.

     Le mode en vigueur dit ce que Core a décidé (le type du Board actif, ou une
     lecture du Studio) ; ce relevé dit ce que Voice en a fait. Les deux
     divergent exactement dans les cas qui comptent : un PRESENTATION refusé par
     l'architecture vocale, une entrée qui n'a pas pu prendre le micro, une
     séance ouverte mais sourde à la salle.

     Cinq états, et `null` quand Voice est hors ligne (le Control Center rend
     alors `presentation: null`) :

     - `listening` — une séance vit (`active`) et la voie ambiante entend ;
     - `deaf` — une séance vit mais `ambient_deaf` : seule l'adresse explicite
       est entendue ;
     - `refused` — `event: "refused"` : l'architecture vocale ne porte pas
       PRESENTATION (session continue requise, Duplex exclu) ;
     - `entry_failed` — `event: "entry_failed"` : le micro partagé n'a pas pu
       s'ouvrir ;
     - `inactive` — aucune séance.

     **Refus et échec ne valent que tant que le mode en vigueur est
     PRESENTATION** : le coordinateur ne republie pas son relevé quand le mode
     le quitte, le fichier garde `event: "refused"` en SIMPLE.

     Le texte appartient à l'écran ; le code (`last_failure_code`,
     `blocker_code`) est rendu tel quel dans `title`, parce que c'est lui que
     l'on cherche dans la trace. */
  const PRESENTATION_MODE='presentation';
  const PRESENCE=Object.freeze({
    LISTENING:'listening',DEAF:'deaf',REFUSED:'refused',
    ENTRY_FAILED:'entry_failed',INACTIVE:'inactive'});
  const PRESENCE_TEXT=Object.freeze({
    listening:Object.freeze({line:'Écoute la salle',tone:'live',
      said:'Séance PRESENTATION : Maestro écoute la salle.'}),
    deaf:Object.freeze({line:'Sourd à la salle',tone:'warn',
      said:'Séance PRESENTATION ouverte mais sourde à la salle : la transcription '
        +'ambiante est indisponible. Maestro n’entend que ce qui lui est adressé.'}),
    refused:Object.freeze({line:'Refusé par la voix',tone:'bad',
      said:'PRESENTATION refusé : l’architecture vocale ne le porte pas (une session '
        +'continue est requise, le Duplex est exclu). Changez-la dans Réglages › Avancé & Diagnostics › Architecture & compatibilité.',
      /* Édition produit (surfaces de développement cachées, Slice 08 presentation-edition) : la page citée plus haut
         n'y est pas montrée ; la phrase ne renvoie pas vers une impasse et ne parle pas le jargon du moteur vocal. */
      saidProduct:'La séance de présentation n’a pas pu démarrer : la configuration vocale actuelle de Maestro ne la '
        +'permet pas. Maestro reste adressable, mais n’écoute pas la salle. Ce réglage se change en mode développeur.'}),
    entry_failed:Object.freeze({line:'Entrée échouée',tone:'bad',
      said:'PRESENTATION n’a pas pu ouvrir le micro partagé : Maestro reste adressable, '
        +'mais n’écoute pas la salle.'}),
    inactive:Object.freeze({line:'Séance inactive',tone:'idle',
      said:'Aucune séance PRESENTATION ne tourne encore.'}),
  });

  /* **Un refus d'avant la bascule n'est pas un refus de cette bascule** (p17).

     Le coordinateur écrit `refused` / `entry_failed` une seule fois, à la
     bascule, et ne le republie pas. La borne est le **dernier battement qui
     montrait encore un autre mode, confirmé par Core** (Voice réagit souvent
     avant le sondage suivant : un vrai refus peut être plus ancien que le
     battement qui montre PRESENTATION), moins `STALE_REPORT_MARGIN_S`. Sans
     borne connue ou sans `ts`, le relevé est cru. Pur. */
  const STALE_REPORT_MARGIN_S=2;
  function freshReport(report,otherModeSeenAtS){
    if(!isObject(report))return report;
    if(report.event!=='refused'&&report.event!=='entry_failed')return report;
    if(typeof otherModeSeenAtS!=='number'||!Number.isFinite(otherModeSeenAtS))return report;
    const ts=report.ts;
    if(typeof ts!=='number'||!Number.isFinite(ts))return report;
    if(ts>=otherModeSeenAtS-STALE_REPORT_MARGIN_S)return report;
    return Object.freeze({...report,event:'stale',last_failure_code:null});
  }

  /* Le relevé, traduit en un état. `mode` est le mode en vigueur du même
     statut. `null` sans relevé (Voice hors ligne). Pur. `options.developerSurfaces` (`hidden` en édition produit)
     choisit la phrase qui ne renvoie pas vers une page cachée. */
  function presenceOf(report,mode,options){
    if(!isObject(report))return null;
    const code=value=>typeof value==='string'&&value?value:'';
    let state=PRESENCE.INACTIVE,why='';
    if(report.active===true){
      state=report.ambient_deaf===true?PRESENCE.DEAF:PRESENCE.LISTENING;
      why=code(report.blocker_code);
    }else if(mode===PRESENTATION_MODE&&report.event==='refused'){
      state=PRESENCE.REFUSED;why=code(report.last_failure_code);
    }else if(mode===PRESENTATION_MODE&&report.event==='entry_failed'){
      state=PRESENCE.ENTRY_FAILED;why=code(report.last_failure_code);
    }
    const said=PRESENCE_TEXT[state];
    return Object.freeze({
      state,code:why,line:said.line,tone:said.tone,
      said:options&&options.developerSurfaces==='hidden'&&said.saidProduct?said.saidProduct:said.said,
      /* `inactive` hors PRESENTATION est l'état ordinaire : le dire en
         permanence serait un bandeau que plus personne ne lit. Il reste porté
         par `data-bd-presence`. */
      shown:!(state===PRESENCE.INACTIVE&&mode!==PRESENTATION_MODE),
    });
  }

  /* Le mode en vigueur que porte le bloc `interaction_mode` du statut, tel
     quel (repli local compris quand Core est injoignable) ; vide sans bloc. */
  const liveModeOf=block=>isObject(block)?text(block.mode):'';

  /* ------------------------------------------------- alertes (Slice 07)

     Les alertes d'arrière-plan (`#bgPills`, `#bgPop` de la page) sont
     **globales** : visibles depuis n'importe quel Board, chacune nommant son
     Board source. « Aller au Board » passe par la bascule normale de ce
     module (`switchTo` -> `POST /api/boards/switch {board_id}`), avec son
     attente, son échéance et ses refus. Rien de l'alerte n'est envoyé : la
     requête ne porte que `board_id`, jamais de contexte à fusionner. */

  /* Ce que l'alerte dit de son Board. `null` quand la trace n'en nommait
     aucun (événement d'avant les Boards, processus voix).
     - `here` : c'est le Board actif (étiquette discrète, pas d'action) ;
     - `elsewhere` : un **autre** Board que l'actif, connu : l'étiquette est
       mise en avant et l'action « Aller sur « X » » est offerte ;
     - Board actif **inconnu** (Core injoignable, statut sans bloc) : ni
       l'un ni l'autre — étiquette neutre, aucune action, comme
       `elsewhereOf` (QA 06/07, point 4 : chaque alerte recevait l'accent et
       un « Aller » voué à l'échec). */
  function alertBoardOf(event,activeId){
    if(!isObject(event)||!event.board_id)return null;
    const id=String(event.board_id),title=text(event.board_title)||id;
    const known=activeId!==null&&activeId!==undefined;
    const here=known&&id===String(activeId);
    const elsewhere=known&&!here;
    return Object.freeze({board_id:id,title,here,elsewhere,
      label:here?`Ce Board · ${title}`:`Board « ${title} »`,
      action:elsewhere?`Aller sur « ${title} »`:''});
  }

  /* Par catégorie, les non-vus venus d'un **autre** Board que l'actif, lus
     dans `background.sources` de `/api/status` : `{failed:[{board_id,title,
     count}],...}`. Les pastilles en tirent leur marque et leur libellé. */
  function elsewhereOf(sources,activeId){
    const out={};
    /* Board actif inconnu (Core sans Boards, statut lu sans bloc) : on ne
       prétend pas savoir ce qui vient « d'ailleurs ». */
    if(!Array.isArray(sources)||activeId===null||activeId===undefined)return out;
    for(const row of sources){
      if(!isObject(row)||!row.board_id||String(row.board_id)===String(activeId))continue;
      const counts=isObject(row.counts)?row.counts:{};
      for(const category of Object.keys(counts)){
        const n=Number(counts[category])||0;
        if(n<=0)continue;
        (out[category]=out[category]||[]).push({board_id:String(row.board_id),
          title:text(row.title)||String(row.board_id),count:n});
      }
    }
    return out;
  }

  /* Libellé d'une pastille : son compte, et d'où viennent ceux d'ailleurs. */
  function pillLabelOf(base,elsewhere){
    if(!Array.isArray(elsewhere)||!elsewhere.length)return base;
    return `${base} · dont ${elsewhere.map(r=>`${r.count} sur « ${r.title} »`).join(', ')}`;
  }

  /* « Aller au Board » depuis une alerte. Même transaction que le panneau
     (`control.switchTo`), avec l'attente montrée **sur le bouton cliqué** :
     compteur vivant, bouton inerte, puis le refus dit à côté (`note`) ou la
     réussite rendue (`true`). Une autre action Boards en vol : rien n'est
     envoyé, et c'est dit.

     **Échéance propre.** Le contrôle rend la main à 75 s, mais la promesse
     d'une requête qui ne répond jamais ne se règle jamais : sans seconde
     borne, ce bouton resterait « Bascule… » pour toujours. Il se libère donc
     lui-même juste après l'échéance du contrôle (`opts.setTimeout`), et dit
     ce que le contrôle a constaté. */
  async function goToBoardFromAlert(opts){
    const control=opts.control,button=opts.button,note=opts.note||null;
    const now=typeof opts.now==='function'?opts.now:()=>Date.now();
    const log=typeof opts.log==='function'?opts.log:function(){};
    const say=value=>{if(note){note.textContent=value;note.hidden=!value}};
    const id=text(opts.boardId),title=text(opts.title)||id;
    if(!control||typeof control.switchTo!=='function'){
      say('Le contrôle Boards n’est pas installé : ouvrez le Board depuis la carte du bas-gauche.');
      log('error','boards.alert_jump_failed',{board_id:id,code:'boards_control_missing'});
      return false;
    }
    if(button.getAttribute('aria-busy')==='true')return false;
    if(typeof control.pending==='function'&&control.pending()){
      say('Une autre action Boards est en cours. Réessayez quand elle est terminée.');
      log('info','boards.alert_jump_busy',{board_id:id});
      return false;
    }
    const idle=button.textContent,since=now();
    const paintWait=()=>{button.textContent=`Bascule… ${Math.max(0,Math.floor((now()-since)/1000))} s`};
    say('');
    button.setAttribute('aria-busy','true');button.setAttribute('aria-disabled','true');
    paintWait();
    const ticker=typeof opts.setInterval==='function'?opts.setInterval(paintWait,1000):0;
    log('info','boards.alert_jump_requested',{board_id:id});
    let answer=null,deadline=0;
    const EXPIRED={};
    const expiry=new Promise(resolve=>{
      /* Après l'échéance du contrôle **et** sa vérification (issue inconnue). */
      if(typeof opts.setTimeout==='function')
        deadline=opts.setTimeout(()=>resolve(EXPIRED),DEADLINE_MS.switch+VERIFY.MAX_MS+VERIFY.EVERY_MS+250);
    });
    try{
      answer=await Promise.race([control.switchTo(id,{title}),expiry]);
      if(answer===EXPIRED){answer=null;log('warn','boards.alert_jump_expired',{board_id:id,waited_ms:now()-since})}
    }catch(error){
      /* `switchTo` ne lève pas (il dit ses refus) ; une exception ici est un
         défaut du contrôle lui-même, dit comme tel. */
      say(`Bascule impossible : ${text(error&&error.message)||'erreur inattendue du contrôle Boards'}`);
      log('error','boards.alert_jump_failed',{board_id:id,code:'boards_control_threw',error:text(error&&error.message)});
      return false;
    }finally{
      if(deadline&&typeof opts.clearTimeout==='function')opts.clearTimeout(deadline);
      if(ticker&&typeof opts.clearInterval==='function')opts.clearInterval(ticker);
      button.removeAttribute('aria-busy');button.removeAttribute('aria-disabled');
      button.textContent=idle;
    }
    if(answer){log('info','boards.alert_jump_done',{board_id:id});return true}
    const failure=typeof control.failure==='function'?control.failure():null;
    say(failure&&failure.text?`${failure.text}${failure.detail?` (${failure.detail})`:''}`
      :'Bascule non confirmée : le Board affiché sur la carte du bas-gauche est celui que le serveur confirme.');
    log('warn','boards.alert_jump_refused',{board_id:id,detail:failure?failure.detail||null:null});
    return false;
  }

  function sessionLineOf(session,visitedCount){
    if(!isObject(session))return '';
    const at=Date.parse(text(session.started_at));
    let since='';
    if(Number.isFinite(at)){
      const d=new Date(at);
      since=` · depuis ${String(d.getHours()).padStart(2,'0')}:${String(d.getMinutes()).padStart(2,'0')}`;
    }
    const visited=Array.isArray(session.visited_board_ids)?session.visited_board_ids.length:visitedCount||0;
    return `Session en cours${since}${visited>1?` · ${visited} Boards visités`:''}`;
  }

  /* ------------------------------------------------------------ icônes */

  const ICON=Object.freeze({
    chevron:'M6 9l6 6 6-6',
    chevronUp:'M6 15l6-6 6 6',
    rename:'M4 20h4L19 9l-4-4L4 16v4ZM13.5 6.5l4 4',
    archive:'M4 5h16v4H4ZM6 9v10h12V9M10 13h4',
    close:'M6 6l12 12M18 6 6 18',
    back:'M15 5l-7 7 7 7',
    plus:'M12 5v14M5 12h14',
    session:'M4 5h16v11H9l-5 4V5ZM12 8v5M9.5 10.5h5',
    /* « Inspecter » : une flèche « ouvrir ailleurs », pas une loupe (lue « chercher »). */
    inspect:'M14 5h5v5M19 5l-8 8M17 14v5H5V7h5',
    /* Slice 07 : la chemise du Dossier (même tracé que la roue). */
    dossier:'M3.8 7.2a1.6 1.6 0 0 1 1.6-1.6h3.9l1.9 2.1h7.4a1.6 1.6 0 0 1 1.6 1.6v8.3a1.6 1.6 0 0 1-1.6 1.6H5.4a1.6 1.6 0 0 1-1.6-1.6zM3.8 10.4h16.4',
    /* Les trois types, tracés et non écrits (repris du contrôle de mode retiré) :
       une couleur seule ne distingue rien pour qui ne la voit pas. Assistant :
       une bulle de parole ; Présentation : un écran sur pied ; Réunion : trois
       présences autour d'une table. */
    assistant:'M4 6.5A2.5 2.5 0 0 1 6.5 4h11A2.5 2.5 0 0 1 20 6.5v7a2.5 2.5 0 0 1-2.5 2.5H10l-4 3.5v-3.5H6.5A2.5 2.5 0 0 1 4 13.5Z',
    presentation:'M3 5h18v10H3ZM12 15v4M8.5 21h7',
    meeting:'M7 8.5a2 2 0 1 1 4 0 2 2 0 0 1-4 0ZM14 9.5a1.6 1.6 0 1 1 3.2 0 1.6 1.6 0 0 1-3.2 0ZM3.5 19c0-2.5 2.2-4.2 5.5-4.2s5.5 1.7 5.5 4.2M15.5 14.9c3 .2 5 1.8 5 4.1',
    /* Type inconnu (statut perdu, bascule vers un Board pas encore listé). */
    board:'M4 5h16v14H4ZM4 10h16',
  });

  function icon(doc,name,size){
    const svg=doc.createElementNS('http://www.w3.org/2000/svg','svg');
    svg.setAttribute('viewBox','0 0 24 24');
    svg.setAttribute('width',String(size||16));svg.setAttribute('height',String(size||16));
    svg.setAttribute('fill','none');svg.setAttribute('stroke','currentColor');
    svg.setAttribute('stroke-width','1.8');svg.setAttribute('stroke-linecap','round');
    svg.setAttribute('stroke-linejoin','round');svg.setAttribute('aria-hidden','true');
    svg.setAttribute('focusable','false');
    const path=doc.createElementNS('http://www.w3.org/2000/svg','path');
    path.setAttribute('d',ICON[name]||ICON.plus);
    svg.appendChild(path);
    return svg;
  }

  /* ------------------------------------------------------------ style */

  const ACCENT='var(--accent,#6ee7ff)',WARN='var(--warn,#ffb85c)',DANGER='var(--danger,#ff6577)';
  const OK='var(--ok,#68e0a0)',MUTED='var(--muted,#7190a0)',LINE='var(--line,#183343)',INK='var(--text,#d8edf7)';
  /* L'accent d'un Board Présentation (docs/06 › Bottom-left Board card :
     magenta/violet) ; jamais seul, l'icône et le mot du type le doublent. */
  const VIOLET='#c69cff';
  const H=`#${DOM.hostId}`,P=`#${DOM.panelId}`;

  /* La géométrie du coin bas-gauche, et **le rail qu'il faut partager**
     (reprise du contrôle de mode d'interaction, dont la carte prend la place
     en Slice 02 : mêmes barreaux, même largeur, donc les marges du centre
     d'état, l'aperçu de capture et le plateau de dépôt restent justes).

     Trois occupants y vivent déjà, posés par des feuilles injectées depuis du
     JS : `#jarvisHands .jh-badge` (`left:18px; bottom:18px`, rang 2147483000),
     `#jarvisHands .jh-note` (`bottom:46px`, le mot d'un geste étouffé) et
     `.sc-status` (`control_center_scene_page.js`, `bottom:18px`, 52 quand la
     pastille des mains est là). La carte rejoint leur **convention
     d'évitement** — `body:has(<sélecteur du contrat>)`, sélecteur du badge
     écrit tel quel et gardé par `tests/unit/test_barehands_contracts_js.py` —
     au lieu d'inventer un second décalage.

     L'échelle, de bas en haut : la pastille des mains 18→42, le mot d'un
     geste 46→72, les notes de la scène 18→42 seules ou 52→76 décalées. D'où
     deux barreaux (52, 86), et jamais un troisième. Le second est engagé dès
     que Bare Hands est monté (`:has()` ne voit pas `display:none`) et y reste :
     une carte qui sauterait de 34 px sous la main au moment d'un geste serait
     pire qu'une marge prudente.

     Sous 820 px le centre d'état ne réserve plus la largeur de la carte : elle
     se hisse au-dessus de sa rangée (`lift`, 22 + 42 = 64). Sous 700 px la
     colonne Bare Hands devient relative au centre et sa hauteur dépend du
     nombre d'outils : la carte passe à **droite** de la colonne (10 + 64 + 10
     = 84) et se hisse de 62 px au-dessus des infusions. */
  const GEO=Object.freeze({
    left:18,bottom:22,minWidth:168,maxWidth:236,
    /* Slice 08 : sur grand écran le titre n'est plus coupé à 236 px : la carte va jusqu'à
       320 px et le titre tient sur deux lignes ; le centre d'état réserve alors gutter + 338 px
       (`control_center.html`). */
    wideFrom:1400,wideMaxWidth:320,
    railOne:52,railTwo:86,
    badgeSelector:'#jarvisHands .jh-badge',
    noteSelector:'#jarvisHands .jh-note',
    sceneSelector:'.sc-status:not([hidden])',
    liftBelow:820,narrowBelow:700,lift:42,
    narrowLeft:84,narrowLift:62,
  });

  /* La place de la carte et son apparence vivent ici, le rang de son bouton
     (32) et celui du panneau (39 ; 9150 pendant une lecture) au registre d'empilement
     (`docs/control-center-shell.md`). **Aucun `z-index` sur l'emplacement** :
     il ouvrirait un contexte d'empilement. */
  const STYLE=`
${H}{position:absolute;left:${GEO.left}px;
  --bd-rail:${GEO.bottom}px;--bd-lift:0px;
  bottom:calc(var(--bd-rail) + var(--bd-lift));
  display:flex;flex-direction:column;align-items:flex-start;
  pointer-events:auto;
  --bd-ink:${ACCENT};--bd-line:color-mix(in srgb,${ACCENT} 34%,transparent)}
/* ---- l'évitement du rail bas-gauche, partagé avec Bare Hands et la scène ---- */
body:has(${GEO.badgeSelector}) ${H}{--bd-rail:${GEO.railOne}px}
body:has(${GEO.sceneSelector}) ${H}{--bd-rail:${GEO.railOne}px}
body:has(${GEO.badgeSelector}):has(${GEO.sceneSelector}) ${H}{--bd-rail:${GEO.railTwo}px}
body:has(${GEO.noteSelector}) ${H}{--bd-rail:${GEO.railTwo}px}
/* Une note de la scène qui va à la ligne : la page publie sa hauteur
   (\`--sc-status-h\`) et la carte passe au-dessus d'elle, jamais plus bas que le
   barreau. Une ligne = 24 px : 24 + 28 = 52. */
body:has(${GEO.sceneSelector}) ${H}{--bd-rail:max(${GEO.railOne}px,calc(var(--sc-status-h,24px) + ${GEO.railOne - 24}px))}
body:has(${GEO.badgeSelector}):has(${GEO.sceneSelector}) ${H}{--bd-rail:max(${GEO.railTwo}px,calc(var(--sc-status-h,24px) + ${GEO.railTwo - 24}px))}
${H}[${DOM.kindAttribute}=presentation]{--bd-ink:${VIOLET};--bd-line:color-mix(in srgb,${VIOLET} 40%,transparent)}
${H}[${DOM.kindAttribute}=meeting]{--bd-ink:${WARN};--bd-line:color-mix(in srgb,${WARN} 40%,transparent)}
${H} .bd-btn{position:relative;z-index:32;
  min-width:${GEO.minWidth}px;max-width:${GEO.maxWidth}px;
  display:grid;grid-template-columns:auto minmax(0,1fr) auto;gap:10px;align-items:center;
  padding:8px 10px 8px 9px;border:1px solid var(--bd-line);border-radius:11px;background:rgba(6,12,18,.88);
  color:${INK};font:12px/1.2 ui-monospace,SFMono-Regular,Consolas,monospace;cursor:pointer;text-align:left;
  -webkit-backdrop-filter:blur(12px);backdrop-filter:blur(12px);
  transition:border-color .16s ease,color .16s ease,background .16s ease}
${H} .bd-btn:hover{border-color:color-mix(in srgb,var(--bd-ink) 72%,transparent)}
${H} .bd-btn:focus-visible{outline:2px solid ${ACCENT};outline-offset:3px}
${H} .bd-btn[aria-expanded=true]{border-color:color-mix(in srgb,var(--bd-ink) 70%,transparent);background:rgba(6,20,27,.92)}
${H} .bd-mark{display:grid;place-items:center;width:30px;height:30px;border-radius:8px;
  border:1px solid var(--bd-line);background:rgba(0,0,0,.25);color:var(--bd-ink)}
${H} .bd-text{display:grid;gap:2px;min-width:0}
${H} .bd-eyebrow{font-size:9px;letter-spacing:.16em;text-transform:uppercase;color:var(--bd-ink);
  white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
${H} .bd-title{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;
  color:${INK};font-size:12.5px;font-weight:600;letter-spacing:.02em}
${H} .bd-sub{font-size:9px;letter-spacing:.1em;text-transform:uppercase;color:${MUTED};
  white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
${H} .bd-sub:empty{display:none}
${H} .bd-chev{flex:0 0 auto;align-self:start;color:${MUTED};transition:transform .16s ease}
${H} .bd-btn[aria-expanded=true] .bd-chev{transform:rotate(180deg)}
${H}[${DOM.toneAttribute}=pending] .bd-sub{color:${ACCENT}}
${H}[${DOM.toneAttribute}=unknown] .bd-btn,${H}[${DOM.toneAttribute}=unavailable] .bd-btn{border-style:dashed;
  border-color:color-mix(in srgb,${MUTED} 55%,transparent)}
${H}[${DOM.toneAttribute}=unknown] .bd-mark,${H}[${DOM.toneAttribute}=unavailable] .bd-mark{color:${MUTED};border-style:dashed}
${H}[${DOM.toneAttribute}=unknown] .bd-eyebrow,${H}[${DOM.toneAttribute}=unavailable] .bd-eyebrow{color:${MUTED}}
${H}[${DOM.toneAttribute}=unknown] .bd-title,${H}[${DOM.toneAttribute}=unavailable] .bd-title{color:${MUTED};font-weight:400}
${H}[${DOM.toneAttribute}=unknown] .bd-sub,${H}[${DOM.toneAttribute}=unavailable] .bd-sub{color:${WARN}}
/* La séance PRESENTATION, telle que Voice la rapporte. Une marque **et** un
   mot : la forme distingue les états sans la couleur — disque plein qui
   respire (écoute), anneau (sourd), carré (refus, échec), anneau en tirets
   (inactive). Le code d'échec est dans \`title\`. Refus et échec teintent
   aussi le bord de la carte : rien n'écoute la salle. */
${H} .bd-pres{display:flex;align-items:center;gap:6px;min-width:0;
  font-size:9px;letter-spacing:.1em;text-transform:uppercase;color:${MUTED}}
${H} .bd-pres[hidden]{display:none}
${H} .bd-pres-text{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
${H} .bd-pres-dot{flex:none;width:6px;height:6px;border-radius:50%;box-sizing:border-box;border:1.5px solid currentColor}
${H} .bd-pres[${DOM.presenceAttribute}=listening]{color:var(--bd-ink)}
${H} .bd-pres[${DOM.presenceAttribute}=listening] .bd-pres-dot{background:currentColor;animation:bdListen 2.4s ease-in-out infinite}
${H} .bd-pres[${DOM.presenceAttribute}=deaf]{color:${WARN}}
${H} .bd-pres[${DOM.presenceAttribute}=refused],${H} .bd-pres[${DOM.presenceAttribute}=entry_failed]{color:${DANGER}}
${H} .bd-pres[${DOM.presenceAttribute}=refused] .bd-pres-dot,${H} .bd-pres[${DOM.presenceAttribute}=entry_failed] .bd-pres-dot{border-radius:1px;background:currentColor}
${H} .bd-pres[${DOM.presenceAttribute}=inactive] .bd-pres-dot{border-style:dashed}
${H}[${DOM.presenceAttribute}=refused] .bd-btn,${H}[${DOM.presenceAttribute}=entry_failed] .bd-btn{
  border-color:color-mix(in srgb,${DANGER} 55%,transparent)}
@keyframes bdListen{0%,100%{opacity:1}50%{opacity:.35}}
/* RÈGLE ZÉRO : l'attente se voit bouger ; le compteur monte même sans animation. */
${H} .bd-wait,${P} .bd-wait{position:absolute;left:8px;right:8px;bottom:3px;height:2px;border-radius:2px;overflow:hidden;
  display:none;background:color-mix(in srgb,${ACCENT} 20%,transparent)}
${H}[${DOM.busyAttribute}=true] .bd-wait{display:block}
${H} .bd-wait::after,${P} .bd-wait::after{content:'';position:absolute;top:0;bottom:0;left:0;width:40%;
  border-radius:2px;background:${ACCENT};animation:bdSweep 1.25s ease-in-out infinite}
@keyframes bdSweep{from{transform:translateX(-115%)}to{transform:translateX(260%)}}

/* ---- Le sélecteur : un voile plein écran par-dessus la scène (refonte du sélecteur de Board).
   L'écran de derrière reste deviné, flouté et assombri ; au centre, un seul écran à la fois :
   la grille des Boards (un orbe par Board), ou la création en deux temps (le type, puis le titre). */
${P}{position:fixed;inset:0;display:flex;overflow:hidden auto;overscroll-behavior:contain;
  color:${INK};font:13px/1.4 ui-monospace,SFMono-Regular,Consolas,monospace;
  background:radial-gradient(ellipse 70% 60% at 50% 46%,rgba(4,13,19,.50),rgba(1,3,6,.80));
  -webkit-backdrop-filter:blur(18px) saturate(.7);backdrop-filter:blur(18px) saturate(.7);
  animation:bdVeil .32s cubic-bezier(.16,1,.3,1)}
${P}[hidden]{display:none}
@keyframes bdVeil{from{opacity:0;-webkit-backdrop-filter:blur(0) saturate(1);backdrop-filter:blur(0) saturate(1)}}
${P}:focus{outline:none}
${P} .bd-stage{box-sizing:border-box;width:100%;min-height:100%;margin:auto;padding:clamp(56px,10vh,112px) 24px 48px;
  display:flex;flex-direction:column;align-items:center;justify-content:center;gap:clamp(28px,5vh,48px);
  animation:bdRise .42s cubic-bezier(.16,1,.3,1)}
@keyframes bdRise{from{opacity:0;transform:translateY(14px) scale(.985)}}
${P} .bd-screen{display:contents}
${P} .bd-screen[hidden]{display:none}
${P} .bd-swap{animation:bdSwap .24s cubic-bezier(.16,1,.3,1)}
@keyframes bdSwap{from{opacity:0;transform:translateY(8px)}}
/* Fermer : en haut à droite de l'écran, toujours au même endroit. */
${P} .bd-x{position:fixed;top:22px;right:24px;display:grid;place-items:center;width:44px;height:44px;
  border:1px solid color-mix(in srgb,${INK} 16%,transparent);border-radius:50%;background:rgba(4,10,15,.5);
  color:${MUTED};cursor:pointer;transition:color .16s ease,border-color .16s ease}
${P} .bd-x:hover{color:${INK};border-color:color-mix(in srgb,${INK} 40%,transparent)}
/* Retour : en haut à gauche, seulement hors de la grille. */
${P} .bd-back{position:fixed;top:22px;left:24px;display:inline-flex;align-items:center;gap:10px;height:44px;
  padding:0 18px 0 12px;border:1px solid color-mix(in srgb,${INK} 16%,transparent);border-radius:22px;
  background:rgba(4,10,15,.5);color:${MUTED};font:inherit;font-size:12px;letter-spacing:.08em;cursor:pointer;
  transition:color .16s ease,border-color .16s ease}
${P} .bd-back:hover{color:${INK};border-color:color-mix(in srgb,${INK} 40%,transparent)}
${P} .bd-back[hidden]{display:none}
${P} button:focus-visible,${P} input:focus-visible,${P} select:focus-visible{outline:2px solid ${ACCENT};outline-offset:3px}
${P} h2{margin:0;font-size:clamp(26px,3.4vw,40px);font-weight:600;letter-spacing:.06em;color:${INK};text-align:center;text-wrap:balance}
${P} .bd-note{width:min(560px,100%);margin:0;padding:10px 14px;border-radius:12px;font-size:12px;line-height:1.5;text-align:center;
  border:1px solid ${LINE};color:${MUTED};background:rgba(6,12,18,.6);overflow-wrap:anywhere}
${P} .bd-note[hidden]{display:none}
${P} .bd-note[data-tone=bad]{color:#ffb3bd;border-color:color-mix(in srgb,${DANGER} 38%,transparent);background:rgba(35,7,12,.6)}
${P} .bd-note[data-tone=wait]{color:${ACCENT};border-color:color-mix(in srgb,${ACCENT} 32%,transparent);background:rgba(6,26,33,.6)}
${P} .bd-note[data-tone=warn]{color:${WARN};border-color:color-mix(in srgb,${WARN} 34%,transparent);background:rgba(38,23,5,.55)}
${P} .bd-note small{display:block;margin-top:3px;font-size:11px;color:${MUTED}}

/* En service / Archivés : deux mots sous le titre, pas un panneau d'onglets. */
${P} .bd-filter{display:flex;gap:6px;margin-top:-16px;padding:4px;border-radius:999px;
  border:1px solid color-mix(in srgb,${INK} 10%,transparent)}
${P} .bd-filter button{display:flex;align-items:center;gap:8px;padding:7px 16px;border:0;border-radius:999px;
  background:none;color:${MUTED};font:inherit;font-size:12px;letter-spacing:.06em;cursor:pointer;transition:background .16s ease,color .16s ease}
${P} .bd-filter button:hover{color:${INK}}
${P} .bd-filter button[aria-pressed=true]{background:color-mix(in srgb,${INK} 9%,transparent);color:${INK}}
${P} .bd-count{font-size:11px;opacity:.6}
${P} .bd-hint{margin:-12px 0 0;max-width:46ch;font-size:12px;line-height:1.5;color:${MUTED};text-align:center}
${P} .bd-hint[hidden]{display:none}

/* La grille : un orbe par Board, grand, et son titre. */
${P} .bd-list{list-style:none;margin:0;padding:0;width:min(1040px,100%);
  display:flex;flex-wrap:wrap;justify-content:center;gap:clamp(18px,3vw,36px) clamp(12px,2.4vw,28px)}
${P} .bd-empty{padding:28px;color:${MUTED};font-size:13px;text-align:center}
${P} .bd-row,${P} .bd-new{position:relative;width:184px;--bd-k:${ACCENT};--bd-orb:104px;list-style:none}
${P} .bd-row[data-kind=presentation]{--bd-k:${VIOLET}}
${P} .bd-row[data-kind=meeting]{--bd-k:${WARN}}
${P} .bd-pick,${P} .bd-still,${P} .bd-newpick{box-sizing:border-box;width:100%;display:flex;flex-direction:column;align-items:center;gap:14px;
  position:relative;padding:18px 10px 16px;border:0;border-radius:20px;background:none;color:inherit;font:inherit;text-align:center;cursor:pointer;
  transition:background .2s ease}
${P} .bd-still{cursor:default}
${P} .bd-pick:hover,${P} .bd-newpick:hover{background:color-mix(in srgb,${INK} 4%,transparent)}
${P} .bd-orb{position:relative;display:grid;place-items:center;width:var(--bd-orb,104px);height:var(--bd-orb,104px);border-radius:50%;flex:none;
  color:var(--bd-k);border:1.5px solid color-mix(in srgb,var(--bd-k) 38%,transparent);
  background:radial-gradient(circle at 50% 38%,color-mix(in srgb,var(--bd-k) 14%,transparent),rgba(2,6,9,.7) 72%);
  box-shadow:0 12px 30px rgba(0,0,0,.45);
  transition:transform .28s cubic-bezier(.16,1,.3,1),border-color .2s ease,box-shadow .28s ease}
${P} .bd-orb svg{width:42px;height:42px;stroke-width:1.5}
${P} .bd-pick:hover .bd-orb,${P} .bd-newpick:hover .bd-orb{transform:translateY(-4px);border-color:color-mix(in srgb,var(--bd-k) 75%,transparent)}
/* Le Board actif : l'orbe plein, un anneau de plus autour. */
${P} .bd-row[data-active=true] .bd-orb{border-color:var(--bd-k);
  background:radial-gradient(circle at 50% 38%,color-mix(in srgb,var(--bd-k) 32%,transparent),rgba(2,8,12,.8) 74%);
  box-shadow:0 0 0 7px rgba(2,6,9,.6),0 0 0 8.5px color-mix(in srgb,var(--bd-k) 45%,transparent),0 14px 38px rgba(0,0,0,.5)}
${P} .bd-row[data-archived=true] .bd-orb{filter:grayscale(.8);opacity:.5;border-style:dashed}
${P} .bd-text{display:grid;justify-items:center;gap:6px;min-width:0;width:100%}
${P} .bd-line{display:flex;flex-direction:column;align-items:center;gap:6px;min-width:0;width:100%}
${P} .bd-name{max-width:100%;font-size:15px;font-weight:600;letter-spacing:.02em;color:${INK};
  overflow:hidden;overflow-wrap:anywhere;display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2}
${P} .bd-row[data-archived=true] .bd-name{color:color-mix(in srgb,${INK} 64%,transparent)}
${P} .bd-row[data-archived=true] .bd-kind{color:${MUTED}}
/* L'état (Actif, En fond, Bascule…) se pose sur le bas de l'orbe : les titres restent alignés. */
${P} .bd-state{position:absolute;top:calc(18px + var(--bd-orb,104px) - 10px);left:50%;transform:translateX(-50%);
  padding:2px 9px;border-radius:999px;font-size:10px;letter-spacing:.14em;text-transform:uppercase;
  color:var(--bd-k);background:#061016;box-shadow:inset 0 0 0 1px color-mix(in srgb,var(--bd-k) 45%,transparent);white-space:nowrap}
${P} .bd-state:empty{display:none}
${P} .bd-state[data-tone=working]{color:${OK};box-shadow:inset 0 0 0 1px color-mix(in srgb,${OK} 45%,transparent)}
${P} .bd-state[data-tone=wait]{color:${ACCENT};box-shadow:inset 0 0 0 1px color-mix(in srgb,${ACCENT} 45%,transparent)}
${P} .bd-row[data-archived=true] .bd-state{color:${MUTED};box-shadow:inset 0 0 0 1px color-mix(in srgb,${MUTED} 35%,transparent)}
${P} .bd-meta{display:grid;justify-items:center;gap:3px;max-width:100%;font-size:11px;color:${MUTED}}
${P} .bd-kind{font-size:10px;letter-spacing:.14em;text-transform:uppercase;color:color-mix(in srgb,var(--bd-k) 80%,${INK})}
/* Gérer un Board (renommer, inspecter, archiver) : trois petites icônes qui n'apparaissent qu'au survol
   ou au clavier ; la grille reste faite d'orbes et de titres. */
${P} .bd-tools{position:absolute;top:4px;right:4px;display:flex;gap:2px;opacity:0;transition:opacity .16s ease}
${P} .bd-row:hover .bd-tools,${P} .bd-row:focus-within .bd-tools{opacity:1}
@media(hover:none){${P} .bd-tools{opacity:1}}
${P} .bd-icon{display:grid;place-items:center;width:30px;height:30px;border:1px solid transparent;border-radius:50%;
  background:rgba(4,10,15,.7);color:${MUTED};cursor:pointer}
${P} .bd-icon:hover:not([aria-disabled=true]){color:${ACCENT};border-color:${LINE}}
${P} .bd-icon[${DOM.actionAttribute}=archive]:hover:not([aria-disabled=true]){color:${DANGER}}
${P} [aria-disabled=true]{opacity:.42;cursor:not-allowed}
${P} .bd-icon[aria-disabled=true]{opacity:.3;filter:grayscale(1)}
${P} .bd-pick[aria-disabled=true]{opacity:.55;cursor:progress}
/* Nouveau Board : le dernier orbe de la grille, en pointillés. */
${P} .bd-new{--bd-k:${INK}}
${P} .bd-new .bd-orb{border-style:dashed;border-color:color-mix(in srgb,${INK} 30%,transparent);background:rgba(2,6,9,.4);color:${MUTED};box-shadow:none}
${P} .bd-newpick:hover .bd-orb{color:${INK}}
${P} .bd-new .bd-name{color:${MUTED};font-weight:500}
${P} .bd-newpick:hover .bd-name{color:${INK}}
${P} .bd-new[hidden]{display:none}
/* Renommer, sur place : le champ prend la carte. */
${P} .bd-edit{display:grid;gap:8px;padding:14px 6px}
${P} .bd-edit .bd-act{justify-self:stretch}
${P} .bd-rowerr{margin:0 6px 6px;font-size:11px;color:#ffb3bd;text-align:center}
${P} .bd-rowerr:empty{display:none}
${P} .bd-field{box-sizing:border-box;min-width:0;width:100%;padding:9px 11px;border:1px solid ${LINE};border-radius:10px;background:#071015;
  color:${INK};font:inherit;font-size:13px}
${P} .bd-field:focus{border-color:color-mix(in srgb,${ACCENT} 60%,transparent)}
${P} .bd-field[aria-invalid=true]{border-color:color-mix(in srgb,${DANGER} 60%,transparent)}
${P} .bd-act{display:inline-flex;align-items:center;justify-content:center;gap:9px;padding:9px 16px;border:1px solid ${LINE};border-radius:999px;
  background:rgba(8,16,22,.8);color:${INK};font:inherit;font-size:12px;letter-spacing:.04em;cursor:pointer;white-space:nowrap;
  transition:border-color .16s ease,color .16s ease}
${P} .bd-act:hover:not([aria-disabled=true]){border-color:${ACCENT}}
${P} .bd-act.primary{border-color:color-mix(in srgb,${ACCENT} 55%,transparent);color:${ACCENT}}
${P} .bd-wait{left:30%;right:30%;bottom:0}
${P} .bd-row[${DOM.busyAttribute}=true] .bd-wait{display:block}
/* Pied de la grille : la session en cours, discrète. */
${P} .bd-foot{display:flex;flex-direction:column;align-items:center;gap:10px}
${P} .bd-session{font-size:11px;letter-spacing:.06em;color:${MUTED}}
${P} .bd-session:empty{display:none}
${P} .bd-foot .bd-act{background:none;border-color:color-mix(in srgb,${INK} 14%,transparent);color:${MUTED}}
${P} .bd-foot .bd-act:hover:not([aria-disabled=true]){color:${INK};border-color:color-mix(in srgb,${INK} 40%,transparent)}
${P} .bd-foot p{margin:0;max-width:46ch;font-size:11px;line-height:1.5;color:${WARN};text-align:center}
${P} .bd-foot p:not([data-tone=warn]){position:absolute;width:1px;height:1px;margin:-1px;overflow:hidden;clip:rect(0,0,0,0);white-space:nowrap}

/* Création, premier temps : trois grands orbes, un par type. */
${P} .bd-kinds{display:flex;flex-wrap:wrap;justify-content:center;gap:clamp(16px,4vw,48px)}
${P} .bd-kindpick{--bd-k:${ACCENT};display:flex;flex-direction:column;align-items:center;gap:16px;width:200px;padding:20px 10px;
  border:0;border-radius:24px;background:none;color:${INK};font:inherit;cursor:pointer;transition:background .2s ease}
${P} .bd-kindpick[data-kind=presentation]{--bd-k:${VIOLET}}
${P} .bd-kindpick[data-kind=meeting]{--bd-k:${WARN}}
${P} .bd-kindpick:hover{background:color-mix(in srgb,${INK} 4%,transparent)}
${P} .bd-kindpick .bd-orb{--bd-orb:132px}
${P} .bd-kindpick .bd-orb svg{width:54px;height:54px}
${P} .bd-kindpick:hover .bd-orb{transform:translateY(-5px);border-color:var(--bd-k)}
${P} .bd-kindpick[aria-checked=true] .bd-orb{border-color:var(--bd-k);
  box-shadow:0 0 0 7px rgba(2,6,9,.6),0 0 0 8.5px color-mix(in srgb,var(--bd-k) 45%,transparent),0 14px 38px rgba(0,0,0,.5)}
${P} .bd-kindname{font-size:17px;font-weight:600;letter-spacing:.03em}
${P} .bd-kindtag{margin-top:-8px;font-size:10px;letter-spacing:.14em;text-transform:uppercase;color:${WARN}}
${P} .bd-kindtag[hidden]{display:none}
/* Slice 08 : un type à venir est lisible mais éteint ; son étiquette est neutre, pas une alerte. Inconnu : éteint. */
${P} .bd-kindpick[${DOM.availAttribute}=soon],${P} .bd-kindpick[${DOM.availAttribute}=unknown]{cursor:default}
${P} .bd-kindpick[${DOM.availAttribute}=soon] .bd-orb,${P} .bd-kindpick[${DOM.availAttribute}=unknown] .bd-orb{opacity:.42;filter:saturate(.3);border-style:dashed}
${P} .bd-kindpick[${DOM.availAttribute}=soon] .bd-kindname,${P} .bd-kindpick[${DOM.availAttribute}=unknown] .bd-kindname{color:${MUTED}}
${P} .bd-kindpick[${DOM.availAttribute}=soon]:hover,${P} .bd-kindpick[${DOM.availAttribute}=unknown]:hover{background:none}
${P} .bd-kindpick[${DOM.availAttribute}=soon]:hover .bd-orb,${P} .bd-kindpick[${DOM.availAttribute}=unknown]:hover .bd-orb{transform:none;border-color:inherit}
${P} .bd-kindtag[data-tone=soon]{color:${MUTED};border:1px solid color-mix(in srgb,${MUTED} 50%,transparent);border-radius:999px;padding:3px 9px;margin-top:-6px;white-space:nowrap}
@media(max-width:700px){${P} .bd-kindtag[data-tone=soon]{letter-spacing:.06em;padding:3px 7px}}
${P} .bd-kindnote{display:flex;flex-direction:column;align-items:center;gap:10px;max-width:52ch;margin:4px auto 0;text-align:center}
${P} .bd-kindnote[hidden]{display:none}
${P} .bd-kindnote p{margin:0;font-size:13px;line-height:1.5;color:${MUTED}}
${P} .bd-kindnote[data-tone=bad] p{color:#ffb3bd}
${P} .bd-kindnote[data-tone=wait] p{color:${INK}}
${P} .bd-kindnote small{font-size:11px;color:${MUTED};font-family:ui-monospace,SFMono-Regular,Consolas,monospace}
${P} .bd-kindnote small[hidden],${P} .bd-kindnote .bd-act[hidden]{display:none}
${P} .bd-row[${DOM.availAttribute}=soon] .bd-orb{opacity:.5;filter:saturate(.3);border-style:dashed}
${P} .bd-row[${DOM.availAttribute}=soon] .bd-pick{cursor:default}
${P} .bd-state[data-tone=soon]{color:${MUTED}}
/* Création, second temps : l'orbe du type choisi, un grand champ, un bouton. */
${P} .bd-named{display:flex;flex-direction:column;align-items:center;gap:26px;width:min(560px,100%)}
${P} .bd-named .bd-orb{--bd-k:${ACCENT};--bd-orb:116px}
${P} .bd-named .bd-orb svg{width:48px;height:48px}
${P} .bd-named[data-kind=presentation] .bd-orb{--bd-k:${VIOLET}}
${P} .bd-named[data-kind=meeting] .bd-orb{--bd-k:${WARN}}
${P} .bd-bigfield{box-sizing:border-box;width:100%;padding:10px 4px 12px;border:0;border-bottom:1.5px solid color-mix(in srgb,${INK} 24%,transparent);
  border-radius:0;background:none;color:${INK};font:inherit;font-size:clamp(20px,2.6vw,28px);text-align:center;letter-spacing:.02em;
  transition:border-color .2s ease}
${P} .bd-bigfield::placeholder{color:color-mix(in srgb,${MUTED} 80%,transparent)}
${P} .bd-bigfield:focus{outline:none;border-bottom-color:${ACCENT}}
${P} .bd-bigfield:focus-visible{outline:none}
${P} .bd-bigfield[aria-invalid=true]{border-bottom-color:${DANGER}}
${P} .bd-go{padding:13px 34px;font-size:14px;letter-spacing:.08em}
${P} .bd-fielderr{margin:-12px 0 0;font-size:12px;color:#ffb3bd;text-align:center}
${P} .bd-fielderr:empty{display:none}
${P} .bd-kindhint{margin:-12px 0 0;max-width:46ch;font-size:12px;line-height:1.5;color:${WARN};text-align:center}
${P} .bd-kindhint[hidden]{display:none}
${P} .bd-select{display:none}
${P} .bd-orbslot{display:contents}
${H} .bd-sr,${P} .bd-sr{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0,0,0,0);white-space:nowrap;border:0}
/* Le centre d'état ne réserve plus la largeur de la carte sous 820 px : elle se
   hisse au-dessus de sa rangée, avant le resserrement de 700 px (voir \`GEO\`). */
@media(min-width:${GEO.wideFrom}px){
  ${H} .bd-btn{max-width:${GEO.wideMaxWidth}px}
  ${H} .bd-title{white-space:normal;overflow-wrap:anywhere;display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:2}
}
@media(max-width:${GEO.liftBelow}px){
  ${H}{--bd-lift:${GEO.lift}px}
}
@media(max-width:${GEO.narrowBelow}px){
  ${H}{left:${GEO.narrowLeft}px;--bd-lift:${GEO.narrowLift}px}
  ${H} .bd-btn{min-width:150px;max-width:calc(100vw - ${GEO.narrowLeft + 18}px)}
}
/* Petit écran : des orbes plus petits, deux par rangée sur un téléphone. */
@media(max-width:700px){
  ${P} .bd-stage{padding:84px 16px 32px}
  ${P} .bd-x{top:14px;right:14px}
  ${P} .bd-back{top:14px;left:14px}
  ${P} .bd-row,${P} .bd-new{width:min(150px,calc(50% - 8px));--bd-orb:80px}
  ${P} .bd-orb svg{width:34px;height:34px}
  /* Les trois types restent sur une rangée (l'étiquette « Bientôt disponible » ne se coupe pas) ; deux par rangée
     seulement sur un téléphone étroit. */
  ${P} .bd-kinds{gap:16px}
  ${P} .bd-kindpick{width:min(144px,calc((100% - 32px) / 3));padding:20px 4px}
  ${P} .bd-kindpick .bd-orb{--bd-orb:96px}
}
@media(max-width:440px){
  ${P} .bd-kindpick{width:min(150px,calc(50% - 8px))}
}
@media(max-height:600px){
  ${P} .bd-stage{padding-top:72px;gap:22px}
}
@media(prefers-reduced-motion:reduce){
  ${H} .bd-wait::after,${P} .bd-wait::after{animation:none;width:100%;opacity:.6}
  ${P},${P} .bd-stage,${P} .bd-swap{animation:none}
  ${H} .bd-btn,${H} .bd-chev,${P} .bd-orb,${P} .bd-tools,${P} .bd-filter button{transition:none}
  /* Chaque règle du panneau qui pose une \`transition\` a sa ligne ici (test_reduced_motion relève toute durée non nulle) :
     retour, fermeture, actions, choix de type et de Board, grand champ du nom. */
  ${P} .bd-back,${P} .bd-x,${P} .bd-act,${P} .bd-kindpick,${P} .bd-pick,${P} .bd-still,${P} .bd-newpick,${P} .bd-bigfield{transition:none}
  /* Même spécificité que la règle qui anime, sinon elle perdrait la cascade. */
  ${H} .bd-pres[${DOM.presenceAttribute}=listening] .bd-pres-dot{animation:none}
}`;

  function installStyle(doc){
    if(doc.getElementById(DOM.styleId))return;
    const style=doc.createElement('style');
    style.id=DOM.styleId;style.textContent=STYLE;
    doc.head.appendChild(style);
  }

  /* ------------------------------------------------------------ contrôle */

  function createBoardsControl(deps){
    const doc=deps.document,host=deps.host,panel=deps.panel;
    const now=typeof deps.now==='function'?deps.now:()=>Date.now();
    const arm=deps.setInterval,disarm=deps.clearInterval;
    const later=deps.setTimeout,unlater=deps.clearTimeout;
    const log=typeof deps.log==='function'?deps.log:function(){};
    /* Les portes de la page, **passées plutôt que prises** : prises dans un
       global, ce contrôle serait inexerçable sous node. */
    const request=typeof deps.request==='function'?deps.request:null;
    const refresh=typeof deps.refresh==='function'?deps.refresh:null;
    const toast=typeof deps.toast==='function'?deps.toast:null;
    const askConfirm=typeof deps.confirm==='function'?deps.confirm:null;
    /* Ouvrir le gestionnaire profond sur un Board (Slice 08). */
    const inspect=typeof deps.inspect==='function'?deps.inspect:null;
    /* Une lecture tient le Studio par-dessus la page : vrai tant que les couches de la page
       (confirmation, gestionnaire) seraient cachées (voir `RUN_BLOCKED`). */
    const runBlocked=typeof deps.runBlocked==='function'?()=>!!deps.runBlocked():()=>false;
    /* Le panneau dit quand il s'ouvre ou se ferme (surfaces exclusives,
       docs/control-center-shell.md › Exclusive surfaces : la roue d'outils lui
       cède la place, et la lui prend). */
    const onOpenChange=typeof deps.onOpenChange==='function'?deps.onOpenChange:null;
    /* Slice 08 : la source de l'édition (`JarvisProductEdition.instance` : `state`, `subscribe`, `refresh`). Absente :
       tous les types restent disponibles, comme avant. */
    const editionSource=deps.edition&&typeof deps.edition.state==='function'?deps.edition:null;
    const editionView=()=>editionSource?editionSource.state():null;
    /* Les surfaces de développement que l'édition montre (sans source : celles d'avant la Slice 08). */
    const presenceOptions=()=>{const e=editionView();return {developerSurfaces:e?e.developerSurfaces:'visible'}};
    const openChanged=value=>{
      if(!onOpenChange)return;
      try{onOpenChange(value)}
      catch(error){log('warn','boards.open_change_failed',{error:String(error&&error.message||error)})}
    };

    let block=null,listing=null,session=null,listError=null,loading=false,loadSeq=0;
    /* La présence de la voix (Slice 02) : le bloc `interaction_mode` et le
       relevé `presentation` du **même** battement, jamais écrits par un clic.
       `otherModeSeenAtS` : heure murale (s) du dernier battement montrant un
       autre mode que PRESENTATION, confirmé par Core (voir `freshReport`). */
    let modeBlock=null,report=null,otherModeSeenAtS=null,presenceSpoken='';
    let pending=null,failure=null,editing=null,editError='',editDraft=null,opened=false,ticker=0,listSignature='';
    /* Filtre du panneau : `active` (en service) ou `archived`. */
    let view='active';
    const waits=new Set();

    installStyle(doc);
    const clear=el=>{while(el.firstChild)el.removeChild(el.firstChild)};
    const el=(tag,cls,content)=>{const n=doc.createElement(tag);if(cls)n.className=cls;if(content!==undefined)n.textContent=content;return n};
    const waitSeconds=()=>pending?Math.max(0,(now()-pending.since)/1000):0;
    const disable=(node,on)=>{if(on)node.setAttribute('aria-disabled','true');else node.removeAttribute('aria-disabled')};

    /* ---- la carte du bas-gauche : icône du type, type, titre, sous-ligne, présence */
    const trigger=el('button','bd-btn');
    trigger.id=DOM.triggerId;trigger.setAttribute('type','button');
    trigger.setAttribute('aria-haspopup','dialog');trigger.setAttribute('aria-expanded','false');
    trigger.setAttribute('aria-controls',DOM.panelId);
    const mark=el('span','bd-mark');mark.setAttribute('aria-hidden','true');
    let markKind=null,markIcon=null;
    const text_=el('span','bd-text');
    /* L'espace final sépare le type du titre dans le texte du bouton (« Assistant Jarvis »
       et non « AssistantJarvis ») ; en fin de bloc, il ne se voit pas. */
    const eyebrow=el('span','bd-eyebrow');eyebrow.id=DOM.kindId;
    const title=el('span','bd-title');title.id=DOM.titleId;
    const sub=el('span','bd-sub');sub.id=DOM.subId;
    const presence=el('span','bd-pres');presence.id=DOM.presenceId;presence.hidden=true;
    const presenceDot=el('span','bd-pres-dot');presenceDot.setAttribute('aria-hidden','true');
    const presenceText=el('span','bd-pres-text');
    presence.appendChild(presenceDot);presence.appendChild(presenceText);
    text_.appendChild(eyebrow);text_.appendChild(title);text_.appendChild(sub);text_.appendChild(presence);
    /* Chevron vers le haut : le panneau s'ouvre au-dessus de la carte. */
    const chev=el('span','bd-chev');chev.appendChild(icon(doc,'chevronUp',14));
    const triggerWait=el('span','bd-wait');triggerWait.setAttribute('aria-hidden','true');
    trigger.appendChild(mark);trigger.appendChild(text_);
    trigger.appendChild(chev);trigger.appendChild(triggerWait);
    host.appendChild(trigger);
    /* La séance se dit aussi à voix haute quand elle change : un refus d'entrée
       doit s'entendre, pas seulement se voir. Région de la carte, pas du panneau
       (fermé, il est caché, et sa région avec lui). */
    const presenceAnnounce=el('span','bd-sr');presenceAnnounce.id=DOM.presenceAnnounceId;
    presenceAnnounce.setAttribute('role','status');presenceAnnounce.setAttribute('aria-live','polite');
    host.appendChild(presenceAnnounce);

    /* ---- le sélecteur : un voile plein écran, un seul écran à la fois (`screen`) :
       `browse` (la grille des Boards), `kind` puis `name` (la création en deux temps). */
    panel.hidden=true;
    panel.setAttribute('role','dialog');
    panel.setAttribute('aria-modal','true');
    panel.setAttribute('aria-labelledby',DOM.headingId);
    panel.setAttribute('tabindex','-1');
    const stage=el('div','bd-stage');
    const heading=el('h2','','Boards');heading.id=DOM.headingId;
    const closer=el('button','bd-x');closer.id=DOM.closeId;closer.setAttribute('type','button');
    closer.setAttribute('aria-label','Fermer les Boards (Échap)');closer.appendChild(icon(doc,'close',20));
    const back=el('button','bd-back');back.id=DOM.backId;back.setAttribute('type','button');back.hidden=true;
    back.appendChild(icon(doc,'back',18));const backText=el('span','','Boards');back.appendChild(backText);
    const note=el('p','bd-note');note.id=DOM.noteId;note.hidden=true;note.setAttribute('role','status');
    const noteText=el('span','');const noteDetail=el('small','');
    note.appendChild(noteText);note.appendChild(noteDetail);
    const list=el('ul','bd-list');list.id=DOM.listId;list.setAttribute('aria-label','Boards');

    /* Filtre En service / Archivés : deux boutons à bascule, leurs comptes
       viennent de la liste relue. */
    const filter=el('div','bd-filter');filter.id=DOM.filterId;
    filter.setAttribute('role','group');filter.setAttribute('aria-label','Filtrer les Boards');
    const filterButtons={};
    for(const [key,label] of [['active','En service'],['archived','Archivés']]){
      const b=el('button','');b.setAttribute('type','button');b.setAttribute(DOM.filterAttribute,key);
      b.id=`${DOM.filterId}${key==='active'?'Active':'Archived'}`;
      b.appendChild(el('span','',label));
      const n=el('span','bd-count');n.setAttribute('data-role','count');b.appendChild(n);
      b.addEventListener('click',()=>{setView(key)});
      filter.appendChild(b);filterButtons[key]=b;
    }
    const archivedHint=el('p','bd-hint',ARCHIVED_HINT);archivedHint.hidden=true;

    const kindSelect=(id,label,value)=>{
      const select=el('select','bd-select');if(id)select.id=id;
      select.setAttribute('aria-label',label);select.setAttribute('title',label);
      const known=Object.keys(BOARD_KINDS);
      for(const kind of known.includes(value)||!value?known:known.concat([value])){
        const planned=PLANNED[kind];
        /* Court dans la liste (le sélecteur prend la largeur de sa plus longue option) ; la phrase entière
           est la ligne d'aide sous la rangée (`createKindHint`). */
        const o=el('option','',`${BOARD_KINDS[kind]||kind}${planned?` · ${planned.tag}`:''}`);
        o.value=kind;o.setAttribute('value',kind);
        if(kind===(value||DEFAULT_KIND)){o.selected=true;o.setAttribute('selected','')}
        select.appendChild(o);
      }
      select.value=value||DEFAULT_KIND;
      return select;
    };

    /* Un orbe : le grand rond de la grille, l'icône du type au centre. */
    const orbOf=(kind,size)=>{
      const orb=el('span','bd-orb');orb.setAttribute('aria-hidden','true');
      orb.appendChild(icon(doc,kind&&ICON[kind]?kind:'board',size||42));
      return orb;
    };

    /* « Nouveau Board » : le dernier orbe de la grille (en service seulement). Créé une fois,
       replacé en fin de liste à chaque peinture. */
    const newTile=el('li','bd-new');
    const newPick=el('button','bd-newpick');newPick.id=DOM.newBoardId;newPick.setAttribute('type','button');
    newPick.appendChild(orbOf('plus',40));
    newPick.appendChild(el('span','bd-name','Nouveau Board'));
    newTile.appendChild(newPick);

    /* La création, premier temps : le type, en trois grands orbes (radio). Le sélecteur
       natif reste la valeur du formulaire, caché : les orbes l'écrivent. */
    const kindScreen=el('div','bd-screen');kindScreen.setAttribute(DOM.screenAttribute,'kind');kindScreen.hidden=true;
    const kinds=el('div','bd-kinds');kinds.id=DOM.createKindPickId;
    kinds.setAttribute('role','radiogroup');kinds.setAttribute('aria-label','Type du nouveau Board (fixé à la création)');
    const kindPicks={};
    for(const kind of Object.keys(BOARD_KINDS)){
      const b=el('button','bd-kindpick');b.setAttribute('type','button');b.setAttribute('role','radio');
      b.setAttribute('data-kind',kind);b.setAttribute('aria-checked','false');
      b.appendChild(orbOf(kind,54));
      b.appendChild(el('span','bd-kindname',BOARD_KINDS[kind]));
      const tag=el('span','bd-kindtag',PLANNED[kind]?PLANNED[kind].tag:'');tag.setAttribute('data-role','kindtag');tag.hidden=!PLANNED[kind];
      b.appendChild(tag);
      if(PLANNED[kind])b.setAttribute('aria-description',PLANNED[kind].said);
      b.addEventListener('click',()=>{chooseKind(kind)});
      kinds.appendChild(b);kindPicks[kind]=b;
    }
    kindScreen.appendChild(kinds);
    /* Slice 08 : ce que l'édition dit des types (lecture, refus avec reprise, « bientôt »). */
    const kindNote=el('div','bd-kindnote');kindNote.id=DOM.kindNoteId;kindNote.setAttribute('role','status');kindNote.hidden=true;
    const kindNoteText=el('p','');const kindNoteDetail=el('small','');
    const kindRetry=el('button','bd-act','Réessayer');kindRetry.id=DOM.kindRetryId;kindRetry.setAttribute('type','button');kindRetry.hidden=true;
    kindRetry.addEventListener('click',()=>{if(!editionSource)return;log('info','boards.kinds_retry',{});kindFeedback='';editionSource.refresh();paintKinds()});
    kindNote.appendChild(kindNoteText);kindNote.appendChild(kindNoteDetail);kindNote.appendChild(kindRetry);
    kindScreen.appendChild(kindNote);
    /* Réponse à un clic sur un type à venir (« Assistant : bientôt disponible… »). Elle ne vit que tant que l'état de
       l'édition ne change pas : toute nouvelle lecture (`subscribe`), « Réessayer » ou une nouvelle création l'efface,
       et la note de l'édition (cause d'un refus, lecture en cours, « … arrivent bientôt ») reprend la main. */
    let kindFeedback='';

    /* La création, second temps : l'orbe du type choisi, le titre, Créer. */
    const nameScreen=el('div','bd-screen');nameScreen.setAttribute(DOM.screenAttribute,'name');nameScreen.hidden=true;
    const create=el('div','bd-named');
    const nameOrb=el('span','bd-orbslot');
    const createLabel=el('label','bd-sr','Titre du nouveau Board');createLabel.setAttribute('for',DOM.createInputId);
    const createInput=el('input','bd-bigfield');createInput.id=DOM.createInputId;
    createInput.setAttribute('type','text');createInput.setAttribute('autocomplete','off');
    createInput.setAttribute('placeholder','Titre du Board');createInput.setAttribute('maxlength',String(TITLE_MAX*2));
    createInput.setAttribute('aria-describedby',DOM.createErrorId);
    const createKind=kindSelect(DOM.createKindId,'Type du nouveau Board (fixé à la création)',defaultKindOf(editionView()));
    createKind.hidden=true;
    const createButton=el('button','bd-act primary bd-go','Créer le Board');createButton.id=DOM.createButtonId;
    createButton.setAttribute('type','button');
    const createError=el('p','bd-fielderr');createError.id=DOM.createErrorId;createError.setAttribute('role','alert');
    const createKindHint=el('p','bd-kindhint');createKindHint.id=DOM.createKindHintId;createKindHint.hidden=true;
    createKind.setAttribute('aria-describedby',DOM.createKindHintId);
    let nameOrbKind=null;
    const paintKindHint=()=>{
      const kind=text(createKind.value)||DEFAULT_KIND,planned=PLANNED[kind];
      createKindHint.textContent=planned?planned.said:'';createKindHint.hidden=!planned;
      create.setAttribute('data-kind',kind);
      for(const k of Object.keys(kindPicks))kindPicks[k].setAttribute('aria-checked',k===kind?'true':'false');
      if(nameOrbKind!==kind){nameOrbKind=kind;clear(nameOrb);nameOrb.appendChild(orbOf(kind,48))}
      if(screen==='name')heading.textContent=headingOf('name');
    };
    createKind.addEventListener('change',paintKindHint);
    /* Les orbes du type selon l'édition (Slice 08) : disponible = radio ordinaire ; à venir = `aria-disabled`, étiquette
       « Bientôt disponible » ; inconnu (Core pas encore lu) = `aria-disabled`, sans étiquette. Une seule ligne d'état. */
    let kindWaitTicker=0;
    function paintKinds(){
      const edition=editionView();
      const note=kindNoteOf(edition,now());
      for(const kind of Object.keys(kindPicks)){
        const b=kindPicks[kind],choice=kindChoiceOf(kind,edition);
        b.setAttribute(DOM.availAttribute,choice.state);
        disable(b,choice.state!=='available');
        const tag=walk(b).find(n=>n.getAttribute&&n.getAttribute('data-role')==='kindtag');
        const planned=PLANNED[kind];
        const said=choice.state==='soon'?SOON.tag:choice.state==='available'&&planned?planned.tag:'';
        if(tag){if(tag.textContent!==said)tag.textContent=said;tag.hidden=!said;tag.setAttribute('data-tone',choice.state==='soon'?'soon':'planned')}
        /* Inconnu : ce que dit la note (la cause d'un refus de lecture, sinon la lecture en cours), pour le lecteur
           d'écran aussi (QA runtime S08, m2). */
        const description=choice.state==='soon'?SOON.said(BOARD_KINDS[kind]||kind):choice.state==='available'&&planned?planned.said
          :choice.state==='unknown'?(note&&note.tone==='bad'?note.text:KIND_WAIT):'';
        if(description)b.setAttribute('aria-description',description);else b.removeAttribute('aria-description');
      }
      const said=kindFeedback||(note?note.text:'');
      kindNote.hidden=!said;
      kindNote.setAttribute('data-tone',kindFeedback?'info':note?note.tone:'');
      kindNote.setAttribute('role',note&&note.tone==='bad'&&!kindFeedback?'alert':'status');
      if(kindNoteText.textContent!==said)kindNoteText.textContent=said;
      const detail=!kindFeedback&&note?note.detail:'';
      if(kindNoteDetail.textContent!==detail)kindNoteDetail.textContent=detail;
      kindNoteDetail.hidden=!detail;
      kindRetry.hidden=!(note&&note.retry);
      /* Lecture en cours, choix du type montré : les secondes montent (RÈGLE ZÉRO) ; arrêté sinon. */
      const waiting=!!note&&note.tone==='wait'&&screen==='kind'&&opened;
      if(waiting&&!kindWaitTicker&&typeof arm==='function')kindWaitTicker=arm(()=>paintKinds(),1000);
      else if(!waiting&&kindWaitTicker){if(typeof disarm==='function')disarm(kindWaitTicker);kindWaitTicker=0}
    }
    create.appendChild(nameOrb);create.appendChild(createLabel);create.appendChild(createInput);create.appendChild(createKind);
    create.appendChild(createKindHint);create.appendChild(createError);create.appendChild(createButton);
    nameScreen.appendChild(create);

    const foot=el('div','bd-foot');
    const sessionLine=el('div','bd-session');sessionLine.id=DOM.sessionLineId;
    const newSession=el('button','bd-act');newSession.id=DOM.newSessionId;newSession.setAttribute('type','button');
    newSession.appendChild(icon(doc,'session',15));newSession.appendChild(el('span','','Nouvelle session'));
    const newSessionHint=el('p','',NEW_SESSION_HINT);newSessionHint.id=`${DOM.newSessionId}Hint`;
    newSession.setAttribute('aria-describedby',newSessionHint.id);
    foot.appendChild(newSession);foot.appendChild(sessionLine);foot.appendChild(newSessionHint);

    /* La grille et ce qui l'entoure. */
    const browseScreen=el('div','bd-screen');browseScreen.setAttribute(DOM.screenAttribute,'browse');
    browseScreen.appendChild(filter);browseScreen.appendChild(archivedHint);browseScreen.appendChild(list);browseScreen.appendChild(foot);

    const announce=el('span','bd-sr');announce.id=DOM.announceId;announce.setAttribute('aria-live','polite');

    stage.appendChild(heading);stage.appendChild(note);
    stage.appendChild(browseScreen);stage.appendChild(kindScreen);stage.appendChild(nameScreen);
    panel.appendChild(back);panel.appendChild(closer);panel.appendChild(stage);panel.appendChild(announce);

    /* ---------------------------------------------------------- écrans */

    let screen='browse';
    const headingOf=at=>at==='browse'?'Boards'
      :at==='name'?`Nouveau Board ${text(BOARD_KINDS[createKind.value]||createKind.value)}`.trim():'Nouveau Board';
    function go(next,options){
      const target=next==='kind'||next==='name'?next:'browse';
      const changed=target!==screen;
      screen=target;
      panel.setAttribute(DOM.screenAttribute,screen);
      browseScreen.hidden=screen!=='browse';kindScreen.hidden=screen!=='kind';nameScreen.hidden=screen!=='name';
      heading.textContent=headingOf(screen);
      back.hidden=screen==='browse';
      backText.textContent=screen==='name'?'Type':'Boards';
      back.setAttribute('aria-label',screen==='name'?'Revenir au choix du type':'Revenir aux Boards');
      if(changed){
        log('info','boards.screen_changed',{screen});
        /* Ce qui arrive glisse un peu ; l'écran quitté a déjà disparu. */
        const shown=screen==='browse'?list:screen==='kind'?kinds:create;
        if(shown.classList&&typeof shown.classList.remove==='function'){
          shown.classList.remove('bd-swap');void shown.offsetWidth;shown.classList.add('bd-swap')}
      }
      if(options&&options.focus===false)return;
      if(screen==='kind'){paintKinds();(kindPicks[text(createKind.value)]||kindPicks[defaultKindOf(editionView())]||kindPicks[DEFAULT_KIND]).focus()}
      else if(screen==='name')createInput.focus();
    }
    function chooseKind(kind){
      /* Slice 08 : un type à venir ou pas encore lu ne mène nulle part — aucune requête ; l'écran le dit. */
      const choice=kindChoiceOf(kind,editionView());
      if(choice.state!=='available'){
        /* À venir : la phrase « bientôt disponible ». Pas encore lu : la note de l'édition reste en place (sa cause,
           ou la lecture en cours) et elle est seulement redite — jamais remplacée par une attente. */
        const note=kindNoteOf(editionView(),now());
        kindFeedback=choice.state==='soon'?SOON.said(BOARD_KINDS[kind]||kind):'';
        announce.textContent=kindFeedback||(note?note.text:KIND_WAIT);
        log('info','boards.kind_unavailable_chosen',{kind,state:choice.state});
        paintKinds();
        return;
      }
      kindFeedback='';
      createKind.value=kind;paintKindHint();
      go('name');
    }
    function startCreate(){
      if(pending)return;
      createError.textContent='';kindFeedback='';
      /* Une lecture de l'édition tombée est reprise à l'entrée du choix (sans attendre son recul). */
      const edition=editionView();
      if(editionSource&&edition&&!edition.model&&(edition.status==='error'||edition.status==='idle'))editionSource.refresh();
      else if(editionSource&&typeof editionSource.ensure==='function')editionSource.ensure();
      go('kind');
    }
    function goBack(){
      if(screen==='name')go('kind');
      else if(screen==='kind'){go('browse',{focus:false});newPick.focus()}
    }
    paintKindHint();
    newPick.addEventListener('click',()=>{startCreate()});
    back.addEventListener('click',()=>{goBack()});
    if(editionSource&&typeof editionSource.subscribe==='function')editionSource.subscribe(()=>{
      /* L'état de l'édition a changé : sa note prime sur la réponse au dernier clic (QA runtime S08, M1). */
      kindFeedback='';
      /* Le défaut de Core arrive : le type proposé le suit tant que rien n'a été choisi. */
      if(screen!=='name'&&!pending){createKind.value=defaultKindOf(editionView());paintKindHint()}
      paintKinds();if(opened)paint(true);
    });

    /* ---------------------------------------------------------- peinture */

    function paintTrigger(){
      const view=triggerViewOf(block,pending,waitSeconds());
      const session=presenceOf(report,liveModeOf(modeBlock),presenceOptions());
      const shown=!!session&&session.shown;
      host.setAttribute(DOM.toneAttribute,view.tone);
      host.setAttribute(DOM.kindAttribute,view.kind);
      host.setAttribute(DOM.busyAttribute,pending&&(pending.kind==='switch'||pending.kind==='new_session')?'true':'false');
      host.setAttribute(DOM.presenceAttribute,session?session.state:'none');
      /* L'icône n'est refaite que lorsque le type change : la carte est repeinte
         chaque seconde. */
      if(markKind!==view.kind){
        markKind=view.kind;
        if(markIcon)mark.removeChild(markIcon);
        markIcon=icon(doc,view.kind&&ICON[view.kind]?view.kind:'board',18);
        mark.appendChild(markIcon);
      }
      const eyebrowText=`${view.eyebrow} `;
      if(eyebrow.textContent!==eyebrowText)eyebrow.textContent=eyebrowText;
      if(title.textContent!==view.title)title.textContent=view.title;
      if(sub.textContent!==view.sub)sub.textContent=view.sub;
      presence.hidden=!shown;
      if(presenceText.textContent!==(shown?session.line:''))presenceText.textContent=shown?session.line:'';
      if(session)presence.setAttribute(DOM.presenceAttribute,session.state);else presence.removeAttribute(DOM.presenceAttribute);
      /* Le code d'échec, tel que la trace le porte ; sans code, la phrase. */
      if(shown)presence.setAttribute('title',session.code||session.said);else presence.removeAttribute('title');
      /* Le nom commence par ce que la carte montre (le type puis le titre) : WCAG 2.5.3
         (orbital-ui Slice 09, axe-core). Le type prévu et la séance passent avant l'action. */
      const planned=view.planned?` ${view.planned.said}`:'';
      const heard=shown?` ${session.said}`:'';
      const label=view.tone==='ready'?`${view.eyebrow} ${view.title} : Board actif.${planned}${heard} Ouvrir la liste des Boards`
        :view.tone==='pending'?`${view.eyebrow} ${view.title} — ${view.sub}.${heard} Ouvrir la liste des Boards`
        :`Board ${view.title.toLowerCase()} (${view.sub}${view.code?` · ${view.code}`:''}).${heard} Ouvrir la liste des Boards`;
      trigger.setAttribute('aria-label',label);
      /* Infobulle courte : le titre et le type ; la séance garde son code. */
      trigger.setAttribute('title',view.tone==='ready'
        ?`Board actif : ${view.title} (${view.kindLabel}${view.planned?`, ${view.planned.tag}`:''})${shown?` · ${session.line}${session.code?` (${session.code})`:''}`:''}`
        :label);
      /* Une séance qui change se dit, une fois. Rien quand elle ne se montre pas. */
      const said=shown?session.said:'';
      if(said!==presenceSpoken){
        presenceSpoken=said;presenceAnnounce.textContent=said;
        if(session&&shown)log(session.tone==='bad'?'warn':'info','boards.voice_presence_shown',
          {state:session.state,code:session.code||null});
      }
      return view;
    }

    function paintNote(){
      let tone='',said='',detail='';
      if(pending&&pending.verifying){
        tone='wait';
        said=`${VERIFYING} ${Math.floor(waitSeconds())} s`;
        detail=pending.kind==='switch'
          ?`Vers « ${pending.title} » : le serveur n’a pas confirmé à temps, la bascule peut encore aboutir. Ne recommencez pas.`
          :'Le serveur n’a pas confirmé à temps : la nouvelle session peut encore s’ouvrir. Ne recommencez pas.';
      }else if(pending&&WAITING[pending.kind]){
        tone='wait';
        said=`${WAITING[pending.kind]} ${Math.floor(waitSeconds())} s`;
        if(pending.kind==='switch')detail=`Vers « ${pending.title} ». Les autres actions attendent la fin.`;
      }else if(failure){tone=failure.tone||'bad';said=failure.text;detail=failure.detail||''}
      else if(listError){tone='bad';said=`Liste des Boards illisible : ${listError.text}`;detail=listError.detail||''}
      note.hidden=!said;
      note.setAttribute('data-tone',tone);
      note.setAttribute('role',tone==='bad'?'alert':'status');
      if(noteText.textContent!==said)noteText.textContent=said;
      if(noteDetail.textContent!==detail)noteDetail.textContent=detail;
    }

    function signatureOfRows(rows){
      return JSON.stringify([rows,view,editing,editError,!!pending,loading,listing===null,runBlocked()]);
    }
    const currentRows=()=>rowsOf(listing,block,pending,editionSource?{view,now:now(),edition:editionView()}:{view,now:now()});

    function paintFilter(){
      const counts=countsOf(listing);
      for(const key of Object.keys(filterButtons)){
        const b=filterButtons[key],on=key===view;
        b.setAttribute('aria-pressed',on?'true':'false');
        const n=walk(b).find(x=>x.getAttribute&&x.getAttribute('data-role')==='count');
        const said=listing===null?'':String(counts[key]);
        if(n&&n.textContent!==said)n.textContent=said;
      }
      archivedHint.hidden=view!=='archived';
    }

    function setView(next){
      const target=next==='archived'?'archived':'active';
      if(target===view)return;
      view=target;editing=null;editError='';editDraft=null;
      log('info','boards.filter_changed',{view});
      paint(true);
      /* Une autre liste : elle commence en haut, jamais à la hauteur de la
         précédente ; « En service » montre le Board actif (QA S08 point 1). */
      list.scrollTop=0;
      const here=view==='active'&&[...list.children].find(li=>li.getAttribute&&li.getAttribute('data-active')==='true');
      if(here&&typeof here.scrollIntoView==='function')here.scrollIntoView({block:'nearest'});
    }

    function focusKey(){
      const at=doc.activeElement;
      if(!at||!at.getAttribute)return null;
      const id=at.getAttribute(DOM.boardAttribute);
      return id?{id,action:at.getAttribute(DOM.actionAttribute)}:null;
    }

    function findRowControl(id,action){
      for(const row of list.children)
        if(row.getAttribute(DOM.boardAttribute)===id)
          for(const node of walk(row))
            if(node.getAttribute&&node.getAttribute(DOM.actionAttribute)===action)return node;
      return null;
    }

    function paintList(force){
      const rows=currentRows();
      const signature=signatureOfRows(rows);
      if(!force&&signature===listSignature){paintRowWaits(rows);return rows}
      listSignature=signature;
      const kept=focusKey(),keptNew=doc.activeElement===newPick;
      clear(list);
      list.setAttribute('aria-label',view==='archived'?'Boards archivés':'Boards en service');
      if(listing===null){
        list.appendChild(el('li','bd-empty',loading?'Chargement des Boards…':'Liste non chargée.'));
      }else if(!rows.length){
        list.appendChild(el('li','bd-empty',view==='archived'?'Aucun Board archivé.':'Aucun Board.'));
      }
      for(const row of rows)
        list.appendChild(row.archived?archivedRow(row):row.board_id===editing?editRow(row):pickRow(row));
      const withNew=listing!==null&&view==='active';
      if(withNew){list.appendChild(newTile);disable(newPick,!!pending)}
      if(kept){const again=findRowControl(kept.id,kept.action);if(again)again.focus()}
      else if(keptNew&&withNew)newPick.focus();
      paintRowWaits(rows);
      return rows;
    }

    function pickRow(row){
      const li=el('li','bd-row');
      li.setAttribute(DOM.boardAttribute,row.board_id);li.setAttribute('data-kind',row.kind);
      li.setAttribute('data-active',row.active?'true':'false');
      li.setAttribute(DOM.busyAttribute,row.pending?'true':'false');
      const pick=el('button','bd-pick');pick.setAttribute('type','button');
      pick.setAttribute(DOM.boardAttribute,row.board_id);pick.setAttribute(DOM.actionAttribute,'switch');
      if(row.active)pick.setAttribute('aria-current','true');
      /* Le nom vient du contenu (titre, état, type, dernière ouverture) : il commence par ce que la ligne montre,
         ce que l'Accès vocal et WCAG 2.5.3 attendent (orbital-ui QA S09 P4, axe `label-content-name-mismatch`) ;
         l'action passe en description. */
      pick.setAttribute('aria-description',row.unavailable?SOON.row(row.kindLabel):row.active?'Board actif'
        :`Basculer sur ce Board${row.working?' (travail en arrière-plan)':''}`);
      disable(pick,row.unavailable||(!!pending&&!row.active));
      if(row.unavailable)li.setAttribute(DOM.availAttribute,'soon');
      const state=el('span','bd-state');state.setAttribute('data-role','state');
      pick.appendChild(orbOf(row.kind));pick.appendChild(textOf(row,state));
      pick.addEventListener('click',()=>{
        /* Slice 08 : un Board d'un type à venir ne s'ouvre pas ; aucune requête, la raison est dite. */
        if(row.unavailable){
          const said=SOON.row(row.kindLabel);announce.textContent=said;
          failure=Object.freeze({text:said,tone:'warn',detail:'board_kind_unavailable'});
          log('info','boards.switch_unavailable_kind',{board_id:row.board_id,kind:row.kind});paint(true);return}
        switchTo(row.board_id)});
      li.appendChild(pick);

      const rename=el('button','bd-icon');rename.setAttribute('type','button');
      rename.setAttribute(DOM.boardAttribute,row.board_id);rename.setAttribute(DOM.actionAttribute,'rename');
      rename.setAttribute('aria-label',`Renommer ${row.title}`);rename.setAttribute('title','Renommer');
      rename.appendChild(icon(doc,'rename',15));disable(rename,!!pending);
      rename.addEventListener('click',()=>{startEdit(row.board_id)});
      /* Gérer : au survol ou au clavier seulement (voir `.bd-tools`). */
      const tools=el('div','bd-tools');
      tools.appendChild(rename);
      tools.appendChild(inspectButton(row));
      li.appendChild(tools);

      const archive=el('button','bd-icon');archive.setAttribute('type','button');
      archive.setAttribute(DOM.boardAttribute,row.board_id);archive.setAttribute(DOM.actionAttribute,'archive');
      const archiveReason=!row.canArchive?row.archiveReason:runBlocked()?RUN_BLOCKED:'';
      archive.setAttribute('aria-label',archiveReason?`Archiver ${row.title} — impossible : ${archiveReason}`:`Archiver ${row.title}`);
      archive.setAttribute('title',archiveReason||'Archiver');
      archive.appendChild(icon(doc,'archive',15));disable(archive,!!archiveReason||!!pending);
      archive.addEventListener('click',()=>{archiveBoard(row.board_id)});
      tools.appendChild(archive);
      const wait=el('span','bd-wait');wait.setAttribute('aria-hidden','true');li.appendChild(wait);
      return li;
    }

    /* Titre et état sur une ligne, type et dernière ouverture dessous : ce
       qu'on lit pour choisir, sans que l'état ne rogne la date. */
    function textOf(row,state){
      const box=el('span','bd-text');
      const line=el('span','bd-line');
      const name=el('span','bd-name',row.title);name.setAttribute('title',row.title);
      line.appendChild(name);line.appendChild(state);
      const meta=el('span','bd-meta');
      const kind=el('span','bd-kind',row.kindLabel);kind.setAttribute('data-kind',row.kind);
      kind.setAttribute('data-role','kind');
      kind.setAttribute('title',`Type : ${row.kindLabel}${row.planned?` — ${row.planned}`:''}`);
      const when=el('span','',row.opened);
      when.setAttribute('data-role','opened');if(row.openedExact)when.setAttribute('title',row.openedExact);
      meta.appendChild(kind);meta.appendChild(when);
      box.appendChild(line);box.appendChild(meta);
      return box;
    }

    /* « Inspecter » : le gestionnaire profond sur ce Board, archivé compris. */
    function inspectButton(row){
      /* Une icône comme ses voisines (crayon, boîte) : un libellé visible
         rognait le type et la dernière ouverture de chaque ligne (372 px).
         Le glyphe dit « ouvrir ailleurs », le nom accessible et l'infobulle
         nomment le gestionnaire. */
      const b=el('button','bd-icon');b.setAttribute('type','button');
      b.setAttribute(DOM.boardAttribute,row.board_id);b.setAttribute(DOM.actionAttribute,'inspect');
      const blocked=runBlocked();
      b.setAttribute('aria-label',`Inspecter ${row.title} dans Sessions & Boards${blocked?` — impossible : ${RUN_BLOCKED}`:''}`);
      b.setAttribute('title',blocked?RUN_BLOCKED:'Inspecter dans Sessions & Boards (mémoire, Sessions, artefacts)');
      b.appendChild(icon(doc,'inspect',15));disable(b,blocked||!!pending);
      b.addEventListener('click',()=>{inspectBoard(row.board_id)});
      return b;
    }

    /* Un Board archivé : lisible, jamais ouvrable — pas de bouton de bascule,
       seule l'inspection est offerte. */
    function archivedRow(row){
      const li=el('li','bd-row');
      li.setAttribute(DOM.boardAttribute,row.board_id);li.setAttribute('data-kind',row.kind);
      li.setAttribute('data-active','false');li.setAttribute('data-archived','true');
      li.setAttribute(DOM.busyAttribute,'false');
      const still=el('div','bd-still');
      const state=el('span','bd-state','Archivé');state.setAttribute('data-role','state');
      still.appendChild(orbOf(row.kind));still.appendChild(textOf(row,state));
      li.appendChild(still);
      const tools=el('div','bd-tools');
      /* Slice 07 (refonte roue/dossier) : le Dossier d'un Board archivé se lit en plein écran, en lecture seule. */
      if(root.JarvisDossier&&typeof root.JarvisDossier.openBoard==='function')tools.appendChild(dossierButton(row));
      tools.appendChild(inspectButton(row));
      li.appendChild(tools);
      return li;
    }
    function dossierButton(row){
      const b=el('button','bd-icon');b.setAttribute('type','button');
      b.setAttribute(DOM.boardAttribute,row.board_id);b.setAttribute(DOM.actionAttribute,'dossier');
      const blocked=runBlocked();
      b.setAttribute('aria-label',`Lire le Dossier de ${row.title}${blocked?` — impossible : ${RUN_BLOCKED}`:' (lecture seule)'}`);
      b.setAttribute('title',blocked?RUN_BLOCKED:'Lire son Dossier (lecture seule)');
      b.appendChild(icon(doc,'dossier',15));disable(b,blocked||!!pending);
      b.addEventListener('click',()=>{
        if(runBlocked()){refuseDuringRun('dossier',{board_id:String(row.board_id)});return}
        log('info','boards.dossier_requested',{board_id:String(row.board_id)});
        const r=root.JarvisDossier.openBoard(String(row.board_id),{opener:trigger});
        if(r&&r.ok)close({focus:false});
      });
      return b;
    }

    function editRow(row){
      const li=el('li','bd-row');
      li.setAttribute(DOM.boardAttribute,row.board_id);li.setAttribute('data-kind',row.kind);
      li.setAttribute('data-active',row.active?'true':'false');
      li.setAttribute(DOM.busyAttribute,row.pending?'true':'false');
      const box=el('div','bd-edit');
      const field=el('input','bd-field');field.setAttribute('type','text');field.setAttribute('autocomplete','off');
      field.setAttribute(DOM.boardAttribute,row.board_id);field.setAttribute(DOM.actionAttribute,'title');
      field.setAttribute('aria-label',`Nouveau titre de ${row.title}`);
      field.value=editing===row.board_id&&editDraft!==null?editDraft:row.title;
      field.setAttribute('aria-invalid',editError?'true':'false');
      field.addEventListener('input',()=>{editDraft=field.value});
      const keys=event=>{
        if(event.key==='Enter'){event.preventDefault();saveEdit(row.board_id)}
        else if(event.key==='Escape'){event.preventDefault();event.stopPropagation&&event.stopPropagation();cancelEdit()}
      };
      field.addEventListener('keydown',keys);
      const save=el('button','bd-act primary','Enregistrer');save.setAttribute('type','button');
      save.setAttribute(DOM.boardAttribute,row.board_id);save.setAttribute(DOM.actionAttribute,'save');
      disable(save,!!pending);
      save.addEventListener('click',()=>{saveEdit(row.board_id)});
      const cancel=el('button','bd-act','Annuler');cancel.setAttribute('type','button');
      cancel.setAttribute(DOM.boardAttribute,row.board_id);cancel.setAttribute(DOM.actionAttribute,'cancel');
      cancel.addEventListener('click',()=>{cancelEdit()});
      box.appendChild(field);box.appendChild(save);box.appendChild(cancel);
      li.appendChild(box);
      const error=el('p','bd-rowerr',editError);error.setAttribute('role','alert');li.appendChild(error);
      const wait=el('span','bd-wait');wait.setAttribute('aria-hidden','true');li.appendChild(wait);
      return li;
    }

    /* Le texte d'état de chaque ligne, repeint à chaque seconde sans refaire
       la liste (le compteur monte, le focus ne bouge pas). */
    function paintRowWaits(rows){
      const byId=new Map(rows.map(r=>[r.board_id,r]));
      for(const li of list.children){
        const row=byId.get(li.getAttribute(DOM.boardAttribute));
        if(!row)continue;
        li.setAttribute(DOM.busyAttribute,row.pending?'true':'false');
        const state=walk(li).find(n=>n.getAttribute&&n.getAttribute('data-role')==='state');
        if(!state)continue;
        let said='',tone='';
        /* Court dans la ligne, pour ne pas manger le titre ; la phrase
           complète est dans le bandeau du panneau. */
        if(row.pending){said=`${pending&&pending.verifying?'Vérification':ROW_WAITING[row.pending]||'…'} · ${Math.floor(waitSeconds())} s`;tone='wait'}
        else if(row.archived)said='Archivé';
        else if(row.unavailable){said=SOON.tag;tone='soon'}
        else if(row.active)said='Actif';
        else if(row.working){said='En fond';tone='working'}
        if(state.textContent!==said)state.textContent=said;
        state.setAttribute('data-tone',tone);
        /* Une attente compte les secondes : jamais dans un nom (la phrase entière est dans le bandeau du panneau). */
        if(tone==='wait')state.setAttribute('aria-hidden','true');else state.removeAttribute('aria-hidden');
      }
    }

    function paintControls(){
      const busy=!!pending;
      const blocked=runBlocked();
      disable(createButton,busy);disable(newSession,busy||blocked||!(block&&block.available));
      /* La raison se lit sur le bouton (infobulle) et sous lui (l'aide du pied la remplace). */
      if(blocked)newSession.setAttribute('title',RUN_BLOCKED);else newSession.removeAttribute('title');
      const help=blocked?RUN_BLOCKED:NEW_SESSION_HINT;
      if(newSessionHint.textContent!==help)newSessionHint.textContent=help;
      newSessionHint.setAttribute('data-tone',blocked?'warn':'');
      createInput.setAttribute('aria-invalid',createError.textContent?'true':'false');
      const line=sessionLineOf(session);
      if(sessionLine.textContent!==line)sessionLine.textContent=line;
    }

    function paint(force){
      paintTrigger();
      if(!opened)return;
      paintFilter();paintNote();paintList(force);paintControls();
    }

    /* ---------------------------------------------------------- ouverture */

    function open(){
      if(opened)return;
      opened=true;failure=null;view='active';
      go('browse',{focus:false});
      panel.hidden=false;
      trigger.setAttribute('aria-expanded','true');
      paint(true);
      /* Liste déjà connue (réouverture) : le focus va au Board actif tout de
         suite. Sinon il attend sur le panneau et rejoint le Board actif dès que
         la liste arrive — à moins que l'utilisateur ne soit déjà ailleurs. */
      if(listing)focusActive();else panel.focus();
      /* Slice 08 : la disponibilité des types est lue à l'ouverture (Boards hérités, choix du type). */
      if(editionSource&&typeof editionSource.ensure==='function')editionSource.ensure();
      log('info','boards.panel_opened',{active_board_id:activeIdOf(block,listing)});
      openChanged(true);
      load().then(()=>{if(opened&&(doc.activeElement===panel||!doc.activeElement))focusActive()});
    }

    function close(options){
      if(!opened)return;
      opened=false;editing=null;editError='';editDraft=null;
      panel.hidden=true;
      go('browse',{focus:false});
      trigger.setAttribute('aria-expanded','false');
      if(options&&options.focus)trigger.focus();
      openChanged(false);
    }

    function focusActive(){
      const picks=walk(list).filter(n=>n.getAttribute&&n.getAttribute(DOM.actionAttribute)==='switch');
      const target=picks.find(n=>n.getAttribute('aria-current')==='true')||picks[0];
      if(target)target.focus();else createInput.focus();
    }

    /* ---------------------------------------------------------- lecture */

    /* Relire la liste et la Session. Jamais d'exception vers l'appelant : un
       échec se dit dans le panneau. Une réponse dépassée par une plus récente
       est ignorée. */
    async function load(){
      if(!request){listError={text:'la porte réseau de la page manque',detail:''};paint(true);return false}
      const mine=++loadSeq;
      loading=true;paint(true);
      let deadline=0;
      const expired=new Promise(resolve=>{deadline=later(()=>resolve('timeout'),DEADLINE_MS.list)});
      waits.add(deadline);
      try{
        const [boards,current]=await Promise.race([
          Promise.all([request(PATH.list),request(PATH.session).catch(error=>({__error:error}))]),
          expired.then(()=>{throw Object.assign(new Error(`pas de réponse après ${DEADLINE_MS.list/1000} s`),{code:'timeout'})}),
        ]);
        if(mine!==loadSeq)return false;
        listing=isObject(boards)?boards:{boards:[]};
        session=current&&current.__error?null:(isObject(current)?current.session:null);
        listError=null;
        return true;
      }catch(error){
        if(mine!==loadSeq)return false;
        const said=refusalOf(error);
        listError={text:said.code==='timeout'?`pas de réponse après ${DEADLINE_MS.list/1000} s`:said.text,
          detail:said.detail&&said.detail!==said.text?`${said.code} · ${said.detail}`:said.code};
        log('error','boards.list_failed',{code:said.code,status:said.status,error:said.detail});
        return false;
      }finally{
        if(waits.delete(deadline))unlater(deadline);
        if(mine===loadSeq){loading=false;paint(true)}
      }
    }

    /* Revenir à la vérité du serveur : statut canonique (la carte) et
       liste. Ne lève pas. */
    async function resync(){
      const jobs=[load()];
      if(refresh)jobs.push(Promise.resolve().then(()=>refresh()).catch(error=>{
        log('warn','boards.refresh_failed',{error:text(error&&error.message)||text(error)});
      }));
      await Promise.all(jobs);
    }

    /* ---------------------------------------------------------- actions */

    function startTicker(){
      if(ticker||typeof arm!=='function')return;
      ticker=arm(()=>{paint(false)},1000);
    }
    function stopTicker(){
      if(ticker&&typeof disarm==='function')disarm(ticker);
      ticker=0;
    }

    function fail(said,kind,data,options){
      /* `inline` : le refus est déjà dit à côté du champ (création,
         renommage) ; le bandeau le répéterait. */
      if(!(options&&options.inline))
        failure=Object.freeze({text:said.text,tone:said.tone||'bad',
          detail:said.detail&&said.detail!==said.text?`${said.code} · ${said.detail}`:(said.code||'')});
      announce.textContent=said.text;
      log(said.level||'error',`boards.${kind}_failed`,Object.assign({code:said.code,status:said.status||null,
        error:said.detail||''},data||{}));
      /* Le panneau fermé (ou l'utilisateur ailleurs) : l'infusion le dit. */
      if(toast&&(!opened||(options&&options.toast)))
        toast({title:TOAST_TITLE[kind]||'Boards',sub:said.text,kind:said.tone==='warn'?'warn':'bad'});
      paint(true);
    }
    const TOAST_TITLE=Object.freeze({switch:'Bascule de Board impossible',new_session:'Nouvelle session impossible',
      create:'Création de Board impossible',update:'Modification impossible',archive:'Archivage impossible',inspect:'Inspection impossible'});

    /* Une action : une seule à la fois, bornée dans le temps, et suivie d'une
       relecture du serveur quel que soit son sort. `call` rend la réponse. */
    async function run(kind,meta,call,onDone,options){
      if(pending)return null;
      if(!request){
        fail({code:'request_gate_missing',text:'La page ne peut pas écrire : la porte réseau manque.'},kind,meta);
        return null;
      }
      pending=Object.assign({kind,since:now()},meta||{});
      failure=null;
      startTicker();
      paint(true);
      log('info',`boards.${kind}_requested`,meta||{});
      let expired=false,handOver=null;
      /* Échéance passée : la requête peut ne jamais revenir. `handed` rend la
         main à l'appelant (verdict de la vérification, ou abandon). */
      const handed=new Promise(resolve=>{handOver=resolve});
      const ticket=later(()=>{
        waits.delete(ticket);
        if(!pending)return;
        expired=true;
        const waited=Math.round(waitSeconds());
        if(VERIFIABLE.has(kind)){
          verify(kind,meta,{code:'timeout',waited_s:waited},onDone).then(verdict=>handOver({__handed:true,verdict}));
          return;
        }
        handOver({__handed:true,verdict:'expired'});
        pending=null;stopTicker();
        fail({code:'timeout',status:null,detail:`délai ${waited} s`,
          text:`Pas de réponse au bout de ${waited} s : le résultat est inconnu. L’affichage a été relu ; vérifiez-le avant de recommencer.`},
          kind,Object.assign({waited_s:waited},meta||{}),{toast:true});
        resync();
      },DEADLINE_MS[kind]||15000);
      waits.add(ticket);
      try{
        const answer=await Promise.race([call(),handed]);
        if(answer&&answer.__handed)return answer.verdict==='done'?{}:null;
        /* Réponse tardive, arrivée après l'échéance : ignorée, la vérification
           (ou l'échec déjà dit) fait foi. */
        if(expired){const late=await handed;return late.verdict==='done'?{}:null}
        if(waits.delete(ticket))unlater(ticket);
        pending=null;stopTicker();
        log('info',`boards.${kind}_done`,meta||{});
        await resync();
        if(onDone)onDone(answer);
        return answer||{};
      }catch(error){
        if(expired){const late=await handed;return late.verdict==='done'?{}:null}
        if(waits.delete(ticket))unlater(ticket);
        const said=refusalOf(error);
        if(said.code==='core_transition_timeout'&&VERIFIABLE.has(kind)){
          /* 504 du relais : Core peut encore valider. On vérifie au lieu de
             dire un échec (le `finally` ne libère rien : `expired`). */
          expired=true;
          const verdict=await verify(kind,meta,{code:said.code,detail:said.detail},onDone);
          return verdict==='done'?{}:null;
        }
        pending=null;stopTicker();
        /* Dire l'échec **tout de suite**, puis relire le serveur : la relecture
           peut prendre des secondes (Core arrêté : connexion refusée après ses
           essais), et un écran muet pendant ce temps ne dit rien de ce qui
           vient d'arriver. La relecture ne touche pas à la phrase affichée. */
        fail(said,kind,meta,{toast:kind==='switch'||kind==='new_session',inline:!!(options&&options.inline)});
        await resync();
        return null;
      }finally{
        if(!expired){pending=null;stopTicker();paint(true)}
      }
    }

    const pause=ms=>new Promise(resolve=>{
      if(typeof later!=='function'){resolve();return}
      const t=later(()=>{waits.delete(t);resolve()},ms);waits.add(t)});

    /* Ce que le serveur dit maintenant de l'action : `done`, `unchanged`, ou
       `null` quand il n'est pas lisible. */
    function outcomeOf(kind,meta){
      if(kind==='switch'){
        if(listError||!block||!block.available)return null;
        return activeIdOf(block,listing)===String(meta.boardId)?'done':'unchanged';
      }
      /* Sans Session lue avant l'envoi, rien ne dit laquelle est « nouvelle ». */
      if(!meta||!meta.expected||listError||!isObject(session)||!session.jarvis_session_id)return null;
      return String(session.jarvis_session_id)!==String(meta.expected||'')?'done':'unchanged';
    }

    /* Issue inconnue : relire jusqu'à savoir (voir `VERIFY`). Une seule
       histoire à l'écran : bouton, bandeau et annonce disent « vérification »,
       puis le verdict ; l'infusion ne parle qu'au verdict. */
    async function verify(kind,meta,cause,onDone){
      pending=Object.assign({kind,since:now()},pending||{},{verifying:true});
      failure=null;startTicker();paint(true);
      announce.textContent=VERIFYING;
      log('warn',`boards.${kind}_unknown`,Object.assign({},cause||{},meta||{}));
      const began=now();
      for(;;){
        await resync();
        const verdict=outcomeOf(kind,meta);
        if(verdict==='done'){
          pending=null;stopTicker();
          log('info',`boards.${kind}_confirmed`,meta||{});
          if(onDone)onDone(null);
          paint(true);
          return 'done';
        }
        if(verdict==='unchanged'&&now()-began>=VERIFY.SETTLE_MS){
          pending=null;stopTicker();
          const here=text(block&&block.active&&block.active.title);
          fail({code:'not_applied',tone:'warn',level:'warn',detail:(cause&&cause.code)||'',
            text:kind==='switch'?`La bascule n’a pas eu lieu : « ${here} » reste actif. Vous pouvez recommencer.`
              :'La nouvelle session ne s’est pas ouverte : la conversation actuelle continue. Vous pouvez recommencer.'},
            kind,meta,{toast:true});
          return 'unchanged';
        }
        if(now()-began>=VERIFY.MAX_MS){
          pending=null;stopTicker();
          fail({code:'outcome_unknown',tone:'warn',level:'error',detail:(cause&&cause.code)||'',
            text:'Résultat toujours inconnu : le serveur ne répond pas. Vérifiez la liste des Boards avant de recommencer.'},
            kind,meta,{toast:true});
          return 'unknown';
        }
        await pause(VERIFY.EVERY_MS);
      }
    }

    const titleOf=id=>{const b=(isObject(listing)&&Array.isArray(listing.boards)?listing.boards:[]).find(x=>isObject(x)&&String(x.board_id)===id);return b&&text(b.title)?text(b.title):id};
    const post=(path,body,method)=>request(path,{method:method||'POST',
      headers:{'Content-Type':'application/json'},body:JSON.stringify(body||{})});

    /* `hint.title` : le titre connu de l'appelant (une alerte), quand la liste
       n'a pas encore été lue. */
    async function switchTo(boardId,hint){
      if(pending)return null;
      const id=String(boardId);
      if(id===activeIdOf(block,listing)){close({focus:true});return null}
      const listed=titleOf(id);
      const target=listed!==id?listed:(isObject(hint)&&text(hint.title))||id;
      /* Le type de la cible, s'il est déjà lu : la carte le montre pendant la bascule. */
      const row=(isObject(listing)&&Array.isArray(listing.boards)?listing.boards:[]).find(x=>isObject(x)&&String(x.board_id)===id);
      const boardKind=row?text(row.board_kind)||DEFAULT_KIND:'';
      return run('switch',{boardId:id,title:target,boardKind},()=>post(PATH.switch,{board_id:id}),answer=>{
        const said=`Board « ${target} » actif.`;
        announce.textContent=said;
        if(toast)toast({title:said,sub:'La voix et la conversation suivent ce Board. Le Board quitté garde son travail en cours.',kind:'ok'});
        if(answer&&answer.changed===false)log('info','boards.switch_noop',{board_id:id});
        close({focus:true});
      });
    }

    async function createBoard(){
      if(pending)return null;
      const check=validateTitle(createInput.value);
      if(!check.ok){
        createError.textContent=check.error;paintControls();
        log('info','boards.create_invalid',{reason:check.error});
        createInput.focus();
        return null;
      }
      createError.textContent='';
      let createdId=null;
      /* Le type n'est envoyé que choisi : absent, Core pose `assistant`. Fixé à la création (D02). */
      const kind=text(createKind.value)||DEFAULT_KIND;
      /* Slice 08 : jamais un type que Core n'a pas dit disponible (la requête partirait vers un refus ou, sans
         `board_kind`, vers le défaut d'une autre édition). */
      const choice=kindChoiceOf(kind,editionView());
      if(choice.state!=='available'){
        const note=kindNoteOf(editionView(),now());
        createError.textContent=choice.state==='soon'?SOON.said(BOARD_KINDS[kind]||kind):note?note.text:KIND_WAIT;paintControls();
        log('info','boards.create_kind_unavailable',{kind,state:choice.state});
        return null;
      }
      const body=kind===DEFAULT_KIND?{title:check.value}:{title:check.value,board_kind:kind};
      const result=await run('create',Object.assign({},body),async()=>{
        try{return await post(PATH.create,body)}
        catch(error){createError.textContent=refusalOf(error).text;throw error}
      },answer=>{
        createdId=answer&&isObject(answer.board)?String(answer.board.board_id):null;
        createInput.value='';createError.textContent='';createKind.value=defaultKindOf(editionView());paintKindHint();
        /* Créé : retour à la grille, le nouvel orbe y prend le focus. */
        go('browse',{focus:false});
        const said=`Board « ${check.value} » créé${kind===DEFAULT_KIND?'':` (${kindOf(kind).label})`}.`;
        announce.textContent=said;
        if(toast)toast({title:said,sub:'Il n’est pas encore ouvert : choisissez-le dans la liste pour y basculer.',kind:'ok'});
      },{inline:true});
      if(createdId){paint(true);const pick=findRowControl(createdId,'switch');if(pick)pick.focus()}
      else if(!result)createInput.focus();
      return result;
    }

    function startEdit(boardId){
      if(pending)return;
      editing=String(boardId);editError='';editDraft=null;
      paint(true);
      const field=findRowControl(editing,'title');
      if(field){field.focus();if(typeof field.select==='function')field.select()}
    }

    function cancelEdit(){
      const id=editing;
      editing=null;editError='';editDraft=null;
      paint(true);
      const back=id&&findRowControl(id,'rename');
      if(back)back.focus();
    }

    /* Le titre seul, en un `PATCH` : le type est fixé à la création (D02).
       Rien ne change : aucune requête. La ligne n'est repeinte qu'après
       relecture de la liste. */
    async function saveEdit(boardId){
      if(pending||editing!==String(boardId))return null;
      const id=editing,field=findRowControl(id,'title');
      const check=validateTitle(field?field.value:editDraft);
      if(!check.ok){editError=check.error;editDraft=field?field.value:editDraft;paint(true);
        const again=findRowControl(id,'title');if(again)again.focus();return null}
      const body={};
      if(check.value!==titleOf(id))body.title=check.value;
      if(!Object.keys(body).length){cancelEdit();return null}
      editDraft=check.value;
      const result=await run('update',Object.assign({boardId:id},body),async()=>{
        try{return await post(PATH.board(id),body,'PATCH')}
        catch(error){editError=refusalOf(error).text;throw error}
      },()=>{
        editing=null;editError='';editDraft=null;
        const parts=[];
        if(body.title!==undefined)parts.push(`renommé en « ${body.title} »`);
        announce.textContent=`Board ${parts.join(', ')}.`;
      },{inline:true});
      if(result){paint(true);const back=findRowControl(id,'rename');if(back)back.focus()}
      else if(editing){const again=findRowControl(id,'title');if(again)again.focus()}
      return result;
    }

    /* Une action éteinte pendant la lecture, déclenchée quand même (clavier, appel direct) :
       rien n'est ouvert, la raison est dite dans le bandeau du panneau et au journal. */
    function refuseDuringRun(kind,data){
      failure=Object.freeze({text:RUN_BLOCKED,tone:'warn',detail:'presentation_run'});
      announce.textContent=RUN_BLOCKED;
      log('info','boards.action_blocked_during_run',Object.assign({action:kind},data||{}));
      paint(true);
    }

    async function archiveBoard(boardId){
      if(pending)return null;
      if(runBlocked()){refuseDuringRun('archive',{board_id:String(boardId)});return null}
      const id=String(boardId),name=titleOf(id);
      if(id===activeIdOf(block,listing)){
        /* Refusé **ici**, sans aller-retour : le serveur répondrait 409
           `board_is_active`. Le bouton reste atteignable pour pouvoir le dire. */
        failure=Object.freeze({text:ARCHIVE_ACTIVE_REASON,tone:'warn',detail:'board_is_active'});
        announce.textContent=ARCHIVE_ACTIVE_REASON;
        log('info','boards.archive_refused_active',{board_id:id});
        paint(true);
        return null;
      }
      if(!askConfirm){
        fail({code:'confirm_missing',text:'Archivage non confirmé : la boîte de confirmation manque.'},'archive',{boardId:id});
        return null;
      }
      const yes=await askConfirm({title:`Archiver « ${name} » ?`,danger:true,confirmLabel:'Archiver',
        lines:['Le Board disparaît de la liste. Son contexte et ses références sont conservés.',
          'Le travail déjà lancé sur ce Board continue.',
          'Irréversible dans cette version : un Board archivé ne peut plus être rouvert.']});
      if(!yes){log('info','boards.archive_cancelled',{board_id:id});return null}
      return run('archive',{boardId:id,title:name},()=>post(PATH.archive(id),{}),()=>{
        const said=`Board « ${name} » archivé.`;
        announce.textContent=said;
        if(toast)toast({title:said,kind:'ok'});
        /* Sa ligne a disparu, et le focus avec elle : il revient au Board actif,
           sinon Échap et les flèches ne répondraient plus. */
        focusActive();
      });
    }

    /* « Inspecter » : remettre ce Board au gestionnaire profond. Une lecture,
       pas une bascule — permise pour un Board archivé. Le panneau se ferme
       (le gestionnaire prend tout l'écran) ; un refus d'ouvrir se dit dans le
       panneau, resté ouvert, et dans la console. Une erreur plus tardive du
       gestionnaire (promesse rejetée) passe par l'infusion. */
    function inspectBoard(boardId){
      if(pending)return false;
      if(runBlocked()){refuseDuringRun('inspect',{board_id:String(boardId)});return false}
      const id=String(boardId),name=titleOf(id);
      if(!inspect){
        fail({code:'workspace_manager_missing',text:INSPECT_MISSING},'inspect',{board_id:id});
        return false;
      }
      log('info','boards.inspect_requested',{board_id:id});
      let opening;
      try{opening=inspect(id,{opener:trigger})}
      catch(error){
        const code=text(error&&error.code)||'workspace_manager_failed';
        fail({code,detail:text(error&&error.message),
          text:code==='workspace_manager_missing'?INSPECT_MISSING
            :`Impossible d’inspecter « ${name} » : ${text(error&&error.message)||'le gestionnaire a refusé de s’ouvrir'}.`},
          'inspect',{board_id:id});
        return false;
      }
      close();
      Promise.resolve(opening).catch(error=>{
        /* Le panneau est fermé : l'infusion est la seule trace à l'écran, elle
           porte donc le code, comme le bandeau des autres refus. */
        const code=text(error&&error.code)||'workspace_manager_failed';
        fail({code,detail:text(error&&error.message),
          text:`Inspection de « ${name} » interrompue : ${text(error&&error.message)||'erreur du gestionnaire'} (${code}).`},
          'inspect',{board_id:id},{toast:true});
      });
      return true;
    }

    async function startNewSession(){
      if(pending)return null;
      if(runBlocked()){refuseDuringRun('new_session',{});return null}
      if(!(block&&block.available)){
        failure=Object.freeze({text:REFUSAL.core_unavailable,tone:'warn',detail:''});paint(true);return null}
      const boardTitle=text(block.active&&block.active.title);
      if(askConfirm){
        const yes=await askConfirm({title:'Démarrer une nouvelle session ?',confirmLabel:'Nouvelle session',
          lines:[`Nouvelle conversation avec Maestro, sur le Board « ${boardTitle} ».`,
            'Le Board, ses tâches et le travail en arrière-plan sont conservés.',
            'La conversation actuelle est close ; elle reste dans l’historique.']});
        if(!yes){log('info','boards.new_session_cancelled',{});return null}
      }
      /* `expected_session_id` : la Session que cet écran a lue. Si elle a déjà
         été close (autre onglet, voix), Core refuse `session_closed` au lieu
         d'en ouvrir une seconde. */
      const expected=isObject(session)&&session.jarvis_session_id?String(session.jarvis_session_id):null;
      return run('new_session',{title:boardTitle,expected},
        ()=>post(PATH.newSession,expected?{expected_session_id:expected}:{}),()=>{
          const said='Nouvelle session ouverte.';
          announce.textContent=said;
          if(toast)toast({title:said,sub:`Conversation neuve sur « ${boardTitle} ». Board et tâches conservés.`,kind:'ok'});
          close({focus:true});
        });
    }

    /* ---------------------------------------------------------- clavier */

    trigger.addEventListener('click',()=>{if(opened)close({focus:true});else open()});
    trigger.addEventListener('keydown',event=>{
      if(event.key==='ArrowDown'&&!opened){event.preventDefault();open()}
    });
    closer.addEventListener('click',()=>close({focus:true}));
    /* Le voile lui-même (hors de tout contenu) : un clic ferme, comme Échap. */
    panel.addEventListener('mousedown',event=>{
      if(event.target===panel||event.target===stage)close({focus:true});
    });
    /* Un voile modal garde le focus : Tab tourne dans ce qui se voit. */
    function trapTab(event){
      if(typeof panel.querySelectorAll!=='function')return;
      const items=[...panel.querySelectorAll('button,input,select,[tabindex]:not([tabindex="-1"])')]
        .filter(n=>!n.disabled&&n.getClientRects().length);
      if(!items.length)return;
      const first=items[0],last=items[items.length-1],at=doc.activeElement;
      if(event.shiftKey&&(at===first||at===panel||!panel.contains(at))){event.preventDefault();last.focus()}
      else if(!event.shiftKey&&(at===last||!panel.contains(at))){event.preventDefault();first.focus()}
    }
    createButton.addEventListener('click',()=>{createBoard()});
    createInput.addEventListener('keydown',event=>{
      if(event.key==='Enter'){event.preventDefault();createBoard()}
    });
    createInput.addEventListener('input',()=>{if(createError.textContent){createError.textContent='';paintControls()}});
    newSession.addEventListener('click',()=>{startNewSession()});
    panel.addEventListener('keydown',event=>{
      if(event.key==='Escape'){
        if(event.defaultPrevented)return;
        event.preventDefault();
        if(editing)cancelEdit();else if(screen!=='browse')goBack();else close({focus:true});
        return;
      }
      if(event.key==='Tab'){trapTab(event);return}
      const at=doc.activeElement;
      if(!at||!at.getAttribute||at.getAttribute(DOM.actionAttribute)!=='switch')return;
      const picks=walk(list).filter(n=>n.getAttribute&&n.getAttribute(DOM.actionAttribute)==='switch');
      const i=picks.indexOf(at);
      let next=-1;
      if(event.key==='ArrowDown'||event.key==='ArrowRight')next=Math.min(picks.length-1,i+1);
      else if(event.key==='ArrowUp'||event.key==='ArrowLeft')next=Math.max(0,i-1);
      else if(event.key==='Home')next=0;
      else if(event.key==='End')next=picks.length-1;
      if(next>=0){event.preventDefault();picks[next].focus()}
    });

    /* ---------------------------------------------------------- couture */

    /* La porte que `refreshStatus` appelle chaque seconde avec le bloc
       `boards` de `/api/status` — et, depuis la Slice 02, le bloc
       `interaction_mode` et le relevé `presentation` du même statut, que la
       carte rend en ligne de séance. Un changement de Board actif ou de Session
       venu d'ailleurs (voix, MCP, autre onglet) relit la liste si le panneau
       est ouvert. */
    function gate(next,nextMode,nextReport){
      const before=block?`${activeIdOf(block,null)}|${text(block.jarvis_session_id)}`:'';
      block=isObject(next)?next:null;
      modeBlock=isObject(nextMode)?nextMode:null;
      const mode=liveModeOf(modeBlock);
      if(modeBlock&&modeBlock.core_reachable===true&&mode&&mode!==PRESENTATION_MODE)otherModeSeenAtS=now()/1000;
      /* Un refus d'avant la bascule est écarté (`freshReport`) ; absent, le
         relevé vaut `null` : Voice hors ligne, rien n'est dit. */
      report=isObject(nextReport)?freshReport(nextReport,otherModeSeenAtS):null;
      const after=block?`${activeIdOf(block,null)}|${text(block.jarvis_session_id)}`:'';
      paint(false);
      if(opened&&!pending&&block&&after!==before&&before)load();
      return triggerViewOf(block,pending,waitSeconds());
    }

    /* Le sondage est tombé : ni Board ni séance ne sont plus confirmés. */
    function statusLost(){
      block=null;modeBlock=null;report=null;
      paint(false);
      return triggerViewOf(block,pending,waitSeconds());
    }

    paint(true);

    return {
      element:host,panel,trigger,
      gate,statusLost,open,close,load,
      switchTo,createBoard,startEdit,saveEdit,cancelEdit,archiveBoard,startNewSession,inspectBoard,setView,
      isOpen:()=>opened,
      pending:()=>pending,
      failure:()=>failure,
      rows:()=>currentRows(),
      view:()=>view,
      presentation:()=>triggerViewOf(block,pending,waitSeconds()),
      /* La séance que la carte peint (Slice 02), `null` sans relevé. */
      presence:()=>presenceOf(report,liveModeOf(modeBlock),presenceOptions()),
      waits:()=>waits.size,
      block:()=>block,
    };
  }

  /* Parcours d'un sous-arbre, sans `querySelector` : le double de DOM des
     tests n'en a pas, et le module n'en a pas besoin. */
  function walk(node,seen){
    const out=seen||[];
    out.push(node);
    for(const child of (node.children||[]))walk(child,out);
    return out;
  }

  /* Nom distinct de `api` : la page sert tous ses modules dans un seul
     `<script>`, où `api` est déjà sa porte réseau. */
  const BOARDS_API=Object.freeze({
    DOM,TITLE_MAX,DEADLINE_MS,VERIFY,PATH,REFUSAL,UNAVAILABLE,WAITING,ARCHIVE_ACTIVE_REASON,NEW_SESSION_HINT,STYLE,
    BOARD_KINDS,DEFAULT_KIND,PLANNED,ARCHIVED_HINT,INSPECT_MISSING,GEO,RUN_BLOCKED,
    PRESENCE,PRESENCE_TEXT,STALE_REPORT_MARGIN_S,presenceOf,freshReport,
    validateTitle,refusalOf,activeIdOf,workingIdsOf,triggerViewOf,rowsOf,sessionLineOf,kindOf,openedOf,countsOf,
    alertBoardOf,elsewhereOf,pillLabelOf,goToBoardFromAlert,
    SOON,KIND_WAIT,kindChoiceOf,defaultKindOf,kindNoteOf,
    installStyle,createBoardsControl});
  root.JarvisBoards=BOARDS_API;
  if(typeof module!=='undefined'&&module.exports)module.exports=BOARDS_API;

  if(typeof window==='undefined'||typeof document==='undefined')return;

  /* Le journal du module : une ligne `[boards] <événement> {json}` au niveau dit (Slice 08 : `panel_yield`
     et `hud_installed` passaient par un `console.info` à part). */
  function journal(level,event,data){
    const line=`[boards] ${event} ${JSON.stringify(data||{})}`;
    if(level==='error')console.error(line);
    else if(level==='warn')console.warn(line);
    else console.info(line);
  }

  function installJarvisBoards(){
    const host=document.getElementById(DOM.hostId),panel=document.getElementById(DOM.panelId);
    if(!host||!panel)
      throw Object.assign(
        new Error(`JarvisBoards : l’emplacement #${!host?DOM.hostId:DOM.panelId} manque dans control_center.html`),
        {code:'boards_host_missing'});
    /* Surfaces exclusives : le panneau Board et la roue d'outils ne sont
       jamais ouverts ensemble (docs/control-center-shell.md › Exclusive
       surfaces). Le nom de l'événement vient de la coque ; sa copie de repli
       est identique (testé). */
    const EXCLUSIVE_EVENT=(window.JarvisShell&&window.JarvisShell.EXCLUSIVE_EVENT)||'jarvis:shell-exclusive';
    const EXCLUSIVE_ID='board-panel';
    const control=createBoardsControl({
      document,host,panel,
      now:()=>Date.now(),
      setInterval:(fn,ms)=>window.setInterval(fn,ms),
      clearInterval:id=>window.clearInterval(id),
      setTimeout:(fn,ms)=>window.setTimeout(fn,ms),
      clearTimeout:id=>window.clearTimeout(id),
      request:typeof api==='function'?(path,init)=>api(path,init):undefined,
      refresh:typeof refreshStatus==='function'?()=>refreshStatus():undefined,
      toast:typeof toast==='function'?spec=>toast(spec):undefined,
      confirm:typeof confirmDialog==='function'?spec=>confirmDialog(spec):undefined,
      /* Le gestionnaire profond s'installe APRÈS ce module (même `<script>`) :
         il est cherché au clic, pas à l'installation. */
      /* `jvx-run` : posé par Variantes le temps d'une lecture (control_center_presentation_studio_explorer.js). */
      runBlocked:()=>document.documentElement.classList.contains('jvx-run'),
      onOpenChange:open=>document.dispatchEvent(new CustomEvent(EXCLUSIVE_EVENT,{detail:{id:EXCLUSIVE_ID,open}})),
      inspect:(id,options)=>{
        const manager=window.JarvisWorkspace;
        if(!manager||typeof manager.openBoard!=='function')
          throw Object.assign(new Error('window.JarvisWorkspace.openBoard absent'),{code:'workspace_manager_missing'});
        return manager.openBoard(id,options);
      },
      log:journal,
      /* Slice 08 : la disponibilité des types, lue sur Core par `control_center_product_edition.js` (installé avant). */
      edition:window.JarvisProductEdition&&window.JarvisProductEdition.instance||undefined,
    });
    /* Clic hors du contrôle : il se ferme. La boîte de confirmation de la
       page (archivage, nouvelle session) n'est pas « dehors ». */
    document.addEventListener('mousedown',event=>{
      if(!control.isOpen())return;
      const t=event.target,confirmBack=document.getElementById('confirmBack');
      if(host.contains(t)||panel.contains(t)||(confirmBack&&confirmBack.contains(t)))return;
      control.close();
    },true);
    /* Une autre surface exclusive s'ouvre (la roue) : le panneau lui cède la
       place, sans reprendre le focus (il est à elle). */
    document.addEventListener(EXCLUSIVE_EVENT,event=>{
      const d=event&&event.detail;
      if(!d||d.id===EXCLUSIVE_ID||!d.open||!control.isOpen())return;
      journal('info','boards.panel_yield',{to:String(d.id)});
      control.close();
    });
    /* Échap ferme aussi quand le focus a quitté le panneau (ligne retirée,
       clic sur un fond inerte). La confirmation de la page garde le sien. */
    document.addEventListener('keydown',event=>{
      if(event.key!=='Escape'||!control.isOpen()||event.defaultPrevented)return;
      const confirmBack=document.getElementById('confirmBack');
      if(panel.contains(event.target)||(confirmBack&&!confirmBack.hidden))return;
      control.close({focus:true});
    });
    window.JarvisBoardsControl=Object.freeze({
      gate:control.gate,statusLost:control.statusLost,presence:control.presence,
      open:control.open,close:control.close,isOpen:control.isOpen,
      presentation:control.presentation,failure:control.failure,pending:control.pending,rows:control.rows,
      /* Slice 07 : la bascule normale, pour « Aller au Board » des alertes. */
      switchTo:control.switchTo,
      /* Slice 08 : « Inspecter » ce Board dans le gestionnaire profond. */
      inspect:control.inspectBoard,
      activeId:()=>activeIdOf(control.block(),null),
    });
    journal('info','boards.hud_installed',{host:DOM.hostId,panel:DOM.panelId});
  }

  try{installJarvisBoards()}
  catch(error){
    console.error('[boards] boards.install_failed '
      +JSON.stringify({code:(error&&error.code)||null,error:String((error&&error.message)||error)}));
  }
})(typeof globalThis!=='undefined'?globalThis:this);
