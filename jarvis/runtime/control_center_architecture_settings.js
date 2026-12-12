/* Onglet « Architecture » de la page Réglages › Architecture & Agents
   (jarvis-architecture-agents-settings-editor, Slice 04).

   Projection et contrôleur du graphe d'architecture que sert le runtime : le composant ne connaît AUCUNE
   topologie. Il dessine les nœuds, endpoints, pools, ports et liaisons du snapshot (contrat :
   `tasks/jarvis-architecture-agents-settings-editor/docs/11-graph-wire-contract.md`, puis
   `docs/settings/architecture-tab.md`), et n'écrit que par l'adaptateur injecté :

     load()                                         -> snapshot              (lève une erreur `.code` sinon)
     setConnection(id, {base_revision, enabled})    -> résultat d'écriture
     createConnection({base_revision, source, target, channel}) -> résultat d'écriture
     removeConnection(id, {base_revision})          -> résultat d'écriture
     loadLayout()                                   -> {revision, positions}
     saveLayout({base_revision, positions})         -> {ok:true, layout} | {ok:false, status, code, reason, layout?}
     setNodeActivation(id, {base_revision, active}) -> résultat d'écriture   (FACULTATIF, hors contrat 11)
     loadActivity(after)                            -> {activities, latest, reset} (FACULTATIF, mode assistant)

   Résultat d'écriture : `{ok:true, snapshot}` ou `{ok:false, status, code, reason, snapshot?}`. Un échec de
   transport lève une erreur `.code` (`architecture_timeout`, `architecture_unreachable`) : l'issue est alors
   inconnue, et la vue est relue de force. Après CHAQUE écriture, l'écran affiche le snapshot renvoyé par le
   serveur, jamais un état supposé ; un refus sans snapshot déclenche une relecture ; `409` aussi.

   Glisser un nœud ne change que la disposition (`saveLayout`, révisée) ; aucune mutation de topologie. Zoom et
   déplacement de la vue (molette, boutons, clic droit maintenu) ne changent que l'affichage, rien n'est écrit.

   Page (retours Human du 25/10) : le graphe occupe toute la place ; par-dessus, en haut à droite, quatre boutons
   (Relire, Gestion, État, Légende) dont les trois derniers ouvrent un petit panneau ancré ; en bas à droite le zoom.
   « Gestion » sauvegarde et charge une architecture en fichier JSON par les seules routes ci-dessus : le serveur n'a
   aucune notion d'architecture enregistrée.

   Mode assistant Symphonia (maestro-brains-v1, Slice 06 ; docs/architecture-graph.md § 8) : le snapshot porte
   `maestro_brains` et, sur les nœuds Speech / Task / UI, `details.brain` (le rôle de Symphonia, ses mots, son agent).
   La page les rend tels quels : puce de l'agent sur le nœud, rôle dans l'inspecteur, « Ouvrir dans Symphonia »
   (`editor_url` servi), avis quand les rôles sont illisibles. Elle sonde le fil d'activité (`loadActivity`, toutes les
   3 s, 15 s après un échec, en pause quand la page est cachée) : chaque étape fait pulser le nœud et les liaisons que le
   serveur nomme (`targets`), puis le graphe est relu sans bruit (l'état a pu changer). Aucune pulsation inventée.

   Montage : `JarvisArchitectureSettings.mount(host, {adapter, onConfigureBrain, timeoutMs})`, qui rend un
   contrôleur (`destroy()` démonte). « Configurer… » appelle `onConfigureBrain(nodeId, detail)` (fenêtre de la
   Slice 05) ET émet `architecture:configure-brain` (CustomEvent qui bouillonne, `detail = {nodeId, field,
   source}`) sur l'hôte. Le style est injecté une fois (`#jarvisArchitectureSettingsStyle`) et ne contient que
   des jetons du thème (`--accent`, `--role-accent-*`…), jamais une couleur écrite ici. */
(function(root){
  'use strict';
  const STYLE_ID='jarvisArchitectureSettingsStyle';
  const DEFAULT_TIMEOUT_MS=15000;
  /* ROW laisse ~100 px entre deux rangs : deux libellés de liaisons opposées et leurs pointes y tiennent. */
  const NODE_W=208,NODE_H=170,COL=340,ROW=236,PAD=28,LAYOUT_STEP=16,BEND_STEP=60,LABEL_H=26;
  /* Au plus trois colonnes de modules : au-delà, les rangs se replient (lecture de gauche à droite conservée). */
  const MAX_COLS=3;
  /* Zoom de la vue : bornes, pas des boutons, seuil (px) au-delà duquel un clic droit devient un déplacement de vue. */
  const ZOOM_MIN=0.3,ZOOM_MAX=3,ZOOM_STEP=1.2,PAN_THRESHOLD=4;
  /* Fichier d'architecture (« Gestion ») : format reconnu à l'import. */
  const EXPORT_FORMAT='jarvis.architecture';
  const clampZoom=z=>{const v=Number(z);return Math.min(ZOOM_MAX,Math.max(ZOOM_MIN,Number.isFinite(v)&&v>0?v:1))};
  /* Vue = translation (x, y, pixels du canevas) puis échelle z. Zoom autour d'un point `px, py` du canevas : rend la
     vue {x, y, z} où le point du monde qui était sous le curseur y reste. */
  const zoomAnchor=(view,z1,px,py)=>{const k=z1/view.z;return {x:px-(px-view.x)*k,y:py-(py-view.y)*k,z:z1}};
  /* Facteur de zoom d'un cran de molette (lignes et pages ramenées en pixels) : vers soi = zoom avant. */
  const wheelFactor=ev=>{const unit=ev&&ev.deltaMode===1?16:ev&&ev.deltaMode===2?400:1;return Math.exp(-(Number(ev&&ev.deltaY)||0)*unit*0.0015)};
  const UNKNOWN_OUTCOME=new Set(['architecture_timeout','architecture_unreachable']);
  /* Fil d'activité des cerveaux (mode assistant) : rythme de sonde, rythme après un échec, durée d'une pulsation. */
  const ACTIVITY_MS=3000,ACTIVITY_BACKOFF_MS=15000,ACTIVITY_UNSUPPORTED_MS=60000,PULSE_MS=1800,ACTIVITY_KEEP=6;
  const ROLE_WORDS={speech:'Speech',task:'Task',ui:'UI'};
  const PHASE_WORDS={woken:'réveillé',started:'au travail',noop:'rien à faire',completed:'terminé',failed:'en échec'};
  const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const own=(o,k)=>!!o&&Object.prototype.hasOwnProperty.call(o,k);
  const clone=v=>JSON.parse(JSON.stringify(v));

  /* Vocabulaire d'affichage des valeurs énumérées du contrat (chaînes stables). Une valeur inconnue s'affiche
     telle quelle : la page ne la réinterprète pas. */
  const CHANNEL={audio:'audio',request:'requête',response:'réponse',tool_call:'appel d’outil',event:'événement',speech:'parole'};
  const CHANNEL_LEGEND={audio:'Flux audio',request:'Flux de requête',response:'Flux de réponse',tool_call:'Appel d’outil',event:'Événement',speech:'Parole demandée',other:'Autre canal'};
  const MUTABILITY={
    required_locked:['Obligatoire, verrouillée','Le runtime en a besoin : elle ne peut être ni désactivée ni supprimée.'],
    toggleable:['Modifiable','Vous pouvez l’activer ou la désactiver ici.'],
    creatable_removable:['Ajoutée, supprimable','Liaison facultative : vous pouvez la supprimer, et la recréer depuis un port compatible.'],
    governed:['Gouvernée','Elle suit un réglage du cerveau : lecture seule sur le graphe.'],
  };
  const STATE={active:['Actif','ok'],inactive:['Inactif','off'],shadow:['Ombre : observe sans agir','shadow'],unavailable:['Indisponible','bad']};
  const APPLIES={live:'immédiatement',next_turn:'au prochain tour de parole',core_restart:'au prochain démarrage de Core',voice_restart:'au prochain démarrage de la voix'};
  /* Valeurs d'`applies` qui attendent un redémarrage : aucun agent ne redémarre JARVIS (CLAUDE.md), la page le dit. */
  const RESTART_WHO={core_restart:'Core',voice_restart:'la voix'};
  const appliesText=a=>APPLIES[a]||(a?'selon « '+a+' »':'');
  const KIND={brain:'Cerveau',endpoint:'Endpoint',pool:'Pool'};
  const ENDPOINT={audio_input:'Entrée audio',audio_output:'Sortie audio'};
  const ACCENTS=['violet','sky','lime','teal','amber','rose','indigo','orange','cyan'];
  const ACCENT_TOKEN=/^[a-z][a-z0-9-]{0,31}$/;

  /* Pictogrammes dessinés (même trait partout) ; choisis par `kind` / `endpoint_type`, jamais par identifiant. */
  const G={
    brain:'<path d="M9.5 4.5a2.8 2.8 0 0 0-2.8 2.8v.4A2.9 2.9 0 0 0 4.5 10.5a2.9 2.9 0 0 0 1.1 4.4 2.9 2.9 0 0 0 3.9 4 2 2 0 0 0 2.5-1.6V6.2a2 2 0 0 0-2.5-1.7Z"/><path d="M14.5 4.5a2.8 2.8 0 0 1 2.8 2.8v.4a2.9 2.9 0 0 1 2.2 2.8 2.9 2.9 0 0 1-1.1 4.4 2.9 2.9 0 0 1-3.9 4A2 2 0 0 1 12 17.3"/><path d="M8.5 10.5h1.8M13.7 13.5h1.8"/>',
    microphone:'<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5.5 11a6.5 6.5 0 0 0 13 0M12 17.5V21M8.5 21h7"/>',
    speaker:'<path d="M4 9.5h3.5L12.5 5.5v13l-5-4H4Z"/><path d="M16 9a4.2 4.2 0 0 1 0 6M18.6 6.5a8 8 0 0 1 0 11"/>',
    pool:'<circle cx="9" cy="8.5" r="3"/><path d="M3.5 19.5a5.5 5.5 0 0 1 11 0"/><circle cx="16.8" cy="9.5" r="2.4"/><path d="M15.6 14.3a4.8 4.8 0 0 1 5 5.2"/>',
    node:'<rect x="4.5" y="4.5" width="15" height="15" rx="3"/><path d="M9 12h6"/>',
    lock:'<rect x="5.5" y="10.5" width="13" height="9" rx="2"/><path d="M8.5 10.5V8a3.5 3.5 0 0 1 7 0v2.5"/>',
    on:'<rect x="3" y="7.5" width="18" height="9" rx="4.5"/><circle cx="16.5" cy="12" r="2.4" fill="currentColor"/>',
    off:'<rect x="3" y="7.5" width="18" height="9" rx="4.5"/><circle cx="7.5" cy="12" r="2.4"/>',
    plug:'<path d="M9 3.5V8M15 3.5V8M7 8h10v2.8a5 5 0 0 1-10 0ZM12 15.8v4.7"/>',
    governed:'<path d="M14 4.5h5.5V10M19.5 4.5 12 12"/><path d="M18 14v4.5a1 1 0 0 1-1 1H5.5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1H10"/>',
    clock:'<circle cx="12" cy="12" r="8"/><path d="M12 8v4.2l2.8 1.8"/>',
    more:'<circle cx="6" cy="12" r="1.5" fill="currentColor"/><circle cx="12" cy="12" r="1.5" fill="currentColor"/><circle cx="18" cy="12" r="1.5" fill="currentColor"/>',
    sliders:'<path d="M4 7h9M17 7h3M4 17h3M11 17h9"/><circle cx="15" cy="7" r="2"/><circle cx="9" cy="17" r="2"/>',
    refresh:'<path d="M19 12a7 7 0 1 1-2.1-5"/><path d="M19.5 4.5V9H15"/>',
    close:'<path d="M6.5 6.5l11 11M17.5 6.5l-11 11"/>',
    voice:'<path d="M4 12h1.5M7.5 8.5v7M11 5.5v13M14.5 8v8M18 10.5v3M20 12h.5"/>',
    pulse:'<path d="M3 12h4l2.5-6 4 12 2.5-6H21"/>',
    link:'<path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7L11.5 6.8"/><path d="M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1.5-1.5"/>',
    layers:'<path d="m12 4 8.5 4.5L12 13 3.5 8.5Z"/><path d="m3.5 12.5 8.5 4.5 8.5-4.5M3.5 16.5 12 21l8.5-4.5"/>',
    reset:'<path d="M4 12a8 8 0 1 0 2.4-5.7"/><path d="M4 4v4.5h4.5"/>',
    chevron:'<path d="m9 6 6 6-6 6"/>',
    plus:'<path d="M12 5v14M5 12h14"/>',
    minus:'<path d="M5 12h14"/>',
    fit:'<path d="M4 9V5a1 1 0 0 1 1-1h4M15 4h4a1 1 0 0 1 1 1v4M20 15v4a1 1 0 0 1-1 1h-4M9 20H5a1 1 0 0 1-1-1v-4"/><circle cx="12" cy="12" r="2.5"/>',
    download:'<path d="M12 4v11M7 10l5 5 5-5M5 20h14"/>',
    upload:'<path d="M12 15V4M7 9l5-5 5 5M5 20h14"/>',
  };
  const glyph=(name,cls)=>`<svg class="${cls||'arch-g'}" viewBox="0 0 24 24" aria-hidden="true" focusable="false">${G[name]||G.node}</svg>`;
  const MUT_GLYPH={required_locked:'lock',toggleable:'on',creatable_removable:'plug',governed:'governed'};

  function logError(code,error,context){
    try{root.console&&root.console.error(code,error,context||{})}catch(_e){/* intentionnel : console absente, l'erreur est déjà à l'écran */}
    try{if(typeof root.obsClientLog==='function')root.obsClientLog('error','ERROR',code,{message:String(error&&error.message||error),...(context||{})})}
    catch(_e){/* intentionnel : le journal ne doit pas casser la page */}
  }
  function logInfo(code,data){try{root.console&&root.console.info(code,data||{})}catch(_e){/* intentionnel : idem */}}
  function codedError(code,message,extra){const e=new Error(message);e.code=code;return Object.assign(e,extra||{})}

  /* Échéance propre au composant : un adaptateur qui ne répond jamais ne fige pas l'écran. */
  function withDeadline(promise,ms,what){
    let timer=null;
    const guard=new Promise((_ok,ko)=>{timer=setTimeout(()=>ko(codedError('architecture_timeout',`Pas de réponse pour « ${what} » après ${Math.round(ms/1000)} s.`)),ms)});
    return Promise.race([Promise.resolve().then(()=>promise),guard]).finally(()=>clearTimeout(timer));
  }

  /* --- normalisation du snapshot ------------------------------------------ */
  function normalizeSnapshot(data){
    if(!data||typeof data!=='object'||!Array.isArray(data.nodes)||!Array.isArray(data.connections))
      throw codedError('architecture_payload_invalid','La réponse ne contient pas de liste de nœuds et de liaisons.');
    const str=v=>v==null?'':String(v);
    const nodes=data.nodes.filter(n=>n&&typeof n==='object'&&str(n.id).trim()).map(n=>({...n,id:str(n.id),label:str(n.label)||str(n.id),
      kind:str(n.kind)||'brain',state:str(n.state)||'unavailable',state_reason:str(n.state_reason),
      activation:n.activation&&typeof n.activation==='object'?{mutable:n.activation.mutable===true,reason:str(n.activation.reason)}:{mutable:false,reason:''},
      configurable:n.configurable===true,system:n.system===true,
      ports:Array.isArray(n.ports)?n.ports.filter(p=>p&&typeof p==='object'&&str(p.id)).map(p=>({...p,id:str(p.id),direction:p.direction==='in'?'in':'out',channel:str(p.channel),family:str(p.family)})):[]}));
    const ids=new Set(nodes.map(n=>n.id));
    const all=data.connections.filter(c=>c&&typeof c==='object'&&str(c.id)&&c.source&&c.target).map(c=>({...c,id:str(c.id),
      source:{node:str(c.source.node),port:str(c.source.port)},target:{node:str(c.target.node),port:str(c.target.port)},
      channel:str(c.channel),purpose:str(c.purpose),enabled:c.enabled===true,mutability:str(c.mutability)||'required_locked',
      locked_reason:str(c.locked_reason),impact_when_disabled:str(c.impact_when_disabled),applies:str(c.applies),
      pending:c.pending&&typeof c.pending==='object'?{enabled:c.pending.enabled===true,applies:str(c.pending.applies)}:null,
      governed_by:c.governed_by&&typeof c.governed_by==='object'?c.governed_by:null,binding:str(c.binding),
      /* Mode assistant : mots de l'arête (serveur) et repli (L7 : la parole historique, seulement Speech non lié). */
      label:str(c.label),fallback:c.fallback===true}));
    const connections=all.filter(c=>ids.has(c.source.node)&&ids.has(c.target.node)&&c.source.node!==c.target.node);
    const creatable=Array.isArray(data.creatable)?data.creatable.filter(o=>o&&o.source&&o.target&&ids.has(str(o.source.node))&&ids.has(str(o.target.node))):[];
    const va=data.voice_architecture&&typeof data.voice_architecture==='object'?data.voice_architecture:null;
    return {...data,revision:data.revision==null?null:str(data.revision),nodes,connections,creatable,
      voice_architecture:va?{id:str(va.id),label:str(va.label)||str(va.id),settings_target:str(va.settings_target)||'architecture_compat'}:null,
      dropped:(data.nodes.length-nodes.length)+(data.connections.length-connections.length),
      versionMismatch:data.schema_version!==1};
  }

  /* Disposition automatique, générique : endpoints à gauche (entrées puis sorties), puis rangs par distance
     depuis eux en suivant les liaisons, une colonne par rang. Au-delà de `maxCols` colonnes, un nœud se place
     dans la case libre la plus proche sous son parent (grille repliée : pas de graphe hors cadre). Sert tant
     qu'aucune position n'est enregistrée pour un nœud. */
  function autoLayout(snapshot,maxCols){
    const limit=Math.max(1,Math.floor(Number(maxCols))||3);
    const rank=new Map(),out=new Map();
    for(const c of snapshot.connections){if(!out.has(c.source.node))out.set(c.source.node,[]);out.get(c.source.node).push(c.target.node)}
    const endpoints=snapshot.nodes.filter(n=>n.kind==='endpoint');
    const queue=[];
    for(const n of endpoints){rank.set(n.id,0);queue.push(n.id)}
    if(!queue.length&&snapshot.nodes[0]){rank.set(snapshot.nodes[0].id,0);queue.push(snapshot.nodes[0].id)}
    while(queue.length){
      const id=queue.shift();
      for(const t of out.get(id)||[])if(!rank.has(t)){rank.set(t,rank.get(id)+1);queue.push(t)}
    }
    let spare=Math.max(0,...rank.values())+1;
    for(const n of snapshot.nodes)if(!rank.has(n.id))rank.set(n.id,spare);
    const order=[...snapshot.nodes].sort((a,b)=>rank.get(a.id)-rank.get(b.id)||((a.kind==='endpoint'&&b.kind==='endpoint')?
      ((a.endpoint_type==='audio_output')-(b.endpoint_type==='audio_output')):0));
    const parent=new Map();
    for(const c of snapshot.connections)if(rank.get(c.target.node)===rank.get(c.source.node)+1&&!parent.has(c.target.node))parent.set(c.target.node,c.source.node);
    const cell=new Map(),taken=new Set(),free=(c,r)=>!taken.has(c+':'+r);
    const put=(id,c,r)=>{cell.set(id,[c,r]);taken.add(c+':'+r)};
    for(const n of order){
      const r=rank.get(n.id);
      if(r<limit){let row=0;while(!free(r,row))row+=1;put(n.id,r,row);continue}
      const [pc,pr]=cell.get(parent.get(n.id))||[limit-1,0];
      let done=false;
      for(let row=pr+1;!done;row+=1)for(let d=0;d<limit&&!done;d+=1)for(const c of d?[pc-d,pc+d]:[pc])
        if(!done&&c>=0&&c<limit&&free(c,row)){put(n.id,c,row);done=true}
    }
    const pos={};
    for(const [id,[c,r]] of cell)pos[id]={x:PAD+c*COL,y:PAD+r*ROW+(c%2?ROW/3:0)};
    return pos;
  }

  /* --- géométrie des liaisons ---------------------------------------------- */
  function border(cx,cy,dx,dy,grow){
    const hw=NODE_W/2+grow,hh=NODE_H/2+grow;
    const t=Math.min(dx?hw/Math.abs(dx):Infinity,dy?hh/Math.abs(dy):Infinity);
    return [cx+dx*t,cy+dy*t];
  }
  /* Une liaison est une courbe quadratique : droite quand rien ne gêne, arquée pour séparer deux liaisons entre
     les mêmes nœuds (sens opposés compris) et pour contourner un nœud qui serait sur son chemin. */
  function quad(g,t){const u=1-t;return [u*u*g.x1+2*u*t*g.cx+t*t*g.x2,u*u*g.y1+2*u*t*g.cy+t*t*g.y2]}
  const unit=(x,y)=>{const l=Math.hypot(x,y)||1;return [x/l,y/l]};
  function curve(a,b,off){
    const ax=a.x+NODE_W/2,ay=a.y+NODE_H/2,bx=b.x+NODE_W/2,by=b.y+NODE_H/2;
    const [dx,dy]=unit(bx-ax,by-ay);
    /* Contrôle à 2×off du milieu : le sommet de l'arc est à `off` de la droite des centres. */
    const cx=(ax+bx)/2-dy*off*2,cy=(ay+by)/2+dx*off*2;
    const [sx,sy]=off?unit(cx-ax,cy-ay):[dx,dy],[ex,ey]=off?unit(cx-bx,cy-by):[-dx,-dy];
    const [x1,y1]=border(ax,ay,sx,sy,4),[x2,y2]=border(bx,by,ex,ey,8);
    return {x1,y1,cx:off?cx:(x1+x2)/2,cy:off?cy:(y1+y2)/2,x2,y2};
  }
  function rectOf(p,grow){return {l:p.x-grow,t:p.y-grow,r:p.x+NODE_W+grow,b:p.y+NODE_H+grow}}
  function crossings(g,rects){
    let n=0;
    /* Un point hors du monde (x ou y négatif) compte comme un obstacle : le canevas ne défile pas vers la gauche. */
    for(let i=1;i<20;i+=1){const [x,y]=quad(g,i/20);if(x<PAD/2||y<PAD/2)n+=3;for(const r of rects)if(x>r.l&&x<r.r&&y>r.t&&y<r.b)n+=1}
    return n;
  }
  function routeEdges(connections,nodeIds,posOf){
    const groups=new Map();
    for(const c of connections){const k=JSON.stringify([c.source.node,c.target.node].sort());if(!groups.has(k))groups.set(k,[]);groups.get(k).push(c.id)}
    const lane=new Map();
    for(const ids of groups.values())ids.forEach((id,i)=>lane.set(id,i-(ids.length-1)/2));
    const out=new Map();
    for(const c of connections){
      const a=posOf(c.source.node),b=posOf(c.target.node);
      const [,dy]=unit(b.x-a.x,b.y-a.y);
      /* Même sens de « gauche » pour les deux liaisons d'une paire ; l'écart suit la taille du libellé à loger
         côte à côte : large quand la liaison est verticale, une hauteur de libellé quand elle est horizontale. */
      const flip=c.source.node<c.target.node?1:-1,l=lane.get(c.id)||0;
      const base=l*flip*2*(LABEL_H+48*Math.abs(dy));
      const others=nodeIds.filter(id=>id!==c.source.node&&id!==c.target.node).map(id=>rectOf(posOf(id),10));
      const sign=Math.sign(base)||1;let best=null;
      for(const k of [0,1,-1,2,-2,3,-3,4,-4]){
        const g=curve(a,b,base+sign*k*BEND_STEP),n=crossings(g,others);
        if(!best||n<best.n)best={g,n};
        if(!n)break;
      }
      out.set(c.id,best.g);
    }
    return out;
  }

  function mount(host,options){
    if(!host)throw codedError('architecture_mount_missing','Aucun hôte pour l’onglet Architecture.');
    const opts=options||{};
    const adapter=opts.adapter;
    if(!adapter||typeof adapter.load!=='function')throw codedError('architecture_adapter_missing','Adaptateur d’architecture absent ou incomplet.');
    const timeoutMs=Number(opts.timeoutMs)>0?Number(opts.timeoutMs):DEFAULT_TIMEOUT_MS;
    const now=typeof opts.now==='function'?opts.now:()=>Date.now();
    const setTimer=opts.setInterval||((fn,ms)=>root.setInterval?root.setInterval(fn,ms):null);
    const clearTimer=opts.clearInterval||(id=>{if(id!=null&&root.clearInterval)root.clearInterval(id)});
    const later=opts.setTimeout||((fn,ms)=>root.setTimeout?root.setTimeout(fn,ms):null);
    const cancelLater=opts.clearTimeout||(id=>{if(id!=null&&root.clearTimeout)root.clearTimeout(id)});
    const doc=host.ownerDocument||root.document||null;
    const uid='a'+Math.random().toString(36).slice(2,8);

    const st={
      phase:'loading',error:null,snapshot:null,startedAt:now(),reloading:null,
      layout:{phase:'loading',revision:null,positions:{},error:null},moved:{},layoutSave:null,layoutNotice:null,
      selected:null,            // {type:'connection'|'node', id}
      write:null,               // {id, label, startedAt}
      notice:null,              // {tone, text, hint, code, target}
      menu:null,                // {nodeId, x, y}
      linking:null,             // {node, port}
      confirmRemove:null,destroyed:false,
      confirmReset:false,       // « Réinitialiser la disposition » attend sa confirmation
      configuring:null,         // cerveau dont la fenêtre de configuration est ouverte (événements brain-config:*)
      labelPos:{},              // abscisse du libellé de chaque liaison (côté de l'inspecteur flottant)
      view:{x:0,y:0,z:1,touched:false}, // vue du graphe : translation et zoom (affichage seulement) ; `touched` = réglée à la main
      pop:null,                 // panneau ouvert depuis la barre d'outils : 'manage' | 'state' | 'legend'
      toast:null,               // retour court d'une action de la barre (relecture, sauvegarde, chargement)
      importing:false,          // chargement d'un fichier d'architecture en cours
      activity:{cursor:null,primed:false,items:[],problem:null,deadlines:0}, // fil d'activité des cerveaux (mode assistant)
      pulses:{},                // id de nœud ou de liaison -> {at, tone} : pulsation en cours
      quiet:false,              // relecture silencieuse en cours (après une activité)
    };
    let ticker=null,layoutTimer=null,drag=null,pan=null,suppressClickUntil=0,suppressMenuUntil=0,activityTimer=null;

    const nodes=()=>(st.snapshot&&st.snapshot.nodes)||[];
    const connections=()=>(st.snapshot&&st.snapshot.connections)||[];
    const nodeById=id=>nodes().find(n=>n.id===id)||null;
    const connById=id=>connections().find(c=>c.id===id)||null;
    let auto={};
    /* Colonnes qui tiennent dans le canevas, qui a toute la largeur (Slice 04 de refonte-ui-settings : l'inspecteur
       flotte au bord du canevas au lieu d'occuper une colonne), plafonnées à MAX_COLS. */
    function columnsFit(){
      const w=Number(host.clientWidth)||0;if(!w)return MAX_COLS;
      return Math.max(1,Math.min(MAX_COLS,Math.floor((w-2*PAD-NODE_W)/COL)+1));
    }
    function posOf(id){return st.moved[id]||st.layout.positions[id]||auto[id]||{x:PAD,y:PAD}}
    const nodeLabel=id=>(nodeById(id)||{label:id}).label;
    const channelLabel=c=>CHANNEL[c]||c||'canal inconnu';
    const edgeLabel=c=>c.label||channelLabel(c.channel);
    const effectiveEnabled=c=>c.pending?c.pending.enabled:c.enabled;
    function accentOf(n){
      const v=n.visual&&n.visual.accent;
      if(ACCENT_TOKEN.test(String(v||''))&&ACCENTS.includes(v))return v;
      if(n.kind==='endpoint')return 'cyan';
      if(n.kind==='pool')return 'amber';
      /* Stable par type de cerveau, sans table d'identifiants : un nouveau type reçoit une teinte sans code. */
      const key=String(n.brain_type||n.id);let h=0;for(const ch of key)h=(h*31+ch.charCodeAt(0))>>>0;
      return ACCENTS[h%3];
    }
    function nodeGlyph(n){
      if(n.kind==='endpoint')return n.endpoint_type==='audio_output'?'speaker':n.endpoint_type==='audio_input'?'microphone':'node';
      return n.kind==='pool'?'pool':n.kind==='brain'?'brain':'node';
    }
    function kindLabel(n){
      if(n.kind==='endpoint')return ENDPOINT[n.endpoint_type]||('Endpoint '+(n.endpoint_type||''));
      return KIND[n.kind]||n.kind;
    }

    /* Rôle de Symphonia d'un nœud (mode assistant), tel que le serveur l'a posé ; `null` sinon. */
    const brainOf=n=>n&&n.details&&n.details.brain&&typeof n.details.brain==='object'?n.details.brain:null;
    function pulseClass(id){
      const p=st.pulses[id];if(!p)return '';
      return now()-p.at<PULSE_MS?` pulse tone-${esc(p.tone||'ok')}`:'';
    }
    /* Repli du délai du chemin chaud (`reason_code: speech_deadline`) : compté sur ce que la page a vu. */
    const isDeadline=a=>!!a&&a.reason_code==='speech_deadline';
    function activityText(a){
      if(!a)return '';
      /* Le nœud vient du serveur (`targets`) ; sans lui, le rôle du fil (vocabulaire du contrat, pas un nœud). */
      const who=a.targets&&a.targets.node?nodeLabel(a.targets.node):(ROLE_WORDS[a.role]||a.role);
      const code=a.outcome||a.error_code||a.reason_code||'';
      const at=String(a.at||'').slice(11,19);
      return `${who} · ${PHASE_WORDS[a.phase]||a.phase}${code?' · '+code:''}${at?' · '+at:''}`;
    }

    /* --- rendu ------------------------------------------------------------- */
    /* Composition (retours Human du 25/10) : le canevas occupe toute la place ; par-dessus, en haut à droite, la barre
       Relire · Gestion · État · Légende (un panneau ancré par bouton, fermé au clic dehors et par Échap) ; en bas à
       droite le zoom ; en bas à gauche les messages (refus, disposition, retour d'une action). L'inspecteur d'un
       élément sélectionné reste un panneau flottant. Tout est calculé depuis le snapshot, la disposition servie ou
       l'état local de la vue : aucune valeur n'est écrite ici. */
    const elapsed=since=>Math.max(0,Math.floor((now()-since)/1000));
    function waitingHtml(label,since){
      return `<span class="arch-wait" role="status"><span class="arch-spin" aria-hidden="true"></span><span>${esc(label)}</span>
        <span class="arch-elapsed" data-arch-since="${since}">${elapsed(since)} s</span><span class="arch-hint">abandon après ${Math.round(timeoutMs/1000)} s</span></span>`;
    }
    const codeLine=code=>code?`<span class="arch-code">Code : <code>${esc(code)}</code></span>`:'';
    function noticeHtml(n){
      if(!n)return '';
      const f=n.followup?`<p data-arch-followup>${esc(n.followup.text)}</p>${n.followup.hint?`<p class="arch-hint">${esc(n.followup.hint)}</p>`:''}${codeLine(n.followup.code)}`:'';
      return `<div class="arch-notice ${esc(n.tone||'')}" role="${n.tone==='bad'?'alert':'status'}" data-arch-notice>${glyph(n.tone==='bad'?'close':n.tone==='ok'?'on':'clock','arch-g arch-notice-g')}<div><p>${esc(n.text)}</p>${n.hint?`<p class="arch-hint">${esc(n.hint)}</p>`:''}${codeLine(n.code)}${f}</div></div>`;
    }
    function revisionHtml(){
      const r=st.snapshot&&st.snapshot.revision;
      return r?`<span class="arch-hint arch-rev" title="Révision du snapshot servi : ${esc(r)}">révision <code>${esc(r)}</code></span>`:'';
    }
    function voiceRow(){
      const va=st.snapshot&&st.snapshot.voice_architecture;
      if(!va)return '<div class="arch-voice" data-arch-voice>'+glyph('voice','arch-g')+'<span class="arch-voice-k">Architecture vocale</span><span class="arch-hint">non indiquée par le runtime</span>'+revisionHtml()+'</div>';
      return `<div class="arch-voice" data-arch-voice>${glyph('voice','arch-g')}<span class="arch-voice-k">Architecture vocale effective</span>
        <strong class="arch-voice-v">${esc(va.label)}</strong><span class="arch-tag">${glyph('lock','arch-g arch-g-sm')}lecture seule</span>
        <button type="button" class="arch-linkbtn" data-settings-open="${esc(va.settings_target)}">Changer dans Avancé › Architecture vocale</button>${revisionHtml()}</div>`;
    }
    /* Santé du système lue dans le snapshot : [ton, phrase] ; le ton colore aussi la pastille du bouton État. */
    function healthOf(){
      const ns=nodes(),down=ns.filter(n=>n.state==='unavailable'),idle=ns.filter(n=>n.state!=='active'&&n.state!=='unavailable');
      const names=list=>list.map(n=>n.label).join(', ');
      const plural=(n,one,many)=>n>1?many:one;
      return down.length?['bad',`${down.length} ${plural(down.length,'module indisponible','modules indisponibles')} : ${names(down)}`]
        :idle.length?['off',`${idle.length} ${plural(idle.length,'module inactif','modules inactifs')} : ${names(idle)}`]
        :['ok','Tous les modules sont actifs'];
    }
    const HEALTH_WORD={ok:'tout est actif',off:'modules inactifs',bad:'modules indisponibles'};
    /* État du système : modules actifs, liaisons actives, changements en attente, architecture vocale. */
    function statePanel(){
      const ns=nodes(),cs=connections(),[kind,text]=healthOf();
      const active=ns.filter(n=>n.state==='active').length,pending=cs.filter(c=>c.pending).length;
      const stat=(icon,value,label)=>`<div class="set-stat set-stat-stack arch-stat"><span class="set-stat-icon" aria-hidden="true">${glyph(icon)}</span><span class="set-stat-text"><span class="set-stat-value">${value}</span><span class="set-stat-label">${esc(label)}</span></span></div>`;
      return `<p class="set-dot set-dot-${kind} arch-health" data-arch-health="${kind}">${esc(text)}</p>
        <div class="arch-stats">${stat('layers',`${active}<span class="arch-of"> / ${ns.length}</span>`,'Modules actifs')}
          ${stat('link',`${cs.filter(c=>c.enabled).length}<span class="arch-of"> / ${cs.length}</span>`,'Liaisons actives')}
          ${stat('clock',String(pending),pending>1?'Changements en attente':'Changement en attente')}</div>
        ${voiceRow()}${activityPanel()}`;
    }
    /* Mode assistant : ce que les cerveaux de Symphonia ont fait depuis l'ouverture (le fil du serveur, en clair). */
    function activityPanel(){
      const mb=st.snapshot&&st.snapshot.maestro_brains;if(!mb)return '';
      const a=st.activity;
      const body=a.problem?`<p class="arch-hint arch-bad" data-arch-activity-problem>${esc(a.problem.text)} <code>${esc(a.problem.code)}</code></p>`
        :a.items.length?`<ul class="arch-activity" data-arch-activity>${a.items.map(x=>`<li class="tone-${esc((x.targets&&x.targets.tone)||'ok')}">${esc(activityText(x))}</li>`).join('')}</ul>`
        :`<p class="arch-hint">${a.primed?'Aucune activité des cerveaux de Symphonia pour l’instant.':'Lecture du fil d’activité…'}</p>`;
      return `<div class="arch-activity-box"><h4>Activité des cerveaux</h4>${body}</div>`;
    }
    function statusLine(){
      const bits=[];
      if(st.reloading)bits.push(waitingHtml('Relecture de l’architecture…',st.reloading));
      if(st.write&&!(st.selected&&st.selected.id===st.write.id))bits.push(waitingHtml(st.write.label,st.write.startedAt));
      if(st.layoutSave)bits.push(waitingHtml('Enregistrement de la disposition…',st.layoutSave));
      else if(st.layoutNotice)bits.push(`<span class="arch-layout-note ${esc(st.layoutNotice.tone)}" data-arch-layout-note>${esc(st.layoutNotice.text)}${st.layoutNotice.code?` <code>${esc(st.layoutNotice.code)}</code>`:''}</span>`);
      if(st.layout.phase==='error')bits.push(`<span class="arch-layout-note bad" data-arch-layout-note>Disposition enregistrée illisible : disposition automatique, déplacements non enregistrés. <button type="button" class="arch-linkbtn" data-arch-act="layout-retry">Relire</button></span>`);
      return bits.length?`<div class="arch-status">${bits.join('')}</div>`:'';
    }
    /* Pourquoi « Réinitialiser la disposition » est inerte (texte affiché en infobulle), ou '' s'il est permis. */
    function resetBlocked(){
      if(typeof adapter.saveLayout!=='function'||st.layout.phase==='none')return 'Aucun stockage de disposition.';
      if(st.layout.phase!=='ok')return 'Disposition enregistrée illisible ou en cours de lecture.';
      if(st.layoutSave||st.write)return 'Une écriture est en cours.';
      if(!Object.keys(st.layout.positions).length&&!Object.keys(st.moved).length)return 'Aucune position enregistrée : la disposition automatique est déjà utilisée.';
      return '';
    }
    /* Gestion de l'architecture : sauvegarder (fichier JSON), charger un fichier, revenir à la disposition automatique. */
    function managePanel(){
      const blocked=resetBlocked(),confirming=st.confirmReset&&!blocked,busy=!!(st.write||st.importing||st.reloading);
      return `<div class="arch-pop-actions">
          <button type="button" class="set-btn arch-pop-btn" data-arch-act="export">${glyph('download')}<span>Sauvegarder cette architecture</span></button>
          <button type="button" class="set-btn arch-pop-btn" data-arch-act="import"${busy?' aria-disabled="true"':''}>${glyph('upload')}<span>Charger une architecture…</span></button>
          <input type="file" accept="application/json,.json" data-arch-import hidden>
          <button type="button" class="set-btn arch-pop-btn${confirming?' set-btn-danger':''}" data-arch-act="layout-reset"${blocked?` disabled title="${esc(blocked)}"`:''}>${glyph('reset')}<span>${confirming?'Confirmer : disposition automatique':'Réinitialiser la disposition'}</span></button>
          ${confirming?'<button type="button" class="set-btn set-btn-ghost set-btn-sm" data-arch-act="layout-reset-cancel">Annuler</button>':''}</div>
        ${confirming?'<p class="arch-hint">Les positions enregistrées sont oubliées ; l’architecture elle-même ne change pas.</p>':''}
        <p class="arch-hint">Le fichier garde les liaisons (actives, désactivées, ajoutées) et la disposition du graphe ; pas les réglages des cerveaux. Charger n’applique que ce que le runtime permet.</p>`;
    }
    function legendPanel(){
      const present=new Set(connections().map(c=>CHANNEL[c.channel]?c.channel:'other'));
      const chans=Object.keys(CHANNEL).concat(['other']).filter(ch=>present.has(ch));
      const line=(cls)=>`<svg class="arch-legend-line" viewBox="0 0 44 10" aria-hidden="true"><line x1="2" y1="5" x2="36" y2="5" class="arch-edge ${cls}"/><path d="M35 1.5 42 5 35 8.5z" class="arch-mk ${cls}"/></svg>`;
      const item=(cls,g,label,hint,stroke)=>`<li${stroke?` title="${esc(stroke)}"`:''}>${line(cls)}${g?glyph(g,'arch-g arch-g-sm'):''}<span><strong>${esc(label)}</strong>${hint?` <span class="arch-legend-hint">${esc(hint)}</span>`:''}</span></li>`;
      const channels=chans.length?`<h4>Canaux</h4><ul class="arch-legend-ch">${chans.map(ch=>item(`ch-${ch} on`,'',CHANNEL_LEGEND[ch]||ch,'')).join('')}</ul>`:'';
      return `<div class="arch-legend">${channels}<h4>Mutabilité</h4><ul>
        ${item('m-required_locked on','lock','Obligatoire','non modifiable','Trait plein épais, cadenas')}
        ${item('m-toggleable on','on','Modifiable, active','','Trait plein, interrupteur allumé')}
        ${item('m-toggleable off','off','Modifiable, désactivée','','Pointillé atténué, interrupteur éteint')}
        ${item('m-creatable_removable on','plug','Supprimable','','Tirets mixtes, prise')}
        ${item('m-governed on','governed','Gouvernée','par la fenêtre du cerveau','Points')}
        ${connections().some(c=>c.fallback)?item('m-governed fb on','','Repli','chemin d’avant Speech, affiché seulement sans lui','Tirets longs'):''}
        <li class="arch-legend-wide">${glyph('clock','arch-g arch-g-sm')}<span><strong>En attente</strong> <span class="arch-legend-hint">enregistrée, effective au prochain démarrage de Core ou de la voix</span></span></li>
      </ul><p class="arch-hint">Flèche = sens du flux ; le libellé donne le canal.</p>
      <h4>Commandes</h4><p class="arch-hint arch-keys">Molette : zoom autour du pointeur ; clic droit maintenu : déplacer la vue ; clic droit ou « … » sur un cerveau : ses actions. Clavier : Tab parcourt les modules puis les liaisons, Entrée inspecte, Maj+F10 ouvre les actions d’un cerveau, Maj+flèches déplace un module (disposition seulement).</p></div>`;
    }
    const POPS={manage:['Gestion de l’architecture','layers',managePanel],state:['État du système','pulse',statePanel],legend:['Légende des liaisons','link',legendPanel]};
    /* Barre d'outils flottante (en haut à droite du graphe) et le panneau ancré du bouton ouvert. */
    function toolsHtml(){
      const busy=!!(st.reloading||st.write||st.importing),[kind]=healthOf();
      const tool=(id,label,extra)=>`<button type="button" class="arch-tool" data-arch-pop="${id}" aria-expanded="${st.pop===id?'true':'false'}" aria-controls="${uid}-pop"${extra&&extra.title?` title="${esc(extra.title)}"`:''}>${glyph(POPS[id][1])}<span>${esc(label)}</span>${extra&&extra.html||''}${glyph('chevron','arch-g arch-g-sm arch-tool-caret')}</button>`;
      const pop=st.pop&&POPS[st.pop];
      return `<div class="arch-tools" role="group" aria-label="Outils de l’architecture" data-arch-tools>
          <button type="button" class="arch-tool" data-arch-act="reload"${busy?' aria-disabled="true"':''} title="Relire l’architecture servie par le runtime">${glyph('refresh')}<span>Relire</span></button>
          ${tool('manage','Gestion')}
          ${tool('state','État',{title:healthOf()[1],html:`<span class="arch-tool-dot ${kind}" data-arch-tool-dot="${kind}" aria-hidden="true"></span><span class="arch-sr"> : ${HEALTH_WORD[kind]}</span>`})}
          ${tool('legend','Légende')}</div>
        ${pop?`<section class="arch-pop" id="${uid}-pop" role="dialog" aria-labelledby="${uid}-pop-title" data-arch-pop-panel="${st.pop}">
          <h3 class="arch-pop-title" id="${uid}-pop-title">${glyph(pop[1])}${esc(pop[0])}</h3>${pop[2]()}</section>`:''}`;
    }
    const zoomText=()=>Math.round(st.view.z*100)+' %';
    function zoomHtml(){
      return `<div class="arch-zoombar" role="group" aria-label="Zoom du graphe">
          <button type="button" class="arch-zoom-btn" data-arch-zoom="out" aria-label="Zoom arrière" title="Zoom arrière (molette)">${glyph('minus')}</button>
          <output class="arch-zoom-level" data-arch-zoom-level aria-live="polite">${zoomText()}</output>
          <button type="button" class="arch-zoom-btn" data-arch-zoom="in" aria-label="Zoom avant" title="Zoom avant (molette)">${glyph('plus')}</button>
          <button type="button" class="arch-zoom-btn" data-arch-zoom="fit" aria-label="Recentrer : tout le graphe dans la vue" title="Recentrer">${glyph('fit')}</button></div>`;
    }
    function toastHtml(){
      const t=st.toast;if(!t)return '';
      return `<div class="arch-notice arch-toast ${esc(t.tone)}" role="${t.tone==='bad'?'alert':'status'}" data-arch-toast="${esc(t.tone)}">${glyph(t.tone==='bad'?'close':'on','arch-g arch-notice-g')}<div><p>${esc(t.text)}</p>${codeLine(t.code)}</div>
        <button type="button" class="arch-icon-btn" data-arch-act="toast-close" aria-label="Fermer ce message">${glyph('close','arch-g')}</button></div>`;
    }
    function stateChip(n){
      const [text,tone]=STATE[n.state]||[n.state,'off'];
      return `<span class="arch-state ${tone}" title="${esc(n.state_reason||text)}"><span class="arch-dot" aria-hidden="true"></span>${esc(text)}</span>`;
    }
    function portHtml(n,p){
      /* Clé encodée composant par composant : un identifiant peut contenir « : » ou « > ». */
      const L=st.linking,key=encodeURIComponent(n.id)+'/'+encodeURIComponent(p.id);
      const creatable=(st.snapshot&&st.snapshot.creatable)||[];
      const asSource=p.direction==='out'&&creatable.some(o=>o.source.node===n.id&&o.source.port===p.id);
      const asTarget=L&&p.direction==='in'&&creatable.some(o=>o.source.node===L.node&&o.source.port===L.port&&o.target.node===n.id&&o.target.port===p.id);
      const text=`<span class="arch-port-dir" aria-hidden="true"></span>${esc(p.id)}`;
      const title=`${p.direction==='in'?'Port d’entrée':'Port de sortie'} ${p.id} · canal ${channelLabel(p.channel)}`;
      const ch=CHANNEL[p.channel]?p.channel:'other';
      if(asTarget)return `<button type="button" class="arch-port target ch-${ch}" data-dir="in" data-arch-port-target="${esc(key)}" title="${esc(title)}" aria-label="Relier à ${esc(n.label)}, port ${esc(p.id)}">${text}</button>`;
      if(asSource&&!L)return `<button type="button" class="arch-port source ch-${ch}" data-dir="out" data-arch-port-source="${esc(key)}" title="${esc(title)} : créer une liaison" aria-label="Créer une liaison depuis ${esc(n.label)}, port ${esc(p.id)}">${text}</button>`;
      const active=L&&L.node===n.id&&L.port===p.id;
      return `<span class="arch-port ch-${ch}${active?' linking':''}" data-dir="${p.direction}" title="${esc(title)}">${text}</span>`;
    }
    function nodeHtml(n){
      const p=posOf(n.id),sel=st.selected&&st.selected.type==='node'&&st.selected.id===n.id;
      const hasMenu=n.kind==='brain',cfg=st.configuring===n.id;
      const ports=n.ports.slice(0,5).map(port=>portHtml(n,port)).join('')+(n.ports.length>5?`<span class="arch-port more" title="${esc(n.ports.slice(5).map(x=>x.id).join(', '))}">+${n.ports.length-5}</span>`:'');
      const sub=[kindLabel(n),n.process||''].filter(Boolean).join(' · ');
      const name=`${n.label}, ${kindLabel(n)}, ${(STATE[n.state]||[n.state])[0]}${n.system?', système':''}. Entrée : inspecter${hasMenu?' ; Maj+F10 : actions':''} ; Maj+flèches : déplacer`;
      const b=brainOf(n),agent=b&&b.role!=='voice'?`<span class="arch-agent${b.agent_key?'':' none'}" title="${esc(b.reason_words||'')}">${glyph('link','arch-g arch-g-sm')}<span>${esc(b.display_name||b.agent_key||'aucun agent')}</span></span>`:'';
      return `<div class="arch-node k-${esc(n.kind)} s-${esc(n.state)}${sel?' sel':''}${cfg?' cfg':''}${pulseClass(n.id)}" style="left:${Math.round(p.x)}px;top:${Math.round(p.y)}px;--arch-accent:var(--role-accent-${accentOf(n)})"
          data-arch-node="${esc(n.id)}" tabindex="0" role="group" aria-roledescription="module" aria-label="${esc(name+(sel?' (sélectionné)':''))}">
        <div class="arch-node-head"><span class="arch-tile">${glyph(nodeGlyph(n),'arch-g arch-g-lg')}</span>
          <span class="arch-node-text"><span class="arch-node-name">${esc(n.label)}</span><span class="arch-node-sub">${esc(sub)}</span></span>
          ${hasMenu?`<button type="button" class="arch-more" data-arch-menu-btn="${esc(n.id)}" aria-haspopup="menu" aria-expanded="${st.menu&&st.menu.nodeId===n.id?'true':'false'}" aria-label="Actions de ${esc(n.label)}" title="Actions">${glyph('more','arch-g')}</button>`:''}</div>
        <div class="arch-node-meta">${stateChip(n)}${agent}${n.system?`<span class="arch-tag" title="${esc(n.activation.reason||'Module système')}">${glyph('lock','arch-g arch-g-sm')}système</span>`:''}</div>
        <div class="arch-ports">${ports}</div></div>`;
    }
    function edgesHtml(){
      const ids=nodes().map(n=>n.id),geo=routeEdges(connections(),ids,posOf);
      let w=0,h=0;
      for(const n of nodes()){const p=posOf(n.id);w=Math.max(w,p.x+NODE_W+PAD);h=Math.max(h,p.y+NODE_H+PAD)}
      const markers=Object.keys(CHANNEL).concat(['other']).map(ch=>`<marker id="${uid}-arrow-${ch}" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0 0L10 5L0 10z" class="arch-mk ch-${ch}"/></marker>`).join('');
      /* Obstacles d'un libellé : les nœuds, toutes les pointes de flèche, les libellés déjà posés. */
      const nodeRects=ids.map(id=>rectOf(posOf(id),6));
      const tips=[...geo.values()].map(g=>{const [tx,ty]=unit(g.x2-g.cx,g.y2-g.cy);const x=g.x2-tx*4,y=g.y2-ty*4;return {l:x-10,t:y-10,r:x+10,b:y+10}});
      const placed=[];
      const area=(a,b)=>Math.max(0,Math.min(a.r,b.r)-Math.max(a.l,b.l))*Math.max(0,Math.min(a.b,b.b)-Math.max(a.t,b.t));
      /* Libellé au milieu de la courbe ; sinon glissé le long d'elle et/ou décalé de côté, au moindre recouvrement. */
      const place=(g,text,pending)=>{
        const lw=42+text.length*6.8+(pending?18:0);let best=null;
        const [nx,ny]=(()=>{const [dx,dy]=unit(g.x2-g.x1,g.y2-g.y1);return [-dy,dx]})();
        search:for(const t of [.5,.42,.58,.34,.66,.26,.74,.18,.82,.1,.9])for(const o of [0,18,-18,36,-36,54,-54,72,-72,90,-90,108,-108]){
          const [qx,qy]=quad(g,t),x=qx+nx*o,y=qy+ny*o;
          const box={l:x-lw/2-8,t:y-LABEL_H/2-8,r:x+lw/2+8,b:y+LABEL_H/2+8};
          const out=Math.max(0,4-box.l)+Math.max(0,4-box.t);
          const cost=out*1e4+[...placed,...nodeRects,...tips].reduce((sum,r)=>sum+area(box,r),0);
          if(!best||cost<best.cost)best={x,y,box,cost};
          if(!cost)break search;
        }
        placed.push(best.box);w=Math.max(w,best.box.r+PAD);h=Math.max(h,best.box.b+PAD);return best;
      };
      const paths=[],labels=[];
      st.labelPos={};
      for(const c of connections()){
        const g=geo.get(c.id),ch=CHANNEL[c.channel]?c.channel:'other';
        const sel=st.selected&&st.selected.type==='connection'&&st.selected.id===c.id;
        const cls=`arch-edge m-${esc(c.mutability)} ch-${ch} ${c.enabled?'on':'off'}${sel?' sel':''}${c.pending?' pending':''}${c.fallback?' fb':''}`;
        const f=v=>v.toFixed(1);
        const d=`M${f(g.x1)} ${f(g.y1)}Q${f(g.cx)} ${f(g.cy)} ${f(g.x2)} ${f(g.y2)}`;
        w=Math.max(w,g.cx+PAD,g.x2+PAD);h=Math.max(h,g.cy+PAD,g.y2+PAD);
        paths.push(`<g data-arch-edge="${esc(c.id)}"${pulseClass(c.id)?` class="${pulseClass(c.id).trim()}"`:''}>${c.mutability==='required_locked'?`<path d="${d}" class="arch-casing ch-${ch}"/>`:''}<path d="${d}" class="${cls}" marker-end="url(#${uid}-arrow-${ch})"/><path d="${d}" class="arch-hit" data-arch-conn="${esc(c.id)}"/></g>`);
        const mg=c.mutability==='toggleable'?(c.enabled?'on':'off'):(MUT_GLYPH[c.mutability]||'lock');
        const state=c.enabled?'active':'désactivée';
        const mut=(MUTABILITY[c.mutability]||[c.mutability])[0];
        const lp=place(g,edgeLabel(c),!!c.pending);
        st.labelPos[c.id]=lp.x;
        const aria=`Liaison ${nodeLabel(c.source.node)} vers ${nodeLabel(c.target.node)}, ${edgeLabel(c)}${c.fallback?' (repli)':''}, ${state}, ${mut}${c.pending?', changement en attente '+(appliesText(c.pending.applies)):''}. Entrée pour inspecter.`;
        labels.push(`<button type="button" class="arch-label m-${esc(c.mutability)} ch-${ch} ${c.enabled?'on':'off'}${sel?' sel':''}${c.fallback?' fb':''}" style="left:${lp.x.toFixed(1)}px;top:${lp.y.toFixed(1)}px" data-arch-conn="${esc(c.id)}" aria-label="${esc(aria)}" aria-pressed="${sel?'true':'false'}">${glyph(mg,'arch-g arch-g-sm')}<span>${esc(edgeLabel(c))}</span>${c.pending?glyph('clock','arch-g arch-g-sm arch-pending-g'):''}</button>`);
      }
      w=Math.ceil(w);h=Math.ceil(h);
      return {w,h,svg:`<svg class="arch-edges" width="${w}" height="${h}" aria-hidden="true"><defs>${markers}</defs>${paths.join('')}</svg>`,labels:labels.join('')};
    }
    function menuHtml(){
      const m=st.menu,n=m&&nodeById(m.nodeId);
      if(!n)return '';
      const items=[`<button type="button" role="menuitem" class="arch-menu-item" data-arch-menu="inspect" tabindex="-1">${glyph('node','arch-g')}Inspecter</button>`];
      if(n.configurable)items.unshift(`<button type="button" role="menuitem" class="arch-menu-item" data-arch-menu="configure" tabindex="-1">${glyph('sliders','arch-g')}Configurer…</button>`);
      if(n.activation.mutable&&typeof adapter.setNodeActivation==='function'){
        const on=n.state==='active'||n.state==='shadow';
        items.push(`<button type="button" role="menuitem" class="arch-menu-item" data-arch-menu="${on?'deactivate':'activate'}" tabindex="-1">${glyph(on?'off':'on','arch-g')}${on?'Désactiver':'Activer'}</button>`);
      }else{
        items.push(`<p class="arch-menu-note" role="none">${glyph('lock','arch-g arch-g-sm')}${esc(n.activation.reason||'Activation non modifiable ici.')}</p>`);
      }
      return `<div class="arch-menu" role="menu" aria-label="Actions de ${esc(n.label)}" data-arch-menu-for="${esc(n.id)}" style="left:${Math.round(m.x)}px;top:${Math.round(m.y)}px">${items.join('')}</div>`;
    }
    function factRows(rows){return `<dl class="arch-facts">${rows.filter(Boolean).map(([k,v])=>`<dt>${esc(k)}</dt><dd>${v}</dd>`).join('')}</dl>`}
    function connectionInspector(c){
      const [mutLabel,mutHint]=MUTABILITY[c.mutability]||[c.mutability,'Mutabilité inconnue de cette page : lecture seule.'];
      const busy=!!st.write,mine=st.write&&st.write.id===c.id;
      const want=!effectiveEnabled(c);
      let action='';
      if(c.mutability==='toggleable'){
        action=`<button type="button" class="set-switch arch-switch" role="switch" aria-checked="${effectiveEnabled(c)?'true':'false'}" data-arch-act="toggle" data-arch-id="${esc(c.id)}"${busy?' disabled':''}>
          <span class="set-switch-track" aria-hidden="true"></span><span class="set-switch-text">${effectiveEnabled(c)?'Active':'Désactivée'}</span><span class="arch-hint">${want?'Activer':'Désactiver'} cette liaison</span></button>`;
      }else if(c.mutability==='creatable_removable'){
        const confirming=st.confirmRemove===c.id;
        action=`<div class="arch-actions"><button type="button" class="set-btn set-btn-sm arch-btn${confirming?' set-btn-danger':''}" data-arch-act="remove" data-arch-id="${esc(c.id)}"${busy?' disabled':''}>${glyph('close','arch-g')}${confirming?'Confirmer la suppression':'Supprimer la liaison'}</button>
          ${confirming?'<button type="button" class="set-btn set-btn-sm set-btn-ghost arch-btn" data-arch-act="remove-cancel">Annuler</button>':''}</div>`;
      }else if(c.mutability==='governed'){
        const gb=c.governed_by||{};
        action=gb.kind==='brain_config'&&gb.node?`<button type="button" class="set-btn set-btn-sm arch-btn" data-arch-act="governed" data-arch-id="${esc(c.id)}">${glyph('governed','arch-g')}Réglé dans la fenêtre du cerveau ${esc(nodeLabel(gb.node))}</button>`
          :'<p class="arch-hint">Gouvernée par un réglage que cette page ne sait pas ouvrir.</p>';
      }
      const pending=c.pending?`<div class="arch-notice warn" data-arch-pending>${glyph('clock','arch-g arch-notice-g')}<div><p>Changement enregistré : ${c.pending.enabled?'activée':'désactivée'} ${esc(appliesText(c.pending.applies))}.</p><p class="arch-hint">Le graphe montre l’état vivant (${c.enabled?'active':'désactivée'}) jusque-là.${RESTART_WHO[c.pending.applies]?` Effectif au prochain démarrage de ${esc(RESTART_WHO[c.pending.applies])} : redémarrez Maestro quand vous le souhaitez.`:''}</p></div></div>`:'';
      return `<header class="arch-insp-head"><h3 id="${uid}-insp" tabindex="-1">${esc(nodeLabel(c.source.node))} <span class="arch-arrow" aria-label="vers">→</span> ${esc(nodeLabel(c.target.node))}</h3>
        <button type="button" class="arch-icon-btn" data-arch-act="close" aria-label="Fermer l’inspecteur">${glyph('close','arch-g')}</button></header>
        <p class="arch-purpose">${esc(c.purpose||'But non décrit par le runtime.')}</p>
        <div class="arch-insp-tags"><span class="arch-tag ch ch-${CHANNEL[c.channel]?esc(c.channel):'other'}">${esc(channelLabel(c.channel))}</span><span class="arch-tag">${glyph(MUT_GLYPH[c.mutability]||'lock','arch-g arch-g-sm')}${esc(mutLabel)}</span><span class="arch-tag ${c.enabled?'ok':''}">${c.enabled?'active':'désactivée'}</span></div>
        ${pending}
        ${factRows([
          ['Source',`${esc(nodeLabel(c.source.node))} · port <code>${esc(c.source.port)}</code>`],
          ['Cible',`${esc(nodeLabel(c.target.node))} · port <code>${esc(c.target.port)}</code>`],
          ['Mutabilité',esc(mutHint)],
          c.locked_reason?['Raison du verrou',esc(c.locked_reason)]:null,
          c.impact_when_disabled?['Si désactivée',esc(c.impact_when_disabled)]:null,
          c.applies?['Prise d’effet',esc(appliesText(c.applies))]:null,
          c.binding?['Réglage porteur',`<code>${esc(c.binding)}</code>`]:null,
        ])}
        ${mine?waitingHtml(st.write.label,st.write.startedAt):''}
        ${st.notice&&st.notice.target===c.id?noticeHtml(st.notice):''}
        ${action}`;
    }
    function nodeInspector(n){
      const ins=connections().filter(c=>c.target.node===n.id),outs=connections().filter(c=>c.source.node===n.id);
      const list=(title,items,other)=>`<div class="arch-insp-list"><h4>${esc(title)}</h4>${items.length?`<ul>${items.map(c=>`<li><button type="button" class="arch-linkbtn" data-arch-focus-conn="${esc(c.id)}">${esc(nodeLabel(other(c)))} · ${esc(channelLabel(c.channel))}</button> <span class="arch-hint">${esc((MUTABILITY[c.mutability]||[c.mutability])[0])}${c.enabled?'':', désactivée'}</span></li>`).join('')}</ul>`:'<p class="arch-hint">aucune</p>'}</div>`;
      const creatable=((st.snapshot&&st.snapshot.creatable)||[]).map((o,i)=>({...o,index:i})).filter(o=>o.source.node===n.id);
      const create=creatable.length?`<div class="arch-insp-list"><h4>Liaisons possibles</h4><ul>${creatable.map(o=>`<li><button type="button" class="arch-linkbtn" data-arch-create="${o.index}"${st.write?' disabled':''}>Créer ${esc(o.source.port)} → ${esc(nodeLabel(o.target.node))}</button> <span class="arch-hint">${esc(channelLabel(o.channel))}${o.purpose?' · '+esc(o.purpose):''}</span></li>`).join('')}</ul></div>`:'';
      return `<header class="arch-insp-head"><h3 id="${uid}-insp" tabindex="-1">${esc(n.label)}</h3>
        <button type="button" class="arch-icon-btn" data-arch-act="close" aria-label="Fermer l’inspecteur">${glyph('close','arch-g')}</button></header>
        <div class="arch-insp-tags">${stateChip(n)}<span class="arch-tag">${esc(kindLabel(n))}</span>${n.system?`<span class="arch-tag">${glyph('lock','arch-g arch-g-sm')}système</span>`:''}</div>
        ${n.state_reason?`<p class="arch-purpose">${esc(n.state_reason)}</p>`:''}
        ${factRows([['Identifiant',`<code>${esc(n.id)}</code>`],n.brain_type?['Type',`<code>${esc(n.brain_type)}</code>`]:null,n.process?['Processus',esc(n.process)]:null,
          ['Activation',n.activation.mutable?'modifiable':`verrouillée${n.activation.reason?' : '+esc(n.activation.reason):''}`],
          ['Ports',n.ports.map(p=>`<code>${esc(p.direction==='in'?'← ':'→ ')}${esc(p.id)}</code>`).join(' ')||'aucun']])}
        ${brainFacts(n)}
        ${list('Entrantes',ins,c=>c.source.node)}${list('Sortantes',outs,c=>c.target.node)}${create}
        ${st.notice&&st.notice.target===n.id?noticeHtml(st.notice):''}
        ${n.kind==='brain'&&n.configurable?`<div class="arch-actions"><button type="button" class="set-btn set-btn-sm arch-btn" data-arch-act="configure" data-arch-id="${esc(n.id)}">${glyph('sliders','arch-g')}Configurer…</button></div>`:''}`;
    }
    /* Rôle de Symphonia dans l'inspecteur : agent, état et ce qui se passe à la place, dernière activité, lien vers
       l'éditeur canonique de l'agent (jamais un second éditeur ici). */
    const hopText=ms=>ms>=1000?(ms/1000).toFixed(1).replace('.',',')+' s':ms+' ms';
    function brainFacts(n){
      const b=brainOf(n);if(!b||b.role==='voice')return '';
      const last=b.last_activity?activityText(b.last_activity):'';
      const open=b.editor_url?`<a class="set-btn set-btn-sm arch-btn" href="${esc(b.editor_url)}" target="_blank" rel="noopener noreferrer" data-arch-open-agent>${glyph('governed','arch-g')}Ouvrir dans Symphonia</a>`:'';
      return `<div class="arch-insp-list" data-arch-brain="${esc(b.role)}"><h4>Rôle Symphonia</h4>${factRows([
          ['Agent',b.agent_key?`${esc(b.display_name||b.agent_key)} <code>${esc(b.agent_key)}</code>`:'aucun'],
          ['État',esc(b.state_words||b.state)],
          b.reason_words?['Pourquoi',esc(b.reason_words)]:null,
          b.fallback_words?['À la place',esc(b.fallback_words)]:null,
          b.flow_words?['Parole',esc(b.flow_words)]:null,
          b.role==='speech'&&b.decision_words?['Dernière décision',esc(b.decision_words)]:null,
          b.role==='speech'&&Number.isFinite(b.hop_ms)?['Dernier saut',esc(hopText(b.hop_ms))]:null,
          b.role==='speech'&&b.state==='bound'?['Repli de délai',`<span data-arch-deadlines>${st.activity.deadlines}</span> vu${st.activity.deadlines>1?'s':''}`]:null,
          last?['Dernière activité',esc(last)]:null])}${open?`<div class="arch-actions">${open}</div>`:''}</div>`;
    }
    /* Inspecteur flottant, au bord du canevas opposé à l'élément choisi : il ne couvre jamais ce qu'il décrit
       (sauf en colonne unique, où il passe sous le canevas). Absent sans sélection. */
    function inspectorHtml(){
      const s=st.selected;
      const c=s&&s.type==='connection'?connById(s.id):null,n=s&&s.type==='node'?nodeById(s.id):null;
      if(!c&&!n)return '';
      const x=c?st.labelPos[c.id]:posOf(n.id).x+NODE_W/2,view=(Number(host.clientWidth)||0)/2;
      const side=Number.isFinite(x)&&view&&x>view?'left':'right';
      return `<aside class="arch-inspector dock-${side}" aria-labelledby="${uid}-insp" data-arch-inspector>${c?connectionInspector(c):nodeInspector(n)}</aside>`;
    }
    /* Une notice liée à un élément qui n'est pas inspecté reste visible au-dessus du canevas : jamais de refus caché. */
    function generalNotice(){
      const s=st.selected,shown=st.notice&&st.notice.target&&s&&st.notice.target===s.id&&(s.type==='node'?nodeById(s.id):connById(s.id));
      return st.notice&&!shown?noticeHtml(st.notice):'';
    }
    function frame(body){return `<div class="arch" data-architecture-settings="1">${body}<div class="arch-sr" aria-live="polite" data-arch-live>${esc(st.live||'')}</div></div>`}

    function html(){
      const centered=(inner,attrs)=>frame(`<div class="arch-main"><div class="arch-canvas arch-canvas-skel"${attrs||''}><div class="arch-centered">${inner}</div></div></div>`);
      if(st.phase==='loading')return centered(waitingHtml('Lecture de l’architecture du runtime…',st.startedAt),' aria-busy="true"');
      if(st.phase==='error'){
        const e=st.error||{},unreachable=e.code==='architecture_unreachable'||e.code==='architecture_timeout';
        return frame(`<div class="arch-main"><div class="arch-canvas arch-canvas-skel"><div class="arch-centered arch-error" role="alert">
          <h3>${unreachable?'Control Center injoignable':'Architecture illisible'}</h3><p>${esc(e.message||'Erreur inconnue.')}</p>
          <p class="arch-hint">${unreachable?'Vérifiez que le Control Center répond, puis réessayez. Rien n’a été modifié.':e.code==='architecture_payload_invalid'?'La page et le serveur ne sont peut-être pas de la même version : rechargez la page.':'Réessayez ; si l’erreur revient, signalez-la avec le code ci-dessous.'}</p>
          ${codeLine(e.code)}<div class="arch-actions"><button type="button" class="set-btn set-btn-sm arch-btn" data-arch-act="reload">${glyph('refresh','arch-g')}Réessayer</button></div></div></div></div>`);
      }
      const snap=st.snapshot;
      const warn=[snap.versionMismatch?`Version de contrat inattendue (${esc(String(snap.schema_version))}) : affichage au mieux, vérifiez que la page et le serveur sont à jour.`:'',
        snap.dropped?`${snap.dropped} élément(s) du snapshot écarté(s) : nœud sans identifiant ou liaison vers un module absent.`:''].filter(Boolean);
      const mb=snap.maestro_brains;
      const brainsNote=mb&&mb.status==='unavailable'?`<div class="arch-notice bad" role="status" data-arch-brains-unavailable>${glyph('close','arch-g arch-notice-g')}<div><p>Rôles de Symphonia illisibles : ${esc(mb.reason||'raison non fournie')}</p><p class="arch-hint">Speech, Task et UI sont montrés indisponibles tant qu’ils ne sont pas relus.</p>${codeLine(mb.code)}</div></div>`:'';
      const notes=warn.map(t=>`<div class="arch-notice warn">${glyph('clock','arch-g arch-notice-g')}<div><p>${t}</p></div></div>`).join('')+brainsNote+generalNotice()+statusLine()+toastHtml();
      const overlay=`${toolsHtml()}${zoomHtml()}${notes?`<div class="arch-notes" data-arch-notes>${notes}</div>`:''}`;
      if(!nodes().length)return frame(`<div class="arch-main"><div class="arch-canvas arch-canvas-skel"><div class="arch-centered"><h3>Aucun module dans l’architecture</h3><p class="arch-hint">Le runtime n’a déclaré aucun nœud. Rien n’est inventé ici : relisez quand Core sera démarré.</p>
        <div class="arch-actions"><button type="button" class="set-btn set-btn-sm arch-btn" data-arch-act="reload">${glyph('refresh','arch-g')}Relire</button></div></div></div>${overlay}</div>`);
      const e=edgesHtml();
      const linking=st.linking?`<div class="arch-linking" role="status">${glyph('plug','arch-g')}Choisissez un port d’arrivée en surbrillance pour ${esc(nodeLabel(st.linking.node))} · ${esc(st.linking.port)}. <button type="button" class="arch-linkbtn" data-arch-act="link-cancel">Annuler (Échap)</button></div>`:'';
      return frame(`<div class="arch-main">
        <div class="arch-canvas" data-arch-canvas role="group" aria-label="Graphe d’architecture : ${nodes().length} modules, ${connections().length} liaisons">
          <div class="arch-world" data-arch-world style="width:${e.w}px;height:${e.h}px;transform:${viewTransform()}">
            <div data-arch-edges>${e.svg}</div>${nodes().map(nodeHtml).join('')}<div class="arch-labels" data-arch-labels>${e.labels}</div>${menuHtml()}</div></div>
        ${linking}${overlay}${inspectorHtml()}</div>`);
    }

    /* Le focus survit au rendu : même élément (nœud, libellé, action) retrouvé par ses attributs. */
    function focusKey(){
      const a=doc&&doc.activeElement;
      if(!a||!host.contains||!host.contains(a)||!a.getAttribute)return null;
      for(const k of ['data-arch-node','data-arch-conn','data-arch-menu-btn','data-arch-port-source','data-arch-port-target','data-arch-pop','data-arch-zoom'])if(a.hasAttribute(k))return `[${k}="${cssEsc(a.getAttribute(k))}"]`;
      if(a.hasAttribute('data-arch-act'))return `[data-arch-act="${cssEsc(a.getAttribute('data-arch-act'))}"]`;
      /* Liste de l'inspecteur ; liens internes des Réglages. */
      if(a.hasAttribute('data-arch-focus-conn'))return `.arch-inspector [data-arch-focus-conn="${cssEsc(a.getAttribute('data-arch-focus-conn'))}"]`;
      if(a.hasAttribute('data-settings-open'))return `[data-settings-open="${cssEsc(a.getAttribute('data-settings-open'))}"]`;
      if(a.hasAttribute('data-arch-scroll'))return `[data-arch-scroll="${cssEsc(a.getAttribute('data-arch-scroll'))}"]`;
      return null;
    }
    const cssEsc=v=>String(v).replace(/["\\]/g,'\\$&');
    /* Les régions qui défilent gardent leur position d'un rendu à l'autre (canevas, inspecteur). */
    function scrolls(){
      const out={};
      if(host.querySelectorAll)for(const el of host.querySelectorAll('[data-arch-scroll]'))out[el.getAttribute('data-arch-scroll')]=[el.scrollLeft,el.scrollTop];
      return out;
    }
    function restoreScrolls(saved){
      if(!host.querySelectorAll)return;
      for(const el of host.querySelectorAll('[data-arch-scroll]')){const p=saved[el.getAttribute('data-arch-scroll')];if(p){el.scrollLeft=p[0];el.scrollTop=p[1]}}
    }
    function render(){
      if(st.destroyed)return;
      const key=focusKey(),saved=scrolls();
      try{host.innerHTML=html()}
      catch(e){logError('architecture_settings_render_failed',e);st.phase='error';st.error={code:'architecture_settings_render_failed',message:'L’écran n’a pas pu afficher cette réponse : '+(e&&e.message||e)};host.innerHTML=html()}
      restoreScrolls(saved);
      if(key&&host.querySelector){const el=host.querySelector(key);if(el&&el.focus)el.focus({preventScroll:true})}
      syncTicker();continuePulses();syncActivity();
    }
    /* Une pulsation redessinée reprend où elle en était (délai négatif), au lieu de recommencer. */
    function continuePulses(){
      if(!host.querySelectorAll)return;
      for(const el of host.querySelectorAll('.pulse')){
        const id=el.getAttribute('data-arch-node')||el.getAttribute('data-arch-edge');const p=id&&st.pulses[id];
        if(p&&el.style)el.style.animationDelay=-(now()-p.at)+'ms';
      }
    }

    /* --- fil d'activité des cerveaux (mode assistant) ----------------------- */
    function syncActivity(){
      const want=!st.destroyed&&st.phase==='ready'&&!!(st.snapshot&&st.snapshot.maestro_brains)&&typeof adapter.loadActivity==='function';
      if(want&&activityTimer==null)activityTimer=later(pollActivity,st.activity.primed?ACTIVITY_MS:0);
      if(!want&&activityTimer!=null){cancelLater(activityTimer);activityTimer=null}
    }
    async function pollActivity(){
      if(st.destroyed)return;
      let next=ACTIVITY_MS;
      try{
        if(doc&&doc.hidden)return;  // page cachée : pas de sonde, reprise au retour
        const feed=await withDeadline(adapter.loadActivity(st.activity.cursor),timeoutMs,'lecture du fil d’activité');
        if(st.destroyed)return;
        const items=Array.isArray(feed&&feed.activities)?feed.activities:[];
        const first=!st.activity.primed||(feed&&feed.reset===true);
        if(feed&&feed.latest)st.activity.cursor=String(feed.latest);
        const recovered=!!st.activity.problem;
        if(recovered){logInfo('architecture_settings.activity_recovered',{previous:st.activity.problem.code});st.activity.problem=null}
        /* Première lecture (ou fil remis à zéro) : l'historique s'affiche, rien ne pulse — ce n'est pas « maintenant ». */
        st.activity.items=[...items.slice().reverse(),...(first?[]:st.activity.items)].slice(0,ACTIVITY_KEEP);
        if(first)st.activity.deadlines=0;
        st.activity.deadlines+=items.filter(isDeadline).length;
        st.activity.primed=true;
        if(!first&&items.length){
          for(const a of items)pulse(a);
          announce('Activité : '+activityText(items[items.length-1]));
          logInfo('architecture_settings.activity',{count:items.length,latest:st.activity.cursor});
          await refreshQuiet();
        }else if(recovered||first||st.pop==='state')render();
      }catch(e){
        const code=e&&e.code||'maestro_brain_activity_failed';
        if(!st.activity.problem||st.activity.problem.code!==code)logError(code,e,{phase:'activity'});
        st.activity.problem={code,text:String(e&&e.message||e)};
        next=code==='maestro_brain_activity_unsupported'?ACTIVITY_UNSUPPORTED_MS:ACTIVITY_BACKOFF_MS;
        if(st.pop==='state')render();
      }finally{
        activityTimer=null;
        if(!st.destroyed)activityTimer=later(pollActivity,next);
      }
    }
    function pulse(a){
      const t=a&&a.targets;if(!t)return;
      const mark={at:now(),tone:t.tone||'ok'};
      if(t.node)st.pulses[t.node]=mark;
      for(const id of t.connections||[])st.pulses[id]=mark;
      later(()=>{for(const [id,p] of Object.entries(st.pulses))if(now()-p.at>=PULSE_MS)delete st.pulses[id];
        if(host.querySelectorAll)for(const el of host.querySelectorAll('.pulse')){const id=el.getAttribute('data-arch-node')||el.getAttribute('data-arch-edge');if(!st.pulses[id])el.classList.remove('pulse')}},PULSE_MS+50);
    }
    /* Relecture sans indicateur après une activité : l'état d'un rôle a pu changer. Jamais pendant une écriture, un
       glisser ou une relecture déjà en vol ; un échec est journalisé, l'écran garde la dernière version lue. */
    async function refreshQuiet(){
      if(st.write||st.reloading||st.importing||st.quiet||drag||pan||st.destroyed)return render();
      st.quiet=true;
      try{
        const snap=normalizeSnapshot(await withDeadline(adapter.load(),timeoutMs,'relecture de l’architecture'));
        if(st.destroyed||st.write)return;
        applySnapshot(snap);
      }catch(e){logError(e&&e.code||'architecture_quiet_reload_failed',e,{phase:'activity_reload'})}
      finally{st.quiet=false;if(!st.destroyed)render()}
    }
    function focus(sel){if(!host.querySelector)return;const el=host.querySelector(sel);if(el&&el.focus)el.focus()}
    function announce(text){st.live=text;const el=host.querySelector&&host.querySelector('[data-arch-live]');if(el)el.textContent=text}
    function syncTicker(){
      const waiting=st.phase==='loading'||st.reloading||st.write||st.layoutSave;
      if(waiting&&ticker==null)ticker=setTimer(tick,1000);
      if(!waiting&&ticker!=null){clearTimer(ticker);ticker=null}
    }
    function tick(){
      if(st.destroyed||!host.querySelectorAll)return;
      for(const el of host.querySelectorAll('[data-arch-since]'))el.textContent=elapsed(Number(el.getAttribute('data-arch-since')))+' s';
    }
    /* Pendant un glisser : seuls le nœud et les liaisons bougent, le reste du DOM (et le focus) reste. */
    function renderEdgesOnly(){
      if(!host.querySelector)return render();
      const e=edgesHtml(),edges=host.querySelector('[data-arch-edges]'),labels=host.querySelector('[data-arch-labels]'),world=host.querySelector('[data-arch-world]');
      if(!edges||!labels||!world)return render();
      edges.innerHTML=e.svg;labels.innerHTML=e.labels;world.style.width=e.w+'px';world.style.height=e.h+'px';
    }

    /* --- lecture ----------------------------------------------------------- */
    async function load(){
      if(st.destroyed)return;
      const first=!st.snapshot;
      if(first){st.phase='loading';st.startedAt=now()}else st.reloading=now();
      render();
      const started=now();
      try{
        const snap=normalizeSnapshot(await withDeadline(adapter.load(),timeoutMs,'lecture de l’architecture'));
        if(st.destroyed)return;
        applySnapshot(snap);st.phase='ready';st.error=null;
        logInfo('architecture_settings.loaded',{revision:snap.revision,nodes:snap.nodes.length,connections:snap.connections.length,ms:now()-started});
        if(first){await loadLayout(true);render();if(!st.view.touched)fitView(true)}
        return true;
      }catch(e){
        if(st.destroyed)return;
        const code=e&&e.code||'architecture_load_failed';
        logError(code,e,{phase:first?'first_load':'reload'});
        if(first){st.phase='error';st.error={code,message:String(e&&e.message||e)}}
        else{
          const followup={text:'Relecture impossible : '+String(e&&e.message||e),code,hint:'L’écran montre la dernière version lue, qui peut être dépassée.'};
          /* Un message déjà affiché (issue inconnue, refus) reste : la relecture ratée s'ajoute dessous. */
          if(st.notice)st.notice={...st.notice,tone:'bad',followup};
          else st.notice={tone:'bad',...followup};
        }
        return false;
      }finally{st.reloading=null;render()}
    }
    function applySnapshot(snap){
      st.snapshot=snap;auto=autoLayout(snap,columnsFit());
      if(st.selected&&!(st.selected.type==='node'?nodeById(st.selected.id):connById(st.selected.id)))st.selected=null;
      if(st.menu&&!nodeById(st.menu.nodeId))st.menu=null;
      st.confirmRemove=null;
    }
    async function loadLayout(silent){
      if(typeof adapter.loadLayout!=='function'){st.layout={phase:'none',revision:null,positions:{},error:null};return}
      if(!silent){st.layout.phase='loading';render()}
      try{
        const l=await withDeadline(adapter.loadLayout(),timeoutMs,'lecture de la disposition');
        const positions={};
        for(const [id,p] of Object.entries(l&&l.positions||{}))if(p&&Number.isFinite(+p.x)&&Number.isFinite(+p.y))positions[id]={x:Math.max(0,+p.x),y:Math.max(0,+p.y)};
        st.layout={phase:'ok',revision:l&&l.revision!=null?String(l.revision):null,positions,error:null};st.moved={};
      }catch(e){
        const code=e&&e.code||'layout_load_failed';logError(code,e,{phase:'layout'});
        st.layout={phase:'error',revision:null,positions:{},error:{code,message:String(e&&e.message||e)}};
      }finally{if(!silent)render()}
    }

    /* --- écritures de topologie -------------------------------------------- */
    function refuseLocally(c,code,text){
      st.notice={tone:'bad',text,code,target:c.id};logInfo('architecture_settings.refused_locally',{id:c.id,code});render();
    }
    async function write(target,label,run,describeOk){
      if(st.write||st.destroyed)return null;
      st.write={id:target,label,startedAt:now()};st.notice=null;render();
      const base=st.snapshot&&st.snapshot.revision;
      let result=null;
      try{
        result=await withDeadline(run(base),timeoutMs,label);
        if(st.destroyed)return result;
        if(result&&result.ok===true&&result.snapshot){
          applySnapshot(normalizeSnapshot(result.snapshot));
          const text=describeOk();st.notice={tone:'ok',text,target};announce(text);
          logInfo('architecture_settings.write_ok',{target,revision:st.snapshot.revision});
          return result;
        }
        const r=result||{};
        if(r.ok===true){
          /* Accepté sans snapshot : l'écriture a eu lieu, seul l'état affiché manque ; on le relit. */
          logInfo('architecture_settings.write_ok_without_snapshot',{target});
          st.notice={tone:'ok',target,code:'architecture_snapshot_missing',text:'Enregistré, relecture de l’architecture…',
            hint:'Le serveur n’a pas renvoyé l’architecture : l’écran est relu pour montrer l’état réel.'};
          announce(st.notice.text);st.write=null;await load();
          return result;
        }
        const code=r.code||'architecture_write_refused';
        const reason=r.reason||'Refus sans raison donnée.';
        logError(code,new Error(reason),{target,status:r.status||null});
        if(r.snapshot)try{applySnapshot(normalizeSnapshot(r.snapshot))}catch(e){logError('architecture_payload_invalid',e,{target})}
        const stale=r.status===409||code==='architecture_revision_stale';
        st.notice={tone:'bad',target,code,
          text:stale?'L’architecture a changé ailleurs ; rien n’a été appliqué.':`Refusé : ${reason}`,
          hint:stale?'La vue est relue depuis le serveur : vérifiez puis recommencez.':(r.snapshot?'L’écran montre l’état renvoyé par le serveur.':'L’écran est relu depuis le serveur.')};
        announce(st.notice.text);
        if(stale||!r.snapshot){st.write=null;await load()}
        return result;
      }catch(e){
        const code=e&&e.code||'architecture_write_failed';
        logError(code,e,{target});
        st.notice={tone:'bad',target,code,text:(UNKNOWN_OUTCOME.has(code)?'Issue inconnue : ':'Échec : ')+String(e&&e.message||e),
          hint:'L’architecture est relue de force pour ne montrer que l’état réel.'};
        announce(st.notice.text);
        st.write=null;await load();
        return null;
      }finally{st.write=null;render()}
    }
    function toggle(id){
      const c=connById(id);
      if(!c)return Promise.resolve(null);
      if(c.mutability!=='toggleable'){
        if(c.mutability==='governed')return Promise.resolve(refuseLocally(c,'connection_governed','Cette liaison suit un réglage du cerveau : changez-la dans sa fenêtre de configuration.'));
        return Promise.resolve(refuseLocally(c,'connection_locked','Liaison verrouillée : '+(c.locked_reason||'le runtime en a besoin.')));
      }
      const enabled=!effectiveEnabled(c);
      return write(id,enabled?'Activation de la liaison…':'Désactivation de la liaison…',
        base=>adapter.setConnection(id,{base_revision:base,enabled}),
        ()=>{const n=connById(id);const applies=n&&n.pending?n.pending.applies:(n&&n.applies);
          return `Liaison ${enabled?'activée':'désactivée'}${RESTART_WHO[applies]?' : enregistrée, effective '+APPLIES[applies]+'.':applies?', effective '+appliesText(applies)+'.':'.'}`});
    }
    function remove(id){
      const c=connById(id);
      if(!c)return Promise.resolve(null);
      if(c.mutability!=='creatable_removable')return Promise.resolve(refuseLocally(c,c.mutability==='governed'?'connection_governed':'connection_locked','Cette liaison ne peut pas être supprimée : '+(c.locked_reason||(MUTABILITY[c.mutability]||['',''])[1])));
      if(typeof adapter.removeConnection!=='function')return Promise.resolve(refuseLocally(c,'architecture_adapter_missing','Suppression indisponible : l’adaptateur ne la propose pas.'));
      st.confirmRemove=null;
      return write(id,'Suppression de la liaison…',base=>adapter.removeConnection(id,{base_revision:base}),()=>'Liaison supprimée.');
    }
    function create(option){
      const ok=((st.snapshot&&st.snapshot.creatable)||[]).find(o=>o.source.node===option.source.node&&o.source.port===option.source.port&&o.target.node===option.target.node&&o.target.port===option.target.port);
      st.linking=null;
      if(!ok){st.notice={tone:'bad',code:'connection_incompatible',text:'Ces deux ports ne sont pas compatibles selon le runtime : aucune liaison créée.'};render();return Promise.resolve(null)}
      if(typeof adapter.createConnection!=='function'){st.notice={tone:'bad',code:'architecture_adapter_missing',text:'Création indisponible : l’adaptateur ne la propose pas.'};render();return Promise.resolve(null)}
      return write(null,'Création de la liaison…',base=>adapter.createConnection({base_revision:base,source:ok.source,target:ok.target,channel:ok.channel}),()=>'Liaison créée.');
    }
    function setActivation(nodeId,active){
      const n=nodeById(nodeId);
      if(!n||!n.activation.mutable||typeof adapter.setNodeActivation!=='function')return Promise.resolve(null);
      return write(nodeId,active?'Activation du module…':'Désactivation du module…',base=>adapter.setNodeActivation(nodeId,{base_revision:base,active}),()=>`${n.label} ${active?'activé':'désactivé'}.`);
    }

    /* --- disposition (UI seule) ---------------------------------------------- */
    function moveNode(id,x,y){
      if(!nodeById(id))return;
      st.moved[id]={x:Math.max(0,Math.round(x)),y:Math.max(0,Math.round(y))};
      if(host.querySelector){const el=host.querySelector(`[data-arch-node="${cssEsc(id)}"]`);if(el){el.style.left=st.moved[id].x+'px';el.style.top=st.moved[id].y+'px'}}
      renderEdgesOnly();
    }
    /* `reset` : enregistre une disposition vide, la disposition automatique reprend (positions oubliées). */
    async function saveLayout(reset){
      if(layoutTimer!=null){clearTimeout(layoutTimer);layoutTimer=null}
      const isReset=reset===true;
      if((!isReset&&!Object.keys(st.moved).length)||st.layoutSave||st.destroyed)return null;
      if(typeof adapter.saveLayout!=='function'||st.layout.phase==='error'||st.layout.phase==='none'){
        st.layoutNotice={tone:'bad',text:'Disposition non enregistrée : '+(st.layout.phase==='error'?'disposition enregistrée illisible.':'aucun stockage de disposition.')};render();return null;
      }
      st.confirmReset=false;
      const positions=isReset?{}:{...st.layout.positions,...st.moved};
      if(isReset)st.moved={};
      st.layoutSave=now();st.layoutNotice=null;render();
      try{
        const r=await withDeadline(adapter.saveLayout({base_revision:st.layout.revision,positions}),timeoutMs,'enregistrement de la disposition');
        if(st.destroyed)return r;
        if(r&&r.ok===true){
          const l=r.layout||{};
          st.layout={phase:'ok',revision:l.revision!=null?String(l.revision):st.layout.revision,positions:l.positions||positions,error:null};st.moved={};
          st.layoutNotice={tone:'ok',text:isReset?'Disposition réinitialisée : disposition automatique (l’architecture est inchangée).':'Disposition enregistrée (affichage seulement, l’architecture est inchangée).'};
          logInfo('architecture_settings.layout_saved',{revision:st.layout.revision,reset:isReset});
        }else{
          const code=r&&r.code||'layout_save_refused';logError(code,new Error(r&&r.reason||'refus'),{status:r&&r.status||null});
          const stale=(r&&r.status===409)||code==='layout_revision_stale';
          st.layoutSave=null;
          if(stale){await loadLayout(true);st.layoutNotice={tone:'bad',code,text:'Disposition modifiée ailleurs : relue, votre déplacement n’est pas enregistré.'}}
          else st.layoutNotice={tone:'bad',code,text:'Disposition non enregistrée : '+(r&&r.reason||'refus du serveur')};
        }
        return r;
      }catch(e){
        const code=e&&e.code||'layout_save_failed';logError(code,e,{phase:'layout_save'});
        st.layoutNotice={tone:'bad',code,text:'Disposition non enregistrée : '+String(e&&e.message||e)};return null;
      }finally{st.layoutSave=null;render()}
    }
    function resetLayout(){return saveLayout(true)}
    function scheduleLayoutSave(){if(layoutTimer!=null)clearTimeout(layoutTimer);layoutTimer=setTimeout(()=>{layoutTimer=null;saveLayout()},650)}

    /* --- vue : zoom et déplacement (affichage seulement) -------------------------------------------------- */
    const q=sel=>host.querySelector?host.querySelector(sel):null;
    const r1=v=>Math.round(v*10)/10;
    function viewTransform(){const v=st.view;return `translate(${r1(v.x)}px,${r1(v.y)}px) scale(${v.z})`}
    /* Applique la vue au monde sans redessiner (le focus et les panneaux restent) ; sans DOM (tests) : rien à faire. */
    function applyView(){
      const world=q('[data-arch-world]');if(!world||!world.style){if(st.snapshot&&st.phase==='ready')render();return}
      world.style.transform=viewTransform();
      const level=q('[data-arch-zoom-level]');if(level)level.textContent=zoomText();
    }
    /* Taille du canevas et du monde (0 sans DOM). */
    function sizes(){
      const canvas=q('[data-arch-canvas]'),world=q('[data-arch-world]');
      return {cw:canvas&&canvas.clientWidth||0,ch:canvas&&canvas.clientHeight||0,w:world&&parseFloat(world.style.width)||0,h:world&&parseFloat(world.style.height)||0,canvas};
    }
    /* Zoom à `z` (borné) autour d'un point de l'écran `at` ({x, y} client ; défaut : centre du canevas). Rend le zoom. */
    function zoomTo(z,at){
      const z1=clampZoom(z);
      if(z1===st.view.z)return z1;
      const s=sizes(),c=s.canvas&&s.canvas.getBoundingClientRect?s.canvas.getBoundingClientRect():null;
      const px=c&&at&&Number.isFinite(at.x)?at.x-c.left-(s.canvas.clientLeft||0):s.cw/2,py=c&&at&&Number.isFinite(at.y)?at.y-c.top-(s.canvas.clientTop||0):s.ch/2;
      st.view={...zoomAnchor(st.view,z1,px,py),touched:true};
      applyView();
      if(st.menu)closeMenu(false);
      return z1;
    }
    const zoomBy=(factor,at)=>zoomTo(st.view.z*factor,at);
    function panBy(dx,dy){st.view={...st.view,x:st.view.x+dx,y:st.view.y+dy,touched:true};applyView()}
    /* Bandes du canevas que la barre d'outils (haut) et la barre de zoom (bas) recouvrent : « Recentrer » n'y pose
       aucun module (à 68 %, le haut du titre « Speech Brain » passait sous « Relire »). 16 px sans DOM mesurable. */
    function overlayBands(s){
      const c=s.canvas&&s.canvas.getBoundingClientRect?s.canvas.getBoundingClientRect():null;
      const rect=sel=>{const el=c&&q(sel);const r=el&&el.getBoundingClientRect?el.getBoundingClientRect():null;return r&&r.height?r:null};
      const tools=rect('[data-arch-tools]'),zoom=rect('.arch-zoombar');
      return {top:tools?Math.max(16,Math.round(tools.bottom-c.top+8)):16,bottom:zoom?Math.max(16,Math.round(c.bottom-zoom.top+8)):16};
    }
    /* « Recentrer » : tout le graphe dans la vue (jamais au-delà de 100 %), centré. `quiet` : sans annonce (ouverture,
       redimensionnement tant que la vue n'a pas été réglée à la main). */
    function fitView(quiet){
      const s=sizes();
      if(!s.cw||!s.ch||!s.w||!s.h){st.view={x:0,y:0,z:1,touched:false};applyView();return 1}
      const band=overlayBands(s),room=Math.max(s.ch/2,s.ch-band.top-band.bottom);
      const z=clampZoom(Math.min(1,(s.cw-32)/s.w,room/s.h));
      st.view={x:(s.cw-s.w*z)/2,y:band.top+(room-s.h*z)/2,z,touched:false};
      applyView();
      if(quiet!==true)announce(`Vue recentrée, zoom ${zoomText()}`);
      return z;
    }
    /* Un module ou une liaison focalisé au clavier hors de la vue y est ramené (le canevas ne défile pas). */
    function revealFocused(el){
      const canvas=q('[data-arch-canvas]');if(!canvas||!el||!el.getBoundingClientRect)return;
      canvas.scrollLeft=0;canvas.scrollTop=0;
      const c=canvas.getBoundingClientRect(),r=el.getBoundingClientRect(),m=16;
      const dx=r.left<c.left+m?c.left+m-r.left:r.right>c.right-m?c.right-m-r.right:0;
      const dy=r.top<c.top+m?c.top+m-r.top:r.bottom>c.bottom-m?c.bottom-m-r.bottom:0;
      if(dx||dy)panBy(dx,dy);
    }

    /* --- barre d'outils : panneaux, relecture, fichier d'architecture -------------------------------------- */
    function togglePanel(id,force){
      const next=force===false||(!force&&st.pop===id)?null:(POPS[id]?id:null);
      if(next===st.pop)return st.pop;
      st.pop=next;st.confirmReset=false;render();return st.pop;
    }
    function closePanel(returnFocus){
      const id=st.pop;if(!id)return;
      st.pop=null;st.confirmReset=false;render();
      if(returnFocus)focus(`[data-arch-pop="${id}"]`);
    }
    async function reloadWithFeedback(){
      if(st.reloading||st.write||st.importing)return null;
      st.toast=null;
      const ok=await load();
      if(st.destroyed)return ok;
      if(ok){const s=st.snapshot;st.toast={tone:'ok',text:`Architecture relue : ${s.nodes.length} modules, ${s.connections.length} liaisons${s.revision?' (révision '+s.revision+')':''}.`};announce(st.toast.text);render()}
      return ok;
    }
    /* Fichier d'architecture : ce que le runtime laisse changer (liaisons) et la disposition. */
    function exportDocument(){
      const snap=st.snapshot;if(!snap)return null;
      return {format:EXPORT_FORMAT,version:1,exported_at:new Date(now()).toISOString(),revision:snap.revision??null,
        voice_architecture:snap.voice_architecture&&snap.voice_architecture.label||null,
        connections:connections().map(c=>({id:c.id,source:{node:c.source.node,port:c.source.port},target:{node:c.target.node,port:c.target.port},
          channel:c.channel,mutability:c.mutability,enabled:effectiveEnabled(c)})),
        layout:{positions:{...st.layout.positions,...st.moved}}};
    }
    function exportArchitecture(){
      const d=exportDocument();if(!d)return null;
      const name=`jarvis-architecture-${d.exported_at.slice(0,19).replace(/[:T]/g,'-')}.json`;
      try{
        if(!doc||!root.Blob||!root.URL||!root.URL.createObjectURL)throw codedError('architecture_export_unsupported','Téléchargement indisponible dans cette page.');
        const url=root.URL.createObjectURL(new root.Blob([JSON.stringify(d,null,2)],{type:'application/json'}));
        const a=doc.createElement('a');a.href=url;a.download=name;a.hidden=true;doc.body.appendChild(a);a.click();a.remove();
        setTimeout(()=>root.URL.revokeObjectURL(url),1000);
        st.toast={tone:'ok',text:`Architecture sauvegardée dans ${name}.`};
        logInfo('architecture_settings.exported',{connections:d.connections.length,positions:Object.keys(d.layout.positions).length});
      }catch(e){
        const code=e&&e.code||'architecture_export_failed';logError(code,e);
        st.toast={tone:'bad',code,text:'Sauvegarde impossible : '+String(e&&e.message||e)};
      }
      announce(st.toast.text);render();
      return d;
    }
    /* Ce qu'un fichier changerait : bascules, créations et suppressions permises, positions des modules connus ;
       ce que le runtime verrouille, gouverne ou ne connaît pas est ignoré (compté). Lève `architecture_import_invalid`. */
    function planImport(d){
      if(!d||typeof d!=='object'||d.format!==EXPORT_FORMAT||!Array.isArray(d.connections))
        throw codedError('architecture_import_invalid','Ce fichier n’est pas une architecture Maestro sauvegardée depuis cette page.');
      const wanted=new Map(d.connections.filter(c=>c&&typeof c.id==='string').map(c=>[c.id,c]));
      const ops=[],skipped=[];
      for(const c of connections()){
        const w=wanted.get(c.id);
        if(!w){if(c.mutability==='creatable_removable')ops.push({kind:'remove',id:c.id});continue}
        if(typeof w.enabled==='boolean'&&w.enabled!==effectiveEnabled(c)){if(c.mutability==='toggleable')ops.push({kind:'toggle',id:c.id});else skipped.push(c.id)}
      }
      const creatable=(st.snapshot&&st.snapshot.creatable)||[];
      for(const w of wanted.values()){
        if(connById(w.id))continue;
        const o=w.source&&w.target&&creatable.find(o=>o.source.node===w.source.node&&o.source.port===w.source.port&&o.target.node===w.target.node&&o.target.port===w.target.port);
        if(o)ops.push({kind:'create',option:o});else skipped.push(w.id);
      }
      const positions={};
      for(const [id,p] of Object.entries(d.layout&&d.layout.positions||{}))
        if(nodeById(id)&&p&&Number.isFinite(+p.x)&&Number.isFinite(+p.y))positions[id]={x:Math.max(0,Math.round(+p.x)),y:Math.max(0,Math.round(+p.y))};
      return {ops,skipped,positions};
    }
    async function importArchitecture(d){
      if(st.importing||st.write)return null;
      let plan;
      try{plan=planImport(d)}
      catch(e){logError(e.code||'architecture_import_invalid',e);st.toast={tone:'bad',code:e.code||'architecture_import_invalid',text:e.message};announce(e.message);render();return null}
      st.importing=true;st.pop=null;st.toast=null;render();
      let applied=0,refused=0,layout=false;
      try{
        for(const op of plan.ops){
          const r=op.kind==='toggle'?await toggle(op.id):op.kind==='remove'?await remove(op.id):await create({source:op.option.source,target:op.option.target});
          if(r&&r.ok===true)applied++;else refused++;
        }
        const same=Object.entries(plan.positions).every(([id,p])=>{const o=posOf(id);return o.x===p.x&&o.y===p.y});
        if(Object.keys(plan.positions).length&&!same&&typeof adapter.saveLayout==='function'&&st.layout.phase==='ok'){
          st.moved={...plan.positions};const r=await saveLayout();layout=!!(r&&r.ok===true);if(!layout)refused++;
        }
      }finally{st.importing=false}
      const parts=[];
      if(applied)parts.push(`${applied} changement${applied>1?'s':''} appliqué${applied>1?'s':''}`);
      if(layout)parts.push('disposition rétablie');
      if(refused)parts.push(`${refused} refusé${refused>1?'s':''} par le serveur`);
      if(plan.skipped.length)parts.push(`${plan.skipped.length} ignoré${plan.skipped.length>1?'s':''} (verrouillé, gouverné ou absent du runtime)`);
      st.toast={tone:refused?'bad':'ok',text:parts.length?`Architecture chargée : ${parts.join(', ')}.`:'Rien à changer : l’architecture correspond déjà à ce fichier.'};
      logInfo('architecture_settings.imported',{applied,refused,skipped:plan.skipped.length,layout});
      announce(st.toast.text);render();
      return {applied,refused,skipped:plan.skipped,layout};
    }
    function readImportFile(input){
      const file=input&&input.files&&input.files[0];if(!file)return;
      const done=text=>{input.value='';let d;
        try{d=JSON.parse(text)}catch(e){const err=codedError('architecture_import_unreadable','Fichier illisible : JSON invalide.');logError(err.code,e);st.toast={tone:'bad',code:err.code,text:err.message};render();return}
        importArchitecture(d)};
      Promise.resolve().then(()=>file.text()).then(done,e=>{logError('architecture_import_unreadable',e);st.toast={tone:'bad',code:'architecture_import_unreadable',text:'Fichier illisible : '+String(e&&e.message||e)};render()});
    }
    /* La fenêtre d'un cerveau (control_center_brain_config_panel.js) annonce son ouverture et sa fermeture par
       `brain-config:shown` / `brain-config:closed` (bouillonnent jusqu'au document) : le nœud configuré est marqué. */
    function setConfiguring(nodeId){
      const next=nodeId&&nodeById(nodeId)?nodeId:null;
      if(st.configuring===next)return;
      st.configuring=next;
      if(!host.querySelectorAll)return;
      for(const el of host.querySelectorAll('.arch-node.cfg'))el.classList.remove('cfg');
      const el=next&&host.querySelector(`[data-arch-node="${cssEsc(next)}"]`);if(el)el.classList.add('cfg');
    }

    /* --- sélection, menu, configuration -------------------------------------- */
    function select(type,id,{focusInspector}={}){
      st.selected=type&&id?{type,id}:null;st.confirmRemove=null;
      if(st.notice&&st.notice.target&&st.notice.target!==id)st.notice=null;
      render();
      if(focusInspector)focus(`#${uid}-insp`);
    }
    function openMenu(nodeId,at,opener){
      const n=nodeById(nodeId);if(!n||n.kind!=='brain')return;
      const p=posOf(nodeId);
      st.menu={nodeId,opener:opener==='button'?'button':'node',x:at&&Number.isFinite(at.x)?at.x:p.x+NODE_W-28,y:at&&Number.isFinite(at.y)?at.y:p.y+40};
      render();focus('.arch-menu [role="menuitem"]');
    }
    function closeMenu(returnFocus){
      const id=st.menu&&st.menu.nodeId,opener=st.menu&&st.menu.opener;st.menu=null;render();
      /* Le focus revient à ce qui a ouvert le menu : le bouton « … » ou le nœud. */
      if(returnFocus&&id)focus(opener==='button'?`[data-arch-menu-btn="${cssEsc(id)}"]`:`[data-arch-node="${cssEsc(id)}"]`);
    }
    function configure(nodeId,detail){
      /* `opener` (`node` | `button`, menu seulement) : la fenêtre du cerveau y rend le focus à sa fermeture. */
      const d={nodeId,field:detail&&detail.field||null,source:detail&&detail.source||'menu',opener:detail&&detail.opener||null};
      logInfo('architecture_settings.configure_brain',d);
      try{if(typeof opts.onConfigureBrain==='function')opts.onConfigureBrain(nodeId,d)}
      catch(e){logError('architecture_configure_failed',e,d);st.notice={tone:'bad',code:'architecture_configure_failed',text:'La fenêtre du cerveau n’a pas pu s’ouvrir : '+String(e&&e.message||e)};render()}
      try{
        const Ev=root.CustomEvent;
        if(typeof Ev==='function'&&host.dispatchEvent)host.dispatchEvent(new Ev('architecture:configure-brain',{bubbles:true,detail:d}));
      }catch(e){logError('architecture_configure_event_failed',e,d)}
      return d;
    }
    function menuAction(action){
      const id=st.menu&&st.menu.nodeId,opener=st.menu&&st.menu.opener;if(!id)return;
      st.menu=null;
      if(action==='configure'){render();configure(id,{source:'menu',opener})}
      else if(action==='inspect')select('node',id,{focusInspector:true});
      else if(action==='activate'||action==='deactivate')setActivation(id,action==='activate');
    }

    /* --- événements (délégués sur l'hôte) -------------------------------------- */
    const on=(type,fn)=>{if(host.addEventListener)host.addEventListener(type,fn);return ()=>host.removeEventListener&&host.removeEventListener(type,fn)};
    const portKey=v=>String(v||'').split('/').map(decodeURIComponent);
    const closest=(t,sel)=>t&&t.closest?t.closest(sel):null;
    const offs=[];
    function onClick(ev){
      /* Le clic qui suit un glisser n'est pas une sélection. */
      if(Date.now()<suppressClickUntil){suppressClickUntil=0;ev.preventDefault&&ev.preventDefault();return}
      const t=ev.target;let el;
      if((el=closest(t,'[data-arch-menu]')))return menuAction(el.getAttribute('data-arch-menu'));
      if(st.menu&&!closest(t,'.arch-menu'))closeMenu(false);
      if((el=closest(t,'[data-arch-pop]')))return togglePanel(el.getAttribute('data-arch-pop'));
      if((el=closest(t,'[data-arch-zoom]'))){const z=el.getAttribute('data-arch-zoom');
        if(z==='fit')return fitView();
        zoomBy(z==='in'?ZOOM_STEP:1/ZOOM_STEP);announce(`Zoom ${zoomText()}`);return}
      if((el=closest(t,'[data-arch-menu-btn]'))){ev.stopPropagation&&ev.stopPropagation();return openMenu(el.getAttribute('data-arch-menu-btn'),null,'button')}
      if((el=closest(t,'[data-arch-port-source]'))){const [node,port]=portKey(el.getAttribute('data-arch-port-source'));st.linking={node,port};render();focus('[data-arch-port-target]');return}
      if((el=closest(t,'[data-arch-port-target]'))){const [node,port]=portKey(el.getAttribute('data-arch-port-target'));const L=st.linking;
        return create({source:{node:L.node,port:L.port},target:{node,port}})}
      if((el=closest(t,'[data-arch-create]'))){const o=((st.snapshot&&st.snapshot.creatable)||[])[Number(el.getAttribute('data-arch-create'))];if(o)return create({source:o.source,target:o.target});return}
      if((el=closest(t,'[data-arch-focus-conn]'))){const id=el.getAttribute('data-arch-focus-conn');select('connection',id);focus(`.arch-label[data-arch-conn="${cssEsc(id)}"]`);return}
      if((el=closest(t,'[data-arch-act]'))){
        const act=el.getAttribute('data-arch-act'),id=el.getAttribute('data-arch-id');
        if(act==='reload')return el.getAttribute('aria-disabled')==='true'?null:reloadWithFeedback();
        if(act==='toast-close'){st.toast=null;render();return}
        if(act==='export')return exportArchitecture();
        if(act==='import'){if(el.getAttribute('aria-disabled')==='true')return;const input=q('[data-arch-import]');if(input&&input.click)input.click();return}
        if(act==='layout-retry')return loadLayout(false);
        if(act==='layout-reset'){if(st.confirmReset)return resetLayout();st.confirmReset=true;render();focus('[data-arch-act="layout-reset"]');return}
        if(act==='layout-reset-cancel'){st.confirmReset=false;render();focus('[data-arch-act="layout-reset"]');return}
        if(act==='toggle')return toggle(id);
        if(act==='remove'){if(st.confirmRemove===id)return remove(id);st.confirmRemove=id;render();return}
        if(act==='remove-cancel'){st.confirmRemove=null;render();return}
        if(act==='close'){const s=st.selected;select(null);if(s)focus(s.type==='node'?`[data-arch-node="${cssEsc(s.id)}"]`:`.arch-label[data-arch-conn="${cssEsc(s.id)}"]`);return}
        if(act==='configure')return configure(id,{source:'inspector'});
        if(act==='governed'){const c=connById(id),gb=c&&c.governed_by||{};return configure(gb.node,{field:gb.field||null,source:'governed'})}
        if(act==='link-cancel'){st.linking=null;render();return}
        return;
      }
      /* `detail === 0` : clic produit par Entrée/Espace, le focus suit dans l'inspecteur. */
      if((el=closest(t,'[data-arch-conn]')))return select('connection',el.getAttribute('data-arch-conn'),{focusInspector:ev.detail===0&&!!closest(t,'.arch-label')});
      if((el=closest(t,'[data-arch-node]')))return select('node',el.getAttribute('data-arch-node'));
    }
    function onContextMenu(ev){
      /* Un clic droit qui a déplacé la vue n'ouvre aucun menu (ni celui du cerveau, ni celui du navigateur). */
      if((pan&&pan.moved)||Date.now()<suppressMenuUntil){suppressMenuUntil=0;ev.preventDefault&&ev.preventDefault();return}
      if(closest(ev.target,'.arch-menu')){ev.preventDefault&&ev.preventDefault();return}
      const el=closest(ev.target,'[data-arch-node]');
      const n=el&&nodeById(el.getAttribute('data-arch-node'));
      if(!n||n.kind!=='brain'){if(st.menu)closeMenu(false);return}
      ev.preventDefault&&ev.preventDefault();
      const world=host.querySelector&&host.querySelector('[data-arch-world]');
      const r=world&&world.getBoundingClientRect?world.getBoundingClientRect():null,z=st.view.z;
      openMenu(n.id,r?{x:(ev.clientX-r.left)/z,y:(ev.clientY-r.top)/z}:null);
    }
    function onKeyDown(ev){
      const t=ev.target,k=ev.key;
      const menu=closest(t,'.arch-menu');
      if(menu){
        const items=[...menu.querySelectorAll('[role="menuitem"]')],i=items.indexOf(t);
        if(k==='ArrowDown'||k==='ArrowUp'){ev.preventDefault();const n=items.length;if(n)items[(i+(k==='ArrowDown'?1:-1)+n)%n].focus();return}
        if(k==='Home'||k==='End'){ev.preventDefault();if(items.length)items[k==='Home'?0:items.length-1].focus();return}
        if(k==='Escape'){ev.preventDefault();closeMenu(true);return}
        if(k==='Tab'){closeMenu(true);ev.preventDefault();return}
        return;
      }
      if(k==='Escape'){
        if(st.menu){ev.preventDefault();closeMenu(true);return}
        if(st.pop){ev.preventDefault();closePanel(true);return}
        if(st.linking){ev.preventDefault();const L=st.linking;st.linking=null;render();focus(`[data-arch-node="${cssEsc(L.node)}"]`);return}
        if(st.selected){ev.preventDefault();const s=st.selected;select(null);focus(s.type==='node'?`[data-arch-node="${cssEsc(s.id)}"]`:`.arch-label[data-arch-conn="${cssEsc(s.id)}"]`);return}
        return;
      }
      const nodeEl=t&&t.getAttribute&&t.hasAttribute('data-arch-node')?t:null;
      if(!nodeEl)return;
      const id=nodeEl.getAttribute('data-arch-node');
      if(k==='ContextMenu'||(k==='F10'&&ev.shiftKey)){ev.preventDefault();openMenu(id);return}
      if(k==='Enter'||k===' '){ev.preventDefault();select('node',id,{focusInspector:true});return}
      const dir={ArrowLeft:[-1,0],ArrowRight:[1,0],ArrowUp:[0,-1],ArrowDown:[0,1]}[k];
      if(dir&&ev.shiftKey){ev.preventDefault();const p=posOf(id);moveNode(id,p.x+dir[0]*LAYOUT_STEP,p.y+dir[1]*LAYOUT_STEP);announce(`${nodeLabel(id)} déplacé`);scheduleLayoutSave()}
    }
    function onPointerDown(ev){
      /* Clic droit maintenu sur le canevas : déplacement de la vue, qui ne commence qu'au-delà de PAN_THRESHOLD. */
      if(ev.button===2){
        const canvas=closest(ev.target,'[data-arch-canvas]');
        if(canvas&&!closest(ev.target,'.arch-menu'))pan={canvas,x:ev.clientX,y:ev.clientY,vx:st.view.x,vy:st.view.y,moved:false,pointer:ev.pointerId};
        return;
      }
      if(ev.button!==0)return;
      const el=closest(ev.target,'[data-arch-node]');
      if(!el||closest(ev.target,'button'))return;
      const id=el.getAttribute('data-arch-node'),p=posOf(id);
      drag={id,el,startX:ev.clientX,startY:ev.clientY,x:p.x,y:p.y,moved:false,pointer:ev.pointerId};
    }
    function onPointerMove(ev){
      if(pan&&ev.pointerId===pan.pointer){
        const dx=ev.clientX-pan.x,dy=ev.clientY-pan.y;
        if(!pan.moved&&Math.hypot(dx,dy)<PAN_THRESHOLD)return;
        if(!pan.moved){pan.moved=true;if(st.menu)closeMenu(false);
          try{pan.canvas.setPointerCapture&&pan.canvas.setPointerCapture(ev.pointerId)}catch(_e){/* intentionnel : sans capture, le déplacement suit tant que le pointeur reste sur le canevas */}
          pan.canvas.classList&&pan.canvas.classList.add('panning')}
        ev.preventDefault&&ev.preventDefault();
        st.view={...st.view,x:pan.vx+dx,y:pan.vy+dy,touched:true};applyView();
        return;
      }
      if(!drag||ev.pointerId!==drag.pointer)return;
      const dx=(ev.clientX-drag.startX)/st.view.z,dy=(ev.clientY-drag.startY)/st.view.z;
      if(!drag.moved&&Math.hypot(dx,dy)<4)return;
      if(!drag.moved){drag.moved=true;try{drag.el.setPointerCapture&&drag.el.setPointerCapture(ev.pointerId)}catch(_e){/* intentionnel : capture refusée, le glisser marche tant que le pointeur reste sur la page */}
        drag.el.classList&&drag.el.classList.add('dragging')}
      ev.preventDefault&&ev.preventDefault();
      moveNode(drag.id,drag.x+dx,drag.y+dy);
    }
    function onPointerUp(ev){
      if(pan&&ev.pointerId===pan.pointer){
        const p=pan;pan=null;
        /* Le menu contextuel arrive après le relâchement (Windows) : il est ignoré s'il suit un déplacement. */
        if(p.moved){suppressMenuUntil=Date.now()+600;p.canvas.classList&&p.canvas.classList.remove('panning')}
        return;
      }
      if(!drag||ev.pointerId!==drag.pointer)return;
      const d=drag;drag=null;
      if(d.moved){d.el.classList&&d.el.classList.remove('dragging');suppressClickUntil=Date.now()+400;announce(`${nodeLabel(d.id)} déplacé`);saveLayout()}
    }

    /* Molette sur le canevas : zoom autour du pointeur (la page ne défile pas sous le graphe). */
    function onWheel(ev){
      if(!closest(ev.target,'[data-arch-canvas]')||closest(ev.target,'.arch-menu'))return;
      ev.preventDefault&&ev.preventDefault();
      zoomBy(wheelFactor(ev),{x:ev.clientX,y:ev.clientY});
    }
    function onFocusIn(ev){const t=ev.target;if(t&&t.hasAttribute&&(t.hasAttribute('data-arch-node')||t.hasAttribute('data-arch-conn'))&&closest(t,'[data-arch-canvas]'))revealFocused(t)}
    function onChange(ev){if(ev.target&&ev.target.hasAttribute&&ev.target.hasAttribute('data-arch-import'))readImportFile(ev.target)}
    function ensureStyle(){
      if(!doc||!doc.head||doc.getElementById(STYLE_ID))return;
      const s=doc.createElement('style');s.id=STYLE_ID;s.textContent=STYLE;doc.head.appendChild(s);
    }
    function destroy(){
      st.destroyed=true;
      if(ticker!=null){clearTimer(ticker);ticker=null}
      if(layoutTimer!=null){clearTimeout(layoutTimer);layoutTimer=null}
      if(activityTimer!=null){cancelLater(activityTimer);activityTimer=null}
      while(offs.length)offs.pop()();
      host.innerHTML='';
    }

    ensureStyle();
    /* Redimensionnement : la disposition automatique suit le nombre de colonnes qui tiennent (les positions
       enregistrées ne bougent pas) ; tant que la vue n'a pas été réglée à la main, le graphe reste ajusté au canevas
       (il suit la fenêtre). Rien pendant un glisser. */
    let fitCols=null;
    if(typeof root.ResizeObserver==='function'){
      const ro=new root.ResizeObserver(()=>{
        if(st.destroyed||drag||pan||!st.snapshot)return;
        const cols=columnsFit();
        if(cols!==fitCols){fitCols=cols;auto=autoLayout(st.snapshot,cols);render()}
        if(!st.view.touched)fitView(true);
      });
      ro.observe(host);offs.push(()=>ro.disconnect());
    }
    /* Un clic hors de l'onglet ferme le menu contextuel ; un clic hors du panneau de la barre (et de son bouton) le ferme. */
    if(doc&&doc.addEventListener){
      const outside=ev=>{
        if(st.menu&&host.contains&&!host.contains(ev.target))closeMenu(false);
        if(st.pop&&!closest(ev.target,'.arch-pop')&&!closest(ev.target,'[data-arch-pop]'))closePanel(false);
      };
      doc.addEventListener('pointerdown',outside,true);offs.push(()=>doc.removeEventListener('pointerdown',outside,true));
      const panel=ev=>setConfiguring(ev.type==='brain-config:shown'&&ev.detail?ev.detail.brainId:null);
      for(const t of ['brain-config:shown','brain-config:closed']){doc.addEventListener(t,panel);offs.push(()=>doc.removeEventListener(t,panel))}
    }
    offs.push(on('click',onClick),on('contextmenu',onContextMenu),on('keydown',onKeyDown),on('pointerdown',onPointerDown),on('pointermove',onPointerMove),on('pointerup',onPointerUp),on('pointercancel',onPointerUp),on('change',onChange),on('focusin',onFocusIn));
    if(host.addEventListener){host.addEventListener('wheel',onWheel,{passive:false});offs.push(()=>host.removeEventListener&&host.removeEventListener('wheel',onWheel,{passive:false}))}
    host.setAttribute&&host.setAttribute('data-architecture-settings-host','1');
    const ready=load();
    return {ready,load,loadLayout,render,select,toggle,remove,create,setActivation,moveNode,saveLayout,resetLayout,setConfiguring,openMenu,closeMenu,menuAction,configure,
      zoomTo,zoomBy,panBy,fitView,togglePanel,closePanel,reload:reloadWithFeedback,exportDocument,exportArchitecture,planImport,importArchitecture,destroy,state:st};
  }

  /* --- adaptateurs ----------------------------------------------------------- */

  /* Adaptateur de démonstration et de test : simule le serveur du contrat 11 sur une copie du snapshot
     (révision, verrous, gouvernance, application différée, création depuis `creatable`, disposition révisée).
     Il ne sert JAMAIS en production : la Slice 07 monte `createHttpAdapter`. */
  function createFixtureAdapter(snapshot,options){
    const o=options||{};
    let snap=clone(snapshot),n=1,layout={revision:o.layout&&o.layout.revision||null,positions:clone(o.layout&&o.layout.positions||{})},ln=1;
    const calls=[];
    const delay=()=>o.latencyMs>0?new Promise(r=>setTimeout(r,o.latencyMs)):Promise.resolve();
    const bump=()=>{snap.revision='f-'+(n++)};
    const fail=(status,code,reason)=>({ok:false,status,code,reason,snapshot:clone(snap)});
    const stale=base=>base!==snap.revision?fail(409,'architecture_revision_stale','La révision '+base+' est dépassée.'):null;
    return {
      calls,
      get snapshot(){return clone(snap)},
      async load(){calls.push(['load']);await delay();return clone(snap)},
      async setConnection(id,{base_revision,enabled}){
        calls.push(['setConnection',id,{base_revision,enabled}]);await delay();
        const c=snap.connections.find(x=>x.id===id);
        if(!c)return fail(422,'connection_unknown','Liaison inconnue.');
        const s=stale(base_revision);if(s)return s;
        if(c.mutability==='required_locked')return fail(423,'connection_locked',c.locked_reason||'Liaison verrouillée.');
        if(c.mutability==='governed')return fail(422,'connection_governed','Réglée dans la fenêtre du cerveau.');
        if(c.applies==='core_restart'||c.applies==='voice_restart')c.pending=enabled===c.enabled?null:{enabled:!!enabled,applies:c.applies};
        else{c.enabled=!!enabled;c.pending=null}
        bump();return {ok:true,snapshot:clone(snap)};
      },
      async createConnection({base_revision,source,target,channel}){
        calls.push(['createConnection',{base_revision,source,target,channel}]);await delay();
        const s=stale(base_revision);if(s)return s;
        const list=snap.creatable||[];
        const i=list.findIndex(x=>x.source.node===source.node&&x.source.port===source.port&&x.target.node===target.node&&x.target.port===target.port&&x.channel===channel);
        if(i<0)return fail(422,'connection_incompatible','Ports incompatibles.');
        const opt=list.splice(i,1)[0];
        snap.connections.push({id:`${source.node}.${source.port}->${target.node}.${target.port}`,source,target,channel,purpose:opt.purpose||'',enabled:true,
          mutability:'creatable_removable',locked_reason:'',impact_when_disabled:opt.impact_when_disabled||'',applies:opt.applies||'next_turn',pending:null,governed_by:null,binding:opt.binding||''});
        bump();return {ok:true,snapshot:clone(snap)};
      },
      async removeConnection(id,{base_revision}){
        calls.push(['removeConnection',id,{base_revision}]);await delay();
        const c=snap.connections.find(x=>x.id===id);
        if(!c)return fail(422,'connection_unknown','Liaison inconnue.');
        const s=stale(base_revision);if(s)return s;
        if(c.mutability!=='creatable_removable')return fail(423,'connection_locked',c.locked_reason||'Liaison non supprimable.');
        snap.connections=snap.connections.filter(x=>x.id!==id);
        (snap.creatable=snap.creatable||[]).push({source:c.source,target:c.target,channel:c.channel,purpose:c.purpose});
        bump();return {ok:true,snapshot:clone(snap)};
      },
      async loadLayout(){calls.push(['loadLayout']);await delay();return clone(layout)},
      /* `options.activity` : liste de réponses du fil (une par sonde ; la dernière se répète), ou fonction(after). */
      ...(o.activity?{async loadActivity(after){calls.push(['loadActivity',after]);await delay();
        const a=o.activity;if(typeof a==='function')return clone(await a(after));
        const r=a.length>1?a.shift():a[0];if(r&&r.error)throw codedError(r.error.code,r.error.message);return clone(r)}}:{}),
      setSnapshot(next){snap=clone(next)},
      async saveLayout({base_revision,positions}){
        calls.push(['saveLayout',{base_revision,positions:clone(positions)}]);await delay();
        if(base_revision!==layout.revision)return {ok:false,status:409,code:'layout_revision_stale',reason:'Disposition modifiée ailleurs.',layout:clone(layout)};
        layout={revision:'l-'+(ln++),positions:clone(positions)};return {ok:true,layout:clone(layout)};
      },
    };
  }

  /* Transport HTTP des routes du contrat 11 (montées par la Slice 07). Les refus du serveur deviennent des
     résultats `{ok:false,…}` ; seuls les échecs de transport lèvent (issue inconnue). */
  function createHttpAdapter(options){
    const o=options||{},base=o.base||'/api/architecture',timeoutMs=Number(o.timeoutMs)>0?Number(o.timeoutMs):DEFAULT_TIMEOUT_MS;
    const fetchImpl=o.fetch||(root.fetch&&root.fetch.bind(root));
    const call=(path,init)=>request(base+path,init);
    async function request(url,init){
      const ctl=typeof root.AbortController==='function'?new root.AbortController():null;
      const timer=ctl?setTimeout(()=>ctl.abort(),timeoutMs):null;
      let r;
      try{r=await fetchImpl(url,{...(init||{}),headers:{'Content-Type':'application/json',...(init&&init.headers||{})},signal:ctl?ctl.signal:undefined})}
      catch(e){
        if(e&&e.name==='AbortError')throw codedError('architecture_timeout',`Pas de réponse du Control Center après ${Math.round(timeoutMs/1000)} s.`);
        throw codedError('architecture_unreachable','Control Center injoignable : '+(e&&e.message||e));
      }finally{if(timer!=null)clearTimeout(timer)}
      const text=await r.text();let body={};
      try{body=text?JSON.parse(text):{}}catch(_e){body={ok:false,code:'architecture_payload_invalid',reason:'Réponse non JSON : '+text.slice(0,160)}}
      const envelope=body&&typeof body.error==='object'&&body.error?body.error:null;
      const code=body.code||(envelope&&envelope.code)||(r.headers&&r.headers.get&&r.headers.get('X-Jarvis-Error-Code'))||'';
      const reason=body.reason||(envelope&&envelope.message)||(typeof body.error==='string'?body.error:'')||('HTTP '+r.status);
      return {status:r.status,ok:r.ok&&body.ok!==false,body,code,reason};
    }
    const result=x=>x.ok?{ok:true,snapshot:x.body.snapshot||null}:{ok:false,status:x.status,code:x.code||'architecture_write_refused',reason:x.reason,snapshot:x.body&&x.body.snapshot||null};
    const json=v=>JSON.stringify(v);
    return {
      async load(){const x=await call('',{method:'GET'});if(!x.ok)throw codedError(x.code||'architecture_load_failed',x.reason,{status:x.status});return x.body.snapshot||x.body},
      async setConnection(id,b){return result(await call('/connections/'+encodeURIComponent(id),{method:'POST',body:json(b)}))},
      async createConnection(b){return result(await call('/connections',{method:'POST',body:json(b)}))},
      async removeConnection(id,{base_revision}){return result(await call('/connections/'+encodeURIComponent(id)+'?base_revision='+encodeURIComponent(base_revision??''),{method:'DELETE'}))},
      async loadLayout(){const x=await call('/layout',{method:'GET'});if(!x.ok)throw codedError(x.code||'layout_load_failed',x.reason,{status:x.status});return x.body.layout||x.body},
      /* Fil d'activité des cerveaux de Symphonia (mode assistant, Slice 06 de maestro-brains-v1) ; refus = erreur codée. */
      async loadActivity(after){const x=await request((o.activityUrl||'/api/maestro/brains/activity')+(after?'?after='+encodeURIComponent(after):''),{method:'GET'});
        if(!x.ok)throw codedError(x.code||'maestro_brain_activity_failed',x.reason,{status:x.status});return x.body},
      async saveLayout(b){const x=await call('/layout',{method:'PUT',body:json(b)});
        return x.ok?{ok:true,layout:x.body.layout||x.body}:{ok:false,status:x.status,code:x.code||'layout_save_refused',reason:x.reason,layout:x.body&&x.body.layout||null}},
    };
  }

  const STYLE=`
/* Onglet Architecture (refonte-ui-settings, Slice 04 ; graphe plein espace depuis les retours Human du 25/10). Jetons et
   primitives de la fondation visuelle seulement (--set-*, .set-btn, .set-stat, .set-dot, .set-switch) ; ce qui suit ne
   porte que la composition (canevas, barre d'outils et ses panneaux, zoom, messages) et le graphe (nœuds, liaisons,
   libellés, ports, inspecteur, menu). */
.arch{--arch-ink:var(--set-ink);--arch-ink-2:var(--set-ink-2);--arch-ink-3:var(--set-ink-3);--arch-hair:var(--set-hair-2);
  --arch-glass:var(--set-glass-float);--arch-r:var(--set-r-lg);
  --ch-audio:var(--set-cyan);--ch-request:var(--set-blue);--ch-response:var(--set-magenta);--ch-speech:var(--set-magenta);
  --ch-tool_call:var(--set-teal);--ch-event:var(--set-violet);--ch-other:var(--set-off);
  container-type:inline-size;display:grid;grid-template-columns:minmax(0,1fr);grid-template-rows:minmax(0,1fr);min-width:0;color:var(--arch-ink);font-size:13px;line-height:1.5}
.arch *{box-sizing:border-box}
.arch code{font-family:var(--set-mono);font-size:11.5px;color:var(--arch-ink-2)}
.arch-g{width:16px;height:16px;flex:none;fill:none;stroke:currentColor;stroke-width:1.7;stroke-linecap:round;stroke-linejoin:round}
.arch-g-sm{width:13px;height:13px}.arch-g-lg{width:22px;height:22px}
.arch-hint{color:var(--arch-ink-2);font-size:var(--set-fs-small)}
.arch-bad{color:var(--set-bad)}
.arch-sr{position:absolute;width:1px;height:1px;margin:-1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
.arch :focus-visible{outline:var(--set-focus-w) solid var(--set-focus);outline-offset:var(--set-focus-offset)}
.ch-audio{--ch:var(--ch-audio)}.ch-request{--ch:var(--ch-request)}.ch-response{--ch:var(--ch-response)}.ch-speech{--ch:var(--ch-speech)}
.ch-tool_call{--ch:var(--ch-tool_call)}.ch-event{--ch:var(--ch-event)}.ch-other{--ch:var(--ch-other)}

/* --- barre d'outils flottante (en haut à droite du graphe) et ses panneaux ancrés ------------------------------ */
.arch-tools{position:absolute;top:12px;right:12px;z-index:5;display:flex;flex-wrap:wrap;justify-content:flex-end;gap:6px;max-width:calc(100% - 24px)}
.arch-tool{position:relative;display:inline-flex;align-items:center;gap:7px;height:36px;padding:0 12px;border-radius:var(--set-r-pill);border:1px solid var(--set-hair-3);
  background:var(--set-glass-float);backdrop-filter:blur(var(--set-blur));color:var(--arch-ink);font:inherit;font-size:13px;font-weight:500;cursor:pointer;
  box-shadow:0 10px 26px -16px rgba(0,0,0,.9);transition:border-color var(--shell-dur-fast),background-color var(--shell-dur-fast)}
.arch-tool:hover,.arch-tool[aria-expanded=true]{border-color:color-mix(in srgb,var(--set-cyan) 60%,transparent);background:color-mix(in srgb,var(--set-cyan) 10%,var(--set-glass-float))}
.arch-tool[aria-disabled=true]{opacity:var(--set-disabled);cursor:progress}
.arch-tool-caret{transform:rotate(90deg);opacity:.7;transition:transform var(--shell-dur-fast)}
.arch-tool[aria-expanded=true] .arch-tool-caret{transform:rotate(-90deg)}
.arch-tool-dot{width:9px;height:9px;flex:none;border-radius:50%;background:var(--set-ok);box-shadow:0 0 8px var(--set-ok)}
.arch-tool-dot.off{background:var(--set-warn);box-shadow:0 0 8px var(--set-warn)}
.arch-tool-dot.bad{background:var(--set-bad);box-shadow:0 0 8px var(--set-bad);border-radius:2px;transform:rotate(45deg)}
.arch-pop{position:absolute;top:56px;right:12px;z-index:var(--set-z-popover);display:grid;gap:var(--set-sp-3);align-content:start;width:min(400px,calc(100% - 24px));
  max-height:calc(100% - 128px);overflow:auto;overscroll-behavior:contain;padding:var(--set-sp-4);border-radius:var(--set-r-lg);
  border:1px solid color-mix(in srgb,var(--set-cyan) 40%,var(--set-hair-2));background:var(--set-glass-float);backdrop-filter:blur(var(--set-blur));
  box-shadow:0 24px 60px -20px rgba(0,0,0,.85),0 0 30px -16px var(--set-cyan);animation:set-float-in var(--shell-dur) var(--shell-ease)}
.arch-pop-title{display:flex;align-items:center;gap:8px;margin:0;font-size:15px;font-weight:600}
.arch-pop-title>.arch-g{color:var(--set-cyan)}
.arch-pop-actions{display:flex;flex-wrap:wrap;gap:var(--set-sp-2)}
.arch-pop-btn{flex:1 1 100%;justify-content:flex-start;min-width:0}
.arch-pop-btn[aria-disabled=true]{opacity:var(--set-disabled);cursor:progress}
.arch-pop .arch-hint{margin:0}
.arch-rev{display:inline-flex;gap:4px;min-width:0;max-width:100%;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.arch-rev code{overflow:hidden;text-overflow:ellipsis;max-width:16ch}
.arch-health{margin:0;color:var(--arch-ink);font-size:var(--set-fs-body);font-weight:500}
.arch-stats{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:var(--set-sp-2)}
.arch-stat{padding:var(--set-sp-2) 10px;gap:4px}
.arch-stat .set-stat-icon{width:18px;height:18px}
.arch-stat .set-stat-value{font-size:20px}
.arch-stat .set-stat-label{font-size:var(--set-fs-micro)}
.arch-of{font-size:13px;color:var(--arch-ink-2)}
.arch-voice{display:flex;flex-wrap:wrap;align-items:center;gap:4px 8px;padding-top:var(--set-sp-3);border-top:1px solid var(--set-hair);font-size:var(--set-fs-small)}
.arch-voice>.arch-g{color:var(--set-cyan)}
.arch-voice-k{color:var(--arch-ink-2)}.arch-voice-v{font-weight:600}
/* Zoom (en bas à droite) et messages (en bas à gauche), par-dessus le graphe. */
.arch-zoombar{position:absolute;right:12px;bottom:12px;z-index:5;display:flex;align-items:center;gap:2px;padding:3px;border-radius:var(--set-r-pill);
  border:1px solid var(--set-hair-3);background:var(--set-glass-float);backdrop-filter:blur(var(--set-blur));box-shadow:0 10px 26px -16px rgba(0,0,0,.9)}
.arch-zoom-btn{display:grid;place-items:center;width:32px;height:32px;border-radius:50%;border:1px solid transparent;background:none;color:var(--arch-ink);cursor:pointer}
.arch-zoom-btn:hover{border-color:var(--set-hair-3);background:var(--set-hair)}
.arch-zoom-level{min-width:48px;text-align:center;font-size:12px;font-variant-numeric:tabular-nums;color:var(--arch-ink-2)}
.arch-notes{position:absolute;left:12px;bottom:12px;z-index:5;display:grid;gap:8px;width:min(560px,calc(100% - 220px));max-height:calc(100% - 80px);overflow:auto}
.arch-notes>*{background:var(--set-glass-float);backdrop-filter:blur(var(--set-blur))}
.arch-notes>.arch-status{padding:8px 12px;border-radius:var(--set-r-md);border:1px solid var(--arch-hair)}
.arch-toast{align-items:center}.arch-toast>div{flex:1;min-width:0}
@container (max-width:640px){.arch-notes{width:calc(100% - 24px);bottom:60px}.arch-tool>span:not(.arch-tool-dot):not(.arch-sr){display:none}}
.arch-status{display:flex;flex-wrap:wrap;align-items:center;gap:6px 12px}
.arch-layout-note{font-size:var(--set-fs-small);color:var(--arch-ink-2)}.arch-layout-note.bad{color:var(--set-bad)}.arch-layout-note.ok{color:var(--set-ok)}

/* --- étiquettes, notices, attente -------------------------------------------------------------------------- */
.arch-tag{display:inline-flex;align-items:center;gap:4px;padding:1px 8px;border:1px solid var(--arch-hair);border-radius:var(--set-r-pill);font-size:11px;color:var(--arch-ink-2);white-space:nowrap}
.arch-tag.ok{color:var(--set-ok);border-color:color-mix(in srgb,var(--set-ok) 45%,transparent)}
.arch-tag.ch{color:var(--arch-ink);border-color:color-mix(in srgb,var(--ch,var(--set-hair-3)) 60%,transparent)}
.arch-linkbtn{background:none;border:0;padding:0;color:var(--set-cyan);font:inherit;font-size:12px;cursor:pointer;text-decoration:underline;text-underline-offset:3px}
.arch-icon-btn{display:grid;place-items:center;width:32px;height:32px;flex:none;border-radius:var(--set-r-sm);border:1px solid transparent;background:none;color:var(--arch-ink-2);cursor:pointer}
.arch-icon-btn:hover{border-color:var(--arch-hair);color:var(--arch-ink)}
.arch-actions{display:flex;flex-wrap:wrap;gap:var(--set-sp-2)}
.arch-notice{display:flex;gap:10px;align-items:flex-start;padding:10px 12px;border-radius:var(--set-r-md);border:1px solid var(--arch-hair);background:var(--set-glass-sunken);font-size:12.5px}
.arch-notice p{margin:0}.arch-notice .arch-hint{margin-top:3px}
.arch-notice.bad{border-color:color-mix(in srgb,var(--set-bad) 55%,transparent);background:color-mix(in srgb,var(--set-bad) 9%,transparent)}
.arch-notice.bad .arch-notice-g{color:var(--set-bad)}
.arch-notice.ok{border-color:color-mix(in srgb,var(--set-ok) 45%,transparent);background:color-mix(in srgb,var(--set-ok) 7%,transparent)}
.arch-notice.ok .arch-notice-g{color:var(--set-ok)}
.arch-notice.warn{border-color:color-mix(in srgb,var(--set-warn) 50%,transparent);background:color-mix(in srgb,var(--set-warn) 7%,transparent)}
.arch-notice.warn .arch-notice-g{color:var(--set-warn)}
.arch-code{display:block;margin-top:4px;font-size:11.5px;color:var(--arch-ink-2)}
.arch-wait{display:inline-flex;flex-wrap:wrap;align-items:center;gap:8px;font-size:12px}
.arch-spin{width:12px;height:12px;flex:none;border-radius:50%;border:2px solid color-mix(in srgb,var(--set-cyan) 25%,transparent);border-top-color:var(--set-cyan);animation:archSpin .9s linear infinite}
.arch-elapsed{font-variant-numeric:tabular-nums;color:var(--arch-ink)}
@keyframes archSpin{to{transform:rotate(360deg)}}

/* --- canevas ----------------------------------------------------------------------------------------------- */
/* Le canevas prend toute la hauteur que lui donne la page (section « fill » des Réglages ; ailleurs une hauteur par
   défaut), 320 px au moins ; il ne défile pas : la vue se déplace (translation) et se zoome (échelle) sur le monde. */
.arch-main{position:relative;min-width:0;height:min(78vh,820px);min-height:320px;display:grid;grid-template-columns:minmax(0,1fr);grid-template-rows:minmax(0,1fr)}
.arch-canvas{position:relative;min-height:320px;overflow:hidden;touch-action:none;
  border:1px solid color-mix(in srgb,var(--set-blue) 24%,var(--set-hair));border-radius:var(--set-r-xl);
  background:radial-gradient(circle at 1px 1px,color-mix(in srgb,var(--arch-ink-3) 20%,transparent) 1px,transparent 1.4px) 0 0/24px 24px,
    radial-gradient(90% 70% at 50% 0%,color-mix(in srgb,var(--set-blue) 9%,transparent),transparent 70%),var(--set-glass-sunken);
  box-shadow:inset 0 0 0 1px rgba(0,0,0,.25),inset 0 18px 40px -30px color-mix(in srgb,var(--set-blue) 60%,transparent)}
.arch-canvas-skel{display:grid;place-items:center}
.arch-centered{display:grid;justify-items:center;gap:8px;max-width:52ch;padding:32px;text-align:center}
.arch-centered h3{margin:0;font-size:16px}
.arch-error h3{color:var(--set-bad)}
.arch-canvas.panning{cursor:grabbing;user-select:none}
.arch-world{position:absolute;left:0;top:0;transform-origin:0 0}
.arch-edges{position:absolute;inset:0 auto auto 0;overflow:visible;pointer-events:none}
.arch-edge{fill:none;stroke:var(--ch,var(--arch-ink-2));stroke-width:2;stroke-linecap:round}
.arch-edge.on{filter:drop-shadow(0 0 3px color-mix(in srgb,var(--ch,transparent) 75%,transparent))}
.arch-mk{fill:var(--ch,var(--arch-ink-2));stroke:none}
.arch-casing{fill:none;stroke:var(--ch);stroke-width:9;opacity:.16;stroke-linecap:round}
.arch-edge.m-required_locked{stroke-width:3}
.arch-edge.m-toggleable.on{stroke-dasharray:none}
.arch-edge.off{stroke-dasharray:6 6;opacity:.45;filter:none}
.arch-edge.m-creatable_removable{stroke-dasharray:12 4 2 4}
.arch-edge.m-creatable_removable.off{stroke-dasharray:12 4 2 4;opacity:.45}
.arch-edge.m-governed{stroke-dasharray:.5 6;stroke-width:2.6}
.arch-edge.fb{stroke-dasharray:10 6;stroke-width:2.2;opacity:.8}
.arch-edge.sel{stroke-width:4.2}
.arch-hit{fill:none;stroke:transparent;stroke-width:16;pointer-events:stroke;cursor:pointer}

/* Nœud : médaillon lumineux, nom fort, type, état en mot, ports. Teinte : --arch-accent (visual.accent ou type). */
.arch-node{position:absolute;width:${NODE_W}px;height:${NODE_H}px;display:grid;grid-template-rows:auto auto 1fr;gap:6px;padding:12px 12px 10px;
  border-radius:var(--set-r-lg);border:1px solid color-mix(in srgb,var(--arch-accent) 62%,transparent);
  background:radial-gradient(130% 100% at 0% 0%,color-mix(in srgb,var(--arch-accent) 17%,transparent),transparent 62%),var(--arch-glass);
  box-shadow:0 0 0 1px rgba(0,0,0,.3),0 0 24px -8px color-mix(in srgb,var(--arch-accent) 70%,transparent),inset 0 1px 0 rgba(255,255,255,.06);
  backdrop-filter:blur(var(--set-blur));cursor:grab;touch-action:none;user-select:none;transition:box-shadow var(--shell-dur),border-color var(--shell-dur)}
.arch-node:hover{border-color:var(--arch-accent)}
.arch-node.sel{border-color:var(--arch-accent);box-shadow:0 0 0 1px var(--arch-accent),0 0 30px -6px var(--arch-accent),inset 0 1px 0 rgba(255,255,255,.08)}
.arch-node.cfg::after{content:"";position:absolute;inset:-7px;border:1.5px dashed var(--arch-accent);border-radius:calc(var(--set-r-lg) + 6px);pointer-events:none;
  box-shadow:0 0 22px -6px var(--arch-accent)}
.arch-node.dragging{cursor:grabbing;box-shadow:0 22px 40px -14px rgba(0,0,0,.85),0 0 0 1px var(--arch-accent);z-index:3}
.arch-node.s-inactive,.arch-node.s-unavailable{border-style:dashed;box-shadow:0 0 0 1px rgba(0,0,0,.3)}
.arch-node.s-inactive .arch-tile,.arch-node.s-unavailable .arch-tile{opacity:.55;box-shadow:none}
.arch-node.s-unavailable{border-color:color-mix(in srgb,var(--set-bad) 55%,transparent)}
/* Rôle de Symphonia (mode assistant) : l'agent lié, sur le nœud ; le nom se replie, jamais tronqué. */
.arch-agent{display:inline-flex;align-items:flex-start;gap:4px;min-width:0;max-width:100%;padding:1px 7px;border-radius:var(--set-r-pill);font-size:11.5px;line-height:1.35;
  border:1px solid color-mix(in srgb,var(--arch-accent) 45%,transparent);background:color-mix(in srgb,var(--arch-accent) 12%,transparent);overflow-wrap:anywhere}
.arch-agent .arch-g{margin-top:2px}
.arch-agent.none{border-style:dashed;color:var(--arch-ink-2);background:transparent}
/* Pulsation d'activité : le nœud du rôle qui a agi et la liaison que l'étape a traversée (fil du serveur). */
@keyframes arch-node-pulse{0%{box-shadow:0 0 0 0 color-mix(in srgb,var(--arch-pulse) 75%,transparent),0 0 34px -4px var(--arch-pulse)}100%{box-shadow:0 0 0 22px transparent,0 0 24px -8px color-mix(in srgb,var(--arch-accent) 70%,transparent)}}
@keyframes arch-edge-flow{from{stroke-dashoffset:42}to{stroke-dashoffset:0}}
.arch-node.pulse{--arch-pulse:var(--set-ok);animation:arch-node-pulse ${PULSE_MS}ms ease-out}
.pulse.tone-warn{--arch-pulse:var(--set-warn)}.pulse.tone-bad{--arch-pulse:var(--set-bad)}.pulse.tone-quiet{--arch-pulse:var(--arch-ink-2)}
g.pulse .arch-edge{stroke-dasharray:9 5;stroke-width:3.6;opacity:1;animation:arch-edge-flow 450ms linear 4;filter:drop-shadow(0 0 6px var(--ch))}
.arch-activity-box h4{margin:0 0 4px;font-size:12px;color:var(--arch-ink-2);font-weight:600}
.arch-activity{list-style:none;margin:0;padding:0;display:grid;gap:3px;font-size:12px}
.arch-activity li{padding-left:10px;border-left:2px solid var(--set-ok);overflow-wrap:anywhere}
.arch-activity li.tone-warn{border-color:var(--set-warn)}.arch-activity li.tone-bad{border-color:var(--set-bad)}.arch-activity li.tone-quiet{border-color:var(--arch-ink-3)}
.arch-node-head{display:flex;align-items:center;gap:10px;min-width:0}
.arch-tile{display:grid;place-items:center;width:38px;height:38px;flex:none;border-radius:50%;color:var(--arch-accent);
  border:1px solid color-mix(in srgb,var(--arch-accent) 60%,transparent);
  background:radial-gradient(circle at 50% 35%,color-mix(in srgb,var(--arch-accent) 26%,rgba(3,8,12,.7)),rgba(3,8,12,.9));
  box-shadow:0 0 16px -4px var(--arch-accent),inset 0 0 10px color-mix(in srgb,var(--arch-accent) 25%,transparent)}
.arch-node-text{display:grid;min-width:0;flex:1}
/* Nom et sous-titre se replient (jamais tronqués) : « Task Brain · PA », « Cerveau · symphonia » tiennent en deux lignes. */
.arch-node-name{font-weight:600;font-size:15px;line-height:1.2;overflow-wrap:anywhere}
.arch-node-sub{font-size:11.5px;line-height:1.3;color:var(--arch-ink-2);overflow-wrap:anywhere}
.arch-more{display:grid;place-items:center;width:30px;height:30px;flex:none;border-radius:var(--set-r-sm);border:1px solid var(--arch-hair);background:rgba(3,8,12,.5);color:var(--arch-ink-2);cursor:pointer}
.arch-more:hover,.arch-more[aria-expanded="true"]{color:var(--arch-ink);border-color:var(--arch-accent)}
.arch-node-meta{display:flex;flex-wrap:wrap;gap:6px;align-items:center}
.arch-state{display:inline-flex;align-items:center;gap:6px;font-size:12px}
.arch-dot{width:8px;height:8px;border-radius:50%;flex:none}
.arch-state.ok .arch-dot{background:var(--set-ok);box-shadow:0 0 8px var(--set-ok)}
.arch-state.off{color:var(--arch-ink-2)}.arch-state.off .arch-dot{border:1.5px solid var(--arch-ink-2)}
.arch-state.shadow .arch-dot{background:linear-gradient(90deg,var(--set-warn) 50%,transparent 50%);border:1.5px solid var(--set-warn)}
.arch-state.bad{color:var(--set-bad)}.arch-state.bad .arch-dot{background:var(--set-bad);border-radius:1px;transform:rotate(45deg)}
.arch-ports{display:flex;flex-wrap:wrap;gap:4px;align-content:end;min-width:0}
.arch-port{display:inline-flex;align-items:center;gap:3px;padding:0 6px;height:20px;border-radius:5px;border:1px solid color-mix(in srgb,var(--ch,var(--arch-hair)) 32%,var(--set-hair));
  font-size:10.5px;color:var(--arch-ink-2);white-space:nowrap;background:rgba(3,8,12,.45);font-family:inherit}
.arch-port-dir{width:0;height:0;border:4px solid transparent}
.arch-port[data-dir="in"] .arch-port-dir{border-right-color:var(--ch,currentColor);margin-left:-4px}
.arch-port[data-dir="out"] .arch-port-dir{border-left-color:var(--ch,currentColor);margin-right:-4px;order:2}
.arch-port.source,.arch-port.target{cursor:pointer;color:var(--arch-ink);border-color:var(--set-cyan)}
.arch-port.target{background:color-mix(in srgb,var(--set-cyan) 22%,transparent);animation:archPulse 1.6s ease-in-out infinite}
.arch-port.linking{border-style:dashed;color:var(--set-cyan)}
@keyframes archPulse{50%{box-shadow:0 0 0 4px color-mix(in srgb,var(--set-cyan) 25%,transparent)}}
.arch-labels{position:absolute;inset:0;pointer-events:none}
.arch-label{position:absolute;transform:translate(-50%,-50%);pointer-events:auto;display:inline-flex;align-items:center;gap:5px;height:24px;padding:0 9px;border-radius:var(--set-r-pill);
  border:1px solid color-mix(in srgb,var(--ch,var(--arch-hair)) 60%,transparent);background:var(--arch-glass);color:var(--arch-ink);font:inherit;font-size:11.5px;
  cursor:pointer;white-space:nowrap;backdrop-filter:blur(6px);z-index:2;box-shadow:0 0 14px -6px var(--ch,transparent)}
.arch-label>.arch-g{color:var(--ch,currentColor)}
.arch-label.off{color:var(--arch-ink-2);border-style:dashed;box-shadow:none}
.arch-label.m-governed{border-style:dotted}
.arch-label.fb{border-style:dashed;font-style:italic}
.arch-label.sel{box-shadow:0 0 0 2px var(--ch,var(--set-cyan))}
.arch-pending-g{color:var(--set-warn)}
.arch-label>.arch-pending-g{color:var(--set-warn)}
.arch-menu{position:absolute;z-index:var(--set-z-popover);min-width:200px;display:grid;padding:6px;border-radius:var(--set-r-md);border:1px solid var(--set-hair-3);background:var(--set-glass-float);
  box-shadow:0 18px 40px -12px rgba(0,0,0,.85)}
.arch-menu-item{display:flex;align-items:center;gap:9px;min-height:34px;padding:6px 10px;border:0;border-radius:7px;background:none;color:var(--arch-ink);font:inherit;text-align:left;cursor:pointer}
.arch-menu-item:hover,.arch-menu-item:focus-visible{background:color-mix(in srgb,var(--set-cyan) 14%,transparent);outline:none}
.arch-menu-note{display:flex;gap:6px;align-items:flex-start;margin:4px 0 0;padding:6px 10px 4px;border-top:1px solid var(--arch-hair);font-size:11.5px;color:var(--arch-ink-2);max-width:260px}
.arch-linking{position:absolute;top:12px;left:12px;z-index:6;display:inline-flex;flex-wrap:wrap;align-items:center;gap:8px;max-width:calc(100% - 24px);padding:6px 12px;border-radius:var(--set-r-pill);
  border:1px solid var(--set-cyan);background:var(--set-glass-float);font-size:12px}

/* Inspecteur : flotte au bord du canevas opposé à l'élément choisi, sous la barre d'outils et au-dessus du zoom. */
.arch-inspector{position:absolute;top:56px;right:12px;z-index:var(--set-z-float);display:grid;gap:10px;align-content:start;width:min(340px,calc(100% - 24px));max-height:calc(100% - 116px);
  overflow:auto;overscroll-behavior:contain;padding:16px;border-radius:var(--set-r-lg);border:1px solid color-mix(in srgb,var(--set-blue) 40%,var(--set-hair-2));
  background:var(--set-glass-float);backdrop-filter:blur(var(--set-blur));box-shadow:0 24px 60px -20px rgba(0,0,0,.85),0 0 30px -16px var(--set-blue)}
.arch-inspector.dock-left{right:auto;left:12px}
.arch-insp-head{display:flex;align-items:flex-start;justify-content:space-between;gap:8px}
.arch-inspector h3{margin:0;font-size:15px;line-height:1.35}
.arch-inspector h3:focus{outline:none}
.arch-arrow{color:var(--set-cyan)}
.arch-purpose{margin:0;color:var(--arch-ink);max-width:60ch}
.arch-insp-tags{display:flex;flex-wrap:wrap;gap:6px}
.arch-facts{display:grid;grid-template-columns:auto 1fr;gap:6px 12px;margin:0;font-size:12.5px}
.arch-facts dt{color:var(--arch-ink-2)}.arch-facts dd{margin:0;min-width:0;overflow-wrap:anywhere}
.arch-insp-list h4{margin:4px 0;font-size:12px;font-weight:600;color:var(--arch-ink-2)}
.arch-insp-list ul{margin:0;padding:0;list-style:none;display:grid;gap:4px}
.arch-switch{border-radius:var(--set-r-md);padding:4px 8px 4px 4px}
.arch-switch .arch-hint{font-weight:400}

/* --- légende (panneau de la barre d'outils) ---------------------------------------------------------------- */
.arch-legend{display:grid;gap:var(--set-sp-2)}
.arch-legend h4{margin:0;font-size:12px;font-weight:600;color:var(--arch-ink-2)}
.arch-legend ul{margin:0;padding:0;list-style:none;display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:6px 16px}
.arch-legend .arch-legend-wide{grid-column:1/-1}
.arch-legend-hint{color:var(--arch-ink-3)}
.arch-legend li{display:flex;align-items:center;gap:8px;font-size:12px;color:var(--arch-ink-2)}
.arch-legend li>.arch-g{color:var(--arch-ink)}
.arch-legend strong{color:var(--arch-ink);font-weight:600}
.arch-legend .arch-hint{margin:0}
.arch-legend-line{--ch:var(--arch-ink-2);width:44px;height:10px;flex:none;overflow:visible}
@media(prefers-reduced-motion:reduce){.arch *{transition:none!important}.arch-node.pulse,g.pulse .arch-edge{animation:none}.arch-node.pulse{outline:2px solid var(--arch-pulse);outline-offset:3px}.arch-port.target{animation:none}.arch-spin{animation-duration:2.4s}}
@media(forced-colors:active){.arch-node,.arch-label,.arch-inspector,.arch-canvas,.arch-tool,.arch-pop,.arch-zoombar{border-color:CanvasText}.arch-edge{stroke:CanvasText;filter:none}}
`;

  root.JarvisArchitectureSettings=Object.freeze({mount,createFixtureAdapter,createHttpAdapter,normalizeSnapshot,autoLayout,STYLE_ID,
    ZOOM:Object.freeze({MIN:ZOOM_MIN,MAX:ZOOM_MAX,STEP:ZOOM_STEP,PAN_THRESHOLD}),EXPORT_FORMAT,clampZoom,zoomAnchor,wheelFactor});
  if(typeof module==='object'&&module&&module.exports)module.exports=root.JarvisArchitectureSettings;
})(typeof window!=='undefined'?window:globalThis);
