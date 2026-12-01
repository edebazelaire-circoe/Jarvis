/* Barehands en mode test : pointeur à mains nues pour le Control Center.

   Réimplémentation native et réduite de l'idée Barehands (aucun code upstream
   AGPL repris) : la webcam suit les mains avec MediaPipe Hand Landmarker, servi
   localement par le Control Center (/barehands/assets/…), sans service cloud.
   Chaque main détectée affiche un jeton qui suit l'index ; un pincement
   pouce-index clique sous le jeton.

   Deux parties, comme `control_center_work.js` :
   - `JarvisBarehandsCore`, logique pure (géométrie, pincement, cycle de vie
     avec dépendances injectées), exécutée telle quelle par les tests (node) ;
   - un bloc navigateur qui branche la caméra, la surimpression, les clics et
     les sections Bare Hands des réglages (Slice 06). Les tests node ne l'exécutent pas. */

const JarvisBarehandsCore=(function(){
  /* Indices MediaPipe utiles : poignet, bout du pouce, bout de l'index, base du
     majeur — puis, depuis la Slice 04, les trois bouts de doigt qui manquaient
     pour lire une posture (majeur pour le pincement secondaire de la
     décision 21, annulaire et auriculaire pour la main ouverte et le poing). */
  const LM=Object.freeze({WRIST:0,THUMB_TIP:4,INDEX_MCP:5,INDEX_TIP:8,MIDDLE_MCP:9,
    MIDDLE_TIP:12,RING_TIP:16,PINKY_TIP:20});
  const DEFAULTS=Object.freeze({
    pressRatio:.28,     // pincé : pouce-index sous 28 % de la taille de la paume
    releaseRatio:.42,   // relâché au-dessus de 42 % (hystérésis : pas de clignotement)
    pressFrames:2,      // images consécutives pincées avant de valider
    /* Relâchement **confirmé** : une seule image au-dessus de `releaseRatio`
       faisait tomber l'objet tenu, et c'est exactement ce qu'un bout de doigt
       qui saute devant le visage ou le torse produit. Il faut désormais
       `releaseFrames` observations d'affilée **et** `releaseMs` écoulées depuis
       la première — une durée, pas seulement un compte, pour que le réglage
       vaille à 30 comme à 60 images/s. */
    releaseFrames:2,    // observations ouvertes d'affilée avant de relâcher
    releaseMs:60,       // …couvrant au moins cette durée
    /* Relâchement **relatif** (25/09/2026). `releaseRatio` seul exigeait
       ~4 cm d'écart pouce-index sur une paume de 9 cm — et bien plus face à la
       caméra, où l'écart se raccourcit en profondeur : « je relâche de
       plusieurs centimètres, ça n'est pas pris en compte ». Le contact se
       relâche désormais aussi dès que les doigts se sont rouverts de cet écart
       depuis le pincement le plus serré qu'il a connu (~1,4 cm), sous la même
       confirmation (`releaseFrames`, `releaseMs`). Symétrique à la reprise :
       après un tel relâchement, un nouveau contact exige de refermer d'autant
       depuis l'ouverture la plus large, sinon un doigt posé entre les deux
       seuils cliquerait en boucle. */
    releaseDeltaRatio:.15,
    /* Pendant un contact tenu, une image dont le suivi est douteux (qualité
       sous le plancher) ne prouve **rien** : elle ne relâche pas et n'efface
       pas un relâchement en cours. Au-delà de cette durée de doute continu,
       les observations comptent de nouveau — sinon une main restée au bord du
       cadre ne pourrait jamais lâcher ce qu'elle tient. */
    releaseDoubtMaxMs:400,
    /* Qualité **propre au pincement** : « je vois bien la main, mais je ne
       crois pas ces doigts-là ». Lue par canal, sur la **profondeur** : le rapport relu sur les `worldLandmarks` (3D, voir
       `worldPinchRatioFor`). Devant le visage ou le torse, pouce et index se
       superposent à l'image alors qu'ils sont écartés en profondeur. Au-dessus
       de ce rapport 3D — une demi-paume, ~4 cm, loin de deux bouts de doigt qui
       se touchent (~0,2) — un contact ne **commence** pas. Veto seulement : la
       profondeur de MediaPipe est elle-même estimée, et elle ne décide ni d'un
       relâchement ni d'un contact à elle seule. 0 le coupe. */
    worldVetoRatio:.5,
    cooldownMs:450,     // anti-rebond : délai minimal entre deux clics d'une même main
    margin:.12,         // bord de l'image ignoré : l'écran entier reste atteignable
    mirror:true,        // caméra frontale : l'image est vue en miroir
    lostGraceMs:250,    // une main perdue garde son identité et son état ce temps-là
    /* Filtre adaptatif du jeton (Slice 03, architecture §3). Remplace le
       `smoothing:.45` fixe, qui ne pouvait pas tenir le repos et la vitesse à
       la fois. Voir `createPointerFilter`. */
    minCutoffHz:1.2,    // coupure au repos : plus bas = plus calme
    betaCutoff:.012,    // gain de réactivité : plus haut = moins de retard
    dCutoffHz:1,        // coupure de l'estimation de vitesse
    filterResetMs:400,  // trou au-delà duquel le filtre repart au lieu de croire la vitesse
    /* Immobilité (px/s de la fenêtre) : rampe, pas seuil binaire. */
    stillSpeedPx:28,    // en dessous, la main est posée
    moveSpeedPx:420,    // au-dessus, elle file franchement
    /* Association d'identité (architecture §2). Les distances sont en paumes :
       invariantes à la distance à la caméra, comme le pincement et le C. */
    matchRadiusPalms:1.6,      // porte : au-delà, ce n'est pas la même main
    predictMs:120,             // extrapolation bornée de la vitesse d'une piste
    trackVelocityBlend:.5,     // lissage de cette vitesse : traverser un croisement, pas suivre le bruit
    /* Qualité de suivi (contrat : `HandFrame.quality`). Voir `handQuality`. */
    qualityFloor:.25,          // recopie de `JarvisBarehandsContracts.HAND_QUALITY_FLOOR`
    qualityEdge:.04,           // bande d'image où le cadrage se dégrade
    qualityPalmMin:.06,        // paume en dessous de laquelle les rapports n'ont plus de sens
    qualityComplete:.6,        // fraction de points finis en dessous de laquelle la main est devinée
    qualityWarmupFrames:3,     // images consécutives avant qu'une piste soit « installée »
    /* Réveil et veille (décisions 4, 5, 7). Ces deux durées appartiennent au
       contrat (`JarvisBarehandsContracts.SLEEP_TIMEOUT_MS`, `WAKE_HOLD_MS`) ;
       elles sont recopiées ici parce que le bloc pur est chargé seul par les
       tests node et ne peut pas lire le contrat. Un test de parité refuse
       qu'elles divergent. */
    sleepTimeoutMs:30000,  // ACTIVE → SLEEP après ce temps sans main exploitable
    wakeHoldMs:1000,       // posture en C tenue avant de réveiller
    wakeIntervalMs:200,    // cadence du guetteur de veille (5 images/s)
    wakeGraceMs:400,       // trou toléré dans la posture (2 images du guetteur)
    /* Posture en C : pouce et index écartés sans se toucher (pré-pincement),
       index déplié. L'écart est rapporté à la paume, la portée de l'index au
       poignet : mêmes seuils quelle que soit la distance à la caméra.
       `wakeGapMin` reste au-dessus de `releaseRatio` pour qu'un pincement en
       cours ne se lise jamais comme un réveil.

       Ces quatre nombres sont les **zéros du score**, pas les seuils de
       réveil : avec l'adoucissement de `wakeSoft` et le `wakeScore` qu'il faut
       tenir, la bande qui soutient réellement un maintien est plus étroite —
       écart dans [0,499 ; 0,811] et portée ≥ 1,485, soit
       `wakeGapMin + s·wakeScore` … `wakeGapMax − s·wakeScore` et
       `wakeIndexMin·(1 + wakeSoft·wakeScore)`, avec
       `s = (wakeGapMax − wakeGapMin)·wakeSoft`. C'est la bande effective que
       la Slice 08 calibre, et celle que publie `docs/barehands-contracts.md`. */
    wakeGapMin:.46,        // écart où le score tombe à 0 côté pincement
    wakeGapMax:.85,        // écart où il tombe à 0 côté main ouverte
    wakeIndexMin:1.35,     // portée où il tombe à 0 : en dessous, un poing
    wakeSoft:.2,           // fraction de la plage où le score retombe à 0
    wakeScore:.5,          // score minimal tenu pour que la posture compte
    /* ---- Intention de pointer (tâche adaptative, Slice 03 ; § 17,
       décision 46). Suivre une main, vouloir pointer et montrer un curseur
       sont trois états : une main suivie ne dessine rien tant que cette
       intention n'est pas établie (`createPointingIntent`).

       Le score d'**entrée** est la posture de visée (C ou pré-pincement,
       `pointingPostureScore`) pondérée par l'immobilité : une main qui file
       en travers du champ ne vise pas. Le **maintien**, lui, ne lit que la
       posture — un curseur établi ne disparaît pas parce qu'on vise vite.
       Deux seuils (hystérésis de valeur) et deux durées (hystérésis de temps),
       en millisecondes : mêmes réglages à 30 et à 60 images/s. */
    pointingEnterScore:.5,   // score d'entrée tenu pour devenir candidate (même valeur que wakeScore)
    pointingExitScore:.3,    // posture sous laquelle une intention établie commence à se perdre
    pointingEnterMs:150,     // candidate tenue avant que le curseur s'affiche (un C qui passe ne dessine rien)
    pointingExitMs:300,      // posture perdue (ou main absente) tenue avant que le curseur disparaisse
    pointingMotionFloor:.4,  // poids du score d'entrée à pleine vitesse (1 = la vitesse ne compte pas)
    /* **Le C qui réveille est le C qui vise** (reprise QA, décision d'agent 0).
       Majeur, annulaire et auriculaire doivent être **courbés**, pas plats :
       le plus loin des trois bouts, en paumes depuis le poignet, plafonne la
       posture — 1 en dessous de `pointingFoldStartPalms`, 0 au-delà de
       `pointingFoldEndPalms`. Une main plate porte ses bouts vers 1,8 – 2,0
       paumes, une main détendue fléchie de 20° vers 1,8, de 30° vers 1,58 ;
       un C courbé les ramène sous 1,45.

       **Vérifié sur de vraies mains** (fusion du 28/09 avec le correctif de
       l'Humain, 89388a0) : passées au vrai MediaPipe
       (`tests/fixtures/barehands_real_hands.v1.json`, 17 mains), une paume
       grande ouverte — `open_palm_03`, écart pouce-index 0,613 paume en plein
       milieu de la bande, index à 1,725 — marquait **1,000** au C seul et
       réveillait toute seule au bout d'une seconde : le déclenchement
       intempestif signalé trois fois de suite. Sur ce jeu, le plus loin des
       trois bouts vaut au plus 1,23 paume main en visée ou fermée, au moins
       1,71 main ouverte ou « OK » : la rampe 1,45 → 1,6 tombe dans l'intervalle
       vide. Ce n'est **pas** exiger « un C avec la main » : les trois doigts ne
       dessinent rien, on demande seulement qu'ils soient hors du chemin, ce
       qu'ils font d'eux-mêmes dès qu'on forme une pince. */
    pointingFoldStartPalms:1.45, // bout le plus loin sous lequel les trois doigts sont « courbés »
    pointingFoldEndPalms:1.6,    // bout le plus loin au-delà duquel la main est plate : ni visée ni réveil
    /* **La visée commence avant le C** (correctif de l'Humain, 89388a0 ;
       décision 46). « Il devrait juste suivre quand je commence à faire le
       geste, quand je rapproche mon pouce et mon index » : la posture de visée
       n'a **aucune borne basse** d'écart (du rapprochement au contact, c'est
       la même visée) et une borne haute plus large que celle du C —
       `aimGapMax`, zéro du score, la plage s'adoucissant sur `wakeSoft`
       comme celles du C (pleine jusqu'à 0,96 paume, 0,5 à 1,08). Ce n'est pas
       l'écart qui écarte la main ouverte (0,39 à 1,03 paume sur les vraies
       mains), c'est le repli ci-dessus. Invariant : jamais sous `wakeGapMax` — une visée
       plus étroite que le C cacherait l'anneau au moment même où il compte.
       Nom et valeur gardés du correctif ; comme `wakeGapMax`, c'est une borne
       de géométrie de posture, pas une clé d'essai (décision 39). Le reste de
       son portillon (`aimScore`, `createAimGate`, `aimGraceMs`) s'est fondu
       dans `pointingPostureScore` et `createPointingIntent`. */
    aimGapMax:1.2,          // écart pouce-index au-delà duquel la visée n'a pas commencé
    /* ---- Slice 04 : intention de pincement (architecture §5, décisions 20-22).
       Les deux canaux partagent `pressRatio`/`releaseRatio` : tous deux se
       mesurent en paumes, du pouce à un bout de doigt, donc un seuil propre au
       majeur serait un nombre de plus sans question de plus. Ce qui les sépare
       n'est pas un seuil, c'est une **marge**. */
    /* Écart entre les deux canaux qui donne la pleine confiance. Il valait
       0,18 tant qu'il devait, **seul**, écarter la fermeture de main entière :
       à ce prix il écartait le poing de 0,02 paume et bloquait un pincement
       primaire dès que le majeur suivait l'index à moins de 8°. Une seule
       marge ne pouvait pas tenir les deux — la fermeture est maintenant lue
       sur l'extension des doigts (`handClosure`), et cette marge-ci ne répond
       plus qu'à sa vraie question : **de quel doigt s'agit-il**. Libérée, elle
       descend à 0,12, soit 0,06 paume d'écart exigé (~5 mm sur une paume de
       90 mm) — au-dessus du tremblement d'un bout de doigt, en dessous de
       l'écart qu'un pincement délibéré produit. */
    pinchMarginRatio:.12,    // écart minimal entre les deux canaux pour être sûr duquel il s'agit
    pinchConfidenceMin:.5,   // confiance de canal exigée pour descendre en contact
    /* **Un index qui pince n'est pas un index de poing** (28/09/2026). La
       visée demande les trois derniers doigts repliés, et en pinçant l'index
       se plie : les quatre doigts passaient alors sous `fingerCurledPalms`, la
       fermeture de main valait 1, et le garde-fou du poing annulait le clic
       de la posture même qui affiche le pointeur. Ce qui sépare les deux se
       mesure sur les vraies photographies (`barehands_real_hands.v1.json`) :
       bout de l'index à sa propre jointure, 0,13..0,25 paume dans un poing
       (le doigt est enroulé), 0,62..0,95 dans un pincement ou un C. */
    fistIndexCurledPalms:.3, // bout-jointure de l'index en dessous duquel il est enroulé en poing
    fistIndexOpenPalms:.45,  // au-dessus, l'index est déroulé : ce n'est pas un poing
    /* ---- Slice 04 : clic contre glissement (décision 22). Lus sur la vitesse
       et l'immobilité **publiées par la Slice 03**, jamais sur une dérivée
       recalculée ici : la dérivée interne du filtre lit 40 px/s sur une main
       immobile, et aucun clic ne se distinguerait d'un glissement. */
    clickMaxMs:400,          // au-delà, un contact n'est plus un clic
    clickSlopPx:12,          // déplacement toléré dans un clic
    dragSlopPx:26,           // au-delà, le contact **est** un glissement, décidé en cours de route
    clickStillnessMin:.5,    // immobilité exigée au relâchement pour conclure à un clic
    /* ---- Slice 04 : postures (architecture §4). La portée d'un doigt depuis
       le poignet, rapportée à la paume : même mesure que le C, mêmes unités,
       même invariance à la distance à la caméra. Entre les deux bornes, le
       score est une rampe — un doigt à moitié plié ne bascule pas. */
    fingerCurledPalms:1.15,  // portée en dessous de laquelle un doigt est replié
    fingerExtendedPalms:1.6, // portée au-dessus de laquelle il est tendu
    postureScore:.7,         // score minimal pour qu'une posture compte
    postureHoldMs:250,       // durée tenue avant qu'une posture s'annonce
    /* ---- Slice 04 : gestes discrets. */
    doubleCloseMs:600,       // écart maximal entre deux fermetures d'un double
    clapPalms:1.4,           // distance des deux centres de paume, en paumes
    clapSpeedPalms:2.5,      // vitesse de rapprochement exigée (paumes/s) : deux mains posées côte à côte ne claquent pas
    gestureCooldownMs:500,   // anti-rebond des gestes discrets (clap, double fermeture)
    /* ---- Slice 05 : cible sémantique et aperçu (architecture §6, décisions
       3, 8, 9, 16, 23, 24). Tout est en **pixels de la fenêtre**, comme
       `boundsPx`/`distancePx` du contrat : ce sont des tailles à l'écran, pas
       des rapports à la paume. Une zone de manipulation se vise avec l'œil,
       pas avec la main. */
    targetZonePx:14,        // bande d'un bord : il faut y **entrer** pour prendre la zone
    targetZoneHoldPx:20,    // bande qui la **garde** : hystérésis, même idiome que pressRatio/releaseRatio
    targetZoneMaxRatio:.3,  // la bande ne prend jamais plus que cette fraction du petit côté
    targetAssistPx:24,      // portée d'assistance hors du cadre (une petite erreur de visée vise quand même)
    /* ---- Slice 05 adaptative (décision 49) : présélection bornée. */
    targetSwitchPx:8,       // hystérésis de sélection : entre deux cibles, la tenue ne cède qu'à une voisine plus proche d'autant
    targetAmbiguityMax:.8,  // borne d'ambiguïté : une prise HORS cadre exige d1/d2 ≤ ceci (d2 = voisine la plus proche)
    targetHoldRatio:.5,     // la tenue cède quand la voisine est plus proche que ceci × d(tenue) (≤ targetAmbiguityMax)
  });
  const clamp=(v,min,max)=>Math.max(min,Math.min(max,v));

  const positive=(value,fallback)=>{const n=Number(value);return Number.isFinite(n)&&n>0?n:fallback};
  const atLeast=(value,min,fallback)=>{const n=Number(value);return Number.isFinite(n)&&n>=min?n:fallback};

  function options(overrides){
    /* `smoothing` a disparu à la Slice 03. L'accepter en silence rendrait un
       réglage sans effet indiscernable d'un réglage appliqué — précisément le
       défaut que la reprise de la Slice 01 a chassé partout ailleurs. Un
       appelant qui le passe encore l'apprend à la construction, pas trois
       Slices plus loin devant un jeton qui tremble. */
    if(overrides&&overrides.smoothing!==undefined)
      throw new RangeError('`smoothing` n’existe plus : le filtre est adaptatif (minCutoffHz, betaCutoff)');
    /* Même refus, même raison, et une de plus : ce réglage-là était un
       **défaut**, pas seulement un poids mal choisi. Une prime soustraite au
       coût d'appariement peut renverser la géométrie, et le faisait sous 0,35
       paume de séparation. La latéralité est maintenant une clé secondaire de
       `assign`, lue à distance égale : il n'y a plus de nombre à régler, et
       l'accepter en silence laisserait croire qu'on en règle encore un. */
    if(overrides&&overrides.handednessBonusPalms!==undefined)
      throw new RangeError('`handednessBonusPalms` n’existe plus : la latéralité départage à distance égale, elle ne se soustrait plus au coût');
    const o={...DEFAULTS,...(overrides||{})};
    if(!(o.pressRatio>0&&o.pressRatio<o.releaseRatio))throw new RangeError('pressRatio doit être positif et inférieur à releaseRatio');
    if(!(o.wakeGapMin>0&&o.wakeGapMin<o.wakeGapMax))throw new RangeError('wakeGapMin doit être positif et inférieur à wakeGapMax');
    if(!(o.stillSpeedPx>=0&&o.stillSpeedPx<o.moveSpeedPx))throw new RangeError('stillSpeedPx doit rester sous moveSpeedPx');
    /* Troisième invariant de paire, et le seul dont la violation ne se voit
       nulle part : le guetteur de veille n'appelle `createWakeDetector` qu'une
       fois par `wakeIntervalMs`, donc le `dt` que voit le détecteur **est**
       cette cadence. Si elle dépasse `wakeGraceMs`, chaque mesure arrive après
       un trou plus long que la grâce, le maintien repart de zéro à chaque
       échantillon et la posture en C ne peut plus aboutir — mesuré : 0 ms de
       maintien crédité sur dix secondes de C parfait. Aucune erreur, aucune
       trace, aucun test rouge : tous les tests de réveil passent
       `wakeIntervalMs` en surcharge explicite. Le piège se referme le jour où
       quelqu'un abaisse la cadence pour le processeur (200 → 500) ou où la
       Slice 08 descend `wakeGraceMs`. Il se refuse donc à la construction.
       `interval === grace` reste permis : un trou **égal** à la grâce n'est pas
       au-delà, et c'est le cas limite du réglage d'usine. */
    o.wakeIntervalMs=Math.max(0,Number(o.wakeIntervalMs)||0);
    o.wakeGraceMs=Math.max(0,Number(o.wakeGraceMs)||0);
    if(o.wakeIntervalMs>o.wakeGraceMs)
      throw new RangeError('wakeIntervalMs ne peut pas dépasser wakeGraceMs : le guetteur échantillonne à cette cadence, et un trou plus long que la grâce annule le maintien à chaque image — le réveil deviendrait impossible sans rien dire');
    o.margin=clamp(Number(o.margin)||0,0,.45);
    o.pressFrames=Math.max(1,Math.round(o.pressFrames));
    o.releaseFrames=Math.max(1,Math.round(atLeast(o.releaseFrames,1,DEFAULTS.releaseFrames)));
    if(!(Number(o.releaseDeltaRatio)>0))throw new RangeError('releaseDeltaRatio doit être strictement positif : à zéro, le moindre tremblement d’un doigt pincé relâcherait le contact');
    o.releaseMs=atLeast(o.releaseMs,0,DEFAULTS.releaseMs);
    o.releaseDoubtMaxMs=atLeast(o.releaseDoubtMaxMs,0,DEFAULTS.releaseDoubtMaxMs);
    o.worldVetoRatio=atLeast(o.worldVetoRatio,0,DEFAULTS.worldVetoRatio);
    /* Une coupure nulle ou négative fige le filtre sur son premier point : le
       jeton ne bougerait plus, sans que rien ne le dise. */
    o.minCutoffHz=positive(o.minCutoffHz,DEFAULTS.minCutoffHz);
    o.dCutoffHz=positive(o.dCutoffHz,DEFAULTS.dCutoffHz);
    o.betaCutoff=atLeast(o.betaCutoff,0,DEFAULTS.betaCutoff);
    o.filterResetMs=atLeast(o.filterResetMs,0,DEFAULTS.filterResetMs);
    o.matchRadiusPalms=positive(o.matchRadiusPalms,DEFAULTS.matchRadiusPalms);
    o.predictMs=atLeast(o.predictMs,0,DEFAULTS.predictMs);
    o.trackVelocityBlend=clamp(atLeast(o.trackVelocityBlend,0,DEFAULTS.trackVelocityBlend),.01,1);
    o.qualityFloor=clamp(atLeast(o.qualityFloor,0,DEFAULTS.qualityFloor),0,1);
    o.qualityEdge=positive(o.qualityEdge,DEFAULTS.qualityEdge);
    o.qualityPalmMin=positive(o.qualityPalmMin,DEFAULTS.qualityPalmMin);
    o.qualityComplete=clamp(atLeast(o.qualityComplete,0,DEFAULTS.qualityComplete),0,1);
    o.qualityWarmupFrames=Math.max(1,Math.round(atLeast(o.qualityWarmupFrames,1,DEFAULTS.qualityWarmupFrames)));
    o.wakeHoldMs=Math.max(0,Number(o.wakeHoldMs)||0);
    o.sleepTimeoutMs=Math.max(0,Number(o.sleepTimeoutMs)||0);
    /* Septième invariant de paire, et le premier que les **réglages** rendent
       atteignable : la Slice 07 laisse l'utilisateur écrire `sleepTimeoutMs`.
       Sous `wakeHoldMs`, la seconde de posture en C coûte plus cher que tout
       le temps qu'elle achète : on réveille, et le minuteur d'inactivité a
       déjà expiré à l'image suivante. La session **cycle** — réveil, veille,
       réveil — en détruisant à chaque tour les identités de piste et les
       fentes de pointeur, exactement la panne que la reprise de la Slice 03 a
       mesurée par un autre chemin. Rien ne lève, rien ne tombe : le réveil a
       simplement l'air de ne pas tenir. L'égalité se refuse aussi, parce qu'un
       réveil qui dure exactement le temps de sa propre posture n'en est pas un.
       La borne basse du contrat (5 000 ms) est cinq fois au-dessus de
       `wakeHoldMs` : un réglage venu de l'écran ne peut pas l'atteindre, et
       c'est bien pour ça qu'il faut le refuser ici plutôt que d'y compter. */
    if(!(o.sleepTimeoutMs>o.wakeHoldMs))
      throw new RangeError('sleepTimeoutMs doit rester au-dessus de wakeHoldMs : sous cette durée, la veille reprend la main avant que la posture de réveil ait servi à quoi que ce soit, et la session cycle sans rien dire');
    /* La posture de réveil apprise (30/09/2026) : absente, le C d'usine. */
    o.wakeTemplate=normalizeWakeTemplate(o.wakeTemplate);
    o.wakeSoft=clamp(Number(o.wakeSoft)||0,0,.5);
    o.wakeScore=clamp(Number(o.wakeScore)||0,0,1);
    /* Intention de pointer (Slice 03 adaptative). Même famille de refus que
       les zones de cible : un seuil de maintien **au-dessus** du seuil
       d'entrée ferait perdre l'intention plus tôt qu'elle ne se prend — le
       curseur clignoterait précisément là où l'hystérésis existe pour qu'il
       tienne. L'égalité reste permise : elle vaut « pas d'hystérésis ». */
    o.pointingEnterScore=clamp(atLeast(o.pointingEnterScore,0,DEFAULTS.pointingEnterScore),0,1);
    o.pointingExitScore=clamp(atLeast(o.pointingExitScore,0,DEFAULTS.pointingExitScore),0,1);
    if(o.pointingExitScore>o.pointingEnterScore)
      throw new RangeError('pointingExitScore ne peut pas dépasser pointingEnterScore : une intention se perdrait plus tôt qu’elle ne se prend, et le curseur clignoterait au lieu de tenir');
    o.pointingEnterMs=atLeast(o.pointingEnterMs,0,DEFAULTS.pointingEnterMs);
    o.pointingExitMs=atLeast(o.pointingExitMs,0,DEFAULTS.pointingExitMs);
    o.pointingMotionFloor=clamp(atLeast(o.pointingMotionFloor,0,DEFAULTS.pointingMotionFloor),0,1);
    /* Le plafond de repli : une rampe, donc deux bornes dans l'ordre. Égales
       ou inversées, une main se lirait courbée et plate à la fois. */
    o.pointingFoldStartPalms=positive(o.pointingFoldStartPalms,DEFAULTS.pointingFoldStartPalms);
    o.pointingFoldEndPalms=positive(o.pointingFoldEndPalms,DEFAULTS.pointingFoldEndPalms);
    if(!(o.pointingFoldStartPalms<o.pointingFoldEndPalms))
      throw new RangeError('pointingFoldStartPalms doit rester sous pointingFoldEndPalms : la rampe qui sépare une main courbée d’une main plate a besoin de deux bornes dans l’ordre');
    /* La visée s'ouvre **avant** le C, jamais après (correctif de l'Humain,
       89388a0) : l'anneau de réveil ne se peint que sur une intention, donc
       une borne de visée sous la bande du C rendrait le réveil invisible — et,
       comme il resterait détectable, incompréhensible. */
    o.aimGapMax=positive(o.aimGapMax,DEFAULTS.aimGapMax);
    if(!(o.aimGapMax>=o.wakeGapMax))
      throw new RangeError('aimGapMax doit rester au-dessus de wakeGapMax : le pointeur ne se montre que pendant la visée, donc une visée plus étroite que la posture de réveil cacherait le C au moment même où il compte');
    /* Quatrième invariant de paire : un doigt ne peut pas être « replié » plus
       loin qu'il n'est « tendu ». Inversés, la rampe d'extension se lirait à
       l'envers — un poing passerait pour une main ouverte, sans rien casser
       visiblement. Même forme, même refus que les trois autres. */
    if(!(o.fingerCurledPalms>0&&o.fingerCurledPalms<o.fingerExtendedPalms))
      throw new RangeError('fingerCurledPalms doit être positif et inférieur à fingerExtendedPalms');
    o.pinchMarginRatio=positive(o.pinchMarginRatio,DEFAULTS.pinchMarginRatio);
    o.pinchConfidenceMin=clamp(atLeast(o.pinchConfidenceMin,0,DEFAULTS.pinchConfidenceMin),0,1);
    o.clickMaxMs=Math.max(0,Number(o.clickMaxMs)||0);
    o.clickSlopPx=Math.max(0,Number(o.clickSlopPx)||0);
    o.dragSlopPx=Math.max(0,Number(o.dragSlopPx)||0);
    /* Cinquième invariant de paire, et la **troisième** fois que cette classe
       de défaut se présente sur cette tâche (après `smoothing` et
       `wakeIntervalMs`/`wakeGraceMs`) : le glissement se tranche en cours de
       route à `dragSlopPx`, le clic ne se juge qu'au relâchement. Un
       `clickSlopPx` au-dessus de `dragSlopPx` est donc **silencieusement
       tronqué** — le contact est déjà DRAG quand le test du clic s'exécute, et
       toute la tolérance au-delà de `dragSlopPx` est du réglage sans effet.
       `createPinchIntentEngine({clickSlopPx:100})` était accepté et ne
       changeait rien. Le contrat l'écrivait déjà (`clickSlopPx < dragSlopPx`) ;
       il se refuse désormais là où il se lit. L'égalité reste permise : elle
       tronque zéro. */
    if(o.clickSlopPx>o.dragSlopPx)
      throw new RangeError('clickSlopPx ne peut pas dépasser dragSlopPx : le glissement se tranche en chemin, donc toute tolérance de clic au-delà est tronquée sans rien dire');
    o.clickStillnessMin=clamp(atLeast(o.clickStillnessMin,0,DEFAULTS.clickStillnessMin),0,1);
    o.postureScore=clamp(atLeast(o.postureScore,0,DEFAULTS.postureScore),0,1);
    o.postureHoldMs=Math.max(0,Number(o.postureHoldMs)||0);
    o.doubleCloseMs=Math.max(0,Number(o.doubleCloseMs)||0);
    o.clapPalms=positive(o.clapPalms,DEFAULTS.clapPalms);
    o.clapSpeedPalms=atLeast(o.clapSpeedPalms,0,DEFAULTS.clapSpeedPalms);
    o.gestureCooldownMs=Math.max(0,Number(o.gestureCooldownMs)||0);
    o.targetZonePx=Math.max(0,Number(o.targetZonePx)||0);
    o.targetZoneHoldPx=Math.max(0,Number(o.targetZoneHoldPx)||0);
    o.targetAssistPx=Math.max(0,Number(o.targetAssistPx)||0);
    o.targetSwitchPx=Math.max(0,atLeast(o.targetSwitchPx,0,DEFAULTS.targetSwitchPx));
    /* La borne d'ambiguïté vit dans [0,5 ; 1] : sous 0,5, la fenêtre où l'on
       cherche la voisine (`reach / borne`) dépasserait deux fois la portée et
       la collecte paierait pour des objets qui ne comptent pas ; à 1, la
       borne est coupée (seule l'égalité parfaite refuse). */
    o.targetAmbiguityMax=clamp(atLeast(o.targetAmbiguityMax,0,DEFAULTS.targetAmbiguityMax),.5,1);
    /* Seuils séparés de prise et de lâcher (reprise QA, round 3) : on prend
       une cible hors cadre à `d1/d2 ≤ targetAmbiguityMax`, on ne la lâche
       qu'à `d(voisine) < targetHoldRatio × d(tenue)`. Égaux, prise et lâcher
       tombaient au même rapport et le milieu de deux voisines clignotait sous
       ±2 px de tremblement. Au-dessus de la borne de prise, la bande
       s'inverserait : on lâcherait avant de pouvoir reprendre. */
    o.targetHoldRatio=clamp(atLeast(o.targetHoldRatio,0,DEFAULTS.targetHoldRatio),0,1);
    if(o.targetHoldRatio>o.targetAmbiguityMax)
      throw new RangeError('targetHoldRatio ne peut pas dépasser targetAmbiguityMax : la tenue lâcherait avant que la voisine soit une prise franche, et le milieu de deux étoiles clignoterait');
    /* Sixième invariant de paire, et la **quatrième** fois que cette classe de
       défaut se présente sur cette tâche (après `smoothing`,
       `wakeIntervalMs`/`wakeGraceMs` et `clickSlopPx`/`dragSlopPx`) : la bande
       d'entrée et la bande de maintien sont l'hystérésis d'une zone, exactement
       comme `pressRatio`/`releaseRatio` le sont d'un contact. Inversées, la
       zone se perd **plus tôt** qu'elle ne se prend : le bord se prend à
       `targetZonePx`, se rend dès `targetZoneHoldPx`, et l'aperçu clignote
       précisément là où l'hystérésis existe pour qu'il ne clignote pas. Rien ne
       lève, rien ne tombe, et le symptôme se lit comme un tremblement de main.
       L'égalité reste permise : elle vaut « pas d'hystérésis », pas une
       inversion. */
    if(o.targetZoneHoldPx<o.targetZonePx)
      throw new RangeError('targetZoneHoldPx ne peut pas être sous targetZonePx : la bande qui garde une zone doit être au moins celle qui la prend, sinon l’aperçu clignote au lieu de tenir');
    /* Et un invariant à un seul nombre, qui efface une décision entière s'il
       passe : les deux bandes opposées d'un axe se rejoignent à la moitié du
       côté. À 0,5 il n'existe plus un seul point de **corps** dans un objet
       étroit — la décision 8 (BODY est de l'interaction de contenu) devient
       inatteignable sur les capsules, qui sont les objets les plus courants, et
       rien ne le dit. */
    o.targetZoneMaxRatio=Number(o.targetZoneMaxRatio);
    if(!(o.targetZoneMaxRatio>0&&o.targetZoneMaxRatio<.5))
      throw new RangeError('targetZoneMaxRatio doit rester entre 0 et 0,5 exclus : à la moitié du côté, les deux bandes opposées se rejoignent et le corps de l’objet disparaît');
    return o;
  }

  function distance(a,b,aspect){
    return Math.hypot((a.x-b.x)*aspect,a.y-b.y);
  }

  /* Ce que « main exploitable » veut dire, **une fois** pour tout le fichier.
     Il y en avait deux lectures : les jetons exigeaient `length > INDEX_TIP`,
     le guetteur et le minuteur de veille `length > MIDDLE_MCP`, et aucune des
     deux ne regardait les entrées. Un seul point absent faisait lever
     `cPoseScore` sur `landmarks[4].x`, ce que la boucle d'images convertit en
     `tracking_failed` : session terminée, caméra rendue, toast de 9 s — pour
     une image. Une image malformée se saute ; elle n'arrête rien.
     Seuls les quatre points réellement lus sont exigés : exiger les 21 aurait
     refusé une main partielle que le traqueur sait pourtant mesurer. */
  const USED_LANDMARKS=Object.freeze([LM.WRIST,LM.THUMB_TIP,LM.INDEX_TIP,LM.MIDDLE_MCP]);
  /* Points du pincement secondaire (décision 21) et des postures (Slice 04).
     Chaque moteur déclare **ce qu'il lit**, et le prédicat reste unique : la
     Slice 04 avait le choix entre élargir `USED_LANDMARKS` aux 21 points — ce
     qui aurait refusé une main partielle que le réveil sait pourtant mesurer,
     une régression silencieuse sur le chemin de la Slice 02 — et paramétrer la
     seule définition. C'est la seconde : une définition, plusieurs besoins. */
  const SECONDARY_LANDMARKS=Object.freeze([LM.WRIST,LM.THUMB_TIP,LM.MIDDLE_TIP,LM.MIDDLE_MCP]);
  const POSTURE_LANDMARKS=Object.freeze([LM.WRIST,LM.THUMB_TIP,LM.INDEX_TIP,LM.MIDDLE_MCP,
    LM.MIDDLE_TIP,LM.RING_TIP,LM.PINKY_TIP]);
  const usablePoint=point=>!!point&&Number.isFinite(Number(point.x))&&Number.isFinite(Number(point.y));
  const usableLandmarks=(landmarks,needed)=>{
    /* Ce prédicat doit rester **total** : c'est lui qui rend une image
       sautable, et une exception levée ici redeviendrait `tracking_failed`.
       Il ne refuse donc pas un second argument qui n'est pas une liste de
       points — un `usableLandmarks` passé à `.map` en reçoit l'indice — il
       retombe sur l'ensemble par défaut. */
    const points=Array.isArray(needed)&&needed.length?needed:USED_LANDMARKS;
    return Array.isArray(landmarks)
      &&landmarks.length>Math.max(...points)&&points.every(at=>usablePoint(landmarks[at]));
  };

  /* Écart pouce-index rapporté à la paume (poignet → base du majeur) : même
     seuil quelle que soit la distance à la caméra. `aspect` = largeur/hauteur
     de l'image, les coordonnées MediaPipe étant normalisées par axe. */
  /* Deux canaux, décidés par le **doigt**, jamais par la durée (décision 22) :
     pouce-index est le primaire (décision 20), pouce-majeur le secondaire
     (décision 21). La mesure est la même des deux côtés — c'est le point lu qui
     change — et les seuils aussi, puisque les deux se rapportent à la paume. */
  const PINCH_CHANNEL=Object.freeze({PRIMARY:'primary',SECONDARY:'secondary'});
  const PINCH_CHANNELS=Object.freeze([PINCH_CHANNEL.PRIMARY,PINCH_CHANNEL.SECONDARY]);
  const PINCH_TIP=Object.freeze({primary:LM.INDEX_TIP,secondary:LM.MIDDLE_TIP});
  const PINCH_POINTS=Object.freeze({primary:USED_LANDMARKS,secondary:SECONDARY_LANDMARKS});

  function pinchRatioFor(landmarks,aspect,channel){
    const tip=PINCH_TIP[channel];
    if(tip===undefined)
      throw new RangeError(`canal de pincement inconnu : ${String(channel)} (${PINCH_CHANNELS.join(', ')})`);
    if(!usableLandmarks(landmarks,PINCH_POINTS[channel]))return null;
    const k=Number(aspect)>0?Number(aspect):1;
    const palm=distance(landmarks[LM.WRIST],landmarks[LM.MIDDLE_MCP],k);
    if(!(palm>1e-6))return null;
    return distance(landmarks[LM.THUMB_TIP],landmarks[tip],k)/palm;
  }
  /* Le pincement primaire garde son nom et sa signature : c'est lui que le
     chemin de compatibilité du clic appelle depuis la Slice 00. */
  const pinchRatio=(landmarks,aspect)=>pinchRatioFor(landmarks,aspect,PINCH_CHANNEL.PRIMARY);

  /* Le même rapport, lu sur les `worldLandmarks` de MediaPipe : 3D, en mètres,
     centrés sur la main. Le rapport image est une **projection** — deux doigts
     écartés en profondeur s'y superposent, et une paume inclinée s'y
     raccourcit — et c'est devant le visage ou le torse que les faux contacts se
     rapportent. Ce rapport n'est encore **lu par aucune décision** : il voyage
     jusqu'à la trace, à côté du rapport image, pour que l'on compare les deux
     sur de vraies séances avant de choisir. `null` si un point manque ou n'a
     pas de profondeur finie : sans `z`, ce ne serait plus la mesure annoncée. */
  const usablePoint3=point=>usablePoint(point)&&Number.isFinite(Number(point.z));
  function worldPinchRatioFor(world,channel){
    const tip=PINCH_TIP[channel];
    if(tip===undefined)
      throw new RangeError(`canal de pincement inconnu : ${String(channel)} (${PINCH_CHANNELS.join(', ')})`);
    const points=PINCH_POINTS[channel];
    if(!Array.isArray(world)||world.length<=Math.max(...points)||!points.every(at=>usablePoint3(world[at])))
      return null;
    const d3=(a,b)=>Math.hypot(a.x-b.x,a.y-b.y,a.z-b.z);
    const palm=d3(world[LM.WRIST],world[LM.MIDDLE_MCP]);
    if(!(palm>1e-6))return null;
    return d3(world[LM.THUMB_TIP],world[tip])/palm;
  }

  /* Point normalisé de la caméra → pixels de la fenêtre (miroir, marge, bornes). */
  function toScreen(point,viewport,overrides){
    const o=options(overrides);
    let x=clamp(Number(point&&point.x)||0,0,1),y=clamp(Number(point&&point.y)||0,0,1);
    if(o.mirror)x=1-x;
    const span=1-2*o.margin;
    return {
      x:clamp((x-o.margin)/span,0,1)*Math.max(0,viewport.width),
      y:clamp((y-o.margin)/span,0,1)*Math.max(0,viewport.height),
    };
  }

  /* ------------------------------------------------------------------
     Filtre adaptatif du pointeur (architecture §3, Slice 03).

     Le lissage d'hier tenait dans un seul coefficient, `smoothing:.45`, le
     même quoi qu'il arrive. Un coefficient unique ne peut pas tenir les deux
     promesses à la fois : assez bas, il calme le tremblement du repos mais
     traîne derrière un geste rapide ; assez haut, il suit le geste mais laisse
     passer le tremblement. Il fallait choisir laquelle des deux sacrifier, et
     0,45 était le milieu qui rate les deux.

     Le filtre One Euro (Casiez, Roussel & Vogel, CHI 2012) fait varier la
     fréquence de coupure **avec la vitesse** : main posée → coupure basse →
     très lissé ; main qui file → coupure haute → presque transparent.
     Réimplémenté ici depuis la formule publiée ; aucune ligne de l'amont
     Barehands (décision 33).

       α(f) = 1 / (1 + (1/(2πf))/dt)                       dt en secondes
       v  = (x − x̂ₙ₋₁)/dt        v̂ = lissage(v, α(dCutoffHz))
       fc = minCutoffHz + betaCutoff·|v̂|
       x̂  = lissage(x, α(fc))

     `minCutoffHz` règle le repos, `betaCutoff` règle le retard. Les deux se
     mesurent, et un test les compare **tous les deux** au lissage fixe d'hier :
     gagner sur l'un en perdant sur l'autre n'est pas un progrès, c'est le
     compromis qu'on vient de refuser.

     Les positions sont en pixels de la fenêtre, les vitesses en pixels par
     seconde — l'unité est dans le nom (leçon de la reprise de la Slice 01). */
  const lowpass=()=>{
    let value=null;
    return {
      filter(x,alpha){value=value===null?x:value+alpha*(x-value);return value},
      value(){return value},
      reset(){value=null},
    };
  };

  function createPointerFilter(overrides){
    const o=options(overrides);
    const x=lowpass(),y=lowpass(),dx=lowpass(),dy=lowpass(),sx=lowpass(),sy=lowpass();
    let last=null,vx=0,vy=0;
    const alpha=(cutoff,seconds)=>{const tau=1/(2*Math.PI*cutoff);return 1/(1+tau/seconds)};
    const reset=()=>{x.reset();y.reset();dx.reset();dy.reset();sx.reset();sy.reset();last=null;vx=0;vy=0};
    const sample=(rawX,rawY)=>({
      x:x.value(),y:y.value(),rawX,rawY,
      vxPxPerSec:vx,vyPxPerSec:vy,speedPxPerSec:Math.hypot(vx,vy),
    });
    return {
      update(point,now){
        const rawX=Number(point&&point.x),rawY=Number(point&&point.y),at=Number(now);
        /* Tous les appelants passent par `usableLandmarks` avant d'arriver
           ici : un point inutilisable à ce stade est un défaut de code, pas
           une image bancale. Le taire ferait geler le jeton sur sa dernière
           position — un curseur immobile que l'utilisateur lit comme un
           plantage, sans rien à l'écran ni dans la console. La boucle d'images
           le convertit en `tracking_failed`, qui se voit et se journalise. */
        if(!Number.isFinite(rawX)||!Number.isFinite(rawY)||!Number.isFinite(at))
          throw Object.assign(new Error('filtre du pointeur : point ou horodatage inutilisable'),
            {code:'tracking_failed'});
        /* Leçon de la reprise de la Slice 02, reprise telle quelle : un trou
           est du temps **non observé**, et une vitesse calculée dessus est une
           invention — la main a pu aller n'importe où entre les deux. Au-delà
           de `filterResetMs` (onglet en arrière-plan, caméra figée, main
           revenue après une absence), le filtre repart du point présent au
           lieu de créditer l'intervalle. */
        if(last!==null&&at-last>o.filterResetMs)reset();
        const dt=last===null?0:at-last;
        last=at;
        if(!(dt>0)){
          /* Deux mesures au même instant, ou une horloge qui recule : aucune
             durée, donc aucune vitesse. On initialise plutôt que de diviser
             par zéro et de publier une vitesse infinie. */
          if(x.value()===null){x.filter(rawX,1);y.filter(rawY,1)}
          return sample(rawX,rawY);
        }
        const seconds=dt/1000;
        const smoothing=alpha(o.dCutoffHz,seconds);
        /* Dérivée **interne** du filtre, mesurée contre la sortie précédente
           comme l'exige la formule publiée. C'est un signal de commande, pas
           une mesure : sur une rampe, la sortie traîne d'un retard constant,
           et cette dérivée lit donc la vitesse *plus* ce retard divisé par dt
           — 1400 px/s pour une main à 900, et jusqu'à 40 px/s sur une main
           parfaitement immobile qui tremble de trois pixels. Publiée telle
           quelle elle aurait dit « la main bouge » au repos, et l'immobilité
           des Slices 04-06 n'aurait jamais valu 1. Elle sert à ouvrir la
           coupure, rien d'autre. */
        const rx=dx.filter((rawX-x.value())/seconds,smoothing);
        const ry=dy.filter((rawY-y.value())/seconds,smoothing);
        const cutoff=o.minCutoffHz+o.betaCutoff*Math.hypot(rx,ry);
        const a=alpha(cutoff,seconds);
        const fromX=x.value(),fromY=y.value();
        x.filter(rawX,a);y.filter(rawY,a);
        /* La vitesse **publiée** est celle du point filtré, lissée au même
           `dCutoffHz` : sans biais en régime établi (899 px/s mesurés pour 900
           réels) et déjà débarrassée du tremblement, puisqu'elle dérive d'un
           signal qui l'est. C'est la vitesse du curseur que l'interaction
           déplace — la seule dont une intention de clic ou de glissement peut
           répondre. */
        vx=sx.filter((x.value()-fromX)/seconds,smoothing);
        vy=sy.filter((y.value()-fromY)/seconds,smoothing);
        return sample(rawX,rawY);
      },
      reset,
      /* Réglage **à chaud** (essai de la Slice 04 adaptative, `minCutoffHz`,
         `betaCutoff`) : les coupures sont relues à chaque image, donc les
         remplacer en place ne perd ni la position ni la vitesse. */
      configure(next){Object.assign(o,options(next))},
      options:()=>o,
    };
  }

  /* Immobilité. `stillness` est une rampe, pas un seuil : entre « posée » et
     « qui file », le doute est un nombre. `stillMs` dit **depuis quand** la
     main est posée — c'est cette durée que les Slices 04 à 06 liront pour
     distinguer un clic d'un début de glissement, parce que l'instantané passe
     sous le seuil une image au milieu d'un geste franc.

     **Les deux se lisent sur une vitesse qui met du temps à admettre un
     arrêt**, et ce délai fait partie du contrat plutôt que de se découvrir à
     l'intégration. La vitesse publiée est lissée à `dCutoffHz` = 1 Hz, soit
     τ ≈ 159 ms. Après une main à 900 px/s stoppée net, mesuré sur des images
     de 16 ms : `stillness` franchit 0,5 à ~250 ms, vaut 1 à ~585 ms, et
     `stillMs` ne commence à courir qu'à ce ~585 ms. Sur une inversion franche
     la vitesse garde le **mauvais signe** ~120 ms. C'est structurel : la même
     coupure basse est ce qui empêche le tremblement du repos de se lire comme
     un mouvement.

     Donc `stillMs` ne reconnaît pas une immobilité plus courte que ~600 ms
     après un geste franc, et une main qui arrive vite et pince aussitôt se lit
     *en mouvement, `stillMs` = 0*. Ce que cela coûte au clic de la Slice 04
     est chiffré dans `docs/barehands-contracts.md` (§ Temps d'établissement de
     la vitesse, et § Clic contre glissement). Un consommateur qui a besoin de
     « la main a-t-elle bougé » plutôt que « à quelle vitesse » doit lire un
     déplacement : la position filtrée, elle, ne traîne que de quelques pixels
     refermés en deux ou trois images. */
  function createStillness(overrides){
    const o=options(overrides);
    let stillMs=0,last=null;
    return {
      update(speed,now){
        const at=Number(now);
        const dt=last===null||!Number.isFinite(at)?0:Math.max(0,at-last);
        if(Number.isFinite(at))last=at;
        const value=Number(speed);
        const moving=!Number.isFinite(value)||value>o.stillSpeedPx;
        // Même borne que partout ailleurs : un intervalle non observé ne se
        // crédite pas — une main « immobile depuis 60 s » à travers un onglet
        // en arrière-plan serait un mensonge que les Slices suivantes liraient.
        if(moving||dt>o.filterResetMs)stillMs=0;else stillMs+=dt;
        return {stillness:Number.isFinite(value)?1-ramp(value,o.stillSpeedPx,o.moveSpeedPx):0,stillMs};
      },
      reset(){stillMs=0;last=null},
      configure(next){Object.assign(o,options(next))},
      options:()=>o,
    };
  }

  /* Hystérésis du contact, **une fois** pour les deux moteurs qui la lisent.

     États : open → pinching (en cours) → pressed. Descendre exige `pressRatio`
     tenu `pressFrames` images d'affilée ; remonter exige de repasser au-dessus
     de `releaseRatio`, strictement plus haut. C'est cet écart entre les deux
     seuils — et lui seul — qui empêche le clignotement d'un doigt posé pile
     sur la limite.

     La Slice 04 ajoute un second canal (pouce-majeur, décision 21) et un flux
     de contact ; recopier ces quinze lignes aurait donné deux hystérésis à
     régler et une seule documentée. Le chemin de compatibilité du clic
     (`createPinchDetector`) et le moteur d'intention (`createPinchChannel`)
     lisent donc la même machine, et `entered` est la seule information dont
     ils font deux choses différentes. */
  function createContactState(o){
    let state='open',frames=0;
    /* Le relâchement en cours de confirmation : `since` la première
       observation ouverte, `count` combien d'affilée. `doubtSince` le début
       d'un doute continu pendant le contact. */
    let release=null,doubtSince=null;
    /* Hystérésis relative (`releaseDeltaRatio`) : `tightest` le rapport le
       plus serré du contact en cours, `widest` le plus ouvert depuis un
       relâchement relatif (`null` : aucune contrainte, la reprise est celle
       des seuils absolus). */
    let tightest=null,widest=null;
    const clear=()=>{frames=0;release=null;doubtSince=null};
    return {
      /* `now` date l'observation (sans lui, seul `releaseFrames` compte) ;
         `doubt` dit que le suivi ne mérite pas qu'on la croie ; `travelling`
         dit que le contact tenu est un glissement **lancé** (voir plus bas). */
      update(ratio,now,doubt,travelling){
        if(ratio===null||ratio===undefined||!isFinite(ratio)){
          state='open';clear();tightest=null;widest=null;
          return {state,progress:0,entered:false};
        }
        const t=Number(now);
        const timed=Number.isFinite(t);
        let entered=false;
        if(state==='pressed'){
          /* Un doute ne compte ni pour ni contre, tant qu'il reste bref. */
          if(doubt){
            if(doubtSince===null&&timed)doubtSince=t;
            const stale=timed&&doubtSince!==null&&t-doubtSince>o.releaseDoubtMaxMs;
            if(!stale)return {state,progress:1,entered:false,releasing:!!release};
          }else doubtSince=null;
          if(release===null)tightest=tightest===null?ratio:Math.min(tightest,ratio);
          /* **Un glissement lancé ne se lâche que doigts ouverts** (29/09/2026,
             calibration « 6A · Déplacer » : « quand je vais trop vite dans le
             déplacement, ça lâche le cadre » — « tant que le clic n'est pas
             relâché, le cadre doit suivre le pointeur »). Une main qui file
             brouille ses bouts de doigts : le rapport remonte de quelques
             centièmes de paume sans que rien ne s'ouvre, et le relâchement
             relatif — mesuré sur une main posée — le lisait comme une
             réouverture, en une seule image avec un profil calibré serré.
             Pendant le vol, seul le seuil absolu (`releaseRatio`, des doigts
             visiblement ouverts) lâche, sous la même confirmation : un
             relâchement franc en plein vol lâche toujours, une image brouillée
             plus. Le relâchement relatif revient dès que la main se pose. Pas
             de réglage de plus : c'est une règle de lecture, pas un seuil. */
          const opensAt=travelling||tightest===null?o.releaseRatio
            :Math.min(o.releaseRatio,tightest+o.releaseDeltaRatio);
          if(ratio>opensAt){
            if(!release)release={since:timed?t:null,count:0};
            release.count+=1;
            const long=!timed||release.since===null||t-release.since>=o.releaseMs;
            if(release.count>=o.releaseFrames&&long){
              state='open';clear();tightest=null;
              widest=ratio<o.releaseRatio?ratio:null;
            }
          }else release=null;
        }else{
          if(widest!==null)widest=ratio>=o.releaseRatio?null:Math.max(widest,ratio);
          const closes=ratio<=o.pressRatio&&(widest===null||ratio<=widest-o.releaseDeltaRatio);
          if(closes){
            /* Hors contact, une image douteuse ne compte pas pour y entrer :
               `pressFrames` veut des images **crues** d'affilée. */
            if(doubt){frames=0;state='pinching'}
            else{
              frames+=1;
              if(frames>=o.pressFrames){state='pressed';clear();entered=true;widest=null;tightest=ratio}
              else state='pinching';
            }
          }else if(ratio<o.releaseRatio){state='pinching';frames=0}
          else{state='open';frames=0}
        }
        const progress=state==='pressed'?1:state==='open'?0:
          clamp((o.releaseRatio-ratio)/(o.releaseRatio-o.pressRatio),0,1);
        return {state,progress,entered,releasing:state==='pressed'&&!!release};
      },
      reset(){state='open';clear();tightest=null;widest=null},
      state(){return state},
    };
  }

  /* Pincement d'une main, chemin de compatibilité du clic (Slice 00 à 03) : le
     clic part une seule fois, au passage en pressed, et `cooldownMs` absorbe
     les rebonds d'un relâchement bref. La Slice 06 lui substituera le flux de
     contact ; d'ici là les deux coexistent sur la même hystérésis. */
  function createPinchDetector(overrides){
    const o=options(overrides);
    const contact=createContactState(o);
    let lastClickAt=-Infinity;
    return {
      update(ratio,now){
        const out=contact.update(ratio,now);
        let click=false;
        if(out.entered&&now-lastClickAt>=o.cooldownMs){click=true;lastClickAt=now}
        return {state:out.state,progress:out.progress,click};
      },
      reset(){contact.reset()},
      state(){return contact.state()},
      /* Réglage à chaud (Slice 04 adaptative) : les seuils composés de la
         main, comme le canal du moteur de pincement. */
      configure(next){Object.assign(o,options(next))},
      options:()=>o,
    };
  }

  /* Rampe linéaire : 0 en `a`, 1 en `b`, bornée. */
  const ramp=(v,a,b)=>a===b?(v>=b?1:0):clamp((v-a)/(b-a),0,1);

  /* Posture de réveil (décision 5) : le « C » du pré-pincement — pouce et
     index écartés sans se toucher, index déplié. Score 0..1, `null` si la main
     n'est pas exploitable. Deux mesures suffisent et se mesurent en paumes,
     donc sans dépendre de la distance à la caméra :

     - l'ouverture du C, entre `wakeGapMin` (au-dessus du relâchement du
       pincement : un pincement en cours ne réveille pas) et `wakeGapMax`
       (au-delà, c'est une main ouverte) ;
     - la portée de l'index depuis le poignet, qui écarte le poing, où l'écart
       pouce-index tomberait par hasard dans la bande.

     Les bords des deux plages retombent à 0 sur `wakeSoft` de leur largeur :
     une posture limite donne un score faible, donc un maintien qui n'aboutit
     pas, plutôt qu'un réveil clignotant. */
  function cPoseScore(landmarks,aspect,overrides){
    const o=options(overrides);
    if(!usableLandmarks(landmarks))return null;
    const k=Number(aspect)>0?Number(aspect):1;
    const palm=distance(landmarks[LM.WRIST],landmarks[LM.MIDDLE_MCP],k);
    if(!(palm>1e-6))return null;
    /* Un pincement **en cours** ne réveille pas. La Slice 02 l'a garanti côté
       index, par construction : `wakeGapMin` (0,46) reste au-dessus de
       `releaseRatio` (0,42), donc un pouce posé sur l'index sort de la bande.
       Le canal secondaire de la décision 21 n'existait pas alors, et il échappe
       à cette garantie : **le pouce posé sur le majeur laisse l'écart
       pouce-index en plein milieu de la bande du C** — mesuré à 0,69 sur un
       pincement secondaire franc, entre 0,499 et 0,811. Un clic droit tenu une
       seconde réveillait donc la veille, et le moteur de gestes lisait « C » sur
       une main qui pince. La géométrie ne peut pas le dire toute seule : elle
       doit lire le second doigt. Absent du traqueur, il n'y a pas de pincement
       secondaire connu, donc rien à écarter — la mesure du C reste celle de la
       Slice 02, sur ses quatre points.

       Cette exclusion était d'abord un `return 0` sec au-dessus de
       `releaseRatio` — la **seule** frontière non adoucie d'un fichier qui
       adoucit toutes les autres, et pour la raison qu'elles le sont : une main
       dont le pouce passe près du majeur sans rien pincer clignotait 1 ↔ 0 sur
       le tremblement du traqueur, n'aboutissait jamais au maintien d'une
       seconde, et ne disait pas pourquoi. Mesuré sur 1 152 poses en C
       géométriquement valides, la falaise en annulait **167** — un C qui
       s'ouvre vers le bas, pouce sous le bout de l'index, majeur à demi replié.
       C'est donc une rampe, sur la bande que l'hystérésis possède déjà : zéro
       sous `pressRatio` — le seuil où le contact **entre** réellement, et le
       plus proche de l'état de contact qu'un score sans mémoire puisse lire —
       et plein au-dessus de `releaseRatio`. 45 de ces 167 poses repassent
       au-dessus du seuil de maintien, les 122 autres gagnent un score gradué
       au lieu d'un zéro, et un vrai pincement secondaire (rapport ≤ 0,28)
       reste exactement à zéro. */
    const secondary=pinchRatioFor(landmarks,k,PINCH_CHANNEL.SECONDARY);
    const apart=secondary===null?1:ramp(secondary,o.pressRatio,o.releaseRatio);
    const gap=distance(landmarks[LM.THUMB_TIP],landmarks[LM.INDEX_TIP],k)/palm;
    const reach=distance(landmarks[LM.WRIST],landmarks[LM.INDEX_TIP],k)/palm;
    const soft=Math.max(1e-6,(o.wakeGapMax-o.wakeGapMin)*o.wakeSoft);
    const open=Math.min(ramp(gap,o.wakeGapMin,o.wakeGapMin+soft),1-ramp(gap,o.wakeGapMax-soft,o.wakeGapMax));
    const extended=ramp(reach,o.wakeIndexMin,o.wakeIndexMin*(1+o.wakeSoft));
    return clamp(Math.min(open,extended,apart),0,1);
  }

  /* Maintien du réveil : la posture doit tenir `wakeHoldMs` d'affilée. Le
     temps vient de l'appelant (horloge injectée : aucun minuteur ici), et seul
     l'intervalle entre deux mesures *consécutivement* tenues est compté — une
     posture qui vient d'apparaître ne crédite pas le temps passé sans elle.
     Une perte plus courte que `wakeGraceMs` est un trou du traqueur et garde
     la progression ; au-delà, tout retombe à zéro, progression comprise, et le
     réveil redevient possible. `wake` ne part qu'une fois par maintien.

     Une perte se dit de deux façons, et la tolérance est la même pour les
     deux : une mesure explicitement non tenue, et **un trou entre deux
     mesures**. Un intervalle pendant lequel `update` n'est pas appelé est du
     temps *non observé* : rien n'y atteste la posture. Le créditer rendait une
     seconde de maintien à partir de deux images — une caméra figée (le
     guetteur sort avant d'appeler ici), un onglet en arrière-plan ou un écran
     rabattu (l'horloge avance, pas la boucle d'images) suffisaient à entrer en
     interaction sur une posture vaguement en C tenue une seule image, et
     l'anneau de progression de la décision 5 sautait de 0 à 100 % sans jamais
     se dessiner. Au-delà de `wakeGraceMs`, le trou se lit donc comme la perte
     qu'il est, et le maintien recommence — observé, cette fois. */
  function createWakeDetector(overrides){
    const o=options(overrides);
    let held=0,last=null,wasHeld=false,lostSince=null,fired=false;
    const report=wake=>({progress:o.wakeHoldMs>0?clamp(held/o.wakeHoldMs,0,1):1,wake,heldMs:held});
    return {
      update(score,now){
        const t=Number(now);
        const at=Number.isFinite(t)?t:0;
        const dt=last===null?0:Math.max(0,at-last);
        last=at;
        /* Trou plus long que la tolérance : tout ce qui précède est hors de
           vue, donc perdu. La mesure présente ouvre un nouveau maintien. */
        if(dt>o.wakeGraceMs){held=0;wasHeld=false;lostSince=null;fired=false}
        const value=Number(score);
        const holding=Number.isFinite(value)&&value>=o.wakeScore;
        if(!holding){
          wasHeld=false;
          if(lostSince===null)lostSince=at;
          if(at-lostSince>o.wakeGraceMs){held=0;fired=false}
          return report(false);
        }
        lostSince=null;
        if(fired)return report(false);
        if(wasHeld)held=Math.min(o.wakeHoldMs,held+dt);
        wasHeld=true;
        if(held>=o.wakeHoldMs){fired=true;return report(true)}
        return report(false);
      },
      reset(){held=0;last=null;wasHeld=false;lostSince=null;fired=false},
      /* Ce que ce guetteur tient **vraiment** (lecture seule) : la relecture
         d'un essai de réveil lit ici, pas dans les options du contrôleur. */
      options:()=>Object.freeze({wakeHoldMs:o.wakeHoldMs,wakeScore:o.wakeScore,wakeGraceMs:o.wakeGraceMs}),
      heldMs(){return held},
    };
  }

  /* ------------------------------------------------------------------
     Intention de pointer (tâche adaptative, Slice 03 ; § 17, décision 46).

     **Suivre une main, vouloir pointer et montrer un curseur sont trois
     états.** Le traqueur suit toutes les mains ; les moteurs de pincement et
     de gestes les lisent toutes ; seul le **dessin** attend une intention.
     « Je bouge la main en parlant » ne doit rien dessiner : c'est le refus de
     l'Humain mot pour mot (grill-session, « Pointing intent and cursor
     visibility »). Le pointeur n'est jamais la source de vérité d'une
     interaction : un clic, une capture et une cible se décident sans lui.

     Les noms des événements sont ceux du contrat (`SESSION_EVENT`), recopiés
     parce que le bloc pur se charge seul sous node ; un test de parité refuse
     la dérive, comme pour `STATE` et `GESTURE`. */
  const POINTING_STATE=Object.freeze({NONE:'none',CANDIDATE:'candidate',POINTING:'pointing'});
  const POINTING_STATES=Object.freeze(Object.values(POINTING_STATE));
  const POINTING_EVENT=Object.freeze({
    START:'pointing_intent_start',END:'pointing_intent_end',
    SHOWN:'pointer_shown',HIDDEN:'pointer_hidden',
  });
  /* La seule « main » du guetteur de veille : il ne suit pas d'identité, il
     lit la première main exploitable de l'image. */
  const WATCH_HAND='watch';
  /* Ce que lit le guetteur de réveil (`createWakeDetector`) : `configure` ne
     le reconstruit que si l'un d'eux change. */
  const WAKE_KEYS=Object.freeze(['wakeHoldMs','wakeGraceMs','wakeScore']);
  /* Ce qui dessine la bande du réveil (`cPoseScore`) et la juge : ce que
     l'étape du C de la calibration relit chez le moteur (`wakeOptions`). */
  const WAKE_BAND_KEYS=Object.freeze(['wakeGapMin','wakeGapMax','wakeIndexMin','wakeSoft','wakeScore','releaseRatio',
    'pointingFoldStartPalms','pointingFoldEndPalms','wakeTemplate']);

  /* **Posture de visée**, 0..1, `null` si la main n'est pas exploitable. Pas
     de nouveau modèle de geste : c'est le C de `cPoseScore` (pré-pincement
     ouvert) **prolongé des deux côtés** — vers le pincement (pouce qui se
     rapproche de l'index sous la bande du C, jusqu'au contact : **aucune
     borne basse**) et vers l'amorce du geste (écart jusqu'à `aimGapMax`,
     au-delà de la bande du C : « quand je commence à rapprocher mon pouce et
     mon index », correctif de l'Humain 89388a0). Index toujours déplié,
     majeur à l'écart. Une main qui se prépare à cliquer passe par là, et le C
     seul la perdait à 0,46 paume, juste avant le contact.

     Ce qui reste à zéro, et c'est l'essentiel : l'écart au-delà de
     `aimGapMax`, le poing et la main à demi repliée (index sous
     `wakeIndexMin`), le pincement secondaire (majeur sur le pouce) — et la
     main ouverte, que seul le repli ci-dessous écarte : sur les vraies mains
     son écart pouce-index (0,39 à 1,03 paume) tombe dans la visée.

     **Et les trois autres doigts courbés** (reprise QA de la Slice 03). Le C
     et le pré-pincement ne lisent que le pouce et l'index : une main plate au
     repos, doigts serrés et pouce le long de l'index, ou une main détendue
     fléchie de 20 à 30°, marquaient 0,57 à 1 — un menton posé sur la main
     montrait un curseur au bout de 150 ms. Le score est plafonné par
     `otherFingersFolded`, le même facteur que le réveil (`wakePostureScore`) :
     le C qui réveille est le C qui vise. Un doigt illisible : pas de visée
     (0), sans rien retirer au suivi ni à un pincement en cours, qui engage de
     toute façon. Un « OK » (pouce sur l'index, trois doigts tendus) ne vise
     donc pas avant le contact : son jeton apparaît à l'approche du pincement
     (`pinching`), qui engage — c'est voulu. */
  /* **Majeur, annulaire et auriculaire courbés**, 0..1 (décision 46, reprise
     QA). Le plus loin des trois bouts, en paumes depuis le poignet, contre la
     rampe `pointingFoldStartPalms` → `pointingFoldEndPalms` : 1 pour un C
     courbé ou des doigts repliés, 0 pour une main plate ou détendue. Un doigt
     illisible ne prouve pas qu'il est courbé : 0. */
  function otherFingersFolded(landmarks,k,palm,o,hold){
    const reach=fingerExtensions(landmarks,k,palm,o).reach;
    const tips=[reach.middle,reach.ring,reach.pinky];
    if(tips.some(value=>value===null))return 0;
    const far=Math.max(...tips);
    return hold?1-ramp(far,o.pointingFoldEndPalms,o.pointingFoldEndPalms+POINTING_HOLD_FOLD_SLACK_PALMS)
      :1-ramp(far,o.pointingFoldStartPalms,o.pointingFoldEndPalms);
  }
  /* **La portée des trois autres doigts**, en paumes : le plus loin des bouts
     du majeur, de l'annulaire et de l'auriculaire, depuis le poignet — ce que
     `otherFingersFolded` compare à sa rampe. Publiée telle quelle pour que
     l'étape du C dise **de combien** le repli manque (« repli des doigts
     1,74 paume, trop élevé »), pas seulement qu'il manque. `null` si un
     doigt ne se lit pas. */
  function otherFingersReach(landmarks,aspect,overrides){
    if(!usableLandmarks(landmarks))return null;
    const o=options(overrides);
    const k=Number(aspect)>0?Number(aspect):1;
    const palm=distance(landmarks[LM.WRIST],landmarks[LM.MIDDLE_MCP],k);
    if(!(palm>1e-6))return null;
    const reach=fingerExtensions(landmarks,k,palm,o).reach;
    const tips=[reach.middle,reach.ring,reach.pinky];
    return tips.some(value=>value===null||value===undefined)?null:Math.max(...tips);
  }
  /* **Garder le viseur n'est pas le faire apparaître** (retour utilisateur du
     28/09 : « le viseur part dès que la main est un tout petit peu
     relâchée »). Le repli strict (1,45 → 1,6 paume) est ce qui empêche une
     paume ouverte de réveiller ou de faire apparaître le viseur ; appliqué
     aussi au **maintien**, il le retirait à la première détente des trois
     derniers doigts (une main détendue, fléchie de 20°, porte ses bouts vers
     1,8 paume). Le maintien lit donc le même repli décalé de cette marge :
     plein jusqu'à `pointingFoldEndPalms`, nul à `+0,2` (1,8 paume : une main
     à plat, celle du mouvement ordinaire, retire toujours le viseur — les
     deux se recouvrent au-delà, le repli seul ne les sépare plus). L'index,
     lui, peut se plier un peu : le maintien demande une portée pleine dès
     `wakeIndexMin` et nulle à `POINTING_HOLD_INDEX_FACTOR` de celle-ci
     (1,35 → 1,08 paume), là où l'entrée la veut pleine à 1,62. Un index
     enroulé de poing reste sous ce plancher. Des constantes, pas des clés
     d'essai : elles suivent les clés qu'elles décalent. */
  const POINTING_HOLD_FOLD_SLACK_PALMS=.2;
  const POINTING_HOLD_INDEX_FACTOR=.8;

  /* **La posture du réveil** : le C de `cPoseScore` — sa bande publiée et
     calibrée, inchangée — **composé** du même repli que la visée. « Le C qui
     réveille est le C qui vise » (décision d'agent 0, reprise QA de la
     Slice 03) : une main plate, pouce le long de l'index, marquait 1 au C et
     réveillait la veille. C'est ce score-là que le guetteur tient et que
     l'anneau montre ; `null` si la main n'est pas exploitable. */
  function wakePostureScore(landmarks,aspect,overrides){
    const o=options(overrides);
    /* **La posture enregistrée de l'utilisateur, quand il y en a une**
       (30/09/2026, retour utilisateur : « c'est à la posture de réveil de se
       conformer à ma main »). L'étape « Posture de réveil » de la calibration
       relève la main qu'il montre ; c'est **elle** qui réveille, plus le C
       d'usine. Les gardes du pincement restent : une main qui pince ne
       réveille jamais, quelle que soit la posture apprise. */
    if(o.wakeTemplate)return wakeTemplateScore(landmarks,aspect,o,1);
    const c=cPoseScore(landmarks,aspect,overrides);
    if(c===null)return null;
    const k=Number(aspect)>0?Number(aspect):1;
    const palm=distance(landmarks[LM.WRIST],landmarks[LM.MIDDLE_MCP],k);
    return clamp(Math.min(c,otherFingersFolded(landmarks,k,palm,o)),0,1);
  }

  /* ------------------------------------------------------------------
     **Posture de réveil apprise** (30/09/2026).

     L'utilisateur, pendant la calibration : « c'est moi qui te montre ce que
     je fais pour réveiller le truc […] c'est ça qu'il faut retrouver ». Sa
     posture naturelle — pouce et index en C, les trois autres doigts à demi
     dépliés (repli mesuré 1,817 paume) — échouait contre le C d'usine, et
     aucun réglage de seuil ne l'atteignait sans ouvrir le réveil aux mains
     ouvertes. Le modèle imposé est donc remplacé, pour lui, par **sa**
     posture relevée.

     Ce qui est relevé n'est **ni une image ni des points de main** (décision
     32) : six distances dérivées, en paumes, donc indépendantes de la
     distance à la caméra — l'écart pouce-index, la portée de chacun des
     quatre doigts depuis le poignet, et l'écart entre le bout de l'index et
     celui du majeur (ce qui sépare un index qui travaille d'une main ouverte,
     doigts serrés). Le gabarit en garde la médiane et **une** tolérance, en
     paumes, mesurée sur la tenue de l'utilisateur et bornée.

     Le score vaut 1 au centre, 0,5 exactement à la tolérance sur le pire des
     six écarts (c'est `wakeScore` d'usine : la tolérance est la bande
     tenue), 0 à une fois et demie. `widen` l'élargit pour le **maintien** du
     viseur, jamais pour le réveil. */
  const WAKE_SIGNATURE_KEYS=Object.freeze(['gap','index','middle','ring','pinky','indexMiddle']);
  const WAKE_TEMPLATE_TOLERANCE=Object.freeze({min:.08,max:.4});
  /* Le maintien du viseur accepte une posture moins fidèle que le réveil
     (même idée que `POINTING_HOLD_FOLD_SLACK_PALMS`). */
  const WAKE_TEMPLATE_HOLD_WIDEN=1.6;

  /* Les six distances d'une main, en paumes ; `null` si un des points qu'elles
     lisent manque. */
  function wakeSignature(landmarks,aspect){
    if(!usableLandmarks(landmarks,POSTURE_LANDMARKS))return null;
    const k=Number(aspect)>0?Number(aspect):1;
    const palm=distance(landmarks[LM.WRIST],landmarks[LM.MIDDLE_MCP],k);
    if(!(palm>1e-6))return null;
    const of=(a,b)=>distance(landmarks[a],landmarks[b],k)/palm;
    return Object.freeze({gap:of(LM.THUMB_TIP,LM.INDEX_TIP),index:of(LM.WRIST,LM.INDEX_TIP),
      middle:of(LM.WRIST,LM.MIDDLE_TIP),ring:of(LM.WRIST,LM.RING_TIP),pinky:of(LM.WRIST,LM.PINKY_TIP),
      indexMiddle:of(LM.INDEX_TIP,LM.MIDDLE_TIP)});
  }

  /* Un gabarit lisible, ou `null` (absent). Un gabarit **présent mais
     illisible** se refuse : l'accepter en silence rendrait le réveil au C
     d'usine sans que rien ne le dise. */
  function normalizeWakeTemplate(raw){
    if(raw===null||raw===undefined)return null;
    if(typeof raw!=='object')throw new RangeError('wakeTemplate doit être un objet de distances en paumes');
    const out={};
    for(const key of WAKE_SIGNATURE_KEYS){
      const n=Number(raw[key]);
      if(!(Number.isFinite(n)&&n>=0&&n<=4))throw new RangeError(`wakeTemplate.${key} doit être une distance en paumes entre 0 et 4`);
      out[key]=n;
    }
    const tol=Number(raw.tolerance);
    if(!(Number.isFinite(tol)&&tol>=WAKE_TEMPLATE_TOLERANCE.min&&tol<=WAKE_TEMPLATE_TOLERANCE.max))
      throw new RangeError(`wakeTemplate.tolerance doit rester entre ${WAKE_TEMPLATE_TOLERANCE.min} et ${WAKE_TEMPLATE_TOLERANCE.max} paume`);
    out.tolerance=tol;
    return Object.freeze(out);
  }

  /* La signature à plat, sous les noms que la couture de mesure publie
     (`sig<Distance>`), `null` partout si la main ne se lit pas. */
  const WAKE_SIGNATURE_FIELDS=Object.freeze(Object.fromEntries(WAKE_SIGNATURE_KEYS
    .map(key=>[key,`sig${key[0].toUpperCase()}${key.slice(1)}`])));
  function wakeSignatureFields(landmarks,aspect){
    const signature=wakeSignature(landmarks,aspect);
    const out={};
    for(const key of WAKE_SIGNATURE_KEYS)out[WAKE_SIGNATURE_FIELDS[key]]=signature?signature[key]:null;
    return out;
  }

  /* Le pire écart d'une signature au gabarit, **en tolérances** (1 = au bord
     de la bande tenue). */
  function wakeTemplateDeviation(signature,template,widen){
    if(!signature||!template)return null;
    const tol=template.tolerance*(Number(widen)>0?Number(widen):1);
    let worst=0;
    for(const key of WAKE_SIGNATURE_KEYS){
      worst=Math.max(worst,Math.abs(signature[key]-template[key])/tol);
    }
    return worst;
  }

  /* Le score de la posture apprise, gardes du pincement comprises :
     l'écart pouce-index sous `releaseRatio` est un pincement primaire en
     cours, le pouce sur le majeur un pincement secondaire — ni l'un ni
     l'autre ne réveille, même si le gabarit s'en approche. */
  function wakeTemplateScore(landmarks,aspect,o,widen){
    const signature=wakeSignature(landmarks,aspect);
    if(signature===null)return usableLandmarks(landmarks)?0:null;
    const k=Number(aspect)>0?Number(aspect):1;
    const match=1-ramp(wakeTemplateDeviation(signature,o.wakeTemplate,widen),.5,1.5);
    const secondary=pinchRatioFor(landmarks,k,PINCH_CHANNEL.SECONDARY);
    const apart=secondary===null?1:ramp(secondary,o.pressRatio,o.releaseRatio);
    const primary=ramp(signature.gap,o.pressRatio,o.releaseRatio);
    return clamp(Math.min(match,apart,primary),0,1);
  }

  /* `hold` : le score de **maintien** d'un viseur déjà affiché (repli
     tolérant, voir `POINTING_HOLD_FOLD_SLACK_PALMS`). */
  function pointingPostureScore(landmarks,aspect,overrides,hold){
    const o=options(overrides);
    if(!usableLandmarks(landmarks))return null;
    const k=Number(aspect)>0?Number(aspect):1;
    const palm=distance(landmarks[LM.WRIST],landmarks[LM.MIDDLE_MCP],k);
    if(!(palm>1e-6))return null;
    const secondary=pinchRatioFor(landmarks,k,PINCH_CHANNEL.SECONDARY);
    const apart=secondary===null?1:ramp(secondary,o.pressRatio,o.releaseRatio);
    const gap=distance(landmarks[LM.THUMB_TIP],landmarks[LM.INDEX_TIP],k)/palm;
    const reach=distance(landmarks[LM.WRIST],landmarks[LM.INDEX_TIP],k)/palm;
    const extended=hold===true?ramp(reach,o.wakeIndexMin*POINTING_HOLD_INDEX_FACTOR,o.wakeIndexMin)
      :ramp(reach,o.wakeIndexMin,o.wakeIndexMin*(1+o.wakeSoft));
    /* Une seule borne d'écart, la haute, adoucie sur `wakeSoft` de sa valeur
       (pleine jusqu'à 0,96 paume, 0,5 à 1,08) : la bande du C y est incluse
       tout entière, le pré-pincement aussi. */
    const aiming=1-ramp(gap,o.aimGapMax*(1-o.wakeSoft),o.aimGapMax);
    const folded=otherFingersFolded(landmarks,k,palm,o,hold===true);
    const factory=clamp(Math.min(aiming,extended,apart,folded),0,1);
    if(!o.wakeTemplate)return factory;
    return Math.max(factory,learnedPointingScore(landmarks,k,o,hold===true));
  }

  /* **Le C qui réveille est le C qui vise**, aussi pour une posture apprise
     (30/09/2026) : sans cela, la main de l'utilisateur réveillerait la veille
     et le viseur ne se montrerait jamais (même repli des trois doigts, même
     index). L'**entrée** exige la posture apprise telle quelle ; le
     **maintien** l'accepte élargie, et laisse le pouce se rapprocher de
     l'index et l'index se plier — c'est le chemin du pincement, qui engage
     de toute façon. Le pincement secondaire reste exclu. */
  function learnedPointingScore(landmarks,k,o,hold){
    if(!hold)return wakeTemplateScore(landmarks,k,o,1)||0;
    const signature=wakeSignature(landmarks,k);
    if(signature===null)return 0;
    const t=o.wakeTemplate;
    const tol=t.tolerance*WAKE_TEMPLATE_HOLD_WIDEN;
    let worst=0;
    for(const key of ['middle','ring','pinky'])worst=Math.max(worst,Math.abs(signature[key]-t[key])/tol);
    /* Un seul côté pour ce que le pincement fait bouger : le pouce se
       rapproche (écart plus petit), l'index se plie (portée plus courte) et
       s'éloigne du majeur. Le côté opposé — pouce qui s'ouvre, index qui se
       déplie et rejoint le majeur — est la main ouverte : il retire le viseur. */
    worst=Math.max(worst,Math.max(0,signature.gap-t.gap)/tol,Math.max(0,signature.index-t.index)/tol,
      Math.max(0,t.indexMiddle-signature.indexMiddle)/tol);
    const secondary=pinchRatioFor(landmarks,k,PINCH_CHANNEL.SECONDARY);
    const apart=secondary===null?1:ramp(secondary,o.pressRatio,o.releaseRatio);
    return clamp(Math.min(1-ramp(worst,.5,1.5),apart),0,1);
  }

  /* **La machine d'intention**, une par main (`handTrackId`), pure : horloge
     injectée, aucune minuterie, aucun DOM.

     `none → candidate → pointing`, et retour :

     - **entrée** : score d'entrée = posture × (plancher + (1 − plancher) ×
       immobilité), nul sur une main dont la qualité est sous le plancher.
       Au-dessus de `pointingEnterScore`, la main est *candidate* ; tenue
       `pointingEnterMs`, elle *pointe*. Une candidate retombe sous
       `pointingExitScore` ;
     - **maintien** : une main qui pointe le reste tant que sa **posture** tient
       `pointingExitScore` — ni la vitesse ni une image douteuse n'y mettent
       fin, parce qu'un curseur qui disparaît pendant qu'on vise vite est pire
       qu'aucun curseur ;
     - **perte** : posture sous `pointingExitScore`, ou main absente, pendant
       `pointingExitMs` d'affilée → `none`. Un trou d'observation plus long que
       `pointingExitMs` se lit comme une perte (même règle que le réveil : le
       temps non observé n'atteste rien) ;
     - **engagement** : une main qui pince (contact `pinching`/`pressed`) ou
       qui tient une capture **pointe**, sur-le-champ, quel que soit son score
       — un contact en cours doit se voir.

     Les durées sont en millisecondes et le premier instant ne crédite rien :
     la machine rend la même suite de transitions de 15 à 120 images/s,
     chacune à deux périodes d'image près au plus. `update` rend l'état de chaque main vue et les **transitions**
     (`pointing_intent_start` / `_end`) de l'image. */
  function createPointingIntent(overrides){
    let o=options(overrides);
    const hands=new Map();
    const view=(id,s)=>Object.freeze({handTrackId:id,state:s.state,score:s.score,
      pointing:s.state===POINTING_STATE.POINTING});
    const end=(id,s,at,events)=>{
      if(s.state===POINTING_STATE.POINTING)
        events.push(Object.freeze({kind:POINTING_EVENT.END,handTrackId:id,t:at,score:s.score}));
      s.state=POINTING_STATE.NONE;s.since=null;s.lowSince=null;
    };
    return {
      /* `{now, hands:[{handTrackId, posture, stillness, quality, engaged}]}`.
         `stillness` absent (la veille ne le mesure pas) vaut « immobile » ;
         `quality` absente vaut « crue » — la règle d'absence du contrat. */
      update(frame){
        const f=frame||{};
        const now=Number(f.now);
        if(!Number.isFinite(now))
          throw Object.assign(new Error('intention de pointer : horodatage inutilisable'),{code:'tracking_failed'});
        const events=[],out=[],seen=new Set();
        for(const hand of Array.isArray(f.hands)?f.hands:[]){
          const raw=hand&&hand.handTrackId;
          if(raw===undefined||raw===null)continue;
          const id=raw;
          const key=String(raw);
          if(seen.has(key))continue;
          seen.add(key);
          let s=hands.get(key);
          if(!s){s={id,state:POINTING_STATE.NONE,since:null,lowSince:null,last:null,score:0};hands.set(key,s)}
          /* Trou plus long que la tolérance : rien ne l'atteste, l'intention
             est perdue et se reprend — observée, cette fois. */
          if(s.last!==null&&now-s.last>o.pointingExitMs)end(id,s,s.last,events);
          s.last=now;
          const posture=Number.isFinite(Number(hand.posture))&&hand.posture!==null?clamp(Number(hand.posture),0,1):0;
          const still=hand.stillness===undefined||hand.stillness===null||!Number.isFinite(Number(hand.stillness))
            ?1:clamp(Number(hand.stillness),0,1);
          const believed=hand.quality===undefined||hand.quality===null||Number(hand.quality)>=o.qualityFloor;
          const score=believed?posture*(o.pointingMotionFloor+(1-o.pointingMotionFloor)*still):0;
          s.score=score;
          if(hand.engaged===true){
            if(s.state!==POINTING_STATE.POINTING)
              events.push(Object.freeze({kind:POINTING_EVENT.START,handTrackId:id,t:now,score}));
            s.state=POINTING_STATE.POINTING;s.since=null;s.lowSince=null;
          }else if(s.state===POINTING_STATE.POINTING){
            /* Le maintien lit la posture de maintien quand l'appelant la
               donne (`hold`), la posture d'entrée sinon. */
            const holding=Number.isFinite(Number(hand.hold))&&hand.hold!==null?clamp(Number(hand.hold),0,1):posture;
            if(holding>=o.pointingExitScore)s.lowSince=null;
            else{
              if(s.lowSince===null)s.lowSince=now;
              if(now-s.lowSince>=o.pointingExitMs)end(id,s,now,events);
            }
          }else{
            /* Le maintien d'entrée est **continu** : une image sous
               `pointingEnterScore` remet le chronomètre à zéro (reprise QA),
               sans faire retomber la candidate tant qu'elle tient
               `pointingExitScore`. */
            if(score>=o.pointingEnterScore){
              if(s.state===POINTING_STATE.NONE)s.state=POINTING_STATE.CANDIDATE;
              if(s.since===null)s.since=now;
              if(now-s.since>=o.pointingEnterMs){
                s.state=POINTING_STATE.POINTING;s.since=null;s.lowSince=null;
                events.push(Object.freeze({kind:POINTING_EVENT.START,handTrackId:id,t:now,score}));
              }
            }else{
              s.since=null;
              if(s.state===POINTING_STATE.CANDIDATE&&score<o.pointingExitScore)s.state=POINTING_STATE.NONE;
            }
          }
          out.push(view(id,s));
        }
        /* Une main qui n'est plus vue garde son intention le temps de la
           tolérance (un trou d'une image ne fait pas clignoter le curseur à
           son retour), puis la perd — et le dit. */
        for(const [key,s] of [...hands]){
          if(seen.has(key))continue;
          if(s.last!==null&&now-s.last<o.pointingExitMs)continue;
          end(s.id,s,now,events);
          hands.delete(key);
        }
        return {hands:out,events};
      },
      /* Tout s'arrête (veille, extinction, reprise) : chaque intention établie
         se termine **et le dit**, pour qu'aucun lecteur ne garde un curseur
         ouvert sur une main que plus personne ne suit. */
      reset(now){
        const events=[];
        const at=Number.isFinite(Number(now))?Number(now):0;
        for(const s of hands.values())end(s.id,s,at,events);
        hands.clear();
        return events;
      },
      /* Les réglages vivants (essai de la Slice 04) : revalidés en bloc, comme
         `configure` du contrôleur. Les états par main sont gardés. */
      configure(next){o=options(next);return o},
      options:()=>o,
      state(id){const s=hands.get(String(id));return s?s.state:POINTING_STATE.NONE},
      snapshot(){return Object.freeze([...hands.values()].map(s=>view(s.id,s)))},
    };
  }

  /* ------------------------------------------------------------------
     Gestes sémantiques (architecture §4, Slice 04).

     Cinq noms, tous du contrat (`JarvisBarehandsContracts.GESTURE`) : le bloc
     pur est chargé seul par les tests node et ne peut pas le lire, donc il les
     recopie et un test de parité refuse la dérive — même dispositif que
     `STATE` / `LIFECYCLE` depuis la Slice 02.

     **La posture en C n'est pas réimplantée.** `cPoseScore` la mesure depuis la
     Slice 02, avec sa bande effective calibrée et son test de balayage ; le
     moteur de gestes l'appelle — composé du repli des trois autres doigts,
     comme la veille (`wakePostureScore`, décision 46 ; fusion du 28/09 : une
     paume ouverte réelle marquait 1 au C seul). Une seconde lecture du C
     aurait été un second jeu de seuils à calibrer, et la Slice 08 n'aurait
     pas su lequel.

     Ce qui distingue les postures les unes des autres, en une phrase chacune :

     - **poing** : les quatre doigts repliés. Le pouce n'y entre pas — dans un
       poing il est tantôt dedans, tantôt dessus.
     - **main ouverte** : les quatre doigts tendus **et** le pouce écarté
       au-delà de la bande du C. La seconde condition n'est pas décorative :
       `wakeGapMax` est, par sa propre définition, « l'écart où le score du C
       tombe à zéro côté main ouverte ». La lire ici fait des deux postures des
       exclusives *par construction*, plutôt que par un réglage qui se
       trouverait bien choisi.
     - **C** : index tendu, pouce écarté sans toucher — donc ni un poing
       (l'index est tendu) ni une main ouverte (l'écart reste sous
       `wakeGapMax`).

     Les trois scores sont des rampes, pas des seuils : un doigt à moitié plié
     donne un score moyen, donc une posture qui n'aboutit pas, plutôt qu'un
     geste qui clignote. `postureHoldMs` finit le travail — une posture doit
     tenir avant de s'annoncer, et le temps non observé ne compte pas
     (leçon de la reprise de la Slice 02, troisième application dans ce
     fichier). */
  const GESTURE=Object.freeze({C_POSE:'c_pose',OPEN_PALM:'open_palm',FIST:'fist',
    DOUBLE_CLOSE:'double_close',CLAP:'clap'});
  const GESTURES=Object.freeze(Object.keys(GESTURE).map(k=>GESTURE[k]));
  const GESTURE_PHASE=Object.freeze({START:'start',HOLD:'hold',END:'end',CANCEL:'cancel'});
  const GESTURE_SCOPE=Object.freeze({GLOBAL:'global',HAND:'hand'});
  /* Postures **tenues** : elles ont une progression, un début et une fin. Les
     deux autres gestes sont ponctuels et ne portent qu'une fin. */
  const POSTURE_GESTURES=Object.freeze([GESTURE.C_POSE,GESTURE.OPEN_PALM,GESTURE.FIST]);

  /* Arbitrage (architecture §4) : « un geste global ne vole pas la main à une
     manipulation capturée, sauf autorisation explicite ». Deux portées, deux
     questions différentes :

     - `global` — le geste agit sur toute l'application. Il se tait dès que
       **n'importe quelle** main tient une capture.
     - `hand` — le geste appartient à la main qui le fait. Il se tait quand
       **cette** main tient une capture, et reste permis pendant que l'autre
       main manipule : la décision 12 veut deux mains indépendantes.

     `duringCapture` est l'« autorisation explicite », et elle n'est pas
     décorative : la main ouverte est la **sortie de secours**. Une
     manipulation qu'on ne peut pas abandonner est un piège, et le geste
     universel pour lâcher doit fonctionner précisément au moment où quelque
     chose est tenu. Les autres se taisent. `captured` vient de l'appelant — la
     Slice 06 possède les captures — et vaut vide tant qu'elle n'existe pas. */
  const GESTURE_RULES=Object.freeze({
    c_pose:Object.freeze({scope:GESTURE_SCOPE.HAND,duringCapture:false}),
    open_palm:Object.freeze({scope:GESTURE_SCOPE.GLOBAL,duringCapture:true}),
    fist:Object.freeze({scope:GESTURE_SCOPE.HAND,duringCapture:false}),
    double_close:Object.freeze({scope:GESTURE_SCOPE.HAND,duringCapture:false}),
    clap:Object.freeze({scope:GESTURE_SCOPE.GLOBAL,duringCapture:false}),
  });
  const gestureScope=gesture=>(GESTURE_RULES[gesture]||{}).scope||null;
  /* Repli pour un geste sans règle. `gestureScope` se gardait déjà ; la
     publication du moteur lisait `GESTURE_RULES[gesture].duringCapture` à nu,
     et une sixième posture ajoutée un jour aurait levé **dans la boucle
     d'images**, c'est-à-dire en `tracking_failed` : caméra rendue, session
     terminée, pour un nom manquant dans une table. Le contrat, lui, refuse un
     geste inconnu (`barehands_gesture_unknown`) — c'est la bonne réponse hors
     de la boucle, où le refus se lit.
     Le repli est le plus **silencieux** possible : portée globale et aucune
     autorisation pendant une capture, donc un geste sans règle ne peut jamais
     voler la main à une manipulation en cours. Le contrat prend le repli
     inverse sur une portée inconnue (`global` y est le plus dangereux) parce
     qu'il décrit un événement déjà émis ; ici on décide d'émettre. */
  const UNRULED_GESTURE=Object.freeze({scope:GESTURE_SCOPE.GLOBAL,duringCapture:false});
  const ruleFor=gesture=>GESTURE_RULES[gesture]||UNRULED_GESTURE;

  const FINGER=Object.freeze({index:LM.INDEX_TIP,middle:LM.MIDDLE_TIP,ring:LM.RING_TIP,pinky:LM.PINKY_TIP});
  const FINGERS=Object.freeze(Object.keys(FINGER));

  /* Centre de la paume : le même repère que l'identité de la Slice 03, pour
     que le claquement se mesure entre deux mains et non entre deux index qui
     voyagent. */
  const palmCenter=landmarks=>({
    x:(landmarks[LM.WRIST].x+landmarks[LM.MIDDLE_MCP].x)/2,
    y:(landmarks[LM.WRIST].y+landmarks[LM.MIDDLE_MCP].y)/2});

  /* Extension des quatre doigts, **une fois** pour les deux questions qui la
     posent : la posture (`handPosture`, qui nomme le geste) et la fermeture de
     main entière (`handClosure`, qui interdit un contact). Recopier la boucle
     aurait donné deux lectures d'« un doigt est-il tendu » à calibrer et une
     seule documentée — même raison que l'extraction de `createContactState`.

     Elle se lit sur les points **présents**, pas sur les sept de
     `POSTURE_LANDMARKS` : `handPosture` exige les sept avant d'appeler, mais
     `handClosure` doit répondre à une main dont l'annulaire manque — ce sont
     les deux derniers doigts que l'occlusion emporte en premier, et refuser de
     conclure là voudrait dire « aucun pincement ne peut commencer pendant que
     l'auriculaire est caché ». `readable` dit sur combien de doigts la réponse
     s'appuie ; `highest` reste le maximum de ceux-là, ce qui est la lecture
     prudente : un seul doigt tendu suffit à dire que la main n'est pas fermée,
     et il est vu ou il ne l'est pas. */
  function fingerExtensions(landmarks,k,palm,o){
    const extension={};
    /* La portée **en paumes**, à côté du score de rampe qu'on en tire. Elle
       était calculée puis jetée, si bien que le seul moyen de la relire était
       de recalculer `distance/palm` ailleurs — et la Slice 08 en a besoin pour
       dire à l'utilisateur *de combien* sa portée d'index manque la bande de
       réveil. Un score de rampe ne le dit pas : à 0 il dit « en dessous »,
       pas « en dessous de combien ». */
    const reach={};
    let lowest=1,highest=0,readable=0;
    for(const finger of FINGERS){
      const at=FINGER[finger];
      if(!usablePoint(landmarks[at])){extension[finger]=null;reach[finger]=null;continue}
      const palms=distance(landmarks[LM.WRIST],landmarks[at],k)/palm;
      const value=ramp(palms,o.fingerCurledPalms,o.fingerExtendedPalms);
      extension[finger]=value;reach[finger]=palms;readable+=1;
      lowest=Math.min(lowest,value);highest=Math.max(highest,value);
    }
    return {extension,reach,lowest,highest,readable};
  }

  /* **Fermeture de main entière**, 0..1, ou `null` si aucun bout de doigt ne
     se lit. C'est le second témoin qu'exigeait la décision 21 : la marge entre
     les deux canaux ne pouvait pas, à elle seule, séparer un poing d'un clic
     droit. Un poing rapproche le pouce de l'index *et* du majeur, mais il fait
     aussi — et c'est **sa** définition, pas une coïncidence de seuils —
     replier les quatre doigts. L'engin de pincement lit donc ici ce que le
     vocabulaire des gestes appelle déjà « poing », avec les mêmes deux
     constantes et aucune de plus.

     Mesuré : 1,000 sur toute la famille des poings (doigts à 0,7 / 0,8 / 0,9
     paume, pouce sur l'index comme pouce replié en travers de la paume),
     0,000 sur tous les pincements francs (primaire, secondaire, index écarté)
     et sur le C. La séparation est pleine échelle ; celle que la marge seule
     offrait valait 0,02 paume. */
  function handClosure(landmarks,aspect,overrides){
    const o=options(overrides);
    if(!Array.isArray(landmarks))return null;
    if(!usablePoint(landmarks[LM.WRIST])||!usablePoint(landmarks[LM.MIDDLE_MCP]))return null;
    const k=Number(aspect)>0?Number(aspect):1;
    const palm=distance(landmarks[LM.WRIST],landmarks[LM.MIDDLE_MCP],k);
    if(!(palm>1e-6))return null;
    const read=fingerExtensions(landmarks,k,palm,o);
    return read.readable?clamp(1-read.highest,0,1):null;
  }

  /* L'index est-il **déroulé**, 0..1, ou `null` si sa jointure ne se lit pas ?
     Second témoin du poing, pour le seul moteur de pincement (voir
     `DEFAULTS.fistIndexCurledPalms`) : `handClosure` lit la portée depuis le
     poignet, qui ne distingue pas un index plié vers le pouce d'un index
     enroulé dans la paume. */
  function indexUnrolled(landmarks,aspect,overrides){
    const o=options(overrides);
    if(!Array.isArray(landmarks))return null;
    for(const at of [LM.WRIST,LM.MIDDLE_MCP,LM.INDEX_MCP,LM.INDEX_TIP])
      if(!usablePoint(landmarks[at]))return null;
    const k=Number(aspect)>0?Number(aspect):1;
    const palm=distance(landmarks[LM.WRIST],landmarks[LM.MIDDLE_MCP],k);
    if(!(palm>1e-6))return null;
    const span=distance(landmarks[LM.INDEX_MCP],landmarks[LM.INDEX_TIP],k)/palm;
    return ramp(span,o.fistIndexCurledPalms,o.fistIndexOpenPalms);
  }

  /* Posture d'une main, ou `null` si l'image ne porte pas les points qu'elle
     lit. `null` veut dire **sautée**, jamais « posture relâchée » : une image
     malformée ne doit pas interrompre un geste en cours (règle de la reprise
     de la Slice 02, appliquée ici à la lettre). */
  function handPosture(landmarks,aspect,overrides){
    const o=options(overrides);
    if(!usableLandmarks(landmarks,POSTURE_LANDMARKS))return null;
    const k=Number(aspect)>0?Number(aspect):1;
    const palm=distance(landmarks[LM.WRIST],landmarks[LM.MIDDLE_MCP],k);
    if(!(palm>1e-6))return null;
    // Les sept points sont là (`POSTURE_LANDMARKS`) : les quatre doigts se
    // lisent tous, `extension` ne porte donc aucun `null` de ce côté-ci.
    const {extension,reach,lowest,highest}=fingerExtensions(landmarks,k,palm,o);
    const gap=distance(landmarks[LM.THUMB_TIP],landmarks[LM.INDEX_TIP],k)/palm;
    /* Même adoucissement que le C, et pour la même raison : une frontière nette
       ferait clignoter la posture d'un pouce posé pile dessus. */
    const soft=Math.max(1e-6,(o.wakeGapMax-o.wakeGapMin)*o.wakeSoft);
    /* **Une main qui pince n'est pas une posture.** Le C était protégé du
       pincement primaire par construction depuis la Slice 02 (`wakeGapMin` au
       dessus de `releaseRatio`) ; ni lui ni la main ouverte ne l'étaient du
       canal secondaire, qui pousse le pouce **de côté** au lieu de le
       rapprocher de l'index : un clic droit tenu marquait 0,56 en main ouverte
       et 1 en C. Les deux canaux répondent donc ici à la même question, une
       fois, plutôt que chaque posture à la sienne. Le poing n'en est pas
       exempté pour rien : il ferme les deux rapports par nature, et c'est
       l'extension des doigts — pas le pouce — qui le nomme. */
    const contact=PINCH_CHANNELS.some(channel=>{
      const ratio=pinchRatioFor(landmarks,k,channel);
      return ratio!==null&&ratio<o.releaseRatio;
    });
    const scores={};
    scores[GESTURE.C_POSE]=wakePostureScore(landmarks,k,overrides)||0;
    scores[GESTURE.OPEN_PALM]=contact?0
      :clamp(Math.min(lowest,ramp(gap,o.wakeGapMax-soft,o.wakeGapMax)),0,1);
    scores[GESTURE.FIST]=clamp(1-highest,0,1);
    return {extension:Object.freeze(extension),
      /* La portée de chaque doigt depuis le poignet, **en paumes** — la même
         grandeur que `wakeIndexMin`, donc celle que la Slice 08 compare à la
         bande de réveil. `extension` en est le score de rampe : à 0 il dit
         « en dessous », jamais « en dessous de combien ». */
      reach:Object.freeze(reach),gapPalms:gap,
      /* Nom trompeur conservé par compatibilité : c'est la paume en
         **coordonnées normalisées de l'image** (poignet → base du majeur), pas
         un rapport à elle-même. C'est elle qui convertit une mesure en paumes
         vers la fraction d'image que le profil persiste. */
      palmPalms:palm,center:palmCenter(landmarks),scores:Object.freeze(scores)};
  }

  /* Moteur de gestes. Une image entre, des événements sortent — aucun DOM,
     aucune horloge, aucune action : les liaisons geste → effet appartiennent
     aux Slices 05 et 06, et c'est ce qui les garde « découplées de la
     reconnaissance » (contrat de la Slice).

     Entrée : `{hands:[{handTrackId, landmarks}], now, aspect, captured}`.
     Sortie : `{events, suppressed, postures}` — `suppressed` existe pour que
     l'arbitrage soit **visible** : un geste qui disparaît sans trace est
     indiscernable d'un geste qui n'a pas été reconnu, et c'est la question
     qu'on se posera le premier jour où l'on croira que le moteur ne marche
     pas. */
  function createGestureEngine(overrides){
    const o=options(overrides);
    const hands=new Map();
    let clapAt=-Infinity,lastSpan=null,lastSpanAt=null;

    const fresh=()=>{
      const postures={};
      /* `started` = la posture a fini son maintien ; `announced` = son `start`
         est **parti**. Les deux ne sont pas le même fait : un `start` étouffé
         par une capture laisse `started` vrai — la reconnaissance continue,
         c'est voulu — mais rien n'a été annoncé, donc rien n'a à être rendu. */
      for(const gesture of POSTURE_GESTURES)
        postures[gesture]={heldMs:0,holding:false,started:false,announced:false};
      return {at:null,postures,closes:[],doubleAt:-Infinity};
    };

    return {
      update(frame){
        const f=frame||{};
        const now=Number(f.now);
        if(!Number.isFinite(now))
          throw Object.assign(new Error('moteur de gestes : horodatage inutilisable'),{code:'tracking_failed'});
        const k=Number(f.aspect)>0?Number(f.aspect):1;
        const captured=new Set([...(f.captured||[])].map(id=>String(id)));
        const list=Array.isArray(f.hands)?f.hands:[];
        const events=[],suppressed=[],postures=[];

        /* L'arbitrage se décide **au moment de publier**, pas au moment de
           reconnaître : la reconnaissance continue pendant une capture (la
           posture garde sa progression, son début et sa fin), seule la
           publication se tait. Sans cela, relâcher une capture ferait
           réapparaître un geste à moitié construit. */
        const build=(gesture,phase,handTrackId,progress,confidence)=>({
          gesture,phase,scope:ruleFor(gesture).scope,
          handTrackId:handTrackId===null||handTrackId===undefined?null:handTrackId,
          t:now,progress:clamp(progress,0,1),confidence:clamp(confidence,0,1)});
        /* **Une demande d'agir** : `start`, `hold`, et la fin des deux gestes
           ponctuels (le claquement et le double, qui n'ont que celle-là et
           dont elle *est* la demande). Arbitrée. */
        const publish=(gesture,phase,handTrackId,progress,confidence)=>{
          const rule=ruleFor(gesture);
          const blocked=!rule.duringCapture&&(rule.scope===GESTURE_SCOPE.GLOBAL
            ?captured.size>0
            :handTrackId!==null&&captured.has(String(handTrackId)));
          const event=build(gesture,phase,handTrackId,progress,confidence);
          if(blocked)suppressed.push({...event,reason:'capture_active'});
          else events.push(event);
          return !blocked;
        };
        /* **Une libération** : la fin ou l'annulation d'une posture dont le
           `start` est déjà parti. Toujours délivrée, capture ou pas.

           L'arbitrage ne peut pas être la même règle pour les deux. Un `start`
           demande d'agir — l'étouffer ne coûte que l'action qui n'a pas eu
           lieu. Un `end`/`cancel` rend quelque chose sur quoi le consommateur
           a **déjà** agi : l'étouffer le laisse accroché pour toujours.
           Mesuré : un poing annoncé libre, puis une capture prise, puis la
           main ouverte → `fist:end` étouffé, et plus rien ensuite ; sur une
           perte de main, `fist:cancel` étouffé **et** l'état effacé dans la
           foulée, si bien que rien ne pouvait plus corriger. L'invariant est
           désormais : tout `start` publié reçoit exactement une phase
           terminale, et aucune phase terminale n'arrive sans `start`. */
        const release=(gesture,phase,handTrackId,progress,confidence)=>{
          events.push(build(gesture,phase,handTrackId,progress,confidence));
        };

        /* Purge **avant** de lire, comme la Slice 03 : une boucle d'images
           arrêtée ne purge rien si l'on purge après, et la première image du
           retour retrouverait une posture vieille de dix secondes encore
           « tenue ». La grâce est `lostGraceMs`, la seule horloge d'identité de
           ce fichier : une posture vit exactement aussi longtemps que la main
           qui la tient. */
        for(const [id,state] of [...hands]){
          if(state.at!==null&&now-state.at<=o.lostGraceMs)continue;
          /* La main s'en va et son état part avec elle : c'est la **dernière**
             occasion de rendre ce qui a été annoncé. Un `cancel` étouffé ici
             ne revenait jamais, puisque la ligne suivante efface l'état. */
          for(const gesture of POSTURE_GESTURES)
            if(state.postures[gesture].announced)release(gesture,GESTURE_PHASE.CANCEL,id,0,0);
          hands.delete(id);
        }

        const seen=[];
        for(const hand of list){
          const id=hand&&hand.handTrackId;
          if(id===undefined||id===null)continue;
          const posture=handPosture(hand.landmarks,k,overrides);
          // Image sautée : ni progression créditée, ni geste interrompu.
          if(!posture)continue;
          const key=String(id);
          if(!hands.has(key))hands.set(key,fresh());
          const state=hands.get(key);
          const dt=state.at===null||now-state.at>o.lostGraceMs?0:Math.max(0,now-state.at);
          state.at=now;
          seen.push({id,posture});
          for(const gesture of POSTURE_GESTURES){
            const own=state.postures[gesture];
            const score=posture.scores[gesture];
            const holding=score>=o.postureScore;
            if(!holding){
              /* Rendu seulement si quelque chose a été annoncé. Sans ce test,
                 un `start` étouffé par une capture produisait tout de même un
                 `end` : un consommateur qui apparie début et fin voyait une
                 fin orpheline, et croyait relâcher ce qu'il n'avait jamais
                 pris. L'autre moitié du même invariant. */
              if(own.announced)release(gesture,GESTURE_PHASE.END,id,1,score);
              own.started=false;own.announced=false;own.holding=false;own.heldMs=0;
              continue;
            }
            /* Une posture qui vient d'apparaître ne crédite pas le temps passé
               sans elle : seul l'intervalle entre deux mesures **consécutivement
               tenues** compte. */
            if(own.holding)own.heldMs=Math.min(o.postureHoldMs,own.heldMs+dt);
            own.holding=true;
            if(own.started)continue;
            if(own.heldMs>=o.postureHoldMs){
              own.started=true;
              own.announced=publish(gesture,GESTURE_PHASE.START,id,1,score);
              if(gesture===GESTURE.FIST){
                /* Double fermeture : deux poings **commencés** dans la fenêtre.
                   Le poing garde ses propres événements — un consommateur lié
                   au poing et un consommateur lié au double ne se volent pas,
                   ils se choisissent à la liaison (Slices 05/06). */
                const previous=state.closes.length?state.closes[state.closes.length-1]:null;
                state.closes.push(now);
                if(state.closes.length>2)state.closes.shift();
                if(previous!==null&&now-previous<=o.doubleCloseMs
                  &&now-state.doubleAt>=o.gestureCooldownMs){
                  state.doubleAt=now;state.closes=[];
                  publish(GESTURE.DOUBLE_CLOSE,GESTURE_PHASE.END,id,1,score);
                }
              }
            }else publish(gesture,GESTURE_PHASE.HOLD,id,
              o.postureHoldMs>0?own.heldMs/o.postureHoldMs:1,score);
          }
          /* L'instantané est pris **après** la mise à jour : pris avant, il
             décrivait l'image précédente, et l'anneau de la Slice 05 aurait
             toujours eu une image de retard sur l'événement qui l'accompagne
             — deux chiffres différents pour le même instant. */
          postures.push({handTrackId:id,scores:posture.scores,extension:posture.extension,
            gapPalms:posture.gapPalms,
            progress:Object.freeze(POSTURE_GESTURES.reduce((acc,gesture)=>{
              const own=state.postures[gesture];
              acc[gesture]=own.started?1
                :o.postureHoldMs>0?clamp(own.heldMs/o.postureHoldMs,0,1):1;
              return acc;
            },{}))});
        }

        /* Claquement : deux paumes qui se rejoignent. La distance seule ne
           suffit pas — deux mains posées côte à côte la franchiraient sans que
           rien ne se passe — donc on exige aussi une **vitesse de
           rapprochement**, mesurée entre deux images observées. Au-delà de
           `lostGraceMs`, il n'y a pas de vitesse : il y a un trou. */
        let span=null;
        if(seen.length===2){
          const [a,b]=seen;
          const scale=(a.posture.palmPalms+b.posture.palmPalms)/2;
          if(scale>1e-6)span=Math.hypot((a.posture.center.x-b.posture.center.x)*k,
            a.posture.center.y-b.posture.center.y)/scale;
        }
        if(span!==null){
          const dt=lastSpanAt===null||now-lastSpanAt>o.lostGraceMs?0:now-lastSpanAt;
          const closing=dt>0&&lastSpan!==null?(lastSpan-span)/(dt/1000):0;
          if(span<=o.clapPalms&&closing>=o.clapSpeedPalms&&now-clapAt>=o.gestureCooldownMs){
            clapAt=now;
            publish(GESTURE.CLAP,GESTURE_PHASE.END,null,1,clamp(ramp(closing,0,o.clapSpeedPalms*2),0,1));
          }
        }
        lastSpan=span;lastSpanAt=span===null?null:now;
        return {events,suppressed,postures};
      },
      reset(){hands.clear();clapAt=-Infinity;lastSpan=null;lastSpanAt=null},
      size(){return hands.size},
    };
  }

  /* ------------------------------------------------------------------
     Intention de pincement (architecture §5, décisions 20-22, Slice 04).

     Le pincement est un **flux de contact**, pas une commande de clic :
     approche, descente, déplacement, remontée, annulation — avec un canal
     `primary` (pouce-index, décision 20) ou `secondary` (pouce-majeur,
     décision 21). Le clic droit est un **doigt**, jamais un appui long
     (décision 22) ; la durée et le déplacement du canal primaire servent à
     autre chose : distinguer un clic d'un glissement.

     Ce qui sépare réellement les deux canaux n'est pas un seuil mais une
     **marge**. Une main qui se ferme entièrement rapproche le pouce de l'index
     *et* du majeur : les deux rapports tombent ensemble, et un moteur qui
     regarderait chaque canal isolément lirait un clic droit dans un poing. La
     confiance d'un canal est donc l'écart qui le sépare de l'autre — nulle
     quand les deux se valent — et il faut `pinchConfidenceMin` pour descendre
     en contact. C'est ce que demande le contrat de la Slice : « rejeter la
     fermeture de main entière comme clic droit ». */
  const PINCH_PHASE=Object.freeze({APPROACH:'approach',DOWN:'down',MOVE:'move',UP:'up',CANCEL:'cancel'});
  const PINCH_INTENT=Object.freeze({UNDECIDED:'undecided',CLICK:'click',DRAG:'drag'});

  function createPinchChannel(channel,overrides){
    const o=options(overrides);
    const contact=createContactState(o);
    let held=null,lastProgress=null,lastX=null,lastY=null;

    /* Quel point porte l'événement, et pourquoi ce n'est pas le même partout :
       `approach` et `down` visent l'**ancre**, figée quand les doigts ont
       commencé à se rapprocher, pour que la cible ne glisse pas sous la main
       au moment de cliquer ; `move` et `up` suivent la position **filtrée**,
       parce qu'un glissement qui resterait sur l'ancre ne déplacerait rien.
       Sur un clic les deux sont à moins de `clickSlopPx` l'une de l'autre, par
       définition du clic. */
    /* **Où est la main**, par opposition à où elle vise. `x`/`y` suivent le
       bout de l'index : c'est ce que l'utilisateur pointe, et c'est juste pour
       le pointeur. C'était faux pour le **déplacement d'un contact**, parce
       que l'index est aussi le doigt qui *fait* le pincement primaire : il
       parcourt un demi-palme en se refermant, sans que la main ait bougé d'un
       millimètre. Mesuré de bout en bout, main parfaitement immobile, un
       pincement textbook marquait 39,4 px contre un `dragSlopPx` de 26 — et
       `dragSlopPx` latche DRAG sans retour : `intent:click` était
       **inatteignable** pour une vraie main.

       C'est exactement le défaut que la Slice 03 a corrigé une couche plus
       haut, avec les mêmes mots : elle ancre l'identité sur le **centre de la
       paume** « parce que l'index parcourt plusieurs paumes pendant un
       pincement, et qu'une main qui pince se lirait comme une main qui saute ».
       Ici elle se lisait comme une main qui glisse. Même repère, même raison.

       `palmX`/`palmY` sont donc le centre de la paume en pixels de la fenêtre,
       fournis par l'appelant comme le sont déjà `x`/`y` et l'ancre — le moteur
       ne connaît ni la surimpression ni `toScreen`. Absents, il retombe sur
       `x`/`y`, c'est-à-dire sur le comportement d'avant : un déplacement
       **sur-évalué**, donc un faux `drag` et jamais un faux `click`. Le sens
       de l'erreur reste le bon, et le seul appelant du dépôt les fournit. */
    const handAt=sample=>{
      const px=Number(sample.palmX),py=Number(sample.palmY);
      return Number.isFinite(px)&&Number.isFinite(py)
        ?{x:px,y:py}:{x:sample.x,y:sample.y};
    };

    let progressNow=0;
    const event=(phase,sample,x,y,progress)=>({
      channel,phase,handTrackId:sample.handTrackId,
      x,y,t:sample.now,progress:clamp(progress,0,1),confidence:sample.confidence,
      intent:held?held.intent:PINCH_INTENT.UNDECIDED,
      travelPx:held?held.travelPx:0,durationMs:held?held.durationMs:0,
    });

    return {
      channel,
      state:()=>contact.state(),
      /* L'avancée du pincement à la dernière image (0 ouvert, 1 appuyé) :
         ce que le jeton dessine. */
      progress:()=>progressNow,
      intent:()=>held?held.intent:PINCH_INTENT.UNDECIDED,
      /* Le relâchement est-il en train de se confirmer ? Vrai de la première
         image ouverte jusqu'à la confirmation (ou au retour du pincement). */
      releasing:()=>!!(held&&held.opened),
      /* `sample` : `{handTrackId, ratio, other, quality, x, y, palmX, palmY,
         anchorX, anchorY, stillness, now, confidence}` — `confidence` est
         calculée par le moteur, qui seul voit les deux canaux et la fermeture
         de la main. Trois couples de coordonnées, trois questions : où la main
         **vise** (`anchorX`/`anchorY`, figé), où le pointeur **est**
         (`x`/`y`, le bout de l'index filtré), et où la **main** est
         (`palmX`/`palmY`, le centre de la paume) — seul le troisième mesure un
         déplacement, voir `handAt`. */
      update(sample){
        const out=[];
        /* Un contact ne **commence** ni sur une main que le suivi ne croit pas
           (décision 7 : `usableQuality`), ni sur une fermeture de main entière.
           Un contact **en cours**, lui, ne s'interrompt pas parce que la note
           baisse : une main qui sort à moitié du cadre au milieu d'un
           glissement doit pouvoir le finir. Il ne se termine que par un
           relâchement ou par la perte de la main. */
        const believed=usableQuality(sample.quality,overrides);
        const trusted=sample.confidence>=o.pinchConfidenceMin&&believed;
        /* Tenu, le contact ne s'interrompt pas sur une note basse — et une note
           basse ne le **relâche** pas non plus : une image que le suivi ne
           croit pas ne vaut ni pour ni contre (`createContactState`). C'était
           l'inverse : landmark absent, on gardait le contact ; landmark présent
           mais douteux, on le croyait jusqu'à lâcher l'objet. La confiance de
           canal, elle, ne gèle rien : elle retombe d'elle-même quand le pouce
           s'écarte des deux doigts, c'est-à-dire pendant un vrai relâchement. */
        /* Qualité propre au pincement (`worldVetoRatio`) : la main peut être
           parfaitement vue et ces doigts-là, faux. */
        const world=Number(sample.worldRatio);
        const vetoed=!held&&o.worldVetoRatio>0&&sample.worldRatio!==null
          &&sample.worldRatio!==undefined&&Number.isFinite(world)&&world>o.worldVetoRatio;
        /* Le veto ne garde que l'**entrée** : pendant un contact, c'est la
           confirmation du relâchement qui protège, et la profondeur estimée
           ne doit pas, seule, faire tomber un objet. */
        /* Le glissement **lancé** : l'intention est prise (`dragSlopPx`
           franchi) et la main n'est pas posée — l'immobilité publiée, pas une
           dérivée recalculée, et la même borne que le clic
           (`clickStillnessMin`). Sa vitesse est lissée (~250 ms pour
           admettre un arrêt) : c'est voulu, l'image reste floue le temps que
           la main freine. Immobilité inconnue : main posée, comportement
           d'avant. */
        const stillness=Number(sample.stillness);
        const travelling=!!held&&held.intent===PINCH_INTENT.DRAG
          &&Number.isFinite(stillness)&&stillness<o.clickStillnessMin;
        const step=contact.update(held||trusted?sample.ratio:null,sample.now,
          held?!believed:vetoed,travelling);
        progressNow=step.progress;
        const at=handAt(sample);
        if(held){
          /* **Le geste finit à la première image ouverte**, pas à celle qui
             confirme le relâchement : la confirmation est une prudence de
             lecture, elle n'allonge pas le contact. Durée, déplacement et
             immobilité sont donc figés là — cette image comprise, comme
             l'était l'image de relâchement — et libérés si le relâchement ne se
             confirme pas. */
          if(step.state==='pressed'&&!step.releasing)held.opened=null;
          if(!held.opened)
            held.travelPx=Math.max(held.travelPx,Math.hypot(at.x-held.x,at.y-held.y));
          if(step.releasing&&!held.opened)
            held.opened={durationMs:Math.max(0,sample.now-held.at),stillness:Number(sample.stillness)};
          held.durationMs=held.opened?held.opened.durationMs:Math.max(0,sample.now-held.at);
          /* Le glissement se décide **en cours de route** : dès que la main a
             franchi `dragSlopPx`, l'intention est prise et ne revient pas —
             une main qui repart d'où elle est venue a tout de même glissé. Le
             clic, lui, ne se décide qu'au relâchement : on ne peut pas savoir
             qu'un contact sera court avant qu'il finisse. */
          if(held.travelPx>o.dragSlopPx)held.intent=PINCH_INTENT.DRAG;
        }
        if(step.state==='pressed'&&step.entered&&!held){
          held={at:sample.now,x:at.x,y:at.y,travelPx:0,durationMs:0,
            intent:PINCH_INTENT.UNDECIDED};
          lastX=sample.anchorX;lastY=sample.anchorY;
          out.push(event(PINCH_PHASE.DOWN,sample,sample.anchorX,sample.anchorY,1));
        }else if(step.state==='pressed'&&held){
          if(sample.x!==lastX||sample.y!==lastY){
            lastX=sample.x;lastY=sample.y;
            out.push(event(PINCH_PHASE.MOVE,sample,sample.x,sample.y,1));
          }
        }else if(held){
          /* Relâchement. Une intention restée indécise se tranche ici, sur les
             trois témoins de la Slice 03 — durée, déplacement, et
             l'**immobilité publiée**, jamais une dérivée recalculée : la
             dérivée interne du filtre lit 40 px/s sur une main immobile, et
             aucun clic ne se distinguerait d'un glissement. */
          if(held.intent===PINCH_INTENT.UNDECIDED)
            held.intent=(held.durationMs<=o.clickMaxMs&&held.travelPx<=o.clickSlopPx
              &&(held.opened?held.opened.stillness:Number(sample.stillness))>=o.clickStillnessMin)
              ?PINCH_INTENT.CLICK:PINCH_INTENT.DRAG;
          out.push(event(PINCH_PHASE.UP,sample,sample.x,sample.y,0));
          held=null;lastX=null;lastY=null;
        }
        if(!held&&step.state==='pinching'&&step.progress!==lastProgress)
          out.push(event(PINCH_PHASE.APPROACH,sample,sample.anchorX,sample.anchorY,step.progress));
        lastProgress=step.state==='pinching'?step.progress:null;
        return out;
      },
      /* Main perdue, veille, arrêt : ce qui était tenu doit être rendu. Seul
         `cancel` n'a rien à viser — le contrat l'écrit, parce qu'au moment où
         l'on annule on ne sait plus où est la main. */
      cancel(handTrackId,now){
        if(!held)return null;
        const at=held;
        held=null;lastProgress=null;lastX=null;lastY=null;contact.reset();
        return {channel,phase:PINCH_PHASE.CANCEL,handTrackId,x:null,y:null,t:now,
          progress:0,confidence:0,intent:at.intent,travelPx:at.travelPx,durationMs:at.durationMs};
      },
      reset(){contact.reset();held=null;lastProgress=null;lastX=null;lastY=null;progressNow=0},
      /* Réglage **à chaud** (Slice 07 : `settings.sensitivity` divise les deux
         tolérances de déplacement). Les seuils sont relus à chaque image, donc
         les remplacer en place suffit et ne perd aucun contact en cours — et
         `options()` refait passer tous les invariants de paire, si bien qu'un
         réglage dangereux se refuse là où il arrive plutôt qu'à la prochaine
         construction. */
      configure(next){Object.assign(o,options(next))},
      /* Ce que ce canal applique **vraiment**, relu sur l'objet qu'il lit à
         chaque image : la relecture d'un essai (Slice 04 adaptative) et le
         rejeu de la calibration, qui suit la clé du moteur image par image. */
      options:()=>o,
    };
  }

  /* Les deux canaux de toutes les mains. Chaque main a les siens : deux mains
     pincent indépendamment (décision 12), et un canal ne sait rien de l'autre
     main. */
  /* Les réglages d'un canal de pincement qu'un essai peut toucher, relus par
     `readback()`. */
  const PINCH_READ_KEYS=Object.freeze(['pressRatio','releaseRatio','pressFrames','releaseFrames',
    'releaseMs','releaseDeltaRatio','releaseDoubtMaxMs','clickSlopPx','dragSlopPx','clickMaxMs',
    'clickStillnessMin']);
  function createPinchIntentEngine(overrides,deps){
    const o=options(overrides);
    /* Les surcharges **vivantes** : un réglage changé en cours de session doit
       aussi atteindre les mains qui apparaîtront ensuite, pas seulement celles
       qui sont déjà là. Une main neuve construite sur les surcharges d'origine
       aurait travaillé avec des seuils que l'écran n'affiche plus. */
    let live={...(overrides||{})};
    /* **Le profil de calibration entre par ici** (Slice 08, décision 28 :
       valeurs internes par main). Une fonction, pas une table : le bloc pur est
       chargé seul par les tests node et ne peut pas lire le contrat, donc il ne
       sait pas ce qu'est un profil — il sait seulement demander « quelles
       surcharges pour cette main, sur ce canal ». Absente, rien ne change :
       c'est exactement le moteur d'avant.

       Les deux canaux partagent les noms `pressRatio`/`releaseRatio` mais sont
       deux instances : donner au secondaire les seuils mesurés sur le majeur,
       c'est lui passer d'autres valeurs sous les mêmes noms, sans clé
       nouvelle. */
    const handOverrides=deps&&typeof deps.handOverrides==='function'?deps.handOverrides:null;
    const forHand=(handedness,channel)=>{
      if(!handOverrides)return live;
      const extra=handOverrides(handedness,channel);
      return extra&&typeof extra==='object'?{...live,...extra}:live;
    };
    const hands=new Map();
    const make=handedness=>({at:null,handedness:handedness||'unknown',channels:{
      primary:createPinchChannel(PINCH_CHANNEL.PRIMARY,forHand(handedness,PINCH_CHANNEL.PRIMARY)),
      secondary:createPinchChannel(PINCH_CHANNEL.SECONDARY,forHand(handedness,PINCH_CHANNEL.SECONDARY))}});
    return {
      /* `{hands:[{handTrackId, landmarks, x, y, palmX, palmY, anchorX,
         anchorY, stillness, quality}], now, aspect}` — tous en **pixels de la
         fenêtre** : `x`/`y` la position filtrée de la Slice 03,
         `anchorX`/`anchorY` le point de visée figé, `palmX`/`palmY` le centre
         de la paume. Les trois, parce qu'ils ne servent pas à la même chose. */
      update(frame){
        const f=frame||{};
        const now=Number(f.now);
        if(!Number.isFinite(now))
          throw Object.assign(new Error('intention de pincement : horodatage inutilisable'),{code:'tracking_failed'});
        const k=Number(f.aspect)>0?Number(f.aspect):1;
        const list=Array.isArray(f.hands)?f.hands:[];
        const events=[],contacts=[];
        // Purge avant lecture, même horloge d'identité que partout ailleurs.
        for(const [id,state] of [...hands]){
          if(state.at!==null&&now-state.at<=o.lostGraceMs)continue;
          for(const channel of PINCH_CHANNELS){
            const cancelled=state.channels[channel].cancel(id,now);
            if(cancelled)events.push(cancelled);
          }
          hands.delete(id);
        }
        for(const hand of list){
          const id=hand&&hand.handTrackId;
          if(id===undefined||id===null)continue;
          const ratios={},worldRatios={};
          for(const channel of PINCH_CHANNELS){
            ratios[channel]=pinchRatioFor(hand.landmarks,k,channel);
            worldRatios[channel]=worldPinchRatioFor(hand.worldLandmarks,channel);
          }
          /* Image malformée : sautée, jamais lue comme un relâchement — et
             sautée **par canal**, pas par image. Les deux canaux ne lisent pas
             le même bout de doigt (`USED_LANDMARKS` veut `INDEX_TIP`,
             `SECONDARY_LANDMARKS` veut `MIDDLE_TIP`) : n'en perdre qu'un
             laissait l'autre lisible, donc l'image n'était pas sautée, donc le
             canal aveugle recevait `null` — et `null` fait retomber
             `createContactState` à `open`, ce qui **émettait un `up`**.
             Mesuré : pendant un clic droit, perdre `MIDDLE_TIP` une seule
             image donnait `secondary:up intent=click` ; or c'est le point le
             plus probablement occulté d'un pincement pouce-majeur, le pouce
             étant devant. Le consommateur lâchait l'objet et recevait un clic
             droit sur une main qui n'avait rien relâché.
             Le test d'origine ne pouvait pas le voir : il coupait le doigt du
             canal **au repos** pendant que l'autre tenait. */
          if(ratios.primary===null&&ratios.secondary===null)continue;
          const key=String(id);
          const handedness=String((hand&&hand.handedness)||'unknown');
          if(!hands.has(key))hands.set(key,make(handedness));
          const state=hands.get(key);
          /* La latéralité est un **indice** qui peut changer en cours de piste
             (architecture §2 : le vote se déplace). Quand elle change, les
             seuils calibrés de cette main changent avec elle — sinon la main
             garderait ceux de la latéralité qu'on lui avait d'abord prêtée,
             jusqu'à ce qu'elle disparaisse.

             **Mais jamais pendant un contact** (reprise QA de la Slice 04
             adaptative). Changer de seuils sous un doigt pincé relâchait le
             contact et émettait `up:click` : une main tenue à 0,38, pincée
             sous le seuil de la droite (0,45), se lisait ouverte sous celui
             de la gauche (0,3) dès que le vote basculait. Le changement de
             clé attend donc que les deux canaux soient ouverts ; d'ici là la
             piste garde sa clé (`trackHandedness`), et le rejeu de la
             calibration suit la même règle. */
          if(handOverrides&&state.handedness!==handedness
            &&PINCH_CHANNELS.every(channel=>state.channels[channel].state()==='open')){
            state.handedness=handedness;
            for(const channel of PINCH_CHANNELS)
              state.channels[channel].configure(forHand(handedness,channel));
          }
          state.at=now;
          /* Fermeture de main entière, lue une fois par main sur l'extension
             des doigts. `null` — pas un seul bout de doigt lisible — vaut 1,
             la lecture prudente : rien ne dit que la main est ouverte, donc
             rien ne commence. Le cas est inatteignable ici (un canal lisible
             implique son bout de doigt), et c'est justement pourquoi le repli
             doit être celui qui échoue du bon côté s'il le devenait. */
          const closed=handClosure(hand.landmarks,k,overrides);
          const unrolled=indexUnrolled(hand.landmarks,k,overrides);
          const open=Math.max(1-(closed===null?1:closed),unrolled===null?0:unrolled);
          for(const channel of PINCH_CHANNELS){
            const own=ratios[channel],other=ratios[channel===PINCH_CHANNEL.PRIMARY
              ?PINCH_CHANNEL.SECONDARY:PINCH_CHANNEL.PRIMARY];
            const engine=state.channels[channel];
            if(own===null){
              /* Ce canal-ci ne se lit pas cette image : on ne lui donne rien.
                 Son état, son intention et son contact éventuel traversent
                 l'image intacts — c'est ce que « sautée » veut dire. */
              contacts.push({handTrackId:id,channel,state:engine.state(),progress:engine.progress(),
                intent:engine.intent(),releasing:engine.releasing(),ratio:null,confidence:0});
              continue;
            }
            /* La confiance d'un canal est ce qui le **sépare** de l'autre,
               **et** ce qui sépare la main d'un poing. Les deux rapports
               ensemble mettent la première à zéro ; les quatre doigts repliés
               mettent la seconde à zéro. Il fallait les deux : la marge seule
               n'écartait le poing du dépôt que de 0,02 paume, et un vrai poing
               au pouce replié en travers de la paume marquait une confiance de
               **1,0** — un clic droit maximalement sûr sur une main fermée.
               Garantie : quatre doigts à `fingerCurledPalms` ou en deçà
               donnent `open = 0`, donc une confiance **exactement** nulle sur
               les deux canaux, quelles que soient la marge et les distances.
               Elle ne coûte rien à un vrai pincement : il lui reste au moins un
               doigt tendu, donc `open = 1`. */
            const confidence=Number.isFinite(own)&&Number.isFinite(other)
              ?clamp(ramp(other-own,0,o.pinchMarginRatio)*open,0,1):0;
            for(const produced of engine.update({handTrackId:id,ratio:own,other,confidence,
              worldRatio:worldRatios[channel],
              quality:hand.quality,stillness:hand.stillness,now,
              x:Number(hand.x),y:Number(hand.y),
              palmX:Number(hand.palmX),palmY:Number(hand.palmY),
              anchorX:Number(hand.anchorX===undefined?hand.x:hand.anchorX),
              anchorY:Number(hand.anchorY===undefined?hand.y:hand.anchorY)}))events.push(produced);
            contacts.push({handTrackId:id,channel,state:engine.state(),progress:engine.progress(),
              intent:engine.intent(),releasing:engine.releasing(),ratio:own,confidence});
          }
        }
        return {events,contacts};
      },
      /* Arrêt volontaire (veille, extinction, perte du suivi) : tout contact en
         cours est **annulé**, jamais relâché — un `up` déclencherait l'action
         que l'arrêt vient justement d'interrompre. */
      cancelAll(now){
        const events=[];
        for(const [id,state] of hands)
          for(const channel of PINCH_CHANNELS){
            const cancelled=state.channels[channel].cancel(id,Number(now)||0);
            if(cancelled)events.push(cancelled);
          }
        hands.clear();
        return events;
      },
      reset(){hands.clear()},
      size(){return hands.size},
      /* Réglage à chaud, propagé aux deux canaux de **chaque main déjà
         suivie** en plus des surcharges vivantes : sans la boucle, la main qui
         est sous la caméra au moment du changement garderait les anciens
         seuils jusqu'à ce qu'elle disparaisse — le réglage aurait l'air
         appliqué à l'écran et pas dans la main. */
      configure(partial){
        live={...live,...(partial||{})};
        Object.assign(o,options(live));
        for(const state of hands.values())
          for(const channel of PINCH_CHANNELS)
            state.channels[channel].configure(forHand(state.handedness,channel));
        return {...live};
      },
      /* Ce que **chaque main** applique vraiment, relisible sans reconfigurer.
         Règle de la Slice 07 : un réglage qu'on ne peut relire que sur l'objet
         qu'on vient d'écrire n'est pas un réglage qu'on peut dire branché — et
         un profil par main l'est encore moins, puisque rien à l'écran ne le
         montre. */
      /* Les surcharges **exactes** qu'un canal de cette main reçoit à sa
         construction (réglages vivants + profil de la main), en lecture seule.
         La calibration (Slice 02 adaptative) en construit un canal neuf pour
         **rejouer le vrai détecteur** sur les images d'une étape : les mêmes
         options, donc les mêmes appuis et relâchements que la main a vécus. */
      channelOptionsFor(handedness,channel){
        return Object.freeze({...forHand(String(handedness||'unknown'),channel)});
      },
      /* La latéralité **que ce moteur a retenue** pour une piste — la clé sous
         laquelle il a demandé ses surcharges —, en lecture seule ; `null` pour
         une piste qu'il ne suit pas. Depuis la Slice 04 adaptative, le
         contrôleur lui passe la latéralité du jeton ; elle peut changer en
         cours de piste (le vote se déplace), et le canal se reconfigure alors
         sans perdre son contact. Le rejeu de la calibration lit **celle-ci**,
         image par image, pour rejouer ce que la main a vécu et non ce que le
         profil promettait. */
      trackHandedness(handTrackId){
        const state=hands.get(String(handTrackId));
        return state?state.handedness:null;
      },
      handOptionsFor(handedness){
        const read={};
        for(const channel of PINCH_CHANNELS){
          const merged=options(forHand(String(handedness||'unknown'),channel));
          read[channel]=Object.freeze({pressRatio:merged.pressRatio,releaseRatio:merged.releaseRatio});
        }
        return Object.freeze(read);
      },
      /* **La relecture d'un essai** (Slice 04 adaptative) : pour chaque
         latéralité, les réglages de pincement qu'une main neuve recevrait, et
         pour chaque main **suivie**, ceux que ses deux canaux lisent vraiment
         (`channel.options()`, l'objet que `createContactState` relit à chaque
         image). Deux lectures, parce qu'un essai qui n'atteindrait que les
         mains à venir — ou que celles déjà là — aurait l'air appliqué. */
      readback(){
        const pick=o=>Object.freeze(Object.fromEntries(PINCH_READ_KEYS.map(key=>[key,o[key]])));
        const template={};
        for(const handedness of ['left','right','unknown']){
          template[handedness]={};
          for(const channel of PINCH_CHANNELS)
            template[handedness][channel]=pick(options(forHand(handedness,channel)));
          template[handedness]=Object.freeze(template[handedness]);
        }
        const tracks=[...hands].map(([id,state])=>Object.freeze({handTrackId:id,handedness:state.handedness,
          primary:pick(state.channels.primary.options()),secondary:pick(state.channels.secondary.options())}));
        return Object.freeze({template:Object.freeze(template),tracks:Object.freeze(tracks)});
      },
    };
  }

  /* Latéralité annoncée par le traqueur pour une détection : un **indice**,
     jamais une identité (architecture §2). La chaîne vide vaut « rien dit ». */
  function handLabel(result,index){
    const groups=(result&&(result.handedness||result.handednesses))||[];
    const first=Array.isArray(groups[index])?groups[index][0]:null;
    return first&&first.categoryName?String(first.categoryName).toLowerCase():'';
  }
  function handScore(result,index){
    const groups=(result&&(result.handedness||result.handednesses))||[];
    const first=Array.isArray(groups[index])?groups[index][0]:null;
    const score=Number(first&&first.score);
    // Absence = défaut (règle du contrat) : un traqueur qui ne note pas sa
    // latéralité n'est pas un traqueur qui doute de la sienne.
    return Number.isFinite(score)?clamp(score,0,1):1;
  }

  /* Qualité de suivi, 0..1, telle que la nomme le contrat (`HandFrame.quality`,
     §1) : 0 = main devinée, 1 = main franche. Quatre témoins, tous lisibles
     sur l'image ou sur la piste :

     - **l'échelle** : une paume minuscule ou dégénérée ôte son sens à tout ce
       qui se mesure en paumes (pincement, posture de réveil) ;
     - **le cadrage** : le point utile le plus proche d'un bord. Une main qui
       sort du cadre rend des points extrapolés, et rien dans le résultat du
       traqueur ne le dit. La bande est étroite (4 %) **exprès** : la marge de
       `toScreen` (12 %) existe pour qu'on puisse viser le bord de l'écran, et
       une qualité qui s'effondrerait là endormirait une session en plein
       usage — une panne pire que celle qu'elle corrige ;
     - **la complétude** : les 21 points, pas seulement les quatre qu'on lit.
       Un traqueur qui n'en rend qu'une poignée a deviné le reste ;
     - **la continuité**, que seule la piste connaît : une main qui vient
       d'apparaître, ou qui revient après un trou, est une main dont on
       *suppose* que c'est la même. C'est exactement ce que « devinée » veut
       dire.

     C'est le **minimum** des quatre, pas leur moyenne : une moyenne laisse
     trois bons chiffres cacher celui qui dit que la main sort du cadre, et
     c'est précisément celui-là qu'il fallait lire.

     Ce qui n'y est **pas** : le score de latéralité du traqueur. Il répond à
     « suis-je sûr que c'est une main *gauche* », pas à « suis-je sûr que c'est
     une main ». Une main vue de profil a une latéralité ambiguë et des points
     parfaits ; l'y mêler ferait baisser la confiance pour une raison qui n'a
     rien à voir avec elle. */
  function handQuality(landmarks,aspect,continuity,overrides){
    const o=options(overrides);
    if(!usableLandmarks(landmarks))return 0;
    const k=Number(aspect)>0?Number(aspect):1;
    const scale=ramp(distance(landmarks[LM.WRIST],landmarks[LM.MIDDLE_MCP],k),o.qualityPalmMin/2,o.qualityPalmMin);
    let edge=1;
    for(const at of USED_LANDMARKS){
      const point=landmarks[at];
      edge=Math.min(edge,ramp(Math.min(point.x,1-point.x,point.y,1-point.y),0,o.qualityEdge));
    }
    let finite=0;
    for(const point of landmarks)if(usablePoint(point))finite+=1;
    const complete=ramp(finite/Math.max(1,landmarks.length),o.qualityComplete,1);
    return clamp(Math.min(scale,edge,complete,clamp(Number(continuity)||0,0,1)),0,1);
  }
  /* « Cette main compte-t-elle ? » — **une** définition, partagée par le
     minuteur de la décision 7, le guetteur de la veille (`trustedHand`), la
     pastille et la surimpression. La veille en avait longtemps une seconde,
     plus large, et les deux se répondaient : un C tenu par une main que
     l'interaction refuse réveillait quand même, puis se rendormait 30 s plus
     tard, sans fin. Miroir de `JarvisBarehandsContracts.isUsableQuality` (le
     bloc pur est chargé seul par les tests node) ; le test de parité refuse la
     dérive. */
  const usableQuality=(quality,overrides)=>{
    const value=Number(quality);
    return Number.isFinite(value)&&value>=options(overrides).qualityFloor;
  };

  /* ------------------------------------------------------------------
     Cible sémantique (architecture §6, décisions 3, 8, 9, 16, 23, 24).

     `document.elementFromPoint` répond à « quel élément occupe ce pixel ». La
     question de cette Slice en est une autre : « que veut saisir cette
     main ? ». Elle se résout sur la **géométrie sémantique** des objets de
     Jarvis — leur cadre, leur type, leur actionnabilité, leurs zones — et
     l'élément sous le doigt n'en est qu'un indice parmi d'autres (il sert de
     départage « celui du dessus », voir le module d'aperçu).

     Tout est en **pixels de la fenêtre**. La scène, elle, vit en unités
     (±160 × ±90) : les deux espaces ne se rencontrent jamais ici, c'est
     `getBoundingClientRect` qui fait la conversion une fois, à la collecte.

     Le bloc pur ne peut pas lire le contrat (les tests node le chargent seul).
     Il ne **réinvente** donc pas la priorité coin > bord > corps : elle lui est
     passée (`pickRegion`), et une seconde règle ici aurait divergé en silence
     de celle que la Slice 06 lira. */

  const TARGET_REGION=Object.freeze({BODY:'body',EDGE:'edge',CORNER:'corner'});
  /* Miroir de `JarvisBarehandsContracts.EDGE`/`CORNER`, pour la même raison
     que `STATE` est celui de `LIFECYCLE` : un test de parité refuse la dérive. */
  const TARGET_SIDES=Object.freeze({HORIZONTAL:Object.freeze(['left','right']),
    VERTICAL:Object.freeze(['top','bottom'])});

  /* Une coordonnée **est un nombre**, et ce n'est pas la même question que
     « se convertit en nombre ». `Number.isFinite(Number(v))` refusait bien
     `NaN`, `undefined` et `'abc'`, mais laissait passer `null`, `''`, `[]` et
     `false`, qui valent tous **0** : une main sans position visait alors le
     coin supérieur gauche de l'écran, où il y a toujours quelque chose à
     saisir. C'est la classe de défaut que le contrat dit déjà corrigée pour
     les événements de pincement — « sans coordonnées, un clic partait en
     (0,0) » — et elle vivait encore ici. */
  const finiteCoord=value=>typeof value==='number'&&Number.isFinite(value);

  const finiteRect=value=>{
    const r=value&&typeof value==='object'?value:null;
    if(!r)return null;
    const x=Number(r.x),y=Number(r.y),w=Number(r.w),h=Number(r.h);
    if(![x,y,w,h].every(Number.isFinite)||w<=0||h<=0)return null;
    return {x,y,w,h};
  };

  /* Épaisseur de la bande d'un bord, en pixels de la fenêtre. Deux bornes, et
     les deux comptent : une taille lisible à l'écran (`targetZonePx`, ou
     `targetZoneHoldPx` quand la zone est déjà tenue) et une fraction du petit
     côté, pour qu'une capsule de 24 px de haut garde un corps. Sans la
     seconde, les deux bandes opposées se rejoignaient et la décision 8
     devenait inatteignable sur l'objet le plus courant.

     **Le plafond ne s'applique qu'à la bande large, et la bande d'entrée s'en
     déduit.** Appliqué aux deux indépendamment, il rendait le même nombre dès
     que `0,3 × petit côté <= targetZonePx`, c'est-à-dire sur tout objet de
     moins de 46,7 px : une capsule (24 à 42 px) et une fenêtre compacte
     (28 px) avaient une hystérésis **nulle**, et l'aperçu clignotait entre le
     bord et le corps sur un demi-pixel de tremblement — exactement le symptôme
     que la paire existe pour empêcher. L'hystérésis ne survivait que sur les
     grands objets, là où le clignotement est le moins gênant.

     C'est bien la bande **large** qui doit tenir dans la fraction : c'est elle
     qui décide du corps qui reste quand la zone est tenue, donc la garantie
     « au moins 40 % de corps sur chaque axe » est celle d'avant, au pixel
     près. La bande d'entrée garde le rapport des deux réglages
     (`targetZonePx / targetZoneHoldPx`, 14/20 par défaut) : l'hystérésis
     devient proportionnelle au lieu de disparaître, et les deux nombres
     continuent de se régler ensemble plutôt que de se croiser. Réglés égaux,
     elle vaut zéro — mais parce qu'on l'a demandé, pas parce que l'objet est
     petit. */
  function bandFor(bounds,o,holding){
    const rect=finiteRect(bounds);
    if(!rect)return 0;
    const hold=Math.min(o.targetZoneHoldPx,Math.min(rect.w,rect.h)*o.targetZoneMaxRatio);
    if(holding)return hold;
    /* `targetZoneHoldPx` nul (les deux réglages à zéro : plus de zones du tout)
       ne divise pas — il n'y a pas de bande à réduire. */
    return o.targetZoneHoldPx>0?hold*(o.targetZonePx/o.targetZoneHoldPx):0;
  }
  const targetBand=(bounds,overrides,holding)=>bandFor(bounds,options(overrides),holding);

  /* Quelle **partie** d'un cadre un point désigne, et à quelle distance.

     Dedans : les côtés dont on est à moins de `band` — au plus un par axe,
     le plus proche, sinon un point au centre d'un objet minuscule tiendrait
     « gauche » et « droite » à la fois. Dehors : les côtés **franchis**, ce qui
     donne naturellement le bord qu'on approche, et le coin quand on approche
     en diagonale. Zéro côté = corps.

     `distancePx` est la distance du point au rectangle (0 dedans) : c'est ce
     que `pickRegion` lit en troisième critère, et ce que la résolution entre
     objets lit en premier. */
  function regionAt(bounds,point,band){
    const rect=finiteRect(bounds);
    if(!rect)return null;
    const x=point&&point.x,y=point&&point.y;
    if(!finiteCoord(x)||!finiteCoord(y))return null;
    const x1=rect.x+rect.w,y1=rect.y+rect.h;
    const left=x-rect.x,right=x1-x,top=y-rect.y,bottom=y1-y;
    const reach=Math.max(0,Number(band)||0);
    const outside=left<0||right<0||top<0||bottom<0;
    const distancePx=Math.hypot(Math.max(rect.x-x,0,x-x1),Math.max(rect.y-y,0,y-y1));
    let horizontal=null,vertical=null;
    if(outside){
      if(left<0)horizontal='left';else if(right<0)horizontal='right';
      if(top<0)vertical='top';else if(bottom<0)vertical='bottom';
    }else if(reach>0){
      if(Math.min(left,right)<=reach)horizontal=left<=right?'left':'right';
      if(Math.min(top,bottom)<=reach)vertical=top<=bottom?'top':'bottom';
    }
    return {horizontal,vertical,distancePx,outside};
  }

  /* Les candidates qu'un objet offre à un point : son corps, plus — s'il a des
     zones (décision D3 : capsule et fenêtre seulement) — chaque côté retenu et
     le coin quand il y en a deux. Toutes à la même distance, ce qui est
     exactement le cas de **recouvrement** que `pickRegion` tranche
     (coin > bord > corps). */
  function targetRegionsOf(object,point,band){
    const geometry=regionAt(object.boundsPx,point,object.zoned?band:0);
    if(!geometry)return null;
    const shared={objectId:object.objectId,kind:object.kind,
      /* Renvoi opaque vers la candidate d'origine. La géométrie n'a rien à
         faire de l'élément du DOM — aucun n'en traverse ce module (contrat
         § 6) — mais l'appelant doit pouvoir retrouver ce qu'il a collecté sans
         réapparier sur des coordonnées, ce qui échouerait dès qu'une cible est
         figée et que la main est partie ailleurs. */
      ref:object.ref===undefined?null:object.ref,
      representation:object.representation,actionable:object.actionable!==false,
      boundsPx:object.boundsPx,distancePx:geometry.distancePx};
    const regions=[{...shared,region:TARGET_REGION.BODY,zone:null}];
    if(object.zoned){
      const {horizontal,vertical}=geometry;
      if(horizontal)regions.push({...shared,region:TARGET_REGION.EDGE,zone:horizontal});
      if(vertical)regions.push({...shared,region:TARGET_REGION.EDGE,zone:vertical});
      if(horizontal&&vertical)
        regions.push({...shared,region:TARGET_REGION.CORNER,zone:`${vertical}_${horizontal}`});
    }
    return {distancePx:geometry.distancePx,actionable:shared.actionable,regions};
  }

  /* Le résolveur. Une entrée par main **et par canal** : la décision 21 fait du
     clic droit un canal, donc la même main peut viser en bleu d'un doigt et en
     rouge de l'autre, et les deux ne se latchent pas ensemble.

     Deux étapes, et l'ordre n'est pas indifférent :

     1. **quel objet** — parmi les **actionnables** (décision 3 : ce qu'on ne
        peut pas actionner n'est pas une cible, donc rien à dessiner et rien à
        publier), le plus proche (`distancePx`), et à égalité le premier cité
        (le module de collecte cite celui du dessus
        en tête). La priorité de région ne participe **pas** à ce choix : elle
        départage un *recouvrement*, et l'appliquer entre objets ferait gagner
        le coin d'un objet à 20 px sur le bord de celui qu'on touche.
     2. **quelle partie** — `pickRegion` sur les candidates de cet objet, qui
        sont toutes à la même distance : coin > bord > corps, la règle du
        contrat, appliquée là où elle veut dire quelque chose.

     L'hystérésis est celle d'un contact (`pressRatio`/`releaseRatio`) : une
     zone déjà tenue se juge sur la bande large, les autres sur la bande
     étroite. Sans elle, un tremblement d'un pixel au bord de la bande fait
     clignoter l'aperçu entre le coin et tout le cadre. */
  /* **L'identité qu'une tenue suit** (décision 49). Une candidate de scène a
     son `objectId` ; un contrôle du DOM n'en a pas, et c'est la collecte qui
     lui donne une clé de page (`key`, stable tant que l'élément vit). Sans
     identité, pas de tenue : la candidate est rejugée à chaque image, ce qui
     est le comportement d'avant. */
  /* **Plancher de la tenue** (décision 49, reprise QA) : à 2 px ou moins
     d'une voisine, la tenue cède toujours — le jeton est sur son bord. */
  const TARGET_HOLD_FLOOR_PX=2;
  /* **Plus grand pas qu'une tenue suit** (reprise QA, round 3) : au-delà, le
     jeton a sauté (report sur l'ancre, main rapide) et la cible se rejuge
     sur place. Un tremblement de main posée (±2 px) reste bien dessous. */
  const TARGET_HOLD_JUMP_PX=6;
  const targetIdentity=object=>{
    if(object&&typeof object.key==='string'&&object.key)return object.key;
    const id=object&&object.objectId;
    return id===undefined||id===null||id===''?null:`o:${String(id)}`;
  };
  /* **La main que le résolveur reçoit**, d'un contact de pincement et du
     jeton de la même main. Une seule règle, lue par la page (`resolveTargets`)
     et par le banc d'essai (Slice 08 adaptative) : deux copies divergeraient,
     et le banc mesurerait une autre présélection que celle de l'écran.

     - **intention** : un contact en approche ou tenu (`pinching`/`pressed`) ;
     - **survol** : canal primaire seulement, sans intention, et seulement
       pour une main qui **vise** (décision 46 : un bord de fenêtre qui
       s'allume sous une main qui passe est le curseur permanent refusé). Un
       jeton sans `pointing` (doubles de test, console) garde la règle d'avant ;
     - le point est `token.x`/`token.y` — le point d'**affichage**, l'ancre
       reportée à la paume pendant un pincement — et non le point filtré : le
       bout de l'index dérive en se refermant, et le jeton est ce que
       l'utilisateur croit.

     Sans intention ni survol, la main passe quand même : c'est ainsi que le
     résolveur **oublie** ce qu'elle tenait. */
  function resolverHandOf(contact,token,assistance){
    const intent=contact.state==='pinching'||contact.state==='pressed';
    const hover=!intent&&String(contact.channel)===PINCH_CHANNEL.PRIMARY&&token.pointing!==false;
    return {intent,hover,hand:{handTrackId:contact.handTrackId,channel:contact.channel,
      state:intent?contact.state:(hover?'hover':contact.state),
      x:token.x,y:token.y,assistance}};
  }

  function createTargetResolver(overrides){
    const o=options(overrides);
    const pick=overrides&&overrides.pickRegion;
    if(typeof pick!=='function')
      throw new RangeError('createTargetResolver exige `pickRegion` : la priorité coin > bord > corps appartient au contrat (JarvisBarehandsContracts.pickRegion), et une seconde règle ici divergerait en silence');
    const held=new Map();
    let decisions=[];
    const keyOf=(id,channel)=>`${String(id)}|${String(channel)}`;
    /* La décision d'une image (décision 49), sur les candidates **classées**
       (plus proche d'abord). Trois règles, dans cet ordre :

       1. **l'intérieur gagne toujours** : un point dans le cadre d'une cible
          la prend (la première citée — celle du dessus — si plusieurs se
          recouvrent). Aucune hystérésis, aucune assistance ne peut voler une
          cible qu'on touche ;
       2. **la tenue** : dans l'espace entre les cibles, la cible de l'image
          d'avant reste tant qu'elle est à portée, qu'aucune voisine n'est
          plus proche de `targetSwitchPx` ou plus, que la voisine est à plus
          de `TARGET_HOLD_FLOOR_PX` (2 px) **et** qu'elle n'est pas plus
          proche que `targetHoldRatio × d(tenue)` (0,5 : deux fois plus
          proche). Sans ces bornes, une tenue réglée large gardait A le jeton
          à un pixel de B (reprise QA). Le lâcher (0,5) est **plus bas** que
          la prise (0,8) : entre les deux, rien ne bascule — c'est
          l'hystérésis qui absorbe le tremblement au milieu. Même règle sous
          survol, sous approche et à la descente : la cible montrée est la
          cible prise ;
       3. **une nouvelle prise hors cadre** exige la portée **et** une
          ambiguïté `d1 / d2 ≤ targetAmbiguityMax`, `d2` étant la voisine
          distincte la plus proche. Sinon rien : entre deux voisines à égale
          distance, il n'y a pas de bonne réponse, et en inventer une serait la
          zone de prise invisible qui vole la voisine.

       `ambiguity` rendue = `d(choisie) / d(voisine la plus proche)`, bornée à
       1, 0 dedans ou sans voisine dans la fenêtre de recherche. */
    function decideTarget(ranked,reach,heldKey){
      const nearest=ranked[0]||null;
      const rivalOf=entry=>ranked.find(other=>other!==entry&&(entry.key===null||other.key!==entry.key))||null;
      const ambiguityOf=entry=>{
        if(!entry||entry.found.distancePx<=0)return 0;
        const rival=rivalOf(entry);
        if(!rival)return 0;
        return rival.found.distancePx>0?Math.min(1,entry.found.distancePx/rival.found.distancePx):1;
      };
      if(!nearest||nearest.found.distancePx>reach)
        return {chosen:null,reason:nearest?'out_of_reach':'none',ambiguity:ambiguityOf(nearest)};
      if(nearest.found.distancePx<=0)return {chosen:nearest,reason:'inside',ambiguity:0};
      const kept=heldKey===null?null:ranked.find(entry=>entry.key===heldKey)||null;
      if(kept&&kept.found.distancePx<=reach
        &&(kept===nearest||(kept.found.distancePx-nearest.found.distancePx<o.targetSwitchPx
          &&nearest.found.distancePx>TARGET_HOLD_FLOOR_PX
          &&nearest.found.distancePx>=o.targetHoldRatio*kept.found.distancePx)))
        return {chosen:kept,reason:'held',ambiguity:ambiguityOf(kept)};
      const ambiguity=ambiguityOf(nearest);
      if(ambiguity>o.targetAmbiguityMax)return {chosen:null,reason:'ambiguous',ambiguity};
      return {chosen:nearest,reason:'nearest',ambiguity};
    }
    /* L'assistance des réglages (contrat §9, bornée 0..1, défaut **0,5**)
       multiplie la portée. Le facteur 2 est ce qui fait du défaut des réglages
       le défaut du moteur : `assistance` 0,5 rend exactement `targetAssistPx`,
       0 coupe l'assistance et 1 la double. Sans lui, brancher le réglage à la
       Slice 07 aurait **divisé la portée par deux** sans que personne n'ait
       rien changé — une régression invisible au câblage. */
    const assistOf=value=>{
      if(value===undefined||value===null)return 1;
      const n=Number(value);
      return Number.isFinite(n)?clamp(n,0,1)*2:1;
    };
    return {
      /* Le rayon que la collecte doit balayer pour cette assistance : le
         module de page ne redérive pas ce nombre, sinon il collecterait un
         disque et le résolveur en jugerait un autre. */
      reach(assistance){return o.targetAssistPx*assistOf(assistance)},
      /* **La fenêtre où l'on cherche une voisine** (décision 49) : la portée
         divisée par la borne d'ambiguïté. Une voisine plus loin que ça ne
         peut pas rendre une prise ambiguë (d2 > portée / borne ≥ d1 / borne),
         donc ne pas la collecter ne change aucune décision — et la collecter
         ne coûterait qu'un rectangle de plus. C'est ce rayon, et non la
         portée, que la collecte de la page balaie. */
      searchRadius(assistance){return o.targetAssistPx*assistOf(assistance)/o.targetAmbiguityMax},
      /* Réglage à chaud des bandes de zone (essai de la Slice 04 adaptative)
         et de la présélection bornée (Slice 05 adaptative) : `options()`
         refuse une paire inversée **avant** qu'on la garde. La règle de
         région (`pickRegion`) n'est pas un réglage et reste. */
      configure(next){
        /* Sur les options **courantes**, pas sur les défauts : régler les
           bandes ne doit pas remettre la borne d'ambiguïté à l'usine. */
        const {pickRegion:_ignored,...current}=o;
        Object.assign(o,options({...current,...(next||{}),pickRegion:pick}));
      },
      options:()=>Object.freeze({targetZonePx:o.targetZonePx,targetZoneHoldPx:o.targetZoneHoldPx,
        targetAssistPx:o.targetAssistPx,targetSwitchPx:o.targetSwitchPx,
        targetAmbiguityMax:o.targetAmbiguityMax,targetHoldRatio:o.targetHoldRatio}),
      /* `{now, candidates:[{objectId, kind, representation, zoned, actionable,
         boundsPx}], hands:[{handTrackId, channel, state, x, y, assistance}]}`.
         `state` est celui que publie `createPinchChannel` : `open`,
         `pinching` (approche : décision 3, c'est **là** que l'aperçu vit) ou
         `pressed` (contact : le descripteur est figé). */
      update(frame){
        const f=frame||{};
        const now=Number(f.now);
        if(!Number.isFinite(now))
          throw Object.assign(new Error('résolution de cible : horodatage inutilisable'),{code:'tracking_failed'});
        const candidates=Array.isArray(f.candidates)?f.candidates:[];
        const hands=Array.isArray(f.hands)?f.hands:[];
        /* Même horloge d'identité que partout ailleurs : ce qu'une main tenait
           meurt avec elle, et la grâce se compte contre l'observation. */
        for(const [k,entry] of [...held])if(now-entry.at>o.lostGraceMs)held.delete(k);
        const out=[];
        decisions=[];
        for(const hand of hands){
          const id=hand&&hand.handTrackId;
          if(id===undefined||id===null)continue;
          const channel=String((hand&&hand.channel)||'primary');
          const k=keyOf(id,channel);
          const state=String((hand&&hand.state)||'open');
          /* **Décision 3.** Hors intention, il n'y a pas de cible — donc rien
             à dessiner, et pas un curseur qui reste. C'est ici que la règle est
             tenue, une fois, plutôt que dans chaque dessin.
             `hover` est le **troisième** état, et c'est la décision 3 bis : une
             main qui n'a pas encore d'intention peut demander « qu'est-ce que
             je vise ? » et recevoir une réponse. Le résolveur la traite comme
             une visée — même géométrie, même hystérésis de zone — mais elle ne
             se latche jamais (`locked` reste faux) et l'appelant décide seul à
             quoi il l'accorde. Ce qui garde la décision 3 vraie, c'est que
             l'appelant ne **dessine** ce survol que pour ce qui a des zones, ou
             sous une intention de pointer établie (décision 49) : le curseur
             permanent qu'elle refuse est un cadre autour de chaque bouton que
             croise une main qui ne vise pas. */
          if(state!=='hover'&&state!=='pinching'&&state!=='pressed'){held.delete(k);continue}
          const previous=held.get(k);
          /* Dynamique jusqu'à la descente, stable ensuite : sous contact, le
             descripteur ne bouge plus, quoi que fasse la main. C'est ce que la
             Slice 06 latche (décision 13). */
          if(state==='pressed'&&previous&&previous.locked){
            previous.at=now;out.push(previous.target);
            const t=previous.target;
            decisions.push({handTrackId:id,channel,state,reason:'locked',key:previous.key,
              objectId:t.objectId,kind:t.kind,representation:t.representation,region:t.region,
              distancePx:t.distancePx,ambiguity:t.ambiguity,reachPx:null,switched:false,acquired:false});
            continue;
          }
          /* Le point n'est pas validé ici : `regionAt` le fait, une fois, pour
             tout le monde — et une main sans position ne rend alors aucune
             candidate, donc elle **oublie** ce qu'elle tenait par le chemin
             normal (`if(!best)`). Un second contrôle au-dessus existait ; il
             rendait exactement le même résultat, et aucun test ne pouvait
             l'en distinguer. Une ligne qu'aucun test ne peut atteindre n'est
             pas une ceinture, c'est une ligne de moins à lire. */
          const point={x:hand.x,y:hand.y};
          const reach=o.targetAssistPx*assistOf(hand.assistance);
          /* L'identité que la tenue suit (voir `targetIdentity`) : celle de la
             cible de l'image d'avant, survol compris — c'est ce qui fait de
             l'aperçu et de la prise **une seule décision**. */
          const heldKey=previous&&previous.key!==undefined?previous.key:null;
          /* **Un saut n'est pas un tremblement** (reprise QA, round 3). Si le
             jeton a bougé de plus de `targetSwitchPx` (et jamais plus de
             `TARGET_HOLD_JUMP_PX`, 6 px) depuis l'image d'avant —
             le report du jeton sur l'ancre au passage à `pinching`, une main
             rapide —, la tenue ne suit pas : la cible se rejuge sur place.
             Sans cette garde, une présélection passée sur la voisine pendant
             que le bout de l'index dérivait vers le pouce était gardée au
             retour du jeton sur la cible visée, et la descente prenait la
             voisine. Le tremblement d'une main posée reste bien en dessous. */
          const moved=previous&&finiteCoord(previous.x)&&finiteCoord(previous.y)
            &&finiteCoord(hand.x)&&finiteCoord(hand.y)
            ?Math.hypot(hand.x-previous.x,hand.y-previous.y):0;
          const holdKey=moved>Math.min(o.targetSwitchPx,TARGET_HOLD_JUMP_PX)?null:heldKey;
          const ranked=[];
          candidates.forEach((object,cited)=>{
            if(!object)return;
            const key=targetIdentity(object);
            /* L'hystérésis de zone suit un **objet identifié**. Sans ce
               garde-fou, deux candidates sans identité auraient partagé la
               même mémoire. */
            const holding=!!previous&&!!previous.target&&key!==null&&heldKey===key
              &&previous.target.region!==TARGET_REGION.BODY;
            const band=object.zoned?bandFor(object.boundsPx,o,holding):0;
            const found=targetRegionsOf(object,point,band);
            /* **Décision 3, et c'est une porte, pas un classement.** Une
               candidate non actionnable n'appelle aucun retour visuel : un
               bouton désactivé seul sous un doigt qui pince se résolvait à
               d=0, se publiait et se dessinait — un cadre bleu autour d'un
               contrôle qui ne fera rien. Tenue **ici** plutôt que chez
               l'aperçu parce que `targets()` publie ce que rend ce résolveur :
               filtrer plus bas aurait laissé la Slice 06 ouvrir une capture
               dessus. Hors portée, en revanche, une candidate **reste** : elle
               ne peut pas être prise, mais elle peut rendre une prise ambiguë
               (décision 49). */
            if(!found||!found.actionable)return;
            ranked.push({found,band,key,cited,container:object.container===true});
          });
          /* Le plus proche d'abord ; à égalité, le premier cité (la collecte
             cite celui du dessus en tête). */
          ranked.sort((a,b)=>a.found.distancePx-b.found.distancePx||a.cited-b.cited);
          /* **Les conteneurs passent après** (reprise QA de la Slice 05
             adaptative). Un grand élément focalisable — un fil de temps
             `tabindex` de 1440 × 807, un panneau — contient le jeton presque
             partout : « l'intérieur gagne » lui donnait toute la page, et les
             contrôles qu'il contient perdaient leur assistance. On décide donc
             d'abord entre les cibles **ordinaires** (voisines, ambiguïté et
             tenue entre elles seules), et un conteneur n'est pris que s'il
             n'y en a aucune à portée — jamais pour trancher une ambiguïté. */
          const items=ranked.filter(entry=>!entry.container);
          const boxes=ranked.filter(entry=>entry.container);
          let verdict=decideTarget(items,reach,holdKey);
          if(!verdict.chosen&&verdict.reason!=='ambiguous'&&boxes.length){
            const fallback=decideTarget(boxes,reach,holdKey);
            if(fallback.chosen)verdict={...fallback,reason:'container'};
          }
          const chosen=verdict.chosen;
          const record={handTrackId:id,channel,state,reason:verdict.reason,
            key:chosen?chosen.key:null,objectId:null,kind:null,representation:null,region:null,
            distancePx:chosen?chosen.found.distancePx:(ranked[0]?ranked[0].found.distancePx:null),
            ambiguity:verdict.ambiguity,reachPx:reach,
            switched:!!chosen&&heldKey!==null&&chosen.key!==heldKey,
            acquired:!!chosen&&(heldKey===null||chosen.key!==heldKey)};
          decisions.push(record);
          if(!chosen){held.delete(k);continue}
          const best=chosen.found,bestBand=chosen.band;
          const picked=pick(best.regions);
          if(!picked){held.delete(k);record.reason='no_region';continue}
          const target=Object.freeze({handTrackId:id,channel,
            locked:state==='pressed',hover:state==='hover',bandPx:bestBand,
            objectId:picked.objectId===undefined||picked.objectId===null?null:String(picked.objectId),
            kind:picked.kind,region:picked.region,zone:picked.zone,ref:picked.ref,
            representation:picked.representation,actionable:picked.actionable,
            boundsPx:picked.boundsPx,distancePx:picked.distancePx,
            /* Décision 49 : ce que la présélection a pesé. `key` est une
               identité **de page** (jamais persistée, jamais tracée) ;
               `ambiguity` et `switched` sont des scalaires. */
            key:chosen.key,ambiguity:verdict.ambiguity,switched:record.switched,
            container:chosen.container});
          record.objectId=target.objectId;record.kind=target.kind;
          record.representation=target.representation;record.region=target.region;
          held.set(k,{at:now,locked:state==='pressed',target,key:chosen.key,x:hand.x,y:hand.y});
          out.push(target);
        }
        return out;
      },
      /* Ce que la dernière image a **décidé**, main par main, y compris les
         refus (`ambiguous`, `out_of_reach`) : la télémétrie de séance et
         l'exercice de sélection lisent ceci, pas une seconde règle. */
      decisions(){return decisions.slice()},
      /* Le contact est rendu : la cible figée l'est aussi. */
      release(handTrackId,channel){
        held.delete(keyOf(handTrackId,channel===undefined||channel===null?'primary':channel));
      },
      reset(){held.clear();decisions=[]},
      size(){return held.size},
    };
  }

  /* **La télémétrie de présélection** (décision 49), pure : des décisions du
     résolveur (`decisions()`, une ligne par main et par image) aux
     événements de séance du contrat (`SESSION_EVENT`), aux **transitions**
     seulement — une image n'est pas un événement.

       target_preview  une cible est présélectionnée là où il n'y en avait pas ;
       target_changed  la présélection passe d'une cible à une autre (une
                       bascule entre voisines, ce que l'hystérésis doit rendre
                       rare) ;
       capture_start   la descente fige une cible : c'est la **sélection**.

     Chaque événement porte des scalaires et des mots fermés : canal, fente,
     région, `distancePx`, `score` (= ambiguïté `d1/d2`), `targetKind`, et
     `expected` quand un exercice connaît la cible attendue (`expectedOf`
     rend `true`/`false`/`null` pour une clé de page). Jamais d'`objectId`,
     jamais de libellé : `handTrackId` et `key` ne sortent pas d'ici. */
  function createTargetTelemetry(deps){
    const d=deps||{};
    let last=new Map();
    const expectedOf=key=>{
      if(typeof d.expectedOf!=='function'||key===null)return null;
      try{const v=d.expectedOf(key);return typeof v==='boolean'?v:null}
      catch(_error){return null}
    };
    return {
      update(records,now){
        const t=Number(now);
        const events=[],seen=new Map();
        for(const record of Array.isArray(records)?records:[]){
          if(!record)continue;
          const lane=`${String(record.handTrackId)}|${String(record.channel)}`;
          const was=last.get(lane)||{key:null,locked:false};
          const locked=record.state==='pressed'&&record.key!==null;
          seen.set(lane,{key:record.key,locked});
          /* Ni `handTrackId` ni `key` : le couloir se tient ici, en mémoire,
             et l'événement ne porte que des scalaires et des mots fermés. */
          const base={t,channel:record.channel,
            slot:Number.isInteger(record.slot)?record.slot:null,region:record.region,
            distancePx:Number.isFinite(record.distancePx)?record.distancePx:null,
            score:Number.isFinite(record.ambiguity)?record.ambiguity:null,
            targetKind:record.kind,expected:expectedOf(record.key)};
          if(locked&&!was.locked)events.push(Object.freeze({...base,kind:'capture_start'}));
          else if(record.key!==null&&was.key===null)events.push(Object.freeze({...base,kind:'target_preview'}));
          else if(record.key!==null&&record.key!==was.key)events.push(Object.freeze({...base,kind:'target_changed'}));
        }
        last=seen;
        return events;
      },
      reset(){last=new Map()},
    };
  }

  /* **Ce que l'exercice de sélection constate** (décision 49), pur : des
     décisions du résolveur aux **faits** d'un exercice dont la page connaît
     la cible attendue. Canal primaire seulement — la sélection d'une étoile
     est un pincement pouce-index.

       press      la descente d'une main : `outcome` = `expected` (la cible
                  attendue est figée), `other` (une autre), `none` (rien sous
                  le jeton) ; avec `distancePx` et `ambiguity` de la décision ;
       switch     la présélection a basculé d'une cible à une autre ;
       ambiguous  la présélection vient d'être **refusée** pour ambiguïté.

     `arm(keys)` pose les clés de page des cibles de la manche (`key → vrai`
     pour l'attendue), `expected(key)` y répond pour la télémétrie. Aucun
     identifiant ne sort : les faits sont des mots et des nombres. */
  function createSelectionObserver(){
    let stars=new Map(),lanes=new Map(),facts=[];
    const outcomeOf=key=>key===null||key===undefined?'none'
      :stars.get(key)===true?'expected':'other';
    return {
      arm(keys){stars=new Map(Object.entries(keys||{}).map(([k,v])=>[k,v===true]));lanes=new Map()},
      expected(key){return stars.has(key)?stars.get(key):null},
      update(records,now){
        const t=Number(now);
        const seen=new Map();
        for(const record of Array.isArray(records)?records:[]){
          if(!record||String(record.channel)!=='primary')continue;
          const lane=String(record.handTrackId);
          const was=lanes.get(lane)||{pressed:false,reason:null};
          const pressed=record.state==='pressed';
          seen.set(lane,{pressed,reason:record.reason});
          if(pressed&&!was.pressed)facts.push(Object.freeze({type:'press',t,outcome:outcomeOf(record.key),
            distancePx:Number.isFinite(record.distancePx)?record.distancePx:null,
            ambiguity:Number.isFinite(record.ambiguity)?record.ambiguity:null}));
          if(record.switched)facts.push(Object.freeze({type:'switch',t,toExpected:outcomeOf(record.key)==='expected'}));
          if(record.reason==='ambiguous'&&was.reason!=='ambiguous')
            facts.push(Object.freeze({type:'ambiguous',t,ambiguity:Number.isFinite(record.ambiguity)?record.ambiguity:null}));
        }
        lanes=seen;
      },
      drain(){const out=facts;facts=[];return out},
      reset(){stars=new Map();lanes=new Map();facts=[]},
    };
  }

  /* ------------------------------------------------------------------
     Moteur d'interaction et captures (architecture §7, décisions 8-19, Slice 06).

     Une capture est ce qu'une main **tient**. Elle s'ouvre à la descente du
     pincement sur la cible **figée** que la Slice 05 publie (décision 13 : elle
     est latchée jusqu'au relâchement, sinon un glissement de 30 px changerait
     l'objet au milieu du geste), et elle se ferme sur le relâchement ou sur la
     perte de la main.

     Ce moteur **ne décide pas** ce que deux captures produisent : cette règle
     est `combineCaptures` (contrat § 7, décisions 12 et 14-17), et il la lit —
     y compris `byHand[id].sides`, parce que ce sont les **côtés** qui sont la
     donnée utile : deux mains peuvent tenir le même axe par deux côtés opposés,
     ce qu'une lecture par axes seuls prendrait pour un conflit. Redériver
     `ZONE_SIDES`/`SIDE_AXIS` ici serait exactement la duplication que le
     contrat existe pour éviter. Il ne décide pas non plus la géométrie : les
     décisions 18 et 19 vivent avec `clampBox` et `MIN_SIZE` dans
     `control_center_scene_interact.js`, en **unités de scène**, et c'est là que
     les pixels de la fenêtre sont convertis, une fois, dans `manipulateBox`.

     Le bloc pur ne peut pas lire les contrats (node le charge seul) : les deux
     lui sont donc **injectés**, comme `pickRegion` l'est au résolveur de la
     Slice 05, et il se refuse à la construction plutôt que d'en écrire une
     seconde copie.

     Trois repères, trois rôles, et les confondre est le piège de cette couche :

     - la **paume** (`palmX`/`palmY`) est où la main *est* : c'est elle qui
       mesure un déplacement, donc c'est elle qui déplace un cadre ;
     - le bout de l'index est ce que la main *vise* : c'est le pointeur ;
     - l'ancre figée est ce qu'elle visait **à la descente** : c'est ce que
       portent `approach` et `down`.

     Et la phase dit lequel : un événement `move`/`up` porte la position
     filtrée, un `down` porte l'ancre. */

  /* Ce qu'une capture de corps fait du contenu, décidé sur la **sémantique de
     la cible** et non sur le pixel qu'elle occupe (décision 8). */
  const CONTENT_MODE=Object.freeze({DRAG:'drag',SCROLL:'scroll',SELECT:'select'});
  const CONTENT_MODES=Object.freeze(Object.keys(CONTENT_MODE).map(k=>CONTENT_MODE[k]));
  /* Ce que le mode `select` sait réellement faire, et rien de plus : la sortie
     DOM y donne le focus et appelle `select()`. Sur un `div` il n'y aurait
     personne pour l'entendre — l'outil Sélection doit donc **refuser** cette
     cible-là plutôt que de rendre une main inerte. */
  const SELECTABLE_KINDS=Object.freeze(['field','scene_object']);

  function createInteractionEngine(deps){
    const d=deps&&typeof deps==='object'?deps:{};
    const C=d.contracts;
    const RULES=['combineCaptures','createCapture','createInteractionEvent','SIDE_AXIS','INTERACTION','zoneSides',
      /* Slice 07. La table des outils appartient au contrat (§ 8), comme
         `pickRegion` appartenait au contrat à la Slice 05 : une seconde table
         écrite ici divergerait en silence de celle que la palette dessine et
         que le serveur refuse. */
      'TOOL_DEFAULT','TOOL_CAPABILITY_CONTEXTUAL','toolCapability'];
    if(!C||RULES.some(name=>C[name]===undefined))
      throw new RangeError('createInteractionEngine exige `contracts` (JarvisBarehandsContracts) : les décisions 12 et 14-17 appartiennent à combineCaptures, et une seconde règle ici divergerait en silence de celle que le contrat publie');
    const G=d.geometry;
    const GEOMETRY=['manipulateBox','rebaseManipulation','resizable','sameBox'];
    if(!G||GEOMETRY.some(name=>typeof G[name]!=='function'))
      throw new RangeError('createInteractionEngine exige `geometry` (JarvisSceneInteract) : les décisions 18 et 19 vivent avec clampBox et MIN_SIZE, en unités de scène, et la conversion pixels → unités n’a qu’un seul endroit');
    const world=d.world&&typeof d.world==='object'?d.world:null;
    const dom=d.dom&&typeof d.dom==='object'?d.dom:null;
    const slotOf=typeof d.slotOf==='function'?d.slotOf:()=>null;
    const o=options(d.options);
    const I=C.INTERACTION;

    /* Une capture par main **et par canal** (décision 21 : le clic droit est un
       canal), comme les cibles de la Slice 05. */
    const captures=new Map();
    /* Un plan de manipulation par objet : sa signature, sa boîte de référence,
       les ancres des mains qui le tirent, et la boîte affichée. */
    const plans=new Map();
    /* Le **numéro de l'image** en cours. Il ne mesure pas le temps : il dit
       seulement si un plan a été conduit à l'image *précédente* ou s'il a sauté
       un tour. Un horodatage ne le dirait pas — rien ne garantit le pas entre
       deux images, et `now` est ce que l'appelant veut bien donner. */
    let frameIndex=0;
    let refused=[];
    /* Les mains qui ont **conduit** une manipulation pendant l'image en cours,
       celles qui viennent de relâcher comprises : c'est ce que le chemin de clic
       hérité consulte pour ne pas poser un clic sur l'objet qu'on vient de
       déplacer. Vidé à chaque image, comme tout ce qui décrit un instant. */
    let drove=new Set();

    const keyOf=(id,channel)=>`${String(id)}|${String(channel===undefined||channel===null?PINCH_CHANNEL.PRIMARY:channel)}`;
    const refuse=(entry,reason)=>{refused.push({handTrackId:entry?entry.handTrackId:null,
      channel:entry?entry.channel:null,objectId:entry?entry.objectId:null,reason})};

    function publish(out,type,entry,point,extra){
      const source=extra&&typeof extra==='object'?extra:{};
      /* Un refus codé dans une boucle d'images vaut la fin de la session (leçon
         des Slices 02 et 04) : une interaction mal formée se dit et se saute,
         elle n'arrête pas le suivi. */
      let event=null;
      try{
        event=C.createInteractionEvent({type,handTrackId:entry.handTrackId,
          slot:slotOf(entry.handTrackId),objectId:entry.objectId,
          x:point.x,y:point.y,dx:source.dx,dy:source.dy,
          /* L'outil actif voyage avec l'événement (contrat § 7) : un
             consommateur qui reçoit un `scroll` doit pouvoir savoir s'il vient
             d'un contenu défilant ou de l'outil Main. Le contrat **refuse** un
             outil inconnu ici, contrairement à `normalizeTool` : un événement
             n'est pas un schéma stocké. */
          channel:entry.channel,tool,axes:source.axes,t:source.t});
      }catch(error){
        refuse(entry,(error&&error.code)||'barehands_interaction_invalid');
        return null;
      }
      out.push(event);
      if(dom&&typeof dom.emit==='function'){
        try{dom.emit(event,{target:entry.target,cancelled:!!source.cancelled,mode:source.mode,
          down:entry.downPoint||null})}
        catch(error){refuse(entry,'dom_emit_failed')}
      }
      return event;
    }

    /* Ce que le corps d'une cible accepte. Une étoile de la scène est à part, et
       ce n'est pas un détail de confort : la page de scène lit un glissement de
       pointeur sur `.sc-node` comme un **déplacement de cadre**, donc émettre la
       séquence de pointeur sur le corps d'une capsule ferait exactement ce que
       la décision 8 interdit. Son corps se **sélectionne**, il ne se traîne
       pas. */
    function contentMode(target){
      if(!target)return CONTENT_MODE.DRAG;
      if(target.kind==='scene_object')return CONTENT_MODE.SELECT;
      if(target.kind==='field')return CONTENT_MODE.SELECT;
      if(dom&&typeof dom.scrollable==='function'&&dom.scrollable(target))return CONTENT_MODE.SCROLL;
      return CONTENT_MODE.DRAG;
    }

    /* **Décision 25 : l'outil, distinct des réglages.** Un outil dit ce que la
       main veut dire ; un réglage dit comment Bare Hands se comporte. Le
       premier se change en pleine session et ne se calibre pas, le second se
       persiste et se règle — deux concepts, deux surfaces.

       La capacité d'un outil **est** un mode de contenu (contrat § 8), donc il
       n'y a aucune table de correspondance à tenir ici : la question est
       seulement « ce moteur sert-il cette capacité ? » puis « cette cible-ci
       peut-elle l'honorer ? ». L'outil par défaut n'exige rien et laisse le
       moteur décider de ce qu'il y a sous la main — c'est ce que « le mode par
       défaut reste contextuel » veut dire, et c'est pour ça que `pointer` ne
       passe par aucune des portes ci-dessous.

       Ce que l'outil ne touche pas : les **zones** de manipulation (un bord
       reste un bord, décisions 9 à 11) et le corps d'une étoile déplaçable
       seulement (décision D3 : c'est sa seule prise, donc un cadre et non du
       contenu — la lui prendre la rendrait immobile sous tout autre outil). */
    let tool=C.TOOL_DEFAULT;
    const selectable=target=>!!target&&SELECTABLE_KINDS.includes(target.kind);
    function toolPlan(entry){
      const capability=C.toolCapability(tool);
      if(capability===C.TOOL_CAPABILITY_CONTEXTUAL)return {mode:contentMode(entry.target)};
      /* Un outil déclaré sans moteur ne prend rien, nulle part : le réglage le
         refuse déjà et la palette le grise, mais ce moteur est **injectable**
         et ne suppose pas son appelant (même raison que `target_not_actionable`
         à la Slice 06). Le refuser partout vaut mieux qu'une main qui se pose
         et ne fait rien. */
      if(!CONTENT_MODES.includes(capability))return {reason:'tool_not_installed'};
      if(entry.capture.region!==TARGET_REGION.BODY||movesByBody(entry))
        return {mode:contentMode(entry.target)};
      if(capability===CONTENT_MODE.SCROLL
        &&!(dom&&typeof dom.scrollable==='function'&&dom.scrollable(entry.target)))
        return {reason:'tool_target_unsupported'};
      if(capability===CONTENT_MODE.SELECT&&!selectable(entry.target))
        return {reason:'tool_target_unsupported'};
      return {mode:capability};
    }

    /* Une étoile sans zones (décision D3 : `point` et `signal`) n'a que son
       corps pour être déplacée — « déplaçables seulement » ne peut pas vouloir
       dire « pas déplaçables ». Une capsule ou une fenêtre, elle, garde son
       corps pour le contenu (décision 8) et ses bords pour le cadre. */
    /* Et les trois conditions comptent : **une étoile de la scène** (un bouton
       du DOM n'a pas de cadre à déplacer), **identifiée** (sans `objectId` il
       n'y a pas d'objet à bouger), et d'une représentation qui ne se
       redimensionne pas. Sans les deux premières, le corps de n'importe quel
       contrôle du DOM aurait été pris pour une étoile — donc jamais traîné, et
       jamais cliqué non plus. */
    const movesByBody=entry=>entry.capture.region===TARGET_REGION.BODY
      &&entry.objectId!==null&&entry.objectId!==undefined
      &&!!entry.target&&entry.target.kind==='scene_object'
      &&!G.resizable(entry.target.representation);
    /* Ce qui **peut** entrer dans un couple de captures : le canal primaire sur
       un objet identifié. Le clic droit n'en est pas — c'est une **intention**,
       pas une partie du cadre (décision 23) — et un élément sans identité de
       scène ne se couple à rien (décision 12, que le contrat redit lui-même
       sous `object_unidentified`).

       Le corps **y entre**, et c'est voulu : c'est `combineCaptures` qui doit
       dire que corps + zone déplace (décisions 10 et 14) et que corps + corps ne
       produit rien (décision 8). Le filtrer ici rendrait ces deux règles
       inatteignables et les réécrirait en silence. */
    const frameCandidate=entry=>entry.channel===PINCH_CHANNEL.PRIMARY
      &&entry.objectId!==null&&entry.objectId!==undefined;

    function openCapture(handTrackId,channel,target,now){
      /* **Décision 3, en profondeur.** Le résolveur de la Slice 05 est la porte :
         il ne publie plus rien de non actionnable, donc ce refus est
         inatteignable par le chemin réel. Il est là parce que ce moteur est
         **injectable** — il se construit avec ses contrats et sa géométrie, et
         rien ne garantit que son prochain appelant sera ce résolveur-là. Sans
         lui, une cible désactivée ouvrirait une capture et produirait un vrai
         `pointerdown` sur un contrôle qui ne fera rien.
         L'**absence** du champ reste crue, comme partout ailleurs ici : c'est
         « personne n'a rien dit », pas « non ». */
      if(target&&target.actionable===false){
        refused.push({handTrackId,channel,objectId:target.objectId,reason:'target_not_actionable'});
        return null;
      }
      let capture=null;
      try{
        capture=C.createCapture({handTrackId,channel,state:'captured',
          objectId:target.objectId,region:target.region,zone:target.zone,t:now});
      }catch(error){
        refused.push({handTrackId,channel,objectId:target?target.objectId:null,
          reason:(error&&error.code)||'barehands_capture_invalid'});
        return null;
      }
      const entry={key:keyOf(handTrackId,channel),handTrackId,channel,capture,target,
        objectId:capture.objectId,at:now,downAt:now,armed:false,drove:false,
        content:{mode:null,started:false,lastX:null,lastY:null}};
      /* **La prise refusée par l'outil se dit.** Une main qui se pose et ne
         produit rien est indiscernable d'une panne (RÈGLE ZÉRO) ; le motif
         remonte sur la ligne qui porte déjà les gestes étouffés et les refus
         de manipulation. */
      const plan=toolPlan(entry);
      if(plan.reason){
        refused.push({handTrackId,channel,objectId:capture.objectId,reason:plan.reason,tool});
        return null;
      }
      entry.content.mode=plan.mode;
      captures.set(entry.key,entry);
      return entry;
    }

    /* Toute capture publiée reçoit exactement une fin, et une fin ne s'étouffe
       pas : un `drag_start` sans `drag_end` laisse le consommateur accroché pour
       toujours (leçon de la reprise de la Slice 04). */
    function closeCapture(entry,phase,point,now,out){
      captures.delete(entry.key);
      entry.endedWith=phase;
      /* La dernière fin décide du sort du plan : une manipulation **annulée**
         ne valide rien. */
      const plan=entry.objectId===null?null:plans.get(String(entry.objectId));
      if(plan&&entry.drove)plan.lastEnd=phase;
      const at=point||{x:entry.content.lastX,y:entry.content.lastY};
      const usable=!!at&&Number.isFinite(at.x)&&Number.isFinite(at.y);
      if(entry.content.started&&entry.content.mode===CONTENT_MODE.DRAG&&usable)
        publish(out,I.DRAG_END,entry,at,{t:now,cancelled:phase==='cancel',mode:entry.content.mode});
      /* Une capture qui a **déplacé** quelque chose n'a pas cliqué dessus. Sans
         cette porte, chaque déplacement finirait par un clic sur l'objet qu'on
         vient de poser — et c'est elle que le chemin de clic hérité consulte
         aussi, pour la même raison. */
      if(phase!=='cancel'&&usable&&!entry.drove){
        /* Le canal secondaire est un **doigt**, jamais une durée (décision 22) :
           son relâchement est un clic droit, que le contact ait glissé ou non. */
        if(entry.channel===PINCH_CHANNEL.SECONDARY)publish(out,I.CONTEXT,entry,at,{t:now});
        else if(entry.content.started&&entry.content.mode===CONTENT_MODE.SELECT)
          publish(out,I.SELECT,entry,at,{t:now});
        /* **Un contact qui a glissé n'est pas un clic**, même quand rien n'a
           suivi la main (zone refusée, cadre sorti du dessin) : `armed` est le
           glissement que le canal a décidé en cours de route, sur la course de
           la paume. C'est la seule moitié de `intent` qui soit sûre au
           relâchement — l'autre lit l'immobilité du bout de l'index, qui
           s'écarte justement du pouce à cet instant. Une main qui passe devant
           le visage en frôlant un pincement bouge : elle ne clique plus. */
        else if(!entry.content.started&&!entry.armed)publish(out,I.CLICK,entry,at,{t:now});
      }
      if(entry.drove)drove.add(String(entry.handTrackId));
      if(typeof d.onRelease==='function')
        try{d.onRelease(entry.handTrackId,entry.channel)}catch(_error){}
    }

    /* Le couple que deux captures forment, lu du contrat. Une main ne se couple
       pas à elle-même : `same_hand_twice` est un filet du contrat, pas un
       résultat à interpréter, donc on passe à la capture suivante. */
    function pairFor(list){
      const sorted=[...list].sort((a,b)=>(a.downAt-b.downAt)||(a.key<b.key?-1:1));
      const first=sorted[0]||null;
      if(!first)return {first:null,second:null,out:null};
      for(let i=1;i<sorted.length;i+=1){
        const out=C.combineCaptures(first.capture,sorted[i].capture);
        if(out.reason==='same_hand_twice')continue;
        return {first,second:sorted[i],out};
      }
      return {first,second:null,out:C.combineCaptures(first.capture,null)};
    }

    /* Le coin que chaque main tient quand deux mains attrapent le corps d'une
       fenêtre. Décidé **une fois** par couple, sur les paumes du moment, puis
       figé : relu à chaque image, deux mains qui se croisent échangeraient
       leurs côtés, la signature changerait et le cadre se rebaserait sous les
       doigts. Sans paume pour l'une des deux, rien — `manipulate` se
       suspendrait de toute façon. */
    function bodyGrip(first,second,palms){
      const pairKey=`${first.key}&${second.key}`;
      if(first.bodyGrip&&first.bodyGrip.pair===pairKey&&second.bodyGrip&&second.bodyGrip.pair===pairKey)
        return C.combineCaptures(first.bodyGrip.capture,second.bodyGrip.capture);
      const a=palms[String(first.handTrackId)],b=palms[String(second.handTrackId)];
      if(!a||!b)return null;
      const zones=a.x<=b.x
        ?[a.y<=b.y?'top_left':'bottom_left',a.y<=b.y?'bottom_right':'top_right']
        :[a.y<=b.y?'top_right':'bottom_right',a.y<=b.y?'bottom_left':'top_left'];
      const grip=(entry,zone)=>({pair:pairKey,capture:C.createCapture({handTrackId:entry.handTrackId,
        channel:entry.channel,state:'captured',objectId:entry.objectId,region:TARGET_REGION.CORNER,zone,t:entry.at})});
      first.bodyGrip=grip(first,zones[0]);
      second.bodyGrip=grip(second,zones[1]);
      return C.combineCaptures(first.bodyGrip.capture,second.bodyGrip.capture);
    }

    /* La signature d'un plan : le mode, les axes, et **qui tient quels côtés**.
       Elle change dès que l'attribution change — une main qui entre, une main
       qui se retire, un axe neutralisé — et c'est ce changement, et lui seul,
       qui déclenche le rebasage de la décision 19. */
    const signatureOf=(mode,axes,byHand)=>`${mode}|${axes.join('')}|`+
      Object.keys(byHand).sort().map(id=>`${id}:${byHand[id].sides.join('+')}`).join(',');

    function manipulate(objectId,mode,axes,byHand,entries,palms,now,out){
      const hands=Object.keys(byHand);
      const drivers=hands.filter(id=>palms[id]);
      /* **Toutes** les mains du couple, ou aucune. Une main que le suivi perd
         pendant une image garde sa capture (`lostGraceMs`), mais son côté n'est
         pas pour autant une ancre : laisser l'autre main tirer seule
         redimensionnerait le cadre de travers pendant le clignement, et
         publierait un événement pour une main qui n'a pas de paume. La
         manipulation **se suspend** — et, parce qu'elle s'est suspendue, elle se
         rebase à la reprise, juste en dessous.

         Un `if(!drivers.length)` vivait ici aussi : il ne pouvait plus rien
         trancher que cette égalité ne tranche déjà (aucune paume et aucune main
         est le même compte), et aucun test ne pouvait l'en distinguer. */
      if(drivers.length!==hands.length)return;
      const signature=signatureOf(mode,axes,byHand);
      let plan=plans.get(objectId);
      /* Rien ne bouge tant qu'aucune main tenant ce cadre n'a **glissé** : le
         seuil est celui de la Slice 04 (`dragSlopPx`, mesuré sur la paume), pas
         un nombre de plus. Sans lui, un clic sur un bord déplacerait le cadre
         d'un pixel — et **l'épinglerait** au passage, puisque toute géométrie de
         l'utilisateur épingle. C'est aussi ce qui garantit qu'une main ne
         redimensionne pas par accident. */
      const armed=entries.some(entry=>entry.armed&&byHand[String(entry.handTrackId)]);
      if(!plan&&!armed)return;
      if(!plan){
        const base=world&&typeof world.begin==='function'?world.begin(objectId):null;
        if(!base||!base.box){refuse(entries[0],'object_not_drawn');return}
        plan={signature:null,drivenFrame:null,representation:base.representation,lastEnd:'up',
          origin:{...base.box},start:{...base.box},box:{...base.box},anchorsPx:{},
          /* Les paumes **à la descente** des mains qui arment ce cadre *cette
             image-ci*. Elles ne servent qu'une fois — au tout premier ancrage,
             juste en dessous — et c'est ce qui fait que le cadre rattrape les
             vingt-six pixels du seuil au lieu de les perdre : le seuil décide
             *si* la main glisse, jamais *de combien*.

             La condition sur l'image compte autant que la paume. Un plan peut
             s'ouvrir longtemps après l'armement — la prise a d'abord été
             refusée (deux mains sur la même zone), la fenêtre n'était pas
             mesurable, l'objet n'était pas dessiné — et là il n'y a rien à
             rendre : la main a parcouru tout l'écran pendant le refus, et lui
             rendre cette course-là téléporterait le cadre. Ces plans-là
             commencent **où la main est**, comme les rebasages de la
             décision 19. */
          downPalms:{}};
        for(const entry of entries){
          const id=String(entry.handTrackId);
          if(byHand[id]&&entry.downPalm&&entry.armedFrame===frameIndex)
            plan.downPalms[id]={...entry.downPalm};
        }
        plans.set(objectId,plan);
      }
      /* Décision D3 : seules `capsule` et `window` se redimensionnent. Les zones
         n'existent pas ailleurs, donc ce refus est un filet — mais un filet qui
         se dit, plutôt qu'un redimensionnement sûr de lui sur une forme qui n'en
         a pas. */
      if(mode==='resize'&&!G.resizable(plan.representation)){refuse(entries[0],'frame_not_resizable');return}
      if(mode==='resize'){
        /* Deux mains ne gardent jamais le même côté : `combineCaptures` a déjà
           tranché (décisions 16 et 17), et un contrôle exhaustif des 64 couples
           de zones n'a trouvé aucune exception. Si cela arrivait quand même, ce
           serait le contrat qui aurait changé — mais un contrat qui change ne
           vaut pas la fin de la session : le refus **se dit et se saute**, comme
           partout ailleurs dans cette boucle d'images, au lieu de lancer une
           erreur hors de `update()`. Et il se lit sur l'attribution seule, avant
           le rebasage, pour que l'image suspendue reprenne sans saut. */
        const seen=new Set();
        for(const id of hands)for(const side of byHand[id].sides){
          if(seen.has(side)){refuse(entries[0],'side_held_twice');return}
          seen.add(side);
        }
      }
      /* **Décision 18 et la conversion.** La fenêtre de la scène est ce qui
         donne l'échelle pixels → unités ; sans elle `pxToUnits` retomberait à
         1:1, soit six fois trop de course pour le même geste. Une échelle qu'on
         ne connaît pas se **refuse** : un cadre qui ne bouge pas en le disant
         est réparable, un cadre qui part six fois trop loin ne l'est pas. */
      const vp=world&&typeof world.viewport==='function'?world.viewport():null;
      if(!vp||!(Number(vp.scale)>0)){refuse(entries[0],'viewport_unavailable');return}
      plan.mode=mode;
      /* **Décision 19, et son second déclencheur.** La signature dit *qui tient
         quoi* : elle attrape une main qui entre, une main qui se retire, un axe
         neutralisé, une main re-détectée sous une **autre** identité de piste.
         Elle ne peut pas dire « ce plan n'a pas tourné à l'image précédente » —
         or c'est exactement ce que laissent derrière elles toutes les
         suspensions : une prise refusée, une forme qui ne se redimensionne pas,
         une fenêtre non mesurable, et surtout une main que le suivi perd le
         temps d'un clignement puis retrouve **sous la même identité**, ailleurs.
         Sans ce second déclencheur, la course accumulée pendant la suspension
         s'appliquait d'un coup à la reprise : mesuré à 68 unités. */
      const resumed=plan.drivenFrame!==frameIndex-1;
      if(plan.signature!==signature||resumed){
        /* Premier ancrage : les paumes de la **descente**, pour que la course
           déjà parcourue sous le seuil soit rendue au cadre. Tous les autres :
           les paumes du moment, décision 19. */
        const from=plan.signature===null?{...palms,...plan.downPalms}:palms;
        const rebased=G.rebaseManipulation(plan.box,from);
        plan.signature=signature;plan.start=rebased.start;plan.anchorsPx=rebased.anchorsPx;
      }
      plan.drivenFrame=frameIndex;
      const sidesPx={};
      let deltaPx={dx:0,dy:0};
      /* Chaque conducteur a son ancre, et c'est un invariant, pas un espoir :
         toutes les mains du couple ont une paume (au-dessus), les ancres sont
         **reconstruites à partir des paumes** à chaque rebasage, et toute
         entrée ou sortie de main change la signature — donc rebase. Un
         `if(!anchor)continue` gardait ce point ; il ne pouvait plus se produire,
         et une ligne qu'aucun test ne peut atteindre n'est pas une ceinture. */
      for(const id of drivers){
        const anchor=plan.anchorsPx[id];
        const palm=palms[id];
        const dx=palm.x-anchor.x,dy=palm.y-anchor.y;
        if(mode==='resize'){
          for(const side of byHand[id].sides){
            const axis=C.SIDE_AXIS[side];
            if(axis===undefined)continue;
            sidesPx[side]=axis==='x'?dx:dy;
          }
        }else deltaPx={dx,dy};
      }
      /* La manipulation est **conduite** dès que le plan existe, qu'elle ait
         bougé d'une unité ou non : c'est elle qui tient la main, donc ni clic ni
         geste ne partent de là (décision 13). */
      for(const entry of entries)if(byHand[String(entry.handTrackId)]){
        entry.drove=true;drove.add(String(entry.handTrackId));
      }
      const box=G.manipulateBox({start:plan.start,representation:plan.representation,
        mode,axes,sidesPx,deltaPx,vp});
      if(G.sameBox(box,plan.box))return;
      plan.box=box;
      /* Le mode part avec la boîte : la page borne un déplacement et un
         redimensionnement différemment (un bloc qui glisse, des côtés qui
         s'arrêtent), et une boîte seule ne dit pas lequel des deux elle est. */
      if(world&&typeof world.preview==='function')world.preview(objectId,box,mode);
      for(const entry of entries){
        if(!byHand[String(entry.handTrackId)])continue;
        const palm=palms[String(entry.handTrackId)];
        publish(out,mode==='resize'?I.RESIZE:I.MOVE,entry,palm,{axes,t:now});
      }
    }

    /* Un plan se rend quand plus aucune main ne tient son cadre. Une fin par
       **annulation** (main perdue, veille, extinction) ne valide rien : c'est ce
       que fait déjà la souris sur `pointercancel`, et c'est la seule réponse
       honnête quand on ne sait plus où était la main. */
    function closePlan(objectId,plan,cancelled){
      plans.delete(objectId);
      if(!world)return;
      if(cancelled||G.sameBox(plan.box,plan.origin)){
        if(typeof world.cancel==='function')world.cancel(objectId);
        return;
      }
      if(typeof world.commit==='function')world.commit(objectId,plan.box,plan.mode||'move');
    }

    return {
      /* `{now, tokens, events, contacts, targets}` — les jetons de la Slice 03
         (position filtrée, ancre, **paume**), les événements et contacts de la
         Slice 04, les cibles figées de la Slice 05. */
      update(frame){
        const f=frame||{};
        const now=Number(f.now);
        if(!Number.isFinite(now))
          throw Object.assign(new Error('moteur d’interaction : horodatage inutilisable'),{code:'tracking_failed'});
        refused=[];drove=new Set();frameIndex+=1;
        const out=[];
        const palms={},aims={};
        for(const token of Array.isArray(f.tokens)?f.tokens:[]){
          const id=token&&token.id;
          if(id===undefined||id===null)continue;
          const px=Number(token.palmX),py=Number(token.palmY);
          const x=Number(token.x),y=Number(token.y);
          if(Number.isFinite(px)&&Number.isFinite(py))palms[String(id)]={x:px,y:py};
          else if(Number.isFinite(x)&&Number.isFinite(y))palms[String(id)]={x,y};
          if(Number.isFinite(x)&&Number.isFinite(y))aims[String(id)]={x,y};
        }
        const targets=new Map();
        for(const target of Array.isArray(f.targets)?f.targets:[])
          if(target)targets.set(keyOf(target.handTrackId,target.channel),target);
        /* L'intention vit dans les contacts, publiés à chaque image par la
           Slice 04 : c'est elle qui arme une manipulation et qui sépare un clic
           d'un glissement. */
        for(const contact of Array.isArray(f.contacts)?f.contacts:[]){
          const entry=captures.get(keyOf(contact&&contact.handTrackId,contact&&contact.channel));
          /* L'**image** de l'armement, et pas seulement le fait : c'est elle
             qui dit si un plan qui s'ouvre maintenant s'ouvre *parce que* le
             seuil vient d'être franchi — auquel cas la course déjà faite lui
             revient — ou bien plus tard, après un refus ou une suspension, où
             il n'y a rien à rendre et où rendre serait un saut. */
          if(entry&&contact.intent===PINCH_INTENT.DRAG){
            if(!entry.armed)entry.armedFrame=frameIndex;
            entry.armed=true;
          }
          /* **Le cadre ne suit plus une main qui s'ouvre** (22/09/2026). Le
             relâchement se confirme sur quelques images (`releaseFrames`,
             `releaseMs`), pendant lesquelles la paume bouge encore — la main
             s'ouvre et se retire : le cadre suivait cette paume brute et se
             posait à côté de là où on l'avait vu au moment de lâcher. La paume
             de la dernière image **pincée** vaut pour tout le temps de la
             confirmation — celle de la première image ouverte a déjà bougé ;
             si le pincement revient, la main reprend là où elle est. */
          if(entry){
            const hand=String(contact.handTrackId);
            if(contact.releasing){if(entry.pinchedPalm)palms[hand]=entry.pinchedPalm}
            else if(palms[hand])entry.pinchedPalm={...palms[hand]};
          }
        }
        for(const event of Array.isArray(f.events)?f.events:[]){
          if(!event)continue;
          const key=keyOf(event.handTrackId,event.channel);
          const point=Number.isFinite(Number(event.x))&&Number.isFinite(Number(event.y))
            ?{x:Number(event.x),y:Number(event.y)}:null;
          if(event.phase===PINCH_PHASE.DOWN){
            const held=captures.get(key);
            if(held)closeCapture(held,'cancel',point,now,out);
            const target=targets.get(key);
            /* Rien sous la main : il n'y a rien à tenir. Ce n'est pas un refus,
               c'est la normale (décision 3 : hors cible, pas de pointeur). */
            if(target){
              const opened=openCapture(event.handTrackId,event.channel,target,now);
              /* **Où la main visait à la descente** : l'ancre, figée avant que
                 les doigts ne se referment. C'est là qu'un clic doit tomber —
                 au relâchement, le point filtré suit l'index qui se rouvre et
                 n'est plus ce que l'utilisateur a visé. */
              if(opened&&point)opened.downPoint=point;
              /* **Où la paume était à la descente.** C'est de là que la course
                 d'un déplacement se compte, et non de l'instant où
                 `dragSlopPx` est franchi : entre les deux il y a vingt-six
                 pixels que la main a bien parcourus, et les ignorer laissait
                 le curseur devancer le cadre de cette distance-là pendant tout
                 le geste — puis le cadre se posait vingt-six pixels en arrière
                 de la main qui le lâchait. C'est ce que fait une souris : le
                 seuil décide *si* on glisse, jamais *de combien*. */
              const at=palms[String(event.handTrackId)];
              if(opened&&at)opened.downPalm={x:at.x,y:at.y};
            }else if(point&&(event.channel===undefined||event.channel===null
              ||String(event.channel)===PINCH_CHANNEL.PRIMARY)){
              /* **Décision 70 : la pression dans le vide.** Rien à tenir, donc
                 aucune capture — mais la descente se **dit**, comme un
                 `mousedown` sur le fond : c'est elle qui ferme un menu
                 contextuel ouvert. Primaire seulement (le secondaire est une
                 intention de clic droit) ; la page décide si « rien » est
                 vraiment vide (un refus pour ambiguïté ne l'est pas). */
              publish(out,I.EMPTY_PRESS,{handTrackId:event.handTrackId,channel:PINCH_CHANNEL.PRIMARY,
                objectId:null,target:null},point,{t:now});
            }
            continue;
          }
          const entry=captures.get(key);
          if(!entry)continue;
          entry.at=now;
          if(event.phase===PINCH_PHASE.UP)closeCapture(entry,'up',point,now,out);
          /* La perte donne un `cancel`, jamais un `up` : un `up` déclencherait
             l'action que l'arrêt vient d'interrompre. */
          else if(event.phase===PINCH_PHASE.CANCEL)closeCapture(entry,'cancel',null,now,out);
        }
        /* Filet : une capture dont la main a disparu sans que le canal ait
           publié son annulation ne survit pas à son identité. Même horloge
           qu'ailleurs, et comptée contre l'observation. */
        for(const entry of [...captures.values()]){
          if(palms[String(entry.handTrackId)])entry.at=now;
          else if(now-entry.at>o.lostGraceMs)closeCapture(entry,'cancel',null,now,out);
        }
        /* Les captures vivantes, par objet. Une capture sans `objectId` ne se
           couple à rien (décision 12 : deux éléments anonymes restent deux mains
           indépendantes), et le contrat le dit lui-même. */
        const byObject=new Map();
        for(const entry of captures.values()){
          const id=entry.objectId===null||entry.objectId===undefined?null:String(entry.objectId);
          const bucket=id===null?`@${entry.key}`:id;
          if(!byObject.has(bucket))byObject.set(bucket,[]);
          byObject.get(bucket).push(entry);
        }
        for(const [bucket,list] of byObject){
          const objectId=bucket.charAt(0)==='@'?null:bucket;
          if(objectId===null)continue;   // un élément anonyme ne se couple à rien
          const candidates=list.filter(frameCandidate);
          let pair=null;
          try{pair=pairFor(candidates)}
          catch(error){refuse(candidates[0]||list[0],(error&&error.code)||'barehands_capture_invalid');continue}
          if(!pair||!pair.first)continue;
          const verdict=pair.out||{mode:null,axes:[],byHand:{},reason:'missing_capture'};
          /* Une seule capture : la décision 10 pour une zone, la décision D3
             pour une étoile déplaçable seulement — et la **décision 8** pour le
             corps d'une capsule ou d'une fenêtre, qui reste du contenu. Le
             contrat ne parle que de couples ; la règle d'une capture seule est
             ici, et elle dit la même chose. */
          const single=entry=>{
            if(entry.capture.region===TARGET_REGION.BODY&&!movesByBody(entry))return;
            const id=String(entry.handTrackId);
            manipulate(objectId,'move',['x','y'],
              {[id]:{sides:[...C.zoneSides(entry.capture.zone)],axes:['x','y']}},
              [entry],palms,now,out);
          };
          if(verdict.mode==='resize'||verdict.mode==='move'){
            /* Décision 16/17 pour `resize`, décisions 10/14 pour `move` : les
               côtés et les mains viennent de `byHand`, jamais d'une seconde
               lecture des zones ici. */
            manipulate(objectId,verdict.mode,[...verdict.axes],verdict.byHand,
              candidates.filter(entry=>verdict.byHand[String(entry.handTrackId)]),
              palms,now,out);
          }else if(verdict.reason==='missing_capture'||verdict.reason==='same_hand_twice')single(pair.first);
          else if(verdict.reason==='both_captures_are_body'){
            /* Décision 8 : deux mains dans le contenu d'une fenêtre ne
               l'emportent pas. Chacune fait son interaction de contenu, plus
               bas — il n'y a donc rien à faire ici, et surtout pas un
               déplacement.

               **Sauf sur une étoile déplaçable seulement** (décision D3), où cet
               argument tombe : son corps n'est pas du contenu, c'est sa seule
               prise, et la boucle de contenu la saute elle aussi
               (`movesByBody`). Le résultat était alors un cadre figé, sans
               interaction et **sans un mot** — la main qui traînait l'étoile
               s'arrêtait net, ce qui est indiscernable d'une panne.

               Ce qui est choisi ici : la **première** main (la plus ancienne à
               la descente) continue de déplacer l'étoile, et la seconde se dit.
               Parce qu'une étoile `point` fait ~6 unités : deux mains dessus,
               c'est presque toujours la seconde qui arrive par accident sur un
               geste déjà en cours — et « attraper à deux mains et tirer » est la
               première chose qu'on essaie sur une forme dont on vient
               d'apprendre qu'elle ne se redimensionne pas. Punir le geste en
               cours pour l'arrivée de l'autre main serait la mauvaise moitié du
               choix ; geler n'apprend rien, le refus dit ce qui se passe. */
            if(movesByBody(pair.first)){
              single(pair.first);
              refuse(pair.second,'star_moves_with_one_hand');
            }else if(pair.first.target&&G.resizable(pair.first.target.representation)){
              /* **Deux mains dans une fenêtre l'attrapent** (25/09/2026, retour
                 utilisateur : « je n'arrive pas à attraper une fenêtre des deux
                 mains »). La décision 8 laissait chaque main à son contenu, et
                 les seules prises à deux mains étaient deux bandes de 14 px :
                 inatteignables pour deux mains qui tremblent (l'étape de
                 calibration « redimensionner » expirait). Chaque main prend
                 désormais le **coin de son côté** — gauche/droite et haut/bas
                 lus sur la position relative des deux paumes quand le couple
                 se forme, puis figés — et c'est `combineCaptures` qui en tire
                 le redimensionnement, comme pour deux coins visés. Deux coins
                 opposés : la fenêtre se tend entre les mains, s'élargit quand
                 elles s'écartent et suit quand elles bougent ensemble. */
              let grip=null;
              try{grip=bodyGrip(pair.first,pair.second,palms)}
              catch(error){refuse(pair.first,(error&&error.code)||'barehands_capture_invalid')}
              if(grip&&(grip.mode==='resize'||grip.mode==='move'))
                manipulate(objectId,grip.mode,[...grip.axes],grip.byHand,
                  [pair.first,pair.second],palms,now,out);
            }
          }else if(verdict.reason==='object_unidentified'||verdict.reason==='different_objects'){
            /* Décision 12. Inatteignable depuis ce seau — il porte un
               identifiant et ne groupe qu'un objet — mais si le contrat le
               disait, deux mains resteraient **indépendantes** : chacune sur son
               propre chemin, ce que fait déjà la suite. */
          }else refuse(pair.first,verdict.reason||'capture_conflict');
        }
        /* Un plan dont plus aucune main ne tient le cadre se rend : la dernière
           fin décide s'il se valide ou s'il s'annule. */
        for(const [objectId,plan] of [...plans]){
          const alive=[...captures.values()].some(entry=>entry.drove&&String(entry.objectId)===objectId);
          if(alive)continue;
          closePlan(objectId,plan,plan.lastEnd==='cancel');
        }
        /* Interaction de contenu (décision 8) : ce qui n'est pas un cadre. */
        for(const entry of captures.values()){
          if(entry.drove)continue;                              // cette main tient un cadre
          if(entry.capture.region!==TARGET_REGION.BODY)continue; // une zone n'est jamais du contenu
          /* Une étoile déplaçable seulement (décision D3) : son corps est sa
             seule prise, donc il ne devient jamais du contenu — même si le plan
             n'a pas pu s'ouvrir (objet sorti du dessin). Sinon un `pointerdown`
             partirait dessus et la page de scène le lirait comme un second
             déplacement, par un autre chemin. */
          if(movesByBody(entry))continue;
          if(entry.channel===PINCH_CHANNEL.SECONDARY)continue;   // un clic droit ne traîne rien
          const aim=aims[String(entry.handTrackId)];
          if(!aim)continue;
          if(!entry.armed){entry.content.lastX=aim.x;entry.content.lastY=aim.y;continue}
          if(!entry.content.started){
            entry.content.started=true;
            entry.content.lastX=aim.x;entry.content.lastY=aim.y;
            if(entry.content.mode===CONTENT_MODE.DRAG)
              publish(out,I.DRAG_START,entry,aim,{t:now,mode:entry.content.mode});
            continue;
          }
          const dx=aim.x-entry.content.lastX,dy=aim.y-entry.content.lastY;
          if(dx===0&&dy===0)continue;
          entry.content.lastX=aim.x;entry.content.lastY=aim.y;
          if(entry.content.mode===CONTENT_MODE.SCROLL)
            publish(out,I.SCROLL,entry,aim,{dx,dy,t:now,mode:entry.content.mode});
          else if(entry.content.mode===CONTENT_MODE.DRAG)
            publish(out,I.DRAG_MOVE,entry,aim,{t:now,mode:entry.content.mode});
        }
        /* Ce que l'image rend, et **rien de plus** : `manipulating` et `drove`
           étaient publiés ici aussi, en doublon de `drivenHands()` — deux
           lectures du même fait, de deux types différents (identités brutes
           d'un côté, chaînes de l'autre), et sans un seul lecteur. Le clic
           hérité lit `drivenHands()`, qui est la seule des trois à compter les
           mains qui viennent de relâcher. */
        return {interactions:out,refusals:refused,
          captures:[...new Set([...captures.values()].map(entry=>entry.handTrackId))]};
      },
      /* Arrêt volontaire (veille, extinction, perte du suivi) : tout est
         **annulé**, jamais relâché, et aucune géométrie n'est validée. */
      cancelAll(now){
        const out=[];
        refused=[];
        const at=Number(now)||0;
        for(const entry of [...captures.values()])closeCapture(entry,'cancel',null,at,out);
        for(const [objectId,plan] of [...plans])closePlan(objectId,plan,true);
        return out;
      },
      reset(){captures.clear();plans.clear();refused=[];drove=new Set()},
      capturedHands(){return [...new Set([...captures.values()].map(entry=>entry.handTrackId))]},
      /* Ce que le clic hérité consulte : les mains qui ont conduit un cadre
         pendant cette image, celles qui viennent de relâcher comprises. */
      drivenHands(){return [...new Set([...drove,...[...captures.values()].filter(entry=>entry.drove).map(entry=>String(entry.handTrackId))])]},
      refusals(){return refused},
      /* L'outil actif (décision 25). `toolCapability` **refuse** un nom
         inconnu : c'est une question sur une table, pas un schéma stocké, et
         l'appel arrive hors de la boucle d'images — un refus y est sûr. Les
         captures en cours ne sont pas relues : chacune a déjà décidé ce
         qu'elle voulait dire, et la changer en cours de geste ferait faire à
         la main l'inverse de ce qu'elle a commencé. */
      setTool(value){C.toolCapability(value);tool=String(value);return tool},
      tool(){return tool},
      plans(){return [...plans].map(([objectId,plan])=>({objectId,box:{...plan.box},
        signature:plan.signature,representation:plan.representation}))},
      size(){return captures.size},
    };
  }

  /* ------------------------------ Slice 07 : le cadre d'entraînement

     **Un bac à sable, et c'est tout ce qu'il est.** L'étape « Manipulation de
     fenêtre » de la calibration (décisions 29 et 30) doit faire manipuler un
     **vrai** cadre — pas un jouet qui imite le geste — par le vrai moteur
     d'interaction, avec la vraie résolution de cible, les vraies zones, le vrai
     `combineCaptures` et la vraie géométrie de scène. Une seule chose doit
     différer d'un cadre de la scène : **il n'est pas dans la scène**, ni avant,
     ni pendant, ni après.

     Ce module ne fait donc **aucune** géométrie. Il n'y a ici ni `manipulateBox`,
     ni `rebaseManipulation`, ni règle de taille minimale, ni non-inversion, ni
     appartenance de zone : tout cela vit dans `control_center_scene_interact.js`
     et dans `combineCaptures`, et c'est le moteur d'interaction — inchangé — qui
     les appelle. Ce qui vit ici est exactement ce que
     `window.JarvisScene.frames` fait pour un objet de la scène, et rien de
     plus : rendre le cadre qu'on saisit, afficher un aperçu, valider, annuler.

     **Les quatre portes sont celles de la scène, à l'identique** (`begin`,
     `preview`, `commit`, `cancel`), parce que le moteur ne doit pas savoir
     lequel des deux mondes il tient. La cinquième, `viewport`, est
     **déléguée** : l'échelle appartient à la scène et à elle seule. Elle n'est
     pas fabriquée ici, et c'est la moitié technique de la divergence D4 — un
     cadre d'entraînement calibré contre une échelle inventée ne calibrerait
     rien, donc scène éteinte, il n'y a pas d'entraînement (voir
     `STAGE_REASON.SCENE_UNAVAILABLE`).

     **`commit` ne va nulle part.** Sur un objet de la scène, il appelle
     `commitUserGeometry`, donc une commande part vers Core et la place est
     persistée. Ici il garde la boîte en mémoire, le temps de l'exercice, et la
     jette à `close()`. C'est la raison d'être du bac à sable, et un test le
     vérifie des deux côtés de la calibration.

     Ce que l'appelant lit : `drain()`, le journal de ce que le moteur a fait
     depuis la dernière lecture. Un **journal** et non un état courant, parce
     que la calibration n'échantillonne pas à la cadence des images : un état
     lu toutes les 500 ms raterait le relâchement, c'est-à-dire précisément le
     fait qui solde une sous-étape. Même leçon que `afterFrame` du tutoriel. */
  const PRACTICE_OBJECT_ID='barehands:practice-frame';
  /* La boîte de départ, en **unités de scène** : la taille par défaut d'une
     fenêtre (`DEFAULT_SIZE.window`), centrée sur l'origine. Elle passe quand
     même par `clampBox`, qui est le seul juge des bornes — recopier « elle
     tient dans la zone sûre » ici serait déjà une seconde règle. */
  const PRACTICE_BOX=Object.freeze({x:-32,y:-20,w:64,h:40});
  function createPracticeFrame(deps){
    const d=deps&&typeof deps==='object'?deps:{};
    const G=d.geometry;
    /* Les deux seules fonctions de géométrie que ce module appelle lui-même :
       borner la boîte de départ, et savoir si une boîte a bougé. Tout le reste
       du calcul appartient au moteur. Refusées absentes à la construction, comme
       partout ailleurs : une géométrie manquante se découvrirait sinon sur un
       cadre qui sort de la zone sûre devant l'utilisateur. */
    if(!G||typeof G.clampBox!=='function'||typeof G.sameBox!=='function')
      throw new RangeError('createPracticeFrame exige `geometry` (JarvisSceneInteract) : le cadre d’entraînement ne calcule aucune géométrie à lui — clampBox et sameBox sont les deux seules qu’il appelle, et les réécrire ici ferait diverger le bac à sable du vrai cadre qu’il doit imiter');
    /* **L'échelle est empruntée, jamais fabriquée** (divergence D4). Une
       fonction qui rendrait une fenêtre plausible quand la scène est éteinte
       ferait exactement le défaut que le contrat refuse. */
    if(typeof d.viewport!=='function')
      throw new RangeError('createPracticeFrame exige `viewport` : l’échelle pixels → unités appartient à la scène, et une échelle inventée ferait partir le cadre six fois trop loin — scène éteinte, il n’y a pas d’entraînement, pas un entraînement approximatif');
    const paint=typeof d.paint==='function'?d.paint:null;
    const objectId=String(d.objectId||PRACTICE_OBJECT_ID);
    const representation=String(d.representation||'window');
    const origin=G.clampBox({...PRACTICE_BOX,...(d.box&&typeof d.box==='object'?d.box:{})},representation);
    let box={...origin};
    /* La boîte **à la prise** : c'est elle, et non la boîte de départ, qui dit
       si un geste a déplacé ou redimensionné quelque chose. Un second geste ne
       se compare pas au premier. */
    let opened=null;
    /* **Ce geste a-t-il redimensionné ?** Deux mains ne s'ouvrent presque
       jamais sur la même image : la première qui lâche laisse une capture
       seule, que le moteur continue en `move` (décision 19), et c'est ce
       dernier mode qu'il passe à `commit`. Le mode du relâchement dit comment
       borner la **dernière** boîte, pas ce que le geste a fait : 6B voyait
       `move` sur un cadre qui venait de grandir, et attendait son `resize`
       jusqu'à l'échéance (« j'arrive à la redimensionner et le test marque
       échoué », 29/09/2026). Le cadre retient donc qu'il a reçu un aperçu
       `resize` depuis la prise. */
    let resized=false;
    let alive=true;
    let log=[];
    const record=(type,extra)=>{
      log.push(Object.freeze({type,box:{...box},...(extra||{})}));
      return log.length;
    };
    const show=()=>{if(paint)paint({...box},representation)};
    return {
      objectId,representation,
      box:()=>({...box}),
      origin:()=>({...origin}),
      /* Ce cadre est-il le nôtre ? La question que la façade `world` de la page
         pose **avant** d'appeler la scène : c'est elle qui garantit qu'aucune
         porte de `JarvisScene.frames` n'est traversée pour le cadre
         d'entraînement. */
      owns:id=>alive&&String(id)===objectId,
      /* Le monde du moteur d'interaction. Exactement la forme de
         `window.JarvisScene.frames` — le moteur ne doit pas pouvoir dire
         lequel des deux il tient. */
      world:Object.freeze({
        begin(id){
          if(!alive||String(id)!==objectId)return null;
          opened={...box};resized=false;
          record('begin');
          return {objectId,box:{...box},representation};
        },
        preview(id,next,mode){
          if(!alive||String(id)!==objectId||!next)return null;
          if(G.sameBox(next,box))return null;
          if(mode==='resize')resized=true;
          box={x:next.x,y:next.y,w:next.w,h:next.h};
          show();
          return record('preview');
        },
        /* **Le relâchement, et il ne part nulle part.** Sur un objet de la
           scène, cette porte envoie la géométrie à Core ; ici elle se contente
           de retenir ce que la main a fait, et de le dire. `moved`/`sized` sont
           lus contre la boîte **à la prise**, parce que c'est ce geste-ci que
           la sous-étape doit constater. */
        commit(id,next,mode){
          if(!alive||String(id)!==objectId)return null;
          const from=opened||{...box};
          if(next)box={x:next.x,y:next.y,w:next.w,h:next.h};
          const gesture=mode==='resize'||resized?'resize':'move';
          opened=null;resized=false;
          show();
          return record('commit',{mode:gesture,
            moved:box.x!==from.x||box.y!==from.y,
            sized:box.w!==from.w||box.h!==from.h,from:{...from}});
        },
        /* Main perdue, veille, extinction : le cadre revient où il était et
           rien n'est retenu — la même réponse que la scène. */
        cancel(id){
          if(!alive||String(id)!==objectId)return null;
          if(opened)box={...opened};
          opened=null;resized=false;
          show();
          return record('cancel');
        },
        /* Déléguée, et c'est le point. */
        viewport(){return d.viewport()},
      }),
      /* Ce que le moteur a fait depuis la dernière lecture, puis la page est
         tournée. Vider ici plutôt que laisser grandir : un journal qu'on ne
         vide pas ferait resoldre une sous-étape déjà soldée à la lecture
         suivante. */
      drain(){const out=log;log=[];return out},
      /* Peindre la position courante sans rien changer : c'est ce que
         l'ouverture de l'exercice demande. */
      show,
      /* **Démontage**, sur tous les chemins de sortie. Après lui, les quatre
         portes rendent `null` et `owns()` est faux : une image en retard ne
         peut pas ressusciter un cadre que l'utilisateur vient de quitter —
         même règle que `regions()` de la coque. */
      close(){
        if(!alive)return false;
        alive=false;opened=null;log=[];
        return true;
      },
      closed(){return !alive},
    };
  }

  /* ------------------------------------------------------------------
     Identité de main persistante (architecture §2).

     La latéralité ne fait pas une identité. Le traqueur la réétiquette d'une
     image à l'autre — une main vue de profil, deux mains qui se croisent, une
     paume qui se retourne — et l'expérience d'hier s'en servait de clé : les
     deux mains échangeaient leur jeton, leur pincement et leur `pointerId` au
     milieu d'un geste, sans que rien ne le dise. Le contrat l'écrit déjà : la
     latéralité est un indice, jamais l'identité.

     Ici l'identité vient de la **continuité spatiale**. Chaque image :

     1. chaque piste prédit où elle devrait être — dernière position plus
        vitesse, extrapolation bornée à `predictMs`, parce qu'au-delà on
        invente ;
     2. le coût d'un appariement est la distance prédiction ↔ détection **en
        paumes** (invariante à la distance à la caméra, comme le pincement et
        le C), et **rien d'autre** ;
     3. une distance au-delà de `matchRadiusPalms` n'est pas un appariement du
        tout ;
     4. on retient l'attribution de distance **totale** minimale, pas la
        meilleure paire d'abord : au croisement de deux mains, le glouton prend
        la paire la plus proche et impose la pire à l'autre ;
     5. la latéralité ne départage **qu'à distance totale égale**. Elle était
        une prime soustraite au coût jusqu'à cette reprise, et une prime
        soustraite est une clé déguisée : deux étiquettes qui basculent sur la
        même image — ce que fait MediaPipe quand deux mains se recouvrent —
        payaient l'échange `(d − prime) × 2` contre `0` pour l'appariement
        juste, si bien que **l'échange gagnait** sous `prime` paume de
        séparation (0,35, mesuré au millième près). Le pincement, la capture et
        le `pointerId` partaient alors à l'autre main, définitivement au-delà
        de ~330 ms, le temps que la vitesse des pistes se referme sur l'erreur.
        La latéralité est donc désormais une **clé secondaire** : elle ne peut
        rien renverser, seulement choisir entre deux géométries que rien ne
        sépare.

     Une détection sans piste ouvre une piste neuve, numérotée à partir de
     **0** — `0` est une identité, et le contrat le sait depuis sa reprise.
     Une piste sans détection survit `lostGraceMs` : un trou d'une image ne
     coûte pas l'identité, donc ne casse ni une capture ni un glissement en
     cours. Elle revient avec sa continuité retombée, parce qu'on *suppose*
     que c'est la même main. */

  /* Recherche exhaustive : `MAX_HANDS` vaut 2 et le contrat refuse la
     troisième main, donc l'arbre tient en quelques feuilles. Au-delà il
     faudrait un algorithme hongrois — plutôt que de laisser une factorielle
     grandir en silence le jour où `numHands` monte, l'image se refuse et le
     dit (`tracking_failed`), au lieu de faire ramer la boucle sans raison
     visible. */
  const ASSIGNMENT_LIMIT=4;
  /* Égalité de distance à la précision flottante près. Voir `assign` : ce
     n'est pas une bande de tolérance où la latéralité aurait le droit de
     renverser la géométrie, c'est la précision à laquelle deux sommes de
     flottants se lisent « la même ». */
  const MATCH_EPSILON=1e-9;

  function createHandTrackManager(overrides){
    const o=options(overrides);
    const settle=o.qualityWarmupFrames;
    const tracks=new Map();
    let nextId=0;

    /* Attribution de distance totale minimale. `null` = porte fermée ; ne pas
       apparier coûte `matchRadiusPalms`, si bien qu'un appariement dans la
       porte est toujours préféré à une piste neuve.

       **Trois clés, comparées dans cet ordre, et la première décide seule sauf
       égalité :**

       1. la somme des écarts, en paumes — la géométrie, et elle seule ;
       2. le nombre de **désaccords** de latéralité — l'indice. Une étiquette
          absente d'un côté ou de l'autre ne compte ni pour ni contre :
          l'absence d'indice n'est pas un indice contraire, même règle que le
          vote. Cette clé ne peut rien renverser, puisqu'elle n'est lue qu'à
          somme égale ;
       3. les écarts triés du plus grand au plus petit. À somme égale, on
          préfère l'attribution dont la pire paire est la moins mauvaise. Cette
          clé existe pour l'**ordre** : sans elle, deux attributions à somme et
          à latéralité égales étaient départagées par « la première trouvée »,
          c'est-à-dire par le rang des détections dans le tableau — l'identité
          dépendait alors de l'ordre où le traqueur rend ses mains, ce que le
          reste de cette section refuse explicitement. Les trois clés sont
          invariantes par permutation des détections.

       **Les coûts sont des distances, donc positifs ou nuls**, et c'est ce qui
       rend l'élagage légitime : un total partiel ne peut que croître, donc il
       minore le total final, et une branche déjà plus chère que la meilleure
       connue ne peut plus gagner. La prime soustraite d'avant cette reprise
       mettait les coûts dans [−0,35 ; 1,6] : le minorant tombait, et la
       recherche jetait des optimums — 670 attributions non minimales sur
       300 000 matrices 2×2 tirées au hasard, mesurées. L'élagage compare à
       `best.total + MATCH_EPSILON` et non à `best.total` : une branche à somme
       **égale** doit rester explorée, c'est là que les clés 2 et 3 travaillent.

       `MATCH_EPSILON` est une tolérance **numérique**, pas un réglage : 1e-9
       paume, treize ordres de grandeur sous la plus petite séparation que deux
       détections puissent avoir. Ce n'est pas une bande dans laquelle la
       latéralité aurait le droit de renverser la géométrie — c'est la
       précision à laquelle « la même distance » se lit sur des flottants. */
    function assign(costs,discords,detections,trackCount){
      const best={total:Infinity,discord:Infinity,gaps:null,pick:null};
      const current=new Array(detections).fill(-1);
      const used=new Array(trackCount).fill(false);
      const better=(total,discord,gaps)=>{
        if(total<best.total-MATCH_EPSILON)return true;
        if(total>best.total+MATCH_EPSILON)return false;
        if(discord!==best.discord)return discord<best.discord;
        for(let i=0;i<gaps.length;i+=1){
          if(gaps[i]<best.gaps[i]-MATCH_EPSILON)return true;
          if(gaps[i]>best.gaps[i]+MATCH_EPSILON)return false;
        }
        return false;
      };
      const gaps=[];
      (function walk(index,total,discord){
        if(total>best.total+MATCH_EPSILON)return;
        if(index===detections){
          const sorted=gaps.slice().sort((a,b)=>b-a);
          if(better(total,discord,sorted)){
            best.total=total;best.discord=discord;best.gaps=sorted;best.pick=current.slice();
          }
          return;
        }
        for(let t=0;t<trackCount;t+=1){
          if(used[t]||costs[index][t]===null)continue;
          used[t]=true;current[index]=t;gaps.push(costs[index][t]);
          walk(index+1,total+costs[index][t],discord+(discords[index][t]?1:0));
          gaps.pop();used[t]=false;
        }
        current[index]=-1;
        /* Ne pas apparier : la porte vaut son plein prix, et une piste neuve
           n'est ni un accord ni un désaccord de latéralité. */
        gaps.push(o.matchRadiusPalms);
        walk(index+1,total+o.matchRadiusPalms,discord);
        gaps.pop();
      })(0,0,0);
      return best.pick||new Array(detections).fill(-1);
    }

    /* La latéralité se vote, elle ne se lit pas image par image : une seule
       image contraire ne renverse pas une identité installée. Le gain est
       `1/qualityWarmupFrames` — ce dépôt appelle « installé » trois images
       consécutives, et il n'y a pas de raison que ce soit deux nombres.
       Une étiquette absente ne vote pas : l'absence d'indice n'est pas un
       indice contraire. */
    function vote(track,label,confidence){
      if(!label)return;
      const gain=clamp(confidence,0,1)/settle;
      if(label===track.handedness){track.vote=clamp(track.vote+gain,0,1);return}
      track.vote-=gain;
      if(track.vote<=0){track.handedness=label;track.vote=gain}
    }

    function advance(track,observation,at){
      const dt=Math.max(0,at-track.at);
      if(dt>0){
        const seconds=dt/1000;
        const vx=(observation.x-track.x)/seconds,vy=(observation.y-track.y)/seconds;
        track.vx+=(vx-track.vx)*o.trackVelocityBlend;
        track.vy+=(vy-track.vy)*o.trackVelocityBlend;
      }
      track.x=observation.x;track.y=observation.y;track.at=at;
      /* Revenue d'un trou : l'identité tient, la confiance non. Le compteur
         d'images consécutives repart, donc la qualité dit « devinée » le temps
         de le redevenir. */
      if(track.missed){track.seen=1;track.recovered=true;track.missed=false}
      else{track.seen+=1;track.recovered=false}
      vote(track,observation.handedness,observation.handednessConfidence);
    }

    return {
      /* `{hands:[{x,y,palm,handedness,handednessConfidence}], now, aspect}` →
         une entrée par main, dans le même ordre. Les positions sont en
         coordonnées d'image normalisées (0..1 par axe), `palm` déjà corrigée
         de l'aspect. Aucun indice MediaPipe n'arrive jusqu'ici. */
      update(frame){
        const f=frame||{};
        const at=Number(f.now);
        if(!Number.isFinite(at))
          throw Object.assign(new Error('suivi des mains : horodatage inutilisable'),{code:'tracking_failed'});
        const k=Number(f.aspect)>0?Number(f.aspect):1;
        const list=Array.isArray(f.hands)?f.hands:[];
        if(list.length>ASSIGNMENT_LIMIT)
          throw Object.assign(new Error(`suivi des mains : ${list.length} détections, au-delà de la recherche exhaustive (${ASSIGNMENT_LIMIT})`),
            {code:'tracking_failed'});
        /* Purge **avant** d'apparier, et non après. Purger après ne regarde
           que les images qu'on a reçues : une boucle arrêtée (onglet en
           arrière-plan, écran rabattu, caméra figée) ne purge rien, et la
           première image du retour retrouve une piste vieille de dix secondes
           encore posée là où la main était — ressuscitée, avec sa capture et
           son `pointerId`. Même leçon que la Slice 02 : la grâce se compte
           contre l'observation, pas contre le nombre d'appels. */
        for(const [id,track] of tracks)if(at-track.at>o.lostGraceMs)tracks.delete(id);
        const ids=[...tracks.keys()];
        const costs=[],discords=[];
        for(const observation of list){
          const palm=Number(observation&&observation.palm);
          const scale=Number.isFinite(palm)&&palm>1e-6?palm:1;
          const row=[],discord=[];
          for(const id of ids){
            const track=tracks.get(id);
            const horizon=Math.min(Math.max(0,at-track.at),o.predictMs)/1000;
            const gap=Math.hypot(
              ((track.x+track.vx*horizon)-observation.x)*k,
              (track.y+track.vy*horizon)-observation.y)/scale;
            /* La porte se juge sur la distance, et le coût **est** cette
               distance : la latéralité n'ouvre pas la porte et ne la ferme
               pas non plus, elle voyage à part (`discords`). */
            row.push(gap<=o.matchRadiusPalms?gap:null);
            discord.push(!!(observation.handedness&&track.handedness
              &&observation.handedness!==track.handedness));
          }
          costs.push(row);discords.push(discord);
        }
        const pick=assign(costs,discords,list.length,ids.length);
        const live=new Set();
        const out=list.map((observation,index)=>{
          const matched=pick[index]>=0;
          const id=matched?ids[pick[index]]:nextId++;
          if(matched)advance(tracks.get(id),observation,at);
          else tracks.set(id,{x:observation.x,y:observation.y,vx:0,vy:0,at,
            seen:1,missed:false,recovered:false,
            handedness:observation.handedness||'',vote:clamp(observation.handednessConfidence,0,1)/settle});
          const track=tracks.get(id);
          live.add(id);
          return Object.freeze({handTrackId:id,
            handedness:track.handedness||'unknown',handednessConfidence:track.vote,
            continuity:clamp(track.seen/settle,0,1),
            isNew:!matched,recovered:track.recovered,ageFrames:track.seen});
        });
        // Vue nulle part cette image : l'identité tient (la purge du début
        // décidera), la continuité non — c'est `advance` qui la fera retomber.
        for(const [id,track] of tracks)if(!live.has(id))track.missed=true;
        return out;
      },
      has(id){return tracks.has(id)},
      reset(){tracks.clear();nextId=0},
      size(){return tracks.size},
    };
  }

  /* Résultat du traqueur → jetons à afficher, clics à rejouer et identités
     stables. Pendant un pincement, le jeton se détache du bout de l'index —
     qui parcourt un demi-palme rien qu'en se refermant — et **suit la paume**
     depuis le point visé au moment où les doigts ont commencé à se rapprocher :
     le clic tombe sur ce qui était visé, et une main qui emporte un cadre
     emmène son curseur avec elle.

     C'était un **gel** : l'ancre était posée à l'entrée du pincement et ne
     bougeait plus jusqu'au relâchement. Le clic tombait bien, mais tout ce qui
     dure plus qu'un clic mentait à l'écran — un cadre tenu se déplaçait à la
     paume pendant que le curseur restait planté à l'endroit de la prise, puis
     sautait au relâchement, là où le doigt venait de rouvrir. L'utilisateur
     lisait ce saut comme « la fenêtre ne se pose pas où je l'ai lâchée ».
     L'ancre garde donc son point de **visée** et gagne son point de **main** :
     le jeton vaut `ancre + (paume − paume à l'ancrage)`, c'est-à-dire
     exactement le déplacement que la Slice 06 applique au cadre. Les deux
     bougent du même vecteur, donc ils ne se décollent jamais — et une main
     immobile ne bouge pas d'un pixel, puisque la paume ne se referme pas.

     Chaque jeton porte trois couples de coordonnées, et les trois servent :
     `rawX`/`rawY` ce que le traqueur a rendu, `filteredX`/`filteredY` la
     sortie du filtre, `x`/`y` le point d'affichage et de visée — le filtré,
     ou l'ancre reportée à la paume pendant un pincement. Sans les deux
     premiers, un filtre ne se règle pas et la calibration ne peut pas mesurer
     le tremblement (`jitterPx`) ; pendant un pincement, `x`/`y` ne dit plus
     rien du **bout du doigt**, mais il dit toujours où la main est allée. */
  /* Ce qu'un rapport de pincement peut perdre sans qu'on y lise une fermeture,
     en paumes. C'est le bruit d'une main posée, pas un réglage : au-dessus, le
     point de visée se figerait sur le tremblement ; en dessous de zéro il n'y a
     rien. Il vit ici parce qu'il ne décrit ni le moteur ni la main mais la
     lecture du signal, comme `filterResetMs` décrit un trou d'observation. */
  const AIM_SETTLE_RATIO=.02;

  function createHandTracker(overrides,deps){
    const o=options(overrides);
    const manager=createHandTrackManager(overrides);
    const hands=new Map();
    /* **Le détecteur de compatibilité lit les mêmes seuils que le moteur de
       pincement** (reprise QA de la Slice 04 adaptative, D4 : un seul chemin).
       Il décide l'état du jeton et **gèle l'ancre de visée** au début d'un
       pincement : sur les seuils d'usine, une main calibrée à 0,2 voyait son
       ancre figée à 0,28, avant que son vrai contact ne commence. Même
       question que `createPinchIntentEngine` (`handOverrides(latéralité,
       'primary')`), même règle de latéralité : la clé ne change pas pendant un
       contact. */
    const handOverrides=deps&&typeof deps.handOverrides==='function'?deps.handOverrides:null;
    const detectorOptions=handedness=>{
      const extra=handOverrides?handOverrides(handedness,PINCH_CHANNEL.PRIMARY):null;
      return extra&&typeof extra==='object'?{...live,...extra}:live;
    };
    /* Les surcharges **vivantes** du filtre et de l'immobilité (essai de la
       Slice 04 adaptative) : une main qui apparaît après un réglage le reçoit,
       celles déjà suivies le reçoivent par `configure`. */
    let live={...(overrides||{})};
    return {
      update(result,frame){
        const now=frame.now;
        const k=Number(frame.aspect)>0?Number(frame.aspect):1;
        const list=(result&&result.landmarks)||[];
        const observations=[],sources=[];
        const trackIds=list.map(()=>null);
        list.forEach((landmarks,index)=>{
          /* Même définition qu'ailleurs : une main qui ne donne pas ses quatre
             points ne porte pas de jeton — et, décision 7, ne réarme donc pas
             le retour en veille sous une définition plus large que celle du
             guetteur. Les deux se répondaient à un point d'écart. */
          if(!usableLandmarks(landmarks))return;
          const wrist=landmarks[LM.WRIST],middle=landmarks[LM.MIDDLE_MCP];
          observations.push({
            /* Le repère de l'association est le **centre de la paume**, pas le
               bout de l'index : l'index parcourt plusieurs paumes pendant un
               pincement, et une main qui pince se lirait comme une main qui
               saute — c'est-à-dire comme une autre main. */
            x:(wrist.x+middle.x)/2,y:(wrist.y+middle.y)/2,
            palm:distance(wrist,middle,k),
            handedness:handLabel(result,index),handednessConfidence:handScore(result,index),
          });
          sources.push({index,landmarks});
        });
        const assigned=manager.update({hands:observations,now,aspect:k});
        const tokens=[],clicks=[];
        assigned.forEach((entry,rank)=>{
          const {index,landmarks}=sources[rank];
          const id=entry.handTrackId;
          trackIds[index]=id;
          let hand=hands.get(id);
          const handedness=String(entry.handedness||'unknown');
          if(!hand){hand={detector:createPinchDetector(detectorOptions(handedness)),key:handedness,
            filter:createPointerFilter(live),
            still:createStillness(live),anchor:null,open:null,ratio:null};hands.set(id,hand)}
          else if(hand.key!==handedness&&hand.detector.state()==='open'){
            hand.key=handedness;hand.detector.configure(detectorOptions(handedness));
          }
          const motion=hand.filter.update(toScreen(landmarks[LM.INDEX_TIP],frame.viewport,o),now);
          const still=hand.still.update(motion.speedPxPerSec,now);
          const ratio=pinchRatio(landmarks,k);
          const pinch=hand.detector.update(ratio,now);
          /* Où la **main** est, par opposition à où elle vise : le centre de la
             paume, en pixels de la fenêtre. Même repère que l'association
             d'identité, et pour la même raison — il ne bouge pas parce qu'un
             doigt se referme. La Slice 04 y mesure le déplacement d'un contact,
             la Slice 06 le déplacement d'un cadre, et le jeton s'y reporte dès
             que les doigts se rapprochent. */
          const palm=toScreen(palmCenter(landmarks),frame.viewport,o);
          /* **L'ancre est le dernier point visé avant que les doigts ne
             commencent à se refermer**, et non le premier point que le
             détecteur appelle « pinching ». La nuance vaut une centaine de
             pixels, et elle est toute la différence entre un relâchement propre
             et un saut.

             Le détecteur ne bascule qu'une fois le rapport descendu sous son
             seuil de relâchement : à cet instant l'index est **déjà** à
             mi-chemin du pouce. Ancré là, le jeton portait la visée d'un doigt
             à demi replié — et, au relâchement, il revenait d'un bond à la
             posture ouverte, puisque c'est là que le doigt retourne. Le bond
             valait le repli, pas le geste, et c'est lui que l'on lit comme
             « la fenêtre ne se pose pas où je l'ai lâchée ».

             « Avant la fermeture » se lit sur le rapport de pincement
             lui-même : tant qu'il ne **descend** pas, la main pointe et le
             point de visée se met à jour ; dès qu'il descend, elle est en train
             de pincer et le dernier point tenu devient l'ancre. La tolérance
             est là pour le tremblement — un rapport qui oscille d'un
             centième de paume sur une main posée ne doit pas figer la visée. Et
             la boucle se referme d'elle-même : départ et arrivée sont la même
             posture de doigt, donc il n'y a plus rien à rattraper.

             Une main vue **déjà** en train de pincer n'a pas de point de visée
             d'avant : elle garde le comportement d'avant, qui est le seul
             disponible. */
          if(pinch.state==='open'){
            hand.anchor=null;
            const falling=Number.isFinite(ratio)&&Number.isFinite(hand.ratio)
              &&ratio<hand.ratio-AIM_SETTLE_RATIO;
            if(!falling||!hand.open)hand.open={x:motion.x,y:motion.y,palmX:palm.x,palmY:palm.y};
          }else if(!hand.anchor)
            hand.anchor=hand.open||{x:motion.x,y:motion.y,palmX:palm.x,palmY:palm.y};
          hand.ratio=ratio;
          /* L'ancre **se reporte**, elle ne gèle plus : le point de visée du
             moment où les doigts se sont rapprochés, plus ce que la paume a
             parcouru depuis. Le même vecteur que celui qui déplace le cadre
             (`manipulate`, ancres reconstruites sur `palms`), donc le curseur et
             ce qu'il tient ne se décollent pas d'un pixel. La paume est prise
             **brute**, comme celle que le moteur d'interaction reçoit : la
             filtrer ici et pas là remettrait un décalage entre les deux, plus
             petit mais de la même nature. */
          const aim=hand.anchor
            ?{x:hand.anchor.x+(palm.x-hand.anchor.palmX),y:hand.anchor.y+(palm.y-hand.anchor.palmY)}
            :motion;
          if(pinch.click)clicks.push({id,x:aim.x,y:aim.y});
          tokens.push({id,x:aim.x,y:aim.y,palmX:palm.x,palmY:palm.y,
            rawX:motion.rawX,rawY:motion.rawY,filteredX:motion.x,filteredY:motion.y,
            vxPxPerSec:motion.vxPxPerSec,vyPxPerSec:motion.vyPxPerSec,speedPxPerSec:motion.speedPxPerSec,
            stillness:still.stillness,stillMs:still.stillMs,
            quality:handQuality(landmarks,k,entry.continuity,overrides),
            handedness:entry.handedness,
            state:pinch.state,progress:pinch.progress,click:pinch.click,hover:false,t:now});
        });
        /* L'état par main vit exactement aussi longtemps que son identité :
           c'est le gestionnaire qui tient la grâce, un seul endroit plutôt que
           deux horloges qui se répondent à quelques millisecondes près. */
        for(const id of [...hands.keys()])if(!manager.has(id))hands.delete(id);
        /* `trackIds` est aligné sur `result.landmarks`, trous compris : c'est
           ce que `handFrameFromMediapipe(result,{trackIds})` attend pour
           imposer l'identité persistante au `HandFrame` neutre. */
        return {tokens,clicks,trackIds};
      },
      reset(){manager.reset();hands.clear()},
      size(){return hands.size},
      /* Réglage à chaud du filtre du jeton et de l'immobilité (`minCutoffHz`,
         `betaCutoff`, `stillSpeedPx`, `moveSpeedPx`) : revalidé en bloc par
         `options()` **avant** d'être gardé, puis porté à chaque main suivie. */
      configure(partial){
        const next={...live,...(partial||{})};
        const checked=options(next);
        live=next;Object.assign(o,checked);
        for(const hand of hands.values()){
          hand.filter.configure(live);hand.still.configure(live);
          hand.detector.configure(detectorOptions(hand.key));
        }
      },
      /* Ce que le filtre et l'immobilité lisent vraiment : le gabarit des
         mains à venir et, main par main, l'objet que chacune relit. */
      readback(){
        const pick=x=>Object.freeze({minCutoffHz:x.minCutoffHz,betaCutoff:x.betaCutoff,
          stillSpeedPx:x.stillSpeedPx,moveSpeedPx:x.moveSpeedPx});
        return Object.freeze({template:pick(o),tracks:Object.freeze([...hands.values()].map(hand=>
          Object.freeze({...pick(hand.filter.options()),stillSpeedPx:hand.still.options().stillSpeedPx,
            moveSpeedPx:hand.still.options().moveSpeedPx,handedness:hand.key,
            /* Les seuils du détecteur de compatibilité, pour les comparer à
               ceux du canal primaire de la même main. */
            detector:Object.freeze(Object.fromEntries(['pressRatio','releaseRatio','pressFrames','releaseFrames',
              'releaseMs','releaseDeltaRatio','releaseDoubtMaxMs'].map(key=>[key,hand.detector.options()[key]])))})))});
      },
    };
  }

  const MESSAGES=Object.freeze({
    off:{title:'Bare Hands éteint',detail:'Le mode test est désactivé.'},
    starting:{title:'Bare Hands démarre…',detail:'Chargement du suivi des mains et ouverture de la caméra.'},
    sleep:{title:'Bare Hands en veille',detail:'La caméra guette. Montrez votre posture de réveil (par défaut, un C du pouce et de l’index) et tenez une seconde pour activer.'},
    active:{title:'Bare Hands actif',detail:'Montrez une main à la caméra ; pincez pouce et index pour cliquer.'},
    woken:{title:'Bare Hands activé',detail:'Posture de réveil reconnue : l’interaction à mains nues est active.'},
    idle_sleep:{title:'Retour en veille',detail:'Aucune main vue depuis 30 secondes : interaction suspendue, caméra gardée pour le guetteur.'},
    disabled:{title:'Bare Hands arrêté',detail:'Mode test désactivé : caméra libérée, jetons retirés.'},
    camera_denied:{title:'Caméra refusée',detail:'Autorisez la caméra pour cette page dans le navigateur, puis réactivez l’interrupteur.'},
    camera_missing:{title:'Aucune caméra',detail:'Aucune webcam utilisable n’a été trouvée.'},
    camera_busy:{title:'Caméra indisponible',detail:'La webcam est occupée par une autre application ou ne répond pas.'},
    camera_ended:{title:'Caméra coupée',detail:'La webcam s’est arrêtée (débranchée ou coupée) : suivi arrêté.'},
    camera_unsupported:{title:'Caméra non prise en charge',detail:'Ce navigateur n’expose pas la caméra à cette page.'},
    assets_missing:{title:'Modèle introuvable',detail:'Les fichiers MediaPipe ne sont pas installés : lancez python scripts/bootstrap_third_party.py.'},
    webgl_unavailable:{title:'Accélération graphique indisponible',detail:'Le navigateur ne fournit pas WebGL, sans lequel le suivi des mains ne tourne pas : activez l’accélération graphique (chrome://settings/system), relancez le navigateur, puis vérifiez chrome://gpu.'},
    tracking_failed:{title:'Suivi interrompu',detail:'Le suivi des mains a échoué : caméra libérée.'},
    overlay_failed:{title:'Affichage interrompu',detail:'La surimpression des mains n’a pas pu se dessiner : suivi arrêté, caméra libérée.'},
    start_failed:{title:'Démarrage impossible',detail:'Le suivi des mains n’a pas pu démarrer.'},
  });

  /* **La place de Bare Hands dans cette page** (maestro-hands-welcome-open-pages, Slice 04b ; contrat :
     `docs/barehands-contracts.md` § 1 › Bare Hands dans l'édition produit). Le serveur la pose sur
     `<html data-barehands-surface>` (`barehands_test_mode.page_surface`) à chaque service de la page :
     - `product` : mode assistant, modèles installés — un geste du produit ; sa section ordinaire des Réglages est une
       surface produit, montrée même quand l'édition cache les surfaces de développement ;
     - `developer` : mode local — rien ne change (section ordinaire réservée au mode développeur d'une édition produit) ;
     - `unavailable` : mode assistant sans modèles — le cycle de vie se refuse **d'avance** et dit pourquoi, au lieu
       d'ouvrir la caméra pour échouer en `assets_missing`.
     Toute autre valeur (page lue telle quelle, marquage non remplacé) se lit `developer` : la page d'avant.
     `code` est celui de la capacité `barehands` du PA pour le même fait (contrat C3), `note` tient sur une ligne de
     la roue, `reason` est la phrase entière (nom accessible, infobulle, refus du contrôle du haut). */
  const PAGE_SURFACE=Object.freeze({PRODUCT:'product',DEVELOPER:'developer',UNAVAILABLE:'unavailable'});
  const PAGE_SURFACES=Object.freeze(Object.values(PAGE_SURFACE));
  const PAGE_OFFERS=Object.freeze({
    product:Object.freeze({surface:PAGE_SURFACE.PRODUCT,code:null,note:'',reason:''}),
    developer:Object.freeze({surface:PAGE_SURFACE.DEVELOPER,code:null,note:'',reason:''}),
    unavailable:Object.freeze({surface:PAGE_SURFACE.UNAVAILABLE,code:'barehands_assets_missing',note:'modèles absents',
      reason:'Les modèles de suivi des mains ne sont pas installés avec ce Maestro.'}),
  });
  function pageOffer(raw){
    return PAGE_OFFERS[PAGE_SURFACES.includes(raw)?raw:PAGE_SURFACE.DEVELOPER];
  }

  function classifyError(error){
    if(error&&typeof error.code==='string'&&MESSAGES[error.code])return error.code;
    const name=String((error&&error.name)||'');
    if(['NotAllowedError','PermissionDeniedError','SecurityError'].includes(name))return 'camera_denied';
    if(['NotFoundError','DevicesNotFoundError','OverconstrainedError'].includes(name))return 'camera_missing';
    if(['NotReadableError','TrackStartError','AbortError'].includes(name))return 'camera_busy';
    return 'start_failed';
  }

  /* États du contrôleur. Les trois noms du contrat (décision 4) plus les deux
     transitoires : `starting` (rien n'est encore acquis pour de bon) et
     `error` (tout a été rendu), qui se lisent `off` côté contrat.
     Ces chaînes doivent rester celles de `JarvisBarehandsContracts.LIFECYCLE`.
     Le bloc pur ne peut pas lire le contrat — les tests node le chargent
     seul — donc un test de parité refuse qu'elles divergent. */
  const STATE=Object.freeze({OFF:'off',STARTING:'starting',SLEEP:'sleep',ACTIVE:'active',ERROR:'error'});
  const STATES=Object.freeze(Object.keys(STATE).map(k=>STATE[k]));
  /* Deux lectures d'« allumé » qu'un seul `!== OFF` confondait, et qui ne
     recouvrent pas les mêmes états :

     - `isLiveState` — **Bare Hands fonctionne**. C'est ce qu'on annonce : une
       panne n'est pas un fonctionnement, un démarrage pas encore un. Miroir de
       `JarvisBarehandsContracts.LIVE_LIFECYCLES`, comme `STATE` l'est de
       `LIFECYCLE` et pour la même raison (le bloc pur est chargé seul par les
       tests node) ; le test de parité refuse qu'ils divergent.
     - `isEngagedState` — **quelque chose est tenu et doit être rendu** : la
       veille, l'interaction, mais aussi un démarrage encore en vol, dont
       l'annulation est précisément ce qui libère la caméra qui arrive. `ERROR`
       n'en est pas : il a déjà tout rendu avant d'être publié, et l'y mettre
       ferait repasser un arrêt subi pour un arrêt voulu. */
  const LIVE_STATES=Object.freeze([STATE.SLEEP,STATE.ACTIVE]);
  const isLiveState=value=>LIVE_STATES.includes(value);
  const isEngagedState=value=>isLiveState(value)||value===STATE.STARTING;

  /* Première main exploitable d'un résultat de traqueur, ou `null`. Celle
     qu'on peut **dessiner** : ses points sont là, donc on sait où la montrer. */
  function usableHand(result){
    for(const landmarks of (result&&result.landmarks)||[])
      if(usableLandmarks(landmarks))return landmarks;
    return null;
  }
  /* Première main qui **compte** (décision 7), ou `null`. C'est `usableHand`
     plus `usableQuality` — la même question qu'en interaction, posée avec la
     même définition, et c'est tout l'objet de cette fonction.

     Elle existe parce que la veille et l'interaction en avaient deux. Le
     minuteur d'ACTIVE se réarme sur `usableQuality`, le guetteur ne lisait que
     les points : un C tenu par une main de qualité 0,125 réveillait, ACTIVE la
     refusait aussitôt, et la session **cyclait sans fin** — actif, 30 s,
     veille, réveil une seconde plus tard, et ainsi de suite, en détruisant
     toutes les identités et en réallouant les fentes de pointeur à chaque
     tour, deux pastilles par cycle. C'est exactement la classe de défaut que
     cette Slice s'était donnée pour but de fermer, et le commentaire de
     `usableQuality` prétendait déjà qu'il n'existait qu'une définition.

     La continuité vaut 1 : en veille il n'y a **pas d'identité à mettre en
     doute** — aucun gestionnaire de pistes ne tourne, le guetteur ne suit rien
     d'une image à l'autre. Ce que la continuité mesure en interaction, le
     maintien d'une seconde du C le mesure ici, et mieux : cinq mesures
     consécutives de la même posture. Les trois autres témoins (échelle,
     cadrage, complétude) répondent image par image et s'appliquent tels quels.

     La main **refusée reste dessinée** : `watch()` la montre et la progression
     n'avance pas, comme un C imparfait. L'écran dit « je te vois » et l'anneau
     dit « ça ne prend pas » — RÈGLE ZÉRO —, au lieu de la faire disparaître. */
  function trustedHand(result,aspect,overrides){
    for(const landmarks of (result&&result.landmarks)||[])
      if(usableLandmarks(landmarks)
        &&usableQuality(handQuality(landmarks,aspect,1,overrides),overrides))return landmarks;
    return null;
  }

  /* ------------------------------------------------------------------
     **La main pilote Symphonia** (contrat C4 de maestro-hands-welcome-open-pages,
     Slice 04 ; `docs/barehands-contracts.md` § 18).

     L'interaction **routée** : ce que le contrôleur reçoit comme
     `deps.interaction`, posé devant la couche DOM de la page (`createInteraction`).
     Deux régimes, et un seul interrupteur, `route(cut)` :

     - **non coupé** (cible `control_center`, le défaut) : tout passe à la
       couche DOM, au mot près — c'est exactement le Bare Hands d'avant ;
     - **coupé** (cible `symphonia`) : la couche DOM ne reçoit **rien** — ni
       survol, donc aucun `elementFromPoint`, ni résolution de cible, ni
       capture, ni clic, ni événement synthétique. Le suivi, le pincement et
       l'intention de pointer, eux, tournent comme avant dans le contrôleur :
       ce n'est pas la main qui s'arrête, c'est la page qui cesse d'en être la
       cible. Couper vide la couche DOM une fois (`dom.clear()` : ce qui était
       tenu est **annulé**, jamais relâché), comme une mise en veille.

     Dans les deux régimes, chaque image d'interaction est remise au lecteur
     des images (`frames(fn)`, le module `control_center_barehands_remote.js`)
     avec ce que le moteur a décidé sur cette image : jetons (visée, intention
     de pointer, pression), événements et contacts du pincement, taille de la
     fenêtre. Rien n'est calculé ici pour lui : il reçoit les objets que le
     contrôleur a déjà produits. Un lecteur qui lève est journalisé et sauté —
     il ne doit pas arrêter le suivi (leçon des Slices 02 et 04). */
  function createInteractionRoute(deps){
    const d=deps||{};
    const dom=d.dom;
    if(!dom||typeof dom.hover!=='function'||typeof dom.clear!=='function')
      throw Object.assign(new TypeError('createInteractionRoute : une couche DOM avec hover() et clear() est requise'),
        {code:'barehands_route_dom_missing'});
    let cut=false,sink=null,sinkFailures=0;
    const call=(name,fallback,...args)=>typeof dom[name]==='function'?dom[name](...args):fallback;
    function publish(tokens){
      if(!sink)return;
      try{
        const semantics=typeof d.semantics==='function'?d.semantics():null;
        const pinch=(semantics&&semantics.pinch)||{events:[],contacts:[]};
        sink({now:typeof d.now==='function'?d.now():0,tokens,events:pinch.events||[],contacts:pinch.contacts||[],
          viewport:typeof d.viewport==='function'?d.viewport():{width:0,height:0},routed:cut});
      }catch(error){
        sinkFailures+=1;
        if(typeof d.log==='function'&&(sinkFailures===1||sinkFailures%600===0))
          d.log('warn','barehands.remote_frame_sink_failed',
            {error:String((error&&error.message)||error),failures:sinkFailures});
      }
    }
    return {
      hover(tokens){
        if(cut){for(const token of tokens||[])token.hover=false}
        else dom.hover(tokens);
        publish(tokens||[]);
      },
      takeClicks(){return cut?[]:call('takeClicks',[])},
      click(click){return cut?false:call('click',false,click)},
      refusal(){return cut?'':call('refusal','')},
      targets(){return cut?[]:call('targets',[])},
      captures(){return cut?[]:call('captures',[])},
      clear(){dom.clear()},
      /* Couper (`true`) ou rendre (`false`) la couche DOM. Rend l'état. */
      route(value){
        const next=value===true;
        if(next===cut)return cut;
        if(next)dom.clear();
        cut=next;
        return cut;
      },
      routed(){return cut},
      /* Le lecteur des images : sans argument, se relit (qui écoute ?). */
      frames(fn){
        if(fn===undefined)return !!sink;
        sink=typeof fn==='function'?fn:null;sinkFailures=0;
        return !!sink;
      },
    };
  }

  /* Cycle de vie OFF → SLEEP → ACTIVE (décisions 4, 5, 7).

     - **OFF** ne tient rien : modèle, flux caméra, vidéo, surimpression,
       survol et boucle d'images sont rendus par un seul chemin, `teardown`,
       que l'arrêt soit voulu ou subi. `generation` invalide un démarrage
       encore en vol quand on éteint entre-temps.
     - **SLEEP** garde la caméra et guette : une seule main, un seul score de
       posture, aucun survol, aucun clic, aucun jeton.
     - **ACTIVE** fait tourner le suivi complet et l'interaction.

     Allumer mène à SLEEP, jamais directement à ACTIVE : rien n'interagit tant
     que l'utilisateur n'a pas réveillé, d'un C tenu une seconde ou du bouton
     des entrées Bare Hands des Réglages. */
  const pickKeys=(o,keys)=>Object.freeze(Object.fromEntries(keys.map(key=>[key,o[key]])));
  const POINTING_READ_KEYS=Object.freeze(['pointingEnterScore','pointingExitScore','pointingEnterMs',
    'pointingExitMs','pointingMotionFloor']);
  function createController(deps){
    const o=options(deps.options);
    /* Surcharges vivantes du moteur : ce que `configure` a accumulé depuis la
       construction. Voir `configure` plus bas. */
    let liveOptions={...(deps.options||{})};
    const tracker=createHandTracker(deps.options,
      {handOverrides:typeof deps.handOverrides==='function'?deps.handOverrides:null});
    /* Le guetteur de réveil se **reconstruit** quand les réglages changent
       (`configure`) : le rejeu de la calibration (`wakeDetector()`) et le
       guetteur réel lisent ainsi la même source, les options vivantes. */
    let wake=createWakeDetector(deps.options);
    /* **L'intention de pointer** (Slice 03 adaptative, décision 46) : une
       machine pour l'interaction, une pour la veille. Elles ne partagent rien
       — une main qui visait avant la veille ne doit pas se réveiller en train
       de viser — et c'est le **dessin** qu'elles commandent, jamais le suivi :
       le traqueur, les pincements, les gestes et les captures lisent toutes
       les mains comme avant. */
    const pointing=createPointingIntent(deps.options);
    const watchIntent=createPointingIntent(deps.options);
    /* Les mains dont le curseur est **à l'écran**, pour ne dire
       `pointer_shown`/`pointer_hidden` qu'aux transitions. */
    let shownIds=new Set();
    /* La couture des événements de séance (`deps.onSessionEvent`), posée par
       la page pendant une calibration seulement : absente, rien n'est
       construit. Un consommateur qui lève ne coupe pas la boucle d'images. */
    function sessionEvents(events){
      if(typeof deps.onSessionEvent!=='function')return;
      for(const event of events){
        try{deps.onSessionEvent(event)}
        catch(error){if(typeof console!=='undefined')console.warn('[barehands] événement de séance refusé',error)}
      }
    }
    /* Plus rien de suivi (veille, extinction, reprise) : chaque intention
       établie se termine et chaque curseur affiché disparaît — **dit**, pour
       qu'aucun lecteur ne garde un curseur ouvert sur une main perdue. */
    function dropPointing(now){
      const at=Number(now)||0;
      const events=pointing.reset(at);
      for(const id of shownIds)events.push(Object.freeze({kind:POINTING_EVENT.HIDDEN,handTrackId:id,t:at,score:null}));
      shownIds=new Set();
      watchIntent.reset(at);
      sessionEvents(events);
    }
    /* Les deux moteurs de la Slice 04. Ils ne tournent qu'en ACTIVE : le budget
       d'images de la veille (5 inférences contre 60, mesuré) est un acquis de
       la Slice 02 et le travail sémantique n'y a rien à faire — la veille n'a
       qu'une question, la posture de réveil, et `createWakeDetector` y répond
       déjà. */
    const gestures=createGestureEngine(deps.options);
    const pinches=createPinchIntentEngine(deps.options,
      /* Le profil de calibration, s'il y en a un (Slice 08). Le contrôleur ne
         sait pas plus que le moteur ce qu'est un profil : il passe la question
         telle quelle. */
      {handOverrides:typeof deps.handOverrides==='function'?deps.handOverrides:null});
    let state=STATE.OFF,generation=0,landmarker=null,stream=null,video=null,frame=0,lastVideoTime=-1;
    /* Guetteur : dernière inférence de veille. Interaction : dernière image où
       une main exploitable a été vue, qui arme le retour en veille. */
    let lastWatchAt=-Infinity,lastHandAt=0;
    /* Dernier lot de traits de mouvement publié (Slice 03) : ce que
       `window.JarvisBarehands.diagnostics()` rend lisible sans caméra ni
       console, et ce que la calibration de la Slice 08 mesurera. Vidé partout
       où l'interaction s'arrête, pour qu'il ne survive jamais à ce qu'il
       décrit. */
    let features=[];
    /* Dernière sortie sémantique publiée (Slice 04), lisible sans caméra par
       `window.JarvisBarehands.gestures()`. Vidée partout où l'interaction
       s'arrête, pour la même raison que `features` : elle ne doit jamais
       survivre à ce qu'elle décrit. */
    let semantics={gestures:{events:[],suppressed:[],postures:[]},pinch:{events:[],contacts:[]}};
    const forgetSemantics=()=>{semantics={gestures:{events:[],suppressed:[],postures:[]},
      pinch:{events:[],contacts:[]}};pressedKeys=new Set()};
    /* Les contacts tenus à l'image précédente (`main|canal`) : un contact qui
       y entre est un appui, que la page fait entendre (`deps.onPress`, retour
       utilisateur du 28/09 : un clic ne se voit pas toujours). */
    let pressedKeys=new Set();
    function notePresses(){
      if(typeof deps.onPress!=='function')return;
      const now=new Set();
      for(const contact of semantics.pinch.contacts||[]){
        if(!contact||contact.state!=='pressed')continue;
        const key=`${String(contact.handTrackId)}|${contact.channel}`;
        now.add(key);
        if(!pressedKeys.has(key))
          try{deps.onPress(contact.channel)}
          catch(error){console.warn('[barehands] son de clic en échec',error)}
      }
      pressedKeys=now;
    }
    /* Tout contact en cours est **annulé**, jamais relâché : un `up` ferait
       partir l'action que l'arrêt vient justement d'interrompre. */
    function dropContacts(now){
      const cancelled=pinches.cancelAll(Number(now)||0);
      gestures.reset();
      forgetSemantics();
      return cancelled;
    }

    function emit(code,error){
      const message=MESSAGES[code]||MESSAGES.start_failed;
      if(typeof deps.onStatus==='function')deps.onStatus({state,code,title:message.title,message:message.detail,error:error||null});
    }
    function stopStream(value){
      if(!value||typeof value.getTracks!=='function')return;
      for(const track of value.getTracks()){try{track.stop()}catch(_error){}}
    }
    function teardown(){
      if(frame){deps.cancelFrame(frame);frame=0}
      stopStream(stream);stream=null;
      if(video){try{video.dispose()}catch(_error){}video=null}
      if(landmarker){try{landmarker.close()}catch(_error){}landmarker=null}
      try{deps.interaction.clear()}catch(_error){}
      try{deps.overlay.unmount()}catch(_error){}
      tracker.reset();wake.reset();lastVideoTime=-1;lastWatchAt=-Infinity;lastHandAt=0;features=[];
      dropContacts(0);dropPointing(0);
    }
    function fail(error,code){
      generation+=1;teardown();state=STATE.ERROR;emit(code||classifyError(error),error);
    }
    const aspect=()=>(video&&video.width&&video.height)?video.width/video.height:4/3;
    /* La surimpression n'est pas le suivi. `teardown` enveloppe chaque appel
       sorti d'ici parce qu'on rend déjà tout ; les transitions, elles, le
       laissaient nu, et un anneau qui lève se lisait « suivi interrompu :
       caméra libérée » ou « démarrage impossible » — une cause inventée à la
       place de la vraie. Le code voyage avec l'erreur et `classifyError` le
       reconnaît : la panne d'affichage se dit sous son nom. */
    function paintWatch(value){
      try{deps.overlay.watch(value)}
      catch(error){
        throw Object.assign(new Error(`surimpression : ${(error&&error.message)||error}`),
          {code:'overlay_failed',cause:error});
      }
    }
    /* SLEEP → ACTIVE et ACTIVE → SLEEP. La caméra, le modèle et la vidéo ne
       bougent pas : seules l'interaction et la surimpression changent de
       régime, et tout compteur repart de zéro pour que le réveil suivant ne
       parte pas d'un reste. */
    function toActive(code){
      wake.reset();tracker.reset();lastVideoTime=-1;lastHandAt=deps.now();features=[];dropContacts(deps.now());
      dropPointing(deps.now());
      state=STATE.ACTIVE;emit(code||'active');
      paintWatch(null);
    }
    function toSleep(code){
      tracker.reset();wake.reset();lastVideoTime=-1;lastWatchAt=-Infinity;features=[];dropContacts(deps.now());
      dropPointing(deps.now());
      try{deps.interaction.clear()}catch(_error){}
      state=STATE.SLEEP;emit(code||'sleep');
      paintWatch({present:false,progress:0,x:0,y:0});
    }
    /* Guetteur de veille. Budget d'images : le coût n'est pas la boucle mais
       l'inférence MediaPipe (plusieurs millisecondes par image). On ne la
       lance qu'une fois par `wakeIntervalMs` — 5 images/s, soit ~12 fois moins
       qu'à 60 Hz — et c'est assez : la seconde de maintien du C y laisse cinq
       intervalles, au-delà du minimum qu'il faut pour distinguer une posture
       tenue d'un passage de main. Entre deux inférences, le rappel
       d'animation ne fait qu'une comparaison d'horodatage. Le reste du travail
       d'ACTIVE — jetons, lissage, survol, clics — n'est pas exécuté du tout. */
    function watch(now){
      /* **Calibration en cours : on ne dort pas** (reprise QA de la Slice 07
         adaptative). Bare Hands éteint puis rallumé pendant un parcours
         repart en veille ; la calibration a besoin de mains vivantes, donc le
         moteur se réveille de lui-même tant que `keepAwake` dit vrai. */
      if(keptAwake()){toActive('woken');return}
      if(now-lastWatchAt<o.wakeIntervalMs)return;
      lastWatchAt=now;
      const time=video.currentTime();
      /* Horloge vidéo figée : aucune image nouvelle à lire. Ce n'est pas une
         posture tenue, c'est une **absence d'observation**, et elle se déclare
         telle quelle plutôt que de sortir en silence — sinon l'anneau reste
         figé sur une progression que plus rien n'alimente, et le guetteur ne
         voit pas passer le gel. Le détecteur la traite comme une perte : au
         bout de `wakeGraceMs` la progression retombe, à l'écran comme dedans.
         Deux mécanismes se recouvrent ici, à dessein : celui-ci voit une
         caméra figée, la borne de `createWakeDetector` voit une boucle
         d'images arrêtée (onglet en arrière-plan, écran rabattu), et aucun des
         deux ne peut se bloquer de la même façon que l'autre. */
      if(time===lastVideoTime){
        const stalled=wake.update(null,now);
        paintWatch({present:false,progress:stalled.progress,x:0,y:0});
        return;
      }
      lastVideoTime=time;
      const result=landmarker.detectForVideo(video.element,now);
      /* Deux questions, deux réponses, et c'est voulu : `seen` est la main
         qu'on **voit**, `counts` celle qui **compte** (décision 7, même
         définition qu'en interaction — voir `trustedHand`). Réveiller sur une
         main pas crue ferait cycler la session entre veille et interaction ;
         elle n'est signalée que si elle forme le C (anneau pâle, plus bas).
         Le score tenu est la **posture du réveil** (`wakePostureScore`) : le
         C composé du repli des trois autres doigts, lu sur les options
         vivantes. Le budget d'images ne bouge pas : une inférence par
         `wakeIntervalMs`, plus une mesure de qualité qui ne coûte qu'une
         boucle. */
      const seen=usableHand(result);
      const counts=trustedHand(result,aspect(),deps.options);
      const score=counts?wakePostureScore(counts,aspect(),liveOptions):null;
      const out=wake.update(score,now);
      /* **Décision 46 : la veille ne dessine rien pour un mouvement
         ordinaire.** L'anneau n'apparaît qu'une fois l'intention de réveil
         commencée — la posture de réveil (le C, celle qui fait avancer
         l'anneau) au-dessus de `pointingEnterScore` — et s'efface quand elle
         se perd. **Et dès que le maintien a progressé** : rien ne doit se
         passer en silence, quels que soient les réglages (reprise QA : sous
         `wakeScore` 0,3 et `pointingEnterScore` 0,9, la veille réveillait sans
         anneau). La veille ne mesure pas l'immobilité (une inférence toutes
         les `wakeIntervalMs`), le score est donc la posture seule.

         Une main vue mais **pas crue** qui forme le C ne fait pas avancer
         l'anneau — sa posture ne compte pas — mais elle n'est pas ignorée
         non plus : un anneau pâle, immobile, et la pastille qui dit
         « rapprochez la main ». Une main simplement vue, sans C, ne dessine
         rien. */
      const intent=watchIntent.update({now,hands:seen?[{handTrackId:WATCH_HAND,
        posture:score===null?0:score,stillness:null,quality:counts?null:0,engaged:false}]:[]});
      const wanting=intent.hands.some(hand=>hand.state!==POINTING_STATE.NONE);
      const seenScore=seen&&!counts?wakePostureScore(seen,aspect(),liveOptions):null;
      const doubtful=seenScore!==null&&seenScore>=o.pointingEnterScore;
      const at=seen?toScreen(seen[LM.INDEX_TIP],deps.viewport(),o):null;
      paintWatch({present:!!seen&&(wanting||out.progress>0||doubtful),doubtful,
        progress:out.progress,x:at?at.x:0,y:at?at.y:0});
      if(out.wake)toActive('woken');
    }
    /* Interaction complète. Le retour en veille est jugé avant de lire la
       vidéo : une caméra figée doit rendormir, pas rester active pour
       toujours (décision 7). */
    /* **Tenu éveillé** (Slice 07 adaptative, décision 58 bis — report des
       Slices 03 et 06) : pendant une calibration, les écrans de lecture et
       de revue se lisent mains posées, et trente secondes sans main
       renvoyaient le moteur en veille au milieu du parcours. La page pose
       `deps.keepAwake` le temps de la calibration seulement ; tant qu'il dit
       vrai, le minuteur de veille est réarmé à chaque image — il repart donc
       de zéro à la fin du parcours, au lieu de tomber aussitôt. Une lecture
       qui lève se dit et vaut « non » : la veille ordinaire reprend. */
    function keptAwake(){
      if(typeof deps.keepAwake!=='function')return false;
      try{return deps.keepAwake()===true}
      catch(error){console.warn('[barehands] keep_awake_unreadable',error);return false}
    }
    function interact(now,mine){
      if(keptAwake())lastHandAt=now;
      else if(now-lastHandAt>=o.sleepTimeoutMs){toSleep('idle_sleep');return}
      const time=video.currentTime();
      if(time===lastVideoTime)return;
      lastVideoTime=time;
      const result=landmarker.detectForVideo(video.element,now);
      const out=tracker.update(result,{viewport:deps.viewport(),aspect:aspect(),now});
      /* Décision 7 : « une main exploitable ». La Slice 02 a dû l'approximer
         en « une main quelconque », faute de qualité à lire — une main à
         moitié hors cadre, ou une ombre que le traqueur devine, gardait donc
         l'interaction éveillée pour toujours. La qualité existe désormais : le
         minuteur se réarme sur une main en laquelle on a confiance. La
         pastille compte les mains crues et les autres (« 1/2 ») : l'écran dit
         « je te vois mais je ne te crois pas », plutôt que de laisser la
         session s'endormir sans prévenir (RÈGLE ZÉRO). Le jeton, lui, ne se
         dessine que sous intention de pointer (décision 46) — pâle si le
         suivi de cette main se dégrade. */
      if(out.tokens.some(token=>usableQuality(token.quality,deps.options)))lastHandAt=now;
      /* Slice 04 : le geste et le pincement se lisent sur la **même image** que
         les jetons, et sur les traits que la Slice 03 publie — jamais sur une
         dérivée recalculée ici. `x`/`y` du jeton est l'ancre de visée pendant
         un pincement et ne dit plus rien de la main : les deux positions
         voyagent donc séparément jusqu'au moteur, qui sait laquelle sert à
         quoi. `captured` est la couture de la Slice 06, vide tant que les
         captures n'existent pas. */
      const byId=new Map(out.tokens.map(token=>[String(token.id),token]));
      const observed=[];
      /* Les points 3D de chaque main, alignés sur `result.landmarks` comme
         `trackIds`. Le moteur de pincement en tire un veto de profondeur
         (`worldVetoRatio`) ; la couture de mesure, les rapports tracés. */
      const worldById=new Map();
      const worlds=(result&&result.worldLandmarks)||[];
      ((result&&result.landmarks)||[]).forEach((landmarks,index)=>{
        const id=out.trackIds[index];
        const token=id===null||id===undefined?null:byId.get(String(id));
        if(!token)return;
        if(Array.isArray(worlds[index]))worldById.set(String(id),worlds[index]);
        /* **La latéralité du jeton voyage jusqu'au moteur de pincement**
           (Slice 04 adaptative, correctif de conduite). Sans elle, le moteur
           résolvait toute piste sous `unknown` : les seuils calibrés des
           seaux `left`/`right` — ceux que la calibration écrit — n'atteignaient
           jamais une main réelle, et le profil se disait appliqué. */
        observed.push({handTrackId:id,handedness:token.handedness||'unknown',
          landmarks,worldLandmarks:worldById.get(String(id))||null,
          x:token.filteredX,y:token.filteredY,anchorX:token.x,anchorY:token.y,
          palmX:token.palmX,palmY:token.palmY,
          stillness:token.stillness,quality:token.quality});
      });
      const held=typeof deps.captures==='function'?deps.captures():[];
      semantics={
        gestures:gestures.update({hands:observed,now,aspect:aspect(),captured:held}),
        pinch:pinches.update({hands:observed,now,aspect:aspect()}),
      };
      notePresses();
      /* **Le jeton dit ce que le moteur de clic a décidé** (retour utilisateur
         du 28/09 : « il donne l'impression de cliquer et le clic ne part
         pas »). Pointillé, plein et anneau suivaient le détecteur hérité du
         suivi, qui lit le rapport brut : ni confiance de canal, ni rejet du
         poing, ni seuils de la main calibrée. Ils suivent maintenant le canal
         primaire du moteur d'intention — celui dont l'appui fait le son et
         dont le relâchement fait le clic. Une main que le moteur ne croit pas
         en train de pincer ne se dessine plus en train de pincer. */
      const primaryOf=new Map();
      for(const contact of semantics.pinch.contacts||[])
        if(contact&&contact.channel===PINCH_CHANNEL.PRIMARY)primaryOf.set(String(contact.handTrackId),contact);
      for(const token of out.tokens){
        const contact=primaryOf.get(String(token.id));
        token.state=contact?contact.state:'open';
        token.progress=contact&&Number.isFinite(contact.progress)?contact.progress:0;
      }
      /* **Décision 46 : l'intention de pointer, lue sur la même image.** Une
         main qui pince (contact en approche ou tenu) ou qui tient une capture
         est **engagée** : elle pointe d'office, parce qu'un geste en cours
         doit se voir. Les autres doivent montrer une posture de visée. Le
         résultat ne retire **rien** au suivi : il annote les jetons (`intent`,
         `pointing`, `shown`), que la surimpression lit pour dessiner ou non,
         et que le survol lit pour allumer ou non un bord de fenêtre. */
      const engaged=new Set((held||[]).map(String));
      for(const contact of semantics.pinch.contacts||[])
        if(contact&&(contact.state==='pinching'||contact.state==='pressed'))engaged.add(String(contact.handTrackId));
      const landmarksOf=new Map(observed.map(hand=>[String(hand.handTrackId),hand.landmarks]));
      const intent=pointing.update({now,hands:out.tokens.map(token=>({handTrackId:token.id,
        posture:pointingPostureScore(landmarksOf.get(String(token.id)),aspect(),liveOptions),
        hold:pointingPostureScore(landmarksOf.get(String(token.id)),aspect(),liveOptions,true),
        stillness:token.stillness,quality:token.quality,engaged:engaged.has(String(token.id))}))});
      const intentOf=new Map(intent.hands.map(hand=>[String(hand.handTrackId),hand]));
      const wasShown=new Set([...shownIds].map(String));
      const nowShown=new Set();
      const events=intent.events.slice();
      for(const token of out.tokens){
        const read=intentOf.get(String(token.id));
        token.intent=read?read.state:POINTING_STATE.NONE;
        token.pointingScore=read?read.score:0;
        token.pointing=!!read&&read.pointing;
        token.shown=token.pointing;
        if(!token.shown)continue;
        nowShown.add(token.id);
        if(!wasShown.has(String(token.id)))
          events.push(Object.freeze({kind:POINTING_EVENT.SHOWN,handTrackId:token.id,t:now,score:token.pointingScore}));
      }
      const stillShown=new Set([...nowShown].map(String));
      for(const id of shownIds)
        if(!stillShown.has(String(id)))
          events.push(Object.freeze({kind:POINTING_EVENT.HIDDEN,handTrackId:id,t:now,score:null}));
      shownIds=nowShown;
      sessionEvents(events);
      deps.interaction.hover(out.tokens);
      /* Les clics décidés pendant ce survol : lus avant de peindre, pour que
         l'anneau de clic s'allume sur l'image même où le clic part, et livrés
         à la fin de l'image (voir plus bas). */
      const clicks=typeof deps.interaction.takeClicks==='function'?deps.interaction.takeClicks():[];
      const clickedIds=new Set(clicks.map(click=>String(click.id)));
      for(const token of out.tokens)token.clicked=clickedIds.has(String(token.id));
      /* RÈGLE ZÉRO. Un geste étouffé pendant une manipulation (contrat § 4)
         partait dans `suppressed` et n'arrivait nulle part : à l'écran, une
         main qui insiste sans effet, et rien pour dire que c'est voulu. La
         raison du premier étouffement de l'image remonte donc à la
         surimpression, telle quelle. */
      /* Et ce que la Slice 06 a **refusé** de manipuler (deux mains sur la même
         prise, axes neutralisés, objet sorti du dessin) : même ligne, même
         raison. Un geste étouffé passe devant — il est plus rare et plus
         surprenant. Lu après `hover`, donc c'est bien le refus de cette image. */
      const muted=semantics.gestures.suppressed;
      const refused=typeof deps.interaction.refusal==='function'?deps.interaction.refusal():'';
      deps.overlay.render(out.tokens,muted.length?muted[0].reason:refused);
      // Traits du dernier instant, pour la calibration et les diagnostics
      // (architecture §12) : lus après le survol, donc `hover` y est juste.
      features=out.tokens;
      /* **La couture de la calibration (Slice 08), et la décision 32 en
         structure.** Le parcours ne reçoit jamais de points : il reçoit, par
         main, un enregistrement de **scalaires** construit ici. Il ne peut donc
         pas persister une image, un point ni une vidéo — non parce qu'on le lui
         interdit, parce qu'il n'en a jamais eu. La promesse est tenue par ce
         qui traverse la couture, pas par la discipline de ce qui est derrière.

         Rien n'est calculé tant que personne n'écoute : hors calibration le
         budget d'images est exactement celui d'avant. */
      if(typeof deps.onMeasure==='function'&&observed.length){
        const k=aspect();
        const samples=[];
        /* La confiance **que le moteur a réellement appliquée** à chaque canal
           (marge entre canaux × ouverture de la main), lue sur sa sortie de
           cette image plutôt que recalculée : un second calcul ici divergerait
           en silence de celui qui décide. */
        const confidenceOf=new Map();
        for(const contact of (semantics.pinch&&semantics.pinch.contacts)||[])
          confidenceOf.set(`${String(contact.handTrackId)}|${contact.channel}`,
            contact.ratio===null?null:contact.confidence);
        const confidence=(id,channel)=>{
          const value=confidenceOf.get(`${String(id)}|${channel}`);
          return value===undefined?null:value;
        };
        /* Ce que le moteur a **décidé** pour cette main à cette image (Slice 03
           adaptative) : contact tenu par canal, cible résolue. C'est ce que
           l'exercice « bouger sans cliquer » compte — le vrai moteur, pas une
           copie du détecteur. Des booléens : la décision 32 tient. */
        const pressedOf=new Set();
        for(const contact of (semantics.pinch&&semantics.pinch.contacts)||[])
          if(contact&&contact.state==='pressed')pressedOf.add(`${String(contact.handTrackId)}|${contact.channel}`);
        const targetedOf=new Set();
        if(typeof deps.interaction.targets==='function')
          for(const target of deps.interaction.targets()||[])
            if(target&&target.handTrackId!==undefined&&target.handTrackId!==null)targetedOf.add(String(target.handTrackId));
        for(const hand of observed){
          const token=byId.get(String(hand.handTrackId));
          const posture=handPosture(hand.landmarks,k,deps.options);
          const tip=hand.landmarks[LM.INDEX_TIP];
          samples.push({
            handTrackId:hand.handTrackId,
            handedness:String((token&&token.handedness)||'unknown'),
            t:now,
            /* Les deux rapports de pincement, la posture en C et la fermeture :
               tout ce dont les étapes ont besoin, déjà réduit à des nombres. */
            primaryRatio:pinchRatioFor(hand.landmarks,k,PINCH_CHANNEL.PRIMARY),
            secondaryRatio:pinchRatioFor(hand.landmarks,k,PINCH_CHANNEL.SECONDARY),
            /* Ce que le moteur a cru de ces rapports, et les mêmes rapports
               lus en 3D : de quoi comparer, sur une vraie séance, projection
               et profondeur — et savoir si un faux contact passait la porte de
               confiance ou non. */
            /* La clé sous laquelle le moteur de pincement a résolu les
               surcharges de cette piste (`trackHandedness`) : le rejeu de la
               calibration rejoue **ces** options-là, pas celles que la
               latéralité du jeton désignerait. */
            pinchHandedness:pinches.trackHandedness(hand.handTrackId),
            primaryConfidence:confidence(hand.handTrackId,PINCH_CHANNEL.PRIMARY),
            secondaryConfidence:confidence(hand.handTrackId,PINCH_CHANNEL.SECONDARY),
            primaryWorldRatio:worldPinchRatioFor(worldById.get(String(hand.handTrackId)),PINCH_CHANNEL.PRIMARY),
            secondaryWorldRatio:worldPinchRatioFor(worldById.get(String(hand.handTrackId)),PINCH_CHANNEL.SECONDARY),
            /* Options vivantes, comme `wakePose` : un essai sur la bande du C
               (`wakeGapMin`, 28/09/2026) doit se voir dans ce que l'étape lit. */
            cPose:cPoseScore(hand.landmarks,k,liveOptions),
            /* La posture **du réveil** (C composé du repli des trois autres
               doigts, options vivantes) : ce que la veille tiendrait. Le
               rejeu de l'exercice négatif et l'étape du C la lisent. */
            wakePose:wakePostureScore(hand.landmarks,k,liveOptions),
            /* La portée des trois autres doigts (paumes) : l'étape du C dit
               de combien leur repli manque. */
            foldPalms:otherFingersReach(hand.landmarks,k,liveOptions),
            /* Les six distances de la posture (paumes, 30/09/2026) : ce que
               l'étape « Posture de réveil » relève comme gabarit. Des
               scalaires : la décision 32 tient. */
            ...wakeSignatureFields(hand.landmarks,k),
            closure:handClosure(hand.landmarks,k,deps.options),
            gapPalms:posture?posture.gapPalms:null,
            indexReachPalms:posture&&posture.reach?posture.reach.index:null,
            /* La paume en coordonnées normalisées de l'image : c'est elle qui
               convertit une mesure en paumes vers la fraction d'image que le
               profil persiste (`travelSlopNorm`). */
            palmNorm:posture?posture.palmPalms:null,
            // Position de la main dans l'**image**, 0..1, comme `reachNorm`.
            xNorm:tip&&Number.isFinite(tip.x)?tip.x:null,
            yNorm:tip&&Number.isFinite(tip.y)?tip.y:null,
            /* Brut contre filtré : c'est **là** que se lit le tremblement, et
               jamais sur `x`/`y` du jeton, qui se fige sur l'ancre pendant un
               pincement et ne dit alors plus rien de la main. */
            rawX:token?token.rawX:null,rawY:token?token.rawY:null,
            filteredX:token?token.filteredX:null,filteredY:token?token.filteredY:null,
            /* Le jeton **tel qu'il est dessiné** (l'ancre, figée pendant le
               pincement) : c'est lui que l'utilisateur pose sur un point à
               viser, et c'est donc lui que la visée de la calibration juge. */
            pointerX:token?token.x:null,pointerY:token?token.y:null,
            palmX:hand.palmX,palmY:hand.palmY,
            quality:hand.quality,stillness:hand.stillness,
            speedPxPerSec:token?token.speedPxPerSec:null,
            /* L'intention de pointer et ce que l'écran en a fait (décision 46),
               puis les décisions du moteur : ce qui est faux pendant un
               exercice négatif se lit ici. */
            pointingScore:token&&Number.isFinite(token.pointingScore)?token.pointingScore:null,
            pointing:!!(token&&token.pointing),
            pointerShown:!!(token&&token.shown),
            pressed:pressedOf.has(`${String(hand.handTrackId)}|${PINCH_CHANNEL.PRIMARY}`),
            secondaryPressed:pressedOf.has(`${String(hand.handTrackId)}|${PINCH_CHANNEL.SECONDARY}`),
            targeted:targetedOf.has(String(hand.handTrackId)),
          });
        }
        deps.onMeasure({now,aspect:k,viewport:deps.viewport(),hands:samples});
      }
      /* **Le clic vient du moteur d'intention, et de lui seul.** Le détecteur
         hérité (`out.clicks`) cliquait à l'**entrée** du contact, sur le
         rapport brut : ni qualité de suivi, ni rejet du poing, ni marge entre
         canaux — deux images d'un pouce qui frôle l'index devant le visage
         suffisaient. Il reste mesuré, jamais livré. Le clic part désormais au
         **relâchement** d'une capture qui n'a rien déplacé (`closeCapture`),
         rangé par l'adaptateur pendant le survol et livré ici, après l'image,
         pour qu'un clic qui éteint Bare Hands n'interrompe pas une image à
         moitié traitée. */
      for(const click of clicks){
        deps.interaction.click(click);
        if(mine!==generation)return;  // le clic a éteint le mode test
      }
    }
    function tick(){
      frame=0;
      if(state!==STATE.SLEEP&&state!==STATE.ACTIVE)return;
      const mine=generation;
      try{
        const now=deps.now();
        if(state===STATE.SLEEP)watch(now);else interact(now,mine);
      /* Une erreur qui porte son propre code le garde : la surimpression
         n'est pas la caméra, et `tracking_failed` lui inventerait une cause.
         Sans code connu, l'image qui a levé est bien le suivi. */
      }catch(error){fail(error,(error&&MESSAGES[error.code])?error.code:'tracking_failed');return}
      if(mine===generation&&(state===STATE.SLEEP||state===STATE.ACTIVE))frame=deps.requestFrame(tick);
    }
    /* **Un démarrage en vol se partage** (Slice 04 de maestro-hands-welcome-open-pages).
       `enable()` rendait `starting` tout de suite à qui l'appelait pendant un
       démarrage, donc `activate()` — la voix, la capacité `barehands` du PA —
       arrivé juste après l'interrupteur maître trouvait encore `starting`,
       n'avait rien à réveiller, et le canal de commandes répondait « état off
       au lieu de active » pour une activation qui aboutissait une seconde plus
       tard. Le démarrage en cours est donc rendu à tous ceux qui le demandent ;
       `activate()` réveille dès qu'il a tenu. Un démarrage annulé (extinction)
       rend son état, et un démarrage suivant repart de zéro.

       La promesse partagée est posée **avant** que `start()` ne s'exécute :
       son début est synchrone (`STARTING`, `emit('starting')`, donc toute la
       couture de cycle de vie), et un abonné qui rappellerait `enable()` à cet
       instant doit recevoir ce démarrage-là, pas en lancer un second. */
    let startup=null;
    function enable(){
      if(state===STATE.SLEEP||state===STATE.ACTIVE)return Promise.resolve(state);
      if(state===STATE.STARTING)return startup||Promise.resolve(state);
      let settle=null;
      const running=new Promise(resolve=>{settle=resolve});
      startup=running;
      /* `start()` ne rejette pas (il rattrape et publie `error`) ; une levée
         inattendue rend quand même l'état, jamais une promesse pendante. */
      start().then(settle,()=>settle(state)).finally(()=>{if(startup===running)startup=null});
      return running;
    }
    async function start(){
      const mine=++generation;
      state=STATE.STARTING;emit('starting');
      try{
        if(typeof deps.getUserMedia!=='function')throw Object.assign(new Error('getUserMedia indisponible'),{code:'camera_unsupported'});
        const loaded=await deps.createLandmarker();
        if(mine!==generation){try{loaded.close()}catch(_error){}return state}
        landmarker=loaded;
        const opened=await deps.getUserMedia({audio:false,video:{facingMode:'user',width:{ideal:640},height:{ideal:480}}});
        if(mine!==generation){stopStream(opened);return state}
        stream=opened;
        const attached=await deps.attachVideo(opened);
        if(mine!==generation){try{attached.dispose()}catch(_error){}return state}
        video=attached;
        for(const track of (opened.getVideoTracks?opened.getVideoTracks():[])){
          if(typeof track.addEventListener==='function')track.addEventListener('ended',()=>{if(mine===generation)fail(null,'camera_ended')});
        }
        deps.overlay.mount();
        /* Allumer, c'est guetter : l'interaction attend un réveil explicite. */
        toSleep('sleep');
        frame=deps.requestFrame(tick);
      }catch(error){if(mine===generation)fail(error)}
      return state;
    }
    /* Réveil volontaire (bouton, plus tard la voix) : depuis OFF il allume
       d'abord, ce qui peut échouer — l'état rendu le dit. */
    async function activate(){
      if(state===STATE.ACTIVE)return state;
      if(state!==STATE.SLEEP)await enable();
      if(state===STATE.SLEEP)toActive('active');
      return state;
    }
    /* Mise en veille volontaire : la caméra reste ouverte, le guetteur reprend. */
    function sleep(){
      if(state===STATE.ACTIVE)toSleep('sleep');
      return state;
    }
    function disable(){
      /* « Bare Hands arrêté — caméra libérée » ne vaut que si quelque chose
         était tenu. Depuis ERROR, ce toast écrasait « Caméra refusée » par une
         phrase fausse, et la cause réelle disparaissait de l'écran — c'est ce
         qu'`isEngagedState` exclut, et c'était tout l'objet du correctif.
         `isLiveState` en excluait un second, sans raison : **STARTING**.
         Décocher l'interrupteur pendant l'invite de permission annule un
         démarrage en vol — le cas que `isEngagedState` existe pour nommer — et
         n'émettait alors aucun toast du tout (`off` n'est pas notifié). Or la
         caméra est rendue de façon **asynchrone** ici : `track.stop()` n'arrive
         qu'une fois `getUserMedia` résolu. Sans un mot à l'écran, l'utilisateur
         annule et n'a aucune confirmation que la webcam s'est éteinte
         (RÈGLE ZÉRO). Une annulation est un arrêt voulu : elle se dit. */
      const wasOn=isEngagedState(state);
      generation+=1;teardown();state=STATE.OFF;
      emit(wasOn?'disabled':'off');
      return state;
    }
    /* **Slice 07 : les réglages atteignent le moteur.** `sleepTimeoutMs` était
       exposé, normalisé, persisté — et inerte, parce que le contrôleur ne
       lisait que la constante. Le voici branché, avec la seule forme qui ne
       mente pas : `options()` revalide **tous** les invariants de paire à
       chaque écriture, donc un réglage dangereux se refuse là où il arrive,
       pas à la prochaine construction. Un refus ici ne casse rien : l'appelant
       (l'écran) l'attrape et le dit, et le moteur garde ce qu'il avait.

       Ce qui n'est **pas** reconfigurable à chaud, et pourquoi : le
       gestionnaire d'identité de piste (`createHandTrackManager`) tient un
       état par main construit sur ses seuils d'association ; les rejouer en
       pleine session ferait sauter les identités — la panne que la Slice 03 a
       passé une reprise à fermer. Aucune clé d'essai n'y touche. Le filtre du
       jeton, l'immobilité et le détecteur de compatibilité, eux, se
       reconfigurent **en place** depuis la Slice 04 adaptative
       (`tracker.configure`) : ils gardent leur état et changent seulement de
       seuils. Le guetteur de réveil, lui, **se reconstruit** quand un de ses propres
       réglages change (Slice 03 adaptative, reprise QA) : il ne tient qu'un
       maintien, et le rejeu de la calibration doit lire la même source. Les
       machines d'intention et les scores de posture lisent les options
       vivantes. */
    function configure(partial){
      /* Les surcharges s'**accumulent**. Repartir de `deps.options` à chaque
         appel perdrait le réglage précédent dès que deux d'entre eux ne
         voyagent pas ensemble, et le second aurait l'air d'avoir défait le
         premier. `options()` lève **avant** qu'on garde quoi que ce soit : un
         réglage refusé ne laisse pas le moteur à moitié changé. */
      const merged={...liveOptions,...(partial||{})};
      const previous={...o};
      const next=options(merged);
      liveOptions=merged;
      Object.assign(o,next);
      pinches.configure(merged);
      tracker.configure(merged);
      pointing.configure(merged);watchIntent.configure(merged);
      /* Seulement si un réglage **du guetteur** change : un maintien en cours
         est alors perdu (une progression gagnée sous d'autres seuils ne vaut
         rien sous les nouveaux) ; tout autre réglage le laisse tenir. */
      if(WAKE_KEYS.some(key=>previous[key]!==o[key]))wake=createWakeDetector(merged);
      return {sleepTimeoutMs:o.sleepTimeoutMs,clickSlopPx:o.clickSlopPx,dragSlopPx:o.dragSlopPx};
    }
    /* Ce que le moteur applique **vraiment**, en lecture seule. Sans elle, un
       réglage porté jusqu'ici ne se distingue pas d'un réglage enregistré et
       jamais transmis : `configure` ne rend ses valeurs qu'à celui qui écrit,
       donc personne — ni l'écran, ni un test, ni la console — ne pouvait
       relire le moteur sans le reconfigurer au passage. Les trois que la
       Slice 07 pilote, plus les deux durées de cycle de vie qui participent
       aux mêmes paires dangereuses. */
      const readOptions=()=>Object.freeze({sleepTimeoutMs:o.sleepTimeoutMs,
      clickSlopPx:o.clickSlopPx,dragSlopPx:o.dragSlopPx,
      wakeHoldMs:o.wakeHoldMs,wakeIntervalMs:o.wakeIntervalMs,
      /* Ce que le **profil** applique, par main : sans cette ligne, « profil
         enregistré » et « profil appliqué » n'étaient pas distinguables, ce qui
         est exactement la panne que `options()` a été ajouté pour empêcher à la
         Slice 07 — et un profil par main est plus invisible encore, puisque
         rien à l'écran ne le montre. */
      hands:Object.freeze({
        left:pinches.handOptionsFor('left'),
        right:pinches.handOptionsFor('right'),
        unknown:pinches.handOptionsFor('unknown'),
      }),
      /* **Chaque réglage d'essai, relu chez celui qui le lit** (Slice 04
         adaptative) : le pincement dans ses canaux (gabarit par latéralité et
         mains suivies), le filtre et l'immobilité dans le traqueur, l'intention
         de pointer dans ses deux machines, le réveil et le repli des doigts
         dans les options vivantes que le guetteur et les postures lisent. Un
         reçu d'essai ne cite que ces valeurs-là — jamais celles qu'on a
         demandées. */
      readback:Object.freeze({
        pinch:pinches.readback(),
        tracking:tracker.readback(),
        pointing:Object.freeze({interaction:pickKeys(pointing.options(),POINTING_READ_KEYS),
          watch:pickKeys(watchIntent.options(),POINTING_READ_KEYS)}),
        /* Le guetteur **vivant** et les options du contrôleur (qui arment le
           minuteur de veille et reconstruisent le guetteur) : deux lectures,
           comparées par `readTrialValue`. */
        wake:Object.freeze({controller:pickKeys(o,['wakeHoldMs','wakeScore']),
          watcher:pickKeys(wake.options(),['wakeHoldMs','wakeScore'])}),
        /* `wakeGapMin` (28/09/2026) : le plancher du C, lu par la posture du
           réveil et l'étape du C sur ces mêmes options vivantes. */
        posture:pickKeys(options(liveOptions),['pointingFoldStartPalms','pointingFoldEndPalms','wakeGapMin']),
      })});
    return {enable,activate,sleep,disable,state:()=>state,features:()=>features,configure,
      options:readOptions,
      /* Sortie sémantique du dernier instant : ce que la Slice 05 dessinera et
         ce que la Slice 06 liera à des actions. Vide hors interaction. */
      semantics:()=>semantics,
      /* Ce qu'un canal de pincement de cette main reçoit (voir
         `channelOptionsFor`) : la couture du rejeu de la calibration. */
      pinchChannelOptions:(handedness,channel)=>pinches.channelOptionsFor(handedness,channel),
      /* L'intention de pointer de chaque main suivie, lue sans caméra
         (décision 46). Vide hors interaction. */
      pointing:()=>pointing.snapshot(),
      /* Un guetteur de réveil neuf, avec les options vivantes du moteur : la
         calibration le rejoue sur ses exemples négatifs pour compter les
         réveils qu'une main ordinaire aurait déclenchés (Slice 03
         adaptative), exactement comme elle rejoue le canal de pincement. */
      wakeDetector:()=>createWakeDetector(liveOptions),
      /* La bande du réveil **effective** — réglages rangés et essai en cours
         compris —, en lecture seule : l'étape du C de la calibration juge le
         C de l'utilisateur contre elle, pas contre les défauts d'usine
         (retour du 28/09/2026 : un essai `wakeScore` 0,4 ne changeait rien à
         l'étape, qui jugeait encore contre 0,5). */
      wakeOptions:()=>pickKeys(options(liveOptions),WAKE_BAND_KEYS),
      tick};
  }

  /* ------------------------------------------------------------------
     Profil d'essai (tâche adaptative, Slice 04 ; § 17, décision 48).

     **Trois couches, un seul chemin.** Le moteur ne reçoit plus ses réglages
     de cinq endroits (`applyToEngine`, `applyProfile`, `handOverrides`,
     `travelSlopFor`, le curseur) mais d'une seule fonction pure :

       enregistré (réglages v2 + profil v3)  ⊕  delta d'essai de la séance
                                         →  valeurs effectives du moteur

     `composeEffective` rend les trois couches **séparées et lisibles**
     (`layers.saved`, `layers.trial`, `layers.effective`) et ce que chaque
     lecteur doit recevoir (`engine` pour `controller.configure`, `hands` pour
     `handOverrides`, `interaction` pour la résolution de cible). La page n'a
     plus d'autre façon d'appliquer quoi que ce soit.

     **Préséance, par clé — et par main et par canal pour les seuils :**
     essai > valeur rangée (profil : seuils de la main, `tuning`, puis
     `travelSlopNorm`) > réglage (`sensitivity`, `assistance`) > défaut du
     moteur. Un essai de `pressRatio` n'est donc plus masqué par le seuil
     calibré d'une main (constat de la Slice 01) : il s'applique à **toutes**
     les mains, et c'est ce que sa relecture vérifie.

     **Les tolérances clic / glissement** se composent ici et nulle part
     ailleurs (décision 48, § c) :
       - base = `tuning` (rangée à sensibilité 1) sinon `travelSlopNorm ×
         largeur` sinon le défaut ; le glissement non réglé garde le rapport
         d'usine au clic **mesuré** (défaut dérivé, plus un verrou : chacune se
         règle seule) ;
       - effective = base ÷ `sensitivity`, **bornée** dans les bornes d'essai
         (3 – 48 / 6 – 104 px) : aucune combinaison enregistrée ne peut sortir
         de ce qu'un essai sait représenter, donc aucun essai n'est refusé
         parce que la base l'était (QA : 107 / 233 px) ;
       - un essai fixe la valeur **effective** telle quelle (ni divisée, ni
         bornée : il est déjà validé) ;
       - l'invariant `clickSlopPx ≤ dragSlopPx` du moteur est tenu : un
         glissement rangé plus court qu'un clic mesuré est relevé au clic, et
         la note le dit. */
  const SLOP_KEYS=Object.freeze(['clickSlopPx','dragSlopPx']);
  /* Les clés de cible rangées : lues par le résolveur, pas par le contrôleur
     (`configureTargets`). Règle d'extension de la décision 48 : une clé de
     cible de plus s'ajoute ici, et nulle part ailleurs sur ce chemin. */
  const TARGET_TRIAL_KEYS=Object.freeze(['targetZonePx','targetZoneHoldPx','targetSwitchPx','targetAmbiguityMax','targetHoldRatio']);
  const HAND_RATIO_KEYS=Object.freeze({
    primary:Object.freeze({press:'pressRatio',release:'releaseRatio'}),
    secondary:Object.freeze({press:'secondaryPressRatio',release:'secondaryReleaseRatio'}),
  });
  const RATIO_TRIAL_KEYS=Object.freeze({
    pressRatio:Object.freeze({channel:'primary',field:'pressRatio'}),
    releaseRatio:Object.freeze({channel:'primary',field:'releaseRatio'}),
    secondaryPressRatio:Object.freeze({channel:'secondary',field:'pressRatio'}),
    secondaryReleaseRatio:Object.freeze({channel:'secondary',field:'releaseRatio'}),
  });
  const TRIAL_HANDEDNESSES=Object.freeze(['left','right','unknown']);
  /* Rapport d'usine entre les deux tolérances : seulement le **défaut** du
     glissement quand le clic vient d'une mesure (`travelSlopNorm`) et que le
     glissement n'a jamais été réglé. */
  const DRAG_OVER_CLICK=DEFAULTS.dragSlopPx/DEFAULTS.clickSlopPx;
  /* Largeur de repli quand la fenêtre n'en dit rien : celle qui rend le
     défaut du moteur pour une mesure typique (0,008). */
  const FALLBACK_WIDTH=DEFAULTS.clickSlopPx/0.008;
  const present=(o,key)=>!!o&&Object.prototype.hasOwnProperty.call(o,key)&&o[key]!==null&&o[key]!==undefined;

  function composeEffective(input){
    const C=input&&input.contracts;
    if(!C||typeof C.validateTrialPatch!=='function')
      throw new RangeError('composeEffective exige `contracts` (JarvisBarehandsContracts) : les bornes et les rangements des clés d’essai y vivent');
    const settings=input.settings||C.SETTINGS_DEFAULTS;
    const profile=input.profile||null;
    const trial=Object.freeze({...(input.trial||{})});
    const tuning=(profile&&profile.tuning)||{};
    const width=Number(input.viewportWidth)>0?Number(input.viewportWidth):FALLBACK_WIDTH;
    const sensitivity=Number(settings.sensitivity)>0?Number(settings.sensitivity):1;
    const notes=[],sources={};
    const pick=(key,fallback)=>{
      if(present(trial,key)){sources[key]='trial';return trial[key]}
      if(present(tuning,key)){sources[key]='tuning';return tuning[key]}
      sources[key]='default';return fallback;
    };
    const engine={sleepTimeoutMs:settings.sleepTimeoutMs};
    for(const key of C.PROFILE_TUNING_KEYS){
      if(SLOP_KEYS.includes(key)||TARGET_TRIAL_KEYS.includes(key)
        ||Object.prototype.hasOwnProperty.call(RATIO_TRIAL_KEYS,key))continue;
      engine[key]=pick(key,DEFAULTS[key]);
    }
    /* **La posture de réveil apprise** (30/09/2026) : celle que la séance de
       calibration vient de relever (couche `session`, avant l'enregistrement),
       sinon celle du profil, sinon aucune — le C d'usine. Toujours écrite,
       `null` compris : les surcharges du contrôleur s'accumulent, et une
       posture effacée doit l'être aussi dans le moteur. */
    const sessionLayer=input.session||{};
    const learned=present(sessionLayer,'wakePosture')?sessionLayer.wakePosture
      :profile&&profile.wakePosture?profile.wakePosture:null;
    engine.wakeTemplate=learned?{...learned}:null;
    sources.wakeTemplate=present(sessionLayer,'wakePosture')?'session':learned?'profile':'default';
    /* Tolérances clic / glissement. */
    let norm=null;
    if(profile)for(const handedness of C.HANDEDNESSES){
      const value=C.profileValue(profile,handedness,'travelSlopNorm',null);
      if(value!==null&&value!==undefined){norm=value;break}
    }
    const measuredClick=norm===null?null:Math.max(1,norm*width);
    const slopBase={
      clickSlopPx:present(tuning,'clickSlopPx')?tuning.clickSlopPx
        :measuredClick!==null?measuredClick:DEFAULTS.clickSlopPx,
      dragSlopPx:present(tuning,'dragSlopPx')?tuning.dragSlopPx
        :measuredClick!==null&&!present(tuning,'clickSlopPx')?measuredClick*DRAG_OVER_CLICK:DEFAULTS.dragSlopPx,
    };
    for(const key of SLOP_KEYS){
      if(present(trial,key)){engine[key]=trial[key];sources[key]='trial';continue}
      const spec=C.TRIAL_KEYS[key];
      const raw=slopBase[key]/sensitivity;
      engine[key]=clamp(raw,spec.min,spec.max);
      sources[key]=present(tuning,key)?'tuning':key==='clickSlopPx'&&measuredClick!==null?'profile'
        :key==='dragSlopPx'&&measuredClick!==null&&!present(tuning,'clickSlopPx')?'profile':'default';
      if(engine[key]!==raw)notes.push(Object.freeze({code:'slop_bounded',key,raw,value:engine[key]}));
    }
    if(engine.clickSlopPx>engine.dragSlopPx){
      notes.push(Object.freeze({code:'drag_raised_to_click',key:'dragSlopPx',raw:engine.dragSlopPx,value:engine.clickSlopPx}));
      engine.dragSlopPx=engine.clickSlopPx;
    }
    /* Cible : l'assistance est un réglage, les bandes sont rangées. La
       couche `session` porte les deux portes console sans persistance
       (`targetAssistance()`, `targetPreview()`) : elles passent par ici comme
       le reste, entre l'essai et le réglage. */
    const session=Object.freeze({...(input.session||{})});
    const assistance=present(trial,'assistance')?trial.assistance
      :present(session,'assistance')?session.assistance:settings.assistance;
    sources.assistance=present(trial,'assistance')?'trial':present(session,'assistance')?'session':'settings';
    const targetPreview=present(session,'targetPreview')?!!session.targetPreview:settings.targetPreview;
    const interaction={tool:settings.tool,targetPreview,assistance};
    for(const key of TARGET_TRIAL_KEYS)interaction[key]=pick(key,DEFAULTS[key]);
    /* Seuils de pincement, par main et par canal : essai > profil (par paire
       complète, comme avant) > défaut du moteur (`null`). */
    const hands={},savedHands={};
    for(const handedness of TRIAL_HANDEDNESSES){
      hands[handedness]={};savedHands[handedness]={};
      for(const channel of Object.keys(HAND_RATIO_KEYS)){
        const k=HAND_RATIO_KEYS[channel];
        const low=profile?C.profileValue(profile,handedness,k.press,null):null;
        const high=profile?C.profileValue(profile,handedness,k.release,null):null;
        const saved=low!==null&&high!==null&&low<high?Object.freeze({pressRatio:low,releaseRatio:high}):null;
        savedHands[handedness][channel]=saved;
        /* Une main **sans** paire mesurée prend les seuils acceptés pour le
           moteur entier (`tuning`), s'il y en a — jamais une fausse mesure. */
        const tuned=present(tuning,k.press)||present(tuning,k.release)?Object.freeze({
          pressRatio:present(tuning,k.press)?tuning[k.press]:DEFAULTS.pressRatio,
          releaseRatio:present(tuning,k.release)?tuning[k.release]:DEFAULTS.releaseRatio}):null;
        const stored=saved||tuned;
        const tp=present(trial,k.press),tr=present(trial,k.release);
        if(!tp&&!tr){hands[handedness][channel]=stored;continue}
        const pair={pressRatio:tp?trial[k.press]:stored?stored.pressRatio:DEFAULTS.pressRatio,
          releaseRatio:tr?trial[k.release]:stored?stored.releaseRatio:DEFAULTS.releaseRatio};
        if(!(pair.pressRatio<pair.releaseRatio)){
          /* Inatteignable par un essai validé (`validateTrialPatch` juge chaque
             main) : le dire plutôt que de laisser `options()` faire tomber le
             moteur. */
          notes.push(Object.freeze({code:'hand_pair_invalid',key:k.press,handedness,channel}));
          hands[handedness][channel]=stored;continue;
        }
        hands[handedness][channel]=Object.freeze(pair);
      }
      hands[handedness]=Object.freeze(hands[handedness]);
      savedHands[handedness]=Object.freeze(savedHands[handedness]);
    }
    /* La base d'une main, à plat, dans le vocabulaire de `TRIAL_KEYS` : ce que
       `validateTrialPatch` juge, et ce que le reçu compare. */
    const baseFor=handedness=>{
      const h=hands[handedness]||hands.unknown;
      /* `wakeGapMin` vient d'`engine` (clé rangée depuis le 28/09/2026) : le
         relâchement essayé se juge contre le plancher **effectif** du C. */
      const base={...engine,assistance};
      for(const key of TARGET_TRIAL_KEYS)base[key]=interaction[key];
      delete base.sleepTimeoutMs;
      for(const channel of Object.keys(HAND_RATIO_KEYS)){
        const k=HAND_RATIO_KEYS[channel],pair=h[channel];
        base[k.press]=pair?pair.pressRatio:DEFAULTS.pressRatio;
        base[k.release]=pair?pair.releaseRatio:DEFAULTS.releaseRatio;
      }
      return Object.freeze(base);
    };
    const effective={};
    for(const handedness of TRIAL_HANDEDNESSES)effective[handedness]=baseFor(handedness);
    return Object.freeze({
      engine:Object.freeze(engine),
      hands:Object.freeze(hands),
      interaction:Object.freeze(interaction),
      overlay:Object.freeze({diagnostics:!!settings.diagnostics}),
      sources:Object.freeze(sources),
      notes:Object.freeze(notes),
      baseFor,
      layers:Object.freeze({
        saved:Object.freeze({settings,hands:Object.freeze(savedHands),
          tuning:Object.freeze({...tuning}),travelSlopNorm:norm}),
        trial,
        session,
        effective:Object.freeze(effective),
      }),
    });
  }

  /* **La valeur d'une clé d'essai telle que le moteur la tient**, relue chez
     son lecteur (`controller.options().readback`, `targetOptions()` de
     l'interaction). Rend `{value, consistent}` : `value` est ce que lit la
     première instance, `consistent` dit que **toutes** les instances qui la
     lisent (gabarit par latéralité, mains suivies, canaux, les deux machines
     d'intention) tiennent la même. Pour un seuil par main : `value` est un
     objet `{left, right, unknown}`. */
  function readTrialValue(key,engineOptions,targetOptions){
    const rb=engineOptions&&engineOptions.readback;
    if(!rb)return {value:null,consistent:false};
    const same=list=>list.every(v=>v===list[0]);
    if(Object.prototype.hasOwnProperty.call(RATIO_TRIAL_KEYS,key)){
      const {channel,field}=RATIO_TRIAL_KEYS[key];
      const value={};
      for(const handedness of TRIAL_HANDEDNESSES)value[handedness]=rb.pinch.template[handedness][channel][field];
      const live=rb.pinch.tracks.map(track=>({handedness:track.handedness,v:track[channel][field]}));
      /* Le détecteur de compatibilité du traqueur lit le canal primaire. */
      if(channel==='primary')for(const track of rb.tracking.tracks||[])
        if(track.detector)live.push({handedness:track.handedness,v:track.detector[field]});
      const consistent=live.every(t=>value[t.handedness]===undefined||value[t.handedness]===t.v);
      return {value:Object.freeze(value),consistent};
    }
    const pinchKeys=['pressFrames','releaseFrames','releaseMs','releaseDeltaRatio','releaseDoubtMaxMs',
      'clickSlopPx','dragSlopPx','clickMaxMs','clickStillnessMin'];
    if(pinchKeys.includes(key)){
      const all=[];
      for(const handedness of TRIAL_HANDEDNESSES)for(const channel of PINCH_CHANNELS)
        all.push(rb.pinch.template[handedness][channel][key]);
      for(const track of rb.pinch.tracks)for(const channel of PINCH_CHANNELS)all.push(track[channel][key]);
      for(const track of rb.tracking.tracks||[])
        if(track.detector&&track.detector[key]!==undefined)all.push(track.detector[key]);
      return {value:all[0],consistent:same(all)};
    }
    if(['minCutoffHz','betaCutoff','stillSpeedPx','moveSpeedPx'].includes(key)){
      const all=[rb.tracking.template[key],...rb.tracking.tracks.map(track=>track[key])];
      return {value:all[0],consistent:same(all)};
    }
    if(POINTING_READ_KEYS.includes(key)){
      const all=[rb.pointing.interaction[key],rb.pointing.watch[key]];
      return {value:all[0],consistent:same(all)};
    }
    if(key==='wakeHoldMs'||key==='wakeScore'){
      const all=[rb.wake.controller[key],rb.wake.watcher[key]];
      return {value:all[0],consistent:same(all)};
    }
    if(key==='pointingFoldStartPalms'||key==='pointingFoldEndPalms'||key==='wakeGapMin')
      return {value:rb.posture[key],consistent:true};
    if(key==='assistance'||TARGET_TRIAL_KEYS.includes(key)){
      const value=targetOptions?targetOptions[key]:undefined;
      return {value:value===undefined?null:value,consistent:value!==undefined};
    }
    return {value:null,consistent:false};
  }

  /* Deux lectures d'un même réglage : égales à une poussière de flottant
     près (une tolérance rangée à sensibilité 1 revient divisée). */
  const sameValue=(a,b)=>typeof a==='number'&&typeof b==='number'
    &&Math.abs(a-b)<=1e-9*Math.max(1,Math.abs(a),Math.abs(b));
  /* L'attendu d'une clé dans une composition : un nombre, ou `{left, right,
     unknown}` pour un seuil par main. */
  function expectedTrialValue(key,composition){
    if(Object.prototype.hasOwnProperty.call(RATIO_TRIAL_KEYS,key)){
      const out={};
      for(const handedness of TRIAL_HANDEDNESSES)out[handedness]=composition.layers.effective[handedness][key];
      return out;
    }
    return composition.layers.effective.unknown[key];
  }
  const matches=(expected,read)=>expected!==null&&typeof expected==='object'
    ?TRIAL_HANDEDNESSES.every(h=>sameValue(expected[h],read&&read[h]))
    :sameValue(expected,read);
  /* Ce qu'un reçu rend pour une clé : un nombre si toutes les mains
     tiennent la même valeur, sinon la table par main. */
  const shownValue=read=>read!==null&&typeof read==='object'
    &&TRIAL_HANDEDNESSES.every(h=>sameValue(read[h],read.left))?read.left:read;

  /* **Le gestionnaire d'essai** (READINESS D2 : il vit dans la page, là où vit
     le moteur). Il ne connaît ni le DOM ni le réseau : tout passe par `deps`.

       contracts          JarvisBarehandsContracts (validation, rangements)
       compose(delta)     → composition (la page appelle `composeEffective`)
       apply(composition) pousse la composition au moteur ; peut lever
       read()             → {engine: controller.options(), targets: targetOptions()}
       saved()            → {settings, profile} enregistrés, tels que la page les tient
       persistProfile(p)  → Promise (lève si rien n'est rangé)
       persistSettings(p) → Promise<réglages|null> ; `null` = refusé
       now(), log(level, event, data)

     Chaque opération rend un **reçu structuré** `{ok, code, …}` : jamais une
     valeur demandée, toujours la valeur **relue** chez le moteur. Un échec
     laisse l'enregistré intact et le moteur sur l'état d'avant. */
  const TRIAL_HISTORY_MAX=50;
  function createTrialManager(deps){
    const d=deps||{};
    for(const need of ['compose','apply','read','saved','persistProfile','persistSettings'])
      if(typeof d[need]!=='function')
        throw new RangeError(`createTrialManager exige deps.${need}() : un essai qu’on ne peut ni composer, ni appliquer, ni relire, ni ranger n’est pas un essai`);
    const C=d.contracts;
    if(!C||typeof C.validateTrialPatch!=='function')
      throw new RangeError('createTrialManager exige `contracts` : la validation des patchs y vit');
    const now=typeof d.now==='function'?d.now:()=>Date.now();
    const log=typeof d.log==='function'?d.log:()=>{};
    let delta={},stack=[],history=[],serial=0,busy=false;
    const remember=entry=>{
      history.push(Object.freeze(entry));
      if(history.length>TRIAL_HISTORY_MAX)history=history.slice(history.length-TRIAL_HISTORY_MAX);
    };
    const refuse=(kind,code,message,extra)=>{
      const receipt=Object.freeze({ok:false,code,message,applied:Object.freeze({}),
        rejected:Object.freeze((extra&&extra.rejected)||[]),trialId:(extra&&extra.trialId)||null,
        appliedAt:null,...(extra&&extra.more||{})});
      remember({kind:`${kind}_refused`,code,at:now(),trialId:receipt.trialId,
        patch:extra&&extra.patch?Object.freeze({...extra.patch}):null});
      log('warn',`barehands.trial_${kind}_refused`,{code,message,rejected:receipt.rejected});
      return receipt;
    };
    /* Relire les clés, et les comparer à l'attendu de `composition`. */
    const verify=(keys,composition)=>{
      const read=d.read();
      const applied={},mismatched=[];
      for(const key of keys){
        const got=readTrialValue(key,read.engine,read.targets);
        const expected=expectedTrialValue(key,composition);
        applied[key]=shownValue(got.value);
        if(!got.consistent||!matches(expected,got.value))
          mismatched.push(Object.freeze({key,code:'barehands_trial_readback_mismatch',
            message:`${key} : le moteur tient ${JSON.stringify(got.value)} au lieu de ${JSON.stringify(expected)}.`}));
      }
      return {applied:Object.freeze(applied),mismatched};
    };
    /* Revenir à une composition : sans lever, en le disant si c'est raté. */
    const restore=composition=>{
      try{d.apply(composition);return true}
      catch(error){log('error','barehands.trial_restore_failed',{message:String(error&&error.message||error)});return false}
    };
    function validate(patch,composition){
      const errors=[],seen=new Set();
      let value=null;
      for(const handedness of TRIAL_HANDEDNESSES){
        const verdict=C.validateTrialPatch(patch,composition.baseFor(handedness));
        if(verdict.ok){value=verdict.value;continue}
        for(const error of verdict.errors){
          const id=`${error.key}|${error.code}`;
          if(seen.has(id))continue;
          seen.add(id);
          errors.push(Object.freeze({...error,handedness}));
        }
      }
      return {ok:!errors.length,errors,value};
    }

    function apply(patch){
      if(busy)return refuse('apply','barehands_trial_busy','Une acceptation est en cours : l’essai n’a pas été appliqué.',{patch});
      const before=d.compose(delta);
      const verdict=validate(patch,before);
      if(!verdict.ok)
        return refuse('apply',verdict.errors[0].code,verdict.errors[0].message,{rejected:verdict.errors,
          patch:patch&&typeof patch==='object'?patch:null});
      const nextDelta={...delta,...verdict.value};
      let next;
      try{next=d.compose(nextDelta)}
      catch(error){return refuse('apply','barehands_trial_compose_failed',String(error&&error.message||error),{patch})}
      try{d.apply(next)}
      catch(error){
        restore(before);
        return refuse('apply','barehands_trial_engine_refused',
          `Le moteur a refusé l’essai : ${String(error&&error.message||error)}`,{patch});
      }
      const keys=Object.keys(verdict.value);
      const check=verify(keys,next);
      if(check.mismatched.length){
        restore(before);
        return refuse('apply','barehands_trial_readback_mismatch',check.mismatched[0].message,
          {rejected:check.mismatched,patch});
      }
      serial+=1;
      const trialId=`tr-${serial}`,appliedAt=now();
      stack.push(Object.freeze({trialId,patch:Object.freeze({...verdict.value}),previous:delta,appliedAt}));
      delta=nextDelta;
      remember({kind:'apply',code:null,at:appliedAt,trialId,patch:Object.freeze({...verdict.value}),
        applied:check.applied});
      log('info','barehands.trial_applied',{trialId,applied:check.applied,notes:next.notes});
      return Object.freeze({ok:true,code:null,applied:check.applied,rejected:Object.freeze([]),
        trialId,appliedAt,notes:next.notes});
    }

    /* Défaire le **dernier** essai (`{all:true}` : tous). L'état effectif
       d'avant revient exactement, et la relecture le prouve. */
    function rollback(opts){
      if(busy)return refuse('rollback','barehands_trial_busy','Une acceptation est en cours : rien n’a été défait.');
      if(!stack.length)return refuse('rollback','barehands_trial_nothing_to_rollback','Aucun essai en cours.');
      const all=!!(opts&&opts.all);
      const undone=all?stack.slice():[stack[stack.length-1]];
      const target=undone[0].previous;
      const keys=[...new Set(undone.flatMap(entry=>Object.keys(entry.patch)))];
      const current=d.compose(delta),next=d.compose(target);
      try{d.apply(next)}
      catch(error){
        restore(current);
        return refuse('rollback','barehands_trial_rollback_failed',String(error&&error.message||error));
      }
      const check=verify(keys,next);
      stack=all?[]:stack.slice(0,-1);
      delta=target;
      const at=now(),trialId=undone[undone.length-1].trialId;
      const code=check.mismatched.length?'barehands_trial_readback_mismatch':null;
      remember({kind:all?'rollback_all':'rollback',code,at,trialId,restored:check.applied,
        undone:Object.freeze(undone.map(entry=>entry.trialId))});
      log(code?'error':'info','barehands.trial_rolled_back',{trialId,all,restored:check.applied,code});
      return Object.freeze({ok:!code,code,applied:check.applied,rejected:Object.freeze(check.mismatched),
        trialId,appliedAt:at,undone:Object.freeze(undone.map(entry=>entry.trialId))});
    }

    /* Fin de séance sans acceptation (sortie de la calibration, rechargement
       de la page) : tout essai se défait. Rien à défaire n'est pas un refus. */
    function discard(reason){
      if(!stack.length){delta={};return Object.freeze({ok:true,code:null,applied:Object.freeze({}),
        rejected:Object.freeze([]),trialId:null,appliedAt:null,undone:Object.freeze([])})}
      const receipt=rollback({all:true});
      log('info','barehands.trial_discarded',{reason:String(reason||''),undone:receipt.undone});
      return receipt;
    }

    /* **Accepter** : ranger exactement le delta d'essai, rien d'autre, par la
       persistance existante — seuils dans les seaux de main du profil,
       réglages acceptés dans `tuning`, `assistance` dans les réglages v2. */
    async function accept(){
      if(busy)return refuse('accept','barehands_trial_busy','Une acceptation est déjà en cours.');
      if(!stack.length)return refuse('accept','barehands_trial_nothing_to_accept','Aucun essai en cours : rien à accepter.');
      const saved=d.saved()||{};
      if(saved.profile===null||saved.profile===undefined)
        return refuse('accept','barehands_trial_profile_unreadable',
          'Le profil enregistré n’a pas pu être relu : accepter l’écraserait sans savoir ce qu’il contient.');
      const composition=d.compose(delta);
      const sensitivity=Number(saved.settings&&saved.settings.sensitivity)>0?Number(saved.settings.sensitivity):1;
      const previousProfile=C.toProfilePayload(saved.profile);
      const payload=C.toProfilePayload(saved.profile);
      const accepted={};
      let profileChanged=false;
      const settingsPatch={};
      for(const key of Object.keys(delta)){
        const spec=C.TRIAL_KEYS[key];
        const store=spec&&spec.store;
        if(!store)return refuse('accept','barehands_trial_key_not_persistable',`${key} n’a pas de rangement.`);
        accepted[key]=delta[key];
        if(store.kind==='settings'){settingsPatch[store.key]=delta[key];continue}
        profileChanged=true;
        if(store.kind==='tuning'){
          payload.tuning[store.key]=SLOP_KEYS.includes(key)?delta[key]*sensitivity:delta[key];
          continue;
        }
        /* Un seuil accepté (reprise QA, décision 48) : une main dont la
           paire est **mesurée** garde sa paire, mise à jour de la seule clé
           essayée (l'hystérésis est revérifiée par `normalizeProfile`) ; les
           mains sans mesure le reçoivent par `tuning`, pour le moteur entier
           — jamais sous forme d'une « paire mesurée » faite d'un défaut. */
        const {channel}=RATIO_TRIAL_KEYS[key];
        let unmeasured=false;
        for(const handedness of TRIAL_HANDEDNESSES){
          if(composition.layers.saved.hands[handedness][channel])payload.hands[handedness][key]=delta[key];
          else unmeasured=true;
        }
        if(unmeasured)payload.tuning[store.tuning]=delta[key];
      }
      if(profileChanged){
        payload.updatedAt=now();
        let normalized;
        try{normalized=C.normalizeProfile(payload)}
        catch(error){return refuse('accept','barehands_trial_accept_invalid',String(error&&error.message||error))}
        /* Rien ne doit être **borné** en route : ce qui se range est ce qui a
           été essayé. */
        for(const key of C.PROFILE_TUNING_KEYS){
          const wanted=payload.tuning[key];
          if(wanted===null||wanted===undefined)continue;
          if(!sameValue(normalized.tuning[key],wanted))
            return refuse('accept','barehands_trial_accept_invalid',
              `${key} ne se range pas tel quel (${wanted} → ${normalized.tuning[key]}).`);
        }
      }
      busy=true;
      const trialId=stack[stack.length-1].trialId;
      let profileSaved=false;
      try{
        if(profileChanged){
          try{await d.persistProfile(payload);profileSaved=true}
          catch(error){
            return refuse('accept','barehands_trial_accept_failed',
              `Profil non enregistré : ${String(error&&error.message||error)}. L’essai reste en cours, rien n’a été rangé.`,
              {trialId,more:{stage:'profile',cause:Object.freeze({code:error&&error.code?String(error.code):null,
                message:String(error&&error.message||error)})}});
          }
        }
        if(Object.keys(settingsPatch).length){
          let written=null,failure=null;
          try{written=await d.persistSettings(settingsPatch)}catch(error){failure=error}
          if(!written){
            /* La cause du refus, **dans le reçu** : le code et le message que
               la porte des réglages a produits, pas un « non enregistré ». */
            const cause=Object.freeze({code:failure&&failure.code?String(failure.code):null,
              message:failure?String(failure.message||failure):'aucune réponse de la porte des réglages'});
            let compensated=null;
            if(profileSaved){
              try{await d.persistProfile(previousProfile);compensated=true}
              catch(error){compensated=false;
                log('error','barehands.trial_accept_compensation_failed',{message:String(error&&error.message||error)})}
            }
            return refuse('accept','barehands_trial_accept_failed',
              `Réglages non enregistrés${failure?` : ${String(failure.message||failure)}`:''}.`
              +(profileSaved?(compensated?' Le profil a été remis comme avant.':' Le profil N’A PAS pu être remis comme avant.'):'')
              +' L’essai reste en cours.',{trialId,more:{stage:'settings',compensated,cause}});
          }
        }
      }finally{busy=false}
      /* Rangé : le delta se vide, et la composition « enregistré seul » doit
         rendre **les mêmes** valeurs effectives que l'essai. */
      const keys=Object.keys(delta);
      stack=[];delta={};
      const after=d.compose({});
      try{d.apply(after)}
      catch(error){
        log('error','barehands.trial_accept_apply_failed',{message:String(error&&error.message||error)});
      }
      const check=verify(keys,composition);
      const at=now();
      const code=check.mismatched.length?'barehands_trial_accept_readback_mismatch':null;
      remember({kind:'accept',code,at,trialId,accepted:Object.freeze({...accepted}),applied:check.applied});
      log(code?'error':'info','barehands.trial_accepted',{trialId,accepted,applied:check.applied,code});
      return Object.freeze({ok:!code,code,applied:check.applied,rejected:Object.freeze(check.mismatched),
        trialId,appliedAt:at,accepted:Object.freeze({...accepted})});
    }

    function status(){
      const composition=d.compose(delta);
      return Object.freeze({
        active:stack.length>0,busy,
        trialId:stack.length?stack[stack.length-1].trialId:null,
        applies:Object.freeze(stack.map(entry=>Object.freeze({trialId:entry.trialId,patch:entry.patch,
          appliedAt:entry.appliedAt}))),
        saved:composition.layers.saved,trial:composition.layers.trial,effective:composition.layers.effective,
        sources:composition.sources,notes:composition.notes,
      });
    }
    return {apply,rollback,discard,accept,status,
      history:()=>Object.freeze(history.slice()),
      delta:()=>Object.freeze({...delta}),
      active:()=>stack.length>0};
  }

  /* **Le chemin unique, câblé** (Slice 04 adaptative, reprise QA). Ce que la
     page faisait à la main — composer, pousser au moteur et à ses lecteurs,
     répondre à `handOverrides`, tenir le gestionnaire d'essai — vit ici, dans
     le bloc pur, pour que les tests l'exercent sur un **vrai** contrôleur qui
     suit de **vraies** mains (la page, sous node, n'a pas de MediaPipe).

       contracts, controller()        le contrôleur (getter : il est construit
                                      après `handOverrides`)
       interaction                    configureTargets, targetOptions, setTool,
                                      showTargets, setAssistance
       overlay                        showDiagnostics
       settings(), profile()          l'enregistré tel que la page le tient
       viewportWidth()                largeur de la fenêtre
       persistProfile, persistSettings, now, log   → createTrialManager

     La couche `session` porte les deux portes console **sans persistance**
     (`targetAssistance`, `targetPreview`) : elles passent par la composition
     comme tout le reste, entre l'essai et le réglage, et un réglage enregistré
     sur la même clé l'efface (`clearSession`). */
  function createEffectivePath(deps){
    const d=deps||{};
    for(const need of ['controller','settings','profile'])
      if(typeof d[need]!=='function')throw new RangeError(`createEffectivePath exige deps.${need}()`);
    if(!d.interaction||!d.overlay)
      throw new RangeError('createEffectivePath exige `interaction` et `overlay` : ce sont des lecteurs de la composition');
    const log=typeof d.log==='function'?d.log:()=>{};
    let effective=null,session={},trials=null;
    const compose=(settings,delta)=>composeEffective({contracts:d.contracts,settings:settings||d.settings(),
      profile:d.profile(),trial:delta||{},session,
      viewportWidth:typeof d.viewportWidth==='function'?d.viewportWidth():null});
    function push(composition){
      const controller=d.controller();
      const previous=effective;
      effective=composition;
      try{
        /* `configure` revalide tout **avant** de garder quoi que ce soit, et
           reconfigure les mains déjà suivies (règle de la Slice 07). */
        controller.configure(composition.engine);
      }catch(error){effective=previous;throw error}
      try{d.interaction.configureTargets(Object.fromEntries(TARGET_TRIAL_KEYS
        .map(key=>[key,composition.interaction[key]])))}
      catch(error){
        effective=previous;
        if(previous)controller.configure(previous.engine);
        throw error;
      }
      d.interaction.setTool(composition.interaction.tool);
      d.interaction.showTargets(composition.interaction.targetPreview);
      d.interaction.setAssistance(composition.interaction.assistance);
      d.overlay.showDiagnostics(composition.overlay.diagnostics);
      for(const note of composition.notes)log('info','barehands.effective_note',note);
    }
    /* Réglages (enregistrés, ou candidats) ⊕ profil ⊕ session ⊕ essai → moteur.
       Lève si le moteur refuse : l'appelant rend l'ancien. */
    const apply=settings=>push(compose(settings,trials?trials.delta():{}));
    trials=createTrialManager({contracts:d.contracts,
      compose:delta=>compose(d.settings(),delta),apply:push,
      read:()=>({engine:d.controller().options(),targets:d.interaction.targetOptions()}),
      saved:()=>({settings:d.settings(),profile:d.profile()}),
      persistProfile:d.persistProfile||(async()=>{throw new Error('persistProfile absent')}),
      persistSettings:d.persistSettings||(async()=>null),
      now:d.now,log});
    return {
      compose,push,apply,trials,
      effective:()=>effective,
      /* Ce que `handOverrides` du contrôleur répond : les seuils composés de
         la main, par canal (essai > paire mesurée > `tuning` > défaut). */
      handOverrides(handedness,channel){
        const hands=effective&&effective.hands;
        const byHand=hands&&(hands[handedness]||hands.unknown);
        return byHand&&byHand[channel]?{...byHand[channel]}:null;
      },
      setSession(patch){
        const previous=session;
        session={...session,...(patch||{})};
        try{apply()}catch(error){session=previous;throw error}
        return effective;
      },
      clearSession(keys){
        const next={...session};
        let changed=false;
        for(const key of keys||[])if(Object.prototype.hasOwnProperty.call(next,key)){delete next[key];changed=true}
        session=next;
        return changed;
      },
      session:()=>Object.freeze({...session}),
    };
  }

  return {LM,STATE,STATES,LIVE_STATES,isLiveState,isEngagedState,usableLandmarks,usableQuality,
    USED_LANDMARKS,SECONDARY_LANDMARKS,POSTURE_LANDMARKS,
    DEFAULTS,MESSAGES,PAGE_SURFACE,PAGE_SURFACES,pageOffer,pinchRatio,pinchRatioFor,worldPinchRatioFor,cPoseScore,handQuality,handPosture,handClosure,toScreen,
    GESTURE,GESTURES,GESTURE_PHASE,GESTURE_SCOPE,GESTURE_RULES,POSTURE_GESTURES,gestureScope,
    gestureRuleFor:ruleFor,
    PINCH_CHANNEL,PINCH_CHANNELS,PINCH_PHASE,PINCH_INTENT,
    createPinchDetector,createWakeDetector,createPointerFilter,createStillness,
    POINTING_STATE,POINTING_STATES,POINTING_EVENT,pointingPostureScore,wakePostureScore,createPointingIntent,
    WAKE_SIGNATURE_KEYS,WAKE_SIGNATURE_FIELDS,WAKE_TEMPLATE_TOLERANCE,wakeSignature,wakeSignatureFields,normalizeWakeTemplate,wakeTemplateDeviation,
    createGestureEngine,createPinchChannel,createPinchIntentEngine,
    TARGET_REGION,TARGET_SIDES,targetBand,regionAt,targetRegionsOf,createTargetResolver,targetIdentity,resolverHandOf,createTargetTelemetry,createSelectionObserver,
    CONTENT_MODE,CONTENT_MODES,SELECTABLE_KINDS,createInteractionEngine,
    PRACTICE_OBJECT_ID,PRACTICE_BOX,createPracticeFrame,
    createHandTrackManager,createHandTracker,classifyError,createController,createInteractionRoute,
    composeEffective,readTrialValue,createTrialManager,createEffectivePath,TRIAL_HISTORY_MAX};
})();

/* Exécution par les tests (node) ; dans la page, `module` n'existe pas. */
if(typeof module!=='undefined'&&module.exports)module.exports=JarvisBarehandsCore;

/* --------------------------------------------------------------------------
   Bloc navigateur : caméra, surimpression, clics, onglet de réglages.
   -------------------------------------------------------------------------- */
/* **La levée reste, mais elle ne sort pas d'ici.** Ce bloc lit **directement**
   quatre globaux de page — `JarvisBarehandsContracts`, `JarvisBarehandsTarget`,
   `JarvisBarehandsCalibration` et `JarvisSceneInteract` — et c'est un choix
   assumé : un module de page absent est une erreur d'insertion, pas un état
   d'exécution, et une surface **gelée** ne se complète pas après coup. Mais la
   page servie n'a qu'**une seule** balise `<script>` : les huit modules Bare
   Hands, la scène, la timeline, le Test Lab et ~2500 lignes de logique de page
   y sont concaténés, donc une `ReferenceError` ici blanchissait tout ce qui
   suit. Rattrapée, la panne garde sa portée : Bare Hands ne s'installe pas, le
   reste de la page vit, et la console porte la cause. Le refus n'est pas
   adouci — il est confiné, comme dans l'enregistreur (§12), le tutoriel (§13)
   et le canal de commandes. */
try{
(function installJarvisBarehands(){
  if(typeof window==='undefined'||typeof document==='undefined')return;
  const Core=JarvisBarehandsCore;
  /* Noms partagés avec la scène et la page (identité de pointeur, formes du
     DOM) : `control_center_barehands_contracts.js`, **étendu** du § 12 par
     `control_center_barehands_adaptive.js` (clés d'essai, séance, banc),
     tous deux insérés avant. Le bloc pur ci-dessus ne le lit pas — les tests
     node le chargent seul. Lecture directe dans la page : un module absent
     est une erreur d'insertion ; sous node, le module voisin. */
  const BH=globalThis.JarvisBarehandsAdaptive
    ||(typeof require==='function'?require('./control_center_barehands_adaptive.js'):JarvisBarehandsAdaptive);
  /* Collecte des candidates et aperçu de cible (Slice 05) :
     `control_center_barehands_target.js`, inséré juste avant. Sa lecture ici
     est **directe** et non conditionnelle : un module de page absent est une
     erreur d'insertion, pas un état d'exécution, et un aperçu qui se tairait
     poliment laisserait la décision 3 sans preuve qu'elle est tenue. */
  const TARGET=JarvisBarehandsTarget;
  /* Parcours de calibration et coque de surimpression (Slice 08) :
     `control_center_barehands_calibration.js`, inséré juste avant. Lu
     **directement**, pour la même raison que l'aperçu de cible : un module de
     page absent est une erreur d'insertion, pas un état d'exécution — et ici
     elle casserait plus tard et plus mal, `JarvisBarehands.calibrate` étant
     posé sur une surface **gelée** qu'on ne peut pas compléter après coup. */
  const CALIB=JarvisBarehandsCalibration;
  /* **Il n'y a plus de module de tutoriel** (Slice 07B, décisions 10 et 17).
     `control_center_barehands_tutorial.js` a été supprimé : la calibration
     enseigne, et un second parcours constructible derrière un alias serait
     exactement la seconde machine à états que l'architecture interdit (§9,
     « ne jamais garder deux parcours »). Ce qui reste du nom est la commande
     `tutorial`, alias déprécié qui ouvre la calibration — voir
     `startTutorialAlias` plus bas.

     Enregistreur, rejeu et mesures (Slice 10, §12). Lu **défensivement** pour
     la même raison qu'avant : sa garde de forme peut refuser de
     l'installer, et la page servie n'a qu'une seule balise `<script>`. Absent,
     `record.start()` refuse avec un code et l'onglet le dit ; tout le reste de
     Bare Hands est intact, y compris les deux parcours. */
  const REC=(typeof JarvisBarehandsRecorder!=='undefined'&&JarvisBarehandsRecorder)
    ||window.JarvisBarehandsRecorder||null;
  /* **La séance de l'agent de calibration** (Slice 06 adaptative,
     décisions 50 à 55) : `control_center_barehands_calibration_agent.js`,
     inséré avant ce module. Lu **défensivement**, comme l'enregistreur : absent,
     la calibration marche comme avant et les outils `calibration_*` refusent
     (`barehands_calibration_inactive`, le serveur ne voyant aucune séance). */
  const AGENT=(typeof JarvisBarehandsCalibrationAgent!=='undefined'&&JarvisBarehandsCalibrationAgent)
    ||window.JarvisBarehandsCalibrationAgent||null;
  if(!AGENT)
    console.error('[barehands] barehands.calibration_agent_unavailable '
      +JSON.stringify({error:'control_center_barehands_calibration_agent.js ne s’est pas installé : la calibration marche sans agent, la voix ne peut pas la régler'}));
  if(!REC)
    console.error('[barehands] barehands.recorder_unavailable '
      +JSON.stringify({error:'control_center_barehands_recorder.js ne s’est pas installé : l’enregistrement de diagnostic refusera, le reste de Bare Hands est intact'}));
  /* Géométrie de la scène (`control_center_scene_interact.js`, inséré bien avant
     ce module) : `clampBox`, `MIN_SIZE`, `manipulateBox`, `rebaseManipulation`.
     Les décisions 18 et 19 y vivent, en **unités de scène**, et c'est là que les
     pixels de la fenêtre sont convertis. Lecture directe, comme celle de
     l'aperçu de cible : un module de page absent est une erreur d'insertion,
     pas un état d'exécution. */
  const GEOMETRY=JarvisSceneInteract;
  const API='/api/barehands';
  const PROFILE_API='/api/barehands/profile';
  const ASSET_BASE='/barehands/assets';
  /* Les entrées des Réglages qui montrent Bare Hands (jarvis-settings-ui-reorganization, Slice 06) : plus d'onglet
     `experimental` injecté. Les préférences ordinaires vont dans Interface & interactions, les outils d'opérateur
     (lecture de diagnostic à l'écran, test, enregistrement) dans Avancé › Labs, et l'état en lecture seule (modèle
     MediaPipe, dernière commande vocale) dans Avancé › Diagnostics. */
  const SETTINGS_ENTRY=Object.freeze({ordinary:'bare_hands',lab:'barehands_lab',diagnostic:'barehands'});
  /* Les sections de l'onglet qu'un appelant **extérieur** peut demander à voir
     (Slice 02, décisions 8 et 16). Elles sont nommées ici et nulle part
     ailleurs : le menu contextuel du bouton de cycle de vie Bare Hands les désigne
     par ces clés, jamais par un littéral recopié, sinon un identifiant renommé
     dans le HTML laisserait un raccourci qui ouvre l'onglet en haut sans que
     rien ne le dise. */
  const SECTION=Object.freeze({
    settings:'barehandsSettings',
    calibration:'barehandsCalibration',
    /* **`gestures` a disparu, et c'est le livrable de la Slice 04.**

       La Slice 02 avait gardé la clé en annonçant que la Slice 04 remplacerait
       le bloc par une carte visuelle. Elle l'a fait — mais ailleurs : la carte
       vit dans `control_center_barehands_hud.js`, hors du modal de réglages,
       et l'onglet n'a donc plus de section de gestes du tout (décision 14 :
       les réglages sont de la configuration).

       La clé n'est pas conservée « au cas où ». Une section de réglages
       publiée mais que plus rien ne dessine ferait échouer `revealSection`
       sous un avertissement de console, et `showSettings('barehandsGestures')`
       rendrait `{ok:true}` après n'avoir rien montré — un succès qui n'a pas
       eu lieu. Le nom est donc retiré de `SECTION`, et la porte publique le
       refuse désormais sous `barehands_settings_section_unknown`, ce qui est
       la vérité. */
    record:'barehandsRecord',
    /* Le test (Slice 09 adaptative) : sa propre section, **distincte** de la
       calibration — l'une change les réglages, l'autre les mesure. */
    benchmark:'barehandsBenchmarkSection',
  });
  /* L'entrée des Réglages qui dessine chaque section publiée (Slice 06). Seule table des ancres : le registre des
     Réglages ne les connaît plus (ancres `LEGACY_ANCHORS` retirées à la Slice 09, aucun appelant de `openSettingsTab`). */
  const SECTION_ENTRY=Object.freeze({[SECTION.settings]:SETTINGS_ENTRY.ordinary,[SECTION.calibration]:SETTINGS_ENTRY.ordinary,
    [SECTION.record]:SETTINGS_ENTRY.lab,[SECTION.benchmark]:SETTINGS_ENTRY.lab});
  /* Ce qu'un jeton « survole » : l'élément cliquable le plus proche. */
  const INTERACTIVE='button,a[href],input,select,textarea,label,summary,[role="button"],[role="tab"],[tabindex]:not([tabindex="-1"]),.choice,.acard,.toast';
  /* Le jeton de main suit la même règle que la colonne et la coque de
     calibration : il ne se peint pas avec l'état vocal. `--cosmos-accent` est
     réécrit par l'orbe à chaque changement d'état (orange en `speaking`), ce
     qui faisait virer le curseur de main à l'orange dès que JARVIS parlait.
     Voir la note de `control_center_barehands_hud.js`. */
  const ACCENT='var(--bh-accent,var(--accent,#6ee7ff))';

  const STYLE=`
#jarvisHands{position:fixed;inset:0;z-index:2147483000;pointer-events:none;overflow:hidden}
#jarvisHands .jh-token{position:absolute;left:0;top:0;width:34px;height:34px;margin:-17px 0 0 -17px;border-radius:50%;
  color:${ACCENT};border:2px solid currentColor;background:color-mix(in srgb,currentColor 12%,transparent);
  box-shadow:0 0 16px color-mix(in srgb,currentColor 45%,transparent),inset 0 0 8px color-mix(in srgb,currentColor 25%,transparent);
  transition:width .12s ease,height .12s ease,margin .12s ease,background .12s ease;will-change:transform;
  animation:jhAim .14s ease-out}
/* Le jeton n'existe que sous intention de pointer (decision 46) : il arrive
   en fondu, pour qu'une visee qui commence se lise comme une reponse et pas
   comme un clignotement. Opacite seule, la position vit dans transform. */
@keyframes jhAim{from{opacity:0}to{opacity:1}}
#jarvisHands .jh-token::after{content:'';position:absolute;left:50%;top:50%;width:6px;height:6px;margin:-3px 0 0 -3px;border-radius:50%;background:currentColor}
#jarvisHands .jh-ring{position:absolute;inset:-7px;border-radius:50%;
  background:conic-gradient(currentColor calc(var(--jh-progress,0) * 1turn),transparent 0);
  -webkit-mask:radial-gradient(farthest-side,transparent calc(100% - 3px),#000 calc(100% - 2px));
          mask:radial-gradient(farthest-side,transparent calc(100% - 3px),#000 calc(100% - 2px))}
#jarvisHands .jh-token.hover{width:46px;height:46px;margin:-23px 0 0 -23px;background:color-mix(in srgb,currentColor 24%,transparent)}
#jarvisHands .jh-token.pinching{border-style:dashed}
/* Main vue mais pas crue (qualité sous le plancher : hors cadre, trop loin,
   à peine apparue). Le jeton reste — la masquer dirait « je ne te vois pas »,
   ce qui est faux — mais il s'efface, parce que cette main-là ne tient pas la
   session éveillée et que l'écran doit le dire avant que la veille arrive.
   Depuis la décision 46, cela ne vaut que pour un jeton DESSINÉ : une main qui
   visait déjà, ou qui pince, et dont le suivi se dégrade. Une main douteuse
   sans intention ne dessine rien ; la pastille dit toujours 0/1. */
#jarvisHands .jh-token.faint{opacity:.42;border-style:dotted}
#jarvisHands .jh-token.pressed{width:24px;height:24px;margin:-12px 0 0 -12px;background:color-mix(in srgb,currentColor 60%,transparent)}
#jarvisHands .jh-token.clicked::before{content:'';position:absolute;inset:-3px;border-radius:50%;border:2px solid currentColor;animation:jhClick .38s ease-out forwards}
@keyframes jhClick{from{transform:scale(1);opacity:.95}to{transform:scale(2.6);opacity:0}}
#jarvisHands .jh-wake{position:absolute;left:0;top:0;width:76px;height:76px;margin:-38px 0 0 -38px;border-radius:50%;
  color:${ACCENT};opacity:0;transition:opacity .2s ease;
  background:conic-gradient(currentColor calc(var(--jh-progress,0) * 1turn),transparent 0);
  -webkit-mask:radial-gradient(farthest-side,transparent calc(100% - 5px),#000 calc(100% - 4px));
          mask:radial-gradient(farthest-side,transparent calc(100% - 5px),#000 calc(100% - 4px))}
#jarvisHands .jh-wake.seen{opacity:1}
/* Main vue mais pas crue qui forme le C : l'anneau ne peut pas avancer, il le
   dit en restant pale. */
#jarvisHands .jh-wake.seen.doubt{opacity:.42}
#jarvisHands .jh-wake::before{content:'';position:absolute;inset:0;border-radius:50%;border:1px dashed color-mix(in srgb,currentColor 40%,transparent)}
#jarvisHands .jh-wake::after{content:'C';position:absolute;left:50%;top:50%;transform:translate(-50%,-50%);
  font:600 20px/1 ui-monospace,SFMono-Regular,Consolas,monospace;letter-spacing:.1em;color:currentColor;opacity:.75}
#jarvisHands .jh-badge{position:fixed;left:18px;bottom:18px;padding:6px 10px;border-radius:999px;font:10px/1 ui-monospace,SFMono-Regular,Consolas,monospace;
  letter-spacing:.12em;color:${ACCENT};border:1px solid color-mix(in srgb,currentColor 35%,transparent);background:rgba(3,8,12,.55);backdrop-filter:blur(12px)}
/* Ce qui a été refusé, juste au-dessus de la pastille : un geste étouffé
   pendant une manipulation (contrat § 4, liste "suppressed") disparaissait sans
   un mot, ce qui est indiscernable d'un geste non reconnu — et c'est la
   première question qu'on se pose devant une main qui ne fait rien.
   (Pas d'accent grave dans ce commentaire : il vit dans un littéral gabarit.) */
#jarvisHands .jh-note{position:fixed;left:18px;bottom:46px;padding:5px 10px;border-radius:999px;
  font:10px/1.4 ui-monospace,SFMono-Regular,Consolas,monospace;letter-spacing:.06em;
  color:var(--bh-feedback-zone,#ffd166);border:1px solid color-mix(in srgb,currentColor 32%,transparent);
  background:rgba(3,8,12,.62);backdrop-filter:blur(12px)}
/* Lecture de diagnostic (reglage "diagnostics", architecture §12) : ce que le
   suivi croit voir, par main, pendant qu'on s'en sert. Elle n'est PAS dans
   l'arbre quand le reglage est faux — un panneau transparent et un panneau
   absent ne se testent pas pareil. */
#jarvisHands .jh-diag{position:fixed;right:18px;bottom:18px;padding:7px 11px;border-radius:10px;max-width:46ch;
  font:10px/1.6 ui-monospace,SFMono-Regular,Consolas,monospace;letter-spacing:.04em;white-space:pre;
  color:${ACCENT};border:1px solid color-mix(in srgb,currentColor 30%,transparent);
  background:rgba(3,8,12,.66);backdrop-filter:blur(12px)}
/* Les sections que Barehands dessine dans les Réglages (Interface, Avancé). Portee par une
   classe a nous, et non par "section + section", pour ne rien changer aux
   autres onglets de la meme fenetre. */
#modalContent .bh-section{border-top:1px solid var(--line);padding-top:22px;margin-top:18px}
#modalContent .bh-section [type=range]{accent-color:var(--accent);cursor:pointer}
#modalContent .bh-section [type=range]:disabled{cursor:default;opacity:.5}
#modalContent .bh-section button[role=radio]:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
#modalContent .bh-section button[role=radio][disabled]{opacity:.45;cursor:not-allowed}
.jarvis-hand-hover{outline:2px solid ${ACCENT}!important;outline-offset:2px!important}
@media(prefers-reduced-motion:reduce){#jarvisHands .jh-token,#jarvisHands .jh-wake{transition:none;animation:none}#jarvisHands .jh-token.clicked::before{animation:none}}`;

  /* La feuille ci-dessus écrit ses sélecteurs en clair : elle est lue telle
     quelle par les tests. Le contrat reste la source des noms, et un test
     (`test_barehands_contracts_js`) refuse qu'ils divergent. */
  function ensureStyle(){
    if(document.getElementById(BH.DOM.styleId))return;
    const style=document.createElement('style');
    style.id=BH.DOM.styleId;style.textContent=STYLE;
    document.head.appendChild(style);
  }

  /* Ce que dit la pastille. « MAINS · TEST » était à la fois le texte du
     montage et celui d'ACTIVE sans main : l'écran ne distinguait pas « prêt »
     d'« en interaction, mais je ne vois personne », alors que seule la veille
     avait son mot à elle. */
  const BADGE=Object.freeze({mounted:'MAINS · TEST',sleep:'MAINS · VEILLE',active:'MAINS · ACTIF'});

  /* Un jeton en lequel on a confiance. Une qualité **absente** vaut « personne
     n'a rien dit » et reste crue — la règle d'absence du contrat — pour que le
     jeton posé à la main depuis la console (`adapters.createOverlay`) ne se
     dessine pas pâle sans raison. C'est une note basse, pas une note
     manquante, qui efface un jeton. */
  const believed=token=>token.quality===undefined||token.quality===null
    ?true:Core.usableQuality(token.quality);

  function createOverlay(){
    let root=null,badge=null,wake=null,note=null,diag=null;
    const tokens=new Map();
    /* Un geste étouffé porte sa raison (contrat § 4) ; l'écran la porte aussi.
       Une raison inconnue n'est pas remplacée par une phrase générique : elle
       s'affiche telle quelle entre parenthèses, parce que le nom exact est la
       seule information que cette ligne existe pour transporter. */
    const noteFor=reason=>{
      if(!reason)return '';
      if(reason==='capture_active')return 'GESTE IGNORÉ · une main manipule';
      /* Refus de manipulation (Slice 06). Une prise que le contrat rejette ne
         fait rien à l'écran : sans un mot, c'est une main qui insiste sans
         effet, indiscernable d'une panne. Une raison **inconnue** s'affiche
         telle quelle, pour la même raison qu'un geste étouffé. */
      if(reason==='same_zone_rejected')return 'PRISE REFUSÉE · deux mains sur la même zone';
      if(reason==='axes_all_neutralized')return 'PRISE REFUSÉE · les deux mains s’annulent';
      if(reason==='frame_not_resizable')return 'PRISE REFUSÉE · cette forme ne se redimensionne pas';
      if(reason==='object_not_drawn')return 'PRISE REFUSÉE · objet absent de la scène';
      if(reason==='star_moves_with_one_hand')return 'PRISE REFUSÉE · cette forme se déplace à une main';
      if(reason==='viewport_unavailable')return 'PRISE REFUSÉE · la scène ne se mesure pas';
      if(reason==='side_held_twice')return 'PRISE REFUSÉE · deux mains sur le même côté';
      if(reason==='target_not_actionable')return 'PRISE REFUSÉE · ce contrôle est inactif';
      /* Slice 07, décision 25. Un outil qui ne s'applique pas à ce qu'on vise
         doit **le dire** : sinon la main se pose, rien ne se passe, et
         l'utilisateur lit une panne là où il y a une règle. Quel outil est
         actif est déjà à l'écran, dans la palette — cette ligne dit ce qui
         manque, pas ce qui est choisi. */
      if(reason==='tool_target_unsupported')return 'OUTIL INAPPLICABLE · cette cible ne s’y prête pas';
      if(reason==='tool_not_installed')return 'OUTIL INDISPONIBLE · aucun moteur derrière cet outil';
      return `GESTE IGNORÉ · ${String(reason)}`;
    };
    /* Réglage `diagnostics` (architecture §12). Le panneau est **créé et
       retiré**, jamais caché : un réglage appliqué et un réglage sans effet
       doivent être distinguables, et un élément absent est la seule forme
       qu'un test puisse affirmer (même règle que l'aperçu de cible). */
    let diagnostics=false;
    /* Le dernier lot dessiné. Allumer la lecture au milieu d'une session doit
       montrer ce que l'écran montre **déjà**, pas attendre l'image suivante
       pour dire quelque chose. */
    let lastTokens=[];
    const diagLine=token=>{
      const q=Number(token.quality),s=Number(token.speedPxPerSec),still=Number(token.stillness);
      return `#${String(token.id)}  q ${Number.isFinite(q)?q.toFixed(2):'—'}`
        +`  v ${Number.isFinite(s)?Math.round(s):'—'} px/s`
        +`  imm ${Number.isFinite(still)?still.toFixed(2):'—'}`
        +`  ${String(token.state||'—')}`
        /* L'intention de pointer (décision 46) : c'est ce qui dit pourquoi une
           main suivie n'a pas de curseur. */
        +`  ${token.intent?`vise ${String(token.intent)}`:''}`;
    };
    /* `null` = « redessine ce que tu montrais déjà » : allumer la lecture au
       milieu d'une session doit montrer l'image en cours, pas attendre la
       suivante pour dire quelque chose. */
    function paintDiagnostics(list){
      if(Array.isArray(list))lastTokens=list;
      if(!root)return;
      if(!diagnostics){if(diag){diag.remove();diag=null}return}
      if(!diag){diag=document.createElement('div');diag.className=BH.DOM.diagClass;root.appendChild(diag)}
      diag.textContent=lastTokens.length
        ?lastTokens.map(diagLine).join('\n')
        :'aucune main suivie';
    }
    return {
      mount(){
        ensureStyle();
        if(root)return;
        root=document.createElement('div');root.id=BH.DOM.rootId;root.setAttribute('aria-hidden','true');
        badge=document.createElement('div');badge.className=BH.DOM.badgeClass;badge.textContent=BADGE.mounted;
        wake=document.createElement('div');wake.className=BH.DOM.wakeClass;
        note=document.createElement('div');note.className=BH.DOM.noteClass;
        note.style.display='none';
        root.appendChild(wake);root.appendChild(badge);root.appendChild(note);document.body.appendChild(root);
        paintDiagnostics(null);
      },
      unmount(){
        if(root)root.remove();
        root=null;badge=null;wake=null;note=null;diag=null;lastTokens=[];tokens.clear();
      },
      /* Réglage `diagnostics` : rendu **tout de suite**, comme l'aperçu de
         cible (décision 24) — attendre l'image suivante ferait d'un réglage
         appliqué et d'un réglage sans effet la même chose pendant une seconde. */
      showDiagnostics(value){
        diagnostics=value===true;
        paintDiagnostics(null);
        return diagnostics;
      },
      diagnosticsShown(){return diagnostics},
      /* Veille : ni jeton ni survol — un seul anneau de progression, visible
         seulement quand une **intention de réveil** a commencé (décision 46 :
         une main vue qui bouge ordinairement ne dessine rien), qui dit combien
         de la seconde de maintien est acquise (décision 5). `null` le range
         (retour en ACTIVE). */
      watch(state){
        if(!root||!wake)return;
        if(!state){wake.classList.remove('seen');badge.textContent=BADGE.active;return}
        this.render([]);
        wake.classList.toggle('seen',!!state.present);
        /* Une main vue mais pas crue qui forme le C : anneau pâle et immobile,
           et la pastille dit quoi faire (décision 46, reprise QA). */
        wake.classList.toggle('doubt',!!state.present&&state.doubtful===true);
        wake.style.transform=`translate3d(${Number(state.x||0).toFixed(1)}px,${Number(state.y||0).toFixed(1)}px,0)`;
        wake.style.setProperty('--jh-progress',Number(state.progress||0).toFixed(3));
        badge.textContent=!state.present?BADGE.sleep
          :state.doubtful===true?`${BADGE.sleep} · rapprochez la main`
          :`${BADGE.sleep} ${Math.round(Number(state.progress||0)*100)}%`;
      },
      /* `suppression` : la raison du premier geste étouffé de cette image, ou
         rien. Second argument plutôt que méthode à part pour que les doubles
         de test existants (`render(tokens){…}`) l'ignorent sans se casser. */
      render(list,suppression){
        if(!root)return;
        if(note){
          const text=noteFor(suppression);
          note.textContent=text;
          note.style.display=text?'block':'none';
        }
        const seen=new Set();
        let trusted=0;
        for(const token of list){
          if(believed(token))trusted+=1;
          /* **Décision 46 : le curseur suit l'intention, pas le suivi.** Un
             jeton que le contrôleur marque `shown:false` (main suivie, sans
             intention de pointer) n'a **pas d'élément dans l'arbre** — ni
             caché ni transparent : absent, ce qu'un test peut affirmer. Il
             compte toujours dans la pastille (« je te vois ») et dans la
             lecture de diagnostic. Un jeton sans `shown` (posé à la main
             depuis la console, doubles de test) se dessine : règle d'absence. */
          if(token.shown===false)continue;
          seen.add(token.id);
          let el=tokens.get(token.id);
          if(!el){el=document.createElement('div');el.className=BH.DOM.tokenClass;
            const ring=document.createElement('span');ring.className=BH.DOM.ringClass;el.appendChild(ring);
            root.appendChild(el);tokens.set(token.id,el)}
          el.style.transform=`translate3d(${token.x.toFixed(1)}px,${token.y.toFixed(1)}px,0)`;
          el.style.setProperty('--jh-progress',token.progress.toFixed(3));
          el.classList.toggle('hover',!!token.hover);
          el.classList.toggle('pinching',token.state==='pinching');
          el.classList.toggle('pressed',token.state==='pressed');
          el.classList.toggle('faint',!believed(token));
          /* L'anneau dit « j'ai cliqué » : il suit le clic **livré**
             (`clicked`, posé par le contrôleur), pas l'entrée du contact
             (`click`), qui n'en produit plus. */
          if(token.clicked){el.classList.remove('clicked');void el.offsetWidth;el.classList.add('clicked')}
        }
        for(const [id,el] of tokens)if(!seen.has(id)){el.remove();tokens.delete(id)}
        /* La pastille compte les mains **crues**, et annonce les autres à part
           (« 1/2 ») : « 2 » alors qu'une seule tient la session éveillée était
           un chiffre exact et une information fausse. */
        if(badge)badge.textContent=!list.length?BADGE.active
          :trusted===list.length?`MAINS · ${list.length}`
          :`MAINS · ${trusted}/${list.length}`;
        paintDiagnostics(list);
      },
    };
  }

  function createInteraction(){
    const hovered=new Map();
    /* Les éléments qui portent **effectivement** le contour hérité, et rien
       d'autre. `hovered` dit « quelle main est au-dessus de quoi » (chemin du
       clic) ; ceci dit « qu'est-ce qui est souligné à l'écran »
       (présentation). Les deux se confondaient, et c'est ainsi que le contour
       suivait une main simplement suivie — voir `paintHover`. */
    let outlined=new Set();
    /* Résolution de cible et aperçu (Slice 05). La règle de recouvrement vient
       du contrat : le bloc pur ne la réinvente pas, il la reçoit. */
    const resolver=Core.createTargetResolver({pickRegion:BH.pickRegion});
    const preview=TARGET.createTargetPreview();
    /* D'où vient l'intention. Le contrôleur range la sortie des moteurs
       **avant** d'appeler `hover`, donc lire ses contacts ici, c'est lire ceux
       de l'image en cours. Non branchée, la source ne rend rien et l'aperçu
       n'existe pas — ce qui est exactement le comportement voulu hors
       interaction. */
    let contactsOf=null;
    /* Les événements de contact de l'image (Slice 04) : c'est eux qui ouvrent et
       ferment une capture, là où `contactsOf` donne l'état et l'intention. */
    let pinchOf=null;
    /* Qui veut savoir qu'une image d'interaction vient de se terminer
       (Slice 09, `afterFrame`). `null` hors parcours, donc rien n'est appelé. */
    let frameSink=null;
    /* Décision 24 : l'aperçu se règle. Le réglage lui-même appartient à la
       Slice 07 ; ce qui est à nous, c'est l'interrupteur qu'elle branchera.
       Il éteint le **dessin**, pas la résolution : la Slice 06 continue de
       recevoir sa cible, sans quoi couper une aide visuelle couperait aussi
       la manipulation. */
    let previewOn=true;
    /* **Aperçu forcé par un exercice** (Slice 05 adaptative, reprise QA) :
       séparé du réglage, pour que la fin de l'exercice n'ait **rien** à
       remettre. Le réglage (`previewOn`) reste celui de l'utilisateur ; le
       dessin vaut `previewOn || previewForced`. */
    let previewForced=false;
    const drawing=()=>previewOn||previewForced;
    /* Assistance (contrat § 9) : 0,5 par défaut, ce qui vaut exactement
       `targetAssistPx`. Même partage — la Slice 07 branche, nous exposons. */
    let assistance=.5;
    let resolved=[];
    /* Nom et arrondi de la cible de chaque main : ce qui n'est pas de la
       géométrie et que le résolveur ne transporte donc pas. */
    const decor=new Map();
    /* Identité de pointeur par main (contrat Slice 01, constat F2). La fente 0
       vaut `BH.POINTER_ID_BASE` : une main seule envoie exactement les mêmes
       événements qu'avant. La seconde main a enfin le sien, au lieu que deux
       mains parlent sous un identifiant unique. */
    const slots=BH.createSlotAllocator(BH.MAX_HANDS);
    let warnedUnslotted=false;
    /* Les clics que le moteur a décidés pendant l'image, livrés par le
       contrôleur **après** elle (`takeClicks`) : un clic qui éteint Bare Hands
       ne doit pas arriver au milieu d'une résolution de cibles. */
    let pendingClicks=[];
    /* Identité utilisable d'une main, ou `null`. Le contrat **refuse** une
       identité vide (`trackId`), et il a raison : une fente de pointeur
       appartient à une main identifiée. Mais ce refus arrive ici **par jeton et
       par image**, dans le `try` de la boucle, où il se convertit en
       `tracking_failed` : session terminée, caméra rendue, toast de 9 s — pour
       un jeton sans identité. C'est la règle que la reprise de la Slice 02 a
       posée côté points (`usableLandmarks`) et laissée ouverte côté identité :
       **une image malformée se saute, elle n'arrête rien**. La main reste donc
       suivie et dessinée, simplement sans pointeur — et `click` le dit une fois
       à la console au lieu de la faire passer pour inerte. */
    const handKey=id=>{
      if(id===undefined||id===null)return null;
      const key=String(id).trim();
      return key||null;
    };
    const identityOf=id=>{
      const key=handKey(id);
      if(key===null)return null;
      const slot=slots.slot(key);
      return slot===null?null:{pointerId:BH.pointerIdForSlot(slot),isPrimary:slot===0};
    };
    function targetAt(x,y){
      const el=document.elementFromPoint(x,y);
      return el&&!el.closest(BH.DOM.rootSelector)?el:null;
    }
    function pointer(type,el,x,y,buttons,identity,button){
      const init={bubbles:true,cancelable:true,composed:true,view:window,clientX:x,clientY:y,
        button:Number(button)||0,buttons};
      if(type.startsWith('pointer')&&typeof PointerEvent==='function')
        el.dispatchEvent(new PointerEvent(type,{...init,pointerId:identity.pointerId,pointerType:BH.POINTER_TYPE,isPrimary:identity.isPrimary}));
      else if(!type.startsWith('pointer'))el.dispatchEvent(new MouseEvent(type,init));
    }
    function release(id){
      const previous=hovered.get(id);
      hovered.delete(id);
      const identity=identityOf(id);
      /* Le contour ne se retire plus ici : il a un seul propriétaire,
         `paintHover`, qui le repose à chaque image d'après l'intention. Deux
         endroits qui posent et retirent la même classe se seraient marchés
         dessus dès que deux mains visent le même élément. Les événements, eux,
         sont inchangés — c'est le chemin du clic. */
      if(previous&&identity&&![...hovered.values()].includes(previous)){
        pointer('pointerout',previous,0,0,0,identity);pointer('mouseout',previous,0,0,0,identity);
      }
    }
    /* Qui **veut** quelque chose, à cet instant : une main qui pince ou qui
       approche. Même définition que celle du résolveur (décision 3), lue de la
       même source, pour qu'« intention » veuille dire la même chose à l'écran
       et dans la géométrie. */
    function intendingHands(){
      const out=new Set();
      for(const contact of (typeof contactsOf==='function'?contactsOf():null)||[])
        if(contact&&(contact.state==='pinching'||contact.state==='pressed'))
          out.add(String(contact.handTrackId));
      return out;
    }
    /* Le contour hérité (`jarvis-hand-hover`), **décision 3 enfin tenue à
       l'écran**.

       Il s'ajoutait pour tout jeton suivi survolant un élément interactif :
       pas de pincement, pas de geste, aucune intention — donc une main qui
       traverse la page entourait chaque bouton au passage, ce qui est
       exactement le curseur permanent que la décision 3 refuse. La preuve
       `previews().length==0` ne disait rien de lui : elle ne parle que du
       nouvel aperçu.

       Deux conditions, et la seconde est de la décision 23 : la main a une
       intention, **et** l'aperçu de cible ne dessine pas déjà cet élément-là.
       Le contour porte la couleur d'accent de la surimpression ; posé autour
       d'un objet que l'aperçu entoure déjà en bleu, en jaune ou en rouge, il
       ajouterait une quatrième couleur sans sens à une règle où la couleur
       *est* le sens. Quand l'aperçu est éteint (décision 24), le chemin de
       clic hérité garde ainsi son seul repère, sous intention.

       Ce qui n'est pas touché : la mesure. `hovered`, les fentes, les
       `pointerover`/`mouseover` et les clics sont ceux d'avant, au mot près.
       C'est de la présentation. */
    function paintHover(){
      const intent=intendingHands();
      const previewed=new Set();
      if(drawing())for(const target of resolved){
        const look=decor.get(`${target.handTrackId}|${target.channel}`);
        if(look&&look.element)previewed.add(look.element);
      }
      const wanted=new Set();
      for(const [id,el] of hovered)
        if(el&&intent.has(String(id))&&!previewed.has(el))wanted.add(el);
      for(const el of outlined)if(!wanted.has(el))el.classList.remove(BH.DOM.hoverClass);
      for(const el of wanted)if(!outlined.has(el))el.classList.add(BH.DOM.hoverClass);
      outlined=wanted;
    }
    /* Plus rien de souligné : l'extinction et la veille ne laissent pas un
       contour derrière elles. */
    function clearOutlines(){
      for(const el of outlined)el.classList.remove(BH.DOM.hoverClass);
      outlined=new Set();
    }
    /* **Où l'objet est, par opposition à ce qu'il est.**

       Le descripteur d'une cible est figé à la descente (décision 13) et il
       doit l'être : c'est lui qui dit *quel objet* et *quelle prise*, et un
       glissement de 30 px ne doit pas changer l'un ni l'autre en cours de
       geste. Son `boundsPx`, lui, n'est pas un descripteur : c'est *où l'objet
       est*, et l'objet, pendant ce temps, bouge — c'est précisément ce que la
       main est en train de lui faire. On relit donc le rectangle de l'élément
       à chaque image, de **la** source (`getBoundingClientRect`), celle que la
       collecte lit elle aussi.

       **Ce n'est plus ce qui fait suivre le cadre**, et il faut le dire ici
       parce que ce fut le cas pendant une version : un cadre qui *suit* est un
       cadre en retard, puisqu'il est dessiné au début de l'image et que la
       manipulation est appliquée à la fin. Le cadre est maintenant un **enfant**
       de ce qu'il surligne (décision 3 ter, module d'aperçu) et n'a plus rien à
       rattraper. Ce rectangle-ci ne sert donc qu'à deux choses honnêtes : borner
       l'épaisseur d'une bande, et rester juste pour ce que `targets()` publie et
       pour les cibles qui, ne pouvant pas porter d'enfant, sont encore dessinées
       en surimpression.

       Un élément disparu du dessin rend un rectangle vide et on garde alors le
       **dernier mesuré** — pas celui de la prise : une fenêtre qui disparaît au
       milieu d'un déplacement laisserait sinon son cadre revenir d'un bond là où
       la main l'avait saisie, ce qui est un mouvement que personne n'a fait. Un
       cadre au coin supérieur gauche, lui, serait pire que les deux. */
    const liveBounds=el=>{
      if(!el||typeof el.getBoundingClientRect!=='function')return null;
      const r=el.getBoundingClientRect();
      const w=Number(r.width),h=Number(r.height);
      if(!(w>0&&h>0))return null;
      return {x:Number(r.left),y:Number(r.top),w,h};
    };

    /* **Décision 3 bis : savoir ce qu'on vise avant de le prendre.**

       La décision 3 refuse un curseur permanent, et elle a raison : un cadre
       qui s'allume autour de chaque bouton qu'une main croise est du bruit. Ce
       qu'elle interdisait sans le vouloir, c'est la seule question qu'une main
       nue ne peut pas résoudre autrement : *suis-je sur le bord, ou dans le
       corps ?* Les deux prises ne font pas la même chose (décisions 8 à 11),
       elles sont séparées par quatorze pixels, et rien à l'écran ne les
       distinguait tant que les doigts n'avaient pas commencé à se refermer —
       trop tard pour corriger sa visée, donc on s'y reprend à plusieurs fois.

       Le survol est donc accordé d'office **à ce qui a des zones** (capsule,
       fenêtre) : c'est l'ensemble des objets où la question se pose. Depuis la
       décision 49 (Slice 05 adaptative), le reste — étoiles, boutons, liens,
       champs — le reçoit aussi, mais **seulement sous une intention de pointer
       établie** : la main qui passe ne s'annonce toujours rien (décision 3), la
       main qui vise voit ce qu'elle prendrait.

       Deux gardes de plus, parce qu'un retour de survol ne doit rien coûter à
       qui ne le regarde pas : il ne vaut que pour le canal **primaire** (le
       secondaire est une intention de clic droit, pas une visée), et le
       balayage du DOM qui le nourrit est **échantillonné** — voir
       `hoverSurvey`. */
    const HOVER_SURVEY_MS=90;
    let hoverAt=-Infinity,hoverList=[];
    /* Les décisions du résolveur pour l'image en cours, main par main, refus
       compris (décision 49), et qui les lit. */
    let frameDecisions=[];
    const decisionSinks=new Map();
    /* Le balayage partagé des images de survol. Sous intention, la collecte
       reste faite sur l'image même : une main qui pince vise, et ce qu'elle
       vise se juge sur des cadres frais. Hors intention, rien ne bouge dans la
       page qu'un balayage de 90 ms raterait — aucune manipulation n'est en
       cours, par définition — et le filtrage par point, lui, refait le tour de
       la liste à chaque image. Ce qui est échantillonné est la lecture d'arbre,
       pas la réponse. */
    function hoverSurvey(now){
      if(now-hoverAt<HOVER_SURVEY_MS)return hoverList;
      hoverAt=now;hoverList=TARGET.survey();
      return hoverList;
    }

    /* Une image de résolution de cible.

       **Décision 3 tenue ici, et visible dans l'arbre** : hors intention, seul
       ce qui a des zones reçoit un cadre, et une main qui ne croise rien de tel
       rend une liste vide, que l'aperçu traduit en *aucun élément*.

       Une main par appel : le filtrage cite en tête la candidate qui est **au
       dessus** au point visé (`elementFromPoint`), et ce classement n'a de
       sens que pour ce point-là. Deux mains mélangées dans une seule liste
       auraient hérité du dessus de l'autre.

       Deux listes en sortent, et c'est voulu : `resolved` — ce que `targets()`
       publie, ce que la Slice 06 ouvre en capture, ce que la Slice 09 mesure et
       ce que la Slice 10 enregistre — ne contient **que** l'intention, comme
       avant. Le survol ne va qu'au dessin. Les confondre aurait fait compter un
       cadre survolé pour une cible atteinte dans le taux de clics visés, et une
       étape de tutoriel « vise un objet » se serait validée sans que personne
       n'ait rien visé. */
    function resolveTargets(tokens){
      frameDecisions=[];
      const contacts=typeof contactsOf==='function'?contactsOf():null;
      const byId=new Map((tokens||[]).map(token=>[String(token.id),token]));
      const now=performance.now();
      const out=[],hovering=[];
      for(const contact of contacts||[]){
        const token=byId.get(String(contact&&contact.handTrackId));
        if(!token)continue;
        /* La main que le résolveur reçoit : une règle du bloc pur
           (`resolverHandOf`), partagée avec le banc d'essai (Slice 08
           adaptative) — intention, survol sous visée, point du jeton. */
        const {intent,hover,hand}=Core.resolverHandOf(contact,token,assistance);
        /* Sans intention **ni survol** on passe quand même la main au
           résolveur : c'est ainsi qu'il **oublie** ce qu'elle tenait, plutôt
           que de le garder jusqu'à la grâce. */
        /* La fenêtre de recherche, pas la portée : une voisine juste hors de
           portée peut rendre une prise ambiguë (décision 49), donc elle doit
           être collectée pour être pesée. */
        const at={x:token.x,y:token.y},reach=resolver.searchRadius(assistance);
        const candidates=intent?TARGET.collect(at,reach)
          :(hover?TARGET.near(hoverSurvey(now),at,reach):[]);
        const decided=resolver.update({now,candidates,hands:[hand]});
        for(const record of resolver.decisions()){
          /* Une identité vide n'a pas de fente (le contrat la refuserait, et un
             refus ici vaudrait la fin de la session) : fente `null`. */
          const lane=handKey(record.handTrackId);
          frameDecisions.push(Object.freeze({...record,slot:lane===null?null:slots.slot(lane),
            pointing:token.pointing===true}));
        }
        for(const target of decided){
          /* **Ce qu'un survol dessine** (décisions 3 bis et 49). Ce qui a des
             zones se montre sous survol comme avant — c'est là que « bord ou
             corps ? » se pose. Le reste (étoiles `point`/`signal`, boutons,
             liens, champs) ne se présélectionne que sous une **intention de
             pointer** établie (`token.pointing === true`, décision 46) : la
             main qui passe ne s'annonce rien, la main qui vise voit ce qu'elle
             prendrait. Un jeton sans `pointing` (console, doubles de test)
             garde la règle d'avant. */
          if(target.hover&&!BH.hasManipulationZones(target.representation)&&token.pointing!==true)continue;
          /* Un **conteneur** ne se présélectionne jamais sous survol : un cadre
             pâle autour de la moitié de l'écran ne dit rien de ce qu'on vise
             (reprise QA). Sous intention il reste une cible de repli. */
          if(target.hover&&target.container)continue;
          /* Le nom et l'arrondi ne sont pas de la géométrie : ils ne traversent
             pas le résolveur, on les relit de la candidate par son renvoi.
             Une cible **figée** n'a plus de candidate sous la main — la main a
             bougé, la collecte ne la voit plus — donc son apparence est gardée
             telle qu'elle était à la descente, comme le descripteur lui-même. */
          const key=`${target.handTrackId}|${target.channel}`;
          let look=decor.get(key);
          if(!target.locked||!look){
            const source=target.ref===null?null:candidates[target.ref];
            /* L'élément voyage avec l'apparence et pour la même raison : il
               n'est pas de la géométrie, il ne traverse pas le contrat (§ 6),
               et une cible figée n'a plus de candidate où le relire. C'est la
               sortie de compatibilité DOM de la Slice 06 qui le consomme. */
            look={name:source?source.name:'',radiusPx:source?source.radiusPx:0,
              element:source?source.element:null};
            decor.set(key,look);
          }
          /* Le seul champ du descripteur qu'on relit : voir `liveBounds`. Le
             dernier mesuré voyage avec l'apparence, pour la même raison qu'elle
             — l'élément peut partir, le cadre doit rester où il était. */
          const measured=liveBounds(look.element);
          if(measured)look.boundsPx=measured;
          /* Sous survol, le nom ne s'affiche que pour un objet de scène : une
             étoile ne montre son titre qu'au survol de la souris, un bouton
             porte déjà le sien. Sous intention, tout ce qui va être saisi est
             nommé (RÈGLE ZÉRO), comme avant. */
          const named=!target.hover||target.kind==='scene_object';
          const bounds=measured||look.boundsPx||target.boundsPx;
          /* Le nom d'une étoile ne se pose pas sur une voisine (reprise QA) :
             dessous, sinon dessus, sinon pas de nom. */
          const pointlike=TARGET.POINTLIKE.includes(String(target.representation));
          const others=hover&&!intent?hoverSurvey(now):candidates;
          const side=named&&pointlike?TARGET.nameSide(bounds,look.name,others):'below';
          const drawn={...target,boundsPx:bounds,
            feedback:BH.feedbackRole(target.region,target.channel),
            name:named&&side!==null?look.name:'',nameSide:side||'below',radiusPx:look.radiusPx};
          (target.hover?hovering:out).push(drawn);
        }
      }
      const live=new Set([...out,...hovering].map(t=>`${t.handTrackId}|${t.channel}`));
      for(const key of [...decor.keys()])if(!live.has(key))decor.delete(key);
      resolved=out;
      /* **Décision 3 ter : le surlignage est un enfant de ce qu'il surligne.**
         L'élément ne voyage pas dans la liste — un nœud du DOM n'a rien à faire
         dans ce que le résolveur publie ni dans ce que le moteur de captures
         reçoit (contrat § 6) — il se **demande**, par clé, et seul le dessin le
         demande. `decor` est déjà l'endroit où l'apparence d'une cible vit, y
         compris figée ; c'est donc lui qui répond. */
      preview.render(drawing()?[...out,...hovering]:[],
        key=>{const look=decor.get(key);return look?look.element:null});
      /* Les lecteurs de décisions (télémétrie de séance, exercice de
         sélection) : posés pendant un parcours seulement, donc hors parcours
         la table est vide et rien n'est construit. Un lecteur qui lève ne
         coupe pas la boucle d'images — il se dit et se saute. */
      if(decisionSinks.size){
        const records=Object.freeze(frameDecisions.slice());
        for(const [name,sink] of [...decisionSinks]){
          try{sink(records,now)}
          catch(error){console.warn(`[barehands] lecteur de décisions de cible « ${name} » a levé`,error)}
        }
      }
    }

    /* ------------------------------------------------ Slice 06 : captures

       Le moteur est **pur** et vit dans le bloc ci-dessus ; ce qui suit est ce
       que seule la page peut faire : tenir le cadre de la scène (monde) et
       rendre des événements du DOM pour le contenu (compatibilité). */

    /* L'élément de chaque cible **figée**, gardé à part de `decor` : `decor`
       est élagué sur ce que le résolveur rend encore, et une capture qui se
       ferme n'a plus de cible — son `drag_end` et son clic arriveraient alors
       sans élément. C'est le relâchement du moteur qui l'élague, pas l'image. */
    const elements=new Map();
    const elementFor=target=>{
      if(!target)return null;
      const entry=elements.get(`${target.handTrackId}|${target.channel}`);
      return entry||null;
    };
    const scrollHost=el=>{
      let node=el;
      while(node&&node.nodeType===1){
        const canScroll=(node.scrollHeight-node.clientHeight>1)||(node.scrollWidth-node.clientWidth>1);
        if(canScroll){
          const style=typeof getComputedStyle==='function'?getComputedStyle(node):null;
          const overflow=style?`${style.overflowY} ${style.overflowX}`:'auto';
          if(/auto|scroll|overlay/.test(overflow))return node;
        }
        node=node.parentElement;
      }
      return null;
    };

    /* Le monde de la scène : `window.JarvisScene.frames`, publié par
       `control_center_scene_page.js`. Il est lu **à l'appel** et non au
       chargement, parce que la page de scène est insérée après ce module
       (ordre `contracts → target → barehands → scene page`) — et parce qu'elle
       reste inerte tant que `scene.enabled` est faux, auquel cas il n'y a
       simplement pas de cadre à tenir. */
    let warnedNoScene=false;
    const frames=()=>{
      const scene=window.JarvisScene;
      const api=scene&&scene.frames;
      if(!api&&!warnedNoScene){warnedNoScene=true;
        console.warn('[barehands] la scène n’expose pas de cadres manipulables : aucun objet ne se déplacera')}
      return api||null;
    };
    const sceneCall=(name,fallback,...args)=>{
      const api=frames();
      if(!api||typeof api[name]!=='function')return fallback;
      try{return api[name](...args)}
      catch(error){console.warn('[barehands] scène :',name,error);return fallback}
    };
    /* **Le cadre d'entraînement de la calibration** (Slice 07), quand il y en a
       un — c'est-à-dire pendant l'étape « Manipulation de fenêtre », et jamais
       autrement. Il est interrogé **avant** la scène, et c'est là toute la
       garantie du bac à sable : tant qu'il revendique son identifiant, aucune
       des quatre portes de `JarvisScene.frames` n'est traversée pour lui, donc
       `commitUserGeometry` ne peut pas l'atteindre et rien ne part vers Core.
       La garantie est **structurelle** — elle ne dépend pas de ce que la
       calibration pense à ne pas faire.

       `viewport` n'est **pas** détournée, et c'est délibéré (divergence D4) :
       l'échelle pixels → unités appartient à la scène, elle est la même pour le
       cadre d'entraînement et pour un vrai cadre, et c'est ce qui fait que le
       geste appris ici est le geste qui marchera là-bas. Scène éteinte, elle
       vaut `null` et la calibration passe l'étape en le disant, plutôt que
       d'inventer une échelle.

       Nul hors calibration : le coût est alors un test de `null` par prise. */
    let practice=null;
    const held=objectId=>practice&&practice.owns(objectId)?practice:null;
    const world={
      begin(objectId){const bench=held(objectId);
        return bench?bench.world.begin(objectId):sceneCall('begin',null,objectId)},
      preview(objectId,box,mode){const bench=held(objectId);
        return bench?bench.world.preview(objectId,box,mode):sceneCall('preview',null,objectId,box,mode)},
      commit(objectId,box,mode){const bench=held(objectId);
        return bench?bench.world.commit(objectId,box,mode):sceneCall('commit',null,objectId,box,mode)},
      cancel(objectId){const bench=held(objectId);
        return bench?bench.world.cancel(objectId):sceneCall('cancel',null,objectId)},
      viewport:()=>sceneCall('viewport',null),
    };
    /* L'échelle de la scène, publiée. Le banc d'entraînement en a besoin pour
       deux choses — savoir s'il peut ouvrir (divergence D4) et peindre son
       cadre — et il doit la lire **par la même porte** que le moteur : deux
       lectures de l'échelle qui divergeraient dessineraient le cadre ailleurs
       que là où le moteur croit l'avoir mis. */
    const sceneViewport=()=>world.viewport();

    /* Sortie de **compatibilité** DOM (architecture §7). Le modèle de
       manipulation n'est pas fait d'événements de pointeur synthétiques : ceux
       qui restent servent le **contenu**, là où la page d'aujourd'hui écoute
       déjà une souris.

       Le **clic** passe par ici depuis qu'il ne vient plus du détecteur hérité
       (`createPinchDetector`) : ce dernier cliquait à l'entrée du contact, sur
       le rapport brut, sans aucune des portes du moteur d'intention. `CLICK` est
       rangé et livré après l'image, par `click()`, au point visé à la
       descente. `move`/`resize` n'ont pas d'équivalent DOM : c'est la scène qui
       les applique. */
    /* **Décision 70 : la pression dans le vide**, livrée à la page. Est vide
       une descente primaire dont la décision du résolveur, sur cette image,
       est `none` ou `out_of_reach` : rien d'actionnable à portée. Un refus
       pour **ambiguïté** n'est pas du vide — la main visait entre deux
       voisines, et fermer le menu qu'elle essayait d'atteindre serait la
       mauvaise réponse. Aucune zone de prise n'est élargie : c'est la même
       décision que celle qui dessine l'aperçu. La page reçoit un
       `CustomEvent` sur `document` (`EMPTY_PRESS_DOM_EVENT`), jamais un
       `mousedown` synthétique sur ce qui se trouve sous le point. */
    const EMPTY_REASONS=new Set(['none','out_of_reach']);
    function emptyPress(event){
      const decision=frameDecisions.find(record=>String(record.handTrackId)===String(event.handTrackId)
        &&String(record.channel)===BH.PINCH_CHANNEL.PRIMARY);
      /* Pas de décision pour cette main sur cette image : on ne sait pas ce
         qu'il y avait sous elle, donc on ne dit rien. */
      if(!decision||!EMPTY_REASONS.has(decision.reason))return;
      if(typeof document==='undefined'||typeof document.dispatchEvent!=='function'
        ||typeof CustomEvent!=='function')return;
      try{
        document.dispatchEvent(new CustomEvent(BH.EMPTY_PRESS_DOM_EVENT,
          {detail:{x:event.x,y:event.y,channel:BH.PINCH_CHANNEL.PRIMARY}}));
      }catch(error){
        /* Un écouteur de la page qui lève ne doit pas arrêter le suivi (une
           levée dans la boucle d'images vaut la fin de la session). */
        console.warn('[barehands] pression dans le vide : écouteur de la page en échec',error);
      }
    }

    const dom={
      scrollable(target){
        const el=elementFor(target);
        return !!el&&!!scrollHost(el);
      },
      emit(event,context){
        if(event.type===BH.INTERACTION.EMPTY_PRESS){emptyPress(event);return}
        const el=elementFor(context&&context.target);
        const identity=identityOf(event.handTrackId);
        if(!el||!identity)return;
        const x=event.x,y=event.y;
        if(event.type===BH.INTERACTION.CLICK){
          const down=context&&context.down;
          const at=down&&Number.isFinite(down.x)&&Number.isFinite(down.y)?down:{x,y};
          pendingClicks.push({id:event.handTrackId,x:at.x,y:at.y});
          return;
        }
        if(event.type===BH.INTERACTION.CONTEXT){
          /* Décision 21 : le clic droit est un doigt. Le menu contextuel de la
             page l'écoute par `contextmenu`, comme pour une souris. */
          pointer('contextmenu',el,x,y,0,identity,2);
          return;
        }
        if(event.type===BH.INTERACTION.DRAG_START){
          pointer('pointerdown',el,x,y,1,identity);pointer('mousedown',el,x,y,1,identity);
          return;
        }
        if(event.type===BH.INTERACTION.DRAG_MOVE){
          pointer('pointermove',el,x,y,1,identity);pointer('mousemove',el,x,y,1,identity);
          return;
        }
        if(event.type===BH.INTERACTION.DRAG_END){
          /* La perte donne une annulation, jamais un relâchement : un `pointerup`
             déclencherait l'action que l'arrêt vient d'interrompre. */
          if(context&&context.cancelled)pointer('pointercancel',el,x,y,0,identity);
          else{pointer('pointerup',el,x,y,0,identity);pointer('mouseup',el,x,y,0,identity)}
          return;
        }
        if(event.type===BH.INTERACTION.SCROLL){
          const host=scrollHost(el);
          if(!host)return;
          /* Un défilement synthétique ne défile pas : un `wheel` non approuvé
             est ignoré par le navigateur. On défile donc **pour de vrai** — la
             main tire le contenu — et l'événement part quand même, pour qui
             l'écoute. */
          host.scrollTop-=event.dy;host.scrollLeft-=event.dx;
          if(typeof WheelEvent==='function')
            host.dispatchEvent(new WheelEvent('wheel',{bubbles:true,cancelable:true,composed:true,
              clientX:x,clientY:y,deltaX:-event.dx,deltaY:-event.dy}));
          return;
        }
        if(event.type===BH.INTERACTION.SELECT){
          /* Sélectionner, c'est désigner : un champ prend le focus et se
             sélectionne, le reste se contente de l'événement sémantique. La
             sélection de texte fine appartient à un outil (contrat § 8), pas à
             une main nue en V1. */
          if(typeof el.focus==='function'){try{el.focus({preventScroll:true})}catch(_error){}}
          if(typeof el.select==='function'){try{el.select()}catch(_error){}}
        }
      },
    };

    const engine=Core.createInteractionEngine({
      contracts:BH,geometry:GEOMETRY,world,dom,
      slotOf:id=>{const key=handKey(id);return key===null?null:slots.slot(key)},
      /* Le contact est rendu : la cible figée et son élément le sont aussi. */
      onRelease:(handTrackId,channel)=>{
        resolver.release(handTrackId,channel);
        elements.delete(`${handTrackId}|${channel}`);
      },
    });
    let interactions=[];

    /* Une image du moteur de captures, après la résolution de cible : elle lit
       les contacts et les événements de la Slice 04, et les cibles **figées** de
       la Slice 05. Les deux dans le même instant, comme le survol. */
    function runCaptures(tokens){
      for(const target of resolved){
        if(!target.locked)continue;
        const key=`${target.handTrackId}|${target.channel}`;
        if(elements.has(key))continue;
        const look=decor.get(key);
        if(look&&look.element)elements.set(key,look.element);
      }
      const step=engine.update({now:performance.now(),tokens,
        targets:resolved,
        contacts:typeof contactsOf==='function'?contactsOf()||[]:[],
        events:typeof pinchOf==='function'?pinchOf()||[]:[]});
      interactions=step.interactions;
      return step;
    }

    return {
      hover(tokens){
        const live=new Set();
        for(const token of tokens){
          live.add(token.id);
          const identity=identityOf(token.id);
          const raw=targetAt(token.x,token.y);
          const el=raw&&raw.closest(INTERACTIVE);
          /* Sans fente, la main est suivie mais ne pointe pas : pas d'anneau
             de survol non plus, sans quoi la surimpression promet un clic que
             rien n'enverra. Inatteignable tant que `numHands` vaut
             `MAX_HANDS` ; vrai dès que l'un des deux monte. */
          token.hover=!!el&&!!identity;
          if(hovered.get(token.id)===el)continue;
          release(token.id);
          if(el&&identity){
            hovered.set(token.id,el);
            pointer('pointerover',el,token.x,token.y,0,identity);pointer('mouseover',el,token.x,token.y,0,identity);
          }
        }
        for(const id of [...hovered.keys()])if(!live.has(id))release(id);
        // Une main partie rend sa fente : deux mains qui vont et viennent en
        // retrouvent toujours une. Les identités vides sont écartées avant
        // d'arriver au contrat, qui les refuserait — et ce refus-là tomberait
        // dans la boucle d'images, où il vaut la fin de la session.
        slots.retain([...live].map(handKey).filter(key=>key!==null));
        /* La cible se résout sur la **même image** que le survol et sur les
           mêmes jetons : deux lectures du même instant donneraient deux
           réponses pour un seul geste. */
        resolveTargets(tokens);
        /* Le contour hérité se repose **après** la résolution : il a besoin de
           savoir ce que l'aperçu dessine déjà (décision 23). */
        paintHover();
        /* Puis ce que les mains **tiennent** (Slice 06). Après la résolution,
           jamais avant : une capture s'ouvre sur la cible figée de cette
           image-là. */
        runCaptures(tokens);
        /* L'image est finie et ses interactions sont rangées : c'est
           **maintenant** qu'un parcours peut les constater (Slice 09). Une
           levée du lecteur ne doit pas arrêter le suivi — un refus codé dans
           la boucle d'images vaut la fin de la session (leçon des Slices 02
           et 04) — donc elle se dit et se saute. */
        if(frameSink){
          try{frameSink()}
          catch(error){console.warn('[barehands] lecteur de fin d’image',error)}
        }
      },
      /* Un vrai clic : la séquence qu'enverrait une souris, sur l'élément exact
         sous le jeton (les écouteurs, labels, cases et liens réagissent). */
      click({id,x,y}){
        /* **Décision 13.** Une main qui tient un cadre ne clique pas dessus en
           le relâchant. Le moteur ne publie déjà pas `CLICK` pour une capture
           qui a conduit (`closeCapture`) ; cette porte-ci reste le filet de la
           livraison, pour tout appelant qui passerait un clic d'ailleurs. */
        if(engine.drivenHands().includes(String(id)))return false;
        const raw=targetAt(x,y);
        const identity=identityOf(id);
        /* Deux échecs différents rendaient le même `false` muet. « Rien sous
           le jeton » est la normale ; « cette main n'a pas de fente » est une
           panne, et elle se dit au moins une fois à la console plutôt que de
           faire passer une main pour inerte. */
        if(!identity){
          if(!warnedUnslotted){warnedUnslotted=true;
            console.warn('[barehands] main sans fente de pointeur : son clic est perdu',id)}
          return false;
        }
        if(!raw)return false;
        pointer('pointerdown',raw,x,y,1,identity);pointer('mousedown',raw,x,y,1,identity);
        const focusable=raw.closest('button,a[href],input,select,textarea,summary,[tabindex]');
        if(focusable&&typeof focusable.focus==='function'){try{focusable.focus({preventScroll:true})}catch(_error){}}
        pointer('pointerup',raw,x,y,0,identity);pointer('mouseup',raw,x,y,0,identity);pointer('click',raw,x,y,0,identity);
        return true;
      },
      /* Fente de pointeur d'une main, pour qui publie un événement de contact
         (Slice 04) : le bloc pur ne connaît pas les fentes, et une fente
         inventée volerait un `pointerId` à l'autre main. `null` = pas de
         fente, ce que `createPinchEvent` accepte. */
      slotOf(id){const key=handKey(id);return key===null?null:slots.slot(key)},
      /* Où lire l'intention. Le contrôleur range la sortie des moteurs avant
         d'appeler `hover`, donc cette source rend bien les contacts de l'image
         en cours (Slice 04 : `contacts[].state`). */
      readContacts(fn){contactsOf=typeof fn==='function'?fn:null},
      /* Même couture pour les **événements** de contact : ce sont eux qui font
         descendre et remonter une capture (Slice 04 : `pinch().events`). */
      readPinch(fn){pinchOf=typeof fn==='function'?fn:null},
      /* **La fin d'une image d'interaction** (Slice 09). Troisième couture du
         même genre, et elle existe parce que `interactions()` ne décrit qu'un
         **instant** : elle est vidée à chaque image, donc un lecteur qui
         n'échantillonne que toutes les 500 ms rate quasiment tous les clics.
         Le tutoriel doit constater des gestes ; il lui faut donc la cadence
         des images, pas celle d'une minuterie.

         Appelée à la fin de `hover`, où `runCaptures` vient de ranger les
         interactions de l'image — au même endroit et pour la même raison que
         `contactsOf` est lu là. Non branchée, elle ne coûte rien : hors
         parcours le test `typeof` échoue et rien n'est appelé, exactement
         comme `deps.onMeasure` côté contrôleur. Elle ne transporte **aucun**
         argument : ce qu'un lecteur a le droit de constater, il va le chercher
         par les portes publiques. */
      afterFrame(fn){
        /* Sans argument, elle **se relit** — même idiome que `targetPreview`
           sur la surface. Sans cette lecture, « la couture est déposée à la
           sortie » et « elle reste branchée pour toute la session » s'écrivent
           pareil : un parcours fini laisserait une fermeture vivante appelée à
           chaque image, pour rien, et rien ne le dirait. */
        if(fn===undefined)return !!frameSink;
        frameSink=typeof fn==='function'?fn:null;
        return !!frameSink;
      },
      /* Décision 24. Éteindre l'aperçu retire ce qui est dessiné **tout de
         suite** : laisser le dernier cadre à l'écran jusqu'à la prochaine
         image ferait d'un réglage appliqué et d'un réglage sans effet la même
         chose pendant une seconde. */
      showTargets(value){
        const next=value!==false;
        /* Un **changement** de réglage pendant qu'un exercice force l'aperçu
           est le choix de l'utilisateur : il reprend la main, le forçage
           tombe. Une composition qui repousse la même valeur (un essai, par
           exemple) ne touche pas au forçage. */
        if(next!==previewOn&&previewForced){previewForced=false;
          barehandsLog('info','calibration.selection_preview_released',{targetPreview:next,reason:'setting_changed'})}
        previewOn=next;
        if(!drawing())preview.clear();
        return previewOn;
      },
      /* Le forçage d'un exercice (voir `previewForced`). Rend l'état forcé. */
      forcePreview(on){
        previewForced=on===true;
        if(!drawing())preview.clear();
        return previewForced;
      },
      previewForced(){return previewForced},
      /* Lisible, pas seulement écrivable : un réglage qu'on ne peut que poser
         ne se distingue pas d'un réglage qu'on n'a pas posé. */
      targetsShown(){return previewOn},
      /* Décision 25. L'outil appartient au moteur de captures — c'est lui qui
         décide ce qu'une prise de corps veut dire. La page ne fait que le lui
         passer : une seconde mémoire d'outil ici donnerait deux réponses à la
         même question, dont une seule serait lue. */
      setTool(value){return engine.setTool(value)},
      tool(){return engine.tool()},
      /* Assistance des réglages (contrat § 9), bornée par le contrat lui-même
         si la Slice 07 la fait passer par `normalizeSettings`. */
      setAssistance(value){
        const n=Number(value);
        if(Number.isFinite(n))assistance=Math.max(0,Math.min(1,n));
        return assistance;
      },
      /* Bandes de zone (essai de la Slice 04 adaptative), portées au **vrai**
         résolveur ; une paire inversée est refusée par `options()`. */
      configureTargets(next){resolver.configure(next||{})},
      /* **Qui lit les décisions de cible** (décision 49), par nom : la
         télémétrie de séance et l'exercice de sélection. `fn(records, now)`
         reçoit, à chaque image, une ligne par main visée (refus compris) ;
         `null` retire le lecteur. Rend le nombre de lecteurs. */
      observeTargets(name,fn){
        if(typeof fn==='function')decisionSinks.set(String(name),fn);
        else decisionSinks.delete(String(name));
        return decisionSinks.size;
      },
      /* Ce que la résolution de cible applique vraiment : l'assistance et les
         deux bandes, relues là où elles agissent. */
      targetOptions(){return Object.freeze({assistance,...resolver.options()})},
      /* Ce que la Slice 06 consommera : une cible par main **et par canal**,
         figée dès la descente. Vide hors intention (décision 3). */
      targets(){return resolved},
      /* **Poser ou retirer le cadre d'entraînement** (Slice 07). Posée ici
         parce que c'est ici que vit la façade `world` du moteur, et nulle part
         ailleurs : un second propriétaire de ce routage aurait pu laisser un
         cadre d'entraînement branché après la calibration, c'est-à-dire un
         objet fantôme qui intercepterait un identifiant de la scène.
         `usePractice(null)` le retire, et la calibration le fait sur **tous**
         ses chemins de sortie. Rend `true` tant qu'un cadre est branché. */
      usePractice(frame){
        practice=frame&&typeof frame.owns==='function'&&frame.world?frame:null;
        return !!practice;
      },
      practising(){return !!practice},
      /* L'échelle de la scène, par la **même** porte que le moteur. */
      viewport(){return sceneViewport()},
      /* Ce que les mains tiennent et ce qu'elles produisent (Slice 06). */
      captures(){return engine.capturedHands()},
      interactions(){return interactions},
      /* RÈGLE ZÉRO : une manipulation refusée (deux mains sur la même prise,
         axes neutralisés, objet sorti du dessin) doit se voir. La raison remonte
         à la surimpression, telle quelle, comme celle d'un geste étouffé. */
      refusal(){const list=engine.refusals();return list.length?list[0].reason:''},
      clear(){
        clearOutlines();
        for(const id of [...hovered.keys()])release(id);
        /* Tout ce qui est tenu est **annulé**, jamais relâché : aucune géométrie
           n'est validée par une extinction ou un retour en veille. */
        engine.cancelAll(typeof performance!=='undefined'?performance.now():0);
        engine.reset();
        slots.clear();resolver.reset();preview.clear();decor.clear();elements.clear();
        /* Le balayage échantillonné meurt avec le reste : une session reprise
           ne doit pas filtrer les cadres de la page d'avant. */
        hoverAt=-Infinity;hoverList=[];
        resolved=[];interactions=[];pendingClicks=[];frameDecisions=[];
      },
      /* Les clics décidés depuis le dernier appel, une seule fois chacun. */
      takeClicks(){const taken=pendingClicks;pendingClicks=[];return taken},
    };
  }

  /* Le flux de la caméra ouverte, pour la vue que la calibration montre au
     centre (`cameraView`) : la même capture, un second `<video>` visible. */
  let liveStream=null;
  function cameraView(){
    if(!liveStream||!liveStream.active)return null;
    const el=document.createElement('video');
    el.muted=true;el.playsInline=true;el.autoplay=true;
    el.setAttribute('aria-label','Ce que voit la caméra');
    el.srcObject=liveStream;
    el.play().catch(()=>{});
    return el;
  }
  function attachVideo(stream){
    liveStream=stream;
    return new Promise((resolve,reject)=>{
      const el=document.createElement('video');
      el.muted=true;el.playsInline=true;el.autoplay=true;el.setAttribute('aria-hidden','true');
      el.style.cssText='position:fixed;left:-8px;top:-8px;width:4px;height:4px;opacity:0;pointer-events:none';
      const handle={element:el,get width(){return el.videoWidth||640},get height(){return el.videoHeight||480},
        currentTime:()=>el.currentTime,dispose(){try{el.pause()}catch(_error){}el.srcObject=null;el.remove()}};
      const timer=setTimeout(()=>{handle.dispose();reject(Object.assign(new Error('La vidéo ne démarre pas'),{code:'camera_busy'}))},10000);
      el.addEventListener('loadeddata',()=>{clearTimeout(timer);el.play().catch(()=>{});resolve(handle)},{once:true});
      el.srcObject=stream;document.body.appendChild(el);
    });
  }

  /* MediaPipe envoie chaque image vidéo au modèle par une texture WebGL, **même
     avec le délégué CPU**. Sans aucun contexte WebGL (accélération graphique
     coupée, pilote sur liste noire), le repli CPU se charge sans broncher et la
     première image lève `reading 'activeTexture'` dans le wasm — ce que la
     boucle lisait « Suivi interrompu », une cause inventée (constaté le
     25/09/2026). On le demande donc avant, et la panne se dit sous son nom. */
  function webglAvailable(){
    try{
      const canvas=document.createElement('canvas');
      const gl=canvas.getContext('webgl2')||canvas.getContext('webgl');
      if(!gl)return false;
      const lose=gl.getExtension('WEBGL_lose_context');
      if(lose)lose.loseContext();
      return true;
    }catch(_error){return false}
  }
  let visionModule=null;
  async function createLandmarker(){
    const state=await api(API);
    applyAssets(state);
    if(!state.assets||!state.assets.installed)throw Object.assign(new Error('assets manquants'),{code:'assets_missing'});
    if(!webglAvailable())
      throw Object.assign(new Error('aucun contexte WebGL (webgl2 ni webgl) : MediaPipe ne peut pas lire la vidéo'),
        {code:'webgl_unavailable'});
    let mod;
    try{
      if(!visionModule)visionModule=import(`${ASSET_BASE}/vision_bundle.mjs`);
      mod=await visionModule;
    }catch(error){visionModule=null;throw Object.assign(new Error(String(error&&error.message||error)),{code:'assets_missing'})}
    const fileset=await mod.FilesetResolver.forVisionTasks(`${ASSET_BASE}/wasm`);
    const settings=delegate=>({
      baseOptions:{modelAssetPath:`${ASSET_BASE}/models/hand_landmarker.task`,delegate},
      runningMode:'VIDEO',numHands:2,minHandDetectionConfidence:.6,minHandPresenceConfidence:.5,minTrackingConfidence:.5,
    });
    try{return await mod.HandLandmarker.createFromOptions(fileset,settings('GPU'))}
    catch(_gpu){return await mod.HandLandmarker.createFromOptions(fileset,settings('CPU'))}
  }

  const view={enabled:false,assets:null,busy:false,error:'',
    /* Slice 07. Les réglages tels que le serveur les a rendus, normalisés par
       le contrat. `enabled` en est un : il garde son champ à part parce que
       tout le reste de ce fichier le lit déjà là, et les deux sont tenus
       ensemble par `applyServerState`. */
    settings:BH.normalizeSettings(),
    /* La dernière trace de diagnostic envoyée, ou l'échec de son envoi
       (Slice 10). `null` tant que personne n'a enregistré, pour que « rien
       n'a été enregistré » ne se dessine pas comme « tout va bien ». */
    trace:null,
    /* Ce que le serveur a **lu** dans le fichier, par opposition à ce qu'il
       écrit : `null` tant qu'on ne lui a pas parlé, pour que « on ne sait pas
       encore » ne se dessine pas comme « tout va bien ». */
    stored:null,
    /* Le profil de calibration (Slice 08). `null` tant qu'on ne l'a pas relu :
       « pas encore demandé » et « rien de calibré » ne se dessinent pas pareil. */
    profile:null,profileError:'',
    /* La **dernière commande vocale**, telle que le canal l'a constatée
       (Slice 09, Issue « une commande vocale ne se voit pas à l'écran »).
       `null` tant qu'aucune n'est passée : « jamais » et « la dernière a
       échoué » ne se dessinent pas pareil. */
    voice:null,
    status:{state:'off',code:'off',title:Core.MESSAGES.off.title,message:Core.MESSAGES.off.detail,error:null}};

  /* Une seule instance, nommée : la surimpression et l'interaction sont des
     dépendances du contrôleur, mais l'interaction est aussi ce qui détient
     l'allocateur de fentes, que la publication des contacts (Slice 04) doit
     interroger. */
  const overlayView=createOverlay(),interactionView=createInteraction();
  /* **La main pilote Symphonia** (contrat C4, `Core.createInteractionRoute`) :
     le contrôleur parle à cette interaction routée, jamais directement à la
     couche DOM. Non coupée, elle lui passe tout ; coupée (cible `symphonia`,
     décidée par `control_center_barehands_remote.js`), la page de Maestro ne
     reçoit plus rien et chaque image part au lecteur des images. `controller`
     n'est lu qu'à l'appel, une fois construit. */
  const interactionRoute=Core.createInteractionRoute({dom:interactionView,
    semantics:()=>controller.semantics(),now:()=>performance.now(),
    viewport:()=>({width:window.innerWidth,height:window.innerHeight}),
    log:(level,event,data)=>barehandsLog(level,event,data)});
  /* Le lecteur du bloc `barehands` de `/api/status` pour le flux de la main
     (`remote_consumer`) : posé par `control_center_barehands_remote.js`, appelé
     par `gate` à chaque battement, avant toute autre décision. */
  let remoteStatusSink=null;

  /* **Un seul chemin vers le moteur** (Slice 07, refondu par la Slice 04
     adaptative, décision 48) : `Core.createEffectivePath`. Réglages
     enregistrés, profil enregistré, couche de session console et delta
     d'essai se composent dans `Core.composeEffective` — la seule fonction qui
     sache ce que `sensitivity`, `travelSlopNorm`, un seuil par main ou une
     valeur d'essai font au moteur — et le résultat est porté à **tous** ses
     lecteurs : le contrôleur (`configure`), les seuils par main
     (`handOverrides`), la résolution de cible et la surimpression. Le
     gestionnaire d'essai (READINESS D2 : il vit ici parce que le moteur vit
     ici) range par les **mêmes** portes que l'écran : `saveProfile` (profil
     v3) et `saveSettings` (réglages v2). Un essai est éphémère : un
     rechargement ou une sortie de calibration sans acceptation le défait. */
  /* Fin de calibration : la posture relevée pendant la séance cède la place à
     celle du profil (enregistrée, ou l'ancienne si la séance est abandonnée). */
  function forgetSessionPosture(){
    try{if(path.clearSession(['wakePosture']))path.apply()}
    catch(error){console.warn('[barehands] posture de réveil de séance non retirée',error)}
  }
  const path=Core.createEffectivePath({contracts:BH,controller:()=>controller,
    interaction:interactionView,overlay:overlayView,
    settings:()=>view.settings,profile:()=>view.profile,viewportWidth:()=>window.innerWidth,
    persistProfile:payload=>saveProfile(payload,{source:'trial'}),
    persistSettings:patch=>saveSettings(patch,{source:'trial'}),
    now:()=>Date.now(),log:(level,event,data)=>barehandsLog(level,event,data)});

  /* **Un clic s'entend** (retour utilisateur du 28/09) : l'anneau ou le rouge
     d'un clic ne se voient pas toujours, surtout pendant qu'on regarde sa
     main. Un « tic » bref pour le pincement pouce-index, un « toc-toc » plus
     grave pour le pouce-majeur (clic droit). Synthétisés (Web Audio) : aucun
     fichier à servir. Le contexte audio naît au premier appui — la page a déjà
     reçu un geste de l'utilisateur (ouvrir Bare Hands) — et un navigateur qui
     le refuse laisse le clic muet, jamais le suivi arrêté. */
  const clickSound=(()=>{
    let ctx=null,failed=false,mutedNoticed=false;
    /* **Chrome tient un contexte audio suspendu tant que la page n'a pas reçu
       un vrai geste** (clic de souris, touche) — un clic Bare Hands n'en est
       pas un. Un son programmé dans un contexte suspendu ne part pas : il
       attend, et sortait des secondes plus tard, au premier vrai geste, ou
       jamais (retour utilisateur du 28/09). Le contexte est donc créé et
       repris au premier vrai geste, et un appui pendant qu'il est suspendu ne
       programme **rien** : pas de son vaut mieux qu'un son en retard. */
    const unlock=()=>{
      try{
        const Ctx=window.AudioContext||window.webkitAudioContext;
        if(!Ctx)return;
        if(!ctx)ctx=new Ctx();
        if(ctx.state==='suspended')ctx.resume().catch(()=>{});
      }catch(_error){/* intentional: retried on the next press, where a failure is logged */}
    };
    for(const type of ['pointerdown','keydown'])
      window.addEventListener(type,unlock,{capture:true,passive:true});
    function blip(at,freq,ms,gain){
      const osc=ctx.createOscillator(),amp=ctx.createGain();
      osc.type='triangle';osc.frequency.setValueAtTime(freq,at);
      osc.frequency.exponentialRampToValueAtTime(freq*.6,at+ms/1000);
      amp.gain.setValueAtTime(gain,at);amp.gain.exponentialRampToValueAtTime(.0001,at+ms/1000);
      osc.connect(amp).connect(ctx.destination);
      osc.start(at);osc.stop(at+ms/1000+.02);
    }
    return channel=>{
      if(failed)return;
      try{
        const Ctx=window.AudioContext||window.webkitAudioContext;
        if(!Ctx){failed=true;return}
        if(!ctx)ctx=new Ctx();
        if(ctx.state!=='running'){
          ctx.resume().catch(()=>{});
          if(!mutedNoticed){
            mutedNoticed=true;
            barehandsLog('info','barehands.click_sound_suspended',{state:ctx.state});
            if(typeof toast==='function')toast({title:'Sons de clic en attente',
              sub:'Le navigateur bloque le son tant que la page n’a pas reçu un vrai clic : cliquez une fois dans la page avec la souris.',
              kind:'warn',ms:8000});
          }
          return;
        }
        const t=ctx.currentTime+.005;
        if(channel===BH.PINCH_CHANNEL.SECONDARY){blip(t,760,45,.16);blip(t+.075,620,45,.16)}
        else blip(t,1800,32,.14);
      }catch(error){
        failed=true;
        barehandsLog('warn','barehands.click_sound_unavailable',{error:String(error&&error.message||error)});
      }
    };
  })();

  const controllerDeps={
    onPress:channel=>clickSound(channel),
    getUserMedia:navigator.mediaDevices&&typeof navigator.mediaDevices.getUserMedia==='function'
      ?constraints=>navigator.mediaDevices.getUserMedia(constraints):null,
    /* Les durées du cycle de vie viennent du contrat, pas des défauts du
       moteur : un seul endroit les fixe (décisions 5, 7). La cadence du
       guetteur les rejoint — c'est elle que l'onglet promet « 5 images par
       seconde », et une promesse affichée ne se règle pas ailleurs. */
    options:{sleepTimeoutMs:BH.SLEEP_TIMEOUT_MS,wakeHoldMs:BH.WAKE_HOLD_MS,
      wakeIntervalMs:BH.WAKE_INTERVAL_MS},
    createLandmarker,attachVideo,
    overlay:overlayView,interaction:interactionRoute,
    /* La couture de la Slice 04, branchée par la Slice 06 : les mains qui
       tiennent une capture. Un geste global se tait pendant qu'une main
       manipule (contrat § 4, `GESTURE_RULES`), sauf la main ouverte — une
       manipulation qu'on ne peut pas abandonner serait un piège. Par la route :
       la cible `symphonia` ne tient aucune capture dans cette page. */
    captures:()=>interactionRoute.captures(),
    /* **Les seuils par main entrent par ici** (Slice 08, décision 28), lus
       sur la composition effective (Slice 04 adaptative) : essai > profil de
       la main > défaut du moteur (`null`), par paire complète — mélanger un
       seuil mesuré et un défaut peut inverser `press < release`, que
       `options()` refuse. Le moteur ne sait pas ce qu'est un profil ni un
       essai : il demande « quelles surcharges pour cette main, sur ce canal ». */
    handOverrides:(handedness,channel)=>path.handOverrides(handedness,channel),
    requestFrame:fn=>requestAnimationFrame(fn),cancelFrame:id=>cancelAnimationFrame(id),
    now:()=>performance.now(),viewport:()=>({width:window.innerWidth,height:window.innerHeight}),
    onStatus:onStatus,
  };
  const controller=Core.createController(controllerDeps);

  /* La cible se résout dans l'adaptateur DOM, qui est le seul à pouvoir lire
     la page — mais l'**intention** vient des moteurs, que le contrôleur
     possède. Le branchement se fait donc ici, après les deux, plutôt qu'en
     ajoutant une dépendance au contrôleur : le bloc pur n'a pas à connaître
     l'aperçu, et les doubles de test du contrôleur n'ont rien à apprendre. */
  interactionView.readContacts(()=>controller.semantics().pinch.contacts);
  /* Et les événements, qui font descendre et remonter les captures (Slice 06).
     Même branchement, même raison : l'intention vient des moteurs, la page est
     la seule à savoir ce qu'il y a sous la main. */
  interactionView.readPinch(()=>controller.semantics().pinch.events);

  /* Une panne part aussi au serveur, qui la range dans `runtime/errors.jsonl`
     (et donc dans Error Logs). Sans elle, la vraie cause n'existait que dans
     la console de la page : fermée, elle était perdue, et « Suivi
     interrompu » ne se diagnostiquait pas (25/09/2026). Un envoi raté ne
     cache rien : le toast est déjà là, la console garde la cause. */
  const FAILURE_API='/api/barehands/failures';
  function reportFailure(status){
    const error=status.error;
    const body={code:String(status.code||''),
      message:error?String(error.message||error):'',
      stack:error&&error.stack?String(error.stack):''};
    api(FAILURE_API,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})
      .catch(failure=>console.warn('[barehands] panne non journalisée côté serveur',failure));
  }
  /* **Le journal du chemin effectif et des essais** (Slice 04 adaptative).
     Même convention que le reste de ce module — une ligne `[barehands]
     événement {json}` dans la console, chemin normal compris — et, au niveau
     `error`, la même remontée que les pannes de suivi (`reportFailure` →
     `runtime/errors.jsonl`, Error Logs) : une restauration ratée après un
     essai ne doit pas vivre que dans une console fermée. Ce dépôt n'a pas
     d'`obsClientLog` ; c'est la route de pannes Bare Hands qui en tient lieu. */
  function barehandsLog(level,event,data){
    const line='[barehands] '+event+' '+JSON.stringify(data||{});
    if(level==='error'){
      console.error(line);
      reportFailure({code:String(event).replace(/[^a-z_]/g,'_'),
        error:new Error(JSON.stringify(data||{}).slice(0,4000))});
    }else if(level==='warn')console.warn(line);
    else console.info(line);
  }

  /* Tout changement de cycle de vie se voit : un panneau qui n'est pas ouvert
     ne dit rien, donc la bascule passe aussi par un toast. Un échec reste plus
     longtemps à l'écran et part dans la console avec sa cause réelle. */
  function onStatus(status){
    const previous=view.status;
    view.status=status;
    /* **Le test ne survit pas à l'extinction** (Slice 09 adaptative, reprise
       QA) : Bare Hands éteint ou en panne pendant un run, le run s'arrête, rien
       n'est rangé, l'écran le dit ; la couture et l'éveil se rendent par la
       sortie ordinaire du run. Veille et Actif le laissent continuer. */
    benchmarkLifecycle(status);
    if(status.state==='error'){
      if(status.error)console.warn('[barehands]',status.code,status.error);
      reportFailure(status);
    }
    watchStartingClock();
    /* « Bare Hands fonctionne » se demande au contrat, pas à une liste
       recopiée ici : `starting` n'est pas un fonctionnement et n'a pas à
       sonner deux fois avant la veille. */
    const notify=status.state===BH.LIFECYCLE.ERROR||BH.isLiveLifecycle(status.state)
      ||(status.code==='disabled'&&previous.state!==BH.LIFECYCLE.ERROR);
    if(notify&&status.code==='disabled'&&disableNotice&&typeof toast==='function')
      toast({title:disableNotice.title,sub:disableNotice.sub,kind:'info',ms:5000});
    else if(notify&&typeof toast==='function')
      toast({title:status.title,sub:status.message,
        kind:status.state==='error'?'bad':status.state===BH.LIFECYCLE.ACTIVE?'ok':'warn',
        ms:status.state==='error'?9000:4000});
    refreshPanel();
  }

  /* ------------------------------------------------------------------
     Couture de diffusion du cycle de vie.

     `onStatus` juste au-dessus est le seul endroit où **toutes** les
     transitions passent : la bascule du panneau, la voix et le canal MCP (qui
     appellent les mêmes portes), le réveil en C dans la boucle d'images, le
     retour en veille après 30 s sans main, la panne et la reprise, l'arrêt au
     déchargement. Jusqu'ici elles n'atteignaient l'écran que par
     `refreshPanel()`, qui ne peint **qu'une entrée Bare Hands des Réglages ouverte** : un
     contrôle vivant hors du modal n'avait rien à quoi se lier, et « l'état a
     changé » et « personne ne regardait » s'écrivaient pareil.

     Même patron que la couture de mesures (`openMeasureSeam`, plus bas) et pour
     la même raison : un registre **nommé**, parce que deux consommateurs d'une
     même clé s'effaceraient l'un l'autre en silence. Deux différences assumées,
     toutes deux parce que celle-ci projette un **état** et non un flux :

     - l'abonné reçoit l'instantané **à l'ouverture**, tout de suite. Un
       contrôle installé après la dernière transition afficherait sinon un état
       d'usine jusqu'à la suivante — c'est exactement le cas du rechargement de
       page, où plus rien ne bouge avant que l'utilisateur ne touche à quelque
       chose ;
     - un instantané identique au précédent ne se republie pas. `refreshPanel`
       est appelé par des chemins qui ne touchent pas au cycle de vie (un
       curseur qu'on tire), et un abonné ne doit pas avoir à distinguer « ça a
       changé » de « on a repeint ». */
  const lifecycleSinks=new Map();
  let lifecycleLast='',lifecyclePublishing=false;
  /* Ce que la couture publie. Lu sur `view.status`, c'est-à-dire sur le
     **dernier statut émis par le contrôleur**, et non sur une variable tenue
     ici : une seconde mémoire du cycle de vie dans l'interface est précisément
     ce que l'architecture interdit. */
  function lifecycleSnapshot(){
    const status=view.status||{};
    const state=String(status.state||BH.LIFECYCLE.OFF);
    return Object.freeze({
      /* L'état d'usage, nommé par le contrat. `starting` y vaut `off` — rien
         n'interagit — mais il voyage **à côté**, dans `state`, parce qu'un
         démarrage peut durer (une invite de permission que personne ne borne)
         et qu'un écran qui le peindrait « éteint » mentirait sur ce qu'il
         attend (RÈGLE ZÉRO). */
      lifecycle:BH.lifecycleOfControllerState(state),
      state,
      /* Le démarrage n'a pas de nom dans `LIFECYCLE`, et n'en aura pas : le
         contrat le range sous `off` parce que rien n'interagit. Il se dit donc
         ici, où le vocabulaire du contrôleur est chez lui — plutôt que de
         laisser chaque abonné redécouvrir que `state === 'starting'`, ce qui
         serait un nom du moteur recopié hors du moteur. */
      starting:state===Core.STATE.STARTING,
      /* Le motif exact d'un arrêt subi, jamais aplati dans l'état (§ 1) :
         `camera_denied`, `camera_busy`, `assets_missing`… Sans lui, une caméra
         refusée se peindrait comme un « éteint » que l'utilisateur aurait
         choisi. */
      code:status.code===undefined?null:status.code,
      title:status.title||'',message:status.message||'',
      /* L'interrupteur maître (le réglage `enabled` du serveur) et l'écriture
         en vol : ensemble, ils disent si un choix est **possible** maintenant. */
      enabled:!!view.enabled,busy:!!view.busy,
    });
  }
  function publishLifecycle(){
    if(!lifecycleSinks.size)return null;
    const snapshot=lifecycleSnapshot();
    const signature=JSON.stringify(snapshot);
    if(signature===lifecycleLast)return snapshot;
    lifecycleLast=signature;
    /* Un abonné qui rappelle la surface (le bouton qui active) relance
       `refreshPanel`, donc cette diffusion, pendant qu'elle court. La reprise
       est **refusée** plutôt que réentrante : la signature a déjà retenu le
       changement, et la diffusion qui suit le portera. */
    if(lifecyclePublishing)return snapshot;
    lifecyclePublishing=true;
    try{
      for(const [who,fn] of [...lifecycleSinks.entries()]){
        /* Un consommateur qui lève ne doit emporter ni l'autre, ni le
           rafraîchissement du panneau (leçon des Slices 02 et 04). */
        try{fn(snapshot)}
        catch(error){console.warn(`[barehands] consommateur de cycle de vie « ${who} » a levé`,error)}
      }
    }finally{lifecyclePublishing=false}
    return snapshot;
  }
  function openLifecycleSeam(name,sink){
    /* Un refus codé plutôt qu'un défaut plausible : une couture ouverte sur
       rien est indiscernable d'une couture qui marche, et c'est le genre de
       silence que la décision 7 existe pour empêcher. */
    if(typeof sink!=='function')
      throw Object.assign(new Error('openLifecycleSeam : un consommateur est une fonction'),
        {code:'barehands_lifecycle_seam_invalid'});
    const key=String(name);
    lifecycleSinks.set(key,sink);
    const snapshot=lifecycleSnapshot();
    lifecycleLast=JSON.stringify(snapshot);
    try{sink(snapshot)}
    catch(error){console.warn(`[barehands] consommateur de cycle de vie « ${key} » a levé à l’ouverture`,error)}
    return lifecycleSinks.size;
  }
  function closeLifecycleSeam(name){lifecycleSinks.delete(String(name));return lifecycleSinks.size}
  function lifecycleSeamNames(){return [...lifecycleSinks.keys()]}

  /* ------------------------------------------------------------------
     Couture de diffusion de l'outil courant (Slice 03, décision 11).

     **Une seconde couture, et non un champ de plus dans la première.**
     L'outil n'est pas du cycle de vie : le contrat le range dans les réglages
     (§ 8, `view.settings.tool`), la contrainte d'architecture de la Slice 03
     le dit mot pour mot — « le choix d'outil est une intention de session, pas
     un cycle de vie » — et le canal de commandes refuse justement de router
     `tool` avec les transitions (`commands.js`, § des quatre portes absentes).
     Les fondre ferait repeindre le bouton de cycle de vie à chaque changement
     d'outil et, pire, ferait de « l'outil a changé » un événement de cycle de
     vie que le prochain lecteur croirait autoritaire.

     Elle publie **un seul fait** : l'outil que les réglages appliquent. Tout
     le reste — installé ou non, libellé, capacité — appartient au contrat et
     se lit chez lui (`BH.describeTools()`), jamais recopié dans un instantané
     qui dériverait. La disponibilité (`busy`, `lifecycle`) voyage déjà sur la
     couture de cycle de vie ; un abonné qui a besoin des deux s'abonne aux
     deux, ce qui est exact plutôt que commode.

     Mêmes garanties que la couture de cycle de vie, pour les mêmes raisons :
     registre **nommé** (deux consommateurs d'une même clé s'effaceraient en
     silence), instantané rejoué **à l'ouverture** (sans quoi un contrôle
     installé après le chargement afficherait « pointeur » jusqu'au premier
     changement — c'est-à-dire mentirait sur un réglage persisté), et pas de
     republication d'un instantané identique. */
  const toolSinks=new Map();
  let toolLast='',toolPublishing=false;
  function toolSnapshot(){
    return Object.freeze({tool:view.settings.tool});
  }
  function publishTools(){
    if(!toolSinks.size)return null;
    const snapshot=toolSnapshot();
    const signature=JSON.stringify(snapshot);
    if(signature===toolLast)return snapshot;
    toolLast=signature;
    /* Un abonné qui rappelle `settings({tool})` relance `refreshPanel`, donc
       cette diffusion, pendant qu'elle court. Refusée plutôt que réentrante :
       la signature a déjà retenu le changement, et la diffusion qui suit le
       portera. Même raisonnement que `publishLifecycle`. */
    if(toolPublishing)return snapshot;
    toolPublishing=true;
    try{
      for(const [who,fn] of [...toolSinks.entries()]){
        try{fn(snapshot)}
        catch(error){console.warn(`[barehands] consommateur d'outil « ${who} » a levé`,error)}
      }
    }finally{toolPublishing=false}
    return snapshot;
  }
  function openToolSeam(name,sink){
    if(typeof sink!=='function')
      throw Object.assign(new Error('openToolSeam : un consommateur est une fonction'),
        {code:'barehands_tool_seam_invalid'});
    const key=String(name);
    toolSinks.set(key,sink);
    const snapshot=toolSnapshot();
    toolLast=JSON.stringify(snapshot);
    try{sink(snapshot)}
    catch(error){console.warn(`[barehands] consommateur d'outil « ${key} » a levé à l’ouverture`,error)}
    return toolSinks.size;
  }
  function closeToolSeam(name){toolSinks.delete(String(name));return toolSinks.size}
  function toolSeamNames(){return [...toolSinks.keys()]}

  function applyAssets(state){if(state&&state.assets)view.assets=state.assets}

  /* Ce que le serveur a **lu**, par opposition à ce qu'il écrit. Un bloc de
     réglages écrit par un Jarvis plus récent ne s'applique pas — c'est le bon
     choix — mais il se taisait : `schema_version` valait 2 quoi qu'il ait lu,
     donc « des défauts parce qu'illisible » et « des défauts parce que neuf »
     arrivaient identiques ici, et le bandeau ne pouvait rien dire. */
  function applyStored(state){
    const source=state&&typeof state==='object'?state:{};
    view.stored={
      unreadable:source.unreadable===true,
      version:Number.isFinite(Number(source.stored_schema_version))&&source.stored_schema_version!==null
        ?Number(source.stored_schema_version):null,
      archived:Array.isArray(source.archived)?source.archived.slice():[],
    };
  }

  /* Vu à l'écran, et pas seulement dans le journal du serveur : c'est la seule
     phrase qui dit à l'utilisateur pourquoi ses réglages ne sont pas ceux
     qu'il a laissés, et où ils sont passés. Deux états distincts, parce qu'ils
     demandent deux choses différentes : avant l'écriture le bloc est encore
     là, après elle il est rangé sous une clé qu'on nomme. */
  function storedHtml(){
    const stored=view.stored;
    if(!stored)return '';
    const kept=stored.archived.length
      ?`<div class="hint">Un bloc précédent est conservé sous ${stored.archived.map(esc).join(', ')} dans <code>runtime/control-center-settings.json</code> : rien n’a été détruit.</div>`:'';
    if(!stored.unreadable)return kept;
    const version=stored.version===null?'inconnu':String(stored.version);
    return `<div class="notice warn"><strong>Réglages écrits par une version plus récente de Maestro (schéma ${esc(version)})</strong>
      <div class="hint">Cette version n’écrit que le schéma ${esc(String(BH.SETTINGS_SCHEMA_VERSION))} et ne sait pas les lire : elle ne les applique pas et n’en devine rien — Bare Hands utilise ses valeurs d’usine. Le bloc est intact ; le prochain enregistrement le rangera sous une clé d’archive au lieu de l’écraser.</div></div>${kept}`;
  }

  /* `travelSlopFor`, `applyToEngine` et `applyProfile` n'existent plus
     (Slice 04 adaptative) : trois compositions partielles de la même chose,
     que la quatrième (l'essai) aurait fait diverger. Tout passe par `path`
     (voir sa construction, près du contrôleur). */
  /* Les noms de la page sur le chemin unique (`path`, construit plus haut,
     avant le contrôleur qui lui demande ses `handOverrides`). */
  const composeFor=(settings,delta)=>path.compose(settings||view.settings,delta);
  const applyEffective=settings=>path.apply(settings||view.settings);
  const trials=path.trials;
  function setProfile(profile){
    view.profile=profile;
    applyEffective(view.settings);
  }

  /* **L'interrupteur maître, appliqué jusqu'au moteur.** Sorti de
     `applyServerState` pour que la réconciliation venue du battement de
     `/api/status` (`gate`, juste en dessous) emprunte *exactement* ce
     chemin-là plutôt que d'en réécrire un second : deux implantations de « le
     serveur dit non » divergent le jour où l'une des deux apprend quelque
     chose, et ici la seconde ligne est celle qui rend l'objectif.

     Éteindre **libère la caméra** — c'est le travail de `controller.disable()`
     et ce n'est pas négociable : un bouton repeint « éteint » au-dessus d'une
     webcam encore tenue est un mensonge que la diode de l'appareil dément à
     l'utilisateur avant l'écran. Allumer rarme le guetteur, comme au
     chargement ; `enabled` reste le seul réglage dont l'état moteur ne passe
     pas par `applyToEngine` (R3, plus bas).

     Ne repeint pas : les trois appelants finissent sur `refreshPanel()`, qui
     porte aussi la couture de cycle de vie lue par le bouton de la barre du
     haut. */
  function applyEnabled(enabled){
    view.enabled=!!enabled;
    if(view.enabled)controller.enable();
    else if(Core.isEngagedState(controller.state()))controller.disable();
  }

  /* ------------------------------------------------------------------
     Réconciliation depuis le battement de statut (défaut « le bouton de cycle de vie
     Bare Hands ne suit pas le serveur »).

     `enabled` est un réglage **du serveur**, et cette page n'est pas la seule
     à l'écrire : un outil MCP, un `curl`, un second onglet ou une édition du
     fichier de réglages le changent sans qu'elle n'ait rien émis. Jusqu'ici
     elle ne le relisait qu'au chargement et en réponse à ses *propres*
     écritures — donc le sélecteur à trois états affichait l'ancien mode
     jusqu'au prochain rechargement, caméra comprise.

     **Ce n'est pas un sondage de plus.** `/api/status` bat déjà à la seconde
     pour le reste de la page (`refreshStatus`) et porte déjà le booléen
     (`barehands.enabled`) ; on s'y branche, comme la scène et comme le canal
     de commandes, plutôt que d'ouvrir une seconde boucle sur
     `GET /api/barehands` qui dirait la même chose deux fois.

     **Ce n'est pas une écriture non plus.** Réconcilier, c'est mettre à jour
     l'état local, le moteur et le rendu — jamais reposter vers le serveur :
     une lecture qui réécrirait ce qu'elle vient de lire ferait une boucle
     POST/sondage dont personne ne verrait le bout. */
  function gate(barehands){
    /* Le flux de la main lit son lecteur dans ce même battement (contrat C4) :
       avant les retours anticipés ci-dessous, qui ne parlent que de
       l'interrupteur. Un lecteur qui lève ne coupe pas la réconciliation. */
    if(remoteStatusSink){
      try{remoteStatusSink(barehands)}
      catch(error){console.warn('[barehands] barehands.remote_status_sink_failed',error)}
    }
    /* Un statut **sans** bloc Bare Hands — Control Center plus ancien, réponse
       tronquée — ne vaut pas « éteint ». On ne devine pas un interrupteur :
       « le serveur dit non » et « le serveur n'a rien dit » sont deux faits,
       et le second n'autorise pas à rendre la caméra. */
    if(!barehands||typeof barehands!=='object'||typeof barehands.enabled!=='boolean')return null;
    const enabled=barehands.enabled===true;
    /* **Une écriture en vol gagne sur une lecture.** `saveSettings` a déjà
       posé la valeur voulue dans `view` et attend la réponse ; le statut qui
       arrive, lui, a pu être calculé *avant* cette écriture. Réconcilier ici
       rendrait l'ancienne valeur au moteur au milieu du POST — et c'est
       inutile : la réponse passe par `applyServerState`, qui tranchera. */
    if(view.busy)return null;
    /* Et rien à faire quand les deux disent la même chose : c'est le cas de
       presque tous les battements, et repeindre à chaque seconde volerait le
       focus des contrôles des entrées Bare Hands des Réglages. */
    if(enabled===!!view.enabled)return null;
    console.info('[barehands] barehands.switch_reconciled '+JSON.stringify({enabled,was:!!view.enabled}));
    applyEnabled(enabled);
    /* Le réglage suit l'interrupteur : la case des entrées Bare Hands des Réglages lit
       `view.settings.enabled`, et la laisser en arrière ferait dire deux
       choses différentes au même booléen selon la surface qui le peint. Les
       huit autres réglages ne sont **pas** dans le statut et ne sont donc pas
       touchés — seule la réponse de `/api/barehands` a autorité sur eux, et
       les deviner d'usine ici effacerait un outil choisi. */
    view.settings=BH.normalizeSettings({...view.settings,enabled});
    refreshPanel();
    return enabled;
  }

  /* Ce que le serveur vient de dire, appliqué et affiché. Une version de
     schéma étrangère **se dit** au lieu d'être devinée : le contrat lève, et
     un réglage illisible vaut mieux lu par un humain qu'appliqué de travers. */
  function applyServerState(state){
    applyAssets(state);
    applyStored(state);
    try{
      view.settings=BH.fromServerState(state);
      applyEffective(view.settings);
      view.error='';
    }catch(error){
      view.error=`Réglages Bare Hands non appliqués : ${error&&error.message||error}`;
      console.warn('[barehands] réglages',(error&&error.code)||'',error);
      if(typeof toast==='function')
        toast({title:'Réglages Bare Hands non appliqués',sub:String(error&&error.message||error),kind:'bad',ms:9000});
    }
    applyEnabled(state&&state.enabled===true);
    refreshPanel();
  }

  /* ------------------------------------------------------------------
     Calibration (Slice 08, décisions 26 à 32).

     La coque est construite **une fois** et partagée : c'est la décision 26,
     et c'est ce que la Slice 09 reprendra pour le tutoriel. Le parcours, lui,
     est construit à la demande — il ne tourne que quand l'utilisateur l'a
     lancé (décision 27) et s'arrête quand il a fini (décision 30). */
  let flowShell=null,calibration=null;
  /* **Une coque, construite une fois.** La décision 26 en faisait le bien
     commun de deux parcours ; depuis la Slice 07B il n'y en a plus qu'un, et
     la coque reste construite une seule fois pour la même raison résiduelle :
     `exitOverlay()` a besoin d'un référent unique, et deux instances
     pourraient s'ouvrir l'une sur l'autre. */
  function shell(){
    return flowShell||(flowShell=CALIB.createFlowOverlay({document,
      now:()=>Date.now(),
      setInterval:(fn,ms)=>window.setInterval(fn,ms),
      clearInterval:id=>window.clearInterval(id)}));
  }
  /* Le parcours ouvert, s'il y en a un. **Il n'y en a plus qu'un seul dans
     tout le produit** (Slice 07B) : cette fonction ne peut donc plus rendre
     qu'un nom. Elle reste une fonction, et `flowBusy` reste armé, parce que
     c'est ce qui rend l'unicité *vérifiable* plutôt que promise — le jour où
     quelqu'un rajoute un parcours, il tombe sur ce garde au lieu de recouvrir
     silencieusement la calibration. */
  function openFlow(){
    if(calibration&&calibration.isRunning())return {name:'calibration',flow:calibration};
    /* Le test (Slice 09 adaptative) emprunte la **même** coque : ouvert, il
       tient la place d'un parcours, et la calibration le refuse comme il la
       refuse. */
    if(benchmark&&benchmark.isOpen())return {name:'benchmark',flow:benchmark};
    return null;
  }
  const FLOW_LABEL=Object.freeze({calibration:'La calibration',benchmark:'Le test'});
  /* Comment fermer ce qui est ouvert, et ce qu'on voulait ouvrir — dans les
     mots de chaque parcours (reprise QA : le test n'a pas de « Quitter » hors
     pause). */
  const FLOW_EXIT=Object.freeze({
    calibration:'Quittez-la (bouton « Quitter », touche Échap, ou « ferme la surimpression »)',
    benchmark:'Fermez-le (croix en haut à droite, touche Échap, ou « ferme la surimpression »)',
  });
  const FLOW_WANTED=Object.freeze({calibration:'la calibration',benchmark:'le test'});
  /* Un parcours déjà ouvert refuse l'autre, **en le disant**. Sans ce refus,
     lancer un second parcours pendant une calibration détruisait une minute de
     mesures sans un mot — et la voix, qui ne voit pas l'écran, est justement
     l'appelant qui peut le demander sans savoir. */
  function flowBusy(wanted){
    const open=openFlow();
    if(!open||open.name===wanted)return null;
    const message=`${FLOW_LABEL[open.name]} est déjà à l’écran. ${FLOW_EXIT[open.name]} avant de lancer ${FLOW_WANTED[wanted]||'un autre parcours'}.`;
    view.error=message;
    console.warn('[barehands] parcours refusé (une coque est déjà ouverte)',{wanted,open:open.name});
    /* La coque couvre les toasts (elle est au-dessus d'eux) : la seule surface
       que l'utilisateur regarde à cet instant est la coque elle-même. */
    shell().note(message,'bad');
    refreshPanel();
    return {ok:false,code:'barehands_flow_busy',reason:message};
  }
  /* ------------------------------------------------------------------
     Le banc d'entraînement de l'étape « Manipulation de fenêtre » (Slice 07,
     décisions 29 et 30, architecture §10).

     **Ce que la page sait faire et que le parcours ne peut pas faire.** La
     calibration dit *où* (une région de la coque) et *quand* (la fin de la
     lecture) ; ce qui se monte là, et son branchement au moteur, appartient à
     la page — le même partage que celui que l'observation du tutoriel avait
     établi (Slice 10, module depuis retiré), et pour la même raison : un
     module de parcours qui irait chercher
     `JarvisScene`, `JarvisSceneLayout` et la façade `world` dans des globaux
     ne se testerait plus sous node.

     **Le cadre est un vrai nœud de scène, et c'est tout l'exercice.** Il porte
     `.sc-node` et `data-object-id`, donc le **vrai** résolveur de cible le
     collecte (`control_center_barehands_target.js`, `SELECTOR`) ; il porte
     `data-representation="window"`, donc il a de **vraies** zones
     (`hasManipulationZones`) et le vrai `combineCaptures` décide ce que deux
     mains y produisent. Rien n'est simulé : la seule chose qui diffère d'un
     objet de la scène est le **monde** qui le tient, et c'est un bac à sable.

     Son habillage ne se recopie pas non plus : la feuille de la scène est
     **globale** (`.sc-node`, `.sc-window`, et les variables sous `.scene`),
     donc un cadre qui porte ces classes-là ressemble au vrai parce qu'il *est*
     dessiné par les mêmes règles. Une seconde feuille « qui imite » aurait
     divergé au premier changement de thème.

     Et la page derrière est `inert` pendant un parcours (la coque le balaie),
     donc les vraies étoiles de la scène ne sont pas actionnables : pendant
     l'exercice, le cadre d'entraînement est la **seule** chose que les mains
     peuvent saisir. */
  const PRACTICE_LAYER_CLASS='jf-practice';
  const PRACTICE_FRAME_CLASS='jf-practice-frame';
  function practiceBench(){
    let frame=null,layer=null,node=null;
    const layout=()=>window.JarvisSceneLayout||null;
    /* Peindre, exactement comme la scène peint les siens : `toScreen` fait la
       conversion unités → pixels, puis un `translate` et deux tailles. C'est
       `position()` de `control_center_scene_page.js`, appelé et non recopié —
       une seconde conversion ici mettrait le cadre ailleurs que là où le
       moteur croit l'avoir posé. */
    function paint(box){
      const L=layout(),vp=interactionView.viewport();
      if(!node||!L||!vp)return false;
      const rect=L.toScreen(vp,box);
      node.style.transform=`translate(${rect.left}px,${rect.top}px)`;
      node.style.width=`${rect.width}px`;
      node.style.height=`${rect.height}px`;
      return true;
    }
    function build(){
      layer=document.createElement('div');
      /* `scene` pour les **variables** de la feuille de scène (`--sc-edge`,
         `--sc-surface`, `--sc-radius`, et `--tone` par la classe de ton), pas
         pour la mise en page : la feuille des exercices la refixe en `fixed`,
         parce que `toScreen` rend des coordonnées de fenêtre. */
      layer.className=`scene ${PRACTICE_LAYER_CLASS}`;
      node=document.createElement('div');
      node.className=`sc-node sc-window sc-tone-agent ${PRACTICE_FRAME_CLASS}`;
      node.setAttribute('data-object-id',Core.PRACTICE_OBJECT_ID);
      node.setAttribute('data-representation','window');
      node.setAttribute('role','group');
      node.setAttribute('aria-label','Fenêtre d’entraînement');
      node.tabIndex=-1;
      const head=document.createElement('div');head.className='sc-head';
      const cat=document.createElement('span');cat.className='sc-cat';
      cat.textContent='Entraînement';
      head.appendChild(cat);
      const title=document.createElement('p');title.className='sc-wtitle';
      title.textContent='Fenêtre d’entraînement';
      const body=document.createElement('div');body.className='sc-summary';
      body.textContent='Une vraie fenêtre Maestro, qui ne sera jamais enregistrée '
        +'dans votre scène. Ses bords et ses coins se saisissent comme les vrais.';
      node.appendChild(head);node.appendChild(title);node.appendChild(body);
      layer.appendChild(node);
    }
    return {
      /* L'échelle de la scène. `null` = scène éteinte, et l'étape se passe en
         le disant (divergence D4) — elle n'invente pas d'échelle. */
      viewport(){return interactionView.viewport()},
      /* Ouvrir le cadre dans la région que le parcours désigne. Rend son
         identité, ou `null` si la scène ne donne pas d'échelle — l'appelant
         n'a alors **rien** à l'écran, ce qui est la seule réponse honnête. */
      open(mount){
        if(frame)return {objectId:frame.objectId,box:frame.box()};
        if(!mount||!interactionView.viewport())return null;
        frame=Core.createPracticeFrame({geometry:GEOMETRY,
          viewport:()=>interactionView.viewport(),paint});
        build();
        mount.appendChild(layer);
        /* Branché **après** le montage : le moteur ne doit pas pouvoir tenir
           un cadre qui n'est pas encore à l'écran. */
        interactionView.usePractice(frame);
        frame.show();
        return {objectId:frame.objectId,box:frame.box()};
      },
      /* Ce que le vrai moteur a fait du cadre depuis la dernière lecture. */
      drain(){return frame?frame.drain():[]},
      box(){return frame?frame.box():null},
      /* **Où est la fenêtre à l'écran** (Slice 07 adaptative, 6C « Déposer »),
         en pixels de la fenêtre, par la **même** conversion que le dessin
         (`toScreen`). `null` sans cadre ou sans échelle : 6C se passe alors
         en le disant, sans destination inventée. */
      rect(){
        const L=layout(),vp=interactionView.viewport();
        if(!frame||!L||!vp)return null;
        const r=L.toScreen(vp,frame.box());
        return {left:r.left,top:r.top,width:r.width,height:r.height};
      },
      /* **Démontage**, et il doit tenir sur tous les chemins de sortie —
         Échap au milieu d'une capture, main perdue, étape passée, parcours
         terminé. Le débranchement vient **avant** le retrait du nœud : le
         moteur ne doit pas garder une porte vers un cadre qui n'est plus là. */
      close(){
        if(!frame)return false;
        interactionView.usePractice(null);
        frame.close();frame=null;
        if(layer&&typeof layer.remove==='function')layer.remove();
        layer=null;node=null;
        return true;
      },
    };
  }

  /* ------------------------------------------------------------------
     **Le banc de sélection de l'étape de visée** (Slice 05 adaptative,
     décision 49). Même partage que le cadre d'entraînement : le parcours dit
     *où* (une région de la coque) et *quoi* (des étoiles en pixels de la
     fenêtre, laquelle est attendue, laquelle bouge) ; la page les pose et
     branche le **vrai** résolveur.

     Les étoiles sont de vrais nœuds de scène (`.sc-node[data-object-id]`,
     `data-representation="point"`) : le vrai résolveur les collecte, la vraie
     présélection les montre (anneau, nom dessous), la vraie descente les
     fige. Un `point` n'a pas de zones (décision D3), donc aucune étoile ne
     devient une zone de manipulation — on la vise, on la pince, c'est tout.
     Rien n'est enregistré : ces nœuds ne sont pas dans la scène, et la page
     derrière est `inert` pendant un parcours. */
  const SELECT_LAYER_CLASS='jf-select';
  let selectSerial=0;
  function selectionBench(){
    const observer=Core.createSelectionObserver();
    let layer=null;
    /* **L'anneau est la moitié de l'exercice** : avec « Aperçu de la cible »
       éteint (décision 24), rien ne dirait quelle étoile serait prise, et
       l'exercice mesurerait autre chose. Le banc l'allume donc le temps de
       ses manches et le rend tel qu'il était au démontage — dit au journal. */
    const detach=restore=>{
      interactionView.observeTargets('selection',null);
      observer.reset();
      /* Le réglage n'a jamais été touché : il n'y a rien à remettre, seulement
         le forçage à retirer (s'il tient encore — un changement de réglage
         pendant les manches l'a déjà rendu à l'utilisateur). */
      if(restore&&interactionView.previewForced()){interactionView.forcePreview(false);
        barehandsLog('info','calibration.selection_preview_restored',{targetPreview:interactionView.targetsShown()})}
      if(layer&&typeof layer.remove==='function')layer.remove();
      layer=null;
    };
    return {
      /* Poser une manche. Rend `{openedAt, count}`, ou `null` sans région. */
      open(mount,stars){
        detach();
        const list=Array.isArray(stars)?stars:[];
        if(!mount||!list.length)return null;
        selectSerial+=1;
        layer=document.createElement('div');
        layer.className=`scene ${PRACTICE_LAYER_CLASS} ${SELECT_LAYER_CLASS}`;
        /* **Aucun nom, aucune réponse** (reprise QA). Un libellé « Étoile à
           prendre » / « Voisine » devenait l'étiquette de la présélection et
           donnait la réponse : l'exercice mesure la visée, pas la lecture. Les
           étoiles ne portent donc ni libellé ni texte (l'anneau seul parle),
           et la couche, purement gestuelle, est cachée des lecteurs d'écran —
           la consigne de la coque dit ce qu'il y a à faire. */
        layer.setAttribute('aria-hidden','true');
        const keys={};
        list.forEach((star,index)=>{
          const id=`barehands:select-${selectSerial}-${index}`;
          const size=Math.max(8,Number(star.size)||18);
          const node=document.createElement('div');
          node.className=`sc-node sc-point sc-tone-agent${star.moving?' jf-select-moving':''}`;
          node.setAttribute('data-object-id',id);
          node.setAttribute('data-representation','point');
          node.style.width=`${size}px`;node.style.height=`${size}px`;
          node.style.transform=`translate(${Math.round(Number(star.x)-size/2)}px,${Math.round(Number(star.y)-size/2)}px)`;
          const mark=document.createElement('span');mark.className='sc-mark';
          node.appendChild(mark);
          /* L'étoile attendue porte un repère **en pointillé** (discontinu =
             annoncé, comme la mire de visée) : il dit laquelle prendre, et
             l'anneau plein de la présélection dit laquelle serait prise. */
          if(star.expected){const cue=document.createElement('span');cue.className='jf-select-cue';node.appendChild(cue)}
          layer.appendChild(node);
          keys[`o:${id}`]=!!star.expected;
        });
        mount.appendChild(layer);
        if(!interactionView.targetsShown()&&!interactionView.previewForced()){
          interactionView.forcePreview(true);
          barehandsLog('info','calibration.selection_preview_forced',{targetPreview:false});
        }
        observer.arm(keys);
        /* Branché **après** le montage : pas de décision sur une étoile qui
           n'est pas encore à l'écran. */
        interactionView.observeTargets('selection',(records,now)=>observer.update(records,now));
        return {openedAt:performance.now(),count:list.length};
      },
      drain(){return observer.drain()},
      expected(key){return observer.expected(key)},
      close(){const had=!!layer;detach(true);return had},
    };
  }
  const selection=selectionBench();

  function calibrationFlow(){
    if(calibration)return calibration;
    calibration=CALIB.createCalibration({
      overlay:shell(),now:()=>Date.now(),
      /* Le banc d'entraînement de l'étape 6 (Slice 07). Passé plutôt que lu
         d'un global, comme tout le reste ici : c'est ce qui permet à un test
         de lui donner un double et de piloter le vrai moteur sans navigateur. */
      practice:practiceBench(),
      /* Le banc de sélection de l'étape de visée (Slice 05 adaptative) :
         des étoiles voisines, petites, dont une bouge, que le vrai résolveur
         présélectionne et que la vraie descente fige. */
      selection,
      /* Le parcours dessine maintenant ses démonstrations de main (Slice 06),
         donc il lui faut un `document` — la **même** couture que la coque, et
         pour la même raison : un module de page qui lit un global qu'il n'a pas
         déclaré ne se teste pas. `createCalibration` le refuse absent. */
      document,
      /* L'horloge du chien de garde, la **même** que celle de la coque : une
         étape que plus aucune image ne nourrit expire quand même (RÈGLE ZÉRO).
         `createCalibration` la refuse absente, donc l'oublier ne se découvre
         pas devant un utilisateur immobile. */
      setInterval:(fn,ms)=>window.setInterval(fn,ms),
      clearInterval:id=>window.clearInterval(id),
      engineDefaults:Core.DEFAULTS,
      /* La bande du réveil **effective** (réglages rangés et essai en cours) :
         l'étape du C la juge sur elle (28/09/2026). */
      wakeOptions:()=>controller.wakeOptions(),
      /* Le vrai détecteur, neuf, avec les options que le moteur applique à
         cette main : la calibration le rejoue pour chronométrer chaque
         épisode de pincement (Slice 02 adaptative). */
      pinchChannel:(channel,handedness)=>Core.createPinchChannel(channel,
        controller.pinchChannelOptions(handedness,channel)),
      /* Le vrai guetteur de réveil, neuf, avec les options vivantes du moteur :
         la calibration le rejoue sur l'exercice « bouger sans cliquer » pour
         compter les réveils qu'une main ordinaire aurait déclenchés (Slice 03
         adaptative). */
      wakeDetector:()=>controller.wakeDetector(),
      viewport:()=>({width:window.innerWidth,height:window.innerHeight}),
      save:payload=>saveProfile(payload),
      /* Le profil enregistré, pour que le rapport dise « avant → après » et ce
         qui est **conservé** (décision 69). */
      savedProfile:()=>view.profile,
      /* Fin de séance : un essai **non accepté** ne survit pas à la
         calibration (décision 41, 48) — il se défait, et le reçu le dit. */
      /* L'essai en cours, noté sur chaque ligne de mesures (Slice 06
         adaptative) : c'est ce qui dit, sans l'agent, qu'une mesure a été
         prise sous un essai. */
      trialRef:()=>{const st=trials.status();return st.active?st.trialId:null},
      /* Tenir le verdict d'un exercice qui doit juger un essai en cours (Slice 06). */
      holdAfterResult:stage=>!!(agentSession&&agentSession.holdAfterResult(stage)),
      /* L'état effectif courant, numéroté par la séance de l'agent (round 5). */
      stateRef:()=>agentSession?agentSession.stateRef():null,
      /* **La revue** (Slice 07 adaptative, décision 56) : l'explication courte
         de l'assistant, tirée de sa séance ; « Ajuster » ouvre ses ressentis
         dans la coque (`null` les referme) ; ce qui a été gardé pendant la
         séance, pour le rapport. Sans séance d'agent (module absent, onglet
         non tenant), rien à expliquer, pas d'« Ajuster ». */
      explanation:stage=>agentSession?agentSession.explain(stage):null,
      canAdjust:()=>!!agentCoach,
      adjust:stage=>{
        if(!agentCoach)return false;
        agentCoach.showFeelings(stage!==null);
        /* La ligne de l'assistant appartient à la revue qu'on quitte (reprise
           QA : « Exercice suivant. » restait sur les écrans suivants). */
        if(stage===null)agentCoach.announce('','');
        return stage!==null;
      },
      acceptedTrials:()=>agentSession?agentSession.acceptedSummary():[],
      /* La vue de la caméra, au centre des écrans où l'on place la main. */
      cameraView:()=>cameraView(),
      /* **L'assistant suit le parcours** (retour utilisateur du 28/09). Un
         exercice qui commence rafraîchit la séance au serveur tout de suite
         (le battement ne passe que toutes les 10 s) ; une revue ou le rapport
         partent au Control Center, qui les fait analyser par le cerveau et
         lui fait dire son analyse. */
      onEvent:event=>calibrationEvent(event),
      /* **La posture de réveil relevée** (30/09/2026) : appliquée au moteur
         dès l'étape réussie, par la couche `session` de la composition — la
         visée et l'exercice négatif qui suivent se jouent donc déjà sur elle.
         Elle n'est rangée qu'avec le profil ; `null` la retire. */
      wakePosture:posture=>{
        if(posture)path.setSession({wakePosture:posture});
        else if(path.clearSession(['wakePosture']))path.apply();
      },
      onSaved:()=>{closeAgentSession('calibration_saved');stopMeasuring();trials.discard('calibration_saved');forgetSessionPosture();refreshPanel()},
      onCancelled:()=>{closeAgentSession('calibration_cancelled');stopMeasuring();trials.discard('calibration_cancelled');forgetSessionPosture();refreshPanel()},
      log:(level,message,detail)=>{
        if(level==='warn')console.warn(message,detail);else console.info(message,detail);
      },
    });
    return calibration;
  }
  /* La couture du contrôleur n'est branchée **que pendant** un parcours : hors
     calibration, le budget d'images est exactement celui d'avant (décision 27,
     et l'acquis mesuré de la Slice 02).

     **Deux mécanismes, et aucun des deux n'est de trop** — même forme que
     les deux sources du tutoriel, et pour la même raison lue à l'envers :

     1. **la couture d'images** (`deps.onMeasure`), parce qu'elle seule peut
        construire un enregistrement de scalaires (décision 32) ;
     2. **un chien de garde**, parce que cette couture ne tire qu'en ACTIVE et
        **seulement quand une main a été observée** : l'utilisateur qui sort du
        cadre ne fait plus regarder l'échéance par personne, et l'étape ne se
        solde jamais. Il ne peut pas être bloqué de la même façon que la
        caméra, il ne vit que pendant la calibration, et sa cadence est bornée
        contre l'échéance d'une étape **à la construction** (paire dangereuse
        n° 14).

     Les deux n'appellent pas la même porte, et c'est délibéré : `tick()`
     regarde la montre sans fabriquer d'image (voir le module).

     **Et le second n'est pas posé ici.** Le tutoriel doit poser le sien dans la
     page parce que son observation se construit à partir de ce que la page
     publie ; l'échéance d'une calibration, elle, ne demande rien à personne.
     Elle appartient donc au parcours, qui l'ouvre et la referme lui-même et
     **refuse de se construire sans horloge** — la leçon que la Slice 09 a tirée
     de la croix de sortie : une garantie que chaque appelant doit se rappeler
     de respecter n'est pas une garantie, c'est une convention. */
  /* **Une seule réduction, deux consommateurs** (Slice 10).

     La couture est **posée sur les dépendances du contrôleur**, pas dans une
     branche qu'il évaluerait à chaque image : il teste `typeof
     deps.onMeasure`, donc l'absence de consommateur est l'absence de fonction,
     et rien n'est calculé. Une fonction toujours présente qui rendrait tout de
     suite aurait fait payer à chaque session le coût d'une fonctionnalité que
     personne n'a lancée. C'est cette propriété-là qui tient le budget
     d'images, et elle est **inchangée** : sans calibration et sans
     enregistrement, `measureSinks` est vide, la clé est supprimée, et le coût
     par image est exactement celui d'avant.

     Ils sont deux depuis la Slice 10 : la calibration, et l'enregistreur de
     diagnostic. Élargir la couture aurait été le mauvais réflexe — la question
     que la Slice 09 pose est « ce consommateur a-t-il besoin de **cette**
     couture », et la réponse est oui : l'enregistreur veut exactement
     l'enregistrement de scalaires qu'elle produit déjà, ni plus ni moins. Ce
     qu'il ne faut pas, c'est **deux propriétaires d'une même clé** : arrêter
     la calibration effacerait la couture de l'enregistreur et une séance
     s'arrêterait sans que rien ne le dise. D'où un registre nommé, et
     `measureSeam()` qui le relit — sans lecture, « les deux écoutent » et
     « l'un a été effacé par l'autre » s'écrivent pareil. */
  const measureSinks=new Map();
  function openMeasureSeam(name,sink){
    measureSinks.set(name,sink);
    if(typeof controllerDeps.onMeasure==='function')return measureSinks.size;
    controllerDeps.onMeasure=record=>{
      for(const [who,fn] of [...measureSinks.entries()]){
        /* Un consommateur qui lève ne doit pas emporter l'autre, ni la boucle
           d'images (leçon des Slices 02 et 04) : il se dit et se saute. */
        try{fn(record)}
        catch(error){console.warn(`[barehands] consommateur de mesures « ${who} » a levé`,error)}
      }
    };
    return measureSinks.size;
  }
  function closeMeasureSeam(name){
    measureSinks.delete(name);
    if(!measureSinks.size)delete controllerDeps.onMeasure;
    return measureSinks.size;
  }
  function startMeasuring(){
    openMeasureSeam('calibration',record=>{
      const flow=calibration;
      if(flow&&flow.isRunning())flow.feed(record);
    });
    /* **Les événements de séance du moteur** (Slice 03 adaptative, décision
       46) : début et fin d'intention de pointer, curseur affiché ou retiré.
       Même règle que la couture de mesures — posée pendant la calibration
       seulement, donc hors parcours la clé n'existe pas et rien n'est
       construit. Le contrôleur rattrape un consommateur qui lève. */
    controllerDeps.onSessionEvent=event=>{
      const flow=calibration;
      if(flow&&flow.isRunning())flow.observe(event);
    };
    /* **Pas de veille pendant la calibration** (Slice 07 adaptative) : les
       écrans de lecture et de revue se lisent mains posées. Même durée de vie
       que la couture : posé ici, retiré par `stopMeasuring`. */
    controllerDeps.keepAwake=()=>!!(calibration&&calibration.isRunning());
    /* **La présélection, en événements de séance** (décision 49) : aperçu
       acquis, bascule entre voisines, sélection figée — scalaires et mots
       fermés, avec `expected` quand le banc de sélection connaît la cible
       attendue. Même couture, même durée de vie. */
    interactionView.observeTargets('session',(records,now)=>{
      const sink=controllerDeps.onSessionEvent;
      if(typeof sink!=='function')return;
      for(const event of targetTelemetry.update(records,now))sink(event);
    });
  }
  const targetTelemetry=Core.createTargetTelemetry({expectedOf:key=>selection.expected(key)});
  function stopMeasuring(){closeMeasureSeam('calibration');delete controllerDeps.onSessionEvent;delete controllerDeps.keepAwake;
    interactionView.observeTargets('session',null);targetTelemetry.reset()}

  /* ------------------------------------------------------------------
     Enregistrement de diagnostic (Slice 10, architecture §12, décision 32).

     **Ce qui est enregistré, et comment l'utilisateur le sait.** Une trace ne
     porte que des faits dérivés — aucun point de main, aucune image, aucune
     vidéo, aucun identifiant — et le module le tient par trois mécanismes
     structurels, pas par intention (voir son en-tête). Ce qui est tenu **ici**
     est la seconde moitié de la promesse : l'enregistrement est éteint par
     défaut, ne s'allume que sur une action explicite, **dit à l'écran** qu'il
     tourne, depuis combien de temps, combien d'images il a prises et combien
     il lui reste, et s'arrête tout seul au bout de son échéance. Ce qui
     observe sans le dire est ce que personne n'accepte.

     **Coût quand personne n'enregistre : nul.** L'enregistreur n'est pas un
     consommateur permanent de la couture de mesures : il s'y inscrit au
     démarrage et s'en retire à l'arrêt. Hors enregistrement et hors
     calibration, `controllerDeps.onMeasure` n'existe pas, donc le contrôleur
     ne construit aucun enregistrement de scalaires — le budget d'images est
     exactement celui d'avant, ce qu'un test mesure sur le vrai contrôleur. */
  const TRACE_API='/api/barehands/traces';
  let recorder=null,recorderTick=0;
  function recorderFlow(options){
    if(recorder&&options===undefined)return recorder;
    if(!REC)return null;
    recorder=REC.createRecorder({
      options,
      now:()=>Date.now(),
      setTimeout:(fn,ms)=>window.setTimeout(fn,ms),
      clearTimeout:id=>window.clearTimeout(id),
      /* L'arrêt, quelle qu'en soit la cause — le bouton, l'échéance ou le
         plafond d'images. Les trois passent ici, donc une trace ne peut pas
         être perdue parce que l'utilisateur n'a pas appuyé sur le bouton. */
      onStop:trace=>{closeMeasureSeam('recorder');stopPainting();saveTrace(trace)},
      log:(level,message,detail)=>{
        if(level==='warn')console.warn(message,detail);else console.info(message,detail);
      },
    });
    return recorder;
  }

  /* Ce que l'enregistreur reçoit : l'enregistrement de scalaires du contrôleur
     (décision 32, déjà réduit), **plus** ce que la page publie déjà — les
     candidates de cible en cours, les issues de l'instant et les gestes.
     Aucune de ces trois portes ne transporte de point de main, et le module
     réduit encore ce qu'il reçoit (`readFrame`). La liste blanche est donc
     écrite des deux côtés, et c'est celle du module qui est vérifiée au
     chargement. */
  function traceFrame(record){
    let candidates=[],events=[],gestures=[];
    try{
      candidates=interactionView.targets();
      events=interactionView.interactions();
      const semantics=controller.semantics();
      gestures=[
        ...semantics.gestures.events.map(event=>({name:event.gesture,phase:event.phase,suppressed:false})),
        ...semantics.gestures.suppressed.map(event=>({name:event.gesture,phase:event.phase,suppressed:true})),
      ];
    }catch(error){
      /* Lire l'instant ne doit pas arrêter un enregistrement : ce qu'on ne
         peut pas lire vaut « rien vu » pour cette image, et le compte d'images
         retenues le dira. */
      console.warn('[barehands] enregistrement : l’instant est illisible',error);
      candidates=[];events=[];gestures=[];
    }
    /* **La fente vient de l'allocateur canonique, pas du rang dans le tableau.**
       `record.hands` est ordonné par le traqueur : quand une main quitte le
       cadre, celles qui restent se renumérotent. Une fente déduite du rang
       changeait donc de main sous le rejeu — et la voie 0, qui porte l'histoire
       du filtre de la main gauche, se faisait nourrir les coordonnées de la
       droite. Mesuré sur la même séance, l'erreur de pointeur empirait d'un
       facteur 3 à 5 selon **laquelle** des deux mains sortait du cadre, et
       `hand.loss_recovery_p95_ms` s'attribuait à la fente devenue vacante
       plutôt qu'à la main perdue.

       `interactionView.slotOf` est `BH.createSlotAllocator` (Level 3, contraté :
       « une main garde sa fente tant qu'elle vit ; une fente libérée est
       réutilisée »), sur l'objet que cette fonction appelle déjà, et c'est le
       même appel qu'à la construction d'un évènement de pincement. La fente est
       **dérivée et non identifiante** : `handTrackId` ne traverse pas la liste
       blanche de l'enregistreur, qui n'en écrit jamais. */
    const hands=(record&&Array.isArray(record.hands)?record.hands:[]).map(hand=>{
      let slot=null;
      try{slot=interactionView.slotOf(hand&&hand.handTrackId)}
      catch(error){
        /* Capturé, pas tu : une main sans identité lisible ne doit pas arrêter
           l'enregistrement, mais sa fente retombe alors sur le rang et le rejeu
           mérite de savoir pourquoi. */
        console.warn('[barehands] enregistrement : fente de main illisible',error);
        slot=null;
      }
      /* `null` = main surnuméraire ou sans identité : l'enregistreur retombe
         sur le rang, faute de mieux, et le dit dans son propre commentaire. */
      return slot===null?hand:{...hand,slot};
    });
    return {lifecycle:lifecycle(),hands,candidates,events,gestures};
  }

  /* Le compteur vivant. La RÈGLE ZÉRO demande qu'un état long dise **depuis
     combien de temps** il dure : sans repeinture périodique, « ça enregistre »
     et « c'est figé » s'écrivent pareil à l'écran. Il ne vit que pendant
     l'enregistrement, et il est démarré et arrêté par les deux mêmes portes
     que lui. */
  function startPainting(){
    if(recorderTick)return recorderTick;
    recorderTick=window.setInterval(()=>{
      const state=document.getElementById('barehandsRecordState');
      if(state)state.innerHTML=recordStateHtml();
    },250);
    return recorderTick;
  }
  function stopPainting(){
    if(!recorderTick)return false;
    window.clearInterval(recorderTick);recorderTick=0;
    return true;
  }

  /* **Le point d'entrée de l'enregistrement.** Comme les deux parcours, il
     confirme ou refuse avec un code, et le refus est dit à l'écran parce que
     c'est le seul endroit où sa cause exacte survit. */
  function startRecording(overrides){
    if(!REC){
      const message='L’enregistrement de diagnostic n’a pas pu être chargé dans cette page. Rechargez le Control Center ; la console porte la cause exacte.';
      view.error=message;console.warn('[barehands] enregistrement indisponible (module non installé)');
      if(typeof toast==='function')
        toast({title:'Enregistrement indisponible',sub:message,kind:'bad',ms:8000});
      refreshPanel();
      return {ok:false,code:'barehands_recorder_not_installed',reason:message};
    }
    /* Déjà en cours : c'est l'état demandé, et une seconde demande ne doit ni
       le couper ni le reconstruire. */
    if(recorder&&recorder.isRecording())return recorder.start();
    if(!view.enabled){
      const message='Bare Hands est éteint : choisissez Bare Hands dans la roue (Sélection › Bare Hands, ou sa Veille), avant d’enregistrer. Le cycle de vie reste à vous.';
      view.error=message;console.warn('[barehands] enregistrement refusé (éteint)');
      if(typeof toast==='function')
        toast({title:'Enregistrement impossible',sub:message,kind:'warn',ms:6000});
      refreshPanel();
      return {ok:false,code:'barehands_recorder_disabled',reason:message};
    }
    /* **Les options sont celles de cette séance-là.** Un outil de diagnostic
       qu'on ne peut pas recadencer depuis la console est à moitié inutile, et
       les deux paires dangereuses se refusent **ici**, à la construction,
       plutôt qu'au premier utilisateur qui relirait une trace d'une image. */
    const spec=overrides&&typeof overrides==='object'?overrides:{};
    let flow,started;
    try{flow=recorderFlow(spec.options)}
    catch(error){
      const message=`Enregistrement refusé : ${error&&error.message||error}`;
      view.error=message;console.warn('[barehands] enregistrement refusé',error);
      if(typeof toast==='function')
        toast({title:'Enregistrement impossible',sub:message,kind:'bad',ms:8000});
      refreshPanel();
      return {ok:false,code:error&&error.code||'barehands_recorder_refused',reason:message};
    }
    try{started=flow.start({viewport:{width:window.innerWidth,height:window.innerHeight}})}
    catch(error){
      const message=`Enregistrement refusé : ${error&&error.message||error}`;
      view.error=message;console.warn('[barehands] enregistrement refusé',error);
      if(typeof toast==='function')
        toast({title:'Enregistrement impossible',sub:message,kind:'bad',ms:8000});
      refreshPanel();
      return {ok:false,code:error&&error.code||'barehands_recorder_refused',reason:message};
    }
    /* La couture ne s'ouvre qu'**après** que l'enregistreur a accepté : une
       couture ouverte devant un enregistreur qui a refusé ferait payer chaque
       image pour rien, sans que rien ne l'enregistre. */
    openMeasureSeam('recorder',record=>{
      const flow=recorder;
      if(flow&&flow.isRecording())flow.feed(traceFrame(record));
    });
    startPainting();
    if(typeof toast==='function')
      toast({title:'Enregistrement de diagnostic démarré',
        sub:'Aucune image, aucune vidéo, aucun point de main : seulement des mesures dérivées. Il s’arrête tout seul.',
        kind:'ok',ms:6000});
    refreshPanel();
    return started;
  }
  function stopRecording(){
    const flow=recorder;
    if(!flow||!flow.isRecording()){
      refreshPanel();
      /* Rien n'enregistrait : c'est l'état demandé, donc un succès — et
         `already` le dit, pour que personne n'annonce un arrêt qui n'a pas eu
         lieu (même raison qu'`exitOverlay`). */
      return {ok:true,already:true,recording:false};
    }
    const trace=flow.stop();
    refreshPanel();
    return {ok:true,recording:false,frames:trace?trace.frames.length:0};
  }

  /* **Où la trace va, et ce qu'elle laisse comme preuve.** Elle part sur la
     route, le serveur l'écrit sous `runtime/barehands-traces/` et journalise
     une ligne par enregistrement (`RuntimeJournal`, constat F6 de la Slice 00).
     Un échec d'envoi a ses trois obligations — vu à l'écran, journalisé,
     interface relâchée — et la trace **reste lisible dans la page**
     (`record.trace()`), pour qu'une séance ne soit pas perdue par une panne de
     réseau. */
  async function saveTrace(trace){
    view.trace=null;
    try{
      const answer=await api(TRACE_API,{method:'POST',
        headers:{'Content-Type':'application/json'},
        body:JSON.stringify(trace)});
      view.trace={id:String(answer&&answer.trace_id||''),frames:trace.frames.length,
        path:String(answer&&answer.path||''),error:''};
      console.info('[barehands] trace enregistrée',view.trace);
      if(typeof toast==='function')
        toast({title:'Trace enregistrée',
          sub:`${trace.frames.length} image(s) · ${view.trace.id}`,kind:'ok',ms:6000});
    }catch(error){
      const message=String(error&&error.message||error);
      view.trace={id:'',frames:trace.frames.length,path:'',error:message};
      console.warn('[barehands] trace non enregistrée',error);
      if(typeof toast==='function')
        toast({title:'Trace non enregistrée',
          sub:`${message} — elle reste lisible dans cette page par JarvisBarehands.record.trace().`,
          kind:'bad',ms:9000});
    }
    refreshPanel();
    return view.trace;
  }

  function recordState(){
    const flow=recorder;
    const state=flow?flow.state():{recording:false,frames:0,observed:0,dropped:0,
      elapsedMs:0,remainingMs:0,maxFrames:0,maxDurationMs:0};
    return {installed:!!REC,...state,
      /* Ce que la couture de mesures porte **en ce moment**, relu plutôt que
         promis : c'est ce qui distingue « l'enregistreur écoute » de
         « quelqu'un a fermé la couture sous lui ». */
      seam:measureSeamNames(),
      last:view.trace?{...view.trace}:null};
  }
  function measureSeamNames(){return [...measureSinks.keys()].sort()}

  function recordStateHtml(){
    const state=recordState();
    if(!state.installed)
      return '<div class="notice bad"><strong>Enregistrement indisponible</strong><div class="hint">Son module ne s’est pas installé dans cette page. Rechargez le Control Center ; la console porte la cause exacte. Le reste de Bare Hands fonctionne normalement.</div></div>';
    if(state.recording)
      return `<div class="notice info"><strong>Enregistrement en cours</strong><div class="hint">${esc(String(state.frames))} image(s) retenue(s) sur ${esc(String(state.observed))} vue(s) · ${esc(seconds(state.elapsedMs))} écoulée(s) · il s’arrête tout seul dans ${esc(seconds(state.remainingMs))}, ou par le bouton « Arrêter ». Aucune image, aucune vidéo, aucun point de main n’est retenu.</div></div>`;
    if(state.last&&state.last.error)
      return `<div class="notice bad"><strong>Trace non enregistrée</strong><div class="hint">${esc(state.last.error)} — les ${esc(String(state.last.frames))} image(s) restent lisibles dans cette page par <code>JarvisBarehands.record.trace()</code>.</div></div>`;
    if(state.last)
      return `<div class="notice ok"><strong>Trace enregistrée</strong><div class="hint">${esc(String(state.last.frames))} image(s) · <code>${esc(state.last.id)}</code>. Rejouez-la sous plusieurs réglages avec <code>python -m jarvis barehands-replay</code>.</div></div>`;
    return '<div class="hint">Rien n’est enregistré. Un enregistrement retient des <strong>mesures dérivées</strong> — position brute et filtrée, ratios de pincement, immobilité, issues — et jamais une image, une vidéo ni les points de votre main. Il s’arrête tout seul au bout de deux minutes.</div>';
  }
  function recordHtml(){
    const state=recordState();
    return `<section class="bh-section" id="${SECTION.record}">
      <h3>Enregistrement de diagnostic</h3>
      <div class="hint" style="margin-bottom:12px">Pour régler Bare Hands sur des <strong>faits</strong> plutôt qu'à l'estime : une séance enregistrée une fois se rejoue autant qu'on veut, sous autant de réglages qu'on veut, et rend des mesures comparables. Éteint par défaut, et il ne s'allume que d'ici.</div>
      <div id="barehandsRecordState">${recordStateHtml()}</div>
      <div class="field inline" style="align-items:center;gap:10px;margin-top:14px">
        <button type="button" class="action small${state.recording?'':' primary'}" id="barehandsRecordStart" ${view.busy||state.recording||!state.installed?'disabled':''}>Enregistrer une séance…</button>
        <button type="button" class="action small" id="barehandsRecordStop" ${state.recording?'':'disabled'}>Arrêter</button>
      </div>
    </section>`;
  }

  async function loadProfile(){
    try{
      const state=await api(PROFILE_API);
      view.profile=BH.normalizeProfile(fromProfileState(state));
      view.profileError='';
      setProfile(view.profile);
      console.info('[barehands] profil de calibration relu',
        view.profile.calibrated?'calibré':'aucune mesure');
    }catch(error){
      /* RÈGLE ZÉRO : un profil qu'on n'a pas pu relire n'est pas un profil
         vide. Le moteur garde ses défauts — ce qui est le bon repli — mais
         l'écran le **dit**, sans quoi « pas calibré » et « pas lisible »
         seraient la même phrase. */
      view.profile=null;
      view.profileError=`Profil de calibration illisible : ${error&&error.message||error}`;
      console.warn('[barehands] profil de calibration illisible',error);
    }
    refreshPanel();
  }
  /* La route parle `snake_case`, le contrat `camelCase` : une seule table de
     passage, comme `SETTINGS_WIRE_KEYS` pour les réglages. */
  const PROFILE_WIRE=Object.freeze({pressRatio:'press_ratio',releaseRatio:'release_ratio',
    secondaryPressRatio:'secondary_press_ratio',secondaryReleaseRatio:'secondary_release_ratio',
    jitterPx:'jitter_px',travelSlopNorm:'travel_slop_norm',reachNorm:'reach_norm',quality:'quality'});
  function fromProfileState(state){
    const source=state&&typeof state==='object'?state:{};
    const hands={};
    for(const handedness of BH.HANDEDNESSES){
      const given=(source.hands&&source.hands[handedness])||{};
      const hand={};
      for(const key of Object.keys(PROFILE_WIRE))hand[key]=given[PROFILE_WIRE[key]];
      hands[handedness]=hand;
    }
    /* Les valeurs d'essai acceptées (profil v3, décision 48), par la table de
       passage du contrat. Un profil v2 n'en porte pas : `tuning` vide. */
    const givenTuning=source.tuning&&typeof source.tuning==='object'?source.tuning:{};
    const tuning={};
    for(const key of BH.PROFILE_TUNING_KEYS)tuning[key]=givenTuning[BH.PROFILE_TUNING_WIRE_KEYS[key]];
    return {schemaVersion:source.schema_version,calibrated:source.calibrated,
      updatedAt:source.updated_at,hands,tuning,stages:source.stages,
      wakePosture:wakePostureFromWire(source.wake_posture)};
  }
  /* La posture de réveil apprise (30/09/2026), passée au nom du fil. */
  function wakePostureFromWire(raw){
    if(!raw||typeof raw!=='object')return null;
    const out={};
    for(const key of BH.WAKE_POSTURE_KEYS)out[key]=raw[BH.WAKE_POSTURE_WIRE_KEYS[key]];
    return out;
  }
  function wakePostureToWire(posture){
    if(!posture||typeof posture!=='object')return null;
    const out={};
    for(const key of BH.WAKE_POSTURE_KEYS)out[BH.WAKE_POSTURE_WIRE_KEYS[key]]=posture[key];
    return out;
  }
  function toProfileWire(payload){
    const hands={};
    for(const handedness of BH.HANDEDNESSES){
      const given=(payload.hands&&payload.hands[handedness])||{};
      const hand={};
      for(const key of Object.keys(PROFILE_WIRE))hand[PROFILE_WIRE[key]]=given[key];
      hands[handedness]=hand;
    }
    const tuning={};
    const given=payload.tuning||{};
    for(const key of BH.PROFILE_TUNING_KEYS){
      const value=given[key];
      tuning[BH.PROFILE_TUNING_WIRE_KEYS[key]]=value===undefined?null:value;
    }
    const wire={schema_version:payload.schemaVersion,updated_at:payload.updatedAt,
      hands,tuning,stages:payload.stages,wake_posture:wakePostureToWire(payload.wakePosture)};
    /* **L'enregistrement fusionné** (décision 69) : ce que la calibration
       annonce remplacer, clés de main passées au nom du fil. */
    if(payload.replaces){
      const claimed={};
      for(const [handedness,keys] of Object.entries(payload.replaces.hands||{}))
        claimed[handedness]=keys.map(key=>PROFILE_WIRE[key]||key);
      wire.replaces={hands:claimed,stages:(payload.replaces.stages||[]).slice()};
      if(payload.replaces.wakePosture===true)wire.replaces.wake_posture=true;
    }
    return wire;
  }
  /* **Une recalibration ne perd pas ce qu'un essai a fait accepter** (décision
     48). Le parcours écrit un profil entier, sans `tuning` : on y reporte les
     valeurs acceptées, sauf `clickSlopPx` quand la nouvelle mesure porte un
     `travelSlopNorm` — la mesure qu'on vient de faire remplace alors la
     tolérance réglée à la main, au lieu d'être masquée par elle. */
  function withKeptTuning(payload){
    /* **Clé par clé** (reprise QA) : le parcours rend un `tuning` entier —
       toutes les clés à `null` (`toProfilePayload`) —, donc tester sa seule
       présence jetait toujours les valeurs acceptées. Une valeur de la
       charge utile gagne ; sinon, la valeur enregistrée reste. */
    const saved=(view.profile&&view.profile.tuning)||{};
    const given=(payload&&payload.tuning)||{};
    const measured=BH.HANDEDNESSES.some(h=>payload&&payload.hands&&payload.hands[h]
      &&payload.hands[h].travelSlopNorm!==null&&payload.hands[h].travelSlopNorm!==undefined);
    const tuning={};
    for(const key of BH.PROFILE_TUNING_KEYS){
      const mine=given[key],kept=saved[key];
      if(mine!==null&&mine!==undefined){tuning[key]=mine;continue}
      if(key==='clickSlopPx'&&measured&&kept!==null&&kept!==undefined){
        barehandsLog('info','barehands.tuning_superseded',{key,by:'travelSlopNorm',kept});
        tuning[key]=null;continue;
      }
      tuning[key]=kept===undefined?null:kept;
    }
    return {...payload,tuning};
  }
  /* `opts.source` : `trial` quand c'est une acceptation d'essai, qui écrit
     son `tuning` elle-même ; sinon, la calibration, dont on garde le
     `tuning` enregistré. */
  async function saveProfile(payload,opts){
    const source=opts&&opts.source==='trial'?'trial':'calibration';
    const body=source==='trial'?payload:withKeptTuning(payload);
    const state=await api(PROFILE_API,{method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify(toProfileWire(body))});
    view.profile=BH.normalizeProfile(fromProfileState(state));
    view.profileError='';
    setProfile(view.profile);
    /* Une acceptation d'essai dit **une** issue elle-même (`trial.accept`). */
    if(source!=='trial'&&typeof toast==='function')
      toast({title:'Profil de calibration enregistré',
        sub:view.profile.calibrated?'Bare Hands utilise vos mesures.'
          :'Aucune mesure retenue : Bare Hands garde ses valeurs d’usine.',
        kind:view.profile.calibrated?'ok':'warn',ms:5000});
    return view.profile;
  }
  async function resetProfile(){
    const ok=typeof confirmDialog==='function'?await confirmDialog({
      title:'Réinitialiser le profil de calibration ?',
      lines:['Bare Hands reviendra à ses seuils d’usine pour toutes les mains.',
        'Les réglages Bare Hands ne sont pas touchés.'],
      confirmLabel:'Réinitialiser'}):true;
    if(!ok)return null;
    try{
      const state=await api(PROFILE_API,{method:'DELETE'});
      view.profile=BH.normalizeProfile(fromProfileState(state));
      view.profileError='';
      setProfile(view.profile);
      console.info('[barehands] profil de calibration réinitialisé');
      if(typeof toast==='function')
        toast({title:'Profil réinitialisé',sub:'Bare Hands est revenu à ses seuils d’usine.',kind:'ok',ms:4000});
    }catch(error){
      view.profileError=`Réinitialisation impossible : ${error&&error.message||error}`;
      console.warn('[barehands] profil non réinitialisé',error);
      if(typeof toast==='function')
        toast({title:'Profil non réinitialisé',sub:String(error&&error.message||error),kind:'bad',ms:7000});
    }
    refreshPanel();
    return view.profile;
  }

  /* **Le point d'entrée du parcours**, appelé par le bouton *et* par la voix
     (canal de commandes, Slice 12). Il **confirme** en résolvant `{ok:true}`,
     faute de quoi le canal refuse `barehands_flow_unconfirmed` et JARVIS dit à
     l'utilisateur que ça n'a pas démarré. Il confirme le **démarrage**, pas la
     fin : l'échéance du canal est de trois secondes et une calibration en
     prend trente.

     Les deux refus possibles sont rendus `{ok:false, code}` — le canal les
     traduit en « n'a pas confirmé », ce qui est vrai — **et** dits à l'écran,
     parce que c'est le seul endroit où leur cause exacte survit. */
  async function startCalibration(){
    if(!view.settings.calibrationEnabled){
      const message='La calibration est désactivée dans les réglages Bare Hands. Cochez « Proposer la calibration » pour la relancer.';
      view.error=message;console.warn('[barehands] calibration refusée (désactivée)');
      if(typeof toast==='function')
        toast({title:'Calibration désactivée',sub:message,kind:'warn',ms:6000});
      refreshPanel();
      return {ok:false,code:'barehands_calibration_disabled',reason:message};
    }
    /* Une seule coque : le tutoriel ouvert refuse la calibration plutôt que de
       le recouvrir (décision 26, et `exitOverlay()` n'aurait plus de référent
       unique). */
    const busy=flowBusy('calibration');
    if(busy)return busy;
    const flow=calibrationFlow();
    if(flow.isRunning())return flow.start();
    /* **L'interrupteur appartient à l'utilisateur**, et cette porte est aussi
       celle de la voix. Le § 12 garde délibérément `enable`/`disable` hors de
       la table des commandes pour cette raison ; un parcours qui allumerait
       Bare Hands au passage rendrait la décision contournable par un autre
       nom. On refuse donc, en disant quoi faire — plutôt que d'ouvrir une
       caméra que personne n'a rallumée. */
    if(!view.enabled){
      const message='Bare Hands est éteint : choisissez Bare Hands dans la roue (Sélection › Bare Hands, ou sa Veille), avant de lancer la calibration.';
      view.error=message;console.warn('[barehands] calibration refusée (éteint)');
      if(typeof toast==='function')
        toast({title:'Calibration impossible',sub:message,kind:'warn',ms:6000});
      refreshPanel();
      /* **Son propre code** (Slice 08, report de la Slice 07B).

         Jusqu'ici les deux refus que `startCalibration` connaît d'avance
         partageaient `barehands_calibration_disabled`, et seule la phrase les
         distinguait. Un code existe pour qu'une machine puisse brancher
         dessus ; un code qui ne discrimine rien que la phrase ne dise déjà
         mieux ne fait pas son métier — et c'est la voix qui le paie, puisque
         le canal ne remonte qu'un code et un `reason` à JARVIS.

         Les deux remèdes sont différents et incompatibles : « cochez
         « Proposer la calibration » dans les réglages » contre « choisissez
         Veille ou Actif sur le bouton en haut à gauche ». Un appelant qui veut
         guider l'utilisateur doit pouvoir choisir sans analyser du français.

         Le module HUD avait déjà tranché dans ce sens en inventant
         `barehands_hud_surface_missing` pour sa troisième cause plutôt que de
         la déguiser en « décoché » : on suit ce précédent au lieu de le
         contredire. `disabled` reste ce qu'il dit — la calibration est
         désactivée dans les réglages ; l'extinction de Bare Hands prend
         `barehands_calibration_lifecycle_off`, nommé d'après le cycle de vie
         pour qu'aucun lecteur ne le confonde avec le réglage. */
      return {ok:false,code:'barehands_calibration_lifecycle_off',reason:message};
    }
    /* Réveiller, en revanche, est exactement ce que la voix sait déjà faire
       (`activate` est dans la table) : calibrer demande des mains vivantes. */
    try{await setAwake(true)}
    catch(_error){/* `setAwake` avale ses erreurs dans `view.error` */}
    if(lifecycle()!==BH.LIFECYCLE.ACTIVE){
      const message=view.error||'Bare Hands n’a pas pu activer la caméra : la calibration a besoin de voir vos mains.';
      if(typeof toast==='function')
        toast({title:'Calibration impossible',sub:message,kind:'bad',ms:8000});
      console.warn('[barehands] calibration refusée (caméra)',view.status&&view.status.code);
      refreshPanel();
      return {ok:false,code:'barehands_calibration_no_camera',reason:message};
    }
    startMeasuring();
    const started=flow.start();
    if(started&&started.ok===true&&!started.already)openAgentSession();
    refreshPanel();
    return started;
  }

  /* ------------------------------------------------------------------
     **Le test** (Slice 09 adaptative, décisions 65 à 68).

     Une seconde surface, **distincte** de la calibration : elle mesure le
     profil en vigueur et ne change rien. Elle emprunte la coque plein cadre
     (même voile, même sortie permanente) mais pas la machine d'étapes de la
     calibration : son flux est `createBenchmarkFlow`
     (`control_center_barehands_benchmark_ui.js`), son déroulé
     `createBenchmarkRunner` (Slice 08).

     Ce que la page lui donne, et rien d'autre : une **fabrique de déroulé**
     (qui ne reçoit que des vues gelées — `profileView` refuse toute
     écriture), le magasin de **résumés** (`createSummaryStore`, la seule
     écriture, et ce n'est pas un réglage), et la porte `startCalibrationAt`.
     Aucun `saveSettings`, `saveProfile` ni `trials` n'atteint le flux.

     Pendant un run seulement (consigne, exercice, pause) : la couture de
     mesure est ouverte sous le nom `benchmark` et le moteur est tenu éveillé
     (`keepAwake`), exactement comme pendant une calibration ; les deux se
     rendent à la fin du run, quelle qu'en soit la cause. */
  const BENCH=(typeof JarvisBarehandsBenchmark!=='undefined'&&JarvisBarehandsBenchmark)
    ||window.JarvisBarehandsBenchmark||null;
  const BENCH_UI=(typeof JarvisBarehandsBenchmarkUi!=='undefined'&&JarvisBarehandsBenchmarkUi)
    ||window.JarvisBarehandsBenchmarkUi||null;
  if(!BENCH||!BENCH_UI)
    console.error('[barehands] barehands.benchmark_unavailable '
      +JSON.stringify({error:'le banc ou son écran ne s’est pas installé : « Tester » refusera, le reste de Bare Hands est intact'}));
  let benchmark=null,benchKeepAwake=null;
  /* **Quel profil le test mesure**, pour que l'avant/après se lise : un essai
     en cours (il n'en survit pas hors calibration, mais la règle est
     écrite), sinon « enregistrés » dès que la composition effective diffère
     de celle des valeurs d'usine, sinon « usine ». L'empreinte du résultat
     tranche de toute façon entre deux profils. */
  function benchmarkSource(composition){
    const st=trials.status();
    if(st.active)return {source:BH.BENCHMARK_PROFILE_SOURCE.TRIAL,trialRef:st.trialId};
    const factory=Core.composeEffective({contracts:BH,settings:BH.SETTINGS_DEFAULTS,profile:null,trial:{},session:{},
      viewportWidth:window.innerWidth});
    const same=BENCH.fingerprint({engine:factory.engine,hands:factory.hands,interaction:factory.interaction})
      ===BENCH.fingerprint({engine:composition.engine,hands:composition.hands,interaction:composition.interaction});
    return {source:same?BH.BENCHMARK_PROFILE_SOURCE.DEFAULTS:BH.BENCHMARK_PROFILE_SOURCE.SAVED,trialRef:null};
  }
  /* La fabrique du déroulé : la vue de profil depuis le chemin effectif, le
     **vrai** moteur, la vraie géométrie, un canal de pincement neuf aux
     options vivantes. */
  function createBenchRunner(plan){
    const composition=path.effective();
    if(!composition)throw Object.assign(new Error('la composition effective n’est pas encore posée : réessayez dans un instant'),
      {code:'barehands_benchmark_invalid'});
    const who=benchmarkSource(composition);
    const width=window.innerWidth,height=window.innerHeight;
    return BENCH.createBenchmarkRunner({contracts:BH,core:Core,target:TARGET,geometry:GEOMETRY,calibration:CALIB,
      profile:BENCH.profileView({composition,source:who.source,trialRef:who.trialRef}),plan,
      viewport:{width,height,cx:width/2,cy:height/2},
      pinchChannel:(channel,handedness)=>Core.createPinchChannel(channel,controller.pinchChannelOptions(handedness,channel)),
      log:barehandsLog});
  }
  function benchmarkLifecycle(status){
    const flow=benchmark;
    if(!flow||!flow.running())return;
    /* L'état brut : `starting` (un réveil en cours) n'arrête rien. */
    const raw=String(status&&status.state||'');
    if(raw!=='off'&&raw!=='error')return;
    const now=BH.lifecycleOfControllerState(raw);
    flow.abort(now===BH.LIFECYCLE.OFF?'barehands_benchmark_lifecycle_off':'barehands_benchmark_camera_lost',
      now===BH.LIFECYCLE.OFF
        ?'Bare Hands a été éteint pendant le test : il s’arrête sans rien enregistrer. Rallumez-le pour relancer le test.'
        :`Bare Hands s’est interrompu pendant le test${status&&status.code?` (${status.code})`:''} : le test s’arrête sans rien enregistrer.`);
  }
  function benchSeed(){
    try{
      if(window.crypto&&typeof window.crypto.getRandomValues==='function')
        return window.crypto.getRandomValues(new Uint32Array(1))[0];
    }catch(error){barehandsLog('warn','barehands.benchmark_seed_fallback',{error:String(error&&error.message||error)})}
    return Math.floor(Math.random()*4294967296)>>>0;
  }
  function openBenchSeam(){
    /* Ouverte le temps d'un run seulement : le flux trie lui-même ce qu'il
       prend (consigne et pause ignorées). */
    openMeasureSeam('benchmark',record=>{benchmark.feed(record,controller.semantics())});
    /* Pas de veille pendant un run : la consigne et la pause se lisent mains
       posées, et un exercice sans main doit encore expirer (le chien de garde
       du flux y pourvoit). Posé ici, retiré par `closeBenchSeam`. */
    benchKeepAwake=()=>!!(benchmark&&benchmark.running());
    controllerDeps.keepAwake=benchKeepAwake;
    /* **Jamais d'allumage depuis Éteint** (reprise QA, round 3) : on ne
       réveille qu'un moteur **en veille**, Bare Hands allumé. Éteint ou en
       panne, la porte d'entrée (`benchmarkEntry`) a déjà refusé le run. */
    if(view.enabled&&lifecycle()===BH.LIFECYCLE.SLEEP)setAwake(true).catch(error=>
      barehandsLog('warn','barehands.benchmark_wake_failed',{error:String(error&&error.message||error)}));
    barehandsLog('info','barehands.benchmark_seam_opened',{});
  }
  function closeBenchSeam(){
    const had=measureSinks.has('benchmark');
    closeMeasureSeam('benchmark');
    if(benchKeepAwake&&controllerDeps.keepAwake===benchKeepAwake)delete controllerDeps.keepAwake;
    benchKeepAwake=null;
    if(had)barehandsLog('info','barehands.benchmark_seam_closed',{});
  }
  function benchmarkFlow(){
    if(benchmark)return benchmark;
    benchmark=BENCH_UI.createBenchmarkFlow({document,overlay:shell(),
      now:()=>Date.now(),engineNow:()=>performance.now(),
      setInterval:(fn,ms)=>window.setInterval(fn,ms),clearInterval:id=>window.clearInterval(id),
      setTimeout:(fn,ms)=>window.setTimeout(fn,ms),
      viewport:()=>({width:window.innerWidth,height:window.innerHeight}),
      seed:()=>benchSeed(),calibrationSteps:CALIB.STEPS,
      createRunner:plan=>createBenchRunner(plan),
      canStart:()=>benchmarkEntry(),
      /* Le magasin de résumés de la Slice 08 : il valide avant l'envoi, lit
         `response.ok` et remonte le code du serveur. */
      store:BENCH.createSummaryStore({fetch:(url,init)=>window.fetch(url,init)}),
      onRunStart:()=>openBenchSeam(),
      onRunEnd:()=>closeBenchSeam(),
      onClose:()=>{closeBenchSeam();refreshPanel()},
      /* Le test est déjà refermé quand la calibration s'ouvre : une panne
         imprévue se dit donc en toast (les refus connus ont déjà le leur). */
      calibrate:stage=>startCalibrationAt(stage).catch(error=>{
        if(typeof toast==='function')toast({title:'Calibration impossible',
          sub:String(error&&error.message||error),kind:'bad',ms:8000});
        throw error;
      }),
      log:barehandsLog});
    return benchmark;
  }
  /* **Le point d'entrée du test**, appelé par le menu rapide et l'onglet.
     Mêmes refus que la calibration, sous **ses** codes : Bare Hands éteint
     (`barehands_benchmark_lifecycle_off`), caméra indisponible
     (`barehands_benchmark_no_camera`), un parcours déjà ouvert
     (`barehands_flow_busy`), le module absent
     (`barehands_benchmark_unavailable`). Ne dépend pas de « Proposer la
     calibration » : le test ne mesure pas la main, il ne change rien. */
  function refuseBenchmark(code,title,message,kind){
    view.error=message;console.warn(`[barehands] test refusé (${code})`);
    if(typeof toast==='function')toast({title,sub:message,kind:kind||'warn',ms:7000});
    /* La coque couvre les toasts : quand le test est ouvert, sa ligne le dit. */
    if(benchmark&&benchmark.isOpen())shell().note(message,'bad',8000);
    refreshPanel();
    return {ok:false,code,reason:message};
  }
  const BENCH_OFF_TEXT='Bare Hands est éteint : choisissez Bare Hands dans la roue (Sélection › Bare Hands, ou sa Veille), avant de lancer le test.';
  /* **La porte d'entrée de chaque run** (reprise QA, round 3) : l'ouverture
     et chaque « Relancer le test » passent par elle. Elle n'allume rien :
     Bare Hands éteint (`barehands_benchmark_lifecycle_off`) ou sans caméra
     (`barehands_benchmark_no_camera`) refuse, avec les mêmes phrases. */
  function benchmarkEntry(){
    if(!view.enabled)return refuseBenchmark('barehands_benchmark_lifecycle_off','Test impossible',BENCH_OFF_TEXT);
    const now=lifecycle();
    if(now!==BH.LIFECYCLE.ACTIVE&&now!==BH.LIFECYCLE.SLEEP)
      return refuseBenchmark('barehands_benchmark_no_camera','Test impossible',
        view.error||'Bare Hands n’a pas la caméra : le test a besoin de voir vos mains.','bad');
    return {ok:true};
  }
  async function startBenchmark(){
    const refuse=refuseBenchmark;
    if(!BENCH||!BENCH_UI)return refuse('barehands_benchmark_unavailable','Test indisponible',
      'Le module du test ne s’est pas installé dans cette page : rechargez-la. Le reste de Bare Hands fonctionne.','bad');
    const busy=flowBusy('benchmark');
    if(busy)return busy;
    const flow=benchmarkFlow();
    if(flow.isOpen())return {ok:true,flow:'benchmark',already:true,screen:flow.screen()};
    if(!view.enabled)return refuse('barehands_benchmark_lifecycle_off','Test impossible',BENCH_OFF_TEXT);
    try{await setAwake(true)}
    catch(_error){/* intentional: `setAwake` range ses erreurs dans `view.error`, lu juste en dessous */}
    if(lifecycle()!==BH.LIFECYCLE.ACTIVE)return refuse('barehands_benchmark_no_camera','Test impossible',
      view.error||'Bare Hands n’a pas pu activer la caméra : le test a besoin de voir vos mains.','bad');
    const opened=flow.open();
    refreshPanel();
    return {ok:true,flow:'benchmark',screen:opened.screen};
  }
  /* **Calibrer l'exercice qu'une dimension faible désigne** (décision 67).
     La calibration s'ouvre par sa porte habituelle (`startCalibration`,
     mêmes refus), puis passe **par sa porte publique** `skip('later')`
     chaque écran qui précède l'exercice — la même que le bouton « Passer… »
     et la voix, raison comprise, rangée au rapport. Aucune seconde machine :
     la calibration garde toutes ses règles (rien ne s'enregistre sans
     « Enregistrer »). */
  async function startCalibrationAt(stage){
    const answer=await startCalibration();
    if(!answer||answer.ok!==true)return answer;
    const flow=calibration;
    let skipped=0;
    while(flow&&flow.isRunning()&&flow.stepId()!==stage&&skipped<=BH.STAGES.length){
      const passed=flow.skip('later');
      if(!passed||passed.ok!==true)break;
      skipped+=1;
    }
    const reached=!!flow&&flow.isRunning()&&flow.stepId()===stage;
    barehandsLog('info','barehands.calibration_focus',{stage,reached,skipped});
    /* Les exercices passés gardent ce qui était enregistré pour eux
       (enregistrement fusionné, décision 69). */
    if(reached&&skipped)
      shell().note('Exercice conseillé par le test. Les exercices d’avant sont passés (« plus tard ») : '
        +'ce qui était enregistré pour eux est gardé.','',9000);
    else if(!reached)
      shell().note('L’exercice conseillé par le test n’a pas pu être atteint : la calibration part du début.','bad',9000);
    return {...answer,focus:stage,reached,skipped};
  }

  /* ------------------------------------------------------------------
     **La séance de l'agent** (Slice 06 adaptative, décisions 50 à 55). Elle
     s'ouvre avec la calibration et se ferme avec elle : la séance (retours,
     hypothèses, essais), les commandes de repli dans la coque, et la
     déclaration au serveur, qui en tire le mode du cerveau et la porte des
     outils `calibration_*`. */
  let agentSession=null,agentCoach=null,agentReporter=null,agentPanel=null;
  /* **Les événements de la calibration, numérotés** (retour du 28/09). Le
     parcours (étape ouverte, revue prête, décision, rapport) et la séance de
     l'agent (proposition prête, essai appliqué, jugé, défait) passent tous
     par ici : chacun reçoit une révision monotone, rafraîchit le panneau et
     part au Control Center, qui en tient le fil pour le cerveau. Une action
     métier = un événement métier, qu'elle vienne d'un bouton, de la voix ou
     du panneau (la source est dans l'événement). */
  let calibrationRevision=0;
  const calibrationEventLog=[];
  function calibrationEvent(event){
    calibrationRevision+=1;
    const stamped=Object.freeze({...event,revision:calibrationRevision});
    calibrationEventLog.push(stamped);
    if(calibrationEventLog.length>40)calibrationEventLog.shift();
    barehandsLog('info','barehands.calibration_event',{type:stamped.type,revision:stamped.revision,
      stage:stamped.stage||null,decision:stamped.decision||null,source:stamped.source||null});
    if(agentPanel){
      try{agentPanel.refresh()}
      catch(error){barehandsLog('warn','barehands.calibration_panel_refresh_failed',{error:String(error&&error.message||error)})}
    }
    reportCalibrationEvent(stamped);
  }
  /* Le stockage du navigateur pour la place du panneau : un confort, jamais
     un état ; absent ou bloqué, le panneau reprend sa place par défaut. */
  function panelStorage(){
    try{return typeof window!=='undefined'&&window.localStorage?window.localStorage:null}
    catch(error){return null}
  }
  const CALIBRATION_SESSION_API='/api/barehands/calibration-session';
  const SESSION_REFUSAL_TEXT=Object.freeze({
    barehands_calibration_session_busy:'La calibration vocale est active dans un autre onglet : celui-ci n’est pas piloté par la voix.',
    barehands_disabled:'Bare Hands est éteint : la séance de calibration est fermée.',
  });
  function openAgentSession(){
    if(!AGENT||agentSession)return agentSession;
    try{
      /* L'horloge de séance du parcours (décision 58) : retours, essais et
         lignes de mesures sur la même origine. */
      const flowSession=calibration&&typeof calibration.session==='function'?calibration.session():null;
      agentSession=AGENT.createCalibrationAgentSession({contracts:BH,
        origin:flowSession?flowSession.clockOrigin:undefined,
        flow:()=>calibration,trials:()=>trials,
        values:()=>({effective:trials.status().effective,saved:composeFor(view.settings,{}).layers.effective,
          trial:trials.delta()}),
        now:()=>Date.now(),log:barehandsLog,
        /* Ce que la séance annonce (proposition, essai) : le même fil que le
           parcours, la même révision. */
        emit:event=>calibrationEvent(event),revision:()=>calibrationRevision,
        /* Cette page tient-elle la séance côté serveur ? (second onglet) */
        held:()=>!!agentReporter&&agentReporter.held(),
        refusal:()=>agentReporter?agentReporter.refusal():null});
      agentCoach=AGENT.createCoachPanel({document,session:agentSession,rootSelector:BH.DOM.flowRootSelector,
        log:barehandsLog});
      const regions=shell().regions();
      if(regions)agentCoach.mount(regions.feedback);
      /* Le panneau de calibration, flottant à gauche dans la coque. */
      agentPanel=AGENT.createCalibrationPanel({document,session:agentSession,flow:()=>calibration,
        rootSelector:BH.DOM.flowRootSelector,log:barehandsLog,storage:panelStorage(),
        viewport:()=>({width:window.innerWidth,height:window.innerHeight})});
      const flowRoot=document.getElementById(BH.DOM.flowRootId);
      if(flowRoot)agentPanel.mount(flowRoot);
      agentReporter=AGENT.createSessionReporter({
        /* `api()` range l'objet d'erreur du canal dans `message` (« [object
           Object] ») : le code, lui, arrive par l'en-tête (`e.code`). Le
           message lisible se reconstruit ici depuis le code. */
        post:async body=>{
          try{
            return await api(CALIBRATION_SESSION_API,{method:'POST',headers:{'Content-Type':'application/json'},
              body:JSON.stringify(body)});
          }catch(error){
            const code=error&&error.code?String(error.code):'';
            throw Object.assign(new Error(SESSION_REFUSAL_TEXT[code]
              ||(String(error&&error.message||error)==='[object Object]'?`refus ${code||error&&error.status||''}`:String(error&&error.message||error))),
              {code,status:error&&error.status});
          }
        },
        onHeld:()=>{const ch=window.JarvisBarehandsCommandChannel;if(ch&&typeof ch.resync==='function')ch.resync()},
        onDisabled:()=>{
          /* Bare Hands éteint ailleurs (autre page, voix, fichier) : la séance
             est fermée au serveur ; la calibration se ferme ici, l'essai non
             gardé est défait (sortie ordinaire), et c'est dit une fois. */
          if(calibration&&calibration.isRunning())calibration.exit('Bare Hands éteint');
          if(typeof toast==='function')toast({title:'Calibration fermée',
            sub:'Bare Hands a été éteint : la calibration s’est fermée, le réglage d’essai non gardé est défait.',kind:'warn',ms:8000});
        },
        onRefused:()=>{if(agentCoach)agentCoach.announce(SESSION_REFUSAL_TEXT.barehands_calibration_session_busy,'bad')},
        setInterval:(fn,ms)=>window.setInterval(fn,ms),clearInterval:id=>window.clearInterval(id),
        running:()=>!!(calibration&&calibration.isRunning()),
        exercise:()=>calibration?calibration.stepId():null,
        trial:()=>{const st=trials.status();return st.active?st.trialId:null},
        /* `pagehide` : une balise survit à la fermeture, un `fetch` non. */
        beacon:body=>typeof navigator!=='undefined'&&typeof navigator.sendBeacon==='function'
          &&!!navigator.sendBeacon(CALIBRATION_SESSION_API,
          /* Type « simple » (CORS-safelisted) : Chrome refuse une balise
             `application/json`. Le serveur lit le corps comme du JSON strict,
             quel que soit l'en-tête. */
          new Blob([JSON.stringify(body)],{type:'text/plain;charset=UTF-8'})),
        log:barehandsLog});
      agentReporter.start();
    }catch(error){
      /* La calibration continue sans agent : c'est dit, et la voix refusera. */
      barehandsLog('error','barehands.calibration_agent_open_failed',{error:String(error&&error.message||error)});
      closeAgentSession('open_failed');
    }
    return agentSession;
  }
  const CALIBRATION_EVENT_API='/api/barehands/calibration-event';
  function reportCalibrationEvent(event){
    if(!agentReporter||!agentReporter.held())return;
    /* Une étape qui s'ouvre rafraîchit aussi la séance au serveur tout de
       suite (l'exercice à l'écran), sans attendre le battement. */
    if(event.type==='stage_entered')agentReporter.pulse();
    const session=agentReporter.session();
    /* Une revue part avec ce que la séance sait de l'étape : valeurs
       enregistrées et effectives, historique des essais, ressentis — ce
       dont le cerveau a besoin pour proposer sans aller chercher ailleurs. */
    let context;
    if(event.type==='review_ready'&&agentSession){
      try{context=agentSession.reviewContext(event.stage)}
      catch(error){barehandsLog('warn','barehands.calibration_context_failed',{error:String(error&&error.message||error)})}
    }
    api(CALIBRATION_EVENT_API,{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({...event,...(context?{context}:{}),session})})
      .then(answer=>barehandsLog('info','barehands.calibration_event_sent',
        {type:event.type,stage:event.stage||null,queued:!!(answer&&answer.queued)}))
      .catch(error=>barehandsLog('warn','barehands.calibration_event_failed',
        {type:event.type,code:error&&error.code?String(error.code):'',error:String(error&&error.message||error)}));
  }
  function closeAgentSession(reason){
    if(agentReporter)agentReporter.stop();
    if(agentCoach)agentCoach.close();
    if(agentPanel)agentPanel.close();
    if(agentSession)barehandsLog('info','barehands.calibration_agent_closed',{reason:String(reason||'')});
    agentSession=null;agentCoach=null;agentReporter=null;agentPanel=null;
  }
  /* Le point d'entrée des commandes `calibration_*` (canal de commandes).
     Hors séance : refus nommé, jamais un succès par défaut. */
  const AGENT_SAID=Object.freeze({feedback:'Ressenti noté (voix).',hypothesis:'Piste notée, à tester.',
    prepare:'Proposition prête dans le panneau : rien n’est appliqué tant que vous ne la validez pas.',
    resolve:'Essai jugé sur les mesures.',
    rollback:'Essai annulé : le réglage d’avant est revenu.',accept:'Réglage gardé et enregistré.',
    rerun:'On refait l’exercice.',next:'Exercice suivant.'});
  const agentInactive=message=>Object.freeze({ok:false,code:'barehands_calibration_inactive',
    errors:Object.freeze([Object.freeze({code:'barehands_calibration_inactive',message})])});
  /* `pagehide` : la séance se ferme au serveur par une balise. Nommée pour
     que son branchement se lise (et se teste). */
  function closeSessionOnPageHide(){if(agentReporter)agentReporter.beacon()}
  function agentCall(op,payload){
    if(!agentSession||!calibration||!calibration.isRunning())
      return agentInactive('Aucune séance de calibration n’est ouverte à l’écran.');
    /* La porte « cette page tient la séance » et l'aiguillage vivent dans la
       séance de l'agent (`command`), testés sous node. */
    const answer=agentSession.command(op,payload);
    /* **La voix se voit** (RÈGLE ZÉRO) : ce que l'agent vient de faire s'écrit
       dans la ligne des commandes de repli, en mots d'utilisateur. */
    Promise.resolve(answer).then(result=>{
      if(!agentCoach)return;
      agentCoach.refresh();
      /* Refaire et continuer **réussis** changent l'écran : le nouvel écran
         est la réponse, une ligne « Exercice suivant. » y resterait périmée.
         Refusés, ils se disent. */
      if(agentPanel)agentPanel.refresh();
      if(op==='status'||((op==='next'||op==='rerun'||op==='commit')&&result&&result.ok))return;
      if(result&&result.ok)agentCoach.announce(op==='resolve'&&result.result&&result.result.basis==='feeling'
        ?'Essai jugé sur votre ressenti, sans mesure.':AGENT_SAID[op]||'Fait.','ok');
      else agentCoach.announce(AGENT.userText(result&&result.errors&&result.errors[0]?result.errors[0].code:''),'bad');
    }).catch(error=>barehandsLog('error','barehands.calibration_agent_call_failed',{op,error:String(error&&error.message||error)}));
    return answer;
  }
  /* **La porte « séance active » de `JarvisBarehands.trial`** (report de la
     Slice 04, reprise QA de la Slice 06). Hors calibration, un essai ne
     s'applique, ne se défait ni ne se garde par la surface publique ; lectures
     et `discard` restent libres. Aucun appelant de production n'avait besoin
     d'une exemption (`{source:'ui'}` n'avait aucun appelant — les commandes de
     repli passent par la séance de l'agent) : elle est retirée. Le
     gestionnaire sans porte reste lisible pour le diagnostic et les tests,
     comme les autres instances vivantes, sous `adapters.trials`. */
  function trialGate(){
    if(calibration&&calibration.isRunning())return null;
    return Object.freeze({ok:false,code:'barehands_calibration_inactive',
      message:'Un essai ne se fait que pendant une calibration.',
      applied:Object.freeze({}),rejected:Object.freeze([]),trialId:null,appliedAt:null});
  }
  window.addEventListener('pagehide',closeSessionOnPageHide);
  /* La surface d'essai : gardée (`JarvisBarehands.trial`) ou nue
     (`adapters.trials`, diagnostic et tests). Une seule implantation. */
  function trialSurface(gated){
    const gate=()=>gated?trialGate():null;
    return Object.freeze({
      apply:patch=>gate()||trials.apply(patch),
      rollback:opts=>gate()||trials.rollback(opts),
      discard:reason=>trials.discard(reason),
      /* **Une** issue à l'écran, quelle qu'elle soit : les rangements
         intermédiaires (profil, réglages, compensation) se taisent. */
      accept:async()=>{
        const refused=gate();
        if(refused)return refused;
        const receipt=await trials.accept();
        if(typeof toast==='function')toast(receipt.ok
          ?{title:'Essai accepté',sub:`Rangé : ${Object.keys(receipt.accepted||{}).join(', ')}.`,kind:'ok',ms:5000}
          :{title:'Essai non accepté',sub:`${receipt.message||receipt.code}${receipt.cause&&receipt.cause.code?` (${receipt.cause.code})`:''}`,
            kind:receipt.code==='barehands_trial_nothing_to_accept'?'warn':'bad',ms:8000});
        refreshPanel();
        return receipt;
      },
      status:()=>trials.status(),
      history:()=>trials.history(),
    });
  }

  /* **L'alias déprécié `tutorial`** (Slice 07B ; décisions 10 et 17,
     architecture §9, READINESS §4).

     Le parcours de tutoriel n'existe plus : son module est supprimé, son
     entrée de réglages est partie à la Slice 02, et le menu du clic droit n'en
     a jamais eu. Ce qui reste est **le nom**, et il reste parce que le
     supprimer coûte plus qu'il ne rapporte : `tutorial` est miroité sous
     assertion de parité au chargement dans `control_center_barehands_commands.js`
     (`ENTRY_POINTS`), `jarvis/domain/barehands_command.py` (`COMMANDS`) et
     `jarvis/runtime/barehands_mcp.py` (`TOOL_NAMES`/`TOOL_COMMANDS`, assertion
     en fin de module). Retirer le nom est une rupture coordonnée sur trois
     fichiers, alors que l'alias tient le contrat **et** l'exigence produit —
     une seule surface visible.

     **Il ouvre la calibration, et il le dit.** Le canal de commandes rapporte
     ce que la page constate, jamais ce qu'on lui a demandé (§12) : un alias
     qui rendrait `{ok:true}` nu ferait dire à JARVIS « j'ai lancé le
     tutoriel » devant une calibration. La confirmation porte donc un `reason`
     que le canal recopie dans le reçu, que le courtier renvoie et que l'outil
     MCP colle à sa phrase — l'appelant lit, de bout en bout, qu'il a eu la
     calibration.

     **Il réveille, contrairement à l'ancien `startTutorial()`.** Celui-ci ne
     réveillait délibérément pas, parce que sa première étape *était* le geste
     de réveil et que l'exécuter à la place de l'utilisateur lui retirait ce
     qu'on prétendait lui apprendre. Cette étape n'existe plus. Ce qui s'ouvre
     maintenant est une calibration, qui a besoin de voir des mains pour
     mesurer quoi que ce soit : garder la non-veille protégerait une garantie
     qui n'a plus d'objet, et ferait refuser `barehands_calibration_no_camera`
     à toute commande vocale `tutorial`. `startCalibration()` réveille ; l'alias
     hérite de ce réveil, et c'est le bon comportement.

     **Ses refus gardent le nom de ce qui a refusé.** L'appelant a demandé
     `tutorial` et a obtenu la calibration ; quand elle refuse, le code est
     `barehands_calibration_disabled` ou `barehands_calibration_no_camera`, pas
     un code en `tutorial_*`. Renommer le refus cacherait **lequel** des deux
     parcours a échoué, ce qui est précisément la vérité que l'alias doit
     laisser passer. */
  const TUTORIAL_ALIAS_REASON='Commande dépréciée : le parcours de tutoriel a été retiré, '
    +'c’est la calibration qui a été ouverte.';
  async function startTutorialAlias(){
    /* La dépréciation est un fait de la page, donc elle part dans la console
       de la page — à l'appel, pas dans un document que personne ne relit. */
    console.warn('[barehands] barehands.tutorial_deprecated '
      +JSON.stringify({replacedBy:'calibration',reason:TUTORIAL_ALIAS_REASON}));
    const answer=await startCalibration();
    /* **On n'invente pas un succès, et on ne maquille pas un refus.** Ce que
       `startCalibration()` a rendu passe tel quel ; on n'y ajoute que la
       phrase qui dit quel parcours s'est ouvert, et seulement quand il s'est
       ouvert. Un refus garde son code et son motif : c'est sa cause exacte
       qui doit remonter, pas la nôtre. */
    if(!answer||answer.ok!==true)return answer;
    return {...answer,flow:'calibration',deprecated:true,reason:TUTORIAL_ALIAS_REASON};
  }

  /* **Sortir de la surimpression**, quelle qu'elle soit. Troisième sortie du
     contrat de Slice, à côté du bouton « Quitter » et de la touche Échap :
     « Jarvis, ferme la surimpression ».

     Il **confirme** même quand rien n'était ouvert, et c'est le même
     raisonnement que `deactivate` au § 12 (« ne pilote plus » est vrai en
     veille comme éteint) : ce que l'appelant demande est qu'il n'y ait pas de
     surimpression, et il n'y en a pas. Répondre « non » ferait dire à JARVIS
     que ça n'a pas marché devant un écran qui montre exactement l'état
     demandé. Le reçu dit lequel des deux cas s'est produit (`closed`). */
  function exitOverlay(){
    const open=openFlow();
    if(!open){
      console.info('[barehands] sortie de surimpression : aucune n’était ouverte');
      /* **`already` pour la même raison que les deux autres parcours**
         (Slice 10) : c'est un succès, mais rien n'a changé. Sans ce drapeau
         le canal rend `applied` et JARVIS dit « je l'ai fermée » devant un
         écran où il n'y avait rien — le faux récit exact que le vocabulaire
         `duplicate` existe pour éviter. `closed` reste ce qu'il a toujours
         été : ce que la page a fait, que les tests de la Slice 09 lisent. */
      return {ok:true,flow:null,closed:false,already:true};
    }
    open.flow.exit('voix ou commande');
    stopMeasuring();
    refreshPanel();
    return {ok:true,flow:open.name,closed:true};
  }

  /* ------------------------------------------------------------------
     Ce que la voix vient de faire, **à l'écran** (Slice 09, Issue R13 de la
     Slice 12).

     La RÈGLE ZÉRO n'était pas violée — l'utilisateur *entend* JARVIS — mais un
     opérateur qui regarde la fenêtre ne pouvait pas distinguer une commande
     vocale d'un clic, et une commande vocale **refusée** ne laissait rien du
     tout à l'écran : un `console.warn`, et le silence. Le canal de la Slice 12
     avait déjà toute la matière ; ce qui manquait était le rendu, et il a été
     mis en attente de la Slice qui déciderait ce que la surimpression montre.

     Trois surfaces, parce qu'aucune seule ne suffit :
     - la **coque**, quand un parcours est ouvert : elle recouvre les toasts
       (z-index 2147482000 contre 70), donc c'est la seule qu'on regarde ;
     - un **toast**, panneau fermé — le cas ordinaire d'une commande vocale ;
     - une **ligne de la partie Bare Hands d'Avancé › Diagnostics** (l'ancien
       panneau Expérimental), qui survit au toast et porte l'heure, le nom,
       l'issue et le code du refus. */
  const VOICE_OUTCOME=Object.freeze({applied:'appliquée',duplicate:'déjà dans cet état',refused:'refusée'});
  /* Combien de temps le reçu d'une commande vocale est **tenu** dans la coque
     (`note(..., holdMs)`, Slice 10). Les mêmes durées que les toasts de
     l'autre branche, pour que la même commande ne se lise pas deux fois moins
     longtemps selon qu'un parcours est ouvert ou non. Bornées : la RÈGLE ZÉRO
     interdit autant l'état qui ne se voit pas que celui qui dure toujours. */
  const VOICE_NOTE_HOLD_MS=Object.freeze({refused:9000,applied:3000});
  function recordVoiceCommand(entry){
    const source=entry&&typeof entry==='object'?entry:{};
    const record={
      name:String(source.name||'?'),
      outcome:String(source.outcome||'refused'),
      code:source.code?String(source.code):'',
      reason:source.reason?String(source.reason):'',
      lifecycle:source.lifecycle?String(source.lifecycle):'',
      at:Date.now(),
    };
    view.voice=record;
    const said=VOICE_OUTCOME[record.outcome]||record.outcome;
    const line=`Commande vocale « ${record.name} » : ${said}`;
    /* Le chemin **normal** se journalise aussi : un journal qui ne porte que
       les échecs rend « rien dans le journal » indiscernable de « mort ». */
    if(record.outcome==='refused')console.warn('[barehands] commande vocale refusée',record);
    else console.info('[barehands] commande vocale',record);
    const open=openFlow();
    /* **Tenue, sinon elle n'existe pas** (Slice 10). La ligne était écrite
       dans la coque puis effacée par le `paint()` du parcours à l'image
       suivante — 16 à 33 ms à 30-60 images par seconde. La coque couvre le
       panneau (z-index 2147482000 contre 70), et aucun toast n'est posé dans
       ce cas : un refus de commande vocale pendant un tutoriel était donc
       invisible partout, dans le seul cas que la Slice 09 désigne comme celui
       qu'on regarde. `VOICE_NOTE_HOLD_MS` la tient le temps qu'on la lise, et
       pas plus : l'étape doit pouvoir reprendre la parole. Un refus est tenu
       plus longtemps qu'un succès, comme les toasts de l'autre branche. */
    if(open)shell().note(`${line}${record.reason?` — ${record.reason}`:''}`,
      record.outcome==='refused'?'bad':'ok',
      record.outcome==='refused'?VOICE_NOTE_HOLD_MS.refused:VOICE_NOTE_HOLD_MS.applied);
    else if(typeof toast==='function')
      toast({title:line,sub:record.reason||record.code
        ||`Bare Hands est ${LIFECYCLE_LABEL[record.lifecycle]||record.lifecycle||'?'}.`,
        kind:record.outcome==='refused'?'bad':'ok',
        ms:record.outcome==='refused'?9000:3000});
    refreshPanel();
    return record;
  }
  /* Ce que le panneau en dessine. Séparé du reste du statut : une commande
     vocale n'est pas un état du cycle de vie, et les mêler ferait disparaître
     la trace au premier changement d'état. */
  function voiceHtml(){
    const record=view.voice;
    if(!record)
      return '<div class="hint">Aucune commande vocale reçue depuis le chargement de cette page.</div>';
    const when=new Date(record.at).toLocaleTimeString('fr-FR');
    const said=VOICE_OUTCOME[record.outcome]||record.outcome;
    const why=record.outcome==='refused'
      ?` <span class="hint">— ${esc(record.code||'sans code')}${record.reason?` : ${esc(record.reason)}`:''}</span>`:'';
    return `<div class="notice ${record.outcome==='refused'?'bad':'info'}">
      <strong>${esc(when)} · ${esc(record.name)} · ${esc(said)}</strong>${why}
      <div class="hint">Cycle de vie relu après l’appel : <strong>${esc(LIFECYCLE_LABEL[record.lifecycle]||record.lifecycle||'inconnu')}</strong>. La voix et le bouton passent par le même point d’entrée.</div></div>`;
  }

  /* Écrire un réglage : appliqué **tout de suite** au moteur (la main suit
     sans attendre le réseau), puis enregistré. Un échec d'écriture rend
     l'ancienne valeur au moteur *et* à l'écran — laisser le moteur sur une
     valeur que le serveur a refusée ferait mentir la case qu'on vient de
     décocher. Les trois obligations de la règle zéro : vu (bandeau + toast),
     journalisé (console, seul canal de cette page), relâché (`finally`). */
  /* `opts.source === 'trial'` : l'appelant est l'acceptation d'un essai
     (Slice 04 adaptative). Elle ne veut ni toast (elle dira **une** issue) ni
     un `null` muet : un refus **lève**, avec son code, pour que la cause
     arrive dans le reçu. */
  async function saveSettings(patch,opts){
    const quiet=!!(opts&&opts.source==='trial');
    const refusal=(code,message)=>{
      if(quiet)throw Object.assign(new Error(message),{code});
      return null;
    };
    /* Une écriture pendant qu'une autre part n'est pas prise — mais elle se
       **dit**. Les contrôles de l'écran sont désarmés pendant l'attente, donc
       seul un appelant sans écran peut arriver ici : la voix (Slice 12) et la
       console. C'est précisément celui à qui un abandon muet ne laisse rien à
       lire, et il rendait `null` comme un refus sans qu'aucun mot ne dise
       lequel des deux. */
    if(view.busy){
      const message='Un réglage Bare Hands est déjà en cours d’enregistrement ; celui-ci n’a pas été pris. Réessayez dans un instant.';
      view.error=message;
      console.warn('[barehands] réglage non pris (écriture en cours)',Object.keys(patch||{}));
      if(!quiet&&typeof toast==='function')
        toast({title:'Réglage Bare Hands non pris',sub:message,kind:'warn',ms:5000});
      refreshPanel();
      return refusal('barehands_settings_busy',message);
    }
    const previous=view.settings;
    let next=null;
    try{
      /* Un outil **inconnu** se refuse ici, avant toute normalisation.
         `normalizeTool` tolère l'inconnu parce qu'il relit un schéma stocké ;
         une écriture, elle, est une question posée à la table des outils
         (contrat § 8), et la réponse est non. Sans cette ligne, `tool('ciseaux')`
         devenait `pointer`, partait sur le fil **déjà normalisé** — donc le
         refus du serveur était inatteignable depuis la page — et se
         journalisait « réglage enregistré ». Un outil déclaré mais **sans
         moteur** passerait ici et se ferait refuser par le serveur, seul à
         savoir ce qu'il sert : les deux refus gardent leur phrase et leur
         auteur. La table n'en déclare aucun depuis que la couche d'annotation
         est hors V1, mais la porte reste la recette d'extension. */
      if(patch&&patch.tool!==undefined)BH.toolCapability(patch.tool);
      next=BH.normalizeSettings({...previous,...(patch||{})});
      /* Un réglage écrit l'emporte sur la porte console de la même clé
         (`targetAssistance`, `targetPreview`) : sans cela, le curseur
         d'assistance n'aurait plus d'effet après un essai console. */
      path.clearSession(Object.keys(patch||{}));
      applyEffective(next);
    }catch(error){
      view.error=`Réglage refusé : ${error&&error.message||error}`;
      console.warn('[barehands] réglage refusé',(error&&error.code)||'',error);
      if(!quiet&&typeof toast==='function')
        toast({title:'Réglage Bare Hands refusé',sub:String(error&&error.message||error),kind:'bad',ms:7000});
      try{applyEffective(previous)}catch(_error){/* l'ancien a déjà été accepté */}
      refreshPanel();
      return refusal((error&&error.code)||'barehands_settings_refused',String(error&&error.message||error));
    }
    view.settings=next;view.busy=true;view.error='';
    refreshPanel();
    try{
      const state=await api(API,{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify(BH.toServerPayload(next))});
      view.busy=false;
      applyServerState(state);
      console.info('[barehands] réglage enregistré',Object.keys(patch||{}));
      return view.settings;
    }catch(error){
      view.settings=previous;
      try{applyEffective(previous)}catch(_error){/* l'ancien a déjà été accepté */}
      view.error=`Réglage non enregistré : ${error&&error.message||error}`;
      console.warn('[barehands] écriture des réglages',error);
      if(!quiet&&typeof toast==='function')
        toast({title:'Réglage Bare Hands non enregistré',sub:String(error&&error.message||error),kind:'bad',ms:7000});
      return refusal((error&&error.code)||(error&&error.status?`http_${error.status}`:'barehands_settings_not_saved'),
        String(error&&error.message||error));
    }finally{
      view.busy=false;
      refreshPanel();
    }
  }

  /* Nom visible du cycle de vie, lu du contrat plutôt que de l'état interne.
     `starting` fait exception, et c'est voulu des deux côtés : le contrat le
     range sous `off` parce que rien n'interagit et que rien n'est tenu pour de
     bon — mais l'afficher « Éteint » sous un bouton « Allumer et activer »,
     pendant que le statut juste en dessous dit « Bare Hands démarre… », donnait
     un écran qui se contredit et un bouton qui ne fait rien (`enable()` rend
     `starting` sans attendre le démarrage en vol : le contrôleur se posait en
     veille, jamais en interaction, et l'utilisateur devait recliquer sans
     savoir pourquoi). L'écran nomme donc le démarrage. */
  const LIFECYCLE_LABEL=Object.freeze({off:'Éteint',starting:'Démarrage…',sleep:'En veille',active:'Actif',
    /* Arrêté sans l'avoir demandé : le motif exact reste dans `view.status.code`
       et s'affiche juste en dessous, il n'est pas aplati dans l'état. */
    error:'Interrompu'});
  const lifecycle=()=>BH.lifecycleOfControllerState(controller.state());
  const starting=()=>controller.state()===Core.STATE.STARTING;

  /* RULE ZERO. Le démarrage attend `getUserMedia`, qui n'a pas de délai et ne
     peut pas en avoir : derrière, c'est une invite de permission qu'un humain
     met le temps qu'il veut à lire. Un état qui peut durer doit donc dire
     **depuis combien de temps** il dure — sinon « démarre… » et « bloqué » se
     ressemblent — et **comment en sortir**.

     **Le compteur de secondes, lui, a déménagé** (Slice 01) : il vit sous le
     bouton de cycle de vie Bare Hands, qui est visible même l'onglet fermé, alors que
     celui d'ici ne s'affichait que dans un modal ouvert. Ce battement-là reste
     pour une autre raison, et elle survit au déménagement : c'est le seul
     réveil périodique pendant `starting`, donc le seul chemin qui repasse par
     `publishLifecycle()` si le contrôleur quitte le démarrage sans qu'aucun
     statut ne parte. Un instantané inchangé ne se republie pas, donc il ne
     coûte rien quand il n'y a rien à dire. */
  let startingTimer=0;
  function stopStartingClock(){
    if(startingTimer){clearInterval(startingTimer);startingTimer=0}
  }
  function watchStartingClock(){
    if(!starting()){stopStartingClock();return}
    if(startingTimer)return;
    startingTimer=setInterval(()=>{
      if(!starting()){stopStartingClock();return}
      refreshPanel();
    },1000);
  }

  /* Réveil et mise en veille à la main : le second chemin d'activation exigé
     par la décision 4, à côté de la posture en C. La voix empruntera le même
     (`window.JarvisBarehands.activate`) quand son canal existera. */
  /* **La veille demandée gagne** (Slice 10, résidu de la QA de la Slice 07).
     Un parcours ouvert tient le moteur éveillé (`keepAwake`) : sans ceci, une
     mise en veille demandée à la voix ou au bouton pendant la calibration
     était défaite à l'image suivante par le guetteur — la demande de
     l'utilisateur ignorée sans un mot. Règle : une veille **explicite**
     (bouton, voix, `JarvisBarehands.sleep()`) ferme d'abord le parcours ouvert
     par sa sortie ordinaire (calibration : rien n'est enregistré, l'essai en
     cours est défait ; test : rien n'est rangé), le dit, puis endort le
     moteur. La veille **automatique** (trente secondes sans main) reste, elle,
     tenue par `keepAwake`. */
  const SLEEP_ENDS_FLOW=Object.freeze({
    calibration:'Mise en veille demandée : la calibration est arrêtée. Rien n’est enregistré.',
    calibrationTrial:'Mise en veille demandée : la calibration est arrêtée. Rien n’est enregistré et l’essai en cours est défait.',
    benchmark:'Mise en veille demandée : le test est arrêté. Rien n’est enregistré.',
  });
  function endFlowForSleep(){
    const open=openFlow();
    if(!open)return null;
    /* L'essai n'est dit défait que s'il y en avait un (reprise QA) : la
       phrase ne promet pas une annulation qui n'a pas eu lieu. */
    let trialOpen=false;
    try{trialOpen=open.name==='calibration'&&trials.status().active===true}
    catch(error){barehandsLog('warn','barehands.sleep_trial_unreadable',{error:String(error&&error.message||error)})}
    barehandsLog('info','barehands.sleep_ends_flow',{flow:open.name,trialRolledBack:trialOpen});
    try{open.flow.exit('veille demandée')}
    catch(error){barehandsLog('error','barehands.sleep_ends_flow_failed',
      {flow:open.name,error:String(error&&error.message||error)})}
    if(open.name==='calibration')stopMeasuring();
    if(typeof toast==='function')
      toast({title:'Bare Hands en veille',sub:SLEEP_ENDS_FLOW[trialOpen?'calibrationTrial':open.name],kind:'info',ms:8000});
    return open.name;
  }
  async function setAwake(awake){
    view.busy=true;view.error='';refreshPanel();
    try{
      if(awake)await controller.activate();
      else{endFlowForSleep();controller.sleep()}
    }catch(error){
      view.error=`Activation impossible : ${error&&error.message||error}`;
      console.warn('[barehands] activation',error);
    }
    view.busy=false;refreshPanel();
  }

  /* **R3.** `enabled` est le seul réglage dont l'état moteur ne passe pas par
     `applyToEngine` : la caméra est rendue **avant** l'écriture, exprès, pour
     qu'une décoche libère l'objectif sans attendre le réseau. L'échec
     d'écriture rendait donc l'ancienne valeur au moteur et à l'écran comme
     pour les autres — sauf que pour celui-là « l'ancienne valeur à l'écran »
     recochait une case pendant que la caméra, elle, restait éteinte : case
     cochée, serveur allumé, caméra éteinte, et deux bascules pour en sortir.

     Des deux issues, on ne rallume pas. Rouvrir la caméra (et, au navigateur,
     son invite de permission) parce qu'un **enregistrement** a échoué ferait
     faire à la machine quelque chose que personne n'a demandé, sur le chemin
     le moins sûr de la page. L'écran suit donc le moteur — la caméra est
     éteinte, la case le dit — et la seule chose qui reste divergente, le
     réglage resté « allumé » sur le serveur, est **nommée** : c'est ce que
     l'utilisateur retrouvera au prochain chargement. */
  /* Les phrases d'arrêt **voulues pour une raison nommée** (Slice 03 de la
     roue orbitale, D5). Seule la phrase change : un `disable` reste un
     `disable`. `mouse_takeover` : la souris a repris la main pendant que Bare
     Hands pilotait — le toast générique « Bare Hands arrêté » laisserait
     croire à une panne ou à un geste de l'utilisateur sur l'interrupteur. */
  const DISABLE_NOTICE=Object.freeze({
    mouse_takeover:Object.freeze({title:'Souris reprise — Bare Hands éteint',
      sub:'Pour revenir : Sélection › Bare Hands dans la roue d’outils, ou demandez-le à Maestro.'}),
  });
  /* Posée le temps du seul `controller.disable()` synchrone qui émet
     `disabled` ; jamais lue ailleurs. */
  let disableNotice=null;
  async function setEnabled(enabled,options){
    /* **Éteindre éteint, quel que soit l'état de départ.** La garde qui
       protège « Caméra refusée » d'être écrasée par « Bare Hands arrêté —
       caméra libérée » ne vit pas ici : elle vit dans `controller.disable()`
       (`wasOn=isEngagedState(state)`), qui depuis `ERROR` émet `off` et non
       `disabled` — et `off` n'est pas notifié par `onStatus`. Aucun toast ne
       part donc, et celui de la panne reste à l'écran avec sa cause réelle.

       Conditionner l'appel ici faisait tout autre chose : depuis `ERROR`, le
       contrôleur restait garé en panne après que l'utilisateur ait
       explicitement demandé l'extinction — interrupteur à faux, écran rouge.
       C'est l'état courant qui mentait pour continuer de décrire un événement
       passé. Le toast est le journal de l'événement, l'écran est l'état
       courant : deux métiers. Depuis `OFF` ou `ERROR`, `teardown()` ne rend
       rien puisque rien n'est tenu, et `generation+=1` invalide au passage un
       démarrage encore en vol. */
    /* **Ce qui était vraiment tenu et vient d'être rendu**, lu *avant*
       l'extinction — et gardé séparé, parce que ce n'est pas la même question
       que « faut-il éteindre ». C'est celle qui gouverne la phrase « la caméra
       a bien été libérée, c'est le réglage qui n'a pas été enregistré » plus
       bas : sans objectif ouvert, cette phrase-là n'aurait rien à dire. */
    const released=!enabled&&Core.isEngagedState(controller.state());
    if(!enabled){
      const reason=options&&typeof options==='object'?String(options.reason||''):'';
      disableNotice=DISABLE_NOTICE[reason]||null;
      try{controller.disable()}finally{disableNotice=null}
      if(reason)barehandsLog('info','barehands.disabled_for_reason',{reason,released});
    }
    const saved=await saveSettings({enabled});
    if(saved!==null||!released)return saved;
    view.enabled=false;
    view.error=`${view.error} La caméra a bien été libérée ; c'est le réglage qui n'a pas été enregistré, et Bare Hands sera de nouveau allumé au prochain chargement.`;
    /* Le bandeau ne suffit pas : ce chemin s'atteint aussi le panneau fermé
       (`JarvisBarehands.disable()`, donc la voix de la Slice 12), où le toast
       est le seul canal. Deux faits, deux phrases — celle de `saveSettings`
       dit pourquoi l'écriture a échoué, celle-ci dit où en est la caméra. */
    if(typeof toast==='function')
      toast({title:'Bare Hands se rallumera au prochain chargement',
        sub:'La caméra est bien libérée, mais le réglage n’a pas pu être enregistré.',
        kind:'warn',ms:7000});
    refreshPanel();
    return saved;
  }

  function statusHtml(){
    const s=view.status,cls=s.state==='error'?'bad':'info';
    const error=view.error?`<div class="notice bad">${esc(view.error)}</div>`:'';
    return `${error}${storedHtml()}<div class="notice ${cls}"><strong>${esc(s.title)}</strong><div class="hint">${esc(s.message)}</div></div>`;
  }

  function assetsHtml(){
    const assets=view.assets;
    return assets&&!assets.installed
      ?`<div class="notice bad"><strong>Modèle MediaPipe absent</strong><div class="hint">Fichiers manquants : ${assets.missing.map(esc).join(', ')}. Lancez <code>${esc(assets.install_hint)}</code> puis réessayez.</div></div>`:'';
  }

  /* ------------------------------------------------------------------
     Calibration (Slice 08, décisions 26 à 32), sa propre section.

     **Décision 27 : optionnelle et explicite.** Il y a un bouton, et rien ne
     se mesure avant qu'on l'ait pressé — ni au démarrage, ni en tâche de fond.
     La même porte sert à la voix (canal de commandes, Slice 12).

     Ce que l'écran doit dire, et qui n'existait pas : **ce qui est calibré**.
     « Profil enregistré » sans dire quoi laisse l'utilisateur incapable de
     savoir si sa main gauche est mesurée, si une étape a échoué, ou si ce
     qu'il ressent vient de ses mesures ou des valeurs d'usine. */
  const STAGE_LABEL=Object.freeze({
    neutral:'Repos',c_pose:'Posture de réveil',
    pinch_primary:'Pincement pouce-index',pinch_secondary:'Pincement pouce-majeur',
    aim:'Visée',drag:'Glissement',resize:'Deux mains',
    natural_motion:'Bouger librement',aim_no_click:'Viser sans cliquer',
  });
  const MEASURE_LABEL=Object.freeze({
    pressRatio:'seuil de pincement',releaseRatio:'seuil de relâchement',
    secondaryPressRatio:'seuil de clic droit',secondaryReleaseRatio:'relâchement du clic droit',
    jitterPx:'tremblement au repos',travelSlopNorm:'tolérance clic/glissement',
    reachNorm:'portée dans l’image',quality:'qualité de la mesure',
  });
  /* Les réglages **acceptés** pendant un essai (profil v3, décision 48) : ils
     s'appliquent à toutes les mains, en plus des mesures. Dits par leur nom
     d'essai, le vocabulaire que les reçus et l'agent emploient aussi. */
  function tunedHtml(profile){
    const tuned=BH.PROFILE_TUNING_KEYS.filter(key=>profile.tuning&&profile.tuning[key]!==null);
    return tuned.length
      ?`<div class="hint" style="margin-top:8px">Réglages acceptés pendant un essai, pour toutes les mains : ${esc(tuned.join(', '))}.</div>`:'';
  }
  /* **Ce qui calibre, et ce qui n'est que mesuré** (Slice 10, décision 39 :
     « pas de lecteur, pas de calibration »). Une main listée sous « Calibré »
     n'annonce que les clés qu'un lecteur du moteur applique
     (`PROFILE_CALIBRATING_KEYS`) ; tremblement, portée et qualité sont des
     métriques rangées que rien ne lit — elles se disent à part, comme telles. */
  function handSummary(profile,handedness,keys){
    return (keys||BH.PROFILE_CALIBRATING_KEYS)
      .filter(key=>BH.profileValue(profile,handedness,key,null)!==null)
      .map(key=>MEASURE_LABEL[key]||key);
  }
  /* L'état du profil seul : c'est ce que `refreshPanel` redessine, et la
     section entière n'est écrite qu'au premier dessin. Redessiner la section
     dans son propre conteneur l'imbriquerait dans elle-même à chaque
     rafraîchissement. */
  function profileStateHtml(){
    const profile=view.profile;
    const failed=profile?BH.STAGES.filter(stage=>
      profile.stages[stage].status===BH.STAGE_STATUS.FAILED):[];
    /* Trois états, trois phrases — et jamais la même pour deux causes
       différentes : on ne sait pas encore, on sait qu'il n'y a rien, on sait
       ce qu'il y a. */
    const state=view.profileError
      ?`<div class="notice bad"><strong>Profil illisible</strong><div class="hint">${esc(view.profileError)} Bare Hands utilise ses seuils d’usine en attendant.</div></div>`
      :profile===null
        ?'<div class="hint">Lecture du profil…</div>'
        :!profile.calibrated&&!profile.tuned
          ?'<div class="hint">Aucune mesure enregistrée : Bare Hands utilise ses seuils d’usine, les mêmes pour tout le monde.</div>'
        :!profile.calibrated
          /* Réglages gardés sans calibration mesurée (Slice 06 adaptative) :
             ce n'est pas « calibré », et l'écran ne le dit pas. */
          ?`<div class="hint">Aucune mesure de votre main, mais des réglages gardés pendant une calibration.</div>${tunedHtml(profile)}`
          :`<div class="hint">Calibré${profile.updatedAt?` le ${esc(new Date(profile.updatedAt).toLocaleString('fr-FR'))}`:''}.</div>
             <ul class="hint" style="padding-left:18px;margin:8px 0 0">${
               BH.HANDEDNESSES.map(handedness=>{
                 const measured=handSummary(profile,handedness);
                 const metrics=handSummary(profile,handedness,BH.PROFILE_METRIC_KEYS);
                 return measured.length
                   ?`<li><strong>${esc(HAND_LABEL[handedness])}</strong> : ${esc(measured.join(', '))}${metrics.length
                     ?` <span data-metrics-only="1">(mesuré aussi, sans effet sur le moteur : ${esc(metrics.join(', '))})</span>`:''}</li>`:'';
               }).join('')}</ul>
             ${tunedHtml(profile)}
             ${failed.length?`<div class="hint" style="margin-top:8px">Étapes non mesurées, qui gardent leur valeur d’avant (d’usine si rien n’était enregistré) : ${
               esc(failed.map(stage=>STAGE_LABEL[stage]||stage).join(', '))}.</div>`:''}`;
    return state;
  }
  function calibrationHtml(){
    const disabled=!view.settings.calibrationEnabled;
    return `<section class="bh-section" id="${SECTION.calibration}">
      <h3>Calibration</h3>
      <div class="hint" style="margin-bottom:12px">Une mesure courte qui adapte les seuils de Bare Hands à <strong>votre</strong> main. Elle ne démarre que si vous la lancez, ne conserve <strong>aucune image ni vidéo</strong> — seulement des nombres dérivés — et chaque étape peut être passée : ce qui n’est pas mesuré garde la valeur déjà enregistrée, ou celle d’usine.</div>
      <div id="barehandsProfile">${profileStateHtml()}</div>
      <div class="field inline" style="align-items:center;gap:10px;margin-top:14px">
        <button type="button" class="action small primary" id="barehandsCalibrate" ${disabled||view.busy?'disabled':''}
          ${disabled?`title="${esc('Cochez « Proposer la calibration » ci-dessus pour l’activer.')}"`:''}>Calibrer…</button>
        <button type="button" class="action small" id="barehandsProfileReset" ${view.busy||!(view.profile&&(view.profile.calibrated||view.profile.tuned))?'disabled':''}>Effacer le profil</button>
        <div class="hint">${disabled
          ?'La calibration est désactivée dans les réglages ci-dessus.'
          :'La caméra s’allume au lancement et le parcours prend quelques minutes (chaque exercice se revoit avant de continuer). Vous voyez les mesures avant qu’elles soient enregistrées.'}</div>
      </div>
    </section>`;
  }
  /* **Le test** (Slice 09 adaptative) : une section à part, un bouton à
     contour (la calibration a le bouton plein) et un autre verbe. */
  function benchmarkHtml(){
    const off=!view.enabled;
    return `<section class="bh-section" id="${SECTION.benchmark}">
      <h3>Test</h3>
      <div class="hint" style="margin-bottom:12px">Six petits exercices, environ deux minutes, pour mesurer la qualité d’interaction de Bare Hands avec vos réglages actuels. Le test <strong>ne change aucun réglage</strong> ; refait après une calibration, il montre ce qu’elle a amélioré ou dégradé.</div>
      <div class="field inline" style="align-items:center;gap:10px">
        <button type="button" class="action small" id="barehandsBenchmark" ${off||view.busy?'disabled':''}
          ${off?`title="${esc('Choisissez Bare Hands dans la roue (Sélection) pour lancer le test.')}"`:''}>Tester…</button>
        <div class="hint">${off?'Bare Hands est éteint : le test a besoin de la caméra.'
          :'Les résultats (des nombres, jamais d’image) sont gardés pour comparer avant et après.'}</div>
      </div>
    </section>`;
  }
  const HAND_LABEL=Object.freeze({left:'Main gauche',right:'Main droite',unknown:'Main non étiquetée'});

  /* **Ce que `tutorialState()` peut encore dire honnêtement** (Slice 07B).

     Le parcours est retiré. Cet accesseur est **gardé** — c'est un membre
     d'une surface gelée, et le retirer serait une rupture de contrat pour un
     appelant qui, au lieu d'apprendre quelque chose, se prendrait un
     `undefined is not a function`. Mais sa **forme** change, et c'est
     délibéré : `steps:0`, `observed:0` et surtout `installed:false`
     décriraient un module simplement *absent* — un défaut plausible — là où
     la vérité est qu'il a été *retiré*. La règle de cette tâche est « un refus
     codé plutôt qu'un défaut plausible » ; appliquée à un accesseur public,
     elle donne `retired:true` et `replacedBy:'calibration'`, que personne ne
     peut confondre avec une panne d'insertion.

     **Aucun code de production ne le lit**, ce qui rend le changement de forme
     sans coût. Le commentaire qu'il remplace affirmait que « le canal de
     commandes vocal utilise » cet accesseur : c'était faux, le canal ne lit
     que `lifecycle()` et les méthodes de sa table (`ENTRY_POINTS`). Erreur
     héritée de la Slice 09, corrigée ici.

     `seen` survit parce que c'est le seul fait resté vrai : cet utilisateur a
     traversé l'ancien tutoriel jusqu'à son récapitulatif, avant son retrait.
     Rien ne l'écrit plus ; voir `docs/legacy/barehands-tutorial-retirement.md`
     pour la condition de suppression du champ persisté. */
  function tutorialState(){
    return {retired:true,replacedBy:'calibration',running:false,
      seen:!!view.settings.tutorialSeen};
  }

  const seconds=ms=>`${Math.round(Number(ms)/1000)} s`;
  /* La portée réelle de l'assistance, en pixels, à côté du facteur : « 0,5 »
     ne dit rien, « 24 px » dit ce que la main gagne. Le facteur 2 est celui du
     moteur (Slice 05), pas un nombre inventé ici. */
  const assistPx=value=>`${Math.round(Core.DEFAULTS.targetAssistPx*2*Number(value))} px`;
  /* La tolérance de glissement **effective** qu'aurait ce réglage : la même
     composition que le moteur (profil, `tuning`, essai en cours), jamais un
     défaut divisé à la main. */
  const slopPx=value=>{
    const composed=composeFor({...view.settings,sensitivity:Number(value)},trials?trials.delta():{});
    return `${Math.round(composed.engine.dragSlopPx)} px`;
  };
  const decimal=value=>String(Number(value).toFixed(2)).replace('.',',');
  /* Ce que dit le chiffre à côté d'un curseur. Une seule table : le dessin
     initial et la mise à jour pendant qu'on tire la lisent toutes les deux,
     sans quoi la valeur affichée au chargement et celle affichée en tirant
     auraient deux formulations. */
  const RANGE_TEXT=Object.freeze({
    assistance:v=>`× ${decimal(v)} · ${assistPx(v)}`,
    sensitivity:v=>`× ${decimal(v)} · glissement à ${slopPx(v)}`,
    sleepTimeoutMs:v=>seconds(v),
  });
  function paintRangeValue(key,value){
    const el=document.querySelector(`[data-barehands-value="${key}"]`);
    if(el&&RANGE_TEXT[key])el.textContent=RANGE_TEXT[key](value);
  }

  function rangeHtml(key,label,hint){
    const bound=BH.SETTINGS_BOUNDS[key];
    return `<div class="field" style="margin-bottom:14px">
      <label for="bh_${esc(key)}">${esc(label)} · <strong data-barehands-value="${esc(key)}">${esc(RANGE_TEXT[key](view.settings[key]))}</strong></label>
      <input type="range" id="bh_${esc(key)}" data-barehands-range="${esc(key)}"
        min="${bound.min}" max="${bound.max}" step="${bound.step}" value="${Number(view.settings[key])}"
        ${view.busy?'disabled':''} style="width:100%;max-width:320px">
      <div class="hint">${esc(hint)}</div></div>`;
  }

  function checkHtml(key,label,hint){
    return `<div class="field inline"><input type="checkbox" id="bh_${esc(key)}" data-barehands-check="${esc(key)}"
        ${view.settings[key]?'checked':''} ${view.busy?'disabled':''}>
      <div><label for="bh_${esc(key)}">${esc(label)}</label>
      <div class="hint">${esc(hint)}</div></div></div>`;
  }

  /* **Deux limites connues, replacées** (Slice 08).

     La Slice 04 a supprimé le bloc « Gestes » et deux de ses phrases étaient
     devenues fausses — elles sont mortes à juste titre. Quatre phrases
     **vraies** sont parties avec. Deux décrivaient ce que l'utilisateur a sous
     les yeux et sont revenues dans la carte d'aide (`helpModel().reading`) ;
     les deux autres, celles-ci, ne décrivent rien : elles disent ce qui **ne
     marchera pas**, et l'utilisateur les rencontrera en croyant à une panne.

     Elles sont ici, et pas dans la carte d'aide, pour la raison qui fonde la
     décision 14 : cet onglet est de la **configuration**, et une limite
     assumée est de la documentation, pas une action de session. Les mettre
     dans l'aide rouvrirait le mur de texte que la Slice 04 a eu raison de
     fermer ; les taire laisserait un clic sans effet passer pour un bug.

     **Ce ne sont pas des réglages** — rien ici ne se coche ni ne s'enregistre —
     donc le bloc ferme la section plutôt que de s'intercaler entre deux
     contrôles, et il n'entre pas dans le compte des « six réglages ci-dessus »
     que le bouton de réinitialisation annonce.

     Les deux faits sont structurels, pas des défauts à corriger un jour : le
     navigateur réserve l'ouverture d'un `<select>` à un événement de confiance,
     et `document.querySelectorAll` ne traverse pas la frontière d'une iframe
     — le visage ai-visualizer en est une (`control_center.html:730`). Si l'un
     des deux cessait d'être vrai, c'est cette phrase-là qu'il faudrait
     retirer. */
  function limitsHtml(){
    return `<div class="field" style="margin-top:18px">
      <label>Deux limites connues</label>
      <div class="hint">Une <strong>liste déroulante</strong> ne s’ouvre pas au pincement : le navigateur réserve son ouverture à un vrai clic de souris, et Bare Hands en produit un synthétique. Le <strong>visage ai-visualizer</strong> est une iframe : elle ne reçoit pas les clics de Bare Hands. Dans les deux cas rien n’est cassé — utilisez la souris pour ces deux éléments.</div>
    </div>`;
  }

  function settingsHtml(){
    return `<section class="bh-section" id="${SECTION.settings}">
      <h3>Réglages</h3>
      <div class="hint" style="margin-bottom:14px">Comment Bare Hands se comporte. Enregistrés immédiatement et appliqués à chaud, sans recharger la page.</div>
      ${checkHtml('targetPreview','Aperçu de la cible',
        'Le cadre de l’objet visé et la zone retenue s’affichent dès qu’un pincement s’amorce. Éteint, la cible continue d’être résolue — seul le dessin disparaît, l’action reste la même.')}
      ${rangeHtml('assistance','Assistance de visée',
        'Portée au-delà du cadre où une petite erreur de visée compte quand même. À 0 il faut viser dans l’objet ; le défaut rend exactement la portée d’usine.')}
      ${rangeHtml('sensitivity','Sensibilité du geste',
        'Combien la main doit parcourir avant qu’un contact devienne un glissement plutôt qu’un clic. Plus sensible, moins de mouvement toléré dans un clic. Le défaut (1) laisse les tolérances telles quelles : d’usine, ou mesurées par la calibration.')}
      ${rangeHtml('sleepTimeoutMs','Retour en veille',
        'Sans main sûre pendant ce temps, l’interaction retourne en veille. La caméra reste ouverte pour le guetteur de réveil ; seul « Éteint » la libère.')}
      ${checkHtml('calibrationEnabled','Proposer la calibration',
        'Garde la calibration optionnelle et explicite : Bare Hands ne mesurera jamais votre main sans que vous l’ayez lancée.')}
      <div class="field inline" style="align-items:center;gap:10px;margin-top:14px">
        <button type="button" class="action small" id="barehandsReset" ${view.busy?'disabled':''}>Réinitialiser les réglages</button>
        <div class="hint">Rend leur valeur d’usine aux cinq réglages ci-dessus, à la lecture de diagnostic à l’écran (Avancé & diagnostic › Bare Hands · essais) et à l’outil. Le cycle de vie n’y touche pas : réinitialiser n’éteint pas la caméra, et le choix Souris / Bare Hands de la roue (Sélection) reste dans l’état où il est. Le profil de calibration a son propre bouton ci-dessous : ce sont deux choses distinctes.</div>
      </div>
      ${limitsHtml()}
    </section>
    ${calibrationHtml()}`;
  }
  /* Outils d'opérateur (Avancé › Labs) : la lecture de diagnostic à l'écran, le test et l'enregistrement. */
  function labHtml(){
    return `<section class="bh-section" id="barehandsLabSettings">
      <h3>Lecture de diagnostic</h3>
      ${checkHtml('diagnostics','Lecture de diagnostic à l’écran',
        'Qualité, vitesse et immobilité de chaque main suivie, en bas à droite pendant l’interaction. Rien n’est enregistré : c’est une lecture, pas un enregistreur.')}
    </section>
    ${benchmarkHtml()}
    ${recordHtml()}`;
  }
  /* État des fichiers du modèle, dit dans les trois cas (Avancé › Diagnostics) : pas encore relu, présent, absent. */
  function assetsStateHtml(){
    if(!view.assets)return '<div class="hint">Fichiers du modèle MediaPipe pas encore relus.</div>';
    return view.assets.installed?'<div class="notice ok"><strong>Modèle MediaPipe présent</strong><div class="hint">Les fichiers du suivi des mains sont installés dans ce Control Center.</div></div>':assetsHtml();
  }
  function diagnosticHtml(){
    return `<div id="barehandsAssets">${assetsStateHtml()}</div>
      <div class="hint" style="margin-top:14px">Dernière commande vocale reçue par cette page :</div>
      <div id="barehandsVoice">${voiceHtml()}</div>`;
  }

  /* **Décision 14 : cet onglet est de la configuration, pas un tableau de
     bord d'interaction.** Trois blocs en sont sortis à la Slice 02 et ne
     doivent pas y revenir :

     - l'interrupteur maître et le bandeau de cycle de vie — le bouton de cycle de vie
       Bare Hands est le seul endroit où l'on allume, endort et active
       (décision 1) ; deux commandes pour un même état se contredisent le jour
       où l'une des deux ne se rafraîchit pas ;
     - les **outils** — la Slice 03 les rend en palette de gauche, atteignable
       en pleine session, ce qu'un modal de réglages n'est pas ;
     - le **tutoriel** — décision 10, l'entrée séparée disparaît ; la
       calibration enseigne (décision 17). La Slice 02 avait retiré la
       *section* de lancement ; la Slice 07B retire la dernière chose qui en
       restait à l'écran, la case « Tutoriel déjà vu » — une case qui cochait
       l'achèvement d'un parcours qui n'existe plus n'est pas un réglage, c'est
       une question sans objet posée à l'utilisateur.

     **Rien n'est sorti du stockage pour autant** : `enabled`, `tool` et
     `tutorial_seen` restent écrits, relus et normalisés (`SCHEMA_VERSION = 2`
     de `barehands_test_mode.py`), et les portes publiques
     `enable`/`disable`/`activate`/`sleep`, `tool()`, `tutorial()` et
     `tutorialState()` restent posées. C'est la **propriété de l'écran** qui a
     changé de main, pas celle de la donnée : `tutorial_seen` est désormais un
     champ de compatibilité que plus personne n'écrit et que la normalisation
     tolère, pour ne pas imposer une migration de schéma à trois fichiers pour
     un seul booléen (`docs/legacy/barehands-tutorial-retirement.md`). */
  function panelHtml(){
    return `<section>
      <h3>Bare Hands</h3>
      <div class="hint" style="margin-bottom:14px">Piloter l'interface à mains nues. La webcam suit vos mains <strong>localement</strong> (MediaPipe, aucun envoi vers un service cloud). Les réglages ci-dessous sont enregistrés immédiatement et restent actifs au prochain chargement de la page. <strong>Allumer, endormir ou activer Bare Hands</strong> se fait dans la roue, catégorie Sélection (Souris / Bare Hands, puis Bare Hands › Veille) : c'est le seul endroit où le cycle de vie se choisit.</div>
      <div id="barehandsStatus">${statusHtml()}</div>
    </section>
    ${settingsHtml()}`;
  }

  /* Tous les contrôles de l'onglet, armés une fois à l'ouverture. La section
     de réglages n'est **jamais** redessinée ensuite : ses valeurs sont remises
     à jour en place. Redessiner arracherait le focus et le curseur qu'on est
     en train de tirer, exactement au moment où l'on s'en sert. */
  function bindPanel(){
    for(const box of document.querySelectorAll('[data-barehands-check]'))
      box.addEventListener('change',()=>saveSettings({[box.getAttribute('data-barehands-check')]:box.checked}));
    for(const range of document.querySelectorAll('[data-barehands-range]')){
      const key=range.getAttribute('data-barehands-range');
      /* `input` ne fait que dire le chiffre pendant qu'on tire ; `change`
         enregistre. Écrire à chaque pixel enverrait une requête par image, et
         le serveur répondrait des valeurs déjà périmées. */
      range.addEventListener('input',()=>paintRangeValue(key,Number(range.value)));
      range.addEventListener('change',()=>saveSettings({[key]:Number(range.value)}));
    }
    const reset=document.getElementById('barehandsReset');
    if(reset)reset.addEventListener('click',resetSettings);
    /* Décision 27 : la calibration a une **porte**, et c'est la même que celle
       de la voix. Un bouton qui appellerait autre chose que `startCalibration`
       serait une seconde implantation du parcours. */
    const calibrate=document.getElementById('barehandsCalibrate');
    if(calibrate)calibrate.addEventListener('click',()=>{startCalibration()});
    /* Le test a sa porte, la même que le menu rapide (Slice 09 adaptative). */
    const tester=document.getElementById('barehandsBenchmark');
    if(tester)tester.addEventListener('click',()=>{startBenchmark()});
    const wipe=document.getElementById('barehandsProfileReset');
    if(wipe)wipe.addEventListener('click',resetProfile);
    /* Slice 10 : une seule porte pour l'enregistrement, comme pour la
       calibration. Un bouton qui appellerait le module directement serait une
       seconde implantation — et celle-ci sauterait le refus « Bare Hands est
       éteint » et l'ouverture de la couture de mesures. */
    const tape=document.getElementById('barehandsRecordStart');
    if(tape)tape.addEventListener('click',()=>{startRecording()});
    const untape=document.getElementById('barehandsRecordStop');
    if(untape)untape.addEventListener('click',()=>{stopRecording()});
  }

  function refreshSettings(){
    for(const box of document.querySelectorAll('[data-barehands-check]')){
      const key=box.getAttribute('data-barehands-check');
      box.checked=!!view.settings[key];box.disabled=view.busy;
    }
    for(const range of document.querySelectorAll('[data-barehands-range]')){
      const key=range.getAttribute('data-barehands-range');
      // Le curseur qu'on tire garde sa position : c'est la main qui commande.
      if(document.activeElement!==range)range.value=String(view.settings[key]);
      range.disabled=view.busy;
      paintRangeValue(key,Number(range.value));
    }
    const reset=document.getElementById('barehandsReset');
    if(reset)reset.disabled=view.busy;
  }

  /* Réinitialiser, c'est rendre leur valeur d'usine aux réglages — **pas**
     éteindre la caméra. `enabled` est reporté tel quel : un bouton qui coupe
     la webcam sans l'annoncer n'est pas une réinitialisation, c'est une
     extinction déguisée. Le profil de calibration n'existe pas encore : il n'y
     a rien d'autre à effacer, et l'écran le dit plutôt que de le laisser
     croire. */
  async function resetSettings(){
    const ok=typeof confirmDialog!=='function'||await confirmDialog({
      title:'Réinitialiser les réglages Bare Hands ?',
      lines:['Les réglages et l’outil reprennent leur valeur d’usine.',
        'Le cycle de vie ne bouge pas : la caméra reste dans l’état où elle est, et le choix de la roue (Sélection) aussi.'],
      confirmLabel:'Réinitialiser'});
    if(!ok)return;
    const saved=await saveSettings({...BH.SETTINGS_DEFAULTS,enabled:view.settings.enabled});
    if(saved&&typeof toast==='function')
      toast({title:'Réglages Bare Hands réinitialisés',sub:'Valeurs d’usine restaurées.',kind:'ok',ms:3500});
  }

  function refreshPanel(){
    /* **La couture d'abord, avant le garde-fou.** Tout ce qui change le cycle
       de vie finit ici — `onStatus`, `setAwake`, `setEnabled`, `saveSettings`,
       `applyServerState`, l'horloge de démarrage —, mais la ligne suivante ne
       parle que du panneau : publier après elle n'aurait atteint personne tant
       que les entrées Bare Hands des Réglages sont fermées, c'est-à-dire presque toujours.
       Un instantané inchangé ne repart pas (`publishLifecycle` déduplique),
       donc les chemins qui repeignent sans changer d'état — un curseur qu'on
       tire — ne réveillent aucun abonné. */
    publishLifecycle();
    /* **Et l'outil, pour exactement la même raison.** Il change par
       `saveSettings` (l'écran, la palette, la console) et par
       `applyServerState` (le chargement, la réponse du serveur) ; les deux
       finissent ici, et ici seulement. Publier après le garde-fou n'aurait
       atteint la palette de gauche que lorsque les entrées Bare Hands des Réglages sont
       ouvertes, c'est-à-dire précisément jamais — et la palette existe pour
       qu'on n'ait plus à l'ouvrir (décision 11). Déduplication identique :
       un rafraîchissement qui ne touche pas à l'outil ne réveille personne. */
    publishTools();
    if(!settingsShown())return;
    const status=document.getElementById('barehandsStatus');
    if(status)status.innerHTML=statusHtml();
    const assets=document.getElementById('barehandsAssets');
    if(assets)assets.innerHTML=assetsStateHtml();
    const profile=document.getElementById('barehandsProfile');
    if(profile)profile.innerHTML=profileStateHtml();
    const calibrate=document.getElementById('barehandsCalibrate');
    if(calibrate)calibrate.disabled=!view.settings.calibrationEnabled||view.busy;
    const tester=document.getElementById('barehandsBenchmark');
    if(tester)tester.disabled=!view.enabled||view.busy;
    const wipe=document.getElementById('barehandsProfileReset');
    if(wipe)wipe.disabled=view.busy||!(view.profile&&(view.profile.calibrated||view.profile.tuned));
    const voice=document.getElementById('barehandsVoice');
    if(voice)voice.innerHTML=voiceHtml();
    const taping=document.getElementById('barehandsRecordState');
    if(taping)taping.innerHTML=recordStateHtml();
    const tape=document.getElementById('barehandsRecordStart');
    const untape=document.getElementById('barehandsRecordStop');
    if(tape||untape){
      const state=recordState();
      if(tape)tape.disabled=view.busy||state.recording||!state.installed;
      if(untape)untape.disabled=!state.recording;
    }
    refreshSettings();
  }

  /* ------------------------------------------------------------------
     Les portes d'entrée de l'onglet, ouvertes de l'**extérieur** (Slice 02).

     Le menu contextuel du bouton de cycle de vie Bare Hands n'a pas le droit de
     rejouer ce que fait `renderTab` : ce serait une seconde implantation de
     « montrer les réglages Bare Hands », et le jour où l'onglet apprend
     quelque chose (une relecture d'assets, une révision de rendu) l'une des
     deux l'apprendrait seule. Il appelle donc ceci, qui est aussi ce que la
     console atteint.

     Chaque issue est **nommée** : la page qui n'a pas de modal de réglages
     (un test node, un Control Center partiellement servi) ne doit pas rendre
     un succès silencieux, sans quoi « le menu n'a rien fait » et « le menu a
     ouvert quelque chose d'invisible » s'écrivent pareil. */
  const SETTINGS_REVEAL_TRIES=20,SETTINGS_REVEAL_MS=50;
  /* Amener une section sous les yeux, une fois l'onglet peint. Le rendu est
     asynchrone (`renderTab` est une promesse que `selectTab` n'attend pas), et
     l'élément n'existe donc pas forcément à l'instant du clic. **Borné** :
     vingt essais d'un vingtième de seconde, puis un refus nommé — une attente
     qui pourrait durer pour toujours est précisément ce que la règle zéro
     interdit, y compris quand elle est invisible. */
  function revealSection(id,tries){
    const left=tries===undefined?SETTINGS_REVEAL_TRIES:tries;
    const target=typeof document!=='undefined'?document.getElementById(id):null;
    if(target){
      if(typeof target.scrollIntoView==='function')
        try{target.scrollIntoView({block:'start',behavior:'smooth'})}
        catch(_error){/* un double de test n'a pas de mise en page */}
      return true;
    }
    if(left<=0){
      console.warn('[barehands] section de réglages introuvable',id);
      return false;
    }
    setTimeout(()=>revealSection(id,left-1),SETTINGS_REVEAL_MS);
    return false;
  }

  /* **La porte unique** vers la surface de configuration Bare Hands.
     `section` est une clé de `SECTION` (ou rien pour le haut de l'onglet). */
  async function showSettingsTab(section){
    const id=section===undefined||section===null?null:String(section);
    if(id!==null&&!Object.values(SECTION).includes(id))
      return {ok:false,code:'barehands_settings_section_unknown',
        reason:`Section de réglages inconnue : ${id}`};
    if(typeof SET==='undefined'||typeof openSettingsTab!=='function'){
      const message='Le modal de réglages n’est pas disponible dans cette page.';
      console.warn('[barehands] réglages inatteignables (modal absent)');
      if(typeof toast==='function')
        toast({title:'Réglages Bare Hands inatteignables',sub:message,kind:'bad',ms:7000});
      return {ok:false,code:'barehands_settings_unavailable',reason:message};
    }
    /* Sans clé : les préférences ordinaires. Une entrée déjà ouverte n'est pas redessinée : on révèle seulement. */
    const entry=id===null?SETTINGS_ENTRY.ordinary:SECTION_ENTRY[id];
    try{if(!(SET.open&&SET.section===entry))await openSettingsTab(entry)}
    catch(error){
      const message=`Réglages Bare Hands non ouverts : ${error&&error.message||error}`;
      console.warn('[barehands] ouverture des réglages',error);
      if(typeof toast==='function')
        toast({title:'Réglages Bare Hands non ouverts',sub:message,kind:'bad',ms:7000});
      return {ok:false,code:'barehands_settings_refused',reason:message};
    }
    if(id!==null)revealSection(id);
    console.info('[barehands] réglages ouverts',id||entry);
    return {ok:true,entry,section:id};
  }

  /* **Les cartes rapides du HUD**, lues au moment du clic et jamais au
     chargement.

     La carte d'aide et la carte de diagnostic vivent dans
     `control_center_barehands_hud.js`, qui est servi **après** ce module :
     elles ne peuvent donc pas être injectées dans la surface gelée, qui se
     ferme ici. Ce module lit le global au moment où l'utilisateur agit, ce qui
     est toujours après le chargement complet de la page. C'est exactement le
     motif par lequel le contrôle du HUD reçoit `showMenu` de la page, pris
     dans l'autre sens. */
  const hudCards=()=>{
    const scope=typeof window!=='undefined'?window:globalThis;
    return scope.JarvisBarehandsHudCards||null;
  };

  /* **L'aide** (décision 8, entrée « Aide / Gestes » ; décision 15).

     Le bloc de gestes des entrées Bare Hands des Réglages a été **supprimé** par cette
     Slice : il était dense, il n'avait aucun schéma, et deux de ses phrases
     étaient devenues fausses — il rangeait le pincement pouce-majeur parmi les
     « reconnus, pas encore agissants » alors qu'il ouvre un vrai menu
     contextuel, et il annonçait « pas de glisser-déposer ni de défilement »
     alors que les deux sont implantés. Une aide fausse est pire qu'une aide
     absente : elle se lit comme un contrat.

     Il n'y a donc **pas de repli** ici. La carte absente — un module de page
     manquant — se refuse sous un nom cherchable plutôt que de renvoyer vers un
     écran qui n'existe plus. */
  function showHelp(){
    const cards=hudCards();
    if(!cards||typeof cards.openHelp!=='function'){
      const message='La carte d’aide n’est pas disponible dans cette page '
        +'(control_center_barehands_hud.js absent ou non installé).';
      console.warn('[barehands] aide inatteignable (carte absente)');
      if(typeof toast==='function')
        toast({title:'Aide Bare Hands inatteignable',sub:message,kind:'bad',ms:7000});
      return {ok:false,code:'barehands_help_unavailable',reason:message};
    }
    cards.openHelp();
    console.info('[barehands] aide ouverte');
    return {ok:true,card:'help'};
  }

  /* **Le diagnostic, atteignable d'ailleurs que du fond de l'onglet**
     (décision 16).

     La Slice 02 ouvrait la surface de l'onglet et refusait délibérément de
     démarrer une capture depuis un menu qui se referme : rien à l'écran ne
     l'aurait datée ni arrêtée — ce que la règle zéro interdit — et la promesse
     de confidentialité n'aurait plus eu d'endroit où être lue.

     **Ce raisonnement tient, et la carte le satisfait au lieu de le
     contourner.** Elle reste ouverte pendant la capture et porte les quatre
     exigences : un témoin qui bat et une barre qui balaie (ça tourne), un
     titre (quoi), le temps écoulé **et** le temps restant, rafraîchis chaque
     seconde (depuis combien de temps), un bouton Arrêter, Échap, et l'échéance
     qui arrête toute seule (comment en sortir). La phrase de confidentialité y
     est, mot pour mot celle de l'onglet.

     `startRecording` / `stopRecording` / `recordState` ne bougent pas d'une
     ligne, et rien de ce qui est retenu ni de ce qui est conservé ne change :
     ce sont les mêmes portes que les deux boutons de l'onglet, qui restent en
     place. La découvrabilité change, la sémantique et la rétention pas. */
  function showDiagnostics(){
    const cards=hudCards();
    if(cards&&typeof cards.openDiagnostics==='function'){
      cards.openDiagnostics();
      console.info('[barehands] diagnostic ouvert (carte)');
      return {ok:true,card:'diagnostics'};
    }
    /* **Le repli est réel, pas plausible.** Contrairement à l'aide, la surface
       d'enregistrement des entrées Bare Hands des Réglages n'a pas été supprimée : elle
       porte toujours ses deux boutons, ses compteurs et sa phrase de
       confidentialité. Sans la carte, y renvoyer est donc la même
       fonctionnalité par l'autre porte, et non un succès inventé. Le détour
       est journalisé, sans quoi « la carte a servi » et « la carte manquait »
       s'écriraient pareil. */
    console.warn('[barehands] carte de diagnostic absente, repli sur les Réglages (Avancé › Labs)');
    return showSettingsTab(SECTION.record);
  }

  /* Hôtes montés par le shell des Réglages. `refreshPanel` ne dessine que s'il y en a un : une réponse tardive
     (relecture des assets) après le départ de la section ne touche plus rien. */
  const settingsHosts=new Set();
  let diagnosticHost=null;
  function settingsShown(){return typeof SET!=='undefined'&&!!SET.open&&settingsHosts.size>0}
  function mountSettings(host,html,bind){
    settingsHosts.add(host);
    host.innerHTML=html;
    if(bind)bindPanel();
    // Relire la présence des assets sans redessiner la section.
    api(API).then(state=>{applyAssets(state);refreshPanel()})
      .catch(error=>console.warn('[barehands] assets non relus',String(error&&error.message||error)));
  }
  /* La place de Bare Hands dans cette page (`Core.pageOffer`, Slice 04b), lue **une fois** sur le marquage du
     serveur : elle ne change qu'avec le mode du processus ou l'installation des modèles, donc au chargement suivant. */
  const OFFER=Core.pageOffer((root=>root&&typeof root.getAttribute==='function'
    ?root.getAttribute('data-barehands-surface'):null)(document.documentElement));
  /* Le serveur trace déjà sa décision (`barehands.page_surface`, trace.jsonl) ; la page ne la redit que lorsqu'elle
     change quelque chose (édition produit ou indisponible). Une page sans marquage (mode local, bancs Node dont la
     sortie standard est le canal du résultat) reste muette, comme avant la Slice 04b. */
  if(OFFER.surface!==Core.PAGE_SURFACE.DEVELOPER)
    console.info('[barehands] barehands.page_surface '+JSON.stringify({surface:OFFER.surface,code:OFFER.code}));
  /* Sections du registre des Réglages (Slice 06) à la place de l'ancien injecteur d'onglet : aucun contrôle ici
     n'allume ni n'éteint Bare Hands (le cycle de vie reste dans la roue). */
  function installSettingsSections(){
    if(typeof registerSettingsSection!=='function'){
      console.error('[barehands] barehands.settings_shell_missing');return}
    /* La section ordinaire est une surface `developer` (Slice 08 presentation-edition : hors de la navigation d'une
       édition produit), **sauf** quand la page fait de Bare Hands un geste du produit (`OFFER.surface` `product` :
       mode assistant, modèles installés, Slice 04b). Les essais et le diagnostic restent dans Avancé & Diagnostics,
       catégorie `developer` (inventaire : docs/control-center-shell.md › Product edition UI). */
    registerSettingsSection({id:SETTINGS_ENTRY.ordinary,category:'interface_interactions',order:30,save:'self',
      surface:OFFER.surface===Core.PAGE_SURFACE.PRODUCT?'product':'developer',
      label:'Bare Hands',description:'Aperçu de cible, assistance de visée, sensibilité, mise en veille et calibration.',
      mount(host){mountSettings(host,panelHtml(),true)},
      destroy(host){settingsHosts.delete(host)}});
    registerSettingsSection({id:SETTINGS_ENTRY.lab,category:'advanced_diagnostics',group:'labs',order:60,save:'self',
      advanced:true,label:'Bare Hands · essais',
      description:'Lecture de diagnostic à l’écran, test d’interaction et enregistrement de séance.',
      mount(host){mountSettings(host,labHtml(),true)},
      destroy(host){settingsHosts.delete(host)}});
    if(typeof registerSettingsDiagnostic==='function')
      registerSettingsDiagnostic({id:SETTINGS_ENTRY.diagnostic,label:'Bare Hands',order:40,
        mount(host){diagnosticHost=host;mountSettings(host,diagnosticHtml(),false)},
        destroy(){if(diagnosticHost){settingsHosts.delete(diagnosticHost);diagnosticHost=null}}});
  }

  window.JarvisBarehands=Object.freeze({
    version:2,core:Core,contracts:BH,
    /* La place de Bare Hands dans cette page (`Core.pageOffer`, Slice 04b) : `{surface, code, note, reason}`. La roue
       et le contrôle du haut la lisent pour refuser d'avance, en le disant, un cycle de vie sans modèles. */
    offer:()=>OFFER,
    state:()=>({enabled:view.enabled,status:view.status,assets:view.assets,
      controller:controller.state(),lifecycle:lifecycle()}),
    /* **Ce que le moteur applique**, par opposition à `settings()`, qui dit ce
       que le fichier contient. Les deux doivent coïncider, et jusqu'ici rien
       ne permettait de le vérifier : cinq câblages de `applyToEngine`
       pouvaient disparaître sans qu'aucune lecture ne change, parce que la
       seule façon de relire le moteur était de le reconfigurer. Un réglage
       qu'on ne peut pas relire là où il agit est un réglage qu'on ne peut pas
       dire branché. */
    engine:()=>controller.options(),
    /* `disable({reason})` : le motif ne change que la **phrase** du toast
       d'arrêt (reprise souris de la roue, Slice 03 orbitale) ; l'extinction
       est la même. */
    enable:()=>setEnabled(true),disable:options=>setEnabled(false,options),
    /* **L'interrupteur maître relu du serveur**, sur le battement que la page
       fait déjà tourner (`refreshStatus` → `/api/status` → `barehands`). Même
       forme et même contrat que `JarvisScene.gate` et que
       `JarvisBarehandsCommandChannel.gate` : on donne le bloc du statut, la
       page se met d'accord avec lui — état, moteur, écran — et ne réécrit
       jamais le serveur en retour. Rend l'interrupteur quand il a changé,
       `null` quand il n'y avait rien à faire (même valeur, écriture en vol,
       statut sans bloc Bare Hands). */
    gate,
    /* Réveil et veille sans passer par l'écran : point d'entrée du bouton, et
       plus tard du canal de commandes de la voix (Slice 12). */
    activate:()=>setAwake(true),sleep:()=>setAwake(false),
    lifecycle,
    /* Traits du dernier instant, par main : identité de piste stable, position
       brute **et** filtrée, vitesse, immobilité et qualité (architecture §3,
       §12). C'est ce que la calibration de la Slice 08 mesurera et ce qu'un
       réglage de filtre se relit pour savoir ce qu'il a changé — un filtre
       dont on ne voit que la sortie ne se règle pas. Vide hors interaction. */
    diagnostics:()=>controller.features().map(BH.adapters.motionFromCoreToken),
    /* Gestes et pincements du dernier instant (Slice 04), **publiés à travers
       le contrat** : `createGestureEvent` et `createPinchEvent` sont ce qui
       traverse les Slices, le bloc pur n'ayant que sa forme de travail (il est
       chargé seul par les tests node et ne peut pas lire le contrat). Les faire
       passer ici, c'est refuser une forme fausse au bord du moteur plutôt que
       trois Slices plus loin — et un test vérifie que **tout** ce que le moteur
       émet est accepté tel quel par ces deux fabriques.
       `slot` vient de l'allocateur de la page : le bloc pur ne connaît pas les
       fentes de pointeur, et une fente inventée volerait un `pointerId`. */
    gestures:()=>{
      const out=controller.semantics();
      return Object.freeze({
        events:out.gestures.events.map(BH.createGestureEvent),
        suppressed:out.gestures.suppressed.map(event=>Object.freeze({
          ...BH.createGestureEvent(event),reason:event.reason})),
        postures:out.gestures.postures,
      });
    },
    pinch:()=>{
      const out=controller.semantics();
      return Object.freeze({
        events:out.pinch.events.map(event=>
          BH.createPinchEvent({...event,slot:interactionView.slotOf(event.handTrackId)})),
        contacts:out.pinch.contacts,
      });
    },
    /* Slice 05. Ce que la Slice 06 lira pour ouvrir une capture : une cible
       par main et par canal, publiée **à travers le contrat** comme les gestes
       et les contacts, plus ce que le contrat ne porte pas (`handTrackId`,
       `channel`, `locked`, `feedback`). Vide hors intention — décision 3, et
       c'est aussi la preuve qu'on peut lire sans caméra. */
    targets:()=>Object.freeze(interactionView.targets().map(target=>Object.freeze({
      ...BH.createTargetCandidate(target),
      handTrackId:target.handTrackId,channel:target.channel,
      locked:target.locked,feedback:target.feedback}))),
    /* Slice 06. Ce que les mains **tiennent** et ce qu'elles produisent, du
       dernier instant : les captures par main, et les interactions publiées à
       travers `createInteractionEvent` (donc avec leur `pointerId` de main).
       Vide hors interaction, comme tout ce qui décrit un instant. */
    captures:()=>Object.freeze([...interactionView.captures()]),
    interactions:()=>Object.freeze(interactionView.interactions().map(event=>event)),
    /* **Décision 24 et contrat § 9, branchés (Slice 07).** Ces deux-là sont
       la porte *sans persistance* : elles changent le moteur pour l'instant et
       ne touchent pas au fichier de réglages. Ce que l'écran manipule, et ce
       que la Slice 12 appellera, c'est `settings(patch)` — qui applique **et**
       enregistre, donc qui survit au rechargement. Les deux existent parce
       qu'un essai depuis la console n'a pas à devenir une préférence. */
    /* Par la **couche de session** du chemin unique (reprise QA de la
       Slice 04 adaptative) : elles changeaient le moteur à côté de
       `composeEffective`, et la composition suivante les défaisait sans un
       mot. Même bornage qu'avant : l'assistance se borne à 0..1, une valeur
       illisible ne change rien. */
    targetPreview:value=>{
      if(value===undefined)return interactionView.targetsShown();
      path.setSession({targetPreview:value!==false});
      return interactionView.targetsShown();
    },
    targetAssistance:value=>{
      const n=Number(value);
      if(Number.isFinite(n))path.setSession({assistance:Math.max(0,Math.min(1,n))});
      return interactionView.targetOptions().assistance;
    },
    /* Slice 07. Les réglages tels qu'ils s'appliquent ; avec un objet, ils
       s'écrivent (normalisés, appliqués à chaud, enregistrés). Rend `null`
       quand rien n'a été enregistré — un appelant qui ne peut pas distinguer
       un refus d'un succès en fabriquerait un. */
    settings:patch=>patch===undefined?view.settings:saveSettings(patch),
    /* L'outil actif (décision 25), sans passer par l'écran : le point d'entrée
       du canal de commandes de la voix (Slice 12), « prends le surligneur ».
       Un outil **inconnu** est refusé par `saveSettings` (contrat § 8), un
       outil déclaré mais **sans moteur** l'est par le serveur : dans les deux
       cas un refus nommé, jamais un silence ni un repli sur « pointeur ». */
    tools:()=>BH.describeTools(),
    tool:value=>value===undefined?view.settings.tool:saveSettings({tool:value}),
    /* **La couture de diffusion de l'outil** (Slice 03, décision 11). La
       palette de gauche s'y abonne au lieu de sonder : elle doit refléter un
       outil changé depuis la console, depuis un rechargement ou par la réponse
       du serveur, sans que les entrées Bare Hands des Réglages soient ouvertes. Elle est
       **distincte** de la couture de cycle de vie parce que les deux faits le
       sont (contrainte d'architecture de la Slice 03) ; un abonné qui a besoin
       des deux ouvre les deux. `toolSeam()` dit **qui** écoute, pour la même
       raison que `lifecycleSeam()` et `measureSeam()`. */
    openToolSeam,closeToolSeam,
    toolSeam:()=>Object.freeze(toolSeamNames()),
    /* Le même instantané sans s'abonner : ce que l'écran peint doit pouvoir se
       comparer à ce que les réglages appliquent, depuis une console comme
       depuis un test. */
    toolStatus:()=>toolSnapshot(),
    /* **Le parcours de calibration** (Slice 08, décisions 26-32). Même porte
       pour le bouton et pour la voix : le canal de commandes appelle ceci et
       exige une **confirmation** (`{ok:true}`), sans quoi il refuse
       `barehands_flow_unconfirmed` (contrat § 12). */
    calibrate:()=>startCalibration(),
    /* **Le test** (Slice 09 adaptative, décisions 65 à 68) : la porte du menu
       rapide et de l'onglet. Elle confirme l'**ouverture** (`{ok:true}`),
       comme `calibrate()`. */
    benchmark:()=>startBenchmark(),
    /* Ce que le test fait maintenant, lisible depuis une console ou un test :
       écran, run en cours, couture ouverte, moteur tenu éveillé. */
    benchmarkState:()=>Object.freeze({open:!!(benchmark&&benchmark.isOpen()),
      screen:benchmark?benchmark.screen():null,running:!!(benchmark&&benchmark.running()),
      measuring:measureSinks.has('benchmark'),
      keptAwake:!!benchKeepAwake&&controllerDeps.keepAwake===benchKeepAwake,
      /* Lu **sur le moteur** (reprise QA), pas sur un drapeau de la page : la
         couture de mesure et la dépendance d'éveil sont-elles posées ? */
      engine:Object.freeze({onMeasure:typeof controllerDeps.onMeasure==='function',
        keepAwake:typeof controllerDeps.keepAwake==='function'})}),
    /* **Les entrées rapides de la Slice 02** (décisions 8, 14 et 16). Ce sont
       les portes que le menu contextuel du bouton de cycle de vie Bare Hands appelle,
       et elles sont ici plutôt que dans le contrôle parce que c'est ce module
       qui possède ses sections de Réglages : un menu qui bricolerait `SET.section` lui-même serait
       une seconde implantation de « montrer les réglages ».
       `SECTION` est publiée avec elles pour que l'appelant désigne une section
       par sa clé et non par un identifiant HTML recopié. */
    SECTION,
    showSettings:section=>showSettingsTab(section),
    showHelp:()=>showHelp(),
    showDiagnostics:()=>showDiagnostics(),
    /* **L'alias déprécié et la sortie de surimpression.** `tutorial()` reste
       posée — c'est une surface **gelée**, et la retirer serait une rupture de
       contrat qui apprendrait moins à son appelant qu'une réponse honnête —
       mais elle n'ouvre plus de tutoriel : elle ouvre la calibration et le
       **dit** dans sa confirmation, que le canal recopie dans son reçu
       (`startTutorialAlias`). Le canal exige toujours `{ok:true}`, sans quoi
       il refuse `barehands_flow_unconfirmed` (contrat § 12) ; il n'a pas
       changé d'une ligne pour cet alias, et sa table nomme toujours une
       méthode qui existe vraiment sur cette surface. */
    tutorial:()=>startTutorialAlias(),
    exitOverlay:()=>exitOverlay(),
    /* Ce qui reste lisible du tutoriel : qu'il est **retiré**, par quoi il est
       remplacé, et si cet utilisateur l'avait traversé avant son retrait.
       `retired:true` plutôt qu'un `installed:false` que l'appelant lirait
       comme une panne d'insertion. */
    tutorialState:()=>Object.freeze(tutorialState()),
    /* **La couture de mesure est-elle ouverte ?** (décision 32.) Elle n'est
       posée que pendant une calibration, et hors d'elle le contrôleur ne
       calcule rien. Jusqu'ici la promesse n'était lisible nulle part : « le
       tutoriel ne mesure pas » et « le tutoriel mesure en silence »
       s'écrivaient pareil à l'écran comme à la console. C'est la règle que
       `engine()` a posée à la Slice 07 — un réglage qu'on ne peut pas relire
       là où il agit est un réglage qu'on ne peut pas dire branché — appliquée
       à une garantie de **non**-mesure. */
    measuring:()=>typeof controllerDeps.onMeasure==='function',
    /* **Qui** écoute la couture de mesures, et pas seulement qu'elle est
       ouverte. `measuring()` restait vrai quel que soit le consommateur : avec
       deux (la calibration et l'enregistreur, Slice 10), « une calibration
       mesure » et « une séance s'enregistre » s'écrivaient pareil. */
    measureSeam:()=>Object.freeze(measureSeamNames()),
    /* **La couture de diffusion du cycle de vie** (décision 7 de l'affinage
       d'UI). Ce que `state()` rend sur demande, celle-ci le **pousse** : tout
       consommateur hors de ce module — le contrôle de cycle de vie, et ce
       que les Slices suivantes y accrocheront — s'y abonne au lieu de sonder.
       Elle rejoue l'instantané courant à l'ouverture, pour qu'un abonné
       installé après la dernière transition ne parte pas d'un état d'usine.
       `lifecycleSeam()` dit **qui** écoute, pour la même raison que
       `measureSeam()` : sans lecture, « les deux écoutent » et « l'un a été
       effacé par l'autre » s'écrivent pareil. */
    openLifecycleSeam,closeLifecycleSeam,
    lifecycleSeam:()=>Object.freeze(lifecycleSeamNames()),
    /* Le même instantané, lisible sans s'abonner : ce que l'écran peint doit
       pouvoir se comparer à ce que le moteur dit, depuis une console comme
       depuis un test. */
    lifecycleStatus:()=>lifecycleSnapshot(),
    /* L'enregistrement de diagnostic (Slice 10, §12). `start`/`stop` sont la
       **même** porte que les deux boutons de l'onglet ; `state()` est ce que
       l'écran affiche ; `trace()` rend la dernière trace terminée, même si son
       envoi a échoué — une séance ne se perd pas par une panne de réseau. */
    record:Object.freeze({
      start:spec=>startRecording(spec),
      stop:()=>stopRecording(),
      state:()=>Object.freeze(recordState()),
      trace:()=>{const flow=recorder;return flow?flow.trace():null},
      /* Le rejeu et les mesures, posés ici parce que c'est la surface que la
         console d'un développeur atteint. Le `core` est fourni : le module de
         rejeu ne va pas le chercher dans un global, il le reçoit. */
      replay:(trace,config)=>REC?REC.replay(trace,config,{core:Core}):null,
      metrics:replayed=>REC?REC.metricsOf(replayed):null,
      compare:(trace,configs)=>REC?REC.compare(trace,configs,{core:Core}):null,
    }),
    /* **Ce que la voix vient de faire**, publié pour la même raison que le
       reste : le canal de commandes y dépose son reçu (Slice 12 →
       `deps.onReceipt`), la page le dessine, et un opérateur peut le relire
       depuis la console. `record` est le seul écrivain, et il n'accepte que ce
       que le canal constate — jamais ce qu'on lui a demandé. */
    voice:Object.freeze({record:entry=>recordVoiceCommand(entry),
      last:()=>view.voice?Object.freeze({...view.voice}):null}),
    /* Le profil tel qu'il est appliqué, et ce que le moteur en fait. Les deux,
       parce que « profil enregistré » et « profil appliqué » ne sont pas la
       même chose — c'est la règle que `engine()` a posée à la Slice 07. */
    profile:()=>view.profile,
    /* **Le parcours ouvert** (`calibration`, `benchmark`) ou `null` : le
       même garde qui refuse un second parcours et que la veille demandée
       ferme (`SLEEP_ENDS_FLOW`). La reprise souris (Slice 03 de
       `jarvis-board-orbital-ui-workspace-rail`) s'en abstient tant qu'il
       rend un nom : ces parcours se conduisent à la souris. */
    openFlow:()=>{const open=openFlow();return open?open.name:null},
    /* **La main pilote Symphonia** (contrat C4, Slice 04 de
       maestro-hands-welcome-open-pages) : les trois portes que
       `control_center_barehands_remote.js` emprunte, et rien d'autre.
       `route(cut)` coupe (`true`) ou rend (`false`) la couche DOM de cette page ;
       `frames(fn)` pose le lecteur des images d'interaction ; `status(fn)` celui
       du bloc `barehands` de `/api/status`. Sans argument, chacune se relit. */
    remote:Object.freeze({
      route:value=>value===undefined?interactionRoute.routed():interactionRoute.route(value===true),
      frames:fn=>interactionRoute.frames(fn),
      status:fn=>{
        if(fn===undefined)return !!remoteStatusSink;
        remoteStatusSink=typeof fn==='function'?fn:null;
        return !!remoteStatusSink;
      },
    }),
    calibration:()=>Object.freeze({running:!!(calibration&&calibration.isRunning()),
      step:calibration?calibration.stepId():null,
      /* Le chien de garde de l'échéance, lu **sur la minuterie elle-même**
         (même règle que `measuring()`) : « posé » et « oublié » ne s'écrivent
         pas pareil. */
      watching:!!(calibration&&calibration.watching()),
      /* Les tolérances clic / glissement effectives et d'où elles viennent
         (essai, `tuning`, profil, défaut) : même composition que le moteur. */
      travel:(()=>{const c=composeFor(view.settings,trials.delta());
        return Object.freeze({clickSlopPx:c.engine.clickSlopPx,dragSlopPx:c.engine.dragSlopPx,
          calibrated:c.layers.saved.travelSlopNorm!==null,
          sources:Object.freeze({clickSlopPx:c.sources.clickSlopPx,dragSlopPx:c.sources.dragSlopPx})})})()}),
    /* **Le profil d'essai** (Slice 04 adaptative, décision 48, READINESS D2).
       `apply(patch)` valide contre les valeurs effectives de chaque main,
       applique à chaud, **relit** chez le moteur et rend un reçu
       `{ok, code, applied, rejected, trialId, appliedAt}` dont `applied` est
       ce que le moteur tient ; `rollback()` défait le dernier essai
       (`{all:true}` : tous), `discard()` aussi, sans refus s'il n'y a rien ;
       `accept()` range **exactement** le delta par les portes existantes
       (profil v3, réglages v2) ; `status()` rend les trois couches
       (enregistré, essai, effectif) ; `history()` les dernières opérations
       (50 au plus). Éphémère : un rechargement ou une sortie de calibration
       sans acceptation défait l'essai. */
    trial:trialSurface(true),
    /* **L'agent de calibration** (Slice 06 adaptative) : ce que le canal de
       commandes appelle pour les outils `calibration_*`. Chaque porte rend
       `{ok, code, result}` ou `{ok:false, code, errors}` ; hors séance,
       `barehands_calibration_inactive`. */
    calibrationAgent:Object.freeze({
      status:()=>agentCall('status'),
      recordFeedback:payload=>agentCall('feedback',payload),
      proposeHypothesis:payload=>agentCall('hypothesis',payload),
      /* Le cerveau **prépare** une proposition ; seule la validation de
         l'utilisateur (panneau, ou parole vérifiée) l'applique. */
      prepareTrial:payload=>agentCall('prepare',payload),
      commitProposal:payload=>agentCall('commit',payload),
      resolveTrial:payload=>agentCall('resolve',payload),
      rollbackTrial:()=>agentCall('rollback'),
      acceptTrial:payload=>agentCall('accept',payload),
      rerun:payload=>agentCall('rerun',payload),
      next:payload=>agentCall('next',payload),
      active:()=>!!agentSession,
      session:()=>agentReporter?agentReporter.session():null,
      coach:()=>agentCoach?agentCoach.node():null,
      panel:()=>agentPanel?agentPanel.node():null,
      /* Le fil des événements de la calibration (révision, type), lu par les
         tests et le diagnostic. */
      events:()=>calibrationEventLog.slice(),
    }),
    /* Diagnostic sans caméra : poser un jeton et cliquer depuis la console.
       Les deux **instances vivantes** sont là aussi — ce sont elles que le
       contrôleur tient, donc les seules par lesquelles `targets()` et la
       surimpression se laissent exercer sans webcam. */
    adapters:Object.freeze({createOverlay,createInteraction,
      overlay:overlayView,interaction:interactionView,
      /* Le banc de sélection vivant (Slice 05 adaptative), pour les tests. */
      selection,
      /* Le gestionnaire d'essai **sans** la porte de séance (Slice 06
         adaptative) : diagnostic et tests, jamais un chemin de l'écran. */
      trials:trialSurface(false)}),
  });

  setTimeout(()=>{
    installSettingsSections();
    api(API).then(applyServerState).catch(()=>{});
    /* Le profil est relu au démarrage, comme les réglages : sans lui, la
       première session après une calibration repartirait sur les seuils
       d'usine, et « enregistré » n'aurait rien voulu dire. */
    loadProfile();
  },0);
  window.addEventListener('pagehide',()=>{if(Core.isEngagedState(controller.state()))controller.disable()});
})();
}catch(error){
  console.error('[barehands] barehands.pointer_not_installed '
    +JSON.stringify({error:String(error&&error.message||error)}));
}
